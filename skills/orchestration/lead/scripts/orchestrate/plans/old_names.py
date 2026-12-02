"""Names and layouts from before 2.0 and 3.0, and the text rewrites `migrate` shares."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
from pathlib import Path

import observability_model

from orchestrate import config
from orchestrate import terms
from orchestrate import commandline
from orchestrate import repository
from orchestrate.plans import layout
from orchestrate import titles
from orchestrate import evidence


# the settings lines' labels before 2.0, and `Owner decides` before 2.2
OLD_LABELS = {"Check": "Test command", "Integrate": "Merge", "Owner decides": "Human decides"}
OLD_FIELD_LABELS = {new.lower(): old.lower() for old, new in OLD_LABELS.items()}


def rename_labels(text: str) -> str:
    """The settings file with its `Check:` and `Integrate:` lines given their 2.0 labels."""
    for old, new in OLD_LABELS.items():
        if evidence.profile_value(text, new) is None:
            text = re.sub(rf"^(\s*[-*]\s*\*\*){re.escape(old)}(:\*\*)", rf"\g<1>{new}\g<2>", text, count=1,
                          flags=re.IGNORECASE | re.MULTILINE)
    return text


def old_names_here(tree: Path, plans: str, settings: str | None = None, *, words: bool = True) -> list[str]:
    """Old settings, file names, fields, IDs and unmigrated module wording, one phrase per file."""
    if settings is None:
        path = tree / config.PROFILE_FILE
        settings = path.read_text() if path.exists() else ""
    found = [f"{config.PROFILE_FILE}'s `{old}:` line (now `{new}:`)" for old, new in OLD_LABELS.items()
             if evidence.profile_value(settings, old) is not None and evidence.profile_value(settings, new) is None]
    folder = tree / plans
    if (p := folder / OLD_VISION).is_file():
        found.append(f"{p.relative_to(tree)} (now {layout.PROJECT_FILES['vision']})")
    for p in sorted(folder.glob(f"*/{layout.MODULE_FILES['plan']}")):
        if any(OLD_ID.match(m[1]) for m in LATER_HEADING.finditer(p.read_text(errors="replace"))):
            found.append(f"{p.relative_to(tree)} has old work package headings")
    for p in sorted(folder.glob(f"*/{layout.OLD_RECORD}")) if folder.is_dir() else []:
        found.append(f"{p.relative_to(tree)} (now {layout.MODULE_FILES['record']})")
    for kind, test in ((layout.MODULE_FILES["done"], old_names_in_doc), (layout.MODULE_FILES["record"],
                                                                         old_names_in_record),
                       (layout.OLD_RECORD, old_names_in_record)):
        for p in sorted(folder.glob(f"*/{kind}")) if folder.is_dir() else []:
            try:
                names = test(json.loads(p.read_text()))
            except (json.JSONDecodeError, OSError):
                continue
            if names:
                found.append(f"{p.relative_to(tree)}: {', '.join(names)}")
    if words and word_migration_pending(tree, bool(found or layout.flat_modules(tree, plans))):
        for p in module_plan_texts(folder):
            rel = str(p.relative_to(tree))
            before = p.read_text(errors="replace")
            if p.name == layout.MODULE_FILES["done"]:
                try:
                    before = json.loads(before)
                except ValueError:
                    continue
            after = map_done_text(before, lambda value, _: migrate_plan_words(value, rel, plans))
            if after != before:
                found.append(f"{rel} has old plan wording")
    return found


def old_names_refusal(tree: Path, found: list[str]) -> str:
    """The message a command stops with when the project still uses old names."""
    return ("error: this project still uses names from before orchestrate 3.0.1: " + "; ".join(found[:6]) +
            ("; ..." if len(found) > 6 else "") + ". Bring it to the new names once, in one commit, with:\n  " +
            commandline.loop_cmd("migrate", "--worktree", str(tree)) +
            "\nIf the main branch has already been migrated, the same command fast-forwards this worktree instead, "
            "and a worktree with commits of its own is brought over with:\n  " +
            commandline.loop_cmd("migrate", "--branch", "--worktree", str(tree)))


def flat_refusal(tree: Path, plans: str) -> str:
    """The message a command stops with when the plans folder still has the old flat layout."""
    found = layout.flat_modules(tree, plans)
    return (f"error: {tree / plans} still has plan files in the old flat layout ({', '.join(f'{s}-DONE.json' for s in found[:5])}"
            f"{', ...' if len(found) > 5 else ''}). The script now keeps each module in a folder of its own, "
            f"{plans}/<MODULE>/DONE.json, and reads nothing else. Move them once, with:\n  "
            + commandline.loop_cmd("migrate", "--worktree", str(tree)) +
            "\nIf the main branch has already been moved, the same command fast-forwards this worktree instead, "
            "and a worktree with commits of its own is brought over with:\n  " +
            commandline.loop_cmd("migrate", "--branch", "--worktree", str(tree)))


def is_count(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def definitions(work_package: dict) -> str:
    """A hash of what the work package asks for, as opposed to what anyone has claimed about it. Inside the hash the
    fields keep the names they had before 2.0 (`needs` for the dependency list, `attended` for an item's needs, and
    `bar` for the quality bar, renamed in 2.2), so
    a work package that uses neither hashes as it always did, and only those that do are re-stamped by `migrate`."""
    spec = {"bar": work_package.get("quality_bar"), "needs": work_package.get("depends_on") or [],
            "items": [{**{k: i.get(k) for k in terms.DEFINITION_KEYS if k != "needs"}, "attended": i.get("needs"),
                       **({"reads": i["reads"]} if "reads" in i else {})}
                      for i in work_package["items"]]}
    return hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()


OLD_STATES = {"open": "not_started", "claimed": "ready_for_review"}
OLD_DEFINITION_KEYS = ("statement", "check", "inspect", "ask", "target", "lock", "attended")


def old_definitions(work_package: dict) -> str:
    """The definitions hash as the script wrote it before 2.0, for an old-named work package, so `migrate` can tell a
    hash that matched then and re-stamp it with today's formula."""
    spec = {"bar": work_package.get("bar"), "needs": work_package.get("needs") or [],
            "items": [{k: i.get(k) for k in OLD_DEFINITION_KEYS} for i in work_package.get("items") or []]}
    return hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()


