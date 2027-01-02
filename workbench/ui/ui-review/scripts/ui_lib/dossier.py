"""Deterministic 3-stage UX/UI design dossier manager and cross-reference validator (`docs/ui/01..03`)."""

from __future__ import annotations

import re
from pathlib import Path

from .discover import UiError
from .sitemap import build_sitemap, format_sitemap_markdown

STAGE_FILES = (
    (1, "01-intent-and-tasks.md", "Reality, Actors, System Rules, Workflows & Human Judgements"),
    (2, "02-architecture-and-system.md", "Surfaces, Working Instruments, Shared Modules & Visual System"),
    (3, "03-verification.md", "Cold Walkthrough, Live Verification & Independent Critic Sign-Off"),
)

# Declaration-scoped ID patterns (only leading Markdown table cells or headings declare IDs, never prose mentions like "S3" or "P95")
DECL_TASK_RE = re.compile(r"^\|\s*`?(T\d+(?:\.[a-z0-9]+)?)`?\s*\|", re.M)
DECL_SURF_RE = re.compile(r"^\|\s*`?(S\d+)`?\s*\|", re.M)
DECL_MOD_RE = re.compile(r"^\|\s*`?(P\d+)`?\s*\|", re.M)
OPTION_RE = re.compile(r"\bOption\s+[A-Z1-9]\b", re.I)
TODO_MARKER_RE = re.compile(r"\bTODO:")
PENDING_CELL_RE = re.compile(r"\|\s*`?PENDING`?\s*\|")
REQUIRED_STATES = ("empty", "loading", "ideal", "overflow", "error")


def dossier_dir(root: Path) -> Path:
    return root / "docs" / "ui"


def _contains_id(text: str, ident: str) -> bool:
    return bool(re.search(rf"\b{re.escape(ident)}\b", text))


