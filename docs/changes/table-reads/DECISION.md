# table-reads — Reads of one table and of one object in the MVCC store
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/384
---
## Context

All tables of a database and the catalog live in one transactional key-value store, so that one transaction can
span several tables. A table is a prefix of the object id. Today `read_objects` evaluates its where clause on
every object of the store, and validation (method 1 re-runs a read, method 2 evaluates each read clause on every
object written meanwhile) does the same. The predicates of `predicate-expressions` raise a `KeyError` for a
missing column, so a predicate on `lineitem` must never see a row of `orders` or a catalog record. The catalog
also needs to read exactly one object and to insert a row so that two concurrent inserts of the same key cannot
both commit; today the private `_insert` records no read, and the second insert silently replaces the first.

## Decision

- Object ids have the form `<namespace>/<table>/<key>/`, e.g. `tpch/lineitem/1/3/`. A namespace is a top-level
  name like a PostgreSQL schema (`tpch`, `mydb`); `catalog` is reserved for the catalog. A new module
  `system/stores/keys.py` builds and splits such ids: every part ends with `/`, and `%` and `/` inside a text key
  are written as `%25` and `%2F`, so no id is the prefix of another (`tpch/part/` is no prefix of
  `tpch/partsupp/`, `…/1/` none of `…/12/`). Key parts may be `int`, `str` or `date`; a `Decimal` key is refused,
  as equal values with different digits would give two ids.
- `read_objects(…, prefix: str = "")` reads only ids that start with the prefix. The empty prefix is today's
  behaviour, so every existing caller and test keeps working. A read-set entry always records its prefix, and both
  validation methods check the prefix before they evaluate a where clause. `IndexedMVCC` forwards the prefix.
- `read_object(TA_id, object_id)` returns the version the transaction sees and records the id in a set
  `read_ids` of the transaction, also when the object is absent. `insert_object(object_id, obj, TA_id)` raises a
  `KeyError` if the transaction sees the object and records the id the same way; it replaces `_insert`. A read
  answered by the transaction's own uncommitted write is not recorded.
- Validation compares `read_ids` with the ids written by transactions that committed meanwhile, without a scan, in
  both methods; an id that changed between the snapshot and the commit aborts the transaction. So two concurrent
  inserts of the same key cannot both commit, and a bulk load also works with brute-force validation.
- The tutorial page on MVCC gets a section on tables as prefixes, with the phantom schedule across two tables and
  the schedule of two concurrent inserts.
- `MVCC.py` is a source of the Rust port. Its check (`generated_rust_check`) is already red on main, because log,
  recovery and group commit were never ported; the user accepts that it stays red until the Rust port at the end.

## Consequences

**Positive:** reads and validation of one table never touch another table; inserts are safe under concurrency;
the existing store tests stay unchanged apart from one read-set assertion.
**Negative:** a prefix read still passes over all ids (3 ms for the 87,000 ids of TPC-H at scale factor 0.01);
every read-set entry has one more field; the Rust port has more to catch up.

## Out of scope & deferred

- A sorted index of ids, so a table scan touches only its own ids.
- Cheaper copies of rows on reading (`dict(row)` instead of a deep copy: 0.01 s instead of 0.37 s for TPC-H).
- Indexes per table, and indexes that read dict rows (`dict-rows-in-indexes`).
- The new methods in the `ACIDStore` interface, once a second store implements them.
- The exhaustive schedule test for these operations (`serializability-check-tables`).

## Alternatives rejected

- One store per table: no transactions across tables.
- The prefix as a where clause: a clause sees only the object, not its id.
- The table name as a column of each row: wastes a column and breaks "a row holds exactly its declared columns".
- A missing column as "does not match": hides typos (`predicate-expressions`).
- An exact read as a prefix read with a where clause: one pass over all ids per row.
- Prefix reads in a subclass outside `MVCC.py`, to spare the Rust source: the validation would have to be copied.
- Two MRs for prefix reads and exact reads: both change the read set and the validation loop, reviewed once here.

<!-- notes below: skill never overwrites past this marker -->

### Design review by agy (2026-12-18), to apply in `/develop`

- `keys.py` API: `table_prefix(namespace, table) -> "ns/table/"`,
  `object_id(namespace, table, key) -> "ns/table/k1/k2/"` and
  `split_object_id(object_id) -> (namespace, table, key parts as str)`. Namespace and table names are non-empty
  and hold neither `/` nor `%`; `catalog` is an ordinary name here, its reservation belongs to the catalog. A key is a
  non-empty tuple of parts of exactly `int` (no `bool`), `str` or `date` (no `datetime`); a date is written as
  `isoformat()`. Escaping writes `%` as `%25` and then `/` as `%2F`; splitting undoes both in one pass and refuses any
  other `%`. Splitting loses the types of the key parts (`1` and `"1"` give the same id), which the docstring says.
- The invariant is: no table prefix is a prefix of another table prefix, and within one table of fixed key arity no
  row id is a prefix of another.
- `read_object(TA_id, object_id)` returns a deep copy of the version the transaction sees, or None if there is
  none (the store never holds None). `insert_object` raises `DuplicateKeyError`, a subclass of `KeyError`, so a caller
  can tell it from an unknown transaction. Both record the id before they raise or return, unless the transaction's
  own write answers; `TA_id=None` runs them in a transaction of their own through `self.read_object` /
  `self.insert_object`.
- Validation of `read_ids` in both methods only looks at ids written by transactions that committed meanwhile, both
  versions read with `ignore_wip=True`, compared with `is` first and then `!=`.
- `read_objects` refuses a prefix that is no `str`, and forwards it under autocommit; `IndexedMVCC` filters the
  candidates of an index by the prefix before sorting them.
- `commit_transaction` aborts the transaction when its validation raises (as `commit_transactions` already does) and
  raises `TransactionAbortedException` with the error as cause, so a predicate that fails on a row of another shape
  (e.g. under the empty prefix) no longer leaves the transaction open. A test covers rows of two tables.
- `TDEntry.read_ids` has a default, so existing constructions keep working.
- Consequence: while `generated_rust_check` is red on main, the job `pages` does not publish, so the new tutorial
  section appears on the pages only after the Rust port. `test_store_anomalies.py` is a port source as well.
