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

"""A decorator of the indexed MVCC store that checks every change against the schemas in the catalog."""

from collections.abc import Callable
from typing import Any, Iterator

from system.catalog.records import record_fields, record_str
from system.catalog.schema import CATALOG_NAMESPACE, TableSchema, check_name
from system.interfaces.indexing.Index import IndexProperties
from system.interfaces.stores import IndexedACIDStore
from system.query_processing.predicates import Clause
from system.stores.IndexedMVCC import IndexedTransactionalKeyValueStore
from system.stores.keys import object_id as row_id
from system.stores.keys import split_object_id
from system.stores.MVCC import (
    IsolationLevel,
    LogWriteFailedError,
    TransactionAbortedException,
)

# the two "tables" of the namespace catalog: one record per namespace and one per table:
NAMESPACES: str = "namespaces"
TABLES: str = "tables"


def namespace_record_id(namespace: str) -> str:
    """Returns the id of the catalog record of a namespace, e.g. ``catalog/namespaces/tpch/``.

    @param namespace: the name of the namespace
    @return: the id of its record
    @raise ValueError: if the name does not match ``[a-z_][a-z0-9_]*``
    """
    check_name("namespace", namespace)
    return row_id(CATALOG_NAMESPACE, NAMESPACES, (namespace,))


def table_record_id(namespace: str, table: str) -> str:
    """Returns the id of the catalog record of a table, e.g. ``catalog/tables/tpch/lineitem/``.

    @param namespace: the name of the namespace of the table
    @param table: the name of the table
    @return: the id of its record
    @raise ValueError: if a name does not match ``[a-z_][a-z0-9_]*``
    """
    check_name("namespace", namespace)
    check_name("table", table)
    return row_id(CATALOG_NAMESPACE, TABLES, (namespace, table))


