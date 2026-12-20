import unittest

from crashcat.grouping import MATCH_THRESHOLD, build_signature, match_score
from crashcat.parser import iter_reports_from_bytes
from crashcat.store import CrashStore


def _make_report(rid: str, release: str, trace: str, crashed: str = "yes", user: str = "u_1") -> bytes:
    return (
        f"=== report {rid} ===\n"
        f"time: 2026-11-02T10:00:00Z\n"
        f"release: {release}\n"
        f"user: {user}\n"
        f"device: Pixel 8 (Android 15)\n"
        f"crashed: {crashed}\n\n"
        f"{trace.strip()}\n\n"
    ).encode("utf-8")


def _sig(trace: str, release: str = "1.0.0"):
    item = next(iter_reports_from_bytes(_make_report("r_x", release, trace)))
    return build_signature(item)


class GroupingTests(unittest.TestCase):
    def test_line_number_shift_same_issue(self):
        t1 = """java.lang.IllegalArgumentException: Cannot round NaN value.
\tat kotlin.math.MathKt__MathJVMKt.roundToInt(MathJVM.kt:1166)
\tat org.acme.wallet.Chart.draw(Chart.kt:102)"""
        t2 = """java.lang.IllegalArgumentException: Cannot round NaN value.
\tat kotlin.math.MathKt__MathJVMKt.roundToInt(MathJVM.kt:1180)
\tat org.acme.wallet.Chart.draw(Chart.kt:145)"""
        self.assertGreaterEqual(match_score(_sig(t1), _sig(t2)), MATCH_THRESHOLD)

    def test_extracted_helper_merges_in_either_order(self):
        old_rel = """java.lang.NullPointerException: Attempt to invoke virtual method 'java.lang.String org.acme.shop.Item.getTitle()' on a null object reference
\tat org.acme.shop.CartAdapter.bindItem(CartAdapter.kt:88)
\tat org.acme.shop.CartAdapter.onBindViewHolder(CartAdapter.kt:61)"""
        new_rel = """java.lang.NullPointerException: Attempt to invoke virtual method 'java.lang.String org.acme.shop.Item.getTitle()' on a null object reference
\tat org.acme.shop.CartAdapter.bindTitle(CartAdapter.kt:125)
\tat org.acme.shop.CartAdapter.bindItem(CartAdapter.kt:109)
\tat org.acme.shop.CartAdapter.onBindViewHolder(CartAdapter.kt:82)"""
        self.assertGreaterEqual(match_score(_sig(old_rel), _sig(new_rel)), MATCH_THRESHOLD)
        self.assertGreaterEqual(match_score(_sig(new_rel), _sig(old_rel)), MATCH_THRESHOLD)

    def test_renamed_class_and_method_with_shared_caller_merges(self):
        old_rel = """java.lang.IllegalStateException: Order 09a9025e-6c10-2eb0-8758-9da865c6beb5 already finalized
\tat org.acme.checkout.DraftStore.autosave(DraftStore.kt:73)
\tat org.acme.checkout.CheckoutVM$onSubmit$1.invokeSuspend(CheckoutVM.kt:96)"""
        new_rel = """java.lang.IllegalStateException: Order f4d2025e-1111-2eb0-8758-000000000001 already finalized
\tat org.acme.checkout.DraftRepository.persist(DraftRepository.kt:81)
\tat org.acme.checkout.CheckoutVM$onSubmit$2.invokeSuspend(CheckoutVM.kt:102)"""
        self.assertGreaterEqual(match_score(_sig(old_rel), _sig(new_rel)), MATCH_THRESHOLD)

    def test_kotlin_null_assertion_to_require_not_null_merges(self):
        npe = """java.lang.NullPointerException
\tat io.nordic.fitness.sync.WorkoutSync.merge(WorkoutSync.kt:127)
\tat io.nordic.fitness.sync.WorkoutSync.run(WorkoutSync.kt:41)"""
        req = """java.lang.IllegalArgumentException: Required value was null.
\tat io.nordic.fitness.sync.WorkoutSync.merge(WorkoutSync.kt:158)
\tat io.nordic.fitness.sync.WorkoutSync.run(WorkoutSync.kt:72)"""
        self.assertGreaterEqual(match_score(_sig(npe), _sig(req)), MATCH_THRESHOLD)

    def test_same_required_value_null_at_different_locations_stays_separate(self):
        a = """java.lang.IllegalArgumentException: Required value was null.
\tat io.nordic.fitness.sync.WorkoutSync.merge(WorkoutSync.kt:158)"""
        b = """java.lang.IllegalArgumentException: Required value was null.
\tat io.nordic.fitness.alerts.AlarmScheduler.set(AlarmScheduler.kt:52)"""
        self.assertEqual(match_score(_sig(a), _sig(b)), 0.0)

    def test_shared_base_fragment_getter_different_callers_stays_separate(self):
        a = """kotlin.UninitializedPropertyAccessException: lateinit property binding has not been initialized
\tat kotlin.jvm.internal.Intrinsics.throwUninitializedPropertyAccessException(Intrinsics.java:128)
\tat uk.co.parcel.ui.BaseFragment.getBinding(BaseFragment.kt:22)
\tat uk.co.parcel.profile.ProfileFragment.onDestroyView(ProfileFragment.kt:64)"""
        b = """kotlin.UninitializedPropertyAccessException: lateinit property binding has not been initialized
\tat kotlin.jvm.internal.Intrinsics.throwUninitializedPropertyAccessException(Intrinsics.java:130)
\tat uk.co.parcel.ui.BaseFragment.getBinding(BaseFragment.kt:22)
\tat uk.co.parcel.search.SearchFragment.onResume(SearchFragment.kt:41)"""
        self.assertEqual(match_score(_sig(a), _sig(b)), 0.0)

    def test_http_401_and_500_stay_separate(self):
        e401 = """org.acme.net.ApiException: HTTP 401 for GET https://api.acme.dev/v2/me
\tat org.acme.net.ApiClient.check(ApiClient.kt:71)
\tat org.acme.sync.Api.profile(Api.kt:20)"""
        e500 = """org.acme.net.ApiException: HTTP 500 for GET https://api.acme.dev/v2/orders?since=12345
\tat org.acme.net.ApiClient.check(ApiClient.kt:71)
\tat org.acme.sync.Api.orders(Api.kt:40)"""
        self.assertEqual(match_score(_sig(e401), _sig(e500)), 0.0)

    def test_varying_leaf_frames_under_shared_caller_suffix_merge(self):
        a = """java.lang.OutOfMemoryError: Failed to allocate a 36725862 byte allocation with 5 free bytes
\tat java.util.Arrays.copyOf(Arrays.java:3584)
\tat org.acme.media.Loader.readAll(Loader.kt:172)
\tat org.acme.media.Loader.decode(Loader.kt:96)
\tat org.acme.media.Cache.load(Cache.kt:52)
\tat org.acme.feed.Thumb.bind(Thumb.kt:40)"""
        b = """java.lang.OutOfMemoryError: Failed to allocate a 15235054 byte allocation with 9 free bytes
\tat android.graphics.BitmapFactory.nativeDecodeStream(Native Method)
\tat org.acme.media.Loader.decode(Loader.kt:103)
\tat org.acme.media.Cache.load(Cache.kt:72)
\tat org.acme.feed.Thumb.bind(Thumb.kt:70)"""
        self.assertGreaterEqual(match_score(_sig(a), _sig(b)), MATCH_THRESHOLD)

    def test_concurrent_modification_in_same_method_merges_across_callers(self):
        a = """java.util.ConcurrentModificationException
\tat java.util.ArrayList$Itr.checkForComodification(ArrayList.java:1050)
\tat org.acme.cache.ItemCache.prune(ItemCache.kt:58)
\tat org.acme.feed.FeedVM$refresh$1.invokeSuspend(FeedVM.kt:77)"""
        b = """java.util.ConcurrentModificationException
\tat java.util.ArrayList$Itr.checkForComodification(ArrayList.java:1050)
\tat org.acme.cache.ItemCache.prune(ItemCache.kt:81)
\tat org.acme.cache.ItemCache.put(ItemCache.kt:54)
\tat org.acme.sync.Worker.apply(Worker.kt:118)"""
        self.assertGreaterEqual(match_score(_sig(a), _sig(b)), MATCH_THRESHOLD)

    def test_recursion_depth_change_produces_same_issue(self):
        shallow = """java.lang.StackOverflowError: stack size 8192KB
\tat org.acme.tree.Node.visit(Node.kt:10)
\tat org.acme.tree.Node.flatten(Node.kt:20)
\tat org.acme.tree.Node.visit(Node.kt:10)
\tat org.acme.tree.Node.flatten(Node.kt:20)"""
        deep = """java.lang.StackOverflowError: stack size 8192KB
\tat org.acme.tree.Node.visit(Node.kt:10)
\tat org.acme.tree.Node.flatten(Node.kt:20)""" * 1
        deep += "\n\tat org.acme.tree.Node.visit(Node.kt:10)\n\tat org.acme.tree.Node.flatten(Node.kt:20)" * 3
        self.assertEqual(_sig(shallow).canonical_hash(), _sig(deep).canonical_hash())

    def test_store_groups_other_app_correctly_in_reverse_release_order(self):
        old_rep = _make_report(
            "r_old",
            "1.0.0",
            """java.lang.NullPointerException: Attempt to invoke virtual method 'java.lang.String io.other.User.getEmail()' on a null object reference
\tat io.other.ui.ListAdapter.bindRow(ListAdapter.kt:50)
\tat io.other.ui.ListAdapter.onBindViewHolder(ListAdapter.kt:30)""",
        )
        new_rep = _make_report(
            "r_new",
            "2.0.0",
            """java.lang.NullPointerException: Attempt to invoke virtual method 'java.lang.String io.other.User.getEmail()' on a null object reference
\tat io.other.ui.ListAdapter.bindEmail(ListAdapter.kt:99)
\tat io.other.ui.ListAdapter.bindRow(ListAdapter.kt:64)
\tat io.other.ui.ListAdapter.onBindViewHolder(ListAdapter.kt:40)""",
        )
        store = CrashStore(":memory:")
        try:
            store.ingest_bytes("week2.txt", new_rep)
            store.ingest_bytes("week1.txt", old_rep)
            issues = store.list_issues()
            self.assertEqual(len(issues), 1)
            self.assertEqual(issues[0]["total_reports"], 2)
            self.assertEqual(issues[0]["releases"], ["1.0.0", "2.0.0"])
        finally:
            store.close()


if __name__ == "__main__":
    unittest.main()
