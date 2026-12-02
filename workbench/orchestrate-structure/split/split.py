"""Splits agent_loop.py into the orchestrate package, by the layout in layout.py.

    python3 split.py report [source]     where each name goes, and every reference that points up the layers
    python3 split.py write [source]      write scripts/orchestrate/ and the facade agent_loop.py

The tool can be run again on a newer agent_loop.py, which is why the moves are made by it and not by hand.
"""
from __future__ import annotations

import ast
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import layout  # noqa: E402
import names as nm
import tidy  # noqa: E402

REPO = HERE.parents[2]
SCRIPTS = REPO / "skills/orchestration/lead/scripts"
SOURCE = SCRIPTS / "agent_loop.py"


def is_import(st: nm.Statement) -> bool:
    return isinstance(st.node, (ast.Import, ast.ImportFrom))


class Plan:
    def __init__(self, source: str):
        self.source = source
        self.lines = source.splitlines()
        self.tree, self.stmts = nm.read(source)
        self.rank = {m: i for i, m in enumerate(layout.ORDER)}
        self.pinned: dict[str, str] = {}
        for mod, ns in layout.NAMES.items():
            if mod not in self.rank:
                raise SystemExit(f"layout: {mod} is not in ORDER")
            for n in ns:
                if n in self.pinned:
                    raise SystemExit(f"layout: {n} is listed for {self.pinned[n]} and {mod}")
                self.pinned[n] = mod
        self.imported = set()  # names bound by import statements: every module imports what it uses
        self.defined: dict[str, nm.Statement] = {}
        for st in self.stmts:
            if is_import(st):
                self.imported.update(st.defines)
                continue
            for n in st.defines:
                self.defined.setdefault(n, st)
        known = set(self.defined) | self.imported
        missing = [n for n in self.pinned if n not in known]
        if missing:
            raise SystemExit(f"layout names that the script doesn't define: {' '.join(missing)}")
        self.owner: dict[str, str] = {}
        self.assign()

    def section_module(self, st: nm.Statement) -> str:
        if st.section not in layout.SECTIONS:
            raise SystemExit(f"no module for section {st.section!r}")
        return layout.SECTIONS[st.section]

    def assign(self):
        prev = "config"
        for st in self.stmts:
            if is_import(st):
                st.owner = ""
                continue
            first = next((n for n in st.defines if n in self.pinned), None)
            if first:
                st.owner = self.pinned[first]
            elif st.defines:
                st.owner = self.section_module(st)
            else:
                st.owner = prev  # a statement that defines nothing stays with the one before it
            prev = st.owner
            for n in st.defines:
                self.owner.setdefault(n, st.owner)

    # ---- dependencies

    def deps(self, st: nm.Statement) -> set[str]:
        return {r.id for r in st.refs if r.id in self.defined and r.id not in st.defines}

    def users(self):
        out = defaultdict(set)  # name -> modules that use it
        for st in self.stmts:
            if st.owner:
                for d in self.deps(st):
                    out[d].add(st.owner)
        return out

    def movable(self, st: nm.Statement) -> bool:
        return st.defines and not any(n in self.pinned for n in st.defines)

    def sink(self) -> list[tuple[str, str, str]]:
        """Move section-placed names down to the lowest module that uses them, with what they need, when nothing
        pinned stands in the way. Returns the moves made."""
        moves = []
        changed = True
        while changed:
            changed = False
            users = self.users()
            for st in self.stmts:
                if not st.owner or not st.defines:
                    continue
                lowest = min((users.get(n, set()) for n in st.defines), key=len, default=set())
                lowest = set().union(*(users.get(n, set()) for n in st.defines))
                if not lowest:
                    continue
                target = min(lowest, key=self.rank.get)
                if self.rank[target] >= self.rank[st.owner]:
                    continue
                plan = self.pull(st, target, set())
                if plan is None:
                    continue
                for s in plan:
                    moves.append((",".join(s.defines), s.owner, target))
                    s.owner = target
                    for n in s.defines:
                        self.owner[n] = target
                changed = True
        return moves

    def pull(self, st, target, seen):
        """The statements that must move to `target` for `st` to move there, or None when one is pinned."""
        if id(st) in seen:
            return []
        seen.add(id(st))
        if self.rank[st.owner] <= self.rank[target]:
            return []
        if not self.movable(st):
            return None
        out = [st]
        for d in self.deps(st):
            dst = self.defined[d]
            if self.rank[dst.owner] > self.rank[target]:
                more = self.pull(dst, target, seen)
                if more is None:
                    return None
                out += more
        return out

    def top_names(self, module: str) -> set[str]:
        return {n for st in self.stmts if st.owner == module for n in st.defines} | self.imported

    def upward(self):
        out = []
        for st in self.stmts:
            if not st.owner:
                continue
            for d in sorted(self.deps(st)):
                o = self.owner[d]
                if self.rank[o] > self.rank[st.owner]:
                    out.append((st.owner, ",".join(st.defines) or f"line {st.start}", o, d))
        return out


