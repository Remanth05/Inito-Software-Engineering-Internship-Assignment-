"""Streaming parser and validator for crash report files."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import io
import re
from typing import Iterator, Optional, TextIO

# Match report headers including malformed ones with a missing ID so we never
# swallow a broken block into the previous report's stack trace.
HEADER_RE = re.compile(r"^===\s*report(?:\s+(.*?))?\s*===\s*$")
FIELD_RE = re.compile(r"^([a-zA-Z_][a-zA-Z0-9_]*)\s*:\s*(.*)$")
ISO_LIKE_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?$"
)

# JVM/Kotlin/Android frame, JS frame, Dart/Flutter frame, Python frame, iOS frame
JVM_FRAME_RE = re.compile(
    r"^\s*at\s+(?P<symbol>[A-Za-z0-9_$.<>-]+)\((?P<loc>[^)]*)\)\s*$"
)
JS_FRAME_RE = re.compile(
    r"^\s*at\s+(?:(?P<symbol>[^\s(]+)\s+\()?(?P<loc>[^():]+:\d+(?::\d+)?)\)?\s*$"
)
DART_FRAME_RE = re.compile(
    r"^\s*#\d+\s+(?P<symbol>[^\s(]+)\s+\((?P<loc>[^)]+)\)\s*$"
)
PY_FRAME_RE = re.compile(
    r'^\s*File\s+"(?P<file>[^"]+)",\s+line\s+(?P<line>\d+),\s+in\s+(?P<func>\S+)\s*$'
)
IOS_FRAME_RE = re.compile(
    r"^\s*\d+\s+(?P<module>\S+)\s+0x[0-9a-fA-F]+\s+(?P<symbol>.+?)(?:\s+\+\s+\d+)?\s*$"
)

CAUSED_BY_RE = re.compile(r"^\s*Caused by:\s*(.*)$")
SUPPRESSED_RE = re.compile(r"^\s*Suppressed:\s*(.*)$")
MORE_RE = re.compile(r"^\s*\.\.\.\s*\d+\s+more\s*$")


@dataclass(frozen=True)
class StackFrame:
    symbol: str
    location: str
    raw: str


@dataclass
class ExceptionSection:
    exc_class: str
    message: str
    frames: list[StackFrame] = field(default_factory=list)
    is_suppressed: bool = False


@dataclass
class ParsedReport:
    report_id: str
    time_raw: str
    time_utc: str
    timestamp: float
    release: str
    user_id: Optional[str]
    device: str
    crashed: bool
    stack_trace: str
    sections: list[ExceptionSection]
    extra: dict[str, str] = field(default_factory=dict)


@dataclass
class InvalidReport:
    report_id: Optional[str]
    reason: str


def _parse_timestamp(value: str) -> Optional[datetime]:
    text = value.strip()
    if not ISO_LIKE_RE.match(text):
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _match_frame(line: str) -> Optional[StackFrame]:
    m = JVM_FRAME_RE.match(line)
    if m:
        return StackFrame(
            symbol=m.group("symbol").strip(),
            location=m.group("loc").strip(),
            raw=line.strip(),
        )
    m = JS_FRAME_RE.match(line)
    if m:
        symbol = (m.group("symbol") or "<anonymous>").strip()
        return StackFrame(symbol=symbol, location=m.group("loc").strip(), raw=line.strip())
    m = DART_FRAME_RE.match(line)
    if m:
        return StackFrame(
            symbol=m.group("symbol").strip(),
            location=m.group("loc").strip(),
            raw=line.strip(),
        )
    m = PY_FRAME_RE.match(line)
    if m:
        return StackFrame(
            symbol=m.group("func").strip(),
            location=f"{m.group('file')}:{m.group('line')}",
            raw=line.strip(),
        )
    m = IOS_FRAME_RE.match(line)
    if m:
        return StackFrame(
            symbol=f"{m.group('module')}.{m.group('symbol').strip()}",
            location=m.group("module"),
            raw=line.strip(),
        )
    return None


def _split_exc_header(line: str) -> tuple[str, str]:
    text = line.strip()
    if ":" in text:
        head, tail = text.split(":", 1)
        return head.strip(), tail.strip()
    return text, ""


def _leading_indent(line: str) -> int:
    expanded = line.expandtabs(4)
    return len(expanded) - len(expanded.lstrip(" "))


def parse_stack_trace(lines: list[str]) -> tuple[list[ExceptionSection], int]:
    """Parse exception header(s), Caused by chains, and stack frames.

    Suppressed sections (cleanup errors like ENOSPC on close) are tracked with
    ``is_suppressed=True`` so root-cause selection can ignore them.
    """
    sections: list[ExceptionSection] = []
    current: Optional[ExceptionSection] = None
    in_header_message = False
    suppressed_indent: Optional[int] = None
    frame_count = 0

    for raw_line in lines:
        line = raw_line.rstrip("\r\n")
        stripped = line.strip()
        if not stripped:
            in_header_message = False
            continue
        if MORE_RE.match(line):
            in_header_message = False
            continue

        cb = CAUSED_BY_RE.match(line)
        if cb:
            indent = _leading_indent(line)
            if suppressed_indent is not None and indent <= suppressed_indent:
                suppressed_indent = None
            exc_class, msg = _split_exc_header(cb.group(1))
            current = ExceptionSection(
                exc_class=exc_class,
                message=msg,
                is_suppressed=(suppressed_indent is not None),
            )
            sections.append(current)
            in_header_message = True
            continue

        sup = SUPPRESSED_RE.match(line)
        if sup:
            suppressed_indent = _leading_indent(line)
            exc_class, msg = _split_exc_header(sup.group(1))
            current = ExceptionSection(
                exc_class=exc_class,
                message=msg,
                is_suppressed=True,
            )
            sections.append(current)
            in_header_message = True
            continue

        frame = _match_frame(line)
        if frame is not None:
            in_header_message = False
            if current is None:
                current = ExceptionSection(exc_class="UnknownError", message="")
                sections.append(current)
            current.frames.append(frame)
            frame_count += 1
            continue

        # Multiline exception message (e.g. JSON body on next line after ApiException)
        if current is None:
            exc_class, msg = _split_exc_header(line)
            current = ExceptionSection(exc_class=exc_class, message=msg)
            sections.append(current)
            in_header_message = True
        elif in_header_message:
            if current.message:
                current.message = f"{current.message}\n{stripped}"
            else:
                current.message = stripped

    return sections, frame_count


def _parse_block(report_id: str, lines: list[str]) -> ParsedReport | InvalidReport:
    if not report_id:
        return InvalidReport(None, "missing report id")

    fields: dict[str, str] = {}
    idx = 0
    while idx < len(lines):
        line = lines[idx]
        if not line.strip():
            idx += 1
            break
        m = FIELD_RE.match(line)
        if not m:
            break
        key = m.group(1).strip().lower()
        val = m.group(2).strip()
        fields[key] = val
        idx += 1

    while idx < len(lines) and not lines[idx].strip():
        idx += 1

    body_lines = lines[idx:]
    while body_lines and not body_lines[-1].strip():
        body_lines.pop()

    time_raw = fields.get("time", "")
    release = fields.get("release", "")
    device = fields.get("device", "")
    crashed_raw = fields.get("crashed", "").lower()

    if not time_raw:
        return InvalidReport(report_id, "missing time")
    dt = _parse_timestamp(time_raw)
    if dt is None:
        return InvalidReport(report_id, f"invalid time: {time_raw}")
    if not release:
        return InvalidReport(report_id, "missing release")
    if not device:
        return InvalidReport(report_id, "missing device")
    if crashed_raw not in ("yes", "no"):
        return InvalidReport(report_id, f"invalid crashed flag: {crashed_raw or '<missing>'}")
    if not body_lines:
        return InvalidReport(report_id, "missing stack trace")

    sections, frame_count = parse_stack_trace(body_lines)
    if frame_count == 0:
        return InvalidReport(report_id, "no stack frames found")

    user_raw = fields.get("user", "").strip()
    user_id = user_raw if user_raw else None
    extra = {
        k: v
        for k, v in fields.items()
        if k not in ("time", "release", "user", "device", "crashed")
    }

    return ParsedReport(
        report_id=report_id,
        time_raw=time_raw,
        time_utc=dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        timestamp=dt.timestamp(),
        release=release,
        user_id=user_id,
        device=device,
        crashed=(crashed_raw == "yes"),
        stack_trace="\n".join(body_lines),
        sections=sections,
        extra=extra,
    )


def iter_reports_from_stream(stream: TextIO) -> Iterator[ParsedReport | InvalidReport]:
    """Yield parsed or invalid reports lazily from any text stream."""
    in_block = False
    cur_id = ""
    buf: list[str] = []

    for raw_line in stream:
        line = raw_line.rstrip("\r\n")
        m = HEADER_RE.match(line)
        if m:
            if in_block:
                yield _parse_block(cur_id, buf)
            cur_id = (m.group(1) or "").strip()
            in_block = True
            buf = []
        elif in_block:
            buf.append(line)

    if in_block:
        yield _parse_block(cur_id, buf)


def iter_reports(path: str) -> Iterator[ParsedReport | InvalidReport]:
    """Stream reports from a file path, tolerating invalid UTF-8 bytes and BOMs."""
    with open(path, "r", encoding="utf-8-sig", errors="replace") as fh:
        yield from iter_reports_from_stream(fh)


def iter_reports_from_bytes(data: bytes) -> Iterator[ParsedReport | InvalidReport]:
    text = data.decode("utf-8-sig", errors="replace")
    yield from iter_reports_from_stream(io.StringIO(text))
