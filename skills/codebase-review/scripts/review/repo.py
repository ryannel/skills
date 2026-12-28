"""The repository under review, read at one commit, so nothing moves while it is measured."""

from __future__ import annotations

import collections
import fnmatch
import functools
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import NamedTuple

KINDS = ("source", "tests", "config", "docs", "data")
HISTORY_DAYS = 180
WORD = re.compile(r"[A-Za-z_]\w+")
FIX = re.compile(r"\b(fix|fixes|fixup|hotfix|bug\w*|repair\w*|regress\w*|broken|revert\w*)\b", re.I)
MANIFESTS = ("Cargo.toml", "package.json", "pyproject.toml")

LOCKFILES = {
    "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", "bun.lockb", "bun.lock", "Cargo.lock",
    "poetry.lock", "uv.lock", "Pipfile.lock", "pdm.lock", "Gemfile.lock", "composer.lock", "go.sum", "flake.lock",
    "Podfile.lock", "Package.resolved", "mix.lock", "pubspec.lock", "packages.lock.json", "gradle.lockfile",
}
DEFAULT_IGNORES = ("/.codebase-review/", "*.min.js", "*.min.css", "*.map", "*.snap", "*.svg", "*.csv", "*.tsv")
VENDORED = re.compile(r"(^|/)(vendor|vendored|third[-_]party|node_modules|external)/")
DATA_EXT = {".csv", ".tsv", ".jsonl", ".ndjson", ".ipynb", ".po", ".pot", ".xliff", ".geojson", ".gltf", ".obj", ".mtl",
            ".usda", ".patch", ".diff"}
DATA_DIRS = {"fixtures", "fixture", "testdata", "test-data", "test_data", "__snapshots__", "snapshots", "golden",
             "goldens"}
DOC_EXT = {".md", ".markdown", ".mdx", ".rst", ".txt", ".adoc", ".asciidoc", ".org"}
DOC_NAMES = {"license", "licence", "copying", "notice", "authors", "contributors", "changelog", "changes", "history",
             "readme", "codeowners"}
DOC_PREFIXES = {"license", "licence", "copying", "notice", "readme"}
TEST_DIRS = {"test", "tests", "__tests__", "spec", "specs", "e2e"}
TEST_NAME = re.compile(r"(^test_.+\.py$|_test\.(py|go|rb|exs?)$|(^|_)tests?\.rs$|\.(test|spec)\.[A-Za-z0-9]+$|_spec\.rb$|"
                       r"(Test|Tests|Spec|IT)\.(java|kt|scala|swift|cs|groovy)$|^conftest\.py$)")
CONFIG_EXT = {".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".json", ".json5", ".jsonc", ".properties", ".env",
              ".xml", ".plist", ".hcl", ".ron"}


class Fail(Exception):
    """An error the caller can act on: the message says what was wrong and what to do."""


class File(NamedTuple):
    path: str
    kind: str
    lines: int
    size: int
    blob: str

    @property
    def ext(self) -> str:
        return os.path.splitext(self.path)[1].lower()


class Commit(NamedTuple):
    sha: str
    time: int
    subject: str
    paths: tuple[str, ...]

    @property
    def is_fix(self) -> bool:
        """Whether the subject says the commit repairs something, which is only as reliable as the subject."""
        return bool(FIX.search(self.subject))


def matches(path: str, pattern: str) -> bool:
    """Whether a .gitignore-style pattern matches a path from the repository root."""
    anchored = pattern.startswith("/")
    p = pattern.strip("/")
    if pattern.endswith("/"):
        if anchored or "/" in p:
            return fnmatch.fnmatchcase(path, p + "/*")
        return any(fnmatch.fnmatchcase(part, p) for part in path.split("/")[:-1])
    if anchored or "/" in p:
        return fnmatch.fnmatchcase(path, p) or fnmatch.fnmatchcase(path, p + "/*")
    return fnmatch.fnmatchcase(path.rsplit("/", 1)[-1], p)


