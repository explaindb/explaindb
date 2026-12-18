# tpch-loader — TPC-H in the store
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/391
---
## Context

The goal of the roadmap is to run TPC-H in ExplainDB and compare the results with DuckDB, as funqdb's benchmarks
do (`benchmarks/datasets/tpch/tpch_dataset.py`). `duckdb==1.1.3` is already a dependency of ExplainDB (used by two
notebooks), and its `tpch` extension is linked into the wheels for macOS and Linux, so `CALL dbgen(sf=0.01)` needs
no download and runs in under 0.1 s. DuckDB's tables carry no primary or foreign keys.

## Decision

- New package `system/datasets/` with `tpch.py`:
  - primary and foreign keys declared by hand, as in funqdb, plus the composite foreign key
    `lineitem (l_partkey, l_suppkey) → partsupp`; the tables in an order in which every referenced table comes
    first;
  - `generate_tpch(scale_factor=0.01)`: `LOAD tpch` (no `INSTALL`) and `CALL dbgen`;
  - `column_type_of(duckdb_type)`: the only place that knows DuckDB's type names (`INTEGER` and `BIGINT` to INT,
    `DECIMAL(p,s)`, `DATE`, `VARCHAR`); any other type is refused;
  - `load_tpch(store, TA_id, namespace="tpch", scale_factor=0.01)`: creates the namespace and, per table, the
    schema from DuckDB's `DESCRIBE` plus the declared keys, then inserts all rows through the schema-checking
    store, all in the caller's transaction, so the whole database appears with one commit or not at all.
- Tests load TPC-H once per test class and check the row counts of all eight tables (lineitem 60,175 … region 5),
  the catalog read back in a new transaction, the types of some columns, and that every foreign key holds in the
  data. If `LOAD tpch` fails, the test is skipped outside CI and fails in CI (variable `CI`), so CI never loses it
  unnoticed. If it fails on the real runner, `INSTALL tpch` with a cached extension directory is added then.
- No change to `pyproject.toml`, `uv.lock` or `.gitlab-ci.yml`.

## Consequences

**Positive:** TPC-H is available in ExplainDB in under two seconds, checked against the schema, as the base for
the SQL and plan steps; DuckDB can serve as the reference for results.
**Negative:** the tests depend on the extension being linked into DuckDB's wheel; one commit record of 45 MB if
the store has a log.

## Out of scope & deferred

- Larger scale factors (0.1, 1) for benchmarks.
- The 22 queries and the comparison with DuckDB (from the SQL and plan steps on).
- Statistics for the optimizer.

## Alternatives rejected

- All 61 column types declared by hand: duplicates `DESCRIBE`; the mapping refuses unknown types anyway.
- A dependency group for DuckDB: it is already a main dependency.
- `INSTALL tpch` with a download in CI as the default: not needed while the extension is linked in.
- Generated `.tbl` files checked into the repository: large, and dbgen is fast.

<!-- notes below: skill never overwrites past this marker -->

### Design review by agy (2026-12-18), to apply in `/develop`

Supersedes details above where they differ; the decorator, namespaces and insert-only catalog records follow
`catalog-schema` and `schema-checking-store`.
- The TPC-H keys are written down here in `/develop` (eight tables in load order, primary keys, all foreign keys,
  incl. `lineitem (l_partkey, l_suppkey) → partsupp` and the single-column keys of `lineitem` to `part` and
  `supplier` if kept) and built per call as `ForeignKey(..., target_namespace=namespace, ...)`, never hard-coded
  to `tpch`.
- `load_tpch(store, TA_id, namespace="tpch", scale_factor=0.01)` takes a `SchemaCheckingStore` (else
  `TypeError`) and an `int` transaction id (no `None`, so the load is one transaction); it neither begins, commits
  nor aborts it: on an error the caller aborts. The namespace must not exist yet. It writes through
  `catalog.create_namespace`, `catalog.create_table`, `keys.object_id(namespace, table, key_of(row))` and
  `store.insert_object`, never `bulkload`.
- Everything that can fail outside the store runs before the first write: argument checks (`check_name`, not
  `catalog`; `scale_factor` a finite positive int or float, not `bool`), `dbgen`, `DESCRIBE` and the mapping of
  all eight schemas.
- `generate_tpch` opens a fresh `duckdb.connect(":memory:")`; `load_tpch` closes it in `finally`. Rows are read
  with explicit columns in schema order and `fetchmany`.
- `column_type_of(name: str) -> ColumnType` maps exactly `INTEGER`, `BIGINT` → `INT`, `DATE`, `VARCHAR` and
  `DECIMAL(p,s)`; anything else (also non-str) raises `ValueError`. DuckDB's nullability column is ignored (dbgen
  writes no NULL).
- Tests: `column_type_of` always runs; the TPC-H tests are skipped outside CI only if `LOAD tpch` itself fails
  (`os.environ.get("CI", "")` not in `("", "0", "false")` counts as CI). They check the whole catalog (61 columns,
  keys, target namespaces), that nothing is visible before the commit and nothing after an abort, a non-default
  namespace, refused arguments, and the data against DuckDB (exact for `region` and `nation`, point reads by
  single and composite key, aggregate checks such as `SUM(l_extendedprice)` and min/max dates).

### Notes from the review gate (2026-12-18)

- The smallest scale factor is `MIN_SCALE_FACTOR = 0.01`: below about 0.008 DuckDB's dbgen writes partsupp rows with
  the same key, so a load would fail midway. `generate_tpch` checks the scale factor itself as well.
- `load_tpch` checks that its namespace is new by reading only that namespace's catalog record, so a concurrent
  transaction that creates another namespace is no conflict at commit.
