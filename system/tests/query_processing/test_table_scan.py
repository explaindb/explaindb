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
#

# Test modules use self-documenting method/class names, so pylint's naming and
# docstring checks are relaxed here.
# pylint: disable=invalid-name,missing-class-docstring,missing-function-docstring
"""Tests for the table scans that read one table of a store: ``TableScan`` and ``VectorizedTableScan``."""

import contextlib
import datetime
import io
import unittest
from decimal import Decimal
from typing import Any

import duckdb

from system.catalog import catalog
from system.catalog.schema import Column, PrimaryKey, TableSchema
from system.catalog.schema_checking_store import SchemaCheckingStore
from system.catalog.types import DATE, INT, VARCHAR, decimal
from system.datasets.tpch import load_tpch
from system.interfaces.query_processing.readable_store import ReadableStore
from system.query_processing.expressions import Column as Col
from system.query_processing.expressions import Eq, Gte, Lt
from system.query_processing.operators import (
    SHJ,
    Collect,
    Count,
    Filter,
    TableScan,
    table_scan_prefix,
)
from system.query_processing.vectorized_operators import (
    PythonBatch,
    VectorizedCollect,
    VectorizedCount,
    VectorizedFilter,
    VectorizedOperator,
    VectorizedSHJ,
    VectorizedTableScan,
)
from system.stores.IndexedMVCC import IndexedTransactionalKeyValueStore
from system.stores.keys import object_id
from system.tests.datasets.test_tpch import (
    generate_tpch_or_skip,
    skip_unless_tpch_loads,
)

#: the customers of the small store, as tuples in the order of the schema's columns:
CUSTOMERS: list[tuple] = [(1, "Ada"), (2, "Bob"), (3, "Cy")]

#: the orders of the small store, as tuples in the order of the schema's columns:
ORDERS: list[tuple] = [
    (10, 1, Decimal("9.99")),
    (11, 1, Decimal("20.00")),
    (12, 3, Decimal("5.50")),
    (13, 2, Decimal("1.25")),
    (14, 3, Decimal("7.00")),
]

#: the schema of shop.customer:
CUSTOMER: TableSchema = TableSchema(
    "shop",
    "customer",
    (Column("c_id", INT), Column("c_name", VARCHAR)),
    PrimaryKey(("c_id",)),
)

#: the schema of shop.orders:
ORDER: TableSchema = TableSchema(
    "shop",
    "orders",
    (Column("o_id", INT), Column("o_c_id", INT), Column("o_total", decimal(15, 2))),
    PrimaryKey(("o_id",)),
)


def small_store() -> SchemaCheckingStore:
    """Returns a schema-checking store with the namespace ``shop`` and its committed tables customer and orders.

    @return: the store
    """
    store: SchemaCheckingStore = SchemaCheckingStore(
        IndexedTransactionalKeyValueStore()
    )
    # create the namespace and both tables with their rows in one transaction:
    TA_id: int = store.begin_transaction()
    catalog.create_namespace(store, "shop", TA_id)
    for schema, rows in ((CUSTOMER, CUSTOMERS), (ORDER, ORDERS)):
        catalog.create_table(store, schema, TA_id)
        names: list[str] = [column.name for column in schema.columns]
        for values in rows:
            store.insert_object(
                object_id("shop", schema.name, (values[0],)),
                dict(zip(names, values)),
                TA_id,
            )
    store.commit_transaction(TA_id)
    return store


def store_with(tables: list[tuple[TableSchema, list[tuple]]]) -> SchemaCheckingStore:
    """Returns a schema-checking store with the given tables and their committed rows, and their namespaces.

    @param tables: pairs (schema, rows), each row a tuple in the order of the schema's columns
    @return: the store
    """
    store: SchemaCheckingStore = SchemaCheckingStore(
        IndexedTransactionalKeyValueStore()
    )
    # create each namespace once, then each table with its rows, all in one transaction:
    TA_id: int = store.begin_transaction()
    for namespace in dict.fromkeys(schema.namespace for schema, _ in tables):
        catalog.create_namespace(store, namespace, TA_id)
    for schema, rows in tables:
        catalog.create_table(store, schema, TA_id)
        names: list[str] = [column.name for column in schema.columns]
        for values in rows:
            row: dict[str, Any] = dict(zip(names, values))
            store.insert_object(
                object_id(
                    schema.namespace, schema.name, schema.primary_key.key_of(row)
                ),
                row,
                TA_id,
            )
    store.commit_transaction(TA_id)
    return store


