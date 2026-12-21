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

from collections.abc import Callable, Sequence
from typing import Any

from system.interfaces.query_processing.operators import Operator
from system.interfaces.query_processing.readable_store import ReadableStore
from system.query_optimization.query_graph import (
    DerivedTableNode,
    JoinEdge,
    JoinTree,
    Node,
    OutputColumn,
    QueryGraph,
    SetOperation,
)
from system.query_processing.expressions import (
    Add,
    AggregateCall,
    And,
    Column,
    Constant,
    Predicate,
    QualifiedColumn,
    Value,
)
from system.query_processing.compiled import run_compiled_plan
from system.query_processing.join_filters import BloomJoinFilter, InJoinFilter
from system.query_processing.operators import (
    SHJ,
    Aggregate,
    AntiJ,
    Collect,
    ExceptAll,
    Filter,
    FullOuterJ,
    GroupBy,
    IntersectAll,
    LeftOuterJ,
    Limit,
    Map,
    Project,
    SemiJ,
    Sort,
    SortKey,
    TableScan,
    UnionAll,
)
from system.query_processing.plan_json import query_body, query_document


def run_simple_plan(
    graph: QueryGraph,
    store: ReadableStore,
    TA_id: int,
    *,
    semi_join_reduction: bool = False,
    compiled: bool = False,
) -> list[tuple[Any, ...]]:
    """Runs the simple plan of a query graph and returns the rows of the query.

    This is the entry point to run a query graph. Read the graph and run the plan in the same open transaction, so
    the catalog and the rows come from one snapshot. The scalar subqueries run first, each by its own simple plan,
    and their values become constants of the graph, see :func:`with_subquery_values`. The rows come in the order of
    ORDER BY, rows with equal sort keys in no particular order; without ORDER BY in no particular order at all.

    :param graph: A query graph of :meth:`QueryGraph.of_query`, e.g. of :func:`sql_to_query_graph`.
    :param store: The store holding the tables of the graph.
    :param TA_id: The id of the open transaction that the plan reads in.
    :param semi_join_reduction: Whether the plans of the query and of its subqueries reduce the relations of acyclic
        queries by Bloom filters of their hash joins, see :func:`simple_plan`.
    :param compiled: Whether the plans of the query and of its subqueries run compiled into Python code, see
        :func:`~system.query_processing.compiled.run_compiled_plan`, instead of interpreted.
    :return: One tuple per row of the result, with one value per output of the graph, in SELECT order; an output
        that shows the same column as an earlier one repeats its value.
    :raises ValueError: As :func:`simple_plan` and :func:`with_subquery_values`.
    """
    graph = with_subquery_values(
        graph,
        lambda subquery: run_simple_plan(
            subquery,
            store,
            TA_id,
            semi_join_reduction=semi_join_reduction,
            compiled=compiled,
        ),
    )
    root: Collect = simple_plan(
        graph, store, TA_id, semi_join_reduction=semi_join_reduction
    )
    rows: list[tuple[Any, ...]]
    if compiled:
        rows = run_compiled_plan(root, store, TA_id)
    else:
        root.interpret_open()
        root.interpret_close()
        rows = root.result
    positions: list[int] = _output_positions(graph)
    return [tuple(row[position] for position in positions) for row in rows]


def query_to_json(
    graph: QueryGraph, store: ReadableStore, TA_id: int
) -> dict[str, Any]:
    """The query document of a query graph: its simple plan, the plans of its scalar subqueries and the positions of
    its outputs, see :mod:`~system.query_processing.plan_json`.

    The subqueries do not run: the plan refers to subquery ``n`` by a ``ScalarSubquery`` placeholder, which
    :func:`~system.query_processing.plan_json.run_query_json` replaces by the value of the subquery before the plan
    runs. Planning never looks at the values of subqueries, so the plan has the shape it has after
    :func:`with_subquery_values`. The document gives the rows of :func:`run_simple_plan`, in the same order.

    :param graph: A query graph of :meth:`QueryGraph.of_query`, e.g. of :func:`sql_to_query_graph`.
    :param store: The store holding the tables of the graph; the plan is built, not run.
    :param TA_id: The id of the open transaction that the scans would read in.
    :return: The document, ``{"format": "explaindb-plan", "version": 1, "query": {...}}``.
    :raises ValueError: As :func:`simple_plan` and :func:`~system.query_processing.plan_json.plan_to_json`, e.g. for
        a scalar subquery in the argument of an aggregate.
    """
    return query_document(_query_body(graph, store, TA_id))


