# sql-subqueries-inside-derived-tables — scalar subqueries inside derived tables (TPC-H Q22)
**Date:** 2026-12
**MR:** link TBD
---
## Context

SQL-92 step S5, part 6b, the second half of TPC-H Q22: its derived table `custsale` reads
`c_acctbal > (SELECT avg(c_acctbal) FROM customer WHERE …)`. A scalar subquery inside a derived table was refused, as
the graph of a derived table had no subqueries and only the subqueries of the outermost graph were run and bound.

## Decision

- **Translation.** `_prepare` takes the scalar subqueries out of every derived table's SELECT (also of each side of
  its set operation, of a query of `WITH`, of a derived table inside a subquery), with the checks of the outermost
  query (no subquery in GROUP BY, ORDER BY or an aggregate, none with ORDER BY or LIMIT), before any catalog lookup.
  It keeps the prepared subqueries in the meta data of the SELECT; `_set_operation` translates them with it, so they
  become subqueries of the derived table's graph, numbered there. A name that the first SELECT of a statement's set
  operation gives an unnamed subquery output stays with the placeholder.
- **LATERAL.** A subquery of a derived table that reads a relation around the derived table is refused as a
  correlated derived table (LATERAL): `_refuse_correlated_columns` looks the column up in the relations around the
  derived table after those of the derived table itself (`lateral`), qualified or not, in WHERE, the SELECT list and
  HAVING. Inside an IN subquery the refusal is the IN path's "a correlated subquery".
- **Types.** The column of a derived table that shows a subquery has the type of its value (`subquery_types` of the
  relations, read by `_output_type`), so the outer query compares a string or a date column correctly and rejects
  arithmetic on a string, as DuckDB does.
- **Running.** `with_subquery_values` binds the subqueries of the derived tables at any depth first
  (`QueryGraph.with_derived_queries`, which rebuilds the graph with new derived queries; `QueryGraph.derived_graphs`
  walks them, modelled on `_relation_names_of`), then those of the graph. `simple_plan` refuses a graph whose derived
  tables still have subqueries, also with `unbound_subqueries`, so a query document never holds the placeholder of a
  derived table under the number of the outer query's subquery.
- **Plan JSON.** A query document cannot hold the subqueries of a derived table yet; `query_to_json` refuses such a
  graph with a ValueError, also in the shell's EXPLAIN after the graph. Supporting it (also in Rust) is its own MR.
- TPC-H Q22 runs in full: all 22 queries. `TpchTest.EXPECTED` and its test are gone; Q22 needs no `PLACEMENTS`, as
  no graph of it has an inner join.

## Consequences

**Positive:** all 22 TPC-H queries run, interpreted and compiled.
**Negative:** Q22 and other queries with subqueries in derived tables have no query document yet.

## Out of scope & deferred

- Query documents and the Rust executor for subqueries of derived tables.
- A subquery's own scalar subqueries and EXISTS are not unnested with it.

<!-- notes below: skill never overwrites past this marker -->

## Review notes (Fable diff review: round 3 GO)

- Round 1: a derived table nested inside a subquery of a derived table lost its own subqueries; such a derived table
  is now prepared with its subquery (`_is_below`).
- Round 2: a derived table inside a subquery of a derived table that reads the outer query raised sqlglot's
  ValueError; it now sees the LATERAL scopes and is refused as "a correlated derived table (LATERAL)".
- Round 3: no wrong rows or false refusals found; Q22 matches DuckDB in both modes.
