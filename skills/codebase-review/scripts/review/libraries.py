"""The libraries a project uses: how far behind they are, which are known to be vulnerable or unmaintained, and which
nothing seems to use.

Only packages that a lockfile says came from the public registry are looked up, and only their names and versions are
sent, so the name of a private package never leaves the machine."""

from __future__ import annotations

import collections
import concurrent.futures
import json
import re
import urllib.error
import urllib.parse
import urllib.request

from .imports import JS_EXT
from .parts import load_json, load_toml, packages
from .repo import MANIFESTS, Repo
from .step import Found, Options

AGENT = {"User-Agent": "codebase-review-scan"}
OSV = "https://api.osv.dev/v1"
TOOLCHAINS = ("rust-toolchain.toml", "rust-toolchain", ".python-version", ".nvmrc", ".node-version", ".tool-versions",
              "mise.toml", ".mise.toml", "go.mod")
ONLY_TYPES = ("@types/", "types-")      # libraries of type hints, which the code uses without naming


class Locked:
    """Every library a lockfile pins: ecosystem, name -> versions, and which came from the public registry."""

    def __init__(self, repo: Repo):
        self.versions: dict[tuple[str, str], set[str]] = collections.defaultdict(set)
        self.public: set[tuple[str, str]] = set()
        self.file: dict[tuple[str, str], str] = {}      # the first lockfile that pins it
        for path in sorted(repo.lockfiles):
            name = path.rsplit("/", 1)[-1]
            if reader := {"Cargo.lock": self._cargo, "package-lock.json": self._npm, "uv.lock": self._uv,
                          "poetry.lock": self._poetry}.get(name):
                known = set(self.versions)
                reader(repo.text(path))
                self.file |= dict.fromkeys(self.versions.keys() - known, path)

    def _add(self, ecosystem: str, name: str, version: str, public: bool) -> None:
        self.versions[ecosystem, name].add(version)
        if public:
            self.public.add((ecosystem, name))

    def _cargo(self, text: str) -> None:
        for p in load_toml(text).get("package", []):
            if source := p.get("source"):
                self._add("cargo", p["name"], p["version"], "github.com/rust-lang/crates.io-index" in source
                          or "index.crates.io" in source)

    def _npm(self, text: str) -> None:
        for where, p in (load_json(text).get("packages") or {}).items():
            if "node_modules/" in where and p.get("version") and not p.get("link"):
                name = p.get("name") or where.rsplit("node_modules/", 1)[-1]
                self._add("npm", name, p["version"], str(p.get("resolved", "")).startswith("https://registry.npmjs.org/"))

    def _uv(self, text: str) -> None:
        for p in load_toml(text).get("package", []):
            if registry := p.get("source", {}).get("registry"):
                self._add("pypi", p["name"], p["version"], registry.startswith("https://pypi.org/"))

    def _poetry(self, text: str) -> None:
        for p in load_toml(text).get("package", []):
            self._add("pypi", p["name"], p["version"], "source" not in p)


