# recovery — Rebuild the store from its log
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/366
---
## Context

The MVCC store writes one record per committed transaction and one per load call, forces it to disk before the
change takes effect in main memory, and never writes anything uncommitted. After a crash main memory is lost; the
log is all that is left. The decision records of the durable queue and of the commit log planned recovery as a
single pass that replays the records in file order, with no undo, and that sets the counter for transaction ids
and commit timestamps to the highest commit timestamp plus one.

## Decision

Creating a store on a log that holds records recovers it.

- **When.** The store replays the log in its constructor, before anything else can happen. A store given a log with
  records that did not replay them would append records whose ids and timestamps repeat those in the file.
- **How.** Each record, in file order: every object under `updates` gets a committed version with the value and the
  record's commit timestamp as its start timestamp, every object under `deletes` a committed delete marker; a
  record with commit timestamp 0 loads the initial state. The versions are written into main memory directly, not
  through the operations of the store, so no record is written again and the indexed store indexes nothing yet.
  The field `ta_id` is not needed for the replay.
- **Afterwards.** The counter is the highest commit timestamp plus one, if a record has a commit timestamp above 0;
  otherwise it stays at 1, so the load phase is still open after a crash that happened before any commit. The
  transaction dictionary, the trace of committed transactions and the journal start empty: no transaction runs
  across a crash, and validation only looks at transactions committed after the begin of a new one, i.e. after
  recovery.
- **Indexes** live in main memory and are created again after recovery; creating an index indexes every version
  already in the store.
- **Recovery means a new queue and a new store.** The file is opened again with a new queue, which cuts off a torn
  tail after a crash, and a new store is created on it. A queue still in use would also return records it has not
  forced to disk yet. This is documented, not checked.

## Consequences

**Positive:** A store with a log survives a crash: everything committed or loaded before is back. The replay is a
few lines that students can follow, and it shows why the ground rules (only committed changes on disk, one final
state per transaction, commit order) make recovery simple.

**Negative:** Recovery replays the whole log each time; nothing shortens it yet. Entries that an aborted insert left
without any version do not come back, so `delete_object` on such an id raises KeyError after recovery. Index
lookups after recovery cannot be tested with the JSON format of the log, which writes no objects with attributes.

## Out of scope & deferred

- Checkpoints and a persistent store that shorten the log.
- A recovery scenario in the commit log playground.
- Group commit and recovery together: records of a group are written in commit order, which a test confirms once
  both are on main.
- A format of the log that writes objects with attributes.

## Alternatives rejected

- An explicit method `recover()`: a store created on a non-empty log without calling it would write records with
  repeated ids and timestamps.
- Replaying through `put` and the transactional operations: they would write the records again and give new
  timestamps.
- A hook for the indexed store to index replayed versions: its indexes do not exist yet while the base class is
  constructed, and creating an index indexes existing versions anyway.

<!-- notes below: skill never overwrites past this marker -->
