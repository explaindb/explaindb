# table-scan — Scanning a table of the store
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/392
---
## Context

The operators read relations from a list in memory (`Relation`), from a pickle file (`Scan`) or as batches
(`VectorizedScan`). Once tables live in the store (`table-reads`, `table-catalog`), a plan needs a leaf that reads
one table of the store. The SQL step needs this leaf to run anything, so it should not wait for the plan work.

## Decision

- `TableScan(store, namespace, table, TA_id)` in `operators.py` and `VectorizedTableScan` in
  `vectorized_operators.py` read the table with a prefix read in the given transaction and push its rows (dicts)
  or batches of them; the check of column names of `VectorizedScan` becomes a helper both scans use.
- The store parameter is typed with an interface, so `operators.py` does not import the store package.
- The rows come in the order of the store, which is deterministic only within one store; tests compare results as
  multisets. SQL promises no order without ORDER BY.
- `compile` raises `NotImplementedError`, as for `Relation`: generated code cannot reach a store object. numpy
  mode is left out for now. `dump` prints the table's name.
- Tests push the rows of a two-table store through `Filter` and `Collect` in interpreted and vectorized mode with
  equal results, and check that a row written by a concurrent uncommitted transaction is not scanned.

## Consequences

**Positive:** plans can read tables of the store in a transaction; the SQL step can run queries.
**Negative:** compiled and numpy modes cannot read the store yet.

## Out of scope & deferred

- A compiled table scan (the generated code would need a handle to the store).
- A numpy table scan (columns from dict rows).
- Index scans.

## Alternatives rejected

- The scan in `table-reads`: that MR is about storage.
- The scan with the plan work: the SQL step needs it earlier.
- Loading a whole table into a `Relation` first: copies the table and hides the transaction.

<!-- notes below: skill never overwrites past this marker -->

### Design review by agy (2026-12-18), to apply in `/develop`

The catalog MR named `table-catalog` above became `catalog-schema` and `schema-checking-store`.
- `TableScan(store, namespace, table, TA_id)` and `VectorizedTableScan(store, namespace, table, TA_id,
  batch_size=1024)` (a `VectorizedOperator[PythonBatch]`, `batch_size` checked as in `VectorizedScan`) build the
  prefix with `keys.table_prefix` (a pure helper module; no store class is imported), refuse the namespace
  `catalog`, and take an `int` transaction id (no `None`, so all scans of a plan read one snapshot). They never
  begin, commit or abort; `read_objects` runs in `interpret_open`, so a plan sees the transaction's own writes up
  to that moment.
- Whether a table exists is checked by the layer that builds the plan (the catalog), not by the scan: a scan of a
  missing table pushes nothing. The scan works on decorated and undecorated stores, typed by one `Protocol` of
  `read_objects` shared by both operator modules.
- The store copies on read (`read_object`, `read_objects` return deep copies), so rows can be pushed as they are.
- Column order: the schema-checking store writes every row with its columns in schema order, so all rows of a
  table share one order; `VectorizedTableScan` compares the set of columns, not their order.
- Row order is not specified by the scan; it depends on the store and its history.
- `dump` prints the qualified name, e.g. `TableScan(tpch.orders)`; `compile` raises `NotImplementedError` in both.
- Tests: own writes, a concurrent commit after the transaction began (not seen), deleted rows, an empty table,
  `part`/`partsupp` and the same table name in two namespaces, batch boundaries and invalid `batch_size`, all four
  column types and escaped string keys, refused arguments, `dump`, and both store kinds.

### Notes from the review gate

- `VectorizedOperator` has no `compile`, so only `TableScan.compile` raises `NotImplementedError`.
- `VectorizedTableScan` reuses the column check of `VectorizedScan`: all rows must have the same columns in the same
  order (the schema-checking store writes them in schema order), so both scans give the same tuples on any store.
- The scans refuse names that do not match the names of the catalog (`[a-z_][a-z0-9_]*`).
