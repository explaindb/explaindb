# sql-post-join-filters — WHERE over the tables padded by outer joins, checked above the joins
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/464
---
## Context

`LEFT`, `RIGHT` and `FULL JOIN` pad the rows without a partner with NULL for the columns of the missing side; the
graph calls these tables *nullable relations*. The translator refused every `WHERE` conjunct that reads such a table,
as SQL applies `WHERE` after the joins, where its columns may be NULL, and a filter of the table's node would apply
before. So the anti-join idiom `FROM c LEFT JOIN o ON c.id = o.customer_id WHERE o.id IS NULL` (the customers without
an order) and a filter such as `WHERE o.total > 10` after a LEFT JOIN were refused. Since `sql-null-predicates`,
`IS [NOT] NULL` and three-valued logic work, so only the place of the condition was missing.

Checked in DuckDB 1.1.3 on the shop rows: the anti-join idiom gives customers 5 and 6, as `NOT EXISTS` does;
`c FULL JOIN o ON c.id = o.id WHERE c.id IS NULL OR o.id IS NULL` gives the three rows without a partner;
`… WHERE c.id > 2 OR o.total > 5` keeps `(6, NULL)`; after two LEFT JOINs in a row, `WHERE n.id IS NULL` keeps the
rows padded by either join. For `WHERE o.total > 1` after a LEFT JOIN, `EXPLAIN` shows an inner hash join: the
condition is never TRUE on a padded row, so DuckDB drops the outer join; the rows are those of the outer join with the
condition checked above it.

## Decision

- **Query graph.** `QueryGraph.of_query(…, post_join_filters=…)` and the property `post_join_filters`: the conjuncts
  of `WHERE` that read a nullable relation. Each may read any number of relations, but joins none of them.
  `of_query` checks (`ValueError`) that each reads at least one nullable relation (any other conjunct is a filter, an
  edge or a join predicate), its columns are in the schemas, it holds no aggregate and reads no joined relation of a
  semi or anti edge. `bind_subqueries` binds the scalar subqueries in them, and `str()` shows them under
  `after the joins:`, only if there are any.
- **Plan.** One `Filter` per post-join filter directly above the last join, below the grouping, `HAVING`, the computed
  outputs, `ORDER BY` and `LIMIT`. Every outer join has padded its rows there, also a `FULL JOIN` that pads both sides.
  The semi-join reduction needs no change: its Bloom filters drop only rows that an inner join drops anyway and stand
  neither on a nullable side nor in a query with a `FULL JOIN`; the post-join filter only drops more rows above.
- **Translation.** A `WHERE` conjunct that reads a nullable table becomes a post-join filter, also over three or more
  tables (it needs no hypergraph enumerator, as it joins nothing).
- **Refused** (`UnsupportedSQLError`; DuckDB accepts them): a post-join filter that would be the only join between
  tables, e.g. `FROM c LEFT JOIN o ON …, nation n WHERE n.id = o.id`, where DuckDB turns the LEFT JOIN into an inner
  join; `IN` and `EXISTS` subqueries over a nullable table (unchanged).

## Consequences

**Positive:** the anti-join idiom, `IS [NOT] NULL` and every other condition over the padded side of LEFT, RIGHT and
FULL JOIN give DuckDB's rows, also mixed with the kept side under `OR`, after several outer joins, with grouping,
`HAVING`, `ORDER BY`, `LIMIT` and scalar subqueries, and inside derived tables.
**Negative:** a condition that is never TRUE on a padded row (`o.total > 10`) still runs a `LeftOuterJ` whose padded
rows the filter drops; DuckDB plans an inner join and may push the condition below it.

## Out of scope & deferred

- **Outer-to-inner join conversion** for conditions that are never TRUE on a padded row (*null-rejecting*), as DuckDB
  does: an optimisation of its own, which would also translate the refused comma example above.
- **Inner `JOIN … ON` after an outer join** (step `feat/sql-inner-join-on`) refuses "an inner ON that reads a table
  padded with NULL by an earlier outer join". It can reuse this mechanism: a conjunct of such an ON over a padded
  table can become a post-join filter, while its equalities with tables that are not padded stay edges. This holds
  only while no later RIGHT or FULL JOIN pads the tables of that ON again: above such a join, the filter would drop
  the rows it pads, so that case needs a filter placed between the joins.
- `IN` and `EXISTS` over a nullable table.

## Alternatives rejected

- **The filter directly above the outer join that pads its table:** wrong when a later `FULL JOIN` pads the rows again
  and needs placement rules per join; above the last join is always right and simple to explain.
- **Join predicates over nullable relations:** a join predicate reads exactly two relations and sits above the join
  that adds the second; a post-join filter may read any number and must wait for all outer joins.
- **Converting null-rejecting outer joins to inner joins now:** changes the plan and the graph of queries that already
  run; a step of its own.

<!-- notes below: skill never overwrites past this marker -->

### Plan review (Fable; agy over quota)

GO. Taken over: a post-join filter that alone links a table is refused by the translator instead of failing as a
cross product in the plan; the refusals of IN and EXISTS over a nullable table live apart from the old WHERE refusal
and stay tested; more tests (NOT, LIKE and arithmetic on padded rows, a conjunct over three tables, a global aggregate
over no row, a Bloom check on the kept side together with the anti-join idiom, compiled filters above `FullOuterJ`);
the follow-up on inner `JOIN … ON` names the limit of a filter above the last join.

### Review notes (round 1, Fable; agy over quota)

PASS, no defect; 47 further queries probed against DuckDB in every mode. Taken over: an exact assertion for the
post-join filters of a full outer edge, a more precise refusal reason, a refusal test of a comma table linked to a
FULL JOIN only by WHERE.
