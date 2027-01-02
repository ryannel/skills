"""Deterministic UI site map, view/overlay inventory, control-density counter and Mermaid transition graph."""

from __future__ import annotations

import re
from pathlib import Path

from .discover import discover_repository, load_ignores, parse_ux_map, slugify, walk_repo_files

HTML_CONTAINER_RE = re.compile(
    r"""<(main|header|aside|section|div|dialog)\b([^>]*?\bid\s*=\s*["']([^"']+)["'][^>]*?)>""",
    re.I | re.S,
)
EXPORTED_COMPONENT_RE = re.compile(
    r"""\bexport\s+(?:default\s+)?function\s+([A-Z][A-Za-z0-9_]*(?:Page|View|Screen|Modal|Drawer|Dialog|Popover|Inspector|Layout|Shell))\b"""
)
PUSH_URL_RE = re.compile(r"""[`'"](\/[a-zA-Z0-9_${}:/?=&.-]+)[`'"]""")
OPEN_OVERLAY_RE = re.compile(r"""\b(open[A-Z][A-Za-z0-9_]*(?:Modal|Drawer|Dialog|Sheet|Popover|Panel))\b""")


def _count_controls_in_chunk(chunk: str) -> dict[str, int]:
    return {
        "buttons": len(re.findall(r"<(?:button|Button)\b", chunk)),
        "primary_ctas": len(
            re.findall(
                r"""(?:\bbtn-primary\b|\bdata-primary-cta\b|variant\s*=\s*["'](?:default|primary)["'])""",
                chunk,
            )
        ),
        "inputs": len(re.findall(r"<(?:input|Input)\b(?![^>]*type=['\"]hidden['\"])", chunk)),
        "selects": len(re.findall(r"<(?:select|Select)\b", chunk)),
        "textareas": len(re.findall(r"<(?:textarea|Textarea)\b", chunk)),
        "accordions": len(re.findall(r"<details\b", chunk, re.I)),
        "cards": len(re.findall(r"""(?:class|className)\s*=\s*["'{][^"'}]*\bcard\b""", chunk)),
    }


def _find_balanced_close(text: str, tag: str, open_end: int) -> int:
    open_re = re.compile(rf"<{tag}\b", re.I)
    close_re = re.compile(rf"</{tag}\s*>", re.I)
    depth = 1
    pos = open_end
    while depth > 0 and pos < len(text):
        next_open = open_re.search(text, pos)
        next_close = close_re.search(text, pos)
        if not next_close:
            return len(text)
        if next_open and next_open.start() < next_close.start():
            depth += 1
            pos = next_open.end()
        else:
            depth -= 1
            pos = next_close.end()
    return pos


def _extract_views(root: Path, files: list[Path]) -> list[dict]:
    views: list[dict] = []
    for full in files:
        if full.suffix.lower() not in {".html", ".svelte", ".vue", ".tsx", ".jsx"}:
            continue
        rel = full.relative_to(root).as_posix()
        try:
            text = full.read_text(errors="replace")
        except OSError:
            continue

        file_views_added = 0
        for m in HTML_CONTAINER_RE.finditer(text):
            tag, attrs, cid = m.group(1).lower(), m.group(2), m.group(3)
            lower_id = cid.lower()
            is_surface = (
                tag in {"header", "aside", "main", "dialog"}
                or lower_id.startswith(("view", "page", "screen", "panel", "rail", "sidebar"))
                or any(k in lower_id for k in ("modal", "drawer", "dialog", "popover", "inspector", "topbar", "workspace"))
                or 'role="dialog"' in attrs.lower()
            )
            if not is_surface:
                continue
            end_pos = _find_balanced_close(text, tag, m.end())
            chunk = text[m.start() : end_pos]
            line_no = text.count("\n", 0, m.start()) + 1
            kind = "chrome"
            if tag == "dialog" or "modal" in lower_id or "popover" in lower_id or "dialog" in lower_id:
                kind = "modal-popover"
            elif "drawer" in lower_id or "inspector" in lower_id:
                kind = "drawer"
            elif tag == "aside" or "rail" in lower_id or "sidebar" in lower_id:
                kind = "rail"
            elif tag == "main" or any(k in lower_id for k in ("view", "page", "screen", "workspace")):
                kind = "workspace-view"

            counts = _count_controls_in_chunk(chunk)
            total_controls = counts["buttons"] + counts["inputs"] + counts["selects"] + counts["textareas"]
            views.append({
                "id": cid,
                "kind": kind,
                "tag": tag,
                "file": rel,
                "line": line_no,
                "controls_total": total_controls,
                "counts": counts,
                "has_dialog_role": tag == "dialog" or 'role="dialog"' in attrs.lower(),
            })
            file_views_added += 1

        # For component-based SPAs (React/Vue/Svelte) without top-level HTML id= containers
        if file_views_added == 0 and full.suffix.lower() in {".tsx", ".jsx"}:
            for cm in EXPORTED_COMPONENT_RE.finditer(text):
                comp_name = cm.group(1)
                lower_name = comp_name.lower()
                kind = "workspace-view"
                if any(k in lower_name for k in ("modal", "dialog", "popover")):
                    kind = "modal-popover"
                elif any(k in lower_name for k in ("drawer", "inspector")):
                    kind = "drawer"
                elif any(k in lower_name for k in ("layout", "shell")):
                    kind = "chrome"
                counts = _count_controls_in_chunk(text[cm.start() :])
                total_controls = counts["buttons"] + counts["inputs"] + counts["selects"] + counts["textareas"]
                views.append({
                    "id": comp_name,
                    "kind": kind,
                    "tag": "component",
                    "file": rel,
                    "line": text.count("\n", 0, cm.start()) + 1,
                    "controls_total": total_controls,
                    "counts": counts,
                    "has_dialog_role": 'role="dialog"' in text.lower(),
                })
    return views


