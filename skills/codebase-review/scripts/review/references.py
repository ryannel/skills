"""What a document points at: its links, and the paths and commands it names in code marks."""

from __future__ import annotations

import posixpath
import re
from typing import NamedTuple
from urllib.parse import unquote

from .parts import load_json
from .repo import Repo

LINK = re.compile(r"!?\[[^\]]*\]\(\s*<?([^)\s>]+)>?(?:\s+[\"'][^)]*)?\)|"
                  r"<(?:img|a|source|video)\b[^>]*?(?:src|href)=[\"']([^\"']+)")
CODE = re.compile(r"`([^`\n]+)`")
FENCE = re.compile(r"^(\s*)(```+|~~~+).*?^\s*\2", re.M | re.S)
PATHLIKE = re.compile(r"^\.{0,2}/?(?:[\w.@+-]+/)+[\w.@+-]*$|^[\w-]+(?:\.[\w-]+)*\.(?:md|py|rs|tsx?|jsx?|mjs|sh)$")
RUNS = re.compile(r"\b(?:npm|pnpm|yarn|bun) run ([\w:.-]+)|\b(just|make) ([\w-]+)")
LINE_SUFFIX = re.compile(r"(?::\d+(?:-\d+)?|#L?\d.*)$")
IMAGE = re.compile(r"\.(png|jpe?g|gif|webp|svg|mp4|webm|cast)$", re.I)


class Reference(NamedTuple):
    line: int
    target: str
    resolved: str | None    # the tracked file or folder it means, or None when nothing there matches
    on_disk: bool = False   # not tracked, but in the working folder, so it works only on this machine


def _line(text: str, at: int) -> int:
    return text.count("\n", 0, at) + 1


def links(repo: Repo, path: str, text: str) -> list[Reference]:
    """The links to files of this repository."""
    blank = FENCE.sub(lambda m: "\n" * m[0].count("\n"), text)
    blank = CODE.sub(lambda m: " " * len(m[0]), blank)
    found = []
    for m in LINK.finditer(blank):
        target = unquote((m[1] or m[2]).split("#")[0].split("?")[0])
        if not target or re.match(r"[a-zA-Z][\w+.-]*:|//", target) or "{" in target or "$" in target:
            continue
        base = "" if target.startswith("/") else posixpath.dirname(path)
        resolved = posixpath.normpath(posixpath.join(base, target.lstrip("/"))).removeprefix("./")
        resolved = "" if resolved == "." else resolved
        if resolved.startswith("../"):
            continue        # outside the repository, so there is nothing to compare it with
        tracked = repo.exists(resolved)
        found.append(Reference(_line(blank, m.start()), target, resolved if tracked else None,
                               not tracked and (repo.root / resolved).exists()))
    return found


def named_paths(repo: Repo, path: str, text: str) -> list[Reference]:
    """The paths written in code marks. One counts as found if any tracked path is it, or ends with it."""
    found = []
    for m in CODE.finditer(text):
        token = LINE_SUFFIX.sub("", m[1].strip()).strip()
        if not PATHLIKE.match(token) or token.startswith(("/", "~")) or re.search(r"[<>*{}$…]|\.\.\.|YYYY|NNN", token):
            continue
        resolved = find(repo, path, token)
        found.append(Reference(_line(text, m.start()), token, resolved,
                               resolved is None and (repo.root / token).exists()))
    return found


def find(repo: Repo, path: str, token: str) -> str | None:
    clean = token.rstrip("/")
    folder = posixpath.dirname(path)
    while True:                                     # from the document's folder upwards
        candidate = posixpath.normpath(posixpath.join(folder, clean))
        if repo.exists(candidate):
            return candidate
        if not folder:
            break
        folder = posixpath.dirname(folder)
    tail = "/" + clean.removeprefix("./").lstrip("./")
    return next((p for p in repo.by_name.get(tail.rsplit("/", 1)[-1], ()) if ("/" + p).endswith(tail)), None)


def looks_like_a_path(repo: Repo, token: str) -> bool:
    """`and/or` and `crates.io/x` look like paths too, so ask for a known top folder or a file extension."""
    first = token.removeprefix("./").split("/", 1)[0]
    return first in repo.folders or "." in token.rstrip("/").rsplit("/", 1)[-1][1:]


def missing_commands(repo: Repo, text: str) -> list[Reference]:
    """`npm run x`, `make x` and `just x` where no script or target has that name."""
    scripts, targets = set(), set()
    has_package = False
    for p in repo.files:
        name = p.rsplit("/", 1)[-1]
        if name == "package.json":
            has_package = True
            scripts |= set(load_json(repo.text(p)).get("scripts") or {})
        elif name in ("Makefile", "makefile", "justfile", "Justfile", ".justfile"):
            targets |= set(re.findall(r"^@?([\w-]+)[^:=\n]*:(?!=)", repo.text(p), re.M))
    found = []
    for code in CODE.finditer(text):
        for m in RUNS.finditer(code[1]):
            if m[1] and has_package and m[1] not in scripts or m[3] and targets and m[3] not in targets:
                found.append(Reference(_line(text, code.start()), m[0], None))
    return found
