# catalog-schema — Namespaces, tables and a schema-checking store
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/386
---
## Context

ExplainDB has no schema: the store keeps arbitrary objects, and the operators push dicts. To run TPC-H from SQL,
the system must know namespaces, tables, columns, types and keys: sqlglot needs the columns to resolve names, the
join graph uses the keys. The design follows the dataset layer of funqdb (`benchmarks/datasets/schema.py`), but
foreign keys stay values (no pointers) and may span several columns. As in PostgreSQL, whose system tables live
beside the user's tables, the catalog is data in the same transactional store, so a table definition is versioned,
logged and transactional like a row. The schema must be checked on every change of a row, and nothing should get
around that check, while the existing tests of the store keep using the store without any schema.

## Decision

- New package `system/catalog/`:
  - `types.py`: an own type vocabulary `INT` (64 bit, like Rust's `i64`; `bool` refused), `DECIMAL(p,s)`, `DATE`
    (not `datetime`) and `VARCHAR`, with `accepts(value)` and records for the store. No DuckDB type names.
  - `schema.py`: frozen `Column(name, type)`, `PrimaryKey(columns)` whose `key_of(row)` always gives a tuple,
    `ForeignKey(columns, target_table, target_columns)` over one or more columns, and `TableSchema`, which checks
    its names, keys and foreign keys when it is built.
- Ids follow `table-reads`: the reserved namespace `catalog` holds one record per namespace
  (`catalog/namespaces/<ns>/`) and one per table (`catalog/tables/<ns>/<table>/`); rows live under
  `<ns>/<table>/<key>/`. A namespace works like a PostgreSQL schema: a query may join tables of several
  namespaces, and a name without namespace is resolved through a default namespace (used from the SQL step on).
- `SchemaCheckingStore` decorates the indexed MVCC store: it implements the same interface, holds a reference to
  the store, and forwards every operation. Before it forwards a change (`insert_object`, `update_object`,
  `delete_object`, `put`, `bulkload`), it splits the id, reads the table's schema in the same transaction (so the
  catalog record is in the read set, and a concurrent change of the schema aborts the transaction), and checks:
  - a row: exactly the declared columns, every value accepted by its type, no `None`, and its primary key equal to
    the key in the id (so an update cannot change the key);
  - a delete: the table exists;
  - a record under `catalog/`: a valid namespace or table record; a table's namespace exists, and each foreign key
    names an existing table, that table's primary key and equal column types;
  - any other id (unknown namespace or table, wrong form) is refused.
  Reads, transactions and indexes are forwarded unchanged.
- Foreign keys are declared and checked when a table is created, not enforced when rows change.
- The schema is read once per transaction and table and kept until commit or abort, so a bulk load does not read
  the catalog per row.
- A write with autocommit runs check and write in one transaction of its own; writes in the load phase before the
  first transaction are refused by the decorated store.
- `catalog.py` offers helpers over the decorated store: `create_namespace`, `create_table`, `namespaces`,
  `table`, `tables`. They only read and write catalog records; all checks are in the decorator.
- The undecorated store stays as it is, and the existing store tests use it directly. The decorated store is the
  one a DBMS uses (wired into `PyDBMS` with the SQL step).
- A short tutorial page "The Catalog" shows ids, namespaces, the decorator and the comparison with PostgreSQL.

## Consequences

**Positive:** one place checks every change against the schema, and nothing written through the decorated store
gets around it; namespaces separate system data, TPC-H and other databases; the decorator pattern is shown at a
real example; catalog and rows share transactions, the log and recovery.
**Negative:** whoever uses the undecorated store can still write anything (documented); every change pays for a
check; foreign keys are not enforced.

## Out of scope & deferred

- `drop_table`, `drop_namespace` and changes of a table (`ALTER`).
- Enforcing foreign keys on insert, update and delete.
- NULL (nullable columns).
- Statistics in the catalog (row count, distinct values, min/max; `analyze`).
- Index metadata in the catalog instead of the in-memory index catalogue of `IndexedMVCC`.
- A catalog cache across transactions.

