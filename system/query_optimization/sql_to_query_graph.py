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
"""From SQL text to a query graph, for select-project-join queries with grouping, order and limit: ``SELECT outputs
FROM tables WHERE condition GROUP BY columns HAVING condition ORDER BY outputs LIMIT n``; a table in FROM may be a
derived table, ``(SELECT …) AS name``, which is translated into a query graph of its own. ``WITH r AS (SELECT …)``
at the start of the query names a query, and every reference to ``r`` is translated as a derived table. A set
operation (``UNION``, ``EXCEPT``, ``INTERSECT``, each with or without ``ALL``) is the query of a derived table, too.

sqlglot parses the text, lower-cases the identifiers (as DuckDB does) and resolves every column to its table; the
translation into a :class:`QueryGraph` is done here. Every sqlglot node type that is not listed here is refused, so
SQL that cannot be translated yet never slips through silently.

Arithmetic on constants is folded with DuckDB's types, so a folded constant equals what DuckDB computes: ``+ - *`` of
integers give an ``int``, with a number that has a point a ``Decimal``; ``/`` and any number written with an exponent
(``1e2``) give a ``float``, as DuckDB's DOUBLE. Arithmetic over columns becomes an expression tree (``Add``, ``Sub``,
``Mul``, ``Div``, ``Neg``), which computes with the same types when the plan runs. The aggregates ``count``, ``sum``,
``avg``, ``min`` and ``max``, also over DISTINCT values (``sum(DISTINCT x)``), become
:class:`~system.query_processing.expressions.AggregateCall`, in the outputs and in HAVING. ``SELECT DISTINCT`` keeps
each different row once, see :attr:`~system.query_optimization.query_graph.QueryGraph.distinct`. ORDER BY sorts by
outputs, named by their name, their number or their value; LIMIT takes an integer. ``extract(year FROM date)`` becomes
:class:`~system.query_processing.expressions.ExtractYear`. The string functions ``substring``, ``trim``, ``upper``,
``lower``, ``position``, ``char_length`` (``length``) and ``||`` become the expressions of the same names, e.g.
:class:`~system.query_processing.expressions.Substring`, and ``LIKE`` takes any strings and an ``ESCAPE``. A scalar
subquery ``(SELECT one value FROM …)`` in the SELECT list, WHERE or HAVING that reads no column of the outer query gets
a graph of its own and becomes a :class:`~system.query_optimization.query_graph.ScalarSubquery` of the outer graph,
which runs it before the outer query; one of a derived table is a subquery of the derived table's graph.
``[INNER] JOIN … ON`` and ``CROSS JOIN`` are translated as a comma with the ON condition in WHERE.
``LEFT [OUTER] JOIN … ON`` becomes outer edges, whose right tables may hold NULL. A table of FROM may be
followed by ``SEMI JOIN t ON condition`` and ``ANTI JOIN t ON condition``, which become semi and anti edges of the
graph, and so do the conjuncts ``x IN (SELECT …)`` and ``x NOT IN (SELECT …)`` of WHERE. A conjunct ``EXISTS (SELECT … FROM t WHERE condition)`` of
WHERE, whose condition correlates ``t`` with one table of the query by an equality of columns, becomes a semi edge,
``NOT EXISTS (…)`` an anti edge: the simple case of unnesting by Neumann and Kemper, "Unnesting Arbitrary Queries"
(BTW 2015). A correlated scalar subquery in WHERE or in the SELECT list, correlated by equalities of columns, is
unnested before the translation into a derived table grouped by its key and joined to the query, see
:func:`~system.query_optimization.unnesting.unnest_correlated_subqueries`.
"""

from __future__ import annotations

import dataclasses
import datetime
import functools
import math
import re
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Callable, Iterator, Literal, cast

import duckdb
import sqlglot
from sqlglot import Token, TokenType, exp
from sqlglot.errors import OptimizeError, SqlglotError
from sqlglot.optimizer.normalize_identifiers import normalize_identifiers
from sqlglot.optimizer.qualify import qualify

from system.catalog import catalog
from system.catalog.schema import CATALOG_NAMESPACE, TableSchema, check_name
from system.catalog.schema_checking_store import SchemaCheckingStore
from system.catalog.types import DATE, INT, VARCHAR, ColumnType, TypeKind
from system.query_optimization.query_graph import (
    DerivedTableNode,
    JoinEdge,
    JoinKind,
    JoinPredicate,
    Node,
    OutputColumn,
    QueryGraph,
    RelationName,
    RelationNames,
    RelationNode,
    ScalarSubquery,
    SetOperation,
    SetOperator,
    columns_outside_aggregates,
    relations_of,
)
from system.query_optimization.unnesting import (
    NOT_UNNESTED,
    is_comma,
    nullable_aliases,
    unnest_correlated_subqueries,
)
from system.query_processing import arithmetic, strings
from system.query_processing.arithmetic import DECIMAL_DIGITS, Number
from system.query_processing.expressions import (
    Add,
    AggregateCall,
    AggregateFunction,
    And,
    Case,
    CharLength,
    Concat,
    Constant,
    Div,
    Eq,
    Expression,
    ExtractYear,
    Gt,
    Gte,
    IsNull,
    Like,
    Lower,
    Lt,
    Lte,
    LTrim,
    Mul,
    Ne,
    Neg,
    Not,
    Null,
    Or,
    Position,
    Predicate,
    QualifiedColumn,
    RTrim,
    Sub,
    Substring,
    Trim,
    Upper,
    Value,
    aggregates_in,
)
from system.query_processing.operators import SortKey

# the comparisons of sqlglot and the predicates they become:
_COMPARISONS: dict[type[exp.Expr], Callable[[Value, Value], Predicate]] = {
    exp.EQ: Eq,
    exp.NEQ: Ne,
    exp.LT: Lt,
    exp.LTE: Lte,
    exp.GT: Gt,
    exp.GTE: Gte,
}

# the arguments that a node of the query's structure may have; any other argument (OFFSET, QUALIFY, TABLESAMPLE,
# a third name part, * EXCLUDE, …) is refused:
_ALLOWED_ARGUMENTS: dict[type[exp.Expr], frozenset[str]] = {
    exp.Select: frozenset(
        {
            "expressions",
            "distinct",
            "from_",
            "joins",
            "where",
            "group",
            "having",
            "order",
            "limit",
        }
    ),
    exp.Group: frozenset({"expressions"}),
    exp.Order: frozenset({"expressions"}),
    exp.Ordered: frozenset({"this", "desc", "nulls_first"}),
    exp.Limit: frozenset({"expression"}),
    exp.Having: frozenset({"this"}),
    exp.From: frozenset({"this"}),
    exp.Join: frozenset({"this", "side", "kind", "on"}),
    exp.Table: frozenset({"this", "db", "alias"}),
    exp.TableAlias: frozenset({"this"}),
    exp.Alias: frozenset({"this", "alias"}),
    exp.Star: frozenset(),
    exp.Column: frozenset({"this", "table"}),
}

# the SQL words of arguments of the structure, for the message of a refusal; others are named by their key:
_ARGUMENT_WORDS: dict[str, str] = {
    "catalog": "a three-part table name",
    "sample": "TABLESAMPLE",
    "locks": "FOR UPDATE",
    "except_": "* EXCLUDE",
    "replace": "* REPLACE",
    "columns": "column aliases of a table",
}

# the largest integer literal of DuckDB (HUGEINT); a larger one is a DOUBLE:
_LARGEST_INTEGER: int = 2**127 - 1

# the largest LIMIT of DuckDB, which takes the limit as a BIGINT:
_LARGEST_LIMIT: int = 2**63 - 1

# the digits of a string that DuckDB casts to an integer, maybe with single underscores between:
_DIGITS: str = "[0-9]+(?:_[0-9]+)*"

# a string that DuckDB casts to a decimal number, after the whitespace around it is removed, e.g. '-1.5e0':
_DECIMAL_STRING_PATTERN: re.Pattern[str] = re.compile(
    f"[+-]?(?:{_DIGITS}(?:[.](?:{_DIGITS})?)?|[.]{_DIGITS})(?:[eE][+-]?{_DIGITS})?"
)

# a string that DuckDB may cast to a hexadecimal or binary number, e.g. '0x1f' or '0b101', without sign and whitespace:
_BASED_INTEGER_PATTERN: re.Pattern[str] = re.compile("0[xX][0-9a-fA-F_]+|0[bB][01_]+")

# the whitespace that DuckDB removes around a string it casts to a number:
_ASCII_WHITESPACE: str = " \t\n\v\f\r"

# the tokens after which a plus is unary in an output that _duckdb_name names, see _select_items_with_hidden_tokens:
_BEFORE_UNARY_PLUS: frozenset[TokenType] = frozenset(
    {
        TokenType.SELECT,
        TokenType.COMMA,
        TokenType.L_PAREN,
        TokenType.DISTINCT,
        TokenType.ALL,
        TokenType.PLUS,
        TokenType.DASH,
        TokenType.STAR,
        TokenType.SLASH,
    }
)

# the tokens that may stand at the start of an item of ORDER BY before a unary plus, see :func:`_unary_plus_items`:
_SIGNS: frozenset[TokenType] = frozenset(
    {TokenType.L_PAREN, TokenType.DASH, TokenType.PLUS}
)

# the tokens that open and close a nesting, and those that end the items of ORDER BY, see :func:`_unary_plus_items`:
_OPENING: frozenset[TokenType] = frozenset(
    {TokenType.L_PAREN, TokenType.L_BRACKET, TokenType.L_BRACE}
)
_CLOSING: frozenset[TokenType] = frozenset(
    {TokenType.R_PAREN, TokenType.R_BRACKET, TokenType.R_BRACE}
)
_ORDER_BY_ENDS: frozenset[TokenType] = frozenset(
    {TokenType.LIMIT, TokenType.OFFSET, TokenType.FETCH, TokenType.SEMICOLON}
)

# the tokens that end the SELECT list outside of any parentheses, see _select_items_with_hidden_tokens:
_SELECT_LIST_ENDS: frozenset[TokenType] = _ORDER_BY_ENDS | frozenset(
    {
        TokenType.FROM,
        TokenType.WHERE,
        TokenType.GROUP_BY,
        TokenType.HAVING,
        TokenType.WINDOW,
        TokenType.QUALIFY,
        TokenType.ORDER_BY,
    }
)

# the date arithmetic DuckDB accepts, as (operator, kind of left, kind of right); see _date_operand_kind:
_DATE_ARITHMETIC: frozenset[tuple[str, str, str]] = frozenset(
    {
        ("+", "date", "integer"),
        ("+", "integer", "date"),
        ("+", "date", "interval"),
        ("+", "interval", "date"),
        ("+", "interval", "interval"),
        ("-", "date", "integer"),
        ("-", "date", "date"),
        ("-", "date", "interval"),
        ("-", "interval", "interval"),
        # DuckDB casts the string literal to a DATE or an INTERVAL, e.g. '2024-01-02' - o.order_date is 1:
        ("-", "string literal", "date"),
        ("-", "interval", "string literal"),
    }
)

# a date literal as DuckDB writes it; DuckDB's CAST accepts a few more forms (e.g. 2024-1-5), which are refused here:
_DATE_PATTERN: re.Pattern[str] = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")

#: the value of a constant of SQL:
type _ConstantValue = int | Decimal | float | str | datetime.date

# the folding of each arithmetic operator of SQL:
_FOLDINGS: dict[str, Callable[[Number, Number], Number]] = {
    "+": arithmetic.add,
    "-": arithmetic.sub,
    "*": arithmetic.mul,
    "/": arithmetic.div,
}

# the operator of each arithmetic node of sqlglot:
_OPERATORS: dict[type[exp.Expr], str] = {
    exp.Add: "+",
    exp.Sub: "-",
    exp.Mul: "*",
    exp.Div: "/",
}

# the expression tree of each arithmetic operator of SQL, for arithmetic over columns:
_ARITHMETIC: dict[str, Callable[[Value, Value], Value]] = {
    "+": Add,
    "-": Sub,
    "*": Mul,
    "/": Div,
}

# the key in the meta data of sqlglot's node of a computed output without a name that holds DuckDB's name for it:
_DUCKDB_NAME: str = "duckdb_name"

# the aggregate functions of sqlglot and the functions they become:
_AGGREGATES: dict[type[exp.Expr], AggregateFunction] = {
    exp.Count: "count",
    exp.Sum: "sum",
    exp.Avg: "avg",
    exp.Min: "min",
    exp.Max: "max",
}

# the forms of GROUP BY that are not translated, by the node of sqlglot that a key of GROUP BY is:
_GROUPING_FORMS: dict[type[exp.Expr], str] = {
    exp.Rollup: "ROLLUP",
    exp.Cube: "CUBE",
    exp.GroupingSets: "GROUPING SETS",
    exp.Tuple: "GROUP BY ()",
}

# the clauses in which a scalar subquery is not translated, by their node of sqlglot:
_CLAUSES_WITHOUT_SUBQUERIES: dict[type[exp.Expr], str] = {
    exp.Group: "GROUP BY",
    exp.Order: "ORDER BY",
    exp.Limit: "LIMIT",
}

#: the pattern of an output name, for the message of a refusal:
_NAME_PATTERN: str = "[a-z_][a-z0-9_]*"

# the namespace of the placeholder tables that stand for derived tables when sqlglot qualifies a query; it has a
# space, so it is no namespace of the catalog:
_DERIVED_NAMESPACE: str = "derived table"

#: the construct of the refusal of a derived table that reads a relation of an enclosing FROM:
_LATERAL: str = "a correlated derived table (LATERAL)"

# the key in the meta data of the SELECT of a derived table under which _prepare keeps its prepared scalar subqueries:
_SUBQUERIES: str = "prepared_subqueries"

# the key in the meta data of sqlglot's node of a SELECT that _wrap_set_operations puts around a set operation:
# "statement" around the set operation of the statement, "subquery" around one of a scalar or IN subquery:
_WRAPPED: str = "wrapped_set_operation"

# the operators of sqlglot's set operations:
_SET_OPERATORS: dict[type[exp.Expr], SetOperator] = {
    exp.Union: "union",
    exp.Except: "except",
    exp.Intersect: "intersect",
}

# the clauses that a set operation or its parentheses may carry, which apply to the whole set operation, by key:
_MODIFIERS: dict[str, str] = {"order": "ORDER BY", "limit": "LIMIT", "offset": "OFFSET"}

# the units of extract that DuckDB reads as the year, in lower case:
_YEAR_UNITS: frozenset[str] = frozenset({"year", "years", "y", "yr", "yrs"})

# the string functions of sqlglot that are translated, with the arguments each may have; sqlglot reads
# substring/substr, trim/ltrim/rtrim, upper/ucase, lower/lcase, position/strpos/instr and
# length/len/char_length/character_length into them, and ``||`` into DPipe:
_STRING_FUNCTION_ARGUMENTS: dict[type[exp.Expr], frozenset[str]] = {
    exp.Substring: frozenset({"this", "start", "length"}),
    exp.Trim: frozenset({"this", "expression", "position"}),
    exp.Upper: frozenset({"this"}),
    exp.Lower: frozenset({"this"}),
    exp.StrPosition: frozenset({"this", "substr"}),
    exp.Length: frozenset({"this"}),
    exp.DPipe: frozenset({"this", "expression", "safe"}),
}

# the expressions of the string functions whose value is a string, and those whose value is an integer (a BIGINT):
_STRING_VALUES: tuple[type[Value], ...] = (
    Substring,
    Trim,
    LTrim,
    RTrim,
    Upper,
    Lower,
    Concat,
)
_STRING_INTEGERS: tuple[type[Value], ...] = (CharLength, Position)

# the functions that sqlglot reads as a string function, but DuckDB does not have:
_FUNCTIONS_DUCKDB_LACKS: dict[str, str] = {
    "locate": "write position(x IN s)",
    "charindex": "write position(x IN s)",
}

# the largest integer that DuckDB's BIGINT holds, the type of the start and length of substring:
_LARGEST_BIGINT: int = 2**63 - 1


class UnsupportedSQLError(ValueError):
    """Valid SQL that cannot be translated into a query graph yet, e.g. a query with OFFSET."""

    def __init__(self, construct: str, detail: str = ""):
        """Create the error for an SQL construct.

        :param construct: The construct, e.g. ``"OFFSET"``.
        :param detail: Further explanation, appended to the message.
        """
        message: str = (
            f"{construct} is not supported: only SELECT outputs FROM tables or derived tables WHERE condition "
            "GROUP BY columns HAVING condition ORDER BY outputs LIMIT n is translated"
        )
        super().__init__(f"{message}; {detail}" if detail else message)
        #: the construct that is not supported, e.g. ``"OFFSET"``:
        self.construct: str = construct


@dataclass(frozen=True)
class _DerivedColumn:
    """A column of a derived table, with what the checks of the outer query need to know of its type."""

    #: the name of the column in the outer query:
    name: str
    #: its type if the catalog can name it (a column, a constant, ``extract``, ``count``, ``min`` or ``max`` of
    #: them); None for a number of another type, e.g. arithmetic (a DECIMAL of any precision or a DOUBLE) or ``sum``:
    type: ColumnType | None
    #: its kind as an operand of date arithmetic, see :func:`_date_operand_kind`:
    operand_kind: str
    #: for a number whose type the catalog cannot name, its DuckDB type, which decides the type of a CASE over it;
    #: else None:
    number_type: _NumberType | None = None
    #: whether it may hold NULL, see :func:`_may_be_null`, e.g. a column of the right table of a LEFT JOIN:
    may_be_null: bool = False


@dataclass(frozen=True)
class _DerivedSchema:
    """The schema of a derived table: the graph of its query and its columns, read like the schema of a table."""

    #: the placeholder namespace of every derived table, under which sqlglot finds its columns:
    namespace: str
    #: the name of the relation, also the name of its placeholder table:
    name: RelationName
    #: the graph of the query of the derived table, or its set operation:
    query: QueryGraph | SetOperation
    #: the columns, one per output of the query:
    columns: tuple[_DerivedColumn, ...]

    def column(self, name: str) -> _DerivedColumn:
        """The column of a name.

        :param name: The name of the column.
        :return: The column.
        :raises ValueError: If the derived table has no column of this name.
        """
        for column in self.columns:
            if column.name == name:
                return column
        raise ValueError(f"the derived table {self.name} has no column {name!r}")


@dataclass(frozen=True)
class _Relations:
    """The relations of a query: the name of every SQL alias and the schema of every name."""

    #: the graph-wide name of every alias of the FROM clause:
    names: dict[str, RelationName]
    #: the schema of every relation name, a table or a derived table, in the order of the FROM clause:
    schemas: dict[RelationName, TableSchema | _DerivedSchema]
    #: the kind of the value of every scalar subquery (see :func:`_kind`), subquery ``n`` at position ``n - 1``:
    subquery_kinds: tuple[str, ...] = ()
    #: the DuckDB type of the value of every scalar subquery that is a number or NULL (see :func:`_number_type`), else
    #: None, subquery ``n`` at position ``n - 1``:
    subquery_number_types: tuple[_NumberType | None, ...] = ()
    #: the type of the value of every scalar subquery that the catalog can name (see :func:`_output_type`), else None,
    #: subquery ``n`` at position ``n - 1``:
    subquery_types: tuple[ColumnType | None, ...] = ()
    #: the joined relations of SEMI and ANTI JOINs and of IN subqueries and the tables of EXISTS, whose columns only
    #: their ON or their subquery sees:
    joined: frozenset[RelationName] = frozenset()

    def visible(self) -> _Relations:
        """The relations whose columns the query sees outside the ON of a SEMI or ANTI JOIN and outside EXISTS.

        :return: The relations without the joined relations of SEMI and ANTI JOINs and the tables of EXISTS.
        """
        return dataclasses.replace(
            self,
            names={a: n for a, n in self.names.items() if n not in self.joined},
            schemas={n: s for n, s in self.schemas.items() if n not in self.joined},
            joined=frozenset(),
        )

    def position(self, name: RelationName) -> int:
        """The position of a relation in the FROM clause, which is its position in the nodes of the graph.

        :param name: The name of the relation.
        :return: The position.
        """
        return list(self.schemas).index(name)


@dataclass(frozen=True)
class _Prepared:
    """A SELECT that has passed every check before the lookup of its tables, with its scalar subqueries taken out."""

    #: the SELECT, in which scalar subquery ``n`` is the placeholder ``$n``:
    tree: exp.Select
    #: the number of rows of LIMIT, or None:
    limit: int | None
    #: the scalar subqueries, subquery ``n`` at position ``n - 1``:
    subqueries: tuple[_Prepared, ...]
    #: whether the SELECT is a subquery with a single output that is neither a column nor named, e.g.
    #: ``sum(…) * 0.0001`` of TPC-H Q11; it gets the name ``value`` once its names are resolved:
    unnamed_output: bool = False


@dataclass(frozen=True)
class _SemiJoin:
    """A ``SEMI JOIN`` or ``ANTI JOIN`` of the FROM clause, taken out of the SELECT so the query does not see it."""

    #: ``"semi"`` or ``"anti"``:
    kind: JoinKind
    #: the table on its left, whose rows it keeps, as written in FROM with its namespace:
    outer: exp.Table
    #: the joined table, as written in FROM with its namespace:
    joined: exp.Table
    #: the condition of its ON, as written:
    on: exp.Expr

    @property
    def words(self) -> str:
        """The SQL words of the join with an article, for a message: ``a SEMI JOIN`` or ``an ANTI JOIN``."""
        return "a SEMI JOIN" if self.kind == "semi" else "an ANTI JOIN"


@dataclass(frozen=True)
class _InSubquery:
    """A conjunct ``x IN (SELECT …)`` or ``x NOT IN (SELECT …)`` of WHERE, which becomes a semi or anti join."""

    #: the conjunct, as it stands in the tree of the query (maybe ``NOT``), without the parentheses around it:
    conjunct: exp.Expr
    #: the IN of the conjunct, whose ``this`` is ``x``:
    node: exp.In
    #: the subquery:
    select: exp.Select
    #: whether the conjunct is ``x NOT IN (SELECT …)`` (also written ``NOT (x IN (SELECT …))``):
    negated: bool


@dataclass(frozen=True)
class _Exists:
    """A conjunct ``EXISTS (subquery)`` or ``NOT EXISTS (subquery)`` of WHERE, taken out of the qualified WHERE."""

    #: ``"semi"`` for EXISTS, ``"anti"`` for NOT EXISTS:
    kind: JoinKind
    #: the SELECT of the subquery, qualified:
    select: exp.Select

    @property
    def table(self) -> exp.Table:
        """The one table of the subquery's FROM."""
        return self.select.args["from_"].this

    @property
    def words(self) -> str:
        """The SQL words of the conjunct with an article, for a message: ``an EXISTS`` or ``a NOT EXISTS``."""
        return "an EXISTS" if self.kind == "semi" else "a NOT EXISTS"


def sql_to_query_graph(
    sql: str, store: SchemaCheckingStore, TA_id: int | None, namespace: str
) -> QueryGraph:
    """Translates a select-project-join query, maybe with grouping, order and limit, into its query graph.

    The query is ``SELECT outputs FROM t1 a, t2 b, … WHERE condition GROUP BY columns HAVING condition ORDER BY
    outputs LIMIT n``, all clauses after FROM optional. An output is a column, a constant, an aggregate
    (``count(*)``, ``count``, ``sum``, ``avg``, ``min``, ``max`` over such a value) or arithmetic (``+ - * /``, unary
    minus) over them; an output without a name with AS gets DuckDB's name. GROUP BY lists columns, also by their number
    or output name; HAVING is a condition over group keys and aggregates, translated into conjuncts as WHERE is.
    ORDER BY lists outputs, ASC or DESC, by their number, their name or an expression equal to their value (see
    :func:`_sort_keys`); LIMIT is an integer. A table of FROM may be joined by ``LEFT|RIGHT|FULL [OUTER] JOIN r ON
    condition``, whose condition becomes outer edges and filters (see :func:`_outer_joins`), and by ``[INNER] JOIN r ON
    condition`` and ``CROSS JOIN r``, which are ``, r`` with the condition in WHERE (see
    :func:`_inner_join_conditions`). Every conjunct of the
    condition that reads one relation becomes a filter of its node, an equality of two columns of two relations a join
    edge, any other conjunct over two relations (also one with arithmetic) a join predicate. ``BETWEEN`` becomes two
    comparisons, ``IN (list)`` an OR of equalities, and arithmetic on numbers is folded into a constant with DuckDB's
    types. Conjuncts common to all branches of an OR are pulled out of it. A scalar subquery ``(SELECT one value FROM
    …)`` in an output, WHERE or HAVING that reads no column of the outer query is translated the same way into a graph
    of its own, see
    :attr:`QueryGraph.subqueries`. A correlated one in WHERE whose correlation is a conjunction of equalities of a
    column of the subquery with a column of the query becomes a joined derived table first, see
    :func:`~system.query_optimization.unnesting.unnest_correlated_subqueries`.

    A table of FROM may be followed by ``SEMI JOIN t ON condition`` and ``ANTI JOIN t ON condition``, as in DuckDB:
    only the ON sees the columns of the joined table ``t``. Its condition is translated as WHERE is; a conjunct that
    reads only ``t`` becomes a filter of its node, an equality of a column of each side a column pair of the semi or
    anti edge from the table on the left to ``t``; any other conjunct over both tables, also one that reads only the
    table on the left, a residual of the edge.

    A conjunct ``EXISTS (SELECT … FROM t WHERE condition)`` of WHERE becomes a semi edge from the one table of the query
    that the condition reads to ``t``, ``NOT EXISTS (…)`` an anti edge; its condition is sorted as the ON of a SEMI or
    ANTI JOIN, so it needs an equality of a column of each table. Its SELECT list is not read.

    A conjunct ``x IN (SELECT y FROM t WHERE condition)`` of WHERE, with a column ``x``, is translated as
    ``SEMI JOIN t ON x = y AND condition`` from the table of ``x``, and ``x NOT IN (…)`` as an ANTI JOIN. The subquery
    may read columns of the table of ``x`` (it is correlated with it), which the ON sees, too; its names are resolved
    in its own tables first, as in DuckDB.
    A subquery with GROUP BY or HAVING, over several tables or with an output that is no column is the derived table
    ``unnamed_subquery`` that the join reads, see :func:`_read_rows_from_derived_table`. An aggregate over DISTINCT
    values, e.g. ``count(DISTINCT x)`` or ``sum(DISTINCT x)``, aggregates the different values of ``x``.

    ``SELECT DISTINCT`` keeps each different row of the outputs once (see :attr:`QueryGraph.distinct`), also in a
    derived table, a common table expression and a scalar subquery; in an IN subquery that becomes a semi or anti join
    and in EXISTS it changes no row. ``DISTINCT ON (…)`` is refused.

    ``WITH r AS (SELECT …), … SELECT …`` names queries, common table expressions; each reference to one, also in a
    subquery or in another common table expression, is translated as the derived table ``(SELECT …) AS r``, see
    :func:`_inline_common_table_expressions`.

    A set operation, ``A UNION [ALL] B``, ``EXCEPT [ALL]`` or ``INTERSECT [ALL]``, is the query of a derived table
    (a :class:`SetOperation`); a statement that is one, and one in ``x IN (…)`` or in a scalar subquery, is first
    rewritten to ``SELECT * FROM (…) AS unnamed_subquery``, see :func:`_wrap_set_operations`. Each set operation
    converts a side to the common number type of its two sides, as DuckDB does.

    :param sql: The query, in DuckDB's dialect.
    :param store: The store whose catalog has the tables.
    :param TA_id: The transaction the tables are looked up in; None reads in a transaction of its own, which needs
        a store with autocommit.
    :param namespace: The namespace of a table that is written without one, e.g. ``tpch``.
    :return: The query graph.
    :raises UnsupportedSQLError: If the query is valid SQL that cannot be translated yet, e.g. a correlated subquery;
        ``construct`` names it.
    :raises ValueError: If the SQL is invalid: a parse error, no or several statements, two common table expressions
        of one name or a circular reference among them, an unknown table or column
        (also a column of a table joined by SEMI or ANTI JOIN outside its ON or of the table of EXISTS outside its
        subquery), an invalid SEMI or ANTI JOIN, an IN subquery with more than one output, an aggregate over columns
        of the query only in the SELECT list of EXISTS,
        an ambiguous column, a duplicate or malformed alias, the namespace ``catalog``, ``*`` inside an expression, a
        literal or column of the wrong type (e.g. a VARCHAR column in arithmetic or in ``sum``, a number in ``upper``,
        a DECIMAL as the start of ``substring``), an escape of LIKE of more than one byte, a call of ``locate``, an
        invalid date, an
        integer too large for a ``float`` in a computation with a ``float``, an aggregate in WHERE, ON or GROUP BY or
        inside another aggregate, a join without the condition it needs (``a LEFT JOIN r``, ``a JOIN r``), an ON
        condition of an outer join that reads a table outside its FROM item, one of an inner join that reads a later
        table, ``count`` with two arguments, a GROUP BY or ORDER BY number out of range, a literal in ORDER
        BY that is no integer, a LIMIT that DuckDB rejects (negative or beyond a BIGINT, also after rounding, a column,
        an aggregate), in a query that groups its rows a column (also of ORDER BY) that is neither a group key nor
        inside an aggregate, a subquery of more than one column, the sides of a set operation with different numbers
        of columns or with a number next to a date, or ``UNION CORRESPONDING``.
    """
    check_name("namespace", namespace)
    if namespace == CATALOG_NAMESPACE:
        raise ValueError(
            f"the namespace {CATALOG_NAMESPACE} is reserved for the catalog"
        )
    # chains of AND and OR are flattened without recursion; any other nesting (NOT NOT …, 1 + 1 + …, parentheses) is
    # walked recursively, by sqlglot's parser and by the translation, and is refused when it is too deep for Python:
    try:
        return _translate(sql, store, TA_id, namespace)
    except RecursionError as error:
        raise UnsupportedSQLError(
            "an expression nested too deeply",
            "write a shorter chain of NOT, arithmetic or parentheses",
        ) from error


def _translate(
    sql: str, store: SchemaCheckingStore, TA_id: int | None, namespace: str
) -> QueryGraph:
    """Translates a query, see :func:`sql_to_query_graph`, which has checked the namespace.

    :param sql: The query.
    :param store: The store whose catalog has the tables.
    :param TA_id: The transaction the tables are looked up in.
    :param namespace: The namespace of a table that is written without one.
    :return: The query graph.
    :raises RecursionError: If an expression is nested too deeply.
    """
    # refuse what cannot be translated, also in the subqueries and derived tables, before any lookup in the catalog;
    # every set operation becomes the query of a derived table first:
    tree: exp.Expr = _wrap_set_operations(_inline_common_table_expressions(_parse(sql)))
    _refuse_functions_duckdb_lacks(sql)
    # the checks of the text first, on a copy, so that unnesting never changes which construct is refused; then each
    # correlated subquery that the rules cover becomes a joined derived table, see unnesting:
    _prepare(tree.copy(), sql, is_subquery=False, unnested=False)
    tree = unnest_correlated_subqueries(
        tree,
        functools.partial(_catalog_columns, store=store, TA_id=TA_id),
        namespace,
    )
    prepared: _Prepared = _prepare(tree, sql, is_subquery=False)
    graph, _ = _translate_prepared(prepared, store, TA_id, namespace, ())
    return _with_labels_of_set_operation(graph, tree)


def _catalog_columns(
    namespace: str, name: str, store: SchemaCheckingStore, TA_id: int | None
) -> dict[str, str] | None:
    """The columns of a table of the catalog with their types, for the unnesting of correlated subqueries.

    :param namespace: The namespace of the table.
    :param name: The name of the table.
    :param store: The store whose catalog has the tables.
    :param TA_id: The transaction the table is looked up in.
    :return: The type of each column by its name; None if the name is invalid or the table does not exist.
    """
    try:
        check_name("namespace", namespace)
        if namespace == CATALOG_NAMESPACE:
            return None
        schema: TableSchema | None = catalog.table(store, namespace, name, TA_id)
    except ValueError:
        return None
    if schema is None:
        return None
    return {column.name: str(column.type) for column in schema.columns}


def _refuse_functions_duckdb_lacks(sql: str) -> None:
    """Refuses a call of a function that sqlglot reads as a string function, but DuckDB does not have, e.g.
    ``locate``, ``position(x, s)``, which DuckDB only takes as ``position(x IN s)``, and ``ltrim`` or ``rtrim`` with
    more than two arguments, of which sqlglot drops the third.

    sqlglot's tree no longer shows how the function was written, so the tokens of the SQL text are read. A name
    followed by an opening parenthesis is a call unless it names a table with a list of column names: after ``AS``,
    ``WITH``, a name or a closing parenthesis (``(SELECT …) locate(x)``), or before ``AS (`` (a ``WITH`` query).

    :param sql: The SQL text.
    :raises ValueError: For a call of a name of :data:`_FUNCTIONS_DUCKDB_LACKS`, of ``position`` with a comma
        between its arguments, or of ``ltrim`` or ``rtrim`` with more than two arguments.
    """
    tokens: list[Any] = list(sqlglot.tokenize(sql, read="duckdb"))
    no_call_after: set[TokenType] = {
        TokenType.ALIAS,
        TokenType.WITH,
        TokenType.VAR,
        TokenType.R_PAREN,
    }
    for index, token in enumerate(tokens[:-1]):
        name: str = token.text.lower()
        if name not in _FUNCTIONS_DUCKDB_LACKS and name not in (
            "position",
            "ltrim",
            "rtrim",
        ):
            continue
        if tokens[index + 1].token_type != TokenType.L_PAREN or (
            index > 0 and tokens[index - 1].token_type in no_call_after
        ):
            continue
        # the tokens up to the matching closing parenthesis, and whether a comma or IN separates the arguments:
        depth: int = 0
        separators: list[TokenType] = []
        end: int = index + 1
        for end in range(index + 1, len(tokens)):
            kind: TokenType = tokens[end].token_type
            depth += {TokenType.L_PAREN: 1, TokenType.R_PAREN: -1}.get(kind, 0)
            if depth == 0:
                break
            if depth == 1 and kind in (TokenType.COMMA, TokenType.IN):
                separators.append(kind)
        if [t.token_type for t in tokens[end + 1 : end + 3]] == [
            TokenType.ALIAS,
            TokenType.L_PAREN,
        ]:
            continue
        if name in _FUNCTIONS_DUCKDB_LACKS:
            raise ValueError(
                f"DuckDB has no function {name}: {_FUNCTIONS_DUCKDB_LACKS[name]}"
            )
        if name in ("ltrim", "rtrim") and separators.count(TokenType.COMMA) > 1:
            raise ValueError(
                f"DuckDB has no {name} of more than two arguments: write {name}(s, characters)"
            )
        if name == "position" and set(separators) == {TokenType.COMMA}:
            raise ValueError(
                "DuckDB has no position(x, s): write position(x IN s) or strpos(s, x)"
            )


