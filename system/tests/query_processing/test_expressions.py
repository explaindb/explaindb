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
"""Tests for predicates as expression trees and their use in the operator ``Filter``."""

import ast
import contextlib
import datetime
import io
import itertools
import math
import os
import pickle
import re
import tempfile
import unittest
from decimal import Decimal
from typing import Any, Callable, cast
from unittest import mock

import duckdb

from system.query_processing import arithmetic, strings
from system.query_processing.expressions import (
    Add,
    AggregateCall,
    AggregateFunction,
    And,
    Case,
    CharLength,
    Column,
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
    Substring,
    Trim,
    Upper,
    Value,
    aggregates_in,
)
from system.query_processing.operators import (
    SHJ,
    Collect,
    Count,
    Filter,
    Print,
    Relation,
    Scan,
)

# a few line items in the style of TPC-H, used by the end-to-end tests of Filter:
LINEITEMS: list[dict[str, Any]] = [
    {
        "orderkey": 1,
        "price": Decimal("9.50"),
        "shipdate": datetime.date(1993, 12, 31),
        "flag": "R",
    },
    {
        "orderkey": 2,
        "price": Decimal("12.00"),
        "shipdate": datetime.date(1994, 1, 1),
        "flag": "N",
    },
    {
        "orderkey": 3,
        "price": Decimal("11.00"),
        "shipdate": datetime.date(1994, 6, 15),
        "flag": "A",
    },
    {
        "orderkey": 4,
        "price": Decimal("3.25"),
        "shipdate": datetime.date(1995, 2, 1),
        "flag": "R",
    },
    {
        "orderkey": 5,
        "price": Decimal("20.00"),
        "shipdate": datetime.date(1992, 3, 3),
        "flag": "N",
    },
]


def run_code(code: str) -> list[tuple]:
    """Run the Python code that a plan with the sink ``Collect`` at its root was compiled into.

    :param code: The generated code; it binds ``result`` to the list of rows.
    :return: The rows that the code collects.
    """
    loc: dict[str, Any] = {"result": None}
    # the code comes from plans that the tests built themselves:
    exec(code, {}, loc)  # pylint: disable=exec-used
    return loc["result"]


def eval_compiled(expression: Expression, row: dict[str, Any]) -> Any:
    """Evaluate the compiled code of an expression on a row, after the import lines it needs, as a compiled plan does.

    :param expression: The expression.
    :param row: The row, bound to ``tup``.
    :return: The value of the compiled code.
    """
    namespace: dict[str, Any] = {"tup": row}
    # the import lines and the code come from expressions that the tests built themselves:
    imports: str = "\n".join(sorted(expression.imports()))
    exec(imports, namespace)  # pylint: disable=exec-used
    return eval(expression.compile(), namespace)  # pylint: disable=eval-used


class TestEvaluate(unittest.TestCase):
    """Evaluating expressions on a row."""

    def test_column_and_constant(self) -> None:
        """A column gives the value of the row, a constant gives its own value."""
        row: dict[str, Any] = {"price": 7, "name": "Ada"}
        self.assertEqual(Column("price").evaluate(row), 7)
        self.assertEqual(Constant("Bob").evaluate(row), "Bob")

    def test_comparisons(self) -> None:
        """Each comparison compares the two operands as Python does."""
        row: dict[str, Any] = {"price": 10}

        # every comparison of price = 10 with 10 and with 11:
        expected: list[tuple[Predicate, bool]] = [
            (Eq(Column("price"), 10), True),
            (Eq(Column("price"), 11), False),
            (Ne(Column("price"), 10), False),
            (Ne(Column("price"), 11), True),
            (Lt(Column("price"), 10), False),
            (Lt(Column("price"), 11), True),
            (Lte(Column("price"), 10), True),
            (Lte(Column("price"), 9), False),
            (Gt(Column("price"), 10), False),
            (Gt(Column("price"), 9), True),
            (Gte(Column("price"), 10), True),
            (Gte(Column("price"), 11), False),
        ]
        for predicate, result in expected:
            with self.subTest(predicate=repr(predicate)):
                self.assertIs(predicate.evaluate(row), result)

    def test_plain_operand_becomes_constant(self) -> None:
        """A plain value given as operand of a comparison is wrapped into a Constant."""
        # both sides of a comparison may be plain values:
        comparison: Lt = Lt(3, Column("price"))
        self.assertEqual(comparison.left, Constant(3))
        self.assertEqual(comparison.right, Column("price"))

        # a column stays the very same object:
        column: Column = Column("price")
        self.assertIs(Eq(column, "x").left, column)

    def test_connectives_and_is_null(self) -> None:
        """And, Or, Not and IsNull combine and test values as in Python."""
        row: dict[str, Any] = {"price": 10, "discount": None}
        cheap: Lt = Lt(Column("price"), 20)
        expensive: Gt = Gt(Column("price"), 100)

        # And needs all parts, Or one part:
        self.assertIs(And(cheap, expensive).evaluate(row), False)
        self.assertIs(And(cheap, Not(expensive)).evaluate(row), True)
        self.assertIs(Or(cheap, expensive).evaluate(row), True)
        self.assertIs(Or(expensive, Not(cheap)).evaluate(row), False)

        # IsNull is true only for None:
        self.assertIs(IsNull(Column("discount")).evaluate(row), True)
        self.assertIs(IsNull(Column("price")).evaluate(row), False)

    def test_connectives_of_one_and_three_parts(self) -> None:
        """And and Or with one part give that part's value; with three parts they combine all three.

        Would fail if a connective with one part compiled into a dangling ``and``/``or``, or ignored a third part.
        """
        a: Lt = Lt(Column("a"), 1)
        b: Gt = Gt(Column("b"), 2)
        c: Eq = Eq(Column("c"), 3)

        # one part: the compiled code is the part's code, and And and Or give the part's value:
        self.assertEqual(And(a).compile(), "arithmetic.compare('<', tup['a'], 1)")
        self.assertEqual(Or(a).compile(), "arithmetic.compare('<', tup['a'], 1)")

        # three parts: the compiled code joins all three without parentheses:
        self.assertEqual(
            And(a, b, c).compile(),
            "arithmetic.compare('<', tup['a'], 1) and arithmetic.compare('>', tup['b'], 2)"
            " and arithmetic.compare('==', tup['c'], 3)",
        )
        self.assertEqual(
            Or(a, b, c).compile(),
            "arithmetic.compare('<', tup['a'], 1) or arithmetic.compare('>', tup['b'], 2)"
            " or arithmetic.compare('==', tup['c'], 3)",
        )

        # evaluated and compiled agree on rows where only the third part decides:
        cases: list[tuple[Predicate, dict[str, Any], bool]] = [
            (And(a), {"a": 0}, True),
            (Or(a), {"a": 5}, False),
            (And(a, b, c), {"a": 0, "b": 3, "c": 3}, True),
            (And(a, b, c), {"a": 0, "b": 3, "c": 4}, False),
            (Or(a, b, c), {"a": 5, "b": 0, "c": 3}, True),
            (Or(a, b, c), {"a": 5, "b": 0, "c": 4}, False),
        ]
        for predicate, row, result in cases:
            with self.subTest(predicate=str(predicate), row=row):
                self.assertIs(predicate.evaluate(row), result)
                self.assertIs(eval_compiled(predicate, row), result)


class TestNanAndNone(unittest.TestCase):
    """Comparisons of NaN and None follow DuckDB, interpreted and compiled."""

    def test_two_nans_are_equal(self) -> None:
        """Two columns that hold different NaN objects are equal, as DuckDB's NaN equals NaN."""
        row: dict[str, Any] = {"x": math.nan, "y": float("nan")}
        self.assertIsNot(row["x"], row["y"])

        # = is true and <> false in both modes:
        for predicate, result in [
            (Eq(Column("x"), Column("y")), True),
            (Ne(Column("x"), Column("y")), False),
        ]:
            with self.subTest(predicate=str(predicate)):
                self.assertIs(predicate.evaluate(row), result)
                self.assertIs(eval_compiled(predicate, row), result)

    def test_a_comparison_with_none_is_false_as_in_duckdb(self) -> None:
        """A comparison with None (NULL) is false for every operator, also None against None or a NaN, as DuckDB's
        comparison with NULL is NULL and keeps no row."""
        cases: list[tuple[Predicate, dict[str, Any], str]] = [
            (Eq(Column("x"), 1), {"x": None}, "NULL = 1"),
            (Ne(Column("x"), 1), {"x": None}, "NULL <> 1"),
            (Eq(Column("x"), Column("y")), {"x": None, "y": None}, "NULL = NULL"),
            (
                Eq(Column("x"), Column("y")),
                {"x": None, "y": math.nan},
                "NULL = 'nan'::DOUBLE",
            ),
            (Lt(Column("x"), 1), {"x": None}, "NULL < 1"),
            (
                Gt(Column("x"), Column("y")),
                {"x": math.nan, "y": None},
                "'nan'::DOUBLE > NULL",
            ),
        ]
        connection: duckdb.DuckDBPyConnection = duckdb.connect(":memory:")
        self.addCleanup(connection.close)
        for predicate, row, sql in cases:
            with self.subTest(predicate=str(predicate), row=row):
                # DuckDB keeps no row for the condition:
                result: tuple[Any, ...] | None = connection.execute(
                    f"SELECT count(*) FROM (VALUES (1)) t(a) WHERE {sql}"
                ).fetchone()
                self.assertEqual(result, (0,))

                # the comparison is false in both modes:
                self.assertIs(predicate.evaluate(row), False)
                self.assertIs(eval_compiled(predicate, row), False)

    def test_null_is_none_in_arithmetic_and_comparisons(self) -> None:
        """The value Null is None in both modes: arithmetic over it is None, a comparison with it false."""
        row: dict[str, Any] = {"x": 2}

        # Null itself, arithmetic over it and its negation are None:
        for value in (
            Null(),
            Add(Column("x"), Null()),
            Mul(Null(), 2),
            Neg(Null()),
        ):
            with self.subTest(value=str(value)):
                self.assertIsNone(value.evaluate(row))
                self.assertIsNone(eval_compiled(value, row))

        # a comparison with it is false, also = and <>:
        for predicate in (Eq(Column("x"), Null()), Ne(Null(), Column("x"))):
            with self.subTest(predicate=str(predicate)):
                self.assertIs(predicate.evaluate(row), False)
                self.assertIs(eval_compiled(predicate, row), False)

    def test_null_text_and_equality(self) -> None:
        """Null is written NULL in SQL and ``Null()`` as a repr; every Null equals every other, no constant."""
        self.assertEqual(str(Gt(Column("x"), Null())), "x > NULL")
        self.assertEqual(repr(Null()), "Null()")
        self.assertEqual(Null(), Null())
        self.assertEqual(hash(Null()), hash(Null()))
        self.assertNotEqual(Null(), Constant(0))


def eval_compiled_false(predicate: Predicate, row: dict[str, Any]) -> Any:
    """Evaluate the compiled test of a predicate for FALSE on a row, see :func:`eval_compiled`.

    :param predicate: The predicate.
    :param row: The row, bound to ``tup``.
    :return: The value of the compiled code of :meth:`Predicate.compile_false`.
    """
    namespace: dict[str, Any] = {"tup": row}
    # the import lines and the code come from predicates that the tests built themselves:
    exec("\n".join(sorted(predicate.imports())), namespace)  # pylint: disable=exec-used
    return eval(predicate.compile_false(), namespace)  # pylint: disable=eval-used


def truth_value(
    predicate: Predicate, row: dict[str, Any], compiled: bool
) -> bool | None:
    """The value of a predicate in SQL's three-valued logic, from its two tests.

    :param predicate: The predicate.
    :param row: The row.
    :param compiled: Whether to run the compiled tests instead of the interpreted ones.
    :return: True for TRUE, False for FALSE, None for UNKNOWN.
    :raises AssertionError: If both tests are true, which no predicate may be.
    """
    is_true: Any = (
        eval_compiled(predicate, row) if compiled else predicate.evaluate(row)
    )
    is_false: Any = (
        eval_compiled_false(predicate, row)
        if compiled
        else predicate.evaluate_false(row)
    )
    assert type(is_true) is bool and type(is_false) is bool, (is_true, is_false)
    assert not (is_true and is_false), f"{predicate} is both TRUE and FALSE"
    return True if is_true else False if is_false else None


