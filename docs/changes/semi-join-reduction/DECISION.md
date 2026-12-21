# semi-join-reduction — Semi-join reduction of acyclic queries by Bloom filters of the hash joins
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/452
---
## Context

The two steps before this one built the pieces: `QueryGraph.join_tree` says whether a query is acyclic and gives its
join tree (query-graph-join-tree), and a hash join `SHJ` can fill a Bloom filter over the keys of its hash table that
an `InJoinFilter` in a `Filter` checks on its probe side (bloom-filter-hash-join). This step puts them into the simple
plan: Yannakakis' bottom-up semi-join pass, with Bloom filters instead of exact semi-joins, at no extra scan.

## Decision

- **A switch, off by default** (user decision 2026-12-20): `simple_plan(graph, store, TA_id, *,
  semi_join_reduction=False)`; `run_simple_plan` and the compiled test helper `query_rows_compiled` take the same
  keyword and pass it on to scalar subqueries, derived tables and the joined relations of semi and anti edges, whose
  plans are reduced on their own. Whether it becomes the default is decided after measuring.
- **Only acyclic queries** (user decision): the join tree is rooted at the first relation of the plan (the first
  relation of FROM that waits for no other); a cyclic query keeps its plan. Join predicates do not count for
  acyclicity.
- **The join order is top-down in the tree.** The order of the simple plan always joins a relation with an edge to
  those joined so far; in a tree that is exactly the edge to its parent, so the parent is joined earlier and lies in
  the probe side of the child's hash join, whose hash table is complete before the parent is scanned. The order does
  not change; it is now computed first (`_join_order`), as the checks of a parent must be known when its scan is
  built.
- **Placement** (`_join_filters`), visiting the relations bottom-up: the hash join of a relation `x` fills a
  `BloomJoinFilter`, and its parent `p` checks its columns of the edge (the probe key of that join) in a `Filter`
  directly above its own filters and below its `SemiJ`/`AntiJ`, so fewer rows probe those. As `x`'s hash table was
  already reduced by `x`'s children, the reduction travels to the root.
- **Only useful filters**, as a check in Python (about 1 µs) costs more than a dict lookup:
  - only from a *reduced* `x`: a derived table, or a relation with filters, semi or anti joins, or a check of its own;
  - not from the first join to the root, unless the root has semi or anti joins: that join's lookup follows the
    check directly and drops the same rows.
- **Never across outer joins:** no filter from or to a nullable relation; a check may stand on the preserved side of
  a `LeftOuterJ`, which treats each of its rows on its own. No filters at all in a query with a FULL JOIN. Semi edges
  need none (`SemiJ` is the exact semi-join at the same place), anti edges get none (a "maybe present" must not drop
  a row that NOT EXISTS keeps).
- **Correctness:** a row of `p` without a partner in `x` is never in the result of the inner join `p ⋈ x`; every
  operator between the check and the join treats rows one by one and keeps `p`'s key columns (filters, semi and anti
  joins of `p`, hash joins that merge rows with unique qualified column names, a `LeftOuterJ` with `p` on its
  preserved side, join predicates). A Bloom filter passes every key of the hash table. So the result is the same;
  rows even come in the same order, as a filter keeps the order of the rows it passes.
- **Guarantee, with exact filters:** after the bottom-up pass every root row that probes yields at least one row of
  the equi-join of the tree, and no intermediate result is larger than that join; with Bloom filters up to false
  positives. It holds only where every filter is present: not across nullable relations and not where a skip rule
  leaves one out.
- **Benchmark:** `system/benchmarks/tpch.py` gets the modes `interpreted+bloom` and `compiled+bloom` and an option
  `--modes` that chooses the modes of ExplainDB to time (DuckDB always runs). Without it only `interpreted` and
  `compiled` run, so a default run takes as long as before this step; the table shows a column for each mode that
  was timed.
- **Tests:** `TpchSimplePlanTest` compares DuckDB's rows with the plans with the reduction switched on for the full
  queries only (in both modes); the parameter variants run with the switch off, as every merge request pays the
  time of the class: with the switched-on variants it took 6:24 minutes, without them 4:16 (one run each, CI=1).
  `assertSameRowsAsDuckDBInBothModes` takes the settings to run as `semi_join_reductions` (default: off and on).

Placement on TPC-H (`TpchTest.FULL_QUERIES`): Q3 (lineitem → orders), Q8 (region → n1 → customer → orders →
lineitem), Q10 (lineitem → orders), Q11 and its subquery (nation → supplier), Q16 (part → partsupp, as partsupp
has an anti join), Q21 (orders → l1, nation → supplier). None in Q5 (cyclic), and none in Q7 and Q9, where the selective
relation is the root or the first join; the other queries read one table or have no reduced relation.

## Consequences

**Positive:** fewer rows flow into hash tables and through the probe pipelines where a reduced relation sits deep in
the tree, e.g. Q3's orders hash table; both modes; plans unchanged with the switch off.
**Negative:** a Bloom check in Python costs more than it saves where few rows are dropped; `BitListBitSequence` takes
80 bytes per key. The reduction flows only towards the fixed root, so a selective root (Q9's part) cannot shrink the
hash tables built before it.

## Out of scope & deferred

- Turning it on by default (after the measurements), choosing the root (e.g. the largest relation).
- The top-down pass of Yannakakis and full predicate transfer; exact filters; cyclic queries.
- Filters into the nullable side of an outer join (`a ⟕ b = a ⟕ (b ⋉ a)`, but `b` is built before `a` is scanned).
- Vectorized and numpy modes; the Rust port.
- **The switched-on parameter variants belong to the TPC-H nightly** (`NightlyTpchTest`, MR !436, which merges after
  this step): it calls `assertSameRowsAsDuckDBInBothModes` without `semi_join_reductions`, so once both are on main
  it checks the variants with the reduction off and on. When merging the nightly, keep that parameter and its
  default `(False, True)`; the nightly's run time grows accordingly.

## Alternatives rejected

- A filter on every tree edge: an unreduced child, e.g. a whole table at the end of a foreign key, passes nearly
  every row, at about 1 µs a check.
- Deciding the filters inside the join loop: the scan of a parent is built before its children are joined, so the
  order is computed first.
- Changing the join order to follow a separately computed tree: the simple plan's order already is top-down.

<!-- notes below: skill never overwrites past this marker -->
