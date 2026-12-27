"""Documents: dead links, ones nothing links to, ones the code has moved on from, and images nothing makes."""

from __future__ import annotations

import collections

from . import references
from .repo import Repo, classify
from .step import Found, Options

STANDARD = {"readme", "license", "licence", "changelog", "contributing", "security", "code_of_conduct", "notice",
            "authors", "claude", "agents", "gemini", "skill", "codeowners", "llms"}
MANY_COMMITS = 10        # changes to the code a document names since the document itself last changed


def measure(repo: Repo, options: Options) -> Found:
    found = Found()
    docs = [f for f in repo.of("docs") if f.ext in (".md", ".mdx", ".markdown", ".rst", ".adoc")]
    linked: set[str] = set()
    images: dict[str, set[str]] = collections.defaultdict(set)
    for f in docs:
        for target in _targets(repo, f.path, found):
            linked.add(target)
            if references.IMAGE.search(target):
                images[target].add(f.path)

    folders_linked = linked - {""}
    for f in docs:
        if f.path not in linked and f.path.rpartition("/")[0] not in folders_linked and not _standard(f.path):
            found.lead("document nothing points to", f.path, None, "no other document links to it or names it")
    made = " ".join(repo.text(f.path) for f in repo.of("source", "tests", "config"))
    for image, users in images.items():
        if classify(image) not in ("tests", "data") and image.rsplit("/", 1)[-1] not in made:
            found.lead("image nothing in the repository makes", image, None, "used by " + ", ".join(sorted(users)[:3]))

    folders = collections.Counter()
    for f in docs:
        folders["/".join(f.path.split("/")[:-1][:2]) or "(root)"] += f.lines
    kinds = collections.Counter(lead["kind"] for lead in found.leads)
    found.facts = {
        "documents": len(docs), "lines": sum(f.lines for f in docs), "largest_folders": dict(folders.most_common(10)),
        "dead_links": kinds["dead link"], "names_not_found": kinds["may name something that is gone"],
        "nothing_points_to": kinds["document nothing points to"], "images": len(images), "readme": _readme(repo),
    }
    return found


def _targets(repo: Repo, path: str, found: Found) -> set[str]:
    """The tracked files and folders a document links to or names. What it points at and isn't there becomes a lead."""
    text = repo.text(path)
    links, named = references.links(repo, path, text), references.named_paths(repo, path, text)
    for link in links:
        if link.on_disk:
            found.lead("link to a file that isn't in git", path, link.line, f"`{link.target}` is only on this machine")
        elif link.resolved is None:
            found.lead("dead link", path, link.line, f"`{link.target}` doesn't exist")
    for name in named:
        if name.resolved is None and not name.on_disk and references.looks_like_a_path(repo, name.target):
            found.lead("may name something that is gone", path, name.line, f"`{name.target}` isn't in the repository")
    _left_behind(repo, path, {n.resolved for n in named if n.resolved in repo.files}, found)
    return {r.resolved for r in (*links, *named) if r.resolved is not None}


def _standard(path: str) -> bool:
    return path.rsplit("/", 1)[-1].split(".")[0].lower() in STANDARD


def _left_behind(repo: Repo, path: str, named: set[str], found: Found) -> None:
    """A document whose code has changed many times since it did may have gone out of date."""
    code = {p for p in named if repo.files[p].kind == "source"}
    if not code:
        return
    written = repo.last_changed.get(path, 0)
    later = sum(1 for c in repo.commits if c.time > written and code.intersection(c.paths))
    if later >= MANY_COMMITS:
        found.lead("document the code may have moved on from", path, None,
                   f"the code it names has changed in {later} commits since", commits=later)


def _readme(repo: Repo) -> dict | None:
    path = next((p for p in repo.files if p.lower() in ("readme.md", "readme.rst", "readme")), None)
    if path is None:
        return None
    images = [r.resolved or r.target for r in references.links(repo, path, repo.text(path))
              if references.IMAGE.search(r.target)]
    return {"file": path, "lines": repo.files[path].lines, "images": images}