OLD_COUNTS = ("fails", "rounds", "replans")  # a work package's counts before 2.2, beside `diagnoses`


def upgrade_counts(m: dict) -> None:
    """Gives a work package its counts under the names of 2.2. Before 2.2 a work package that kept failing got a re-plan
    after four failed reviews with a repeated finding and a diagnosis after six failed reviews, one of each. Now
    it gets one diagnosis for either, so an earlier re-plan or diagnosis counts as that one. A work package that was
    owed either when it was migrated is still owed its diagnosis."""
    fails, rounds, replans = (m.pop(k, None) for k in OLD_COUNTS)
    whole = lambda v: v if is_count(v) else 0
    with_repeat = whole(fails)
    failed = whole(rounds) if rounds is not None else with_repeat  # before `rounds`, only repeats were counted
    had = whole(replans), whole(m.get("diagnoses"))
    owed = (with_repeat >= terms.REPEATS_TO_DIAGNOSE and had[0] == 0) or \
        (with_repeat < terms.REPEATS_TO_DIAGNOSE and failed >= terms.FAILED_REVIEWS_TO_DIAGNOSE and had[1] == 0)
    m["failed_reviews"], m["failed_reviews_with_repeat"] = failed, with_repeat
    if replans is not None or "diagnoses" in m:
        m["diagnoses"] = 0 if owed else min(1, sum(had))


OLD_WORK_PACKAGES = "milestones"
OLD_VISION = "BRIEF.md"
OLD_KEYS_3 = {OLD_WORK_PACKAGES: "work_packages", titles.OLD_WORK_PACKAGE: "work_package", "briefs": "tasks",
              "costliest_milestones": "costliest_work_packages", "open_milestones": "open_work_packages",
              "per_milestone": "per_work_package", "reviews_per_milestone": "reviews_per_work_package"}
OLD_WORK_PACKAGE_FLAG = "--milestone"
OLD_ID = re.compile(r"[MW](\d+)(?=$|[.\-/])")
ID_IN_TEXT = re.compile(r"(?<![\w-])[MW](\d+)\b")
ID_FIELDS = {"id", "item", "items", "work_package", "items_owed", "repeated_items", "depends_on",
             "reused", "reused_checks", "passed_items", "failed_items", "open_items", "later"}


def work_package_id(value: str) -> str:
    return OLD_ID.sub(r"WP\1", value, count=1)


def migrate_command_words(argv: list[str]) -> list[str]:
    """Change the selector in a saved script command while keeping its task and message arguments."""
    migrated = list(argv)
    for index, word in enumerate(argv):
        if word in (OLD_WORK_PACKAGE_FLAG, "--work-package"):
            migrated[index] = "--work-package"
            if index + 1 < len(argv) and isinstance(argv[index + 1], str):
                migrated[index + 1] = work_package_id(argv[index + 1])
            break
        if isinstance(word, str) and word.startswith((OLD_WORK_PACKAGE_FLAG + "=", "--work-package=")):
            migrated[index] = "--work-package=" + work_package_id(word.split("=", 1)[1])
            break
    return migrated


