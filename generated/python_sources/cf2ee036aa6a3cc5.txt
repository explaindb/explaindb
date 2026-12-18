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

# Test modules use self-documenting method/class names and module-level
# fixtures, so pylint's naming and docstring checks are relaxed here.
# pylint: disable=invalid-name,missing-class-docstring,missing-function-docstring
"""Tests for basic key-value store operations."""

import contextlib
import io
import os
import re
import tempfile
import unittest
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, NamedTuple

from system.interfaces.indexing.Index import IndexProperties, KeyValueStore
from system.query_processing.predicates import WHERE_Clause
from system.query_processing.queues.durable_queues import (
    DurableQueue,
    JsonLinesFormat,
    QueueUnusableError,
)
from system.query_processing.queues.list_queues import ListQueue
from system.stores.IndexedMVCC import IndexedTransactionalKeyValueStore
from system.stores.VersionedKeyValueStore import VersionedKeyValueStore
from system.stores.MVCC import (
    IsolationLevel,
    JournalEntry,
    LogWriteFailedError,
    TransactionAbortedException,
    TransactionalKeyValueStore,
    Begin,
    Commit,
    Abort,
    Delete,
    Update,
)
from faker import Faker

from system.tests.abstract_unit_test import AbstractUnitTest
from system.tests.stores.test_store_reads_return_copies import MutableStuff

Faker.seed(42)


class StoreTestBasics(AbstractUnitTest):

    def test_KeyValueStore_basics(self):
        """Test basic bulkload functionality of KeyValueStore"""
        # run the same checks on all three store variants; the indexed store overrides the loading only to maintain
        # its indexes and has none here, so all three must behave identically:
        kvs: VersionedKeyValueStore
        for kvs in [
            VersionedKeyValueStore(),
            TransactionalKeyValueStore(),
            IndexedTransactionalKeyValueStore(),
        ]:
            # bulkload 100 (key, Stuff) pairs outside of any transaction:
            kvs.bulkload(self._create_fake_data().__iter__())
            self.assertEqual(kvs.size(), 100)

            # inspect the internal layout of every object: the key is a string, and the object has exactly
            # one committed version (no history yet, as nothing was updated):
            for key, value in kvs.key_value_store.items():
                self.assertIsInstance(key, str)
                entries = value.committed
                self.assertIsInstance(entries, list)
                self.assertEqual(len(entries), 1)

                # this single version is an update entry holding a Stuff object; it is valid from timestamp 0 on,
                # i.e. it is visible to every transaction (the plain assert lets the type checker see the class):
                entry = entries[0]
                self.assertIsInstance(entry, VersionedKeyValueStore.UpdateEntry)
                assert isinstance(entry, VersionedKeyValueStore.UpdateEntry)
                self.assertIsInstance(entry.value, StoreTestBasics.Stuff)
                self.assertEqual(entry.start_validity, 0)

                # the public get() returns the same value as the internal version entry:
                self.assertEqual(list(kvs.get(key))[0], entry.value)

    def test_get_of_an_object_without_committed_value_raises_key_error(self) -> None:
        """get raises KeyError for an object the store has an entry for but no committed value: its newest committed
        version is a delete marker, or it has no committed version at all, as an insert of a transaction of
        TransactionalKeyValueStore leaves it before the transaction commits or after it aborts. The error is raised
        when the returned iterator is advanced, not at the call. A deleted object still counts for size.
        """
        with self.subTest(case="delete marker"):
            # put A and delete it again, which appends a delete marker as its newest committed version:
            store: VersionedKeyValueStore = VersionedKeyValueStore()
            store.put("A", self.Stuff(1, 2))
            store.delete("A")

            # get of A returns an iterator without an error; advancing it raises KeyError:
            values: Iterator[object] = store.get("A")
            with self.assertRaises(KeyError) as context:
                next(values)
            self.assertEqual(
                context.exception.args[0],
                "object A has no committed value in the store",
            )

            # the entry of A stays in the store and counts for size, so the message does not say "not found":
            self.assertEqual(store.size(), 1)

        # an insert of a transaction leaves only a work-in-progress version until the transaction commits, and no
        # version at all after it aborts:
        case: str
        wip: VersionedKeyValueStore.VersionEntry | None
        for case, wip in [
            (
                "insert not committed yet",
                VersionedKeyValueStore.UpdateEntry(
                    start_validity=1, value=self.Stuff(5, 6)
                ),
            ),
            ("insert aborted", None),
        ]:
            with self.subTest(case=case):
                # give B no committed version:
                store = VersionedKeyValueStore()
                store.key_value_store["B"] = VersionedKeyValueStore.KVStoreEntry(
                    committed=[], wip=wip
                )

                # get of B returns an iterator without an error; advancing it raises KeyError:
                values = store.get("B")
                with self.assertRaises(KeyError) as context:
                    next(values)
                self.assertEqual(
                    context.exception.args[0],
                    "object B has no committed value in the store",
                )

    def test_delete_of_an_object_without_committed_value_raises_key_error(
        self,
    ) -> None:
        """delete raises KeyError for an object the store has an entry for but no committed value: its newest
        committed version is a delete marker, or it has no committed version at all, as an insert of a transaction of
        TransactionalKeyValueStore leaves it before the transaction commits or after it aborts. The entry of the
        object stays unchanged. Deleting an object with a committed value appends exactly one delete marker.
        """
        with self.subTest(case="delete marker"):
            # put A and delete it again:
            store: VersionedKeyValueStore = VersionedKeyValueStore()
            store.put("A", self.Stuff(1, 2))
            store.delete("A")

            # A now has exactly two committed versions, its value followed by one delete marker:
            committed: list[VersionedKeyValueStore.VersionEntry] = (
                store.key_value_store["A"].committed
            )
            versions: list[VersionedKeyValueStore.VersionEntry] = list(committed)
            self.assertEqual(len(versions), 2)
            self.assertIsInstance(versions[0], VersionedKeyValueStore.UpdateEntry)
            self.assertIsInstance(versions[1], VersionedKeyValueStore.DeleteEntry)

            # a second delete of A raises KeyError:
            with self.assertRaises(KeyError) as context:
                store.delete("A")
            self.assertEqual(
                context.exception.args[0],
                "object A has no committed value in the store",
            )

            # the committed versions of A are still the same two entries, no second delete marker was appended:
            self.assertEqual(len(committed), 2)
            self.assertIs(committed[0], versions[0])
            self.assertIs(committed[1], versions[1])

        # an insert of a transaction leaves only a work-in-progress version until the transaction commits, and no
        # version at all after it aborts:
        case: str
        wip: VersionedKeyValueStore.VersionEntry | None
        for case, wip in [
            (
                "insert not committed yet",
                VersionedKeyValueStore.UpdateEntry(
                    start_validity=1, value=self.Stuff(5, 6)
                ),
            ),
            ("insert aborted", None),
        ]:
            with self.subTest(case=case):
                # give B no committed version:
                store = VersionedKeyValueStore()
                store.key_value_store["B"] = VersionedKeyValueStore.KVStoreEntry(
                    committed=[], wip=wip
                )

                # delete of B raises KeyError:
                with self.assertRaises(KeyError) as context:
                    store.delete("B")
                self.assertEqual(
                    context.exception.args[0],
                    "object B has no committed value in the store",
                )

                # the entry of B is unchanged: no committed version was appended, and the work-in-progress version
                # is still the same object (or still None):
                self.assertEqual(store.key_value_store["B"].committed, [])
                self.assertIs(store.key_value_store["B"].wip, wip)

    def test_TransactionalKeyValueStore(self):
        """A new transactional store is empty and hands out the transaction ids 1, 2, ... in this order."""
        tkvs: TransactionalKeyValueStore = TransactionalKeyValueStore()
        self.assertEqual(tkvs.size(), 0)

        # the transaction id counter starts at 1; each call returns the current value and then increments it:
        self.assertEqual(tkvs.TA_id, 1)
        self.assertEqual(tkvs._get_next_TA_id(), 1)
        self.assertEqual(tkvs._get_next_TA_id(), 2)

        # handing out ids starts no transaction: the transaction dictionary TD, the trace of committed transactions
        # and the journal stay empty:
        self.assertEqual(tkvs.TD, {})
        self.assertEqual(tkvs.committed_transactions_trace, [])
        self.assertEqual(tkvs.journal.size(), 0)

    def test_begin_transaction(self):
        """`begin_transaction` adds the TA to the transaction dictionary with a read clause set, a write set and no
        commit timestamp. It also stores the position in the commit trace of the last TA that had committed when it
        began (-1 if none); this position does not change when the TA itself commits while a second TA runs.

        TA 1                                TA 2
        begin
                                            begin
        commit
        """
        tkvs = TransactionalKeyValueStore()
        TA_ID: int = tkvs.begin_transaction()

        # check store:
        self.assertEqual(len(tkvs.key_value_store), 0)
        self.assertIn(TA_ID, tkvs.TD)
        TD_entry = tkvs.TD[TA_ID]
        self.assertIsInstance(TD_entry.read_clauses, set)
        self.assertIsInstance(TD_entry.write_set, set)
        self.assertIsNone(TD_entry.committed_timestamp)
        self.assertEqual(TD_entry.last_committed_TA_index_in_TA_trace, -1)

        # start a second TA, then commit TA 1 while TA 2 is still running:
        tkvs.begin_transaction()
        tkvs.commit_transaction(TA_ID)

        # TA 1's own commit does not change the trace position it stored at its begin:
        self.assertEqual(tkvs.TD[TA_ID].last_committed_TA_index_in_TA_trace, -1)

    def test_show_transaction_dictionary_prints_one_entry_per_transaction(self) -> None:
        """`show_transaction_dictionary` prints a heading and then the transaction dictionary: one entry per TA,
        sorted by transaction id, with its write set and its commit timestamp.

        TA 1                                TA 2
        begin
                                            begin
                                            insert B
                                            commit
        """
        tkvs: TransactionalKeyValueStore = TransactionalKeyValueStore()
        TA_1: int = tkvs.begin_transaction()
        TA_2: int = tkvs.begin_transaction()

        # TA 2 inserts B and commits, while TA 1 is still running:
        tkvs.update_object("B", StoreTestBasics.Stuff(1, 0), TA_2)
        tkvs.commit_transaction(TA_2)

        # capture what the method prints:
        output: io.StringIO = io.StringIO()
        with contextlib.redirect_stdout(output):
            tkvs.show_transaction_dictionary()
        printed: str = output.getvalue()

        # the heading comes first, then one entry per TA, sorted by transaction id:
        self.assertTrue(printed.startswith("Transaction dictionary:\n"))
        self.assertEqual(
            re.findall(r"(\d+): TDEntry\(", printed), [str(TA_1), str(TA_2)]
        )

        # TA 1 wrote nothing and has no commit timestamp yet; TA 2 wrote B and got the commit timestamp 3 from the
        # counter that also hands out the transaction ids:
        self.assertIn("write_set=set()", printed)
        self.assertIn("committed_timestamp=None", printed)
        self.assertIn("write_set={'B'}", printed)
        self.assertIn("committed_timestamp=3", printed)

    def test_journaling(self):
        """The journal holds one list of entries per TA: `Begin` at the start, then `Update` and `Delete` for its
        writes, and `Commit` with the commit timestamp or `Abort` at the end.

        TA 1                                TA 2
        begin
                                            begin
        commit (timestamp 3)
                                            update "a" to "b"
                                            update "b" to "c"
                                            delete "b"
                                            abort
        """

        tkvs = TransactionalKeyValueStore(record_journal=True)
        TA_ID: int = tkvs.begin_transaction()

        # check begin:
        self.assertEqual(tkvs.journal.size(), 1)
        self.assertEqual(len(list(tkvs.journal.get(TA_ID))), 1)
        self.assertEqual(list(tkvs.journal.get(TA_ID))[0], Begin(TA_id=TA_ID))

        TA_ID_2: int = tkvs.begin_transaction()
        # check second begin:
        self.assertEqual(tkvs.journal.size(), 2)
        self.assertEqual(len(list(tkvs.journal.get(TA_ID))), 1)
        self.assertEqual(len(list(tkvs.journal.get(TA_ID_2))), 1)
        self.assertEqual(list(tkvs.journal.get(TA_ID_2))[0], Begin(TA_id=TA_ID_2))

        tkvs.commit_transaction(TA_ID)
        # check commit; TA ids and commit timestamps share one counter, so after the two begins (ids 1 and 2)
        # the commit of TA 1 gets timestamp 3:
        self.assertEqual(tkvs.journal.size(), 2)
        self.assertEqual(len(list(tkvs.journal.get(TA_ID))), 2)
        self.assertEqual(
            list(tkvs.journal.get(TA_ID))[1], Commit(TA_id=TA_ID, commit_timestamp=3)
        )

        tkvs.update_object("a", "b", TA_ID_2)
        # check update:
        self.assertEqual(tkvs.journal.size(), 2)
        self.assertEqual(len(list(tkvs.journal.get(TA_ID_2))), 2)
        self.assertEqual(
            list(tkvs.journal.get(TA_ID_2))[1],
            Update(object_id="a", new_value="b", TA_id=TA_ID_2),
        )

        tkvs.update_object("b", "c", TA_ID_2)
        # check update:
        self.assertEqual(tkvs.journal.size(), 2)
        self.assertEqual(len(list(tkvs.journal.get(TA_ID_2))), 3)
        self.assertEqual(
            list(tkvs.journal.get(TA_ID_2))[2],
            Update(object_id="b", new_value="c", TA_id=TA_ID_2),
        )

        tkvs.delete_object("b", TA_ID_2)
        # check delete:
        self.assertEqual(tkvs.journal.size(), 2)
        self.assertEqual(
            list(tkvs.journal.get(TA_ID_2))[3], Delete(TA_id=TA_ID_2, object_id="b")
        )
        self.assertEqual(len(list(tkvs.journal.get(TA_ID_2))), 4)

        tkvs.abort_transaction(TA_ID_2)
        # check abort:
        self.assertEqual(tkvs.journal.size(), 2)
        self.assertEqual(list(tkvs.journal.get(TA_ID_2))[4], Abort(TA_id=TA_ID_2))
        self.assertEqual(len(list(tkvs.journal.get(TA_ID_2))), 5)

    def test_delete_object_of_an_unknown_object_id_raises_key_error_naming_it(
        self,
    ) -> None:
        """`delete_object` of an object id the store has no entry for raises KeyError with the message "object <id>
        not found in the store" and changes nothing: no entry in the store, no `Delete` in the journal, an empty write
        set, and the transaction stays open and can commit.

        T1
        begin
        delete "missing" -> KeyError
        commit (timestamp 2)
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in [
            TransactionalKeyValueStore,
            IndexedTransactionalKeyValueStore,
        ]:
            with self.subTest(store_class=store_class.__name__):
                # load one object, so the store is not empty, then begin T1:
                store: TransactionalKeyValueStore = store_class(record_journal=True)
                store.put("1", StoreTestBasics.Stuff(1, 1))
                T1: int = store.begin_transaction()

                # deleting the unknown "missing" raises KeyError with the message of the store, which names it:
                with self.assertRaises(KeyError) as context:
                    store.delete_object("missing", T1)
                self.assertEqual(
                    context.exception.args[0], "object missing not found in the store"
                )

                # nothing changed: no entry for "missing", only the Begin of T1 in its journal, an empty write set:
                self.assertNotIn("missing", store.key_value_store)
                self.assertEqual(list(store.journal.get(T1)), [Begin(TA_id=T1)])
                self.assertEqual(store.TD[T1].write_set, set())

                # T1 is still open and commits with the next counter value:
                self.assertIsNone(store.TD[T1].committed_timestamp)
                store.commit_transaction(T1)
                self.assertEqual(
                    list(store.journal.get(T1)),
                    [Begin(TA_id=T1), Commit(TA_id=T1, commit_timestamp=2)],
                )

    def test_delete_object_in_a_committed_transaction_raises_runtime_error_also_for_an_unknown_object_id(
        self,
    ) -> None:
        """`delete_object` in a committed transaction raises the RuntimeError "committed already" also for an object
        id the store has no entry for: the check of the transaction comes before the lookup of the object.

        T1
        begin
        commit
        delete "missing" -> RuntimeError
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in [
            TransactionalKeyValueStore,
            IndexedTransactionalKeyValueStore,
        ]:
            with self.subTest(store_class=store_class.__name__):
                # load one object, then begin and commit T1:
                store: TransactionalKeyValueStore = store_class()
                store.put("1", StoreTestBasics.Stuff(1, 1))
                T1: int = store.begin_transaction()
                store.commit_transaction(T1)

                # deleting the unknown "missing" in the committed T1 raises the RuntimeError:
                with self.assertRaises(RuntimeError) as context:
                    store.delete_object("missing", T1)
                self.assertEqual(
                    context.exception.args[0], f"transaction {T1} committed already"
                )

    def test_abort_transaction_of_a_committed_transaction_raises_runtime_error_and_changes_nothing(
        self,
    ) -> None:
        """`abort_transaction` of a committed transaction raises the RuntimeError "committed already" and changes
        nothing: the journal of the transaction still ends with its `Commit`, the transaction stays in the transaction
        dictionary, and the work-in-progress version another transaction wrote to the same object afterwards stays.

        T1                          T2
        begin
        update x
        commit
                                    begin
                                    update x
        abort -> RuntimeError
                                    commit
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in [
            TransactionalKeyValueStore,
            IndexedTransactionalKeyValueStore,
        ]:
            with self.subTest(store_class=store_class.__name__):
                # create the store; the indexed store gets an index on attribute a, so its index maintenance runs:
                store: TransactionalKeyValueStore = store_class(record_journal=True)
                if isinstance(store, IndexedTransactionalKeyValueStore):
                    store.create_index("a_idx", "a", "=")

                # T1 inserts x and commits with timestamp 2:
                T1: int = store.begin_transaction()
                store.update_object("x", StoreTestBasics.Stuff(1, 1), T1)
                store.commit_transaction(T1)

                # T2 begins afterwards and writes a work-in-progress version of x:
                T2: int = store.begin_transaction()
                store.update_object("x", StoreTestBasics.Stuff(2, 2), T2)
                wip_of_T2: VersionedKeyValueStore.VersionEntry | None = (
                    store.key_value_store["x"].wip
                )
                self.assertIsNotNone(wip_of_T2)

                # aborting the committed T1 raises the RuntimeError:
                with self.assertRaises(RuntimeError) as context:
                    store.abort_transaction(T1)
                self.assertEqual(
                    context.exception.args[0], f"transaction {T1} committed already"
                )

                # the journal of T1 still ends with its Commit and holds no Abort, and T1 is still known:
                journal_of_T1: list[object] = list(store.journal.get(T1))
                self.assertEqual(
                    journal_of_T1[-1], Commit(TA_id=T1, commit_timestamp=2)
                )
                self.assertNotIn(Abort(TA_id=T1), journal_of_T1)
                self.assertIn(T1, store.TD)

                # the work-in-progress version of x is still the one T2 wrote:
                self.assertIs(store.key_value_store["x"].wip, wip_of_T2)

                # T2 commits with the next counter value, so x has the two committed versions of T1 and T2:
                store.commit_transaction(T2)
                self.assertEqual(
                    [
                        version.start_validity
                        for version in store.key_value_store["x"].committed
                    ],
                    [2, 4],
                )

                # a new transaction finds the version of T2 by a == 2; in the indexed store this read uses the index,
                # so the refused abort left the index entry of T2's version in place:
                T3: int = store.begin_transaction()
                self.assertEqual(
                    store.read_objects(T3, WHERE_Clause("a", "==", 2)),
                    [("x", StoreTestBasics.Stuff(2, 2))],
                )
                store.commit_transaction(T3)

    def test_commit_transaction_of_a_committed_transaction_raises_runtime_error_and_changes_nothing(
        self,
    ) -> None:
        """`commit_transaction` of a committed transaction raises the RuntimeError "committed already" and changes
        nothing: the journal of the transaction holds one `Commit`, the trace of committed transactions lists the
        transaction once, and no value of the counter for transaction ids and commit timestamps is used. This holds
        for a transaction that only began and for one that also wrote an object (`update x` after `begin`).

        T1
        begin
        commit
        commit -> RuntimeError
        """
        store_class: type[TransactionalKeyValueStore]
        writes: bool
        for store_class in [
            TransactionalKeyValueStore,
            IndexedTransactionalKeyValueStore,
        ]:
            for writes in [False, True]:
                with self.subTest(store_class=store_class.__name__, writes=writes):
                    # create the store; the indexed store gets an index on attribute a:
                    store: TransactionalKeyValueStore = store_class(record_journal=True)
                    if isinstance(store, IndexedTransactionalKeyValueStore):
                        store.create_index("a_idx", "a", "=")

                    # T1 begins, writes x in the writing case, and commits:
                    T1: int = store.begin_transaction()
                    if writes:
                        store.update_object("x", StoreTestBasics.Stuff(1, 1), T1)
                    store.commit_transaction(T1)
                    counter_before: int = store.TA_id

                    # committing T1 a second time raises the RuntimeError:
                    with self.assertRaises(RuntimeError) as context:
                        store.commit_transaction(T1)
                    self.assertEqual(
                        context.exception.args[0],
                        f"transaction {T1} committed already",
                    )

                    # the journal of T1 holds exactly one Commit, and the trace lists T1 exactly once:
                    commits: list[object] = [
                        entry
                        for entry in store.journal.get(T1)
                        if isinstance(entry, Commit)
                    ]
                    self.assertEqual(commits, [Commit(TA_id=T1, commit_timestamp=2)])
                    self.assertEqual(store.committed_transactions_trace, [T1])

                    # the refused commit used no counter value:
                    self.assertEqual(store.TA_id, counter_before)

    def test_update_journal_entry_keeps_the_value_the_caller_changes_afterwards(
        self,
    ) -> None:
        """The `Update` journal entry holds a deep copy of the value: a change the caller makes to its object
        afterwards, also to a list inside it, reaches neither the journal nor the store.

        T1
        begin
        update x to MutableStuff(1, 1, [1])
        caller sets a to 99 and appends 99 to c
        commit
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in [
            TransactionalKeyValueStore,
            IndexedTransactionalKeyValueStore,
        ]:
            with self.subTest(store_class=store_class.__name__):
                # create the store; the indexed store gets an index on attribute a:
                store: TransactionalKeyValueStore = store_class(record_journal=True)
                if isinstance(store, IndexedTransactionalKeyValueStore):
                    store.create_index("a_idx", "a", "=")

                # T1 begins and updates x with an object the caller keeps, then the caller changes that object and
                # the list inside it:
                T1: int = store.begin_transaction()
                stuff: MutableStuff = MutableStuff(1, 1, [1])
                store.update_object("x", stuff, T1)
                stuff.a = 99
                stuff.c.append(99)
                store.commit_transaction(T1)

                # the Update entry still holds the value at the time of the update, in an object and a list of its
                # own:
                updates: list[Update] = [
                    entry
                    for entry in store.journal.get(T1)
                    if isinstance(entry, Update)
                ]
                self.assertEqual(len(updates), 1)
                journaled: MutableStuff = updates[0].new_value
                self.assertEqual(journaled, MutableStuff(1, 1, [1]))
                self.assertIsNot(journaled, stuff)
                self.assertIsNot(journaled.c, stuff.c)

                # the store holds the same value: a new transaction finds x by a == 1 (in the indexed store through
                # the index):
                T2: int = store.begin_transaction()
                self.assertEqual(
                    store.read_objects(T2, WHERE_Clause("a", "==", 1)),
                    [("x", MutableStuff(1, 1, [1]))],
                )
                store.commit_transaction(T2)

    class Uncopyable:
        """An object whose deep copy raises a ValueError."""

        def __deepcopy__(self, memo: dict[int, object]) -> "StoreTestBasics.Uncopyable":
            """Raises ValueError("cannot be copied")."""
            raise ValueError("cannot be copied")

    def test_update_object_with_a_value_that_cannot_be_copied_changes_nothing(
        self,
    ) -> None:
        """`update_object` with a value whose deep copy raises passes that exception on and changes nothing: the
        journal of the transaction holds only its `Begin` and its write set is empty; a new object x does not enter
        the store, and an existing x keeps its committed version and gets no work-in-progress version, so a new
        transaction still finds it by a == 1 (in the indexed store through the index). The transaction can still
        commit.

        T0 (only if x exists)       T1
        begin
        update x to Stuff(1, 1)
        commit
                                    begin
                                    update x to Uncopyable() -> ValueError
                                    commit
        """
        store_class: type[TransactionalKeyValueStore]
        existing: bool
        for store_class in [
            TransactionalKeyValueStore,
            IndexedTransactionalKeyValueStore,
        ]:
            for existing in [False, True]:
                with self.subTest(store_class=store_class.__name__, existing=existing):
                    # create the store; the indexed store gets an index on attribute a:
                    store: TransactionalKeyValueStore = store_class(record_journal=True)
                    if isinstance(store, IndexedTransactionalKeyValueStore):
                        store.create_index("a_idx", "a", "=")

                    # if x exists, T0 inserts it and commits with timestamp 2:
                    if existing:
                        T0: int = store.begin_transaction()
                        store.update_object("x", self.Stuff(1, 1), T0)
                        store.commit_transaction(T0)

                    # T1 begins; its update of x with an object that cannot be copied raises the ValueError:
                    T1: int = store.begin_transaction()
                    with self.assertRaises(ValueError) as context:
                        store.update_object("x", StoreTestBasics.Uncopyable(), T1)
                    self.assertEqual(context.exception.args[0], "cannot be copied")

                    # neither the journal nor the write set of T1 hold a trace of the update:
                    self.assertEqual(list(store.journal.get(T1)), [Begin(TA_id=T1)])
                    self.assertEqual(store.TD[T1].write_set, set())

                    # the store is unchanged: a new x is missing; an existing x has only the version of T0 and no
                    # work-in-progress version:
                    if not existing:
                        self.assertNotIn("x", store.key_value_store)
                    else:
                        self.assertEqual(
                            store.key_value_store["x"].committed,
                            [
                                VersionedKeyValueStore.UpdateEntry(
                                    start_validity=2, value=self.Stuff(1, 1)
                                )
                            ],
                        )
                        self.assertIsNone(store.key_value_store["x"].wip)

                    # T1 still commits, with the next counter value as commit timestamp (2 without T0, 4 after it):
                    store.commit_transaction(T1)
                    self.assertEqual(
                        list(store.journal.get(T1)),
                        [
                            Begin(TA_id=T1),
                            Commit(TA_id=T1, commit_timestamp=4 if existing else 2),
                        ],
                    )

                    # a new transaction finds x by a == 1 exactly if it exists (in the indexed store through the
                    # index):
                    T2: int = store.begin_transaction()
                    self.assertEqual(
                        store.read_objects(T2, WHERE_Clause("a", "==", 1)),
                        [("x", self.Stuff(1, 1))] if existing else [],
                    )
                    store.commit_transaction(T2)

    def test_IndexedTransactionalKeyValueStore_basics(self):
        """A new indexed store has no indexes; `create_index` adds an index to both catalogues, `drop_index` removes
        it from both.
        """
        # a new store has no indexes: both index catalogues, by name and by (attribute, operator), are empty:
        itkvs: IndexedTransactionalKeyValueStore = IndexedTransactionalKeyValueStore()
        self.assertEqual(itkvs.indexes_by_name, {})
        self.assertEqual(itkvs.indexes_by_properties, {})

        # create an index for equality predicates on attribute "a"; it is listed in both catalogues:
        itkvs.create_index("a_idx", "a", "=")
        self.assertEqual(list(itkvs.indexes_by_name), ["a_idx"])
        self.assertEqual(
            itkvs.indexes_by_properties, {IndexProperties("a", "="): "a_idx"}
        )

        # dropping it removes it from both catalogues again:
        itkvs.drop_index("a_idx")
        self.assertEqual(itkvs.indexes_by_name, {})
        self.assertEqual(itkvs.indexes_by_properties, {})