def _fetch(url: str, body: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, headers={**AGENT, "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=20) as answer:
        return answer.read().decode("utf-8", "replace")


def number(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", re.split(r"[-+]", version)[0])[:3])


def _breaking(version: str) -> tuple[int, ...]:
    """The part of a version whose change may break callers: the first number that isn't 0."""
    n = number(version)
    return next((n[:i + 1] for i, part in enumerate(n) if part), n)


def newest(ecosystem: str, name: str) -> str | None:
    if ecosystem == "cargo":
        low = name.lower()
        folder = f"{len(low)}/{low}" if len(low) < 3 else f"3/{low[0]}/{low}" if len(low) == 3 else f"{low[:2]}/{low[2:4]}/{low}"
        released = [json.loads(line) for line in _fetch(f"https://index.crates.io/{folder}").splitlines()]
        versions = [r["vers"] for r in released if not r["yanked"] and "-" not in r["vers"].split("+")[0]]
        return max(versions, key=number, default=None)
    if ecosystem == "npm":
        return json.loads(_fetch(f"https://registry.npmjs.org/{urllib.parse.quote(name, safe='@')}/latest"))["version"]
    return json.loads(_fetch(f"https://pypi.org/pypi/{urllib.parse.quote(name)}/json"))["info"]["version"]


def measure(repo: Repo, options: Options) -> Found:
    found = Found()
    locked = Locked(repo)
    direct = _direct(repo, locked)
    found.facts = {
        "direct": len(direct), "in_all": len(locked.versions),
        "in_several_versions": {name: sorted(v, key=number) for (_, name), v in sorted(locked.versions.items()) if len(v) > 1},
        "toolchain": {p: repo.text(p).strip()[:300] for p in TOOLCHAINS if p in repo.files},
        "kept_current_by": [p for p in repo.files if re.search(r"(^|/)(renovate\.json5?|\.renovaterc.*|dependabot\.ya?ml)$", p)],
        "checked_by": [p for p in repo.files if p.rsplit("/", 1)[-1] in ("deny.toml", "audit.toml", "osv-scanner.toml")],
    }
    _unused(repo, direct, found)
    if not locked.versions:
        found.missing.append("library versions: no lockfile the scan can read (Cargo, npm, uv or Poetry)")
    elif not options.network:
        found.missing.append("newest versions and known vulnerabilities: the scan ran without the network")
    else:
        _behind(direct, locked, found)
        _vulnerable(locked, found)
    return found


def _direct(repo: Repo, locked: Locked) -> dict[tuple[str, str], str]:
    """The libraries the project's own manifests name -> the manifest that names them first."""
    known = collections.defaultdict(list)
    for ecosystem, name in locked.versions:
        known[_plain(name)].append((ecosystem, name))
    own = {name for name, _ in packages(repo).values()}
    result: dict[tuple[str, str], str] = {}
    for folder, (_, needs) in packages(repo).items():
        manifests = {"cargo": "Cargo.toml", "npm": "package.json", "pypi": "pyproject.toml"}
        for name in sorted((needs["uses"] | needs["uses in tests"]) - own):
            for key in known[_plain(name)]:
                manifest = f"{folder}/{manifests[key[0]]}".lstrip("/")
                if manifest in repo.files:
                    result.setdefault(key, manifest)
    return result


def _plain(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name.lower())


def _unused(repo: Repo, direct: dict, found: Found) -> None:
    """A library whose name appears in no source file, test or setting other than a manifest may be unused."""
    npm_text = "\n".join(repo.text(f.path) for f in repo.of("source", "tests", "config")
                         if f.ext in JS_EXT or f.kind == "config" and f.path.rsplit("/", 1)[-1] not in MANIFESTS)
    npm_text += "\n".join(json.dumps(load_json(repo.text(p)).get("scripts") or {})
                          for p in repo.files if p.rsplit("/", 1)[-1] == "package.json")
    for (ecosystem, name), manifest in direct.items():
        if name.startswith(ONLY_TYPES):
            continue
        named = name in npm_text if ecosystem == "npm" else repo.words[name.replace("-", "_")]
        if not named:
            found.lead("library that may be unused", manifest, None, f"`{name}` isn't named in the code")


def _behind(direct: dict, locked: Locked, found: Found) -> None:
    wanted = [key for key in direct if key in locked.public]
    behind, unknown = [], []
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        for key, latest in zip(wanted, pool.map(_newest_or_none, wanted)):
            have = max(locked.versions[key], key=number)
            if latest is None:
                unknown.append(key[1])
            elif _breaking(have) < _breaking(latest):
                behind.append({"library": key[1], "have": have, "newest": latest})
                found.lead("library behind by a breaking release", direct[key], None, f"`{key[1]}` {have}, newest {latest}")
    found.facts |= {"looked_up": len(wanted) - len(unknown), "behind_by_a_breaking_release": behind}
    if unknown:
        found.missing.append(f"the newest version of {', '.join(unknown[:10])}: the registry didn't answer")
    if private := [key[1] for key in direct if key not in locked.public]:
        found.missing.append(f"{len(private)} direct libraries don't come from a public registry, so they weren't looked up")


def _newest_or_none(key: tuple[str, str]) -> str | None:
    try:
        return newest(*key)
    except (OSError, ValueError, KeyError):
        return None


def _vulnerable(locked: Locked, found: Found) -> None:
    """Known vulnerabilities, and libraries reported as unmaintained, from osv.dev."""
    ecosystems = {"cargo": "crates.io", "npm": "npm", "pypi": "PyPI"}
    pinned = [(key, v) for key in sorted(locked.public) for v in sorted(locked.versions[key])]
    hits = []
    try:
        for i in range(0, len(pinned), 500):
            batch = pinned[i:i + 500]
            queries = [{"package": {"ecosystem": ecosystems[e], "name": n}, "version": v} for (e, n), v in batch]
            answers = json.loads(_fetch(f"{OSV}/querybatch", {"queries": queries}))["results"]
            hits += [(key, v, vuln["id"]) for (key, v), a in zip(batch, answers) for vuln in a.get("vulns", [])]
        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            details = dict(zip(ids := sorted({h[2] for h in hits}), pool.map(_advisory, ids)))
    except (OSError, ValueError, KeyError) as e:
        found.missing.append(f"known vulnerabilities: osv.dev didn't answer ({e})")
        return
    reported = {}
    for key, version, id_ in hits:
        advisory = details[id_]
        # One problem often has a GitHub and a RustSec or PyPA advisory, so go by what they are both called.
        reported.setdefault((key, version, min([id_, *advisory.get("aliases", [])])), (id_, advisory))
    for (key, version, _), (id_, advisory) in reported.items():
        informational = any(a.get("database_specific", {}).get("informational") for a in advisory.get("affected", []))
        kind = "library with a warning against it" if informational else "library with a known vulnerability"
        found.lead(kind, locked.file[key], None, f"`{key[1]}` {version}: {advisory.get('summary') or id_}", advisory=id_)
    found.facts["advisories"] = len(reported)


def _advisory(id_: str) -> dict:
    return json.loads(_fetch(f"{OSV}/vulns/{id_}"))