def stored_names_3(value, field: str = "", evidence: str = "", state: bool = False, note=None):
    """Translate script-owned fields and pointers. User statements, tasks, decisions and review findings stay verbatim."""
    if isinstance(value, dict):
        out = {}
        for key, val in value.items():
            name = OLD_KEYS_3.get(key, key)
            if field in ("work_packages", "items", "reused_checks"):
                name = work_package_id(name)
            if name in out:
                raise SystemExit(f"error: both old and new entries name {name!r}; combine them before migrating")
            if note and name != key:
                note(key, name)
            out[name] = val if name == "tasks" else stored_names_3(val, name, evidence, state, note)
        return out
    if isinstance(value, list):
        if state and field == "argv":
            return migrate_command_words(value)
        return [stored_names_3(v, field, evidence, state, note) for v in value]
    if not isinstance(value, str):
        return value
    if field == "depends_on":
        module, sep, item = value.rpartition(":")
        new = module + sep + work_package_id(item)
        if note and new != value:
            note(value, new)
        return new
    if field in ID_FIELDS:
        new = ID_IN_TEXT.sub(r"WP\1", value)
        if note and new != value:
            note(value, new)
        return new
    if evidence and field in ("evidence", "handoff", "review", "findings", "captures"):
        return evidence_names_3(value, evidence, note)
    if state and field == "result_file":
        return result_filename_3(value)
    if state and field in ("command", "then", "alternative", "reopen") and (
            OLD_WORK_PACKAGE_FLAG in value or "--work-package" in value):
        try:
            argv = shlex.split(value)
        except ValueError:
            return value
        migrated = migrate_command_words(argv)
        return shlex.join(migrated) if migrated != argv else value
    if state and field in ("title", "last_line", "quiet_for"):
        return ID_IN_TEXT.sub(r"WP\1", value)
    return value


def evidence_names_3(text: str, evidence: str, note=None) -> str:
    """Only the work package component immediately below a module moves. A capture may have any name."""
    def rename(match):
        old = match[2]
        new = work_package_id(old)
        if note:
            note(old, new)
        return match[1] + new
    return re.sub(rf"({re.escape(evidence.rstrip('/'))}/[^/\s]+/)([MW]\d+)(?=$|[./\s#)`'\x22-])", rename, text)


def old_names_in_doc(doc) -> list[str]:
    """The names from before 2.0 that a done-when document still uses, one phrase each; empty when it has none."""
    if not isinstance(doc, dict):
        return []
    found = [f"`{OLD_WORK_PACKAGES}` (now `work_packages`)"] if OLD_WORK_PACKAGES in doc else []
    for m in doc.get("work_packages", doc.get(OLD_WORK_PACKAGES)) or []:
        if not isinstance(m, dict):
            continue
        if isinstance(m.get("id"), str) and OLD_ID.match(m["id"]):
            found.append(f"old work package id {m['id']}")
        if "state" in m:
            found.append("a work package's `state` (now `status`)")
        if "bar" in m:
            found.append("a work package's `bar` (now `quality_bar`)")
        state = m.get("status", m.get("state"))
        if state in ("open", "claimed") or (state == "parked" and "park_reason" not in m):
            found.append(f"status {state}")
        if state == "blocked" and isinstance(m.get("blocked"), str):
            found.append("a blocked work package whose `blocked` is text")
        if "needs" in m:
            found.append("a work package's `needs` list (now `depends_on`)")
        if any(k in m for k in OLD_COUNTS):
            found.append("a work package's `fails`, `rounds` or `replans` (now `failed_reviews_with_repeat`, "
                         "`failed_reviews` and `diagnoses`)")
        for i in m.get("items") or []:
            if not isinstance(i, dict):
                continue
            if "status" in i:
                found.append("an item's `status` (now `builder_result`)")
            if "attended" in i:
                found.append("an item's `attended` (now `needs`)")
            if i.get("verdict") == "cant_tell":
                found.append("verdict cant_tell (now could_not_judge)")
            if isinstance(i.get("target"), str) and i["target"].startswith("proxy:"):
                found.append("a `proxy:` target (now `stand_in:`)")
    return list(dict.fromkeys(found))


def old_needs(item: dict) -> dict:
    """An old `attended` value as the `needs` object: an attended item asked a person to do or judge something, so
    it becomes Needs User Feedback, unless its note names an approval (Needs Access) or a device (Needs Hardware)."""
    what = item.get("attended")
    text = what if isinstance(what, str) and what.strip() else (item.get("statement") or "the user's judgement")
    if re.search(r"\b(approve|approval|permission|grant|prompt|computer use|screen recording|unlock)", text, re.I):
        return {"type": "access", "what": text}
    hardware = bool(re.search(r"\b(plug|connect|device|iphone|ipad|phone|hardware|usb|cable)\b", text, re.I))
    return {"type": "hardware" if hardware else "human_feedback", "what": text}


