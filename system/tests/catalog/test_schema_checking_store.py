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
"""Tests for the store that checks every change against the catalog in ``system/catalog/schema_checking_store.py``."""

import io
import os
import re
import tempfile
import unittest
from collections.abc import Callable
from contextlib import redirect_stdout
from decimal import Decimal
from typing import Any

from system.catalog.catalog import create_namespace, create_table, namespaces, table
from system.catalog.schema import Column, ForeignKey, PrimaryKey, TableSchema
from system.catalog.schema_checking_store import (
    SchemaCheckingStore,
    namespace_record_id,
    table_record_id,
)
from system.catalog.types import INT, VARCHAR, decimal
from system.query_processing.predicates import FalseClause
from system.stores.IndexedMVCC import IndexedTransactionalKeyValueStore
from system.stores.keys import object_id, table_prefix
from system.stores.MVCC import (
    DuplicateKeyError,
    LogWriteFailedError,
    TransactionAbortedException,
)
from system.tests.stores.test_stores_basics import StandInLog

# two tables of TPC-H, shortened to a few columns: region, and nation, whose rows name a region by n_regionkey:
REGION: TableSchema = TableSchema(
    "tpch",
    "region",
    (Column("r_regionkey", INT), Column("r_name", VARCHAR)),
    PrimaryKey(("r_regionkey",)),
)
NATION: TableSchema = TableSchema(
    "tpch",
    "nation",
    (
        Column("n_nationkey", INT),
        Column("n_name", VARCHAR),
        Column("n_regionkey", INT),
        Column("n_tax", decimal(4, 2)),
    ),
    PrimaryKey(("n_nationkey",)),
    (ForeignKey(("n_regionkey",), "tpch", "region", ("r_regionkey",)),),
)

# ids and rows of both tables:
EUROPE: str = object_id("tpch", "region", (3,))
GERMANY: str = object_id("tpch", "nation", (7,))
FRANCE: str = object_id("tpch", "nation", (6,))
EUROPE_ROW: dict[str, Any] = {"r_regionkey": 3, "r_name": "EUROPE"}
AFRICA: str = object_id("tpch", "region", (0,))
AFRICA_ROW: dict[str, Any] = {"r_regionkey": 0, "r_name": "AFRICA"}
GERMANY_ROW: dict[str, Any] = {
    "n_nationkey": 7,
    "n_name": "GERMANY",
    "n_regionkey": 3,
    "n_tax": Decimal("0.19"),
}
FRANCE_ROW: dict[str, Any] = {
    "n_nationkey": 6,
    "n_name": "FRANCE",
    "n_regionkey": 3,
    "n_tax": Decimal("0.20"),
}


def new_store(autocommit: bool = False) -> SchemaCheckingStore:
    """Creates a decorated store whose catalog holds the namespace tpch with the tables region and nation.

    @param autocommit: whether the store runs changes without a transaction id in a transaction of their own
    @return: the store, after the transaction that created the catalog committed
    """
    store: SchemaCheckingStore = SchemaCheckingStore(
        IndexedTransactionalKeyValueStore(autocommit=autocommit)
    )
    TA_id: int = store.begin_transaction()
    create_namespace(store, "tpch", TA_id)
    create_table(store, REGION, TA_id)
    create_table(store, NATION, TA_id)
    store.commit_transaction(TA_id)
    return store


class TestSchemaCheckingStore(unittest.TestCase):
    """Rows that fit their schemas pass the decorator, and rows that do not are refused."""

    def test_rows_are_inserted_updated_read_and_deleted_in_a_transaction(self) -> None:
        """Rows that fit the schema of their table are inserted, updated, read and deleted through the decorator."""
        store: SchemaCheckingStore = new_store()
        TA_id: int = store.begin_transaction()

        # insert a region and two nations that name it:
        store.insert_object(EUROPE, EUROPE_ROW, TA_id)
        store.insert_object(GERMANY, GERMANY_ROW, TA_id)
        store.insert_object(FRANCE, FRANCE_ROW, TA_id)

        # update one nation and delete the other:
        store.update_object(GERMANY, GERMANY_ROW | {"n_tax": Decimal("0.07")}, TA_id)
        store.delete_object(FRANCE, TA_id)
        store.commit_transaction(TA_id)

        # a new transaction reads the updated nation and no longer sees the deleted one:
        TA_id = store.begin_transaction()
        self.assertEqual(
            store.read_object(TA_id, GERMANY),
            GERMANY_ROW | {"n_tax": Decimal("0.07")},
        )
        self.assertIsNone(store.read_object(TA_id, FRANCE))
        store.commit_transaction(TA_id)

    def test_a_row_is_stored_with_its_columns_in_schema_order(self) -> None:
        """A row given with its columns in another order is stored, and read back, with them in schema order."""
        store: SchemaCheckingStore = new_store()
        TA_id: int = store.begin_transaction()

        # insert a nation with its columns in reverse order:
        store.insert_object(GERMANY, dict(reversed(GERMANY_ROW.items())), TA_id)

        # it comes back with the columns in the order of the schema:
        row: Any = store.read_object(TA_id, GERMANY)
        self.assertEqual(list(row), ["n_nationkey", "n_name", "n_regionkey", "n_tax"])
        store.commit_transaction(TA_id)

    def test_read_objects_with_the_prefix_of_a_table_returns_its_rows(self) -> None:
        """A read with the prefix of a table returns the rows of that table only, not those of others or the
        catalog."""
        store: SchemaCheckingStore = new_store()
        TA_id: int = store.begin_transaction()

        # one row in each table:
        store.insert_object(EUROPE, EUROPE_ROW, TA_id)
        store.insert_object(GERMANY, GERMANY_ROW, TA_id)

        # the prefix of region selects its one row:
        self.assertEqual(
            store.read_objects(TA_id, prefix=table_prefix("tpch", "region")),
            [(EUROPE, EUROPE_ROW)],
        )
        store.commit_transaction(TA_id)

    def test_a_row_with_a_wrong_value_is_refused_and_nothing_is_written(self) -> None:
        """A row whose value its column type does not accept is refused with ValueError, and the store stays
        unchanged."""
        store: SchemaCheckingStore = new_store()
        size: int = store.size()
        TA_id: int = store.begin_transaction()

        # r_regionkey is an INT, not a str:
        with self.assertRaises(ValueError):
            store.insert_object(EUROPE, EUROPE_ROW | {"r_regionkey": "3"}, TA_id)

        # the transaction goes on and sees no row; the store holds no new object:
        self.assertIsNone(store.read_object(TA_id, EUROPE))
        store.commit_transaction(TA_id)
        self.assertEqual(store.size(), size)

    def test_a_row_of_an_unknown_table_is_refused(self) -> None:
        """A row whose id names a table that the catalog does not hold is refused with ValueError."""
        store: SchemaCheckingStore = new_store()
        TA_id: int = store.begin_transaction()

        # the catalog has no table customer:
        with self.assertRaisesRegex(ValueError, "table tpch.customer does not exist"):
            store.insert_object(
                object_id("tpch", "customer", (1,)), {"c_custkey": 1}, TA_id
            )

        # the transaction goes on and commits:
        store.commit_transaction(TA_id)

    def test_put_and_bulkload_with_autocommit_check_their_rows(self) -> None:
        """With autocommit, put and bulkload insert rows that fit, each call in a transaction of its own, and
        put refuses a row that does not fit."""
        store: SchemaCheckingStore = new_store(autocommit=True)

        # put one region, bulkload two nations:
        store.put(EUROPE, EUROPE_ROW)
        store.bulkload(iter([(GERMANY, GERMANY_ROW), (FRANCE, FRANCE_ROW)]))

        # both nations are committed and visible to a read without a transaction:
        nations: list[tuple[str, object]] = store.read_objects(
            None, prefix=table_prefix("tpch", "nation")
        )
        self.assertEqual(
            sorted(row_id for row_id, _ in nations), sorted([GERMANY, FRANCE])
        )

        # a put of a row without its name column is refused, and nothing is written:
        africa: str = object_id("tpch", "region", (0,))
        with self.assertRaises(ValueError):
            store.put(africa, {"r_regionkey": 0})
        self.assertIsNone(store.read_object(None, africa))