class OperationsWithoutTransactionTest(AbstractUnitTest):
    """put, bulkload, get and delete without a transaction id, and read_objects, update_object and delete_object with
    the transaction id None, in the transactional stores: without autocommit, put, bulkload and get load the initial
    state before the first transaction and are refused afterwards, while delete and the three calls with None are
    always refused; with autocommit each one runs as a transaction of its own.
    """

    # the store classes the tests run on (the indexed store must behave like its base class here):
    STORE_CLASSES: list[type[TransactionalKeyValueStore]] = [
        TransactionalKeyValueStore,
        IndexedTransactionalKeyValueStore,
    ]

    @staticmethod
    def _open_transactions(store: TransactionalKeyValueStore) -> set[int]:
        """Returns the ids of the transactions of <store> that have begun and have neither committed nor aborted.

        @param store: the store to inspect
        @return: the ids of the open transactions
        """
        return {
            TA_id
            for TA_id, entry in store.TD.items()
            if entry.committed_timestamp is None
        }

    @staticmethod
    def _read_all_in_new_transaction(
        store: TransactionalKeyValueStore,
    ) -> dict[str, object]:
        """Reads all objects in a new transaction of <store>, commits it and returns what it saw.

        @param store: the store to read
        @return: a dictionary from the object id to the object visible to the new transaction
        """
        TA_id: int = store.begin_transaction()
        visible: dict[str, object] = dict(store.read_objects(TA_id))
        store.commit_transaction(TA_id)
        return visible

    @staticmethod
    def _create_index_on_a(
        store: TransactionalKeyValueStore,
    ) -> KeyValueStore[object, str] | None:
        """Creates an equality index on attribute a if <store> is an indexed store.

        @param store: the store to create the index in
        @return: the new index; None if <store> cannot have indexes
        """
        if not isinstance(store, IndexedTransactionalKeyValueStore):
            return None
        store.create_index("a_idx", "a", "=")
        return store.indexes_by_name["a_idx"].index

    @staticmethod
    def _objects_then(error: BaseException) -> Iterator[tuple[str, object]]:
        """Yields object "1" and then raises <error>, like an input that fails while it is read.

        @param error: the exception to raise after the first object
        @return: an iterator over the (object id, object) pairs read before the error
        """
        yield "1", AbstractUnitTest.Stuff(1, 1)
        raise error

    def test_load_phase_stores_the_initial_state(self):
        """Without autocommit, put and bulkload before the first transaction store committed versions with start
        timestamp 0 and use up no transaction id; get returns them, and the first transaction gets id 1 and sees them.
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in OperationsWithoutTransactionTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                store: TransactionalKeyValueStore = store_class()

                # load three objects with put and bulkload; no transaction id is used up:
                store.put("1", self.Stuff(1, 1))
                store.bulkload(iter([("2", self.Stuff(2, 2)), ("3", self.Stuff(3, 3))]))
                self.assertEqual(store.TA_id, 1)

                # each object has a single committed version with start timestamp 0, and get returns it:
                object_id: str
                for object_id in ["1", "2", "3"]:
                    self.assertEqual(
                        [
                            version.start_validity
                            for version in store.key_value_store[object_id].committed
                        ],
                        [0],
                    )
                self.assertEqual(list(store.get("2")), [self.Stuff(2, 2)])

                # the first transaction gets id 1 and sees all three objects:
                T1: int = store.begin_transaction()
                self.assertEqual(T1, 1)
                self.assertEqual(
                    dict(store.read_objects(T1)),
                    {
                        "1": self.Stuff(1, 1),
                        "2": self.Stuff(2, 2),
                        "3": self.Stuff(3, 3),
                    },
                )

    def test_load_phase_get_reads_at_the_call(self):
        """Without autocommit, get before the first transaction reads at the call, not when the returned iterator is
        advanced: it raises KeyError at the call for a missing object, and an iterator kept from the load phase still
        returns the loaded object after a transaction deleted it.

        load phase                  T1
        put "2" as (2, 2)
        get "missing" -> KeyError
        kept = get "2"
                                    begin
                                    delete "2"
                                    commit
        list(kept) -> the loaded "2"
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in OperationsWithoutTransactionTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                store: TransactionalKeyValueStore = store_class()
                store.put("2", self.Stuff(2, 2))

                # get of a missing object raises KeyError at the call, not only when the iterator is advanced:
                with self.assertRaisesRegex(KeyError, "not found"):
                    store.get("missing")

                # keep an iterator over "2" from the load phase:
                kept: Iterator[object] = store.get("2")

                # T1 deletes "2" and commits; a new transaction no longer sees "2":
                T1: int = store.begin_transaction()
                store.delete_object("2", T1)
                store.commit_transaction(T1)
                self.assertEqual(self._read_all_in_new_transaction(store), {})

                # the kept iterator still returns the loaded object:
                self.assertEqual(list(kept), [self.Stuff(2, 2)])

    def test_without_autocommit_operations_are_refused_once_a_transaction_has_begun(
        self,
    ):
        """Without autocommit, put, bulkload, get and delete, and read_objects, update_object and delete_object with
        the transaction id None, raise RuntimeError at the call once a transaction has begun, whether it is still
        open, committed or aborted; the refused calls begin no transaction and change nothing, and an open
        transaction still commits.

        T1                          without transaction id
                                    put "1" as (1, 1)
        begin
        insert "2" as (2, 2)
        commit, abort or stay open
                                    put "3" -> RuntimeError
                                    bulkload "4" -> RuntimeError
                                    get "1" -> RuntimeError
                                    delete "1" -> RuntimeError
                                    read_objects all -> RuntimeError
                                    update_object "1" to (9, 9) -> RuntimeError
                                    delete_object "1" -> RuntimeError
        commit (if still open)
        """
        store_class: type[TransactionalKeyValueStore]
        situation: str
        for store_class in OperationsWithoutTransactionTest.STORE_CLASSES:
            for situation in ["open", "committed", "aborted"]:
                with self.subTest(store_class=store_class.__name__, T1=situation):
                    store: TransactionalKeyValueStore = store_class()
                    store.put("1", self.Stuff(1, 1))

                    # T1 inserts "2" and then stays open, commits or aborts:
                    T1: int = store.begin_transaction()
                    store.update_object("2", self.Stuff(2, 2), T1)
                    if situation == "committed":
                        store.commit_transaction(T1)
                    elif situation == "aborted":
                        store.abort_transaction(T1)
                    counter: int = store.TA_id

                    # each operation without a transaction id is refused at the call; put, bulkload and get name
                    # the begun transaction as the reason:
                    with self.assertRaisesRegex(
                        RuntimeError,
                        "^put without a transaction id needs autocommit=True once a transaction has begun$",
                    ):
                        store.put("3", self.Stuff(3, 3))
                    with self.assertRaisesRegex(
                        RuntimeError,
                        "^bulkload without a transaction id needs autocommit=True once a transaction has begun$",
                    ):
                        store.bulkload(iter([("4", self.Stuff(4, 4))]))
                    with self.assertRaisesRegex(
                        RuntimeError,
                        "^get without a transaction id needs autocommit=True once a transaction has begun$",
                    ):
                        store.get("1")
                    with self.assertRaisesRegex(
                        RuntimeError,
                        "^delete without a transaction id needs autocommit=True$",
                    ):
                        store.delete("1")

                    # so is each transactional call with the transaction id None:
                    with self.assertRaisesRegex(
                        RuntimeError,
                        "^read_objects without a transaction id needs autocommit=True$",
                    ):
                        store.read_objects(None)
                    with self.assertRaisesRegex(
                        RuntimeError,
                        "^update_object without a transaction id needs autocommit=True$",
                    ):
                        store.update_object("1", self.Stuff(9, 9), None)
                    with self.assertRaisesRegex(
                        RuntimeError,
                        "^delete_object without a transaction id needs autocommit=True$",
                    ):
                        store.delete_object("1", None)

                    # the refused calls began no transaction and left "1" with its single version:
                    self.assertEqual(store.TA_id, counter)
                    self.assertEqual(
                        self._open_transactions(store),
                        {T1} if situation == "open" else set(),
                    )
                    self.assertEqual(len(store.key_value_store["1"].committed), 1)

                    # an open T1 still commits; a new transaction sees "1", and "2" unless T1 aborted:
                    if situation == "open":
                        store.commit_transaction(T1)
                    expected: dict[str, object] = {"1": self.Stuff(1, 1)}
                    if situation != "aborted":
                        expected["2"] = self.Stuff(2, 2)
                    self.assertEqual(self._read_all_in_new_transaction(store), expected)

    def test_without_autocommit_delete_and_calls_with_id_none_are_refused_in_the_load_phase(
        self,
    ):
        """Without autocommit, delete, and read_objects, update_object and delete_object with the transaction id
        None, raise RuntimeError also before the first transaction begins; the object keeps its single version and
        gets no work-in-progress version, and no transaction has begun.
        """
        # each refused call, by the name of its operation:
        refused_calls: dict[str, Callable[[TransactionalKeyValueStore], object]] = {
            "delete": lambda store: store.delete("1"),
            "read_objects": lambda store: store.read_objects(None),
            "update_object": lambda store: store.update_object(
                "1", self.Stuff(9, 9), None
            ),
            "delete_object": lambda store: store.delete_object("1", None),
        }
        store_class: type[TransactionalKeyValueStore]
        operation: str
        refused_call: Callable[[TransactionalKeyValueStore], object]
        for store_class in OperationsWithoutTransactionTest.STORE_CLASSES:
            for operation, refused_call in refused_calls.items():
                with self.subTest(
                    store_class=store_class.__name__, operation=operation
                ):
                    store: TransactionalKeyValueStore = store_class()
                    store.put("1", self.Stuff(1, 1))

                    # the call is refused with a message that names the operation:
                    with self.assertRaisesRegex(
                        RuntimeError,
                        f"^{operation} without a transaction id needs autocommit=True$",
                    ):
                        refused_call(store)

                    # "1" keeps its single version with start timestamp 0 and has no work-in-progress version, no
                    # transaction has begun, and get still returns the object:
                    versions: list[VersionedKeyValueStore.VersionEntry] = (
                        store.key_value_store["1"].committed
                    )
                    self.assertEqual(len(versions), 1)
                    self.assertIsInstance(
                        versions[0], VersionedKeyValueStore.UpdateEntry
                    )
                    self.assertEqual(versions[0].start_validity, 0)
                    self.assertIsNone(store.key_value_store["1"].wip)
                    self.assertEqual(store.TA_id, 1)
                    self.assertEqual(list(store.get("1")), [self.Stuff(1, 1)])

    def test_transactional_calls_have_no_default_transaction_id(self):
        """read_objects, update_object and delete_object have no default for the transaction id: also with
        autocommit, a call that leaves it out raises TypeError and begins no transaction, so a forgotten id never
        runs as a transaction of its own.
        """
        # each call that leaves out the transaction id, by the name of its operation (on purpose, so the type
        # checker is told to accept the missing argument):
        calls_without_id: dict[str, Callable[[TransactionalKeyValueStore], object]] = {
            "read_objects": lambda store: store.read_objects(),  # pyright: ignore[reportCallIssue]
            "update_object": lambda store: store.update_object(  # pyright: ignore[reportCallIssue]
                "1", self.Stuff(9, 9)
            ),
            "delete_object": lambda store: store.delete_object(  # pyright: ignore[reportCallIssue]
                "1"
            ),
        }
        store_class: type[TransactionalKeyValueStore]
        operation: str
        call_without_id: Callable[[TransactionalKeyValueStore], object]
        for store_class in OperationsWithoutTransactionTest.STORE_CLASSES:
            for operation, call_without_id in calls_without_id.items():
                with self.subTest(
                    store_class=store_class.__name__, operation=operation
                ):
                    store: TransactionalKeyValueStore = store_class(autocommit=True)
                    store.put("1", self.Stuff(1, 1))
                    counter: int = store.TA_id

                    # the call lacks the transaction id as a required argument:
                    with self.assertRaisesRegex(
                        TypeError,
                        f"{operation}\\(\\) missing 1 required positional argument: 'TA_id'$",
                    ):
                        call_without_id(store)

                    # no transaction has begun, and "1" keeps its single version:
                    self.assertEqual(store.TA_id, counter)
                    self.assertEqual(self._open_transactions(store), set())
                    self.assertEqual(len(store.key_value_store["1"].committed), 1)

    def test_autocommit_put_inserts_in_a_transaction_of_its_own(self):
        """With autocommit, put inserts the object in a transaction of its own, also before any other transaction, so
        its version gets a commit timestamp; a put of a visible object raises KeyError, adds no version and leaves no
        transaction open: its transaction is aborted and uses up one value of the counter (its begin).
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in OperationsWithoutTransactionTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                store: TransactionalKeyValueStore = store_class(autocommit=True)

                # the put runs as transaction 1, which commits at timestamp 2:
                store.put("1", self.Stuff(1, 1))
                self.assertEqual(
                    [
                        version.start_validity
                        for version in store.key_value_store["1"].committed
                    ],
                    [2],
                )
                self.assertEqual(store.TA_id, 3)
                self.assertEqual(store.committed_transactions_trace, [1])
                self.assertEqual(self._open_transactions(store), set())

                # a later transaction sees "1":
                self.assertEqual(
                    self._read_all_in_new_transaction(store), {"1": self.Stuff(1, 1)}
                )

                # a second put of "1" raises KeyError, adds no version and leaves no transaction open:
                counter: int = store.TA_id
                trace: list[int] = list(store.committed_transactions_trace)
                with self.assertRaisesRegex(KeyError, "already exists"):
                    store.put("1", self.Stuff(9, 9))
                self.assertEqual(len(store.key_value_store["1"].committed), 1)
                self.assertEqual(self._open_transactions(store), set())

                # the failed put used up one counter value (its begin) and was aborted, not committed; a new
                # transaction still sees the first version of "1":
                self.assertEqual(store.TA_id, counter + 1)
                self.assertEqual(store.committed_transactions_trace, trace)
                self.assertEqual(
                    self._read_all_in_new_transaction(store), {"1": self.Stuff(1, 1)}
                )

    def test_autocommit_delete_after_put_and_update_keeps_the_versions_in_order(self):
        """With autocommit, put, an update in an explicit transaction and delete write versions with increasing
        timestamps, so reads afterwards work: the deleted object is not visible, get and delete raise KeyError (the
        failed delete aborts its transaction, which uses up one value of the counter), and put inserts it again.

        T1                          autocommit
                                    put "1" as (1, 1), commit
        begin
        update "1" to (2, 2)
        commit
                                    delete "1", commit
                                    get "1" -> KeyError
                                    delete "1" -> KeyError
                                    put "1" as (3, 3), commit
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in OperationsWithoutTransactionTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                store: TransactionalKeyValueStore = store_class(autocommit=True)

                # put "1", update it in T1, and delete it:
                store.put("1", self.Stuff(1, 1))
                T1: int = store.begin_transaction()
                store.update_object("1", self.Stuff(2, 2), T1)
                store.commit_transaction(T1)
                store.delete("1")

                # a new transaction reads without an error and sees nothing:
                self.assertEqual(self._read_all_in_new_transaction(store), {})

                # get raises KeyError at the call and leaves no transaction open:
                with self.assertRaisesRegex(KeyError, "not found"):
                    store.get("1")
                self.assertEqual(self._open_transactions(store), set())

                # a second delete raises KeyError at the call and leaves no transaction open:
                counter: int = store.TA_id
                trace: list[int] = list(store.committed_transactions_trace)
                with self.assertRaisesRegex(KeyError, "not found"):
                    store.delete("1")
                self.assertEqual(self._open_transactions(store), set())

                # the failed delete used up one counter value (its begin) and was aborted, not committed:
                self.assertEqual(store.TA_id, counter + 1)
                self.assertEqual(store.committed_transactions_trace, trace)

                # put inserts "1" again:
                store.put("1", self.Stuff(3, 3))
                self.assertEqual(list(store.get("1")), [self.Stuff(3, 3)])
                self.assertEqual(
                    self._read_all_in_new_transaction(store), {"1": self.Stuff(3, 3)}
                )

                # "1" has four committed versions (put, update, delete, put) with strictly increasing start
                # timestamps:
                versions: list[VersionedKeyValueStore.VersionEntry] = (
                    store.key_value_store["1"].committed
                )
                self.assertEqual(
                    [type(version) for version in versions],
                    [
                        VersionedKeyValueStore.UpdateEntry,
                        VersionedKeyValueStore.UpdateEntry,
                        VersionedKeyValueStore.DeleteEntry,
                        VersionedKeyValueStore.UpdateEntry,
                    ],
                )
                starts: list[int] = [version.start_validity for version in versions]
                self.assertEqual(starts, sorted(set(starts)))

    def test_autocommit_get_returns_the_newest_committed_version(self):
        """With autocommit, get reads in a transaction of its own and returns the newest committed version of an
        object, not the work-in-progress version of an open transaction; it raises KeyError at the call for a missing
        object.

        T1                          autocommit
                                    put "1" as (1, 1), commit
        begin
        update "1" to (2, 2)
                                    get "1" -> (1, 1), commit
                                    get "2" -> KeyError
        commit
                                    get "1" -> (2, 2), commit
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in OperationsWithoutTransactionTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                store: TransactionalKeyValueStore = store_class(autocommit=True)
                store.put("1", self.Stuff(1, 1))

                # while T1 holds a work-in-progress version of "1", get returns the committed one; its own
                # transaction uses up two values of the counter, one at the begin and one at the commit:
                T1: int = store.begin_transaction()
                store.update_object("1", self.Stuff(2, 2), T1)
                counter: int = store.TA_id
                self.assertEqual(list(store.get("1")), [self.Stuff(1, 1)])
                self.assertEqual(store.TA_id, counter + 2)

                # get of a missing object raises KeyError; only T1 is open:
                with self.assertRaisesRegex(KeyError, "not found"):
                    store.get("2")
                self.assertEqual(self._open_transactions(store), {T1})

                # after the commit of T1, get returns its version:
                store.commit_transaction(T1)
                self.assertEqual(list(store.get("1")), [self.Stuff(2, 2)])
                self.assertEqual(self._open_transactions(store), set())

    def test_autocommit_bulkload_inserts_all_objects_or_none(self):
        """With autocommit, bulkload inserts all objects in one transaction; if an object is visible already or
        occurs twice in the input, it raises KeyError and inserts none of its objects; a later put of one of them that
        is not visible succeeds.

        On the indexed store, with an equality index on a, the index lists the objects of the successful bulkload and
        none of the failed ones.
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in OperationsWithoutTransactionTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                store: TransactionalKeyValueStore = store_class(autocommit=True)
                index: KeyValueStore[object, str] | None = self._create_index_on_a(
                    store
                )
                loaded: dict[str, object] = {
                    "1": self.Stuff(1, 1),
                    "2": self.Stuff(2, 2),
                }

                # both objects are committed by transaction 1 at timestamp 2:
                store.bulkload(iter(loaded.items()))
                self.assertEqual(
                    store.key_value_store["1"].committed[0].start_validity, 2
                )
                self.assertEqual(
                    store.key_value_store["2"].committed[0].start_validity, 2
                )
                self.assertEqual(store.committed_transactions_trace, [1])

                # the index lists both objects:
                if index is not None:
                    self.assertEqual(list(index.get(1)), ["1"])
                    self.assertEqual(list(index.get(2)), ["2"])

                # a bulkload with the visible "2" raises KeyError; "3", inserted before, does not become visible and
                # is not indexed:
                with self.assertRaisesRegex(KeyError, "already exists"):
                    store.bulkload(
                        iter([("3", self.Stuff(3, 3)), ("2", self.Stuff(9, 9))])
                    )
                self.assertEqual(self._open_transactions(store), set())
                self.assertEqual(self._read_all_in_new_transaction(store), loaded)
                if index is not None:
                    with self.assertRaises(KeyError):
                        list(index.get(3))

                # a bulkload that contains "4" twice raises KeyError and inserts and indexes nothing:
                with self.assertRaisesRegex(KeyError, "already exists"):
                    store.bulkload(
                        iter([("4", self.Stuff(4, 4)), ("4", self.Stuff(5, 5))])
                    )
                self.assertEqual(self._open_transactions(store), set())
                self.assertEqual(self._read_all_in_new_transaction(store), loaded)
                if index is not None:
                    with self.assertRaises(KeyError):
                        list(index.get(4))

                # a put of "3", which the first failed bulkload had inserted, succeeds and indexes "3":
                store.put("3", self.Stuff(3, 3))
                self.assertEqual(
                    self._read_all_in_new_transaction(store),
                    loaded | {"3": self.Stuff(3, 3)},
                )
                if index is not None:
                    self.assertEqual(list(index.get(3)), ["3"])

    def test_autocommit_empty_bulkload_runs_an_empty_transaction(self):
        """With autocommit, a bulkload of an empty input still begins and commits a transaction of its own; it makes
        nothing visible and leaves no transaction open.
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in OperationsWithoutTransactionTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                store: TransactionalKeyValueStore = store_class(autocommit=True)

                # the empty bulkload runs as transaction 1, which commits; begin and commit use up two values of the
                # counter:
                counter: int = store.TA_id
                store.bulkload(iter([]))
                self.assertEqual(store.TA_id, counter + 2)
                self.assertEqual(store.committed_transactions_trace, [1])

                # no transaction is open, and a new transaction sees nothing:
                self.assertEqual(self._open_transactions(store), set())
                self.assertEqual(self._read_all_in_new_transaction(store), {})

    def test_autocommit_bulkload_whose_input_raises_inserts_nothing(self):
        """With autocommit, if reading the input of a bulkload raises after the first object, also with
        KeyboardInterrupt (Ctrl-C), bulkload aborts its transaction and passes the exception on; the first object is
        not visible, and no transaction stays open.

        On the indexed store, with an equality index on a, the index does not list the first object either.
        """
        store_class: type[TransactionalKeyValueStore]
        error_class: type[BaseException]
        for store_class in OperationsWithoutTransactionTest.STORE_CLASSES:
            for error_class in [ValueError, KeyboardInterrupt]:
                with self.subTest(
                    store_class=store_class.__name__, error=error_class.__name__
                ):
                    store: TransactionalKeyValueStore = store_class(autocommit=True)
                    index: KeyValueStore[object, str] | None = self._create_index_on_a(
                        store
                    )

                    # the input yields "1" and then raises; bulkload passes the exception on:
                    with self.assertRaisesRegex(error_class, "input broken"):
                        store.bulkload(self._objects_then(error_class("input broken")))

                    # no transaction is open, "1" is not visible, and the index does not list it:
                    self.assertEqual(self._open_transactions(store), set())
                    self.assertEqual(self._read_all_in_new_transaction(store), {})
                    if index is not None:
                        with self.assertRaises(KeyError):
                            list(index.get(1))

    def test_autocommit_read_objects_returns_the_committed_objects_in_a_transaction_of_its_own(
        self,
    ):
        """With autocommit, read_objects with the transaction id None reads in a transaction of its own, also before
        any other transaction: it returns the list of committed objects that match the where clause, without the
        work-in-progress versions of an open transaction; its transaction commits and uses up two values of the
        counter.

        T1                          autocommit
                                    read all -> nothing, commit
                                    bulkload "1" as (1, 1), "5" as (5, 5), commit
        begin
        update "1" to (5, 1)
        insert "3" as (5, 3)
                                    read all -> "1" as (1, 1), "5", commit
                                    read a == 5 -> "5", commit
        commit
                                    read a == 5 -> "1" as (5, 1), "5", "3", commit
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in OperationsWithoutTransactionTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                store: TransactionalKeyValueStore = store_class(autocommit=True)
                where_a_5: WHERE_Clause = WHERE_Clause("a", "==", 5)

                # on the empty store, the read runs as transaction 1, which commits at timestamp 2:
                self.assertEqual(store.read_objects(None), [])
                self.assertEqual(store.TA_id, 3)
                self.assertEqual(store.committed_transactions_trace, [1])

                # T1 writes work-in-progress versions of the committed "1" and the new "3", both with a == 5:
                store.bulkload(iter([("1", self.Stuff(1, 1)), ("5", self.Stuff(5, 5))]))
                T1: int = store.begin_transaction()
                store.update_object("1", self.Stuff(5, 1), T1)
                store.update_object("3", self.Stuff(5, 3), T1)

                # a read of all objects returns the committed versions only; its transaction commits with the next
                # two counter values, and only T1 stays open:
                counter: int = store.TA_id
                trace: list[int] = list(store.committed_transactions_trace)
                self.assertEqual(
                    store.read_objects(None),
                    [("1", self.Stuff(1, 1)), ("5", self.Stuff(5, 5))],
                )
                self.assertEqual(store.TA_id, counter + 2)
                self.assertEqual(store.committed_transactions_trace, trace + [counter])
                self.assertEqual(self._open_transactions(store), {T1})

                # a read with a where clause returns only the committed object that matches it:
                self.assertEqual(
                    store.read_objects(None, where_a_5), [("5", self.Stuff(5, 5))]
                )

                # after the commit of T1, the read returns its versions too:
                store.commit_transaction(T1)
                self.assertEqual(
                    store.read_objects(None, where_a_5),
                    [
                        ("1", self.Stuff(5, 1)),
                        ("5", self.Stuff(5, 5)),
                        ("3", self.Stuff(5, 3)),
                    ],
                )
                self.assertEqual(self._open_transactions(store), set())

    def test_autocommit_update_object_inserts_or_writes_a_new_version_in_a_transaction_of_its_own(
        self,
    ):
        """With autocommit, update_object with the transaction id None inserts a missing object and writes a new
        version of an existing or a deleted one, each time in a transaction of its own that commits: every call uses
        up two values of the counter and adds a committed version with its commit timestamp, so the versions stay in
        order.
        """

        def update_in_own_transaction(
            store: TransactionalKeyValueStore, _object: object
        ) -> None:
            """Writes "1" as <_object> with update_object and the transaction id None, and checks that its
            transaction committed the new version with the next two counter values.

            @param store: the store to write to
            @param _object: the new version of "1"
            """
            # the write runs as transaction <counter>, which commits at timestamp <counter + 1>:
            counter: int = store.TA_id
            trace: list[int] = list(store.committed_transactions_trace)
            store.update_object("1", _object, None)
            self.assertEqual(store.TA_id, counter + 2)
            self.assertEqual(store.committed_transactions_trace, trace + [counter])
            self.assertEqual(
                store.key_value_store["1"].committed[-1].start_validity, counter + 1
            )

            # no transaction is open, and a new transaction sees the new version:
            self.assertEqual(self._open_transactions(store), set())
            self.assertEqual(self._read_all_in_new_transaction(store), {"1": _object})

        store_class: type[TransactionalKeyValueStore]
        for store_class in OperationsWithoutTransactionTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                store: TransactionalKeyValueStore = store_class(autocommit=True)

                # update_object inserts the missing "1", then writes a new version of it:
                update_in_own_transaction(store, self.Stuff(1, 1))
                update_in_own_transaction(store, self.Stuff(2, 2))

                # after a delete, update_object writes a new version of the deleted "1":
                store.delete("1")
                update_in_own_transaction(store, self.Stuff(3, 3))

                # "1" has four committed versions (two updates, the delete, an update) with strictly increasing start
                # timestamps:
                versions: list[VersionedKeyValueStore.VersionEntry] = (
                    store.key_value_store["1"].committed
                )
                self.assertEqual(
                    [type(version) for version in versions],
                    [
                        VersionedKeyValueStore.UpdateEntry,
                        VersionedKeyValueStore.UpdateEntry,
                        VersionedKeyValueStore.DeleteEntry,
                        VersionedKeyValueStore.UpdateEntry,
                    ],
                )
                starts: list[int] = [version.start_validity for version in versions]
                self.assertEqual(starts, sorted(set(starts)))

    def test_autocommit_delete_object_deletes_in_a_transaction_of_its_own(self):
        """With autocommit, delete_object with the transaction id None deletes an object in a transaction of its own
        that commits; on an object deleted already it commits another delete marker, where delete raises KeyError; for
        an object id that was never stored it raises KeyError and aborts its transaction, which uses up one value of
        the counter (its begin).
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in OperationsWithoutTransactionTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                store: TransactionalKeyValueStore = store_class(autocommit=True)
                store.put("1", self.Stuff(1, 1))

                # delete_object deletes "1" in a transaction that commits with the next two counter values:
                counter: int = store.TA_id
                trace: list[int] = list(store.committed_transactions_trace)
                store.delete_object("1", None)
                self.assertEqual(store.TA_id, counter + 2)
                self.assertEqual(store.committed_transactions_trace, trace + [counter])
                self.assertEqual(self._read_all_in_new_transaction(store), {})

                # a second delete_object of the deleted "1" commits too, and "1" stays deleted:
                counter = store.TA_id
                trace = list(store.committed_transactions_trace)
                store.delete_object("1", None)
                self.assertEqual(store.committed_transactions_trace, trace + [counter])
                self.assertEqual(self._read_all_in_new_transaction(store), {})

                # delete of the deleted "1" raises KeyError instead:
                with self.assertRaisesRegex(KeyError, "not found"):
                    store.delete("1")

                # "1" has the version of the put and two delete markers, with strictly increasing start timestamps:
                versions: list[VersionedKeyValueStore.VersionEntry] = (
                    store.key_value_store["1"].committed
                )
                self.assertEqual(
                    [type(version) for version in versions],
                    [
                        VersionedKeyValueStore.UpdateEntry,
                        VersionedKeyValueStore.DeleteEntry,
                        VersionedKeyValueStore.DeleteEntry,
                    ],
                )
                starts: list[int] = [version.start_validity for version in versions]
                self.assertEqual(starts, sorted(set(starts)))

                # delete_object of an object id that was never stored raises KeyError, adds no entry and leaves no
                # transaction open:
                counter = store.TA_id
                trace = list(store.committed_transactions_trace)
                with self.assertRaises(KeyError) as context:
                    store.delete_object("missing", None)
                self.assertEqual(
                    context.exception.args[0], "object missing not found in the store"
                )
                self.assertNotIn("missing", store.key_value_store)
                self.assertEqual(self._open_transactions(store), set())

                # its transaction used up one counter value (its begin) and was aborted, not committed:
                self.assertEqual(store.TA_id, counter + 1)
                self.assertEqual(store.committed_transactions_trace, trace)

    def test_autocommit_write_to_an_object_an_open_transaction_writes_is_aborted(self):
        """With autocommit, a put, delete or bulkload, or an update_object or delete_object with the transaction id
        None, that writes an object an open transaction is writing raises TransactionAbortedException and makes
        nothing visible; the open transaction is not affected and commits.

        T1                          autocommit
                                    put "1" as (1, 1), commit
        begin
        update "1" to (1, 2)
        insert "2" as (2, 2)
                                    put "2" as (8, 8) -> aborted
                                    delete "1" -> aborted
                                    bulkload "3", "2" -> aborted
                                    update_object "2" to (7, 7) -> aborted
                                    delete_object "1" -> aborted
        commit

        On the indexed store, with an equality index on a, the aborted bulkload leaves "3" out of the index, and the
        aborted update_object leaves the value 7 out of it.
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in OperationsWithoutTransactionTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                store: TransactionalKeyValueStore = store_class(autocommit=True)
                store.put("1", self.Stuff(1, 1))
                index: KeyValueStore[object, str] | None = self._create_index_on_a(
                    store
                )

                # T1 updates the committed "1" and inserts the new "2":
                T1: int = store.begin_transaction()
                store.update_object("1", self.Stuff(1, 2), T1)
                store.update_object("2", self.Stuff(2, 2), T1)

                # the put of "2" is aborted, as T1 is inserting "2"; T1 stays open:
                with self.assertRaises(TransactionAbortedException):
                    store.put("2", self.Stuff(8, 8))
                self.assertEqual(self._open_transactions(store), {T1})

                # the delete of "1" is aborted; T1 stays open:
                with self.assertRaises(TransactionAbortedException):
                    store.delete("1")
                self.assertEqual(self._open_transactions(store), {T1})

                # the bulkload inserts "3" and is aborted at "2"; T1 stays open, and the index has no entry for "3":
                with self.assertRaises(TransactionAbortedException):
                    store.bulkload(
                        iter([("3", self.Stuff(3, 3)), ("2", self.Stuff(9, 9))])
                    )
                self.assertEqual(self._open_transactions(store), {T1})
                if index is not None:
                    with self.assertRaises(KeyError):
                        list(index.get(3))

                # update_object of "2" is aborted; T1 stays open, and the index has no entry for the value 7:
                with self.assertRaises(TransactionAbortedException):
                    store.update_object("2", self.Stuff(7, 7), None)
                self.assertEqual(self._open_transactions(store), {T1})
                if index is not None:
                    with self.assertRaises(KeyError):
                        list(index.get(7))

                # delete_object of "1" is aborted; T1 stays open:
                with self.assertRaises(TransactionAbortedException):
                    store.delete_object("1", None)
                self.assertEqual(self._open_transactions(store), {T1})

                # T1 commits both of its writes; "3" is not visible:
                store.commit_transaction(T1)
                self.assertEqual(
                    self._read_all_in_new_transaction(store),
                    {"1": self.Stuff(1, 2), "2": self.Stuff(2, 2)},
                )

    def test_autocommit_write_fails_the_validation_of_an_open_transaction_that_read_it(
        self,
    ):
        """Under serializable, an open transaction that read a == 5 and wrote an object fails validation at its
        commit if a put with autocommit inserted an object with a == 5 (phantom), an update_object with the
        transaction id None changed the object it read, or a delete with autocommit, or a delete_object with the
        transaction id None, removed that object; with validation method 1 and method 2.

        T1                          autocommit
                                    bulkload "1" as (1, 1), "5" as (5, 5), commit
        begin
        read a == 5 -> sees "5"
                                    put "7" as (5, 7), commit
                                    (or: update_object "5" to (5, 6), commit)
                                    (or: delete "5", commit)
                                    (or: delete_object "5", commit)
        write "9"
        commit -> aborted
        """
        store_class: type[TransactionalKeyValueStore]
        use_brute_force_validation: bool
        write: str
        for store_class in OperationsWithoutTransactionTest.STORE_CLASSES:
            for use_brute_force_validation in [False, True]:
                for write in ["put", "update_object", "delete", "delete_object"]:
                    with self.subTest(
                        store_class=store_class.__name__,
                        use_brute_force_validation=use_brute_force_validation,
                        write=write,
                    ):
                        store: TransactionalKeyValueStore = store_class(
                            use_brute_force_validation=use_brute_force_validation,
                            autocommit=True,
                        )
                        store.bulkload(
                            iter([("1", self.Stuff(1, 1)), ("5", self.Stuff(5, 5))])
                        )

                        # T1 reads a == 5:
                        T1: int = store.begin_transaction()
                        self.assertEqual(
                            store.read_objects(T1, WHERE_Clause("a", "==", 5)),
                            [("5", self.Stuff(5, 5))],
                        )

                        # a write with autocommit changes the result of that read and commits:
                        expected: dict[str, object] = {
                            "1": self.Stuff(1, 1),
                            "5": self.Stuff(5, 5),
                        }
                        if write == "put":
                            store.put("7", self.Stuff(5, 7))
                            expected["7"] = self.Stuff(5, 7)
                        elif write == "update_object":
                            store.update_object("5", self.Stuff(5, 6), None)
                            expected["5"] = self.Stuff(5, 6)
                        elif write == "delete":
                            store.delete("5")
                            del expected["5"]
                        else:
                            store.delete_object("5", None)
                            del expected["5"]

                        # T1 writes "9" and fails validation at its commit:
                        store.update_object("9", self.Stuff(9, 9), T1)
                        with self.assertRaises(TransactionAbortedException):
                            store.commit_transaction(T1)
                        self.assertNotIn(T1, store.TD)

                        # the write with autocommit stays, the write of T1 is not visible:
                        self.assertEqual(
                            self._read_all_in_new_transaction(store), expected
                        )

    def test_autocommit_write_passes_the_validation_of_an_open_transaction_that_did_not_read_it(
        self,
    ):
        """Under serializable, an open transaction that read a == 5 and wrote an object passes validation at its
        commit if a put with autocommit inserted an object with a != 5, an update_object with the transaction id None
        changed one with a != 5 to another a != 5, or a delete with autocommit, or a delete_object with the
        transaction id None, removed one with a != 5 in the meantime; with validation method 1 and method 2.

        T1                          autocommit
                                    bulkload "1" as (1, 1), "5" as (5, 5), commit
        begin
        read a == 5 -> sees "5"
                                    put "7" as (2, 7), commit
                                    (or: update_object "1" to (2, 1), commit)
                                    (or: delete "1", commit)
                                    (or: delete_object "1", commit)
        write "9"
        commit
        """
        store_class: type[TransactionalKeyValueStore]
        use_brute_force_validation: bool
        write: str
        for store_class in OperationsWithoutTransactionTest.STORE_CLASSES:
            for use_brute_force_validation in [False, True]:
                for write in ["put", "update_object", "delete", "delete_object"]:
                    with self.subTest(
                        store_class=store_class.__name__,
                        use_brute_force_validation=use_brute_force_validation,
                        write=write,
                    ):
                        store: TransactionalKeyValueStore = store_class(
                            use_brute_force_validation=use_brute_force_validation,
                            autocommit=True,
                        )
                        store.bulkload(
                            iter([("1", self.Stuff(1, 1)), ("5", self.Stuff(5, 5))])
                        )

                        # T1 reads a == 5:
                        T1: int = store.begin_transaction()
                        self.assertEqual(
                            store.read_objects(T1, WHERE_Clause("a", "==", 5)),
                            [("5", self.Stuff(5, 5))],
                        )

                        # a write with autocommit of an object outside that read commits:
                        expected: dict[str, object] = {
                            "1": self.Stuff(1, 1),
                            "5": self.Stuff(5, 5),
                        }
                        if write == "put":
                            store.put("7", self.Stuff(2, 7))
                            expected["7"] = self.Stuff(2, 7)
                        elif write == "update_object":
                            store.update_object("1", self.Stuff(2, 1), None)
                            expected["1"] = self.Stuff(2, 1)
                        elif write == "delete":
                            store.delete("1")
                            del expected["1"]
                        else:
                            store.delete_object("1", None)
                            del expected["1"]

                        # T1 writes "9" and commits without an exception:
                        store.update_object("9", self.Stuff(9, 9), T1)
                        store.commit_transaction(T1)
                        expected["9"] = self.Stuff(9, 9)

                        # a new transaction sees the writes of both:
                        self.assertEqual(
                            self._read_all_in_new_transaction(store), expected
                        )

    def test_autocommit_write_aborts_a_later_update_under_snapshot_isolation(
        self,
    ):
        """Under snapshot isolation, an open transaction still reads the version of an object it began with after a
        delete with autocommit, or an update_object or delete_object with the transaction id None, wrote the object,
        but its own update of the object is aborted (first updater wins).

        T1                          autocommit
                                    put "1" as (1, 1), commit
        begin
                                    delete "1", commit
                                    (or: update_object "1" to (3, 3), commit)
                                    (or: delete_object "1", commit)
        read all -> sees (1, 1)
        update "1" to (2, 2) -> aborted
        """
        store_class: type[TransactionalKeyValueStore]
        write: str
        for store_class in OperationsWithoutTransactionTest.STORE_CLASSES:
            for write in ["delete", "update_object", "delete_object"]:
                with self.subTest(store_class=store_class.__name__, write=write):
                    store: TransactionalKeyValueStore = store_class(
                        isolation_level="snapshot isolation", autocommit=True
                    )
                    store.put("1", self.Stuff(1, 1))

                    # T1 begins, then "1" is written with autocommit; T1 still sees (1, 1) in its snapshot:
                    T1: int = store.begin_transaction()
                    expected: dict[str, object]
                    if write == "delete":
                        store.delete("1")
                        expected = {}
                    elif write == "update_object":
                        store.update_object("1", self.Stuff(3, 3), None)
                        expected = {"1": self.Stuff(3, 3)}
                    else:
                        store.delete_object("1", None)
                        expected = {}
                    self.assertEqual(store.read_objects(T1), [("1", self.Stuff(1, 1))])

                    # the update of "1" by T1 is aborted:
                    with self.assertRaises(TransactionAbortedException):
                        store.update_object("1", self.Stuff(2, 2), T1)
                    self.assertEqual(self._open_transactions(store), set())

                    # a new transaction sees the write with autocommit, not the update of T1:
                    self.assertEqual(self._read_all_in_new_transaction(store), expected)


