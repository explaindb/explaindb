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
"""From SQL text to a query graph, for select-project-join queries: ``SELECT columns FROM tables WHERE condition``.

sqlglot parses the text, lower-cases the identifiers (as DuckDB does) and resolves every column to its table; the
translation into a :class:`QueryGraph` is done here. Every sqlglot node type that is not listed here is refused, so
SQL that cannot be translated yet never slips through silently.

Arithmetic on constants is folded with DuckDB's types, so a folded constant equals what DuckDB computes: ``+ - *`` of
integers give an ``int``, with a number that has a point a ``Decimal``; ``/`` and any number written with an exponent
(``1e2``) give a ``float``, as DuckDB's DOUBLE.
"""

from __future__ import annotations

import datetime
import decimal
import math
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Callable, cast

import sqlglot
from sqlglot import exp
from sqlglot.errors import OptimizeError, SqlglotError
from sqlglot.optimizer.normalize_identifiers import normalize_identifiers
from sqlglot.optimizer.qualify import qualify

from system.catalog import catalog
from system.catalog.schema import CATALOG_NAMESPACE, TableSchema, check_name
from system.catalog.schema_checking_store import SchemaCheckingStore
from system.catalog.types import TypeKind
from system.query_optimization.query_graph import (
    JoinEdge,
    JoinPredicate,
    OutputColumn,
    QueryGraph,
    RelationName,
    RelationNames,
    RelationNode,
    relations_of,
)
from system.query_processing.expressions import (
    And,
    Constant,
    Eq,
    Gt,
    Gte,
    Like,
    Lt,
    Lte,
    Ne,
    Not,
    Or,
    Predicate,
    QualifiedColumn,
    Value,
)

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
    exp.Select: frozenset({"expressions", "from_", "joins", "where"}),
    exp.From: frozenset({"this"}),
    exp.Join: frozenset({"this"}),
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

# the most digits of a DECIMAL in DuckDB; a literal with more digits is a DOUBLE:
_DECIMAL_DIGITS: int = 38

# the largest integer literal of DuckDB (HUGEINT); a larger one is a DOUBLE:
_LARGEST_INTEGER: int = 2**127 - 1

# the decimal arithmetic of constant folding: 38 digits (DuckDB's widest DECIMAL), independent of the context of the
# caller. DuckDB never rounds a DECIMAL result but fails, so a result that needs more digits raises a signal
# (Rounded) instead of being rounded, as does a NaN or an infinity:
_FOLDING_CONTEXT: decimal.Context = decimal.Context(
    prec=_DECIMAL_DIGITS,
    rounding=decimal.ROUND_HALF_EVEN,
    traps=[decimal.InvalidOperation, decimal.Overflow, decimal.Rounded],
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
    }
)

# a date literal as DuckDB writes it; DuckDB's CAST accepts a few more forms (e.g. 2024-1-5), which are refused here:
_DATE_PATTERN: re.Pattern[str] = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")

#: a number of SQL: INTEGER, DECIMAL or DOUBLE:
type _Number = int | Decimal | float

#: the value of a constant of SQL:
type _ConstantValue = int | Decimal | float | str | datetime.date


class UnsupportedSQLError(ValueError):
    """Valid SQL that cannot be translated into a query graph yet, e.g. a query with GROUP BY."""

    def __init__(self, construct: str, detail: str = ""):
        """Create the error for an SQL construct.

        :param construct: The construct, e.g. ``"GROUP BY"``.
        :param detail: Further explanation, appended to the message.
        """
        message: str = (
            f"{construct} is not supported: only SELECT columns FROM tables WHERE condition is translated"
        )
        super().__init__(f"{message}; {detail}" if detail else message)
        #: the construct that is not supported, e.g. ``"GROUP BY"``:
        self.construct: str = construct


@dataclass(frozen=True)
class _Relations:
    """The relations of a query: the name of every SQL alias and the schema of every name."""

    #: the graph-wide name of every alias of the FROM clause:
    names: dict[str, RelationName]
    #: the schema of every relation name, in the order of the FROM clause:
    schemas: dict[RelationName, TableSchema]

    def position(self, name: RelationName) -> int:
        """The position of a relation in the FROM clause, which is its position in the nodes of the graph.

        :param name: The name of the relation.
        :return: The position.
        """
        return list(self.schemas).index(name)


