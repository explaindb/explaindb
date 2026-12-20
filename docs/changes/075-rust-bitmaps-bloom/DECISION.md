# 075 — Rust port: bit sequences, bitmap indexes and Bloom filter
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/426 (part 1; parts 2 to 4 follow as their own MRs)
---
## Context

The Python modules `system/interfaces/bit_sequence.py` and `system/indexes/bit_sequences.py` define bit sequences
(also called bitvectors) as an abstract class with Python's operators (`& | ^ ~ + -`, `len`, `in`, `[]`, iteration in
both directions) and three implementations: `IntegerBitSequence` on a Python `int` of any size, `BitListBitSequence`
on a list of booleans, and `WAHBitSequence`, which compresses with Word-Aligned Hybrid (WAH) encoding; its word length
is a class attribute that tests set to 4, and 14 of its methods only raise `NotImplementedError`.
`system/interfaces/indexing/bitmap_indexes.py` and `system/indexes/bitmap_indexes.py` build bitmap indexes on them
(one bit per loaded pair; sorted and unsorted equality encoding, range encoding; optional WAH compression after the
bulkload) through multiple inheritance. `system/indexes/bloom_filters.py` is a Bloom filter with two families of hash
functions drawn from Python's `random.Random`. Their tests are `test_bit_sequences.py` (9), `test_bitmap_indexes.py`
(8) and `test_bloom_filters.py` (9); the playgrounds, widgets and notebooks on top stay Python only. The user decided
to port new parts step by step; this part follows the storage layer (074). Python must not change; no new crate, no
Cargo change and no new allowed line of the check of the generated code.

## Decision

Port the five modules to Rust files at the mirrored places, `src/interfaces/bit_sequence.rs`,
`src/indexes/bit_sequences.rs`, `src/interfaces/indexing/bitmap_indexes.rs` (also generated from
`system/interfaces/indexing/Index.py` for the contracts of `size`, `get`, `get_all_in_range` and `bulkload`),
`src/indexes/bitmap_indexes.rs` and `src/indexes/bloom_filters.rs`. Unlike `Index.py` and `stores.py`, whose few ported
contracts went into the implementation files, these two interface files are ported whole, so they get their own files.

- **Bit sequence traits.** What all three types implement becomes the trait `BitSequence` (`len`, `and`, `or`, `xor`,
  `invert`, `add`, `sub`, `get_number_of_bits`, `as_set`, `iter`, `create_all_false_bit_sequence`; equality and
  `Display` as supertraits). The methods for which WAH only raises `NotImplementedError` belong to
  `UncompressedBitSequence`, so they are not ported for WAH: a call does not compile. `CompressedBitSequence<U>` has
  `compress_bit_sequence`. Python's operators become these methods: generic code (indexes, filter, tests) calls trait
  methods, which operators could only reach through extra bounds. The operands of a binary operation have the same
  type. Python's lambda of `_perform_binary_operation` becomes a `fn(u64, u64) -> u64` applied per 64-bit word of the
  numbers, per bit of the list and per fill bit of WAH. `Display` writes the set of positions as Python's `str` does,
  but always ascending.
- **Numbers of any size.** `IntegerBitSequence` keeps its number in a private `BigNumber` of 64-bit words with the
  few operations the class needs, as Python's `int` has no limit and no crate may be added. The number given to the
  constructor, the added number and the represented integer are `u64`.
- **WAH.** The class attribute `WORD_LENGTH` becomes the const parameter of `WahBitSequence<W, WORD_LENGTH = 64>`
  (precedent: the capacity of `SortedKeysNode` in 072); a test that sets 4 uses `WahBitSequence<_, 4>`, and sequences
  of two word lengths cannot be combined. The compiler refuses a length outside 3..=64 (fill counts are `u64`). The
  word type is the type parameter `W` (Python: `bit_sequence_type`), also for the all-false sequence, whose words
  Python always makes `IntegerBitSequence`s. The nested classes become structs of the module.
