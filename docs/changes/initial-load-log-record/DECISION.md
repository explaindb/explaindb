# initial-load-log-record — The initial load writes a log record
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/364
---
## Context

Without autocommit, `put` and `bulkload` load the initial state before the first transaction begins: the versions
get the timestamp 0 and no transaction is involved, so no commit writes a record. A store with a log therefore loses
the loaded data in a crash, and recovery, the next step, would rebuild a store without it. The decision record of
the commit log already fixed the form: the same record form as a commit, with transaction id 0 and commit
timestamp 0.

## Decision

Each load call writes one log record and forces it to disk before the loaded versions are installed.

- **One record per call.** `put` writes a record with its one object, `bulkload` one record with all its objects:
  `{"ta_id": 0, "commit_timestamp": 0, "updates": {...}, "deletes": []}`. A bulk load costs one forced write; a
  `put` costs one forced write per object, so `bulkload` is the path for loading much data. An empty `bulkload`
  writes no record.
- **Order, as in a commit.** The call is refused if the store is stopped. Every id is checked first (new, and not
  twice in the same call: KeyError, nothing written). Every value is copied, and the record is built from the
  copies. The record is handed to the log and forced to disk; only then are the copies installed.
- **Failures.** A value the log refuses (ValueError) loads nothing, and the ValueError is passed on; the store goes
  on. Any other failure from handing over the record until all versions are installed (a failed write or forced
  write, an interrupt, an error while installing or indexing) stops the store, as a failed commit does.
- **A stopped store refuses the load.** `put`, `bulkload` and `get` of the load phase are refused once the store is
  stopped; until now only a commit could stop the store, and after a commit the load phase is over.
- **All or nothing with a log.** With a log, a bulk load either loads every object or none, as its one record says.
  Without a log, the load phase keeps its behaviour: an error ends the load and keeps the objects loaded before.
- **Autocommit is unchanged:** there, `put` and `bulkload` run as transactions and their commits write the records.

## Consequences

**Positive:** The loaded data survives a crash; recovery can rebuild the whole store from the log. One record per
bulk load keeps the load all or nothing and needs no cleanup after an error.

**Negative:** Whether a failing bulk load keeps a prefix depends on whether the store has a log. A bulk load becomes
one long line of the log; encoding and checking it briefly needs a few times the size of the data in memory. A
`put` with a log is slow (one forced write each). An error while installing or indexing after the forced write
stops the store although the record is on disk. With the JSON format of the log this is rare but possible: the log
accepts an instance of a subclass of `dict` and ignores its attributes; if an indexed attribute holds a list,
indexing raises TypeError, as a list cannot be hashed.

## Out of scope & deferred

- Recovery (next step, stacked on this one).
- A private helper shared by commit, load and group commit for "hand over, force, stop on failure", once group
  commit is on main.
- A format of the log that writes objects with attributes.

## Alternatives rejected

- One record per loaded object: a bulk load would need either one forced write per object or versions installed
  before their records are forced, with a partial flush after an error.
- A bulk load as a loop of `put`: one forced write per object, tens of milliseconds each with the full sync of
  macOS.
- Checking the ids only while installing: a record could reach the disk for an object that is then not loaded,
  and recovery would find two versions with timestamp 0.

<!-- notes below: skill never overwrites past this marker -->
