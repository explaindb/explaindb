# 071 — Rust port: B+-tree index
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/404 (part 1; parts 2 and 3 follow as their own MRs)
---
## Context

The Python class `BPlusTree` (`system/indexes/btree.py`) is the B+-tree of the lectures: a wrapper that holds the
capacities and the root, with the node classes `Inner`, `Leaf` (linked to its neighbours for range scans) and
`CountingLeaf` (counts puts, for the notebook), inserts that split nodes, point and range queries, a check of the five
invariants of lecture 06a with `assert`s, and a drawing with graphviz. It implements the interface `AbstractBTree` of
`system/interfaces/indexing/Index.py`, whose `PutInfo` it extends with `NoSplit` and `SplitHappens`. Its tests are
`test_btree_invariants.py` (also broken trees built by hand), `test_btree_counting_leaves.py` and the class
`BPlusTreeTest` of `test_indexing.py`; the tests in `system/tests/repo/` check the notebook and the visualization page
against it. The user decided to port new parts step by step; this part follows the indexed store (070). Python must not
change; no new crate, no Cargo change and no new allowed line of the check of the generated code. The user's decision
that `Leaf.put` and `Inner.put` insert first and then split, with a temporary overflow, stays.

## Decision

Port the tree to `src/indexes/btree.rs`. A node is shared as Python's objects are: the enum `Node` (Python:
`AbstractNode` and its subclasses) holds an `Rc<RefCell<..>>` of an `Inner`, a `Leaf` or a `CountingLeaf`; cloning a
`Node` gives a second reference to the same node. The parents own their children; the links of the leaf chain are
`Weak` and own nothing, so a tree has no cycle of owners and is freed when dropped. The links point to leaves only, so
Python's assertion "the neighbour is not a leaf" cannot fail and is dropped. A link whose leaf is freed counts as
broken: the check reports it (Inv5), a range scan ends there and the drawing has no edge. Identity (`is`, `id()`)
becomes a comparison of pointers. Node ids come from a global counter, as Python's class variable `_ids`.

The structs keep Python's methods and the order of their steps, including insert-then-split; `Node` carries the
contract and dispatches. Keys implement `Ord + Clone` (Python: the protocol `_OrderedKey`; the pivot of a leaf split
stays in the right leaf and moves up). `PutInfo` becomes an enum with `NoSplit` and `SplitHappens`. `get` returns a
copy of the value or `StoreError::IndexKeyNotFound`, `get_all_in_range` a `Vec` of copies, as a reference cannot leave
a `RefCell`. `split` moves the entries into the two new nodes and leaves the old one empty. The operations that a
counting leaf does not support panic with a message (Python: `NotImplementedError`), as does the check of a tree with
counting leaves. `convert_to_counting_leaf_tree` returns the new error variant `RootNotInner` for a root that is no
inner node (Python: `ValueError`). `show` prints the DOT text that Python draws with graphviz. `delete` and `flush`,
which Python raises `NotImplementedError` for in every case, are not ported: without a trait for the interface, a call
does not compile. Every difference is listed in the README.

Tests: the three Python test files are translated with their names and checked messages; random keys come from the
seeded generator of `test_indexing.rs`, which the tests of the invariants share. Rust-only tests in
`tests/indexes/btree.rs` pin the insert-then-split order (an insert into the low half of a full leaf, expected shapes
computed with Python), the new error and the error of `get`, and then cover the drawing, `Display`, `String` keys,
empty ranges, `bulkload`, the panics of the constructors, a split inside the chain of leaves and the messages of the
leaf-level check.

The port comes in two merge requests on stacked branches, as the whole change is above 2 500 lines: (1) the tree, the
error variant, the three translated test files and the Rust-only tests of the insert order and of the two errors; (2)
the other Rust-only tests.

## Consequences

**Positive:** The Rust port has the B+-tree with the same splits, queries and invariant checks as Python's, including
the broken trees of the tests; students can compare node classes and methods side by side. Each merge request tests
its own code.

**Negative:** `Rc<RefCell<..>>` adds `borrow()` and `borrow_mut()` to most lines, and reads return copies, so values
must be `Clone`. A leaf that only a link refers to is freed, so tests keep hand-built trees in variables. A test that
points a child back up to the root makes a cycle that is never freed (test only). Node ids differ between runs of the
tests, which run in parallel. Merging after 070's open parts needs a rebase of the README, `test_indexing.rs` and the
manifest.

## Out of scope & deferred

- A common trait for Python's interface `Index` / `AbstractBTree`, implemented by `DictionaryIndex` and `BPlusTree`.
- Deletes and merges of nodes (Python has none).
- The checks of the notebook and of the visualization page (`system/tests/repo/`): Python and HTML only.
- The radix trie, the adaptive radix tree and the other indexes of `system/indexes/`.

## Alternatives rejected

- An arena of nodes with ids: no copies and no leaks, but the node methods become functions over the arena and tests
  build nodes inside a tree, far from Python's classes; a split leaves dead slots.
- Children in `Box` with raw pointers as leaf links: needs code the crate forbids.
- Strong `Rc` links in both directions, or a strong `next`: every tree with two leaves, or a backward link, becomes a
  cycle that is never freed.
- A trait object per node kind: `isinstance` needs downcasts; an enum lists the kinds (as `Version` does).
- Links of type `Node`: keeps the "not a leaf" assertion reachable, but allows links to inner nodes.
- `Result` for the counting-leaf operations: `is_full`, `split` and the check would return `Result` for a node kind
  the tree builds only on request.
- `split` copying the entries: a copy of every value per split, and `V: Clone` for `put`.
- A generic error variant for `delete` and `flush`: methods that only fail.
- A panic in `convert_to_counting_leaf_tree`: the README maps `raise` to `Err` and `assert` to panics.
- One merge request: above 2 500 lines.

<!-- notes below: skill never overwrites past this marker -->

**Note 2026-12-19:** the first merge request alone came to about 2 870 changed lines, so the port comes in three merge
requests on stacked branches: (1) the tree, the error variant, the tests of `test_indexing.py` and the Rust-only tests
of the insert order and of the two errors; (2) the tests of `test_btree_invariants.py` and
`test_btree_counting_leaves.py`; (3) the other Rust-only tests.
So the first merge request tests only part of its code: `put`, `get`, `get_all_in_range`, the check of valid trees,
the panics of a counting leaf and the two errors. The check of broken trees, the conversion to counting leaves, `dot`,
`Display` and `bulkload` get their tests in the second and third merge request.
