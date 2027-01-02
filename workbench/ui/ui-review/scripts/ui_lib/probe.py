"""Zero-LLM deterministic UI probes: static token/state analysis, CLI/TTY checks and optional Playwright geometry/contrast probes."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import shlex
import subprocess
import time
from pathlib import Path

from .discover import UI_EXTS, discover_repository, load_ignores, walk_repo_files

HEX_COLOR = re.compile(r"#[0-9a-fA-F]{3,8}\b")
RGB_HSL_OKLCH = re.compile(r"\b(?:rgba?|hsla?|oklch)\s*\(", re.I)
TAILWIND_ARB_COLOR = re.compile(
    r"\b(?:bg|text|border|fill|stroke|ring|from|via|to)-\[(?:#[0-9a-fA-F]{3,8}|(?:rgba?|hsla?|oklch)\([^\]]+\))\]"
)
INLINE_STYLE_ATTR = re.compile(r"""\bstyle\s*=\s*(?:["']([^"']+)["']|\{\{([^}]+)\}\})""", re.S)
HIGH_Z = re.compile(r"(?:z-index\s*:\s*([1-9]\d{2,})|\bz-\[(\d{3,})\])")
OUTLINE_NONE = re.compile(r"(?:outline\s*:\s*(?:none|0)\b|\boutline-none\b)")
FOCUS_VISIBLE = re.compile(r"focus-visible")
CLICK_HANDLER_ATTR = re.compile(r"\b(?:onClick|onclick|v-on:click)\s*=|@click\s*=|\bon:click\s*=")
ASYNC_FETCH = re.compile(r"\b(?:useQuery|useSuspenseQuery|useSWR|fetch\s*\(|axios\.)")
STATE_HANDLING = re.compile(
    r"\b(?:isLoading|isPending|loading|Skeleton|Spinner|isError|error|EmptyState|empty|length\s*===\s*0)\b"
)
MOTION_RULE = re.compile(r"(?:@keyframes\b|\banimation\s*:|\btransition\s*:)")
REDUCED_MOTION = re.compile(r"prefers-reduced-motion")
RESIZE_NONE_CSS = re.compile(r"resize\s*:\s*none\b")
RESIZE_NONE_TW = re.compile(r"""<textarea\b[^>]*?\b(?:class|className)\s*=\s*["'{][^"'}]*\bresize-none\b""", re.I | re.S)
AUTO_RESIZE_SIGNAL = re.compile(r"(?:resize-handle|drag-resize|ns-resize|row-resize|field-sizing\s*:\s*content|\.scrollHeight\b)")
MULTISELECT_SIGNAL = re.compile(
    r"\b(?:selectMode|selected[A-Za-z0-9_]*(?:Ids|Keys|Rows|Items|Set)|multiSelect|bulkDelete)\b"
)
SHIFT_KEY_SIGNAL = re.compile(r"\.shiftKey\b")
HARDCODED_LOCAL_LINK = re.compile(r"""\bhref\s*=\s*["']https?://(?:127\.0\.0\.1|localhost):\d+[^"']*["']""", re.I)
GEAR_PANEL_TOGGLE = re.compile(
    r"""<(?:button|summary)\b[^>]*?(?:toggle[^>]*?(?:rail|panel|sidebar|drawer)|collapse[^>]*?(?:rail|panel|sidebar|drawer))[^>]*?>.*?(?:⚙|<Settings(?:Icon)?\b|lucide-settings|fa-(?:gear|cog))""",
    re.I | re.S,
)
BUTTON_BLOCK = re.compile(r"""<button\b([^>]*?)>(.*?)</button>""", re.S | re.I)
BADGE_BLOCK = re.compile(
    r"""<(span|div|output|small)\b([^>]*?(?:(?:class|className)\s*=\s*["'{][^"'}]*?\b(?:badge|pill|chip|dot|tag|metric|status|indicator)\b[^"'}]*?["'}]|role\s*=\s*["']status["'])[^>]*?)>(.*?)</\1>""",
    re.S | re.I,
)
LABEL_BLOCK = re.compile(r"""<label\b[^>]*?>.*?</label>""", re.S | re.I)
TITLE_ATTR = re.compile(r"""\btitle\s*=\s*["']([^"']*)["']""", re.I)
STRIP_TAGS = re.compile(r"""<[^>]+>""")
HAS_WORD_CHARS = re.compile(r"""[A-Za-z]{2,}""")
STANDARD_UNIT_BADGE = re.compile(
    r"""^[+-]?\d+(?:\.\d+)?\s*(?:px|pt|em|rem|vh|vw|ms|s|m|h|d|w|y|b|kb|mb|gb|tb|x|×|k|p|cm|mm|%|°)$""",
    re.I,
)
NAKED_DECIMAL_BADGE = re.compile(r"""^[⚠!✓●◌★☆▲▼+-]*\s*(?:\.\d+|\d+\.\d+)$""")
CRYPTIC_CODE_BADGE = re.compile(r"""^[⚠!✓●◌★☆]*\s*(?:[A-Z]\d+|\d+[a-z])$""")
NON_UI_BLOCKS = re.compile(r"""<(?:script|style|code|pre|svg)\b[^>]*?>.*?</(?:script|style|code|pre|svg)>""", re.S | re.I)
TEXT_NODE_BETWEEN_TAGS = re.compile(r""">([^<{}]+)<""")
LEAKED_TOKEN_IN_TEXT = re.compile(
    r"""(?:\b[a-z]{2,}(?:_[a-z0-9]{2,})+\b|\b[A-Z]{2,}(?:_[A-Z0-9]{2,})+\b|\b\d+\.\d{3,}\b|\[object Object\]|&lt;\s*[A-Za-z][A-Za-z0-9 _-]*\d+\s*&gt;)"""
)
HEADER_NAV_BLOCK = re.compile(r"""<(?:header|nav)\b[^>]*>(.*?)</(?:header|nav)>""", re.S | re.I)
SCOPE_ANCHOR_RE = re.compile(
    r"""(?:<(?:main|section|aside|dialog|div)\b[^>]*?\bid\s*=\s*["']([^"']+)["'][^>]*>|\bexport\s+(?:default\s+)?function\s+([A-Z][A-Za-z0-9_]*)\s*\()""",
    re.I,
)
CONTROL_TAG = re.compile(r"""<(button|a|Link)\b([^>]*?)>(.*?)</\1>""", re.S)
ID_ATTR = re.compile(r"""\bid\s*=\s*["']([^"']+)["']""", re.I)
HREF_TO_ATTR = re.compile(r"""\b(?:href|to)\s*=\s*["'](/[^"'#?]*)["']""", re.I)
ARIA_TARGET_ATTR = re.compile(r"""\b(?:aria-controls|popovertarget|commandfor)\s*=\s*["']([^"']+)["']""", re.I)
DATA_TARGET_ATTR = re.compile(
    r"""\bdata-(tab|stage|route|target|panel|drawer|modal|open-[a-z0-9-]+)\s*=\s*["']([^"']+)["']""",
    re.I,
)
INLINE_CLICK_DEST = re.compile(
    r"""\bonClick\s*=\s*\{\s*\(\s*\)\s*=>\s*(?:(?:router\.)?(?:navigate|push)\(\s*['"]([^'"]+)['"]\s*\)|(set[A-Z][A-Za-z0-9_]*(?:Tab|View|Stage|Modal|Drawer|Open)|open[A-Z][A-Za-z0-9_]*(?:Modal|Drawer|Dialog|Panel))\(\s*(?:['"]([^'"]*)['"]|true)?\s*\))\s*\}"""
)
JS_ID_CLICK_HANDLER = re.compile(
    r"""(?:\$\(\s*['"]#([A-Za-z0-9_-]+)['"]\s*\)|getElementById\(\s*['"]([A-Za-z0-9_-]+)['"]\s*\))\??\.addEventListener\(\s*['"]click['"]\s*,\s*(?:(?:async\s*)?\([^)]*\)\s*=>\s*(?:\{([^}]{1,360})\}|([^;\n{]{1,200}))|function\s*\([^)]*\)\s*\{([^}]{1,360})\})""",
    re.S,
)
JS_DEST_CALL = re.compile(
    r"""\b(?:((?:router\.)?(?:navigate|push)|set[A-Z][A-Za-z0-9_]*(?:Tab|View|Stage))\(\s*['"]([^'"]+)['"]|(open[A-Z][A-Za-z0-9_]*(?:Drawer|Modal|Dialog|Panel))\(\s*(?:['"]([^'"]*)['"])?\s*\))"""
)
COMPARE_WIDGET_DECL = re.compile(
    r"""<(?:div|section|aside)\b[^>]*?\b(?:id|class|className)\s*=\s*["'{][^"'}]*?\b([A-Za-z0-9_-]*?(?:compare-?(?:modal|pane|view|box|split)|ab-?compare|before-?after|diff-?pane)[A-Za-z0-9_-]*)\b""",
    re.I,
)
ZOOM_STATE_PREFIX = re.compile(r"""\b([a-z][A-Za-z0-9]{0,16})Zoom\b""")
HOOK_ZOOM_PAN_SIGNAL = re.compile(
    r"""useState[^;\n]*\bset(?:Zoom|Scale)\b.*?\buseState[^;\n]*\bset(?:Pan|Offset|Translate)\b""",
    re.S,
)
THEME_SWITCH_SIGNAL = re.compile(
    r"""\b(?:themeToggle|toggleTheme|apply[A-Za-z0-9_]*Theme|setTheme|dataset\.theme)\b|setAttribute\(\s*['"]data-theme['"]|classList\.toggle\(\s*['"]dark['"]"""
)
SYSTEM_THEME_SYNC_SIGNAL = re.compile(
    r"""matchMedia\(\s*['"][^'"]*prefers-color-scheme|\bnext-themes\b|\bThemeProvider\b|\buseColorMode\b|\bmode-watcher\b|color-scheme\s*:\s*light\s+dark\b|\blight-dark\("""
)
NATIVE_BLOCKING_DIALOG = re.compile(r"""\bwindow\.(confirm|alert|prompt)\s*\(""")
WHEEL_LISTENER_START = re.compile(r"""(?:addEventListener\(\s*['"]wheel['"]\s*,|\bonWheel\s*=\s*\{)""")
ZOOM_MUTATION_IN_WHEEL = re.compile(r"""(?:\bset(?:Zoom|Scale)\s*\(|\bzoom[A-Za-z0-9_]*\s*\(|(?:\.|st\.|state\.|\b)zoom\s*=)""")
AUTO_RELOAD_CALL = re.compile(r"""\blocation\.reload\s*\(""")
POLLER_OR_SOCKET_SIGNAL = re.compile(r"""\b(?:setInterval|EventSource|WebSocket)\s*\(""")
DRAFT_OR_FOCUS_GUARD = re.compile(
    r"""\b(?:activeElement|hasFocusedTextEditor|isContentEditable|sessionStorage|localStorage|saveDraft|confirm\s*\()"""
)
STATIC_STATE_CLAIM_BADGE = re.compile(
    r"""^(?:[✓●★🔒]\s*)?(?:identity\s+locked|verified|synced|connected|authenticated|all\s+checks\s+passed)$""",
    re.I,
)
ANSI_ESCAPE = re.compile(r"\x1b\[[0-9;]*[a-zA-Z]")
SUBCMD_LINE = re.compile(r"^\s{2,6}([a-z][a-z0-9-]{1,24})\s{2,}\S", re.M)


def _iter_open_tags(text: str, tag_names: set[str]) -> list[tuple[str, str, int]]:
    """Scan JSX/HTML opening tags safely without breaking on `>` inside `{...}` or quoted strings."""
    pattern = re.compile(r"<(" + "|".join(re.escape(t) for t in sorted(tag_names)) + r")\b", re.I)
    out: list[tuple[str, str, int]] = []
    n = len(text)
    for m in pattern.finditer(text):
        tag = m.group(1).lower()
        i = m.end()
        brace_depth = 0
        quote: str | None = None
        while i < n:
            ch = text[i]
            if quote is not None:
                if ch == "\\" and i + 1 < n:
                    i += 2
                    continue
                if ch == quote:
                    quote = None
            else:
                if ch in ('"', "'", "`"):
                    quote = ch
                elif ch == "{":
                    brace_depth += 1
                elif ch == "}":
                    brace_depth = max(0, brace_depth - 1)
                elif ch == ">" and brace_depth == 0:
                    attrs = text[m.end() : i]
                    out.append((tag, attrs, m.start()))
                    break
            i += 1
    return out


def probe_static(root: Path, discovery: dict, paths_filter: list[str] | None = None) -> dict:
    """Inspect UI source and stylesheets for token drift, missing state branches, semiotic leaks and convention hazards."""
    ignores = load_ignores(root)
    files = walk_repo_files(root, ignores, paths_filter=paths_filter)
    token_set = set(discovery.get("token_files", []))

    leads: list[dict] = []
    counts = {
        "hardcoded_colors": 0,
        "high_z_index": 0,
        "focus_suppressed": 0,
        "non_semantic_click": 0,
        "missing_alt": 0,
        "placeholder_only_input": 0,
        "incomplete_async_states": 0,
        "unresizable_textarea": 0,
        "multiselect_missing_shift": 0,
        "hardcoded_local_urls": 0,
        "misleading_panel_toggles": 0,
        "unexplained_signs_or_icons": 0,
        "leaked_implementation_tokens": 0,
        "duplicate_action_triggers": 0,
        "fragmented_functional_clones": 0,
        "binary_theme_without_system": 0,
        "blocking_native_dialogs": 0,
        "wheel_hijacks_trackpad_pan": 0,
        "unguarded_auto_reloads": 0,
        "hardcoded_state_claim_badges": 0,
    }
    has_motion = False
    has_reduced_motion = False
    has_custom_resizer = False
    repo_has_shift_key = False
    all_texts_probe: list[tuple[str, str]] = []
    multiselect_candidates: list[tuple[str, int]] = []

    def add_lead(rule: str, severity: str, rel: str, line: int, detail: str) -> None:
        if sum(1 for item in leads if item["rule"] == rule) < 25:
            leads.append({"rule": rule, "severity": severity, "file": rel, "line": line, "detail": detail})

    for full in files:
        rel = full.relative_to(root).as_posix()
        if "/tests/" in f"/{rel}" or rel.startswith("tests/") or ".test." in rel or ".spec." in rel:
            continue
        ext = full.suffix.lower()
        if ext not in UI_EXTS:
            continue
        try:
            text = full.read_text(errors="replace")
        except OSError:
            continue

        if MOTION_RULE.search(text):
            has_motion = True
        if REDUCED_MOTION.search(text):
            has_reduced_motion = True
        if AUTO_RESIZE_SIGNAL.search(text):
            has_custom_resizer = True
        if SHIFT_KEY_SIGNAL.search(text):
            repo_has_shift_key = True
        all_texts_probe.append((rel, text))

        lines = text.splitlines()
        in_tokens = rel in token_set or "token" in rel.lower() or "theme" in rel.lower()
        is_style_file = ext in {".css", ".scss"}

        for idx, line in enumerate(lines, 1):
            stripped = line.strip()
            if stripped.startswith(("//", "/*", "*")):
                continue
            if is_style_file and not in_tokens and ":" in stripped and "var(--" not in line:
                val_part = stripped.split(":", 1)[1]
                color_hits = len(HEX_COLOR.findall(val_part)) + len(RGB_HSL_OKLCH.findall(val_part))
                if color_hits:
                    counts["hardcoded_colors"] += color_hits
                    add_lead("hardcoded-color", "low", rel, idx, f"Hardcoded color literal outside token files: {stripped[:90]}")

            if z_match := HIGH_Z.search(line):
                val = z_match.group(1) or z_match.group(2)
                counts["high_z_index"] += 1
                add_lead("z-index-sprawl", "low", rel, idx, f"Arbitrary z-index ({val}) risks stacking collisions")

            if OUTLINE_NONE.search(line):
                window = "\n".join(lines[max(0, idx - 2) : min(len(lines), idx + 4)])
                if not FOCUS_VISIBLE.search(window):
                    counts["focus_suppressed"] += 1
                    add_lead(
                        "focus-ring-removed",
                        "high",
                        rel,
                        idx,
                        "Focus outline removed without visible :focus-visible replacement (WCAG 2.2 SC 2.4.7)",
                    )

        if not is_style_file and not in_tokens:
            for sm in INLINE_STYLE_ATTR.finditer(text):
                sval = sm.group(1) or sm.group(2) or ""
                if "var(--" not in sval and (HEX_COLOR.search(sval) or RGB_HSL_OKLCH.search(sval)):
                    line_no = text.count("\n", 0, sm.start()) + 1
                    counts["hardcoded_colors"] += 1
                    add_lead("hardcoded-color", "low", rel, line_no, f"Inline style uses hardcoded color literal: {sval.strip()[:70]}")
            for twm in TAILWIND_ARB_COLOR.finditer(text):
                line_no = text.count("\n", 0, twm.start()) + 1
                counts["hardcoded_colors"] += 1
                add_lead("hardcoded-color", "low", rel, line_no, f"Arbitrary color utility bypasses design tokens: {twm.group(0)}")

        if ext in {".html", ".jsx", ".tsx", ".vue", ".svelte", ".astro"}:
            label_spans = [(m.start(), m.end()) for m in LABEL_BLOCK.finditer(text)]
            for tag, attrs, start_pos in _iter_open_tags(text, {"div", "span", "img", "input"}):
                line_no = text.count("\n", 0, start_pos) + 1
                if tag in {"div", "span"} and CLICK_HANDLER_ATTR.search(attrs):
                    if "role=" not in attrs and "tabIndex" not in attrs and "tabindex" not in attrs:
                        counts["non_semantic_click"] += 1
                        add_lead(
                            "non-semantic-click",
                            "high",
                            rel,
                            line_no,
                            f"Clickable <{tag}> lacks role and keyboard tabIndex; prefer <button>",
                        )
                elif tag == "img":
                    if "alt=" not in attrs and "aria-hidden" not in attrs:
                        counts["missing_alt"] += 1
                        add_lead("missing-img-alt", "medium", rel, line_no, "<img> element has no alt attribute")
                elif tag == "input":
                    if 'type="hidden"' in attrs or "type='hidden'" in attrs:
                        continue
                    inside_label = any(a <= start_pos <= b for a, b in label_spans)
                    if not inside_label and "placeholder=" in attrs and not any(
                        k in attrs for k in ("aria-label", "aria-labelledby", "id=")
                    ):
                        counts["placeholder_only_input"] += 1
                        add_lead(
                            "placeholder-only-input",
                            "medium",
                            rel,
                            line_no,
                            "<input> relies on placeholder without enclosing <label>, id or aria-label",
                        )

        if ASYNC_FETCH.search(text) and not STATE_HANDLING.search(text):
            has_route_boundary = any((full.parent / f"{name}{ext}").is_file() for name in ("loading", "error"))
            if not has_route_boundary:
                counts["incomplete_async_states"] += 1
                add_lead("incomplete-ui-states", "medium", rel, 1, "Async data fetch detected without visible loading/empty/error state handling")

        if ext in {".js", ".jsx", ".ts", ".tsx", ".vue", ".svelte"}:
            if m_sel := MULTISELECT_SIGNAL.search(text):
                if not SHIFT_KEY_SIGNAL.search(text):
                    multiselect_candidates.append((rel, text.count("\n", 0, m_sel.start()) + 1))
            for dm in NATIVE_BLOCKING_DIALOG.finditer(text):
                line_no = text.count("\n", 0, dm.start()) + 1
                counts["blocking_native_dialogs"] += 1
                add_lead(
                    "blocking-native-dialog",
                    "low",
                    rel,
                    line_no,
                    f"Raw blocking `window.{dm.group(1)}()` dialog disrupts flow; prefer non-blocking Undo toast or styled in-app confirmation modal",
                )
            for wm in WHEEL_LISTENER_START.finditer(text):
                body_slice = text[wm.start() : min(len(text), wm.start() + 950)]
                if ZOOM_MUTATION_IN_WHEEL.search(body_slice) and "deltaX" not in body_slice:
                    line_no = text.count("\n", 0, wm.start()) + 1
                    counts["wheel_hijacks_trackpad_pan"] += 1
                    add_lead(
                        "wheel-hijacks-trackpad-pan",
                        "high",
                        rel,
                        line_no,
                        "`wheel` listener mutates zoom without handling `deltaX` two-finger trackpad panning (zoom on `ctrlKey`/`metaKey` pinch, pan on pixel-mode two-finger swipe)",
                    )
            if POLLER_OR_SOCKET_SIGNAL.search(text):
                for rm in AUTO_RELOAD_CALL.finditer(text):
                    guard_window = text[max(0, rm.start() - 750) : min(len(text), rm.end() + 120)]
                    if not DRAFT_OR_FOCUS_GUARD.search(guard_window):
                        line_no = text.count("\n", 0, rm.start()) + 1
                        counts["unguarded_auto_reloads"] += 1
                        add_lead(
                            "unguarded-auto-reload",
                            "high",
                            rel,
                            line_no,
                            "Automatic `location.reload()` inside polling/watcher file lacks focused-editor guard and draft persistence, wiping in-progress user input",
                        )

        for match in HARDCODED_LOCAL_LINK.finditer(text):
            line_no = text.count("\n", 0, match.start()) + 1
            counts["hardcoded_local_urls"] += 1
            add_lead(
                "hardcoded-local-url",
                "high",
                rel,
                line_no,
                f"Hardcoded localhost URL in UI link breaks across environments or drops active entity context: {match.group(0)}",
            )

        for match in GEAR_PANEL_TOGGLE.finditer(text):
            line_no = text.count("\n", 0, match.start()) + 1
            counts["misleading_panel_toggles"] += 1
            add_lead(
                "gear-icon-panel-toggle",
                "medium",
                rel,
                line_no,
                "Panel/sidebar collapse control uses a Settings gear icon; use a panel-seam sidebar icon",
            )

        if ext in {".html", ".jsx", ".tsx", ".vue", ".svelte"}:
            # Semiotic check 1: icon-only <button> with no accessible name or tooltip
            for match in BUTTON_BLOCK.finditer(text):
                attrs, inner = match.group(1), match.group(2)
                plain = STRIP_TAGS.sub("", inner).strip()
                if "${" in plain or ("{" in plain and "}" in plain):
                    continue
                enclosing_window = text[max(0, match.start() - 160) : match.start()]
                has_tooltip_wrapper = "<Tooltip" in enclosing_window
                has_svg_or_glyph = ("<svg" in inner.lower()) or (len(plain) > 0 and not HAS_WORD_CHARS.search(plain))
                if has_svg_or_glyph and not HAS_WORD_CHARS.search(plain) and not has_tooltip_wrapper:
                    if not any(a in attrs for a in ("data-tooltip", "data-tip", "aria-label", "aria-labelledby", "title=")):
                        line_no = text.count("\n", 0, match.start()) + 1
                        counts["unexplained_signs_or_icons"] += 1
                        add_lead(
                            "unexplained-icon-button",
                            "medium",
                            rel,
                            line_no,
                            f"Icon/glyph-only <button> ({plain or '<svg>'}) has no visible label, tooltip or aria-label",
                        )

            # Semiotic check 2: cryptic numeric/symbol badges lacking accessible explanations
            for match in BADGE_BLOCK.finditer(text):
                attrs, inner = match.group(2), match.group(3)
                if 'aria-hidden="true"' in attrs or "aria-hidden='true'" in attrs:
                    continue
                plain = STRIP_TAGS.sub("", inner).strip()
                if not plain or "${" in plain or ("{" in plain and "}" in plain):
                    continue
                enclosing_window = text[max(0, match.start() - 160) : match.start()]
                has_rich_tip = any(a in attrs for a in ("data-tooltip", "data-tip", "aria-describedby")) or ("<Tooltip" in enclosing_window)
                t_match = TITLE_ATTR.search(attrs)
                title_val = t_match.group(1).strip() if t_match else ""
                is_cryptic = (
                    bool(NAKED_DECIMAL_BADGE.match(plain))
                    or (bool(CRYPTIC_CODE_BADGE.match(plain)) and not bool(STANDARD_UNIT_BADGE.match(plain)))
                    or ("⚠" in plain and len(plain) <= 12 and not HAS_WORD_CHARS.search(plain))
                )
                if is_cryptic and not has_rich_tip:
                    line_no = text.count("\n", 0, match.start()) + 1
                    counts["unexplained_signs_or_icons"] += 1
                    if not title_val:
                        add_lead(
                            "unexplained-cryptic-badge",
                            "high",
                            rel,
                            line_no,
                            f"Cryptic badge/indicator `{plain[:32]}` has no plain-language label or accessible tooltip",
                        )
                    elif len(title_val) < 28:
                        add_lead(
                            "native-title-only-badge",
                            "medium",
                            rel,
                            line_no,
                            f"Badge `{plain[:24]}` relies on terse native `title=\"{title_val}\"` (~1s stall, invisible to keyboard/touch)",
                        )
                near_before = text[max(0, match.start() - 80) : match.start()]
                has_dynamic_hook = (
                    ("id=" in attrs)
                    or ("v-if" in attrs)
                    or ("v-show" in attrs)
                    or ("*ngIf" in attrs)
                    or ("{" in attrs)
                    or ("{" in near_before)
                )
                if STATIC_STATE_CLAIM_BADGE.match(plain) and not has_dynamic_hook:
                    line_no = text.count("\n", 0, match.start()) + 1
                    counts["hardcoded_state_claim_badges"] += 1
                    add_lead(
                        "hardcoded-state-claim-badge",
                        "medium",
                        rel,
                        line_no,
                        f"Static badge `{plain}` claims a live mutable state without an `id` or dynamic binding",
                    )

            # Semiotic check 3: raw snake_case, SCREAMING_SNAKE, unrounded floats or internal placeholders in rendered text nodes
            visible_markup = NON_UI_BLOCKS.sub(" ", text)
            for node_match in TEXT_NODE_BETWEEN_TAGS.finditer(visible_markup):
                node_txt = node_match.group(1)
                for tm in LEAKED_TOKEN_IN_TEXT.finditer(node_txt):
                    tok = tm.group(0)
                    idx_in_orig = text.find(tok)
                    line_no = (text.count("\n", 0, idx_in_orig) + 1) if idx_in_orig >= 0 else 1
                    counts["leaked_implementation_tokens"] += 1
                    add_lead(
                        "leaked-implementation-token",
                        "medium",
                        rel,
                        line_no,
                        f"Raw implementation token `{tok}` appears in rendered UI text without domain-language translation",
                    )

    if not repo_has_shift_key:
        for rel, line_no in multiselect_candidates:
            counts["multiselect_missing_shift"] += 1
            add_lead(
                "multiselect-missing-shift-range",
                "medium",
                rel,
                line_no,
                "Multi-select state detected without `event.shiftKey` contiguous range-selection support",
            )

    if not has_custom_resizer:
        for rel, text in all_texts_probe:
            if rel.endswith((".css", ".scss")):
                for match in RESIZE_NONE_CSS.finditer(text):
                    line_no = text.count("\n", 0, match.start()) + 1
                    counts["unresizable_textarea"] += 1
                    add_lead(
                        "unresizable-textarea",
                        "medium",
                        rel,
                        line_no,
                        "`resize: none` locks multi-line editor height without auto-grow or a custom drag-resize handle",
                    )
            elif rel.endswith((".html", ".jsx", ".tsx", ".vue", ".svelte")):
                for match in RESIZE_NONE_TW.finditer(text):
                    line_no = text.count("\n", 0, match.start()) + 1
                    counts["unresizable_textarea"] += 1
                    add_lead(
                        "unresizable-textarea",
                        "medium",
                        rel,
                        line_no,
                        "`resize-none` utility locks `<textarea>` height without auto-grow or a custom drag-resize handle",
                    )

    if has_motion and not has_reduced_motion:
        leads.append({
            "rule": "missing-reduced-motion",
            "severity": "low",
            "file": "(stylesheets)",
            "line": 1,
            "detail": "Animations or transitions exist without any prefers-reduced-motion media query",
        })

    _detect_duplicate_action_triggers(all_texts_probe, counts, add_lead)
    _detect_fragmented_functional_clones(all_texts_probe, counts, add_lead)

    theme_switcher_hit: tuple[str, int] | None = None
    has_system_theme_sync = False
    for rel, text in all_texts_probe:
        if SYSTEM_THEME_SYNC_SIGNAL.search(text):
            has_system_theme_sync = True
        if theme_switcher_hit is None and rel.endswith((".js", ".jsx", ".ts", ".tsx", ".vue", ".svelte")):
            if tm := THEME_SWITCH_SIGNAL.search(text):
                theme_switcher_hit = (rel, text.count("\n", 0, tm.start()) + 1)
    if theme_switcher_hit and not has_system_theme_sync:
        counts["binary_theme_without_system"] += 1
        add_lead(
            "binary-theme-without-system",
            "medium",
            theme_switcher_hit[0],
            theme_switcher_hit[1],
            "Theme switcher toggles Light/Dark without a 3-state `System / Light / Dark` pattern and live `prefers-color-scheme` sync",
        )

    return {"counts": counts, "leads": leads}


_COMPARE_CHILD_SUFFIXES = {
    "body",
    "header",
    "head",
    "footer",
    "foot",
    "inner",
    "wrap",
    "wrapper",
    "content",
    "stage",
    "canvas",
    "toolbar",
    "controls",
    "bar",
    "title",
    "close",
    "backdrop",
    "overlay",
    "panel",
    "slot",
    "frame",
    "grid",
    "row",
}


def _dedupe_nested_compare_containers(raw_containers: list[tuple[str, str, int]]) -> list[tuple[str, str, int]]:
    """Collapse inner sub-elements (e.g. `#compareModalBody` inside `#compareModal`) within the same file."""
    roots: list[tuple[str, str, int]] = []
    for cid, rel, line_no in raw_containers:
        norm = re.sub(r"[-_]", "", cid.lower())
        is_child = False
        for r_cid, r_rel, _ in raw_containers:
            if r_rel != rel or r_cid == cid:
                continue
            r_norm = re.sub(r"[-_]", "", r_cid.lower())
            if len(norm) > len(r_norm) and norm.startswith(r_norm):
                suffix = norm[len(r_norm) :]
                if suffix in _COMPARE_CHILD_SUFFIXES:
                    is_child = True
                    break
        if not is_child:
            roots.append((cid, rel, line_no))
    return roots


def _detect_fragmented_functional_clones(
    all_texts_probe: list[tuple[str, str]],
    counts: dict[str, int],
    add_lead,
) -> None:
    """Detect separate ad-hoc comparison or zoom/pan widgets cloned across views instead of one cohesive Shared Module."""
    raw_compare_containers: list[tuple[str, str, int]] = []
    zoom_pan_controllers: dict[str, tuple[str, int]] = {}

    for rel, text in all_texts_probe:
        if rel.endswith((".html", ".jsx", ".tsx", ".vue", ".svelte")):
            for m in COMPARE_WIDGET_DECL.finditer(text):
                cid = m.group(1)
                key = f"{rel}:{cid}"
                if not any(key == f"{c[1]}:{c[0]}" for c in raw_compare_containers):
                    line_no = text.count("\n", 0, m.start()) + 1
                    raw_compare_containers.append((cid, rel, line_no))

        if rel.endswith((".js", ".jsx", ".ts", ".tsx", ".vue", ".svelte")):
            for pfx in sorted(set(ZOOM_STATE_PREFIX.findall(text))):
                if pfx in {"reset", "apply", "min", "max", "next", "prev", "cur", "step"}:
                    continue
                if re.search(rf"\b{re.escape(pfx)}Pan\b", text) and pfx not in zoom_pan_controllers:
                    m_z = re.search(rf"\b{re.escape(pfx)}Zoom\b", text)
                    line_no = text.count("\n", 0, m_z.start()) + 1 if m_z else 1
                    zoom_pan_controllers[pfx] = (rel, line_no)
            if HOOK_ZOOM_PAN_SIGNAL.search(text) and f"hook:{rel}" not in zoom_pan_controllers:
                m_h = HOOK_ZOOM_PAN_SIGNAL.search(text)
                line_no = text.count("\n", 0, m_h.start()) + 1 if m_h else 1
                zoom_pan_controllers[f"hook:{rel}"] = (rel, line_no)

    compare_containers = _dedupe_nested_compare_containers(raw_compare_containers)
    if len(compare_containers) >= 2:
        names = ", ".join(f"`{c[0]}`" for c in compare_containers[:5])
        _, first_rel, first_line = compare_containers[0]
        counts["fragmented_functional_clones"] += 1
        add_lead(
            "fragmented-functional-clones",
            "high",
            first_rel,
            first_line,
            f"Detected {len(compare_containers)} separate comparison widgets ({names}) across views instead of one cohesive Shared Comparator Module (`P*`)",
        )

    if len(zoom_pan_controllers) >= 2:
        names = ", ".join(f"`{k}`" for k in list(zoom_pan_controllers.keys())[:5])
        first_rel, first_line = next(iter(zoom_pan_controllers.values()))
        counts["fragmented_functional_clones"] += 1
        add_lead(
            "fragmented-functional-clones",
            "medium",
            first_rel,
            first_line,
            f"Detected {len(zoom_pan_controllers)} separate zoom/pan state controllers ({names}) instead of one shared 1:1 Viewport/Loupe Module (`P*`)",
        )


def _detect_duplicate_action_triggers(
    all_texts_probe: list[tuple[str, str]],
    counts: dict[str, int],
    add_lead,
) -> None:
    """Detect in-view controls duplicating persistent global <header>/<nav> links and intra-scope duplicate triggers."""
    js_dest_by_id: dict[str, str] = {}
    for rel, text in all_texts_probe:
        if not rel.endswith((".js", ".jsx", ".ts", ".tsx")):
            continue
        for m in JS_ID_CLICK_HANDLER.finditer(text):
            cid = m.group(1) or m.group(2)
            body = m.group(3) or m.group(4) or m.group(5) or ""
            if any(tok in body for tok in ("fetch(", "axios.", "await ", "DELETE", "POST", "PUT", "PATCH")):
                continue
            calls = JS_DEST_CALL.findall(body)
            if len(calls) == 1:
                nav_fn, nav_arg, open_fn, open_arg = calls[0]
                if nav_fn and nav_arg:
                    js_dest_by_id[cid] = f"nav:{nav_arg.rstrip('/') or '/'}"
                elif open_fn:
                    js_dest_by_id[cid] = f"overlay:{open_fn}:{open_arg or 'default'}"

    global_nav_dests: dict[str, str] = {}
    scoped_controls: list[dict] = []

    for rel, text in all_texts_probe:
        if not rel.endswith((".html", ".jsx", ".tsx", ".vue", ".svelte")):
            continue
        nav_ranges: list[tuple[int, int]] = [(m.start(), m.end()) for m in HEADER_NAV_BLOCK.finditer(text)]
        scope_anchors: list[tuple[int, str]] = [(0, f"file:{rel}")]
        for sm in SCOPE_ANCHOR_RE.finditer(text):
            anchor_name = sm.group(1) or sm.group(2)
            if anchor_name:
                scope_anchors.append((sm.start(), f"{rel}#{anchor_name}"))

        for cm in CONTROL_TAG.finditer(text):
            pos = cm.start()
            attrs = cm.group(2)
            if "hidden" in attrs.split():
                continue
            inner_plain = re.sub(r"\s+", " ", STRIP_TAGS.sub(" ", cm.group(3))).strip()
            cid_m = ID_ATTR.search(attrs)
            cid = cid_m.group(1) if cid_m else ""
            line_no = text.count("\n", 0, pos) + 1
            in_global_nav = any(a <= pos <= b for a, b in nav_ranges)

            preceding_window = text[max(0, pos - 380) : pos]
            if any(emp in preceding_window for emp in ("empty-state", "empty-card", "empty-actions", "EmptyState")):
                continue

            dest: str | None = None
            if hm := HREF_TO_ATTR.search(attrs):
                route_val = hm.group(1).rstrip("/") or "/"
                if route_val != "/" and not route_val.endswith((".css", ".svg", ".png")):
                    dest = f"route:{route_val}"
            elif am := ARIA_TARGET_ATTR.search(attrs):
                dest = f"overlay:{am.group(1)}"
            elif dm := DATA_TARGET_ATTR.search(attrs):
                dest = f"data:{dm.group(1).lower()}:{dm.group(2)}"
            elif im := INLINE_CLICK_DEST.search(attrs):
                if im.group(1):
                    dest = f"route:{im.group(1).rstrip('/') or '/'}"
                elif im.group(2):
                    dest = f"overlay:{im.group(2)}:{im.group(3) or 'default'}"
            if not dest and cid and cid in js_dest_by_id:
                dest = js_dest_by_id[cid]
            if not dest:
                continue

            label = inner_plain or (f"#{cid}" if cid else cm.group(1))
            if in_global_nav:
                global_nav_dests.setdefault(dest, label)
            else:
                scope = scope_anchors[0][1]
                for s_pos, s_name in scope_anchors:
                    if s_pos <= pos:
                        scope = s_name
                scoped_controls.append({
                    "dest": dest,
                    "scope": scope,
                    "file": rel,
                    "line": line_no,
                    "label": label[:40],
                    "id": cid,
                    "is_overview_card": "data-overview-card" in attrs,
                })

    for ctrl in scoped_controls:
        if ctrl["is_overview_card"]:
            continue
        g_label = global_nav_dests.get(ctrl["dest"])
        if g_label:
            counts["duplicate_action_triggers"] += 1
            add_lead(
                "redundant-nav-button",
                "medium",
                ctrl["file"],
                ctrl["line"],
                f"Control `{ctrl['label']}` duplicates persistent global nav item `{g_label}` -> `{ctrl['dest']}`",
            )

    by_scope_dest: dict[tuple[str, str], list[dict]] = {}
    for ctrl in scoped_controls:
        by_scope_dest.setdefault((ctrl["scope"], ctrl["dest"]), []).append(ctrl)
    for (scope, dest), items in by_scope_dest.items():
        if len(items) >= 2:
            first, second = items[0], items[1]
            counts["duplicate_action_triggers"] += 1
            add_lead(
                "duplicate-action-trigger",
                "medium",
                second["file"],
                second["line"],
                f"Duplicate trigger in `{scope.split('#')[-1]}`: `{second['label']}` and `{first['label']}` (line {first['line']}) both target `{dest}`",
            )


def probe_cli(cli_cmd: str, root: Path) -> dict:
    """Deterministically probe a CLI's --help tree, exit codes, stderr separation, NO_COLOR and narrow COLUMNS."""
    argv = shlex.split(cli_cmd)
    if not argv:
        return {"status": "error", "reason": "Empty --cli command"}

    leads: list[dict] = []
    checks: list[dict] = []

    def run_cmd(extra: list[str], env_over: dict[str, str] | None = None) -> tuple[int, str, str, float]:
        env = os.environ.copy()
        if env_over:
            env.update(env_over)
        t0 = time.monotonic()
        proc = subprocess.run(argv + extra, cwd=root, env=env, text=True, capture_output=True, timeout=15, check=False)
        elapsed_ms = round((time.monotonic() - t0) * 1000, 1)
        return proc.returncode, proc.stdout, proc.stderr, elapsed_ms

    try:
        rc, out, err, ms = run_cmd(["--help"], {"NO_COLOR": "1", "COLUMNS": "60"})
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"status": "error", "reason": f"Failed running {cli_cmd} --help: {exc}"}

    checks.append({"check": "root-help", "exit_code": rc, "latency_ms": ms})
    if rc != 0:
        leads.append({"rule": "cli-help-nonzero", "severity": "high", "detail": f"`{cli_cmd} --help` exited with {rc}"})
    help_text = out or err
    if not help_text.strip():
        leads.append({"rule": "cli-help-empty", "severity": "high", "detail": f"`{cli_cmd} --help` produced no output"})
    if ANSI_ESCAPE.search(out):
        leads.append({"rule": "cli-no-color-ignored", "severity": "medium", "detail": "ANSI colour codes emitted on piped stdout despite NO_COLOR=1"})

    wide_lines = [ln for ln in out.splitlines() if len(ln) > 88 and "http" not in ln and "://" not in ln]
    if len(wide_lines) > 3:
        leads.append({
            "rule": "cli-narrow-overflow",
            "severity": "low",
            "detail": f"{len(wide_lines)} help lines exceed 88 cols when COLUMNS=60 (widest: {max(len(x) for x in wide_lines)} cols)",
        })

    subcmds = []
    for m in SUBCMD_LINE.finditer(help_text):
        cand = m.group(1)
        if cand not in {"help", "version", "options", "flags"} and cand not in subcmds:
            subcmds.append(cand)
    for sub in subcmds[:10]:
        try:
            src_rc, s_out, s_err, s_ms = run_cmd([sub, "--help"], {"NO_COLOR": "1"})
            checks.append({"check": f"subcommand-help:{sub}", "exit_code": src_rc, "latency_ms": s_ms})
            if src_rc != 0 or not (s_out or s_err).strip():
                leads.append({"rule": "cli-subcommand-help", "severity": "medium", "detail": f"`{cli_cmd} {sub} --help` failed (exit {src_rc})"})
        except subprocess.TimeoutExpired:
            leads.append({"rule": "cli-subcommand-timeout", "severity": "high", "detail": f"`{cli_cmd} {sub} --help` timed out (>15s)"})

    try:
        b_rc, b_out, b_err, b_ms = run_cmd(["--ui-probe-invalid-flag-7f9c"], {"NO_COLOR": "1"})
        checks.append({"check": "invalid-flag", "exit_code": b_rc, "latency_ms": b_ms})
        if b_rc == 0:
            leads.append({"rule": "cli-bad-flag-zero-exit", "severity": "high", "detail": "Unknown flag exited 0 instead of non-zero error status"})
        if b_out.strip() and not b_err.strip():
            leads.append({"rule": "cli-error-on-stdout", "severity": "medium", "detail": "Invalid-flag error was written to stdout instead of stderr, breaking pipes"})
        combined = b_out + "\n" + b_err
        if "Traceback (most recent call last):" in combined or "panic:" in combined:
            leads.append({"rule": "cli-raw-traceback", "severity": "high", "detail": "Invalid flag leaked a raw stack trace instead of an actionable message"})
    except subprocess.TimeoutExpired:
        leads.append({"rule": "cli-bad-flag-hang", "severity": "high", "detail": "Invalid flag hung waiting for input or timed out (>15s)"})

    return {"status": "ok", "command": cli_cmd, "subcommands_checked": subcmds[:10], "checks": checks, "leads": leads}


