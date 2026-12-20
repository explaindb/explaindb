# 074 — Rust port: storage layer
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/423
---
## Context

The Python module `system/storage/storage_layer.py` models one layer of a storage hierarchy (DRAM, SSD, ...): a
`StorageLayer` holds up to `max_capacity` units under addresses, fetches a missing unit from the layer below, evicts
the largest key that is not fixed, and can fix keys. With an `AddressConversionStrategy`, an address splits into a
page address of the layer below and an offset; the layer below then holds whole pages (a `str` or a mutable
sequence), `get` takes one unit out of its page, and `put` writes the unit through into a copy of its page
(`_page_with_unit`). Its tests are `system/tests/storage/test_storage.py` (20 tests); nothing else in Python uses
the module. The user decided to port new parts step by step; this part follows the Christmas tree (073). Python must
not change; no new crate, no Cargo change and no new allowed line of the check of the generated code.

## Decision

Port the module to `src/storage/storage_layer.rs`, generated from it and from `system/interfaces/indexing/Index.py`,
whose contracts of `size`, `put` and `delete` the doc comments carry: as for the other indexes, the port has no trait
for Python's interface `Index`.

- **Layer below.** Python's pair of attributes `layer_below` / `address_conversion_strategy` becomes the enum
  `LayerBelow<A, U>`: `Units`, a layer of the same unit type, and `Pages`, a layer of pages with its strategy. Python's
  strategy without a layer below does exactly what no strategy does, so it needs no variant. The layer below is shared
  with the caller as `Rc<RefCell<..>>`, as the log of the MVCC store is. A layer of pages is a trait object
  `dyn PageLayer<A, U>`, which hides the type of its pages from the layer above, as Python's layer below is a
  `StorageLayer[Address, Any]`; its two methods are the steps that Python's `get` and `put` run on the layer below, in
  Python's order (`get_unit`: the page first, then `int(offset)`; `put_unit`: `int(offset)` first), and one blanket
  implementation makes every `StorageLayer` whose units are pages a `PageLayer`.
- **Pages and offsets.** The trait `Page<U>` stands for what a page must support: `unit_at` (Python:
  `page[int(offset)]`) and `page_with_unit` (Python: `_page_with_unit`); its two implementations, `String` (units are
  one-character `String`s, positions count characters) and `Vec<U>`, replace the `isinstance` test. Python's alias
  `Offset` becomes the enum `Offset` with `Text` and `Int`, and `int(offset)` becomes `Offset::to_int`.
- **Behaviour.** The eviction candidate, the fixed keys and the order of the keys (`IndexMap`, `shift_remove`) are
  Python's. `get` returns a reference to the stored unit (Python returns the stored object) and takes `&mut self`, as
  a miss fills the layer; `put` takes ownership, and a unit fetched from below or written through is a copy (`Clone`).
  Addresses are `Ord + Hash + Clone + Display` (Python: `_Comparable`), units `Clone + Debug`. `delete` drops the
  ignored `value`; `flush` (only `NotImplementedError`) and `bulkload` (from `Index`) are not ported, as for the
  indexes. `show` prints the text of `Display`. A layer below that is borrowed already, e.g. in a hierarchy that leads
  back to itself, panics where Python recurses without end.
- **Errors.** A capacity of 0 returns `InvalidConfiguration` with Python's message. Five new variants carry Python's
  other exceptions: `KeyNotInLayer` (the `KeyError` of `get` and `delete`), `KeyNotFixed` (the `KeyError` of `unfix`),
  `CannotEvict` (the two `ValueError`s of eviction), `OffsetOutsidePage` (Python's `IndexError`s) and
  `InvalidOffsetOrUnit` (the `ValueError`s of `int(offset)` and of `_page_with_unit`), with Python's messages where
  they have one; the messages of `delete` and `unfix` also name the layer.
- **Tests.** `tests/storage/test_storage.rs` translates 17 of the 20 tests with their names. Not ported: the two tests
  that change the caller's object after a put (`put` takes ownership) and the test of keyword arguments (Rust has
  none). Where Python checks object identity, the tests compare the address of the page's buffer: unchanged after a
  get, new after a put through the layer above. Rust-only tests in `tests/storage/storage_layer.rs` cover the error
  paths and messages, offsets as numbers with a test strategy of integer addresses, pages of lists of lists, three
  layers, and the panic of a hierarchy that leads back to itself.
- **Merge request.** One merge request; above about 2 500 lines (without the folded copies of the Python sources) two
  stacked ones, as in 072. It is stacked on the unmerged second part of 073, so the shared files (README, manifest,
  `lib.rs`, `error.rs`) need a rebase once that part is merged.

## Consequences

**Positive:** The Rust port has the storage layer with the same eviction, fixing, caching and write-through as
Python's; students see how a layer below of another unit type becomes a trait object and an `isinstance` test a trait.

**Negative:** Floats cannot be addresses (`Ord`), nor values without `Display` such as tuples; units need `Debug`. A
hierarchy with pages has no borrowed parts (`'static` trait objects). The layer below of `LayerBelow::Pages` must be
passed as `layer.clone()`: `Rc::clone(&layer)` infers the trait object type and does not compile. `delete` takes time
proportional to the keys after it. Offsets in text accept a sign and ASCII digits only and must fit an `i64`. Two
messages name the layer where Python's show only the key, and units appear as `Debug` text.

## Out of scope & deferred

- A common trait for Python's interface `Index` / `KeyValueStore`, implemented by all ported indexes and the storage
  layer, and `bulkload` with it.
- RAID (`system/storage/RAID/`) and its tests: not part of this port.
- A real eviction policy (LRU, as the `TODO` of `choose_eviction_candidate` says) and fix counts: changes of the Python
  code first (see 060).

## Alternatives rejected

- Two fields as in Python (`layer_below` and an optional strategy): the unit type of the layer below depends on the
  strategy, so a strategy over a layer of units would be representable but meaningless.
- A third type parameter for the page type (`StorageLayer<A, U, P>`): the page type would leak into the type of every
  layer above, and a layer without pages would need a stand-in type.
- `Offset` as text only (strategies with numbers would have to write their offsets as text) or as a number only
  (`int()` would move into every strategy).
- One new variant per Python message (seven), or reusing `IndexKeyNotFound` for `get` (it would drop the layer name of
  Python's message); one variant for the `IndexError` and the `ValueError`s together (Python's test tells them apart).
- `get` returning a copy: Python returns the stored object; a reference is Rust's form.
- `flush` returning an error: a method that only fails (as for 071–073).
- Translating the two tests of copies without the change of the caller's object: they would check nothing of what
  their names say.

<!-- notes below: skill never overwrites past this marker -->
