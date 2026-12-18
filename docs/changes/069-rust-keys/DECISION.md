# 069 — Rust port: object ids of table rows
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/394
---
## Context

The Python module `system/stores/keys.py` builds the object ids of table rows in the key-value store
(`<namespace>/<table>/<key>/`), escapes `%` and `/` in text key parts and splits an id back into its parts. Its tests
are `system/tests/stores/test_keys.py`. The catalog, the schema-checking store, the TPC-H loader and the playground
build on it. The generated Rust port in `generated/rust/` does not have it yet: `tests/stores/test_table_reads.rs`
writes its object ids out by hand and names `keys.py` as a second source, so that a change of the id format marks it
out of date. The check of the generated code ran clean on main before this run. The user decided to port new parts
step by step; this is the first one.

## Decision

Port `keys.py` and its tests into a new Rust module, with the crate as it is: no new crate, no Cargo change and no new
allowed line in the check of the generated code.

- A key part is an enum `KeyPart` with an integer, a text and a date (Python: `int | str | datetime.date`). Other
  types, which Python refuses at run time, cannot be written. The date holds year, month and day as given and is
  written as `YYYY-MM-DD`; Rust does not check that the date exists, as there is no date type in the standard library
  and no date crate. This is a documented deviation.
- `table_prefix`, `object_id` and `split_object_id` keep their Python names and checks. A key is a slice of key parts.
  The private helpers keep their Python names without the leading underscore.
- The escapes are undone by a scan by hand in one pass instead of Python's regular expression, as the crate has no
  regular expression crate.
- Python's `ValueError` becomes a new error variant `InvalidObjectId` with the message. No existing variant means a bad
  name, key or id, and a second error type would need conversions once the stores that build on `keys.py` are ported.
  The messages show names and ids as Rust's `Debug` text, and call the key a slice instead of a tuple; both are
  documented deviations.
- `test_keys.py` becomes `tests/stores/test_keys.rs` with the same test names. The refusal tests check the error
  variant and the message. Tests of values of other types (bool, float, None, a list, an id that is no text) are not
  ported, as such calls do not compile. Rust-only tests cover the scan by hand and the written dates.
- `test_table_reads.rs` builds its object ids with the ported functions, as Python's test does, and no longer names
  `keys.py` as a source. Python's module constants become statics computed on first use, as a Rust constant cannot
  call a function such as `object_id`.
- Everything goes into one merge request: the switch of `test_table_reads.rs` follows directly from porting `keys.py`.

## Consequences

**Positive:** the Rust port has the object ids of table rows, tested like Python's, and the reads of tables in
`test_table_reads.rs` use the real ids instead of copies of their format.
**Negative:** a public error variant more. Dates are not checked. Every use of an id in `test_table_reads.rs` changes
its spelling (`&PART_1`, `PART_1.as_str()`).

## Out of scope & deferred

- A shared date type: when a later part (e.g. the DATE values of the catalog) needs dates, the variant holds that type.
- `From` conversions from numbers and texts to `KeyPart` for shorter calls; Python has no counterpart.
- The parts that build on `keys.py`: catalog, schema-checking store, TPC-H loader, playground schedules.

## Alternatives rejected

- An error type of its own in the new module: the stores that build on `keys.py` return `StoreError` and would need a
  conversion.
- Reusing `InvalidConfiguration`: it means settings of a new store.
- A regular expression crate: a new dependency for one pattern of two escapes.
- A checked date type with leap years: code without a Python counterpart, which gets it from its standard library.
- A borrowed text in `KeyPart` (`&str`): a lifetime in a type that students read, and rows own their values.
- Keeping the object ids in `test_table_reads.rs` written out: Python's test uses `keys.py`.
- Helper functions such as `part_id(1)` instead of statics: further from Python's module constants.

<!-- notes below: skill never overwrites past this marker -->
