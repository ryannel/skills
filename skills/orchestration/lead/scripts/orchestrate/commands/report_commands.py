"""The reporting commands: cost, flow, serve, history, dashboard, report and watch."""
from __future__ import annotations

import argparse
import errno
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import delivery_history
import observability_model
from relay import quota as host_quota

from orchestrate import config
from orchestrate import helpers
from orchestrate import runtime
from orchestrate import commandline
from orchestrate import repository
from orchestrate.plans import layout
from orchestrate import settings
from orchestrate.plans import record_file
from orchestrate import cost
from orchestrate import history_copy
from orchestrate.hosts import quotas
from orchestrate.hosts import routing
from orchestrate import status_md
from orchestrate import watch
from orchestrate import reports
from orchestrate import supervisor
from orchestrate.results import emit


def cmd_cost(a: argparse.Namespace) -> None:
    worktree = Path(a.worktree).resolve()
    rows = cost.ledger_rows(worktree)
    c = cost.cost_of(rows, a.module, cost.since_stamp(a.since), cost.record_rows(worktree))
    if any(r.get("host") == "codex" and (helpers.version_tuple(str(r.get("version") or "")) or (0,)) < (2, 1, 0)
           for r in rows):  # only a ledger with rows that are too high needs the date
        c["codex_per_turn_from"] = cost.per_turn_from(rows)
    if a.json:
        print(json.dumps(c, indent=2))
        return
    print(cost.cost_header(worktree, c, a.since))
    print("\n".join("  " + line for line in cost.cost_text(c)))


def cmd_flow(a: argparse.Namespace) -> None:
    worktree = Path(a.worktree).resolve()
    if a.since is not None and not (0 < a.since < float("inf")):
        emit.emit("INVALID", problems=["--since must be a positive number of hours"])
    flow, _ = watch.flow_reading(worktree, settings.profile(worktree), a.since,
                                check_details=getattr(a, "check_details", False))
    print(json.dumps(flow))


def cmd_serve(a: argparse.Namespace) -> None:
    import observability_server

    worktree = Path(a.worktree).resolve()
    where = repository.git(worktree, "rev-parse", "--show-toplevel")
    if where.returncode or Path(where.stdout.strip()).resolve() != worktree:
        raise SystemExit("error: --worktree must name the top of a Git checkout")
    if not 0 <= a.port <= 65535:
        raise SystemExit("error: --port must be from 0 to 65535")
    common = Path(repository.git_common_dir(worktree))
    state = common / "orchestrate"
    git_dir = Path(repository.git(worktree, "rev-parse", "--absolute-git-dir").stdout.strip())
    folder = delivery_history.project_dir(Path(repository.repository_of(str(common))))

    def content(prof):
        return observability_server.Content(worktree, common, prof["plans"], prof["evidence"])

    def sources():
        prof = runtime.LAST_PROFILE["prof"]
        folders = dict(content(prof).folders())
        plans = folders.get(Path(prof["plans"]))
        evidence = folders.get(Path(prof["evidence"]))
        # State shares its folder with checkouts, build caches, logs and captures. Poll the records themselves.
        files = [
            worktree / config.PROFILE_FILE, git_dir / "HEAD", common / "packed-refs",
            *state.glob("*.json"), *state.glob("*.jsonl"), *state.glob("*.lock"),
            *(state / "results").glob("*.json"), *(state / "jobs").glob("*.exit"),
            *(state / config.MAIN_CHECKS_DIR).glob("*/current.json"),
            *(state / config.MAIN_CHECKS_DIR).glob("*/runs/*.json"),
            *(git_dir / "orchestrate").glob("*.json"),
            *(common / "worktrees").glob("*/orchestrate/*.json"),
            *config.LOOPS_DIR.glob("*.json"), *folder.glob("*.jsonl"),
        ]
        if evidence:
            files.append(evidence)
        trees = [common / "refs", *([plans] if plans else [])]
        return observability_server.source_times(files, trees)

    def build():
        prof = settings.profile(worktree, missing_ok=True)
        files = content(prof)
        flow, look = watch.flow_reading(worktree, prof)
        # The supervisor and history-producing commands keep these records current. Sweeping here would reread
        # host transcripts and write history whenever plans or run state change.
        dash = delivery_history.dashboard_model(folder, history_copy.history_meta(worktree))
        here = dict(run_state=bool(look["loops"]) or any(p.name != "evidence" for p in state.glob("*")),
                    history=any((folder / f"{kind}.jsonl").is_file() for kind in delivery_history.FILES)
                    or (folder / delivery_history.OLD_HISTORY_FILE).is_file(),
                    evidence=any(path.is_file() for prefix, source in files.folders() if str(prefix) == prof["evidence"]
                                 for path in source.rglob("*")))
        model, history, commits = observability_model.build(
            worktree, prof, flow, dash, module_table=layout.module_table, module_stems=layout.modules_here(worktree,
                                                                                                           prof),
            live_runs=look["loops"], content=files, here=here, recorded_done=record_file.recorded_done,
            supervisor_running=supervisor.supervisor_alive(state))
        return files, model, history, commits

    def started(url):
        print(json.dumps({"result": "SERVING", "url": url, "pid": os.getpid(), "version": config.VERSION}), flush=True)

    runtime.SERVING_READ_ONLY.set()
    try:
        settings.profile(worktree, missing_ok=True)
        observability_server.serve(a.port, sources, build, started)
    except OSError as error:
        if error.errno == errno.EADDRINUSE:
            raise SystemExit(f"error: port {a.port} is already in use; choose another port or pass --port 0") from error
        if isinstance(error, PermissionError) and error.filename is None:
            raise SystemExit(f"error: cannot listen on 127.0.0.1:{a.port}: {error.strerror}") from error
        raise
    finally:
        runtime.SERVING_READ_ONLY.clear()