def scanned(
    store: ReadableStore, namespace: str, table: str, TA_id: int
) -> list[tuple]:
    """Returns the rows that TableScan pushes for a table, collected as tuples.

    @param store: the store
    @param namespace: the namespace of the table
    @param table: the name of the table
    @param TA_id: the id of the open transaction the scan reads in
    @return: the rows, in the order of the scan
    """
    plan: Collect = Collect(TableScan(store, namespace, table, TA_id))
    plan.interpret_open()
    plan.interpret_close()
    return plan.result


class BatchRecorder(VectorizedOperator[PythonBatch]):
    """A sink that keeps every batch pushed to it, to check how a vectorized scan cuts its rows."""

    def __init__(self, child: VectorizedOperator) -> None:
        """Creates the sink over a single child.

        @param child: the operator whose batches are kept
        """
        super().__init__(None, [child])
        self.batches: list[PythonBatch] = []
        child.set_parent(self)

    def interpret_open(self) -> None:
        """Forgets the batches of a former run and opens the child."""
        self.batches = []
        assert self.children is not None
        self.children[0].interpret_open()

    def interpret_next(self, batch: PythonBatch) -> None:
        """Keeps the batch."""
        self.batches.append(batch)

    def interpret_close(self) -> None:
        """Closes the child."""
        assert self.children is not None
        self.children[0].interpret_close()

    def dump(self, indent: int = 0) -> None:
        """Prints the name of the sink and its child."""
        print(self.indent_(indent) + "BatchRecorder")
        assert self.children is not None
        self.children[0].dump(indent + 2)


def recorded_batches(
    store: ReadableStore, namespace: str, table: str, TA_id: int, batch_size: int
) -> list[PythonBatch]:
    """Returns the batches that VectorizedTableScan pushes for a table.

    @param store: the store
    @param namespace: the namespace of the table
    @param table: the name of the table
    @param TA_id: the id of the open transaction the scan reads in
    @param batch_size: the batch size of the scan
    @return: the batches, in the order they were pushed
    """
    recorder: BatchRecorder = BatchRecorder(
        VectorizedTableScan(store, namespace, table, TA_id, batch_size)
    )
    recorder.interpret_open()
    recorder.interpret_close()
    return recorder.batches


class UnreadableStore:
    """A store whose prefix read fails the test, to show that a scan refuses its arguments before reading."""

    def read_objects(self, TA_id: int, *, prefix: str) -> list[tuple[str, object]]:
        """Fails, as no refused scan may read.

        @raise AssertionError: always
        """
        raise AssertionError(f"read_objects({TA_id!r}, prefix={prefix!r}) was called")


def transaction_states(
    store: IndexedTransactionalKeyValueStore,
) -> dict[int, tuple[int | None, frozenset[str]]]:
    """Returns, per transaction of the store, its commit timestamp and its write set.

    @param store: the undecorated store
    @return: a dict from transaction id to (commit timestamp or None, write set)
    """
    return {
        TA_id: (entry.committed_timestamp, frozenset(entry.write_set))
        for TA_id, entry in store.TD.items()
    }


