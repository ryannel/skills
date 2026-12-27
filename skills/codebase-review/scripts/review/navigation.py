"""The navigation trial: from the file tree and a commit's subject alone, which files would a newcomer open first?

It asks a cheap model once, through agent-relay, and compares its guesses with the files each commit changed. Things that
are where you would first look score high."""

from __future__ import annotations

import collections
import json
import posixpath
import subprocess
import sys
import tempfile
from pathlib import Path

from .repo import Repo
from .step import Found, NotMeasured, Options

MODEL, EFFORT = "claude-haiku-5-5", "low"
FEWEST = 10                 # changes needed for the share to mean anything
LARGEST_PROMPT = 100_000    # bytes; Linux refuses a longer argument
SUBJECT = 25                # characters a subject needs to say what the change was
MINUTES = 5
ALONE = ["--tools", "", "--strict-mcp-config", "--disable-slash-commands", "--setting-sources", ""]


def measure(repo: Repo, options: Options) -> Found:
    if not options.navigation:
        raise NotMeasured("it was switched off")
    if not options.relay:
        raise NotMeasured("agent-relay isn't installed beside this skill")
    changes = _changes(repo, options.navigation)
    if len(changes) < FEWEST:
        raise NotMeasured(f"only {len(changes)} past commits are small and clear enough, and it needs {FEWEST}")
    guesses, cost = _ask(options.relay, _prompt(repo, changes))
    return _score(changes, guesses, cost)


def _changes(repo: Repo, wanted: int) -> list[tuple[str, set[str]]]:
    """The newest commits that changed one to four source files. Older ones were made to a tree that may have looked different."""
    source = {f.path for f in repo.of("source")}
    found = []
    for c in repo.commits:
        files = source.intersection(c.paths)
        if 1 <= len(files) <= 4 and len(c.subject) > SUBJECT:
            found.append((c.subject, files))
    return found[:wanted]


def _tree(paths: list[str]) -> str:
    folders = collections.defaultdict(list)
    for p in sorted(paths):
        folders[posixpath.dirname(p) or "."].append(posixpath.basename(p))
    return "\n".join(f"{folder}/: {' '.join(names)}" for folder, names in folders.items())


def _prompt(repo: Repo, changes: list[tuple[str, set[str]]]) -> str:
    tree = _tree([f.path for f in repo.of("source")])
    if len(tree.encode()) > LARGEST_PROMPT * 0.9:
        raise NotMeasured("the file tree is too large for one prompt")
    listed = "\n".join(f"{i}. {subject}" for i, (subject, _) in enumerate(changes, 1))
    return ("Below is the file tree of a repository, then a numbered list of changes someone made to it. For each change, "
            "name the three files you would open first to make it, most likely first, judging only from the names. Reply "
            'with JSON only, in this form: {"1": ["path", "path", "path"], "2": [...]}\n\n'
            f"<tree>\n{tree}\n</tree>\n\n<changes>\n{listed}\n</changes>")


def _ask(relay: Path, prompt: str) -> tuple[dict, dict]:
    with tempfile.TemporaryDirectory() as elsewhere:       # so that no project instructions are loaded
        command = [sys.executable, str(relay), "run", "--host", "claude", "--cwd", elsewhere, "--model", MODEL, "--effort",
                   EFFORT, "--timeout", str(MINUTES), *(f"--arg={a}" for a in ALONE), prompt]
        p = subprocess.run(command, capture_output=True, text=True, errors="replace")
    try:
        result = json.loads(p.stdout)
    except ValueError:
        raise NotMeasured(f"agent-relay failed: {(p.stderr or p.stdout).strip()[-300:]}") from None
    text = result.get("text") or ""
    if result.get("status") != "done":
        raise NotMeasured(f"the model's turn ended as {result.get('status')}: {text[:200]}")
    try:
        return json.loads(text[text.index("{"):text.rindex("}") + 1]), result.get("usage") or {}
    except ValueError:
        raise NotMeasured("the model didn't reply with JSON") from None


def _score(changes: list[tuple[str, set[str]]], guesses: dict, usage: dict) -> Found:
    first = three = folder = 0
    missed = []
    for i, (subject, files) in enumerate(changes, 1):
        guess = [g for g in guesses.get(str(i)) or [] if isinstance(g, str)][:3]
        first += bool(guess) and guess[0] in files
        three += any(g in files for g in guess)
        near = {posixpath.dirname(g) for g in guess} & {posixpath.dirname(f) for f in files}
        folder += bool(near)
        if not near:
            missed.append({"change": subject, "was_in": sorted(files), "guessed": guess})

    def share(n: int) -> int:
        return round(100 * n / len(changes))

    return Found(facts={"changes": len(changes), "first_guess_percent": share(first), "in_three_percent": share(three),
                        "right_folder_percent": share(folder), "model": f"{MODEL}, {EFFORT}", "usage": usage,
                        "looked_in_the_wrong_folder": missed})
