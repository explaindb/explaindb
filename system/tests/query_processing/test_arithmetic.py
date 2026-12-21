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
"""Tests for arithmetic with DuckDB's types: the module ``arithmetic`` and the arithmetic expressions."""

import datetime
import decimal
import math
import os
import tempfile
import unittest
from decimal import Decimal
from typing import Any, Callable

import duckdb

from system.query_processing import arithmetic
from system.query_processing.arithmetic import Number
from system.query_processing.expressions import (
    Add,
    Column,
    Constant,
    Div,
    Eq,
    Gt,
    Gte,
    Lt,
    Lte,
    Mul,
    Neg,
    Predicate,
    Sub,
    Value,
)
from system.query_processing.operators import Collect, Filter, Project, Scan
from system.tests.query_processing.plan_descriptions import (
    interpret,
    run_code,
    store_relations,
)

# each binary function of the module with its SQL operator:
_BINARY: list[tuple[Callable[[Number, Number], Number], str]] = [
    (arithmetic.add, "+"),
    (arithmetic.sub, "-"),
    (arithmetic.mul, "*"),
    (arithmetic.div, "/"),
]


class ArithmeticTestCase(unittest.TestCase):
    """Comparisons of numbers that include the type and, for a ``Decimal``, the scale."""

    def assertSameNumber(self, actual: Any, expected: Any) -> None:
        """Asserts the same value, the same type and, for a ``Decimal``, the same exponent (the scale) and sign.

        The sign tells a negative zero apart, which equals a positive zero; a ``float`` NaN matches a NaN, and the
        sign of a ``float`` is checked too.

        :param actual: The computed number.
        :param expected: DuckDB's number.
        """
        self.assertIs(type(actual), type(expected))
        if isinstance(expected, float) and math.isnan(expected):
            self.assertTrue(math.isnan(actual), f"{actual!r} is not NaN")
            return
        self.assertEqual(actual, expected)
        if isinstance(expected, float):
            self.assertEqual(math.copysign(1.0, actual), math.copysign(1.0, expected))
        if isinstance(expected, Decimal):
            self.assertEqual(actual.as_tuple().exponent, expected.as_tuple().exponent)
            self.assertEqual(actual.is_signed(), expected.is_signed())