class TestThreeValuedLogic(unittest.TestCase):
    """Predicates follow SQL's three-valued logic (TRUE, FALSE, UNKNOWN) as DuckDB does, interpreted and compiled.

    A comparison with NULL is UNKNOWN; NOT, AND and OR follow Kleene's logic. Every expected value comes from DuckDB.
    """

    #: the row that makes the leaves TRUE, FALSE and UNKNOWN:
    ROW: dict[str, Any] = {"t": 1, "f": 0, "u": None}

    #: the leaves: a predicate over the row and its SQL over constants:
    LEAVES: dict[str, tuple[Predicate, str]] = {
        "TRUE": (Eq(Column("t"), 1), "(1 = 1)"),
        "FALSE": (Eq(Column("f"), 1), "(0 = 1)"),
        "UNKNOWN": (Eq(Column("u"), 1), "(NULL = 1)"),
    }

    def setUp(self) -> None:
        """Opens a DuckDB connection, closed after the test."""
        self.connection: duckdb.DuckDBPyConnection = duckdb.connect(":memory:")
        self.addCleanup(self.connection.close)

    def duckdb_value(self, sql: str) -> bool | None:
        """The value of a condition over constants in DuckDB.

        :param sql: The condition.
        :return: True, False or None (NULL).
        """
        row: tuple[Any, ...] | None = self.connection.execute(
            f"SELECT {sql}"
        ).fetchone()
        assert row is not None
        return row[0]

    def formulas(self) -> list[tuple[Predicate, str]]:
        """Every predicate of the leaves under NOT, and every AND and OR of two leaves or negated leaves, with its SQL.

        :return: The predicates with their SQL.
        """
        leaves: list[tuple[Predicate, str]] = list(self.LEAVES.values())
        units: list[tuple[Predicate, str]] = leaves + [
            (Not(predicate), f"(NOT {sql})") for predicate, sql in leaves
        ]
        result: list[tuple[Predicate, str]] = list(units)
        for (left, left_sql), (right, right_sql) in itertools.product(units, units):
            result.append((And(left, right), f"({left_sql} AND {right_sql})"))
            result.append((Or(left, right), f"({left_sql} OR {right_sql})"))
        # NOT over a connective, twice NOT, and connectives of three parts:
        result.extend(
            (Not(predicate), f"(NOT {sql})")
            for predicate, sql in list(result)
            if isinstance(predicate, (And, Or))
        )
        unknown, unknown_sql = self.LEAVES["UNKNOWN"]
        true, true_sql = self.LEAVES["TRUE"]
        false, false_sql = self.LEAVES["FALSE"]
        result.extend(
            [
                (Not(Not(unknown)), f"(NOT (NOT {unknown_sql}))"),
                (Not(Not(false)), f"(NOT (NOT {false_sql}))"),
                (
                    And(true, unknown, false),
                    f"({true_sql} AND {unknown_sql} AND {false_sql})",
                ),
                (
                    Or(false, unknown, true),
                    f"({false_sql} OR {unknown_sql} OR {true_sql})",
                ),
                (
                    Not(And(unknown, Or(false, Not(true)))),
                    f"(NOT ({unknown_sql} AND ({false_sql} OR NOT {true_sql})))",
                ),
            ]
        )
        return result

    def test_truth_tables_of_not_and_or_as_duckdb(self) -> None:
        """NOT, AND and OR over TRUE, FALSE and UNKNOWN, also nested, give DuckDB's value in both modes."""
        formulas: list[tuple[Predicate, str]] = self.formulas()
        # every leaf under NOT, and 2 * 36 connectives of two units:
        self.assertGreater(len(formulas), 100)
        values: set[bool | None] = set()
        for predicate, sql in formulas:
            expected: bool | None = self.duckdb_value(sql)
            values.add(expected)
            for compiled in (False, True):
                with self.subTest(sql=sql, compiled=compiled):
                    self.assertIs(truth_value(predicate, self.ROW, compiled), expected)
        # all three values occur:
        self.assertEqual(values, {True, False, None})

    def test_every_comparison_with_null_is_unknown(self) -> None:
        """Every comparison with NULL on either side, or on both, is UNKNOWN, also under NOT, in both modes."""
        operators: list[tuple[type[Predicate], str]] = [
            (Eq, "="),
            (Ne, "<>"),
            (Lt, "<"),
            (Lte, "<="),
            (Gt, ">"),
            (Gte, ">="),
        ]
        sides: list[tuple[Value, Value, str]] = [
            (Column("x"), Null(), "1 {} NULL"),
            (Null(), Column("x"), "NULL {} 1"),
            (Column("u"), Column("x"), "NULL {} 1"),
            (Column("u"), Column("u"), "NULL {} NULL"),
            (Column("n"), Column("u"), "'nan'::DOUBLE {} NULL"),
        ]
        row: dict[str, Any] = {"x": 1, "u": None, "n": math.nan}
        for (comparison, symbol), (left, right, template) in itertools.product(
            operators, sides
        ):
            predicate: Predicate = comparison(left, right)  # type: ignore[call-arg]
            sql: str = template.format(symbol)
            # DuckDB gives NULL for the comparison and for its NOT:
            self.assertIsNone(self.duckdb_value(sql))
            self.assertIsNone(self.duckdb_value(f"NOT ({sql})"))
            for compiled in (False, True):
                with self.subTest(sql=sql, compiled=compiled):
                    self.assertIsNone(truth_value(predicate, row, compiled))
                    self.assertIsNone(truth_value(Not(predicate), row, compiled))

    def test_comparisons_without_null_are_true_or_false(self) -> None:
        """Without NULL, a comparison is TRUE or FALSE and its NOT the opposite, also with NaN and with a DECIMAL
        against a DOUBLE, as DuckDB compares them."""
        values: list[tuple[Any, str]] = [
            (1, "1"),
            (2, "2"),
            (math.nan, "'nan'::DOUBLE"),
            (math.inf, "'inf'::DOUBLE"),
            (Decimal("0.10"), "0.10"),
            (0.1, "0.1::DOUBLE"),
        ]
        operators: list[tuple[type[Predicate], str]] = [
            (Eq, "="),
            (Ne, "<>"),
            (Lt, "<"),
            (Lte, "<="),
            (Gt, ">"),
            (Gte, ">="),
        ]
        for (
            (left, left_sql),
            (right, right_sql),
            (comparison, symbol),
        ) in itertools.product(values, values, operators):
            sql: str = f"{left_sql} {symbol} {right_sql}"
            expected: bool | None = self.duckdb_value(sql)
            predicate: Predicate = comparison(Column("a"), Column("b"))  # type: ignore[call-arg]
            row: dict[str, Any] = {"a": left, "b": right}
            for compiled in (False, True):
                with self.subTest(sql=sql, compiled=compiled):
                    self.assertIs(truth_value(predicate, row, compiled), expected)
                    self.assertIs(
                        truth_value(Not(predicate), row, compiled), not expected
                    )

    def test_like_of_null_is_unknown(self) -> None:
        """LIKE over NULL is UNKNOWN, also NOT LIKE; over a string it is TRUE or FALSE; another value is a TypeError
        in both tests."""
        like: Like = Like(Column("s"), "a%")
        for value, expected in [(None, None), ("abc", True), ("xyz", False)]:
            for compiled in (False, True):
                with self.subTest(value=value, compiled=compiled):
                    self.assertIs(truth_value(like, {"s": value}, compiled), expected)
                    self.assertIs(
                        truth_value(Not(like), {"s": value}, compiled),
                        None if expected is None else not expected,
                    )
        with self.assertRaises(TypeError):
            like.evaluate_false({"s": 5})
        with self.assertRaises(TypeError):
            eval_compiled_false(like, {"s": 5})

    def test_like_with_a_null_pattern_is_unknown(self) -> None:
        """LIKE with a pattern that is no constant is UNKNOWN when the value or the pattern is NULL, also NOT LIKE;
        otherwise TRUE or FALSE, in both modes."""
        like: Like = Like(Column("s"), Column("p"))
        for row, expected in [
            ({"s": "abc", "p": None}, None),
            ({"s": None, "p": "a%"}, None),
            ({"s": "abc", "p": "a%"}, True),
            ({"s": "xyz", "p": "a%"}, False),
        ]:
            for compiled in (False, True):
                with self.subTest(row=row, compiled=compiled):
                    self.assertIs(truth_value(like, row, compiled), expected)
                    self.assertIs(
                        truth_value(Not(like), row, compiled),
                        None if expected is None else not expected,
                    )

    def test_is_null_is_never_unknown(self) -> None:
        """IS NULL is TRUE or FALSE over any value, a column, NULL, arithmetic, a CASE or an aggregate's column, and
        IS NOT NULL the opposite, in both modes."""
        row: dict[str, Any] = {"x": 1, "u": None, "count(*)": 0, "max(x)": None}
        cases: list[tuple[Value, bool]] = [
            (Column("x"), False),
            (Column("u"), True),
            (Null(), True),
            (Constant(5), False),
            (Add(Column("x"), Column("u")), True),
            (Mul(Column("x"), 2), False),
            (Case([(Gt(Column("x"), 5), Column("x"))]), True),
            (Case([(Gt(Column("x"), 5), Column("x"))], Constant(0)), False),
            (AggregateCall("count", None), False),
            (AggregateCall("max", Column("x")), True),
        ]
        for value, expected in cases:
            for compiled in (False, True):
                with self.subTest(value=str(value), compiled=compiled):
                    self.assertIs(truth_value(IsNull(value), row, compiled), expected)
                    self.assertIs(
                        truth_value(Not(IsNull(value)), row, compiled), not expected
                    )

    def test_is_null_of_a_constant_compiles_to_a_boolean(self) -> None:
        """IS NULL of a constant, which is never NULL, compiles to ``False`` and its NOT to ``True``, so the code has
        no ``1 is None``, about which Python warns."""
        for constant in (Constant(1), Constant("a"), Constant(1.5)):
            with self.subTest(constant=str(constant)):
                self.assertEqual(IsNull(constant).compile(), "False")
                self.assertEqual(IsNull(constant).compile_false(), "True")
                self.assertEqual(Not(IsNull(constant)).compile(), "(True)")

    def test_is_not_null_text(self) -> None:
        """The NOT of IS NULL is written IS NOT NULL; arithmetic is put in parentheses."""
        self.assertEqual(str(Not(IsNull(Column("x")))), "x IS NOT NULL")
        self.assertEqual(str(Not(IsNull(Add(Column("x"), 1)))), "(x + 1) IS NOT NULL")
        self.assertEqual(str(IsNull(Mul(Column("x"), 2))), "(x * 2) IS NULL")
        self.assertEqual(str(Not(Not(IsNull(Column("x"))))), "NOT (x IS NOT NULL)")

    def test_case_takes_a_branch_only_if_its_condition_is_true(self) -> None:
        """A condition that is UNKNOWN, also NOT of UNKNOWN, does not choose its branch, as in DuckDB."""
        unknown: Predicate = Eq(Column("u"), 1)
        case: Case = Case(
            [(unknown, Constant(1)), (Not(unknown), Constant(2))], Constant(3)
        )
        self.assertEqual(
            self.duckdb_value(
                "CASE WHEN NULL = 1 THEN 1 WHEN NOT (NULL = 1) THEN 2 ELSE 3 END"
            ),
            3,
        )
        self.assertEqual(case.evaluate(self.ROW), 3)
        self.assertEqual(eval_compiled(case, self.ROW), 3)


class TestCompile(unittest.TestCase):
    """The Python source code that expressions compile into."""

    def test_comparison(self) -> None:
        """A comparison compiles into a call of ``arithmetic.compare`` with the Python operator, a column read and the
        repr of the constant."""
        self.assertEqual(
            Lt(Column("price"), 10).compile(),
            "arithmetic.compare('<', tup['price'], 10)",
        )
        self.assertEqual(
            Eq(Column("flag"), "R").compile(),
            "arithmetic.compare('==', tup['flag'], 'R')",
        )
        self.assertEqual(
            Ne(Column("a"), Column("b")).compile(),
            "arithmetic.compare('!=', tup['a'], tup['b'])",
        )
        self.assertEqual(IsNull(Column("x")).compile(), "tup['x'] is None")

    def test_nesting_is_parenthesised(self) -> None:
        """A nested And/Or and the part of a Not are put in parentheses."""
        a: Lt = Lt(Column("a"), 1)
        b: Gt = Gt(Column("b"), 2)
        c: Eq = Eq(Column("c"), 3)

        # the compiled comparisons a, b and c:
        a_code: str = "arithmetic.compare('<', tup['a'], 1)"
        b_code: str = "arithmetic.compare('>', tup['b'], 2)"
        c_code: str = "arithmetic.compare('==', tup['c'], 3)"

        # And over an Or: only the Or gets parentheses:
        self.assertEqual(
            And(Or(a, b), c).compile(), f"({a_code} or {b_code}) and {c_code}"
        )

        # Not is the test of its part for FALSE, always in parentheses: the opposite comparison, and the other word
        # over the tests of the parts of a connective:
        a_false: str = "arithmetic.compare('>=', tup['a'], 1)"
        b_false: str = "arithmetic.compare('<=', tup['b'], 2)"
        self.assertEqual(Not(a).compile(), f"({a_false})")
        self.assertEqual(
            Or(Not(And(a, b)), c).compile(), f"(({a_false}) or ({b_false})) or {c_code}"
        )

        # an And around the Not keeps the Not's or together:
        self.assertEqual(
            And(Not(And(a, b)), c).compile(),
            f"(({a_false}) or ({b_false})) and {c_code}",
        )


class TestSql(unittest.TestCase):
    """The SQL text that str() gives, which dump prints."""

    def test_comparisons(self) -> None:
        """Comparisons use the SQL operators, so Eq is = and Ne is <>."""
        self.assertEqual(str(Lt(Column("price"), 10)), "price < 10")
        self.assertEqual(str(Eq(Column("price"), 10)), "price = 10")
        self.assertEqual(str(Ne(Column("price"), 10)), "price <> 10")
        self.assertEqual(str(Lte(Column("a"), Column("b"))), "a <= b")
        self.assertEqual(str(IsNull(Column("x"))), "x IS NULL")

    def test_connectives(self) -> None:
        """And, Or and Not use the SQL keywords; nested connectives are put in parentheses."""
        a: Lt = Lt(Column("a"), 1)
        b: Gt = Gt(Column("b"), 2)
        self.assertEqual(str(And(a, Or(a, b))), "a < 1 AND (a < 1 OR b > 2)")
        self.assertEqual(str(Not(b)), "NOT (b > 2)")

    def test_constants(self) -> None:
        """Constants are SQL literals: strings quoted with '' doubled, dates as DATE '…', Decimals as text."""
        self.assertEqual(str(Constant("O'Brien")), "'O''Brien'")
        self.assertEqual(str(Constant(datetime.date(1994, 1, 1))), "DATE '1994-01-01'")
        self.assertEqual(str(Constant(Decimal("0.05"))), "0.05")
        self.assertEqual(str(Constant(2.5)), "2.5")


