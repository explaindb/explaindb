# sql-in-subquery — IN and NOT IN subqueries as semi and anti joins, count(DISTINCT x)
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/434
---
## Context

Step 7e of the optimizer roadmap. Step 7e-0 brought semi and anti edges, the operators `SemiJ` and `AntiJ` and
DuckDB's explicit `a SEMI JOIN b ON …`. TPC-H Q16 needs `ps_suppkey NOT IN (SELECT s_suppkey FROM supplier WHERE
s_comment LIKE …)` and `count(DISTINCT ps_suppkey)`; Q18 needs `o_orderkey IN (SELECT l_orderkey FROM lineitem GROUP BY
l_orderkey HAVING sum(l_quantity) > 300)`. The translator refuses every subquery and every DISTINCT inside an aggregate.

DuckDB 1.1.3 (checked): `x IN (SELECT y …)` keeps a row once whatever the number of matches (a semi join), `x NOT IN`
the rows without a match, all rows for a subquery without a row. A NULL among the subquery's rows makes `x NOT IN (…)`
never true. A subquery with more than one column is a Binder Error ("Subquery returns 2 columns - expected 1"), so is
an INTEGER compared with a VARCHAR; a DECIMAL compared with an INTEGER works. A name of the subquery is looked up in
its own tables first, then in the query's (a correlated subquery); the subquery's alias may hide one of the query.
DuckDB also runs IN under OR and in SELECT (a mark join), grouped subqueries, several tables, DISTINCT, ORDER BY,
LIMIT, OFFSET, an expression on either side and nested subqueries. `count(DISTINCT x)` is a BIGINT, 0 over no row;
all NaNs count once; `count(DISTINCT a, b)` and `count(DISTINCT *)` are Binder Errors.

## Decision

- **IN becomes a semi join.** A conjunct `x IN (SELECT y FROM t WHERE c)` of WHERE (maybe in parentheses, `NOT IN`
  also written `NOT (x IN …)`) is translated as `SEMI JOIN t ON x = y AND c` from the table of `x`, `NOT IN` as an
  ANTI JOIN, and the conjunct is removed from WHERE. Everything after that is 7e-0's: `t` is a joined relation, `c`
  its filters, `x = y` the column pair, `SemiJ`/`AntiJ` above the filtered scan of `x`'s table. The graph has no
  notion of a subquery; `t` comes after the tables of FROM in the nodes.
- **Scoping.** The subquery's table is looked up with the tables of FROM as a joined relation, and sqlglot's `qualify`
  runs over the whole query with the subqueries in it, which resolves each name in its own scope first, as DuckDB
  does. Afterwards, a column of the subquery that belongs to another table makes it correlated.
- **Refusals (`UnsupportedSQLError`, DuckDB accepts):** an IN subquery outside a conjunct of WHERE, under two NOTs or
  nested (`"subquery"`); a correlated subquery (`"a correlated subquery"`, step 7f); GROUP BY or HAVING, several
  tables or an aggregate in the subquery (its rows would be a derived table); ORDER BY, LIMIT, OFFSET and DISTINCT in
  it; an output or an operand that is no column, also when an output name in WHERE stands for an expression; an alias
  of the subquery's table that the query has, too. EXISTS stays refused.
- **`ValueError` (DuckDB rejects):** more than one output, also from `*`; `x.*` of a table that is not the subquery's;
  an aggregate in the subquery's WHERE or GROUP BY or in the operand; values that cannot be compared; unknown names.
- **NULL.** `NOT IN` is an anti join only while no column can be NULL, which holds for every table of the catalog and
  every output that is a column. Once columns can be nullable, `NOT IN` needs a check of the subquery's NULLs (DuckDB:
  no row at all) and of a NULL `x`.
- **`count(DISTINCT x)`.** `AggregateCall` and the operator's `Aggregate` get `distinct` (only for `count` of a value);
  `GroupBy` keeps a set per group and outputs its size, interpreted and compiled; values go through
  `arithmetic.key_value`, so all NaNs are one value. DISTINCT inside `sum`, `avg`, `min` and `max` stays refused.
- **TPC-H.** Q16 translates and runs in full against DuckDB, interpreted and compiled. Q18 is refused for its grouped
  subquery.

## Consequences

**Positive:** uncorrelated IN and NOT IN reuse the semi and anti edges, operators and plan of 7e-0 without any new
concept in the graph; Q16 runs.
**Negative:** the anti join gives the wrong rows for `NOT IN` as soon as a column can be NULL, a rule that later steps
must remember; many valid forms of IN are refused.

## Out of scope & deferred

- **Q18** lacks three things: (1) its subquery groups, so the joined relation must be a derived relation, a node with
  a graph of its own whose sub-plan is the build side of the semi join; that is step 7b's `DerivedTableNode`, and a
  second such concept here would duplicate it, so it follows once 7b is merged; (2) the subquery's `lineitem` has the
  alias of the query's `lineitem`, which needs a scope of its own for the subquery's names; (3) its output
  `sum(l_quantity)` has no name, which DuckDB names after its text.
- Subqueries over several tables or with aggregates (with derived relations, after 7b); IN under OR, NOT or in SELECT
  (mark join); correlated IN and EXISTS (step 7f); `= ANY`, `ALL`, row-valued IN; NULL semantics of NOT IN;
  DISTINCT in `sum`, `avg`, `min` and `max`.

## Alternatives rejected

- Rewriting the SQL text into `a ANTI JOIN t ON …` before the lookup: the table of an unqualified `x` is known only
  after `qualify`, and a name that both tables have would become ambiguous in the ON instead of the subquery's.
- Qualifying the subquery on its own: a correlated name would be an unknown column, a ValueError, instead of a refusal.
- A list of subqueries in the graph with sub-plans of their own: a second way to say "semi join", next to the edges of
  7e-0, and a second derived relation next to 7b's.
- `count(DISTINCT x)` as a grouping on the keys and `x` below a second grouping: two groupings for one aggregate, and
  two distinct counts of one query would need two such pairs.

<!-- notes below: skill never overwrites past this marker -->
