# 066 — Rust port: log, recovery and group commit of the MVCC store
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/383
---
## Context

The generated Rust port in `generated/rust/` mirrors the Python store core. Since it was last generated, the Python
MVCC store (`system/stores/MVCC.py`) gained a durable log of its commits (one record per committed transaction that
wrote something, forced to disk before the commit takes effect), log records for the initial load, recovery by replaying
the log, group commit (`commit_transactions`), a stopped state after a failed log write, and an optional journal (off by
default); commit and abort refuse a committed transaction. `generated_rust_check` therefore fails on main. The Python
log is any queue, in practice a `DurableQueue` that writes JSON lines with checksums to a file. Queues are not ported,
and the generated Rust code may not reach files unless a person allows each line.

## Decision

Port the store side of all of it, but not the file:

- The log is a trait with the three operations the store uses (insert a record, force to disk, read all records for
  the replay); an error of the log is either a refused record (Python's `ValueError`: nothing reached the disk) or a
  failure. A log record is a struct (transaction id, commit timestamp, updated values in order, deleted ids) instead
  of a dictionary.
- The store shares the log with its caller (`Rc<RefCell<dyn Log>>`), as the Python caller creates and keeps the queue;
  giving a store a log replays it. The journal is switched on by a builder and is off by default.
- The stopped flag follows Python exactly: set before the log is called, cleared after the versions are installed,
  restored after an abort inside a group also when the abort panics. So a panic leaves the store stopped, as an
  interrupt does in Python.
- `begin_transaction` and `abort_transaction` return `Result`, as Python now raises in both. Two new error variants
  stand for `LogWriteFailedError` and for a load whose record the log refuses; a commit whose record is refused returns
  `TransactionAborted` with the log's message in its text.
- `commit_transactions` returns one outcome per transaction in order, or an error where Python raises.
- The tests get an in-memory test log that keeps the records forced to disk apart from those only buffered, can fail
  or panic on request, and can fail after writing, so that the state at the end of a forced write stays visible.
  "Crash and reopen" is a new test log with the records on disk only. All new Python tests are ported except those
  that need the indexed store (step 2), the file of a `DurableQueue`, or a value that cannot be copied or that the
  caller changes afterwards (Rust moves values); the README lists them with the reason.
- No new crate and no allowed file line.

## Consequences

**Positive:** main is green again, and the Rust port again shows the same store as Python, including write-ahead
logging, recovery and group commit, without file access in generated code.
**Negative:** begin and abort change their signature, so about 150 calls in the Rust tests and benchmark workloads
change. Rust has the log interface but no durable log of its own. A panic in a validation escapes a group, where Python
catches the error of a where clause (typed Rust predicates cannot raise one). One large merge request.

## Out of scope & deferred

- A durable file log in Rust (port of `DurableQueue`: JSON, checksums, parent chain): needs allowed lines and crates.
- New benchmark measurements, after which the report drops its note "to be measured again": own merge request, as
  measuring needs an otherwise idle machine.
- Benchmarks with a log (group commit against one-by-one commits).
- The indexed MVCC store and its log tests (step 2 of the port).

## Alternatives rejected

- Port `DurableQueue` now: two crates, allowed file lines and the queue interface first; far more than main needs.
- The store owns the log (`Box<dyn Log>`): tests could not keep a handle of their concrete log without downcasting.
- The store generic over the log type: a second type parameter in every signature.
- `begin_transaction` panics on a stopped store: Python raises an exception that callers can handle.
- Set the stopped flag only on an error: simpler, but after a panic the store would go on, unlike Python.
- Port the library now and the tests later: untested code, and the check would record the test file as current.
- Two merge requests (signature changes first, then the log): the check records the whole Python file at once, so the
  second would have nothing left to compare against; main stays red until the second anyway.

<!-- notes below: skill never overwrites past this marker -->
