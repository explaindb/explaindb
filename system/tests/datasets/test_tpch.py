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
"""Tests for loading TPC-H from DuckDB into a schema-checking store in ``system/datasets/tpch.py``."""

import contextlib
import datetime
import functools
import math
import os
import unittest
from collections.abc import Iterator
from decimal import Decimal
from typing import Any
from unittest import mock

import duckdb

from system.catalog import catalog
from system.catalog.schema import Column, ForeignKey, PrimaryKey, TableSchema
from system.catalog.schema_checking_store import SchemaCheckingStore
from system.catalog.types import DATE, INT, VARCHAR, decimal
from system.datasets import tpch
from system.datasets.tpch import column_type_of, load_tpch
from system.stores.IndexedMVCC import IndexedTransactionalKeyValueStore
from system.stores.keys import object_id, table_prefix
from system.stores.MVCC import TransactionAbortedException

#: the row counts of the eight TPC-H tables at scale factor 0.01:
ROW_COUNTS: dict[str, int] = {
    "lineitem": 60175,
    "orders": 15000,
    "partsupp": 8000,
    "part": 2000,
    "customer": 1500,
    "supplier": 100,
    "nation": 25,
    "region": 5,
}

#: the number of columns of each TPC-H table, 61 in total:
COLUMN_COUNTS: dict[str, int] = {
    "region": 3,
    "nation": 4,
    "supplier": 7,
    "customer": 8,
    "part": 9,
    "partsupp": 5,
    "orders": 9,
    "lineitem": 16,
}

#: the primary key of each TPC-H table:
PRIMARY_KEYS: dict[str, tuple[str, ...]] = {
    "region": ("r_regionkey",),
    "nation": ("n_nationkey",),
    "supplier": ("s_suppkey",),
    "customer": ("c_custkey",),
    "part": ("p_partkey",),
    "partsupp": ("ps_partkey", "ps_suppkey"),
    "orders": ("o_orderkey",),
    "lineitem": ("l_orderkey", "l_linenumber"),
}

#: the foreign keys of each TPC-H table as (columns, target table, target columns), without their namespace:
FOREIGN_KEYS: dict[str, set[tuple[tuple[str, ...], str, tuple[str, ...]]]] = {
    "region": set(),
    "nation": {(("n_regionkey",), "region", ("r_regionkey",))},
    "supplier": {(("s_nationkey",), "nation", ("n_nationkey",))},
    "customer": {(("c_nationkey",), "nation", ("n_nationkey",))},
    "part": set(),
    "partsupp": {
        (("ps_partkey",), "part", ("p_partkey",)),
        (("ps_suppkey",), "supplier", ("s_suppkey",)),
    },
    "orders": {(("o_custkey",), "customer", ("c_custkey",))},
    "lineitem": {
        (("l_orderkey",), "orders", ("o_orderkey",)),
        (("l_partkey", "l_suppkey"), "partsupp", ("ps_partkey", "ps_suppkey")),
        (("l_partkey",), "part", ("p_partkey",)),
        (("l_suppkey",), "supplier", ("s_suppkey",)),
    },
}

#: the DECIMAL columns of the tables beside lineitem that have any, all DECIMAL(15,2) in TPC-H:
DECIMAL_COLUMNS: dict[str, tuple[str, ...]] = {
    "supplier": ("s_acctbal",),
    "customer": ("c_acctbal",),
    "part": ("p_retailprice",),
    "partsupp": ("ps_supplycost",),
    "orders": ("o_totalprice",),
}

#: the orders (and their lineitems) a shrunk TPC-H keeps: 103 orders and 410 lineitems at scale factor 0.01:
SHRUNK_ORDERS: int = 400


def in_ci() -> bool:
    """Tells whether the tests run in CI, where a missing DuckDB extension ``tpch`` is an error, not a skip.

    @return: True if the environment variable ``CI`` is set to anything but empty, ``0`` or ``false``
    """
    return os.environ.get("CI", "") not in ("", "0", "false")


@functools.cache
def tpch_load_error() -> duckdb.Error | None:
    """Probes once per test run whether a fresh DuckDB connection can execute ``LOAD tpch``.

    @return: None if it can, else DuckDB's error
    """
    connection: duckdb.DuckDBPyConnection = duckdb.connect(":memory:")
    try:
        connection.execute("LOAD tpch")
    except duckdb.Error as error:
        return error
    finally:
        connection.close()
    return None


def skip_unless_tpch_loads() -> None:
    """Skips the calling test outside CI if DuckDB cannot execute ``LOAD tpch``.

    @raise unittest.SkipTest: outside CI, if ``LOAD tpch`` fails
    @raise duckdb.Error: in CI, if ``LOAD tpch`` fails
    """
    error: duckdb.Error | None = tpch_load_error()
    if error is None:
        return
    if in_ci():
        raise error
    raise unittest.SkipTest(f"DuckDB cannot load tpch: {error}") from error


def generate_tpch_or_skip(scale_factor: float = 0.01) -> duckdb.DuckDBPyConnection:
    """Generates TPC-H in DuckDB, or skips the calling test outside CI if ``LOAD tpch`` fails.

    Any other error, e.g. of ``dbgen``, is no skip and stands.

    @param scale_factor: the scale factor of ``dbgen``
    @return: the connection, which the caller closes
    @raise unittest.SkipTest: outside CI, if ``LOAD tpch`` fails
    @raise duckdb.Error: in CI, if ``LOAD tpch`` fails, and whenever ``dbgen`` fails
    """
    skip_unless_tpch_loads()
    return tpch.generate_tpch(scale_factor)


