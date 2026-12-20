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
import math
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

    def test_rows_in_sort_order(self) -> None:
        """The sort keys must form the same sequence; rows with equal keys match in any order, other rows must not
        move."""
        # sorted by the first column; the two rows with key 1 are tied:
        expected: list[tuple[Any, ...]] = [(1, "a"), (1, "b"), (2, "c"), (3, "d")]
        self.assertSameRowsInSortOrder(
            [(1, "b"), (1, "a"), (2, "c"), (3, "d")], expected, [0]
        )

        # rows that are not tied keep their places, and a tied run keeps its rows:
        cases: list[list[tuple[Any, ...]]] = [
            [(1, "a"), (1, "b"), (3, "d"), (2, "c")],
            [(1, "a"), (1, "x"), (2, "c"), (3, "d")],
            [(1, "a"), (1, "b"), (2, "c")],
        ]
        for actual in cases:
            with self.subTest(actual=actual):
                with self.assertRaises(AssertionError):
                    self.assertSameRowsInSortOrder(actual, expected, [0])

    def test_rows_in_sort_order_under_a_limit(self) -> None:
        """Under a LIMIT that cuts the rows, the kept rows of the last key value may be any of DuckDB's rows with that
        key; the rows above must match."""
        # LIMIT 3 over keys 1, 2, 2, 2: which two rows with key 2 are kept is not determined:
        unlimited: list[tuple[Any, ...]] = [(1, "a"), (2, "b"), (2, "c"), (2, "d")]
        expected: list[tuple[Any, ...]] = unlimited[:3]
        self.assertSameRowsInSortOrder(
            [(1, "a"), (2, "d"), (2, "b")], expected, [0], 3, unlimited=unlimited
        )

        # without the LIMIT, or with a LIMIT above the number of rows, which cuts nothing, the last run is compared
        # with DuckDB's rows, too:
        for limit in (None, 4):
            with self.subTest(limit=limit):
                with self.assertRaises(AssertionError):
                    self.assertSameRowsInSortOrder(
                        [(1, "a"), (2, "d"), (2, "b")],
                        expected,
                        [0],
                        limit,
                        unlimited=unlimited,
                    )

        # the rows above the last key value and the key sequence must still match:
        for actual in ([(1, "x"), (2, "b"), (2, "c")], [(1, "a"), (2, "b"), (3, "c")]):
            with self.subTest(actual=actual):
                with self.assertRaises(AssertionError):
                    self.assertSameRowsInSortOrder(
                        actual, expected, [0], 3, unlimited=unlimited
                    )

    def test_cut_run_holds_only_rows_of_duckdb(self) -> None:
        """A kept row of a cut run that DuckDB does not have with that key, or one kept more often than DuckDB has
        it, fails; a cut run needs DuckDB's rows without the LIMIT."""
        unlimited: list[tuple[Any, ...]] = [(1, "a"), (2, "b"), (2, "c"), (3, "d")]
        expected: list[tuple[Any, ...]] = unlimited[:3]

        # an invented row, a row of DuckDB with another key, and a row kept twice:
        for actual in (
            [(1, "a"), (2, "b"), (2, "x")],
            [(1, "a"), (2, "b"), (2, "d")],
            [(1, "a"), (2, "b"), (2, "b")],
        ):
            with self.subTest(actual=actual):
                with self.assertRaisesRegex(
                    AssertionError, "is none of DuckDB's rows with its sort key"
                ):
                    self.assertSameRowsInSortOrder(
                        actual, expected, [0], 3, unlimited=unlimited
                    )

        # without DuckDB's rows, a cut run cannot be checked:
        with self.assertRaisesRegex(
            ValueError, "needs DuckDB's rows without the LIMIT"
        ):
            self.assertSameRowsInSortOrder(expected, expected, [0], 3)

    def test_cut_run_of_several_sort_keys(self) -> None:
        """With two sort keys, a cut run holds the rows tied in both keys; a row tied only in the first key fails."""
        # ORDER BY the first two values, LIMIT 3; the last run is (1, 2) with the other values "b", "c" and "d":
        unlimited: list[tuple[Any, ...]] = [
            (1, 1, "a"),
            (1, 2, "b"),
            (1, 2, "c"),
            (1, 2, "d"),
            (1, 3, "e"),
        ]
        expected: list[tuple[Any, ...]] = unlimited[:3]
        self.assertSameRowsInSortOrder(
            [(1, 1, "a"), (1, 2, "d"), (1, 2, "c")],
            expected,
            [0, 1],
            3,
            unlimited=unlimited,
        )

        # "e" has the key (1, 3), so it is not in the run of (1, 2):
        with self.assertRaisesRegex(
            AssertionError, "is none of DuckDB's rows with its sort key"
        ):
            self.assertSameRowsInSortOrder(
                [(1, 1, "a"), (1, 2, "b"), (1, 2, "e")],
                expected,
                [0, 1],
                3,
                unlimited=unlimited,
            )

        # sort keys at other positions than the first ones: the key is the second value, then the first:
        swapped: list[tuple[Any, ...]] = [(row[2], row[1], row[0]) for row in unlimited]
        self.assertSameRowsInSortOrder(
            [("a", 1, 1), ("d", 2, 1), ("b", 2, 1)],
            swapped[:3],
            [1, 2],
            3,
            unlimited=swapped,
        )

    def test_float_keys_within_the_tolerance_are_tied(self) -> None:
        """Rows whose float keys differ within the tolerance are tied and match in any order; without a tolerance,
        their keys differ and their order is determined."""
        # DuckDB's key and the plan's key of the same row may differ in the last bit, e.g. two averages:
        key: float = 0.5
        close: float = math.nextafter(key, 1.0)
        expected: list[tuple[Any, ...]] = [(key, "a"), (close, "b"), (1.0, "c")]
        actual: list[tuple[Any, ...]] = [(close, "b"), (key, "a"), (1.0, "c")]
        self.assertSameRowsInSortOrder(actual, expected, [0], rel_tol=1e-9)

        # with the tolerance, but rows that are not tied keep their places:
        with self.assertRaises(AssertionError):
            self.assertSameRowsInSortOrder(
                [(close, "b"), (key, "c"), (1.0, "a")], expected, [0], rel_tol=1e-9
            )

        # without a tolerance, the keys are compared exactly and the swapped rows differ:
        with self.assertRaises(AssertionError):
            self.assertSameRowsInSortOrder(actual, expected, [0])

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
