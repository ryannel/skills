"""Renames a local variable inside one top-level function of agent_loop.py, so a module alias can take its name.

    python3 rename_local.py FUNCTION OLD NEW [FUNCTION OLD NEW ...]

Only Name nodes are renamed: keyword-argument names and attributes are left alone, and a parameter is refused,
because renaming it would change the function's interface.
"""
import ast
import sys
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[3] / "skills/orchestration/lead/scripts/agent_loop.py"


def rename(source: str, func: str, old: str, new: str) -> str:
    tree = ast.parse(source)
    node = next(n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == func)
    if any(a.arg == old for a in ast.walk(node) if isinstance(a, ast.arg)):
        raise SystemExit(f"{old} is a parameter in {func}")
    if any(isinstance(n, ast.Name) and n.id == new for n in ast.walk(node)):
        raise SystemExit(f"{new} is already used in {func}")
    lines = source.splitlines(keepends=True)
    spots = sorted(((n.lineno, n.col_offset, n.end_col_offset) for n in ast.walk(node)
                    if isinstance(n, ast.Name) and n.id == old), reverse=True)
    for ln, a, b in spots:
        raw = lines[ln - 1].encode()
        assert raw[a:b].decode() == old
        lines[ln - 1] = (raw[:a] + new.encode() + raw[b:]).decode()
    return "".join(lines)


if __name__ == "__main__":
    args = sys.argv[1:]
    src = SOURCE.read_text()
    for i in range(0, len(args), 3):
        src = rename(src, *args[i:i + 3])
    ast.parse(src)
    SOURCE.write_text(src)
