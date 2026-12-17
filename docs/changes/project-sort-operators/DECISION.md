# project-sort-operators — Operators for projection and sorting
**Date:** 2026-12
**MR:** link TBD
---
## Context

The query engine of `system/query_processing/operators.py` pushes one tuple (a dict) at a time from the leaves to
the root and runs a plan in two ways: interpreted (`interpret_open/next/close`) and compiled into Python code
(`compile(emit)`). It has scans, a filter, two hash joins and three sinks, but no projection and no sorting, so the
plans of the course cannot choose columns or order a result. The operator API stays as it is. Grouping and
aggregation follow in a second merge request (`group-by-operator`), so that each one stays easy to read for
students.

## Decision

- `Project(child, attributes)` pushes a tuple with only the given attributes, in the given order; this order is
  the order of the columns in the output of `Collect`. Like SQL without `DISTINCT`, it keeps duplicates.
- `Sort(child, keys)` sorts in memory; a key is a frozen dataclass `SortKey(attribute, descending=False)`. The sort
  is stable: tuples with equal keys keep their input order. `None` counts as larger than every value, as in
  PostgreSQL: last when ascending, first when descending (the user's choice). Keys of mixed types (e.g. int and
  str) raise a `TypeError` in both ways of running.
- `Sort` blocks: in `interpret_open` it opens its child, which pushes all its tuples into a buffer, then sorts and
  pushes them on. It resets its buffer at every open, so a plan can run twice, and frees it in `interpret_close`.
- Both operators also compile. The generated code spells everything out (a dict literal for `Project`, a sort key
  as a lambda that reads only its own parameter, `reverse=True` for descending), with no helper functions: the
  tests run the code with `exec(code, {}, loc)`, and a lambda cannot see names that the generated code defines.
- Every variable of a blocking operator in the generated code gets a unique name (`buffer_1`, ...). A counter in
  the module, reset by each sink when it compiles, numbers them, so the same plan always compiles to the same code
  and `Sort` over `Sort` works. The counter is shared state; compiling two plans at the same time would mix it up,
  which this code base never does.
- Tests extend `OperatorTest` in `system/tests/query_processing/test_code_gen.py`. Every case checks the
  interpreted and the compiled result against an expectation written by hand; data files live in a temporary
  directory. Cases: column order, duplicates, several keys with mixed directions and ties in the first key,
  stability, `None`, empty input, `Sort` over `Sort`, opening a plan twice, identical code on two compiles.
- Documentation: the module docstring of `operators.py`, the tutorial pages "Operators & the Push Model" and
  "Code Generation" (a blocking operator splits the loop nest), and a link from "External Sorting & Queues" to
  `Sort`. The Rust port does not cover the operators.

## Consequences

**Positive:** plans can choose and order columns; students see a second operator that blocks the stream, in the
interpreter and in the generated code; the generated code stays self-contained and readable.
**Negative:** sorting happens in memory only; the hash join `SHJ` still uses the fixed name `ht` in the generated
code, so two nested `SHJ` still clash, unlike the new operators.

## Out of scope & deferred

- `GroupBy` with aggregates: the next merge request, `group-by-operator`.
- `Distinct` as an operator of its own.
- External sorting with the existing `ExternalMergeSort` of `sorting.py`.
- Sort-merge join.
- A pull model (Volcano) for comparison with the push model.
- Unique names for `SHJ` in the generated code.
- `Filter.compile` turns every run of letters into an attribute, so names with digits or `_` break.
- One kind of predicate for operators and stores (`predicates.py`).
- Vectorized operators: a design of their own.

## Alternatives rejected

- Helper functions called by the generated code: the generated code runs with separate globals and locals, so a
  lambda (the sort key) cannot see them.
- Fixed variable names as in `SHJ`: `Sort` over `Sort` would loop forever on the shared buffer.
- A counter per operator instance, set when the operator is created: the names would change when a notebook runs
  again.
- Sort keys as plain tuples or strings: the conventions ask for proper types.

## Scope-shift 2026-12-17

This work now builds on the fix `fix/shj-compile-hash-table-names`, which came first: in the generated code,
nested hash joins overwrote each other's hash table and probe tuple. That fix brought the numbering of the
variables of the generated code, restarted by every sink when it compiles. `Sort` uses this numbering
(`buffer_1`, ...) instead of introducing it. The hash join no longer uses the fixed name `ht`, so the negative
consequence on nested `SHJ` and the deferred item "unique names for `SHJ`" are void.

<!-- notes below: skill never overwrites past this marker -->
