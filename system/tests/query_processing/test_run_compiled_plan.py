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
"""Tests for ``run_compiled_plan``, which runs plans compiled, and for the code that a table scan generates."""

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
from system.query_processing.compiled import run_compiled_plan
from system.query_processing.expressions import Column, Constant, Gt, Mul
from system.query_processing.operators import (
    SHJ,
    Aggregate,
    AntiJ,
    Collect,
    Count,
    Filter,
    FullOuterJ,
    GroupBy,
    LeftOuterJ,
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
        """Opens a transaction on the small shop store and creates a folder for the pickle of a file scan."""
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
        compiled: list[Row] = run_compiled_plan(plan, self.store, self.TA_id)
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

        run_compiled_plan(plan, self.store, self.TA_id)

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

    def test_self_join(self) -> None:
        """A self-join of one table under two relation names keys the rows of each scan by its own name."""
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

    def test_root_must_be_collect(self) -> None:
        """A plan without a Collect at its root is a TypeError."""
        with self.assertRaisesRegex(TypeError, "Collect at its root"):
            run_compiled_plan(
                Count(self.scan("customer")),  # type: ignore[arg-type]
                self.store,
                self.TA_id,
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

    def test_limit_over_a_table_scan_and_over_a_join(self) -> None:
        """A limit directly over a table scan and over a join of table scans passes as many rows compiled."""
        for case, child in (
            ("scan", self.scan("orders")),
            (
                "join",
                SHJ(self.scan("customer"), self.scan("orders"), "c_id", "o_c_id"),
            ),
        ):
            with self.subTest(case=case):
                plan: Collect = Collect(Project(Limit(child, 2), ["o_id"]))
                compiled: list[Row] = run_compiled_plan(plan, self.store, self.TA_id)
                # the store returns the rows in one order, so both modes pass the same two rows:
                self.assertEqual(len(compiled), 2)
                self.assertEqual(typed_rows(compiled), typed_rows(interpret(plan)))

    def test_table_without_rows(self) -> None:
        """A scan of a table without rows, or of a table that does not exist, gives no rows compiled either."""
        # delete every customer in the open transaction:
        for c_id in (1, 2, 3):
            self.store.delete_object(object_id("shop", "customer", (c_id,)), self.TA_id)
        for table in ("customer", "missing"):
            with self.subTest(table=table):
                self.assertEqual(
                    self.assertSameRows(Collect(self.scan(table))),
                    [],
                )

    def test_generated_code_of_a_table_scan(self) -> None:
        """A table scan compiles into a loop over ``store.read_objects`` in ``TA_id``, without rows and paths.

        With a relation name, the loop first keys each row by it; on the probe side of a join, the code of the join
        is indented into the loop.
        """
        # a scan without a relation name pushes the stored rows:
        self.assertEqual(
            Collect(self.scan("customer")).compile(),
            "import pickle\n"
            "\n"
            "result = list()\n"
            "for _, tup in store.read_objects(TA_id, prefix='shop/customer/'):\n"
            "    result.append(tuple(tup.values()))",
        )

        # with relation names, each loop rebuilds the row with qualified keys; the probe loop holds the join:
        code: str = Collect(
            SHJ(
                self.scan("customer", "c"),
                self.scan("orders", "o"),
                "c.c_id",
                "o.o_c_id",
            )
        ).compile()
        self.assertEqual(
            code,
            "import pickle\n"
            "from system.query_processing import arithmetic\n"
            "\n"
            "result = list()\n"
            "ht_1 = dict()\n"
            "for _, tup in store.read_objects(TA_id, prefix='shop/customer/'):\n"
            "    tup = {'c.' + name: value for name, value in tup.items()}\n"
            "    ht_1.setdefault(arithmetic.key_value(tup['c.c_id']), list()).append(tup)\n"
            "for _, tup in store.read_objects(TA_id, prefix='shop/orders/'):\n"
            "    tup = {'o.' + name: value for name, value in tup.items()}\n"
            "    probe_1 = tup\n"
            "    for tup2 in ht_1.get(arithmetic.key_value(probe_1['o.o_c_id']), list()):\n"
            "        tup = probe_1 | tup2\n"
            "        result.append(tuple(tup.values()))",
        )
        # no row value and no file reaches the code:
        self.assertNotIn("Ada", code)
        self.assertNotIn("open(", code)

    def test_concurrent_uncommitted_writes_are_not_seen(self) -> None:
        """A compiled run sees the snapshot of its transaction, as the interpreter does.

        ``T1`` is the transaction of the test, ``T2`` a concurrent one:

        ```text
        T1                                  T2
        begin
                                            begin
                                            insert customer 4 Dee
                                            delete customer 2 Bob
        run compiled -> Ada, Bob, Cy
                                            commit
        run compiled -> Ada, Bob, Cy
        commit
        ```
        """
        plan: Collect = Collect(Project(self.scan("customer"), ["c_name"]))
        # T2 inserts one customer and deletes another, and does not commit yet:
        T2: int = self.store.begin_transaction()
        self.store.insert_object(
            object_id("shop", "customer", (4,)), {"c_id": 4, "c_name": "Dee"}, T2
        )
        self.store.delete_object(object_id("shop", "customer", (2,)), T2)

        # T1 sees neither write, compiled as interpreted:
        before: list[Row] = self.assertSameRows(plan)
        self.assertEqual(Counter(before), Counter([("Ada",), ("Bob",), ("Cy",)]))

        # T2 commits; both modes in T1 still give the same rows, those of its snapshot:
        self.store.commit_transaction(T2)
        after: list[Row] = self.assertSameRows(plan)
        self.assertEqual(Counter(after), Counter(before))

        # T1 is still open and commits, and a new transaction sees the writes of T2, compiled, too:
        self.store.commit_transaction(self.TA_id)
        T3: int = self.store.begin_transaction()
        rows: list[Row] = run_compiled_plan(
            Collect(Project(TableScan(self.store, "shop", "customer", T3), ["c_name"])),
            self.store,
            T3,
        )
        self.assertEqual(Counter(rows), Counter([("Ada",), ("Cy",), ("Dee",)]))

    def test_table_scan_of_another_transaction_or_store_is_refused(self) -> None:
        """A table scan that reads another transaction or another store than the compiled run is a ValueError."""
        other_store: SchemaCheckingStore = small_store()
        for case, scan in (
            (
                "transaction",
                TableScan(self.store, "shop", "orders", self.store.begin_transaction()),
            ),
            (
                "store",
                TableScan(
                    other_store, "shop", "orders", other_store.begin_transaction()
                ),
            ),
        ):
            with self.subTest(case=case):
                plan: Collect = Collect(
                    SHJ(self.scan("customer"), scan, "c_id", "o_c_id")
                )
                with self.assertRaisesRegex(
                    ValueError, "table scan of shop.orders reads another store"
                ):
                    run_compiled_plan(plan, self.store, self.TA_id)

    def test_sink_below_the_root_is_refused(self) -> None:
        """A sink inside the plan, e.g. a Count or a Collect below the Collect, is a TypeError that names it."""
        for inner in (Count(self.scan("customer")), Collect(self.scan("customer"))):
            name: str = type(inner).__name__
            with self.subTest(sink=name):
                with self.assertRaisesRegex(TypeError, f"not a {name} below it"):
                    run_compiled_plan(
                        Collect(Project(inner, ["c_id"])), self.store, self.TA_id
                    )

    def test_outer_joins_over_qualified_table_scans(self) -> None:
        """A left and a full outer join over table scans with relation names give the rows of the interpreter."""
        # delete the only order of Bob, so that both joins pad Bob with None:
        self.store.delete_object(object_id("shop", "orders", (13,)), self.TA_id)
        for case, join in (
            (
                "left",
                LeftOuterJ(
                    self.scan("customer", "c"),
                    self.scan("orders", "o"),
                    "c.c_id",
                    "o.o_c_id",
                    ["o.o_id", "o.o_c_id", "o.o_total"],
                ),
            ),
            (
                "full",
                FullOuterJ(
                    self.scan("customer", "c"),
                    self.scan("orders", "o"),
                    "c.c_id",
                    "o.o_c_id",
                    ["c.c_id", "c.c_name"],
                    ["o.o_id", "o.o_c_id", "o.o_total"],
                ),
            ),
        ):
            with self.subTest(join=case):
                plan: Collect = Collect(Project(join, ["c.c_name", "o.o_id"]))
                self.assertIn(("Bob", None), self.assertSameRows(plan))

    def test_operator_that_does_not_compile(self) -> None:
        """An operator without code generation, e.g. a relation in memory, raises NotImplementedError."""
        with self.assertRaises(NotImplementedError):
            run_compiled_plan(
                Collect(Relation("r", [{"a": 1}])), self.store, self.TA_id
            )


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
