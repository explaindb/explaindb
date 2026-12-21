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
"""The shop: three small sample tables (nation, customer, orders) for the tests, the SQL shell and its demo."""

import dataclasses
from typing import Any

import duckdb

from system.catalog import catalog
from system.catalog.schema import Column, PrimaryKey, TableSchema
from system.catalog.schema_checking_store import SchemaCheckingStore
from system.catalog.types import DATE, INT, VARCHAR, decimal
from system.stores.keys import object_id

#: the schema of shop.nation:
NATION: TableSchema = TableSchema(
    "shop", "nation", (Column("id", INT), Column("name", VARCHAR)), PrimaryKey(("id",))
)

#: the schema of shop.customer:
CUSTOMER: TableSchema = TableSchema(
    "shop",
    "customer",
    (Column("id", INT), Column("name", VARCHAR), Column("nation_id", INT)),
    PrimaryKey(("id",)),
)

#: the schema of shop.orders:
ORDERS: TableSchema = TableSchema(
    "shop",
    "orders",
    (
        Column("id", INT),
        Column("customer_id", INT),
        Column("order_date", DATE),
        Column("total", decimal(15, 2)),
    ),
    PrimaryKey(("id",)),
)

#: the sample rows of the shop tables, as SQL values:
ROWS: dict[str, list[str]] = {
    "nation": ["(1, 'SPAIN')", "(2, 'PORTUGAL')", "(3, 'ITALY')"],
    "customer": [
        "(1, 'Ada', 1)",
        "(2, 'Bob', 2)",
        "(3, 'Cy', 1)",
        "(4, 'Dee', 3)",
        "(5, 'O''Neil', 2)",
        "(6, 'A\\B', 3)",
    ],
    "orders": [
        "(1, 1, DATE '2023-12-31', 1.49)",
        "(2, 1, DATE '2024-01-01', 1.50)",
        "(3, 2, DATE '2024-06-01', 10.00)",
        "(4, 3, DATE '2024-12-31', 0.25)",
        "(5, 4, DATE '2025-01-01', 99.99)",
        "(7, 2, DATE '2024-03-15', 5.00)",
        "(8, 4, DATE '2024-02-01', 0.10)",
    ],
}


def shop_connection() -> duckdb.DuckDBPyConnection:
    """An in-memory DuckDB database with the shop tables and their sample rows.

    @return: the connection; the caller closes it
    """
    connection: duckdb.DuckDBPyConnection = duckdb.connect(":memory:")
    connection.execute("CREATE TABLE nation (id INTEGER, name VARCHAR)")
    connection.execute(
        "CREATE TABLE customer (id INTEGER, name VARCHAR, nation_id INTEGER)"
    )
    connection.execute(
        "CREATE TABLE orders (id INTEGER, customer_id INTEGER, order_date DATE, "
        "total DECIMAL(15, 2))"
    )
    for table, rows in ROWS.items():
        connection.execute(f"INSERT INTO {table} VALUES {', '.join(rows)}")
    return connection


def load_shop(store: SchemaCheckingStore, TA_id: int, namespace: str = "shop") -> None:
    """Loads the shop tables with their sample rows into a new namespace of a schema-checking store, in the caller's
    transaction.

    The rows are those of :func:`shop_connection`, as DuckDB reads them back, so their values have DuckDB's types
    (``int``, ``str``, ``datetime.date``, ``decimal.Decimal``). This function neither begins, commits nor aborts the
    transaction.

    @param store: the schema-checking store
    @param TA_id: the id of the caller's open transaction
    @param namespace: the new namespace, ``shop`` by default
    """
    connection: duckdb.DuckDBPyConnection = shop_connection()
    try:
        catalog.create_namespace(store, namespace, TA_id)
        for schema in (NATION, CUSTOMER, ORDERS):
            table: TableSchema = dataclasses.replace(schema, namespace=namespace)
            catalog.create_table(store, table, TA_id)
            result: duckdb.DuckDBPyConnection = connection.execute(
                f"SELECT * FROM {schema.name}"
            )
            names: list[str] = [column[0] for column in result.description or []]
            for values in result.fetchall():
                row: dict[str, Any] = dict(zip(names, values))
                store.insert_object(
                    object_id(namespace, schema.name, table.primary_key.key_of(row)),
                    row,
                    TA_id,
                )
    finally:
        connection.close()