def _prepare(
    tree: exp.Expr, sql: str, is_subquery: bool, unnested: bool = True
) -> _Prepared:
    """Checks a SELECT, its derived tables and its scalar subqueries before any lookup in the catalog and takes the
    subqueries out.

    :param tree: The tree of the SELECT, or of a set operation, which is refused.
    :param sql: The SQL text of the SELECT, whose tokens show a unary plus in ORDER BY.
    :param is_subquery: Whether the SELECT is a scalar subquery, whose outputs need no names.
    :param unnested: Whether :func:`unnest_correlated_subqueries` has rewritten the tree, see
        :func:`_refuse_unsupported`.
    :return: The SELECT with its subqueries replaced by placeholders, its limit and its prepared subqueries.
    :raises UnsupportedSQLError: For a construct that is not translated yet.
    :raises ValueError: For SQL that DuckDB rejects, see :func:`sql_to_query_graph`.
    """
    select: exp.Select = _refuse_unsupported(tree, is_subquery, unnested)
    # DuckDB's name of each computed output of the query without a name, kept in the node of its value, which
    # normalize_identifiers and qualify keep, while * may move it to another position; _outputs reads it. sqlglot
    # drops a unary plus and writes .5 as 0.5, which DuckDB's name shows, so the tokens of the text are read. The
    # outputs of a set operation of the statement are named by its first SELECT:
    if not is_subquery:
        named: exp.Select = _first_select_of_statement(select)
        hidden: list[bool] = _select_items_with_hidden_tokens(sql)
        # the first SELECT of a set operation is not the first SELECT outside of any parentheses that the tokens show
        # if it stands in parentheses or the set operation does; its items are then told apart only if the text has
        # no unary plus and no .5 at all:
        if named is not select and (
            _in_parentheses(named) or len(hidden) != len(named.expressions)
        ):
            hidden = [] if _has_hidden_tokens(sql) else [False] * len(named.expressions)
        # if the tokens are split into other items than sqlglot's, any output may hold a unary plus, so every
        # output without a name is refused, also a column:
        if len(hidden) != len(named.expressions):
            for expression in named.expressions:
                if not isinstance(_unwrap(expression), (exp.Alias, exp.Star)) and not (
                    isinstance(_unwrap(expression), exp.Column)
                    and isinstance(_unwrap(expression).this, exp.Star)
                ):
                    raise UnsupportedSQLError(
                        "an output without a name",
                        f"{_sql(expression)}: name it with AS, its tokens in the SQL text are not told apart",
                    )
            hidden = [False] * len(named.expressions)
        for expression, is_hidden in zip(named.expressions, hidden, strict=True):
            value: exp.Expr = _unwrap(expression)
            if isinstance(value, exp.Alias):
                continue
            # a column after a unary plus, too: DuckDB names +o.id +(o.id):
            if is_hidden:
                raise UnsupportedSQLError(
                    "a computed output without a name",
                    f"{_sql(expression)}: name it with AS, DuckDB's name shows a unary plus or a number like .5",
                )
            if not isinstance(value, (exp.Column, exp.Star)):
                value.meta[_DUCKDB_NAME] = _duckdb_name(value)
    unnamed_output: bool = (
        is_subquery
        and len(select.expressions) == 1
        and not isinstance(
            _unwrap(select.expressions[0]), (exp.Alias, exp.Column, exp.Star)
        )
    )
    subtrees: list[exp.Select] = _extract_scalar_subqueries(select)
    # the scalar subqueries of each derived table, also of one inside an IN or EXISTS subquery, which _set_operation
    # translates with it:
    for each in list(select.find_all(exp.Select)):
        # a derived table inside a subquery taken out above is prepared with that subquery:
        if _is_derived_table(each) and _is_below(each, select):
            each.meta[_SUBQUERIES] = tuple(
                _prepare(subtree, _sql(subtree), is_subquery=True)
                for subtree in _extract_scalar_subqueries(each)
            )
    # an IN subquery of the SELECT or of a derived table whose rows are no column of one table reads a derived table:
    for each in list(select.find_all(exp.Select)):
        if each is select or _is_derived_table(each):
            for in_subquery in _in_subqueries(each):
                if _needs_derived_table(in_subquery.select):
                    _read_rows_from_derived_table(in_subquery, select)
    # the SELECT, its derived tables, whose scalar subqueries are taken out above, their IN subqueries and
    # its EXISTS:
    selects: list[exp.Select] = list(select.find_all(exp.Select))
    in_selects: list[exp.Select] = [
        in_subquery.select
        for each in selects
        if each is select or _is_derived_table(each)
        for in_subquery in _in_subqueries(each)
    ]
    # the SELECTs of the EXISTS conjuncts of the WHERE of the SELECT and of its derived tables, see
    # _refuse_unsupported_exists:
    in_selects.extend(
        _subquery_of(exists)
        for each in selects
        if each is select or _is_derived_table(each)
        for _, exists, _ in _exists_conjuncts(each)
    )
    for each in selects:
        _check_structure(each)
        _check_aggregate_places(each)
        _check_group_numbers(each)
    # a derived table has no ORDER BY and no LIMIT (see _refuse_unsupported), so these are those of the SELECT:
    _check_order_numbers(select, sql)
    limit: int | None = _limit(select)
    for each in selects:
        _drop_parentheses_around_columns(each)
    # a subquery has neither ORDER BY nor LIMIT, so its own SQL text suffices:
    return _Prepared(
        select,
        limit,
        tuple(
            _prepare(subtree, _sql(subtree), is_subquery=True) for subtree in subtrees
        ),
        unnamed_output,
    )


def _translate_prepared(
    prepared: _Prepared,
    store: SchemaCheckingStore,
    TA_id: int | None,
    namespace: str,
    around: tuple[_Relations, ...],
    lateral: "_Scopes" = (),
) -> tuple[QueryGraph, _Relations]:
    """Translates a prepared SELECT, the query or a scalar subquery, into its query graph.

    :param prepared: The SELECT, see :func:`_prepare`.
    :param store: The store whose catalog has the tables.
    :param TA_id: The transaction the tables are looked up in.
    :param namespace: The namespace of a table that is written without one.
    :param around: The relations of the queries around a subquery, the innermost first; empty for the query itself.
    :param lateral: For a subquery inside a derived table, the relations of the SELECTs around the derived table,
        which the subquery cannot read, see :func:`_refuse_correlated_columns`.
    :return: The query graph and the relations of the SELECT.
    :raises UnsupportedSQLError: For a construct that is not translated yet, e.g. a correlated subquery.
    :raises ValueError: For SQL that DuckDB rejects, see :func:`sql_to_query_graph`.
    """
    # translate the query, and its derived tables on the way:
    tree: exp.Select = normalize_identifiers(prepared.tree, dialect="duckdb")
    graph, relations, _ = _translate_select(
        dataclasses.replace(prepared, tree=tree),
        store,
        TA_id,
        namespace,
        RelationNames(),
        (),
        around,
        lateral,
    )
    return graph, relations


#: the relations of the enclosing SELECTs that a derived table could read, the innermost SELECT first: for each, the
#: aliases of the items of its FROM clause before the derived table, with the names of their columns:
type _Scopes = tuple[dict[str, frozenset[str]], ...]


def _translate_select(
    prepared: _Prepared,
    store: SchemaCheckingStore,
    TA_id: int | None,
    namespace: str,
    relation_names: RelationNames,
    outer: _Scopes,
    around: tuple[_Relations, ...],
    lateral: _Scopes = (),
) -> tuple[QueryGraph, _Relations, list[str]]:
    """Translates one SELECT, the query, a scalar subquery or the query of a derived table, whose checks before the
    lookup have passed.

    :param prepared: The SELECT with lower-case identifiers, its limit and its scalar subqueries, see
        :func:`_prepare`; its derived tables are replaced by placeholder tables.
    :param store: The store whose catalog has the tables.
    :param TA_id: The transaction the tables are looked up in.
    :param namespace: The namespace of a table that is written without one.
    :param relation_names: The names given to the relations of the whole query so far.
    :param outer: The relations of the enclosing SELECTs, empty for the query itself and for a scalar subquery.
    :param around: The relations of the queries around the scalar subquery that holds the SELECT, the innermost
        first; empty outside of a scalar subquery.
    :param lateral: For a SELECT inside a scalar subquery of a derived table, the relations of the SELECTs around
        that derived table, see :func:`_translate_prepared`.
    :return: The query graph, the relations of the SELECT and the kinds of its outputs as written, before constants
        are computed, as operands of date arithmetic (see :func:`_date_operand_kind`).
    :raises RecursionError: If an expression is nested too deeply.
    """
    select: exp.Select = prepared.tree
    # look up the tables, translate the derived tables, then let sqlglot resolve every column to its relation:
    # a derived table of a subquery of a derived table cannot read the SELECTs around that derived table either:
    relations: _Relations = _look_up_tables(
        select, store, TA_id, namespace, relation_names, (*outer, *lateral), around
    )
    _refuse_correlation(select, relations, outer)
    if around:
        _refuse_correlated_columns(select, relations, around, lateral)
    tree: exp.Select = select

    # the scalar subqueries, each with a graph of its own, the kind of its value and the type of a number:
    subquery_graphs: list[QueryGraph] = []
    kinds: list[str] = []
    number_types: list[_NumberType | None] = []
    types: list[ColumnType | None] = []
    for subquery in prepared.subqueries:
        # a subquery of a derived table cannot read the SELECTs around the derived table:
        subquery_graph, inner = _translate_prepared(
            subquery,
            store,
            TA_id,
            namespace,
            (relations, *around),
            (*outer, *lateral),
        )
        subquery_graphs.append(subquery_graph)
        value: Value = subquery_graph.outputs[0].value
        kinds.append(_kind(value, inner))
        number_types.append(
            _number_type(value, inner) if kinds[-1] in ("number", "null") else None
        )
        types.append(_output_type(value, inner))
    relations = dataclasses.replace(
        relations,
        subquery_kinds=tuple(kinds),
        subquery_number_types=tuple(number_types),
        subquery_types=tuple(types),
    )

    # take the SEMI and ANTI JOINs out of the query, which does not see their tables:
    semi_joins: list[_SemiJoin] = _detach_semi_joins(tree)
    _qualify_having_columns(tree, relations.visible())
    _refuse_output_names_in_aggregates(tree, relations.visible())
    # the schemas in sqlglot's form {namespace: {table: {column: type}}}; a computed number of a derived table, whose
    # type the catalog cannot name, is a DOUBLE for sqlglot, which uses the types only to resolve the columns:
    tables_of: dict[str, dict[str, dict[str, str]]] = {}
    for schema in relations.schemas.values():
        tables_of.setdefault(schema.namespace, {})[schema.name] = {
            column.name: "DOUBLE" if column.type is None else str(column.type)
            for column in schema.columns
        }
    sqlglot_schema: dict[str, object] = dict(tables_of)
    # let sqlglot resolve every column to its table: in the query, its IN subqueries and its EXISTS, each column in its
    # own scope first, as DuckDB does, where a column of the subquery's table hides one of the query; then in each ON,
    # which sees its two tables only:
    _name_unnamed_outputs(tree, relations)
    tree = cast(exp.Select, _qualified(tree, sqlglot_schema))
    _reject_unknown_having_columns(tree, bool(around) and not outer)
    ons: list[exp.Expr] = [
        _qualified(
            exp.select("1")
            .from_(semi_join.outer.copy())
            .join(semi_join.joined.copy())
            .where(semi_join.on.copy()),
            sqlglot_schema,
        )
        .args["where"]
        .this
        for semi_join in semi_joins
    ]
    # a GROUP BY number or an output name may have brought an aggregate into GROUP BY or WHERE:
    _check_aggregate_places(tree)
    exists_conjuncts: list[_Exists] = _detach_exists(tree)

    # each IN subquery becomes a semi or anti join, whose ON sqlglot has qualified already:
    for semi_join in _semi_joins_of_in_subqueries(tree):
        semi_joins.append(semi_join)
        ons.append(semi_join.on)

    # a scalar subquery gives one value; * may have stood for several columns; a derived table, also one inside a
    # scalar subquery, always has enclosing SELECTs:
    if around and not outer and len(tree.expressions) != 1:
        raise ValueError(
            f"Subquery returns {len(tree.expressions)} columns - expected 1: {_sql(tree)}"
        )
    # qualify has named an unnamed output _col_0; the name of a subquery's value does not matter, and no name of the
    # query can read it now:
    if prepared.unnamed_output:
        tree.expressions[0].set("alias", exp.to_identifier("value"))

    # the ON conditions of the outer joins: the outer edges and the filters of their nullable tables:
    outer_edges, on_filters = _outer_joins(tree, relations)

    # translate the ON conditions of the inner joins and the condition of WHERE, in this order, as one condition, and
    # sort its conjuncts into filters, edges and join predicates:
    where: exp.Expr | None = tree.args.get("where")
    conditions: list[exp.Expr] = _inner_join_conditions(tree)
    if where is not None:
        conditions.append(where.this)
    conjuncts: list[Predicate] = _without_repetitions(
        [
            conjunct
            for condition in conditions
            for conjunct in _conjuncts_of_where(condition, relations)
        ],
        relations,
    )
    # translate each ON into the edge of its join and the filters of its joined table:
    semi_edges: list[JoinEdge] = []
    joined_filters: list[Predicate] = []
    for semi_join, on in zip(semi_joins, ons, strict=True):
        edge, filters = _semi_join_parts(
            semi_join.kind,
            semi_join.words,
            relations.names[semi_join.outer.alias_or_name],
            relations.names[semi_join.joined.alias_or_name],
            _conjuncts_of_where(on, relations),
            relations,
        )
        semi_edges.append(edge)
        joined_filters.extend(filters)
    # translate each EXISTS into the edge from the table it correlates with and the filters of its table:
    for exists in exists_conjuncts:
        edge, filters = _exists_parts(exists, relations)
        semi_edges.append(edge)
        joined_filters.extend(filters)
    # WHERE reads a nullable table of an outer join after the join, where its columns may be NULL, so EXISTS over such
    # a table is refused (IN is refused in _semi_joins_of_in_subqueries); an explicit SEMI or ANTI JOIN, whose left
    # side is a table before any outer join of its FROM item, applies before the outer join:
    nullable: set[RelationName] = set().union(
        *(edge.nullable_ends for edge in outer_edges)
    )
    for edge in semi_edges[len(semi_joins) :]:
        if edge.left in nullable:
            raise UnsupportedSQLError(
                f"a {edge.kind} join of {edge.left}, a nullable table of an outer join",
                "DuckDB applies WHERE after the join, where the columns of that table may be NULL",
            )
    residuals: list[Predicate] = [
        residual for edge in semi_edges for residual in edge.residuals
    ]

    # the grouping: the group keys, the conjuncts of HAVING and the aggregates of the outputs and of HAVING:
    outputs: list[OutputColumn] = _outputs(tree, relations)
    written_kinds: list[str] = [
        _date_operand_kind(item.unalias(), relations) for item in tree.expressions
    ]
    group_by: list[QualifiedColumn] = _group_keys(tree, relations)
    having: exp.Expr | None = tree.args.get("having")
    having_conjuncts: list[Predicate] = (
        [] if having is None else _conjuncts_of_where(having.this, relations)
    )
    _refuse_aggregates_written_alike(
        [output.value for output in outputs] + having_conjuncts
    )
    order_by: list[SortKey] = _sort_keys(
        tree, outputs, group_by, having_conjuncts, relations
    )
    graph: QueryGraph = _build_graph(
        conjuncts + joined_filters,
        outputs,
        relations,
        group_by,
        having_conjuncts,
        order_by,
        prepared.limit,
        subquery_graphs,
        outer_edges,
        on_filters,
        semi_edges,
        bool(tree.args.get("distinct")),
    )
    return graph, relations, written_kinds


def _with_labels_of_set_operation(graph: QueryGraph, tree: exp.Expr) -> QueryGraph:
    """The graph of the statement with DuckDB's names of the outputs of the first SELECT of its set operation.

    The statement's set operation is the derived table of ``SELECT * FROM (…) AS unnamed_subquery``, see
    :func:`_wrap_set_operations`; an output of its first SELECT without a name, e.g. ``count(*)``, has an internal
    name and DuckDB's name as its label (see :func:`_outputs`), which the output of the statement shows, too.

    :param graph: The graph of the statement.
    :param tree: The statement.
    :return: The graph with the labels; the graph itself if the statement is no set operation or no output of its
        first SELECT has a label.
    """
    if tree.meta.get(_WRAPPED) != "statement":
        return graph
    node: Node = graph.nodes[0]
    assert isinstance(node, DerivedTableNode)
    labels: dict[str, str | None] = {
        column: output.label
        for column, output in zip(node.columns, node.query.outputs, strict=True)
    }
    if not any(labels.values()):
        return graph
    outputs: list[OutputColumn] = [
        dataclasses.replace(
            output, label=labels[cast(QualifiedColumn, output.value).column]
        )
        for output in graph.outputs
    ]
    return QueryGraph.of_query(
        graph.nodes,
        graph.edges,
        graph.join_predicates,
        outputs,
        order_by=graph.order_by,
        limit=graph.limit,
    )


def _qualified(select: exp.Select, schema: dict[str, object]) -> exp.Expr:
    """Lets sqlglot resolve every column of a SELECT to its table, expand ``*`` and name every output.

    :param select: The SELECT, with lower-case identifiers and every table with its namespace.
    :param schema: The tables in sqlglot's form ``{namespace: {table: {column: type}}}``.
    :return: The qualified SELECT.
    :raises ValueError: For an unknown or ambiguous column.
    """
    try:
        return qualify(
            select,
            schema=schema,
            dialect="duckdb",
            validate_qualify_columns=True,
        )
    except OptimizeError as error:
        raise ValueError(str(error)) from error


def _parse(sql: str) -> exp.Expr:
    """Parses exactly one SELECT statement, or a set operation of SELECTs.

    :param sql: The SQL text.
    :return: The tree of the statement.
    :raises ValueError: If the text does not parse, holds no or several statements, is no query (e.g. INSERT), a
        SELECT has no columns, ``*`` stands inside an expression, a join has neither ON nor USING nor CROSS
        (``a JOIN b``), it has ``WITH TIES`` or ``FETCH … PERCENT``, or a form of COALESCE, ``ifnull``, ``nvl`` or
        NULLIF that DuckDB rejects, see :func:`_check_ifnull_and_nvl`.
    """
    try:
        statements: list[exp.Expr] = [
            statement
            for statement in sqlglot.parse(sql, read="duckdb")
            if statement is not None
        ]
    except SqlglotError as error:
        raise ValueError(f"the SQL text does not parse: {error}") from error
    if len(statements) != 1:
        raise ValueError(
            f"the SQL text holds {len(statements)} statements instead of one"
        )
    # a set operation may stand in parentheses, see _wrap_set_operations:
    inner: exp.Expr = statements[0]
    while isinstance(inner, exp.Subquery):
        inner = inner.this
    if not isinstance(statements[0], (exp.Select, exp.SetOperation)) and not isinstance(
        inner, exp.SetOperation
    ):
        raise ValueError(f"the statement is no query but {statements[0].key.upper()}")
    # sqlglot accepts SELECT FROM t, which DuckDB refuses:
    for select in statements[0].find_all(exp.Select):
        if not select.expressions:
            raise ValueError("a SELECT has no columns")
    # sqlglot accepts WITH TIES and FETCH … PERCENT, which DuckDB refuses:
    for limit in statements[0].find_all(exp.Limit, exp.Fetch):
        options: exp.Expr | None = limit.args.get("limit_options")
        if options is not None and options.args.get("with_ties"):
            raise ValueError("DuckDB has no WITH TIES")
        if (
            isinstance(limit, exp.Fetch)
            and options is not None
            and options.args.get("percent")
        ):
            raise ValueError("DuckDB has no FETCH … PERCENT: write LIMIT … PERCENT")
    # sqlglot reads a JOIN without ON or USING (a JOIN b) as a CROSS JOIN, which DuckDB refuses; the words CROSS JOIN
    # tell them apart (an unquoted name cross is a token CROSS, too, but no JOIN follows it):
    tokens: list[TokenType] = [
        token.token_type for token in sqlglot.tokenize(sql, read="duckdb")
    ]
    crosses: int = sum(
        first == TokenType.CROSS and second == TokenType.JOIN
        for first, second in zip(tokens, tokens[1:])
    )
    if crosses < sum(
        str(join.args.get("kind") or "").upper() == "CROSS"
        for join in statements[0].find_all(exp.Join)
    ):
        raise ValueError("a join needs ON or USING: write JOIN … ON or CROSS JOIN")
    _check_ifnull_and_nvl(sql, statements[0])
    # DuckDB refuses * inside an expression, e.g. (o.*) + 1, but accepts (o.*) as an entry of the SELECT list:
    for star in statements[0].find_all(exp.Star):
        around: exp.Expr | None = _expression_around_star(star)
        if around is not None:
            raise ValueError(
                f"DuckDB allows * only as an entry of the SELECT list, not inside {_sql(around)}"
            )
    return statements[0]


def _check_ifnull_and_nvl(sql: str, tree: exp.Expr) -> None:
    """Rejects the forms of COALESCE, ``ifnull``, ``nvl`` and NULLIF that DuckDB rejects but sqlglot reads.

    sqlglot gives COALESCE, ``ifnull``, ``nvl`` and ``??`` the same tree and drops a comma before the closing
    parenthesis, so the tokens of the SQL text are read. DuckDB has no function ``nvl`` and no ``"coalesce"`` (in
    double quotes) and no ``??``; its ``ifnull`` takes exactly two arguments; ``ifnull`` and NULLIF take no comma
    before the closing parenthesis (COALESCE does). A name followed by ``(`` that the tree holds as an identifier,
    e.g. the name of a common table expression ``WITH nvl(x) AS …`` or a table alias with column names
    ``… AS ifnull(a)``, is no call.

    :param sql: The SQL text, which parses.
    :param tree: Its tree.
    :raises ValueError: For ``??``, a call of ``nvl`` or ``"coalesce"``, of ``ifnull`` without exactly two
        arguments, or of ``ifnull`` or NULLIF with a comma before the closing parenthesis.
    """
    # the start of every identifier in the text, as sqlglot records it:
    identifiers: set[int] = {
        identifier.meta["start"]
        for identifier in tree.find_all(exp.Identifier)
        if "start" in identifier.meta
    }
    tokens: list[Token] = sqlglot.tokenize(sql, read="duckdb")
    for position, token in enumerate(tokens[:-1]):
        if token.token_type == TokenType.DQMARK:
            raise ValueError("DuckDB has no operator ??: write COALESCE")
        name: str = token.text.lower()
        quoted: bool = token.token_type == TokenType.IDENTIFIER
        if (
            token.start in identifiers
            or token.token_type not in (TokenType.VAR, TokenType.IDENTIFIER)
            or name not in ("ifnull", "nvl", "nullif", "coalesce")
            or tokens[position + 1].token_type != TokenType.L_PAREN
        ):
            continue
        if name == "nvl" or (name == "coalesce" and quoted):
            raise ValueError(f"DuckDB has no function {token.text}: write COALESCE")
        # the commas of the call: those at depth 1, up to its closing parenthesis, and whether one comes last:
        commas: int = 0
        depth: int = 0
        previous: Token = token
        for inner in tokens[position + 1 :]:
            depth += (inner.token_type in _OPENING) - (inner.token_type in _CLOSING)
            if depth == 0:
                break
            commas += depth == 1 and inner.token_type == TokenType.COMMA
            previous = inner
        if name in ("ifnull", "nullif") and previous.token_type == TokenType.COMMA:
            raise ValueError(
                f"DuckDB takes no comma before the closing parenthesis of {name}"
            )
        if name == "ifnull" and commas != 1:
            raise ValueError(
                f"DuckDB's ifnull takes two arguments, not {commas + 1}: write COALESCE"
            )


def _inline_common_table_expressions(tree: exp.Expr) -> exp.Expr:
    """Replaces every reference to a common table expression of the WITH of the statement by a derived table.

    ``WITH r(a) AS (SELECT …) SELECT … FROM r, r AS q`` becomes ``SELECT … FROM (SELECT …) AS r(a), (SELECT …) AS
    q(a)``, anywhere in the statement, also in its subqueries. As in DuckDB, a reference is a table name without a
    namespace, in any case, so the name hides a table of the catalog; the column aliases of a reference rename the
    first columns, the remaining ones keep those of the common table expression; and its query may read the other
    common table expressions of the WITH, also later ones. DuckDB binds the query of a common table expression where
    it is read, as it does a derived table, so both give the same rows; an unread one is not translated at all, as
    DuckDB does not bind it.

    :param tree: The statement, changed in place.
    :return: The statement without its WITH; a reference with another argument than column aliases, e.g.
        TABLESAMPLE, stays a table, which :func:`_refuse_unsupported` refuses.
    :raises UnsupportedSQLError: For WITH RECURSIVE and a WITH inside the statement or inside the query of a common
        table expression that is read.
    :raises ValueError: For two common table expressions of the same name and for one that reads itself, also
        through others (a circular reference), as DuckDB rejects them.
    """
    with_: exp.With | None = tree.args.get("with_")
    if with_ is None:
        return tree
    if with_.args.get("recursive"):
        raise UnsupportedSQLError("WITH RECURSIVE")
    definitions: dict[str, exp.CTE] = {}
    for cte in with_.expressions:
        name: str = cte.alias_or_name.lower()
        if name in definitions:
            raise ValueError(f"the common table expression {name} is defined twice")
        definitions[name] = cte
    tree.set("with_", None)
    # the queries of the common table expressions with their references inlined, each built when it is first read:
    inlined: dict[str, exp.Expr] = {}

    def inline(node: exp.Expr, reading: tuple[str, ...]) -> None:
        """Replaces every reference in a tree by a derived table.

        :param node: The tree, changed in place.
        :param reading: The common table expressions whose queries the tree is part of, the outermost first.
        :raises UnsupportedSQLError: For a WITH inside the tree, whose names may hide those of the outer one.
        :raises ValueError: For a circular reference.
        """
        if node.find(exp.With) is not None:
            raise UnsupportedSQLError(
                "WITH inside a subquery", "write the WITH at the start of the query"
            )
        for table in list(node.find_all(exp.Table)):
            name: str = table.name.lower()
            # a name with a namespace is a table; a reference with another argument, e.g. TABLESAMPLE, stays a table,
            # which a later check refuses for that argument, as it refuses it on a table:
            if name not in definitions or any(
                key not in {"this", "alias"} for key in _set_arguments(table)
            ):
                continue
            if name in reading:
                raise ValueError(
                    f"circular reference to the common table expression {name}"
                )
            if name not in inlined:
                query: exp.Expr = definitions[name].this.copy()
                inline(query, (*reading, name))
                inlined[name] = query
            table.replace(_derived_table(table, definitions[name], inlined[name]))

    inline(tree, ())
    return tree


def _derived_table(table: exp.Table, cte: exp.CTE, query: exp.Expr) -> exp.Subquery:
    """The derived table that replaces a reference to a common table expression.

    :param table: The reference, a table name, maybe with an alias and column aliases.
    :param cte: The common table expression, maybe with column aliases.
    :param query: Its query, with the references inside it inlined.
    :return: The derived table, named by the alias of the reference or else by its name; its column aliases are
        those of the reference, followed by the remaining ones of the common table expression.
    """
    alias: exp.TableAlias | None = table.args.get("alias")
    referenced: list[exp.Identifier] = [] if alias is None else alias.columns
    defined: list[exp.Identifier] = cte.args["alias"].columns
    columns: list[exp.Identifier] = [
        column.copy() for column in [*referenced, *defined[len(referenced) :]]
    ]
    name: exp.Identifier = (
        table.this if alias is None or not alias.name else alias.this
    ).copy()
    return exp.Subquery(
        this=query.copy(), alias=exp.TableAlias(this=name, columns=columns)
    )


def _wrap_set_operations(tree: exp.Expr) -> exp.Expr:
    """Makes every set operation (UNION, EXCEPT, INTERSECT) the query of a derived table, which is translated as a
    set operation of query graphs, see :func:`_set_operation`.

    The set operation of the statement, ``A UNION B ORDER BY 1 LIMIT 5`` (also in parentheses, which may carry the
    ORDER BY and the LIMIT), becomes ``SELECT * FROM (A UNION B) AS unnamed_subquery ORDER BY 1 LIMIT 5``; so does the
    set operation of a scalar subquery or of ``x IN (…)``, whose ORDER BY and LIMIT the checks of subqueries then
    refuse. The alias is DuckDB's name for a derived table without one, with ``_1``, ``_2``, … appended if the
    statement has it already. A set operation that is the query of a derived table, also of an inlined common table
    expression, or a side of another set operation stays as it is, and so does one inside EXISTS, which
    :func:`_refuse_unsupported` refuses.

    :param tree: The statement, without WITH, changed in place.
    :return: The statement, a SELECT unless it is no query (a later check refuses it).
    :raises UnsupportedSQLError: For an ORDER BY of the statement's set operation that reads a column by a qualified
        name or by a name that no output of the first SELECT has, or an expression, which DuckDB may resolve in any
        SELECT of the set operation.
    """
    # the parentheses around the statement's set operation: their ORDER BY, LIMIT and OFFSET apply to it:
    while isinstance(tree, exp.Subquery) and isinstance(
        tree.this, (exp.Subquery, exp.SetOperation)
    ):
        inner: exp.Expr = tree.this
        for key in _MODIFIERS:
            if tree.args.get(key) is not None and inner.args.get(key) is None:
                inner.set(key, tree.args[key].pop())
        if set(_set_arguments(tree)) != {"this"}:
            raise UnsupportedSQLError(
                "ORDER BY or LIMIT inside and outside of the parentheses of a set operation"
            )
        tree = inner.pop()
    for operation in list(tree.find_all(exp.SetOperation)):
        # the parentheses around the set operation, and what holds them:
        top: exp.Expr = operation
        while isinstance(top.parent, exp.Subquery):
            top = top.parent
        if isinstance(top.parent, (exp.SetOperation, exp.From, exp.Join)) or isinstance(
            operation.find_ancestor(exp.Exists, exp.Select), exp.Exists
        ):
            continue
        is_statement: bool = operation is tree
        if is_statement and operation.args.get("order") is not None:
            _check_order_of_set_operation(operation)
        derived: exp.Subquery = exp.Subquery(
            alias=exp.TableAlias(this=exp.to_identifier(_fresh_alias(tree)))
        )
        wrapper: exp.Select = exp.select("*").from_(derived)
        wrapper.meta[_WRAPPED] = "statement" if is_statement else "subquery"
        for key in _MODIFIERS:
            if operation.args.get(key) is not None:
                wrapper.set(key, operation.args[key].pop())
        if is_statement:
            tree = wrapper
        else:
            operation.replace(wrapper)
        derived.set("this", operation)
    _name_unread_outputs(tree)
    return tree


def _name_unread_outputs(tree: exp.Expr) -> None:
    """Gives an internal name to every output of a SELECT of a set operation whose name no one reads and that has no
    name of its own or the name of an earlier output: the outputs of every SELECT but the first, and of the first of a
    set operation of a scalar or IN subquery.

    The name is ``_col_<position>``, with ``_`` appended until it is no name written in the statement; a ``*`` keeps
    its names.

    :param tree: The statement, after the set operations have been wrapped, changed in place.
    """
    taken: set[str] = {
        identifier.name.lower() for identifier in tree.find_all(exp.Identifier)
    }
    for select in list(tree.find_all(exp.Select)):
        operation: exp.SetOperation | None = _set_operation_of(select)
        if operation is None or (
            _first_select(operation) is select and _wrapped(operation) != "subquery"
        ):
            continue
        seen: set[str] = set()
        for position, expression in enumerate(list(select.expressions)):
            value: exp.Expr = _unwrap(expression)
            if isinstance(value, exp.Star) or (
                isinstance(value, exp.Column) and isinstance(value.this, exp.Star)
            ):
                continue
            name: str | None = (
                value.alias_or_name.lower()
                if isinstance(value, (exp.Alias, exp.Column))
                else None
            )
            if name is not None and name not in seen:
                seen.add(name)
                continue
            internal: str = f"_col_{position}"
            while internal in taken:
                internal += "_"
            taken.add(internal)
            seen.add(internal)
            plain: exp.Expr = value.this if isinstance(value, exp.Alias) else value
            expression.replace(exp.alias_(plain.copy(), internal))


def _check_order_of_set_operation(operation: exp.SetOperation) -> None:
    """Refuses an item of the ORDER BY of the statement's set operation other than a number or the name of a column
    of its result, which its first SELECT names.

    DuckDB also reads the name of an output of a later SELECT and a column under an alias of any SELECT, e.g. ``ORDER
    BY t.i`` after ``SELECT i AS a FROM t UNION …``, and an expression that every SELECT has.

    :param operation: The set operation of the statement, with ORDER BY.
    :raises UnsupportedSQLError: For a qualified column, a name that no output of the first SELECT has (if its SELECT
        list has a ``*``, which stands for unknown columns: a name of an output of a later SELECT), or an expression
        other than a number.
    """
    first: exp.Select = _first_select(operation)
    names: set[str] | None = set()
    # the names of the outputs of the later SELECTs, which DuckDB reads, too:
    later: set[str] = {
        _unwrap(expression).alias_or_name.lower()
        for select in operation.find_all(exp.Select)
        if select is not first and _set_operation_of(select) is operation
        for expression in select.expressions
        if isinstance(_unwrap(expression), (exp.Alias, exp.Column))
    }
    for expression in first.expressions:
        value: exp.Expr = _unwrap(expression)
        if isinstance(value, exp.Star) or (
            isinstance(value, exp.Column) and isinstance(value.this, exp.Star)
        ):
            names = None
            break
        if isinstance(value, (exp.Alias, exp.Column)):
            names.add(value.alias_or_name.lower())
    for ordered in operation.args["order"].expressions:
        item: exp.Expr = _unwrap(ordered.this)
        literal: exp.Expr = _unwrap(item.this) if isinstance(item, exp.Neg) else item
        if isinstance(literal, (exp.Literal, exp.Null)):
            continue
        if (
            isinstance(item, exp.Column)
            and not item.table
            and not isinstance(item.this, exp.Star)
            and (
                item.name.lower() in names
                if names is not None
                else item.name.lower() not in later
            )
        ):
            continue
        raise UnsupportedSQLError(
            f"ORDER BY {_sql(item)} after a set operation",
            "sort by the number or the name of a column of the result, which the first SELECT names",
        )


def _fresh_alias(tree: exp.Expr) -> str:
    """DuckDB's name for a derived table without a name, ``unnamed_subquery``, with ``_1``, ``_2``, … appended if a
    table or an alias of the statement has it.

    :param tree: The statement.
    :return: The alias.
    """
    taken: set[str] = {
        node.name.lower() for node in tree.find_all(exp.Table, exp.TableAlias)
    } | {table.alias.lower() for table in tree.find_all(exp.Table)}
    alias: str = "unnamed_subquery"
    number: int = 0
    while alias in taken:
        number += 1
        alias = f"unnamed_subquery_{number}"
    return alias


def _first_select(operation: exp.Expr) -> exp.Select:
    """The first SELECT of a set operation, whose outputs name the columns of its result.

    :param operation: The set operation, maybe in parentheses.
    :return: The SELECT on its far left.
    """
    node: exp.Expr = operation
    while isinstance(node, (exp.Subquery, exp.SetOperation)):
        node = node.this
    return cast(exp.Select, node)


def _set_operation_of(select: exp.Select) -> exp.SetOperation | None:
    """The outermost set operation that a SELECT is a side of, maybe in parentheses.

    :param select: A SELECT of the statement.
    :return: The set operation; None for a SELECT that is no side of a set operation.
    """
    operation: exp.SetOperation | None = None
    node: exp.Expr = select
    while isinstance(node.parent, exp.SetOperation) or (
        isinstance(node.parent, exp.Subquery) and node.parent.args.get("alias") is None
    ):
        node = node.parent
        if isinstance(node, exp.SetOperation):
            operation = node
    return operation


def _wrapped(operation: exp.SetOperation) -> str | None:
    """How :func:`_wrap_set_operations` has wrapped a set operation.

    :param operation: The outermost set operation of a derived table.
    :return: ``"statement"`` or ``"subquery"``, see :data:`_WRAPPED`; None for the query of a derived table that the
        statement writes.
    """
    holder: exp.Expr | None = operation.parent
    while isinstance(holder, exp.Subquery) and holder.args.get("alias") is None:
        holder = holder.parent
    select: exp.Expr | None = (
        None if holder is None or holder.parent is None else holder.parent.parent
    )
    return select.meta.get(_WRAPPED) if isinstance(select, exp.Select) else None


