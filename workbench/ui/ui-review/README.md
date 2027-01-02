# UI review & rebuild CLI (`ui-review`)

Audit user interfaces across web, desktop, mobile, CLI/TUI, canvas/spatial, conversational/agentic and hardware displays—producing a 3-track remediation plan without modifying product files, spinning up living vertical-slice examples in isolated throwaway Git worktrees, and driving full-site rebuilds from an exhaustive surface/view checklist.

## Deterministic CLI (`scripts/ui.py`)

From anywhere inside the target repository (Python 3.11+, standard library only; optional Playwright when probing a live `--url`):

```sh
ui=/path/to/workbench/ui/ui-review/scripts/ui.py

# 1. Catalogue routes, DOM views, control-density hotspots, Mermaid site map & token contrast
python3 "$ui" sitemap --paths src,docs/ux-map.md --write --markdown
python3 "$ui" tokens --paths src --markdown
python3 "$ui" anatomy-js

# 2. Price, probe, plan & run a pausable/resumable review with live progress snapshots
python3 "$ui" preview --scope outstanding --paths src --markdown
python3 "$ui" probe --paths src --url http://localhost:3000 --themes light,dark --markdown
python3 "$ui" plan --depth quick --scope outstanding --paths src --max-workers 10
python3 "$ui" workers --id "$run" --limit 3
python3 "$ui" workers --id "$run" --start lead-overview
python3 "$ui" workers --id "$run" --finish lead-overview
python3 "$ui" progress --id "$run" --markdown
python3 "$ui" workers --id "$run" --limit 0     # pause cleanly; raise --limit to resume
python3 "$ui" collect --id "$run"
python3 "$ui" wp --id "$run" list --markdown
python3 "$ui" report --id "$run"
python3 "$ui" record --id "$run"

# 3. Gate 2: Spin up an isolated throwaway worktree/branch for living example pages
python3 "$ui" spike --id "$run" init --sections "route:/,dom:viewExplore"
python3 "$ui" spike --id "$run" status --markdown
python3 "$ui" spike --id "$run" drop            # discard cleanly if rejected

# 4. Gate 3-4: Exhaustive checklist-driven rebuild (zero forgotten pages, views or drawers)
python3 "$ui" dossier init --paths src
python3 "$ui" dossier check --up-to 2 --markdown
python3 "$ui" rebuild --id "$run" init --paths src --example-items "route:/,dom:viewExplore"
python3 "$ui" rebuild --id "$run" list --markdown
python3 "$ui" rebuild --id "$run" claim --phase example --owner builder
python3 "$ui" rebuild --id "$run" verify --item "route:/" --owner builder --disposition rebuilt \
  --states empty,loading,ideal,overflow,error --viewports 960x800,1280x800 --themes system,light,dark \
  --commit abc1234 --note "Rebuilt calm shell + overview; 0 contrast/probe issues"
python3 "$ui" rebuild --id "$run" check --phase example --markdown
python3 "$ui" rebuild --id "$run" progress --markdown
python3 "$ui" rebuild --id "$run" check --phase all --markdown
```