class TableScanTest(unittest.TestCase):
    """A table scan pushes exactly the rows of its table, in the interpreted and in the vectorized model."""

    def setUp(self) -> None:
        """Creates the small store and begins the transaction the scans read in."""
        self.store: SchemaCheckingStore = small_store()
        self.TA_id: int = self.store.begin_transaction()

    def test_table_scan_reads_each_table(self) -> None:
        """TableScan pushes all rows of its table and none of the other table."""
        for table, expected in (("customer", CUSTOMERS), ("orders", ORDERS)):
            with self.subTest(table=table):
                # collect the rows of the table:
                plan: Collect = Collect(
                    TableScan(self.store, "shop", table, self.TA_id)
                )
                plan.interpret_open()
                plan.interpret_close()

                # the rows are those inserted, compared as a multiset since the scan promises no order:
                self.assertCountEqual(plan.result, expected)

    def test_vectorized_table_scan_reads_each_table_in_batches(self) -> None:
        """VectorizedTableScan pushes the same rows as TableScan, for any batch size."""
        for table, expected in (("customer", CUSTOMERS), ("orders", ORDERS)):
            for batch_size in (1, 2, 1024):
                with self.subTest(table=table, batch_size=batch_size):
                    # collect the rows of the table, cut into batches:
                    plan: VectorizedCollect = VectorizedCollect(
                        VectorizedTableScan(
                            self.store, "shop", table, self.TA_id, batch_size
                        )
                    )
                    plan.interpret_open()
                    plan.interpret_close()

                    # the rows are those inserted, as a multiset:
                    self.assertCountEqual(plan.result, expected)

    def test_dump_prints_the_qualified_table_name(self) -> None:
        """dump prints the namespace and the table, and the batch size of the vectorized scan."""
        # dump a plan of each model:
        output: io.StringIO = io.StringIO()
        with contextlib.redirect_stdout(output):
            Count(TableScan(self.store, "shop", "orders", self.TA_id)).dump()
            VectorizedCount(
                VectorizedTableScan(self.store, "shop", "orders", self.TA_id, 16)
            ).dump()

        # each scan names its table under its sink:
        self.assertEqual(
            output.getvalue(),
            "Count\n"
            "  TableScan(shop.orders)\n"
            "VectorizedCount\n"
            "  VectorizedTableScan(shop.orders, batch_size=16)\n",
        )

    def test_plan_with_filter_and_join_gives_the_same_rows_in_both_models(self) -> None:
        """A join of customer with the filtered orders over table scans gives the same rows in both models."""
        # the orders from o_id 12 on, joined with their customers; the columns are those of the probe side (orders)
        # followed by those of the build side (customer):
        expected: list[tuple] = [
            (12, 3, Decimal("5.50"), 3, "Cy"),
            (13, 2, Decimal("1.25"), 2, "Bob"),
            (14, 3, Decimal("7.00"), 3, "Cy"),
        ]

        # the tuple-at-a-time plan, with a predicate of the expressions module:
        plan: Collect = Collect(
            SHJ(
                TableScan(self.store, "shop", "customer", self.TA_id),
                Filter(
                    TableScan(self.store, "shop", "orders", self.TA_id),
                    Gte(Col("o_id"), 12),
                ),
                "c_id",
                "o_c_id",
            )
        )
        plan.interpret_open()
        plan.interpret_close()
        self.assertCountEqual(plan.result, expected)

        # the vectorized plan, with batches of 2 rows so that the filter sees several batches:
        vectorized: VectorizedCollect = VectorizedCollect(
            VectorizedSHJ(
                VectorizedTableScan(self.store, "shop", "customer", self.TA_id, 2),
                VectorizedFilter(
                    VectorizedTableScan(self.store, "shop", "orders", self.TA_id, 2),
                    "o_id",
                    ">=",
                    12,
                ),
                "c_id",
                "o_c_id",
            )
        )
        vectorized.interpret_open()
        vectorized.interpret_close()
        self.assertCountEqual(vectorized.result, expected)

    def test_own_uncommitted_writes_are_seen(self) -> None:
        """Both scans see the inserts, updates and deletes of their own transaction before it commits."""
        # insert a customer, rename one and delete another, all uncommitted:
        self.store.insert_object(
            object_id("shop", "customer", (4,)), {"c_id": 4, "c_name": "Di"}, self.TA_id
        )
        self.store.update_object(
            object_id("shop", "customer", (1,)),
            {"c_id": 1, "c_name": "Ada L."},
            self.TA_id,
        )
        self.store.delete_object(object_id("shop", "customer", (2,)), self.TA_id)

        # both scans read the table as the transaction sees it now:
        expected: list[tuple] = [(1, "Ada L."), (3, "Cy"), (4, "Di")]
        self.assertCountEqual(
            scanned(self.store, "shop", "customer", self.TA_id), expected
        )
        vectorized: VectorizedCollect = VectorizedCollect(
            VectorizedTableScan(self.store, "shop", "customer", self.TA_id)
        )
        vectorized.interpret_open()
        vectorized.interpret_close()
        self.assertCountEqual(vectorized.result, expected)

    def test_rows_of_a_later_concurrent_transaction_are_not_seen(self) -> None:
        """A row that another transaction inserts after the scan's transaction began is seen neither before nor after
        that transaction commits.

        ```text
        t_1 (scan)                  t_2
        begin
                                    begin
                                    insert customer 4
        scan -> 1, 2, 3
                                    commit
        scan -> 1, 2, 3
        ```
        """
        # T2 begins after T1 (self.TA_id) and inserts a customer:
        T2: int = self.store.begin_transaction()
        self.store.insert_object(
            object_id("shop", "customer", (4,)), {"c_id": 4, "c_name": "Di"}, T2
        )

        # T1 does not see the uncommitted row:
        self.assertCountEqual(
            scanned(self.store, "shop", "customer", self.TA_id), CUSTOMERS
        )

        # nor the committed one, as T1 reads the snapshot of its begin; the vectorized scan agrees:
        self.store.commit_transaction(T2)
        self.assertCountEqual(
            scanned(self.store, "shop", "customer", self.TA_id), CUSTOMERS
        )
        vectorized: VectorizedCollect = VectorizedCollect(
            VectorizedTableScan(self.store, "shop", "customer", self.TA_id)
        )
        vectorized.interpret_open()
        vectorized.interpret_close()
        self.assertCountEqual(vectorized.result, CUSTOMERS)

        # a transaction that begins after the commit sees the row:
        T3: int = self.store.begin_transaction()
        self.assertCountEqual(
            scanned(self.store, "shop", "customer", T3), CUSTOMERS + [(4, "Di")]
        )

    def test_committed_deletes_are_not_seen(self) -> None:
        """A row whose delete was committed before the scan's transaction began is pushed by neither scan."""
        # delete order 11 in a transaction of its own, committed:
        T2: int = self.store.begin_transaction()
        self.store.delete_object(object_id("shop", "orders", (11,)), T2)
        self.store.commit_transaction(T2)

        # a transaction that begins afterwards reads the other four orders with both scans:
        T3: int = self.store.begin_transaction()
        expected: list[tuple] = [row for row in ORDERS if row[0] != 11]
        self.assertCountEqual(scanned(self.store, "shop", "orders", T3), expected)
        batches: list[PythonBatch] = recorded_batches(
            self.store, "shop", "orders", T3, 1024
        )
        self.assertEqual(len(batches), 1)
        self.assertCountEqual(batches[0].columns["o_id"], [10, 12, 13, 14])

    def test_write_between_building_and_opening_is_seen(self) -> None:
        """A scan reads when it is opened, not when it is built: an own write in between is pushed."""
        # build both plans first:
        plan: Collect = Collect(TableScan(self.store, "shop", "customer", self.TA_id))
        vectorized: VectorizedCollect = VectorizedCollect(
            VectorizedTableScan(self.store, "shop", "customer", self.TA_id)
        )

        # then insert a customer in the scans' transaction:
        self.store.insert_object(
            object_id("shop", "customer", (4,)), {"c_id": 4, "c_name": "Di"}, self.TA_id
        )

        # opening the plans reads the new row, too:
        plan.interpret_open()
        plan.interpret_close()
        vectorized.interpret_open()
        vectorized.interpret_close()
        self.assertCountEqual(plan.result, CUSTOMERS + [(4, "Di")])
        self.assertCountEqual(vectorized.result, CUSTOMERS + [(4, "Di")])

    def test_scans_never_end_or_write_the_transaction(self) -> None:
        """Running both scans begins, commits and aborts no transaction and writes nothing, so the transaction
        stays open and can still commit."""
        # the transactions of the underlying store before the scans:
        before: dict[int, tuple[int | None, frozenset[str]]] = transaction_states(
            self.store.store
        )

        # run both scans:
        scanned(self.store, "shop", "orders", self.TA_id)
        recorded_batches(self.store, "shop", "orders", self.TA_id, 2)

        # no transaction was added or ended, and no write set changed; the reads do not count:
        self.assertEqual(transaction_states(self.store.store), before)
        self.assertIsNone(self.store.store.TD[self.TA_id].committed_timestamp)
        self.store.commit_transaction(self.TA_id)

    def test_compile_of_table_scan_is_not_supported(self) -> None:
        """Compiling a plan over a TableScan raises NotImplementedError, as the generated code has no store."""
        with self.assertRaises(NotImplementedError):
            Collect(TableScan(self.store, "shop", "orders", self.TA_id)).compile()


