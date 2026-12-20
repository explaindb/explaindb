# sql-semi-anti-join — SEMI JOIN and ANTI JOIN from SQL
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/433
---
## Context

Step 7e-0 of the optimizer roadmap. TPC-H's `IN`, `EXISTS`, `NOT IN` and `NOT EXISTS` (Q4, Q16, Q18, Q20–Q22) become
semi and anti joins once they are unnested (steps 7e, 7f). The user decided to start with DuckDB's explicit syntax
`FROM a SEMI JOIN b ON …` and `FROM a ANTI JOIN b ON …`, so the query graph, the operators and the plan learn semi and
anti joins before any subquery is unnested. The operator `SemiJ` exists, but only with a key of one column and only
interpreted; there is no anti-join operator. The translator refuses every explicit JOIN.

DuckDB 1.1.3 (checked): only the columns of the left side are visible above a SEMI or ANTI JOIN (`SELECT *` gives
them, `b.z` in SELECT, WHERE or ORDER BY is a Binder Error, an unqualified name that only the left side has is not
ambiguous); the ON sees both sides; a comma binds looser than a join, so the left side is the table before the join
in its FROM item, and an ON that reads another FROM item fails ("Non-inner join on correlated columns"). A conjunct of
ON that reads only the joined table filters it; one that reads only the left table is a filter for SEMI but not for
ANTI (`a ANTI JOIN b ON a.x = b.y AND a.v > 15` keeps every row with `v <= 15`). A NULL key never matches: SEMI drops
the row, ANTI keeps it.

## Decision

- **Query graph.** `JoinEdge` gets `kind`, one of `"inner"` (the default), `"semi"` and `"anti"`. For a semi or anti
  edge, `left` is the relation whose rows are kept and `right` the **joined relation**, whose columns are not visible
  above the join; the column pairs are the hash key. `of_query` checks that a joined relation is the right end of
  exactly one edge, that no other edge, no join predicate, output, group key or HAVING conjunct reads it. Its filters
  are the conjuncts of ON that read only it. Semi and anti edges count as joins in `adjacency_matrix`. `str()` shows
  them as `a ⋉ b: …` and `a ▷ b: …`; `semi_joins_of(name)` lists the semi and anti edges of a relation.
- **SQL.** Every FROM item is `table [SEMI|ANTI JOIN table ON condition]*`, as an inner JOIN stays refused; so the left
  side of every semi or anti join is one base table. The ON is translated like WHERE (TRUE dropped, BETWEEN, IN lists,
  OR factoring, repetitions) and its conjuncts sorted: one that reads only the joined table → its filter; an equality
  of a column of each side → a column pair of the edge; anything else → `UnsupportedSQLError`. An ON without such an
  equality is an `UnsupportedSQLError`, as it gives no hash key.
- **Scoping.** The semi and anti joins are taken out of the SELECT before sqlglot's `qualify`, so the query sees only
  the visible tables; each ON is qualified on its own as `SELECT 1 FROM outer, joined WHERE on`, all before any is
  translated.
- **Refusals.** `ValueError` for what DuckDB rejects: a column of a joined table outside its ON, an ambiguous or
  unknown column in ON, an aggregate in ON, `LEFT`/`RIGHT SEMI JOIN`, a SEMI JOIN without ON, `NATURAL … ON`, and an
  alias repeated among visible tables or by a joined table of its own left side. `UnsupportedSQLError` for what DuckDB
  accepts: `USING`, `NATURAL`, `ASOF`, an ON conjunct that reads only the left table or both sides without being an
  equality of columns, an ON without an equality, any other alias repeated with a joined table, and every other
  explicit JOIN, as before.
- **Operators.** `SemiJ` takes keys of one or more columns like `SHJ` (attributes `left_attrs`, `right_attrs`), keeps
  its build keys in a set, and compiles. The new `AntiJ` pushes the left tuples without a match. Both share a private
  base class; the left child is the probe side, whose tuples are pushed once and unchanged. No vectorized variant, as
  `SemiJ` has none.
- **Plan.** `simple_plan` puts each semi or anti join directly above the filtered scan of its left relation, with the
  filtered scan of the joined relation as build side, before that relation enters the hash joins. As the ON reads
  only these two relations, filters and inner joins commute with the semi or anti join. Joined relations do not take
  part in the join order. `run_compiled_plan` (tests) compiles `SemiJ` and `AntiJ`.
- **NULL.** The catalog has no nullable columns, so SQL never meets a NULL key; the operators let `None` match `None`,
  as `SHJ` does.

## Consequences

**Positive:** semi and anti joins exist from SQL to the generated code, checked against DuckDB in both modes; IN and
EXISTS can reuse the edge kind, the operators and the plan.
**Negative:** a joined relation is a node that outputs may not read, a rule `of_query` has to check; the enumerators
of step 6 must not reorder across semi and anti edges; more refusals for valid DuckDB SQL.

## Out of scope & deferred

- IN, NOT IN, EXISTS and NOT EXISTS (steps 7e, 7f).
- Residual predicates in ON (needed by Q21), ON conjuncts over the left table only, USING and NATURAL.
- SQL's NULL semantics of semi and anti keys, once columns can be nullable.
- Vectorized semi and anti joins; the Rust port.
- Join reordering around semi and anti edges (step 6).

## Alternatives rejected

- A separate list of semi joins next to the edges: two collections for one concept; HyPer and Neumann model semi and
  anti joins as edges with a kind, which the enumerators of step 6 read anyway.
- Semi and anti edges outside `adjacency_matrix`: `is_connected` would call `a SEMI JOIN b` disconnected.
- The semi or anti join above all inner joins: correct, but probes with the large joined result.
- An ON conjunct over the left table as a filter for SEMI only: one rule for both kinds is easier to teach; deferred.
- `AntiJ` as a flag of `SemiJ`: the dump and the plan read clearer with one class per operator.

<!-- notes below: skill never overwrites past this marker -->
