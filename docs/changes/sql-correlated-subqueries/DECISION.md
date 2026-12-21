# sql-correlated-subqueries — simple unnesting of correlated scalar subqueries
**Date:** 2026-12
**MR:** link TBD
---
## Context

SQL-92 step S5 (roadmap 7g). TPC-H Q2 and Q17 compare a column with a correlated scalar subquery, e.g. Q17's
`l_quantity < (SELECT 0.2 * avg(l_quantity) FROM lineitem WHERE l_partkey = p_partkey)`; every such subquery was
refused as "a correlated subquery". Neumann and Kemper, "Unnesting Arbitrary Queries" (BTW 2015), read a correlated
subquery as a **dependent join** and replace it by ordinary joins: if the subquery reads the query only through
equalities `inner column = outer column` (**simple unnesting**), it is computed once per value of the inner column,
grouped by it, and joined back on the equality; otherwise a domain `D` of the outer bindings is joined in (general
unnesting). Derived tables, `LEFT JOIN … ON`, COALESCE and post-join filters exist already; cross products do not
(S7).

DuckDB 1.1.3 (checked on the shop data): a count over no row is 0 (`(SELECT count(*) … WHERE o.customer_id = c.id) = 0`
keeps customers 5 and 6), every other aggregate NULL; with GROUP BY in the subquery a missing group is NULL, also for
count; an aggregate over columns of the query only (`max(c.nation_id)` inside the subquery) belongs to the query
("WHERE clause cannot contain aggregates"); a subquery without an aggregate that returns several rows is an error
when it runs; `count(*) + c.nation_id` without correlation reads every customer.

## Decision

- **A rewrite of SQL into SQL.** `system/query_optimization/unnesting.py` rewrites sqlglot's tree before `_prepare`:
  each correlated scalar subquery that simple unnesting covers becomes the derived table
  `(SELECT b AS key_1, agg AS value_1 FROM … WHERE <its other conjuncts> GROUP BY b) AS unnested_n`, joined on
  `unnested_n.key_1 = <outer column>`, and the subquery becomes its output with each aggregate replaced by
  `unnested_n.value_i`. The rest of the translator, both execution modes, the semi-join reduction and the JSON plans
  see only derived tables and joins. Two equalities with the same outer column share one key, and the second inner
  column becomes an equality inside the derived table, which keeps it connected (two levels of nesting).
- **Name resolution.** Which columns belong to a query around the subquery needs the catalog: every column gets a
  number in `meta`, sqlglot's `qualify` (without expanding aliases or stars) resolves a copy, and the number leads
  back to the original column. The original tree is rewritten, so DuckDB's output names, the token checks and the
  messages stay; a moved column gets its alias as qualifier, after a check that the alias still names the same table
  where it moves to.
- **Rules covered.** A scalar subquery in WHERE (also under OR, NOT, CASE, inside an expression) with one output that
  computes with `count`, `sum`, `avg`, `min`, `max`; every conjunct of its WHERE that reads the query is an equality
  of a column of its own tables with a column of the query; columns of the query may also stand in its output outside
  the aggregates. Without any such equality, each aggregate becomes an uncorrelated scalar subquery of its own.
- **The count bug.** An inner join (a comma item and the key equalities in WHERE) is used when the subquery is an
  operand of a comparison that is a conjunct of WHERE (maybe inside arithmetic) and its output is NULL over no row;
  a missing group then drops the row as the NULL comparison would. Otherwise — a count, OR, NOT, CASE, COALESCE,
  IS NULL, or an outer column of a table padded by an outer join — `LEFT JOIN … ON` at the end of the FROM item of
  the correlated table, and each count is read through `COALESCE(…, 0)`.
- **`*` of the query** becomes `a.*, b.*, …` over its visible tables before the derived table joins it; `_prepare`
  lets `t.*` pass its token check as it does `*`.
- **Order of errors.** `_prepare` runs on a copy before the unnesting, so the construct a query is refused for does
  not change; an unknown table or a failing `qualify` leaves the tree as written.