def _extract_js_transitions(files: list[Path]) -> dict:
    urls: set[str] = set()
    overlay_openers: set[str] = set()

    for full in files:
        if full.suffix.lower() not in {".js", ".ts", ".tsx", ".jsx", ".vue", ".svelte"}:
            continue
        try:
            text = full.read_text(errors="replace")
        except OSError:
            continue
        for u in PUSH_URL_RE.findall(text):
            if u.startswith("/api/") or u.endswith((".png", ".svg", ".css", ".js", ".json")):
                continue
            if len(u) > 1 and "/" in u:
                clean = re.sub(r"\$\{[^}]+\}", ":param", u)
                urls.add(clean)
        for op in OPEN_OVERLAY_RE.findall(text):
            overlay_openers.add(op)

    return {
        "url_patterns": sorted(urls),
        "overlay_openers": sorted(overlay_openers),
    }


def _parse_arch_surfaces(root: Path) -> set[str]:
    arch = root / "docs" / "ui" / "02-architecture-and-system.md"
    if not arch.is_file():
        return set()
    text = arch.read_text(errors="replace")
    return set(re.findall(r"^\|\s*`?(S\d+)`?\s*\|", text, re.M))


def build_sitemap(root: Path, paths_filter: list[str] | None = None, extra_ignores: list[str] | None = None) -> dict:
    root = root.resolve()
    ignores = load_ignores(root, extra_ignores)
    files = walk_repo_files(root, ignores, paths_filter=paths_filter)
    disc = discover_repository(root, extra_ignores=extra_ignores, paths_filter=paths_filter)
    html_views = _extract_views(root, files)
    transitions = _extract_js_transitions(files)
    ux_entries = parse_ux_map(root)
    arch_ids = _parse_arch_surfaces(root)

    hotspots: list[str] = []
    for v in html_views:
        if v["controls_total"] >= 14:
            hotspots.append(
                f"`{v['id']}` ({v['kind']}, {v['file']}:{v['line']}) packs {v['controls_total']} interactive controls "
                f"({v['counts']['buttons']} buttons, {v['counts']['inputs'] + v['counts']['selects'] + v['counts']['textareas']} inputs/selects, {v['counts']['cards']} cards)"
            )
        if v["counts"]["primary_ctas"] > 1:
            hotspots.append(
                f"`{v['id']}` ({v['file']}:{v['line']}) contains {v['counts']['primary_ctas']} competing primary CTAs"
            )

    return {
        "root": str(root),
        "commit": disc["commit"],
        "mediums": disc["mediums"],
        "discovered_surfaces": disc["surfaces"],
        "dom_containers": html_views,
        "transitions": transitions,
        "ux_map_entries": ux_entries,
        "architecture_ids_found": sorted(arch_ids),
        "density_hotspots": hotspots,
    }


def format_sitemap_markdown(sm: dict) -> str:
    lines = [
        f"# UI Site Map & Surface Catalogue (`{sm['commit']}`)",
        "",
        f"- **Mediums:** {', '.join(sm['mediums'])}",
        f"- **Discovered route/command surfaces:** {len(sm['discovered_surfaces'])}",
        f"- **Workspaces, rails & overlays:** {len(sm['dom_containers'])}",
        f"- **URL patterns in router:** {', '.join(f'`{u}`' for u in sm['transitions']['url_patterns']) or 'none detected'}",
        "",
    ]

    if sm["density_hotspots"]:
        lines.extend(["## Control-Density & Excise Hotspots", ""])
        for h in sm["density_hotspots"]:
            lines.append(f"- {h}")
        lines.append("")

    if sm["dom_containers"]:
        lines.extend([
            "## Workspace Views, Rails & Overlays Inventory",
            "",
            "| Surface / Container | Kind | Location | Controls | Primary CTAs | Cards | Accordions |",
            "|---|---|---|---:|---:|---:|---:|",
        ])
        for v in sm["dom_containers"]:
            c = v["counts"]
            lines.append(
                f"| `{v['id']}` | {v['kind']} | `{v['file']}:{v['line']}` | {v['controls_total']} | "
                f"{c['primary_ctas']} | {c['cards']} | {c['accordions']} |"
            )
        lines.append("")

    lines.extend(["## Navigation & User-Question Graph", "", "```mermaid", "flowchart LR"])
    if sm["ux_map_entries"]:
        for entry in sm["ux_map_entries"]:
            src = slugify(entry["title"])[:28]
            label = entry["title"].replace('"', "'")
            lines.append(f'  {src}["{label}"]')
            for q in entry.get("questions", [])[:4]:
                dst_raw = q["destination"].split("→")[-1].strip()
                dst = slugify(dst_raw)[:28]
                q_short = q["question"].replace('"', "'")[:36]
                lines.append(f'  {src} -->|"{q_short}"| {dst}["{dst_raw[:34].replace(chr(34), chr(39))}"]')
    elif sm["dom_containers"]:
        for idx, v in enumerate(sm["dom_containers"][:12]):
            nid = f"n{idx}_{slugify(v['id'])[:18]}"
            lines.append(f'  {nid}["{v["id"]} ({v["kind"]})"]')
    else:
        for idx, s in enumerate(sm["discovered_surfaces"][:12]):
            nid = f"s{idx}_{slugify(s['id'])[:18]}"
            lines.append(f'  {nid}["{s["label"]}"]')
    lines.extend(["```", ""])
    return "\n".join(lines)
