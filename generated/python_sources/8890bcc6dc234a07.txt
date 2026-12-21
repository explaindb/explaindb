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
"""Tests for the table schemas and their catalog records in ``system/catalog/schema.py``."""

import unittest
from collections.abc import Callable
from dataclasses import FrozenInstanceError
from datetime import date
from decimal import Decimal
from typing import Any

from system.catalog.schema import (
    Column,
    ForeignKey,
    PrimaryKey,
    TableSchema,
    check_name,
)
from system.catalog.types import DATE, INT, VARCHAR, decimal
from system.query_processing.queues.durable_queues import JsonLinesFormat

# two tables of TPC-H, shortened to a few columns: partsupp with a composite primary key, and lineitem, whose
# foreign key (l_partkey, l_suppkey) names a row of partsupp:
PARTSUPP: TableSchema = TableSchema(
    "tpch",
    "partsupp",
    (
        Column("ps_partkey", INT),
        Column("ps_suppkey", INT),
        Column("ps_supplycost", decimal(15, 2)),
    ),
    PrimaryKey(("ps_partkey", "ps_suppkey")),
)
LINEITEM: TableSchema = TableSchema(
    "tpch",
    "lineitem",
    (
        Column("l_orderkey", INT),
        Column("l_linenumber", INT),
        Column("l_partkey", INT),
        Column("l_suppkey", INT),
        Column("l_extendedprice", decimal(15, 2)),
        Column("l_shipdate", DATE),
        Column("l_comment", VARCHAR),
    ),
    PrimaryKey(("l_orderkey", "l_linenumber")),
    (
        ForeignKey(
            ("l_partkey", "l_suppkey"),
            "tpch",
            "partsupp",
            ("ps_partkey", "ps_suppkey"),
        ),
    ),
)

# a row of LINEITEM:
ROW: dict[str, Any] = {
    "l_orderkey": 1,
    "l_linenumber": 3,
    "l_partkey": 64,
    "l_suppkey": 7,
    "l_extendedprice": Decimal("17954.55"),
    "l_shipdate": date(1996, 1, 29),
    "l_comment": "carefully final packages",
}


class TableSchemaTest(unittest.TestCase):
    """A table schema finds its columns, checks rows, gives their keys and round-trips through its record."""

    def test_column(self) -> None:
        """A column is found by its name."""
        self.assertEqual(LINEITEM.column("l_shipdate"), Column("l_shipdate", DATE))

    def test_lists_become_tuples(self) -> None:
        """Lists given to the constructors are kept as tuples."""
        schema: TableSchema = TableSchema(
            "tpch",
            "region",
            [Column("r_regionkey", INT), Column("r_name", VARCHAR)],  # type: ignore[arg-type]
            PrimaryKey(["r_regionkey"]),  # type: ignore[arg-type]
        )
        self.assertEqual(
            schema.columns, (Column("r_regionkey", INT), Column("r_name", VARCHAR))
        )
        self.assertEqual(schema.primary_key.columns, ("r_regionkey",))
        self.assertEqual(schema.foreign_keys, ())

    def test_key_of(self) -> None:
        """The key of a row is always a tuple: of one value for a key of one column, of several for a composite one."""
        self.assertEqual(PrimaryKey(("l_orderkey",)).key_of(ROW), (1,))
        self.assertEqual(LINEITEM.primary_key.key_of(ROW), (1, 3))

    def test_check_row_of_a_valid_row(self) -> None:
        """A row with exactly the declared columns and values of their types passes."""
        self.assertIsNone(LINEITEM.check_row(ROW))
        self.assertIsNone(LINEITEM.check_row(dict(ROW, l_extendedprice=Decimal("0.5"))))

    def test_record_round_trip(self) -> None:
        """A schema is written as a plain dict of dicts, lists, str and int and read back equal."""
        record: dict[str, Any] = LINEITEM.to_record()

        # the record as written:
        self.assertEqual(
            record,
            {
                "namespace": "tpch",
                "name": "lineitem",
                "columns": [
                    {"name": "l_orderkey", "type": {"kind": "INT"}},
                    {"name": "l_linenumber", "type": {"kind": "INT"}},
                    {"name": "l_partkey", "type": {"kind": "INT"}},
                    {"name": "l_suppkey", "type": {"kind": "INT"}},
                    {
                        "name": "l_extendedprice",
                        "type": {"kind": "DECIMAL", "precision": 15, "scale": 2},
                    },
                    {"name": "l_shipdate", "type": {"kind": "DATE"}},
                    {"name": "l_comment", "type": {"kind": "VARCHAR"}},
                ],
                "primary_key": ["l_orderkey", "l_linenumber"],
                "foreign_keys": [
                    {
                        "columns": ["l_partkey", "l_suppkey"],
                        "target_namespace": "tpch",
                        "target_table": "partsupp",
                        "target_columns": ["ps_partkey", "ps_suppkey"],
                    }
                ],
            },
        )

        # both tables come back equal, also when the caller names the namespace and table it expects:
        for schema in [PARTSUPP, LINEITEM]:
            with self.subTest(table=schema.name):
                self.assertEqual(TableSchema.from_record(schema.to_record()), schema)
                self.assertEqual(
                    TableSchema.from_record(schema.to_record(), "tpch", schema.name),
                    schema,
                )

    def test_record_survives_the_json_log(self) -> None:
        """A record written by the JSON format of the log comes back equal, and so does the schema read from it."""
        log_format: JsonLinesFormat[dict[str, Any]] = JsonLinesFormat[dict[str, Any]]()
        for schema in [PARTSUPP, LINEITEM]:
            with self.subTest(table=schema.name):
                # write the record as a line of the log and read the line back:
                record: dict[str, Any] = schema.to_record()
                line: bytes = log_format.encode(record, 0).data
                read_back: dict[str, Any] = log_format.decode(line).entry

                # the record and the schema are unchanged:
                self.assertEqual(read_back, record)
                self.assertEqual(TableSchema.from_record(read_back), schema)


