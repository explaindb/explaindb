# query-graph-join-tree — The join tree of an acyclic query graph
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/447
---
## Context

The next optimizer steps reduce the relations of a query by semi-joins before they are joined, as in Yannakakis'
algorithm, with Bloom filters built by the hash joins. That reduction is exact only for **acyclic** queries: their
relations can be arranged as a tree whose edges are exactly their equality joins (every parent - child pair is joined
by an equality and every equality joins a parent and its child), and each relation is reduced by its children
before it is joined with its parent. Today the query graph cannot say whether a query is acyclic, nor give the tree.
This step adds only that test and the tree; plans stay as they are.

## Decision

- **`QueryGraph.join_tree(root) -> JoinTree | None`.** `JoinTree` is a frozen dataclass with the `root` and a
  read-only `parent` mapping: the parent of every relation but the root. `None` if the graph is cyclic or its
  relations are not connected by equality edges.
- **Which relations and edges count.** The relations are the nodes except the joined relations (right ends of semi
  and anti edges). The edges are the edges of kind `"inner"`, outer edges (`left_outer`, `full_outer`) included, as
  they belong to the structure of the joins. A reduction must not cross an outer edge where it would drop rows of a
  preserved side (a row of `a` in `a LEFT JOIN b` stays without a partner in `b`); the reduction step checks the
  edge of each parent - child pair, as planned. Semi and anti edges are left out: their joined relation is read only by
  its edge, hangs off as a leaf and can never close a cycle. Join predicates (non-equalities such as Q7's `OR`
  between `n1` and `n2`) are left out too (user decision 2026-12-20): they are checked above the joins and do not
  decide which rows a semi-join may drop.
- **GYO reduction** (Graham 1979; Yu and Özsoyoğlu 1979) on the binary graph: repeatedly remove an *ear*, a
  relation with at most one remaining neighbour, its *witness*. With edges between two relations an ear is a leaf.
  The root is never removed, so the witness of every ear is its parent, and the graph is a tree iff only the root
  remains. An ear without any neighbour while other relations remain means the graph is not connected.
- **The root is a parameter.** The later plan step passes the first relation of FROM (user decision 2026-12-20).
  An unknown root, a joined relation as root and a graph of numbered relations are refused with `ValueError`.
- **Stricter than α-acyclicity.** α-acyclicity is defined on the hypergraph whose vertices are the (classes of
  equal) columns and whose edges are the relations. `a.x = b.x AND b.x = c.x AND a.x = c.x` is α-acyclic, as the
  three relations share the one column `x`, but three edges between three relations here, so a cycle. Such a query
  keeps today's plan.

All TPC-H queries that are translated (`TpchTest.FULL_QUERIES`) have a join tree, also in every derived table and
scalar subquery, except Q5, where `customer - supplier` (same nation) closes the cycle customer, orders, lineitem,
supplier.

## Consequences

**Positive:** a small, tested building block for the semi-join reduction; the tutorial explains acyclic queries and
the GYO reduction on the graph students already know.
**Negative:** a method that no plan uses yet, until the reduction step.

## Out of scope & deferred

- Bloom filters built by the hash join and the semi-join reduction in the simple plan (next steps).
- Choosing the root, e.g. the largest relation.
- α-acyclicity over column equivalence classes (implied equalities), hypertree decompositions for cyclic queries.
- The Rust port.

## Alternatives rejected

- Counting edges (a connected graph with n − 1 edges is a tree): gives the same answer, but neither the tree nor the
  reduction that generalises to hypergraphs.
- A hypergraph GYO over column equivalence classes: more general, but the plans join along the written column pairs;
  a tree that needs implied equalities would need new join keys too.
- Counting join predicates as edges: Q7 would be cyclic, without any reason in the semi-join reduction.
- A tree on graphs of numbered relations too: the reduction needs the edges with their columns, which only the graph
  of a query has.

<!-- notes below: skill never overwrites past this marker -->
