"""What every step of the scan returns, and how one says that it couldn't measure something."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

# Pinned, because a new version counts differently and would look like a change in the project.
TOOLS = {"lizard": "lizard==1.26.2", "jscpd": "jscpd==5.4.4"}


class NotMeasured(Exception):
    """This step can't run here. The message says why, and it goes into the report."""


@dataclass
class Options:
    network: bool = True           # may look up public packages and download the pinned tools
    personal: bool = False         # may read the agent memories and session records kept outside the repository
    navigation: int = 60           # how many past commits the navigation trial asks about
    checks: list[str] = field(default_factory=list)   # the project's own check commands to run
    relay: Path | None = None      # agent-relay's script, which starts the agent for the navigation trial


@dataclass
class Found:
    """facts are measurements. leads are what a tool suspects, for a reader to judge. broken are the project's own
    rules that its own checks report as broken. missing says what couldn't be measured."""
    facts: dict = field(default_factory=dict)
    leads: list[dict] = field(default_factory=list)
    broken: list[dict] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    detail: dict = field(default_factory=dict)      # what health.py needs from this step, too long to write out

    def lead(self, kind: str, file: str, line: int | None, what: str, **more) -> None:
        self.leads.append({"kind": kind, "file": file, "line": line, "what": what, **more})


def run_tool(name: str, *args: str, cwd: Path, options: Options, timeout: int = 900) -> str:
    """Run one of the pinned tools through uvx and return what it printed."""
    uvx = shutil.which("uvx")
    if not uvx:
        raise NotMeasured(f"{name} needs uvx, which isn't installed (https://docs.astral.sh/uv/)")
    offline = [] if options.network else ["--offline"]
    # UV_NO_CONFIG, so that a uv.toml in the project under review can't choose where the tool comes from.
    env = {**os.environ, "UV_NO_CONFIG": "1"}
    try:
        p = subprocess.run([uvx, *offline, "--from", TOOLS[name], name, *args], cwd=cwd, env=env, capture_output=True,
                           text=True, errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        raise NotMeasured(f"{name} took longer than {timeout // 60} minutes") from None
    # Exit 1 can mean findings, but uvx also uses it when the tool never started.
    output = {"lizard": bool(p.stdout.strip()), "jscpd": False}
    if name == "jscpd" and "-o" in args:
        report = "basta-report.json" if "--dead-code" in args else "jscpd-report.json"
        output[name] = (Path(args[args.index("-o") + 1]) / report).is_file()
    if p.returncode and not (p.returncode == 1 and output[name]):
        raise NotMeasured(f"{name} failed: {(p.stderr or p.stdout).strip()[-300:]}")
    return p.stdout


def read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise NotMeasured(f"{path.name} couldn't be read: {e}") from None