# a table with a text key, whose values may hold the characters that an id escapes:
TAG: TableSchema = TableSchema(
    "tpch", "tag", (Column("t_name", VARCHAR),), PrimaryKey(("t_name",))
)

# a table of TPC-H with a primary key of two columns, shortened to its key:
PARTSUPP: TableSchema = TableSchema(
    "tpch",
    "partsupp",
    (Column("ps_partkey", INT), Column("ps_suppkey", INT)),
    PrimaryKey(("ps_partkey", "ps_suppkey")),
)


def lineitem(foreign_key: ForeignKey, suppkey_type: Any = INT) -> TableSchema:
    """Returns a lineitem table, shortened to three columns, with one foreign key.

    @param foreign_key: the foreign key of the table
    @param suppkey_type: the type of the column l_suppkey
    @return: the schema
    """
    return TableSchema(
        "tpch",
        "lineitem",
        (
            Column("l_orderkey", INT),
            Column("l_partkey", INT),
            Column("l_suppkey", suppkey_type),
        ),
        PrimaryKey(("l_orderkey",)),
        (foreign_key,),
    )


def employee(manager_type: Any = INT, target_column: str = "e_id") -> TableSchema:
    """Returns an employee table in tpch whose column e_manager names a row of the same table.

    @param manager_type: the type of the column e_manager
    @param target_column: the column the foreign key names in the same table
    @return: the schema
    """
    return TableSchema(
        "tpch",
        "employee",
        (
            Column("e_id", INT),
            Column("e_name", VARCHAR),
            Column("e_manager", manager_type),
        ),
        PrimaryKey(("e_id",)),
        (ForeignKey(("e_manager",), "tpch", "employee", (target_column,)),),
    )


def all_objects(store: SchemaCheckingStore) -> list[tuple[str, object]]:
    """Reads all committed objects, catalog records and rows, in a transaction of its own.

    @param store: the store
    @return: the ids and objects
    """
    TA_id: int = store.begin_transaction()
    objects: list[tuple[str, object]] = store.read_objects(TA_id)
    store.commit_transaction(TA_id)
    return objects


def open_transactions(store: SchemaCheckingStore) -> list[int]:
    """Returns the ids of the transactions that the decorated store still runs, i.e. neither committed nor aborted.

    @param store: the store
    @return: the ids
    """
    return [
        TA_id
        for TA_id, entry in store.store.TD.items()
        if entry.committed_timestamp is None
    ]