_DOM_AUDIT_CORE_JS = """
  const vw = window.innerWidth, vh = window.innerHeight, vpArea = Math.max(1, vw * vh);
  const issues = [];
  const docEl = document.documentElement;
  if (docEl.scrollWidth > vw + 1) {
    issues.push({
      rule: "horizontal-overflow",
      severity: "high",
      detail: `Document scrollWidth (${docEl.scrollWidth}px) exceeds viewport (${vw}px)`
    });
  }

  const vis = (el) => {
    if (!el || el.hidden) return false;
    const st = getComputedStyle(el);
    if (st.display === "none" || st.visibility === "hidden" || Number(st.opacity) === 0) return false;
    const r = el.getBoundingClientRect();
    return r.width > 2 && r.height > 2 && r.bottom > 0 && r.right > 0 && r.top < vh && r.left < vw;
  };
  const clipArea = (el) => {
    const r = el.getBoundingClientRect();
    const x = Math.max(0, Math.min(vw, r.right) - Math.max(0, r.left));
    const y = Math.max(0, Math.min(vh, r.bottom) - Math.max(0, r.top));
    return x * y;
  };

  // 1. Primary visual content / stage vs chrome ratio
  const explicitStages = Array.from(document.querySelectorAll("[data-primary-canvas]")).filter(vis);
  const stageCandidates = explicitStages.length
    ? explicitStages
    : Array.from(document.querySelectorAll(
        "canvas, video, svg, [role='grid'], [role='table'], main, [class*='viewport'], [class*='stage'], [class*='canvas'], [class*='gallery']"
      )).filter(vis);
  const largestStageArea = stageCandidates.reduce((mx, el) => Math.max(mx, clipArea(el)), 0);

  // 2. Trapped scroll containers & shell outer alignment (dogfood-ui layout invariants)
  const trappedScrolls = [];
  for (const el of document.querySelectorAll("main, section, div, article")) {
    const st = getComputedStyle(el);
    const rect = el.getBoundingClientRect();
    if (rect.height >= 120 && rect.width >= 200 && (st.overflowY === "hidden" || st.overflowY === "clip")) {
      if (el.scrollHeight > el.clientHeight + 24 && st.textOverflow !== "ellipsis") {
        const tag = el.id ? `#${el.id}` : (el.className && typeof el.className === "string" ? `.${el.className.trim().split(/\\s+/)[0]}` : el.tagName.toLowerCase());
        const msg = `${tag} clips ${el.scrollHeight - el.clientHeight}px under overflow-y:${st.overflowY}`;
        trappedScrolls.push(msg);
        issues.push({ rule: "trapped-scroll-container", severity: "high", detail: `Element ${msg}` });
        if (trappedScrolls.length >= 12) break;
      }
    }
  }

  // 2b. Flex-column scroll crush (including temporarily expanding closed <details> disclosures to measure!)
  const flexScrollCrushes = [];
  for (const col of document.querySelectorAll("aside, section, div, nav, main")) {
    if (!vis(col)) continue;
    const cst = getComputedStyle(col);
    if (!cst.display.includes("flex") || !cst.flexDirection.startsWith("column")) continue;
    if (cst.overflowY !== "auto" && cst.overflowY !== "scroll") continue;
    const closedDetails = Array.from(col.querySelectorAll("details:not([open])"));
    closedDetails.forEach((d) => { d.open = true; });
    for (const ch of Array.from(col.children)) {
      if (!vis(ch)) continue;
      const chSt = getComputedStyle(ch);
      const shrink = parseFloat(chSt.flexShrink || "1");
      if (shrink > 0 && (chSt.overflowY === "hidden" || chSt.overflow === "hidden") && ch.scrollHeight > ch.clientHeight + 8) {
        const chTag = ch.id ? `#${ch.id}` : ch.tagName.toLowerCase();
        const colTag = col.id ? `#${col.id}` : col.tagName.toLowerCase();
        const msg = `${chTag} crushed (${ch.clientHeight}px < ${ch.scrollHeight}px) inside ${colTag} due to flex-shrink:${shrink} + overflow:hidden`;
        flexScrollCrushes.push(msg);
        issues.push({ rule: "flex-column-scroll-crush", severity: "high", detail: msg });
        if (flexScrollCrushes.length >= 10) break;
      }
    }
    closedDetails.forEach((d) => { d.open = false; });
    if (flexScrollCrushes.length >= 10) break;
  }
  const header = document.querySelector("header, [role='banner']");
  const main = document.querySelector("main, [role='main']");
  if (main) {
    const mr = main.getBoundingClientRect();
    if (vw >= 768 && mr.width > 0 && mr.left < 4 && getComputedStyle(main).paddingLeft === "0px") {
      issues.push({ rule: "zero-outer-padding", severity: "medium", detail: "<main> sits flush with left viewport edge (0px outer padding)" });
    }
    if (header) {
      const hr = header.getBoundingClientRect();
      const drift = Math.abs(hr.left - mr.left);
      if (drift >= 6 && drift <= 48) {
        issues.push({
          rule: "shell-alignment-drift",
          severity: "medium",
          detail: `Header left (${Math.round(hr.left)}px) and main left (${Math.round(mr.left)}px) misalign by ${Math.round(drift)}px`
        });
      }
    }
  }

  // 3. Four-sided bordered-box nesting depth
  const hasVisibleFourSidedBorder = (el) => {
    const st = getComputedStyle(el);
    for (const side of ["Top", "Right", "Bottom", "Left"]) {
      const bw = parseFloat(st[`border${side}Width`]) || 0;
      if (bw < 0.5 || st[`border${side}Style`] === "none") return false;
    }
    const m = st.borderTopColor.match(/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)(?:,\\s*([0-9.]+))?\\)/);
    return !m || m[4] === undefined || Number(m[4]) > 0.04;
  };
  const borderedEls = Array.from(document.querySelectorAll("div, section, aside, article, details, fieldset, header")).filter((el) => vis(el) && hasVisibleFourSidedBorder(el));
  let maxBoxDepth = 0;
  for (const el of borderedEls) {
    let d = 0, cur = el;
    while (cur && cur.nodeType === 1) {
      if (borderedEls.includes(cur)) d++;
      cur = cur.parentElement;
    }
    if (d > maxBoxDepth) maxBoxDepth = d;
  }

  // 4. Interactive controls, WCAG 24x24 target collisions, truncation & top-chrome density
  const allControls = Array.from(document.querySelectorAll(
    "button, a[href], input:not([type='hidden']), select, textarea, summary, [role='button'], [role='tab']"
  ));
  const controls = allControls.filter(vis);
  const primaryCtas = Array.from(document.querySelectorAll(".btn-primary, [data-primary-cta]")).filter(vis);
  const clippedControls = [];
  const smallCenters = [];
  for (const el of controls) {
    const st = getComputedStyle(el);
    const r = el.getBoundingClientRect();
    const label = (el.innerText || el.getAttribute("aria-label") || el.getAttribute("title") || el.getAttribute("placeholder") || el.id || el.tagName).trim().slice(0, 30);
    if (!(el.getAttribute("aria-label") || el.innerText || el.getAttribute("title") || el.getAttribute("placeholder") || "").trim() && el.tagName !== "INPUT") {
      issues.push({ rule: "missing-accessible-name", severity: "high", detail: `${el.tagName.toLowerCase()} at (${Math.round(r.left)}, ${Math.round(r.top)}) has no accessible label` });
    }
    if (st.display !== "inline" && (r.width < 24 || r.height < 24)) {
      smallCenters.push({ cx: r.left + r.width / 2, cy: r.top + r.height / 2, w: Math.round(r.width), h: Math.round(r.height) });
    }
    const innerTruncated = Array.from(el.children).some((ch) => {
      const cst = getComputedStyle(ch);
      return (cst.overflowX === "hidden" || cst.textOverflow === "ellipsis") && ch.scrollWidth > ch.clientWidth + 3;
    });
    if (r.right > vw + 1 || r.left < -1) {
      const msg = `${label} (off-viewport x=${Math.round(r.left)}..${Math.round(r.right)} in ${vw}px)`;
      clippedControls.push(msg);
      issues.push({ rule: "control-clipped-by-viewport", severity: "high", detail: `Control "${msg}"` });
    } else if (["BUTTON", "SELECT", "A"].includes(el.tagName) && (el.scrollWidth > el.clientWidth + 4 || innerTruncated)) {
      const msg = `${label} (text truncated at ${vw}px)`;
      clippedControls.push(msg);
      issues.push({ rule: "control-label-truncated", severity: "medium", detail: `Control "${msg}"` });
    }
    if (el.tagName === "TEXTAREA" && st.resize === "none" && el.scrollHeight > el.clientHeight + 4) {
      issues.push({ rule: "textarea-content-clipped", severity: "medium", detail: `Unresizable <textarea> "${label}" clips content` });
    }
  }
  for (let i = 0; i < smallCenters.length; i++) {
    for (let j = i + 1; j < smallCenters.length; j++) {
      const a = smallCenters[i], b = smallCenters[j];
      if (Math.hypot(a.cx - b.cx, a.cy - b.cy) < 24) {
        issues.push({ rule: "undersized-colliding-targets", severity: "medium", detail: `Undersized target (${a.w}x${a.h}px) collides within 24px circle (WCAG 2.2 SC 2.5.8)` });
        break;
      }
    }
  }
  const topChromeControls = controls.filter((el) => el.getBoundingClientRect().top < 155);
  const topRows = new Set(topChromeControls.map((el) => Math.round(el.getBoundingClientRect().top / 28)));
  if (vw >= 768 && (topRows.size >= 3 || topChromeControls.length >= 15)) {
    issues.push({
      rule: "stacked-chrome-pill-soup",
      severity: "high",
      detail: `Top chrome stacks ${topChromeControls.length} controls across ${topRows.size} horizontal rows above the workspace`
    });
  }

  // 5. Painted text contrast (dark/light color-scheme aware)
  const parseRgba = (str) => {
    const m = str && str.match(/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)(?:,\\s*([0-9.]+))?\\)/);
    return m ? [Number(m[1]), Number(m[2]), Number(m[3]), m[4] === undefined ? 1 : Number(m[4])] : null;
  };
  const fallbackBg = () => {
    const cs = getComputedStyle(docEl).colorScheme || "";
    const prefersDark = cs.includes("dark") || (window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches && !cs.includes("light"));
    return prefersDark ? [18, 19, 22, 1] : [255, 255, 255, 1];
  };
  const effectiveBg = (el) => {
    let cur = el;
    while (cur && cur.nodeType === 1) {
      const c = parseRgba(getComputedStyle(cur).backgroundColor);
      if (c && c[3] >= 0.85) return c;
      cur = cur.parentElement;
    }
    return fallbackBg();
  };
  const lum = ([r, g, b]) => {
    const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
  };
  let contrastChecked = 0;
  for (const el of document.querySelectorAll("p, span, a, button, label, h1, h2, h3, h4, th, td, li")) {
    if (contrastChecked > 150) break;
    const txt = (el.innerText || "").trim();
    if (!txt || el.children.length > 0 || !vis(el)) continue;
    const st = getComputedStyle(el);
    const fg = parseRgba(st.color);
    if (!fg || fg[3] < 0.5) continue;
    const bg = effectiveBg(el);
    const l1 = lum(fg), l2 = lum(bg);
    const ratio = (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
    const size = parseFloat(st.fontSize || "16");
    const bold = parseInt(st.fontWeight || "400", 10) >= 700;
    const minRatio = (size >= 24 || (size >= 18.66 && bold)) ? 3.0 : 4.5;
    contrastChecked++;
    if (ratio < minRatio) {
      issues.push({ rule: "low-contrast-text", severity: "high", detail: `Text "${txt.slice(0, 32)}" contrast ${ratio.toFixed(2)}:1 < ${minRatio}:1 (${Math.round(size)}px)` });
    }
  }

  // 6. Self-decoding signs: unexplained icon controls, naked decimals/codes & unexplained disabled controls
  const unexplainedSigns = [];
  for (const el of controls) {
    const txt = (el.innerText || "").trim();
    const tip = (el.getAttribute("data-tooltip") || el.getAttribute("data-tip") || el.getAttribute("title") || el.getAttribute("aria-label") || "").trim();
    if (!/[A-Za-z]{2,}/.test(txt) && !["INPUT", "TEXTAREA", "SELECT"].includes(el.tagName) && !tip) {
      unexplainedSigns.push(`icon-control "${txt || el.id || el.tagName}" (no tooltip/label)`);
    }
    if (el.disabled && !el.getAttribute("data-tooltip") && !el.getAttribute("data-tip") && !el.getAttribute("aria-describedby") && !el.getAttribute("title")) {
      unexplainedSigns.push(`disabled-control "${(txt || tip || el.id).slice(0, 22)}" (no disabled reason)`);
    }
  }
  const okUnits = /^[+-]?\\d+(?:\\.\\d+)?\\s*(?:px|pt|em|rem|vh|vw|ms|s|m|h|d|w|y|b|kb|mb|gb|tb|x|×|k|p|cm|mm|%|°)$/i;
  const signCandidates = Array.from(document.querySelectorAll(
    "[class*='badge'], [class*='pill'], [class*='chip'], [class*='dot'], [class*='tag'], [class*='metric'], [class*='status'], [role='status']"
  )).filter(vis);
  for (const el of signCandidates) {
    if (el.querySelector("button, input, select")) continue;
    const txt = (el.innerText || "").trim();
    if (!txt || txt.length > 36) continue;
    const richTip = (el.getAttribute("data-tooltip") || el.getAttribute("data-tip") || el.getAttribute("aria-describedby") || "").trim();
    const nativeTitle = (el.getAttribute("title") || "").trim();
    const isNakedDecimal = /^[⚠!✓●◌★+-]*\\s*(?:\\.\\d+|\\d+\\.\\d+)$/.test(txt);
    const isCrypticCode = /^[⚠!✓●◌★]*\\s*(?:[A-Z]\\d+|\\d+[a-z])$/.test(txt) && !okUnits.test(txt);
    const hasWarnGlyph = txt.includes("⚠");
    if ((isNakedDecimal || isCrypticCode) && !richTip) {
      const msg = `badge "${txt}" (${nativeTitle ? `native title="${nativeTitle.slice(0, 24)}"` : "no tooltip or label"})`;
      unexplainedSigns.push(msg);
      issues.push({ rule: "unexplained-sign-or-metric", severity: "high", detail: `Unexplained ${msg}` });
    } else if (hasWarnGlyph && !richTip && nativeTitle.length < 28) {
      const msg = `warning "${txt}" (no threshold/action explanation)`;
      unexplainedSigns.push(msg);
      issues.push({ rule: "unexplained-sign-or-metric", severity: "high", detail: `Unexplained ${msg}` });
    }
  }

  // 7. Orthogonal Navigation: structural repeating-collection filter + duplicate visible destinations
  const inRepeatingCollection = (el) => {
    if (el.closest("[role='grid'], [role='list'], [role='listbox'], [role='tree'], table, ul, ol")) return true;
    for (let cur = el.parentElement; cur && cur !== document.body; cur = cur.parentElement) {
      const p = cur.parentElement;
      if (!p) break;
      const firstCls = (typeof cur.className === "string" && cur.className.trim().split(/\\s+/)[0]) || "";
      const peers = Array.from(p.children).filter((c) => c.tagName === cur.tagName && (!firstCls || c.classList.contains(firstCls)));
      if (peers.length >= 3) return true;
    }
    return false;
  };
  const duplicateDests = [];
  const chromeButtons = controls.filter((el) => ["BUTTON", "A"].includes(el.tagName) && !inRepeatingCollection(el));
  const seenTargets = new Map();
  const globalStageNouns = [];
  for (const el of chromeButtons) {
    const txt = (el.innerText || el.getAttribute("aria-label") || "").replace(/\\s+/g, " ").trim();
    const inNav = Boolean(el.closest("header, nav"));
    const ariaCtrl = el.getAttribute("aria-controls") || el.getAttribute("popovertarget") || "";
    const dataTarget = el.dataset.tab || el.dataset.stage || el.dataset.route || el.dataset.target || el.dataset.panel || "";
    const hrefAttr = el.tagName === "A" ? (el.getAttribute("href") || "").split("#")[0] : "";
    const key = ariaCtrl ? `overlay:${ariaCtrl}` : (dataTarget ? `target:${dataTarget}` : (hrefAttr && hrefAttr.startsWith("/") ? `href:${hrefAttr}` : ""));
    if (key) {
      if (seenTargets.has(key)) {
        const msg = `"${seenTargets.get(key)}" & "${txt}" both target ${key}`;
        duplicateDests.push(msg);
        issues.push({ rule: "duplicate-visible-destination", severity: "medium", detail: msg });
      } else {
        seenTargets.set(key, txt);
      }
    }
    if (inNav && txt) {
      const m = txt.match(/^(?:(\\d+)\\s+)?([A-Za-z]{4,})/);
      if (m) globalStageNouns.push({ num: m[1] || "", noun: m[2].toLowerCase(), label: txt });
    }
  }
  for (const el of chromeButtons) {
    if (el.closest("header, nav")) continue;
    const txt = (el.innerText || "").replace(/\\s+/g, " ").trim();
    if (!txt) continue;
    for (const g of globalStageNouns) {
      const matchesStepAndNoun = (g.num && txt.startsWith(g.num) && txt.toLowerCase().includes(g.noun))
        || (txt.includes("→") && txt.toLowerCase().includes(g.noun));
      if (matchesStepAndNoun) {
        const msg = `"${g.label}" (global nav) & "${txt}" (in-view control) duplicate navigation to ${g.noun}`;
        if (!duplicateDests.includes(msg)) {
          duplicateDests.push(msg);
          issues.push({ rule: "duplicate-visible-destination", severity: "medium", detail: msg });
        }
      }
    }
  }

  const metrics = {
    viewport: `${vw}x${vh}`,
    primary_stage_area_pct: Math.round((largestStageArea / vpArea) * 1000) / 10,
    visible_bordered_boxes: borderedEls.length,
    max_bordered_box_nesting_depth: maxBoxDepth,
    visible_interactive_controls: controls.length,
    top_chrome_controls: topChromeControls.length,
    top_chrome_rows: topRows.size,
    trapped_scroll_containers: trappedScrolls.slice(0, 12),
    flex_column_scroll_crushes: flexScrollCrushes.slice(0, 10),
    clipped_or_truncated_controls: clippedControls.slice(0, 12),
    unexplained_signs_and_metrics: unexplainedSigns.slice(0, 15),
    duplicate_visible_destinations: duplicateDests.slice(0, 12),
    visible_primary_ctas: primaryCtas.length,
    main_landmarks_in_dom: document.querySelectorAll("main").length
  };
"""

