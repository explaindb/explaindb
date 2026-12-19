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

# Test modules use self-documenting method/class names, so pylint's naming and
# docstring checks are relaxed here.
# pylint: disable=invalid-name,missing-class-docstring,missing-function-docstring
"""Tests for the comparison of a plan's rows with DuckDB's rows in ``duckdb_rows``."""

import datetime
import unittest
from decimal import Decimal
from typing import Any

from system.tests.duckdb_rows import REL_TOL, DuckDBRowsTestCase, row_key


class DuckDBRowsTest(DuckDBRowsTestCase):
    """The comparison is exact unless a tolerance for DOUBLE values is given, and compares rows in any order as
    multisets."""

    def test_same_values(self) -> None:
        """Values of the same type and value pass, a float of the same sign too; a Decimal infinity passes against
        itself."""
        pairs: list[tuple[Any, Any]] = [
            (1, 1),
            (True, True),
            (False, False),
            (Decimal("1.50"), Decimal("1.50")),
            (Decimal("Infinity"), Decimal("Infinity")),
            ("a", "a"),
            (None, None),
            (datetime.date(2024, 1, 1), datetime.date(2024, 1, 1)),
            (2.5, 2.5),
            (-2.5, -2.5),
            (-0.0, -0.0),
            (float("nan"), float("nan")),
            (float("inf"), float("inf")),
        ]
        for actual, expected in pairs:
            with self.subTest(actual=actual, expected=expected):
                self.assertSameValue(actual, expected)

    def test_floats_with_a_tolerance(self) -> None:
        """With a relative tolerance, a float may differ by it with the same sign; without one it must be exact."""
        # close floats pass with the tolerance:
        close: list[tuple[float, float]] = [
            (0.1 + 0.2, 0.3),
            (1e20 * (1 + 1e-13), 1e20),
            (-1e20 * (1 + 1e-13), -1e20),
        ]
        for actual, expected in close:
            with self.subTest(actual=actual, expected=expected):
                self.assertSameValue(actual, expected, REL_TOL)

                # the same floats fail without it:
                with self.assertRaises(AssertionError):
                    self.assertSameValue(actual, expected)

        # the tolerance keeps the sign and the rest of the rules:
        for actual, expected in [(-0.0, 0.0), (1.0 + 1e-11, 1.0), (1.0, float("nan"))]:
            with self.subTest(actual=actual, expected=expected):
                with self.assertRaises(AssertionError):
                    self.assertSameValue(actual, expected, REL_TOL)

    def test_different_values(self) -> None:
        """Another type, a Decimal of another scale or sign, another float or one of the other sign, and a NaN or an
        infinity against another value fail."""
        pairs: list[tuple[Any, Any]] = [
            (1, 1.0),
            (True, 1),
            (True, False),
            (Decimal("1.5"), Decimal("1.50")),
            (Decimal("-0.00"), Decimal("0.00")),
            (Decimal("1.5"), 1.5),
            (1.5, None),
            (float("nan"), Decimal("NaN")),
            (0.1 + 0.2, 0.3),
            (-0.0, 0.0),
            (1e-300, 0.0),
            (1.0, float("nan")),
            (float("-inf"), float("inf")),
            ("a", "b"),
        ]
        for actual, expected in pairs:
            with self.subTest(actual=actual, expected=expected):
                with self.assertRaises(AssertionError):
                    self.assertSameValue(actual, expected)

    def test_rows_in_any_order(self) -> None:
        """Rows with None, Decimals, floats close to DuckDB's and a NaN match in any order with a tolerance; a
        missing or doubled row fails, and so do rows of other lengths."""
        expected: list[tuple[Any, ...]] = [
            ("b", Decimal("1.0"), 0.3),
            (None, Decimal("1.00"), float("nan")),
            ("a", None, 2.5),
            ("b", Decimal("1.0"), 0.1),
        ]
        # the same rows in another order, with a float of the last bits off:
        actual: list[tuple[Any, ...]] = [
            ("b", Decimal("1.0"), 0.1),
            ("a", None, 2.5),
            ("b", Decimal("1.0"), 0.1 + 0.2),
            (None, Decimal("1.00"), float("nan")),
        ]
        self.assertSameRowsInAnyOrder(actual, expected, REL_TOL)

        # another multiset fails:
        with self.assertRaises(AssertionError):
            self.assertSameRowsInAnyOrder(actual[:-1] + [actual[0]], expected, REL_TOL)
        with self.assertRaises(AssertionError):
            self.assertSameRowsInAnyOrder([row[:2] for row in actual], expected)

    def test_rows_with_a_negative_and_a_positive_float_zero(self) -> None:
        """``-0.0`` and ``0.0`` sort apart, so rows that differ only in the sign of a zero are matched in any order;
        swapping the signs fails."""
        expected: list[tuple[Any, ...]] = [("a", 0.0), ("a", -0.0), ("a", 0.0)]
        self.assertSameRowsInAnyOrder([("a", -0.0), ("a", 0.0), ("a", 0.0)], expected)
        with self.assertRaises(AssertionError):
            self.assertSameRowsInAnyOrder(
                [("a", -0.0), ("a", -0.0), ("a", 0.0)], expected
            )

    def test_row_key_orders_none_first_then_by_type_and_value(self) -> None:
        """``row_key`` sorts None first, values of different types apart and Decimals by value, then exponent."""
        rows: list[tuple[Any, ...]] = [
            (2,),
            ("x",),
            (Decimal("1.00"),),
            (None,),
            (Decimal("1.0"),),
            (Decimal("NaN"),),
            (1,),
        ]
        # a Decimal NaN equals nothing, so the sorted rows are compared as text:
        self.assertEqual(
            [repr(row) for row in sorted(rows, key=row_key)],
            [
                "(None,)",
                "(Decimal('1.00'),)",
                "(Decimal('1.0'),)",
                "(Decimal('NaN'),)",
                "(1,)",
                "(2,)",
                "('x',)",
            ],
        )


if __name__ == "__main__":
    unittest.main()
