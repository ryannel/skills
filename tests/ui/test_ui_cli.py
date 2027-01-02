"""Integration and unit tests for workbench/ui/ui-review/scripts/ui.py."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
UI_CLI = ROOT / "workbench" / "ui" / "ui-review" / "scripts" / "ui.py"


def run_ui(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(UI_CLI), "--root", str(repo), *args],
        text=True,
        capture_output=True,
        check=False,
    )


def make_sample_app(tmp: str) -> Path:
    repo = Path(tmp) / "app"
    (repo / "app" / "orders" / "[id]").mkdir(parents=True)
    (repo / "app" / "settings").mkdir(parents=True)
    (repo / "components").mkdir(parents=True)
    (repo / "styles").mkdir(parents=True)
    (repo / "docs").mkdir(parents=True)

    (repo / "styles" / "tokens.css").write_text(":root { --surface: #111827; --accent: #2563eb; }\n")
    (repo / "styles" / "app.css").write_text(
        ".card { color: #ff00aa; z-index: 9999; outline: none; transition: opacity 150ms ease; resize: none; }\n"
    )
    (repo / "app" / "layout.tsx").write_text(
        'export default function Layout({ children }) { return <><header><nav><a href="/orders">Orders</a></nav></header><main>{children}</main></>; }\n'
    )
    (repo / "app" / "page.tsx").write_text(
        'export default function HomePage() { const selectedRowIds = []; return <div onClick={() => setOpen(1 > 0)}>'
        '<a href="/orders">Inspect Orders →</a>'
        '<a href="http://127.0.0.1:4173/inspector">External Inspector</a>'
        '<button id="toggleSidebarBtn">⚙ Sidebar</button>'
        '<button data-panel="filters">Edit Filters</button>'
        '<button data-panel="filters">Filters</button>'
        '<button>★</button>'
        '<button data-tip="Instant rich tooltip">✦</button>'
        '<span className="status-badge">⚠.62</span>'
        '<span className="status-badge" data-tip="Pose Match: 94% (target >= 85%)">⚠.94</span>'
        '<span className="mini-badge">Identity Locked</span>'
        '<span>order_sync_pending</span>'
        '<label>Quick search <input placeholder="Wrapped label is accessible" /></label>'
        '<img src="/hero.png" /></div>; }\n'
    )
    (repo / "app" / "orders" / "page.tsx").write_text(
        'export default function OrdersPage() { const data = fetch("/api/orders"); return <input placeholder="Filter orders" />; }\n'
    )
    (repo / "app" / "orders" / "[id]" / "page.tsx").write_text(
        'export default function OrderDetailPage() { const leftZoom = 1, leftPan = 0, rightZoom = 1, rightPan = 0; '
        'setInterval(() => { window.location.reload(); }, 2000); '
        'const mount = (el) => el.addEventListener("wheel", (e) => { st.zoom = st.zoom * 1.1; }); '
        'const flip = () => { document.documentElement.dataset.theme = "dark"; window.confirm("Archive order?"); }; '
        'return <section><div id="compareModal"><div id="compareModalBody">A</div></div><div className="diff-pane">B</div></section>; }\n'
    )
    (repo / "app" / "settings" / "page.tsx").write_text(
        "export default function SettingsPage() { return <section>Settings</section>; }\n"
    )
    (repo / "components" / "OrderInspectorDrawer.tsx").write_text(
        "export function OrderInspectorDrawer() { return <aside>Drawer</aside>; }\n"
    )
    (repo / "docs" / "ux-map.md").write_text(
        "### Orders — Inspector Drawer\n"
        "- **Shows:** order summary, line items\n"
        '- "Show full invoice" → `/orders/:id`\n'
    )
    return repo


class UiCliWorkflowTests(unittest.TestCase):
    def test_discover_and_preview_group_routes_overlays_and_ux_map(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_sample_app(tmp)
            proc = run_ui(repo, "discover")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            disc = json.loads(proc.stdout)
            ids = {s["id"] for s in disc["surfaces"]}
            self.assertIn("route:/", ids)
            self.assertIn("route:/orders", ids)
            self.assertIn("route:/orders/[id]", ids)
            self.assertIn("route:/settings", ids)
            self.assertIn("overlay:orderinspectordrawer", ids)
            self.assertIn("map:orders-inspector-drawer", ids)
            self.assertIn("app/layout.tsx", disc["shared_shells"])
            self.assertIn("styles/tokens.css", disc["token_files"])

            prev = run_ui(repo, "preview", "--markdown")
            self.assertEqual(prev.returncode, 0, prev.stderr)
            self.assertIn("| `probe` |", prev.stdout)
            self.assertIn("| `quick` |", prev.stdout)

            scoped = json.loads(run_ui(repo, "discover", "--paths", "app/settings").stdout)
            self.assertEqual([s["id"] for s in scoped["surfaces"] if s["kind"] == "route"], ["route:/settings"])

    def test_static_and_cli_probes_catch_real_hazards_and_ui_py_passes_its_own_cli_probe(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_sample_app(tmp)
            bad_cli = repo / "bad_cli.py"
            bad_cli.write_text(
                "import sys\n"
                "if '--help' in sys.argv:\n"
                "    print('\\x1b[31mColored help ignoring NO_COLOR\\x1b[0m')\n"
                "    sys.exit(0)\n"
                "print('Unknown option error on stdout instead of stderr')\n"
                "sys.exit(0)\n"
            )

            probe_proc = run_ui(repo, "probe", "--cli", f"{sys.executable} {bad_cli}")
            self.assertEqual(probe_proc.returncode, 0, probe_proc.stderr)
            data = json.loads(probe_proc.stdout)
            static_rules = {item["rule"] for item in data["static"]["leads"]}
            self.assertTrue(
                {
                    "hardcoded-color",
                    "z-index-sprawl",
                    "focus-ring-removed",
                    "non-semantic-click",
                    "missing-img-alt",
                    "placeholder-only-input",
                    "incomplete-ui-states",
                    "missing-reduced-motion",
                    "unresizable-textarea",
                    "multiselect-missing-shift-range",
                    "hardcoded-local-url",
                    "gear-icon-panel-toggle",
                    "unexplained-icon-button",
                    "unexplained-cryptic-badge",
                    "leaked-implementation-token",
                    "redundant-nav-button",
                    "duplicate-action-trigger",
                    "fragmented-functional-clones",
                    "binary-theme-without-system",
                    "blocking-native-dialog",
                    "wheel-hijacks-trackpad-pan",
                    "unguarded-auto-reload",
                    "hardcoded-state-claim-badge",
                }.issubset(static_rules),
                static_rules,
            )
            # Wrapped <label><input placeholder=... /></label> in app/page.tsx must not false-positive
            placeholder_files = [i["file"] for i in data["static"]["leads"] if i["rule"] == "placeholder-only-input"]
            self.assertEqual(placeholder_files, ["app/orders/page.tsx"])
            # data-tip buttons/badges must not false-positive as unexplained signs, and nested compareModalBody must collapse into compareModal
            icon_leads = [i["detail"] for i in data["static"]["leads"] if i["rule"] == "unexplained-icon-button"]
            self.assertEqual(len(icon_leads), 1)
            self.assertIn("★", icon_leads[0])
            badge_leads = [i["detail"] for i in data["static"]["leads"] if i["rule"] == "unexplained-cryptic-badge"]
            self.assertEqual(len(badge_leads), 1)
            self.assertIn(".62", badge_leads[0])
            clone_leads = [i["detail"] for i in data["static"]["leads"] if i["rule"] == "fragmented-functional-clones" and "comparison widgets" in i["detail"]]
            self.assertEqual(len(clone_leads), 1)
            self.assertIn("2 separate comparison widgets", clone_leads[0])

            cli_rules = {item["rule"] for item in data["cli"]["leads"]}
            self.assertIn("cli-no-color-ignored", cli_rules)
            self.assertIn("cli-bad-flag-zero-exit", cli_rules)
            self.assertIn("cli-error-on-stdout", cli_rules)

            # anatomy-js must include flex-column scroll-crush and data-tip checks
            anat = run_ui(repo, "anatomy-js")
            self.assertEqual(anat.returncode, 0, anat.stderr)
            self.assertIn("flex-column-scroll-crush", anat.stdout)
            self.assertIn("data-tip", anat.stdout)

            # ui.py itself must pass its own CLI UX probe with zero leads
            self_probe = run_ui(repo, "probe", "--cli", f"{sys.executable} {UI_CLI}")
            self.assertEqual(self_probe.returncode, 0, self_probe.stderr)
            self_cli = json.loads(self_probe.stdout)["cli"]
            self.assertEqual(self_cli["status"], "ok")
            self.assertEqual(self_cli["leads"], [])

    def test_plan_collect_issue_closing_record_and_incremental_diff(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_sample_app(tmp)

            capped = run_ui(repo, "plan", "--depth", "full", "--max-workers", "2")
            self.assertEqual(capped.returncode, 2)
            self.assertIn("--max-workers", capped.stderr)

            plan_proc = run_ui(repo, "plan", "--depth", "quick", "--scope", "all")
            self.assertEqual(plan_proc.returncode, 0, plan_proc.stderr)
            plan = json.loads(plan_proc.stdout)
            run_id = plan["run_id"]
            self.assertGreaterEqual(len(plan["assignments"]), 2)
            lead_brief_text = Path(plan["assignments"][0]["brief"]).read_text()
            self.assertIn("Four-pillar review order", lead_brief_text)
            self.assertIn("CW1..CW4", lead_brief_text)
            self.assertIn("four-part sign contract", lead_brief_text)
            flow_brief_text = Path(plan["assignments"][1]["brief"]).read_text()
            self.assertIn("Cold Cognitive Walkthrough", flow_brief_text)
            self.assertIn("Self-decoding signs", flow_brief_text)

            chk_early = run_ui(repo, "issues", "--id", run_id, "check")
            self.assertEqual(chk_early.returncode, 1)

            for idx, item in enumerate(plan["assignments"]):
                payload = {
                    "assignment": item["id"],
                    "verdict": "Solid order flow held back by missing states and drawer selection loss.",
                    "bar": ["1-click order peek without losing table scroll position"],
                    "preserve": ["Fast keyboard table navigation"],
                    "human_questions": ["Try filtering 500 orders on mobile"],
                    "covered_surfaces": item["surfaces"],
                    "limits": "Offline fixture",
                    "findings": [
                        {
                            "title": f"Problem {idx + 1}: drawer hides active row highlight",
                            "severity": "high" if idx == 0 else "medium",
                            "kind": "design" if idx == 0 else "build",
                            "surface": item["surfaces"][0],
                            "user_impact": "User loses track of which order is open",
                            "evidence": "screenshots/orders-light-desktop.png",
                            "evidence_method": "seen",
                            "root_cause": "components/OrderInspectorDrawer.tsx",
                            "proposed_fix": "Keep selected row highlighted via shared selection state",
                        }
                    ],
                }
                Path(item["findings_file"]).write_text(json.dumps(payload))

            col = json.loads(run_ui(repo, "collect", "--id", run_id).stdout)
            self.assertEqual(col["missing_assignments"], [])
            self.assertEqual(col["uncovered_surfaces"], [])
            self.assertEqual(col["total_issues"], len(plan["assignments"]))

            claim1 = json.loads(run_ui(repo, "issues", "--id", run_id, "claim", "--owner", "fixer").stdout)
            first = claim1["claimed"][0]
            self.assertEqual(first["id"], "UI-1")

            fix1 = run_ui(
                repo, "issues", "--id", run_id, "fix",
                "--issue", "UI-1", "--owner", "fixer", "--token", first["token"],
                "--note", "Persisted activeOrderId highlight in Orders table and verified Light/Dark",
            )
            self.assertEqual(fix1.returncode, 0, fix1.stderr)

            remaining = json.loads(run_ui(repo, "issues", "--id", run_id, "list", "--state", "open").stdout)["issues"]
            for rem in remaining:
                c = json.loads(run_ui(repo, "issues", "--id", run_id, "claim", "--owner", "fixer", "--issue", rem["id"]).stdout)["claimed"][0]
                dup = run_ui(
                    repo, "issues", "--id", run_id, "duplicate",
                    "--issue", rem["id"], "--of", "UI-1", "--owner", "fixer", "--token", c["token"],
                    "--note", "Same selection highlight root cause",
                )
                self.assertEqual(dup.returncode, 0, dup.stderr)

            chk_done = run_ui(repo, "issues", "--id", run_id, "check")
            self.assertEqual(chk_done.returncode, 0, chk_done.stdout)

            rep = json.loads(run_ui(repo, "report", "--id", run_id).stdout)
            self.assertTrue(Path(rep["report"]).is_file())
            rec = json.loads(run_ui(repo, "record", "--id", run_id).stdout)
            self.assertEqual(rec["covered_surfaces"], len(plan["selected_surfaces"]))

            diff0 = json.loads(run_ui(repo, "diff").stdout)
            self.assertEqual(diff0["changed_surfaces"], [])
            self.assertEqual(diff0["new_surfaces"], [])
            plan_none = json.loads(run_ui(repo, "plan", "--depth", "quick", "--scope", "outstanding").stdout)
            self.assertEqual(plan_none["status"], "nothing_to_review")

            (repo / "app" / "settings" / "page.tsx").write_text(
                "export default function SettingsPage() { return <section>Updated Settings</section>; }\n"
            )
            diff1 = json.loads(run_ui(repo, "diff").stdout)
            self.assertEqual(diff1["changed_surfaces"], ["route:/settings"])
            self.assertFalse(diff1["shared_shell_changed"])

            (repo / "app" / "layout.tsx").write_text(
                "export default function Layout({ children }) { return <div className='shell'>{children}</div>; }\n"
            )
            diff2 = json.loads(run_ui(repo, "diff").stdout)
            self.assertTrue(diff2["shared_shell_changed"])
            self.assertEqual(len(diff2["changed_surfaces"]), len(plan["selected_surfaces"]))

    def test_sitemap_modern_tokens_and_simplified_dossier_cross_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_sample_app(tmp)
            # Test 3-tier var(--...) resolution, Shadcn bare HSL tokens, .dark theme class, and rem typography
            (repo / "styles" / "tokens.css").write_text(
                ":root { --slate-950: #111214; --bg: var(--slate-950); --surface: #181a1e; --surface-2: #202329; "
                "--text: #f3f4f6; --text-soft: #d1d5db; --muted: #9ca3af; "
                "--cta: #e5a93c; --cta-ink: #171208; --accent: #5eead4; "
                "--background: 0 0% 100%; --foreground: 222.2 84% 4.9%; }\n"
                ".dark { --background: 222.2 84% 4.9%; --foreground: 210 40% 98%; }\n"
                ".num { font-variant-numeric: tabular-nums; font-size: 0.875rem; }\n"
                "button:focus-visible { outline: 2px solid var(--accent); }\n"
            )
            (repo / "styles" / "app.css").write_text(".card { padding: 12px; }\n")

            sm = run_ui(repo, "sitemap", "--write", "--markdown")
            self.assertEqual(sm.returncode, 0, sm.stderr)
            self.assertTrue((repo / "docs" / "ui" / "sitemap.md").is_file())
            self.assertIn("```mermaid", sm.stdout)
            self.assertIn("OrdersPage", sm.stdout)

            tok = run_ui(repo, "tokens")
            self.assertEqual(tok.returncode, 0, tok.stdout + tok.stderr)
            tok_data = json.loads(tok.stdout)
            self.assertEqual(tok_data["contrast_failures"], [])
            self.assertIn("dark", tok_data["themes"])
            self.assertTrue(tok_data["typography"]["has_tabular_nums"])
            self.assertIn(14.0, tok_data["typography"]["distinct_px_sizes"])

            # Unedited `dossier init` must FAIL check because TODO placeholders remain
            init_res = run_ui(repo, "dossier", "init")
            self.assertEqual(init_res.returncode, 0, init_res.stderr)
            chk_unedited = run_ui(repo, "dossier", "check", "--up-to", "1")
            self.assertEqual(chk_unedited.returncode, 1)
            self.assertIn("TODO", chk_unedited.stdout)

            # Fill TODOs across 01..03, including prose mentions ("M2 Max", "S3 bucket", "P95") that must not create phantom IDs
            p1 = repo / "docs" / "ui" / "01-intent-and-tasks.md"
            p2 = repo / "docs" / "ui" / "02-architecture-and-system.md"
            p3 = repo / "docs" / "ui" / "03-verification.md"
            p1.write_text(
                p1.read_text().replace("TODO:", "Verified on M2 Max with S3 bucket and P95 telemetry:")
                .replace("TODO ", "Completed ")
            )
            p2.write_text(p2.read_text().replace("TODO:", "Designed:").replace("TODO ", "Designed "))
            p3.write_text(p3.read_text().replace("TODO:", "Measured:").replace("TODO ", "Measured "))

            chk2 = run_ui(repo, "dossier", "check", "--up-to", "2")
            self.assertEqual(chk2.returncode, 0, chk2.stdout)
            chk3_pending = run_ui(repo, "dossier", "check", "--up-to", "3")
            self.assertEqual(chk3_pending.returncode, 1)
            self.assertIn("PENDING", chk3_pending.stdout)

            # Dropping T2 from Stage 2 or P1 from Stage 3 is caught deterministically
            p2_orig = p2.read_text()
            p2.write_text(p2_orig.replace("`T2`", "`TASK_DROPPED`"))
            chk_missing_t2 = run_ui(repo, "dossier", "check", "--up-to", "2")
            self.assertEqual(chk_missing_t2.returncode, 1)
            self.assertIn("T2", chk_missing_t2.stdout)
            p2.write_text(p2_orig)

            p3.write_text(p3.read_text().replace("`PENDING`", "`PASS`"))
            p3_pass = p3.read_text()
            p3.write_text(p3_pass.replace("`P1`", "`MOD_DROPPED`"))
            chk_missing_p1 = run_ui(repo, "dossier", "check", "--up-to", "3")
            self.assertEqual(chk_missing_p1.returncode, 1)
            self.assertIn("P1", chk_missing_p1.stdout)

            p3.write_text(p3_pass)
            chk3_ok = run_ui(repo, "dossier", "check", "--up-to", "3")
            self.assertEqual(chk3_ok.returncode, 0, chk3_ok.stdout)

    def test_four_gate_workflow_pause_resume_tracks_throwaway_spike_and_rebuild_checklist(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_sample_app(tmp)
            # Initialize a real Git repo with an uncommitted dirty backend file to test --sync-dirty worktrees
            subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
            subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "initial"], check=True)
            (repo / "local_dirty_helper.py").write_text("DIRTY_OK = True\n")

            # Gate 1: Plan + pausable/resumable workers + live progress + 3-track work packages
            plan = json.loads(run_ui(repo, "plan", "--depth", "quick", "--scope", "all").stdout)
            run_id = plan["run_id"]
            a0 = plan["assignments"][0]
            a1 = plan["assignments"][1]

            # Pause via --limit 0 blocks new starts cleanly
            pause_res = json.loads(run_ui(repo, "workers", "--id", run_id, "--limit", "0").stdout)
            self.assertTrue(pause_res["paused"])
            blocked_start = run_ui(repo, "workers", "--id", run_id, "--start", a0["id"])
            self.assertEqual(blocked_start.returncode, 1)
            self.assertEqual(json.loads(blocked_start.stdout)["status"], "paused")

            # Resume via --limit 2, complete first assignment, inspect live progress snapshot
            run_ui(repo, "workers", "--id", run_id, "--limit", "2")
            started = json.loads(run_ui(repo, "workers", "--id", run_id, "--start", a0["id"]).stdout)
            self.assertEqual(started["status"], "started")

            Path(a0["findings_file"]).write_text(
                json.dumps({
                    "assignment": a0["id"],
                    "verdict": "Shell and comparison workflows need a structural rebuild.",
                    "rebuild_recommended": True,
                    "rebuild_reason": "Fragmented compare panes and cramped topbar cannot be fixed with CSS patches alone.",
                    "spike_sections": ["route:/", "route:/orders"],
                    "work_packages": [
                        {"id": "WP-1", "track": "surgical", "title": "Fix focus rings & labels", "summary": "Quick a11y fixes"},
                        {"id": "WP-2", "track": "rebuild", "title": "Rebuild shell & orders workspace", "summary": "Unified shell"},
                    ],
                    "covered_surfaces": a0["surfaces"],
                    "findings": [
                        {
                            "title": "Placeholder-only filter input",
                            "severity": "medium",
                            "kind": "build",
                            "track": "surgical",
                            "wp_id": "WP-1",
                            "surface": "route:/orders",
                            "evidence": "app/orders/page.tsx:1",
                            "evidence_method": "code",
                        },
                        {
                            "title": "Fragmented compare panes across detail view",
                            "severity": "high",
                            "kind": "design",
                            "track": "rebuild",
                            "wp_id": "WP-2",
                            "surface": "route:/orders/[id]",
                            "evidence": "app/orders/[id]/page.tsx:1",
                            "evidence_method": "code",
                        },
                    ],
                })
            )
            run_ui(repo, "workers", "--id", run_id, "--finish", a0["id"])
            prog_mid = run_ui(repo, "progress", "--id", run_id, "--phase", "auditing", "--markdown")
            self.assertEqual(prog_mid.returncode, 0, prog_mid.stderr)
            self.assertIn("1/", prog_mid.stdout)
            self.assertIn(a1["id"], prog_mid.stdout)

            # Finish remaining assignments and verify 3-track report & selective track check
            for rem_a in plan["assignments"][1:]:
                Path(rem_a["findings_file"]).write_text(
                    json.dumps({"assignment": rem_a["id"], "covered_surfaces": rem_a["surfaces"], "findings": []})
                )
                run_ui(repo, "workers", "--id", run_id, "--finish", rem_a["id"])

            rep = json.loads(run_ui(repo, "report", "--id", run_id).stdout)
            self.assertTrue(rep["rebuild_recommended"])
            self.assertEqual(rep["work_packages"], 2)
            self.assertTrue(Path(rep["html_report"]).is_file())
            rep_md = Path(rep["report"]).read_text()
            self.assertIn("Full Studio Rebuild", rep_md)
            self.assertIn("Option 1 — Quick Polish", rep_md)
            self.assertIn("Option 3 — Full Architectural & Design-System Rebuild", rep_md)

            # User can cherry-pick ONLY Track A (`--track surgical`) and verify Track A completion independently (with optional --token and --markdown)
            c_surg = json.loads(run_ui(repo, "issues", "--id", run_id, "claim", "--owner", "dev", "--track", "surgical").stdout)
            self.assertEqual(len(c_surg["claimed"]), 1)
            fix_surg = run_ui(
                repo, "issues", "--id", run_id, "fix",
                "--issue", c_surg["claimed"][0]["id"], "--owner", "dev",
                "--note", "Added explicit visible label",
            )
            self.assertEqual(fix_surg.returncode, 0, fix_surg.stderr)
            chk_surg_md = run_ui(repo, "issues", "--id", run_id, "check", "--track", "surgical", "--markdown")
            self.assertEqual(chk_surg_md.returncode, 0)
            self.assertIn("**PASS**", chk_surg_md.stdout)
            self.assertEqual(run_ui(repo, "issues", "--id", run_id, "check", "--track", "rebuild").returncode, 1)

            # Gate 2: Throwaway-branch spike worktree leaves main checkout untouched, syncs dirty local file, and safely unlinks symlinks on drop
            ext_shared = Path(tmp) / "shared_runtime_data"
            ext_shared.mkdir()
            (ext_shared / "keep.txt").write_text("must survive spike drop\n")
            spk = json.loads(run_ui(repo, "spike", "--id", run_id, "init", "--sections", "route:/,route:/orders").stdout)
            self.assertTrue(spk["active"])
            wt_app = Path(spk["app_dir"])
            (wt_app / "linked_data").symlink_to(ext_shared)
            self.assertTrue((wt_app / "local_dirty_helper.py").is_file())
            (wt_app / "app" / "page.tsx").write_text("export default function HomePage() { return <main>Spiked</main>; }\n")
            self.assertNotIn("Spiked", (repo / "app" / "page.tsx").read_text())

            # Gate 2 -> Gate 3-4: Exhaustive rebuild checklist seeded from discover + sitemap
            rb_init = json.loads(
                run_ui(repo, "rebuild", "--id", run_id, "init", "--example-items", "route:/,dom:OrdersPage").stdout
            )
            self.assertGreaterEqual(rb_init["total_items"], 10)
            self.assertEqual(rb_init["example_items"], 2)

            # Gate 2 check fails until BOTH example items are verified with all 5 states + >=2 viewports
            self.assertEqual(run_ui(repo, "rebuild", "--id", run_id, "check", "--phase", "example").returncode, 1)
            bad_verify = run_ui(
                repo, "rebuild", "--id", run_id, "verify",
                "--item", "route:/", "--owner", "builder", "--disposition", "rebuilt",
                "--states", "ideal", "--viewports", "1280x800", "--note", "Missing states and split-pane viewport",
            )
            self.assertEqual(bad_verify.returncode, 2)
            self.assertIn("missing required UI states", bad_verify.stderr)

            for ex_id in ("route:/", "dom:OrdersPage"):
                v_ok = run_ui(
                    repo, "rebuild", "--id", run_id, "verify",
                    "--item", ex_id, "--owner", "builder", "--disposition", "rebuilt",
                    "--states", "empty,loading,ideal,overflow,error",
                    "--viewports", "960x800,1280x800", "--themes", "system,light,dark",
                    "--commit", "abc1234", "--note", "Verified calm shell and 5 states live",
                )
                self.assertEqual(v_ok.returncode, 0, v_ok.stderr)

            # Gate 2 (`--phase example`) now PASSES while full site (`--phase all`) still FAILS because other views remain!
            self.assertEqual(run_ui(repo, "rebuild", "--id", run_id, "check", "--phase", "example").returncode, 0)
            chk_all_early = run_ui(repo, "rebuild", "--id", run_id, "check", "--phase", "all")
            self.assertEqual(chk_all_early.returncode, 1)

            # Consolidating into an unverified target is caught; verifying remaining items passes Gate 4 (`--phase all`)
            remaining_items = json.loads(run_ui(repo, "rebuild", "--id", run_id, "list", "--state", "pending").stdout)["items"]
            first_rem = remaining_items[0]["item_id"]
            second_rem = remaining_items[1]["item_id"]
            run_ui(
                repo, "rebuild", "--id", run_id, "verify",
                "--item", first_rem, "--owner", "builder", "--disposition", "consolidated",
                "--into", second_rem, "--note", "Merged drawer controls into target workspace",
            )
            # Target `second_rem` is still pending, so `--phase all` flags invalid consolidation target
            chk_bad_into = json.loads(run_ui(repo, "rebuild", "--id", run_id, "check", "--phase", "all").stdout)
            self.assertFalse(chk_bad_into["ok"])
            self.assertTrue(any("consolidated into" in p for p in chk_bad_into["problems"]), chk_bad_into)

            # Re-point consolidation to already-rebuilt `dom:OrdersPage` and verify all remaining items
            for it in json.loads(run_ui(repo, "rebuild", "--id", run_id, "list").stdout)["items"]:
                iid = it["item_id"]
                if iid in ("route:/", "dom:OrdersPage"):
                    continue
                v_rem = run_ui(
                    repo, "rebuild", "--id", run_id, "verify",
                    "--item", iid, "--owner", "builder", "--disposition", "consolidated",
                    "--into", "dom:OrdersPage", "--commit", "def5678",
                    "--note", "All baseline controls consolidated into unified Orders workspace",
                )
                self.assertEqual(v_rem.returncode, 0, v_rem.stderr)

            chk_all_done = run_ui(repo, "rebuild", "--id", run_id, "check", "--phase", "all")
            self.assertEqual(chk_all_done.returncode, 0, chk_all_done.stdout)

            # Cleanly drop throwaway spike branch & worktree without touching symlinked external directory contents
            dropped = json.loads(run_ui(repo, "spike", "--id", run_id, "drop").stdout)
            self.assertTrue(dropped["dropped"])
            self.assertFalse(wt_app.exists())
            self.assertTrue((ext_shared / "keep.txt").is_file())


if __name__ == "__main__":
    unittest.main()