- **Bitmap indexes.** A stored bit sequence is the enum `BitmapBitSequence<U, C>` (`Uncompressed`, `Compressed`):
  Python's index holds uncompressed sequences while it loads and replaces them by compressed ones afterwards, so the
  stored type changes. The trait `BitmapIndex<K, V, U, C>` carries the contracts, with accessors for Python's
  attributes (as `VersionedStore` gives access to its map), and default methods for Python's shared code; the base
  bulkload is the free function `bulkload_default`, which the indexes call where Python calls `super()`.
  `SortedBitmap` holds the sorted list and its map (Python: `SortedBitmapIndex`), used by the sorted
  equality-encoded and the range-encoded index; the unsorted index keeps an `IndexMap` (Python's dict order);
  `EqualityEncodedBitmapIndex`'s two queries are free functions that both equality-encoded indexes call. A key that
  can be sorted is the bound `K: Ord`, so `key_is_sortable` and its `ValueError` become compile errors. Queries
  return owned sequences and `Vec<&V>`.
- **Bloom filter.** `BloomFilter<U, H>` reads the key attribute through the trait `Attributes`; keys are `i64`, as
  Python annotates (`key: int`), so a key attribute that is missing or no integer panics; Python's default hash
  iterator also takes a string, which `random.Random` seeds through its SHA-512. The
  hash iterators implement the trait `HashIterator`. **Random numbers:** Python's test pins coefficients drawn from
  `random.Random(i).random()`, so CPython's generator is ported by hand as `Random` (Mersenne Twister with CPython's
  seeding from an integer, `random`, `getrandbits`, `randint`); both hash iterators then give Python's positions,
  and the drawn coefficients are kept in a static cache like Python's class attribute.
