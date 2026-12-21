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
"""The row file: the rows of tables as text, typed by a header per table, for another engine to load.

The file holds one table after the other and ends with an end line, so that more text, e.g. query requests, may
follow on the same stream::

    {"format":"explaindb-rows","version":1,"namespace":"shop","table":"nation","rows":2,"columns":[...]}
    shop/nation/1/<TAB>1<TAB>SPAIN
    shop/nation/2/<TAB>2<TAB>PORTUGAL
    {"format":"explaindb-rows-end"}

The header of a table is one line of JSON with the name and the type of every column (types as in
:mod:`~system.query_processing.plan_json`). Then come exactly ``rows`` lines, one per row, in the order in which a
:class:`~system.query_processing.operators.TableScan` pushes them: the object id of the row, then one field per
column, separated by tabs. A field is written by the type of its column: an INT in decimal, a DECIMAL with the digits
after the point it has (at most the scale of its column) and without exponent (``format(d, "f")``), a DATE as
``YYYY-MM-DD``, a VARCHAR, and the object id, with ``\\``, tab, newline and carriage return escaped as ``\\\\``,
``\\t``, ``\\n`` and ``\\r``; ``\\N`` is NULL. Lines end with ``\\n``
only; open the stream with ``newline="\\n"`` so that no line end is translated.
"""

from __future__ import annotations

import datetime
import json
import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, TextIO

from system.catalog import catalog
from system.catalog.schema import CATALOG_NAMESPACE, Column, check_name
from system.catalog.schema_checking_store import SchemaCheckingStore
from system.catalog.types import ColumnType, TypeKind
from system.stores.MVCC import TransactionalKeyValueStore
from system.query_processing.operators import table_scan_prefix
from system.query_processing.plan_json import parse_json, type_from_json, type_to_json
from system.stores.keys import split_object_id

#: the name of the format, the value of ``"format"`` in the header of a table:
FORMAT: str = "explaindb-rows"

#: the value of ``"format"`` in the line that ends the rows:
END_FORMAT: str = "explaindb-rows-end"

#: the version of the format this module writes and reads:
VERSION: int = 1

#: the field of NULL:
NULL_FIELD: str = "\\N"

# the escapes of a VARCHAR field, by the character they stand for, and back:
_ESCAPES: dict[str, str] = {"\\": "\\\\", "\t": "\\t", "\n": "\\n", "\r": "\\r"}
_UNESCAPES: dict[str, str] = {"\\": "\\", "t": "\t", "n": "\n", "r": "\r"}

# the strict forms of the fields of numbers and dates:
_INT_FIELD: re.Pattern[str] = re.compile(r"0|-?[1-9][0-9]*")
_DECIMAL_FIELD: re.Pattern[str] = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?")
_DATE_FIELD: re.Pattern[str] = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


@dataclass(frozen=True)
class RowTable:
    """The rows of one table, as the row file holds them."""

    #: the namespace of the table, e.g. ``tpch``:
    namespace: str
    #: the name of the table, e.g. ``orders``:
    table: str
    #: the columns of the table, in order:
    columns: tuple[Column, ...]
    #: the rows, each its object id and a dict from column name to value, in the order of the file:
    rows: list[tuple[str, dict[str, Any]]]


def write_rows(
    store: SchemaCheckingStore,
    TA_id: int,
    namespace: str,
    tables: Sequence[str],
    out: TextIO,
) -> None:
    """Write the rows of tables of a store as a row file, each table in the order of a table scan, then the end line.

    :param store: The store holding the tables and their schemas.
    :param TA_id: The id of the open transaction that the rows and the schemas are read in.
    :param namespace: The namespace of the tables, e.g. ``tpch``.
    :param tables: The names of the tables, each written once, in this order.
    :param out: The stream to write to, opened with ``newline="\\n"``.
    :raises ValueError: If a table does not exist or is named twice, a row does not hold exactly the columns of its
        schema in their order, a value does not fit its column, or a DECIMAL value has a positive exponent (e.g.
        ``1E+2``) or is a negative zero, which DuckDB's DECIMAL never has: the text would not keep the exponent, and
        the Rust Decimal cannot hold a negative zero.
    """
    if len(set(tables)) != len(tables):
        raise ValueError(f"a table is named twice: {list(tables)}")
    for name in tables:
        schema = catalog.table(store, namespace, name, TA_id)
        if schema is None:
            raise ValueError(f"the table {namespace}.{name} does not exist")
        # the rows as a table scan reads them, in its order:
        rows: list[tuple[str, object]] = store.read_objects(
            TA_id, prefix=table_scan_prefix(namespace, name, TA_id)
        )
        header: dict[str, Any] = {
            "format": FORMAT,
            "version": VERSION,
            "namespace": namespace,
            "table": name,
            "rows": len(rows),
            "columns": [
                {"name": column.name, "type": type_to_json(column.type)}
                for column in schema.columns
            ],
        }
        out.write(_json_line(header))
        names: list[str] = [column.name for column in schema.columns]
        for object_id, row in rows:
            if not isinstance(row, dict) or list(row) != names:
                raise ValueError(
                    f"the row {object_id} does not hold the columns {names} in this order"
                )
            fields: list[str] = [_escaped(object_id)] + [
                _field(row[column.name], column) for column in schema.columns
            ]
            out.write("\t".join(fields) + "\n")
    out.write(_json_line({"format": END_FORMAT}))


