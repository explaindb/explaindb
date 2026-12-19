# qualified-table-scan — Table scans that name columns by relation
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/396
---
## Context

Rows in the query processor are dicts keyed by plain column names, and the hash join merges two rows with
`tup | tup2`. In a self-join such as `nation n1, nation n2` (TPC-H Q7 and Q8 join nation twice, Q21 joins lineitem
three times) the build side's `n_name` therefore overwrites the probe side's. The query graph (MR `query-graph`)
already names every column by its relation, `QualifiedColumn("n1", "n_name")` with the name `n1.n_name`, and its
decision record defers to step 5 "rows keyed `name.column` through a `TableScan` option". Only the interpreted and
the vectorized model can read a table of the store at all (`TableScan`, `VectorizedTableScan`); the compiled and the
numpy model have no store scan.

## Decision

- Both store scans get a keyword-only parameter `relation: str | None = None` (`*, relation=None`); the name matches
  `QualifiedColumn.relation`.
- `relation=None` keeps today's behaviour: rows keyed by plain column names.
- `relation="n1"`: every pushed row, or every column of a batch, is keyed `n1.<column>`, in the column order of the
  stored row. A `QualifiedColumn` in a `Filter` or a join attribute above the scan then finds its value.
- The name is checked with `check_name` when the scan is built, before any read: a name with a dot, an upper-case
  letter, an empty name or a non-str raise `ValueError`.
- The vectorized scan checks the plain column names of all rows first and renames once per batch.
- `dump` prints `TableScan(tpch.nation AS n1)` and `VectorizedTableScan(tpch.nation AS n1, batch_size=…)`.

## Consequences

**Positive:** a self-join keeps the values of both sides; plans of step 5 can use the column names of the query
graph unchanged; plans without `relation` do not change.
**Negative:** keys of qualified rows are longer; the stored rows and the rows of the plan now use different names
for the same column, which matters once filters are pushed into the store (see below).

## Out of scope & deferred

- Pushing a node's filters into `read_objects(where=…)`: the scan, which knows both names, would then rewrite
  `QualifiedColumn(relation, c)` to `Column(c)`, since stored rows and the store's validation use plain names.
- An optional list of output names for `Project` (SQL `AS` names); step 5 only needs the order of the values.
- A store scan in the compiled and the numpy model.

## Alternatives rejected

- A separate rename operator above any source: needs a twin in every model, adds one operator per relation to
  every plan, and a later filter pushdown would have to look through it.
- Qualifying in the join at merge time: after a nested join the operator no longer knows which relation a column
  came from.
- Relying on TPC-H's column prefixes (`n_`, `c_`): breaks on self-joins.
- Storing rows with qualified keys: the relation name belongs to a query, not to a table.
- Other parameter names (`alias`, `qualify_as`): `relation` matches `QualifiedColumn.relation`.

<!-- notes below: skill never overwrites past this marker -->
