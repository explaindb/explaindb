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
"""Tests for the helpers that create and list namespaces and tables in ``system/catalog/catalog.py``."""

import unittest
from collections.abc import Callable

from system.catalog.catalog import (
    create_namespace,
    create_table,
    namespaces,
    table,
    tables,
)
from system.catalog.schema import Column, ForeignKey, PrimaryKey, TableSchema
from system.catalog.schema_checking_store import SchemaCheckingStore
from system.catalog.types import INT, VARCHAR
from system.stores.IndexedMVCC import IndexedTransactionalKeyValueStore
from system.tests.catalog.test_schema_checking_store import open_transactions

# a table of TPC-H, shortened to two columns:
REGION: TableSchema = TableSchema(
    "tpch",
    "region",
    (Column("r_regionkey", INT), Column("r_name", VARCHAR)),
    PrimaryKey(("r_regionkey",)),
)

# a table whose foreign key names its own primary key: an employee names their manager:
EMPLOYEE: TableSchema = TableSchema(
    "hr",
    "employee",
    (Column("e_id", INT), Column("e_manager", INT)),
    PrimaryKey(("e_id",)),
    (ForeignKey(("e_manager",), "hr", "employee", ("e_id",)),),
)


class TestCatalog(unittest.TestCase):

    def test_created_namespaces_and_tables_are_listed_and_their_schemas_returned(
        self,
    ) -> None:
        """Namespaces and tables created through the helpers are listed sorted, and a table's schema is returned
        as it was created."""
        store: SchemaCheckingStore = SchemaCheckingStore(
            IndexedTransactionalKeyValueStore()
        )
        TA_id: int = store.begin_transaction()

        # two namespaces, each with one table; employee references itself:
        create_namespace(store, "tpch", TA_id)
        create_namespace(store, "hr", TA_id)
        create_table(store, REGION, TA_id)
        create_table(store, EMPLOYEE, TA_id)
        store.commit_transaction(TA_id)

        # a new transaction lists them sorted and reads the schemas back:
        TA_id = store.begin_transaction()
        self.assertEqual(namespaces(store, TA_id), ["hr", "tpch"])
        self.assertEqual(tables(store, "tpch", TA_id), ["region"])
        self.assertEqual(tables(store, "hr", TA_id), ["employee"])
        self.assertEqual(table(store, "tpch", "region", TA_id), REGION)
        self.assertEqual(table(store, "hr", "employee", TA_id), EMPLOYEE)

        # a table that does not exist has no schema:
        self.assertIsNone(table(store, "tpch", "nation", TA_id))
        store.commit_transaction(TA_id)

    def test_helpers_run_without_a_transaction_id_with_autocommit(self) -> None:
        """With autocommit, the helpers run without a transaction id, each call in a transaction of its own that
        ends with the call."""
        store: SchemaCheckingStore = SchemaCheckingStore(
            IndexedTransactionalKeyValueStore(autocommit=True)
        )

        # create a namespace and a table, each in a transaction of its own:
        create_namespace(store, "tpch", None)
        create_table(store, REGION, None)

        # the reads without a transaction id see both:
        self.assertEqual(namespaces(store, None), ["tpch"])
        self.assertEqual(tables(store, "tpch", None), ["region"])
        self.assertEqual(table(store, "tpch", "region", None), REGION)

        # no transaction stays open:
        self.assertEqual(open_transactions(store), [])

    def test_malformed_names_are_refused_with_value_error(self) -> None:
        """create_namespace, table and tables refuse a name that does not match ``[a-z_][a-z0-9_]*`` with
        ValueError, and create_namespace refuses the namespace catalog."""
        store: SchemaCheckingStore = SchemaCheckingStore(
            IndexedTransactionalKeyValueStore()
        )
        TA_id: int = store.begin_transaction()
        calls: dict[str, Callable[[], object]] = {
            "create_namespace with a capital": lambda: create_namespace(
                store, "TPCH", TA_id
            ),
            "create_namespace with a slash": lambda: create_namespace(
                store, "tp/ch", TA_id
            ),
            "create_namespace of catalog": lambda: create_namespace(
                store, "catalog", TA_id
            ),
            "table with a malformed namespace": lambda: table(
                store, "tp-ch", "region", TA_id
            ),
            "table with a malformed table name": lambda: table(
                store, "tpch", "1region", TA_id
            ),
            "tables with an empty namespace": lambda: tables(store, "", TA_id),
        }

        # each call is refused:
        case: str
        call: Callable[[], object]
        for case, call in calls.items():
            with self.subTest(case=case):
                with self.assertRaises(ValueError):
                    call()

        # no namespace was created:
        self.assertEqual(namespaces(store, TA_id), [])
        store.commit_transaction(TA_id)

    def test_namespaces_and_tables_are_listed_sorted_and_per_namespace(
        self,
    ) -> None:
        """namespaces and tables list their names sorted; tables lists only those of its namespace, also if another
        namespace's name starts with it, and nothing for the namespace catalog or one that does not exist.
        """
        store: SchemaCheckingStore = SchemaCheckingStore(
            IndexedTransactionalKeyValueStore()
        )
        TA_id: int = store.begin_transaction()

        # namespaces tpch_x and tpch, created out of order, with tables created out of order:
        create_namespace(store, "tpch_x", TA_id)
        create_namespace(store, "tpch", TA_id)
        for namespace, name in [
            ("tpch", "region"),
            ("tpch", "nation"),
            ("tpch_x", "customer"),
        ]:
            create_table(
                store,
                TableSchema(namespace, name, (Column("id", INT),), PrimaryKey(("id",))),
                TA_id,
            )
        store.commit_transaction(TA_id)

        # a new transaction lists them sorted and per namespace:
        TA_id = store.begin_transaction()
        self.assertEqual(namespaces(store, TA_id), ["tpch", "tpch_x"])
        self.assertEqual(tables(store, "tpch", TA_id), ["nation", "region"])
        self.assertEqual(tables(store, "tpch_x", TA_id), ["customer"])

        # the namespace catalog and a missing namespace have no tables:
        self.assertEqual(tables(store, "catalog", TA_id), [])
        self.assertEqual(tables(store, "hr", TA_id), [])
        self.assertIsNone(table(store, "hr", "region", TA_id))
        store.commit_transaction(TA_id)


if __name__ == "__main__":
    unittest.main()
