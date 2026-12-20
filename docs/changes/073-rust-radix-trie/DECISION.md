# 073 — Rust port: radix trie and Christmas tree
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/416 (part 1; part 2 follows as its own MR)
---
## Context

The Python module `system/indexes/radix_trie.py` is a trie of fixed depth: every inner node has the same number of
children, which are built up front, and finds the child of a key with a key mapping (`PrefixDigitMapping`,
`BitSliceMapping`) or, without one, with the sub-regions (descriptors) of its own region; the leaves hold lists of
pairs and are chained from left to right. `system/indexes/christmas_tree.py` derives the Christmas tree from it: a
descriptor trie over a triangle whose inner nodes can be plain, buffered (as in a buffer tree) or buffered with a small
Bloom filter (the "crystal ball"); factories choose the kind. Vectors, descriptors and triangles live in
`system/indexes/utils.py`, which also draws on an `ipycanvas` canvas. The tests are `test_radix_trie.py` (6),
`test_christmas_tree.py` (28) and two tests of `test_indexing.py`. The user decided to port new parts step by step;
this part follows the adaptive radix tree (072). Python must not change; no new crate, no Cargo change and no new
allowed line of the check of the generated code.

## Decision

Port the three modules to `src/indexes/utils.rs`, `radix_trie.rs` and `christmas_tree.rs`, without the drawing.

- **Nodes.** Python's abstract class `RadixTrie.AbstractNode` becomes the trait `AbstractNode<K, V>`, which carries
  the contracts of `get`, `put` and `size` (from `system/interfaces/indexing/Index.py`); a child is a
  `Box<dyn AbstractNode<K, V>>`, as the factories make the kinds of nodes open. A leaf is shared as
  `Rc<RefCell<LeafNode>>`, because its right neighbour links to it; the link is `Weak`, as in the B+-tree, so dropping
  a trie does not walk the chain of leaves recursively. The subclasses become structs that hold their "superclass" as
  a field (`BufferedInnerNode.inner`, `CrystalBallBufferedInnerNode.buffered`, `ChristmasTree.trie`) and call it where
  Python calls `super()`. `isinstance` becomes `as_inner` and `as_leaf` (trait methods) for the radix trie's own kinds
  and `as_buffered` / `as_crystal_ball` (functions of the Christmas tree, through the supertrait `Any`) for the
  Christmas tree's kinds. For a buffered or crystal-ball node they return the embedded part, whose `get`, `put` and
  `size` skip what the outer node adds; Python returns the same object.
- **Mappings, descriptors, factories.** `KeyMapping<K>` and `Descriptor<K>` are traits; their objects are shared
  through `Rc`, as all nodes of a trie use the same mapping and a child the descriptor of its parent, and `is` becomes
  `Rc::ptr_eq`. `map` returns a `Result`, as a mapping may raise; its unused type parameter `Value` and argument
  `descriptor` are dropped. A descriptor has a key type, so a `Triangle` describes points (`Vector`) only. The
  factories are traits with the bodies of Python's base classes in `DefaultInnerNodeFactory` and
  `DefaultLeafFactory`; the configuration strings of the Christmas tree become the enum `NodeConfig`.
- **Behaviour.** `get` returns a `Vec` of copies; `put` takes ownership. The flush of a buffer copies the oldest pair
  before it pushes it, so that a rejected pair stays at the front, as in Python. The Bloom filter hashes keys with
  Rust's `Hash` (Python: `my_hash`, which only `Vector` has), so string keys work there too. The build stays
  level-wise, but nodes are owned values, so the levels are attached to their parents from the bottom up.
- **Errors.** The new variant `NoChildForKey` stands for Python's `ValueError` when no child takes a key (no child
  descriptor contains it, a buffered node has no child of that number, or a mapping cannot map it), with Python's
  messages; a buffer size of 0 returns `InvalidConfiguration`. Assertions and Python's `IndexError` become panics.
  `delete` and `flush`, which only raise `NotImplementedError`, and `bulkload` are not ported, as for the B+-tree.
- **Tests.** The Python tests are translated with their names, except those that only draw, the test of a key that
  the filter cannot hash and the test of `delete`. A test-only node that records its calls stands for the mock
  children, and a test-only descriptor of strings for the triangle of the trees with string keys. Rust-only tests
  cover vectors and triangles, the printed text, the errors and panics, and `BitSliceMapping` in a trie.
- **Parts.** Two stacked merge requests, each with the tests of its own code: (1) vectors, descriptors and the radix
  trie; (2) the Christmas tree. The base is the unmerged second part of 072, so the shared files (README, manifest,
  `lib.rs`, `indexes.rs`, `error.rs`, `tests/indexes/main.rs`) need a rebase once 072, and any other port before this
  one, is merged.