class TableScanBoundariesTest(unittest.TestCase):
    """Empty and missing tables, similar table names, batch boundaries and values of all column types."""

    def test_empty_and_missing_tables_push_nothing(self) -> None:
        """An empty table and a table that does not exist push no row and no batch."""
        # a namespace with one table without rows:
        empty: TableSchema = TableSchema(
            "shop", "empty", (Column("id", INT),), PrimaryKey(("id",))
        )
        store: SchemaCheckingStore = store_with([(empty, [])])
        TA_id: int = store.begin_transaction()

        # neither scan pushes anything, for the empty and for a missing table:
        for table in ("empty", "missing"):
            with self.subTest(table=table):
                self.assertEqual(scanned(store, "shop", table, TA_id), [])
                self.assertEqual(recorded_batches(store, "shop", table, TA_id, 4), [])

    def test_tables_with_a_common_prefix_or_name_do_not_mix(self) -> None:
        """A scan of ``part`` does not read ``partsupp``, and a table name in two namespaces reads only its own rows."""
        # part and partsupp in one namespace, and a second part in another namespace:
        part: TableSchema = TableSchema(
            "shop", "part", (Column("p_id", INT),), PrimaryKey(("p_id",))
        )
        partsupp: TableSchema = TableSchema(
            "shop", "partsupp", (Column("ps_id", INT),), PrimaryKey(("ps_id",))
        )
        other_part: TableSchema = TableSchema(
            "shop2", "part", (Column("p_id", INT),), PrimaryKey(("p_id",))
        )
        store: SchemaCheckingStore = store_with(
            [
                (part, [(1,), (2,)]),
                (partsupp, [(10,), (20,), (30,)]),
                (other_part, [(100,)]),
            ]
        )
        TA_id: int = store.begin_transaction()

        # each scan reads exactly the rows of its table, in both models:
        for namespace, table, key, expected in (
            ("shop", "part", "p_id", [(1,), (2,)]),
            ("shop", "partsupp", "ps_id", [(10,), (20,), (30,)]),
            ("shop2", "part", "p_id", [(100,)]),
        ):
            with self.subTest(namespace=namespace, table=table):
                self.assertEqual(
                    table_scan_prefix(namespace, table, TA_id), f"{namespace}/{table}/"
                )
                self.assertCountEqual(scanned(store, namespace, table, TA_id), expected)
                batches: list[PythonBatch] = recorded_batches(
                    store, namespace, table, TA_id, 1024
                )
                self.assertCountEqual(
                    [value for batch in batches for value in batch.columns[key]],
                    [values[0] for values in expected],
                )

    def test_batch_boundaries(self) -> None:
        """The vectorized scan cuts the 5 orders into full batches and a smaller last one, never an empty one."""
        store: SchemaCheckingStore = small_store()
        TA_id: int = store.begin_transaction()

        # batch sizes 1, 2, exactly the row count and one more give these batch lengths:
        for batch_size, lengths in (
            (1, [1, 1, 1, 1, 1]),
            (2, [2, 2, 1]),
            (5, [5]),
            (6, [5]),
        ):
            with self.subTest(batch_size=batch_size):
                batches: list[PythonBatch] = recorded_batches(
                    store, "shop", "orders", TA_id, batch_size
                )
                self.assertEqual([batch.length for batch in batches], lengths)

                # every batch has all rows alive and all three columns, and together they hold all orders:
                self.assertTrue(all(batch.sel is None for batch in batches))
                self.assertTrue(
                    all(
                        list(batch.columns) == ["o_id", "o_c_id", "o_total"]
                        for batch in batches
                    )
                )
                self.assertCountEqual(
                    [value for batch in batches for value in batch.columns["o_id"]],
                    [row[0] for row in ORDERS],
                )

    def test_invalid_batch_size_is_refused(self) -> None:
        """A batch size that is no int, or a bool, raises TypeError, and one below 1 raises ValueError, at build time."""
        store: SchemaCheckingStore = small_store()
        TA_id: int = store.begin_transaction()
        cases: list[tuple[Any, type[Exception]]] = [
            (0, ValueError),
            (-1, ValueError),
            (True, TypeError),
            (1.5, TypeError),
            ("2", TypeError),
        ]
        for batch_size, error in cases:
            with self.subTest(batch_size=batch_size):
                with self.assertRaises(error):
                    VectorizedTableScan(store, "shop", "orders", TA_id, batch_size)

    def test_values_of_all_column_types_and_escaped_keys_pass_unchanged(self) -> None:
        """Values of INT, DECIMAL, DATE and VARCHAR come out of both scans with their type and value, also for string
        keys that hold '/' and '%', which the object id escapes."""
        # a table whose key is a VARCHAR, with keys that need escaping in the object id:
        schema: TableSchema = TableSchema(
            "shop",
            "items",
            (
                Column("i_key", VARCHAR),
                Column("i_count", INT),
                Column("i_price", decimal(15, 2)),
                Column("i_date", DATE),
            ),
            PrimaryKey(("i_key",)),
        )
        rows: list[tuple] = [
            ("a/b", 1, Decimal("1.50"), datetime.date(1995, 1, 1)),
            ("50%", -2, Decimal("-0.01"), datetime.date(1992, 2, 29)),
            ("%2F", 0, Decimal("0.00"), datetime.date(1998, 12, 31)),
            ("ü €", 3, Decimal("12345.67"), datetime.date(2000, 6, 15)),
        ]
        store: SchemaCheckingStore = store_with([(schema, rows)])
        TA_id: int = store.begin_transaction()

        # the tuple-at-a-time scan gives back the rows with their types:
        result: list[tuple] = scanned(store, "shop", "items", TA_id)
        self.assertCountEqual(result, rows)
        for row in result:
            self.assertEqual(
                [type(value) for value in row], [str, int, Decimal, datetime.date]
            )

        # and so does the vectorized scan:
        vectorized: VectorizedCollect = VectorizedCollect(
            VectorizedTableScan(store, "shop", "items", TA_id, 3)
        )
        vectorized.interpret_open()
        vectorized.interpret_close()
        self.assertCountEqual(vectorized.result, rows)
        for row in vectorized.result:
            self.assertEqual(
                [type(value) for value in row], [str, int, Decimal, datetime.date]
            )