class TestColumnsAndImports(unittest.TestCase):
    """The columns an expression reads and the imports its compiled code needs."""

    def test_columns(self) -> None:
        """columns() collects the names of all columns in the tree, without constants."""
        predicate: Predicate = And(
            Lt(Column("price"), 10),
            Or(Eq(Column("flag"), "R"), Not(IsNull(Column("discount")))),
            Gt(Column("price"), Column("tax")),
        )
        self.assertEqual(
            predicate.columns(), frozenset({"price", "flag", "discount", "tax"})
        )
        self.assertEqual(Constant(1).columns(), frozenset())

    def test_imports(self) -> None:
        """Decimal and date constants need an import line; int, float and str constants need none; a comparison needs
        the module ``arithmetic``."""
        # each constant type on its own:
        self.assertEqual(
            Constant(Decimal("1.5")).imports(),
            frozenset({"from decimal import Decimal"}),
        )
        self.assertEqual(
            Constant(datetime.date(1994, 1, 1)).imports(),
            frozenset({"import datetime"}),
        )
        self.assertEqual(Constant(1).imports(), frozenset())
        self.assertEqual(
            Lt(Column("a"), 1).imports(),
            frozenset({"from system.query_processing import arithmetic"}),
        )

        # a tree collects the imports of all its constants:
        predicate: Predicate = Or(
            Lt(Column("price"), Decimal("10")),
            Not(Gte(Column("shipdate"), datetime.date(1994, 1, 1))),
            Eq(Column("flag"), "R"),
        )
        self.assertEqual(
            predicate.imports(),
            frozenset(
                {
                    "from decimal import Decimal",
                    "from system.query_processing import arithmetic",
                    "import datetime",
                }
            ),
        )


class TestReprEqualityHash(unittest.TestCase):
    """repr, equality and hash of expressions."""

    def test_repr(self) -> None:
        """repr shows the class names and the repr of the operands."""
        self.assertEqual(
            repr(Lt(Column("price"), 10)), "Lt(Column('price'), Constant(10))"
        )
        self.assertEqual(
            repr(Not(And(IsNull(Column("x")), Eq(Column("y"), "a")))),
            "Not(And(IsNull(Column('x')), Eq(Column('y'), Constant('a'))))",
        )

    def test_equality_and_hash(self) -> None:
        """Expressions built the same way are equal and hash alike; type and class of the node count."""
        # the same tree twice is equal and has the same hash:
        first: Predicate = And(Lt(Column("price"), 10), Not(IsNull(Column("x"))))
        second: Predicate = And(Lt(Column("price"), 10), Not(IsNull(Column("x"))))
        self.assertEqual(first, second)
        self.assertEqual(hash(first), hash(second))

        # a constant of another type, another operator or another column differs:
        self.assertNotEqual(Constant(1), Constant(1.0))
        self.assertNotEqual(Lt(Column("price"), 10), Lte(Column("price"), 10))
        self.assertNotEqual(Lt(Column("price"), 10), Lt(Column("cost"), 10))
        self.assertNotEqual(And(first), Or(first))

    def test_usable_in_a_set(self) -> None:
        """Predicates can be kept in a set, where equal predicates count once."""
        predicates: set[Predicate] = {
            Lt(Column("price"), 10),
            Lt(Column("price"), 10),
            Lt(Column("price"), 10.0),
            Eq(Column("flag"), "R"),
        }
        self.assertEqual(len(predicates), 3)
        self.assertIn(Eq(Column("flag"), "R"), predicates)

    def test_equal_values_of_one_type(self) -> None:
        """Constants of the same type are equal if Python's == says so, e.g. the Decimals 0.0 and -0.0, and hash
        alike; only two float zeros of different signs differ, see
        :meth:`test_float_constants_of_different_sign_differ`.

        Would fail if the hash of a constant differed for two values that == takes as equal, which breaks sets.
        """
        pairs: list[tuple[Constant, Constant]] = [
            (Constant(Decimal("0.0")), Constant(Decimal("-0.0"))),
            (Constant(Decimal("1.0")), Constant(Decimal("1.00"))),
        ]
        for first, second in pairs:
            with self.subTest(first=repr(first), second=repr(second)):
                self.assertEqual(first, second)
                self.assertEqual(hash(first), hash(second))

    def test_float_constants_of_different_sign_differ(self) -> None:
        """``Constant(0.0)`` and ``Constant(-0.0)`` differ and hash differently, as ``1 / -0.0`` is ``-inf`` in
        DuckDB; DuckDB's DECIMAL has no negative zero, see :meth:`test_equal_values_of_one_type`.
        """
        # the float zeros differ, also inside a comparison:
        self.assertNotEqual(Constant(0.0), Constant(-0.0))
        self.assertNotEqual(hash(Constant(0.0)), hash(Constant(-0.0)))
        self.assertNotEqual(Gt(Column("r"), 0.0), Gt(Column("r"), -0.0))
        self.assertEqual(Constant(-0.0), Constant(-0.0))
        self.assertEqual(hash(Constant(-0.0)), hash(Constant(-0.0)))

    def test_comparison_with_unrelated_types(self) -> None:
        """Comparing an expression with an object of another type is left to that object.

        Would fail if ``__eq__`` returned False instead of NotImplemented, so that e.g. ``mock.ANY`` never matched.
        """
        expressions: list[Any] = [
            Column("a"),
            Constant(5),
            Lt(Column("a"), 5),
            And(Lt(Column("a"), 5)),
            Like(Column("a"), "5"),
        ]
        for expression in expressions:
            with self.subTest(expression=repr(expression)):
                # mock.ANY matches every expression, from either side:
                self.assertTrue(expression == mock.ANY)
                self.assertTrue(mock.ANY == expression)

                # a plain value is not equal to the expression, even to a constant of that value:
                self.assertFalse(expression == 5)
                self.assertTrue(expression != 5)


class TestQualifiedColumn(unittest.TestCase):
    """Columns of one relation of a query, named ``relation.column``."""

    def test_name_evaluate_and_compile(self) -> None:
        """A qualified column reads the row under the name ``relation.column``, interpreted and compiled."""
        # the parts and the name that joins them with a dot:
        column: QualifiedColumn = QualifiedColumn("c", "name")
        self.assertEqual(
            (column.relation, column.column, column.name), ("c", "name", "c.name")
        )

        # a row of a join holds the column under its qualified name:
        row: dict[str, Any] = {"c.name": "Ada", "n.name": "FRANCE"}
        self.assertEqual(column.evaluate(row), "Ada")
        self.assertEqual(column.compile(), "tup['c.name']")
        self.assertEqual(column.columns(), frozenset({"c.name"}))

    def test_str(self) -> None:
        """str gives the column as in SQL, also inside a comparison."""
        # the column alone:
        self.assertEqual(str(QualifiedColumn("n1", "name")), "n1.name")

        # both sides of a join condition:
        self.assertEqual(
            str(Eq(QualifiedColumn("n1", "id"), QualifiedColumn("c", "nation_id"))),
            "n1.id = c.nation_id",
        )

    def test_repr(self) -> None:
        """repr names the class and both parts, so it differs from the repr of a plain column of the same name."""
        self.assertEqual(
            repr(QualifiedColumn("n1", "name")), "QualifiedColumn('n1', 'name')"
        )

    def test_equality_and_hash(self) -> None:
        """Qualified columns with equal parts are equal; a plain column of the same name is not."""
        # equal parts give equal columns with equal hashes:
        self.assertEqual(QualifiedColumn("c", "id"), QualifiedColumn("c", "id"))
        self.assertEqual(
            hash(QualifiedColumn("c", "id")), hash(QualifiedColumn("c", "id"))
        )
        self.assertNotEqual(QualifiedColumn("c", "id"), QualifiedColumn("o", "id"))

        # a plain column named "c.id" differs, from both sides of ==:
        self.assertNotEqual(QualifiedColumn("c", "id"), Column("c.id"))
        self.assertNotEqual(Column("c.id"), QualifiedColumn("c", "id"))
        self.assertEqual(len({QualifiedColumn("c", "id"), Column("c.id")}), 2)

    def test_inequality_inside_a_comparison(self) -> None:
        """A comparison on a plain column named ``a.x`` differs from the same comparison on the qualified ``a.x``.

        Would fail if comparisons compared only the names of their columns, so that a predicate on a plain
        column could stand in for one on a qualified column in a set of predicates.
        """
        plain: Predicate = Eq(Column("a.x"), 1)
        qualified: Predicate = Eq(QualifiedColumn("a", "x"), 1)
        self.assertNotEqual(plain, qualified)
        self.assertNotEqual(qualified, plain)
        self.assertEqual(len({plain, qualified}), 2)

    def test_invalid_parts(self) -> None:
        """A relation or column part that does not match ``[a-z_][a-z0-9_]*``, or is no exact str, is refused."""

        class Name(str):
            """A subclass of str, which could change how the name is printed."""

        # every bad part, given once as the relation and once as the column:
        bad_parts: list[Any] = ["N1", "n.1", "", "1n", None, 1, Name("n1")]
        for part in bad_parts:
            with self.subTest(part=repr(part), kind="relation"):
                with self.assertRaises(ValueError) as caught:
                    QualifiedColumn(part, "name")
                self.assertIn(
                    f"relation name {part!r} does not match", str(caught.exception)
                )
            with self.subTest(part=repr(part), kind="column"):
                with self.assertRaises(ValueError) as caught:
                    QualifiedColumn("n1", part)
                self.assertIn(
                    f"column name {part!r} does not match", str(caught.exception)
                )


class TestAggregateCall(unittest.TestCase):
    """An aggregate call names the column of an aggregate: above the grouping it reads that column."""

    def test_text_evaluate_and_compile(self) -> None:
        """The text is SQL, and evaluating or compiling reads the column named by the text."""
        total: AggregateCall = AggregateCall(
            "sum", Add(QualifiedColumn("o", "total"), 1)
        )
        count: AggregateCall = AggregateCall("count", None)
        self.assertEqual(str(total), "sum(o.total + 1)")
        self.assertEqual(str(count), "count(*)")

        # the row above the grouping holds the aggregates under their texts:
        row: dict[str, Any] = {"sum(o.total + 1)": Decimal("3.50"), "count(*)": 2}
        self.assertEqual(total.evaluate(row), Decimal("3.50"))
        self.assertEqual(count.evaluate(row), 2)
        self.assertEqual(count.compile(), "tup['count(*)']")
        self.assertEqual(total.compile(), "tup['sum(o.total + 1)']")

    def test_columns_children_and_imports(self) -> None:
        """The call reads its own column; its child is the argument; the compiled code needs no import."""
        argument: Add = Add(QualifiedColumn("o", "total"), Decimal("1.5"))
        call: AggregateCall = AggregateCall("avg", argument)
        self.assertEqual(call.columns(), {"avg(o.total + 1.5)"})
        self.assertEqual(call.children(), (argument,))
        self.assertEqual(AggregateCall("count", None).children(), ())
        self.assertEqual(call.imports(), frozenset())

        # arithmetic over a call reads the call's column:
        self.assertEqual(Add(call, 1).columns(), {"avg(o.total + 1.5)"})

    def test_repr_equality_and_hash(self) -> None:
        """Calls are equal if function and argument are equal."""
        column: QualifiedColumn = QualifiedColumn("o", "id")
        self.assertEqual(
            repr(AggregateCall("max", column)),
            "AggregateCall('max', QualifiedColumn('o', 'id'))",
        )
        self.assertEqual(AggregateCall("max", column), AggregateCall("max", column))
        self.assertEqual(
            hash(AggregateCall("max", column)), hash(AggregateCall("max", column))
        )
        self.assertNotEqual(AggregateCall("max", column), AggregateCall("min", column))
        self.assertNotEqual(
            AggregateCall("count", column), AggregateCall("count", None)
        )
        self.assertNotEqual(AggregateCall("max", column), column)

    def test_distinct_count(self) -> None:
        """``count(DISTINCT x)`` reads the column named by its text, differs from ``count(x)``, every function of a
        value may be distinct, and ``count(*)`` may not."""
        column: QualifiedColumn = QualifiedColumn("o", "id")
        distinct: AggregateCall = AggregateCall("count", column, distinct=True)

        # the text, the representation and the column read above the grouping:
        self.assertEqual(str(distinct), "count(DISTINCT o.id)")
        self.assertEqual(
            repr(distinct),
            "AggregateCall('count', QualifiedColumn('o', 'id'), distinct=True)",
        )
        self.assertEqual(distinct.compile(), "tup['count(DISTINCT o.id)']")

        # equal to the same distinct count only:
        self.assertEqual(distinct, AggregateCall("count", column, distinct=True))
        self.assertEqual(
            hash(distinct), hash(AggregateCall("count", column, distinct=True))
        )
        self.assertNotEqual(distinct, AggregateCall("count", column))

        # every other function of a value can be distinct, too, and is written so:
        functions: list[AggregateFunction] = ["sum", "avg", "min", "max"]
        for function in functions:
            with self.subTest(function=function):
                call: AggregateCall = AggregateCall(function, column, distinct=True)
                self.assertEqual(str(call), f"{function}(DISTINCT o.id)")
                self.assertNotEqual(call, AggregateCall(function, column))

        # count(*) counts rows and cannot be distinct:
        with self.assertRaisesRegex(ValueError, "distinct values"):
            AggregateCall("count", None, distinct=True)

    def test_refused_calls(self) -> None:
        """An unknown function, a missing argument, a nested aggregate and a predicate as the argument are refused."""
        column: QualifiedColumn = QualifiedColumn("o", "id")
        cases: list[tuple[Callable[[], Any], type[Exception], str]] = [
            (lambda: AggregateCall("median", column), ValueError, "unknown aggregate"),  # type: ignore[arg-type]
            (lambda: AggregateCall("sum", None), ValueError, "sum needs an argument"),
            (
                lambda: AggregateCall("sum", Add(AggregateCall("count", None), 1)),
                ValueError,
                "cannot be nested",
            ),
            (lambda: AggregateCall("min", Gt(column, 1)), TypeError, "aggregates a Value"),  # type: ignore[arg-type]
        ]
        for build, error, message in cases:
            with self.subTest(message=message):
                with self.assertRaisesRegex(error, message):
                    build()

    def test_aggregates_in(self) -> None:
        """The calls of an expression are found in order, with repetitions, also inside comparisons."""
        count: AggregateCall = AggregateCall("count", None)
        total: AggregateCall = AggregateCall("sum", QualifiedColumn("o", "total"))
        self.assertEqual(
            aggregates_in(Gt(Add(total, count), count)), [total, count, count]
        )
        self.assertEqual(aggregates_in(QualifiedColumn("o", "id")), [])

    def test_comparison_with_a_call_compares_as_duckdb(self) -> None:
        """A DECIMAL aggregate compared with a float is compared as DOUBLE, as DuckDB compares 0.10 = 1 / 10."""
        total: AggregateCall = AggregateCall("sum", QualifiedColumn("o", "total"))
        row: dict[str, Any] = {"sum(o.total)": Decimal("0.10")}
        self.assertTrue(Eq(total, 1 / 10).evaluate(row))
        self.assertEqual(
            Eq(total, 1 / 10).compile(),
            "arithmetic.compare('==', tup['sum(o.total)'], 0.1)",
        )
        # the compiled comparison calls the module arithmetic, so it needs its import:
        self.assertEqual(
            Eq(total, 1 / 10).imports(),
            {"from system.query_processing import arithmetic"},
        )

    def test_null_aggregate_gives_null_arithmetic_and_false_comparisons(self) -> None:
        """An aggregate over no row is ``None`` (NULL): arithmetic over it is ``None`` and a comparison with it false,
        interpreted and compiled."""
        total: AggregateCall = AggregateCall("sum", QualifiedColumn("o", "total"))
        count: AggregateCall = AggregateCall("count", None)
        row: dict[str, Any] = {"sum(o.total)": None, "count(*)": 0}
        arithmetic_cases: list[Expression] = [
            Mul(total, 2),
            Div(total, count),
            Neg(total),
        ]
        comparisons: list[Predicate] = [Gt(total, 1), Ne(total, 1), Lte(Neg(total), 1)]

        # the arithmetic is None, also None / 0, in both modes:
        for value in arithmetic_cases:
            with self.subTest(value=str(value)):
                self.assertIsNone(value.evaluate(row))
                # the text comes from the expression built just above:
                self.assertIsNone(
                    eval(  # pylint: disable=eval-used
                        value.compile(), {"arithmetic": arithmetic}, {"tup": row}
                    )
                )

        # every comparison is false, in both modes:
        for predicate in comparisons:
            with self.subTest(predicate=str(predicate)):
                self.assertIs(predicate.evaluate(row), False)
                self.assertIs(
                    eval(  # pylint: disable=eval-used
                        predicate.compile(), {"arithmetic": arithmetic}, {"tup": row}
                    ),
                    False,
                )


