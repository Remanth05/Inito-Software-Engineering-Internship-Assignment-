"""Minimal stdlib HTTP server and JSON API for the local web viewer."""

from __future__ import annotations

from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
import threading
from urllib.parse import parse_qs, unquote, urlparse

from .store import CrashStore

WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")


def _make_handler(store: CrashStore, lock: threading.Lock):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            # Keep terminal output quiet except startup banner and errors.
            return

        def _send_json(self, payload: dict | list, status: int = 200) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_error_json(self, message: str, status: int = 400) -> None:
            self._send_json({"error": message}, status=status)

        def _serve_static(self, rel_path: str) -> None:
            clean = rel_path.lstrip("/") or "index.html"
            full = os.path.realpath(os.path.join(WEB_DIR, clean))
            if not full.startswith(os.path.realpath(WEB_DIR)) or not os.path.isfile(full):
                self._send_error_json("not found", status=404)
                return
            ctype, _ = mimetypes.guess_type(full)
            with open(full, "rb") as fh:
                data = fh.read()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", f"{ctype or 'application/octet-stream'}; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            if path == "/api/state":
                status = qs.get("status", ["all"])[0]
                search = qs.get("search", [""])[0]
                with lock:
                    files = store.list_files()
                    issues = store.list_issues(status_filter=status, query=search)
                    counts = store.status_counts()
                self._send_json(
                    {
                        "files": files,
                        "issues": issues,
                        "status_counts": counts,
                        "last_file": files[-1] if files else None,
                    }
                )
                return

            if path.startswith("/api/issues/") and path.endswith("/reports"):
                issue_id = unquote(path[len("/api/issues/") : -len("/reports")]).strip("/")
                try:
                    limit = max(1, min(500, int(qs.get("limit", ["50"])[0])))
                    offset = max(0, int(qs.get("offset", ["0"])[0]))
                except ValueError:
                    self._send_error_json("invalid limit or offset", status=400)
                    return
                with lock:
                    total, reports = store.get_issue_reports(issue_id, limit=limit, offset=offset)
                self._send_json(
                    {"issue_id": issue_id, "total": total, "offset": offset, "limit": limit, "reports": reports}
                )
                return

            if path.startswith("/api/issues/"):
                issue_id = unquote(path[len("/api/issues/") :]).strip("/")
                with lock:
                    issue = store.get_issue(issue_id)
                if issue is None:
                    self._send_error_json("issue not found", status=404)
                    return
                self._send_json(issue)
                return

            self._serve_static(path)

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path

            if path == "/api/reset":
                with lock:
                    store.reset()
                self._send_json({"ok": True})
                return

            if path == "/api/ingest":
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    self._send_error_json("invalid Content-Length", status=400)
                    return
                if length <= 0:
                    self._send_error_json("empty upload", status=400)
                    return
                qs = parse_qs(parsed.query)
                raw_name = (
                    qs.get("filename", [""])[0]
                    or self.headers.get("X-Filename")
                    or "uploaded-reports.txt"
                )
                filename = os.path.basename(unquote(raw_name)) or "uploaded-reports.txt"
                raw = self.rfile.read(length)
                with lock:
                    summary = store.ingest_bytes(filename, raw)
                    counts = store.status_counts()
                self._send_json(
                    {
                        "summary": {
                            "file_seq": summary.file_seq,
                            "filename": summary.filename,
                            "added": summary.added,
                            "duplicates": summary.duplicates,
                            "invalid": summary.invalid,
                            "total_blocks": summary.total_blocks,
                            "issues_total": summary.issues_total,
                        },
                        "status_counts": counts,
                    }
                )
                return

            self._send_error_json("not found", status=404)

    return Handler


def run_server(db_path: str = ".crashcat/state.db", host: str = "127.0.0.1", port: int = 8000) -> None:
    store = CrashStore(db_path)
    lock = threading.Lock()
    server = ThreadingHTTPServer((host, port), _make_handler(store, lock))
    print(f"Crashcat web viewer running at http://{host}:{port}")
    print(f"State database: {os.path.abspath(db_path)}")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()
        store.close()
