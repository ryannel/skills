"""The words the code uses for its types, beside the words of the project's glossary."""

from __future__ import annotations

import collections
import re

from .repo import Repo
from .step import Found, Options

TYPE = re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+|export\s+|default\s+|abstract\s+|public\s+|final\s+|data\s+|sealed\s+)*"
                  r"(?:struct|enum|trait|class|interface|type)\s+([A-Z]\w+)", re.M)
GLOSSARY = re.compile(r"(^|/)(glossary|ubiquitous[-_]language|domain[-_]language|terminology)[^/]*\.(md|mdx|rst|adoc)$", re.I)
TERM = re.compile(r"^#{2,4}\s+(.+?)\s*$|^\s*[-*]?\s*\*\*([^*\n]{2,40})\*\*|^\|\s*\*{0,2}`?([^|*`\n]{2,40}?)`?\*{0,2}\s*\|", re.M)
PIECE = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")


def _words(name: str) -> list[str]:
    return [w.lower() for w in PIECE.findall(name) if len(w) > 2]


def measure(repo: Repo, options: Options) -> Found:
    found = Found()
    defined = collections.defaultdict(set)
    for f in repo.of("source"):
        for name in TYPE.findall(repo.text(f.path)):
            defined[name].add(f.path)
    words = collections.Counter(w for name in defined for w in set(_words(name)))
    several = {n: sorted(files) for n, files in defined.items() if len({repo.parts.of(p) for p in files}) > 1}
    glossaries = [p for p in repo.files if GLOSSARY.search(p)]
    found.facts = {
        "types": len(defined),
        "words_in_type_names": dict(words.most_common(60)),
        "type_names_in_several_parts": dict(sorted(several.items(), key=lambda i: -len(i[1]))[:30]),
        "glossary": glossaries,
    }
    for name, files in several.items():
        if len(_words(name)) > 1:       # `Error` and `State` mean something different in every part, and that's fine
            found.lead("one name, several types", files[0], None,
                       f"`{name}` is also defined in {', '.join(files[1:4])}")
    if not glossaries:
        found.missing.append("the code's words against a glossary: no glossary was found")
        return found
    text = "\n".join(repo.text(p) for p in glossaries)
    terms = {t.strip(" :`*") for m in TERM.finditer(text) if (t := m[1] or m[2] or m[3])}
    vocabulary = {w for term in terms for w in _words(term)}
    in_code = " ".join(repo.text(f.path) for f in repo.of("source")).lower().replace("_", "")
    unused = sorted(t for t in terms if len(t.split()) <= 3 and not set(t) <= set("-: ")
                    and re.sub(r"[\s_-]", "", t.lower()) not in in_code)
    found.facts |= {
        "glossary_terms": len(terms), "terms_the_code_never_uses": unused[:60],
        "frequent_words_not_in_the_glossary": [w for w, n in words.most_common(200) if n >= 5 and w not in vocabulary][:40],
    }
    return found