def _first_select_of_statement(select: exp.Select) -> exp.Select:
    """The SELECT whose outputs name the columns of the statement's result.

    :param select: The SELECT of the statement.
    :return: The first SELECT of the set operation of the statement if :func:`_wrap_set_operations` has put the
        SELECT around one, else the SELECT itself.
    """
    if select.meta.get(_WRAPPED) != "statement":
        return select
    return _first_select(select.args["from_"].this.this)


def _expression_around_star(star: exp.Star) -> exp.Expr | None:
    """The expression that ``*`` or ``a.*`` stands in, e.g. ``(o.*) + 1``, which DuckDB refuses.

    :param star: The star.
    :return: None for a star that is an entry of a SELECT list, maybe in parentheses or with a name, and for an
        argument of a function, e.g. ``count(*)``, which a later check refuses; else the innermost expression around
        the star and its parentheses.
    """
    node: exp.Expr | None = star.parent
    while isinstance(node, (exp.Column, exp.Paren)):
        node = node.parent
    entry: exp.Expr | None = node.parent if isinstance(node, exp.Alias) else node
    if isinstance(entry, exp.Select) or (
        isinstance(node, exp.Func) and not isinstance(node, exp.Connector)
    ):
        return None
    return node


def _refuse_unsupported(
    tree: exp.Expr, is_subquery: bool = False, unnested: bool = True
) -> exp.Select:
    """Refuses the first construct that cannot be translated yet, searching the whole tree, also inside subqueries.

    The checks run in a fixed order, so a query is always refused for the same construct: no FROM, WITH inside a
    subquery (:func:`_inline_common_table_expressions` has taken the one at the start of the statement out), the forms
    of set operations that are not translated (see :func:`_check_set_operation`), explicit JOIN other than
    ``[INNER] JOIN … ON``, ``CROSS JOIN``, ``LEFT|RIGHT|FULL [OUTER] JOIN … ON``, ``SEMI JOIN … ON`` and
    ``ANTI JOIN … ON`` (see :func:`_check_join`); GROUP BY ALL, ROLLUP, CUBE, GROUPING SETS, ``GROUP BY ()``, window
    functions, ORDER BY and FILTER inside an aggregate; ORDER BY ALL, NULLS FIRST, FETCH, LIMIT … PERCENT; DISTINCT ON;
    LATERAL; subqueries other than derived tables (a SELECT in parentheses with a name in FROM, also in an IN or EXISTS
    subquery), scalar subqueries (see
    :func:`_is_scalar_subquery`), ``x [NOT] IN (SELECT …)`` as a conjunct of WHERE of the query, of a derived table or
    of a scalar subquery, and EXISTS; then the forms of such an IN that are not translated (see
    :func:`_refuse_unsupported_in`) and EXISTS other than a conjunct ``[NOT] EXISTS (SELECT … FROM t WHERE …)`` of the
    WHERE of the query (see :func:`_refuse_unsupported_exists`); ORDER BY and LIMIT in a derived table; parameters;
    ILIKE, functions other than CASE, COALESCE, NULLIF, the aggregates ``count``, ``sum``, ``avg``, ``min`` and ``max``,
    ``extract`` of the year and the string functions of :data:`_STRING_FUNCTION_ARGUMENTS`; in the SELECT list and in
    that of every derived table, ``*`` with a name and a computed output (no column) without a name, unless a column
    alias of its derived table names it or, in the SELECT list of the query, :func:`_duckdb_name` gives DuckDB's name
    for it. A SELECT of a set operation is checked as the query of a derived table, see :func:`_is_derived_table`; only
    the first one names the columns of the set operation, and its computed outputs need no name in the set operation of
    a scalar or IN subquery and get DuckDB's name in that of the statement.

    :param tree: The tree of the statement, whose set operations :func:`_wrap_set_operations` has made the queries of
        derived tables.
    :param is_subquery: Whether the statement is a scalar subquery, whose computed outputs need no name.
    :param unnested: Whether :func:`unnest_correlated_subqueries` has rewritten the tree; before, a subquery of EXISTS
        with several tables, GROUP BY or HAVING and a scalar subquery inside an IN subquery pass, as the unnesting may
        give them a derived table.
    :return: The tree, which is a SELECT.
    :raises UnsupportedSQLError: For the first construct found.
    """
    selects: list[exp.Select] = list(tree.find_all(exp.Select))
    if any(select.args.get("from_") is None for select in selects):
        raise UnsupportedSQLError("SELECT without FROM")
    if tree.find(exp.With) is not None:
        raise UnsupportedSQLError(
            "WITH inside a subquery", "write the WITH at the start of the query"
        )
    # _wrap_set_operations has made every set operation outside of EXISTS the query of a derived table:
    for operation in tree.find_all(exp.SetOperation):
        _check_set_operation(operation)
    tree = cast(exp.Select, tree)
    for join in tree.find_all(exp.Join):
        _check_join(join)

    # forms of grouping and of aggregates that are not translated:
    _refuse_unsupported_grouping(tree)

    # forms of ORDER BY and LIMIT that are not translated, then the clauses of the later steps:
    _refuse_unsupported_order_and_limit(tree)
    # SELECT DISTINCT is translated, DISTINCT ON (…) is not:
    for select in selects:
        distinct: exp.Expr | None = select.args.get("distinct")
        if distinct is not None and distinct.args.get("on") is not None:
            raise UnsupportedSQLError("DISTINCT ON", _sql(distinct))

    # subqueries and LATERAL first; a derived table and a scalar subquery are translated, see
    # _extract_scalar_subqueries, and so is x [NOT] IN (SELECT …) as a conjunct of WHERE of a translated SELECT; the
    # SELECT of an EXISTS is checked below:
    exists_selects: list[exp.Select] = _exists_selects(tree)
    if tree.find(exp.Lateral) is not None:
        raise UnsupportedSQLError(
            "LATERAL", "a derived table cannot read the other tables of FROM"
        )
    # the SELECTs that are translated, and the IN subqueries among them, which hold no subquery of their own:
    translated: list[exp.Select] = [tree]
    in_subqueries: list[_InSubquery] = []
    for select in selects[1:]:
        if any(select is inner for inner in exists_selects):
            continue
        # the innermost SELECT around it, which find_all has visited before:
        parent: exp.Select = cast(exp.Select, select.parent_select)
        in_subquery_of_parent: _InSubquery | None = next(
            (each for each in _in_subqueries(parent) if each.select is select), None
        )
        # an IN subquery that a derived table computes may hold IN subqueries of its own, see _needs_derived_table:
        is_inside_translated: bool = any(parent is each for each in translated) and all(
            parent is not in_subquery.select
            or (
                in_subquery_of_parent is not None
                and _needs_derived_table(in_subquery.select)
            )
            for in_subquery in in_subqueries
        )
        # the derived table of the set operation of an IN subquery, see _wrap_set_operations, and a derived table that
        # an IN or EXISTS subquery reads:
        if _is_derived_table(select) and (
            parent.meta.get(_WRAPPED) == "subquery"
            or any(parent is in_subquery.select for in_subquery in in_subqueries)
            or any(parent is inner for inner in exists_selects)
        ):
            is_inside_translated = True
        if is_inside_translated and _is_derived_table(select):
            # DuckDB keeps no order of a derived table, and a LIMIT without order keeps any rows:
            place: str = (
                "a derived table"
                if _set_operation_of(select) is None
                else "a SELECT of a set operation"
            )
            if select.args.get("order") is not None:
                raise UnsupportedSQLError(
                    f"ORDER BY in {place}", "sort the rows of the outer query"
                )
            if select.args.get("limit") is not None:
                raise UnsupportedSQLError(f"LIMIT in {place}")
        elif is_inside_translated and in_subquery_of_parent is not None:
            # an IN subquery inside an IN subquery becomes a semi or anti join inside its derived table, which needs
            # one table and a column of it:
            if any(parent is each.select for each in in_subqueries) and (
                _needs_derived_table(select) or _in_subqueries(select)
            ):
                raise UnsupportedSQLError(
                    "subquery",
                    "an IN subquery inside an IN subquery reads one table, outputs a column of it and holds no "
                    "subquery of its own",
                )
            in_subqueries.append(in_subquery_of_parent)
        elif not (
            _is_scalar_subquery(select)
            and (
                is_inside_translated
                # before the unnesting, a scalar subquery of an IN or EXISTS subquery passes, as it may become a
                # derived table; the reason why one is not, see below:
                or (
                    not unnested
                    and (
                        any(parent is each.select for each in in_subqueries)
                        or any(parent is each for each in exists_selects)
                    )
                )
            )
        ):
            # the reason why the unnesting left a correlated subquery, see unnesting.unnest_correlated_subqueries:
            reason: str | None = select.meta.get(NOT_UNNESTED)
            raise UnsupportedSQLError(
                "subquery",
                "only a derived table, (SELECT …) AS t in FROM, a scalar subquery, (SELECT one value FROM …), and "
                "x IN (SELECT …) or x NOT IN (SELECT …) as a conjunct of WHERE are translated"
                + (
                    ""
                    if reason is None
                    else f"; a correlated one is not unnested: {reason}"
                ),
            )
        translated.append(select)
    for in_subquery in in_subqueries:
        _refuse_unsupported_in(in_subquery)
    _refuse_unsupported_exists(tree, unnested)
    # a parameter ($1, ?) of a prepared statement; _extract_scalar_subqueries uses placeholders of its own:
    if tree.find(exp.Placeholder, exp.Parameter) is not None:
        raise UnsupportedSQLError("a parameter")

    # predicates and functions without a counterpart in the expression trees; AND, OR and XOR are no functions, EXISTS
    # is checked above:
    if tree.find(exp.ILike) is not None:
        raise UnsupportedSQLError("ILIKE", "write LIKE, which is case-sensitive")
    for function in tree.find_all(exp.Func):
        # sqlglot takes CASE and each of its branches (an If) for functions:
        if (
            isinstance(
                function,
                (exp.Connector, exp.Case, exp.Coalesce, exp.Nullif, exp.Exists),
            )
            or (
                isinstance(function, exp.If)
                and isinstance(function.parent, exp.Case)
                and function.arg_key == "ifs"
            )
            or _is_date_literal(function)
            or type(function) in _AGGREGATES
            or type(function) in _STRING_FUNCTION_ARGUMENTS
        ):
            continue
        if isinstance(function, exp.Extract):
            _check_year_unit(function)
            continue
        # sqlglot calls every function it does not know ANONYMOUS; its name is the one in the query:
        name: str = (
            function.name.upper()
            if isinstance(function, exp.Anonymous)
            else function.sql_name()
        )
        raise UnsupportedSQLError(
            f"the function {name}",
            "only CASE, COALESCE, NULLIF, CAST('yyyy-mm-dd' AS DATE), DATE 'yyyy-mm-dd', extract(year FROM …), the "
            "string functions substring, trim, upper, lower, position and length (char_length) and the aggregates "
            "count, sum, avg, min and max are translated",
        )

    # the SELECT list of the query and of every derived table (a scalar subquery's when it is prepared): * and a.*
    # without a name, as they stand for several columns; an output that is no column with a name, unless the query
    # shows it under DuckDB's name, e.g. (o.total * 2), see _duckdb_name, the single value of a scalar subquery, which
    # needs no name, or an output of a derived table that a column alias names, e.g. count(*) in
    # (SELECT a, count(*) …) AS t(a, n):
    for select in selects:
        if select is not tree and not _is_derived_table(select):
            continue
        # only the first SELECT of a set operation names its columns; those of a scalar or IN subquery are not read:
        operation: exp.SetOperation | None = _set_operation_of(select)
        if operation is not None and (
            _first_select(operation) is not select or _wrapped(operation) == "subquery"
        ):
            continue
        # DuckDB's name of an output of the statement, also of the first SELECT of its set operation, is shown:
        shown: bool = select is tree or (
            operation is not None and _wrapped(operation) == "statement"
        )
        # the outputs that a column alias names, counted up to the first *, which stands for an unknown number:
        aliased: int = _column_alias_count(select) if not shown else 0
        for position, expression in enumerate(select.expressions):
            named: bool = isinstance(expression, exp.Alias)
            value: exp.Expr = _unwrap(expression.this if named else expression)
            is_star: bool = isinstance(value, exp.Star) or (
                isinstance(value, exp.Column) and isinstance(value.this, exp.Star)
            )
            if named and is_star:
                raise UnsupportedSQLError("* with a name", _sql(expression))
            if is_star:
                aliased = min(aliased, position)
            if (
                not named
                and not (is_subquery and select is tree)
                and position >= aliased
                and not isinstance(value, (exp.Column, exp.Star))
                and not (shown and _duckdb_name(value) is not None)
            ):
                raise UnsupportedSQLError(
                    "a computed output without a name",
                    f"{_sql(expression)}: name it with AS",
                )
    return tree


def _is_below(node: exp.Expr, top: exp.Expr) -> bool:
    """Whether a node still stands in a tree, below its top.

    :param node: The node.
    :param top: The top of the tree.
    :return: True if ``top`` is an ancestor of the node; False for a node of a subtree taken out of the tree.
    """
    parent: exp.Expr | None = node.parent
    while parent is not None and parent is not top:
        parent = parent.parent
    return parent is top


def _is_inside_in_or_exists(node: exp.Expr, top: exp.Expr) -> bool:
    """Whether a node stands inside an IN or EXISTS subquery below a node around it.

    :param node: The node, e.g. a scalar subquery.
    :param top: A node around it, e.g. the SELECT that is prepared.
    :return: True if an ``IN`` or ``EXISTS`` lies between the node and ``top``.
    """
    parent: exp.Expr | None = node.parent
    while parent is not None and parent is not top:
        if isinstance(parent, (exp.In, exp.Exists)):
            return True
        parent = parent.parent
    return False


def _exists_selects(tree: exp.Expr) -> list[exp.Select]:
    """The SELECTs of all EXISTS of a tree, also of an EXISTS inside a subquery, which a later check refuses.

    :param tree: The tree of the statement, without set operations.
    :return: The SELECTs, in the order of the tree; the parentheses of ``EXISTS ((SELECT …))`` removed.
    """
    return [_subquery_of(exists) for exists in tree.find_all(exp.Exists)]


def _subquery_of(exists: exp.Exists) -> exp.Select:
    """The SELECT of an EXISTS.

    :param exists: The EXISTS, in a tree without set operations.
    :return: The SELECT, without the parentheses of ``EXISTS ((SELECT …))``; another node, e.g. ``VALUES``, typed as
        a SELECT, which :func:`_refuse_unsupported_exists` refuses.
    """
    inner: exp.Expr = exists.this
    while isinstance(inner, (exp.Subquery, exp.Paren)):
        inner = inner.this
    return cast(exp.Select, inner)


def _exists_conjuncts(
    select: exp.Select,
) -> list[tuple[exp.Expr, exp.Exists, JoinKind]]:
    """The conjuncts ``EXISTS (…)`` and ``NOT EXISTS (…)`` of the WHERE of a SELECT, also in parentheses.

    :param select: The SELECT.
    :return: For each such conjunct: the conjunct, its EXISTS, and ``"semi"`` for EXISTS or ``"anti"`` for NOT EXISTS;
        in the order of WHERE. ``NOT NOT EXISTS (…)`` is none of them.
    """
    where: exp.Expr | None = select.args.get("where")
    conjuncts: list[tuple[exp.Expr, exp.Exists, JoinKind]] = []
    for part in [] if where is None else _flatten(_unwrap(where.this), exp.And):
        negated: bool = isinstance(part, exp.Not)
        inner: exp.Expr = _unwrap(part.this) if negated else part
        if isinstance(inner, exp.Exists):
            conjuncts.append((part, inner, "anti" if negated else "semi"))
    return conjuncts


def _refuse_unsupported_exists(tree: exp.Select, unnested: bool = True) -> None:
    """Refuses an EXISTS that is no conjunct of the WHERE of the query or of a derived table, and an EXISTS whose
    subquery is not translated.

    The subquery of a translated EXISTS is ``SELECT … FROM t WHERE condition``: one table, no GROUP BY, HAVING, ORDER
    BY, LIMIT or OFFSET; any other subquery and the other clauses are refused by the other checks. Its SELECT list,
    also with DISTINCT, is not read.

    :param tree: The tree of the statement, whose subqueries other than those of EXISTS are refused.
    :param unnested: Whether the correlated subqueries are unnested already; before, several tables, GROUP BY and
        HAVING pass.
    :raises UnsupportedSQLError: For an EXISTS whose subquery is no SELECT, e.g. ``EXISTS (VALUES (1))``; an EXISTS in
        the SELECT list, in an OR, under a NOT other than ``NOT EXISTS``, in ON, HAVING or a subquery; a subquery of
        EXISTS with several tables or a JOIN; or one of the clauses above.
    """
    for exists in tree.find_all(exp.Exists):
        if not isinstance(_subquery_of(exists), exp.Select):
            raise UnsupportedSQLError(
                "a subquery of EXISTS that is no SELECT",
                f"{_sql(exists)}: write EXISTS (SELECT … FROM t WHERE …)",
            )
    # the EXISTS conjuncts of the WHERE of the query and of its derived tables, also those inside a subquery:
    conjuncts: list[exp.Exists] = [
        exists
        for select in tree.find_all(exp.Select)
        if select is tree or _is_derived_table(select)
        for _, exists, _ in _exists_conjuncts(select)
    ]
    for exists in tree.find_all(exp.Exists):
        if all(exists is not conjunct for conjunct in conjuncts):
            raise UnsupportedSQLError(
                "EXISTS outside a conjunct of WHERE",
                "EXISTS and NOT EXISTS are translated as conjuncts of the WHERE of the query or of a derived table",
            )
    for select in _exists_selects(tree):
        # the reason why the unnesting left a correlated subquery, see unnesting.unnest_correlated_subqueries:
        reason: str | None = select.meta.get(NOT_UNNESTED)
        not_unnested: str = "" if reason is None else f"; it is not unnested: {reason}"
        if select.args.get("joins") and unnested:
            raise UnsupportedSQLError(
                "a subquery of EXISTS with several tables or a JOIN",
                "the subquery of EXISTS reads one table" + not_unnested,
            )
        for key, words in (
            ("group", "GROUP BY"),
            ("having", "HAVING"),
            ("order", "ORDER BY"),
            ("limit", "LIMIT"),
            ("offset", "OFFSET"),
        ):
            if select.args.get(key) and (unnested or key not in ("group", "having")):
                raise UnsupportedSQLError(
                    f"{words} in EXISTS", not_unnested.removeprefix("; ")
                )


def _is_derived_table(select: exp.Select) -> bool:
    """Whether a SELECT is the query of a derived table: in parentheses, maybe several, as an item of FROM.

    A SELECT of a set operation that is the query of a derived table counts as one, too.

    :param select: A SELECT inside the statement.
    :return: True for e.g. the inner SELECT of ``FROM (SELECT …) AS t`` or ``FROM orders o, ((SELECT …)) t``, and for
        both SELECTs of ``FROM (SELECT … UNION SELECT …) AS t``.
    """
    node: exp.Expr | None = select.parent
    if not isinstance(node, (exp.Subquery, exp.SetOperation)):
        return False
    while isinstance(node, (exp.Subquery, exp.SetOperation)):
        node = node.parent
    return isinstance(node, (exp.From, exp.Join))


def _check_set_operation(operation: exp.SetOperation) -> None:
    """Refuses a set operation outside of a derived table and the forms of set operations that are not translated.

    :param operation: A set operation of the statement, after :func:`_wrap_set_operations`.
    :raises ValueError: For ``UNION CORRESPONDING`` (also after EXCEPT and INTERSECT) and a side or kind of a set
        operation, e.g. ``INNER UNION``, which DuckDB's parser rejects; sqlglot reads CORRESPONDING as ``BY NAME`` of
        the kind ``INNER``.
    :raises UnsupportedSQLError: For a set operation inside EXISTS, ``UNION BY NAME``, and ORDER BY, LIMIT or OFFSET
        of a set operation inside a derived table or another set operation, or on parentheses around a SELECT or a
        set operation inside one; DuckDB accepts them all.
    """
    words: str = _SET_OPERATORS[type(operation)].upper()
    if any(operation.args.get(key) for key in ("kind", "side", "on")):
        raise ValueError(
            f"DuckDB has no {words} CORRESPONDING or {words} of a side or kind: match the columns by their order"
        )
    if operation.args.get("by_name"):
        raise UnsupportedSQLError(
            f"{words} BY NAME", "match the columns by their order"
        )
    top: exp.Expr = operation
    while isinstance(top.parent, exp.Subquery) and top.parent.args.get("alias") is None:
        top = top.parent
    if not isinstance(top.parent, (exp.SetOperation, exp.Subquery)):
        if operation.find_ancestor(exp.Exists) is not None:
            raise UnsupportedSQLError(
                f"{words} inside EXISTS", "EXISTS reads the rows of one table"
            )
        # e.g. a derived table without a name, which the checks of derived tables refuse:
        return
    # the clauses of the set operation, of its sides in parentheses and of the parentheses around it:
    nodes: list[exp.Expr] = [operation]
    for side in (operation.this, operation.expression):
        while isinstance(side, exp.Subquery):
            nodes.append(side)
            side = side.this
    for node in nodes:
        for key, clause in _MODIFIERS.items():
            if node.args.get(key) is not None:
                raise UnsupportedSQLError(
                    f"{clause} inside a set operation or of a set operation inside a derived table",
                    "sort and limit the rows of the outer query",
                )
    for key in _set_arguments(operation):
        if key not in {"this", "expression", "distinct"}:
            raise UnsupportedSQLError(_ARGUMENT_WORDS.get(key, key.upper()))


def _column_alias_count(select: exp.Select) -> int:
    """The number of column aliases of a derived table, e.g. 2 for ``(SELECT …) AS t(a, b)``.

    :param select: The query of a derived table, see :func:`_is_derived_table`, or its first SELECT if it is a set
        operation.
    :return: The number; 0 without column aliases, also for a derived table without a name, which
        :func:`_check_derived_table` refuses later.
    """
    subquery: exp.Expr | None = select.parent
    # the outermost of several pairs of parentheses carries the name, which _check_derived_table refuses:
    while isinstance(subquery, (exp.Subquery, exp.SetOperation)) and isinstance(
        subquery.parent, (exp.Subquery, exp.SetOperation)
    ):
        subquery = subquery.parent
    alias: exp.Expr | None = cast(exp.Subquery, subquery).args.get("alias")
    return 0 if alias is None else len(alias.args.get("columns") or [])


def _check_year_unit(extract: exp.Extract) -> None:
    """Refuses ``extract`` of another part of a date than the year, e.g. ``extract(month FROM …)``.

    DuckDB reads ``year``, ``years``, ``y``, ``yr`` and ``yrs`` as the year, in any case, as a word or as a string.

    :param extract: The call of extract.
    :raises UnsupportedSQLError: For any other unit, which DuckDB may accept, e.g. ``month`` or ``decade``.
    """
    unit: exp.Expr = extract.this
    text: str | None = (
        unit.name
        if isinstance(unit, exp.Var)
        or (isinstance(unit, exp.Literal) and unit.is_string)
        else None
    )
    if text is None or text.lower() not in _YEAR_UNITS:
        raise UnsupportedSQLError(
            f"extract of {_sql(unit)}", "only extract(year FROM date) is translated"
        )


def _is_scalar_subquery(select: exp.Select) -> bool:
    """Whether a SELECT is a scalar subquery: in parentheses, as a value of an expression.

    :param select: A SELECT inside the query.
    :return: True for e.g. ``(SELECT max(o.total) FROM orders o)`` in ``o.total = (…)``; False in FROM, after IN, ANY
        or ALL, inside a set operation or a WITH.
    """
    if not isinstance(select.parent, exp.Subquery):
        return False
    top: exp.Expr = select.parent
    while isinstance(top.parent, exp.Subquery):
        top = top.parent
    return top.arg_key != "query" and not isinstance(
        top.parent, (exp.From, exp.Join, exp.Lateral, exp.Any, exp.All)
    )


def _extract_scalar_subqueries(select: exp.Select) -> list[exp.Select]:
    """Takes the scalar subqueries out of a SELECT: each becomes the placeholder ``$n``, numbered from 1 in the order of
    the SQL text, which :func:`_expression` translates into a :class:`ScalarSubquery`.

    A derived table stays in FROM, an IN subquery in its IN, see :func:`_in_subqueries`, and the subquery of an EXISTS
    in it. A subquery inside a subquery stays in it; it is taken out when that subquery is prepared. The checks of the
    outer SELECT therefore see neither the columns nor the aggregates of a subquery.

    :param select: The SELECT, checked by :func:`_refuse_unsupported`, changed in place.
    :return: The SELECT of each subquery, subquery ``n`` at position ``n - 1``.
    :raises UnsupportedSQLError: For a subquery in GROUP BY, ORDER BY or LIMIT, inside an aggregate, or with ORDER BY,
        LIMIT or OFFSET of its own, all of which DuckDB accepts.
    """
    # the outermost parentheses of each subquery of this SELECT that is no derived table and no IN subquery, in the
    # order of the text:
    tops: list[exp.Subquery] = [
        node
        for node in select.walk(
            bfs=False, prune=lambda node: isinstance(node, exp.Subquery)
        )
        if isinstance(node, exp.Subquery)
        and not isinstance(node.parent, (exp.From, exp.Join))
        and not (isinstance(node.parent, exp.In) and node.arg_key == "query")
        # the subquery of an EXISTS, maybe in parentheses:
        and not isinstance(node.find_ancestor(exp.Exists, exp.Select), exp.Exists)
    ]
    subtrees: list[exp.Select] = []
    for number, top in enumerate(tops, start=1):
        ancestor: exp.Expr | None = top.parent
        while ancestor is not None and ancestor is not select:
            if type(ancestor) in _CLAUSES_WITHOUT_SUBQUERIES:
                raise UnsupportedSQLError(
                    f"a subquery in {_CLAUSES_WITHOUT_SUBQUERIES[type(ancestor)]}",
                    _sql(top),
                )
            if isinstance(ancestor, exp.AggFunc):
                raise UnsupportedSQLError(
                    "a subquery inside an aggregate",
                    f"{_sql(ancestor)}: aggregates do not skip NULL yet",
                )
            ancestor = ancestor.parent
        # the name that _prepare gives an output without a name of a set operation's first SELECT, see _outputs:
        alias: exp.Expr | None = top.args.get("alias")
        inner: exp.Expr = top
        while isinstance(inner, exp.Subquery):
            if set(_set_arguments(inner)) - ({"alias"} if inner is top else set()) != {
                "this"
            }:
                raise UnsupportedSQLError("ORDER BY or LIMIT of a subquery", _sql(top))
            inner = inner.this
        subtree: exp.Select = cast(exp.Select, inner)
        if any(subtree.args.get(key) for key in ("order", "limit", "offset")):
            raise UnsupportedSQLError("ORDER BY or LIMIT of a subquery", _sql(top))
        placeholder: exp.Expr = exp.Placeholder(this=str(number))
        top.replace(
            placeholder if alias is None else exp.Alias(this=placeholder, alias=alias)
        )
        subtrees.append(subtree)
    return subtrees


def _check_join(join: exp.Join) -> None:
    """Rejects a join that DuckDB rejects and refuses every join but a comma, ``[INNER] JOIN … ON``, ``CROSS JOIN``,
    ``LEFT|RIGHT|FULL [OUTER] JOIN … ON``, ``SEMI JOIN … ON`` and ``ANTI JOIN … ON``.

    :param join: A join of the FROM clause; a table after a comma is a join without any other argument.
    :raises ValueError: For a join that DuckDB's parser rejects: a side with a kind other than OUTER (``LEFT INNER``,
        ``RIGHT SEMI``), OUTER without a side, CROSS or POSITIONAL with a side, a kind or NATURAL, a join without the condition it needs (``a LEFT JOIN r``, ``a INNER
        JOIN r``, ``a SEMI JOIN r``, ``a ASOF JOIN r``), and ``CROSS``, ``NATURAL`` or ``POSITIONAL`` with ON or USING.
    :raises UnsupportedSQLError: For a join with USING and a NATURAL one, whose columns DuckDB merges in ``SELECT *``,
        an ASOF SEMI or ANTI JOIN, and as "explicit JOIN" for every other join, e.g. ``ASOF LEFT JOIN`` or
        ``POSITIONAL JOIN``.
    """
    arguments: set[str] = set(_set_arguments(join))
    side: str = str(join.args.get("side") or "").upper()
    kind: str = str(join.args.get("kind") or "").upper()
    method: str = str(join.args.get("method") or "").upper()
    written: str = _sql(join).strip()
    has_condition: bool = bool(arguments & {"on", "using"})
    # the combinations of DuckDB's grammar: a side only with OUTER or no kind, OUTER only with a side, CROSS without
    # side and method, POSITIONAL without side and kind:
    if not (
        method in ("", "NATURAL", "POSITIONAL", "ASOF")
        and side in ("", "LEFT", "RIGHT", "FULL")
        and kind in ("", "INNER", "OUTER", "CROSS", "SEMI", "ANTI")
        and (not side or kind in ("", "OUTER"))
        and (kind != "OUTER" or bool(side))
        and (kind != "CROSS" or not (side or method))
        and (method != "POSITIONAL" or not (side or kind))
    ):
        raise ValueError(f"DuckDB has no such join: {written}")
    needs_condition: bool = (
        bool(side) or kind in ("INNER", "SEMI", "ANTI") or method == "ASOF"
    )
    if needs_condition and not has_condition and method != "NATURAL":
        raise ValueError(f"a join needs ON or USING: {written}")
    if has_condition and (kind == "CROSS" or method in ("NATURAL", "POSITIONAL")):
        raise ValueError(f"a {method or kind} join has no ON or USING: {written}")
    # a table after a comma, a CROSS JOIN, an [INNER] JOIN with ON, a LEFT, RIGHT or FULL [OUTER] JOIN with ON (the
    # grammar check above allows no other kind with a side), and a SEMI or ANTI JOIN with ON:
    if arguments == {"this"} or (kind == "CROSS" and arguments == {"this", "kind"}):
        return
    if (
        not method
        and "on" in arguments
        and arguments <= {"this", "side", "kind", "on"}
        and (side in ("LEFT", "RIGHT", "FULL") or kind in ("", "INNER", "SEMI", "ANTI"))
    ):
        return
    if kind in ("SEMI", "ANTI") and "using" in arguments and not method:
        raise UnsupportedSQLError(
            f"{kind} JOIN … USING", "write ON with an equality per column"
        )
    if kind in ("SEMI", "ANTI") and method == "NATURAL":
        raise UnsupportedSQLError(
            f"NATURAL {kind} JOIN", "write ON with an equality per column"
        )
    if kind in ("SEMI", "ANTI") and method == "ASOF":
        raise UnsupportedSQLError(f"ASOF {kind} JOIN")
    # DuckDB merges the columns of USING and of NATURAL into one in SELECT *:
    if "using" in arguments and not method:
        raise UnsupportedSQLError(
            "JOIN … USING", "write ON with an equality per column"
        )
    if method == "NATURAL":
        raise UnsupportedSQLError(
            "NATURAL JOIN", "write ON with an equality per column"
        )
    raise UnsupportedSQLError(
        "explicit JOIN",
        "write [INNER] JOIN, LEFT, RIGHT or FULL JOIN, SEMI JOIN or ANTI JOIN … ON, or CROSS JOIN",
    )


def _in_subqueries(select: exp.Select) -> list[_InSubquery]:
    """The conjuncts of WHERE that are ``x IN (SELECT …)``, ``x NOT IN (SELECT …)`` or ``NOT (x IN (SELECT …))``.

    :param select: The SELECT statement.
    :return: The IN subqueries, in the order of WHERE; an IN subquery under OR, under two NOTs or outside WHERE is
        none of them.
    """
    where: exp.Expr | None = select.args.get("where")
    in_subqueries: list[_InSubquery] = []
    for conjunct in [] if where is None else _flatten(_unwrap(where.this), exp.And):
        # sqlglot parses x NOT IN (…) as NOT (x IN (…)):
        negated: bool = isinstance(conjunct, exp.Not)
        node: exp.Expr = _unwrap(conjunct.this) if negated else conjunct
        query: exp.Expr | None = node.args.get("query")
        # a subquery in two pairs of parentheses, maybe with a LIMIT outside the inner pair, is none:
        if (
            isinstance(node, exp.In)
            and isinstance(query, exp.Subquery)
            and set(_set_arguments(query)) == {"this"}
        ):
            subquery: exp.Expr = query.this
            if isinstance(subquery, exp.Select):
                in_subqueries.append(_InSubquery(conjunct, node, subquery, negated))
    return in_subqueries


def _needs_derived_table(select: exp.Select) -> bool:
    """Whether the rows of an IN subquery are no column of one of its tables, so a derived table computes them.

    :param select: The SELECT of the IN subquery, checked by :func:`_refuse_unsupported_in`.
    :return: True for a subquery with GROUP BY or HAVING, with several tables, with an output that is no column
        (an aggregate or an expression), or with IN subqueries of its own.
    """
    entry: exp.Expr = select.expressions[0]
    output: exp.Expr = _unwrap(entry.this if isinstance(entry, exp.Alias) else entry)
    return (
        bool(select.args.get("group"))
        or bool(select.args.get("having"))
        or bool(select.args.get("joins"))
        or not isinstance(output, (exp.Column, exp.Star))
        or bool(_in_subqueries(select))
    )


def _read_rows_from_derived_table(in_subquery: _InSubquery, tree: exp.Select) -> None:
    """Moves the SELECT of an IN subquery into a derived table that the subquery reads, see
    :func:`_needs_derived_table`.

    ``x IN (SELECT y FROM t … GROUP BY … HAVING …)`` becomes ``x IN (SELECT * FROM (SELECT y FROM t … GROUP BY …
    HAVING …) AS unnamed_subquery)``, so the semi join reads the rows as it reads any derived table; so does a
    subquery over several tables or with an aggregate or an expression as its output. The alias is DuckDB's name for
    a derived table without one, followed by ``_1``, ``_2``, … if the statement has it already. An output without a
    name, e.g. ``sum(l.quantity)``, gets the name ``_col_0``, with ``_`` appended until it is no name written in the
    statement, so no clause of the subquery reads it; DuckDB's name of it is never shown, as IN reads only its values.

    :param in_subquery: The IN subquery, checked by :func:`_refuse_unsupported_in`; its SELECT is replaced in the
        tree, so ``in_subquery.select`` no longer stands in it afterwards.
    :param tree: The statement that holds it, whose aliases the new alias avoids.
    """
    taken: set[str] = {
        node.name.lower() for node in tree.find_all(exp.Table, exp.TableAlias)
    } | {table.alias.lower() for table in tree.find_all(exp.Table)}
    alias: str = "unnamed_subquery"
    number: int = 0
    while alias in taken:
        number += 1
        alias = f"unnamed_subquery_{number}"
    select: exp.Select = in_subquery.select.copy()
    output: exp.Expr = select.expressions[0]
    if not isinstance(output, exp.Alias) and not isinstance(
        _unwrap(output), (exp.Column, exp.Star)
    ):
        names: set[str] = {
            identifier.name.lower() for identifier in tree.find_all(exp.Identifier)
        }
        name: str = "_col_0"
        while name in names:
            name += "_"
        output.replace(exp.alias_(output.copy(), name))
    in_subquery.select.replace(
        exp.select("*").from_(
            exp.Subquery(
                this=select,
                alias=exp.TableAlias(this=exp.to_identifier(alias)),
            )
        )
    )