def upgrade_doc(doc, evidence: str = "", note=None):
    """A copy of a done-when document with the names from before 2.0 changed to today's; the same object when it
    has none. It reads old history as well as migrating, so every command can read a file from either side."""
    if not old_names_in_doc(doc):
        return doc
    doc = stored_names_3(doc, evidence=evidence, note=note)
    for m in doc["work_packages"]:
        if not isinstance(m, dict):
            continue
        if "needs" in m:
            deps = m.pop("needs")
            m.setdefault("depends_on", stored_names_3(deps, "depends_on", note=note))
        if any(k in m for k in OLD_COUNTS):
            upgrade_counts(m)
        if "state" in m:
            m.setdefault("status", m.pop("state"))
        if "bar" in m:
            m.setdefault("quality_bar", m.pop("bar"))
        state = m.get("status")
        if state in OLD_STATES:
            m["status"] = OLD_STATES[state]
        elif state == "parked" and "park_reason" not in m:
            m["status"] = "blocked"
            m["blocked"] = {"reason": "too_many_failed_reviews",
                            "what": "it kept failing review after its diagnosis; the user decides"}
        if m.get("status") == "blocked" and isinstance(m.get("blocked"), str):
            m["blocked"] = {"reason": "needs_context", "what": m["blocked"]}
        for i in m.get("items") or []:
            if not isinstance(i, dict):
                continue
            if "status" in i:
                i.setdefault("builder_result", i.pop("status"))
            if "attended" in i:
                if i["attended"]:
                    i["needs"] = old_needs(i)
                del i["attended"]
            if i.get("verdict") == "cant_tell":
                i["verdict"] = "could_not_judge"
            if isinstance(i.get("target"), str) and i["target"].startswith("proxy:"):
                i["target"] = "stand_in:" + i["target"][len("proxy:"):]
    return doc


def old_names_in_record(rec) -> list[str]:
    """The old names that a record file still uses."""
    found = [f"`{k}` (now `{v}`)" for k, v in OLD_KEYS_3.items() if isinstance(rec, dict) and k in rec]
    whole = json.dumps(rec) if isinstance(rec, dict) else ""
    if '"by": "owner decision"' in whole:
        found.append("`owner decision` (now `human decision`)")
    if '"who": "owner"' in whole:
        found.append("a kept plan naming `owner` (now `human`)")
    for e in (rec.get("work_packages", rec.get(OLD_WORK_PACKAGES)) or {}).values() if isinstance(rec, dict) else []:
        if not isinstance(e, dict):
            continue
        if "owner_answers" in e:
            found.append("`owner_answers` (now `human_feedback`)")
        if "parked" in e:
            found.append("`parked` (now `too_many_failed_reviews`)")
        if "accepted" in e:
            found.append("`accepted` (now `done`)")
        if "claim" in e:
            found.append("`claim` (now `ready_for_review`)")
        if "cant_tell" in json.dumps(e.get("reviews") or e.get("review") or ""):
            found.append("verdict cant_tell")
    return list(dict.fromkeys(found))


def upgrade_record(rec: dict, old_doc: dict | None = None, new_doc: dict | None = None, evidence: str = "",
                   note=None) -> dict:
    """A copy of a record file with the names from before 2.0 changed. Given the done-when document before and after
    its upgrade, each stored definitions hash that matched the old work package under the old formula is re-stamped
    with the new one, so the rename alone never reads as a planner's change."""
    rec = json.loads(json.dumps(rec).replace('"by": "owner decision"', '"by": "human decision"')
                     .replace('"who": "owner"', '"who": "human"'))
    old_doc = old_doc if isinstance(old_doc, dict) else None
    new_doc = new_doc if isinstance(new_doc, dict) else None
    rec = stored_names_3(rec, evidence=evidence, note=note)
    old_entries = (old_doc or {}).get(OLD_WORK_PACKAGES, (old_doc or {}).get("work_packages"))
    old_ms = {work_package_id(m["id"]): m for m in old_entries or [] if isinstance(m, dict) and isinstance(m.get("id"), str)}
    new_ms = {m.get("id"): m for m in (new_doc or {}).get("work_packages") or [] if isinstance(m, dict)}
    for mid, e in (rec.get("work_packages") or {}).items():
        if not isinstance(e, dict):
            continue
        if "owner_answers" in e:
            old = e.pop("owner_answers") or []
            e.setdefault("human_feedback", [])
            for a in old:
                if not isinstance(a, dict):
                    continue
                entry = {"asked": a.get("asked"), "said": a.get("said", a.get("text", "")),
                         "items": a.get("items") or ([a["item"]] if a.get("item") else []), "at": a.get("at")}
                if a.get("by"):
                    entry["by"] = a["by"]
                e["human_feedback"].append(entry)
        if "parked" in e:
            e["too_many_failed_reviews"] = e.pop("parked")
        if "accepted" in e:  # renamed in 2.2.0
            e.setdefault("done", e.pop("accepted"))
        if "claim" in e:  # renamed in 2.1.0
            e["ready_for_review"] = e.pop("claim")
        for key in ("reviews",):
            if isinstance(e.get(key), list):
                e[key] = json.loads(json.dumps(e[key]).replace('"cant_tell"', '"could_not_judge"'))
        stored = e.get("definitions")
        if stored and mid in old_ms and mid in new_ms:
            try:
                if stored in (old_definitions(old_ms[mid]), definitions(old_ms[mid])):
                    e["definitions"] = definitions(new_ms[mid])
            except (KeyError, TypeError):
                pass
    return rec


