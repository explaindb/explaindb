# arithmetic-like-duckdb — Division by zero, NaN and infinity as in DuckDB
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/424 (re-opened from !422)
---
## Context

The arithmetic of `system/query_processing/arithmetic.py` refuses what DuckDB computes. A division by zero, a float
result beyond the range of a `float` (`1e308 * 10`) and every NaN or infinity as an operand raise a `ValueError`;
DuckDB 1.1.3 computes with `ieee_floating_point_ops` (on by default) as IEEE 754 does. A running sum of DECIMALs
may reach `-2**127` in DuckDB's 128-bit integer, but here only `-(2**127 - 1)`. All values below were checked in
DuckDB 1.1.3:

| expression | DuckDB |
|---|---|
| `1 / 0`, `1.5 / 0`, `1e0 / 0` | `inf` (DOUBLE) |
| `-1 / 0`, `1 / -0.0::DOUBLE` | `-inf` |
| `0 / 0`, `0.0 / 0`, `'nan'::DOUBLE / 0` | NaN |
| `1e308 * 10`, `1e400`, `'inf'::DOUBLE - 'inf'::DOUBLE` | `inf`, `inf`, NaN |
| `'nan'::DOUBLE = 'nan'::DOUBLE`, `'nan'::DOUBLE > 'inf'::DOUBLE` | true, true |
| `ORDER BY x` over NaN, 1, inf, NULL, -inf | -inf, 1, inf, NaN, NULL |
| `GROUP BY x` over two NaN | one group |
| `min`, `max` over 1, NaN, -inf | -inf, NaN |
| `sum`, `avg` over inf, -inf | NaN, NaN |
| `sum` of DECIMAL(38,0) passing `-2**127` | allowed; `2**127` overflows |
| `1 // 0`, `1 % 0` | NULL; neither operator exists here |

## Decision

- **Division by zero gives a `float`:** `x / 0` is `inf` or `-inf` by the signs of `x` and of the zero, `0 / 0` and
  `NaN / 0` are NaN, for every type of operand. Only a `float` zero has a sign (`-0.0`); an `int` or `Decimal` zero
  counts as positive, as DuckDB's DECIMAL and integers have no negative zero. The types of the results stay as they
  were, as they already match DuckDB (`/` gives DOUBLE, also for two integers).
- **A `float` may be infinite or NaN.** `check_number` accepts them; `+ - * /` and `neg` compute with them as IEEE
  754 does, and a `float` result beyond the range of a `float` becomes an infinity instead of an error. A `Decimal`
  NaN or infinity stays a `ValueError`, as DuckDB's DECIMAL has none, and so does an `int` or `Decimal` operand too
  large for a `float`, which no type of DuckDB holds.
- **SQL literals beyond a `float`** (`1e400`, an integer of 400 digits) are an infinity, as in DuckDB. A folded
  infinity or NaN compared with a DECIMAL column stays a `float`, as no `Decimal` of DuckDB is one.
- **A `Constant` may be a `float` infinity or NaN.** Its code is `float('inf')`, `float('-inf')` or `float('nan')`,
  its SQL `'inf'::DOUBLE`; two NaN constants are equal and have the same hash.
- **DuckDB's order of floats:** NaN equals NaN and is larger than every other number, `inf` included.
  `arithmetic.compare` follows it, and a comparison uses `compare` also when an operand is a constant that is an
  infinity or NaN. `Sort` puts NaN after every number and before `None`. `GroupBy` puts every NaN into one group
  (its key holds the one NaN `arithmetic.NAN`), and `min` and `max` follow the order by the new
  `arithmetic.minimum` and `arithmetic.maximum`. `sum` and `avg` add floats as IEEE 754 does: `inf + -inf` is NaN.
- **The running sum of DECIMALs** stays within `[-2**127, 2**127 - 1]` as DuckDB's HUGEINT: `SUM_LIMIT` (the largest
  value) is joined by `SUM_MINIMUM = -2**127`.