def init_dossier(root: Path, paths_filter: list[str] | None = None, overwrite: bool = False) -> dict:
    """Scaffold docs/ui/sitemap.md and 01..03 stage templates with explicit TODO placeholders."""
    ddir = dossier_dir(root)
    ddir.mkdir(parents=True, exist_ok=True)
    sm = build_sitemap(root, paths_filter=paths_filter)
    sitemap_path = ddir / "sitemap.md"
    sitemap_path.write_text(format_sitemap_markdown(sm))

    created: list[str] = [str(sitemap_path)]
    skipped: list[str] = []

    mediums = ", ".join(sm.get("mediums", ["web-desktop"]))
    templates = {
        "01-intent-and-tasks.md": f"""# 01 — Reality, System Rules, Workflows & Human Judgements

Walk the running product, sibling surfaces, outbound links and underlying backend rules as they exist today before sketching or critiquing. Complete every placeholder below; carry every `T*` task ID into Stage 2 and Stage 3.

## Product Purpose, Actors & Observed Data

- **Detected medium(s):** `{mediums}`
- **Purpose & downstream outcome:** TODO: What outcome or artifact this product produces and where it goes next.
- **Actors & postures:** TODO: Primary roles (`sovereign`, `transient` or `ambient`) and what they hand off to one another.
- **Adjacent & sibling surfaces:** TODO: Outbound tools, inspectors or pipelines and whether links carry active entity context.
- **Observed data distributions:** TODO: Real item cardinalities (`N=0`, sparse `N=1..2`, dense `N=150+`) and content/media shapes.
- **Underlying system rules & combined inputs:** TODO: How structured fields, presets, freeform overrides and required invariants combine behind the scenes.

## User Workflows, Branches & Key Human Judgements (`T*`)

Model real user loops and parallel/retry branches (not a list of current UI buttons), naming the exact perceptual or analytical judgement inside each loop:

| Task ID | Actor & Posture | Workflow & Parallel / Retry Branches | Key Human Judgement & Perceptual / Memory Bottleneck | System Rules Involved |
|---|---|---|---|---|
| `T1` | TODO: primary role (`sovereign`) | TODO: core loop + parallel iteration or retry branch | TODO: exact comparison/decision required + why passive lists fail (change blindness, tab memory loss, confounding variables) | TODO: input assembly or invariant rule |
| `T2` | TODO: role (`transient`) | TODO: verification, drill-down or handoff flow | TODO: consistency/anomaly check required before sign-off | TODO: cross-surface state handoff |

## Workflow & Question Graph

```mermaid
flowchart TD
  T1["T1: TODO: core workflow loop"] --> T2["T2: TODO: verification & handoff"]
```
""",
        "02-architecture-and-system.md": """# 02 — Surfaces, Working Instruments, Shared Modules & Visual System

References: [01-intent-and-tasks.md](01-intent-and-tasks.md) and [sitemap.md](sitemap.md). Complete every placeholder below before running `ui dossier check --up-to 2`.

## Layout & Topology Options Considered

Compare at least two distinct topologies across the target medium's real working widths before committing:

- **Option A:** TODO: First distinct surface/shell topology and its trade-offs across narrow and wide working sizes.
- **Option B:** TODO: Second distinct surface/shell topology and its trade-offs.
- **Chosen Direction:** TODO: Which option wins for the primary workflows (`T*`) and why.

## Surfaces, Working Instruments & Question Graph (`S*`)

Keep each tight inner loop on one workspace (`S*`), reject passive record lists where active comparison/manipulation is needed, and keep one signifier per destination on a screen:

| Surface ID | Route / Entry & Landing Rule | Tasks (`T*`) | Working Instrument (Entry, Registered Evaluation & Controlled Variables) | Questions -> Destinations & Back Rule |
|---|---|---|---|---|
| `S1` | TODO: Overview / Home route & predictable entity landing | `T2` | TODO: summary comparison, 1-click drill-in on counts/truncations, context-preserving links | TODO: key user questions -> target surfaces + Back restoration |
| `S2` | TODO: Primary working surface | `T1` | TODO: unmistakable entry + focus shift, step scrubbing, registered zero-saccade comparison & locked controlled variables | TODO: in-loop branches & clean zoom-out / return |

## Shared Functional Modules (`P*`)

Unify any activity that recurs on two or more surfaces (comparison, 1:1 zoom/pan, step scrubbing, diffing, filtering) into one rich shared module (`P1`, `P2`, …), or declare `P0` if the interface has only one surface or zero recurring cross-surface activities:

| Module ID | Recurring Activity | Depth Beyond Naive Default & Consistent Shortcuts | Mounted On (`S*`) |
|---|---|---|---|
| `P1` | TODO: recurring activity (or `P0` if none) | TODO: domain-grade modes, registration & keyboard shortcuts | `S1`, `S2` |

## Self-Decoding Signs & Transparent System Image

Document how combined inputs expose active state/ordering and how every visible icon, badge, metric, warning (`⚠`) and `:disabled` control explains *Name · Scale/Threshold · Cause · Action* in plain domain words (`GLOSSARY.md`):

| Sign, Metric or Input Mechanism | Plain-Language Label | Threshold, Cause & Action Disclosure | Raw Backend Leak Eliminated |
|---|---|---|---|
| TODO: visible badge / icon / compiled input | TODO: plain domain label | TODO: instant accessible explanation of scale, trigger cause and user action | TODO: raw float, enum or silent override removed |

## Five-State Matrix (`empty`, `loading`, `ideal`, `overflow`, `error`)

| Surface | `empty` (`N=0`) | `loading` / Streaming | `ideal` (`N=1..2` & Typical) | `overflow` (`N=150+` & Narrow Viewport) | `error` / Offline |
|---|---|---|---|---|---|
| `S1` | TODO: guided first run | TODO: honest progress | TODO: balanced sparse & typical layout | TODO: zero clipped controls or trapped scroll | TODO: blame-free 1-click recovery |
| `S2` | TODO: direct starter | TODO: in-place feedback | TODO: active instrument loop | TODO: search/filter & compact scrubbing | TODO: non-destructive retry |

## Visual Direction, Anti-Goals & Perceptual Tokens

- **Category Exemplars:** TODO: 2-3 reference tools in this genre.
- **Anti-Goal 1:** TODO: Concrete layout/chrome failure to forbid (e.g. nested bordered boxes, stacked multi-row toolbars, duplicate triggers).
- **Anti-Goal 2:** TODO: Concrete interaction failure to forbid (e.g. passive filing-cabinet lists or unaligned splits where registered comparison is needed).
- **Anti-Goal 3:** TODO: Concrete medium-shortcut failure to forbid (e.g. missing contemporary creature comforts or leaked backend tokens).
- **Typography & Tokens:** TODO: 5-6 step type scale (`>= 11px`, `tabular-nums`) and multi-theme semantic tokens (`0` failures in `ui tokens`).
""",
        "03-verification.md": """# 03 — Cold Walkthrough, Live Verification & Independent Critic Sign-Off

References: [01-intent-and-tasks.md](01-intent-and-tasks.md) and [02-architecture-and-system.md](02-architecture-and-system.md). Replace every `PENDING` cell and placeholder with live measurements before final sign-off.

## Cold Cognitive Walkthrough (`CW1..CW4`) & Task Verification (`T*`)

Walk each task from the resting surface pretending zero knowledge of the source code (`CW1` goal, `CW2` obvious entry, `CW3` visible locus shift, `CW4` immediate registered evaluation & Back return):

| Task ID | Surface(s) (`S*`) | `CW1..CW4` & Instrument Evidence | Live Viewports / Themes / CLI Checks | Status |
|---|---|---|---|---|
| `T1` | `S2` | TODO: cold entry, step scrubbing, registered comparison & locked variables verified | TODO: narrow + wide viewports & themes (or CLI streams/exit codes) | `PENDING` |
| `T2` | `S1`, `S2` | TODO: predictable landing, context-preserving links & Back verified | TODO: narrow + wide viewports & themes | `PENDING` |

## Surface, Shared Module, Sign & Token Gate (`S*`, `P*`)

| Surface / Module | Narrow & Wide Geometry (`0` Clipped, `0` Scroll Traps) | Self-Decoding Signs & Orthogonal Nav (`0` Unexplained Signs, `0` Duplicate Triggers) | Contemporary Medium Patterns & Tokens (`0` Contrast Failures, `0` Console Errors) | Status |
|---|---|---|---|---|
| `S1` | TODO: measured live | TODO: measured live | TODO: measured live | `PENDING` |
| `S2` | TODO: measured live | TODO: measured live | TODO: measured live | `PENDING` |
| `P1` | TODO: identical controls & shortcuts across all mounted surfaces | TODO: verified | TODO: verified | `PENDING` |

## Independent Critic (`ui-review` Subagent) Audit

- **Critic session:** TODO: Fresh read-only `ui-review` subagent run against `01-intent-and-tasks.md` and the live build.
- **Findings raised & resolved:** TODO: Every critique finding raised and the root-cause fix verified before sign-off.
- **Human judgement questions:** TODO: 2-3 tactile, visual or domain questions for the user to try directly.
""",
    }

    for fname, content in templates.items():
        fpath = ddir / fname
        if fpath.is_file() and not overwrite:
            skipped.append(str(fpath))
        else:
            fpath.write_text(content)
            created.append(str(fpath))

    return {"dossier_dir": str(ddir), "created": created, "skipped_existing": skipped}


