"""CL-852 (S3): the one walk of the feature dependency graph (`requires.features`), shared by the
plugin loader (migration order, hook rank) and by enablement (which features are effective in a
project). A cycle is found as a strongly connected group, so one cycle cannot hide another that
shares a feature with it."""

from collections.abc import Collection, Iterable, Mapping, Sequence


class FeatureCycleError(ValueError):
    """Features require each other in a cycle. `feature_id` is the first refused feature of it
    (in ID order); the message is `... in a cycle: a -> b -> a`."""

    def __init__(self, cycle: Sequence[str], feature_id: str) -> None:
        self.cycle_text = " -> ".join(cycle)
        super().__init__(f"features require each other in a cycle: {self.cycle_text}")
        self.feature_id = feature_id


def dependency_ranks(
    requires: Mapping[str, Iterable[str]], refuse_for: Collection[str] | None = None
) -> dict[str, int]:
    """Depth of each plugin in the `requires.features` graph: 0 when it needs no other plugin of
    `requires`, else one more than the deepest it needs (an ID that is not a key is not a node).
    The one walker of the plugin graph. A cycle stops the start, naming the plugins, when it
    touches an ID of `refuse_for` (None: any cycle). A cycle among other IDs only is left as it
    always was (an SDK 1 plugin's `requires` is information): its members share one depth.

    Cycles are found as strongly connected groups first, so one cycle can never hide another that
    shares a plugin with it."""
    graph = {k: sorted({r for r in v if r in requires}) for k, v in requires.items()}
    group = _groups(graph)
    members: dict[int, list[str]] = {}
    for node, g in group.items():
        members.setdefault(g, []).append(node)
    for _, nodes in sorted(members.items()):
        cyclic = len(nodes) > 1 or nodes[0] in graph[nodes[0]]
        touched = [n for n in sorted(nodes) if refuse_for is None or n in refuse_for]
        if cyclic and touched:
            cycle = _cycle_through(touched[0], graph, set(nodes))
            raise FeatureCycleError(cycle, touched[0])
    depths: dict[int, int] = {}

    def depth(g: int) -> int:
        if g not in depths:
            deeper = [depth(group[d]) for n in members[g] for d in graph[n] if group[d] != g]
            depths[g] = 1 + max(deeper) if deeper else 0
        return depths[g]

    return {node: depth(g) for node, g in group.items()}


def _groups(graph: Mapping[str, Sequence[str]]) -> dict[str, int]:
    """Tarjan: each node's strongly connected group number (a node in no cycle is alone)."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    group: dict[str, int] = {}

    def visit(node: str) -> None:
        index[node] = low[node] = len(index)
        stack.append(node)
        on_stack.add(node)
        for dep in graph[node]:
            if dep not in index:
                visit(dep)
                low[node] = min(low[node], low[dep])
            elif dep in on_stack:
                low[node] = min(low[node], index[dep])
        if low[node] == index[node]:
            number = len(set(group.values()))
            while True:
                member = stack.pop()
                on_stack.discard(member)
                group[member] = number
                if member == node:
                    break

    for node in sorted(graph):
        if node not in index:
            visit(node)
    return group


def _cycle_through(start: str, graph: Mapping[str, Sequence[str]], within: set[str]) -> list[str]:
    """One cycle that starts and ends at `start`, inside the group `within`."""
    path = [start]
    seen: set[str] = set()

    def walk(node: str) -> bool:
        for dep in graph[node]:
            if dep == start:
                path.append(start)
                return True
            if dep in within and dep not in seen:
                seen.add(dep)
                path.append(dep)
                if walk(dep):
                    return True
                path.pop()
        return False

    walk(start)
    return path
