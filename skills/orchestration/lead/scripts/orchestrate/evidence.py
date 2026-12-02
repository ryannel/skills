"""The working folder, where builders and reviewers keep evidence outside git."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from orchestrate import config
from orchestrate import runtime
from orchestrate import commandline
from orchestrate import repository


PLACEHOLDER = re.compile(r"<[A-Za-z][^<>]*>")  # "<where review files go>", not "cmd < input"


def profile_value(text: str, label: str, whole: bool = False) -> str | None:
    """The value of a settings bullet `- **Label:** value`. With `whole`, the bullet's continuation lines too (lines
    indented under it, including nested bullets, which are joined with "; "), for prose rules that run on."""
    m = re.search(rf"^([ \t]*)[-*]\s*\*\*{re.escape(label)}:\*\*[ \t]*(.*)$", text, re.IGNORECASE | re.MULTILINE)
    if not m:
        return None
    raw = m.group(2)
    if whole:
        indent, parts = len(m.group(1).expandtabs()), [raw.strip()]
        for line in text[m.end():].split("\n")[1:]:
            if not line.strip():
                parts.append("")
                continue
            if len(line) - len(line.lstrip(" \t")) <= indent:
                break
            body = line.strip()
            nested = re.match(r"^[-*+]\s+|^\d+[.)]\s+", body)
            parts.append(("\x00" if nested else "") + body[nested.end():] if nested else body)
        raw = ""
        for part in parts:
            if not part:
                continue
            if part.startswith("\x00"):
                raw = raw.rstrip().rstrip(";:.") + ("; " if raw.strip() else "") + part[1:]
            else:
                raw = (raw + " " + part) if raw else part
    raw = re.sub(r"\*\(.*?\)\*", "", raw)                # trailing *(read by the script)* notes
    raw = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", raw)  # markdown links keep their text
    return raw.replace("`", "").strip()


# Git holds what the project needs to build and run: its code, its plans and the test data its tests read. Evidence
# is working material for a review: captures, frames, logs, builder handoffs, write-ups, the reviews themselves and
# graded examples. Nothing reads it in a later step of the project, so it is never committed. It lives in one working
# folder per repository, <git common dir>/orchestrate/evidence/, which every worktree, builder and reviewer on this
# computer can already read and write, and stays there until the user clears it with `cleanup`. The settings'
# `Evidence:` path (EVIDENCE_DEFAULT unless the settings name another) is a link to that folder in every worktree the
# script creates or brings up, and git ignores it, so a path written from the repository's root, such as a done-when
# file's `review` pointer, opens from inside any worktree.

EVIDENCE_DEFAULT = ".orchestrate/evidence"
OLD_EVIDENCE_DEFAULT = "docs/evidence"  # the default before 2.6.0, when evidence was committed
EVIDENCE_MOVED_FILE = "evidence-moved.json"  # under <git common dir>/orchestrate: the folders `migrate` moved it out of


def evidence_root(worktree: Path) -> Path:
    """The working folder: <git common dir>/orchestrate/evidence/."""
    return repository.loop_dir(worktree) / "evidence"


def inside(path: str, folder: str) -> bool:
    """Whether the repository path `path` is `folder` or under it."""
    folder = folder.rstrip("/")
    return path == folder or path.startswith(folder + "/")


def evidence_file(worktree: Path, prof: dict, rel: str) -> Path:
    """The file at `rel`, a path from the repository's root. One under `Evidence:` is read in the working folder
    itself, so the script never depends on a worktree's link."""
    if inside(rel, prof["evidence"]):
        return evidence_root(worktree) / rel[len(prof["evidence"]):].lstrip("/")
    return worktree / rel


def evidence_setting(text: str) -> str:
    """The `Evidence:` path a settings file names, or the default."""
    value = (profile_value(text, "evidence") or "").split()
    return value[0].rstrip("/") if value and not PLACEHOLDER.search(value[0]) else EVIDENCE_DEFAULT


