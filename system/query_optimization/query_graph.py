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
#
"""The query graph: the relations of a query with their filters, the joins between them and the output columns."""

from __future__ import annotations

from collections.abc import Collection, Iterable
from typing import Any
from dataclasses import dataclass, field

from system.catalog.schema import TableSchema, check_name
from system.query_optimization.join_graph import JoinGraph
from system.query_optimization.problems import Problem
from system.query_processing.expressions import (
    Column,
    Expression,
    Predicate,
    QualifiedColumn,
)

# the name of a relation in a query, unique in the whole query, e.g. "n1" or "lineitem_2":
type RelationName = str


def _qualified_columns(expression: Expression) -> list[QualifiedColumn]:
    """Collects the columns an expression reads, walking its sub-expressions.

    :param expression: The expression.
    :return: The columns, in the order they occur, with repetitions.
    :raises TypeError: If the expression reads a plain :class:`Column`, which names no relation.
    """
    if isinstance(expression, Column):
        if not isinstance(expression, QualifiedColumn):
            raise TypeError(
                f"a query graph reads only qualified columns, not {expression!r}"
            )
        return [expression]
    return [
        column
        for child in expression.children()
        for column in _qualified_columns(child)
    ]


def _tuple_of(what: str, values: Any) -> tuple[Any, ...]:
    """Returns the values of a collection as a tuple; refuses a single string, which is not split into characters.

    :param what: What the values are, for the error message, e.g. ``"the filters"``.
    :param values: The values.
    :return: The values as a tuple.
    :raises TypeError: If the values are a string.
    """
    if isinstance(values, str):
        raise TypeError(f"{what} are a collection, not the string {values!r}")
    return tuple(values)


def relations_of(expression: Expression) -> frozenset[RelationName]:
    """The names of the relations whose columns an expression reads.

    :param expression: The expression, e.g. ``Eq(QualifiedColumn('n1', 'id'), QualifiedColumn('c', 'nation_id'))``.
    :return: The relation names, e.g. ``{'n1', 'c'}``; empty for an expression without columns.
    :raises TypeError: If the expression reads a plain :class:`Column`, which names no relation.
    """
    return frozenset(column.relation for column in _qualified_columns(expression))


class RelationNames:
    """Gives every relation of a query a name that is unique in the whole query.

    The first relation with an alias keeps the alias as its name; a later one with the same alias gets
    ``alias_1``, ``alias_2``, … skipping every name that is already taken. Names can be asked for at any time, also
    for relations that a rewrite adds after the query was parsed.
    """

    def __init__(self) -> None:
        """Create an allocator that has not given out any name yet."""
        self._taken: set[RelationName] = set()

    def fresh(self, alias: str) -> RelationName:
        """Gives out a new name for a relation with the given alias.

        :param alias: The alias of the relation in the query, e.g. ``n1``, or the table name if it has no alias.
        :return: The alias if no relation has that name yet, else the first free name ``alias_1``, ``alias_2``, …
        :raises ValueError: If the alias does not match ``[a-z_][a-z0-9_]*``.
        """
        check_name("relation", alias)
        name: RelationName = alias
        number: int = 0
        while name in self._taken:
            number += 1
            name = f"{alias}_{number}"
        self._taken.add(name)
        return name


@dataclass(frozen=True)
class RelationNode:
    """One occurrence of a table in a query, with the filters that read only this occurrence.

    A table that occurs twice, as in the self-join ``nation n1, nation n2``, gives two nodes.
    """

    #: the name of the relation, unique in the whole query; qualified columns use it:
    name: RelationName
    #: the alias as written in the query, for display:
    sql_alias: str
    #: the schema of the table:
    schema: TableSchema
    #: the conjuncts of the WHERE clause that read only this relation, e.g. ``n1.name = 'FRANCE'``:
    filters: tuple[Predicate, ...] = ()

    def __post_init__(self) -> None:
        """Checks the names, the schema and the filters.

        :raises ValueError: If a name does not match ``[a-z_][a-z0-9_]*``, or a filter reads no column, a column of
            another relation or a column that the schema does not have.
        :raises TypeError: If the schema is no :class:`TableSchema`, a filter is no :class:`Predicate`, or a filter
            reads a plain :class:`Column`.
        """
        object.__setattr__(self, "filters", _tuple_of("the filters", self.filters))
        check_name("relation", self.name)
        check_name("alias", self.sql_alias)
        if not isinstance(self.schema, TableSchema):
            raise TypeError(f"the schema is a TableSchema, not {self.schema!r}")
        for predicate in self.filters:
            if not isinstance(predicate, Predicate):
                raise TypeError(f"a filter is a Predicate, not {predicate!r}")
            if not relations_of(predicate):
                raise ValueError(
                    f"the filter {predicate} of {self.name} reads no column"
                )
            if relations_of(predicate) != {self.name}:
                raise ValueError(
                    f"the filter {predicate} of {self.name} reads other relations than {self.name}"
                )
            for column in _qualified_columns(predicate):
                self.schema.column(column.column)


