"""Keeps a statement's layout after names in it were qualified: lines aligned under an opening bracket stay aligned,
and a line pushed past the width limit is wrapped after a comma inside a bracket. Nothing else is touched, and the
caller checks that the statement parses to the same tree as before."""
from __future__ import annotations

import ast
import io
import re
import tokenize

WIDTH = 120
OPEN, CLOSE = "([{", ")]}"


def _tokens(lines: list[str]):
    return list(tokenize.generate_tokens(io.StringIO("\n".join(lines) + "\n").readline))


def _layout(lines: list[str]):
    """For each line: the innermost bracket open at its end as (line, col), and whether it lies inside a string."""
    toks = _tokens(lines)
    stack, open_at_end, in_string = [], {}, set()
    fstring = 0
    by_line = {}
    for t in toks:
        if t.type == tokenize.STRING or t.type == getattr(tokenize, "FSTRING_MIDDLE", -1):
            for ln in range(t.start[0] + 1, t.end[0] + 1):
                in_string.add(ln - 1)
        if t.type == getattr(tokenize, "FSTRING_START", -1):
            fstring += 1
        elif t.type == getattr(tokenize, "FSTRING_END", -1):
            fstring -= 1
            for ln in range(t.start[0], t.end[0] + 1):
                pass
        if t.type == tokenize.OP and not fstring:
            if t.string in OPEN:
                stack.append((t.start[0] - 1, t.start[1]))
            elif t.string in CLOSE and stack:
                stack.pop()
        by_line[t.end[0] - 1] = list(stack)
    for i in range(len(lines)):
        st = by_line.get(i)
        if st is None:
            st = open_at_end.get(i - 1, [])
        open_at_end[i] = list(st)
    return open_at_end, in_string


def indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def realign(lines: list[str], edits: dict[int, list[tuple[int, int, str]]]) -> tuple[list[str], set[int]]:
    """Applies the edits, given per line as (start char, end char, new text), and moves each line aligned under a
    bracket by as much as the bracket moved. Returns the lines and the ones that changed."""
    open_at_end, in_string = _layout(lines)

    def moved(line: int, col: int) -> int:
        return sum(len(new) - (b - a) for a, b, new in edits.get(line, []) if b <= col)

    shift = [0] * len(lines)
    for i in range(1, len(lines)):
        if i in in_string or not lines[i].strip():
            continue
        stack = open_at_end.get(i - 1) or []
        if not stack:
            continue
        bl, bc = stack[-1]
        if indent(lines[i]) == bc + 1:
            shift[i] = bc + shift[bl] + moved(bl, bc) - bc
    out, changed = [], set()
    for i, line in enumerate(lines):
        for a, b, new in sorted(edits.get(i, []), reverse=True):
            line = line[:a] + new + line[b:]
        if shift[i] > 0:
            line = " " * shift[i] + line
        elif shift[i] < 0:
            line = line[-shift[i]:] if line[:-shift[i]].strip() == "" else line
        if line != lines[i]:
            changed.add(i)
        out.append(line)
    return out, changed


def _scan(lines: list[str], i: int):
    """The tokens of line i outside f-string bodies, each with the brackets open just before it."""
    toks = _tokens(lines)
    stack, fstring, out = [], 0, []
    for k, t in enumerate(toks):
        if t.type == getattr(tokenize, "FSTRING_START", -1):
            if not fstring and t.start[0] - 1 == i:
                end = _matching_end(toks, k)
                out.append((tokenize.TokenInfo(tokenize.STRING, None, t.start, end.end, t.line), list(stack)))
            fstring += 1
            continue
        if t.type == getattr(tokenize, "FSTRING_END", -1):
            fstring -= 1
            continue
        if fstring:
            continue
        if t.start[0] - 1 == i:
            out.append((t, list(stack)))
        if t.type == tokenize.OP and t.string in OPEN:
            stack.append(t)
        elif t.type == tokenize.OP and t.string in CLOSE and stack:
            stack.pop()
    return out


def _matching_end(toks, k):
    depth = 0
    for u in toks[k:]:
        if u.type == tokenize.FSTRING_START:
            depth += 1
        elif u.type == tokenize.FSTRING_END:
            depth -= 1
            if not depth:
                return u
    return None


def _string_cut(text: str) -> list[int]:
    """Offsets in a one-line string literal just after a space, outside any `{}` field, where it can be cut."""
    j = 0
    while j < len(text) and text[j] not in "'\"":
        j += 1
    prefix, quote = text[:j], text[j]
    if text[j:j + 3] in ('"""', "\'\'\'"):
        return []
    f = "f" in prefix.lower() or "t" in prefix.lower()
    out, depth, k = [], 0, j + 1
    while k < len(text) - 1:
        c = text[k]
        if c == "\\":
            k += 2
            continue
        if f and c in "{}" and text[k + 1:k + 2] == c and not depth:
            k += 2
            continue
        if f and c == "{":
            depth += 1
        elif f and c == "}":
            depth -= 1
        elif c == " " and not depth and k + 1 < len(text) - 1:
            out.append(k + 1)
        k += 1
    return out


