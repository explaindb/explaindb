#
#    This is ExplainDB, educational database systems materials.
#
#    Copyright (C) 2026 Prof. Dr. Jens Dittrich, Saarland University
#
#    This program is free software: you can redistribute it and/or modify
#    it under the terms of the GNU Affero General Public License as
#    published by the Free Software Foundation, either version 3 of the
#    License, or (at your option) any later version.
#
#    This program is distributed in the hope that it will be useful,
#    but WITHOUT ANY WARRANTY; without even the implied warranty of
#    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#    GNU Affero General Public License for more details.
#
#    You should have received a copy of the GNU Affero General Public License
#    along with this program.  If not, see <https://www.gnu.org/licenses/>.
#
#

"""Multi-version concurrency control transactional key-value store, with an optional durable log of its commits
and an optional journal of the operations of each transaction."""

from __future__ import annotations

import copy
import hashlib
import pprint
from abc import ABC
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterator, Literal, cast

from pydantic import BaseModel

from system.indexes.indexes import PythonDictionaryIndex
from system.interfaces.indexing.Index import KeyValueStore
from system.interfaces.queues import ReadWriteQueue
from system.interfaces.stores import ACIDStore
from system.query_processing.predicates import Clause
from system.stores.VersionedKeyValueStore import HashableDict, VersionedKeyValueStore

# the isolation levels the store supports:
IsolationLevel = Literal["serializable", "snapshot isolation"]
ISOLATION_LEVELS: tuple[IsolationLevel, ...] = ("serializable", "snapshot isolation")


class TransactionAbortedException(Exception):
    """An exception that is raised when a transaction is aborted by the store."""


class DuplicateKeyError(KeyError):
    """Raised by :meth:`TransactionalKeyValueStore.insert_object` for an object id the transaction sees already."""


class LogWriteFailedError(Exception):
    """An exception that is raised when the log record of a committing transaction or of a load of the initial state
    could not be forced to disk, so that it is unknown whether the transaction committed or the objects were loaded,
    and by the operations of the store from then on (see :class:`TransactionalKeyValueStore`).
    """


class JournalEntry(ABC, BaseModel):
    """An abstract class for journal entries."""

    # the transaction id of the transaction that created this journal entry
    # note: depending on how these journal entries are used, this might be redundant:
    TA_id: int


class Begin(JournalEntry):
    """A journal entry marking the start of a transaction."""


class Commit(JournalEntry):
    """A journal entry marking the commit of a transaction, recording its commit timestamp."""

    # the timestamp at which the transaction committed
    commit_timestamp: int


class Abort(JournalEntry):
    """A journal entry marking the abort of a transaction."""


class Update[Key, Value](JournalEntry):
    """A journal entry for an update operation."""

    # the object id of the object that was updated
    object_id: Key

    # the new value object
    new_value: Value


class Delete[Key](JournalEntry):
    """A journal entry for a delete operation."""

    # the object id of the object that was deleted
    object_id: Key


