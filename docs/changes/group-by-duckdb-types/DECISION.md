# group-by-duckdb-types — GroupBy sums and averages with DuckDB's types
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/415
---
## Context

TPC-H Q1, Q3, Q5, Q6 and Q10 sum and average DECIMAL columns and computed values. `GroupBy` adds values with
Python's `+`, so a sum of Decimals runs in Python's default decimal context and is silently rounded past 28 digits,
while DuckDB keeps a `DECIMAL(38,s)` exactly and fails past 38 digits. Its `avg` divides the sum with `/`: for
Decimals that is a `Decimal`, where DuckDB gives a DOUBLE. The first value of a group is stored unchecked, so a group
of one `str`, `bool` or NaN gives that value as its sum. The SQL translation of GROUP BY and aggregates (7a-3e) needs
DuckDB's results first.

| argument type | sum | avg |
|---|---|---|
| INTEGER, BIGINT, HUGEINT | HUGEINT (exact int) | DOUBLE |
| DECIMAL(p,s) | DECIMAL(38,s), exact | DOUBLE |
| DOUBLE | DOUBLE | DOUBLE |

## Decision

- **sum and avg add through `arithmetic.add`**, in the interpreter and the generated code, so they follow the rules
  of the arithmetic expressions: an int sum is exact, a Decimal sum keeps its scale and has at most 38 digits (more
  is a `ValueError`; DuckDB fails too), a float makes the sum a float.
- **Every value is checked, the first included,** by a new public `arithmetic.check_number` (the existing operand
  check): a `str`, a `bool`, a date, a NaN or an infinity raises even in a group of one value. `None` is skipped
  before the check, as today; sum and avg keep `None` as the starting state, so a group without a value other than
  `None` gives `None`.
- **avg is a `float`**, computed by a new `arithmetic.average(total, count)`: the exact quotient, correctly rounded.
  A Decimal is turned into an exact fraction (`as_integer_ratio`); an int or a float is divided with `/`, which
  Python rounds correctly. `average` is only called for a group with at least one value.
- **One import line for the module `arithmetic`**, a constant shared by the expressions and the imports of a plan;
  a `GroupBy` with sum or avg adds it to the generated code.
- **count, min and max are unchanged.** A `GroupBy` without aggregates works in both modes.
- **Tests compare with DuckDB** through a shared test helper (moved from the tests of `Map`): every value exactly by
  type and value, a Decimal also by exponent and sign, a DOUBLE up to a relative tolerance of `1e-12` with the same
  sign. Rows are compared as multisets, sorted on both sides by a total order of their cells.

## Consequences

**Positive:** the aggregates of the TPC-H queries give DuckDB's values and types; both modes share one set of rules;
bad values fail in every group.
**Negative:** a sum calls a function per value, slower than `+`; an avg may differ from DuckDB's in the last bits,
since DuckDB divides in C++'s `long double` after rounding the sum to it.

## Out of scope & deferred

- An overflow of DuckDB's HUGEINT: integer sums here stay exact.
- The order of a DOUBLE sum: DuckDB sums in parallel with compensation, so a sum of many floats can differ in the
  last bits; tests use few values whose sum is exact in binary.
- A vectorized `GroupBy`; SQL translation of GROUP BY and aggregates (7a-3e).

## Alternatives rejected

- `float(sum) / count` for avg: differs from DuckDB for many Decimal groups (e.g. 3 values of `DECIMAL(15,2)`).
- A local decimal context in `GroupBy`: a second copy of the rules of `arithmetic`.
- Starting sum and avg at 0: an empty group would give 0 instead of `None`, and `Aggregate.state` would change.
- Exact comparison of DOUBLE results in the tests: DuckDB's avg depends on the machine's `long double`.

<!-- notes below: skill never overwrites past this marker -->

**Note (review round 1):** `check_number` alone let the first value of a group pass without DuckDB's form (a lone
`Decimal('1E+2')` stayed `1E+2`, a 40-digit Decimal passed). Every value, the first too, is now added by
`arithmetic.add_to_sum`, which adds it to `0` (or to the sum so far) with `arithmetic.add`; the state still starts as
`None`. `arithmetic.average` checks its operands and turns an overflow into a `ValueError`. The test helper compares
DOUBLE exactly; only the avg results of DuckDB are compared up to the relative tolerance of `1e-12`.

### Running sums like DuckDB's 128-bit sum (2026-12-19)

`add_to_sum` checked the 38 digits after every addition, so the DECIMAL(38,0) values 6E37, 6E37, -6E37 failed in this
order but not in the order 6E37, -6E37, 6E37. DuckDB adds the unscaled values of a DECIMAL sum in a 128-bit integer
(HUGEINT) and gives 6E37 in both orders. Now every value is still checked (type, finite, at most 38 digits), but the
running sum of Decimals is exact and fails only when its unscaled value leaves ±(2**127 - 1)
(`arithmetic.SUM_LIMIT`), as DuckDB's "Overflow in HUGEINT addition"; values of different scales count at the larger
one. The 38 digits are checked once, when the sum is produced, by the new `arithmetic.sum_result`. There DuckDB
differs: it gives a sum of 39 digits within 128 bits (6E37 + 6E37) as a DECIMAL(38,0), a value outside its type that
fails in the next computation (`sum(v) + 0`); here the sum fails at once. `average` takes the running sum as DuckDB's
avg does, so the avg of 6E37 and 6E37 is 6E37.
