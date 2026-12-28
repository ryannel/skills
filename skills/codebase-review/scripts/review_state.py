#!/usr/bin/env python3
"""Keep the record of what codebase reviews have covered, and plan, brief and record the next one.

Run it from anywhere inside the git repository under review. Commands print JSON by default, and
warnings on standard error. The state lives in .codebase-review/ at the repository root.

Commands, in the order a review uses them:
  preview   read-only comparison of depths, focus areas, paths and initial reviewer counts
  history   find prior scans, reviews and portable catalogues
  diff      compare a saved review or scan with HEAD or another commit
  status    the last review, what has changed since, any unfinished run, and the size of each scope
  plan      split a scope into sections and reviews, find repeated code, and write the plan and the briefs
  progress  checkpoint partial findings and show what remains without changing any assignments
  issues    search, claim and resolve verified findings in a local SQLite queue
  workers   set parallelism and reserve or release reviewer and verifier slots
  collect   gather the findings and verdicts, check each finding's quote, and write the verifier briefs
  summary   reconcile verified findings from one or more runs and draft a chat summary
  report    write the skeleton of the report: the counts, the findings in order, and what was covered
  record    write the record of what the run covered, and with --commit commit it with the report

Examples:
  python3 review_state.py preview --markdown
  python3 review_state.py plan --scope all --depth full --max-reviewers 100
  python3 review_state.py status
  python3 review_state.py plan --scope changed
  python3 review_state.py plan --scope outstanding --paths src/api,lib --focus security,correctness
  python3 review_state.py plan --scope all --focus design,duplication
  python3 review_state.py collect
  python3 review_state.py report
  python3 review_state.py record --commit
"""

import argparse
import datetime
import hashlib
import json
import os
import re
import string
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from review import history, issues, progress, rollup, workers  # noqa: E402
from review.rollup import method_label  # noqa: E402
from review.agent_setup import INSTRUCTIONS  # noqa: E402
from review.checks import CONFIGS  # noqa: E402
from review.repo import DEFAULT_IGNORES as SCAN_IGNORES  # noqa: E402
from review.repo import KINDS, LOCKFILES, MANIFESTS, Fail, Repo, classify, matches  # noqa: E402,F401

STATE = Path(".codebase-review")
RUNS = STATE / "runs"
WORK = STATE / "work"
SKILL_DIR = Path(__file__).resolve().parent.parent
ASSETS = SKILL_DIR / "assets"
SCOPES = ("all", "changed", "outstanding")
DEFAULT_APPLIES = ("source",)
DEFAULT_MAX_LINES = 2000
INLINE_FINDINGS = 25
DESIGN, DUPLICATION = "design", "duplication"
ACROSS = (DESIGN, DUPLICATION)  # reviewed once across the whole codebase, not section by section
VERIFY_BATCH = 5           # findings per verifier, at most, unless one group is larger
NEAR = 3                   # findings in one file within this many lines share a group
QUOTE_SLACK = 10           # a quote found further than this from its stated line moves the line
COPY_WINDOW = 6            # matching lines, leaving out blank and trivial ones, that make a copy
COPY_COMMON = 8            # a block found in more places than this is boilerplate, not a copy
COPY_GAP = 3               # two matching runs of one pair this close together are one near copy
COPY_LIMIT = 300           # pairs of files listed for the reviewer, those sharing the largest block first
VERDICTS = ("confirmed", "plausible", "refuted", "duplicate")
STANDING = ("confirmed", "plausible")
SEVERITIES = ("high", "medium", "low")
SUMMARY_MARK = "<!-- Write the summary here"
SHOWN_TO_VERIFIER = ("id", "group", "focus_area", "file", "line", "quote", "related", "title", "scenario", "fix",
                     "evidence", "method", "cause")

DEFAULT_IGNORES = list(SCAN_IGNORES)
TRIVIAL_LINE = re.compile(r"^(import\b|from\s+\S+\s+import\b|#\s*include\b|using\b|package\b|require\b|use\b|"
                          r"export\s+\*)")
ELLIPSIS_LINE = re.compile(r"^\W*(\.\.\.|…)\W*$")


def warn(msg):
    print(f"review_state: {msg}", file=sys.stderr)


def out(data):
    print(json.dumps(data, indent=2))


def now():
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)


# ---------------------------------------------------------------- git

def git(*args, stdin=None, check=True):
    p = subprocess.run(["git", *args], input=stdin, capture_output=True, text=True, encoding="utf-8",
                       errors="replace")
    if check and p.returncode != 0:
        raise Fail(f"`git {' '.join(args)}` failed: {(p.stderr or p.stdout).strip()}")
    return p.stdout


def enter_repo():
    p = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    if p.returncode != 0:
        raise Fail("not inside a git repository; run this from the repository you want reviewed")
    root = p.stdout.strip()
    os.chdir(root)
    return root


def head():
    p = subprocess.run(["git", "rev-parse", "--verify", "HEAD"], capture_output=True, text=True)
    if p.returncode != 0:
        raise Fail("the repository has no commits yet; commit the code before reviewing it")
    return p.stdout.strip()


_exists = {}


def commit_exists(sha):
    if sha not in _exists:
        _exists[sha] = subprocess.run(["git", "cat-file", "-e", f"{sha}^{{commit}}"],
                                      capture_output=True).returncode == 0
    return _exists[sha]


def uncommitted():
    """Tracked paths whose working-tree or staged content differs from HEAD."""
    parts = git("status", "--porcelain=v1", "-z", "--untracked-files=no").split("\0")
    paths, i = set(), 0
    while i < len(parts):
        entry = parts[i]
        i += 1
        if not entry:
            continue
        paths.add(entry[3:])
        if entry[0] in "RC" and i < len(parts):
            paths.add(parts[i])
            i += 1
    return paths


def read_blobs(blobs):
    """blob -> text, read in one call to git."""
    blobs = list(dict.fromkeys(blobs))
    if not blobs:
        return {}
    p = subprocess.run(["git", "cat-file", "--batch"], input=("\n".join(blobs) + "\n").encode(), capture_output=True)
    if p.returncode != 0:
        raise Fail(f"`git cat-file --batch` failed: {p.stderr.decode(errors='replace').strip()}")
    data, i, texts = p.stdout, 0, {}
    for b in blobs:
        nl = data.index(b"\n", i)
        header = data[i:nl].split()
        if len(header) < 3 or header[1] != b"blob":
            i = nl + 1
            continue
        size = int(header[2])
        texts[b] = data[nl + 1:nl + 1 + size].decode("utf-8", "replace")
        i = nl + 1 + size + 1
    return texts


# ---------------------------------------------------------------- what is reviewable

def ignored(path, pats):
    return path.rsplit("/", 1)[-1] in LOCKFILES or any(matches(path, p) for p in pats)


def inventory(repo):
    """Use exactly the scan's inventory, including project overrides and vendor exclusions."""
    files = {path: {"blob": f.blob, "lines": f.lines, "bytes": f.size, "kind": f.kind}
             for path, f in repo.files.items()}
    return files, repo.left_out.copy()


def under(path, prefixes):
    return any(path == p or path.startswith(p + "/") for p in prefixes)


# ---------------------------------------------------------------- focus areas

