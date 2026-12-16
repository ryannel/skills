"""Where this copy of the script is installed, the hosts' programs and homes, and the defaults."""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # the scripts folder, for the sibling modules


def relay_scripts() -> Path | None:
    """Where agent-relay's scripts folder is. Orchestrate starts every agent through agent-relay, which installs with
    it: AGENT_RELAY_PATH names it, else it is a sibling skill (hosts that copy each skill to its own folder, such as
    Antigravity), else it is in the same repository (plugin caches that hold the whole repository)."""
    here = Path(__file__).resolve().parents[1] / "agent_loop.py"
    candidates = [Path(os.environ["AGENT_RELAY_PATH"]).expanduser()] if os.environ.get("AGENT_RELAY_PATH") else []
    candidates += [here.parents[2] / "agent-relay" / "scripts", here.parents[3] / "agent-relay" / "scripts"]
    return next((c for c in candidates if (c / "relay" / "hosts.py").is_file()), None)


_RELAY = relay_scripts()
if _RELAY is None:
    raise SystemExit("error: orchestrate needs the agent-relay skill, which starts its agents, and can't find it. "
                     "Install it with `python3 install.py --plugins agent-relay` from ryannel/skills, or set "
                     "AGENT_RELAY_PATH to its scripts folder.")
sys.path.insert(0, str(_RELAY))
from relay import codex as relay_codex  # noqa: E402  (found just above)


DEFAULT_MODELS = {"codex": "gpt-6.2-sol", "claude": "claude-opus-5-5", "antigravity": "gemini-4-neon"}
BUILT_IN_HOSTS = ("codex", "claude", "antigravity")  # the hosts the script has adapters for: sessions, tokens, pins
APP_HOSTS = ("codex", "claude")  # the hosts whose desktop apps can show the script's sessions
DEFAULT_MODEL = DEFAULT_MODELS["codex"]


DEFAULT_EFFORT = "medium"  # the house position for code; planners default to high
EFFORTS = {"low", "medium", "high", "xhigh", "max"}
CODEX = os.environ.get("ORCHESTRATE_CODEX") or shutil.which("codex") or \
    "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex"
CLAUDE = os.environ.get("ORCHESTRATE_CLAUDE") or shutil.which("claude") or "claude"
AGY = os.environ.get("ORCHESTRATE_AGY") or shutil.which("agy") or str(Path.home() / ".local/bin/agy")  # Antigravity's CLI
CODEX_HOME = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))


LOOP = Path(__file__).resolve().parents[1] / "agent_loop.py"  # the entry point, which every command names
SKILLS = LOOP.parents[2]  # the folder holding each role's skill: lead, planner, builder and reviewer


PROFILE_FILE = "ORCHESTRATE.md"


#
# Every `run`, `review` and `plan` process keeps a small record of itself in one folder per user, so `runs` can list
# what's running in every repository, whichever copy of this script started it. The repository's own folder can't do
# that, because nothing would know which repositories to look in. A record counts only while its process holds the
# flock on the `.lock` beside it. Writing records is best effort: where the folder can't be written (a sandboxed home)
# the script runs exactly as before, and `runs` still finds it in the process table, with what its command line says.

LOOPS_DIR = Path(os.environ.get("ORCHESTRATE_LOOPS_DIR") or
                 Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "orchestrate" / "loops")


# set in every item check the script runs, so `main-check` can tell an item check from a person or an agent asking
ITEM_CHECK_ENV = "ORCHESTRATE_ITEM_CHECK"


VERSION = "3.14.12"  # the orchestrate plugin's version, as in .claude-plugin/marketplace.json


AGENTS_HOME = Path.home() / ".agents"


CODEX_APP_CLI = relay_codex.APP_BUNDLED
CLAUDE_HOME = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


MAIN_CHECKS_DIR = "main-checks"


# A `run` or `plan` carries on through the steps the process makes routine, so the lead is woken for judgement and
# not to pass commands along. In Thrum about 170 agent sessions in 36 hours each cost the lead two turns, one to start
# the session and one to read its result; the lead was compacted four times, and wrote its own scripts to run `next`.
# Each step runs as a command of its own, `--one-step`, in a child process, so it takes the same locks, writes the
# same records and prints the same result as when the lead ran it. This process reads each result and decides whether
# the next step is routine. A step's process doesn't write result files: the lead reads this command's.
STEPS_ENV = "ORCHESTRATE_STEPS_PARENT"


RETURNING_ENV = "ORCHESTRATE_STEP_RETURNING"


# One supervisor per repository keeps the build moving and wakes the lead, so neither depends on the lead
# remembering to keep a background command running: on 23 Nov the Thrum lead sat idle with no builders and no
# `watch`, and nothing would have woken it. Any command that names a worktree starts the supervisor when none is
# running, so a reboot, a crash or a closed session mends itself at the next command any agent runs. The design and
# what each host offers are in workbench/orchestrate-cleanup/lead-wake/design.md.

SUPERVISOR_ON = os.environ.get("ORCHESTRATE_NO_SUPERVISOR") != "1"  # the tests turn it off, and on where they test it
SUPERVISED_ENV = "ORCHESTRATE_SUPERVISED"  # set in the runs the supervisor starts, and in the supervisor itself
