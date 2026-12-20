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
"""Tests for the test helper ``run_compiled_plan``, which runs plans with table scans compiled."""

import contextlib
import io
import os
import pickle
import tempfile
import unittest
from collections import Counter
from decimal import Decimal
from typing import Any

from system.catalog.schema_checking_store import SchemaCheckingStore
from system.interfaces.query_processing.operators import Operator
from system.query_processing.expressions import Column, Constant, Gt, Mul
from system.query_processing.operators import (
    SHJ,
    Aggregate,
    AntiJ,
    Collect,
    Count,
    Filter,
    GroupBy,
    Limit,
    Map,
    Project,
    Relation,
    Scan,
    SemiJ,
    Sort,
    SortKey,
    TableScan,
)
from system.stores.keys import object_id
from system.tests.query_processing.plan_descriptions import (
    Row,
    interpret,
    run_compiled_plan,
    typed_rows,
)
from system.tests.query_processing.test_table_scan import small_store


def operators_of(root: Operator) -> list[Operator]:
    """All operators of a plan, the root first, then the subtrees of its children from left to right.

    :param root: The root of the plan.
    :return: The operators.
    """
    return [root] + [
        operator for child in root.children or [] for operator in operators_of(child)
    ]


def dump_of(plan: Collect) -> str:
    """The text that :meth:`Collect.dump` prints for a plan.

    :param plan: The plan.
    :return: The printed text.
    """
    output: io.StringIO = io.StringIO()
    with contextlib.redirect_stdout(output):
        plan.dump()
    return output.getvalue()