def _query_body(graph: QueryGraph, store: ReadableStore, TA_id: int) -> dict[str, Any]:
    """The body of a query document for a query graph and, in it, for each of its scalar subqueries.

    :param graph: The query graph.
    :param store: The store holding its tables.
    :param TA_id: The id of the open transaction.
    :return: The body, see :func:`~system.query_processing.plan_json.query_body`.
    """
    subqueries: list[dict[str, Any]] = [
        _query_body(subquery, store, TA_id) for subquery in graph.subqueries
    ]
    plan: Collect = simple_plan(graph, store, TA_id, unbound_subqueries=True)
    return query_body(plan, _output_positions(graph), subqueries)


def _output_positions(graph: QueryGraph) -> list[int]:
    """The position of every output of a graph in the rows its plan collects, which hold each attribute once.

    :param graph: The query graph.
    :return: One position per output, in SELECT order; an output that shows the same column as an earlier one has
        its position.
    """
    columns: list[str] = _projected_columns(graph)
    return [columns.index(attribute_of(output)) for output in graph.outputs]


def with_subquery_values(
    graph: QueryGraph, run: Callable[[QueryGraph], list[tuple[Any, ...]]]
) -> QueryGraph:
    """Runs the scalar subqueries of a graph, also those of its derived tables at any depth, and gives the graph with
    their values as constants.

    A subquery reads no column of the outer query, so it runs once, before it, as DuckDB's result is the same for
    every row. As in DuckDB, a subquery without a row gives NULL, and one with more than one row is an error. The
    subqueries of the derived tables run first, each derived table's before those of the graph around it.

    :param graph: The query graph.
    :param run: Runs a graph and gives its rows, e.g. interpreted (:func:`run_simple_plan`) or compiled; it runs each
        subquery, which may have subqueries of its own.
    :return: The graph of :meth:`QueryGraph.bind_subqueries`, whose derived tables are bound, too; the graph itself if
        it has no subquery.
    :raises ValueError: If a subquery gives more than one row.
    """
    if any(derived.subqueries for derived in graph.derived_graphs()):
        graph = graph.with_derived_queries(
            lambda derived: with_subquery_values(derived, run)
        )
    if not graph.subqueries:
        return graph
    values: list[Any] = []
    for number, subquery in enumerate(graph.subqueries, start=1):
        rows: list[tuple[Any, ...]] = run(subquery)
        if len(rows) > 1:
            raise ValueError(
                f"More than one row returned by subquery {number}, used as an expression - scalar subqueries can "
                "only return a single row"
            )
        values.append(rows[0][0] if rows else None)
    return graph.bind_subqueries(values)


