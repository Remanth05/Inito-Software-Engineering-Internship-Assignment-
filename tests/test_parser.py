import unittest

from crashcat.grouping import build_signature
from crashcat.parser import InvalidReport, ParsedReport, iter_reports_from_bytes

VALID_SAMPLE = """=== report r_001 ===
time: 2026-11-02T09:23:00Z
release: 4.1.0
user: u_100
device: Pixel 8 (Android 15)
crashed: yes

java.lang.IllegalArgumentException: Cannot round NaN value.
\tat kotlin.math.MathKt__MathJVMKt.roundToInt(MathJVM.kt:1166)
\tat org.example.app.MoodChart.drawAverage(MoodChart.kt:102)
"""


class ParserTests(unittest.TestCase):
    def test_valid_report_and_missing_user(self):
        no_user = VALID_SAMPLE.replace("user: u_100\n", "").replace("r_001", "r_002")
        items = list(iter_reports_from_bytes((VALID_SAMPLE + "\n" + no_user).encode("utf-8")))
        self.assertEqual(len(items), 2)
        self.assertIsInstance(items[0], ParsedReport)
        self.assertIsInstance(items[1], ParsedReport)
        self.assertEqual(items[0].user_id, "u_100")
        self.assertIsNone(items[1].user_id)
        self.assertTrue(items[0].crashed)

    def test_malformed_header_does_not_swallow_following_report(self):
        blob = (
            "=== report ===\n"
            "time: 2026-11-02T09:00:00Z\n"
            "release: 1.0.0\n"
            "device: Pixel 7\n"
            "crashed: yes\n\n"
            "java.io.IOException: closed\n\n"
            + VALID_SAMPLE
        )
        items = list(iter_reports_from_bytes(blob.encode("utf-8")))
        self.assertEqual(len(items), 2)
        self.assertIsInstance(items[0], InvalidReport)
        self.assertIsInstance(items[1], ParsedReport)
        self.assertEqual(items[1].report_id, "r_001")

    def test_invalid_timestamps_and_garbage_bodies(self):
        cases = [
            ("bad_month", "2026-13-45T99:00:00Z", "java.lang.RuntimeException: x\n\tat a.b.C.d(C.kt:1)"),
            ("truncated_time", "2026-11-04T", "java.lang.RuntimeException: x\n\tat a.b.C.d(C.kt:1)"),
            ("prose_time", "yesterday", "java.lang.RuntimeException: x\n\tat a.b.C.d(C.kt:1)"),
            ("html_body", "2026-11-02T09:00:00Z", "<html><body><h1>502 Bad Gateway</h1></body></html>"),
            ("empty_body", "2026-11-02T09:00:00Z", ""),
        ]
        parts = []
        for rid, ts, body in cases:
            parts.append(
                f"=== report {rid} ===\ntime: {ts}\nrelease: 1.0\ndevice: Pixel\ncrashed: yes\n\n{body}\n"
            )
        items = list(iter_reports_from_bytes("\n".join(parts).encode("utf-8")))
        self.assertEqual(len(items), len(cases))
        for item in items:
            self.assertIsInstance(item, InvalidReport)

    def test_missing_required_fields_rejected(self):
        for field in ("time", "release", "device", "crashed"):
            lines = [ln for ln in VALID_SAMPLE.splitlines() if not ln.startswith(f"{field}:")]
            items = list(iter_reports_from_bytes("\n".join(lines).encode("utf-8")))
            self.assertEqual(len(items), 1)
            self.assertIsInstance(items[0], InvalidReport, f"expected invalid when missing {field}")

    def test_bom_and_invalid_utf8_do_not_crash(self):
        raw = b"\xef\xbb\xbfpreamble garbage\n\xff\xfe\n" + VALID_SAMPLE.encode("utf-8")
        items = list(iter_reports_from_bytes(raw))
        self.assertEqual(len(items), 1)
        self.assertIsInstance(items[0], ParsedReport)

    def test_suppressed_exception_ignored_for_root_cause(self):
        blob = """=== report r_sup ===
time: 2026-11-02T09:00:00Z
release: 1.0.0
device: Pixel 7 (Android 14)
crashed: no

java.util.zip.ZipException: invalid entry compressed size (expected 100 but got 90 bytes)
\tat java.util.zip.ZipInputStream.readEnd(ZipInputStream.java:404)
\tat org.acme.backup.Importer.read(Importer.kt:81)
\tSuppressed: java.io.IOException: write failed: ENOSPC (No space left on device)
\t\tat libcore.io.IoBridge.write(IoBridge.java:651)
\t\t... 7 more
"""
        item = next(iter_reports_from_bytes(blob.encode("utf-8")))
        self.assertIsInstance(item, ParsedReport)
        sig = build_signature(item)
        self.assertEqual(sig.exc_simple, "ZipException")

    def test_multiline_exception_message_preserved(self):
        blob = """=== report r_ml ===
time: 2026-11-02T09:00:00Z
release: 1.0.0
device: Pixel 7 (Android 14)
crashed: no

org.acme.net.ApiException: HTTP 500 for GET https://api.acme.dev/v2/orders?cursor=abc123
{"error":"internal","request_id":"11111111-2222-3333-4444-555555555555"}
\tat org.acme.net.ApiClient.check(ApiClient.kt:42)
"""
        item = next(iter_reports_from_bytes(blob.encode("utf-8")))
        sig = build_signature(item)
        self.assertIn("HTTP 500", sig.msg_norm)
        self.assertIn("/v2/orders", sig.msg_norm)
        self.assertIn("error=internal", sig.msg_norm)
        self.assertNotIn("abc123", sig.msg_norm)

    def test_non_android_stack_formats_accepted(self):
        py_blob = """=== report r_py ===
time: 2026-11-02T09:00:00Z
release: 2.0.0
device: Linux
crashed: yes

ValueError: bad input
  File "app/service.py", line 42, in parse
"""
        dart_blob = """=== report r_dart ===
time: 2026-11-02T09:00:00Z
release: 2.0.0
device: iPhone 15 (iOS 18)
crashed: yes

StateError: Bad state: No element
#0      WalletService.balance (package:wallet/service.dart:19:7)
"""
        for blob in (py_blob, dart_blob):
            item = next(iter_reports_from_bytes(blob.encode("utf-8")))
            self.assertIsInstance(item, ParsedReport)


if __name__ == "__main__":
    unittest.main()
