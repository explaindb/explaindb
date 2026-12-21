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
"""Tests for the row file in ``system/datasets/row_file.py``: tables are written in the order of a table scan and
read back unchanged, and the reader refuses every other text."""

import datetime
import io
import re
import unittest
from decimal import Decimal
from typing import Any

from system.catalog import catalog
from system.catalog.schema import Column, PrimaryKey, TableSchema
from system.catalog.schema_checking_store import SchemaCheckingStore
from system.catalog.types import DATE, INT, INT_MAX, INT_MIN, VARCHAR, decimal
from system.datasets.row_file import RowTable, load_rows, read_rows, write_rows
from system.query_processing.operators import Collect, TableScan
from system.stores.IndexedMVCC import IndexedTransactionalKeyValueStore
from system.stores.keys import object_id

#: a table with a column of every type:
ITEMS: TableSchema = TableSchema(
    "test",
    "items",
    (
        Column("id", INT),
        Column("label", VARCHAR),
        Column("day", DATE),
        Column("price", decimal(15, 2)),
    ),
    PrimaryKey(("id",)),
)

#: a second table, with a string key:
TAGS: TableSchema = TableSchema(
    "test", "tags", (Column("tag", VARCHAR),), PrimaryKey(("tag",))
)

#: rows with the corners of every type: the extremes of INT, escapes, trailing blanks, the text \N, non-ASCII, a
#: DECIMAL with fewer digits after the point than its scale:
ITEM_ROWS: list[dict[str, Any]] = [
    {
        "id": 2,
        "label": "plain",
        "day": datetime.date(1994, 1, 1),
        "price": Decimal("1.50"),
    },
    {
        "id": INT_MAX,
        "label": "",
        "day": datetime.date(1, 1, 1),
        "price": Decimal("0.00"),
    },
    {
        "id": INT_MIN,
        "label": "a\tb\nc\rd\\e",
        "day": datetime.date(9999, 12, 31),
        "price": Decimal("-12.30"),
    },
    {
        "id": 10,
        "label": "  trailing  ",
        "day": datetime.date(2024, 2, 29),
        "price": Decimal("9" * 13 + ".99"),
    },
    {
        "id": 1,
        "label": "\\N",
        "day": datetime.date(2000, 1, 1),
        "price": Decimal("-0.1"),
    },
    {
        "id": 3,
        "label": "Grüße 東京 😀",
        "day": datetime.date(2000, 1, 1),
        "price": Decimal("7.00"),
    },
]

#: the header of the table items, for texts written by hand:
ITEMS_HEADER: str = (
    '{"format":"explaindb-rows","version":1,"namespace":"test","table":"items","rows":1,"columns":['
    '{"name":"id","type":{"kind":"INT"}},{"name":"label","type":{"kind":"VARCHAR"}},'
    '{"name":"day","type":{"kind":"DATE"}},{"name":"price","type":{"kind":"DECIMAL","precision":15,"scale":2}}]}\n'
)

#: the end line:
END: str = '{"format":"explaindb-rows-end"}\n'


def items_store() -> tuple[SchemaCheckingStore, int]:
    """A store with the tables items and tags and their rows, in an open transaction.

    :return: The store and the id of the transaction.
    """
    store: SchemaCheckingStore = SchemaCheckingStore(
        IndexedTransactionalKeyValueStore()
    )
    TA_id: int = store.begin_transaction()
    catalog.create_namespace(store, "test", TA_id)
    for schema in (ITEMS, TAGS):
        catalog.create_table(store, schema, TA_id)
    for row in ITEM_ROWS:
        store.insert_object(object_id("test", "items", (row["id"],)), row, TA_id)
    for tag in ("b/c", "a%d", "z", "tab\there\\"):
        store.insert_object(object_id("test", "tags", (tag,)), {"tag": tag}, TA_id)
    return store, TA_id


def scanned(store: Any, TA_id: int, table: str) -> list[dict[str, Any]]:
    """The rows a table scan of a table of the namespace ``test`` pushes, in its order.

    :param store: The store.
    :param TA_id: The id of the open transaction.
    :param table: The table.
    :return: The rows.
    """
    root: Collect = Collect(TableScan(store, "test", table, TA_id))
    root.interpret_open()
    root.interpret_close()
    columns: list[str] = [c.name for c in (ITEMS if table == "items" else TAGS).columns]
    return [dict(zip(columns, values)) for values in root.result]


