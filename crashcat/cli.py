"""Command-line interface for crashcat."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import math
import os
import sys

from .parser import InvalidReport, iter_reports
from .server import run_server
from .store import CrashStore

DEFAULT_DB = os.environ.get("CRASHCAT_DB", ".crashcat/state.db")


def _fmt_issue_table(issues: list[dict]) -> str:
    if not issues:
        return "No issues found."
    lines = [
        f"{'#':>3}  {'ID':12}  {'STATUS':7}  {'SCORE':>7}  {'CUR U/R':>11}  "
        f"{'TOT U/R':>11}  {'CRASH%':>6}  TITLE"
    ]
    lines.append("-" * 108)
    for idx, iss in enumerate(issues, 1):
        cur_pair = f"{iss['cur_users']}/{iss['cur_reports']}"
        tot_pair = f"{iss['total_users']}/{iss['total_reports']}"
        crash_pct = (
            f"{100.0 * iss['crashed_reports'] / iss['total_reports']:.0f}%"
            if iss["total_reports"]
            else "0%"
        )
        lines.append(
            f"{idx:>3}  {iss['issue_id']:12}  {iss['status']:7}  {iss['score']:>7.1f}  "
            f"{cur_pair:>11}  {tot_pair:>11}  {crash_pct:>6}  {iss['title']}"
        )
    return "\n".join(lines)


def _cmd_ingest(args: argparse.Namespace) -> int:
    store = CrashStore(args.db)
    try:
        for path in args.files:
            if not os.path.isfile(path):
                print(f"error: file not found: {path}", file=sys.stderr)
                return 1
            summary = store.ingest_file(path)
            sc = store.status_counts()
            print(f"Processed {summary.filename} (file #{summary.file_seq})")
            print(
                f"  Added: {summary.added}   Duplicates: {summary.duplicates}   "
                f"Invalid: {summary.invalid}   Total blocks: {summary.total_blocks}"
            )
            print(
                f"  Issues: {summary.issues_total} "
                f"(new: {sc['new']}, ongoing: {sc['ongoing']}, "
                f"back: {sc['back']}, quiet: {sc['quiet']})"
            )
            print()
            if not args.quiet:
                print(_fmt_issue_table(store.list_issues(status_filter=args.status)))
                print()
        return 0
    finally:
        store.close()


def _cmd_list(args: argparse.Namespace) -> int:
    store = CrashStore(args.db)
    try:
        issues = store.list_issues(status_filter=args.status, query=args.search)
        if args.limit:
            issues = issues[: args.limit]
        print(_fmt_issue_table(issues))
        return 0
    finally:
        store.close()


def _cmd_show(args: argparse.Namespace) -> int:
    store = CrashStore(args.db)
    try:
        issue = store.get_issue(args.issue_id)
        if issue is None:
            print(f"error: unknown issue id: {args.issue_id}", file=sys.stderr)
            return 1
        crash_pct = (
            100.0 * issue["crashed_reports"] / issue["total_reports"]
            if issue["total_reports"]
            else 0.0
        )
        print(f"Issue:       {issue['issue_id']}")
        print(f"Title:       {issue['title']}")
        print(f"Status:      {issue['status']}")
        print(f"Score:       {issue['score']:.2f}")
        print(
            f"This file:   {issue['cur_users']} users, {issue['cur_reports']} reports "
            f"({issue['cur_crashed_reports']} crashed)"
        )
        print(
            f"Cumulative:  {issue['total_users']} users, {issue['total_reports']} reports "
            f"({crash_pct:.1f}% crashed)"
        )
        print(f"First seen:  {issue['first_seen']}")
        print(f"Last seen:   {issue['last_seen']}")
        print(f"Releases:    {', '.join(issue['releases']) or '-'}")
        if issue["weekly"]:
            hist = "  ".join(
                f"#{w['file_seq']}:{w['reports']}" for w in issue["weekly"]
            )
            print(f"By file:     {hist}")
        print("\nExample stack trace:")
        print(issue["example_stack"])
        return 0
    finally:
        store.close()


def _cmd_reports(args: argparse.Namespace) -> int:
    store = CrashStore(args.db)
    try:
        issue = store.get_issue(args.issue_id)
        if issue is None:
            print(f"error: unknown issue id: {args.issue_id}", file=sys.stderr)
            return 1
        limit = args.limit if args.limit is not None else 50
        if args.all:
            limit = max(issue["total_reports"], 1)
        total, reports = store.get_issue_reports(
            args.issue_id, limit=limit, offset=args.offset
        )
        print(
            f"Reports for {args.issue_id} ({issue['title']}): "
            f"showing {len(reports)} of {total} (offset {args.offset})"
        )
        print("-" * 80)
        for rep in reports:
            user = rep["user_id"] or "<anonymous>"
            crashed = "yes" if rep["crashed"] else "no"
            print(
                f"=== report {rep['report_id']} ===  "
                f"[{rep['filename']}]  time={rep['time']}  release={rep['release']}  "
                f"user={user}  device={rep['device']}  crashed={crashed}"
            )
            if args.with_stack:
                print(rep["stack_trace"])
                print()
        return 0
    finally:
        store.close()


def _cmd_files(args: argparse.Namespace) -> int:
    store = CrashStore(args.db)
    try:
        files = store.list_files()
        if not files:
            print("No files ingested yet.")
            return 0
        print(f"{'SEQ':>3}  {'ADDED':>7}  {'DUP':>5}  {'INVALID':>7}  {'IMPORTED AT':20}  FILE")
        print("-" * 80)
        for f in files:
            print(
                f"{f['file_seq']:>3}  {f['added_count']:>7}  {f['duplicate_count']:>5}  "
                f"{f['invalid_count']:>7}  {f['imported_at']:20}  {f['filename']}"
            )
        return 0
    finally:
        store.close()


def _cmd_reset(args: argparse.Namespace) -> int:
    store = CrashStore(args.db)
    try:
        store.reset()
        print("State cleared.")
        return 0
    finally:
        store.close()


def evaluate_labelled(path: str) -> dict:
    """Measure grouping quality on a labelled sample file."""
    store = CrashStore(":memory:")
    try:
        store.ingest_file(path)
        truth: dict[str, str] = {}
        for item in iter_reports(path):
            if not isinstance(item, InvalidReport) and "issue_id" in item.extra:
                truth[item.report_id] = item.extra["issue_id"]
        pred = {
            r["report_id"]: r["issue_id"]
            for r in store.conn.execute("SELECT report_id, issue_id FROM seen_reports")
        }
    finally:
        store.close()

    rids = sorted(set(truth) & set(pred))
    n = len(rids)
    tp = fp = fn = 0
    for i in range(n):
        ti, pi = truth[rids[i]], pred[rids[i]]
        for j in range(i + 1, n):
            st = ti == truth[rids[j]]
            sp = pi == pred[rids[j]]
            if st and sp:
                tp += 1
            elif not st and sp:
                fp += 1
            elif st and not sp:
                fn += 1

    precision = tp / (tp + fp) if (tp + fp) else 1.0
    recall = tp / (tp + fn) if (tp + fn) else 1.0
    f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0

    true_counts = Counter(truth[r] for r in rids)
    pred_counts = Counter(pred[r] for r in rids)
    joint = Counter((truth[r], pred[r]) for r in rids)

    def entropy(counts: Counter) -> float:
        return -sum((c / n) * math.log(c / n) for c in counts.values() if c > 0)

    h_t = entropy(true_counts)
    h_p = entropy(pred_counts)
    mi = sum(
        (c / n) * math.log((c * n) / (true_counts[t] * pred_counts[p]))
        for (t, p), c in joint.items()
    )
    hom = mi / h_t if h_t else 1.0
    comp = mi / h_p if h_p else 1.0
    v_measure = 2 * hom * comp / (hom + comp) if (hom + comp) else 0.0

    def comb2(x: int) -> float:
        return x * (x - 1) / 2.0

    sum_nij = sum(comb2(c) for c in joint.values())
    sum_ai = sum(comb2(c) for c in true_counts.values())
    sum_bj = sum(comb2(c) for c in pred_counts.values())
    tot_c = comb2(n)
    expected = (sum_ai * sum_bj / tot_c) if tot_c else 0.0
    max_idx = 0.5 * (sum_ai + sum_bj)
    ari = (sum_nij - expected) / (max_idx - expected) if (max_idx - expected) else 1.0

    t_to_p: dict[str, Counter] = defaultdict(Counter)
    p_to_t: dict[str, Counter] = defaultdict(Counter)
    for r in rids:
        t_to_p[truth[r]][pred[r]] += 1
        p_to_t[pred[r]][truth[r]] += 1

    return {
        "reports": n,
        "true_issues": len(true_counts),
        "pred_issues": len(pred_counts),
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "ari": ari,
        "homogeneity": hom,
        "completeness": comp,
        "v_measure": v_measure,
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "splits": {t: dict(ps) for t, ps in t_to_p.items() if len(ps) > 1},
        "merges": {p: dict(ts) for p, ts in p_to_t.items() if len(ts) > 1},
    }


def _cmd_eval(args: argparse.Namespace) -> int:
    if not os.path.isfile(args.file):
        print(f"error: file not found: {args.file}", file=sys.stderr)
        return 1
    m = evaluate_labelled(args.file)
    print(f"Evaluated {args.file} ({m['reports']} reports)")
    print(f"  True issues:   {m['true_issues']}")
    print(f"  Found issues:  {m['pred_issues']}")
    print(f"  Precision:     {m['precision']:.4f}  (TP={m['tp']}, FP={m['fp']})")
    print(f"  Recall:        {m['recall']:.4f}  (FN={m['fn']})")
    print(f"  F1:            {m['f1']:.4f}")
    print(f"  ARI:           {m['ari']:.4f}")
    print(f"  V-measure:     {m['v_measure']:.4f}  (H={m['homogeneity']:.4f}, C={m['completeness']:.4f})")
    print(f"  Splits:        {len(m['splits'])}  {m['splits'] or ''}")
    print(f"  Merges:        {len(m['merges'])}  {m['merges'] or ''}")
    return 0


def _cmd_serve(args: argparse.Namespace) -> int:
    run_server(db_path=args.db, host=args.host, port=args.port)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="crashcat",
        description="Group mobile crash reports into issues and track them across weeks.",
    )
    p.add_argument("--db", default=DEFAULT_DB, help=f"SQLite state file (default: {DEFAULT_DB})")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_ing = sub.add_parser("ingest", help="Process one or more weekly report files in order")
    p_ing.add_argument("files", nargs="+", help="Report file path(s)")
    p_ing.add_argument("--status", default="all", choices=("all", "new", "ongoing", "back", "quiet"))
    p_ing.add_argument("-q", "--quiet", action="store_true", help="Print only the file summary")
    p_ing.set_defaults(func=_cmd_ingest)

    p_list = sub.add_parser("list", help="List tracked issues ranked by importance")
    p_list.add_argument("--status", default="all", choices=("all", "new", "ongoing", "back", "quiet"))
    p_list.add_argument("--search", default="", help="Filter by ID, title, or exception")
    p_list.add_argument("--limit", type=int, default=0, help="Show only the top N issues")
    p_list.set_defaults(func=_cmd_list)

    p_show = sub.add_parser("show", help="Show details and example stack trace for an issue")
    p_show.add_argument("issue_id")
    p_show.set_defaults(func=_cmd_show)

    p_rep = sub.add_parser("reports", help="View reports attached to an issue")
    p_rep.add_argument("issue_id")
    p_rep.add_argument("--limit", type=int, default=50)
    p_rep.add_argument("--offset", type=int, default=0)
    p_rep.add_argument("--all", action="store_true", help="Show every report for the issue")
    p_rep.add_argument("--with-stack", action="store_true", help="Include stack traces")
    p_rep.set_defaults(func=_cmd_reports)

    p_files = sub.add_parser("files", help="Show history of processed files")
    p_files.set_defaults(func=_cmd_files)

    p_reset = sub.add_parser("reset", help="Clear all stored state and start fresh")
    p_reset.set_defaults(func=_cmd_reset)

    p_eval = sub.add_parser("eval", help="Measure grouping accuracy against a labelled file")
    p_eval.add_argument("file")
    p_eval.set_defaults(func=_cmd_eval)

    p_srv = sub.add_parser("serve", help="Start the local web viewer")
    p_srv.add_argument("--host", default="127.0.0.1")
    p_srv.add_argument("--port", type=int, default=8000)
    p_srv.set_defaults(func=_cmd_serve)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
