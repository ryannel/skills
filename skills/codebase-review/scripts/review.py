#!/usr/bin/env python3
"""Review a codebase and work through findings.

  review.py history --markdown    locate reviews and scans in this checkout
  review.py diff --id RUN         compare a review with HEAD
  review.py issues --help         open SQLite, add, claim, fix or merge issues
  review.py status                inspect review coverage and outstanding work
  review.py preview --markdown    compare review depths before planning

  review.py scan      measure the repository without agents: the health of its code, its hotspots, structure, names, tests,
                      checks and how they have been going, documents, agent setup, working files and libraries, and how
                      easily a newcomer finds things
  review.py change    for a branch or a range of commits, the files that usually change with these ones and are missing

Run it from anywhere inside the repository. The scan reads committed code and writes
summary.md, picture.html, measurements.json, leads.json and broken-rules.json under .codebase-review/work/scan/<timestamp>-<commit>/, which
git ignores, and prints JSON that says what they hold. Python 3.11+, standard library only. The size, complexity and
copy measurements use two small tools that uvx downloads the first time, at fixed versions: lizard and jscpd.

Examples:
  python3 review.py scan
  python3 review.py scan --check "ruff check --output-format=concise" --check "cargo clippy --workspace"
  python3 review.py scan --only code,copies,structure,shape,checks,health      a quick look at the code alone
  python3 review.py scan --only docs,agent_setup,sessions --personal
  python3 review.py change                       this branch, from where it left the main one
  python3 review.py change --base v2.1 --commit v2.2
"""

import argparse
import datetime
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import review_state  # noqa: E402
from review import partners  # noqa: E402
from review.repo import Fail, Repo  # noqa: E402
from review.scan import STEPS, scan  # noqa: E402
from review.step import Options  # noqa: E402

RELAY = Path(__file__).resolve().parents[2] / "agent-relay" / "scripts" / "relay.py"
WORK = Path(".codebase-review") / "work"


def names(value: str) -> list[str]:
    wanted = [v.strip() for v in value.split(",") if v.strip()]
    if unknown := [w for w in wanted if w not in STEPS]:
        raise argparse.ArgumentTypeError(f"{', '.join(unknown)}: not a step; the steps are {', '.join(STEPS)}")
    return wanted


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="review.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = p.add_subparsers(dest="command", required=True)
    s = commands.add_parser("scan", help="measure the repository without agents")
    s.add_argument("--repo", default=".", help="a folder inside the repository (default: here)")
    s.add_argument("--commit", default="HEAD", help="the commit to read (default: HEAD)")
    s.add_argument("--exclude", action="append", default=[], help="omit a path or glob, as in preview (repeatable)")
    s.add_argument("--include-patch", action="append", default=[], help="exact vendor patch to include (repeatable)")
    s.add_argument("--out", type=Path, help="where to write the results (default: .codebase-review/work/scan)")
    s.add_argument("--only", type=names, metavar="STEPS", help=f"run only these steps: {', '.join(STEPS)}")
    s.add_argument("--skip", type=names, metavar="STEPS", default=[], help="leave these steps out")
    s.add_argument("--check", action="append", default=[], metavar="COMMAND",
                   help="one of the project's own checks, run in your checkout; its reports are kept (repeatable)")
    s.add_argument("--personal", action="store_true",
                   help="also read this project's Claude Code memories, and the sessions Claude Code and Codex recorded; "
                        "both are outside the repository, and only counts and file names are kept")
    s.add_argument("--no-network", action="store_true", help="look nothing up and download nothing")
    s.add_argument("--navigation", type=int, default=60, metavar="COMMITS",
                   help="past commits the navigation trial asks a cheap model about; 0 switches it off (default: 60)")
    c = commands.add_parser("change", help="what a change leaves out")
    c.add_argument("--repo", default=".", help="a folder inside the repository (default: here)")
    c.add_argument("--base", help="what the change starts from (default: where it left the main branch)")
    c.add_argument("--commit", default="HEAD", help="the last commit of the change (default: HEAD)")
    review_state.add_commands(commands)
    return p


def run_change(args) -> dict:
    after = Repo(args.repo, args.commit)
    before = Repo(args.repo, after.git("merge-base", args.base or after.main_branch(), after.commit).strip())
    if before.commit == after.commit:
        raise Fail("there is no change: both ends are the same commit; name where it starts with --base")
    changed = set(filter(None, after.git("diff", "--name-only", "--no-renames", "-z", before.commit, after.commit).split("\0")))
    return {"from": before.commit, "to": after.commit, "changed_files": len(changed),
            "usually_changed_with_these": partners.missing(before, changed)}


def run_scan(args) -> dict:
    repo = Repo(args.repo, args.commit, exclude=args.exclude, include_patch=args.include_patch)
    out = args.out
    if out is None:
        stamp = datetime.datetime.now(datetime.UTC).strftime("%Y%m%d-%H%M%S-%f")
        out = repo.root / WORK / "scan" / (stamp + "-" + repo.commit[:12])
        out.mkdir(parents=True, exist_ok=True)
        (repo.root / WORK / ".gitignore").write_text("*\n")
    options = Options(network=not args.no_network, personal=args.personal, checks=args.check,
                      navigation=0 if args.no_network else args.navigation, relay=RELAY if RELAY.is_file() else None)
    steps = [name for name in args.only or STEPS if name not in args.skip]
    return scan(repo, options, out.resolve(), steps)


def main(argv=None) -> int:
    ap = parser()
    args = ap.parse_args(argv)
    if args.command not in ("scan", "change"):
        return review_state.dispatch(ap, args)
    try:
        print(json.dumps({"scan": run_scan, "change": run_change}[args.command](args), indent=2))
    except Fail as e:
        print(f"review.py: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
