"""Where each plan file lives, for a module and for the project, and the module table."""
from __future__ import annotations

import re
from pathlib import Path

from orchestrate import helpers
from orchestrate import repository


# The layout of the plans folder, defined here and nowhere else. Each module is a folder <plans>/<MODULE>/ holding
# these files; a folder is a module when it holds DONE.json. The project's own files sit at the top of <plans>.
MODULE_FILES = {"design": "DESIGN.md", "plan": "PLAN.md", "log": "LOG.md", "done": "DONE.json",
                "record": "RECORD.json"}
OLD_RECORD = "ACCEPTED.json"  # the record file's name before 2.2
PROJECT_FILES = {"vision": "VISION.md", "glossary": "GLOSSARY.md", "architecture": "ARCHITECTURE.md",
                 "status": "STATUS.md"}


def module_file(prof: dict, stem: str, kind: str) -> str:
    """A module's file, as a path from the repository root: <plans>/<MODULE>/<the file for `kind`>."""
    return f"{prof['plans']}/{stem}/{MODULE_FILES[kind]}"


def project_file(prof: dict, kind: str) -> str:
    """A file about the whole project, at the top of the plans folder."""
    return f"{prof['plans']}/{PROJECT_FILES[kind]}"


def done_rel(prof: dict, stem: str) -> str:
    return module_file(prof, stem, "done")


def record_rel(prof: dict, stem: str) -> str:
    return module_file(prof, stem, "record")


def design_rel(prof: dict, stem: str) -> str:
    return module_file(prof, stem, "design")


def plan_rel(prof: dict, stem: str) -> str:
    return module_file(prof, stem, "plan")


def log_rel(prof: dict, stem: str) -> str:
    return module_file(prof, stem, "log")


def handoff_rel(prof: dict, stem: str, mid: str) -> str:
    """Where a builder that stops short writes what the next session needs: the working folder, which every agent on
    this computer reads without a commit."""
    return f"{prof['evidence']}/{stem}/{mid}-handoff.md"


def status_rel(prof: dict) -> str:
    return project_file(prof, "status")


def module_of(prof: dict, rel: str) -> tuple[str, str] | None:
    """(module, kind) for a path that is one of a module's files, as `module_file` builds them; else None."""
    head = prof["plans"] + "/"
    if not rel.startswith(head):
        return None
    parts = rel[len(head):].split("/")
    if len(parts) != 2 or not parts[0]:
        return None
    kind = next((k for k, name in MODULE_FILES.items() if name == parts[1]), None)
    return (parts[0], kind) if kind else None


def records_glob(prof: dict) -> list[str]:
    """Git pathspecs for every record file under the plans folder, under today's name and the one before 2.2."""
    return [f":(glob){prof['plans']}/*/{name}" for name in (MODULE_FILES["record"], OLD_RECORD)]


def modules_here(tree: Path, prof: dict) -> list[str]:
    """The modules in a checkout's files: every folder under the plans folder that holds a done-when file."""
    folder = tree / prof["plans"]
    if not folder.is_dir():
        return []
    return sorted(p.name for p in folder.iterdir() if (p / MODULE_FILES["done"]).is_file())


def modules_at(worktree: Path, prof: dict, ref: str) -> list[str]:
    """The modules at `ref`, found the same way as `modules_here`."""
    listed = repository.git(worktree, "ls-tree", "-r", "--name-only", ref, "--", prof["plans"] + "/")
    found = []
    for rel in listed.stdout.splitlines() if listed.returncode == 0 else []:
        if (where := module_of(prof, rel)) and where[1] == "done":
            found.append(where[0])
    return sorted(found)


FLAT_DONE = re.compile(r"^(.+)-DONE\.json$")


def flat_modules(tree: Path, plans: str) -> list[str]:
    """The modules still in the old flat layout, where <MODULE>-DONE.json sat directly in the plans folder."""
    folder = tree / plans
    if not folder.is_dir():
        return []
    return sorted(m.group(1) for p in folder.iterdir() if p.is_file() and (m := FLAT_DONE.match(p.name)))


def module_stem(worktree: Path, prof: dict, module: str) -> str:
    """The module's name as its folder spells it, found without regard to case."""
    for stem in modules_here(worktree, prof):
        if stem.upper() == module.upper():
            return stem
    raise SystemExit(f"error: {worktree / done_rel(prof, module)} doesn't exist; the module needs planning "
                     "(/planner) first")


def stem_at_tip(worktree: Path, prof: dict, module: str) -> str:
    """module_stem, falling back to the main branch's tip, for commands that read the tip anyway. A worktree behind
    the tip lacks a module a planner has just merged: in Thrum, `plan`'s `next` named a builder's worktree for
    CONTENT-LOOP's design review, and the review stopped because that worktree didn't have the module yet."""
    try:
        return module_stem(worktree, prof, module)
    except SystemExit:
        try:
            ref = repository.tip(worktree, prof)
        except helpers.TipError:
            raise SystemExit(f"error: {worktree / done_rel(prof, module)} doesn't exist, and the main branch's tip "
                             "can't be read") from None
        stems = {n.split("/")[-1] for n in repository.names(repository.git(worktree, "ls-tree", "-z", "--name-only",
                                                                           f"{ref}:{prof['plans']}"))}
        for stem in stems:
            if stem.upper() == module.upper():
                return stem
        raise SystemExit(f"error: {module} isn't planned here or at {repository.base_ref(prof)}; the module needs "
                         f"planning "
                         "(/planner) first") from None


TABLE_HEADER = ("#", "module", "what it's for", "needs")


def table_cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def plain_cell(cell: str) -> str:
    """A table cell without its markdown: links keep their text, and backticks and bold go."""
    return re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", cell).replace("`", "").replace("**", "").strip()


def module_table(text: str | None) -> list[dict] | None:
    """The rows of the module table in ARCHITECTURE.md, in build order: the first markdown table whose header is
    `# | Module | What it's for | Needs` (any case, either apostrophe). Each row is {n, module, what, needs}, as
    written. None when there's no such table."""
    lines = (text or "").splitlines()
    for i, line in enumerate(lines):
        if not line.strip().startswith("|") or i + 1 >= len(lines):
            continue
        head = [plain_cell(c).lower().replace("’", "'") for c in table_cells(line)]
        if len(head) < 4 or head[0] != "#" or head[1] != "module" or not head[2].startswith(TABLE_HEADER[2]) \
                or head[3] != "needs" or not set(lines[i + 1].replace("|", "").strip()) <= set("-: "):
            continue
        rows = []
        for row in lines[i + 2:]:
            if not row.strip().startswith("|"):
                break
            cells = table_cells(row) + ["", "", "", ""]
            if plain_cell(cells[1]):
                rows.append({"n": cells[0], "module": plain_cell(cells[1]), "what": cells[2], "needs": cells[3]})
        return rows
    return None
