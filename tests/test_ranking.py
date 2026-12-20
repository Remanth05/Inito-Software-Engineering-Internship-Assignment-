import unittest

from crashcat.ranking import compute_importance, sort_key


def _iss(iid: str, status: str, cu: int, cr: int, cc: int, tu: int = 0, tr: int = 0) -> dict:
    return {
        "issue_id": iid,
        "status": status,
        "cur_users": cu,
        "cur_reports": cr,
        "cur_crashed_reports": cc,
        "total_users": tu or cu,
        "total_reports": tr or cr,
        "score": compute_importance(status, cu, cr, cc),
    }


class RankingTests(unittest.TestCase):
    def test_widespread_crash_outranks_retry_loop(self):
        loop = _iss("loop", "ongoing", cu=2, cr=500, cc=500)
        broad = _iss("broad", "ongoing", cu=200, cr=210, cc=210)
        ordered = sorted([loop, broad], key=sort_key)
        self.assertEqual([i["issue_id"] for i in ordered], ["broad", "loop"])

    def test_hard_crash_outranks_caught_error_with_same_users(self):
        caught = _iss("caught", "ongoing", cu=100, cr=100, cc=0)
        crash = _iss("crash", "ongoing", cu=100, cr=100, cc=100)
        ordered = sorted([caught, crash], key=sort_key)
        self.assertEqual([i["issue_id"] for i in ordered], ["crash", "caught"])

    def test_active_issue_outranks_quiet_issue(self):
        quiet_huge = _iss("quiet", "quiet", cu=0, cr=0, cc=0, tu=2000, tr=5000)
        active_small = _iss("active", "new", cu=5, cr=5, cc=5)
        ordered = sorted([quiet_huge, active_small], key=sort_key)
        self.assertEqual([i["issue_id"] for i in ordered], ["active", "quiet"])

    def test_anonymous_only_active_ranks_between_user_active_and_quiet(self):
        quiet = _iss("quiet", "quiet", cu=0, cr=0, cc=0, tu=500, tr=500)
        anon = _iss("anon", "new", cu=0, cr=10, cc=10, tu=0, tr=10)
        known = _iss("known", "ongoing", cu=1, cr=1, cc=1)
        ordered = sorted([quiet, anon, known], key=sort_key)
        self.assertEqual([i["issue_id"] for i in ordered], ["known", "anon", "quiet"])


if __name__ == "__main__":
    unittest.main()
