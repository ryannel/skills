"""The settings for shared resources and locks, as ORCHESTRATE.md declares them."""
from __future__ import annotations

import re

from orchestrate import helpers
from orchestrate import evidence


# Each hold of a lock adds a line to locks.jsonl: when it was asked for, when it was got and released, and the
# exit status of the command it covered when the caller knows it. `flow` reads them, so the lead can see how long
# work queues for a resource and how much of the holding ends in failure. In Thrum, builders spent 42% of
# two days queued for one GPU lock, and that took a hand-run audit to find.
LOCKS_FILE = "locks.jsonl"
UNRECORDED_LOCKS = {"last-runs", "lead-records"}  # the script's own bookkeeping, held for milliseconds
SCRIPT_LOCKS = {"merge", "records", "last-runs"}  # the script's own locks: always exclusive, never stopped by the hold limit

# Shared resources and sole use. The project settings can declare a resource that several runs may use at once, up to
# a number (`Shared resources: gpu: 3`). `lock gpu` then shares it, and `lock gpu.alone` waits until it has the
# resource to itself, for a run that needs the whole device. A lock is about capacity, how many runs a device can
# serve at once. It keeps out only runs that take the same lock, so it can't make the machine quiet for a timing. In
# Thrum every GPU job went through one exclusive lock, busy 92-94% of each day, though the GPU could serve several of
# its image comparisons and tests at once.
#
# Every hold is a kernel lock (flock), so a holder that crashes lets go. The resource's own file,
# <git common dir>/orchestrate-<name>.lock, is locked exclusively for sole use, and for every use of a resource the
# settings don't declare shared, as before; a shared use locks it shared and also takes one of `capacity` slot files.
# So an older copy of the script, which only knows exclusive, still excludes and is excluded correctly. Each request
# also writes a ticket into <git common dir>/orchestrate/locks/<name>/ and holds a flock on it while it lives. The
# tickets give first-come order: a request tries for the resource only when no live request older than it is still
# waiting, so a waiting sole use keeps new shared uses out while the shared holders finish. The `locks` command reads
# them. A ticket nobody holds a flock on was left by a process that died, and whoever finds it removes it.
ALONE = ".alone"
DEFAULT_HOLD_LIMIT_S = 30 * 60.0  # the longest a command under `lock`, or a locked check, may hold a lock


UNITS_S = {"s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1, "m": 60, "min": 60, "mins": 60, "minute": 60,
           "minutes": 60, "h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600}


def lock_settings_from(text: str) -> dict:
    """The settings' `Shared resources:` line as {name: capacity}, the `Lock hold limit:` line in seconds (None for
    `none`; the default when the line is missing or unfilled), and what was wrong with either."""
    shared, problems, limit = {}, [], DEFAULT_HOLD_LIMIT_S
    raw = evidence.profile_value(text, "shared resources")
    if raw and not evidence.PLACEHOLDER.search(raw) and raw.lower().rstrip(".") != "none":
        for part in re.split(r"[,;]", raw):
            part = part.strip().rstrip(".")
            if not part:
                continue
            m = re.fullmatch(r"([\w.-]+?)\s*(?:[:=]\s*|\s+)(\d+)\b.*", part)
            if not m or m.group(1).endswith(ALONE) or int(m.group(2)) < 1:
                problems.append(f"shared resources: {part!r} (want a name and how many runs may use it at once, "
                                f"such as 'gpu: 3'; a name can't end in {ALONE})")
            else:
                shared[m.group(1)] = int(m.group(2))
    raw = evidence.profile_value(text, "lock hold limit")
    if raw and not evidence.PLACEHOLDER.search(raw):
        m = re.match(r"(\d+(?:\.\d+)?)\s*([a-z]*)", raw.lower())
        if raw.lower().rstrip(".") in ("none", "no limit", "off"):
            limit = None
        elif m and (m.group(2) or "minutes") in UNITS_S and float(m.group(1)) > 0:
            limit = float(m.group(1)) * UNITS_S[m.group(2) or "minutes"]
        else:
            problems.append(f"lock hold limit: {raw!r} (want a time such as '30 minutes', or none)")
    return {"shared": shared, "hold_limit_s": limit, "problems": problems}


def hold_limit_note(name: str, limit_s: float, command: str) -> str:
    return (f"`{command}` held the {name} lock for {helpers.limit_text(limit_s)}, which is this project's hold limit, "
            f"so the "
            "script stopped it before it finished, and its output is incomplete. Hold the lock only for the part "
            f"that needs {name.removesuffix(ALONE)}, or split the work into shorter commands. If this work really "
            "needs longer, say so in your report, or end BLOCKED; the lead can raise the `Lock hold limit` line.")
