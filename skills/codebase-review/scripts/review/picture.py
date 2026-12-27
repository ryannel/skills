"""One page that shows the state of the code: a map of every file, the trend, the parts and the hotspots."""

from __future__ import annotations

import collections
import json
from pathlib import Path

from .repo import Repo

TEMPLATE = Path(__file__).resolve().parents[2] / "assets" / "picture.html"


def draw(repo: Repo, measurements: dict, files: dict[str, dict]) -> str:
    health = measurements["health"]
    parts = collections.defaultdict(list)
    for path, f in files.items():
        inside = path.removeprefix(f["part"] + "/")
        parts[f["part"]].append([inside, f["lines"], f["heat_percent"], round(100 * f["tangled_lines"] / f["lines"]),
                                 round(100 * f["copied_lines"] / f["lines"]), f["commits"], f["fixes"]])
    data = {"name": repo.root.name, "commit": measurements["commit"][:12], "scanned": measurements["scanned"][:10],
            "files": parts, "parts": health["parts"], "trend": health["trend"], "hotspots": health["hotspots"],
            "half": health["half_the_heat_is_in"],
            "structure": {k: v for k, v in measurements.get("structure", {}).items()
                          if k in ("propagation_cost_percent", "files_in_cycles")}}
    # "</" would end the script element early, whatever file name it came from.
    return TEMPLATE.read_text(encoding="utf-8").replace("/*DATA*/null", json.dumps(data, ensure_ascii=False).replace("</", "<\\/"))
