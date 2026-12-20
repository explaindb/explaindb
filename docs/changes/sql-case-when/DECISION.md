# sql-case-when — CASE WHEN from SQL
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/429
---
## Context

TPC-H Q8, Q12 and Q14 compute with `CASE`, e.g. Q14's
`sum(CASE WHEN p_type LIKE 'PROMO%' THEN l_extendedprice * (1 - l_discount) ELSE 0 END)`. The SQL translator refuses
every `CASE`, and the expression trees have no node for it. DuckDB 1.1.3 gives all results of a `CASE` one type,
checked on a table with `i INTEGER, d DECIMAL(15,2), d4 DECIMAL(15,4), s VARCHAR, dt DATE, f DOUBLE`:

| expression | DuckDB |
|---|---|
| `CASE WHEN s LIKE 'PROMO%' THEN d * (1 - d) ELSE 0 END` | DECIMAL(18,4); the ELSE gives 0.0000 |
| `CASE WHEN i = 1 THEN d ELSE d4 END` | DECIMAL(17,4): 1.5000 |
| `THEN i ELSE d`, `THEN 5 ELSE d` | DECIMAL(15,2): 1.00, 5.00 |
| `THEN i ELSE 1.5`, `THEN 1 ELSE 1.5` | DECIMAL(11,1): 1.0 |
| `THEN d * d4 ELSE 1` | DECIMAL(18,6): 1.000000 |
| `THEN sum(i) ELSE max(d)` with GROUP BY | DECIMAL(38,2) |
| `THEN i ELSE f`, `THEN d4 ELSE 1e0`, `THEN 1 WHEN … THEN 1.25 ELSE 0e0` | DOUBLE |
| `THEN d` without ELSE | DECIMAL(15,2), NULL when no condition holds |
| `THEN s ELSE 1`, `THEN dt ELSE s`, `THEN dt ELSE 1` | Binder Error: cannot mix the types |
| `THEN dt ELSE '2024-05-05'`, `THEN 1 ELSE 'a'` | casts the literal: a DATE; a Conversion Error per row |
| `CASE i WHEN 1 THEN 'one' ELSE 'other' END` | VARCHAR; tests `i = 1` |
| `sum(CASE WHEN … THEN d ELSE 0 END)` over rows of the ELSE only | 0.00, DECIMAL(38,2) |
| `count(CASE WHEN i = 1 THEN 1 END)` | 1: NULL is not counted |
| `WHERE NOT (CASE WHEN i = 1 THEN 1 END = 1)` | no row: NOT NULL is NULL |
| `THEN 99999999999999999999999999999999999.5 ELSE d4` | DECIMAL(38,3): the scale is lowered to fit 38 digits |

## Decision

- **A value expression `Case(branches, default)`** in `expressions.py`: pairs of a predicate and a value, tried in
  order; the value of the first true condition, else the default, else `None` (NULL). Only the chosen value is
  evaluated. It compiles to Python's conditional expression `(v1 if p1 else v2 if p2 else d)`. Its children are the
  conditions and values in order, the default last, so equality and hash need no more than the children.
- **Both forms of SQL.** The searched form `CASE WHEN p THEN v … END` and the simple form `CASE x WHEN y THEN v …
  END`, whose branches become `x = y`, as in DuckDB. A `CASE` may stand wherever a value may: in outputs, in
  conditions, inside aggregates and arithmetic. It is never folded, also without a column: its conditions are
  predicates evaluated per row.
- **One type for all results, as in DuckDB.** All results must be of one kind (number, string, date). Numbers get
  DuckDB's common type: DOUBLE if one result is a DOUBLE, else a DECIMAL with the largest scale if one is a DECIMAL,
  else an integer. The type of a number is known statically from the schema and the constants: `+ -` take the larger
  scale, `*` adds the scales, `/` and `avg` give a DOUBLE, `count` an integer, `sum`, `min` and `max` the type of
  their argument. A result of another type gets a zero of the common type added: a constant at once (`0` becomes
  `0.0000`), a column or computation as `Add(x, 0.00)` or `Add(x, 0.0)`, which the arithmetic of this repository and
  DuckDB both compute with the common type. So no new cast expression is needed.
- **Refused, as DuckDB accepts it (`UnsupportedSQLError`):** a `NULL` result, as every NULL literal; a string literal
  next to results of one other kind, which DuckDB casts to that kind; `NOT` over a predicate with a `CASE` without
  `ELSE`, as its NULL makes the NOT true here but NULL in DuckDB; `NOT` over `sum`, `avg`, `min` or `max` without
  GROUP BY now also in the outputs, where a `CASE` condition can hold it; the function `IF`, also inside a `CASE`.
- **Rejected, as DuckDB rejects it (`ValueError`):** results of two kinds that are no string literals, e.g. a VARCHAR
  column and a number, also when a string literal is a third result.
- **Date arithmetic with a `CASE`**: an integer `CASE` next to a date (`o.order_date + CASE … END`) is date arithmetic
  and stays refused, as with an integer column.
- **TPC-H:** the full texts of Q12 and Q14 translate and are compared with DuckDB in both modes. Q8 is still refused
  for its derived table in FROM (step 7b) and needs `extract(year FROM …)` besides.

## Consequences

**Positive:** Q12 and Q14 run as full queries with DuckDB's results; `CASE` works in every place of a value, with
DuckDB's types and scales, interpreted and compiled.
**Negative:** a converted result prints with its zero (`CASE WHEN … THEN o.id + 0.00 ELSE o.total END`). `None` now
also comes from a row-level expression, not only from an aggregate over no row; the operators already treat it as
NULL (aggregates skip it, an ascending sort puts it last, a comparison with it is false).

## Out of scope & deferred

- DuckDB lowers the scale of a common DECIMAL that would need more than 38 digits; here the scale stays the largest,
  which needs the precision of every value to follow. Such a result differs in scale or fails beyond 38 digits.
- NULL literals, `IF` and `IIF`, a `CASE` as a group key, string literals cast to the type of the other results.
- Q8: derived tables (7b) and `extract`.

## Alternatives rejected

- Results as they are, without a common type: `ELSE 0` would give `0` instead of `0.0000`, and a `sum` over rows of
  the ELSE only an integer 0 where DuckDB gives a DECIMAL 0.00.
- A cast expression with a target type: the catalog types have no DOUBLE, and adding a zero computes the same with
  the existing arithmetic.
- Refusing results of different types: Q14's `ELSE 0` next to a DECIMAL needs the common type anyway.

<!-- notes below: skill never overwrites past this marker -->

**Review notes (round 1).**
- `ORDER BY … DESC` puts `None` first in `Sort` (as PostgreSQL) but last in DuckDB 1.1.3 (checked:
  `ORDER BY x DESC` over 1, NULL, 2 gives 2, 1, NULL). A CASE without ELSE makes this reachable with many rows, so a
  descending sort key over an output that holds a CASE without ELSE is refused (`UnsupportedSQLError`); fixing `Sort`
  is a change of its own. The refusal of NOT over a CASE without ELSE also looks into aggregate arguments, so
  `NOT (count(CASE … END) > 1)` is refused although `count` is never NULL; refusing more than needed is allowed.
- Whether `+` or `-` is date arithmetic is decided for a CASE from the kinds of its results without translating it
  (`_case_kind`); translating it there made nested CASEs inside `+` take exponential time.
- A converted zero of scale 7 or more prints as `0E-7`, as every `Decimal` constant of that size does
  (`Constant.__str__`); only the text differs, not the value.
