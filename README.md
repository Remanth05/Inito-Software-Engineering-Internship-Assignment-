# Crash Report Categoriser (`crashcat`)

Groups messy mobile crash reports into stable issues, tracks each issue across weekly files (`new`, `ongoing`, `back`, `quiet`), and ranks issues by who is hurting right now.

Built with **Python 3.12 standard library only** — no third-party packages, no build step, and both a CLI and a lightweight local web viewer sharing the same SQLite state store.

## Environment used

- **OS:** Windows 11 (x64)
- **Runtime:** Python 3.12.10 (standard library only: `sqlite3`, `http.server`, `unittest`, `argparse`, etc.)

The code uses no platform-specific calls and runs the same way on macOS, Linux, and Windows (Python 3.10+ recommended).

## Install & setup

Clone the repository and make sure Python 3.10+ is installed:

```bash
git clone https://github.com/Remanth05/Inito-Software-Engineering-Internship-Assignment-.git
cd Inito-Software-Engineering-Internship-Assignment-
python --version
```

No `pip install` or virtual environment is required. (On Windows PowerShell, use `python` or `py -3`; on macOS/Linux, `python3` may be needed.)

## Running on the weekly files

### Option A: CLI

Reset first if you want a clean slate, then ingest weekly files in order:

```bash
python -m crashcat reset
python -m crashcat ingest path/to/reports-week1.txt
python -m crashcat ingest path/to/reports-week2.txt
python -m crashcat ingest path/to/reports-week3.txt
python -m crashcat ingest path/to/reports-week4.txt
```

You can also pass multiple files in one command (processed in order; add `-q` to print only the file summaries):

```bash
python -m crashcat ingest path/to/reports-week1.txt path/to/reports-week2.txt path/to/reports-week3.txt path/to/reports-week4.txt
```

Useful commands:

```bash
# View the ranked issue list (filter by status or text)
python -m crashcat list
python -m crashcat list --status back
python -m crashcat list --search "OutOfMemory"

# Inspect one issue (cumulative stats, weekly counts, releases, example stack trace)
python -m crashcat show <issue_id>

# View all reports attached to an issue (add --with-stack to include full traces)
python -m crashcat reports <issue_id> --all
python -m crashcat reports <issue_id> --limit 20 --offset 0 --with-stack

# Show processed file history and per-file counts
python -m crashcat files

# Clear all stored state and start from scratch
python -m crashcat reset

# Evaluate grouping accuracy against a labelled sample file
python -m crashcat eval path/to/labelled-sample.txt
```

State is persisted in `.crashcat/state.db` by default (override with `--db path/to/state.db` or the `CRASHCAT_DB` environment variable).

### Option B: Local web viewer

Start the local server:

```bash
python -m crashcat serve
```

Open `http://127.0.0.1:8000` in a browser. From there you can:

- Import or drag-and-drop weekly report files one after another (or select several at once to process in order).
- See the file processing summary (`added`, `duplicates`, `invalid`, total blocks) and status counts immediately after each file.
- Filter by status (`new`, `ongoing`, `back`, `quiet`) or search by ID, title, or exception.
- Click any issue to open its details: impact score, this-file vs cumulative counts, first/last seen timestamps, affected releases, reports-by-file breakdown, and example stack trace.
- Switch to the **All reports** tab to page through and expand every report attached to that issue.
- Click **Reset** to clear all imported files and issues.

Because both interfaces share `.crashcat/state.db`, you can ingest from the CLI and inspect in the web UI (or vice versa). Pass `--port` to change the port or `--db` to isolate a run.

## Running the tests

```bash
python -m unittest discover -s tests -v
```

The test suite covers:

- `tests/test_parser.py` — validation rules, malformed headers, invalid timestamps (including impossible dates like `2026-13-45`), garbage bodies, BOM/bad UTF-8, multiline messages, `Suppressed:` ignoring, and non-Android stack formats.
- `tests/test_grouping.py` — line shifts, helper extraction, class/method renames, coroutine lambda renumbering, `NPE` -> `requireNotNull`, recursion depth changes, `ConcurrentModificationException`, order independence, and negative cases (shared `BaseFragment.getBinding`, HTTP 401 vs 500, unrelated `Required value was null.`) using synthetic non-Driftwood app packages.
- `tests/test_lifecycle.py` — the four-week example from the assignment spec (`new`/`ongoing`/`quiet`/`back`), stable IDs, cumulative stats, anonymous user handling, in-file and cross-file duplicates, truncated-copy-before-valid-copy behavior, reset, and SQLite persistence.
- `tests/test_ranking.py` — retry loops vs widespread crashes, crash vs caught severity, active vs quiet ordering, and anonymous-only active issues.
- `tests/test_api.py` — end-to-end HTTP server flow (`ingest`, `state`, issue detail, paginated reports, `reset`).

## Assumptions

- **Report validity:** A report must start with `=== report <ID> ===` (non-empty ID), include non-empty `time`, `release`, `device`, and `crashed` (`yes` or `no`), parse `time` as a real ISO-8601 timestamp, and contain at least one stack frame line. Any extra header field (such as `issue_id` in `labelled-sample.txt`) is ignored during grouping.
- **Duplicates:** Checked only across *valid* reports, both within the current file and against previously ingested files. If a truncated/invalid block shares an ID with a valid report later in the file, the truncated block counts as invalid and the valid copy is still ingested.
- **Anonymous users:** Reports without `user` contribute to report counts and crash rates, never to unique user counts.
- **Empty / all-invalid files:** Importing a file with zero valid new reports still counts as the next processed file and transitions previously active issues to `quiet`.
- **Timestamps:** Normalized to UTC (`YYYY-MM-DDTHH:MM:SSZ`) for comparison and display; timestamps without an explicit offset are treated as UTC.
- **Week order:** Files are processed in the order they are ingested; statuses (`new`, `ongoing`, `back`, `quiet`) always reflect the latest processed file.
- **No app-specific hardcoding:** Third-party/framework prefixes are filtered generically so datasets from other apps behave consistently. Non-JVM stack formats (JS, Dart/Flutter, Python, iOS) are also accepted by the parser.

## How AI tools were used

I used an AI coding assistant (Google Antigravity) to accelerate exploratory analysis of the sample dataset, scaffold the modular Python implementation and local web UI, generate unit tests, and tighten the phrasing of `DESIGN.md` and `README.md`. All grouping heuristics, edge-case rules (such as ignoring `Suppressed:` sections, validating real calendar timestamps, handling truncated duplicate IDs, and separating shared `BaseFragment.getBinding` callers), evaluation metrics, and test results were verified directly by running the code against `labelled-sample.txt`, all four weekly files, and the unit test suite.
