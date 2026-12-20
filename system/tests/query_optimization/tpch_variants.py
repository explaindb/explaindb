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
"""Variants of a query with other constants in its WHERE clause, like TPC-H's substitution parameters.

TPC-H runs each query with other constants. :func:`parameter_variant` makes such a variant of a query text at run
time, so no constant of TPC-H is written into this repository. It replaces every constant of the WHERE clause:

- a **date** (``CAST('1990-01-01' AS DATE)``) by a neighbouring date: all dates of the query move by the same number
  of days, drawn once from [-365, 365], so a range such as ``d <= x < d + 1 year`` keeps its length;
- a **number** by a neighbouring number: it moves by k steps, k drawn from [-2, 2] for each number, where a step is one
  unit of its last digit (1 for ``5``, 0.01 for ``1.50``), so DuckDB gives it the same type;
- a **string** compared with ``=``, ``<>`` or ``IN`` to a column by a value of that column in the data, drawn from its
  distinct values other than NULL.

Everything else stays as it is: other strings (e.g. a LIKE pattern), the parameters of a type (``DECIMAL(10, 2)``),
the constants of the SELECT list and the LIMIT. A seed makes every variant the same in each run.
"""

import datetime
import random
from decimal import Decimal
from typing import Any

import duckdb
import sqlglot
from sqlglot import exp

#: the largest shift of the dates, in days:
MAX_DAYS: int = 365

#: the largest move of a number, in steps:
MAX_STEPS: int = 2


def parameter_variant(
    text: str, connection: duckdb.DuckDBPyConnection, seed: int
) -> str:
    """A variant of a query with other constants in its WHERE clause, chosen as the module docstring describes.

    :param text: The query, in DuckDB's dialect.
    :param connection: A DuckDB connection holding the tables of the query, whose data the strings are drawn from.
    :param seed: The seed of the random choices; the same seed gives the same variant.
    :return: The variant, in DuckDB's dialect.
    """
    random_choices: random.Random = random.Random(seed)
    tree: exp.Expr = sqlglot.parse_one(text, read="duckdb")
    where: exp.Expr | None = tree.args.get("where")
    if where is None:
        return tree.sql("duckdb")
    tables: list[str] = [table.name for table in tree.find_all(exp.Table)]
    days: int = random_choices.randint(-MAX_DAYS, MAX_DAYS)

    # the literals are listed first, as replacing them while walking the tree would change the walk:
    for literal in list(where.find_all(exp.Literal)):
        if literal.find_ancestor(exp.DataType) is not None:
            continue
        if literal.is_number:
            steps: int = random_choices.randint(-MAX_STEPS, MAX_STEPS)
            literal.replace(_moved_number(literal, steps))
        elif _is_date(literal):
            literal.replace(_shifted_date(literal, days))
        else:
            column: exp.Column | None = _compared_column(literal)
            if column is not None:
                values: list[Any] = _distinct_values(connection, column.name, tables)
                if values:
                    value: Any = random_choices.choice(values)
                    literal.replace(exp.Literal.string(str(value)))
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


def _distinct_values(
    connection: duckdb.DuckDBPyConnection, column: str, tables: list[str]
) -> list[Any]:
    """The distinct values of a column in DuckDB, other than NULL, in ascending order.

    :param connection: The DuckDB connection.
    :param column: The name of the column.
    :param tables: The tables of the query; the first one with the column is read.
    :return: The values; empty if no table of the query has the column.
    """
    for table in tables:
        names: list[str] = [
            row[0] for row in connection.execute(f"DESCRIBE {table}").fetchall()
        ]
        if column in names:
            return [
                value
                for (value,) in connection.execute(
                    f"SELECT DISTINCT {column} FROM {table} "
                    f"WHERE {column} IS NOT NULL ORDER BY {column}"
                ).fetchall()
            ]
    return []
