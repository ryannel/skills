"""Find review evidence in a checkout, including exported reviews without their original work directory."""

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from .repo import Fail

ROOT = Path(".codebase-review")
WORK = ROOT / "work"
INDEX = ROOT / "README.md"
MARKER = "<!-- codebase-review history -->"


def read(path):
    if path.is_file() and not path.is_symlink():
        try:
            obj = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(obj, dict):
                return obj
        except (OSError, ValueError):
            pass
    return {}


def valid_commit(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", value)


def valid_date(value):
    try:
        return datetime.fromisoformat(value).tzinfo is not None
    except (ValueError, TypeError):
        return False


def valid_record(item):
    return (isinstance(item, dict) and isinstance(item.get("id"), str)
            and valid_commit(item.get("commit")) and isinstance(item.get("covered"), list)
            and all(item.get(k) is None or isinstance(item[k], str) for k in ("date", "recorded", "depth"))
            and (item.get("files_in_scope") is None or isinstance(item["files_in_scope"], int))
            and isinstance(item.get("reviews", {}), dict)
            and all(isinstance(item["reviews"].get(k), int) for k in ("planned", "done") if item.get("reviews"))
            and all(isinstance(group, dict) and isinstance(group.get("files"), dict)
                    and isinstance(group.get("focus_areas"), list)
                    and all(isinstance(area, str) for area in group["focus_areas"])
                    for group in item["covered"]))


def catalogs(git):
    """Recognize the export format, including catalogues checked into project-specific directories."""
    paths = git("ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", "catalog.json", "*/catalog.json")
    for name in sorted(set(filter(None, paths.split("\0")))):
        path = Path(name)
        data = read(path)
        key = data.get("id")
        if not (isinstance(key, str) and re.fullmatch(r"[\w-]+", key) and valid_commit(data.get("commit"))
                and isinstance(data.get("count"), int) and isinstance(data.get("files"), dict)
                and all(part.endswith(".jsonl") for part in data["files"])):
            continue
        folder = path.parent
        report = folder / "README.md"
        item = read(folder / "review.json")
        if not (valid_record(item) and valid_date(item.get("date"))
                and item.get("id") == key and item.get("commit") == data["commit"]
                and item.get("format") == "codebase-review/1" and item.get("state") in ("partial", "reviewed")
                and all(isinstance(item.get("reviews", {}).get(k), int) for k in ("planned", "done"))):
            # Earlier portable catalogues carry only the plan timestamp and the checked findings.
            try:
                date = datetime.strptime(key[:13], "%Y%m%d-%H%M").replace(tzinfo=timezone.utc).isoformat()
            except ValueError:
                date = None
            item = dict(id=key, commit=data["commit"], date=date, state="catalogue", covered=[], coverage_known=False)
            # The first partial export recorded counts in prose and named the exact commit.
            if report.is_file() and not report.is_symlink():
                with report.open(encoding="utf-8", errors="replace") as stream:
                    intro = stream.read(4096)
                match = re.search(r"The review stopped after \*\*([\d,]+) of ([\d,]+) initial readings\*\*"
                                  r" at\s+`" + data["commit"] + r"`", intro)
                if match and all(n.replace(",", "").isdigit() for n in match.groups()):
                    done, planned = (int(n.replace(",", "")) for n in match.groups())
                    if done <= planned:
                        item.update(state="partial", reviews=dict(done=done, planned=planned))
        item.update(catalog=str(folder), report=str(report if report.is_file() else path),
                    confirmed_exported=data["count"])
        yield item


def scan_record(path):
    data = read(path / "measurements.json")
    if not valid_commit(data.get("commit")) or not valid_date(data.get("scanned")):
        raise Fail(f"expected scan measurements at {path}")
    if not all(isinstance(data.get(k, {}), dict) for k in ("selection", "seconds", "not_measured")):
        raise Fail(f"expected scan measurements at {path}")
    date = datetime.fromisoformat(data["scanned"]).astimezone(timezone.utc)
    return {"id": "scan-" + date.strftime("%Y%m%d-%H%M%S-%f") + "-" + data["commit"][:7],
            "commit": data["commit"], "date": date.isoformat(), "state": "scan",
            "eligible_files": data.get("selection", {}).get("eligible_files"),
            "steps": list(data.get("seconds", {})), "missing": list(data.get("not_measured", {}))}


def valid_scan(item):
    return (isinstance(item, dict) and item.get("state") == "scan" and valid_commit(item.get("commit"))
            and (item.get("eligible_files") is None or isinstance(item["eligible_files"], int))
            and isinstance(item.get("id"), str) and valid_date(item.get("date")))


def scans(runs, *, local=True):
    found = {}
    for run in runs:
        if valid_scan(run.get("scan")):
            item = run["scan"]
            if run.get("catalog"):
                item = dict(item, report=str(Path(run["catalog"]) / "review.json"))
            found[item["id"]] = item
    for path in (ROOT / "scans").glob("*.json"):
        item = read(path)
        if valid_scan(item):
            found[item["id"]] = dict(item, report=str(path))
    for path in (WORK / "scan").glob("**/measurements.json") if local else ():
        try:
            item = scan_record(path.parent)
        except Fail:
            continue
        item["report"] = str(path.with_name("summary.md"))
        found[item["id"]] = item
    return sorted(found.values(), key=lambda s: s["date"], reverse=True)


def summary(run):
    reviews = run.get("reviews", {})
    planned, done = reviews.get("planned"), reviews.get("done")
    state = run.get("state") or ("partial" if planned != done else "recorded")
    known = run.get("coverage_known", True)
    paths = {p for group in run.get("covered", []) for p in group["files"]}
    return dict(id=run["id"], commit=run["commit"], date=run.get("date"), recorded=run.get("recorded"),
                state=state, depth=run.get("depth"), scope=run.get("scope"), paths=run.get("paths"),
                reviews_done=done, reviews_planned=planned, files_with_coverage=len(paths) if known else None,
                files_in_scope=run.get("files_in_scope"), report=run.get("report"), catalog=run.get("catalog"),
                confirmed_exported=run.get("confirmed_exported"), verification_batches=run.get("verification_batches"))


def render(entries, *, index=False, heading=True):
    lines = ["# Code review history", "", "Dates are UTC. Reading counts include whole-area samples. "
             "File counts require all assigned sections for at least one focus area.", ""]
    if not heading:
        lines = []
    if not entries:
        lines += ["No saved reviews or scans found.", ""]
    for row in entries:
        sha = row["commit"]
        date = (row.get("date") or "unknown date")[:16].replace("T", " ")
        lines += [f"## {date} · {row['state']} · `{row['id']}`", ""]
        parts = [f"`{sha[:12]}`"]
        if row.get("depth"):
            parts.append(row["depth"])
        if row.get("reviews_planned") is not None:
            parts.append(f"{row['reviews_done']:,}/{row['reviews_planned']:,} readings")
        if row.get("files_with_coverage") is not None:
            total = f"/{row['files_in_scope']:,}" if row.get("files_in_scope") is not None else ""
            parts.append(f"{row['files_with_coverage']:,}{total} files with coverage")
        if row.get("eligible_files") is not None:
            parts.append(f"{row['eligible_files']:,} eligible files")
        if row.get("confirmed_exported") is not None:
            parts.append(f"{row['confirmed_exported']:,} confirmed reports exported")
        if "files_with_coverage" in row and row["files_with_coverage"] is None:
            parts.append("file coverage unavailable")
        if report := row.get("report"):
            if index:
                parts.append(f"[Open](<../{report}>)")
            else:
                parts.append(f"`{report}`")
        lines += [" · ".join(parts), "", f"`git diff --stat {sha} HEAD --`", ""]
    if index:
        lines += ["From the repository, run the codebase-review skill’s `scripts/review.py` with Python 3.11 or later.",
                  "Use `review.py history` for the full list and `review.py diff --id RUN` for file changes.",
                  "Use `review.py issues stats --id RUN` to open a local queue from a published catalogue.", "", MARKER, ""]
    return "\n".join(lines)


def diff(git, row, target):
    base = row["commit"]
    if not valid_commit(base) or git("rev-parse", "--verify", base + "^{commit}", check=False).strip() != base:
        raise Fail(f"review commit {base} is unavailable locally. Fetch its history before comparing")
    end = git("rev-parse", "--verify", "--end-of-options", target + "^{commit}", check=False).strip()
    if not valid_commit(end):
        raise Fail(f"cannot resolve target commit {target}")
    fields = git("diff", "--name-status", "-z", "--find-renames", base, end, "--").split("\0")
    changes = []
    covered = {p for group in row.get("covered", []) for p in group["files"]}
    parts = iter(fields)
    for code in parts:
        if code:
            path = next(parts)
            entry = {"status": code, "path": path}
            if code.startswith(("R", "C")):
                entry.update(old_path=path, path=next(parts))
            if "covered" in row and row.get("coverage_known", True):
                entry["had_coverage"] = path in covered
            changes.append(entry)
    return dict(id=row["id"], base=base, target=end, commits=int(git("rev-list", "--count", f"{base}..{end}")),
                changed_files=len(changes), changes=changes)