def typed(row: dict[str, Any]) -> list[tuple[str, str]]:
    """The values of a row with their types, a Decimal by its text, so that the scale counts.

    :param row: The row.
    :return: The pairs of type name and text.
    """
    return [(type(value).__name__, str(value)) for value in row.values()]


class RowFileTest(unittest.TestCase):
    """Tables are written in the order of a table scan and read back with the same ids, values, types and order."""

    def setUp(self) -> None:
        """Creates the store with the tables items and tags."""
        self.store, self.TA_id = items_store()

    def written(self, tables: list[str]) -> str:
        """The row file of tables of the namespace ``test``.

        :param tables: The tables.
        :return: The text.
        """
        out: io.StringIO = io.StringIO(newline="\n")
        write_rows(self.store, self.TA_id, "test", tables, out)
        return out.getvalue()

    def test_tables_round_trip_in_the_order_of_a_table_scan(self) -> None:
        """Every row comes back with its object id and its values of the same types, in the order of a table scan."""
        tables: list[RowTable] = list(
            read_rows(io.StringIO(self.written(["items", "tags"])))
        )

        # the tables, in the order written, with their columns:
        self.assertEqual(
            [(t.namespace, t.table) for t in tables],
            [("test", "items"), ("test", "tags")],
        )
        self.assertEqual(tables[0].columns, ITEMS.columns)

        # the rows, in the order of the scans, typed:
        for table in tables:
            with self.subTest(table=table.table):
                stored: list[tuple[str, object]] = self.store.read_objects(
                    self.TA_id, prefix=f"test/{table.table}/"
                )
                self.assertEqual(
                    [object_id for object_id, _ in table.rows], [i for i, _ in stored]
                )
                self.assertEqual(
                    [typed(row) for _, row in table.rows],
                    [
                        typed(row)
                        for row in scanned(self.store, self.TA_id, table.table)
                    ],
                )

    def test_the_text_of_a_row(self) -> None:
        """A row is its object id and its fields, separated by tabs; a VARCHAR is escaped, a DECIMAL has its scale."""
        # the header announces the rows of the table:
        lines: list[str] = self.written(["items"]).split("\n")
        self.assertEqual(
            lines[0],
            ITEMS_HEADER.replace('"rows":1', f'"rows":{len(ITEM_ROWS)}').removesuffix(
                "\n"
            ),
        )

        # a plain row, a row with escapes in its VARCHAR and a VARCHAR that is the text \N:
        self.assertIn("test/items/2/\t2\tplain\t1994-01-01\t1.50", lines)
        self.assertIn(
            f"test/items/{INT_MIN}/\t{INT_MIN}\ta\\tb\\nc\\rd\\\\e\t9999-12-31\t-12.30",
            lines,
        )
        self.assertIn("test/items/1/\t1\t\\\\N\t2000-01-01\t-0.1", lines)

        # an object id is escaped like a VARCHAR; the end line closes the file:
        self.assertIn(
            "test/tags/tab\\there\\\\/\ttab\\there\\\\",
            self.written(["tags"]).split("\n"),
        )
        self.assertEqual(lines[-2:], [END.removesuffix("\n"), ""])

    def test_the_stream_stays_after_the_end_line(self) -> None:
        """Text after the end line, e.g. a request, is left to the reader of the stream."""
        stream: io.StringIO = io.StringIO(self.written(["tags"]) + '{"query": 1}\n')
        self.assertEqual(len(list(read_rows(stream))), 1)
        self.assertEqual(stream.readline(), '{"query": 1}\n')

    def test_loaded_rows_give_the_same_table_scan(self) -> None:
        """Loaded into a new store, the rows give the same table scans, in the same order."""
        other: IndexedTransactionalKeyValueStore = IndexedTransactionalKeyValueStore()
        load_rows(read_rows(io.StringIO(self.written(["items", "tags"]))), other)
        TA_id: int = other.begin_transaction()
        for table in ("items", "tags"):
            with self.subTest(table=table):
                self.assertEqual(
                    [typed(row) for row in scanned(other, TA_id, table)],
                    [typed(row) for row in scanned(self.store, self.TA_id, table)],
                )

    def test_a_broken_file_loads_nothing(self) -> None:
        """A fault in the second table of a file is found before the first table is loaded."""
        # the tags of the file get a row with a field too many:
        text: str = self.written(["items", "tags"])
        broken: str = text.replace("\ttab", "\textra\ttab", 1)
        self.assertNotEqual(broken, text)
        other: IndexedTransactionalKeyValueStore = IndexedTransactionalKeyValueStore()
        with self.assertRaisesRegex(ValueError, "fields"):
            load_rows(read_rows(io.StringIO(broken)), other)

        # the store holds no row:
        TA_id: int = other.begin_transaction()
        self.assertEqual(other.read_objects(TA_id, prefix="test/"), [])

    def test_null_is_read_as_none(self) -> None:
        """The field \\N is NULL in a column of any type."""
        text: str = ITEMS_HEADER + "test/items/1/\t1\t\\N\t\\N\t\\N\n" + END
        (table,) = read_rows(io.StringIO(text))
        self.assertEqual(
            table.rows,
            [("test/items/1/", {"id": 1, "label": None, "day": None, "price": None})],
        )

    def test_the_writer_refuses_what_it_cannot_write_back(self) -> None:
        """An unknown table, a table twice, a DECIMAL with a positive exponent and a negative zero are refused, and so
        are, past the schema check, a row that does not hold the columns in order and a value that does not fit.
        """
        # the tables:
        for tables in (["missing"], ["tags", "tags"]):
            with self.subTest(tables=tables):
                with self.assertRaises(ValueError):
                    self.written(tables)

        # a DECIMAL that the text or Rust would not keep:
        for price in (Decimal("1E+2"), Decimal("-0.00")):
            with self.subTest(price=price):
                store, TA_id = items_store()
                store.update_object(
                    "test/items/2/",
                    {
                        "id": 2,
                        "label": "x",
                        "day": datetime.date(2000, 1, 1),
                        "price": price,
                    },
                    TA_id,
                )
                with self.assertRaisesRegex(
                    ValueError, "positive exponent or is a negative zero"
                ):
                    write_rows(store, TA_id, "test", ["items"], io.StringIO())

        # rows written past the schema check, into the decorated store:
        day: datetime.date = datetime.date(2000, 1, 1)
        for row, message in (
            ({"id": 2, "label": "x", "day": day}, "does not hold the columns"),
            (
                {"label": "x", "id": 2, "day": day, "price": Decimal("1.50")},
                "does not hold the columns",
            ),
            (
                {"id": "2", "label": "x", "day": day, "price": Decimal("1.50")},
                "does not fit the column id",
            ),
        ):
            with self.subTest(row=row):
                store, TA_id = items_store()
                store.store.update_object("test/items/2/", row, TA_id)
                with self.assertRaisesRegex(ValueError, message):
                    write_rows(store, TA_id, "test", ["items"], io.StringIO())

    def test_null_is_written_as_backslash_n(self) -> None:
        """A NULL, which the schema-checking store refuses, is written as \\N in a column of any type and read back as
        None."""
        # a row of NULLs, written past the schema check into the decorated store:
        nulls: dict[str, Any] = {"id": 2, "label": None, "day": None, "price": None}
        self.store.store.update_object("test/items/2/", nulls, self.TA_id)
        text: str = self.written(["items"])
        self.assertIn("test/items/2/\t2\t\\N\t\\N\t\\N", text.split("\n"))

        # the reader gives the NULLs back:
        (table,) = read_rows(io.StringIO(text))
        self.assertIn(("test/items/2/", nulls), table.rows)

    def test_the_reader_refuses_every_other_text(self) -> None:
        """Each broken text is a ValueError with a message that says what is wrong."""
        row: str = "test/items/1/\t1\tx\t2000-01-01\t1.50\n"
        for text, message in (
            # a file cut short, a line without its newline or with a carriage return, rows of the wrong length or
            # more rows than the header announces:
            ("", "without its end line"),
            (ITEMS_HEADER + row, "without its end line"),
            (ITEMS_HEADER, "fewer rows"),
            (ITEMS_HEADER + END, "fields"),
            (ITEMS_HEADER + row.removesuffix("\n"), "does not end with a newline"),
            (ITEMS_HEADER + row.replace("\n", "\r\n") + END, "carriage return"),
            (ITEMS_HEADER + row.replace("\tx", "\tx\t") + END, "fields"),
            (ITEMS_HEADER + row.replace("\tx", "") + END, "fields"),
            (ITEMS_HEADER + row + row + END, "more rows than its header announces"),
            # object ids of another table, without the final slash, with an unknown escape or of an earlier row:
            (
                ITEMS_HEADER + row.replace("test/items/1/", "test/other/1/") + END,
                "object id",
            ),
            (
                ITEMS_HEADER + row.replace("test/items/1/", "test/items/1") + END,
                "does not end",
            ),
            (
                ITEMS_HEADER + row.replace("test/items/1/", "test/items/\\q/") + END,
                "unknown escape",
            ),
            (
                ITEMS_HEADER.replace('"rows":1', '"rows":2') + row + row + END,
                "earlier row",
            ),
            # headers and end lines that are not the text write_rows writes:
            (
                ITEMS_HEADER.replace('"namespace":"test"', '"namespace":"catalog"')
                + row
                + END,
                "holds the catalog",
            ),
            (" " + ITEMS_HEADER + row + END, "not written as"),
            (
                ITEMS_HEADER.replace(
                    '"format":"explaindb-rows","version":1',
                    '"version":1,"format":"explaindb-rows"',
                )
                + row
                + END,
                "not written as",
            ),
            (
                ITEMS_HEADER.replace('"test"', '"\\u0074est"') + row + END,
                "not written as",
            ),
            (
                ITEMS_HEADER + row + '{ "format": "explaindb-rows-end" }\n',
                "not written as",
            ),
            # fields not in the form of their type or that do not fit it:
            (ITEMS_HEADER + row.replace("\t1\tx", "\t+1\tx") + END, "no INT"),
            (ITEMS_HEADER + row.replace("\t1\tx", "\t01\tx") + END, "no INT"),
            (ITEMS_HEADER + row.replace("\t1\tx", "\t-0\tx") + END, "no INT"),
            (ITEMS_HEADER + row.replace("1.50", "01.50") + END, "no DECIMAL"),
            (
                ITEMS_HEADER + row.replace("\t1\tx", f"\t{INT_MAX + 1}\tx") + END,
                "does not fit",
            ),
            (ITEMS_HEADER + row.replace("1.50", "1.500") + END, "does not fit"),
            (ITEMS_HEADER + row.replace("1.50", "1e2") + END, "no DECIMAL"),
            (
                ITEMS_HEADER + row.replace("1.50", "1" * 100 + ".00") + END,
                "does not fit",
            ),
            (ITEMS_HEADER + row.replace("1.50", "-0.00") + END, "negative zero"),
            (
                ITEMS_HEADER + row.replace("1.50", "1" * 14 + ".00") + END,
                "does not fit",
            ),
            (ITEMS_HEADER + row.replace("2000-01-01", "2000-02-30") + END, "calendar"),
            (ITEMS_HEADER + row.replace("2000-01-01", "20000101") + END, "no DATE"),
            (ITEMS_HEADER + row.replace("\tx\t", "\tx\\q\t") + END, "unknown escape"),
            # headers with values or keys that are not allowed:
            (ITEMS_HEADER.replace('"version":1', '"version":2') + row + END, "version"),
            (
                ITEMS_HEADER.replace('"version":1', '"version":true') + row + END,
                "version",
            ),
            (
                ITEMS_HEADER.replace('"rows":1', '"rows":-1') + row + END,
                "number of rows",
            ),
            (
                ITEMS_HEADER.replace('"table":"items"', '"table":"Items"') + row + END,
                "table name",
            ),
            (
                ITEMS_HEADER.replace('"name":"label"', '"name":"id"') + row + END,
                "occurs twice",
            ),
            (
                ITEMS_HEADER.replace('"kind":"DATE"', '"kind":"BOOL"') + row + END,
                "unknown kind",
            ),
            (
                ITEMS_HEADER.replace('"columns"', '"extra":1,"columns"') + row + END,
                "keys",
            ),
            # a table twice, and documents that are no header:
            (ITEMS_HEADER + row + ITEMS_HEADER + row + END, "occurs twice"),
            ("[1]\n", "an object"),
            ('{"format":"other"}\n', "format"),
        ):
            with self.subTest(text=text):
                with self.assertRaisesRegex(ValueError, re.escape(message)):
                    list(read_rows(io.StringIO(text)))

    def test_a_field_ending_in_a_backslash_is_refused(self) -> None:
        """A VARCHAR field whose last character is a lone backslash is refused."""
        text: str = ITEMS_HEADER + "test/items/1/\t1\tx\\\t2000-01-01\t1.50\n" + END
        with self.assertRaisesRegex(ValueError, "ends with a backslash"):
            list(read_rows(io.StringIO(text)))


if __name__ == "__main__":
    unittest.main()