ANATOMY_EVAL_JS = "() => {\n" + _DOM_AUDIT_CORE_JS + "\n  return metrics;\n}\n"
_BROWSER_EVAL_JS = "() => {\n" + _DOM_AUDIT_CORE_JS + "\n  return issues.slice(0, 45);\n}\n"


def probe_browser(base_url: str, routes: list[str], themes: list[str], out_dir: Path) -> dict:
    """Visit target URLs with Playwright (if installed) across themes and split-pane/desktop/mobile viewports."""
    try:
        from playwright.sync_api import sync_playwright  # type: ignore
    except ImportError:
        return {
            "status": "skipped",
            "reason": "Python playwright is not installed; static probes completed. Use the browser tool/MCP or install playwright for live DOM geometry probing.",
            "leads": [],
            "screenshots": [],
        }

    shots_dir = out_dir / "screenshots"
    shots_dir.mkdir(parents=True, exist_ok=True)
    viewports = [("wide", 1440, 900), ("desktop", 1280, 800), ("split-pane", 960, 800), ("mobile", 390, 844)]
    leads: list[dict] = []
    screenshots: list[dict] = []

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        for theme in themes:
            for vp_name, width, height in viewports:
                ctx = browser.new_context(viewport={"width": width, "height": height}, color_scheme=theme)
                page = ctx.new_page()
                for route in routes[:15]:
                    console_errs: list[str] = []
                    page.on("console", lambda m: console_errs.append(m.text) if m.type == "error" else None)
                    page.on("pageerror", lambda e: console_errs.append(str(e)))
                    url = base_url.rstrip("/") + ("/" + route.lstrip("/") if route != "/" else "/")
                    try:
                        resp = page.goto(url, wait_until="networkidle", timeout=15000)
                        if resp and resp.status >= 400:
                            leads.append({
                                "rule": "http-error",
                                "severity": "high",
                                "surface": f"route:{route}",
                                "theme": theme,
                                "viewport": vp_name,
                                "detail": f"GET {url} returned HTTP {resp.status}",
                            })
                        shot_name = f"{route.strip('/') or 'root'}-{theme}-{vp_name}.png".replace("/", "_")
                        shot_path = shots_dir / shot_name
                        page.screenshot(path=str(shot_path), full_page=False)
                        screenshots.append({"route": route, "theme": theme, "viewport": vp_name, "path": str(shot_path)})
                        for item in page.evaluate(_BROWSER_EVAL_JS):
                            item.update({"surface": f"route:{route}", "theme": theme, "viewport": vp_name, "screenshot": str(shot_path)})
                            leads.append(item)
                        for cerr in console_errs[:5]:
                            leads.append({
                                "rule": "console-error",
                                "severity": "high",
                                "surface": f"route:{route}",
                                "theme": theme,
                                "viewport": vp_name,
                                "detail": cerr[:160],
                            })
                    except Exception as exc:  # noqa: BLE001
                        leads.append({
                            "rule": "navigation-failed",
                            "severity": "high",
                            "surface": f"route:{route}",
                            "theme": theme,
                            "viewport": vp_name,
                            "detail": str(exc)[:160],
                        })
                ctx.close()
        browser.close()

    return {"status": "ok", "leads": leads, "screenshots": screenshots}