class TableScanArgumentsTest(unittest.TestCase):
    """Both scans refuse bad arguments when they are built, before they read."""

    def test_bad_transaction_id_is_refused(self) -> None:
        """A transaction id that is None, a bool or a str raises TypeError and reads nothing."""
        for TA_id in (None, True, "1"):
            with self.subTest(TA_id=TA_id):
                with self.assertRaises(TypeError):
                    TableScan(UnreadableStore(), "shop", "orders", TA_id)  # type: ignore[arg-type]
                with self.assertRaises(TypeError):
                    VectorizedTableScan(UnreadableStore(), "shop", "orders", TA_id)  # type: ignore[arg-type]

    def test_bad_names_are_refused(self) -> None:
        """The namespace ``catalog`` and names that do not match ``[a-z_][a-z0-9_]*`` raise ValueError and read
        nothing."""
        for namespace, table in (
            ("catalog", "tables"),
            ("", "orders"),
            ("shop", ""),
            ("sh/op", "orders"),
            ("shop", "or%ders"),
            ("Bad", "orders"),
            ("shop", "1orders"),
            ("shop", "Orders"),
        ):
            with self.subTest(namespace=namespace, table=table):
                with self.assertRaises(ValueError):
                    TableScan(UnreadableStore(), namespace, table, 1)
                with self.assertRaises(ValueError):
                    VectorizedTableScan(UnreadableStore(), namespace, table, 1)

        # names at the edge of the pattern are taken, and nothing is read before the plan is opened:
        TableScan(UnreadableStore(), "_s1", "_t1", 1)
        VectorizedTableScan(UnreadableStore(), "_s1", "_t1", 1)

    def test_rows_with_different_columns_are_refused_by_the_vectorized_scan(
        self,
    ) -> None:
        """VectorizedTableScan raises ValueError before pushing any batch if the rows of a table differ in their
        columns; TableScan pushes such rows as they are."""
        # an undecorated store, which checks no schema, with two rows of different columns:
        store: IndexedTransactionalKeyValueStore = IndexedTransactionalKeyValueStore()
        TA_id: int = store.begin_transaction()
        store.insert_object(object_id("shop", "t", (1,)), {"id": 1, "a": "x"}, TA_id)
        store.insert_object(object_id("shop", "t", (2,)), {"id": 2, "b": "y"}, TA_id)

        # the vectorized scan refuses them, with batch size 1 so that a batch could be pushed before the second row:
        recorder: BatchRecorder = BatchRecorder(
            VectorizedTableScan(store, "shop", "t", TA_id, 1)
        )
        with self.assertRaises(ValueError):
            recorder.interpret_open()
        self.assertEqual(recorder.batches, [])

        # the tuple-at-a-time scan pushes them:
        self.assertCountEqual(scanned(store, "shop", "t", TA_id), [(1, "x"), (2, "y")])

    def test_same_columns_in_another_order_are_refused_by_the_vectorized_scan(
        self,
    ) -> None:
        """VectorizedTableScan raises ValueError if two rows have the same columns in another order, so that it never
        gives other tuples than TableScan."""
        # two rows of an undecorated store, their columns in different orders:
        store: IndexedTransactionalKeyValueStore = IndexedTransactionalKeyValueStore()
        TA_id: int = store.begin_transaction()
        store.insert_object(object_id("shop", "t", (1,)), {"id": 1, "a": "x"}, TA_id)
        store.insert_object(object_id("shop", "t", (2,)), {"a": "y", "id": 2}, TA_id)

        # the vectorized scan refuses them when it is opened:
        with self.assertRaises(ValueError):
            recorded_batches(store, "shop", "t", TA_id, 8)

    def test_both_scans_give_the_same_tuples_in_the_same_order(self) -> None:
        """The batches of VectorizedTableScan, row by row, equal the tuples of TableScan, in the same order."""
        # a store with five orders:
        store: SchemaCheckingStore = store_with([(ORDER, ORDERS)])
        TA_id: int = store.begin_transaction()

        # the rows of the batches, in the order of the batches and of the rows within them:
        rows: list[tuple] = []
        for batch in recorded_batches(store, "shop", "orders", TA_id, 2):
            names: list[str] = list(batch.columns)
            rows.extend(
                tuple(batch.columns[name][i] for name in names)
                for i in range(batch.length)
            )
        self.assertEqual(rows, scanned(store, "shop", "orders", TA_id))


