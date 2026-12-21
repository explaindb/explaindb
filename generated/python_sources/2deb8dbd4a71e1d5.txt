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
"""Tests for the sums and averages of the operator ``GroupBy`` with DuckDB's types, interpreted and compiled."""

import os
import unittest
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import duckdb

from system.query_processing.arithmetic import ARITHMETIC_IMPORT
from system.query_processing.expressions import (
    Add,
    Column,
    Constant,
    Div,
    Mul,
    Sub,
    Value,
)
from system.query_processing.operators import (
    Aggregate,
    AggregateFunction,
    Collect,
    GroupBy,
    Map,
    Operator,
    Scan,
    _imports_of,
)
from system.tests.duckdb_rows import REL_TOL, DuckDBRowsTestCase, query_dicts

# the cases of the types of DuckDB: a name, the type of the column v, and rows (k, v) as SQL; the values are chosen
# so that the sums need many digits and the averages are not exact:
_TYPE_CASES: list[tuple[str, str, str]] = [
    (
        "INTEGER",
        "INTEGER",
        "('a', 3), ('b', -7), ('a', 12), ('b', NULL), ('a', 2147483647)",
    ),
    (
        "BIGINT near 2^63",
        "BIGINT",
        "('a', 9223372036854775807), ('a', 9223372036854775806), ('b', -9223372036854775808), "
        "('b', -9223372036854775807), ('b', 5)",
    ),
    (
        "DECIMAL(15,2)",
        "DECIMAL(15,2)",
        "('a', 39105.09), ('a', 57998.91), ('a', 38732.98), ('b', 0.01), ('b', -0.01), ('b', NULL)",
    ),
    (
        "DECIMAL(38,2) of 29 to 35 digits",
        "DECIMAL(38,2)",
        "('a', 99999999999999999999999999999999.99), ('a', 99999999999999999999999999999999.99), "
        "('b', 12345678901234567890123456789.01), ('b', -0.02), ('b', 1.00)",
    ),
    (
        "DOUBLE with infinities and NaN",
        "DOUBLE",
        "('a', 'inf'), ('a', 1.5), ('b', 'nan'), ('b', 2.0), ('b', '-inf'), ('c', 'inf'), ('c', '-inf'), "
        "('d', 'nan'), ('d', NULL), ('e', 1e308), ('e', 1e308)",
    ),
]


# the functions that add their values with the module arithmetic:
_SUM_AND_AVG: list[AggregateFunction] = ["sum", "avg"]


def _every_function(attribute: str) -> list[Aggregate]:
    """Every aggregate function over one attribute, and count(*).

    :param attribute: The attribute to aggregate.
    :return: count(*), count, sum, min, max and avg of the attribute, each named after its function.
    """
    return [
        Aggregate("count", None, "rows"),
        Aggregate("count", attribute, "values"),
        Aggregate("sum", attribute, "total"),
        Aggregate("min", attribute, "least"),
        Aggregate("max", attribute, "most"),
        Aggregate("avg", attribute, "mean"),
    ]


def _sql_of(keys: list[str], aggregates: list[Aggregate]) -> str:
    """The SELECT list of DuckDB for a grouping: the keys, then the aggregates, in the order of ``GroupBy``'s output.

    :param keys: The grouping attributes.
    :param aggregates: The aggregates.
    :return: The SELECT list, e.g. ``k, count(*), sum(v), count(DISTINCT v)``.
    """
    return ", ".join(
        keys
        + [
            f"{a.function}({'DISTINCT ' if a.distinct else ''}{a.attribute or '*'})"
            for a in aggregates
        ]
    )


def _grouping(
    relation: str,
    keys: list[str],
    aggregates: list[Aggregate],
    computations: dict[str, Value] | None = None,
) -> Callable[[str], Collect]:
    """A builder of the plan ``Collect(GroupBy(Scan(relation)))``, with a ``Map`` below the grouping if asked for.

    :param relation: The name of the relation the scan reads.
    :param keys: The grouping attributes.
    :param aggregates: The aggregates.
    :param computations: The new columns of a ``Map`` between the scan and the grouping, or None for no ``Map``.
    :return: A function that builds a fresh plan over the relations stored in a folder.
    """

    def make_plan(folder: str) -> Collect:
        """The plan group by keys computing the aggregates over the relation in ``folder``."""
        child: Operator = Scan(os.path.join(folder, f"{relation}.pkl"))
        if computations is not None:
            child = Map(child, computations)
        return Collect(GroupBy(child, keys, aggregates))

    return make_plan


