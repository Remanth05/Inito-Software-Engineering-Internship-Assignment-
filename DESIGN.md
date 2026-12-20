# Design Notes

## 1. Same issue: how two reports are grouped

**Choice.** Each report is reduced to a normalized `ReportSignature`: the root-cause exception class and family, a scrubbed error message, and up to eight normalized app frames (falling back to non-noise framework/library frames when no app frames exist).

- **Root cause:** Walk `Caused by:` chains from innermost to outermost, skipping wrapper classes (`RuntimeException`, `ExecutionException`, `CompletionException`, `AndroidRuntimeException`, etc.) when a deeper concrete cause exists. `Suppressed:` sections are ignored so cleanup errors like `ENOSPC` on `close()` do not overwrite the real failure (`ZipException` in `BackupImporter.readEntry`).
- **App frames without hardcoding:** Standard JVM, Kotlin, Android, Jetpack, and common library prefixes (`okhttp3.`, `okio.`, `retrofit2.`, `com.squareup.`, etc.) are filtered out rather than matching a specific app package name, so the same logic applies to any app. Boilerplate dispatch frames (`Looper.loop`, `ActivityThread.main`, `Choreographer.doFrame`, coroutine schedulers) are stripped.
- **Normalization:** Line numbers, numeric coroutine/lambda suffixes (`$onTextChanged$1` -> `$onTextChanged`, `$lambda$3` -> `$lambda`), R8 synthetic names, and repeated recursion cycles are removed. Messages replace volatile values (UUIDs, byte counts, array bounds, object hashes, JSON `request_id`, query strings, resource hex IDs, JSONPath array indices, quoted date/time literals) while keeping diagnostic anchors like HTTP status codes, API paths, SQLite codes, and `NullPointerException` target method names.
- **Two-tier matching:** Tier 1 hashes `(exc_simple, msg_norm, primary_frames[:6])` for an O(1) lookup. Only on a miss does Tier 2 compare against indexed candidates (same `exc_family`, shared frame, or shared distinctive message hash) using explicit structural rules.

**Rejected.**
- *Exact stack-trace hashing:* splits a single bug every time a line number shifts, a coroutine renumbers, or a helper is extracted. In week 1 alone, `ImageLoader` OOM splits into three buckets (`readAll`, `decode`, `scale`).
- *Top-frame + exception-class only:* collapses unrelated bugs behind shared helpers (`BaseFragment.getBinding` from `ProfileFragment.onDestroyView` vs `SearchFragment.onResume`) and keeps renamed classes separate.
- *Embedding / fuzzy text similarity over raw traces:* hard to bound false merges, slow without external dependencies, and opaque when debugging why two reports collided.

**Evidence.** On `labelled-sample.txt` (500 reports, 37 labelled issues), this achieves pairwise precision **1.0000**, recall **1.0000**, F1 **1.0000**, ARI **1.0000**, and V-measure **1.0000** (0 splits, 0 merges). Across the four weekly files (24,410 valid reports), it converges on 40 issues while preserving separate entries for `BaseFragment.getBinding` callers, HTTP 401 vs 500, and both `DateTimeParseException` paths. `tests/test_grouping.py` verifies both merges and non-merges on synthetic packages outside Driftwood.

---

## 2. Importance: measuring what hurts the most people right now

**Choice.** Active issues (`new`, `ongoing`, `back`) always rank ahead of `quiet` issues. Active issues are scored using only the latest file's counts:

```text
score = cur_users * (1 + cur_crashed / cur_reports) * (1 + 0.1 * log10(cur_reports / cur_users + 1))
```

Unique affected users dominate the ranking. Crash rate scales severity linearly from `1.0` (all caught) to `2.0` (all hard crashes). Per-user repetition adds only a small logarithmic nudge. Quiet issues score `0.0` and sort beneath active issues by cumulative users, then cumulative reports. Anonymous-only active issues (`cur_users == 0`) stay above quiet issues without inflating user counts.

**Rejected.**
- *Sorting by report count:* lets a single user in a retry loop hijack the top of the triage queue.
- *Sorting by cumulative users:* keeps large fixed issues (`EntryType.fromString`, 526 users, fixed before week 4) pinned above active regressions (`PdfExporter.loadFonts`, 130 users in week 4).
- *Ignoring `crashed: yes/no`:* treats a caught `ApiException` or `DraftStore` retry warning the same as a fatal `NullPointerException` that kills the session.

