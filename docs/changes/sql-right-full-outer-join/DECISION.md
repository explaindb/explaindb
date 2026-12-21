# sql-right-full-outer-join — RIGHT and FULL OUTER JOIN from SQL
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/443
---
## Context

Step 7d (`sql-left-outer-join`) brought `LEFT [OUTER] JOIN … ON` with the operator `LeftOuterJ`, outer edges
(`JoinEdge.left_outer`) and nullable relations, and refused `RIGHT JOIN` and `FULL JOIN`. TPC-H needs neither, but
students meet them next to LEFT JOIN. In the right-deep simple plan the relations joined so far probe and the new
relation builds; `LeftOuterJ` keeps the probe side.

DuckDB 1.1.3 (checked on the shop rows): `SELECT *` over `n RIGHT JOIN c` gives the columns of `n` first, as written.
In `a RIGHT JOIN r ON a.x = r.x AND a.v …` the conjunct over `a` filters `a` before the join; one over `r` only keeps
the `r` rows it does not hold, without a match. In `a FULL JOIN r ON a.x = r.x AND r.v > 2` the `r` rows with
`v <= 2` appear unmatched (with NULL for `a`), so a conjunct over one side is no filter of either side. WHERE over the
kept table `r` of a RIGHT JOIN is the same as a filter of `r` before the join. `a LEFT JOIN b … RIGHT JOIN c …` is
`(a ⟕ b) ⟖ c`: the side padded with NULL is the result of two tables.

## Decision

- **RIGHT JOIN is a LEFT JOIN with the tables swapped, in the graph.** `a RIGHT JOIN r ON a.x = r.y` becomes the outer
  edge `r - a (left outer)` with the pair `(r.y, a.x)`; `a` is the nullable relation, a conjunct of ON over `a` only
  its filter. The outputs, also `SELECT *`, are translated from the SQL as before, so the column order stays DuckDB's.
  `JoinEdge.left` came before `right` in the nodes for every edge; a `left_outer` edge may now go from a later to an
  earlier node, as its direction means kept → nullable.
- **FULL JOIN is a new flag `JoinEdge.full_outer`**; both ends are nullable. `JoinEdge.is_outer` and
  `JoinEdge.nullable_ends` say which edges are outer and which ends they pad; `QueryGraph.nullable_relations`, the
  translator and the plan use them. `str()` writes `a - r (full outer): …`.
