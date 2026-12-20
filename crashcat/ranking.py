"""Importance ranking and human-readable issue titles."""

from __future__ import annotations

import math
import re

from .frames import short_frame
from .grouping import ReportSignature

_HTTP_RE = re.compile(r"\bHTTP\s+(\d{3})\b")
_JSONPATH_RE = re.compile(r"\$\.[A-Za-z0-9_.*\[\]-]+")
_NPE_METHOD_RE = re.compile(
    r"Attempt to invoke \w+ method '[^']*\.([A-Za-z0-9_$]+\.[A-Za-z0-9_$]+\([^)]*\))' on a null object reference"
)
_LATEINIT_RE = re.compile(r"lateinit property (\w+) has not been initialized")


def generate_title(sig: ReportSignature) -> str:
    """Create a concise, developer-friendly title for an issue."""
    exc = sig.exc_simple
    frames = sig.primary_frames
    top = short_frame(frames[0]) if frames else ""
    caller = short_frame(frames[1]) if len(frames) >= 2 else ""
    msg = sig.msg_norm

    # Tailor common patterns cleanly without hardcoding app specifics.
    m = _HTTP_RE.search(msg)
    if m:
        code = m.group(1)
        path_m = re.search(r"https?://[^/\s]+(/[^\s?]*)", msg)
        endpoint = path_m.group(1) if path_m else ""
        if endpoint:
            return f"{exc} (HTTP {code} {endpoint}) in {top}" if top else f"{exc} (HTTP {code} {endpoint})"
        return f"{exc} (HTTP {code}) in {top}" if top else f"{exc} (HTTP {code})"

    m = _NPE_METHOD_RE.search(msg)
    if m and top:
        return f"{exc}: {m.group(1)} null in {top}"

    m = _LATEINIT_RE.search(msg)
    if m and top:
        if caller:
            return f"Uninitialized '{m.group(1)}' in {top} ({caller})"
        return f"Uninitialized '{m.group(1)}' in {top}"

    m = _JSONPATH_RE.search(msg)
    if m:
        where = f" in {top}" if top else ""
        return f"{exc} at {m.group(0)}{where}"

    if msg:
        cleaned = msg
        # Drop noisy internal path prefixes (e.g. /data/user/0/<PKG>/...) for readability.
        cleaned = re.sub(r"<PATH>/<PKG>/", "", cleaned)
        cleaned = re.sub(r"Inconsistency detected\.\s*Invalid view holder adapter position.*", "Inconsistency detected (invalid ViewHolder)", cleaned)
        cleaned = re.sub(r"\s*If you are using LazyColumn.*", "", cleaned)
        cleaned = re.sub(
            r"Parameter specified as non-null is null:\s*method\s+[A-Za-z0-9_.$]+,\s*parameter\s+(\w+)",
            r"null parameter '\1'",
            cleaned,
        )
        cleaned = re.sub(r"Failed to allocate <BYTES> allocation", "out of memory", cleaned)
        cleaned = re.sub(r"validateClientPermissionsLocked:<N>:\s*", "", cleaned)
        # Keep the message snippet brief and readable.
        snippet = cleaned if len(cleaned) <= 56 else cleaned[:53].rstrip() + "..."
        if top:
            return f"{exc} in {top} — {snippet}"
        return f"{exc}: {snippet}"

    if top:
        return f"{exc} in {top}"
    return exc


def compute_importance(
    status: str,
    cur_users: int,
    cur_reports: int,
    cur_crashed: int,
) -> float:
    """Measure how urgently an issue is hurting users right now.

    - Quiet issues (no reports in the latest file) score 0.0 so active issues
      always appear above fixed/inactive ones.
    - Unique affected users dominate so a single user stuck in a retry loop
      cannot drown out a widespread crash.
    - Crash rate scales severity from 1.0 (all caught) to 2.0 (all hard crashes).
    - Frequency per user provides only a gentle logarithmic nudge via log10.
    """
    if status == "quiet" or cur_reports == 0:
        return 0.0
    if cur_users == 0:
        # Anonymous-only issue: stays active above quiet issues, but below issues
        # with verified affected users.
        return 0.0

    crash_rate = cur_crashed / cur_reports
    severity_mult = 1.0 + crash_rate
    freq_factor = 1.0 + 0.1 * math.log10((cur_reports / cur_users) + 1.0)
    return round(cur_users * severity_mult * freq_factor, 2)


def sort_key(issue: dict) -> tuple:
    """Sort order: active issues hurting the most people right now first."""
    is_active = 1 if issue["status"] != "quiet" else 0
    has_users = 1 if issue["cur_users"] > 0 else 0
    cur_crash_rate = (
        issue["cur_crashed_reports"] / issue["cur_reports"]
        if issue["cur_reports"] > 0
        else 0.0
    )
    return (
        -is_active,
        -has_users,
        -issue["score"],
        -(issue["cur_reports"] * (1.0 + cur_crash_rate)),
        -issue["total_users"],
        -issue["total_reports"],
        issue["issue_id"],
    )
