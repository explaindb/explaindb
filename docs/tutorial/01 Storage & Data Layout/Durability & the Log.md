# Durability & the Log

**Durability** is the D of ACID (atomicity, consistency, isolation, durability): once a transaction has committed,
its changes survive, also a crash or a power failure right after the commit. Main memory is lost in a crash, so
"committed" must mean "on disk". Writing every changed object to its place on disk at each commit would cost many
small writes at scattered places. A **log** avoids that: a file to which the database system only appends, one
record after another, and which it forces to disk when a transaction commits.

The MVCC store of this repository writes such a log and rebuilds itself from it after a crash (**recovery**); this
page describes what is written, when, why in this form, and how the store is recovered.

## In this repo

- **Implementation:**
  [`system/query_processing/queues/durable_queues.py`](../../../system/query_processing/queues/durable_queues.py)
  (the log file: a queue whose flushed entries survive a crash) and
  [`system/stores/MVCC.py`](../../../system/stores/MVCC.py) (the MVCC store; see `commit_transaction`,
  `commit_transactions`, `_log_record` and `_replay_log`).
- **Tests:**
  [`system/tests/query_processing/queues/test_durable_queues.py`](../../../system/tests/query_processing/queues/test_durable_queues.py)
  (crash, torn tail, failed writes) and the class `CommitLogTest` in
  [`system/tests/stores/test_stores_basics.py`](../../../system/tests/stores/test_stores_basics.py) (one record per
  commit, failure cases, group commit) and the class `RecoveryTest` in the same file (crash and recovery).
- **Design records:** [`docs/changes/durable-queue/DECISION.md`](../../changes/durable-queue/DECISION.md),
  [`docs/changes/mvcc-commit-log/DECISION.md`](../../changes/mvcc-commit-log/DECISION.md),
  [`docs/changes/initial-load-log-record/DECISION.md`](../../changes/initial-load-log-record/DECISION.md),
  [`docs/changes/recovery/DECISION.md`](../../changes/recovery/DECISION.md),
  [`docs/changes/group-commit/DECISION.md`](../../changes/group-commit/DECISION.md) and
  [`docs/changes/log-record-chain/DECISION.md`](../../changes/log-record-chain/DECISION.md).
- **Notebook:** none yet.

## The ground rule: nothing uncommitted reaches the disk

The MVCC store keeps the changes of a running transaction in **work-in-progress entries** in main memory, beside
the committed versions (see [MVCC & Versioned Stores](<MVCC & Versioned Stores.md>)). They overwrite nothing. So
the store can follow a simple rule: only what is committed is ever written to disk.

Two things follow. There is nothing on disk that would have to be taken back after a crash, so no undo is needed.
And the log only has to say what was loaded at the start, which transactions committed and what they changed.

## One log record per commit

When a transaction commits, the store already holds everything the log needs: the **write set** of the transaction
(the ids of the objects it changed) and, for each of them, the work-in-progress entry with its final value or its
delete marker. From these it builds **one record**:

```json
{"ta_id": 5, "commit_timestamp": 9, "updates": {"a": 1}, "deletes": ["b"]}
```

- `ta_id` is the id of the transaction, which is its begin timestamp; together with `commit_timestamp` the record
  gives the interval during which the transaction ran.
- `updates` holds the final value of every object the transaction inserted or changed. If it changed an object
  several times, only the last value is logged.
- `deletes` lists the objects it deleted. They are kept apart from the updates, so that a value `null` is not
  taken for a delete.

A transaction that only read writes no record, and neither does one that was aborted. Apart from the records of the
initial load (see below), the log therefore holds exactly the committed transactions that changed something, in the
order of their commits.

## The commit, step by step

```
1. validate the transaction                 fails: the transaction is aborted
2. build the log record, append it to
   the log and force the log to disk        from here on the transaction is committed
3. turn the work-in-progress entries
   into committed versions
```

The order of steps 2 and 3 is **write-ahead logging (WAL)** in its simplest form: the log record is on disk before
the store changes. If the system crashes between the two steps, the record tells that the transaction committed.

## The initial load

Without autocommit, `put` and `bulkload` load the initial state before the first transaction begins; no transaction
is involved. With a log, each such call writes one record of the same form, with transaction id 0 and commit
timestamp 0, and forces it to disk before the objects are loaded:

```json
{"ta_id": 0, "commit_timestamp": 0, "updates": {"a": 1, "b": 2}, "deletes": []}
```

A `put` writes a record with its one object, a `bulkload` one record with all its objects. Each record costs one
forced write, so `bulkload` is the path for loading much data. With a log, a bulk load loads all objects or none:
an object id that exists already or occurs twice, or a value the log refuses, loads nothing and writes no record.
Without a log, an error ends the load and keeps the objects loaded before. A failed write of the record stops the
store, as a failed commit does (see below); an empty bulk load writes no record.

## The log file

The log is a queue: entries are appended at the end and read from the start. Each record is one line of JSON,
wrapped with its checksum (`crc`, for cyclic redundancy check) and the checksum of the line before (`parent`):