def simple_plan(
    graph: QueryGraph,
    store: ReadableStore,
    TA_id: int,
    *,
    unbound_subqueries: bool = False,
    semi_join_reduction: bool = False,
) -> Collect:
    """The right-deep plan of a query graph, joined in a fixed order without costs.

    The first relation of FROM that waits for no other relation (that is no right end of an outer edge) is scanned and
    its rows probe one hash join after the other. Each step joins the first
    relation, in the order of the nodes, that has an edge to the relations joined so far: its filtered scan is the
    build side (the left child of :class:`SHJ`), the plan so far the probe side (the right child). So every hash table
    holds one filtered base relation, and no intermediate result is stored. The key of a join has one column pair per
    equality between the new relation and those joined so far, so a cycle in the graph becomes a key of several
    columns. A join predicate is a :class:`Filter` directly above the join that adds the second of its relations.

    A relation of a LEFT JOIN (see :attr:`QueryGraph.nullable_relations`) is joined only once all left ends of its
    outer edges are joined, by a :class:`LeftOuterJ` with the plan so far as its left (probe) child and its filtered
    scan as its right (build) child: a row of the plan so far without a match is kept, with ``None`` for the columns of
    the relation. Its filters, the conjuncts of its ON condition that read only it, sit above its scan, below the join.
    ``a RIGHT JOIN r`` is ``r LEFT JOIN a`` (an outer edge ``r - a``), so ``a`` waits for ``r`` and the plan starts with
    ``r`` if ``a`` is the first relation of FROM.

    The right table ``r`` of ``a FULL JOIN r`` is joined directly after ``a``, the first relation, by a
    :class:`FullOuterJ` with the plan so far as its left (probe) child and the filtered scan of ``r`` as its right
    (build) child: rows of either side without a match are kept, with ``None`` for the columns of the other side.

    A condition of WHERE over a nullable relation (see :attr:`QueryGraph.post_join_filters`), e.g. ``o.id IS NULL``
    after ``c LEFT JOIN o``, is a :class:`Filter` above the last join, where the columns of the relation hold ``None``
    for the rows padded by its outer join; there is one filter per condition, below the grouping.

    A semi or anti edge (``a SEMI JOIN b ON …``) is a :class:`SemiJ` or :class:`AntiJ` directly above the filtered scan
    of its relation ``a``, with the filtered scan of the joined relation ``b`` as build side and the residuals of the
    edge (e.g. ``a.x <> b.y``) as its residual; ``a`` then enters the hash joins with its reduced rows. Its ON reads only ``a`` and ``b``, so the filters and joins above it give the
    same rows as if it were the last step. Joined relations take no part in the join order.

    A query that groups its rows (see :attr:`QueryGraph.is_aggregated`) gets, above the joins: a :class:`Map` that
    computes every aggregate argument that is no plain column, named by its text, e.g. ``o.total * 2`` (with a suffix
    such as ``#2`` if two different arguments are written alike, e.g. ``1.0`` and ``1e0``); a
    :class:`GroupBy` on the group keys with one :class:`Aggregate` per aggregate of the graph, each named by the text
    of its call, e.g. ``sum(o.total * 2)``; and one :class:`Filter` per conjunct of HAVING. A query with HAVING that
    does not group its rows gets one :class:`Filter` per conjunct of HAVING above the joins.

    An output that is neither a plain column nor an aggregate, e.g. ``o.total * 2 AS doubled`` or
    ``sum(o.total) / count(*) AS mean``, is computed by a :class:`Map` above the joins and the grouping, as a new
    column named after the output; a query without such outputs has no map. Names cannot clash: qualified columns
    have a dot, aggregates parentheses, output names neither. A ``SELECT DISTINCT`` (see :attr:`QueryGraph.distinct`)
    gets a :class:`GroupBy` above that map on the attributes of its outputs (see :func:`attribute_of`), each once,
    without aggregates, which keeps each different row once. A query with ORDER BY gets a :class:`Sort` above that
    map and that grouping, each key reading the attribute of its output (see :func:`attribute_of`), and a query with
    LIMIT a :class:`Limit` above the sort. The plan ends in a :class:`Project` on the attributes of the outputs, each
    once in the order it first occurs in the SELECT list, and a :class:`Collect`. If two outputs show the same column,
    the collected rows therefore have fewer values than the query has outputs: :func:`run_simple_plan` gives the rows
    of the query.

    A derived table is planned like a relation: the plan of its query (see :func:`_derived_scan`) takes the place of
    the scan. The query of a derived table may be a set operation (UNION, EXCEPT, INTERSECT), whose plan combines the
    plans of its SELECTs, see :func:`_set_operation_plan`.

    With ``semi_join_reduction``, the plan of an acyclic query (see :meth:`QueryGraph.join_tree`, rooted at the first
    relation) reduces its relations by semi-joins as in the first pass of Yannakakis' algorithm, with Bloom filters
    instead of exact semi-joins (see :func:`_join_filters`): the hash join of a relation ``x`` fills a
    :class:`~system.query_processing.join_filters.BloomJoinFilter` from the keys of its hash table, and a
    :class:`Filter` with an :class:`~system.query_processing.join_filters.InJoinFilter` above the filtered scan of
    its parent ``p`` in the join tree, below the semi and anti joins of ``p``, drops the rows of ``p`` without a
    partner in ``x``. The hash table of ``x`` is complete before ``p`` is scanned, as ``p`` lies in the probe side of
    the join of ``x``. The rows of the result stay the same; only fewer rows flow. The plans of derived tables and
    scalar subqueries are reduced in the same way, each on its own.

    :param graph: A query graph of :meth:`QueryGraph.of_query`.
    :param store: The store holding the tables of the graph.
    :param TA_id: The id of the open transaction that the scans read in.
    :param unbound_subqueries: Whether the graph may hold scalar subqueries whose values are not bound; the plan
        then holds their placeholders and cannot run by itself, see :func:`query_to_json`.
    :param semi_join_reduction: Whether to reduce the relations of an acyclic query by Bloom filters of its hash
        joins; off by default. Plan JSON cannot write a hash join with a Bloom filter, so :func:`query_to_json`
        plans without the reduction.
    :return: The root of the plan, not yet opened.
    :raises ValueError: If the graph has no relations or no outputs (a graph of numbered relations), every relation
        is the right end of an outer edge, the right end of a full outer edge would be joined to more than its left
        end, a relation has no edge to the others, also in the query of a derived table (a cross product is not
        supported, and a join predicate gives no key to hash on), or the graph has scalar subqueries, whose values
        must be bound first, see :func:`with_subquery_values`, unless ``unbound_subqueries`` is set; a derived table
        with scalar subqueries, at any depth, also then.
    """
    if not graph.nodes or not graph.outputs:
        raise ValueError(
            "a simple plan needs a query graph of a query, with relations and outputs"
        )
    if graph.subqueries and not unbound_subqueries:
        raise ValueError(
            "the scalar subqueries run before the plan of their query: bind their values first, see "
            "with_subquery_values"
        )
    # the plan of a derived table is part of this plan, whose placeholders are those of the graph's own subqueries:
    if any(derived.subqueries for derived in graph.derived_graphs()):
        raise ValueError(
            "the scalar subqueries of a derived table run before the plan of their query: bind their values first, "
            "see with_subquery_values; a query document cannot hold them yet"
        )
    return Collect(
        Project(
            _rows(graph, store, TA_id, semi_join_reduction), _projected_columns(graph)
        )
    )


