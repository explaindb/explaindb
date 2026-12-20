# sql-exists-unnesting — EXISTS and NOT EXISTS as semi and anti joins
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/435
---
## Context

Step 7f of the optimizer roadmap. TPC-H Q4, Q21 and Q22 filter with a correlated `EXISTS` or `NOT EXISTS`, e.g. Q4's
`EXISTS (SELECT * FROM lineitem WHERE l_orderkey = o_orderkey AND l_commitdate < l_receiptdate)`. Step 7e-0 added semi
and anti edges, the operators `SemiJ` and `AntiJ` and their place in the simple plan, but refused every subquery and
every ON conjunct other than an equality of a column of each side or a filter of the joined table. Neumann and Kemper,
"Unnesting Arbitrary Queries" (BTW 2015), turn a correlated subquery into a dependent join and push it down; when the
correlation is an equality of columns and the subquery has no aggregation, the dependent join of EXISTS becomes a semi
join and that of NOT EXISTS an anti join. Q21 also correlates by `l2.l_suppkey <> l1.l_suppkey`, a condition that is no
hash key.

DuckDB 1.1.3 (checked): a column of the subquery hides a column of the query with the same name; an outer-only
conjunct inside NOT EXISTS is no filter (`NOT EXISTS (… WHERE l.k = o.k AND o.x > 5)` keeps every `o` with `x <= 5`);
`EXISTS (SELECT count(*) …)` is always true; an aggregate in the subquery's WHERE, or one in its SELECT list that reads
only columns of the query, is a Binder Error; the SELECT list is otherwise not read, but its columns must exist; a
table joined by `SEMI JOIN` is not visible inside EXISTS.

## Decision

- **SQL.** A conjunct `EXISTS (SELECT … FROM t WHERE condition)` of WHERE, also in parentheses, becomes a semi edge,
  `NOT EXISTS (…)` an anti edge, from the one table of the query that the condition reads to `t`. sqlglot's `qualify`
  resolves the columns of the whole query with SQL's scoping, then the EXISTS conjuncts are taken out of WHERE. The
  condition is translated as WHERE is and sorted as an ON of 7e-0: a conjunct over `t` only is a filter of `t`, an
  equality of a column of each table a column pair, any other conjunct a **residual**. The SELECT list is not
  translated. The table of EXISTS is a joined relation, so the query does not see it.
- **Residuals.** `JoinEdge` gets `residuals`, the conjuncts of a semi or anti join that are no column pair and no
  filter of the joined relation, e.g. `l1.l_suppkey <> l2.l_suppkey` or `o.x > 5`. A row of `left` matches a row of
  `right` if every pair is equal and every residual is true. Only semi and anti edges have residuals; each reads only
  the two ends. The ON of `SEMI JOIN` and `ANTI JOIN` gets them, too, so the two refusals of 7e-0 for non-equalities
  and for conjuncts over the left table only are lifted: one rule for both syntaxes.
- **Operators and plan.** `SemiJ` and `AntiJ` take an optional `residual` predicate. Without it they keep the set of
  build keys as before; with it they keep the build tuples by key and test the residual on the merge of the probe tuple
  with each build tuple of equal key, in the generated code with an explicit loop that stops at the first match.
  `simple_plan` passes the residuals of the edge as one predicate.
- **Refusals.** `UnsupportedSQLError` for what DuckDB accepts: EXISTS outside a conjunct of WHERE (SELECT list, OR,
  `NOT NOT`, ON, HAVING, inside a subquery), a subquery with several tables or a JOIN, with GROUP BY, HAVING, ORDER BY,
  LIMIT, OFFSET or an aggregate in its SELECT list (general unnesting is step 7g), a condition that reads no table of
  the query or several, a condition without an equality of a column of each table (no hash key), an alias of the
  subquery's table that the query uses, too, and every other subquery (now checked before EXISTS).
  `ValueError` for what DuckDB rejects: an aggregate in the subquery's WHERE or one over columns of the query only in
  its SELECT list, an unknown or ambiguous column, a column of a SEMI JOIN's joined table inside EXISTS.

## Consequences

**Positive:** TPC-H Q4 and Q21 translate fully and return DuckDB's rows, interpreted and compiled. The explicit SEMI
and ANTI JOIN accept any condition with one equality of a column of each side.
**Negative:** `SemiJ` and `AntiJ` have two code paths, a set of keys and a hash table of tuples; the residual is
evaluated tuple by tuple, so a key with many build tuples that fail the residual is slow.

## Out of scope & deferred

- EXISTS outside a conjunct of WHERE, which needs mark joins; correlation with several tables of the query; an
  uncorrelated EXISTS; several tables or a JOIN in the subquery.
- Subqueries with aggregation or GROUP BY (general unnesting with the domain D, step 7g: Q2, Q17, Q20); LIMIT, ORDER
  BY and DISTINCT inside EXISTS.
- An alias of the subquery's table that the query uses, too (DuckDB lets the inner one hide the outer one).
- `IN (subquery)` (step 7e) and scalar subqueries (step 7c). Q22 needs a derived table in FROM, `substring` and a
  scalar subquery besides its NOT EXISTS.
- NULL semantics of semi and anti joins, once columns can be nullable.

## Alternatives rejected

- Qualifying each subquery on its own as `SELECT 1 FROM tables of the query, t WHERE condition`, as 7e-0 does for an
  ON: a name that both `t` and the query have would be ambiguous instead of `t`'s.
- Residuals as join predicates of a kind: a residual belongs to one semi or anti join and must be tested inside it;
  join predicates are tested above the joins.
- A conjunct over the left table only as a filter of it: wrong for NOT EXISTS and ANTI JOIN; one rule for both kinds.
- A hash table of tuples also without residuals: it would change the generated code of every semi and anti join.
- A generator expression (`any(…)`) in the generated code: the generated code runs with separate globals and locals,
  where a generator does not see the probe tuple.

<!-- notes below: skill never overwrites past this marker -->