```
{"crc": 4181998041, "parent": 0, "record": {"ta_id": 1, "commit_timestamp": 2, "updates": {"a": 1, "b": 2}, "deletes": []}}
{"crc": 2461952227, "parent": 4181998041, "record": {"ta_id": 3, "commit_timestamp": 4, "updates": {"a": 10}, "deletes": ["b"]}}
```

A crash while a record is being written leaves an incomplete last line. When the file is opened again, the
missing line ending or the checksum shows it. What happens then depends on a marker file with the added ending
`.lock`, which lies beside the log for as long as the queue is open:

- The marker is still there: the log was not closed, so there was a crash. The damaged last line is cut off; its
  transaction never committed.
- The marker is gone: the log was closed properly, so a crash cannot explain the damage. Opening fails with an
  error and the file stays as it is.

A damaged line that is followed by further lines is never cut off; opening fails in both cases.

Appending is not enough: the operating system first keeps written data in its own memory. A **flush** of the queue
forces it to disk with the system call `fsync`. On macOS, `fsync` leaves the data in the write cache of the drive,
so the queue there uses the stronger and slower `F_FULLFSYNC` by default; the parameter `full_sync` of
`DurableQueue` switches back to `fsync`.

### A chain of records

The checksum of a line is computed over its record **and** `parent`, so it depends on all lines before it. Git does the
same: a commit contains the hash of its parent. This matters because every line can be valid by itself while the file
as a whole is wrong. Suppose the line of transaction 3 above is lost and a later line is still there: replaying the
log would silently bring `b` back, although its delete was committed. With the chain, the later line names a
predecessor that is not there.

When the file is opened, the queue checks that every line names the checksum of the line before, and 0 in the first
line. If a line is missing, moved, repeated or comes from another log, opening fails and the file stays as it is, even
after a crash: an interrupted write leaves half a line, never a complete line with the wrong predecessor.

The chain has two limits:

- Lines missing at the **end** are not noticed, as no later line names them. Git has the branch pointer for this,
  which names the newest commit; the log has nothing like it.
- It guards against accidents, not against intent: whoever changes the log on purpose can compute all checksums again.

## Using it

The log is opt-in. The caller creates the queue, hands it to the store and closes it at the end:

```python
from system.query_processing.queues.durable_queues import DurableQueue
from system.stores.MVCC import TransactionalKeyValueStore

log = DurableQueue("data/log/log-000001.jsonl")
store = TransactionalKeyValueStore(log=log)

t1 = store.begin_transaction()
store.update_object("a", 1, t1)
store.update_object("b", 2, t1)
store.commit_transaction(t1)        # appends one record and forces it to disk

t3 = store.begin_transaction()
store.update_object("a", 10, t3)
store.delete_object("b", t3)
store.commit_transaction(t3)

for record in log:
    print(record)
log.close()
```

