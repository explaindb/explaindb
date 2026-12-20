# sql-left-outer-join — LEFT OUTER JOIN from SQL, with NULL in the rows
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/432
---
## Context

TPC-H Q13 counts the orders of every customer, also of customers without orders: `customer LEFT OUTER JOIN orders
ON c_custkey = o_custkey AND o_comment NOT LIKE …`, then `count(o_orderkey)`, which is 0 for such a customer. The
translator refuses every explicit JOIN, and no operator keeps a row without a partner. The rows of an outer join hold
NULL (`None`) for the columns of the missing side, which no query could produce so far. `GroupBy` already skips `None`
in every aggregate but `count(*)` (as DuckDB does), arithmetic with `None` gives `None` and a comparison with `None`
is false; `Sort` puts `None` first when sorting descending (PostgreSQL), DuckDB puts NULL last in both directions. Q13
also reads a derived table with column aliases, which roadmap step 7b adds separately.

## Decision

- **Operator `LeftOuterJ`** beside `SemiJ`, with its orientation: the left child is the input whose tuples are all
  kept (probe side), the right child the input that may be missing (build side). Keys of one or more columns, as
  `SHJ`. `right_attributes` names the columns of the right input, which are `None` in the tuple pushed for a left
  tuple without a match; they cannot be learnt from the rows, as the right input may be empty. As in DuckDB, `None` in
  a key matches nothing: a right tuple with `None` in a key column is not put into the hash table. Interpreted and
  compiled; the generated code emits the parent's code once (a left tuple without a match loops over the padding as
  its only match). No vectorized variant: the simple plan does not use vectorized operators.
- **`Sort` puts `None` last in both directions**, as DuckDB, interpreted and compiled. NaN stays larger than every
  number. `NULLS FIRST` stays refused by the translator.
- **Query graph.** `JoinEdge` gets `left_outer` (default false): the edge is (part of) the ON condition of `left LEFT
  JOIN right`. The right end is a *nullable relation* (`QueryGraph.nullable_relations`); its filters are the conjuncts
  of its ON that read only it, applied before the join. `of_query` checks that every edge into a nullable relation is
  an outer edge from an earlier node and that no inner edge and no join predicate touches a nullable relation. `str()`
  writes `c - o (left outer): c.id = o.customer_id`.
- **Translation.** `a LEFT [OUTER] JOIN r ON condition`, with `r` a table, any number of times in FROM, also after
  commas. The ON condition is translated as WHERE is (TRUE dropped, OR factored, repetitions removed) and its conjuncts
  are sorted: one that reads only `r` is a filter of `r`; an equality of a column of `r` and a column of a table of the
  same FROM item (the tables since the last comma) is a column pair of an outer edge. The ON condition must have at
  least one such equality.
- **Refused as `UnsupportedSQLError`** (DuckDB accepts): `RIGHT JOIN`, `FULL JOIN`; every other explicit join as
  before (`JOIN … ON`, `INNER`, `CROSS`, `USING`, `NATURAL`, `ASOF`, `SEMI`, `ANTI`, `POSITIONAL`, `LATERAL`); in ON,
  a conjunct that does not read `r` (DuckDB keeps the left row, unmatched), any other conjunct over `r` and the left
  side (`a.x < r.x`, `a.x + 0 = r.x`), a conjunct without a column, an ON without an equality of columns (`ON TRUE`);
  a WHERE conjunct that reads a nullable relation (DuckDB filters after the join); in HAVING, `NOT` over a value that
  may be NULL: a column of a nullable relation, or `sum`, `avg`, `min`, `max` without GROUP BY or over an argument
  that reads a nullable relation.
- **`ValueError`** (DuckDB rejects): a join without its condition (`a LEFT JOIN r`, `a INNER JOIN r`), `NATURAL` or
  `CROSS` with ON or USING; an ON condition that reads a table outside its FROM item (an earlier comma table, a later
  table) or an output name; an aggregate in ON.