def _region(**changes: Any) -> TableSchema:
    """Returns the schema of TPC-H region, with some arguments of the constructor replaced.

    @param changes: the arguments to replace, by name
    @return: the schema
    """
    arguments: dict[str, Any] = {
        "namespace": "tpch",
        "name": "region",
        "columns": (Column("r_regionkey", INT), Column("r_name", VARCHAR)),
        "primary_key": PrimaryKey(("r_regionkey",)),
        "foreign_keys": (),
    }
    arguments.update(changes)
    return TableSchema(**arguments)


class CheckNameTest(unittest.TestCase):
    """A name of a namespace, table or column matches ``[a-z_][a-z0-9_]*``."""

    def test_accepts_well_formed_names(self) -> None:
        """Lowercase letters, digits after the first character and underscores are accepted."""
        for name in ["a", "_", "l_orderkey", "_tmp", "t1", "catalog"]:
            with self.subTest(name=name):
                self.assertIsNone(check_name("column", name))

    def test_refuses_malformed_names(self) -> None:
        """Uppercase, a leading digit, a hyphen, a space, non-ASCII, a newline and the empty name are refused."""
        for name in ["Name", "1st", "l-orderkey", "a b", "größe", "id\n", ""]:
            with self.subTest(name=name):
                with self.assertRaisesRegex(ValueError, "does not match"):
                    check_name("column", name)

    def test_refuses_non_str(self) -> None:
        """A name that is no str raises ValueError, with the kind of the name in the message."""
        for name in [None, 1, b"id", ["id"]]:
            with self.subTest(name=name):
                with self.assertRaisesRegex(ValueError, "^table name"):
                    check_name("table", name)


class ColumnTest(unittest.TestCase):
    """A column has a well-formed name and a ColumnType."""

    def test_refuses_malformed_name(self) -> None:
        """A malformed name raises ValueError."""
        with self.assertRaises(ValueError):
            Column("L_ORDERKEY", INT)

    def test_refuses_type_that_is_no_column_type(self) -> None:
        """A type given as a str raises TypeError."""
        with self.assertRaises(TypeError):
            Column("l_orderkey", "INT")  # type: ignore[arg-type]


