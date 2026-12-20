import json
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.request import Request, urlopen

from crashcat.server import _make_handler
from crashcat.store import CrashStore

WEEK1 = b"""=== report r_1 ===
time: 2026-11-02T09:00:00Z
release: 1.0.0
user: u_1
device: Pixel 8
crashed: yes

java.lang.NullPointerException
\tat com.example.App.boom(App.kt:12)
"""

WEEK2 = b"""=== report r_2 ===
time: 2026-11-09T09:00:00Z
release: 1.1.0
user: u_2
device: Pixel 8
crashed: yes

java.lang.NullPointerException
\tat com.example.App.boom(App.kt:15)
"""


class ServerApiTests(unittest.TestCase):
    def setUp(self):
        self.store = CrashStore(":memory:")
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(self.store, threading.Lock()))
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.store.close()

    def _get(self, path: str) -> dict:
        with urlopen(self.base + path) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _post(self, path: str, data: bytes = b"") -> dict:
        req = Request(self.base + path, data=data, method="POST")
        with urlopen(req) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def test_ingest_state_detail_reports_and_reset_flow(self):
        r1 = self._post("/api/ingest?filename=week1.txt", WEEK1)
        self.assertEqual(r1["summary"]["added"], 1)
        s1 = self._get("/api/state")
        self.assertEqual(len(s1["issues"]), 1)
        issue_id = s1["issues"][0]["issue_id"]
        self.assertEqual(s1["issues"][0]["status"], "new")

        self._post("/api/ingest?filename=week2.txt", WEEK2)
        detail = self._get(f"/api/issues/{issue_id}")
        self.assertEqual(detail["status"], "ongoing")
        self.assertEqual(detail["total_reports"], 2)

        reps = self._get(f"/api/issues/{issue_id}/reports?limit=10&offset=0")
        self.assertEqual(reps["total"], 2)
        self.assertEqual({r["report_id"] for r in reps["reports"]}, {"r_1", "r_2"})

        self._post("/api/reset")
        s_after = self._get("/api/state")
        self.assertEqual(len(s_after["issues"]), 0)
        self.assertEqual(len(s_after["files"]), 0)


if __name__ == "__main__":
    unittest.main()