This prints the two records shown above, without `crc` and `parent`. Run the snippet a second time and the store first
recovers from the file (see [Recovery](#recovery)): it starts with `a` = 10 and `b` deleted, and its counter goes on
after the timestamps in the file. The two transactions then get the ids 5 and 7 and the commit timestamps 6 and 8,
and the snippet prints four records, the two from before and two new ones; remove the file to start anew. Without a
`log` the store keeps everything in main memory only, as before.

The default format of the queue accepts the values JSON can represent: numbers, strings, booleans, `None`, lists,
and dictionaries with string keys, also nested. Other values are refused when the transaction commits or when the
initial state is loaded: an object of a class of its own, a tuple, a dictionary with other keys than strings, and the
numbers NaN and infinity. A value whose class extends one of the accepted types, e.g. a member of an integer
enumeration or an `OrderedDict`, is accepted and logged as the plain value, so its class is lost in the log.

Beyond JSON, the format accepts a finite `decimal.Decimal` and a `datetime.date`, the types of prices and dates in
TPC-H. They must be of exactly these types: a `datetime`, or a Decimal that is NaN or infinite, is refused. The log
writes them as small tagged objects that keep every digit, so `Decimal("17.00")` comes back as `17.00`, not as `17`:

```json
{"l_quantity": {"$decimal": "17.00"}, "l_shipdate": {"$date": "1996-03-13"}}
```

A dictionary of your own with a single key that starts with `$` could be taken for such a tag, so the log writes its
key with one more `$` (`{"$x": 1}` becomes `{"$$x": 1}`) and removes it again when reading. If you change a line by
hand, keep the tags and the extra `$` as they are; a tag that is not written exactly so is read as a damaged
record.

## When the log cannot be written

Two cases are told apart. They only arise when a record is written, i.e. in a store with a log, at the commit of a
transaction that changed something or at a load of the initial state. They are described here for a commit. A load
follows the same rules with two differences: a refused record raises the `ValueError` of the log, as there is no
transaction to abort; and a load fills the indexes after its record is on disk, so an index that cannot store a value
also stops the store, and the error of the index is passed on.

- **The log refuses the record** (a value its format cannot write). Nothing reached the disk. The transaction is
  aborted, `commit_transaction` raises `TransactionAbortedException`, and the store goes on.
- **Anything else goes wrong** from the moment the record is handed to the log until the committed versions are in
  place. Either writing the record or forcing it to disk fails; then `commit_transaction` raises
  `LogWriteFailedError`. Or the commit is interrupted, e.g. from the keyboard; then the interrupt itself is passed
  on.

In the second case the record may be on disk although the commit did not finish, so reporting an abort could be
wrong: after a restart the log might show the transaction as committed. The store does not try to find out. It
**stops**: from then on it refuses every operation on transactions, objects and indexes, with a
`LogWriteFailedError` wherever the operation would otherwise be allowed. Only the log can tell what holds.

## Log and journal

Besides the log, the store can keep a **journal**: with `record_journal=True` it notes every begin, update, delete,
commit and abort of every transaction, also of those that are aborted. The journal lives in main memory only and
is off by default. It is a tool to follow what a transaction did, not a means of durability.

| | Log | Journal |
|---|---|---|
| Purpose | durability | following the history of a transaction |
| Written | once, at commit or at a load of the initial state | at every begin, update, delete, commit and abort |
| Holds | the initial load and committed transactions that changed something | every transaction, also aborted ones |
| Lives | in a file, forced to disk | in main memory |
| Default | off (`log=None`) | off (`record_journal=False`) |

## Recovery

After a crash, main memory is lost and the log is all that is left. A store created on a log that holds records
recovers from it in its constructor, before anything else can happen. It reads the records from the start, in file
order, and applies each one:

- every object under `updates` gets a committed version with the value of the record, every object under
  `deletes` a committed delete marker; both get the commit timestamp of the record as start timestamp;
- a record with commit timestamp 0 loads the initial state, as `put` and `bulkload` did.

That is a single pass, with no undo: the log holds only the initial load and committed transactions, each as its
final state, in commit order, so there is nothing to take back and nothing to sort. The field `ta_id` is not needed for the replay. The
versions are written into main memory directly, not through `put` or the transactional operations, which would
write the records again and give them new timestamps.

Afterwards the counter for transaction ids and commit timestamps is the highest commit timestamp in the log plus
one, so that new ids and timestamps are greater than all in the log. If the log holds only records of the initial
load, the counter stays at 1 and the load phase is still open. No transaction runs across a crash: the transaction
dictionary, the trace of committed transactions and the journal start empty. Indexes live in main memory only; create
them again after recovery, and creating an index indexes every version already in the store.

To recover, open the file again with a **new** queue and create a **new** store on it:

```python
log = DurableQueue("data/log/log-000001.jsonl")   # cuts off a torn tail left by the crash
store = TransactionalKeyValueStore(log=log)        # replays the records of the file
```

The new queue matters: opening the file cuts off a torn tail (see [The log file](#the-log-file)) and checks
[the chain of records](#a-chain-of-records), so that a log with a missing record is never replayed; and a queue still
in use would also return records it has not forced to disk yet. The store does not check this.

## What this buys, and what it costs

Because the log holds only the initial load and committed transactions, each record as one final state, in commit
order, recovery is a single pass: read the records from the start and apply them. A textbook recovery algorithm
such as ARIES (Algorithms for Recovery and Isolation Exploiting Semantics; Mohan et al., ACM Transactions on Database
Systems, 1992) has to do more, because it allows changes of uncommitted transactions on disk: it logs every operation,
finds out after a crash which transactions did not commit, and undoes their changes.

The price of the ground rule: everything a transaction changed stays in main memory until it commits, so a
transaction cannot change more than fits there. And each call of `commit_transaction` forces the log to disk by
itself, which costs milliseconds. Real systems therefore let several transactions share one forced write (**group
commit**).

## Group commit

`commit_transactions` commits several transactions in the given order and forces the log to disk once for all of
them:

```python
outcomes = store.commit_transactions([t1, t2, t3])   # one forced write for the whole group
# {t1: None, t2: None, t3: TransactionAbortedException(...)}: None means committed
```

For each transaction in turn, the store validates it, hands its record to the log without forcing it, and installs
its versions, so that the next transaction of the group is validated against it. A transaction that fails
validation, whose validation raises an error, or whose record the log refuses, is aborted alone; the others go on.
After the last one, the log is forced to disk once. When the call returns, every transaction reported as committed
is durable, as after `commit_transaction`. Within the call the versions are in place before their records are on
disk; nobody can see this, as the store runs one call at a time and the call returns only after the forced write.
If the forced write fails, the store stops, as for a single commit.

This call is the shared forced write of group commit. Collecting transactions that arrive one after another and
committing them together when a page of log records is full or a timeout has passed is a later component.

## Not implemented yet

- Collecting commit requests into a group (page full, timeout).
- A persistent store besides the log, and with it checkpoints that shorten the log: recovery replays the whole log
  each time.

## Try it

Run the snippet of the section "Using it" and open the log file in a text editor. Then read `CommitLogTest` in
`test_stores_basics.py`: each test states one rule of this page (commit order, no record for a read-only
transaction, the two failure cases, group commit) and checks it against the file. `RecoveryTest` in the same
file simulates crashes and checks what a recovered store holds.
