"""Deterministic CSS design-token contrast, colour-space and typography-scale auditor."""

from __future__ import annotations

import colorsys
import math
import re
from pathlib import Path

from .discover import load_ignores, walk_repo_files

VAR_DECL_RE = re.compile(r"--([a-zA-Z0-9_-]+)\s*:\s*([^;{}]+);")
VAR_REF_RE = re.compile(r"^var\(\s*--([a-zA-Z0-9_-]+)(?:\s*,\s*([^)]+))?\s*\)$")
FONT_SIZE_RE = re.compile(r"font-size\s*:\s*([0-9.]+)(px|rem)\b")
HEX_RE = re.compile(r"^#([0-9a-fA-F]{3,8})$")
RGBA_RE = re.compile(
    r"^rgba?\(\s*([0-9.]+%?)\s*(?:,\s*|\s+)([0-9.]+%?)\s*(?:,\s*|\s+)([0-9.]+%?)(?:\s*[,/]\s*([0-9.]+%?))?\s*\)$",
    re.I,
)
HSLA_RE = re.compile(
    r"^hsla?\(\s*([0-9.]+)(?:deg)?\s*(?:,\s*|\s+)([0-9.]+)%\s*(?:,\s*|\s+)([0-9.]+)%(?:\s*[,/]\s*([0-9.]+%?))?\s*\)$",
    re.I,
)
BARE_HSL_RE = re.compile(r"^([0-9.]+)\s+([0-9.]+)%\s+([0-9.]+)%(?:\s*/\s*([0-9.]+%?))?$")
OKLCH_RE = re.compile(r"^oklch\(\s*([0-9.]+%?)\s+([0-9.]+)\s+([0-9.]+)(?:\s*/\s*([0-9.]+%?))?\s*\)$", re.I)


def _parse_alpha(raw: str | None) -> float:
    if not raw:
        return 1.0
    s = raw.strip()
    return (float(s[:-1]) / 100.0) if s.endswith("%") else float(s)


def _parse_chan(raw: str) -> float:
    s = raw.strip()
    return (float(s[:-1]) * 2.55) if s.endswith("%") else float(s)


def parse_color(raw: str) -> tuple[float, float, float, float] | None:
    """Parse #hex, rgb/rgba, hsl/hsla, Shadcn bare HSL triples, or oklch(...) into sRGB (0..255, 0..255, 0..255, 0..1)."""
    val = raw.strip()
    if m := HEX_RE.match(val):
        h = m.group(1)
        if len(h) == 3:
            return (int(h[0] * 2, 16), int(h[1] * 2, 16), int(h[2] * 2, 16), 1.0)
        if len(h) == 4:
            return (int(h[0] * 2, 16), int(h[1] * 2, 16), int(h[2] * 2, 16), int(h[3] * 2, 16) / 255.0)
        if len(h) == 6:
            return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), 1.0)
        if len(h) == 8:
            return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), int(h[6:8], 16) / 255.0)
    if m := RGBA_RE.match(val):
        return (_parse_chan(m.group(1)), _parse_chan(m.group(2)), _parse_chan(m.group(3)), _parse_alpha(m.group(4)))
    if m := (HSLA_RE.match(val) or BARE_HSL_RE.match(val)):
        h = (float(m.group(1)) % 360.0) / 360.0
        s = max(0.0, min(1.0, float(m.group(2)) / 100.0))
        l_val = max(0.0, min(1.0, float(m.group(3)) / 100.0))
        r, g, b = colorsys.hls_to_rgb(h, l_val, s)
        return (r * 255.0, g * 255.0, b * 255.0, _parse_alpha(m.group(4)))
    if m := OKLCH_RE.match(val):
        l_str, c_str, h_str, a_str = m.groups()
        L = float(l_str[:-1]) / 100.0 if l_str.endswith("%") else float(l_str)
        C = float(c_str)
        H = math.radians(float(h_str))
        alpha = _parse_alpha(a_str)
        a_lab = C * math.cos(H)
        b_lab = C * math.sin(H)
        l_ = (L + 0.3963377774 * a_lab + 0.2158037573 * b_lab) ** 3
        m_ = (L - 0.1055613458 * a_lab - 0.0638541728 * b_lab) ** 3
        s_ = (L - 0.0894841775 * a_lab - 1.2914855480 * b_lab) ** 3
        r_lin = +4.0767416621 * l_ - 3.3077115913 * m_ + 0.2309699292 * s_
        g_lin = -1.2684380046 * l_ + 2.6097574011 * m_ - 0.3413193965 * s_
        b_lin = -0.0041960863 * l_ - 0.7034186147 * m_ + 1.7076147010 * s_

        def to_srgb(x: float) -> float:
            x = max(0.0, min(1.0, x))
            return 255.0 * (12.92 * x if x <= 0.0031308 else (1.055 * (x ** (1.0 / 2.4)) - 0.055))

        return (to_srgb(r_lin), to_srgb(g_lin), to_srgb(b_lin), alpha)
    return None