- **Tests compare with DuckDB** in both modes, in the tests of `arithmetic`, the expressions, `Map`, `Sort` (in
  `test_code_gen`), `GroupBy` and the SQL translation.

## Consequences

**Positive:** queries that DuckDB answers with `inf` or NaN give the same rows here, in either mode, also in the
order of a sort and in the groups of a grouping.
**Negative:** a comparison without an arithmetic operand or a non-finite constant still uses Python's operators, so
a NaN computed by a `Map` and compared by a later `Filter` with `price > 2` is never true here, unlike DuckDB.
Every `GroupBy` with grouping attributes or `min`, `max`, `sum` or `avg` imports `arithmetic` in its generated code.

## Out of scope & deferred

- Plain comparisons of columns that hold NaN, see above: routing every comparison through `compare` would make the
  generated code slower and harder to read; no TPC-H query compares a NaN.
- `//` and `%`: the SQL translation refuses them, the expressions have no such operator.
- `ORDER BY … DESC` puts NULL first here (as PostgreSQL) but last in DuckDB; unchanged.
- A final sum of 39 digits within 128 bits, which DuckDB gives and which fails here, see `group-by-duckdb-types`.

## Alternatives rejected

- Keeping the `ValueError` with a message that names DuckDB's result: queries over computed ratios would fail where
  DuckDB answers.
- Mapping NaN to `None` (SQL NULL): DuckDB keeps NaN as a value that sorts and groups apart from NULL.
- A Sort key or group key by a function call per row: an inline expression is as clear and needs no call per value.

## Scope-shift 2026-12-20

Every comparison of a predicate now goes through `arithmetic.compare`, not only one with an arithmetic operand or a
non-finite constant: DuckDB keeps a row whose column holds a NaN that a `Map` computed in `ratio > 2`, and two such
NaNs are equal; a `Decimal` compared with a `float` compares as a `float`. This replaces the negative consequence and
the first deferred item above. Cost: the generated code is longer, every comparison is a call
(`arithmetic.compare('<', tup['price'], 10)` instead of `tup['price'] < 10`), and every plan with a comparison imports
`arithmetic`. Since `compare` makes a comparison with `None` false, the rule of the SQL translation for the NULL of
an aggregate over no row, every comparison with `None` is now false, as DuckDB keeps no row for a comparison with
NULL; before, a plain comparison followed Python (`None != 1` true, `None < 1` a `TypeError`).
So a `float` constant compared with a DECIMAL stays a `float`; the translation no longer turns it into the `Decimal`
of its shortest form, which was wrong for a DECIMAL of more than 15 digits (`9007199254740993.0 = 9007199254740992e0`
is true in DuckDB). `VectorizedFilter` compares through `arithmetic.compare` as well.
`Constant(0.0)` and `Constant(-0.0)` differ, as `x / -0.0` is `-inf`; DuckDB 1.1.3 computes each alone so, but takes
the two constants for the same one in one query (`x / 0.0e0 > 1 AND x / -0.0e0 > 1`), which we do not follow.

<!-- notes below: skill never overwrites past this marker -->

**Review note: NaN in join keys.** DuckDB matches NaN with NaN in a hash join, also on a key of several columns and
in a semi join (`IN`, `EXISTS`), checked with DuckDB 1.1.3. `SHJ`, `SemiJ` and `VectorizedSHJ` built their keys from
the raw values, so two NaN objects never matched. Every key of a group or a join now passes through
`arithmetic.key_value`, which makes every NaN the one `arithmetic.NAN`. The generated code calls it too
(`arithmetic.key_value(tup['a'])`), for grouping keys as well: the call reads better than the inline expression in a
key of several columns, which revises the rejected alternative "a group key by a function call per row". So every
`SHJ` imports `arithmetic` in its generated code, and `CodeGen.ipynb` runs the generated program with the notebook's
`sys.path`. A Map's `0 / 0` gives the one `math.nan` (the same object as `arithmetic.NAN`), so the tests take NaNs of
their own from `nan / 1` and `inf / inf`.
