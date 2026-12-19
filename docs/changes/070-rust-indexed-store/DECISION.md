# 070 — Rust port: indexed MVCC store
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/400 (part 1; parts 2 and 3 follow as their own MRs)
---
## Context

The Python class `IndexedTransactionalKeyValueStore` (`system/stores/IndexedMVCC.py`) extends the MVCC store with
equality indexes on object attributes: an index maps an attribute value to the ids of the objects that have it, with
one entry per indexed version, committed or work in progress. The store keeps its indexes up to date when it loads,
updates or deletes an object and when a transaction aborts, and it answers a read `attribute == constant` through an
index: the index names the candidates, the snapshot of the transaction decides. It implements the interface
`IndexedACIDStore` of `system/interfaces/stores.py`. The generated Rust port in `generated/rust/` has the MVCC store,
the dictionary index and the predicates, but not this store; the port's roadmap calls it step 2, together with the
serializability test.

Python tests that use the store: 36 tests of `test_indexing.py`, almost every test of `test_stores_basics.py` (the
test classes run on both transactional stores, plus tests of the index under a log), 6 tests of
`test_store_anomalies.py`, every test of `test_table_reads.py` (plus 3 tests of reads through an index),
`test_store_reads_return_copies.py`, and the tests of parts that are not ported (catalog, schema-checking store,
TPC-H loader, table scan). Python must not change in this port; no new crate, no Cargo change and no new allowed line
of the check of the generated code.

## Decision

Port the store to `src/stores/indexed_mvcc.rs`: the trait `IndexedStore` (Python: `IndexedACIDStore`) and the struct
`IndexedTransactionalKeyValueStore<V>`, which holds an `MvccState` and two catalogues (by name, by `IndexProperties`)
in `IndexMap`s, so that they keep the order of creation as Python's dicts do. It implements `TransactionalStore` and
overrides `load`, `update_object`, `delete_object`, `abort_transaction` and `read_snapshot` (Python:
`_read_objects_iterable`); the overrides call the `*_default` functions for the MVCC behaviour and hand the
transaction id `None` straight to them, as the trait requires. An index is a `DictionaryIndex<Scalar, String>`; the
attribute values are integers or strings, which always hash.

Small additions to existing files: `IndexProperties` in `src/indexes/indexes.rs`; `Clause::as_where_clause` (default
`None`, a `WhereClause` returns itself) as the Rust form of Python's `isinstance(where_clause, WHERE_Clause)`;
`Display` for `Scalar`, which the index needs for its error messages; four error variants for the catalogue
(`IndexNameExists`, `IndexOnAttributeExists`, `IndexNameNotFound`, `OperatorNotSupported`, with Python's messages);
`MvccState::snapshot_of`, so that the rule "a checksum only for validation method 1" lives in one place; two helpers
of the MVCC module become visible to the crate.

The index maintenance takes the catalogue and the versions of the store as separate borrows, so the new version is
indexed without a copy, as in Python; only a superseded work-in-progress value is copied, as the MVCC operation
replaces it before it is de-indexed. The index read evaluates the clause it was given, not the `WhereClause` behind
it, so a clause that wraps one (e.g. a counting clause in a test) is evaluated as in Python. `with_log` panics if the
store has an index already, as the replay bypasses the indexes; Python cannot reach that state.

The port comes in three merge requests on stacked branches, merged in order, because the whole change is about
5 000 lines:

1. The store and its own tests: the tests of `test_indexing.py` (in `tests/indexes/test_indexing.rs`, with test
   values of its own, as that test program does not include `tests/common/`),
   `test_IndexedTransactionalKeyValueStore_basics` and the 3 tests of reads of one table through an index of
   `test_table_reads.py`, plus Rust-only tests of the paths that no ported Python test reaches yet (a stopped store,
   the abort of a committed transaction, `with_log` after `create_index`, an unsupported operator, the checksum of
   an index read that finds no candidate).
2. The store in the shared tests of `test_stores_basics.py` (except the log), `test_store_anomalies.py` and
   `test_table_reads.py`.
3. The store in the log and recovery tests of `test_stores_basics.py`, including the tests of the index under a log.

A Python value that cannot be hashed and an interrupt while a version is indexed both become a test value whose
attribute read panics once; the tests catch the panic. Python's spy on `_get_visible_object_version` becomes a count
of where-clause evaluations, and the random workload test uses a small seeded generator in the test.

## Consequences

**Positive:** The Rust port has the indexed store with the same behaviour as Python's, including the count rule that
de-indexes a discarded version only if the index lists it more often than the committed versions need. Students can
compare the two versions of the index maintenance side by side. Each merge request tests its own code.

**Negative:** Two tests of `test_indexing.py` are not ported, as a panic leaves the transaction of an operation
without a transaction id open, where Python aborts it on every exception (a known deviation of the port). The test
file of the indexes defines its own `Stuff`, a second copy of the shared test value. Until the second and third merge
requests land, the shared tests run on the MVCC store only.

## Out of scope & deferred

- The serializability test `test_mvcc_serializability.py`, the other half of the roadmap's step 2.
- The catalog, the schema-checking store, the TPC-H loader and the table scan, whose tests use the indexed store.
- A durable log (unchanged since 066).
- `test_store_reads_return_copies.py`: not ported, as the compiler checks that a caller cannot change a stored value
  through a read.

## Alternatives rejected

- Inherent methods instead of the trait `IndexedStore`: Python has the interface, and the contract belongs on it.
- Downcasting a clause with `Any` to find a `WhereClause`: needs `'static` bounds on every clause and value type.
- A separate trait method for Python's `_read_objects_iterable`: changes the shape of the MVCC trait for one
  override; overriding `read_snapshot` with `snapshot_of` gives the same behaviour.
- Copying the new version before indexing it: a copy per write that Python does not make.
- Index keys that borrow from the stored values (`ScalarRef`): the index would outlive the versions it borrows from.
- Including `tests/common/` in the test program of the indexes: needs a `#[path]` line, which the check of the
  generated code does not allow there.
- Leaving the tests with values that cannot be hashed unported: a panicking attribute read reaches the same code.
- One merge request for everything: about 5 000 changed lines.
- A separate error type for the index catalogue: callers match one error enum everywhere, as in 069.

<!-- notes below: skill never overwrites past this marker -->