def _rows(
    graph: QueryGraph, store: ReadableStore, TA_id: int, semi_join_reduction: bool
) -> Operator:
    """The plan of a query graph below its projection: joins, post-join filters, grouping, HAVING, computed outputs,
    DISTINCT, sort and limit.

    :param graph: A query graph of a query, with relations and outputs.
    :param store: The store holding the tables of the graph.
    :param TA_id: The id of the open transaction that the scans read in.
    :param semi_join_reduction: Whether to reduce the relations by Bloom filters, see :func:`simple_plan`.
    :return: The topmost operator, whose rows hold the attributes of all outputs (see :func:`attribute_of`).
    :raises ValueError: If a relation has no edge to the others or the outer joins cannot be ordered, see
        :func:`simple_plan`.
    """
    # the joined relations of semi and anti edges are build sides of their edges only:
    remaining: list[Node] = [
        node for node in graph.nodes if node.name not in graph.joined_relations
    ]
    # the first relation that is no right end of an outer edge, e.g. r of `a RIGHT JOIN r`, is the probe side of all
    # joins:
    first: Node | None = next(
        (node for node in remaining if not _outer_partners(graph, node.name)), None
    )
    if first is None:
        raise ValueError(
            "every relation is the right end of an outer edge: no relation to start with"
        )
    remaining.remove(first)
    order: list[tuple[Node, tuple[JoinEdge, ...]]] = _join_order(
        graph, {first.name}, remaining
    )
    # the checks above the scan of each relation and the slot that the join of each relation fills:
    checks: dict[str, list[InJoinFilter]] = {}
    slots: dict[str, BloomJoinFilter] = {}
    if semi_join_reduction:
        checks, slots = _join_filters(graph, first, order)

    plan: Operator = _filtered_scan(
        first, graph, store, TA_id, semi_join_reduction, checks.get(first.name, [])
    )
    joined: set[str] = {first.name}
    for node, edges in order:
        build_key, probe_key = _join_key(edges, node.name)
        full: JoinEdge | None = next((edge for edge in edges if edge.full_outer), None)
        if full is not None:
            # (x ⋈ a) FULL JOIN r is not x ⋈ (a FULL JOIN r), so a must be all that is joined so far:
            if len(edges) != 1 or joined != {full.left}:
                raise ValueError(
                    f"the FULL OUTER JOIN of {node.name} must join it to {full.left} alone, not to "
                    f"{', '.join(sorted(joined))}"
                )
            plan = FullOuterJ(
                plan,
                _filtered_scan(node, graph, store, TA_id, semi_join_reduction),
                probe_key,
                build_key,
                _columns_of(graph.node(full.left)),
                _columns_of(node),
            )
        elif node.name in graph.nullable_relations:
            plan = LeftOuterJ(
                plan,
                _filtered_scan(node, graph, store, TA_id, semi_join_reduction),
                probe_key,
                build_key,
                _columns_of(node),
            )
        else:
            plan = SHJ(
                _filtered_scan(
                    node,
                    graph,
                    store,
                    TA_id,
                    semi_join_reduction,
                    checks.get(node.name, []),
                ),
                plan,
                build_key,
                probe_key,
                slots.get(node.name),
            )
        # the join predicates whose second relation this join adds, each in its own filter:
        for join_predicate in graph.predicates_between(joined, {node.name}):
            plan = Filter(plan, join_predicate.predicate)
        joined.add(node.name)

    # the conditions of WHERE over a nullable relation, each in its own filter above the last join, so that it sees
    # the rows that the outer joins pad with None; below the outer join of its relation it would see them unpadded:
    for condition in graph.post_join_filters:
        plan = Filter(plan, condition)

    if graph.is_aggregated:
        plan = _grouped(plan, graph)
    else:
        # HAVING without grouping filters the rows one by one, as in DuckDB:
        for conjunct in graph.having:
            plan = Filter(plan, conjunct)

    # the outputs that are neither a plain column nor an aggregate, computed under their names; a qualified name has a
    # dot, an aggregate parentheses, an output name neither, so the new columns cannot clash with the others:
    computations: dict[str, Value] = {
        output.name: output.value
        for output in graph.outputs
        if not isinstance(output.value, (QualifiedColumn, AggregateCall))
    }
    if computations:
        plan = Map(plan, computations)

    # SELECT DISTINCT: a grouping by the attribute of every output, without aggregates, keeps each different row once:
    if graph.distinct:
        plan = GroupBy(plan, _projected_columns(graph), [])

    # ORDER BY and LIMIT below the projection, where every output is an attribute:
    if graph.order_by:
        attributes: dict[str, str] = {
            output.name: attribute_of(output) for output in graph.outputs
        }
        plan = Sort(
            plan,
            [
                SortKey(attributes[key.attribute], key.descending)
                for key in graph.order_by
            ],
        )
    if graph.limit is not None:
        plan = Limit(plan, graph.limit)
    return plan


