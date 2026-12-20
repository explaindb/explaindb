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
"""Tests for the operator ``Map``, which computes new columns, interpreted and compiled."""

import contextlib
import copy
import io
import math
import os
import tempfile
import unittest
from datetime import date
from decimal import Decimal
from typing import Any, Callable

import duckdb

from system.query_processing.expressions import (
    Add,
    Column,
    Constant,
    Div,
    Gt,
    Lt,
    Mul,
    Neg,
    Sub,
    Value,
)
from system.query_processing.operators import (
    SHJ,
    Aggregate,
    AntiJ,
    Collect,
    Count,
    Filter,
    GroupBy,
    Map,
    Operator,
    Print,
    Project,
    Relation,
    Scan,
    SemiJ,
    Sort,
    SortKey,
    _imports_of,
)
from system.tests.duckdb_rows import DuckDBRowsTestCase, query_dicts
from system.tests.query_processing.plan_descriptions import (
    interpret,
    run_code,
    store_relations,
)

# a table of TPC-H's shape with DuckDB's types; small values, so no sum leaves the precision of Python's Decimal:
_CREATE_LINEITEM: str = (
    "CREATE TABLE lineitem (l_quantity INTEGER, l_extendedprice DECIMAL(15,2), "
    "l_discount DECIMAL(15,2), l_tax DECIMAL(15,2))"
)
_INSERT_LINEITEM: str = (
    "INSERT INTO lineitem VALUES (3, 100.00, 0.05, 0.08), (7, 20.50, 0.10, 0.00), "
    "(1, 7.25, 0.00, 0.02), (12, 1234.56, 0.07, 0.04)"
)

# TPC-H's revenue of Q3, Q5 and Q10: l_extendedprice * (1 - l_discount):
_DISC_PRICE: Value = Mul(Column("l_extendedprice"), Sub(1, Column("l_discount")))