- **Refusals.** A correlated subquery that the rules do not cover stays and is refused as before ("a correlated
  subquery"), now with the reason from `meta`: no equality (`o.customer_id < c.id`, a cross product), an equality
  with a computed value, a column of the query inside an aggregate, no aggregate, GROUP BY, HAVING, DISTINCT, a count
  correlated with several tables (the ON of the LEFT JOIN would read two FROM items), tables of the subquery joined
  only through the query, a scalar subquery or EXISTS inside it, a host that is an IN or EXISTS subquery, a place
  other than WHERE.
- **Shared helpers.** `nullable_aliases` and `is_comma` move from `sql_to_query_graph` into `unnesting`, which both
  use.

## Consequences

**Positive:** TPC-H Q2 and Q17 run in full, in both modes, with DuckDB's rows; students can print the unnested SQL
and run it in DuckDB; tests check the rewrite itself against DuckDB (original and rewritten text give the same rows).
**Negative:** the grouped derived table holds a row for every key, also those the query does not need (Q17 groups
all of lineitem); a refusal or a plan may name `unnested_1`, a table the user did not write.

## Out of scope & deferred

- General unnesting with the domain D (non-equality correlation next to an equality, columns of the query inside
  aggregates, a count correlated with several tables); correlation without any equality needs cross products (S7).
- Correlated IN / NOT IN (next MR), EXISTS over several tables or with aggregates, correlated subqueries in the
  SELECT list, HAVING, GROUP BY and ORDER BY; subqueries inside derived tables and inside IN subqueries (Q20, Q22).
- Mark and single joins: not needed while a subquery without an aggregate and IN/EXISTS under OR stay refused.

## Alternatives rejected

- **A dependent-join node in the query graph** that `simple_plan` unnests: the graph is a graph of relations and
  equality edges, and unnesting always removes the dependent join before planning; the node would add machinery to
  the graph, the plans, the JSON format and both modes for a form that is never executed.
- **Running the subquery for every row** (nested loops): the opposite of what unnesting teaches.
- **Rewriting the qualified copy** instead of the original tree: it changes output names and quoting, which the
  checks of the text and the messages read.
- **A LEFT JOIN for every subquery:** correct, but an inner join keeps the graph simpler and lets the planner join
  in any order where NULL drops the row anyway.

<!-- notes below: skill never overwrites past this marker -->

## Notes from the plan review (Fable, round 1: GO with conditions)

- The outer side of a correlation is restricted to one plain column (an expression would be no join edge).
- A derived table whose tables would be joined only through the query is refused (connectivity check).
- An outer column of a padded table uses the LEFT JOIN form, since a key equality over it is a filter above the
  outer join.
- `USING` and `NATURAL JOIN` leave the tree unchanged; `qualify` runs without expanding aliases and stars, and a
  column number that appears twice leaves the tree unchanged.
- Correlated IN was split into an MR of its own; Q20 and Q22 move to the MR for subqueries in derived tables.
- Tests: a NULL group of the subquery's LEFT JOIN and NULL bindings; the DuckDB oracle of the rewrite.

## Review notes (round 1: Fable diff review, /code-review)

- Two correlated subqueries in one WHERE: the key equalities are now added to WHERE without copying it, so a later
  subquery still stands in the tree and is unnested, too.
- An alias that an inner query reuses (`orders c` inside `customer c`) no longer hides the outer table for a column
  that the inner one lacks: each table and derived table notes its columns, and the owner of a column is the
  innermost relation of its alias that has it, as in DuckDB.
- `GROUP BY 1`, which `qualify` copies into GROUP BY, is unnested; a statement whose names `qualify` cannot resolve
  (an output name in WHERE or GROUP BY) is refused with that reason.
- `*` over several tables next to other outputs in the statement is refused with a reason instead of an error about
  an output without a name; all checks of a subquery now run before the tree changes, and a host without FROM or a
  WHERE of an aggregate's FILTER is no place to unnest.
