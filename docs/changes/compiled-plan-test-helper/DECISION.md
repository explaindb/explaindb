# compiled-plan-test-helper — Run plans with table scans compiled, in tests
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/417
---
## Context

Simple plans read their tables with `TableScan`, which reads the rows of a store in a transaction. Its `compile`
raises `NotImplementedError`, as the generated code has no handle to the store. So the plans of the SQL translator
run interpreted only, and the tests cannot check that the compiled mode gives the same rows. The next MRs
(`sql-computed-outputs`, `sql-group-by-aggregates`, `sql-order-by-limit`) want to compare both modes with DuckDB.

## Decision

- **A test helper, no production code.** `run_compiled_plan(plan, store, TA_id, folder)` in
  `system/tests/query_processing/plan_descriptions.py`, beside `run_code`, returns the rows of the plan run compiled.
- **Each `TableScan` becomes a `Scan` over a pickle.** The helper reads the rows of the scan in the open transaction,
  keyed as the scan keys them (with `relation`, by the qualified names such as `n.n_name`), and stores them as a
  pickled list of dicts in `folder`, one file per scan. A `Scan` over that file pushes the same rows as the
  `TableScan`; `Scan` compiles.
- **A new tree; the input plan is not changed.** Every other operator is rebuilt with the same parameters over the
  rebuilt children: `Scan`, `Filter`, `Project`, `Map`, `Sort`, `Limit`, `GroupBy`, `SHJ` and the root `Collect`.
  An operator constructor sets the parent of its children, so reusing the old children would change the input plan.
  The exact class is checked, so a subclass of a known operator counts as unknown.
- **A clear error for an operator it does not know**, a `TypeError` naming the class. `SemiJ` does not compile, so
  the helper refuses it with a `NotImplementedError` instead of building a tree that fails later.
- **Tests:** the helper gives the same rows as interpreting the plan for the simple plans of the shop queries and of
  the select-project-join parts of TPC-H; the TPC-H comparison with DuckDB runs in both modes.

## Consequences

**Positive:** every plan of the SQL translator can be checked in the compiled mode, too.
**Negative:** the helper copies each table once into a file, so a compiled run of a test reads the data twice.

## Out of scope & deferred

- Compiling `TableScan` itself (the generated code would need access to the store and the transaction).
- Vectorized and numpy modes.

## Alternatives rejected

- Copying the plan with `copy.deepcopy`: it would also copy the store behind every `TableScan`.
- Changing the plan in place: the caller's plan would then read from files and could not be interpreted again.
- One generic rebuild through `copy.copy` of any operator: an operator the helper does not know would pass silently.

<!-- notes below: skill never overwrites past this marker -->