class TransactionalKeyValueStore(VersionedKeyValueStore, ACIDStore):
    """A fully transactional versioned key-value store using multi-version concurrency control (MVCC).

    A typical key-value store is transactional only for a single key, i.e. each insert, update or delete of one
    key is atomic. This store goes further: a transaction may read and write many keys, and all its writes become
    visible together at its commit or not at all.

    The store supports two isolation levels, chosen in ``__init__``. In both, a transaction reads the snapshot of its
    begin plus its own writes (snapshot read). In both, a transaction that writes an object which another transaction
    is still writing (not yet committed) is aborted. In addition:

    - serializable (default): at the commit of a transaction that wrote something, the store checks whether a
      transaction that committed in the meantime changed something it read; if so, it is aborted. The write skew
      anomaly is detected and avoided.
    - snapshot isolation: reads are not checked. Instead, a transaction that writes an object is aborted at once if
      another transaction changed that object and committed after the writer began. Together with the rule above,
      this means: if two concurrent transactions write the same object, the one that writes second is aborted at
      once ("first updater wins"). Lost updates cannot happen, but write skew can.

    Note: a blind write (one that does not read the object first) to an object that another transaction changed and
    committed since the writer began is aborted under snapshot isolation, but can commit under serializable. The
    tutorial page "MVCC & Versioned Stores" explains write skew and shows both schedules.

    The operations without a transaction id (put, bulkload, get, delete) depend on the switch ``autocommit``, chosen
    in ``__init__``, as in SQL:

    - autocommit off (default): before the first transaction begins (also one that is aborted later), put, bulkload
      and get load and inspect the initial state; its versions get the start timestamp 0, so every transaction sees
      them, and no transaction id is used up. Afterwards these operations raise RuntimeError; delete always does.
    - autocommit on: each of these operations runs as a transaction of its own (begin, operation, commit), like a
      statement outside an explicit transaction in SQL. Explicit transactions can still be used.

    The transactional operations read_objects, update_object and delete_object accept the transaction id None, passed
    explicitly: without autocommit, they then raise RuntimeError; with autocommit, they run as a transaction of their
    own and otherwise do the same as with an explicit id. So the writes and deletes follow different rules: put only
    inserts (KeyError if the object is visible), while update_object inserts or overwrites; delete raises KeyError if
    the object is not visible, while delete_object raises KeyError only for an object id the store has no entry for
    (an aborted insert leaves an empty entry) and writes another delete marker on an object deleted already.

    Log and journal are two different things, both optional and chosen in ``__init__``:

    - The log makes commits durable. Given a queue as ``log``, the store appends one record for every committed
      transaction that wrote something and forces it to disk before the commit takes effect (write-ahead logging);
      see :meth:`commit_transaction` and :meth:`_log_record`; :meth:`commit_transactions` commits several
      transactions with one forced write (group commit). Nothing of an uncommitted transaction is ever written
      to the log. Without autocommit, each put and bulkload of the initial state writes one record with transaction
      id 0 and commit timestamp 0 and forces it to disk before it loads its objects (see
      :meth:`_load_with_log_record`): a put costs one forced write, so bulkload is the path for loading much data.
      Creating a store on a log that holds records recovers it (see :meth:`_replay_log`): the store replays the
      records, so everything committed or loaded before is back. To recover after a crash, open the file again
      with a new queue, which cuts off a torn tail, and create a new store on it; a queue still in use would also
      return records not forced to disk yet. Indexes live in main memory and are created again afterwards.
    - The journal is the history of every transaction in main memory, for understanding and debugging: with
      ``record_journal``, each begin, update, delete, commit and abort adds a :class:`JournalEntry` to ``journal``
      under the id of its transaction. It is never written to disk.

    If the log record of a commit cannot be forced to disk, or the commit is interrupted after that point, it is
    unknown whether the transaction committed: its record may be on disk although main memory does not hold its
    versions. For a group (:meth:`commit_transactions`) it is the other way round: main memory holds the versions,
    but their records may not be on disk. The store then stops: the commit raises :class:`LogWriteFailedError`, and
    so does every operation afterwards that begins, commits or aborts a transaction, reads or writes objects, or
    creates or drops an index. The calls of put, bulkload, get and delete that are refused without autocommit anyway
    (see above) raise RuntimeError, also on a stopped store. Only the log can tell what holds; the store has to be
    rebuilt from it. The same holds for the record of a put or bulkload of the initial state.
    """

    @dataclass
    class TDEntry:
        """Entries used for the transaction dictionary."""

        # the recorded reads of the transaction (see collect_read_clause in read_objects; equal reads are kept once),
        # each as {"where_clause": <where clause>, "checksum": <checksum>, "prefix": <prefix>} (the checksum is None
        # unless the store uses brute force validation; the prefix is "" for a read of all objects):
        read_clauses: set[HashableDict]

        # a set of object_ids of objects that were modified by the transaction:
        write_set: set[str]

        # the timestamp when the transaction was committed, None if the transaction is still ongoing:
        committed_timestamp: int | None

        # the index of the last committed transaction in the committed transactions trace when the transaction started:
        last_committed_TA_index_in_TA_trace: int

        # the object ids the transaction read or inserted one by one (read_object, insert_object), also those it
        # found absent; not those its own writes answered:
        read_ids: set[str] = field(default_factory=set[str])

    def __init__(
        self,
        use_brute_force_validation: bool = False,
        persistence_layer: KeyValueStore | None = None,
        isolation_level: IsolationLevel = "serializable",
        autocommit: bool = False,
        log: ReadWriteQueue[dict[str, Any]] | None = None,
        record_journal: bool = False,
    ):
        """Initializes the store.

        Raises ValueError if the isolation level is unknown, or if snapshot isolation is combined with brute force
        validation.

        @param use_brute_force_validation: if set to True, the store will use the brute force validation algorithm in
        the validation phase; only applies to the isolation level serializable.
        @param isolation_level: "serializable" (default) validates the reads of a transaction at its commit;
        "snapshot isolation" does not validate reads; instead, it aborts a transaction as soon as it writes an object
        that another transaction changed and committed after the writer began.
        @param persistence_layer: the persistence layer to use for the store
        @param autocommit: if set to True, put, bulkload, get and delete without a transaction id, and read_objects,
        update_object and delete_object with the transaction id None, each run as a transaction of their own; if False
        (the default), only put, bulkload and get are allowed without a transaction id, and only before the first
        transaction begins (see the class docstring)
        @param log: the queue that receives one record for every committed transaction that wrote something and for
        every load of the initial state, e.g. a
        :class:`~system.query_processing.queues.durable_queues.DurableQueue`; the caller creates and closes it. The
        records it holds already are replayed, which recovers the store (see :meth:`_replay_log`). None (the
        default) means the store keeps no log (see the class docstring)
        @param record_journal: if set to True, the store keeps the journal, i.e. the entries of every operation of
        every transaction in main memory; if False (the default), the journal stays empty (see the class docstring)
        """

        # reject an unknown isolation level and the combination of snapshot isolation with brute force validation:
        if isolation_level not in ISOLATION_LEVELS:
            raise ValueError(
                f"unknown isolation level {isolation_level!r}, expected one of {ISOLATION_LEVELS}"
            )
        if isolation_level == "snapshot isolation" and use_brute_force_validation:
            raise ValueError(
                "snapshot isolation does not validate reads, so use_brute_force_validation=True requires "
                "isolation_level='serializable'"
            )

        # set up the versioned store, the log, the journal (it maps a transaction id to the list of its journal
        # entries) and the settings:
        super().__init__(persistence_layer=persistence_layer)

        self.log: ReadWriteQueue[dict[str, Any]] | None = log
        self.record_journal: bool = record_journal

        # set while a commit or a load of the initial state writes to the log and installs its versions, and left set
        # if that is interrupted or fails: the store then refuses every operation (see _refuse_if_stopped)
        self.stopped: bool = False

        self.journal: KeyValueStore[int, JournalEntry] = PythonDictionaryIndex[
            int, JournalEntry
        ]()
        self.use_brute_force_validation: bool = use_brute_force_validation
        self.isolation_level: IsolationLevel = isolation_level
        self.autocommit: bool = autocommit

        # counter for transaction ids and commit timestamps (both are taken from it, see _get_next_TA_id):
        self.TA_id: int = 1

        # transaction dictionary mapping from TA_id to TDEntry
        self.TD: Dict[int, TransactionalKeyValueStore.TDEntry] = dict[
            int, TransactionalKeyValueStore.TDEntry
        ]()

        # a trace of the committed transactions:
        self.committed_transactions_trace: list[int] = list[int]()

        # a log that holds records is the state of a store before a crash: recover it (see _replay_log):
        if log is not None:
            self._replay_log(log)

    def _replay_log(self, log: ReadWriteQueue[dict[str, Any]]) -> None:
        """Recovers the store from <log>: replays every record in file order and sets the counter.

        Each object under "updates" gets a committed version with its value, each object under "deletes" a committed
        delete marker, both with the commit timestamp of the record as start timestamp; a record with commit
        timestamp 0 loads the initial state. The versions are written into main memory directly, not through the
        operations of the store, so no record is written again and nothing that a subclass overrides runs (the
        indexed store creates its indexes only after this). Afterwards the counter is the highest commit timestamp
        plus one if a record has a commit timestamp above 0; otherwise it stays at 1 and the load phase is still
        open. The field "ta_id" is not needed.

        No undo is needed, as the log holds only the initial load and committed transactions, each as its final state,
        in commit order. Transaction dictionary, trace of committed transactions and journal stay empty: no
        transaction runs across a crash. The values are not copied: a queue on a file reads each one as a new object.

        @param log: the log of the store, read from its start; a new queue on the file, so that it holds exactly
        the records forced to disk before the crash
        """
        highest_commit_timestamp: int = 0

        record: dict[str, Any]
        for record in log:
            commit_timestamp: int = record["commit_timestamp"]
            highest_commit_timestamp = max(highest_commit_timestamp, commit_timestamp)

            # the final value of every object the record changed becomes a committed version:
            object_id: str
            value: object
            for object_id, value in record["updates"].items():
                self._replayed_entry(object_id).committed.append(
                    VersionedKeyValueStore.UpdateEntry(
                        start_validity=commit_timestamp, value=value
                    )
                )

            # every object the record deleted gets a committed delete marker:
            for object_id in record["deletes"]:
                self._replayed_entry(object_id).committed.append(
                    VersionedKeyValueStore.DeleteEntry(start_validity=commit_timestamp)
                )

        # new transaction ids and commit timestamps follow those in the log; after a log of initial loads only, the
        # counter stays at 1, so the load phase goes on:
        if highest_commit_timestamp > 0:
            self.TA_id = highest_commit_timestamp + 1

    def _replayed_entry(self, object_id: str) -> VersionedKeyValueStore.KVStoreEntry:
        """Returns the entry of object <object_id> in main memory, creating an empty one if the object has none yet.

        @param object_id: the object id of a replayed version
        @return: the entry of the object
        """
        if object_id not in self.key_value_store:
            self.key_value_store[object_id] = VersionedKeyValueStore.KVStoreEntry(
                committed=list[VersionedKeyValueStore.VersionEntry]()
            )
        return self.key_value_store[object_id]

    def _get_visible_object_version(
        self, object_id: str, timestamp: int, ignore_wip=False
    ) -> object | None:
        """
        Gets the version of object <object_id> visible at <timestamp>, i.e. in the snapshot of the transaction whose
        id is <timestamp> (the validation also passes a commit timestamp).

        This entails:
        - the wip entry created by the transaction <timestamp>, if there is one and wip entries are not ignored;
        - otherwise the most recent committed version with a start before <timestamp>;
        - None if that version is a delete, or if there is no committed version with a start before <timestamp> (the
          object did not exist yet in this snapshot)

        @param object_id: the object id of the object to be read
        @param timestamp: the timestamp, typically the transaction id of the transaction reading the object
        @param ignore_wip: if set to True, the wip entries are ignored, i.e. only committed versions are considered.

        @return: the version of the object visible at <timestamp>, None if it was deleted or did not exist yet in
        this snapshot
        """

        if object_id not in self.key_value_store:
            raise KeyError(f"object {object_id} not found in the store")

        # check whether transaction <timestamp> has a wip entry for this object:
        wip_entry: VersionedKeyValueStore.VersionEntry | None = self.key_value_store[
            object_id
        ].wip
        if (
            not ignore_wip and wip_entry is not None
        ):  # i.e. there is a wip entry for this object
            # was this wip entry created by TA <timestamp>?
            if wip_entry.start_validity == timestamp:
                # wip-entry marks a deleted object, return None
                if type(wip_entry) is VersionedKeyValueStore.DeleteEntry:
                    return None
                # otherwise return the value written by transaction <timestamp> itself:
                return cast(VersionedKeyValueStore.UpdateEntry, wip_entry).value

            # else:
            # wip entry belongs to another transaction, nothing to do here

        # here, no wip entry is returned: there is none, it belongs to another transaction, or wip entries are
        # ignored:

        # get all committed versions of this object from the system:
        committed_object_versions: list[VersionedKeyValueStore.VersionEntry] = (
            self.key_value_store[object_id].committed
        )

        # no committed version at all, e.g. the object is being inserted by a TA or its insert was aborted:
        # the object does not exist in this snapshot
        if len(committed_object_versions) == 0:
            return None

        # check that the committed versions are in strictly increasing order of their start_validity, which for a
        # committed version is the commit timestamp of the transaction that wrote it (not its begin), or 0 for a
        # version written outside a transaction:
        if any(
            committed_object_versions[i].start_validity
            >= committed_object_versions[i + 1].start_validity
            for i in range(len(committed_object_versions) - 1)
        ):
            raise RuntimeError(
                "committed object versions are not ordered by their validity start"
            )

        # several committed versions (updates and delete markers) may be older than <timestamp>; the newest of
        # them is the visible one, so we search from the newest version backwards and take the first one committed
        # before <timestamp>; start_validity of a committed version is its commit timestamp (see above); delete
        # markers are kept here, as a delete newer than the visible update must hide it (checked below); a plain
        # loop is faster here than filter() or a generator, as an object usually has only a few versions:
        last_committed_version_visible_to_TA_id: (
            VersionedKeyValueStore.VersionEntry | None
        ) = None
        for entry in reversed(committed_object_versions):
            if entry.start_validity < timestamp:
                last_committed_version_visible_to_TA_id = entry
                break

        # all committed versions are newer than <timestamp>, e.g. the object was inserted by a transaction that
        # committed after <timestamp>: the object does not exist in this snapshot
        if last_committed_version_visible_to_TA_id is None:
            return None

        # if the last committed version was deleted, we return None:
        if isinstance(
            last_committed_version_visible_to_TA_id, VersionedKeyValueStore.DeleteEntry
        ):
            return None
        # some asserts to (again) check the correctness of the implementation:
        assert isinstance(
            last_committed_version_visible_to_TA_id, VersionedKeyValueStore.UpdateEntry
        )
        assert last_committed_version_visible_to_TA_id.value is not None
        assert last_committed_version_visible_to_TA_id.start_validity is not None
        assert last_committed_version_visible_to_TA_id.start_validity < timestamp

        return last_committed_version_visible_to_TA_id.value

    def _read_objects_iterable(
        self,
        timestamp: int,
        where: Clause | None = None,
        ignore_wip=False,
        prefix: str = "",
    ) -> Iterator[tuple[str, object]]:
        """Yields the (object_id, object) pairs of all objects visible at <timestamp> whose id starts with <prefix>
        and that match the where clause <where>.

        @param timestamp: the timestamp to use for reading data, typically a transaction ID,
        required for the snapshot read
        @param where: a where clause expression that is evaluated against the actual data (not the object ids);
        None selects all objects
        @param ignore_wip: if set to True, the wip entries are ignored, i.e. only committed versions are considered.
        @param prefix: only objects whose id starts with it, e.g. the prefix of a table (see keys.table_prefix); the
        where clause never sees another object
        @return: an iterator over the (object_id, object) pairs that match the given conditions
        """

        # TODO: following should be delegated to the query optimizer and make use of indexes:
        object_id: str
        for object_id in self.key_value_store.keys():
            # objects of other tables are skipped before the where clause sees them:
            if not object_id.startswith(prefix):
                continue
            # get the version of the object visible at <timestamp> (None if it does not exist there):
            _object: object = self._get_visible_object_version(
                object_id, timestamp, ignore_wip=ignore_wip
            )

            if _object is not None and (where is None or where.evaluate(_object)):
                yield object_id, _object

    def _read_snapshot(
        self,
        timestamp: int,
        where: Clause | None = None,
        ignore_wip=False,
        prefix: str = "",
    ) -> tuple[list[tuple[str, object]], str | None]:
        """Returns a list with all (object_id,objects)-pairs whose id starts with <prefix> and that match the
        WHERE_clause for the given snapshot <timestamp> plus the checksum. If the store uses brute force validation,
        the checksum of the returned list is also computed, otherwise the checksum is None.

        The checksum is the SHA-256 digest of the repr of the returned list, so it changes whenever the repr of the
        result changes. This requires that the repr of an object shows its full content; otherwise a change of the
        object can go undetected. Python's default repr shows the memory address of an object, so such objects are
        compared by identity; this is safe as committed versions are never removed, so no other object can get the
        address of a version that was read. Equal objects with different reprs only cause unnecessary aborts.

        @param timestamp: the timestamp to use for reading data, typically a transaction ID, required for the
        snapshot read
        @param where: a where clause expression that is evaluated against the actual data (not the object ids)
        @param ignore_wip: if set to True, the wip entries are ignored, i.e. only committed versions are considered
        @param prefix: only objects whose id starts with it (see :meth:`_read_objects_iterable`)

        @return: a pair with a list over the (object_id, object)-items in the result, plus the checksum as a hex string
        (None if the store does not use brute force validation)
        """

        # materialize the iterable to a list in order to be able to compute checksums:
        ret_list: list[tuple[str, object]] = list(
            self._read_objects_iterable(
                timestamp, where, ignore_wip=ignore_wip, prefix=prefix
            )
        )

        checksum: str | None = None
        if self.use_brute_force_validation:
            # compute a checksum for the list of objects: the repr contains the object_ids, contents, and order of
            # the items, a cryptographic hash makes it practically impossible that different results collide:
            checksum = hashlib.sha256(
                repr(ret_list).encode("utf-8", "surrogatepass")
            ).hexdigest()

        return ret_list, checksum

    def read_objects(
        self,
        TA_id: int | None,
        where: Clause | None = None,
        collect_read_clause: bool = True,
        prefix: str = "",
    ) -> list[tuple[str, object]]:
        """Returns a list with all objects whose id starts with <prefix> and that match the WHERE_clause, as deep
        copies, so a caller that changes one changes neither the store nor its indexes. If the store uses brute force
        validation, a checksum is also computed over these objects in the committed snapshot of TA <TA_id>, i.e.
        without TA <TA_id>'s own work-in-progress changes.

        Unless collect_read_clause is False, the where clause, the checksum and the prefix are added to the read set
        of TA <TA_id>; validation then only looks at objects whose id starts with the prefix.

        @param TA_id: the transaction id reading the data, required for the snapshot read; None reads in a
        transaction of its own and needs autocommit (see the class docstring): this method then calls
        ``self.read_objects`` with the id of that transaction, so an override must hand None straight to this method
        @param where: a where clause expression that is evaluated against the actual data (not the object ids)
        @param collect_read_clause: if set to True (the default), the where clause is added to the read set of
        TA <TA_id>; False reads without adding it
        @param prefix: only objects whose id starts with it, e.g. the prefix of a table (see keys.table_prefix); ""
        (the default) reads all objects

        @return: a list of (object id, object) pairs that match the given conditions, with deep copies of the objects
        """
        self._refuse_if_stopped()
        if not isinstance(prefix, str):
            raise TypeError(f"a prefix is a str, not {prefix!r}")

        # without a transaction id, read in a transaction of its own (only with autocommit):
        if TA_id is None:
            self._refuse_without_autocommit("read_objects")
            return self._run_as_own_transaction(
                lambda own_TA_id: self.read_objects(
                    own_TA_id, where, collect_read_clause, prefix
                )
            )

        if TA_id not in self.TD:
            raise KeyError(f"transaction {TA_id} not found in the system")
        if self.TD[TA_id].committed_timestamp is not None:
            raise RuntimeError(f"transaction {TA_id} committed already")

        ret: list[tuple[str, object]]
        checksum: str | None = None
        if self.use_brute_force_validation:
            # only validation method 1 uses a checksum; it is computed over the committed snapshot,
            # i.e. ignoring the wip entries of TA <TA_id>:
            # TODO: this is not efficient, and can be fixed using indexes
            _, checksum = self._read_snapshot(
                TA_id, where, ignore_wip=True, prefix=prefix
            )
        # the returned list includes the wip entries of TA <TA_id>:
        ret, _ = self._read_snapshot(TA_id, where, prefix=prefix)

        if collect_read_clause:
            self.TD[TA_id].read_clauses.add(
                HashableDict(
                    {"where_clause": where, "checksum": checksum, "prefix": prefix}
                )
            )

        # only the caller gets deep copies; the checksum above and the validation at the commit work on the stored
        # versions, as the repr and == of an object that defines neither __repr__ nor __eq__ depend on its identity:
        return [(object_id, copy.deepcopy(_object)) for object_id, _object in ret]

    def _committed_after_begin(self, object_id: str, TA_id: int) -> bool:
        """Returns True if another transaction committed a version of object <object_id> after TA <TA_id> began.

        @param object_id: the object id of the object to be written
        @param TA_id: the transaction id of the writing transaction, i.e. its begin timestamp
        @return: True if the newest committed version of the object is newer than the begin of TA <TA_id>, False
        otherwise, in particular if there is no committed version
        """
        if object_id not in self.key_value_store:
            return False
        committed: list[VersionedKeyValueStore.VersionEntry] = self.key_value_store[
            object_id
        ].committed
        # transaction ids and commit timestamps come from the same counter (non-transactional writes use 0), so a
        # larger timestamp means "committed after TA <TA_id> began":
        return len(committed) > 0 and committed[-1].start_validity > TA_id

    def _abort_if_committed_after_begin(self, object_id: str, TA_id: int) -> None:
        """Under snapshot isolation, aborts TA <TA_id> if another transaction committed object <object_id> after
        TA <TA_id> began.

        Snapshot isolation does not validate reads, so it cannot tell whether TA <TA_id> read the object; to rule out
        lost updates, it aborts every write to an object committed after TA <TA_id> began, even a blind one. Raises
        :class:`TransactionAbortedException` after aborting the transaction; does nothing under serializable.

        @param object_id: the object id of the object to be written
        @param TA_id: the transaction id of the writing transaction, i.e. its begin timestamp
        """
        if (
            self.isolation_level == "snapshot isolation"
            and self._committed_after_begin(object_id, TA_id)
        ):
            self.abort_transaction(TA_id)
            raise TransactionAbortedException(
                f"transaction {TA_id} aborted under snapshot isolation: another transaction changed object "
                f"{object_id} and committed after transaction {TA_id} began"
            )

    def update_object(
        self, object_id: str, updated_object: object, TA_id: int | None
    ) -> None:
        """See :meth:`ACIDStore.update_object`.

        Also supports inserts: a missing object_id creates a new entry, and writing a deleted object stores a new
        version of it. Must be executed atomically in a concurrent environment. Raises RuntimeError if the
        transaction has committed already. Aborts the transaction and raises :class:`TransactionAbortedException` if
        another transaction currently holds a work-in-progress version of the object; under the isolation level
        snapshot isolation, also if another transaction changed the object and committed after the transaction
        began. Otherwise makes a deep copy of the value, writes an :class:`Update` journal entry with that copy if
        the journal is kept, stores the same copy as the work-in-progress version of the object (a second write by the same transaction replaces
        it; the committed versions stay untouched), and records the object_id in the transaction's write set. If the
        value cannot be copied, the exception propagates and neither the journal nor the store is changed.

        The transaction id None writes in a transaction of its own and needs autocommit (see the class docstring);
        this method then calls ``self.update_object`` with the id of that transaction, which runs an override if
        there is one. So an override must hand None straight to this method, before any lookup of its own, and do
        its own work in that second call.
        """
        self._refuse_if_stopped()

        # without a transaction id, write in a transaction of its own (only with autocommit):
        if TA_id is None:
            self._refuse_without_autocommit("update_object")
            self._run_as_own_transaction(
                lambda own_TA_id: self.update_object(
                    object_id, updated_object, own_TA_id
                )
            )
            return

        if self.TD[TA_id].committed_timestamp is not None:
            raise RuntimeError(f"transaction {TA_id} committed already")

        assert TA_id in self.TD, f"transaction {TA_id} not found in the system"

        # check that there is no other ongoing version of this object in the system
        # being worked on by another transaction, i.e. no other writer on this object is allowed:
        wip_entry: VersionedKeyValueStore.VersionEntry | None = (
            self.key_value_store[object_id].wip
            # do we even have an entry for this object_id?, needed to support inserts
            if object_id in self.key_value_store
            else None
        )
        if (
            # is there a wip entry for this object_id?
            wip_entry is not None
            # is the wip entry created by another transaction or by the same, i.e. TA_id, transaction?
            and wip_entry.start_validity != TA_id
        ):
            self.abort_transaction(TA_id)
            raise TransactionAbortedException(
                f"another transaction is currently modifying object {object_id} already"
            )

        # under snapshot isolation, no other transaction may have committed the object since TA <TA_id> began:
        self._abort_if_committed_after_begin(object_id, TA_id)

        # copy the value first: if it cannot be copied, nothing has been written yet; the journal and the store share
        # this one copy, so a later change by the caller to its object reaches neither (stored versions are never
        # changed in place, and readers get copies of their own):
        copied_object: object = copy.deepcopy(updated_object)

        # 1. write to the journal, if it is kept:
        if self.record_journal:
            self.journal.put(
                TA_id,
                Update(TA_id=TA_id, object_id=object_id, new_value=copied_object),
            )

        # 2. now update the actual store:

        # create a new entry for the kv store with the copy of the updated object:
        new_entry: VersionedKeyValueStore.UpdateEntry = (
            VersionedKeyValueStore.UpdateEntry(
                start_validity=TA_id, value=copied_object
            )
        )

        # the committed versions stay untouched, as other transactions may still read them in their snapshots: the new
        # version goes into the wip slot, and the list of committed versions only grows (in contrast to PostgreSQL,
        # which marks the old version as outdated by writing into its header)

        # check whether this is an update or an insert:
        if object_id in self.key_value_store:
            # update the existing object:
            self.key_value_store[object_id].wip = new_entry
        else:
            # insert the new object:
            self.key_value_store[object_id] = VersionedKeyValueStore.KVStoreEntry(
                committed=list[VersionedKeyValueStore.VersionEntry](),
                wip=new_entry,
            )

        # collect the object_id of the modified object for the validation phase in the write_set for TA <TA_id>:
        self.TD[TA_id].write_set.add(object_id)

    def delete_object(self, object_id: str, TA_id: int | None) -> None:
        """See :meth:`ACIDStore.delete_object`.

        Must be executed atomically in a concurrent environment. Raises RuntimeError if the transaction has committed
        already, and KeyError if the store has no entry for object_id (an object deleted already has one, so it gets
        another delete marker). Aborts the transaction and raises :class:`TransactionAbortedException` if another
        transaction currently holds a work-in-progress version of the object; under the isolation level snapshot
        isolation, also if another transaction changed the object and committed after the transaction began.
        Otherwise writes a :class:`Delete` journal entry if the journal is kept, adds a delete-marker
        work-in-progress version, and records
        the object_id in the transaction's write set.

        The transaction id None deletes in a transaction of its own and needs autocommit (see the class docstring);
        this method then calls ``self.delete_object`` with the id of that transaction, which runs an override if
        there is one. So an override must hand None straight to this method, before any lookup of its own, and do
        its own work in that second call.
        """
        self._refuse_if_stopped()

        # without a transaction id, delete in a transaction of its own (only with autocommit):
        if TA_id is None:
            self._refuse_without_autocommit("delete_object")
            self._run_as_own_transaction(
                lambda own_TA_id: self.delete_object(object_id, own_TA_id)
            )
            return

        assert TA_id in self.TD, f"transaction {TA_id} not found in the system"

        if self.TD[TA_id].committed_timestamp is not None:
            raise RuntimeError(f"transaction {TA_id} committed already")

        # an object id the store has no entry for cannot be deleted:
        if object_id not in self.key_value_store:
            raise KeyError(f"object {object_id} not found in the store")

        # check that there is no other ongoing version of this object in the system
        # by another transaction, i.e. no other writer on this object is allowed:
        wip_entry: VersionedKeyValueStore.VersionEntry | None = self.key_value_store[
            object_id
        ].wip
        if wip_entry is not None and wip_entry.start_validity != TA_id:
            self.abort_transaction(TA_id)
            raise TransactionAbortedException(
                f"another transaction is currently modifying object {object_id} already"
            )

        # under snapshot isolation, no other transaction may have committed the object since TA <TA_id> began:
        self._abort_if_committed_after_begin(object_id, TA_id)

        # 1. write to the journal, if it is kept:
        if self.record_journal:
            self.journal.put(TA_id, Delete(TA_id=TA_id, object_id=object_id))

        # 2. now update the store:

        # create a new entry for the kv store that marks the object as deleted:
        new_entry: VersionedKeyValueStore.DeleteEntry = (
            VersionedKeyValueStore.DeleteEntry(start_validity=TA_id)
        )

        # add the new entry to the kv store as wip (work in progress):
        self.key_value_store[object_id].wip = new_entry

        # collect the object_id of the modified object for the validation phase in the write_set for TA <TA_id>:
        self.TD[TA_id].write_set.add(object_id)

    def _check_running(self, TA_id: int) -> None:
        """Refuses a transaction that does not exist or has committed already.

        @param TA_id: the transaction id
        @raise RuntimeError: if the transaction does not exist or has committed already
        """
        if TA_id not in self.TD:
            raise RuntimeError(f"transaction {TA_id} not found in the system")
        if self.TD[TA_id].committed_timestamp is not None:
            raise RuntimeError(f"transaction {TA_id} committed already")

    @staticmethod
    def _check_object_id(object_id: str) -> None:
        """Refuses an object id that is no str, before anything is recorded.

        @param object_id: the object id
        @raise TypeError: if the object id is no str
        """
        if not isinstance(object_id, str):
            raise TypeError(f"an object id is a str, not {object_id!r}")

    def _seen_and_recorded(self, object_id: str, TA_id: int) -> object | None:
        """Returns the version of object <object_id> that TA <TA_id> sees (None if none) and records the id in the
        transaction's read ids, unless the transaction's own write answers.

        @param object_id: the object id
        @param TA_id: the transaction id
        @return: the visible version, not copied, or None
        """
        entry: VersionedKeyValueStore.KVStoreEntry | None = self.key_value_store.get(
            object_id
        )
        own_write: bool = (
            entry is not None
            and entry.wip is not None
            and entry.wip.start_validity == TA_id
        )
        if not own_write:
            self.TD[TA_id].read_ids.add(object_id)
        if entry is None:
            return None
        return self._get_visible_object_version(object_id, TA_id)

    def read_object(self, TA_id: int | None, object_id: str) -> object | None:
        """Returns a deep copy of the version of object <object_id> that TA <TA_id> sees, or None if it sees none.

        Records the id in the transaction's read ids (also for an absent object), unless the transaction's own write
        answers the read; validation then aborts the transaction if another transaction changed, inserted or deleted
        the object and committed meanwhile. Unlike a read with a where clause, it passes over no other object.

        @param TA_id: the transaction id; None reads in a transaction of its own and needs autocommit (see the class
        docstring), calling ``self.read_object``
        @param object_id: the object id, e.g. one of keys.object_id
        @return: a deep copy of the visible version, or None
        @raise RuntimeError: if the transaction does not exist or has committed already
        @raise TypeError: if the object id is no str
        """
        self._refuse_if_stopped()
        self._check_object_id(object_id)
        if TA_id is None:
            self._refuse_without_autocommit("read_object")
            return self._run_as_own_transaction(
                lambda own_TA_id: self.read_object(own_TA_id, object_id)
            )
        self._check_running(TA_id)
        return copy.deepcopy(self._seen_and_recorded(object_id, TA_id))

    def insert_object(self, object_id: str, _object: object, TA_id: int | None) -> None:
        """Inserts object <object_id> in TA <TA_id>; raises DuplicateKeyError if TA <TA_id> sees the object already.

        The object is visible to TA <TA_id> if it exists in its snapshot or if TA <TA_id> wrote it itself, e.g. an
        object_id that occurs twice in one bulkload. The id is recorded as by :meth:`read_object` before the check,
        so two transactions that insert the same key concurrently cannot both commit, and a transaction that went on
        after a DuplicateKeyError is validated against that object as well.

        @param object_id: the object id of the new object
        @param _object: the new object
        @param TA_id: the transaction id of the inserting transaction; None inserts in a transaction of its own and
        needs autocommit (see the class docstring), calling ``self.insert_object``
        @raise DuplicateKeyError: if the object is visible to TA <TA_id>
        @raise RuntimeError: if the transaction does not exist or has committed already
        @raise TypeError: if the object id is no str
        """
        self._refuse_if_stopped()
        self._check_object_id(object_id)
        if TA_id is None:
            self._refuse_without_autocommit("insert_object")
            self._run_as_own_transaction(
                lambda own_TA_id: self.insert_object(object_id, _object, own_TA_id)
            )
            return
        self._check_running(TA_id)
        if self._seen_and_recorded(object_id, TA_id) is not None:
            raise DuplicateKeyError(f"object {object_id} already exists in the store")
        self.update_object(object_id, _object, TA_id)

    def show_transaction_dictionary(self) -> None:
        """Shows the transaction dictionary (self.TD)."""

        print("Transaction dictionary:")

        pp = pprint.PrettyPrinter(depth=3)
        pp.pprint(self.TD)

    def consistency_check(self) -> None:
        """Checks that the state of the store is consistent.

        Raises ``AssertionError`` if one of the following invariants does not hold; the message then starts with the
        name of the invariant:

        - Inv1 (versions ordered): every version of every object, committed or work in progress, is an update or
          delete version, and the committed versions are in strictly ascending order of their start timestamps;
        - Inv2 (versions committed): every start timestamp of a committed version lies below the counter; every
          committed transaction in the transaction dictionary left a committed version with its commit timestamp in
          each object of its write set; and every committed version that is not older than the oldest transaction in
          the dictionary carries the commit timestamp of a committed transaction in it that holds the object in its
          write set (older versions come from the load phase or from recovery);
        - Inv3 (one writer): every work-in-progress version belongs to a running transaction (one in the transaction
          dictionary that has not committed) whose write set holds the object, and every object in the write set of
          a running transaction holds that transaction's work-in-progress version;
        - Inv4 (trace): the trace of committed transactions holds every committed transaction of the transaction
          dictionary exactly once, in strictly ascending order of their commit timestamps (no two transactions share
          one), and nothing else; every commit timestamp is greater than the id of its transaction;
        - Inv5 (trace position): every transaction in the transaction dictionary remembers the position in the trace
          of the last transaction that committed before it began, or -1 if none did;
        - Inv6 (one counter): transaction ids and commit timestamps come from the same counter, so they all lie below
          it; that no transaction id is a commit timestamp needs no check of its own, as Inv4 and Inv5 imply it;
        - Inv7 (first updater wins, only under snapshot isolation): a work-in-progress version is newer than every
          committed version of its object;
        - Inv8 (object ids): every object id is a str.

        The invariants hold between two operations. Recovery replays committed versions without their transactions,
        so the transaction dictionary and the trace may know fewer transactions than the versions show. An error or
        interrupt in the middle of an operation may break an invariant. Only a store with a log stops then, and only
        in a commit or load that wrote something: when its log record cannot be written or forced to disk, or when
        the error or interrupt hits while its versions are installed (see the class docstring). The check costs time
        proportional to the size of the store, so the operations do not call it; tests do. It consists of ``assert``
        statements, so it does nothing when Python runs with ``-O``.
        """
        # Inv8 first, as the objects are visited in the order of their ids below:
        assert all(
            isinstance(object_id, str) for object_id in self.key_value_store
        ), "Inv8 (object ids): an object id is no str"

        # the committed transactions in the dictionary by commit timestamp (a set, as two transactions sharing one
        # commit timestamp are Inv4's to report):
        writers_by_commit_timestamp: dict[int, set[int]] = {}
        for writer_id, writer_entry in self.TD.items():
            if writer_entry.committed_timestamp is not None:
                writers_by_commit_timestamp.setdefault(
                    writer_entry.committed_timestamp, set()
                ).add(writer_id)
        # versions of the load phase (start timestamp 0) and of recovery are older than every transaction in the
        # dictionary:
        oldest_TA_id: int = min(self.TD, default=self.TA_id)

        # Inv1, Inv2 (first part), Inv3 (first part) and Inv7, per object:
        object_id: str
        for object_id in sorted(self.key_value_store):
            entry: VersionedKeyValueStore.KVStoreEntry = self.key_value_store[object_id]
            for version in entry.committed:
                assert isinstance(
                    version,
                    (
                        VersionedKeyValueStore.UpdateEntry,
                        VersionedKeyValueStore.DeleteEntry,
                    ),
                ), f"Inv1 (versions ordered): object {object_id} has a committed version of another type"
                assert (
                    0 <= version.start_validity < self.TA_id
                ), f"Inv2 (versions committed): object {object_id} has a version from the future or before 0"
                if version.start_validity >= oldest_TA_id:
                    assert any(
                        object_id in self.TD[writer_id].write_set
                        for writer_id in writers_by_commit_timestamp.get(
                            version.start_validity, set()
                        )
                    ), f"Inv2 (versions committed): object {object_id} has a version of no committed writer"
            assert all(
                older.start_validity < newer.start_validity
                for older, newer in zip(entry.committed, entry.committed[1:])
            ), f"Inv1 (versions ordered): the committed versions of object {object_id} are not ordered"
            if entry.wip is not None:
                assert isinstance(
                    entry.wip,
                    (
                        VersionedKeyValueStore.UpdateEntry,
                        VersionedKeyValueStore.DeleteEntry,
                    ),
                ), f"Inv1 (versions ordered): object {object_id} has a work-in-progress version of another type"
                # the start timestamp of a work-in-progress version is the id of the transaction that wrote it:
                writer: int = entry.wip.start_validity
                assert (
                    writer in self.TD
                    and self.TD[writer].committed_timestamp is None
                    and object_id in self.TD[writer].write_set
                ), f"Inv3 (one writer): object {object_id} has a work-in-progress version of no running writer"
                # Inv7, under snapshot isolation only (under serializable, a blind write may follow a newer commit);
                # the newest committed version is the last one (Inv1):
                if self.isolation_level == "snapshot isolation" and entry.committed:
                    assert (
                        entry.committed[-1].start_validity < writer
                    ), f"Inv7 (first updater wins): object {object_id} committed after its writer {writer} began"

        # Inv2 (second part) and Inv3 (second part), per transaction:
        TA_id: int
        for TA_id in sorted(self.TD):
            TD_entry: TransactionalKeyValueStore.TDEntry = self.TD[TA_id]
            # a committed transaction breaks Inv2 if a written object lacks its version, a running one Inv3:
            invariant: str = (
                "Inv2 (versions committed)"
                if TD_entry.committed_timestamp is not None
                else "Inv3 (one writer)"
            )
            for object_id in sorted(TD_entry.write_set):
                # a written object has an entry, committed or not:
                assert (
                    object_id in self.key_value_store
                ), f"{invariant}: transaction {TA_id} wrote object {object_id}, which has no entry"
                if TD_entry.committed_timestamp is not None:
                    assert any(
                        version.start_validity == TD_entry.committed_timestamp
                        for version in self.key_value_store[object_id].committed
                    ), f"Inv2 (versions committed): transaction {TA_id} committed no version of object {object_id}"
                else:
                    wip: VersionedKeyValueStore.VersionEntry | None = (
                        self.key_value_store[object_id].wip
                    )
                    assert (
                        wip is not None and wip.start_validity == TA_id
                    ), f"Inv3 (one writer): running transaction {TA_id} has no work-in-progress version of {object_id}"

        # Inv4: the trace holds the committed transactions, once each, in commit order:
        trace: list[int] = self.committed_transactions_trace
        committed: set[int] = {
            TA_id
            for TA_id, TD_entry in self.TD.items()
            if TD_entry.committed_timestamp is not None
        }
        assert (
            len(set(trace)) == len(trace) and set(trace) == committed
        ), "Inv4 (trace): the trace does not hold exactly the committed transactions, once each"
        # the commit timestamps in the order of the trace (every transaction in it has one, see above):
        commit_timestamps: list[int] = [
            cast(int, self.TD[TA_id].committed_timestamp) for TA_id in trace
        ]
        assert all(
            earlier < later
            for earlier, later in zip(commit_timestamps, commit_timestamps[1:])
        ), "Inv4 (trace): the trace is not in strict commit order"
        assert all(
            self.TD[TA_id].committed_timestamp is None
            or cast(int, self.TD[TA_id].committed_timestamp) > TA_id
            for TA_id in self.TD
        ), "Inv4 (trace): a transaction committed before it began"

        # Inv5: the position in the trace remembered at the begin of every transaction; the transaction at that
        # position committed before the begin, the next one after it (-1 means: none before, so the first is after):
        for TA_id in sorted(self.TD):
            position: int = self.TD[TA_id].last_committed_TA_index_in_TA_trace
            assert (
                -1 <= position < len(trace)
            ), f"Inv5 (trace position): transaction {TA_id} points outside the trace"
            if position >= 0:
                assert (
                    commit_timestamps[position] < TA_id
                ), f"Inv5 (trace position): transaction {TA_id} points to a transaction that committed after it began"
            if position + 1 < len(trace):
                assert (
                    commit_timestamps[position + 1] > TA_id
                ), f"Inv5 (trace position): transaction {TA_id} misses a transaction that committed before it began"

        # Inv6: one counter for transaction ids and commit timestamps:
        assert all(
            0 < TA_id < self.TA_id for TA_id in self.TD
        ), "Inv6 (one counter): a transaction id lies outside the counter's range"
        assert all(
            commit_timestamp < self.TA_id for commit_timestamp in commit_timestamps
        ), "Inv6 (one counter): a commit timestamp lies at or above the counter"

    def _get_next_TA_id(self) -> int:
        """Returns the next value of the counter for transaction ids and commit timestamps, and advances the counter."""
        next_TA_id: int = self.TA_id
        self.TA_id += 1

        return next_TA_id

    def begin_transaction(self) -> int:
        """See :meth:`ACIDStore.begin_transaction`.

        Additionally appends a :class:`Begin` entry to the journal, if the journal is kept.
        """
        self._refuse_if_stopped()

        # obtain the next transaction id:
        next_TA_id: int = self._get_next_TA_id()

        # append Begin entry to the journal, if it is kept:
        if self.record_journal:
            self.journal.put(next_TA_id, Begin(TA_id=next_TA_id))

        # create a new metadata entry for this transaction, i.e. TA <next_TA_id>, in the transaction dictionary TD:
        self.TD[next_TA_id] = TransactionalKeyValueStore.TDEntry(
            read_clauses=set[HashableDict](),
            write_set=set[str](),
            committed_timestamp=None,
            last_committed_TA_index_in_TA_trace=len(self.committed_transactions_trace)
            - 1,
        )

        return next_TA_id

    def _validate_transaction(
        self, TA_id: int, commit_timestamp_for_this_TA: int
    ) -> bool:
        """Validates TA <TA_id> against all TAs that committed after TA <TA_id> started.

        If the store was created with use_brute_force_validation=True, uses method 1, which re-runs every read of
        TA <TA_id> on the committed state at its commit timestamp and compares checksums. Otherwise uses the more
        efficient method 2, which only checks the objects written by TAs that committed after TA <TA_id> started.
        Read-only transactions always pass. Under the isolation level snapshot isolation, validation always passes, as
        reads are not validated (conflicting writes are refused in update_object / delete_object).

        @param TA_id: the transaction id to be validated
        @param commit_timestamp_for_this_TA: the commit timestamp for this transaction

        @return True if the validation was successful, i.e. there was no conflict; False otherwise.
        """

        # snapshot isolation does not validate reads (write skew can happen):
        if self.isolation_level == "snapshot isolation":
            return True

        # "Our variation of precision locking tests discrete writes (updates, deletions, and insertions of
        # records) of recently committed transactions against predicate-oriented reads of the transaction that is
        # being validated. Thus, a validation fails if such an extensional write intersects with the intensional reads
        # of the transaction under validation"
        # [Fast Serializable Multi-Version Concurrency Control for Main-Memory Database Systems" by Neumann et al.]

        # read-only transactions do not need to be validated, they will always pass validation:
        if len(self.TD[TA_id].write_set) == 0:
            return True

        # the objects read or inserted one by one: none of them may have changed since TA <TA_id> began (both
        # methods; only ids written by transactions that committed meanwhile can have changed):
        if not self._read_ids_unchanged(TA_id, commit_timestamp_for_this_TA):
            return False

        if self.use_brute_force_validation:
            # method 1 (brute force re-evaluation of all where-clauses used by TA <TA_id>):

            # re-run every read of TA <TA_id> and compare the checksum of its result with the checksum recorded when
            # TA <TA_id> read:

            rc: HashableDict
            for rc in self.TD[TA_id].read_clauses:
                # re-run each where clause on its own on the committed state at the commit timestamp of TA <TA_id>,
                # not on the snapshot that TA <TA_id> read, and compare the checksums. Equal checksums mean that the
                # read returns the same object_ids with the same contents as before, so what other transactions
                # committed in the meantime does not affect this read. Comparing only the object_ids is not enough,
                # as the contents may have changed.

                # cases:

                # per object_id argumentation:

                # 1. object <object_id> was not modified by any other transaction
                # i.e. the entry we saw in the snapshot is still the most recent committed version -> no conflict

                # 2. an object <object_id> was modified in any way, i.e. updated, deleted, or inserted and committed
                # by another transaction while TA <TA_id> was still running
                # -> there is a new version of this object in the committed list superseding the version in our
                # snapshot (if any)

                # There are the following subcases:
                # (2a.) the object is returned neither before nor now (whether it was updated, inserted, or deleted)
                # -> no conflict
                # Why? TA <TA_id> never saw object <object_id>, and would not see it now: its state is irrelevant for
                # TA <TA_id>. The checksum does not cover the object, so this object cannot change it.

                # (2b.) the object was updated/deleted, previously it was returned -> conflict
                #
                # Why? TA <TA_id> after reading object <object_id> possibly changed another object's state based on
                # this already outdated object.
                # It does not matter whether object <object_id> is returned now or not!

                # (2b.i.) now the object is returned with a different content (non-repeatable read)
                # -> the checksum differs, as it covers the repr of the (object_id, object)-pairs.
                # If another TA committed a new version with the same content, the checksum stays the same (it does not
                # cover the start_validity timestamp). This is fine: the read returns the same result as before, so
                # TA <TA_id> can be serialized after that TA. Method 2 below likewise skips objects whose old and new
                # versions compare equal with ==. Exception: for objects with Python's default repr (which shows the
                # memory address), the new version has a different repr, so the checksum differs and TA <TA_id> is
                # aborted although it need not be; likewise in method 2 for objects with the default == (identity).

                # (2b.ii.) now the object is NOT returned
                # -> checksums will still differ as this object is not returned anymore and not used for the checksum

                # (2c.) the object was not returned before, but is returned now, as it was inserted or updated to match
                # the where clause -> conflict (phantom)
                # Why? had TA <TA_id> read at its commit time, the read would return this object; TA <TA_id>'s writes
                # may depend on not having seen it.

                ####################################################################################
                # Object                    #                     Selected now                     #
                #                           #            no            #            yes            #
                ####################################################################################
                #                           #  (2a.)                   #  (2c.)                    #
                #                 no        #                          #                           #
                #                           #     no conflict          #    conflict               #
                # Selected                  #                          #                           #
                # before      ######################################################################
                #                           #  (2b.ii.)                #  (2b.i.)                  #
                #                 yes       #                          #                           #
                #                           #     conflict             #    conflict               #
                #                           #                          #                           #
                ####################################################################################

                # In summary, we catch all cases by checking the checksums of the read clauses under both snapshots.

                # re-run the read at the commit timestamp of TA <TA_id>: this sees the newest committed version of every
                # object and no wip entry, as no transaction id equals a commit timestamp:
                where: Clause | None = rc["where_clause"]
                checksum: str = rc["checksum"]

                _, new_checksum = self._read_snapshot(
                    commit_timestamp_for_this_TA, where=where, prefix=rc["prefix"]
                )

                # checksums must be the same:
                if checksum != new_checksum:
                    # if the checksums are different, we have a conflict and thus validation fails:
                    return False
        else:
            # method 2 (only check write sets of TAs that committed after TA <TA_id> started)
            # and compare the objects returned without using checksums

            # 1. get all committed TAs that committed after TA <TA_id> started and combine their write sets:
            combined_write_set: set[str] = self._written_after_begin(TA_id)

            # post: we have a combined write set of object_ids modified for all TAs that committed after TA <TA_id>
            # started

            # if that write set is empty, we can skip the validation phase successfully as there cannot be a conflict:
            if len(combined_write_set) == 0:
                return True

            def selected(where: Clause | None, _object: object | None) -> bool:
                """Returns True if <_object> is returned by a read with the where clause <where>.

                A missing object (not existing or deleted, i.e. None) is never returned; a read without a where
                clause (None) returns every existing object.
                """
                return _object is not None and (
                    where is None or where.evaluate(_object)
                )

            # 2. check the combined write set against the read clauses of the TA <TA_id> to be validated:
            rc: HashableDict
            for rc in self.TD[TA_id].read_clauses:
                # for each where clause independently:
                where: Clause | None = rc["where_clause"]
                prefix: str = rc["prefix"]

                object_id: str
                for object_id in combined_write_set:
                    # an object outside the prefix of the read was never read by it (e.g. a row of another table):
                    if not object_id.startswith(prefix):
                        continue
                    # for each object_id in the combined write set, we check whether the object was visible by
                    # TA <TA_id>
                    # get the version of the object in the snapshot of TA <TA_id>, i.e. ignoring the wip
                    # entry of TA <TA_id> itself (None if it did not exist in or was deleted from the snapshot):
                    _object_as_of_TA_ID: object | None = (
                        self._get_visible_object_version(
                            object_id, TA_id, ignore_wip=True
                        )
                    )
                    # get the most recent committed version of the object available now, i.e. at the commit timestamp
                    # of TA <TA_id> (None if it was deleted):
                    _object_as_of_now: object | None = self._get_visible_object_version(
                        object_id, commit_timestamp_for_this_TA, ignore_wip=True
                    )

                    # compare the snapshot seen for TA <TA_id> with the most recent committed version,
                    # feed both in the where clause: if any where-clause returns an object, we have a conflict
                    # and validation fails:
                    if _object_as_of_now == _object_as_of_TA_ID:
                        # no conflict
                        continue

                    if selected(where, _object_as_of_TA_ID) or selected(
                        where, _object_as_of_now
                    ):
                        return False

        # validation was successful:
        return True

    def _written_after_begin(self, TA_id: int) -> set[str]:
        """Returns the ids of the objects written by the transactions that committed after TA <TA_id> began.

        @param TA_id: the transaction id
        @return: the union of the write sets of these transactions
        """
        combined_write_set: set[str] = set[str]()

        TA_id_other: int
        # alternative without the trace of committed transactions (scans the whole transaction dictionary):
        # for TA_id_other in filter(
        #    # all TA_IDs of TAs that committed after TA <TA_id> started
        #    lambda TA: self.TD[TA].committed_timestamp
        #    and self.TD[TA].committed_timestamp > TA_id,
        #    self.TD.keys(),
        # ):
        # use the trace of committed transactions: the TAs after position last_committed_TA_index_in_TA_trace
        # committed after TA <TA_id> started:
        for TA_id_other in self.committed_transactions_trace[
            (self.TD[TA_id].last_committed_TA_index_in_TA_trace + 1) :
        ]:
            # for each qualifying TA <TA_id_other>, get the write set of that TA
            # i.e. all object_ids of objects that were written by TA <TA_id_other>
            # and add them to the combined write set:
            combined_write_set.update(self.TD[TA_id_other].write_set)
        return combined_write_set

    def _read_ids_unchanged(self, TA_id: int, commit_timestamp: int) -> bool:
        """Whether every object that TA <TA_id> read or inserted one by one is unchanged since TA <TA_id> began.

        Only objects written by transactions that committed meanwhile can have changed, so only these are compared:
        the version TA <TA_id> saw against the newest committed one (None for an absent object), without the
        transaction's own writes. A concurrent insert of an id TA <TA_id> found absent changes it, so two
        concurrent inserts of one key cannot both commit.

        @param TA_id: the transaction id
        @param commit_timestamp: the commit timestamp of TA <TA_id>
        @return: True if none of these objects changed
        """
        read_ids: set[str] = self.TD[TA_id].read_ids
        if len(read_ids) == 0:
            return True

        object_id: str
        for object_id in read_ids & self._written_after_begin(TA_id):
            seen: object | None = self._get_visible_object_version(
                object_id, TA_id, ignore_wip=True
            )
            now: object | None = self._get_visible_object_version(
                object_id, commit_timestamp, ignore_wip=True
            )
            # the same version, or an equal one, is no change:
            if seen is not now and seen != now:
                return False
        return True

    def _refuse_if_stopped(self) -> None:
        """Raises LogWriteFailedError if the store is stopped, i.e. if a commit or a load of the initial state failed
        or was interrupted while it wrote to the log or installed its versions. Main memory and log may then
        disagree, so the store is of no use until it is rebuilt from the log.

        @raise LogWriteFailedError: if the store is stopped
        """
        if self.stopped:
            raise LogWriteFailedError(
                "the store is stopped: a commit or a load failed while writing to the log, so it is unknown "
                "whether its changes are on disk"
            )

    def _log_record(self, TA_id: int, commit_timestamp: int) -> dict[str, Any]:
        """Builds the log record of TA <TA_id>, which is about to commit: its id (which is its begin timestamp), its
        commit timestamp, and for every object of its write set the final state from the work-in-progress entry,
        i.e. the new value under "updates" or the object id under "deletes". Example::

            {"ta_id": 5, "commit_timestamp": 9, "updates": {"a": 1}, "deletes": ["b"]}

        @param TA_id: the id of the transaction
        @param commit_timestamp: the commit timestamp of the transaction
        @return: the log record
        """
        updates: dict[str, object] = {}
        deletes: list[str] = []

        # sorted, so that equal transactions give equal records:
        object_id: str
        for object_id in sorted(self.TD[TA_id].write_set):
            wip_entry: VersionedKeyValueStore.VersionEntry | None = (
                self.key_value_store[object_id].wip
            )
            if isinstance(wip_entry, VersionedKeyValueStore.UpdateEntry):
                updates[object_id] = wip_entry.value
            else:
                deletes.append(object_id)

        return {
            "ta_id": TA_id,
            "commit_timestamp": commit_timestamp,
            "updates": updates,
            "deletes": deletes,
        }

    def commit_transaction(self, TA_id: int) -> None:
        """See :meth:`ACIDStore.commit_transaction`.

        Raises RuntimeError if the transaction has committed already. Otherwise runs the validation phase: on a
        conflict the transaction is aborted and
        :class:`TransactionAbortedException` is raised. On success, and if the store has a log and the transaction
        wrote something, its log record is appended to the log and forced to disk; from then on the transaction is
        committed. If the log refuses the record (a value its format cannot write), nothing reached the disk: the
        transaction is aborted and :class:`TransactionAbortedException` is raised, with the error of the log as its
        cause. If forcing to disk fails, :class:`LogWriteFailedError` is raised and the store is stopped (see the
        class docstring). Finally the transaction's work-in-progress versions become visible by moving them from
        ``wip`` to the ``committed`` list under the commit timestamp, and, if the journal is kept, a
        :class:`Commit` journal entry is written.

        This method must be executed serially in a concurrent environment, otherwise, write skew anomaly can go
        undetected.
        A multithreaded implementation of this method is not yet implemented and not required for a didactical
        implementation of MVCC.
        What MVCC does is in fact orthogonal to multithreading and in order to explain MVCC just adds unwarranted
        complexity which does not facilitate understanding of MVCC.

        E.g., both transactions pass validation and commit in this schedule, although each one read an object
        that the other one wrote, e.g. write skew::

            T1                              T2
            r(s), w(t)
                                            r(t), w(s)
            gets commit timestamp 6
                                            gets commit timestamp 7

                                            validation passes, as
                                            w(t) of T1 is not visible yet
            validation passes, as
            w(s) of T2 is not visible yet
                                            makes its versions visible
            makes its versions visible

        Under serializable, with serial commits, T1 is validated and installs its versions first. Afterwards, the
        validation of T2 sees the new value of t written by T1, which T2 read, so T2 fails validation and is aborted.

        With overlapping commits (e.g. in several threads), the validation of T2 may run before T1 has installed
        its versions, so it does not see them.

        To validate transactions in parallel, you need an extra mechanism that detects such cases.
        """
        self._refuse_if_stopped()

        assert TA_id in self.TD, f"transaction {TA_id} not found in the system"

        # a transaction commits only once: refuse before the counter, the journal or the store are touched:
        if self.TD[TA_id].committed_timestamp is not None:
            raise RuntimeError(f"transaction {TA_id} committed already")

        # get a unique commit timestamp just for validating and committing this TA:
        commit_timestamp_for_this_TA: int = self._get_next_TA_id()

        # 1. validation phase; an error in it (e.g. a where clause that cannot read a row) concerns this transaction
        # alone, so it is aborted:
        successful: bool
        try:
            successful = self._validate_transaction(
                TA_id, commit_timestamp_for_this_TA=commit_timestamp_for_this_TA
            )
        except Exception as error:
            self.abort_transaction(TA_id)
            raise TransactionAbortedException(
                f"Transaction {TA_id} was aborted, as validating it raised an error: {error}"
            ) from error

        # validation returned a conflict with another transaction:
        if not successful:
            self.abort_transaction(TA_id)
            raise TransactionAbortedException(
                f"validation failed, Transaction {TA_id} failed the validation phase and therefore was aborted due to"
                f" a conflict with another transaction"
            )

        # do not confuse the commit timestamp with the start timestamp of the transaction:
        assert commit_timestamp_for_this_TA > TA_id

        # I. write to the log (write-ahead logging: the log record is on disk before the store changes):

        # a transaction that wrote something gets one log record; force it to disk before the store is touched:
        log: ReadWriteQueue[dict[str, Any]] | None = self.log
        if log is not None and len(self.TD[TA_id].write_set) > 0:
            # from here until the versions are installed, the outcome of the commit is open: if anything fails or
            # interrupts in between, the store stays stopped
            self.stopped = True

            try:
                log.insert(self._log_record(TA_id, commit_timestamp_for_this_TA))
            except ValueError as error:
                # the log refused the record (a value its format cannot write), so nothing reached the disk: the
                # transaction is aborted and the store goes on
                self.stopped = False
                self.abort_transaction(TA_id)
                raise TransactionAbortedException(
                    f"Transaction {TA_id} was aborted, as the log refused its record: {error}"
                ) from error

            except Exception as error:
                # e.g. the log refuses every record since an earlier write failed
                raise LogWriteFailedError(
                    f"the log record of transaction {TA_id} could not be written; the store is stopped: {error}"
                ) from error

            try:
                log.flush()
            except Exception as error:
                # the record may or may not be on disk, so the transaction is neither committed nor aborted for
                # certain; only the log can tell, after a restart
                raise LogWriteFailedError(
                    f"the log record of transaction {TA_id} could not be forced to disk; the store is stopped, as it "
                    f"is unknown whether the transaction committed: {error}"
                ) from error

        # post: the transaction is committed: after a crash, its log record tells so

        # append Commit entry to the journal, if it is kept:
        if self.record_journal:
            self.journal.put(
                TA_id,
                Commit(TA_id=TA_id, commit_timestamp=commit_timestamp_for_this_TA),
            )

        # II. update the store:

        # 2. commit phase:
        self._install_versions(TA_id, commit_timestamp_for_this_TA)

        # the commit is complete:
        self.stopped = False

    def _install_versions(self, TA_id: int, commit_timestamp: int) -> None:
        """Turns the work-in-progress versions of TA <TA_id> into committed versions under <commit_timestamp>, marks
        the transaction as committed and appends it to the trace of committed transactions. Used by
        :meth:`commit_transaction` and :meth:`commit_transactions`.

        @param TA_id: the id of the transaction, which passed validation
        @param commit_timestamp: the commit timestamp of the transaction
        """
        # let all wip objects of TA <TA_id> become a new committed version:
        # i.e. we move all objects modified by this TA from wip to committed:
        for object_id in self.TD[TA_id].write_set:
            wip_entry: VersionedKeyValueStore.VersionEntry | None = (
                self.key_value_store[object_id].wip
            )

            # TA <TA_id> wrote the object, so it has a wip entry:
            assert wip_entry is not None

            # so far, the start validity of the wip entry must be the TA_id:
            assert wip_entry.start_validity == TA_id

            # start timestamp of the wip entry must be less than the commit timestamp:
            assert wip_entry.start_validity < commit_timestamp

            # the wip entry is either a new value (UpdateEntry) or a delete marker (DeleteEntry):
            assert isinstance(
                wip_entry, VersionedKeyValueStore.UpdateEntry
            ) or isinstance(wip_entry, VersionedKeyValueStore.DeleteEntry)

            # change start_validity to become the commit timestamp:
            wip_entry.start_validity = commit_timestamp

            # move the wip entry to the committed list:
            self.key_value_store[object_id].committed.append(wip_entry)

            # delete the old wip entry from the kv store (by setting it to None):
            # this will allow other writers to modify the object again:
            # if we would not delete the wip entry, we would not allow other writers to modify the object ever again
            self.key_value_store[object_id].wip = None

        # mark TA <TA_Id> as committed by setting the committed timestamp:
        self.TD[TA_id].committed_timestamp = commit_timestamp

        # append TA <TA_id> to the trace of committed transactions; validation method 2 uses it to find the
        # transactions that committed after a transaction began:
        self.committed_transactions_trace.append(TA_id)

    def commit_transactions(
        self, TA_ids: list[int]
    ) -> dict[int, TransactionAbortedException | None]:
        """Commits the transactions <TA_ids> in the given order with one forced write of the log (group commit).

        For each transaction in order: it gets its commit timestamp and is validated; if the store has a log and the
        transaction wrote something, its log record is handed to the log, which buffers it; then its versions are
        installed, so that the next transaction of the group is validated against it. A transaction that fails
        validation, or whose record the log refuses (a value its format cannot write), is aborted alone; the rest of
        the group goes on. The same holds if the validation of a transaction or building its log record raises an
        ordinary error (a subclass of Exception), e.g. when a where clause read by the transaction cannot be
        evaluated on a version installed earlier in the group (an object without the attribute): nothing of the
        transaction was handed to the log yet, so it is aborted alone, with the error as the cause of its outcome.
        After the last transaction the log is forced to disk once, if a record was handed to it; then the
        :class:`Commit` journal entries follow, if the journal is kept.

        Within the call the versions are in place before their records are on disk. This is not observable: the
        store runs one call at a time, and the call returns only after the forced write. If the forced write fails,
        or the log fails to take a record for another reason than a refused value, or the call is interrupted after
        the first record was handed to the log, the store stops as for :meth:`commit_transaction`
        (:class:`LogWriteFailedError`, an interrupt is passed on) and no outcome is returned.

        A :class:`~system.query_processing.queues.durable_queues.DurableQueue` also forces its records to disk by
        itself once more than its ``memory_limit`` are buffered, so a larger group may cost more than one forced
        write, all within the call.

        The ids are not checked in advance: a duplicate, unknown or already committed id raises RuntimeError or fails
        an assert in the middle of the loop. The same holds for an error raised while the versions of a transaction
        are installed, i.e. after its record was handed to the log, and for anything that is not a subclass of
        Exception (an interrupt). The transactions before it have their versions installed, but no :class:`Commit`
        journal entry. If a record was handed to the log already, the store stays stopped, as the records were not
        forced to disk; otherwise those transactions count as committed and the store goes on.

        @param TA_ids: the ids of the transactions to commit, in commit order
        @return: one entry per id in the given order: None if the transaction committed (and is durable), otherwise
        the :class:`TransactionAbortedException` that tells why it was aborted, with the error as its cause for a
        value the log refused or an error raised before the record was handed to the log
        """
        self._refuse_if_stopped()

        outcomes: dict[int, TransactionAbortedException | None] = {}

        # the committed transactions with their commit timestamps, for the journal after the forced write:
        committed: list[tuple[int, int]] = []

        # whether a record was handed to the log and still waits for the forced write:
        records_pending: bool = False

        log: ReadWriteQueue[dict[str, Any]] | None = self.log
        TA_id: int
        for TA_id in TA_ids:
            assert TA_id in self.TD, f"transaction {TA_id} not found in the system"
            if self.TD[TA_id].committed_timestamp is not None:
                raise RuntimeError(f"transaction {TA_id} committed already")

            # 1. validation phase, against the store including the transactions committed earlier in this call; the
            # log record is built here as well, so that everything up to the hand-over to the log is in one place:
            commit_timestamp: int = self._get_next_TA_id()
            record: dict[str, Any] | None = None
            try:
                valid: bool = self._validate_transaction(
                    TA_id, commit_timestamp_for_this_TA=commit_timestamp
                )
                if valid and log is not None and len(self.TD[TA_id].write_set) > 0:
                    record = self._log_record(TA_id, commit_timestamp)
            except Exception as error:
                # nothing of this transaction was handed to the log yet, so the error concerns it alone: abort it
                self._abort_in_group(TA_id, records_pending)
                failed: TransactionAbortedException = TransactionAbortedException(
                    f"Transaction {TA_id} was aborted, as committing it raised an error: {error}"
                )
                failed.__cause__ = error
                outcomes[TA_id] = failed
                continue

            # validation returned a conflict with another transaction:
            if not valid:
                self._abort_in_group(TA_id, records_pending)
                outcomes[TA_id] = TransactionAbortedException(
                    f"validation failed, Transaction {TA_id} failed the validation phase and therefore was aborted "
                    f"due to a conflict with another transaction"
                )
                continue

            # I. hand the record to the log; it is forced to disk after the loop:
            if log is not None and record is not None:
                # from here until the forced write, the outcome of the group is open: if anything fails or
                # interrupts in between, the store stays stopped
                self.stopped = True
                try:
                    log.insert(record)
                except ValueError as error:
                    # the log refused the record, so it holds nothing of this transaction: abort it alone
                    self._abort_in_group(TA_id, records_pending)
                    aborted: TransactionAbortedException = TransactionAbortedException(
                        f"Transaction {TA_id} was aborted, as the log refused its record: {error}"
                    )
                    aborted.__cause__ = error
                    outcomes[TA_id] = aborted
                    continue
                except Exception as error:
                    raise LogWriteFailedError(
                        f"the log record of transaction {TA_id} could not be written; the store is stopped: {error}"
                    ) from error
                records_pending = True

            # II. install the versions, so that the next transaction is validated against them:
            self._install_versions(TA_id, commit_timestamp)
            outcomes[TA_id] = None
            committed.append((TA_id, commit_timestamp))

        # one forced write for all records of the group:
        if log is not None and records_pending:
            try:
                log.flush()
            except Exception as error:
                raise LogWriteFailedError(
                    f"the log records of the group could not be forced to disk; the store is stopped, as it is "
                    f"unknown whether its transactions that wrote something committed: {error}"
                ) from error

        # post: every transaction reported as committed is durable
        self.stopped = False

        # append the Commit entries to the journal, if it is kept:
        if self.record_journal:
            commit_timestamp_of_TA: int
            for TA_id, commit_timestamp_of_TA in committed:
                self.journal.put(
                    TA_id, Commit(TA_id=TA_id, commit_timestamp=commit_timestamp_of_TA)
                )

        return outcomes

    def _abort_in_group(self, TA_id: int, records_pending: bool) -> None:
        """Aborts TA <TA_id> inside :meth:`commit_transactions`. :meth:`abort_transaction` refuses to run while the
        store is stopped, so the flag is cleared for the abort and set again afterwards (also if the abort is
        interrupted) as long as records of the group wait for the forced write.

        @param TA_id: the id of the transaction to abort
        @param records_pending: whether records of earlier transactions of the group wait for the forced write
        """
        self.stopped = False
        try:
            self.abort_transaction(TA_id)
        finally:
            self.stopped = records_pending

    def abort_transaction(self, TA_id: int) -> None:
        """See :meth:`ACIDStore.abort_transaction`.

        Raises RuntimeError if the transaction has committed already. Otherwise writes an :class:`Abort` journal
        entry if the journal is kept, removes every work-in-progress version created by the transaction, and deletes
        the transaction from the transaction dictionary.
        """
        self._refuse_if_stopped()

        assert TA_id in self.TD, f"transaction {TA_id} not found in the system"

        # a committed transaction cannot be aborted: its versions are visible to others, and the work-in-progress
        # versions of the objects it wrote may belong to other transactions by now:
        if self.TD[TA_id].committed_timestamp is not None:
            raise RuntimeError(f"transaction {TA_id} committed already")

        # append Abort entry to the journal, if it is kept:
        if self.record_journal:
            self.journal.put(TA_id, Abort(TA_id=TA_id))

        # and now for the store:

        # remove all wip-entries from the system for all objects updated by this TA (by setting these wip-entries to
        # None):
        # i.e. we do not want to keep any changes made by this TA, this is important to allow other TAs to modify
        # the objects again
        object_id: str
        for object_id in self.TD[TA_id].write_set:
            self.key_value_store[object_id].wip = None

        # remove the transaction from the transaction dictionary (TD):
        del self.TD[TA_id]

    # operations without a transaction id (see the class docstring):

    def _refuse_without_autocommit(self, operation: str) -> None:
        """Raises RuntimeError if operation <operation>, called without a transaction id, needs autocommit and
        autocommit is off.

        @param operation: the name of the operation, used in the error message
        @raise RuntimeError: if autocommit is off
        """
        if not self.autocommit:
            raise RuntimeError(
                f"{operation} without a transaction id needs autocommit=True"
            )

    def _check_load_phase(self, operation: str) -> bool:
        """Decides how operation <operation>, called without a transaction id, runs, and refuses it if it may not run.

        @param operation: the name of the operation, used in the error message
        @return: True if it loads the initial state (autocommit is off and no transaction has begun yet), False if it
        runs as a transaction of its own (autocommit is on)
        @raise RuntimeError: if autocommit is off and a transaction has begun already
        """
        if self.autocommit:
            return False

        # the counter starts at 1; begin_transaction and commit_transaction advance it, and recovery does if the log
        # holds a commit. So it is still 1 as long as no transaction has begun since the store was created and the
        # log it was recovered from, if any, holds only initial loads:
        if self.TA_id != 1:
            raise RuntimeError(
                f"{operation} without a transaction id needs autocommit=True once a transaction has begun"
            )
        return True

    def _run_as_own_transaction[T](self, operation: Callable[[int], T]) -> T:
        """Runs <operation> as a transaction of its own: begins a transaction, passes its id to <operation> and
        commits it.

        If <operation> raises, the transaction is aborted (unless the store aborted it already) and the exception is
        passed on. The commit cannot fail validation: the store runs one call at a time, so no transaction commits
        between the begin and the commit of this one. It can fail in the log, as every commit can (see
        :meth:`commit_transaction`).

        @param operation: the operation to run, called with the id of the new transaction
        @return: the result of <operation>
        """
        TA_id: int = self.begin_transaction()
        try:
            result: T = operation(TA_id)
        except BaseException:
            # also on an interrupt (e.g. Ctrl-C between two objects of a long bulkload), as the caller does not know
            # the id of the transaction and could not end it; update_object and delete_object abort the transaction
            # themselves on a conflict:
            if TA_id in self.TD:
                self.abort_transaction(TA_id)
            raise
        self.commit_transaction(TA_id)
        return result

    def _visible_version(self, object_id: str, TA_id: int) -> object:
        """Returns the version of object <object_id> visible to TA <TA_id>; raises KeyError if there is none.

        @param object_id: the object id of the object to be read
        @param TA_id: the transaction id of the reading transaction
        @return: the visible version of the object
        @raise KeyError: if the object does not exist or is deleted in the snapshot of TA <TA_id>
        """
        _object: object | None = (
            self._get_visible_object_version(object_id, TA_id)
            if object_id in self.key_value_store
            else None
        )
        if _object is None:
            raise KeyError(f"object {object_id} not found in the store")
        return _object

    def _load(self, object_id: str, _object: object) -> None:
        """Stores object <object_id> as part of the initial state, i.e. as a committed version with start timestamp 0
        (see :meth:`VersionedKeyValueStore.put`).

        @param object_id: the object id of the new object
        @param _object: the new object
        """
        super().put(object_id, _object)

    def _load_with_log_record(
        self, log: ReadWriteQueue[dict[str, Any]], objects: list[tuple[str, object]]
    ) -> None:
        """Loads <objects> as part of the initial state and writes one log record for all of them first, in the same
        form as the record of a commit (see :meth:`_log_record`), with transaction id 0 and commit timestamp 0; its
        updates hold the objects in the order of <objects>. Example::

            {"ta_id": 0, "commit_timestamp": 0, "updates": {"a": 1, "b": 2}, "deletes": []}

        The order is the one of a commit: every object id is checked, every value is copied, the record is built
        from the copies, handed to the log and forced to disk, and only then are the copies installed. If the log
        refuses the record (a value its format cannot write), nothing is loaded and the store goes on. Any other
        failure from handing over the record until all copies are installed leaves the store stopped, as a failed
        commit does.

        @param log: the log of the store
        @param objects: the (object id, object) pairs to load
        @raise KeyError: if an object id exists in the store or occurs twice in <objects>; nothing is written
        @raise ValueError: if the log refuses the record; nothing is loaded
        @raise LogWriteFailedError: if the record could not be written or forced to disk; the store is stopped
        """
        # check every object id before anything is written:
        seen: set[str] = set()
        object_id: str
        for object_id, _ in objects:
            if object_id in self.key_value_store or object_id in seen:
                raise KeyError(f"object {object_id} already exists in the store")
            seen.add(object_id)

        # copy every value, as the base class does, so that a caller that changes it later changes neither the
        # record nor the store:
        copies: list[tuple[str, object]] = [
            (object_id, copy.deepcopy(_object)) for object_id, _object in objects
        ]
        record: dict[str, Any] = {
            "ta_id": 0,
            "commit_timestamp": 0,
            "updates": dict(copies),
            "deletes": [],
        }

        # from here until all copies are installed, the outcome of the load is open: if anything fails or
        # interrupts in between, the store stays stopped
        self.stopped = True

        try:
            log.insert(record)
        except ValueError:
            # the log refused the record (a value its format cannot write), so nothing reached the disk: nothing is
            # loaded and the store goes on
            self.stopped = False
            raise
        except Exception as error:
            # e.g. the log refuses every record since an earlier write failed
            raise LogWriteFailedError(
                f"the log record of the initial load could not be written; the store is stopped: {error}"
            ) from error

        try:
            log.flush()
        except Exception as error:
            # the record may or may not be on disk; only the log can tell, after a restart
            raise LogWriteFailedError(
                f"the log record of the initial load could not be forced to disk; the store is stopped, as it is "
                f"unknown whether the objects were loaded: {error}"
            ) from error

        # post: the record is on disk; install the copies (the base class copies each one once more):
        _object: object
        for object_id, _object in copies:
            self._load(object_id, _object)

        # the load is complete:
        self.stopped = False

    def put(self, object_id: str, _object: object) -> None:
        """See :meth:`VersionedKeyValueStore.put`.

        Without autocommit, only allowed before the first transaction begins (it then loads the initial state as in
        the base class, or raises LogWriteFailedError if the store is stopped); raises RuntimeError afterwards, also
        if the store is stopped. With a log, it first writes one log record with the object and forces it to disk (see
        :meth:`_load_with_log_record`): each put costs one forced write, so :meth:`bulkload` is the path for loading
        much data; ValueError if the log refuses the value (nothing is loaded). With autocommit, inserts the object in
        a transaction of its own; raises KeyError if the object exists (a deleted object can be inserted again), and
        :class:`TransactionAbortedException` if an open transaction is writing it.
        """
        if self._check_load_phase("put"):
            self._refuse_if_stopped()
            if self.log is not None:
                self._load_with_log_record(self.log, [(object_id, _object)])
            else:
                self._load(object_id, _object)
            return
        self._run_as_own_transaction(
            lambda TA_id: self.insert_object(object_id, _object, TA_id)
        )

    def bulkload(self, input_data: Iterator[tuple[str, object]]) -> None:
        """See :meth:`Index.bulkload`.

        Without autocommit, only allowed before the first transaction begins (it then raises LogWriteFailedError if the
        store is stopped); raises RuntimeError afterwards, also if the store is stopped. Without a log, one put per
        object, as in the base class: an error ends the load and keeps the objects loaded before. With a log, all or
        none: it writes one log record with all objects and forces it to disk before any of them is loaded (one forced
        write for the whole load, see :meth:`_load_with_log_record`); raises KeyError if an object exists or occurs
        twice in <input_data>, and ValueError if the log refuses a value; an empty <input_data> writes no record. With
        autocommit, inserts all objects in one transaction, all or none: raises KeyError if an object exists or occurs
        twice in <input_data>, and :class:`TransactionAbortedException` if an open transaction is writing one of them;
        an empty <input_data> still runs an (empty) transaction.
        """
        if self._check_load_phase("bulkload"):
            self._refuse_if_stopped()
            if self.log is None:
                super().bulkload(input_data)
                return

            # read the whole input first, as the one record holds all objects; an empty load writes no record:
            objects: list[tuple[str, object]] = list(input_data)
            if len(objects) > 0:
                self._load_with_log_record(self.log, objects)
            return

        def insert_all(TA_id: int) -> None:
            """Inserts every object of <input_data> in TA <TA_id>."""
            for object_id, _object in input_data:
                self.insert_object(object_id, _object, TA_id)

        self._run_as_own_transaction(insert_all)

    def get(self, object_id: str) -> Iterator[object]:
        """See :meth:`VersionedKeyValueStore.get`.

        Reads at the call, not when the returned iterator is advanced, and raises at the call. Returns a deep copy of
        the object, as the base class does. Without autocommit, only allowed before the first transaction begins (it
        then reads as the base class does, KeyError if the object does not exist, or raises LogWriteFailedError if the
        store is stopped); raises RuntimeError afterwards, also if the store is stopped. With autocommit, reads the
        newest committed version in a transaction of its own; raises KeyError if the object does not exist or is
        deleted.
        """
        if self._check_load_phase("get"):
            self._refuse_if_stopped()
            # read now, so that the iterator returns the initial state even if it is advanced after transactions ran:
            return iter(list(super().get(object_id)))
        _object: object = self._run_as_own_transaction(
            lambda TA_id: self._visible_version(object_id, TA_id)
        )
        # a deep copy, as the base class returns, so that a caller that changes it does not change the store:
        return iter([copy.deepcopy(_object)])

    def delete(self, object_id: str, _object: object = None) -> None:
        """See :meth:`VersionedKeyValueStore.delete`.

        Without autocommit, always raises RuntimeError: the initial state needs no delete. With autocommit, deletes
        the object in a transaction of its own; raises KeyError if the object does not exist or is deleted already,
        and :class:`TransactionAbortedException` if an open transaction is writing it.
        """
        assert _object is None

        # without autocommit, there is no delete outside a transaction:
        self._refuse_without_autocommit("delete")

        def delete_visible(TA_id: int) -> None:
            """Deletes the object in TA <TA_id>; raises KeyError if TA <TA_id> does not see it."""
            # raises KeyError if TA <TA_id> does not see the object:
            self._visible_version(object_id, TA_id)
            self.delete_object(object_id, TA_id)

        self._run_as_own_transaction(delete_visible)