@contextlib.contextmanager
def kept_connections(
    shrink: bool = False,
) -> Iterator[list[duckdb.DuckDBPyConnection]]:
    """Patches ``tpch.generate_tpch`` so that it keeps every connection it returns, optionally with fewer orders.

    @param shrink: if True, each generated DuckDB keeps only the orders with a key up to ``SHRUNK_ORDERS`` and their
        lineitems, so that a load at scale factor 0.01 writes about 12,000 instead of 87,000 rows
    @return: the list the connections are appended to, in the order they were generated
    """
    generate: Any = tpch.generate_tpch
    connections: list[duckdb.DuckDBPyConnection] = []

    def generate_and_keep(scale_factor: float) -> duckdb.DuckDBPyConnection:
        """Generates TPC-H like ``generate_tpch``, shrinks it if asked to and keeps the connection."""
        connection: duckdb.DuckDBPyConnection = generate(scale_factor)
        if shrink:
            connection.execute(
                f"DELETE FROM lineitem WHERE l_orderkey > {SHRUNK_ORDERS}"
            )
            connection.execute(f"DELETE FROM orders WHERE o_orderkey > {SHRUNK_ORDERS}")
        connections.append(connection)
        return connection

    with mock.patch.object(tpch, "generate_tpch", generate_and_keep):
        yield connections


def is_closed(connection: duckdb.DuckDBPyConnection) -> bool:
    """Tells whether a DuckDB connection is closed.

    @param connection: the connection
    @return: True if a query on it raises duckdb.ConnectionException
    """
    try:
        connection.execute("SELECT 1")
    except duckdb.ConnectionException:
        return True
    return False


def entries_with_versions(store: SchemaCheckingStore) -> list[str]:
    """Returns the ids of the store's entries that have a committed or a pending version.

    An aborted insert leaves an empty entry behind, which is not listed.

    @param store: the schema-checking store
    @return: the ids, in the order of the store
    """
    return [
        key
        for key, entry in store.store.key_value_store.items()
        if entry.committed or entry.wip is not None
    ]


def duckdb_rows(connection: duckdb.DuckDBPyConnection, sql: str) -> list[dict]:
    """Runs a query in DuckDB and returns its rows as dicts from column name to value.

    @param connection: the DuckDB connection
    @param sql: the query
    @return: the rows, in the order of the query
    """
    result: duckdb.DuckDBPyConnection = connection.execute(sql)
    names: list[str] = [column[0] for column in result.description or []]
    return [dict(zip(names, values)) for values in result.fetchall()]


def foreign_key_tuples(
    schema: TableSchema,
) -> set[tuple[tuple[str, ...], str, str, tuple[str, ...]]]:
    """Returns the foreign keys of a schema as (columns, target namespace, target table, target columns).

    @param schema: the schema read back from the catalog
    @return: the foreign keys
    """
    return {
        (
            foreign_key.columns,
            foreign_key.target_namespace,
            foreign_key.target_table,
            foreign_key.target_columns,
        )
        for foreign_key in schema.foreign_keys
    }


def expected_foreign_keys(
    table: str, namespace: str
) -> set[tuple[tuple[str, ...], str, str, tuple[str, ...]]]:
    """Returns the foreign keys TPC-H declares for a table, as ``foreign_key_tuples`` gives them.

    @param table: the TPC-H table
    @param namespace: the namespace every target lies in
    @return: the foreign keys
    """
    return {
        (columns, namespace, target_table, target_columns)
        for columns, target_table, target_columns in FOREIGN_KEYS[table]
    }


class TestColumnTypeOf(unittest.TestCase):

    def test_duckdb_types_of_tpch_map_to_column_types(self) -> None:
        """The DuckDB types of TPC-H map to the column types of the catalog: INTEGER and BIGINT to INT, DATE,
        VARCHAR and DECIMAL(p,s) to themselves."""
        cases: dict[str, object] = {
            "INTEGER": INT,
            "BIGINT": INT,
            "DATE": DATE,
            "VARCHAR": VARCHAR,
            "DECIMAL(15,2)": decimal(15, 2),
            "DECIMAL(9,0)": decimal(9, 0),
            "DECIMAL(18,4)": decimal(18, 4),
        }

        # each DuckDB type maps to its column type:
        duckdb_type: str
        expected: object
        for duckdb_type, expected in cases.items():
            with self.subTest(duckdb_type=duckdb_type):
                self.assertEqual(column_type_of(duckdb_type), expected)

    def test_other_duckdb_types_and_non_strings_are_refused(self) -> None:
        """Any other DuckDB type, a lowercase or partial DECIMAL, an empty name and a name that is no str raise
        ValueError.

        Would catch a mapping that guesses a type, e.g. DOUBLE to DECIMAL or DECIMAL(15) to DECIMAL(15,0).
        """
        cases: list[Any] = [
            "DOUBLE",
            "TIMESTAMP",
            "DECIMAL(15)",
            "decimal(15,2)",
            "DECIMAL(15, 2)",
            "integer",
            "",
            None,
            5,
        ]
        duckdb_type: Any
        for duckdb_type in cases:
            with self.subTest(duckdb_type=duckdb_type):
                with self.assertRaises(ValueError):
                    column_type_of(duckdb_type)

    def test_decimal_with_non_ascii_digits_or_impossible_scale_is_refused(
        self,
    ) -> None:
        """A DECIMAL with Arabic-Indic digits raises ValueError as no DuckDB type; one whose scale exceeds its
        precision or whose precision is 0 raises the ValueError of ``decimal``.

        Would catch a pattern with ``\\d``, which matches any Unicode digit and lets ``int`` read ``١٥`` as 15.
        """
        # digits other than ASCII are no DuckDB type:
        with self.assertRaisesRegex(ValueError, "has no column type"):
            column_type_of("DECIMAL(١٥,٢)")

        # a well-formed name with an impossible precision or scale is refused by decimal():
        duckdb_type: str
        for duckdb_type in ("DECIMAL(2,5)", "DECIMAL(0,0)"):
            with self.subTest(duckdb_type=duckdb_type):
                with self.assertRaisesRegex(ValueError, "needs 1 <= precision"):
                    column_type_of(duckdb_type)