LATER_HEADING = re.compile(r"^##[ \t]+([A-Za-z][A-Za-z0-9_.-]*\d[A-Za-z0-9_.-]*)\b[ \t:]*(.*)$", re.M)


LINK = re.compile(r"(!?)\[([^\]\n]*)\]\(([^)\s]+)(\s+\"[^\"]*\")?\)")


def plan_links_3(text: str, rel: str, prof: dict, ids: dict, note) -> str:
    """Redirect links to the project-level vision and scope document and renamed headings."""
    folder = os.path.dirname(rel)

    def target(m: re.Match) -> str:
        dest = m.group(3)
        if re.match(r"^[a-z][a-z0-9+.-]*:", dest, re.I):
            return m.group(0)
        path, sep, anchor = dest.partition("#")
        full = os.path.normpath(path.lstrip("/") if path.startswith("/") else os.path.join(folder, path)) if path else rel
        if full == f"{prof['plans']}/{OLD_VISION}":
            moved = layout.project_file(prof, "vision")
            new_path = "/" + moved if path.startswith("/") else os.path.relpath(moved, folder)
            note(path, new_path)
            path = new_path
        elif Path(full).name == "PLAN.md" and evidence.inside(full, prof["plans"]):
            match = re.match(r"[mw](\d+)(?=$|[.-])", anchor)
            if match and "WP" + match[1] in ids.get(Path(full).parent.name.upper(), ()):
                new_anchor = "wp" + anchor[1:]
                note("#" + anchor, "#" + new_anchor)
                anchor = new_anchor
        return f"{m[1]}[{m[2]}]({path}{sep}{anchor}{m[4] or ''})"
    return LINK.sub(target, text)


def planned_ids(tree: Path, prof: dict) -> dict[str, set[str]]:
    """Work packages known in each module, including later ones that only have a plan heading."""
    root = tree / prof["plans"]
    modules = set(layout.modules_here(tree, prof)) | set(layout.flat_modules(tree, prof["plans"]))
    modules.update(p.parent.name for p in root.glob("*/PLAN.md"))
    ids = {}
    for stem in sorted(modules):
        found = ids.setdefault(stem.upper(), set())
        for path in (root / stem / "DONE.json", root / f"{stem}-DONE.json"):
            if not path.is_file():
                continue
            try:
                doc = json.loads(path.read_text())
            except ValueError:
                continue
            if isinstance(doc, dict):
                found.update(m.get("id", "") for m in (doc.get("work_packages") or doc.get(OLD_WORK_PACKAGES) or [])
                             if isinstance(m, dict))
        for path in (root / stem / "PLAN.md", root / f"{stem}-PLAN.md"):
            if path.is_file():
                found.update(m[1] for m in LATER_HEADING.finditer(path.read_text(errors="replace")))
        ids[stem.upper()] = {work_package_id(wid) for wid in found if isinstance(wid, str)}
    return ids


PLAN_ID = r"(?:WP|M)\d+(?:\.\d+)*(?!\w|\.\d)"
OLD_W_ID = r"W\d+(?:\.\d+)*(?!\w|\.\d)"
PLAN_ID_JOIN = r"[`'\"’]?(?:\s*[/–-]\s*|\s*,\s*(?:(?:and|or)\s+)?|\s+(?:to|and|or)\s+)[`'\"]?"
ID_QUALIFIER = re.compile(r"([\w.-]+)[`'\x22]?(?P<separator>[:/][ \t]*|[ \t]+)[`'\x22]?\Z")
LEGACY_EVIDENCE_FILE = re.compile(r"[MW]\d+(?:\.log|-(?:review(?:-\d+)?|handoff)\.md)$")
PLAN_CODE_FILE = re.compile(r"(?<![\w.-])(?:(?P<module>[\w.-]+)/)?(?:RECORD|DONE)\.json\b")
OLD_KEY_IN_CODE = re.compile(r"(['\x22`])" + OLD_WORK_PACKAGES + r"\1|(?<=\.)" + OLD_WORK_PACKAGES + r"\b")


def plan_id_aliases(architecture: str, ids: dict) -> dict[str, str]:
    """Recognize unique short module names and milestones assigned to one module in the architecture table."""
    short, milestones = {}, {}
    for module in ids:
        parts = module.split("-")
        if len(parts) > 1:
            for name in {parts[0], parts[-1]}:
                short.setdefault(name, set()).add(module)
    in_table = False
    for line in architecture.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if cells[:2] == ["Module", "Milestone or track"]:
            in_table = True
        elif not line.startswith("|"):
            in_table = False
        elif in_table and len(cells) >= 2:
            module, label = cells[0].strip("`").upper(), cells[1].strip("`").upper()
            if module in ids and re.fullmatch(r"[A-Z]+\d+[A-Z]*", label):
                milestones.setdefault(label, set()).add(module)
    return {name: next(iter(modules)) for name, modules in {**milestones, **short}.items() if len(modules) == 1}


