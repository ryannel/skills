"""Result files, the running marks, the installed version and fitting a `next`."""
from __future__ import annotations

import json
import os
import re
import shlex
import sys
import time
from pathlib import Path

from orchestrate import config
from orchestrate import helpers
from orchestrate import runtime
from orchestrate import commandline
from orchestrate import repository
from orchestrate import settings
from orchestrate.results import changes


RUNS_FILE = "last-runs.json"  # per module: the host and review host of its latest build run


def known_run(worktree: str, module: str) -> dict:
    """The hosts of the latest build run of `module` in the repository `worktree` belongs to, or {}: this process's
    own, else the repository's file."""
    if module.upper() in runtime.RUN_HERE:
        return runtime.RUN_HERE[module.upper()]
    try:
        return json.loads((Path(repository.git_common_dir(Path(worktree))) / "orchestrate" / RUNS_FILE).read_text()).get(
            module.upper()) or {}
    except Exception:
        return {}


def project_profile(worktree: str) -> dict:
    """The settings of the project `worktree` belongs to, read from its own ORCHESTRATE.md, or the main branch's when that
    copy is only behind it, as every command reads them. The profile this
    process loaded last can be another project's, or none, as when a planner's result is written by a later
    command: then an Agents table that routes builds was missed, and the `next` named a host that `run` refuses
    without --why. The last loaded profile is left as it was, and any warning is the command's own to give."""
    saved, err = dict(runtime.LAST_PROFILE), sys.stderr
    try:
        sys.stderr = open(os.devnull, "w")
        return settings.profile(Path(worktree), missing_ok=True, flat_ok=True, old_ok=True, read_tip=True)
    except BaseException:
        return saved.get("prof") or {}
    finally:
        sys.stderr.close()
        sys.stderr = err
        runtime.LAST_PROFILE.clear()
        runtime.LAST_PROFILE.update(saved)


def fit_command(command: str | None) -> str | None:
    """A `run` or design `review` command given the hosts of the module's latest build run on this machine, where it
    names none: the host and review host on `run`, the review host on a design review. The worktree is left as the
    command names it. A work package review gets no host here: `review` takes the builder's from the Ready for Review record."""
    prefix = shlex.join(["python3", str(config.LOOP)]) + " "
    if not isinstance(command, str) or not command.startswith(prefix):
        return command
    try:
        argv = shlex.split(command)
    except ValueError:
        return command
    flag = lambda name: argv.index(name) + 1 if name in argv and argv.index(name) + 1 < len(argv) else None
    w, m = flag("--worktree"), flag("--module")
    if len(argv) < 3 or argv[2] not in ("run", "review") or w is None or m is None:
        return command
    design = argv[2] == "review" and flag("--work-package") is not None and argv[flag("--work-package")] == "design"
    if argv[2] == "review" and not design:
        return command
    known = known_run(argv[w], argv[m])
    if not known:
        return command
    prof = project_profile(argv[w])
    if argv[2] == "run":
        if "--host" not in argv and known.get("host") and not settings.route_role(prof, "build"):
            argv += ["--host", known["host"]]
        if "--review-host" not in argv and known.get("review_host") and not settings.route_role(prof, "review"):
            argv += ["--review-host", known["review_host"]]
    elif "--host" not in argv and known.get("review_host") and not settings.route_role(prof, "design"):
        argv += ["--host", known["review_host"]]
    return shlex.join(argv)


def current_command(command: str | None) -> str | None:
    """A command for this script, pointed at the newest copy installed beside it. A run that started before an
    update finishes on the old copy, and in Thrum its `next` sent the lead back to the old version."""
    prefix = shlex.join(["python3", str(config.LOOP)]) + " "
    if not isinstance(command, str):
        return command
    env, rest = re.match(r"((?:[A-Z_][A-Z0-9_]*=\S*\s+)*)(.*)", command, re.DOTALL).groups()  # ORCHESTRATE_VISIBLE=1 …
    if rest.startswith(prefix) and (newer := newer_install()):
        return env + shlex.join(["python3", newer]) + " " + rest[len(prefix):]
    return command