class TestScaleFactor(unittest.TestCase):
    """generate_tpch and load_tpch accept a finite int or float of at least 0.01 as scale factor, and generate_tpch
    hands it on to dbgen."""

    #: scale factors both functions refuse:
    REFUSED: tuple[Any, ...] = (
        True,
        0,
        -1,
        0.005,
        math.nan,
        math.inf,
        10**400,
        "0.01",
    )

    def test_an_int_scale_factor_is_accepted_as_float(self) -> None:
        """The check returns an int scale factor 1 as the float 1.0 and the smallest one, 0.01, unchanged.

        Would catch a check that accepts only floats, so that ``scale_factor=1`` would be refused.
        """
        value: float = tpch._check_scale_factor(1)
        self.assertEqual(value, 1.0)
        self.assertIs(type(value), float)
        self.assertEqual(tpch._check_scale_factor(tpch.MIN_SCALE_FACTOR), 0.01)

    def test_generate_tpch_refuses_bad_scale_factors_before_connecting(self) -> None:
        """generate_tpch raises ValueError for True, 0, -1, 0.005, NaN, infinity, 10**400 and "0.01" without
        opening a DuckDB connection.

        Would catch a factor that reaches the SQL text of dbgen unchecked, and 10**400 escaping as OverflowError.
        """
        scale_factor: Any
        for scale_factor in self.REFUSED:
            with self.subTest(scale_factor=scale_factor):
                with mock.patch.object(tpch.duckdb, "connect") as connect:
                    with self.assertRaises(ValueError):
                        tpch.generate_tpch(scale_factor)
                connect.assert_not_called()

    def test_scale_factor_0_02_reaches_dbgen(self) -> None:
        """generate_tpch at scale factor 0.02 gives as many lineitems as DuckDB's own dbgen at 0.02, which differs
        from the 60,175 at 0.01.

        Would catch a generate_tpch that ignores its scale factor and always generates 0.01.
        """
        connection: duckdb.DuckDBPyConnection = generate_tpch_or_skip(0.02)
        actual: Any = connection.execute("SELECT COUNT(*) FROM lineitem").fetchone()
        connection.close()

        # DuckDB's own dbgen at 0.02, called directly:
        reference: duckdb.DuckDBPyConnection = duckdb.connect(":memory:")
        reference.execute("LOAD tpch")
        reference.execute("CALL dbgen(sf = 0.02)")
        expected: Any = reference.execute("SELECT COUNT(*) FROM lineitem").fetchone()
        reference.close()
        self.assertEqual(actual, expected)
        self.assertNotEqual(actual, (ROW_COUNTS["lineitem"],))

    def test_load_tpch_at_scale_factor_0_02_holds_its_part_count(self) -> None:
        """load_tpch at scale factor 0.02 writes 4,000 rows of part, twice as many as at 0.01.

        Would catch a load that does not hand its scale factor on to generate_tpch.
        """
        skip_unless_tpch_loads()
        store: SchemaCheckingStore = SchemaCheckingStore(
            IndexedTransactionalKeyValueStore()
        )

        # load a shrunk TPC-H at 0.02 (part is not shrunk):
        TA_id: int = store.begin_transaction()
        with kept_connections(shrink=True):
            load_tpch(store, TA_id, scale_factor=0.02)
        store.commit_transaction(TA_id)

        # count the parts:
        TA_id = store.begin_transaction()
        self.assertEqual(
            len(store.read_objects(TA_id, prefix=table_prefix("tpch", "part"))),
            2 * ROW_COUNTS["part"],
        )
        store.commit_transaction(TA_id)


class TestSkipOutsideCi(unittest.TestCase):
    """The TPC-H test classes skip outside CI if DuckDB cannot load ``tpch``, and fail in CI."""

    def test_in_ci_reads_the_variable_ci(self) -> None:
        """``CI`` counts as set unless it is missing, empty, ``0`` or ``false``.

        Would catch a check that takes ``CI=false`` (as some runners set it) for CI.
        """
        cases: dict[str | None, bool] = {
            None: False,
            "": False,
            "0": False,
            "false": False,
            "true": True,
            "1": True,
        }
        value: str | None
        expected: bool
        for value, expected in cases.items():
            with self.subTest(CI=value):
                # set or remove CI for this case only:
                environment: dict[str, str] = {
                    key: item for key, item in os.environ.items() if key != "CI"
                }
                if value is not None:
                    environment["CI"] = value
                with mock.patch.dict(os.environ, environment, clear=True):
                    self.assertEqual(in_ci(), expected)

    def test_failing_load_tpch_skips_outside_ci_and_raises_in_ci(self) -> None:
        """If ``LOAD tpch`` fails, generate_tpch_or_skip raises SkipTest outside CI and DuckDB's error in CI, both
        without generating anything.

        Would catch CI silently losing the TPC-H tests when the extension is missing from DuckDB's wheel.
        """
        failure: duckdb.Error = duckdb.IOException("extension tpch not found")
        with mock.patch(f"{__name__}.tpch_load_error", return_value=failure):
            with mock.patch.object(tpch, "generate_tpch") as generate:
                # outside CI, the test is skipped:
                with mock.patch.dict(os.environ, {"CI": ""}):
                    with self.assertRaises(unittest.SkipTest):
                        generate_tpch_or_skip()

                # in CI, the error of DuckDB stands:
                with mock.patch.dict(os.environ, {"CI": "true"}):
                    with self.assertRaises(duckdb.IOException):
                        generate_tpch_or_skip()
        generate.assert_not_called()

    def test_failing_dbgen_is_no_skip(self) -> None:
        """If ``LOAD tpch`` works but generating TPC-H fails, generate_tpch_or_skip raises DuckDB's error outside
        CI as well.

        Would catch a broken dbgen call hidden as a skipped test on a developer's machine.
        """
        failure: duckdb.Error = duckdb.InvalidInputException("dbgen failed")
        with mock.patch(f"{__name__}.tpch_load_error", return_value=None):
            with mock.patch.object(tpch, "generate_tpch", side_effect=failure):
                with mock.patch.dict(os.environ, {"CI": ""}):
                    with self.assertRaisesRegex(
                        duckdb.InvalidInputException, "dbgen failed"
                    ):
                        generate_tpch_or_skip()