def _join_order(
    graph: QueryGraph, joined: set[str], remaining: list[Node]
) -> list[tuple[Node, tuple[JoinEdge, ...]]]:
    """The order in which the simple plan joins the relations after the first one, with the edges of each join.

    Each step takes the first remaining relation, in the order of the nodes, that has an edge to the relations joined
    so far; a relation of a LEFT JOIN waits for all relations its ON condition reads.

    :param graph: The query graph.
    :param joined: The names of the relations joined so far: the first relation.
    :param remaining: The other relations, except the joined relations of semi and anti edges, in the order of the
        nodes.
    :return: The relations in join order, each with its edges to the relations joined before it.
    :raises ValueError: If a relation cannot be joined, as it has no edge to the others (a cross product).
    """
    joined = set(joined)
    remaining = list(remaining)
    order: list[tuple[Node, tuple[JoinEdge, ...]]] = []
    while remaining:
        node: Node
        edges: tuple[JoinEdge, ...] = ()
        for node in remaining:
            edges = graph.edges_between(joined, {node.name})
            if edges and _outer_partners(graph, node.name) <= joined:
                break
        else:
            raise ValueError(
                f"the relations {', '.join(n.name for n in remaining)} have no join edge to "
                f"{', '.join(sorted(joined))}: a cross product is not supported"
            )
        order.append((node, edges))
        joined.add(node.name)
        remaining.remove(node)
    return order


def _join_filters(
    graph: QueryGraph, first: Node, order: list[tuple[Node, tuple[JoinEdge, ...]]]
) -> tuple[dict[str, list[InJoinFilter]], dict[str, BloomJoinFilter]]:
    """The Bloom filters of the semi-join reduction: which hash join fills one, and which scan checks it.

    In the join tree of an acyclic query rooted at the first relation (see :meth:`QueryGraph.join_tree`), the join
    order of the simple plan is top-down: each relation ``x`` after the first is joined by the one edge to its parent
    ``p``, which is joined before it and so lies in the probe side of the join of ``x``. The hash join of ``x`` fills
    a filter from the keys of its hash table, and ``p`` checks its columns of the edge, the probe key of that join,
    above its filtered scan. A row of ``p`` without a partner in ``x`` cannot be in the result of the inner join, and
    every operator between the check and the join treats each row on its own and keeps the key, so the result stays
    the same. The relations are visited bottom-up, so the hash table of ``x`` is already reduced by the filters of
    its own children, and the reduction travels up to the root.

    A filter is placed only where it may drop rows and the scan does not drop them anyway:

    - not to or from a nullable relation (see :attr:`QueryGraph.nullable_relations`): dropping a row of the nullable
      side of a LEFT JOIN would turn the rows it matches into rows padded with ``None``, and the relation of a LEFT
      JOIN is built by a :class:`LeftOuterJ`, which fills no filter. An outer edge always has a nullable end, so only
      inner edges carry filters. A check may stand on the preserved side, below a :class:`LeftOuterJ`, which treats
      each of its rows on its own; not in a query with a FULL JOIN, which keeps unmatched rows of both sides;
    - only from a *reduced* relation ``x``: one with filters of its own, semi or anti joins, a check of a filter of
      its own children, or a derived table. The hash table of a relation that is not reduced, e.g. a whole table at
      the end of a foreign key, holds about every key, and a check (about a microsecond in Python) would cost more
      than it drops;
    - not from the first join to the first relation, unless that relation has semi or anti joins: its rows probe that
      join right after the check, and a lookup in the hash table drops them as well, and faster.

    Semi and anti edges get no filter: a :class:`SemiJ` already is the exact semi-join at the same place, and an
    anti-join may not drop a row whose key is only maybe present.

    :param graph: The query graph.
    :param first: The first relation, the root of the join tree, whose rows probe all joins.
    :param order: The other relations in join order, with their edges, see :func:`_join_order`.
    :return: The checks above the filtered scan of each relation, in join order of their joins, and the slot that
        the hash join of each relation fills; both empty if the query is cyclic.
    """
    tree: JoinTree | None = graph.join_tree(first.name)
    checks: dict[str, list[InJoinFilter]] = {}
    slots: dict[str, BloomJoinFilter] = {}
    # a FULL JOIN keeps the rows of its right input that lose their partner, so no check may stand below it. Today it
    # joins only the first relation, and both of its ends are nullable, so no check could; this keeps it so:
    if tree is None or any(edge.full_outer for edge in graph.edges):
        return checks, slots
    nullable: frozenset[str] = graph.nullable_relations
    # bottom-up: the children of a relation come after it in the join order:
    for position in reversed(range(len(order))):
        node, edges = order[position]
        parent: str = tree.parent[node.name]
        # in a tree, the relation is joined only to its parent:
        assert all(parent in (edge.left, edge.right) for edge in edges)
        # a nullable relation is joined by a LeftOuterJ, which fills no filter; the parent of an inner edge is never
        # nullable, as the graph has no inner edge to a nullable relation, which this guards:
        if node.name in nullable or parent in nullable:
            continue
        reduced: bool = (
            isinstance(node, DerivedTableNode)
            or bool(node.filters)
            or bool(graph.semi_joins_of(node.name))
            or node.name in checks
        )
        if not reduced:
            continue
        if position == 0 and not graph.semi_joins_of(first.name):
            continue
        _, probe_key = _join_key(edges, node.name)
        slot: BloomJoinFilter = BloomJoinFilter(node.name)
        slots[node.name] = slot
        # the checks of the parent in join order of their joins, as the relations are visited backwards:
        checks.setdefault(parent, []).insert(0, InJoinFilter(slot, probe_key))
    return checks, slots