def report(plan: Plan):
    moves = plan.sink()
    for name, old, new in moves:
        print(f"moved down: {name}: {old} -> {new}")
    up = plan.upward()
    for a, who, b, d in up:
        print(f"UP {a}:{who} uses {b}:{d}")
    sizes = defaultdict(int)
    for st in plan.stmts:
        if st.owner:
            sizes[st.owner] += st.end - st.start + 1
    print()
    for m in layout.ORDER:
        print(f"{sizes.get(m, 0):6} {m}")
    print(f"{len(moves)} moves, {len(up)} upward references")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "report"
    src = Path(sys.argv[2]) if len(sys.argv) > 2 else SOURCE
    p = Plan(src.read_text())
    if cmd == "report":
        report(p)


def bound_in(nodes) -> set[str]:
    out = set()
    for node in nodes:
        for n in ast.walk(node):
            if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
                out.add(n.id)
            elif isinstance(n, ast.arg):
                out.add(n.arg)
            elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                out.add(n.name)
            elif isinstance(n, (ast.Import, ast.ImportFrom)):
                out.update((a.asname or a.name).split(".")[0] for a in n.names)
            elif isinstance(n, ast.ExceptHandler) and n.name:
                out.add(n.name)
    return out


def needed_modules(plan: Plan) -> dict[str, set[str]]:
    out = defaultdict(set)
    for st in plan.stmts:
        if st.owner:
            for d in plan.deps(st):
                if plan.owner[d] != st.owner:
                    out[st.owner].add(plan.owner[d])
    return out


def clashes(plan: Plan, alias) -> list[str]:
    """Places where a qualified reference `alias.name` would hit a local name, and aliases two modules share."""
    out = set()
    for st in plan.stmts:
        if not st.owner:
            continue
        for r in st.refs:
            o = plan.owner.get(r.id)
            if o and o != st.owner and r.id not in st.defines:
                a = alias(o)
                if a in getattr(r, "shadow", set()) or a in plan.top_names(st.owner):
                    out.add(f"{st.owner} uses {o} as {a}, which {','.join(st.defines)} binds")
    names = [alias(m) for m in layout.ORDER]
    out |= {f"alias {n} is used by two modules" for n in names if names.count(n) > 1}
    return sorted(out)


# ---- writing the package

PACKAGE = SCRIPTS / "orchestrate"


def alias(module: str) -> str:
    return module.split(".")[-1]


def import_line(module: str) -> str:
    pkg, _, leaf = ("orchestrate." + module).rpartition(".")
    return f"from {pkg} import {leaf}"


def rewrite(plan: Plan, st: nm.Statement) -> list[str]:
    """The statement's source lines, with every reference to another module's name qualified by that module."""
    lines = plan.lines[st.start - 1:st.end]
    edits = defaultdict(list)
    for r in st.refs:
        o = plan.owner.get(r.id)
        if o is None or o == st.owner:
            continue
        if not isinstance(r.ctx, ast.Load):
            raise SystemExit(f"{st.defines}: assigns {r.id}, which {o} owns (line {r.lineno})")
        edits[r.lineno].append((r.col_offset, r.end_col_offset, f"{alias(o)}.{r.id}"))
    by_line = {}  # 0-based line in the statement -> edits in characters, since the AST gives byte offsets
    for ln, es in edits.items():
        raw = lines[ln - st.start].encode()
        by_line[ln - st.start] = [(len(raw[:a].decode()), len(raw[:b].decode()), new) for a, b, new in es]
    plain = []
    for i, line in enumerate(lines):
        for a, b, new in sorted(by_line.get(i, []), reverse=True):
            line = line[:a] + new + line[b:]
        plain.append(line)
    if not by_line:
        return plain
    out, changed = tidy.realign(lines, by_line)
    want = ast.dump(ast.parse("\n".join(plain)))

    def check(trial: list[str]) -> bool:
        try:
            return ast.dump(ast.parse("\n".join(trial))) == want
        except SyntaxError:
            return False

    out = tidy.wrap(out, changed, check)
    if not check(out):
        raise SystemExit(f"{st.defines}: tidying the qualified lines changed the code")
    return out


