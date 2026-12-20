# numpy-filter-like-duckdb — The numpy filter compares as DuckDB
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/428
---
## Context

Since `arithmetic-like-duckdb`, the tuple `Filter` and `VectorizedFilter` compare through `arithmetic.compare`, as
DuckDB 1.1.3 does: NaN equals NaN and is larger than every other number, `inf` included; an integer compared with a
DOUBLE is cast to DOUBLE; a comparison with NULL is false. `NumpyFilter` still compared with numpy's operators, which
follow IEEE 754 (every comparison with NaN false but `!=`), and compared an int with a float exactly, as Python does.
So the numpy mode kept other rows than the other modes and DuckDB. All values below were checked in DuckDB 1.1.3:

| predicate | DuckDB | numpy filter before |
|---|---|---|
| `x > 2` for a DOUBLE NaN | true | false |
| `'nan'::DOUBLE = 'nan'::DOUBLE`, `'nan'::DOUBLE >= 'inf'::DOUBLE` | true, true | false, false |
| `2 < 'nan'::DOUBLE` (BIGINT column) | true | false |
| `9007199254740993::BIGINT = 9007199254740992.0::DOUBLE` | true | false |
| DOUBLE `9007199254740992.0 = 9007199254740993` (integer constant) | true | false |
| `-0.0::DOUBLE = 0.0::DOUBLE` | true | true |

## Decision

- **`NumpyColumn.compare` follows `arithmetic.compare`, vectorized.** A float64 column compared with a number masks
  its NaNs with `np.isnan`: against a number, a NaN row is larger; against a NaN constant, the NaN rows are equal and
  every other row is smaller. An int64 column compared with a float constant is turned into float64 first, and an
  int constant compared with a float64 column into a float, as DuckDB casts to DOUBLE. An int too large for a float,
  which no type of DuckDB holds, is compared in Python by `arithmetic.compare`.
- **A Python column** (values of mixed types, or ints beyond int64) is compared value by value by
  `arithmetic.compare`, as in `VectorizedFilter`.
- Unchanged: int64 columns against int constants (exact, as in DuckDB), bool columns, str columns by their
  dictionary codes, and a str against a number (`==` false, `!=` true, ordering a `TypeError`, as in
  `arithmetic.compare`). `NumpyFilter` still refuses every constant but an int, a float or a str.
- **Tests** run the same filter interpreted, compiled, vectorized and with numpy, for several batch sizes, on DOUBLE
  and BIGINT columns with NaN, infinities, `-0.0`, `None` and ints beyond 2⁵³, and compare each mode with DuckDB.

## Consequences

**Positive:** every execution mode keeps the same rows for a filter, also for NaN and for ints beyond 2⁵³, and the
same rows as DuckDB.
**Negative:** an int64 column compared with a float constant is copied into a float64 array per batch.

## Out of scope & deferred

- The numpy mode has no sort, grouping or join of its own: joins run in `VectorizedSHJ` above `ToPython`, whose keys
  pass through `arithmetic.key_value` (NaN matches NaN). The string dictionary is sorted in Python's order, which is
  DuckDB's byte order of UTF-8 strings.

## Alternatives rejected

- `arithmetic.compare` for every value of every column: correct, but the numpy filter would lose its point, one
  comparison per column in C.
- Replacing NaN by `inf` before comparing: NaN would then equal `inf`.
- Keeping the exact comparison of an int with a float: DuckDB casts to DOUBLE, so `2**53 + 1 = 2.0**53` is true.

<!-- notes below: skill never overwrites past this marker -->