def migrate_plan_headings(text: str, note) -> str:
    """Use the plan parser's IDs even when the title makes them look like hardware names."""
    def rename(match):
        old = match[1]
        new = work_package_id(old)
        if old == new:
            return match[0]
        note(old, new)
        start = match.start(1) - match.start()
        return match[0][:start] + new + match[0][start + len(old):]

    return LATER_HEADING.sub(rename, text)


def migrate_plan_text(text: str, module: str, ids: dict, aliases: dict, note, unresolved, *,
                      legacy_names: bool, evidence: str, check: bool = False) -> str:
    """Rewrite lists and ranges in one module. Only the original migration also rewrites bare IDs.

    A check opening a record or done-when file uses that file's namespace for its bare keys.
    With multiple files, a bare key must resolve in exactly one of their modules.
    """
    files = list(PLAN_CODE_FILE.finditer(text))
    code_modules = {m["module"].upper() if m["module"] else module for m in files} if check else set()
    evidence_path = rf"(?P<evidence>{re.escape(evidence.rstrip('/'))}/[^\s`'\"<>()[\]]+)"
    member_id = re.compile(rf"{PLAN_ID}|{OLD_W_ID}" if legacy_names else PLAN_ID)
    references = rf"{evidence_path}|(?<![\w-]){PLAN_ID}(?:{PLAN_ID_JOIN}{PLAN_ID})*"
    if legacy_names:
        references += rf"|(?<![\w-]){OLD_W_ID}"

    def rename(reference):
        if reference["evidence"]:
            if legacy_names:
                # The original migration moves the work package's evidence directory too.
                path = reference[0]
                parent, sep, rest = path[len(evidence.rstrip("/")) + 1:].partition("/")
                old, slash, tail = rest.partition("/")
                match = OLD_ID.match(old)
                if sep and match and work_package_id(match[0]) in ids.get(parent.upper(), ()) and (
                        slash or match[0] == old or LEGACY_EVIDENCE_FILE.fullmatch(old)):
                    new = work_package_id(old)
                    note(match[0], work_package_id(match[0]))
                    return path[:len(path) - len(rest)] + new + slash + tail
            return reference[0]

        members = list(member_id.finditer(reference[0]))
        if len(members) == 1 and not legacy_names:
            return reference[0]
        before = text[max(0, reference.start() - 150):reference.start()]
        qualifier = ID_QUALIFIER.search(before)
        name = qualifier[1].upper() if qualifier else ""
        separator = qualifier["separator"] if qualifier else ""
        if name in ids or separator in (":", "/") or separator.startswith(":") and qualifier[1].isupper():
            candidates = {name}
        elif len(members) > 1 and name in aliases and (not qualifier[1].islower() or any(c.isdigit() for c in name)):
            candidates = {aliases[name]}
        else:
            candidates = code_modules or {module}

        def matching(member):
            base = work_package_id(member[0]).split(".", 1)[0]
            return {candidate for candidate in candidates if base in ids.get(candidate, ())}

        def hardware(member):
            end = reference.start() + member.end()
            return (member.start() == 0 and re.search(r"\bApple[ \t]+$", before, re.I)
                    or re.match(r"[ \t]+(?:Max|Pro|Ultra|Mac)\b", text[end:end + 16], re.I))

        if hardware(members[0]):
            return reference[0]
        # A known endpoint can identify a range even if the other endpoint was removed.
        scope = next((known for member in members if (known := matching(member))), set())
        out, start = [], 0
        for member in members:
            old = member[0]
            new = work_package_id(old)
            if old != new and not hardware(member):
                if len(scope) == 1 and scope <= matching(member):
                    note(old, new)
                    out.extend((reference[0][start:member.start()], new))
                    start = member.end()
                elif len(members) > 1:
                    unresolved(reference[0], old, scope or candidates)
        return "".join(out) + reference[0][start:]

    def rename_key(match):
        quote = match[1] or ""
        note(OLD_WORK_PACKAGES, "work_packages")
        return quote + "work_packages" + quote

    migrated = re.sub(references, rename, text)
    return OLD_KEY_IN_CODE.sub(rename_key, migrated) if files and legacy_names else migrated


def map_done_text(value, rewrite, field: str = ""):
    """Apply a rewrite to the text values in a done-when file."""
    if isinstance(value, dict):
        return {k: map_done_text(v, rewrite, k) for k, v in value.items()}
    if isinstance(value, list):
        return [map_done_text(v, rewrite, field) for v in value]
    if isinstance(value, str) and field not in ID_FIELDS:
        return rewrite(value, field)
    return value


def module_plan_texts(root: Path):
    for kind in ("design", "plan", "done"):
        yield from (p for p in sorted(root.glob(f"*/{layout.MODULE_FILES[kind]}")) if p.is_file()
                    and not p.is_symlink())


