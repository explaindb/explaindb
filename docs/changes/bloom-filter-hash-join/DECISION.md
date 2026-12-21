# bloom-filter-hash-join — A Bloom filter built by the hash join, checked in a filter
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/448
---
## Context

The semi-join reduction of acyclic queries (Yannakakis' algorithm, with Bloom filters instead of exact semi-joins)
needs two pieces: the join tree of the query (previous step, `QueryGraph.join_tree`) and a filter that drops the rows
of a relation that have no partner in a hash table built before. In the right-deep push plans of `simple_plan.py`
the hash join `SHJ` builds its hash table completely before its probe side is scanned, so its keys can filter the
scan of the relation it joins with at no extra scan. This step adds that filter as an operator feature only; plans
built from SQL do not change.

## Decision

- **New module `system/query_processing/join_filters.py`** with three parts:
  - `bloom_key(key) -> int`: a deterministic hash of a join key, as `join_key` returns it (a value or a tuple), into
    `[0, 2^31 − 1)`, the domain of `BloomFilter.UniversalHashIterator`. It agrees with the equality of the hash
    table: numbers (`int`, `bool`, `Decimal`, `float`, any other `numbers.Number`) by Python's `hash` modulo the
    prime, as equal numbers hash
    equally and the hash of a number is not randomised; `str` by `blake2b` of its UTF-8 bytes and `datetime.date` by its
    ordinal (Python randomises their `hash` per process); `None` and NaN by fixed constants; a tuple by an
    order-sensitive polynomial over the keys of its parts; every other type by one fixed constant, which is always
    correct, only not selective. Deterministic, so the rows a filter passes are the same in every run.
  - `BloomJoinFilter`: the shared, mutable slot between one `SHJ` that fills it and the filters that read it:
    `label` (shown in dumps, e.g. the build relation), `bits_per_key` (10), the `bloom` filter, the `variable` that
    names it in generated code and the counters `checked` and `passed` of the interpreter.
  - `InJoinFilter(join_filter, columns)`: a `Predicate` "the key of these columns may be in the hash table", used in
    the existing `Filter`. Equal only to an `InJoinFilter` of the same slot and columns.
- **`bloom_of(keys, bits_per_key)` is the single builder**, used by the interpreter and by the generated code:
  m = max(64, bits_per_key · n) bits for n distinct keys, k = ⌈ln 2 · bits_per_key⌉ = 7 hash functions (fixed, so
  a hash table with one key does not get 45 functions), `BitListBitSequence` and the universal hash functions of
  Carter and Wegman. About 0.8 % false positives. An empty hash table gives a filter that rejects every key.
- **`BloomFilter.from_keys`** (additive): builds a filter from integer keys; the constructor, which takes objects
  and an attribute name, stays unchanged.
- **`SHJ(left, right, left_attr, right_attr, join_filter=None)`.** Interpreted: `interpret_open` builds the hash
  table, fills the slot from its keys (which resets the counters), opens the probe side and then drops the filter
  again (the counters stay). Compiled: the code `bloom_n = join_filters.bloom_of(ht_n, 10)` stands between the build
  loop and the probe loop; the slot has its variable name only while the probe side is compiled. The dump names the
  filter. Without a slot the join is as before.
- **Invariant:** an `InJoinFilter` sits in the probe subtree of the `SHJ` that fills its slot. A check anywhere else
  raises a `RuntimeError`, interpreted or compiled, also when the plan runs a second time.
- **Where a filter keeps the result** (not checked; whoever places a filter must ensure it): its columns hold the
  join's probe key, and every operator between the filter and the join treats each row on its own and keeps the key
  (filters, projections that keep the key, inner joins). Below a grouping, a limit, an anti-join, the preserved side
  of an outer join or a map that changes a key column, dropping rows would change the result.
- **Never a false negative.** Every key of the hash table passes; a key that passes without a partner (a false
  positive) reaches the hash join, which checks exactly and drops it. Results never change, only the number of rows
  that flow.
- **Placement** (user decision 2026-12-20): the hash join builds the filter, the existing `Filter` checks it above
  the scan; the scan itself does not change.
- The test helper `run_compiled_plan` copies an `SHJ` with its slot.

## Consequences

**Positive:** the building block of the semi-join reduction, in both execution modes, shown in the tutorial with a
hand-built plan and the counters of the filter.
**Negative:** a Bloom check in Python (≈ 1 µs) costs more than a dict lookup, so a filter pays off only where it
drops many rows; choosing where is the next step. `BitListBitSequence` takes 8 bytes per bit (80 bytes per key).

## Out of scope & deferred

- Placing filters in the plans of `simple_plan` and a switch for it (next step).
- An exact filter over the key set of the hash table (user decision 2026-12-20: Bloom only, for now).
- Vectorized and numpy modes; no SQL plan runs vectorized.
- A compact bit sequence (e.g. a `bytearray`); the Rust port.

## Alternatives rejected

- Checking the filter inside `TableScan`: would not cover derived tables, and the compiled test helper replaces a
  `TableScan` by a `Scan`; the existing `Filter` works for every source in both modes.
- Python's `hash` for every key: randomised per process for `str` and `datetime.date`, so the rows passed would
  differ from run to run.
- k = ⌈ln 2 · m / n⌉ from the actual sizes: many hash functions for tiny hash tables, with no gain, as m has a
  minimum.
- A new operator that builds the filter: the user decided the hash join builds it, as its keys are already there.

<!-- notes below: skill never overwrites past this marker -->
