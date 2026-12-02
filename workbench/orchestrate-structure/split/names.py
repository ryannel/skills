"""Reads agent_loop.py into top-level statements, and finds each reference to a top-level name.

A top-level statement is one def, class, assignment or other statement at module level, together with the comment
block above it. A reference is a Name node that resolves to the module's globals, found with an ordinary
scope analysis: function and comprehension scopes bind their own names, class scopes are skipped by the functions
inside them, and `global` declarations are honoured.
"""
from __future__ import annotations

import ast
import builtins
from dataclasses import dataclass, field

BUILTINS = set(dir(builtins)) | {"__file__", "__name__", "__doc__", "__spec__", "__loader__", "__package__"}
SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef,
          ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


@dataclass
class Statement:
    index: int
    node: ast.stmt
    start: int  # first line, 1-based, including the comment block and decorators above it
    end: int  # last line, 1-based
    defines: list[str]
    section: str
    refs: list[ast.Name] = field(default_factory=list)  # Name nodes that resolve to module globals
    owner: str = ""


def defined_names(node: ast.stmt) -> list[str]:
    out = []
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return [node.name]
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        return [(a.asname or a.name).split(".")[0] for a in node.names]
    targets = []
    if isinstance(node, ast.Assign):
        targets = node.targets
    elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
        targets = [node.target]
    for t in targets:
        for n in ast.walk(t):
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
                out.append(n.id)
    if isinstance(node, (ast.If, ast.Try, ast.With, ast.For)):
        for sub in ast.walk(node):
            if sub is not node and isinstance(sub, ast.stmt):
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    out.append(sub.name)
                elif isinstance(sub, (ast.Assign, ast.AnnAssign)):
                    out += defined_names(sub)
    return out


def _scope_nodes(nodes):
    """Every node evaluated in the current scope, stopping at nested scopes but including the parts of them that the
    current scope evaluates: decorators, defaults, bases and a comprehension's first iterable."""
    stack = list(nodes)
    while stack:
        n = stack.pop()
        yield n
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            a = n.args
            stack += n.decorator_list + a.defaults + [d for d in a.kw_defaults if d]
            stack += [x.annotation for x in a.posonlyargs + a.args + a.kwonlyargs if x.annotation]
            stack += [x.annotation for x in (a.vararg, a.kwarg) if x and x.annotation]
            if n.returns:
                stack.append(n.returns)
            continue
        if isinstance(n, ast.Lambda):
            stack += n.args.defaults + [d for d in n.args.kw_defaults if d]
            continue
        if isinstance(n, ast.ClassDef):
            stack += n.decorator_list + n.bases + [k.value for k in n.keywords]
            continue
        if isinstance(n, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            stack.append(n.generators[0].iter)
            continue
        stack += list(ast.iter_child_nodes(n))


def _bindings(nodes):
    bound, declared_global, declared_nonlocal = set(), set(), set()
    for n in _scope_nodes(nodes):
        if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
            bound.add(n.id)
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound.add(n.name)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            bound.update((a.asname or a.name).split(".")[0] for a in n.names)
        elif isinstance(n, ast.ExceptHandler) and n.name:
            bound.add(n.name)
        elif isinstance(n, (ast.MatchAs, ast.MatchStar)) and n.name:
            bound.add(n.name)
        elif isinstance(n, ast.MatchMapping) and n.rest:
            bound.add(n.rest)
        elif isinstance(n, ast.Global):
            declared_global.update(n.names)
        elif isinstance(n, ast.Nonlocal):
            declared_nonlocal.update(n.names)
        elif isinstance(n, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            bound.update(_walrus_targets(n))
    return bound, declared_global, declared_nonlocal


def _walrus_targets(comp):
    """An assignment expression inside a comprehension binds in the enclosing function, not the comprehension."""
    out, stack = set(), list(ast.iter_child_nodes(comp))
    while stack:
        n = stack.pop()
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            continue
        if isinstance(n, ast.NamedExpr):
            out.add(n.target.id)
        stack += list(ast.iter_child_nodes(n))
    return out


class _Scope:
    def __init__(self, kind, parent, bound, glob=(), nonloc=()):
        self.kind, self.parent = kind, parent
        self.glob = set(glob)
        self.bound = set(bound) - self.glob

    def visible_locals(self) -> set[str]:
        out, s = set(), self
        while s is not None:
            if s.kind in ("function", "comp") or s is self:
                out |= s.bound
            s = s.parent
        return out

    def resolves_global(self, name: str) -> bool:
        if self.kind == "module":
            return True
        if name in self.glob:
            return True
        if name in self.bound:
            return False
        s = self.parent
        while s is not None:
            if s.kind in ("function", "comp") and name in s.bound and name not in s.glob:
                return False
            if s.kind in ("function", "comp") and name in s.glob:
                return True
            s = s.parent
        return True


def global_refs(stmt: ast.stmt) -> list[ast.Name]:
    """The Name nodes in a top-level statement that resolve to the module's globals."""
    out: list[ast.Name] = []

    def visit_scope(nodes, scope):
        for n in _scope_nodes(nodes):
            if isinstance(n, ast.Name) and scope.resolves_global(n.id):
                n.shadow = scope.visible_locals()  # names a qualified reference here must not collide with
                out.append(n)
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                a = n.args
                params = {x.arg for x in a.posonlyargs + a.args + a.kwonlyargs}
                params |= {x.arg for x in (a.vararg, a.kwarg) if x}
                body = n.body if isinstance(n.body, list) else [n.body]
                bound, glob, nonloc = _bindings(body)
                visit_scope(body, _Scope("function", scope, bound | params, glob, nonloc))
            elif isinstance(n, ast.ClassDef):
                bound, glob, nonloc = _bindings(n.body)
                visit_scope(n.body, _Scope("class", scope, bound, glob, nonloc))
            elif isinstance(n, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
                targets = set()
                for g in n.generators:
                    targets |= {x.id for x in ast.walk(g.target) if isinstance(x, ast.Name)}
                inner = _Scope("comp", scope, targets)
                parts = []
                for i, g in enumerate(n.generators):
                    parts.append(g.target)
                    if i:
                        parts.append(g.iter)
                    parts += g.ifs
                if isinstance(n, ast.DictComp):
                    parts += [n.key, n.value]
                else:
                    parts.append(n.elt)
                visit_scope(parts, inner)

    visit_scope([stmt], _Scope("module", None, set()))
    return out


def banner(line: str) -> str | None:
    s = line.strip()
    if s.startswith("# ----") and s.rstrip("-").strip() != "#":
        return s.lstrip("# -").strip()
    return None


def read(source: str) -> tuple[ast.Module, list[Statement]]:
    tree = ast.parse(source)
    lines = source.splitlines()
    stmts: list[Statement] = []
    section = "header"
    prev_end = 0
    body = tree.body
    for i, node in enumerate(body):
        first = min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", [])])
        # the comment block directly above, after the previous statement
        start = first
        j = first - 1  # 1-based line above
        while j > prev_end and (lines[j - 1].strip().startswith("#") or not lines[j - 1].strip()):
            j -= 1
        k = j + 1
        while k < first and not lines[k - 1].strip():
            k += 1
        start = k
        for ln in range(prev_end + 1, first):
            b = banner(lines[ln - 1])
            if b:
                section = b
        st = Statement(i, node, start, node.end_lineno, defined_names(node), section)
        st.refs = global_refs(node)
        stmts.append(st)
        prev_end = node.end_lineno
    return tree, stmts
