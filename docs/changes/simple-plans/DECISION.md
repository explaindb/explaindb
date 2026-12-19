# simple-plans — Simple plans from the query graph, checked against DuckDB
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/405
---
## Context

`sql_to_query_graph` (MR `sql-query-graph`) turns a select-project-join query into a `QueryGraph`: one node per
relation with its filters, edges with all equalities between two relations, join predicates (any other predicate over
exactly two relations) and the output columns. Nothing runs such a graph yet. The push-based operators exist: a table
scan that keys its rows by relation (`n.name`), `Filter` on predicate trees, the hash join `SHJ` with keys of several
columns (left child = build side), `Project` and `Collect`. The interfaces `QueryOptimizer` and `QEP` have no
implementation and need prepared queries and parameter binding, which this step does not have. Step 5 of the
optimizer roadmap runs the graph and checks the result against DuckDB. On 2026-12-19 the user moved step 6 (join order
by cost, which needs statistics) behind step 7: TPC-H first runs with the fixed order of this step.

## Decision

- **Entry points:** `run_simple_plan(graph, store, TA_id)` returns the rows of the query in SELECT order; it is the
  documented entry point. `simple_plan(graph, store, TA_id)` returns the plan (a `Collect`) for `dump()` and the
  tutorial. The graph must come from `QueryGraph.of_query` (nodes and outputs); otherwise a `ValueError`.
- **Join order, fixed and without cost:** a right-deep tree with a pipelined probe side. The first relation of FROM
  streams through all joins. In each step the first node, in node order, with an edge to the relations joined so far
  is joined as `SHJ(build = its filtered scan, probe = plan so far)`. Every hash table therefore holds one filtered
  base relation. The neighbours come from `QueryGraph.edges_between`.
- **Join key:** all column pairs of all edges between the new node and the joined set, as one key of several columns.
  From each pair the build key takes the column of the new node and the probe key the other column, chosen by relation
  name, as either end of an edge can be the new node. In a cycle the same build column can occur twice in the key.
- **Graph not connected by edges:** refused with a `ValueError` naming the missing cross product (decided by the
  user). Join predicates do not connect here, though `is_connected()` counts them: they give no hash key. The greedy
  loop is the check.
- **Filters:** one `Filter` per filter of a node directly above its scan; one `Filter` per join predicate
  (`predicates_between`), in graph order, directly above the join that adds the second of its relations. One filter
  per predicate shows each predicate in `dump()`.
- **Output:** `Project` on the distinct output columns in first-seen SELECT order, then `Collect`; `run_simple_plan`
  repeats a column that is shown twice.
- **Execution:** interpreted. The table scan cannot compile, as generated code has no handle to the store.
- **NULL:** the catalog has no nullable columns yet, so a join key is never NULL; the hash join's `None == None`
  match cannot arise.
- **Tests:** the plan shape on operator attributes; results compared as multisets of typed rows (type and value)
  with DuckDB, on the shop rows of the SQL tests and on the select-project-join parts of the TPC-H queries at scale
  factor 0.01 (texts from DuckDB at run time, run in CI).

## Consequences

**Positive:** the first TPC-H data runs through joins of ExplainDB, checked row by row against DuckDB; step 7 can
build on a plan that runs; no new operator and no new interface.
**Negative:** the join order ignores sizes, so a bad FROM order costs time (acceptable at scale factor 0.01); no
cross products; interpreted only.

## Out of scope & deferred

- A cross-product operator for graphs not connected by edges.
- Join order by the DP enumerators with costs and statistics (step 6, after step 7).
- `QueryOptimizer` / `QEP` and SQL in `DBMS.prepare_query`.
- Vectorized and compiled plans.
- GROUP BY, aggregates, ORDER BY, LIMIT, arithmetic and subqueries (step 7).

## Alternatives rejected

- Left-deep (build on the plan so far): hash tables of intermediate results can be far larger than a filtered base
  relation.
- DP_CCP with unit costs now: pulls step 6 into this MR.
- Implementing `QueryOptimizer.create_QEP` now: needs prepared queries, parameter binding and a QEP type.
- One `Filter` with an `And` per node: correct as well, but hides the single predicates in `dump()`.
- A hash join without key for relations without an edge: `SHJ` refuses empty keys by design.

<!-- notes below: skill never overwrites past this marker -->

### Runtime (2026-12-19)

Measured in the POC on TPC-H at scale factor 0.01: loading the data into the store takes 1.3 s; the simple plans of
all 11 select-project-join parts run and match DuckDB in 6 s together, the largest (Q9, 60 175 rows) in 0.8 s.
