"""Adding up the tokens a turn used, from what each host reports."""
from __future__ import annotations


from relay import antigravity as relay_agy
from relay import claude as relay_claude
from relay import codex as relay_codex


def usage_of(host: str, stdout: str) -> dict:
    """The tokens a headless turn's own output reported, read by agent-relay: `input` (not read from cache),
    `cached` (cache reads) and `output`, plus Claude's `cost_usd`, which is a list-price estimate and not what a plan
    is charged. A Claude turn stopped before its `result` (paused, timed out) still reported each finished message's
    tokens, so those are summed and the turn is counted under `incomplete_turns`, since the message it was writing is
    missing. A turn that reported nothing leaves the result empty: missing telemetry is never filled in. For Codex,
    `run_turn` replaces these figures with the turn's rise in the session's rollout file whenever it can read one
    (see `session_tokens`), and they are used only when it can't."""
    got = {"antigravity": relay_agy.parse, "codex": relay_codex.parse, "claude": relay_claude.parse}.get(host)
    if got is None:
        return {}
    got = got(stdout)
    use = dict(got.get("usage") or {})
    if not use:
        return {}
    turn = {k: use[k] for k in TOKEN_KEYS if k in use}
    if use.get("incomplete"):
        turn["incomplete_turns"] = 1
    elif isinstance(got.get("cost_usd"), (int, float)):
        turn["cost_usd"] = got["cost_usd"]
    return add_usage({}, turn)


TOKEN_KEYS = ("input", "cached", "output")


def sub_usage(total: dict | None, before: dict | None) -> dict:
    """What `total` holds beyond `before` (both running totals of one session), never below zero."""
    out = {}
    for k, v in (total or {}).items():
        if isinstance(v, (int, float)):
            d = v - ((before or {}).get(k) or 0)
            if d > 0:
                out[k] = round(d, 6) if isinstance(d, float) else d
    return out


def ready_usage(state: dict) -> dict:
    """A Ready for Review record's tokens: `usage` is what the session spent since its previous one (so a
    work package's records add up), and `session_usage` the session's running total so far."""
    if not state.get("usage"):
        return {}
    return {"usage": sub_usage(state["usage"], state.get("ready_usage_at") or state.get("claimed_usage")),
            "session_usage": state["usage"]}


def add_usage(total: dict | None, turn: dict | None) -> dict:
    """`total` with `turn`'s tokens added, and one more turn counted when the turn reported any. A turn that
    reported none is counted only under `incomplete_turns`, so a total never looks more complete than it is."""
    total = dict(total or {})
    if not turn:
        return total
    for k, v in turn.items():
        if k != "turns" and isinstance(v, (int, float)):
            total[k] = round(total.get(k, 0) + v, 6) if isinstance(v, float) else total.get(k, 0) + v
    if any(k in turn for k in TOKEN_KEYS):
        total["turns"] = total.get("turns", 0) + (turn.get("turns") or 1)
    return total
