# 067 — Rust port: reads of one table and of one object
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/389
---
## Context

The generated Rust port in `generated/rust/` mirrors the Python store core. Since it was last generated, the Python
MVCC store (`system/stores/MVCC.py`) gained reads of one table and of one object, so that rows of tables can live in
one store:

- `read_objects` takes an id prefix and reads only the objects whose id starts with it, skipping the others before it
  looks them up. Both validation methods keep to the prefix of each read.
- `read_object` reads one object by its id, and `insert_object` inserts one, refusing an id the transaction sees with
  `DuplicateKeyError`. Both record the id they looked at, also an absent one, unless the transaction's own write
  answers. Both validation methods check these ids against the transactions that committed meanwhile.
- `put` and `bulkload` with autocommit insert through `insert_object`.
- `commit_transaction` aborts a transaction whose validation raises.

The new test file `system/tests/stores/test_table_reads.py` tests all of it. It builds object ids with the new module
`system/stores/keys.py` (`<namespace>/<table>/<key>/`) and writes predicates with
`system/query_processing/expressions.py`. `generated_rust_check` therefore reports `MVCC.py` and the test files out of
date on main.

## Decision

Port the store side and its tests, but not `keys.py`:

- `read_objects` and `read_snapshot` get a parameter `prefix: &str`, written out at every call (`""` for all objects),
  as the port already writes out Python's other defaults. A read clause stores its prefix, and two clauses are the same
  read only if their prefixes match too.
- `read_object` and `insert_object` become methods of the trait `TransactionalStore`, with the free functions
  `read_object_default` and `insert_object_default` as override points, like the other transactional operations.
  `read_object` returns `Option<V>` (a copy of the value, or `None` for an absent object).
- A transaction entry gets the ids read one by one (`read_ids`), a sorted set like its write set.
- No new error variant: `DuplicateKeyError` becomes the existing `KeyExists`. Python's `RuntimeError` for an unknown or
  ended transaction becomes `TransactionNotFound` or `AlreadyCommitted`, as elsewhere in the port.
- `commit_transaction` aborts a transaction whose validation returns an error. Its message names that error, as Python
  names the cause. A Rust where clause panics where Python raises, so this path is reached by an `Err` only. The README
  lists the panic as a deviation.
- `test_table_reads.py` becomes `tests/stores/test_table_reads.rs`:
  - each test runs once per validation method, on `TransactionalKeyValueStore`;
  - rows are a small enum with letter-only column names, as `WhereClause` requires them, and predicates are
    `WhereClause`s;
  - the object ids are written out as `keys.py` builds them, and the file names `keys.py` as a source, so a change of
    the id format marks it out of date;
  - the test of a validation that raises uses the existing `FailingValidationStore` and runs once.
- Rust-only tests cover paths that only Rust can reach or that Python does not test:
  - a prefix read past broken objects of another table;
  - the overridden abort called once on a validation error;
  - ids recorded before a failing lookup;
  - a stopped store;
  - overridden `read_object` and `insert_object` under autocommit.
- No Cargo change, no new crate and no allowed file line.

## Consequences

**Positive:** main is green again, and the Rust port again shows the same store as Python, including reads of one table
and of one object and their validation.
**Negative:** every call of `read_objects` and `read_snapshot` in the Rust tests and benchmark workloads gains `""`
(about 100 calls). Three Rust tests change their expectation from "the validation error escapes the commit" to "the
transaction is aborted". The object ids in `test_table_reads.rs` are written out by hand until `keys.py` is ported.

## Out of scope & deferred

- Port of `system/stores/keys.py` and `system/tests/stores/test_keys.py`. `keys.py` is a module of its own, not a
  change of a ported one: a new part, ported in a run of its own from a clean check.
- The indexed MVCC store: half of every test in `test_table_reads.py` and its three index tests (step 2 of the port).
- The two tests of values that are no `str` (`TypeError`): `&str` parameters rule them out at compile time.
- A Rust port of `system/query_processing/expressions.py` (expression trees as predicates).

## Alternatives rejected

- Port `keys.py` together with the store: a new part, which the update rule keeps out of a run that brings ported
  files up to date; the tests need only its id format.
- A separate method `read_objects_with_prefix` next to `read_objects`: two methods where Python has one, and the
  override points would double.
- A new error variant `DuplicateKey`: `KeyExists` already means "the id exists", and callers would have to match two
  variants for one cause.
- Keep the validation error escaping `commit_transaction`: Python now aborts, and an open transaction would block later
  writers with its work-in-progress versions.
- Port the library now and the tests later: untested code, and the check would record the test file as current.

<!-- notes below: skill never overwrites past this marker -->