def _refuse_unsupported_in(in_subquery: _InSubquery) -> None:
    """Refuses the forms of ``x [NOT] IN (SELECT …)`` that are not translated, or that DuckDB rejects.

    Only a column ``x`` and a subquery ``SELECT y FROM … WHERE condition GROUP BY columns HAVING condition``, all
    clauses after FROM optional, whose output ``y`` is one value (or ``*`` of a table with one column, checked after
    the lookup), are translated; the subquery becomes a derived table unless it reads one table and ``y`` is a column
    of it, see :func:`_needs_derived_table`.

    What DuckDB rejects is checked first, so it is a ValueError also when the IN is not translated; only a ``*`` that
    stands for several columns is known after the lookup, so in a subquery that is refused here it is not found.

    :param in_subquery: The IN subquery, a conjunct of WHERE.
    :raises ValueError: For a subquery with more than one output, as DuckDB returns one column to IN, a row of values
        ``(a, b)`` as the operand, which DuckDB cannot compare with one column, an aggregate in the subquery's WHERE or
        GROUP BY or in the operand ``x`` (which stands in WHERE), ``t.*`` as the output of a subquery whose SELECT list
        sees no table ``t``, or ``*`` as the output of a subquery over several tables (not counting those of a SEMI or
        ANTI JOIN).
    :raises UnsupportedSQLError: For a subquery with ORDER BY or LIMIT (also FETCH), or an operand ``x`` that is no
        column.
    """
    select: exp.Select = in_subquery.select
    operand: exp.Expr = _unwrap(in_subquery.node.this)
    if len(select.expressions) != 1:
        raise ValueError(
            f"Subquery returns {len(select.expressions)} columns - expected 1: {_sql(in_subquery.node)}"
        )
    if isinstance(operand, exp.Tuple):
        raise ValueError(
            f"Cannot compare a row of {len(operand.expressions)} values with one column in IN: "
            f"{_sql(in_subquery.node)}"
        )
    _check_aggregate_places(select)
    if operand.find(exp.AggFunc) is not None:
        raise ValueError(f"WHERE cannot contain aggregates: {_sql(operand)}")
    entry: exp.Expr = select.expressions[0]
    output: exp.Expr = _unwrap(entry.this if isinstance(entry, exp.Alias) else entry)
    # the items of FROM that the subquery's SELECT list sees, not those of a SEMI or ANTI JOIN:
    joins: list[exp.Join] = select.args.get("joins") or []
    items: list[exp.Expr] = [select.args["from_"].this] + [
        join.this for join in joins if not _is_semi_or_anti(join)
    ]
    # DuckDB's identifiers match without regard to case, also quoted ones:
    if (
        isinstance(output, exp.Column)
        and isinstance(output.this, exp.Star)
        and all(output.table.lower() != item.alias_or_name.lower() for item in items)
    ):
        raise ValueError(
            f'Referenced table "{output.table}" not found in the subquery: {_sql(output)}'
        )
    # * without EXCLUDE, REPLACE or RENAME stands for the columns of every item, at least one of each:
    if (
        isinstance(output, exp.Star)
        and not any(output.args.values())
        and len(items) > 1
    ):
        raise ValueError(
            f"Subquery returns more than 1 column - expected 1: {_sql(in_subquery.node)}"
        )
    if select.args.get("order") or select.args.get("limit"):
        raise UnsupportedSQLError("an IN subquery with ORDER BY or LIMIT")
    if not isinstance(operand, exp.Column):
        raise UnsupportedSQLError(
            "an expression on the left of IN (SELECT …)", _sql(operand)
        )


def _refuse_unsupported_grouping(tree: exp.Select) -> None:
    """Refuses the forms of GROUP BY and of aggregates that are not translated, see :func:`_refuse_unsupported`.

    :param tree: The tree of the statement, a SELECT.
    :raises UnsupportedSQLError: For GROUP BY ALL, ROLLUP, CUBE, GROUPING SETS, ``GROUP BY ()``, a window function,
        or ORDER BY or FILTER inside an aggregate.
    """
    for group in tree.find_all(exp.Group):
        if group.args.get("all"):
            raise UnsupportedSQLError("GROUP BY ALL", "list the group keys")
        for key in group.expressions:
            if type(key) in _GROUPING_FORMS:
                raise UnsupportedSQLError(_GROUPING_FORMS[type(key)])
    if tree.find(exp.Window) is not None:
        raise UnsupportedSQLError("a window function (OVER)")
    for aggregate in tree.find_all(exp.AggFunc):
        # DISTINCT inside an aggregate is translated; _aggregate rejects the forms that DuckDB rejects, e.g.
        # count(DISTINCT a, b):
        if isinstance(aggregate.this, exp.Order):
            raise UnsupportedSQLError("ORDER BY inside an aggregate", _sql(aggregate))
    if tree.find(exp.Filter) is not None:
        raise UnsupportedSQLError("FILTER of an aggregate")


def _refuse_unsupported_order_and_limit(tree: exp.Select) -> None:
    """Refuses the forms of ORDER BY and LIMIT that are not translated, see :func:`_refuse_unsupported`.

    sqlglot fills ``nulls_first`` with DuckDB's default, NULL last, so an explicit ``NULLS LAST`` cannot be told apart
    from the default and is accepted.

    :param tree: The tree of the statement, a SELECT.
    :raises UnsupportedSQLError: For ``ORDER BY ALL``, ``NULLS FIRST``, ``FETCH FIRST`` or ``LIMIT … %``
        (``PERCENT``).
    """
    order: exp.Expr | None = tree.args.get("order")
    for ordered in order.expressions if order is not None else []:
        if isinstance(ordered.this, exp.Var) and ordered.this.name.upper() == "ALL":
            raise UnsupportedSQLError("ORDER BY ALL", "list the outputs")
        if ordered.args.get("nulls_first"):
            raise UnsupportedSQLError(
                "NULLS FIRST", "only DuckDB's default, NULLS LAST, is translated"
            )
    limit: exp.Expr | None = tree.args.get("limit")
    if isinstance(limit, exp.Fetch):
        raise UnsupportedSQLError("FETCH", "write LIMIT")
    options: exp.Expr | None = (
        None if limit is None else limit.args.get("limit_options")
    )
    if options is not None and options.args.get("percent"):
        raise UnsupportedSQLError("LIMIT … PERCENT", "write the number of rows")


def _check_aggregate_places(select: exp.Select) -> None:
    """Rejects an aggregate in WHERE (also in the WHERE of EXISTS), in the ON condition of a join or in GROUP BY, as
    DuckDB does.

    It runs before and after sqlglot's ``qualify``: only after it, a GROUP BY number or an output name in GROUP BY or
    WHERE stands for the output it names, e.g. ``count(*)`` in ``SELECT count(*) AS c … GROUP BY 1``.

    :param select: The SELECT statement, already checked by :func:`_refuse_unsupported`.
    :raises ValueError: For an aggregate in WHERE, ON or GROUP BY.
    """
    where: exp.Expr | None = select.args.get("where")
    # an aggregate of a subquery, e.g. in the SELECT list of EXISTS (see _check_exists_aggregates) or in the SELECT
    # list or the HAVING of an IN subquery, belongs to the subquery:
    if where is not None and any(
        not _in_subquery_of(aggregate, select)
        for aggregate in where.find_all(exp.AggFunc)
    ):
        raise ValueError(f"WHERE cannot contain aggregates: {_sql(where.this)}")
    for join in select.args.get("joins") or []:
        on: exp.Expr | None = join.args.get("on")
        if on is not None and on.find(exp.AggFunc) is not None:
            # DuckDB's message names WHERE for an ON, too:
            raise ValueError(f"WHERE cannot contain aggregates: {_sql(on)}")
    group: exp.Expr | None = select.args.get("group")
    for key in group.expressions if group is not None else []:
        if key.find(exp.AggFunc) is not None:
            raise ValueError(f"GROUP BY cannot contain aggregates: {_sql(key)}")


def _in_subquery_of(aggregate: exp.AggFunc, select: exp.Select) -> bool:
    """Whether an aggregate belongs to a subquery of a SELECT, whose own check sees it, not to the SELECT itself.

    :param aggregate: The aggregate, inside the SELECT.
    :param select: The SELECT.
    :return: True for e.g. ``sum(l.quantity)`` in ``WHERE x IN (SELECT … GROUP BY … HAVING sum(l.quantity) > 300)``
        and ``max(o.id)`` in ``WHERE x IN (SELECT max(o.id) FROM orders o GROUP BY o.customer_id)``.
    """
    return aggregate.find_ancestor(exp.Select) is not select


def _check_group_numbers(select: exp.Select) -> None:
    """Rejects a GROUP BY number below 1, e.g. ``GROUP BY 0`` or ``GROUP BY -1``, as DuckDB does.

    sqlglot rejects a GROUP BY number above the number of outputs itself, but takes ``GROUP BY 0`` as the last output;
    so this check runs before ``qualify``.

    :param select: The SELECT statement, already checked by :func:`_refuse_unsupported`.
    :raises ValueError: For a GROUP BY number below 1.
    """
    group: exp.Expr | None = select.args.get("group")
    for key in group.expressions if group is not None else []:
        # sqlglot reads -1 as the negation of the literal 1:
        negated: bool = isinstance(key, exp.Neg)
        number: exp.Expr = _unwrap(key.this) if negated else key
        if (
            isinstance(number, exp.Literal)
            and number.is_int
            and (negated or int(number.this) < 1)
        ):
            raise ValueError(
                f"the GROUP BY number {_sql(key)} is out of range: outputs are numbered from 1"
            )


def _check_order_numbers(select: exp.Select, sql: str) -> None:
    """Rejects a literal in ORDER BY that DuckDB rejects, refuses a unary plus and removes the parentheses around every
    item.

    As in DuckDB, a number, also in parentheses (``(1)``), names an output by its position, and a negated number
    (``-1``, ``-0``) or a number below 1 is out of range; a literal that is no integer (``1.5``, ``.5``, ``1e0``,
    ``'x'``, ``NULL``) sorts by a constant, which DuckDB rejects. DuckDB reads an item after a unary plus as an
    expression: ``+1`` (also ``+(1)``, ``- +1``) is a constant, which does not sort, and in ``+total`` the name is a
    column, not an output name. sqlglot drops the plus, so such an item is refused here, after every other item has
    been checked. DuckDB's parser drops the parentheses around an item, so ``(total)`` names the output ``total`` as
    ``total`` does. sqlglot would take ``ORDER BY 0`` as the last output, ``(1)`` as a constant and ``(total)`` as a
    column, so this check runs before ``qualify``, which resolves a number to the name of its output and rejects a
    number above the number of outputs.

    :param select: The SELECT statement, changed in place.
    :param sql: The SQL text of the statement, whose tokens show a unary plus.
    :raises ValueError: For a number out of range or a literal that is no integer.
    :raises UnsupportedSQLError: For an item after a unary plus, which DuckDB may accept.
    """
    order: exp.Expr | None = select.args.get("order")
    if order is None:
        return
    refusal: UnsupportedSQLError | None = None
    for ordered, after_plus in zip(
        order.expressions, _unary_plus_items(sql), strict=True
    ):
        written: exp.Expr = ordered.this
        item: exp.Expr = _unwrap(written)
        ordered.set("this", item)
        if after_plus:
            refusal = refusal or UnsupportedSQLError(
                "a unary plus in ORDER BY",
                f"{_sql(written)}: DuckDB reads +1 as a constant and the name in +total as a column, not as an output",
            )
            continue
        # DuckDB reads -1 and -1.5 as literals, too:
        negated: bool = isinstance(item, exp.Neg)
        literal: exp.Expr = _unwrap(item.this) if negated else item
        if negated and not (isinstance(literal, exp.Literal) and literal.is_number):
            continue
        if isinstance(literal, exp.Null) or (
            isinstance(literal, exp.Literal) and not literal.is_int
        ):
            raise ValueError(
                f"ORDER BY a literal that is no integer has no effect: {_sql(written)}"
            )
        if isinstance(literal, exp.Literal):
            if negated or int(literal.this) < 1:
                raise ValueError(
                    f"the ORDER BY number {_sql(written)} is out of range: outputs are numbered from 1"
                )
            ordered.set("this", literal)
    if refusal is not None:
        raise refusal


def _unary_plus_items(sql: str) -> list[bool]:
    """Whether a unary plus stands at the start of each item of ORDER BY, maybe after parentheses and minus signs.

    sqlglot drops a unary plus from the tree, so the tokens of the SQL text are read: the items follow the ORDER BY of
    the statement up to LIMIT, OFFSET, FETCH, ``;`` or the closing parenthesis or end that ends it and are separated
    by the commas at its depth. The ORDER BY of the statement is the last one outside of any parentheses but those
    that open the text, which may enclose a set operation with its ORDER BY, e.g. ``((A UNION B) ORDER BY 1) LIMIT
    2``. :func:`_refuse_unsupported` has refused every other ORDER BY, e.g. one inside an aggregate.

    :param sql: The SQL text of a SELECT statement or of a set operation.
    :return: One flag per item of ORDER BY, in order: True for e.g. ``+1``, ``+total``, ``(+ o.id)`` or ``- +1``;
        False for ``1``, ``(total)``, ``-1`` or ``o.id + +1``. Empty without ORDER BY.
    """
    flags: list[bool] = []
    # the depth of the ORDER BY whose items are read, None outside of them:
    order_depth: int | None = None
    # whether the tokens read so far of the current item are all (, - or +:
    at_start: bool = False
    # per open parenthesis, whether it opens the text (only opening parentheses stand before it):
    opens_text: list[bool] = []
    only_openings: bool = True
    for token in sqlglot.tokenize(sql, read="duckdb"):
        kind: TokenType = token.token_type
        depth: int = len(opens_text)
        if kind == TokenType.ORDER_BY and all(opens_text):
            # a later ORDER BY of the statement replaces one of a SELECT in the parentheses that open the text:
            order_depth, at_start, flags = depth, True, [False]
            only_openings = False
            continue
        if order_depth == depth:
            if kind == TokenType.COMMA:
                at_start = True
                flags.append(False)
                continue
            if kind in _ORDER_BY_ENDS or kind in _CLOSING:
                order_depth = None
        at_start = at_start and kind in _SIGNS
        if order_depth is not None and at_start and kind == TokenType.PLUS:
            flags[-1] = True
        if kind in _OPENING:
            opens_text.append(only_openings)
        elif kind in _CLOSING and opens_text:
            opens_text.pop()
        only_openings = only_openings and kind in _OPENING
    return flags


def _select_items_with_hidden_tokens(sql: str) -> list[bool]:
    """Whether each item of the SELECT list of a query holds a unary plus or a number with a leading point (``.5``).

    sqlglot's tree shows neither, so the tokens of the SQL text are read: the items follow the first SELECT outside
    of any parentheses (after the common table expressions, maybe after ``FROM …`` as DuckDB allows) up to the next
    clause outside of any parentheses (FROM, WHERE, …, but not a keyword after a point or AS, which is a column such
    as ``t.offset`` or a name such as ``AS limit``) and are separated by the commas outside of any parentheses; a comma before that clause ends the
    list, as in DuckDB. A plus is unary after the SELECT, a comma, an opening
    parenthesis, ``DISTINCT``, ``ALL`` or a sign of arithmetic, which covers columns and the outputs that
    :func:`_duckdb_name` names; a number has a leading point if a point stands before it.

    :param sql: The SQL text of the query, a SELECT statement, maybe after WITH.
    :return: One flag per item, in order; e.g. True for ``+o.id``, ``o.id * +2`` or ``.5 * o.total``, False for
        ``o.id + 2`` or ``0.5 * o.total``.
    """
    flags: list[bool] = []
    depth: int = 0
    previous: TokenType | None = None
    for token in sqlglot.tokenize(sql, read="duckdb"):
        kind: TokenType = token.token_type
        if depth == 0 and kind == TokenType.SELECT and not flags:
            flags.append(False)
        elif (
            flags
            and depth == 0
            and kind in _SELECT_LIST_ENDS
            # the FROM of IS [NOT] DISTINCT FROM belongs to the item:
            and not (kind == TokenType.FROM and previous == TokenType.DISTINCT)
            # a keyword after a point is a column, e.g. t.offset, and one after AS a name, e.g. AS limit:
            and previous not in (TokenType.DOT, TokenType.ALIAS)
        ):
            # a comma at the end of the list starts no item:
            if previous == TokenType.COMMA:
                flags.pop()
            break
        elif flags and depth == 0 and kind == TokenType.COMMA:
            flags.append(False)
        elif flags and (
            (kind == TokenType.PLUS and previous in _BEFORE_UNARY_PLUS)
            or (kind == TokenType.NUMBER and previous == TokenType.DOT)
        ):
            flags[-1] = True
        depth += (kind in _OPENING) - (kind in _CLOSING)
        previous = kind
    return flags


def _has_hidden_tokens(sql: str) -> bool:
    """Whether the SQL text holds a unary plus or a number with a leading point anywhere, the tokens that
    :func:`_select_items_with_hidden_tokens` looks for in the SELECT list.

    :param sql: The SQL text.
    :return: True if a plus follows a token after which it is unary, or a number follows a point.
    """
    previous: TokenType | None = None
    for token in sqlglot.tokenize(sql, read="duckdb"):
        kind: TokenType = token.token_type
        if (kind == TokenType.PLUS and previous in _BEFORE_UNARY_PLUS) or (
            kind == TokenType.NUMBER and previous == TokenType.DOT
        ):
            return True
        previous = kind
    return False


def _in_parentheses(select: exp.Select) -> bool:
    """Whether a SELECT of a set operation stands in parentheses, also as a part of a set operation in parentheses.

    :param select: A SELECT of a set operation.
    :return: True for ``A`` in ``(A) UNION B`` and in ``(A UNION B) INTERSECT C``.
    """
    node: exp.Expr = select
    while isinstance(node.parent, exp.SetOperation) or (
        isinstance(node.parent, exp.Subquery) and node.parent.args.get("alias") is None
    ):
        node = node.parent
        if isinstance(node, exp.Subquery):
            return True
    return False


def _limit(select: exp.Select) -> int | None:
    """The number of rows of LIMIT, which must be an integer literal.

    DuckDB computes the limit from any constant and casts it to a BIGINT; only an integer literal is translated. A
    limit that DuckDB rejects is a ValueError also when it is no integer literal, see :func:`_limit_count`.

    :param select: The SELECT statement, already checked by :func:`_refuse_unsupported`.
    :return: The number, 0 or larger; None without LIMIT.
    :raises UnsupportedSQLError: For any other limit that is no integer literal, e.g. ``1.5``, ``'2'``, ``NULL`` or
        ``1 + 1``, which DuckDB accepts.
    :raises ValueError: For a limit that reads a column or holds an aggregate, a constant that DuckDB rejects (see
        :func:`_constant`), or a value that is negative or above 2⁶³ - 1, DuckDB's largest, after DuckDB's rounding
        (``-0`` and ``-0.4`` are 0, as in DuckDB), a date or a string that DuckDB cannot cast, see :func:`_limit_count`.
    """
    limit: exp.Expr | None = select.args.get("limit")
    if limit is None:
        return None
    written: exp.Expr = limit.expression
    # DuckDB computes the limit before it reads any row:
    if written.find(exp.Column) is not None:
        raise ValueError(f"LIMIT cannot read a column: {_sql(written)}")
    if written.find(exp.AggFunc) is not None:
        raise ValueError(f"LIMIT cannot hold an aggregate: {_sql(written)}")
    refusal: UnsupportedSQLError = UnsupportedSQLError(
        f"LIMIT {_sql(written)}", "write the number of rows, e.g. LIMIT 10"
    )
    try:
        value: _ConstantValue = _constant(written)
    except UnsupportedSQLError as error:
        raise refusal from error
    count: int | None = _limit_count(value, written)
    if count is not None and count < 0:
        raise ValueError(f"LIMIT cannot be negative: {_sql(written)}")
    if count is not None and count > _LARGEST_LIMIT:
        raise ValueError(
            f"the LIMIT {_sql(written)} is out of range: DuckDB's largest limit is 2^63 - 1"
        )
    # sqlglot reads -1 as the negation of the literal 1:
    unwrapped: exp.Expr = _unwrap(written)
    number: exp.Expr = (
        _unwrap(unwrapped.this) if isinstance(unwrapped, exp.Neg) else unwrapped
    )
    if count is None or not (isinstance(number, exp.Literal) and number.is_int):
        raise refusal
    return count


def _limit_count(value: _ConstantValue, written: exp.Expr) -> int | None:
    """The number of rows that DuckDB takes for the value of a LIMIT, as it casts the value to a BIGINT.

    DuckDB rounds a DECIMAL half away from zero (``-0.5`` is -1) and a DOUBLE half to even (``-0.5e0`` is 0) and
    rejects a date and a DOUBLE infinity or NaN (``1 / 0``). It casts a string with ASCII digits, maybe with a sign, a
    decimal point, an exponent, underscores between digits and whitespace around, to the number it spells, rounded
    half away from zero (``'1.5'`` is 2, ``'-0.5'`` is -1), and a string ``0x…`` or ``0b…`` to a hexadecimal or binary
    number; it rejects any other string, e.g. ``'1abc'``, ``'٣'`` or ``'1 2'``.

    :param value: The value of the limit.
    :param written: The limit as written, for the message.
    :return: The number of rows, maybe negative or too large; for a string out of range -1 or 2⁶³, the next numbers
        out of range. None for a hexadecimal or binary string, which DuckDB accepts.
    :raises ValueError: For a date, an infinity, NaN or a string that DuckDB cannot cast, e.g. ``'abc'``.
    """
    if isinstance(value, datetime.date):
        raise ValueError(f"DuckDB cannot take a date as a limit: {_sql(written)}")
    if isinstance(value, str):
        if _BASED_INTEGER_PATTERN.fullmatch(value):
            return None
        if not _DECIMAL_STRING_PATTERN.fullmatch(value.strip(_ASCII_WHITESPACE)):
            raise ValueError(f"the LIMIT {_sql(written)} is no number")
        number: Decimal = Decimal(value.strip(_ASCII_WHITESPACE).replace("_", ""))
        # a bound before the rounding keeps e.g. '1e999999999' from becoming a huge integer:
        value = min(max(number, Decimal(-1)), Decimal(_LARGEST_LIMIT + 1))
    if isinstance(value, Decimal):
        return int(value.to_integral_value(rounding=ROUND_HALF_UP))
    # only a float can be infinite or NaN; math.isfinite would overflow on an int too large for a float:
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(
            f"the LIMIT {_sql(written)} is {value}: DuckDB cannot cast it to a BIGINT"
        )
    # round() rounds a float half to even:
    return round(value)


def _drop_parentheses_around_columns(select: exp.Select) -> None:
    """Removes the parentheses around an unnamed column or ``*`` of the SELECT list, so it keeps its name, as in DuckDB.

    sqlglot names ``(o.id)`` after the column but ``((o.id))`` ``_col_0``; DuckDB names both ``id``. DuckDB expands
    ``(*)`` and ``(o.*)`` as ``*`` and ``o.*``.

    :param select: The SELECT statement, changed in place.
    """
    for expression in list(select.expressions):
        if isinstance(expression, exp.Paren) and isinstance(
            _unwrap(expression), (exp.Column, exp.Star)
        ):
            expression.replace(_unwrap(expression))


def _is_date_literal(expression: exp.Expr) -> bool:
    """Whether an expression is ``CAST('…' AS DATE)`` or ``DATE '…'``, which sqlglot parses as the same cast.

    :param expression: The expression.
    :return: True for a CAST (not a TRY_CAST) of a string literal to DATE.
    """
    return (
        type(expression) is exp.Cast  # pylint: disable=unidiomatic-typecheck
        and expression.to.is_type(exp.DataType.Type.DATE)
        and isinstance(expression.this, exp.Literal)
        and expression.this.is_string
    )


def _sql(expression: exp.Expr) -> str:
    """Writes an expression as SQL for a message, without the quotes that sqlglot puts around resolved names.

    :param expression: The expression, e.g. the column ``"o"."id"``.
    :return: The SQL, e.g. ``o.id``; a scalar subquery that has been taken out is ``(subquery 1)``.
    """
    # the placeholder $n of a scalar subquery, see _extract_scalar_subqueries, is written as (subquery n):
    shown: exp.Expr = expression.transform(
        lambda node: (
            exp.Var(this=f"(subquery {node.this})")
            if isinstance(node, exp.Placeholder)
            else node
        )
    )
    return shown.sql("duckdb", identify=False, normalize=False).replace('"', "")


def _set_arguments(node: exp.Expr) -> list[str]:
    """The keys of the arguments of a node that are set, i.e. neither None, False nor empty.

    :param node: The node.
    :return: The keys.
    """
    return [key for key, value in node.args.items() if value not in (None, False, [])]


def _check_structure(select: exp.Select) -> None:
    """Refuses every argument of the SELECT, its FROM list, its tables and its SELECT list that is not translated.

    An item of FROM is a table or a derived table: a SELECT in one pair of parentheses with a name, maybe with column
    aliases, e.g. ``(SELECT …) AS t(a, b)``; column aliases of a table are refused.

    :param select: The SELECT statement, already checked by :func:`_refuse_unsupported`.
    :raises UnsupportedSQLError: For an argument that is not translated, e.g. OFFSET or a table function, a derived
        table without a name or in two pairs of parentheses.
    """
    nodes: list[exp.Expr] = [select, select.args["from_"]]
    nodes.extend(select.args.get("joins") or [])
    clauses: list[exp.Expr] = [
        select.args[key]
        for key in ("group", "having", "order", "limit")
        if select.args.get(key)
    ]
    order: exp.Expr | None = select.args.get("order")
    clauses.extend(order.expressions if order is not None else [])
    for source in list(nodes[1:]):
        if isinstance(source.this, exp.Subquery) and isinstance(
            source.this.this, (exp.Select, exp.SetOperation)
        ):
            _check_derived_table(source.this)
            continue
        # sqlglot reads (a JOIN b ON …) as a table in parentheses that holds the joins:
        if isinstance(source.this, exp.Subquery) and source.this.find(exp.Join):
            raise UnsupportedSQLError(
                "joins in parentheses",
                f"{_sql(source.this)}: write the joins without parentheses",
            )
        # sqlglot reads a JOIN b JOIN c ON … ON …, a join of b and c that DuckDB nests, as a table b with joins:
        if isinstance(source.this, exp.Table) and source.this.args.get("joins"):
            raise UnsupportedSQLError(
                "nested joins",
                f"{_sql(source.this)}: write the ON of each JOIN directly after it",
            )
        if not isinstance(source.this, exp.Table) or not isinstance(
            source.this.this, exp.Identifier
        ):
            raise UnsupportedSQLError(
                f"{_sql(source.this)} in FROM",
                "FROM lists tables and derived tables only",
            )
        nodes.append(source.this)
        if source.this.args.get("alias") is not None:
            nodes.append(source.this.args["alias"])
    # an entry of the SELECT list and the column or * it names; arithmetic is checked by its translation:
    for expression in select.expressions:
        value: exp.Expr = _unwrap(
            expression.this if isinstance(expression, exp.Alias) else expression
        )
        nodes.extend(
            node
            for node in dict.fromkeys((expression, value))
            if type(node) in _ALLOWED_ARGUMENTS
        )
        if isinstance(value, exp.Column) and isinstance(value.this, exp.Star):
            nodes.append(value.this)
    nodes.extend(clauses)
    # a column name has at most two parts (n.name), anywhere in the query; sqlglot reads x.y.z.w as a Dot:
    for column in select.find_all(exp.Column, exp.Dot):
        if (
            isinstance(column, exp.Dot)
            or column.args.get("db")
            or column.args.get("catalog")
        ):
            raise UnsupportedSQLError(
                "a column name with three or more parts", _sql(column)
            )
    for node in nodes:
        for key in _set_arguments(node):
            if key not in _ALLOWED_ARGUMENTS[type(node)]:
                raise UnsupportedSQLError(_ARGUMENT_WORDS.get(key, key.upper()))


def _check_derived_table(subquery: exp.Subquery) -> None:
    """Refuses a derived table without a name and every argument of it that is not translated.

    :param subquery: The derived table, an item of FROM.
    :raises UnsupportedSQLError: For a derived table without a name (DuckDB calls it ``unnamed_subquery``) or with an
        argument other than its query and its name, e.g. TABLESAMPLE.
    """
    alias: exp.Expr | None = subquery.args.get("alias")
    if alias is None or not alias.name:
        raise UnsupportedSQLError(
            "a derived table without a name", "name it with AS, e.g. (SELECT …) AS t"
        )
    for node, allowed in ((subquery, {"this", "alias"}), (alias, {"this", "columns"})):
        for key in _set_arguments(node):
            if key not in allowed:
                raise UnsupportedSQLError(_ARGUMENT_WORDS.get(key, key.upper()))


def _look_up_tables(
    select: exp.Select,
    store: SchemaCheckingStore,
    TA_id: int | None,
    namespace: str,
    relation_names: RelationNames,
    outer: _Scopes,
    around: tuple[_Relations, ...],
) -> _Relations:
    """Looks up every table of the FROM list, of each IN subquery and of each EXISTS in the catalog, translates every
    derived table and gives every relation its name, unique in the whole query.

    A table written without a namespace gets ``namespace``, so sqlglot later resolves it to that table. Every item of
    FROM gets its name before the relations of a derived table's query, so an item keeps its alias as its name. A
    derived table is replaced in ``select`` by a placeholder table of the namespace ``derived table``, whose columns
    sqlglot finds in the schema of the derived table. The tables of EXISTS follow all others, so each comes after the
    table it correlates with in the nodes of the graph.

    :param select: The SELECT statement with lower-case identifiers, changed in place.
    :param store: The store whose catalog has the tables.
    :param TA_id: The transaction the tables are looked up in.
    :param namespace: The namespace of a table written without one.
    :param relation_names: The names given to the relations of the whole query so far.
    :param outer: The relations of the enclosing SELECTs, see :data:`_Scopes`.
    :param around: The relations of the queries around the scalar subquery that holds the SELECT, see
        :func:`_translate_select`.
    :return: The names and schemas of the relations, in the order of the FROM list followed by the tables of the IN
        subqueries and of EXISTS, and the joined relations of the SEMI and ANTI JOINs, of the IN subqueries and of
        EXISTS.
    :raises ValueError: If a name is malformed, an alias repeats among the relations that the query sees or a joined
        relation repeats the alias of the relation on its left (DuckDB: duplicate alias), the namespace is
        ``catalog``, a table does not exist, or the query of a derived table is invalid, see :func:`_derived_schema`.
    :raises UnsupportedSQLError: If any other alias repeats, which DuckDB accepts as the query does not see a joined
        relation, e.g. ``a SEMI JOIN b ON … , b``, the table of an IN subquery has the alias of a relation of the
        query, e.g. ``FROM t WHERE t.a IN (SELECT t.b FROM t)``, so has the table of an EXISTS, which hides the table
        of the query with that alias inside the subquery, or the query of a derived table cannot be translated, see
        :func:`_derived_schema`; the derived table of an IN subquery (see :func:`_read_rows_from_derived_table`),
        which sees only the items of FROM, is refused as a correlated subquery when it reads one of them.
    """
    # every item with whether it is joined by a SEMI or ANTI JOIN, then the tables of the IN subqueries:
    sources: list[tuple[exp.Expr, bool]] = [(select.args["from_"].this, False)] + [
        (join.this, _is_semi_or_anti(join)) for join in select.args.get("joins") or []
    ]
    # a table, or the derived table of an IN subquery, see _read_rows_from_derived_table:
    in_tables: list[exp.Expr] = [
        in_subquery.select.args["from_"].this for in_subquery in _in_subqueries(select)
    ]
    sources.extend((table, True) for table in in_tables)
    # the tables of the EXISTS conjuncts of WHERE, each the one table of its subquery:
    exists_tables: list[exp.Table] = [
        _subquery_of(exists).args["from_"].this
        for _, exists, _ in _exists_conjuncts(select)
    ]
    sources.extend((table, True) for table in exists_tables)
    exists_aliases: set[str] = set()
    # the names of the items first, in the order of FROM:
    names: dict[str, RelationName] = {}
    joined: set[RelationName] = set()
    # the alias of the last item that the query sees, the left side of the SEMI and ANTI JOINs after it:
    left: str = ""
    for source, is_joined in sources:
        if isinstance(source, exp.Table):
            table_namespace: str = source.db or namespace
            check_name("namespace", table_namespace)
            if table_namespace == CATALOG_NAMESPACE:
                raise ValueError(
                    f"the namespace {CATALOG_NAMESPACE} is reserved for the catalog"
                )
            source.set("db", exp.to_identifier(table_namespace))
        alias: str = source.alias_or_name
        check_name("alias", alias)
        if alias in names and any(source is t for t in in_tables):
            raise UnsupportedSQLError(
                f"the alias {alias} twice in the query, the second time for the table of an IN subquery",
                "give the tables different aliases",
            )
        if alias in names and (
            any(source is t for t in exists_tables) or alias in exists_aliases
        ):
            raise UnsupportedSQLError(
                f"the alias {alias} twice in the query, once for the table of EXISTS",
                "give the tables different aliases",
            )
        if alias in names:
            if (not is_joined and names[alias] not in joined) or (
                is_joined and alias == left
            ):
                raise ValueError(f"the alias {alias} occurs twice in FROM")
            raise UnsupportedSQLError(
                f"the alias {alias} twice in FROM, once for a table of a SEMI or ANTI JOIN",
                "give the tables different aliases",
            )
        names[alias] = relation_names.fresh(alias)
        if any(source is t for t in exists_tables):
            exists_aliases.add(alias)
        if is_joined:
            joined.add(names[alias])
        else:
            left = alias

    # then the schemas: of a table from the catalog, of a derived table from its query, which may read the items
    # before it (and is refused then):
    schemas: dict[RelationName, TableSchema | _DerivedSchema] = {}
    earlier: dict[str, frozenset[str]] = {}
    # the items of FROM that the query sees, the only relations that an IN subquery can read besides its own:
    seen: dict[str, frozenset[str]] = {}
    for source, is_joined in sources:
        alias = source.alias_or_name
        name: RelationName = names[alias]
        schema: TableSchema | _DerivedSchema | None
        if isinstance(source, exp.Subquery):
            try:
                schema = _derived_schema(
                    source,
                    name,
                    store,
                    TA_id,
                    namespace,
                    relation_names,
                    (
                        dict(seen if any(source is t for t in in_tables) else earlier),
                        *outer,
                    ),
                    around,
                )
            except UnsupportedSQLError as error:
                # the derived table of an IN subquery, see _read_rows_from_derived_table, is no
                # LATERAL of the query: what it reads makes the IN subquery correlated:
                if any(source is t for t in in_tables) and error.construct == _LATERAL:
                    reason: str | None = source.this.meta.get(NOT_UNNESTED)
                    raise UnsupportedSQLError(
                        "a correlated subquery",
                        "the IN subquery reads a column of the query and needs a derived table (GROUP BY, HAVING, "
                        "several tables, a computed output or an IN subquery of its own), which cannot read the query"
                        + ("" if reason is None else f"; it is not unnested: {reason}"),
                    ) from error
                raise
            source.replace(
                exp.Table(
                    this=exp.to_identifier(name),
                    db=exp.Identifier(this=_DERIVED_NAMESPACE, quoted=True),
                    alias=exp.TableAlias(this=exp.to_identifier(alias)),
                )
            )
        else:
            table: exp.Table = cast(exp.Table, source)
            schema = catalog.table(store, table.db, table.name, TA_id)
            if schema is None:
                raise ValueError(f"table {table.db}.{table.name} does not exist")
        schemas[name] = schema
        earlier[alias] = frozenset(column.name for column in schema.columns)
        if not is_joined:
            seen[alias] = earlier[alias]
    return _Relations(names, schemas, joined=frozenset(joined))