def cmd_history(a: argparse.Namespace) -> None:
    """Brings the delivery history up to date and prints what it holds: totals by host, kind of agent, role, model
    and version, the errors by kind with the latest, and the costliest work packages."""
    worktree = Path(a.worktree).resolve()
    if os.environ.get("ORCHESTRATE_NO_HISTORY"):
        raise SystemExit("error: ORCHESTRATE_NO_HISTORY is set, so the delivery history is off")
    try:
        swept = delivery_history.extract(**history_copy.history_inputs(worktree, 30), budget_s=a.budget, wait_s=120,
                                         full=a.full)
    except delivery_history.Busy:
        raise SystemExit("error: another process is updating the delivery history; try again in a minute")
    work_packages = history_copy.history_work_packages(worktree)
    folder = Path(swept["folder"])
    if a.json:
        print(json.dumps({**delivery_history.summary(folder), "swept": swept, "work_packages": work_packages}, indent=1))
        return
    print(json.dumps({"folder": str(folder), "sessions": swept["sessions"], "turns": swept["turns"],
                      "events": swept["events"], "work_packages": work_packages, "files_read": swept["files_read"],
                      "files_left": swept["files_left"], "bytes": swept["bytes"],
                      "next": "run `history --json` for the summary, or `dashboard --open` to look"
                      + (f"; {swept['files_left']} files are still unread, so run `history` again"
                         if swept["files_left"] else "")}))