class SchemaCheckingStore(IndexedACIDStore):
    """A store that checks every change against the catalog before it hands it on to the store it decorates.

    The decorator holds a reference to an :class:`IndexedTransactionalKeyValueStore` and offers the same operations,
    each by an explicit method. Reads, transactions and indexes are handed on unchanged. A change (insert_object,
    update_object, delete_object, put, delete, bulkload) is checked first:

    - a row ``<namespace>/<table>/<key>/``: the schema of its table is read from the catalog in the same
      transaction, the row passes :meth:`TableSchema.check_row`, and the id is the one built from the row's key; a
      delete names as many key parts as the primary key has columns;
    - a catalog record ``catalog/namespaces/<namespace>/`` or ``catalog/tables/<namespace>/<table>/``: only inserted,
      never updated or deleted; a table's namespace exists, and every foreign key names an existing table (or the
      table itself), that table's primary key columns in their order, with equal types;
    - any other id is refused with ValueError.

    The schema of a table is read through the store, so its record is in the read set of the transaction. It is kept
    per transaction and table until the transaction commits or aborts, so a bulk load reads the catalog only once
    per table. A change without a transaction id runs in a transaction of its own if the store runs with autocommit
    and is refused otherwise; the decorator never ends the load phase of the store.
    """

    def __init__(self, store: IndexedTransactionalKeyValueStore) -> None:
        """Decorates a store.

        @param store: the store that keeps the rows and the catalog
        """
        # the persistence layer of the decorated store, which may be None (see ACIDStore.__init__):
        super().__init__(store.persistence_layer)  # pyright: ignore[reportArgumentType]
        self.store: IndexedTransactionalKeyValueStore = store

        # the schemas read per transaction, by (namespace, table); only schemas that were found:
        self._schemas: dict[int, dict[tuple[str, str], TableSchema]] = {}

    # the settings of the store, read-only:

    @property
    def autocommit(self) -> bool:
        """Whether a change without a transaction id runs in a transaction of its own (see the store)."""
        return self.store.autocommit

    @property
    def isolation_level(self) -> IsolationLevel:
        """The isolation level of the store."""
        return self.store.isolation_level

    @property
    def stopped(self) -> bool:
        """Whether the store is stopped after a failed write to its log (see the store)."""
        return self.store.stopped

    # transactions, forwarded; ending a transaction drops its schemas:

    def begin_transaction(self) -> int:
        """See :meth:`TransactionalKeyValueStore.begin_transaction`."""
        return self.store.begin_transaction()

    def commit_transaction(self, TA_id: int) -> None:
        """See :meth:`TransactionalKeyValueStore.commit_transaction`."""
        try:
            self.store.commit_transaction(TA_id)
        finally:
            self._drop_schemas(TA_id)

    def commit_transactions(
        self, TA_ids: list[int]
    ) -> dict[int, TransactionAbortedException | None]:
        """See :meth:`TransactionalKeyValueStore.commit_transactions`."""
        try:
            return self.store.commit_transactions(TA_ids)
        finally:
            for TA_id in TA_ids:
                self._drop_schemas(TA_id)

    def abort_transaction(self, TA_id: int) -> None:
        """See :meth:`IndexedTransactionalKeyValueStore.abort_transaction`."""
        try:
            self.store.abort_transaction(TA_id)
        finally:
            self._drop_schemas(TA_id)

    def show_transaction_dictionary(self) -> None:
        """See :meth:`TransactionalKeyValueStore.show_transaction_dictionary`."""
        self.store.show_transaction_dictionary()

    # reads, forwarded:

    def read_objects(
        self,
        TA_id: int | None,
        where: Clause | None = None,
        collect_read_clause: bool = True,
        prefix: str = "",
    ) -> list[tuple[str, object]]:
        """See :meth:`TransactionalKeyValueStore.read_objects`."""
        return self.store.read_objects(TA_id, where, collect_read_clause, prefix)

    def read_object(self, TA_id: int | None, object_id: str) -> object | None:
        """See :meth:`TransactionalKeyValueStore.read_object`."""
        return self.store.read_object(TA_id, object_id)

    def get(self, object_id: str) -> Iterator[object]:
        """See :meth:`TransactionalKeyValueStore.get`."""
        return self.store.get(object_id)

    def size(self) -> int:
        """See :meth:`VersionedKeyValueStore.size`."""
        return self.store.size()

    def flush(self, object_id: str | None = None) -> None:
        """See :meth:`VersionedKeyValueStore.flush`.

        Also forgets the schemas read by all transactions.
        """
        try:
            self.store.flush(object_id)
        finally:
            self._schemas.clear()

    def show(self) -> None:
        """See :meth:`VersionedKeyValueStore.show`."""
        self.store.show()

    # indexes, forwarded:

    def create_index(self, index_name: str, attribute: str, operator: str) -> None:
        """See :meth:`IndexedTransactionalKeyValueStore.create_index`."""
        self.store.create_index(index_name, attribute, operator)

    def drop_index(self, index_name: str) -> None:
        """See :meth:`IndexedTransactionalKeyValueStore.drop_index`."""
        self.store.drop_index(index_name)

    def get_suitable_indexes(
        self, attribute: str, operator: str
    ) -> Iterator[IndexProperties]:
        """See :meth:`IndexedACIDStore.get_suitable_indexes`."""
        return self.store.get_suitable_indexes(attribute, operator)

    # changes in a transaction, checked:

    def insert_object(self, object_id: str, _object: object, TA_id: int | None) -> None:
        """See :meth:`TransactionalKeyValueStore.insert_object`.

        Inserts a row or a catalog record only if it passes the checks of the class docstring; the store gets a copy
        of a row and a freshly built catalog record, never the caller's object.

        @raise ValueError: if the id is no row id of an existing table and no valid catalog id, or the row or record
        is refused
        @raise LogWriteFailedError: if the store is stopped, before any check
        """
        self._refuse_if_stopped()
        if TA_id is None:
            self._run_as_own_transaction(
                "insert_object",
                lambda own_TA_id: self.insert_object(object_id, _object, own_TA_id),
            )
            return
        checked: dict[str, Any] = self._checked_insert(object_id, _object, TA_id)
        self._forward_write(
            TA_id, lambda: self.store.insert_object(object_id, checked, TA_id)
        )

    def update_object(
        self, object_id: str, updated_object: object, TA_id: int | None
    ) -> None:
        """See :meth:`TransactionalKeyValueStore.update_object`.

        Writes a row only if it passes the checks of the class docstring; the store gets a copy of it, its columns in the
        order of the schema.

        @raise ValueError: if the id is under ``catalog/`` (catalog records are never updated), is no row id of an
        existing table, or the row is refused
        @raise LogWriteFailedError: if the store is stopped, before any check
        """
        self._refuse_if_stopped()
        if TA_id is None:
            self._run_as_own_transaction(
                "update_object",
                lambda own_TA_id: self.update_object(
                    object_id, updated_object, own_TA_id
                ),
            )
            return
        row: dict[str, Any] = self._checked_row(object_id, updated_object, TA_id)
        self._forward_write(
            TA_id, lambda: self.store.update_object(object_id, row, TA_id)
        )

    def delete_object(self, object_id: str, TA_id: int | None) -> None:
        """See :meth:`TransactionalKeyValueStore.delete_object`.

        Deletes a row only if its id names an existing table and as many key parts as its primary key has columns.
        A key part of the wrong type, e.g. ``abc`` for an INT column, names no row that can exist, so the store has no
        entry for the id and raises KeyError, writing nothing.

        @raise ValueError: if the id is under ``catalog/`` (catalog records are never deleted), is no row id of an
        existing table, or has the wrong number of key parts
        @raise KeyError: if the store has no entry for the id
        @raise LogWriteFailedError: if the store is stopped, before any check
        """
        self._refuse_if_stopped()
        if TA_id is None:
            self._run_as_own_transaction(
                "delete_object",
                lambda own_TA_id: self.delete_object(object_id, own_TA_id),
            )
            return
        self._check_delete(object_id, TA_id)
        self._forward_write(TA_id, lambda: self.store.delete_object(object_id, TA_id))

    # changes without a transaction id, checked:

    def put(self, object_id: str, _object: object) -> None:
        """See :meth:`TransactionalKeyValueStore.put`.

        Inserts like :meth:`insert_object` in a transaction of its own; needs autocommit, as the decorator never
        loads the initial state.

        @raise RuntimeError: if the store runs without autocommit
        """
        self._run_as_own_transaction(
            "put", lambda TA_id: self.insert_object(object_id, _object, TA_id)
        )

    def delete(self, object_id: str, _object: object = None) -> None:
        """See :meth:`TransactionalKeyValueStore.delete`.

        Deletes like :meth:`delete_object` in a transaction of its own.

        @raise RuntimeError: if the store runs without autocommit
        @raise KeyError: if the object does not exist or is deleted already
        """
        assert _object is None

        def delete_visible(TA_id: int) -> None:
            """Deletes the row in TA <TA_id>; raises KeyError if TA <TA_id> does not see it."""
            self._check_delete(object_id, TA_id)
            if self.store.read_object(TA_id, object_id) is None:
                raise KeyError(f"object {object_id} not found in the store")
            self._forward_write(
                TA_id, lambda: self.store.delete_object(object_id, TA_id)
            )

        self._run_as_own_transaction("delete", delete_visible)

    def bulkload(self, input_data: Iterator[tuple[str, object]]) -> None:
        """See :meth:`TransactionalKeyValueStore.bulkload`.

        Reads <input_data> once and inserts item by item like :meth:`insert_object`, all in one transaction of its
        own: any error aborts all of it.

        @raise RuntimeError: if the store runs without autocommit
        """

        def insert_all(TA_id: int) -> None:
            """Inserts every object of <input_data> in TA <TA_id>."""
            for object_id, _object in input_data:
                self.insert_object(object_id, _object, TA_id)

        self._run_as_own_transaction("bulkload", insert_all)

    # helpers:

    def _refuse_if_stopped(self) -> None:
        """Raises LogWriteFailedError if the store is stopped, so that this error comes before a refusal by a schema.

        @raise LogWriteFailedError: if the store is stopped
        """
        if self.store.stopped:
            raise LogWriteFailedError(
                "the store is stopped: a commit or a load failed while writing to the log"
            )

    def _drop_schemas(self, TA_id: int) -> None:
        """Forgets the schemas read by a transaction.

        @param TA_id: the transaction id
        """
        self._schemas.pop(TA_id, None)

    def _forward_write(self, TA_id: int, write: Callable[[], None]) -> None:
        """Runs a write of the store and forgets the schemas of the transaction if it raises, as the store may have
        aborted the transaction.

        @param TA_id: the transaction id of the write
        @param write: the call of the store
        """
        try:
            write()
        except BaseException:
            self._drop_schemas(TA_id)
            raise

    def _run_as_own_transaction(
        self, operation: str, work: Callable[[int], None]
    ) -> None:
        """Runs a change without a transaction id in a transaction of its own: begin, check and write, commit.

        If <work> raises, the transaction is aborted unless the store has ended it already, and the error is passed
        on unchanged.

        @param operation: the name of the operation, for the message
        @param work: the checks and writes, called with the id of the new transaction
        @raise RuntimeError: if the store runs without autocommit; no transaction is begun, so the load phase of the
        store goes on
        """
        if not self.store.autocommit:
            raise RuntimeError(
                f"{operation} without a transaction id needs autocommit=True"
            )
        TA_id: int = self.begin_transaction()
        try:
            work(TA_id)
        except BaseException:
            # abort only a transaction the store still runs (a failed write may have aborted it), so that an error of
            # the abort cannot hide the one of <work>:
            if TA_id in self.store.TD:
                self.abort_transaction(TA_id)
            self._drop_schemas(TA_id)
            raise
        self.commit_transaction(TA_id)

    def _schema(self, namespace: str, table: str, TA_id: int) -> TableSchema:
        """Returns the schema of a table as TA <TA_id> sees it, read through the store and kept for the transaction.

        @param namespace: the namespace of the table
        @param table: the name of the table
        @param TA_id: the transaction id
        @return: the schema
        @raise ValueError: if the table does not exist
        """
        schemas: dict[tuple[str, str], TableSchema] = self._schemas.get(TA_id, {})
        if (namespace, table) in schemas:
            return schemas[(namespace, table)]
        record: object | None = self.store.read_object(
            TA_id, table_record_id(namespace, table)
        )
        if record is None:
            raise ValueError(f"table {namespace}.{table} does not exist")
        schema: TableSchema = TableSchema.from_record(record, namespace, table)
        self._schemas.setdefault(TA_id, {})[(namespace, table)] = schema
        return schema

    def _checked_row(self, object_id: str, row: object, TA_id: int) -> dict[str, Any]:
        """Checks a row against the schema of its table and returns the copy to write.

        @param object_id: the id of the row
        @param row: the row
        @param TA_id: the transaction id
        @return: a copy of the row, its columns in the order of the schema
        @raise ValueError: if the id is under ``catalog/``, names no existing table, or is not the id of the row's
        key, or the row does not fit the schema
        @raise TypeError: if the row is no dict
        """
        namespace, table, _ = split_object_id(object_id)
        if namespace == CATALOG_NAMESPACE:
            raise ValueError(f"the catalog record {object_id} cannot be changed")
        schema: TableSchema = self._schema(namespace, table, TA_id)
        schema.check_row(row)
        assert isinstance(row, dict)
        expected: str = row_id(namespace, table, schema.primary_key.key_of(row))
        if object_id != expected:
            raise ValueError(
                f"the row with the key {schema.primary_key.key_of(row)} has the id {expected}, not {object_id}"
            )
        # a copy with the columns in the order of the schema, so all rows of a table share one column order:
        return {column.name: row[column.name] for column in schema.columns}

    def _check_delete(self, object_id: str, TA_id: int) -> None:
        """Checks that an id names a row of an existing table with as many key parts as its primary key.

        @param object_id: the id
        @param TA_id: the transaction id
        @raise ValueError: if the id is under ``catalog/``, names no existing table, or has the wrong number of key
        parts
        """
        namespace, table, key = split_object_id(object_id)
        if namespace == CATALOG_NAMESPACE:
            raise ValueError(f"the catalog record {object_id} cannot be deleted")
        schema: TableSchema = self._schema(namespace, table, TA_id)
        if len(key) != len(schema.primary_key.columns):
            raise ValueError(
                f"the id {object_id} has {len(key)} key parts, the primary key of {namespace}.{table} "
                f"{len(schema.primary_key.columns)}"
            )

    def _checked_insert(
        self, object_id: str, _object: object, TA_id: int
    ) -> dict[str, Any]:
        """Checks a row or catalog record to insert and returns what to write.

        @param object_id: the id
        @param _object: the row or record
        @param TA_id: the transaction id
        @return: a copy of the row, or the freshly built catalog record
        @raise ValueError: if the id is of no known form, or the row or record is refused
        """
        namespace, table, key = split_object_id(object_id)
        if namespace != CATALOG_NAMESPACE:
            return self._checked_row(object_id, _object, TA_id)
        # a catalog id has only one spelling: its names match [a-z_][a-z0-9_]*, so they hold no escape:
        if table == NAMESPACES and len(key) == 1:
            return self._checked_namespace_record(key[0], _object)
        if table == TABLES and len(key) == 2:
            return self._checked_table_record(key[0], key[1], _object, TA_id)
        raise ValueError(f"{object_id} is no id of a catalog record")

    @staticmethod
    def _checked_namespace_record(namespace: str, record: object) -> dict[str, Any]:
        """Checks the record of a namespace and returns it freshly built.

        @param namespace: the namespace named by the id
        @param record: the record, e.g. ``{"namespace": "tpch"}``
        @return: the record to write
        @raise ValueError: if the name is malformed or ``catalog``, or the record is malformed or names another
        namespace
        """
        check_name("namespace", namespace)
        if namespace == CATALOG_NAMESPACE:
            raise ValueError(
                f"the namespace {CATALOG_NAMESPACE} is reserved for the catalog"
            )
        fields: dict[str, Any] = record_fields(record, {"namespace"}, "a namespace")
        if record_str(fields["namespace"], "the namespace") != namespace:
            raise ValueError(
                f"the record names the namespace {fields['namespace']!r}, not {namespace!r}"
            )
        return {"namespace": namespace}

    def _checked_table_record(
        self, namespace: str, table: str, record: object, TA_id: int
    ) -> dict[str, Any]:
        """Checks the record of a table against the catalog and returns it freshly built.

        @param namespace: the namespace named by the id
        @param table: the table named by the id
        @param record: the record, as :meth:`TableSchema.to_record` writes it
        @param TA_id: the transaction id
        @return: the record to write
        @raise ValueError: if the record is malformed or names another table, the namespace does not exist, or a
        foreign key names no existing table, not its primary key columns in their order, or columns of other types
        """
        schema: TableSchema = TableSchema.from_record(record, namespace, table)
        if self.store.read_object(TA_id, namespace_record_id(namespace)) is None:
            raise ValueError(f"namespace {namespace} does not exist")

        # every foreign key names the primary key of an existing table, or of the new table itself:
        for foreign_key in schema.foreign_keys:
            target: TableSchema = (
                schema
                if (foreign_key.target_namespace, foreign_key.target_table)
                == (namespace, table)
                else self._schema(
                    foreign_key.target_namespace, foreign_key.target_table, TA_id
                )
            )
            if foreign_key.target_columns != target.primary_key.columns:
                raise ValueError(
                    f"foreign key {list(foreign_key.columns)} names {list(foreign_key.target_columns)}, not the "
                    f"primary key {list(target.primary_key.columns)} of {target.namespace}.{target.name}"
                )
            for column, target_column in zip(
                foreign_key.columns, foreign_key.target_columns
            ):
                if schema.column(column).type != target.column(target_column).type:
                    raise ValueError(
                        f"column {column} is a {schema.column(column).type}, its target {target_column} "
                        f"a {target.column(target_column).type}"
                    )
        return schema.to_record()