class TestLoadTpch(unittest.TestCase):
    """Loads TPC-H at scale factor 0.01 into a schema-checking store, once into the namespace tpch and once into
    bench, and checks what the store holds."""

    store: SchemaCheckingStore
    duckdb_connection: duckdb.DuckDBPyConnection
    load_connections: list[duckdb.DuckDBPyConnection]
    rows: dict[str, list[dict]]

    @classmethod
    def setUpClass(cls) -> None:
        """Generates a DuckDB with TPC-H to compare against, and loads TPC-H into a new store twice, each time in
        one transaction: into the namespaces tpch and bench.

        Skips the class outside CI if DuckDB cannot load its extension ``tpch``; in CI, the error stands. Keeps the
        connections that load_tpch opened, and the rows of every table of tpch.
        """
        # a DuckDB of its own to compare against; without the extension tpch, skip outside CI:
        cls.duckdb_connection = generate_tpch_or_skip()

        # load TPC-H into tpch and into bench, one transaction each, and keep the connections of DuckDB:
        cls.store = SchemaCheckingStore(IndexedTransactionalKeyValueStore())
        namespace: str
        with kept_connections() as cls.load_connections:
            for namespace in ("tpch", "bench"):
                TA_id: int = cls.store.begin_transaction()
                load_tpch(cls.store, TA_id, namespace)
                cls.store.commit_transaction(TA_id)

        # the rows of every table of tpch, read once:
        TA_id = cls.store.begin_transaction()
        cls.rows = {
            table: [
                row
                for _, row in cls.store.read_objects(
                    TA_id, prefix=table_prefix("tpch", table)
                )
                if isinstance(row, dict)
            ]
            for table in ROW_COUNTS
        }
        cls.store.commit_transaction(TA_id)

    @classmethod
    def tearDownClass(cls) -> None:
        """Closes the DuckDB connection."""
        cls.duckdb_connection.close()

    def test_every_table_has_the_row_count_of_tpch(self) -> None:
        """Each of the eight tables holds as many rows as TPC-H at scale factor 0.01 has, e.g. 60,175 for
        lineitem."""
        # count the rows of each table:
        table: str
        count: int
        for table, count in ROW_COUNTS.items():
            with self.subTest(table=table):
                self.assertEqual(len(self.rows[table]), count)

    def test_catalog_lists_the_eight_tables(self) -> None:
        """The catalog lists the eight TPC-H tables in the namespace tpch, sorted."""
        TA_id: int = self.store.begin_transaction()
        self.assertEqual(catalog.tables(self.store, "tpch", TA_id), sorted(ROW_COUNTS))
        self.store.commit_transaction(TA_id)

    def test_catalog_holds_columns_and_keys_of_every_table(self) -> None:
        """Read back in a new transaction, the catalog holds 61 columns in total, named as in DuckDB, the primary
        key of every table and every foreign key, each pointing into the namespace tpch.

        Would catch a missing or wrong key, e.g. the composite lineitem (l_partkey, l_suppkey) -> partsupp, and a
        foreign key that points into a hard-coded namespace.
        """
        TA_id: int = self.store.begin_transaction()
        schemas: dict[str, TableSchema | None] = {
            table: catalog.table(self.store, "tpch", table, TA_id)
            for table in ROW_COUNTS
        }
        self.store.commit_transaction(TA_id)

        # every table has its columns in DuckDB's order, its primary key and its foreign keys:
        table: str
        schema: TableSchema | None
        for table, schema in schemas.items():
            with self.subTest(table=table):
                assert schema is not None
                described: list[tuple] = self.duckdb_connection.execute(
                    f"DESCRIBE {table}"
                ).fetchall()
                self.assertEqual(
                    [column.name for column in schema.columns],
                    [name for name, *_ in described],
                )
                self.assertEqual(len(schema.columns), COLUMN_COUNTS[table])
                self.assertEqual(schema.primary_key, PrimaryKey(PRIMARY_KEYS[table]))
                self.assertEqual(
                    foreign_key_tuples(schema), expected_foreign_keys(table, "tpch")
                )

        # 61 columns in total:
        self.assertEqual(
            sum(len(schema.columns) for schema in schemas.values() if schema), 61
        )

    def test_columns_of_lineitem_have_the_types_of_duckdb(self) -> None:
        """The columns of lineitem in the catalog have the names and types DuckDB's DESCRIBE gives: BIGINT keys
        as INT, DECIMAL(15,2) prices, VARCHAR flags and DATE dates."""
        expected: tuple[Column, ...] = (
            Column("l_orderkey", INT),
            Column("l_partkey", INT),
            Column("l_suppkey", INT),
            Column("l_linenumber", INT),
            Column("l_quantity", decimal(15, 2)),
            Column("l_extendedprice", decimal(15, 2)),
            Column("l_discount", decimal(15, 2)),
            Column("l_tax", decimal(15, 2)),
            Column("l_returnflag", VARCHAR),
            Column("l_linestatus", VARCHAR),
            Column("l_shipdate", DATE),
            Column("l_commitdate", DATE),
            Column("l_receiptdate", DATE),
            Column("l_shipinstruct", VARCHAR),
            Column("l_shipmode", VARCHAR),
            Column("l_comment", VARCHAR),
        )
        TA_id: int = self.store.begin_transaction()
        schema: TableSchema | None = catalog.table(
            self.store, "tpch", "lineitem", TA_id
        )
        self.store.commit_transaction(TA_id)
        assert schema is not None
        self.assertEqual(schema.columns, expected)

    def test_columns_of_every_table_have_the_types_of_duckdb(self) -> None:
        """The columns of all eight tables in the catalog have the types column_type_of gives for DuckDB's
        DESCRIBE, and the money columns of supplier, customer, part, partsupp and orders are DECIMAL(15,2).

        Would catch a table whose types are lost or changed on the way into the catalog, e.g. a DECIMAL stored as
        VARCHAR, which a check of lineitem alone would miss.
        """
        TA_id: int = self.store.begin_transaction()
        schemas: dict[str, TableSchema | None] = {
            table: catalog.table(self.store, "tpch", table, TA_id)
            for table in ROW_COUNTS
        }
        self.store.commit_transaction(TA_id)

        table: str
        schema: TableSchema | None
        for table, schema in schemas.items():
            with self.subTest(table=table):
                assert schema is not None

                # the types follow DuckDB's DESCRIBE, column by column:
                described: list[tuple] = self.duckdb_connection.execute(
                    f"DESCRIBE {table}"
                ).fetchall()
                self.assertEqual(
                    [column.type for column in schema.columns],
                    [column_type_of(duckdb_type) for _, duckdb_type, *_ in described],
                )

                # the DECIMAL columns are the expected ones, all DECIMAL(15,2):
                if table in DECIMAL_COLUMNS:
                    self.assertEqual(
                        {
                            column.name: column.type
                            for column in schema.columns
                            if column.type not in (INT, DATE, VARCHAR)
                        },
                        {name: decimal(15, 2) for name in DECIMAL_COLUMNS[table]},
                    )

    def test_every_foreign_key_holds_in_the_data(self) -> None:
        """For every foreign key of the catalog, the key of every referencing row exists in the target table.

        Would catch rows that dbgen and the declared keys disagree on, e.g. a lineitem whose (l_partkey,
        l_suppkey) names no row of partsupp.
        """
        TA_id: int = self.store.begin_transaction()
        schemas: list[TableSchema | None] = [
            catalog.table(self.store, "tpch", table, TA_id) for table in ROW_COUNTS
        ]
        self.store.commit_transaction(TA_id)

        # for each foreign key, collect the keys of the target, then look up every referencing row:
        schema: TableSchema | None
        foreign_key: ForeignKey
        for schema in schemas:
            assert schema is not None
            for foreign_key in schema.foreign_keys:
                with self.subTest(table=schema.name, columns=foreign_key.columns):
                    targets: set[tuple] = {
                        tuple(row[column] for column in foreign_key.target_columns)
                        for row in self.rows[foreign_key.target_table]
                    }
                    missing: list[tuple] = [
                        key
                        for row in self.rows[schema.name]
                        if (key := tuple(row[column] for column in foreign_key.columns))
                        not in targets
                    ]
                    self.assertEqual(missing, [])

    def test_lineitem_row_holds_decimals_and_dates(self) -> None:
        """A row of lineitem, read by its composite primary key, holds its prices as Decimal and its dates as
        date."""
        TA_id: int = self.store.begin_transaction()

        # read the first line of the first order:
        row: object = self.store.read_object(
            TA_id, object_id("tpch", "lineitem", (1, 1))
        )
        self.store.commit_transaction(TA_id)
        assert isinstance(row, dict)

        # the key columns are ints, the price a Decimal and the ship date a date:
        self.assertEqual((row["l_orderkey"], row["l_linenumber"]), (1, 1))
        self.assertIsInstance(row["l_extendedprice"], Decimal)
        self.assertIsInstance(row["l_shipdate"], datetime.date)

    def test_region_and_nation_equal_duckdbs(self) -> None:
        """The rows of region and nation in the store equal those in DuckDB, column by column."""
        table: str
        key: str
        for table, key in (("region", "r_regionkey"), ("nation", "n_nationkey")):
            with self.subTest(table=table):
                # the table as DuckDB has it, and as the store has it, both in the order of the key:
                expected: list[dict] = duckdb_rows(
                    self.duckdb_connection, f"SELECT * FROM {table} ORDER BY {key}"
                )
                actual: list[dict] = sorted(self.rows[table], key=lambda row: row[key])
                self.assertEqual(len(expected), ROW_COUNTS[table])
                self.assertEqual(actual, expected)

    def test_point_reads_by_key_equal_duckdbs_rows(self) -> None:
        """A row read by its single key (orders) or its composite key (partsupp, lineitem) equals the row of
        DuckDB with that key.

        Would catch a key encoding in which a read by key finds no row or another row than the one inserted.
        """
        cases: list[tuple[str, tuple, str]] = [
            ("orders", (1,), "o_orderkey = 1"),
            ("orders", (60000,), "o_orderkey = 60000"),
            ("partsupp", (1, 2), "ps_partkey = 1 AND ps_suppkey = 2"),
            ("partsupp", (2000, 89), "ps_partkey = 2000 AND ps_suppkey = 89"),
            ("lineitem", (7, 3), "l_orderkey = 7 AND l_linenumber = 3"),
            ("lineitem", (60000, 2), "l_orderkey = 60000 AND l_linenumber = 2"),
        ]
        TA_id: int = self.store.begin_transaction()
        table: str
        key: tuple
        condition: str
        for table, key, condition in cases:
            with self.subTest(table=table, key=key):
                # DuckDB has exactly one row with the key, and the store the same row under it:
                expected: list[dict] = duckdb_rows(
                    self.duckdb_connection, f"SELECT * FROM {table} WHERE {condition}"
                )
                self.assertEqual(len(expected), 1)
                self.assertEqual(
                    self.store.read_object(TA_id, object_id("tpch", table, key)),
                    expected[0],
                )
        self.store.commit_transaction(TA_id)

    def test_aggregates_equal_duckdbs(self) -> None:
        """Sums of lineitem's quantities and prices equal DuckDB's exactly as Decimal, the earliest and latest ship
        and order dates are DuckDB's, and l_returnflag has as many distinct values.

        Would catch a value changed on the way, e.g. a price rounded through float or a date shifted.
        """
        expected: dict = duckdb_rows(
            self.duckdb_connection,
            "SELECT SUM(l_extendedprice) AS price, SUM(l_quantity) AS quantity, MIN(l_shipdate) AS first_ship, "
            "MAX(l_shipdate) AS last_ship, COUNT(DISTINCT l_returnflag) AS flags FROM lineitem",
        )[0]
        expected.update(
            duckdb_rows(
                self.duckdb_connection,
                "SELECT MIN(o_orderdate) AS first_order, MAX(o_orderdate) AS last_order FROM orders",
            )[0]
        )
        lineitem: list[dict] = self.rows["lineitem"]
        orders: list[dict] = self.rows["orders"]

        # the same aggregates over the rows of the store:
        actual: dict = {
            "price": sum((row["l_extendedprice"] for row in lineitem), Decimal(0)),
            "quantity": sum((row["l_quantity"] for row in lineitem), Decimal(0)),
            "first_ship": min(row["l_shipdate"] for row in lineitem),
            "last_ship": max(row["l_shipdate"] for row in lineitem),
            "flags": len({row["l_returnflag"] for row in lineitem}),
            "first_order": min(row["o_orderdate"] for row in orders),
            "last_order": max(row["o_orderdate"] for row in orders),
        }
        self.assertIsInstance(expected["price"], Decimal)
        self.assertEqual(actual, expected)

    def test_namespace_bench_holds_its_own_tables_and_foreign_keys(self) -> None:
        """TPC-H loaded into the namespace bench lives beside tpch: both namespaces exist, bench has the eight
        tables with the row counts of tpch, and its foreign keys point into bench.

        Would catch a load that writes into or points at the namespace tpch whatever namespace it is given.
        """
        TA_id: int = self.store.begin_transaction()

        # both namespaces exist, each with the eight tables:
        self.assertEqual(catalog.namespaces(self.store, TA_id), ["bench", "tpch"])
        self.assertEqual(catalog.tables(self.store, "bench", TA_id), sorted(ROW_COUNTS))

        # the foreign keys of bench point into bench, and bench holds as many rows as tpch:
        table: str
        for table in ROW_COUNTS:
            with self.subTest(table=table):
                schema: TableSchema | None = catalog.table(
                    self.store, "bench", table, TA_id
                )
                assert schema is not None
                self.assertEqual(
                    foreign_key_tuples(schema), expected_foreign_keys(table, "bench")
                )
                rows: list[tuple[str, object]] = self.store.read_objects(
                    TA_id, prefix=table_prefix("bench", table)
                )
                self.assertEqual(len(rows), ROW_COUNTS[table])

        # a row of bench equals the row of tpch with the same key:
        self.assertEqual(
            self.store.read_object(TA_id, object_id("bench", "lineitem", (1, 1))),
            self.store.read_object(TA_id, object_id("tpch", "lineitem", (1, 1))),
        )
        self.store.commit_transaction(TA_id)

    def test_load_closes_its_duckdb_connection(self) -> None:
        """After a load, the DuckDB connection load_tpch opened is closed.

        Would catch a load that leaks an in-memory DuckDB database of TPC-H per call.
        """
        self.assertEqual(len(self.load_connections), 2)
        connection: duckdb.DuckDBPyConnection
        for connection in self.load_connections:
            with self.assertRaises(duckdb.ConnectionException):
                connection.execute("SELECT 1")


