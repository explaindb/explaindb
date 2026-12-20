# sort-nulls-last — Sort puts NULL last in both directions, as DuckDB
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/427
---
## Context

`Sort` in `system/query_processing/operators.py` sorts each key by `(v is None, v != v, v)` and reverses the whole
order for a descending key. Ascending, the numbers come first, then NaN, then `None`; descending, `None` comes first,
as in PostgreSQL. DuckDB 1.1.3 puts NULL last in both directions (`default_null_order` is `nulls_last`), and the SQL
translator already follows DuckDB: sqlglot fills `nulls_first=False` for `ASC` and `DESC`, and only an explicit
`NULLS FIRST` is refused. So a descending sort over a key with `None` gave another order than DuckDB. Checked in
DuckDB 1.1.3:

| `ORDER BY` over NaN, 1, NULL, inf, -inf, NaN, NULL (ties by input position) | DuckDB |
|---|---|
| `x ASC` | -inf, 1, inf, NaN, NaN, NULL, NULL |
| `x DESC` | NaN, NaN, inf, 1, -inf, NULL, NULL |
| `a DESC, b` over (1, NULL), (NULL, 2), (1, 3), (NULL, NULL), (2, 1) | (2, 1), (1, 3), (1, NULL), (NULL, 2), (NULL, NULL) |

`Sort` is the only sort operator of query plans: there is no vectorized or NumPy sort, the external merge sort of
`sorting.py` sorts no NULLs, and the Rust port does not contain the operators.

## Decision

`Sort` puts `None` last in both directions, in the interpreter and in the generated code. A descending key sorts by
`(v is not None, v != v, v)` in reverse: `None` gets the smallest first element, so the reversed sort puts it last,
while the values keep their reversed order, NaN first. An ascending key keeps `(v is None, v != v, v)`. Each key
remains one stable sort, so ties keep the input order. `None` is never compared with a value, as the first element
of its key differs from every value's.

## Consequences

`ORDER BY … DESC` over a NULL value gives DuckDB's order. Two tests of `Sort` take their expected order from DuckDB:
one key with NaN, infinities and `None` in both directions, and three keys in every mix of directions with `None`,
NaN, strings and ties; two smaller tests state the order by hand. The tutorial pages on operators and on the SQL
translation state the NULL order.

## Out of scope & deferred

- `NULLS FIRST`: `SortKey` holds no NULL order of its own, so it stays refused.
- NULL values in the SQL tests: no sample row holds NULL, and an aggregate over no row is a single row.

## Alternatives rejected

- Two sorts per descending key (the reversed value sort, then a stable sort by `v is None`): one more pass per key and
  longer generated code for the same order.
- A wrapper class with SQL's order in `__lt__`: slower, and harder to read in the generated code.

<!-- notes below: skill never overwrites past this marker -->