class StandInLog(DurableQueue[dict[str, Any]]):
    """A durable queue for tests whose insert and flush can be made to raise, and whose flush can call back when it
    is done. Without any of these settings it behaves like a :class:`DurableQueue` without the full sync of macOS.
    """

    def __init__(self, path: str):
        """Opens the queue on the given file.

        @param path: the path of the file
        """
        super().__init__(path, full_sync=False)
        self.path: str = path

        # if set, insert and flush raise this instead of doing their work:
        self.insert_error: BaseException | None = None
        self.flush_error: BaseException | None = None

        # if set, called at the end of every successful flush:
        self.after_flush: Callable[[], None] | None = None

    def insert(self, entry: dict[str, Any]) -> None:
        """See :meth:`DurableQueue.insert`. Raises ``insert_error`` instead, if it is set."""
        if self.insert_error is not None:
            raise self.insert_error
        super().insert(entry)

    def flush(self) -> int:
        """See :meth:`DurableQueue.flush`. Raises ``flush_error`` instead, if it is set; otherwise calls
        ``after_flush``, if it is set, once the records are on disk."""
        if self.flush_error is not None:
            raise self.flush_error
        records_written: int = super().flush()
        if self.after_flush is not None:
            self.after_flush()
        return records_written


class DictWithAttribute(dict[str, Any]):
    """A dictionary that also has an attribute a: the JSON format of the log accepts it and writes its entries, but
    not the attribute, while the stores can index the attribute."""

    def __init__(self, entries: dict[str, Any], a: object):
        """Creates the dictionary.

        @param entries: the entries of the dictionary
        @param a: the value of the attribute a
        """
        super().__init__(entries)
        self.a: object = a