def check_dossier(root: Path, up_to: int = 3) -> dict:
    """Validate on-disk existence, placeholder completion and cross-stage `T*`/`S*`/`P*` traceability."""
    if not 1 <= up_to <= 3:
        raise UiError(f"--up-to must be between 1 and 3. Received: {up_to}")
    ddir = dossier_dir(root)
    problems: list[str] = []
    texts: dict[int, str] = {}

    for num, fname, label in STAGE_FILES:
        if num > up_to:
            continue
        fpath = ddir / fname
        if not fpath.is_file():
            problems.append(f"Stage {num} file missing: docs/ui/{fname} ({label})")
        else:
            text = fpath.read_text(errors="replace")
            texts[num] = text
            todo_hits = len(TODO_MARKER_RE.findall(text))
            if todo_hits:
                problems.append(f"docs/ui/{fname} still contains {todo_hits} unfilled `TODO` placeholder(s)")

    tasks: set[str] = set()
    surfaces: set[str] = set()
    modules: set[str] = set()
    has_p0_exemption = False
    options_count = 0

    if 1 in texts:
        t1 = texts[1]
        tasks = set(DECL_TASK_RE.findall(t1))
        if not tasks:
            problems.append("01-intent-and-tasks.md declares no Task IDs (`| `T1` | ...`) in a workflow table")
        if "```mermaid" not in t1:
            problems.append("01-intent-and-tasks.md is missing a Mermaid workflow & question graph (` ```mermaid `)")

    if 2 in texts:
        t2 = texts[2]
        surfaces = set(DECL_SURF_RE.findall(t2))
        raw_mods = set(DECL_MOD_RE.findall(t2))
        has_p0_exemption = "P0" in raw_mods
        modules = {m for m in raw_mods if m != "P0"}
        options_count = len({m.upper() for m in OPTION_RE.findall(t2)})

        if "01-intent-and-tasks.md" not in t2:
            problems.append("02-architecture-and-system.md does not reference 01-intent-and-tasks.md")
        if not surfaces:
            problems.append("02-architecture-and-system.md declares no Surface IDs (`| `S1` | ...`)")
        if len(surfaces) >= 2 and not modules and not has_p0_exemption:
            problems.append(
                "02-architecture-and-system.md has 2+ surfaces (`S*`) so it must declare Shared Functional Modules (`| `P1` | ...`) "
                "or explicitly declare `| `P0` |` if no activity recurs across surfaces"
            )
        if options_count < 2:
            problems.append("02-architecture-and-system.md must compare at least 2 distinct layout options (`Option A`, `Option B`)")

        unmapped_tasks = sorted(tid for tid in tasks if not _contains_id(t2, tid))
        if unmapped_tasks:
            problems.append(f"02-architecture-and-system.md leaves Stage 1 Task ID(s) unmapped: {', '.join(unmapped_tasks)}")

        lower_t2 = t2.lower()
        missing_states = [st for st in REQUIRED_STATES if st not in lower_t2]
        if missing_states:
            problems.append(f"02-architecture-and-system.md state matrix is missing required states: {', '.join(missing_states)}")
        if len(re.findall(r"anti-goal", t2, re.I)) < 3:
            problems.append("02-architecture-and-system.md must state at least 3 concrete Anti-Goals")

    if 3 in texts:
        t3 = texts[3]
        lower_t3 = t3.lower()
        for prev in ("01-intent-and-tasks.md", "02-architecture-and-system.md"):
            if prev not in t3:
                problems.append(f"03-verification.md does not reference {prev}")
        unverified_tasks = sorted(tid for tid in tasks if not _contains_id(t3, tid))
        if unverified_tasks:
            problems.append(f"03-verification.md has not verified Task ID(s): {', '.join(unverified_tasks)}")
        unverified_surfaces = sorted(sid for sid in surfaces if not _contains_id(t3, sid))
        if unverified_surfaces:
            problems.append(f"03-verification.md has not verified Surface ID(s): {', '.join(unverified_surfaces)}")
        unverified_modules = sorted(pid for pid in modules if not _contains_id(t3, pid))
        if unverified_modules:
            problems.append(f"03-verification.md has not verified Shared Functional Module ID(s): {', '.join(unverified_modules)}")
        if PENDING_CELL_RE.search(t3):
            problems.append("03-verification.md still has `PENDING` verification rows")
        if "independent critic" not in lower_t3 and "ui-review" not in lower_t3:
            problems.append("03-verification.md is missing the Independent Critic (`ui-review`) audit section")

    return {
        "ok": len(problems) == 0,
        "checked_up_to_stage": up_to,
        "dossier_dir": str(ddir),
        "counts": {
            "tasks": len(tasks),
            "surfaces": len(surfaces),
            "shared_modules": len(modules),
            "options": options_count,
        },
        "problems": problems,
    }