class TestCatalogRecords(unittest.TestCase):
    """The checks of the catalog records ``catalog/namespaces/<namespace>/`` and
    ``catalog/tables/<namespace>/<table>/``."""

    def test_malformed_catalog_ids_and_records_are_refused_and_nothing_is_written(
        self,
    ) -> None:
        """Every catalog id of no known form and every malformed namespace or table record is refused with
        ValueError; the transaction goes on, commits, and the store holds only what it wrote besides.
        """
        store: SchemaCheckingStore = new_store()
        before: list[tuple[str, object]] = all_objects(store)
        # per case the id, the record, and a fragment of the message of its refusal:
        refused: dict[str, tuple[str, object, str]] = {
            "the namespace catalog": (
                "catalog/namespaces/catalog/",
                {"namespace": "catalog"},
                "namespace catalog is reserved for the catalog",
            ),
            "a namespace id with two parts": (
                "catalog/namespaces/hr/x/",
                {"namespace": "hr"},
                "is no id of a catalog record",
            ),
            "a table id with one part": (
                "catalog/tables/tpch/",
                REGION.to_record(),
                "is no id of a catalog record",
            ),
            "a table id with three parts": (
                "catalog/tables/tpch/region/x/",
                REGION.to_record(),
                "is no id of a catalog record",
            ),
            "an unknown catalog table": (
                "catalog/other/x/",
                {"namespace": "x"},
                "is no id of a catalog record",
            ),
            "a namespace record of another namespace": (
                "catalog/namespaces/hr/",
                {"namespace": "tpch"},
                "the record names the namespace 'tpch', not 'hr'",
            ),
            "a namespace record with an extra key": (
                "catalog/namespaces/hr/",
                {"namespace": "hr", "owner": "hr"},
                "a record of a namespace has the keys",
            ),
            "a namespace record whose name is no str": (
                "catalog/namespaces/hr/",
                {"namespace": 1},
                "the namespace in a record is a str, not 1",
            ),
            "a namespace record that is no dict": (
                "catalog/namespaces/hr/",
                ["hr"],
                "a record of a namespace is a dict",
            ),
            "a malformed namespace name": (
                "catalog/namespaces/HR/",
                {"namespace": "HR"},
                "namespace name 'HR' does not match",
            ),
            "a table in a namespace that does not exist": (
                "catalog/tables/hr/region/",
                REGION.to_record() | {"namespace": "hr"},
                "namespace hr does not exist",
            ),
            "a table in the namespace catalog": (
                "catalog/tables/catalog/region/",
                REGION.to_record() | {"namespace": "catalog"},
                "namespace catalog is reserved for the catalog",
            ),
            "a table record without its foreign keys": (
                "catalog/tables/tpch/customer/",
                {
                    key: value
                    for key, value in REGION.to_record().items()
                    if key != "foreign_keys"
                }
                | {"name": "customer"},
                "a record of a table has the keys",
            ),
            "a table record that names another table": (
                "catalog/tables/tpch/customer/",
                REGION.to_record(),
                "the record names the table 'region', not 'customer'",
            ),
        }
        TA_id: int = store.begin_transaction()

        # each catalog insert is refused for its own reason:
        case: str
        record_id: str
        record: object
        message: str
        for case, (record_id, record, message) in refused.items():
            with self.subTest(case=case):
                with self.assertRaisesRegex(ValueError, re.escape(message)):
                    store.insert_object(record_id, record, TA_id)

        # the transaction goes on: it inserts a row and commits:
        store.insert_object(EUROPE, EUROPE_ROW, TA_id)
        store.commit_transaction(TA_id)

        # the store holds the catalog as before and the one row:
        self.assertEqual(
            sorted(all_objects(store)), sorted(before + [(EUROPE, EUROPE_ROW)])
        )

    def test_a_catalog_id_with_an_escaped_character_in_a_name_is_refused(
        self,
    ) -> None:
        """A catalog id whose namespace or table part holds an escape ``%2F`` or ``%25`` is refused with ValueError:
        the escape decodes to ``/`` or ``%``, which no name may hold, so no catalog record is written under an id
        that differs from the one :func:`namespace_record_id` or :func:`table_record_id` builds.
        """
        store: SchemaCheckingStore = new_store()
        before: list[tuple[str, object]] = all_objects(store)

        # per case the id and a record that names the decoded names:
        refused: dict[str, tuple[str, object]] = {
            "a namespace with an escaped slash": (
                "catalog/namespaces/a%2Fb/",
                {"namespace": "a/b"},
            ),
            "a namespace with an escaped percent sign": (
                "catalog/namespaces/a%25b/",
                {"namespace": "a%b"},
            ),
            "a table with an escaped slash": (
                "catalog/tables/tpch/a%2Fb/",
                REGION.to_record() | {"name": "a/b"},
            ),
            "a table in a namespace with an escaped slash": (
                "catalog/tables/tp%2Fch/region/",
                REGION.to_record() | {"namespace": "tp/ch"},
            ),
            "a table with an escaped percent sign": (
                "catalog/tables/tpch/re%25gion/",
                REGION.to_record() | {"name": "re%gion"},
            ),
        }

        # each insert is refused for its malformed name:
        TA_id: int = store.begin_transaction()
        case: str
        record_id: str
        record: object
        for case, (record_id, record) in refused.items():
            with self.subTest(case=case):
                with self.assertRaisesRegex(ValueError, "does not match"):
                    store.insert_object(record_id, record, TA_id)
        store.commit_transaction(TA_id)

        # the catalog is as before:
        self.assertEqual(all_objects(store), before)

    def test_catalog_records_are_never_updated_or_deleted(self) -> None:
        """update_object, delete_object and delete refuse every id under ``catalog/`` with ValueError, whether the
        record exists or not, and change nothing."""
        store: SchemaCheckingStore = new_store(autocommit=True)
        before: list[tuple[str, object]] = all_objects(store)
        record_ids: list[str] = [
            namespace_record_id("tpch"),
            table_record_id("tpch", "region"),
            namespace_record_id("hr"),
            table_record_id("tpch", "customer"),
        ]
        changes: dict[str, Callable[[str, int], None]] = {
            "update_object": lambda record_id, TA_id: store.update_object(
                record_id, {"namespace": "tpch"}, TA_id
            ),
            "delete_object": lambda record_id, TA_id: store.delete_object(
                record_id, TA_id
            ),
            "delete": lambda record_id, TA_id: store.delete(record_id),
        }

        # each change of each record, existing or absent, is refused:
        TA_id: int = store.begin_transaction()
        for operation, change in changes.items():
            for record_id in record_ids:
                with self.subTest(operation=operation, record_id=record_id):
                    with self.assertRaises(ValueError):
                        change(record_id, TA_id)
        store.commit_transaction(TA_id)

        # the catalog is as before, and no transaction of delete is left open:
        self.assertEqual(all_objects(store), before)
        self.assertEqual(open_transactions(store), [])

    def test_put_checks_a_catalog_record_like_insert_object(self) -> None:
        """With autocommit, put inserts a valid namespace record and refuses one that names another namespace."""
        store: SchemaCheckingStore = new_store(autocommit=True)

        # a valid record is inserted and committed:
        store.put(namespace_record_id("hr"), {"namespace": "hr"})
        self.assertEqual(namespaces(store, None), ["hr", "tpch"])

        # a record under the id of another namespace is refused, and nothing is written:
        with self.assertRaises(ValueError):
            store.put(namespace_record_id("shop"), {"namespace": "hr"})
        self.assertEqual(namespaces(store, None), ["hr", "tpch"])

    def test_a_namespace_or_table_created_twice_raises_duplicate_key_error(
        self,
    ) -> None:
        """Creating an existing namespace or table again raises DuplicateKeyError from the store, after commit and
        within the transaction that created it; the refused insert writes nothing, and its transaction still commits.
        """
        store: SchemaCheckingStore = new_store()
        before: list[tuple[str, object]] = all_objects(store)

        # the committed namespace tpch and table region, each in a transaction that then commits:
        TA_id: int = store.begin_transaction()
        with self.assertRaises(DuplicateKeyError):
            create_namespace(store, "tpch", TA_id)
        store.commit_transaction(TA_id)
        TA_id = store.begin_transaction()
        with self.assertRaises(DuplicateKeyError):
            create_table(store, REGION, TA_id)
        store.commit_transaction(TA_id)
        self.assertEqual(all_objects(store), before)

        # a table created twice in one transaction; the first creation commits:
        TA_id = store.begin_transaction()
        create_table(store, TAG, TA_id)
        with self.assertRaises(DuplicateKeyError):
            create_table(store, TAG, TA_id)
        store.commit_transaction(TA_id)
        self.assertEqual(
            sorted(all_objects(store)),
            sorted(before + [(table_record_id("tpch", "tag"), TAG.to_record())]),
        )


class TestForeignKeys(unittest.TestCase):
    """The checks of the foreign keys of a table when it is created."""

    def test_a_foreign_key_that_names_no_primary_key_of_an_existing_table_is_refused(
        self,
    ) -> None:
        """A table is refused with ValueError if a foreign key names a missing table, columns other than the target's
        primary key or them in another order, or columns of another type; a self-reference must follow the same
        rules."""
        store: SchemaCheckingStore = new_store()
        # per case the table and a fragment of the message of its refusal:
        refused: dict[str, tuple[TableSchema, str]] = {
            "a missing target table": (
                lineitem(ForeignKey(("l_partkey",), "tpch", "part", ("p_partkey",))),
                "table tpch.part does not exist",
            ),
            "a target namespace that does not exist": (
                lineitem(
                    ForeignKey(("l_partkey",), "shop", "region", ("r_regionkey",))
                ),
                "table shop.region does not exist",
            ),
            "a target column that is not the primary key": (
                lineitem(ForeignKey(("l_partkey",), "tpch", "region", ("r_name",))),
                "not the primary key ['r_regionkey'] of tpch.region",
            ),
            "a part of the target's primary key": (
                lineitem(
                    ForeignKey(("l_partkey",), "tpch", "partsupp", ("ps_partkey",))
                ),
                "not the primary key ['ps_partkey', 'ps_suppkey'] of tpch.partsupp",
            ),
            "the target's primary key in another order": (
                lineitem(
                    ForeignKey(
                        ("l_partkey", "l_suppkey"),
                        "tpch",
                        "partsupp",
                        ("ps_suppkey", "ps_partkey"),
                    )
                ),
                "names ['ps_suppkey', 'ps_partkey'], not the primary key",
            ),
            "a column of another type": (
                lineitem(
                    ForeignKey(
                        ("l_partkey", "l_suppkey"),
                        "tpch",
                        "partsupp",
                        ("ps_partkey", "ps_suppkey"),
                    ),
                    suppkey_type=VARCHAR,
                ),
                "column l_suppkey is a VARCHAR, its target ps_suppkey a INT",
            ),
            "a self-reference of another type": (
                employee(manager_type=VARCHAR),
                "column e_manager is a VARCHAR, its target e_id a INT",
            ),
            "a self-reference to a column that is not the primary key": (
                employee(manager_type=VARCHAR, target_column="e_name"),
                "not the primary key ['e_id'] of tpch.employee",
            ),
        }

        # partsupp is the target of most foreign keys:
        TA_id: int = store.begin_transaction()
        create_table(store, PARTSUPP, TA_id)

        # each table is refused for its own reason, and its record is not written:
        case: str
        schema: TableSchema
        message: str
        for case, (schema, message) in refused.items():
            with self.subTest(case=case):
                with self.assertRaisesRegex(ValueError, re.escape(message)):
                    create_table(store, schema, TA_id)
                self.assertIsNone(table(store, "tpch", schema.name, TA_id))
        store.commit_transaction(TA_id)

    def test_foreign_keys_to_a_primary_key_are_accepted(self) -> None:
        """A table is created if each foreign key names the primary key of an existing table in its order and with
        equal types: a key of two columns, a self-reference, and a target in another namespace.
        """
        store: SchemaCheckingStore = new_store()
        office: TableSchema = TableSchema(
            "hr",
            "office",
            (Column("o_id", INT), Column("o_regionkey", INT)),
            PrimaryKey(("o_id",)),
            (ForeignKey(("o_regionkey",), "tpch", "region", ("r_regionkey",)),),
        )
        line: TableSchema = lineitem(
            ForeignKey(
                ("l_partkey", "l_suppkey"),
                "tpch",
                "partsupp",
                ("ps_partkey", "ps_suppkey"),
            )
        )
        TA_id: int = store.begin_transaction()

        # a key of two columns, a self-reference, and an office in hr in a region of tpch:
        create_table(store, PARTSUPP, TA_id)
        create_table(store, line, TA_id)
        create_table(store, employee(), TA_id)
        create_namespace(store, "hr", TA_id)
        create_table(store, office, TA_id)
        store.commit_transaction(TA_id)

        # a new transaction reads all of them back:
        TA_id = store.begin_transaction()
        self.assertEqual(table(store, "tpch", "lineitem", TA_id), line)
        self.assertEqual(table(store, "tpch", "employee", TA_id), employee())
        self.assertEqual(table(store, "hr", "office", TA_id), office)
        store.commit_transaction(TA_id)