def _resolve_var_value(raw: str, env: dict[str, str], depth: int = 0) -> str:
    val = raw.strip()
    if depth > 6:
        return val
    if m := VAR_REF_RE.match(val):
        ref_name, fallback = m.group(1), m.group(2)
        if ref_name in env:
            return _resolve_var_value(env[ref_name], env, depth + 1)
        if fallback is not None:
            return _resolve_var_value(fallback, env, depth + 1)
    return val


def _iter_css_blocks(text: str) -> list[tuple[str, str]]:
    """Extract (selector_or_at_rule, body) pairs with balanced braces, flattening @media prefers-color-scheme blocks."""
    clean = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    blocks: list[tuple[str, str]] = []
    i, n = 0, len(clean)
    while i < n:
        brace = clean.find("{", i)
        if brace == -1:
            break
        header = clean[i:brace].strip()
        depth, j = 1, brace + 1
        while j < n and depth > 0:
            if clean[j] == "{":
                depth += 1
            elif clean[j] == "}":
                depth -= 1
            j += 1
        body = clean[brace + 1 : j - 1]
        if header.startswith("@media") and "prefers-color-scheme" in header:
            scheme = "dark" if "dark" in header.lower() else ("light" if "light" in header.lower() else "media")
            for sub_sel, sub_body in _iter_css_blocks(body):
                blocks.append((f"@media-{scheme} {sub_sel}", sub_body))
        else:
            blocks.append((header, body))
        i = j
    return blocks


def _theme_name_for_selector(selector: str) -> str | None:
    sel = selector.strip()
    if sel.startswith("@media-dark") and (":root" in sel or "html" in sel or "body" in sel):
        return "dark"
    if sel.startswith("@media-light") and (":root" in sel or "html" in sel or "body" in sel):
        return "light"
    if m := re.search(r"\[data-(?:theme|color-mode|bs-theme)=['\"]?([a-zA-Z0-9_-]+)['\"]?\]", sel):
        return m.group(1).lower()
    if re.search(r"(?:^|[\s,:])\.dark(?:\b|$)", sel):
        return "dark"
    if re.search(r"(?:^|[\s,:])\.light(?:\b|$)", sel):
        return "light"
    if sel in {":root", "html", "body", ":host"} or ":root" in sel.split(","):
        return "default"
    return None