class TestCaseExpression(unittest.TestCase):
    """CASE gives the result of its first true condition, else its default, else None, interpreted and compiled."""

    #: CASE WHEN a > 2 THEN a * 2 WHEN a > 0 THEN 1.50 ELSE 0.00 END:
    GRADED: Case = Case(
        [
            (Gt(Column("a"), 2), Mul(Column("a"), 2)),
            (Gt(Column("a"), 0), Constant(Decimal("1.50"))),
        ],
        Constant(Decimal("0.00")),
    )

    def test_first_true_condition_or_default(self) -> None:
        """The first true condition chooses its result, also when a later one is true too; else the default."""
        cases: list[tuple[int, Any]] = [
            (5, 10),
            (1, Decimal("1.50")),
            (0, Decimal("0.00")),
        ]
        for a, expected in cases:
            with self.subTest(a=a):
                row: dict[str, Any] = {"a": a}
                self.assertEqual(self.GRADED.evaluate(row), expected)
                self.assertEqual(eval_compiled(self.GRADED, row), expected)

    def test_without_default_none(self) -> None:
        """Without a default and without a true condition, the value is None (NULL); a condition that compares with
        None is false, so it does not choose its branch."""
        case: Case = Case([(Gt(Column("a"), 2), Constant("big"))])
        for row in ({"a": 1}, {"a": None}):
            with self.subTest(row=row):
                self.assertIsNone(case.evaluate(row))
                self.assertIsNone(eval_compiled(case, row))

    def test_only_the_chosen_result_is_evaluated(self) -> None:
        """A result whose condition is false is not evaluated: here it reads a column the row does not have."""
        case: Case = Case([(Eq(Column("a"), 1), Column("missing"))], Column("a"))
        self.assertEqual(case.evaluate({"a": 2}), 2)
        self.assertEqual(eval_compiled(case, {"a": 2}), 2)

    def test_compile_sql_and_repr(self) -> None:
        """The compiled code is a chain of conditional expressions; the text is SQL."""
        self.assertEqual(
            self.GRADED.compile(),
            "(arithmetic.mul(tup['a'], 2) if arithmetic.compare('>', tup['a'], 2) else "
            "Decimal('1.50') if arithmetic.compare('>', tup['a'], 0) else Decimal('0.00'))",
        )
        self.assertEqual(
            str(self.GRADED),
            "CASE WHEN a > 2 THEN a * 2 WHEN a > 0 THEN 1.50 ELSE 0.00 END",
        )
        self.assertEqual(
            repr(Case([(Gt(Column("a"), 1), Constant(1))])),
            "Case([(Gt(Column('a'), Constant(1)), Constant(1))], None)",
        )

        # a connective as a condition and a nested CASE as a result need no parentheses of their own:
        nested: Case = Case(
            [
                (
                    Or(Lt(Column("a"), 0), Gt(Column("a"), 9)),
                    Case([(Eq(Column("b"), 1), Constant("x"))]),
                )
            ],
            Constant("y"),
        )
        self.assertEqual(
            str(nested),
            "CASE WHEN a < 0 OR a > 9 THEN CASE WHEN b = 1 THEN 'x' END ELSE 'y' END",
        )
        for row, expected in (
            ({"a": -1, "b": 1}, "x"),
            ({"a": 10, "b": 2}, None),
            ({"a": 5, "b": 1}, "y"),
        ):
            with self.subTest(row=row):
                self.assertEqual(nested.evaluate(row), expected)
                self.assertEqual(eval_compiled(nested, row), expected)

    def test_children_columns_and_imports(self) -> None:
        """The children are each condition before its result, the default last; columns and imports are theirs."""
        condition: Gt = Gt(Column("a"), 2)
        self.assertEqual(
            self.GRADED.children(),
            (
                condition,
                Mul(Column("a"), 2),
                Gt(Column("a"), 0),
                Constant(Decimal("1.50")),
                Constant(Decimal("0.00")),
            ),
        )
        self.assertEqual(
            Case([(condition, Column("b"))]).children(), (condition, Column("b"))
        )
        self.assertEqual(
            Case([(condition, Column("b"))], Column("c")).columns(), {"a", "b", "c"}
        )
        self.assertEqual(
            self.GRADED.imports(),
            {
                "from decimal import Decimal",
                "from system.query_processing import arithmetic",
            },
        )

    def test_equality_and_hash(self) -> None:
        """Two CASE expressions are equal if conditions, results and defaults are; a missing default differs."""
        condition: Gt = Gt(Column("a"), 2)
        with_default: Case = Case([(condition, Constant(1))], Constant(0))
        self.assertEqual(with_default, Case([(condition, Constant(1))], Constant(0)))
        self.assertEqual(
            hash(with_default), hash(Case([(condition, Constant(1))], Constant(0)))
        )
        self.assertNotEqual(with_default, Case([(condition, Constant(1))]))
        self.assertNotEqual(with_default, Case([(condition, Constant(1))], Constant(2)))
        # with a default the number of children is odd, without one even, so these two differ:
        self.assertNotEqual(
            Case([(condition, Constant(1)), (condition, Constant(0))]),
            Case([(condition, Constant(1))], Constant(0)),
        )

    def test_refused_parts(self) -> None:
        """No branch is a ValueError; a condition that is no predicate, a result or default that is no value a
        TypeError."""
        condition: Gt = Gt(Column("a"), 2)
        with self.assertRaises(ValueError):
            Case([])
        cases: list[Callable[[], Any]] = [
            lambda: Case([(Column("a"), Constant(1))]),  # type: ignore[list-item]
            lambda: Case([(condition, condition)]),  # type: ignore[list-item]
            lambda: Case([(condition, 1)]),  # type: ignore[list-item]
            lambda: Case([(condition, Constant(1))], 0),  # type: ignore[arg-type]
        ]
        for build in cases:
            with self.assertRaises(TypeError):
                build()

    def test_immutable(self) -> None:
        """A CASE cannot be changed."""
        with self.assertRaises(AttributeError):
            self.GRADED.default = None  # type: ignore[misc]


class TestExtractYear(unittest.TestCase):
    """``extract(year FROM date)`` gives the year of a date, interpreted and compiled."""

    def test_evaluate_compile_and_text(self) -> None:
        """The year of a date column is an int, also in the compiled code; the text is SQL."""
        year: ExtractYear = ExtractYear(QualifiedColumn("o", "order_date"))
        row: dict[str, Any] = {"o.order_date": datetime.date(1995, 3, 1)}
        self.assertEqual(year.evaluate(row), 1995)
        self.assertEqual(eval_compiled(year, row), 1995)
        self.assertEqual(str(year), "extract(year FROM o.order_date)")
        self.assertEqual(year.columns(), frozenset({"o.order_date"}))

        # over a date constant, which needs the import of datetime in the compiled code:
        constant: ExtractYear = ExtractYear(Constant(datetime.date(2024, 12, 31)))
        self.assertEqual(eval_compiled(constant, {}), 2024)
        self.assertEqual(constant.imports(), frozenset({"import datetime"}))

    def test_none_gives_none(self) -> None:
        """The year of NULL, e.g. of ``min`` over no row, is NULL, interpreted and compiled."""
        year: ExtractYear = ExtractYear(
            AggregateCall("min", QualifiedColumn("o", "order_date"))
        )
        row: dict[str, Any] = {"min(o.order_date)": None}
        self.assertIsNone(year.evaluate(row))
        self.assertIsNone(eval_compiled(year, row))

    def test_repr_equality_and_hash(self) -> None:
        """Two extractions are equal if their operands are equal."""
        year: ExtractYear = ExtractYear(Column("d"))
        self.assertEqual(repr(year), "ExtractYear(Column('d'))")
        self.assertEqual(year, ExtractYear(Column("d")))
        self.assertEqual(hash(year), hash(ExtractYear(Column("d"))))
        self.assertNotEqual(year, ExtractYear(Column("e")))
        self.assertNotEqual(year, Column("d"))

    def test_operand_that_is_no_date_value_is_refused(self) -> None:
        """A predicate or a constant that is no date cannot be the operand."""
        operands: list[Any] = [
            Eq(Column("d"), 1),
            Constant(1995),
            Constant("1995-01-01"),
        ]
        for operand in operands:
            with self.subTest(operand=operand):
                with self.assertRaises(TypeError):
                    ExtractYear(operand)


