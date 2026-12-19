# 072 — Rust port: adaptive radix tree
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/409 (part 1; part 2 follows as its own MR)
---
## Context

The Python module `system/indexes/adaptive_radix_tree.py` is the adaptive radix tree (ART) of 065: keys are byte
strings of one fixed length, inner nodes of four types (Node4, Node16, Node48, Node256) grow with their number of
children, lazy expansion and path compression are always on, an insert reports what it did as a list of events, and
the tree gives its structure, its sizes in the layout of the paper and a printed form. Its tests are
`system/tests/indexes/test_adaptive_radix_tree.py` (55 tests); the playground builds on the module and stays Python
only. The user decided to port new parts step by step; this part follows the indexed store (070), in parallel with
the B+-tree (071). Python must not change; no new crate, no Cargo change and no new allowed line of the check of the
generated code. The decisions of the Python index stay: no switches for the two optimisations, the whole prefix is
stored, no deletes.

## Decision

Port the tree to `src/indexes/adaptive_radix_tree.rs`, generated from the module and from
`system/interfaces/indexing/Index.py`, whose contracts of `size`, `put` and `get` the doc comments carry: as for the
dictionary index and the B+-tree, the port has no trait for Python's interface `Index`.

- **Nodes.** Python's abstract class `InnerNode` becomes the trait `InnerNode<V>`, as interfaces became traits in 070;
  the union `InnerNode | Leaf` becomes the enum `Node<V>` with `Inner(Box<dyn InnerNode<V>>)` and `Leaf(Leaf<V>)`.
  Node48 and Node256 are structs; Node4 and Node16, which Python derives from `_SortedKeysNode` and which differ only
  in their capacity, are one struct `SortedKeysNode<V, CAPACITY>` under two type names. Partial keys are `u8`. The
  values must live as long as the program may need them (`V: 'static`), as the nodes are trait objects.
- **Node types as values.** Where Python uses the classes as values (`NODE_TYPES`, `type(node)`, `CAPACITY`, `BYTES`),
  the enum `NodeType` gives the capacity, the size of the paper and the name; events, statistics and structures hold a
  `NodeType` instead of the name as text.
- **Events and structure.** The subclasses of `InsertEvent` become the variants of an enum with the same fields;
  `InsertInfo` keeps the list (Python's base class `PutInfo` has no fields). The nested tuples of `structure()` become
  the enum `Structure`.
- **Insert in place.** The insert keeps Python's five cases, their order and their events, but it changes the place
  of a node directly instead of returning the node that now stands there: a node owns its children, and Rust cannot
  move the old node into a new one without a stand-in value in its place. So the nodes have `find_child_mut`, the
  case of the empty tree moves to `put`, and the tree needs no `replace_child`, which stays for the nodes' contract.
  `grown` moves the children into the larger node (through `take_children`, which each node type implements) and
  leaves the old node without children; the Node256 cannot grow and panics, as the tree never asks it to.
- **Errors.** A key length of 0 returns `InvalidConfiguration` with Python's message; a key of another length the new
  variant `WrongKeyLength` with Python's message. Keys are `&[u8]`, so Python's `TypeError` for other types cannot
  occur. `get` returns `Option<&V>` instead of an iterator over zero or one value. `put` takes ownership of the value.
  `delete` and `flush`, which only raise `NotImplementedError` in Python, and `bulkload`, inherited from `Index`, are
  not ported, as for the B+-tree. Assertions become panics.
- **Printing.** `show` prints the text that `Display` writes, so the tests compare the text.
- **Tests.** `tests/indexes/test_adaptive_radix_tree.rs` translates 51 of the 55 tests with their names; not ported
  are the test of keys of other types and the test of `delete` and `flush` (the calls do not compile) and the two tests
  that the value is copied (`put` takes ownership). Leaves are compared by key and value where Python checks identity;
  the tests of assertions catch the panic and check its message; refusals check the variant and the message. A copy of
  the seeded generator of `test_indexing.rs` stands for Python's `random.Random`, so the random key sets differ from
  Python's while the properties the tests assert still hold. One Rust-only test checks what Rust's `grown` does
  differently.
- **Shared files.** The edits of `error.rs`, `lib.rs`, `indexes.rs`, `tests/indexes/main.rs`, the README and the
  manifest meet those of 071. The port that merges second rebases, resolves these files by hand and records the
  manifest again with `check_generated.py --update`. Where 071 already rewords a line in a way that fits both, this
  port uses the same words. `lib.rs` re-exports only `AdaptiveRadixTree`, as the names `Node` and `Leaf` exist in both
  index modules.
- **Merge requests.** If the change exceeds about 2 500 lines, it comes in two stacked merge requests, each green on
  its own: the tree with the tests of the node types and of the inserts, then the remaining test classes.

## Consequences

**Positive:** The Rust port has the adaptive radix tree with the same inserts, events, structures and sizes as
Python's; students can compare the node types and the five cases of the insert side by side.

**Negative:** The insert reads differently from Python's in one respect: it changes places instead of returning
nodes, and `grown` empties the old node. Leaves can no longer be checked for identity. The random key sets of the
tests differ from Python's. The `description` in `Cargo.toml` does not name the indexes, as a Cargo change is not
allowed in this port. Merging after 071 needs a rebase of the shared files.

## Out of scope & deferred

- A common trait for Python's interface `Index` / `KeyValueStore`, implemented by all ported indexes, and `bulkload`
  with it.
- Sharing the test generator `SplitMix64` and the helper `panic_message` with `test_indexing.rs`, once 071 has made
  the generator visible there.
- The playground of the tree (model, widgets, notebook) and its tests: Python only.

## Alternatives rejected

- Returning the node from the insert and calling `replace_child`, as Python does: moving a child out of its parent
  needs a stand-in value, e.g. an empty Node4 at every level.
- An enum of node types instead of the trait (flat, or two levels): a `match` in each of about nine methods; the trait
  mirrors the abstract class, and no test needs to find out the concrete type of a node.
- Separate structs for Node4 and Node16: two implementations of the same five methods, or a macro that hides them.
- Constants for capacity and size on the trait: a trait with constants cannot be a trait object.
- Node types as text in events and statistics: the enum lets the compiler check the names.
- `grown` consuming the old node: case 5 of the insert would need a stand-in value to take it out of its place.
- `grown` returning an error for a Node256: every insert would pass on an error that cannot occur.
- A "not supported" error for `delete` and `flush`: methods that only fail.
- A key length of type `NonZeroUsize`: every caller needs a conversion.
- A new variant for the key length 0: `InvalidConfiguration` already stands for invalid settings of a new store.
- `get` returning an iterator: `Option` is Rust's form of zero or one value.

<!-- notes below: skill never overwrites past this marker -->

Note 2026-12-19 (correction to "Tests" above): the tests compare leaves by their values only, not by key and value,
where Python checks identity. Besides the test of `grown`, three more Rust-only tests check `find_child_mut` and
`take_children` of all four node types and the panics of a `SortedKeysNode` whose capacity is no node type.
