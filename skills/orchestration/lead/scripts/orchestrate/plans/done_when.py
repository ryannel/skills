"""The done-when file: loading and checking it, its definitions, and what each role may change."""
from __future__ import annotations

import json
from pathlib import Path

from orchestrate import terms
from orchestrate import helpers
from orchestrate import repository
from orchestrate.plans import layout
from orchestrate.plans import old_names
from orchestrate import settings


def load_done(worktree: Path, module: str, prof: dict | None = None) -> dict:
    prof = prof or settings.profile(worktree)
    path = worktree / layout.done_rel(prof, module)
    try:
        if not path.exists():
            path = worktree / layout.done_rel(prof, layout.module_stem(worktree, prof, module))
        return json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError, SystemExit) as e:
        return {"unreadable": f"{path} couldn't be read: {e}"}


def validate(done, module: str = "", milestones: dict | None = None) -> list[str]:
    """The structural problems that would let a work package through without proof, or leave the queue stuck."""
    if isinstance(done, dict) and done.get("unreadable"):
        return [done["unreadable"]]
    if not isinstance(done, dict) or not isinstance(done.get("work_packages"), list) or not done["work_packages"]:
        return ["the file needs a non-empty \"work_packages\" list"]
    problems, seen = [], set()
    order = [m.get("id") if isinstance(m, dict) else None for m in done["work_packages"]]
    for index, m in enumerate(done["work_packages"]):
        if not isinstance(m, dict):
            problems.append(f"work package {index + 1} isn't an object")
            continue
        mid = m.get("id")
        if not isinstance(mid, str) or not mid:
            problems.append(f"work package {index + 1} has no string id")
            mid = f"#{index + 1}"
        if mid in seen:
            problems.append(f"duplicate work package id {mid}")
        seen.add(mid)
        if m.get("status") not in terms.STATUSES:
            problems.append(f"{mid}: status {m.get('status')!r} isn't one of {sorted(terms.STATUSES)}")
        if m.get("status") == "parked" and not (
                isinstance(m.get("park_reason"), str) and m["park_reason"].strip()):
            problems.append(f"{mid}: a parked work package needs a park_reason")
        if m.get("status") == "blocked":
            b = m.get("blocked")
            if not isinstance(b, dict) or b.get("reason") not in terms.BLOCK_REASONS or not isinstance(b.get("what",
                                                                                                             ""), str):
                problems.append(f"{mid}: blocked, but \"blocked\" should be an object like {{\"reason\": "
                                f"\"needs_context\", \"what\": \"...\"}}, with reason one of "
                                f"{', '.join(terms.BLOCK_REASONS)}")
        for counter in terms.COUNTS:
            if not old_names.is_count(m.get(counter, 0)):
                problems.append(f"{mid}: {counter} {m.get(counter)!r} isn't a whole number of 0 or more")
        items = m.get("items")
        if not isinstance(items, list) or not items:
            problems.append(f"{mid}: no items")
            items = []
        problems += findings_problems(m, mid, items)
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item.get("id"):
                problems.append(f"{mid}: an item has no string id")
                continue
            iid = item["id"]
            if iid in seen:
                problems.append(f"duplicate item id {iid}")
            seen.add(iid)
            bad = [k for k in terms.TEXT_KEYS if k in item and not isinstance(item[k], str)]
            if bad:
                problems.append(f"{iid}: {', '.join(bad)} should be text")
            if not item.get("statement"):
                problems.append(f"{iid}: no statement")
            if not any(item.get(k) for k in ("check", "inspect", "ask")):
                problems.append(f"{iid}: no check, inspect or ask, so nothing proves it")
            if item.get("builder_result", "open") not in terms.BUILDER_RESULTS:
                problems.append(f"{iid}: builder_result {item.get('builder_result')!r} isn't one of "
                                f"{sorted(terms.BUILDER_RESULTS)}")
            if item.get("verdict", "") not in terms.VERDICTS:
                problems.append(f"{iid}: verdict {item.get('verdict')!r} isn't one of {sorted(terms.VERDICTS - {''})}")
            if "reads" in item:
                problems += reads_problems(iid, item)
            if "needs" in item:
                n = item["needs"]
                if not isinstance(n, dict) or n.get("type") not in terms.NEEDS_TYPES or not isinstance(n.get("what"),
                                                                                                       str) \
                        or not n["what"].strip():
                    problems.append(f"{iid}: needs {n!r} should be an object like {{\"type\": \"access\", \"what\": "
                                    f"\"approve Computer Use for IINA\"}}, with type one of "
                                    f"{', '.join(terms.NEEDS_TYPES)}")
        if "closes" in m and (problem := milestone_mark_problem(mid, m["closes"], milestones)):
            problems.append(problem)
        if "alone" in m and not isinstance(m["alone"], bool):
            problems.append(f"{mid}: alone {m['alone']!r} should be true or false")
        deps = m.get("depends_on", [])
        if not isinstance(deps, list) or not all(isinstance(n, str) and terms.NEED.match(n) for n in deps):
            problems.append(f"{mid}: depends_on {deps!r} should be a list like [\"WP2\", \"CORE:WP3\"]")
            continue
        for need in deps:
            other, target = terms.NEED.match(need).groups()
            if other and other.upper() != module.upper():
                continue
            if target not in order:
                problems.append(f"{mid}: depends on {target}, which isn't in this module")
            elif order.index(target) >= index:
                problems.append(f"{mid}: depends on {target}, which comes at or after it, so it can never start "
                                "(work packages in a module run in order)")
    return problems


