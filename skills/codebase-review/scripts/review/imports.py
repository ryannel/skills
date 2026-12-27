"""Which file uses which, read from the imports of Python, JavaScript, TypeScript and Rust.

A name that can't be resolved to one file of this repository is left out, so the graph can miss a link but should not
invent one."""

from __future__ import annotations

import ast
import collections
import functools
import posixpath
import re

from .repo import Repo

JS_EXT = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts")
JS_IMPORT = re.compile(r"""(?:\bfrom\s*|\bimport\s*\(?\s*|\brequire\s*\(\s*)["'](\.{1,2}/[^"']*|\.{1,2})["']""")
RUST_PATH = re.compile(r"\b(crate|super(?:::super)*)::((?:\w+::)*)(\{[^;]*?\}\s*;|\w+)")
RUST_COMMENT = re.compile(r"//[^\n]*")
PY_FALLBACK = re.compile(r"^\s*(?:from\s+([.\w]+)\s+import|import\s+([.\w]+))", re.M)


class Resolver:
    def __init__(self, repo: Repo):
        self.repo = repo
        self.by_module = collections.defaultdict(list)     # last part of a Python module's name -> files
        for f in repo.of("source", "tests"):
            if f.ext == ".py":
                module = f.path.removesuffix(".py").removesuffix("/__init__")
                self.by_module[module.rsplit("/", 1)[-1]].append((module, f.path))

    # ------------------------------------------------------------ Python

    def python(self, path: str, text: str) -> set[str]:
        try:
            nodes = [n for n in ast.walk(ast.parse(text)) if isinstance(n, (ast.Import, ast.ImportFrom))]
        except (SyntaxError, ValueError, RecursionError):
            names = [(0, a or b) for a, b in PY_FALLBACK.findall(text) if not (a or b).startswith(".")]
        else:
            names = []
            for n in nodes:
                if isinstance(n, ast.Import):
                    names += [(0, a.name) for a in n.names]
                else:
                    base = n.module or ""
                    names += [(n.level, f"{base}.{a.name}".strip(".")) for a in n.names]
        return {t for level, name in names if (t := self._module(path, level, name)) and t != path}

    def _module(self, path: str, level: int, name: str) -> str | None:
        """The file a module name means: the name itself, or the module that holds it."""
        for wanted in (name, name.rpartition(".")[0]):
            if not wanted:
                continue
            tail = wanted.replace(".", "/")
            if level:
                folder = "/".join(path.split("/")[:-level]) if level < len(path.split("/")) else ""
                tail = posixpath.join(folder, tail)
                hits = [f for module, f in self.by_module[tail.rsplit("/", 1)[-1]] if module == tail]
            else:
                hits = [f for module, f in self.by_module[tail.rsplit("/", 1)[-1]]
                        if module == tail or module.endswith("/" + tail)]
            if hits:
                return max(hits, key=lambda f: (_shared(f, path), -len(f)))
        return None

    # ------------------------------------------------------------ JavaScript and TypeScript

    def javascript(self, path: str, text: str) -> set[str]:
        found = set()
        for target in JS_IMPORT.findall(text):
            base = posixpath.normpath(posixpath.join(posixpath.dirname(path), target))
            stem = re.sub(r"\.[mc]?jsx?$", "", base)     # TypeScript imports ./x.js and means ./x.ts
            tries = [base, *(stem + e for e in JS_EXT), *(base + e for e in JS_EXT),
                     *(f"{base}/index{e}" for e in JS_EXT)]
            if hit := next((t for t in tries if t in self.repo.files and t != path), None):
                found.add(hit)
        return found

    # ------------------------------------------------------------ Rust

    @functools.cached_property
    def crates(self) -> list[str]:
        """The source folders of the crates, longest first."""
        folders = [p.removesuffix("Cargo.toml") + "src" for p in self.repo.files if p.rsplit("/", 1)[-1] == "Cargo.toml"]
        return sorted((f for f in folders if f in self.repo.folders), key=len, reverse=True)

    def rust(self, path: str, text: str) -> set[str]:
        crate = next((c for c in self.crates if path.startswith(c + "/")), None)
        if crate is None:
            return set()
        here = path[len(crate) + 1:].removesuffix(".rs").removesuffix("/mod").split("/")
        here = [] if here in (["lib"], ["main"], ["mod"]) else here
        found = set()
        for root, middle, last in RUST_PATH.findall(RUST_COMMENT.sub("", text)):
            above = here[:len(here) - root.count("super")] if root != "crate" else []
            base = [*above, *filter(None, middle.split("::"))]
            for name in _use_tree(last) if last.startswith("{") else [last]:
                if (hit := self._rust_module(crate, [*base, *name.split("::")])) and hit != path:
                    found.add(hit)
        return found

    def _rust_module(self, crate: str, names: list[str]) -> str | None:
        """The file of the deepest module that the start of a path names."""
        for end in range(len(names), 0, -1):
            stem = "/".join([crate, *names[:end]])
            for candidate in (stem + ".rs", stem + "/mod.rs"):
                if candidate in self.repo.files:
                    return candidate
        return None


def _shared(a: str, b: str) -> int:
    """How many folders two paths have in common at the start."""
    return sum(1 for _ in _while_equal(a.split("/")[:-1], b.split("/")[:-1]))


def _while_equal(a, b):
    for x, y in zip(a, b):
        if x != y:
            return
        yield x


def _use_tree(tree: str) -> list[str]:
    """`{a::b, c::{d, e}};` -> ["a::b", "c"]: the top level is enough to find the file."""
    names, depth, current = [], 0, ""
    for ch in tree.strip().rstrip(";").strip()[1:-1]:
        depth += (ch == "{") - (ch == "}")
        if ch == "," and depth == 0:
            names.append(current)
            current = ""
        elif depth == 0 and ch != "}":
            current += ch
    names.append(current)
    return [n for raw in names if (n := raw.strip().split(" as ")[0].strip().rstrip(":")) and n not in ("self", "*")]


def graph(repo: Repo) -> tuple[dict[str, set[str]], set[str]]:
    """(source file -> the source files it uses, the extensions whose imports aren't read)."""
    resolver = Resolver(repo)
    readers = {".py": resolver.python, ".rs": resolver.rust, **dict.fromkeys(JS_EXT, resolver.javascript)}
    code = {".go", ".java", ".kt", ".swift", ".cs", ".c", ".cc", ".cpp", ".h", ".hpp", ".rb", ".php", ".scala", ".ex",
            ".vue", ".svelte", ".dart", ".zig"}
    source = {f.path for f in repo.of("source")}
    result, unread = {}, set()
    for f in repo.of("source"):
        if reader := readers.get(f.ext):
            result[f.path] = reader(f.path, repo.text(f.path)) & source
        elif f.ext in code:
            unread.add(f.ext)
    return result, unread
