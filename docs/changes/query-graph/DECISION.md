# query-graph — Query graph with qualified columns
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/393
---
## Context

Step 4 of the optimizer roadmap translates SQL into a query graph (MR `sql-query-graph`), which later steps turn
into executable plans (step 5), feed to the existing enumerators DPsize, DPsub and DPccp (step 6) and extend by
unnesting subqueries after Neumann and Kemper (step 7). The existing bitset `JoinGraph` knows only numbered
relations: no names, no predicates, no columns. `expressions.Column` holds only a column name, and the hash join
merges rows with `tup | tup2`, so in a self-join (`nation n1, nation n2`, TPC-H Q7, Q8, Q21) one `n_name` silently
overwrites the other. funqdb keeps named nodes with their own filters and predicates over several relations with the
set of relations they read; we adopt that, without its reference edges and lambdas. This MR adds the graph model
alone, built by hand and without SQL, so it can be reviewed without the new dependency of the translator.

## Decision

- **One node per occurrence of a relation, with a name unique in the whole query.** A node has its unique `name`,
  the `sql_alias` as written (for display), its `TableSchema` and its filters (the conjuncts over this relation
  only). `unique_names(aliases)` gives each alias its name: the alias itself if it occurs once in the query, else
  `alias_1`, `alias_2`, … skipping names already taken. In step 4 a query has one SELECT block, so names equal
  aliases; step 7 relies on the rule, because Q2, Q17, Q20 and Q21 reuse tables inside subqueries and after
  unnesting all of them live in one graph. Names pass `check_name`, so they contain no dot.
- **`QualifiedColumn(relation, column)`**, a subclass of `expressions.Column` whose name is `relation.column`. It
  uses the unique name, not the SQL alias; the same text becomes the key of the column in the rows of step 5. A graph
  holds only qualified columns: a plain `Column` in a filter, edge, join predicate or output is refused.
- **Edges between exactly two relations:** a `JoinEdge` holds all equalities `a.x = b.y` of one pair, so a key over
  two columns (Q9) is one edge with two column pairs in query order; a `JoinPredicate` holds any other predicate
  between exactly two relations (a non-equality, an OR as in Q7). A predicate over three or more relations is refused:
  it would need a hypergraph enumerator such as DPhyp, and TPC-H has none.
- **`QueryGraph`** holds nodes, edges, join predicates and output columns, checks itself when built (unique names,
  existing relations and columns, a filter reads exactly its node, a join predicate exactly its two nodes, at most one
  edge per pair, unique output names), maps node `i` to relation id `i` of the bitset `JoinGraph` (`join_graph()`,
  `relation_id`, `name_of`; edges and join predicates both connect), reports `is_connected()` and has a fixed text
  form for tests and the tutorial. A disconnected graph is allowed; step 6 decides what to do with it.
- Tests use a small hand-written schema, without DuckDB; the tutorial page "Join Graphs & Problems" gets a section on
  the query graph and its mapping onto the bitset graph.

## Consequences

**Positive:** self-joins and, later, unnested subqueries cannot mix up columns; the enumerators get their input
unchanged; the graph is useful and testable without SQL.
**Negative:** a small renaming rule that step 4 does not yet need; column names in rows and in the text form get
longer (`n1.n_name`).

## Out of scope & deferred

- SQL and sqlglot (MR `sql-query-graph`).
- Step 5: rows keyed `name.column` through a `TableScan` option; a hash join on a composite key for Q9; a
  `JoinPredicate` without an edge runs as a nested-loop join or a filter above a join.
- Step 6: estimates from the schemas' keys and wiring the enumerators.
- Predicates over three or more relations (DPhyp); implied equalities; a Graphviz picture of the graph.

## Alternatives rejected

- Nodes named by SQL alias only: breaks once subqueries are unnested into one graph.
- Unqualified columns relying on TPC-H's column prefixes: breaks on self-joins.
- `Column("a.x")` without a subclass: the relation would have to be parsed back out of a string.
- Extending the bitset `JoinGraph` with names and predicates: it stays the topology model of the enumerators.
- One edge per equality: loses composite keys.
- Refusing disconnected graphs: valid SQL, and Q11 needs a cross product.
- One MR for graph and translator: two concerns.

<!-- notes below: skill never overwrites past this marker -->

### Notes from the design review by agy (2026-12-18)

- `QualifiedColumn("a", "x")` and `Column("a.x")` compare unequal (exact class, as `Predicate.__eq__` does), so a
  bug that produces a plain column cannot hide behind equality; the graph walks `Expression.children()`, not
  `columns()`, which returns only names.
- Names come from an incremental allocator (`RelationNames.fresh(alias)`): the first occurrence keeps the alias if it
  is free, later ones get `alias_1`, `alias_2`, … skipping taken names; every name passes `check_name`. Step 7 needs
  fresh names after parsing (relations created by unnesting, e.g. the domain `D`), which a one-shot list helper
  cannot give.
- More checks when a graph is built: at least one node and one output; a `JoinEdge` has at least one column pair,
  every pair is (column of `left`, column of `right`) and no pair repeats; a `JoinPredicate` also has `left` before
  `right` in node order; output names pass `check_name`.
- `join_graph()` adds each pair of relations once, also when an edge and a join predicate connect the same pair
  (Q19). `edges_between(left_set, right_set)` and `predicates_between(left_set, right_set)` give all edges and join
  predicates that cross a cut of two relation sets; a cyclic query such as Q5 has several (steps 5 and 6).
- Consequences for later steps: filters read qualified columns, so step 5 evaluates them above a `TableScan` on the
  renamed rows (or translates them back to plain column names before pushing them into the store); step 7 unnests on
  an algebraic representation before the query graph is built, and semi, anti and outer joins are not plain edges of
  this graph (they need separate blocks or rules for which reorderings are allowed); derived and aggregated
  relations will need a node kind without a catalog schema.
- The allocator above replaces the one-shot `unique_names(aliases)` of the decision: the first relation with an alias
  keeps it even if the alias occurs again later.

### One query graph instead of two classes (2026-12-19)

MR: https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/398

- On 2026-12-19 the user lifted the separation of "Alternatives rejected" ("Extending the bitset `JoinGraph` with
  names and predicates …"): a join graph and a query graph are one concept, and two classes for it duplicate code
  and words.
- The two classes are now one, `QueryGraph` in `query_graph.py`; `join_graph.py`, `JoinGraph` and `join_graph()`
  are gone. `QueryGraph(n)` with `add_join` builds a graph of numbered relations (factories, notebooks, tests of the
  enumerators); `QueryGraph.of_query(nodes, edges, join_predicates, outputs)` builds the graph of a query with the
  checks above and one join per connected pair. The enumerators read both alike.
- A `QueryGraph` is a plain class and compares by identity, also the graph of a query (no frozen dataclass any
  more); no code and no test relied on comparing two graphs by value. Its parts are read-only properties, so the
  joins always match the edges and join predicates; a rewrite builds a new graph.
