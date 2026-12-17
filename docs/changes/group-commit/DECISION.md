# group-commit — Several transactions commit with one forced write
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/362
---
## Context

Since the commit log, every commit of a store with a log forces the log to disk by itself. A forced write costs
milliseconds, so with many small transactions it decides the running time. Real systems let several commits share
one forced write (group commit): the records of the waiting transactions are written together, and each
transaction is informed afterwards.

The contract of commit must hold: when a commit is reported, its record is on disk. A first idea, to let the commit
return at once and force the log later, breaks this contract; that is asynchronous commit, not group commit. In a
real system the transactions of a group wait in their sessions. This store runs one call at a time: while one
commit waits for its forced write, no second commit can arrive, so a group can never form inside single commits.

## Decision

Group commit is one call that commits several transactions and returns only when all their records are on disk.

- **One call for the group.** A new operation of the transactional store takes the ids of several transactions,
  commits them in the given order and reports for each whether it committed or was aborted, and why. A transaction
  reported as committed is durable when the call returns. The commit of a single transaction stays as it is.
- **Inside the call.** For each transaction in order: take its commit timestamp, validate it, hand its log record
  to the log (buffered, not forced yet), and turn its work-in-progress entries into committed versions, so that the
  next transaction of the group is validated against it. After the last one: one forced write for all records.
  Journal entries for the commits, if the journal is kept, follow after the forced write.
- **Versions before the forced write.** Within the call the versions are in place before the records are on disk.
  This is not observable: the store runs one call at a time, and the call returns only after the forced write.
- **A transaction that cannot commit** (failed validation, or a value the log refuses) is aborted alone; the rest
  of the group goes on.
- **Failed forced write.** As for a single commit, the store stops: the versions of the group are in place and
  cannot be taken back, and whether the records are on disk is unknown. No outcome is reported for the group.
- **Who forms the group** is not the store's business. The caller hands over the transactions that are ready to
  commit.

## Consequences

**Positive:** n commits cost one forced write, measurable against n single commits. The contract of commit is
untouched. The step shows the sentence of the lecture directly: write the data of several transactions with one
operation, then inform them all. No change to the durable queue.

**Negative:** The caller has to collect the transactions; nothing in the store waits or groups by itself, so the
triggers of real systems (page full, timeout) are not shown yet. A failed forced write now leaves a whole group in
the unknown state. The code that installs the versions of a transaction is shared by two paths with different
order (single commit: disk first; group: versions first).

## Out of scope & deferred

- A component on top that collects commit requests and commits the group when a page of log records is full or a
  timeout has passed, informing each transaction by a callback; a request is not a commit, the callback is. A real
  timeout needs a timer or a thread.
- True waiting, with transactions as coroutines or threads.
- A measurement of single versus group commit in the benchmarks or in a notebook.
- Binary log format, a notebook on recovery, Rust port with new benchmarks.

## Alternatives rejected

- A commit that returns before the forced write, with a later call that forces the log and names the durable
  transactions: breaks the contract of commit.
- A counter in the store that forces the log at every n-th commit: the same breach for the commits in between.
- Letting the queue flush by itself when its buffer is full: the store would not know which transactions became
  durable.
- Delaying the visibility of the versions until the forced write by waiting: impossible with one call at a time.

## Scope-shift 2026-12-17

Decision of the lecturer: an ordinary error in the handling of one transaction of a group aborts only that
transaction. Before, such an error was passed on to the caller and only documented: the transactions earlier in
the group had their versions installed but got no outcome, and with a log the store stayed stopped.

- **Which errors.** An error that is a subclass of `Exception` and is raised before the log record of the
  transaction is handed to the log, i.e. while the transaction is validated or its record is built. Example: the
  validation evaluates a where clause on a version installed earlier in the group, and the object lacks the
  attribute.
- **What happens.** The transaction is aborted alone, as for a failed validation. Its outcome is a
  `TransactionAbortedException` with the original error as its cause. The rest of the group goes on, the one forced
  write happens, and the committed transactions get their outcomes and their journal entries. The store is not
  stopped because of this.
- **Unchanged.** The store still stops if the log itself fails (it cannot take a record for another reason than a
  refused value, or the forced write fails), or if the call is interrupted or an error is raised (e.g. while the
  versions are installed) after a record was handed to the log. Without a record in the log, the store goes on in
  these cases. The commit of a single transaction still passes on an error raised by the validation. Careless input
  (a duplicate, unknown or already committed id) is still not checked in advance.

<!-- notes below: skill never overwrites past this marker -->