def _grouped(plan: Operator, graph: QueryGraph) -> Operator:
    """The grouping of a query above its joins: the map of the aggregate arguments, the grouping and HAVING.

    :param plan: The plan of the joins.
    :param graph: The query graph, which groups its rows.
    :return: The grouping, or the topmost filter of HAVING above it.
    """
    # the columns of the arguments: a plain column is read as it is, any other argument computed once. An argument is
    # known by its text and its value: 1.0 and 1.00 are equal Decimals of different scales, 1.0 and 1e0 (a float) are
    # written alike:
    columns: dict[tuple[str, Value], str] = {}
    for call in graph.aggregates:
        if call.argument is None or _key(call.argument) in columns:
            continue
        if isinstance(call.argument, QualifiedColumn):
            columns[_key(call.argument)] = call.argument.name
        else:
            columns[_key(call.argument)] = _argument_name(
                call.argument, set(columns.values())
            )
    arguments: dict[str, Value] = {
        name: argument
        for (_, argument), name in columns.items()
        if not isinstance(argument, QualifiedColumn)
    }
    if arguments:
        plan = Map(plan, arguments)

    # one aggregate per call, reading its argument's column and named by the call's text:
    aggregates: list[Aggregate] = [
        Aggregate(
            call.function,
            None if call.argument is None else columns[_key(call.argument)],
            str(call),
            call.distinct,
        )
        for call in graph.aggregates
    ]
    plan = GroupBy(plan, [key.name for key in graph.group_by], aggregates)
    for conjunct in graph.having:
        plan = Filter(plan, conjunct)
    return plan


def _key(argument: Value) -> tuple[str, Value]:
    """The key of an aggregate's argument: its text and itself, so arguments that differ in either get two columns.

    :param argument: The argument, e.g. ``Constant(Decimal('1.0'))``.
    :return: The key, e.g. ``('1.0', Constant(Decimal('1.0')))``.
    """
    return (str(argument), argument)


def _argument_name(argument: Value, taken: set[str]) -> str:
    """The name of the column under which the map below the grouping computes an argument that is no plain column.

    :param argument: The argument, e.g. ``o.total * 2``.
    :param taken: The names given so far.
    :return: The text of the argument, e.g. ``o.total * 2``; if a different argument already has that name, e.g.
        ``1.0`` (a ``Decimal``) and ``1e0`` (a ``float``, written ``1.0`` too), the text with the first free suffix
        ``#2``, ``#3``, …, e.g. ``1.0#2``.
    """
    text: str = str(argument)
    name: str = text
    suffix: int = 2
    while name in taken:
        name = f"{text}#{suffix}"
        suffix += 1
    return name