def _candidates(lines: list[str], i: int):
    """Ways to break line i, best first, each as the lines that replace it."""
    line = lines[i]
    toks = _scan(lines, i)
    opened_here = [t for t, _ in toks if t.type == tokenize.OP and t.string in OPEN]
    end_open = {(ln, c) for ln, c in _layout(lines)[0].get(i, [])}

    def safe(cut: int) -> bool:
        # a bracket opened on this line after the cut and still open would move, and lines aligned to it with it
        aligned = {indent(x) for x in lines[i + 1:] if x.strip()}
        return not any(b.start[1] >= cut and (i, b.start[1]) in end_open and b.start[1] + 1 in aligned
                       for b in opened_here)

    def under(stack) -> int:
        b = stack[-1]
        return b.start[1] + 1 if b.start[0] - 1 == i else indent(line)

    comment = next((t for t, _ in toks if t.type == tokenize.COMMENT), None)
    if comment and line[:comment.start[1]].strip() and len(line[:comment.start[1]].rstrip()) <= WIDTH:
        yield [" " * indent(line) + comment.string, line[:comment.start[1]].rstrip()]
    for t, stack in reversed(toks):
        if t.type == tokenize.OP and t.string == "," and stack and t.end[1] <= WIDTH and safe(t.end[1]):
            rest = line[t.end[1]:].strip()
            if rest and not rest.startswith(("#",) + tuple(CLOSE)):
                yield [line[:t.end[1]].rstrip(), " " * under(stack) + rest]
    for t, stack in reversed(toks):
        if t.type == tokenize.NAME and t.string in ("and", "or") and stack and t.start[1] <= WIDTH and safe(t.start[1]):
            yield [line[:t.start[1]].rstrip(), " " * under(stack) + line[t.start[1]:].strip()]
    for t, stack in reversed(toks):
        if t.type == tokenize.STRING and stack and t.end[0] == t.start[0]:
            text = line[t.start[1]:t.end[1]]
            j = 0
            while text[j] not in "'\"":
                j += 1
            for cut in reversed(_string_cut(text)):
                at = t.start[1] + cut
                if at + 1 <= WIDTH:
                    col = t.start[1] if (lines[i].strip().startswith(text) or t.start[1] == under(stack)) \
                        else under(stack)
                    yield [line[:at] + text[j], " " * col + text[:j + 1] + line[at:]]
                    break
    m = re.match(r"(\s*)(if|elif|while|return) (.*?)(:?)(\s*#.*)?$", line)
    if m and not toks[0][1] and re.search(r" (and|or) ", m.group(3)) and not m.group(3).startswith("("):
        yield [f"{m.group(1)}{m.group(2)} ({m.group(3)}){m.group(4)}{m.group(5) or ''}"]


def _logical_lines(lines: list[str]) -> dict[int, tuple[int, int]]:
    """For each line that holds code, the span of lines of its logical line, so a break only tokenizes that much."""
    spans, first = {}, None
    for t in _tokens(lines):
        if t.type in (tokenize.NL, tokenize.COMMENT, tokenize.INDENT, tokenize.DEDENT, tokenize.ENCODING):
            continue
        if first is None:
            first = t.start[0] - 1
        if t.type in (tokenize.NEWLINE, tokenize.ENDMARKER):
            for k in range(first, t.end[0]):
                spans[k] = (first, t.end[0])
            first = None
    return spans


def wrap(lines: list[str], changed: set[int], check=lambda lines: True) -> list[str]:
    """Breaks each changed line longer than the width, keeping only a break that `check` accepts."""
    lines = list(lines)
    i, tries, spans, accepted = 0, 0, None, 0
    while i < len(lines):
        tries += 1
        if tries > 10 * len(lines) + 1000:
            raise RuntimeError(f"wrap made no progress at line {i}: {lines[i]!r}")
        if i in changed and len(lines[i]) > WIDTH:
            if spans is None:
                spans = _logical_lines(lines)
            a, b = spans.get(i, (i, i + 1))
            for new in _candidates(lines[a:b], i - a):
                if not all(n.strip() for n in new) or new == [lines[i]]:
                    continue  # a break with nothing before it would repeat forever
                trial = lines[:i] + new + lines[i + 1:]
                if check(trial):
                    accepted += 1
                    if accepted > 400:
                        raise RuntimeError(f"wrap keeps breaking line {i}: {new!r}")
                    lines, spans = trial, None
                    grew = len(new) - 1
                    changed = {c + grew if c > i else c for c in changed} | set(range(i, i + len(new)))
                    break
            else:
                i += 1
            continue
        i += 1
    return lines


def same_tree(a: str, b: str) -> bool:
    try:
        return ast.dump(ast.parse(a)) == ast.dump(ast.parse(b))
    except SyntaxError:
        return False