**Evidence.** After week 4, `MoodWidgetRenderer.render` has **3,014 cumulative reports (886 in week 4)** — the highest report volume in the entire dataset after `FeedAdapter` — yet affects only **2 users**. Our formula ranks it **#35** (score `5.1`), behind widespread crashes like `FeedAdapter.bindEntry` (#1, 930 users, score `1920.9`) and `ImageLoader` OOM (#2, 608 users, score `1254.8`). The four quiet issues sit at #37–#40.

---

## 3. Identity: finding the existing issue after code moves or renames

**Choice.** Every issue gets an immutable ID (`iss_<8-hex>` from its first canonical signature hash, with a suffix if an unlikely collision occurs). When a new release changes the stack trace, Tier 2 tries to attach the new signature to an existing issue via:

1. **Same normalized call stack within an exception family** (`NULL_CHECK` links `NullPointerException` and `IllegalArgumentException: Required value was null.`, catching Kotlin `!!` -> `requireNotNull` changes at the same call site).
2. **Shared contiguous app-frame suffix (len >= 2)** or **2-frame overlap** with matching/similar message (catches extracted helper methods like `bindEntry` -> `bindAuthor` and varying leaf frames like `ImageLoader.readAll`/`decode`/`scale`).
3. **Distinctive message + shared caller frame** (catches class and method renames like `DraftStore.autosave` -> `DraftRepository.persistDraft` when both still come from `EditorViewModel.onTextChanged` and carry `"Draft <UUID> already committed"`). Generic messages like `"Required value was null."` are explicitly excluded so unrelated sites never merge.
4. **Same-method `ConcurrentModificationException`**, except on `Base*` classes or `get*` accessors, since collection-mutation races belong to the mutating method rather than whichever caller entered it.

Once matched, the new signature is registered in `issue_signatures` pointing to the existing `issue_id`, so every subsequent report with the new release's trace resolves directly in Tier 1.

**Rejected.**
- *Fuzzy matching without a caller/frame anchor:* merging purely on message text collapses unrelated `Required value was null.` and `lateinit property binding` crashes.
- *Full re-clustering on every import:* changes historical IDs when new data arrives, breaking the stable-ID contract and week-over-week tracking.

**Evidence.** Across weeks 1–4, `FeedAdapter.bindEntry` -> `bindAuthor` keeps one ID (`iss_ad93337a`, `[953, 1012, 972, 1046]`), `DraftStore.autosave` -> `DraftRepository.persistDraft` keeps one ID (`iss_d87ed2d1`, `[225, 275, 220, 247]`), `SyncWorker.mergeRemote` stays unified across `NPE` -> `requireNotNull` (`iss_c4a4ce3f`, `[172, 193, 149, 164]`), and `ThemeManager.apply` transitions cleanly `new` (W1) -> `quiet` (W2) -> `back` (W3) -> `ongoing` (W4).

*Known limitation:* if a release simultaneously renames every frame on the stack (including callers) *and* uses a generic error message, or changes obfuscated ProGuard/R8 names without a mapping file, it will start a new issue.

---

## 4. Scale: what breaks first at 1,000x

On the four sample files (53 MB raw, 24,410 valid reports), full ingestion takes **11.10 s** and produces a **71.5 MB** SQLite database (~2.9 KB/report). At 1,000x (~24.4M reports, ~53 GB raw, ~71 GB DB), these fail in order:

1. **Web upload buffering (fails immediately for single large files).** `POST /api/ingest` calls `self.rfile.read(length)` into memory before parsing. A multi-gigabyte upload would OOM the server before the first line is parsed. *Fix:* stream the request body directly into the parser (or spool to disk / object storage).
2. **In-memory `seen_ids` set and per-file write transaction.** Loading all historical `report_id` values into a Python `set` grows linearly forever (several GB at 24M+ IDs, tens of GB across months). *Fix:* back deduplication with an indexed key-value/SQL table or partitioned Bloom filter + exact lookup on recent weeks, and commit in batches (e.g., 5,000 reports) rather than one giant transaction.
3. **Full `issue_users` exact set and `GROUP BY`.** Maintaining an exact `(issue_id, user_id)` join table and running `SELECT issue_id, COUNT(*) FROM issue_users GROUP BY issue_id` after every file becomes both the dominant storage cost and a full-table scan. *Fix:* use HyperLogLog sketches for approximate distinct user counts on huge issues (keeping exact sets only below a threshold or inside a bounded window).
4. **Raw stack trace storage & single-writer SQLite.** Storing every duplicate stack trace verbatim accounts for most of the ~2.9 KB/report footprint. *Fix:* store unique stack traces compressed/content-addressed (referencing them by hash from `reports`), keep older raw reports in cold storage (Parquet/S3), and move off single-file SQLite to Postgres/ClickHouse if concurrent ingestion or multi-user triage is needed.
