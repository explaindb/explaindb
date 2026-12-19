# sql-like — LIKE in the SQL translator
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/403
---
## Context

`sql_to_query_graph` (MR `sql-query-graph`) refused every `LIKE`, as there was no predicate to translate it into.
MR `like-predicate` added `Like(column, pattern)`: the operand is a column, the pattern a string, matched without
backtracking, case-sensitively and without an escape character, as DuckDB without `ESCAPE`. Both records deferred
the mapping to this MR.

## Decision

- `a LIKE 'p'` and `a ~~ 'p'` become `Like(a, 'p')`; `a NOT LIKE 'p'`, `a !~~ 'p'` and `NOT a LIKE 'p'` become
  `Not(Like(a, 'p'))`. A LIKE reads one relation, so the existing sorting makes it a filter of that node, or a part of
  an OR or a join predicate like any other predicate.
- Only the arguments `this`, `expression` and `negate` of sqlglot's `Like` are accepted, as for `IN`; anything else
  is an `UnsupportedSQLError`, so no clause is dropped silently.
- The checks follow DuckDB, operand first, then pattern. The operand must be a string column; a column of another
  type or a constant that is no string is a `ValueError` (DuckDB rejects it), a string constant on the left an
  `UnsupportedSQLError` (valid in DuckDB, but `Like` matches a column). The pattern must be a string literal; a
  number or date is a `ValueError`; a column, an expression, `NULL`, `ANY (…)` or `ALL (…)` an `UnsupportedSQLError`.
- `ILIKE` and `LIKE … ESCAPE` stay refused before the tables are looked up, `SIMILAR TO` as a function there,
  `GLOB` as an unknown condition.
- The TPC-H tests keep the LIKE conjuncts of the select-project-join parts. Only Q9 gains coverage: the LIKEs of Q2,
  Q13, Q16 and Q20 sit next to subqueries or an explicit JOIN, which are still refused. Patterns appear in the
  repository only as `<constant>`.

## Consequences

**Positive:** students can write LIKE and NOT LIKE in SQL and see the `Like` filter in the query graph; Q9's
select-project-join part is translated completely and compared with DuckDB.
**Negative:** a few more refusals happen after the tables are looked up (constant operand, pattern that is no string
literal), so a query over a missing table reports the table first.

## Out of scope & deferred

- `ILIKE` (a case-insensitive `Like`), `ESCAPE` (an escape character in `Like`), `LIKE ANY/ALL`, `GLOB`,
  `SIMILAR TO`, and SQL's NULL semantics for LIKE.
- A string constant on the left of LIKE: `Like` matches a column by design.

## Alternatives rejected

- Desugaring LIKE into other predicates in the translator: no such predicates exist; `Like` was built for this.
- Folding a LIKE with a constant on the left to TRUE or FALSE: valid, but never seen in TPC-H, and a code path
  students would not meet.
- Coercing a column of another type to a string, as other systems might: DuckDB rejects it, and the translator
  follows DuckDB.

## Scope-shift 2026-12-19

DuckDB rejects `LIKE ANY (…)` and `LIKE ALL (…)` in every form (a list, an array, a subquery). With a list they
are a `ValueError` that says how to write them ("write an OR of LIKEs" for ANY, "an AND" for ALL), not an
`UnsupportedSQLError` as decided above, and the quantifier is checked before the operand. An array or a subquery is
refused earlier, as a function or a subquery, in the fixed order of the checks. Invalid SQL on either side wins
over a form that is not translated: `'a' LIKE 5` and `n.name LIKE n.id` (an INT column) are a `ValueError`, and
`NULL` on either side is an `UnsupportedSQLError` only if the other side is valid. Found while writing the tests and
in the review; following DuckDB is the rule of the translator.

<!-- notes below: skill never overwrites past this marker -->
