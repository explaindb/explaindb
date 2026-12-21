# sql-distinct — SELECT DISTINCT and DISTINCT inside every aggregate
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/456
---
## Context

`SELECT DISTINCT` is Entry level SQL-92 and one of the first things students write, but the translator refused it
everywhere, also inside IN subqueries, derived tables and `WITH`. Of the aggregates over different values only
`count(DISTINCT x)` was translated; `sum`, `avg`, `min` and `max` with DISTINCT were refused. The SQL-92 gap report
lists both as the next small steps.

## Decision

- **`SELECT DISTINCT` is a flag of the query graph**, `QueryGraph.distinct` (`of_query(…, distinct=True)`, kept by
  `bind_subqueries`); the graph text heads its outputs `outputs (distinct):`. The simple plan puts a `GroupBy` on the
  attribute of every output (each once), without aggregates, above the `Map` of computed outputs and below `Sort` and
  `Limit`. So the plan shows the textbook equivalence: DISTINCT is a grouping by all outputs. It reuses the hash
  grouping as it is: NULL forms one group (NULLs from outer joins count once), all NaNs one group, and the first value
  seen of `-0.0` and `0.0` is kept, as in DuckDB.
- **Where DISTINCT counts.** The flag is set for the query, a derived table, a common table expression (inlined as a
  derived table), a scalar subquery (`(SELECT DISTINCT x …)` with one different value is no "more than one row"
  error) and an IN subquery that reads the derived table `unnamed_subquery`. An IN subquery that becomes a semi or
  anti join directly and the SELECT list of EXISTS ignore it: a semi or anti join only asks whether a partner exists,
  so DISTINCT changes no row there. An IN subquery with LIMIT, where it would, is refused as before.
- **`count/sum/avg/min/max(DISTINCT x)`** reuse the mechanism of `count(DISTINCT x)`: the group keeps the set of the
  different values (`<name>_seen`), and `arithmetic.aggregate_of_distinct` folds them as the aggregate without
  DISTINCT does (`add_to_sum` and `sum_result`, `average`, `minimum`, `maximum`), in both modes. The types are
  DuckDB's (checked with `typeof`): `sum(DISTINCT INTEGER)` HUGEINT (`int`), `sum(DISTINCT DECIMAL(15,2))`
  DECIMAL(38,2), `avg(DISTINCT …)` DOUBLE, `min/max(DISTINCT x)` the type of `x`; NULL (`None`) without a value.
  An output without a name gets DuckDB's name, e.g. `sum(DISTINCT o.total)`.
- **As in DuckDB 1.1.3, `ValueError`:** `sum/avg(DISTINCT a, b)` ("no sum of two values"), `sum(DISTINCT *)`,
  `sum/avg(DISTINCT x)` of a string or a date, nested aggregates, and every error of the query without DISTINCT
  (a column outside GROUP BY, `ORDER BY 2` out of range, `ORDER BY 'x'`).
- **Refused (`UnsupportedSQLError`), DuckDB accepts them:** `DISTINCT ON (…)` (not SQL-92); `min/max(DISTINCT x, n)`
  (a top-n list in DuckDB), as without DISTINCT; ORDER BY a value that is no output, as without DISTINCT (DuckDB 1.1.3
  accepts `SELECT DISTINCT c.nation_id … ORDER BY c.id`); FILTER of an aggregate, as before.
- **Tests.** Graph structure and refusals in `test_sql_to_query_graph`; a systematic table of shop queries against
  DuckDB in `test_simple_plan` (DISTINCT with inner and outer joins, WHERE, GROUP BY/HAVING, ORDER BY/LIMIT,
  subqueries of every kind, CASE and arithmetic outputs, empty and all-duplicate inputs, DISTINCT aggregates over
  every type), each interpreted, compiled and with `semi_join_reduction=True`; the plan shape; `GroupBy` and
  `aggregate_of_distinct` over NULL, NaN and empty groups; plan JSON of a distinct sum.

## Consequences

**Positive:** DISTINCT works everywhere a SELECT is translated, with one flag and no new operator; the plan explains
DISTINCT as a grouping.
**Negative:** a DISTINCT aggregate keeps all different values of its group in memory, as `count(DISTINCT x)` already
did; `min/max(DISTINCT x)` keeps a set it does not need.

## Out of scope & deferred

- `DISTINCT ON`, and ORDER BY a value that is no output.
- A sort-based duplicate elimination, and DISTINCT in the cost-based enumerators, which read only the join graph.

## Alternatives rejected

- **Rewriting the SQL into `GROUP BY` the outputs:** GROUP BY takes columns only here, and DISTINCT over aggregates
  (`SELECT DISTINCT count(*) … GROUP BY …`) is a second grouping above the first, which no GROUP BY can say.
- **A derived table around the query, grouped by all its columns:** an extra node and renamed columns in the graph and
  the plan, for the same rows.
- **A new `Distinct` operator:** it would duplicate `GroupBy` without aggregates.
- **Two merge requests (SELECT DISTINCT, DISTINCT aggregates):** both are "DISTINCT" of SQL-92 and small; one change
  keeps the tests and the docs in one place.

<!-- notes below: skill never overwrites past this marker -->

### Notes from the design review (Fable, as agy was over its quota) (2026-12-21)

- Correlated subqueries are refused before DISTINCT matters; EXISTS ignores its SELECT list.
- DISTINCT is dropped only in semi and anti joins, never where LIMIT could make it count (IN with LIMIT is refused).
- The graph is built only by `of_query` and `bind_subqueries`, and planned only by the simple plan, so the flag cannot
  be lost on the way.
- sqlglot parses `min(DISTINCT x, 2)` with the 2 as a separate argument, so the check for a second argument runs for
  calls with and without DISTINCT.
- Tests compare multisets unless ORDER BY gives a total order, and DISTINCT with LIMIT only under such an order.

### Notes from the code review (Fable, as agy was over its quota) (2026-12-21)

- About 85 further DISTINCT queries against DuckDB, interpreted and compiled, gave no wrong row or type.
- DISTINCT without a value (`count(DISTINCT)`, which DuckDB does not parse) is a `ValueError`, not an `IndexError`.
- A direct test of the graph flag (text, `bind_subqueries`, a flag that is no bool); stale examples ("a query with
  DISTINCT") and the tutorial text on the distinct count updated.