def _detach_semi_joins(select: exp.Select) -> list[_SemiJoin]:
    """Takes every SEMI and ANTI JOIN out of the FROM clause, so that the query no longer sees its table.

    The left side of such a join is the relation before it in its FROM item, i.e. the last relation before it that
    is no relation of a SEMI or ANTI JOIN: a comma binds less tightly than a join, and a SEMI or ANTI JOIN after any
    other join is refused.

    :param select: The SELECT statement, whose relations are looked up; changed in place.
    :return: The joins, in the order of FROM.
    :raises UnsupportedSQLError: For a SEMI or ANTI JOIN whose left side is a LEFT, RIGHT, FULL, inner or CROSS JOIN,
        which DuckDB accepts.
    """
    semi_joins: list[_SemiJoin] = []
    outer: exp.Table = select.args["from_"].this
    # the words of the join just before, if the FROM item so far holds one, e.g. "a LEFT JOIN" or "an inner JOIN":
    previous: str = ""
    for join in list(select.args.get("joins") or []):
        if not _is_semi_or_anti(join):
            side: str = str(join.args.get("side") or "").upper()
            kind_word: str = str(join.args.get("kind") or "").upper()
            previous = (
                ""
                if is_comma(join)
                else (
                    f"a {side} JOIN"
                    if side
                    else "a CROSS JOIN" if kind_word == "CROSS" else "an inner JOIN"
                )
            )
            outer = join.this
            continue
        kind: JoinKind = "semi" if join.args["kind"].upper() == "SEMI" else "anti"
        semi_join: _SemiJoin = _SemiJoin(kind, outer.copy(), join.this, join.args["on"])
        if previous:
            raise UnsupportedSQLError(
                f"{semi_join.words} after {previous}",
                "write the SEMI or ANTI JOIN directly after the table whose rows it keeps",
            )
        semi_joins.append(semi_join)
        join.pop()
    return semi_joins


def _is_semi_or_anti(join: exp.Join) -> bool:
    """Whether a join of FROM is a SEMI JOIN or an ANTI JOIN.

    :param join: The join, checked by :func:`_check_join`.
    :return: True for ``SEMI JOIN … ON`` and ``ANTI JOIN … ON``.
    """
    return str(join.args.get("kind") or "").upper() in ("SEMI", "ANTI")


def _derived_schema(
    subquery: exp.Subquery,
    name: RelationName,
    store: SchemaCheckingStore,
    TA_id: int | None,
    namespace: str,
    relation_names: RelationNames,
    outer: _Scopes,
    around: tuple[_Relations, ...],
) -> _DerivedSchema:
    """Translates the query of a derived table and gives its columns their names and types.

    The columns are the outputs of the query, in order; column aliases, e.g. ``AS t(a, b)``, rename the first of
    them, as in DuckDB. A query that is a set operation is translated by :func:`_set_operation`.

    :param subquery: The derived table, with lower-case identifiers.
    :param name: The name of its relation.
    :param store: The store whose catalog has the tables.
    :param TA_id: The transaction the tables are looked up in.
    :param namespace: The namespace of a table that is written without one.
    :param relation_names: The names given to the relations of the whole query so far.
    :param outer: The relations of the enclosing SELECTs, the SELECT of the derived table first.
    :param around: The relations of the queries around the scalar subquery that holds the derived table, see
        :func:`_translate_select`.
    :return: The schema of the derived table.
    :raises ValueError: If the query is invalid, see :func:`sql_to_query_graph`, or there are more column aliases
        than outputs.
    :raises UnsupportedSQLError: If the query cannot be translated, reads a relation outside of it (see
        :func:`_refuse_correlation`), or two columns get the same name or a name that does not match
        ``[a-z_][a-z0-9_]*``.
    """
    alias: exp.Expr = subquery.args["alias"]
    side: _SetSide = _set_operation(
        subquery.this, store, TA_id, namespace, relation_names, outer, around
    )
    renamed: list[str] = [column.name for column in alias.args.get("columns") or []]
    if len(renamed) > len(side.columns):
        raise ValueError(
            f'table "{alias.name}" has {len(side.columns)} columns available but {len(renamed)} columns specified'
        )
    columns: list[str] = renamed + [
        column.name for column in side.columns[len(renamed) :]
    ]
    for column in renamed:
        try:
            check_name("column", column)
        except ValueError as error:
            raise UnsupportedSQLError(
                f"the column name {column!r} of the derived table {alias.name}",
                f"a column name matches {_NAME_PATTERN}",
            ) from error
    for column in columns:
        if columns.count(column) > 1:
            raise UnsupportedSQLError(
                f"the column name {column} for two columns of the derived table {alias.name}",
                "give them different names",
            )
    # DuckDB keeps the type NULL of such a column in the outer query, where it fits every kind, which a column of a
    # derived table does not here:
    for column, kind in zip(columns, side.kinds, strict=True):
        if kind == "null":
            raise UnsupportedSQLError(
                f"the column {column} of the derived table {alias.name}, which is always NULL",
                "a column of a derived table has a type other than NULL",
            )
    return _DerivedSchema(
        _DERIVED_NAMESPACE,
        name,
        side.query,
        tuple(
            dataclasses.replace(typed, name=column)
            for column, typed in zip(columns, side.columns, strict=True)
        ),
    )


@dataclass(frozen=True)
class _SetSide:
    """The translated query of a derived table, a SELECT or a set operation, with what its columns are."""

    #: the graph of the SELECT, or the set operation:
    query: QueryGraph | SetOperation
    #: the columns, named after the outputs of the (first) SELECT:
    columns: tuple[_DerivedColumn, ...]
    #: the kind of each column, see :func:`_kind`:
    kinds: tuple[str, ...]
    #: DuckDB's type of each column that is a number, see :func:`_number_type`; None for another kind:
    number_types: tuple[_NumberType | None, ...]


def _set_operation(
    tree: exp.Expr,
    store: SchemaCheckingStore,
    TA_id: int | None,
    namespace: str,
    relation_names: RelationNames,
    outer: _Scopes,
    around: tuple[_Relations, ...],
) -> _SetSide:
    """Translates the query of a derived table: a SELECT, or a set operation of SELECTs, each translated as the query
    of a derived table, from left to right.

    As in DuckDB, each set operation has as many columns as each of its sides, and gives each column the common type
    of its two sides: numbers DuckDB's common number type (see :func:`_common_number_type`), which the plan reaches by
    adding a zero of that type to the column of a side of another type, as for CASE; strings and dates stay what they
    are. The columns are named by the first SELECT; a column of a set operation may be NULL if one of its rows may:
    a row of either side of a union, of the left side of a difference, of both sides of an intersection.

    :param tree: The query, maybe in parentheses.
    :param store: The store whose catalog has the tables.
    :param TA_id: The transaction the tables are looked up in.
    :param namespace: The namespace of a table that is written without one.
    :param relation_names: The names given to the relations of the whole query so far.
    :param outer: The relations of the enclosing SELECTs, see :func:`_derived_schema`.
    :param around: The relations of the queries around the scalar subquery that holds the derived table.
    :return: The translated query with its columns.
    :raises ValueError: For sides with different numbers of columns, a number next to a date in one column, which
        DuckDB cannot convert, and as :func:`_translate_select`.
    :raises UnsupportedSQLError: For a string next to a number or a date in one column, which DuckDB casts to VARCHAR,
        a column that is always NULL on one side, and as :func:`_translate_select`.
    """
    while isinstance(tree, exp.Subquery):
        tree = tree.this
    if not isinstance(tree, exp.SetOperation):
        query, relations, written_kinds = _translate_select(
            _Prepared(
                cast(exp.Select, tree).copy(), None, tree.meta.get(_SUBQUERIES, ())
            ),
            store,
            TA_id,
            namespace,
            relation_names,
            outer,
            around,
        )
        kinds: tuple[str, ...] = tuple(
            _kind(output.value, relations) for output in query.outputs
        )
        return _SetSide(
            query,
            tuple(
                _DerivedColumn(
                    output.name,
                    _output_type(output.value, relations),
                    _derived_operand_kind(kind, output.value, relations),
                    _derived_number_type(output.value, relations),
                    _may_be_null(
                        output.value,
                        bool(query.group_by),
                        query.nullable_relations,
                        _null_columns(relations),
                    ),
                )
                for output, kind in zip(query.outputs, written_kinds, strict=True)
            ),
            kinds,
            tuple(
                _number_type(output.value, relations) if kind == "number" else None
                for output, kind in zip(query.outputs, kinds, strict=True)
            ),
        )
    operator: SetOperator = _SET_OPERATORS[type(tree)]
    left: _SetSide = _set_operation(
        tree.this, store, TA_id, namespace, relation_names, outer, around
    )
    right: _SetSide = _set_operation(
        tree.expression, store, TA_id, namespace, relation_names, outer, around
    )
    if len(left.columns) != len(right.columns):
        raise ValueError(
            "Set operations can only apply to expressions with the same number of result columns: "
            f"{len(left.columns)} and {len(right.columns)} in {_sql(tree)}"
        )
    columns: list[_DerivedColumn] = []
    number_types: list[_NumberType | None] = []
    left_zeros: list[Number | None] = []
    right_zeros: list[Number | None] = []
    for position, (mine, theirs) in enumerate(zip(left.columns, right.columns)):
        kinds_of_column: set[str] = {left.kinds[position], right.kinds[position]}
        # a side whose column is always NULL (DuckDB's type NULL) takes the type of the other side in DuckDB:
        if "null" in kinds_of_column:
            raise UnsupportedSQLError(
                f"a column that is always NULL on one side, column {position + 1} of a set operation",
                "DuckDB gives it the type of the other side, which is not translated yet",
            )
        if "string" in kinds_of_column and len(kinds_of_column) > 1:
            raise UnsupportedSQLError(
                f"a string next to {_with_article(sorted(kinds_of_column - {'string'})[0])} in column "
                f"{position + 1} of a set operation",
                "DuckDB casts both to VARCHAR",
            )
        if len(kinds_of_column) > 1:
            raise ValueError(
                f"DuckDB cannot convert a number to a DATE in column {position + 1} of the set operation "
                f"{_sql(tree)}"
            )
        common: _NumberType | None = None
        if left.kinds[position] == "number":
            sides: tuple[_NumberType, _NumberType] = cast(
                tuple[_NumberType, _NumberType],
                (left.number_types[position], right.number_types[position]),
            )
            common = _common_number_type(list(sides))
            left_zeros.append(_zero_to_convert(sides[0], common))
            right_zeros.append(_zero_to_convert(sides[1], common))
        else:
            left_zeros.append(None)
            right_zeros.append(None)
        number_types.append(common)
        same_type: bool = mine.type == theirs.type
        column_type: ColumnType | None = (
            mine.type
            if same_type
            else {"string": VARCHAR, "date": DATE}.get(left.kinds[position])
        )
        may_be_null: bool = {
            "union": mine.may_be_null or theirs.may_be_null,
            "except": mine.may_be_null,
            "intersect": mine.may_be_null and theirs.may_be_null,
        }[operator]
        columns.append(
            _DerivedColumn(
                mine.name,
                column_type,
                (
                    mine.operand_kind
                    if mine.operand_kind == theirs.operand_kind
                    else "other"
                ),
                common if column_type is None else None,
                may_be_null,
            )
        )
    return _SetSide(
        SetOperation(
            operator,
            not tree.args.get("distinct"),
            left.query,
            right.query,
            tuple(left_zeros),
            tuple(right_zeros),
        ),
        tuple(columns),
        left.kinds,
        tuple(number_types),
    )


def _zero_to_convert(number_type: _NumberType, target: _NumberType) -> Number | None:
    """The zero whose addition converts a number to a type, as DuckDB computes ``x + 0.00`` with the larger scale and
    ``x + 0.0`` as a DOUBLE, see :func:`_converted`.

    :param number_type: The type of the number.
    :param target: The type to convert to, at least as wide.
    :return: The zero of the target type; None if the number has that type already, or both are integers.
    """
    if number_type == target:
        return None
    return 0.0 if target.kind == "double" else Decimal(0).scaleb(-target.scale)


def _derived_number_type(value: Value, relations: _Relations) -> _NumberType | None:
    """The DuckDB type of an output of the query of a derived table that is a number the catalog cannot name.

    :param value: The translated output.
    :param relations: The relations of that query.
    :return: The type, see :func:`_number_type`; None for an output of another kind or of a type the catalog names.
    """
    if (
        _output_type(value, relations) is not None
        or _kind(value, relations) != "number"
    ):
        return None
    return _number_type(value, relations)


def _derived_operand_kind(written: str, value: Value, relations: _Relations) -> str:
    """The kind of an output of the query of a derived table as an operand of date arithmetic.

    The output as written decides, as computing constants loses DuckDB's type: ``extract(year FROM DATE
    '1995-01-01')`` is the ``int`` 1995, but a BIGINT, which DuckDB does not add to a date, while the literal ``1995``
    is an INTEGER, which it adds.

    :param written: The kind of the output as written, see :func:`_date_operand_kind`.
    :param value: The translated output.
    :param relations: The relations of the query of the derived table.
    :return: The kind as written (``string`` for a string literal, now a VARCHAR column); if that is ``other``, the
        kind of the translated output, see :func:`_value_operand_kind`.
    """
    if written == "string literal":
        return "string"
    return _value_operand_kind(value, relations) if written == "other" else written


def _refuse_correlation(
    select: exp.Select, relations: _Relations, outer: _Scopes
) -> None:
    """Refuses the query of a derived table that reads a relation of an enclosing SELECT, as DuckDB's LATERAL does.

    A column ``x.c`` reads such a relation if the relation ``x`` of the SELECT has no column ``c`` (or there is no
    such relation) and an earlier item of an enclosing FROM with the alias ``x`` has one; an unqualified ``c`` if no
    relation of the SELECT has a column ``c`` and the innermost enclosing SELECT that has one has it in exactly one of
    its relations. As in DuckDB, an unqualified ``c`` in WHERE is read from the outer relation also when an output of
    the derived table has the name ``c``, while in GROUP BY and in HAVING (outside of an aggregate) that output wins.
    Any other unknown column is left to sqlglot, which rejects it, as DuckDB does.

    :param select: The SELECT of a derived table, whose own derived tables are replaced by placeholder tables.
    :param relations: The relations of the SELECT.
    :param outer: The relations of the enclosing SELECTs; empty for the query itself, which is not checked.
    :raises UnsupportedSQLError: For a column that reads a relation of an enclosing SELECT.
    """
    if not outer:
        return
    own_columns: set[str] = {
        column.name
        for schema in relations.schemas.values()
        for column in schema.columns
    }
    output_names: set[str] = {output.alias for output in select.expressions}
    for column in select.find_all(exp.Column):
        if isinstance(column.this, exp.Star):
            continue
        reads_outer: bool
        if column.table:
            has_own_column: bool = column.table in relations.names and any(
                own.name == column.name
                for own in relations.schemas[relations.names[column.table]].columns
            )
            reads_outer = not has_own_column and any(
                column.name in scope.get(column.table, frozenset()) for scope in outer
            )
        elif column.name in output_names and _names_an_output(column):
            reads_outer = False
        else:
            holders: list[str] = next(
                (
                    [alias for alias, names in scope.items() if column.name in names]
                    for scope in outer
                    if any(column.name in names for names in scope.values())
                ),
                [],
            )
            reads_outer = column.name not in own_columns and len(holders) == 1
        if reads_outer:
            raise UnsupportedSQLError(
                _LATERAL,
                f"{_sql(column)} reads a relation of FROM outside of the derived table",
            )


def _names_an_output(column: exp.Column) -> bool:
    """Whether an unqualified column stands where DuckDB reads an output name before an outer column.

    :param column: An unqualified column of a SELECT.
    :return: True in GROUP BY and in HAVING outside of an aggregate, else False.
    """
    if column.find_ancestor(exp.AggFunc) is not None:
        return False
    return column.find_ancestor(exp.Group, exp.Having) is not None


def _semi_joins_of_in_subqueries(select: exp.Select) -> list[_SemiJoin]:
    """Turns every ``x IN (SELECT y FROM t WHERE c)`` of WHERE into ``SEMI JOIN t ON x = y AND c``, and every
    ``x NOT IN (…)`` into an ANTI JOIN, and replaces the conjunct by TRUE.

    The left side of the join is the table of ``x``. A correlated subquery may read columns of that table, too: its
    condition becomes part of the ON, where an equality of a column of each table is a column pair of the edge and any
    other condition a residual, as for EXISTS. The anti join is ``NOT IN`` only as long as no column can be
    NULL: in DuckDB, a NULL in the rows of the subquery makes ``x NOT IN (…)`` NULL for every ``x``, so it keeps no row,
    while the anti join keeps the rows without a match.

    :param select: The qualified SELECT statement, whose IN subqueries :func:`_refuse_unsupported_in` has checked;
        changed in place.
    :return: The joins, in the order of WHERE, each with its ON qualified.
    :raises ValueError: For a subquery whose ``*`` stands for more than one column.
    :raises UnsupportedSQLError: For a correlated subquery that reads a column of another table of the query than
        that of ``x``, a left side that is
        no column after sqlglot has put in the value of an output name, e.g. ``z`` of ``SELECT a + 1 AS z``, or a left
        side of a nullable table of an outer join.
    """
    tables: dict[str, exp.Table] = {
        table.alias_or_name: table
        for table in [select.args["from_"].this]
        + [join.this for join in select.args.get("joins") or []]
    }
    # the nullable tables of the outer joins, whose columns WHERE reads after the join, where they may be NULL:
    nullable: set[str] = nullable_aliases(select)
    semi_joins: list[_SemiJoin] = []
    for in_subquery in _in_subqueries(select):
        subquery: exp.Select = in_subquery.select
        if len(subquery.expressions) != 1:
            raise ValueError(
                f"Subquery returns {len(subquery.expressions)} columns - expected 1: {_sql(in_subquery.node)}"
            )
        joined: exp.Table = subquery.args["from_"].this
        operand: exp.Expr = _unwrap(in_subquery.node.this)
        if not isinstance(operand, exp.Column):
            raise UnsupportedSQLError(
                "an expression on the left of IN (SELECT …)", _sql(operand)
            )
        # a correlated subquery may read the table of x, whose columns the ON sees, too:
        for column in subquery.find_all(exp.Column):
            if column.table not in (joined.alias_or_name, operand.table):
                raise UnsupportedSQLError(
                    "a correlated subquery",
                    f"{_sql(column)} is a column of the query, but not of {operand.table}, the table of the left side "
                    "of IN, whose columns are the only ones of the query that a correlated IN subquery may read",
                )
        # x = y must be a column pair of the edge, whose check of NULL keys keeps NOT IN apart from the anti join:
        output_column: exp.Expr = _unwrap(subquery.expressions[0].unalias())
        if (
            isinstance(output_column, exp.Column)
            and output_column.table != joined.alias_or_name
        ):
            raise UnsupportedSQLError(
                "a correlated subquery",
                f"its output {_sql(output_column)} is a column of the query; the output of a correlated IN subquery "
                f"is a column of its table {joined.alias_or_name}",
            )
        if operand.table in nullable:
            raise UnsupportedSQLError(
                f"{_sql(in_subquery.node)} over a nullable table of an outer join",
                "DuckDB applies it after the join, where the columns of that table may be NULL",
            )
        output: exp.Expr = _unwrap(subquery.expressions[0].unalias())
        where: exp.Expr | None = subquery.args.get("where")
        on: exp.Expr = exp.EQ(this=operand.copy(), expression=output.copy())
        if where is not None:
            on = exp.and_(on, exp.paren(where.this.copy(), copy=False), copy=False)
        semi_joins.append(
            _SemiJoin(
                "anti" if in_subquery.negated else "semi",
                tables[operand.table],
                joined,
                on,
            )
        )
        in_subquery.conjunct.replace(exp.true())
    return semi_joins


def _detach_exists(select: exp.Select) -> list[_Exists]:
    """Takes every conjunct ``EXISTS (…)`` and ``NOT EXISTS (…)`` out of the WHERE of the qualified query.

    :param select: The qualified SELECT statement, changed in place: its WHERE keeps the other conjuncts, and is
        dropped if there are none.
    :return: The conjuncts, in the order of WHERE.
    """
    conjuncts: list[tuple[exp.Expr, exp.Exists, JoinKind]] = _exists_conjuncts(select)
    if not conjuncts:
        return []
    detached: list[exp.Expr] = [part for part, _, _ in conjuncts]
    kept: list[exp.Expr] = [
        part
        for part in _flatten(_unwrap(select.args["where"].this), exp.And)
        if all(part is not conjunct for conjunct in detached)
    ]
    select.set("where", exp.Where(this=exp.and_(*kept)) if kept else None)
    return [_Exists(kind, _subquery_of(exists)) for _, exists, kind in conjuncts]


def _qualify_having_columns(select: exp.Select, relations: _Relations) -> None:
    """Writes the table before every column of HAVING that has none, so a name that is both a column and an output name
    is the column, as in DuckDB; sqlglot's ``qualify`` would take the output.

    E.g. in ``SELECT sum(o.id) AS total FROM orders o GROUP BY o.customer_id HAVING total > 1``, ``total`` is the
    column ``o.total``, which is no group key, so the query is rejected.

    :param select: The SELECT statement, whose tables are looked up.
    :param relations: The relations of the query.
    :raises ValueError: For a name that is a column of several tables, e.g. ``id`` in ``FROM orders o, nation n``.
    """
    having: exp.Expr | None = select.args.get("having")
    for column in having.find_all(exp.Column) if having is not None else []:
        if column.table:
            continue
        aliases: list[str] = [
            alias
            for alias, name in relations.names.items()
            if any(c.name == column.name for c in relations.schemas[name].columns)
        ]
        if len(aliases) > 1:
            raise ValueError(
                f"the column {column.name} of HAVING is ambiguous: "
                + " or ".join(f"{alias}.{column.name}" for alias in aliases)
            )
        if aliases:
            column.set("table", exp.to_identifier(aliases[0]))


def _reject_unknown_having_columns(select: exp.Select, is_subquery: bool) -> None:
    """Rejects a column of HAVING that sqlglot has resolved to no table, as DuckDB does.

    sqlglot's ``qualify`` does not check HAVING, where a name may be an output name, so a name that is neither a column
    nor an output name stays without a table, e.g. ``zzz`` in ``SELECT count(*) AS c FROM nation n HAVING zzz > 1``.

    :param select: The qualified SELECT statement.
    :param is_subquery: Whether the SELECT is a scalar subquery, which could also read the columns of the queries
        around it.
    :raises ValueError: For such a column, with DuckDB's message and a hint: inside an aggregate or a scalar subquery
        the column is not found, else it must appear in the GROUP BY. The SELECT of an IN subquery with GROUP BY or
        HAVING is translated as a derived table (see :func:`_read_rows_from_derived_table`), so it gets the
        GROUP BY message, where DuckDB says that the column is not found.
    """
    having: exp.Expr | None = select.args.get("having")
    for column in having.find_all(exp.Column) if having is not None else []:
        if column.table or isinstance(column.this, exp.Star):
            continue
        hint: str = (
            f"{column.name} is neither a column of the FROM clause nor an output name"
        )
        aggregate: exp.AggFunc | None = column.find_ancestor(exp.AggFunc)
        if aggregate is not None:
            raise ValueError(
                f'Referenced column "{column.name}" not found in FROM clause: {_sql(aggregate)}'
            )
        if is_subquery:
            raise ValueError(
                f'Referenced column "{column.name}" not found in FROM clause ({hint})'
            )
        raise ValueError(
            f"column {column.name} must appear in the GROUP BY clause or be used in an aggregate function ({hint})"
        )


def _refuse_output_names_in_aggregates(
    select: exp.Select, relations: _Relations
) -> None:
    """Rejects an output name inside an aggregate, as DuckDB does; sqlglot's ``qualify`` would put in the output.

    E.g. in ``SELECT o.id * 2 AS t, sum(t) AS s FROM orders o GROUP BY o.id``, ``t`` inside ``sum`` is no column of
    ``orders``. A name that is a column of a relation is that column, see :func:`_qualify_having_columns`.

    :param select: The SELECT statement, whose tables are looked up.
    :param relations: The relations of the query.
    :raises ValueError: For a column without a table inside an aggregate that is an output name and no column of any
        relation.
    """
    output_names: set[str] = {
        expression.alias
        for expression in select.expressions
        if isinstance(expression, exp.Alias)
    }
    columns: set[str] = {
        column.name
        for schema in relations.schemas.values()
        for column in schema.columns
    }
    for aggregate in select.find_all(exp.AggFunc):
        for column in aggregate.find_all(exp.Column):
            if (
                not column.table
                and column.name in output_names
                and column.name not in columns
            ):
                raise ValueError(
                    f'Referenced column "{column.name}" not found in FROM clause: an output name cannot be used '
                    f"inside an aggregate: {_sql(aggregate)}"
                )


def _outputs(select: exp.Expr, relations: _Relations) -> list[OutputColumn]:
    """The output columns of a qualified SELECT, in which sqlglot has expanded ``*`` and named every column.

    An output of the query without a name has the name that :func:`_name_unnamed_outputs` has given it and gets
    DuckDB's name, which :func:`_prepare` has kept in its value, as its label.

    :param select: The qualified SELECT statement.
    :param relations: The relations of the query.
    :return: The output columns.
    :raises UnsupportedSQLError: If a name does not match ``[a-z_][a-z0-9_]*`` (e.g. a quoted name with a space), two
        output columns have the same name (e.g. ``SELECT *`` over a self-join), or an output cannot be translated.
    :raises ValueError: If an output is arithmetic that DuckDB rejects, see :func:`_expression`.
    """
    outputs: list[OutputColumn] = []
    for expression in select.expressions:
        # qualify has given every entry of the SELECT list a name, e.g. n.name AS name:
        named: exp.Alias = cast(exp.Alias, expression)
        try:
            check_name("output column", named.alias)
        except ValueError as error:
            raise UnsupportedSQLError(
                f"the output name {named.alias!r}",
                f"an output name matches {_NAME_PATTERN}",
            ) from error
        label: str | None = _unwrap(named.this).meta.get(_DUCKDB_NAME)
        outputs.append(
            OutputColumn(named.alias, _expression(named.this, relations), label)
        )
    names: list[str] = [output.name for output in outputs]
    for name in names:
        if names.count(name) > 1:
            raise UnsupportedSQLError(
                f"the output name {name} for two columns",
                "give them different names with AS",
            )
    return outputs


def _name_unnamed_outputs(select: exp.Select, relations: _Relations) -> None:
    """Gives every output of the query that has DuckDB's name as its label (see :func:`_prepare`) an internal name.

    The name is ``_col_<position>``, with ``_`` appended until it is no name written in the query and no column of
    its tables. So no clause of the query can read it, as DuckDB's name of the output cannot be read either, and it
    clashes with no other output, also none of a ``*``.

    :param select: The SELECT of the query, whose tables are looked up, before sqlglot names its outputs.
    :param relations: The relations of the query.
    """
    taken: set[str] = {
        identifier.name for identifier in select.find_all(exp.Identifier)
    }
    taken.update(
        column.name
        for schema in relations.schemas.values()
        for column in schema.columns
    )
    for position, expression in enumerate(list(select.expressions)):
        if _DUCKDB_NAME not in _unwrap(expression).meta:
            continue
        name: str = f"_col_{position}"
        while name in taken:
            name += "_"
        taken.add(name)
        # a copy keeps the meta data:
        expression.replace(exp.alias_(expression.copy(), name))


def _duckdb_name(expression: exp.Expr) -> str | None:
    """DuckDB's name of a computed output written without a name, the column name that DuckDB's result shows for it.

    DuckDB writes the expression as it has parsed it: a column as written, with each part in double quotes if it is a
    keyword of DuckDB (``sum(year)`` gives ``sum("year")``), the name of an aggregate in lower case (``count(*)`` and
    ``count()`` give ``count_star()``), every ``+ - * /`` in parentheses and no parentheses of the text
    (``(x * 2) + 1`` gives ``((x * 2) + 1)``), a unary minus as ``-(x)``, but folded into a number literal (``-(1)``
    gives ``-1``, ``-(-1)`` gives ``1``), an integer as its value (``007`` gives ``7``), a decimal without leading
    zeros, and a string in single quotes.

    :param expression: The output as written, without a name, before its identifiers are made lower case.
    :return: The name; None for any other expression, e.g. CASE, a date, a scalar subquery or a number with an
        exponent, whose name DuckDB writes in other ways.
    """
    value: exp.Expr = _unwrap(expression)
    if isinstance(value, exp.Column):
        if isinstance(value.this, exp.Star):
            return None
        return ".".join(_duckdb_identifier(part.name) for part in value.parts)
    if isinstance(value, exp.Literal):
        return _duckdb_literal_name(value, negative=False)
    if isinstance(value, exp.Neg):
        # DuckDB folds a chain of unary minus over a number literal into the number:
        negations: int = 0
        operand: exp.Expr = value
        while isinstance(operand, exp.Neg):
            negations += 1
            operand = _unwrap(operand.this)
        if isinstance(operand, exp.Literal) and not operand.is_string:
            return _duckdb_literal_name(operand, negative=negations % 2 == 1)
        inner: str | None = _duckdb_name(value.this)
        return None if inner is None else f"-({inner})"
    if type(value) in _AGGREGATES:
        return _duckdb_aggregate_name(value)
    # DuckDB writes || as it writes + - * /; sqlglot reads the other string functions under one name for several
    # spellings (substr and substring), which DuckDB's name shows, so they have no name here:
    if isinstance(value, exp.DPipe):
        left_name: str | None = _duckdb_name(value.this)
        right_name: str | None = _duckdb_name(value.expression)
        if left_name is None or right_name is None:
            return None
        return f"({left_name} || {right_name})"
    operator: str | None = _operator(value)
    if operator is not None:
        left: str | None = _duckdb_name(value.this)
        right: str | None = _duckdb_name(value.expression)
        if left is None or right is None:
            return None
        return f"({left} {operator} {right})"
    return None


def _duckdb_aggregate_name(call: exp.Expr) -> str | None:
    """DuckDB's name of a call of ``count``, ``sum``, ``avg``, ``min`` or ``max``, see :func:`_duckdb_name`.

    :param call: The call, as written.
    :return: The name, e.g. ``sum(l_quantity)``, ``count(DISTINCT x)`` or ``count_star()``; None for a call with
        another argument than one value, ``DISTINCT`` and one value, or (for ``count``) ``*`` or none.
    """
    function: AggregateFunction = _AGGREGATES[type(call)]
    if set(_set_arguments(call)) - {"this", "big_int"}:
        return None
    argument: exp.Expr | None = call.this
    if function == "count" and (argument is None or isinstance(argument, exp.Star)):
        return "count_star()"
    if isinstance(argument, exp.Distinct):
        values: list[exp.Expr] = argument.expressions
        name: str | None = _duckdb_name(values[0]) if len(values) == 1 else None
        return None if name is None else f"{function}(DISTINCT {name})"
    name = None if argument is None else _duckdb_name(argument)
    return None if name is None else f"{function}({name})"


def _duckdb_literal_name(literal: exp.Literal, negative: bool) -> str | None:
    """DuckDB's name of a string literal, or of a number literal and the unary minus folded into it.

    :param literal: The literal.
    :param negative: Whether an odd number of unary minus stands before a number literal.
    :return: The string in single quotes, a quote inside doubled; an integer as its value, a decimal as written
        without leading zeros, either without a sign if it is zero; None for a number that DuckDB reads as a DOUBLE,
        e.g. ``1e2``, whose name DuckDB writes in another form.
    """
    if literal.is_string:
        return "'" + literal.this.replace("'", "''") + "'"
    value: _ConstantValue = _literal(literal)
    if isinstance(value, float):
        return None
    number: int | Decimal = cast(int | Decimal, value)
    signed: int | Decimal = -number if negative else number
    if isinstance(signed, Decimal):
        return format(abs(signed) if signed == 0 else signed, "f")
    return str(signed)


def _duckdb_identifier(name: str) -> str:
    """A part of a column name as DuckDB writes it in the name of an output: in double quotes if it is a keyword.

    :param name: The part as written, e.g. ``l_quantity`` or ``YEAR``.
    :return: The part, e.g. ``l_quantity`` or ``"YEAR"``.
    """
    if name.lower() in _duckdb_keywords():
        return '"' + name.replace('"', '""') + '"'
    return name


@functools.cache
def _duckdb_keywords() -> frozenset[str]:
    """The keywords of DuckDB's grammar, which DuckDB writes in double quotes in the name of an output.

    They come from DuckDB's own list, ``duckdb_keywords()``, so that they match DuckDB's version.

    :return: The keywords, in lower case, e.g. ``name``, ``year`` and ``select``.
    """
    connection: duckdb.DuckDBPyConnection = duckdb.connect(":memory:")
    try:
        rows: list[tuple[Any, ...]] = connection.execute(
            "SELECT keyword_name FROM duckdb_keywords()"
        ).fetchall()
    finally:
        connection.close()
    return frozenset(str(row[0]).lower() for row in rows)


def _group_keys(select: exp.Select, relations: _Relations) -> list[QualifiedColumn]:
    """The group keys of a qualified SELECT, each once, in the order of GROUP BY.

    sqlglot has resolved a number (``GROUP BY 1``) and an output name to the expression of that output, so a key that
    names a computed output is an expression here.

    :param select: The qualified SELECT statement.
    :param relations: The relations of the query.
    :return: The group keys; empty without GROUP BY.
    :raises UnsupportedSQLError: For a key that is no column, e.g. ``n.id + 1``.
    """
    group: exp.Expr | None = select.args.get("group")
    keys: list[QualifiedColumn] = []
    for key in group.expressions if group is not None else []:
        if not isinstance(key, exp.Column):
            raise UnsupportedSQLError(
                f"the GROUP BY key {_sql(key)}", "GROUP BY lists columns"
            )
        keys.append(_column(key, relations))
    # DuckDB accepts a key twice and groups by it once:
    return list(dict.fromkeys(keys))


def _sort_keys(
    select: exp.Select,
    outputs: list[OutputColumn],
    group_by: list[QualifiedColumn],
    having: list[Predicate],
    relations: _Relations,
) -> list[SortKey]:
    """The keys of ORDER BY of a qualified SELECT, each naming an output.

    An item of ORDER BY is resolved as DuckDB resolves it: sqlglot has replaced a number by the name of its output and
    left a name of an output unqualified, also a name that is a column, too; any other item, e.g. a column or an
    aggregate, is translated and must equal the value of an output, e.g. ``o.total`` for the output ``o.total AS t``.
    Inside such an expression, a name that is no column is an output name and stands for the value of its output.
    Every item and the rules of grouping are checked before an item is refused, so that what DuckDB rejects is a
    ValueError.

    :param select: The qualified SELECT statement.
    :param outputs: The outputs.
    :param group_by: The group keys.
    :param having: The conjuncts of HAVING.
    :param relations: The relations of the query.
    :return: The sort keys, the most significant first; empty without ORDER BY.
    :raises UnsupportedSQLError: For an output name inside an expression (``ORDER BY t * 2``), a constant, or a value
        that is no output, all of which DuckDB accepts.
    :raises ValueError: For a value that DuckDB rejects, see :func:`_expression`, or in a query that groups its rows
        a column outside an aggregate that is no group key.
    """
    order: exp.Expr | None = select.args.get("order")
    by_name: dict[str, OutputColumn] = {output.name: output for output in outputs}
    keys: list[SortKey] = []
    values: list[Value] = []
    refusal: UnsupportedSQLError | None = None
    for ordered in order.expressions if order is not None else []:
        item: exp.Expr = ordered.this
        descending: bool = bool(ordered.args.get("desc"))
        if isinstance(item, exp.Column) and not item.table:
            keys.append(SortKey(by_name[item.name].name, descending))
            continue
        try:
            keys.append(
                SortKey(
                    _sorted_output(item, select, outputs, relations, values), descending
                )
            )
        except UnsupportedSQLError as error:
            refusal = refusal or error
    # an aggregate in ORDER BY groups the rows, too, so the outputs must be grouped:
    _check_grouped_columns(values, outputs, group_by, having)
    if refusal is not None:
        raise refusal
    return keys