OLD_PLAN_WORDS = re.compile(
    r"(?P<reference>(?<![\w./-])(?:[\w+.-]+://[^\s\x22'`<>()[\]]+|"
    r"(?:[\w.-]*/)+[\w.-]+(?:#[\w.-]+)?|[\w.-]+\.[a-z]+(?:#[\w.-]+)?|#[\w]+(?:-[\w]+)+))"
    r"|(?P<placeholder><milestones?>)|(?<![\w-])--milestones?\b"
    r"|\b(?P<word>milestones?|project[ \t\n]+brief)\b", re.I)


def migrate_plan_words(text: str, rel: str, plans: str, note=None, *, project_words: bool = False) -> str:
    """Rename plan wording and its references, keeping addresses outside the rewritten plans intact."""
    def wording(old: str, separator: str = " ") -> str:
        if old.lower().startswith("project"):
            new = "vision and scope document"
        else:
            new = "work packages" if old.lower().endswith("s") else "work package"
        if old.isupper():
            new = new.upper()
        elif old.istitle() and old.lower().startswith("project"):
            new = "Vision and Scope Document"
        elif old[0].isupper():
            new = new.capitalize()
        return new.replace(" ", separator)

    def reference(old: str) -> str:
        if "://" in old:
            return old
        path, sep, anchor = old.partition("#")
        folder = os.path.dirname(rel)
        full = os.path.normpath(os.path.join(folder, path)) if path else rel
        if path.startswith("/") or path.startswith(plans + "/"):
            full = path.lstrip("/")
        if full == f"{plans}/{OLD_VISION}":
            path = path[:-len(OLD_VISION)] + layout.PROJECT_FILES["vision"]
            full = f"{plans}/{layout.PROJECT_FILES['vision']}"
        module_doc = (os.path.dirname(os.path.dirname(full)) == plans
                      and Path(full).name in (layout.MODULE_FILES["design"], layout.MODULE_FILES["plan"]))
        project_doc = project_words and (full == config.PROFILE_FILE or full in {
            f"{plans}/{layout.PROJECT_FILES[kind]}" for kind in ("architecture", "vision", "glossary")})
        if module_doc or project_doc:
            anchor = re.sub(r"\b(?:milestones?|project-brief)\b", lambda m: wording(m[0], "-"), anchor, flags=re.I)
        return path + sep + anchor

    def rename(match):
        old = match[0]
        if match["reference"]:
            new = reference(old)
        elif match["placeholder"]:
            new = "<" + wording(old[1:-1], "-") + ">"
        elif match["word"]:
            before, after = text[max(0, match.start() - 2):match.start()], text[match.end():match.end() + 2]
            compound = (re.search(r"\w-$", before) or re.match(r"-\w", after))
            new = wording(old, "-" if compound else " ")
        else:
            new = old
        if note and new != old:
            note(old, new)
        return new

    return OLD_PLAN_WORDS.sub(rename, text)


MARKDOWN_HEADING = re.compile(r"^#{1,6}[ \t]+(.+?)[ \t]*#*[ \t]*$")
OLD_ANCHOR_ID = re.compile(r"(?<![a-z0-9])[mw](\d+)(?=$|[-.])")


def heading_anchors(text: str) -> set[str]:
    """The anchors a markdown file's headings get on GitHub, and any `<a id>` it declares."""
    found = set(re.findall(r"<a\s+(?:name|id)=[\x22']([^\x22']+)", text))
    counts, fence = {}, None
    for line in text.splitlines():
        if m := re.match(r"[ \t]{0,3}(`{3,}|~{3,})", line):
            fence = None if fence and m[1][0] == fence[0] and len(m[1]) >= len(fence) else (fence or m[1])
            continue
        if fence or not (m := MARKDOWN_HEADING.match(line)):
            continue
        name = re.sub(r"[^\w\- ]", "", m[1].lower()).replace(" ", "-")
        count = counts.get(name, 0)
        counts[name] = count + 1
        found.add(name if count == 0 else f"{name}-{count}")
    return found