def is_catalog_manifest(data) -> bool:
    """Whether a parsed JSON object is an exported codebase-review catalogue manifest."""
    if not isinstance(data, dict):
        return False
    key = data.get("id")
    commit = data.get("commit")
    return (isinstance(key, str) and bool(re.fullmatch(r"[\w-]+", key))
            and isinstance(commit, str) and bool(re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", commit))
            and isinstance(data.get("count"), int) and isinstance(data.get("files"), dict)
            and all(isinstance(part, str) and part.endswith(".jsonl") for part in data["files"]))


def classify(path: str, overrides=()) -> str:
    """The kind of a file. The last matching override wins."""
    for pattern, kind in reversed(overrides):
        if matches(path, pattern):
            return kind
    *folders, name = path.split("/")
    stem, ext = os.path.splitext(name.lower())
    dirs = {d.lower() for d in folders}
    if ext in DATA_EXT or dirs & DATA_DIRS:
        return "data"
    if ext in DOC_EXT or (not ext and (stem in DOC_NAMES or stem.split("-", 1)[0] in DOC_PREFIXES)):
        return "docs"
    if dirs & TEST_DIRS or TEST_NAME.search(name):
        return "tests"
    if ext in CONFIG_EXT or name.lower().startswith(("dockerfile", "containerfile", ".env")) or (name.startswith(".") and not ext):
        return "config"
    return "source"


class Repo:
    """One commit of a git repository. Files are read from git, so uncommitted changes don't count."""

    def __init__(self, start: str | Path = ".", commit: str = "HEAD", *, exclude=(), include_patch=()):
        top = subprocess.run(["git", "-C", str(start), "rev-parse", "--show-toplevel"], capture_output=True, text=True)
        if top.returncode:
            raise Fail(f"{start} is not inside a git repository; run this from the repository you want reviewed")
        self.root = Path(top.stdout.strip())
        self.commit = self.git("rev-parse", "--verify", f"{commit}^{{commit}}").strip()
        self.exclude = list(exclude)
        self.include_patch = list(dict.fromkeys(include_patch))
        self.vendor_patches = [p for p in self.tree if VENDORED.search(p) and p.endswith((".patch", ".diff"))]
        self.files, self.left_out = self._reviewable()
        for patch in self.include_patch:
            if patch not in self.vendor_patches or patch not in self.files:
                raise Fail(f"--include-patch needs an exact eligible vendor patch path, got {patch!r}")
        for pattern in self.exclude:
            if not pattern.strip("/") or not any(matches(p, pattern) for p in self.files.keys() | self.lockfiles):
                raise Fail(f"--exclude {pattern!r} matches no eligible file at {commit}")
        omitted = {p for p in self.files.keys() | self.lockfiles if self.omitted(p)}
        if omitted:
            self.left_out["explicit"] = len(omitted - self.lockfiles)
            self.lockfiles -= omitted
            self.files = {p: f for p, f in self.files.items() if p not in omitted}
        if set(self.include_patch) & omitted:
            raise Fail("a selected vendor patch is also excluded")
        self.selection = {"exclude": self.exclude, "include_patch": self.include_patch,
                          "vendor_patches": self.vendor_patches, "left_out": self.left_out.copy(),
                          "eligible_files": sum(f.kind != "data" for f in self.files.values()),
                          "data_files": sum(f.kind == "data" for f in self.files.values())}

    def omitted(self, path: str) -> bool:
        return any(matches(path, pattern) for pattern in self.exclude)

    def git(self, *args: str, stdin: str | None = None) -> str:
        p = subprocess.run(["git", "-C", str(self.root), *args], input=stdin, capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        if p.returncode:
            raise Fail(f"`git {' '.join(args[:4])}` failed: {(p.stderr or p.stdout).strip()}")
        return p.stdout

    def main_branch(self) -> str:
        """The branch changes are made against: the remote's default one, or a local main or master."""
        for name in ("origin/HEAD", "origin/main", "origin/master", "main", "master"):
            if subprocess.run(["git", "-C", str(self.root), "rev-parse", "--verify", "-q", f"{name}^{{commit}}"],
                              capture_output=True).returncode == 0:
                return name
        raise Fail("there is no main or master branch to compare with; name where the change starts with --base")

    # ------------------------------------------------------------ files

    @functools.cached_property
    def tree(self) -> dict[str, tuple[str, int]]:
        """path -> (blob, bytes) for every regular file; symlinks and submodules are left out."""
        entries = {}
        for entry in filter(None, self.git("ls-tree", "-r", "-l", "-z", "--full-tree", self.commit).split("\0")):
            meta, path = entry.split("\t", 1)
            mode, kind, blob, size = meta.split()
            if kind == "blob" and mode != "120000":
                entries[path] = (blob, int(size))
        return entries

    def _line_counts(self) -> dict[str, int | None]:
        """path -> number of lines, or None for a file git treats as binary."""
        empty = self.git("hash-object", "-t", "tree", "--stdin", stdin="").strip()
        diff = self.git("diff", "--numstat", "-z", "--no-renames", "--no-textconv", "--no-ext-diff", empty, self.commit)
        rows = (entry.split("\t", 2) for entry in filter(None, diff.split("\0")))
        return {path: None if added == "-" else int(added) for added, _deleted, path in rows}

    def _settings(self, name: str) -> list[str]:
        """The lines of a file in .codebase-review/, without comments."""
        try:
            text = (self.root / ".codebase-review" / name).read_text()
        except OSError:
            return []
        return [line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith("#")]

    def _marked_generated(self) -> set[str]:
        """Paths .gitattributes marks linguist-generated or linguist-vendored, the convention GitHub uses."""
        parts = self.git("check-attr", "-z", "--stdin", "linguist-generated", "linguist-vendored",
                         stdin="\0".join(self.tree) + "\0").split("\0")
        return {parts[i] for i in range(0, len(parts) - 2, 3) if parts[i + 2] in ("set", "true")}

    def _catalog_ignores(self) -> list[str]:
        """Ignore exported codebase-review catalogue folders so reviews do not review their own metadata."""
        manifests = [p for p in self.tree if p == "catalog.json" or p.endswith("/catalog.json")]
        if not manifests:
            return []
        blobs = self.read([self.tree[p][0] for p in manifests])
        patterns = []
        for path in manifests:
            try:
                data = json.loads(blobs[self.tree[path][0]])
            except (KeyError, ValueError):
                continue
            if not is_catalog_manifest(data):
                continue
            if "/" in path:
                patterns.append("/" + path.rsplit("/", 1)[0] + "/")
            else:
                patterns.extend(["/catalog.json", "/review.json"])
        return patterns

    def _reviewable(self) -> tuple[dict[str, File], dict[str, int]]:
        lines, generated = self._line_counts(), self._marked_generated() if self.tree else set()
        self.ignores = [*DEFAULT_IGNORES, *self._catalog_ignores(), *self._settings("ignore")]
        self.lockfiles = set()
        overrides = [tuple(rule.rsplit(None, 1)) for rule in self._settings("kinds")]
        if bad := [r for r in overrides if len(r) != 2 or r[1] not in KINDS]:
            raise Fail(f".codebase-review/kinds: expected a path pattern and one of {', '.join(KINDS)}, not {bad[0]}")
        keep, left_out = {}, dict.fromkeys(("ignored", "generated", "vendored", "binary", "empty"), 0)
        for path, (blob, size) in self.tree.items():
            count = lines.get(path)
            if any(matches(path, p) for p in self.ignores):
                left_out["ignored"] += 1
            elif path in generated:
                left_out["generated"] += 1
            elif VENDORED.search(path) and path not in self.include_patch:
                left_out["vendored"] += 1
            elif path.rsplit("/", 1)[-1] in LOCKFILES:
                self.lockfiles.add(path)
                left_out["ignored"] += 1
            elif count is None:
                left_out["binary"] += 1
            elif not count:
                left_out["empty"] += 1
            else:
                keep[path] = File(path, "source" if path in self.include_patch else classify(path, overrides), count, size, blob)
        return keep, left_out

    def of(self, *kinds: str) -> list[File]:
        return [f for f in self.files.values() if f.kind in kinds]

    @functools.cached_property
    def _texts(self) -> dict[str, str]:
        """blob -> text of everything reviewable except data, read in one call to git."""
        blobs = list(dict.fromkeys(f.blob for f in self.files.values() if f.kind != "data"))
        return self.read(blobs)

    def read(self, blobs: list[str]) -> dict[str, str]:
        """blob -> text, in one call to git."""
        if not blobs:
            return {}
        data = subprocess.run(["git", "-C", str(self.root), "cat-file", "--batch"], capture_output=True, check=True,
                              input=("\n".join(blobs) + "\n").encode()).stdout
        texts, at = {}, 0
        for blob in blobs:
            end = data.index(b"\n", at)
            size = int(data[at:end].split()[2])
            texts[blob] = data[end + 1:end + 1 + size].decode("utf-8", "replace")
            at = end + 1 + size + 1
        return texts

    def text(self, path: str) -> str:
        """The content of any tracked file at the commit, lockfiles included."""
        blob = self.tree[path][0]
        return self._texts[blob] if blob in self._texts else self.read([blob])[blob]

    def exists(self, path: str) -> bool:
        return path in self.tree or path in self.folders

    @functools.cached_property
    def folders(self) -> set[str]:
        found = {""}
        for path in self.tree:
            while "/" in path:
                path = path.rsplit("/", 1)[0]
                found.add(path)
        return found

    @functools.cached_property
    def _export(self) -> tempfile.TemporaryDirectory:
        folder = tempfile.TemporaryDirectory(prefix="codebase-review-")
        for f in self.of("source", "tests"):
            target = Path(folder.name) / f.path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(self.text(f.path), encoding="utf-8", newline="")
        return folder

    def close(self) -> None:
        """Delete the temporary folder, if one was made."""
        if folder := self.__dict__.pop("_export", None):
            folder.cleanup()

    @property
    def exported(self) -> Path:
        """A temporary folder holding the source and the tests, for tools that read files."""
        return Path(self._export.name)

    @functools.cached_property
    def parts(self):
        from .parts import Parts        # parts.py needs Repo
        return Parts(self)

    @functools.cached_property
    def imports(self) -> tuple[dict[str, set[str]], set[str]]:
        from . import imports
        return imports.graph(self)

    @functools.cached_property
    def words(self) -> collections.Counter:
        """How often each identifier occurs in the source, the tests and the settings, manifests left out."""
        found: collections.Counter = collections.Counter()
        for f in self.of("source", "tests", "config"):
            if f.path.rsplit("/", 1)[-1] not in MANIFESTS:
                found.update(WORD.findall(self.text(f.path)))
        return found

    @functools.cached_property
    def by_name(self) -> dict[str, list[str]]:
        """The last part of a path -> every tracked file and folder with that name."""
        names: dict[str, list[str]] = {}
        for path in (*self.tree, *self.folders):
            names.setdefault(path.rsplit("/", 1)[-1], []).append(path)
        return names

    # ------------------------------------------------------------ history

    @functools.cached_property
    def commits(self) -> list[Commit]:
        """The commits of the last HISTORY_DAYS days, newest first, without merges."""
        since = int(self.git("show", "-s", "--format=%ct", self.commit)) - HISTORY_DAYS * 86400
        log = self.git("log", "--no-merges", "--no-renames", f"--since={since}", "--name-only",
                       "--format=%x01%H%x02%ct%x02%s", self.commit)
        found = []
        for entry in log.split("\x01")[1:]:
            header, *paths = entry.strip().split("\n")
            sha, when, subject = header.split("\x02", 2)
            found.append(Commit(sha, int(when), subject, tuple(p for p in paths if p)))
        return found

    @functools.cached_property
    def added_in(self) -> dict[str, str]:
        """path -> the commit that added it, for files that were added within the history that is read."""
        if not self.commits:
            return {}
        before = self.git("rev-list", "-1", f"--before={self.commits[0].time - HISTORY_DAYS * 86400}", self.commit).strip()
        old = set(self.git("ls-tree", "-r", "-z", "--name-only", "--full-tree", before).split("\0")) if before else set()
        first = {path: c.sha for c in self.commits for path in c.paths}     # newest first, so the oldest is what stays
        return {path: sha for path, sha in first.items() if path not in old}

    @functools.cached_property
    def main_line(self) -> list[str]:
        """"sha time" for the commits of the last HISTORY_DAYS days on the main line, newest first. Any other commit may
        be from a branch, where the rest of the code was missing."""
        since = int(self.git("show", "-s", "--format=%ct", self.commit)) - HISTORY_DAYS * 86400
        return self.git("log", "--first-parent", f"--since={since}", "--format=%H %ct", self.commit).split("\n")[:-1]

    def source_at(self, commit: str) -> dict[str, str]:
        """path -> blob for the source at an earlier commit. A file that is gone now goes by its path."""
        endings = {f.ext for f in self.of("source")}
        overrides = [tuple(rule.rsplit(None, 1)) for rule in self._settings("kinds")]
        found = {}
        for entry in filter(None, self.git("ls-tree", "-r", "-z", "--full-tree", commit).split("\0")):
            meta, path = entry.split("\t", 1)
            mode, kind, blob = meta.split()
            if kind != "blob" or mode == "120000":
                continue
            if path in self.tree:
                keep = path in self.files and self.files[path].kind == "source"
            else:
                keep = os.path.splitext(path)[1].lower() in endings and classify(path, overrides) == "source" \
                    and not VENDORED.search(path) and not self.omitted(path) \
                    and not any(matches(path, p) for p in self.ignores)
            if keep:
                found[path] = blob
        return found

    @functools.cached_property
    def last_changed(self) -> dict[str, int]:
        """path -> when it last changed, for files that changed within the history that is read."""
        times: dict[str, int] = {}
        for c in self.commits:
            for path in c.paths:
                times.setdefault(path, c.time)
        return times
