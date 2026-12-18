# schema-checking-store — A store that checks every change against the catalog
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/390
---
## Context

`catalog-schema` brought the column types, the schema classes and the catalog record of a table, without a store.
The design of the whole catalog is recorded in [`catalog-schema`](../catalog-schema/DECISION.md), including the notes
of its design review; this MR delivers its second half. Until now the MVCC store accepts any object under any id,
so nothing ties a row to the schema of its table.

## Decision

- `system/catalog/schema_checking_store.py`: `SchemaCheckingStore` decorates an
  `IndexedTransactionalKeyValueStore`. It holds a reference to the store and implements its public interface by
  explicit methods: transactions, reads (`read_objects` with `where` and `prefix`, `read_object`, `get`), `size`,
  `flush`, `show` and the indexes are forwarded unchanged; every change (`insert_object`, `update_object`,
  `delete_object`, `put`, `delete`, `bulkload`) is checked first:
  - an id `<ns>/<table>/<key>/` of a row: the table's schema is read from the catalog in the same transaction, the
    row passes `TableSchema.check_row`, and the id equals `keys.object_id` of the row's key; a delete's key has as
    many parts as the primary key; a copy of the row is forwarded;
  - an id under `catalog/`: only an insert of a valid namespace record (`catalog/namespaces/<ns>/`,
    `{"namespace": "<ns>"}`) or table record (`catalog/tables/<ns>/<table>/`, `TableSchema.to_record`); the
    namespace of a table exists; every foreign key names an existing table (or the table itself), that table's
    primary key columns in their order, with equal types; records under `catalog/` are never updated or deleted;
  - any other id is refused with `ValueError`.
- The schema is read through the store, so its record is in the transaction's read set and a concurrent change of
  the catalog aborts the transaction; it is kept per transaction and table and dropped on commit, abort and when a
  write aborts the transaction.
- A change without a transaction id runs check and write (all rows of a `bulkload`) in one transaction of its own
  if the store runs with autocommit, and aborts it on any error; without autocommit it is refused. The decorator
  never ends the load phase of the store.
- `system/catalog/catalog.py`: helpers over a decorated store, `create_namespace`, `create_table`, `namespaces`,
  `table` and `tables`. They only write and read catalog records; every check is in the decorator.
- The undecorated store and its tests stay unchanged. Wiring the decorated store into `PyDBMS` comes with the SQL
  step.
- The tutorial page "Tables & the Catalog" gets a section on the decorator.

## Consequences

**Positive:** every change through the decorated store is checked in one place; the decorator pattern is shown at
a real example; catalog and rows share transactions, the log and recovery.
**Negative:** the undecorated store still accepts anything (documented); each change pays for a check; foreign keys
are checked when a table is created, not when rows change.

## Out of scope & deferred

As in `catalog-schema`: drops and `ALTER`, enforcing foreign keys on rows, NULL, statistics, index metadata in the
catalog, a catalog cache across transactions.

## Alternatives rejected

See `catalog-schema`; nothing new.

<!-- notes below: skill never overwrites past this marker -->

### Design review by agy (2026-12-18), to apply in `/develop`

- Catalog records are written as freshly built records (`TableSchema.to_record()`, `{"namespace": ns}`), never the
  caller's dict; rows as `dict(row)`. Reads are forwarded unchanged: the store copies on read (to verify in the POC;
  if not, the decorator copies).
- `catalog/namespaces/catalog/` is refused; ids under `catalog/` have exactly the parts of their kind; a namespace
  record is read strictly (`record_fields`, `record_str`, `check_name`).
- `update_object`, `delete_object` and `delete` on any id under `catalog/` raise `ValueError`, also if absent.
  `put` checks like `insert_object`. `bulkload` consumes its input once, checking and inserting item by item in one
  transaction; any error aborts all of it.
- A concurrent change of the catalog aborts a writer under `serializable`; under snapshot isolation only
  write-write conflicts do (catalog records are insert-only, so two creates of the same table still conflict).
- `TA_id=None` on `insert_object`, `update_object`, `delete_object` goes through the same autocommit path as `put`,
  `delete` and `bulkload`: autocommit is checked before any `begin_transaction` (so the load phase is never ended),
  and without it the call raises `RuntimeError` like the store. The decorator aborts its own transaction only if
  the store has not already aborted it, and never masks the store's error; `delete` keeps its contract (`KeyError`
  if the object is not visible).
- A stopped store (`LogWriteFailedError`) takes priority over a refusal by the schema, as in the store.
- Forwarded explicitly as well: `commit_transactions`, `show_transaction_dictionary`, `create_index`,
  `drop_index`, `get_suitable_indexes`; read-only properties `autocommit`, `isolation_level`, `stopped`. The class
  implements the same interface as the store (`IndexedACIDStore`).
- Schema cache: filled only from a successful read, never with a miss; dropped for a transaction on commit, abort,
  `commit_transactions` (each id, in `finally`) and on any error of a forwarded write; cleared entirely by `flush`.
- A self-reference is a foreign key whose target namespace and table equal the new table's. A delete checks the
  number of key parts only; a key of the wrong type does not exist and so deletes nothing (documented).
- `catalog.py`: every helper takes the decorated store and `TA_id: int | None`; `table` returns a `TableSchema` or
  `None`; `namespaces` and `tables` return sorted names; names are checked with `check_name` before ids are built.