def repair_anchors(tree: Path, prof: dict, note) -> dict[str, tuple[str, str]]:
    """Point links that the 3.0 renames broke at their new target, in every markdown file of the checkout: a link to
    the old vision and scope document's path, and an anchor that no longer matches a heading because its title's ID
    or wording was renamed (`#leases-m1` to `#leases-wp1`). A link changes only when it is broken now and the renamed
    form names a heading that exists. Returns {path: (text before, text after)} for each file it rewrote."""
    listed = repository.git(tree, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", "*.md").stdout
    # Files under the evidence folders stay as they are, because `merge` refuses any commit that changes them.
    guarded = [prof.get("evidence") or evidence.EVIDENCE_DEFAULT, *evidence.moved_evidence(tree)]
    files = sorted({n for n in listed.split("\0") if n and (tree / n).is_file() and not (tree / n).is_symlink()
                    and not any(evidence.inside(n, folder) for folder in guarded)})
    old_vision, vision = f"{prof['plans']}/{OLD_VISION}", layout.project_file(prof, "vision")
    cache: dict[str, set[str] | None] = {}

    def anchors_of(rel: str) -> set[str] | None:
        if rel not in cache:
            path = tree / rel
            cache[rel] = heading_anchors(path.read_text(errors="replace")) if path.is_file() else None
        return cache[rel]

    out = {}
    for rel in files:
        folder = os.path.dirname(rel)

        def target(m: re.Match) -> str:
            dest = m.group(3)
            if re.match(r"^[a-z][a-z0-9+.-]*:", dest, re.I):
                return m.group(0)
            path, sep, anchor = dest.partition("#")
            full = (os.path.normpath(path.lstrip("/") if path.startswith("/") else os.path.join(folder, path))
                    if path else rel)
            if full == old_vision and not (tree / full).exists() and (tree / vision).is_file():
                new_path = "/" + vision if path.startswith("/") else os.path.relpath(vision, folder)
                note(rel)(path, new_path)
                path, full = new_path, vision
            known = anchors_of(full) if anchor and full.endswith(".md") else None
            if known is not None and anchor not in known:
                renamed = OLD_ANCHOR_ID.sub(r"wp\1", anchor)
                renamed = re.sub(r"(?<![a-z0-9])milestone(s?)(?![a-z0-9])", r"work-package\1", renamed)
                if renamed != anchor and renamed in known:
                    note(rel)("#" + anchor, "#" + renamed)
                    anchor = renamed
            return f"{m[1]}[{m[2]}]({path}{sep}{anchor}{m[4] or ''})"

        before = (tree / rel).read_text(errors="replace")
        after = LINK.sub(target, before)
        if after != before:
            (tree / rel).write_text(after)
            out[rel] = (before, after)
    return out


MIGRATE_SUBJECTS = "orchestrate: migrate the plans to a folder per module and the names of "  # every version's
MIGRATE_3_0_SUBJECT = MIGRATE_SUBJECTS + "3.0"
MIGRATE_3_0_1_SUBJECT = MIGRATE_SUBJECTS + "3.0.1"
MIGRATE_3_0_2_SUBJECT = MIGRATE_SUBJECTS + "3.0.2"
MIGRATE_SUBJECT = MIGRATE_SUBJECTS + "3.0.3"


def has_migration(tree: Path, subject: str) -> bool:
    """The migration commit records which steps ran, including in other worktrees and clones."""
    subjects = repository.git(tree, "log", "--format=%s", "-F", "--grep=" + subject).stdout.splitlines()
    return any(s == subject or s.startswith(subject + ", under ") for s in subjects)


def word_migration_pending(tree: Path, legacy_names: bool) -> bool:
    """Only plans from the old layout or vocabulary need the one-time wording rewrite."""
    return (legacy_names or has_migration(tree, MIGRATE_3_0_SUBJECT)) and not (
        has_migration(tree, MIGRATE_3_0_1_SUBJECT) or has_migration(tree, MIGRATE_3_0_2_SUBJECT)
        or has_migration(tree, MIGRATE_SUBJECT))


def result_filename_3(name: str) -> str:
    return re.sub(r"-[MW](\d+)(?=-[^/]+\.json$)", r"-WP\1", name)


RENAME_SUBJECT = "orchestrate: rename milestones"
MILESTONE_SLUG = observability_model.MILESTONE_SLUG
# A path, link target, URL or heading anchor keeps its old name: those files and headings weren't renamed.
RENAME_SKIP = re.compile(r"(?<![\w./-])(?:[\w+.-]+://[^\s\x22'`<>()[\]]+|(?:[\w.-]*/)+[\w.-]+(?:#[\w.-]+)?"
                         r"|[\w.-]+\.[a-z]+(?:#[\w.-]+)?|#[\w]+(?:-[\w]+)+|\]\([^)\s]*\))")


def rename_milestones_text(text: str, names: dict, note=None) -> str:
    """Replace each old milestone ID with its typed reference, `milestone/<slug>`, outside paths, links and anchors.
    An ID already in backticks keeps one pair of them."""
    olds = sorted({v for old in names for v in (old, old.upper())}, key=len, reverse=True)
    if not olds:
        return text
    lookup = {**{old.upper(): new for old, new in names.items()}, **names}
    pattern = re.compile(RENAME_SKIP.pattern + r"|(?P<tick>`)?(?<![\w./#-])(?P<old>" + "|".join(map(re.escape, olds))
                         + r")(?![\w-])(?(tick)`)")

    def swap(match):
        if not match["old"]:
            return match[0]
        new = f"`milestone/{lookup[match['old']]}`"
        if note:
            note(match["old"], new)
        return new

    return pattern.sub(swap, text)