class FunctionsTest(ArithmeticTestCase):
    """The functions of the module ``arithmetic``."""

    def test_each_function_gives_duckdbs_value_type_and_scale(self) -> None:
        """Every function gives what DuckDB computes for the same operands, in value, type and scale."""
        operands: list[tuple[Number, Number]] = [
            (7, 2),
            (-12, 5),
            (Decimal("1.50"), Decimal("0.95")),
            (Decimal("10.0000"), Decimal("0.000001")),
            (3, Decimal("0.25")),
            (Decimal("0.50"), Decimal("0.50")),
            (2.5, 4.0),
            (Decimal("1.5"), 0.25),
            (3, 0.5),
            (Decimal("0.00"), -1),
        ]
        connection: duckdb.DuckDBPyConnection = self.enterContext(
            duckdb.connect(":memory:")
        )
        for left, right in operands:
            for function, symbol in _BINARY:
                with self.subTest(left=left, symbol=symbol, right=right):
                    # DuckDB computes with the operands as parameters of their types:
                    row: tuple[Any, ...] | None = connection.execute(
                        f"SELECT ? {symbol} ?", [left, right]
                    ).fetchone()
                    assert row is not None

                    # the function gives the same number:
                    self.assertSameNumber(function(left, right), row[0])

    def test_neg_gives_duckdbs_value_type_and_scale(self) -> None:
        """``neg`` gives what DuckDB computes for ``-x``; a Decimal zero stays positive."""
        connection: duckdb.DuckDBPyConnection = self.enterContext(
            duckdb.connect(":memory:")
        )
        for number in (
            5,
            -5,
            Decimal("1.50"),
            Decimal("0.00"),
            2.5,
            0.0,
            -0.0,
            math.inf,
            -math.inf,
            math.nan,
        ):
            with self.subTest(number=number):
                row: tuple[Any, ...] | None = connection.execute(
                    "SELECT -(?)", [number]
                ).fetchone()
                assert row is not None
                self.assertSameNumber(arithmetic.neg(number), row[0])

    def test_decimal_results_have_duckdbs_form(self) -> None:
        """A Decimal result has no positive exponent and no negative zero, as a value of DuckDB's DECIMAL."""
        # a positive exponent becomes 0:
        self.assertSameNumber(arithmetic.mul(Decimal("1E+2"), 2), Decimal("200"))
        self.assertSameNumber(arithmetic.mul(Decimal("1E+30"), 1), Decimal(10**30))
        self.assertSameNumber(arithmetic.neg(Decimal("1E+2")), Decimal("-100"))

        # a zero keeps its scale but not its sign:
        self.assertEqual(str(arithmetic.mul(-1, Decimal("0.00"))), "0.00")
        self.assertEqual(str(arithmetic.sub(Decimal("-0.0"), 0)), "0.0")

    def test_operands_that_are_no_numbers_are_a_type_error(self) -> None:
        """A ``bool``, a ``str`` and a date are no operands of arithmetic."""
        for operand in (True, "1", datetime.date(2024, 1, 1)):
            for function, symbol in _BINARY:
                with self.subTest(operand=operand, symbol=symbol):
                    # on the right and on the left:
                    with self.assertRaises(TypeError):
                        function(1, operand)  # type: ignore[arg-type]
                    with self.assertRaises(TypeError):
                        function(operand, 1)  # type: ignore[arg-type]
            with self.subTest(operand=operand, function="neg"):
                with self.assertRaises(TypeError):
                    arithmetic.neg(operand)  # type: ignore[arg-type]

    def test_null_operand_gives_null_and_a_false_comparison_as_in_duckdb(self) -> None:
        """``None`` (NULL) in arithmetic gives ``None``, also for a divisor of zero; a comparison with it is false."""
        connection: duckdb.DuckDBPyConnection = duckdb.connect(":memory:")
        self.addCleanup(connection.close)
        for function, symbol in _BINARY:
            with self.subTest(symbol=symbol):
                # on the left and on the right, as DuckDB's NULL:
                self.assertIsNone(function(None, 1))  # type: ignore[arg-type]
                self.assertIsNone(function(Decimal("1.5"), None))  # type: ignore[arg-type]
                row: tuple[Any, ...] | None = connection.execute(
                    f"SELECT NULL {symbol} 1, 1.5 {symbol} NULL"
                ).fetchone()
                self.assertEqual(row, (None, None))
        self.assertIsNone(arithmetic.neg(None))
        self.assertIsNone(arithmetic.div(None, 0))

        # a comparison with None is false for each operator, as DuckDB's NULL keeps no row:
        for symbol in ("==", "!=", "<", "<=", ">", ">="):
            with self.subTest(symbol=symbol):
                self.assertFalse(arithmetic.compare(symbol, None, 1))
                self.assertFalse(arithmetic.compare(symbol, 1.5, None))
                self.assertFalse(arithmetic.compare(symbol, None, None))

    def test_division_by_zero_nan_and_infinity_give_duckdbs_double(self) -> None:
        """A division by zero, a float beyond the range of a float and an infinite or NaN operand give DuckDB's
        DOUBLE, as IEEE 754 computes it, for each operand type."""
        operands: list[tuple[Number, Number]] = [
            (1, 0),
            (-1, 0),
            (0, 0),
            (Decimal("1.5"), Decimal("0.00")),
            (Decimal("-1.5"), 0),
            (Decimal("0.00"), Decimal("0.0")),
            # DuckDB's DECIMAL has no negative zero, so 1 / -0.0 of a DECIMAL is +inf:
            (1, Decimal("-0.0")),
            (1, Decimal("-0")),
            (2.5, 0.0),
            (1, -0.0),
            (-1.0, -0.0),
            (0.0, -0.0),
            (math.nan, 0),
            (math.inf, 0),
            (-math.inf, Decimal("0.00")),
            (1e308, 10.0),
            (-1e308, 1e308),
            (math.inf, math.inf),
            (math.inf, -math.inf),
            (math.nan, 1),
            (Decimal("1.5"), math.inf),
            (3, math.nan),
        ]
        connection: duckdb.DuckDBPyConnection = self.enterContext(
            duckdb.connect(":memory:")
        )
        for left, right in operands:
            for function, symbol in _BINARY:
                with self.subTest(left=left, symbol=symbol, right=right):
                    # DuckDB computes with the operands as parameters of their types:
                    row: tuple[Any, ...] | None = connection.execute(
                        f"SELECT ? {symbol} ?", [left, right]
                    ).fetchone()
                    assert row is not None

                    # the function gives the same float, an infinity or NaN included:
                    self.assertSameNumber(function(left, right), row[0])

    def test_results_without_a_value_of_duckdb_are_a_value_error(self) -> None:
        """A Decimal NaN or infinity, an int or Decimal too large for a float and a Decimal beyond 38 digits are a
        ValueError."""
        computations: list[tuple[str, Callable[[], Number | None]]] = [
            ("infinite Decimal", lambda: arithmetic.mul(Decimal("Infinity"), 1)),
            ("NaN Decimal to neg", lambda: arithmetic.neg(Decimal("NaN"))),
            ("NaN Decimal to div", lambda: arithmetic.div(Decimal("NaN"), 1.0)),
            ("huge Decimal to a float", lambda: arithmetic.div(1, Decimal("1E+400"))),
            ("int too large for a float", lambda: arithmetic.add(10**400, 1.0)),
            ("int quotient too large", lambda: arithmetic.div(10**400, 1)),
            ("39 digits", lambda: arithmetic.mul(Decimal("1E+37"), 10)),
            ("41 digits", lambda: arithmetic.mul(Decimal("1E+20"), Decimal("1E+20"))),
            # an operand from a row with more digits than DuckDB's DECIMAL, also when negated:
            ("45 digits negated", lambda: arithmetic.neg(Decimal("1" * 45))),
            ("45 digits plus 0", lambda: arithmetic.add(Decimal("1" * 45), 0)),
            ("39 digits negated", lambda: arithmetic.neg(Decimal("1E+38"))),
            ("39 after the point negated", lambda: arithmetic.neg(Decimal("1E-39"))),
            (
                "40 after the point",
                lambda: arithmetic.mul(Decimal("1E-20"), Decimal("1E-20")),
            ),
        ]
        for name, computation in computations:
            with self.subTest(name):
                with self.assertRaises(ValueError):
                    computation()

    def test_check_number_accepts_numbers_and_refuses_the_rest(self) -> None:
        """``check_number`` accepts an int, a finite Decimal or any float, an infinity or NaN too; it refuses other
        types with a TypeError and a Decimal NaN or infinity with a ValueError."""
        # numbers of the three types pass, a float that is not finite too:
        for number in (0, -(2**70), Decimal("-1.50"), 2.5, math.inf, math.nan):
            with self.subTest(number=number):
                arithmetic.check_number(number)

        # other types and values that are not finite raise:
        cases: list[tuple[Any, type[Exception]]] = [
            (True, TypeError),
            ("1", TypeError),
            (datetime.date(2024, 1, 1), TypeError),
            (None, TypeError),
            (Decimal("NaN"), ValueError),
            (Decimal("Infinity"), ValueError),
        ]
        for value, error in cases:
            with self.subTest(value=value):
                with self.assertRaises(error):
                    arithmetic.check_number(value)

    def test_average_is_the_correctly_rounded_float_as_duckdbs_avg(self) -> None:
        """``average`` gives a float, the nearest to the exact quotient, for an int, a Decimal and a float sum; it
        is DuckDB's avg of values with that sum, up to the last bits."""
        connection: duckdb.DuckDBPyConnection = self.enterContext(
            duckdb.connect(":memory:")
        )

        # each case: values of a column, as DuckDB's literals, and their sum:
        cases: list[tuple[str, Number, int]] = [
            ("(7), (2)", 9, 2),
            ("(1::BIGINT), (2::BIGINT), (4::BIGINT)", 7, 3),
            (
                "(39105.09::DECIMAL(15,2)), (57998.91::DECIMAL(15,2)), (38732.98::DECIMAL(15,2))",
                Decimal("135836.98"),
                3,
            ),
            ("(0.5::DOUBLE), (0.25::DOUBLE)", 0.75, 2),
        ]
        for values, total, count in cases:
            with self.subTest(values=values):
                row: tuple[Any, ...] | None = connection.execute(
                    f"SELECT avg(v) FROM (VALUES {values}) t(v)"
                ).fetchone()
                assert row is not None
                # DuckDB divides in C++'s long double, which may be wider than a float, so its last bits may differ:
                mean: float = arithmetic.average(total, count)
                self.assertIs(type(mean), float)
                self.assertTrue(math.isclose(mean, row[0], rel_tol=1e-12, abs_tol=0.0))

        # an infinite or NaN float sum gives an infinite or NaN average, as DuckDB's avg of such values:
        for values, total, count in [
            ("('inf'::DOUBLE), (1::DOUBLE)", math.inf, 2),
            ("('-inf'::DOUBLE), ('inf'::DOUBLE)", math.nan, 2),
        ]:
            with self.subTest(values=values):
                row = connection.execute(
                    f"SELECT avg(v) FROM (VALUES {values}) t(v)"
                ).fetchone()
                assert row is not None
                self.assertSameNumber(arithmetic.average(total, count), row[0])

        # an int beyond 2**53 and a Decimal are divided exactly, not first rounded to a float:
        self.assertEqual(
            arithmetic.average(1274374738433053245, 9), 1.4159719315922814e17
        )
        self.assertNotEqual(float(1274374738433053245) / 9, 1.4159719315922814e17)
        self.assertEqual(arithmetic.average(Decimal("135836.98"), 3), 45278.99333333333)
        self.assertNotEqual(float(Decimal("135836.98")) / 3, 45278.99333333333)

    def test_average_refuses_bad_operands_and_results_too_large_for_a_float(
        self,
    ) -> None:
        """``average`` refuses a total that is no number or a Decimal NaN or infinity, a Decimal beyond DuckDB's
        128-bit sum or with more than 38 digits after the point, a count that is no int or below 1, and an int
        quotient too large for a float; a huge Decimal fails at once.
        """
        # each case: the total, the count and the expected error:
        cases: list[tuple[Any, Any, type[Exception]]] = [
            ("1", 1, TypeError),
            (True, 1, TypeError),
            (Decimal("Infinity"), 1, ValueError),
            (1, 1.0, TypeError),
            (1, True, TypeError),
            (1, 0, ValueError),
            (1, -2, ValueError),
            (10**309, 1, ValueError),
            (Decimal("1" * 40), 1, ValueError),
            (Decimal("1E+99999999"), 1, ValueError),
            (Decimal("1E-39"), 1, ValueError),
        ]
        for total, count, error in cases:
            with self.subTest(total=total, count=count):
                with self.assertRaises(error):
                    arithmetic.average(total, count)

    def test_add_to_sum_starts_at_zero_and_keeps_the_type(self) -> None:
        """``add_to_sum`` adds the first value to 0: an int stays an int, a Decimal keeps its scale but gets
        DuckDB's form, a float stays a float; a later value is added to the sum so far.
        """
        # each case: the sum so far, the value and the new sum:
        cases: list[tuple[Number | None, Number, Number]] = [
            (None, 5, 5),
            (None, Decimal("1.50"), Decimal("1.50")),
            (None, Decimal("1E+2"), Decimal("100")),
            (None, Decimal("-0.00"), Decimal("0.00")),
            (None, 2.5, 2.5),
            (None, -0.0, 0.0),
            (Decimal("1.50"), 2, Decimal("3.50")),
        ]
        for total, value, expected in cases:
            with self.subTest(total=total, value=value):
                self.assertSameNumber(arithmetic.add_to_sum(total, value), expected)

        # a float zero equals -0.0, so its sign is checked apart: positive, as DuckDB's sum:
        self.assertEqual(math.copysign(1, arithmetic.add_to_sum(None, -0.0)), 1)

        # a float sum follows IEEE 754: an infinity stays, inf + -inf is NaN, as DuckDB's sum:
        self.assertSameNumber(arithmetic.add_to_sum(None, math.inf), math.inf)
        self.assertSameNumber(arithmetic.add_to_sum(math.inf, -math.inf), math.nan)
        self.assertSameNumber(arithmetic.add_to_sum(1e308, 1e308), math.inf)

        # a first value without a form of DuckDB, or no number, fails:
        for value, error in [
            (Decimal("1" * 39), ValueError),
            (Decimal("1E+99999999"), ValueError),
            ("7", TypeError),
        ]:
            with self.subTest(value=value):
                with self.assertRaises(error):
                    arithmetic.add_to_sum(None, value)

    def duckdb_aggregate(self, aggregate: str, values: list[int]) -> Any:
        """Runs ``sum`` or ``avg`` in DuckDB over a column of DECIMAL(38,0) values, in the given order.

        :param aggregate: ``sum`` or ``avg``.
        :param values: The values, integers of at most 38 digits.
        :return: DuckDB's result.
        :raises duckdb.OutOfRangeException: If DuckDB's 128-bit sum overflows.
        """
        connection: duckdb.DuckDBPyConnection = self.enterContext(
            duckdb.connect(":memory:")
        )
        rows: str = ", ".join(f"({value}::DECIMAL(38,0))" for value in values)
        row: tuple[Any, ...] | None = connection.execute(
            f"SELECT {aggregate}(v) FROM (VALUES {rows}) t(v)"
        ).fetchone()
        assert row is not None
        return row[0]

    @staticmethod
    def running_sum(values: list[int]) -> Number | None:
        """Adds values with ``add_to_sum`` as ``GroupBy`` does, each as a Decimal of scale 0.

        :param values: The values, integers of at most 38 digits.
        :return: The running sum after the last value.
        """
        total: Number | None = None
        for value in values:
            total = arithmetic.add_to_sum(total, Decimal(value))
        return total

    def test_a_running_decimal_sum_is_exact_within_128_bits(self) -> None:
        """``add_to_sum`` adds Decimals exactly, as DuckDB's 128-bit sum: the running sum may need 39 digits, and
        only an unscaled value outside ``[-2**127, 2**127 - 1]`` fails, also when the sum needs more digits than 39, as
        in DuckDB.
        """
        six: int = 6 * 10**37

        # 6E37 + 6E37 - 6E37 passes 1.2E38, which has 39 digits, and ends at 6E37, in DuckDB too:
        total: Number | None = self.running_sum([six, six, -six])
        self.assertSameNumber(total, Decimal(six))
        self.assertSameNumber(
            arithmetic.sum_result(total), self.duckdb_aggregate("sum", [six, six, -six])
        )

        # a running sum reaches 2**127 - 1 and -2**127 from 38-digit values, but not one unit beyond:
        nines: int = 10**38 - 1
        for limit, sign in ((arithmetic.SUM_LIMIT, 1), (arithmetic.SUM_MINIMUM, -1)):
            rest: int = limit - sign * nines
            with self.subTest(limit=limit):
                top: Number | None = self.running_sum([sign * nines, rest])
                self.assertSameNumber(top, Decimal(limit))
                with self.assertRaises(ValueError) as caught:
                    arithmetic.add_to_sum(top, Decimal(sign))
                self.assertIn("overflows DuckDB's 128-bit sum", str(caught.exception))

                # DuckDB reaches the bound too, and its sum is ours once a value takes it back to 38 digits:
                values: list[int] = [sign * nines, rest, -sign * nines]
                self.assertSameNumber(
                    arithmetic.sum_result(self.running_sum(values)),
                    self.duckdb_aggregate("sum", values),
                )

                # one unit more overflows DuckDB's sum, too:
                with self.assertRaisesRegex(
                    duckdb.OutOfRangeException, "Overflow in HUGEINT addition"
                ):
                    self.duckdb_aggregate(
                        "sum", [sign * nines, rest, sign, -sign * nines]
                    )

        # a sum of more than 39 digits fails too, here after an int sum so far:
        with self.assertRaises(ValueError):
            arithmetic.add_to_sum(10**50, Decimal(1))

    def test_a_running_decimal_sum_passes_the_128_bit_limits_as_duckdb(self) -> None:
        """A running sum of DECIMAL(38,0) values that passes -2**127 or 2**127 - 1 succeeds, and one that passes a
        unit beyond fails, as DuckDB's ``sum`` over the values in the same order."""
        nines: int = 10**38 - 1
        # the value that brings -nines to -2**127 when -nines follows:
        rest: int = 2 * nines - 2**127
        # each case: the values and whether the sum stays within 128 bits:
        cases: list[tuple[list[int], bool]] = [
            # passes -2**127:
            ([-nines, rest, -nines, nines], True),
            # passes -2**127 - 1:
            ([-nines, rest - 1, -nines, nines], False),
            # passes 2**127 - 1:
            ([nines, -rest - 1, nines, -nines], True),
            # passes 2**127:
            ([nines, -rest, nines, -nines], False),
        ]
        connection: duckdb.DuckDBPyConnection = self.enterContext(
            duckdb.connect(":memory:")
        )
        for numbers, fits in cases:
            with self.subTest(numbers=numbers):
                values: list[Decimal] = [Decimal(number) for number in numbers]
                rows: str = ", ".join(
                    f"({number}::DECIMAL(38,0), {i})"
                    for i, number in enumerate(numbers)
                )
                # DuckDB adds the values in their order, or overflows its HUGEINT:
                expected: Any
                try:
                    row: tuple[Any, ...] | None = connection.execute(
                        f"SELECT sum(v ORDER BY i) FROM (VALUES {rows}) t(v, i)"
                    ).fetchone()
                    assert row is not None
                    expected = row[0]
                except duckdb.OutOfRangeException:
                    expected = None
                self.assertEqual(expected is not None, fits)

                # add_to_sum gives the same sum, or fails where DuckDB fails:
                total: Number | None = None
                if expected is None:
                    with self.assertRaises(ValueError):
                        for value in values:
                            total = arithmetic.add_to_sum(total, value)
                    continue
                for value in values:
                    total = arithmetic.add_to_sum(total, value)
                self.assertSameNumber(arithmetic.sum_result(total), expected)

    def test_a_running_decimal_sum_of_mixed_scales_counts_at_the_larger_scale(
        self,
    ) -> None:
        """Values of different scales are added at the larger scale, so its unscaled value must stay within the
        128-bit bound: 17014118346046923173168730371588410573 fits at scale 0, but not at scale 1.
        """
        tenth: Decimal = Decimal(arithmetic.SUM_LIMIT // 10 + 1)

        # plus 0, at scale 0 the unscaled value is the sum itself:
        self.assertSameNumber(arithmetic.add_to_sum(tenth, Decimal("0")), tenth)

        # plus 0.0, at scale 1 the unscaled value is ten times the sum, beyond 2**127 - 1:
        with self.assertRaises(ValueError):
            arithmetic.add_to_sum(tenth, Decimal("0.0"))

    def test_sum_result_checks_the_38_digits_of_a_decimal_sum(self) -> None:
        """``sum_result`` gives a Decimal sum of at most 38 digits in DuckDB's form and refuses one of 39 digits;
        an int, a float and None are given as they are.

        DuckDB gives a sum of 39 digits within its 128-bit sum as a DECIMAL(38,0), a value outside its type that fails
        in the next computation; ``sum_result`` refuses it at once.
        """
        # each case: the running sum and the result:
        cases: list[tuple[Number | None, Number | None]] = [
            (Decimal("9" * 38), Decimal("9" * 38)),
            (Decimal("-0.00"), Decimal("0.00")),
            (10**40, 10**40),
            (2.5, 2.5),
            (None, None),
        ]
        for total, expected in cases:
            with self.subTest(total=total):
                self.assertSameNumber(arithmetic.sum_result(total), expected)

        # DuckDB's sum of 38 nines and 0 is the 38 nines, and its sum of -0.00 is 0.00:
        connection: duckdb.DuckDBPyConnection = self.enterContext(
            duckdb.connect(":memory:")
        )
        self.assertSameNumber(
            self.duckdb_aggregate("sum", [10**38 - 1, 0]),
            arithmetic.sum_result(Decimal("9" * 38)),
        )
        row: tuple[Any, ...] | None = connection.execute(
            "SELECT sum(v) FROM (VALUES (-0.00::DECIMAL(15,2))) t(v)"
        ).fetchone()
        assert row is not None
        self.assertSameNumber(arithmetic.sum_result(Decimal("-0.00")), row[0])

        # a Decimal sum of 39 digits fails:
        with self.assertRaises(ValueError) as caught:
            arithmetic.sum_result(Decimal(12 * 10**37))
        self.assertIn("needs more than 38 digits", str(caught.exception))

        # DuckDB gives this sum, but fails as soon as it computes with it:
        six: int = 6 * 10**37
        self.assertEqual(self.duckdb_aggregate("sum", [six, six]), Decimal(2 * six))
        with self.assertRaisesRegex(duckdb.OutOfRangeException, "Overflow in addition"):
            connection.execute(
                f"SELECT sum(v) + 0 FROM (VALUES ({six}::DECIMAL(38,0)), ({six}::DECIMAL(38,0))) t(v)"
            ).fetchall()

    def test_average_of_a_decimal_total_beyond_38_digits(self) -> None:
        """``average`` takes a Decimal total of 39 digits within the 128-bit sum, as DuckDB's avg, and a total with
        a positive exponent; DuckDB's avg of 6E37 and 6E37 is 6E37, that of three times 6E37 overflows.
        """
        six: int = 6 * 10**37

        # the avg of 6E37 and 6E37, whose sum has 39 digits:
        self.assertEqual(arithmetic.average(Decimal(2 * six), 2), 6e37)
        self.assertEqual(self.duckdb_aggregate("avg", [six, six]), 6e37)

        # three times 6E37 leave the 128-bit sum, here and in DuckDB:
        with self.assertRaises(ValueError):
            self.running_sum([six, six, six])
        with self.assertRaises(duckdb.OutOfRangeException):
            self.duckdb_aggregate("avg", [six, six, six])

        # a total with a positive exponent:
        self.assertEqual(arithmetic.average(Decimal("1E+2"), 4), 25.0)

    def test_decimal_results_of_exactly_38_digits_are_kept(self) -> None:
        """A Decimal result of exactly 38 digits, or 38 after the point, is exact and no error."""
        # 38 significant digits, also negated:
        nines: Decimal = Decimal("9" * 38)
        self.assertSameNumber(arithmetic.add(nines, 0), nines)
        self.assertSameNumber(arithmetic.neg(nines), Decimal("-" + "9" * 38))

        # 38 digits after the point, and a positive exponent that fills 38 digits:
        self.assertSameNumber(arithmetic.mul(Decimal("1E-38"), 1), Decimal("1E-38"))
        self.assertSameNumber(arithmetic.mul(Decimal("1E+37"), 1), Decimal(10**37))

        # a negative zero operand is negated into a positive zero of the same scale:
        self.assertEqual(str(arithmetic.neg(Decimal("-0.00"))), "0.00")

    def test_compare_converts_a_decimal_or_int_to_float_next_to_a_float(self) -> None:
        """``compare`` compares a Decimal or an int with a float as floats, as DuckDB casts to DOUBLE; else exactly."""
        # the float 0.1 equals the Decimal 0.1 on either side, for each operator:
        self.assertTrue(arithmetic.compare("==", 0.1, Decimal("0.1")))
        self.assertTrue(arithmetic.compare("==", Decimal("0.1"), 0.1))
        self.assertFalse(arithmetic.compare("!=", 0.1, Decimal("0.1")))
        self.assertFalse(arithmetic.compare("<", Decimal("0.1"), 0.1))
        self.assertTrue(arithmetic.compare("<=", 0.1, Decimal("0.1")))
        self.assertFalse(arithmetic.compare(">", 0.1, Decimal("0.1")))
        self.assertTrue(arithmetic.compare(">=", Decimal("0.1"), 0.1))

        # an int next to a float is a float too, unless it is too large for one:
        self.assertTrue(arithmetic.compare("==", 2**53 + 1, float(2**53)))
        self.assertTrue(arithmetic.compare(">=", float(2**53), 2**53 + 1))
        self.assertTrue(arithmetic.compare(">", 10**400, 1e308))
        self.assertTrue(arithmetic.compare("<", 1e308, 10**400))

        # a bool is no integer here, so it is compared by Python's operator:
        self.assertTrue(arithmetic.compare("==", True, 1.0))

        # without a float, a Decimal is compared exactly:
        self.assertTrue(arithmetic.compare("==", Decimal("1.00"), 1))
        self.assertTrue(
            arithmetic.compare("<", Decimal("0.1"), Decimal("0.10000000000000001"))
        )

    def test_compare_orders_nan_and_infinity_as_duckdb(self) -> None:
        """``compare`` follows DuckDB's order of floats: NaN equals NaN and is larger than every other number,
        ``inf`` included, also next to an int or a Decimal."""
        values: list[Number] = [
            math.nan,
            math.inf,
            -math.inf,
            1.5,
            Decimal("1.5"),
            2,
            -0.0,
        ]
        symbols: dict[str, str] = {
            "==": "=",
            "!=": "<>",
            "<": "<",
            "<=": "<=",
            ">": ">",
            ">=": ">=",
        }
        connection: duckdb.DuckDBPyConnection = self.enterContext(
            duckdb.connect(":memory:")
        )
        for left in values:
            for right in values:
                for symbol, sql in symbols.items():
                    with self.subTest(left=left, symbol=symbol, right=right):
                        # DuckDB compares the values as parameters of their types:
                        row: tuple[Any, ...] | None = connection.execute(
                            f"SELECT ? {sql} ?", [left, right]
                        ).fetchone()
                        assert row is not None

                        # compare gives the same answer:
                        self.assertIs(arithmetic.compare(symbol, left, right), row[0])

        # a NaN next to a value that is no number is compared by Python's operator:
        self.assertFalse(arithmetic.compare("==", math.nan, "nan"))

    def test_minimum_and_maximum_follow_duckdbs_order(self) -> None:
        """``minimum`` and ``maximum`` treat NaN as larger than every number, in either order of the operands, and
        keep the first operand on a tie."""
        # each case: two values, their minimum and their maximum:
        cases: list[tuple[Any, Any, Any, Any]] = [
            (1.0, math.nan, 1.0, math.nan),
            (math.nan, 1.0, 1.0, math.nan),
            (math.inf, math.nan, math.inf, math.nan),
            (math.nan, -math.inf, -math.inf, math.nan),
            (math.nan, math.nan, math.nan, math.nan),
            (2, 1, 1, 2),
            ("b", "a", "a", "b"),
        ]
        for left, right, smaller, larger in cases:
            with self.subTest(left=left, right=right):
                self.assertSameNumber(arithmetic.minimum(left, right), smaller)
                self.assertSameNumber(arithmetic.maximum(left, right), larger)

        # on a tie the first operand is kept, e.g. 0.0 before -0.0:
        self.assertEqual(math.copysign(1.0, arithmetic.minimum(0.0, -0.0)), 1.0)
        self.assertEqual(math.copysign(1.0, arithmetic.maximum(-0.0, 0.0)), -1.0)

    def test_key_value_makes_every_nan_the_one_nan(self) -> None:
        """``key_value`` gives :data:`NAN` for every NaN, also for ``-nan`` and a NaN object of its own, so that a
        dict finds all NaNs under one key; every other value, ``None`` and infinity included, stays as it is.
        """
        # a NaN object of its own, and a negative NaN, both become the one NAN:
        for nan in (float("nan"), -math.nan, math.inf - math.inf):
            with self.subTest(nan=nan):
                self.assertIs(arithmetic.key_value(nan), arithmetic.NAN)

        # every other value is returned itself:
        for value in (None, math.inf, 1.5, 7, Decimal("1.50"), "nan"):
            with self.subTest(value=value):
                self.assertIs(arithmetic.key_value(value), value)

        # so two distinct NaN objects are one key of a dict:
        table: dict[Any, str] = {arithmetic.key_value(float("nan")): "found"}
        self.assertEqual(table.get(arithmetic.key_value(float("nan"))), "found")

    def test_aggregate_of_distinct_folds_values_as_the_aggregate_without_distinct(
        self,
    ) -> None:
        """``aggregate_of_distinct`` gives the count, sum, average, minimum and maximum of different values with the
        types of the aggregates without DISTINCT, and NULL (``None``) without a value, except for count.
        """
        values: list[Decimal] = [Decimal("1.50"), Decimal("0.25"), Decimal("-2.00")]

        # a Decimal sum keeps its scale, the average is a float, min and max keep the type:
        self.assertEqual(arithmetic.aggregate_of_distinct("count", values), 3)
        self.assertSameNumber(
            arithmetic.aggregate_of_distinct("sum", values), Decimal("-0.25")
        )
        self.assertSameNumber(
            arithmetic.aggregate_of_distinct("avg", values), -0.25 / 3
        )
        self.assertSameNumber(
            arithmetic.aggregate_of_distinct("min", values), Decimal("-2.00")
        )
        self.assertSameNumber(
            arithmetic.aggregate_of_distinct("max", values), Decimal("1.50")
        )

        # an int sum is exact beyond 64 bits, a NaN is the largest value:
        self.assertSameNumber(
            arithmetic.aggregate_of_distinct("sum", [2**63 - 1, 2**63 - 2]),
            2**64 - 3,
        )
        self.assertTrue(
            math.isnan(arithmetic.aggregate_of_distinct("max", [1.0, arithmetic.NAN]))
        )

        # no value: count 0, the others NULL:
        for function in ("sum", "avg", "min", "max"):
            with self.subTest(function=function):
                self.assertIsNone(arithmetic.aggregate_of_distinct(function, []))
        self.assertEqual(arithmetic.aggregate_of_distinct("count", []), 0)

        # a Decimal sum of more than 38 digits fails, as add_to_sum and sum_result check every value:
        with self.assertRaises(ValueError):
            arithmetic.aggregate_of_distinct(
                "sum", [Decimal("9" * 36 + ".99"), Decimal("9" * 36 + ".98")]
            )

    def test_integers_beyond_128_bits_are_exact(self) -> None:
        """Integers are not limited to DuckDB's 128 bits: ``2**200`` and its neighbours are exact ints."""
        self.assertSameNumber(arithmetic.mul(2**100, 2**100), 2**200)
        self.assertSameNumber(arithmetic.add(2**200, 1), 2**200 + 1)
        self.assertSameNumber(arithmetic.sub(1, 2**200), 1 - 2**200)
        self.assertSameNumber(arithmetic.neg(2**200), -(2**200))

    def test_the_decimal_context_of_the_caller_does_not_matter(self) -> None:
        """A caller's decimal context of 5 digits neither rounds a result nor makes it an error."""
        with decimal.localcontext(decimal.Context(prec=5, traps=[decimal.Inexact])):
            # 9 digits, exact, although the caller's context has 5:
            self.assertSameNumber(
                arithmetic.add(Decimal("1234.5678"), Decimal("0.0001")),
                Decimal("1234.5679"),
            )
            self.assertSameNumber(
                arithmetic.sub(Decimal("1234.5678"), 1), Decimal("1233.5678")
            )
            self.assertSameNumber(
                arithmetic.mul(Decimal("123.45"), Decimal("67.89")),
                Decimal("8381.0205"),
            )
            self.assertSameNumber(
                arithmetic.neg(Decimal("1234.5678")), Decimal("-1234.5678")
            )


class ExpressionsTest(ArithmeticTestCase):
    """The arithmetic expressions ``Add``, ``Sub``, ``Mul``, ``Div`` and ``Neg``."""

    # rows of TPC-H's shape: price, discount and tax as DECIMAL(15,2), quantity as an integer:
    ROWS: list[dict[str, Any]] = [
        {
            "price": Decimal("100.00"),
            "discount": Decimal("0.05"),
            "tax": Decimal("0.08"),
            "quantity": 3,
        },
        {
            "price": Decimal("20.50"),
            "discount": Decimal("0.10"),
            "tax": Decimal("0.00"),
            "quantity": 7,
        },
        {
            "price": Decimal("7.25"),
            "discount": Decimal("0.00"),
            "tax": Decimal("0.02"),
            "quantity": 1,
        },
    ]

    def test_nested_expression_gives_duckdbs_value_interpreted_and_compiled(
        self,
    ) -> None:
        """A Q1-shaped product of three factors gives DuckDB's value, type and scale, in both modes."""
        # price * (1 - discount) * (1 + tax), as in TPC-H's Q1:
        charge: Mul = Mul(
            Mul(Column("price"), Sub(1, Column("discount"))),
            Add(1, Column("tax")),
        )
        connection: duckdb.DuckDBPyConnection = self.enterContext(
            duckdb.connect(":memory:")
        )
        for row in self.ROWS:
            with self.subTest(row=row):
                # DuckDB computes the same product over the values as parameters:
                expected: tuple[Any, ...] | None = connection.execute(
                    "SELECT ? * (1 - ?) * (1 + ?)",
                    [row["price"], row["discount"], row["tax"]],
                ).fetchone()
                assert expected is not None

                # the interpreter and the compiled code give it:
                self.assertSameNumber(charge.evaluate(row), expected[0])
                compiled: Any = eval(  # pylint: disable=eval-used
                    charge.compile(), {"arithmetic": arithmetic, "tup": row}
                )
                self.assertSameNumber(compiled, expected[0])

    def test_filter_over_arithmetic_gives_the_same_rows_interpreted_and_compiled(
        self,
    ) -> None:
        """A filter on ``price * quantity < 100`` keeps the same rows interpreted and compiled."""
        with tempfile.TemporaryDirectory() as folder:
            store_relations({"lineitem": self.ROWS}, folder)

            def make_plan() -> Collect:
                """The plan project(price)(filter(price * quantity < 100)) over the stored rows."""
                scan: Scan = Scan(os.path.join(folder, "lineitem.pkl"))
                cheap: Filter = Filter(
                    scan, Lt(Mul(Column("price"), Column("quantity")), 100)
                )
                return Collect(Project(cheap, ["price"]))

            # 300.00 is filtered out, 143.50 too; only 7.25 remains:
            expected: list[tuple[Any, ...]] = [(Decimal("7.25"),)]
            self.assertListEqual(interpret(make_plan()), expected)
            self.assertListEqual(run_code(make_plan().compile()), expected)

    def _run_both(self, make_plan: Callable[[str], Collect]) -> list[list[Any]]:
        """Runs a plan over the stored rows once interpreted and once compiled.

        :param make_plan: Builds a fresh plan whose scan reads ``lineitem.pkl`` in the given folder.
        :return: The interpreted rows and the compiled rows.
        """
        with tempfile.TemporaryDirectory() as folder:
            store_relations({"lineitem": self.ROWS}, folder)
            return [interpret(make_plan(folder)), run_code(make_plan(folder).compile())]

    def test_division_in_a_plan_gives_floats_interpreted_and_compiled(self) -> None:
        """A filter on ``price / quantity > 10`` keeps the same rows in both modes."""

        def make_plan(folder: str) -> Collect:
            """The plan project(price)(filter(price / quantity > 10)) over the stored rows."""
            scan: Scan = Scan(os.path.join(folder, "lineitem.pkl"))
            dear: Filter = Filter(
                scan, Gt(Div(Column("price"), Column("quantity")), 10)
            )
            return Collect(Project(dear, ["price"]))

        # the quotients are floats; only 100.00 / 3 is above 10:
        self.assertIs(type(Div(Column("p"), 3).evaluate({"p": Decimal("7.25")})), float)
        for mode, rows in zip(("interpreted", "compiled"), self._run_both(make_plan)):
            with self.subTest(mode=mode):
                self.assertListEqual(rows, [(Decimal("100.00"),)])

    def test_constants_nested_in_a_plan_give_the_same_rows_interpreted_and_compiled(
        self,
    ) -> None:
        """A Decimal and a float constant nested in ``Mul``, ``Sub`` and ``Div`` keep the same rows in both modes."""
        cases: list[tuple[str, Predicate, list[tuple[Any, ...]]]] = [
            # price * (1 - 0.05) > 19: 95.0000 and 19.4750 are above, 6.8875 is not:
            (
                "Decimal",
                Gt(Mul(Column("price"), Sub(1, Decimal("0.05"))), 19),
                [(Decimal("100.00"),), (Decimal("20.50"),)],
            ),
            # price * (1.0 - discount) / 2.5 < 10: 38.0 is not below, 7.38 and 2.9 are:
            (
                "float",
                Lt(Div(Mul(Column("price"), Sub(1.0, Column("discount"))), 2.5), 10),
                [(Decimal("20.50"),), (Decimal("7.25"),)],
            ),
        ]
        for name, condition, expected in cases:

            def make_plan(folder: str, condition: Predicate = condition) -> Collect:
                """The plan project(price)(filter(condition)) over the stored rows."""
                scan: Scan = Scan(os.path.join(folder, "lineitem.pkl"))
                return Collect(Project(Filter(scan, condition), ["price"]))

            # each mode keeps the expected rows:
            for mode, rows in zip(
                ("interpreted", "compiled"), self._run_both(make_plan)
            ):
                with self.subTest(constant=name, mode=mode):
                    self.assertListEqual(rows, expected)

    def test_neg_of_a_column_in_a_plan_gives_the_same_rows_interpreted_and_compiled(
        self,
    ) -> None:
        """A filter on ``-price < -10`` keeps the same rows in both modes."""

        def make_plan(folder: str) -> Collect:
            """The plan project(price)(filter(-price < -10)) over the stored rows."""
            scan: Scan = Scan(os.path.join(folder, "lineitem.pkl"))
            return Collect(
                Project(Filter(scan, Lt(Neg(Column("price")), -10)), ["price"])
            )

        # -100.00 and -20.50 are below -10, -7.25 is not:
        for mode, rows in zip(("interpreted", "compiled"), self._run_both(make_plan)):
            with self.subTest(mode=mode):
                self.assertListEqual(rows, [(Decimal("100.00"),), (Decimal("20.50"),)])

    def test_comparison_of_arithmetic_with_a_decimal_follows_duckdb(self) -> None:
        """A float compared with a Decimal or an int compares as DuckDB's DOUBLE, interpreted and compiled."""
        # each comparison with the SQL DuckDB computes for it and the row:
        cases: list[tuple[Predicate, str, list[Any], dict[str, Any]]] = [
            (
                Eq(Div(Column("a"), 10), Decimal("0.1")),
                "SELECT ? / 10 = ?",
                [1, Decimal("0.1")],
                {"a": 1},
            ),
            (
                Eq(Decimal("0.1"), Div(Column("a"), 10)),
                "SELECT ? = ? / 10",
                [Decimal("0.1"), 1],
                {"a": 1},
            ),
            (
                Eq(Mul(Column("price"), 0.5), Decimal("0.1")),
                "SELECT ? * ? = ?",
                [Decimal("0.20"), 0.5, Decimal("0.1")],
                {"price": Decimal("0.20")},
            ),
            (
                Lte(Mul(Column("price"), 0.5), Decimal("0.1")),
                "SELECT ? * ? <= ?",
                [Decimal("0.20"), 0.5, Decimal("0.1")],
                {"price": Decimal("0.20")},
            ),
            (
                Gte(Decimal("0.1"), Mul(Column("price"), 0.5)),
                "SELECT ? >= ? * ?",
                [Decimal("0.1"), Decimal("0.20"), 0.5],
                {"price": Decimal("0.20")},
            ),
            # a BIGINT next to a DOUBLE becomes a DOUBLE, so 2**53 + 1 equals 2**53:
            (
                Eq(Add(Column("i"), 0), float(2**53)),
                "SELECT ?::BIGINT + 0 = ?::DOUBLE",
                [2**53 + 1, float(2**53)],
                {"i": 2**53 + 1},
            ),
            (
                Eq(float(2**53), Add(Column("i"), 0)),
                "SELECT ?::DOUBLE = ?::BIGINT + 0",
                [float(2**53), 2**53 + 1],
                {"i": 2**53 + 1},
            ),
        ]
        connection: duckdb.DuckDBPyConnection = self.enterContext(
            duckdb.connect(":memory:")
        )
        for comparison, sql, parameters, row in cases:
            with self.subTest(comparison=str(comparison)):
                # DuckDB's answer, true in each case:
                answer: tuple[Any, ...] | None = connection.execute(
                    sql, parameters
                ).fetchone()
                assert answer is not None
                self.assertIs(answer[0], True)

                # the interpreter and the compiled code with its imports give it:
                self.assertIs(comparison.evaluate(row), True)
                namespace: dict[str, Any] = {"tup": row}
                exec(  # pylint: disable=exec-used
                    "\n".join(sorted(comparison.imports())), namespace
                )
                compiled: Any = eval(  # pylint: disable=eval-used
                    comparison.compile(), namespace
                )
                self.assertIs(compiled, True)

    def test_comparison_without_arithmetic_compiles_to_a_call_of_compare(
        self,
    ) -> None:
        """A comparison without an arithmetic operand also compiles to a call of ``compare`` and imports its module."""
        comparison: Lt = Lt(Column("price"), Decimal("0.1"))

        # the code calls compare of the module arithmetic:
        self.assertEqual(
            comparison.compile(),
            "arithmetic.compare('<', tup['price'], Decimal('0.1'))",
        )
        self.assertEqual(
            comparison.imports(),
            {
                "from decimal import Decimal",
                "from system.query_processing import arithmetic",
            },
        )

        # an arithmetic operand is compiled into the call of compare:
        self.assertEqual(
            Lt(Neg(Column("price")), 0).compile(),
            "arithmetic.compare('<', arithmetic.neg(tup['price']), 0)",
        )

    def test_division_by_zero_in_a_filter_follows_duckdb_interpreted_and_compiled(
        self,
    ) -> None:
        """A filter over a division by zero keeps DuckDB's rows in both modes: ``price / 0`` is ``inf``, larger than
        every finite number, ``0 / 0`` is NaN, which equals NaN and is larger than ``inf``.
        """
        zero: Sub = Sub(Column("quantity"), Column("quantity"))
        # each filter with the SQL DuckDB runs for it:
        cases: list[tuple[Predicate, str]] = [
            (Gt(Div(Column("price"), zero), 1e308), "price / (q - q) > 1e308"),
            (Lt(Div(Neg(Column("price")), zero), -1e308), "-price / (q - q) < -1e308"),
            (
                Eq(Div(zero, zero), Div(zero, zero)),
                "(q - q) / (q - q) = (q - q) / (q - q)",
            ),
            (
                Gt(Div(zero, zero), Div(Column("price"), zero)),
                "(q - q) / (q - q) > price / (q - q)",
            ),
            # only the row without a discount gives NaN:
            (
                Eq(Div(Column("discount"), zero), Div(zero, zero)),
                "discount / (q - q) = (q - q) / (q - q)",
            ),
        ]
        connection: duckdb.DuckDBPyConnection = self.enterContext(
            duckdb.connect(":memory:")
        )
        values: str = ", ".join(
            f"({row['price']}, {row['discount']}, {row['quantity']})"
            for row in self.ROWS
        )
        for condition, sql in cases:
            with self.subTest(condition=str(condition)):
                # DuckDB's prices of the rows that pass:
                expected: list[tuple[Any, ...]] = connection.execute(
                    f"SELECT price FROM (VALUES {values}) t(price, discount, q) WHERE {sql}"
                ).fetchall()

                def make_plan(folder: str, condition: Predicate = condition) -> Collect:
                    """The plan project(price)(filter(condition)) over the stored rows."""
                    scan: Scan = Scan(os.path.join(folder, "lineitem.pkl"))
                    return Collect(Project(Filter(scan, condition), ["price"]))

                # both modes keep the same rows, all three or the one without a discount:
                self.assertIn(len(expected), (1, 3))
                for rows in self._run_both(make_plan):
                    self.assertListEqual(rows, expected)

    def test_runtime_errors_are_the_same_interpreted_and_compiled(self) -> None:
        """A Decimal result of more than 38 digits is a ValueError and a string operand a TypeError, in both
        modes."""
        cases: list[tuple[Value, type[Exception]]] = [
            (Mul(Column("price"), Decimal("1E+37")), ValueError),
            (Add(Column("label"), 1), TypeError),
        ]
        for value, error in cases:
            with self.subTest(value=str(value)):

                def make_plan(folder: str) -> Collect:
                    """The plan filter(value < 0) over rows that have a label."""
                    scan: Scan = Scan(os.path.join(folder, "lineitem.pkl"))
                    return Collect(Filter(scan, Lt(value, 0)))

                # each mode raises the same error on the first row:
                with tempfile.TemporaryDirectory() as folder:
                    store_relations(
                        {"lineitem": [dict(row, label="x") for row in self.ROWS]},
                        folder,
                    )
                    with self.assertRaises(error):
                        interpret(make_plan(folder))
                    with self.assertRaises(error):
                        run_code(make_plan(folder).compile())

    def test_compiled_neg_imports_the_module_and_decimal(self) -> None:
        """A standalone Neg over a Decimal constant compiles into code that needs both imports."""
        negated: Neg = Neg(Sub(Column("price"), Decimal("0.50")))

        # the imports of the module arithmetic and of Decimal:
        self.assertEqual(
            negated.imports(),
            {
                "from system.query_processing import arithmetic",
                "from decimal import Decimal",
            },
        )

        # the code with these imports gives the interpreter's value:
        code: str = "\n".join(sorted(negated.imports()))
        namespace: dict[str, Any] = {"tup": {"price": Decimal("0.25")}}
        exec(code, namespace)  # pylint: disable=exec-used
        result: Any = eval(negated.compile(), namespace)  # pylint: disable=eval-used
        self.assertSameNumber(result, Decimal("0.25"))
        self.assertSameNumber(
            negated.evaluate({"price": Decimal("0.25")}), Decimal("0.25")
        )

    def test_sql_text_evaluated_by_duckdb_gives_the_same_value(self) -> None:
        """``str()`` of an expression is SQL that DuckDB evaluates to the same value; no ``--`` appears."""
        expressions: list[Value] = [
            Mul(Decimal("1.50"), Sub(1, Decimal("0.05"))),
            Neg(Neg(7)),
            Sub(5, -3),
            Add(Neg(Decimal("0.00")), Decimal("1.5")),
            Div(Mul(2, 3), Sub(10, 6)),
            Sub(Sub(10, 4), Sub(3, 1)),
        ]
        connection: duckdb.DuckDBPyConnection = self.enterContext(
            duckdb.connect(":memory:")
        )
        for expression in expressions:
            with self.subTest(sql=str(expression)):
                # the text has no SQL comment:
                self.assertNotIn("--", str(expression))

                # DuckDB's value of the text equals the expression's:
                row: tuple[Any, ...] | None = connection.execute(
                    f"SELECT {expression}"
                ).fetchone()
                assert row is not None
                self.assertSameNumber(expression.evaluate({}), row[0])

    def test_sql_text_over_columns_evaluated_by_duckdb_gives_the_same_value(
        self,
    ) -> None:
        """``str()`` of an expression over columns is SQL that DuckDB evaluates on a table to the same values."""
        expressions: list[Value] = [
            Mul(Column("price"), Sub(1, Column("discount"))),
            Mul(
                Mul(Column("price"), Sub(1, Column("discount"))), Add(1, Column("tax"))
            ),
            Neg(Mul(Column("price"), Column("quantity"))),
            Div(Column("price"), Column("quantity")),
            Sub(Column("tax"), Neg(Column("discount"))),
        ]
        # a table of the rows, with TPC-H's column types:
        connection: duckdb.DuckDBPyConnection = self.enterContext(
            duckdb.connect(":memory:")
        )
        connection.execute(
            "CREATE TABLE lineitem (price DECIMAL(15,2), discount DECIMAL(15,2), "
            "tax DECIMAL(15,2), quantity INTEGER)"
        )
        for row in self.ROWS:
            connection.execute(
                "INSERT INTO lineitem VALUES (?, ?, ?, ?)",
                [row["price"], row["discount"], row["tax"], row["quantity"]],
            )

        for expression in expressions:
            with self.subTest(sql=str(expression)):
                # DuckDB's values of the text, in the order of the rows:
                rows: list[tuple[Any, ...]] = connection.execute(
                    f"SELECT {expression} FROM lineitem ORDER BY rowid"
                ).fetchall()

                # equal the values of the expression on each row:
                for row, (expected,) in zip(self.ROWS, rows, strict=True):
                    self.assertSameNumber(expression.evaluate(row), expected)

    def test_equality_hash_and_columns_are_structural(self) -> None:
        """Equal operands of the same class give equal expressions; the class counts; columns are collected."""
        product: Mul = Mul(Column("price"), Sub(1, Column("discount")))

        # equal structure, equal hash; another class differs:
        self.assertEqual(product, Mul(Column("price"), Sub(1, Column("discount"))))
        self.assertEqual(
            hash(product), hash(Mul(Column("price"), Sub(1, Column("discount"))))
        )
        self.assertNotEqual(Add(1, 2), Sub(1, 2))
        self.assertNotEqual(Neg(1), Constant(-1))

        # the columns are those of the operands; the repr shows the tree:
        self.assertEqual(product.columns(), {"price", "discount"})
        self.assertEqual(
            repr(product), "Mul(Column('price'), Sub(Constant(1), Column('discount')))"
        )

    def test_operands_that_are_no_numbers_are_refused_when_built(self) -> None:
        """A predicate, ``None``, a ``bool`` or a constant that is no number is a TypeError when built."""
        operands: list[Any] = [
            Eq(Column("a"), 1),
            None,
            True,
            "1",
            Constant("1"),
            Constant(datetime.date(2024, 1, 1)),
        ]
        for operand in operands:
            with self.subTest(operand=operand):
                # on the right, on the left and under Neg:
                with self.assertRaises(TypeError):
                    Add(Column("a"), operand)
                with self.assertRaises(TypeError):
                    Div(operand, Column("a"))
                with self.assertRaises(TypeError):
                    Neg(operand)

    def test_decimal_operands_that_are_not_finite_are_refused_when_built(
        self,
    ) -> None:
        """A Decimal NaN or infinity is a ValueError when built, as for a constant; a float NaN or infinity is an
        operand as in DuckDB."""
        # a Decimal that is not finite is refused:
        for number in (Decimal("NaN"), Decimal("-Infinity")):
            with self.subTest(number=number):
                with self.assertRaises(ValueError):
                    Add(Column("a"), number)
                with self.assertRaises(ValueError):
                    Neg(number)

        # a float that is not finite computes in both modes, e.g. 1 - inf is -inf:
        difference: Sub = Sub(Column("a"), math.inf)
        self.assertEqual(difference.evaluate({"a": 1}), -math.inf)
        compiled: Any = eval(  # pylint: disable=eval-used
            difference.compile(), {"arithmetic": arithmetic, "tup": {"a": 1}}
        )
        self.assertEqual(compiled, -math.inf)

    def test_expressions_are_immutable(self) -> None:
        """Neither an operand can be set nor an attribute deleted."""
        product: Mul = Mul(Column("price"), 2)
        negated: Neg = Neg(Column("price"))

        # setting an operand fails, as does deleting one:
        with self.assertRaises(AttributeError):
            product.left = Column("tax")  # type: ignore[misc]
        with self.assertRaises(AttributeError):
            negated.operand = Column("tax")  # type: ignore[misc]
        with self.assertRaises(AttributeError):
            del product.right

        # the expression is unchanged:
        self.assertEqual(product, Mul(Column("price"), 2))


if __name__ == "__main__":
    unittest.main()