class CommitLogTest(AbstractUnitTest):
    """The log and the journal of the transactional stores: a store that is given a queue as its log writes one
    record per committed transaction that wrote something, in commit order, and one per load of the initial state,
    and forces it to disk, for a group of transactions all records at once; the journal of the operations of each
    transaction is kept only on request.
    """

    # the store classes the tests run on (the indexed store must write the same log as its base class):
    STORE_CLASSES: list[type[TransactionalKeyValueStore]] = [
        TransactionalKeyValueStore,
        IndexedTransactionalKeyValueStore,
    ]

    def _create_log_path(self) -> str:
        """Creates a temporary folder that is removed after the test.

        @return: the path of a log file in that folder; the file does not exist yet
        """
        folder: tempfile.TemporaryDirectory[str] = (
            tempfile.TemporaryDirectory()  # pylint: disable=consider-using-with
        )
        self.addCleanup(folder.cleanup)
        return os.path.join(folder.name, "log-000001.jsonl")

    def _create_stand_in_log(self) -> StandInLog:
        """Creates an empty stand-in log in a temporary folder; queue and folder are removed after the test.

        @return: the queue, to be given to a store as its log
        """
        log: StandInLog = StandInLog(self._create_log_path())
        self.addCleanup(log.close)
        return log

    def _create_log(self) -> tuple[DurableQueue[dict[str, Any]], str]:
        """Creates an empty durable queue in a temporary folder; queue and folder are removed after the test.

        @return: the queue, to be given to a store as its log, and the path of its file
        """
        path: str = self._create_log_path()

        # without the full sync of macOS, which is slow and not what these tests are about:
        log: DurableQueue[dict[str, Any]] = DurableQueue[dict[str, Any]](
            path, full_sync=False
        )
        self.addCleanup(log.close)
        return log, path

    def _records_after_reopen(
        self, log: DurableQueue[dict[str, Any]], path: str
    ) -> list[dict[str, Any]]:
        """Closes <log> and reads its file with a new queue. Closing does not flush, so this returns exactly the
        records that the store forced to disk.

        @param log: the log of the store; it must not be used afterwards
        @param path: the path of the file of <log>
        @return: the records in the file, in file order
        """
        log.close()
        reopened: DurableQueue[dict[str, Any]] = DurableQueue[dict[str, Any]](
            path, full_sync=False
        )
        self.addCleanup(reopened.close)
        return list(reopened)

    @dataclass
    class Observation:
        """What a stand-in log sees of its file, of object x in the store and of the journal of one transaction at
        the end of a flush."""

        # the records in the file of the log:
        records_on_disk: list[dict[str, Any]]

        # whether x has a work-in-progress version, and the number of its committed versions:
        has_wip: bool
        number_of_committed_versions: int

        # whether the store counts as stopped:
        stopped: bool

        # the kinds of the journal entries of the transaction, in order:
        journal_entry_types: list[type[JournalEntry]]

    @staticmethod
    def _observer_of_x(
        log: StandInLog,
        store: TransactionalKeyValueStore,
        TA_id: int,
        observations: list["CommitLogTest.Observation"],
    ) -> Callable[[], None]:
        """Creates the function to be called at the end of a flush of <log>: it appends to <observations> what is
        in the file of <log>, the state of object x in <store> and the journal of TA <TA_id> at that moment.

        @param log: the stand-in log, whose file is read without going through the queue
        @param store: the store that writes to <log>; it keeps the journal
        @param TA_id: the id of the transaction whose journal is noted
        @param observations: the list the observations are appended to
        @return: the function, to be set as ``after_flush`` of <log>
        """

        def observe() -> None:
            """Notes the state of the file and of the store."""
            with open(log.path, "rb") as file:
                records: list[dict[str, Any]] = [
                    record.entry
                    for record in JsonLinesFormat[dict[str, Any]]().read(file, 0)
                ]
            observations.append(
                CommitLogTest.Observation(
                    records_on_disk=records,
                    has_wip=store.key_value_store["x"].wip is not None,
                    number_of_committed_versions=len(
                        store.key_value_store["x"].committed
                    ),
                    stopped=store.stopped,
                    journal_entry_types=[
                        type(entry) for entry in store.journal.get(TA_id)
                    ],
                )
            )

        return observe

    def test_journal_stays_empty_by_default(self) -> None:
        """A store created without record_journal writes no journal entry: the journal is empty after begin, update,
        delete, commit and abort.

        T1                          T2
        begin
        update x
        commit
                                    begin
                                    update x
                                    delete x
                                    abort
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in CommitLogTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                store: TransactionalKeyValueStore = store_class()

                # T1 inserts x and commits:
                T1: int = store.begin_transaction()
                store.update_object("x", self.Stuff(1, 1), T1)
                store.commit_transaction(T1)

                # T2 updates and deletes x and aborts:
                T2: int = store.begin_transaction()
                store.update_object("x", self.Stuff(2, 2), T2)
                store.delete_object("x", T2)
                store.abort_transaction(T2)

                # none of the seven operations left an entry in the journal:
                self.assertFalse(store.record_journal)
                self.assertEqual(store.journal.size(), 0)

    def test_store_without_log_commits_as_before(self) -> None:
        """A store created without a log has none, commits a writing transaction, so that a later transaction
        reads the committed value, and is stopped neither by a commit nor by an abort.

        T1                          T2
        begin
        update x
        commit
                                    begin
                                    read all -> sees x
                                    update x
                                    abort
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in CommitLogTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                store: TransactionalKeyValueStore = store_class()
                self.assertIsNone(store.log)

                # T1 inserts x and commits:
                T1: int = store.begin_transaction()
                store.update_object("x", self.Stuff(1, 1), T1)
                store.commit_transaction(T1)
                self.assertFalse(store.stopped)

                # T2 sees the committed x, writes it and aborts:
                T2: int = store.begin_transaction()
                self.assertEqual(store.read_objects(T2), [("x", self.Stuff(1, 1))])
                store.update_object("x", self.Stuff(2, 2), T2)
                store.abort_transaction(T2)
                self.assertFalse(store.stopped)

    def test_commit_writes_one_record_with_the_final_state_and_forces_it_to_disk(
        self,
    ) -> None:
        """Every committed transaction that wrote something adds exactly one record to the log, of the form
        {"ta_id": begin timestamp, "commit_timestamp": ..., "updates": {object id: new value}, "deletes": [object
        ids]}. The record is in the queue and, as the commit flushes the log, in its file.

        T1                          T2
        begin (1)
        update x
        update y
        commit (2)
                                    begin (3)
                                    update x
                                    delete y
                                    commit (4)
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in CommitLogTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                log: DurableQueue[dict[str, Any]]
                path: str
                log, path = self._create_log()
                store: TransactionalKeyValueStore = store_class(log=log)

                # T1 inserts x and y and commits; the log now holds its record and nothing else:
                T1: int = store.begin_transaction()
                store.update_object("x", {"owner": "Ada", "balance": 100}, T1)
                store.update_object("y", {"owner": "Bob", "balance": 50}, T1)
                self.assertEqual(log.size(), 0)
                store.commit_transaction(T1)
                record_of_T1: dict[str, Any] = {
                    "ta_id": 1,
                    "commit_timestamp": 2,
                    "updates": {
                        "x": {"owner": "Ada", "balance": 100},
                        "y": {"owner": "Bob", "balance": 50},
                    },
                    "deletes": [],
                }
                self.assertEqual(list(log), [record_of_T1])

                # T2 updates x, deletes y and commits; its record follows the one of T1:
                T2: int = store.begin_transaction()
                store.update_object("x", {"owner": "Ada", "balance": 70}, T2)
                store.delete_object("y", T2)
                store.commit_transaction(T2)
                record_of_T2: dict[str, Any] = {
                    "ta_id": 3,
                    "commit_timestamp": 4,
                    "updates": {"x": {"owner": "Ada", "balance": 70}},
                    "deletes": ["y"],
                }
                self.assertEqual(list(log), [record_of_T1, record_of_T2])

                # the ids and timestamps of the records are those of the store:
                self.assertEqual((T1, T2), (1, 3))
                self.assertEqual(store.TD[T1].committed_timestamp, 2)
                self.assertEqual(store.TD[T2].committed_timestamp, 4)

                # both records were forced to disk by their commits: the file holds them without a further flush
                self.assertEqual(
                    self._records_after_reopen(log, path), [record_of_T1, record_of_T2]
                )

    def test_records_of_overlapping_transactions_are_in_commit_order(self) -> None:
        """The records of two transactions that run at the same time appear in the order of their commits, not of
        their begins.

        T1                          T2
        begin (1)
                                    begin (2)
        update a
                                    update b
                                    commit (3)
        commit (4)
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in CommitLogTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                log: DurableQueue[dict[str, Any]]
                path: str
                log, path = self._create_log()
                store: TransactionalKeyValueStore = store_class(log=log)

                # T1 begins before T2; they write different objects, so both can commit:
                T1: int = store.begin_transaction()
                T2: int = store.begin_transaction()
                store.update_object("a", 1, T1)
                store.update_object("b", 2, T2)

                # T2 commits first, then T1:
                store.commit_transaction(T2)
                store.commit_transaction(T1)

                # the record of T2 comes first, although T2 began later:
                expected: list[dict[str, Any]] = [
                    {
                        "ta_id": T2,
                        "commit_timestamp": 3,
                        "updates": {"b": 2},
                        "deletes": [],
                    },
                    {
                        "ta_id": T1,
                        "commit_timestamp": 4,
                        "updates": {"a": 1},
                        "deletes": [],
                    },
                ]
                self.assertEqual(list(log), expected)
                self.assertEqual(self._records_after_reopen(log, path), expected)

    def test_transactions_that_change_nothing_write_no_record(self) -> None:
        """A transaction that only reads and commits, and a transaction that writes and aborts, add no record to
        the log: after the records of the initial load, the next record is the one of the next transaction that
        writes and commits.

        T1                          T2                          T3
        begin
        read all
        commit
                                    begin
                                    update x
                                    delete y
                                    abort
                                                                begin
                                                                update z
                                                                commit
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in CommitLogTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                log: DurableQueue[dict[str, Any]]
                path: str
                log, path = self._create_log()
                store: TransactionalKeyValueStore = store_class(log=log)

                # load x and y outside of any transaction; each put writes the record of its load:
                store.put("x", 1)
                store.put("y", 2)
                records_of_the_load: list[dict[str, Any]] = [
                    {
                        "ta_id": 0,
                        "commit_timestamp": 0,
                        "updates": {object_id: value},
                        "deletes": [],
                    }
                    for object_id, value in [("x", 1), ("y", 2)]
                ]
                self.assertEqual(list(log), records_of_the_load)

                # T1 reads both objects and commits:
                T1: int = store.begin_transaction()
                self.assertEqual(store.read_objects(T1), [("x", 1), ("y", 2)])
                store.commit_transaction(T1)

                # T2 updates x, deletes y and aborts:
                T2: int = store.begin_transaction()
                store.update_object("x", 10, T2)
                store.delete_object("y", T2)
                store.abort_transaction(T2)

                # the log still holds only the records of the load:
                self.assertEqual(list(log), records_of_the_load)

                # T3 inserts z and commits; its record follows the ones of the load:
                T3: int = store.begin_transaction()
                store.update_object("z", 3, T3)
                store.commit_transaction(T3)
                expected: list[dict[str, Any]] = records_of_the_load + [
                    {
                        "ta_id": T3,
                        "commit_timestamp": 5,
                        "updates": {"z": 3},
                        "deletes": [],
                    }
                ]
                self.assertEqual(list(log), expected)
                self.assertEqual(self._records_after_reopen(log, path), expected)

    def test_transaction_that_fails_validation_writes_no_record(self) -> None:
        """A transaction that is aborted by the validation at its commit adds no record to the log, and the store
        is not stopped: the log holds the record of the initial load of x and those of the transactions that
        committed before and after it.

        T1                          T2                          T3
        begin (1)
                                    begin (2)
        read all -> sees x
        update y
                                    update x
                                    commit (3)
        commit -> aborted
                                                                begin (5)
                                                                update y
                                                                commit (6)
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in CommitLogTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                log: DurableQueue[dict[str, Any]]
                path: str
                log, path = self._create_log()
                store: TransactionalKeyValueStore = store_class(log=log)
                store.put("x", 1)

                # T1 reads x and writes y; T2 changes x, which T1 read, and commits:
                T1: int = store.begin_transaction()
                T2: int = store.begin_transaction()
                self.assertEqual(store.read_objects(T1), [("x", 1)])
                store.update_object("y", 2, T1)
                store.update_object("x", 10, T2)
                store.commit_transaction(T2)

                # the commit of T1 fails the validation:
                with self.assertRaises(TransactionAbortedException):
                    store.commit_transaction(T1)

                # the store is not stopped: T3 writes y, which the aborted T1 no longer holds, and commits
                self.assertFalse(store.stopped)
                T3: int = store.begin_transaction()
                store.update_object("y", 3, T3)
                store.commit_transaction(T3)

                # the log holds the records of the load of x, of T2 and of T3, and none of T1:
                expected: list[dict[str, Any]] = [
                    {
                        "ta_id": 0,
                        "commit_timestamp": 0,
                        "updates": {"x": 1},
                        "deletes": [],
                    },
                    {
                        "ta_id": T2,
                        "commit_timestamp": 3,
                        "updates": {"x": 10},
                        "deletes": [],
                    },
                    {
                        "ta_id": T3,
                        "commit_timestamp": 6,
                        "updates": {"y": 3},
                        "deletes": [],
                    },
                ]
                self.assertEqual(list(log), expected)
                self.assertEqual(self._records_after_reopen(log, path), expected)

    def test_record_holds_the_last_write_of_every_object(self) -> None:
        """The record of a transaction holds, for every object it wrote, only its last write: the last value of
        several updates, a delete after an update only under "deletes", an update after a delete only under
        "updates", and the value None as an update, not as a delete. The object ids under "deletes" are sorted.

        T0                          T1
        begin (1)
        update a, b, c, e
        commit (2)
                                    begin (3)
                                    update a to 1
                                    update a to 2
                                    update c to 3
                                    delete c
                                    delete b
                                    update d to None
                                    delete e
                                    update e to 5
                                    commit (4)
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in CommitLogTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                log: DurableQueue[dict[str, Any]]
                path: str
                log, path = self._create_log()
                store: TransactionalKeyValueStore = store_class(log=log)

                # T0 inserts a, b, c and e and commits:
                T0: int = store.begin_transaction()
                object_id: str
                for object_id in ["a", "b", "c", "e"]:
                    store.update_object(object_id, 0, T0)
                store.commit_transaction(T0)

                # T1 updates a twice:
                T1: int = store.begin_transaction()
                store.update_object("a", 1, T1)
                store.update_object("a", 2, T1)

                # T1 updates and then deletes c, and deletes b:
                store.update_object("c", 3, T1)
                store.delete_object("c", T1)
                store.delete_object("b", T1)

                # T1 inserts d with the value None, and deletes and then updates e:
                store.update_object("d", None, T1)
                store.delete_object("e", T1)
                store.update_object("e", 5, T1)
                store.commit_transaction(T1)

                # the second record is the one of T1, with the last write of each of the five objects:
                record_of_T1: dict[str, Any] = {
                    "ta_id": 3,
                    "commit_timestamp": 4,
                    "updates": {"a": 2, "d": None, "e": 5},
                    "deletes": ["b", "c"],
                }
                self.assertEqual(list(log)[1], record_of_T1)
                records: list[dict[str, Any]] = self._records_after_reopen(log, path)
                self.assertEqual(len(records), 2)
                self.assertEqual(records[1], record_of_T1)

    def test_autocommit_write_adds_a_record(self) -> None:
        """With autocommit, a put and a delete without a transaction id each add the record of their own
        transaction to the log, and a get adds none."""
        store_class: type[TransactionalKeyValueStore]
        for store_class in CommitLogTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                log: DurableQueue[dict[str, Any]]
                path: str
                log, path = self._create_log()
                store: TransactionalKeyValueStore = store_class(
                    autocommit=True, log=log
                )

                # the put runs as the transaction 1 and commits with timestamp 2:
                store.put("x", 1)
                record_of_put: dict[str, Any] = {
                    "ta_id": 1,
                    "commit_timestamp": 2,
                    "updates": {"x": 1},
                    "deletes": [],
                }
                self.assertEqual(list(log), [record_of_put])

                # the get runs as the transaction 3 (commit timestamp 4) and writes no record:
                self.assertEqual(list(store.get("x")), [1])
                self.assertEqual(list(log), [record_of_put])

                # the delete runs as the transaction 5 and commits with timestamp 6:
                store.delete("x")
                record_of_delete: dict[str, Any] = {
                    "ta_id": 5,
                    "commit_timestamp": 6,
                    "updates": {},
                    "deletes": ["x"],
                }
                self.assertEqual(list(log), [record_of_put, record_of_delete])
                self.assertEqual(
                    self._records_after_reopen(log, path),
                    [record_of_put, record_of_delete],
                )

    def test_value_the_log_refuses_aborts_the_transaction_and_the_store_goes_on(
        self,
    ) -> None:
        """If the log refuses the record of a transaction at its commit, as a value cannot be written as JSON, the
        commit raises TransactionAbortedException with the ValueError of the log as its cause and the transaction is
        aborted: it leaves the transaction dictionary, its object keeps no work-in-progress version, an index holds
        no entry of it, and the log file is unchanged. The store is not stopped: the record of the next transaction
        follows the last one before.

        T0                          T1                          T2
        begin (1)
        update w
        commit (2)
                                    begin (3)
                                    update x to a refused value
                                    commit -> aborted
                                                                begin (5)
                                                                update x to 5
                                                                commit (6)
        """
        # the JSON format of the log writes neither an object of a class of our own nor a tuple, nor a Decimal
        # that is NaN nor a datetime (it writes finite Decimals and dates only):
        refused_values: dict[str, object] = {
            "object of a class": self.Stuff(7, 7),
            "tuple": (7, 7),
            "Decimal NaN": Decimal("NaN"),
            "datetime": datetime(1996, 3, 13, 12, 30),
        }
        store_class: type[TransactionalKeyValueStore]
        case: str
        refused_value: object
        for store_class in CommitLogTest.STORE_CLASSES:
            for case, refused_value in refused_values.items():
                with self.subTest(store_class=store_class.__name__, value=case):
                    log: DurableQueue[dict[str, Any]]
                    path: str
                    log, path = self._create_log()
                    store: TransactionalKeyValueStore = store_class(log=log)

                    # the indexed store gets an index on attribute a, which the Stuff object has:
                    index: KeyValueStore[object, str] | None = None
                    if isinstance(store, IndexedTransactionalKeyValueStore):
                        store.create_index("a_idx", "a", "=")
                        index = store.indexes_by_name["a_idx"].index

                    # T0 inserts w and commits, so the log file holds one record:
                    T0: int = store.begin_transaction()
                    store.update_object("w", 1, T0)
                    store.commit_transaction(T0)
                    size_before: int = os.path.getsize(path)

                    # T1 writes the value; the store accepts it, as only the commit builds the log record:
                    T1: int = store.begin_transaction()
                    store.update_object("x", refused_value, T1)

                    # the commit of T1 is aborted, and the error of the log is its cause:
                    with self.assertRaises(TransactionAbortedException) as context:
                        store.commit_transaction(T1)
                    self.assertIsInstance(context.exception.__cause__, ValueError)

                    # T1 is gone and left nothing: no version of x, no index entry, no byte in the log file
                    self.assertNotIn(T1, store.TD)
                    self.assertIsNone(store.key_value_store["x"].wip)
                    self.assertEqual(store.key_value_store["x"].committed, [])
                    if index is not None:
                        self.assertEqual(index.size(), 0)
                    self.assertEqual(os.path.getsize(path), size_before)
                    self.assertEqual(log.size(), 1)

                    # the store is not stopped: T2 writes x with a value the log can write and commits
                    self.assertFalse(store.stopped)
                    T2: int = store.begin_transaction()
                    store.update_object("x", 5, T2)
                    store.commit_transaction(T2)

                    # the record of T2 follows the one of T0, in the queue and in the file:
                    record_of_T2: dict[str, Any] = {
                        "ta_id": 5,
                        "commit_timestamp": 6,
                        "updates": {"x": 5},
                        "deletes": [],
                    }
                    self.assertEqual(list(log)[1:], [record_of_T2])
                    self.assertEqual(
                        self._records_after_reopen(log, path)[1:], [record_of_T2]
                    )

    def test_journal_of_a_transaction_the_log_refuses_ends_with_abort(self) -> None:
        """With the journal on, a transaction whose record the log refuses has the journal entries Begin, Update
        and Abort, and no Commit: the Commit entry is written only after the log write.
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in CommitLogTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                log: DurableQueue[dict[str, Any]]
                log, _ = self._create_log()
                store: TransactionalKeyValueStore = store_class(
                    log=log, record_journal=True
                )

                # T1 writes a tuple, which the log refuses at the commit:
                T1: int = store.begin_transaction()
                store.update_object("x", (7, 7), T1)
                with self.assertRaises(TransactionAbortedException):
                    store.commit_transaction(T1)

                # the journal of T1 tells the abort and no commit:
                self.assertEqual(
                    list(store.journal.get(T1)),
                    [
                        Begin(TA_id=T1),
                        Update(TA_id=T1, object_id="x", new_value=(7, 7)),
                        Abort(TA_id=T1),
                    ],
                )

    def test_failed_flush_of_the_log_stops_the_store(self) -> None:
        """If the log cannot force the record of a transaction to disk, the commit raises LogWriteFailedError with
        the error of the log as its cause, not TransactionAbortedException, and the store is stopped: every
        operation raises LogWriteFailedError from then on and changes nothing. The journal of the transaction
        holds no Commit.

        T1                          T2
        begin (1)
                                    begin (2)
                                    update y
        update x
        commit -> LogWriteFailedError
                                    every operation -> LogWriteFailedError
        """
        # each operation of a stopped store, by its name; those that need a transaction id get the one of T2:
        refused_calls: dict[
            str, Callable[[TransactionalKeyValueStore, int], object]
        ] = {
            "begin_transaction": lambda store, T2: store.begin_transaction(),
            "read_objects": lambda store, T2: store.read_objects(T2),
            "update_object": lambda store, T2: store.update_object(
                "z", self.Stuff(9, 9), T2
            ),
            "delete_object": lambda store, T2: store.delete_object("y", T2),
            "commit_transaction": lambda store, T2: store.commit_transaction(T2),
            "commit_transactions": lambda store, T2: store.commit_transactions([T2]),
            "commit_transactions of an empty group": lambda store, T2: (
                store.commit_transactions([])
            ),
            "abort_transaction": lambda store, T2: store.abort_transaction(T2),
        }
        store_class: type[TransactionalKeyValueStore]
        operation: str
        refused_call: Callable[[TransactionalKeyValueStore, int], object]
        for store_class in CommitLogTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                log: StandInLog = self._create_stand_in_log()
                store: TransactionalKeyValueStore = store_class(
                    log=log, record_journal=True
                )
                if isinstance(store, IndexedTransactionalKeyValueStore):
                    store.create_index("a_idx", "a", "=")

                # T1 and T2 begin and write different objects:
                T1: int = store.begin_transaction()
                T2: int = store.begin_transaction()
                store.update_object("y", 2, T2)
                store.update_object("x", 1, T1)

                # the commit of T1 fails while forcing its record to disk:
                disk_failed: OSError = OSError("disk failed")
                log.flush_error = disk_failed
                with self.assertRaises(LogWriteFailedError) as context:
                    store.commit_transaction(T1)
                self.assertIs(context.exception.__cause__, disk_failed)
                self.assertNotIsInstance(context.exception, TransactionAbortedException)
                self.assertTrue(store.stopped)

                # the journal does not call T1 committed:
                self.assertEqual(
                    [type(entry) for entry in store.journal.get(T1)], [Begin, Update]
                )

                # the log works again, but the store stays stopped: each operation is refused
                log.flush_error = None
                counter_before: int = store.TA_id
                for operation, refused_call in refused_calls.items():
                    with self.subTest(operation=operation):
                        with self.assertRaises(LogWriteFailedError):
                            refused_call(store, T2)

                # the refused operations changed nothing: the store is still stopped, no new id, T2 as it was, no z
                self.assertTrue(store.stopped)
                self.assertEqual(store.TA_id, counter_before)
                self.assertEqual(store.TD[T2].write_set, {"y"})
                self.assertIsNone(store.TD[T2].committed_timestamp)
                self.assertNotIn("z", store.key_value_store)
                self.assertIsInstance(
                    store.key_value_store["y"].wip, VersionedKeyValueStore.UpdateEntry
                )

                # the indexed store also refuses to create and to drop an index; its one index is still there and
                # still empty:
                if isinstance(store, IndexedTransactionalKeyValueStore):
                    with self.subTest(operation="create_index"):
                        with self.assertRaises(LogWriteFailedError):
                            store.create_index("b_idx", "b", "=")
                    with self.subTest(operation="drop_index"):
                        with self.assertRaises(LogWriteFailedError):
                            store.drop_index("a_idx")
                    self.assertEqual(list(store.indexes_by_name), ["a_idx"])
                    self.assertEqual(
                        store.indexes_by_properties,
                        {IndexProperties("a", "="): "a_idx"},
                    )
                    self.assertEqual(store.indexes_by_name["a_idx"].index.size(), 0)

    def test_failed_insert_into_the_log_stops_the_store(self) -> None:
        """If the log fails to take the record of a transaction for another reason than a value it cannot write,
        the commit raises LogWriteFailedError with the error of the log as its cause, not
        TransactionAbortedException, the transaction is not aborted, and the store is stopped. Checked for a log
        whose insert raises OSError and for a durable queue that refuses every insert since one of its flushes
        failed."""
        store_class: type[TransactionalKeyValueStore]
        case: str
        for store_class in CommitLogTest.STORE_CLASSES:
            for case in ["insert raises OSError", "queue is unusable"]:
                with self.subTest(store_class=store_class.__name__, case=case):
                    log: StandInLog = self._create_stand_in_log()
                    store: TransactionalKeyValueStore = store_class(log=log)

                    # T1 writes x, a value the log could write:
                    T1: int = store.begin_transaction()
                    store.update_object("x", 1, T1)

                    # make the insert of the log fail: by an error of its own, or by putting the queue into the
                    # state a failed flush leaves it in, in which its insert raises QueueUnusableError
                    expected_cause: type[Exception]
                    if case == "insert raises OSError":
                        log.insert_error = OSError("disk failed")
                        expected_cause = OSError
                    else:
                        log.unusable = True
                        expected_cause = QueueUnusableError

                    # the commit of T1 reports the failed log write, with the error of the log as its cause:
                    with self.assertRaises(LogWriteFailedError) as context:
                        store.commit_transaction(T1)
                    self.assertIs(type(context.exception.__cause__), expected_cause)
                    self.assertNotIsInstance(
                        context.exception, TransactionAbortedException
                    )

                    # T1 is neither committed nor aborted, the log holds no record, and the store is stopped:
                    self.assertIsNone(store.TD[T1].committed_timestamp)
                    self.assertEqual(log.size(), 0)
                    self.assertTrue(store.stopped)
                    with self.assertRaises(LogWriteFailedError):
                        store.begin_transaction()

    def test_interrupt_during_the_log_write_stops_the_store(self) -> None:
        """An interrupt raised while the log forces the record of a transaction to disk leaves commit_transaction
        as it is, and the store is stopped afterwards."""
        store_class: type[TransactionalKeyValueStore]
        for store_class in CommitLogTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                log: StandInLog = self._create_stand_in_log()
                store: TransactionalKeyValueStore = store_class(log=log)

                # T1 writes x; its commit is interrupted, as by Ctrl-C, while the log is flushed:
                T1: int = store.begin_transaction()
                store.update_object("x", 1, T1)
                log.flush_error = KeyboardInterrupt()
                with self.assertRaises(KeyboardInterrupt):
                    store.commit_transaction(T1)

                # nobody knows whether the record is on disk, so the store is stopped:
                self.assertTrue(store.stopped)
                with self.assertRaises(LogWriteFailedError):
                    store.begin_transaction()

    def test_record_is_on_disk_before_the_versions_become_committed(self) -> None:
        """A commit forces its log record to disk before it touches the store: at the end of the flush the record is
        in the file, while the object still has its work-in-progress version and no committed one, and the journal
        of the transaction holds no Commit yet. During that time the store counts as stopped; after the commit the
        version is committed, the journal ends with the Commit and the store is usable.
        """

        store_class: type[TransactionalKeyValueStore]
        for store_class in CommitLogTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                log: StandInLog = self._create_stand_in_log()
                store: TransactionalKeyValueStore = store_class(
                    log=log, record_journal=True
                )

                # at the end of every flush, note the file, object x and the journal of transaction 1:
                observations: list[CommitLogTest.Observation] = []
                log.after_flush = self._observer_of_x(log, store, 1, observations)

                # T1 inserts x and commits with timestamp 2:
                T1: int = store.begin_transaction()
                store.update_object("x", 1, T1)
                self.assertFalse(store.stopped)
                store.commit_transaction(T1)

                # the commit flushed once; then the record was in the file, x was not committed yet, the store
                # counted as stopped, and the journal of T1 did not call it committed:
                record_of_T1: dict[str, Any] = {
                    "ta_id": 1,
                    "commit_timestamp": 2,
                    "updates": {"x": 1},
                    "deletes": [],
                }
                self.assertEqual(
                    observations,
                    [
                        CommitLogTest.Observation(
                            records_on_disk=[record_of_T1],
                            has_wip=True,
                            number_of_committed_versions=0,
                            stopped=True,
                            journal_entry_types=[Begin, Update],
                        )
                    ],
                )

                # after the commit, x has its committed version and the store is usable:
                self.assertEqual(
                    store.key_value_store["x"].committed,
                    [VersionedKeyValueStore.UpdateEntry(start_validity=2, value=1)],
                )
                self.assertIsNone(store.key_value_store["x"].wip)
                self.assertFalse(store.stopped)
                T2: int = store.begin_transaction()
                self.assertEqual(store.read_objects(T2), [("x", 1)])

                # the journal of T1 now ends with its Commit:
                self.assertEqual(
                    list(store.journal.get(T1)),
                    [
                        Begin(TA_id=T1),
                        Update(TA_id=T1, object_id="x", new_value=1),
                        Commit(TA_id=T1, commit_timestamp=2),
                    ],
                )

    def test_autocommit_operations_are_refused_after_a_failed_flush(self) -> None:
        """With autocommit, a put whose log record cannot be forced to disk raises LogWriteFailedError, and so does
        every later operation without a transaction id, reads included."""
        # each operation without a transaction id, by its name:
        refused_calls: dict[str, Callable[[TransactionalKeyValueStore], object]] = {
            "get": lambda store: store.get("x"),
            "put": lambda store: store.put("z", 3),
            "delete": lambda store: store.delete("x"),
            "bulkload": lambda store: store.bulkload(iter([("z", 3)])),
            "read_objects": lambda store: store.read_objects(None),
            "update_object": lambda store: store.update_object("x", 4, None),
            "delete_object": lambda store: store.delete_object("x", None),
        }
        store_class: type[TransactionalKeyValueStore]
        operation: str
        refused_call: Callable[[TransactionalKeyValueStore], object]
        for store_class in CommitLogTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                log: StandInLog = self._create_stand_in_log()
                store: TransactionalKeyValueStore = store_class(
                    autocommit=True, log=log
                )

                # a first put works; the second one fails while its record is forced to disk:
                store.put("x", 1)
                log.flush_error = OSError("disk failed")
                with self.assertRaises(LogWriteFailedError):
                    store.put("y", 2)
                self.assertTrue(store.stopped)

                # the log works again, but every operation without a transaction id is refused:
                log.flush_error = None
                for operation, refused_call in refused_calls.items():
                    with self.subTest(operation=operation):
                        with self.assertRaises(LogWriteFailedError):
                            refused_call(store)

    def test_transactions_that_change_nothing_do_not_touch_the_log(self) -> None:
        """A transaction that only reads commits, and a transaction that writes aborts, without a call of the log:
        both succeed with a log whose insert and flush would raise, and the store is not stopped.
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in CommitLogTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                # load x, which writes the record of the load; from then on, a call of the log raises:
                log: StandInLog = self._create_stand_in_log()
                store: TransactionalKeyValueStore = store_class(log=log)
                store.put("x", 1)
                log.insert_error = RuntimeError("the log was touched")
                log.flush_error = RuntimeError("the log was touched")

                # T1 reads x and commits with timestamp 2:
                T1: int = store.begin_transaction()
                self.assertEqual(store.read_objects(T1), [("x", 1)])
                store.commit_transaction(T1)
                self.assertEqual(store.TD[T1].committed_timestamp, 2)

                # T2 writes x and aborts:
                T2: int = store.begin_transaction()
                store.update_object("x", 2, T2)
                store.abort_transaction(T2)
                self.assertNotIn(T2, store.TD)

                # the store is not stopped and the log holds only the record of the load:
                self.assertFalse(store.stopped)
                self.assertEqual(log.size(), 1)

    @staticmethod
    def _load_record(updates: dict[str, Any]) -> dict[str, Any]:
        """Returns the log record of a load of the initial state.

        @param updates: the loaded objects, by their ids
        @return: the record, with transaction id 0 and commit timestamp 0
        """
        return {"ta_id": 0, "commit_timestamp": 0, "updates": updates, "deletes": []}

    def test_load_put_forces_its_record_to_disk_before_the_object_is_loaded(
        self,
    ) -> None:
        """Without autocommit, a put before the first transaction writes one record with transaction id 0 and commit
        timestamp 0 and forces it to disk before the object is loaded: at the end of the flush the record is in the
        file, the object is not in the store yet and the store counts as stopped. Afterwards the object has one
        committed version with start timestamp 0 and the store is usable.
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in CommitLogTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                log: StandInLog = self._create_stand_in_log()
                store: TransactionalKeyValueStore = store_class(log=log)

                # at the end of every flush, note the file, whether x is in the store and whether the store is
                # stopped:
                observations: list[tuple[list[dict[str, Any]], bool, bool]] = []

                def observe() -> None:
                    """Notes the state of the file and of the store."""
                    with open(log.path, "rb") as file:
                        records: list[dict[str, Any]] = [
                            record.entry
                            for record in JsonLinesFormat[dict[str, Any]]().read(
                                file, 0
                            )
                        ]
                    observations.append(
                        (records, "x" in store.key_value_store, store.stopped)
                    )

                log.after_flush = observe

                # load x with a put:
                store.put("x", {"owner": "Ada", "balance": 100})

                # the put flushed once; then its record was in the file, x was not loaded and the store was stopped:
                record: dict[str, Any] = self._load_record(
                    {"x": {"owner": "Ada", "balance": 100}}
                )
                self.assertEqual(observations, [([record], False, True)])

                # afterwards x has one committed version with start timestamp 0, and the store is usable:
                self.assertEqual(
                    store.key_value_store["x"].committed,
                    [
                        VersionedKeyValueStore.UpdateEntry(
                            start_validity=0, value={"owner": "Ada", "balance": 100}
                        )
                    ],
                )
                self.assertFalse(store.stopped)
                self.assertEqual(
                    list(store.get("x")), [{"owner": "Ada", "balance": 100}]
                )
                self.assertEqual(self._records_after_reopen(log, log.path), [record])

    def test_load_bulkload_writes_one_record_with_all_objects(self) -> None:
        """Without autocommit, a bulkload before the first transaction writes one record with all its objects, in
        the order of the input, and forces it to disk once, before any object is loaded; then all objects are loaded
        with start timestamp 0.
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in CommitLogTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                log: StandInLog = self._create_stand_in_log()
                store: TransactionalKeyValueStore = store_class(log=log)

                # at the end of every flush, note the ids of the objects in the store:
                loaded_ids_at_flush: list[list[str]] = []
                log.after_flush = lambda: loaded_ids_at_flush.append(
                    list(store.key_value_store.keys())
                )

                # bulkload three objects, not in the order of their ids:
                loaded: dict[str, Any] = {
                    "c": {"owner": "Cy"},
                    "a": {"owner": "Ada"},
                    "b": {"owner": "Bob"},
                }
                store.bulkload(iter(loaded.items()))

                # the bulkload flushed once, and no object was loaded at that time:
                self.assertEqual(loaded_ids_at_flush, [[]])

                # the file holds one record, which lists the objects in the order of the input:
                records: list[dict[str, Any]] = self._records_after_reopen(
                    log, log.path
                )
                self.assertEqual(records, [self._load_record(loaded)])
                self.assertEqual(list(records[0]["updates"]), ["c", "a", "b"])

                # every object has one committed version with start timestamp 0:
                object_id: str
                for object_id in loaded:
                    self.assertEqual(
                        store.key_value_store[object_id].committed,
                        [
                            VersionedKeyValueStore.UpdateEntry(
                                start_validity=0, value=loaded[object_id]
                            )
                        ],
                    )

    def test_commit_after_the_load_appends_its_record_after_the_load_records(
        self,
    ) -> None:
        """The record of the first transaction follows the records of the load, and the transaction reads the loaded
        values.

        load phase                  T1
        put x
        bulkload y, z
                                    begin (1)
                                    read all -> x, y, z
                                    update x
                                    commit (2)
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in CommitLogTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                log: DurableQueue[dict[str, Any]]
                path: str
                log, path = self._create_log()
                store: TransactionalKeyValueStore = store_class(log=log)

                # load x with a put, y and z with a bulkload:
                store.put("x", 1)
                store.bulkload(iter([("y", 2), ("z", 3)]))

                # T1 reads the loaded values, updates x and commits:
                T1: int = store.begin_transaction()
                self.assertEqual(dict(store.read_objects(T1)), {"x": 1, "y": 2, "z": 3})
                store.update_object("x", 10, T1)
                store.commit_transaction(T1)

                # the file holds the two records of the load and then the one of T1:
                self.assertEqual(
                    self._records_after_reopen(log, path),
                    [
                        self._load_record({"x": 1}),
                        self._load_record({"y": 2, "z": 3}),
                        {
                            "ta_id": 1,
                            "commit_timestamp": 2,
                            "updates": {"x": 10},
                            "deletes": [],
                        },
                    ],
                )

    def test_load_of_an_id_that_exists_or_repeats_writes_nothing(self) -> None:
        """With a log, a put of an object id that exists, and a bulkload with an object id that exists or occurs
        twice, raise KeyError, write no record and load nothing; the store is not stopped.
        """
        # each refused load, by its name:
        refused_loads: dict[str, Callable[[TransactionalKeyValueStore], None]] = {
            "put of an existing id": lambda store: store.put("x", 2),
            "bulkload with an existing id": lambda store: store.bulkload(
                iter([("y", 2), ("x", 2)])
            ),
            "bulkload with an id twice": lambda store: store.bulkload(
                iter([("y", 2), ("y", 3)])
            ),
        }
        store_class: type[TransactionalKeyValueStore]
        case: str
        refused_load: Callable[[TransactionalKeyValueStore], None]
        for store_class in CommitLogTest.STORE_CLASSES:
            for case, refused_load in refused_loads.items():
                with self.subTest(store_class=store_class.__name__, case=case):
                    log: DurableQueue[dict[str, Any]]
                    path: str
                    log, path = self._create_log()
                    store: TransactionalKeyValueStore = store_class(log=log)
                    store.put("x", 1)

                    # the load is refused:
                    with self.assertRaisesRegex(KeyError, "already exists"):
                        refused_load(store)

                    # x is unchanged, y is not loaded and the store is not stopped:
                    self.assertEqual(list(store.get("x")), [1])
                    self.assertNotIn("y", store.key_value_store)
                    self.assertFalse(store.stopped)

                    # the log holds only the record of the load of x, in its file and in its write buffer, which
                    # the next flush would write:
                    self.assertEqual(log.size(), 1)
                    self.assertEqual(
                        self._records_after_reopen(log, path),
                        [self._load_record({"x": 1})],
                    )

    def test_load_of_a_value_the_log_refuses_loads_nothing(self) -> None:
        """With a log, a put or a bulkload with a value the log cannot write (a tuple) raises the ValueError of the
        log, writes no record and loads nothing, also not the objects before it in the bulkload; the store is not
        stopped, and a later put loads its object."""
        # each refused load, by its name:
        refused_loads: dict[str, Callable[[TransactionalKeyValueStore], None]] = {
            "put": lambda store: store.put("x", (7, 7)),
            "bulkload": lambda store: store.bulkload(iter([("y", 2), ("x", (7, 7))])),
        }
        store_class: type[TransactionalKeyValueStore]
        case: str
        refused_load: Callable[[TransactionalKeyValueStore], None]
        for store_class in CommitLogTest.STORE_CLASSES:
            for case, refused_load in refused_loads.items():
                with self.subTest(store_class=store_class.__name__, case=case):
                    log: DurableQueue[dict[str, Any]]
                    path: str
                    log, path = self._create_log()
                    store: TransactionalKeyValueStore = store_class(log=log)

                    # the log refuses the record:
                    with self.assertRaises(ValueError):
                        refused_load(store)

                    # nothing is loaded and the store is not stopped:
                    self.assertEqual(len(store.key_value_store), 0)
                    self.assertFalse(store.stopped)

                    # a put with a value the log can write loads its object; its record is the only one:
                    store.put("w", 1)
                    self.assertEqual(
                        self._records_after_reopen(log, path),
                        [self._load_record({"w": 1})],
                    )

    def test_failed_write_of_a_load_record_stops_the_store(self) -> None:
        """If the record of a put or bulkload cannot be written or forced to disk, the load raises
        LogWriteFailedError with the error of the log as its cause, loads nothing, and the store is stopped:
        put, bulkload (also of an empty input) and get of the load phase raise LogWriteFailedError from then on.
        """
        # each failing load: the load, and whether the insert (else the flush) of the log fails:
        failing_loads: dict[
            str, tuple[Callable[[TransactionalKeyValueStore], None], bool]
        ] = {
            "put, flush fails": (lambda store: store.put("x", 1), False),
            "bulkload, flush fails": (
                lambda store: store.bulkload(iter([("x", 1), ("y", 2)])),
                False,
            ),
            "put, insert fails": (lambda store: store.put("x", 1), True),
            "bulkload, insert fails": (
                lambda store: store.bulkload(iter([("x", 1), ("y", 2)])),
                True,
            ),
        }
        # each operation of the load phase, by its name:
        refused_calls: dict[str, Callable[[TransactionalKeyValueStore], object]] = {
            "put": lambda store: store.put("z", 3),
            "bulkload": lambda store: store.bulkload(iter([("z", 3)])),
            "empty bulkload": lambda store: store.bulkload(iter([])),
            "get": lambda store: store.get("w"),
        }
        store_class: type[TransactionalKeyValueStore]
        case: str
        failing_load: Callable[[TransactionalKeyValueStore], None]
        insert_fails: bool
        operation: str
        refused_call: Callable[[TransactionalKeyValueStore], object]
        for store_class in CommitLogTest.STORE_CLASSES:
            for case, (failing_load, insert_fails) in failing_loads.items():
                with self.subTest(store_class=store_class.__name__, case=case):
                    log: StandInLog = self._create_stand_in_log()
                    store: TransactionalKeyValueStore = store_class(log=log)
                    store.put("w", 0)

                    # make the insert or the flush of the log fail:
                    disk_failed: OSError = OSError("disk failed")
                    if insert_fails:
                        log.insert_error = disk_failed
                    else:
                        log.flush_error = disk_failed

                    # the load reports the failed log write, with the error of the log as its cause:
                    with self.assertRaises(LogWriteFailedError) as context:
                        failing_load(store)
                    self.assertIs(context.exception.__cause__, disk_failed)

                    # nothing is loaded and the store is stopped:
                    self.assertNotIn("x", store.key_value_store)
                    self.assertNotIn("y", store.key_value_store)
                    self.assertTrue(store.stopped)

                    # the log works again, but put, bulkload and get are refused and load nothing:
                    log.insert_error = None
                    log.flush_error = None
                    for operation, refused_call in refused_calls.items():
                        with self.subTest(operation=operation):
                            with self.assertRaises(LogWriteFailedError):
                                refused_call(store)
                    self.assertNotIn("z", store.key_value_store)

    def test_interrupt_during_the_log_write_of_a_load_stops_the_store(self) -> None:
        """An interrupt raised while the log takes the record of a put or bulkload or forces it to disk leaves the
        load as it is; nothing is loaded, and the store is stopped afterwards."""
        # each interrupted load, by its name:
        loads: dict[str, Callable[[TransactionalKeyValueStore], None]] = {
            "put": lambda store: store.put("x", 1),
            "bulkload": lambda store: store.bulkload(iter([("x", 1), ("y", 2)])),
        }
        store_class: type[TransactionalKeyValueStore]
        case: str
        load: Callable[[TransactionalKeyValueStore], None]
        interrupted_call: str
        for store_class in CommitLogTest.STORE_CLASSES:
            for case, load in loads.items():
                for interrupted_call in ["insert", "flush"]:
                    with self.subTest(
                        store_class=store_class.__name__,
                        case=case,
                        interrupted_call=interrupted_call,
                    ):
                        log: StandInLog = self._create_stand_in_log()
                        store: TransactionalKeyValueStore = store_class(log=log)

                        # the load is interrupted, as by Ctrl-C, in the insert or the flush of the log:
                        if interrupted_call == "insert":
                            log.insert_error = KeyboardInterrupt()
                        else:
                            log.flush_error = KeyboardInterrupt()
                        with self.assertRaises(KeyboardInterrupt):
                            load(store)

                        # nothing is loaded; nobody knows whether the record is on disk, so the store is stopped:
                        self.assertEqual(len(store.key_value_store), 0)
                        self.assertTrue(store.stopped)
                        with self.assertRaises(LogWriteFailedError):
                            store.begin_transaction()

    def test_error_while_indexing_a_logged_load_stops_the_store(self) -> None:
        """If indexing a loaded object fails after the record of the load was forced to disk, the error is passed on
        and the store is stopped, as its file holds a record of objects that are not all loaded and indexed. Checked
        with an object the log accepts, but whose indexed attribute is a list, which cannot be hashed.
        """
        not_indexable: DictWithAttribute = DictWithAttribute({"owner": "Ada"}, a=[1])

        # each failing load, by its name, and the objects of its record:
        failing_loads: dict[
            str,
            tuple[Callable[[TransactionalKeyValueStore], None], dict[str, Any]],
        ] = {
            "put": (
                lambda store: store.put("x", not_indexable),
                {"x": {"owner": "Ada"}},
            ),
            "bulkload": (
                lambda store: store.bulkload(iter([("w", 1), ("x", not_indexable)])),
                {"w": 1, "x": {"owner": "Ada"}},
            ),
        }
        case: str
        failing_load: Callable[[TransactionalKeyValueStore], None]
        logged: dict[str, Any]
        for case, (failing_load, logged) in failing_loads.items():
            with self.subTest(case=case):
                log: DurableQueue[dict[str, Any]]
                path: str
                log, path = self._create_log()
                store: IndexedTransactionalKeyValueStore = (
                    IndexedTransactionalKeyValueStore(log=log)
                )
                store.create_index("a_idx", "a", "=")

                # the log takes the record, but the index cannot take the list:
                with self.assertRaisesRegex(TypeError, "unhashable"):
                    failing_load(store)

                # the store is stopped and refuses the next operation:
                self.assertTrue(store.stopped)
                with self.assertRaises(LogWriteFailedError):
                    store.begin_transaction()

                # the record was forced to disk before the error:
                self.assertEqual(
                    self._records_after_reopen(log, path), [self._load_record(logged)]
                )

    def test_logged_load_fills_the_indexes(self) -> None:
        """In an indexed store with a log, a put and a bulkload before the first transaction add their objects to an
        existing index: a lookup in the index and a read through it find them."""
        log: DurableQueue[dict[str, Any]]
        log, _ = self._create_log()
        store: IndexedTransactionalKeyValueStore = IndexedTransactionalKeyValueStore(
            log=log
        )
        store.create_index("a_idx", "a", "=")

        # load x with a put, y and z with a bulkload; x and z have the same value of attribute a:
        store.put("x", DictWithAttribute({"owner": "Ada"}, a=1))
        store.bulkload(
            iter(
                [
                    ("y", DictWithAttribute({"owner": "Bob"}, a=2)),
                    ("z", DictWithAttribute({"owner": "Cy"}, a=1)),
                ]
            )
        )

        # the index lists every object under its value:
        index: KeyValueStore[object, str] = store.indexes_by_name["a_idx"].index
        self.assertEqual(list(index.get(1)), ["x", "z"])
        self.assertEqual(list(index.get(2)), ["y"])

        # a transaction that reads through the index finds the loaded objects:
        T1: int = store.begin_transaction()
        self.assertEqual(
            store.read_objects(T1, WHERE_Clause("a", "==", 1)),
            [("x", {"owner": "Ada"}), ("z", {"owner": "Cy"})],
        )

    def test_changing_a_value_after_a_logged_load_changes_neither_store_nor_log(
        self,
    ) -> None:
        """A caller that changes a value after it was loaded with a put or a bulkload changes neither the object in
        the store nor the record in the log. The log is a queue in main memory, which keeps the record it is given
        (a durable queue keeps only its encoded form)."""
        # each load of a given value as object x, by its name:
        loads: dict[str, Callable[[TransactionalKeyValueStore, object], None]] = {
            "put": lambda store, value: store.put("x", value),
            "bulkload": lambda store, value: store.bulkload(iter([("x", value)])),
        }
        store_class: type[TransactionalKeyValueStore]
        case: str
        load: Callable[[TransactionalKeyValueStore, object], None]
        for store_class in CommitLogTest.STORE_CLASSES:
            for case, load in loads.items():
                with self.subTest(store_class=store_class.__name__, case=case):
                    log: ListQueue[dict[str, Any]] = ListQueue[dict[str, Any]]()
                    store: TransactionalKeyValueStore = store_class(log=log)

                    # load x and then change the value in place, also inside its list:
                    value: dict[str, Any] = {"owner": "Ada", "balances": [100]}
                    load(store, value)
                    value["owner"] = "Bob"
                    value["balances"].append(50)

                    # store and log still hold the value as it was loaded:
                    loaded: dict[str, Any] = {"owner": "Ada", "balances": [100]}
                    self.assertEqual(list(store.get("x")), [loaded])
                    self.assertEqual(list(log), [self._load_record({"x": loaded})])

    def test_empty_load_bulkload_writes_no_record(self) -> None:
        """With a log, a bulkload of an empty input before the first transaction does not call the log: it succeeds
        with a log whose insert and flush would raise, and the store is not stopped."""
        store_class: type[TransactionalKeyValueStore]
        for store_class in CommitLogTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                log: StandInLog = self._create_stand_in_log()
                log.insert_error = RuntimeError("the log was touched")
                log.flush_error = RuntimeError("the log was touched")
                store: TransactionalKeyValueStore = store_class(log=log)

                # the empty bulkload loads nothing and leaves log and store as they were:
                store.bulkload(iter([]))
                self.assertEqual(len(store.key_value_store), 0)
                self.assertEqual(log.size(), 0)
                self.assertFalse(store.stopped)

    def test_load_bulkload_without_log_keeps_the_objects_before_an_error(
        self,
    ) -> None:
        """Without a log, a bulkload before the first transaction loads one object after the other: if an object id
        exists, it raises KeyError and keeps the objects loaded before it, and does not load those after it.
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in CommitLogTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                store: TransactionalKeyValueStore = store_class()
                store.put("x", 1)

                # the bulkload stops at the existing x:
                with self.assertRaisesRegex(KeyError, "already exists"):
                    store.bulkload(iter([("y", 2), ("x", 10), ("z", 3)]))

                # y, loaded before x, stays; z, after x, is not loaded; x is unchanged:
                self.assertEqual(list(store.get("y")), [2])
                self.assertNotIn("z", store.key_value_store)
                self.assertEqual(list(store.get("x")), [1])

    # group commit: commit_transactions commits several transactions in the given order with one forced write of
    # the log, and returns the outcome of each transaction:

    @staticmethod
    def _count_flushes(log: StandInLog) -> list[None]:
        """Makes <log> note every successful flush.

        @param log: the stand-in log to watch
        @return: a list that gets one element per successful flush of <log>
        """
        flushes: list[None] = []
        log.after_flush = lambda: flushes.append(None)
        return flushes

    def test_group_of_three_is_forced_to_disk_with_one_flush(self) -> None:
        """Three writing transactions committed in one call are forced to disk with exactly one flush: the log
        holds their three records in the order of the list, with the commit timestamps they get one after the
        other; the result says that all three committed, in the order of the list, and the store is not stopped.

        T1                          T2                          T3
        begin (1)
                                    begin (2)
                                                                begin (3)
        update a
                                    update b
                                                                update c
        ------------------- commit_transactions([T2, T1, T3]) -------------------
                                    commit (4)
        commit (5)
                                                                commit (6)
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in CommitLogTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                log: StandInLog = self._create_stand_in_log()
                flushes: list[None] = self._count_flushes(log)
                store: TransactionalKeyValueStore = store_class(log=log)

                # three transactions write one object each:
                T1: int = store.begin_transaction()
                T2: int = store.begin_transaction()
                T3: int = store.begin_transaction()
                store.update_object("a", 1, T1)
                store.update_object("b", 2, T2)
                store.update_object("c", 3, T3)

                # commit them in one call, in an order that differs from their begins:
                outcomes: dict[int, TransactionAbortedException | None] = (
                    store.commit_transactions([T2, T1, T3])
                )

                # all three committed; the result follows the order of the list:
                self.assertEqual(outcomes, {T2: None, T1: None, T3: None})
                self.assertEqual(list(outcomes), [T2, T1, T3])
                self.assertFalse(store.stopped)

                # one forced write for the whole group:
                self.assertEqual(len(flushes), 1)

                # the commit timestamps follow the list:
                self.assertEqual((T1, T2, T3), (1, 2, 3))
                self.assertEqual(store.TD[T2].committed_timestamp, 4)
                self.assertEqual(store.TD[T1].committed_timestamp, 5)
                self.assertEqual(store.TD[T3].committed_timestamp, 6)

                # the three records are in the file, in the order of the list, without a further flush:
                expected: list[dict[str, Any]] = [
                    {
                        "ta_id": T2,
                        "commit_timestamp": 4,
                        "updates": {"b": 2},
                        "deletes": [],
                    },
                    {
                        "ta_id": T1,
                        "commit_timestamp": 5,
                        "updates": {"a": 1},
                        "deletes": [],
                    },
                    {
                        "ta_id": T3,
                        "commit_timestamp": 6,
                        "updates": {"c": 3},
                        "deletes": [],
                    },
                ]
                self.assertEqual(self._records_after_reopen(log, log.path), expected)

    def test_group_commit_has_the_same_effect_as_committing_one_by_one(
        self,
    ) -> None:
        """Committing transactions in one call leaves the same versions, commit timestamps, trace of committed
        transactions and log records as committing them one by one in the same order with
        :meth:`TransactionalKeyValueStore.commit_transaction`.

        T1                          T2                          T3
        begin (1)
                                    begin (2)
                                                                begin (3)
        update x
        delete y
                                    update z
                                                                read all
                                                                update w
        ----------------- commit T3, T1, T2 (one call or one by one) -----------------
                                                                commit (4)
        commit (5)
                                    commit (6)
        """

        def run(
            store_class: type[TransactionalKeyValueStore],
            log: DurableQueue[dict[str, Any]],
            group: bool,
        ) -> TransactionalKeyValueStore:
            """Builds a store on <log>, runs the schedule and commits T3, T1, T2.

            @param store_class: the class of the store
            @param log: the log of the store
            @param group: whether to commit with one call of commit_transactions or one by one
            @return: the store after the commits
            """
            store: TransactionalKeyValueStore = store_class(log=log)
            store.put("x", 0)
            store.put("y", 0)

            # T1 updates x and deletes y, T2 inserts z, T3 reads all objects and inserts w:
            T1: int = store.begin_transaction()
            T2: int = store.begin_transaction()
            T3: int = store.begin_transaction()
            store.update_object("x", 10, T1)
            store.delete_object("y", T1)
            store.update_object("z", 30, T2)
            store.read_objects(T3)
            store.update_object("w", 40, T3)

            # commit them in the order T3, T1, T2:
            if group:
                store.commit_transactions([T3, T1, T2])
            else:
                for TA_id in [T3, T1, T2]:
                    store.commit_transaction(TA_id)
            return store

        store_class: type[TransactionalKeyValueStore]
        for store_class in CommitLogTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                # build and run two identical stores, one per way to commit:
                group_log: DurableQueue[dict[str, Any]]
                group_path: str
                group_log, group_path = self._create_log()
                single_log: DurableQueue[dict[str, Any]]
                single_path: str
                single_log, single_path = self._create_log()
                grouped: TransactionalKeyValueStore = run(store_class, group_log, True)
                single: TransactionalKeyValueStore = run(store_class, single_log, False)

                # the versions, commit timestamps and trace are the same:
                self.assertEqual(grouped.key_value_store, single.key_value_store)
                self.assertEqual(
                    {
                        TA_id: entry.committed_timestamp
                        for TA_id, entry in grouped.TD.items()
                    },
                    {
                        TA_id: entry.committed_timestamp
                        for TA_id, entry in single.TD.items()
                    },
                )
                self.assertEqual(
                    grouped.committed_transactions_trace,
                    single.committed_transactions_trace,
                )

                # a new transaction reads the same objects in both stores:
                T_grouped: int = grouped.begin_transaction()
                T_single: int = single.begin_transaction()
                self.assertEqual(
                    grouped.read_objects(T_grouped), single.read_objects(T_single)
                )

                # the files of both logs hold the same records, two of the initial load and three of the commits:
                group_records: list[dict[str, Any]] = self._records_after_reopen(
                    group_log, group_path
                )
                self.assertEqual(len(group_records), 5)
                self.assertEqual(
                    group_records, self._records_after_reopen(single_log, single_path)
                )

    def test_group_commit_without_a_log(self) -> None:
        """A store without a log commits a group, and a later transaction reads the committed values.

        T1                          T2                          T3
        begin (1)
                                    begin (2)
        update x
                                    update y
        ---- commit_transactions([T1, T2]) ----
        commit (3)
                                    commit (4)
                                                                begin (5)
                                                                read all -> sees x and y
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in CommitLogTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                store: TransactionalKeyValueStore = store_class()
                self.assertIsNone(store.log)

                # T1 and T2 write one object each and commit in one call:
                T1: int = store.begin_transaction()
                T2: int = store.begin_transaction()
                store.update_object("x", self.Stuff(1, 1), T1)
                store.update_object("y", self.Stuff(2, 2), T2)
                self.assertEqual(
                    store.commit_transactions([T1, T2]), {T1: None, T2: None}
                )
                self.assertFalse(store.stopped)

                # T3 sees both values:
                T3: int = store.begin_transaction()
                self.assertEqual(
                    store.read_objects(T3),
                    [("x", self.Stuff(1, 1)), ("y", self.Stuff(2, 2))],
                )

    def test_read_only_transactions_and_empty_group_need_no_forced_write(
        self,
    ) -> None:
        """A transaction that only reads commits in a group without a record. A group of only such transactions,
        and an empty group, cause no forced write; in a mixed group only the writing transaction adds a record.

        T1                  T2                  T3                  T4
        begin (1)
                            begin (2)
        read all
                            read all
        ---- commit_transactions([T1, T2]) ----
        commit (3)
                            commit (4)
        ---- commit_transactions([]) ----
                                                begin (5)
                                                update x
                                                                    begin (6)
                                                                    read all
        ---------------- commit_transactions([T4, T3]) ----------------
                                                                    commit (7)
                                                commit (8)
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in CommitLogTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                log: StandInLog = self._create_stand_in_log()
                store: TransactionalKeyValueStore = store_class(log=log)

                # load x, which forces its own record to disk, and count the forced writes from here on:
                store.put("x", 1)
                flushes: list[None] = self._count_flushes(log)

                # two read-only transactions commit in one call without a forced write:
                T1: int = store.begin_transaction()
                T2: int = store.begin_transaction()
                self.assertEqual(store.read_objects(T1), [("x", 1)])
                self.assertEqual(store.read_objects(T2), [("x", 1)])
                self.assertEqual(
                    store.commit_transactions([T1, T2]), {T1: None, T2: None}
                )
                self.assertEqual(
                    (
                        store.TD[T1].committed_timestamp,
                        store.TD[T2].committed_timestamp,
                    ),
                    (3, 4),
                )
                self.assertEqual(len(flushes), 0)

                # an empty group returns an empty result without a forced write:
                self.assertEqual(store.commit_transactions([]), {})
                self.assertEqual(len(flushes), 0)
                self.assertFalse(store.stopped)

                # a group of a reading T4 and a writing T3: one forced write, one record behind that of the load:
                T3: int = store.begin_transaction()
                store.update_object("x", 2, T3)
                T4: int = store.begin_transaction()
                self.assertEqual(store.read_objects(T4), [("x", 1)])
                self.assertEqual(
                    store.commit_transactions([T4, T3]), {T4: None, T3: None}
                )
                self.assertEqual(len(flushes), 1)
                self.assertEqual(
                    self._records_after_reopen(log, log.path),
                    [
                        {
                            "ta_id": 0,
                            "commit_timestamp": 0,
                            "updates": {"x": 1},
                            "deletes": [],
                        },
                        {
                            "ta_id": T3,
                            "commit_timestamp": 8,
                            "updates": {"x": 2},
                            "deletes": [],
                        },
                    ],
                )

    class Pair(NamedTuple):
        """A tuple with the attributes a and b: an index on a takes it, the log refuses it, as JSON turns a tuple
        into a list."""

        a: int
        b: int

    def _begin_write_skew_group(
        self, store: TransactionalKeyValueStore
    ) -> tuple[int, int, int]:
        """Puts s and t into <store> and begins three transactions: T1 and T2 both read s and t, T1 updates s and
        T2 updates t (write skew); T3 only inserts u.

        @param store: an empty store
        @return: the ids of T1, T2 and T3, which are 1, 2 and 3
        """
        store.put("s", 1)
        store.put("t", 2)

        # T1 and T2 read both objects, and each updates a different one; T3 writes an object of its own:
        T1: int = store.begin_transaction()
        T2: int = store.begin_transaction()
        T3: int = store.begin_transaction()
        self.assertEqual(store.read_objects(T1), [("s", 1), ("t", 2)])
        self.assertEqual(store.read_objects(T2), [("s", 1), ("t", 2)])
        store.update_object("s", 10, T1)
        store.update_object("t", 20, T2)
        store.update_object("u", 30, T3)
        return T1, T2, T3

    def test_transaction_that_fails_validation_against_an_earlier_one_of_the_group_is_aborted_alone(
        self,
    ) -> None:
        """Under serializable, a transaction of a group that read an object written by an earlier transaction of
        the same group fails validation (write skew): it alone is aborted, its outcome is a
        TransactionAbortedException, and the others commit with one forced write. The commit timestamps are the
        ones of committing one by one: the aborted transaction uses up its timestamp as well. Checked for validation
        by write sets and for brute force validation.

        T1                          T2                          T3
        begin (1)
                                    begin (2)
                                                                begin (3)
        read all
                                    read all
        update s
                                    update t
                                                                update u
        ------------------- commit_transactions([T1, T2, T3]) -------------------
        commit (4)
                                    validation (5) -> aborted,
                                    as T1 changed s
                                                                commit (6)
        """
        store_class: type[TransactionalKeyValueStore]
        brute_force: bool
        for store_class in CommitLogTest.STORE_CLASSES:
            for brute_force in [False, True]:
                with self.subTest(
                    store_class=store_class.__name__, brute_force=brute_force
                ):
                    log: StandInLog = self._create_stand_in_log()
                    store: TransactionalKeyValueStore = store_class(
                        use_brute_force_validation=brute_force, log=log
                    )
                    T1: int
                    T2: int
                    T3: int
                    T1, T2, T3 = self._begin_write_skew_group(store)

                    # commit the three in one call: T2 is aborted, T1 and T3 commit:
                    flushes: list[None] = self._count_flushes(log)
                    outcomes: dict[int, TransactionAbortedException | None] = (
                        store.commit_transactions([T1, T2, T3])
                    )
                    self.assertEqual(list(outcomes), [T1, T2, T3])
                    self.assertIsNone(outcomes[T1])
                    self.assertIsInstance(outcomes[T2], TransactionAbortedException)
                    self.assertIsNone(outcomes[T3])

                    # T2 is gone, and t keeps no work-in-progress version; the store goes on:
                    self.assertNotIn(T2, store.TD)
                    self.assertIsNone(store.key_value_store["t"].wip)
                    self.assertFalse(store.stopped)

                    # the commit timestamps leave the gap of T2, as when committing one by one:
                    single: TransactionalKeyValueStore = store_class(
                        use_brute_force_validation=brute_force
                    )
                    self._begin_write_skew_group(single)
                    single.commit_transaction(T1)
                    with self.assertRaises(TransactionAbortedException):
                        single.commit_transaction(T2)
                    single.commit_transaction(T3)
                    self.assertEqual(store.TD[T1].committed_timestamp, 4)
                    self.assertEqual(store.TD[T3].committed_timestamp, 6)
                    self.assertEqual(
                        (
                            single.TD[T1].committed_timestamp,
                            single.TD[T3].committed_timestamp,
                        ),
                        (4, 6),
                    )
                    self.assertEqual(store.TA_id, single.TA_id)

                    # one forced write with the records of T1 and T3, behind those of the two loaded objects:
                    self.assertEqual(len(flushes), 1)
                    self.assertEqual(
                        [
                            (record["ta_id"], record["commit_timestamp"])
                            for record in self._records_after_reopen(log, log.path)
                        ],
                        [(0, 0), (0, 0), (T1, 4), (T3, 6)],
                    )

    def test_abort_in_a_group_keeps_the_store_stopped_while_records_wait(
        self,
    ) -> None:
        """A transaction of a group that fails validation after an earlier one handed its record to the log is
        aborted without LogWriteFailedError, and the store still counts as stopped until the forced write, as that
        record is not on disk yet; afterwards the store goes on.

        T3 is not part of the group and stays open.

        T1                          T2                          T3
        begin (1)
                                    begin (2)
                                                                begin (3)
        read all
                                    read all
        update s
                                    update t
                                                                update u
        ---------- commit_transactions([T1, T2]) ----------
        commit (4), record handed
        to the log
                                    validation (5) -> aborted
        flush -> store stopped
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in CommitLogTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                log: StandInLog = self._create_stand_in_log()
                store: TransactionalKeyValueStore = store_class(log=log)
                T1: int
                T2: int
                T1, T2, _ = self._begin_write_skew_group(store)

                # note at the end of the flush whether the store counts as stopped:
                stopped_at_flush: list[bool] = []
                log.after_flush = lambda: stopped_at_flush.append(store.stopped)

                # T2 comes last, so nothing sets the flag again after its abort:
                outcomes: dict[int, TransactionAbortedException | None] = (
                    store.commit_transactions([T1, T2])
                )
                self.assertIsNone(outcomes[T1])
                self.assertIsInstance(outcomes[T2], TransactionAbortedException)

                # the store was stopped during the forced write and is usable afterwards:
                self.assertEqual(stopped_at_flush, [True])
                self.assertFalse(store.stopped)
                store.begin_transaction()

    def test_group_with_write_skew_commits_under_snapshot_isolation(self) -> None:
        """Under snapshot isolation, which allows write skew, a group of two transactions that each read what the
        other one writes commits both.

        T3 is not part of the group and stays open.

        T1                          T2                          T3
        begin (1)
                                    begin (2)
                                                                begin (3)
        read all
                                    read all
        update s
                                    update t
                                                                update u
        ---- commit_transactions([T1, T2]) ----
        commit (4)
                                    commit (5)
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in CommitLogTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                log: StandInLog = self._create_stand_in_log()
                store: TransactionalKeyValueStore = store_class(
                    isolation_level="snapshot isolation", log=log
                )
                T1: int
                T2: int
                T1, T2, _ = self._begin_write_skew_group(store)

                # both commit; the timestamps follow the list:
                self.assertEqual(
                    store.commit_transactions([T1, T2]), {T1: None, T2: None}
                )
                self.assertEqual(store.TD[T1].committed_timestamp, 4)
                self.assertEqual(store.TD[T2].committed_timestamp, 5)

    def test_value_the_log_refuses_aborts_only_that_transaction_of_the_group(
        self,
    ) -> None:
        """If the log refuses the record of a transaction in the middle of a group, after the record of an earlier
        one was handed to it, only that transaction is aborted: its outcome has the ValueError of the log as its
        cause, it leaves the transaction dictionary, its object keeps no work-in-progress version and an index on
        attribute a holds no entry of it. The store is not stopped afterwards, and the file holds the records of the
        other two in order.

        T1                          T2                          T3
        begin (1)
                                    begin (2)
                                                                begin (3)
        update x
                                    update y to a refused value
                                                                update z
        ------------------- commit_transactions([T1, T2, T3]) -------------------
        commit (4)
                                    aborted (5)
                                                                commit (6)
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in CommitLogTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                log: StandInLog = self._create_stand_in_log()
                flushes: list[None] = self._count_flushes(log)
                store: TransactionalKeyValueStore = store_class(log=log)

                # the indexed store gets an index on attribute a, which the refused value has:
                index: KeyValueStore[object, str] | None = None
                if isinstance(store, IndexedTransactionalKeyValueStore):
                    store.create_index("a_idx", "a", "=")
                    index = store.indexes_by_name["a_idx"].index

                # T2 writes a value the log refuses, T1 and T3 values it writes; the index takes the value of T2:
                T1: int = store.begin_transaction()
                T2: int = store.begin_transaction()
                T3: int = store.begin_transaction()
                store.update_object("x", 1, T1)
                store.update_object("y", self.Pair(7, 7), T2)
                store.update_object("z", 3, T3)
                if index is not None:
                    self.assertEqual(index.size(), 1)

                # only T2 is aborted, with the error of the log as the cause:
                outcomes: dict[int, TransactionAbortedException | None] = (
                    store.commit_transactions([T1, T2, T3])
                )
                self.assertIsNone(outcomes[T1])
                self.assertEqual(outcomes[T3], None)
                outcome_of_T2: TransactionAbortedException | None = outcomes[T2]
                assert outcome_of_T2 is not None
                self.assertIsInstance(outcome_of_T2.__cause__, ValueError)

                # T2 left nothing behind, and the store is not stopped:
                self.assertNotIn(T2, store.TD)
                self.assertIsNone(store.key_value_store["y"].wip)
                self.assertEqual(store.key_value_store["y"].committed, [])
                if index is not None:
                    self.assertEqual(index.size(), 0)
                self.assertFalse(store.stopped)

                # one forced write with the records of T1 and T3, in order:
                self.assertEqual(len(flushes), 1)
                self.assertEqual(
                    self._records_after_reopen(log, log.path),
                    [
                        {
                            "ta_id": T1,
                            "commit_timestamp": 4,
                            "updates": {"x": 1},
                            "deletes": [],
                        },
                        {
                            "ta_id": T3,
                            "commit_timestamp": 6,
                            "updates": {"z": 3},
                            "deletes": [],
                        },
                    ],
                )

    def test_group_whose_only_writer_is_aborted_needs_no_forced_write(self) -> None:
        """If the log refuses the record of the first and only writing transaction of a group, no record waits for
        the forced write: the log is not forced to disk, the store is not stopped, the read-only transaction after
        it commits, and a later transaction writes and commits.

        T1                          T2
        begin (1)
                                    begin (2)
        update x to a refused value
                                    read all
        ---------- commit_transactions([T1, T2]) ----------
        aborted (3)
                                    commit (4)
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in CommitLogTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                log: StandInLog = self._create_stand_in_log()
                flushes: list[None] = self._count_flushes(log)
                store: TransactionalKeyValueStore = store_class(log=log)

                # T1 writes a value the log refuses, T2 only reads:
                T1: int = store.begin_transaction()
                T2: int = store.begin_transaction()
                store.update_object("x", (7, 7), T1)
                self.assertEqual(store.read_objects(T2), [])

                # T1 is aborted and T2 commits:
                outcomes: dict[int, TransactionAbortedException | None] = (
                    store.commit_transactions([T1, T2])
                )
                self.assertIsInstance(outcomes[T1], TransactionAbortedException)
                self.assertIsNone(outcomes[T2])

                # no record waits, so there was no forced write, and the store is not stopped:
                self.assertEqual(len(flushes), 0)
                self.assertFalse(store.stopped)

                # a later transaction writes and commits; its record is the only one in the file:
                T3: int = store.begin_transaction()
                store.update_object("x", 1, T3)
                store.commit_transaction(T3)
                self.assertEqual(len(flushes), 1)
                self.assertEqual(
                    [
                        record["ta_id"]
                        for record in self._records_after_reopen(log, log.path)
                    ],
                    [T3],
                )

    def test_failed_forced_write_of_a_group_stops_the_store(self) -> None:
        """If the log cannot force the records of a group to disk, commit_transactions raises LogWriteFailedError
        with the error of the log as its cause and returns no outcome; the store is stopped, so a new transaction is
        refused, and the journal holds no Commit for any transaction of the group.

        T1                          T2
        begin (1)
                                    begin (2)
        update x
                                    update y
        ---- commit_transactions([T1, T2]) -> LogWriteFailedError ----
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in CommitLogTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                log: StandInLog = self._create_stand_in_log()
                store: TransactionalKeyValueStore = store_class(
                    log=log, record_journal=True
                )

                # T1 and T2 write one object each:
                T1: int = store.begin_transaction()
                T2: int = store.begin_transaction()
                store.update_object("x", 1, T1)
                store.update_object("y", 2, T2)

                # the forced write fails:
                disk_failed: OSError = OSError("disk failed")
                log.flush_error = disk_failed
                with self.assertRaises(LogWriteFailedError) as context:
                    store.commit_transactions([T1, T2])
                self.assertIs(context.exception.__cause__, disk_failed)

                # the store is stopped:
                self.assertTrue(store.stopped)
                with self.assertRaises(LogWriteFailedError):
                    store.begin_transaction()

                # the journal calls neither transaction committed:
                self.assertEqual(
                    [type(entry) for entry in store.journal.get(T1)], [Begin, Update]
                )
                self.assertEqual(
                    [type(entry) for entry in store.journal.get(T2)], [Begin, Update]
                )

    def test_failed_insert_into_the_log_in_a_group_stops_the_store(self) -> None:
        """If the log fails to take a record of a group for another reason than a value it cannot write,
        commit_transactions raises LogWriteFailedError with the error of the log as its cause, the transaction is
        not aborted, and the store is stopped."""
        store_class: type[TransactionalKeyValueStore]
        for store_class in CommitLogTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                log: StandInLog = self._create_stand_in_log()
                store: TransactionalKeyValueStore = store_class(log=log)

                # T1 writes x, and the insert of the log fails:
                T1: int = store.begin_transaction()
                store.update_object("x", 1, T1)
                disk_failed: OSError = OSError("disk failed")
                log.insert_error = disk_failed
                with self.assertRaises(LogWriteFailedError) as context:
                    store.commit_transactions([T1])
                self.assertIs(context.exception.__cause__, disk_failed)

                # T1 is neither committed nor aborted, and the store is stopped:
                self.assertIsNone(store.TD[T1].committed_timestamp)
                self.assertTrue(store.stopped)
                with self.assertRaises(LogWriteFailedError):
                    store.begin_transaction()

    def test_interrupt_during_the_forced_write_of_a_group_stops_the_store(
        self,
    ) -> None:
        """An interrupt raised while the log forces the records of a group to disk leaves commit_transactions as it
        is, and the store is stopped afterwards.

        T1                          T2
        begin (1)
                                    begin (2)
        update x
                                    update y
        ---------- commit_transactions([T1, T2]) ----------
        flush -> interrupted
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in CommitLogTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                log: StandInLog = self._create_stand_in_log()
                store: TransactionalKeyValueStore = store_class(log=log)

                # T1 and T2 write; the forced write is interrupted, as by Ctrl-C:
                T1: int = store.begin_transaction()
                T2: int = store.begin_transaction()
                store.update_object("x", 1, T1)
                store.update_object("y", 2, T2)
                log.flush_error = KeyboardInterrupt()
                with self.assertRaises(KeyboardInterrupt):
                    store.commit_transactions([T1, T2])

                # nobody knows whether the records are on disk, so the store is stopped:
                self.assertTrue(store.stopped)
                with self.assertRaises(LogWriteFailedError):
                    store.begin_transaction()

    def test_commit_entries_of_a_group_follow_the_forced_write(self) -> None:
        """With the journal on, the Commit entries of a group are written after its forced write: at the end of the
        flush no transaction of the group has one yet and the store counts as stopped; afterwards each committed
        transaction ends with its Commit entry and the one whose record the log refused with Abort.

        T1                          T2                          T3
        begin (1)
                                    begin (2)
                                                                begin (3)
        update x
                                    update y to a refused value
                                                                update z
        ------------------- commit_transactions([T1, T2, T3]) -------------------
        commit (4)
                                    aborted (5)
                                                                commit (6)
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in CommitLogTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                log: StandInLog = self._create_stand_in_log()
                store: TransactionalKeyValueStore = store_class(
                    log=log, record_journal=True
                )

                # T2 writes a value the log refuses, T1 and T3 values it writes:
                T1: int = store.begin_transaction()
                T2: int = store.begin_transaction()
                T3: int = store.begin_transaction()
                store.update_object("x", 1, T1)
                store.update_object("y", (7, 7), T2)
                store.update_object("z", 3, T3)

                # at the end of the flush, note the journal entry types of the group and the stopped flag:
                seen_at_flush: list[tuple[list[list[type[JournalEntry]]], bool]] = []
                log.after_flush = lambda: seen_at_flush.append(
                    (
                        [
                            [type(entry) for entry in store.journal.get(TA_id)]
                            for TA_id in [T1, T2, T3]
                        ],
                        store.stopped,
                    )
                )
                store.commit_transactions([T1, T2, T3])

                # at the flush, T2 is aborted already, and nobody has a Commit; the store counts as stopped:
                self.assertEqual(
                    seen_at_flush,
                    [
                        (
                            [[Begin, Update], [Begin, Update, Abort], [Begin, Update]],
                            True,
                        )
                    ],
                )

                # afterwards, T1 and T3 end with their Commit, T2 with Abort:
                self.assertEqual(
                    list(store.journal.get(T1))[-1],
                    Commit(TA_id=T1, commit_timestamp=4),
                )
                self.assertEqual(list(store.journal.get(T2))[-1], Abort(TA_id=T2))
                self.assertEqual(
                    list(store.journal.get(T3))[-1],
                    Commit(TA_id=T3, commit_timestamp=6),
                )

    @staticmethod
    def _begin_group_whose_middle_validation_raises(
        store: TransactionalKeyValueStore,
    ) -> tuple[int, int, int]:
        """Begins three transactions in the empty <store>: T2 reads with a where clause on attribute a and inserts
        y; T1 inserts x with a value that has no attribute a; T3 inserts z. Once T1 has committed, the validation of
        T2 evaluates the where clause on the value of x and raises AttributeError.

        @param store: an empty store
        @return: the ids of T1, T2 and T3, which are 1, 2 and 3
        """
        T1: int = store.begin_transaction()
        T2: int = store.begin_transaction()
        T3: int = store.begin_transaction()

        # T2 reads with a where clause on attribute a, while the store is still empty:
        assert store.read_objects(T2, WHERE_Clause("a", "==", 7)) == []

        # each transaction inserts an object of its own; the int that T1 writes has no attribute a:
        store.update_object("x", 1, T1)
        store.update_object("y", 2, T2)
        store.update_object("z", 3, T3)
        return T1, T2, T3

    def test_error_in_the_validation_of_a_transaction_aborts_only_that_transaction_of_the_group(
        self,
    ) -> None:
        """If the validation of a transaction in the middle of a group raises an ordinary error, here an
        AttributeError, as its where clause cannot be evaluated on the version an earlier transaction of the group
        installed, only that transaction is aborted: its outcome has the error as its cause, it leaves the
        transaction dictionary and its object keeps neither a work-in-progress nor a committed version. The others
        commit with one forced write, the file holds their records in order, and the store is not stopped: a later
        transaction commits. Checked for validation by write sets and for brute force validation.

        T1                          T2                          T3
        begin (1)
                                    begin (2)
                                                                begin (3)
                                    read where a == 7
        update x (no attribute a)
                                    update y
                                                                update z
        ------------------- commit_transactions([T1, T2, T3]) -------------------
        commit (4)
                                    validation (5) raises
                                    on x -> aborted
                                                                commit (6)
        """
        store_class: type[TransactionalKeyValueStore]
        brute_force: bool
        for store_class in CommitLogTest.STORE_CLASSES:
            for brute_force in [False, True]:
                with self.subTest(
                    store_class=store_class.__name__, brute_force=brute_force
                ):
                    log: StandInLog = self._create_stand_in_log()
                    flushes: list[None] = self._count_flushes(log)
                    store: TransactionalKeyValueStore = store_class(
                        use_brute_force_validation=brute_force, log=log
                    )
                    T1: int
                    T2: int
                    T3: int
                    T1, T2, T3 = self._begin_group_whose_middle_validation_raises(store)

                    # only T2 is aborted, with the error of its validation as the cause:
                    outcomes: dict[int, TransactionAbortedException | None] = (
                        store.commit_transactions([T1, T2, T3])
                    )
                    self.assertEqual(list(outcomes), [T1, T2, T3])
                    self.assertIsNone(outcomes[T1])
                    self.assertIsNone(outcomes[T3])
                    outcome_of_T2: TransactionAbortedException | None = outcomes[T2]
                    self.assertIsInstance(outcome_of_T2, TransactionAbortedException)
                    assert outcome_of_T2 is not None
                    self.assertIsInstance(outcome_of_T2.__cause__, AttributeError)

                    # T2 left nothing behind, and T1 and T3 are committed:
                    self.assertNotIn(T2, store.TD)
                    self.assertIsNone(store.key_value_store["y"].wip)
                    self.assertEqual(store.key_value_store["y"].committed, [])
                    self.assertEqual(store.TD[T1].committed_timestamp, 4)
                    self.assertEqual(store.TD[T3].committed_timestamp, 6)

                    # one forced write for the group:
                    self.assertEqual(len(flushes), 1)

                    # the store is not stopped: a later transaction writes and commits:
                    self.assertFalse(store.stopped)
                    T4: int = store.begin_transaction()
                    store.update_object("w", 4, T4)
                    store.commit_transaction(T4)
                    self.assertEqual(len(flushes), 2)

                    # the file holds the records of T1 and T3, in order, and then the one of T4:
                    self.assertEqual(
                        self._records_after_reopen(log, log.path),
                        [
                            {
                                "ta_id": T1,
                                "commit_timestamp": 4,
                                "updates": {"x": 1},
                                "deletes": [],
                            },
                            {
                                "ta_id": T3,
                                "commit_timestamp": 6,
                                "updates": {"z": 3},
                                "deletes": [],
                            },
                            {
                                "ta_id": T4,
                                "commit_timestamp": 8,
                                "updates": {"w": 4},
                                "deletes": [],
                            },
                        ],
                    )

    def test_error_in_the_validation_of_a_transaction_aborts_only_that_transaction_of_a_group_without_a_log(
        self,
    ) -> None:
        """Without a log, too, a transaction of a group whose validation raises an ordinary error is aborted alone,
        with the error as the cause of its outcome; the others commit, and a later transaction reads their values.

        T1                          T2                          T3
        begin (1)
                                    begin (2)
                                                                begin (3)
                                    read where a == 7
        update x (no attribute a)
                                    update y
                                                                update z
        ------------------- commit_transactions([T1, T2, T3]) -------------------
        commit (4)
                                    validation (5) raises
                                    on x -> aborted
                                                                commit (6)
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in CommitLogTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                store: TransactionalKeyValueStore = store_class()
                T1: int
                T2: int
                T3: int
                T1, T2, T3 = self._begin_group_whose_middle_validation_raises(store)

                # only T2 is aborted, with the error of its validation as the cause:
                outcomes: dict[int, TransactionAbortedException | None] = (
                    store.commit_transactions([T1, T2, T3])
                )
                self.assertEqual(list(outcomes), [T1, T2, T3])
                self.assertIsNone(outcomes[T1])
                self.assertIsNone(outcomes[T3])
                outcome_of_T2: TransactionAbortedException | None = outcomes[T2]
                self.assertIsInstance(outcome_of_T2, TransactionAbortedException)
                assert outcome_of_T2 is not None
                self.assertIsInstance(outcome_of_T2.__cause__, AttributeError)

                # T2 left nothing behind, and the store is not stopped:
                self.assertNotIn(T2, store.TD)
                self.assertIsNone(store.key_value_store["y"].wip)
                self.assertEqual(store.key_value_store["y"].committed, [])
                self.assertFalse(store.stopped)

                # a later transaction reads the values of T1 and T3, and none of T2:
                T4: int = store.begin_transaction()
                self.assertEqual(store.read_objects(T4), [("x", 1), ("z", 3)])

    def test_journal_of_a_group_with_an_error_in_a_validation_has_commit_and_abort_entries(
        self,
    ) -> None:
        """With the journal on, a transaction of a group whose validation raises an ordinary error ends with an
        Abort entry, and the transactions committed in the group end with their Commit entries.

        T1                          T2                          T3
        begin (1)
                                    begin (2)
                                                                begin (3)
                                    read where a == 7
        update x (no attribute a)
                                    update y
                                                                update z
        ------------------- commit_transactions([T1, T2, T3]) -------------------
        commit (4)
                                    validation (5) raises
                                    on x -> aborted
                                                                commit (6)
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in CommitLogTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                store: TransactionalKeyValueStore = store_class(
                    log=self._create_stand_in_log(), record_journal=True
                )
                T1: int
                T2: int
                T3: int
                T1, T2, T3 = self._begin_group_whose_middle_validation_raises(store)
                store.commit_transactions([T1, T2, T3])

                # T1 and T3 end with their Commit:
                self.assertEqual(
                    list(store.journal.get(T1))[-1],
                    Commit(TA_id=T1, commit_timestamp=4),
                )
                self.assertEqual(
                    list(store.journal.get(T3))[-1],
                    Commit(TA_id=T3, commit_timestamp=6),
                )

                # T2 ends with Abort and has no Commit:
                self.assertEqual(
                    [type(entry) for entry in store.journal.get(T2)],
                    [Begin, Update, Abort],
                )

    def test_duplicate_id_in_a_group_leaves_the_store_stopped(self) -> None:
        """A group that lists a transaction twice raises RuntimeError at the second time; as the record of the first
        time was handed to the log but not forced to disk, the store stays stopped."""
        store_class: type[TransactionalKeyValueStore]
        for store_class in CommitLogTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                log: StandInLog = self._create_stand_in_log()
                store: TransactionalKeyValueStore = store_class(log=log)

                # T1 writes x and is listed twice:
                T1: int = store.begin_transaction()
                store.update_object("x", 1, T1)
                with self.assertRaises(RuntimeError):
                    store.commit_transactions([T1, T1])

                # the store is stopped:
                self.assertTrue(store.stopped)
                with self.assertRaises(LogWriteFailedError):
                    store.begin_transaction()

    def test_duplicate_id_in_a_group_without_a_log_leaves_the_earlier_ones_committed(
        self,
    ) -> None:
        """Without a log, a group that lists a transaction twice raises RuntimeError at the second time; the
        transaction is committed from the first time, and the store goes on: a later transaction reads its value.
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in CommitLogTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                store: TransactionalKeyValueStore = store_class()

                # T1 writes x and is listed twice:
                T1: int = store.begin_transaction()
                store.update_object("x", 1, T1)
                with self.assertRaises(RuntimeError):
                    store.commit_transactions([T1, T1])

                # T1 is committed, and the store is not stopped:
                self.assertIsNotNone(store.TD[T1].committed_timestamp)
                self.assertFalse(store.stopped)

                # a later transaction reads the value of T1:
                T2: int = store.begin_transaction()
                self.assertEqual(store.read_objects(T2), [("x", 1)])