class GroupByTypesTest(DuckDBRowsTestCase):
    """Sums and averages of ``GroupBy`` give DuckDB's values and types in both modes."""

    def setUp(self) -> None:
        """Opens a DuckDB database in memory."""
        self.connection: duckdb.DuckDBPyConnection = self.enterContext(
            duckdb.connect(":memory:")
        )

    def _table(self, name: str, columns: str, rows: str) -> list[dict[str, Any]]:
        """Creates a table in DuckDB and reads its rows back as dicts, in insertion order.

        :param name: The name of the table.
        :param columns: The columns with their types, e.g. ``k VARCHAR, v INTEGER``.
        :param rows: The rows as SQL, e.g. ``('a', 1), ('b', 2)``; empty for an empty table.
        :return: The rows, with DuckDB's Python values.
        """
        self.connection.execute(f"CREATE TABLE {name} ({columns})")
        if rows:
            self.connection.execute(f"INSERT INTO {name} VALUES {rows}")
        return query_dicts(self.connection, f"SELECT * FROM {name} ORDER BY rowid")

    def _assertSameAsDuckDB(
        self,
        relation: str,
        rows: list[dict[str, Any]],
        keys: list[str],
        aggregates: list[Aggregate],
    ) -> None:
        """Asserts that ``GroupBy`` over a table gives DuckDB's groups, in both modes and in any order; a ``float``
        (an avg) up to :data:`REL_TOL`.

        :param relation: The name of the table in DuckDB and of the relation the plan scans.
        :param rows: The rows of the table.
        :param keys: The grouping attributes.
        :param aggregates: The aggregates.
        """
        group_by: str = f" GROUP BY {', '.join(keys)}" if keys else ""
        expected: list[tuple[Any, ...]] = self.connection.execute(
            f"SELECT {_sql_of(keys, aggregates)} FROM {relation}{group_by}"
        ).fetchall()
        make_plan: Callable[[str], Collect] = _grouping(relation, keys, aggregates)
        for mode, actual in self.run_both(make_plan, {relation: rows}):
            with self.subTest(mode=mode, keys=keys):
                self.assertSameRowsInAnyOrder(actual, expected, REL_TOL)

    def test_every_function_of_each_type_gives_duckdbs_values_and_types(self) -> None:
        """For INTEGER, BIGINT near 2^63, DECIMAL(15,2), DECIMAL(38,2) and DOUBLE with infinities and NaN, every
        function with and without a key gives DuckDB's value and type: an int sum is exact, a Decimal sum keeps the
        scale, every avg is a float, a float sum follows IEEE 754 (``inf + -inf`` is NaN), and NaN is the largest
        value for min and max.
        """
        for index, (name, column_type, rows) in enumerate(_TYPE_CASES):
            with self.subTest(type=name):
                # one table per type:
                table: str = f"t_{index}"
                data: list[dict[str, Any]] = self._table(
                    table, f"k VARCHAR, v {column_type}", rows
                )

                # grouped by k and over the whole table:
                for keys in (["k"], []):
                    self._assertSameAsDuckDB(table, data, keys, _every_function("v"))

    def test_all_nans_form_one_group(self) -> None:
        """Every NaN of a DOUBLE grouping attribute falls into one group, apart from infinity and NULL, as in
        DuckDB; the NaNs read back from DuckDB are distinct objects, which Python's dict would keep apart.
        """
        rows: list[dict[str, Any]] = self._table(
            "t",
            "k DOUBLE, v INTEGER",
            "('nan', 1), ('inf', 2), ('nan', 3), (NULL, 4), ('-nan', 5), (1.5, 6), ('inf', 7)",
        )

        # the NaNs are distinct float objects:
        nans: list[float] = [row["k"] for row in rows if row["k"] != row["k"]]
        self.assertEqual(len(nans), 3)
        self.assertIsNot(nans[0], nans[1])

        # each mode gives DuckDB's four groups:
        self._assertSameAsDuckDB(
            "t",
            rows,
            ["k"],
            [Aggregate("count", None, "rows"), Aggregate("sum", "v", "total")],
        )

    def test_a_distinct_count_counts_each_value_once(self) -> None:
        """``count(DISTINCT v)`` counts the different values of a group, skips NULL and counts all NaNs as one value,
        next to ``count(v)``, ``count(*)`` and a second distinct count, with and without a key and over no row, as
        DuckDB."""
        aggregates: list[Aggregate] = [
            Aggregate("count", "v", "different", distinct=True),
            Aggregate("count", "v", "values"),
            Aggregate("count", None, "rows"),
            Aggregate("count", "k", "keys", distinct=True),
        ]

        # repeated values, NULL, NaNs (distinct objects) and a group of only NULL:
        rows: list[dict[str, Any]] = self._table(
            "t",
            "k VARCHAR, v DOUBLE",
            "('a', 1.0), ('a', 1.0), ('a', 2.0), ('a', NULL), ('b', 'nan'), ('b', '-nan'), ('b', 'nan'), "
            "('b', NULL), ('c', NULL)",
        )
        for keys in (["k"], []):
            self._assertSameAsDuckDB("t", rows, keys, aggregates)

        # no row: no group with a key, one group with counts 0 without:
        empty: list[dict[str, Any]] = self._table("e", "k VARCHAR, v DOUBLE", "")
        for keys in (["k"], []):
            self._assertSameAsDuckDB("e", empty, keys, aggregates)

    def test_every_function_over_distinct_values_gives_duckdbs_values_and_types(
        self,
    ) -> None:
        """For every type of :data:`_TYPE_CASES`, each function over DISTINCT values gives DuckDB's value and type, with
        and without a key, next to the function without DISTINCT."""
        functions: list[AggregateFunction] = ["count", "sum", "avg", "min", "max"]
        aggregates: list[Aggregate] = [
            Aggregate(function, "v", f"{function}_distinct", distinct=True)
            for function in functions
        ] + [Aggregate(function, "v", function) for function in functions]
        for index, (name, column_type, rows) in enumerate(_TYPE_CASES):
            with self.subTest(type=name):
                # one table per type, every row twice, so DISTINCT has repetitions to remove:
                table: str = f"d_{index}"
                data: list[dict[str, Any]] = self._table(
                    table, f"k VARCHAR, v {column_type}", f"{rows}, {rows}"
                )

                # grouped by k and over the whole table:
                for keys in (["k"], []):
                    self._assertSameAsDuckDB(table, data, keys, aggregates)

    def test_distinct_values_skip_null_and_count_all_nans_once(self) -> None:
        """Over DISTINCT values, sum, avg, min and max skip NULL, take all NaNs for one value and give NULL for a group
        without a value and over no row, as DuckDB."""
        functions: list[AggregateFunction] = ["sum", "avg", "min", "max"]
        aggregates: list[Aggregate] = [
            Aggregate(function, "v", function, distinct=True) for function in functions
        ]

        # repeated values, NULL, NaNs (distinct objects) and a group of only NULL:
        rows: list[dict[str, Any]] = self._table(
            "n",
            "k VARCHAR, v DOUBLE",
            "('a', 1.0), ('a', 1.0), ('a', 2.0), ('a', NULL), ('b', 'nan'), ('b', '-nan'), ('b', 3.0), "
            "('c', NULL)",
        )
        for keys in (["k"], []):
            self._assertSameAsDuckDB("n", rows, keys, aggregates)

        # no row: no group with a key, one group of NULLs without:
        empty: list[dict[str, Any]] = self._table("m", "k VARCHAR, v DOUBLE", "")
        for keys in (["k"], []):
            self._assertSameAsDuckDB("m", empty, keys, aggregates)

    def test_distinct_values_are_folded_in_the_order_of_first_sight(self) -> None:
        """A float sum over DISTINCT values adds the values in the order the grouping first saw them, in both modes:
        rounding makes the sum depend on the order, e.g. ``1e100 + -1e100 + 1.0`` is 1.0, ``1e100 + 1.0 + -1e100`` 0.0.
        """
        aggregates: list[Aggregate] = [Aggregate("sum", "v", "total", distinct=True)]
        # each case: the values in the order of the rows, with repetitions, and the sum in the order of first sight:
        cases: list[tuple[list[float], float]] = [
            ([1e100, -1e100, 1e100, 1.0], 1.0),
            ([0.2, 0.3, 0.2, 0.1], 0.6),
            ([3.0, 1e16, -1e16, 1.0, 3.0], 5.0),
        ]
        for values, total in cases:
            rows: list[dict[str, Any]] = [{"v": value} for value in values]
            for mode, actual in self.run_both(
                _grouping("t", [], aggregates), {"t": rows}
            ):
                with self.subTest(values=values, mode=mode):
                    self.assertEqual(actual, [(total,)])

    def test_grouping_without_aggregates_keeps_each_key_once(self) -> None:
        """A grouping without aggregates, the plan of SELECT DISTINCT, gives each different key once: NULL once, all
        NaNs once, as DuckDB's DISTINCT."""
        rows: list[dict[str, Any]] = self._table(
            "g",
            "k VARCHAR, v DOUBLE",
            "('a', 1.0), ('a', 1.0), ('a', NULL), ('b', NULL), ('a', NULL), ('b', 'nan'), ('b', 'nan')",
        )
        expected: list[tuple[Any, ...]] = self.connection.execute(
            "SELECT DISTINCT k, v FROM g"
        ).fetchall()
        make_plan: Callable[[str], Collect] = _grouping("g", ["k", "v"], [])
        for mode, actual in self.run_both(make_plan, {"g": rows}):
            with self.subTest(mode=mode):
                self.assertSameRowsInAnyOrder(actual, expected)
                self.assertEqual(len(actual), 4)

    def test_a_decimal_sum_of_more_than_28_digits_is_exact(self) -> None:
        """A sum of two DECIMAL(38,2) values needs 35 digits; it is exact and keeps the scale 2, in both modes."""
        rows: list[dict[str, Any]] = [
            {"v": Decimal("99999999999999999999999999999999.99")},
            {"v": Decimal("99999999999999999999999999999999.99")},
        ]
        make_plan: Callable[[str], Collect] = _grouping(
            "t", [], [Aggregate("sum", "v", "total")]
        )

        # DuckDB's sum, written out:
        for mode, actual in self.run_both(make_plan, {"t": rows}):
            with self.subTest(mode=mode):
                self.assertSameRows(
                    actual, [(Decimal("199999999999999999999999999999999.98"),)]
                )

    def test_an_average_of_decimals_is_the_correctly_rounded_float(self) -> None:
        """The avg of three DECIMAL(15,2) values is the float nearest to the exact quotient, as DuckDB's; dividing
        the sum converted to float by the count would be one unit in the last place larger.
        """
        values: list[Decimal] = [
            Decimal("39105.09"),
            Decimal("57998.91"),
            Decimal("38732.98"),
        ]
        make_plan: Callable[[str], Collect] = _grouping(
            "t", [], [Aggregate("avg", "v", "mean")]
        )

        # the naive quotient is another float:
        self.assertEqual(float(sum(values)) / 3, 45278.99333333334)

        # DuckDB's avg over the same values is the constant below, up to the last bits of its long double:
        self._table("t", "v DECIMAL(15,2)", ", ".join(f"({v})" for v in values))
        duckdb_mean: Any = self.connection.execute("SELECT avg(v) FROM t").fetchone()
        assert duckdb_mean is not None
        self.assertSameValue(duckdb_mean[0], 45278.99333333333, REL_TOL)

        # each mode gives the correctly rounded average, which is DuckDB's:
        for mode, actual in self.run_both(make_plan, {"t": [{"v": v} for v in values]}):
            with self.subTest(mode=mode):
                self.assertEqual(actual, [(45278.99333333333,)])
                self.assertIs(type(actual[0][0]), float)

    def test_a_running_decimal_sum_may_pass_38_digits_in_any_order(self) -> None:
        """The DECIMAL(38,0) values 6E37, 6E37, -6E37 sum to 6E37 in both orders, as in DuckDB, which adds them in a
        128-bit integer: the running sum 1.2E38 of the first order has 39 digits but stays within 128 bits.
        """
        six: int = 6 * 10**37
        orders: list[list[int]] = [[six, six, -six], [six, -six, six]]
        for index, order in enumerate(orders):
            with self.subTest(order=order):
                # one table per order, read back from DuckDB:
                table: str = f"t_{index}"
                rows: list[dict[str, Any]] = self._table(
                    table, "v DECIMAL(38,0)", ", ".join(f"({v})" for v in order)
                )

                # DuckDB's sum is 6E37:
                total: Any = self.connection.execute(
                    f"SELECT sum(v) FROM {table}"
                ).fetchone()
                assert total is not None
                self.assertEqual(total[0], Decimal(six))

                # sum and avg give DuckDB's values in both modes:
                self._assertSameAsDuckDB(table, rows, [], _every_function("v"))

    def test_a_final_decimal_sum_of_more_than_38_digits_is_a_value_error(self) -> None:
        """The sum of the DECIMAL(38,0) values 6E37 and 6E37 has 39 digits: a ValueError in both modes. DuckDB gives
        it as a DECIMAL(38,0), a value outside its type that fails in the next computation; the avg is DuckDB's.
        """
        rows: list[dict[str, Any]] = self._table(
            "t", "v DECIMAL(38,0)", f"({6 * 10**37}), ({6 * 10**37})"
        )

        # DuckDB gives the sum of 39 digits, which fails as soon as it is computed with:
        total: Any = self.connection.execute("SELECT sum(v) FROM t").fetchone()
        assert total is not None
        self.assertEqual(total[0], Decimal(12 * 10**37))
        with self.assertRaises(duckdb.OutOfRangeException):
            self.connection.execute("SELECT sum(v) + 0 FROM t").fetchall()

        # the sum fails in each mode:
        make_plan: Callable[[str], Collect] = _grouping(
            "t", [], [Aggregate("sum", "v", "total")]
        )
        for mode, message in self.errors_of_both(make_plan, {"t": rows}, ValueError):
            with self.subTest(mode=mode):
                self.assertIn("needs more than 38 digits", message)

        # the avg is DuckDB's in both modes:
        self._assertSameAsDuckDB("t", rows, [], [Aggregate("avg", "v", "mean")])

    def test_a_running_decimal_sum_beyond_128_bits_is_a_value_error(self) -> None:
        """The DECIMAL(38,0) values n, n, -n, -n with n = 10^38 - 1 sum to 0, but the running sum 2n exceeds
        2^127 - 1: DuckDB fails with an overflow of its 128-bit sum, and sum and avg fail in both modes.
        """
        n: int = 10**38 - 1
        rows: list[dict[str, Any]] = self._table(
            "t", "v DECIMAL(38,0)", ", ".join(f"({v})" for v in [n, n, -n, -n])
        )

        # DuckDB fails with an overflow, in sum and avg:
        for function in _SUM_AND_AVG:
            with self.assertRaises(duckdb.OutOfRangeException):
                self.connection.execute(f"SELECT {function}(v) FROM t").fetchall()

        # sum and avg fail in each mode:
        for function in _SUM_AND_AVG:
            make_plan: Callable[[str], Collect] = _grouping(
                "t", [], [Aggregate(function, "v", "result")]
            )
            for mode, message in self.errors_of_both(
                make_plan, {"t": rows}, ValueError
            ):
                with self.subTest(function=function, mode=mode):
                    self.assertIn("overflows DuckDB's 128-bit sum", message)

    def test_a_value_that_is_no_number_raises_also_alone_in_its_group(self) -> None:
        """sum and avg check every value, the first of a group too: a group of one str or bool is a TypeError, of
        one Decimal NaN a ValueError, and so is such a value after a number, in both modes.
        """
        # each case: the values of the one group and the expected error:
        cases: list[tuple[str, list[Any], type[Exception]]] = [
            ("one str", ["7"], TypeError),
            ("one bool", [True], TypeError),
            ("one Decimal NaN", [Decimal("NaN")], ValueError),
            ("a bool after a number", [1, True], TypeError),
            ("a Decimal infinity after a number", [1, Decimal("Infinity")], ValueError),
        ]
        for case, values, error in cases:
            for function in _SUM_AND_AVG:
                make_plan: Callable[[str], Collect] = _grouping(
                    "t", ["k"], [Aggregate(function, "v", "result")]
                )
                rows: list[dict[str, Any]] = [{"k": "a", "v": v} for v in values]
                for mode, message in self.errors_of_both(make_plan, {"t": rows}, error):
                    with self.subTest(case=case, function=function, mode=mode):
                        self.assertIn("arithmetic needs", message)

    def test_a_lone_decimal_gets_duckdbs_form(self) -> None:
        """The only value of a group is added like every other: ``1E+2`` sums to ``100``, ``-0.00`` to ``0.00``, and
        the average is the float of the value, in both modes."""
        # each case: the one value, its sum and its average:
        cases: list[tuple[Decimal, Decimal, float]] = [
            (Decimal("1E+2"), Decimal("100"), 100.0),
            (Decimal("-0.00"), Decimal("0.00"), 0.0),
        ]
        for value, total, mean in cases:
            make_plan: Callable[[str], Collect] = _grouping(
                "t",
                ["k"],
                [Aggregate("sum", "v", "total"), Aggregate("avg", "v", "mean")],
            )
            for mode, actual in self.run_both(
                make_plan, {"t": [{"k": "a", "v": value}]}
            ):
                with self.subTest(value=value, mode=mode):
                    self.assertSameRows(actual, [("a", total, mean)])

    def test_a_lone_decimal_without_a_form_of_duckdb_is_a_value_error(self) -> None:
        """A group of one Decimal of 39 or 40 digits, or of ``1E+99999999``, fails in sum and avg, in both modes;
        the last one fails at once instead of expanding its exponent."""
        values: list[Decimal] = [
            Decimal("1" * 39),
            Decimal("1" * 40),
            Decimal("1E+99999999"),
        ]
        for value in values:
            for function in _SUM_AND_AVG:
                make_plan: Callable[[str], Collect] = _grouping(
                    "t", ["k"], [Aggregate(function, "v", "result")]
                )
                rows: list[dict[str, Any]] = [{"k": "a", "v": value}]
                for mode, message in self.errors_of_both(
                    make_plan, {"t": rows}, ValueError
                ):
                    with self.subTest(value=value, function=function, mode=mode):
                        self.assertIn("needs more than 38 digits", message)

    def test_doubles_from_a_map_with_a_division(self) -> None:
        """Every function over DOUBLE values that a map computes by a division gives DuckDB's values, with and
        without a key; the quotients are exact in binary, so the sums do not depend on the order of the additions.
        """
        rows: list[dict[str, Any]] = self._table(
            "t",
            "k VARCHAR, a INTEGER, b INTEGER",
            "('x', 1, 2), ('x', 3, 4), ('y', 5, 8), ('x', -7, 4), ('y', 9, 16)",
        )
        aggregates: list[Aggregate] = _every_function("q")
        for keys in (["k"], []):
            # DuckDB computes a / b in the aggregates:
            group_by: str = " GROUP BY k" if keys else ""
            select: str = _sql_of(keys, aggregates).replace("(q)", "(a / b)")
            expected: list[tuple[Any, ...]] = self.connection.execute(
                f"SELECT {select} FROM t{group_by}"
            ).fetchall()

            # each mode gives DuckDB's groups over map(q = a / b)(t):
            make_plan: Callable[[str], Collect] = _grouping(
                "t", keys, aggregates, {"q": Div(Column("a"), Column("b"))}
            )
            for mode, actual in self.run_both(make_plan, {"t": rows}):
                with self.subTest(mode=mode, keys=keys):
                    self.assertSameRowsInAnyOrder(actual, expected, REL_TOL)

    def test_every_function_over_an_empty_input(self) -> None:
        """Over an empty input, a grouping with a key gives no row, and one without a key gives one row with
        count 0 and None for sum, min, max and avg, as DuckDB, for each type."""
        for index, (name, column_type, _rows) in enumerate(_TYPE_CASES):
            with self.subTest(type=name):
                table: str = f"empty_{index}"
                rows: list[dict[str, Any]] = self._table(
                    table, f"k VARCHAR, v {column_type}", ""
                )
                for keys in (["k"], []):
                    self._assertSameAsDuckDB(table, rows, keys, _every_function("v"))

    def test_groups_of_only_none(self) -> None:
        """A group whose values are all NULL gives count 0 and None for sum, min, max and avg, beside a group with
        values, as DuckDB, with and without a key."""
        for index, column_type in enumerate(("INTEGER", "DECIMAL(15,2)", "DOUBLE")):
            with self.subTest(type=column_type):
                table: str = f"nulls_{index}"
                rows: list[dict[str, Any]] = self._table(
                    table,
                    f"k VARCHAR, v {column_type}",
                    "('a', NULL), ('b', 2), ('a', NULL), ('b', 3)",
                )
                for keys in (["k"], []):
                    self._assertSameAsDuckDB(table, rows, keys, _every_function("v"))

                # a table of only NULLs, without a key:
                only_nulls: list[dict[str, Any]] = [r for r in rows if r["k"] == "a"]
                self.connection.execute(
                    f"CREATE TABLE only_{table} AS SELECT * FROM {table} WHERE k = 'a'"
                )
                self._assertSameAsDuckDB(
                    f"only_{table}", only_nulls, [], _every_function("v")
                )

    def test_q1_shaped_grouping_over_a_map(self) -> None:
        """The shape of TPC-H Q1: a map computes the discounted price and the charge, a grouping on two keys sums and
        averages them, and the result is DuckDB's in both modes."""
        rows: list[dict[str, Any]] = self._table(
            "lineitem",
            "l_returnflag VARCHAR, l_linestatus VARCHAR, l_quantity DECIMAL(15,2), "
            "l_extendedprice DECIMAL(15,2), l_discount DECIMAL(15,2), l_tax DECIMAL(15,2)",
            "('A', 'F', 17, 21168.23, 0.04, 0.02), ('N', 'O', 36, 45983.16, 0.09, 0.06), "
            "('A', 'F', 8, 13309.60, 0.10, 0.02), ('R', 'F', 28, 28955.64, 0.09, 0.06), "
            "('N', 'O', 24, 22824.48, 0.10, 0.04), ('A', 'F', 32, 49620.16, 0.07, 0.02), "
            "('R', 'F', 38, 44694.46, 0.00, 0.05)",
        )

        # Q1 without its filter on the date and its ORDER BY:
        expected: list[tuple[Any, ...]] = self.connection.execute(
            "SELECT l_returnflag, l_linestatus, sum(l_quantity), sum(l_extendedprice), "
            "sum(l_extendedprice * (1 - l_discount)), "
            "sum(l_extendedprice * (1 - l_discount) * (1 + l_tax)), avg(l_quantity), "
            "avg(l_extendedprice), avg(l_discount), count(*) "
            "FROM lineitem GROUP BY l_returnflag, l_linestatus"
        ).fetchall()

        def make_plan(folder: str) -> Collect:
            """The plan group by returnflag, linestatus over map(disc_price, charge)(lineitem)."""
            scan: Scan = Scan(os.path.join(folder, "lineitem.pkl"))
            disc_price = Mul(Column("l_extendedprice"), Sub(1, Column("l_discount")))
            charge = Mul(disc_price, Add(1, Column("l_tax")))
            computed: Map = Map(scan, {"disc_price": disc_price, "charge": charge})
            return Collect(
                GroupBy(
                    computed,
                    ["l_returnflag", "l_linestatus"],
                    [
                        Aggregate("sum", "l_quantity", "sum_qty"),
                        Aggregate("sum", "l_extendedprice", "sum_base_price"),
                        Aggregate("sum", "disc_price", "sum_disc_price"),
                        Aggregate("sum", "charge", "sum_charge"),
                        Aggregate("avg", "l_quantity", "avg_qty"),
                        Aggregate("avg", "l_extendedprice", "avg_price"),
                        Aggregate("avg", "l_discount", "avg_disc"),
                        Aggregate("count", None, "count_order"),
                    ],
                )
            )

        # each mode gives DuckDB's groups:
        for mode, actual in self.run_both(make_plan, {"lineitem": rows}):
            with self.subTest(mode=mode):
                self.assertSameRowsInAnyOrder(actual, expected, REL_TOL)


