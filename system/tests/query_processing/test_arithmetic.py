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

        The sign tells a negative zero apart, which equals a positive zero.

        :param actual: The computed number.
        :param expected: DuckDB's number.
        """
        self.assertIs(type(actual), type(expected))
        self.assertEqual(actual, expected)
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
        for number in (5, -5, Decimal("1.50"), Decimal("0.00"), 2.5):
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
        """A ``bool``, a ``str``, a date and ``None`` are no operands of arithmetic."""
        for operand in (True, "1", datetime.date(2024, 1, 1), None):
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

    def test_results_without_a_value_of_duckdb_are_a_value_error(self) -> None:
        """Non-finite operands and results, a division by zero and a Decimal beyond 38 digits are a ValueError."""
        computations: list[tuple[str, Callable[[], Number]]] = [
            ("nan operand", lambda: arithmetic.add(float("nan"), 1)),
            ("infinite Decimal", lambda: arithmetic.mul(Decimal("Infinity"), 1)),
            ("NaN Decimal to neg", lambda: arithmetic.neg(Decimal("NaN"))),
            ("division by zero", lambda: arithmetic.div(1, 0)),
            ("division by 0.0", lambda: arithmetic.div(1, 0.0)),
            (
                "division by 0.00",
                lambda: arithmetic.div(Decimal("1.5"), Decimal("0.00")),
            ),
            ("0 / 0", lambda: arithmetic.div(0, 0)),
            ("infinite float to neg", lambda: arithmetic.neg(float("inf"))),
            ("nan on the left of div", lambda: arithmetic.div(float("nan"), 1)),
            ("huge Decimal to a float", lambda: arithmetic.div(1, Decimal("1E+400"))),
            ("float overflow", lambda: arithmetic.mul(1e308, 10)),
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

    def test_comparison_without_arithmetic_compiles_to_python_operators(
        self,
    ) -> None:
        """A comparison without an arithmetic operand compiles to Python's operator and needs no module."""
        comparison: Lt = Lt(Column("price"), Decimal("0.1"))

        # the code is Python's comparison, without a call of the module arithmetic:
        self.assertEqual(comparison.compile(), "tup['price'] < Decimal('0.1')")
        self.assertEqual(comparison.imports(), {"from decimal import Decimal"})

        # an arithmetic operand makes it a call of compare:
        self.assertEqual(
            Lt(Neg(Column("price")), 0).compile(),
            "arithmetic.compare('<', arithmetic.neg(tup['price']), 0)",
        )

    def test_runtime_errors_are_the_same_interpreted_and_compiled(self) -> None:
        """A division by zero is a ValueError and a string operand a TypeError, in both modes."""
        cases: list[tuple[Value, type[Exception]]] = [
            (
                Div(Column("price"), Sub(Column("quantity"), Column("quantity"))),
                ValueError,
            ),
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

    def test_operands_that_are_not_finite_are_refused_when_built(self) -> None:
        """A NaN or infinite number is a ValueError when built, as for a constant."""
        for number in (
            float("nan"),
            float("inf"),
            Decimal("NaN"),
            Decimal("-Infinity"),
        ):
            with self.subTest(number=number):
                with self.assertRaises(ValueError):
                    Add(Column("a"), number)
                with self.assertRaises(ValueError):
                    Neg(number)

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
