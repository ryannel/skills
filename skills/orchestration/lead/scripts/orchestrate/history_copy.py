"""The copy of the project's delivery history kept for the dashboard."""
from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import codex_quota
import delivery_history

from orchestrate import config
from orchestrate import helpers
from orchestrate import runtime
from orchestrate import repository
from orchestrate.plans import layout
from orchestrate import titles
from orchestrate import settings
from orchestrate.plans import record_file
from orchestrate import registry


def last_session_cost(worktree: Path, session: str) -> float:
    """The session's last total cost (Claude's cumulative `total_cost_usd`) from the usage ledger, or 0."""
    try:
        path = Path(repository.git_common_dir(worktree)) / "orchestrate" / "usage.jsonl"
        last = 0.0
        for line in path.read_text().splitlines():
            if session in line:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if row.get("session") == session and isinstance(row.get("session_cost_usd"), (int, float)):
                    last = row["session_cost_usd"]
        return last
    except Exception:
        return 0.0


def note_usage(worktree: Path, host: str, model: str, effort: str, session: str | None, code: int,
               session_cost: float | None = None, err: str = "") -> None:
    """Appends the turn's tokens to the repository's usage ledger (<git common dir>/orchestrate/usage.jsonl), which
    `cost` and `report` read. Every turn goes in, paused and failed ones too, with `incomplete_turns` where the host
    showed no tokens or only some. A row also holds how full the turn left its session (`context` of `window`
    tokens), the script's `version`, from which `cost` dates its per-turn Codex figures, and for a failed turn the
    end of the host's `stderr`: in Thrum the lead couldn't tell a usage limit from an outage, because the failed
    turns' rows held nothing. Local to this machine; never fails the caller."""
    try:
        key = str(worktree)
        if key not in runtime._COMMON:
            inside = subprocess.run(["git", "-C", key, "rev-parse"], capture_output=True).returncode == 0
            runtime._COMMON[key] = repository.git_common_dir(worktree) if inside else None
        if not runtime._COMMON[key]:
            return
        line = {"at": helpers.now(), **{k: runtime.CONTEXT.get(k) for k in registry.CONTEXT_KEYS}, "host": host,
                "model": model,
                "effort": effort, "session": session, "path": runtime.SESSION_PATH.get("path"), "exit": code,
                "usage": dict(runtime.TURN_USAGE),
                **({"session_cost_usd": session_cost} if session_cost is not None else {}),
                **dict(runtime.TURN_SIZE), "version": config.VERSION,
                **({"stderr": "\n".join(err.strip().splitlines()[-10:])[-800:]}
                   if code not in (0, 124, 130) and err.strip() else {}),
                **({"waiting_on": waiting_on(runtime.LIVE.get("open_tool_call"))}
                   if code == 124 and runtime.LIVE.get("open_tool_call") else {})}
        folder = Path(runtime._COMMON[key]) / "orchestrate"
        folder.mkdir(parents=True, exist_ok=True)
        with open(folder / "usage.jsonl", "a") as handle:
            handle.write(json.dumps(line) + "\n")
    except Exception:
        pass
    sweep_history(worktree, budget_s=20, wait_s=0)
    history_work_packages(worktree, only_if_moved=True)


def waiting_on(call: dict) -> str:
    """The tool call a turn had open when it reached the time limit, as one line: what it was waiting on, and for
    how long."""
    since = call.get("opened_at")
    age = f" (open {round((time.time() - since) / 60)} min)" if isinstance(since, (int, float)) else ""
    return f"{call.get('name')}: {str(call.get('input') or '')[:300]}{age}"


# The hosts delete or move their session files (Claude after 30 days), so after each turn the script copies the
# figures it needs out of them: tokens, models, timings, compactions and errors, never the conversation. The copy
# lives in ~/.orchestrate/history/<project>/ (or $ORCHESTRATE_HISTORY_DIR), outside the hosts' folders and the
# clone. delivery_history.py does the reading; these functions give it the script's view of the repository.

