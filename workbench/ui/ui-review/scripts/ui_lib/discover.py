"""Surface and flow discovery across web, desktop, mobile, canvas, agentic and CLI codebases."""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

EXCLUDED_DIRS = {
    ".git",
    ".hg",
    ".svn",
    ".ui-review",
    ".codebase-review",
    "node_modules",
    "dist",
    "build",
    "out",
    ".next",
    ".nuxt",
    ".svelte-kit",
    "target",
    "vendor",
    "venv",
    ".venv",
    "__pycache__",
    "coverage",
}

UI_EXTS = {".tsx", ".jsx", ".ts", ".js", ".vue", ".svelte", ".astro", ".html", ".css", ".scss", ".swift", ".dart", ".kt"}
CLI_EXTS = {".py", ".go", ".rs", ".ts", ".js", ".rb", ".sh"}
OVERLAY_NAME = re.compile(r"(Modal|Drawer|Dialog|Sheet|Popover|CommandPalette|Inspector)", re.I)
SHELL_NAME = re.compile(r"(layout|shell|navbar|sidebar|header|footer|appframe|navigation)\.", re.I)
TOKEN_NAME = re.compile(r"(tokens?|theme|palette|variables|tailwind\.config|globals?)\.(css|scss|ts|js|json)$", re.I)
ROUTE_JSX = re.compile(r"""<Route\b[^>]*?\bpath\s*=\s*[{"']([^"'}]+)["'}]""")
ROUTE_OBJ = re.compile(r"""\bpath\s*:\s*["'](/[^"']*)["']""")
TANSTACK_ROUTE = re.compile(r"""createFileRoute\(\s*["'](/[^"']*)["']\s*\)""")
CANVAS_HINT = re.compile(r"(<canvas\b|reactflow|@xyflow|pixi\.js|three|konva|d3-zoom|webgl)", re.I)
AGENT_HINT = re.compile(r"(useChat|StreamingText|ChatMessage|ToolCall|assistant-ui|ai/react|mcp)", re.I)
ARGPARSE_SUB = re.compile(r"""\.add_parser\(\s*["']([a-zA-Z0-9][\w-]*)["']""")
CLICK_TYPER_CMD = re.compile(r"""@(?:[\w.]+\.)?command\(\s*(?:name\s*=\s*)?["']?([a-zA-Z0-9][\w-]*)?["']?""")
COBRA_CMD = re.compile(r"""Use\s*:\s*["']([a-zA-Z0-9][\w-]*)""")
COMMANDER_CMD = re.compile(r"""\.command\(\s*["']([a-zA-Z0-9][\w-]*)""")


class UiError(Exception):
    """Actionable CLI error printed cleanly to stderr."""


def repo_root(start: Path | None = None) -> Path:
    if start is not None:
        return start.resolve()
    cur = Path.cwd().resolve()
    try:
        out = subprocess.run(
            ["git", "-C", str(cur), "rev-parse", "--show-toplevel"],
            text=True,
            capture_output=True,
            check=False,
        )
        if out.returncode == 0 and out.stdout.strip():
            return Path(out.stdout.strip()).resolve()
    except OSError:
        pass
    return cur


def head_commit(root: Path) -> str:
    try:
        out = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--short=12", "HEAD"],
            text=True,
            capture_output=True,
            check=False,
        )
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    except OSError:
        pass
    return "working-tree"


def file_digest(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()[:16]
    except OSError:
        return "missing"


def load_ignores(root: Path, extra: list[str] | None = None) -> list[str]:
    patterns = list(extra or [])
    ignore_file = root / ".ui-review" / "ignore"
    if ignore_file.is_file():
        for line in ignore_file.read_text(errors="replace").splitlines():
            clean = line.strip()
            if clean and not clean.startswith("#"):
                patterns.append(clean)
    return patterns


def is_ignored(rel: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatch(rel, pat) or rel.startswith(pat.rstrip("/") + "/") for pat in patterns)


def matches_paths(rel: str, paths_filter: list[str] | None) -> bool:
    if not paths_filter:
        return True
    for p in paths_filter:
        clean = p.strip().strip("/")
        if not clean:
            continue
        if rel == clean or rel.startswith(clean + "/") or fnmatch.fnmatch(rel, clean):
            return True
    return False


def walk_repo_files(root: Path, ignores: list[str], paths_filter: list[str] | None = None) -> list[Path]:
    files: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d for d in dirnames
            if d not in EXCLUDED_DIRS and not is_ignored(Path(dirpath, d).relative_to(root).as_posix(), ignores)
        )
        for fname in sorted(filenames):
            full = Path(dirpath, fname)
            rel = full.relative_to(root).as_posix()
            if not is_ignored(rel, ignores) and matches_paths(rel, paths_filter):
                files.append(full)
    return files


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug or "root"