class TestStringFunctions(unittest.TestCase):
    """The string functions compute as :mod:`~system.query_processing.strings`, interpreted and compiled."""

    #: each string function over the columns s and t, its value on ROW and its SQL text:
    CASES: list[tuple[Value, Any, str | None]] = [
        (Upper(Column("s")), "HÉLLO WORLD", "upper(s)"),
        (Lower(Column("t")), "ab", "lower(t)"),
        (CharLength(Column("s")), 11, "length(s)"),
        (Substring(Column("s"), 2, 3), "éll", "substring(s FROM 2 FOR 3)"),
        (Substring(Column("s"), -5), "world", "substring(s FROM -5)"),
        (
            Substring(Column("s"), Column("i"), Column("i")),
            "llo",
            "substring(s FROM i FOR i)",
        ),
        (Trim(Column("p")), "x y", "trim(BOTH ' ' FROM p)"),
        (LTrim(Column("p"), " x"), "y  ", "trim(LEADING ' x' FROM p)"),
        (RTrim(Column("p"), Column("t")), "  x y  ", "trim(TRAILING t FROM p)"),
        (Position("o", Column("s")), 5, "position('o' IN s)"),
        (Position(Column("t"), Column("s")), 0, "position(t IN s)"),
        (Concat(Column("t"), "!"), "AB!", "t || '!'"),
        (
            Concat(Concat("<", Column("t")), Concat(Column("t"), ">")),
            "<ABAB>",
            "('<' || t) || (t || '>')",
        ),
        (Upper(Substring(Concat(Column("t"), Column("s")), 1, 4)), "ABHÉ", None),
    ]

    #: a row with a non-ASCII string, an ASCII one, a padded one and an integer:
    ROW: dict[str, Any] = {"s": "héllo world", "t": "AB", "p": "  x y  ", "i": 3}

    def test_interpreted_and_compiled_values_and_text(self) -> None:
        """Every function gives its value interpreted and compiled, and prints as SQL that DuckDB runs."""
        for expression, expected, text in self.CASES:
            with self.subTest(expression=repr(expression)):
                # the same value both ways:
                self.assertEqual(expression.evaluate(self.ROW), expected)
                self.assertEqual(eval_compiled(expression, self.ROW), expected)
                self.assertIn(strings.STRINGS_IMPORT, expression.imports())
                if text is not None:
                    self.assertEqual(str(expression), text)

    def test_sql_text_runs_in_duckdb_with_the_same_value(self) -> None:
        """The SQL text of each function, over the columns of ROW in a DuckDB table, gives the same value."""
        connection: duckdb.DuckDBPyConnection = duckdb.connect(":memory:")
        try:
            # ROW as the one row of a table:
            connection.execute(
                "CREATE TABLE r (s VARCHAR, t VARCHAR, p VARCHAR, i INTEGER)"
            )
            connection.execute(
                "INSERT INTO r VALUES (?, ?, ?, ?)", list(self.ROW.values())
            )
            for expression, expected, _ in self.CASES:
                with self.subTest(expression=repr(expression)):
                    row: Any = connection.execute(
                        f"SELECT {expression} FROM r"
                    ).fetchone()
                    value: Any = row[0]
                    self.assertEqual(value, expected)
        finally:
            connection.close()

    def test_none_argument_gives_none(self) -> None:
        """A ``None`` argument, e.g. a column padded by an outer join, gives ``None``, interpreted and compiled."""
        row: dict[str, Any] = {"s": None, "t": "ab", "i": None}
        for expression in [
            Upper(Column("s")),
            CharLength(Column("s")),
            Substring(Column("t"), Column("i")),
            Substring(Column("t"), 1, Column("i")),
            Trim(Column("t"), Column("s")),
            Position(Column("s"), Column("t")),
            Concat(Column("t"), Column("s")),
            Concat(Null(), Column("t")),
        ]:
            with self.subTest(expression=repr(expression)):
                self.assertIsNone(expression.evaluate(row))
                self.assertIsNone(eval_compiled(expression, row))

    def test_a_copy_by_its_children_is_equal(self) -> None:
        """Each function is rebuilt from its children, as the binding of scalar subqueries does, also with
        :class:`Null` or a constant in place of any child."""
        for expression, _, _ in self.CASES:
            with self.subTest(expression=repr(expression)):
                children: tuple[Expression, ...] = expression.children()
                self.assertEqual(type(expression)(*children), expression)
                for index in range(len(children)):
                    replaced: list[Expression] = list(children)
                    replaced[index] = Null()
                    copy: Expression = type(expression)(*replaced)
                    self.assertIsNone(copy.evaluate(self.ROW))

    def test_repr_equality_and_hash(self) -> None:
        """Functions are equal if they are of the same class over equal children; the side of a trim counts."""
        self.assertEqual(
            repr(Substring(Column("s"), 1, 2)),
            "Substring(Column('s'), Constant(1), Constant(2))",
        )
        self.assertEqual(Upper(Column("s")), Upper(Column("s")))
        self.assertEqual(hash(Upper(Column("s"))), hash(Upper(Column("s"))))
        self.assertNotEqual(Upper(Column("s")), Lower(Column("s")))
        self.assertNotEqual(Trim(Column("s")), LTrim(Column("s")))
        self.assertNotEqual(Substring(Column("s"), 1), Substring(Column("s"), 1, 2))
        self.assertEqual(Upper(Column("s")).columns(), frozenset({"s"}))

    def test_refused_arguments(self) -> None:
        """A predicate, or a constant of the wrong type, cannot be an argument: a number where a string is needed,
        a string, a bool or a Decimal where an integer is needed."""
        cases: list[Callable[[], Any]] = [
            lambda: Upper(cast(Any, Eq(Column("s"), "a"))),
            lambda: Upper(Constant(1)),
            lambda: Lower(cast(Any, 1)),
            lambda: CharLength(Constant(datetime.date(2024, 1, 1))),
            lambda: Substring(Column("s"), cast(Any, "1")),
            lambda: Substring(Column("s"), True),
            lambda: Substring(Column("s"), 1, Constant(Decimal("1"))),
            lambda: Trim(Column("s"), cast(Any, 1)),
            lambda: Position(Column("s"), Constant(1)),
            lambda: Concat(Column("s"), Constant(1.5)),
        ]
        for index, case in enumerate(cases):
            with self.subTest(case=index):
                with self.assertRaises(TypeError):
                    case()


class TestLikeWithValuesAndEscape(unittest.TestCase):
    """Like with an operand or pattern that is any string value, and with an escape character."""

    def test_pattern_from_a_column_interpreted_and_compiled(self) -> None:
        """A pattern from a column is matched per row; NULL on either side makes it false."""
        like: Like = Like(Column("s"), Column("p"))
        cases: list[tuple[dict[str, Any], bool]] = [
            ({"s": "abc", "p": "a%"}, True),
            ({"s": "abc", "p": "b%"}, False),
            ({"s": "a%c", "p": "a!%c"}, False),
            ({"s": None, "p": "%"}, False),
            ({"s": "abc", "p": None}, False),
        ]
        for row, expected in cases:
            with self.subTest(row=row):
                self.assertEqual(like.evaluate(row), expected)
                self.assertEqual(eval_compiled(like, row), expected)
        self.assertEqual(str(like), "s LIKE p")
        self.assertEqual(repr(like), "Like(Column('s'), Column('p'))")
        self.assertIsNone(like.regex)

    def test_expression_operand_and_pattern(self) -> None:
        """The operand and the pattern may be string functions, e.g. ``upper(s) LIKE t || '%'``."""
        like: Like = Like(Upper(Column("s")), Concat(Column("t"), "%"))
        row: dict[str, Any] = {"s": "abc", "t": "AB"}
        self.assertTrue(like.evaluate(row))
        self.assertTrue(eval_compiled(like, row))
        self.assertEqual(str(like), "upper(s) LIKE t || '%'")

    def test_escape_with_a_constant_and_a_column_pattern(self) -> None:
        """With ESCAPE '!', ``!%`` is a literal %, for a constant pattern and for one from a column."""
        constant: Like = Like(Column("s"), "100!%", "!")
        column: Like = Like(Column("s"), Column("p"), "!")
        for value, expected in [("100%", True), ("1000", False)]:
            with self.subTest(value=value):
                for like, row in [
                    (constant, {"s": value}),
                    (column, {"s": value, "p": "100!%"}),
                ]:
                    self.assertEqual(like.evaluate(row), expected)
                    self.assertEqual(eval_compiled(like, row), expected)
        self.assertEqual(str(constant), "s LIKE '100!%' ESCAPE '!'")
        self.assertEqual(repr(constant), "Like(Column('s'), '100!%', escape='!')")

    def test_the_escape_tells_likes_apart(self) -> None:
        """Two LIKEs with the same pattern and different escapes, or with and without one, differ."""
        self.assertNotEqual(Like(Column("s"), "a!%", "!"), Like(Column("s"), "a!%"))
        self.assertNotEqual(
            Like(Column("s"), "a!%", "!"), Like(Column("s"), "a!%", "#")
        )
        self.assertEqual(
            hash(Like(Column("s"), "a!%", "!")), hash(Like(Column("s"), "a!%", "!"))
        )

    def test_a_copy_by_its_children_is_equal(self) -> None:
        """A LIKE is rebuilt from its children, as the binding of scalar subqueries does: a bound constant pattern
        is translated into a regex as a str pattern is, and NULL makes it false."""
        for like in [
            Like(Column("s"), "a%"),
            Like(Column("s"), "a!%", "!"),
            Like(Column("s"), Column("p")),
        ]:
            with self.subTest(like=repr(like)):
                rebuild: Any = type(like)
                self.assertEqual(rebuild(*like.children()), like)
        bound: Like = Like(Column("s"), Constant("a!%"), Constant("!"))
        self.assertEqual(bound.regex, "a%")
        self.assertFalse(Like(Column("s"), Null()).evaluate({"s": "a"}))

    def test_refused_escapes(self) -> None:
        """An escape of more than one byte or a constant pattern that ends with its escape is a ValueError, as in
        DuckDB; an escape that is no string or no constant a TypeError."""
        for escape in ["!!", "é"]:
            with self.subTest(escape=escape):
                with self.assertRaises(ValueError):
                    Like(Column("s"), "a", escape)
        with self.assertRaises(ValueError):
            Like(Column("s"), "a!", "!")
        for escape in [Constant(1), Column("e"), Null()]:
            with self.subTest(escape=repr(escape)):
                with self.assertRaises(TypeError):
                    Like(Column("s"), "a", cast(Any, escape))


class TestImmutable(unittest.TestCase):
    """Expressions cannot be changed after they are created."""

    def test_set_and_delete_attribute(self) -> None:
        """Setting or deleting an attribute of any expression, a qualified column included, raises AttributeError.

        Would fail if a predicate could be changed after it was put into a set or a read set, which changes its hash.
        """
        cases: list[tuple[Any, str]] = [
            (Column("price"), "name"),
            (Constant(10), "value"),
            (Lt(Column("price"), 10), "left"),
            (And(Lt(Column("price"), 10)), "parts"),
            (Not(Lt(Column("price"), 10)), "part"),
            (IsNull(Column("price")), "operand"),
            (QualifiedColumn("n1", "name"), "relation"),
            (QualifiedColumn("n1", "name"), "column"),
            (Like(Column("label"), "%xyz"), "operand"),
            (Like(Column("label"), "%xyz"), "pattern"),
            (Like(Column("label"), "%xyz"), "regex"),
        ]
        for expression, attribute in cases:
            with self.subTest(expression=repr(expression), attribute=attribute):
                before: str = repr(expression)

                # an existing attribute can neither be set nor deleted:
                with self.assertRaises(AttributeError):
                    setattr(expression, attribute, Constant(1))
                with self.assertRaises(AttributeError):
                    delattr(expression, attribute)

                # a new attribute cannot be added either:
                with self.assertRaises(AttributeError):
                    setattr(expression, "extra", 1)

                # the expression is unchanged:
                self.assertEqual(repr(expression), before)


class _TempFolderTest(unittest.TestCase):
    """A test with a temporary folder, in which relations are stored as pickle files for compiled scans."""

    def setUp(self) -> None:
        """Create the temporary folder, which is deleted after the test."""
        self.folder: str = self.enterContext(tempfile.TemporaryDirectory())

    def store(self, name: str, rows: list[dict[str, Any]]) -> str:
        """Store rows as the pickle file of a relation.

        :param name: The name of the relation.
        :param rows: The rows.
        :return: The path of the file.
        """
        path: str = os.path.join(self.folder, f"{name}.pkl")
        with open(path, "wb") as f:
            pickle.dump(rows, f)
        return path


