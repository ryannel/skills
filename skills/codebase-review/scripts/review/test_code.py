"""The tests: how many, how long they take, and which look as if they can't fail or waste time."""

from __future__ import annotations

import ast
import collections
import re
import xml.etree.ElementTree as ET

from .imports import JS_EXT
from .repo import Repo
from .step import Found, Options

RUST_TEST = re.compile(r"#\[(?:\w+::)*(?:test|rstest|test_case)\b[^\]]*\]((?:\s*(?://[^\n]*|#\[[^\n]*\]))*)\s*(?:pub\s+)?(?:async\s+)?fn\s+(\w+)")
RUST_FUNCTION = re.compile(r"\bfn\s+(\w+)")
CALL = re.compile(r"\b(\w+)\s*\(")
JS_TEST = re.compile(r"^\s*(?:it|test)(?:\.\w+)?\s*\(\s*([\"'`])(.*?)\1", re.M)
PROVES = {
    "rust": re.compile(r"assert|panic!|\.unwrap\(|\.unwrap_err\(|\.expect\(|\?\s*;|unreachable!|check|verify"),
    "js": re.compile(r"\bexpect\b|\bassert|\.should\b|\bfail\(|verify|check"),
}
WAIT = re.compile(r"\b(?:thread::sleep|time\.sleep|tokio::time::sleep|asyncio\.sleep|waitForTimeout|setTimeout)\s*\(")
SKIP = {
    "rust": re.compile(r"#\[ignore\b"),
    "python": re.compile(r"^\s*@(?:unittest|pytest\.mark)\.(?:skip|xfail)\w*", re.M),
    "js": re.compile(r"\b(?:it|test|describe)\.(?:skip|todo)\b|\bxit\("),
}
MOCK = re.compile(r"\bMagicMock\b|\bMock\(|\bpatch\(|\bjest\.(?:mock|fn)\b|\bvi\.(?:mock|fn)\b|\bmockall\b|\bsinon\b|@patch\b")
# Only the usual places, because searching a whole working folder for them can take minutes.
REPORTS = ("*.xml", "target/nextest/*/*.xml", "test-results/*.xml", "test-results/*/*.xml", "reports/*.xml",
           "build/test-results/*/*.xml")


def language(ext: str) -> str | None:
    return {".rs": "rust", ".py": "python"}.get(ext) or ("js" if ext in JS_EXT else None)


def measure(repo: Repo, options: Options) -> Found:
    found = Found()
    # Rust keeps tests beside the code; elsewhere they are in files of their own.
    files = [f for f in repo.of("source", "tests") if f.kind == "tests" or f.ext == ".rs" and RUST_TEST.search(repo.text(f.path))]
    proving = frozenset().union(*(_proving(f.ext, repo.text(f.path)) for f in files))
    count = collections.Counter()
    waits = skips = 0
    mocks = []
    for f in files:
        text = repo.text(f.path)
        tests = list(tests_in(f.ext, text, proving))
        count[f.ext] += len(tests)
        for name, line, proves in tests:
            if not proves:
                found.lead("test that may not be able to fail", f.path, line, f"`{name}` has no visible assertion")
        for m in WAIT.finditer(text):
            waits += 1
            found.lead("fixed wait in a test", f.path, text.count("\n", 0, m.start()) + 1, m[0].rstrip("( "))
        for m in SKIP[lang].finditer(text) if (lang := language(f.ext)) else ():
            skips += 1
            found.lead("skipped test", f.path, text.count("\n", 0, m.start()) + 1, m[0])
        if MOCK.search(text):
            mocks.append(f.path)
    source = sum(f.lines for f in repo.of("source"))
    found.facts = {
        "tests": sum(count.values()), "by_language": {k: v for k, v in count.items() if v},
        "lines_in_test_files": sum(f.lines for f in repo.of("tests")), "lines_of_source": source,
        "fixed_waits": waits, "skipped": skips, "files_with_mocks": mocks, **_times(repo),
    }
    if "slowest" not in found.facts:
        found.missing.append("how long each test takes: no JUnit report from a past run was found")
    return found


def tests_in(ext: str, text: str, proving: frozenset[str] = frozenset()):
    """(name, line, whether it can visibly fail) for every test in a file. `proving` names the helpers that can fail."""
    lang = language(ext)
    if lang == "python":
        for node in _python_functions(text):
            if node.name.startswith("test_"):
                yield node.name, node.lineno, _python_proves(node) or not proving.isdisjoint(_python_calls(node))
    elif lang == "rust":
        for m in RUST_TEST.finditer(text):
            body = _block(text, m.end())
            proves = "should_panic" in m[0] or PROVES["rust"].search(body) or not proving.isdisjoint(CALL.findall(body))
            yield m[2], text.count("\n", 0, m.start()) + 1, bool(proves)
    elif lang == "js":
        tests = list(JS_TEST.finditer(text))
        ends = [m.start() for m in tests[1:]] + [len(text)]      # a test's body runs to the next test, near enough
        for m, end in zip(tests, ends):
            yield m[2], text.count("\n", 0, m.start()) + 1, bool(PROVES["js"].search(text, m.end(), end))


def _proving(ext: str, text: str) -> set[str]:
    """The functions of a test file that can fail, or that call one in the same file that can."""
    if ext == ".rs":
        bodies = {m[1]: _block(text, m.end()) for m in RUST_FUNCTION.finditer(text)}
        proving = {name for name, body in bodies.items() if PROVES["rust"].search(body)}
        calls = {name: set(CALL.findall(body)) for name, body in bodies.items()}
    elif ext == ".py":
        functions = _python_functions(text)
        proving = {n.name for n in functions if _python_proves(n)}
        calls = {n.name: _python_calls(n) for n in functions}
    else:
        return set()
    while more := {name for name, called in calls.items() if name not in proving and called & proving}:
        proving |= more
    return proving


def _block(text: str, start: int) -> str:
    """The text from the next opening brace to the one that closes it, near enough for a search."""
    opening = text.find("{", start)
    if opening < 0:
        return ""
    depth = 0
    for i in range(opening, len(text)):
        depth += (text[i] == "{") - (text[i] == "}")
        if depth == 0:
            return text[opening:i]
    return text[opening:]


def _python_functions(text: str) -> list:
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return []
    return [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]


def _python_calls(node) -> set[str]:
    return {n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", "")
            for n in ast.walk(node) if isinstance(n, ast.Call)}


def _python_proves(node) -> bool:
    return any(isinstance(n, (ast.Assert, ast.Raise)) for n in ast.walk(node)) \
        or any(re.search(r"assert|raises|fail|check|verify|expect", name, re.I) for name in _python_calls(node))


def _times(repo: Repo) -> dict:
    """The slowest tests, from the newest JUnit report a past run left on disk."""
    reports = [p for pattern in REPORTS for p in repo.root.glob(pattern)]
    if not reports:
        return {}
    newest = max(reports, key=lambda p: p.stat().st_mtime)
    try:
        cases = [(float(c.get("time") or 0), f"{c.get('classname', '')} {c.get('name', '')}".strip())
                 for c in ET.parse(newest).iter("testcase")]
    except (ET.ParseError, ValueError, OSError):
        return {}
    if not cases:
        return {}
    return {"timed_by": str(newest.relative_to(repo.root)), "seconds_in_all": round(sum(t for t, _ in cases)),
            "slowest": [{"test": name, "seconds": t} for t, name in sorted(cases, reverse=True)[:20]]}
