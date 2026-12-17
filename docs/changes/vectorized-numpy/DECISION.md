# vectorized-numpy — numpy for operators local to one relation
**Date:** 2026-12
**MR:** link TBD
---
## Context

The vectorized operators in pure Python (`vectorized-operators`, `vectorized-join`) show the batch idea but bring
little speed, because every comparison still runs in the Python interpreter. Real engines gain their speed by
running one tight loop over a whole column. numpy offers such loops. This record sets the direction for using it;
the details are worked out when the change is implemented.

## Decision

- **Scope.** numpy is used for everything local to one relation: scan and filter. The join stays on Python batches.
- **Visible boundary.** A plan operator `ToPython(child)` marks where numpy columns become Python lists. It is shown
  by `dump()`, so students see where the plan leaves numpy; above it run the pure-Python batches, e.g. the join.
- **`NumpyBatch`.** Columns are numpy arrays. Each column has a validity mask for `NULL`, as in Arrow. Each string
  column has a dictionary: the values are stored as integer codes. A batch is either kind: `Batch = PythonBatch |
  NumpyBatch`.
- **bool columns** are supported, with all six comparisons.
- **Findings of an external review, to respect:**
  - The string dictionary is a Python list `sorted(set(...))`; a constant is translated to a code with `bisect`,
    and the codes are a numpy int array. `np.unique` on fixed-width `<U` arrays can cut a longer constant short and
    fails on `None`.
  - A column holding only `None` needs an untyped state in which every comparison yields 0 rows.
  - Filter constants: bool is checked before int; the meaning of `== None` is defined explicitly; Python ints
    beyond the range of int64 overflow in numpy 2 and must be handled.
  - The output types are identical to those of the tuple modes: values leave numpy through `tolist()`.

## Consequences

**Positive:** Scans and filters run as numpy loops over columns, so the speed gain of vectorized execution becomes
measurable. The boundary to Python is a visible operator, not hidden behaviour. `NULL` and strings are handled as
column stores do.
**Negative:** numpy brings its own types, which must be converted back so that results stay identical; each of the
review findings is a pitfall that needs a test. Two kinds of batches must be kept apart in the code.

## Out of scope & deferred

- A numpy join on dictionary codes with a dictionary shared by both sides.
- Vectorized `Project`, `GroupBy` and `Sort`, once these exist in the tuple modes; `SemiJ` and `Print`.
- Notebook, timing and tutorial page on vectorized execution.
- `NULL` in the tuple modes: to be fixed with `/fix-bug`.
- A compilable predicate form (an expression tree).

## Alternatives rejected

- A join on dictionary codes: the dictionaries differ per relation, so equal codes do not mean equal values.
- Columns of mixed types as numpy object arrays: they silently change types and bring no speed.
- `np.unique` on fixed-width string arrays for the dictionary: truncates longer constants and fails on `None`.
- numpy from the start, without the pure-Python step: the pure-Python batches show the idea alone and are the base
  of this step.

## Scope-shift 2026-12-17

- **One operator class for both kinds of batches.** `VectorizedOperator` takes the kind of batch it receives as a
  type parameter (`VectorizedOperator[PythonBatch]`, `VectorizedOperator[NumpyBatch]`), so the signature of each
  `interpret_next` names its kind. The constructors still accept any child, so the type checker does not catch a
  child that pushes the wrong kind; the plan shows the boundary through the operator `ToPython`.
- **Three kinds of columns.** Besides a numpy column, a column holding only `None` is a `NullColumn` (no type, no
  comparison holds), and a column whose values have different types, or ints beyond `int64`, stays a Python list
  (`PythonColumn`) and is compared in Python. numpy object arrays are still not used.
- **One dictionary per scan.** The scan encodes every str column once over all tuples it reads, so all its batches
  share the dictionary and the codes of different batches mean the same strings.
- **Exact comparisons.** An `int64` column is compared with a float constant without turning the ints into floats,
  as numpy would round every int beyond 2**53; a float column with an int constant beyond 2**53 is compared in
  Python.
- **`== None` stays refused**, as in the pure-Python filter: a filter constant is an int, a float or a str. Both
  filters check the comparison and the constant with one shared function.

<!-- notes below: skill never overwrites past this marker -->