class PrimaryKeyTest(unittest.TestCase):
    """A primary key names one or more distinct, well-formed columns."""

    def test_refuses_single_string(self) -> None:
        """A single string raises TypeError rather than being split into its characters."""
        with self.assertRaisesRegex(TypeError, "list or a tuple"):
            PrimaryKey("id")  # type: ignore[arg-type]

    def test_refuses_empty_key(self) -> None:
        """A key without columns raises ValueError, as a tuple and as a list."""
        for columns in [(), []]:
            with self.subTest(columns=columns):
                with self.assertRaisesRegex(ValueError, "has no column"):
                    PrimaryKey(columns)  # type: ignore[arg-type]

    def test_refuses_column_named_twice(self) -> None:
        """A column named twice raises ValueError."""
        with self.assertRaisesRegex(ValueError, "names a column twice"):
            PrimaryKey(("ps_partkey", "ps_partkey"))

    def test_refuses_malformed_column_name(self) -> None:
        """A column name that is malformed or no str raises ValueError."""
        for columns in [("PS_PARTKEY",), (1,)]:
            with self.subTest(columns=columns):
                with self.assertRaises(ValueError):
                    PrimaryKey(columns)  # type: ignore[arg-type]

    def test_key_of_follows_the_key_order(self) -> None:
        """The key of a row lists the values in the order of the key, not of the row."""
        self.assertEqual(PrimaryKey(("l_linenumber", "l_orderkey")).key_of(ROW), (3, 1))

    def test_key_of_a_row_without_a_key_column(self) -> None:
        """A row without a value for a key column raises KeyError."""
        row: dict[str, Any] = dict(ROW)
        del row["l_linenumber"]
        with self.assertRaises(KeyError):
            LINEITEM.primary_key.key_of(row)

    def test_date_and_varchar_columns_in_a_primary_key(self) -> None:
        """A DATE or VARCHAR column may form a primary key, alone or with others, and key_of returns its values."""
        columns: tuple[Column, ...] = (
            Column("s_day", DATE),
            Column("s_store", VARCHAR),
            Column("s_count", INT),
        )
        row: dict[str, Any] = {
            "s_day": date(1998, 12, 1),
            "s_store": "Größe",
            "s_count": 7,
        }

        # a key of a single DATE or VARCHAR column, and a composite key of DATE, VARCHAR and INT:
        cases: list[tuple[tuple[str, ...], tuple[Any, ...]]] = [
            (("s_day",), (date(1998, 12, 1),)),
            (("s_store",), ("Größe",)),
            (("s_store", "s_day", "s_count"), ("Größe", date(1998, 12, 1), 7)),
        ]
        for key_columns, key in cases:
            with self.subTest(key=key_columns):
                schema: TableSchema = TableSchema(
                    "shop", "sales", columns, PrimaryKey(key_columns)
                )
                self.assertEqual(schema.primary_key.key_of(row), key)