def reads_problems(iid: str, item: dict) -> list[str]:
    """What's wrong with an item's `reads`: the git pathspecs, relative to the repository's top, naming the files its
    check reads, so the script can reuse the check's pass while those files stay the same."""
    reads = item["reads"]
    if not isinstance(reads, list) or not reads or not all(isinstance(p, str) and p.strip() for p in reads):
        return [f"{iid}: reads {reads!r} should be a non-empty list of git pathspecs, like [\"src/render/\", "
                "\"models/*.json\"]"]
    problems = []
    if not item.get("check"):
        problems.append(f"{iid}: reads names the files a check reads, but the item has no check")
    if bad := [p for p in reads if p.startswith("/") or ".." in Path(p).parts]:
        problems.append(f"{iid}: reads {', '.join(map(repr, bad))} should be relative to the repository's top")
    return problems


def findings_problems(m: dict, mid: str, items: list) -> list[str]:
    """What's wrong with a work package's `findings`: the reviewer's list of the Must Fix findings of its last review,
    each with a short `name` kept the same from review to review, the `item` it fails (none for a defect outside the
    items), `different` saying how a new failure of an item that failed before isn't the same defect, and `planner`
    saying why only a planner can settle it."""
    found = m.get("findings", [])
    if not isinstance(found, list):
        return [f"{mid}: findings should be a list"]
    ids = {i.get("id") for i in items if isinstance(i, dict)}
    problems, names = [], set()
    for f in found:
        if not isinstance(f, dict) or not isinstance(f.get("name"), str) or not f["name"].strip():
            problems.append(f"{mid}: each finding needs a short name")
            continue
        if f["name"] in names:
            problems.append(f"{mid}: two findings are named {f['name']!r}")
        names.add(f["name"])
        if "item" in f and f["item"] not in ids:
            problems.append(f"{mid}: finding {f['name']!r} names item {f['item']!r}, which isn't one of {mid}'s")
        if "different" in f and not isinstance(f["different"], str):
            problems.append(f"{mid}: finding {f['name']!r}: different should be text")
        if "planner" in f and not (isinstance(f["planner"], str) and f["planner"].strip()):
            problems.append(f"{mid}: finding {f['name']!r}: planner should say why only a planner can settle it")
    return problems


def run_free_definitions(work_package: dict) -> str:
    """The definitions hash with the fields in RUN_KEYS left out: what the work package asks for, whatever lock its checks
    take or files they name."""
    return old_names.definitions({**work_package, "items": [{k: v for k, v in i.items() if k not in terms.RUN_KEYS}
                                               for i in work_package.get("items") or []]})


def relabel_only(before: dict | None, after: dict, entry: dict | None) -> bool:
    """Whether `after` differs from the authorised `before` only in the fields in RUN_KEYS."""
    return bool(before and entry) and entry.get("definitions") == old_names.definitions(before) and \
        old_names.definitions(before) != old_names.definitions(after) and run_free_definitions(before) == run_free_definitions(after)


def changed_items(before: dict, after: dict) -> list[str]:
    """What a design re-review should read: each item (or work package) added, removed or redefined between two
    done-when documents, as `WP2.3 changed`, `WP3 added` and the like, in the newer document's order."""
    def index(doc: dict) -> tuple[dict, dict]:
        ms, items = {}, {}
        for m in doc.get("work_packages") or []:
            ms[m.get("id")] = (m.get("quality_bar"), m.get("depends_on") or [])
            items[m.get("id")] = {i.get("id"): {k: i.get(k) for k in terms.DEFINITION_KEYS if k not in terms.RUN_KEYS}
                                  for i in m.get("items") or []}
        return ms, items
    (old_ms, old_items), (new_ms, new_items) = index(before), index(after)
    out = []
    for mid, spec in new_ms.items():
        if mid not in old_ms:
            out.append(f"{mid} added")
            continue
        if spec != old_ms[mid]:
            out.append(f"{mid}'s quality_bar or depends_on changed")
        was, now = old_items[mid], new_items[mid]
        out += [f"{iid} added" if iid not in was else f"{iid} changed" for iid in now if now[iid] != was.get(iid)]
        out += [f"{iid} removed" for iid in was if iid not in now]
    return out + [f"{mid} removed" for mid in old_ms if mid not in new_ms]


