"""Small helpers that know nothing about projects: times, text, sizes and JSON files."""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path


class TipError(Exception):
    pass


class FetchError(TipError):
    """The main branch couldn't be fetched. The remote or the network may only be away, so a caller that can wait
    tries again where a plain TipError would end its work."""


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n")


def text_hash(text: str | None) -> str:
    return hashlib.sha256((text or "").encode()).hexdigest()


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def hours_since(stamp: str | None) -> float:
    """Hours since a `now()` stamp, or infinity for none or one that can't be read."""
    try:
        return (datetime.now(timezone.utc) - datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc)).total_seconds() / 3600
    except (TypeError, ValueError):
        return float("inf")


def sentence(text: str) -> str:
    """`text` ending in a full stop, so a note appended after it reads as a new sentence."""
    text = (text or "").strip()
    return text if not text or text[-1] in ".!?" else text + "."


def limit_text(seconds: float) -> str:
    for unit, size in (("hour", 3600), ("minute", 60)):
        if seconds >= size and seconds % size == 0:
            n = int(seconds // size)
            return f"{n} {unit}{'s' if n != 1 else ''}"
    return f"{seconds:g} second{'s' if seconds != 1 else ''}"


def iso(stamp: float | None) -> str | None:
    return datetime.fromtimestamp(stamp, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if stamp else None


def ago(seconds: float | None) -> str:
    if seconds is None:
        return "?"
    s = int(seconds)
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m"
    if s < 86400:
        return f"{s // 3600}h {s % 3600 // 60}m"
    return f"{s // 86400}d {s % 86400 // 3600}h"


def json_lines(path: Path, marker: str):
    """Parsed lines containing `marker`, skipping any that don't parse (the file may be mid-write)."""
    try:
        with open(path) as handle:
            for line in handle:
                if marker in line:
                    try:
                        yield json.loads(line)
                    except json.JSONDecodeError:
                        continue
    except OSError:
        return


def pct(x: float) -> str:
    """A share of the weekly limit, with a decimal where whole percents would round a real cost to 0%."""
    if x <= 0:
        return "0%"
    if x < 0.1:
        return "under 0.1%"
    return f"{x:.1f}%" if x < 10 else f"{x:.0f}%"


def plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def version_tuple(text: str) -> tuple[int, ...] | None:
    m = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", text)
    return tuple(int(x) for x in m.groups()) if m else None


def and_list(names: list[str]) -> str:
    """Names as they are said in a sentence: "WP2.1", "WP2.1 and WP2.2", "WP2.1, WP2.2 and WP2.3"."""
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def tail(text: str, limit: int) -> str:
    """The end of an agent's final message, where planners put the user's decisions; when cut, cut at a line or
    sentence start (else a word) and marked."""
    if len(text) <= limit:
        return text
    cut = text[-limit:]
    m = re.search(r"\n|(?<=[.!?])\s", cut[:limit // 2]) or re.search(r"\s", cut)
    return "[earlier text cut] " + cut[m.end() if m else 0:].lstrip()


def read_json_file(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def local_time(stamp: float) -> str:
    """A time for the user, in this machine's time zone and naming it, such as `17 Nov 09:05 CET`."""
    d = datetime.fromtimestamp(stamp).astimezone()
    return f"{d.day} {d.strftime('%b %H:%M %Z')}"


def spread(minutes: list[float]) -> dict:
    """Count, median, 90th percentile and longest, in minutes."""
    if not minutes:
        return {"count": 0}
    m = sorted(minutes)
    return {"count": len(m), "median_min": round(m[len(m) // 2], 1), "p90_min": round(m[int(len(m) * 0.9)], 1),
            "max_min": round(m[-1], 1), "total_h": round(sum(m) / 60, 1)}


def human_size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


DURATION = re.compile(r"([\d.]+)\s*(s|secs?|seconds?|m|mins?|minutes?|h|hrs?|hours?)", re.IGNORECASE)


def duration_s(text: str) -> float | None:
    """Seconds in "30m", "2h", "90 minutes" or "45s"; None when it isn't one of those."""
    m = DURATION.fullmatch(text.strip())
    if not m:
        return None
    return float(m.group(1)) * {"s": 1, "m": 60, "h": 3600}[m.group(2).lower()[0]]


def write_atomic(path: Path, data: dict) -> None:
    """Writes JSON through a temporary file, so a reader in another process sees all of it or none of it. The
    temporary file ends in .part, which cleanup leaves alone."""
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(f".{path.name}.{os.getpid()}.part")
    part.write_text(json.dumps(data, indent=2) + "\n")
    os.replace(part, path)


def write_private(path: Path, data: dict) -> None:
    """Writes `data` as JSON readable only by this user, because lead.json can hold the lead session's token."""
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(json.dumps(data, indent=2))
    os.replace(tmp, path)