class MapTest(DuckDBRowsTestCase):
    """The operator ``Map``: its results against DuckDB, its checks, its generated code and its dump."""

    def setUp(self) -> None:
        """Creates the typed table in DuckDB and reads its rows back as dicts, in insertion order."""
        self.connection: duckdb.DuckDBPyConnection = self.enterContext(
            duckdb.connect(":memory:")
        )
        self.connection.execute(_CREATE_LINEITEM)
        self.connection.execute(_INSERT_LINEITEM)
        self.rows: list[dict[str, Any]] = query_dicts(
            self.connection, "SELECT * FROM lineitem ORDER BY rowid"
        )

    def _run_both(
        self,
        make_plan: Callable[[str], Collect],
        rows: list[dict[str, Any]],
        orders: list[dict[str, Any]] | None = None,
    ) -> list[tuple[str, list[tuple[Any, ...]]]]:
        """Runs a plan over the relations ``lineitem`` and ``orders`` once interpreted and once compiled.

        :param make_plan: Builds a fresh plan whose scans read ``<relation>.pkl`` in the given folder.
        :param rows: The rows of the relation ``lineitem``.
        :param orders: The rows of the relation ``orders``, if the plan reads it.
        :return: The mode with its rows, for both modes.
        """
        return self.run_both(make_plan, {"lineitem": rows, "orders": orders or []})

    def _errors_of_both(
        self,
        make_plan: Callable[[str], Collect],
        rows: list[dict[str, Any]],
        error: type[Exception],
    ) -> list[tuple[str, str]]:
        """Runs a plan over the relation ``lineitem`` in both modes, and asserts that each run raises.

        :param make_plan: Builds a fresh plan whose scan reads ``lineitem.pkl`` in the given folder.
        :param rows: The rows of the relation ``lineitem``.
        :param error: The exception each run must raise.
        :return: The mode with the message of its exception, for both modes.
        """
        return self.errors_of_both(make_plan, {"lineitem": rows}, error)

    def test_q6_shaped_map_then_sum_gives_duckdbs_typed_values(self) -> None:
        """A map computing ``l_extendedprice * l_discount`` (Q6) and an integer product, then summed, gives
        DuckDB's sums in value, type and scale, interpreted and compiled."""
        # DuckDB's sums: a DECIMAL with scale 4 and an integer:
        expected: list[tuple[Any, ...]] = self.connection.execute(
            "SELECT sum(l_extendedprice * l_discount), sum(l_quantity * 2) FROM lineitem"
        ).fetchall()

        def make_plan(folder: str) -> Collect:
            """The plan sum(revenue), sum(double_quantity) over map(revenue, double_quantity)(lineitem)."""
            scan: Scan = Scan(os.path.join(folder, "lineitem.pkl"))
            computed: Map = Map(
                scan,
                {
                    "revenue": Mul(Column("l_extendedprice"), Column("l_discount")),
                    "double_quantity": Mul(Column("l_quantity"), 2),
                },
            )
            return Collect(
                GroupBy(
                    computed,
                    [],
                    [
                        Aggregate("sum", "revenue", "revenue"),
                        Aggregate("sum", "double_quantity", "double_quantity"),
                    ],
                )
            )

        # each mode gives DuckDB's sums:
        for mode, rows in self._run_both(make_plan, self.rows):
            with self.subTest(mode=mode):
                self.assertSameRows(rows, expected)

    def test_map_then_collect_keeps_the_input_columns_and_appends_the_new_one(
        self,
    ) -> None:
        """A map keeps all columns of the input and appends the new column, as ``SELECT *, expr AS revenue``."""
        # DuckDB's rows, with the new column after the columns of the table:
        expected: list[tuple[Any, ...]] = self.connection.execute(
            "SELECT *, l_extendedprice * (1 - l_discount) AS revenue FROM lineitem ORDER BY rowid"
        ).fetchall()

        def make_plan(folder: str) -> Collect:
            """The plan map(revenue)(lineitem)."""
            scan: Scan = Scan(os.path.join(folder, "lineitem.pkl"))
            return Collect(Map(scan, {"revenue": _DISC_PRICE}))

        # each mode gives DuckDB's rows, column by column:
        for mode, rows in self._run_both(make_plan, self.rows):
            with self.subTest(mode=mode):
                self.assertSameRows(rows, expected)

    def test_a_map_above_a_map_computes_a_column_from_a_computed_one(self) -> None:
        """Q1's ``charge`` is computed from ``disc_price`` by a second map above the one that computes it."""
        # DuckDB's rows with both columns:
        expected: list[tuple[Any, ...]] = self.connection.execute(
            "SELECT *, l_extendedprice * (1 - l_discount) AS disc_price, "
            "l_extendedprice * (1 - l_discount) * (1 + l_tax) AS charge FROM lineitem ORDER BY rowid"
        ).fetchall()

        def make_plan(folder: str) -> Collect:
            """The plan map(charge)(map(disc_price)(lineitem))."""
            scan: Scan = Scan(os.path.join(folder, "lineitem.pkl"))
            disc_price: Map = Map(scan, {"disc_price": _DISC_PRICE})
            charge: Map = Map(
                disc_price,
                {"charge": Mul(Column("disc_price"), Add(1, Column("l_tax")))},
            )
            return Collect(charge)

        # each mode gives DuckDB's rows:
        for mode, rows in self._run_both(make_plan, self.rows):
            with self.subTest(mode=mode):
                self.assertSameRows(rows, expected)

    def test_an_entry_cannot_use_a_sibling(self) -> None:
        """An entry that uses the column of another entry of the same map fails like a missing column, in both
        modes."""

        def make_plan(folder: str) -> Collect:
            """The plan map(one = 1, two = one + 1)(lineitem)."""
            scan: Scan = Scan(os.path.join(folder, "lineitem.pkl"))
            return Collect(
                Map(scan, {"one": Constant(1), "two": Add(Column("one"), 1)})
            )

        # each mode raises a KeyError that names the missing column:
        for mode, message in self._errors_of_both(make_plan, self.rows, KeyError):
            with self.subTest(mode=mode):
                self.assertEqual(message, "'one'")

    def test_a_new_column_with_the_name_of_an_input_column_is_a_value_error(
        self,
    ) -> None:
        """A new column named like a column of the input is a ValueError that names the column, in both modes,
        even if its expression uses a missing column: the names are checked before any expression is evaluated.
        """
        # the entries of the map and the input column they clash with:
        cases: list[tuple[dict[str, Value], str]] = [
            ({"l_tax": Mul(Column("l_tax"), 2)}, "l_tax"),
            ({"revenue": _DISC_PRICE, "l_discount": Column("missing")}, "l_discount"),
        ]

        def plan_of(entries: dict[str, Value]) -> Callable[[str], Collect]:
            """Gives a function that builds the plan map(entries)(lineitem) over the files of a folder."""

            def make_plan(folder: str) -> Collect:
                """The plan map(entries)(lineitem)."""
                scan: Scan = Scan(os.path.join(folder, "lineitem.pkl"))
                return Collect(Map(scan, entries))

            return make_plan

        for entries, clash in cases:
            # each mode raises a ValueError that names the existing column:
            for mode, message in self._errors_of_both(
                plan_of(entries), self.rows, ValueError
            ):
                with self.subTest(entries=list(entries), mode=mode):
                    self.assertIn(clash, message)
                    self.assertNotIn("revenue", message)

    def test_a_clash_on_an_empty_input_raises_nothing(self) -> None:
        """The names are checked per tuple, so a clashing map over an empty input gives no rows in both modes."""

        def make_plan(folder: str) -> Collect:
            """The plan map(l_tax = 1)(lineitem)."""
            scan: Scan = Scan(os.path.join(folder, "lineitem.pkl"))
            return Collect(Map(scan, {"l_tax": Constant(1)}))

        # each mode gives no rows:
        for mode, rows in self._run_both(make_plan, []):
            with self.subTest(mode=mode):
                self.assertListEqual(rows, [])

    def test_the_input_tuples_are_not_changed(self) -> None:
        """A map over a ``Relation`` leaves the caller's data unchanged, so a second run gives the same rows."""
        data: list[dict[str, Any]] = [dict(row) for row in self.rows]
        before: list[dict[str, Any]] = copy.deepcopy(data)
        plan: Collect = Collect(
            Map(Relation("lineitem", data), {"revenue": _DISC_PRICE})
        )

        # the first run adds the column to its output only:
        first: list[tuple[Any, ...]] = list(interpret(plan))
        self.assertEqual(len(first[0]), len(before[0]) + 1)
        self.assertListEqual(data, before)

        # a second run of the same plan finds no clash and gives the same rows:
        self.assertListEqual(interpret(plan), first)

    def test_imports_of_a_map_alone_are_in_the_generated_code(self) -> None:
        """The generated code of a plan whose only Decimal constant and arithmetic are in a map imports both;
        ``run_code`` runs it with ``exec(code, {}, loc)``, which binds no names beforehand.
        """
        rebate: Value = Mul(Column("l_extendedprice"), Constant(Decimal("0.10")))

        def make_plan(folder: str) -> Collect:
            """The plan map(rebate, fee)(lineitem), with no filter."""
            scan: Scan = Scan(os.path.join(folder, "lineitem.pkl"))
            return Collect(
                Map(scan, {"rebate": rebate, "fee": Constant(Decimal("1.50"))})
            )

        # the code imports Decimal and the module arithmetic:
        code: str = make_plan("unused").compile()
        self.assertIn("from decimal import Decimal\n", code)
        self.assertIn("from system.query_processing import arithmetic\n", code)

        # each mode gives DuckDB's typed values:
        expected: list[tuple[Any, ...]] = self.connection.execute(
            "SELECT *, l_extendedprice * 0.10 AS rebate, 1.50 AS fee FROM lineitem ORDER BY rowid"
        ).fetchall()
        for mode, rows in self._run_both(make_plan, self.rows):
            with self.subTest(mode=mode):
                self.assertSameRows(rows, expected)

    def test_construction_refuses_bad_computations(self) -> None:
        """A map needs a non-empty dict from exact, non-empty str names to values."""

        class Name(str):
            """A subclass of str, which could change ``repr``."""

        class Lying(dict):
            """A dict whose ``items`` shows no entry, while a copy of it has all its entries."""

            def items(self) -> Any:
                """No entries, so a check that loops over ``items`` finds nothing wrong."""
                return {}.items()

        cases: list[tuple[Any, type[Exception], str]] = [
            ({}, ValueError, "at least one"),
            ([("revenue", _DISC_PRICE)], TypeError, "not list"),
            ({1: _DISC_PRICE}, TypeError, "not int"),
            ({"": _DISC_PRICE}, ValueError, "empty"),
            ({Name("revenue"): _DISC_PRICE}, TypeError, "not Name"),
            ({"cheap": Lt(Column("l_extendedprice"), 10)}, TypeError, "not Lt"),
            ({"one": 1}, TypeError, "Constant(1)"),
            (Lying({"one": 1}), TypeError, "Constant(1)"),
        ]
        for computations, error, message in cases:
            with self.subTest(computations=computations):
                with self.assertRaises(error) as context:
                    Map(Scan("lineitem.pkl"), computations)
                self.assertIn(message, str(context.exception))

    def test_a_qualified_name_works_in_both_modes(self) -> None:
        """A new column may have a qualified name such as ``l.revenue``, as the query graph uses them."""

        def make_plan(folder: str) -> Collect:
            """The plan map(l.revenue)(lineitem)."""
            scan: Scan = Scan(os.path.join(folder, "lineitem.pkl"))
            return Collect(Map(scan, {"l.revenue": _DISC_PRICE}))

        # each mode appends the column with DuckDB's values:
        expected: list[tuple[Any, ...]] = self.connection.execute(
            "SELECT *, l_extendedprice * (1 - l_discount) AS revenue FROM lineitem ORDER BY rowid"
        ).fetchall()
        for mode, rows in self._run_both(make_plan, self.rows):
            with self.subTest(mode=mode):
                self.assertSameRows(rows, expected)

    def test_changing_the_callers_dict_later_does_not_change_the_map(self) -> None:
        """The map copies its dict, so an entry added to the caller's dict afterwards is not computed."""
        computations: dict[str, Value] = {"revenue": _DISC_PRICE}
        plan_maps: list[Map] = []

        def make_plan(folder: str) -> Collect:
            """The plan map(revenue)(lineitem), built before the caller's dict changes."""
            computed: Map = Map(
                Scan(os.path.join(folder, "lineitem.pkl")), computations
            )
            plan_maps.append(computed)
            return Collect(computed)

        # build both plans, then change the caller's dict:
        with tempfile.TemporaryDirectory() as folder:
            store_relations({"lineitem": self.rows}, folder)
            interpreted_plan: Collect = make_plan(folder)
            compiled_plan: Collect = make_plan(folder)
            computations["extra"] = Constant(1)
            results: list[tuple[str, list[tuple[Any, ...]]]] = [
                ("interpreted", interpret(interpreted_plan)),
                ("compiled", run_code(compiled_plan.compile())),
            ]

        # each mode computes only revenue, one column after the columns of the table:
        for mode, rows in results:
            with self.subTest(mode=mode):
                self.assertEqual(len(rows), len(self.rows))
                for row, input_row in zip(rows, self.rows):
                    self.assertEqual(len(row), len(input_row) + 1)
                    self.assertTupleEqual(row[:-1], tuple(input_row.values()))

        # both maps kept their own copy of the dict:
        for plan_map in plan_maps:
            self.assertListEqual(list(plan_map.computations), ["revenue"])

    def test_dump_of_a_map_with_two_entries(self) -> None:
        """``dump`` prints the computations in SQL, in one backtick span, separated by commas."""
        plan: Collect = Collect(
            Map(
                Scan("lineitem.pkl"),
                {
                    "disc_price": _DISC_PRICE,
                    "tax": Mul(Column("l_extendedprice"), Column("l_tax")),
                },
            )
        )

        # capture what dump prints:
        output: io.StringIO = io.StringIO()
        with contextlib.redirect_stdout(output):
            plan.dump()
        self.assertListEqual(
            output.getvalue().splitlines(),
            [
                "Collect",
                "  Map computing `disc_price = l_extendedprice * (1 - l_discount), "
                "tax = l_extendedprice * l_tax`",
                "    Scan(lineitem.pkl)",
            ],
        )

    def test_compiling_a_map_above_a_join_twice_gives_the_same_code(self) -> None:
        """A map above a hash join compiles to the same code each time, and the code gives the interpreter's
        rows."""
        orders: list[dict[str, Any]] = [{"o_key": 3, "o_priority": "1-URGENT"}]

        def make_plan(folder: str) -> Collect:
            """The plan map(revenue)(orders join lineitem on o_key = l_quantity)."""
            join: SHJ = SHJ(
                Scan(os.path.join(folder, "orders.pkl")),
                Scan(os.path.join(folder, "lineitem.pkl")),
                "o_key",
                "l_quantity",
            )
            return Collect(Map(join, {"revenue": _DISC_PRICE}))

        # compile one plan object twice and a fresh plan once:
        plan: Collect = make_plan("data")
        first: str = plan.compile()
        self.assertEqual(plan.compile(), first)
        self.assertEqual(make_plan("data").compile(), first)

        # the code gives the interpreter's row: the joined tuple with the revenue:
        with tempfile.TemporaryDirectory() as folder:
            store_relations({"orders": orders, "lineitem": self.rows}, folder)
            interpreted: list[tuple[Any, ...]] = interpret(make_plan(folder))
            compiled: list[tuple[Any, ...]] = run_code(make_plan(folder).compile())
        expected: list[tuple[Any, ...]] = [
            (*self.rows[0].values(), *orders[0].values(), Decimal("95.0000"))
        ]
        self.assertSameRows(interpreted, expected)
        self.assertSameRows(compiled, expected)

    def test_names_with_quotes_and_a_backslash(self) -> None:
        """Names with quotes and a backslash compile; a clash on such a name is named in the message."""
        name: str = 'it\'s "odd" \\'

        def make_plan(folder: str) -> Collect:
            """The plan map(<name> = l_quantity + 1)(lineitem)."""
            scan: Scan = Scan(os.path.join(folder, "lineitem.pkl"))
            return Collect(Map(scan, {name: Add(Column("l_quantity"), 1)}))

        # each mode appends the column:
        expected: list[tuple[Any, ...]] = [
            (*row.values(), row["l_quantity"] + 1) for row in self.rows
        ]
        for mode, rows in self._run_both(make_plan, self.rows):
            with self.subTest(mode=mode):
                self.assertSameRows(rows, expected)

        # an input column with that name is a clash in each mode, and the message names it:
        clashing: list[dict[str, Any]] = [dict(row, **{name: 0}) for row in self.rows]
        for mode, message in self._errors_of_both(make_plan, clashing, ValueError):
            with self.subTest(mode=mode):
                self.assertTrue(message.endswith(name))

    def test_column_neg_and_div_give_duckdbs_typed_values(self) -> None:
        """A column under a new name, a negation and a division give DuckDB's values, in both modes; the negation
        of ``0.00`` is ``0.00``, not ``-0.00``."""
        # DuckDB's rows: the copy keeps the type, the negation the scale, the division gives a DOUBLE:
        expected: list[tuple[Any, ...]] = self.connection.execute(
            "SELECT *, l_extendedprice AS price, -l_discount AS minus_discount, "
            "l_extendedprice / l_quantity AS unit_price FROM lineitem ORDER BY rowid"
        ).fetchall()

        def make_plan(folder: str) -> Collect:
            """The plan map(price, minus_discount, unit_price)(lineitem)."""
            scan: Scan = Scan(os.path.join(folder, "lineitem.pkl"))
            return Collect(
                Map(
                    scan,
                    {
                        "price": Column("l_extendedprice"),
                        "minus_discount": Neg(Column("l_discount")),
                        "unit_price": Div(
                            Column("l_extendedprice"), Column("l_quantity")
                        ),
                    },
                )
            )

        # each mode gives DuckDB's rows:
        for mode, rows in self._run_both(make_plan, self.rows):
            with self.subTest(mode=mode):
                self.assertSameRows(rows, expected)

    def test_a_division_by_zero_gives_duckdbs_infinity_and_nan(self) -> None:
        """A division by a zero discount, which only the third tuple has, gives DuckDB's DOUBLE in both modes:
        ``inf`` for a price, NaN for ``0 / 0``."""
        # DuckDB's rows: ratio is inf for the zero discount, nan is NaN there:
        expected: list[tuple[Any, ...]] = self.connection.execute(
            "SELECT *, l_extendedprice / l_discount AS ratio, (l_discount - l_discount) / l_discount AS nan "
            "FROM lineitem ORDER BY rowid"
        ).fetchall()
        self.assertEqual(expected[2][-2], math.inf)

        def make_plan(folder: str) -> Collect:
            """The plan map(ratio = l_extendedprice / l_discount, nan = (l_discount - l_discount) / l_discount)."""
            scan: Scan = Scan(os.path.join(folder, "lineitem.pkl"))
            zero: Sub = Sub(Column("l_discount"), Column("l_discount"))
            return Collect(
                Map(
                    scan,
                    {
                        "ratio": Div(Column("l_extendedprice"), Column("l_discount")),
                        "nan": Div(zero, Column("l_discount")),
                    },
                )
            )

        # each mode gives DuckDB's rows:
        for mode, rows in self._run_both(make_plan, self.rows):
            with self.subTest(mode=mode):
                self.assertSameRows(rows, expected)

    def test_a_date_constant_imports_datetime(self) -> None:
        """A map whose only date constant is in its expression imports ``datetime`` and gives the date in both
        modes."""
        cutoff: date = date(1994, 1, 1)

        def make_plan(folder: str) -> Collect:
            """The plan map(cutoff = DATE '1994-01-01')(lineitem)."""
            scan: Scan = Scan(os.path.join(folder, "lineitem.pkl"))
            return Collect(Map(scan, {"cutoff": Constant(cutoff)}))

        # the code imports datetime:
        self.assertIn("import datetime\n", make_plan("unused").compile())

        # each mode appends the date:
        expected: list[tuple[Any, ...]] = [(*row.values(), cutoff) for row in self.rows]
        for mode, rows in self._run_both(make_plan, self.rows):
            with self.subTest(mode=mode):
                self.assertSameRows(rows, expected)

    def test_a_filter_over_a_map_gives_duckdbs_rows_and_imports_once(self) -> None:
        """A filter on the computed column gives DuckDB's rows; the filter and the map both need ``Decimal`` and
        the module arithmetic, and the code imports each once."""
        # DuckDB's rows with a revenue above 50:
        expected: list[tuple[Any, ...]] = self.connection.execute(
            "SELECT *, l_extendedprice * (1 - l_discount) AS revenue FROM lineitem "
            "WHERE l_extendedprice * (1 - l_discount) > 50.00 ORDER BY rowid"
        ).fetchall()

        def make_plan(folder: str) -> Collect:
            """The plan filter(revenue > 50.00 * 1)(map(revenue)(lineitem))."""
            scan: Scan = Scan(os.path.join(folder, "lineitem.pkl"))
            computed: Map = Map(
                scan,
                {"revenue": _DISC_PRICE, "fee": Constant(Decimal("1.50"))},
            )
            return Collect(
                Filter(computed, Gt(Column("revenue"), Mul(Decimal("50.00"), 1)))
            )

        # each import line appears once:
        code: str = make_plan("unused").compile()
        self.assertEqual(code.count("from decimal import Decimal\n"), 1)
        self.assertEqual(
            code.count("from system.query_processing import arithmetic\n"), 1
        )

        # each mode gives DuckDB's rows, with the fee after the revenue:
        expected = [(*row, Decimal("1.50")) for row in expected]
        for mode, rows in self._run_both(make_plan, self.rows):
            with self.subTest(mode=mode):
                self.assertSameRows(rows, expected)

    def test_a_filter_keeps_a_nan_that_a_map_computed_as_duckdb(self) -> None:
        """A filter ``ratio > 2`` over a map that computes ``ratio = num / den`` keeps the rows whose ratio is NaN,
        e.g. ``0.0 / 0.0``, in both modes, as DuckDB orders NaN above every other number.
        """
        lefts, _ = self._ratio_tables()

        # DuckDB keeps the rows 1 (0 / 0) and 3 (nan / 1) with NaN and 2 with inf, but not 4 with 1.5 and 5 with 2.0:
        expected: list[tuple[Any, ...]] = self.connection.execute(
            "SELECT *, l_num / l_den AS ratio FROM lefts WHERE l_num / l_den > 2 ORDER BY rowid"
        ).fetchall()
        self.assertEqual([row[0] for row in expected], [1, 2, 3])
        self.assertEqual((lefts[0]["l_num"], lefts[0]["l_den"]), (0.0, 0.0))

        def make_plan(folder: str) -> Collect:
            """The plan filter(ratio > 2)(map(ratio = l_num / l_den)(lefts))."""
            scan: Scan = Scan(os.path.join(folder, "lefts.pkl"))
            computed: Map = Map(scan, {"ratio": Div(Column("l_num"), Column("l_den"))})
            return Collect(Filter(computed, Gt(Column("ratio"), 2)))

        # each mode gives DuckDB's rows:
        for mode, rows in self.run_both(make_plan, {"lefts": lefts}):
            with self.subTest(mode=mode):
                self.assertSameRows(rows, expected)

    def test_project_and_sort_over_a_map_give_duckdbs_rows(self) -> None:
        """A projection to the computed column and a sort by it give DuckDB's rows, in both modes."""
        cases: list[tuple[str, Callable[[Operator], Operator]]] = [
            (
                "SELECT l_extendedprice * (1 - l_discount) AS revenue FROM lineitem ORDER BY rowid",
                lambda computed: Project(computed, ["revenue"]),
            ),
            (
                "SELECT *, l_extendedprice * (1 - l_discount) AS revenue FROM lineitem ORDER BY revenue DESC",
                lambda computed: Sort(computed, [SortKey("revenue", descending=True)]),
            ),
        ]
        for sql, above in cases:
            expected: list[tuple[Any, ...]] = self.connection.execute(sql).fetchall()

            def make_plan(
                folder: str, above: Callable[[Operator], Operator] = above
            ) -> Collect:
                """The plan above(map(revenue)(lineitem))."""
                scan: Scan = Scan(os.path.join(folder, "lineitem.pkl"))
                return Collect(above(Map(scan, {"revenue": _DISC_PRICE})))

            # each mode gives DuckDB's rows:
            for mode, rows in self._run_both(make_plan, self.rows):
                with self.subTest(sql=sql, mode=mode):
                    self.assertSameRows(rows, expected)

    def test_a_map_over_a_group_by_computes_from_the_aggregates(self) -> None:
        """A map above a grouping computes a column from a sum, as DuckDB does, in both modes."""
        # DuckDB's sum and the sum times 2:
        expected: list[tuple[Any, ...]] = self.connection.execute(
            "SELECT sum(l_quantity) AS total, sum(l_quantity) * 2 AS twice FROM lineitem"
        ).fetchall()

        def make_plan(folder: str) -> Collect:
            """The plan map(twice = total * 2)(group by () sum(l_quantity) AS total (lineitem))."""
            scan: Scan = Scan(os.path.join(folder, "lineitem.pkl"))
            grouped: GroupBy = GroupBy(
                scan, [], [Aggregate("sum", "l_quantity", "total")]
            )
            return Collect(Map(grouped, {"twice": Mul(Column("total"), 2)}))

        # each mode gives DuckDB's row:
        for mode, rows in self._run_both(make_plan, self.rows):
            with self.subTest(mode=mode):
                self.assertSameRows(rows, expected)

    def _join_cases(
        self, orders: list[dict[str, Any]], semi: bool
    ) -> list[
        tuple[str, Callable[[Operator, Operator], Operator], list[tuple[Any, ...]]]
    ]:
        """The joins of ``map(revenue)(lineitem)`` with ``orders`` on ``l_quantity = o_key``, the map on either side.

        :param orders: The rows of ``orders``; the first one has ``o_key`` 3, which only lineitem's first row has.
        :param semi: Whether to give semi-joins instead of hash joins.
        :return: A name, a function that joins the map and the scan of orders, and the expected rows, per case.
        """
        mapped: tuple[Any, ...] = (*self.rows[0].values(), Decimal("95.0000"))
        if semi:
            return [
                (
                    "map on the probe side",
                    lambda items, order: SemiJ(items, order, "l_quantity", "o_key"),
                    [mapped],
                ),
                (
                    "map on the build side",
                    lambda items, order: SemiJ(order, items, "o_key", "l_quantity"),
                    [tuple(orders[0].values())],
                ),
            ]
        return [
            (
                "map on the build side",
                lambda items, order: SHJ(items, order, "l_quantity", "o_key"),
                [(*orders[0].values(), *mapped)],
            ),
            (
                "map on the probe side",
                lambda items, order: SHJ(order, items, "o_key", "l_quantity"),
                [(*mapped, *orders[0].values())],
            ),
        ]

    @staticmethod
    def _join_plan(
        folder: str, join: Callable[[Operator, Operator], Operator]
    ) -> Collect:
        """The plan join(map(revenue)(lineitem), orders).

        :param folder: The folder with ``lineitem.pkl`` and ``orders.pkl``.
        :param join: Joins the map and the scan of orders.
        :return: The plan, with ``Collect`` at its root.
        """
        items: Map = Map(
            Scan(os.path.join(folder, "lineitem.pkl")), {"revenue": _DISC_PRICE}
        )
        return Collect(join(items, Scan(os.path.join(folder, "orders.pkl"))))

    def test_a_map_below_either_side_of_a_hash_join(self) -> None:
        """A map on the build or the probe side of a hash join gives the joined rows in both modes, and the code
        imports the module arithmetic, which only the map below the join needs."""
        orders: list[dict[str, Any]] = [{"o_key": 3, "o_priority": "1-URGENT"}]
        for name, join, expected in self._join_cases(orders, semi=False):

            def make_plan(
                folder: str, join: Callable[[Operator, Operator], Operator] = join
            ) -> Collect:
                """The plan join(map(revenue)(lineitem), orders)."""
                return self._join_plan(folder, join)

            # the code imports the module arithmetic:
            with self.subTest(name):
                self.assertIn(
                    "from system.query_processing import arithmetic\n",
                    make_plan("unused").compile(),
                )

            # each mode gives the joined rows:
            for mode, rows in self._run_both(make_plan, self.rows, orders):
                with self.subTest(name, mode=mode):
                    self.assertSameRows(rows, expected)

    def test_a_map_below_either_side_of_a_semi_join(self) -> None:
        """A map on the probe or the build side of a semi-join gives the matching rows in both modes, and the imports
        of the plan include the map's.
        """
        orders: list[dict[str, Any]] = [{"o_key": 3, "o_priority": "1-URGENT"}]
        for name, join, expected in self._join_cases(orders, semi=True):

            def make_plan(
                folder: str, join: Callable[[Operator, Operator], Operator] = join
            ) -> Collect:
                """The plan semi-join(map(revenue)(lineitem), orders) or its mirror image."""
                return self._join_plan(folder, join)

            # the imports reach the map below the join:
            with self.subTest(name):
                self.assertIn(
                    "from system.query_processing import arithmetic",
                    _imports_of(make_plan("unused")),
                )

            # each mode gives the matching rows:
            for mode, rows in self._run_both(make_plan, self.rows, orders):
                with self.subTest(name, mode=mode):
                    self.assertSameRows(rows, expected)

    def test_print_over_a_map(self) -> None:
        """``Print`` over a map compiles to code that imports the module arithmetic, which the map needs, and that
        prints what the interpreter prints, one line per row."""
        with tempfile.TemporaryDirectory() as folder:
            store_relations({"lineitem": self.rows}, folder)
            path: str = os.path.join(folder, "lineitem.pkl")

            # the compiled code imports the module arithmetic:
            code: str = Print(Map(Scan(path), {"revenue": _DISC_PRICE})).compile()
            self.assertIn("from system.query_processing import arithmetic\n", code)

            # the interpreter prints one line per row:
            interpreted: io.StringIO = io.StringIO()
            sink: Print = Print(Map(Scan(path), {"revenue": _DISC_PRICE}))
            with contextlib.redirect_stdout(interpreted):
                sink.interpret_open()
                sink.interpret_close()
            self.assertEqual(len(interpreted.getvalue().splitlines()), len(self.rows))

            # run the compiled code and capture what it prints, the same as the interpreter:
            compiled: io.StringIO = io.StringIO()
            with contextlib.redirect_stdout(compiled):
                exec(code, {}, {})  # pylint: disable=exec-used
            self.assertEqual(compiled.getvalue(), interpreted.getvalue())

    def test_count_over_a_map(self) -> None:
        """``Count`` over a map counts every row in both modes; a clash below ``Count`` raises in both modes."""
        with tempfile.TemporaryDirectory() as folder:
            store_relations({"lineitem": self.rows}, folder)
            path: str = os.path.join(folder, "lineitem.pkl")

            # the interpreter counts every row, so the map ran on each:
            counter: Count = Count(Map(Scan(path), {"revenue": _DISC_PRICE}))
            counter.interpret_open()
            counter.interpret_close()
            self.assertEqual(counter.num_tuples, len(self.rows))

            # run the compiled code, which counts every row as well:
            loc: dict[str, Any] = {}
            exec(counter.compile(), {}, loc)  # pylint: disable=exec-used
            self.assertEqual(loc["num_tuples"], len(self.rows))

            # a clash below Count raises in the interpreter and in the compiled code:
            clashing: Count = Count(Map(Scan(path), {"l_tax": Constant(1)}))
            with self.assertRaises(ValueError):
                clashing.interpret_open()
            with self.assertRaises(ValueError):
                exec(clashing.compile(), {}, {})  # pylint: disable=exec-used

    def test_a_hash_join_on_a_column_a_map_computed(self) -> None:
        """A hash join on a column that a map below it computed gives DuckDB's rows in both modes, the map on the
        build or on the probe side."""
        # orders whose keys match twice the quantity of lineitem's first two rows, and one key that matches none:
        self.connection.execute(
            "CREATE TABLE orders (o_key INTEGER, o_priority VARCHAR)"
        )
        self.connection.execute(
            "INSERT INTO orders VALUES (14, '2-HIGH'), (6, '1-URGENT'), (5, '3-MEDIUM')"
        )
        orders: list[dict[str, Any]] = query_dicts(
            self.connection, "SELECT * FROM orders ORDER BY rowid"
        )

        # per case: the join of the map and the scan of orders, and DuckDB's rows with the probe side's columns
        # first, in the order of the probe side:
        cases: list[tuple[str, Callable[[Operator, Operator], Operator], str]] = [
            (
                "map on the build side",
                lambda items, order: SHJ(items, order, "twice", "o_key"),
                "SELECT o.*, l.*, l.l_quantity * 2 AS twice FROM orders o JOIN lineitem l "
                "ON l.l_quantity * 2 = o.o_key ORDER BY o.rowid",
            ),
            (
                "map on the probe side",
                lambda items, order: SHJ(order, items, "o_key", "twice"),
                "SELECT l.*, l.l_quantity * 2 AS twice, o.* FROM lineitem l JOIN orders o "
                "ON l.l_quantity * 2 = o.o_key ORDER BY l.rowid",
            ),
        ]
        for name, join, sql in cases:
            expected: list[tuple[Any, ...]] = self.connection.execute(sql).fetchall()

            def make_plan(
                folder: str, join: Callable[[Operator, Operator], Operator] = join
            ) -> Collect:
                """The plan join(map(twice = l_quantity * 2)(lineitem), orders) on twice = o_key."""
                items: Map = Map(
                    Scan(os.path.join(folder, "lineitem.pkl")),
                    {"twice": Mul(Column("l_quantity"), 2)},
                )
                return Collect(join(items, Scan(os.path.join(folder, "orders.pkl"))))

            # each mode gives DuckDB's two joined rows:
            self.assertEqual(len(expected), 2)
            for mode, rows in self._run_both(make_plan, self.rows, orders):
                with self.subTest(name, mode=mode):
                    self.assertSameRows(rows, expected)

    def _ratio_tables(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Creates the tables ``lefts`` and ``rights`` of DOUBLEs in DuckDB and reads their rows back as dicts.

        The ratio ``num / den`` of the rows is NaN for ``0 / 0``, ``nan / 1``, ``nan / 2`` and ``inf / inf``, so the
        NaNs a map computes are both the one ``math.nan`` and NaN objects of their own; the other ratios are
        ``inf``, ``1.5`` and ``2.0``.

        :return: The rows of ``lefts`` and of ``rights``, in insertion order.
        """
        self.connection.execute(
            "CREATE TABLE lefts (l_id INTEGER, l_num DOUBLE, l_den DOUBLE, l_tag INTEGER)"
        )
        self.connection.execute(
            "INSERT INTO lefts VALUES (1, 0, 0, 1), (2, 1, 0, 1), (3, 'nan', 1, 2), (4, 3, 2, 1), (5, 2, 1, 1)"
        )
        self.connection.execute(
            "CREATE TABLE rights (r_id INTEGER, r_num DOUBLE, r_den DOUBLE, r_tag INTEGER)"
        )
        self.connection.execute(
            "INSERT INTO rights VALUES (10, 'nan', 2, 1), (11, 'inf', 'inf', 2), (12, 3, 2, 2), (13, 5, 0, 1)"
        )
        return (
            query_dicts(self.connection, "SELECT * FROM lefts ORDER BY rowid"),
            query_dicts(self.connection, "SELECT * FROM rights ORDER BY rowid"),
        )

    @staticmethod
    def _ratio_join_plan(
        folder: str, join: Callable[[Operator, Operator], Operator]
    ) -> Collect:
        """The plan join(map(l_ratio = l_num / l_den)(lefts), map(r_ratio = r_num / r_den)(rights)).

        :param folder: The folder with ``lefts.pkl`` and ``rights.pkl``.
        :param join: Joins the two maps.
        :return: The plan, with ``Collect`` at its root.
        """
        lefts: Map = Map(
            Scan(os.path.join(folder, "lefts.pkl")),
            {"l_ratio": Div(Column("l_num"), Column("l_den"))},
        )
        rights: Map = Map(
            Scan(os.path.join(folder, "rights.pkl")),
            {"r_ratio": Div(Column("r_num"), Column("r_den"))},
        )
        return Collect(join(lefts, rights))

    def test_a_hash_join_matches_nan_with_nan_as_duckdb(self) -> None:
        """A hash join on ratios that maps on both sides computed matches every NaN with every NaN, as DuckDB
        does, on a key of one column and on a key of two columns, in both modes; Python's dict alone would match
        two NaN objects only if they were the same object."""
        lefts, rights = self._ratio_tables()
        select: str = (
            "SELECT r.*, r.r_num / r.r_den AS r_ratio, l.*, l.l_num / l.l_den AS l_ratio "
            "FROM rights r JOIN lefts l ON r.r_num / r.r_den = l.l_num / l.l_den"
        )
        # per case: the join of the two maps, lefts on the build side, and DuckDB's query:
        cases: list[tuple[str, Callable[[Operator, Operator], Operator], str]] = [
            (
                "one column",
                lambda left, right: SHJ(left, right, "l_ratio", "r_ratio"),
                select,
            ),
            (
                "two columns",
                lambda left, right: SHJ(
                    left, right, ["l_ratio", "l_tag"], ["r_ratio", "r_tag"]
                ),
                select + " AND r.r_tag = l.l_tag",
            ),
        ]
        for name, join, sql in cases:
            expected: list[tuple[Any, ...]] = self.connection.execute(sql).fetchall()

            def make_plan(
                folder: str, join: Callable[[Operator, Operator], Operator] = join
            ) -> Collect:
                """The plan join(map(l_ratio)(lefts), map(r_ratio)(rights))."""
                return self._ratio_join_plan(folder, join)

            # DuckDB joins the two NaNs of each side with each other, on one column also inf and 1.5:
            self.assertEqual(len(expected), 6 if name == "one column" else 3)

            # each mode gives DuckDB's rows:
            for mode, rows in self.run_both(
                make_plan, {"lefts": lefts, "rights": rights}
            ):
                with self.subTest(name, mode=mode):
                    self.assertSameRowsInAnyOrder(rows, expected)

    def test_semi_and_anti_joins_match_nan_with_nan_as_duckdb(self) -> None:
        """A semi-join on ratios that maps on both sides computed keeps a left row with a NaN ratio, and an anti-join
        drops it, as DuckDB's SEMI JOIN and ANTI JOIN do, in both modes."""
        lefts, rights = self._ratio_tables()
        # per case: the join of the two maps, lefts on the probe side, DuckDB's query and the ids of its rows:
        cases: list[
            tuple[str, Callable[[Operator, Operator], Operator], str, list[int]]
        ] = [
            (
                "semi-join",
                lambda left, right: SemiJ(left, right, "l_ratio", "r_ratio"),
                "SEMI",
                # the rows 1 and 3 with NaN, 2 with inf and 4 with 1.5, but not 5 with 2.0:
                [1, 2, 3, 4],
            ),
            (
                "anti-join",
                lambda left, right: AntiJ(left, right, "l_ratio", "r_ratio"),
                "ANTI",
                # only the row 5 with 2.0:
                [5],
            ),
        ]
        for name, join, kind, ids in cases:
            expected: list[tuple[Any, ...]] = self.connection.execute(
                "SELECT l.*, l.l_num / l.l_den AS l_ratio FROM lefts l "
                f"{kind} JOIN rights r ON l.l_num / l.l_den = r.r_num / r.r_den ORDER BY l.rowid"
            ).fetchall()
            self.assertEqual([row[0] for row in expected], ids)

            def make_plan(
                folder: str, join: Callable[[Operator, Operator], Operator] = join
            ) -> Collect:
                """The plan join(map(l_ratio)(lefts), map(r_ratio)(rights))."""
                return self._ratio_join_plan(folder, join)

            # each mode gives DuckDB's rows, in the order of lefts:
            for mode, rows in self.run_both(
                make_plan, {"lefts": lefts, "rights": rights}
            ):
                with self.subTest(name, mode=mode):
                    self.assertSameRows(rows, expected)

    def test_a_map_that_names_a_column_of_a_map_below_is_a_value_error(self) -> None:
        """An outer map that computes a column the inner map already computed raises a ValueError in both modes."""

        def make_plan(folder: str) -> Collect:
            """The plan map(revenue)(map(revenue)(lineitem))."""
            scan: Scan = Scan(os.path.join(folder, "lineitem.pkl"))
            inner: Map = Map(scan, {"revenue": _DISC_PRICE})
            return Collect(Map(inner, {"revenue": Constant(0)}))

        # each mode names the column:
        for mode, message in self._errors_of_both(make_plan, self.rows, ValueError):
            with self.subTest(mode=mode):
                self.assertTrue(message.endswith(": revenue"))

    def test_several_clashes_are_named_sorted_and_the_same_in_both_modes(
        self,
    ) -> None:
        """A map with two clashing columns, declared out of alphabetical order, names both sorted and separated by
        commas; the message is the same in both modes."""

        def make_plan(folder: str) -> Collect:
            """The plan map(l_tax, revenue, l_discount)(lineitem)."""
            scan: Scan = Scan(os.path.join(folder, "lineitem.pkl"))
            return Collect(
                Map(
                    scan,
                    {
                        "l_tax": Constant(0),
                        "revenue": _DISC_PRICE,
                        "l_discount": Constant(0),
                    },
                )
            )

        # both modes give the same message with the sorted names:
        errors: list[tuple[str, str]] = self._errors_of_both(
            make_plan, self.rows, ValueError
        )
        self.assertTrue(errors[0][1].endswith(": l_discount, l_tax"))
        self.assertEqual(errors[0][1], errors[1][1])

    def test_a_clash_on_a_later_tuple_is_found(self) -> None:
        """The names are checked on every tuple: if only the second tuple has the new column, the map raises a
        ValueError in both modes, after it pushed the first tuple."""
        rows: list[dict[str, Any]] = [dict(row) for row in self.rows]
        rows[1]["revenue"] = Decimal("0.00")

        # the interpreter pushed the first tuple before it raised:
        sink: Collect = Collect(
            Map(Relation("lineitem", rows), {"revenue": _DISC_PRICE})
        )
        with self.assertRaises(ValueError):
            sink.interpret_open()
        self.assertEqual(len(sink.result), 1)

        def make_plan(folder: str) -> Collect:
            """The plan map(revenue)(lineitem)."""
            scan: Scan = Scan(os.path.join(folder, "lineitem.pkl"))
            return Collect(Map(scan, {"revenue": _DISC_PRICE}))

        # each mode names the column:
        for mode, message in self._errors_of_both(make_plan, rows, ValueError):
            with self.subTest(mode=mode):
                self.assertTrue(message.endswith(": revenue"))


if __name__ == "__main__":
    unittest.main()