def _outer_partners(graph: QueryGraph, name: str) -> set[str]:
    """The relations that the ON condition of a relation of an outer join reads, which must be joined before it.

    :param graph: The query graph.
    :param name: The name of a relation.
    :return: The left ends of the outer edges whose right end is the relation: the kept tables of a LEFT or RIGHT
        JOIN, the left table of a FULL JOIN; empty if no outer edge ends at the relation.
    """
    return {edge.left for edge in graph.edges if edge.is_outer and edge.right == name}


def _columns_of(node: Node) -> list[str]:
    """The qualified names of the columns of a relation, which an outer join pads with ``None``.

    :param node: The node of a table or of a derived table.
    :return: E.g. ``['o.id', 'o.customer_id', …]``, in the order of the schema or of the derived table.
    """
    names: list[str] = (
        list(node.columns)
        if isinstance(node, DerivedTableNode)
        else [column.name for column in node.schema.columns]
    )
    return [QualifiedColumn(node.name, column).name for column in names]


def _filtered_scan(
    node: Node,
    graph: QueryGraph,
    store: ReadableStore,
    TA_id: int,
    semi_join_reduction: bool,
    checks: Sequence[InJoinFilter] = (),
) -> Operator:
    """The scan of a relation, or the plan of a derived table, with one :class:`Filter` per filter of its node above it,
    then one per check of a Bloom filter of the semi-join reduction, then its semi and anti joins.

    Each semi or anti edge of the relation (see :meth:`QueryGraph.semi_joins_of`), in the order of the graph, becomes a
    :class:`SemiJ` or :class:`AntiJ` whose probe side is the plan so far and whose build side is the filtered scan of
    the joined relation, with its own semi and anti joins; the residuals of the edge are its residual.

    :param node: The node of the relation.
    :param graph: The query graph, for the semi and anti edges and the joined relations.
    :param store: The store holding its table.
    :param TA_id: The id of the open transaction that the scan reads in.
    :param semi_join_reduction: Whether the plans of derived tables reduce their relations, see :func:`simple_plan`.
    :param checks: The checks of Bloom filters of hash joins on the rows of the relation, see :func:`_join_filters`.
    :return: The scan or the plan of the derived table, or the topmost filter, semi-join or anti-join above it.
    :raises ValueError: If the query of a derived table needs a cross product, see :func:`simple_plan`.
    """
    plan: Operator = (
        _derived_scan(node, store, TA_id, semi_join_reduction)
        if isinstance(node, DerivedTableNode)
        else TableScan(
            store, node.schema.namespace, node.schema.name, TA_id, relation=node.name
        )
    )
    for predicate in node.filters:
        plan = Filter(plan, predicate)
    # below the semi and anti joins, so that fewer rows probe them; each row is kept or dropped on its own there:
    for check in checks:
        plan = Filter(plan, check)
    for edge in graph.semi_joins_of(node.name):
        # the pairs are (column of the relation, column of the joined relation):
        keep_key: list[str] = [left.name for left, _ in edge.column_pairs]
        joined_key: list[str] = [right.name for _, right in edge.column_pairs]
        joined: Operator = _filtered_scan(
            graph.node(edge.right), graph, store, TA_id, semi_join_reduction
        )
        semi_or_anti: type[SemiJ] | type[AntiJ] = (
            SemiJ if edge.kind == "semi" else AntiJ
        )
        # the residuals of the edge as one predicate, None without any:
        residual: Predicate | None = (
            None
            if not edge.residuals
            else edge.residuals[0] if len(edge.residuals) == 1 else And(*edge.residuals)
        )
        plan = semi_or_anti(plan, joined, keep_key, joined_key, residual)
    return plan


def _derived_scan(
    node: DerivedTableNode,
    store: ReadableStore,
    TA_id: int,
    semi_join_reduction: bool,
) -> Operator:
    """The plan of a derived table, whose rows hold its columns under qualified names, as the rows of a table scan do.

    The plan of its query (without the projection) is followed by a :class:`Map` that copies the attribute of every
    output into the qualified name of its column, e.g. ``shipping.supp_nation = n1.n_name`` or ``shipping.volume =
    volume``, and a :class:`Project` on these names. Relation names are unique in the whole query, so the new names
    cannot clash with the attributes of the inner plan.

    A set operation as the query gives these names to the columns of each of its SELECTs, see
    :func:`_set_operation_plan`.

    :param node: The node of the derived table.
    :param store: The store holding the tables of its query.
    :param TA_id: The id of the open transaction that the scans read in.
    :param semi_join_reduction: Whether the plan of its query reduces its relations, see :func:`simple_plan`.
    :return: The projection, or the topmost operator of the set operation.
    :raises ValueError: If the query needs a cross product, see :func:`simple_plan`.
    """
    columns: list[str] = [
        QualifiedColumn(node.name, column).name for column in node.columns
    ]
    return _set_operation_plan(node.query, columns, store, TA_id, semi_join_reduction)