- **Errors.** The new variants `BitOutOfBounds` (Python's two bounds messages; also for a range whose upper index lies
  more than one below its lower index, where Python raises other `ValueError`s or, for a list with a given length,
  returns an all-false sequence) and `KeyOutsideHashRange` (the key of the universal hash functions). The
  constructors' `ValueError`s and a given k of 0 return `InvalidConfiguration` with Python's messages; so do a filter
  without objects and without k (Python's `ZeroDivisionError` "division by zero") and a hash iterator for k ≥ 1 and
  0 bits (Python: "empty range in randrange(0, 0)" of `randint`, "integer modulo by zero" of the universal functions),
  returned when the iterator is made, just before Python's first value would raise. A computed k of 0 stays valid, as
  in Python. Assertions, Python's `IndexError` and the `NotImplementedError` of WAH reached through the indexes become
  panics, and so does the constructor's `ValueError` inside the operations of an integer sequence: where Python's
  constructor would refuse the result (a length above 0 and a wider number), which only a `set` or an
  `increase_represented_integer` past the length, or a number given with the length 0, can bring about. Python's
  quirks are ported as they are.
- **Tests.** The Python tests are translated with their names; loops over types become generic helpers, subtests
  name their case in the assertion messages. Rust-only tests cover numbers beyond 64 bits (against `u128`), the
  errors and panics, WAH against the uncompressed operations on seeded random sequences (word lengths 3, 4, 5 and 64,
  both word types), the bitmap cases of empty and repeated bulkloads, and `Random` against values printed by Python
  3.12. The bitmap tests run their compressed cases at the word lengths 4 (set by Python's test class) and 64 (what a
  full Python run uses, as the bit-sequence tests reset it).
- **Parts.** Four stacked merge requests, each with the tests of its own code: (1) the traits and the two
  uncompressed bit sequences; (2) WAH; (3) the bitmap indexes; (4) the Bloom filter. Should a part exceed about
  2 500 lines (without the copies of the Python sources), Rust-only tests that do not test its newest code move to the
  next part. The base is the unmerged 074, so the shared files need a rebase once it is merged.

## Consequences

**Positive:** The Rust port has all three bit sequences, the three bitmap indexes and the Bloom filter with Python's
algorithms and, through the ported generator, Python's hash positions; students see a class attribute become a
const parameter and a type that changes at run time become an enum.

**Negative:** WAH supports only what Python's WAH supports, now checked by the compiler. Integers given to or taken
from bit sequences are `u64`. Operations panic where Python raises in rare states (a number wider than its length,
mixed compressed and uncompressed sequences, a second bulkload into a compressed index). String keys of the Bloom
filter are refused. The hand-written generator and big number are code without a Python source of their own.

## Out of scope & deferred

- The playgrounds of bitmaps and Bloom filters, their widgets, formulas and notebooks: Python only.
- A common trait for Python's interface `Index`, implemented by all ported indexes.
- Python issues seen while porting (no Python change here): a sorted bulkload of no pairs raises `IndexError` (it
  reads the first key to check that keys sort); range-encoded queries on an empty index raise `IndexError`;
  `IntegerBitSequence(n, 0)` and `BitListBitSequence(list, 0)` skip their checks; `get_bit_sequence_for_range` does
  not check that the lower index is at most the upper one; an integer sequence after `__setitem__` past its length
  raises in every later operation; docstrings: `get_bit_sequence_for_range` ("difference" of the indices, it is one
  more), `is_fill` (":param word: The index"), `*_literal_fill` (":return:" of a method without result);
  `test_bitmap_indexes.py` sets `WAHBitSequence.WORD_LENGTH = 4` when it is imported, and the second loop of
  `test_index_creation_and_operations` uses the `compression_type` left over from the first loop (always `None`).

## Alternatives rejected

- The word length as a thread-local or a field: global state, or a parameter in every constructor; the const
  parameter is per type, like Python's class attribute, and catches mixing at compile time.
- One trait with all methods, WAH panicking in 14: methods that only raise `NotImplementedError` are not ported.
- A fixed stored type (uncompressed or WAH) per index: the bulkload sets bits before it compresses, so it would need
  a staging copy, or a decompression that Python does not have.
- `std::ops` operators on the concrete types: unused by the generic code.
- `u64` or `u128` as the number of `IntegerBitSequence`: Python's ints have no limit, and bitmaps of more rows would
  not fit.
- A test-only seeded generator (`SplitMix64`) for the hash functions: Python's test pins the coefficients.
- String keys for the Bloom filter through CPython's SHA-512 seeding: a second kind of key against Python's
  annotation `key: int`.
- `Result` from every operation of an integer sequence: the error needs a wider number than the length, which only
  `set` or `increase_represented_integer` past the length can make; all generic code would carry it.
- Three parts: the first (all bit sequences) would exceed about 2 500 lines.
- The interface traits inside the implementation files: these interfaces are ported whole.

<!-- notes below: skill never overwrites past this marker -->

## Corrections 2026-12-20 (review)

- Decision, Bit sequence traits: `UncompressedBitSequence` also holds `reversed`, for which Python's WAH raises
  `TypeError` (it defines no `SetBitsReverseIterator`), and `out_of_bounds` (Python: `_out_of_bounds`), which works for
  WAH in Python but which only the methods of this trait use.
- Out of scope & deferred, Python issues: an integer sequence after `__setitem__` past its length does not raise in
  every later operation, only where the result keeps the bit past its own length: `|`, `^` and `+` unless the other
  operand is long enough, `~`, `-` with it as the right operand, `get_most_significant_bit`, and
  `get_least_significant_bit` if no lower bit is set. `&`, `-` with it as the left operand, the queries, the iteration
  and `str` work and see the bit (checked with Python 3.12).
- Python's `BitListBitSequence._perform_binary_operation` passes the bit of the longer list as the first operand, so it
  suits only commutative operations. Python passes only `&`, `|` and `^`, so no result is wrong; the port does the same
  and states it in its doc comments.
