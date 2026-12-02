"""Moving evidence out of git into the working folder."""
from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

from orchestrate import config
from orchestrate import terms
from orchestrate import helpers
from orchestrate import repository
from orchestrate.plans import layout
from orchestrate import evidence
from orchestrate.plans import old_names
from orchestrate import settings


# Before 2.6.0 the script committed evidence under the settings' `Evidence:` folder (docs/evidence by default).
# `migrate` moves a project over in three steps: it copies the files git holds there at the tip into the working
# folder, leaving them in git (taking them out of history is a separate job, done with every run stopped); it
# points the done-when files, the records, the plan documents' links and the settings at the new place, in one
# commit made as the script; and it links the new path into every worktree. Each step skips what is already done,
# so running it twice is safe.

EVIDENCE_SUBJECT = "orchestrate: move evidence out of git, into the working folder"


def evidence_to_move(worktree: Path, ref: str) -> str | None:
    """The folder of committed evidence at `ref`: the `Evidence:` path the tip's settings name (or the old default,
    when they name none) when git holds files under it there. None once the settings name the new place."""
    text = repository.show(worktree, ref, config.PROFILE_FILE) or ""
    words = (evidence.profile_value(text, "evidence") or evidence.OLD_EVIDENCE_DEFAULT).split()
    rel = words[0].rstrip("/") if words else evidence.OLD_EVIDENCE_DEFAULT
    if not rel or Path(rel).is_absolute() or ".." in Path(rel).parts:
        return None
    return rel if repository.git(worktree, "cat-file", "-e", f"{ref}:{rel}").returncode == 0 else None


