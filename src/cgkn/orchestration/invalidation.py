from __future__ import annotations

from .execution_dag import ExecutionDAG


def relationship_closure(seeds, neighbors):
    """Find reachable identities, visiting shared links and cycles only once."""
    found = set(seeds)
    pending = list(found)
    while pending:
        for other in neighbors.get(pending.pop(), ()):
            if other not in found:
                found.add(other)
                pending.append(other)
    return found


def downstream_closure(dag: ExecutionDAG, node_ids: set[str] | frozenset[str]) -> tuple[str, ...]:
    unknown = set(node_ids) - set(dag.by_id)
    if unknown:
        raise ValueError("unknown invalidation nodes: " + ",".join(sorted(unknown)))
    consumers = {}
    for node in dag.nodes:
        for producer in node.depends_on:
            consumers.setdefault(producer, set()).add(node.id)
    affected = relationship_closure(node_ids, consumers)
    order = dag.topological_order()
    return tuple(node_id for node_id in order if node_id in affected)


def invalidate_affected_subgraph(dag: ExecutionDAG, changed_nodes: set[str] | frozenset[str]) -> tuple[str, ...]:
    return downstream_closure(dag, changed_nodes)
