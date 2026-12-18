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

"""The schema of a table: its columns, primary key and foreign keys, and its record in the catalog."""

import re
from dataclasses import dataclass, field
from typing import Any

from system.catalog.records import (
    record_fields,
    record_list,
    record_str,
    record_str_tuple,
)
from system.catalog.types import ColumnType, TypeKind
from system.stores.keys import KeyPart

# the form of the name of a namespace, table or column:
_NAME: re.Pattern[str] = re.compile(r"[a-z_][a-z0-9_]*")

# the namespace that holds the catalog itself; no table of a user lives in it:
CATALOG_NAMESPACE: str = "catalog"


def check_name(kind: str, name: Any) -> None:
    """Refuses a name of a namespace, table or column that does not match ``[a-z_][a-z0-9_]*``.

    @param kind: what the name names, for the message
    @param name: the name
    @raise ValueError: if the name is no str or does not match
    """
    if (
        type(name) is not str  # pylint: disable=unidiomatic-typecheck
        or _NAME.fullmatch(name) is None
    ):
        raise ValueError(f"{kind} name {name!r} does not match [a-z_][a-z0-9_]*")


def _as_tuple(what: str, values: Any) -> tuple[Any, ...]:
    """Returns a list or tuple as a tuple; refuses anything else, above all a single string.

    ``tuple("id")`` would silently split a column name into its characters ``("i", "d")``.

    @param what: what the values are, for the error message
    @param values: the values given to a constructor
    @return: the values as a tuple
    @raise TypeError: if the values are no list or tuple
    """
    if not isinstance(values, (list, tuple)):
        raise TypeError(
            f"{what} must be a list or a tuple, not {type(values).__name__}: {values!r}"
        )
    return tuple(values)


def _check_column_list(what: str, columns: tuple[str, ...]) -> None:
    """Refuses an empty list of column names, a malformed name, and a name given twice.

    @param what: what the list belongs to, for the message
    @param columns: the column names
    @raise ValueError: if the list is empty, a name is malformed, or a name is given twice
    """
    if len(columns) == 0:
        raise ValueError(f"{what} has no column")
    for column in columns:
        check_name("column", column)
    if len(set(columns)) != len(columns):
        raise ValueError(f"{what} names a column twice: {list(columns)}")


@dataclass(frozen=True)
class Column:
    """A column of a table: its name and its type."""

    name: str
    type: ColumnType

    def __post_init__(self) -> None:
        """Refuses a malformed name and a type that is no ColumnType.

        @raise ValueError: if the name does not match ``[a-z_][a-z0-9_]*``
        @raise TypeError: if the type is no ColumnType
        """
        check_name("column", self.name)
        if not isinstance(self.type, ColumnType):
            raise TypeError(
                f"the type of column {self.name} is a ColumnType, not {self.type!r}"
            )


@dataclass(frozen=True)
class PrimaryKey:
    """The primary key of a table: one or more of its columns, in the order in which they form the key.

    A list of columns given to the constructor is kept as a tuple, so the key stays immutable and hashable.
    """

    columns: tuple[str, ...]

    def __post_init__(self) -> None:
        """Turns a list of columns into a tuple and refuses an empty key or a column named twice.

        @raise ValueError: if the key has no column, a name is malformed, or a column is named twice
        @raise TypeError: if the columns are no list or tuple, e.g. a single string
        """
        object.__setattr__(
            self, "columns", _as_tuple("the columns of a primary key", self.columns)
        )
        _check_column_list("a primary key", self.columns)

    def key_of(self, row: dict[str, Any]) -> tuple[KeyPart, ...]:
        """Returns the key of a row: always a tuple, also for a key of one column, e.g. ``(1,)`` or ``(1, 3)``.

        @param row: the row, with a value for every column of the key
        @return: the values of the key columns, in the order of the key
        @raise KeyError: if the row has no value for a key column
        """
        return tuple(row[column] for column in self.columns)


