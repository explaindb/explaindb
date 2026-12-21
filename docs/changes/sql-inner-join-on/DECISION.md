# sql-inner-join-on — explicit inner joins in SQL
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/455
---
## Context

The SQL translator refused `[INNER] JOIN … ON` and `CROSS JOIN` as "explicit JOIN" (hint: list the tables in FROM and
join them in WHERE), while `LEFT`, `RIGHT` and `FULL [OUTER] JOIN … ON` (`sql-left-outer-join`,
`sql-right-full-outer-join`) and `SEMI`/`ANTI JOIN … ON` (`sql-semi-anti-join`) are translated. Students write inner
joins with `JOIN … ON` more often than with commas. An inner join is a cross product followed by its condition, so its
graph is that of the comma form.

DuckDB 1.1.3, checked by running it: the ON of `JOIN t` may read `t` and every table before it, also one before a
comma (`FROM a, b JOIN c ON a.y = c.y` is accepted; for LEFT and SEMI JOIN it is "Non-inner join on correlated columns
not supported"); a later table or an output name is a binder error. `a LEFT JOIN b ON … JOIN c ON b.y = c.y` applies
the inner ON after the outer join, so it drops the padded rows, while `… ON b.y = c.y OR a.v > 25` keeps them.
`a JOIN b ON … SEMI JOIN c ON c.y = a.y` is accepted (the left side of the SEMI JOIN is `a ⋈ b`). `USING` and
`NATURAL` merge the columns they compare into one in `SELECT *`. `a JOIN b` without ON is a parser error, but sqlglot
reads it as `CROSS JOIN`. Joins in parentheses are accepted.

## Decision

- **`[INNER] JOIN t ON condition` is `, t` with the condition in WHERE.** `_inner_join_conditions` collects the ON
  conditions in the order of FROM; `_translate_select` translates them and WHERE, in this order, as one condition
  (each with `_conjuncts_of_where`, repetitions removed over all of them). So the graph equals the comma form with the
  ON conditions first in WHERE: equalities become inner edges, one-table conjuncts filters, other conjuncts join
  predicates; ORs are factored as in WHERE. `CROSS JOIN t` is `, t`.
- **FROM items.** An inner or CROSS join belongs to the FROM item of the table before it, as an outer join does; only
  a comma (`_is_comma`) starts a new item. So the ON of a later LEFT JOIN may read both tables of an inner join (the
  nullable table then has two outer edges), and a RIGHT or FULL JOIN after an inner join is refused as after any other
  join of its item.
- **Scope of the inner ON:** `t` and every table before it in FROM. A later table, the table of an earlier SEMI or
  ANTI JOIN or an output name is a `ValueError`, as DuckDB's binder.
- **Refused (`UnsupportedSQLError`), DuckDB accepts:** an inner ON that reads a nullable table of an earlier outer join
  (DuckDB applies it after that join; turning the outer join into an inner one is valid only for a condition that
  rejects NULL); `JOIN … USING` and `NATURAL JOIN` (merged columns in `SELECT *`; hint: write ON with an equality per
  column); joins in parentheses (hint: write them without); a SEMI or ANTI JOIN directly after an inner or CROSS JOIN
  of its item (its left side would be two tables); IN and EXISTS in ON (as before, they are translated only as
  conjuncts of WHERE). A scalar subquery in ON is translated as in WHERE.
- **`ValueError` (DuckDB rejects):** `a JOIN b` without ON: `_parse` counts the tokens `CROSS JOIN` in the text and
  the CROSS joins of the tree, before WITH is inlined; an unquoted name `cross` is a `CROSS` token, too, so pairs are
  counted. `CROSS JOIN … ON` and an aggregate in ON stay `ValueError` as before.
- **Tests.** Graphs of explicit inner joins equal those of the comma form (filters, edges, join predicates, outputs,
  nullable relations), also next to LEFT, RIGHT, SEMI JOIN and commas; refusals and `ValueError`s; shop queries against
  DuckDB in both modes (one-table and non-equality conjuncts, three tables, ON over a table before a comma, CROSS JOIN,
  LEFT JOIN after an inner join whose ON reads both tables, inner join after LEFT and RIGHT JOIN, SEMI JOIN before,
  derived table, IN subquery, scalar subquery in ON, aggregates); the plan equals the comma form's plan.

## Consequences

**Positive:** queries with `JOIN … ON` run unchanged, with DuckDB's rows; the tutorial can show that `JOIN … ON` and
the comma form are the same graph.
**Negative:** an error in an inner ON may be worded for WHERE by the graph's checks (e.g. a condition over three
relations); `str(graph)` does not show which conjuncts came from ON.

## Out of scope & deferred

- `USING` and `NATURAL` (merging columns in `SELECT *`); joins in parentheses and nested joins
  (`a JOIN b JOIN c ON … ON …`, refused as "nested joins"). `a JOIN b CROSS JOIN c ON …`, which DuckDB reads as
  `a JOIN (b CROSS JOIN c) ON …`, is a `ValueError` here: sqlglot gives it the same tree as `a CROSS JOIN b CROSS JOIN
  c ON …`, which DuckDB rejects.
- An inner ON over a nullable table (outer-join simplification for NULL-rejecting conditions).
- A SEMI or ANTI JOIN after an inner join, whose left side is several tables.
- Unqualified columns in ON are resolved by sqlglot over the whole FROM, not only over the tables up to the join as
  in DuckDB, as for outer joins already: a name of an earlier and a later table is ambiguous here.

## Alternatives rejected

- **Rewriting `JOIN t ON c` into `, t` with `AND c` in WHERE in the tree:** a comma starts a new FROM item, so the ON
  of a later `LEFT JOIN` could no longer read the tables before `t`, and a RIGHT JOIN after it would pad only `t`.
- **Inner edges translated apart from WHERE:** would repeat the sorting of `_build_graph`; the comma form shows that
  they are the same.
- **Refusing CROSS JOIN** to avoid sqlglot's reading of `a JOIN b`: counting `CROSS JOIN` tokens is short and keeps
  DuckDB's error.

<!-- notes below: skill never overwrites past this marker -->

### Design review (Fable reviewer, agy quota exhausted, 2026-12-21)

- Count `CROSS` followed by `JOIN`, not every `CROSS` token (an unquoted alias `cross`).
- A LEFT JOIN after an inner join whose ON reads both tables gives two outer edges into one table: tested against
  DuckDB in both modes.
- The refusal of a RIGHT or FULL JOIN after an inner join comes before the check of the inner ON (`_outer_joins` runs
  first), so the message names the RIGHT JOIN.
- Tests for both shapes of joins in parentheses, EXISTS in ON, a correlated scalar subquery in ON, a SEMI JOIN before
  an inner join and after a comma that follows one, and an inner ON that reads the table of a SEMI JOIN.

### Review notes (round 1)

- `/code-review high`: no findings. Diff review by a reviewer agent (agy quota exhausted), with about 110 extra
  queries compared against DuckDB: no wrong rows; nested joins without parentheses are refused as "nested joins"
  instead of the argument name `JOINS`; the `ValueError` tests check sqlglot's message; long docstring lines rewrapped;
  step comments in the new tests.
