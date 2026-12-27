"""Formal measures of a graph of dependencies, given as node -> the nodes it uses."""

from __future__ import annotations

Graph = dict[str, set[str]]
LESS_STABLE = 0.1           # smaller differences in instability come and go with one import


def cycles(graph: dict[str, set[str]]) -> list[list[str]]:
    """The groups of nodes that can all reach each other (Tarjan's algorithm, without recursion)."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    groups = []
    for start in graph:
        if start in index:
            continue
        work = [(start, iter(sorted(graph[start])))]
        index[start] = low[start] = len(index)
        stack.append(start)
        on_stack.add(start)
        while work:
            node, children = work[-1]
            for child in children:
                if child not in graph:
                    continue
                if child not in index:
                    index[child] = low[child] = len(index)
                    stack.append(child)
                    on_stack.add(child)
                    work.append((child, iter(sorted(graph[child]))))
                    break
                if child in on_stack:
                    low[node] = min(low[node], index[child])
            else:
                work.pop()
                if work:
                    low[work[-1][0]] = min(low[work[-1][0]], low[node])
                if low[node] == index[node]:
                    group = []
                    while not group or group[-1] != node:
                        group.append(stack.pop())
                        on_stack.discard(group[-1])
                    if len(group) > 1:
                        groups.append(sorted(group))
    return sorted(groups, key=len, reverse=True)


def links_to_cut(graph: Graph, group: list[str]) -> list[tuple[str, str]]:
    """A small set of links whose removal leaves no cycle in a group: a feedback arc set.

    Finding the smallest is NP-hard. This is the greedy ordering of Eades, Lin and Smyth (1993), after which every link
    that turns out not to be needed is put back."""
    inside = {n: graph[n] & set(group) - {n} for n in group}
    users = {n: {m for m in group if n in inside[m]} for n in group}
    left, first, last = set(group), [], []
    while left:
        node = min(left, key=lambda n: (bool(inside[n] & left) and bool(users[n] & left),
                                        len(users[n] & left) - len(inside[n] & left), n))
        (first if inside[node] & left else last).append(node)
        left.remove(node)
    place = {n: i for i, n in enumerate(first + last[::-1])}
    backwards = sorted((a, b) for a in group for b in inside[a] if place[a] > place[b])
    kept = {n: {m for m in inside[n] if place[m] > place[n]} for n in group}
    needed = []
    for a, b in backwards:
        if _reaches(kept, b, a):
            needed.append((a, b))
        else:
            kept[a].add(b)
    return needed


def _reaches(graph: Graph, start: str, goal: str) -> bool:
    return goal in reachable(graph, start)


def reachable(graph: Graph, start: str) -> set[str]:
    """Everything a node depends on, directly or through others, itself included."""
    seen, queue = {start}, [start]
    while queue:
        new = graph.get(queue.pop(), set()) - seen
        seen |= new
        queue += new
    return seen


def propagation_cost(graph: Graph) -> float:
    """The share of all pairs in which the first depends on the second, directly or not, each node with itself included
    (MacCormack, Rusnak and Baldwin, 2006). It is roughly how much of the system a change can reach."""
    return sum(len(reachable(graph, n)) for n in graph) / len(graph) ** 2 if graph else 0


def instability(graph: Graph) -> dict[str, float]:
    """Robert Martin's instability: of a node's links, the share that go out. At 0 others depend on it and it depends on
    nothing, so it is hard to change. At 1 nothing depends on it."""
    users = dict.fromkeys(graph, 0)
    for targets in graph.values():
        for target in targets & graph.keys():
            users[target] += 1
    return {n: len(uses) / (len(uses) + users[n]) if uses or users[n] else 0.0 for n, uses in graph.items()}


def leans_on_less_stable(graph: Graph) -> list[tuple[str, str]]:
    """The links that break the stable dependencies principle: a node should use only what is steadier than itself."""
    value = instability(graph)
    wrong = [(a, b) for a, uses in graph.items() for b in uses & graph.keys() if value[b] - value[a] >= LESS_STABLE]
    return sorted(wrong, key=lambda link: (value[link[0]] - value[link[1]], link))
