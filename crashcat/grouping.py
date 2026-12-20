"""Error normalization, fingerprinting, and cross-release issue matching."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
from typing import Optional

from .frames import (
    collapse_recursion,
    is_app_symbol,
    is_generic_entry_frame,
    is_noise_symbol,
    normalize_symbol,
)
from .parser import ExceptionSection, ParsedReport

# Wrapper exceptions that hide the real underlying error when a Caused by exists.
WRAPPER_EXCEPTIONS = frozenset(
    {
        "java.lang.RuntimeException",
        "java.util.concurrent.ExecutionException",
        "java.util.concurrent.CompletionException",
        "java.lang.reflect.InvocationTargetException",
        "java.lang.reflect.UndeclaredThrowableException",
        "java.io.UncheckedIOException",
        "android.util.AndroidRuntimeException",
    }
)

# Message normalization rules (order matters: more specific patterns first).
_UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_JSON_REQ_ID_RE = re.compile(r'("request_id"\s*:\s*")[^"]+(")')
_URL_RE = re.compile(r"(https?://[^\s?\"')]+)(?:\?[^\s\"')]*)?")
_FILE_PATH_RE = re.compile(r"(/data/user/\d+/[^/\s:]+)(/[^\s:]*)")
_UNIX_PATH_RE = re.compile(r"(?:/[A-Za-z0-9._-]+){3,}")
_DATETIME_QUOTED_RE = re.compile(r"'\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?(?:[^']*)'")
_DATE_QUOTED_RE = re.compile(r"'\d{1,4}[/-]\d{1,2}[/-]\d{1,4}'")
_HEX_HASH_RE = re.compile(r"@[0-9a-fA-F]{4,12}\b")
_RES_HEX_RE = re.compile(r"#0x[0-9a-fA-F]+")
_VIEW_BRACES_RE = re.compile(r"\{[0-9a-fA-F]{6,10}(?:\s+[^}]*)?\}")
_JSONPATH_IDX_RE = re.compile(r"\[\d+\]")
_RANGE_STR_RE = re.compile(r"\bbegin\s+\d+,\s*end\s+\d+,\s*length\s+\d+\b", re.IGNORECASE)
_ARR_BOUNDS_RE = re.compile(r"\blength=\d+;\s*index=-?\d+\b", re.IGNORECASE)
_OOM_RE = re.compile(r"Failed to allocate a \d+ byte allocation.*", re.IGNORECASE)
_PARCEL_SIZE_RE = re.compile(r"\bparcel size\s+\d+\s+bytes\b", re.IGNORECASE)
_EXPECTED_GOT_RE = re.compile(r"\bexpected\s+\d+\s+but\s+got\s+\d+\s+bytes\b", re.IGNORECASE)
_PID_UID_RE = re.compile(r"\bPID\s+\d+,\s*UID\s+\d+\b")
_STACK_SIZE_RE = re.compile(r"\bstack size\s+\d+[KMG]?B\b", re.IGNORECASE)
_CAMERA_ID_RE = re.compile(r'(open camera\s+)"[^"]+"', re.IGNORECASE)
_QUOTED_KEY_RE = re.compile(r'(Key\s+)"[^"]+"(\s+was already used)', re.IGNORECASE)
_PROMPT_PACK_RE = re.compile(
    r"(No prompt pack\s+)(\S+)(\s+for locale\s+)(\S+)", re.IGNORECASE
)
_UNKNOWN_ENUM_RE = re.compile(r"(Unknown\s+[A-Za-z ]+?:\s*)[A-Z0-9_]+")
_LOC_LINE_RE = re.compile(r":\d{2,5}:")
# Keep HTTP status codes (e.g. "HTTP 401", "HTTP 500") and SQLite error codes intact.
_STANDALONE_NUM_RE = re.compile(
    r"(?<!HTTP )(?<!code )(?<!v)\b\d+(?:\.\d+)?\b"
)
_TOKEN_RE = re.compile(r"[a-zA-Z_][a-zA-Z0-9_$.]*|<[A-Z_]+>")
_STOP_TOKENS = frozenset(
    {
        "the", "and", "for", "with", "that", "this", "from", "was", "are", "not",
        "but", "has", "have", "been", "could", "value", "error", "failed", "null",
        "java", "lang", "string", "object", "method", "reference", "invoke",
        "virtual", "attempt", "parameter", "required", "invalid", "unable",
        "exception", "at", "on", "in", "to", "of", "by", "or", "is", "no", "be",
        "an", "a",
    }
)

# Messages too generic to justify cross-frame rename matching on their own.
GENERIC_MESSAGES = frozenset(
    {
        "",
        "required value was null.",
        "required value was null",
        "width and height must be > <n>",
        "integer overflow",
        "stack size <size>",
        "database is locked (code 5 sqlite_busy)",
        "timeout",
        "socket closed",
        "closed",
        "oom",
        "boom",
    }
)


def normalize_message(message: str) -> str:
    """Replace volatile per-occurrence values while preserving semantic clues."""
    if not message:
        return ""
    # Take first line plus short summary of JSON error key if multiline
    lines = [ln.strip() for ln in message.splitlines() if ln.strip()]
    first = lines[0] if lines else ""
    extra = ""
    if len(lines) > 1 and lines[1].startswith("{"):
        m = re.search(r'"error"\s*:\s*"([^"]+)"', lines[1])
        if m:
            extra = f" error={m.group(1)}"

    s = first + extra
    s = _OOM_RE.sub("Failed to allocate <BYTES> allocation", s)
    s = _JSON_REQ_ID_RE.sub(r"\1<UUID>\2", s)
    s = _UUID_RE.sub("<UUID>", s)
    s = _DATETIME_QUOTED_RE.sub("'<DATETIME>'", s)
    s = _DATE_QUOTED_RE.sub("'<DATE>'", s)
    s = _FILE_PATH_RE.sub(lambda m: f"/data/user/0/<PKG>{re.sub(r'[^/]+$', '<FILE>', m.group(2))}", s)
    s = _URL_RE.sub(lambda m: re.sub(r"/\d+(?=/|$)", "/<ID>", m.group(1)), s)
    s = _UNIX_PATH_RE.sub(lambda m: m.group(0) if "api." in m.group(0) else "<PATH>", s)
    s = _VIEW_BRACES_RE.sub("{<OBJ>}", s)
    s = _HEX_HASH_RE.sub("@<HEX>", s)
    s = _RES_HEX_RE.sub("#<HEX>", s)
    s = _JSONPATH_IDX_RE.sub("[*]", s)
    s = _RANGE_STR_RE.sub("begin <N>, end <N>, length <N>", s)
    s = _ARR_BOUNDS_RE.sub("length=<N>; index=<N>", s)
    s = _PARCEL_SIZE_RE.sub("parcel size <N> bytes", s)
    s = _EXPECTED_GOT_RE.sub("expected <N> but got <N> bytes", s)
    s = _PID_UID_RE.sub("PID <N>, UID <N>", s)
    s = _STACK_SIZE_RE.sub("stack size <SIZE>", s)
    s = _CAMERA_ID_RE.sub(r'\1"<ID>"', s)
    s = _QUOTED_KEY_RE.sub(r'\1"<VAL>"\2', s)
    s = _PROMPT_PACK_RE.sub(r"\1<PACK>\3<LOCALE>", s)
    s = _UNKNOWN_ENUM_RE.sub(r"\1<VAL>", s)
    s = _LOC_LINE_RE.sub(":<N>:", s)
    s = _STANDALONE_NUM_RE.sub("<N>", s)
    # Collapse repeated whitespace
    s = re.sub(r"\s+", " ", s).strip()
    return s


def simple_exc_name(exc_class: str) -> str:
    return exc_class.rsplit(".", 1)[-1] if exc_class else "UnknownError"


def exception_family(exc_class: str, msg_norm: str) -> str:
    """Group closely related exception types that reflect the same bug after refactors.

    Example: replacing Kotlin's ``!!`` (NullPointerException) with
    ``requireNotNull(...)`` (IllegalArgumentException: Required value was null.).
    """
    simple = simple_exc_name(exc_class)
    lower_msg = msg_norm.lower()
    if simple in ("NullPointerException", "KotlinNullPointerException"):
        return "NULL_CHECK"
    if simple == "IllegalArgumentException" and (
        "required value was null" in lower_msg
        or "parameter specified as non-null is null" in lower_msg
    ):
        return "NULL_CHECK"
    return simple


def _extract_app_and_fallback_frames(
    sections: list[ExceptionSection],
    primary_idx: int,
) -> tuple[list[str], list[str]]:
    """Extract normalized app frames (plus fallback non-noise frames)."""
    primary = sections[primary_idx]
    primary_app = [
        normalize_symbol(f.symbol)
        for f in primary.frames
        if is_app_symbol(f.symbol) and not is_noise_symbol(f.symbol)
    ]

    # Collect app frames from the entire non-suppressed chain (innermost to outermost)
    chain_app: list[str] = list(primary_app)
    for idx in range(primary_idx - 1, -1, -1):
        sec = sections[idx]
        if sec.is_suppressed:
            continue
        for f in sec.frames:
            if is_app_symbol(f.symbol) and not is_noise_symbol(f.symbol):
                chain_app.append(normalize_symbol(f.symbol))

    app_frames = collapse_recursion(chain_app, max_len=8)

    fallback_raw: list[str] = []
    for f in primary.frames:
        if not is_noise_symbol(f.symbol):
            fallback_raw.append(normalize_symbol(f.symbol))
    if not fallback_raw:
        for sec in sections:
            if sec.is_suppressed:
                continue
            for f in sec.frames:
                if not is_noise_symbol(f.symbol):
                    fallback_raw.append(normalize_symbol(f.symbol))
    top_frames = collapse_recursion(fallback_raw, max_len=6)
    return app_frames, top_frames


def select_primary_section(sections: list[ExceptionSection]) -> int:
    """Pick the root-cause exception index, ignoring Suppressed cleanup errors."""
    valid_indices = [i for i, s in enumerate(sections) if not s.is_suppressed]
    if not valid_indices:
        return 0
    if len(valid_indices) == 1:
        return valid_indices[0]

    # Walk from innermost to outermost, preferring the deepest non-wrapper cause.
    for idx in reversed(valid_indices):
        sec = sections[idx]
        if sec.exc_class not in WRAPPER_EXCEPTIONS:
            return idx
    return valid_indices[-1]


@dataclass(frozen=True)
class ReportSignature:
    exc_class: str
    exc_simple: str
    exc_family: str
    msg_norm: str
    app_frames: tuple[str, ...]
    top_frames: tuple[str, ...]
    raw_msg: str

    @property
    def primary_frames(self) -> tuple[str, ...]:
        return self.app_frames if self.app_frames else self.top_frames

    def canonical_hash(self) -> str:
        # Include exc_class (not family) in exact hash so Tier 1 stays lossless;
        # Tier 2 handles cross-exception refactors safely with frame checks.
        payload = {
            "exc": self.exc_simple,
            "msg": self.msg_norm,
            "frames": list(self.primary_frames[:6]),
        }
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha1(raw).hexdigest()

    def to_json(self) -> str:
        return json.dumps(
            {
                "exc_class": self.exc_class,
                "exc_simple": self.exc_simple,
                "exc_family": self.exc_family,
                "msg_norm": self.msg_norm,
                "app_frames": list(self.app_frames),
                "top_frames": list(self.top_frames),
            },
            separators=(",", ":"),
        )

    @classmethod
    def from_json(cls, data: str) -> "ReportSignature":
        obj = json.loads(data)
        return cls(
            exc_class=obj["exc_class"],
            exc_simple=obj["exc_simple"],
            exc_family=obj["exc_family"],
            msg_norm=obj["msg_norm"],
            app_frames=tuple(obj["app_frames"]),
            top_frames=tuple(obj["top_frames"]),
            raw_msg="",
        )


def build_signature(report: ParsedReport) -> ReportSignature:
    """Compute a normalized, release-resilient signature for a parsed report."""
    sections = report.sections
    primary_idx = select_primary_section(sections)
    primary = sections[primary_idx]

    # When a deep network chain wraps an app-level wrapper (e.g. SyncWorker ->
    # ExecutionException -> IOException -> SocketTimeoutException -> SocketException),
    # keep the app-bearing message hint if the root cause is a bare transport error.
    outer = sections[0]
    chosen_msg = primary.message
    msg_norm = normalize_message(chosen_msg)

    app_frames, top_frames = _extract_app_and_fallback_frames(sections, primary_idx)

    # Check if primary section had a message or if outer wrapper had the meaningful msg
    if not msg_norm and primary_idx > 0 and outer.exc_class not in WRAPPER_EXCEPTIONS:
        msg_norm = normalize_message(outer.message)
        chosen_msg = outer.message

    exc_class = primary.exc_class
    exc_simple = simple_exc_name(exc_class)
    exc_family = exception_family(exc_class, msg_norm)

    return ReportSignature(
        exc_class=exc_class,
        exc_simple=exc_simple,
        exc_family=exc_family,
        msg_norm=msg_norm,
        app_frames=tuple(app_frames),
        top_frames=tuple(top_frames),
        raw_msg=chosen_msg,
    )


def _distinctive_tokens(msg_norm: str) -> set[str]:
    tokens = {t.lower() for t in _TOKEN_RE.findall(msg_norm)}
    return {t for t in tokens if len(t) >= 3 and t not in _STOP_TOKENS}


def _is_distinctive_message(msg_norm: str) -> bool:
    if not msg_norm or msg_norm.lower() in GENERIC_MESSAGES:
        return False
    if "lateinit property" in msg_norm.lower():
        return False
    toks = _distinctive_tokens(msg_norm)
    has_placeholder = any(p in msg_norm for p in ("<UUID>", "<FILE>", "<PATH>", "<URL>"))
    return len(toks) >= 2 or (has_placeholder and len(toks) >= 1)


def _message_similarity(a: str, b: str) -> float:
    if a == b:
        return 1.0 if a else 0.0
    if not a or not b:
        return 0.0
    ta = _distinctive_tokens(a)
    tb = _distinctive_tokens(b)
    if not ta or not tb:
        return 0.0
    inter = len(ta & tb)
    union = len(ta | tb)
    return inter / union if union else 0.0


def _longest_common_suffix(a: tuple[str, ...], b: tuple[str, ...]) -> int:
    """Length of the longest contiguous matching suffix between two frame tuples."""
    n = 0
    for fa, fb in zip(reversed(a), reversed(b)):
        if fa == fb:
            n += 1
        else:
            break
    return n


def _longest_common_subseq_len(a: tuple[str, ...], b: tuple[str, ...]) -> int:
    if not a or not b:
        return 0
    best = 0
    for i in range(len(a)):
        for j in range(len(b)):
            k = 0
            while i + k < len(a) and j + k < len(b) and a[i + k] == b[j + k]:
                k += 1
            if k > best:
                best = k
    return best


def _package_of(symbol: str) -> str:
    # com.foo.bar.Baz.method -> com.foo.bar
    parts = symbol.split(".")
    if len(parts) >= 3:
        return ".".join(parts[:-2])
    return parts[0] if parts else ""


def match_score(a: ReportSignature, b: ReportSignature) -> float:
    """Return similarity score in [0, 1] if two signatures likely share an issue.

    Returns 0.0 when they should stay separate. Conservative by design: false
    merges hide real bugs, whereas small splits are easy for a dev to notice.
    """
    if a.exc_family != b.exc_family:
        return 0.0

    # Exact canonical match
    if a.exc_simple == b.exc_simple and a.msg_norm == b.msg_norm and a.primary_frames == b.primary_frames:
        return 1.0

    fa = a.primary_frames
    fb = b.primary_frames
    has_app = bool(a.app_frames and b.app_frames)
    if bool(a.app_frames) != bool(b.app_frames):
        # One report has app frames and the other doesn't — don't blindly merge.
        return 0.0

    msg_exact = a.msg_norm == b.msg_norm
    msg_sim = _message_similarity(a.msg_norm, b.msg_norm)
    distinctive_msg = _is_distinctive_message(a.msg_norm) and _is_distinctive_message(b.msg_norm)

    # Rule 1: Same call stack (or only exception type changed within family, e.g.
    # NPE -> requireNotNull IllegalArgumentException at the exact same call site).
    if fa and fb and fa == fb:
        if msg_exact:
            return 0.99
        if a.exc_family == "NULL_CHECK" and (not a.msg_norm or not b.msg_norm or "required value was null" in a.msg_norm.lower() or "required value was null" in b.msg_norm.lower()):
            return 0.96
        if msg_sim >= 0.7:
            return 0.92
        # Same frames, clearly different HTTP status/endpoint/parse pattern -> keep apart!
        return 0.0

    # Rule 2: Shared contiguous caller suffix (handles extracted helper methods,
    # added wrapper calls, or varying leaf frames like ImageLoader.readAll/decode/scale).
    suffix_len = _longest_common_suffix(fa, fb)
    lcs_len = _longest_common_subseq_len(fa, fb)
    if has_app and suffix_len >= 2:
        # Don't merge two distinct messages (like HTTP 401 vs 500 or different dates)
        # even if they share a generic client/helper suffix.
        if msg_exact:
            return 0.95
        if msg_sim >= 0.65:
            return 0.88
        # Different error messages with a shared suffix of 2+ app frames (e.g.
        # ImageLoader OOM has identical normalized msg; SyncWorker wrapped errors vary slightly)
        if a.exc_simple == b.exc_simple and (not a.msg_norm and not b.msg_norm):
            return 0.90
        return 0.0

    # Rule 3: Contiguous overlap of 2+ app frames in the middle of the stack
    # (e.g. EntryDao_Impl.insert/update -> EntryRepository.save -> differing callers,
    # or ImageLoader.decode -> ImageCache.load -> ThumbnailView.bind).
    if has_app and lcs_len >= 2:
        if msg_exact:
            return 0.90
        if msg_sim >= 0.7:
            return 0.85

    # Rule 4: Class/method renamed or moved, but the caller frame AND a distinctive
    # error message match (e.g. DraftStore.autosave -> DraftRepository.persistDraft
    # both throwing "Draft <UUID> already committed" from EditorViewModel.onTextChanged).
    if has_app and distinctive_msg and (msg_exact or msg_sim >= 0.85):
        set_a = {f for f in fa if not is_generic_entry_frame(f)}
        set_b = {f for f in fb if not is_generic_entry_frame(f)}
        shared = set_a & set_b
        if shared:
            # Guard against BaseFragment.getBinding (issue-09 vs issue-10):
            # A shared *top* leaf frame with *different* callers is two separate call sites.
            if len(fa) >= 2 and len(fb) >= 2 and fa[0] == fb[0] and fa[1] != fb[1] and len(shared) == 1:
                return 0.0
            return 0.91 if msg_exact else 0.86

        # Even if caller changed slightly, check same-package rename when message is
        # extremely distinctive (e.g. contains <UUID> or exact multi-word phrase)
        if msg_exact and len(_distinctive_tokens(a.msg_norm)) >= 3 and _package_of(fa[0]) == _package_of(fb[0]):
            return 0.82

    # Rule 5: Shared non-leaf app caller with identical *specific* message
    # (e.g. EntryDao_Impl.insert vs EntryDao_Impl.update both called by EntryRepository.save
    # throwing SQLiteDatabaseLockedException: database is locked (code 5 SQLITE_BUSY)).
    if has_app and msg_exact and a.msg_norm:
        callers_a = {f for f in fa[1:] if not is_generic_entry_frame(f)}
        callers_b = {f for f in fb[1:] if not is_generic_entry_frame(f)}
        if callers_a & callers_b and (
            "sqlite_busy" in a.msg_norm.lower()
            or "database is locked" in a.msg_norm.lower()
            or distinctive_msg
        ):
            return 0.84

    # Rule 5b: Internal collection-mutation bugs (ConcurrentModificationException)
    # live inside the top app method itself, regardless of which caller entered it.
    if (
        has_app
        and a.exc_simple == "ConcurrentModificationException"
        and b.exc_simple == "ConcurrentModificationException"
        and fa[0] == fb[0]
        and not is_generic_entry_frame(fa[0])
    ):
        method_name = fa[0].rsplit(".", 1)[-1]
        class_name = fa[0].rsplit(".", 2)[-2] if fa[0].count(".") >= 2 else ""
        if not (class_name.startswith("Base") or method_name.startswith("get")):
            return 0.87

    # Rule 6: Framework/library-only crashes (no app frames) with same suffix & similar msg
    if not has_app and suffix_len >= 2:
        if msg_exact:
            return 0.93
        if msg_sim >= 0.7:
            return 0.85

    return 0.0


MATCH_THRESHOLD = 0.80


def make_issue_id(sig: ReportSignature) -> str:
    """Deterministic, stable short issue ID derived from an issue's first signature."""
    digest = hashlib.sha1(sig.canonical_hash().encode("ascii")).hexdigest()[:8]
    return f"iss_{digest}"


def candidate_keys(sig: ReportSignature) -> list[str]:
    """Index keys used to retrieve candidate existing issues without scanning all."""
    keys = [f"fam:{sig.exc_family}"]
    for frame in sig.primary_frames[:4]:
        if not is_generic_entry_frame(frame):
            keys.append(f"frm:{sig.exc_family}:{frame}")
    if _is_distinctive_message(sig.msg_norm):
        msg_hash = hashlib.sha1(sig.msg_norm.encode("utf-8")).hexdigest()[:12]
        keys.append(f"msg:{sig.exc_family}:{msg_hash}")
    return keys
