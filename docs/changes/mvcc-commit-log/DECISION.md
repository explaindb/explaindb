# mvcc-commit-log — Transactional store writes one log record per commit
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/360
---
## Context

The durable queue exists as a building block, but no store uses it: no committed change survives a crash yet. The
transactional store writes journal entries for every operation (begin, update, delete, commit, abort) into a
dictionary in main memory. For durability these entries are not needed: at commit the store already holds
everything a log record must contain, namely the write set of the transaction and, per object, its
work-in-progress entry with the final value or the delete marker.

Rules settled before this step: the log is a queue; nothing uncommitted reaches the disk; the log holds exactly one
record per committed transaction, in commit order.

## Decision

- **Two things with two names.** The *log* is the durable queue and the basis of recovery. The *journal* is the
  history of a transaction, entry by entry, kept in main memory only, for understanding and debugging.
- **Log is opt-in.** The store is given a queue for its log by the caller, who creates and closes it; without one
  the store runs as before, with no file. The store knows neither a path nor a format, so any read-write queue
  works. Opt-in because the default JSON format refuses values that existing tests and examples store.
- **One record per commit.** After a successful validation and before any work-in-progress entry becomes a
  committed version, the store builds one record from the write set and the work-in-progress entries, inserts it
  into the log and flushes the log. The record is a plain JSON-compatible dictionary:
  `{"ta_id": 5, "commit_timestamp": 9, "updates": {"a": 1}, "deletes": ["b"]}`. The transaction id is its begin
  timestamp, so a record gives the interval of its transaction. Updates and deletes are kept apart so that a value
  None is not taken for a delete. A transaction that wrote nothing writes no record.
- **All records have this one form.** There is no field naming the kind of a record and no file header. The later
  record for the initial load uses the same form with transaction id 0 and commit timestamp 0.
- **Failed log write.** If inserting or flushing the record fails (a value the format cannot write, or a failed
  write), the transaction is aborted and the store raises its abort exception with the original error as its
  cause; nothing is committed. After a failed write the queue refuses further records, so every later writing
  transaction is aborted at its commit and only reading transactions still commit, until the log is opened again.
- **Journal is optional and off by default.** A switch turns the per-operation journal on. Its commit entry is
  written only after the log write succeeded. The journal is no longer flushed and no longer described as the
  place of durability.
- **Rename.** The field of the update journal entry with the misspelt name becomes `new_value`.

## Consequences

**Positive:** Committed changes of a store with a log are on disk before the commit returns. The log holds only
winners in commit order, each as one self-contained final state, which makes the later recovery a plain replay.
By default the store does less work per operation than before. Journal and log no longer share a name.

**Negative:** A value the log format refuses is noticed only at commit, not at the update. A record on disk
followed by an interruption before the commit finishes in main memory means the transaction is committed
(recovery will show it) although the caller saw no return. The initial load is not logged yet, so a store with a
log loses loaded data in a crash until the follow-up step. With the journal off by default, published benchmark
numbers of the Python store no longer match its default behaviour. The generated Rust port, already out of date,
falls further behind.

## Out of scope & deferred

- Log record for the initial load (same record form, transaction id 0 and commit timestamp 0).
- Recovery: rebuild the store by replaying the log; restore the counter to the highest commit timestamp plus one.
- File header naming the log and its version; rule until then: a file without header is version 1.
- Parameter for the data folder with the sub-folders for log and store.
- Benchmarks: measure again and regenerate the report, together with the Rust port; until then the report carries
  a note.
- Rust port of journal switch, log and durable queue.
- Binary log format, group commit, persistent store, checkpointing and pruning.
- Lecture slides 13a: check the code links after the merge.

## Alternatives rejected

- Dropping the journal entirely: the history of a transaction is wanted as an option.
- Journal on by default: costs every operation for a feature used for inspection only.
- A path instead of a queue object as parameter: the store would have to know format and location.
- A field for the kind of record: with one record form it carries no information; a file header can describe the
  file once if a second version ever appears.
- A delete as a null value among the updates: cannot be told from a value None.
- A pydantic class as record: the queue stores plain JSON values.
- Raising the raw error of a failed log write: the caller would not learn that the transaction is gone.
- Keeping the queue usable after a failed write when the file could be cut back: stop and reopen is simpler to
  state and is what large systems do.
- Splitting rename and journal switch from the log into a merge request of their own: decided to keep one.
- Benchmark workloads with the journal switched on, or measuring again now: decided to mark the report instead.

## Scope-shift 2026-12-16

The first version and its reviews changed the handling of a failed log write:

- **Two cases instead of one.** If the log refuses the record (a value its format cannot write), nothing reached
  the disk: the transaction is aborted as decided above. If forcing the record to disk fails, or the commit is
  interrupted from that point until its versions are installed, the outcome is unknown: the record may be on disk
  although the store reports a failure. Aborting would then promise something the log may contradict after a
  restart.
- **The store stops.** In the second case the commit raises an error of its own kind, and every later operation of
  the store raises it too, reads included. Only the log can tell what holds; the store has to be rebuilt from it.
  This replaces "only reading transactions still commit" above. A caller can tell a dead log from an ordinary
  conflict by the kind of error and does not retry.
- **Fits group commit.** Once several commits share one forced write, their versions are visible before the write
  and cannot be aborted any more; stopping is then the only consistent reaction.

Known limits, recorded here and not handled: a value may come back from the log with another type although it
compared equal when written (e.g. a member of an integer enumeration as a plain number); the store accepts a
value None at a write and fails when reading it, which predates this step.

<!-- notes below: skill never overwrites past this marker -->
