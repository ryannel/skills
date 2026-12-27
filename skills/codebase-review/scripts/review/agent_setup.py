"""What an agent loads before it starts work here, and what in it has gone out of date."""

from __future__ import annotations

import collections
import re
from pathlib import Path

from . import references
from .parts import load_json, load_toml
from .repo import Repo
from .step import Found, Options

INSTRUCTIONS = {"CLAUDE.md", "AGENTS.md", "GEMINI.md", "AGENT.md", ".cursorrules", "copilot-instructions.md"}
IMPORT = re.compile(r"(?:^|\s)@([\w./~-]+\.\w+)")
FRONTMATTER = re.compile(r"\A---\n(.*?)\n---", re.S)
LONG_INSTRUCTIONS, LONG_SKILL = 200, 500      # lines, from Anthropic's own guidance
CHARACTERS_PER_TOKEN = 4                      # an estimate; the real count depends on the model
REPEATED = 160                                # characters that make a repeated paragraph worth pointing out
MEMORY_INDEX_LINES = 200                      # how much of MEMORY.md Claude Code loads


def tokens(text: str) -> int:
    return round(len(text) / CHARACTERS_PER_TOKEN)


def measure(repo: Repo, options: Options) -> Found:
    found = Found()
    instructions = [p for p in repo.files if p.rsplit("/", 1)[-1] in INSTRUCTIONS]
    skills = [p for p in repo.files if p.endswith("/SKILL.md")]
    loaded = {agent: _loaded(repo, start) for agent, start in (("claude", "CLAUDE.md"), ("codex", "AGENTS.md"))}
    installed = installed_skills(repo)
    found.facts = {
        "loaded_at_the_start": {
            agent: {"files": files, "instruction_tokens": sum(files.values())} for agent, files in loaded.items() if files},
        "skills_agents_load_here": {p: tokens(_description(_read(repo, p))) for p in installed},
        "skills_in_the_repository": len(skills),
        "tool_servers": _tool_servers(repo),
        "instruction_files": {p: repo.files[p].lines for p in instructions},
        "tokens_are": f"estimates, at {CHARACTERS_PER_TOKEN} characters each; tool definitions aren't counted",
    }
    for path in [*instructions, *skills]:
        text, limit = repo.text(path), LONG_SKILL if path.endswith("SKILL.md") else LONG_INSTRUCTIONS
        if repo.files[path].lines > limit:
            found.lead("long for a file agents load", path, None, f"{repo.files[path].lines} lines")
        for ref in references.named_paths(repo, path, text):
            if ref.resolved is None and not ref.on_disk and references.looks_like_a_path(repo, ref.target):
                found.lead("may point agents at something that is gone", path, ref.line,
                           f"`{ref.target}` isn't in the repository")
        for ref in references.missing_commands(repo, text):
            found.lead("may give agents a command that is gone", path, ref.line, f"`{ref.target}` isn't defined")
    _repeated(repo, [*instructions, *skills], found)
    if options.personal:
        _personal(repo, found)
    else:
        found.missing.append("memories: they are outside the repository, so the scan reads them only with --personal")
    return found


def installed_skills(repo: Repo) -> list[str]:
    """The skills whose descriptions a host loads here, from its own folder. Others are the project's product."""
    return [p for p in _skill_paths(repo) if _description(_read(repo, p))]


def _read(repo: Repo, path: str) -> str:
    return repo.text(path) if path in repo.files else (repo.root / path).read_text(errors="replace")


def _loaded(repo: Repo, start: str) -> dict[str, int]:
    """file -> tokens, for an instruction file and everything it imports with @."""
    files, queue = {}, [start]
    while queue:
        path = queue.pop()
        if path in files or path not in repo.files:
            continue
        text = repo.text(path)
        files[path] = tokens(text)
        if start == "CLAUDE.md":        # the other hosts read an @ as text
            plain = references.CODE.sub("", references.FENCE.sub("", text))
            queue += [t for m in IMPORT.findall(plain) if (t := references.find(repo, path, m))]
    return files


def _skill_paths(repo: Repo) -> list[str]:
    """The skills in the folders hosts read, following links, as paths from the root."""
    seen, found = set(), []
    for folder in (".claude/skills", ".agents/skills", ".codex/skills"):
        for path in sorted((repo.root / folder).glob("*/SKILL.md")):
            relative = str(path.relative_to(repo.root))
            if repo.omitted(relative) or (relative in repo.tree and relative not in repo.files):
                continue
            if (real := path.resolve()) not in seen:
                seen.add(real)
                found.append(str(path.relative_to(repo.root)))
    return found


def _description(text: str) -> str:
    head = FRONTMATTER.match(text)
    m = re.search(r"^description:\s*(.*(?:\n[ \t]+.*)*)", head[1], re.M) if head else None
    return re.sub(r"\s+", " ", m[1]).strip(" >|\"'") if m else ""


def _tool_servers(repo: Repo) -> list[str]:
    servers = set()
    if ".mcp.json" in repo.files:
        servers |= set(load_json(repo.text(".mcp.json")).get("mcpServers") or {})
    if ".codex/config.toml" in repo.files:
        servers |= set(load_toml(repo.text(".codex/config.toml")).get("mcp_servers") or {})
    return sorted(servers)


def _repeated(repo: Repo, paths: list[str], found: Found) -> None:
    places = collections.defaultdict(set)
    for path in paths:
        for paragraph in re.split(r"\n\s*\n", repo.text(path)):
            if len(words := re.sub(r"\s+", " ", paragraph).strip()) >= REPEATED:
                places[words].add(path)
    for words, files in places.items():
        if len(files) > 1:
            first, *others = sorted(files)
            found.lead("agents may read this twice", first, None, f"also in {', '.join(others)}: \"{words[:90]}…\"")


def _personal(repo: Repo, found: Found) -> None:
    """Claude Code's memories for this project."""
    home = Path.home() / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(repo.root))
    index = home / "memory" / "MEMORY.md"
    if index.is_file():
        head = "\n".join(index.read_text(errors="replace").splitlines()[:MEMORY_INDEX_LINES])
        memories = [p for p in index.parent.glob("*.md") if p != index]
        unlisted = sorted(p.name for p in memories if p.name not in head)
        found.facts["memory"] = {"folder": str(index.parent), "files": len(memories), "index_tokens": tokens(head),
                                 "not_in_the_index": unlisted}
        for path in memories:
            for ref in references.named_paths(repo, "", path.read_text(errors="replace")):
                if ref.resolved is None and not ref.on_disk and references.looks_like_a_path(repo, ref.target):
                    found.lead("a memory may point at something that is gone", str(path), ref.line,
                               f"`{ref.target}` isn't in the repository")
