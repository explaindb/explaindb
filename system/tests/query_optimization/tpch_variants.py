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
"""Variants of a query with other constants in its WHERE and HAVING clauses, like TPC-H's substitution parameters.

TPC-H runs each query with other constants. :func:`parameter_variant` makes such a variant of a query text at run
time, so no constant of TPC-H is written into this repository. It replaces every constant of every WHERE and HAVING
clause of the query, also of those in derived tables, common table expressions and subqueries:

- a **date** (``CAST('1990-01-01' AS DATE)``) by a neighbouring date: all dates of the query move by the same number
  of days, drawn once from [-365, 365], so a range such as ``d <= x < d + 1 year`` keeps its length;
- a **number** by a neighbouring number: it moves by k steps, k drawn from [-2, 2] for each number, where a step is one
  unit of its last digit (1 for ``5``, 0.01 for ``1.50``), so DuckDB gives it the same type;
- a **string** compared with ``=``, ``<>`` or ``IN`` to a column by a value of that column in the data, drawn from its
  distinct values other than NULL. A column of a derived table or a common table expression is followed to the column
  of a table it copies, also when a list of column names after its alias renames it; if it is computed or may come
  from a ``*``, the string stays. Equal strings compared with the same column get the same
  value, as a query that names one constant twice, e.g. in a subquery, means the same one.

Everything else stays as it is: other strings (e.g. a LIKE pattern), the parameters of a type (``DECIMAL(10, 2)``),
of an ``INTERVAL`` or of a ``substring`` (the country code of TPC-H Q22 is ``substring(c_phone, 1, 2)``), and every
constant outside the WHERE and HAVING clauses, e.g. of the outermost SELECT list, of a
join condition after ON or of a GROUP BY, ORDER BY or LIMIT, also of a subquery inside a WHERE. A seed makes every
variant the same in each run.
"""

import datetime
import random
from decimal import Decimal
from typing import Any

import duckdb
import sqlglot
from sqlglot import exp
from sqlglot.optimizer.scope import Scope, build_scope

#: the largest shift of the dates, in days:
MAX_DAYS: int = 365

#: the largest move of a number, in steps:
MAX_STEPS: int = 2


def parameter_variant(
    text: str, connection: duckdb.DuckDBPyConnection, seed: int
) -> str:
    """A variant of a query with other constants in its WHERE and HAVING clauses, chosen as the module docstring
    describes.

    :param text: The query, in DuckDB's dialect.
    :param connection: A DuckDB connection holding the tables of the query, whose data the strings are drawn from.
    :param seed: The seed of the random choices; the same seed gives the same variant.
    :return: The variant, in DuckDB's dialect.
    """
    random_choices: random.Random = random.Random(seed)
    tree: exp.Expr = sqlglot.parse_one(text, read="duckdb")
    days: int = random_choices.randint(-MAX_DAYS, MAX_DAYS)
    data: _TableData = _TableData(connection)
    # the scope of each SELECT, i.e. the tables, derived tables and common table expressions it reads:
    root: Scope | None = build_scope(tree)
    scopes: dict[int, Scope] = (
        {}
        if root is None
        else {id(scope.expression): scope for scope in root.traverse()}
    )
    # the new value of each string compared with a column, by table, column and old value:
    drawn: dict[tuple[str, str, str], str] = {}

    # the literals are listed first, as replacing them while walking the tree would change the walk; a literal is
    # replaced if the nearest clause around it is a WHERE or a HAVING, not e.g. the LIMIT of a subquery in a WHERE;
    # the number of `INTERVAL (3) MONTH` stays (sqlglot reads `INTERVAL 3 MONTH` as the string '3', which stays anyway):
    literals: list[exp.Literal] = [
        literal
        for literal in tree.find_all(exp.Literal)
        if isinstance(
            literal.find_ancestor(
                exp.Where,
                exp.Having,
                exp.Join,
                exp.Group,
                exp.Order,
                exp.Limit,
                exp.Offset,
            ),
            (exp.Where, exp.Having),
        )
        and literal.find_ancestor(exp.DataType, exp.Interval, exp.Substring) is None
    ]
    for literal in literals:
        if literal.is_number:
            steps: int = random_choices.randint(-MAX_STEPS, MAX_STEPS)
            literal.replace(_moved_number(literal, steps))
        elif _is_date(literal):
            literal.replace(_shifted_date(literal, days))
        else:
            column: exp.Column | None = _compared_column(literal)
            select: exp.Select | None = literal.find_ancestor(exp.Select)
            if column is None or select is None or id(select) not in scopes:
                continue
            base: tuple[str, str] | None = _base_column(
                column, scopes[id(select)], data
            )
            if base is None:
                continue
            key: tuple[str, str, str] = (*base, literal.this)
            if key not in drawn:
                values: list[Any] = data.distinct_values(*base)
                if not values:
                    continue
                drawn[key] = str(random_choices.choice(values))
            literal.replace(exp.Literal.string(drawn[key]))
    return tree.sql("duckdb")


def _is_date(literal: exp.Literal) -> bool:
    """Whether a literal is the string of a date, i.e. the operand of ``CAST(… AS DATE)``.

    :param literal: The literal.
    :return: True for ``'1990-01-01'`` in ``CAST('1990-01-01' AS DATE)``.
    """
    parent: exp.Expr | None = literal.parent
    return (
        literal.is_string
        and isinstance(parent, exp.Cast)
        and parent.to.is_type(exp.DataType.Type.DATE)
    )


