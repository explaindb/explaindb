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
"""The query graph: relations, filters, joins, grouping, output columns, order, limit and scalar subqueries, and set
operations of query graphs; factories for chain, star, cycle and clique queries."""

from __future__ import annotations

import dataclasses
import itertools
from abc import ABC, abstractmethod
from collections import deque
from collections.abc import (
    Callable,
    Collection,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from types import MappingProxyType
from typing import Any, Deque, Literal, cast, get_args
from dataclasses import dataclass, field
from decimal import Decimal

from system.catalog.schema import TableSchema, check_name
from system.query_optimization.problems import Problem
from system.query_processing.expressions import (
    AggregateCall,
    Case,
    Column,
    Constant,
    Expression,
    Null,
    Or,
    Predicate,
    QualifiedColumn,
    Value,
    aggregates_in,
)
from system.query_processing.operators import SortKey

# the name of a relation in a query, unique in the whole query, e.g. "n1" or "lineitem_2":
type RelationName = str

# the kind of a join edge: an inner join, a semi-join (SEMI JOIN) or an anti-join (ANTI JOIN):
type JoinKind = Literal["inner", "semi", "anti"]

# the symbol of each kind of edge in the text of a graph:
_EDGE_SYMBOLS: dict[str, str] = {"inner": "-", "semi": "⋉", "anti": "▷"}


class ScalarSubquery(Value):
    """The value of a scalar subquery of a query, e.g. ``(SELECT max(o.total) FROM orders o)``.

    The subquery is the query graph ``subqueries[number - 1]`` of the graph that holds this value. It reads no column
    of the outer query (it is uncorrelated), so it runs once, before the outer query, and
    :meth:`QueryGraph.bind_subqueries` replaces it by its value; it is never evaluated on a row.
    """

    def __init__(self, number: int):
        """Create the value of a subquery.

        :param number: The number of the subquery in its graph, from 1, in the order of the SQL text.
        :raises TypeError: If the number is not exactly an ``int``.
        :raises ValueError: If the number is below 1.
        """
        # `type(...) is int` refuses bool, a subclass of int:
        if type(number) is not int:  # pylint: disable=unidiomatic-typecheck
            raise TypeError(f"the number of a subquery is an int, not {number!r}")
        if number < 1:
            raise ValueError(f"subqueries are numbered from 1, not {number}")
        self.number: int
        object.__setattr__(self, "number", number)

    def evaluate(self, _object: Any) -> Any:
        """Refused: a subquery runs before its query, see :meth:`QueryGraph.bind_subqueries`.

        :raises TypeError: Always.
        """
        raise TypeError(
            f"{self} runs before its query: bind its value with QueryGraph.bind_subqueries"
        )

    def compile(self) -> str:
        """Refused, see :meth:`evaluate`.

        :raises TypeError: Always.
        """
        raise TypeError(
            f"{self} runs before its query: bind its value with QueryGraph.bind_subqueries"
        )

    def __str__(self) -> str:
        """E.g. ``(subquery 1)``."""
        return f"(subquery {self.number})"

    def __repr__(self) -> str:
        """E.g. ``ScalarSubquery(1)``."""
        return f"ScalarSubquery({self.number})"

    def __eq__(self, other: object) -> bool:
        """Two values are equal if they are the same subquery of a graph, i.e. have the same number."""
        if not isinstance(other, ScalarSubquery):
            return NotImplemented
        return other.number == self.number

    def __hash__(self) -> int:
        """Consistent with ``__eq__``."""
        return hash((ScalarSubquery, self.number))


def subqueries_in(expression: Expression) -> list[ScalarSubquery]:
    """Collects the scalar subqueries of an expression, walking its sub-expressions.

    :param expression: The expression, e.g. ``Gt(QualifiedColumn('o', 'total'), ScalarSubquery(1))``.
    :return: The subqueries, e.g. ``[ScalarSubquery(1)]``, in the order they occur, with repetitions.
    """
    if isinstance(expression, ScalarSubquery):
        return [expression]
    return [
        subquery for child in expression.children() for subquery in subqueries_in(child)
    ]


def _bound[E: Expression](expression: E, values: Sequence[Any]) -> E:
    """An expression in which every scalar subquery is replaced by its value.

    :param expression: The expression.
    :param values: The value of subquery ``n`` at position ``n - 1``; ``None`` (NULL) becomes :class:`Null`.
    :return: The expression itself if it holds no subquery, else a new one of the same class over the bound
        sub-expressions.
    """
    if isinstance(expression, ScalarSubquery):
        value: Any = values[expression.number - 1]
        return cast(E, Null() if value is None else Constant(value))
    if not subqueries_in(expression):
        return expression
    if isinstance(expression, AggregateCall):
        argument: Value | None = expression.argument
        return cast(
            E,
            AggregateCall(
                expression.function,
                None if argument is None else _bound(argument, values),
                distinct=expression.distinct,
            ),
        )
    if isinstance(expression, Case):
        default: Value | None = expression.default
        return cast(
            E,
            Case(
                [
                    (_bound(condition, values), _bound(result, values))
                    for condition, result in expression.branches
                ],
                None if default is None else _bound(default, values),
            ),
        )
    # arithmetic, comparisons, AND, OR, NOT and unary minus take their sub-expressions in the order of children():
    return cast(
        E, type(expression)(*(_bound(child, values) for child in expression.children()))
    )


def _qualified_columns(expression: Expression) -> list[QualifiedColumn]:
    """Collects the columns an expression reads, walking its sub-expressions, also the argument of an aggregate.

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


def columns_outside_aggregates(expression: Expression) -> list[QualifiedColumn]:
    """Collects the columns an expression reads outside of its aggregate calls.

    :param expression: The expression, e.g. ``Div(n.id, AggregateCall('count', None))``.
    :return: The columns, e.g. ``[n.id]``, in the order they occur, with repetitions.
    """
    if isinstance(expression, AggregateCall):
        return []
    if isinstance(expression, QualifiedColumn):
        return [expression]
    return [
        column
        for child in expression.children()
        for column in columns_outside_aggregates(child)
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
        _check_filters(self)

    def check_column(self, column: str) -> None:
        """Checks that the relation has a column.

        :param column: The name of the column, e.g. ``name``.
        :raises ValueError: If the schema of the table has no column of this name.
        """
        self.schema.column(column)


#: the operator of a set operation, as SQL writes it in lower case:
type SetOperator = Literal["union", "except", "intersect"]


@dataclass(frozen=True)
class SetOperation:
    """A set operation of two queries: ``left UNION right``, ``left EXCEPT right`` or ``left INTERSECT right``, each
    with ``ALL`` or without, e.g. the query of the derived table ``(SELECT … UNION SELECT …) AS t``.

    Each side is the query graph of a SELECT or another set operation; all SELECTs have the same number of outputs, and
    the outputs of the first SELECT name the columns of the result. Without ``ALL`` the result holds each different row
    once; with ``ALL`` a row that the left side gives ``l`` times and the right side ``r`` times comes ``l + r`` times
    out of a union, ``max(0, l - r)`` times out of a difference and ``min(l, r)`` times out of an intersection. Two
    rows are equal if their values are equal column by column, NULL equal to NULL, as in SQL.
    """

    #: ``"union"``, ``"except"`` or ``"intersect"``:
    operator: SetOperator
    #: whether the operation keeps repeated rows (``UNION ALL``, …) instead of each different row once:
    all: bool
    #: the left side:
    left: QueryGraph | SetOperation
    #: the right side:
    right: QueryGraph | SetOperation
    #: per column, the zero whose addition converts the values of the left side to the column's type, e.g.
    #: ``Decimal("0.00")`` for INTEGER values in a DECIMAL column or ``0.0`` for a DOUBLE column, as DuckDB computes
    #: ``x + 0.00`` with the larger scale; None where the left side has that type. Empty: no column is converted:
    left_zeros: tuple[Any, ...] = ()
    #: the same for the right side:
    right_zeros: tuple[Any, ...] = ()

    def __post_init__(self) -> None:
        """Checks the operator, the flag, the two sides and the zeros.

        :raises ValueError: If the operator is unknown, a side is a graph of numbered relations (without relations or
            outputs), the two sides have different numbers of columns, a relation name occurs in both sides, or the
            zeros of a side are neither empty nor one per column.
        :raises TypeError: If ``all`` is no bool, a side is neither a :class:`QueryGraph` nor a
            :class:`SetOperation`, or a zero is neither None nor a zero of type ``Decimal`` or ``float``.
        """
        object.__setattr__(self, "left_zeros", _tuple_of("the zeros", self.left_zeros))
        object.__setattr__(
            self, "right_zeros", _tuple_of("the zeros", self.right_zeros)
        )
        if self.operator not in get_args(SetOperator.__value__):
            raise ValueError(f"unknown set operator: {self.operator!r}")
        if not isinstance(self.all, bool):
            raise TypeError(f"all is a bool, not {self.all!r}")
        for side in (self.left, self.right):
            if not isinstance(side, (QueryGraph, SetOperation)):
                raise TypeError(
                    f"a side of a set operation is a QueryGraph or a SetOperation, not {side!r}"
                )
            if isinstance(side, QueryGraph) and (not side.nodes or not side.outputs):
                raise ValueError(
                    "a side of a set operation is the graph of a query, with relations and outputs"
                )
        if len(self.left.outputs) != len(self.right.outputs):
            raise ValueError(
                f"the sides of a set operation have {len(self.left.outputs)} and {len(self.right.outputs)} columns"
            )
        for zeros in (self.left_zeros, self.right_zeros):
            if zeros and len(zeros) != len(self.left.outputs):
                raise ValueError(
                    f"a set operation of {len(self.left.outputs)} columns has {len(zeros)} zeros for a side"
                )
            for zero in zeros:
                if zero is not None and (
                    type(zero)  # pylint: disable=unidiomatic-typecheck
                    not in (Decimal, float)
                    or zero != 0
                ):
                    raise TypeError(
                        f"a zero of a set operation is a Decimal or float zero or None, not {zero!r}"
                    )
        names: list[RelationName] = _relation_names_of_query(self)
        repeated: list[RelationName] = sorted(
            {name for name in names if names.count(name) > 1}
        )
        if repeated:
            raise ValueError(
                f"the relation names {repeated} occur in both sides of a set operation"
            )

    @property
    def outputs(self) -> tuple[OutputColumn, ...]:
        """The outputs of the first SELECT, which name the columns of the result."""
        return self.left.outputs

    @property
    def branches(self) -> tuple[QueryGraph, ...]:
        """The query graphs of all SELECTs, from left to right."""
        return tuple(
            branch
            for side in (self.left, self.right)
            for branch in (side.branches if isinstance(side, SetOperation) else (side,))
        )

    def __str__(self) -> str:
        """The set operation as text: its operator, then each side numbered and indented, with the conversions of its
        columns, e.g.::

            UNION ALL
              1:
                nodes:
                  0 o: shop.orders AS o
                …
              2: (converted: column 1 + 0.00)
                INTERSECT
                  1:
                    …
        """
        lines: list[str] = [self.operator.upper() + (" ALL" if self.all else "")]
        sides = ((self.left, self.left_zeros), (self.right, self.right_zeros))
        for number, (side, zeros) in enumerate(sides, start=1):
            # the conversions of the side's columns to the types of the columns, e.g. "column 1 + 0.00":
            converted: str = ", ".join(
                f"column {position} + {zero}"
                for position, zero in enumerate(zeros, start=1)
                if zero is not None
            )
            lines.append(
                f"  {number}:" + (f" (converted: {converted})" if converted else "")
            )
            lines.extend(f"    {line}" for line in str(side).splitlines())
        return "\n".join(lines)


def _relation_names_of_query(query: QueryGraph | SetOperation) -> list[RelationName]:
    """The names of the relations of a query, a graph or a set operation, at any depth.

    :param query: The query.
    :return: The names, with repetitions, see :func:`_relation_names_of`.
    """
    if isinstance(query, SetOperation):
        return [
            name
            for branch in query.branches
            for name in _relation_names_of(branch.nodes)
        ]
    return _relation_names_of(query.nodes)


@dataclass(frozen=True)
class DerivedTableNode:
    """A derived table: a query in FROM with an alias, e.g. ``(SELECT … ) AS shipping``, with the filters that read
    only it.

    The outer query reads it like a table whose columns are the outputs of the inner query, in order; column aliases
    such as ``AS t(a, b)`` rename the first of them. The inner query is a query graph of its own, or a set operation of
    such graphs (``(SELECT … UNION SELECT …) AS t``), whose relation names differ from those of the outer query.
    """

    #: the name of the relation, unique in the whole query; qualified columns use it:
    name: RelationName
    #: the alias as written in the query, for display:
    sql_alias: str
    #: the graph of the inner query, or its set operation:
    query: QueryGraph | SetOperation
    #: the names of the columns the outer query reads, one per output of ``query``, in the order of its outputs:
    columns: tuple[str, ...]
    #: the conjuncts of the WHERE clause that read only this relation, e.g. ``shipping.l_year > 1995``:
    filters: tuple[Predicate, ...] = ()

    def __post_init__(self) -> None:
        """Checks the names, the inner query, the columns and the filters.

        :raises ValueError: If a name does not match ``[a-z_][a-z0-9_]*``, the inner query is a graph of numbered
            relations, its relations include one named as the derived table, the number of columns differs from that
            of its outputs, a column name repeats, or a filter reads no column, a column of another relation or a
            column that the derived table does not have.
        :raises TypeError: If the inner query is neither a :class:`QueryGraph` nor a :class:`SetOperation`, a filter
            is no :class:`Predicate`, or a filter reads a plain :class:`Column`.
        """
        object.__setattr__(self, "filters", _tuple_of("the filters", self.filters))
        object.__setattr__(self, "columns", _tuple_of("the columns", self.columns))
        check_name("relation", self.name)
        check_name("alias", self.sql_alias)
        if not isinstance(self.query, (QueryGraph, SetOperation)):
            raise TypeError(
                f"the inner query is a QueryGraph or a SetOperation, not {self.query!r}"
            )
        if isinstance(self.query, QueryGraph) and (
            not self.query.nodes or not self.query.outputs
        ):
            raise ValueError(
                "the inner query is the graph of a query, with relations and outputs"
            )
        if self.name in _relation_names_of_query(self.query):
            raise ValueError(
                f"the inner query of the derived table {self.name} has a relation of the same name"
            )
        for column in self.columns:
            check_name("column", column)
        if len(self.columns) != len(self.query.outputs):
            raise ValueError(
                f"the derived table {self.name} has {len(self.columns)} columns for "
                f"{len(self.query.outputs)} outputs of its query"
            )
        if len(set(self.columns)) != len(self.columns):
            raise ValueError(
                f"a column name of the derived table {self.name} occurs twice: {list(self.columns)}"
            )
        _check_filters(self)

    def check_column(self, column: str) -> None:
        """Checks that the derived table has a column.

        :param column: The name of the column, e.g. ``volume``.
        :raises ValueError: If no output of the inner query has this column name.
        """
        if column not in self.columns:
            raise ValueError(
                f"the derived table {self.name} has no column {column!r}: {list(self.columns)}"
            )


#: a node of the graph of a query: an occurrence of a table or a derived table:
type Node = RelationNode | DerivedTableNode


def _branches_of(query: QueryGraph | SetOperation) -> tuple[QueryGraph, ...]:
    """The graphs of the SELECTs of a query: the graph itself, or each SELECT of a set operation.

    :param query: The query of a derived table.
    :return: The graphs, from left to right.
    """
    return query.branches if isinstance(query, SetOperation) else (query,)


def _transformed(
    query: QueryGraph | SetOperation, transform: Callable[[QueryGraph], QueryGraph]
) -> QueryGraph | SetOperation:
    """A query with each of its SELECTs transformed, see :meth:`QueryGraph.with_derived_queries`.

    :param query: The query of a derived table.
    :param transform: The function that gives the new graph of a SELECT.
    :return: The new graph, or the set operation with new sides.
    """
    if isinstance(query, SetOperation):
        return dataclasses.replace(
            query,
            left=_transformed(query.left, transform),
            right=_transformed(query.right, transform),
        )
    return transform(query)


def _relation_names_of(nodes: Iterable[Node]) -> list[RelationName]:
    """The names of the relations of nodes, followed by those of the queries of derived tables, at any depth.

    :param nodes: The nodes.
    :return: The names, with repetitions.
    """
    names: list[RelationName] = []
    for node in nodes:
        names.append(node.name)
        if isinstance(node, DerivedTableNode):
            names.extend(_relation_names_of_query(node.query))
    return names


def _check_filters(node: Node) -> None:
    """Checks the filters of a node: each a predicate that reads columns of this node only.

    :param node: The node.
    :raises ValueError: If a filter reads no column, a column of another relation or a column the node does not have.
    :raises TypeError: If a filter is no :class:`Predicate` or reads a plain :class:`Column`.
    """
    for predicate in node.filters:
        if not isinstance(predicate, Predicate):
            raise TypeError(f"a filter is a Predicate, not {predicate!r}")
        if not relations_of(predicate):
            raise ValueError(f"the filter {predicate} of {node.name} reads no column")
        if relations_of(predicate) != {node.name}:
            raise ValueError(
                f"the filter {predicate} of {node.name} reads other relations than {node.name}"
            )
        for column in _qualified_columns(predicate):
            node.check_column(column.column)


@dataclass(frozen=True)
class JoinEdge:
    """All equalities ``left.x = right.y`` between two relations, e.g. a key of two columns as two pairs.

    An edge of kind ``"inner"`` joins the two relations. An edge of kind ``"semi"`` (``a SEMI JOIN b ON …``) keeps the
    rows of ``left`` that have a matching row in ``right``, one of kind ``"anti"`` (``a ANTI JOIN b ON …``) those that
    have none; ``right`` is then a **joined relation**, whose columns are not visible above the join. A semi or anti
    edge may have **residuals**, further conditions on a pair of rows with equal columns, e.g. ``l1.l_suppkey <>
    l2.l_suppkey``: a row of ``left`` matches a row of ``right`` if the columns of every pair are equal and every
    residual is true.
    An edge of a LEFT OUTER JOIN (``left_outer``) holds the equalities of the ON condition of ``left LEFT JOIN
    right``: a row of ``left`` without a match is kept, with NULL for the columns of ``right``. ``r RIGHT JOIN a`` is
    the same as ``a LEFT JOIN r``, so its edge is ``a - r`` with ``left_outer``; ``left`` may then come after ``right``
    in the nodes. An edge of a FULL OUTER JOIN (``full_outer``) holds the equalities of ``left FULL JOIN right``: a row
    of either side without a match is kept, with NULL for the columns of the other.
    """

    #: the name of the first relation; it comes before ``right`` in the nodes of the graph, unless the edge is
    #: ``left_outer``:
    left: RelationName
    #: the name of the second relation:
    right: RelationName
    #: the equal columns, each as (column of ``left``, column of ``right``), in the order of the query:
    column_pairs: tuple[tuple[QualifiedColumn, QualifiedColumn], ...]
    #: the kind of the join: ``"inner"``, ``"semi"`` or ``"anti"``:
    kind: JoinKind = "inner"
    #: the residuals of a semi or anti edge, each reading ``left``, ``right`` or both and no other relation:
    residuals: tuple[Predicate, ...] = ()
    #: whether the edge joins ``right`` to ``left`` by a LEFT OUTER JOIN, so ``right`` is a nullable relation:
    left_outer: bool = False
    #: whether the edge joins ``left`` and ``right`` by a FULL OUTER JOIN, so both are nullable relations:
    full_outer: bool = False

    @property
    def is_outer(self) -> bool:
        """Whether the edge is the edge of an outer join, ``left_outer`` or ``full_outer``."""
        return self.left_outer or self.full_outer

    @property
    def nullable_ends(self) -> frozenset[RelationName]:
        """The ends whose columns the join pads with NULL: ``right`` of a ``left_outer`` edge, both ends of a
        ``full_outer`` edge, none of any other edge."""
        if self.full_outer:
            return frozenset((self.left, self.right))
        return frozenset((self.right,)) if self.left_outer else frozenset()

    def __post_init__(self) -> None:
        """Checks that the edge joins two different relations on at least one pair of their columns.

        :raises ValueError: If an end does not match ``[a-z_][a-z0-9_]*``, both ends are the same relation, there is
            no pair, a pair has not two columns, a pair repeats, a pair is not (column of ``left``, column of
            ``right``), the kind is none of ``"inner"``, ``"semi"`` and ``"anti"``, a semi or anti edge is
            ``left_outer`` or ``full_outer``, an edge is both, an inner edge has a residual, or a residual reads no
            column or a relation other than ``left`` and ``right``.
        :raises TypeError: If a column of a pair is no :class:`QualifiedColumn`, ``left_outer`` or ``full_outer`` is
            no bool, or a residual is no :class:`Predicate`.
        """
        if self.kind not in get_args(JoinKind.__value__):
            raise ValueError(
                f"the kind of an edge is inner, semi or anti, not {self.kind!r}"
            )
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
        # `type(...) is bool`, so that e.g. 1 or "yes" cannot stand for true:
        for flag, value in (
            ("left_outer", self.left_outer),
            ("full_outer", self.full_outer),
        ):
            if type(value) is not bool:  # pylint: disable=unidiomatic-typecheck
                raise TypeError(f"{flag} is a bool, not {value!r}")
        if self.is_outer and self.kind != "inner":
            raise ValueError(
                f"the {self.kind} edge {self.left} - {self.right} cannot be an outer join"
            )
        if self.left_outer and self.full_outer:
            raise ValueError(
                f"the edge {self.left} - {self.right} is either a LEFT or a FULL OUTER JOIN, not both"
            )
        for left_column, right_column in self.column_pairs:
            if (left_column.relation, right_column.relation) != (self.left, self.right):
                raise ValueError(
                    f"the pair {left_column} = {right_column} is no (column of {self.left}, column of {self.right})"
                )
        self._check_residuals()

    def _check_residuals(self) -> None:
        """Checks the residuals, see :meth:`__post_init__`.

        :raises ValueError: If an inner edge has a residual, or a residual reads no column or another relation.
        :raises TypeError: If a residual is no :class:`Predicate`.
        """
        object.__setattr__(
            self, "residuals", _tuple_of("the residuals", self.residuals)
        )
        if self.kind == "inner" and self.residuals:
            raise ValueError(
                f"the inner edge {self.left} - {self.right} has residuals; write them as join predicates"
            )
        for residual in self.residuals:
            if not isinstance(residual, Predicate):
                raise TypeError(f"a residual is a Predicate, not {residual!r}")
            read: frozenset[RelationName] = relations_of(residual)
            if not read or not read <= {self.left, self.right}:
                raise ValueError(
                    f"the residual {residual} reads other relations than {self.left} and {self.right}"
                )

    def __str__(self) -> str:
        """E.g. ``o.customer_id = c.id AND o.order_date = c.since``, whatever the kind, followed by the residuals, an OR
        among them in parentheses."""
        return " AND ".join(
            [f"{left} = {right}" for left, right in self.column_pairs]
            + [
                f"({residual})" if isinstance(residual, Or) else str(residual)
                for residual in self.residuals
            ]
        )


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
class JoinTree:
    """The join tree of an acyclic query, see :meth:`QueryGraph.join_tree`: every relation but the root has a parent,
    each parent - child pair is joined by an equality edge of the graph, and each such edge joins a parent and its
    child."""

    #: the name of the root relation:
    root: RelationName
    #: the parent of every relation but the root, read-only; not part of the hash:
    parent: Mapping[RelationName, RelationName] = field(hash=False)

    def __post_init__(self) -> None:
        """Keeps a read-only copy of the parents, so the tree cannot change after it was built."""
        object.__setattr__(self, "parent", MappingProxyType(dict(self.parent)))


@dataclass(frozen=True)
class OutputColumn:
    """A column of the result of a query: a column of a relation, or a value computed from columns, constants and
    aggregates."""

    #: the name of the column in the result: the name after AS, else the column name:
    name: str
    #: the value it shows, e.g. ``QualifiedColumn('o', 'total')``, ``Mul(QualifiedColumn('o', 'total'), 2)`` or
    #: ``AggregateCall('sum', QualifiedColumn('o', 'total'))``:
    value: Value
    #: DuckDB's name of an output written without a name, e.g. ``sum(l_quantity)``, which the result shows instead of
    #: ``name``; None for an output with a name. The plan and the sort keys read only ``name``:
    label: str | None = None

    def __post_init__(self) -> None:
        """Checks the name, the label and the value.

        :raises ValueError: If the name does not match ``[a-z_][a-z0-9_]*``, or the label is empty.
        :raises TypeError: If the value is no :class:`Value` (e.g. a predicate), or reads a plain :class:`Column`.
        """
        check_name("output column", self.name)
        if self.label == "":
            raise ValueError("the label of an output is None or a name, not empty")
        if not isinstance(self.value, Value):
            raise TypeError(f"an output shows a Value, not {self.value!r}")
        _qualified_columns(self.value)

    @property
    def column_name(self) -> str:
        """The name of the column in the result, as DuckDB shows it: the label if there is one, else the name."""
        return self.name if self.label is None else self.label


class QueryGraph:
    """A query as a graph: the relations as nodes and the joins between two relations as edges.

    The plan enumerators read only the relation ids ``0`` to ``n - 1`` and the joins between them, stored as one
    :class:`Problem` (a bitset of relation ids) per relation in ``adjacency_matrix``. Relation id ``i`` is bit ``i``
    of a :class:`Problem`. A graph may be disconnected; then a plan needs a cross product.

    There are two ways to build a graph:

    * a graph of numbered relations, e.g. for a chain query R0 - R1 - R2 to try the enumerators on; it has no names,
      filters or outputs, so ``nodes``, ``edges``, ``join_predicates`` and ``outputs`` are empty::

          graph = QueryGraph(3)
          graph.add_join(0, 1)
          graph.add_join(1, 2)

    * the graph of a query, with a named node per relation, its filters, the joins as edges and join predicates, and
      the output columns; node ``i`` is relation id ``i``, and every pair joined by an edge or a join predicate is
      one join of ``adjacency_matrix``::

          graph = QueryGraph.of_query(nodes, edges, join_predicates, outputs)

      a query that groups its rows also has group keys and conjuncts of HAVING, and its outputs may hold
      aggregates::

          graph = QueryGraph.of_query(nodes, edges, join_predicates, outputs, group_by=keys, having=conjuncts)

      a query with ORDER BY and LIMIT has sort keys over its output names and a number of rows::

          graph = QueryGraph.of_query(nodes, edges, join_predicates, outputs, order_by=keys, limit=10)

      a query with ``SELECT DISTINCT`` keeps each different row of its outputs once::

          graph = QueryGraph.of_query(nodes, edges, join_predicates, outputs, distinct=True)

      a query with scalar subqueries has a graph for each; its filters, join predicates, outputs and HAVING show the
      value of subquery ``n`` as :class:`ScalarSubquery` ``(n)``::

          graph = QueryGraph.of_query(nodes, edges, join_predicates, outputs, subqueries=[subquery_graph])

      a query with ``a SEMI JOIN b ON …`` or ``a ANTI JOIN b ON …`` has an edge of kind ``"semi"`` or ``"anti"``
      from ``a`` to the joined relation ``b`` (see :class:`JoinEdge`). Such an edge is a join of
      ``adjacency_matrix`` too, but a plan must not reorder joins across it: it reduces the rows of ``a`` alone.

      a query with ``a LEFT JOIN b ON …`` and a condition of WHERE over ``b`` has an outer edge (see
      :class:`JoinEdge`) and the condition as a post-join filter, checked above all joins::

          graph = QueryGraph.of_query(nodes, edges, join_predicates, outputs, post_join_filters=[condition])

    The methods that take or give names (:meth:`node`, :meth:`relation_id`, :meth:`name_of`,
    :meth:`edges_between`, :meth:`predicates_between`, :meth:`semi_joins_of`) need the graph of a query.

    The parts of a graph are read-only, so its joins always match its edges and join predicates; a rewrite of a
    query builds a new graph.
    """

    def __init__(self, number_of_relations: int) -> None:
        """Create a graph of numbered relations without any join.

        :param number_of_relations: The number of relations (nodes) in the graph.
        """
        # the parts are private behind read-only properties, so the joins below cannot get out of step with them:
        self._number_of_relations: int = number_of_relations
        self._adjacency_matrix: list[Problem] = [
            Problem.create_all_false_bit_sequence(number_of_relations)
            for _ in range(number_of_relations)
        ]
        self._nodes: tuple[Node, ...] = ()
        self._edges: tuple[JoinEdge, ...] = ()
        self._join_predicates: tuple[JoinPredicate, ...] = ()
        self._post_join_filters: tuple[Predicate, ...] = ()
        self._outputs: tuple[OutputColumn, ...] = ()
        self._group_by: tuple[QualifiedColumn, ...] = ()
        self._having: tuple[Predicate, ...] = ()
        self._aggregates: tuple[AggregateCall, ...] = ()
        self._order_by: tuple[SortKey, ...] = ()
        self._limit: int | None = None
        self._distinct: bool = False
        self._subqueries: tuple[QueryGraph, ...] = ()
        self._nullable_relations: frozenset[RelationName] = frozenset()
        # the relation id of every node name:
        self._ids: dict[RelationName, int] = {}

    @property
    def number_of_relations(self) -> int:
        """The number of relations (nodes) in the graph."""
        return self._number_of_relations

    @property
    def adjacency_matrix(self) -> tuple[Problem, ...]:
        """The joins: entry ``i`` holds the relation ids that relation ``i`` is joined with.

        A copy, so changing it leaves the graph as it is; :meth:`add_join` adds a join.
        """
        return tuple(
            Problem(problem.number, len(problem)) for problem in self._adjacency_matrix
        )

    @property
    def nodes(self) -> tuple[Node, ...]:
        """The relations of a query; the position of a node is its relation id; empty for numbered relations."""
        return self._nodes

    @property
    def edges(self) -> tuple[JoinEdge, ...]:
        """The equalities between two relations, at most one edge per pair; semi and anti edges included."""
        return self._edges

    @property
    def joined_relations(self) -> frozenset[RelationName]:
        """The joined relations, i.e. the right ends of the semi and anti edges, whose columns only their edge reads."""
        return frozenset(edge.right for edge in self.edges if edge.kind != "inner")

    def semi_joins_of(self, name: RelationName) -> tuple[JoinEdge, ...]:
        """The semi and anti edges whose rows of ``left`` are those of a relation, e.g. to reduce its scan.

        :param name: The name of the relation.
        :return: The semi and anti edges with ``left == name``, in the order of the graph.
        :raises ValueError: If the graph has no relation of this name; a graph of numbered relations has none.
        """
        self.relation_id(name)
        return tuple(
            edge for edge in self.edges if edge.kind != "inner" and edge.left == name
        )

    def join_tree(self, root: RelationName) -> JoinTree | None:
        """The join tree of the query if the query is acyclic, e.g. to reduce each relation by its children before it
        is joined with its parent (Yannakakis' algorithm).

        The tree spans the relations of the graph except the joined relations, linked by the edges of kind
        ``"inner"``, outer edges included, as they belong to the structure of the joins. A reduction must not cross an
        outer edge where it would drop rows of a preserved side: a row of ``a`` in ``a LEFT JOIN b`` stays without a
        partner in ``b``; the user of the tree checks the edge of each parent - child pair. Semi and anti edges are left
        out: their joined relation is read only by its edge, so it hangs off as a leaf and never closes a cycle. Join
        predicates are left out too: they are checked above the joins.

        The test is the GYO reduction (Graham; Yu and Özsoyoğlu): repeatedly remove an *ear*, a relation other than
        the root with at most one remaining neighbour, its *witness*, which becomes its parent. The graph is acyclic
        and connected iff only the root remains. On the hypergraph whose vertices are the (classes of equal) columns
        and whose edges are the relations, an ear is a relation whose columns shared with other relations all lie in
        one other relation; with one edge per pair of joined relations an ear is a leaf. The test is stricter than
        α-acyclicity: ``a.x = b.x AND b.x = c.x AND a.x = c.x`` is α-acyclic, but three edges between three relations
        here, so a cycle.

        :param root: The name of the relation at the root, e.g. the first relation of FROM.
        :return: The join tree, or None if the edges form a cycle or do not connect all relations.
        :raises ValueError: If the graph has no relation of this name (a graph of numbered relations has none), or the
            root is a joined relation.
        """
        self.relation_id(root)
        joined: frozenset[RelationName] = self.joined_relations
        if root in joined:
            raise ValueError(
                f"the root of a join tree is no joined relation, not {root}"
            )

        # the remaining neighbours of each relation, over the edges of kind "inner":
        relations: list[RelationName] = [
            node.name for node in self.nodes if node.name not in joined
        ]
        neighbours: dict[RelationName, set[RelationName]] = {
            name: set() for name in relations
        }
        for edge in self.edges:
            if edge.kind == "inner":
                neighbours[edge.left].add(edge.right)
                neighbours[edge.right].add(edge.left)

        # remove the ears, in node order, until only the root remains or no relation is an ear:
        parent: dict[RelationName, RelationName] = {}
        ears: Deque[RelationName] = deque(
            name for name in relations if name != root and len(neighbours[name]) <= 1
        )
        while ears:
            ear: RelationName = ears.popleft()
            if not neighbours[ear]:
                # an ear without witness while the root remains: not connected:
                return None
            witness: RelationName = neighbours[ear].pop()
            parent[ear] = witness
            neighbours[witness].discard(ear)
            if witness != root and len(neighbours[witness]) == 1:
                ears.append(witness)
        if len(parent) < len(relations) - 1:
            # the relations left over lie on a cycle or between the root and a cycle:
            return None
        return JoinTree(
            root, {name: parent[name] for name in relations if name != root}
        )

    @property
    def join_predicates(self) -> tuple[JoinPredicate, ...]:
        """The other predicates between two relations."""
        return self._join_predicates

    @property
    def post_join_filters(self) -> tuple[Predicate, ...]:
        """The conditions of WHERE that read a nullable relation (see :attr:`nullable_relations`), checked on the rows
        of all joins, where the columns of that relation may be NULL; empty without such conditions.

        E.g. ``o.id IS NULL`` of ``FROM c LEFT JOIN o ON c.id = o.customer_id WHERE o.id IS NULL`` keeps the customers
        without an order. Such a condition may read any number of relations; it joins none of them.
        """
        return self._post_join_filters

    @property
    def nullable_relations(self) -> frozenset[RelationName]:
        """The relations whose columns may be NULL: the right ends of the ``left_outer`` edges (the right table of a
        LEFT JOIN, the left table of a RIGHT JOIN) and both ends of the ``full_outer`` edges.

        The filters of the right end of a ``left_outer`` edge are the conjuncts of its ON condition that read only it;
        they apply before the join. Empty without an outer edge.
        """
        return self._nullable_relations

    @property
    def outputs(self) -> tuple[OutputColumn, ...]:
        """The columns of the result, in order."""
        return self._outputs

    @property
    def group_by(self) -> tuple[QualifiedColumn, ...]:
        """The group keys of GROUP BY, in order; empty without GROUP BY."""
        return self._group_by

    @property
    def having(self) -> tuple[Predicate, ...]:
        """The conjuncts of HAVING, checked per group; empty without HAVING."""
        return self._having

    @property
    def aggregates(self) -> tuple[AggregateCall, ...]:
        """The aggregate calls of the outputs, then of HAVING, each once (by its text), in the order they occur."""
        return self._aggregates

    @property
    def is_aggregated(self) -> bool:
        """Whether the query groups its rows: it has GROUP BY or an aggregate, so it gives one row per group.

        HAVING alone does not group, as in DuckDB: ``SELECT 1 AS one FROM orders o HAVING 1 = 1`` gives one row per
        row of ``orders``, and HAVING filters these rows. It still makes every column outside an aggregate a column
        that must be a group key, so such a query has only constant outputs and a constant HAVING.
        """
        return bool(self._group_by or self._aggregates)

    @property
    def order_by(self) -> tuple[SortKey, ...]:
        """The keys of ORDER BY, the most significant first; each names an output; empty without ORDER BY."""
        return self._order_by

    @property
    def limit(self) -> int | None:
        """The number of rows of LIMIT, 0 or larger; None without LIMIT."""
        return self._limit

    @property
    def distinct(self) -> bool:
        """Whether the query is a ``SELECT DISTINCT``, which keeps each different row of its outputs once.

        Its rows are those of the query without DISTINCT, each once: NULL equals NULL here, and so do all NaNs. A plan
        removes the repetitions after the grouping and the computed outputs, before ORDER BY and LIMIT.
        """
        return self._distinct

    @property
    def subqueries(self) -> tuple[QueryGraph, ...]:
        """The graphs of the scalar subqueries, subquery ``n`` at position ``n - 1``; empty without subqueries.

        Each has exactly one output and reads no column of this query, so it runs once, before this query, see
        :meth:`bind_subqueries`.
        """
        return self._subqueries

    @classmethod
    def of_query(
        cls,
        nodes: Iterable[Node],
        edges: Iterable[JoinEdge],
        join_predicates: Iterable[JoinPredicate],
        outputs: Iterable[OutputColumn],
        *,
        group_by: Iterable[QualifiedColumn] = (),
        having: Iterable[Predicate] = (),
        order_by: Iterable[SortKey] = (),
        limit: int | None = None,
        subqueries: Iterable[QueryGraph] = (),
        distinct: bool = False,
        post_join_filters: Iterable[Predicate] = (),
    ) -> QueryGraph:
        """Builds the graph of a query and checks that its parts fit together.

        :param nodes: The relations; the position of a node is its relation id.
        :param edges: The equalities between two relations, at most one edge per pair; an outer edge joins its right
            end by a LEFT OUTER JOIN, or both ends by a FULL OUTER JOIN.
        :param join_predicates: The other predicates between two relations.
        :param outputs: The columns of the result, in order; they may hold aggregate calls.
        :param group_by: The group keys of GROUP BY.
        :param having: The conjuncts of HAVING; they may hold aggregate calls.
        :param order_by: The keys of ORDER BY, the most significant first; the attribute of each is an output name.
        :param limit: The number of rows of LIMIT; None for no LIMIT.
        :param subqueries: The graphs of the scalar subqueries, subquery ``n`` at position ``n - 1``.
        :param distinct: Whether the query is a ``SELECT DISTINCT``, see :attr:`distinct`.
        :param post_join_filters: The conditions of WHERE that read a nullable relation, checked above all joins, see
            :attr:`post_join_filters`.
        :return: The graph; a pair that an edge and a join predicate (or several join predicates) connect is joined
            once.
        :raises ValueError: If there is no node or no output, a node name or output name repeats, an edge or join
            predicate names an unknown relation or has ``right`` before ``left`` in node order (allowed for a
            ``left_outer`` edge), two edges join the
            same pair, a column is not in the schema of its relation, an inner edge or a join predicate reads a
            nullable relation (see :attr:`nullable_relations`), a post-join filter reads none, a filter, join
            predicate, residual or post-join filter holds an aggregate, a group key repeats, two different aggregates
            have the same text, in an aggregated query or one with HAVING a column outside an aggregate is no group
            key, a sort key names no output, the limit is negative, a subquery has not exactly one output, a
            :class:`ScalarSubquery` has a number above the number of subqueries, or a joined relation of a semi or
            anti edge is read above its join (see :class:`JoinEdge`), e.g. by a post-join filter.
        :raises TypeError: If a part has the wrong type, e.g. a limit that is not exactly an ``int`` (a ``bool``), or
            ``distinct`` is no ``bool``.
        """
        if type(distinct) is not bool:
            raise TypeError(f"distinct is a bool, not {distinct!r}")
        node_tuple: tuple[Any, ...] = _tuple_of("the nodes", nodes)
        edge_tuple: tuple[Any, ...] = _tuple_of("the edges", edges)
        predicate_tuple: tuple[Any, ...] = _tuple_of(
            "the join_predicates", join_predicates
        )
        output_tuple: tuple[Any, ...] = _tuple_of("the outputs", outputs)
        group_tuple: tuple[Any, ...] = _tuple_of("the group keys", group_by)
        having_tuple: tuple[Any, ...] = _tuple_of("the having conjuncts", having)
        order_tuple: tuple[Any, ...] = _tuple_of("the sort keys", order_by)
        subquery_tuple: tuple[Any, ...] = _tuple_of("the subqueries", subqueries)
        post_join_tuple: tuple[Any, ...] = _tuple_of(
            "the post-join filters", post_join_filters
        )
        kinds: tuple[tuple[tuple[Any, ...], tuple[type, ...]], ...] = (
            (node_tuple, (RelationNode, DerivedTableNode)),
            (edge_tuple, (JoinEdge,)),
            (predicate_tuple, (JoinPredicate,)),
            (output_tuple, (OutputColumn,)),
            (group_tuple, (QualifiedColumn,)),
            (having_tuple, (Predicate,)),
            (order_tuple, (SortKey,)),
            (subquery_tuple, (QueryGraph,)),
            (post_join_tuple, (Predicate,)),
        )
        for parts, kind in kinds:
            for part in parts:
                if not isinstance(part, kind):
                    expected: str = " or ".join(k.__name__ for k in kind)
                    raise TypeError(f"expected {expected}, not {part!r}")

        # the nodes: at least one, no name twice:
        if len(node_tuple) == 0:
            raise ValueError("a query graph has at least one node")
        graph: QueryGraph = cls(len(node_tuple))
        graph._nodes = node_tuple
        graph._edges = edge_tuple
        graph._join_predicates = predicate_tuple
        graph._outputs = output_tuple
        graph._ids = {node.name: position for position, node in enumerate(graph.nodes)}
        if len(graph._ids) != len(graph.nodes):
            raise ValueError(
                f"a node name occurs twice: {[node.name for node in graph.nodes]}"
            )
        # also with the relations of derived tables, so the plan of a derived table can name its columns after it:
        everywhere: list[RelationName] = _relation_names_of(graph.nodes)
        if len(set(everywhere)) != len(everywhere):
            raise ValueError(
                f"a relation name occurs twice, counting the queries of derived tables: {everywhere}"
            )

        # the edges and join predicates: at most one edge per pair (in either direction), known ends, left before
        # right, columns in the schemas:
        pairs: list[frozenset[RelationName]] = [
            frozenset((edge.left, edge.right)) for edge in graph.edges
        ]
        if len(set(pairs)) != len(pairs):
            raise ValueError(
                "two edges join the same pair of relations: "
                f"{[(edge.left, edge.right) for edge in graph.edges]}"
            )
        for join in (*graph.edges, *graph.join_predicates):
            # the edge of a RIGHT JOIN goes from the kept relation, which comes later in FROM:
            if isinstance(join, JoinEdge) and join.left_outer:
                graph.relation_id(join.left)
                graph.relation_id(join.right)
            elif graph.relation_id(join.left) > graph.relation_id(join.right):
                raise ValueError(f"{join.left} comes after {join.right} in the nodes")
        for edge in graph.edges:
            for pair in edge.column_pairs:
                graph._check_columns(list(pair))
            for residual in edge.residuals:
                graph._check_columns(_qualified_columns(residual))
        for predicate in graph.join_predicates:
            graph._check_columns(_qualified_columns(predicate.predicate))
        graph._set_nullable_relations()
        graph._set_post_join_filters(post_join_tuple)

        # the outputs: at least one, no name twice, the columns they read in the schemas:
        if len(graph.outputs) == 0:
            raise ValueError("a query graph has at least one output column")
        names: list[str] = [output.name for output in graph.outputs]
        if len(set(names)) != len(names):
            raise ValueError(f"an output name occurs twice: {names}")
        for output in graph.outputs:
            graph._check_columns(_qualified_columns(output.value))

        # the joins: one per pair connected by an edge or a join predicate:
        joined: set[tuple[int, int]] = {
            (graph.relation_id(join.left), graph.relation_id(join.right))
            for join in (*graph.edges, *graph.join_predicates)
        }
        for left, right in sorted(joined):
            graph._join(left, right)

        graph._set_grouping(group_tuple, having_tuple)
        graph._set_order_and_limit(order_tuple, limit)
        graph._set_subqueries(subquery_tuple)
        graph._check_joined_relations()
        graph._distinct = distinct
        return graph

    def _set_subqueries(self, subqueries: tuple[QueryGraph, ...]) -> None:
        """Sets the scalar subqueries of a query graph and checks them.

        :param subqueries: The graphs of the subqueries.
        :raises ValueError: If a subquery has not exactly one output, or a :class:`ScalarSubquery` of the filters,
            residuals, join predicates, post-join filters, outputs or HAVING has a number above the number of
            subqueries.
        """
        for number, subquery in enumerate(subqueries, start=1):
            if len(subquery.outputs) != 1:
                raise ValueError(
                    f"subquery {number} returns {len(subquery.outputs)} columns instead of one"
                )
        for expression in self._expressions():
            for subquery in subqueries_in(expression):
                if subquery.number > len(subqueries):
                    raise ValueError(
                        f"{subquery} is no subquery of the graph, which has {len(subqueries)}"
                    )
        self._subqueries = subqueries

    def _expressions(self) -> list[Expression]:
        """The expressions of a query graph that may hold a scalar subquery: filters, residuals of edges, join
        predicates, post-join filters, outputs, HAVING.

        :return: The expressions, in this order.
        """
        expressions: list[Expression] = [
            predicate for node in self.nodes for predicate in node.filters
        ]
        expressions.extend(
            residual for edge in self.edges for residual in edge.residuals
        )
        expressions.extend(join.predicate for join in self.join_predicates)
        expressions.extend(self.post_join_filters)
        expressions.extend(output.value for output in self.outputs)
        expressions.extend(self.having)
        return expressions

    def derived_graphs(self) -> list[QueryGraph]:
        """The graphs of the queries of the derived tables, of each SELECT of their set operations, at any depth.

        The graphs of the scalar subqueries and their derived tables are not among them.

        :return: The graphs, each before those of its own derived tables.
        """
        graphs: list[QueryGraph] = []
        for node in self.nodes:
            if isinstance(node, DerivedTableNode):
                for graph in _branches_of(node.query):
                    graphs.append(graph)
                    graphs.extend(graph.derived_graphs())
        return graphs

    def with_derived_queries(
        self, transform: Callable[[QueryGraph], QueryGraph]
    ) -> QueryGraph:
        """The graph whose derived tables hold the transformed graphs of their queries, e.g. with the values of their
        scalar subqueries bound.

        :param transform: The function that gives the new graph of the query of a derived table, or of each SELECT of
            its set operation; it is applied to the derived tables of the graph itself only, not to deeper ones.
        :return: The new graph; the graph itself if it has no derived table.
        """
        if not any(isinstance(node, DerivedTableNode) for node in self.nodes):
            return self
        return self._rebuilt(
            [
                (
                    dataclasses.replace(node, query=_transformed(node.query, transform))
                    if isinstance(node, DerivedTableNode)
                    else node
                )
                for node in self.nodes
            ],
            lambda value: value,
            self.subqueries,
        )

    def bind_subqueries(self, values: Sequence[Any]) -> QueryGraph:
        """The graph in which every scalar subquery is replaced by its value, after the subqueries have run.

        E.g. the filter ``o.total > (subquery 1)`` becomes ``o.total > 42`` for the value 42. The new graph has no
        subqueries, so it can be planned and run as any other.

        :param values: The value of subquery ``n`` at position ``n - 1``: an ``int``, ``float``, ``str``, ``Decimal``
            or ``datetime.date`` becomes a :class:`Constant`, ``None`` (NULL, e.g. no row) a :class:`Null`.
        :return: The new graph.
        :raises ValueError: If there is not one value per subquery.
        :raises TypeError: If a value has a type that a :class:`Constant` refuses, e.g. ``bool``.
        """
        if len(values) != len(self.subqueries):
            raise ValueError(
                f"the graph has {len(self.subqueries)} subqueries, not {len(values)}"
            )
        return self._rebuilt(
            [
                dataclasses.replace(
                    node, filters=tuple(_bound(f, values) for f in node.filters)
                )
                for node in self.nodes
            ],
            lambda value: _bound(value, values),
            (),
        )

    def _rebuilt(
        self,
        nodes: Sequence[Node],
        change: Callable[[Any], Any],
        subqueries: Iterable[QueryGraph],
    ) -> QueryGraph:
        """The graph with other nodes, its residuals, join predicates, outputs, HAVING and post-join filters changed.

        :param nodes: The new nodes, in the order of the graph's.
        :param change: The function that changes each residual, join predicate, output value, conjunct of HAVING and
            post-join filter.
        :param subqueries: The scalar subqueries of the new graph.
        :return: The new graph, with the graph's group keys, order, limit and DISTINCT.
        """
        return QueryGraph.of_query(
            nodes,
            [
                dataclasses.replace(
                    edge, residuals=tuple(change(r) for r in edge.residuals)
                )
                for edge in self.edges
            ],
            [
                dataclasses.replace(join, predicate=change(join.predicate))
                for join in self.join_predicates
            ],
            [
                dataclasses.replace(output, value=change(output.value))
                for output in self.outputs
            ],
            group_by=self.group_by,
            having=[change(conjunct) for conjunct in self.having],
            order_by=self.order_by,
            limit=self.limit,
            subqueries=subqueries,
            distinct=self.distinct,
            post_join_filters=[
                change(condition) for condition in self.post_join_filters
            ],
        )

    def _set_post_join_filters(self, post_join_filters: tuple[Predicate, ...]) -> None:
        """Sets the post-join filters of a query graph and checks them, after the nullable relations are set.

        :param post_join_filters: The conditions of WHERE that read a nullable relation.
        :raises ValueError: If a condition reads no nullable relation, which would make it a filter, an edge or a join
            predicate, or a column that is not in the schema of its relation.
        """
        for condition in post_join_filters:
            self._check_columns(_qualified_columns(condition))
            if not relations_of(condition) & self.nullable_relations:
                raise ValueError(
                    f"the post-join filter {condition} reads no relation of an outer join"
                )
        self._post_join_filters = post_join_filters

    def _set_nullable_relations(self) -> None:
        """Sets the nullable relations, the ends that the outer edges pad with NULL, and checks how they are joined.

        A nullable relation is joined only by outer edges: the edges of its ON condition, and outer edges out of it to
        later nullable relations. An inner edge or a join predicate over it would be a condition of WHERE, which
        reads the row after the outer join, where its columns may be NULL: such a condition is a post-join filter (see
        :attr:`post_join_filters`). A semi or anti edge out of it reduces its
        rows before any join, e.g. ``a SEMI JOIN s ON … RIGHT JOIN r ON …``; a semi or anti edge into it would make it
        a joined relation, which the plan does not join by its outer edges.

        :raises ValueError: If an inner edge or a join predicate reads a nullable relation, or a semi or anti edge
            joins one.
        """
        nullable: frozenset[RelationName] = frozenset().union(
            *(edge.nullable_ends for edge in self.edges)
        )
        for edge in self.edges:
            if (
                edge.kind == "inner"
                and not edge.is_outer
                and {edge.left, edge.right} & nullable
            ):
                raise ValueError(
                    f"the {edge.kind} edge {edge.left} - {edge.right} reads a relation of an outer join"
                )
            if edge.kind != "inner" and edge.right in nullable:
                raise ValueError(
                    f"the {edge.kind} edge {edge.left} - {edge.right} joins a relation of an outer join"
                )
        for join in self.join_predicates:
            if {join.left, join.right} & nullable:
                raise ValueError(
                    f"the join predicate {join.predicate} reads a relation of an outer join"
                )
        self._nullable_relations = nullable

    def _check_joined_relations(self) -> None:
        """Checks that the joined relation of every semi or anti edge is read only by that edge and its own filters.

        A joined relation may itself be the left end of further semi or anti edges.

        :raises ValueError: If a relation is the joined relation of two semi or anti edges, or an inner edge, a join
            predicate, a post-join filter, an output, a group key or a conjunct of HAVING reads a joined relation.
        """
        joined: list[RelationName] = [
            edge.right for edge in self.edges if edge.kind != "inner"
        ]
        for name in joined:
            if joined.count(name) > 1:
                raise ValueError(
                    f"the relation {name} is the joined relation of two semi or anti edges"
                )
        # the parts of the graph above the semi and anti joins, each with the relations it reads:
        readers: list[tuple[str, frozenset[RelationName]]] = [
            (f"the edge {edge.left} - {edge.right}", frozenset((edge.left, edge.right)))
            for edge in self.edges
            if edge.kind == "inner"
        ]
        readers.extend(
            (f"the join predicate {join.predicate}", frozenset((join.left, join.right)))
            for join in self.join_predicates
        )
        readers.extend(
            (f"the post-join filter {condition}", relations_of(condition))
            for condition in self.post_join_filters
        )
        readers.extend(
            (f"the output {output.name}", relations_of(output.value))
            for output in self.outputs
        )
        readers.extend(
            (f"the group key {key}", frozenset((key.relation,)))
            for key in self.group_by
        )
        readers.extend(
            (f"the HAVING conjunct {conjunct}", relations_of(conjunct))
            for conjunct in self.having
        )
        for reader, relations in readers:
            for name in sorted(relations.intersection(joined)):
                raise ValueError(
                    f"{reader} reads {name}, whose columns are not visible above its semi or anti join"
                )

    def _set_order_and_limit(
        self, order_by: tuple[SortKey, ...], limit: int | None
    ) -> None:
        """Sets the keys of ORDER BY and the limit of a query graph and checks them.

        :param order_by: The sort keys, each naming an output.
        :param limit: The number of rows, or None.
        :raises ValueError: If a sort key names no output, or the limit is negative.
        :raises TypeError: If the limit is neither None nor exactly an ``int``.
        """
        names: set[str] = {output.name for output in self.outputs}
        for key in order_by:
            if key.attribute not in names:
                raise ValueError(
                    f"the sort key {key.attribute} names no output: {sorted(names)}"
                )
        # `type(...) is int` refuses bool, a subclass of int, as the Limit operator does:
        if limit is not None and type(limit) is not int:
            raise TypeError(f"a limit is an int, not {limit!r}")
        if limit is not None and limit < 0:
            raise ValueError(f"a limit is 0 or larger, not {limit}")
        self._order_by = order_by
        self._limit = limit

    def _set_grouping(
        self, group_by: tuple[QualifiedColumn, ...], having: tuple[Predicate, ...]
    ) -> None:
        """Sets the group keys, HAVING and the aggregates of a query graph and checks them as DuckDB does.

        :param group_by: The group keys.
        :param having: The conjuncts of HAVING.
        :raises ValueError: If a filter, join predicate, residual or post-join filter holds an aggregate, a group key
            repeats, a column
            is not in the schema of its relation, two different aggregates have the same text, or in an aggregated query or
            one with HAVING a column outside an aggregate is no group key.
        """
        # aggregates only above the grouping, not in the conditions of the rows:
        conditions: list[Predicate] = (
            [predicate for node in self.nodes for predicate in node.filters]
            + [join.predicate for join in self.join_predicates]
            + [residual for edge in self.edges for residual in edge.residuals]
            + list(self.post_join_filters)
        )
        for condition in conditions:
            if aggregates_in(condition):
                raise ValueError(f"WHERE cannot contain aggregates: {condition}")

        # the group keys, each once, and the columns of HAVING in the schemas:
        if len(set(group_by)) != len(group_by):
            raise ValueError(
                f"a group key occurs twice: {[str(key) for key in group_by]}"
            )
        self._check_columns(list(group_by))
        for conjunct in having:
            self._check_columns(_qualified_columns(conjunct))
        self._group_by = group_by
        self._having = having

        # the aggregates, each once by its text, which is the name of its column after the grouping:
        values: list[Expression] = [output.value for output in self.outputs]
        values.extend(having)
        by_text: dict[str, AggregateCall] = {}
        for value in values:
            for call in aggregates_in(value):
                known: AggregateCall = by_text.setdefault(str(call), call)
                if known != call:
                    raise ValueError(
                        f"two different aggregates are written alike: {known!r} and {call!r}"
                    )
        self._aggregates = tuple(by_text.values())

        # in an aggregated query or one with HAVING, every column outside an aggregate is a group key:
        if self.is_aggregated or having:
            keys: set[QualifiedColumn] = set(group_by)
            for value in values:
                for column in columns_outside_aggregates(value):
                    if column not in keys:
                        raise ValueError(
                            f"column {column} must appear in the GROUP BY clause or be used in an "
                            "aggregate function"
                        )

    def __len__(self) -> int:
        """Returns the number of relations (nodes) in the graph."""
        return len(self._adjacency_matrix)

    def __iter__(self) -> Iterator[int]:
        """Iterates over the relation ids (0 to n-1) of the graph."""
        return iter(range(len(self)))

    def add_join(self, left_relation: int, right_relation: int) -> None:
        """Adds a join between the left and the right relation of a graph of numbered relations.

        A relation may be joined with itself.

        :param left_relation: The id of the left relation.
        :param right_relation: The id of the right relation.
        :raises TypeError: If this is the graph of a query, whose joins come from its edges and join predicates.
        :raises ValueError: If a relation id is not part of the graph.
        """
        if self.nodes:
            raise TypeError(
                "the joins of the graph of a query come from its edges and join predicates"
            )
        self._join(left_relation, right_relation)

    def _join(self, left_relation: int, right_relation: int) -> None:
        """Joins two relations in ``adjacency_matrix``.

        :param left_relation: The id of the left relation.
        :param right_relation: The id of the right relation.
        :raises ValueError: If a relation id is not part of the graph.
        """
        if any(
            size >= len(self._adjacency_matrix)
            for size in [left_relation, right_relation]
        ):
            raise ValueError("A relation is not part of the join graph!")
        left_problem = Problem.get_problem_for_relation(left_relation, len(self))
        right_problem = Problem.get_problem_for_relation(right_relation, len(self))

        self._adjacency_matrix[left_relation] += right_problem
        self._adjacency_matrix[right_relation] += left_problem

    def are_connected(self, left: Problem, right: Problem) -> bool:
        """
        Checks whether the left and right problem are connected.
        :param left: The left problem.
        :param right: The right problem.
        :return: True, if the problems are connected, False if not.
        """
        # Get all problems that are connected with the left problem
        connected_with_left: Problem = left
        for problem in left:
            connected_with_left |= self._adjacency_matrix[problem.get_relation_id()]
        return (connected_with_left & right) != Problem()

    def is_connected(self, problem: Problem | None = None) -> bool:
        """Checks whether the relations of a problem are reachable from each other over the joins of the graph.

        :param problem: The problem to be checked; None for all relations of the graph.
        :return: True, if the problem is connected (a plan needs no cross product), False if not.
        :raises ValueError: If the problem is empty, e.g. all relations of a graph of no relation.
        """
        if problem is None:
            problem = Problem.get_problem_with_all_relations(self.number_of_relations)

        # Starting Singleton for the DFS
        visited: Problem = problem.get_least_significant_bit()

        # Use stack
        to_be_checked: Deque[int] = deque([visited.get_relation_id()])

        # Perform regular DFS
        while to_be_checked:
            next_relation: int = to_be_checked.pop()

            # Each neighbor is a singleton problem
            for neighbor in self._adjacency_matrix[next_relation] & problem:
                if not neighbor.intersects(visited):
                    visited |= neighbor
                    to_be_checked.append(neighbor.get_relation_id())

        # If all problems were visited, we know that the entire problem is connected
        return visited == problem

    def get_neighbors(self, s: Problem) -> Problem:
        """
        Get all neighbors of a given problem s (excluding s).
        :param s: The set whose neighbors are of interest.
        :return: The neighbors as problem.
        """
        # Start with empty problem
        neighbors: Problem = Problem.create_all_false_bit_sequence(
            self.number_of_relations
        )

        # Add each connected neighbor from all relations in S
        for problem in s:
            neighbors += self._adjacency_matrix[problem.get_relation_id()]

        # Remove S from neighbors given that they are already included
        return neighbors - s

    def _check_columns(self, columns: list[QualifiedColumn]) -> None:
        """Checks that every column names a node of this graph and a column of its schema.

        :param columns: The columns.
        :raises ValueError: If a relation or a column does not exist.
        """
        for column in columns:
            self.node(column.relation).check_column(column.column)

    def node(self, name: RelationName) -> Node:
        """The node of a relation name.

        :param name: The name of the relation.
        :return: The node.
        :raises ValueError: If the graph has no relation of this name; a graph of numbered relations has none.
        """
        return self.nodes[self.relation_id(name)]

    def relation_id(self, name: RelationName) -> int:
        """The relation id of a relation name, i.e. the position of its node.

        :param name: The name of the relation.
        :return: The relation id.
        :raises ValueError: If the graph has no relation of this name; a graph of numbered relations has none.
        """
        if name not in self._ids:
            raise ValueError(f"the query graph has no relation {name!r}")
        return self._ids[name]

    def name_of(self, relation_id: int) -> RelationName:
        """The relation name of a relation id, e.g. to read a plan that the enumerators return as relation ids.

        :param relation_id: The relation id.
        :return: The name of the relation.
        :raises ValueError: If this is a graph of numbered relations, which have no names.
        :raises IndexError: If there is no node at this position.
        """
        if not self.nodes:
            raise ValueError("the relations of this graph have no names")
        if not 0 <= relation_id < len(self.nodes):
            raise IndexError(f"the query graph has no relation id {relation_id}")
        return self.nodes[relation_id].name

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
        :raises ValueError: If a side names an unknown relation, or a relation is on both sides. A graph of numbered
            relations knows no name, so it refuses every side that is not empty and gives ``()`` for two empty sides.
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
        :raises ValueError: If a side names an unknown relation, or a relation is on both sides. A graph of numbered
            relations knows no name, so it refuses every side that is not empty and gives ``()`` for two empty sides.
        """
        left_set, right_set = self._check_cut(left, right)
        return tuple(
            predicate
            for predicate in self.join_predicates
            if _crosses(predicate.left, predicate.right, left_set, right_set)
        )

    def __str__(self) -> str:
        """The graph as text.

        A graph of numbered relations shows its relation ids and its joins, one line per pair ``i - j`` with
        ``i <= j`` (a relation joined with itself included), e.g.::

            relations: 0, 1, 2
            joins:
              0 - 1
              1 - 2

        The graph of a query shows one line per node, filter, edge, join predicate and output, and, only if set, per
        post-join filter (under ``after the joins:``), group key, conjunct of HAVING and sort key, the limit, and the
        text of each scalar subquery, indented; the outputs of a ``SELECT DISTINCT`` are headed ``outputs
        (distinct):``. An inner edge is written ``a - b``, an outer edge ``a - b (left outer)`` or ``a - b (full
        outer)``, a semi edge ``a ⋉ b`` and an anti edge ``a ▷ b``, e.g.::

            nodes:
              0 n1: shop.nation AS n1
                filter: n1.name = 'FRANCE'
              1 c: shop.customer AS c
              2 o: shop.orders AS o
            edges:
              n1 - c: n1.id = c.nation_id
              c ⋉ o: c.id = o.customer_id
            join predicates:
              (none)
            outputs:
              c.name AS customer
            order by:
              customer DESC
            limit: 10

        An output written without a name shows DuckDB's name after its internal one, e.g.
        ``sum(l.l_quantity) AS _col_5 (shown as sum(l_quantity))``.

        A derived table shows its columns and, indented below ``subquery:``, the graph of its query (or its set
        operation, see :meth:`SetOperation.__str__`), e.g.::

            nodes:
              0 t: (subquery) AS t(customer_id, s)
                subquery:
                  nodes:
                    0 o: shop.orders AS o
                  …
                filter: t.s > 10
        """
        if not self.nodes:
            return self._numbered_as_text()
        lines: list[str] = ["nodes:"]
        for position, node in enumerate(self.nodes):
            if isinstance(node, DerivedTableNode):
                lines.append(
                    f"  {position} {node.name}: (subquery) AS {node.sql_alias}({', '.join(node.columns)})"
                )
                lines.append("    subquery:")
                lines.extend(f"      {line}" for line in str(node.query).splitlines())
            else:
                lines.append(
                    f"  {position} {node.name}: {node.schema.namespace}.{node.schema.name} AS {node.sql_alias}"
                )
            lines.extend(f"    filter: {predicate}" for predicate in node.filters)
        lines.append("edges:")
        lines.extend(
            f"  {edge.left} {_EDGE_SYMBOLS[edge.kind]} {edge.right}{_outer_mark(edge)}: "
            f"{edge}"
            for edge in self.edges
        )
        if not self.edges:
            lines.append("  (none)")
        lines.append("join predicates:")
        lines.extend(
            f"  {join.left} - {join.right}: {join.predicate}"
            for join in self.join_predicates
        )
        if not self.join_predicates:
            lines.append("  (none)")
        if self.post_join_filters:
            lines.append("after the joins:")
            lines.extend(f"  {condition}" for condition in self.post_join_filters)
        if self.group_by:
            lines.append("group by:")
            lines.extend(f"  {key}" for key in self.group_by)
        if self.having:
            lines.append("having:")
            lines.extend(f"  {conjunct}" for conjunct in self.having)
        lines.append("outputs (distinct):" if self.distinct else "outputs:")
        lines.extend(
            f"  {output.value} AS {output.name}"
            + ("" if output.label is None else f" (shown as {output.label})")
            for output in self.outputs
        )
        if self.order_by:
            lines.append("order by:")
            lines.extend(
                f"  {key.attribute} {'DESC' if key.descending else 'ASC'}"
                for key in self.order_by
            )
        if self.limit is not None:
            lines.append(f"limit: {self.limit}")
        for number, subquery in enumerate(self.subqueries, start=1):
            lines.append(f"subquery {number}:")
            lines.extend(f"  {line}" for line in str(subquery).splitlines())
        return "\n".join(lines)

    def _numbered_as_text(self) -> str:
        """The relation ids and the joins of a graph of numbered relations as text, see :meth:`__str__`.

        :return: The text; ``(none)`` stands for no relation and for no join.
        """
        relations: str = ", ".join(str(relation_id) for relation_id in self) or "(none)"
        lines: list[str] = [f"relations: {relations}", "joins:"]
        lines.extend(
            f"  {left} - {right}"
            for left in self
            for right in sorted(self._adjacency_matrix[left].as_set())
            if left <= right
        )
        if len(lines) == 2:
            lines.append("  (none)")
        return "\n".join(lines)


def _outer_mark(edge: JoinEdge) -> str:
    """The mark of an outer edge in :meth:`QueryGraph.__str__`.

    :param edge: The edge.
    :return: `` (left outer)``, `` (full outer)``, or the empty string for any other edge.
    """
    if edge.full_outer:
        return " (full outer)"
    return " (left outer)" if edge.left_outer else ""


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


class QueryGraphFactory(ABC):
    """
    A simple, abstract factory class to create graphs of numbered relations following certain schemes.
    """

    @staticmethod
    @abstractmethod
    def construct_query_graph(num_nodes: int) -> QueryGraph:
        """
        Construct a graph of numbered relations following this factory's scheme.
        :param num_nodes: The number of relations in the graph.
        :return: The constructed graph.
        """


class ChainQueryFactory(QueryGraphFactory):
    """
    Creates a chain query of the given size.
    """

    @staticmethod
    def construct_query_graph(num_nodes: int) -> QueryGraph:
        """See :meth:`QueryGraphFactory.construct_query_graph`.

        Builds a chain query, joining each relation ``i`` with relation ``i + 1``.
        """

        chain_query = QueryGraph(num_nodes)

        for i in range(num_nodes - 1):
            chain_query.add_join(i, i + 1)

        return chain_query


class StarQueryFactory(QueryGraphFactory):
    """
    Creates a star query of the given size.
    """

    @staticmethod
    def construct_query_graph(num_nodes: int) -> QueryGraph:
        """See :meth:`QueryGraphFactory.construct_query_graph`.

        Builds a star query, joining the fact table (relation ``0``) with every
        other relation.
        """

        star_query = QueryGraph(num_nodes)

        for i in range(1, num_nodes):
            star_query.add_join(0, i)  # 0 is the fact table

        return star_query


class CycleQueryFactory(QueryGraphFactory):
    """
    Creates a cycle query of the given size.
    """

    @staticmethod
    def construct_query_graph(num_nodes: int) -> QueryGraph:
        """See :meth:`QueryGraphFactory.construct_query_graph`.

        Builds a cycle query, i.e., a chain query with an additional edge closing
        the last relation back to the first.
        """
        cycle_query = ChainQueryFactory.construct_query_graph(num_nodes)

        # A cycle is just a chain with an additional edge
        cycle_query.add_join(num_nodes - 1, 0)
        return cycle_query


class CliqueQueryFactory(QueryGraphFactory):
    """
    Creates a clique query of the given size.
    """

    @staticmethod
    def construct_query_graph(num_nodes: int) -> QueryGraph:
        """See :meth:`QueryGraphFactory.construct_query_graph`.

        Builds a clique query, joining every relation with every relation
        (self-joins included).
        """

        clique_query = QueryGraph(num_nodes)

        for tup in itertools.product(range(num_nodes), range(num_nodes)):
            clique_query.add_join(tup[0], tup[1])

        return clique_query