class ForeignKeyTest(unittest.TestCase):
    """A foreign key names columns and target columns of equal number, outside the namespace ``catalog``."""

    def test_lists_become_tuples(self) -> None:
        """Lists of columns given to the constructor are kept as tuples."""
        foreign_key: ForeignKey = ForeignKey(
            ["l_partkey"], "tpch", "part", ["p_partkey"]  # type: ignore[arg-type]
        )
        self.assertEqual(foreign_key.columns, ("l_partkey",))
        self.assertEqual(foreign_key.target_columns, ("p_partkey",))

    def test_refuses_single_string(self) -> None:
        """A single string as the columns or the target columns raises TypeError."""
        with self.assertRaisesRegex(TypeError, "list or a tuple"):
            ForeignKey("l_partkey", "tpch", "part", ("p_partkey",))  # type: ignore[arg-type]
        with self.assertRaisesRegex(TypeError, "list or a tuple"):
            ForeignKey(("l_partkey",), "tpch", "part", "p_partkey")  # type: ignore[arg-type]

    def test_refuses_empty_or_repeated_columns(self) -> None:
        """Empty lists of columns, and a column named twice on either side, raise ValueError."""
        cases: list[tuple[tuple[str, ...], tuple[str, ...]]] = [
            ((), ()),
            (("l_partkey",), ()),
            (("l_partkey", "l_partkey"), ("ps_partkey", "ps_suppkey")),
            (("l_partkey", "l_suppkey"), ("ps_partkey", "ps_partkey")),
        ]
        for columns, target_columns in cases:
            with self.subTest(columns=columns, target_columns=target_columns):
                with self.assertRaises(ValueError):
                    ForeignKey(columns, "tpch", "partsupp", target_columns)

    def test_refuses_lists_of_different_length(self) -> None:
        """Columns and target columns of different number raise ValueError."""
        with self.assertRaisesRegex(ValueError, "has 2 columns"):
            ForeignKey(("l_partkey", "l_suppkey"), "tpch", "partsupp", ("ps_partkey",))

    def test_refuses_target_in_catalog_namespace(self) -> None:
        """A foreign key into the namespace ``catalog`` raises ValueError."""
        with self.assertRaisesRegex(ValueError, "namespace catalog"):
            ForeignKey(("t_id",), "catalog", "tables", ("id",))

    def test_refuses_malformed_target_names(self) -> None:
        """A malformed target namespace or target table raises ValueError."""
        with self.assertRaisesRegex(ValueError, "^namespace name"):
            ForeignKey(("l_partkey",), "TPCH", "part", ("p_partkey",))
        with self.assertRaisesRegex(ValueError, "^table name"):
            ForeignKey(("l_partkey",), "tpch", "Part", ("p_partkey",))

    def test_refuses_malformed_target_column_name(self) -> None:
        """A target column whose name is malformed or no str raises ValueError naming it."""
        for target_column, message in [
            ("P_PARTKEY", "^column name 'P_PARTKEY' does not match"),
            (7, "^column name 7 does not match"),
        ]:
            with self.subTest(target_column=target_column):
                with self.assertRaisesRegex(ValueError, message):
                    ForeignKey(("l_partkey",), "tpch", "part", (target_column,))  # type: ignore[arg-type]

    def test_record_round_trip_across_namespaces(self) -> None:
        """A foreign key into another namespace comes back equal from its record."""
        foreign_key: ForeignKey = ForeignKey(
            ("o_custkey",), "crm", "customer", ("c_custkey",)
        )
        self.assertEqual(ForeignKey.from_record(foreign_key.to_record()), foreign_key)

    def test_from_record_refuses_malformed_records(self) -> None:
        """A record with other keys, a tuple or str for a list, or a non-str name raises ValueError naming the
        reason."""
        good: dict[str, Any] = LINEITEM.foreign_keys[0].to_record()
        # for each record, a label and a fragment of the message that names why it is refused:
        cases: list[tuple[str, Any, str]] = [
            ("no dict", [good], "a record of a foreign key is a dict"),
            (
                "a missing key",
                {k: v for k, v in good.items() if k != "target_table"},
                "a record of a foreign key has the keys",
            ),
            (
                "an extra key",
                dict(good, extra=1),
                "a record of a foreign key has the keys",
            ),
            (
                "a tuple of columns",
                dict(good, columns=("l_partkey", "l_suppkey")),
                "a column of a foreign key in a record is a list",
            ),
            (
                "a str as columns",
                dict(good, columns="l_partkey"),
                "a column of a foreign key in a record is a list",
            ),
            (
                "an int target column",
                dict(good, target_columns=["ps_partkey", 7]),
                "a target column in a record is a str, not 7",
            ),
            (
                "no target namespace",
                dict(good, target_namespace=None),
                "the target namespace in a record is a str, not None",
            ),
            (
                "the catalog namespace",
                dict(good, target_namespace="catalog"),
                "cannot point into the namespace catalog",
            ),
            (
                "keys that are no str",
                good | {1: "x"},
                "a record of a foreign key has keys that are no str",
            ),
        ]
        for label, record, message in cases:
            with self.subTest(label):
                with self.assertRaisesRegex(ValueError, message):
                    ForeignKey.from_record(record)