class TestRows(unittest.TestCase):
    """The checks of the rows ``<namespace>/<table>/<key>/``."""

    def test_a_row_whose_id_is_not_the_id_of_its_key_in_an_existing_table_is_refused(
        self,
    ) -> None:
        """A row is refused with ValueError if its id names an unknown namespace or table, or is not the id built
        from the row's key; its canonical id is accepted, also for a key with escaped characters.
        """
        store: SchemaCheckingStore = new_store()
        TA_id: int = store.begin_transaction()
        create_table(store, TAG, TA_id)
        refused: dict[str, tuple[str, dict[str, Any]]] = {
            "an unknown namespace": ("shop/region/3/", EUROPE_ROW),
            "an unknown table": ("tpch/regions/3/", EUROPE_ROW),
            "the id of another key": ("tpch/region/4/", EUROPE_ROW),
            "a key with a leading zero": ("tpch/region/03/", EUROPE_ROW),
            "a key with too many parts": ("tpch/region/3/3/", EUROPE_ROW),
            "a slash that is not escaped": ("tpch/tag/a/b/", {"t_name": "a/b"}),
            "an escape in lowercase": ("tpch/tag/a%2fb/", {"t_name": "a/b"}),
        }

        # each row is refused:
        case: str
        row_id: str
        row: dict[str, Any]
        for case, (row_id, row) in refused.items():
            with self.subTest(case=case):
                with self.assertRaises(ValueError):
                    store.insert_object(row_id, row, TA_id)

        # the id built from the key is accepted, with the slash escaped:
        store.insert_object("tpch/tag/a%2Fb/", {"t_name": "a/b"}, TA_id)
        self.assertEqual(
            store.read_objects(TA_id, prefix=table_prefix("tpch", "tag")),
            [("tpch/tag/a%2Fb/", {"t_name": "a/b"})],
        )
        self.assertIsNone(store.read_object(TA_id, "tpch/region/4/"))
        store.commit_transaction(TA_id)

    def test_a_row_that_does_not_fit_the_schema_is_refused(self) -> None:
        """A row with a missing or an unknown column or a None value is refused with ValueError, a row that is no
        dict with TypeError; nothing of them is written."""
        store: SchemaCheckingStore = new_store()
        refused: dict[str, tuple[object, type[Exception]]] = {
            "a missing column": ({"r_regionkey": 3}, ValueError),
            "an unknown column": (EUROPE_ROW | {"r_comment": "x"}, ValueError),
            "a None value": (EUROPE_ROW | {"r_name": None}, ValueError),
            "no dict": (list(EUROPE_ROW.items()), TypeError),
        }
        TA_id: int = store.begin_transaction()

        # each row is refused with its error, by insert_object and by update_object:
        case: str
        row: object
        error: type[Exception]
        for case, (row, error) in refused.items():
            with self.subTest(case=case):
                with self.assertRaises(error):
                    store.insert_object(EUROPE, row, TA_id)
                with self.assertRaises(error):
                    store.update_object(EUROPE, row, TA_id)
        self.assertIsNone(store.read_object(TA_id, EUROPE))
        store.commit_transaction(TA_id)

    def test_an_update_that_changes_the_key_of_a_row_is_refused(self) -> None:
        """An update whose row has another key than its id names is refused with ValueError, and the row stays as
        it was."""
        store: SchemaCheckingStore = new_store()
        TA_id: int = store.begin_transaction()
        store.insert_object(EUROPE, EUROPE_ROW, TA_id)

        # the update under the id of region 3 gives region 4:
        with self.assertRaises(ValueError):
            store.update_object(EUROPE, EUROPE_ROW | {"r_regionkey": 4}, TA_id)

        # region 3 is unchanged, and there is no region 4:
        self.assertEqual(store.read_object(TA_id, EUROPE), EUROPE_ROW)
        self.assertIsNone(store.read_object(TA_id, "tpch/region/4/"))
        store.commit_transaction(TA_id)

    def test_a_delete_with_the_wrong_number_of_key_parts_is_refused(self) -> None:
        """delete_object refuses an id with more or fewer key parts than the primary key has columns, and an id of
        an unknown table, with ValueError; the row stays."""
        store: SchemaCheckingStore = new_store()
        TA_id: int = store.begin_transaction()
        create_table(store, PARTSUPP, TA_id)
        store.insert_object(EUROPE, EUROPE_ROW, TA_id)

        # each id is refused:
        for row_id in ["tpch/region/3/3/", "tpch/partsupp/1/", "tpch/regions/3/"]:
            with self.subTest(row_id=row_id):
                with self.assertRaises(ValueError):
                    store.delete_object(row_id, TA_id)

        # region 3 is still there:
        self.assertEqual(store.read_object(TA_id, EUROPE), EUROPE_ROW)
        store.commit_transaction(TA_id)

    def test_a_delete_with_a_key_part_of_the_wrong_type_raises_key_error(
        self,
    ) -> None:
        """delete_object of an id whose key part has the wrong type, ``abc`` for the INT key of region, raises
        KeyError from the store, in a transaction and without one, and changes nothing.
        """
        store: SchemaCheckingStore = new_store(autocommit=True)
        store.put(EUROPE, EUROPE_ROW)
        before: list[tuple[str, object]] = all_objects(store)

        # in a transaction, the delete raises, and the transaction goes on and commits:
        TA_id: int = store.begin_transaction()
        with self.assertRaisesRegex(KeyError, "not found in the store"):
            store.delete_object("tpch/region/abc/", TA_id)
        self.assertEqual(store.read_object(TA_id, EUROPE), EUROPE_ROW)
        store.commit_transaction(TA_id)

        # without a transaction id, it raises and leaves no transaction open:
        with self.assertRaisesRegex(KeyError, "not found in the store"):
            store.delete_object("tpch/region/abc/", None)
        self.assertEqual(open_transactions(store), [])

        # the store holds what it held before:
        self.assertEqual(all_objects(store), before)

    def test_an_update_of_a_row_of_an_unknown_table_is_refused(self) -> None:
        """update_object of a row whose id names a table the catalog does not hold is refused with ValueError, and
        nothing is written."""
        store: SchemaCheckingStore = new_store()
        before: list[tuple[str, object]] = all_objects(store)
        TA_id: int = store.begin_transaction()

        # the catalog has no table regions:
        with self.assertRaisesRegex(ValueError, "table tpch.regions does not exist"):
            store.update_object("tpch/regions/3/", EUROPE_ROW, TA_id)

        # the transaction commits, and the store is unchanged:
        store.commit_transaction(TA_id)
        self.assertEqual(all_objects(store), before)

    def test_the_stored_row_is_a_copy_of_the_callers_dict(self) -> None:
        """A change of the caller's dict after insert or update does not change the stored row."""
        store: SchemaCheckingStore = new_store()
        TA_id: int = store.begin_transaction()

        # insert a region, then change the caller's dict:
        row: dict[str, Any] = dict(EUROPE_ROW)
        store.insert_object(EUROPE, row, TA_id)
        row["r_name"] = "EUROPA"
        self.assertEqual(store.read_object(TA_id, EUROPE), EUROPE_ROW)

        # update it, then change the caller's dict again:
        updated: dict[str, Any] = EUROPE_ROW | {"r_name": "EUROPA"}
        store.update_object(EUROPE, updated, TA_id)
        updated["r_name"] = "EUROPE"
        store.commit_transaction(TA_id)

        # a new transaction reads the row as updated:
        TA_id = store.begin_transaction()
        self.assertEqual(
            store.read_object(TA_id, EUROPE), EUROPE_ROW | {"r_name": "EUROPA"}
        )
        store.commit_transaction(TA_id)

    def test_an_updated_row_is_stored_with_its_columns_in_schema_order(self) -> None:
        """An update with the columns in another order stores them in the order of the schema."""
        store: SchemaCheckingStore = new_store()
        TA_id: int = store.begin_transaction()

        # insert a nation, then update it with its columns in reverse order:
        store.insert_object(GERMANY, GERMANY_ROW, TA_id)
        store.update_object(GERMANY, dict(reversed(GERMANY_ROW.items())), TA_id)
        store.commit_transaction(TA_id)

        # a new transaction reads the columns in the order of the schema:
        TA_id = store.begin_transaction()
        row: Any = store.read_object(TA_id, GERMANY)
        self.assertEqual(list(row), ["n_nationkey", "n_name", "n_regionkey", "n_tax"])
        store.commit_transaction(TA_id)