def _sorted_output(
    item: exp.Expr,
    select: exp.Select,
    outputs: list[OutputColumn],
    relations: _Relations,
    values: list[Value],
) -> str:
    """The name of the output whose value an ORDER BY expression is, see :func:`_sort_keys`.

    :param item: The expression of ORDER BY, no output name.
    :param select: The qualified SELECT statement, whose entries are the outputs.
    :param outputs: The outputs.
    :param relations: The relations of the query.
    :param values: The translated values of ORDER BY, to which the value of ``item`` is appended; for an item that is
        not translated, its columns outside aggregates and its aggregates, see :func:`_grouping_parts`.
    :return: The name of the output.
    :raises UnsupportedSQLError: For a constant, an expression with an output name or a value that is no output.
    :raises ValueError: For a value that DuckDB rejects, see :func:`_expression`.
    """
    if item.find(exp.Column, exp.AggFunc) is None:
        try:
            # computed only for its errors: DuckDB rejects e.g. 'a' + 1:
            _constant(item)
        except UnsupportedSQLError:
            pass
        raise UnsupportedSQLError(
            f"ORDER BY the constant {_sql(item)}", "a constant does not sort"
        )
    # an output name stands for the value of its output, e.g. t in t * 2 for o.id * 2 AS t:
    written: exp.Expr = item
    item = item.copy()
    entries: dict[str, exp.Expr] = {
        cast(exp.Alias, entry).alias: cast(exp.Alias, entry).this
        for entry in select.expressions
    }
    names: list[exp.Column] = [
        column for column in item.find_all(exp.Column) if not column.table
    ]
    for name in names:
        name.replace(entries[name.name].copy())
    try:
        value: Value = _expression(item, relations)
    except UnsupportedSQLError:
        # the rules of grouping still apply to the columns and aggregates of the item:
        values.extend(_grouping_parts(item, relations))
        raise
    values.append(value)
    if names:
        raise UnsupportedSQLError(
            "an output name inside an ORDER BY expression",
            f"{_sql(written)}: add the expression as an output and sort by its name",
        )
    output: OutputColumn | None = next(
        (output for output in outputs if output.value == value), None
    )
    if output is None:
        raise UnsupportedSQLError(
            f"ORDER BY {value}, which is no output",
            "add it as an output and sort by its name",
        )
    return output.name


def _grouping_parts(item: exp.Expr, relations: _Relations) -> list[Value]:
    """The columns outside aggregates and the aggregates of an ORDER BY expression that is not translated as a whole,
    e.g. ``o.id`` and ``count(*)`` of ``o.id = count(*)``, for the check of grouping.

    :param item: The qualified expression, whose output names stand for the values of their outputs.
    :param relations: The relations of the query.
    :return: The columns and aggregates, in the order of a breadth-first walk.
    :raises UnsupportedSQLError: For an aggregate that is not translated, see :func:`_aggregate`.
    :raises ValueError: For an aggregate that DuckDB rejects, see :func:`_aggregate`.
    """
    parts: list[Value] = []
    for node in item.walk(prune=lambda node: isinstance(node, exp.AggFunc)):
        if isinstance(node, exp.Column):
            parts.append(_column(node, relations))
        elif isinstance(node, exp.AggFunc):
            parts.append(_expression(node, relations))
    return parts


def _check_grouped_columns(
    order_values: list[Value],
    outputs: list[OutputColumn],
    group_by: list[QualifiedColumn],
    having: list[Predicate],
) -> None:
    """Rejects a column outside an aggregate that is no group key in a query that groups its rows, also because of a
    value of ORDER BY, as DuckDB does.

    E.g. ``SELECT o.id FROM orders o ORDER BY count(*)`` groups its rows because of ``count(*)``, so ``o.id`` must be
    a group key.

    :param order_values: The values of ORDER BY that are expressions, not output names.
    :param outputs: The outputs.
    :param group_by: The group keys.
    :param having: The conjuncts of HAVING.
    :raises ValueError: For such a column.
    """
    values: list[Expression] = [output.value for output in outputs]
    values.extend(having)
    values.extend(order_values)
    if not (group_by or having or any(aggregates_in(v) for v in values)):
        return
    for expression in values:
        for column in columns_outside_aggregates(expression):
            if column not in group_by:
                raise ValueError(
                    f"column {column} must appear in the GROUP BY clause or be used in an aggregate function"
                )


def _refuse_aggregates_written_alike(expressions: list[Value | Predicate]) -> None:
    """Refuses two different aggregates with the same text, e.g. ``sum(1.0)`` (DECIMAL) and ``sum(1e0)`` (DOUBLE).

    The text of an aggregate names its column in the plan, so two different aggregates need different texts.

    :param expressions: The outputs and the conjuncts of HAVING.
    :raises UnsupportedSQLError: For two different aggregates written alike, which DuckDB accepts.
    """
    by_text: dict[str, AggregateCall] = {}
    for expression in expressions:
        for call in aggregates_in(expression):
            if by_text.setdefault(str(call), call) != call:
                raise UnsupportedSQLError(
                    f"two different aggregates written as {call}",
                    "write the constants alike, e.g. both with or without an exponent",
                )


def _refuse_correlated_columns(
    select: exp.Select,
    relations: _Relations,
    outer: tuple[_Relations, ...],
    lateral: _Scopes = (),
) -> None:
    """Refuses a column of a subquery that belongs to a query around it, as DuckDB binds it.

    A name is looked up in the subquery first: a qualified column ``x.c`` whose alias ``x`` is in the FROM of the
    subquery, an unqualified one that is a column of its tables or one of its output names belongs to the subquery.
    Else the queries around it are searched, the innermost first: ``x.c`` belongs to the first with the alias ``x``,
    if its table has the column ``c``; ``c`` to the first with a table that has it. A name found nowhere is left to
    ``qualify``, which rejects it.

    :param select: The SELECT of the subquery, with its own subqueries taken out.
    :param relations: The relations of the subquery.
    :param outer: The relations of the queries around it, the innermost first.
    :param lateral: For a subquery inside a derived table, the relations of the SELECTs around the derived table,
        searched after ``outer`` as :func:`_refuse_correlation` does.
    :raises UnsupportedSQLError: For a column of a query around the subquery: a correlated subquery; for a column of
        a SELECT around the derived table that holds the subquery: a correlated derived table (LATERAL).
    :raises ValueError: For an unqualified name that is a column of several tables of the first query around the
        subquery that has it, which is ambiguous.
    """
    output_names: set[str] = {
        expression.alias
        for expression in select.expressions
        if isinstance(expression, exp.Alias)
    }
    for column in select.find_all(exp.Column):
        if isinstance(column.this, exp.Star) or column.table in relations.names:
            continue
        if not column.table and (
            column.name in output_names or _aliases_with(relations, column.name)
        ):
            continue
        for scope in outer:
            if column.table:
                if column.table not in scope.names:
                    continue
                if _aliases_with(scope, column.name, column.table):
                    raise _correlated(column)
                # the alias names this query, whose table lacks the column: qualify rejects it:
                break
            aliases: list[str] = _aliases_with(scope, column.name)
            if len(aliases) > 1:
                raise ValueError(
                    f"the column {column.name} is ambiguous: "
                    + " or ".join(f"{alias}.{column.name}" for alias in aliases)
                )
            if aliases:
                raise _correlated(column)
        else:
            # a SELECT around the derived table that holds the subquery:
            for scope in lateral:
                if (
                    column.name in scope.get(column.table, frozenset())
                    if column.table
                    else any(column.name in names for names in scope.values())
                ):
                    raise UnsupportedSQLError(
                        _LATERAL,
                        f"{_sql(column)} reads a relation of FROM outside of the derived table",
                    )


def _correlated(column: exp.Column) -> UnsupportedSQLError:
    """The refusal of a correlated subquery, which reads a column of a query around it.

    :param column: The column.
    :return: The error, to be raised.
    """
    # the reason why the unnesting left the subquery, see unnesting.unnest_correlated_subqueries:
    select: exp.Select | None = column.parent_select
    reason: str | None = None if select is None else select.meta.get(NOT_UNNESTED)
    return UnsupportedSQLError(
        "a correlated subquery",
        f"{_sql(column)} is a column of a query around the subquery"
        + ("" if reason is None else f"; it is not unnested: {reason}"),
    )


def _aliases_with(
    relations: _Relations, column: str, alias: str | None = None
) -> list[str]:
    """The aliases of the relations of a query whose tables have a column.

    :param relations: The relations of the query.
    :param column: The name of the column.
    :param alias: Only this alias, if given.
    :return: The aliases, in the order of FROM.
    """
    return [
        name
        for name, relation in relations.names.items()
        if (alias is None or name == alias)
        and any(c.name == column for c in relations.schemas[relation].columns)
    ]


def _may_be_null(
    value: Value,
    grouped: bool,
    nullable: frozenset[RelationName],
    null_columns: frozenset[QualifiedColumn],
) -> bool:
    """Whether a value may be NULL, for a column of a derived table that shows it (see :func:`_refuse_null_join_key`).

    :param value: The value, an output of the query of the derived table.
    :param grouped: Whether that query has GROUP BY.
    :param nullable: The nullable relations of that query, see :attr:`QueryGraph.nullable_relations`.
    :param null_columns: The columns of its derived tables that may be NULL, see :func:`_null_columns`.
    :return: True for NULL, a scalar subquery (NULL without a row), a column of a nullable relation or of
        ``null_columns``, ``sum``, ``avg``, ``min`` or ``max`` without GROUP BY (NULL over no row) or over an argument
        that may be NULL, a CASE without ELSE or with a result that may be NULL, and arithmetic or ``extract`` over a
        value that may be NULL; ``count`` and a constant never are. A result ``r`` whose condition is
        ``r IS NOT NULL`` is never NULL, also as ``r`` converted by :func:`_converted`, so ``COALESCE(t.x, 0)`` is
        never NULL.
    """
    if isinstance(value, (Null, ScalarSubquery)):
        return True
    if isinstance(value, QualifiedColumn):
        return value.relation in nullable or value in null_columns
    if isinstance(value, AggregateCall):
        return value.function != "count" and (
            not grouped
            or (
                value.argument is not None
                and _may_be_null(value.argument, grouped, nullable, null_columns)
            )
        )
    if isinstance(value, Case):
        return (
            value.default is None
            or _may_be_null(value.default, grouped, nullable, null_columns)
            or any(
                not _is_guarded(condition, result)
                and _may_be_null(result, grouped, nullable, null_columns)
                for condition, result in value.branches
            )
        )
    return any(
        _may_be_null(child, grouped, nullable, null_columns)
        for child in value.children()
        if isinstance(child, Value)
    )


def _is_guarded(condition: Predicate, result: Value) -> bool:
    """Whether the condition of a CASE branch makes sure that its result is no NULL, as in a translated COALESCE.

    :param condition: The condition of the branch.
    :param result: Its result.
    :return: True if the condition is ``v IS NOT NULL`` and the result is ``v`` or ``v`` plus a zero constant, the
        conversion of :func:`_converted`.
    """
    if not (isinstance(condition, Not) and isinstance(condition.part, IsNull)):
        return False
    guarded: Value = condition.part.operand
    return result == guarded or (
        isinstance(result, Add)
        and result.left == guarded
        and isinstance(result.right, Constant)
        and result.right.value == 0
    )


def _null_columns(relations: _Relations) -> frozenset[QualifiedColumn]:
    """The columns of the derived tables of a query that may be NULL.

    :param relations: The relations of the query.
    :return: Every column of a derived table whose :attr:`_DerivedColumn.may_be_null` is set.
    """
    return frozenset(
        QualifiedColumn(name, column.name)
        for name, schema in relations.schemas.items()
        if isinstance(schema, _DerivedSchema)
        for column in schema.columns
        if column.may_be_null
    )


def _column(column: exp.Column, relations: _Relations) -> QualifiedColumn:
    """The qualified column of a column that sqlglot has resolved to the alias of its table.

    :param column: The column, e.g. ``n1.name``.
    :param relations: The relations of the query.
    :return: The qualified column with the graph-wide name of the relation.
    """
    return QualifiedColumn(relations.names[column.table], column.name)


def _outer_joins(
    select: exp.Select, relations: _Relations
) -> tuple[list[JoinEdge], dict[RelationName, list[Predicate]]]:
    """Translates the ON condition of every LEFT, RIGHT and FULL JOIN into outer edges and filters of its nullable
    table.

    A FROM item is a table with the joins that follow it up to the next comma, e.g. ``a LEFT JOIN r ON …`` in
    ``FROM a LEFT JOIN r ON …, b``; an inner or CROSS JOIN is part of it, its ON is translated as WHERE. As in
    DuckDB, the ON condition of a join of ``r`` may read only ``r`` and the tables of its FROM item before ``r``. The condition is translated as WHERE is (see :func:`_conjuncts_of_where`) and
    its conjuncts are sorted:

    - ``LEFT JOIN r``: ``r`` is nullable; a conjunct that reads only ``r`` becomes a filter of ``r``, which applies
      before the join, and an equality of a column of ``r`` and a column of the FROM item a column pair of the outer
      edge from that column's table to ``r``.
    - ``a RIGHT JOIN r`` is ``r LEFT JOIN a``: ``a`` is nullable, a conjunct over ``a`` only is its filter, and the
      equalities form the outer edge ``r - a``, which goes from a later to an earlier node.
    - ``a FULL JOIN r``: both are nullable; the equalities form the full outer edge ``a - r``, and a conjunct over one
      side only is refused, as DuckDB keeps the rows it does not hold, without a match.

    A RIGHT or FULL JOIN must follow the first table of its FROM item: after another join, its left side would be the
    result of several tables, which no edge between two tables can pad with NULL.

    :param select: The qualified SELECT statement.
    :param relations: The relations of the query.
    :return: The outer edges, in the order of the query, and the filters of every nullable table of a LEFT or RIGHT
        JOIN.
    :raises ValueError: For an ON condition that reads a table outside its FROM item, or a literal of the wrong type.
    :raises UnsupportedSQLError: For a RIGHT or FULL JOIN after another join of its FROM item, a conjunct of ON that
        reads no column, only the kept table, only one side of a FULL JOIN, or both sides without being an equality of
        two columns, for an ON
        condition without such an equality, and for an equality that may compare a DOUBLE with a DECIMAL (see
        :func:`_refuse_inexact_join_key`).
    """
    edges: list[JoinEdge] = []
    filters: dict[RelationName, list[Predicate]] = {}
    # the aliases of the tables of the current FROM item:
    item: list[str] = [select.args["from_"].this.alias_or_name]
    for join in select.args.get("joins") or []:
        alias: str = join.this.alias_or_name
        side: str = str(join.args.get("side") or "").upper()
        if is_comma(join):
            # a table after a comma starts a new FROM item:
            item = [alias]
            continue
        if not side:
            # an inner or CROSS JOIN belongs to the FROM item, its ON to WHERE (see _inner_join_conditions):
            item.append(alias)
            continue
        on: exp.Expr = join.args["on"]
        # the tables are checked on the condition as written, so that dropping TRUE or factoring cannot hide one:
        for column in on.find_all(exp.Column):
            if column.table != alias and column.table not in item:
                raise ValueError(
                    f"the ON condition of {side} JOIN {alias} reads {_sql(column)}: it can read only "
                    f"{', '.join(item + [alias])}, the tables of its FROM item up to the next comma"
                )
        if side != "LEFT" and len(item) > 1:
            raise UnsupportedSQLError(
                f"{side} JOIN {alias} after another join of its FROM item",
                f"write the {side} JOIN directly after the first table of the FROM item",
            )
        right: RelationName = relations.names[alias]
        # the tables padded with NULL; a conjunct over one of them only is its filter (not for FULL):
        nullable: set[RelationName] = {
            "LEFT": {right},
            "RIGHT": {relations.names[item[0]]},
            "FULL": {relations.names[item[0]], right},
        }[side]
        pairs: dict[RelationName, list[tuple[QualifiedColumn, QualifiedColumn]]] = {}
        for name in nullable:
            filters.setdefault(name, [])
        for conjunct in _conjuncts_of_where(on, relations):
            names: frozenset[RelationName] = relations_of(conjunct)
            if not names:
                raise UnsupportedSQLError(f"the condition {conjunct} without a column")
            if len(names) == 1:
                (name,) = names
                if side != "FULL" and name in nullable:
                    filters[name].append(conjunct)
                    continue
                raise UnsupportedSQLError(
                    f"the condition {conjunct} of ON, which does not read "
                    + (
                        alias
                        if side == "LEFT"
                        else "both sides" if side == "FULL" else item[0]
                    ),
                    "DuckDB keeps a row that it does not hold, without a match",
                )
            if right not in names:
                raise UnsupportedSQLError(
                    f"the condition {conjunct} of ON, which does not read {alias}",
                    "DuckDB keeps a row that it does not hold, without a match",
                )
            pair: tuple[QualifiedColumn, QualifiedColumn] | None = _column_pair(
                conjunct, relations
            )
            if pair is None or len(names) != 2:
                raise UnsupportedSQLError(
                    f"the condition {conjunct} of ON",
                    "a condition of ON over both sides must be an equality of two columns",
                )
            # NULL in a key matches nothing in an outer join, so only an inexact key is refused:
            _refuse_inexact_join_key(pair, relations)
            pairs.setdefault(pair[0].relation, []).append(pair)
        if not pairs:
            raise UnsupportedSQLError(
                f"{side} JOIN {alias} without an equality of columns in ON",
                "the join hashes on the columns of such an equality",
            )
        for left, column_pairs in pairs.items():
            if side == "LEFT":
                edges.append(
                    JoinEdge(left, right, tuple(column_pairs), left_outer=True)
                )
            elif side == "RIGHT":
                # a RIGHT JOIN r is a LEFT JOIN from r to a, each pair as (column of r, column of a):
                edges.append(
                    JoinEdge(
                        right,
                        left,
                        tuple((b, a) for a, b in column_pairs),
                        left_outer=True,
                    )
                )
            else:
                edges.append(
                    JoinEdge(left, right, tuple(column_pairs), full_outer=True)
                )
        item.append(alias)
    return edges, filters


def _inner_join_conditions(select: exp.Select) -> list[exp.Expr]:
    """The ON conditions of the inner joins of FROM, which are conditions of WHERE: ``FROM a JOIN b ON c`` is
    ``FROM a, b WHERE c``.

    As in DuckDB, the ON of ``JOIN t`` may read ``t`` and every table before it in FROM, also one before a comma.

    :param select: The qualified SELECT statement, whose SEMI and ANTI JOINs are detached.
    :return: The ON conditions, in the order of FROM.
    :raises ValueError: For an ON condition that reads a later table.
    :raises UnsupportedSQLError: For an ON condition that reads a nullable table of an outer join before it.
    """
    conditions: list[exp.Expr] = []
    nullable: set[str] = nullable_aliases(select)
    # the aliases of the tables before the join and of its own table:
    seen: list[str] = [select.args["from_"].this.alias_or_name]
    for join in select.args.get("joins") or []:
        alias: str = join.this.alias_or_name
        seen.append(alias)
        if join.args.get("side") or join.args.get("on") is None:
            continue
        # the tables are checked on the condition as written, so that dropping TRUE or factoring cannot hide one:
        for column in join.args["on"].find_all(exp.Column):
            if column.table not in seen:
                raise ValueError(
                    f"the ON condition of JOIN {alias} reads {_sql(column)}: it can read only "
                    f"{', '.join(seen)}, the tables up to its own"
                )
            if column.table in nullable:
                raise UnsupportedSQLError(
                    f"the ON condition of JOIN {alias} over a nullable table of an outer join",
                    f"{_sql(column)}: DuckDB applies it after the outer join, where the columns of {column.table} "
                    "may be NULL",
                )
        conditions.append(join.args["on"])
    return conditions


# the translation of the condition:


def _conjuncts_of_where(condition: exp.Expr, relations: _Relations) -> list[Predicate]:
    """Translates the condition of WHERE into its conjuncts, with the common conjuncts of every OR pulled out.

    A conjunct ``TRUE`` is dropped, a ``BETWEEN`` gives two conjuncts; repeated conjuncts (also ``a.x = b.y`` and
    ``b.y = a.x``) are kept once.

    :param condition: The qualified condition.
    :param relations: The relations of the query.
    :return: The conjuncts, in the order of the query.
    :raises UnsupportedSQLError: For a construct the translation does not know, e.g. ``FALSE`` or ``IS NULL``.
    :raises ValueError: For a literal of the wrong type or an invalid date.
    """
    conjuncts: list[Predicate] = []
    for part in _flatten(_unwrap(condition), exp.And):
        if isinstance(part, exp.Boolean) and part.this is True:
            continue
        predicate: Predicate = _predicate(part, relations)
        if isinstance(predicate, Or):
            conjuncts.extend(_factor(predicate, relations))
        else:
            # a BETWEEN has become an AND of two comparisons, which are two conjuncts:
            conjuncts.extend(_conjuncts_of(predicate))
    return _without_repetitions(conjuncts, relations)


def _unwrap(expression: exp.Expr) -> exp.Expr:
    """Removes the parentheses around an expression.

    :param expression: The expression, e.g. ``((a = 1))``.
    :return: The expression inside, e.g. ``a = 1``.
    """
    while isinstance(expression, exp.Paren):
        expression = expression.this
    return expression


def _flatten(expression: exp.Expr, connective: type[exp.Connector]) -> list[exp.Expr]:
    """The parts of a chain of ANDs or ORs, which sqlglot nests in pairs, e.g. ``A AND (B AND C)`` gives A, B, C.

    :param expression: The expression without surrounding parentheses.
    :param connective: ``exp.And`` or ``exp.Or``.
    :return: The parts without surrounding parentheses, in order.
    """
    # an explicit stack instead of recursion, so a chain of thousands of conjuncts does not exhaust Python's stack:
    parts: list[exp.Expr] = []
    stack: list[exp.Expr] = [expression]
    while stack:
        node: exp.Expr = _unwrap(stack.pop())
        if isinstance(node, connective):
            # the right side first, so that the left side is taken first:
            stack.append(node.expression)
            stack.append(node.this)
        else:
            parts.append(node)
    return parts


def _predicate(expression: exp.Expr, relations: _Relations) -> Predicate:
    """Translates a condition into a predicate.

    :param expression: The condition, e.g. ``x BETWEEN 1 AND 5``.
    :param relations: The relations of the query.
    :return: The predicate, e.g. ``x >= 1 AND x <= 5``.
    :raises UnsupportedSQLError: For a construct the translation does not know.
    :raises ValueError: For a literal of the wrong type or an invalid date.
    """
    expression = _unwrap(expression)
    if isinstance(expression, (exp.And, exp.Or)):
        parts: list[Predicate] = [
            _predicate(part, relations)
            for part in _flatten(expression, type(expression))
        ]
        return And(*parts) if isinstance(expression, exp.And) else Or(*parts)
    if isinstance(expression, exp.Not):
        return Not(_predicate(expression.this, relations))
    if isinstance(expression, exp.Is):
        return _is_null(expression, relations)
    if isinstance(expression, (exp.NullSafeEQ, exp.NullSafeNEQ)):
        not_distinct: Predicate = _not_distinct(
            _expression(expression.this, relations),
            _expression(expression.expression, relations),
            relations,
        )
        return (
            not_distinct
            if isinstance(expression, exp.NullSafeEQ)
            else Not(not_distinct)
        )
    if type(expression) in _COMPARISONS:
        return _comparison(
            _COMPARISONS[type(expression)],
            _expression(expression.this, relations),
            _expression(expression.expression, relations),
            relations,
        )
    if isinstance(expression, exp.Between):
        if expression.args.get("symmetric"):
            raise UnsupportedSQLError("BETWEEN SYMMETRIC")
        value: Value = _expression(expression.this, relations)
        return And(
            _comparison(
                Gte, value, _expression(expression.args["low"], relations), relations
            ),
            _comparison(
                Lte, value, _expression(expression.args["high"], relations), relations
            ),
        )
    if isinstance(expression, exp.In):
        if set(_set_arguments(expression)) != {"this", "expressions"}:
            raise UnsupportedSQLError("IN without a list of values")
        value = _expression(expression.this, relations)
        equalities: list[Predicate] = [
            _comparison(Eq, value, _expression(element, relations), relations)
            for element in expression.expressions
        ]
        return equalities[0] if len(equalities) == 1 else Or(*equalities)
    if isinstance(expression, exp.Like):
        return _like(expression, relations)
    # ESCAPE wraps its LIKE; ILIKE is refused before:
    if isinstance(expression, exp.Escape):
        like: exp.Expr = _unwrap(expression.this)
        if not isinstance(like, exp.Like):
            raise UnsupportedSQLError(f"the condition {_sql(expression)} (Escape)")
        return _like(like, relations, expression.expression)
    if isinstance(expression, exp.Boolean):
        raise UnsupportedSQLError(
            f"the condition {_sql(expression)}",
            "TRUE is dropped only as a conjunct of WHERE",
        )
    raise UnsupportedSQLError(
        f"the condition {_sql(expression)} ({type(expression).__name__})"
    )


def _is_null(expression: exp.Is, relations: _Relations) -> IsNull:
    """Translates ``x IS NULL`` into :class:`IsNull`; ``x IS NOT NULL`` is the NOT of it.

    sqlglot reads ``x ISNULL`` and ``x IS UNKNOWN`` as ``x IS NULL`` too, which DuckDB also treats alike.

    :param expression: The IS.
    :param relations: The relations of the query.
    :return: The predicate.
    :raises UnsupportedSQLError: For ``IS TRUE`` and ``IS FALSE``, which test a condition, not a value, or an operand
        the translation does not know, e.g. a condition such as ``(x = 1) IS NULL``.
    """
    if not isinstance(_unwrap(expression.expression), exp.Null):
        raise UnsupportedSQLError(
            f"the condition {_sql(expression)}",
            "IS tests only for NULL; a condition is no value here",
        )
    return IsNull(_expression(expression.this, relations))


def _not_distinct(left: Value, right: Value, relations: _Relations) -> Predicate:
    """The predicate of ``left IS NOT DISTINCT FROM right`` (SQL:1999): equal, where NULL equals NULL.

    It is ``(left IS NULL AND right IS NULL) OR (left IS NOT NULL AND right IS NOT NULL AND left = right)``, which is
    never UNKNOWN. A constant is never NULL, so its tests are dropped: ``x IS NOT DISTINCT FROM 5`` is
    ``x IS NOT NULL AND x = 5``; with NULL on one side it is ``IS NULL`` of the other.

    :param left: The left side.
    :param right: The right side.
    :param relations: The relations of the query, for the kinds of the sides.
    :return: The predicate.
    :raises ValueError: If the sides cannot be compared, e.g. a DATE column and a string, as for ``=``.
    """
    equal: Predicate = _comparison(Eq, left, right, relations)
    if isinstance(left, Null):
        return IsNull(right)
    if isinstance(right, Null):
        return IsNull(left)
    sides: list[Value] = [
        side for side in (left, right) if not isinstance(side, Constant)
    ]
    if not sides:
        return equal
    both_not_null: list[Predicate] = [Not(IsNull(side)) for side in sides]
    equal_values: And = And(*both_not_null, equal)
    if len(sides) == 1:
        return equal_values
    return Or(And(IsNull(left), IsNull(right)), equal_values)


def _like(
    expression: exp.Like, relations: _Relations, escape: exp.Expr | None = None
) -> Predicate:
    """Translates ``value LIKE pattern [ESCAPE 'c']`` into :class:`Like`, and ``NOT LIKE`` into its negation.

    The operand and the pattern may be any strings: columns, constants, string functions, ``||``, a CASE or a scalar
    subquery, but not both constants. The checks follow DuckDB: a quantifier (``ANY``, ``ALL``) first, then the
    operand, then the pattern, then the escape; invalid SQL is a ValueError before a form that is valid but not
    translated is refused.

    :param expression: The LIKE, also written ``~~``; ``NOT LIKE`` and ``!~~`` set its argument ``negate``.
    :param relations: The relations of the query.
    :param escape: The escape of ``ESCAPE``; None without one.
    :return: The predicate, e.g. ``Like(n.name, 'A%')`` or ``Not(Like(n.name, 'A%'))``.
    :raises UnsupportedSQLError: For constants on both sides, ``NULL`` on a side or as the escape, an escape that is
        no constant, ``ESCAPE '%'`` (DuckDB takes a ``%`` at the end of the pattern for a wildcard), a constant
        pattern that ends with its escape (DuckDB fails only for rows that reach it), an expression the translation
        does not know, or an argument of sqlglot's LIKE other than the operand, the pattern and the negation.
    :raises ValueError: For a side or an escape that is a number or a date, an escape of more than one byte, or
        ``LIKE ANY (…)`` and ``LIKE ALL (…)``, which DuckDB rejects.
    """
    others: list[str] = sorted(
        set(_set_arguments(expression)) - {"this", "expression", "negate"}
    )
    if others:
        raise UnsupportedSQLError(
            f"the LIKE {_sql(expression)} with the arguments {', '.join(others)}"
        )

    # DuckDB has no LIKE with a quantifier, whatever the operand; ANY is an OR of the LIKEs, ALL an AND:
    pattern: exp.Expr = _unwrap(expression.expression)
    if isinstance(pattern, (exp.Any, exp.All)):
        connective: str = "an OR" if isinstance(pattern, exp.Any) else "an AND"
        like_word: str = "NOT LIKE" if expression.args.get("negate") else "LIKE"
        raise ValueError(
            f"DuckDB has no {like_word} {_sql(pattern)}: write {connective} of {like_word}s"
        )

    # each side is either fine, invalid (a ValueError at once, as DuckDB rejects it), or valid but not translated
    # (an UnsupportedSQLError raised only after both sides are checked, so invalid SQL is always a ValueError):
    unsupported: list[UnsupportedSQLError] = []
    operand: Value | None = _like_side(
        _unwrap(expression.this), "", unsupported, relations
    )
    pattern_value: Value | None = _like_side(
        pattern, "the pattern ", unsupported, relations
    )
    escape_value: str | None = (
        None if escape is None else _like_escape(_unwrap(escape), unsupported)
    )
    if (
        isinstance(operand, Constant)
        and isinstance(pattern_value, Constant)
        and not unsupported
    ):
        unsupported.append(
            UnsupportedSQLError(
                f"LIKE with the constant {operand} on the left",
                "LIKE matches a column or an expression over one",
            )
        )
    # a constant pattern that ends with its escape: DuckDB fails only for a row whose match reaches the end:
    if (
        isinstance(pattern_value, Constant)
        and escape_value
        and not unsupported
        and _ends_with_escape(cast(str, pattern_value.value), escape_value)
    ):
        unsupported.append(
            UnsupportedSQLError(
                f"the LIKE pattern {pattern_value}, which ends with its escape {escape_value}",
                "DuckDB fails only for a row whose match reaches the end of the pattern",
            )
        )
    if unsupported:
        raise unsupported[0]
    assert operand is not None and pattern_value is not None
    like: Like = Like(operand, pattern_value, escape_value or None)
    return Not(like) if expression.args.get("negate") else like


def _ends_with_escape(pattern: str, escape: str) -> bool:
    """Whether a LIKE pattern ends with an escape character that escapes nothing.

    :param pattern: The pattern.
    :param escape: The escape character, one character.
    :return: True if the escape characters at the end of the pattern are odd in number.
    """
    count: int = len(pattern) - len(pattern.rstrip(escape))
    return count % 2 == 1


def _like_side(
    side: exp.Expr,
    role: str,
    unsupported: list[UnsupportedSQLError],
    relations: _Relations,
) -> Value | None:
    """The operand or the pattern of a LIKE, refusing a value that is no string.

    :param side: The side, unwrapped.
    :param role: ``""`` for the operand, ``"the pattern "`` for the pattern, the start of the message.
    :param unsupported: Collects the refusal of a side that is valid SQL but not translated.
    :param relations: The relations of the query.
    :return: The value, a :class:`Constant` for a constant; None if the side was collected in ``unsupported``.
    :raises ValueError: For a column, a constant or an expression that is no string; an expression that is always
        NULL is collected in ``unsupported``.
    """
    if isinstance(side, exp.Column):
        column: QualifiedColumn = _column(side, relations)
        _check_string_column(column, role, relations)
        return column
    if (
        isinstance(side, exp.Null)
        or side.find(exp.Column, exp.AggFunc, exp.Case, exp.Placeholder) is None
    ):
        value: _ConstantValue | None = _like_constant(
            side, role, unsupported, relations
        )
        return None if value is None else Constant(value)
    try:
        translated: Value = _expression(side, relations)
    except UnsupportedSQLError as error:
        unsupported.append(error)
        return None
    kind: str = _kind(translated, relations)
    # a side that is always NULL, e.g. a CASE of NULLs only, fits every type in DuckDB, which gives UNKNOWN:
    if kind == "null":
        where: str = "pattern" if role else "operand"
        unsupported.append(
            UnsupportedSQLError(
                f"NULL as the LIKE {where}",
                f"{translated} is always NULL; LIKE with NULL selects no row",
            )
        )
        return None
    if kind != "string":
        raise ValueError(
            f"{role}{translated} is {_with_article(kind)}: LIKE needs a string"
        )
    return translated


def _like_escape(
    escape: exp.Expr, unsupported: list[UnsupportedSQLError]
) -> str | None:
    """The escape character of a LIKE, checked as DuckDB checks it.

    :param escape: The escape of ``ESCAPE``, unwrapped.
    :param unsupported: Collects the refusal of an escape that is valid SQL but not translated.
    :return: The escape, ``''`` for none; None if the escape was collected in ``unsupported``.
    :raises ValueError: For an escape that is no string, or of more than one byte in UTF-8, as DuckDB.
    """
    if isinstance(escape, exp.Null):
        unsupported.append(
            UnsupportedSQLError(
                "ESCAPE NULL", "LIKE with an escape NULL selects no row"
            )
        )
        return None
    if escape.find(exp.Column, exp.AggFunc, exp.Case, exp.Placeholder) is not None:
        unsupported.append(
            UnsupportedSQLError(
                f"the ESCAPE {_sql(escape)}", "write the escape as a string literal"
            )
        )
        return None
    try:
        value: _ConstantValue = _constant(escape)
    except UnsupportedSQLError as error:
        unsupported.append(error)
        return None
    if not isinstance(value, str):
        literal: Constant = Constant(value)
        raise ValueError(
            f"the ESCAPE {literal} is {_with_article(_argument_kind(literal, None))}: "
            "ESCAPE needs a string"
        )
    strings.check_escape(value)
    if value == "%":
        unsupported.append(
            UnsupportedSQLError(
                "ESCAPE '%'",
                "DuckDB takes a % at the end of the pattern for a wildcard; choose another escape",
            )
        )
        return None
    return value


