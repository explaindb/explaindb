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
"""Unnesting of correlated subqueries: a rewrite of SQL into SQL without them, after Neumann and Kemper, "Unnesting
Arbitrary Queries" (BTW 2015).

A subquery is **correlated** if it reads a column of a query around it, e.g. TPC-H Q17's
``l_quantity < (SELECT 0.2 * avg(l_quantity) FROM lineitem WHERE l_partkey = p_partkey)``, which reads ``p_partkey``
of the query's ``part``. Read literally, it is a **dependent join**: for every row of the query, the subquery runs
with that row's ``p_partkey``. Unnesting replaces the dependent join by an ordinary join. If the subquery reads the
query only through equalities ``inner column = outer value`` (**simple unnesting**), it is computed once for every
value of the inner column, grouped by it, and that derived table is joined to the query on the equality::

    SELECT … FROM lineitem, part,
                  (SELECT l_partkey AS key_1, avg(l_quantity) AS value_1 FROM lineitem GROUP BY l_partkey)
                      AS unnested_1
    WHERE … AND unnested_1.key_1 = part.p_partkey AND l_quantity < 0.2 * unnested_1.value_1

An aggregate over no row is NULL, except ``count``, which is 0. Where the subquery's value decides a comparison of a
conjunct of WHERE and is NULL over no row, a missing group drops the row as the NULL comparison would, and the join is
an inner join. Anywhere else (``count``, CASE, OR, COALESCE, …) a missing group must still give the value over no row
(the **count bug** of earlier unnesting rules): the derived table is joined by ``LEFT JOIN … ON``, and each ``count``
read through ``COALESCE(…, 0)``. So is a subquery in the SELECT list of a query that does not group its rows, e.g.
``SELECT c.id, (SELECT count(*) FROM orders o WHERE o.customer_id = c.id) AS n FROM customer c``.

:func:`unnest_correlated_subqueries` rewrites sqlglot's tree before the translation into a query graph, which sees
only derived tables and joins. A correlated subquery that it cannot unnest stays in the tree, with the reason in the
``meta`` of its SELECT under :data:`NOT_UNNESTED`; the translation refuses it and shows the reason.

A correlated ``EXISTS`` or ``IN`` subquery is a semi join that depends on the row: the translation turns it into a
semi or anti edge as long as the subquery reads one table. If it reads several tables or groups, its body without the
correlated conjuncts becomes a derived table, and the correlated conjuncts are pulled above it into the subquery's
WHERE, which then reads one relation again::

    EXISTS (SELECT * FROM orders o, nation n WHERE o.id = n.id AND o.customer_id = c.id)
    -- becomes
    EXISTS (SELECT * FROM (SELECT o.customer_id AS col_1 FROM orders o, nation n WHERE o.id = n.id) AS unnested_1
            WHERE unnested_1.col_1 = c.id)
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, cast

from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.normalize_identifiers import normalize_identifiers
from sqlglot.optimizer.qualify import qualify

#: the key of ``meta`` under which the SELECT of a correlated subquery that is not unnested keeps the reason:
NOT_UNNESTED: str = "not_unnested"

#: the key of ``meta`` under which each column and each SELECT of the tree gets a number, which the qualified copy of
#: the tree keeps:
_NUMBER: str = "unnesting_number"

#: the key of ``meta`` under which each table and derived table of the tree keeps the names of its columns, or None
#: if they are not known:
_COLUMNS: str = "unnesting_columns"

#: the aggregates whose value over no row is NULL; ``count`` gives 0:
_NULL_OVER_NO_ROW: tuple[type[exp.Expr], ...] = (exp.Sum, exp.Avg, exp.Min, exp.Max)

#: the aggregates of a subquery that is unnested:
_AGGREGATES: tuple[type[exp.Expr], ...] = (exp.Count, *_NULL_OVER_NO_ROW)

#: the comparisons that are NULL if one side is NULL, so a conjunct of WHERE drops the row:
_COMPARISONS: tuple[type[exp.Expr], ...] = (
    exp.EQ,
    exp.NEQ,
    exp.LT,
    exp.LTE,
    exp.GT,
    exp.GTE,
)

#: the arithmetic that is NULL if one operand is NULL:
_ARITHMETIC: tuple[type[exp.Expr], ...] = (
    exp.Add,
    exp.Sub,
    exp.Mul,
    exp.Div,
    exp.Neg,
    exp.Paren,
)

#: the columns of a table of the catalog, by namespace and name, each with its SQL type; None for an unknown table:
type ColumnsOf = Callable[[str, str], dict[str, str] | None]


class _NotUnnested(Exception):
    """A correlated subquery that the rules do not unnest; the message says why."""


@dataclass(frozen=True)
class _Correlation:
    """An equality ``inner = outer`` of the WHERE of a correlated subquery, which simple unnesting pulls up."""

    #: the column of the subquery's own tables:
    inner: exp.Column
    #: the column of a query around the subquery:
    outer: exp.Column


def unnest_correlated_subqueries(
    tree: exp.Expr, columns_of: ColumnsOf, namespace: str
) -> exp.Expr:
    """Unnests every correlated subquery of the tree that simple unnesting covers, innermost first.

    A scalar subquery ``(SELECT f(aggregates) FROM … WHERE condition)`` in the WHERE of a SELECT, or in its SELECT
    list if it does not group its rows, is unnested if every
    conjunct of its condition that reads a column of a query around it is an equality of a column of its own tables
    with a value over such columns only, and it has no GROUP BY, HAVING, DISTINCT, ORDER BY or LIMIT; see the module
    docstring for the rewrite. A correlated ``[NOT] EXISTS`` or ``x [NOT] IN`` subquery over several tables or with
    GROUP BY or HAVING reads its body from a derived table, see :func:`_unnest_semi_join`. If the tree names
    an unknown table or sqlglot cannot resolve its columns, it stays as it is, so the translation reports the error in
    its usual order.

    :param tree: The statement, with its common table expressions inlined and its set operations wrapped; changed in
        place.
    :param columns_of: The columns of a table of the catalog.
    :param namespace: The namespace of a table written without one.
    :return: The tree.
    :raises ValueError: For SQL that DuckDB rejects and that the rewrite would hide: a name without a table that two
        relations of a correlated subquery have, see :func:`_check_unambiguous`, or ``t.*`` of several columns as the
        output of a correlated IN subquery.
    """
    subqueries: list[exp.Select] = [
        select
        for select in tree.find_all(exp.Select, bfs=False)
        if _top_of_scalar_subquery(select) is not None
        or _is_in_or_exists_subquery(select)
    ]
    # USING and NATURAL JOIN merge columns, which the expansion of * and the qualifiers written here would not:
    if not subqueries or any(
        join.args.get("using")
        or str(join.args.get("method") or "").upper() == "NATURAL"
        for join in tree.find_all(exp.Join)
    ):
        return tree
    resolved: dict[int, str] | None = _resolve_columns(tree, columns_of, namespace)
    if resolved is None:
        for select in subqueries:
            select.meta[NOT_UNNESTED] = (
                "the names of the statement could not be resolved for the unnesting, e.g. an output name in WHERE or "
                "GROUP BY"
            )
        return tree
    _note_source_columns(tree, columns_of, namespace)
    # the innermost subqueries first, so that a subquery that held a correlated one is checked once it holds a join:
    for select in reversed(subqueries):
        free: list[exp.Column] = _free_columns(select, resolved)
        if not free:
            continue
        for column in free:
            _check_unambiguous(column, resolved)
        try:
            if _is_in_or_exists_subquery(select):
                _unnest_semi_join(select, resolved, tree)
            else:
                _unnest(select, resolved, tree)
        except _NotUnnested as reason:
            select.meta[NOT_UNNESTED] = str(reason)
    return tree


def _check_unambiguous(column: exp.Column, resolved: dict[int, str]) -> None:
    """Rejects a column written without a table that two relations of the subquery around it have, as DuckDB does.

    sqlglot's ``qualify`` resolves such a name to the query around, e.g. ``id`` in ``EXISTS (SELECT … FROM orders o,
    nation n WHERE … o.customer_id = id)`` to ``c.id``; DuckDB finds it in ``o`` and in ``n`` first.

    :param column: A column of a subquery that reads a query around it.
    :param resolved: The aliases that ``qualify`` found.
    :raises ValueError: If a SELECT between the column and the query whose relation it reads has two relations with
        that name.
    """
    if column.table:
        return
    owner: exp.Select | None = _owner(column, resolved)
    select: exp.Expr | None = column.parent_select
    while select is not None and select is not owner:
        if isinstance(select, exp.Select):
            # the table of a SEMI or ANTI JOIN is seen only in its ON:
            hidden: list[exp.Expr] = [
                join.this
                for join in select.args.get("joins") or []
                if str(join.args.get("kind") or "").upper() in ("SEMI", "ANTI")
            ]
            having: list[str] = [
                item.alias_or_name
                for item in _items(select)
                if all(item is not h for h in hidden)
                and column.name.lower() in (item.meta.get(_COLUMNS) or frozenset())
            ]
            if len(having) > 1:
                raise ValueError(
                    f'Ambiguous reference to column name "{column.name}" (use: '
                    + " or ".join(f'"{alias}.{column.name}"' for alias in having)
                    + ")"
                )
        select = select.parent_select


def _note_source_columns(tree: exp.Expr, columns_of: ColumnsOf, namespace: str) -> None:
    """Notes in the ``meta`` of every table and derived table of the tree the names of its columns, under
    :data:`_COLUMNS`, so that :func:`_owner` can tell two relations of one alias apart.

    :param tree: The statement, whose tables all exist.
    :param columns_of: The columns of a table of the catalog.
    :param namespace: The namespace of a table written without one.
    """
    for table in tree.find_all(exp.Table):
        columns: dict[str, str] | None = columns_of(
            (table.db or namespace).lower(), table.name.lower()
        )
        table.meta[_COLUMNS] = None if columns is None else frozenset(columns)
    for subquery in tree.find_all(exp.Subquery):
        if isinstance(subquery.this, exp.Select) and subquery.alias:
            subquery.meta[_COLUMNS] = _output_names(subquery.this)


def _output_names(select: exp.Select) -> frozenset[str] | None:
    """The lower-case names of the outputs of a SELECT.

    :param select: The SELECT.
    :return: The names; None if an output is ``*`` or has no name, so that its names are unknown here.
    """
    names: set[str] = set()
    for expression in select.expressions:
        if isinstance(expression, exp.Star) or (
            isinstance(expression, exp.Column) and isinstance(expression.this, exp.Star)
        ):
            return None
        if not expression.alias_or_name:
            return None
        names.add(expression.alias_or_name.lower())
    return frozenset(names)


def _top_of_scalar_subquery(select: exp.Select) -> exp.Subquery | None:
    """The outermost parentheses of a scalar subquery, a SELECT in parentheses that stands as a value.

    :param select: A SELECT of the tree.
    :return: The parentheses, or None for a SELECT that is no scalar subquery: the statement, a derived table, the
        subquery of IN, EXISTS, ANY or ALL, or a SELECT of a set operation.
    """
    if not isinstance(select.parent, exp.Subquery):
        return None
    top: exp.Subquery = select.parent
    while isinstance(top.parent, exp.Subquery):
        top = top.parent
    if top.arg_key == "query" or isinstance(
        top.parent, (exp.From, exp.Join, exp.Lateral, exp.Exists, exp.Any, exp.All)
    ):
        return None
    return top


def _is_in_or_exists_subquery(select: exp.Select) -> bool:
    """Whether a SELECT is the subquery of IN or of EXISTS.

    :param select: A SELECT of the tree.
    :return: True for ``x IN (SELECT …)`` and ``EXISTS (SELECT …)``, also in several parentheses.
    """
    top: exp.Expr = select
    while isinstance(top.parent, exp.Subquery):
        top = top.parent
    return isinstance(top.parent, exp.Exists) or (
        top is not select and top.arg_key == "query"
    )


def _resolve_columns(
    tree: exp.Expr, columns_of: ColumnsOf, namespace: str
) -> dict[int, str] | None:
    """Finds the alias of the relation that each column of the tree reads, with SQL's scopes: a column of a subquery
    belongs to the subquery's own tables first, else to those of the queries around it, the innermost first.

    Every column gets a number in its ``meta``; sqlglot's ``qualify`` resolves the columns of a copy, which keeps the
    numbers, so the tree itself stays as written.

    :param tree: The statement.
    :param columns_of: The columns of a table of the catalog.
    :param namespace: The namespace of a table written without one.
    :return: The lower-case alias of each numbered column that ``qualify`` resolved, by its number; None if a table is
        unknown or ``qualify`` fails.
    """
    for number, column in enumerate(tree.find_all(exp.Column)):
        column.meta[_NUMBER] = number
    copy: exp.Expr = normalize_identifiers(tree.copy(), dialect="duckdb")
    schema: dict[str, object] = {}
    for table in copy.find_all(exp.Table):
        table_namespace: str = table.db or namespace
        columns: dict[str, str] | None = columns_of(table_namespace, table.name)
        if columns is None:
            return None
        table.set("db", exp.to_identifier(table_namespace))
        cast(dict[str, object], schema.setdefault(table_namespace, {}))[
            table.name
        ] = columns
    try:
        qualified: exp.Expr = qualify(
            copy,
            schema=schema,
            dialect="duckdb",
            expand_alias_refs=False,
            expand_stars=False,
            validate_qualify_columns=True,
        )
    except (SqlglotError, ValueError, KeyError):
        return None
    resolved: dict[int, str] = {}
    for column in qualified.find_all(exp.Column):
        number: int | None = column.meta.get(_NUMBER)
        if number is None or not column.table:
            continue
        # qualify copies a column into GROUP BY for GROUP BY 1 or an output name; a copy that resolves to another
        # relation would leave the column's relation open:
        if resolved.get(number, column.table.lower()) != column.table.lower():
            return None
        resolved[number] = column.table.lower()
    return resolved


def _items(select: exp.Select) -> list[exp.Expr]:
    """The items of the FROM clause of a SELECT, in order, also its joined tables.

    :param select: The SELECT.
    :return: The tables and derived tables.
    """
    from_: exp.Expr | None = select.args.get("from_")
    items: list[exp.Expr] = [] if from_ is None else [from_.this]
    items.extend(join.this for join in select.args.get("joins") or [])
    return items


def _sources(select: exp.Select) -> list[str]:
    """The lower-case aliases of the items of the FROM clause of a SELECT, in order, also of its joined tables.

    :param select: The SELECT.
    :return: The aliases.
    """
    return [item.alias_or_name.lower() for item in _items(select)]


def _alias_of(column: exp.Column, resolved: dict[int, str]) -> str:
    """The lower-case alias of the relation a column reads.

    :param column: The column.
    :param resolved: The aliases that ``qualify`` found, see :func:`_resolve_columns`.
    :return: The alias; for a column that the unnesting wrote, its qualifier; empty for an output name.
    """
    number: int | None = column.meta.get(_NUMBER)
    if number is not None and number in resolved:
        return resolved[number]
    return column.table.lower()


def _owner(column: exp.Column, resolved: dict[int, str]) -> exp.Select | None:
    """The SELECT whose FROM has the relation that a column reads: the innermost one around the column with its alias.

    :param column: The column.
    :param resolved: The aliases that ``qualify`` found.
    :return: The SELECT, or None for an output name or an alias that no SELECT around the column has. A SELECT whose
        relation of that alias lacks the column (e.g. ``c.nation_id`` where an inner ``orders c`` hides an outer
        ``customer c``) is passed over, as in DuckDB.
    """
    alias: str = _alias_of(column, resolved)
    if not alias:
        return None
    select: exp.Expr | None = column.parent_select
    while select is not None:
        if isinstance(select, exp.Select):
            for item in _items(select):
                if item.alias_or_name.lower() != alias:
                    continue
                # an alias of a relation without the column hides no relation further out with it:
                columns: frozenset[str] | None = item.meta.get(_COLUMNS)
                if columns is None or column.name.lower() in columns:
                    return select
        select = select.parent_select
    return None


def _free_columns(select: exp.Select, resolved: dict[int, str]) -> list[exp.Column]:
    """The columns inside a SELECT, also inside its subqueries, that read a relation of a query around it.

    :param select: The SELECT of a subquery.
    :param resolved: The aliases that ``qualify`` found.
    :return: The free columns, in the order of the tree.
    """
    free: list[exp.Column] = []
    for column in select.find_all(exp.Column):
        if isinstance(column.this, exp.Star):
            continue
        owner: exp.Select | None = _owner(column, resolved)
        if owner is not None and not _is_inside(owner, select):
            free.append(column)
    return free


def _is_inside(node: exp.Expr, ancestor: exp.Expr) -> bool:
    """Whether a node is an ancestor itself or stands inside it.

    :param node: The node.
    :param ancestor: The possible ancestor.
    :return: True if ``node`` is ``ancestor`` or one of its descendants.
    """
    current: exp.Expr | None = node
    while current is not None:
        if current is ancestor:
            return True
        current = current.parent
    return False


def _conjuncts(condition: exp.Expr | None) -> list[exp.Expr]:
    """The conjuncts of a condition, without parentheses around them.

    :param condition: The condition, or None.
    :return: The conjuncts, in order; none for None.
    """
    if condition is None:
        return []
    parts: list[exp.Expr] = []
    stack: list[exp.Expr] = [condition]
    while stack:
        node: exp.Expr = stack.pop().unnest()
        if isinstance(node, exp.And):
            # the right side first, so that the left side is taken first:
            stack.extend((node.expression, node.this))
        else:
            parts.append(node)
    return parts


def _unnest(select: exp.Select, resolved: dict[int, str], tree: exp.Expr) -> None:
    """Unnests one correlated scalar subquery by simple unnesting, see :func:`unnest_correlated_subqueries`.

    :param select: The SELECT of the subquery, whose own correlated subqueries are unnested.
    :param resolved: The aliases that ``qualify`` found.
    :param tree: The statement, whose names the new names avoid.
    :raises _NotUnnested: If the subquery has a form that simple unnesting does not cover.
    """
    top: exp.Subquery | None = _top_of_scalar_subquery(select)
    assert top is not None
    query: exp.Select | None = top.parent_select
    where: exp.Expr | None = top.find_ancestor(exp.Where, exp.Select)
    item: exp.Expr | None = _select_item_of(top, query)
    if (
        query is None
        or not (isinstance(where, exp.Where) and where.parent is query)
        and item is None
        or query.args.get("from_") is None
    ):
        raise _NotUnnested(
            "only a correlated subquery in WHERE or in the SELECT list is unnested"
        )
    if item is not None:
        # the derived table is joined before the query groups its rows, so its value would be no group key:
        if (
            query.args.get("group") is not None
            or query.args.get("having") is not None
            or any(
                aggregate.parent_select is query
                for aggregate in query.find_all(exp.AggFunc)
            )
        ):
            raise _NotUnnested(
                "a correlated subquery in the SELECT list of a query that groups its rows is not unnested"
            )
    # a subquery's own scalar subqueries and EXISTS would move into the derived table with it; this is not done yet:
    if (
        any(
            _top_of_scalar_subquery(inner) is not None
            for inner in select.find_all(exp.Select)
            if inner is not select
        )
        or select.find(exp.Exists) is not None
    ):
        raise _NotUnnested("the subquery holds a scalar subquery or EXISTS of its own")
    # the derived table joins the tables of an IN subquery, which the translation then reads from a derived table of
    # its own; the subquery of EXISTS reads one relation:
    if _is_in_or_exists_subquery(query) and isinstance(
        query.find_ancestor(exp.Exists, exp.In), exp.Exists
    ):
        raise _NotUnnested("the subquery stands inside an EXISTS subquery")
    for key, words in (
        ("group", "GROUP BY"),
        ("having", "HAVING"),
        ("distinct", "DISTINCT"),
        ("order", "ORDER BY"),
        ("limit", "LIMIT"),
        ("offset", "OFFSET"),
    ):
        if select.args.get(key):
            raise _NotUnnested(f"a correlated subquery with {words} is not unnested")
    if len(select.expressions) != 1:
        raise _NotUnnested("the subquery has more than one output")
    output: exp.Expr = select.expressions[0].unalias()
    aggregates: list[exp.Expr] = _aggregates_of(output, select, resolved)
    correlations, inner_conjuncts = _correlations(select, resolved)

    # every free column must stand in a correlation or in the output outside of an aggregate, both of which move out:
    moved: list[exp.Expr] = [c.outer for c in correlations] + [output]
    for column in _free_columns(select, resolved):
        if not any(_is_inside(column, node) for node in moved):
            raise _NotUnnested(
                f"{column.sql('duckdb')} reads the query outside of an equality of WHERE and outside of the output"
            )

    # the keys: one per value of the query; a second column equal to the same value is equal to the first one:
    keys: dict[str, list[exp.Column]] = {}
    outer_of: dict[str, exp.Column] = {}
    for correlation in correlations:
        text: str = correlation.outer.sql("duckdb")
        keys.setdefault(text, []).append(correlation.inner)
        outer_of.setdefault(text, correlation.outer)
    for columns in keys.values():
        inner_conjuncts.extend(
            exp.EQ(this=columns[0].copy(), expression=other.copy())
            for other in columns[1:]
        )

    if not _is_connected(select, inner_conjuncts, resolved):
        raise _NotUnnested(
            "without its correlation, the tables of the subquery are joined by no equality, a cross product"
        )

    # in the SELECT list, every row of the query stays, with NULL for a key without a group:
    inner_join: bool = (
        item is None
        and isinstance(where, exp.Where)
        and _rejects_null(top, where)
        and all(isinstance(aggregate, _NULL_OVER_NO_ROW) for aggregate in aggregates)
        and _is_strict(output)
    )
    # a key equality over a table that an outer join pads is a filter above that join, so the derived table would
    # have no join edge; a LEFT JOIN after the padded table gives the same rows:
    if any(
        _alias_of(value, resolved) in {a.lower() for a in nullable_aliases(query)}
        for value in outer_of.values()
    ):
        inner_join = False
    outer_alias: str | None = None
    if not inner_join and keys:
        outer_aliases: set[str] = {
            _alias_of(column, resolved)
            for value in outer_of.values()
            for column in value.find_all(exp.Column)
        }
        if len(outer_aliases) != 1 or next(iter(outer_aliases)) not in _sources(query):
            raise _NotUnnested(
                (
                    "it stands in the SELECT list"
                    if item is not None
                    else "its value counts or need not be NULL over no row"
                )
                + ", so it needs a LEFT JOIN, but its correlation reads several tables or a table of a query further "
                "out"
            )
        outer_alias = next(iter(outer_aliases))
    # a column of the query moves into the query, where its alias must still name the same relation:
    for column in _free_columns(select, resolved):
        owner: exp.Select | None = _owner(column, resolved)
        alias_there: str = _alias_of(column, resolved)
        nearest: exp.Expr | None = query
        while nearest is not None and alias_there not in _sources(
            cast(exp.Select, nearest)
        ):
            nearest = nearest.parent_select
        # the qualifier written in the query names the nearest relation of that alias, which must be the owner:
        if nearest is not owner:
            raise _NotUnnested(
                f"the alias of {column.sql('duckdb')} names another table in the query around the subquery"
            )

    _check_star(query)

    # the names of the derived table and of its columns, which no name of the statement equals:
    taken: set[str] = {
        identifier.name.lower() for identifier in tree.find_all(exp.Identifier)
    }
    alias: str = _fresh("unnested", taken)
    for column in _free_columns(select, resolved):
        column.set("table", exp.to_identifier(_alias_of(column, resolved)))

    # without a correlation, each aggregate is an uncorrelated scalar subquery of its own:
    if not keys:
        # in parentheses, so that an output that is one aggregate has a parent to be replaced in:
        value: exp.Expr = exp.Paren(this=output.copy())
        for aggregate in _aggregates_of(value, None, resolved):
            body: exp.Select = select.copy()
            body.set("expressions", [aggregate.copy()])
            aggregate.replace(exp.Subquery(this=body))
        top.replace(value)
        return

    # the derived table: the keys and the aggregates, grouped by the keys:
    key_names: list[str] = []
    key_columns: list[exp.Expr] = []
    for columns in keys.values():
        key_names.append(_fresh(f"key_{len(key_names) + 1}", taken))
        key_columns.append(columns[0].copy())
    value_names: list[str] = []
    distinct_aggregates: dict[str, int] = {}
    for aggregate in aggregates:
        distinct_aggregates.setdefault(
            aggregate.sql("duckdb"), len(distinct_aggregates)
        )
    for _ in distinct_aggregates:
        value_names.append(_fresh(f"value_{len(value_names) + 1}", taken))
    derived: exp.Select = select.copy()
    derived.set(
        "expressions",
        [exp.alias_(column, name) for column, name in zip(key_columns, key_names)]
        + [
            exp.alias_(_aggregate_by_text(output, text).copy(), name)
            for text, name in zip(distinct_aggregates, value_names)
        ],
    )
    derived.set(
        "where",
        exp.Where(this=exp.and_(*inner_conjuncts)) if inner_conjuncts else None,
    )
    derived.set("group", exp.Group(expressions=[c.copy() for c in key_columns]))
    subquery: exp.Subquery = exp.Subquery(
        this=derived, alias=exp.TableAlias(this=exp.to_identifier(alias))
    )
    subquery.meta[_COLUMNS] = frozenset(key_names + value_names)

    # the value of the subquery, computed in the query from the columns of the derived table:
    value = exp.Paren(this=output.copy())
    for aggregate in _aggregates_of(value, None, resolved):
        reference: exp.Expr = exp.column(
            value_names[distinct_aggregates[aggregate.sql("duckdb")]], alias
        )
        if not inner_join and isinstance(aggregate, exp.Count):
            reference = exp.Coalesce(
                this=reference, expressions=[exp.Literal.number(0)]
            )
        aggregate.replace(reference)
    top.replace(value)

    # the join of the derived table on the keys:
    on: list[exp.Expr] = [
        exp.EQ(this=exp.column(name, alias), expression=outer_of[text].copy())
        for name, text in zip(key_names, keys)
    ]
    _expand_star(query)
    if inner_join:
        query.append("joins", exp.Join(this=subquery))
        query.set(
            "where",
            exp.Where(this=exp.and_(query.args["where"].this, *on, copy=False)),
        )
    else:
        assert outer_alias is not None
        _insert_left_join(query, outer_alias, subquery, exp.and_(*on))


def _unnest_semi_join(
    select: exp.Select, resolved: dict[int, str], tree: exp.Expr
) -> None:
    """Moves the body of a correlated EXISTS or IN subquery into a derived table and pulls its correlation above it.

    ``EXISTS (SELECT … FROM t, u WHERE inner AND correlated GROUP BY …)`` becomes ``EXISTS (SELECT * FROM (SELECT
    t.a AS col_1, … FROM t, u WHERE inner GROUP BY …) AS unnested_n WHERE correlated')``, where ``correlated'`` reads
    ``unnested_n.col_1`` for ``t.a``; ``x IN (SELECT y …)`` becomes ``x IN (SELECT unnested_n.col_2 FROM …)`` with
    ``y AS col_2`` in the derived table. The translation turns the subquery, which reads one relation, into a semi or
    anti edge with the correlated conjuncts as column pairs and residuals. A subquery that reads one table without
    grouping is translated as it is and stays.

    Pulling a conjunct above the body keeps the rows of the subquery for each row of the query: above a join it is a
    filter of the joined rows, and above GROUP BY it reads only group keys, so it keeps or drops whole groups.

    :param select: The SELECT of the subquery.
    :param resolved: The aliases that ``qualify`` found.
    :param tree: The statement, whose names the new names avoid.
    :raises _NotUnnested: If the subquery has a form that this rule does not cover.
    :raises ValueError: For ``t.*`` of several columns as the output of IN.
    """
    is_exists: bool = isinstance(select.find_ancestor(exp.Exists, exp.In), exp.Exists)
    output: exp.Expr = select.expressions[0].unalias().unnest()
    if not (
        select.args.get("joins")
        or any(select.args.get(key) for key in ("group", "having"))
        or (not is_exists and not isinstance(output, (exp.Column, exp.Star)))
    ):
        return
    # a * of IN is left to the translation, which counts its columns, except t.* of a table with several, which the
    # translation of a correlated subquery would refuse before it counts them:
    if not is_exists and (
        isinstance(output, exp.Star)
        or (isinstance(output, exp.Column) and isinstance(output.this, exp.Star))
    ):
        if isinstance(output, exp.Column) and isinstance(output.this, exp.Star):
            for item in _items(select):
                columns: frozenset[str] | None = item.meta.get(_COLUMNS)
                if (
                    item.alias_or_name.lower() == output.table.lower()
                    and columns
                    and len(columns) > 1
                ):
                    raise ValueError(
                        f"Subquery returns {len(columns)} columns - expected 1: {output.sql('duckdb')}"
                    )
        return
    query: exp.Select | None = select.parent_select
    assert query is not None
    for key, words in (("order", "ORDER BY"), ("limit", "LIMIT"), ("offset", "OFFSET")):
        if select.args.get(key):
            raise _NotUnnested(f"a correlated subquery with {words} is not unnested")
    distinct: exp.Expr | None = select.args.get("distinct")
    if distinct is not None and distinct.args.get("on") is not None:
        raise _NotUnnested("a correlated subquery with DISTINCT ON is not unnested")
    if any(
        inner is not select and not _is_derived_table(inner)
        for inner in select.find_all(exp.Select)
    ):
        raise _NotUnnested("the subquery holds a subquery of its own")
    group: exp.Expr | None = select.args.get("group")
    # without GROUP BY, an aggregate makes one row of all rows, whose value depends on the row of the query:
    if group is None and (
        select.args.get("having") is not None
        or any(e.find(exp.AggFunc) is not None for e in select.expressions)
    ):
        raise _NotUnnested(
            "the subquery aggregates all its rows, which depend on the row of the query; that needs the general "
            "unnesting with the domain of the query's values, which is not implemented yet"
        )
    if group is not None:
        if not all(isinstance(key, exp.Column) for key in group.expressions):
            raise _NotUnnested(
                "a GROUP BY item of the subquery is no column, e.g. a position, which the derived table would change"
            )
        having: exp.Expr | None = select.args.get("having")
        for column in [
            *group.find_all(exp.Column),
            *([] if having is None else having.find_all(exp.Column)),
        ]:
            if not _alias_of(column, resolved):
                raise _NotUnnested(
                    f"GROUP BY or HAVING of the subquery reads the output name {column.name}"
                )
        if any(
            isinstance(e, exp.Star)
            or (isinstance(e, exp.Column) and isinstance(e.this, exp.Star))
            for e in select.expressions
        ):
            raise _NotUnnested("the grouped subquery has * in its SELECT list")
    free: list[exp.Column] = _free_columns(select, resolved)
    for column in free:
        if _owner(column, resolved) is not query:
            raise _NotUnnested(
                f"{column.sql('duckdb')} reads a query further out than the one around the subquery"
            )
    where: exp.Expr | None = select.args.get("where")
    correlated: list[exp.Expr] = []
    inner_conjuncts: list[exp.Expr] = []
    for conjunct in _conjuncts(None if where is None else where.this):
        if any(_is_inside(column, conjunct) for column in free):
            correlated.append(conjunct)
        else:
            inner_conjuncts.append(conjunct)
    for column in free:
        if not any(_is_inside(column, conjunct) for conjunct in correlated):
            raise _NotUnnested(
                f"{column.sql('duckdb')} reads the query outside of the subquery's WHERE"
            )
    outer_aliases: set[str] = {_alias_of(column, resolved) for column in free}
    if is_exists:
        if len(outer_aliases) != 1:
            raise _NotUnnested(
                f"its correlation reads the tables {', '.join(sorted(outer_aliases))} of the query; EXISTS may read "
                "one of them"
            )
        if not any(
            isinstance(conjunct, exp.EQ)
            and {type(conjunct.this.unnest()), type(conjunct.expression.unnest())}
            == {exp.Column}
            and sum(
                any(side.unnest() is f for f in free)
                for side in (conjunct.this, conjunct.expression)
            )
            == 1
            for conjunct in correlated
        ):
            raise _NotUnnested(
                "its correlation has no equality of a column of the subquery with a column of the query"
            )
    else:
        operand: exp.Expr = cast(exp.In, select.find_ancestor(exp.In)).this.unnest()
        if not isinstance(operand, exp.Column) or outer_aliases != {
            _alias_of(operand, resolved)
        }:
            raise _NotUnnested(
                "its correlation reads another table of the query than that of the left side of IN"
            )
    # the columns of the subquery's own tables that the correlated conjuncts read, which the derived table gives:
    inner_columns: dict[str, exp.Column] = {}
    for conjunct in correlated:
        if conjunct.find(exp.AggFunc, exp.Select) is not None:
            raise _NotUnnested(
                f"the correlated conjunct {conjunct.sql('duckdb')} holds an aggregate or a subquery"
            )
        for column in conjunct.find_all(exp.Column):
            if any(column is f for f in free):
                continue
            if _owner(column, resolved) is not select:
                raise _NotUnnested(
                    f"{column.sql('duckdb')} could not be resolved for the unnesting"
                )
            inner_columns.setdefault(
                f"{_alias_of(column, resolved)}.{column.name.lower()}", column
            )
    # above GROUP BY, a conjunct may read only the group keys:
    if group is not None:
        keys: set[str] = {
            f"{_alias_of(key, resolved)}.{key.name.lower()}"
            for key in group.expressions
            if isinstance(key, exp.Column)
        }
        for text, column in inner_columns.items():
            if text not in keys:
                raise _NotUnnested(
                    f"the correlation reads {column.sql('duckdb')}, which is no GROUP BY key; that needs the general "
                    "unnesting with the domain of the query's values, which is not implemented yet"
                )
    if not _is_connected(select, inner_conjuncts, resolved):
        raise _NotUnnested(
            "without its correlation, the tables of the subquery are joined by no equality, a cross product"
        )

    # the names of the derived table and of its columns, which no name of the statement equals:
    taken: set[str] = {
        identifier.name.lower() for identifier in tree.find_all(exp.Identifier)
    }
    alias: str = _fresh("unnested", taken)
    names: dict[str, str] = {
        text: _fresh(f"col_{number}", taken)
        for number, text in enumerate(inner_columns, start=1)
    }
    outputs: list[exp.Expr] = [
        exp.alias_(column.copy(), names[text]) for text, column in inner_columns.items()
    ]
    output_name: str | None = None
    kept: list[str] = []
    if not is_exists:
        output_name = _fresh(f"col_{len(names) + 1}", taken)
        outputs.append(exp.alias_(output.copy(), output_name))
    elif group is not None:
        # EXISTS reads no output, but the outputs of a grouped SELECT must be group keys or aggregates:
        for expression in select.expressions:
            kept.append(_fresh(f"col_{len(names) + len(kept) + 1}", taken))
            outputs.append(exp.alias_(expression.unalias().copy(), kept[-1]))
    derived: exp.Select = select.copy()
    derived.set("expressions", outputs)
    derived.set(
        "where",
        (
            exp.Where(this=exp.and_(*(c.copy() for c in inner_conjuncts)))
            if inner_conjuncts
            else None
        ),
    )
    subquery: exp.Subquery = exp.Subquery(
        this=derived, alias=exp.TableAlias(this=exp.to_identifier(alias))
    )
    subquery.meta[_COLUMNS] = frozenset(
        [*names.values(), *kept, *([output_name] if output_name else [])]
    )

    # the correlated conjuncts above the derived table, each reading its columns and the qualified columns of the query:
    for column in free:
        column.set("table", exp.to_identifier(_alias_of(column, resolved)))
    pulled: list[exp.Expr] = []
    for conjunct in correlated:
        copy: exp.Expr = conjunct.copy()
        for column in list(copy.find_all(exp.Column)):
            text = f"{_alias_of(column, resolved)}.{column.name.lower()}"
            if column.meta.get(_NUMBER) is not None and any(
                column.meta.get(_NUMBER) == f.meta.get(_NUMBER) for f in free
            ):
                continue
            column.replace(exp.column(names[text], alias))
        pulled.append(copy)
    rewritten: exp.Select = exp.select(
        exp.column(output_name, alias) if output_name else exp.Star()
    ).from_(subquery)
    rewritten.set("where", exp.Where(this=exp.and_(*pulled)))
    select.replace(rewritten)


def _is_derived_table(select: exp.Select) -> bool:
    """Whether a SELECT is the query of an item of FROM, maybe in several parentheses, also as a SELECT of a set
    operation there.

    :param select: A SELECT of the tree.
    :return: True for the inner SELECT of ``FROM (SELECT …) AS t`` and for both of ``FROM (SELECT … UNION SELECT …)
        AS t``.
    """
    top: exp.Expr = select
    while isinstance(top.parent, (exp.Subquery, exp.SetOperation)):
        top = top.parent
    return top is not select and isinstance(top.parent, (exp.From, exp.Join))


def _aggregates_of(
    output: exp.Expr, select: exp.Select | None, resolved: dict[int, str]
) -> list[exp.Expr]:
    """The aggregates of the output of a subquery, which the derived table computes.

    :param output: The output, without its name.
    :param select: The subquery whose output is checked, or None to only list the aggregates.
    :param resolved: The aliases that ``qualify`` found.
    :return: The outermost aggregates, in the order of the output.
    :raises _NotUnnested: If ``select`` is given and the output has no aggregate, one other than ``count``, ``sum``,
        ``avg``, ``min`` and ``max``, an aggregate that reads only columns of the queries around (which belongs to the
        query in SQL), a column of the subquery outside of an aggregate, or a subquery.
    """
    aggregates: list[exp.Expr] = [
        node
        for node in output.find_all(exp.AggFunc)
        if not isinstance(node.find_ancestor(exp.AggFunc, exp.Select), exp.AggFunc)
    ]
    if select is None:
        return aggregates
    if output.find(exp.Select) is not None:
        raise _NotUnnested("the output of the subquery holds a subquery")
    if not aggregates:
        raise _NotUnnested(
            "the subquery has no aggregate, so it may give several rows, which only an error reports"
        )
    free: list[exp.Column] = _free_columns(select, resolved)
    for aggregate in aggregates:
        if not isinstance(aggregate, _AGGREGATES):
            raise _NotUnnested(
                f"the aggregate {aggregate.sql('duckdb')} is not unnested"
            )
        columns: list[exp.Column] = [
            c
            for c in aggregate.find_all(exp.Column)
            if not isinstance(c.this, exp.Star)
        ]
        if any(any(c is f for f in free) for c in columns):
            raise _NotUnnested(
                f"the aggregate {aggregate.sql('duckdb')} reads a column of the query"
            )
    for column in output.find_all(exp.Column):
        if column.find_ancestor(exp.AggFunc) is None and not any(
            column is f for f in free
        ):
            raise _NotUnnested(
                f"{column.sql('duckdb')} of the subquery stands outside of an aggregate"
            )
    return aggregates


def _aggregate_by_text(output: exp.Expr, text: str) -> exp.Expr:
    """The first aggregate of an output that is written as a text.

    :param output: The output of the subquery.
    :param text: The aggregate in DuckDB's dialect.
    :return: The aggregate.
    """
    return next(
        node for node in output.find_all(exp.AggFunc) if node.sql("duckdb") == text
    )


def _correlations(
    select: exp.Select, resolved: dict[int, str]
) -> tuple[list[_Correlation], list[exp.Expr]]:
    """Sorts the conjuncts of the WHERE of a subquery into correlations and conjuncts over its own tables.

    :param select: The SELECT of the subquery.
    :param resolved: The aliases that ``qualify`` found.
    :return: The correlations and the other conjuncts, each in the order of WHERE.
    :raises _NotUnnested: For a conjunct that reads a column of a query around and is no equality of a column of the
        subquery's tables with a value over columns of the queries around only.
    """
    free: list[exp.Column] = _free_columns(select, resolved)
    own: list[str] = _sources(select)
    correlations: list[_Correlation] = []
    others: list[exp.Expr] = []
    where: exp.Expr | None = select.args.get("where")
    for conjunct in _conjuncts(None if where is None else where.this):
        columns: list[exp.Column] = list(conjunct.find_all(exp.Column))
        if not any(any(c is f for f in free) for c in columns):
            others.append(conjunct.copy())
            continue
        correlation: _Correlation | None = None
        if isinstance(conjunct, exp.EQ):
            for inner, outer in (
                (conjunct.this, conjunct.expression),
                (conjunct.expression, conjunct.this),
            ):
                inner = inner.unnest()
                outer = outer.unnest()
                if (
                    isinstance(inner, exp.Column)
                    and _alias_of(inner, resolved) in own
                    and isinstance(outer, exp.Column)
                    and any(outer is f for f in free)
                ):
                    correlation = _Correlation(inner, outer)
                    break
        if correlation is None:
            raise _NotUnnested(
                f"its correlation {conjunct.sql('duckdb')} is no equality of a column of the subquery with a column of "
                "the query"
            )
        correlations.append(correlation)
    return correlations, others


def _is_connected(
    select: exp.Select, conjuncts: list[exp.Expr], resolved: dict[int, str]
) -> bool:
    """Whether the tables of a subquery are joined, without its correlation, by explicit joins or equalities.

    :param select: The SELECT of the subquery.
    :param conjuncts: The conjuncts of its WHERE without the correlation.
    :param resolved: The aliases that ``qualify`` found.
    :return: True if every item of FROM is reached from the first one by a JOIN … ON or an equality of two columns.
    """
    aliases: list[str] = _sources(select)
    group: dict[str, str] = {alias: alias for alias in aliases}

    def root(alias: str) -> str:
        """The representative of the group of an alias."""
        while group[alias] != alias:
            alias = group[alias]
        return alias

    def link(first: str, second: str) -> None:
        """Puts two aliases into one group."""
        group[root(first)] = root(second)

    # an explicit join (not a comma) joins its table to the item before it:
    for join, alias in zip(select.args.get("joins") or [], aliases[1:]):
        if not is_comma(join):
            link(alias, aliases[aliases.index(alias) - 1])
    for conjunct in conjuncts:
        if isinstance(conjunct, exp.EQ):
            sides: list[exp.Expr] = [
                conjunct.this.unnest(),
                conjunct.expression.unnest(),
            ]
            if all(isinstance(side, exp.Column) for side in sides):
                first, second = (
                    _alias_of(cast(exp.Column, side), resolved) for side in sides
                )
                if first in group and second in group:
                    link(first, second)
    return len({root(alias) for alias in aliases}) == 1


def nullable_aliases(select: exp.Select) -> set[str]:
    """The aliases of the tables that an outer join of FROM pads with NULL.

    :param select: The SELECT statement, whose SEMI and ANTI JOINs are detached.
    :return: The right table of every LEFT JOIN, the tables of the FROM item before every RIGHT JOIN, and both of
        those of every FULL JOIN.
    """
    nullable: set[str] = set()
    # the aliases of the tables of the current FROM item:
    item: list[str] = [select.args["from_"].this.alias_or_name]
    for join in select.args.get("joins") or []:
        alias: str = join.this.alias_or_name
        side: str = str(join.args.get("side") or "").upper()
        if is_comma(join):
            # a table after a comma starts a new FROM item:
            item = [alias]
            continue
        if side in ("LEFT", "FULL"):
            nullable.add(alias)
        if side in ("RIGHT", "FULL"):
            nullable.update(item)
        item.append(alias)
    return nullable


def is_comma(join: exp.Join) -> bool:
    """Whether a join of FROM is a table after a comma, which starts a new FROM item.

    :param join: The join.
    :return: True for ``, t``; False for every explicit JOIN, also ``CROSS JOIN t``.
    """
    return [
        key for key, value in join.args.items() if value not in (None, False, [])
    ] == ["this"]


def _select_item_of(top: exp.Subquery, query: exp.Select | None) -> exp.Expr | None:
    """The item of the SELECT list of the query around a subquery that holds the subquery, if it stands there.

    :param top: The outermost parentheses of the subquery.
    :param query: The SELECT around it.
    :return: The item, e.g. ``(SELECT …) AS n`` or ``c.id + (SELECT …) AS n``; None if the subquery stands elsewhere.
    """
    node: exp.Expr = top
    while node.parent is not None and node.parent is not query:
        node = node.parent
    if node.parent is query and node.arg_key == "expressions":
        return node
    return None


def _rejects_null(top: exp.Subquery, where: exp.Where) -> bool:
    """Whether a NULL value of a subquery drops the row: the subquery is an operand of a comparison, maybe inside
    arithmetic, and the comparison a conjunct of WHERE.

    :param top: The outermost parentheses of the subquery.
    :param where: The WHERE that holds it.
    :return: True if a row whose subquery is NULL never passes WHERE.
    """
    node: exp.Expr = top
    while isinstance(node.parent, _ARITHMETIC):
        node = node.parent
    comparison: exp.Expr | None = node.parent
    if not isinstance(comparison, _COMPARISONS):
        return False
    node = comparison
    while isinstance(node.parent, (exp.And, exp.Paren)):
        node = node.parent
    return node.parent is where


def _is_strict(output: exp.Expr) -> bool:
    """Whether the output of a subquery is NULL whenever one of its aggregates is: only arithmetic over aggregates,
    columns and constants.

    :param output: The output, without its name.
    :return: True if every node outside the aggregates is arithmetic, a column, a constant or an aggregate.
    """
    for node in output.walk(prune=lambda n: isinstance(n, exp.AggFunc)):
        if not isinstance(
            node, (*_ARITHMETIC, exp.AggFunc, exp.Column, exp.Literal, exp.Identifier)
        ):
            return False
    return True


def _fresh(name: str, taken: set[str]) -> str:
    """A name that the statement does not use, which it then uses.

    :param name: The name wanted, e.g. ``unnested``; ``unnested`` gets ``_1``, ``_2``, …, any other ``_`` appended.
    :param taken: The names of the statement, lower-case; the new name is added.
    :return: The name.
    """
    candidate: str = name
    if name == "unnested":
        number: int = 1
        candidate = f"{name}_{number}"
        while candidate in taken:
            number += 1
            candidate = f"{name}_{number}"
    while candidate in taken:
        candidate += "_"
    taken.add(candidate)
    return candidate


def _check_star(query: exp.Select) -> None:
    """Refuses a ``*`` of the SELECT list that :func:`_expand_star` cannot expand.

    :param query: The SELECT that the derived table is joined to.
    :raises _NotUnnested: For a ``*`` with EXCLUDE, REPLACE or RENAME, and in the statement for a ``*`` over several
        relations next to other outputs, whose DuckDB names the checks of the SQL text could no longer tell apart.
    """
    stars: list[exp.Star] = [e for e in query.expressions if isinstance(e, exp.Star)]
    if any(any(star.args.values()) for star in stars):
        raise _NotUnnested("the query's * has EXCLUDE, REPLACE or RENAME")
    if (
        stars
        and query.parent_select is None
        and len(_visible_aliases(query)) > 1
        and len(query.expressions) > 1
    ):
        raise _NotUnnested(
            "the query has * over several tables next to other outputs; write the columns instead of *"
        )


def _visible_aliases(query: exp.Select) -> list[str]:
    """The aliases of the items of FROM that ``*`` reads, i.e. without the tables of SEMI and ANTI JOINs.

    :param query: The SELECT.
    :return: The aliases, in order.
    """
    return [
        item.alias_or_name
        for item in [query.args["from_"].this]
        + [
            join.this
            for join in query.args.get("joins") or []
            if str(join.args.get("kind") or "").upper() not in ("SEMI", "ANTI")
        ]
    ]


def _expand_star(query: exp.Select) -> None:
    """Replaces a ``*`` of the SELECT list by ``a.*, b.*, …`` over the items of FROM, before a derived table joins it.

    :param query: The SELECT that the derived table is joined to, checked by :func:`_check_star`.
    """
    aliases: list[str] = _visible_aliases(query)
    expressions: list[exp.Expr] = []
    for expression in query.expressions:
        if not isinstance(expression, exp.Star):
            expressions.append(expression)
            continue
        expressions.extend(
            exp.Column(this=exp.Star(), table=exp.to_identifier(alias))
            for alias in aliases
        )
    query.set("expressions", expressions)


def _insert_left_join(
    query: exp.Select, alias: str, subquery: exp.Subquery, on: exp.Expr
) -> None:
    """Joins a derived table by ``LEFT JOIN … ON`` at the end of the FROM item that holds a relation.

    :param query: The SELECT.
    :param alias: The lower-case alias of the relation.
    :param subquery: The derived table, with its alias.
    :param on: The condition.
    """
    joins: list[exp.Join] = list(query.args.get("joins") or [])
    # the position after the last join of the FROM item of the relation; a comma starts a new item:
    items: list[exp.Expr] = [query.args["from_"].this] + [j.this for j in joins]
    position: int = next(
        index for index, item in enumerate(items) if item.alias_or_name.lower() == alias
    )
    end: int = position
    while end < len(joins) and not is_comma(joins[end]):
        end += 1
    joins.insert(end, exp.Join(this=subquery, side="LEFT", on=on))
    query.set("joins", joins)