def fit_next(then):
    """`fit_command` and `current_command` over a `next` field's commands, nested `then`s included. Each command
    also gets `argv`, the same command as a list of words, for a lead that runs it without a shell."""
    if isinstance(then, dict):
        out = {k: (current_command(fit_command(v)) if k in ("command", "then", "alternative") and isinstance(v, str)
                   else fit_next(v) if k == "then" else v) for k, v in then.items()}
        if isinstance(out.get("command"), str):
            try:
                out["argv"] = shlex.split(out["command"])
            except ValueError:
                pass
            else:  # a leading VAR=value is the shell's; as a list of words it runs through `env`
                if out["argv"] and re.match(r"[A-Z_][A-Z0-9_]*=", out["argv"][0]):
                    out["argv"] = ["env", *out["argv"]]
        return out
    return then


def fit_nexts(value):
    """`fit_next` over every `next` in a result's fields, the ones nested in lists and other fields too (each of
    `ready`'s `can_start`, a run's `design_review`), so each gets its `argv` and points at the newest copy."""
    if isinstance(value, dict):
        return {k: fit_next(v) if k == "next" and isinstance(v, dict) else fit_nexts(v) for k, v in value.items()}
    if isinstance(value, list):
        return [fit_nexts(v) for v in value]
    return value


def new_command() -> None:
    """Forgets what an earlier command in this process left for result lines (one process can run several)."""
    runtime.EMIT_EXTRA.clear()
    runtime.LAUNCH_HOSTS.clear()
    runtime.HOSTS_USED.clear()
    runtime.RUN_HERE.clear()
    runtime.COMMAND_STARTED[0] = time.time()


def script_version(path: Path) -> tuple[int, ...] | None:
    """The version of the copy of this script at `path`, from its plugin cache folder (`.../orchestrate/<version>/`),
    or None outside one."""
    parts = path.parts
    for i in range(len(parts) - 1, 0, -1):
        if parts[i - 1] == "orchestrate" and (v := helpers.version_tuple(parts[i])):
            return v
    return None


def newer_install() -> str | None:
    """A newer copy of this script installed beside this one, when this one runs from a plugin cache
    (`.../orchestrate/<version>/...`). In Thrum the lead kept a cached copy's path in its notes and started builders
    on 1.7.1 for a day after 2.0.0 was installed."""
    parts = config.LOOP.parts
    for i in range(len(parts) - 1, 0, -1):
        if parts[i - 1] == "orchestrate" and helpers.version_tuple(parts[i]):
            ours, root, rest = helpers.version_tuple(parts[i]), Path(*parts[:i]), Path(*parts[i + 1:])
            try:
                found = [(helpers.version_tuple(d.name),
                          d / rest) for d in root.iterdir() if helpers.version_tuple(d.name)]
            except OSError:
                return None
            newer = sorted((v, path) for v, path in found if v > ours and path.exists())
            return str(newer[-1][1]) if newer else None
    return None


VERSION_FILE = "version.json"  # under <git common dir>/orchestrate: the version of the script that last printed a result


def version_change(worktree: Path) -> dict | None:
    """What changed since the version of the script that last printed a result in this repository, as `{version:
    lines}`, once: the note is updated at the same time. Before 2.1.0 the script kept no such note, so a repository
    with the script's files from before this command started ran an older version. One with none is new, and gets
    nothing."""
    try:
        common = repository.git(worktree, "rev-parse", "--git-common-dir")
        if common.returncode != 0:
            return None
        folder = (worktree / common.stdout.strip()).resolve() / "orchestrate"
        path = folder / VERSION_FILE
        try:
            seen = json.loads(path.read_text()).get("version")
        except (OSError, ValueError, AttributeError):
            seen = None
        if seen == config.VERSION:
            return None
        older = seen is not None or (folder.is_dir() and any(
            f.is_file() and f.name != VERSION_FILE and f.stat().st_mtime < runtime.COMMAND_STARTED[0]
            for f in folder.iterdir()))
        folder.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"version": config.VERSION, "at": helpers.now()}) + "\n")
        since = helpers.version_tuple(seen) if seen else None
        changed = {v: lines for v, lines in changes.CHANGES.items()
                   if helpers.version_tuple(v) <= helpers.version_tuple(config.VERSION) and (since is None
                                                                                             or helpers.version_tuple(v) > since)}
        return changed if older and changed else None
    except Exception:
        return None