@dataclass(frozen=True)
class JoinEdge:
    """All equalities ``left.x = right.y`` between two relations, e.g. a key of two columns as two pairs."""

    #: the name of the first relation; it comes before ``right`` in the nodes of the graph:
    left: RelationName
    #: the name of the second relation:
    right: RelationName
    #: the equal columns, each as (column of ``left``, column of ``right``), in the order of the query:
    column_pairs: tuple[tuple[QualifiedColumn, QualifiedColumn], ...]

    def __post_init__(self) -> None:
        """Checks that the edge joins two different relations on at least one pair of their columns.

        :raises ValueError: If an end does not match ``[a-z_][a-z0-9_]*``, both ends are the same relation, there is
            no pair, a pair has not two columns, a pair repeats, or a pair is not (column of ``left``, column of
            ``right``).
        :raises TypeError: If a column of a pair is no :class:`QualifiedColumn`.
        """
        check_name("relation", self.left)
        check_name("relation", self.right)
        object.__setattr__(
            self,
            "column_pairs",
            tuple(
                _tuple_of("a column pair", pair)
                for pair in _tuple_of("the column pairs", self.column_pairs)
            ),
        )
        for pair in self.column_pairs:
            if len(pair) != 2:
                raise ValueError(f"a column pair has two columns, not {pair!r}")
            for column in pair:
                if not isinstance(column, QualifiedColumn):
                    raise TypeError(
                        f"an edge reads only qualified columns, not {column!r}"
                    )
        if self.left == self.right:
            raise ValueError(
                f"an edge joins two different relations, not {self.left} with itself"
            )
        if len(self.column_pairs) == 0:
            raise ValueError(f"the edge {self.left} - {self.right} has no column pair")
        if len(set(self.column_pairs)) != len(self.column_pairs):
            raise ValueError(
                f"the edge {self.left} - {self.right} has a column pair twice"
            )
        for left_column, right_column in self.column_pairs:
            if (left_column.relation, right_column.relation) != (self.left, self.right):
                raise ValueError(
                    f"the pair {left_column} = {right_column} is no (column of {self.left}, column of {self.right})"
                )

    def __str__(self) -> str:
        """E.g. ``o.customer_id = c.id AND o.order_date = c.since``."""
        return " AND ".join(f"{left} = {right}" for left, right in self.column_pairs)


@dataclass(frozen=True)
class JoinPredicate:
    """A predicate between exactly two relations that is no equality of columns, e.g. ``n1.name <> n2.name``."""

    #: the name of the first relation; it comes before ``right`` in the nodes of the graph:
    left: RelationName
    #: the name of the second relation:
    right: RelationName
    #: the predicate; it reads columns of both relations and of no other:
    predicate: Predicate

    def __post_init__(self) -> None:
        """Checks that the predicate reads exactly the two relations.

        :raises ValueError: If an end does not match ``[a-z_][a-z0-9_]*``, both ends are the same relation, or the
            predicate reads other relations than these two.
        :raises TypeError: If the predicate is no :class:`Predicate` or reads a plain :class:`Column`.
        """
        check_name("relation", self.left)
        check_name("relation", self.right)
        if not isinstance(self.predicate, Predicate):
            raise TypeError(f"a join predicate is a Predicate, not {self.predicate!r}")
        if self.left == self.right:
            raise ValueError(
                f"a join predicate joins two different relations, not {self.left} with itself"
            )
        if relations_of(self.predicate) != {self.left, self.right}:
            raise ValueError(
                f"the join predicate {self.predicate} reads other relations than {self.left} and {self.right}"
            )


@dataclass(frozen=True)
class OutputColumn:
    """A column of the result of a query."""

    #: the name of the column in the result: the name after AS, else the column name:
    name: str
    #: the column it shows:
    column: QualifiedColumn

    def __post_init__(self) -> None:
        """Checks the name and the column.

        :raises ValueError: If the name does not match ``[a-z_][a-z0-9_]*``.
        :raises TypeError: If the column is no :class:`QualifiedColumn`.
        """
        check_name("output column", self.name)
        if not isinstance(self.column, QualifiedColumn):
            raise TypeError(
                f"an output reads only a qualified column, not {self.column!r}"
            )