## Consequences

**Positive:** The Rust port has the radix trie and the Christmas tree with the same structure, routing, buffers and
filter as Python's; students can compare the class hierarchy with its Rust form of traits and embedded structs.

**Negative:** The embedded parts make one Python object into nested structs, and `as_inner` / `as_buffered` return a
part on which `get` and `put` skip the buffer or the filter. Values must be `Clone`, and keys and values `'static`.
A tree with string keys cannot take a triangle. The filter slots differ from Python's. A change of the drawing code in
the three Python files marks the Rust files out of date with nothing to port.

## Out of scope & deferred

- Drawing (`Drawable`, every `draw`) and the playgrounds and notebooks of the radix trie and the Christmas tree:
  Python only.
- A common trait for Python's interface `Index` / `KeyValueStore`, implemented by all ported indexes, and `bulkload`
  with it.
- Python issues seen while porting (no Python change here): the build of inner nodes takes the child descriptor at
  position `i` without the check that leaves have, so a trie with a descriptor, more than four children and two or
  more inner node levels raises `IndexError`; `InnerNode.show` raises `IndexError` for more children than descriptors;
  plain inner nodes do not check the child number a mapping returns.

## Alternatives rejected

- One enum of all node kinds: the radix trie would list the Christmas tree's kinds, and the factories could not add
  new ones.
- Methods `as_buffered` / `as_crystal_ball` on the node trait: the radix trie would name the Christmas tree's types.
- A descriptor without key type (`contains` of any value): a check of the type of every key at run time.
- A filter bound that only `Vector` meets (Python's `my_hash`): a Christmas tree with string keys could not use the
  Christmas factory at all, so two tests of buffered nodes with string keys could not be ported.
- Reproducing CPython's hash of a tuple of floats: much arithmetic for filter slots that no test needs.
- A strong link to the left sibling: no cycle, but dropping a trie drops the chain recursively, one stack frame per
  leaf.
- A recursive build: shorter, but Python's level-wise build would not be mirrored.
- `Deref` from the Christmas tree to the radix trie: `Deref` is meant for smart pointers; delegating the few methods is
  clearer.
- Separate error variants for each `ValueError`: the test mappings need an error of their own; one variant with
  Python's message covers all, as `InvalidConfiguration` does.
- One merge request, or all code first and then all tests: above 2 500 lines, or a first part without the tests of
  most of its code.

<!-- notes below: skill never overwrites past this marker -->

## Corrections 2026-12-19 (review)

- `system/tests/indexes/test_utils.py` exists (4 tests of `Vector` and `Triangle`); the list of tests in Context
  misses it. It is translated in `tests/indexes/test_utils.rs`; `test_vector_cannot_be_changed` becomes two
  `compile_fail` doc tests of `Vector`, whose coordinates are now private and read with `x()` and `y()`. To read the
  corners of the sub-triangles, `Triangle::split_into_four_sub_triangles` returns them as triangles. The Rust-only
  tests of vectors and triangles (Decision, Tests) add to these translated tests.
- Decision, Errors: "`bulkload` [is] not ported, as for the B+-tree" is wrong, as the B+-tree has `bulkload`. The radix
  trie has none because Python's comes from the interface `Index`, for which the port has no common trait.
- Out of scope & deferred, Python issues: the three are fixed in Python (merge request of the branch
  `fix/radix-trie-children`), and the port follows. An inner node gets no sub-descriptor at a position past the parts
  of its parent's descriptor, `show_text` writes a descriptor line only where one exists, and `get_radix` returns
  `NoChildForKey` ("Key … names no child: child r of n") for a child number past the last child. Decision, Errors:
  Python's `IndexError` is gone with that, so no such panic is left.
- Consequences, Negative: besides values, the keys of a Christmas tree with buffered nodes must be `Clone`, as the
  flush of a buffer pushes a copy of a pair down; the inner node factory of the Christmas tree asks for `Clone`,
  `Hash` and `Display` keys and `Clone` and `Display` values for every configuration.
- Decision, Nodes: the part that `as_inner` returns skips the buffer and the filter in `get`, `put`, `size` and
  `show_text`; the part that `as_buffered` returns for a crystal-ball node skips the filter in `get`, `put` and
  `show_text`, and its `size` is the node's. `CrystalBallBufferedInnerNode` passes `flush_all_buffers` on to its
  buffered part, as Python inherits it.
- Decision, Errors: the check of the child number is in `get_radix`, for every inner node; `put` of a buffered node
  calls `get_radix` before it buffers or flushes, as Python does.
