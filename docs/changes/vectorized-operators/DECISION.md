# vectorized-operators — Vectorized operators in pure Python
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/374
---
## Context

The query engine pushes one tuple at a time from the leaves to the root and runs a plan in two ways: interpreted
and compiled. Modern engines such as DuckDB run plans vectorized: they push batches of rows, stored column by
column, through the plan, so that the cost of calling an operator is paid once per batch instead of once per row.
Students should see this idea on its own, without a numeric library hiding it, and compare it with the two
existing modes. The equivalence tests (`execution-mode-tests`) are ready to take a third mode.

## Decision

- **A third execution mode, push-based like DuckDB, as a separate class hierarchy.** The vectorized operators do
  not add an abstract method to `Operator`; the tuple-at-a-time operators stay untouched and the contrast between
  the two models stays visible in the code.
- **`PythonBatch`.** A batch holds its columns as a dictionary from column name to a Python list, plus a selection
  vector `sel`: the positions of the rows that are still alive, relative to the batch. `None` means all rows.
- **`VectorizedRelation`** is the base class. **`VectorizedScan`** reads the pickled data like `Scan`, with the
  same caveat about loading pickles, takes `num_tuples` and `batch_size=1024`, and raises `ValueError` for a
  `batch_size` of 0 or less. Empty input pushes no batch at all.
- **`VectorizedFilter(attribute, op, constant)`** compares one column with a constant using its own table of the
  six comparisons; no `eval`. A constant is an int, a float or a str; a bool is checked before int and refused, and
  `None` is refused. The filter builds a new selection list (the semantics of `sel[mask]`) and never changes the
  batch it receives. `NULL` never qualifies, as in SQL.
- **Sinks.** `VectorizedCollect` gives exactly the output of `Collect`; both use one shared function to turn
  columns into rows. `VectorizedCount` counts the selected rows.
- **Life cycle and display.** `interpret_close` propagates to the children; every operator has `dump(indent=0)`.
- **Types.** Parameters of a subclass are typed as wide as in the base class; wrong types raise a `TypeError` at
  run time.
- **Tests.** The equivalence tests also run vectorized, with batch sizes 1, 7, 1024 and larger than the input; a
  filter that drops a whole batch; `num_tuples` ending inside a batch. Strings with all six operators and `None` in
  filtered columns are compared between interpreted and vectorized only, with the guarded interpreted predicate
  `a is not None and a op c`, as the compiled filter cannot handle them.
- **Later documentation.** A notebook, a timing comparison and a tutorial page on vectorized execution follow
  later; this change adds an entry for them to `TODO.md`, section "Follow-ups waiting for other changes".

## Consequences

**Positive:** Students see batches, columns and selection vectors in plain Python next to the tuple model, and the
same plans run in all three modes, checked by the same tests. Filters need no `eval` and handle strings and `NULL`.
**Negative:** In pure Python the batches bring little speed; the idea is visible, the gain is not yet. There are
two operator hierarchies to keep in step. `NULL` behaves as in SQL in the vectorized filter but not in the tuple
filter, which crashes on it.

## Out of scope & deferred

- The vectorized hash join: `vectorized-join`.
- numpy columns: `vectorized-numpy`.
- Notebook, timing and tutorial page on vectorized execution.
- `NULL` in the tuple modes (filter crashes on `None < 10`): to be fixed with `/fix-bug`.
- Vectorized `Project`, `GroupBy` and `Sort`, once these exist in the tuple modes; `SemiJ` and `Print`.
- A compilable predicate form (an expression tree) shared by all modes.

## Alternatives rejected

- A new method `interpret_next_batch` on `Operator`: couples the two features in every operator and blurs the
  contrast that the course wants to show.
- A batch as a list of dicts: no columns and no selection vector, so it shows nothing of the idea.
- A pull model with batches: the engine is push only, and mixing models would confuse more than it teaches.
- A predicate as a string evaluated with `eval`: unsafe and hides how a comparison runs over a column.
- Reusing `WHERE_Clause`: it refuses floats and underscores, and changing it would need a regeneration of the Rust
  port.
- numpy first: pure Python shows the batch idea alone and is the base the numpy step builds on.
- One big merge request for all vectorized work: too large to review, and the CI is at its limit.

## Scope-shift 2026-12-17

After the POC, these points change or sharpen the decision above:

- **Column check over the whole input.** `VectorizedScan` checks once in `interpret_open`, over all tuples it reads
  and before it pushes a batch, that every tuple has the columns of the first in the same order, and raises
  `ValueError` otherwise; the result does not depend on `batch_size`.
- **Row count in `PythonBatch`.** A batch is its columns, a row count `length` and a selection vector. The scan sets
  the row count, so that tuples without any column (`{}`) are not lost.
- **Bounds like `Scan`.** A bound of `nan`, `-inf` or 0 or less makes `VectorizedScan` read nothing, exactly like
  the tuple scan; a bound of 2.5 reads 3 tuples.
- **Base class `VectorizedOperator`** instead of `VectorizedRelation`.
- **No shared function for both collects.** `Collect` stays unchanged; `rows_from_columns` stays in the vectorized
  module, and a test ensures that both collects return the same rows with the same types.
- **`NULL` in the tuple filter.** The tuple filter does not always crash on `None`: it keeps `None` for `!=`, drops
  it for `==` (both compare) and crashes only for `<`, `<=`, `>` and `>=`. The `VectorizedFilter` docstring states
  this difference; it is to be handled with the `NULL` `/fix-bug`.
- **Type of the batch size.** Besides the `ValueError` for 0 or less, `VectorizedScan` raises `TypeError` for a
  `batch_size` that is no int, e.g. a bool or a float.
- **No `TODO.md` entry in this change.** The follow-up entry for notebook, timing and tutorial page lives in
  `TODO.md` (MR !373), not in this change.

<!-- notes below: skill never overwrites past this marker -->
