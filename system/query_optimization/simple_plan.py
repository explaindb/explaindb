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

from collections.abc import Callable
from typing import Any

from system.interfaces.query_processing.operators import Operator
from system.interfaces.query_processing.readable_store import ReadableStore
from system.query_optimization.query_graph import (
    DerivedTableNode,
    JoinEdge,
    Node,
    OutputColumn,
    QueryGraph,
)
from system.query_processing.expressions import (
    AggregateCall,
    And,
    Column,
    Predicate,
    QualifiedColumn,
    Value,
)
from system.query_processing.operators import (
    SHJ,
    Aggregate,
    AntiJ,
    Collect,
    Filter,
    FullOuterJ,
    GroupBy,
    LeftOuterJ,
    Limit,
    Map,
    Project,
    SemiJ,
    Sort,
    SortKey,
    TableScan,
)
from system.query_processing.plan_json import query_body, query_document


def run_simple_plan(
    graph: QueryGraph, store: ReadableStore, TA_id: int
) -> list[tuple[Any, ...]]:
    """Runs the simple plan of a query graph and returns the rows of the query.

    This is the entry point to run a query graph. Read the graph and run the plan in the same open transaction, so
    the catalog and the rows come from one snapshot. The scalar subqueries run first, each by its own simple plan,
    and their values become constants of the graph, see :func:`with_subquery_values`. The rows come in the order of
    ORDER BY, rows with equal sort keys in no particular order; without ORDER BY in no particular order at all.

    :param graph: A query graph of :meth:`QueryGraph.of_query`, e.g. of :func:`sql_to_query_graph`.
    :param store: The store holding the tables of the graph.
    :param TA_id: The id of the open transaction that the plan reads in.
    :return: One tuple per row of the result, with one value per output of the graph, in SELECT order; an output
        that shows the same column as an earlier one repeats its value.
    :raises ValueError: As :func:`simple_plan` and :func:`with_subquery_values`.
    """
    graph = with_subquery_values(
        graph, lambda subquery: run_simple_plan(subquery, store, TA_id)
    )
    root: Collect = simple_plan(graph, store, TA_id)
    root.interpret_open()
    root.interpret_close()
    positions: list[int] = _output_positions(graph)
    return [tuple(row[position] for position in positions) for row in root.result]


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
    """Runs the scalar subqueries of a graph and gives the graph with their values as constants.

    A subquery reads no column of the outer query, so it runs once, before it, as DuckDB's result is the same for
    every row. As in DuckDB, a subquery without a row gives NULL, and one with more than one row is an error.

    :param graph: The query graph.
    :param run: Runs a graph and gives its rows, e.g. interpreted (:func:`run_simple_plan`) or compiled; it runs each
        subquery, which may have subqueries of its own.
    :return: The graph of :meth:`QueryGraph.bind_subqueries`; the graph itself if it has no subquery.
    :raises ValueError: If a subquery gives more than one row.
    """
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
    have a dot, aggregates parentheses, output names neither. A query with ORDER BY gets a :class:`Sort` above that
    map, each key reading the attribute of its output (see :func:`attribute_of`), and a query with LIMIT a
    :class:`Limit` above the sort. The plan ends in a
    :class:`Project` on the attributes of the outputs (see :func:`attribute_of`), each once in the order it first
    occurs in the SELECT list, and a :class:`Collect`. If two outputs show the same column, the collected rows therefore
    have fewer values than the query has outputs: :func:`run_simple_plan` gives the rows of the query.

    A derived table is planned like a relation: the plan of its query (see :func:`_derived_scan`) takes the place of
    the scan.

    :param graph: A query graph of :meth:`QueryGraph.of_query`.
    :param store: The store holding the tables of the graph.
    :param TA_id: The id of the open transaction that the scans read in.
    :param unbound_subqueries: Whether the graph may hold scalar subqueries whose values are not bound; the plan
        then holds their placeholders and cannot run by itself, see :func:`query_to_json`.
    :return: The root of the plan, not yet opened.
    :raises ValueError: If the graph has no relations or no outputs (a graph of numbered relations), every relation
        is the right end of an outer edge, the right end of a full outer edge would be joined to more than its left
        end, a relation has no edge to the others, also in the query of a derived table (a cross product is not
        supported, and a join predicate gives no key to hash on), or the graph has scalar subqueries, whose values
        must be bound first, see :func:`with_subquery_values`, unless ``unbound_subqueries`` is set.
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
    return Collect(Project(_rows(graph, store, TA_id), _projected_columns(graph)))