def _set_operation_plan(
    query: QueryGraph | SetOperation,
    columns: list[str],
    store: ReadableStore,
    TA_id: int,
    semi_join_reduction: bool,
    zeros: tuple[Any, ...] = (),
) -> Operator:
    """The plan of a query or of a set operation whose rows hold given column names.

    A query is the plan of its graph (without the projection), followed by a :class:`Map` that copies the attribute of
    every output into the column of its position, maybe converted by adding a zero (see
    :attr:`SetOperation.left_zeros`), e.g. ``t.total = o.id + 0.00``, and a :class:`Project` on the columns. A set
    operation combines the plans of its two sides, whose rows then have the same columns, each side converted to the
    types of the columns:

    - ``UNION ALL`` is a :class:`UnionAll`, which pushes the rows of both sides; ``UNION`` a :class:`GroupBy` on all
      columns without aggregates above it, which keeps each different row once;
    - ``EXCEPT ALL`` and ``INTERSECT ALL`` are an :class:`ExceptAll` and an :class:`IntersectAll`, which count the rows
      of the right side and let each row of the left side take one count; ``EXCEPT`` and ``INTERSECT`` the same over
      a :class:`GroupBy` on the left side, so each different left row is kept once, if the right side has no equal
      row or if it has one.

    :param query: The graph of a query or a set operation.
    :param columns: The names of the columns, one per output, e.g. qualified names of a derived table such as
        ``t.total``; no attribute of the plans of the queries has such a name.
    :param store: The store holding the tables of the queries.
    :param TA_id: The id of the open transaction that the scans read in.
    :param semi_join_reduction: Whether the plan of each query reduces its relations, see :func:`simple_plan`.
    :param zeros: The zero added to each column to convert it, None for a column that is not converted; empty if no
        column is.
    :return: The topmost operator.
    :raises ValueError: If a query needs a cross product, see :func:`simple_plan`.
    """
    converts: list[Any] = list(zeros) or [None] * len(columns)
    if isinstance(query, QueryGraph):
        names: dict[str, Value] = {
            column: _plus(Column(attribute_of(output)), zero)
            for column, output, zero in zip(
                columns, query.outputs, converts, strict=True
            )
        }
        plan: Operator = Map(_rows(query, store, TA_id, semi_join_reduction), names)
        return Project(plan, columns)
    if any(zero is not None for zero in converts):
        # the rows of the set operation under names of their own, e.g. t.total#, then converted:
        unconverted: list[str] = [f"{column}#" for column in columns]
        inner: Operator = _set_operation_plan(
            query, unconverted, store, TA_id, semi_join_reduction
        )
        conversions: dict[str, Value] = {
            column: _plus(Column(name), zero)
            for column, name, zero in zip(columns, unconverted, converts, strict=True)
        }
        return Project(Map(inner, conversions), columns)
    left: Operator = _set_operation_plan(
        query.left, columns, store, TA_id, semi_join_reduction, query.left_zeros
    )
    right: Operator = _set_operation_plan(
        query.right, columns, store, TA_id, semi_join_reduction, query.right_zeros
    )
    if query.operator == "union":
        union: Operator = UnionAll(left, right)
        return union if query.all else GroupBy(union, columns, [])
    if not query.all:
        left = GroupBy(left, columns, [])
    if query.operator == "except":
        return ExceptAll(left, right, columns)
    return IntersectAll(left, right, columns)


def _plus(value: Value, zero: Any) -> Value:
    """A value converted to another type by adding a zero of that type.

    :param value: The value.
    :param zero: The zero, e.g. ``Decimal("0.00")`` or ``0.0``; None for no conversion.
    :return: ``Add(value, Constant(zero))``, or the value itself for None.
    """
    return value if zero is None else Add(value, Constant(zero))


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


def attribute_of(output: OutputColumn) -> str:
    """The attribute of the plan that holds the values of an output.

    :param output: An output of a query graph.
    :return: The qualified name of a plain column, e.g. ``n.name``; for an aggregate the text of its call, e.g.
        ``sum(o.total)``; for another computed output its name, e.g. ``doubled``.
    """
    if isinstance(output.value, QualifiedColumn):
        return output.value.name
    if isinstance(output.value, AggregateCall):
        return str(output.value)
    return output.name


def _projected_columns(graph: QueryGraph) -> list[str]:
    """The attributes of the outputs of a graph, each once, in the order they first occur in the SELECT list.

    :param graph: The query graph.
    :return: The attributes, e.g. ``["n.name", "o.id", "doubled"]``.
    """
    return list(dict.fromkeys(attribute_of(output) for output in graph.outputs))
