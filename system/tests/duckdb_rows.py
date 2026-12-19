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

# Test helpers follow unittest's camelCase names (assertSameRows), so pylint's naming check is relaxed here.
# pylint: disable=invalid-name
"""Runs a plan in both execution modes and compares its rows with DuckDB's, exactly unless a test asks otherwise.

Every value must have DuckDB's type and value; a ``Decimal`` also its exponent (the scale) and sign, a ``float`` its
sign. A test that compares an average of DuckDB passes a relative tolerance, usually :data:`REL_TOL`, for a ``float``
(a DOUBLE): DuckDB divides in C++'s ``long double``, which is wider than a ``float`` on x86-64 Linux and the same on
Apple Silicon, so its average can differ in the last bits between machines. A NaN or an infinity must be the same
exactly.

This module holds no tests itself: its name does not start with ``test``, so ``unittest discover`` does not collect
it.
"""

import math
import tempfile
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import duckdb

from system.query_processing.operators import Collect
from system.tests.query_processing.plan_descriptions import (
    Relations,
    Row,
    interpret,
    run_code,
    store_relations,
)
from system.tests.query_processing.test_arithmetic import ArithmeticTestCase

#: the relative tolerance of a DOUBLE average of DuckDB; it covers a few roundings of a 38-digit average on either
#: machine:
REL_TOL: float = 1e-12