class TestTransactions(unittest.TestCase):
    """The schema of a row is the one its transaction sees."""

    def test_a_row_is_inserted_in_the_transaction_that_creates_its_table(
        self,
    ) -> None:
        """A transaction that creates a namespace and a table sees the schema in its own writes and inserts a row
        of it."""
        store: SchemaCheckingStore = new_store()
        office: TableSchema = TableSchema(
            "hr", "office", (Column("o_id", INT),), PrimaryKey(("o_id",))
        )
        TA_id: int = store.begin_transaction()

        # namespace, table and row in one transaction:
        create_namespace(store, "hr", TA_id)
        create_table(store, office, TA_id)
        store.insert_object("hr/office/1/", {"o_id": 1}, TA_id)
        store.commit_transaction(TA_id)

        # the row is committed:
        self.assertIn(("hr/office/1/", {"o_id": 1}), all_objects(store))

    def test_a_row_of_a_table_that_its_transaction_does_not_see_is_refused(
        self,
    ) -> None:
        """A transaction does not see a table created by a concurrent transaction, before or after that one
        commits, so it refuses rows of it; a transaction that begins afterwards accepts them.

        T1                          T2                          T3
        begin
                                    begin
        create tpch.tag
                                    insert row -> ValueError
        commit
                                    insert row -> ValueError
                                    commit
                                                                begin
                                                                insert row
                                                                commit
        """
        store: SchemaCheckingStore = new_store()
        row_id: str = object_id("tpch", "tag", ("red",))
        row: dict[str, Any] = {"t_name": "red"}

        # T2 does not see the uncommitted table of T1:
        T1: int = store.begin_transaction()
        T2: int = store.begin_transaction()
        create_table(store, TAG, T1)
        with self.assertRaises(ValueError):
            store.insert_object(row_id, row, T2)

        # nor the committed one, as it began before the commit:
        store.commit_transaction(T1)
        with self.assertRaises(ValueError):
            store.insert_object(row_id, row, T2)
        store.commit_transaction(T2)

        # T3 sees the table and inserts the row:
        T3: int = store.begin_transaction()
        store.insert_object(row_id, row, T3)
        store.commit_transaction(T3)
        self.assertIn((row_id, row), all_objects(store))

    def test_of_two_concurrent_creations_of_a_table_only_one_commits(self) -> None:
        """Under serializable, when two concurrent transactions create the same table, the one that commits second
        is aborted, and the catalog holds the schema of the first.

        T1                          T2
        begin
                                    begin
        create tpch.tag
        commit
                                    create tpch.tag (other schema)
                                    commit -> TransactionAbortedException
        """
        store: SchemaCheckingStore = new_store()
        self.assertEqual(store.isolation_level, "serializable")
        other_tag: TableSchema = TableSchema(
            "tpch",
            "tag",
            (Column("t_name", VARCHAR), Column("t_color", VARCHAR)),
            PrimaryKey(("t_name",)),
        )

        # T1 creates and commits; T2 does not see it and creates the table, too:
        T1: int = store.begin_transaction()
        T2: int = store.begin_transaction()
        create_table(store, TAG, T1)
        store.commit_transaction(T1)
        create_table(store, other_tag, T2)

        # T2 is aborted at its commit:
        with self.assertRaises(TransactionAbortedException):
            store.commit_transaction(T2)

        # the catalog holds the schema of T1:
        TA_id: int = store.begin_transaction()
        self.assertEqual(table(store, "tpch", "tag", TA_id), TAG)
        store.commit_transaction(TA_id)


class CatalogReadCountingStore(IndexedTransactionalKeyValueStore):
    """An indexed MVCC store that records every read of a table's catalog record, to observe the schema cache."""

    def __init__(self, autocommit: bool = False) -> None:
        """Creates an empty store without a log.

        @param autocommit: whether the store runs changes without a transaction id in a transaction of their own
        """
        super().__init__(autocommit=autocommit)

        # the transaction id and the record id of each read of a record under catalog/tables/, in order:
        self.table_record_reads: list[tuple[int | None, str]] = []

    def read_object(self, TA_id: int | None, object_id: str) -> object | None:
        """See :meth:`TransactionalKeyValueStore.read_object`. Also records a read of a table's catalog record."""
        if object_id.startswith(table_prefix("catalog", "tables")):
            self.table_record_reads.append((TA_id, object_id))
        return super().read_object(TA_id, object_id)


