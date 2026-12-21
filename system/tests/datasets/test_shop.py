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
# Test modules use self-documenting method/class names, so pylint's naming and
# docstring checks are relaxed here.
# pylint: disable=invalid-name,missing-class-docstring,missing-function-docstring
"""Tests for the shop sample tables in ``system/datasets/shop.py``."""

import datetime
import unittest
from decimal import Decimal

from system.catalog import catalog
from system.catalog.schema_checking_store import SchemaCheckingStore
from system.datasets.shop import ROWS, load_shop, shop_connection
from system.stores.IndexedMVCC import IndexedTransactionalKeyValueStore
from system.stores.keys import object_id


class ShopTest(unittest.TestCase):
    """The sample tables in DuckDB and loaded into a store."""

    def test_duckdb_holds_every_sample_row(self) -> None:
        """The DuckDB database has the three tables with all rows of :data:`ROWS`."""
        connection = shop_connection()
        try:
            for table, rows in ROWS.items():
                with self.subTest(table=table):
                    (count,) = connection.execute(
                        f"SELECT count(*) FROM {table}"
                    ).fetchone() or (None,)
                    self.assertEqual(count, len(rows))
        finally:
            connection.close()

    def test_load_into_a_namespace_of_the_callers_transaction(self) -> None:
        """The tables appear in the given namespace with DuckDB's values once the caller commits."""
        store: SchemaCheckingStore = SchemaCheckingStore(
            IndexedTransactionalKeyValueStore(autocommit=True)
        )

        # load into the namespace demo; another transaction sees nothing before the commit:
        TA_id: int = store.begin_transaction()
        load_shop(store, TA_id, "demo")
        other: int = store.begin_transaction()
        self.assertEqual(catalog.namespaces(store, other), [])
        store.abort_transaction(other)
        store.commit_transaction(TA_id)

        # after the commit, the three tables and their rows with DuckDB's types are there:
        self.assertEqual(
            catalog.tables(store, "demo", None), ["customer", "nation", "orders"]
        )
        self.assertEqual(
            store.read_object(None, object_id("demo", "orders", (5,))),
            {
                "id": 5,
                "customer_id": 4,
                "order_date": datetime.date(2025, 1, 1),
                "total": Decimal("99.99"),
            },
        )
        self.assertEqual(
            store.read_object(None, object_id("demo", "customer", (5,))),
            {"id": 5, "name": "O'Neil", "nation_id": 2},
        )


if __name__ == "__main__":
    unittest.main()