def parse_ux_map(root: Path) -> list[dict]:
    """Parse docs/ux-map.md headings (`### Surface Name`) and Questions -> Destinations bullets."""
    ux_map = root / "docs" / "ux-map.md"
    if not ux_map.is_file():
        return []
    entries: list[dict] = []
    current: dict | None = None
    for raw in ux_map.read_text(errors="replace").splitlines():
        line = raw.strip()
        if line.startswith("### "):
            title = line[4:].strip()
            current = {"id": f"map:{slugify(title)}", "title": title, "questions": [], "shows": ""}
            entries.append(current)
        elif current is not None:
            if line.lower().startswith("- **shows:**"):
                current["shows"] = line.split(":", 1)[1].strip()
            elif ("→" in line or "->" in line) and not line.lower().startswith("- **questions"):
                arrow = "→" if "→" in line else "->"
                left, right = line.lstrip("-* ").split(arrow, 1)
                current["questions"].append({"question": left.strip().strip('"'), "destination": right.strip()})
    return entries


def _next_route_from_file(rel: str) -> str | None:
    parts = rel.split("/")
    for idx, seg in enumerate(parts):
        if seg in ("app", "pages", "routes"):
            tail = parts[idx + 1 :]
            if not tail:
                continue
            leaf = Path(tail[-1]).stem
            if seg == "app" and leaf == "page":
                route_segs = [s for s in tail[:-1] if not (s.startswith("(") and s.endswith(")")) and not s.startswith("@")]
                return "/" + "/".join(route_segs)
            if seg == "routes" and leaf in ("+page", "route", "index"):
                route_segs = [s for s in tail[:-1] if not (s.startswith("(") and s.endswith(")"))]
                return "/" + "/".join(route_segs)
            if seg == "pages" and not leaf.startswith("_") and "api" not in tail[:-1]:
                route_segs = tail[:-1] + ([] if leaf == "index" else [leaf])
                return "/" + "/".join(route_segs)
    return None


def _flow_for_route(route: str) -> str:
    segs = [s for s in route.strip("/").split("/") if s and not s.startswith((":", "[", "{"))]
    return slugify(segs[0]) if segs else "core"