def link_evidence(tree: Path, rel: str | None = None, remember: bool = False) -> bool:
    """Makes `rel`, the settings' `Evidence:` path, a link to the working folder in `tree`, and makes sure git ignores
    it. With no `rel`, the path the settings last named in this repository, else the one in the tree's own settings.
    A path that is already something else, such as a folder still committed before `migrate`, is left alone. True
    when the link is in place. With `remember`, `rel` is the path the settings name now (`profile` passes it). Never
    raises: a tree it can't link works as before, through the paths in prompts."""
    try:
        common = repository.git_common_dir(tree)
        if remember and rel:
            runtime.EVIDENCE_HERE[common] = rel
        rel = rel or runtime.EVIDENCE_HERE.get(common)
        if rel is None:
            settings = tree / config.PROFILE_FILE
            rel = evidence_setting(settings.read_text() if settings.exists() else "")
        if not rel or Path(rel).is_absolute() or ".." in Path(rel).parts:
            return False
        target = Path(common) / "orchestrate" / "evidence"
        target.mkdir(parents=True, exist_ok=True)
        link = tree / rel
        if link.is_symlink():
            if Path(os.readlink(link)) == target:
                return True
            link.unlink()  # a link left by a clone at another path
        elif link.exists():
            try:
                link.rmdir()  # an empty folder, such as one a checkout of a refused commit left behind
            except OSError:
                return False
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(target)
        ignore_evidence(tree, rel)
        return True
    except (OSError, repository.WriteBlocked):
        return False


def ignore_evidence(tree: Path, rel: str, why: str = "orchestrate's working folder: evidence is never committed") -> None:
    """Adds `rel` to the repository's own ignore list (info/exclude, shared by every worktree), unless git already
    ignores it. A line there changes no file in git, so the project's .gitignore stays the project's."""
    if repository.git(tree, "check-ignore", "-q", "--no-index", rel).returncode == 0:
        return
    out = repository.git(tree, "rev-parse", "--git-path", "info/exclude").stdout.strip()
    if not out:
        return
    exclude = Path(out) if Path(out).is_absolute() else tree / out
    exclude.parent.mkdir(parents=True, exist_ok=True)
    text = exclude.read_text() if exclude.exists() else ""
    line = "/" + rel.strip("/")
    if line not in text.splitlines():
        exclude.write_text(text + ("" if not text or text.endswith("\n") else "\n") +
                           f"# {why}\n" + line + "\n")


def committed_evidence(tree: Path, text: str) -> str | None:
    """The folder where this working copy still keeps committed evidence, as projects did before 2.6.0: the
    `Evidence:` path when it is a folder git tracks, or the old default when the settings name none. None when
    there is none, which costs no git call for a project already moved."""
    words = (profile_value(text, "evidence") or OLD_EVIDENCE_DEFAULT).split()
    rel = words[0].rstrip("/") if words else OLD_EVIDENCE_DEFAULT
    path = tree / rel
    if path.is_symlink() or not path.is_dir():
        return None
    return rel if repository.git(tree, "cat-file", "-e", f"HEAD:{rel}").returncode == 0 else None


def evidence_refusal(tree: Path, rel: str) -> str:
    """The message a command stops with when a project still commits its evidence."""
    return (f"error: this project still keeps its evidence in git, under {rel}. From orchestrate 2.6.0 evidence lives "
            f"in a working folder outside git, <git common dir>/orchestrate/evidence/, linked into each worktree at "
            f"{EVIDENCE_DEFAULT}, because git holds only what the project needs to build and run. Move it once, while "
            "no run is working, with:\n  " + commandline.loop_cmd("migrate", "--worktree", str(tree)) +
            f"\nmigrate copies the files at the tip into the working folder (it leaves them in git, for you to remove "
            f"from history if you want to), points the done-when files, records and plan links at the new place, and "
            f"changes the Evidence line.")


def moved_evidence(worktree: Path) -> list[str]:
    """The folders `migrate` moved evidence out of, which nothing may commit to again."""
    try:
        return list(json.loads((repository.loop_dir(worktree) / EVIDENCE_MOVED_FILE).read_text()).get("from") or [])
    except (OSError, ValueError, AttributeError):
        return []


def evidence_in_commits(tree: Path, prof: dict, base: str) -> list[str]:
    """Files under `Evidence:`, or under a folder `migrate` moved evidence out of, that the commits since `base` add
    or change. Removing them is fine."""
    folders = [prof.get("evidence") or EVIDENCE_DEFAULT, *moved_evidence(tree)]
    out = repository.git(tree, "diff", "--name-only", "--diff-filter=ACMRT", base, "HEAD", "--", *folders).stdout
    return [p for p in out.splitlines() if p]


def evidence_commit_problem(committed: list[str], prof: dict) -> str:
    """Why `merge` refused commits that put evidence in git, and what to do."""
    return (f"these commits add or change evidence in git: {', '.join(committed[:10])}"
            f"{', ...' if len(committed) > 10 else ''}. Evidence is never committed: it lives in the working folder "
            f"at {prof.get('evidence') or EVIDENCE_DEFAULT}, which every worktree on this computer shares, because git "
            "holds only what the project needs to build and run. A file a test or a check reads belongs outside it, "
            "as test data. Move the files, take them out of the commits (`git rm --cached` and amend, or rebase), "
            "and merge again")