class TableScanStoreKindsTest(unittest.TestCase):
    """Both scans read the same rows from a schema-checking store and from a plain store."""

    def test_decorated_and_plain_store(self) -> None:
        """The customers of the small store and the same rows written into a plain store are read alike."""
        # a plain store with the customers, written without any catalog:
        plain: IndexedTransactionalKeyValueStore = IndexedTransactionalKeyValueStore()
        TA_id: int = plain.begin_transaction()
        for c_id, c_name in CUSTOMERS:
            plain.insert_object(
                object_id("shop", "customer", (c_id,)),
                {"c_id": c_id, "c_name": c_name},
                TA_id,
            )
        plain.commit_transaction(TA_id)

        # both stores give the same rows with both scans:
        stores: dict[str, ReadableStore] = {
            "decorated": small_store(),
            "plain": plain,
        }
        for kind, store in stores.items():
            with self.subTest(store=kind):
                assert isinstance(
                    store, (SchemaCheckingStore, IndexedTransactionalKeyValueStore)
                )
                TA_id = store.begin_transaction()
                self.assertCountEqual(
                    scanned(store, "shop", "customer", TA_id), CUSTOMERS
                )
                vectorized: VectorizedCollect = VectorizedCollect(
                    VectorizedTableScan(store, "shop", "customer", TA_id, 2)
                )
                vectorized.interpret_open()
                vectorized.interpret_close()
                self.assertCountEqual(vectorized.result, CUSTOMERS)


