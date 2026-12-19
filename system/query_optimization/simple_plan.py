#
#    This is ExplainDB, educational database systems materials.
#
#    Copyright (C) 2026 Prof. Dr. Jens Dittrich, Saarland University
#
#    This program is free software: you can redistribute it and/or modify
#    it under the terms of the GNU Affero General Public License as
#    published by the Free Software Foundation, either version 3 of the
#    License, or (at your option) any later version.
#
#    This program is distributed in the hope that it will be useful,
#    but WITHOUT ANY WARRANTY; without even the implied warranty of
#    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#    GNU Affero General Public License for more details.
#
#    You should have received a copy of the GNU Affero General Public License
#    along with this program.  If not, see <https://www.gnu.org/licenses/>.
#
"""Simple plans from a query graph: a fixed join order without costs, run interpreted on the push-based operators."""

from __future__ import annotations

from typing import Any

from system.interfaces.query_processing.operators import Operator
from system.interfaces.query_processing.readable_store import ReadableStore
from system.query_optimization.query_graph import JoinEdge, QueryGraph, RelationNode
from system.query_processing.operators import SHJ, Collect, Filter, Project, TableScan


def run_simple_plan(
    graph: QueryGraph, store: ReadableStore, TA_id: int
) -> list[tuple[Any, ...]]:
    """Runs the simple plan of a query graph and returns the rows of the query.

    This is the entry point to run a query graph. Read the graph and run the plan in the same open transaction, so
    the catalog and the rows come from one snapshot. The rows come in no particular order, as the query has no
    ORDER BY.

    :param graph: A query graph of :meth:`QueryGraph.of_query`, e.g. of :func:`sql_to_query_graph`.
    :param store: The store holding the tables of the graph.
    :param TA_id: The id of the open transaction that the plan reads in.
    :return: One tuple per row of the result, with one value per output of the graph, in SELECT order; an output
        that shows the same column as an earlier one repeats its value.
    :raises ValueError: As :func:`simple_plan`.
    """
    root: Collect = simple_plan(graph, store, TA_id)
    root.interpret_open()
    root.interpret_close()
    # the position of every output in the rows of the plan, which hold each column once:
    columns: list[str] = _projected_columns(graph)
    positions: list[int] = [
        columns.index(output.column.name) for output in graph.outputs
    ]
    return [tuple(row[position] for position in positions) for row in root.result]


def simple_plan(graph: QueryGraph, store: ReadableStore, TA_id: int) -> Collect:
    """The right-deep plan of a query graph, joined in a fixed order without costs.

    The first relation of FROM is scanned and its rows probe one hash join after the other. Each step joins the first
    relation, in the order of the nodes, that has an edge to the relations joined so far: its filtered scan is the
    build side (the left child of :class:`SHJ`), the plan so far the probe side (the right child). So every hash table
    holds one filtered base relation, and no intermediate result is stored. The key of a join has one column pair per
    equality between the new relation and those joined so far, so a cycle in the graph becomes a key of several
    columns. A join predicate is a :class:`Filter` directly above the join that adds the second of its relations.

    The plan ends in a :class:`Project` on the output columns, each column once in the order it first occurs in the
    SELECT list, and a :class:`Collect`. If an output shows a column twice, the collected rows therefore have fewer
    values than the query has outputs: :func:`run_simple_plan` gives the rows of the query.

    :param graph: A query graph of :meth:`QueryGraph.of_query`.
    :param store: The store holding the tables of the graph.
    :param TA_id: The id of the open transaction that the scans read in.
    :return: The root of the plan, not yet opened.
    :raises ValueError: If the graph has no relations or no outputs (a graph of numbered relations), or a relation
        has no edge to the others: a cross product is not supported, and a join predicate gives no key to hash on.
    """
    if not graph.nodes or not graph.outputs:
        raise ValueError(
            "a simple plan needs a query graph of a query, with relations and outputs"
        )

    # the first relation is the probe side of all joins:
    first: RelationNode = graph.nodes[0]
    plan: Operator = _filtered_scan(first, store, TA_id)
    joined: set[str] = {first.name}
    remaining: list[RelationNode] = list(graph.nodes[1:])

    # join the first remaining relation with an edge to those joined so far, until none remains:
    while remaining:
        node: RelationNode
        edges: tuple[JoinEdge, ...] = ()
        for node in remaining:
            edges = graph.edges_between(joined, {node.name})
            if edges:
                break
        else:
            raise ValueError(
                f"the relations {', '.join(n.name for n in remaining)} have no join edge to "
                f"{', '.join(sorted(joined))}: a cross product is not supported"
            )
        build_key, probe_key = _join_key(edges, node.name)
        plan = SHJ(_filtered_scan(node, store, TA_id), plan, build_key, probe_key)
        # the join predicates whose second relation this join adds, each in its own filter:
        for join_predicate in graph.predicates_between(joined, {node.name}):
            plan = Filter(plan, join_predicate.predicate)
        joined.add(node.name)
        remaining.remove(node)

    return Collect(Project(plan, _projected_columns(graph)))


def _filtered_scan(node: RelationNode, store: ReadableStore, TA_id: int) -> Operator:
    """The scan of a relation with one :class:`Filter` per filter of its node above it.

    :param node: The node of the relation.
    :param store: The store holding its table.
    :param TA_id: The id of the open transaction that the scan reads in.
    :return: The scan, or the topmost filter above it.
    """
    plan: Operator = TableScan(
        store, node.schema.namespace, node.schema.name, TA_id, relation=node.name
    )
    for predicate in node.filters:
        plan = Filter(plan, predicate)
    return plan


def _join_key(edges: tuple[JoinEdge, ...], new: str) -> tuple[list[str], list[str]]:
    """The build key and the probe key of the join that adds a relation.

    Either end of an edge can be the new relation, so each pair is split by relation name, not by position.

    :param edges: The edges between the new relation and those joined so far.
    :param new: The name of the new relation, the build side.
    :return: The column names of the new relation and, pair by pair, the equal columns of the others.
    """
    build_key: list[str] = []
    probe_key: list[str] = []
    for edge in edges:
        for left, right in edge.column_pairs:
            mine, other = (left, right) if left.relation == new else (right, left)
            build_key.append(mine.name)
            probe_key.append(other.name)
    return build_key, probe_key


def _projected_columns(graph: QueryGraph) -> list[str]:
    """The names of the output columns of a graph, each once, in the order they first occur in the SELECT list.

    :param graph: The query graph.
    :return: The names, e.g. ``["n.name", "o.id"]``.
    """
    return list(dict.fromkeys(output.column.name for output in graph.outputs))