def _check_string_column(
    column: QualifiedColumn, role: str, relations: _Relations
) -> None:
    """Refuses a column of LIKE that is no string column, as DuckDB does.

    :param column: The column, the operand or the pattern of a LIKE.
    :param role: ``""`` for the operand, ``"the pattern "`` for the pattern, the start of the message.
    :param relations: The relations of the query, for the types of columns.
    :raises ValueError: If the column is no VARCHAR.
    """
    if _kind(column, relations) != "string":
        raise ValueError(
            f"{role}{column} is {_with_article(_type_name(column, relations))}: LIKE needs a string"
        )


def _like_constant(
    side: exp.Expr,
    role: str,
    unsupported: list[UnsupportedSQLError],
    relations: _Relations,
) -> _ConstantValue | None:
    """The value of a side of LIKE that is no column, refusing a value that is no string.

    :param side: The operand or the pattern, unwrapped.
    :param role: ``""`` for the operand, ``"the pattern "`` for the pattern, the start of the message.
    :param unsupported: Collects the refusal of a side that is valid SQL but not translated: ``NULL`` or an
        expression the translation does not know.
    :param relations: The relations of the query, for the kinds of constants.
    :return: The value, or None if the side was collected in ``unsupported``.
    :raises ValueError: For a number or a date, which DuckDB rejects in LIKE.
    """
    if isinstance(side, exp.Null):
        where: str = "pattern" if role else "operand"
        unsupported.append(
            UnsupportedSQLError(
                f"NULL as the LIKE {where}", "LIKE with NULL selects no row"
            )
        )
        return None
    try:
        value: _ConstantValue = _constant(side)
    except UnsupportedSQLError as error:
        unsupported.append(error)
        return None
    if not isinstance(value, str):
        literal: Constant = Constant(value)
        prefix: str = role or "the literal "
        raise ValueError(
            f"{prefix}{literal} is {_with_article(_kind(literal, relations))}: LIKE needs a string"
        )
    return value


def _expression(expression: exp.Expr, relations: _Relations) -> Value:
    """Translates a value, an operand of a comparison or an output, into a column, a constant or arithmetic.

    A part without a column is folded into one constant with DuckDB's types, e.g. ``o.total * (1 + 1)`` becomes
    ``o.total * 2``; ``+ - * /`` and unary minus over a column become :class:`Add`, :class:`Sub`, :class:`Mul`,
    :class:`Div` and :class:`Neg`.

    :param expression: The value, e.g. ``n1.name``, ``'SPAIN'``, ``DATE '2024-01-01'``, ``1 + 10``,
        ``o.total * (1 - 0.05)``, ``sum(o.total) / count(*)`` or the placeholder ``$1`` of a scalar subquery.
    :param relations: The relations of the query.
    :return: The column, constant, aggregate, scalar subquery or arithmetic.
    :raises UnsupportedSQLError: For date arithmetic or a string literal in arithmetic over a column (e.g.
        ``o.total + '1'``), which DuckDB may accept, or any other construct the translation does not know, e.g. ``%``.
    :raises ValueError: For an invalid date, arithmetic that DuckDB rejects (on a VARCHAR column, a date in ``* /`` or
        under unary minus, date arithmetic with other operands), arithmetic on constants with a string or a date
        or with an integer too large for a ``float`` in a computation with a ``float``, or an aggregate that DuckDB
        rejects, see :func:`_aggregate`.
    """
    expression = _unwrap(expression)
    if isinstance(expression, exp.Column):
        return _column(expression, relations)
    if isinstance(expression, exp.Null):
        return Null()
    if isinstance(expression, exp.Placeholder):
        return ScalarSubquery(int(expression.this))
    if type(expression) in _AGGREGATES:
        return _aggregate(expression, relations)
    if isinstance(expression, exp.Case):
        return _case(expression, relations)
    if isinstance(expression, exp.Coalesce):
        return _coalesce(expression, relations)
    if isinstance(expression, exp.Nullif):
        return _nullif(expression, relations)
    # a CASE, COALESCE and NULLIF are never folded, even over constants: each becomes a Case, whose conditions are
    # evaluated per row; a subquery is no constant either: its value is known only when it has run; arithmetic over
    # NULL stays a tree (``1 + NULL`` is ``Add(1, NULL)``), whose value is NULL:
    if (
        expression.find(
            exp.Column,
            exp.AggFunc,
            exp.Case,
            exp.Coalesce,
            exp.Nullif,
            exp.Placeholder,
            exp.Null,
        )
        is None
    ):
        return Constant(_constant(expression))
    if isinstance(expression, exp.Extract):
        return _extract_year(expression, relations)
    if type(expression) in _STRING_FUNCTION_ARGUMENTS:
        return _string_function(expression, relations)
    if isinstance(expression, exp.Neg):
        operand: Value = _expression(expression.this, relations)
        _check_number(operand, expression, relations)
        return Neg(operand)
    operator: str | None = _operator(expression)
    if operator is None:
        raise _unsupported_expression(expression)
    # date arithmetic first: DuckDB accepts e.g. o.order_date + 1, which the expression trees cannot compute yet:
    if operator in ("+", "-"):
        _check_date_arithmetic(operator, expression, relations)
    left: Value = _expression(expression.this, relations)
    right: Value = _expression(expression.expression, relations)
    is_string: list[bool] = [
        isinstance(side, Constant) and isinstance(side.value, str)
        for side in (left, right)
    ]
    for side, string in zip((left, right), is_string):
        if not string:
            _check_number(side, expression, relations)
    # DuckDB casts a string literal to the type of the other operand, and whether it accepts e.g. o.id + '1' depends
    # on the width of the integer column (INTEGER no, BIGINT yes), which INT does not tell:
    if any(is_string):
        raise UnsupportedSQLError(
            "a string literal in arithmetic over a column",
            f"{_sql(expression)}: write the number without quotes",
        )
    # DuckDB gives + - * of a DECIMAL and NULL the type NULL, which takes no part in the type of a CASE, while that of
    # an integer (or DOUBLE) and NULL is an integer (or DOUBLE), as the arithmetic over the number alone:
    if operator != "/":
        for side, other in ((left, right), (right, left)):
            if (
                _kind(side, relations) == "null"
                and _kind(other, relations) == "number"
                and _number_type(other, relations).kind == "decimal"
            ):
                raise UnsupportedSQLError(
                    "NULL in arithmetic with a DECIMAL",
                    f"{_sql(expression)}: DuckDB gives it the type NULL, not a DECIMAL; it is NULL, so write NULL",
                )
    return _ARITHMETIC[operator](left, right)


def _extract_year(expression: exp.Extract, relations: _Relations) -> ExtractYear:
    """Translates ``extract(year FROM value)`` over a column or an aggregate into :class:`ExtractYear`.

    :func:`_refuse_unsupported` has refused every other unit than the year.

    :param expression: The call of extract.
    :param relations: The relations of the query.
    :return: The year of the value.
    :raises ValueError: For a value that is no date, e.g. an INT or VARCHAR column, which DuckDB rejects.
    """
    operand: Value = _expression(expression.expression, relations)
    kind: str = _kind(operand, relations)
    if kind != "date":
        raise ValueError(
            f"extract needs a date, not {_with_article(kind)}: {_sql(expression)}"
        )
    return ExtractYear(operand)


def _refuse_null_argument(kind: str, call: exp.Expr) -> None:
    """Refuses an argument of a string function whose value is always NULL, e.g. ``upper(NULL)``; DuckDB gives NULL.

    :param kind: The kind of the argument, see :func:`_kind`.
    :param call: The call of the string function.
    :raises UnsupportedSQLError: If the kind is ``null``.
    """
    if kind == "null":
        raise UnsupportedSQLError(
            "NULL as an argument of a string function",
            f"{_sql(call)}: DuckDB gives NULL, which is not translated yet",
        )


def _string_function(expression: exp.Expr, relations: _Relations | None) -> Value:
    """Translates a string function or ``||`` into its expression, e.g. ``substring(c.phone FROM 1 FOR 2)`` into
    :class:`Substring`; over constants only, it is computed into a constant.

    The arguments are checked as DuckDB checks them: a string where a string is needed (a number or a date is a
    ValueError, but for ``||``, which DuckDB casts to a VARCHAR), and as the start and length of a substring an
    integer of at most a BIGINT, see :func:`_check_integer_argument`.

    :param expression: The call, a node of :data:`_STRING_FUNCTION_ARGUMENTS`.
    :param relations: The relations of the query; None for a call over constants, whose arguments are folded.
    :return: The expression, or a :class:`Constant` if all its arguments are constants.
    :raises UnsupportedSQLError: For ``||`` over a number or a date, a string literal as the start or length of a
        substring, an argument that is always NULL, or an argument the translation does not know.
    :raises ValueError: For an argument of a type DuckDB rejects, a value DuckDB's function rejects, e.g. a start of a
        substring beyond its range, an argument more than DuckDB's function takes (sqlglot sets it as another
        argument, e.g. the third argument of ``strpos``), or ``substring`` without a start.
    """
    others: list[str] = sorted(
        set(_set_arguments(expression)) - _STRING_FUNCTION_ARGUMENTS[type(expression)]
    )
    if others:
        raise ValueError(
            f"DuckDB has no {_FUNCTION_NAMES[type(expression)]} with these arguments: {_sql(expression)}"
        )
    if isinstance(expression, exp.Substring) and expression.args.get("start") is None:
        raise ValueError(f"substring needs a start: {_sql(expression)}")

    def argument(node: exp.Expr) -> Value:
        """An argument, folded into a constant if there are no relations."""
        return (
            Constant(_constant(node))
            if relations is None
            else _expression(node, relations)
        )

    def string(node: exp.Expr) -> Value:
        """An argument that must be a string; NULL is refused (DuckDB gives NULL)."""
        value: Value = argument(node)
        kind: str = _argument_kind(value, relations)
        _refuse_null_argument(kind, expression)
        if kind != "string":
            if isinstance(expression, exp.DPipe):
                raise UnsupportedSQLError(
                    f"|| over {_with_article(kind)}",
                    f"{_sql(expression)}: DuckDB casts it to a VARCHAR, which is not translated yet",
                )
            raise ValueError(
                f"{_FUNCTION_NAMES[type(expression)]} needs a string, not "
                f"{_argument_text(value, kind, relations)}: {_sql(expression)}"
            )
        return value

    def integer(node: exp.Expr) -> Value:
        """The start or length of a substring, which must be an integer; NULL is refused (DuckDB gives NULL)."""
        value: Value = argument(node)
        _refuse_null_argument(_argument_kind(value, relations), expression)
        _check_integer_argument(value, expression, relations)
        return value

    result: Value
    if isinstance(expression, exp.Substring):
        length: exp.Expr | None = expression.args.get("length")
        result = Substring(
            string(expression.this),
            integer(expression.args["start"]),
            None if length is None else integer(length),
        )
    elif isinstance(expression, exp.Trim):
        side: str = str(expression.args.get("position") or "BOTH").upper()
        characters: exp.Expr | None = expression.expression
        trim: type[Trim | LTrim | RTrim] = {
            "BOTH": Trim,
            "LEADING": LTrim,
            "TRAILING": RTrim,
        }[side]
        operand: Value = string(expression.this)
        result = trim(operand, " " if characters is None else string(characters))
    elif isinstance(expression, exp.Upper):
        result = Upper(string(expression.this))
    elif isinstance(expression, exp.Lower):
        result = Lower(string(expression.this))
    elif isinstance(expression, exp.StrPosition):
        haystack: Value = string(expression.this)
        result = Position(string(expression.args["substr"]), haystack)
    elif isinstance(expression, exp.Length):
        result = CharLength(string(expression.this))
    else:
        result = Concat(string(expression.this), string(expression.expression))
    if all(isinstance(child, Constant) for child in result.children()):
        return Constant(result.evaluate({}))
    return result


# the names of the string functions of sqlglot in messages:
_FUNCTION_NAMES: dict[type[exp.Expr], str] = {
    exp.Substring: "substring",
    exp.Trim: "trim",
    exp.Upper: "upper",
    exp.Lower: "lower",
    exp.StrPosition: "position",
    exp.Length: "length",
    exp.DPipe: "||",
}


def _argument_kind(value: Value, relations: _Relations | None) -> str:
    """The kind of an argument of a string function, see :func:`_kind`.

    :param value: The argument; a constant if there are no relations.
    :param relations: The relations of the query; None for arguments that are constants.
    :return: ``number``, ``string``, ``date`` or ``null`` (an argument that is always NULL).
    """
    if relations is not None:
        return _kind(value, relations)
    constant: Any = cast(Constant, value).value
    if isinstance(constant, str):
        return "string"
    return "date" if isinstance(constant, datetime.date) else "number"


def _argument_text(value: Value, kind: str, relations: _Relations | None) -> str:
    """An argument with its type or kind, for a message, e.g. ``o.id, an INT`` or ``1, a number``.

    :param value: The argument.
    :param kind: Its kind.
    :param relations: The relations of the query, for the type of a column; None for a constant.
    :return: The text.
    """
    if isinstance(value, QualifiedColumn) and relations is not None:
        return f"{value}, {_with_article(_type_name(value, relations))}"
    return f"{value}, {_with_article(kind)}"


def _check_integer_argument(
    value: Value, expression: exp.Expr, relations: _Relations | None
) -> None:
    """Refuses a start or length of a substring that DuckDB does not take: it takes an INTEGER or a BIGINT.

    :param value: The start or length.
    :param expression: The call of substring, for the message.
    :param relations: The relations of the query; None for arguments that are constants.
    :raises UnsupportedSQLError: For a string literal, which DuckDB casts to a number, or a value whose integer type
        is not known: one that holds a scalar subquery or a column of a derived table whose type the catalog cannot
        name.
    :raises ValueError: For a value that is no integer (a DECIMAL, a DOUBLE, a string column, a date), a HUGEINT (an
        integer literal beyond a BIGINT, or a value that holds ``sum``, which is a HUGEINT over integers), as DuckDB.
    """
    if isinstance(value, Constant) and isinstance(value.value, str):
        raise UnsupportedSQLError(
            "a string literal as the start or length of substring",
            f"{_sql(expression)}: write the number without quotes",
        )
    kind: str = _argument_kind(value, relations)
    is_integer: bool = kind == "number" and (
        isinstance(value.value, int)
        if isinstance(value, Constant)
        else _number_type(value, cast(_Relations, relations)).kind == "integer"
    )
    if not is_integer:
        what: str = _argument_text(value, kind, relations)
        if kind == "number":
            what = f"{value}, a DECIMAL or DOUBLE"
            if isinstance(value, QualifiedColumn) and relations is not None:
                what = _argument_text(value, kind, relations)
        raise ValueError(f"substring needs an integer, not {what}: {_sql(expression)}")
    # the nodes that give the value: operands of arithmetic and results of a CASE, but not its conditions and not
    # the arguments of aggregates, length, position and extract, whose types do not decide the type of the value:
    nodes: list[Expression] = []
    pending: list[Expression] = [value]
    while pending:
        node: Expression = pending.pop()
        nodes.append(node)
        if isinstance(node, Case):
            pending.extend(node.results())
        elif not isinstance(node, (AggregateCall, ExtractYear, *_STRING_INTEGERS)):
            pending.extend(node.children())
    for node in nodes:
        if (isinstance(node, Constant) and isinstance(node.value, int)) and not (
            -_LARGEST_BIGINT - 1 <= node.value <= _LARGEST_BIGINT
        ):
            raise ValueError(
                f"substring needs a BIGINT, not the HUGEINT {node}: {_sql(expression)}"
            )
        if isinstance(node, AggregateCall) and node.function == "sum":
            raise ValueError(
                f"substring needs a BIGINT, not the HUGEINT {node}: {_sql(expression)}"
            )
        if isinstance(node, ScalarSubquery) or (
            isinstance(node, QualifiedColumn)
            and relations is not None
            and _column_type(node, relations) is None
        ):
            raise UnsupportedSQLError(
                f"{node} as the start or length of substring",
                f"{_sql(expression)}: its integer type is not known, DuckDB takes no HUGEINT",
            )


def _aggregate(expression: exp.Expr, relations: _Relations) -> AggregateCall:
    """Translates a call of ``count``, ``sum``, ``avg``, ``min`` or ``max`` into an :class:`AggregateCall`.

    ``count(*)`` and ``count()`` count rows; any other argument is translated as a value, see :func:`_expression`.
    With DISTINCT, e.g. ``count(DISTINCT x)`` or ``sum(DISTINCT x)``, the call aggregates the different values of
    ``x``; it is checked as the call without DISTINCT.

    :param expression: The call, e.g. ``sum(l.l_extendedprice * (1 - l.l_discount))``.
    :param relations: The relations of the query.
    :return: The aggregate call.
    :raises UnsupportedSQLError: For ``count(n.*)`` or ``min`` and ``max`` with a second argument, also after
        DISTINCT.
    :raises ValueError: For an argument that holds an aggregate, ``sum`` or ``avg`` of a string or a date, ``count``,
        ``sum`` or ``avg`` with two arguments (also after DISTINCT), DISTINCT without a value, ``count(DISTINCT *)``,
        ``count(DISTINCT n.*)``, or ``*`` or ``n.*`` as the argument of any other function, all of which DuckDB rejects.
    """
    function: AggregateFunction = _AGGREGATES[type(expression)]
    distinct: bool = isinstance(expression.this, exp.Distinct)
    argument: exp.Expr | None = expression.this
    values: list[exp.Expr] = expression.this.expressions if distinct else []
    # a second argument stands after the first, or after DISTINCT among its values:
    if set(_set_arguments(expression)) - {"this", "big_int"} or len(values) > 1:
        if function == "count":
            raise ValueError(f"DuckDB has no count of two values: {_sql(expression)}")
        # DuckDB's min and max of two values give a list of the smallest or largest values; sqlglot does not parse
        # sum or avg of two values without DISTINCT, so only min and max get here without it:
        if function in ("min", "max") or not distinct:
            raise UnsupportedSQLError(
                f"{function} with a second argument", _sql(expression)
            )
        raise ValueError(f"DuckDB has no {function} of two values: {_sql(expression)}")
    # DuckDB does not parse DISTINCT without a value, e.g. count(DISTINCT):
    if distinct and not values:
        raise ValueError(f"DISTINCT needs a value: {_sql(expression)}")
    if distinct:
        if function == "count" and (
            isinstance(values[0], exp.Star)
            or (
                isinstance(values[0], exp.Column)
                and isinstance(values[0].this, exp.Star)
            )
        ):
            raise ValueError(
                f"DuckDB has no count of the distinct rows: {_sql(expression)}"
            )
        argument = values[0]
    if argument is None or isinstance(argument, exp.Star):
        if function != "count":
            raise ValueError(f"only count counts rows: {_sql(expression)}")
        return AggregateCall("count", None)
    if isinstance(argument, exp.Column) and isinstance(argument.this, exp.Star):
        if function != "count":
            raise ValueError(
                f"DuckDB has no {function} of all columns of a table: {_sql(expression)}"
            )
        raise UnsupportedSQLError(_sql(expression), "write count(*)")
    value: Value = _expression(argument, relations)
    if function in ("sum", "avg") and _kind(value, relations) not in ("number", "null"):
        what: str = (
            _type_name(value, relations)
            if isinstance(value, QualifiedColumn)
            else _kind(value, relations)
        )
        raise ValueError(
            f"DuckDB has no {function} of {_with_article(what)}: {_sql(expression)}"
        )
    return AggregateCall(function, value, distinct)


@dataclass(frozen=True)
class _NumberType:
    """The type of a number as far as it decides the type of a CASE: DuckDB's INTEGER (also BIGINT and HUGEINT),
    DECIMAL with its scale, or DOUBLE."""

    #: integer, decimal or double:
    kind: Literal["integer", "decimal", "double"]
    #: the digits after the point of a DECIMAL; 0 for the other kinds:
    scale: int = 0


def _case(expression: exp.Case, relations: _Relations) -> Case:
    """Translates ``CASE WHEN p THEN v … ELSE d END``, or ``CASE x WHEN y THEN v … END``, into a :class:`Case` whose
    results have one type, as in DuckDB.

    The simple form ``CASE x WHEN y`` tests ``x = y`` for each branch, as DuckDB does. The results must be of one
    kind; numbers of different types get DuckDB's common type: a DOUBLE if one is a DOUBLE, else a DECIMAL with the
    largest scale if one is a DECIMAL (an integer has scale 0), else an integer. Each result of another type is
    converted by adding a zero of the common type, which DuckDB computes with that type too: a constant at once
    (``0`` becomes ``0.0000`` next to ``DECIMAL(18,4)``), any other result as ``Add(result, 0.00)`` or
    ``Add(result, 0.0)``. A NULL result fits every type: it takes no part in the kind and the common type and stays
    :class:`Null`.

    :param expression: The CASE.
    :param relations: The relations of the query.
    :return: The CASE expression.
    :raises UnsupportedSQLError: For a string literal next to a result of another kind (DuckDB casts the literal,
        e.g. ``'2024-05-05'`` to a DATE), or a condition or result the translation does not know.
    :raises ValueError: For results of different kinds that DuckDB does not mix, e.g. a VARCHAR column and a number,
        or a condition or result that DuckDB rejects.
    """
    operand: exp.Expr | None = expression.this
    subject: Value | None = None if operand is None else _expression(operand, relations)
    branches: list[tuple[Predicate, Value]] = []
    for branch in expression.args.get("ifs") or []:
        condition: Predicate = (
            _predicate(branch.this, relations)
            if subject is None
            else _comparison(
                Eq, subject, _expression(branch.this, relations), relations
            )
        )
        branches.append((condition, _expression(branch.args["true"], relations)))
    if not branches:
        raise ValueError(f"CASE needs at least one WHEN: {_sql(expression)}")
    default_expression: exp.Expr | None = expression.args.get("default")
    default: Value | None = (
        None
        if default_expression is None
        else _expression(default_expression, relations)
    )
    return _typed_case(branches, default, expression, relations)


def _typed_case(
    branches: list[tuple[Predicate, Value]],
    default: Value | None,
    written: exp.Func,
    relations: _Relations,
) -> Case:
    """A :class:`Case` of translated branches whose results get one type, as in DuckDB, see :func:`_case`.

    :param branches: The conditions and their results.
    :param default: The result of ELSE, or None.
    :param written: The CASE, COALESCE or NULLIF as written, for messages.
    :param relations: The relations of the query, for the types of the results.
    :return: The CASE expression.
    :raises UnsupportedSQLError: For a string literal next to a result of another kind.
    :raises ValueError: For results of different kinds that DuckDB does not mix.
    """
    results: list[Value] = [result for _, result in branches]
    results += [] if default is None else [default]
    # NULL fits every type, so only the other results decide the type; a value of the kind null is NULL, e.g. a CASE
    # of NULLs only or min(NULL):
    typed: list[Value] = [
        result for result in results if _kind(result, relations) != "null"
    ]
    _check_result_kinds(typed, written, relations)
    if not typed or _kind(typed[0], relations) != "number":
        return Case(branches, default)
    common: _NumberType = _common_number_type(
        [_number_type(result, relations) for result in typed]
    )
    return Case(
        [
            (condition, _converted(result, common, relations))
            for condition, result in branches
        ],
        None if default is None else _converted(default, common, relations),
    )


def _coalesce(expression: exp.Coalesce, relations: _Relations) -> Value:
    """Translates ``COALESCE(v1, …, vn)`` (also written ``IFNULL`` or ``NVL``) into the CASE that SQL-92 defines it
    as: ``CASE WHEN v1 IS NOT NULL THEN v1 … WHEN vn-1 IS NOT NULL THEN vn-1 ELSE vn END``.

    Its results get one type as those of a CASE (see :func:`_case`), as in DuckDB, e.g. ``COALESCE(o.id, 1.5)`` is a
    DECIMAL with scale 1. Each argument is translated once and shared by its condition and its result. A COALESCE as
    an argument is merged into the call, ``COALESCE(COALESCE(a, b), c)`` is ``COALESCE(a, b, c)`` with the same value
    and type, so a nesting of COALESCE does not double the CASE per level.

    :param expression: The call.
    :param relations: The relations of the query.
    :return: The CASE; for a single argument the argument itself.
    :raises UnsupportedSQLError: For a string literal next to an argument of another kind (DuckDB casts the literal).
    :raises ValueError: For arguments of kinds that DuckDB does not mix, e.g. a VARCHAR column and a number.
    """
    values: list[Value] = [
        _expression(argument, relations) for argument in _coalesce_arguments(expression)
    ]
    if len(values) == 1:
        return values[0]
    branches: list[tuple[Predicate, Value]] = [
        (Not(IsNull(value)), value) for value in values[:-1]
    ]
    return _typed_case(branches, values[-1], expression, relations)


def _coalesce_arguments(expression: exp.Coalesce) -> list[exp.Expr]:
    """The arguments of a COALESCE, with the arguments of each COALESCE among them in its place.

    :param expression: The call.
    :return: The arguments, none of them a COALESCE, e.g. ``a, b, c`` for ``COALESCE(COALESCE(a, b), c)``.
    """
    arguments: list[exp.Expr] = []
    for argument in [expression.this, *expression.expressions]:
        inner: exp.Expr = _unwrap(argument)
        if isinstance(inner, exp.Coalesce):
            arguments += _coalesce_arguments(inner)
        else:
            arguments.append(argument)
    return arguments


def _nullif(expression: exp.Nullif, relations: _Relations) -> Case:
    """Translates ``NULLIF(a, b)`` into the CASE that SQL-92 defines it as: ``CASE WHEN a = b THEN NULL ELSE a END``.

    As in DuckDB, its type is the type of ``a``, and ``a = b`` compares in the common type of both.

    :param expression: The call.
    :param relations: The relations of the query.
    :return: The CASE.
    :raises ValueError: For arguments that cannot be compared, e.g. a VARCHAR column and a number.
    """
    value: Value = _expression(expression.this, relations)
    equal: Predicate = _comparison(
        Eq, value, _expression(expression.expression, relations), relations
    )
    return _typed_case([(equal, Null())], value, expression, relations)


def _check_result_kinds(
    results: list[Value], expression: exp.Func, relations: _Relations
) -> None:
    """Refuses results of a CASE of different kinds (number, string, date), as DuckDB does.

    :param results: The results that are no NULL, the default last.
    :param expression: The CASE, COALESCE or NULLIF as written, for the message, which names it.
    :param relations: The relations of the query, for the types of columns.
    :raises UnsupportedSQLError: For a string literal next to results of one other kind, which DuckDB casts to it.
    :raises ValueError: For results of two kinds that are no string literals, which DuckDB does not mix.
    """
    kinds: set[str] = {_kind(result, relations) for result in results}
    if len(kinds) <= 1:
        return
    # CASE, COALESCE and NULLIF are functions to sqlglot:
    construct: str = expression.sql_name()
    # the kinds of the results that are no string literals: DuckDB casts a string literal, but nothing else:
    other_kinds: set[str] = {
        _kind(result, relations)
        for result in results
        if not (isinstance(result, Constant) and isinstance(result.value, str))
    }
    if len(other_kinds) == 1:
        kind: str = next(iter(other_kinds))
        raise UnsupportedSQLError(
            f"a string literal next to {_with_article(kind)} in {construct}",
            f"{_sql(expression)}: DuckDB casts the literal to {_with_article(kind)}; write it as one",
        )
    raise ValueError(
        f"DuckDB cannot mix values of the kinds {', '.join(sorted(kinds))} in {construct}: {_sql(expression)}"
    )


def _number_type(value: Value, relations: _Relations) -> _NumberType:
    """The type DuckDB gives a number: an INT column is an integer, a DECIMAL column a DECIMAL of its scale, a
    constant by its Python type; ``+`` and ``-`` take the larger scale, ``*`` adds the scales, ``/`` gives a DOUBLE,
    and any DOUBLE operand makes a DOUBLE; ``count`` is an integer, ``avg`` a DOUBLE, ``sum``, ``min`` and ``max``
    have the type of their argument, a CASE the type of its results, ``extract`` an integer (a BIGINT); a column of a
    derived table has the type of the output it shows. NULL counts as an integer, which adds nothing to a common
    type: in DuckDB, NULL takes the type of the values next to it.

    :param value: A value of the kind number.
    :param relations: The relations of the query, for the types of columns.
    :return: The type.
    """
    if isinstance(value, QualifiedColumn):
        schema: TableSchema | _DerivedSchema = relations.schemas[value.relation]
        if isinstance(schema, _DerivedSchema):
            number_type: _NumberType | None = schema.column(value.column).number_type
            if number_type is not None:
                return number_type
        column_type: Any = _column_type(value, relations)
        if column_type.kind == TypeKind.DECIMAL:
            return _NumberType("decimal", column_type.scale)
        return _NumberType("integer")
    if isinstance(value, Constant):
        if isinstance(value.value, float):
            return _NumberType("double")
        if isinstance(value.value, Decimal):
            exponent: int = int(value.value.as_tuple().exponent)
            return _NumberType("decimal", max(0, -exponent))
        return _NumberType("integer")
    if isinstance(value, AggregateCall):
        if value.function == "count":
            return _NumberType("integer")
        if value.function == "avg" or value.argument is None:
            return _NumberType("double")
        return _number_type(value.argument, relations)
    if isinstance(value, Case):
        # the translation has given every result but NULL the same type:
        return _number_type(_typed_result(value, relations), relations)
    if isinstance(value, (ExtractYear, Null, *_STRING_INTEGERS)):
        return _NumberType("integer")
    if isinstance(value, ScalarSubquery):
        subquery_type: _NumberType | None = relations.subquery_number_types[
            value.number - 1
        ]
        assert subquery_type is not None
        return subquery_type
    if isinstance(value, Neg):
        return _number_type(value.operand, relations)
    if isinstance(value, Div):
        return _NumberType("double")
    assert isinstance(value, (Add, Sub, Mul))
    left: _NumberType = _number_type(value.left, relations)
    right: _NumberType = _number_type(value.right, relations)
    if isinstance(value, Mul) and "double" not in (left.kind, right.kind):
        kind: Literal["integer", "decimal"] = (
            "decimal" if "decimal" in (left.kind, right.kind) else "integer"
        )
        return _NumberType(kind, left.scale + right.scale)
    return _common_number_type([left, right])


def _common_number_type(types: list[_NumberType]) -> _NumberType:
    """DuckDB's common type of numbers: a DOUBLE if one is, else a DECIMAL of the largest scale if one is, else an
    integer.

    :param types: The types, at least one.
    :return: The common type.
    """
    kinds: set[str] = {number_type.kind for number_type in types}
    if "double" in kinds:
        return _NumberType("double")
    if "decimal" in kinds:
        return _NumberType("decimal", max(number_type.scale for number_type in types))
    return _NumberType("integer")


def _converted(value: Value, target: _NumberType, relations: _Relations) -> Value:
    """A number converted to a type by adding a zero of that type, as DuckDB computes ``x + 0.00`` with the larger
    scale and ``x + 0e0`` as a DOUBLE; a constant is converted at once.

    :param value: The number.
    :param target: The type, the common type of a CASE, which has at least the scale of the number.
    :param relations: The relations of the query, for the types of columns.
    :return: The value itself if it has the type already, else the converted value.
    :raises ValueError: For a constant whose conversion has more than 38 digits or is too large for a ``float``.
    """
    if isinstance(value, Null) or _number_type(value, relations) == target:
        return value
    # a Decimal zero of the scale, e.g. 0.0000 for scale 4:
    zero: Number = 0.0 if target.kind == "double" else Decimal(0).scaleb(-target.scale)
    if isinstance(value, Constant):
        return Constant(arithmetic.add(cast(Number, value.value), zero))
    return Add(value, Constant(zero))


def _check_number(operand: Value, expression: exp.Expr, relations: _Relations) -> None:
    """Refuses an operand of arithmetic over columns that is no number, as DuckDB does.

    :param operand: The translated operand.
    :param expression: The arithmetic, for the message.
    :param relations: The relations of the query, for the types of columns.
    :raises ValueError: If the operand, a column or a constant, is a string or a date; NULL is accepted.
    """
    kind: str = _kind(operand, relations)
    if kind not in ("number", "null"):
        what: str = (
            f"{operand}, {_with_article(_type_name(operand, relations))}"
            if isinstance(operand, QualifiedColumn)
            else f"{operand}, {_with_article(kind)}"
        )
        raise ValueError(f"arithmetic needs numbers, not {what}: {_sql(expression)}")


def _operator(expression: exp.Expr) -> str | None:
    """The operator of an arithmetic node of sqlglot as DuckDB's ``+ - * /`` write it.

    :param expression: The node.
    :return: ``+``, ``-``, ``*`` or ``/``; None for any other node, also for a division with flags of other dialects
        (typed, safe), which DuckDB's ``/`` never sets.
    """
    if type(expression) in _OPERATORS and set(_set_arguments(expression)) == {
        "this",
        "expression",
    }:
        return _OPERATORS[type(expression)]
    return None


def _unsupported_expression(expression: exp.Expr) -> UnsupportedSQLError:
    """The refusal of a value that is neither a column, a literal nor arithmetic of ``+ - * /``.

    :param expression: The value, e.g. ``7 // 2`` or ``n.id % 2``.
    :return: The error, to be raised.
    """
    if isinstance(expression, exp.IntDiv):
        return UnsupportedSQLError(
            f"the integer division {_sql(expression)}", "write / for a division"
        )
    # a comparison, IS NULL, LIKE, AND, OR and NOT give a BOOLEAN, which no value holds:
    if isinstance(expression, (exp.Predicate, exp.Connector, exp.Not)):
        return UnsupportedSQLError(
            f"the condition {_sql(expression)} as a value",
            "a condition gives a BOOLEAN, which is not translated; write CASE WHEN … THEN … ELSE … END",
        )
    if expression.find(exp.Column) is not None:
        return UnsupportedSQLError(
            f"the expression {_sql(expression)} over a column",
            "arithmetic over columns knows + - * / and unary minus",
        )
    return UnsupportedSQLError(
        f"the expression {_sql(expression)} ({type(expression).__name__})"
    )


def _constant(expression: exp.Expr) -> _ConstantValue:
    """Computes the value of a literal or of arithmetic on numeric literals, with DuckDB's types.

    A number with an exponent (``1e2``) is a ``float``, as DuckDB's DOUBLE; any other number with a point a
    ``Decimal``, any other number an ``int``. Arithmetic is folded by the functions of
    :mod:`~system.query_processing.arithmetic`.

    :param expression: The literal or arithmetic, without columns.
    :return: The value.
    :raises UnsupportedSQLError: For a column inside arithmetic or a construct the translation does not know.
    :raises ValueError: For an invalid date, arithmetic on a non-number, or an integer too large for a ``float`` in a
        computation with a ``float``.
    """
    expression = _unwrap(expression)
    if isinstance(expression, exp.Literal):
        return _literal(expression)
    if _is_date_literal(expression):
        return _date(expression.this.this)
    if isinstance(expression, exp.Neg):
        return arithmetic.neg(_number(expression.this))
    # a string function over constants, computed as it would be per row:
    if type(expression) in _STRING_FUNCTION_ARGUMENTS:
        return cast(Constant, _string_function(expression, None)).value
    # extract of a date literal; DuckDB rejects any other constant, also a string literal:
    if isinstance(expression, exp.Extract):
        date: _ConstantValue = _constant(expression.expression)
        if not isinstance(date, datetime.date):
            raise ValueError(
                f"extract needs a date, not the literal {Constant(date)}: {_sql(expression)}"
            )
        return date.year
    operator: str | None = _operator(expression)
    if operator is None:
        raise _unsupported_expression(expression)
    # DuckDB adds days or intervals to dates and subtracts dates; the expression trees have no such arithmetic:
    if operator in ("+", "-"):
        _check_date_arithmetic(operator, expression, None)
    return _FOLDINGS[operator](_number(expression.this), _number(expression.expression))