class TestLoadTpchTransaction(unittest.TestCase):
    """load_tpch writes only in the caller's transaction, so others see nothing before the commit, an abort leaves
    the store as it was, and concurrent transactions conflict only on the same namespace.

    The loads use a TPC-H shrunk to 103 orders (see ``kept_connections``), as the size does not matter here.
    """

    store: SchemaCheckingStore

    def setUp(self) -> None:
        """Skips the test outside CI if DuckDB cannot load ``tpch``, and creates an empty store, serializable."""
        skip_unless_tpch_loads()
        self.store = SchemaCheckingStore(
            IndexedTransactionalKeyValueStore(isolation_level="serializable")
        )

    def assert_sees_nothing(self, TA_id: int) -> None:
        """Asserts that a transaction sees no namespace, no catalog record and no row of tpch, and commits it.

        @param TA_id: the transaction
        """
        self.assertEqual(catalog.namespaces(self.store, TA_id), [])
        self.assertEqual(self.store.read_objects(TA_id, prefix="catalog/"), [])
        self.assertEqual(self.store.read_objects(TA_id, prefix="tpch/"), [])
        self.store.commit_transaction(TA_id)

    def test_nothing_is_visible_before_the_commit_and_nothing_remains_after_an_abort(
        self,
    ) -> None:
        """Neither a transaction that began before the load nor one that began after it sees the namespace, the
        tables or the rows of a load that has not committed, and after the load's transaction aborts, the store
        holds no version of anything.

        ```text
        t_i                     t_j                     t_l                     t_k
        begin
                                begin
        load_tpch tpch
                                read catalog, tpch
                                -> nothing
                                commit
                                                        begin
                                                        read catalog, tpch
                                                        -> nothing
                                                        commit
        abort
                                                                                begin
                                                                                read catalog, tpch
                                                                                -> nothing
                                                                                commit
        ```

        t_l catches a load that commits on its own: t_l's snapshot would hold what it committed, and the abort of
        t_i would fail. t_j only catches writes that others see before any commit.
        """
        size: int = self.store.size()

        # t_i loads TPC-H while t_j runs:
        t_i: int = self.store.begin_transaction()
        t_j: int = self.store.begin_transaction()
        with kept_connections(shrink=True):
            load_tpch(self.store, t_i)
        self.assertGreater(self.store.size(), size)

        # neither t_j, which began before the load, nor t_l, which began after it, sees anything:
        self.assert_sees_nothing(t_j)
        self.assert_sees_nothing(self.store.begin_transaction())

        # after t_i aborts, no object has a version left, and a new t_k sees nothing either:
        self.store.abort_transaction(t_i)
        self.assertEqual(entries_with_versions(self.store), [])
        self.assert_sees_nothing(self.store.begin_transaction())

    def test_a_concurrent_new_namespace_is_no_conflict(self) -> None:
        """A transaction that creates another namespace and commits while a load runs does not stop the load from
        committing; afterwards both namespaces exist.

        ```text
        t_1                         t_2
        begin
        load_tpch tpch
                                    begin
                                    create namespace bench
                                    commit
        commit -> succeeds
        ```

        Would catch a load that reads all namespaces (e.g. to check that its own is new), so that the new namespace
        bench would be a phantom of that read and t_1 would fail validation.
        """
        # t_1 loads TPC-H:
        t_1: int = self.store.begin_transaction()
        with kept_connections(shrink=True):
            load_tpch(self.store, t_1)

        # t_2 creates bench and commits in the meantime:
        t_2: int = self.store.begin_transaction()
        catalog.create_namespace(self.store, "bench", t_2)
        self.store.commit_transaction(t_2)

        # t_1 commits, and a new transaction sees both namespaces and the regions of tpch:
        self.store.commit_transaction(t_1)
        TA_id: int = self.store.begin_transaction()
        self.assertEqual(catalog.namespaces(self.store, TA_id), ["bench", "tpch"])
        self.assertEqual(
            len(self.store.read_objects(TA_id, prefix=table_prefix("tpch", "region"))),
            ROW_COUNTS["region"],
        )
        self.store.commit_transaction(TA_id)

    def test_a_second_load_into_the_same_namespace_while_the_first_runs_is_aborted(
        self,
    ) -> None:
        """A load into a namespace that a running load has created is aborted with TransactionAbortedException
        when it creates the namespace too; its DuckDB connection is closed, and the first load commits.

        ```text
        t_1                         t_2
        begin
                                    begin
        load_tpch tpch
                                    load_tpch tpch
                                    -> aborted
        commit -> succeeds
        ```

        Would catch two loads that both write the namespace tpch, so that one would overwrite the other.
        """
        t_1: int = self.store.begin_transaction()
        t_2: int = self.store.begin_transaction()
        with kept_connections(shrink=True) as connections:
            load_tpch(self.store, t_1)

            # t_2 does not see the namespace of t_1, but cannot write it:
            with self.assertRaises(TransactionAbortedException):
                load_tpch(self.store, t_2)

        # the store aborted t_2, and t_2's DuckDB connection is closed:
        self.assertNotIn(t_2, self.store.store.TD)
        self.assertEqual(
            [is_closed(connection) for connection in connections], [True, True]
        )

        # t_1 commits, and tpch holds the regions once:
        self.store.commit_transaction(t_1)
        TA_id: int = self.store.begin_transaction()
        self.assertEqual(catalog.namespaces(self.store, TA_id), ["tpch"])
        self.assertEqual(
            len(self.store.read_objects(TA_id, prefix=table_prefix("tpch", "region"))),
            ROW_COUNTS["region"],
        )
        self.store.commit_transaction(TA_id)

    def test_a_second_load_into_a_namespace_committed_meanwhile_fails_at_commit(
        self,
    ) -> None:
        """A load whose transaction began before another load into the same namespace committed runs to the end
        in its snapshot, but its commit is aborted with TransactionAbortedException; the first load stays.

        ```text
        t_1                         t_2
        begin
                                    begin
        load_tpch tpch
        commit
                                    load_tpch tpch
                                    -> sees no tpch, loads
                                    commit -> aborted
        ```

        Would catch a check of the namespace that is not part of the read set, so that t_2 would commit a second
        catalog record of tpch over the first.
        """
        t_1: int = self.store.begin_transaction()
        t_2: int = self.store.begin_transaction()
        with kept_connections(shrink=True):
            load_tpch(self.store, t_1)
            self.store.commit_transaction(t_1)

            # t_2 loads in its snapshot, in which tpch does not exist yet:
            load_tpch(self.store, t_2)

        # t_2's commit fails validation:
        with self.assertRaises(TransactionAbortedException):
            self.store.commit_transaction(t_2)

        # every object of tpch has exactly the one committed version of t_1, and none is pending:
        self.assertEqual(
            [
                key
                for key, entry in self.store.store.key_value_store.items()
                if len(entry.committed) != 1 or entry.wip is not None
            ],
            [],
        )


