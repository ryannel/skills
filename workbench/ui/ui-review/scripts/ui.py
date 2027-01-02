#!/usr/bin/env python3
"""Deterministic surface discovery, probing, resumable review planning, throwaway-branch spikes and SQLite queue for ui-review."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ui_lib.discover import UiError, discover_repository, repo_root  # noqa: E402
from ui_lib.dossier import check_dossier, init_dossier  # noqa: E402
from ui_lib.probe import ANATOMY_EVAL_JS, run_probe  # noqa: E402
from ui_lib.sitemap import build_sitemap, format_sitemap_markdown  # noqa: E402
from ui_lib.state import (  # noqa: E402
    TRACKS,
    build_preview,
    collect_run,
    create_plan,
    diff_since_review,
    history_summary,
    issues_add,
    issues_check,
    issues_claim,
    issues_list,
    issues_show,
    issues_stats,
    issues_transition,
    manage_workers,
    rebuild_assign,
    rebuild_check,
    rebuild_claim,
    rebuild_init,
    rebuild_list,
    rebuild_progress,
    rebuild_verify,
    record_run,
    spike_drop,
    spike_init,
    spike_status,
    update_progress,
    wp_add,
    wp_list,
    wp_transition,
    write_report,
)
from ui_lib.tokens import audit_tokens, format_tokens_markdown  # noqa: E402


def _csv(val: str | None) -> list[str] | None:
    if not val:
        return None
    items = [x.strip() for x in val.split(",") if x.strip()]
    return items or None


def _emit(data: dict, markdown: str | None = None) -> None:
    if markdown is not None:
        sys.stdout.write(markdown.rstrip() + "\n")
    else:
        sys.stdout.write(json.dumps(data, indent=2) + "\n")


def _md_discover(d: dict) -> str:
    lines = [
        f"# Discovered UI Surfaces (`{d['commit']}`)",
        "",
        f"- **Mediums:** {', '.join(d['mediums'])}",
        f"- **Shared shells:** {', '.join(d['shared_shells']) or 'none'}",
        f"- **Token files:** {', '.join(d['token_files']) or 'none'}",
        f"- **UX map (`docs/ux-map.md`):** {'present' if d['ux_map']['present'] else 'missing'}",
        f"- **Surfaces:** {len(d['surfaces'])} across {len(d['flows'])} flow subgraph(s)",
        "",
        "| Flow subgraph | Mediums | Surfaces |",
        "|---|---|---|",
    ]
    for f in d["flows"]:
        lines.append(f"| `{f['id']}` | {', '.join(f['mediums'])} | {', '.join(f'`{s}`' for s in f['surfaces'])} |")
    return "\n".join(lines)


def _md_preview(p: dict) -> str:
    lines = [
        f"# UI Review Preview (`{p['commit']}`, scope: `{p['scope']}`)",
        "",
        f"- **Mediums:** {', '.join(p['mediums'])} · **Prior recorded reviews:** {p['prior_reviews']} · **UX map:** {'yes' if p['ux_map_present'] else 'no'}",
        f"- **Shared shells & tokens:** {', '.join(p['shared_shells'] + p['token_files']) or 'none detected'}",
        "",
        "| Depth | Surfaces | Flows | Initial workers | What runs |",
        "|---|---:|---:|---:|---|",
    ]
    for r in p["depths"]:
        lines.append(f"| `{r['depth']}` | {r['surfaces']} | {r['flows']} | {r['workers']} | {r['description']} |")
    return "\n".join(lines)


def _md_issues_list(res: dict) -> str:
    items = res["issues"]
    if not items:
        return f"No matching issues in `{res['run_id']}`."
    lines = [
        f"# Issues (`{res['run_id']}`)",
        "",
        "| ID | Severity | Kind | Track | WP | State | Surface | Title |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for i in items:
        lines.append(
            f"| `{i['id']}` | {i['severity']} | {i['kind']} | `{i.get('track', 'surgical')}` | "
            f"`{i.get('wp_id') or '-'}` | {i['state']} | `{i['surface']}` | {i['title']} |"
        )
    return "\n".join(lines)


def _md_wp_list(res: dict) -> str:
    wps = res["work_packages"]
    if not wps:
        return f"No work packages recorded in `{res['run_id']}`."
    lines = [
        f"# Work Packages (`{res['run_id']}`)",
        "",
        "| WP | Track | State | Issues | Title | Summary |",
        "|---|---|---|---|---|---|",
    ]
    for w in wps:
        st = f"{w['state']} (`{w['commit_sha']}`)" if w.get("commit_sha") else w["state"]
        issues_str = ", ".join(f"`{x}`" for x in w.get("issues", [])[:6]) or "-"
        lines.append(f"| `{w['id']}` | `{w['track']}` | {st} | {issues_str} | {w['title']} | {w['summary']} |")
    return "\n".join(lines)


def _md_rebuild_list(res: dict) -> str:
    items = res["items"]
    if not items:
        return f"No rebuild checklist items in `{res['run_id']}`."
    lines = [
        f"# Rebuild Surface & View Checklist (`{res['run_id']}`)",
        "",
        "| Item ID | Phase | Kind | Baseline Controls | State | Disposition | WP | Source |",
        "|---|---|---|---:|---|---|---|---|",
    ]
    for it in items:
        disp = it["disposition"] or "-"
        if it["disposition"] == "consolidated" and it.get("consolidated_into"):
            disp = f"consolidated -> `{it['consolidated_into']}`"
        lines.append(
            f"| `{it['item_id']}` | `{it['phase']}` | `{it['kind']}` | {it['controls_baseline']} | "
            f"`{it['state']}` | {disp} | `{it.get('wp_id') or '-'}` | `{it['source_loc']}` |"
        )
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="ui.py",
        description="Discover UI surfaces, run deterministic probes, manage resumable reviews, throwaway spikes and work packages.",
    )
    p.add_argument("--root", type=Path, default=None, help="Target repository path (defaults to current git root)")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("discover", help="Enumerate UI routes, overlays, stories, CLI commands and flow subgraphs")
    sp.add_argument("--paths", default=None, help="Comma-separated relative file or directory filters")
    sp.add_argument("--exclude", action="append", default=[], help="Glob pattern to exclude")
    sp.add_argument("--max-per-flow", type=int, default=5, help="Maximum connected surfaces per flow worker (default: 5)")
    sp.add_argument("--markdown", action="store_true", help="Print a compact Markdown table")

    sp = sub.add_parser("sitemap", help="Catalogue DOM views, routes, overlays, control density and Mermaid site map")
    sp.add_argument("--paths", default=None, help="Comma-separated relative file or directory filters")
    sp.add_argument("--exclude", action="append", default=[])
    sp.add_argument("--write", action="store_true", help="Write docs/ui/sitemap.md on disk")
    sp.add_argument("--markdown", action="store_true", help="Print Markdown site map and Mermaid graph")

    sp = sub.add_parser("tokens", help="Deterministically audit CSS design tokens, theme contrast pairs and type scale")
    sp.add_argument("--paths", default=None, help="Comma-separated relative file or directory filters")
    sp.add_argument("--markdown", action="store_true")

    sub.add_parser("anatomy-js", help="Print self-contained browser JS snippet measuring viewport geometry, clipping and signs")

    dos = sub.add_parser("dossier", help="Scaffold and cross-check the 3-stage on-disk UX/UI dossier in docs/ui/")
    dsub = dos.add_subparsers(dest="dossier_cmd", required=True)
    dsp = dsub.add_parser("init", help="Create docs/ui/sitemap.md and 01..03 stage templates")
    dsp.add_argument("--paths", default=None)
    dsp.add_argument("--overwrite", action="store_true")
    dsp = dsub.add_parser("check", help="Verify cross-stage Task/Surface/Module traceability across 01..03")
    dsp.add_argument("--up-to", type=int, default=3, help="Validate stages 1..N (default: 3)")
    dsp.add_argument("--markdown", action="store_true")

    sp = sub.add_parser("preview", help="Compare review depths and worker counts before spending quota")
    sp.add_argument("--scope", default="all", choices=["all", "outstanding", "changed"])
    sp.add_argument("--paths", default=None, help="Comma-separated relative file or directory filters")
    sp.add_argument("--flows", default=None, help="Comma-separated flow slugs")
    sp.add_argument("--surfaces", default=None, help="Comma-separated surface IDs or routes")
    sp.add_argument("--exclude", action="append", default=[])
    sp.add_argument("--markdown", action="store_true")

    sp = sub.add_parser("probe", help="Run zero-LLM static, browser/DOM or CLI probes")
    sp.add_argument("--paths", default=None, help="Comma-separated relative file or directory filters")
    sp.add_argument("--url", default=None, help="Live base URL for Playwright geometry/contrast/scroll-trap probing")
    sp.add_argument("--cli", default=None, help="CLI command string to probe (--help, exit codes, stderr, NO_COLOR, COLUMNS=60)")
    sp.add_argument("--surfaces", default=None, help="Comma-separated surface IDs or routes")
    sp.add_argument("--themes", default="light,dark", help="Comma-separated color schemes for browser probe")
    sp.add_argument("--out", type=Path, default=None, help="Output directory for probe.json, summary.md and screenshots")
    sp.add_argument("--markdown", action="store_true")

    sp = sub.add_parser("plan", help="Write bounded flow-subgraph briefs and initialise issues.sqlite")
    sp.add_argument("--depth", required=True, choices=["overview", "quick", "full"])
    sp.add_argument("--scope", default="outstanding", choices=["all", "outstanding", "changed"])
    sp.add_argument("--paths", default=None, help="Comma-separated relative file or directory filters")
    sp.add_argument("--flows", default=None)
    sp.add_argument("--surfaces", default=None)
    sp.add_argument("--max-workers", type=int, default=25)
    sp.add_argument("--probe-dir", default=None, help="Attach deterministic probe directory to worker briefs")
    sp.add_argument("--note", default="", help="Product context or goals passed into every brief")
    sp.add_argument("--exclude", action="append", default=[])

    sp = sub.add_parser("workers", help="Pause, resume or track bounded worker slots (--limit 0 pauses dispatch)")
    sp.add_argument("--id", default=None, dest="run_id", help="Run ID (defaults to latest active run)")
    sp.add_argument("--limit", type=int, default=None, help="Max concurrent workers (set 0 to pause new dispatches)")
    sp.add_argument("--start", default=None, dest="start_assignment", help="Reserve a slot and mark assignment running")
    sp.add_argument("--finish", default=None, dest="finish_assignment", help="Release slot and mark assignment completed")
    sp.add_argument("--failed", action="store_true", help="With --finish, mark assignment failed for retry")
    sp.add_argument("--note", default="", help="Optional status note")

    sp = sub.add_parser("progress", help="Refresh live progress.md snapshot and list remaining resumable assignments")
    sp.add_argument("--id", default=None, dest="run_id", help="Run ID (defaults to latest active run)")
    sp.add_argument("--phase", default=None, help="Optional phase label (e.g. xray, auditing, triaged, spiking)")
    sp.add_argument("--note", default=None, help="Live status note shown to the user")
    sp.add_argument("--markdown", action="store_true", help="Print human-readable progress snapshot")

    spk = sub.add_parser("spike", help="Manage an isolated throwaway Git worktree/branch for living UI vertical-slice examples")
    spk.add_argument("--id", default=None, dest="run_id", help="Run ID (defaults to latest active run)")
    ssub = spk.add_subparsers(dest="spike_cmd", required=True)
    ssp = ssub.add_parser("init", help="Create throwaway worktree & branch without touching the main checkout")
    ssp.add_argument("--sections", default=None, help="Comma-separated representative sections/instruments to spike")
    ssp.add_argument("--branch", default=None, help="Custom branch name (defaults to ui/spike-RUN_ID)")
    ssp.add_argument("--no-sync-dirty", action="store_true", help="Skip syncing uncommitted local files into the throwaway worktree")
    ssp = ssub.add_parser("status", help="Inspect throwaway worktree path, branch and commits")
    ssp.add_argument("--markdown", action="store_true")
    ssub.add_parser("drop", help="Remove throwaway worktree and delete its temporary branch")

    wp = sub.add_parser("wp", help="List, add, claim and complete cherry-pickable Work Packages across Tracks A/B/C")
    wp.add_argument("--id", default=None, dest="run_id", help="Run ID (defaults to latest active run)")
    wsub = wp.add_subparsers(dest="wp_cmd", required=True)
    wsp = wsub.add_parser("list", help="List work packages filtered by track or state")
    wsp.add_argument("--track", default=None, choices=list(TRACKS))
    wsp.add_argument("--state", default="all", choices=["open", "claimed", "done", "skipped", "all"])
    wsp.add_argument("--markdown", action="store_true")
    wsp = wsub.add_parser("add", help="Create a cherry-pickable work package and optionally link UI-* issues")
    wsp.add_argument("--title", required=True)
    wsp.add_argument("--track", default="surgical", choices=list(TRACKS))
    wsp.add_argument("--summary", default="")
    wsp.add_argument("--depends-on", default="")
    wsp.add_argument("--issues", default=None, help="Comma-separated UI-* issue IDs included in this work package")
    wsp = wsub.add_parser("claim", help="Claim a work package before executing it on a branch")
    wsp.add_argument("--wp", required=True, dest="wp_id")
    wsp.add_argument("--owner", required=True)
    wsp = wsub.add_parser("done", help="Mark a work package done with its Git commit SHA and verification note")
    wsp.add_argument("--wp", required=True, dest="wp_id")
    wsp.add_argument("--owner", required=True)
    wsp.add_argument("--token", default=None)
    wsp.add_argument("--commit", default="", dest="commit_sha")
    wsp.add_argument("--note", required=True)
    wsp = wsub.add_parser("skip", help="Skip a work package the user chose not to adopt")
    wsp.add_argument("--wp", required=True, dest="wp_id")
    wsp.add_argument("--owner", required=True)
    wsp.add_argument("--token", default=None)
    wsp.add_argument("--note", required=True)

    rb = sub.add_parser("rebuild", help="Drive an exhaustive site-wide rebuild checklist seeded from discover + sitemap")
    rb.add_argument("--id", default=None, dest="run_id", help="Run ID (defaults to latest active run or inbox)")
    rsub = rb.add_subparsers(dest="rebuild_cmd", required=True)
    rsp = rsub.add_parser("init", help="Populate checklist with every discovered route, page, DOM view, rail, drawer and modal")
    rsp.add_argument("--paths", default=None, help="Comma-separated relative file or directory filters")
    rsp.add_argument("--example-items", default=None, help="Comma-separated item IDs chosen for Gate 2 example pages")
    rsp.add_argument("--exclude", action="append", default=[])
    rsp = rsub.add_parser("list", help="List checklist surfaces/views by state, phase (example|full) or WP")
    rsp.add_argument("--state", default="all", choices=["pending", "claimed", "verified", "all"])
    rsp.add_argument("--phase", default="all", choices=["example", "full", "all"])
    rsp.add_argument("--wp", default=None, dest="wp_id")
    rsp.add_argument("--markdown", action="store_true")
    rsp = rsub.add_parser("assign", help="Assign checklist items to a Work Package or promote to Gate 2 example phase")
    rsp.add_argument("--items", required=True, help="Comma-separated checklist item IDs")
    rsp.add_argument("--wp", default=None, dest="wp_id")
    rsp.add_argument("--phase", default=None, choices=["example", "full"])
    rsp = rsub.add_parser("claim", help="Claim pending checklist items before rebuilding them")
    rsp.add_argument("--owner", required=True)
    rsp.add_argument("--item", default=None, dest="item_id")
    rsp.add_argument("--wp", default=None, dest="wp_id")
    rsp.add_argument("--phase", default=None, choices=["example", "full"])
    rsp.add_argument("--limit", type=int, default=5)
    rsp = rsub.add_parser("verify", help="Verify a surface as rebuilt, consolidated (--into) or retired with 5-state/viewport proof")
    rsp.add_argument("--item", required=True, dest="item_id")
    rsp.add_argument("--owner", required=True)
    rsp.add_argument("--token", default=None)
    rsp.add_argument("--disposition", required=True, choices=["rebuilt", "consolidated", "retired"])
    rsp.add_argument("--into", default=None, dest="consolidated_into", help="Destination surface ID when consolidated")
    rsp.add_argument("--states", default=None, help="Comma-separated verified states: empty,loading,ideal,overflow,error")
    rsp.add_argument("--viewports", default=None, help="Comma-separated verified sizes, e.g. 960x800,1280x800")
    rsp.add_argument("--themes", default=None, help="Comma-separated verified themes, e.g. system,light,dark")
    rsp.add_argument("--commit", default="", dest="commit_sha")
    rsp.add_argument("--note", required=True, help="Capabilities preserved and live evidence")
    rsp = rsub.add_parser("progress", help="Print live rebuild completion summary across example and full-site phases")
    rsp.add_argument("--markdown", action="store_true")
    rsp = rsub.add_parser("check", help="Exit 0 only when every example (--phase example) or site surface is verified")
    rsp.add_argument("--phase", default="all", choices=["example", "all"])
    rsp.add_argument("--markdown", action="store_true")

    sp = sub.add_parser("collect", help="Ingest worker findings and work packages into issues.sqlite")
    sp.add_argument("--id", required=True, dest="run_id")

    sp = sub.add_parser("report", help="Write ranked 3-track Markdown review & action plan under .ui-review/runs/")
    sp.add_argument("--id", required=True, dest="run_id")

    sp = sub.add_parser("record", help="Save completed coverage record under .ui-review/runs/ and update index")
    sp.add_argument("--id", required=True, dest="run_id")

    sp = sub.add_parser("history", help="List recorded UI reviews and active resumable work plans")
    sp.add_argument("--markdown", action="store_true")

    sp = sub.add_parser("diff", help="Show surfaces added or modified since a recorded review")
    sp.add_argument("--id", default=None, dest="run_id")
    sp.add_argument("--markdown", action="store_true")

    issues = sub.add_parser("issues", help="Triage, claim and close UI findings by track or work package in SQLite")
    issues.add_argument("--id", default=None, dest="run_id", help="Run ID (defaults to latest active run or inbox)")
    isub = issues.add_subparsers(dest="issues_cmd", required=True)

    isp = isub.add_parser("stats", help="Show counts by state, severity, track and design vs. build")
    isp.add_argument("--markdown", action="store_true")

    isp = isub.add_parser("list", help="List issues filtered by state, severity, kind, track, WP or surface")
    isp.add_argument("--state", default="open", choices=["open", "claimed", "fixed", "dismissed", "deferred", "merged", "all"])
    isp.add_argument("--severity", default=None, choices=["critical", "high", "medium", "low"])
    isp.add_argument("--kind", default=None, choices=["design", "build"])
    isp.add_argument("--track", default=None, choices=list(TRACKS))
    isp.add_argument("--wp", default=None, dest="wp_id")
    isp.add_argument("--surface", default=None)
    isp.add_argument("--owner", default=None)
    isp.add_argument("--limit", type=int, default=25)
    isp.add_argument("--markdown", action="store_true")

    isp = isub.add_parser("show", help="Show full detail and audit trail for one issue")
    isp.add_argument("--issue", required=True)

    isp = isub.add_parser("add", help="Add an issue to a run queue or the standalone inbox")
    isp.add_argument("--title", required=True)
    isp.add_argument("--surface", default="general")
    isp.add_argument("--severity", default="medium", choices=["critical", "high", "medium", "low"])
    isp.add_argument("--kind", default="build", choices=["design", "build"])
    isp.add_argument("--track", default=None, choices=list(TRACKS))
    isp.add_argument("--wp", default=None, dest="wp_id")
    isp.add_argument("--impact", default="")
    isp.add_argument("--evidence", default="")
    isp.add_argument("--method", default="seen", choices=["measured", "seen", "code", "judged"])
    isp.add_argument("--cause", default="")
    isp.add_argument("--fix", default="")
    isp.add_argument("--owner", default="manual")

    isp = isub.add_parser("claim", help="Claim open issues (optionally scoped to one --track or --wp)")
    isp.add_argument("--owner", required=True)
    isp.add_argument("--issue", default=None, help="Specific issue ID (omit to claim highest-severity open issue)")
    isp.add_argument("--track", default=None, choices=list(TRACKS))
    isp.add_argument("--wp", default=None, dest="wp_id")
    isp.add_argument("--minutes", type=int, default=30)
    isp.add_argument("--limit", type=int, default=1)

    isp = isub.add_parser("fix", help="Close a claimed issue with root-cause and verification evidence")
    isp.add_argument("--issue", required=True)
    isp.add_argument("--owner", required=True)
    isp.add_argument("--token", default=None, help="Claim token (optional when --owner holds the active claim)")
    isp.add_argument("--note", required=True, help="What changed and how it was verified (probe/screenshot/CLI)")

    isp = isub.add_parser("duplicate", help="Merge a claimed secondary issue into a primary issue")
    isp.add_argument("--issue", required=True)
    isp.add_argument("--of", required=True, dest="target_id")
    isp.add_argument("--owner", required=True)
    isp.add_argument("--token", default=None, help="Claim token (optional when --owner holds the active claim)")
    isp.add_argument("--note", required=True)

    isp = isub.add_parser("resolve", help="Dismiss or defer a claimed issue with a reason")
    isp.add_argument("--issue", required=True)
    isp.add_argument("--decision", required=True, choices=["dismissed", "deferred"])
    isp.add_argument("--owner", required=True)
    isp.add_argument("--token", default=None, help="Claim token (optional when --owner holds the active claim)")
    isp.add_argument("--note", required=True)

    isp = isub.add_parser("release", help="Release an unfinished claim back to open")
    isp.add_argument("--issue", required=True)
    isp.add_argument("--owner", required=True)
    isp.add_argument("--token", default=None, help="Claim token (optional when --owner holds the active claim)")

    isp = isub.add_parser("reopen", help="Reopen a closed or dismissed issue")
    isp.add_argument("--issue", required=True)
    isp.add_argument("--owner", required=True)
    isp.add_argument("--note", required=True)

    isp = isub.add_parser("check", help="Exit 0 when selected run, --track or --wp has no open/claimed/deferred issues")
    isp.add_argument("--track", default=None, choices=list(TRACKS))
    isp.add_argument("--wp", default=None, dest="wp_id")
    isp.add_argument("--markdown", action="store_true")
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    root = repo_root(args.root)

    try:
        if args.cmd == "discover":
            res = discover_repository(root, extra_ignores=args.exclude, max_per_flow=args.max_per_flow, paths_filter=_csv(args.paths))
            _emit(res, _md_discover(res) if args.markdown else None)
        elif args.cmd == "sitemap":
            res = build_sitemap(root, paths_filter=_csv(args.paths), extra_ignores=args.exclude)
            md = format_sitemap_markdown(res)
            if args.write:
                out_path = root / "docs" / "ui" / "sitemap.md"
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(md)
                res["written_to"] = str(out_path)
            _emit(res, md if args.markdown else None)
        elif args.cmd == "tokens":
            res = audit_tokens(root, paths_filter=_csv(args.paths))
            _emit(res, format_tokens_markdown(res) if args.markdown else None)
            return 1 if res["contrast_failures"] else 0
        elif args.cmd == "anatomy-js":
            sys.stdout.write(ANATOMY_EVAL_JS.strip() + "\n")
        elif args.cmd == "dossier":
            if args.dossier_cmd == "init":
                _emit(init_dossier(root, paths_filter=_csv(args.paths), overwrite=args.overwrite))
            elif args.dossier_cmd == "check":
                res = check_dossier(root, up_to=args.up_to)
                md = None
                if args.markdown:
                    status_line = "PASS" if res["ok"] else f"FAIL ({len(res['problems'])} issue(s))"
                    md_lines = [
                        f"# UI Dossier Check (stages 1..{res['checked_up_to_stage']}): **{status_line}**",
                        "",
                        f"- Counts: `{res['counts']}`",
                    ]
                    for prob in res["problems"]:
                        md_lines.append(f"- **Problem:** {prob}")
                    md = "\n".join(md_lines)
                _emit(res, md)
                return 0 if res["ok"] else 1
        elif args.cmd == "preview":
            res = build_preview(root, scope=args.scope, flows_filter=_csv(args.flows), surfaces_filter=_csv(args.surfaces), extra_ignores=args.exclude, paths_filter=_csv(args.paths))
            _emit(res, _md_preview(res) if args.markdown else None)
        elif args.cmd == "probe":
            res = run_probe(root, base_url=args.url, cli_cmd=args.cli, surfaces_filter=_csv(args.surfaces), themes=_csv(args.themes) or ["light", "dark"], out_dir=args.out, paths_filter=_csv(args.paths))
            md = Path(res["out"], "summary.md").read_text() if args.markdown else None
            _emit(res, md)
        elif args.cmd == "plan":
            res = create_plan(
                root,
                depth=args.depth,
                scope=args.scope,
                flows_filter=_csv(args.flows),
                surfaces_filter=_csv(args.surfaces),
                max_workers=args.max_workers,
                probe_dir=args.probe_dir,
                note=args.note,
                extra_ignores=args.exclude,
                paths_filter=_csv(args.paths),
            )
            _emit(res)
        elif args.cmd == "workers":
            res = manage_workers(
                root,
                run_id=args.run_id,
                limit=args.limit,
                start_assignment=args.start_assignment,
                finish_assignment=args.finish_assignment,
                failed=args.failed,
                note=args.note,
            )
            _emit(res)
            return 0 if res["ok"] else 1
        elif args.cmd == "progress":
            res = update_progress(root, run_id=args.run_id, phase=args.phase, note=args.note)
            md = res.pop("markdown", None)
            _emit(res, md if args.markdown else None)
        elif args.cmd == "spike":
            if args.spike_cmd == "init":
                res = spike_init(
                    root,
                    run_id=args.run_id,
                    sections=_csv(args.sections),
                    sync_dirty=not args.no_sync_dirty,
                    branch_name=args.branch,
                )
                _emit(res)
            elif args.spike_cmd == "status":
                res = spike_status(root, run_id=args.run_id)
                md = None
                if args.markdown:
                    md = (
                        f"# Spike Status (`{res.get('run_id', '-')}`): **{'ACTIVE' if res.get('active') else 'INACTIVE'}**\n\n"
                        + (
                            f"- **Branch:** `{res['branch']}`\n"
                            f"- **App path:** `{res['app_dir']}`\n"
                            f"- **Sections:** {', '.join(res.get('sections') or ['representative slice'])}\n"
                            f"- **Changed files:** {len(res.get('changed_files', []))}"
                            if res.get("active")
                            else "No active throwaway spike worktree."
                        )
                    )
                _emit(res, md)
            elif args.spike_cmd == "drop":
                _emit(spike_drop(root, run_id=args.run_id))
        elif args.cmd == "wp":
            if args.wp_cmd == "list":
                res = wp_list(root, run_id=args.run_id, track=args.track, state=args.state)
                _emit(res, _md_wp_list(res) if args.markdown else None)
            elif args.wp_cmd == "add":
                _emit(
                    wp_add(
                        root,
                        title=args.title,
                        track=args.track,
                        summary=args.summary,
                        depends_on=args.depends_on,
                        issue_ids=_csv(args.issues),
                        run_id=args.run_id,
                    )
                )
            elif args.wp_cmd == "claim":
                _emit(wp_transition(root, args.wp_id, "claim", owner=args.owner, run_id=args.run_id))
            elif args.wp_cmd in ("done", "skip"):
                _emit(
                    wp_transition(
                        root,
                        args.wp_id,
                        args.wp_cmd,
                        owner=args.owner,
                        token=args.token,
                        commit_sha=getattr(args, "commit_sha", ""),
                        note=args.note,
                        run_id=args.run_id,
                    )
                )
        elif args.cmd == "rebuild":
            rc = args.rebuild_cmd
            if rc == "init":
                _emit(
                    rebuild_init(
                        root,
                        run_id=args.run_id,
                        paths_filter=_csv(args.paths),
                        example_items=_csv(args.example_items),
                        extra_ignores=args.exclude,
                    )
                )
            elif rc == "list":
                res = rebuild_list(root, run_id=args.run_id, state=args.state, phase=args.phase, wp_id=args.wp_id)
                _emit(res, _md_rebuild_list(res) if args.markdown else None)
            elif rc == "assign":
                _emit(rebuild_assign(root, items=_csv(args.items) or [], wp_id=args.wp_id, phase=args.phase, run_id=args.run_id))
            elif rc == "claim":
                _emit(
                    rebuild_claim(
                        root,
                        owner=args.owner,
                        item_id=args.item_id,
                        wp_id=args.wp_id,
                        phase=args.phase,
                        limit=args.limit,
                        run_id=args.run_id,
                    )
                )
            elif rc == "verify":
                _emit(
                    rebuild_verify(
                        root,
                        item_id=args.item_id,
                        owner=args.owner,
                        disposition=args.disposition,
                        note=args.note,
                        token=args.token,
                        consolidated_into=args.consolidated_into,
                        states=_csv(args.states),
                        viewports=_csv(args.viewports),
                        themes=_csv(args.themes),
                        commit_sha=args.commit_sha,
                        run_id=args.run_id,
                    )
                )
            elif rc == "progress":
                res = rebuild_progress(root, run_id=args.run_id)
                md = res.pop("markdown", None)
                _emit(res, md if args.markdown else None)
            elif rc == "check":
                res = rebuild_check(root, run_id=args.run_id, phase=args.phase)
                md = None
                if args.markdown:
                    st = "PASS" if res["ok"] else f"FAIL ({len(res['problems'])} issue(s))"
                    lines = [
                        f"# Rebuild Gate Check (`{res['run_id']}`, phase `{res['phase']}`): **{st}**",
                        "",
                        f"- **Verified:** {res.get('verified_items', 0)}/{res.get('checked_items', 0)} item(s)",
                    ]
                    for prob in res["problems"]:
                        lines.append(f"- **Problem:** {prob}")
                    md = "\n".join(lines)
                _emit(res, md)
                return 0 if res["ok"] else 1
        elif args.cmd == "collect":
            _emit(collect_run(root, args.run_id))
        elif args.cmd == "report":
            _emit(write_report(root, args.run_id))
        elif args.cmd == "record":
            _emit(record_run(root, args.run_id))
        elif args.cmd == "history":
            res = history_summary(root)
            if args.markdown:
                idx = root / ".ui-review" / "README.md"
                _emit(res, idx.read_text() if idx.is_file() else "No recorded UI reviews yet.")
            else:
                _emit(res)
        elif args.cmd == "diff":
            res = diff_since_review(root, args.run_id)
            if args.markdown:
                md = (
                    f"# UI Diff vs `{res['baseline_run'] or 'none'}` (`{res['current_commit']}`)\n\n"
                    f"- **Shared shell/tokens changed:** {res['shared_shell_changed']}\n"
                    f"- **New surfaces ({len(res['new_surfaces'])}):** {', '.join(res['new_surfaces']) or 'none'}\n"
                    f"- **Changed surfaces ({len(res['changed_surfaces'])}):** {', '.join(res['changed_surfaces']) or 'none'}\n"
                    f"- **Unchanged covered ({len(res['unchanged_surfaces'])}):** {len(res['unchanged_surfaces'])}"
                )
                _emit(res, md)
            else:
                _emit(res)
        elif args.cmd == "issues":
            ic = args.issues_cmd
            if ic == "stats":
                res = issues_stats(root, args.run_id)
                md = (
                    f"**`{res['run_id']}`** — total: {res['total']}, states: {res['by_state']}, "
                    f"open severity: {res['open_by_severity']}, open tracks: {res['open_by_track']}"
                    if args.markdown
                    else None
                )
                _emit(res, md)
            elif ic == "list":
                res = issues_list(
                    root,
                    args.run_id,
                    state=args.state,
                    severity=args.severity,
                    kind=args.kind,
                    track=args.track,
                    wp_id=args.wp_id,
                    surface=args.surface,
                    owner=args.owner,
                    limit=args.limit,
                )
                _emit(res, _md_issues_list(res) if args.markdown else None)
            elif ic == "show":
                _emit(issues_show(root, args.issue, args.run_id))
            elif ic == "add":
                _emit(
                    issues_add(
                        root,
                        title=args.title,
                        surface=args.surface,
                        severity=args.severity,
                        kind=args.kind,
                        track=args.track,
                        wp_id=args.wp_id,
                        user_impact=args.impact,
                        evidence=args.evidence,
                        evidence_method=args.method,
                        root_cause=args.cause,
                        proposed_fix=args.fix,
                        owner=args.owner,
                        run_id=args.run_id,
                    )
                )
            elif ic == "claim":
                _emit(
                    issues_claim(
                        root,
                        owner=args.owner,
                        issue_id=args.issue,
                        track=args.track,
                        wp_id=args.wp_id,
                        minutes=args.minutes,
                        limit=args.limit,
                        run_id=args.run_id,
                    )
                )
            elif ic == "fix":
                _emit(issues_transition(root, args.issue, "fix", owner=args.owner, token=args.token, note=args.note, run_id=args.run_id))
            elif ic == "duplicate":
                _emit(issues_transition(root, args.issue, "duplicate", owner=args.owner, token=args.token, note=args.note, target_id=args.target_id, run_id=args.run_id))
            elif ic == "resolve":
                _emit(issues_transition(root, args.issue, args.decision, owner=args.owner, token=args.token, note=args.note, run_id=args.run_id))
            elif ic == "release":
                _emit(issues_transition(root, args.issue, "release", owner=args.owner, token=args.token, run_id=args.run_id))
            elif ic == "reopen":
                _emit(issues_transition(root, args.issue, "reopen", owner=args.owner, note=args.note, run_id=args.run_id))
            elif ic == "check":
                res = issues_check(root, args.run_id, track=args.track, wp_id=args.wp_id)
                md = None
                if args.markdown:
                    scope_bits = [f"`{res['run_id']}`"]
                    if res.get("track"):
                        scope_bits.append(f"track `{res['track']}`")
                    if res.get("wp_id"):
                        scope_bits.append(f"WP `{res['wp_id']}`")
                    st = "PASS" if res["ok"] else "FAIL"
                    md_lines = [
                        f"# Issues Check ({', '.join(scope_bits)}): **{st}**",
                        "",
                        f"- **Remaining:** `{res['remaining']}`",
                    ]
                    if res.get("missing_assignments"):
                        md_lines.append(f"- **Missing assignments:** {', '.join(f'`{a}`' for a in res['missing_assignments'])}")
                    md = "\n".join(md_lines)
                _emit(res, md)
                return 0 if res["ok"] else 1
    except UiError as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