class GroupByWithoutAggregatesTest(DuckDBRowsTestCase):
    """A grouping without aggregates gives its keys only, in both modes."""

    def test_without_aggregates(self) -> None:
        """With a key it gives one row per distinct key, none for an empty input; without a key it gives one empty
        row, also for an empty input."""
        rows: list[dict[str, Any]] = [{"k": "a"}, {"k": "b"}, {"k": "a"}]

        # each case: the keys, the input and the rows:
        cases: list[tuple[list[str], list[dict[str, Any]], list[tuple[Any, ...]]]] = [
            (["k"], rows, [("a",), ("b",)]),
            (["k"], [], []),
            ([], rows, [()]),
            ([], [], [()]),
        ]
        for keys, data, expected in cases:
            for mode, actual in self.run_both(_grouping("t", keys, []), {"t": data}):
                with self.subTest(keys=keys, rows=len(data), mode=mode):
                    self.assertEqual(actual, expected)


class AggregateTest(unittest.TestCase):
    """The checks of an :class:`Aggregate`."""

    def test_every_aggregate_of_an_attribute_may_be_distinct(self) -> None:
        """A distinct ``count(*)`` is a ValueError; every function of an attribute may be distinct, and its
        intermediate value is a dict of the values seen, in the order of first sight."""
        # count(*) counts rows:
        with self.assertRaises(ValueError):
            Aggregate("count", None, "r", distinct=True)

        # every function of an attribute keeps the values seen:
        functions: list[AggregateFunction] = ["count", "sum", "avg", "min", "max"]
        for function in functions:
            with self.subTest(function=function):
                self.assertEqual(
                    Aggregate(function, "v", "r", distinct=True).state(),
                    {"r_seen": {}},
                )

        # a distinct count keeps the values seen, and each group gets a dict of its own:
        counted: Aggregate = Aggregate("count", "v", "c", distinct=True)
        self.assertEqual(counted.state(), {"c_seen": {}})
        self.assertIsNot(counted.state()["c_seen"], counted.state()["c_seen"])