class TableSchemaConstructorTest(unittest.TestCase):
    """The constructor of a table schema refuses malformed names, columns and keys."""

    def test_table_may_be_called_catalog(self) -> None:
        """A table named ``catalog`` outside the namespace ``catalog`` is valid."""
        self.assertEqual(_region(name="catalog").name, "catalog")

    def test_refuses_catalog_namespace(self) -> None:
        """A table in the namespace ``catalog`` raises ValueError."""
        with self.assertRaisesRegex(ValueError, "reserved for the catalog"):
            _region(namespace="catalog")

    def test_refuses_malformed_names(self) -> None:
        """A malformed namespace or table name raises ValueError."""
        with self.assertRaisesRegex(ValueError, "^namespace name"):
            _region(namespace="TPC-H")
        with self.assertRaisesRegex(ValueError, "^table name"):
            _region(name="Region")

    def test_refuses_single_string_as_list(self) -> None:
        """A single string as the columns or the foreign keys raises TypeError."""
        with self.assertRaisesRegex(TypeError, "list or a tuple"):
            _region(columns="r_regionkey")
        with self.assertRaisesRegex(TypeError, "list or a tuple"):
            _region(foreign_keys="r_regionkey")

    def test_refuses_no_columns(self) -> None:
        """A table without columns raises ValueError."""
        with self.assertRaisesRegex(ValueError, "has no column"):
            _region(columns=())

    def test_refuses_duplicate_column_names(self) -> None:
        """Two columns of the same name raise ValueError, also if their types differ."""
        with self.assertRaisesRegex(ValueError, "column name twice"):
            _region(
                columns=(
                    Column("r_regionkey", INT),
                    Column("r_name", VARCHAR),
                    Column("r_name", DATE),
                )
            )

    def test_refuses_wrong_element_types(self) -> None:
        """A column that is no Column, a primary key that is no PrimaryKey, or a foreign key that is no ForeignKey
        raises TypeError."""
        cases: list[dict[str, Any]] = [
            {"columns": (Column("r_regionkey", INT), ("r_name", VARCHAR))},
            {"primary_key": ("r_regionkey",)},
            {"foreign_keys": (LINEITEM.foreign_keys[0].to_record(),)},
        ]
        for changes in cases:
            with self.subTest(changes=list(changes)):
                with self.assertRaises(TypeError):
                    _region(**changes)

    def test_refuses_primary_key_on_missing_column(self) -> None:
        """A primary key naming a column the table lacks raises ValueError."""
        with self.assertRaisesRegex(ValueError, "has no column 'r_id'"):
            _region(primary_key=PrimaryKey(("r_id",)))

    def test_refuses_decimal_in_primary_key(self) -> None:
        """A DECIMAL column in the primary key raises ValueError, also as part of a composite key."""
        with self.assertRaisesRegex(ValueError, "is a DECIMAL"):
            _region(
                columns=(Column("r_regionkey", INT), Column("r_rate", decimal(4, 2))),
                primary_key=PrimaryKey(("r_regionkey", "r_rate")),
            )

    def test_refuses_foreign_key_on_missing_column(self) -> None:
        """A foreign key naming a column the table lacks raises ValueError; its target is not checked here."""
        # the target table need not exist, and its columns are not checked:
        _region(foreign_keys=(ForeignKey(("r_name",), "other", "names", ("n_name",)),))

        # a column of this table that does not exist:
        with self.assertRaisesRegex(ValueError, "has no column 'r_nation'"):
            _region(
                foreign_keys=(
                    ForeignKey(("r_nation",), "tpch", "nation", ("n_nationkey",)),
                )
            )

    def test_column_of_unknown_name(self) -> None:
        """Looking up a column the table lacks raises ValueError naming the table and the column."""
        with self.assertRaisesRegex(ValueError, "tpch.lineitem has no column 'l_tax'"):
            LINEITEM.column("l_tax")

    def test_immutable(self) -> None:
        """Schemas, columns and keys are frozen: assigning to a field raises."""
        assignments: list[tuple[str, Callable[[], None]]] = [
            ("table name", lambda: setattr(LINEITEM, "name", "orders")),
            ("column name", lambda: setattr(LINEITEM.columns[0], "name", "o_orderkey")),
            (
                "primary key columns",
                lambda: setattr(LINEITEM.primary_key, "columns", ("l_orderkey",)),
            ),
            (
                "foreign key target",
                lambda: setattr(LINEITEM.foreign_keys[0], "target_table", "part"),
            ),
        ]
        for label, assign in assignments:
            with self.subTest(label):
                with self.assertRaises(FrozenInstanceError):
                    assign()
        self.assertEqual(LINEITEM.name, "lineitem")