class TestLoadTpchRefuses(unittest.TestCase):
    """load_tpch refuses wrong arguments before DuckDB generates anything and before it writes anything."""

    store: SchemaCheckingStore
    TA_id: int

    def setUp(self) -> None:
        """Creates a store with the committed namespace bench and opens a transaction."""
        self.store = SchemaCheckingStore(IndexedTransactionalKeyValueStore())
        catalog_TA_id: int = self.store.begin_transaction()
        catalog.create_namespace(self.store, "bench", catalog_TA_id)
        self.store.commit_transaction(catalog_TA_id)
        self.TA_id = self.store.begin_transaction()

    def assert_refused(
        self, error: type[Exception], store: Any, TA_id: Any, **arguments: Any
    ) -> None:
        """Asserts that load_tpch raises <error> without calling DuckDB and without writing.

        @param error: the expected exception
        @param store: the store passed to load_tpch
        @param TA_id: the transaction id passed to load_tpch
        @param arguments: further arguments of load_tpch
        """
        size: int = self.store.size()
        with mock.patch.object(tpch, "generate_tpch") as generate:
            with self.assertRaises(error):
                load_tpch(store, TA_id, **arguments)
        generate.assert_not_called()

        # nothing written, and the caller's transaction still runs and commits:
        self.assertEqual(self.store.size(), size)
        self.assertEqual(self.store.store.TD[self.TA_id].write_set, set())
        self.store.commit_transaction(self.TA_id)
        self.TA_id = self.store.begin_transaction()

    def test_a_store_that_does_not_check_schemas_is_refused(self) -> None:
        """A plain IndexedTransactionalKeyValueStore raises TypeError, and nothing is written into it."""
        plain: IndexedTransactionalKeyValueStore = IndexedTransactionalKeyValueStore()
        TA_id: int = plain.begin_transaction()
        self.assert_refused(TypeError, plain, TA_id)
        self.assertEqual(plain.size(), 0)

    def test_a_transaction_id_that_is_no_int_is_refused(self) -> None:
        """A transaction id None, "1" or True raises TypeError.

        Would catch a load that runs without a transaction (None), so that every row would commit on its own.
        """
        TA_id: Any
        for TA_id in (None, "1", True):
            with self.subTest(TA_id=TA_id):
                self.assert_refused(TypeError, self.store, TA_id)

    def test_an_int_that_names_no_open_transaction_is_refused(self) -> None:
        """A transaction id that no transaction has, and one of a transaction that committed already, raise the
        RuntimeError of the store before DuckDB generates TPC-H.

        Would catch a load that runs dbgen for a transaction that cannot write.
        """
        committed: int = self.store.begin_transaction()
        self.store.commit_transaction(committed)
        TA_id: int
        for TA_id in (999, committed):
            with self.subTest(TA_id=TA_id):
                self.assert_refused(RuntimeError, self.store, TA_id)

    def test_a_malformed_or_reserved_namespace_is_refused(self) -> None:
        """The namespace catalog, a name with an uppercase letter, an empty name and a name that is no str (None,
        5) raise ValueError."""
        namespace: Any
        for namespace in ("catalog", "Tpch", "", None, 5):
            with self.subTest(namespace=namespace):
                self.assert_refused(
                    ValueError, self.store, self.TA_id, namespace=namespace
                )

    def test_an_existing_namespace_is_refused(self) -> None:
        """A namespace that exists already raises ValueError before DuckDB generates TPC-H.

        Would catch a load that runs dbgen only to fail on the first write.
        """
        self.assert_refused(ValueError, self.store, self.TA_id, namespace="bench")

    def test_a_scale_factor_that_is_no_finite_number_of_at_least_0_01_is_refused(
        self,
    ) -> None:
        """A scale factor True, 0, -1, 0.005, NaN, infinity, 10**400 or "0.01" raises ValueError.

        Would catch a factor that reaches the SQL text of dbgen unchecked, e.g. a str, and 10**400 escaping as
        OverflowError.
        """
        scale_factor: Any
        for scale_factor in TestScaleFactor.REFUSED:
            with self.subTest(scale_factor=scale_factor):
                self.assert_refused(
                    ValueError, self.store, self.TA_id, scale_factor=scale_factor
                )