def copy_evidence(worktree: Path, ref: str, old: str) -> dict:
    """Copies every file git holds under `old` at `ref` into the working folder, keeping its path below `old`. A file
    already there is left as it is, since it may be newer. The files come through git's filters, so a file kept in
    Git LFS arrives as its content, not its pointer. Returns how many were copied and how many were already there."""
    root = evidence.evidence_root(worktree)
    listed = repository.git(worktree, "ls-tree", "-r", "-z", "--full-tree", ref, "--", old + "/").stdout
    todo, already = [], 0
    for entry in listed.split("\0"):
        if "\t" not in entry:
            continue
        meta, path = entry.split("\t", 1)
        mode, kind, oid = meta.split()
        if kind != "blob" or not evidence.inside(path, old):
            continue
        dest = root / path[len(old):].lstrip("/")
        if dest.exists() or dest.is_symlink():
            already += 1
            continue
        todo.append((mode, oid, path, dest))
    copied = 0
    if todo:
        filtered = repository.git(worktree, "cat-file", "--filters", f"{ref}:{todo[0][2]}").returncode == 0
        batch = subprocess.Popen(["git", "-C", str(worktree), "cat-file", "--batch", *(["--filters"] if filtered else [])],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        try:
            for mode, oid, path, dest in todo:
                batch.stdin.write(f"{oid} {path}\n".encode() if filtered else f"{oid}\n".encode())
                batch.stdin.flush()
                header = batch.stdout.readline().decode().split()
                if len(header) < 3 or header[1] == "missing":
                    continue
                left = int(header[2])
                dest.parent.mkdir(parents=True, exist_ok=True)
                part = dest.with_name(f".{dest.name}.part")
                with open(part, "wb") as out:
                    while left:
                        chunk = batch.stdout.read(min(left, 1 << 20))
                        if not chunk:
                            raise OSError(f"git cat-file stopped while copying {path}")
                        out.write(chunk)
                        left -= len(chunk)
                batch.stdout.read(1)  # the newline after each object
                if mode == "120000":
                    target = part.read_text()
                    part.unlink()
                    os.symlink(target, dest)
                else:
                    part.replace(dest)
                    if mode == "100755":
                        dest.chmod(0o755)
                copied += 1
        finally:
            batch.stdin.close()
            batch.wait()
            batch.stdout.close()
    return {"copied": copied, "already_there": already}


def moved_path(text: str, old: str, new: str) -> str:
    """`text` with every path from the repository's root that starts with `old`/ starting with `new`/ instead."""
    return re.sub(rf"(?<![\w./-]){re.escape(old)}(?=/|$|[\s`'\")\]#])", new, text)


def relink_evidence(text: str, rel: str, old: str, new: str) -> str:
    """A markdown file at `rel` with each link into `old` pointing into `new` instead, written from the file's own
    folder as before, so it opens through the link in every worktree. Paths written out from the repository's root
    move too."""
    folder = os.path.dirname(rel)

    def fix(m: re.Match) -> str:
        target = m.group(3)
        if re.match(r"^[a-z][a-z0-9+.-]*:|^#", target, re.IGNORECASE):
            return m.group(0)
        path, _, anchor = target.partition("#")
        full = os.path.normpath(path.lstrip("/") if path.startswith("/") else os.path.join(folder, path))
        if not evidence.inside(full, old):
            return m.group(0)
        moved = new + full[len(old):]
        written = ("/" + moved) if path.startswith("/") else os.path.relpath(moved, folder or ".")
        if path.endswith("/") and not written.endswith("/"):
            written += "/"
        return f"{m.group(1)}[{m.group(2)}]({written}{'#' + anchor if anchor else ''}{m.group(4) or ''})"
    return moved_path(old_names.LINK.sub(fix, text), old, new)


def point_at_moved(value, old: str, new: str, keys: tuple[str, ...], skip: tuple[str, ...] = ()):
    """`value` (a done-when file or record, as JSON) with each string under one of `keys` that is a path into `old`
    moved into `new`. Fields under `skip` are left as they are."""
    if isinstance(value, dict):
        return {k: (v if k in skip else moved_path(v, old, new) if k in keys and isinstance(v, str)
                    else point_at_moved(v, old, new, keys, skip)) for k, v in value.items()}
    if isinstance(value, list):
        return [point_at_moved(v, old, new, keys, skip) for v in value]
    return value


def migrate_evidence_tree(tree: Path, prof: dict, old: str, new: str, done: dict) -> list[str]:
    """The commit half of moving evidence out of git, in a checkout of the tip: the settings' Evidence line (and a
    Graded examples line under it), each done-when file's `review` and `evidence` pointers and blocked handoffs, each
    record's review paths, and the links and paths in every markdown file under the plans folder. A design
    document whose text changes keeps its design review: the record's hash of it is stamped again, since only the
    paths moved. An item's definitions are left alone, because changing them would undo its progress; the ones that
    name the old folder are listed instead. Returns every path written, and fills `done`."""
    paths, rewritten, naming = [], [], []
    settings_file = tree / config.PROFILE_FILE
    text = settings_file.read_text() if settings_file.exists() else ""
    after = settings.set_setting_line(text, "Evidence", new)
    graded = evidence.profile_value(after, "graded examples")
    if graded and evidence.inside(graded.split()[0] if graded.split() else "", old):
        after = settings.set_setting_line(after, "Graded examples", moved_path(graded.split()[0], old, new))
    if after != text:
        settings_file.write_text(after)
        paths.append(config.PROFILE_FILE)
    designs = {}
    for rel in repository.git(tree, "ls-files", "-z", "--", prof["plans"] + "/").stdout.split("\0"):
        if not rel.endswith(".md") or Path(rel).name in ("LOG.md", old_names.OLD_VISION) or not (tree / rel).is_file():
            continue
        before = (tree / rel).read_text(errors="replace")
        moved = relink_evidence(before, rel, old, new)
        if moved != before:
            (tree / rel).write_text(moved)
            paths.append(rel)
            rewritten.append(rel)
            designs[rel] = (before, moved)
    for stem in layout.modules_here(tree, prof):
        doc_path, rec_path = tree / layout.done_rel(prof, stem), tree / layout.record_rel(prof, stem)
        try:
            doc = json.loads(doc_path.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        for m in doc.get("work_packages") or []:
            for i in m.get("items") or []:
                if isinstance(i, dict) and any(old in str(i.get(k) or "") for k in terms.DEFINITION_KEYS):
                    naming.append(f"{stem} {i.get('id')}")
        new_doc = point_at_moved(doc, old, new, ("review", "evidence", "handoff"), skip=terms.DEFINITION_KEYS)
        if new_doc != doc:
            helpers.write_json(doc_path, new_doc)
            paths.append(layout.done_rel(prof, stem))
            rewritten.append(layout.done_rel(prof, stem))
        try:
            rec = json.loads(rec_path.read_text()) if rec_path.exists() else None
        except json.JSONDecodeError:
            rec = None
        if rec is None:
            continue
        new_rec = point_at_moved(rec, old, new, ("review", "handoff"), skip=("tasks", "definitions"))
        design = designs.get(layout.design_rel(prof, stem))
        if design and (new_rec.get("design") or {}).get("hash") == helpers.text_hash(design[0]):
            new_rec["design"]["hash"] = helpers.text_hash(design[1])
        if new_rec != rec:
            helpers.write_json(rec_path, new_rec)
            paths.append(layout.record_rel(prof, stem))
            rewritten.append(layout.record_rel(prof, stem))
    done["evidence"] = {"from": old, "to": new, "rewritten": sorted(set(rewritten)),
                        **({"definitions_naming_it": naming} if naming else {})}
    return list(dict.fromkeys(paths))


def link_worktrees(worktree: Path, rel: str) -> list[str]:
    """Links the working folder at `rel` into every worktree of the repository. Returns the worktrees it linked."""
    out = []
    for block in repository.git(worktree, "worktree", "list", "--porcelain").stdout.split("\n\n"):
        lines = block.splitlines()
        path = next((Path(l[len("worktree "):]) for l in lines if l.startswith("worktree ")), None)
        if path is not None and "bare" not in lines and path.is_dir() and evidence.link_evidence(path, rel):
            out.append(str(path))
    return out