- **Plan.** In the greedy loop of `simple_plan`, a nullable relation is joined once all left ends of its outer edges
  are joined, as `LeftOuterJ(plan so far, filtered scan of r, …)`; every other relation as before by `SHJ`. Joining an
  inner relation after an outer join is the same as before it, as no inner edge reads a nullable relation.
- **Tests.** Shop queries with LEFT JOIN (unmatched customers, ON filters, aggregates over NULL, NULL groups, ORDER BY
  over NULL, chained outer joins with NULL keys, an inner join after an outer join) against DuckDB in both modes; the
  operator on its own; Q13's select-project-join part and its inner block, derived from DuckDB's text at run time
  with `count(o_orderkey)` named after the derived table's column alias, against DuckDB at scale factor 0.01.

## Consequences

**Positive:** queries with LEFT OUTER JOIN run with DuckDB's NULL semantics in joins, aggregates and ORDER BY; the
inner block of Q13 runs and agrees with DuckDB; Q13 is now refused only for its derived table ("subquery").
**Negative:** WHERE over the nullable side is refused; `Sort` changes its order of `None` when sorting descending;
the plan enumerators of step 6 do not know outer edges yet.

## Out of scope & deferred

- Derived tables with column aliases (step 7b); then Q13 needs nothing more of this step.
- WHERE over a nullable relation, `IS NULL`, `COALESCE`, three-valued `NOT`.
- RIGHT, FULL and inner `JOIN … ON`, USING, NATURAL; ON conditions that are no equality of columns.
- Outer edges in the DP enumerators (they read the adjacency matrix, which holds outer edges as joins).
- A vectorized outer join; `None` keys in `SHJ` (no inner join reads a nullable relation).

## Alternatives rejected

- A list of ON filters in the graph beside the node filters: with WHERE over a nullable relation refused, its filters
  are exactly the ON conjuncts over it; a second list adds an interface without a use.
- An outer join that builds on the kept side (needs a flag per build row and a pass at the end): the right-deep plan
  already probes with the kept side.
- Refusing ORDER BY over an output that may be NULL instead of changing `Sort`: DuckDB's order is the target anyway.
- RIGHT JOIN as a LEFT JOIN with the tables swapped: changes the column order and is not needed for TPC-H.

<!-- notes below: skill never overwrites past this marker -->

### Design review by agy (2026-12-20)

- Join syntax that DuckDB rejects is a `ValueError` before any refusal. Known difference: sqlglot reads `a JOIN r`
  without ON as `CROSS JOIN`, so it stays refused as "explicit JOIN", where DuckDB has a parser error.
- The tables an ON condition reads are checked on sqlglot's tree before the conjuncts are translated, so TRUE or OR
  factoring cannot hide a table outside the FROM item.
- sqlglot resolves the columns of ON against all tables of FROM: a column name that is ambiguous only because of a
  table outside the FROM item is a `ValueError`, where DuckDB takes the column of the item.

### Review notes (round 1)

- **More join syntax that DuckDB rejects** is a `ValueError` (checked in DuckDB 1.1.3): a side with a kind other than
  OUTER (`LEFT INNER JOIN`, `RIGHT SEMI JOIN`), `OUTER JOIN` without a side, `FULL JOIN`, `SEMI JOIN`, `ANTI JOIN` and
  `ASOF JOIN` without a condition, `POSITIONAL JOIN` with ON or USING. `FULL JOIN` is refused without the hint to
  swap the tables, which only fits `RIGHT JOIN`.
- **A column of the right table in HAVING that is no group key**, also under `NOT`, is a `ValueError`, as in DuckDB:
  NOT over a value that may be NULL is refused only after the graph has checked the group keys.
- **`LeftOuterJ` checks `right_attributes`**: a list or tuple of distinct, exact strs, so a str is not read as a
  sequence of one-letter names.

### Review notes (round 2)

- **Join keywords checked against DuckDB's grammar**: `NATURAL CROSS JOIN`, `POSITIONAL CROSS JOIN` and `POSITIONAL
  LEFT JOIN` are a `ValueError` (DuckDB 1.1.3: parser error). `ASOF FULL JOIN … ON`, which DuckDB 1.1.3 accepts, stays
  refused as "explicit JOIN".