class CheckRowTest(unittest.TestCase):
    """A row passes :meth:`TableSchema.check_row` only with exactly the declared columns and values of their types."""

    def test_refuses_row_that_is_no_dict(self) -> None:
        """A row given as a list of values or as None raises TypeError."""
        for row in [list(ROW.values()), None]:
            with self.subTest(row=row):
                with self.assertRaisesRegex(TypeError, "is a dict"):
                    LINEITEM.check_row(row)

    def test_refuses_missing_column(self) -> None:
        """A row without a declared column raises ValueError naming the missing column."""
        row: dict[str, Any] = dict(ROW)
        del row["l_comment"]
        with self.assertRaisesRegex(ValueError, r"lacks the columns \['l_comment'\]"):
            LINEITEM.check_row(row)

    def test_refuses_unknown_column(self) -> None:
        """A row with an undeclared column raises ValueError naming it, also when it replaces a declared one."""
        # an extra column:
        with self.assertRaisesRegex(ValueError, r"has the unknown columns \['l_tax'\]"):
            LINEITEM.check_row(dict(ROW, l_tax=Decimal("0.02")))

        # a misspelled column in place of a declared one, so the number of columns is right:
        row: dict[str, Any] = dict(ROW)
        del row["l_comment"]
        row["l_comments"] = "x"
        with self.assertRaisesRegex(
            ValueError,
            r"lacks the columns \['l_comment'\] and has the unknown columns \['l_comments'\]",
        ):
            LINEITEM.check_row(row)

    def test_refuses_none(self) -> None:
        """A value None raises ValueError, as no column is nullable."""
        with self.assertRaisesRegex(
            ValueError, "l_comment of tpch.lineitem is not nullable"
        ):
            LINEITEM.check_row(dict(ROW, l_comment=None))

    def test_refuses_value_of_wrong_type(self) -> None:
        """A value its column type does not accept raises ValueError naming the column, its type and the value."""
        cases: list[tuple[str, Any, str]] = [
            ("l_orderkey", True, "l_orderkey of tpch.lineitem is a INT"),
            ("l_orderkey", 2**63, "l_orderkey of tpch.lineitem is a INT"),
            ("l_extendedprice", 17954.55, r"is a DECIMAL\(15,2\)"),
            ("l_extendedprice", Decimal("1.234"), r"is a DECIMAL\(15,2\)"),
            ("l_shipdate", "1996-01-29", "l_shipdate of tpch.lineitem is a DATE"),
            ("l_comment", "\ud800", "l_comment of tpch.lineitem is a VARCHAR"),
        ]
        for column, value, message in cases:
            with self.subTest(column=column, value=ascii(value)):
                with self.assertRaisesRegex(ValueError, message):
                    LINEITEM.check_row(dict(ROW, **{column: value}))