class TableScanTPCHTest(unittest.TestCase):
    """Both table scans read TPC-H loaded into the store; the data is loaded once for the whole class."""

    #: the store with TPC-H at scale factor 0.01 in the namespace tpch, committed:
    store: SchemaCheckingStore

    @classmethod
    def setUpClass(cls) -> None:
        """Loads TPC-H at scale factor 0.01 into a new store in one transaction, or skips if DuckDB cannot."""
        skip_unless_tpch_loads()
        cls.store = SchemaCheckingStore(IndexedTransactionalKeyValueStore())
        TA_id: int = cls.store.begin_transaction()
        load_tpch(cls.store, TA_id, scale_factor=0.01)
        cls.store.commit_transaction(TA_id)

    def test_count_of_lineitem(self) -> None:
        """Counting lineitem at scale factor 0.01 gives 60175 rows with either scan."""
        # count lineitem with the tuple-at-a-time scan:
        TA_id: int = self.store.begin_transaction()
        count: Count = Count(TableScan(self.store, "tpch", "lineitem", TA_id))
        count.interpret_open()
        count.interpret_close()
        self.assertEqual(count.num_tuples, 60175)

        # and with the vectorized scan, in the same transaction:
        vectorized: VectorizedCount = VectorizedCount(
            VectorizedTableScan(self.store, "tpch", "lineitem", TA_id)
        )
        vectorized.interpret_open()
        vectorized.interpret_close()
        self.assertEqual(vectorized.num_tuples, 60175)

    def test_filtered_join_of_orders_and_lineitem_counts_as_in_duckdb(self) -> None:
        """Joining orders and lineitem on the order key over table scans counts as many rows as DuckDB, with a filter
        on o_orderdate (tuple-at-a-time) and on o_orderstatus (both models).

        The vectorized filter compares only with an int, float or str constant, so the date filter runs only in the
        tuple-at-a-time model.
        """
        # the counts of DuckDB, on TPC-H generated with the same scale factor:
        connection: duckdb.DuckDBPyConnection = generate_tpch_or_skip(0.01)
        try:
            by_date: int = connection.execute(
                "SELECT count(*) FROM orders JOIN lineitem ON o_orderkey = l_orderkey"
                " WHERE o_orderdate < DATE '1995-03-15'"
            ).fetchall()[0][0]
            by_status: int = connection.execute(
                "SELECT count(*) FROM orders JOIN lineitem ON o_orderkey = l_orderkey"
                " WHERE o_orderstatus = 'F'"
            ).fetchall()[0][0]
        finally:
            connection.close()
        TA_id: int = self.store.begin_transaction()

        # orders filtered by date and by status, joined with lineitem, tuple at a time:
        for predicate, expected in (
            (Lt(Col("o_orderdate"), datetime.date(1995, 3, 15)), by_date),
            (Eq(Col("o_orderstatus"), "F"), by_status),
        ):
            with self.subTest(predicate=str(predicate)):
                count: Count = Count(
                    SHJ(
                        Filter(
                            TableScan(self.store, "tpch", "orders", TA_id), predicate
                        ),
                        TableScan(self.store, "tpch", "lineitem", TA_id),
                        "o_orderkey",
                        "l_orderkey",
                    )
                )
                count.interpret_open()
                count.interpret_close()
                self.assertEqual(count.num_tuples, expected)

        # orders filtered by status, joined with lineitem, vectorized:
        vectorized: VectorizedCount = VectorizedCount(
            VectorizedSHJ(
                VectorizedFilter(
                    VectorizedTableScan(self.store, "tpch", "orders", TA_id),
                    "o_orderstatus",
                    "==",
                    "F",
                ),
                VectorizedTableScan(self.store, "tpch", "lineitem", TA_id),
                "o_orderkey",
                "l_orderkey",
            )
        )
        vectorized.interpret_open()
        vectorized.interpret_close()
        self.assertEqual(vectorized.num_tuples, by_status)
        # each filter drops some of the 60175 joined rows but not all, so no filter is mistaken for none:
        for count_of_filter in (by_date, by_status):
            self.assertGreater(count_of_filter, 0)
            self.assertLess(count_of_filter, 60175)


if __name__ == "__main__":
    unittest.main()
