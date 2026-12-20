"""SQLite-backed state store for crash report ingestion and tracking."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
import os
import sqlite3
from typing import Optional

from .grouping import (
    MATCH_THRESHOLD,
    ReportSignature,
    build_signature,
    candidate_keys,
    make_issue_id,
    match_score,
)
from .parser import InvalidReport, ParsedReport, iter_reports, iter_reports_from_bytes
from .ranking import compute_importance, generate_title, sort_key

SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    file_seq INTEGER PRIMARY KEY AUTOINCREMENT,
    filename TEXT NOT NULL,
    imported_at TEXT NOT NULL,
    added_count INTEGER NOT NULL DEFAULT 0,
    duplicate_count INTEGER NOT NULL DEFAULT 0,
    invalid_count INTEGER NOT NULL DEFAULT 0,
    total_blocks INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS seen_reports (
    report_id TEXT PRIMARY KEY,
    issue_id TEXT NOT NULL,
    file_seq INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS issues (
    issue_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    exc_type TEXT NOT NULL,
    exc_family TEXT NOT NULL,
    msg_norm TEXT NOT NULL,
    example_stack TEXT NOT NULL,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    first_file_seq INTEGER NOT NULL,
    last_file_seq INTEGER NOT NULL,
    total_reports INTEGER NOT NULL DEFAULT 0,
    crashed_reports INTEGER NOT NULL DEFAULT 0,
    total_users INTEGER NOT NULL DEFAULT 0,
    cur_reports INTEGER NOT NULL DEFAULT 0,
    cur_crashed_reports INTEGER NOT NULL DEFAULT 0,
    cur_users INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    score REAL NOT NULL DEFAULT 0.0
);

CREATE TABLE IF NOT EXISTS issue_signatures (
    sig_hash TEXT PRIMARY KEY,
    issue_id TEXT NOT NULL,
    sig_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS signature_index (
    idx_key TEXT NOT NULL,
    sig_hash TEXT NOT NULL,
    issue_id TEXT NOT NULL,
    PRIMARY KEY (idx_key, sig_hash)
);

CREATE TABLE IF NOT EXISTS issue_users (
    issue_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    PRIMARY KEY (issue_id, user_id)
);

CREATE TABLE IF NOT EXISTS issue_file_presence (
    issue_id TEXT NOT NULL,
    file_seq INTEGER NOT NULL,
    report_count INTEGER NOT NULL DEFAULT 0,
    crashed_count INTEGER NOT NULL DEFAULT 0,
    user_count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (issue_id, file_seq)
);

CREATE TABLE IF NOT EXISTS issue_file_users (
    issue_id TEXT NOT NULL,
    file_seq INTEGER NOT NULL,
    user_id TEXT NOT NULL,
    PRIMARY KEY (issue_id, file_seq, user_id)
);

CREATE TABLE IF NOT EXISTS issue_releases (
    issue_id TEXT NOT NULL,
    release TEXT NOT NULL,
    PRIMARY KEY (issue_id, release)
);

CREATE TABLE IF NOT EXISTS reports (
    report_id TEXT PRIMARY KEY,
    issue_id TEXT NOT NULL,
    file_seq INTEGER NOT NULL,
    time TEXT NOT NULL,
    release TEXT NOT NULL,
    user_id TEXT,
    device TEXT NOT NULL,
    crashed INTEGER NOT NULL,
    stack_trace TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_reports_issue_time ON reports (issue_id, time DESC);
CREATE INDEX IF NOT EXISTS idx_sig_index_key ON signature_index (idx_key);
CREATE INDEX IF NOT EXISTS idx_presence_file ON issue_file_presence (file_seq);
"""


@dataclass
class IngestSummary:
    file_seq: int
    filename: str
    added: int
    duplicates: int
    invalid: int
    total_blocks: int
    issues_total: int