def query_dicts(
    connection: duckdb.DuckDBPyConnection, sql: str
) -> list[dict[str, Any]]:
    """Runs a query in DuckDB and returns its rows as dicts from column names to values.

    :param connection: The connection to DuckDB.
    :param sql: The query.
    :return: The rows, in the order of the query.
    """
    cursor: duckdb.DuckDBPyConnection = connection.execute(sql)
    assert cursor.description is not None
    names: list[str] = [column[0] for column in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


def _cell_key(value: Any) -> tuple[Any, ...]:
    """A key of one value that orders values of any type: ``None`` first, then by the name of the type, then by value.

    Values of different types are never compared with each other. A ``Decimal`` is ordered by its value, exponent
    and sign, so ``1.0`` and ``1.00`` get different keys, a ``float`` by its value and sign, so ``-0.0`` and ``0.0``
    do; a NaN gets a bucket after all other values of its type, since it compares with nothing.

    :param value: A value of a row.
    :return: The key.
    """
    if value is None:
        return (0,)
    if isinstance(value, Decimal):
        if value.is_nan():
            return (1, "Decimal", 1)
        return (1, "Decimal", 0, value, value.as_tuple().exponent, value.is_signed())
    if isinstance(value, float):
        if math.isnan(value):
            return (1, "float", 1)
        return (1, "float", 0, value, math.copysign(1.0, value))
    return (1, type(value).__name__, 0, value)


def row_key(row: Row) -> tuple[tuple[Any, ...], tuple[tuple[Any, ...], ...]]:
    """A key of a row that sorts the rows of a plan and DuckDB's alike, although their DOUBLE values may differ.

    The rows are ordered first by their exact values (every ``float`` counts as equal there), then by their ``float``
    values. Two rows that agree in their exact values thus keep their order on both sides unless their ``float``
    values are closer than the tolerance, which the tests avoid.

    :param row: A row.
    :return: The key: the keys of the exact values, then the keys of the ``float`` values.
    """
    exact: tuple[Any, ...] = tuple(
        (1, "float") if isinstance(value, float) else _cell_key(value) for value in row
    )
    floats: tuple[tuple[Any, ...], ...] = tuple(
        _cell_key(value) for value in row if isinstance(value, float)
    )
    return exact, floats


class DuckDBRowsTestCase(ArithmeticTestCase):
    """Runs plans in both execution modes and compares their rows with DuckDB's."""

    def run_both(
        self, make_plan: Callable[[str], Collect], relations: Relations
    ) -> list[tuple[str, list[Row]]]:
        """Runs a plan over the stored relations once interpreted and once compiled.

        :param make_plan: Builds a fresh plan whose scans read ``<relation>.pkl`` in the given folder.
        :param relations: The tuples of each relation, by relation name.
        :return: The mode with its rows, for both modes.
        """
        with tempfile.TemporaryDirectory() as folder:
            store_relations(relations, folder)
            return [
                ("interpreted", interpret(make_plan(folder))),
                ("compiled", run_code(make_plan(folder).compile())),
            ]

    def errors_of_both(
        self,
        make_plan: Callable[[str], Collect],
        relations: Relations,
        error: type[Exception],
    ) -> list[tuple[str, str]]:
        """Runs a plan over the stored relations once interpreted and once compiled, and asserts that each run raises.

        :param make_plan: Builds a fresh plan whose scans read ``<relation>.pkl`` in the given folder.
        :param relations: The tuples of each relation, by relation name.
        :param error: The exception each run must raise.
        :return: The mode with the message of its exception, for both modes.
        """
        with tempfile.TemporaryDirectory() as folder:
            store_relations(relations, folder)
            with self.assertRaises(error) as interpreted:
                interpret(make_plan(folder))
            with self.assertRaises(error) as compiled:
                run_code(make_plan(folder).compile())
        return [
            ("interpreted", str(interpreted.exception)),
            ("compiled", str(compiled.exception)),
        ]

    def assertSameValue(self, actual: Any, expected: Any, rel_tol: float = 0.0) -> None:
        """Asserts the same type and value; a ``float`` also the same sign, and up to ``rel_tol`` if one is given.

        :param actual: A value of a plan.
        :param expected: DuckDB's value.
        :param rel_tol: The relative tolerance of a finite ``float``; 0 compares it exactly.
        """
        self.assertIs(type(actual), type(expected))
        if type(expected) is float:  # pylint: disable=unidiomatic-typecheck
            if math.isnan(expected):
                self.assertTrue(math.isnan(actual), f"{actual!r} is not NaN")
                return
            if rel_tol and math.isfinite(expected):
                self.assertTrue(
                    math.isclose(actual, expected, rel_tol=rel_tol, abs_tol=0.0),
                    f"{actual!r} is not close to {expected!r}",
                )
            else:
                self.assertSameNumber(actual, expected)
            # the sign tells a negative zero apart, which equals a positive zero:
            self.assertEqual(math.copysign(1, actual), math.copysign(1, expected))
        # exact types: a bool is no number of DuckDB and is compared by its value only:
        elif type(expected) in (int, Decimal):  # pylint: disable=unidiomatic-typecheck
            self.assertSameNumber(actual, expected)
        else:
            self.assertEqual(actual, expected)

    def assertSameRows(
        self, actual: list[Row], expected: list[Row], rel_tol: float = 0.0
    ) -> None:
        """Asserts the same rows in the same order, each value by :meth:`assertSameValue`.

        :param actual: The rows of a plan.
        :param expected: DuckDB's rows.
        :param rel_tol: The relative tolerance of a finite ``float``; 0 compares it exactly.
        """
        self.assertEqual(len(actual), len(expected))
        for actual_row, expected_row in zip(actual, expected):
            self.assertEqual(len(actual_row), len(expected_row))
            for actual_value, expected_value in zip(actual_row, expected_row):
                self.assertSameValue(actual_value, expected_value, rel_tol)

    def assertSameRowsInAnyOrder(
        self, actual: list[Row], expected: list[Row], rel_tol: float = 0.0
    ) -> None:
        """Asserts the same multiset of rows: both sides sorted by :func:`row_key`, then compared as by
        :meth:`assertSameRows`.

        :param actual: The rows of a plan.
        :param expected: DuckDB's rows.
        :param rel_tol: The relative tolerance of a finite ``float``; 0 compares it exactly.
        """
        self.assertSameRows(
            sorted(actual, key=row_key), sorted(expected, key=row_key), rel_tol
        )