def sql_to_query_graph(
    sql: str, store: SchemaCheckingStore, TA_id: int | None, namespace: str
) -> QueryGraph:
    """Translates a select-project-join query into its query graph.

    The query is ``SELECT columns FROM t1 a, t2 b, … WHERE condition``. Every conjunct of the condition that reads one
    relation becomes a filter of its node, an equality of columns of two relations a join edge, any other conjunct
    over two relations a join predicate. ``BETWEEN`` becomes two comparisons, ``IN (list)`` an OR of equalities, and
    arithmetic on numbers is folded into a constant with DuckDB's types. Conjuncts common to all branches of an OR are pulled out of it.

    :param sql: The query, in DuckDB's dialect.
    :param store: The store whose catalog has the tables.
    :param TA_id: The transaction the tables are looked up in; None reads in a transaction of its own, which needs
        a store with autocommit.
    :param namespace: The namespace of a table that is written without one, e.g. ``tpch``.
    :return: The query graph.
    :raises UnsupportedSQLError: If the query is valid SQL that cannot be translated yet; ``construct`` names it.
    :raises ValueError: If the SQL is invalid: a parse error, no or several statements, an unknown table or column,
        an ambiguous column, a duplicate or malformed alias, the namespace ``catalog``, a literal of the wrong type,
        an invalid date, a division by zero, or a number that is not finite.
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
    # refuse what cannot be translated, before any lookup in the catalog:
    tree: exp.Select = _refuse_unsupported(_parse(sql))
    _check_structure(tree)

    # look up the tables, then let sqlglot resolve every column to its table:
    tree = normalize_identifiers(tree, dialect="duckdb")
    relations: _Relations = _look_up_tables(tree, store, TA_id, namespace)
    # the schemas in sqlglot's form {namespace: {table: {column: type}}}:
    tables_of: dict[str, dict[str, dict[str, str]]] = {}
    for schema in relations.schemas.values():
        tables_of.setdefault(schema.namespace, {})[schema.name] = {
            column.name: str(column.type) for column in schema.columns
        }
    sqlglot_schema: dict[str, object] = dict(tables_of)
    try:
        tree = qualify(
            tree,
            schema=sqlglot_schema,
            dialect="duckdb",
            validate_qualify_columns=True,
        )
    except OptimizeError as error:
        raise ValueError(str(error)) from error

    # translate the condition and sort its conjuncts into filters, edges and join predicates:
    where: exp.Expr | None = tree.args.get("where")
    conjuncts: list[Predicate] = (
        [] if where is None else _conjuncts_of_where(where.this, relations)
    )
    return _build_graph(conjuncts, _outputs(tree, relations), relations)


def _parse(sql: str) -> exp.Expr:
    """Parses exactly one SELECT statement, or a set operation, which a later check refuses.

    :param sql: The SQL text.
    :return: The tree of the statement.
    :raises ValueError: If the text does not parse, holds no or several statements, is no query (e.g. INSERT), or a
        SELECT has no columns.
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
    if not isinstance(statements[0], (exp.Select, exp.SetOperation)):
        raise ValueError(f"the statement is no query but {statements[0].key.upper()}")
    # sqlglot accepts SELECT FROM t, which DuckDB refuses:
    for select in statements[0].find_all(exp.Select):
        if not select.expressions:
            raise ValueError("a SELECT has no columns")
    return statements[0]