class TestLoadTpchFailure(unittest.TestCase):
    """load_tpch closes its DuckDB connection if it fails after DuckDB generated TPC-H, and the caller's abort
    leaves nothing behind."""

    store: SchemaCheckingStore

    def setUp(self) -> None:
        """Skips the test outside CI if DuckDB cannot load ``tpch``, and creates an empty store."""
        skip_unless_tpch_loads()
        self.store = SchemaCheckingStore(IndexedTransactionalKeyValueStore())

    def test_failure_after_dbgen_closes_the_connection_and_writes_nothing(
        self,
    ) -> None:
        """If mapping a DuckDB type fails, load_tpch passes the ValueError on, has closed its DuckDB connection
        and has written nothing.

        Would catch a connection left open on an error, and a schema checked only after the first write.
        """
        # load with a type mapping that refuses everything:
        TA_id: int = self.store.begin_transaction()
        with kept_connections() as connections:
            with mock.patch.object(
                tpch, "column_type_of", side_effect=ValueError("no type")
            ):
                with self.assertRaisesRegex(ValueError, "no type"):
                    load_tpch(self.store, TA_id)

        # the connection is closed and nothing is written:
        self.assertEqual([is_closed(connection) for connection in connections], [True])
        self.assertEqual(self.store.size(), 0)
        self.assertEqual(self.store.store.TD[TA_id].write_set, set())
        self.store.abort_transaction(TA_id)

    def test_failure_in_the_middle_of_the_rows_is_undone_by_the_abort(self) -> None:
        """If the store fails on the 5,001st insert, in the middle of the rows of partsupp, load_tpch passes the
        error on and has closed its DuckDB connection; after the caller aborts, no entry has a committed or a
        pending version and a new transaction sees nothing.

        Would catch a connection left open when the row loop fails, and a load that commits part of its rows (e.g.
        each table) before the end.
        """
        TA_id: int = self.store.begin_transaction()
        insert: Any = self.store.insert_object
        inserts: list[str] = []

        def insert_until_full(object_id: str, _object: object, TA_id: int) -> None:
            """Inserts like the store, but raises OSError after 5,000 inserts."""
            if len(inserts) == 5000:
                raise OSError("disk full")
            inserts.append(object_id)
            insert(object_id, _object, TA_id)

        # the load fails in the middle of the rows of partsupp, after the catalog and five tables:
        with kept_connections() as connections:
            with mock.patch.object(
                self.store, "insert_object", side_effect=insert_until_full
            ):
                with self.assertRaisesRegex(OSError, "disk full"):
                    load_tpch(self.store, TA_id)
        self.assertEqual(inserts[0], "catalog/namespaces/tpch/")
        self.assertTrue(inserts[-1].startswith(table_prefix("tpch", "partsupp")))
        self.assertEqual([is_closed(connection) for connection in connections], [True])

        # the caller aborts; nothing is left, and a new transaction sees nothing:
        self.store.abort_transaction(TA_id)
        self.assertEqual(entries_with_versions(self.store), [])
        TA_id = self.store.begin_transaction()
        self.assertEqual(self.store.read_objects(TA_id, prefix="catalog/"), [])
        self.assertEqual(self.store.read_objects(TA_id, prefix="tpch/"), [])
        self.store.commit_transaction(TA_id)


if __name__ == "__main__":
    unittest.main()