class TableSchemaFromRecordTest(unittest.TestCase):
    """Reading a schema from a record refuses every record that :meth:`TableSchema.to_record` does not write."""

    def test_refuses_other_namespace_or_name(self) -> None:
        """A record naming another namespace or table than the caller expects raises ValueError."""
        record: dict[str, Any] = LINEITEM.to_record()
        with self.assertRaisesRegex(
            ValueError, "names the namespace 'tpch', not 'crm'"
        ):
            TableSchema.from_record(record, namespace="crm")
        with self.assertRaisesRegex(
            ValueError, "names the table 'lineitem', not 'orders'"
        ):
            TableSchema.from_record(record, name="orders")

    def test_refuses_malformed_records(self) -> None:
        """A record with missing, extra or non-str keys, values of other types, or a tuple or str for a list raises
        ValueError naming the reason."""
        good: dict[str, Any] = LINEITEM.to_record()
        without_name: dict[str, Any] = {k: v for k, v in good.items() if k != "name"}
        # for each record, a label and a fragment of the message that names why it is refused:
        cases: list[tuple[str, Any, str]] = [
            # no dict, missing or extra keys, keys that are no str:
            ("no dict", [good], "a record of a table is a dict"),
            ("a missing key", without_name, "a record of a table has the keys"),
            ("an extra key", dict(good, extra=1), "a record of a table has the keys"),
            (
                "keys that are no str",
                good | {1: "x"},
                "a record of a table has keys that are no str",
            ),
            # values of other types:
            (
                "an int namespace",
                dict(good, namespace=1),
                "the namespace in a record is a str",
            ),
            ("no name", dict(good, name=None), "the table name in a record is a str"),
            # a tuple or a str where a list is expected:
            (
                "a tuple of columns",
                dict(good, columns=tuple(good["columns"])),
                "the columns in a record is a list",
            ),
            (
                "a str as primary key",
                dict(good, primary_key="l_orderkey"),
                "a key column in a record is a list",
            ),
            (
                "a tuple as primary key",
                dict(good, primary_key=("l_orderkey", "l_linenumber")),
                "a key column in a record is a list",
            ),
            (
                "a tuple of foreign keys",
                dict(good, foreign_keys=tuple(good["foreign_keys"])),
                "the foreign keys in a record is a list",
            ),
            # a malformed column: a str, missing its type, a non-str name, an unknown type, keys that are no str:
            (
                "a str as column",
                dict(good, columns=["l_orderkey"]),
                "a record of a column is a dict",
            ),
            (
                "a column without type",
                dict(good, columns=[{"name": "l_orderkey"}]),
                "a record of a column has the keys",
            ),
            (
                "an int column name",
                dict(good, columns=[{"name": 1, "type": {"kind": "INT"}}]),
                "the column name in a record is a str",
            ),
            (
                "an unknown column type",
                dict(
                    good, columns=[{"name": "l_orderkey", "type": {"kind": "BIGINT"}}]
                ),
                "unknown kind of column type 'BIGINT'",
            ),
            (
                "a column type with keys that are no str",
                dict(
                    good,
                    columns=[{"name": "l_orderkey", "type": {"kind": "INT", 1: 2}}],
                ),
                "a record of a column type has keys that are no str",
            ),
            # a non-str key column:
            (
                "an int key column",
                dict(good, primary_key=["l_orderkey", 2]),
                "a key column in a record is a str, not 2",
            ),
        ]
        for label, record, message in cases:
            with self.subTest(label):
                with self.assertRaisesRegex(ValueError, message):
                    TableSchema.from_record(record)

    def test_refuses_record_of_invalid_schema(self) -> None:
        """A well-formed record that describes an invalid schema raises ValueError."""
        good: dict[str, Any] = PARTSUPP.to_record()
        # for each record, a label and a fragment of the message that names why it is refused:
        cases: list[tuple[str, dict[str, Any], str]] = [
            (
                "the catalog namespace",
                dict(good, namespace="catalog"),
                "the namespace catalog is reserved",
            ),
            (
                "a DECIMAL key column",
                dict(good, primary_key=["ps_supplycost"]),
                "column ps_supplycost of the primary key of tpch.partsupp is a DECIMAL",
            ),
            (
                "a missing key column",
                dict(good, primary_key=["ps_missing"]),
                "tpch.partsupp has no column 'ps_missing'",
            ),
            ("an empty key", dict(good, primary_key=[]), "a primary key has no column"),
            ("no column", dict(good, columns=[]), "tpch.partsupp has no column$"),
            (
                "a column name twice",
                dict(good, columns=good["columns"] + [good["columns"][0]]),
                "tpch.partsupp has a column name twice",
            ),
            (
                "a foreign key on a missing column",
                dict(
                    good,
                    foreign_keys=[
                        {
                            "columns": ["ps_nationkey"],
                            "target_namespace": "tpch",
                            "target_table": "nation",
                            "target_columns": ["n_nationkey"],
                        }
                    ],
                ),
                "tpch.partsupp has no column 'ps_nationkey'",
            ),
        ]
        for label, record, message in cases:
            with self.subTest(label):
                with self.assertRaisesRegex(ValueError, message):
                    TableSchema.from_record(record)


if __name__ == "__main__":
    unittest.main()