class CrashStore:
    def __init__(self, db_path: str = ".crashcat/state.db") -> None:
        self.db_path = db_path
        if db_path != ":memory:":
            parent = os.path.dirname(os.path.abspath(db_path))
            os.makedirs(parent, exist_ok=True)
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def reset(self) -> None:
        tables = (
            "files",
            "seen_reports",
            "issues",
            "issue_signatures",
            "signature_index",
            "issue_users",
            "issue_file_presence",
            "issue_file_users",
            "issue_releases",
            "reports",
        )
        with self.conn:
            for tbl in tables:
                self.conn.execute(f"DELETE FROM {tbl}")
            self.conn.execute("DELETE FROM sqlite_sequence WHERE name='files'")

    def _load_matcher_state(
        self,
    ) -> tuple[dict[str, str], dict[str, ReportSignature], dict[str, set[str]], set[str]]:
        sig_to_issue: dict[str, str] = {}
        sigs: dict[str, ReportSignature] = {}
        for row in self.conn.execute("SELECT sig_hash, issue_id, sig_json FROM issue_signatures"):
            sh = row["sig_hash"]
            sig_to_issue[sh] = row["issue_id"]
            sigs[sh] = ReportSignature.from_json(row["sig_json"])

        idx: dict[str, set[str]] = defaultdict(set)
        for row in self.conn.execute("SELECT idx_key, sig_hash FROM signature_index"):
            idx[row["idx_key"]].add(row["sig_hash"])

        existing_issues = {
            row["issue_id"] for row in self.conn.execute("SELECT issue_id FROM issues")
        }
        return sig_to_issue, sigs, idx, existing_issues

    def _allocate_issue_id(self, sig: ReportSignature, existing_issues: set[str]) -> str:
        base = make_issue_id(sig)
        candidate = base
        counter = 2
        while candidate in existing_issues:
            candidate = f"{base}_{counter}"
            counter += 1
        existing_issues.add(candidate)
        return candidate

    def _match_or_create_issue(
        self,
        sig: ReportSignature,
        sig_hash: str,
        sig_to_issue: dict[str, str],
        sigs: dict[str, ReportSignature],
        idx: dict[str, set[str]],
        existing_issues: set[str],
        new_sig_rows: list[tuple[str, str, str]],
        new_idx_rows: list[tuple[str, str, str]],
    ) -> tuple[str, bool]:
        # Tier 1: O(1) exact canonical signature lookup.
        if sig_hash in sig_to_issue:
            return sig_to_issue[sig_hash], False

        # Tier 2: candidate-indexed similarity matching for cross-release evolution.
        cand_hashes: set[str] = set()
        ckeys = candidate_keys(sig)
        for k in ckeys:
            cand_hashes.update(idx.get(k, ()))

        best_score = 0.0
        best_issue: Optional[str] = None
        for ch in cand_hashes:
            other = sigs[ch]
            sc = match_score(sig, other)
            if sc > best_score:
                best_score = sc
                best_issue = sig_to_issue[ch]

        is_new = False
        if best_issue is not None and best_score >= MATCH_THRESHOLD:
            issue_id = best_issue
        else:
            issue_id = self._allocate_issue_id(sig, existing_issues)
            is_new = True

        # Register the new signature so future identical reports hit Tier 1 in O(1).
        sig_json = sig.to_json()
        sig_to_issue[sig_hash] = issue_id
        sigs[sig_hash] = sig
        new_sig_rows.append((sig_hash, issue_id, sig_json))
        for k in ckeys:
            idx[k].add(sig_hash)
            new_idx_rows.append((k, sig_hash, issue_id))

        return issue_id, is_new

    def _ingest_iterator(self, filename: str, items) -> IngestSummary:
        imported_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        # Load seen IDs and matcher index into memory for fast per-file processing.
        seen_ids = {
            row["report_id"] for row in self.conn.execute("SELECT report_id FROM seen_reports")
        }
        sig_to_issue, sigs, idx, existing_issues = self._load_matcher_state()

        # Preload existing issue timestamps/examples so updates happen once per file.
        existing_meta: dict[str, dict] = {}
        for row in self.conn.execute(
            "SELECT issue_id, first_seen, last_seen, first_file_seq, last_file_seq "
            "FROM issues"
        ):
            existing_meta[row["issue_id"]] = {
                "first_seen": row["first_seen"],
                "last_seen": row["last_seen"],
                "first_file_seq": row["first_file_seq"],
                "last_file_seq": row["last_file_seq"],
            }

        added = 0
        duplicates = 0
        invalid = 0
        total_blocks = 0

        new_sig_rows: list[tuple[str, str, str]] = []
        new_idx_rows: list[tuple[str, str, str]] = []
        new_seen_rows: list[tuple[str, str]] = []
        new_report_rows: list[tuple] = []
        new_issue_rows: list[tuple] = []
        release_pairs: set[tuple[str, str]] = set()
        user_pairs: set[tuple[str, str]] = set()

        # Per-issue stats accrued in THIS file.
        cur_reports: dict[str, int] = defaultdict(int)
        cur_crashed: dict[str, int] = defaultdict(int)
        cur_users: dict[str, set[str]] = defaultdict(set)
        touched_first: dict[str, str] = {}
        touched_last: dict[str, str] = {}

        for item in items:
            total_blocks += 1
            if isinstance(item, InvalidReport):
                invalid += 1
                continue

            report: ParsedReport = item
            # Only valid reports enter seen_ids so a truncated copy cannot block
            # a later valid copy with the same report ID.
            if report.report_id in seen_ids:
                duplicates += 1
                continue
            seen_ids.add(report.report_id)

            sig = build_signature(report)
            sig_hash = sig.canonical_hash()
            issue_id, is_new = self._match_or_create_issue(
                sig,
                sig_hash,
                sig_to_issue,
                sigs,
                idx,
                existing_issues,
                new_sig_rows,
                new_idx_rows,
            )

            added += 1
            cur_reports[issue_id] += 1
            if report.crashed:
                cur_crashed[issue_id] += 1
            release_pairs.add((issue_id, report.release))
            if report.user_id is not None:
                cur_users[issue_id].add(report.user_id)
                user_pairs.add((issue_id, report.user_id))

            prev_first = touched_first.get(issue_id)
            if prev_first is None or report.time_utc < prev_first:
                touched_first[issue_id] = report.time_utc
            prev_last = touched_last.get(issue_id)
            if prev_last is None or report.time_utc > prev_last:
                touched_last[issue_id] = report.time_utc

            if is_new:
                title = generate_title(sig)
                new_issue_rows.append(
                    (
                        issue_id,
                        title,
                        sig.exc_simple,
                        sig.exc_family,
                        sig.msg_norm,
                        report.stack_trace,
                        report.time_utc,
                        report.time_utc,
                    )
                )

            new_seen_rows.append((report.report_id, issue_id))
            new_report_rows.append(
                (
                    report.report_id,
                    issue_id,
                    report.time_utc,
                    report.release,
                    report.user_id,
                    report.device,
                    1 if report.crashed else 0,
                    report.stack_trace,
                )
            )

        # Persist atomically in one transaction.
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO files (filename, imported_at, added_count, duplicate_count, "
                "invalid_count, total_blocks) VALUES (?, ?, ?, ?, ?, ?)",
                (filename, imported_at, added, duplicates, invalid, total_blocks),
            )
            file_seq = int(cur.lastrowid)

            if new_issue_rows:
                self.conn.executemany(
                    "INSERT INTO issues (issue_id, title, exc_type, exc_family, msg_norm, "
                    "example_stack, first_seen, last_seen, first_file_seq, last_file_seq, "
                    "total_reports, crashed_reports, total_users, cur_reports, "
                    "cur_crashed_reports, cur_users, status, score) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 0, 0, 0, 0, 'new', 0.0)",
                    [(*r, file_seq, file_seq) for r in new_issue_rows],
                )

            if new_sig_rows:
                self.conn.executemany(
                    "INSERT OR IGNORE INTO issue_signatures (sig_hash, issue_id, sig_json) "
                    "VALUES (?, ?, ?)",
                    new_sig_rows,
                )
            if new_idx_rows:
                self.conn.executemany(
                    "INSERT OR IGNORE INTO signature_index (idx_key, sig_hash, issue_id) "
                    "VALUES (?, ?, ?)",
                    new_idx_rows,
                )
            if new_seen_rows:
                self.conn.executemany(
                    "INSERT INTO seen_reports (report_id, issue_id, file_seq) VALUES (?, ?, ?)",
                    [(rid, iid, file_seq) for rid, iid in new_seen_rows],
                )
            if new_report_rows:
                self.conn.executemany(
                    "INSERT INTO reports (report_id, issue_id, file_seq, time, release, "
                    "user_id, device, crashed, stack_trace) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [(r[0], r[1], file_seq, *r[2:]) for r in new_report_rows],
                )
            if release_pairs:
                self.conn.executemany(
                    "INSERT OR IGNORE INTO issue_releases (issue_id, release) VALUES (?, ?)",
                    list(release_pairs),
                )
            if user_pairs:
                self.conn.executemany(
                    "INSERT OR IGNORE INTO issue_users (issue_id, user_id) VALUES (?, ?)",
                    list(user_pairs),
                )
                self.conn.executemany(
                    "INSERT OR IGNORE INTO issue_file_users (issue_id, file_seq, user_id) "
                    "VALUES (?, ?, ?)",
                    [(iid, file_seq, uid) for iid, uid in user_pairs],
                )

            if cur_reports:
                self.conn.executemany(
                    "INSERT INTO issue_file_presence "
                    "(issue_id, file_seq, report_count, crashed_count, user_count) "
                    "VALUES (?, ?, ?, ?, ?)",
                    [
                        (iid, file_seq, cnt, cur_crashed[iid], len(cur_users[iid]))
                        for iid, cnt in cur_reports.items()
                    ],
                )

            # Recompute cumulative counts, status, and importance score for every issue.
            prev_seq = file_seq - 1
            in_prev_set = (
                {
                    row["issue_id"]
                    for row in self.conn.execute(
                        "SELECT issue_id FROM issue_file_presence WHERE file_seq = ?",
                        (prev_seq,),
                    )
                }
                if prev_seq >= 1
                else set()
            )
            total_users_map = {
                row["issue_id"]: row["cnt"]
                for row in self.conn.execute(
                    "SELECT issue_id, COUNT(*) AS cnt FROM issue_users GROUP BY issue_id"
                )
            }

            updates = []
            for row in self.conn.execute(
                "SELECT issue_id, first_seen, last_seen, first_file_seq, last_file_seq, "
                "total_reports, crashed_reports FROM issues"
            ):
                iid = row["issue_id"]
                c_rep = cur_reports.get(iid, 0)
                c_crash = cur_crashed.get(iid, 0)
                c_usr = len(cur_users.get(iid, ()))

                in_cur = c_rep > 0
                in_earlier = row["first_file_seq"] < file_seq
                in_prev = iid in in_prev_set

                if in_cur and not in_earlier:
                    status = "new"
                elif in_cur and in_prev:
                    status = "ongoing"
                elif in_cur and in_earlier and not in_prev:
                    status = "back"
                else:
                    status = "quiet"

                first_seen = row["first_seen"]
                last_seen = row["last_seen"]
                last_fseq = row["last_file_seq"]
                if in_cur:
                    if touched_first[iid] < first_seen:
                        first_seen = touched_first[iid]
                    if touched_last[iid] > last_seen:
                        last_seen = touched_last[iid]
                    last_fseq = file_seq

                total_rep = row["total_reports"] + c_rep
                total_crash = row["crashed_reports"] + c_crash
                total_usr = total_users_map.get(iid, 0)
                score = compute_importance(status, c_usr, c_rep, c_crash)

                updates.append(
                    (
                        first_seen,
                        last_seen,
                        last_fseq,
                        total_rep,
                        total_crash,
                        total_usr,
                        c_rep,
                        c_crash,
                        c_usr,
                        status,
                        score,
                        iid,
                    )
                )

            self.conn.executemany(
                "UPDATE issues SET first_seen=?, last_seen=?, last_file_seq=?, "
                "total_reports=?, crashed_reports=?, total_users=?, "
                "cur_reports=?, cur_crashed_reports=?, cur_users=?, status=?, score=? "
                "WHERE issue_id=?",
                updates,
            )

        return IngestSummary(
            file_seq=file_seq,
            filename=filename,
            added=added,
            duplicates=duplicates,
            invalid=invalid,
            total_blocks=total_blocks,
            issues_total=len(updates),
        )

    def ingest_file(self, path: str) -> IngestSummary:
        return self._ingest_iterator(os.path.basename(path), iter_reports(path))

    def ingest_bytes(self, filename: str, data: bytes) -> IngestSummary:
        return self._ingest_iterator(filename, iter_reports_from_bytes(data))

    def list_files(self) -> list[dict]:
        rows = self.conn.execute(
            "SELECT file_seq, filename, imported_at, added_count, duplicate_count, "
            "invalid_count, total_blocks FROM files ORDER BY file_seq ASC"
        ).fetchall()
        return [dict(r) for r in rows]

    def _releases_map(self) -> dict[str, list[str]]:
        rel_map: dict[str, list[str]] = defaultdict(list)
        for row in self.conn.execute(
            "SELECT issue_id, release FROM issue_releases ORDER BY release ASC"
        ):
            rel_map[row["issue_id"]].append(row["release"])
        return rel_map

    def list_issues(self, status_filter: Optional[str] = None, query: Optional[str] = None) -> list[dict]:
        rel_map = self._releases_map()
        rows = self.conn.execute("SELECT * FROM issues").fetchall()
        items = []
        q = (query or "").strip().lower()
        for row in rows:
            d = dict(row)
            d["releases"] = rel_map.get(d["issue_id"], [])
            if status_filter and status_filter != "all" and d["status"] != status_filter:
                continue
            if q:
                haystack = f"{d['issue_id']} {d['title']} {d['exc_type']} {d['msg_norm']}".lower()
                if q not in haystack:
                    continue
            items.append(d)
        items.sort(key=sort_key)
        return items

    def get_issue(self, issue_id: str) -> Optional[dict]:
        row = self.conn.execute(
            "SELECT * FROM issues WHERE issue_id = ?", (issue_id,)
        ).fetchone()
        if row is None:
            return None
        d = dict(row)
        d["releases"] = [
            r["release"]
            for r in self.conn.execute(
                "SELECT release FROM issue_releases WHERE issue_id = ? ORDER BY release ASC",
                (issue_id,),
            )
        ]
        d["weekly"] = [
            dict(r)
            for r in self.conn.execute(
                "SELECT f.file_seq, f.filename, COALESCE(p.report_count, 0) AS reports, "
                "COALESCE(p.user_count, 0) AS users, COALESCE(p.crashed_count, 0) AS crashed "
                "FROM files f "
                "LEFT JOIN issue_file_presence p ON p.file_seq = f.file_seq AND p.issue_id = ? "
                "ORDER BY f.file_seq ASC",
                (issue_id,),
            )
        ]
        d["signatures"] = [
            r["sig_json"]
            for r in self.conn.execute(
                "SELECT sig_json FROM issue_signatures WHERE issue_id = ?", (issue_id,)
            )
        ]
        return d

    def get_issue_reports(
        self, issue_id: str, limit: int = 100, offset: int = 0
    ) -> tuple[int, list[dict]]:
        total = int(
            self.conn.execute(
                "SELECT COUNT(*) FROM reports WHERE issue_id = ?", (issue_id,)
            ).fetchone()[0]
        )
        rows = self.conn.execute(
            "SELECT r.report_id, r.file_seq, f.filename, r.time, r.release, r.user_id, "
            "r.device, r.crashed, r.stack_trace "
            "FROM reports r JOIN files f ON f.file_seq = r.file_seq "
            "WHERE r.issue_id = ? ORDER BY r.time DESC, r.report_id ASC "
            "LIMIT ? OFFSET ?",
            (issue_id, limit, offset),
        ).fetchall()
        reports = []
        for r in rows:
            d = dict(r)
            d["crashed"] = bool(d["crashed"])
            reports.append(d)
        return total, reports

    def status_counts(self) -> dict[str, int]:
        counts = {"new": 0, "ongoing": 0, "back": 0, "quiet": 0}
        for row in self.conn.execute(
            "SELECT status, COUNT(*) AS cnt FROM issues GROUP BY status"
        ):
            counts[row["status"]] = row["cnt"]
        return counts