class GroupByImportsTest(unittest.TestCase):
    """The generated code of a grouping imports the module ``arithmetic`` if it has grouping attributes or an
    aggregate other than count, or a distinct count."""

    def test_imports_of_a_grouping(self) -> None:
        """A grouping with sum, avg, min, max or a grouping attribute needs the import of the module
        ``arithmetic``, one with only count and without grouping attributes does not; the imports of the operators
        below a grouping are kept."""
        scan: Scan = Scan("t.pkl")

        # sum, avg, min and max need the import:
        functions: list[AggregateFunction] = ["sum", "avg", "min", "max"]
        for function in functions:
            with self.subTest(function=function):
                grouping: GroupBy = GroupBy(scan, [], [Aggregate(function, "v", "r")])
                self.assertEqual(_imports_of(grouping), {ARITHMETIC_IMPORT})

        # a grouping attribute needs it for the one NaN of a key, count alone does not:
        keyed: GroupBy = GroupBy(Scan("t.pkl"), ["k"], [Aggregate("count", "v", "c")])
        self.assertEqual(_imports_of(keyed), {ARITHMETIC_IMPORT})
        counted_only: GroupBy = GroupBy(
            Scan("t.pkl"),
            [],
            [Aggregate("count", "v", "c"), Aggregate("count", None, "n")],
        )
        self.assertEqual(_imports_of(counted_only), frozenset())

        # a distinct count needs it for the one NaN among its values:
        distinct: GroupBy = GroupBy(
            Scan("t.pkl"), [], [Aggregate("count", "v", "c", distinct=True)]
        )
        self.assertEqual(_imports_of(distinct), {ARITHMETIC_IMPORT})

        # a Decimal constant in a map below a grouping with only count still imports Decimal:
        computed: Map = Map(Scan("t.pkl"), {"fee": Constant(Decimal("1.50"))})
        counted: GroupBy = GroupBy(computed, [], [Aggregate("count", "fee", "c")])
        self.assertEqual(_imports_of(counted), {"from decimal import Decimal"})

        # the generated code of a plan with a sum imports the module once:
        code: str = Collect(
            GroupBy(Scan("t.pkl"), [], [Aggregate("sum", "v", "r")])
        ).compile()
        self.assertEqual(code.count(ARITHMETIC_IMPORT + "\n"), 1)


if __name__ == "__main__":
    unittest.main()
