# durable-queue — Durable queue as the file of the log
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/359
---
## Context

The transactional store keeps its journal in a Python dictionary, and flushing it does nothing, so no committed
change survives a crash. The lecture (slide sets 13a to 13c) teaches a log file that is written sequentially and
forced to disk on commit. The first step towards durability is a building block that can do exactly that; the
transactional store itself is being fixed in parallel and must not be touched by this step.

Discussing the interfaces led to three rules for the log of this system:

- The log is a queue: append at the end, flush, read from the start in order. Access by key is not needed for
  recovery; a grouping by transaction can always be recomputed from the records.
- Nothing uncommitted ever reaches the disk, neither in the log nor in the store. This is possible because
  uncommitted changes live only in the work-in-progress entries in main memory and overwrite nothing, so there is
  nothing to undo.
- The log therefore holds exactly one record per committed transaction, in commit order: the commit timestamp and,
  per changed object, the final new value or a delete marker.

## Decision

Add a durable queue beside the existing external queue, with the same read-write queue interface. The external
queue stays as it is, because external sorting needs its temporary file and no forced writes.

- **Writing.** An inserted entry is encoded at once, so an entry that cannot be written is refused at the insert
  and the queue stays unchanged. The encoded record waits in a write buffer. A flush writes the buffer in insert
  order and forces it to disk. When the buffer is full, an insert flushes first, as the external queue does.
- **Failed flush.** If writing or forcing to disk fails, the file is cut back to its previous length and the queue
  becomes unusable: every further insert or flush raises. Otherwise the record of a transaction that was reported
  as failed would stay buffered and reach the disk with the next commit.
- **Reading.** Iteration returns all records in insert order, first from the file, then from the write buffer,
  without forcing a flush. Flushed records are not kept in main memory. The queue remembers how far it has read
  and returns to that place before each read step, so inserts and flushes between two reads do not disturb it.
- **Opening an existing file.** The file is scanned once. An incomplete last record (the result of a crash during
  a write) is cut off and the number of cut bytes is reported. An invalid record that is followed by more bytes
  raises an error and nothing is cut; a person has to look at the file.
- **Closing** does not flush, so that a test can simulate a crash. Removing entries from the front is not
  supported, as in the external queue.
- **Format as a strategy.** How a record is framed, written and read back is decided by a format object given to
  the queue; the format also decides what counts as a torn tail and what as corruption. The default writes one
  JSON object per line, readable in an editor, of the form `{"crc": ..., "record": {...}}`: the checksum is
  computed over exactly the bytes of the record part as written. The checksum is on by default and can be switched
  off, e.g. to edit a log by hand in a demonstration. The JSON format accepts plain JSON values and pydantic models
  of classes named by the caller, and refuses any value that does not come back equal after encoding and decoding.
- **Location of the data.** The queue is given its path and creates missing folders; it has no default location
  of its own. The intended layout, to be set up by whoever creates the log, is a folder `data/` at the root of the
  repository with `data/log/` and `data/store/`, both configurable, also separately, so that log and store can be
  placed on different devices. Log files are numbered (`log-000001.jsonl`) to prepare segment files. `data/` is
  ignored by git; tests only write to temporary folders.

## Consequences

**Positive:** Committed records survive a crash once flushed. The log file can be read line by line by students
and by a later Rust port. Recovery will be a single pass that reapplies records in file order: no losers, no
undo, no cleanup, no reordering by commit timestamp. The interface is the one students know from external
sorting.

**Negative:** The log of a transaction stays in main memory until it commits, and a commit writes it as one piece.
The scheme only holds while the store never writes uncommitted versions to disk. Without a checksum per record a
changed character is not detected; with it, a line edited by hand is rejected. An invalid record in the middle of
the file stops opening and needs manual repair. A damaged record at the very end cannot be told from a torn tail
and is cut. A newly created file is only durable once its folder is synced as well, which is not done. Two queues
opened on the same file mix their records.

## Out of scope & deferred

- Binary format: length, CRC32 and pickled entry per record; a tail filled with zero bytes counts as a torn tail.
- Transactional store: write one record per commit and flush it before the work-in-progress entries become
  committed versions; drop the journal entries written per operation. The persistent log is opt-in there, the
  in-memory variant stays the default, because existing tests store values the JSON format refuses.
- Initial load: loading data before the first transaction does not pass through a commit and must write a log
  record of its own (commit timestamp 0), or the loaded data is lost after a crash.
- Recovery: rebuild the store by reapplying the records in order; restore the counter for transaction ids and
  commit timestamps to the highest commit timestamp plus one.
- Parameter for the data folder with the defaults `log/` and `store/`, resolved against the root of the repository.
- Persistent store that writes only committed versions; the log record of a transaction is durable before any of
  its versions is written to the store.
- Checkpointing and pruning: discard everything before a record position, with segment files.
- Group commit: one forced write for the records of several transactions, keeping commit order.

## Alternatives rejected

- Log as a key-value store with the transaction id as key: the key adds no ability recovery needs, flushing one
  key cannot mean what the interface promises in a sequential file, and deletes would have to be switched off.
- Key-value store on top of the queue as a buffer per transaction: that buffer exists already as the
  work-in-progress entries of the store.
- Writing every operation to the log at once: puts uncommitted changes on disk and requires handling of losers.
- Extending the external queue itself: external sorting relies on its temporary file and on not forcing writes.
- Pickle as the only format: not readable for students and not readable from Rust.
- Forcing to disk on every insert: hides the difference between written and flushed.
- Continuing to use the queue after a failed flush: would let the record of a failed commit reach the disk later.

## Scope-shift 2026-12-16

The first version and its review changed four points of the decision above:

- **Plain JSON values only.** The JSON format no longer accepts pydantic models and takes no list of classes. A
  caller turns its own objects into dictionaries and back. A file can then be opened without knowing how it was
  written, and stays readable for a Rust port. For the same reason a checksum is verified when a line has one and
  a line without one is accepted; the switch only decides what is written.
- **Marker file instead of guessing.** While a queue is open, a marker file with the added ending `.lock` lies
  beside its file; closing removes it. A marker found when opening means the queue was not closed, i.e. a crash,
  and the queue reports this. A torn tail is cut off only then; a torn tail after a clean close is an error and
  the file stays unchanged. The marker is not a lock: one open queue per file is assumed and documented, as code
  that only guards against careless use is not wanted. Closing still does not flush.
- **Writes bypass Python's file buffer.** Otherwise bytes of a failed flush could stay in that buffer and reach
  the file later. After a failed flush the entries of the write buffer are dropped as well.
- **Forced writes on macOS.** There the usual call leaves the data in the write cache of the drive. By default a
  flush on macOS also empties that cache, which is much slower; an option switches back to the usual call.

<!-- notes below: skill never overwrites past this marker -->