def path_at(worktree: Path, commit: str, path: str) -> str | None:
    """The name `path` had at `commit`, following renames such as `migrate`'s back from HEAD; None if it didn't
    exist then."""
    if repository.show(worktree, commit, path) is not None:
        return path
    out = repository.git(worktree, "log", "--follow", "--name-only", "--format=%x00%H", "--", path).stdout
    for block in out.split("\x00")[1:]:
        lines = [x for x in block.splitlines() if x.strip()]
        if len(lines) >= 2 and repository.is_ancestor(worktree, lines[0], commit):
            return lines[1] if repository.show(worktree, commit, lines[1]) is not None else None
    return None


def design_changes(worktree: Path, rec: dict, done_path: str, now: dict, design_path: str | None = None,
                   design_now: str | None = None, plan_path: str | None = None,
                   plan_now: str | None = None) -> tuple[str, bool | None]:
    """(the sentence a design re-review's prompt carries, whether anything changed). It says what changed in the
    done-when file and the design since the last design review, so the reviewer reads those parts rather than
    working the diff out. The work packages' plan counts too, because a design review can ask for a change there,
    such as a handoff between work packages, and a planner's fix to it has to reach a reviewer. When the script can't compare, it says so and names the earlier review, rather than
    staying silent. ("", None) for a first review; None also when it couldn't compare."""
    last = rec.get("design") or {}
    if not last.get("commit"):
        return "", None
    where = f"{last.get('review') or 'the last design review'}, at {last['commit'][:12]}"
    old_done = path_at(worktree, last["commit"], done_path)
    try:
        then = old_names.upgrade_doc(json.loads(repository.show(worktree, last["commit"],
                                                                old_done) or "")) if old_done else None
    except (json.JSONDecodeError, SystemExit):
        then = None
    if then is None:
        return (f"The script couldn't compare the plan with the last design review ({where}), because it can't read "
                f"{done_path} as it was then. Find what changed yourself, starting from that review's findings. "), None
    changed = changed_items(then, now)
    if design_path and last.get("hash") and design_now is not None and helpers.text_hash(design_now) != last["hash"]:
        changed.append(f"the design document ({design_path})")
    old_plan = path_at(worktree, last["commit"], plan_path) if plan_path and plan_now is not None else None
    if plan_path and plan_now is not None and (not old_plan or repository.show(worktree, last["commit"],
                                                                               old_plan) != plan_now):
        changed.append(f"the work packages' plan ({plan_path})")
    if not changed:
        return f"Nothing in the items, the design or the plan has changed since the last design review ({where}). ", False
    return (f"Since the last design review ({where}), these changed: {', '.join(changed)}. Read each one against "
            "that review's findings. "), True


def find(done: dict, mid: str) -> dict:
    for m in done["work_packages"]:
        if m["id"] == mid:
            return m
    raise SystemExit(f"error: work package {mid} not in done-when file")


def needs_review(work_package: dict, done: dict, entry: dict | None = None) -> bool:
    """`inspect` and `ask` need the reviewer's judgement, and so does the module's last work package, whose review reads
    the whole module, and the last work package of each stretch a planner wrote (`ends_stretch` in its record), which
    stays reviewed when the next stretch is planned while it builds. Other work packages close on their checks. A
    stretch that ends on an item the user judges isn't reviewed for being a stretch's end, but the user's pick
    between options is still reviewed: the work packages after it have no items yet, so it is the done-when file's last
    work package, which is always reviewed."""
    if any(i.get("inspect") or i.get("ask") for i in work_package["items"]):
        return True
    if work_package["id"] == done["work_packages"][-1]["id"]:
        return True
    return bool((entry or {}).get("ends_stretch")) and not asks_the_user(work_package)


def needs_of(work_package: dict, module: str) -> list[tuple[str, str]]:
    """The work package's `depends_on` as (MODULE, work package) pairs; a bare id means this module."""
    out = []
    for need in work_package.get("depends_on") or []:
        m = terms.NEED.match(str(need))
        if m:
            out.append(((m.group(1) or module).upper(), m.group(2)))
    return out


def passing(work_package: dict) -> int:
    return sum(1 for item in work_package["items"] if item.get("builder_result") == "pass")


BUILDER_FIELDS = {"status"}, {"builder_result", "evidence"}
REVIEWER_FIELDS = {"status", "findings"}, {"verdict", "review"}