class TestFilter(_TempFolderTest):
    """The operator Filter with a predicate, interpreted and compiled."""

    def setUp(self) -> None:
        """Store the line items in a temporary pickle file that a compiled scan can read."""
        super().setUp()
        self.file: str = self.store("lineitem", LINEITEMS)

    @staticmethod
    def interpret(predicate: Predicate) -> list[tuple]:
        """Run Collect over Filter over the line items in memory with the interpreter.

        :param predicate: The predicate of the filter.
        :return: The collected rows.
        """
        sink: Collect = Collect(Filter(Relation("lineitem", LINEITEMS), predicate))
        sink.interpret_open()
        sink.interpret_close()
        return sink.result

    def test_interpreted_equals_compiled(self) -> None:
        """A filter with Decimal and date constants and an And/Or/Not mix gives the same rows in both modes."""
        predicate: Predicate = And(
            Gte(Column("shipdate"), datetime.date(1994, 1, 1)),
            Or(Lt(Column("price"), Decimal("10.50")), Not(Eq(Column("flag"), "A"))),
        )

        # the interpreter keeps the line items 2 and 4; 3 fails on price and on flag 'A':
        interpreted: list[tuple] = self.interpret(predicate)
        self.assertEqual([row[0] for row in interpreted], [2, 4])

        # the compiled plan over the same data gives the same rows:
        code: str = Collect(Filter(Scan(self.file), predicate)).compile()
        self.assertEqual(run_code(code), interpreted)

    def test_header_has_sorted_imports(self) -> None:
        """The generated code starts with import pickle, then the sorted import lines the constants and the
        comparisons need."""
        predicate: Predicate = And(
            Lt(Column("price"), Decimal("10")),
            Gte(Column("shipdate"), datetime.date(1994, 1, 1)),
        )
        code: str = Collect(Filter(Scan(self.file), predicate)).compile()
        header: str = (
            "import pickle\nfrom decimal import Decimal\n"
            "from system.query_processing import arithmetic\nimport datetime\n\nresult = list()\n"
        )
        self.assertEqual(code[: len(header)], header)

    def test_constants_that_are_not_finite_compare_as_duckdb(self) -> None:
        """A filter with a float infinity or NaN constant keeps DuckDB's rows in both modes: NaN equals NaN and is
        larger than every other number, ``inf`` included."""
        rows: list[dict[str, Any]] = [
            {"ratio": 1.5},
            {"ratio": math.nan},
            {"ratio": math.inf},
            {"ratio": -math.inf},
        ]
        file: str = self.store("ratios", rows)
        # each predicate with the SQL condition DuckDB runs for it:
        cases: list[tuple[Predicate, str]] = [
            (Eq(Column("ratio"), math.nan), "ratio = 'nan'::DOUBLE"),
            (Lt(Column("ratio"), math.nan), "ratio < 'nan'::DOUBLE"),
            (Gte(Column("ratio"), math.inf), "ratio >= 'inf'::DOUBLE"),
            (Ne(math.inf, Column("ratio")), "'inf'::DOUBLE <> ratio"),
            (Gt(Column("ratio"), -math.inf), "ratio > '-inf'::DOUBLE"),
        ]
        values: str = ", ".join(f"('{row['ratio']}'::DOUBLE)" for row in rows)
        for predicate, sql in cases:
            with self.subTest(predicate=str(predicate)):
                # DuckDB's rows, as strings, since NaN is unequal to itself in a Python list:
                expected: list[str] = [
                    str(row[0])
                    for row in duckdb.sql(
                        f"SELECT ratio FROM (VALUES {values}) t(ratio) WHERE {sql}"
                    ).fetchall()
                ]

                # the SQL of the predicate is DuckDB's condition:
                self.assertEqual(str(predicate), sql)

                # the interpreter and the compiled code keep the same rows:
                sink: Collect = Collect(Filter(Relation("ratios", rows), predicate))
                sink.interpret_open()
                sink.interpret_close()
                self.assertEqual([str(row[0]) for row in sink.result], expected)
                code: str = Collect(Filter(Scan(file), predicate)).compile()
                self.assertEqual([str(row[0]) for row in run_code(code)], expected)

    def test_constant_that_is_not_finite_compiles_and_compares_as_equal(
        self,
    ) -> None:
        """A float infinity or NaN constant compiles into ``float('…')`` with the import of ``arithmetic`` for the
        comparison, and two NaN constants are equal with the same hash."""
        # the code of the constants, which evaluates to them:
        self.assertEqual(Constant(math.inf).compile(), "float('inf')")
        self.assertEqual(Constant(-math.inf).compile(), "float('-inf')")
        self.assertEqual(Constant(math.nan).compile(), "float('nan')")

        # a comparison with such a constant calls compare and imports its module:
        comparison: Lt = Lt(Column("ratio"), math.nan)
        self.assertEqual(
            comparison.compile(),
            "arithmetic.compare('<', tup['ratio'], float('nan'))",
        )
        self.assertEqual(
            comparison.imports(), {"from system.query_processing import arithmetic"}
        )

        # two NaN constants are equal and hash alike, but differ from an infinity and from the string 'nan':
        self.assertEqual(Constant(math.nan), Constant(float("nan")))
        self.assertEqual(hash(Constant(math.nan)), hash(Constant(float("nan"))))
        self.assertEqual(Lt(Column("r"), math.nan), Lt(Column("r"), float("nan")))
        self.assertNotEqual(Constant(math.nan), Constant(math.inf))
        self.assertNotEqual(Constant(math.nan), Constant("nan"))

    def test_header_without_imports(self) -> None:
        """A plan without Decimal or date constants imports pickle and, for the comparison, ``arithmetic`` only."""
        code: str = Collect(Filter(Scan(self.file), Lt(Column("price"), 10))).compile()
        header: str = (
            "import pickle\nfrom system.query_processing import arithmetic\n\nresult = list()\n"
        )
        self.assertEqual(code[: len(header)], header)

    def test_print_with_decimal_filter(self) -> None:
        """Print over a Decimal filter imports Decimal once, and the compiled plan prints the interpreted rows.

        Would fail if Print did not write the import lines the predicates need, so that ``Decimal`` were undefined.
        """
        predicate: Predicate = Lt(Column("price"), Decimal("11.50"))

        # the header imports pickle, Decimal and arithmetic, each once:
        code: str = Print(Filter(Scan(self.file), predicate)).compile()
        header: str = (
            "import pickle\nfrom decimal import Decimal\n"
            "from system.query_processing import arithmetic\n\n"
        )
        self.assertEqual(code[: len(header)], header)
        self.assertEqual(code.count("from decimal import Decimal"), 1)

        # the interpreter prints the line items 1, 3 and 4:
        interpreted: io.StringIO = io.StringIO()
        sink: Print = Print(Filter(Relation("lineitem", LINEITEMS), predicate))
        with contextlib.redirect_stdout(interpreted):
            sink.interpret_open()
            sink.interpret_close()
        self.assertEqual(
            [line[:2] for line in interpreted.getvalue().splitlines()],
            ["(1", "(3", "(4"],
        )

        # the compiled plan runs and prints the same lines:
        compiled: io.StringIO = io.StringIO()
        with contextlib.redirect_stdout(compiled):
            # the code comes from a plan built just above:
            exec(code, {}, {})  # pylint: disable=exec-used
        self.assertEqual(compiled.getvalue(), interpreted.getvalue())

    def test_count_with_date_filter(self) -> None:
        """Count over a date filter imports datetime once, and the compiled plan counts as the interpreter does.

        Would fail if Count did not write the import lines the predicates need, so that ``datetime`` were undefined.
        """
        predicate: Predicate = Gte(Column("shipdate"), datetime.date(1994, 1, 1))

        # the header imports pickle, arithmetic and datetime, each once:
        code: str = Count(Filter(Scan(self.file), predicate)).compile()
        header: str = (
            "import pickle\nfrom system.query_processing import arithmetic\n"
            "import datetime\n\nnum_tuples = 0\n"
        )
        self.assertEqual(code[: len(header)], header)
        self.assertEqual(code.count("import datetime"), 1)

        # the interpreter counts the line items 2, 3 and 4:
        sink: Count = Count(Filter(Relation("lineitem", LINEITEMS), predicate))
        sink.interpret_open()
        sink.interpret_close()
        self.assertEqual(sink.num_tuples, 3)

        # the compiled plan runs and counts the same:
        loc: dict[str, Any] = {}
        # the code comes from a plan built just above:
        exec(code, {}, loc)  # pylint: disable=exec-used
        self.assertEqual(loc["num_tuples"], sink.num_tuples)

    def test_refuses_string_predicate(self) -> None:
        """Filter raises a TypeError for a predicate given as a string."""
        relation: Relation = Relation("lineitem", LINEITEMS)
        with self.assertRaises(TypeError):
            Filter(relation, "price < 10")  # pyright: ignore[reportArgumentType]


def interpret_rows(rows: list[dict[str, Any]], predicate: Predicate) -> list[tuple]:
    """Run Collect over Filter over rows in memory with the interpreter.

    :param rows: The rows.
    :param predicate: The predicate of the filter.
    :return: The collected rows.
    """
    sink: Collect = Collect(Filter(Relation("r", rows), predicate))
    sink.interpret_open()
    sink.interpret_close()
    return sink.result


class TestRefusedInput(unittest.TestCase):
    """Expressions refuse every input that is no valid column name, constant or predicate."""

    def test_constant_of_wrong_type(self) -> None:
        """Constant raises a TypeError for bool, None, datetime, a str subclass and a list.

        Would fail if a subclass slipped through an isinstance check, e.g. bool as int, and reached the generated code.
        """

        class Name(str):
            """A subclass of str, which could change its repr."""

        refused: list[Any] = [
            True,
            None,
            datetime.datetime(1994, 1, 1, 12, 0),
            Name("R"),
            [1, 2],
        ]
        for value in refused:
            with self.subTest(value=repr(value)):
                with self.assertRaises(TypeError):
                    Constant(value)

    def test_constant_decimal_not_finite(self) -> None:
        """Constant raises a ValueError for a Decimal NaN or infinity, which DuckDB's DECIMAL does not have.

        Would fail if the finiteness check missed a kind of Decimal NaN.
        """
        refused: list[Decimal] = [
            Decimal("NaN"),
            Decimal("sNaN"),
            Decimal("Infinity"),
            Decimal("-Infinity"),
        ]
        for value in refused:
            with self.subTest(value=repr(value)):
                with self.assertRaises(ValueError):
                    Constant(value)

    def test_column_name_not_a_str(self) -> None:
        """Column raises a TypeError for a name that is no str or a subclass of str.

        Would fail if Column accepted a subclass, whose repr could put any text into the generated code.
        """

        class Name(str):
            """A subclass of str with a repr that is no string literal."""

            def __repr__(self) -> str:
                """Code instead of a string literal."""
                return "__import__('os')"

        for name in [1, None, Name("price")]:
            with self.subTest(name=type(name).__name__):
                with self.assertRaises(TypeError):
                    Column(name)  # pyright: ignore[reportArgumentType]

    def test_empty_connective(self) -> None:
        """And and Or without a part raise a ValueError.

        Would fail if an empty And compiled into an empty if condition, which is no valid code.
        """
        for connective in (And, Or):
            with self.subTest(connective=connective.__name__):
                with self.assertRaises(ValueError):
                    connective()

    def test_part_not_a_predicate(self) -> None:
        """And, Or and Not raise a TypeError for a part that is no predicate: a string, a column or a bool.

        Would fail if a part were accepted without a check, so that a string reached evaluate or compile.
        """
        cmp: Lt = Lt(Column("a"), 1)
        for part in ["a < 1", Column("a"), True]:
            with self.subTest(part=repr(part)):
                with self.assertRaises(TypeError):
                    And(cmp, part)  # pyright: ignore[reportArgumentType]
                with self.assertRaises(TypeError):
                    Or(part, cmp)  # pyright: ignore[reportArgumentType]
                with self.assertRaises(TypeError):
                    Not(part)  # pyright: ignore[reportArgumentType]

    def test_predicate_as_operand(self) -> None:
        """A comparison and IsNull raise a TypeError for a predicate as operand, and for None.

        Would fail if a predicate were wrapped into a Constant, or if ``= NULL`` were silently accepted.
        """
        cmp: Lt = Lt(Column("a"), 1)

        # a predicate on either side of a comparison, and inside IsNull:
        with self.assertRaises(TypeError):
            Eq(cmp, 1)  # pyright: ignore[reportArgumentType]
        with self.assertRaises(TypeError):
            Ne(Column("b"), cmp)  # pyright: ignore[reportArgumentType]
        with self.assertRaises(TypeError):
            IsNull(cmp)  # pyright: ignore[reportArgumentType]

        # None as operand, which SQL writes as IS NULL:
        with self.assertRaises(TypeError):
            Eq(Column("a"), None)  # pyright: ignore[reportArgumentType]

    def test_is_null_needs_a_value(self) -> None:
        """IsNull raises a TypeError for a predicate or a plain value as operand.

        Would fail if IsNull accepted a predicate, which is no value, or a plain value that is no expression.
        """
        for operand in [Eq(Column("a"), 1), 5, None]:
            with self.subTest(operand=repr(operand)):
                with self.assertRaises(TypeError):
                    IsNull(operand)  # pyright: ignore[reportArgumentType]

    def test_filter_refuses_non_predicate(self) -> None:
        """Filter raises a TypeError for any object that is no predicate, e.g. a column or a plain object.

        Would fail if Filter checked only for str and let other objects reach evaluate.
        """
        for predicate in [Column("price"), object(), None]:
            with self.subTest(predicate=type(predicate).__name__):
                with self.assertRaises(TypeError):
                    Filter(
                        Relation("lineitem", LINEITEMS), predicate
                    )  # pyright: ignore[reportArgumentType]


# a column name and a string constant that would end a string literal in the generated code if it did not use repr:
NASTY_NAME: str = "x'\"\\\n'); import os; ('"
NASTY_VALUE: str = "'); import os; ('" + '"' * 3 + "'" * 3 + "\\\n\x00"


class TestCodeInjection(_TempFolderTest):
    """Column names and string constants never become code of their own in the compiled filter."""

    def test_nasty_names_and_constants(self) -> None:
        """Quotes, backslash, newline and ``'); import os; ('`` in a name or a constant stay data in the code.

        Would fail if a name or a constant were written into the code without repr, so that it ends the literal.
        """
        rows: list[dict[str, Any]] = [
            {NASTY_NAME: NASTY_VALUE, "n": 1},
            {NASTY_NAME: "other", "n": 2},
            {NASTY_NAME: NASTY_NAME, "n": 3},
        ]
        predicate: Predicate = Or(
            Eq(Column(NASTY_NAME), NASTY_VALUE), Eq(Column(NASTY_NAME), NASTY_NAME)
        )

        # the interpreter keeps rows 1 and 3:
        interpreted: list[tuple] = interpret_rows(rows, predicate)
        self.assertEqual([row[1] for row in interpreted], [1, 3])

        # the compiled plan runs and keeps the same rows:
        file: str = self.store("r", rows)
        code: str = Collect(Filter(Scan(file), predicate)).compile()
        self.assertEqual(run_code(code), interpreted)

        # the code has as many lines as the code of a harmless filter of the same shape:
        harmless: Predicate = Or(Eq(Column("x"), "y"), Eq(Column("x"), "z"))
        harmless_code: str = Collect(Filter(Scan(file), harmless)).compile()
        self.assertEqual(code.count("\n"), harmless_code.count("\n"))

        # the code imports pickle and arithmetic only, and its statements are those of a filter plan:
        tree: ast.Module = ast.parse(code)
        imports: list[str] = [
            ast.unparse(node)
            for node in ast.walk(tree)
            if isinstance(node, (ast.Import, ast.ImportFrom))
        ]
        self.assertEqual(
            imports, ["import pickle", "from system.query_processing import arithmetic"]
        )
        self.assertEqual(
            [type(statement) for statement in tree.body],
            [ast.Import, ast.ImportFrom, ast.Assign, ast.With],
        )

    def test_compiled_predicate_is_one_comparison(self) -> None:
        """The compiled predicate parses into one call of ``arithmetic.compare`` on the column read and the constant,
        nothing else.

        Would fail if the text of the name or the constant changed the structure of the expression.
        """
        tree: ast.Expression = ast.parse(
            Eq(Column(NASTY_NAME), NASTY_VALUE).compile(), mode="eval"
        )

        # one call arithmetic.compare('==', tup[NASTY_NAME], NASTY_VALUE):
        self.assertIsInstance(tree.body, ast.Call)
        call: ast.Call = cast(ast.Call, tree.body)
        self.assertEqual(ast.unparse(call.func), "arithmetic.compare")
        self.assertEqual(call.keywords, [])
        self.assertEqual(len(call.args), 3)
        symbol, read, constant = call.args

        # the operator and the constant are literals, the column is read from tup by a literal name:
        self.assertEqual(ast.literal_eval(symbol), "==")
        self.assertIsInstance(read, ast.Subscript)
        self.assertEqual(ast.unparse(cast(ast.Subscript, read).value), "tup")
        self.assertEqual(ast.literal_eval(cast(ast.Subscript, read).slice), NASTY_NAME)
        self.assertEqual(ast.literal_eval(constant), NASTY_VALUE)


