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

"""Helpers that create and list the namespaces and tables of the catalog in a schema-checking store."""

from system.catalog.schema import CATALOG_NAMESPACE, TableSchema, check_name
from system.catalog.schema_checking_store import (
    NAMESPACES,
    TABLES,
    SchemaCheckingStore,
    namespace_record_id,
    table_record_id,
)
from system.stores.keys import split_object_id, table_prefix


def create_namespace(
    store: SchemaCheckingStore, namespace: str, TA_id: int | None
) -> None:
    """Creates a namespace by inserting its catalog record ``{"namespace": <namespace>}``.

    @param store: the store
    @param namespace: the name of the namespace, e.g. ``tpch``
    @param TA_id: the transaction id; None runs in a transaction of its own and needs autocommit
    @raise ValueError: if the name is malformed or ``catalog``
    @raise DuplicateKeyError: if the namespace exists already
    """
    store.insert_object(namespace_record_id(namespace), {"namespace": namespace}, TA_id)


def create_table(
    store: SchemaCheckingStore, schema: TableSchema, TA_id: int | None
) -> None:
    """Creates a table by inserting its catalog record (see :meth:`TableSchema.to_record`).

    @param store: the store
    @param schema: the schema of the table
    @param TA_id: the transaction id; None runs in a transaction of its own and needs autocommit
    @raise ValueError: if the namespace does not exist or a foreign key names no primary key of an existing table
    @raise DuplicateKeyError: if the table exists already
    """
    store.insert_object(
        table_record_id(schema.namespace, schema.name), schema.to_record(), TA_id
    )


def namespaces(store: SchemaCheckingStore, TA_id: int | None) -> list[str]:
    """Returns the names of all namespaces, sorted.

    @param store: the store
    @param TA_id: the transaction id; None reads in a transaction of its own and needs autocommit
    @return: the sorted names
    """
    records: list[tuple[str, object]] = store.read_objects(
        TA_id, prefix=table_prefix(CATALOG_NAMESPACE, NAMESPACES)
    )
    return sorted(split_object_id(record_id)[2][0] for record_id, _ in records)


def table(
    store: SchemaCheckingStore, namespace: str, name: str, TA_id: int | None
) -> TableSchema | None:
    """Returns the schema of a table, or None if it does not exist.

    @param store: the store
    @param namespace: the namespace of the table
    @param name: the name of the table
    @param TA_id: the transaction id; None reads in a transaction of its own and needs autocommit
    @return: the schema, or None
    @raise ValueError: if a name is malformed
    """
    record: object | None = store.read_object(TA_id, table_record_id(namespace, name))
    if record is None:
        return None
    return TableSchema.from_record(record, namespace, name)


def tables(store: SchemaCheckingStore, namespace: str, TA_id: int | None) -> list[str]:
    """Returns the names of all tables of a namespace, sorted.

    @param store: the store
    @param namespace: the namespace
    @param TA_id: the transaction id; None reads in a transaction of its own and needs autocommit
    @return: the sorted names; empty for a namespace without tables or one that does not exist
    @raise ValueError: if the name of the namespace is malformed
    """
    check_name("namespace", namespace)
    # the records of the tables of <namespace> are those under catalog/tables/<namespace>/:
    prefix: str = table_prefix(CATALOG_NAMESPACE, TABLES) + namespace + "/"
    records: list[tuple[str, object]] = store.read_objects(TA_id, prefix=prefix)
    return sorted(split_object_id(record_id)[2][1] for record_id, _ in records)
