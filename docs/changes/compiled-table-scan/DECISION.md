# compiled-table-scan — Compiled plans read the tables of the store directly
**Date:** 2026-12
**MR:** link TBD
---
## Context

A `TableScan` did not compile, as the generated code had no handle to the store. The test helper
`run_compiled_plan(plan, store, TA_id, folder)` worked around that: it read the rows of every table scan in the
transaction, pickled them into a file per scan, rebuilt the plan with a file `Scan` in place of each table scan and
compiled the copy. The SQL shell (`.engine compiled`), the TPC-H benchmark and the compiled SQL tests went through
it, and the shell and the benchmark imported test modules for it. The compiled mode of the benchmark thus timed
mostly pickling and file I/O: at scale factor 0.1 it took about twice as long as the interpreter.

## Decision

- **`TableScan.compile`** emits a loop over `store.read_objects(TA_id, prefix=...)`, the call the interpreter makes;
  with a relation name the loop first keys each row `relation.column`, in the order of the stored row, as
  `interpret_open` does. The code holds neither rows nor paths: it reads the names `store` and `TA_id`, which the
  program that runs it binds. The prefix and the relation are written with `repr` and are checked names.
- **`run_compiled_plan(plan, store, TA_id)`** in the new module `system/query_processing/compiled.py` compiles a
  plan with a `Collect` at its root, runs the code with `store` and `TA_id` bound in one dict (the top-level names of
  the program live there, too) and returns the rows. A table scan that reads another store or transaction is a
  `ValueError`, so the compiled run reads the rows an interpreted run of the same plan reads.
- **`run_simple_plan(..., compiled=True)`** runs the plan of a query graph and of each scalar subquery, nested ones
  included, through `run_compiled_plan`; only the execution differs, the positions of the outputs are shared. The
  shell and the benchmark use it instead of the test helper `query_rows_compiled`.
- **Test helpers.** The rebuild of the plan, its whitelist of operators and the pickles are gone from
  `plan_descriptions.py`. `query_rows_compiled` stays in `test_simple_plan.py` as a one-line wrapper of
  `run_simple_plan(..., compiled=True)`, as some thirty tests call it.
- **Measurements** with `python -m system.benchmarks.tpch` on one machine, an Apple laptop; during the runs after
  the change a test suite of another branch ran on one core. Medians of the repetitions. The interpreted plans did
  not change and serve as the control:

  | run | interpreted before [s] | compiled before [s] | interpreted after [s] | compiled after [s] |
  |---|---|---|---|---|
  | SF 0.01, sum of the 18 queries, 1 repetition | 8.73 | 15.41 | 9.29 | 8.72 |
  | SF 0.1 Q1, 3 repetitions | 12.42 | 15.62 | 12.66 | 11.08 |
  | SF 0.1 Q3, 3 repetitions | 4.26 | 8.97 | 4.21 | 4.25 |
  | SF 0.1 Q6, 3 repetitions | 4.00 | 8.35 | 3.73 | 3.58 |

  The peak memory of the process fell from 1199 to 494 MiB at SF 0.01 and from 6196 to 2827 MiB at SF 0.1 (Q1, 3
  and 6), as no pickles are written and read back. Compiled is now as fast as interpreted or a little faster: most
  of the time goes to reading the rows from the store, which deep-copies every row in both modes.

## Consequences

- The compiled mode of the benchmark times the generated code, not the copying of the tables; it reads the rows in
  the snapshot of the transaction, as the interpreter does (tested with a concurrent uncommitted insert and delete).
- The plan is compiled as it is, not copied, so it is not changed and can be interpreted before and after.
- An operator that cannot generate code raises as its `compile` does, e.g. `NotImplementedError` for a `Relation`;
  a sink below the root is a `TypeError`. The helper refused every operator it did not know, subclasses of known
  ones included, as it could not copy them; a subclass now compiles with the code of its base class.
- The sinks still write `import pickle` at the top of every program, for plans with file `Scan`s.

## Out of scope & deferred

- A compiled mode for `run_query_json` (plan documents); the Rust port reads plan JSON only and is unchanged.
- Generating a function `run(store, TA_id)` instead of a program with two bound names.
- Pushing projections or predicates into the read of the store.

## Alternatives rejected

- **A function `def run(store, TA_id): ...` around the generated code:** it would change the shape of the code of
  every sink and every test of expected code; the two bound names are parameters just the same.
- **A helper that both modes call per row, e.g. `table_rows(store, TA_id, prefix, relation)`:** one call more per
  row and a loop hidden from the reader; the generated loop calls the same store method as the interpreter.
- **The store and transaction of each scan as names of their own (`store_1`, …):** a plan reads one store in one
  transaction; checking that is simpler.
- **Taking store and transaction from the table scans (`run_compiled_plan(plan)`):** a plan with file scans only
  has none, and the signature of `run_simple_plan` names both.

<!-- notes below: skill never overwrites past this marker -->
