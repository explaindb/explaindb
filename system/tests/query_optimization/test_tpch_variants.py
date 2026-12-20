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
"""Tests for the variants of a query with other constants, on a small table of a shop."""

import datetime
import unittest
from decimal import Decimal

import duckdb
import sqlglot
from sqlglot import exp

from system.tests.query_optimization.tpch_variants import (
    MAX_DAYS,
    MAX_STEPS,
    parameter_variant,
)

#: the seeds of the variants each test makes:
SEEDS: range = range(20)


def where_literals(sql: str) -> list[str]:
    """The texts of the literals of the WHERE clause of a query, in the order of the text.

    :param sql: The query.
    :return: The text of every literal, e.g. ``['2020-01-01', '1.50']``.
    """
    where: exp.Expr = sqlglot.parse_one(sql, read="duckdb").args["where"]
    return [literal.this for literal in where.find_all(exp.Literal)]


class ParameterVariantTest(unittest.TestCase):
    """The variants of queries over a table ``items`` with names, colours, prices, amounts and sale dates."""

    #: the colours in the table, which strings compared with ``color`` are drawn from:
    COLORS: set[str] = {"blue", "green", "red"}

    connection: duckdb.DuckDBPyConnection

    def setUp(self) -> None:
        """Creates the table ``items`` in DuckDB; one item has no colour."""
        self.connection = duckdb.connect(":memory:")
        self.connection.execute(
            "CREATE TABLE items (name VARCHAR, color VARCHAR, price DECIMAL(15, 2), amount INTEGER, sold DATE)"
        )
        self.connection.execute(
            "INSERT INTO items VALUES "
            "('pen', 'blue', 1.50, 3, DATE '2020-01-01'), "
            "('cup', 'red', 4.00, 1, DATE '2020-06-01'), "
            "('hat', 'green', 9.99, 2, DATE '2021-01-01'), "
            "('box', NULL, 2.25, 7, DATE '2021-06-01')"
        )

    def tearDown(self) -> None:
        """Closes the DuckDB connection."""
        self.connection.close()

    def variants(self, sql: str) -> list[str]:
        """The variants of a query for all of SEEDS.

        :param sql: The query.
        :return: One variant per seed.
        """
        return [parameter_variant(sql, self.connection, seed) for seed in SEEDS]

    def test_the_same_seed_gives_the_same_variant(self) -> None:
        """A seed always gives the same variant, and different seeds give different ones."""
        sql: str = "SELECT name FROM items WHERE amount < 5 AND color = 'blue'"
        self.assertEqual(self.variants(sql), self.variants(sql))
        self.assertGreater(len(set(self.variants(sql))), 1)

    def test_all_dates_move_by_the_same_number_of_days(self) -> None:
        """The dates of a variant move together by at most MAX_DAYS days, so a range keeps its length."""
        sql: str = (
            "SELECT name FROM items "
            "WHERE sold >= CAST('2020-01-01' AS DATE) AND sold < CAST('2021-01-01' AS DATE)"
        )
        start: datetime.date = datetime.date(2020, 1, 1)
        shifts: set[int] = set()
        for variant in self.variants(sql):
            # both ends of the range moved by the same number of days, within MAX_DAYS:
            low, high = [
                datetime.date.fromisoformat(text) for text in where_literals(variant)
            ]
            self.assertEqual(high - low, datetime.date(2021, 1, 1) - start)
            self.assertLessEqual(abs((low - start).days), MAX_DAYS)
            shifts.add((low - start).days)

        # the dates do move, by different numbers of days:
        self.assertGreater(len(shifts - {0}), 1)

    def test_numbers_move_by_steps_of_their_last_digit(self) -> None:
        """Each number moves by at most MAX_STEPS units of its last digit and keeps its decimal places."""
        sql: str = (
            "SELECT name FROM items WHERE price BETWEEN 1.50 AND 4.00 AND amount < 5"
        )
        originals: list[Decimal] = [Decimal("1.50"), Decimal("4.00"), Decimal("5")]
        steps: list[Decimal] = [Decimal("0.01"), Decimal("0.01"), Decimal("1")]
        moves: set[Decimal] = set()
        for variant in self.variants(sql):
            for text, original, step in zip(where_literals(variant), originals, steps):
                # the number moved by whole steps, within MAX_STEPS, and has as many decimal places:
                move: Decimal = (Decimal(text) - original) / step
                self.assertEqual(move, move.to_integral_value())
                self.assertLessEqual(abs(move), MAX_STEPS)
                self.assertEqual(
                    Decimal(text).as_tuple().exponent, original.as_tuple().exponent
                )
                moves.add(move)

        # the numbers do move, up and down:
        self.assertTrue(any(move > 0 for move in moves))
        self.assertTrue(any(move < 0 for move in moves))

    def test_strings_compared_with_a_column_come_from_its_values(self) -> None:
        """A string compared by ``=``, ``<>`` or ``IN`` with a column is one of the column's values other than NULL."""
        sql: str = (
            "SELECT name FROM items "
            "WHERE color = 'black' AND 'white' <> color AND color IN ('pink', 'grey')"
        )
        drawn: set[str] = set()
        for variant in self.variants(sql):
            drawn.update(where_literals(variant))
        self.assertEqual(drawn, self.COLORS)

    def test_other_constants_stay(self) -> None:
        """A LIKE pattern, a string compared with no plain column, the parameters of a type, the SELECT list and
        the LIMIT stay; a query without WHERE stays as it is."""
        sql: str = (
            "SELECT name, 2 * price FROM items "
            "WHERE name LIKE 'p%' AND upper(color) = 'BLUE' AND CAST(price AS DECIMAL(10, 2)) > 1 LIMIT 5"
        )
        for variant in self.variants(sql):
            # only the number compared with the price may move:
            tree: exp.Expr = sqlglot.parse_one(variant, read="duckdb")
            self.assertLessEqual({"p%", "BLUE"}, set(where_literals(variant)))
            data_type: exp.DataType | None = tree.find(exp.DataType)
            assert data_type is not None
            self.assertEqual(data_type.sql("duckdb"), "DECIMAL(10, 2)")
            self.assertEqual(tree.expressions[1].sql("duckdb"), "2 * price")
            self.assertEqual(tree.args["limit"].expression.this, "5")

        # without WHERE, there is nothing to replace:
        self.assertEqual(
            set(self.variants("SELECT name FROM items LIMIT 3")),
            {"SELECT name FROM items LIMIT 3"},
        )

    def test_a_number_moved_below_zero_is_negative(self) -> None:
        """A number moved below zero is written with a unary minus, which DuckDB reads as a negative number."""
        sql: str = "SELECT name FROM items WHERE amount >= 0"
        for variant in self.variants(sql):
            # DuckDB runs every variant:
            self.connection.execute(variant).fetchall()
        self.assertIn("SELECT name FROM items WHERE amount >= -1", self.variants(sql))


if __name__ == "__main__":
    unittest.main()