def imports_for(plan: Plan, module: str, stmts: list[nm.Statement]) -> list[str]:
    used = {r.id for st in stmts for r in st.refs}
    out = ["from __future__ import annotations", ""]
    std, local = [], []
    for st in plan.stmts:
        if not is_import(st) or st.defines == ["annotations"]:
            continue
        node = st.node
        keep = [a for a in node.names if (a.asname or a.name).split(".")[0] in used]
        if not keep:
            continue
        names = ", ".join(a.name + (f" as {a.asname}" if a.asname else "") for a in keep)
        text = f"import {names}" if isinstance(node, ast.Import) else f"from {node.module} import {names}"
        third = (getattr(node, "module", None) or node.names[0].name).split(".")[0] in ("codex_quota", "delivery_history",
                                                                      "observability_model", "relay",
                                                                      "observability_server")
        (local if third else std).append(text)
    need = sorted({plan.owner[r.id] for st in stmts for r in st.refs
                   if plan.owner.get(r.id) and plan.owner[r.id] != module}, key=plan.rank.get)
    for m in need:
        if plan.rank[m] > plan.rank[module]:
            raise SystemExit(f"{module} would import {m}, which is above it")
    out += std
    if local:
        out += [""] + local
    if need:
        out += [""] + [import_line(m) for m in need]
    return out


def module_text(plan: Plan, module: str) -> str:
    stmts = [st for st in plan.stmts if st.owner == module]
    doc = layout.DOCS.get(module, "")
    body: list[str] = []
    prev = None
    for st in stmts:
        text = [ln for ln in rewrite(plan, st) if not nm.banner(ln)]
        while text and not text[0].strip():
            text.pop(0)
        if prev is not None:
            gap = st.start - prev.end - 1 if st.index == prev.index + 1 else 2
            between = plan.lines[prev.end:st.start - 1] if st.index == prev.index + 1 else []
            if any(nm.banner(x) for x in between) or st.index != prev.index + 1:
                gap = 2
            body += [""] * min(gap, 2)
        body += text
        prev = st
    head = [f'"""{doc}"""'] if doc else []
    text = "\n".join(head + imports_for(plan, module, stmts) + ["", ""] + body) + "\n"
    for old, new in layout.EDITS.get(module, []):
        if text.count(old) != 1:
            raise SystemExit(f"{module}: edit {old!r} matches {text.count(old)} times")
        text = text.replace(old, new)
    return text


def write(plan: Plan):
    plan.sink()
    if plan.upward():
        raise SystemExit("references point up the layers; run report")
    docstring = plan.stmts[0]
    plan.stmts[0].owner = ""  # the module docstring becomes cli.help_texts.USAGE (see layout.EDITS)
    last = plan.stmts[-1]
    if isinstance(last.node, ast.If) and "__main__" in ast.unparse(last.node.test):
        last.owner = ""  # the facade runs main
    for st in plan.stmts:
        if any(isinstance(n, (ast.Global, ast.Nonlocal)) for n in ast.walk(st.node)) and st.owner:
            for n in ast.walk(st.node):
                if isinstance(n, ast.Global):
                    for g in n.names:
                        if plan.owner.get(g) != st.owner:
                            raise SystemExit(f"{st.defines} declares global {g}, which {plan.owner.get(g)} owns")
    if PACKAGE.exists():
        import shutil
        shutil.rmtree(PACKAGE)
    usage_src = "\n".join(plan.lines[docstring.node.lineno - 1:docstring.end])
    layout.EDITS.setdefault("cli.help_texts", []).append(("USAGE = __doc__", "USAGE = " + usage_src))
    for module in layout.ORDER:
        path = PACKAGE / (module.replace(".", "/") + ".py")
        path.parent.mkdir(parents=True, exist_ok=True)
        init = path.parent / "__init__.py"
        if path.parent != PACKAGE and not init.exists():
            init.write_text(f'"""{layout.PACKAGE_DOCS[path.parent.name]}"""\n')
        path.write_text(module_text(plan, module))
    (PACKAGE / "__init__.py").write_text(layout.INIT.format(
        modules="\n".join(f'    "{m}",' for m in layout.ORDER)))
    SOURCE.write_text(layout.FACADE)


if __name__ == "__main__" and sys.argv[1:2] == ["write"]:
    write(Plan((Path(sys.argv[2]) if len(sys.argv) > 2 else SOURCE).read_text()))