- **Operator `FullOuterJ`**, a subclass of `LeftOuterJ` with `left_attributes`: it pushes what `LeftOuterJ` pushes, then
  every right tuple that matched no left tuple, merged with `None` for every left attribute. As all right tuples of one
  key match together (no residual), a copy of the hash table loses a key at its first probe, and what remains is
  unmatched; a right tuple with `None` in a key matches nothing and is kept apart for the end. Interpreted and compiled
  (the parent's code is emitted twice: in the probe loop and in the final loop). No vectorized variant: no SQL plan
  runs vectorized.
- **Plan.** The plan starts with the first node that is no right end of an outer edge (for `a RIGHT JOIN r`: `r`;
  otherwise the first node, as before). A node whose edge is full outer is joined by `FullOuterJ(plan so far, its
  filtered scan)`, and only if the plan so far is exactly the left end of that edge, as `(x ⋈ a) ⟗ r` differs from
  `x ⋈ (a ⟗ r)`; otherwise a `ValueError`.
- **Translation.** `_check_join` accepts `RIGHT|FULL [OUTER] JOIN … ON`; `_outer_joins` (formerly `_left_joins`) sorts
  the conjuncts of every outer join by its side (see the table). A RIGHT or FULL JOIN must follow the first table of
  its FROM item (SEMI and ANTI JOINs of that table may stand between). The nullable tables of the item are those
  padded by its joins; WHERE, IN and EXISTS over them are refused as for LEFT JOIN. An explicit SEMI or ANTI JOIN of
  the left table of a RIGHT or FULL JOIN reduces it before the outer join, so a semi or anti edge may start at a
  nullable relation.

  | join | nullable | conjunct over one side | edge |
  |---|---|---|---|
  | `a LEFT JOIN r` | `r` | over `r`: filter of `r`; over `a`: refused | `a - r (left outer)` |
  | `a RIGHT JOIN r` | `a` | over `a`: filter of `a`; over `r`: refused | `r - a (left outer)` |
  | `a FULL JOIN r` | `a`, `r` | refused | `a - r (full outer)` |

- **Refused (`UnsupportedSQLError`), DuckDB accepts:** a RIGHT or FULL JOIN after another join of its FROM item; the
  one-sided conjuncts of the table; an ON without an equality of a column of each side; WHERE, IN and EXISTS over a
  nullable table; NOT over a value that may be NULL (as for LEFT JOIN); NATURAL and USING (as before). A FULL JOIN in
  a later FROM item cannot be connected (no edge may read its tables) and stays a cross product (`ValueError` of the
  plan).
- **Tests.** Shop queries with RIGHT and FULL JOIN (unmatched rows on either side, ON filters, WHERE over the kept
  table, comma tables, LEFT JOIN after RIGHT and FULL, keys of two columns, a derived table with NULL keys,
  aggregates, groups and ORDER BY over NULL, SEMI and ANTI JOIN before, IN and EXISTS over the kept table, `SELECT *`)
  against DuckDB in both modes; plan dumps; graphs and refusals of the translator; the graph's checks of the edges;
  `FullOuterJ` on its own, interpreted and compiled.

## Consequences

**Positive:** all three outer joins run with DuckDB's rows and column order; RIGHT JOIN reuses the LEFT JOIN's edge,
operator and plan, and composes with the inner joins of other FROM items.
**Negative:** an outer edge's ends are no longer in node order; `FullOuterJ` emits its parent's code twice; a FULL JOIN
can only be the first join of the query's plan.

## Out of scope & deferred

- RIGHT and FULL JOIN after another join of the FROM item (a nullable side of several tables needs nested plans or
  outer-join reordering rules).
- One-sided ON conjuncts of FULL JOIN and over the kept table of RIGHT JOIN (they need a residual in the join).
- USING and NATURAL; WHERE over nullable relations, `IS NULL`, `COALESCE`.
- A vectorized `FullOuterJ`; the Rust port; outer edges in the DP enumerators of step 6.

## Alternatives rejected

- **RIGHT JOIN by a hash join that keeps the build side:** the plan so far would have to be exactly the left table, so
  `FROM x, a RIGHT JOIN r ON … WHERE x.y = r.y` could not be planned once `x` is joined first; the swapped LEFT JOIN
  probes with the kept side, needs no final pass and gives `(x ⋈ r) ⟕ a`.
- **A third flag `right_outer`:** a third kind of outer edge for what is a LEFT JOIN read the other way.
- **Reordering the nodes so that `r` comes before `a`:** nodes keep the order of FROM everywhere else (relation ids,
  the order of column pairs), and the graph would no longer show the query as written.
- **A matched flag per build tuple:** without residuals all tuples of a key match together; a copy of the hash table
  keyed by the unmatched keys suffices.
- **One outer-join operator with flags:** `LeftOuterJ`, its tests and its dumps stay as they are; `FullOuterJ` adds the
  final pass.

<!-- notes below: skill never overwrites past this marker -->

### Design review by agy (2026-12-20)

- `RIGHT SEMI JOIN` and the like stay a `ValueError`: the grammar check before accepts a side only with OUTER or no
  kind.
- The plan starts with the first node without outer partners and refuses a graph where every node has some; it
  checks a full outer edge before the nullable relations, as both ends of it are nullable; `_outer_partners` reads
  the left end of every outer edge into a node, so `a` of `a FULL JOIN r` starts and `r` waits.
- `FullOuterJ` merges a padded right tuple as `left padding | tuple` and checks `left_attributes` as `LeftOuterJ`
  checks `right_attributes`; `run_compiled_plan` copies it by its exact class.
- The ON condition's tables are checked (`ValueError`) before the refusal of a RIGHT or FULL JOIN after another join.
- IN over a nullable table is found per FROM item: the right table of LEFT, the tables before RIGHT, both of FULL.

### Review notes (round 1)

- **A semi or anti edge into a nullable relation is refused** by the graph (`/code-review`): it would make the
  relation a joined relation, which the plan leaves out of the outer joins. A semi or anti edge out of one stays
  allowed.
- The graph checks both ends of a `left_outer` edge that goes from a later node; the plan names the left end of the
  full outer edge in its error; the docstrings say "the first relation that is no right end of an outer edge" instead
  of "that no outer join pads", as the left table of a FULL JOIN is padded but starts the plan (agy).
- More tests (agy): equal keys with `None` on both sides of `FullOuterJ`; a FULL JOIN inside a derived table and NOT
  over its columns; a derived table with NULL keys as build side; an empty build side under aggregates; two RIGHT
  JOINs in two FROM items; SEMI JOIN after FULL JOIN, WHERE over the left table of FULL, NOT EXISTS over the nullable
  table of RIGHT, `FULL JOIN … ON TRUE`, `ASOF RIGHT JOIN`; graph checks for join predicates over a full outer edge.
