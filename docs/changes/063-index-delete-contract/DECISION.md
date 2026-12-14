# 063 — Contract of Index.delete with and without a value
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/348
---
## Context

GitHub issue #4 points out that `Index.delete(key, value)` declares the value with the type of the stored values
but gives it the default `None`, and that the contract does not say what a call without a value means. The
implementations disagreed: the dictionary index, which keeps a list of values per key, treated a missing value as
the stored value `None` and raised `KeyError`; the storage layer ignored the value; the versioned and transactional
stores required the value to be `None`; the B+-tree, the radix trie and the bitmap indexes do not support deletes.

## Decision

The interface states the contract, and the dictionary index is changed to follow it.

- The value is optional (`Value | None`, default `None`).
- With a value, `delete` removes one mapping of the key to that value; if the index stores the same pair several
  times, one occurrence.
- Without a value, `delete` removes all mappings of the key.
- `KeyError` is raised if the key is not present, or if the given value is not stored for the key.
- An index that maps a key to at most one value may ignore the value or require it to be `None`, and says so in its
  docstring. This covers the storage layer and the versioned and transactional stores, whose code stays as it is.
- An index that does not support deletes raises `NotImplementedError`.
- The dictionary index removes the key with its whole list of values when called without a value.

The Rust port follows in a merge request of its own, directly after this one is merged, through the skill
`/regenerate-rust`:

- `DictionaryIndex::delete` takes `value: Option<&V>`: `Some(v)` removes one occurrence, `None` removes the key with
  all its values and keeps the order of the other keys. The errors stay as they are.
- The existing Rust callers and tests pass `Some(..)`.
- The new Python tests are ported, except the one for a stored `None`: Rust tells "no value given" (`None`) apart
  from "the stored value is None" (`Some(&None)`), so that limitation exists in Python only. The README of the port
  names this test as not ported, with this reason.

## Consequences

**Positive:** The question of the issue has one answer in the interface. A caller can remove a key from an index
with duplicates without knowing its values. No store and no other index changes its behaviour.

**Negative:**
- In Python, a stored value `None` cannot be deleted individually: `delete(key, None)` removes all values of the key.
- A caller that passes a variable which happens to be `None` removes all entries of the key instead of getting a
  `KeyError`. The only caller in `system/` that passes a value passes an object id, which is a string.
- Until the Rust port is regenerated, the check of the generated code warns in the merge request and fails on `main`.

## Out of scope & deferred

- Storage layer honours a given value (deletes only if the stored value equals it): not needed by any caller.
- Deletes for the B+-tree, the radix trie and the bitmap indexes.
- The indexing tutorial stays as it is; nothing in it is wrong after this change.

## Alternatives rejected

- Document only, with the meaning of `None` left to each implementation: keeps the ambiguity the issue asks about.
- Make the value mandatory: breaks the stores that map a key to one value and are called with the key only.
- Two methods, `delete(key, value)` and `delete_all(key)`: avoids the `None` trap, but changes the interface of
  every implementation for a case that only the dictionary index has.

<!-- notes below: skill never overwrites past this marker -->