@dataclass(frozen=True)
class ForeignKey:
    """A foreign key: columns of a table whose values name a row of a target table by its primary key columns.

    The key may span several columns, e.g. lineitem ``(l_partkey, l_suppkey)`` names partsupp
    ``(ps_partkey, ps_suppkey)``, and its target may lie in another namespace. Lists given to the constructor are
    kept as tuples. Whether the target exists and the target columns are its primary key is checked when the table
    is created in the store, not here.
    """

    columns: tuple[str, ...]
    target_namespace: str
    target_table: str
    target_columns: tuple[str, ...]

    def __post_init__(self) -> None:
        """Turns lists of columns into tuples and checks the names and the number of columns.

        @raise ValueError: if a name is malformed, the target namespace is ``catalog``, a list of columns is empty
        or names a column twice, or the two lists differ in length
        @raise TypeError: if a list of columns is no list or tuple, e.g. a single string
        """
        object.__setattr__(
            self, "columns", _as_tuple("the columns of a foreign key", self.columns)
        )
        object.__setattr__(
            self, "target_columns", _as_tuple("the target columns", self.target_columns)
        )
        _check_column_list("a foreign key", self.columns)
        check_name("namespace", self.target_namespace)
        check_name("table", self.target_table)
        if self.target_namespace == CATALOG_NAMESPACE:
            raise ValueError(
                f"a foreign key cannot point into the namespace {CATALOG_NAMESPACE}"
            )
        _check_column_list("the target of a foreign key", self.target_columns)
        if len(self.columns) != len(self.target_columns):
            raise ValueError(
                f"foreign key {list(self.columns)} has {len(self.columns)} columns, "
                f"its target {list(self.target_columns)} {len(self.target_columns)}"
            )

    def to_record(self) -> dict[str, Any]:
        """Returns the foreign key as part of a catalog record, with lists of str.

        @return: the record, a plain dict
        """
        return {
            "columns": list(self.columns),
            "target_namespace": self.target_namespace,
            "target_table": self.target_table,
            "target_columns": list(self.target_columns),
        }

    @staticmethod
    def from_record(record: Any) -> "ForeignKey":
        """Reads a foreign key back from a record written by :meth:`to_record`.

        @param record: the record
        @return: the foreign key
        @raise ValueError: if the record has other keys or values of other types, or describes no valid foreign key
        """
        fields: dict[str, Any] = record_fields(
            record,
            {"columns", "target_namespace", "target_table", "target_columns"},
            "a foreign key",
        )
        return ForeignKey(
            record_str_tuple(fields["columns"], "a column of a foreign key"),
            record_str(fields["target_namespace"], "the target namespace"),
            record_str(fields["target_table"], "the target table"),
            record_str_tuple(fields["target_columns"], "a target column"),
        )


