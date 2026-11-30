# 055 — Column compression playground
**Date:** 2026-11
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/326
---
## Context

The repository compresses only bitmaps (WAH, Word-Aligned Hybrid, in `system/indexes/bit_sequences.py` and the
Bitmaps-and-Bloom-Filters notebook). The Data-Layout notebook and the tutorial page "Row vs Column Layout" say that
columns "compress well" but show nothing of it. The lecture (dbsys slides "02 Data Layouts", p45–75) teaches dictionary
compression and run-length encoding (RLE) on the table Colleagues(name, street, city), the "Re-Assign IDs" example on
integers (p70–71) and the benefits of compression (storage space and bandwidth, compression ratio). Students should be
able to try these lightweight schemes on their own columns. The playgrounds for RAID (Redundant Array of Independent
Disks), MVCC (multi-version concurrency control) and replacement selection (048, 009/010, 050) are the pattern for such
a sandbox.

The user chose: a playground with widgets in one merge request; the schemes dictionary encoding, RLE and delta encoding;
measuring size and the decoding of the whole column (no timings, no single-row access, no predicates on compressed
data); generated columns plus the lecture's examples; one width rule for all lists.

## Decision

- A playground in the pattern of the RAID and MVCC playgrounds: a model module and a widget module under
  `system/playground/`, tested without a kernel, and a thin notebook that shows the view and explains it. The encoders
  live in the model module (as `data_layout.py` does), as no part of the DBMS (database management system) uses column
  compression yet.
- Input: values separated by commas (spaces around a value are trimmed, spaces inside kept, so "new york" is one value);
  at most 60 values; strings at most 20 characters; integers from −10^12 to 10^12, recognised by the pattern
  `[+-]?[0-9]+`. A column is an integer column if every value is an integer, else a string column. Clear errors for
  empty input, an empty value and values out of range.
- Schemes: dictionary encoding (the distinct values in order of first appearance, as on the slides; a value's code is
  its position in the dictionary), RLE as runs (value, count) in the slides' notation, and delta encoding (the first
  value, then the differences; integer columns only). An option sorts the column first (the slides: RLE "might need to
  sort first").
- Size model, one storage rule for every list, the uncompressed column included, so that no scheme is credited with a
  gain the baseline does not have: a list of integers is stored with one width for all its numbers, max(1, bits of the
  largest absolute value) plus one sign bit if any number is negative (the model's version of choosing an appropriate
  type, "domain encoding" on the slides); a string takes 8 bits per UTF-8 (Unicode Transformation Format, 8-bit) byte
  plus an 8-bit length. List lengths and widths are not counted. The ratio is uncompressed size / compressed size, in
  bits. Under this rule dictionary encoding pays off only with repeats and RLE only with adjacent repeats, as the slides
  say; RLE and delta are larger than the uncompressed column on random numbers.
- Decoding is shown step by step: one start frame and one frame per value produced, for every scheme, with counters in
  each scheme's own units (codes read and dictionary lookups; runs read and values produced; numbers read and
  additions). The full-decode totals appear in a comparison table of all applicable schemes.
- Presets: the lecture's city and street names, someID (p70) and the streetID and cityID columns after sorting on
  (streetID, cityID) (p66–67, with "sort first" off); generated columns (n and seed) on which dictionary, RLE and delta
  each win, and random numbers.
- All user text is escaped in the view; no fixed text colours (as in 050).

## Consequences

**Positive:** students see on the lecture's own examples and on their own data when each lightweight scheme pays off,
and how much decoding each needs; the model is tested against the slides' numbers; the notebook connects the Data-Layout
notebook, the tutorial page and the WAH section of the Bitmaps notebook.

**Negative:** the size model is a model, not a page format; it counts bits and leaves out headers. The minimal-width
rule makes small integer columns cheap already uncompressed, so dictionary encoding of small codes (the slides' ID
columns) does not pay off in the playground; the notebook says why. One merge request with model, view and notebook is
large.

## Out of scope & deferred

- Single-row access (the slides: dictionary yes, RLE no) and predicates evaluated on compressed data (the query rewrite
  of p57).
- 7Bit encoding (p69–74), as a scheme or an alternative size model.
- Frame of reference (bit-packing itself adds nothing under the minimal-width rule).
- Chaining schemes (RLE on dictionary codes; delta followed by RLE).
- Several columns and a lexicographic sort in one view (p64–67).
- A transfer-time calculator for the benefit of compression (p49–51).
- Compression per minipage in PAX (Partition Attributes Across).

## Alternatives rejected

- A film in `visualizations/`: sandboxes follow the playground pattern.
- Measuring decode time: noisy on CI (continuous integration) and Binder; the Data-Layout notebook counts blocks
  instead, this playground counts items.
- Encoders in `system/storage/`, driven by the playground: no DBMS consumer yet, and the decode frames are teaching
  concerns, which 050 kept out of production code.
- Reusing `WAHBitSequence` for RLE: it compresses bit sequences in machine words, not columns of values.
- General-purpose compressors (zlib, Huffman, Lempel–Ziv): heavyweight; the lecture's point is lightweight schemes.
- A fixed 64-bit baseline with minimal-width encoded parts: credits every scheme with the gain of bit-packing (random
  numbers would "compress", dictionary encoding would win without repeats), contradicting the slides (p59, p68).
- Whole-byte types (1/2/4/8 bytes) or 64 bits for every list: coarser; with 64 bits neither delta nor dictionary
  encoding of integers ever wins, not even on the slides' someID example.

<!-- notes below: skill never overwrites past this marker -->

**Note 2026-11-27 (final review):** delta encoding stores its first value with the column's width (the user's
choice), as it is a value of the column; only codes, counts and differences get widths of their own. On random
numbers dictionary encoding is larger than the column, too (the most).