def _json_line(document: dict[str, Any]) -> str:
    """One line of compact JSON, non-ASCII characters as they are.

    :param document: The document.
    :return: Its text with a final newline.
    """
    return (
        json.dumps(document, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        + "\n"
    )


def _field(value: Any, column: Column) -> str:
    """The field of a value in its column.

    :param value: The value.
    :param column: The column.
    :return: The field.
    :raises ValueError: If the value does not fit the column, or is a DECIMAL with a positive exponent or a negative
        zero.
    """
    if value is None:
        return NULL_FIELD
    if not column.type.accepts(value):
        raise ValueError(
            f"{value!r} does not fit the column {column.name} {column.type}"
        )
    kind: TypeKind = column.type.kind
    if kind is TypeKind.INT:
        return str(value)
    if kind is TypeKind.DECIMAL:
        # DuckDB's DECIMAL has neither; the text of format(…, "f") would lose the exponent, and the Rust Decimal
        # cannot hold a negative zero:
        exponent: Any = value.as_tuple().exponent
        if exponent > 0 or (value.is_zero() and value.is_signed()):
            raise ValueError(
                f"{value!r} in the column {column.name} has a positive exponent or is a negative zero"
            )
        return format(value, "f")
    if kind is TypeKind.DATE:
        return value.isoformat()
    return _escaped(value)


def _escaped(text: str) -> str:
    """Escape a backslash, a tab, a newline and a carriage return, so the text is one field of one line.

    :param text: The text, a VARCHAR value or an object id.
    :return: The field.
    """
    return "".join(_ESCAPES.get(character, character) for character in text)


def read_rows(stream: TextIO) -> Iterator[RowTable]:
    """Read the tables of a row file written by :func:`write_rows`, one after the other, up to its end line.

    The stream is read line by line and stays after the end line, so the text that follows can be read from it. A
    line must end with ``\\n``; nothing is trimmed, so a VARCHAR keeps its trailing blanks.

    :param stream: The stream, opened with ``newline="\\n"``.
    :return: The tables, in the order of the file.
    :raises ValueError: For a header or an end line that is not the text :func:`write_rows` writes (also an unknown
        key, another version, a name that is no catalog name, the namespace ``catalog``, a column twice, an unknown
        type), a table twice, fewer or more rows than the header announces, a row with another number of fields, an
        object id that is not of the form ``<namespace>/<table>/<key>/`` of the table or occurs twice (the header
        names no primary key, so the key is not compared with the row), a field that is not in the form of its
        column's type (numbers without leading zeros) or does not fit it (also a DECIMAL with more digits after the
        point than its scale, or a negative zero), a ``\\r`` outside an escape, an unknown escape, and a file without
        its end line.
    """
    seen: set[tuple[str, str]] = set()
    # the table read last, whose rows end before the next header:
    previous: tuple[str, str] | None = None
    while True:
        line: str = _line(stream, "the row file ends without its end line")
        if previous is not None and not line.startswith("{"):
            # a row where a header or the end line belongs:
            raise ValueError(
                f"{previous[0]}.{previous[1]} has more rows than its header announces"
            )
        header: Any = _header(line)
        if header is None:
            return
        namespace, table, columns, count = header
        if (namespace, table) in seen:
            raise ValueError(f"the table {namespace}.{table} occurs twice")
        seen.add((namespace, table))
        previous = (namespace, table)
        yield RowTable(
            namespace,
            table,
            columns,
            _table_rows(stream, namespace, table, columns, count),
        )


def _line(stream: TextIO, missing: str) -> str:
    """Read one line without its final newline.

    :param stream: The stream.
    :param missing: The message if the stream has no further line.
    :return: The line.
    :raises ValueError: If the stream ends, the line does not end with ``\\n``, or it holds a ``\\r``.
    """
    line: str = stream.readline()
    if not line:
        raise ValueError(missing)
    if not line.endswith("\n"):
        raise ValueError("the last line of the row file does not end with a newline")
    line = line[:-1]
    if "\r" in line:
        raise ValueError("a line of the row file holds a carriage return")
    return line


def _header(
    line: str,
) -> tuple[str, str, tuple[Column, ...], int] | None:
    """Read the header of a table, or the end line.

    :param line: The line.
    :return: The namespace, the name, the columns and the number of rows of the table; None for the end line.
    :raises ValueError: For any other line, also one whose text is not exactly the text :func:`write_rows` writes.
    """
    document: Any = parse_json(line)
    if type(document) is not dict:  # pylint: disable=unidiomatic-typecheck
        raise ValueError(f"a header of the row file is an object, not {line!r}")
    if document == {"format": END_FORMAT}:
        if _json_line(document) != line + "\n":
            raise ValueError(f"the end line of the row file is not written as {line!r}")
        return None
    if document.get("format") != FORMAT:
        raise ValueError(f"a header of the row file has the format {FORMAT!r}")
    if (
        type(document.get("version")) is not int or document["version"] != VERSION
    ):  # pylint: disable=unidiomatic-typecheck
        raise ValueError(f"unsupported row file version {document.get('version')!r}")
    keys: set[str] = {"format", "version", "namespace", "table", "rows", "columns"}
    if set(document) != keys:
        raise ValueError(
            f"a header of the row file has the keys {sorted(keys)}, not {sorted(document)}"
        )
    namespace: Any = document["namespace"]
    table: Any = document["table"]
    check_name("namespace", namespace)
    check_name("table", table)
    if namespace == CATALOG_NAMESPACE:
        raise ValueError(
            f"the namespace {CATALOG_NAMESPACE} holds the catalog, not rows"
        )
    count: Any = document["rows"]
    if type(count) is not int or count < 0:  # pylint: disable=unidiomatic-typecheck
        raise ValueError(f"the number of rows of {namespace}.{table} is {count!r}")
    columns: tuple[Column, ...] = _columns(document["columns"], f"{namespace}.{table}")
    # the text must be the one write_rows writes, in its key order, without blanks or escapes the writer avoids:
    written: dict[str, Any] = {
        "format": FORMAT,
        "version": VERSION,
        "namespace": namespace,
        "table": table,
        "rows": count,
        "columns": [
            {"name": column.name, "type": type_to_json(column.type)}
            for column in columns
        ],
    }
    if _json_line(written) != line + "\n":
        raise ValueError(
            f"the header of {namespace}.{table} is not written as write_rows writes it"
        )
    return namespace, table, columns, count


def _columns(data: Any, table: str) -> tuple[Column, ...]:
    """Read the columns of a header.

    :param data: The JSON, a non-empty list of ``{"name": ..., "type": ...}``.
    :param table: The table, for the message.
    :return: The columns.
    :raises ValueError: For other JSON, a name that is no catalog name, or a name twice.
    """
    if type(data) is not list or not data:  # pylint: disable=unidiomatic-typecheck
        raise ValueError(f"the columns of {table} are a non-empty list")
    columns: list[Column] = []
    for index, entry in enumerate(data):
        if type(entry) is not dict or set(entry) != {
            "name",
            "type",
        }:  # pylint: disable=unidiomatic-typecheck
            raise ValueError(
                f"column {index} of {table} is an object with a name and a type"
            )
        check_name("column", entry["name"])
        column_type: ColumnType = type_from_json(
            entry["type"], f"{table}.columns[{index}].type"
        )
        columns.append(Column(entry["name"], column_type))
    if len({column.name for column in columns}) != len(columns):
        raise ValueError(f"a column of {table} occurs twice")
    return tuple(columns)


def _table_rows(
    stream: TextIO, namespace: str, table: str, columns: tuple[Column, ...], count: int
) -> list[tuple[str, dict[str, Any]]]:
    """Read the rows of a table.

    :param stream: The stream, after the header.
    :param namespace: The namespace of the table.
    :param table: The name of the table.
    :param columns: Its columns.
    :param count: The number of rows of the header.
    :return: The rows, each its object id and its values by column name.
    :raises ValueError: As :func:`read_rows`.
    """
    prefix: str = f"{namespace}/{table}/"
    rows: list[tuple[str, dict[str, Any]]] = []
    ids: set[str] = set()
    for number in range(1, count + 1):
        line: str = _line(
            stream, f"{namespace}.{table} has fewer rows than its header announces"
        )
        fields: list[str] = line.split("\t")
        where: str = f"row {number} of {namespace}.{table}"
        if len(fields) != len(columns) + 1:
            raise ValueError(
                f"{where} has {len(fields)} fields, not {len(columns) + 1}"
            )
        object_id: str = _unescaped(fields[0], where)
        if not object_id.startswith(prefix):
            raise ValueError(
                f"{where} has the object id {object_id!r}, not one of {prefix}"
            )
        split_object_id(object_id)
        if object_id in ids:
            raise ValueError(
                f"{where} has the object id {object_id!r} of an earlier row"
            )
        ids.add(object_id)
        rows.append(
            (
                object_id,
                {
                    column.name: _value(field, column, where)
                    for field, column in zip(fields[1:], columns)
                },
            )
        )
    return rows


def _value(field: str, column: Column, where: str) -> Any:
    """Read the field of a value in its column.

    :param field: The field.
    :param column: The column.
    :param where: The row, for the message.
    :return: The value.
    :raises ValueError: If the field is not in the form of the column's type or the value does not fit it.
    """
    if field == NULL_FIELD:
        return None
    kind: TypeKind = column.type.kind
    value: Any
    if kind is TypeKind.INT:
        if not _INT_FIELD.fullmatch(field):
            raise ValueError(f"{where}: {field!r} is no INT")
        value = int(field) if len(field) <= 20 else None
    elif kind is TypeKind.DECIMAL:
        if not _DECIMAL_FIELD.fullmatch(field):
            raise ValueError(f"{where}: {field!r} is no DECIMAL")
        # a sign, the digits of the precision, a point and a 0 before it hold every value of the column:
        value = (
            Decimal(field) if len(field) <= (column.type.precision or 0) + 3 else None
        )
        if value is not None and value.is_zero() and field.startswith("-"):
            raise ValueError(f"{where}: {field!r} is a negative zero")
    elif kind is TypeKind.DATE:
        value = _date(field, where)
    else:
        value = _unescaped(field, where)
    if value is None or not column.type.accepts(value):
        raise ValueError(
            f"{where}: {field!r} does not fit the column {column.name} {column.type}"
        )
    return value


def _date(field: str, where: str) -> datetime.date:
    """Read the field of a DATE.

    :param field: The field.
    :param where: The row, for the message.
    :return: The date.
    :raises ValueError: If it is not ``YYYY-MM-DD`` of the calendar.
    """
    if not _DATE_FIELD.fullmatch(field):
        raise ValueError(f"{where}: {field!r} is no DATE")
    try:
        return datetime.date.fromisoformat(field)
    except ValueError:
        raise ValueError(f"{where}: {field!r} is no date of the calendar") from None


def _unescaped(field: str, where: str) -> str:
    """Undo the escapes of a VARCHAR field.

    :param field: The field.
    :param where: The row, for the message.
    :return: The string.
    :raises ValueError: For a backslash that starts no escape of the format.
    """
    characters: list[str] = []
    escaped: bool = False
    for character in field:
        if escaped:
            if character not in _UNESCAPES:
                raise ValueError(f"{where}: unknown escape \\{character} in {field!r}")
            characters.append(_UNESCAPES[character])
            escaped = False
        elif character == "\\":
            escaped = True
        else:
            characters.append(character)
    if escaped:
        raise ValueError(f"{where}: {field!r} ends with a backslash")
    return "".join(characters)


def load_rows(tables: Iterable[RowTable], store: TransactionalKeyValueStore) -> None:
    """Load the rows of tables into a store by one bulkload, under their object ids, in the order of the tables.

    The tables are read completely before the bulkload starts, so a fault in a later table of a file leaves the store
    as it was.

    :param tables: The tables, e.g. of :func:`read_rows`.
    :param store: The store, with no transaction begun yet; its table scans then give the rows in the order of the
        file if the store keeps its objects in the order of their loading or of their ids.
    """
    rows: list[tuple[str, dict[str, Any]]] = [
        row for table in tables for row in table.rows
    ]
    store.bulkload(iter(rows))