def _rows(graph: QueryGraph, store: ReadableStore, TA_id: int) -> Operator:
    """The plan of a query graph below its projection: joins, grouping, HAVING, computed outputs, sort and limit.

    :param graph: A query graph of a query, with relations and outputs.
    :param store: The store holding the tables of the graph.
    :param TA_id: The id of the open transaction that the scans read in.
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
    plan: Operator = _filtered_scan(first, graph, store, TA_id)
    joined: set[str] = {first.name}
    remaining.remove(first)

    # join the first remaining relation with an edge to those joined so far, until none remains; a relation of a
    # LEFT JOIN waits for all relations its ON condition reads:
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
                _filtered_scan(node, graph, store, TA_id),
                probe_key,
                build_key,
                _columns_of(graph.node(full.left)),
                _columns_of(node),
            )
        elif node.name in graph.nullable_relations:
            plan = LeftOuterJ(
                plan,
                _filtered_scan(node, graph, store, TA_id),
                probe_key,
                build_key,
                _columns_of(node),
            )
        else:
            plan = SHJ(
                _filtered_scan(node, graph, store, TA_id), plan, build_key, probe_key
            )
        # the join predicates whose second relation this join adds, each in its own filter:
        for join_predicate in graph.predicates_between(joined, {node.name}):
            plan = Filter(plan, join_predicate.predicate)
        joined.add(node.name)
        remaining.remove(node)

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
    node: Node, graph: QueryGraph, store: ReadableStore, TA_id: int
) -> Operator:
    """The scan of a relation, or the plan of a derived table, with one :class:`Filter` per filter of its node above it,
    then its semi and anti joins.

    Each semi or anti edge of the relation (see :meth:`QueryGraph.semi_joins_of`), in the order of the graph, becomes a
    :class:`SemiJ` or :class:`AntiJ` whose probe side is the plan so far and whose build side is the filtered scan of
    the joined relation, with its own semi and anti joins; the residuals of the edge are its residual.

    :param node: The node of the relation.
    :param graph: The query graph, for the semi and anti edges and the joined relations.
    :param store: The store holding its table.
    :param TA_id: The id of the open transaction that the scan reads in.
    :return: The scan or the plan of the derived table, or the topmost filter, semi-join or anti-join above it.
    :raises ValueError: If the query of a derived table needs a cross product, see :func:`simple_plan`.
    """
    plan: Operator = (
        _derived_scan(node, store, TA_id)
        if isinstance(node, DerivedTableNode)
        else TableScan(
            store, node.schema.namespace, node.schema.name, TA_id, relation=node.name
        )
    )
    for predicate in node.filters:
        plan = Filter(plan, predicate)
    for edge in graph.semi_joins_of(node.name):
        # the pairs are (column of the relation, column of the joined relation):
        keep_key: list[str] = [left.name for left, _ in edge.column_pairs]
        joined_key: list[str] = [right.name for _, right in edge.column_pairs]
        joined: Operator = _filtered_scan(graph.node(edge.right), graph, store, TA_id)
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


def _derived_scan(node: DerivedTableNode, store: ReadableStore, TA_id: int) -> Operator:
    """The plan of a derived table, whose rows hold its columns under qualified names, as the rows of a table scan do.

    The plan of its query (without the projection) is followed by a :class:`Map` that copies the attribute of every
    output into the qualified name of its column, e.g. ``shipping.supp_nation = n1.n_name`` or ``shipping.volume =
    volume``, and a :class:`Project` on these names. Relation names are unique in the whole query, so the new names
    cannot clash with the attributes of the inner plan.

    :param node: The node of the derived table.
    :param store: The store holding the tables of its query.
    :param TA_id: The id of the open transaction that the scans read in.
    :return: The projection.
    :raises ValueError: If the query needs a cross product, see :func:`simple_plan`.
    """
    names: dict[str, Value] = {
        QualifiedColumn(node.name, column).name: Column(attribute_of(output))
        for column, output in zip(node.columns, node.query.outputs, strict=True)
    }
    plan: Operator = Map(_rows(node.query, store, TA_id), names)
    return Project(plan, list(names))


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