def dashboard_quota(worktree: Path, hours: int = 168) -> dict:
    """The Quota view's data: every host's windows and banked resets with their plans, where routing sends the next
    builder and why, each window's use hour by hour over the last `hours`, and the resets and redemptions seen."""
    now_s = time.time()
    try:
        pace = quotas.codex_pace(quotas.quota_report(worktree, budget_s=20))
    except Exception:
        pace = None
    out: dict = {"read_at": now_s, "hosts": quotas.hosts_quota(codex_rate=pace)}
    out["plans_due"] = quotas.reset_plans_due(out["hosts"])
    try:
        prof = settings.profile(worktree, missing_ok=True)
        picked = routing.route(prof, "build", worktree=worktree)
        out["routing"] = picked and {k: picked.get(k) for k in ("host", "model", "effort", "why", "others")}
        out["table"] = (prof.get("agents_table") or {}).get("roles") or None
    except (Exception, SystemExit):
        out["routing"] = None
    start = int(now_s // 3600 - hours + 1) * 3600
    labels = [start + i * 3600 for i in range(hours)]
    series = {}
    for r in host_quota.readings(since=start - 3600):
        for w in r.get("windows") or []:
            if w.get("used_pct") is None or not (w["name"] == "seven_day" or w["name"].startswith("seven_day:")
                                                 or r["host"] == "antigravity"):
                continue
            key = f"{r['host']}:{w['name']}"
            entry = series.setdefault(key, {"key": key, "host": r["host"], "name": f"{r['host']} {w.get('label')}",
                                            "points": {}})
            entry["points"][int((r["read_at"] - start) // 3600)] = w["used_pct"]
    out_series = []
    for entry in series.values():
        values, last = [], None
        for i in range(hours):
            last = entry["points"].get(i, last)
            values.append(last)
        out_series.append({k: entry[k] for k in ("key", "host", "name")} | {"values": values})
    out["history"] = {"labels": labels, "series": out_series}
    out["resets"] = host_quota.resets(since=now_s - 14 * 86400)
    return out


def cmd_dashboard(a: argparse.Namespace) -> None:
    """Writes the delivery dashboard, one HTML file with the history embedded, and opens it with --open. --json
    prints the same records for an agent instead."""
    worktree = Path(a.worktree).resolve()
    repo = Path(repository.repository_of(repository.git_common_dir(worktree)))
    if not a.no_sweep:
        history_copy.sweep_history(worktree, budget_s=a.budget, wait_s=120)
        history_copy.history_work_packages(worktree)
    folder = delivery_history.project_dir(repo)
    meta = history_copy.history_meta(worktree)
    try:
        meta["quota"] = dashboard_quota(worktree)
    except Exception as e:  # the history draws without it
        meta["quota"] = {"error": f"{type(e).__name__}: {e}"}
    if a.json:
        print(json.dumps(delivery_history.dashboard_model(folder, meta), default=str))
        return
    out = delivery_history.render(folder, Path(a.out).expanduser().resolve() if a.out else None, meta)
    if a.open:
        opener = "open" if sys.platform == "darwin" else "xdg-open"
        subprocess.run([opener, str(out)], capture_output=True)
    print(json.dumps({"written": str(out), "bytes": out.stat().st_size}))


def cmd_report(a: argparse.Namespace) -> None:
    """Prints the report as markdown, with links as paths from the repository root, for the lead to send or sum up.
    `--write` puts it in a file the user can open instead, with its links made relative to that file: by default
    under <git common dir>/orchestrate/reports/, which no checkout shows and no commit sweeps up."""
    worktree = Path(a.worktree).resolve()
    # the app's turns and auto-review threads end without a script turn
    history_copy.sweep_history(worktree, budget_s=30, wait_s=5)
    start, text = reports.report_text(worktree, a.since)
    reports.note_report_time(worktree)
    write = getattr(a, "write", None)
    if write:
        path = Path(write).expanduser().resolve() if isinstance(write, str) else \
            repository.loop_dir(worktree) / "reports" / f"{datetime.now().strftime('%Y-%m-%d-%H%M')}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(status_md.relink(text, str(path.parent), root=str(worktree)))
        print(json.dumps({"written": str(path), "since": datetime.fromtimestamp(start, timezone.utc)
                          .strftime("%Y-%m-%dT%H:%M:%SZ")}))
        return
    print(status_md.relink(text, None), end="")


def cmd_watch(a: argparse.Namespace) -> None:
    """Waits for the supervisor's next wake and prints it. With no supervisor to wait on (none can start, or the
    tests turn it off), it reads the records itself, as `watch` did before the supervisor."""
    worktree = Path(a.worktree).resolve()
    if not_yet := settings.unplanned(worktree):
        emit.emit("INVALID", problems=[not_yet["reason"]], next=not_yet["next"])
    prof = settings.profile(worktree)
    again = commandline.next_cmd(commandline.loop_cmd("watch", "--worktree", str(worktree),
                                                      *(["--runs"] if a.runs else [])), "lead",
                                 watch.WATCH_WHY)
    if config.SUPERVISOR_ON and supervisor.ensure_supervisor(worktree, restart=True):
        if got := supervisor.wait_for_wake(worktree):
            emit.emit(got[0], **got[1], next=again)
    word, fields = watch.watch_wake(worktree, prof, a.runs)
    emit.emit(word, **fields, next=again)