def _date(text: str) -> datetime.date:
    """The date that a string of the form yyyy-mm-dd names.

    :param text: The string, e.g. ``2024-01-02``.
    :return: The date.
    :raises ValueError: For a string of another form or an invalid date, e.g. ``2024-02-30``.
    """
    try:
        # fromisoformat alone would also accept e.g. 20240101 and 2024-W01-1:
        if _DATE_PATTERN.fullmatch(text) is None:
            raise ValueError(text)
        return datetime.date.fromisoformat(text)
    except ValueError as error:
        raise ValueError(f"{text!r} is no date of the form yyyy-mm-dd") from error


def _check_date_arithmetic(
    operator: str, expression: exp.Expr, relations: _Relations | None
) -> None:
    """Refuses ``+`` or ``-`` with a date or an interval operand; returns for arithmetic on numbers.

    :param operator: ``+`` or ``-``.
    :param expression: The addition or subtraction.
    :param relations: The relations of the query, for the types of columns; None for arithmetic on constants.
    :raises UnsupportedSQLError: For date arithmetic that DuckDB accepts, or whose operand has a type known only
        after folding or computing, e.g. ``(1 + 2)``.
    :raises ValueError: For date arithmetic with operands that DuckDB rejects, e.g. ``DATE + DATE``, ``'2024-01-02' +
        o.order_date`` or ``'abc' - o.order_date``.
    """
    kinds: tuple[str, str] = (
        _date_operand_kind(expression.this, relations),
        _date_operand_kind(expression.expression, relations),
    )
    if "date" not in kinds and "interval" not in kinds:
        return
    # DuckDB casts the string literal of '…' - o.order_date to a DATE and fails if it is none:
    if (operator, *kinds) == ("-", "string literal", "date"):
        _date(_unwrap(expression.this).this)
    # an operand of unknown type, e.g. (1 + 2), may make it valid, so only known operands are invalid:
    if (operator, *kinds) in _DATE_ARITHMETIC or "other" in kinds:
        hint: str = (
            "dates are not computed yet"
            if expression.find(exp.Column) is not None
            else "write the resulting date"
        )
        raise UnsupportedSQLError("date arithmetic", f"{_sql(expression)}: {hint}")
    raise ValueError(
        f"DuckDB has no {operator} of {_with_article(kinds[0])} and {_with_article(kinds[1])}: "
        f"{_sql(expression)}"
    )


def _date_operand_kind(operand: exp.Expr, relations: _Relations | None) -> str:
    """The kind of an operand of ``+`` or ``-`` that decides whether DuckDB accepts it in date arithmetic.

    :param operand: The operand.
    :param relations: The relations of the query, for the types of columns; None for arithmetic on constants.
    :return: ``date`` for a date literal or DATE column, ``interval`` for an interval, ``string literal`` for a
        string literal, which DuckDB may cast to a DATE or an INTERVAL, ``string`` for a VARCHAR column, which it does
        not cast, ``integer`` or ``number`` for a literal or column of that kind (an INT column is an integer, a
        DECIMAL column a number), the kind of the argument for ``min`` and ``max`` (but ``string`` for a string
        literal: ``min('2024-01-01')`` is a VARCHAR, which DuckDB does not cast), ``number`` for ``count``, ``sum``
        and ``avg`` and for ``extract`` (a BIGINT), the kind of its results for a CASE and its arguments for a
        COALESCE (see :func:`_results_kind`), the kind of its first argument for NULLIF (but ``string`` for a string
        literal), the kind of its column for a column of a derived table (see :func:`_value_operand_kind`), ``date`` or
        ``string`` for a scalar subquery of that kind, else ``other``.
    """
    operand = _unwrap(operand)
    if _is_date_literal(operand):
        return "date"
    if isinstance(operand, exp.Interval):
        return "interval"
    if isinstance(operand, exp.Literal):
        value: _ConstantValue = _literal(operand)
        if isinstance(value, str):
            return "string literal"
        return "integer" if isinstance(value, int) else "number"
    # min and max have the type of their argument; count is a BIGINT, sum a HUGEINT, DECIMAL or DOUBLE and avg a
    # DOUBLE, none of which DuckDB adds to or subtracts from a date:
    if type(operand) in (exp.Min, exp.Max) and isinstance(operand.this, exp.Expr):
        kind: str = _date_operand_kind(operand.this, relations)
        return "string" if kind == "string literal" else kind
    if type(operand) in _AGGREGATES or isinstance(
        operand, (exp.Extract, exp.Length, exp.StrPosition)
    ):
        return "number"
    if type(operand) in _STRING_FUNCTION_ARGUMENTS:
        return "string"
    # a CASE has the kind of its results, found without translating it, so a nesting of CASEs takes linear time;
    # COALESCE has the kind of the CASE of its arguments, NULLIF that of its first argument:
    if isinstance(operand, exp.Case) and relations is not None:
        return _case_kind(operand, relations)
    if isinstance(operand, exp.Coalesce) and relations is not None:
        return _results_kind([operand.this, *operand.expressions], relations)
    if isinstance(operand, exp.Nullif):
        kind = _date_operand_kind(operand.this, relations)
        return "string" if kind == "string literal" else kind
    # a subquery's value is a number of a type that is not known here, a date or a string:
    if isinstance(operand, exp.Placeholder) and relations is not None:
        kind = relations.subquery_kinds[int(operand.this) - 1]
        return kind if kind in ("date", "string") else "other"
    if isinstance(operand, exp.Column) and relations is not None:
        return _column_operand_kind(_column(operand, relations), relations)
    return "other"


def _case_kind(case: exp.Case, relations: _Relations) -> str:
    """The kind of a CASE in date arithmetic, from the kinds of its results, see :func:`_date_operand_kind`.

    :param case: The CASE.
    :param relations: The relations of the query.
    :return: The kind of its results, see :func:`_results_kind`.
    """
    results: list[exp.Expr] = [
        branch.args["true"] for branch in case.args.get("ifs") or []
    ]
    default: exp.Expr | None = case.args.get("default")
    results += [] if default is None else [default]
    return _results_kind(results, relations)


def _results_kind(results: list[exp.Expr], relations: _Relations) -> str:
    """The kind in date arithmetic of the results of a CASE or the arguments of a COALESCE, which get one type.

    :param results: The results, as written.
    :param relations: The relations of the query.
    :return: ``integer`` if all results are integers, ``number`` if all are numbers, ``date``, ``interval`` or
        ``string`` if one result is of that kind and the others are string literals (as DuckDB casts them) or of the
        same kind, ``string`` for string literals only (a CASE of literals is a VARCHAR), else ``other``, also for
        NULL results only.
    """
    # NULL fits every kind:
    kinds: set[str] = {
        _date_operand_kind(result, relations)
        for result in results
        if not isinstance(_unwrap(result), exp.Null)
    }
    # a CASE of NULLs only has DuckDB's type NULL, which date arithmetic does not translate:
    if not kinds:
        return "other"
    if kinds == {"integer"}:
        return "integer"
    if kinds <= {"integer", "number"}:
        return "number"
    others: set[str] = kinds - {"string literal"}
    if not others:
        return "string"
    if len(others) == 1 and next(iter(others)) in ("date", "interval", "string"):
        return next(iter(others))
    return "other"


def _column_operand_kind(column: QualifiedColumn, relations: _Relations) -> str:
    """The kind of a column as an operand of date arithmetic, see :func:`_date_operand_kind`.

    :param column: The column.
    :param relations: The relations of the query.
    :return: ``integer`` for an INT column, ``number`` for a DECIMAL, ``date`` for a DATE, ``string`` for a VARCHAR
        column of a table; for a column of a derived table the kind of the value it shows, see
        :func:`_value_operand_kind`.
    """
    schema: TableSchema | _DerivedSchema = relations.schemas[column.relation]
    if isinstance(schema, _DerivedSchema):
        return schema.column(column.column).operand_kind
    return {
        TypeKind.INT: "integer",
        TypeKind.DECIMAL: "number",
        TypeKind.DATE: "date",
        TypeKind.VARCHAR: "string",
    }[schema.column(column.column).type.kind]


def _value_operand_kind(value: Value, relations: _Relations) -> str:
    """The kind of a translated value as an operand of date arithmetic, for a column of a derived table that shows it.

    :param value: An output of the query of a derived table.
    :param relations: The relations of that query.
    :return: For a column its kind; for a constant ``integer`` (an int, DuckDB's INTEGER), ``number`` (a DECIMAL or
        DOUBLE), ``date`` or ``string`` (a VARCHAR column now, which DuckDB does not cast); ``number`` for
        ``extract`` (a BIGINT), ``count``, ``sum`` and ``avg``, the kind of the argument for ``min`` and ``max``; else,
        for arithmetic, whose DuckDB type may be INTEGER, ``other``.
    """
    if isinstance(value, QualifiedColumn):
        return _column_operand_kind(value, relations)
    if isinstance(value, Constant):
        if isinstance(value.value, str):
            return "string"
        if isinstance(value.value, datetime.date):
            return "date"
        return "integer" if isinstance(value.value, int) else "number"
    if isinstance(value, AggregateCall):
        if value.function in ("min", "max") and value.argument is not None:
            return _value_operand_kind(value.argument, relations)
        return "number"
    if isinstance(value, (ExtractYear, *_STRING_INTEGERS)):
        return "number"
    if isinstance(value, _STRING_VALUES):
        return "string"
    return "other"


def _output_type(value: Value, relations: _Relations) -> ColumnType | None:
    """The type of an output of the query of a derived table, for the column of the derived table that shows it.

    :param value: The output's value.
    :param relations: The relations of the query.
    :return: The type of a column; INT, VARCHAR or DATE for a constant of that kind; INT for ``extract`` and
        ``count`` (BIGINT, which INT is); the type of the argument for ``min`` and ``max``; for a CASE the type of its
        results but NULL if they all have one; None for any other value, NULL included, a number whose DuckDB type
        the catalog cannot name (a DECIMAL constant or arithmetic of any precision, a DOUBLE, ``sum`` and ``avg``).
    """
    if isinstance(value, QualifiedColumn):
        return _column_type(value, relations)
    if isinstance(value, ScalarSubquery):
        return relations.subquery_types[value.number - 1]
    if isinstance(value, Constant):
        if isinstance(value.value, str):
            return VARCHAR
        if isinstance(value.value, datetime.date):
            return DATE
        return INT if isinstance(value.value, int) else None
    if isinstance(value, (ExtractYear, *_STRING_INTEGERS)):
        return INT
    if isinstance(value, _STRING_VALUES):
        return VARCHAR
    if isinstance(value, AggregateCall):
        if value.function == "count":
            return INT
        if value.function in ("min", "max") and value.argument is not None:
            return _output_type(value.argument, relations)
    if isinstance(value, Case):
        types: set[ColumnType | None] = {
            _output_type(result, relations)
            for result in value.results()
            if _kind(result, relations) != "null"
        }
        return types.pop() if len(types) == 1 else None
    return None


def _typed_result(case: Case, relations: _Relations) -> Value:
    """The result of a CASE that decides its kind and type: the first that is not of the kind null.

    :param case: The CASE, whose results the translation has given one type.
    :param relations: The relations of the query, for the kinds of the results.
    :return: The first result whose kind is not null (see :func:`_kind`); the first result if all are of that kind.
    """
    return next(
        (result for result in case.results() if _kind(result, relations) != "null"),
        case.results()[0],
    )


def _literal(literal: exp.Literal) -> _ConstantValue:
    """The value of a string or number literal, with the type DuckDB gives it.

    :param literal: The literal, e.g. ``'SPAIN'``, ``10``, ``0.05`` or ``1e2``.
    :return: The string; for a number a ``float`` (DOUBLE) if it has an exponent, more than 38 digits (leading zeros
        count, as in DuckDB) or is an integer beyond HUGEINT, an infinity if it is too large for a ``float``
        (``1e400``, as in DuckDB); else a ``Decimal`` if it has a point, an ``int`` if not.
    """
    text: str = literal.this
    if literal.is_string:
        return text
    is_double: bool
    if "e" in text.lower():
        is_double = True
    elif "." in text:
        is_double = sum(character.isdigit() for character in text) > DECIMAL_DIGITS
    else:
        # the length first, as Python refuses to convert a text of more than 4300 digits to an int:
        significant: str = text.lstrip("0")
        is_double = len(significant) > len(str(_LARGEST_INTEGER)) or (
            int(significant or "0") > _LARGEST_INTEGER
        )
    if is_double:
        return float(text)
    if "." in text:
        return Decimal(text)
    return int(text.lstrip("0") or "0")


def _number(expression: exp.Expr) -> Number:
    """The value of an operand of arithmetic, which must be a number.

    :param expression: The operand.
    :return: The number.
    :raises UnsupportedSQLError: For a column.
    :raises ValueError: For a string or a date.
    """
    if isinstance(_unwrap(expression), exp.Column):
        raise UnsupportedSQLError(
            f"arithmetic over the column {_sql(_unwrap(expression))}",
            "a comparison compares columns and constants",
        )
    value: _ConstantValue = _constant(expression)
    if isinstance(value, (str, datetime.date)):
        raise ValueError(f"arithmetic needs numbers, not {Constant(value)}")
    return value


def _comparison(
    comparison: Callable[[Value, Value], Predicate],
    left: Value,
    right: Value,
    relations: _Relations,
) -> Predicate:
    """Builds a comparison after checking that its two sides can be compared.

    :param comparison: The predicate class, e.g. ``Eq``.
    :param left: The left side.
    :param right: The right side.
    :param relations: The relations of the query, for the types of columns.
    :return: The comparison.
    :raises ValueError: If the sides have different kinds, e.g. a DATE column and a string; NULL fits every kind.
    """
    kinds: set[str] = {_kind(left, relations), _kind(right, relations)}
    # NULL can be compared with every kind; the comparison is UNKNOWN:
    if len(kinds - {"null"}) > 1:
        raise ValueError(_type_mismatch(left, right, relations))
    return comparison(left, right)


def _column_type(column: QualifiedColumn, relations: _Relations) -> ColumnType | None:
    """The type of a column in the schema of its relation.

    :param column: The column.
    :param relations: The relations of the query.
    :return: The type, e.g. ``DECIMAL(15,2)``; None for a column of a derived table that shows a number whose type
        the catalog cannot name, see :func:`_output_type`.
    """
    return relations.schemas[column.relation].column(column.column).type


def _type_name(column: QualifiedColumn, relations: _Relations) -> str:
    """The name of the type of a column, for messages.

    :param column: The column.
    :param relations: The relations of the query.
    :return: E.g. ``DECIMAL(15,2)``; ``number`` for a number whose type the catalog cannot name.
    """
    column_type: ColumnType | None = _column_type(column, relations)
    return "number" if column_type is None else str(column_type)


def _kind(value: Value, relations: _Relations) -> str:
    """The kind of a value for comparisons and arithmetic: ``number`` (INT, DECIMAL), ``string``, ``date``, or ``null``
    for NULL and a CASE whose results are all NULL, which fits every kind.

    Numbers of all types can be compared with each other, so a ``float`` constant fits an INT and a DECIMAL column.
    Arithmetic, which the translation builds only over numbers, is a number; so are ``extract``, ``count``, ``sum``
    and ``avg``, while ``min`` and ``max`` have the kind of their argument, and a scalar subquery the kind of its
    output. A column of a derived table whose type the catalog cannot name is a number.

    :param value: The column, constant, aggregate, scalar subquery or arithmetic.
    :param relations: The relations of the query, for the types of columns and the kinds of the subqueries.
    :return: The kind.
    """
    if isinstance(value, AggregateCall):
        if value.function in ("min", "max") and value.argument is not None:
            return _kind(value.argument, relations)
        return "number"
    if isinstance(value, Case):
        # the translation has given every result but NULL the same kind, so the first other kind is the CASE's:
        kinds: Iterator[str] = (_kind(result, relations) for result in value.results())
        return next((kind for kind in kinds if kind != "null"), "null")
    if isinstance(value, Null):
        return "null"
    if isinstance(value, ScalarSubquery):
        return relations.subquery_kinds[value.number - 1]
    if isinstance(value, _STRING_VALUES):
        return "string"
    if isinstance(value, QualifiedColumn):
        column_type: ColumnType | None = _column_type(value, relations)
        if column_type is None:
            return "number"
        return {
            TypeKind.INT: "number",
            TypeKind.DECIMAL: "number",
            TypeKind.DATE: "date",
            TypeKind.VARCHAR: "string",
        }[column_type.kind]
    if not isinstance(value, Constant):
        return "number"
    if isinstance(value.value, (int, Decimal, float)):
        return "number"
    return "date" if isinstance(value.value, datetime.date) else "string"


def _with_article(word: str) -> str:
    """A word with its indefinite article, for messages.

    :param word: The word, e.g. ``INT`` or ``DATE``.
    :return: E.g. ``an INT`` or ``a DATE``.
    """
    return f"an {word}" if word[0].lower() in "aeiou" else f"a {word}"


def _type_mismatch(
    left: Value,
    right: Value,
    relations: _Relations,
) -> str:
    """The message for two sides of a comparison that cannot be compared.

    :param left: The left side.
    :param right: The right side.
    :param relations: The relations of the query, for the types of columns.
    :return: E.g. ``o.date is a DATE, the literal '2024-03-15' is a string: write DATE '2024-03-15'``.
    """
    descriptions: list[str] = []
    for side in (left, right):
        if isinstance(side, QualifiedColumn):
            descriptions.append(
                f"{side} is {_with_article(_type_name(side, relations))}"
            )
        elif not isinstance(side, Constant):
            descriptions.append(f"{side} is {_with_article(_kind(side, relations))}")
        else:
            descriptions.append(
                f"the literal {side} is {_with_article(_kind(side, relations))}"
            )
    message: str = ", ".join(descriptions)
    kinds: set[str] = {_kind(side, relations) for side in (left, right)}
    # a string compared with a date is most likely a date written without DATE:
    strings: list[Constant] = [
        side
        for side in (left, right)
        if isinstance(side, Constant) and isinstance(side.value, str)
    ]
    if kinds == {"date", "string"} and strings:
        return f"{message}: write DATE {strings[0]}"
    return f"{message}: they cannot be compared"


# OR factoring, repetitions and sorting into the graph:


def _column_pair(
    predicate: Predicate, relations: _Relations
) -> tuple[QualifiedColumn, QualifiedColumn] | None:
    """The two columns of an equality of two columns, in node order (then by column name within one node).

    :param predicate: The predicate.
    :param relations: The relations of the query, for the node order.
    :return: ``(a.x, b.y)`` for both ``a.x = b.y`` and ``b.y = a.x``; None for any other predicate.
    """
    if not (
        isinstance(predicate, Eq)
        and isinstance(predicate.left, QualifiedColumn)
        and isinstance(predicate.right, QualifiedColumn)
    ):
        return None
    first, second = sorted(
        (predicate.left, predicate.right),
        key=lambda column: (relations.position(column.relation), column.column),
    )
    return first, second


def _refuse_null_join_key(
    pair: tuple[QualifiedColumn, QualifiedColumn], relations: _Relations
) -> None:
    """Refuses a column pair of a join edge that reads a column of a derived table that may be NULL.

    The hash join matches ``None`` with ``None``, while NULL equals nothing in DuckDB, not even NULL.

    :param pair: The two columns of the equality.
    :param relations: The relations of the query.
    :raises UnsupportedSQLError: If a column of the pair may be NULL, see :func:`_null_columns`.
    """
    null_columns: frozenset[QualifiedColumn] = _null_columns(relations)
    for column in pair:
        if column in null_columns:
            raise UnsupportedSQLError(
                f"the join key {pair[0]} = {pair[1]} over the column {column} of a derived table that may be NULL",
                "the hash join would match NULL with NULL, which DuckDB does not",
            )


def _refuse_inexact_join_key(
    pair: tuple[QualifiedColumn, QualifiedColumn], relations: _Relations
) -> None:
    """Refuses a join key whose values may be a ``float`` on one side and a ``Decimal`` on the other.

    A column of a derived table that shows a computed number (see :func:`_output_type`) may hold ``float`` values
    (DuckDB's DOUBLE, e.g. of ``avg``). DuckDB compares a DOUBLE with a DECIMAL as two DOUBLEs, so ``10.1`` and
    ``10.10`` are equal; the hash table of a join compares them exactly, where they differ.

    :param pair: The two columns of an equality between two relations.
    :param relations: The relations of the query.
    :raises UnsupportedSQLError: If one column is such a computed number and the other a DECIMAL or another computed
        number.
    """
    types: list[ColumnType | None] = [
        _column_type(column, relations) for column in pair
    ]
    if None in types and all(
        column_type is None or column_type.kind == TypeKind.DECIMAL
        for column_type in types
    ):
        raise UnsupportedSQLError(
            f"the join of {pair[0]} and {pair[1]}, which may be a DOUBLE and a DECIMAL",
            "a join key may be a computed number of a derived table only if the other side is an integer",
        )


def _canonical(predicate: Predicate, relations: _Relations) -> Predicate:
    """The form of a predicate that is used to find repetitions: an equality of two columns has them in node order.

    :param predicate: The predicate.
    :param relations: The relations of the query, for the node order.
    :return: ``a.x = b.y`` for both ``a.x = b.y`` and ``b.y = a.x``; any other predicate as it is.
    """
    pair: tuple[QualifiedColumn, QualifiedColumn] | None = _column_pair(
        predicate, relations
    )
    return predicate if pair is None else Eq(pair[0], pair[1])


def _without_repetitions(
    predicates: list[Predicate], relations: _Relations
) -> list[Predicate]:
    """The predicates without repetitions, keeping the first of equal ones (see :func:`_canonical`).

    :param predicates: The predicates.
    :param relations: The relations of the query.
    :return: The predicates in order, each once.
    """
    seen: set[Predicate] = set()
    result: list[Predicate] = []
    for predicate in predicates:
        canonical: Predicate = _canonical(predicate, relations)
        if canonical not in seen:
            seen.add(canonical)
            result.append(predicate)
    return result


def _conjuncts_of(predicate: Predicate) -> list[Predicate]:
    """The parts of an AND, flattened; any other predicate as its only conjunct.

    :param predicate: The predicate.
    :return: The conjuncts.
    """
    if isinstance(predicate, And):
        return [
            conjunct for part in predicate.parts for conjunct in _conjuncts_of(part)
        ]
    return [predicate]


def _factor(disjunction: Or, relations: _Relations) -> list[Predicate]:
    """Pulls the conjuncts that occur in every branch out of an OR: ``(A AND B) OR (A AND C)`` gives A, ``B OR C``.

    If a branch keeps no conjunct, the OR is true whenever the common conjuncts are (``A OR (A AND B)`` gives A).

    :param disjunction: The OR, with its nested ORs already flattened by the translation.
    :param relations: The relations of the query.
    :return: The common conjuncts followed by the rest of the OR; the OR alone if there is no common conjunct.
    """
    branches: list[list[Predicate]] = [
        _without_repetitions(_conjuncts_of(branch), relations)
        for branch in disjunction.parts
    ]
    keys: list[set[Predicate]] = [
        {_canonical(conjunct, relations) for conjunct in branch} for branch in branches
    ]
    common: list[Predicate] = [
        conjunct
        for conjunct in branches[0]
        if all(_canonical(conjunct, relations) in key for key in keys[1:])
    ]
    if not common:
        return [disjunction]
    common_keys: set[Predicate] = {_canonical(c, relations) for c in common}
    rests: list[list[Predicate]] = [
        [c for c in branch if _canonical(c, relations) not in common_keys]
        for branch in branches
    ]
    if any(not rest for rest in rests):
        return common
    return common + [Or(*[rest[0] if len(rest) == 1 else And(*rest) for rest in rests])]


def _exists_parts(
    exists: _Exists, relations: _Relations
) -> tuple[JoinEdge, list[Predicate]]:
    """Unnests a conjunct ``EXISTS (…)`` or ``NOT EXISTS (…)`` of WHERE into a semi or anti edge.

    The condition of the subquery correlates its table with exactly one table of the query, the left end of the edge;
    its conjuncts are sorted as those of the ON of a SEMI or ANTI JOIN, see :func:`_semi_join_parts`.

    :param exists: The conjunct, with its qualified subquery.
    :param relations: The relations of the query.
    :return: The semi or anti edge from the table of the query to the table of the subquery, and the conjuncts that read
        only the table of the subquery.
    :raises ValueError: For an aggregate in the SELECT list of the subquery that reads columns of the query only, which
        DuckDB takes as an aggregate of the query's WHERE.
    :raises UnsupportedSQLError: For any other aggregate in the SELECT list of the subquery; for a condition that reads
        no table of the query or several; or as :func:`_semi_join_parts`.
    """
    joined: RelationName = relations.names[exists.table.alias_or_name]
    _check_exists_aggregates(exists)
    where: exp.Expr | None = exists.select.args.get("where")
    conjuncts: list[Predicate] = (
        [] if where is None else _conjuncts_of_where(where.this, relations)
    )
    # the tables of the query that the condition reads besides the table of the subquery:
    outer: list[RelationName] = sorted(
        frozenset[RelationName]().union(*map(relations_of, conjuncts)) - {joined},
        key=relations.position,
    )
    exists_words: str = "EXISTS" if exists.kind == "semi" else "NOT EXISTS"
    if not outer:
        raise UnsupportedSQLError(
            f"an uncorrelated {exists_words}",
            f"its WHERE needs an equality of a column of {joined} and a column of the query",
        )
    if len(outer) > 1:
        raise UnsupportedSQLError(
            f"{exists.words} correlated with several tables",
            f"its WHERE reads {', '.join(outer)} besides {joined}; it may read one table of the query",
        )
    return _semi_join_parts(
        exists.kind, exists.words, outer[0], joined, conjuncts, relations
    )


def _check_exists_aggregates(exists: _Exists) -> None:
    """Rejects or refuses an aggregate in the SELECT list of the subquery of EXISTS.

    :param exists: The conjunct, with its qualified subquery.
    :raises ValueError: For an aggregate that reads columns of the query only, e.g. ``max(o.total)``, which DuckDB
        computes over the query's rows, in its WHERE.
    :raises UnsupportedSQLError: For any other aggregate, e.g. ``count(*)``, which makes the subquery give one row.
    """
    inner: str = exists.table.alias_or_name
    aggregates: list[exp.Expr] = [
        aggregate
        for expression in exists.select.expressions
        for aggregate in expression.find_all(exp.AggFunc)
    ]
    for aggregate in aggregates:
        tables: set[str] = {column.table for column in aggregate.find_all(exp.Column)}
        if tables and inner not in tables:
            raise ValueError(f"WHERE cannot contain aggregates: {_sql(aggregate)}")
    if aggregates:
        raise UnsupportedSQLError(
            f"an aggregate in {exists.words}",
            f"{_sql(aggregates[0])}: unnesting a subquery with aggregates is a later step",
        )


def _semi_join_parts(
    kind: JoinKind,
    words: str,
    outer: RelationName,
    joined: RelationName,
    conjuncts: list[Predicate],
    relations: _Relations,
) -> tuple[JoinEdge, list[Predicate]]:
    """Sorts the conjuncts of the ON of a SEMI or ANTI JOIN, or of the WHERE of EXISTS, into the column pairs and the
    residuals of its edge and the filters of its joined table.

    A conjunct that reads only the joined table is a filter of it; an equality of a column of each table a column pair;
    any other conjunct a residual, also one that reads only the table on the left: in an anti join, such a conjunct
    keeps every row of the table on the left for which it is false, so it is no filter.

    :param kind: ``"semi"`` or ``"anti"``.
    :param words: The SQL words of the join with an article, for a message, e.g. ``a SEMI JOIN`` or ``an EXISTS``.
    :param outer: The relation on the left, whose rows the join keeps.
    :param joined: The joined relation.
    :param conjuncts: The conjuncts, without repetitions, each reading only ``outer`` and ``joined``.
    :param relations: The relations of the query.
    :return: The semi or anti edge from ``outer`` to ``joined``, and the conjuncts that read only ``joined``.
    :raises UnsupportedSQLError: For a conjunct that reads no column, for an equality of a column of each table that is
        no exact hash key (see :func:`_refuse_inexact_join_key`) or reads a column of a derived table that may be
        NULL, or if no conjunct is an equality of a column of each table, which the join needs as its hash key.
    """
    pairs: list[tuple[QualifiedColumn, QualifiedColumn]] = []
    residuals: list[Predicate] = []
    filters: list[Predicate] = []
    for conjunct in conjuncts:
        read: frozenset[RelationName] = relations_of(conjunct)
        pair: tuple[QualifiedColumn, QualifiedColumn] | None = _column_pair(
            conjunct, relations
        )
        if read == {joined}:
            filters.append(conjunct)
        elif not read:
            raise UnsupportedSQLError(f"the condition {conjunct} without a column")
        elif pair is not None and read == {outer, joined}:
            # outer comes before joined in the nodes, so the pair is (column of outer, column of joined):
            _refuse_inexact_join_key(pair, relations)
            _refuse_null_join_key(pair, relations)
            pairs.append(pair)
        else:
            residuals.append(conjunct)
    if not pairs:
        raise UnsupportedSQLError(
            f"{words} without an equality of a column of each table",
            "the join needs one as its hash key",
        )
    return JoinEdge(outer, joined, tuple(pairs), kind, tuple(residuals)), filters


def _refuse_post_join_filters_as_joins(
    post_join_filters: list[Predicate],
    edges: list[JoinEdge],
    join_predicates: list[JoinPredicate],
    relations: _Relations,
) -> None:
    """Refuses a condition of WHERE over a nullable table that would be the only join between relations.

    E.g. in ``FROM c LEFT JOIN o ON c.id = o.customer_id, nation n WHERE n.id = o.id`` only the condition links ``n``
    to the others. A post-join filter joins nothing, so the plan would need a cross product; DuckDB turns the LEFT
    JOIN into an inner join, as the condition is never TRUE on a row padded with NULL.

    :param post_join_filters: The conditions of WHERE over a nullable table.
    :param edges: All edges of the query: outer, inner, semi and anti.
    :param join_predicates: The join predicates.
    :param relations: The relations of the query.
    :raises UnsupportedSQLError: If a condition reads relations that the edges and join predicates do not connect.
    """
    # the connected parts of the relations, each named by one of its relations (union-find):
    part: dict[RelationName, RelationName] = {name: name for name in relations.schemas}

    def find(name: RelationName) -> RelationName:
        """The relation that names the part of a relation.

        :param name: The relation.
        :return: The name of its part.
        """
        while part[name] != name:
            name = part[name]
        return name

    for join in (*edges, *join_predicates):
        part[find(join.left)] = find(join.right)
    for condition in post_join_filters:
        if len({find(name) for name in relations_of(condition)}) > 1:
            raise UnsupportedSQLError(
                f"the condition {condition} of WHERE, which reads a nullable table of an outer join and alone "
                "joins its relations",
                "a post-join filter joins nothing; DuckDB joins by it, by an inner join where the condition is "
                "never TRUE on a row padded with NULL",
            )


def _build_graph(
    conjuncts: list[Predicate],
    outputs: list[OutputColumn],
    relations: _Relations,
    group_by: list[QualifiedColumn],
    having: list[Predicate],
    order_by: list[SortKey],
    limit: int | None,
    subqueries: list[QueryGraph],
    outer_edges: list[JoinEdge],
    on_filters: dict[RelationName, list[Predicate]],
    semi_edges: list[JoinEdge],
    distinct: bool,
) -> QueryGraph:
    """Sorts the conjuncts of WHERE by the relations they read and builds the graph.

    A nullable table of an outer join, among any others: a post-join filter, which DuckDB applies after the joins,
    where the columns of that table may be NULL; otherwise one relation: a filter of its node; two relations and an
    equality of two columns: a column pair of the edge of the two; two relations otherwise: a join predicate. The outer
    edges come first, and the filters of ON are filters of the nullable table of their LEFT or RIGHT JOIN.

    :param conjuncts: The conjuncts of the condition, without repetitions, and those of ON that read only the joined
        table of a SEMI or ANTI JOIN.
    :param outputs: The output columns.
    :param relations: The relations of the query.
    :param group_by: The group keys.
    :param having: The conjuncts of HAVING.
    :param order_by: The sort keys.
    :param limit: The number of rows of LIMIT, or None.
    :param subqueries: The graphs of the scalar subqueries.
    :param outer_edges: The outer edges of the LEFT, RIGHT and FULL JOINs.
    :param on_filters: The filters of ON of every nullable table of a LEFT or RIGHT JOIN.
    :param semi_edges: The edges of the SEMI and ANTI JOINs, in the order of FROM; they follow the inner edges.
    :param distinct: Whether the query is a ``SELECT DISTINCT``.
    :return: The query graph.
    :raises UnsupportedSQLError: For a conjunct that reads no column, or three or more relations and no nullable table
        of an outer join, or a conjunct over a nullable table that alone would join relations, see
        :func:`_refuse_post_join_filters_as_joins`.
    :raises ValueError: If the query groups its rows and a column outside an aggregate is no group key.
    """
    filters: dict[RelationName, list[Predicate]] = {
        name: list(on_filters.get(name, [])) for name in relations.schemas
    }
    nullable: set[RelationName] = set().union(
        *(edge.nullable_ends for edge in outer_edges)
    )
    edges: dict[
        tuple[RelationName, RelationName],
        list[tuple[QualifiedColumn, QualifiedColumn]],
    ] = {}
    join_predicates: list[JoinPredicate] = []
    post_join_filters: list[Predicate] = []
    for conjunct in conjuncts:
        names: list[RelationName] = sorted(
            relations_of(conjunct), key=relations.position
        )
        if nullable.intersection(names):
            post_join_filters.append(conjunct)
            continue
        if len(names) == 0:
            raise UnsupportedSQLError(f"the condition {conjunct} without a column")
        if len(names) >= 3:
            raise UnsupportedSQLError(
                f"the condition {conjunct} over {len(names)} relations",
                "a predicate over three or more relations needs a hypergraph enumerator such as DPhyp",
            )
        if len(names) == 1:
            filters[names[0]].append(conjunct)
            continue
        pair: tuple[QualifiedColumn, QualifiedColumn] | None = _column_pair(
            conjunct, relations
        )
        if pair is not None:
            _refuse_inexact_join_key(pair, relations)
            _refuse_null_join_key(pair, relations)
            edges.setdefault((names[0], names[1]), []).append(pair)
        else:
            join_predicates.append(JoinPredicate(names[0], names[1], conjunct))

    # the outer edges in the order of FROM, then the edges in the order in which WHERE first joins their pair:
    edge_list: list[JoinEdge] = (
        outer_edges
        + [
            JoinEdge(left, right, tuple(pairs))
            for (left, right), pairs in edges.items()
        ]
        + semi_edges
    )
    _refuse_post_join_filters_as_joins(
        post_join_filters, edge_list, join_predicates, relations
    )
    nodes: list[Node] = []
    for alias, name in relations.names.items():
        schema: TableSchema | _DerivedSchema = relations.schemas[name]
        if isinstance(schema, _DerivedSchema):
            nodes.append(
                DerivedTableNode(
                    name,
                    alias,
                    schema.query,
                    tuple(column.name for column in schema.columns),
                    tuple(filters[name]),
                )
            )
        else:
            nodes.append(RelationNode(name, alias, schema, tuple(filters[name])))
    return QueryGraph.of_query(
        tuple(nodes),
        tuple(edge_list),
        tuple(join_predicates),
        tuple(outputs),
        group_by=tuple(group_by),
        having=tuple(having),
        order_by=tuple(order_by),
        limit=limit,
        subqueries=tuple(subqueries),
        distinct=distinct,
        post_join_filters=tuple(post_join_filters),
    )