def result_name(module: str | None, work_package: str | None, command: str | None) -> str:
    """The result file's name: <MODULE>-<work package>-<command>.json, leaving out what the command doesn't have."""
    name = "-".join(x for x in (module, work_package, command) if x)
    return re.sub(r"[^A-Za-z0-9._-]", "_", name or "result") + ".json"


def result_file(worktree: Path, fields: dict) -> Path | None:
    """Where this result is also written, so a lead that ran the command in the background reads it from a known
    file: in Thrum the lead spent 40 commands digging the JSON line out of mixed output."""
    if not worktree.is_dir() or repository.git(worktree, "rev-parse", "--git-common-dir").returncode:
        return None
    try:
        path = repository.loop_dir(worktree) / "results" / result_name(fields.get("module"), fields.get("work_package"),
                                                                       sys.argv[1] if len(sys.argv) > 1 else "")
        path.parent.mkdir(parents=True, exist_ok=True)
        return path
    except OSError:
        return None


# The commands whose result file a lead waits on. Each marks its file RUNNING as it starts, so a file left by an
# earlier attempt is never read as this one's result: in Thrum an `unblock` the parser refused left the previous
# run's result in place, and the lead read it as the new run's for an hour.
MARKED_COMMANDS = ("run", "review", "plan", "unblock")


def results_to_mark(target: dict) -> list[Path]:
    """The result files a lead could read for this command: the one its flags name, and when it names a module but no
    work package (a `run` finds its own), that module's latest work package file for the same command, the one a lead
    following the module reads. Older work packages' results are left alone. A file another live command has marked
    RUNNING is that command's, and is left out."""
    tree = Path(target["worktree"]).resolve()
    if not tree.is_dir() or repository.git(tree, "rev-parse", "--git-common-dir").returncode != 0:
        return []  # not a repository: there is no shared place for result files
    try:
        folder = repository.loop_dir(tree) / "results"
    except Exception:
        return []
    module = (target.get("module") or "").upper() or None
    paths = [folder / result_name(module, target.get("work_package"), target["command"])]
    if module and not target.get("work_package") and folder.is_dir():
        pattern = re.compile(rf"{re.escape(module)}-(WP\d[A-Za-z0-9.]*|design)-{re.escape(target['command'])}\.json",
                             re.IGNORECASE)
        found = [f for f in folder.iterdir() if pattern.fullmatch(f.name)]
        paths += [max(found, key=lambda f: f.stat().st_mtime)] if found else []
    return [p for p in paths if not held_by_another(p)]


def held_by_another(path: Path) -> bool:
    """Whether the result file says RUNNING for a process other than this one that is still alive."""
    try:
        line = json.loads(path.read_text())
        pid = int(line.get("pid") or 0)
        if line.get("result") != "RUNNING" or not pid or pid == os.getpid():
            return False
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except (OSError, ValueError, TypeError, AttributeError):
        return False


def mark_running(argv: list[str], worktree: str | None) -> None:
    """Replaces this command's result files with a RUNNING line naming this process, until its own result is
    written. Never fails the command."""
    target = commandline.argv_target(argv, worktree)
    if target["command"] not in MARKED_COMMANDS or not target["worktree"]:
        return
    line = json.dumps({"result": "RUNNING", **{k: target[k] for k in ("module", "work_package") if target[k]},
                       "command": shlex.join(["python3", str(config.LOOP), *argv]), "pid": os.getpid(),
                       "started": helpers.now(),
                       "why": "this command hasn't finished; its result replaces this line when it does. If its pid "
                              "is no longer running, it was stopped before it could write one",
                              "version": config.VERSION})
    for path in results_to_mark(target):
        try:
            runtime.MARKED[path] = path.read_text() if path.exists() else None
            if runtime.MARKED[path] is not None:
                runtime.MARKED_TIMES[path] = path.stat().st_mtime
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(line + "\n")
        except OSError:
            runtime.MARKED.pop(path, None)