def _shifted_date(literal: exp.Literal, days: int) -> exp.Literal:
    """The string of a date shifted by a number of days.

    :param literal: The string of the date, e.g. ``'1990-01-01'``.
    :param days: The number of days, negative for an earlier date.
    :return: The string of the shifted date, e.g. ``'1990-01-03'`` for 2 days.
    """
    date: datetime.date = datetime.date.fromisoformat(literal.this)
    return exp.Literal.string((date + datetime.timedelta(days=days)).isoformat())


def _moved_number(literal: exp.Literal, steps: int) -> exp.Expr:
    """A number literal moved by a number of steps of one unit of its last digit.

    :param literal: The number, e.g. ``1.50``.
    :param steps: The number of steps, negative for a smaller number.
    :return: The moved number with as many decimal places, e.g. ``1.52`` for 2 steps; a negative one is a literal
        under a unary minus, as sqlglot writes it.
    """
    value: Decimal = Decimal(literal.this)
    # the exponent of a finite number is an int (only NaN and infinity have a letter):
    exponent: int | str = value.as_tuple().exponent
    assert isinstance(exponent, int)
    step: Decimal = Decimal(1).scaleb(exponent)
    # "f" writes the digits without an exponent, as in the original literal:
    return exp.Literal.number(format(value + steps * step, "f"))


def _compared_column(literal: exp.Literal) -> exp.Column | None:
    """The column a string literal is compared with by ``=``, ``<>`` or ``IN``, if any.

    :param literal: The literal.
    :return: The column of ``column = 'x'``, ``'x' <> column`` or ``column IN ('x', 'y')``, else None.
    """
    parent: exp.Expr | None = literal.parent
    if not literal.is_string:
        return None
    if isinstance(parent, (exp.EQ, exp.NEQ)):
        other: exp.Expr = parent.expression if parent.this is literal else parent.this
        return other if isinstance(other, exp.Column) else None
    if isinstance(parent, exp.In) and isinstance(parent.this, exp.Column):
        return parent.this
    return None


class _TableData:
    """The column names and the distinct values of the tables in DuckDB, each asked for once."""

    def __init__(self, connection: duckdb.DuckDBPyConnection) -> None:
        """Remembers the connection; nothing is asked yet.

        :param connection: The DuckDB connection holding the tables.
        """
        self.connection: duckdb.DuckDBPyConnection = connection
        self.names: dict[str, set[str]] = {}
        self.values: dict[tuple[str, str], list[Any]] = {}

    def columns(self, table: str) -> set[str]:
        """The names of the columns of a table, in lower case.

        :param table: The name of the table.
        :return: The names of its columns.
        """
        if table not in self.names:
            self.names[table] = {
                row[0].lower()
                for row in self.connection.execute(f"DESCRIBE {table}").fetchall()
            }
        return self.names[table]

    def distinct_values(self, table: str, column: str) -> list[Any]:
        """The distinct values of a column of a table, other than NULL, in ascending order.

        :param table: The name of the table.
        :param column: The name of the column.
        :return: The values.
        """
        if (table, column) not in self.values:
            self.values[(table, column)] = [
                value
                for (value,) in self.connection.execute(
                    f"SELECT DISTINCT {column} FROM {table} "
                    f"WHERE {column} IS NOT NULL ORDER BY {column}"
                ).fetchall()
            ]
        return self.values[(table, column)]


def _base_column(
    column: exp.Column, scope: Scope, data: _TableData
) -> tuple[str, str] | None:
    """The table and the column of the data that a column of a query reads, through derived tables and common table
    expressions.

    The column is looked up in the tables, derived tables and common table expressions the SELECT of the scope reads,
    by its table name or alias if it has one; the outputs of a derived table or a common table expression are named by
    the list of column names after its alias, if there is one. If none of them has it and the SELECT is a subquery, it
    is a column of the enclosing query (a correlated subquery) and is looked up there; a derived table or a common
    table expression reads no columns of the enclosing query. Names are compared in lower case, as DuckDB does.

    :param column: The column, e.g. ``n1.n_name`` or ``nation``.
    :param scope: The scope of the SELECT the column appears in.
    :param data: The tables in DuckDB.
    :return: The table and the column, e.g. ``('nation', 'n_name')``; None if a derived table or common table
        expression computes the column, e.g. ``extract(year FROM o_orderdate) AS o_year``, reads it from a UNION,
        may give it through ``*``, or if nothing the query reads has it.
    """
    name: str = column.name.lower()
    current: Scope | None = scope
    while current is not None:
        for alias, (_, source) in current.selected_sources.items():
            if column.table and alias.lower() != column.table.lower():
                continue
            if isinstance(source, exp.Table) and source.name:
                if name in data.columns(source.name):
                    return source.name, name
            elif isinstance(source, Scope):
                query: exp.Expr = source.expression
                outputs: list[exp.Expr] = (
                    query.selects if isinstance(query, exp.Selectable) else []
                )
                if any(output.is_star for output in outputs):
                    # the columns of a `*` are not followed, so the string stays:
                    return None
                # a list of column names after the alias, e.g. `AS d(color, k)`, renames the outputs by position:
                renamed: list[str] = (
                    [] if query.parent is None else query.parent.alias_column_names
                )
                for position, output in enumerate(outputs):
                    output_name: str = (
                        renamed[position]
                        if position < len(renamed)
                        else output.alias_or_name
                    )
                    if output_name.lower() == name:
                        # a copied column is followed into the derived table, a computed one or a UNION is not:
                        copied: exp.Expr = output.unalias()
                        if isinstance(copied, exp.Column) and isinstance(
                            query, exp.Select
                        ):
                            return _base_column(copied, source, data)
                        return None
        current = current.parent if current.is_subquery else None
    return None
