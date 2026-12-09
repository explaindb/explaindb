# 062 — Christmas tree notebook: explained, thin, with a lookup section
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/338
---
## Context

A review of `notebooks/Christmas-Tree.ipynb` found that the notebook showed pictures without saying what they mean:
five short markdown cells, no headings, and no word on the triangles, the candles (buffers), the crystal balls (Bloom
filters) or the golden line (chain of the leaves). It never called `get`, so the purpose of the Bloom filter stayed
invisible. Its cells held the drawing and sampling logic themselves, partly twice, one cell repeated the same drawing
a hundred times, and the name switched between "Christmas trie" and "Christmas tree". The project keeps notebooks
thin: logic belongs in tested modules.

## Decision

The notebook is rewritten around a new module of demo helpers in `system/playground/`, with unit tests on a recording
canvas; its cells import, build a tree, call the helpers and print or display the result.

- The helpers cover the pictures (recursive split, containment grid), random whole-number points in a triangle with
  a seeded generator, the animation, the row of snapshots, and a lookup demonstration.
- The lookup demonstration picks its keys from the tree itself: one absent key that the Bloom filter of the root
  rejects, and one absent key that the filter lets through (a false positive). Which bits a key sets depends on the
  Python build, so the keys are searched among all whole-number points of the triangle instead of being written into
  the notebook, and the text refers to the printed output.
- The crystal-ball node answers `might_contain(key)`, so that the notebook can show the answer of the filter without
  repeating the hash computation (separate merge request, merged first).
- The text uses "Christmas tree" throughout, as the code and the README do, and mentions the pun "Christmas trie"
  once.
- The size of the Bloom filter (142 bits) stays. That the crystal ball of the root fades after the first frame is
  explained in the text and offered as an experiment.
- The notebook file stores no outputs; its introduction says that pictures and printed output appear when the cells
  run, with the Binder link.

## Consequences

**Positive:** students can read the notebook top to bottom and know what every picture shows; the demo logic is
unit-tested; the lookup section shows a stored key, a rejected key and a false positive on any Python build.

**Negative:** one more module to maintain; the lookup demonstration stops with an error instead of showing
something if no key of one kind exists. A student who stores thousands of keys first sees this: every bit of the
filter of the root is then set, and the error says so. A node and its centre child share their centre, so their
candles and crystal balls overlap in the pictures; the text of the notebook points this out.

## Out of scope & deferred

- Rename the leaf attribute `parent_descriptor` (it holds the leaf's own sub-descriptor).
- Print a `Triangle` as its three corners instead of one corner and two edges.
- Replace the "poor man's" Bloom filter of the node by the Bloom filters of `system/indexes/bloom_filters.py`.
- An interactive playground with widgets (choose node kind and number of levels, step through inserts).
- Reject a trie whose number of children per inner node differs from the number of sub-descriptors (older crashes
  found by the review).
- Draw candle and crystal ball of a node at a place of its own, so that those of a node and its centre child no
  longer overlap.

## Alternatives rejected

- Store the widget state or images in the notebook file: the file grows from about 18 KB to about 430 KB, and a
  viewer such as GitLab does not show the canvas pictures anyway.
- Enlarge the Bloom filter so that the crystal balls stay visible longer: changes the behaviour of the index for a
  cosmetic reason.
- Put the helpers into `system/indexes/utils.py`: they are demo code, not index geometry.
- Hard-code the keys of the lookup demonstration in the notebook: the hash of a key depends on the Python build, so
  the demonstration could silently turn into a different case.

<!-- notes below: skill never overwrites past this marker -->