def blend(fg: tuple[float, float, float, float], bg: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    a = fg[3]
    return (
        fg[0] * a + bg[0] * (1.0 - a),
        fg[1] * a + bg[1] * (1.0 - a),
        fg[2] * a + bg[2] * (1.0 - a),
        1.0,
    )


def rel_luminance(rgb: tuple[float, float, float, float]) -> float:
    def chan(v: float) -> float:
        s = max(0.0, min(1.0, v / 255.0))
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

    return 0.2126 * chan(rgb[0]) + 0.7152 * chan(rgb[1]) + 0.0722 * chan(rgb[2])


def wcag_ratio(fg: tuple[float, float, float, float], bg: tuple[float, float, float, float]) -> float:
    eff_fg = blend(fg, bg) if fg[3] < 0.999 else fg
    l1, l2 = rel_luminance(eff_fg), rel_luminance(bg)
    return round((max(l1, l2) + 0.05) / (min(l1, l2) + 0.05), 2)


def audit_tokens(root: Path, paths_filter: list[str] | None = None) -> dict:
    ignores = load_ignores(root)
    css_files = [f for f in walk_repo_files(root, ignores, paths_filter=paths_filter) if f.suffix.lower() in {".css", ".scss"}]

    themes: dict[str, dict[str, str]] = {}
    font_sizes: list[float] = []
    border_declarations = 0
    has_tabular_nums = False
    has_focus_visible = False

    for full in css_files:
        text = full.read_text(errors="replace")
        if "tabular-nums" in text:
            has_tabular_nums = True
        if ":focus-visible" in text:
            has_focus_visible = True
        border_declarations += len(re.findall(r"\bborder(?:-(?:top|bottom|left|right))?\s*:\s*1px\s+solid\b", text))
        for raw_val, unit in FONT_SIZE_RE.findall(text):
            try:
                px_val = float(raw_val) * (16.0 if unit == "rem" else 1.0)
                font_sizes.append(round(px_val, 2))
            except ValueError:
                pass
        for selector, body in _iter_css_blocks(text):
            tname = _theme_name_for_selector(selector)
            if tname is None:
                continue
            bucket = themes.setdefault(tname, {})
            for k, v in VAR_DECL_RE.findall(body):
                bucket[k] = v.strip()

    base_vars = dict(themes.get("default", {}))
    theme_reports: dict[str, dict] = {}
    semantic_pairs = [
        # Studio / custom semantic tokens
        ("text", "bg", 4.5),
        ("text", "surface", 4.5),
        ("text-soft", "surface", 4.5),
        ("text-muted", "bg", 4.5),
        ("text-muted", "surface", 4.5),
        ("muted", "bg", 4.5),
        ("muted", "surface", 4.5),
        ("muted", "surface-2", 4.5),
        ("muted", "surface-3", 4.5),
        ("cta-ink", "cta", 7.0),
        ("accent", "surface", 4.5),
        ("ok-text", "surface-2", 4.5),
        ("warn-text", "surface-2", 4.5),
        ("bad-text", "surface-2", 4.5),
        # Shadcn / Radix / Tailwind semantic tokens
        ("foreground", "background", 4.5),
        ("card-foreground", "card", 4.5),
        ("popover-foreground", "popover", 4.5),
        ("muted-foreground", "background", 4.5),
        ("muted-foreground", "card", 4.5),
        ("muted-foreground", "muted", 4.5),
        ("primary-foreground", "primary", 4.5),
        ("secondary-foreground", "secondary", 4.5),
        ("accent-foreground", "accent", 4.5),
    ]

    failures: list[dict] = []
    for tname, raw_vars in themes.items():
        merged = {**base_vars, **raw_vars}
        parsed = {
            k: c
            for k, v in merged.items()
            if (c := parse_color(_resolve_var_value(v, merged))) is not None
        }
        checks = []
        seen_pairs: set[tuple[str, str]] = set()
        for fg_key, bg_key, min_ratio in semantic_pairs:
            if fg_key in parsed and bg_key in parsed and (fg_key, bg_key) not in seen_pairs:
                seen_pairs.add((fg_key, bg_key))
                base_bg = parsed.get("surface") or parsed.get("background") or parsed.get("bg") or (24, 26, 30, 1.0)
                bg_col = blend(parsed[bg_key], base_bg) if parsed[bg_key][3] < 0.999 else parsed[bg_key]
                ratio = wcag_ratio(parsed[fg_key], bg_col)
                ok = ratio >= min_ratio
                entry = {"pair": f"--{fg_key} on --{bg_key}", "ratio": ratio, "required": min_ratio, "ok": ok}
                checks.append(entry)
                if not ok:
                    failures.append({"theme": tname, **entry})
        theme_reports[tname] = {"token_count": len(merged), "color_tokens_parsed": len(parsed), "checks": checks}

    distinct_sizes = sorted(set(font_sizes))
    sub_11_count = sum(1 for s in font_sizes if s < 11.0)

    return {
        "css_files": [f.relative_to(root).as_posix() for f in css_files],
        "themes": theme_reports,
        "contrast_failures": failures,
        "typography": {
            "distinct_px_sizes": distinct_sizes,
            "distinct_count": len(distinct_sizes),
            "declarations_under_11px": sub_11_count,
            "has_tabular_nums": has_tabular_nums,
        },
        "visual_excise_signals": {
            "solid_1px_border_rules": border_declarations,
            "has_focus_visible": has_focus_visible,
        },
    }


def format_tokens_markdown(rep: dict) -> str:
    typo = rep["typography"]
    exc = rep["visual_excise_signals"]
    lines = [
        "# Design Token, Contrast & Typography Audit",
        "",
        f"- **Themes parsed:** {', '.join(f'`{k}`' for k in rep['themes']) or 'none'}",
        f"- **Contrast failures:** {len(rep['contrast_failures'])}",
        f"- **Distinct `px` font sizes:** {typo['distinct_count']} ({', '.join(str(g).removesuffix('.0') + 'px' for g in typo['distinct_px_sizes'][:18])})",
        f"- **Declarations `< 11px`:** {typo['declarations_under_11px']} · **`tabular-nums`:** {typo['has_tabular_nums']} · **`:focus-visible`:** {exc['has_focus_visible']}",
        f"- **`1px solid` border rules (box-in-box signal):** {exc['solid_1px_border_rules']}",
        "",
    ]
    for tname, info in rep["themes"].items():
        lines.extend([
            f"## Theme: `{tname}` ({info['token_count']} tokens)",
            "",
            "| Pair | Contrast | Target | Status |",
            "|---|---:|---:|---|",
        ])
        for c in info["checks"]:
            lines.append(f"| `{c['pair']}` | {c['ratio']}:1 | {c['required']}:1 | {'PASS' if c['ok'] else 'FAIL'} |")
        lines.append("")
    return "\n".join(lines)