## Alternatives rejected

- The catalog as a Python dict beside the store: not versioned, logged or transactional.
- Checking only in `Catalog.insert_rows`: updates, deletes and direct store calls would get around it.
- Checking inside `MVCC.py`: the store would depend on the catalog, the store tests would need a switch, and a
  Rust source would change.
- One record per column, like `pg_attribute`: more objects and reads for no gain yet.
- DuckDB type names in the catalog, or separate INTEGER and BIGINT: ties the catalog to DuckDB; Python has one
  `int`.
- Pointers instead of foreign-key values (funqdb): joins compare values.
- Forwarding by `__getattr__`: hides from the reader and the type checker which operations are forwarded.

## Scope-shift 2026-12-18

The decision is delivered in two merge requests. This one (`catalog-schema`) brings the types, the schema classes
with all their checks, and the format of the catalog records with their round trip, without a store. The next one
(`schema-checking-store`) brings the decorator `SchemaCheckingStore`, the helpers in `catalog.py` and the tutorial
page. The review notes below apply to both.

<!-- notes below: skill never overwrites past this marker -->

### Design review by agy (2026-12-18), to apply in `/develop`

- Catalog records are only inserted: `update_object`, `delete_object`, `delete` and an overwriting `put` under
  `catalog/` are refused, as `ALTER` and drops are out of scope. `delete` (without transaction) is a checked write
  like the others.
- Every catalog record names its namespace; a foreign key names its target namespace and table, so it may point
  into another namespace. The namespace `catalog` is reserved; a table may be called `catalog`.
- Names of namespaces, tables and columns match `[a-z_][a-z0-9_]*`. Keys, foreign keys and their targets have no
  duplicate columns and are not empty; a foreign key names the target's primary key columns in their order, with
  equal types; a self-reference is checked against the table being created.
- `DECIMAL(p, s)` needs `1 <= p`, `0 <= s <= p`; a value is a finite `Decimal` with at most `p - s` digits before
  and at most `s` after the point (trailing zeros counted as written, so the value round-trips through the log).
  `INT` is exactly `int` within 64 bits, endpoints tested. A primary key has no `DECIMAL` column.
- A row's id must equal the id built from the row's key (`keys.object_id`), so non-canonical ids are refused; a
  delete's key has as many parts as the primary key. The decorator forwards a copy of the row (`dict(row)`).
- Catalog records are plain dicts with lists and strings (no tuples, no enum objects, no keys starting with `$`);
  reading them back checks the path, the names in the record and the exact types. Schema objects hold tuples.
- The schema cache per transaction is filled by reading through the store (so the record is in the read set),
  never holds misses, and is dropped on commit, abort, `commit_transactions`, `flush` and when a write aborts the
  transaction.
- Writes without a transaction: if the store runs with autocommit, the decorator runs check and write (all rows of
  a `bulkload`) in one transaction of its own and aborts it on any error; otherwise it refuses them. The decorator
  never ends the load phase of the store.
- The decorator forwards the whole public interface of `IndexedTransactionalKeyValueStore` by explicit methods
  (transactions, checked writes, reads with `where` and `prefix`, `get`, `size`, `flush`, `show`, indexes).
- Next MRs: `tpch-loader` writes through `create_namespace`, `create_table` and `insert_object`; `table-scan`
  takes `(store, namespace, table, TA_id)`; the SQL step maps `INT` to sqlglot's `BIGINT`.

Notes from the gate (2026-12-18):
- The namespace record (`catalog/namespaces/<ns>/`, e.g. `{"namespace": "tpch"}`) moves to `schema-checking-store`,
  where `create_namespace` writes it and the decorator checks it; this MR has only the table record.
- A DECIMAL zero fits every DECIMAL column whatever its exponent (`Decimal("0E+5")` in DECIMAL(2,2)): its value is
  0, and the log gives it back unchanged.
- A catalog record has plain `str` keys; any other key is refused with `ValueError`, like every other malformed
  record.