class TestSchemaCache(unittest.TestCase):
    """The schemas the decorator keeps per transaction."""

    def test_a_table_record_is_read_once_per_transaction_and_table(self) -> None:
        """Rows of the same table inserted in one transaction, by bulkload or by insert_object, read the table's
        catalog record once; a new transaction reads it again."""
        inner: CatalogReadCountingStore = CatalogReadCountingStore(autocommit=True)
        store: SchemaCheckingStore = SchemaCheckingStore(inner)
        create_namespace(store, "tpch", None)
        create_table(store, REGION, None)
        create_table(store, NATION, None)
        inner.table_record_reads.clear()
        region_record: str = table_record_id("tpch", "region")
        nation_record: str = table_record_id("tpch", "nation")

        # a bulkload of one region and two nations reads each table's record once, in its one transaction:
        store.bulkload(
            iter([(EUROPE, EUROPE_ROW), (GERMANY, GERMANY_ROW), (FRANCE, FRANCE_ROW)])
        )
        self.assertEqual(
            [record_id for _, record_id in inner.table_record_reads],
            [region_record, nation_record],
        )
        self.assertEqual(len({TA_id for TA_id, _ in inner.table_record_reads}), 1)
        inner.table_record_reads.clear()

        # three changes of regions in one transaction read the record of region once:
        T1: int = store.begin_transaction()
        store.insert_object(AFRICA, AFRICA_ROW, T1)
        store.insert_object(
            "tpch/region/1/", {"r_regionkey": 1, "r_name": "AMERICA"}, T1
        )
        store.update_object(EUROPE, EUROPE_ROW | {"r_name": "EUROPA"}, T1)
        store.commit_transaction(T1)
        self.assertEqual(inner.table_record_reads, [(T1, region_record)])

        # a new transaction reads it again:
        T2: int = store.begin_transaction()
        store.insert_object("tpch/region/2/", {"r_regionkey": 2, "r_name": "ASIA"}, T2)
        store.commit_transaction(T2)
        self.assertEqual(
            inner.table_record_reads, [(T1, region_record), (T2, region_record)]
        )

    def test_the_schemas_of_a_transaction_are_dropped_when_it_ends(self) -> None:
        """The schemas read by a transaction are dropped on commit, abort, commit_transactions and flush, so no
        later transaction can use them."""
        endings: dict[str, Callable[[SchemaCheckingStore, int], object]] = {
            "commit_transaction": lambda store, TA_id: store.commit_transaction(TA_id),
            "abort_transaction": lambda store, TA_id: store.abort_transaction(TA_id),
            "commit_transactions": lambda store, TA_id: store.commit_transactions(
                [TA_id]
            ),
            "flush": lambda store, TA_id: store.flush(),
        }
        name: str
        ending: Callable[[SchemaCheckingStore, int], object]
        for name, ending in endings.items():
            with self.subTest(ending=name):
                store: SchemaCheckingStore = new_store()

                # a row insert reads the schema of region:
                TA_id: int = store.begin_transaction()
                store.insert_object(EUROPE, EUROPE_ROW, TA_id)
                self.assertIn(TA_id, store._schemas)  # pylint: disable=protected-access

                # the ending drops it:
                ending(store, TA_id)
                self.assertNotIn(
                    TA_id, store._schemas  # pylint: disable=protected-access
                )

    def test_the_schemas_of_a_transaction_are_dropped_when_the_store_refuses_a_write(
        self,
    ) -> None:
        """A write that the store refuses, here an insert of a row that exists, drops the schemas of its
        transaction, as the store may have aborted it."""
        store: SchemaCheckingStore = new_store()
        TA_id: int = store.begin_transaction()

        # the first insert reads the schema of region:
        store.insert_object(EUROPE, EUROPE_ROW, TA_id)
        self.assertIn(TA_id, store._schemas)  # pylint: disable=protected-access

        # the second insert is refused by the store, which drops the schemas:
        with self.assertRaises(DuplicateKeyError):
            store.insert_object(EUROPE, EUROPE_ROW, TA_id)
        self.assertNotIn(TA_id, store._schemas)  # pylint: disable=protected-access
        store.commit_transaction(TA_id)

    def test_the_schemas_of_a_transaction_are_dropped_when_its_commit_fails(
        self,
    ) -> None:
        """When the store aborts a transaction at its commit, the decorator drops the schemas the transaction read.

        T1                          T2
        begin
                                    begin
                                    insert Europe (reads region)
        create tpch.tag
        commit
                                    create tpch.tag
                                    commit -> TransactionAbortedException
        """
        store: SchemaCheckingStore = new_store()

        # T2 reads the schema of region, then creates the table that T1 created and committed:
        T1: int = store.begin_transaction()
        T2: int = store.begin_transaction()
        store.insert_object(EUROPE, EUROPE_ROW, T2)
        self.assertIn(T2, store._schemas)  # pylint: disable=protected-access
        create_table(store, TAG, T1)
        store.commit_transaction(T1)
        create_table(store, TAG, T2)

        # T2 is aborted at its commit, and its schemas are gone:
        with self.assertRaises(TransactionAbortedException):
            store.commit_transaction(T2)
        self.assertNotIn(T2, store._schemas)  # pylint: disable=protected-access
        self.assertEqual(open_transactions(store), [])

    def test_a_table_that_was_missing_is_found_once_created_in_the_same_transaction(
        self,
    ) -> None:
        """A row refused as its table does not exist is accepted once the same transaction created the table: a
        missing table is not remembered."""
        store: SchemaCheckingStore = new_store()
        row_id: str = object_id("tpch", "tag", ("red",))
        TA_id: int = store.begin_transaction()

        # the table does not exist yet:
        with self.assertRaises(ValueError):
            store.insert_object(row_id, {"t_name": "red"}, TA_id)

        # once created, the row is accepted:
        create_table(store, TAG, TA_id)
        store.insert_object(row_id, {"t_name": "red"}, TA_id)
        self.assertEqual(store.read_object(TA_id, row_id), {"t_name": "red"})
        store.commit_transaction(TA_id)