def run_probe(
    root: Path,
    base_url: str | None = None,
    cli_cmd: str | None = None,
    surfaces_filter: list[str] | None = None,
    themes: list[str] | None = None,
    out_dir: Path | None = None,
    paths_filter: list[str] | None = None,
) -> dict:
    """Execute static, CLI and/or browser probes and write summary.md + probe.json."""
    discovery = discover_repository(root, paths_filter=paths_filter)
    stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%SZ")
    target_dir = out_dir or (root / ".ui-review" / "work" / "probes" / f"{stamp}-{discovery['commit']}")
    target_dir.mkdir(parents=True, exist_ok=True)

    static_res = probe_static(root, discovery, paths_filter=paths_filter)
    cli_res = probe_cli(cli_cmd, root) if cli_cmd else None

    browser_res = None
    if base_url:
        routes = [
            s["route"]
            for s in discovery["surfaces"]
            if s.get("route") and (not surfaces_filter or s["id"] in surfaces_filter or s["route"] in surfaces_filter)
        ] or ["/"]
        browser_res = probe_browser(base_url, routes, themes or ["light", "dark"], target_dir)

    all_leads = list(static_res["leads"])
    if cli_res and cli_res.get("leads"):
        all_leads.extend(cli_res["leads"])
    if browser_res and browser_res.get("leads"):
        all_leads.extend(browser_res["leads"])

    result = {
        "timestamp": stamp,
        "commit": discovery["commit"],
        "out": str(target_dir),
        "surfaces_discovered": len(discovery["surfaces"]),
        "flows_discovered": len(discovery["flows"]),
        "static": static_res,
        "cli": cli_res,
        "browser": browser_res,
        "total_leads": len(all_leads),
    }

    (target_dir / "probe.json").write_text(json.dumps(result, indent=2) + "\n")
    summary_lines = [
        f"# UI Probe Summary ({discovery['commit']})",
        "",
        f"- **Surfaces discovered:** {len(discovery['surfaces'])} across {len(discovery['flows'])} flow subgraph(s)",
        f"- **Mediums detected:** {', '.join(discovery['mediums'])}",
        f"- **Total deterministic leads:** {len(all_leads)}",
        "",
        "## Static counts",
        "",
    ]
    for k, v in static_res["counts"].items():
        summary_lines.append(f"- `{k}`: {v}")
    if cli_res:
        summary_lines.extend(["", f"## CLI probe (`{cli_cmd}`)", f"- Status: {cli_res['status']}, leads: {len(cli_res.get('leads', []))}"])
    if browser_res:
        summary_lines.extend(["", f"## Browser probe (`{base_url}`)", f"- Status: {browser_res['status']}, screenshots: {len(browser_res.get('screenshots', []))}, leads: {len(browser_res.get('leads', []))}"])
    if all_leads:
        summary_lines.extend(["", "## Top leads", ""])
        for lead in all_leads[:25]:
            loc = lead.get("surface") or f"{lead.get('file', 'cli')}:{lead.get('line', '')}".rstrip(":")
            summary_lines.append(f"- **[{lead['severity']}] `{lead['rule']}`** ({loc}) — {lead['detail']}")
    (target_dir / "summary.md").write_text("\n".join(summary_lines) + "\n")
    return result