@dataclass(frozen=True)
class TableSchema:
    """The schema of a table: its namespace and name, its columns in order, its primary key and its foreign keys.

    A table lives in a namespace, like a table in a schema of PostgreSQL; the namespace ``catalog`` is reserved for
    the catalog itself, while a table may be called ``catalog``. Lists given to the constructor are kept as tuples.
    """

    namespace: str
    name: str
    columns: tuple[Column, ...]
    primary_key: PrimaryKey
    foreign_keys: tuple[ForeignKey, ...] = field(default=())

    def __post_init__(self) -> None:
        """Turns lists into tuples and checks names, columns and keys.

        Checks that the names match ``[a-z_][a-z0-9_]*`` and the namespace is not ``catalog``, that the columns are
        Columns with unique names, that the primary key and the foreign keys name existing columns, and that no
        column of the primary key is a DECIMAL (a key part is an int, a str or a date).

        @raise ValueError: if a check fails
        @raise TypeError: if a column, the primary key or a foreign key has the wrong type, or the columns or the
        foreign keys are no list or tuple
        """
        object.__setattr__(
            self, "columns", _as_tuple("the columns of a table", self.columns)
        )
        object.__setattr__(
            self, "foreign_keys", _as_tuple("the foreign keys", self.foreign_keys)
        )
        check_name("namespace", self.namespace)
        check_name("table", self.name)
        if self.namespace == CATALOG_NAMESPACE:
            raise ValueError(
                f"the namespace {CATALOG_NAMESPACE} is reserved for the catalog"
            )

        # the columns: at least one, each a Column, no name twice:
        if len(self.columns) == 0:
            raise ValueError(f"table {self.namespace}.{self.name} has no column")
        for column in self.columns:
            if not isinstance(column, Column):
                raise TypeError(f"a column of a table is a Column, not {column!r}")
        names: list[str] = [column.name for column in self.columns]
        if len(set(names)) != len(names):
            raise ValueError(
                f"table {self.namespace}.{self.name} has a column name twice: {names}"
            )

        # the primary key: existing columns, none of them a DECIMAL:
        if not isinstance(self.primary_key, PrimaryKey):
            raise TypeError(
                f"the primary key is a PrimaryKey, not {self.primary_key!r}"
            )
        for name in self.primary_key.columns:
            if self.column(name).type.kind is TypeKind.DECIMAL:
                raise ValueError(
                    f"column {name} of the primary key of {self.namespace}.{self.name} is a DECIMAL"
                )

        # the foreign keys: their columns exist in this table:
        for foreign_key in self.foreign_keys:
            if not isinstance(foreign_key, ForeignKey):
                raise TypeError(f"a foreign key is a ForeignKey, not {foreign_key!r}")
            for name in foreign_key.columns:
                self.column(name)

    def column(self, name: str) -> Column:
        """Returns the column of a name.

        @param name: the name of the column
        @return: the column
        @raise ValueError: if the table has no column of this name
        """
        for column in self.columns:
            if column.name == name:
                return column
        raise ValueError(f"table {self.namespace}.{self.name} has no column {name!r}")

    def check_row(self, row: Any) -> None:
        """Refuses a row that does not fit the schema.

        A row is a dict with exactly the columns of the table as keys; every value is accepted by the type of its
        column (see :meth:`ColumnType.accepts`), and no value is None, as columns are not nullable.

        @param row: the row
        @raise TypeError: if the row is no dict
        @raise ValueError: if a column is missing or unknown, a value is None, or a value is not accepted by the type
        of its column
        """
        if type(row) is not dict:  # pylint: disable=unidiomatic-typecheck
            raise TypeError(
                f"a row of {self.namespace}.{self.name} is a dict, not {row!r}"
            )

        # exactly the declared columns:
        declared: list[str] = [column.name for column in self.columns]
        missing: list[str] = [name for name in declared if name not in row]
        unknown: list[Any] = [name for name in row if name not in declared]
        if missing or unknown:
            raise ValueError(
                f"a row of {self.namespace}.{self.name} lacks the columns {missing} "
                f"and has the unknown columns {unknown}"
            )

        # every value of the type of its column, none of them None:
        for column in self.columns:
            value: Any = row[column.name]
            if value is None:
                raise ValueError(
                    f"column {column.name} of {self.namespace}.{self.name} is not nullable"
                )
            if not column.type.accepts(value):
                raise ValueError(
                    f"column {column.name} of {self.namespace}.{self.name} is a {column.type}, "
                    f"which does not accept {value!r}"
                )

    def to_record(self) -> dict[str, Any]:
        """Returns the schema as a catalog record: a plain dict of dicts, lists, str and int, which the JSON log
        writes and reads back unchanged (no tuples, no enum members, no key that starts with ``$``).

        @return: the record
        """
        return {
            "namespace": self.namespace,
            "name": self.name,
            "columns": [
                {"name": column.name, "type": column.type.to_record()}
                for column in self.columns
            ],
            "primary_key": list(self.primary_key.columns),
            "foreign_keys": [
                foreign_key.to_record() for foreign_key in self.foreign_keys
            ],
        }

    @staticmethod
    def from_record(
        record: Any, namespace: str | None = None, name: str | None = None
    ) -> "TableSchema":
        """Reads a schema back from a record written by :meth:`to_record`.

        The caller passes the namespace and the name it expects, e.g. those in the id the record was read from, so
        that a record stored under the wrong id is refused.

        @param record: the record
        @param namespace: the namespace the record must name; None to accept any
        @param name: the table name the record must name; None to accept any
        @return: the schema
        @raise ValueError: if the record has other keys or values of other types than :meth:`to_record` writes,
        names another namespace or table than expected, or describes no valid schema
        """
        fields: dict[str, Any] = record_fields(
            record,
            {"namespace", "name", "columns", "primary_key", "foreign_keys"},
            "a table",
        )
        record_namespace: str = record_str(fields["namespace"], "the namespace")
        record_name: str = record_str(fields["name"], "the table name")
        if namespace is not None and record_namespace != namespace:
            raise ValueError(
                f"the record names the namespace {record_namespace!r}, not {namespace!r}"
            )
        if name is not None and record_name != name:
            raise ValueError(
                f"the record names the table {record_name!r}, not {name!r}"
            )

        # the columns, each a dict of name and type:
        columns: list[Column] = []
        for column_record in record_list(fields["columns"], "the columns"):
            column_fields: dict[str, Any] = record_fields(
                column_record, {"name", "type"}, "a column"
            )
            columns.append(
                Column(
                    record_str(column_fields["name"], "the column name"),
                    ColumnType.from_record(column_fields["type"]),
                )
            )

        return TableSchema(
            record_namespace,
            record_name,
            tuple(columns),
            PrimaryKey(record_str_tuple(fields["primary_key"], "a key column")),
            tuple(
                ForeignKey.from_record(foreign_key)
                for foreign_key in record_list(
                    fields["foreign_keys"], "the foreign keys"
                )
            ),
        )