class TestWithoutTransactionId(unittest.TestCase):
    """Changes with the transaction id None run checked in a transaction of their own, and need autocommit."""

    def test_with_autocommit_each_change_runs_checked_in_a_transaction_of_its_own(
        self,
    ) -> None:
        """With autocommit, insert_object, update_object, delete_object and delete with the transaction id None
        commit their change, and no transaction is left open."""
        store: SchemaCheckingStore = new_store(autocommit=True)

        # insert and update a region, insert a nation:
        store.insert_object(EUROPE, EUROPE_ROW, None)
        store.update_object(EUROPE, EUROPE_ROW | {"r_name": "EUROPA"}, None)
        store.insert_object(GERMANY, GERMANY_ROW, None)
        self.assertEqual(
            store.read_object(None, EUROPE), EUROPE_ROW | {"r_name": "EUROPA"}
        )

        # delete both rows, one by delete_object, one by delete:
        store.delete_object(EUROPE, None)
        store.delete(GERMANY)
        self.assertIsNone(store.read_object(None, EUROPE))
        self.assertIsNone(store.read_object(None, GERMANY))
        self.assertEqual(open_transactions(store), [])

    def test_with_autocommit_a_refused_change_writes_nothing(self) -> None:
        """With autocommit, each change refused by a check raises ValueError, writes nothing and leaves no
        transaction open; a refused bulkload writes none of its items, also those before the refused one.
        """
        store: SchemaCheckingStore = new_store(autocommit=True)
        store.put(EUROPE, EUROPE_ROW)
        before: list[tuple[str, object]] = all_objects(store)
        asia: str = object_id("tpch", "region", (2,))

        # per change a fragment of the message of its refusal:
        refused: dict[str, tuple[Callable[[], None], str]] = {
            "insert_object of a wrong value": (
                lambda: store.insert_object(
                    asia, {"r_regionkey": 2, "r_name": 3}, None
                ),
                "r_name of tpch.region is a VARCHAR, which does not accept 3",
            ),
            "insert_object under the id of another key": (
                lambda: store.insert_object(asia, EUROPE_ROW, None),
                "has the id tpch/region/3/, not tpch/region/2/",
            ),
            "update_object": (
                lambda: store.update_object(EUROPE, EUROPE_ROW | {"r_name": 3}, None),
                "r_name of tpch.region is a VARCHAR, which does not accept 3",
            ),
            "delete_object": (
                lambda: store.delete_object("tpch/region/3/3/", None),
                "has 2 key parts",
            ),
            "put": (
                lambda: store.put(namespace_record_id("catalog"), {}),
                "namespace catalog is reserved for the catalog",
            ),
            "delete": (
                lambda: store.delete("tpch/region/3/3/"),
                "has 2 key parts",
            ),
            "bulkload": (
                lambda: store.bulkload(
                    iter(
                        [
                            (GERMANY, GERMANY_ROW),
                            (FRANCE, FRANCE_ROW | {"n_tax": "0.20"}),
                        ]
                    )
                ),
                "n_tax of tpch.nation is a DECIMAL",
            ),
        }

        # each change is refused for its own reason:
        operation: str
        change: Callable[[], None]
        message: str
        for operation, (change, message) in refused.items():
            with self.subTest(operation=operation):
                with self.assertRaisesRegex(ValueError, re.escape(message)):
                    change()

        # nothing is written, also not Germany before the refused France, and no transaction is open:
        self.assertEqual(all_objects(store), before)
        self.assertEqual(open_transactions(store), [])

    def test_an_error_of_the_store_is_passed_on_and_its_transaction_aborted(
        self,
    ) -> None:
        """With autocommit, a put of a row that exists raises DuplicateKeyError from the store; the decorator aborts
        the transaction of the put, so none stays open, and the row is unchanged."""
        store: SchemaCheckingStore = new_store(autocommit=True)
        store.put(EUROPE, EUROPE_ROW)
        before: list[tuple[str, object]] = all_objects(store)

        # the put and an insert_object without a transaction id of the same key are refused by the store:
        with self.assertRaisesRegex(DuplicateKeyError, "already exists"):
            store.put(EUROPE, EUROPE_ROW | {"r_name": "EUROPA"})
        with self.assertRaisesRegex(DuplicateKeyError, "already exists"):
            store.insert_object(EUROPE, EUROPE_ROW | {"r_name": "EUROPA"}, None)

        # no transaction is open, none keeps schemas, and the store is unchanged:
        self.assertEqual(open_transactions(store), [])
        self.assertEqual(store._schemas, {})  # pylint: disable=protected-access
        self.assertEqual(all_objects(store), before)

    def test_a_transaction_the_store_aborted_already_is_not_aborted_again(
        self,
    ) -> None:
        """With autocommit, a put of a row that a concurrent transaction is inserting makes the store abort the
        put's own transaction; the decorator passes the TransactionAbortedException on unchanged instead of
        aborting again.

        T1                          put (own transaction)
        begin
        insert Asia
                                    begin
                                    insert Asia -> TransactionAbortedException, aborted by the store
        commit
        """
        store: SchemaCheckingStore = new_store(autocommit=True)
        asia: str = object_id("tpch", "region", (2,))
        row: dict[str, Any] = {"r_regionkey": 2, "r_name": "ASIA"}

        # T1 holds a work-in-progress version of Asia:
        T1: int = store.begin_transaction()
        store.insert_object(asia, row, T1)

        # the put conflicts with it, and the store aborts the put's transaction:
        with self.assertRaisesRegex(
            TransactionAbortedException, "another transaction is currently modifying"
        ):
            store.put(asia, row | {"r_name": "ASIEN"})

        # only T1 is open, and only T1 keeps schemas:
        self.assertEqual(open_transactions(store), [T1])
        self.assertEqual(list(store._schemas), [T1])  # pylint: disable=protected-access

        # T1 commits its row:
        store.commit_transaction(T1)
        self.assertEqual(store.read_object(None, asia), row)

    def test_delete_of_a_row_that_is_not_visible_raises_key_error(self) -> None:
        """With autocommit, delete raises KeyError for a row that does not exist or is deleted already."""
        store: SchemaCheckingStore = new_store(autocommit=True)

        # a row that never existed:
        with self.assertRaises(KeyError):
            store.delete(EUROPE)

        # a row deleted already:
        store.put(EUROPE, EUROPE_ROW)
        store.delete(EUROPE)
        with self.assertRaises(KeyError):
            store.delete(EUROPE)
        self.assertEqual(open_transactions(store), [])

    def test_without_autocommit_each_change_raises_and_the_load_phase_goes_on(
        self,
    ) -> None:
        """Without autocommit, each change with the transaction id None raises RuntimeError and begins no
        transaction, so the store can still load its initial state."""
        inner: IndexedTransactionalKeyValueStore = IndexedTransactionalKeyValueStore()
        store: SchemaCheckingStore = SchemaCheckingStore(inner)
        changes: dict[str, Callable[[], None]] = {
            "insert_object": lambda: store.insert_object(EUROPE, EUROPE_ROW, None),
            "update_object": lambda: store.update_object(EUROPE, EUROPE_ROW, None),
            "delete_object": lambda: store.delete_object(EUROPE, None),
            "put": lambda: store.put(EUROPE, EUROPE_ROW),
            "delete": lambda: store.delete(EUROPE),
            "bulkload": lambda: store.bulkload(iter([(EUROPE, EUROPE_ROW)])),
        }

        # each change is refused:
        operation: str
        change: Callable[[], None]
        for operation, change in changes.items():
            with self.subTest(operation=operation):
                with self.assertRaises(RuntimeError):
                    change()

        # no transaction began, so the store still loads its initial state:
        self.assertEqual(inner.TA_id, 1)
        inner.put(namespace_record_id("tpch"), {"namespace": "tpch"})
        self.assertEqual(namespaces(store, store.begin_transaction()), ["tpch"])