def discover_repository(
    root: Path,
    extra_ignores: list[str] | None = None,
    max_per_flow: int = 5,
    paths_filter: list[str] | None = None,
) -> dict:
    """Enumerate surfaces, shared shell/token files, mediums and bounded flow subgraphs."""
    root = root.resolve()
    ignores = load_ignores(root, extra_ignores)
    override_file = root / ".ui-review" / "surfaces.json"
    if override_file.is_file() and not paths_filter:
        data = json.loads(override_file.read_text())
        data.setdefault("root", str(root))
        data.setdefault("commit", head_commit(root))
        return data

    files = walk_repo_files(root, ignores, paths_filter=paths_filter)
    surfaces: dict[str, dict] = {}
    shells: list[str] = []
    tokens: list[str] = []
    mediums: set[str] = set()

    def add_surface(sid: str, kind: str, label: str, medium: str, flow: str, rel_file: str, route: str | None = None) -> None:
        mediums.add(medium)
        entry = surfaces.get(sid)
        if entry is None:
            surfaces[sid] = {
                "id": sid,
                "kind": kind,
                "label": label,
                "route": route,
                "medium": medium,
                "flow": flow,
                "backing_files": [rel_file],
            }
        elif rel_file not in entry["backing_files"]:
            entry["backing_files"].append(rel_file)

    pkg_json = root / "package.json"
    if pkg_json.is_file():
        try:
            pkg = json.loads(pkg_json.read_text(errors="replace"))
            bins = pkg.get("bin")
            if isinstance(bins, str):
                add_surface(f"cli:{pkg.get('name', 'cli')}", "cli-command", pkg.get("name", "cli"), "cli-tui", "cli", "package.json")
            elif isinstance(bins, dict):
                for bname, bpath in sorted(bins.items()):
                    add_surface(f"cli:{bname}", "cli-command", bname, "cli-tui", "cli", str(bpath).lstrip("./"))
        except ValueError:
            pass

    for full in files:
        rel = full.relative_to(root).as_posix()
        if "/tests/" in f"/{rel}" or rel.startswith("tests/") or ".test." in rel or ".spec." in rel:
            continue
        ext = full.suffix.lower()
        name = full.name

        if TOKEN_NAME.search(name):
            tokens.append(rel)
        if SHELL_NAME.search(name) and ext in UI_EXTS:
            shells.append(rel)

        if ".stories." in name:
            stem = name.split(".stories.", 1)[0]
            add_surface(f"story:{slugify(stem)}", "story", stem, "web-desktop", "components", rel)
            continue

        if ext in UI_EXTS:
            try:
                text = full.read_text(errors="replace")
            except OSError:
                text = ""
            if ext in {".css", ".scss"} and ":root" in text and "--" in text and rel not in tokens:
                tokens.append(rel)
            if ext == ".html":
                shells.append(rel)
                page_route = "/" if full.stem == "index" else f"/{full.stem}.html"
                add_surface(f"page:{full.stem}", "html-entry", full.name, "web-desktop", slugify(full.stem), rel, route=page_route)
            if CANVAS_HINT.search(text):
                mediums.add("canvas-spatial")
            if AGENT_HINT.search(text):
                mediums.add("agentic-conversational")

            medium = "mobile-touch" if ext in {".swift", ".dart", ".kt"} else "web-desktop"
            route = _next_route_from_file(rel)
            if route is not None:
                sid = f"route:{route}"
                add_surface(sid, "route", route, medium, _flow_for_route(route), rel, route=route)

            for match in ROUTE_JSX.findall(text) + ROUTE_OBJ.findall(text) + TANSTACK_ROUTE.findall(text):
                clean_route = match if match.startswith("/") else f"/{match}"
                add_surface(
                    f"route:{clean_route}",
                    "route",
                    clean_route,
                    medium,
                    _flow_for_route(clean_route),
                    rel,
                    route=clean_route,
                )

            if OVERLAY_NAME.search(full.stem):
                parent_flow = slugify(Path(rel).parent.name) if Path(rel).parent.name not in ("components", "ui", "src") else "shared-overlays"
                add_surface(f"overlay:{slugify(full.stem)}", "overlay", full.stem, medium, parent_flow, rel)
            elif medium == "mobile-touch" and full.stem.endswith(("View", "Screen", "Page")):
                add_surface(f"screen:{slugify(full.stem)}", "screen", full.stem, medium, slugify(Path(rel).parent.name), rel)

        if ext in CLI_EXTS:
            try:
                text = full.read_text(errors="replace")
            except OSError:
                continue
            cmds = set(ARGPARSE_SUB.findall(text)) | set(COBRA_CMD.findall(text)) | set(COMMANDER_CMD.findall(text))
            for cm in CLICK_TYPER_CMD.findall(text):
                if cm:
                    cmds.add(cm)
            if cmds:
                cli_group = slugify(full.stem)
                for cmd in sorted(cmds):
                    add_surface(f"cli:{cli_group}:{cmd}", "cli-command", f"{full.stem} {cmd}", "cli-tui", f"cli-{cli_group}", rel)
            elif "argparse.ArgumentParser" in text and not cmds:
                add_surface(f"cli:{slugify(full.stem)}", "cli-command", full.stem, "cli-tui", f"cli-{slugify(full.stem)}", rel)

    ux_map_entries = parse_ux_map(root)
    for entry in ux_map_entries:
        if not any(slugify(s["label"]) == slugify(entry["title"]) for s in surfaces.values()):
            surfaces[entry["id"]] = {
                "id": entry["id"],
                "kind": "ux-map-surface",
                "label": entry["title"],
                "route": None,
                "medium": next(iter(sorted(mediums)), "web-desktop"),
                "flow": slugify(entry["title"].split("—")[0].split("-")[0]),
                "backing_files": ["docs/ux-map.md"],
            }

    file_hashes: dict[str, str] = {}
    for s in surfaces.values():
        s["backing_files"] = sorted(set(s["backing_files"]))
        for bf in s["backing_files"]:
            if bf not in file_hashes:
                file_hashes[bf] = file_digest(root / bf)
        s["digest"] = hashlib.sha256(
            "|".join(f"{bf}:{file_hashes[bf]}" for bf in s["backing_files"]).encode()
        ).hexdigest()[:16]

    for sh in sorted(set(shells + tokens)):
        if sh not in file_hashes:
            file_hashes[sh] = file_digest(root / sh)

    by_flow: dict[str, list[dict]] = {}
    for s in sorted(surfaces.values(), key=lambda x: (x["flow"], x["id"])):
        by_flow.setdefault(s["flow"], []).append(s)

    flows: list[dict] = []
    for flow_slug, items in sorted(by_flow.items()):
        for idx in range(0, len(items), max(1, max_per_flow)):
            chunk = items[idx : idx + max(1, max_per_flow)]
            part = f"{flow_slug}-{idx // max_per_flow + 1}" if len(items) > max_per_flow else flow_slug
            flows.append(
                {
                    "id": part,
                    "base_flow": flow_slug,
                    "surfaces": [c["id"] for c in chunk],
                    "mediums": sorted({c["medium"] for c in chunk}),
                    "backing_files": sorted({bf for c in chunk for bf in c["backing_files"]}),
                }
            )

    return {
        "root": str(root),
        "commit": head_commit(root),
        "mediums": sorted(mediums) or ["web-desktop"],
        "shared_shells": sorted(set(shells)),
        "token_files": sorted(set(tokens)),
        "surfaces": sorted(surfaces.values(), key=lambda x: x["id"]),
        "flows": flows,
        "ux_map": {
            "present": (root / "docs" / "ux-map.md").is_file(),
            "entries": ux_map_entries,
        },
        "file_hashes": file_hashes,
    }