@dataclass(frozen=True)
class QueryGraph:
    """A query as a graph: the relations as nodes, the joins between two relations as edges, and the output columns.

    Node ``i`` is relation id ``i`` of the bitset :class:`JoinGraph` that the plan enumerators read, i.e. bit ``i`` of
    a :class:`Problem`. A graph may be disconnected; then a plan needs a cross product.
    """

    #: the relations; the position of a node is its relation id:
    nodes: tuple[RelationNode, ...]
    #: the equalities between two relations, at most one edge per pair:
    edges: tuple[JoinEdge, ...]
    #: the other predicates between two relations:
    join_predicates: tuple[JoinPredicate, ...]
    #: the columns of the result, in order:
    outputs: tuple[OutputColumn, ...]
    # the relation id of every node name, built once:
    _ids: dict[RelationName, int] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        """Checks that the parts fit together.

        :raises ValueError: If there is no node or no output, a node name or output name repeats, an edge or join
            predicate names an unknown relation or has ``right`` before ``left`` in node order, two edges join the
            same pair, or a column is not in the schema of its relation.
        :raises TypeError: If a part has the wrong type.
        """
        for name in ("nodes", "edges", "join_predicates", "outputs"):
            object.__setattr__(
                self, name, _tuple_of(f"the {name}", getattr(self, name))
            )
        for parts, kind in (
            (self.nodes, RelationNode),
            (self.edges, JoinEdge),
            (self.join_predicates, JoinPredicate),
            (self.outputs, OutputColumn),
        ):
            for part in parts:
                if not isinstance(part, kind):
                    raise TypeError(f"expected {kind.__name__}, not {part!r}")

        # the nodes: at least one, no name twice:
        if len(self.nodes) == 0:
            raise ValueError("a query graph has at least one node")
        ids: dict[RelationName, int] = {
            node.name: position for position, node in enumerate(self.nodes)
        }
        if len(ids) != len(self.nodes):
            raise ValueError(
                f"a node name occurs twice: {[node.name for node in self.nodes]}"
            )
        object.__setattr__(self, "_ids", ids)

        # the edges and join predicates: at most one edge per pair (in either direction), known ends, left before
        # right, columns in the schemas:
        pairs: list[frozenset[RelationName]] = [
            frozenset((edge.left, edge.right)) for edge in self.edges
        ]
        if len(set(pairs)) != len(pairs):
            raise ValueError(
                "two edges join the same pair of relations: "
                f"{[(edge.left, edge.right) for edge in self.edges]}"
            )
        for join in (*self.edges, *self.join_predicates):
            if self.relation_id(join.left) > self.relation_id(join.right):
                raise ValueError(f"{join.left} comes after {join.right} in the nodes")
        for edge in self.edges:
            for pair in edge.column_pairs:
                self._check_columns(list(pair))
        for predicate in self.join_predicates:
            self._check_columns(_qualified_columns(predicate.predicate))

        # the outputs: at least one, no name twice, columns in the schemas:
        if len(self.outputs) == 0:
            raise ValueError("a query graph has at least one output column")
        names: list[str] = [output.name for output in self.outputs]
        if len(set(names)) != len(names):
            raise ValueError(f"an output name occurs twice: {names}")
        self._check_columns([output.column for output in self.outputs])

    def _check_columns(self, columns: list[QualifiedColumn]) -> None:
        """Checks that every column names a node of this graph and a column of its schema.

        :param columns: The columns.
        :raises ValueError: If a relation or a column does not exist.
        """
        for column in columns:
            self.node(column.relation).schema.column(column.column)

    def node(self, name: RelationName) -> RelationNode:
        """The node of a relation name.

        :param name: The name of the relation.
        :return: The node.
        :raises ValueError: If the graph has no relation of this name.
        """
        return self.nodes[self.relation_id(name)]

    def relation_id(self, name: RelationName) -> int:
        """The relation id of a relation name in the bitset :class:`JoinGraph`, i.e. the position of its node.

        :param name: The name of the relation.
        :return: The relation id.
        :raises ValueError: If the graph has no relation of this name.
        """
        if name not in self._ids:
            raise ValueError(f"the query graph has no relation {name!r}")
        return self._ids[name]

    def name_of(self, relation_id: int) -> RelationName:
        """The relation name of a relation id, e.g. to read a plan that the enumerators return as relation ids.

        :param relation_id: The relation id.
        :return: The name of the relation.
        :raises IndexError: If there is no node at this position.
        """
        if not 0 <= relation_id < len(self.nodes):
            raise IndexError(f"the query graph has no relation id {relation_id}")
        return self.nodes[relation_id].name

    def join_graph(self) -> JoinGraph:
        """The bitset join graph for the plan enumerators: one join per pair connected by an edge or join predicate.

        A pair that an edge and a join predicate (or several join predicates) connect is joined once.

        :return: The join graph over the relation ids of the nodes.
        """
        graph: JoinGraph = JoinGraph(len(self.nodes))
        pairs: set[tuple[int, int]] = {
            (self.relation_id(join.left), self.relation_id(join.right))
            for join in (*self.edges, *self.join_predicates)
        }
        for left, right in sorted(pairs):
            graph.add_join(left, right)
        return graph

    def is_connected(self) -> bool:
        """Whether every relation is reachable from every other one over edges and join predicates.

        :return: True if a plan needs no cross product.
        """
        return self.join_graph().is_connected(
            Problem.get_problem_with_all_relations(len(self.nodes))
        )

    def _check_cut(
        self, left: Iterable[RelationName], right: Iterable[RelationName]
    ) -> tuple[frozenset[RelationName], frozenset[RelationName]]:
        """Checks that two sets of relations form a cut: known relations, none on both sides.

        :param left: The names of the relations of one side.
        :param right: The names of the relations of the other side.
        :raises TypeError: If a side is a single string instead of a collection of names.
        :return: The two sides as sets, each read only once, so a side may also be an iterator.
        :raises ValueError: If a side names an unknown relation, or a relation is on both sides.
        """
        sides: list[frozenset[RelationName]] = []
        for side in (left, right):
            # a single name is a string, which is a collection of its characters:
            if isinstance(side, str):
                raise TypeError(
                    f"a side of a cut is a collection of names, not the string {side!r}"
                )
            names: frozenset[RelationName] = frozenset(side)
            for name in names:
                self.relation_id(name)
            sides.append(names)
        both: frozenset[RelationName] = sides[0] & sides[1]
        if both:
            raise ValueError(
                f"the relations {sorted(both)} are on both sides of the cut"
            )
        return sides[0], sides[1]

    def edges_between(
        self, left: Iterable[RelationName], right: Iterable[RelationName]
    ) -> tuple[JoinEdge, ...]:
        """The edges with one end in each of two sets of relations, e.g. to join the plans of the two sets.

        :param left: The names of the relations of one side.
        :param right: The names of the relations of the other side.
        :return: The edges that cross between the two sides, in the order of the graph.
        :raises TypeError: If a side is a single string instead of a collection of names.
        :raises ValueError: If a side names an unknown relation, or a relation is on both sides.
        """
        left_set, right_set = self._check_cut(left, right)
        return tuple(
            edge
            for edge in self.edges
            if _crosses(edge.left, edge.right, left_set, right_set)
        )

    def predicates_between(
        self, left: Iterable[RelationName], right: Iterable[RelationName]
    ) -> tuple[JoinPredicate, ...]:
        """The join predicates with one end in each of two sets of relations.

        :param left: The names of the relations of one side.
        :param right: The names of the relations of the other side.
        :return: The join predicates that cross between the two sides, in the order of the graph.
        :raises TypeError: If a side is a single string instead of a collection of names.
        :raises ValueError: If a side names an unknown relation, or a relation is on both sides.
        """
        left_set, right_set = self._check_cut(left, right)
        return tuple(
            predicate
            for predicate in self.join_predicates
            if _crosses(predicate.left, predicate.right, left_set, right_set)
        )

    def __str__(self) -> str:
        """The graph as text, one line per node, filter, edge, join predicate and output, e.g.::

        nodes:
          0 n1: shop.nation AS n1
            filter: n1.name = 'FRANCE'
          1 c: shop.customer AS c
        edges:
          n1 - c: n1.id = c.nation_id
        join predicates:
          (none)
        outputs:
          c.name AS customer
        """
        lines: list[str] = ["nodes:"]
        for position, node in enumerate(self.nodes):
            lines.append(
                f"  {position} {node.name}: {node.schema.namespace}.{node.schema.name} AS {node.sql_alias}"
            )
            lines.extend(f"    filter: {predicate}" for predicate in node.filters)
        lines.append("edges:")
        lines.extend(f"  {edge.left} - {edge.right}: {edge}" for edge in self.edges)
        if not self.edges:
            lines.append("  (none)")
        lines.append("join predicates:")
        lines.extend(
            f"  {join.left} - {join.right}: {join.predicate}"
            for join in self.join_predicates
        )
        if not self.join_predicates:
            lines.append("  (none)")
        lines.append("outputs:")
        lines.extend(f"  {output.column} AS {output.name}" for output in self.outputs)
        return "\n".join(lines)


def _crosses(
    first: RelationName,
    second: RelationName,
    left: Collection[RelationName],
    right: Collection[RelationName],
) -> bool:
    """Whether a join of two relations has one end on each side of a cut.

    :param first: One end of the join.
    :param second: The other end of the join.
    :param left: The relations of one side.
    :param right: The relations of the other side.
    :return: True if one end is in ``left`` and the other in ``right``.
    """
    return (first in left and second in right) or (first in right and second in left)
