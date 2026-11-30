# 056 — Bitmap and Bloom filter playground
**Date:** 2026-11
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/327
---
## Context

The lecture (dbsys slides "04 Indexing (Part 2)", p3–31) teaches bitmap indexes on the table Colleagues and Bloom
filters with M = 42 bits and k = 3 hash functions, their false-positive rate and the optimal number of hash
functions. The repository has the classes (`SortedEqualityEncodedBitmapIndex`, `BloomFilter` with a pluggable
`HashIterator`) and the notebook `Bitmaps-and-Bloom-Filters.ipynb`, which times queries on generated addresses but
lets students neither build a predicate nor watch a lookup bit by bit. `BloomFilter` always picks k itself and its
default hash values come from a random number generator, so no position can be recomputed by hand.

## Decision

One playground notebook, `Bitmap-and-Bloom-Filter-Playground.ipynb`, in one MR (user), built on the existing classes
(user), in the pattern of the earlier playgrounds: model and ipywidgets modules under `system/playground/`, tested
without a kernel, a thin notebook, the stepper above the display.

- **Bitmap indexes, equality-encoded only** (user: no range encoding, no decomposed bitmaps, no WAH). The lecture's
  table (street, city, year of birth, combined from p4–8 and p17–20) is loaded into
  `SortedEqualityEncodedBitmapIndex`; lists are shown in the slides' order of first appearance. Students build a
  predicate of one or two conditions (=, <, ≤, >, ≥ with a constant of the column) joined by AND or OR and step
  through it: each condition is the OR of the lists of all values that satisfy it, then the two results are combined.
  Counters: lists read, bit operations, bits read; size of the lists used (distinct values × rows). Results are
  checked in the tests against a plain row scan.
- **Bloom filter step by step.** `BloomFilter` gets an optional number of hash functions (default unchanged) and a
  `UniversalHashIterator`, h_i(x) = ((a_i·x + b_i) mod p) mod M with p = 2^31 − 1 and a_i, b_i derived
  deterministically for every i from `random.Random(i).random()` (stable across Python versions), keys in [0, p).
  The lecture example uses the slides' own (made-up) hash values, so it shows exactly the slides: bits coloured by
  hash function, bit 30 set by two keys, lookup 2956 stopping at the first 0, 7431 a false positive. Own keys use
  the universal hash functions; each frame shows the computation.
- **False positives and the optimal k.** Formula (1 − e^(−kn/M))^k, the optimal k = (M/n)·ln 2 with its two whole
  neighbours compared (at least 1, at most 100), a measured rate on a button click for the chosen k (distinct sampled
  keys, real `BloomFilter`, capped run time) and two charts like p29 and p30, drawn with `matplotlib.figure.Figure`
  and shown as PNG.
- Every number the notebook quotes is pinned by a test.

## Consequences

**Positive:** students build predicates and watch them evaluated list by list, and see a Bloom filter answer
"definitely not" or "maybe" bit by bit, on the lecture's own examples; the hash functions can be recomputed;
`BloomFilter` gains a chosen k usable elsewhere.
**Negative:** a large MR (two playgrounds, charts, a change to `BloomFilter`); a second notebook on the same topic
next to the older one; the measured rate is limited by run time on Binder (one k, capped); the lecture example's hash
values work only for its six keys.

## Out of scope & deferred

- Range-encoded bitmaps (user: left out) and decomposed (bit-sliced) bitmaps.
- WAH compression of the shown lists (the older notebook covers it).
- Generated tables and own table input for bitmaps; ≠ and IN predicates; the NOT of the complement when that reads
  fewer lists.
- A shared HTML helper module for the playgrounds.
- Space of a Bloom filter vs a bitmap; counting Bloom filters (delete).

## Alternatives rejected

- An own standalone model without the index classes: the user chose to build on the existing code.
- Two MRs or two notebooks: the user chose one notebook and one MR.
- Real hash functions for the lecture example: they would not reproduce the slides' false positive 7431.
- Double hashing h_i = h1 + i·h2: two base hashes per key are harder to recompute than one formula per function.
- Bits coloured by key: changes the slide's question "which color is bit 30?" and does not scale to many keys.
- Measuring the false-positive rate on every input change or for many k at once: too slow on Binder.

## Scope-shift 2026-11-28

Decided by the user at the checkpoint of `/develop`:

- **Bitmaps:** =, <, ≤, >, ≥ on year of birth only; street and city offer only =, as their lists stand in the order
  of first appearance (as on the slides), which a range would not follow. The years' lists ascend.
- **Bloom filter:** one step per key instead of one per hash value, drawn as on the slides: the key on top, its k
  hash values side by side, an arrow from each to its bit; a lookup's hash values after its first 0 are not computed.
  The box with the slides' hash values is removed; own keys show one computation line per hash value. The step view
  takes k up to 8, one colour per hash function.

<!-- notes below: skill never overwrites past this marker -->

**Note 2026-11-28 (final review):** the lecture example's hash values exist for its five keys (983764 is inserted and
looked up), not six as Consequences says; WAH is the Word-Aligned Hybrid compression of bit lists. The notebook's
numbers are pinned by tests, except its sentence on the lecture's range-encoded bitmaps (at most two lists per range,
two for an equality), which the playground does not model.