class RecoveryTest(AbstractUnitTest):
    """Recovery of the transactional stores: a store created on a log that holds records replays them, so that
    everything committed or loaded before a crash is back and new transactions go on from there.

    A crash is simulated by closing the files of the log without a clean close, as a process that dies does; the
    store is then recovered by opening the file again with a new queue and creating a new store on it.
    """

    # the store classes the tests run on (the indexed store must recover as its base class does):
    STORE_CLASSES: list[type[TransactionalKeyValueStore]] = [
        TransactionalKeyValueStore,
        IndexedTransactionalKeyValueStore,
    ]

    # the isolation levels and validation methods the tests of validation after recovery run with:
    VALIDATION_SETTINGS: list[tuple[IsolationLevel, bool]] = [
        ("serializable", False),
        ("serializable", True),
        ("snapshot isolation", False),
    ]

    def _create_log_path(self) -> str:
        """Creates a temporary folder that is removed after the test.

        @return: the path of a log file in that folder; the file does not exist yet
        """
        folder: tempfile.TemporaryDirectory[str] = (
            tempfile.TemporaryDirectory()  # pylint: disable=consider-using-with
        )
        self.addCleanup(folder.cleanup)
        return os.path.join(folder.name, "log-000001.jsonl")

    def _open_log(self, path: str) -> DurableQueue[dict[str, Any]]:
        """Opens a durable queue on the file <path>, without the full sync of macOS (slow and not what these tests
        are about); the queue is closed after the test.

        @param path: the path of the log file
        @return: the queue
        """
        log: DurableQueue[dict[str, Any]] = DurableQueue[dict[str, Any]](
            path, full_sync=False
        )
        self.addCleanup(log.close)
        return log

    @staticmethod
    def _crash(log: DurableQueue[dict[str, Any]]) -> None:
        """Simulates a crash of the process that has <log> open: the handles on the file are closed, the write
        buffer is lost and the marker file stays. This calls the private _close_files(), as the public close() is a
        clean close.

        @param log: the log to crash; it must not be used afterwards
        """
        log._close_files()  # pylint: disable=protected-access

    def _recover(
        self,
        store_class: type[TransactionalKeyValueStore],
        path: str,
        **settings: Any,
    ) -> tuple[TransactionalKeyValueStore, DurableQueue[dict[str, Any]]]:
        """Recovers a store after a crash: opens the log file again with a new queue and creates a new store on it.

        @param store_class: the class of the new store
        @param path: the path of the log file
        @param settings: further arguments of the constructor of the store, e.g. the isolation level
        @return: the recovered store and its log
        """
        log: DurableQueue[dict[str, Any]] = self._open_log(path)
        return store_class(log=log, **settings), log

    @staticmethod
    def _read_all(store: TransactionalKeyValueStore) -> dict[str, object]:
        """Reads all objects in a transaction of their own, which commits.

        @param store: the store to read
        @return: the visible objects, by their ids
        """
        TA_id: int = store.begin_transaction()
        objects: dict[str, object] = dict(store.read_objects(TA_id))
        store.commit_transaction(TA_id)
        return objects

    @staticmethod
    def _committed_versions(
        store: TransactionalKeyValueStore, object_id: str
    ) -> list[tuple[int, object]]:
        """Lists the committed versions of an object, read from the internal layout of the store.

        @param store: the store
        @param object_id: the id of the object
        @return: (start timestamp, value) of every committed version, in list order; a delete marker has the value
        "<deleted>"
        """
        return [
            (
                version.start_validity,
                (
                    version.value
                    if isinstance(version, VersionedKeyValueStore.UpdateEntry)
                    else "<deleted>"
                ),
            )
            for version in store.key_value_store[object_id].committed
        ]

    @staticmethod
    def _records_in_file(path: str) -> list[dict[str, Any]]:
        """Reads the records in the log file without opening a queue on it, which would remove the marker file of
        the queue that has it open.

        @param path: the path of the log file
        @return: the records in the file, in file order
        """
        with open(path, "rb") as file:
            return [
                record.entry
                for record in JsonLinesFormat[dict[str, Any]]().read(file, 0)
            ]

    def test_committed_updates_and_deletes_come_back_and_uncommitted_writes_do_not(
        self,
    ) -> None:
        """After a crash, a new store on the log holds the final state of every committed transaction: updated
        objects have their last committed value, deleted objects are gone. The writes of a transaction that was
        still running at the crash are lost.

        T1                  T2                  T3
        begin (1)
        insert x, y
        commit (2)
                            begin (3)
                            update x
                            delete y
                            commit (4)
                                                begin (5)
                                                update x
                                                insert z
        crash
        recovery
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in RecoveryTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                path: str = self._create_log_path()
                log: DurableQueue[dict[str, Any]] = self._open_log(path)
                store: TransactionalKeyValueStore = store_class(log=log)

                # T1 inserts x and y, T2 updates x and deletes y; both commit:
                T1: int = store.begin_transaction()
                store.update_object("x", {"balance": 100}, T1)
                store.update_object("y", {"balance": 50}, T1)
                store.commit_transaction(T1)
                T2: int = store.begin_transaction()
                store.update_object("x", {"balance": 70}, T2)
                store.delete_object("y", T2)
                store.commit_transaction(T2)

                # T3 writes x and z and is still running at the crash:
                T3: int = store.begin_transaction()
                store.update_object("x", {"balance": 0}, T3)
                store.update_object("z", {"balance": 1}, T3)
                self._crash(log)

                # the marker file left by the crash makes the new queue see the crash:
                recovered: TransactionalKeyValueStore
                recovered_log: DurableQueue[dict[str, Any]]
                recovered, recovered_log = self._recover(store_class, path)
                self.assertTrue(recovered_log.opened_after_crash)

                # the recovered store holds x as T2 left it; y is deleted, and the writes of T3 are lost:
                self.assertEqual(self._read_all(recovered), {"x": {"balance": 70}})

    def test_row_with_decimal_and_date_comes_back_exactly(self) -> None:
        """A committed row with a Decimal and a date is back after a crash with the same types and the same digits
        and exponent of the Decimal (17.00, not 17).

        T1
        begin (1)
        insert lineitem/1
        commit (2)
        crash
        recovery
        """
        row: dict[str, Any] = {
            "l_quantity": Decimal("17.00"),
            "l_discount": Decimal("0.04"),
            "l_shipdate": date(1996, 3, 13),
        }
        store_class: type[TransactionalKeyValueStore]
        for store_class in RecoveryTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                path: str = self._create_log_path()
                log: DurableQueue[dict[str, Any]] = self._open_log(path)
                store: TransactionalKeyValueStore = store_class(log=log)

                # T1 commits the row:
                T1: int = store.begin_transaction()
                store.update_object("lineitem/1", row, T1)
                store.commit_transaction(T1)
                self._crash(log)

                # the recovered store holds an equal row:
                recovered: TransactionalKeyValueStore
                recovered, _ = self._recover(store_class, path)
                objects: dict[str, Any] = self._read_all(recovered)
                self.assertEqual(objects, {"lineitem/1": row})

                # every value has its exact type, and the Decimals keep their digits and exponents:
                recovered_row: dict[str, Any] = objects["lineitem/1"]
                self.assertEqual(
                    {key: type(value) for key, value in recovered_row.items()},
                    {"l_quantity": Decimal, "l_discount": Decimal, "l_shipdate": date},
                )
                self.assertEqual(
                    recovered_row["l_quantity"].as_tuple(), Decimal("17.00").as_tuple()
                )
                self.assertEqual(
                    recovered_row["l_discount"].as_tuple(), Decimal("0.04").as_tuple()
                )

    def test_recovered_store_starts_without_transactions(self) -> None:
        """A recovered store is not stopped, and its transaction dictionary, its trace of committed transactions and
        its journal are empty, also if it keeps the journal: no transaction runs across a crash.

        T1                  T2
        begin (1)
        insert x
        commit (2)
                            begin (3)
                            update x
        crash
        recovery
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in RecoveryTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                path: str = self._create_log_path()
                log: DurableQueue[dict[str, Any]] = self._open_log(path)
                store: TransactionalKeyValueStore = store_class(
                    log=log, record_journal=True
                )

                # T1 commits x, T2 is running at the crash:
                T1: int = store.begin_transaction()
                store.update_object("x", 1, T1)
                store.commit_transaction(T1)
                T2: int = store.begin_transaction()
                store.update_object("x", 2, T2)
                self._crash(log)

                # the recovered store knows no transaction and is usable:
                recovered: TransactionalKeyValueStore
                recovered, _ = self._recover(store_class, path, record_journal=True)
                self.assertFalse(recovered.stopped)
                self.assertEqual(recovered.TD, {})
                self.assertEqual(recovered.committed_transactions_trace, [])
                self.assertEqual(recovered.journal.size(), 0)
                self.assertEqual(self._read_all(recovered), {"x": 1})

    def test_initial_load_comes_back_and_the_load_phase_stays_open(self) -> None:
        """The objects of an initial load (put and bulkload) come back after a crash. If no transaction had
        committed, the counter stays at 1 and the load phase is still open: a further put loads an object and
        appends its record at the end of the log.

        load phase
        put x
        bulkload y, z
        crash
        recovery
        put w
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in RecoveryTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                path: str = self._create_log_path()
                log: DurableQueue[dict[str, Any]] = self._open_log(path)
                store: TransactionalKeyValueStore = store_class(log=log)

                # load x with a put, y and z with a bulkload, and crash:
                store.put("x", 1)
                store.bulkload(iter([("y", 2), ("z", 3)]))
                self._crash(log)

                # the recovered store is still in the load phase and holds the loaded objects:
                recovered: TransactionalKeyValueStore
                recovered, _ = self._recover(store_class, path)
                self.assertEqual(recovered.TA_id, 1)
                self.assertEqual(list(recovered.get("x")), [1])
                self.assertEqual(list(recovered.get("y")), [2])
                self.assertEqual(list(recovered.get("z")), [3])

                # a further put loads w; its record follows the two records of the load before the crash:
                recovered.put("w", 4)
                self.assertEqual(
                    self._records_in_file(path),
                    [
                        {
                            "ta_id": 0,
                            "commit_timestamp": 0,
                            "updates": updates,
                            "deletes": [],
                        }
                        for updates in [{"x": 1}, {"y": 2, "z": 3}, {"w": 4}]
                    ],
                )

                # the first transaction sees all four objects:
                self.assertEqual(
                    self._read_all(recovered), {"x": 1, "y": 2, "z": 3, "w": 4}
                )

    def test_after_commits_the_load_phase_is_over_and_the_counter_follows_the_log(
        self,
    ) -> None:
        """If the log holds a commit, the recovered store is past the load phase (put without autocommit raises
        RuntimeError), and its counter is the highest commit timestamp in the log plus one, so that new transaction
        ids and commit timestamps are greater than every timestamp in the log. Ids that a transaction used up
        without writing a record are not in the log and are given out again.

        load phase          T1                  T2                  T3
        put x
                            begin (1)
                                                begin (2)
                                                insert y
                                                commit (3)
                            update x
                            commit (4)
                                                                    begin (5)
                                                                    abort
        crash
        recovery
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in RecoveryTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                path: str = self._create_log_path()
                log: DurableQueue[dict[str, Any]] = self._open_log(path)
                store: TransactionalKeyValueStore = store_class(log=log)

                # load x; T2 commits before T1, so the highest commit timestamp (4) is that of T1:
                store.put("x", 1)
                T1: int = store.begin_transaction()
                T2: int = store.begin_transaction()
                store.update_object("y", 2, T2)
                store.commit_transaction(T2)
                store.update_object("x", 10, T1)
                store.commit_transaction(T1)

                # T3 uses up the id 5 and aborts, so it writes no record:
                T3: int = store.begin_transaction()
                store.abort_transaction(T3)
                self.assertEqual(T3, 5)
                self._crash(log)

                # the counter of the recovered store follows the highest commit timestamp in the log:
                recovered: TransactionalKeyValueStore
                recovered, _ = self._recover(store_class, path)
                self.assertEqual(recovered.TA_id, 5)

                # the load phase is over:
                with self.assertRaises(RuntimeError):
                    recovered.put("w", 3)

                # a new transaction gets the next id and sees x and y as committed:
                T4: int = recovered.begin_transaction()
                self.assertEqual(T4, 5)
                self.assertEqual(dict(recovered.read_objects(T4)), {"x": 10, "y": 2})

    def test_commit_after_recovery_appends_its_record_and_a_second_recovery_gives_the_combined_state(
        self,
    ) -> None:
        """A commit after recovery appends its record at the end of the log, after the records from before the
        crash. A second crash and recovery give the state of the commits before and after the first recovery.

        T1                  T2
        begin (1)
        insert x
        commit (2)
        crash
        recovery
                            begin (3)
                            update x
                            insert y
                            commit (4)
        crash
        recovery
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in RecoveryTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                path: str = self._create_log_path()
                log: DurableQueue[dict[str, Any]] = self._open_log(path)
                store: TransactionalKeyValueStore = store_class(log=log)

                # T1 inserts x and commits; then the process crashes:
                T1: int = store.begin_transaction()
                store.update_object("x", 1, T1)
                store.commit_transaction(T1)
                self._crash(log)

                # after recovery, T2 updates x, inserts y and commits:
                recovered: TransactionalKeyValueStore
                recovered_log: DurableQueue[dict[str, Any]]
                recovered, recovered_log = self._recover(store_class, path)
                T2: int = recovered.begin_transaction()
                recovered.update_object("x", 2, T2)
                recovered.update_object("y", 3, T2)
                recovered.commit_transaction(T2)

                # the record of T2 follows the one of T1 in the file:
                self.assertEqual(
                    self._records_in_file(path),
                    [
                        {
                            "ta_id": 1,
                            "commit_timestamp": 2,
                            "updates": {"x": 1},
                            "deletes": [],
                        },
                        {
                            "ta_id": 3,
                            "commit_timestamp": 4,
                            "updates": {"x": 2, "y": 3},
                            "deletes": [],
                        },
                    ],
                )

                # a second crash and recovery give the state after T2, and the counter goes on after it:
                self._crash(recovered_log)
                second: TransactionalKeyValueStore
                second, _ = self._recover(store_class, path)
                self.assertEqual(second.TA_id, 5)
                self.assertEqual(self._read_all(second), {"x": 2, "y": 3})

    def test_delete_of_an_object_without_committed_version_comes_back_as_a_delete(
        self,
    ) -> None:
        """A committed delete of an object that has no committed version (its insert was aborted) writes a record
        with only the delete. After recovery the object has a committed delete marker and is not visible: a read does
        not return it, and get with autocommit raises KeyError.

        T1                  T2
        begin (1)
        insert x
        abort
                            begin (2)
                            delete x
                            commit (3)
        crash
        recovery
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in RecoveryTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                path: str = self._create_log_path()
                log: DurableQueue[dict[str, Any]] = self._open_log(path)
                store: TransactionalKeyValueStore = store_class(log=log)

                # T1 inserts x and aborts, which leaves x without any version; T2 deletes x and commits:
                T1: int = store.begin_transaction()
                store.update_object("x", 1, T1)
                store.abort_transaction(T1)
                T2: int = store.begin_transaction()
                store.delete_object("x", T2)
                store.commit_transaction(T2)
                self.assertEqual(
                    self._records_in_file(path),
                    [
                        {
                            "ta_id": 2,
                            "commit_timestamp": 3,
                            "updates": {},
                            "deletes": ["x"],
                        }
                    ],
                )
                self._crash(log)

                # after recovery, the delete of x is there, and x is neither read nor got:
                recovered: TransactionalKeyValueStore
                recovered, _ = self._recover(store_class, path, autocommit=True)
                self.assertEqual(recovered.TA_id, 4)
                self.assertEqual(
                    self._committed_versions(recovered, "x"), [(3, "<deleted>")]
                )
                self.assertEqual(self._read_all(recovered), {})
                with self.assertRaises(KeyError):
                    recovered.get("x")

    def test_torn_tail_is_cut_off_and_its_transaction_is_not_recovered(self) -> None:
        """A half record at the end of the log file (a torn tail) is cut off when the log is opened again, and the
        recovered store does not hold its writes; the counter follows the last complete record. The test appends
        the first half of a record of T2 to the file by hand after the crash, as a crash in the middle of a write
        would leave it.

        T1                  T2
        begin (1)
        insert x
        commit (2)
        crash
                            first half of its record appended to the file by hand
        recovery
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in RecoveryTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                path: str = self._create_log_path()
                log: DurableQueue[dict[str, Any]] = self._open_log(path)
                store: TransactionalKeyValueStore = store_class(log=log)

                # T1 inserts x and commits; then the process crashes:
                T1: int = store.begin_transaction()
                store.update_object("x", 1, T1)
                store.commit_transaction(T1)
                self._crash(log)

                # append the first half of a record of T2 to the file by hand:
                record_of_T2: bytes = (
                    JsonLinesFormat[dict[str, Any]]()
                    .encode(
                        {
                            "ta_id": 3,
                            "commit_timestamp": 4,
                            "updates": {"x": 2},
                            "deletes": [],
                        },
                        log.last_checksum,
                    )
                    .data
                )
                half: bytes = record_of_T2[: len(record_of_T2) // 2]
                with open(path, "ab") as file:
                    file.write(half)

                # opening the log again cuts off the half record; the store holds x as T1 left it:
                recovered: TransactionalKeyValueStore
                recovered_log: DurableQueue[dict[str, Any]]
                recovered, recovered_log = self._recover(store_class, path)
                self.assertEqual(recovered_log.discarded_bytes, len(half))
                self.assertEqual(recovered.TA_id, 3)
                self.assertEqual(self._read_all(recovered), {"x": 1})

    def test_recovery_tells_whether_the_transaction_of_a_failed_commit_committed(
        self,
    ) -> None:
        """If forcing the record of a transaction to disk fails, the store stops, as it is unknown whether the
        transaction committed. Recovery answers this from the file alone: the transaction committed if its record is
        there, and never happened otherwise. The recovered store is not stopped.

        T1                  T2
        begin (1)
        insert x
        commit (2)
                            begin (3)
                            update x
                            commit -> LogWriteFailedError, the store stops
        crash
        recovery
        """

        def fail_after_writing() -> None:
            """Raises the error of a forced write that fails once the record is in the file."""
            raise OSError("disk failed")

        store_class: type[TransactionalKeyValueStore]
        record_in_file: bool
        for store_class in RecoveryTest.STORE_CLASSES:
            for record_in_file in (False, True):
                with self.subTest(
                    store_class=store_class.__name__, record_in_file=record_in_file
                ):
                    path: str = self._create_log_path()
                    log: StandInLog = StandInLog(path)
                    self.addCleanup(log.close)
                    store: TransactionalKeyValueStore = store_class(log=log)

                    # T1 inserts x and commits:
                    T1: int = store.begin_transaction()
                    store.update_object("x", 1, T1)
                    store.commit_transaction(T1)

                    # the commit of T2 fails, either before or after its record is in the file; the store stops:
                    if record_in_file:
                        log.after_flush = fail_after_writing
                    else:
                        log.flush_error = OSError("disk failed")
                    T2: int = store.begin_transaction()
                    store.update_object("x", 2, T2)
                    with self.assertRaises(LogWriteFailedError):
                        store.commit_transaction(T2)
                    self.assertTrue(store.stopped)
                    self._crash(log)

                    # the recovered store holds the write of T2 exactly if its record is in the file:
                    recovered: TransactionalKeyValueStore
                    recovered, _ = self._recover(store_class, path)
                    self.assertFalse(recovered.stopped)
                    self.assertEqual(recovered.TA_id, 5 if record_in_file else 3)
                    self.assertEqual(
                        self._read_all(recovered), {"x": 2 if record_in_file else 1}
                    )

    def test_group_commit_comes_back_as_it_was_reported(self) -> None:
        """After a crash, the recovered store holds the writes of exactly those transactions of a group that
        commit_transactions reported as committed, each with its own commit timestamp.

        T1                          T2                          T3
        begin (1)
                                    begin (2)
                                                                begin (3)
        insert x
                                    insert y with a value the log refuses
                                                                insert z
        ------------------- commit_transactions([T1, T2, T3]) -------------------
        commit (4)
                                    aborted (5)
                                                                commit (6)
        crash
        recovery
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in RecoveryTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                path: str = self._create_log_path()
                log: DurableQueue[dict[str, Any]] = self._open_log(path)
                store: TransactionalKeyValueStore = store_class(log=log)

                # T1, T2 and T3 insert one object each; T2 inserts a tuple, which the log refuses:
                T1: int = store.begin_transaction()
                T2: int = store.begin_transaction()
                T3: int = store.begin_transaction()
                store.update_object("x", 1, T1)
                store.update_object("y", (2, 2), T2)
                store.update_object("z", 3, T3)

                # the group commits T1 and T3 and aborts T2; then the process crashes:
                outcomes: dict[int, TransactionAbortedException | None] = (
                    store.commit_transactions([T1, T2, T3])
                )
                self.assertEqual(
                    [TA_id for TA_id, outcome in outcomes.items() if outcome is None],
                    [T1, T3],
                )
                self._crash(log)

                # the recovered store holds x and z with the timestamps of their commits, and no y:
                recovered: TransactionalKeyValueStore
                recovered, _ = self._recover(store_class, path)
                self.assertEqual(recovered.TA_id, 7)
                self.assertEqual(self._committed_versions(recovered, "x"), [(4, 1)])
                self.assertEqual(self._committed_versions(recovered, "z"), [(6, 3)])
                self.assertEqual(self._read_all(recovered), {"x": 1, "z": 3})

    def test_validation_after_recovery_detects_a_conflict_with_a_new_commit(
        self,
    ) -> None:
        """After recovery, a transaction that read x is aborted if a newer transaction changed x and committed after
        it began: under serializable (with either validation method) at its commit, under snapshot isolation at
        once when it writes x.

        T1                  Ta                  Tb
        begin (1)
        insert x, y
        commit (2)
        crash
        recovery
                            begin (3)
                            read all
                                                begin (4)
                                                update x
                                                commit (5)
                            update x, y (snapshot isolation: aborted at the update of x)
                            commit -> aborted (serializable)
        """
        isolation_level: IsolationLevel
        use_brute_force_validation: bool
        for (
            isolation_level,
            use_brute_force_validation,
        ) in RecoveryTest.VALIDATION_SETTINGS:
            store_class: type[TransactionalKeyValueStore]
            for store_class in RecoveryTest.STORE_CLASSES:
                with self.subTest(
                    store_class=store_class.__name__,
                    isolation_level=isolation_level,
                    use_brute_force_validation=use_brute_force_validation,
                ):
                    settings: dict[str, Any] = {
                        "isolation_level": isolation_level,
                        "use_brute_force_validation": use_brute_force_validation,
                    }
                    path: str = self._create_log_path()
                    log: DurableQueue[dict[str, Any]] = self._open_log(path)
                    store: TransactionalKeyValueStore = store_class(log=log, **settings)

                    # T1 inserts x and y and commits; then the process crashes:
                    T1: int = store.begin_transaction()
                    store.update_object("x", 1, T1)
                    store.update_object("y", 1, T1)
                    store.commit_transaction(T1)
                    self._crash(log)

                    # after recovery, Ta reads x and y; Tb then updates x and commits:
                    recovered: TransactionalKeyValueStore
                    recovered, _ = self._recover(store_class, path, **settings)
                    Ta: int = recovered.begin_transaction()
                    self.assertEqual(dict(recovered.read_objects(Ta)), {"x": 1, "y": 1})
                    Tb: int = recovered.begin_transaction()
                    recovered.update_object("x", 2, Tb)
                    recovered.commit_transaction(Tb)

                    # Ta writes x and y: snapshot isolation aborts it at the write of x, serializable at its commit:
                    if isolation_level == "snapshot isolation":
                        with self.assertRaises(TransactionAbortedException):
                            recovered.update_object("x", 3, Ta)
                    else:
                        recovered.update_object("x", 3, Ta)
                        recovered.update_object("y", 3, Ta)
                        with self.assertRaises(TransactionAbortedException):
                            recovered.commit_transaction(Ta)

                    # Ta is gone; x has the value of Tb:
                    self.assertNotIn(Ta, recovered.TD)
                    self.assertEqual(self._read_all(recovered), {"x": 2, "y": 1})

    def test_replayed_versions_cause_no_conflict(self) -> None:
        """After recovery, the replayed versions are older than every new transaction: a transaction that reads and
        writes objects replayed from the log commits under serializable (with either validation method) and under
        snapshot isolation.

        T1                  T2                  Ta
        begin (1)
        insert x, y
        commit (2)
                            begin (3)
                            update x
                            commit (4)
        crash
        recovery
                                                begin (5)
                                                read all
                                                update x, y
                                                commit (6)
        """
        isolation_level: IsolationLevel
        use_brute_force_validation: bool
        for (
            isolation_level,
            use_brute_force_validation,
        ) in RecoveryTest.VALIDATION_SETTINGS:
            store_class: type[TransactionalKeyValueStore]
            for store_class in RecoveryTest.STORE_CLASSES:
                with self.subTest(
                    store_class=store_class.__name__,
                    isolation_level=isolation_level,
                    use_brute_force_validation=use_brute_force_validation,
                ):
                    settings: dict[str, Any] = {
                        "isolation_level": isolation_level,
                        "use_brute_force_validation": use_brute_force_validation,
                    }
                    path: str = self._create_log_path()
                    log: DurableQueue[dict[str, Any]] = self._open_log(path)
                    store: TransactionalKeyValueStore = store_class(log=log, **settings)

                    # T1 inserts x and y, T2 updates x; both commit, then the process crashes:
                    T1: int = store.begin_transaction()
                    store.update_object("x", 1, T1)
                    store.update_object("y", 1, T1)
                    store.commit_transaction(T1)
                    T2: int = store.begin_transaction()
                    store.update_object("x", 2, T2)
                    store.commit_transaction(T2)
                    self._crash(log)

                    # after recovery, Ta reads both objects, writes both and commits:
                    recovered: TransactionalKeyValueStore
                    recovered, _ = self._recover(store_class, path, **settings)
                    Ta: int = recovered.begin_transaction()
                    self.assertEqual(dict(recovered.read_objects(Ta)), {"x": 2, "y": 1})
                    recovered.update_object("x", 3, Ta)
                    recovered.update_object("y", 3, Ta)
                    recovered.commit_transaction(Ta)

                    # a new transaction sees the writes of Ta:
                    self.assertEqual(self._read_all(recovered), {"x": 3, "y": 3})

    def test_object_deleted_and_inserted_again_comes_back_with_the_new_value(
        self,
    ) -> None:
        """An object that one transaction deleted and a later one inserted again comes back after a crash with the
        value of the second insert; its committed versions are replayed in the order of their start timestamps:
        insert, delete marker, insert.

        T1                  T2                  T3
        begin (1)
        insert x
        commit (2)
                            begin (3)
                            delete x
                            commit (4)
                                                begin (5)
                                                insert x
                                                commit (6)
        crash
        recovery
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in RecoveryTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                path: str = self._create_log_path()
                log: DurableQueue[dict[str, Any]] = self._open_log(path)
                store: TransactionalKeyValueStore = store_class(log=log)

                # T1 inserts x, T2 deletes it, T3 inserts it again with a new value; all commit:
                T1: int = store.begin_transaction()
                store.update_object("x", "old", T1)
                store.commit_transaction(T1)
                T2: int = store.begin_transaction()
                store.delete_object("x", T2)
                store.commit_transaction(T2)
                T3: int = store.begin_transaction()
                store.update_object("x", "new", T3)
                store.commit_transaction(T3)
                self._crash(log)

                # the recovered store holds x with the value of T3:
                recovered: TransactionalKeyValueStore
                recovered, _ = self._recover(store_class, path)
                self.assertEqual(self._read_all(recovered), {"x": "new"})

                # the committed versions of x are insert, delete marker and insert, in the order of their start
                # timestamps:
                self.assertEqual(
                    self._committed_versions(recovered, "x"),
                    [(2, "old"), (4, "<deleted>"), (6, "new")],
                )

    def test_object_written_by_two_commits_comes_back_with_both_versions(
        self,
    ) -> None:
        """An object written by two committed transactions comes back after a crash with the newer value and with
        both committed versions, at the two commit timestamps. A reading transaction that began between the two
        commits and was still running at the crash plays no part after recovery.

        T1                  Tr                  T2
        begin (1)
        insert x
        commit (2)
                            begin (3)
                            read all
                                                begin (4)
                                                update x
                                                commit (5)
        crash
        recovery
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in RecoveryTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                path: str = self._create_log_path()
                log: DurableQueue[dict[str, Any]] = self._open_log(path)
                store: TransactionalKeyValueStore = store_class(log=log)

                # T1 inserts x and commits; Tr begins and reads x:
                T1: int = store.begin_transaction()
                store.update_object("x", 1, T1)
                store.commit_transaction(T1)
                Tr: int = store.begin_transaction()
                self.assertEqual(dict(store.read_objects(Tr)), {"x": 1})

                # T2 updates x and commits; Tr is still running at the crash:
                T2: int = store.begin_transaction()
                store.update_object("x", 2, T2)
                store.commit_transaction(T2)
                self._crash(log)

                # the recovered store holds x with the value of T2 and knows no transaction:
                recovered: TransactionalKeyValueStore
                recovered, _ = self._recover(store_class, path)
                self.assertEqual(recovered.TD, {})
                self.assertEqual(self._read_all(recovered), {"x": 2})

                # x has two committed versions, at the commit timestamps of T1 and T2:
                self.assertEqual(
                    self._committed_versions(recovered, "x"), [(2, 1), (5, 2)]
                )

    def test_store_on_an_empty_new_log_has_nothing_and_the_load_phase_is_open(
        self,
    ) -> None:
        """A store created on a new, empty log file holds no object, its counter is 1, and the load phase is open:
        a put loads an object, which the first transaction then sees.

        load phase
        put x
                            T1
                            begin (1)
                            read all
                            commit
        """
        store_class: type[TransactionalKeyValueStore]
        for store_class in RecoveryTest.STORE_CLASSES:
            with self.subTest(store_class=store_class.__name__):
                path: str = self._create_log_path()
                store: TransactionalKeyValueStore = store_class(
                    log=self._open_log(path)
                )

                # the store holds nothing and its counter is 1:
                self.assertEqual(len(store.key_value_store), 0)
                self.assertEqual(store.TA_id, 1)

                # the load phase is open: a put loads x, and the first transaction sees it:
                store.put("x", 1)
                self.assertEqual(self._read_all(store), {"x": 1})

    def test_indexed_store_creates_an_index_after_recovery(self) -> None:
        """The indexed store recovers the same objects as its base class and has no index afterwards; an index
        created after recovery indexes the replayed versions without error, and reads return the same objects as
        before. (Values in the log are JSON values without attributes, so the index itself stays empty.)

        T1                  T2
        begin (1)
        insert x, y
        commit (2)
                            begin (3)
                            update x
                            commit (4)
        crash
        recovery
        create index
        """
        path: str = self._create_log_path()
        log: DurableQueue[dict[str, Any]] = self._open_log(path)
        store: IndexedTransactionalKeyValueStore = IndexedTransactionalKeyValueStore(
            log=log
        )

        # T1 inserts x and y, T2 updates x; both commit, then the process crashes:
        T1: int = store.begin_transaction()
        store.update_object("x", {"owner": "Ada", "balance": 100}, T1)
        store.update_object("y", {"owner": "Bob", "balance": 50}, T1)
        store.commit_transaction(T1)
        T2: int = store.begin_transaction()
        store.update_object("x", {"owner": "Ada", "balance": 70}, T2)
        store.commit_transaction(T2)
        self._crash(log)

        # the recovered indexed store has no index and holds the committed objects:
        recovered: IndexedTransactionalKeyValueStore = (
            IndexedTransactionalKeyValueStore(log=self._open_log(path))
        )
        self.assertEqual(recovered.indexes_by_name, {})
        expected: dict[str, object] = {
            "x": {"owner": "Ada", "balance": 70},
            "y": {"owner": "Bob", "balance": 50},
        }
        self.assertEqual(self._read_all(recovered), expected)

        # an index created now is registered, and reads return the same objects; the JSON log carries no objects
        # with attributes, so the index stays empty, and this only checks that create_index works on replayed
        # versions:
        recovered.create_index("owner_index", "owner", "=")
        self.assertIn("owner_index", recovered.indexes_by_name)
        self.assertEqual(self._read_all(recovered), expected)


if __name__ == "__main__":
    unittest.main(argv=["ignored", "-v"], verbosity=2, exit=False)