def history_inputs(worktree: Path, quota_budget_s: float = 3.0) -> dict:
    """The arguments delivery_history.extract needs: the repository, the script's ledger folder, every worktree,
    the plan's modules and the Codex weekly-limit fit."""
    common = Path(repository.git_common_dir(worktree))
    trees = [line[9:] for line in repository.git(worktree, "worktree", "list", "--porcelain").stdout.splitlines()
             if line.startswith("worktree ")]
    try:
        modules = layout.modules_here(worktree, settings.profile(worktree, missing_ok=True))
    except (Exception, SystemExit):
        modules = []
    try:
        fit = codex_quota.fit(codex_quota.read(budget_s=quota_budget_s))
    except Exception:
        fit = None
    return {"repo": Path(repository.repository_of(str(common))), "orchestrate": common / "orchestrate",
            "worktrees": trees,
            "title_parts": titles.title_parts, "modules": modules, "codex_fit": fit, "cost_of": codex_quota.cost}


def sweep_history(worktree: Path, budget_s: float = 60.0, wait_s: float = 60.0, full: bool = False) -> dict | None:
    """Copies every session of this repository that grew since the last sweep into the delivery history. After a
    turn it runs with no wait, so a builder never queues behind another's sweep; the next sweep picks up what it
    skipped. Never fails the caller. ORCHESTRATE_NO_HISTORY=1 turns it off."""
    if os.environ.get("ORCHESTRATE_NO_HISTORY"):
        return None
    try:
        return delivery_history.extract(**history_inputs(worktree), budget_s=budget_s, wait_s=wait_s, full=full)
    except Exception:
        return None


def history_work_packages(worktree: Path, only_if_moved: bool = False) -> int:
    """Writes the plan's work packages, with their reviews, into the delivery history. Returns how many. After a
    turn it runs only when the main branch's tip has moved since the last write, so Done times stay current without
    reading every plan after every turn."""
    if os.environ.get("ORCHESTRATE_NO_HISTORY"):
        return 0
    try:
        prof = settings.profile(worktree, missing_ok=True)
        ref = repository.tip(worktree, prof)
        repo = Path(repository.repository_of(repository.git_common_dir(worktree)))
        mark = delivery_history.project_dir(repo) / "work_packages.tip"
        commit = repository.git(worktree, "rev-parse", ref).stdout.strip()
        if only_if_moved and mark.exists() and mark.read_text().strip() == commit:
            return 0
        proj = record_file.project(worktree, prof, ref)
        rows = delivery_history.work_package_rows(proj)
        delivery_history.write_work_packages(repo, rows, wait_s=0 if only_if_moved else 60.0)
        mark.write_text(commit)
    except (Exception, SystemExit):
        return 0
    return len(rows)


def history_review(worktree: Path, rel: str, text: str) -> None:
    """Copies a review's text into the delivery history as it is counted, as reviews/<MODULE>/<review>-<time>.md, so
    it outlives the working folder, which `cleanup` clears. Never fails the caller."""
    if os.environ.get("ORCHESTRATE_NO_HISTORY"):
        return
    try:
        folder = delivery_history.project_dir(Path(repository.repository_of(repository.git_common_dir(worktree)))) / "reviews"
        name = Path(rel).name[:-len(".md")] if rel.endswith(".md") else Path(rel).name
        path = folder / Path(rel).parent.name / f"{name}-{time.strftime('%Y%m%d-%H%M%S', time.gmtime())}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    except Exception:
        pass


def history_meta(worktree: Path) -> dict:
    return {"project": titles.repository_name(worktree), "version": config.VERSION, "script": str(config.LOOP)}


def history_copied_at(worktree: Path) -> float | None:
    """When the delivery history last read this repository's ledgers, or None when it never has or is off."""
    if os.environ.get("ORCHESTRATE_NO_HISTORY"):
        return None
    try:
        folder = delivery_history.project_dir(Path(repository.repository_of(repository.git_common_dir(worktree))))
        return delivery_history.parse_time(json.loads((folder / "state.json").read_text()).get("_last_run"))
    except (OSError, ValueError, AttributeError):
        return None