class TestPrecedence(_TempFolderTest):
    """Nested connectives compute the same in the compiled code as in the interpreter."""

    def test_every_combination(self) -> None:
        """And, Or and Not over each other give the same truth value compiled and interpreted for every input.

        Would fail if a nested connective or the part of a Not lost its parentheses, e.g. ``not a and b``.
        """
        # three parts with negative constants on either side: a < -1, -2 > b, c = -3:
        a: Predicate = Lt(Column("a"), -1)
        b: Predicate = Gt(-2, Column("b"))
        c: Predicate = Eq(Column("c"), -3)
        trees: list[Predicate] = [
            And(Or(a, b), c),
            Or(And(a, b), c),
            Not(And(a, b)),
            Not(Or(a, b)),
            And(a, Not(Or(b, c))),
            Or(Not(a), And(b, Not(c))),
        ]

        # every combination of true and false parts: -5 or -3 makes a part true, 0 false:
        rows: list[dict[str, Any]] = [
            {"a": -5 if x else 0, "b": -5 if y else 0, "c": -3 if z else 0}
            for x, y, z in itertools.product([True, False], repeat=3)
        ]
        file: str = self.store("r", rows)

        for tree in trees:
            # the compiled expression, evaluated with tup bound to each row, agrees with evaluate:
            for row in rows:
                with self.subTest(tree=str(tree), row=row):
                    self.assertIs(eval_compiled(tree, row), tree.evaluate(row))

            # the whole compiled plan keeps the same rows as the interpreter:
            with self.subTest(tree=str(tree)):
                code: str = Collect(Filter(Scan(file), tree)).compile()
                self.assertEqual(run_code(code), interpret_rows(rows, tree))


class TestImportsInPlans(_TempFolderTest):
    """The import lines of all filters of a plan, and column names with digits and underscores."""

    def test_two_decimal_filters_import_once(self) -> None:
        """Two filters with Decimal constants in one plan give one import line, and the plan runs.

        Would fail if the sink wrote the import line once per filter instead of collecting a set.
        """
        cheap: Predicate = Lt(Column("price"), Decimal("15.00"))
        not_too_cheap: Predicate = Gt(Column("price"), Decimal("5"))

        # the import line appears exactly once:
        file: str = self.store("lineitem", LINEITEMS)
        code: str = Collect(Filter(Filter(Scan(file), not_too_cheap), cheap)).compile()
        self.assertEqual(code.count("from decimal import Decimal"), 1)

        # the plan keeps the line items 1, 2 and 3 in both modes:
        interpreted: Collect = Collect(
            Filter(Filter(Relation("lineitem", LINEITEMS), not_too_cheap), cheap)
        )
        interpreted.interpret_open()
        interpreted.interpret_close()
        self.assertEqual([row[0] for row in interpreted.result], [1, 2, 3])
        self.assertEqual(run_code(code), interpreted.result)

    def test_date_filter_on_build_side_of_join(self) -> None:
        """A date filter on the build side of a hash join brings its import to the top, and the plan runs.

        Would fail if the sink collected the imports along the probe side only, so that ``datetime`` were undefined.
        """
        orders: list[dict[str, Any]] = [
            {"o_orderkey": 1, "o_orderdate": datetime.date(1993, 5, 1)},
            {"o_orderkey": 2, "o_orderdate": datetime.date(1995, 7, 1)},
            {"o_orderkey": 3, "o_orderdate": datetime.date(1996, 1, 1)},
        ]
        lines: list[dict[str, Any]] = [
            {"l_orderkey": key, "l_linenumber": number}
            for key, number in [(1, 1), (2, 1), (2, 2), (3, 1), (4, 1)]
        ]
        late: Predicate = Gte(Column("o_orderdate"), datetime.date(1995, 1, 1))

        # the compiled plan imports datetime, and arithmetic for the join key:
        code: str = Collect(
            SHJ(
                Filter(Scan(self.store("orders", orders)), late),
                Scan(self.store("lineitem", lines)),
                "o_orderkey",
                "l_orderkey",
            )
        ).compile()
        header: str = (
            "import pickle\nfrom system.query_processing import arithmetic\nimport datetime\n\n"
        )
        self.assertEqual(code[: len(header)], header)

        # the same plan over the rows in memory joins the orders 2 (twice) and 3:
        interpreted: Collect = Collect(
            SHJ(
                Filter(Relation("orders", orders), late),
                Relation("lineitem", lines),
                "o_orderkey",
                "l_orderkey",
            )
        )
        interpreted.interpret_open()
        interpreted.interpret_close()
        self.assertEqual(sorted(row[0] for row in interpreted.result), [2, 2, 3])

        # the compiled plan gives the same rows:
        self.assertEqual(run_code(code), interpreted.result)

    def test_column_name_with_digits_and_underscores(self) -> None:
        """A column name with digits and underscores is read as one column, compiled and interpreted.

        Would fail if the name were split at a digit or an underscore.
        """
        rows: list[dict[str, Any]] = [
            {"l_extendedprice2": 10, "_x_1": "a"},
            {"l_extendedprice2": 30, "_x_1": "b"},
        ]
        predicate: Predicate = And(
            Gt(Column("l_extendedprice2"), 20), Eq(Column("_x_1"), "b")
        )

        # the second row is kept in both modes:
        interpreted: list[tuple] = interpret_rows(rows, predicate)
        self.assertEqual(interpreted, [(30, "b")])
        code: str = Collect(Filter(Scan(self.store("r", rows)), predicate)).compile()
        self.assertEqual(run_code(code), interpreted)


class TestMissingColumn(_TempFolderTest):
    """A filter on a column that a row lacks raises a KeyError."""

    def test_missing_column(self) -> None:
        """The interpreted and the compiled filter raise a KeyError for a column that is not in the row.

        Would fail if a missing column were read as None or as "does not match", which hides typos.
        """
        predicate: Predicate = Lt(Column("pirce"), 10)

        # interpreted:
        with self.assertRaises(KeyError):
            interpret_rows(LINEITEMS, predicate)

        # compiled:
        code: str = Collect(
            Filter(Scan(self.store("lineitem", LINEITEMS)), predicate)
        ).compile()
        with self.assertRaises(KeyError):
            run_code(code)