class RunCompiledPlanTest(unittest.TestCase):
    """``run_compiled_plan`` gives the rows of interpreting a plan whose table scans read a store."""

    store: SchemaCheckingStore
    TA_id: int
    folder: str

    def setUp(self) -> None:
        """Opens a transaction on the small shop store and creates a folder for the pickles."""
        self.store = small_store()
        self.TA_id = self.store.begin_transaction()
        temporary: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = temporary.name

    def scan(self, table: str, relation: str | None = None) -> TableScan:
        """A table scan of the shop store in the open transaction.

        :param table: The name of the table.
        :param relation: The relation name of the scan, or ``None`` for plain column names.
        :return: The scan.
        """
        return TableScan(self.store, "shop", table, self.TA_id, relation=relation)

    def assertSameRows(self, plan: Collect) -> list[Row]:
        """Asserts that the plan gives the same rows, in the same order and with the same types, in both modes.

        :param plan: The plan, with table scans.
        :return: The rows of the compiled run.
        """
        compiled: list[Row] = run_compiled_plan(
            plan, self.store, self.TA_id, self.folder
        )
        self.assertEqual(typed_rows(compiled), typed_rows(interpret(plan)))
        return compiled

    def test_qualified_scans_joined(self) -> None:
        """A join of two scans with relation names keys the rows by the qualified names in the compiled run, too."""
        plan: Collect = Collect(
            Project(
                SHJ(
                    self.scan("customer", "c"),
                    self.scan("orders", "o"),
                    "c.c_id",
                    "o.o_c_id",
                ),
                ["c.c_name", "o.o_total"],
            )
        )

        # both modes give the five orders with the names of their customers:
        rows: list[Row] = self.assertSameRows(plan)
        self.assertEqual(
            Counter(rows),
            Counter(
                [
                    ("Ada", Decimal("9.99")),
                    ("Ada", Decimal("20.00")),
                    ("Cy", Decimal("5.50")),
                    ("Bob", Decimal("1.25")),
                    ("Cy", Decimal("7.00")),
                ]
            ),
        )

    def test_map_sort_limit_and_group_by_over_a_table_scan(self) -> None:
        """Map, Sort, Limit and GroupBy over a table scan compile and give the rows of the interpreter."""
        # a map that doubles each total, filtered, sorted by it descending, cut to the first two rows:
        top: Collect = Collect(
            Project(
                Limit(
                    Sort(
                        Filter(
                            Map(
                                self.scan("orders"),
                                {"double": Mul(Column("o_total"), Constant(2))},
                            ),
                            Gt(Column("double"), Decimal("5")),
                        ),
                        [SortKey("double", descending=True)],
                    ),
                    2,
                ),
                ["o_id", "double"],
            )
        )
        self.assertEqual(
            self.assertSameRows(top),
            [(11, Decimal("40.00")), (10, Decimal("19.98"))],
        )

        # the number of orders and the sum of their totals per customer:
        grouped: Collect = Collect(
            GroupBy(
                self.scan("orders", "o"),
                ["o.o_c_id"],
                [
                    Aggregate("count", None, "n"),
                    Aggregate("sum", "o.o_total", "total"),
                ],
            )
        )
        self.assertEqual(
            Counter(self.assertSameRows(grouped)),
            Counter(
                [
                    (1, 2, Decimal("29.99")),
                    (3, 2, Decimal("12.50")),
                    (2, 1, Decimal("1.25")),
                ]
            ),
        )

    def test_rows_written_in_the_transaction_are_read(self) -> None:
        """The compiled run reads the rows in the given transaction, including its own uncommitted writes."""
        # a new customer, inserted in the open transaction and not committed:
        self.store.insert_object(
            object_id("shop", "customer", (4,)),
            {"c_id": 4, "c_name": "Dee"},
            self.TA_id,
        )
        plan: Collect = Collect(Project(self.scan("customer"), ["c_name"]))

        # both modes see it next to the three committed customers:
        self.assertEqual(
            Counter(self.assertSameRows(plan)),
            Counter([("Ada",), ("Bob",), ("Cy",), ("Dee",)]),
        )

    def test_bounded_scan_keeps_its_bound(self) -> None:
        """A scan over a pickle reads at most ``num_tuples`` rows in the compiled run, too."""
        # a pickle of three rows, of which the scan reads the first two:
        file: str = os.path.join(self.folder, "numbers.pkl")
        with open(file, "wb") as f:
            pickle.dump([{"n": 1}, {"n": 2}, {"n": 3}], f)
        plan: Collect = Collect(Project(Scan(file, 2), ["n"]))

        self.assertEqual(self.assertSameRows(plan), [(1,), (2,)])

    def test_join_over_a_key_of_two_columns(self) -> None:
        """A join over a key of two columns matches the rows on both columns in the compiled run, too."""
        # a self-join of orders on (customer, total): each order matches only itself, while the customer alone would
        # match the two orders of Ada and of Cy with each other, too:
        plan: Collect = Collect(
            Project(
                SHJ(
                    self.scan("orders", "a"),
                    self.scan("orders", "b"),
                    ["a.o_c_id", "a.o_total"],
                    ["b.o_c_id", "b.o_total"],
                ),
                ["a.o_id", "b.o_id"],
            )
        )
        self.assertEqual(
            Counter(self.assertSameRows(plan)),
            Counter([(10, 10), (11, 11), (12, 12), (13, 13), (14, 14)]),
        )

    def test_input_plan_is_not_changed(self) -> None:
        """The plan keeps its operators, their parents and children, and prints the same dump after the run."""
        plan: Collect = Collect(
            Filter(
                SHJ(
                    self.scan("customer", "c"),
                    self.scan("orders", "o"),
                    "c.c_id",
                    "o.o_c_id",
                ),
                Gt(Column("o.o_total"), Decimal("5")),
            )
        )
        # the operators with their parents and children, and the dump, before the run:
        before: list[tuple[Operator, Any, list[Operator]]] = [
            (operator, operator.parent, list(operator.children or []))
            for operator in operators_of(plan)
        ]
        dump: str = dump_of(plan)

        run_compiled_plan(plan, self.store, self.TA_id, self.folder)

        # the same objects, linked the same way, with the same dump:
        after: list[tuple[Operator, Any, list[Operator]]] = [
            (operator, operator.parent, list(operator.children or []))
            for operator in operators_of(plan)
        ]
        self.assertEqual(len(after), len(before))
        for (old, old_parent, old_children), (new, new_parent, new_children) in zip(
            before, after
        ):
            self.assertIs(new, old)
            self.assertIs(new_parent, old_parent)
            self.assertEqual(
                [id(c) for c in new_children], [id(c) for c in old_children]
            )
        self.assertEqual(dump_of(plan), dump)

        # the scans still read the store, so the plan can still be interpreted:
        self.assertEqual(len(interpret(plan)), 4)

    def test_one_file_per_table_scan(self) -> None:
        """A self-join reads two pickles, one per table scan, each keyed by the relation name of its scan."""
        plan: Collect = Collect(
            Project(
                SHJ(
                    self.scan("customer", "a"),
                    self.scan("customer", "b"),
                    "a.c_id",
                    "b.c_id",
                ),
                ["a.c_name", "b.c_name"],
            )
        )
        self.assertEqual(
            Counter(self.assertSameRows(plan)),
            Counter([("Ada", "Ada"), ("Bob", "Bob"), ("Cy", "Cy")]),
        )
        self.assertEqual(sorted(os.listdir(self.folder)), ["scan_1.pkl", "scan_2.pkl"])

    def test_unknown_operator_is_refused(self) -> None:
        """An operator the helper does not know, e.g. a relation in memory or a sink inside the plan, is a TypeError."""
        for plan in (
            Collect(Relation("r", [{"a": 1}])),
            Collect(Count(self.scan("customer"))),
        ):
            with self.subTest(plan=type(plan.children[0]).__name__):
                with self.assertRaisesRegex(TypeError, "does not know the operator"):
                    run_compiled_plan(plan, self.store, self.TA_id, self.folder)

    def test_subclass_of_a_known_operator_is_refused(self) -> None:
        """A subclass of a known operator, which may behave differently, is a TypeError, too."""

        class OwnFilter(Filter):
            """A filter of the test's own, which the helper does not know."""

        plan: Collect = Collect(
            OwnFilter(self.scan("orders"), Gt(Column("o_total"), Decimal("5")))
        )
        with self.assertRaisesRegex(TypeError, "does not know the operator OwnFilter"):
            run_compiled_plan(plan, self.store, self.TA_id, self.folder)

    def test_root_must_be_collect(self) -> None:
        """A plan without a Collect at its root is a TypeError."""
        with self.assertRaisesRegex(TypeError, "Collect at its root"):
            run_compiled_plan(
                Count(self.scan("customer")),  # type: ignore[arg-type]
                self.store,
                self.TA_id,
                self.folder,
            )

    def test_semi_and_anti_joins(self) -> None:
        """A semi-join and an anti-join over table scans compile and give the rows of the interpreter."""
        # the customers with an order of more than 5, and those without:
        for join, names in (
            (SemiJ, [("Ada",), ("Cy",)]),
            (AntiJ, [("Bob",)]),
        ):
            with self.subTest(join=join.__name__):
                plan: Collect = Collect(
                    Project(
                        join(
                            self.scan("customer", "c"),
                            Filter(
                                self.scan("orders", "o"),
                                Gt(Column("o.o_total"), Decimal("5")),
                            ),
                            "c.c_id",
                            "o.o_c_id",
                        ),
                        ["c.c_name"],
                    )
                )
                self.assertEqual(Counter(self.assertSameRows(plan)), Counter(names))

    def test_refused_plan_scans_no_table(self) -> None:
        """A plan that cannot run compiled is refused before any table is scanned, so no pickle is written."""
        for case, plan in (
            (
                "count below a projection",
                Collect(Project(Count(self.scan("customer")), ["count"])),
            ),
            # a table scan left of the unknown operator is not scanned either:
            (
                "count right of a join",
                Collect(
                    SHJ(
                        self.scan("customer"),
                        Count(self.scan("orders")),
                        "c_id",
                        "count",
                    )
                ),
            ),
        ):
            with self.subTest(case=case):
                with self.assertRaisesRegex(
                    TypeError, "does not know the operator Count"
                ):
                    run_compiled_plan(plan, self.store, self.TA_id, self.folder)
                self.assertEqual(os.listdir(self.folder), [])

    def test_outer_refused_operator_is_named(self) -> None:
        """Of two operators that cannot run compiled, one inside the other, the error names the outer one."""
        # a Count above a Collect: the Count is reported:
        outer_count: Collect = Collect(Count(Collect(self.scan("customer"))))
        with self.assertRaisesRegex(TypeError, "does not know the operator Count"):
            run_compiled_plan(outer_count, self.store, self.TA_id, self.folder)

        # a Collect above a Count: the Collect is reported:
        outer_collect: Collect = Collect(Collect(Count(self.scan("customer"))))
        with self.assertRaisesRegex(TypeError, "does not know the operator Collect"):
            run_compiled_plan(outer_collect, self.store, self.TA_id, self.folder)
        self.assertEqual(os.listdir(self.folder), [])


class TypedRowsTest(unittest.TestCase):
    """``typed_rows`` pairs every value with its type, so that rows compare by value, type and a Decimal's scale."""

    def test_values_of_other_types_or_scales_differ(self) -> None:
        """1, 1.0 and True differ, and so do the Decimals 1.5 and 1.50, which Python finds equal."""
        # equal in Python, different once typed:
        self.assertEqual(Decimal("1.5"), Decimal("1.50"))
        self.assertNotEqual(
            typed_rows([(Decimal("1.5"),)]), typed_rows([(Decimal("1.50"),)])
        )
        self.assertNotEqual(typed_rows([(1,)]), typed_rows([(1.0,)]))
        self.assertNotEqual(typed_rows([(1,)]), typed_rows([(True,)]))

        # the same value and scale stays equal, also in a multiset:
        self.assertEqual(
            Counter(typed_rows([(Decimal("1.50"), "a"), (2, None)])),
            Counter(typed_rows([(2, None), (Decimal("1.50"), "a")])),
        )
        self.assertEqual(typed_rows([(Decimal("1.50"),)]), [(("Decimal", "1.50"),)])


if __name__ == "__main__":
    unittest.main()