class TestStoppedStore(unittest.TestCase):
    """A store stopped after a failed write to its log."""

    def _stopped_store(self) -> tuple[SchemaCheckingStore, int]:
        """Creates a store with autocommit and a log whose catalog holds region, with the committed row Africa, and
        stops it by a failed commit.

        T1                          T2
        begin
                                    begin
        insert Europe
        commit -> LogWriteFailedError

        @return: the stopped store and the id of T2, which is still open
        """
        # a store with a log whose catalog holds region, and the row Africa:
        folder: tempfile.TemporaryDirectory[str] = (
            tempfile.TemporaryDirectory()  # pylint: disable=consider-using-with
        )
        self.addCleanup(folder.cleanup)
        log: StandInLog = StandInLog(os.path.join(folder.name, "log-000001.jsonl"))
        self.addCleanup(log.close)
        store: SchemaCheckingStore = SchemaCheckingStore(
            IndexedTransactionalKeyValueStore(log=log, autocommit=True)
        )
        create_namespace(store, "tpch", None)
        create_table(store, REGION, None)
        store.put(AFRICA, AFRICA_ROW)

        # the commit of T1 fails to force its record to disk, which stops the store:
        T1: int = store.begin_transaction()
        T2: int = store.begin_transaction()
        store.insert_object(EUROPE, EUROPE_ROW, T1)
        log.flush_error = OSError("disk failed")
        with self.assertRaises(LogWriteFailedError):
            store.commit_transaction(T1)
        log.flush_error = None
        self.assertTrue(store.stopped)
        return store, T2

    def test_a_change_on_a_stopped_store_raises_log_write_failed_error_before_any_check(
        self,
    ) -> None:
        """Once the store is stopped, every change raises LogWriteFailedError, also one with an invalid id, a
        refused row or the transaction id None.

        T1                          T2
        begin
                                    begin
        insert Europe
        commit -> LogWriteFailedError
                                    every change -> LogWriteFailedError
        """
        store: SchemaCheckingStore
        T2: int
        store, T2 = self._stopped_store()

        # each change is refused for the stop, not by a check:
        changes: dict[str, Callable[[], None]] = {
            "insert_object of a valid row": lambda: store.insert_object(
                "tpch/region/4/", {"r_regionkey": 4, "r_name": "ASIA"}, T2
            ),
            "insert_object of an invalid id": lambda: store.insert_object(
                "nowhere", {}, T2
            ),
            "insert_object of a refused row": lambda: store.insert_object(
                EUROPE, {"r_regionkey": "3"}, T2
            ),
            "insert_object of a catalog record": lambda: store.insert_object(
                namespace_record_id("catalog"), {}, T2
            ),
            "update_object of a catalog record": lambda: store.update_object(
                namespace_record_id("tpch"), {}, T2
            ),
            "delete_object of an unknown table": lambda: store.delete_object(
                "tpch/regions/3/", T2
            ),
            "insert_object without a transaction id": lambda: store.insert_object(
                "nowhere", {}, None
            ),
            "update_object without a transaction id": lambda: store.update_object(
                "nowhere", {}, None
            ),
            "delete_object without a transaction id": lambda: store.delete_object(
                "nowhere", None
            ),
        }
        operation: str
        change: Callable[[], None]
        for operation, change in changes.items():
            with self.subTest(operation=operation):
                with self.assertRaises(LogWriteFailedError):
                    change()

    def test_put_delete_and_bulkload_on_a_stopped_store_raise_and_write_nothing(
        self,
    ) -> None:
        """With autocommit, put, delete and bulkload on a stopped store raise LogWriteFailedError, as the store
        refuses to begin their transaction, and write nothing."""
        store: SchemaCheckingStore
        store, _ = self._stopped_store()
        size: int = store.size()
        next_TA_id: int = store.store.TA_id
        africa_versions: int = len(store.store.key_value_store[AFRICA].committed)
        changes: dict[str, Callable[[], None]] = {
            "put of a valid row": lambda: store.put(
                "tpch/region/4/", {"r_regionkey": 4, "r_name": "ASIA"}
            ),
            "delete of a committed row": lambda: store.delete(AFRICA),
            "bulkload of a valid row": lambda: store.bulkload(
                iter([("tpch/region/4/", {"r_regionkey": 4, "r_name": "ASIA"})])
            ),
        }

        # each change is refused for the stop:
        operation: str
        change: Callable[[], None]
        for operation, change in changes.items():
            with self.subTest(operation=operation):
                with self.assertRaisesRegex(
                    LogWriteFailedError, "the store is stopped"
                ):
                    change()

        # no transaction began, no object was added, and Africa has no new version and no pending delete:
        self.assertEqual(store.store.TA_id, next_TA_id)
        self.assertEqual(store.size(), size)
        self.assertEqual(
            len(store.store.key_value_store[AFRICA].committed), africa_versions
        )
        self.assertIsNone(store.store.key_value_store[AFRICA].wip)


class TestForwarding(unittest.TestCase):
    """Reads, indexes and settings are those of the decorated store."""

    def test_reads_and_settings_are_those_of_the_store(self) -> None:
        """read_objects with prefix and where, read_object, get, size, show_transaction_dictionary and the
        properties autocommit, isolation_level and stopped give what the store gives."""
        inner: IndexedTransactionalKeyValueStore = IndexedTransactionalKeyValueStore(
            isolation_level="snapshot isolation", autocommit=True
        )
        store: SchemaCheckingStore = SchemaCheckingStore(inner)
        create_namespace(store, "tpch", None)
        create_table(store, REGION, None)
        store.put(EUROPE, EUROPE_ROW)
        TA_id: int = store.begin_transaction()

        # the settings:
        self.assertEqual(
            (store.autocommit, store.isolation_level, store.stopped),
            (True, "snapshot isolation", False),
        )

        # the reads, in the open transaction and without one:
        prefix: str = table_prefix("tpch", "region")
        self.assertEqual(
            store.read_objects(TA_id, prefix=prefix), [(EUROPE, EUROPE_ROW)]
        )
        self.assertEqual(
            store.read_objects(TA_id, where=FalseClause(), prefix=prefix), []
        )
        self.assertEqual(store.read_object(TA_id, EUROPE), EUROPE_ROW)
        self.assertEqual(list(store.get(EUROPE)), [EUROPE_ROW])
        self.assertEqual(store.size(), inner.size())

        # the transaction dictionary is printed as the store prints it:
        printed: io.StringIO = io.StringIO()
        with redirect_stdout(printed):
            store.show_transaction_dictionary()
        expected: io.StringIO = io.StringIO()
        with redirect_stdout(expected):
            inner.show_transaction_dictionary()
        self.assertEqual(printed.getvalue(), expected.getvalue())
        store.commit_transaction(TA_id)

    def test_indexes_are_created_and_dropped_in_the_store(self) -> None:
        """create_index, get_suitable_indexes and drop_index act on the indexes of the store."""
        inner: IndexedTransactionalKeyValueStore = IndexedTransactionalKeyValueStore()
        store: SchemaCheckingStore = SchemaCheckingStore(inner)

        # an index created through the decorator is one of the store:
        store.create_index("r_name_idx", "r_name", "=")
        self.assertEqual(
            [
                (properties.attribute, properties.operator)
                for properties in store.get_suitable_indexes("r_name", "=")
            ],
            [("r_name", "=")],
        )
        self.assertIn("r_name_idx", inner.indexes_by_name)

        # dropped through the decorator, it is gone from the store:
        store.drop_index("r_name_idx")
        self.assertEqual(list(store.get_suitable_indexes("r_name", "=")), [])
        self.assertNotIn("r_name_idx", inner.indexes_by_name)


if __name__ == "__main__":
    unittest.main()