class TestLike(unittest.TestCase):
    """The predicate Like: SQL's LIKE with the wildcards % and _."""

    def test_prefix_suffix_infix_and_not_like(self) -> None:
        """Patterns for the end, the start, any position and two parts in order match only the right strings."""
        cases: list[tuple[str, str, bool]] = [
            # '%xyz' asks for the end of the string:
            ("%xyz", "big xyz", True),
            ("%xyz", "xyz", True),
            ("%xyz", "xyz big", False),
            # 'abc%' asks for the start, '%red%' for any position, case-sensitively:
            ("abc%", "abc def", True),
            ("abc%", "a abc", False),
            ("%red%", "a red car", True),
            ("%red%", "Red", False),
            # '%a%b%' asks for the two parts in this order:
            ("%a%b%", "xa ... by", True),
            ("%a%b%", "b before a", False),
        ]
        for pattern, value, expected in cases:
            with self.subTest(pattern=pattern, value=value):
                # Like gives the expected result, NOT LIKE (Not(Like(...))) the opposite:
                like: Like = Like(Column("label"), pattern)
                self.assertIs(like.evaluate({"label": value}), expected)
                self.assertIs(Not(like).evaluate({"label": value}), not expected)

    def test_wildcards(self) -> None:
        """% matches any sequence, also an empty one; _ matches exactly one character."""
        cases: list[tuple[str, str, bool]] = [
            ("ab%", "ab", True),
            ("a_", "ab", True),
            ("a__", "ab", False),
            ("_", "ab", False),
            ("%", "", True),
            ("_", "", False),
        ]
        for pattern, value, expected in cases:
            with self.subTest(pattern=pattern, value=value):
                self.assertIs(
                    Like(Column("s"), pattern).evaluate({"s": value}), expected
                )

    def test_regex_without_backtracking(self) -> None:
        """Every segment between two % is found once, at its earliest position, so a long value is rejected at once.

        Would fail if each % became a plain .*: on 2000 characters, the regex ``.*..*..*..*..*..*.x`` or
        ``.*a.*a.*a.*a.*a.*a.*b`` tries a power of 2000 ways to split the value and does not return for minutes.
        """
        cases: list[tuple[str, str]] = [
            # a run of % and _ becomes its _ and a single .*:
            ("%%x", ".*x"),
            ("%" * 50 + "x", ".*x"),
            ("a%%%_%%b", "a..*b"),
            ("%_%_%_%_%_%_x", ".......*x"),
            # a segment between two % is searched for in an atomic group, the last one follows a single .*:
            ("%a%b%", "(?>.*?a)(?>.*?b).*"),
            ("%a%a%a%a%a%a%b", "(?>.*?a)" * 6 + ".*b"),
            ("a%_b%_c", "a.(?>.*?b.).*c"),
        ]
        for pattern, regex in cases:
            with self.subTest(pattern=pattern):
                # outside the atomic groups, the regex has at most one .*, the one before the last segment:
                like: Like = Like(Column("s"), pattern)
                self.assertEqual(like.regex, regex)

                # a long value without the last literal is rejected; the same value followed by the pattern, with
                # every % left out and every _ written as a, is accepted:
                self.assertFalse(like.evaluate({"s": "a" * 2000}))
                matching: str = "a" * 2000 + pattern.replace("%", "").replace("_", "a")
                self.assertTrue(like.evaluate({"s": matching}))

    def test_regex_characters_are_literal(self) -> None:
        """Characters with a meaning in regular expressions match only themselves."""
        # a dot matches a dot, not any character:
        self.assertTrue(Like(Column("s"), "a.c").evaluate({"s": "a.c"}))
        self.assertFalse(Like(Column("s"), "a.c").evaluate({"s": "abc"}))

        # parentheses and a star match themselves, not a repeated group:
        self.assertTrue(Like(Column("s"), "(x)*").evaluate({"s": "(x)*"}))
        self.assertFalse(Like(Column("s"), "(x)*").evaluate({"s": "xx"}))

        # a backslash does not escape the %, and $ is no end anchor:
        self.assertTrue(Like(Column("s"), "\\%$").evaluate({"s": "\\ $"}))

    def test_compile(self) -> None:
        """The compiled code calls re.fullmatch with the translated regex and needs import re."""
        like: Like = Like(Column("label"), "%xyz")
        self.assertEqual(
            like.compile(),
            "(tup['label'] is not None and re.fullmatch('.*xyz', tup['label'], re.DOTALL) is not None)",
        )
        self.assertEqual(like.imports(), frozenset({"import re"}))
        self.assertEqual(like.columns(), frozenset({"label"}))

    def test_none_matches_no_pattern_as_null_in_duckdb(self) -> None:
        """A ``None`` value (NULL) makes Like false, interpreted and compiled, as DuckDB's NULL LIKE is NULL and keeps
        no row."""
        connection: duckdb.DuckDBPyConnection = self.enterContext(
            duckdb.connect(":memory:")
        )
        for pattern in ("%", "A%", ""):
            with self.subTest(pattern=pattern):
                # DuckDB keeps no row of NULL LIKE pattern:
                self.assertEqual(
                    connection.execute(
                        "SELECT s FROM (SELECT NULL::VARCHAR AS s) WHERE s LIKE ?",
                        [pattern],
                    ).fetchall(),
                    [],
                )

                # the interpreted and the compiled predicate are false:
                like: Like = Like(Column("s"), pattern)
                self.assertIs(like.evaluate({"s": None}), False)
                # the text comes from the predicate built just above:
                compiled: bool = eval(  # pylint: disable=eval-used
                    like.compile(), {"re": re}, {"tup": {"s": None}}
                )
                self.assertIs(compiled, False)

        # a value that is no string is still refused:
        with self.assertRaises(TypeError):
            Like(Column("s"), "%").evaluate({"s": 1})

    def test_str_repr_equality_and_hash(self) -> None:
        """Like prints as SQL and as its constructor call; equal patterns give equal predicates."""
        like: Like = Like(Column("label"), "%O'XYZ")
        self.assertEqual(str(like), "label LIKE '%O''XYZ'")
        self.assertEqual(str(Not(like)), "NOT (label LIKE '%O''XYZ')")
        self.assertEqual(repr(like), "Like(Column('label'), \"%O'XYZ\")")

        # equality and hash follow the column and the pattern:
        self.assertEqual(like, Like(Column("label"), "%O'XYZ"))
        self.assertEqual(hash(like), hash(Like(Column("label"), "%O'XYZ")))
        self.assertNotEqual(Like(Column("s"), "a%"), Like(Column("s"), "a_"))
        self.assertNotEqual(Like(Column("s"), "a%"), Like(Column("t"), "a%"))

    def test_same_result_as_duckdb_interpreted_and_compiled(self) -> None:
        """Like gives the same result as DuckDB's LIKE, interpreted and compiled, also on tricky values and patterns.

        DuckDB has no escape character in LIKE without an ESCAPE clause, so a backslash matches itself. Would fail if
        a character with a meaning in regular expressions, a quote or a newline were not matched literally, or if the
        compiled code computed something else than ``evaluate``.
        """
        cases: list[tuple[str, str]] = [
            # a suffix and a prefix, a newline under %, an ä under _, case sensitivity:
            ("big xyz", "%xyz"),
            ("abc def", "abc%"),
            ("xa ... by", "%a%b%"),
            # a run of % means the same as one %:
            ("ax", "%%%x"),
            ("ab", "a%%%%b"),
            ("abx", "a%%_%%x"),
            ("a", "a%%_"),
            # runs of % and _, and segments that repeat or overlap:
            ("abx", "%_%_x"),
            ("ax", "%_%_x"),
            ("aab", "%a%a%b"),
            ("ab", "%a%a%b"),
            ("aXbYc", "a%_b%_c"),
            ("abc", "a%_b%_c"),
            ("abab", "%ab%ab%"),
            ("aba", "%ab%ab%"),
            ("aba", "%a_a%"),
            ("aa", "%a_a%"),
            ("aaa", "%aa%aa"),
            ("aaaa", "%aa%aa"),
            ("a\nb", "a%b"),
            ("ä", "_"),
            ("äb", "__"),
            ("aXb", "a_b"),
            ("AB", "ab"),
            ("Ä", "ä"),
            # the empty pattern and the empty value:
            ("", ""),
            ("a", ""),
            ("", "%"),
            ("", "_"),
            # a newline under _, and newlines in the pattern itself:
            ("a\nb", "a_b"),
            ("\n", "_"),
            ("a\nb", "a\nb"),
            ("a\nbc", "a\n%"),
            # quotes and backslashes:
            ("it's", "it's"),
            ('say "hi"', '%"hi"'),
            ("a\\b", "a\\b"),
            ("a%b", "a\\%b"),
            ("a\\xb", "a\\%b"),
            ("ab", "a\\b"),
            ("x\\", "%\\"),
            # characters with a meaning in regular expressions match only themselves:
            ("a.c", "a_c"),
            ("abc", "a.c"),
            ("^a$", "^a$"),
            ("a", "^a$"),
            ("[a]", "[a]"),
            ("a", "[a]"),
            ("a{2}", "a{2}"),
            ("aa", "a{2}"),
            ("a|b", "a|b"),
            ("a", "a|b"),
            ("aa", "a+"),
            ("", "a?"),
            ("\\d", "\\d"),
            ("1", "\\d"),
        ]
        connection: duckdb.DuckDBPyConnection = self.enterContext(
            duckdb.connect(":memory:")
        )
        for value, pattern in cases:
            with self.subTest(value=value, pattern=pattern):
                # ask DuckDB with the value and the pattern as parameters:
                row: tuple | None = connection.execute(
                    "SELECT ? LIKE ?", [value, pattern]
                ).fetchone()
                assert row is not None

                # the interpreted and the compiled predicate give DuckDB's answer:
                like: Like = Like(Column("s"), pattern)
                self.assertIs(like.evaluate({"s": value}), row[0])
                # the text comes from the predicate built just above:
                compiled: bool = eval(  # pylint: disable=eval-used
                    like.compile(), {"re": re}, {"tup": {"s": value}}
                )
                self.assertIs(compiled, row[0])

    def test_every_short_pattern_as_duckdb(self) -> None:
        """Like agrees with DuckDB on all short patterns over a, b, % and _ and all values over a and b.

        The patterns are every pattern of up to four characters, plus the patterns of five or six characters with at
        least one %. Of the longer ones, only the first of every group is kept, where a group holds the patterns that
        are equal once every run of % and _ is written as its _ followed by one % (``'%_%'`` and ``'_%'``); the test
        forms these groups itself, so they do not depend on the code under test. The values are every string of up to
        six a and b. So two atomic groups in a row are covered (``'%a%b%a'``), as are a middle segment
        of two characters before a suffix of two characters (``'%ab%ab'`` on ``abab`` and ``aba``) and middle segments
        of up to four characters, also overlapping in the value (``'%aa%aa'`` on ``aaa``).
        Would fail if a rewritten run of % and _, or a segment found at its earliest position, changed which values
        match, e.g. with a greedy ``.*`` instead of ``.*?`` in the atomic groups.
        """
        patterns: list[str] = []
        groups: set[str] = set()
        for length in range(7):
            for chars in itertools.product("ab%_", repeat=length):
                pattern: str = "".join(chars)
                # keep every pattern of up to four characters:
                if length <= 4:
                    patterns.append(pattern)
                    continue
                # of the longer patterns with a %, keep the first of every group:
                if "%" not in pattern:
                    continue
                group: str = re.sub(
                    r"[%_]+",
                    lambda run: "_" * run.group().count("_")
                    + "%" * ("%" in run.group()),
                    pattern,
                )
                if group not in groups:
                    groups.add(group)
                    patterns.append(pattern)
        likes: dict[str, Like] = {
            pattern: Like(Column("s"), pattern) for pattern in patterns
        }
        values: list[str] = [
            "".join(chars)
            for length in range(7)
            for chars in itertools.product("ab", repeat=length)
        ]

        # the patterns hold runs of several % and _, two atomic groups in a row, and a segment of two characters
        # between two %:
        kept: set[str] = set(patterns)
        self.assertTrue({"%%", "%_%", "a%%_", "%a%b%a", "%ab%ab", "%aa%aa"} <= kept)

        # ask DuckDB once for every pair of pattern and value:
        connection: duckdb.DuckDBPyConnection = self.enterContext(
            duckdb.connect(":memory:")
        )
        expected: list[tuple[str, str, bool]] = connection.execute(
            "SELECT p, v, v LIKE p FROM (SELECT unnest(?) AS p), (SELECT unnest(?) AS v)",
            [patterns, values],
        ).fetchall()
        self.assertEqual(len(expected), len(patterns) * len(values))

        # the compiled code of every pattern, as a function of the row tup:
        compiled: dict[str, Callable[[dict[str, Any]], bool]] = {
            # the text comes from the predicates built just above:
            pattern: eval(  # pylint: disable=eval-used
                f"lambda tup: {like.compile()}", {"re": re}
            )
            for pattern, like in likes.items()
        }

        # Like, interpreted and compiled, gives the same result for every pair:
        for pattern, value, matches in expected:
            row: dict[str, Any] = {"s": value}
            self.assertEqual(
                (likes[pattern].evaluate(row), compiled[pattern](row)),
                (matches, matches),
                f"{value!r} LIKE {pattern!r}",
            )

    def test_refused_input(self) -> None:
        """Like raises a TypeError for an operand or a pattern that is no string value: a predicate, a constant that
        is no exact str, or a plain value that is no str.

        Would fail if a str subclass, whose repr could differ, reached the regex and the generated code.
        """

        class Name(str):
            """A subclass of str, which could change its repr."""

        # operands that are no string value: a predicate, a constant number, a plain number, None:
        operands: list[Any] = [Like(Column("s"), "a"), Constant(1), 1, None]
        for operand in operands:
            with self.subTest(operand=repr(operand)):
                with self.assertRaises(TypeError):
                    Like(operand, "a%")

        # patterns that are no string value:
        patterns: list[Any] = [None, 1, Constant(1), Name("a%"), b"a%"]
        for pattern in patterns:
            with self.subTest(pattern=repr(pattern)):
                with self.assertRaises(TypeError):
                    Like(Column("s"), pattern)

    def test_value_that_is_no_string(self) -> None:
        """Evaluating Like or its compiled code on a value that is no string and not None raises a TypeError."""
        like: Like = Like(Column("s"), "a%")
        for value in [1, Decimal("1"), b"abc"]:
            with self.subTest(value=repr(value)):
                # interpreted:
                with self.assertRaises(TypeError):
                    like.evaluate({"s": value})

                # compiled:
                with self.assertRaises(TypeError):
                    # the text comes from the predicate built just above:
                    eval(  # pylint: disable=eval-used
                        like.compile(), {"re": re}, {"tup": {"s": value}}
                    )

    def test_repr_round_trip_and_other_predicates(self) -> None:
        """repr gives code that rebuilds an equal Like; a Like differs from an Eq on the same column and string."""
        like: Like = Like(Column("label"), "%O'XYZ\\n\n")
        # the repr is code that only the classes of this module need:
        rebuilt: Any = eval(  # pylint: disable=eval-used
            repr(like), {"Like": Like, "Column": Column}
        )
        self.assertEqual(rebuilt, like)

        # Like and Eq differ, from both sides, and count twice in a set:
        eq: Predicate = Eq(Column("s"), Constant("a"))
        self.assertNotEqual(Like(Column("s"), "a"), eq)
        self.assertNotEqual(eq, Like(Column("s"), "a"))
        self.assertEqual(len({Like(Column("s"), "a"), eq}), 2)


class TestLikeInFilter(_TempFolderTest):
    """A filter with Like, interpreted and compiled."""

    def test_interpreted_equals_compiled(self) -> None:
        """A filter with Like and Not(Like) gives the same rows in both modes, and imports re once."""
        rows: list[dict[str, Any]] = [
            {"id": 1, "label": "big xyz"},
            {"id": 2, "label": "old xyz"},
            {"id": 3, "label": "small abc"},
            {"id": 4, "label": "new xyz"},
        ]
        predicate: Predicate = And(
            Like(Column("label"), "%xyz"),
            Not(Like(Column("label"), "old%")),
        )

        # the interpreter keeps the rows 1 and 4:
        interpreted: list[tuple] = interpret_rows(rows, predicate)
        self.assertEqual([row[0] for row in interpreted], [1, 4])

        # the compiled plan gives the same rows and imports re once, after pickle:
        code: str = Collect(Filter(Scan(self.store("r", rows)), predicate)).compile()
        self.assertEqual(run_code(code), interpreted)
        self.assertTrue(code.startswith("import pickle\nimport re\n\n"))
        self.assertEqual(code.count("import re\n"), 1)

    def test_nasty_pattern(self) -> None:
        """A pattern with quotes, a backslash, a newline and ``'); import os; ('`` stays data in the compiled filter.

        Would fail if the raw pattern, and not the repr of the translated regex, were written into the code.
        """
        pattern: str = "%'); import os; ('" + "\"'\\\n%"
        rows: list[dict[str, Any]] = [
            {"n": 1, "s": "x'); import os; ('\"'\\\ny"},
            {"n": 2, "s": "'); import os; ('"},
            # the nasty constant of TestCodeInjection: it holds the injection text, but other quotes follow, so
            # it must not match:
            {"n": 3, "s": NASTY_VALUE},
            {"n": 4, "s": "'); import os; ('\"'\\\n"},
        ]
        predicate: Predicate = Like(Column("s"), pattern)

        # the interpreter keeps rows 1 and 4:
        interpreted: list[tuple] = interpret_rows(rows, predicate)
        self.assertEqual([row[0] for row in interpreted], [1, 4])

        # the compiled plan runs and keeps the same rows:
        code: str = Collect(Filter(Scan(self.store("r", rows)), predicate)).compile()
        self.assertEqual(run_code(code), interpreted)

        # the code imports pickle and re only, and its statements are those of a filter plan:
        tree: ast.Module = ast.parse(code)
        imports: list[str] = [
            ast.unparse(node)
            for node in ast.walk(tree)
            if isinstance(node, (ast.Import, ast.ImportFrom))
        ]
        self.assertEqual(imports, ["import pickle", "import re"])
        self.assertEqual(
            [type(statement) for statement in tree.body],
            [ast.Import, ast.Import, ast.Assign, ast.With],
        )

    def test_missing_column(self) -> None:
        """A filter with Like raises a KeyError for a missing column, in both modes."""
        rows: list[dict[str, Any]] = [{"name": "big xyz"}]
        predicate: Predicate = Not(Like(Column("label"), "%xyz"))

        # interpreted:
        with self.assertRaises(KeyError):
            interpret_rows(rows, predicate)

        # compiled:
        code: str = Collect(Filter(Scan(self.store("r", rows)), predicate)).compile()
        with self.assertRaises(KeyError):
            run_code(code)

    def test_none_is_filtered_out_as_by_duckdb(self) -> None:
        """A filter with Like keeps no row whose value is None, in both modes, as DuckDB keeps no row of NULL LIKE."""
        rows: list[dict[str, Any]] = [
            {"n": 1, "label": None},
            {"n": 2, "label": "big xyz"},
        ]
        predicate: Predicate = Like(Column("label"), "%")

        # DuckDB keeps only the row with a string:
        connection: duckdb.DuckDBPyConnection = self.enterContext(
            duckdb.connect(":memory:")
        )
        expected: list[tuple[Any, ...]] = connection.execute(
            "SELECT n, label FROM (VALUES (1, NULL), (2, 'big xyz')) r(n, label) WHERE label LIKE '%'"
        ).fetchall()
        self.assertEqual(expected, [(2, "big xyz")])

        # so do the interpreted and the compiled plan:
        interpreted: list[tuple] = interpret_rows(rows, predicate)
        self.assertEqual(interpreted, expected)
        code: str = Collect(Filter(Scan(self.store("r", rows)), predicate)).compile()
        self.assertEqual(run_code(code), expected)


if __name__ == "__main__":
    unittest.main()