def milestone_mark_problem(mid: str, label, milestones: dict | None) -> str | None:
    if not isinstance(label, str) or not old_names.MILESTONE_SLUG.fullmatch(label):
        return f"{mid}: closes must be a milestone slug, such as first-release"
    if milestones is not None and label not in milestones:
        return f"{mid}: closes names milestone/{label}, which isn't in the vision and scope document"
    return None


def milestone_mark_problems(doc: dict, milestones: dict) -> list[str]:
    rows = doc.get("work_packages") if isinstance(doc, dict) else None
    return [problem for m in rows if isinstance(m, dict) and "closes" in m
            and (problem := milestone_mark_problem(m.get("id") or "work package", m["closes"], milestones))] \
        if isinstance(rows, list) else []


def milestone_mark_changes(before: dict | None, after: dict | None) -> list[str]:
    """The work packages whose milestone mark was added, removed or changed."""
    def marks(doc):
        rows = doc.get("work_packages") if isinstance(doc, dict) else None
        return {m["id"]: m["closes"] for m in rows
                if isinstance(m, dict) and isinstance(m.get("id"), str) and "closes" in m} \
            if isinstance(rows, list) else {}
    old, new = marks(before), marks(after)
    return [f"{mid}: changed closes, which only a planner can set through plan"
            for mid in sorted(old.keys() | new.keys()) if mid not in old or mid not in new or old[mid] != new[mid]]


def delta_problems(before: dict | None, after: dict, role: str, mid: str | None = None,
                   upstream: list | dict | None = None) -> list[str]:
    """What the role changed in a done-when file that it doesn't own. `upstream` holds other versions the file may
    legitimately match field by field: the script's own writes that a rebase brought in."""
    if isinstance(upstream, dict):
        upstream = [upstream]
    problems = []
    if role == "plan":
        old = {m.get("id"): m for m in (before or {}).get("work_packages", [])}
        for m in after["work_packages"]:
            was = old.get(m["id"], {})
            if m.get("status") in ("ready_for_review", "done") and was.get("status") != m.get("status"):
                problems.append(f"{m['id']}: a planner can't set status {m['status']}")
            was_items = {i.get("id"): i for i in was.get("items", [])}
            for i in m["items"]:
                w = was_items.get(i["id"], {})
                for key in ("builder_result", "verdict"):
                    if i.get(key) == "pass" and w.get(key) != "pass":
                        problems.append(f"{i['id']}: a planner can't set {key} pass")
        return problems
    ids = lambda d: [m.get("id") for m in d["work_packages"]]
    top = lambda d: {k: v for k, v in d.items() if k != "work_packages"}
    versions = [v for v in [before, *(upstream or [])] if isinstance(v, dict) and ids(v) == ids(after)]
    if not versions:
        return ["added, removed or reordered work packages"]
    if all(top(after) != top(v) for v in versions):
        problems.append("changed the file's top-level fields")
    own_m, own_i = BUILDER_FIELDS if role == "build" else REVIEWER_FIELDS if role == "review" else (set(), set())
    item_ids = lambda m: [i.get("id") for i in m.get("items", [])]
    for index, a in enumerate(after["work_packages"]):
        olds = [v["work_packages"][index] for v in versions]
        if a["id"] != mid or role == "design":
            if all(a != b for b in olds):
                problems.append(f"{a['id']}: changed, but this {role} was given " + (mid or "the design"))
            continue
        b = olds[0]
        keys = (set(a) | set(b)) - own_m - {"items"}
        bad = sorted(k for k in keys if all(a.get(k) != o.get(k) for o in olds))
        if bad:
            problems.append(f"{mid}: changed {', '.join(bad)}, which belong to someone else")
        olds = [o for o in olds if item_ids(o) == item_ids(a)]
        if not olds:
            problems.append(f"{mid}: added, removed or reordered items")
            continue
        for n, ai in enumerate(a["items"]):
            others = [o["items"][n] for o in olds]
            bad = sorted(k for k in (set(ai) | set(others[0])) - own_i if all(ai.get(k) != o.get(k) for o in others))
            if bad:
                problems.append(f"{ai['id']}: changed {', '.join(bad)}, which belong to someone else")
        if role == "build" and a.get("status") not in ("not_started", "in_progress", "ready_for_review", "done"):
            problems.append(f"{mid}: a builder can't set status {a.get('status')}")
        if role == "review":
            if b.get("status") != "ready_for_review":
                problems.append(f"{mid}: was {b.get('status')}, not ready_for_review, so there was nothing to review")
            elif a.get("status") not in ("done", "in_progress"):
                problems.append(f"{mid}: a review sets status done (pass) or in_progress (fail), not {a.get('status')}")
    return problems


def asks_the_user(m: dict) -> bool:
    """Whether a work package has an item only the user can judge, such as choosing one of a set of options."""
    return any((i.get("needs") or {}).get("type") == "human_feedback" for i in m.get("items") or []
               if isinstance(i, dict))