def _refuse_unsupported(tree: exp.Expr) -> exp.Select:
    """Refuses the first construct that cannot be translated yet, searching the whole tree, also inside subqueries.

    The checks run in a fixed order, so a query is always refused for the same construct: no FROM, WITH, set
    operations, explicit JOIN; GROUP BY, HAVING, aggregate functions, ORDER BY, LIMIT, DISTINCT; EXISTS; other
    subqueries; ILIKE, LIKE … ESCAPE, CASE, other functions; expressions other than columns in the SELECT list.

    :param tree: The tree of the statement.
    :return: The tree, which is a SELECT: a set operation is refused.
    :raises UnsupportedSQLError: For the first construct found.
    """
    selects: list[exp.Select] = list(tree.find_all(exp.Select))
    if any(select.args.get("from_") is None for select in selects):
        raise UnsupportedSQLError("SELECT without FROM")
    if tree.find(exp.With) is not None:
        raise UnsupportedSQLError("WITH")
    # _parse returns a SELECT or a set operation, so a tree that is no SELECT is a set operation:
    if not isinstance(tree, exp.Select) or tree.find(exp.SetOperation) is not None:
        raise UnsupportedSQLError("a set operation (UNION, INTERSECT, EXCEPT)")
    for join in tree.find_all(exp.Join):
        if set(_set_arguments(join)) != {"this"}:
            raise UnsupportedSQLError(
                "explicit JOIN", "list the tables in FROM and join them in WHERE"
            )

    # clauses of the later steps:
    for key, construct in (("group", "GROUP BY"), ("having", "HAVING")):
        if any(select.args.get(key) for select in selects):
            raise UnsupportedSQLError(construct)
    if tree.find(exp.AggFunc) is not None:
        raise UnsupportedSQLError("aggregate function")
    for key, construct in (
        ("order", "ORDER BY"),
        ("limit", "LIMIT"),
        ("distinct", "DISTINCT"),
    ):
        if any(select.args.get(key) for select in selects):
            raise UnsupportedSQLError(construct)

    # subqueries, EXISTS first:
    if tree.find(exp.Exists) is not None:
        raise UnsupportedSQLError("EXISTS")
    if len(selects) > 1:
        raise UnsupportedSQLError("subquery")

    # predicates and functions without a counterpart in the expression trees; AND, OR and XOR are no functions:
    if tree.find(exp.ILike) is not None:
        raise UnsupportedSQLError("ILIKE", "write LIKE, which is case-sensitive")
    if tree.find(exp.Escape) is not None:
        raise UnsupportedSQLError("LIKE … ESCAPE")
    if tree.find(exp.Case) is not None:
        raise UnsupportedSQLError("CASE")
    for function in tree.find_all(exp.Func):
        if isinstance(function, exp.Connector) or _is_date_literal(function):
            continue
        # sqlglot calls every function it does not know ANONYMOUS; its name is the one in the query:
        name: str = (
            function.name.upper()
            if isinstance(function, exp.Anonymous)
            else function.sql_name()
        )
        raise UnsupportedSQLError(
            f"the function {name}",
            "only CAST('yyyy-mm-dd' AS DATE) and DATE 'yyyy-mm-dd' are translated",
        )

    # the SELECT list: columns, * and a.*; a name given with AS only to a column, not to * or a.*, which stand for
    # several columns:
    for expression in tree.expressions:
        column: exp.Expr = (
            expression.this if isinstance(expression, exp.Alias) else expression
        )
        is_star: bool = isinstance(column, exp.Star) or (
            isinstance(column, exp.Column) and isinstance(column.this, exp.Star)
        )
        named_star: bool = isinstance(expression, exp.Alias) and is_star
        if not isinstance(column, (exp.Column, exp.Star)) or named_star:
            raise UnsupportedSQLError(
                "an expression other than a column in SELECT", _sql(expression)
            )
    return tree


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
    :return: The SQL, e.g. ``o.id``.
    """
    return expression.sql("duckdb", identify=False, normalize=False).replace('"', "")


def _set_arguments(node: exp.Expr) -> list[str]:
    """The keys of the arguments of a node that are set, i.e. neither None, False nor empty.

    :param node: The node.
    :return: The keys.
    """
    return [key for key, value in node.args.items() if value not in (None, False, [])]


def _check_structure(select: exp.Select) -> None:
    """Refuses every argument of the SELECT, its FROM list, its tables and its SELECT list that is not translated.

    :param select: The SELECT statement, already checked by :func:`_refuse_unsupported`.
    :raises UnsupportedSQLError: For an argument that is not translated, e.g. OFFSET or a table function.
    """
    nodes: list[exp.Expr] = [select, select.args["from_"]]
    nodes.extend(select.args.get("joins") or [])
    for source in list(nodes[1:]):
        if not isinstance(source.this, exp.Table) or not isinstance(
            source.this.this, exp.Identifier
        ):
            raise UnsupportedSQLError(
                f"{_sql(source.this)} in FROM", "FROM lists tables only"
            )
        nodes.append(source.this)
        if source.this.args.get("alias") is not None:
            nodes.append(source.this.args["alias"])
    for expression in select.expressions:
        nodes.append(expression)
        if isinstance(expression, exp.Alias):
            nodes.append(expression.this)
        if isinstance(expression, exp.Column) and isinstance(expression.this, exp.Star):
            nodes.append(expression.this)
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


def _look_up_tables(
    select: exp.Expr,
    store: SchemaCheckingStore,
    TA_id: int | None,
    namespace: str,
) -> _Relations:
    """Looks up every table of the FROM list in the catalog and gives every relation its graph-wide name.

    A table written without a namespace gets ``namespace``, so sqlglot later resolves it to that table.

    :param select: The SELECT statement with lower-case identifiers.
    :param store: The store whose catalog has the tables.
    :param TA_id: The transaction the tables are looked up in.
    :param namespace: The namespace of a table written without one.
    :return: The names and schemas of the relations, in the order of the FROM list.
    :raises ValueError: If a name is malformed, an alias repeats, the namespace is ``catalog``, or a table does not
        exist.
    """
    tables: list[exp.Table] = [select.args["from_"].this] + [
        join.this for join in select.args.get("joins") or []
    ]
    names: dict[str, RelationName] = {}
    schemas: dict[RelationName, TableSchema] = {}
    relation_names: RelationNames = RelationNames()
    for table in tables:
        table_namespace: str = table.db or namespace
        check_name("namespace", table_namespace)
        if table_namespace == CATALOG_NAMESPACE:
            raise ValueError(
                f"the namespace {CATALOG_NAMESPACE} is reserved for the catalog"
            )
        table.set("db", exp.to_identifier(table_namespace))
        alias: str = table.alias_or_name
        check_name("alias", alias)
        if alias in names:
            raise ValueError(f"the alias {alias} occurs twice in FROM")
        schema: TableSchema | None = catalog.table(
            store, table_namespace, table.name, TA_id
        )
        if schema is None:
            raise ValueError(f"table {table_namespace}.{table.name} does not exist")
        name: RelationName = relation_names.fresh(alias)
        names[alias] = name
        schemas[name] = schema
    return _Relations(names, schemas)


def _outputs(select: exp.Expr, relations: _Relations) -> list[OutputColumn]:
    """The output columns of a qualified SELECT, in which sqlglot has expanded ``*`` and named every column.

    :param select: The qualified SELECT statement.
    :param relations: The relations of the query.
    :return: The output columns.
    :raises UnsupportedSQLError: If two output columns have the same name, e.g. ``SELECT *`` over a self-join.
    """
    outputs: list[OutputColumn] = []
    for expression in select.expressions:
        # qualify has turned every entry of the SELECT list into a column with a name, e.g. n.name AS name:
        named: exp.Alias = cast(exp.Alias, expression)
        column: QualifiedColumn = _column(cast(exp.Column, named.this), relations)
        outputs.append(OutputColumn(named.alias, column))
    names: list[str] = [output.name for output in outputs]
    for name in names:
        if names.count(name) > 1:
            raise UnsupportedSQLError(
                f"the output name {name} for two columns",
                "give them different names with AS",
            )
    return outputs


def _column(column: exp.Column, relations: _Relations) -> QualifiedColumn:
    """The qualified column of a column that sqlglot has resolved to the alias of its table.

    :param column: The column, e.g. ``n1.name``.
    :param relations: The relations of the query.
    :return: The qualified column with the graph-wide name of the relation.
    """
    return QualifiedColumn(relations.names[column.table], column.name)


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
    if type(expression) in _COMPARISONS:
        return _comparison(
            _COMPARISONS[type(expression)],
            _value(expression.this, relations),
            _value(expression.expression, relations),
            relations,
        )
    if isinstance(expression, exp.Between):
        if expression.args.get("symmetric"):
            raise UnsupportedSQLError("BETWEEN SYMMETRIC")
        value: Value = _value(expression.this, relations)
        return And(
            _comparison(
                Gte, value, _value(expression.args["low"], relations), relations
            ),
            _comparison(
                Lte, value, _value(expression.args["high"], relations), relations
            ),
        )
    if isinstance(expression, exp.In):
        if set(_set_arguments(expression)) != {"this", "expressions"}:
            raise UnsupportedSQLError("IN without a list of values")
        value = _value(expression.this, relations)
        equalities: list[Predicate] = [
            _comparison(Eq, value, _value(element, relations), relations)
            for element in expression.expressions
        ]
        return equalities[0] if len(equalities) == 1 else Or(*equalities)
    if isinstance(expression, exp.Like):
        return _like(expression, relations)
    if isinstance(expression, exp.Boolean):
        raise UnsupportedSQLError(
            f"the condition {_sql(expression)}",
            "TRUE is dropped only as a conjunct of WHERE",
        )
    raise UnsupportedSQLError(
        f"the condition {_sql(expression)} ({type(expression).__name__})"
    )


def _like(expression: exp.Like, relations: _Relations) -> Predicate:
    """Translates ``column LIKE 'pattern'`` into :class:`Like`, and ``NOT LIKE`` into its negation.

    The checks follow DuckDB: a quantifier (``ANY``, ``ALL``) first, then the operand, then the pattern; invalid SQL
    on either side is a ValueError before a form that is valid but not translated is refused.

    :param expression: The LIKE, also written ``~~``; ``NOT LIKE`` and ``!~~`` set its argument ``negate``.
    :param relations: The relations of the query.
    :return: The predicate, e.g. ``Like(n.name, 'A%')`` or ``Not(Like(n.name, 'A%'))``.
    :raises UnsupportedSQLError: For a string constant, ``NULL`` or an expression on the left, a pattern that is no
        string literal (a column, an expression, ``NULL``), or an argument of sqlglot's LIKE other than the operand,
        the pattern and the negation.
    :raises ValueError: For a column of another type or a literal that is no string on the left, a pattern that is a
        number or a date, or ``LIKE ANY (…)`` and ``LIKE ALL (…)``, which DuckDB rejects.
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

    # each side is either fine, invalid (a ValueError at once, as DuckDB rejects it), or valid but not expressible by
    # Like (an UnsupportedSQLError raised only after both sides are checked, so invalid SQL is always a ValueError):
    operand: exp.Expr = _unwrap(expression.this)
    column: QualifiedColumn | None = None
    unsupported: list[UnsupportedSQLError] = []
    if isinstance(operand, exp.Column):
        column = _column(operand, relations)
        _check_string_column(column, "", relations)
    else:
        operand_value: _ConstantValue | None = _like_constant(
            operand, "", unsupported, relations
        )
        if operand_value is not None:
            unsupported.append(
                UnsupportedSQLError(
                    f"LIKE with the constant {Constant(operand_value)} on the left",
                    "LIKE matches a column",
                )
            )

    # the pattern: a string literal:
    pattern_value: _ConstantValue | None = None
    if isinstance(pattern, exp.Column):
        _check_string_column(_column(pattern, relations), "the pattern ", relations)
        unsupported.append(
            UnsupportedSQLError(
                f"the LIKE pattern {_sql(pattern)}", "write the pattern as a string"
            )
        )
    else:
        pattern_value = _like_constant(pattern, "the pattern ", unsupported, relations)

    if unsupported:
        raise unsupported[0]
    assert column is not None and isinstance(pattern_value, str)
    like: Like = Like(column, pattern_value)
    return Not(like) if expression.args.get("negate") else like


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
        column_type: Any = relations.schemas[column.relation].column(column.column).type
        raise ValueError(
            f"{role}{column} is {_with_article(str(column_type))}: LIKE needs a string"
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


def _value(expression: exp.Expr, relations: _Relations) -> QualifiedColumn | Constant:
    """Translates an operand of a comparison into a column or a constant, folding arithmetic on numbers.

    :param expression: The operand, e.g. ``n1.name``, ``'SPAIN'``, ``DATE '2024-01-01'`` or ``1 + 10``.
    :param relations: The relations of the query.
    :return: The column or constant.
    :raises UnsupportedSQLError: For arithmetic over a column or any other construct the translation does not know.
    :raises ValueError: For an invalid date, arithmetic on a non-number, or arithmetic without a finite result.
    """
    expression = _unwrap(expression)
    if isinstance(expression, exp.Column):
        return _column(expression, relations)
    return Constant(_constant(expression))


def _constant(expression: exp.Expr) -> _ConstantValue:
    """Computes the value of a literal or of arithmetic on numeric literals, with DuckDB's types.

    A number with an exponent (``1e2``) is a ``float``, as DuckDB's DOUBLE; any other number with a point a
    ``Decimal``, any other number an ``int``. Arithmetic is folded by :func:`_fold`.

    :param expression: The literal or arithmetic, without columns.
    :return: The value.
    :raises UnsupportedSQLError: For a column inside arithmetic or a construct the translation does not know.
    :raises ValueError: For an invalid date, arithmetic on a non-number, or a number or result that is not finite.
    """
    expression = _unwrap(expression)
    if isinstance(expression, exp.Literal):
        return _literal(expression)
    if _is_date_literal(expression):
        text: str = expression.this.this
        try:
            # fromisoformat alone would also accept e.g. 20240101 and 2024-W01-1:
            if _DATE_PATTERN.fullmatch(text) is None:
                raise ValueError(text)
            return datetime.date.fromisoformat(text)
        except ValueError as error:
            raise ValueError(f"{text!r} is no date of the form yyyy-mm-dd") from error
    if isinstance(expression, exp.Neg):
        return _negate(_number(expression.this))
    # a division of sqlglot may carry flags of other dialects (typed, safe); DuckDB's / sets none of them, and a
    # division with a flag is refused below:
    if isinstance(expression, (exp.Add, exp.Sub, exp.Mul, exp.Div)) and set(
        _set_arguments(expression)
    ) == {"this", "expression"}:
        operator: str = {exp.Add: "+", exp.Sub: "-", exp.Mul: "*", exp.Div: "/"}[
            type(expression)
        ]
        # DuckDB adds days or intervals to dates and subtracts dates; the expression trees have no such arithmetic:
        if operator in ("+", "-"):
            _check_date_arithmetic(operator, expression)
        return _fold(operator, _number(expression.this), _number(expression.expression))
    if isinstance(expression, exp.IntDiv):
        raise UnsupportedSQLError(
            f"the integer division {_sql(expression)}", "write / for a division"
        )
    if expression.find(exp.Column) is not None:
        raise UnsupportedSQLError(
            f"the expression {_sql(expression)} over a column",
            "a comparison compares columns and constants",
        )
    raise UnsupportedSQLError(
        f"the expression {_sql(expression)} ({type(expression).__name__})"
    )


def _check_date_arithmetic(operator: str, expression: exp.Expr) -> None:
    """Refuses ``+`` or ``-`` with a date or an interval operand; returns for arithmetic on numbers.

    :param operator: ``+`` or ``-``.
    :param expression: The addition or subtraction.
    :raises UnsupportedSQLError: For date arithmetic that DuckDB accepts, or whose operand has a type known only
        after folding, e.g. ``(1 + 2)``.
    :raises ValueError: For date arithmetic with operands that DuckDB rejects, e.g. ``DATE + DATE``.
    """
    kinds: tuple[str, str] = (
        _date_operand_kind(expression.this),
        _date_operand_kind(expression.expression),
    )
    if "date" not in kinds and "interval" not in kinds:
        return
    # an operand of unknown type, e.g. (1 + 2), may make it valid, so only known operands are invalid:
    if (operator, *kinds) in _DATE_ARITHMETIC or "other" in kinds:
        raise UnsupportedSQLError(
            "date arithmetic", f"{_sql(expression)}: write the resulting date"
        )
    raise ValueError(
        f"DuckDB has no {operator} of {_with_article(kinds[0])} and {_with_article(kinds[1])}: "
        f"{_sql(expression)}"
    )


def _date_operand_kind(operand: exp.Expr) -> str:
    """The kind of an operand of ``+`` or ``-`` that decides whether DuckDB accepts it in date arithmetic.

    :param operand: The operand.
    :return: ``date`` for a date literal, ``interval`` for an interval, ``integer``, ``number`` or ``string`` for a
        literal of that kind, else ``other``.
    """
    operand = _unwrap(operand)
    if _is_date_literal(operand):
        return "date"
    if isinstance(operand, exp.Interval):
        return "interval"
    if isinstance(operand, exp.Literal):
        value: _ConstantValue = _literal(operand)
        if isinstance(value, str):
            return "string"
        return "integer" if isinstance(value, int) else "number"
    return "other"


def _literal(literal: exp.Literal) -> _ConstantValue:
    """The value of a string or number literal, with the type DuckDB gives it.

    :param literal: The literal, e.g. ``'SPAIN'``, ``10``, ``0.05`` or ``1e2``.
    :return: The string; for a number a ``float`` (DOUBLE) if it has an exponent, more than 38 digits (leading zeros
        count, as in DuckDB) or is an integer beyond HUGEINT; else a ``Decimal`` if it has a point, an ``int`` if not.
    :raises ValueError: For a number that is too large for a ``float``.
    """
    text: str = literal.this
    if literal.is_string:
        return text
    is_double: bool
    if "e" in text.lower():
        is_double = True
    elif "." in text:
        is_double = sum(character.isdigit() for character in text) > _DECIMAL_DIGITS
    else:
        # the length first, as Python refuses to convert a text of more than 4300 digits to an int:
        significant: str = text.lstrip("0")
        is_double = len(significant) > len(str(_LARGEST_INTEGER)) or (
            int(significant or "0") > _LARGEST_INTEGER
        )
    if is_double:
        number: float = float(text)
        if not math.isfinite(number):
            raise ValueError(f"the number {text} is too large")
        return number
    if "." in text:
        return Decimal(text)
    return int(text.lstrip("0") or "0")


def _number(expression: exp.Expr) -> _Number:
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


def _negate(number: _Number) -> _Number:
    """Computes ``-number`` exactly.

    A ``Decimal`` is negated with ``copy_negate``, which never rounds; ``-number`` would round to the precision of the
    caller's decimal context. A ``Decimal`` zero stays positive, as in DuckDB (``-0.0`` is ``0.0``).

    :param number: The number.
    :return: The number with the opposite sign, of the same type.
    """
    if isinstance(number, Decimal):
        return number.copy_negate() if number else number
    return -number


def _fold(operator: str, left: _Number, right: _Number) -> _Number:
    """Computes ``left <operator> right`` with the types of DuckDB.

    ``/`` and any ``float`` operand give a ``float``, as DuckDB computes in DOUBLE then: ``10 / 3 * 3`` is ``10.0``.
    ``+ - *`` of two ``int`` give an ``int``; with a ``Decimal`` operand they give the exact ``Decimal``, which must fit
    into 38 digits, as DuckDB's DECIMAL: DuckDB fails rather than round. Integers are not limited to DuckDB's 32, 64
    and 128 bits, so a query on which DuckDB fails with an overflow of an integer gets the exact result here.

    :param operator: One of ``+ - * /``.
    :param left: The left operand.
    :param right: The right operand.
    :return: The result.
    :raises ValueError: For a division by zero, a result that is not finite or a ``Decimal`` result that needs more
        than 38 digits, or more than 38 digits after the point.
    """
    if operator == "/" or isinstance(left, float) or isinstance(right, float):
        return _fold_floats(operator, left, right)
    if isinstance(left, int) and isinstance(right, int):
        return {"+": left + right, "-": left - right, "*": left * right}[operator]
    computations: dict[str, Callable[[Decimal, Decimal], Decimal]] = {
        "+": _FOLDING_CONTEXT.add,
        "-": _FOLDING_CONTEXT.subtract,
        "*": _FOLDING_CONTEXT.multiply,
    }
    try:
        result: Decimal = computations[operator](Decimal(left), Decimal(right))
    except decimal.DecimalException as error:
        raise ValueError(
            f"{left} {operator} {right} needs more than {_DECIMAL_DIGITS} digits, as DuckDB's DECIMAL"
        ) from error
    # the digits after the point count too: 1e-20 * 1e-20 has one significant digit but 40 after the point:
    exponent: int | str = result.as_tuple().exponent
    if isinstance(exponent, int) and -exponent > _DECIMAL_DIGITS:
        raise ValueError(
            f"{left} {operator} {right} needs more than {_DECIMAL_DIGITS} digits after the point, as DuckDB's DECIMAL"
        )
    return result


def _fold_floats(operator: str, left: _Number, right: _Number) -> float:
    """Computes ``left <operator> right`` in ``float``, as DuckDB computes in DOUBLE.

    :param operator: One of ``+ - * /``.
    :param left: The left operand, converted to ``float``.
    :param right: The right operand, converted to ``float``.
    :return: The result.
    :raises ValueError: For a division by zero or a result that is not finite; DuckDB would give an infinity.
    """
    try:
        a: float = float(left)
        b: float = float(right)
    except OverflowError as error:  # an int too large for a float
        raise ValueError(f"{left} {operator} {right} has no finite result") from error
    result: float
    if operator == "+":
        result = a + b
    elif operator == "-":
        result = a - b
    elif operator == "*":
        result = a * b
    else:
        if b == 0:
            raise ValueError(f"{left} / {right} divides by zero")
        result = a / b
    # a float operation does not fail but gives an infinity, e.g. 1e308 * 10:
    if not math.isfinite(result):
        raise ValueError(f"{left} {operator} {right} has no finite result")
    return result


def _comparison(
    comparison: Callable[[Value, Value], Predicate],
    left: QualifiedColumn | Constant,
    right: QualifiedColumn | Constant,
    relations: _Relations,
) -> Predicate:
    """Builds a comparison after checking that its two sides can be compared.

    :param comparison: The predicate class, e.g. ``Eq``.
    :param left: The left side.
    :param right: The right side.
    :param relations: The relations of the query, for the types of columns.
    :return: The comparison.
    :raises ValueError: If the sides have different kinds, e.g. a DATE column and a string.
    """
    if _kind(left, relations) != _kind(right, relations):
        raise ValueError(_type_mismatch(left, right, relations))
    return comparison(
        _as_decimal_if_compared_with_decimal(left, right, relations),
        _as_decimal_if_compared_with_decimal(right, left, relations),
    )


def _as_decimal_if_compared_with_decimal(
    side: QualifiedColumn | Constant,
    other: QualifiedColumn | Constant,
    relations: _Relations,
) -> QualifiedColumn | Constant:
    """A ``float`` constant compared with a DECIMAL as the ``Decimal`` of its shortest form, else the side.

    DuckDB compares a DECIMAL with a DOUBLE as DOUBLE: ``0.10 = 1 / 10`` holds. Python compares a ``Decimal`` with a
    ``float`` exactly, and the ``float`` ``0.1`` is not exactly ``0.10``. ``Decimal(repr(0.1))`` is ``0.1``, and for a
    DECIMAL of at most 15 digits (TPC-H: 15) the comparisons with it give the same results as DuckDB's: two decimals
    of at most 15 digits never round to the same ``float``.

    :param side: The side to convert.
    :param other: The other side of the comparison.
    :param relations: The relations of the query, for the types of columns.
    :return: The side, a ``float`` constant converted if the other side is a DECIMAL column or a ``Decimal``
        constant.
    """
    if not (isinstance(side, Constant) and isinstance(side.value, float)):
        return side
    other_is_decimal: bool = (
        isinstance(other, Constant) and isinstance(other.value, Decimal)
    ) or (
        isinstance(other, QualifiedColumn)
        and relations.schemas[other.relation].column(other.column).type.kind
        is TypeKind.DECIMAL
    )
    return Constant(Decimal(repr(side.value))) if other_is_decimal else side


def _kind(value: QualifiedColumn | Constant, relations: _Relations) -> str:
    """The kind of a column or constant for comparisons: ``number`` (INT, DECIMAL), ``string`` or ``date``.

    Numbers of all types can be compared with each other, so a ``float`` constant fits an INT and a DECIMAL column.

    :param value: The column or constant.
    :param relations: The relations of the query, for the types of columns.
    :return: The kind.
    """
    if isinstance(value, QualifiedColumn):
        kind: TypeKind = (
            relations.schemas[value.relation].column(value.column).type.kind
        )
        return {
            TypeKind.INT: "number",
            TypeKind.DECIMAL: "number",
            TypeKind.DATE: "date",
            TypeKind.VARCHAR: "string",
        }[kind]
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
    left: QualifiedColumn | Constant,
    right: QualifiedColumn | Constant,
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
            column_type: Any = relations.schemas[side.relation].column(side.column).type
            descriptions.append(f"{side} is {_with_article(str(column_type))}")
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


def _build_graph(
    conjuncts: list[Predicate], outputs: list[OutputColumn], relations: _Relations
) -> QueryGraph:
    """Sorts the conjuncts by the relations they read and builds the graph.

    One relation: a filter of its node; two relations and an equality of two columns: a column pair of the edge of
    the two; two relations otherwise: a join predicate.

    :param conjuncts: The conjuncts of the condition, without repetitions.
    :param outputs: The output columns.
    :param relations: The relations of the query.
    :return: The query graph.
    :raises UnsupportedSQLError: For a conjunct that reads no column or three or more relations.
    """
    filters: dict[RelationName, list[Predicate]] = {
        name: [] for name in relations.schemas
    }
    edges: dict[
        tuple[RelationName, RelationName],
        list[tuple[QualifiedColumn, QualifiedColumn]],
    ] = {}
    join_predicates: list[JoinPredicate] = []
    for conjunct in conjuncts:
        names: list[RelationName] = sorted(
            relations_of(conjunct), key=relations.position
        )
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
            edges.setdefault((names[0], names[1]), []).append(pair)
        else:
            join_predicates.append(JoinPredicate(names[0], names[1], conjunct))

    # the edges in the order in which the query first joins their pair:
    edge_list: list[JoinEdge] = [
        JoinEdge(left, right, tuple(pairs)) for (left, right), pairs in edges.items()
    ]
    nodes: list[RelationNode] = [
        RelationNode(name, alias, relations.schemas[name], tuple(filters[name]))
        for alias, name in relations.names.items()
    ]
    return QueryGraph.of_query(
        tuple(nodes), tuple(edge_list), tuple(join_predicates), tuple(outputs)
    )