def focus_areas(extended=False):
    """[(slug, title, text, kinds)] from the project's focus-areas.md if it has one, else the skill's default.

    A line 'Applies to: source, config' under a heading names the kinds of file that focus area reviews; without
    one it reviews source files only."""
    project = STATE / "focus-areas.md"
    src = project if project.exists() else ASSETS / "focus-areas.md"
    areas, current = [], None
    content = src.read_text()
    if extended and src != project:
        extra = (ASSETS / "areas.md").read_text()
        content += "\n" + extra[extra.index("## "):]
    for line in content.splitlines():
        m = re.match(r"^##\s+(.+?)\s*$", line)
        applies = re.match(r"^\s*applies to:\s*(.*?)\.?\s*$", line, re.I)
        if m:
            title = m.group(1)
            current = [re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-"), title, [], None]
            areas.append(current)
        elif current is not None and applies and current[3] is None:
            kinds = [k for k in re.split(r"[\s,]+", applies.group(1).lower()) if k and k != "and"]
            bad = [k for k in kinds if k not in KINDS]
            if bad or not kinds:
                raise Fail(f"{src}: '{current[1]}' applies to {', '.join(bad) or 'nothing'}; "
                           f"name kinds of file from {', '.join(KINDS)}")
            current[3] = tuple(kinds)
        elif current is not None:
            current[2].append(line)
    if not areas:
        raise Fail(f"{src} has no '## ' headings; each focus area is a '## Name' heading followed by what to look for")
    slugs = [a[0] for a in areas]
    dupes = sorted({s for s in slugs if slugs.count(s) > 1})
    if dupes:
        raise Fail(f"{src} names a focus area twice: {', '.join(dupes)}; give each heading a different name")
    if taken := [s for s in ACROSS if s in slugs]:
        raise Fail(f"{src}: '{taken[0]}' is already the name of a review that looks across sections; "
                   "give the heading a different name")
    source = str(project) if src == project else "default"
    return [(s, t, "\n".join(text).strip(), kinds or DEFAULT_APPLIES) for s, t, text, kinds in areas], source


def pick_focus(areas, wanted):
    """(the focus areas to review section by section, those to review across the codebase)."""
    names = [w.strip() for w in (wanted or "").split(",") if w.strip()]
    if not names:
        if wanted is not None:
            raise Fail("--focus needs at least one area")
        return areas, list(ACROSS)
    if not any(a[0] == "architecture" for a in areas):
        names = [DESIGN if n == "architecture" else n for n in names]
    known = {a[0]: a for a in areas}
    unknown = [n for n in names if n not in known and n not in ACROSS]
    if unknown:
        raise Fail(f"--focus names {', '.join(unknown)}, which is not a focus area; "
                   f"the focus areas are {', '.join([*known, *ACROSS])}")
    return [known[n] for n in dict.fromkeys(names) if n in known], [n for n in ACROSS if n in names]


def kinds_summary(files, areas, across):
    k = {kind: {"files": 0, "lines": 0, "focus_areas": [a[0] for a in areas if kind in a[3]]} for kind in KINDS}
    k["source"]["focus_areas"] += across
    for info in files.values():
        k[info["kind"]]["files"] += 1
        k[info["kind"]]["lines"] += info["lines"]
    return k


# ---------------------------------------------------------------- the record of past runs

def load_runs():
    runs = []
    for p in sorted(RUNS.glob("*.json")) if RUNS.exists() else []:
        try:
            r = json.loads(p.read_text())
        except ValueError as e:
            warn(f"leaving out {p}: it is not valid JSON ({e})")
            continue
        if not history.valid_record(r):
            warn(f"leaving out {p}: invalid review record")
            continue
        runs.append(r)
    by_id = {r["id"]: r for r in runs}
    for item in history.catalogs(git):
        prior = by_id.setdefault(item["id"], item)
        if prior["commit"] == item["commit"]:
            prior.update(catalog=item["catalog"], confirmed_exported=item["confirmed_exported"])
            if item.get("scan"):
                prior["scan"] = item["scan"]
    runs = list(by_id.values())
    runs.sort(key=lambda r: (r.get("date") or r.get("recorded") or "", r["id"]))
    return runs


def coverage(runs):
    """path -> focus area -> (blob reviewed, commit of that review), the latest review winning."""
    cov = {}
    for r in runs:
        for group in r["covered"]:
            for path, blob in group.get("files", {}).items():
                slot = cov.setdefault(path, {})
                for f in group.get("focus_areas", []):
                    slot[f] = (blob, r["commit"])
    return cov


def needs(files, cov, areas, scope):
    """path -> {focus area: commit it was last reviewed at, or None} for the pairs the scope takes in.

    A focus area takes in only the kinds of file it applies to."""
    result = {}
    for path, info in files.items():
        want = {}
        for slug, _title, _text, applies in areas:
            if info["kind"] not in applies:
                continue
            prev = cov.get(path, {}).get(slug)
            changed = prev is not None and prev[0] != info["blob"]
            since = prev[1] if changed and commit_exists(prev[1]) else None
            if scope == "all" or changed or (scope == "outstanding" and prev is None):
                want[slug] = since
        if want:
            result[path] = want
    return result


# ---------------------------------------------------------------- sections

def sectionize(lines_by_path, max_lines):
    """Split files into sections of at most max_lines, keeping a directory together where it fits.

    Each section is a list of (path, first line, last line). A file longer than max_lines is split into parts of
    near-equal size, each a section. Neighbouring small pieces are packed together in path order, so a section is a
    directory, part of one, or a few small neighbours."""
    def size(items):
        return sum(e - s + 1 for _, s, e in items)

    def pieces(path):
        n = lines_by_path[path]
        if n <= max_lines:
            return [[(path, 1, n)]]
        parts = -(-n // max_lines)
        step = -(-n // parts)
        return [[(path, s, min(n, s + step - 1))] for s in range(1, n + 1, step)]

    def walk(prefix, paths):
        if sum(lines_by_path[p] for p in paths) <= max_lines:
            return [[(p, 1, lines_by_path[p]) for p in paths]]
        children = {}
        for p in paths:
            head_, sep, _ = p[len(prefix):].partition("/")
            children.setdefault(head_ + sep, []).append(p)
        units = []
        for key in sorted(children):
            units.extend(walk(prefix + key, children[key]) if key.endswith("/") else pieces(children[key][0]))
        sections, cur = [], []
        for u in units:
            if cur and size(cur) + size(u) > max_lines:
                sections.append(cur)
                cur = []
            cur = cur + u
        if cur:
            sections.append(cur)
        return sections

    return walk("", sorted(lines_by_path)) if lines_by_path else []


def section_names(sections, lines_by_path):
    names = []
    for items in sections:
        if len(items) == 1:
            p, s, e = items[0]
            names.append(p if (s, e) == (1, lines_by_path[p]) else f"{p} (lines {s}-{e})")
            continue
        dirs = [os.path.dirname(p) for p, _, _ in items]
        names.append(os.path.commonpath(dirs) if all(dirs) else ".")
    totals = {n: names.count(n) for n in names}
    seen = {}
    result = []
    for n in names:
        if totals[n] > 1:
            seen[n] = seen.get(n, 0) + 1
            n = f"{n} (part {seen[n]} of {totals[n]})"
        result.append(n)
    return result


def layout(files, want, areas, max_lines):
    """Sections and reviews for the pairs in `want`. One review per section and focus area that has files."""
    lines_of = {p: files[p]["lines"] for p in want}
    secs = sectionize(lines_of, max_lines)
    width = max(2, len(str(len(secs))))
    sections, reviews = [], []

    def entry(p, s, e, **extra):
        d = {"path": p, **extra}
        if (s, e) != (1, files[p]["lines"]):
            d["range"] = [s, e]
        return d

    for i, (items, name) in enumerate(zip(secs, section_names(secs, lines_of)), 1):
        sid = f"s{i:0{width}d}"
        sections.append({"id": sid, "name": name, "lines": sum(e - s + 1 for _, s, e in items),
                         "files": [entry(p, s, e, blob=files[p]["blob"], lines=files[p]["lines"])
                                   for p, s, e in items]})
        for slug, *_ in areas:
            mine = [(p, s, e) for p, s, e in items if slug in want[p]]
            if mine:
                reviews.append({"id": f"{sid}-{slug}", "section": sid, "focus_area": slug,
                                "lines": sum(e - s + 1 for _, s, e in mine),
                                "bytes": sum(files[p]["bytes"] * (e - s + 1) // files[p]["lines"] for p, s, e in mine),
                                "files": [entry(p, s, e, since=want[p][slug]) for p, s, e in mine]})
    return sections, reviews


def across_reviews(files, want, slugs=ACROSS):
    """The reviews that look across the codebase, or [] if no source file is in scope.

    They have no files of their own, so they add nothing to the coverage on record."""
    if not any(files[p]["kind"] == "source" for p in want):
        return []
    return [{"id": s, "section": "across", "focus_area": s, "lines": 0, "bytes": 0, "files": []} for s in slugs]


def size_of(sections, reviews):
    return {
        "files": len({f["path"] for s in sections for f in s["files"]}),
        "lines": sum(s["lines"] for s in sections),
        "sections": len(sections),
        "reviews": len(reviews),
        "lines_read_by_reviewers": sum(r["lines"] for r in reviews),
        "code_tokens_read_by_reviewers": sum(r["bytes"] for r in reviews) // 4,
    }


# ---------------------------------------------------------------- repeated code

def significant(text):
    """[(line number, normalised line)], leaving out blank lines, lines of punctuation, and imports."""
    kept = []
    for n, raw in enumerate(text.splitlines(), 1):
        s = " ".join(raw.split())
        if sum(c.isalnum() for c in s) >= 4 and not TRIVIAL_LINE.match(s):
            kept.append((n, s))
    return kept


def find_copies(texts):
    """Blocks of code that appear in two places, exactly or with a few lines changed between matching runs.

    texts maps path -> text. Each copy is {"a": {path, start, end}, "b": {...}, "matching_lines": n, "exact": bool},
    largest first. Lines are compared after collapsing spaces, leaving out blank lines, punctuation and imports."""
    sig = {p: significant(t) for p, t in texts.items()}
    index = {}
    for p, ls in sig.items():
        for i in range(len(ls) - COPY_WINDOW + 1):
            index.setdefault(hash("\n".join(s for _, s in ls[i:i + COPY_WINDOW])), []).append((p, i))
    diagonals = {}
    for places in index.values():
        if len(places) < 2 or len(places) > COPY_COMMON:
            continue
        for x in range(len(places)):
            for y in range(x + 1, len(places)):
                (pa, ia), (pb, ib) = sorted((places[x], places[y]))
                if pa == pb and ib - ia < COPY_WINDOW:
                    continue
                diagonals.setdefault((pa, pb, ib - ia), []).append(ia)
    runs = {}
    for (pa, pb, off), starts in diagonals.items():
        starts.sort()
        first = last = starts[0]
        for s in starts[1:] + [None]:
            if s is not None and s == last + 1:
                last = s
                continue
            end = last + COPY_WINDOW - 1
            runs.setdefault((pa, pb), []).append([first, end, first + off, end + off, end - first + 1, True])
            if s is not None:
                first = last = s
    copies = []
    for (pa, pb), segs in runs.items():
        merged = []
        for seg in sorted(segs):
            if merged:
                m = merged[-1]
                gap_a, gap_b = seg[0] - m[1] - 1, seg[2] - m[3] - 1
                if -COPY_WINDOW < gap_a <= COPY_GAP and -COPY_WINDOW < gap_b <= COPY_GAP:
                    m[1], m[3] = max(m[1], seg[1]), max(m[3], seg[3])
                    m[4] = min(m[4] + seg[4], m[1] - m[0] + 1)
                    m[5] = m[5] and gap_a == gap_b == -1
                    continue
            merged.append(list(seg))
        for a0, a1, b0, b1, n, exact in merged:
            if pa == pb and b0 <= a1:
                continue
            copies.append({"a": {"path": pa, "start": sig[pa][a0][0], "end": sig[pa][a1][0]},
                           "b": {"path": pb, "start": sig[pb][b0][0], "end": sig[pb][b1][0]},
                           "matching_lines": n, "exact": exact})
    copies.sort(key=lambda c: (-c["matching_lines"], c["a"]["path"], c["a"]["start"]))
    return copies


def render_copies(copies, commit):
    """The copies as one entry per pair of files, so that two files copied whole don't bury the rest."""
    lines = [f"# Repeated code at {commit[:12]}", "",
             "Each entry is a pair of files that share blocks of code, with the lines of each block in both. An exact "
             "copy matches line for line, leaving out blank lines, spacing and imports; a near copy has a few lines "
             "changed, added or removed between matching runs.", ""]
    if not copies:
        lines.append("No repeated blocks were found.")
    pairs = {}
    for c in copies:
        pairs.setdefault((c["a"]["path"], c["b"]["path"]), []).append(c)
    shown = list(pairs.items())[:COPY_LIMIT]
    for n, ((a, b), cs) in enumerate(shown, 1):
        blocks = "; ".join(f"{c['a']['start']}-{c['a']['end']} and {c['b']['start']}-{c['b']['end']}"
                           f" ({c['matching_lines']}, {'exact' if c['exact'] else 'near'})" for c in cs)
        lines.append(f"{n}. `{a}` and `{b}`: {blocks}")
    if len(pairs) > len(shown):
        lines += ["", f"{len(pairs) - len(shown)} more pairs, sharing less, are left out of this list."]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- runs in progress

def run_ids():
    return sorted(p.name for p in WORK.iterdir() if (p / "plan.json").exists()) if WORK.exists() else []


def load_plan(run_id):
    if not run_id:
        ids = run_ids()
        if not ids:
            raise Fail("there is no planned run; start one with `plan --scope <all|changed|outstanding>`")
        run_id = max(ids, key=lambda i: (WORK / i / "plan.json").stat().st_mtime_ns)
    f = WORK / run_id / "plan.json"
    if not f.exists():
        raise Fail(f"there is no plan for run {run_id} at {f}; the planned runs are {', '.join(run_ids()) or 'none'}")
    return json.loads(f.read_text())


def read_json(path):
    """(data, error) for a JSON file an agent wrote."""
    try:
        return json.loads(Path(path).read_text()), None
    except (OSError, ValueError) as e:
        return None, str(e)


def normalise_result(data):
    """{findings, files} from what a reviewer wrote, or None if it can't be used."""
    if isinstance(data, list):
        data = {"findings": data}
    if not isinstance(data, dict) or not isinstance(data.get("findings"), list):
        return None
    if any(not isinstance(item, dict) for item in data["findings"]):
        return None
    files = data.get("files")
    sampled = data.get("sampled", [])
    limits = data.get("limits", "")
    if isinstance(limits, list) and all(isinstance(x, str) for x in limits):
        limits = " ".join(x.strip() for x in limits if x.strip())
    if not isinstance(sampled, list) or not all(isinstance(x, str) for x in sampled) or not isinstance(limits, str):
        return None
    return {"sampled": [x.strip() for x in sampled if x.strip()], "limits": limits.strip(),
            "findings": data["findings"],
            "files": {str(k): str(v).strip().lower() for k, v in files.items()} if isinstance(files, dict) else None}


def review_results(plan):
    """({review: its findings and account of files}, reviews with no findings file, reviews whose file is unusable)."""
    results, missing, invalid = {}, [], []
    for r in plan["reviews"]:
        f = Path(r["findings_file"])
        if not f.exists():
            missing.append(r["id"])
            continue
        data, err = read_json(f)
        res = None if err else normalise_result(data)
        if res is None:
            invalid.append({"review": r["id"], "file": str(f),
                            "error": err or "expected {\"files\": {...}, \"findings\": [...]}"})
            continue
        results[r["id"]] = res
    return results, missing, invalid


def sampling(plan, results):
    samples = {}
    for review in plan["reviews"]:
        rid = review["id"]
        if review["section"] == "across" and rid in results:
            result = results[rid]
            samples[rid] = {"sampled": result["sampled"], "limits": result["limits"],
                            "findings": len(result["findings"])}
    return samples


def unread_files(plan, results):
    """review -> the paths its reviewer marked not read, or left out of the account of files it gave."""
    unread = {}
    for r in plan["reviews"]:
        res = results.get(r["id"])
        if res and plan.get("depth") and res["files"] is None and r["files"]:
            unread[r["id"]] = [f["path"] for f in r["files"]]
        elif res and res["files"] is not None:
            skipped = [f["path"] for f in r["files"] if res["files"].get(f["path"]) != "read"]
            if skipped:
                unread[r["id"]] = skipped
    return unread


def unfinished_runs():
    runs = []
    for rid in run_ids():
        if (RUNS / f"{rid}.json").exists():
            continue
        plan = load_plan(rid)
        results, missing, invalid = review_results(plan)
        runs.append({"id": rid, "scope": plan["scope"], "planned": plan["created"], "reviews": len(plan["reviews"]),
                     "reviews_with_findings_file": len(results), "reviews_not_done": len(missing) + len(invalid)})
    return runs


def new_run_id(commit):
    base = now().strftime("%Y%m%d-%H%M") + "-" + commit[:7]
    rid, n = base, 1
    while (WORK / rid).exists() or (RUNS / f"{rid}.json").exists():
        n += 1
        rid = f"{base}-{n}"
    return rid


def fill(template, **values):
    text = string.Template((ASSETS / template).read_text()).substitute(values)
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]+\n", "\n", text))


def note_line(plan_or_note):
    note = plan_or_note.get("note") if isinstance(plan_or_note, dict) else plan_or_note
    return f"A note from whoever started this review: {note}" if note else ""


# ---------------------------------------------------------------- findings

def file_text(path, plan, cache):
    """A file's text as the reviewers saw it: the working tree for files uncommitted at planning, else the commit."""
    if path not in cache:
        if path in plan.get("uncommitted", []):
            try:
                cache[path] = Path(path).read_text(errors="replace")
            except OSError:
                cache[path] = None
        else:
            p = subprocess.run(["git", "show", f"{plan['commit']}:{path}"], capture_output=True)
            cache[path] = p.stdout.decode("utf-8", "replace") if p.returncode == 0 else None
    return cache[path]


def check_quote(f, plan, cache):
    """None if the finding's quote is in its file, else why not. A quote found far from the stated line moves it."""
    path = str(f.get("file") or "")
    text = file_text(path, plan, cache) if path else None
    if text is None:
        return f"there is no file '{path}' at commit {plan['commit'][:12]}"
    quote = [" ".join(q.split()) for q in str(f.get("quote") or "").splitlines()]
    quote = [q for q in quote if q and not ELLIPSIS_LINE.match(q)]
    if not quote:
        return "the finding has no quote"
    lines = [" ".join(x.split()) for x in text.splitlines()]
    span = len(quote) + QUOTE_SLACK
    hits = [i + 1 for i, x in enumerate(lines)
            if quote[0] in x and all(any(q in y for y in lines[i:i + span]) for q in quote[1:])]
    if not hits:
        return "the quote is not in the file"
    line = f.get("line") if isinstance(f.get("line"), int) else None
    best = min(hits, key=lambda h: abs(h - line)) if line else hits[0]
    if line is None or abs(best - line) > QUOTE_SLACK:
        f["line_reported"] = line
        f["line"] = best
    return None


def group_findings(findings):
    """Give findings in one file within NEAR lines of each other the same group."""
    def key(f):
        line = f.get("line")
        return (str(f.get("file", "")), line if isinstance(line, int) else 10**9, f["id"])

    groups, last = 0, None
    for f in sorted(findings, key=key):
        line = f.get("line") if isinstance(f.get("line"), int) else None
        if not (last and line is not None and last[0] == f.get("file") and last[1] is not None
                and line - last[1] <= NEAR):
            groups += 1
        f["group"] = f"g{groups:03d}"
        last = (f.get("file"), line)
    return groups


def candidate_version(finding):
    """IDs use list positions. A retry can reuse a position for different evidence."""
    content = {k: finding[k] for k in SHOWN_TO_VERIFIER if k in finding and k != "group"}
    return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()


def verification_inputs(work):
    path = work / "verification-inputs.json"
    if not path.exists():
        return {}  # Earlier runs kept only the briefs.
    data, error = read_json(path)
    if error or not isinstance(data, dict):
        raise Fail(f"cannot check verifier inputs at {path}: {error or 'expected an object'}")
    return data


def read_verdicts(work, findings):
    verdicts, bad, sources = {}, [], {}
    known = {f["id"]: candidate_version(f) for f in findings}
    inputs = verification_inputs(work)
    for vf in sorted((work / "verdicts").glob("*.json")):
        data, err = read_json(vf)
        items = data if isinstance(data, list) else data.get("verdicts") if isinstance(data, dict) else None
        if err or not isinstance(items, list):
            bad.append({"file": str(vf), "error": err or "expected {\"verdicts\": [...]}"})
            continue
        for v in items:
            versions = inputs.get(vf.stem, {})
            if not isinstance(v, dict) or not isinstance(v.get("finding"), str):
                problem = "needs the id of a finding in this run in 'finding'"
            elif versions and v["finding"] not in versions:
                problem = "finding was not assigned to this verifier"
            elif v["finding"] in versions and versions[v["finding"]] != known.get(v["finding"]):
                continue  # Preserve the old verdict on disk, but verify the replacement independently.
            elif v["finding"] not in known:
                problem = "needs the id of a finding in this run in 'finding'"
            elif v.get("verdict") not in VERDICTS:
                problem = f"needs a 'verdict' from {', '.join(VERDICTS)}"
            elif v.get("method") is not None and v["method"] not in ("trace", "probe", "end-to-end"):
                problem = "method must be trace, probe or end-to-end"
            elif not str(v.get("reason") or "").strip():
                problem = "needs a 'reason' saying what was checked"
            elif v["verdict"] in STANDING and v.get("severity") not in SEVERITIES:
                problem = f"needs a 'severity' from {', '.join(SEVERITIES)}"
            else:
                verdicts[v["finding"]] = v
                sources[v["finding"]] = vf.stem
                continue
            bad.append({"file": str(vf), "entry": v, "error": problem})
    for key, verdict in list(verdicts.items()):
        if verdict["verdict"] == "duplicate":
            primary = verdict.get("duplicate_of")
            if not isinstance(primary, str) or primary not in known or primary == key:
                bad.append({"finding": key, "error": "duplicate needs another finding in this run"})
                del verdicts[key]
    batches = {sources[key] for key, v in verdicts.items() if v["verdict"] not in STANDING or v.get("method")}
    return verdicts, bad, sorted(batches)


def gather(plan):
    """Every finding of the run, with its quote checked, its group and its verdict."""
    snapshot_ns = time.time_ns()
    results, missing, invalid = review_results(plan)
    # A long run checks the same evidence many times. Read committed files in one git process.
    cited = {str(f.get("file")) for res in results.values() for f in res["findings"]}
    blobs = {f["path"]: f["blob"] for s in plan["sections"] for f in s["files"]
             if f["path"] in cited and f["path"] not in plan.get("uncommitted", [])}
    texts = read_blobs(blobs.values())
    cache = {path: texts[blob] for path, blob in blobs.items() if blob in texts}
    findings = []
    for r in plan["reviews"]:
        for n, item in enumerate(results.get(r["id"], {}).get("findings", []), 1):
            f = dict(item)
            if isinstance(f.get("line"), str) and f["line"].strip().isdigit():
                f["line"] = int(f["line"])
            f["focus_area"] = str(f.get("focus_area") or r["focus_area"])
            f.update(id=f"{r['id']}#{n}", review=r["id"], section=r["section"])
            f["quote_check"] = check_quote(f, plan, cache) or "ok"
            findings.append(f)
    group_findings(findings)
    verdicts, bad, batches = read_verdicts(Path(plan["work_dir"]), findings)
    for f in findings:
        f["verdict"] = verdicts.get(f["id"])
    return {"snapshot_ns": snapshot_ns, "results": results, "missing": missing, "invalid": invalid, "findings": findings,
            "bad_verdicts": bad, "verification_batches": batches}


def verdict_of(f):
    return (f.get("verdict") or {}).get("verdict")


def outcome(f):
    """A finding's verdict, or why it has none."""
    return verdict_of(f) or ("quote not found" if f["quote_check"] != "ok" else "unverified")


def standing_by_severity(findings):
    return count(f["verdict"]["severity"] for f in findings if verdict_of(f) in STANDING)


def count(values):
    c = {}
    for v in values:
        c[v] = c.get(v, 0) + 1
    return c


def chunked(items_by_key, limit):
    """Batches of at most limit items, keeping each key's items together even where one key has more."""
    chunks, cur = [], []
    for members in items_by_key.values():
        if cur and len(cur) + len(members) > limit:
            chunks.append(cur)
            cur = []
        cur = cur + members
    if cur:
        chunks.append(cur)
    return chunks


# ---------------------------------------------------------------- scope and depth

DEPTHS = ("overview", "quick", "full")
WHOLE = {"elegant-design", "libraries-and-tools", "agent-setup", "readme", "ways-of-working", "linting-and-checks"}
FAULTS = {"correctness", "error-handling", "concurrency", "security", "data-and-contracts", "performance"}
LABELS = {"design": "Architecture", "duplication": "Duplication"}


def selected_files(files, paths):
    prefixes = list(dict.fromkeys(p.strip().strip("/") for p in (paths or "").split(",") if p.strip().strip("/")))
    if paths is not None and not prefixes:
        raise Fail("--paths needs at least one repository-relative file or folder")
    for p in prefixes:
        if not any(under(f, [p]) for f in files):
            raise Fail(f"--paths names {p}, which holds no reviewable file at HEAD; check exclusions and paths")
    return prefixes, {p: i for p, i in files.items() if not prefixes or under(p, prefixes)}


def depth_layout(files, want, areas, depth, max_lines):
    """Bundle compatible tasks. Keep the actual area assignment on each file for incremental reviews."""
    sections, reviews = [], []
    for kind in KINDS:
        paths = {p: files[p]["lines"] for p in want if files[p]["kind"] == kind}
        chunks = sectionize(paths, max_lines)
        for items, name in zip(chunks, section_names(chunks, paths)):
            sid = f"s{len(sections)+1:04d}"
            members = []
            for p, start, end in items:
                f = {"path": p, "blob": files[p]["blob"], "lines": paths[p]}
                if (start, end) != (1, paths[p]):
                    f["range"] = [start, end]
                members.append(f)
            sections.append({"id": sid, "name": name, "kind": kind, "files": members,
                             "lines": sum(e-s+1 for _, s, e in items)})
            active = [slug for slug, *_ in areas if any(slug in want[p] for p, _, _ in items)]
            groups = {"read": active}
            if depth == "full" and kind == "source":
                groups = {"faults": [s for s in active if s in FAULTS],
                          "practices": [s for s in active if s not in FAULTS]}
                # A focused full review still gets two independent readings per source file.
                for slug in active:
                    if any(slug in want[p] and len({s in FAULTS for s in want[p]}) == 1 for p, _, _ in items):
                        groups.setdefault("second", []).append(slug)
            for role, slugs in groups.items():
                assigned, lines, size = [], 0, 0
                for f, (p, start, end) in zip(members, items):
                    own = [s for s in slugs if s in want[p]]
                    if not own or (role == "second" and len({s in FAULTS for s in want[p]}) > 1):
                        continue
                    assigned.append({**f, "focus_areas": own, "since": next((want[p][s] for s in own if want[p][s]), None)})
                    lines += end-start+1
                    size += files[p]["bytes"] * (end-start+1) // paths[p]
                if assigned:
                    reviews.append({"id": f"{sid}-{role}", "section": sid, "focus_area": slugs[0],
                                    "focus_areas": slugs, "lines": lines, "bytes": size, "files": assigned})
    return sections, reviews


def overview_group(slug):
    if slug in WHOLE | {"testing", "documentation"}:
        return slug
    return "faults" if slug in FAULTS else "practices"


def relevant(slug, path):
    name = path.rsplit("/", 1)[-1]
    if slug == "readme":
        return name.lower().split(".")[0] == "readme"
    if slug == "agent-setup":
        return name in INSTRUCTIONS or name == "SKILL.md" or path.startswith((".agents/", ".claude/", ".codex/"))
    if slug == "ways-of-working":
        return name in INSTRUCTIONS or name in {".gitignore", ".dockerignore", "CONTRIBUTING.md", "Makefile"} or path.startswith(("scripts/", "tools/", ".github/"))
    if slug == "libraries-and-tools":
        return name in MANIFESTS or name in {"go.mod", "Gemfile", "requirements.txt", "pom.xml", "build.gradle", "composer.json"} or name.endswith(".csproj")
    if slug == "linting-and-checks":
        return CONFIGS.search(path) or name in MANIFESTS or path.startswith(("scripts/", "tools/", ".config/"))
    return True


def schedule(files, every, areas, wide, runs, scope, depth, limit):
    """The preview and the written plan must make identical assignments."""
    if not depth:
        want = needs(files, coverage(runs), areas or every, scope)
        sections, reviews = layout(files, want, areas, limit) if areas else ([], [])
        return want, sections, reviews, across_reviews(files, want, wide)

    close = [a for a in areas if a[0] not in WHOLE]
    eligible = [r for r in runs if r.get("depth") == "full"] if depth == "full" else runs
    baseline = coverage(eligible if scope == "outstanding" else runs)
    want = needs(files, baseline, close, scope)
    sections, reviews = ([], []) if depth == "overview" else depth_layout(files, want, close, depth, limit)
    # A whole-area review samples the selection and never grants file coverage.
    pool = dict(want)
    if wide or any(a[0] in WHOLE for a in areas):
        pool.update(needs(files, baseline, [a for a in every if a[0] not in WHOLE], scope))
    if scope == "all" or (scope == "outstanding" and not close and any(a[0] in WHOLE for a in areas)):
        pool.update({p: {} for p in files if files[p]["kind"] != "data"})
    across = across_reviews(files, pool, wide)
    targets = {p for p in pool if wide and files[p]["kind"] == "source"}
    groups = {}
    for slug, _, _, kinds in areas:
        if depth == "quick" and slug not in WHOLE | {"testing", "documentation"}:
            continue
        candidates = pool if slug in WHOLE else want
        paths = {p for p in candidates if files[p]["kind"] in kinds and relevant(slug, p)
                 and (slug in WHOLE or slug in want[p])}
        if not paths:
            continue
        group = overview_group(slug)
        task = groups.setdefault(group, {"id": "overview-" + group, "section": "across",
                                         "focus_area": slug, "focus_areas": [], "lines": 0, "bytes": 0,
                                         "files": [], "targets": set()})
        task["focus_areas"].append(slug)
        task["targets"].update(paths)
        targets.update(paths)
    across.extend(groups.values())
    selected = targets | (set(want) if sections else set())
    return {p: want.get(p, {}) for p in sorted(selected)}, sections, reviews, across


def estimate(files, want, sections, reviews, across):
    # Scenarios, not rates inferred from one project. Verifiers are assigned per
    # section and across the selection, with related findings kept together.
    pools = count(r["section"] for r in reviews + across)
    scenarios = [sum((n * rate + VERIFY_BATCH - 1) // VERIFY_BATCH for n in pools.values())
                 for rate in (1, 3)]
    return {"verification_scenarios": scenarios,
            "assignment_scenarios": [n + len(reviews) + len(across) for n in scenarios],
            **size_of(sections, reviews + across), "in_scope_files": len(want),
            "in_scope_lines": sum(files[p]["lines"] for p in want),
            "whole_reviews": len(across), "section_reviews": len(reviews),
            "sections_by_kind": count(s["kind"] for s in sections if "kind" in s)}


BASIS = ("Verification columns show one / three candidates per reviewer, batched by section in groups of up to five. "
         "Actual counts depend on findings. Zero candidates need no verifiers. Grouping, retries, follow-ups "
         "and synthesis can change the cost.")


def selections(a):
    if not a.mix:
        return [a]
    if a.paths is not None or a.focus is not None or getattr(a, "depth", None):
        raise Fail("put depth, paths and focus inside --mix, not beside it")
    rows, error = read_json(a.mix)
    if error or not isinstance(rows, list) or not rows:
        raise Fail(error or "--mix expects a nonempty JSON array")
    result = []
    for row in rows:
        if (not isinstance(row, dict) or row.keys() - {"depth", "paths", "focus", "label"}
                or row.get("depth") not in DEPTHS
                or any(not isinstance(value, str) or not value.strip() for value in row.values())):
            raise Fail("each --mix item needs a depth (overview, quick, full) and optional label, paths and focus strings")
        result.append(argparse.Namespace(**(vars(a) | row)))
    return result


def combined(items):
    initial = sum(i["reviews"] for i in items)
    verification = [sum(i["verification_scenarios"][j] for i in items) for j in (0, 1)]
    return {"reviews": initial, "verification_scenarios": verification,
            "assignment_scenarios": [initial + n for n in verification]}


def numbers(values):
    return " / ".join(f"{n:,}" for n in values)


def cmd_preview(a):
    choices = selections(a)
    root, commit = enter_repo(), head()
    repo = Repo(".", commit, exclude=a.exclude, include_patch=a.include_patch)
    files, excluded = inventory(repo)
    runs = load_runs()
    if a.mix:
        items, paths = [], set()
        every, _ = focus_areas(True)
        for choice in choices:
            areas, wide = pick_focus(every, choice.focus)
            prefixes, target = selected_files(files, choice.paths)
            work = schedule(target, every, areas, wide, runs, a.scope, choice.depth, a.max_lines)
            paths.update(work[0])
            items.append({"label": getattr(choice, "label", None), "depth": choice.depth, "paths": prefixes, "focus": choice.focus,
                          **estimate(target, *work)})
        totals = combined(items)
        result = {"head": commit[:12], "scope": a.scope, "selection": repo.selection, "items": items,
                  "unique_files": len(paths), "unique_lines": sum(files[p]["lines"] for p in paths),
                  "estimate_basis": BASIS, **totals}
        if not a.markdown:
            return out(result)
        print(f"## Combined review · {commit[:12]} · {a.scope} · {len(paths):,} unique files\n")
        print("| Depth | Target | Focus | Initial | Verification | Total |\n|---|---|---|---:|---:|---:|")
        for i in items + [dict(totals, depth="**Combined**", paths=["—"], focus="—")]:
            target = i.get("label") or ", ".join(i["paths"]) or "Whole repository"
            print(f"| {i['depth']} | {target} | {i['focus'] or 'All'} "
                  f"| {i['reviews']:,} | {numbers(i['verification_scenarios'])} | {numbers(i['assignment_scenarios'])} |")
        print("\n" + BASIS)
        print("\n" + selection_text(repo.selection))
        return
    single_preview(a, root, commit, files, excluded, runs, repo.selection)


def selection_text(selection):
    return (f"Scan across the commit · {selection['eligible_files']:,} eligible files. "
            f"Shared exclusions · {', '.join(selection['exclude']) or 'defaults only'}. "
            f"Vendor patch candidates · {len(selection['vendor_patches'])}. "
            f"Opted in · {', '.join(selection['include_patch']) or 'none'}.")


def single_preview(a, root, commit, inventory, excluded, runs, selection):
    every, source = focus_areas(True)
    areas, wide = pick_focus(every, a.focus)
    prefixes, files = selected_files(inventory, a.paths)
    depths = {}
    for depth in DEPTHS:
        work = schedule(files, every, areas, wide, runs, a.scope, depth, a.max_lines)
        depths[depth] = estimate(files, *work)
        depths[depth]["areas"] = list(dict.fromkeys(
            slug for task in work[2] + work[3] for slug in task.get("focus_areas", [task["focus_area"]])))
    parts = {}
    for path, info in files.items():
        if info["kind"] == "data":
            continue
        pieces = path.split("/")
        part = pieces[0] if len(pieces) > 1 else "."
        if len(pieces) > 2 and part in {"crates", "packages", "apps", "tests", "examples", "tools"}:
            part = "/".join(pieces[:2])
        part_counts = parts.setdefault(part, {"files": 0, "lines": 0})
        part_counts["files"] += 1
        part_counts["lines"] += info["lines"]
    largest = sorted(({"path": p, "lines": i["lines"], "kind": i["kind"]} for p, i in files.items()
                      if i["kind"] != "data"), key=lambda x: (-x["lines"], x["path"]))[:10]
    result = {"repository": root, "head": commit[:12], "scope": a.scope, "paths": prefixes, "exclude": a.exclude,
              "previous": history.summary(runs[-1]) if runs else None,
              "last_review": runs[-1]["commit"][:12] if runs else None, "unfinished_runs": unfinished_runs(),
              "areas": {**{s: t for s, t, *_ in areas}, **{s: LABELS[s] for s in wide}},
              "focus_areas_from": source, "excluded": excluded, "inventory": kinds_summary(files, areas, wide),
              "parts": dict(sorted(parts.items(), key=lambda pair: -pair[1]["lines"])),
              "largest_files": largest,
              "depths": {"scan": {"reviews": 0, "scope": "repository at HEAD, offline"}, **depths},
              "uncommitted": sorted(set(files) & uncommitted()),
              "selection": selection, "estimate_basis": BASIS}
    if a.markdown:
        print(preview_text(result))
    else:
        out(result)


def preview_text(result):
    inv = result["inventory"]
    items = ", ".join(f"{d['lines']:,} {k}" for k, d in inv.items() if d["lines"] and k != "data")
    where = ", ".join(result["paths"]) or "whole repository"
    prior = f"last review at `{result['last_review']}`" if result["last_review"] else "first review"
    if not result["last_review"] and result["scope"] == "changed":
        prior = "no previous reading to compare"
    lines = [f"## {Path(result['repository']).name} · `{result['head']}`", "",
             f"Selection · {where} · {result['scope']} · {prior}", "",
             f"Path inventory in lines · {items or 'none'}",
             (f"Repository exclusions · {result['excluded']['vendored']:,} vendored files, "
              f"{result['excluded']['generated']:,} marked generated. Data in selection · {inv['data']['files']:,} files."), "",
             "| Depth | Coverage | Target lines | Sections | Initial reviewers | Verification | Total |", "|---|---|---:|---:|---:|---:|---:|",
             "| Scan | Local measurements across HEAD | All eligible | 0 | 0 | 0 | 0 |"]
    for key in DEPTHS:
        d = result["depths"][key]
        label = "Sample selected areas" if d["reviews"] else "No matching work"
        if d["sections"]:
            label = "One read per section"
            if key == "full" and "source" in d["sections_by_kind"]:
                label = "Two independent source reads"
                if len(d["sections_by_kind"]) > 1:
                    label += ", one per other section"
            if d["whole_reviews"]:
                label += f" + {d['whole_reviews']} across the selection"
        name = "Full depth" if key == "full" else key.title()
        lines.append(f"| {name} | {label} | {d['in_scope_lines']:,} | {d['sections']:,} | {d['reviews']:,} | "
                     f"{numbers(d['verification_scenarios'])} | {numbers(d['assignment_scenarios'])} |")
    lines += ["", result["estimate_basis"], "", selection_text(result["selection"]), ""]
    active = {s for d in result["depths"].values() for s in d.get("areas", [])}
    groups = {"System": {"design", "elegant-design", "domain-design", "discoverability", "duplication"},
              "Runtime": FAULTS | {"observability"},
              "Engineering": {"clean-code", "maintainability", "testing", "linting-and-checks", "libraries-and-tools"},
              "Project": {"documentation", "readme", "agent-setup", "ways-of-working"}}
    groups["Custom"] = active - set.union(*groups.values())
    for name, slugs in groups.items():
        labels = [t for s, t in result["areas"].items() if s in slugs and s in active]
        if labels:
            lines.append(f"- **{name}** · " + ", ".join(labels))
    if active and (missing := [t for s, t in result["areas"].items() if s not in active]):
        lines += ["", "No matching work · " + ", ".join(missing)]
    if len(result["parts"]) > 1 and active:
        lines += ["", "**Largest paths by lines** · " + ", ".join(
            f"`{p}` ({d['lines']:,})" for p, d in list(result["parts"].items())[:8])]

    if result.get("previous"):
        lines += ["", history.render([result["previous"]], heading=False).strip()]
    if result["unfinished_runs"]:
        lines += ["", "Resume available · " + ", ".join(r["id"] for r in result["unfinished_runs"])]
    if result["uncommitted"]:
        lines += ["", f"{len(result['uncommitted'])} tracked files differ from HEAD."]
    return "\n".join(lines)


def cmd_status(a):
    root = enter_repo()
    commit = head()
    areas, source = focus_areas()
    files, left_out = inventory(Repo(".", commit))
    runs = load_runs()
    cov = coverage(runs)

    options = {}
    for scope in SCOPES:
        want = needs(files, cov, areas, scope)
        sections, reviews = layout(files, want, areas, a.max_lines)
        options[scope] = size_of(sections, reviews + across_reviews(files, want))

    last = None
    if runs:
        r = runs[-1]
        reachable = commit_exists(r["commit"])
        last = {**history.summary(r), "date": r.get("recorded") or r.get("date"), "commit": r["commit"][:12],
                "scope": r.get("scope"), "paths": r.get("paths") or None, "focus_areas": r.get("focus_areas"),
                "reviews_done": r.get("reviews", {}).get("done"),
                "reviews_planned": r.get("reviews", {}).get("planned"),
                "report": r.get("report"),
                "commits_since": int(git("rev-list", "--count", f"{r['commit']}..HEAD").strip()) if reachable else None}
        if not reachable:
            last["note"] = ("this commit is no longer in the repository; coverage still holds, because it is kept by "
                            "content")

    outstanding = needs(files, cov, areas, "outstanding")
    folders = {}
    for path, info in files.items():
        top = path.split("/", 1)[0] if "/" in path else "."
        f = folders.setdefault(top, {"folder": top, "files": 0, "lines": 0, "files_outstanding": 0})
        f["files"] += 1
        f["lines"] += info["lines"]
        f["files_outstanding"] += path in outstanding
    dirty = sorted(p for p in uncommitted() if p in files)
    large = sorted(({"path": p, "lines": i["lines"], "kind": i["kind"]} for p, i in files.items()
                    if i["lines"] > a.max_lines), key=lambda x: -x["lines"])

    out({
        "repository": root,
        "head": commit[:12],
        "branch": git("branch", "--show-current").strip() or None,
        "focus_areas": [s for s, *_ in areas] + list(ACROSS),
        "focus_areas_from": source,
        "last_review": last,
        "last_scan": next(iter(history.scans(runs)), None),
        "reviews_on_record": len(runs),
        "unfinished_runs": unfinished_runs(),
        "reviewable": {"files": len(files), "lines": sum(i["lines"] for i in files.values()),
                       "left_out": {"generated_or_vendored": left_out["generated"] + left_out["vendored"],
                                    **{k: left_out[k] for k in ("ignored", "binary", "empty")}}},
        "kinds": kinds_summary(files, areas, list(ACROSS)),
        "options": options,
        "top_folders": sorted(folders.values(), key=lambda f: -f["lines"])[:15],
        "uncommitted_in_scope": {"count": len(dirty), "paths": dirty[:10]},
        "large_files": large[:10],
        "max_lines_per_section": a.max_lines,
    })


def cmd_plan(a):
    choices = selections(a)
    root = enter_repo()
    commit = head()
    repo = Repo(".", commit, exclude=a.exclude, include_patch=a.include_patch)
    all_files, left_out = inventory(repo)
    runs = load_runs()
    prepared = []
    every, source = focus_areas(bool(choices[0].depth))
    for choice in choices:
        areas, wide = pick_focus(every, choice.focus)
        prefixes, files = selected_files(all_files, choice.paths)
        work = schedule(files, every, areas, wide, runs, a.scope, choice.depth, a.max_lines)
        prepared.append((choice, every, source, areas, prefixes, files, work, estimate(files, *work)))
    totals = combined([item[-1] for item in prepared])
    if a.max_reviewers is not None and totals["reviews"] > a.max_reviewers:
        raise Fail(f"plan needs {totals['reviews']} initial reviewers, above --max-reviewers {a.max_reviewers}. "
                   "Narrow --paths or --focus, or change --depth.")
    results = [write_plan(root, commit, all_files, left_out, repo.selection, *item) for item in prepared]
    out({"items": results, "estimate_basis": BASIS, **totals} if a.mix else results[0])


def write_plan(root, commit, all_files, left_out, selection, a, every_area, source, areas, prefixes, files, work, budget):
    want, sections, reviews, across = work
    names = list(dict.fromkeys([s for s, *_ in areas] + [r["focus_area"] for r in across]))
    if a.depth:
        active = {s for r in reviews + across for s in r.get("focus_areas", [r["focus_area"]])}
        names = [s for s in names if s in active]
    if not reviews and not across:
        return {"plan": None, "reason": f"nothing to review: no file in scope '{a.scope}' needs a review under "
                                     f"{a.focus or 'any focus area'}", **budget}

    rid = new_run_id(commit)
    work = Path(root) / WORK / rid
    for d in ("briefs", "findings", "verdicts"):
        (work / d).mkdir(parents=True, exist_ok=True)
    gi = STATE / ".gitignore"
    if not gi.exists() or "work/" not in gi.read_text().split():
        with gi.open("a") as fh:
            fh.write("work/\n")

    dirty = sorted(p for p in uncommitted() if p in want)
    by_slug = {s: (t, text) for s, t, text, _ in areas}
    sec_names = {s["id"]: s["name"] for s in sections}
    note = a.note.strip() if a.note else ""
    if a.depth:
        note = f"Review at {a.depth} depth. Stay within the assigned areas. Exclude vendored and generated code. " + note
    if a.include_patch:
        note += " These maintained patches alone are opted in from vendor trees: " + ", ".join(a.include_patch)
    if a.exclude:
        note += " Exclude these paths from the review: " + ", ".join(a.exclude)
    for r in reviews:
        r["brief"] = str(work / "briefs" / f"{r['id']}.md")
        r["findings_file"] = str(work / "findings" / f"{r['id']}.json")
        listed = []
        for f in r["files"]:
            n = all_files[f["path"]]["lines"]
            size = (f"lines {f['range'][0]}-{f['range'][1]} of {n}; read the rest of the file as you need to"
                    if "range" in f else f"{n} lines")
            since = f"; last reviewed at {f['since'][:12]}" if f["since"] else ""
            focus = ", " + ", ".join(f["focus_areas"]) if "focus_areas" in f else ""
            listed.append(f"- `{f['path']}` ({size}{since}{focus})")
        since_note = ""
        if any(f["since"] for f in r["files"]):
            since_note = ("Some of these files were reviewed before, at the commit shown beside them. "
                          f"`git diff <that commit> {commit[:12]} -- <file>` shows what has changed since. Start with "
                          "the changes, but judge the whole file, because a change can break code it didn't touch. "
                          "The reports in `.codebase-review/runs/` say what those reviews found: report again any "
                          "problem in these files that is still there.")
        title, text = by_slug[r["focus_area"]]
        if a.depth:
            title = ", ".join(r["focus_areas"])
            text = "\n\n".join(f"{slug} — {by_slug[slug][1]}" for slug in r["focus_areas"])
        title = title[0].lower() + title[1:] if title[1:2].islower() else title
        Path(r["brief"]).write_text(fill(
            "reviewer-brief.md", root=root, commit=commit[:12], section=sec_names[r["section"]], focus=title,
            focus_slug=r["focus_area"], focus_slugs=", ".join(r.get("focus_areas", [s for s, *_ in every_area])), focus_text=text,
            files="\n".join(listed), since_note=since_note, note=note_line(note), findings_file=r["findings_file"]))

    copies = pairs = None
    src = {p: i["blob"] for p, i in all_files.items() if i["kind"] == "source"}
    for r in across:
        r["brief"] = str(work / "briefs" / f"{r['id']}.md")
        r["findings_file"] = str(work / "findings" / f"{r['id']}.json")
        reviews.append(r)
        if "targets" in r:
            targets = sorted(r.pop("targets"))
            inventory = work / (r["id"] + ".txt")
            inventory.write_text("\n".join(targets) + "\n")
            title = ", ".join(by_slug[slug][0] for slug in r["focus_areas"])
            text = "\n\n".join(f"{slug} — {by_slug[slug][1]}" for slug in r["focus_areas"])
            Path(r["brief"]).write_text(fill(
                "overview-brief.md", root=root, commit=commit[:12], focus=title,
                focus_text=text, note=note_line(note),
                scope_note=f"Limit findings to the {len(targets)} paths listed in `{inventory}`.",
                findings_file=r["findings_file"]))
            continue
        scope_note = ""
        if not src.keys() <= want.keys():
            mine = sorted(p for p in want if p in src)
            scope_note = ("This review covers only part of the codebase, the files below. Start from them, read the "
                          "rest of the code as you need to, and report only problems that involve at least one of "
                          "them.\n\n"
                          + "\n".join(f"- `{p}`" for p in mine))
        extra = {}
        if r["focus_area"] == DUPLICATION:
            texts = read_blobs(src.values())
            found = [c for c in find_copies({p: texts.get(b, "") for p, b in src.items()})
                     if c["a"]["path"] in want or c["b"]["path"] in want]
            copies = len(found)
            pairs = len({(c["a"]["path"], c["b"]["path"]) for c in found})
            (work / "copies.md").write_text(render_copies(found, commit))
            if pairs > COPY_LIMIT:
                omitted = list(dict.fromkeys((c["a"]["path"], c["b"]["path"]) for c in found))[COPY_LIMIT:]
                (work / "omitted-pairs.json").write_text(json.dumps(omitted, indent=1))
            extra = {"copies_file": str(work / "copies.md"), "copies_count": copies}
        Path(r["brief"]).write_text(fill(
            f"{r['focus_area']}-brief.md", root=root, commit=commit[:12], scope_note=scope_note, note=note_line(note),
            findings_file=r["findings_file"], **extra))

    plan = {
        "version": 1, "id": rid, "commit": commit, "created": now().isoformat(), "root": root,
        "depth": a.depth, "label": getattr(a, "label", None), "estimate": budget, "selection": selection,
        "scope": a.scope, "paths": prefixes, "exclude": a.exclude, "focus_areas": names, "focus_areas_from": source,
        "max_lines": a.max_lines, "note": note, "work_dir": str(work), "report": str(RUNS / f"{rid}.md"),
        "uncommitted": dirty, "left_out": left_out,
        "kinds": kinds_summary(files, areas, [r["focus_area"] for r in across if r["focus_area"] in ACROSS]),
        "copies": copies, "copy_pairs": pairs, "sections": sections, "reviews": reviews,
    }
    (work / "plan.json").write_text(json.dumps(plan, indent=1))

    return {
        "run": rid,
        "plan": str(work / "plan.json"),
        "briefs": str(work / "briefs"),
        "report": plan["report"],
        "scope": a.scope, "paths": prefixes, "exclude": a.exclude, "focus_areas": plan["focus_areas"],
        "depth": a.depth, **budget,
        "copies_found": copies, "copy_pairs_omitted": max(0, (pairs or 0) - COPY_LIMIT),
        "uncommitted_files_not_recorded": dirty,
        "sections_preview": [{"id": s["id"], "name": s["name"], "files": len(s["files"]), "lines": s["lines"]}
                             for s in sections[:25]],
    }


def checkpoint(plan, g):
    return progress.write(plan, g, head(), sampling(plan, g["results"]), unread_files(plan, g["results"]))


def completed_coverage(plan, not_done, unread):
    blobs = {f["path"]: f["blob"] for s in plan["sections"] for f in s["files"]}
    dirty = set(plan.get("uncommitted", []))
    reads = {}
    for r in plan["reviews"]:
        ok = r["id"] not in not_done
        skipped = set(unread.get(r["id"], []))
        for f in r["files"]:
            for area in f.get("focus_areas", [r["focus_area"]]):
                reads.setdefault((f["path"], area), []).append(ok and f["path"] not in skipped)
    done_by_path = {}
    for (path, focus), parts in reads.items():
        if all(parts) and path not in dirty:
            done_by_path.setdefault(path, set()).add(focus)
    groups = {}
    for path, focus in sorted(done_by_path.items()):
        groups.setdefault(tuple(sorted(focus)), {})[path] = blobs[path]
    return [{"focus_areas": list(k), "files": v} for k, v in groups.items()]


def portable_record(plan, g, scan=None):
    incomplete = set(g["missing"]) | {r["review"] for r in g["invalid"]}
    saved = history.read(RUNS / (plan["id"] + ".json"))
    if saved.get("commit") == plan["commit"]:
        # Honor assignments explicitly rejected at record time.
        incomplete.update(saved.get("reviews", {}).get("not_done", []))
    unread = unread_files(plan, g["results"])
    incomplete.update(key for key, v in sampling(plan, g["results"]).items() if not v["limits"] or not v["sampled"])
    planned = len(plan["reviews"])
    done = planned - len(incomplete | set(unread))
    pending = sum(progress.state_of(f) in ("awaiting verification", "quote mismatch", "missing evidence method")
                  for f in g["findings"])
    record = {k: plan.get(k) for k in ("id", "commit", "depth", "scope", "paths", "focus_areas", "exclude")}
    record.update(format="codebase-review/1", date=plan["created"],
                  state="partial" if done < planned or pending or g["bad_verdicts"] else "reviewed",
                  reviews={"planned": planned, "done": done}, verification_batches=len(g["verification_batches"]),
                  files_in_scope=plan.get("estimate", {}).get("in_scope_files"),
                  covered=completed_coverage(plan, incomplete, unread))
    if scan:
        record["scan"] = history.scan_record(scan)
        if record["scan"]["commit"] != plan["commit"]:
            raise Fail("scan and review refer to different commits")
    return record


def cmd_archive(a):
    if a.catalog:
        a.catalog = a.catalog.resolve()
    if a.scan:
        a.scan = a.scan.resolve()
    enter_repo()
    if a.id and a.catalog:
        plan = load_plan(a.id)
        manifest = history.read(a.catalog / "catalog.json")
        if any(manifest.get(k) != plan[k] for k in ("id", "commit")):
            raise Fail("choose the export for the same review ID and commit")
        target = a.catalog / "review.json"
        data = portable_record(plan, gather(plan), a.scan)
    elif a.scan and not a.id and not a.catalog:
        data = history.scan_record(a.scan)
        target = STATE / "scans" / (data["id"] + ".json")
        target.parent.mkdir(parents=True, exist_ok=True)
    else:
        raise Fail("use --scan DIR or --id RUN --catalog DIR [--scan DIR]")
    progress.replace(target, json.dumps(data, indent=1) + "\n")
    out({"archive": str(target), "id": data["id"]})


def cmd_history(a):
    enter_repo()
    runs = load_runs()
    entries = [history.summary(r) for r in runs]
    entries.extend(history.scans(runs))
    for r in unfinished_runs():
        plan = load_plan(r["id"])
        if not any(item["id"] == r["id"] for item in entries):
            entries.append(dict(id=r["id"], commit=plan["commit"], date=plan["created"],
                                state="unfinished", depth=plan.get("depth"), reviews_planned=r["reviews"],
                                reviews_done=r["reviews_with_findings_file"], report=str(WORK / r["id"] / "plan.json")))
    entries.sort(key=lambda x: (x.get("date") or "", x["id"]), reverse=True)
    if a.id:
        entries = [r for r in entries if r["id"] == a.id]
        if not entries:
            raise Fail(f"no review or scan named {a.id}")
    if a.command == "diff":
        if not entries:
            raise Fail("no review or scan found. Run history to inspect saved baselines")
        selected = next((r for r in entries if r["state"] not in ("scan", "unfinished")), entries[0])
        row = next((r for r in runs if r["id"] == selected["id"]), selected)
        result = history.diff(git, row, a.to)
        if a.markdown:
            print(f"## {result['id']} · {result['changed_files']} changed files in {result['commits']} commits")
            for change in result["changes"][:50]:
                print(f"- {change['status']} {change['path']}" + (" · previously reviewed" if change.get("had_coverage") else ""))
            if len(result["changes"]) > 50:
                print("Showing 50 paths. Omit --markdown for all changes.")
        else:
            out(result)
        return
    if a.write_index:
        if a.id:
            raise Fail("write the shared index without --id")
        if history.INDEX.exists() and history.MARKER not in history.INDEX.read_text():
            raise Fail(f"refusing to overwrite an existing {history.INDEX}")
        visible = [history.summary(r) for r in runs] + history.scans(runs, local=False)
        visible.sort(key=lambda x: (x.get("date") or "", x["id"]), reverse=True)
        STATE.mkdir(exist_ok=True)
        progress.replace(history.INDEX, history.render(visible[:10], index=True))
    queues = [{"id": p.parent.name, "database": str(p)} for p in sorted(WORK.glob("*/issues.sqlite"))
              if not a.id or p.parent.name == a.id]
    if a.markdown:
        print(history.render(entries[:10]))
        if queues:
            print("## Local issue queues\n")
            for queue in queues[:10]:
                print(f"- `{queue['id']}` · `{queue['database']}`")
    else:
        out({"head": head(), "index": str(history.INDEX), "entries": entries, "queues": queues})


def run_local_queue(work, a):
    if a.action == "refresh":
        a.action = "stats"
    result = issues.run(work, a)
    if a.action == "stats":
        result.update(id=a.id, database=str(work / "issues.sqlite"))
    out(result)
    if a.action == "check" and result["remaining"]:
        raise Fail("catalog follow-up still outstanding")


def cmd_issues(a):
    if a.merges:
        a.merges = a.merges.resolve()
    if a.action in ("import", "export") and not a.catalog:
        raise Fail("provide --catalog for import or export")
    if a.catalog:
        a.catalog = a.catalog.resolve()
    if a.local:
        a.local = a.local.resolve()
        if a.action == "import":
            a.id = a.id or history.read(a.catalog / "catalog.json").get("id")
            if not a.id:
                raise Fail("missing catalogue ID")
            out(issues.import_catalog(a.local, a.catalog, a.id))
            return
        if a.action in ("export", "refresh"):
            raise Fail("use import --catalog to refresh an explicit --local queue")
        with issues.database(a.local) as db:
            queue_id = dict(db.execute("SELECT key, value FROM meta")).get("id")
            if not queue_id or (a.id and queue_id != a.id):
                raise Fail("local queue belongs to a different run")
            a.id = queue_id
        return run_local_queue(a.local, a)
    if a.action == "import":
        raise Fail("specify --local for the imported queue")
    enter_repo()
    published = {}
    for item in history.catalogs(git):
        published.setdefault(item["id"], []).append(Path(item["catalog"]))
    available = set(published) | set(run_ids()) | {p.parent.name for p in WORK.glob("*/issues.sqlite")}
    if not a.id:
        if not available and a.action == "add":
            a.id = "inbox"
        elif len(available) == 1:
            a.id = next(iter(available))
        else:
            raise Fail("choose --id from history or use --id inbox for manual bugs")
    if not re.fullmatch(r"[\w-]+", a.id):
        raise Fail("invalid review ID")
    work = WORK / a.id
    if not (work / "plan.json").exists():
        if a.action == "export":
            raise Fail("export requires the original review workspace")
        existing = None
        if (work / "issues.sqlite").exists():
            with issues.database(work) as db:
                existing = dict(db.execute("SELECT key, value FROM meta")).get("id")
            if existing and existing != a.id:
                raise Fail("local queue belongs to a different run")
        if not existing or (a.action == "refresh" and a.id != "inbox"):
            sources = published.get(a.id, [])
            if len(sources) > 1:
                raise Fail("multiple catalogues for this run. Choose one with import --local --catalog")
            if not sources and not (a.id == "inbox" and a.action == "add"):
                raise Fail("no findings for this ID. Run history or import --local --catalog")
            WORK.mkdir(parents=True, exist_ok=True)
            if not (WORK / ".gitignore").exists():
                (WORK / ".gitignore").write_text("*\n")
            if sources:
                issues.import_catalog(work, sources[0], a.id)
            else:
                work.mkdir(exist_ok=True)
                with issues.database(work, initialize=True, write=True) as db:
                    db.execute("INSERT OR IGNORE INTO meta VALUES('id', 'inbox')")
        return run_local_queue(work, a)
    plan = load_plan(a.id)
    if a.action == "export":
        g = gather(plan)
        checkpoint(plan, g)
        exported = issues.export_catalog(plan["work_dir"], a.catalog, plan)
        progress.replace(a.catalog / "review.json", json.dumps(portable_record(plan, g), indent=1) + "\n")
        out(exported)
        return
    if a.action == "refresh" or not (work / "issues.sqlite").exists():
        checkpoint(plan, gather(plan))
        if a.action == "refresh":
            a.action = "stats"
    if a.action == "check":
        gathered = gather(plan)
        status = checkpoint(plan, gathered)
        result = issues.run(plan["work_dir"], a)
        result["review_phase"] = status["phase"]
        result["complete"] = (status["phase"] in ("ready for synthesis", "recorded")
                              and not status["missing"] and not status["issues"] and not result["remaining"]
                              and not status["workers"]["active"] and result["total"] - result.get("manual", 0) == status["candidates"])
        if result["complete"]:
            # Duplicate chains must terminate at a standing finding.
            rollup.reconcile({f"{plan['id']}/{f['id']}": f for f in gathered["findings"]}, {})
        out(result)
        if not result["complete"]:
            raise Fail("review or issue follow-up still outstanding")
    else:
        run_local_queue(work, a)


def cmd_workers(a):
    enter_repo()
    plan = load_plan(a.id)
    work = Path(plan["work_dir"])
    if a.start:
        if head() != plan["commit"]:
            raise Fail("checkout changed since planning")
        known = any(r["id"] == a.start for r in plan["reviews"])
        if not known and a.start not in verification_inputs(work):
            raise Fail(f"{a.start} is not an assignment in this run")
        folder = "findings" if known else "verdicts"
        if (work / folder / f"{a.start}.json").exists():
            raise Fail("response already exists; inspect progress before retrying")
    out(workers.slots(work, limit=a.limit, start=a.start, finish=a.finish))


def response_stamp(work):
    """Detect in-place writes as well as replaced responses between watch ticks."""
    paths = [work / "verification-inputs.json"]
    for folder in ("findings", "verdicts"):
        paths.extend((work / folder).glob("*.json"))
    stamp = {}
    for path in paths:
        try:
            info = path.stat()
        except FileNotFoundError:
            continue
        stamp[path] = (info.st_ino, info.st_size, info.st_mtime_ns)
    return stamp


def cmd_progress(a):
    enter_repo()
    plan = load_plan(a.id)
    if a.watch is not None and a.watch < 1:
        raise Fail("--watch needs a positive interval in seconds")
    previous = last_stamp = None
    while True:
        # Reuse committed quote checks while only the clock or worker pool changes.
        stamp = response_stamp(Path(plan["work_dir"])) if a.watch else None
        if previous is None or stamp != last_stamp or plan.get("uncommitted"):
            gathered = gather(plan)
            last_stamp = stamp
        status = checkpoint(plan, gathered)
        if status != previous:
            print(json.dumps(status), flush=True)
            previous = status
        if not a.watch or status["phase"] in ("recorded", "checkout changed", "ready for synthesis"):
            return
        time.sleep(a.watch)


def cmd_collect(a):
    enter_repo()
    plan = load_plan(a.id)
    work = Path(plan["work_dir"])
    if any(job.startswith("verify-") for job in workers.slots(work)["active"]):
        raise Fail("wait for active verifiers before rewriting briefs, or use progress for a snapshot")
    g = gather(plan)
    findings = g["findings"]

    # Verifier briefs for findings with no verdict yet, one batch per section, whole groups together.
    sec_names = {s["id"]: s["name"] for s in plan["sections"]}
    sec_names["across"] = "across the codebase"
    taken = {p.stem for p in (work / "verdicts").glob("*.json")}
    inputs = verification_inputs(work)
    batches = []
    # A whole-area reader and a section reader may quote the same code. Keep
    # their reports together for verification without changing coverage.
    pending = {}
    for f in findings:
        if not f["verdict"] and f["quote_check"] == "ok":
            pending.setdefault(f["group"], set()).add(f["section"])
    pools = {}
    for f in findings:
        if not f["verdict"] and f["quote_check"] == "ok":
            sid = f["section"] if len(pending[f["group"]]) == 1 else "across"
            pools.setdefault(sid, []).append(f)
    for sid, todo in pools.items():
        name = sec_names[sid]
        by_group = {}
        for f in sorted(todo, key=lambda f: (f["group"], f["id"])):
            by_group.setdefault(f["group"], []).append(f)
        k = 0
        for chunk in chunked(by_group, VERIFY_BATCH):
            k += 1
            while f"verify-{sid}-{k}" in taken:
                k += 1
            bid = f"verify-{sid}-{k}"
            inputs[bid] = {f["id"]: candidate_version(f) for f in chunk}
            shown = [{key: f[key] for key in SHOWN_TO_VERIFIER if key in f} for f in chunk]
            brief = work / "briefs" / f"{bid}.md"
            verdicts_file = work / "verdicts" / f"{bid}.json"
            brief.write_text(fill(
                "verifier-brief.md", root=plan["root"], commit=plan["commit"][:12], section=name,
                findings=json.dumps(shown, indent=2), verdicts_file=str(verdicts_file), note=note_line(plan)))
            batches.append({"id": bid, "brief": str(brief), "verdicts_file": str(verdicts_file),
                            "findings": len(chunk)})

    progress.replace(work / "verification-inputs.json", json.dumps(inputs, indent=1))
    samples = sampling(plan, g["results"])
    merged = work / "findings.json"
    export = a.export_json or len(findings) <= INLINE_FINDINGS
    if export:
        progress.replace(merged, json.dumps({"run": plan["id"], "commit": plan["commit"], "findings": findings,
                                             "samples": samples}, indent=1))
    elif merged.exists():
        # Leave a pointer in place of a stale small-run snapshot when the run grows.
        progress.replace(merged, json.dumps({"run": plan["id"], "database": "issues.sqlite",
                                             "export": "collect --export-json"}, indent=1))

    mismatched = [f for f in findings if f["quote_check"] != "ok"]
    unread = unread_files(plan, g["results"])
    out({
        "run": plan["id"],
        "reviews": len(plan["reviews"]),
        "reviews_done": len(g["results"]),
        "missing_sampling_notes": [k for k, v in samples.items() if not v["sampled"] or not v["limits"]],
        "missing_evidence_methods": [f["id"] for f in findings if verdict_of(f) in STANDING
                                     and not f["verdict"].get("method")],
        "reviews_missing": g["missing"],
        "reviews_invalid": g["invalid"],
        "files_not_read": unread,
        "progress": checkpoint(plan, g),
        "findings": len(findings),
        "groups": len({f["group"] for f in findings}),
        "quote_not_found": {"count": len(mismatched),
                            "first": [{"id": f["id"], "file": f.get("file"), "line": f.get("line"),
                                       "why": f["quote_check"]} for f in mismatched[:10]]},
        "outcomes": count(map(outcome, findings)),
        "bad_verdicts": g["bad_verdicts"][:10],
        "standing_by_severity": standing_by_severity(findings),
        "verify_batches": batches,
        "findings_file": str(merged) if export else None,
        "issue_database": str(work / "issues.sqlite"),
    })


def listed(items, most=20):
    return ", ".join(items[:most]) + (f", and {len(items) - most} more" if len(items) > most else "")


def render_report(plan, g):
    fs = g["findings"]
    rank = {s: i for i, s in enumerate(SEVERITIES)}
    standing = sorted((f for f in fs if verdict_of(f) in STANDING),
                      key=lambda f: (rank[f["verdict"]["severity"]], verdict_of(f) != "confirmed",
                                     str(f.get("file", "")), f["line"] if isinstance(f.get("line"), int) else 0))
    dupes = {}
    for f in fs:
        if verdict_of(f) == "duplicate":
            dupes.setdefault(str(f["verdict"].get("duplicate_of") or ""), []).append(f["id"])
    unverified = [f for f in fs if outcome(f) == "unverified"]
    mismatched = [f for f in fs if outcome(f) == "quote not found"]

    where = f" under {', '.join(plan['paths'])}" if plan.get("paths") else ""
    L = [f"# Codebase review {plan['id']}", "",
         f"Commit `{plan['commit'][:12]}`, planned {plan['created'][:16].replace('T', ' ')} UTC. Scope: "
         f"{plan['scope']}{where}. Focus areas: {', '.join(plan['focus_areas'])}.", "",
         f"{SUMMARY_MARK}: the causes behind the findings, the few changes that would remove the most of them, in "
         "order, what the design gets right, and anything the review didn't cover. Then delete this comment. -->", "",
         "| Severity | Confirmed | Plausible |", "|---|---|---|"]
    for s in SEVERITIES:
        c = count(verdict_of(f) for f in standing if f["verdict"]["severity"] == s)
        L.append(f"| {s} | {c.get('confirmed', 0)} | {c.get('plausible', 0)} |")
    L += ["", f"Refuted: {sum(1 for f in fs if verdict_of(f) == 'refuted')}. "
              f"Merged as duplicates: {sum(len(v) for v in dupes.values())}. Not verified: {len(unverified)}. "
              f"Quote not found in the code: {len(mismatched)}.", ""]

    def entry(n, f):
        lines = [f"### {n}. {f.get('title') or 'Untitled'}", "",
                 f"`{f.get('file')}:{f.get('line')}` · {f['verdict']['severity']} · {verdict_of(f)} · "
                 f"{f['focus_area']} · `{f['id']}`", ""]
        related = [r for r in f.get("related") or [] if isinstance(r, dict)]
        if related:
            lines += ["Also at " + ", ".join(f"`{r.get('file')}:{r.get('line')}`" for r in related) + ".", ""]
        lines += [f"Evidence · {method_label(f)}", ""]
        if cause := f["verdict"].get("cause") or f.get("cause"):
            lines += [f"Cause · {cause}", ""]
        if f.get("scenario"):
            lines += [str(f["scenario"]).strip(), ""]
        if f.get("fix"):
            lines += [f"Fix: {str(f['fix']).strip()}", ""]
        lines += [f"Checked: {str(f['verdict'].get('reason')).strip()}", ""]
        if dupes.get(f["id"]):
            lines += ["Also reported as " + ", ".join(f"`{d}`" for d in dupes[f["id"]]) + ".", ""]
        return lines

    compact = len(fs) > INLINE_FINDINGS
    if compact:
        L += ["## Priority findings", "",
              f"Showing up to ten findings from {len(fs):,} candidates. These counts precede cross-batch merges.",
              f"Use `review.py issues stats --id {plan['id']}` in the original workspace or a checkout with the "
              "published catalogue. Use `review.py history` to locate the records.", ""]
        for f in standing[:10]:
            title = progress.plain(f.get("title") or "Untitled", limit=140)
            L.append(f"- **{f['verdict']['severity']}** · {verdict_of(f)} · {title} · `{f['id']}`")
        L.append("")
    else:
        headings = {DESIGN: "## Design", DUPLICATION: "## Repeated code and overlapping solutions"}
        parts = [(headings[s], [f for f in standing if f["review"] == s]) for s in ACROSS if s in plan["focus_areas"]]
        if any(r["id"].startswith("overview-") for r in plan["reviews"]):
            parts.append(("## Whole-area findings", [f for f in standing if f["review"].startswith("overview-")]))
        if plan["sections"]:
            parts.append(("## Findings in the sections", [f for f in standing if f["section"] != "across"]))
        n = 0
        for heading, found in parts:
            L += [heading, ""] + ([] if found else ["None.", ""])
            for f in found:
                n += 1
                L += entry(n, f)
        if unverified:
            L += ["## Not verified", ""]
            L += [f"- `{f['id']}` `{f.get('file')}:{f.get('line')}`: {f.get('title')}" for f in unverified] + [""]
        if mismatched:
            L += ["## Quote not found in the code", "",
                  "These findings quote code that isn't at the place they name, so no verifier saw them.", ""]
            L += [f"- `{f['id']}` `{f.get('file')}:{f.get('line')}`: {f.get('title')} ({f['quote_check']})"
                  for f in mismatched] + [""]

    not_done = {**{m: "no findings file" for m in g["missing"]},
                **{i["review"]: "findings file not valid" for i in g["invalid"]}}
    unread = unread_files(plan, g["results"])
    if samples := sampling(plan, g["results"]):
        L += ["## What the overview sampled", ""]
        for name, info in samples.items():
            if compact:
                L.append(f"- **{name}** · {len(info['sampled'])} sample entries · {info['findings']} candidates")
                continue
            L += [f"**{name}** · {info['findings']} candidates", "",
                  ", ".join(info["sampled"]) or "Sample unreported.", "",
                  "Limits · " + (info["limits"] or "Unreported"), ""]
    L += ["## Coverage", ""]
    if plan.get("selection"):
        L.append("- " + selection_text(plan["selection"]))
    elif plan.get("exclude"):
        L.append("- Excluded for this reading · " + ", ".join(f"`{p}`" for p in plan["exclude"]))
    if plan.get("depth"):
        L.append(f"- Depth: {plan['depth']}. Whole-area sampling grants no file coverage.")
    if plan["sections"]:
        L.append(f"- Sections: {len(plan['sections'])}, {sum(s['lines'] for s in plan['sections'])} lines.")
    L += [f"- Reviews finished: {len(plan['reviews']) - len(not_done)} of {len(plan['reviews'])}."
          + (" Not finished: " + listed([f"`{k}` ({v})" for k, v in sorted(not_done.items())]) + "."
             if not_done else "")]
    if unread:
        L.append("- Files a reviewer didn't read, which stay outstanding: "
                 + listed([f"`{p}` ({r})" for r, paths in sorted(unread.items()) for p in paths]) + ".")
    if plan.get("copies") is not None:
        L.append(f"- Repeated blocks found by comparing the source files line by line: {plan['copies']}.")
    if (pairs := plan.get("copy_pairs") or 0) > COPY_LIMIT:
        L.append(f"- Copy pairs shown to the reviewer: {COPY_LIMIT} of {pairs}. Omitted: {pairs - COPY_LIMIT}.")
        if (Path(plan["work_dir"]) / "omitted-pairs.json").exists():
            L.append("- The work folder lists the remaining pairs in `omitted-pairs.json`.")
    no_focus = [f"{k} ({v['files']} files)" for k, v in (plan.get("kinds") or {}).items()
                if v["files"] and not v["focus_areas"]]
    if no_focus:
        L.append(f"- Not reviewed, because no focus area in this run applies to them: {', '.join(no_focus)}.")
    left = {k: v for k, v in (plan.get("left_out") or {}).items() if v}
    if left:
        L.append("- Left out: " + ", ".join(f"{v} {k.replace('_', ' ')}" for k, v in left.items()) + ".")
    if plan.get("uncommitted"):
        L.append("- Reviewed but not recorded, because they had uncommitted changes: "
                 + ", ".join(f"`{p}`" for p in plan["uncommitted"]) + ".")
    L += ["", "A section with no findings means these reviewers found nothing there, not that it has no bugs."]
    return "\n".join(L).rstrip() + "\n"


def cmd_report(a):
    enter_repo()
    plan = load_plan(a.id)
    report = Path(plan["report"])
    if report.exists() and not a.force:
        raise Fail(f"{report} already exists; edit it, or pass --force to write the skeleton over it")
    g = gather(plan)
    checkpoint(plan, g)
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(render_report(plan, g))
    fs = g["findings"]
    out({"report": str(report),
         "outcomes": count(map(outcome, fs)),
         "standing_by_severity": standing_by_severity(fs),
         "next": "write the summary at the marked place at the top, and merge findings that are the same problem"})


def cmd_record(a):
    enter_repo()
    plan = load_plan(a.id)
    report = Path(plan["report"])
    if not report.exists():
        raise Fail(f"there is no report at {report}; write it there first (`report` writes its skeleton), "
                   "then record the run")
    g = gather(plan)
    failed = {x.strip() for x in (a.failed or "").split(",") if x.strip()}
    unknown = failed - {r["id"] for r in plan["reviews"]}
    if unknown:
        raise Fail(f"--failed names {', '.join(sorted(unknown))}, which is not a review in run {plan['id']}")
    not_done = set(g["missing"]) | {i["review"] for i in g["invalid"]} | failed
    unread = unread_files(plan, g["results"])

    covered = completed_coverage(plan, not_done, unread)
    dirty = set(plan.get("uncommitted", []))
    fs = g["findings"]
    outcomes = count(map(outcome, fs))

    rec = RUNS / f"{plan['id']}.json"
    earlier, _ = read_json(rec) if rec.exists() else (None, None)
    recorded = (earlier.get("recorded") if isinstance(earlier, dict) else None) or \
        datetime.datetime.now(datetime.timezone.utc).isoformat()
    record = {
        "version": 1, "id": plan["id"], "commit": plan["commit"], "date": plan["created"],
        "recorded": recorded, "depth": plan.get("depth"), "exclude": plan.get("exclude", []), "scope": plan["scope"], "paths": plan["paths"],
        "focus_areas": plan["focus_areas"], "report": str(report),
        "reviews": {"planned": len(plan["reviews"]), "done": len(plan["reviews"]) - len(not_done),
                    "not_done": sorted(not_done)},
        "samples": sampling(plan, g["results"]),
        "selection": plan.get("selection"),
        "evidence": count(method_label(f) for f in fs if verdict_of(f) in STANDING),
        "verification_batches": len(g["verification_batches"]),
        "files_not_read": unread,
        "uncommitted_not_recorded": sorted(dirty),
        "findings": {"candidates": len(fs), "outcomes": outcomes, "standing_by_severity": standing_by_severity(fs)},
        "files_in_scope": plan.get("estimate", {}).get("in_scope_files"),
        "covered": covered,
    }
    RUNS.mkdir(parents=True, exist_ok=True)
    rec.write_text(json.dumps(record, indent=1) + "\n")

    warnings = []
    if outcomes.get("unverified"):
        warnings.append(f"{outcomes['unverified']} findings have no verdict; the report should say they are unverified")
    if SUMMARY_MARK in report.read_text():
        warnings.append("the report still has the placeholder for its summary")
    result = {"record": str(rec), "report": str(report), "reviews": record["reviews"],
              "files_recorded": sum(len(g["files"]) for g in covered),
              "head_moved_since_plan": head() != plan["commit"], "warnings": warnings}
    if a.commit:
        paths = [str(rec), str(report)] + [str(f) for f in (STATE / ".gitignore",) if f.exists()]
        git("add", "--", *paths)
        if git("status", "--porcelain", "--", *paths).strip():
            standing = sum(outcomes.get(v, 0) for v in STANDING)
            msg = (f"Codebase review {plan['id']}: {plan['scope']} at {plan['commit'][:7]}, "
                   f"{record['reviews']['done']} of {record['reviews']['planned']} reviews, {standing} findings")
            git("commit", "-m", msg, "--only", "--", *paths)
            result["committed"] = git("rev-parse", "--short", "HEAD").strip()
        else:
            result["committed"] = None
            result["note"] = "the record and report were already committed as they are"
    out(result)


def cmd_summary(a):
    if a.merges:
        a.merges = a.merges.resolve()
    enter_repo()
    plans = [load_plan(rid) for rid in a.id or [None]]
    if len({p["commit"] for p in plans}) != 1 or len({p["id"] for p in plans}) != len(plans):
        raise Fail("choose distinct runs from one commit")
    rows, runs, warnings, covered = {}, [], [], set()
    for plan in plans:
        rid = plan["id"]
        g = gather(plan)
        samples = sampling(plan, g["results"])
        record, _ = read_json(RUNS / f"{rid}.json")
        if record:
            covered.update(p for section in record["covered"] for p in section["files"])
        else:
            warnings.append(f"{rid} has no coverage record yet.")
        if g["missing"] or g["invalid"] or g["bad_verdicts"] or unread_files(plan, g["results"]):
            warnings.append(f"{rid} has incomplete reviews, unread files or invalid verdicts. Check collect.")
        if any(not v["limits"] or not v["sampled"] for v in samples.values()):
            warnings.append(f"{rid} is missing overview sampling notes.")
        for f in g["findings"]:
            rows[f"{rid}/{f['id']}"] = f
        runs.append({"id": rid, "depth": plan.get("depth") or "per area",
                     "target": plan.get("label") or ", ".join(plan["paths"]) or "Whole repository", "areas": plan["focus_areas"],
                     "planned": len(plan["reviews"]), "done": len(g["results"]) if not record else record["reviews"]["done"],
                     "batches": len(g["verification_batches"]),
                     "samples": samples, "candidates": len(g["findings"]), "report": plan["report"]})
    merges, error = read_json(a.merges) if a.merges else ({}, None)
    if error:
        raise Fail(error)
    data = rollup.reconcile(rows, merges)
    if data["evidence"].get("Method unreported"):
        warnings.append("Some confirmed findings have no verification method on file.")
    if data["raw"].get("unverified") or data["raw"].get("quote not found"):
        warnings.append("Some candidates have no checked verdict. See the raw counts.")
    if any(i["severity_conflict"] for i in data["issues"]):
        warnings.append("Merged reports differ in severity. Check the primary ratings.")
    if head() != plans[0]["commit"]:
        warnings.append("HEAD moved after planning. Coverage belongs to the reviewed commit.")
    data.update(commit=plans[0]["commit"], runs=runs, recorded_files=len(covered), warnings=warnings)
    if a.markdown:
        print(rollup.markdown(data))
    else:
        out(data)


def add_commands(sub):
    for command, help_text in (("history", "discover reviews, scans and catalogues"), ("diff", "compare with a reviewed commit")):
        p = sub.add_parser(command, help=help_text)
        p.add_argument("--id", help="review or scan ID")
        p.add_argument("--markdown", action="store_true", help="compact human-readable output")
        if command == "history":
            p.add_argument("--write-index", action="store_true", help="write the ten latest shared entries to .codebase-review/README.md")
        else:
            p.add_argument("--to", default="HEAD", help="target Git revision")
    p = sub.add_parser("archive", help="save scan metadata or add coverage to an existing catalogue")
    p.add_argument("--id")
    p.add_argument("--catalog", type=Path)
    p.add_argument("--scan", type=Path)
    p = sub.add_parser("status", help="the last review, what changed since, and the size of each scope")
    p.add_argument("--max-lines", type=int, default=DEFAULT_MAX_LINES,
                   help=f"the most lines in one section, for the estimates (default {DEFAULT_MAX_LINES})")
    p = sub.add_parser("preview", help="compare review depths without writing a plan or starting agents")
    p.add_argument("--scope", choices=SCOPES, default="outstanding")
    p.add_argument("--mix", type=Path, help="JSON file of selections with depth, paths and focus")
    p.add_argument("--include-patch", action="append", default=[], help="exact vendor patch to include (repeatable)")
    p.add_argument("--exclude", action="append", default=[], help="omit this path or glob from review (repeatable)")
    p.add_argument("--paths", help="folders or files, comma-separated")
    p.add_argument("--focus", help="areas, comma-separated")
    p.add_argument("--max-lines", type=int, default=DEFAULT_MAX_LINES)
    p.add_argument("--markdown", action="store_true", help="show the comparison for the user")
    p = sub.add_parser("plan", help="split a scope into sections and reviews, and write the plan and briefs")
    p.add_argument("--depth", choices=DEPTHS, help="review depth (omit for the original per-area layout)")
    p.add_argument("--max-reviewers", type=int, help="refuse to plan above this initial reviewer count")
    p.add_argument("--scope", required=True, choices=SCOPES,
                   help="all: everything; changed: files changed since their last review; "
                        "outstanding: everything not reviewed in its current form")
    p.add_argument("--mix", type=Path, help="JSON file of selections with depth, paths and focus")
    p.add_argument("--include-patch", action="append", default=[], help="exact vendor patch to include (repeatable)")
    p.add_argument("--exclude", action="append", default=[], help="omit this path or glob from review (repeatable)")
    p.add_argument("--paths", help="only these folders or files, comma-separated, from the repository root")
    p.add_argument("--focus", help=f"only these focus areas, comma-separated (default: all of them, and "
                                   f"{' and '.join(ACROSS)}, each judged by one reviewer across the codebase)")
    p.add_argument("--max-lines", type=int, default=DEFAULT_MAX_LINES,
                   help=f"the most lines in one section (default {DEFAULT_MAX_LINES})")
    p.add_argument("--note", help="context every reviewer and verifier should have, added to each brief")
    p = sub.add_parser("progress", help="save a running report and a list of unfinished assignments")
    p.add_argument("--id", required=True, help="run id from plan")
    p.add_argument("--watch", type=int, metavar="SECONDS", help="refresh periodically and print changes as JSON lines")
    issues.arguments(sub.add_parser("issues", help="query and work through the issue queue"))
    p = sub.add_parser("workers", help="inspect and control parallel assignments in one run")
    p.add_argument("--id", required=True, help="run id from plan")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--limit", type=int, help="maximum active assignments, zero pauses new starts")
    group.add_argument("--start", help="reserve a slot for this assignment before dispatch")
    group.add_argument("--finish", help="release a slot after this assignment stops")
    p = sub.add_parser("collect", help="gather findings and verdicts, and write the verifier briefs")
    p.add_argument("--id", help="the run (default: the latest planned run)")
    p.add_argument("--export-json", action="store_true", help="also export all evidence as findings.json for large runs")
    p = sub.add_parser("summary", help="combine findings and coverage from runs at one commit")
    p.add_argument("--id", action="append", help="run id, repeat for mixed scopes (default latest)")
    p.add_argument("--merges", type=Path, help="JSON object mapping secondary run/finding ids to primary ids")
    p.add_argument("--markdown", action="store_true", help="draft a compact chat summary")
    p = sub.add_parser("report", help="write the skeleton of the report")
    p.add_argument("--id", help="the run (default: the latest planned run)")
    p.add_argument("--force", action="store_true", help="write over a report that already exists")
    p = sub.add_parser("record", help="write the record of what the run covered")
    p.add_argument("--id", help="the run (default: the latest planned run)")
    p.add_argument("--failed", help="reviews to leave out of the record, comma-separated, though they wrote findings")
    p.add_argument("--commit", action="store_true",
                   help="commit the record and the report, and nothing else, whatever else is staged")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    add_commands(sub)
    return dispatch(ap, ap.parse_args(argv))


def dispatch(ap, a):
    if getattr(a, "mix", None):
        a.mix = a.mix.resolve()
    if getattr(a, "max_lines", 1) < 1:
        ap.error("--max-lines must be a positive number of lines")
    commands = {"history": cmd_history, "diff": cmd_history, "archive": cmd_archive, "summary": cmd_summary,
                "preview": cmd_preview, "status": cmd_status, "plan": cmd_plan,
                "progress": cmd_progress, "workers": cmd_workers, "issues": cmd_issues, "collect": cmd_collect,
                "report": cmd_report, "record": cmd_record}
    try:
        commands[a.command](a)
    except Fail as e:
        print(f"review_state: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
