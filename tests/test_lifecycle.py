import os
import tempfile
import unittest

from crashcat.store import CrashStore

TRACE_A = """java.lang.IllegalArgumentException: Cannot round NaN value.
\tat kotlin.math.MathKt__MathJVMKt.roundToInt(MathJVM.kt:1166)
\tat com.example.journal.MoodChart.drawAverage(MoodChart.kt:102)"""

TRACE_B = """java.net.SocketTimeoutException: timeout
\tat com.example.journal.SyncClient.push(SyncClient.kt:88)"""


def _rep(rid: str, time: str, release: str, trace: str, user: str | None = "u_1", crashed: str = "yes") -> str:
    user_line = f"user: {user}\n" if user is not None else ""
    return (
        f"=== report {rid} ===\n"
        f"time: {time}\n"
        f"release: {release}\n"
        f"{user_line}"
        f"device: Pixel 8 (Android 15)\n"
        f"crashed: {crashed}\n\n"
        f"{trace}\n\n"
    )


class LifecycleTests(unittest.TestCase):
    def test_appendix_four_week_lifecycle_and_stable_ids(self):
        store = CrashStore(":memory:")
        try:
            w1 = _rep("r_01", "2026-11-02T09:00:00Z", "1.0.0", TRACE_A, user="u_1")
            w2 = (
                _rep("r_02", "2026-11-09T09:00:00Z", "1.1.0", TRACE_A, user="u_2")
                + _rep("r_03", "2026-11-10T09:00:00Z", "1.1.0", TRACE_B, user="u_3", crashed="no")
            )
            w3 = _rep("r_04", "2026-11-16T09:00:00Z", "1.2.0", TRACE_B, user="u_3", crashed="no")
            w4 = _rep("r_05", "2026-11-23T09:00:00Z", "1.3.0", TRACE_A, user="u_1")

            def statuses():
                return {i["exc_type"]: (i["issue_id"], i["status"]) for i in store.list_issues()}

            store.ingest_bytes("week1.txt", w1.encode())
            s1 = statuses()
            id_a = s1["IllegalArgumentException"][0]
            self.assertEqual(s1["IllegalArgumentException"][1], "new")

            store.ingest_bytes("week2.txt", w2.encode())
            s2 = statuses()
            id_b = s2["SocketTimeoutException"][0]
            self.assertEqual(s2["IllegalArgumentException"], (id_a, "ongoing"))
            self.assertEqual(s2["SocketTimeoutException"][1], "new")

            store.ingest_bytes("week3.txt", w3.encode())
            s3 = statuses()
            self.assertEqual(s3["IllegalArgumentException"], (id_a, "quiet"))
            self.assertEqual(s3["SocketTimeoutException"], (id_b, "ongoing"))

            store.ingest_bytes("week4.txt", w4.encode())
            s4 = statuses()
            self.assertEqual(s4["IllegalArgumentException"], (id_a, "back"))
            self.assertEqual(s4["SocketTimeoutException"], (id_b, "quiet"))

            # Verify cumulative counts and timestamps
            issue_a = store.get_issue(id_a)
            self.assertEqual(issue_a["total_reports"], 3)
            self.assertEqual(issue_a["total_users"], 2)  # u_1 appeared twice, u_2 once
            self.assertEqual(issue_a["cur_reports"], 1)
            self.assertEqual(issue_a["cur_users"], 1)
            self.assertEqual(issue_a["first_seen"], "2026-11-02T09:00:00Z")
            self.assertEqual(issue_a["last_seen"], "2026-11-23T09:00:00Z")
            self.assertEqual(issue_a["releases"], ["1.0.0", "1.1.0", "1.3.0"])
        finally:
            store.close()

    def test_duplicates_in_file_and_across_files_excluded(self):
        store = CrashStore(":memory:")
        try:
            w1 = _rep("r_01", "2026-11-02T09:00:00Z", "1.0.0", TRACE_A, user="u_1") * 2
            s1 = store.ingest_bytes("week1.txt", w1.encode())
            self.assertEqual((s1.added, s1.duplicates, s1.invalid), (1, 1, 0))

            w2 = (
                _rep("r_01", "2026-11-02T09:00:00Z", "1.0.0", TRACE_A, user="u_1")
                + _rep("r_02", "2026-11-09T09:00:00Z", "1.0.0", TRACE_A, user="u_2")
            )
            s2 = store.ingest_bytes("week2.txt", w2.encode())
            self.assertEqual((s2.added, s2.duplicates, s2.invalid), (1, 1, 0))
            self.assertEqual(store.list_issues()[0]["total_reports"], 2)
        finally:
            store.close()

    def test_invalid_copy_does_not_block_later_valid_copy_with_same_id(self):
        truncated = "=== report r_99 ===\ntime: 2026-11-02T09:00:00Z\nrelease: 1.0.0\ndevice: Pixel\n\n"
        valid = _rep("r_99", "2026-11-02T09:00:00Z", "1.0.0", TRACE_A, user="u_1")
        store = CrashStore(":memory:")
        try:
            s = store.ingest_bytes("week1.txt", (truncated + valid).encode())
            self.assertEqual((s.added, s.duplicates, s.invalid), (1, 0, 1))
        finally:
            store.close()

    def test_anonymous_reports_count_only_toward_reports(self):
        blob = (
            _rep("r_1", "2026-11-02T09:00:00Z", "1.0.0", TRACE_A, user=None)
            + _rep("r_2", "2026-11-02T10:00:00Z", "1.0.0", TRACE_A, user=None)
            + _rep("r_3", "2026-11-02T11:00:00Z", "1.0.0", TRACE_A, user="u_1")
        )
        store = CrashStore(":memory:")
        try:
            store.ingest_bytes("week1.txt", blob.encode())
            iss = store.list_issues()[0]
            self.assertEqual(iss["total_reports"], 3)
            self.assertEqual(iss["total_users"], 1)
        finally:
            store.close()

    def test_empty_file_advances_status_to_quiet(self):
        store = CrashStore(":memory:")
        try:
            store.ingest_bytes("w1.txt", _rep("r_1", "2026-11-02T09:00:00Z", "1.0.0", TRACE_A).encode())
            store.ingest_bytes("w2.txt", b"")
            self.assertEqual(store.list_issues()[0]["status"], "quiet")
        finally:
            store.close()

    def test_reset_and_disk_persistence(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "state.db")
            s1 = CrashStore(db_path)
            s1.ingest_bytes("w1.txt", _rep("r_1", "2026-11-02T09:00:00Z", "1.0.0", TRACE_A).encode())
            s1.close()

            s2 = CrashStore(db_path)
            self.assertEqual(len(s2.list_issues()), 1)
            s2.reset()
            self.assertEqual(len(s2.list_issues()), 0)
            self.assertEqual(len(s2.list_files()), 0)
            # Previously seen report ID is accepted again after reset.
            res = s2.ingest_bytes("w1.txt", _rep("r_1", "2026-11-02T09:00:00Z", "1.0.0", TRACE_A).encode())
            self.assertEqual(res.added, 1)
            self.assertEqual(res.duplicates, 0)
            s2.close()


if __name__ == "__main__":
    unittest.main()