def own_step_file(path: Path) -> bool:
    """Whether a step writes this result file itself. A review's file is its own: the command running the steps is a
    `run` or a `plan`, whose files are named for those commands, so without this a review that ran as a step left
    the file of an earlier review in place, which read as this one's result. A step's `run` or `plan` file is the
    one a lead waits on for the whole command, so the command running the steps writes it."""
    return path.name.endswith("-review.json") and not held_by_another(path)


def steps_result_for(marked: Path, final: dict, written: Path | None) -> str | None:
    """What a file marked RUNNING by a command that ran several steps gets: the last result, when it is about the
    file's module, or else the last result of a step about that module, so a file named for one module never holds
    another's result. The steps after it went on to other modules, and `continued_in` names where the last one is.
    None when the file is named for one work package and that result is about another: a `run` given no work package
    marks the module's newest file before it knows which one it will build, and the file gets back what it held."""
    def other_package(line: dict) -> bool:
        named = re.search(r"-(WP\d[A-Za-z0-9.]*|design)-[a-z]+\.json$", marked.name, re.IGNORECASE)
        package = str(line.get("work_package") or "")
        return bool(named and package and named.group(1).lower() != package.lower())

    def about(line: dict) -> bool:
        module = re.sub(r"[^A-Za-z0-9._-]", "_", str(line.get("module") or ""))
        return bool(module) and re.fullmatch(re.escape(module) + r"(?:-design|-WP[\d.]+)?-(?:"
                                             + "|".join(MARKED_COMMANDS) + r")\.json", marked.name) is not None

    if about(final) or not runtime.STEP_LINES:
        return None if about(final) and other_package(final) else json.dumps(final)
    own = next((l for l in reversed(runtime.STEP_LINES) if about(l)), None)
    if own is None:
        return json.dumps(final)
    if other_package(own):
        return None
    return json.dumps({**own, "version": config.VERSION, **({"continued_in": str(written)} if written else {})})


def unmark(written: Path | None) -> None:
    """Puts back the result files this command marked but didn't write its result to: the other work packages' files of
    a `run` that found its own work package."""
    for path, before in list(runtime.MARKED.items()):
        # The marked name is upper-cased and the written one spelt as the module's folder is, which on a
        # case-insensitive disk is the same file.
        if written and path.parent == written.parent and path.name.lower() == written.name.lower():
            continue
        try:
            if before is None:
                path.unlink(missing_ok=True)
            else:
                path.write_text(before)
                if (then := runtime.MARKED_TIMES.get(path)) is not None:
                    # its old time too, because the newest result file is read as the module's latest result
                    os.utime(path, (then, then))
        except OSError:
            pass
    runtime.MARKED.clear()
    runtime.MARKED_TIMES.clear()


RESULT_KEPT = ("result", "module", "work_package", "host", "model", "verdict", "version", "reason", "why", "blocked",
               "problems")


def note_result(folder: Path, line: dict) -> None:
    """Appends a short copy of every result to <git common dir>/orchestrate/results.jsonl, with its time and command,
    because each file under results/ keeps only the latest result for its work package and command, and the delivery
    history counts refusals and failures from the whole list. Never fails the caller."""
    try:
        row = {"at": helpers.now(), "command": sys.argv[1] if len(sys.argv) > 1 else "",
               **{k: (v[:400] if isinstance(v, str) else v) for k in RESULT_KEPT if (v := line.get(k)) is not None}}
        if isinstance(row.get("problems"), list):  # an Invalid result's reason
            row["problems"] = "; ".join(map(str, row["problems"]))[:400]
        pins = [step["host_pin"] for step in line.get("steps_run") or [] if step.get("host_pin")]
        if not pins and line.get("host_pin"):
            pins.append(line["host_pin"])
        if pins:
            row["host_pins"] = list({tuple(pin.items()): pin for pin in pins}.values())
        with open(folder / "results.jsonl", "a") as handle:
            handle.write(json.dumps(row) + "\n")
    except Exception:
        pass
