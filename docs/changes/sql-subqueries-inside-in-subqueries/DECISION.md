# sql-subqueries-inside-in-subqueries — IN and correlated scalar subqueries inside an IN subquery (TPC-H Q20)
**Date:** 2026-12
**MR:** link TBD
---
## Context

SQL-92 step S5, part 5. TPC-H Q20 reads `s_suppkey IN (SELECT ps_suppkey FROM partsupp WHERE ps_partkey IN (SELECT
p_partkey FROM part WHERE …) AND ps_availqty > (SELECT 0.5 * sum(l_quantity) FROM lineitem WHERE l_partkey =
ps_partkey AND l_suppkey = ps_suppkey AND …))`. An IN subquery could hold no subquery of its own, and the unnesting
left a correlated scalar subquery whose query is an IN subquery.

## Decision

- An IN subquery that a derived table computes (`_needs_derived_table`: GROUP BY, HAVING, several tables, a computed
  output) may hold IN subqueries as conjuncts of its WHERE; an IN subquery that holds one is read from a derived table,
  too. Inside the derived table, the inner IN is a semi or anti join as anywhere else; it must read one table,
  output a column of it and hold no subquery of its own (also none that the unnesting turns into a join), else it is
  refused as "subquery" with that reason.
- The unnesting of correlated scalar subqueries also works when the query around them is an IN subquery: the derived
  table `unnested_n` joins its tables (inner join or LEFT JOIN, as before), so the IN subquery is read from a derived
  table. Inside an EXISTS subquery it stays refused (EXISTS reads one relation).
- The first check of the text lets a scalar subquery inside an IN subquery pass, as the unnesting may give it a
  derived table; the check after the unnesting refuses the rest, also uncorrelated ones, and the refusal "subquery"
  now shows the reason why a correlated one is left.
- TPC-H Q20 runs in full (`FULL_QUERIES`, semi-join placements); the benchmark's refusal test uses Q22.

## Consequences

**Positive:** 21 of the 22 TPC-H queries run in full.
**Negative:** an uncorrelated scalar subquery inside an IN subquery is still refused.

## Out of scope & deferred

- Subqueries inside derived tables (Q22), an IN subquery inside EXISTS, an IN subquery inside an IN subquery that
  needs a derived table of its own (several tables, GROUP BY, a computed output, a subquery of its own).
- A correlated scalar subquery inside EXISTS: refused with the reason "the subquery stands inside an EXISTS
  subquery"; before the unnesting, such a scalar subquery passes the first check of the text.

<!-- notes below: skill never overwrites past this marker -->

## Review notes (Fable diff review)

- Round 1: no wrong rows in about 70 shop probes and Q20; nested IN subqueries that need a derived table of their
  own were refused with false messages, now refused with the fitting one; the refusal of a correlated IN subquery
  names an IN subquery of its own as a cause; a correlated scalar subquery inside EXISTS shows its reason; tests added.
