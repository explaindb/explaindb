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
"""Tests for transactional store isolation and anomalies (snapshot read, isolation levels, write skew)."""

import hashlib
import unittest
from typing import Literal

from system.query_processing.predicates import WHERE_Clause, TrueClause
from system.stores.VersionedKeyValueStore import HashableDict, VersionedKeyValueStore
from system.stores.MVCC import (
    Abort,
    Begin,
    TransactionAbortedException,
    TransactionalKeyValueStore,
)
from system.stores.IndexedMVCC import IndexedTransactionalKeyValueStore
from dataclasses import dataclass
from faker import Faker
from pydantic import BaseModel

from system.tests.abstract_unit_test import AbstractUnitTest

Faker.seed(42)

# how a transaction writes an object in the isolation level tests (see StoreTestAnomalies._write):
WriteKind = Literal["insert", "update", "delete"]


class StoreTestAnomalies(AbstractUnitTest):

    @staticmethod
    def _value(
        entry: VersionedKeyValueStore.VersionEntry | None,
    ) -> AbstractUnitTest.Stuff:
        """Returns the object of version <entry>, which the test expects to be an update entry holding a Stuff
        object (the asserts let the type checker see the classes).

        @param entry: a committed or work-in-progress version of an object
        @return: the Stuff object of the version
        """
        assert isinstance(
            entry, VersionedKeyValueStore.UpdateEntry
        ), f"expected an update entry, got {entry!r}"
        assert isinstance(
            entry.value, AbstractUnitTest.Stuff
        ), f"expected a Stuff object, got {entry.value!r}"
        return entry.value

    @staticmethod
    def _wip(
        store: TransactionalKeyValueStore, object_id: str
    ) -> VersionedKeyValueStore.VersionEntry:
        """Returns the work-in-progress version of object <object_id> in <store>, which the test expects to exist
        (the assert lets the type checker see that it is not None).

        @param store: the store holding the object
        @param object_id: the object id of the object
        @return: the work-in-progress version of the object
        """
        wip: VersionedKeyValueStore.VersionEntry | None = store.key_value_store[
            object_id
        ].wip
        assert wip is not None, f"object {object_id} has no work-in-progress version"
        return wip

    def test_update_multiple_objects_in_TA(self):
        """A TA that updates the same objects several times holds one wip entry per object and each object once in
        its write set; its commit adds one committed version per object.

        The store is bulk-loaded with 100 random objects "0" to "99". The TA updates five of them in three rounds,
        each time to its committed version with b increased by 4242:

        TA
        begin
        update "42", "11", "0", "7", "99"     (round 1)
        update "42", "11", "0", "7", "99"     (round 2)
        update "42", "11", "0", "7", "99"     (round 3)
        commit

        After the commit, each object has two committed versions and no wip entry.
        """
        tkvs = TransactionalKeyValueStore()
        tkvs.bulkload(iter(self._create_fake_data()))
        TA_id = tkvs.begin_transaction()

        # modify object <object_id> multiple times:
        # allows us to test if the write set is correctly updated
        object_ids_to_test = ["42", "11", "0", "7", "99"]

        for i in range(3):

            for idx, object_id in enumerate(object_ids_to_test):
                # bypass the store to read an object (we will test reading separately):
                _object: object = self._value(
                    tkvs.key_value_store[object_id].committed[0]
                )

                # modify the object, i.e. create a new instance as we use frozen data classes:
                _object = StoreTestAnomalies.Stuff(a=_object.a, b=_object.b + 4242)

                tkvs.update_object(object_id, _object, TA_id)
                self.assertEqual(len(tkvs.TD[TA_id].read_clauses), 0)
                # now, there must be a wip-entry by this TA:
                self.assertEqual(self._wip(tkvs, object_id).start_validity, TA_id)
                self.assertTrue(
                    isinstance(
                        tkvs.key_value_store[object_id].wip,
                        VersionedKeyValueStore.UpdateEntry,
                    )
                )

                # instances must be different, i.e. we created a copy:
                self.assertNotEqual(
                    id(_object), id(self._value(tkvs.key_value_store[object_id].wip))
                )
                self.assertEqual(
                    len(tkvs.TD[TA_id].write_set),
                    len(object_ids_to_test) if i > 0 else idx + 1,
                )
                self.assertIn(object_id, tkvs.TD[TA_id].write_set)

        # commit the transaction:
        tkvs.commit_transaction(TA_id)

        # now we have two committed versions for each object:
        for object_id in object_ids_to_test:
            self.assertEqual(len(tkvs.key_value_store[object_id].committed), 2)

            # and no wip entry:
            self.assertIsNone(tkvs.key_value_store[object_id].wip)

        # write set is still there:
        self.assertEqual(len(tkvs.TD[TA_id].write_set), len(object_ids_to_test))

    def test_snapshot_read_sees_own_wip_version(self):
        """A TA that updated an object keeps reading its own work-in-progress version, even after a newer committed
        version appears; the test adds that version directly to the store, as if another TA had committed it.

        TA 1                                another TA (simulated)
        begin
        read a==4243 -> sees "4242"=(4243, 0)
        update "4242" to (4243, 4243)
                                            committed version "4242"=(45, 45)
        read a==4243 -> sees "4242"=(4243, 4243)
        """

        # the test puts versions into the store by hand, with timestamps the counter never handed out, so the store
        # is not checked at the end of the test (see AbstractUnitTest):
        self.check_stores_at_end = False

        tkvs = TransactionalKeyValueStore()
        tkvs.bulkload(iter(self._create_fake_data()))

        object_id: str = "4242"

        # create an object whose id is not in the store yet (put fails for an existing id):
        tkvs.put(object_id, StoreTestAnomalies.Stuff(4243, 0))

        TA_ID = tkvs.begin_transaction()
        where = WHERE_Clause("a", "==", 4243)
        result_initial: list[tuple[str, object]] = list(
            tkvs.read_objects(TA_ID, where=where)
        )
        self.assertEqual(len(result_initial), 1)

        item: tuple[str, object] = result_initial[0]

        self.assertEqual(object_id, item[0])
        # the object is a Stuff object (the plain assert lets the type checker see the class):
        self.assertIsInstance(item[1], StoreTestAnomalies.Stuff)
        assert isinstance(item[1], StoreTestAnomalies.Stuff)
        self.assertEqual(4243, item[1].a)
        self.assertEqual(0, item[1].b)

        new_version = StoreTestAnomalies.Stuff(4243, 4243)
        tkvs.update_object("4242", new_version, TA_ID)

        # committed version is untouched:
        self.assertEqual(self._value(tkvs.key_value_store["4242"].committed[0]).b, 0)

        # and nothing was added to the commit list:
        self.assertEqual(len(tkvs.key_value_store["4242"].committed), 1)

        # we have a wip entry now:
        self.assertEqual(self._value(tkvs.key_value_store["4242"].wip).b, 4243)

        # bypass store semantics and add a new committed version
        # simulating an update by another concurrent transaction with a greater TA_ID than <TA_ID>:
        tkvs.key_value_store["4242"].committed.append(
            VersionedKeyValueStore.UpdateEntry(
                start_validity=TA_ID + 1, value=StoreTestAnomalies.Stuff(45, 45)
            )
        )
        self.assertEqual(len(tkvs.key_value_store["4242"].committed), 2)

        # read the same object again:
        result_reread: list[tuple[str, object]] = list(
            tkvs.read_objects(TA_ID, where=where)
        )
        self.assertEqual(len(result_reread), 1)

        item: tuple[str, object] = result_reread[0]
        # the snapshot read still returns the transaction's own wip version, not the newer committed one:
        self.assertEqual(new_version, item[1])

    def test_snapshot_read_returns_correct_version(self):
        """A snapshot read returns the newest committed version that began before the reader; a committed list out of
        order raises an error."""

        # the test puts versions into the store by hand, with timestamps the counter never handed out, so the store
        # is not checked at the end of the test (see AbstractUnitTest):
        self.check_stores_at_end = False

        tkvs = TransactionalKeyValueStore()

        object_id: str = "4242"

        # build a committed list and force it into the store:
        tkvs.key_value_store[object_id] = VersionedKeyValueStore.KVStoreEntry(
            committed=[
                VersionedKeyValueStore.UpdateEntry(
                    start_validity=0, value=StoreTestAnomalies.Stuff(45, 45)
                ),
                VersionedKeyValueStore.UpdateEntry(
                    start_validity=5, value=StoreTestAnomalies.Stuff(47, 45)
                ),
                VersionedKeyValueStore.UpdateEntry(
                    start_validity=8, value=StoreTestAnomalies.Stuff(49, 45)
                ),
            ]
        )

        # read different versions of the object:
        ret = tkvs._get_visible_object_version(object_id, 1)
        self.assertEqual(ret, StoreTestAnomalies.Stuff(45, 45))
        ret = tkvs._get_visible_object_version(object_id, 6)
        self.assertEqual(ret, StoreTestAnomalies.Stuff(47, 45))
        ret = tkvs._get_visible_object_version(object_id, 9)
        self.assertEqual(ret, StoreTestAnomalies.Stuff(49, 45))

        # intentionally destroy commit order in the committed list:
        tkvs.key_value_store[object_id].committed.append(
            VersionedKeyValueStore.UpdateEntry(
                start_validity=4, value=StoreTestAnomalies.Stuff(50, 45)
            )
        )

        # assert of the store must fail now:
        with self.assertRaisesRegex(RuntimeError, "not ordered"):
            tkvs._get_visible_object_version(object_id, 6)

    def test_snapshot_read_after_delete_and_reinsert(self):
        """A snapshot read of an object that was updated at 0, deleted at 5 and re-inserted at 8 returns the version
        written at 0 up to and including timestamp 5, None from 6 up to and including 8, and the re-inserted value
        after 8; a version is visible only to timestamps strictly greater than its start.
        """

        # the test puts versions into the store by hand, with timestamps the counter never handed out, so the store
        # is not checked at the end of the test (see AbstractUnitTest):
        self.check_stores_at_end = False

        tkvs = TransactionalKeyValueStore()

        object_id: str = "4242"

        # build a committed list with a delete marker between two updates and force it into the store:
        tkvs.key_value_store[object_id] = VersionedKeyValueStore.KVStoreEntry(
            committed=[
                VersionedKeyValueStore.UpdateEntry(
                    start_validity=0, value=StoreTestAnomalies.Stuff(45, 45)
                ),
                VersionedKeyValueStore.DeleteEntry(start_validity=5),
                VersionedKeyValueStore.UpdateEntry(
                    start_validity=8, value=StoreTestAnomalies.Stuff(49, 45)
                ),
            ]
        )

        # before and at the delete, the first version is visible:
        ret = tkvs._get_visible_object_version(object_id, 1)
        self.assertEqual(ret, StoreTestAnomalies.Stuff(45, 45))
        ret = tkvs._get_visible_object_version(object_id, 5)
        self.assertEqual(ret, StoreTestAnomalies.Stuff(45, 45))

        # after the delete and at the re-insert, the delete marker hides the first version:
        ret = tkvs._get_visible_object_version(object_id, 6)
        self.assertIsNone(ret)
        ret = tkvs._get_visible_object_version(object_id, 8)
        self.assertIsNone(ret)

        # after the re-insert, the re-inserted version is visible:
        ret = tkvs._get_visible_object_version(object_id, 9)
        self.assertEqual(ret, StoreTestAnomalies.Stuff(49, 45))

    def test_read_write_conflict(self):
        """A TA keeps seeing its snapshot while another TA updates and commits the object it read; when the first TA
        then writes and tries to commit, validation aborts it. A TA that begins after that commit sees the new
        version.

        TA 1                                TA 2                                TA 3
        begin
                                            begin
        read a==7 -> sees "4242"=(7, 0)
                                            update "4242" to (7, 8)
        read a==7 -> sees "4242"=(7, 0)
                                            commit
        read a==7 -> sees "4242"=(7, 0)
        update "4242" to (7, 4534)
        commit -> aborted
                                                                                begin
                                                                                read a==7 -> sees "4242"=(7, 8)
        """

        tkvs = TransactionalKeyValueStore()

        object_id: str = "4242"

        # create a data item in the store:
        tkvs.put(object_id, StoreTestAnomalies.Stuff(7, 0))

        # start two transactions:
        TA_ID_1 = tkvs.begin_transaction()
        TA_ID_2 = tkvs.begin_transaction()

        # TA 1 reads an object from the store:
        where = WHERE_Clause("a", "==", 7)
        result_initial: list[tuple[str, object]] = list(
            tkvs.read_objects(TA_ID_1, where=where)
        )
        self.assertEqual(len(result_initial), 1)

        item: tuple[str, object] = result_initial[0]
        self.assertEqual(item[0], object_id)
        # the object is a Stuff object (the plain assert lets the type checker see the class):
        self.assertIsInstance(item[1], StoreTestAnomalies.Stuff)
        assert isinstance(item[1], StoreTestAnomalies.Stuff)
        self.assertEqual(7, item[1].a)

        # TA 2 creates a new version of the object and performs an update:
        new_version = StoreTestAnomalies.Stuff(7, 8)
        tkvs.update_object(object_id, new_version, TA_ID_2)

        # committed version in the store is untouched:
        self.assertEqual(self._value(tkvs.key_value_store[object_id].committed[0]).b, 0)

        # and nothing was added to the commit list:
        self.assertEqual(len(tkvs.key_value_store[object_id].committed), 1)

        # we have a wip entry now:
        self.assertEqual(self._value(tkvs.key_value_store[object_id].wip).b, 8)

        # and it is from TA_ID_2:
        self.assertEqual(self._wip(tkvs, object_id).start_validity, TA_ID_2)

        # TA_ID_1 must not see the new (wip)-value from TA 2, TA 1 still sees the old object:
        result_reread = list(tkvs.read_objects(TA_ID_1, where=where))
        self.assertEqual(result_initial, result_reread)

        # now, commit transaction TA_ID_2:
        tkvs.commit_transaction(TA_ID_2)

        # the wip entry is gone:
        self.assertIsNone(tkvs.key_value_store[object_id].wip)

        # we have a new committed version:
        self.assertEqual(len(tkvs.key_value_store[object_id].committed), 2)

        # TA_ID_1 must not see the new value even though TA_ID_2 has already committed,
        # TA_ID_1 still sees the old object in its snapshot read -> repeatable reads
        result_reread = list(tkvs.read_objects(TA_ID_1, where=where))
        self.assertEqual(result_initial, result_reread)

        # now, let's try to commit transaction TA_ID_1:
        # this must fail: because TA_ID_1 has read an object that has been modified and committed by another transaction
        # (TA 2) after TA_ID_1 started.
        # Note: TA 1 has to update something, otherwise it would be a read-only transaction and hence always pass
        # validation:
        tkvs.update_object(object_id, StoreTestAnomalies.Stuff(7, 4534), TA_ID_1)

        with self.assertRaises(TransactionAbortedException):
            tkvs.commit_transaction(TA_ID_1)

        # start a new transaction TA 3:
        TA_ID_3 = tkvs.begin_transaction()

        # TA_ID_3 must see the new value just committed by TA_ID_2:
        result_reread_TA_3: list[tuple[str, object]] = list(
            tkvs.read_objects(TA_ID_3, where=where)
        )
        self.assertEqual(result_reread_TA_3, [(object_id, new_version)])

    def test_write_skew_anomaly(self):
        """Two TAs that read the same two objects and each update a different one cannot both commit (write skew):
        the second commit fails validation. Checked for both validation methods.

        TA 1                                TA 2
        begin
                                            begin
        read a==1 -> sees X=(1, 0)
        read a==2 -> sees Y=(2, 0)
                                            read a==1 -> sees X=(1, 0)
                                            read a==2 -> sees Y=(2, 0)
        update X to (1, 100)
                                            update Y to (2, 200)
        commit -> succeeds
                                            commit -> aborted
        """

        for use_brute_force_validation in [
            True,
            False,
        ]:  # test both validation algorithms

            tkvs = TransactionalKeyValueStore(
                use_brute_force_validation=use_brute_force_validation
            )

            # create two data items X and Y:
            tkvs.put("X", StoreTestAnomalies.Stuff(1, 0))
            tkvs.put("Y", StoreTestAnomalies.Stuff(2, 0))

            # start two transactions:
            TA_ID_1: int = tkvs.begin_transaction()
            TA_ID_2: int = tkvs.begin_transaction()
            self.assertNotEqual(TA_ID_1, TA_ID_2)

            where_A = WHERE_Clause("a", "==", 1)
            where_B = WHERE_Clause("a", "==", 2)

            # TA_1 reads both objects X and Y from the store:
            result_X_TA_1: list[tuple[str, object]] = list(
                tkvs.read_objects(TA_ID_1, where=where_A)
            )
            result_Y_TA_1: list[tuple[str, object]] = list(
                tkvs.read_objects(TA_ID_1, where=where_B)
            )
            self.assertEqual(len(result_X_TA_1), 1)
            self.assertEqual(len(result_Y_TA_1), 1)

            # TA_2 reads the same objects X and Y from the store:
            result_X_TA_2: list[tuple[str, object]] = list(
                tkvs.read_objects(TA_ID_2, where=where_A)
            )
            result_Y_TA_2: list[tuple[str, object]] = list(
                tkvs.read_objects(TA_ID_2, where=where_B)
            )
            self.assertEqual(len(result_X_TA_2), 1)
            self.assertEqual(len(result_Y_TA_2), 1)

            new_X_Version_TA_1 = StoreTestAnomalies.Stuff(1, 100)

            # TA_1 updates object X:
            tkvs.update_object("X", new_X_Version_TA_1, TA_ID_1)

            # TA_2 updates object Y:
            new_Y_Version_TA_2 = StoreTestAnomalies.Stuff(2, 200)
            tkvs.update_object("Y", new_Y_Version_TA_2, TA_ID_2)

            # now, commit transaction TA_1:
            tkvs.commit_transaction(TA_ID_1)

            # now, commit transaction TA_2:
            # this must fail: because TA_ID_2 has read an object that has been modified and committed by
            # another transaction, i.e. TA_ID_1
            with self.assertRaises(TransactionAbortedException):
                tkvs.commit_transaction(TA_ID_2)

    def test_delete_semantics(self):
        """A committed delete hides the object from TAs that begin later, and a committed TA can no longer read or
        write.

        TA 1                                TA 2
        begin
        read a==4243 -> sees "4042"=(4243, 0)
        delete "4042"
        commit
        read a==4243 -> fails
        delete "4042" -> fails
        update "4042" to (4243, 0) -> fails
                                            begin
                                            read a==4243 -> sees nothing

        Each call of TA 1 after its commit raises a RuntimeError.
        """

        tkvs: TransactionalKeyValueStore = TransactionalKeyValueStore()

        # create an object in the store:
        object_id = "4042"

        tkvs.put(object_id, StoreTestAnomalies.Stuff(4243, 0))

        # begin a transaction:
        TA_ID = tkvs.begin_transaction()

        # read the object:
        where = WHERE_Clause("a", "==", 4243)
        result_initial: list[tuple[str, object]] = list(
            tkvs.read_objects(TA_ID, where=where)
        )
        self.assertEqual(result_initial[0][0], object_id)
        item: tuple[str, object] = result_initial[0]

        self.assertEqual(len(result_initial), 1)
        # the object is a Stuff object (the plain assert lets the type checker see the class):
        self.assertIsInstance(item[1], StoreTestAnomalies.Stuff)
        assert isinstance(item[1], StoreTestAnomalies.Stuff)
        self.assertEqual(4243, item[1].a)
        self.assertEqual(0, item[1].b)

        # delete the object:
        tkvs.delete_object(object_id, TA_ID)

        # the committed version is untouched:
        self.assertEqual(self._value(tkvs.key_value_store[object_id].committed[0]).b, 0)

        # and nothing was added to the commit list:
        self.assertEqual(len(tkvs.key_value_store[object_id].committed), 1)

        # we have a delete marker now:
        self.assertTrue(
            isinstance(
                tkvs.key_value_store[object_id].wip, VersionedKeyValueStore.DeleteEntry
            )
        )

        # and it is from TA_ID:
        self.assertEqual(self._wip(tkvs, object_id).start_validity, TA_ID)

        # commit the transaction:
        tkvs.commit_transaction(TA_ID)

        # now we have two committed versions for each object:
        self.assertEqual(len(tkvs.key_value_store[object_id].committed), 2)

        # and no wip entry:
        self.assertIsNone(tkvs.key_value_store[object_id].wip)

        # read the same object again:
        # this must fail as we already committed transaction <TA_ID> and are not allowed to perform further reads:
        with self.assertRaises(Exception):
            list(tkvs.read_objects(TA_ID, where=where))

        # same for deletes:
        with self.assertRaises(Exception):
            tkvs.delete_object(object_id, TA_ID)

        # same for updates:
        with self.assertRaises(Exception):
            tkvs.update_object(object_id, StoreTestAnomalies.Stuff(4243, 0), TA_ID)

        # start a new transaction:
        TA_ID_2 = tkvs.begin_transaction()

        # read the same object again from TA_ID_2:
        result_reread_TA_2 = list(tkvs.read_objects(TA_ID_2, where=where))

        # must not see the object anymore:
        self.assertEqual(len(result_reread_TA_2), 0)

    def test_write_write_conflict(self):
        """A TA that updates an object for which another running TA holds a work-in-progress version is aborted:
        there is only one writer per object at a time.

        TA 1                                TA 2
        begin
                                            begin
        update "4242" to (1, 1)
                                            update "4242" to (1, 2) -> aborted
        """
        tkvs = TransactionalKeyValueStore()
        object_id = "4242"
        tkvs.put(object_id, StoreTestAnomalies.Stuff(1, 0))

        TA_ID_1 = tkvs.begin_transaction()
        TA_ID_2 = tkvs.begin_transaction()

        tkvs.update_object(object_id, StoreTestAnomalies.Stuff(1, 1), TA_ID_1)

        # TA 2 tries to update the same object, this must fail as there is a write-write conflict:
        # there can only be one writer at a time
        with self.assertRaises(TransactionAbortedException):
            tkvs.update_object(object_id, StoreTestAnomalies.Stuff(1, 2), TA_ID_2)

    def test_write_write_conflict_on_delete(self):
        """A transaction that deletes an object on which another transaction holds a wip entry is aborted.

        TA 1                                TA 2
        begin
                                            begin
        update or delete "4242"
                                            delete "4242" -> aborted
        commit -> succeeds

        TA 2 is removed from the transaction dictionary and its journal holds only Begin and Abort; TA 1's wip entry
        is untouched. Checked for a first writer that updates and one that deletes.
        """
        for first_write in ["update", "delete"]:
            with self.subTest(first_write=first_write):
                tkvs: TransactionalKeyValueStore = TransactionalKeyValueStore(
                    record_journal=True
                )
                object_id: str = "4242"
                tkvs.put(object_id, StoreTestAnomalies.Stuff(1, 0))

                TA_ID_1: int = tkvs.begin_transaction()
                TA_ID_2: int = tkvs.begin_transaction()

                # TA 1 becomes the single writer of the object:
                if first_write == "update":
                    tkvs.update_object(
                        object_id, StoreTestAnomalies.Stuff(1, 1), TA_ID_1
                    )
                else:
                    tkvs.delete_object(object_id, TA_ID_1)

                # TA 2 tries to delete the same object: write-write conflict, TA 2 must be aborted:
                with self.assertRaises(TransactionAbortedException):
                    tkvs.delete_object(object_id, TA_ID_2)

                # TA 2 is gone from the transaction dictionary:
                self.assertNotIn(TA_ID_2, tkvs.TD)

                # TA 1's wip entry is unchanged (the plain assert lets the type checker see that it exists):
                entry: VersionedKeyValueStore.KVStoreEntry = tkvs.key_value_store[
                    object_id
                ]
                wip: VersionedKeyValueStore.VersionEntry | None = entry.wip
                self.assertIsNotNone(wip)
                assert wip is not None
                self.assertEqual(wip.start_validity, TA_ID_1)
                if first_write == "update":
                    self.assertIsInstance(wip, VersionedKeyValueStore.UpdateEntry)
                    self.assertEqual(self._value(wip), StoreTestAnomalies.Stuff(1, 1))
                else:
                    self.assertIsInstance(wip, VersionedKeyValueStore.DeleteEntry)

                # TA 2 wrote nothing to the journal except its begin and abort entries:
                self.assertEqual(
                    list(tkvs.journal.get(TA_ID_2)),
                    [Begin(TA_id=TA_ID_2), Abort(TA_id=TA_ID_2)],
                )

                # TA 1 can still commit:
                tkvs.commit_transaction(TA_ID_1)
                self.assertEqual(tkvs.committed_transactions_trace[-1], TA_ID_1)

    def test_double_update_from_same_transaction(self):
        """A TA that updates an object twice and then deletes it always reads its own latest change.

        TA 1
        begin
        update "4242" to (1, 1)
        read a==1 -> sees "4242"=(1, 1)
        update "4242" to (1, 2)
        read a==1 -> sees "4242"=(1, 2)
        delete "4242"
        read a==1 -> sees nothing

        Before TA 1 begins, the store holds "4242"=(1, 0).
        """
        tkvs = TransactionalKeyValueStore()
        object_id = "4242"
        tkvs.put(object_id, StoreTestAnomalies.Stuff(1, 0))

        TA_ID_1 = tkvs.begin_transaction()

        # where-clause to read the object:
        where_A: WHERE_Clause = WHERE_Clause("a", "==", 1)

        # first update:
        tkvs.update_object(object_id, StoreTestAnomalies.Stuff(1, 1), TA_ID_1)

        # now read:
        result: list[tuple[str, object]] = tkvs.read_objects(TA_ID_1, where_A)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0], (object_id, StoreTestAnomalies.Stuff(1, 1)))

        # second update:
        tkvs.update_object(object_id, StoreTestAnomalies.Stuff(1, 2), TA_ID_1)

        # now read again:
        result: list[tuple[str, object]] = tkvs.read_objects(TA_ID_1, where_A)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0], (object_id, StoreTestAnomalies.Stuff(1, 2)))

        # third update, i.e. delete the object:
        tkvs.delete_object(object_id, TA_ID_1)
        result: list[tuple[str, object]] = tkvs.read_objects(TA_ID_1, where_A)
        self.assertEqual(len(result), 0)

    def test_checksums_on_self_updates(self):
        """With validation method 1, a TA commits although its own update made an object it read no longer match the
        read: the checksum of a read is computed over the committed snapshot, without the TA's own changes.

        t1
        begin
        read a==1 -> sees "1"=(1, 1)
        update "1" to (2, 2)
        read a==1 -> sees nothing
        commit -> succeeds
        """

        @dataclass(frozen=True)
        class T:
            a: int
            b: int

        tkvs = TransactionalKeyValueStore(use_brute_force_validation=True)

        tkvs.put("1", T(1, 1))

        t1 = tkvs.begin_transaction()

        # read the object:
        ret1: list[tuple[str, object]] = tkvs.read_objects(
            t1, WHERE_Clause("a", "==", 1)
        )
        self.assertEqual(len(ret1), 1)

        # modify the object such that it does not match the read clause anymore:
        tkvs.update_object("1", T(2, 2), t1)

        # issue the read again:
        ret2: list[tuple[str, object]] = tkvs.read_objects(
            t1, WHERE_Clause("a", "==", 1)
        )
        self.assertEqual(len(ret2), 0)

        # following line fails if checksums are not correctly updated,
        # i.e. if checksums also consider own changes
        tkvs.commit_transaction(t1)
        self.assertEqual(tkvs.committed_transactions_trace[-1], t1)

    def test_read_all(self):
        """A TA that reads all objects with a TrueClause and then writes fails validation if another TA committed
        a change to one of them meanwhile, and commits if the other TA did not commit. Checked for both validation
        methods.

        t1                                  t2
        begin
                                            begin
                                            update "1" to (11, 11)
                                            commit (only if t2 commits)
        read all -> sees "1" and "2"
        update "2" to (22, 22)
        commit -> aborted if t2 committed, else succeeds
        """

        @dataclass(frozen=True)
        class T:
            a: int
            b: int

        for use_brute_force_validation in [True, False]:
            for t2_commits in [True, False]:
                tkvs: TransactionalKeyValueStore = TransactionalKeyValueStore(
                    use_brute_force_validation=use_brute_force_validation
                )

                tkvs.put("1", T(1, 1))
                tkvs.put("2", T(2, 2))

                t1 = tkvs.begin_transaction()
                t2 = tkvs.begin_transaction()

                # t2 modifies something after t1 started...
                tkvs.update_object("1", T(11, 11), t2)

                # ... and commits:
                if t2_commits:
                    tkvs.commit_transaction(t2)

                # t1 reads everything from its snapshot with a TrueClause:
                ret1: list[tuple[str, object]] = tkvs.read_objects(t1, TrueClause())
                self.assertEqual(len(ret1), 2)

                # t1 modifies something (possibly influenced by the previous read)
                tkvs.update_object("2", T(22, 22), t1)

                # t1 commits; it fails validation if t2 committed its change:
                if t2_commits:
                    with self.assertRaises(TransactionAbortedException):
                        tkvs.commit_transaction(t1)
                else:
                    tkvs.commit_transaction(t1)

    def test_read_skips_object_inserted_and_committed_after_snapshot(self):
        """A reader does not see an object that a TA inserted and committed after the reader began.

        t_i                                 t_j
        begin
                                            begin
                                            insert C
                                            commit
        read all -> sees only A
        """
        tkvs: TransactionalKeyValueStore = TransactionalKeyValueStore()
        tkvs.put("A", StoreTestAnomalies.Stuff(1, 0))

        t_i: int = tkvs.begin_transaction()
        t_j: int = tkvs.begin_transaction()

        # t_j inserts a brand-new object and commits:
        tkvs.update_object("C", StoreTestAnomalies.Stuff(42, 0), t_j)
        tkvs.commit_transaction(t_j)

        # C did not exist in t_i's snapshot:
        result: list[tuple[str, object]] = tkvs.read_objects(t_i, TrueClause())
        self.assertEqual(result, [("A", StoreTestAnomalies.Stuff(1, 0))])

    def test_read_skips_object_inserted_by_uncommitted_concurrent_TA(self):
        """A reader does not see an object that another, still running TA has inserted.

        t_i                                 t_j
        begin
                                            begin
                                            insert C
        read all -> sees only A
        """
        tkvs: TransactionalKeyValueStore = TransactionalKeyValueStore()
        tkvs.put("A", StoreTestAnomalies.Stuff(1, 0))

        t_i: int = tkvs.begin_transaction()
        t_j: int = tkvs.begin_transaction()

        # t_j inserts a brand-new object, but does not commit:
        tkvs.update_object("C", StoreTestAnomalies.Stuff(42, 0), t_j)

        result: list[tuple[str, object]] = tkvs.read_objects(t_i, TrueClause())
        self.assertEqual(result, [("A", StoreTestAnomalies.Stuff(1, 0))])

    def test_read_own_insert(self):
        """A TA sees the object it inserted itself, next to the pre-existing objects.

        t
        begin
        insert C=(2, 0)
        read all -> sees A=(1, 0) and C=(2, 0)
        """
        tkvs: TransactionalKeyValueStore = TransactionalKeyValueStore()
        tkvs.put("A", StoreTestAnomalies.Stuff(1, 0))

        t: int = tkvs.begin_transaction()
        tkvs.update_object("C", StoreTestAnomalies.Stuff(2, 0), t)

        result: list[tuple[str, object]] = tkvs.read_objects(t, TrueClause())
        self.assertEqual(
            sorted(result, key=lambda item: item[0]),
            [
                ("A", StoreTestAnomalies.Stuff(1, 0)),
                ("C", StoreTestAnomalies.Stuff(2, 0)),
            ],
        )

    def test_aborted_insert_is_invisible_and_key_can_be_reinserted(self):
        """An aborted insert leaves no visible object behind, and the key can be inserted again later.

        t                       t2                      t3                      t4
        begin
        insert C=(2, 0)
        abort
                                begin
                                read all -> sees only A=(1, 0)
                                                        begin
                                                        insert C=(3, 0)
                                                        commit
                                                                                begin
                                                                                read all -> sees A=(1, 0) and C=(3, 0)
        """
        tkvs: TransactionalKeyValueStore = TransactionalKeyValueStore()
        tkvs.put("A", StoreTestAnomalies.Stuff(1, 0))

        # insert C and abort:
        t: int = tkvs.begin_transaction()
        tkvs.update_object("C", StoreTestAnomalies.Stuff(2, 0), t)
        tkvs.abort_transaction(t)

        # the aborted insert must not be visible:
        t2: int = tkvs.begin_transaction()
        result_t2: list[tuple[str, object]] = tkvs.read_objects(t2, TrueClause())
        self.assertEqual(result_t2, [("A", StoreTestAnomalies.Stuff(1, 0))])

        # re-insert C and commit:
        t3: int = tkvs.begin_transaction()
        tkvs.update_object("C", StoreTestAnomalies.Stuff(3, 0), t3)
        tkvs.commit_transaction(t3)

        # a later TA sees the re-inserted value:
        t4: int = tkvs.begin_transaction()
        result_t4: list[tuple[str, object]] = tkvs.read_objects(t4, TrueClause())
        self.assertEqual(
            sorted(result_t4, key=lambda item: item[0]),
            [
                ("A", StoreTestAnomalies.Stuff(1, 0)),
                ("C", StoreTestAnomalies.Stuff(3, 0)),
            ],
        )

    def test_get_visible_object_version_returns_None_if_object_not_in_snapshot(self):
        """_get_visible_object_version returns None for an object that does not exist in the reader's snapshot.

        This covers an object whose only committed version starts at or after the reader's timestamp, and an object
        with an empty committed list.
        """

        # the test puts versions into the store by hand, with timestamps the counter never handed out, so the store
        # is not checked at the end of the test (see AbstractUnitTest):
        self.check_stores_at_end = False

        tkvs: TransactionalKeyValueStore = TransactionalKeyValueStore()

        # (a) the only committed version became valid at timestamp 5:
        tkvs.key_value_store["late"] = VersionedKeyValueStore.KVStoreEntry(
            committed=[
                VersionedKeyValueStore.UpdateEntry(
                    start_validity=5, value=StoreTestAnomalies.Stuff(1, 0)
                )
            ]
        )
        # an older reader and a reader with the same timestamp (boundary) must not see it:
        self.assertIsNone(tkvs._get_visible_object_version("late", 3))
        self.assertIsNone(tkvs._get_visible_object_version("late", 5))

        # (b) no committed version at all:
        tkvs.key_value_store["empty"] = VersionedKeyValueStore.KVStoreEntry(
            committed=[]
        )
        self.assertIsNone(tkvs._get_visible_object_version("empty", 3))

    def test_validation_detects_lost_update_on_read_object(self):
        """A TA that read an object and then overwrites it aborts if another TA committed a change to it meanwhile.

        t_i                                 t_j
        begin
                                            begin
        read a==42 -> sees A=(42, 0)
                                            update A to (7, 0)
                                            commit
        update A to (5, 0)
        commit -> aborted

        Validation compares against the version t_i read, (42, 0), not t_i's own work-in-progress version. Checked for
        both validation methods.
        """
        for use_brute_force_validation in [True, False]:
            with self.subTest(use_brute_force_validation=use_brute_force_validation):
                tkvs: TransactionalKeyValueStore = TransactionalKeyValueStore(
                    use_brute_force_validation=use_brute_force_validation
                )
                tkvs.put("A", StoreTestAnomalies.Stuff(42, 0))

                t_i: int = tkvs.begin_transaction()
                t_j: int = tkvs.begin_transaction()

                # t_i reads A:
                result: list[tuple[str, object]] = tkvs.read_objects(
                    t_i, WHERE_Clause("a", "==", 42)
                )
                self.assertEqual(result, [("A", StoreTestAnomalies.Stuff(42, 0))])

                # t_j changes A and commits:
                tkvs.update_object("A", StoreTestAnomalies.Stuff(7, 0), t_j)
                tkvs.commit_transaction(t_j)

                # t_i overwrites A based on its outdated read (allowed: no wip entry on A anymore):
                tkvs.update_object("A", StoreTestAnomalies.Stuff(5, 0), t_i)

                with self.assertRaises(TransactionAbortedException):
                    tkvs.commit_transaction(t_i)

    def test_validation_detects_phantom_insert(self):
        """A TA aborts if another TA committed an insert that matches one of its earlier reads.

        t_i                                 t_j
        begin
                                            begin
        read a==42 -> sees nothing
                                            insert C=(42, 0)
                                            commit
        update A
        commit -> aborted

        C did not exist in t_i's snapshot but matches now. Checked for both validation methods.
        """
        for use_brute_force_validation in [True, False]:
            with self.subTest(use_brute_force_validation=use_brute_force_validation):
                tkvs: TransactionalKeyValueStore = TransactionalKeyValueStore(
                    use_brute_force_validation=use_brute_force_validation
                )
                tkvs.put("A", StoreTestAnomalies.Stuff(1, 0))

                t_i: int = tkvs.begin_transaction()
                t_j: int = tkvs.begin_transaction()

                # t_i reads and finds nothing:
                result: list[tuple[str, object]] = tkvs.read_objects(
                    t_i, WHERE_Clause("a", "==", 42)
                )
                self.assertEqual(result, [])

                # t_j inserts a matching object and commits (phantom for t_i):
                tkvs.update_object("C", StoreTestAnomalies.Stuff(42, 0), t_j)
                tkvs.commit_transaction(t_j)

                # t_i writes something, so it is not read-only and must be validated:
                tkvs.update_object("A", StoreTestAnomalies.Stuff(2, 0), t_i)

                with self.assertRaises(TransactionAbortedException):
                    tkvs.commit_transaction(t_i)

    def test_validation_detects_concurrent_delete_of_read_object(self):
        """A TA aborts if another TA committed the deletion of an object it had read.

        t_i                                 t_j
        begin
                                            begin
        read a==42 -> sees A
                                            delete A
                                            commit
        update B
        commit -> aborted

        A matched in t_i's snapshot. Checked for both validation methods.
        """
        for use_brute_force_validation in [True, False]:
            with self.subTest(use_brute_force_validation=use_brute_force_validation):
                tkvs: TransactionalKeyValueStore = TransactionalKeyValueStore(
                    use_brute_force_validation=use_brute_force_validation
                )
                tkvs.put("A", StoreTestAnomalies.Stuff(42, 0))
                tkvs.put("B", StoreTestAnomalies.Stuff(0, 0))

                t_i: int = tkvs.begin_transaction()
                t_j: int = tkvs.begin_transaction()

                # t_i reads A:
                result: list[tuple[str, object]] = tkvs.read_objects(
                    t_i, WHERE_Clause("a", "==", 42)
                )
                self.assertEqual(result, [("A", StoreTestAnomalies.Stuff(42, 0))])

                # t_j deletes A and commits:
                tkvs.delete_object("A", t_j)
                tkvs.commit_transaction(t_j)

                # t_i writes a different object, possibly based on what it read about A:
                tkvs.update_object("B", StoreTestAnomalies.Stuff(1, 0), t_i)

                with self.assertRaises(TransactionAbortedException):
                    tkvs.commit_transaction(t_i)

    def test_validation_detects_change_after_read_without_predicate(self):
        """A TA that read all objects (no WHERE clause) aborts if another TA committed a change to any of them.

        t_i                                 t_j
        begin
                                            begin
        read all -> sees A and B
                                            update A
                                            commit
        update B
        commit -> aborted

        A read without a WHERE clause selects every existing object. Checked for both validation methods.
        """
        for use_brute_force_validation in [True, False]:
            with self.subTest(use_brute_force_validation=use_brute_force_validation):
                tkvs: TransactionalKeyValueStore = TransactionalKeyValueStore(
                    use_brute_force_validation=use_brute_force_validation
                )
                tkvs.put("A", StoreTestAnomalies.Stuff(1, 0))
                tkvs.put("B", StoreTestAnomalies.Stuff(1, 0))

                t_i: int = tkvs.begin_transaction()
                t_j: int = tkvs.begin_transaction()

                # t_i reads everything, i.e. without a WHERE clause:
                result: list[tuple[str, object]] = tkvs.read_objects(t_i)
                self.assertEqual(
                    sorted(result, key=lambda item: item[0]),
                    [
                        ("A", StoreTestAnomalies.Stuff(1, 0)),
                        ("B", StoreTestAnomalies.Stuff(1, 0)),
                    ],
                )

                # t_j changes A and commits:
                tkvs.update_object("A", StoreTestAnomalies.Stuff(9, 0), t_j)
                tkvs.commit_transaction(t_j)

                # t_i writes B, possibly based on what it read about A:
                tkvs.update_object("B", StoreTestAnomalies.Stuff(5, 0), t_i)

                with self.assertRaises(TransactionAbortedException):
                    tkvs.commit_transaction(t_i)

    def test_validation_ignores_concurrent_write_outside_read_predicate(self):
        """A TA commits if the only concurrent change touched an object that never matched its reads.

        t_i                                 t_j
        begin
                                            begin
        read a==42 -> sees A
                                            update X from (1, 0) to (2, 0)
                                            commit
        update A
        commit -> succeeds

        X matches a==42 neither before nor after t_j's change. Checked for both validation methods.
        """
        for use_brute_force_validation in [True, False]:
            with self.subTest(use_brute_force_validation=use_brute_force_validation):
                tkvs: TransactionalKeyValueStore = TransactionalKeyValueStore(
                    use_brute_force_validation=use_brute_force_validation
                )
                tkvs.put("A", StoreTestAnomalies.Stuff(42, 0))
                tkvs.put("X", StoreTestAnomalies.Stuff(1, 0))

                t_i: int = tkvs.begin_transaction()
                t_j: int = tkvs.begin_transaction()

                # t_i reads A:
                result: list[tuple[str, object]] = tkvs.read_objects(
                    t_i, WHERE_Clause("a", "==", 42)
                )
                self.assertEqual(result, [("A", StoreTestAnomalies.Stuff(42, 0))])

                # t_j changes X, which never matches t_i's read, and commits:
                tkvs.update_object("X", StoreTestAnomalies.Stuff(2, 0), t_j)
                tkvs.commit_transaction(t_j)

                # t_i updates A and must commit:
                tkvs.update_object("A", StoreTestAnomalies.Stuff(43, 0), t_i)
                tkvs.commit_transaction(t_i)
                self.assertEqual(tkvs.committed_transactions_trace[-1], t_i)

    def test_validation_ignores_concurrent_write_that_leaves_read_object_unchanged(
        self,
    ) -> None:
        """A TA that read an object commits if another TA meanwhile committed a write that left its value unchanged.

        t_i                                 t_j
        begin
                                            begin
        read a==42 -> sees A=(42, 0)
                                            update A to (42, 0)
                                            commit
        update A to (5, 0)
        commit -> succeeds

        A is in the write set of t_j, so validation method 2 compares the version of A in t_i's snapshot with its
        newest committed version; both are (42, 0), so the read of t_i is still valid. The same schedule with a change
        of the value of A aborts, see test_validation_detects_lost_update_on_read_object. Checked for both validation
        methods.
        """
        for use_brute_force_validation in [True, False]:
            with self.subTest(use_brute_force_validation=use_brute_force_validation):
                tkvs: TransactionalKeyValueStore = TransactionalKeyValueStore(
                    use_brute_force_validation=use_brute_force_validation
                )
                tkvs.put("A", StoreTestAnomalies.Stuff(42, 0))

                t_i: int = tkvs.begin_transaction()
                t_j: int = tkvs.begin_transaction()

                # t_i reads A:
                result: list[tuple[str, object]] = tkvs.read_objects(
                    t_i, WHERE_Clause("a", "==", 42)
                )
                self.assertEqual(result, [("A", StoreTestAnomalies.Stuff(42, 0))])

                # t_j writes the value A already has and commits; this puts A in the write set of t_j:
                tkvs.update_object("A", StoreTestAnomalies.Stuff(42, 0), t_j)
                tkvs.commit_transaction(t_j)
                self.assertIn("A", tkvs.TD[t_j].write_set)

                # t_i overwrites A and must commit, as the version it read is still the newest committed one:
                tkvs.update_object("A", StoreTestAnomalies.Stuff(5, 0), t_i)
                tkvs.commit_transaction(t_i)
                self.assertEqual(tkvs.committed_transactions_trace[-1], t_i)

    def test_read_only_transaction_commits_despite_concurrent_change_of_read_object(
        self,
    ):
        """A read-only TA always commits, even if another TA committed a change to an object it read.

        t_i                                 t_j
        begin
                                            begin
        read a==42 -> sees A=(42, 0)
                                            update A to (7, 0)
                                            commit
        read a==42 -> still sees A=(42, 0)
        commit -> succeeds

        t_i writes nothing, so the validation passes without checking its reads. The same schedule
        with a write of t_i aborts, see test_validation_detects_lost_update_on_read_object. Checked for both
        validation methods.
        """
        for use_brute_force_validation in [True, False]:
            with self.subTest(use_brute_force_validation=use_brute_force_validation):
                tkvs: TransactionalKeyValueStore = TransactionalKeyValueStore(
                    use_brute_force_validation=use_brute_force_validation
                )
                tkvs.put("A", StoreTestAnomalies.Stuff(42, 0))

                t_i: int = tkvs.begin_transaction()
                t_j: int = tkvs.begin_transaction()

                # t_i reads A:
                result: list[tuple[str, object]] = tkvs.read_objects(
                    t_i, WHERE_Clause("a", "==", 42)
                )
                self.assertEqual(result, [("A", StoreTestAnomalies.Stuff(42, 0))])

                # t_j changes A, so that it no longer matches t_i's read, and commits:
                tkvs.update_object("A", StoreTestAnomalies.Stuff(7, 0), t_j)
                tkvs.commit_transaction(t_j)

                # snapshot read: t_i still sees the old version of A:
                result_reread: list[tuple[str, object]] = tkvs.read_objects(
                    t_i, WHERE_Clause("a", "==", 42)
                )
                self.assertEqual(result_reread, result)

                # t_i wrote nothing, so it must commit:
                tkvs.commit_transaction(t_i)
                self.assertEqual(tkvs.committed_transactions_trace[-1], t_i)

    def test_validation_detects_write_skew_on_objects_with_equal_hash(self):
        """A TA aborts if a concurrent TA changed an object it read, even if both versions have the same Python hash.

        t_i                                 t_j
        begin
                                            begin
        read a<0 -> sees A=(-1, 0)
                                            read a>=0 -> sees B=(0, 0)
                                            update A to (-2, 0)
                                            commit
        update B to (1, 0)
        commit -> aborted

        In CPython hash(-1) == hash(-2), so both versions of A have equal Python hashes; validation must still see the
        change. Checked for both store classes and both validation methods.
        """
        for store_class in [
            TransactionalKeyValueStore,
            IndexedTransactionalKeyValueStore,
        ]:
            for use_brute_force_validation in [True, False]:
                with self.subTest(
                    store_class=store_class.__name__,
                    use_brute_force_validation=use_brute_force_validation,
                ):
                    tkvs: TransactionalKeyValueStore = store_class(
                        use_brute_force_validation=use_brute_force_validation
                    )
                    # precondition of this test: both versions of A have the same Python hash:
                    self.assertEqual(
                        hash(("A", StoreTestAnomalies.Stuff(-1, 0))),
                        hash(("A", StoreTestAnomalies.Stuff(-2, 0))),
                    )
                    tkvs.put("A", StoreTestAnomalies.Stuff(-1, 0))
                    tkvs.put("B", StoreTestAnomalies.Stuff(0, 0))

                    t_i: int = tkvs.begin_transaction()
                    t_j: int = tkvs.begin_transaction()

                    # t_i reads A:
                    result_i: list[tuple[str, object]] = tkvs.read_objects(
                        t_i, WHERE_Clause("a", "<", 0)
                    )
                    self.assertEqual(result_i, [("A", StoreTestAnomalies.Stuff(-1, 0))])

                    # t_j reads B:
                    result_j: list[tuple[str, object]] = tkvs.read_objects(
                        t_j, WHERE_Clause("a", ">=", 0)
                    )
                    self.assertEqual(result_j, [("B", StoreTestAnomalies.Stuff(0, 0))])

                    # t_j changes A to a version with the same Python hash and commits:
                    tkvs.update_object("A", StoreTestAnomalies.Stuff(-2, 0), t_j)
                    tkvs.commit_transaction(t_j)

                    # t_i writes B, possibly based on what it read about A:
                    tkvs.update_object("B", StoreTestAnomalies.Stuff(1, 0), t_i)

                    with self.assertRaises(TransactionAbortedException):
                        tkvs.commit_transaction(t_i)

    def test_validation_detects_swapped_values_of_read_objects(self):
        """A TA aborts if a concurrent TA swapped the values of two objects it read.

        t_i                                 t_j
        begin
                                            begin
        read all -> sees x=(1, 0), z=(0, 0)
                                            update x to (0, 0)
                                            update z to (1, 0)
                                            commit
        update x to (1, 1)
        commit -> aborted

        The read result contains the same values before and after t_j, but assigned to other objects. Checked for both
        store classes and both validation methods.
        """
        for store_class in [
            TransactionalKeyValueStore,
            IndexedTransactionalKeyValueStore,
        ]:
            for use_brute_force_validation in [True, False]:
                with self.subTest(
                    store_class=store_class.__name__,
                    use_brute_force_validation=use_brute_force_validation,
                ):
                    tkvs: TransactionalKeyValueStore = store_class(
                        use_brute_force_validation=use_brute_force_validation
                    )
                    tkvs.put("x", StoreTestAnomalies.Stuff(1, 0))
                    tkvs.put("z", StoreTestAnomalies.Stuff(0, 0))

                    t_i: int = tkvs.begin_transaction()
                    t_j: int = tkvs.begin_transaction()

                    # t_i reads everything, i.e. without a WHERE clause:
                    result: list[tuple[str, object]] = tkvs.read_objects(t_i)
                    self.assertEqual(
                        sorted(result, key=lambda item: item[0]),
                        [
                            ("x", StoreTestAnomalies.Stuff(1, 0)),
                            ("z", StoreTestAnomalies.Stuff(0, 0)),
                        ],
                    )

                    # t_j swaps the values of x and z and commits:
                    tkvs.update_object("x", StoreTestAnomalies.Stuff(0, 0), t_j)
                    tkvs.update_object("z", StoreTestAnomalies.Stuff(1, 0), t_j)
                    tkvs.commit_transaction(t_j)

                    # t_i writes x, possibly based on what it read:
                    tkvs.update_object("x", StoreTestAnomalies.Stuff(1, 1), t_i)

                    with self.assertRaises(TransactionAbortedException):
                        tkvs.commit_transaction(t_i)

    def test_validation_accepts_unhashable_objects(self):
        """A TA can read, update, and commit objects that are not hashable, e.g. a non-frozen pydantic model.

        t_i
        begin
        read a==1 -> sees A=(1, 0)
        update A to (1, 1)
        commit -> succeeds

        Checked for both store classes and both validation methods.
        """

        class Account(BaseModel):
            """A mutable pydantic model; its instances are not hashable."""

            a: int
            b: int

        for store_class in [
            TransactionalKeyValueStore,
            IndexedTransactionalKeyValueStore,
        ]:
            for use_brute_force_validation in [True, False]:
                with self.subTest(
                    store_class=store_class.__name__,
                    use_brute_force_validation=use_brute_force_validation,
                ):
                    tkvs: TransactionalKeyValueStore = store_class(
                        use_brute_force_validation=use_brute_force_validation
                    )
                    tkvs.put("A", Account(a=1, b=0))

                    t_i: int = tkvs.begin_transaction()

                    # t_i reads A (pydantic models compare by field values):
                    result: list[tuple[str, object]] = tkvs.read_objects(
                        t_i, WHERE_Clause("a", "==", 1)
                    )
                    self.assertEqual(result, [("A", Account(a=1, b=0))])

                    # t_i updates A and must commit:
                    tkvs.update_object("A", Account(a=1, b=1), t_i)
                    tkvs.commit_transaction(t_i)
                    self.assertEqual(tkvs.committed_transactions_trace[-1], t_i)

    def test_validation_detects_conflict_on_unhashable_objects(self):
        """A TA aborts if a concurrent TA committed a change to an unhashable object it read.

        t_i                                 t_j
        begin
                                            begin
        read a==1 -> sees A=(1, 0)
                                            update A to (1, 1)
                                            commit
        update B to (2, 1)
        commit -> aborted

        The objects are non-frozen pydantic models. Checked for both store classes and both validation methods.
        """

        class Account(BaseModel):
            """A mutable pydantic model; its instances are not hashable."""

            a: int
            b: int

        for store_class in [
            TransactionalKeyValueStore,
            IndexedTransactionalKeyValueStore,
        ]:
            for use_brute_force_validation in [True, False]:
                with self.subTest(
                    store_class=store_class.__name__,
                    use_brute_force_validation=use_brute_force_validation,
                ):
                    tkvs: TransactionalKeyValueStore = store_class(
                        use_brute_force_validation=use_brute_force_validation
                    )
                    tkvs.put("A", Account(a=1, b=0))
                    tkvs.put("B", Account(a=2, b=0))

                    t_i: int = tkvs.begin_transaction()
                    t_j: int = tkvs.begin_transaction()

                    # t_i reads A (pydantic models compare by field values):
                    result: list[tuple[str, object]] = tkvs.read_objects(
                        t_i, WHERE_Clause("a", "==", 1)
                    )
                    self.assertEqual(result, [("A", Account(a=1, b=0))])

                    # t_j changes A and commits:
                    tkvs.update_object("A", Account(a=1, b=1), t_j)
                    tkvs.commit_transaction(t_j)

                    # t_i writes B, possibly based on what it read about A:
                    tkvs.update_object("B", Account(a=2, b=1), t_i)

                    with self.assertRaises(TransactionAbortedException):
                        tkvs.commit_transaction(t_i)

    def test_validation_replays_interval_to_point_example(self):
        """The store produces the outcome of the example schedule shown in
        visualizations/validation-interval-to-point.html: all TAs commit except T2, whose validation fails.

        ts  T1        T2        T3        R1        T4        T5        R2
        1   begin
            r A, w B
        2             begin
                      r B, w C
        3                       begin
                                r C, w A
        4                                 begin
                                          r A, B
        5   commit
        6                                           begin
                                                    r B, w D
        7                       commit
        8             commit
                      -> abort
        9                                 commit
        10                                                    begin
                                                              r A, w B
        11                                                              begin
                                                                        r D
        12                                          commit
        13                                                    commit
        14                                                              commit

        All TAs share one timestamp counter, so the TA ids and commit timestamps are those of the page. Each TA reads
        its snapshot as of begin. T2 aborts because T1 committed a write to B, which T2 read, between T2's begin and
        commit. T4 and T5 read objects that were changed before they began, and R1 and R2 are read-only. Checked for
        both validation methods.
        """
        # the objects and their (distinct) values of attribute a, used to read each object by a WHERE clause:
        object_numbers: dict[str, int] = {"A": 1, "B": 2, "C": 3, "D": 4}
        # the read set and the write set of each TA, as on the page:
        reads_and_writes: dict[str, tuple[list[str], list[str]]] = {
            "T1": (["A"], ["B"]),
            "T2": (["B"], ["C"]),
            "T3": (["C"], ["A"]),
            "R1": (["A", "B"], []),
            "T4": (["B"], ["D"]),
            "T5": (["A"], ["B"]),
            "R2": (["D"], []),
        }
        schedule: list[tuple[str, str]] = [
            ("begin", "T1"),
            ("begin", "T2"),
            ("begin", "T3"),
            ("begin", "R1"),
            ("commit", "T1"),
            ("begin", "T4"),
            ("commit", "T3"),
            ("commit", "T2"),
            ("commit", "R1"),
            ("begin", "T5"),
            ("begin", "R2"),
            ("commit", "T4"),
            ("commit", "T5"),
            ("commit", "R2"),
        ]

        for use_brute_force_validation in [False, True]:
            with self.subTest(use_brute_force_validation=use_brute_force_validation):
                tkvs: TransactionalKeyValueStore = TransactionalKeyValueStore(
                    use_brute_force_validation=use_brute_force_validation
                )
                # put the initial versions outside of any TA, which consumes no timestamp:
                for object_id, number in object_numbers.items():
                    tkvs.put(object_id, StoreTestAnomalies.Stuff(number, 0))

                TA_ids: dict[str, int] = {}
                reads: dict[str, list[tuple[str, object]]] = {}
                commit_timestamps: dict[str, int | None] = {}

                def read_all(
                    name: str, collect: bool = True
                ) -> list[tuple[str, object]]:
                    """Returns what TA <name> reads for all objects of its read set; adds these reads to its read set
                    for validation only if <collect> is True."""
                    return [
                        item
                        for object_id in reads_and_writes[name][0]
                        for item in tkvs.read_objects(
                            TA_ids[name],
                            WHERE_Clause("a", "==", object_numbers[object_id]),
                            collect_read_clause=collect,
                        )
                    ]

                for event, name in schedule:
                    if event == "begin":
                        # begin, then read, then write; each write sets b to the writer's TA id:
                        TA_id: int = tkvs.begin_transaction()
                        TA_ids[name] = TA_id
                        reads[name] = read_all(name)
                        for object_id in reads_and_writes[name][1]:
                            tkvs.update_object(
                                object_id,
                                StoreTestAnomalies.Stuff(
                                    object_numbers[object_id], TA_id
                                ),
                                TA_id,
                            )
                    elif name == "T2":
                        # just before its commit, T2 still reads its snapshot as of begin, although T1 has changed B
                        # since (this check read stays out of the read set, so validation sees only the reads of the
                        # page); T2 then fails the validation:
                        self.assertEqual(read_all(name, collect=False), reads[name])
                        with self.assertRaises(TransactionAbortedException):
                            tkvs.commit_transaction(TA_ids[name])
                    else:
                        # just before its commit, the TA still reads its snapshot as of begin, although other TAs
                        # may have committed since (again a check read outside of the read set):
                        self.assertEqual(read_all(name, collect=False), reads[name])
                        tkvs.commit_transaction(TA_ids[name])
                        commit_timestamps[name] = tkvs.TD[
                            TA_ids[name]
                        ].committed_timestamp

                # TA ids and commit timestamps are those of the page; T2's abort consumed timestamp 8:
                self.assertEqual(
                    TA_ids,
                    {"T1": 1, "T2": 2, "T3": 3, "R1": 4, "T4": 6, "T5": 10, "R2": 11},
                )
                self.assertEqual(
                    commit_timestamps,
                    {"T1": 5, "T3": 7, "R1": 9, "T4": 12, "T5": 13, "R2": 14},
                )
                self.assertEqual(
                    tkvs.committed_transactions_trace, [1, 3, 4, 6, 10, 11]
                )

                # every TA read its snapshot as of begin: T4 sees T1's B, T5 sees T3's A, all others the initial
                # versions:
                self.assertEqual(
                    reads,
                    {
                        "T1": [("A", StoreTestAnomalies.Stuff(1, 0))],
                        "T2": [("B", StoreTestAnomalies.Stuff(2, 0))],
                        "T3": [("C", StoreTestAnomalies.Stuff(3, 0))],
                        "R1": [
                            ("A", StoreTestAnomalies.Stuff(1, 0)),
                            ("B", StoreTestAnomalies.Stuff(2, 0)),
                        ],
                        "T4": [("B", StoreTestAnomalies.Stuff(2, 1))],
                        "T5": [("A", StoreTestAnomalies.Stuff(1, 3))],
                        "R2": [("D", StoreTestAnomalies.Stuff(4, 0))],
                    },
                )

                # the final state of the database: the newest committed version of every object must equal the state
                # after running the serial order R1, T1, T3, R2, T4, T5 one TA after another (the page shows it as the
                # marker "DB state" after T5); every write sets b to the id of the writing TA, so b tells who wrote
                # last: A was written last by T3 (id 3), B by T5 (id 10), D by T4 (id 6); C keeps its initial version
                # (b = 0), as T2 aborted and its write of C was discarded:
                self.assertEqual(
                    {
                        object_id: self._value(
                            tkvs.key_value_store[object_id].committed[-1]
                        )
                        for object_id in object_numbers
                    },
                    {
                        "A": StoreTestAnomalies.Stuff(1, 3),
                        "B": StoreTestAnomalies.Stuff(2, 10),
                        "C": StoreTestAnomalies.Stuff(3, 0),
                        "D": StoreTestAnomalies.Stuff(4, 6),
                    },
                )

    def test_read_objects_evaluates_where_clause_twice_only_for_method_1(self):
        """With validation method 2, read_objects evaluates the where clause once per object; method 1 evaluates it a
        second time on the committed snapshot to compute the checksum. The result contains the transaction's own
        change.

        t_i
        begin
        update A to (42, 1)
        read a==42 -> sees A=(42, 1)

        Before t_i begins, the store holds A=(42, 0) and B=(7, 0). Checked for both store classes and both validation
        methods.
        """

        class CountingWHERE_Clause(WHERE_Clause):
            """A WHERE clause that counts how often it is evaluated."""

            def __init__(self, attribute: str, operator: str, constant):
                """See :meth:`WHERE_Clause.__init__`. Starts the evaluation counter at 0."""
                super().__init__(attribute, operator, constant)
                self.evaluations: int = 0

            def evaluate(self, _object: object) -> bool:
                """See :meth:`WHERE_Clause.evaluate`. Also increments the evaluation counter."""
                self.evaluations += 1
                return super().evaluate(_object)

        for store_class in [
            TransactionalKeyValueStore,
            IndexedTransactionalKeyValueStore,
        ]:
            for use_brute_force_validation in [True, False]:
                with self.subTest(
                    store_class=store_class.__name__,
                    use_brute_force_validation=use_brute_force_validation,
                ):
                    tkvs: TransactionalKeyValueStore = store_class(
                        use_brute_force_validation=use_brute_force_validation
                    )
                    tkvs.put("A", StoreTestAnomalies.Stuff(42, 0))
                    # B does not match the where clause, it is evaluated nevertheless:
                    tkvs.put("B", StoreTestAnomalies.Stuff(7, 0))

                    t_i: int = tkvs.begin_transaction()
                    # t_i changes A such that it still matches the where clause:
                    tkvs.update_object("A", StoreTestAnomalies.Stuff(42, 1), t_i)

                    where: CountingWHERE_Clause = CountingWHERE_Clause("a", "==", 42)
                    result: list[tuple[str, object]] = tkvs.read_objects(t_i, where)

                    # check the counter before any commit, as validation in commit evaluates the clause again:
                    # two objects, evaluated twice (method 1) or once (method 2) each:
                    self.assertEqual(
                        where.evaluations, 4 if use_brute_force_validation else 2
                    )
                    self.assertEqual(result, [("A", StoreTestAnomalies.Stuff(42, 1))])

                    # method 1 checksums the committed version of A (SHA-256 over the repr of the result list),
                    # method 2 stores no checksum:
                    expected_checksum: str | None = (
                        hashlib.sha256(
                            repr([("A", StoreTestAnomalies.Stuff(42, 0))]).encode(
                                "utf-8", "surrogatepass"
                            )
                        ).hexdigest()
                        if use_brute_force_validation
                        else None
                    )
                    self.assertEqual(
                        tkvs.TD[t_i].read_clauses,
                        {
                            HashableDict(
                                {
                                    "where_clause": where,
                                    "checksum": expected_checksum,
                                    "prefix": "",
                                }
                            )
                        },
                    )

    @staticmethod
    def _write(
        kind: WriteKind,
        store: TransactionalKeyValueStore,
        object_id: str,
        TA_id: int,
    ) -> None:
        """Lets transaction <TA_id> write object <object_id> in <store>.

        @param kind: "insert" or "update" calls update_object with the value Stuff(1, TA_id), which differs from the
        value Stuff(1, 0) the tests put into the store and from the value of every other transaction; "delete" calls
        delete_object
        @param store: the store to write to
        @param object_id: the object id of the object to write
        @param TA_id: the transaction id of the writing transaction
        """
        if kind == "delete":
            store.delete_object(object_id, TA_id)
        else:
            store.update_object(object_id, StoreTestAnomalies.Stuff(1, TA_id), TA_id)

    def test_snapshot_isolation_level_aborts_write_to_object_committed_after_begin(
        self,
    ):
        """Under snapshot isolation, a transaction that writes an object another transaction changed and committed
        after the writer began is aborted at once, even if it never read the object.

        t_i                                 t_j
        begin
                                            begin
                                            update, delete or insert x
                                            commit
        update, delete or insert x -> aborted

        t_i is removed from the transaction dictionary, its journal holds only Begin and Abort, and x has no wip entry.
        Checked on both store classes (the indexed store checks that the isolation level is forwarded) for every
        combination of t_j updating or deleting x and t_i updating or deleting x, and for t_j and t_i inserting the
        same new key x.
        """
        write_kinds: list[WriteKind] = ["update", "delete"]
        variants: list[
            tuple[type[TransactionalKeyValueStore], WriteKind, WriteKind]
        ] = [
            (store_class, write_j, write_i)
            for store_class in [
                TransactionalKeyValueStore,
                IndexedTransactionalKeyValueStore,
            ]
            for write_j in write_kinds
            for write_i in write_kinds
        ]
        # t_j and t_i inserting the same new key x:
        variants += [
            (TransactionalKeyValueStore, "insert", "insert"),
            (IndexedTransactionalKeyValueStore, "insert", "insert"),
        ]

        for store_class, write_j, write_i in variants:
            with self.subTest(
                store_class=store_class.__name__, write_j=write_j, write_i=write_i
            ):
                tkvs: TransactionalKeyValueStore = store_class(
                    isolation_level="snapshot isolation", record_journal=True
                )
                object_id: str = "x"
                if write_j != "insert":
                    tkvs.put(object_id, StoreTestAnomalies.Stuff(1, 0))

                t_i: int = tkvs.begin_transaction()
                t_j: int = tkvs.begin_transaction()

                # t_j writes x and commits after t_i began:
                self._write(write_j, tkvs, object_id, t_j)
                tkvs.commit_transaction(t_j)

                # t_i writes x: aborted at the write by the snapshot isolation rule, not only at its commit:
                with self.assertRaisesRegex(
                    TransactionAbortedException, "aborted under snapshot isolation"
                ):
                    self._write(write_i, tkvs, object_id, t_i)

                # t_i is gone from the transaction dictionary:
                self.assertNotIn(t_i, tkvs.TD)

                # t_i wrote nothing to the journal except its begin and abort entries:
                self.assertEqual(
                    list(tkvs.journal.get(t_i)),
                    [Begin(TA_id=t_i), Abort(TA_id=t_i)],
                )

                # t_i left no wip entry on x:
                self.assertIsNone(tkvs.key_value_store[object_id].wip)

    def test_snapshot_isolation_level_reports_wip_writer_before_commit_after_begin(
        self,
    ):
        """Under snapshot isolation, a write to an object that another transaction is still writing and that a third
        transaction committed after the writer began is aborted with the reason of the uncommitted writer.

        t_i                     t_j                     t_k
        begin
                                begin
                                update A
                                commit
                                                        begin
                                                        update A
        update or delete A
        -> aborted: another transaction is currently modifying A

        update_object and delete_object check for a wip version of another transaction first and only then for a
        commit after the writer began. t_k may write A, as it began after t_j's commit. The playground test
        test_uncommitted_writer_is_checked_before_snapshot_isolation in system/tests/playground/test_mvcc_playground.py
        explains the same order. Checked for t_i updating and deleting A.
        """
        write_kinds: list[WriteKind] = ["update", "delete"]
        for write_i in write_kinds:
            with self.subTest(write_i=write_i):
                tkvs: TransactionalKeyValueStore = TransactionalKeyValueStore(
                    isolation_level="snapshot isolation"
                )
                object_id: str = "A"
                tkvs.put(object_id, StoreTestAnomalies.Stuff(1, 0))

                # t_i begins, then t_j updates A and commits after t_i began:
                t_i: int = tkvs.begin_transaction()
                t_j: int = tkvs.begin_transaction()
                self._write("update", tkvs, object_id, t_j)
                tkvs.commit_transaction(t_j)

                # t_k begins after t_j's commit, so it may update A and holds a wip version of A:
                t_k: int = tkvs.begin_transaction()
                self._write("update", tkvs, object_id, t_k)

                # t_i writes A: both rules apply, the uncommitted writer t_k is reported:
                with self.assertRaisesRegex(
                    TransactionAbortedException,
                    "another transaction is currently modifying object A already",
                ):
                    self._write(write_i, tkvs, object_id, t_i)

                # t_k's wip version of A is untouched:
                self.assertIsNotNone(tkvs.key_value_store[object_id].wip)
                self.assertEqual(self._wip(tkvs, object_id).start_validity, t_k)

    def test_serializable_level_commits_blind_write_after_concurrent_commit(self):
        """Under serializable, a transaction that writes an object another transaction changed and committed after
        the writer began commits if it never read the object (blind write).

        t_i                                 t_j
        begin
                                            begin
                                            update or delete x
                                            commit
        update or delete x
        commit -> succeeds

        The result is the same as if t_j had run completely before t_i. Under snapshot isolation, t_i is aborted at
        its write, see test_snapshot_isolation_level_aborts_write_to_object_committed_after_begin; with a read of x
        before t_j's commit, t_i is aborted under serializable as well, see
        test_validation_detects_lost_update_on_read_object. An update after a committed delete re-inserts the object.
        Checked for every combination of t_j updating or deleting x and t_i updating or deleting x.
        """
        write_kinds: list[WriteKind] = ["update", "delete"]
        for write_j in write_kinds:
            for write_i in write_kinds:
                with self.subTest(write_j=write_j, write_i=write_i):
                    tkvs: TransactionalKeyValueStore = TransactionalKeyValueStore(
                        isolation_level="serializable"
                    )
                    object_id: str = "x"
                    tkvs.put(object_id, StoreTestAnomalies.Stuff(1, 0))

                    t_i: int = tkvs.begin_transaction()
                    t_j: int = tkvs.begin_transaction()

                    # t_j writes x and commits after t_i began:
                    self._write(write_j, tkvs, object_id, t_j)
                    tkvs.commit_transaction(t_j)

                    # t_i writes x without having read it and commits:
                    self._write(write_i, tkvs, object_id, t_i)
                    tkvs.commit_transaction(t_i)
                    self.assertEqual(tkvs.committed_transactions_trace[-1], t_i)

                    # t_i's version is the newest committed version of x:
                    newest: VersionedKeyValueStore.VersionEntry = tkvs.key_value_store[
                        object_id
                    ].committed[-1]
                    self.assertEqual(
                        newest.start_validity, tkvs.TD[t_i].committed_timestamp
                    )
                    if write_i == "update":
                        self.assertIsInstance(
                            newest, VersionedKeyValueStore.UpdateEntry
                        )
                        self.assertEqual(
                            self._value(newest), StoreTestAnomalies.Stuff(1, t_i)
                        )
                    else:
                        self.assertIsInstance(
                            newest, VersionedKeyValueStore.DeleteEntry
                        )

    def test_snapshot_isolation_level_allows_write_skew(self):
        """Under snapshot isolation, two transactions that read the same two objects and each update a different one
        both commit (write skew).

        t_i                                 t_j
        begin
                                            begin
        read all -> sees s=(1, 0), t=(2, 0)
                                            read all -> sees s=(1, 0), t=(2, 0)
        update s to (1, 1)
        commit -> succeeds
                                            update t to (2, 1)
                                            commit -> succeeds

        Snapshot isolation looks only at the written object and does not validate reads at commit. Under serializable,
        the second commit is aborted, see test_write_skew_anomaly.
        """
        tkvs: TransactionalKeyValueStore = TransactionalKeyValueStore(
            isolation_level="snapshot isolation"
        )
        tkvs.put("s", StoreTestAnomalies.Stuff(1, 0))
        tkvs.put("t", StoreTestAnomalies.Stuff(2, 0))
        original: list[tuple[str, object]] = [
            ("s", StoreTestAnomalies.Stuff(1, 0)),
            ("t", StoreTestAnomalies.Stuff(2, 0)),
        ]

        t_i: int = tkvs.begin_transaction()
        t_j: int = tkvs.begin_transaction()

        # both transactions read s and t:
        result_i: list[tuple[str, object]] = tkvs.read_objects(t_i)
        self.assertEqual(sorted(result_i, key=lambda item: item[0]), original)
        result_j: list[tuple[str, object]] = tkvs.read_objects(t_j)
        self.assertEqual(sorted(result_j, key=lambda item: item[0]), original)

        # t_i updates s and commits:
        tkvs.update_object("s", StoreTestAnomalies.Stuff(1, 1), t_i)
        tkvs.commit_transaction(t_i)

        # t_j updates t and commits, although t_i changed s, which t_j read:
        tkvs.update_object("t", StoreTestAnomalies.Stuff(2, 1), t_j)
        tkvs.commit_transaction(t_j)
        self.assertEqual(tkvs.committed_transactions_trace[-2:], [t_i, t_j])

        # a later transaction sees both changes:
        t_k: int = tkvs.begin_transaction()
        result_k: list[tuple[str, object]] = tkvs.read_objects(t_k)
        self.assertEqual(
            sorted(result_k, key=lambda item: item[0]),
            [
                ("s", StoreTestAnomalies.Stuff(1, 1)),
                ("t", StoreTestAnomalies.Stuff(2, 1)),
            ],
        )

    def test_snapshot_isolation_level_allows_write_to_object_committed_before_begin(
        self,
    ):
        """Under snapshot isolation, a transaction may write an object another transaction changed and committed
        before the writer began.

        t_i                                 t_j
                                            begin
                                            update x to (1, t_j)
                                            commit
        begin
        update x to (1, t_i)
        commit -> succeeds

        Only commits after the begin of the writer count; commits before it are part of its snapshot.
        """
        tkvs: TransactionalKeyValueStore = TransactionalKeyValueStore(
            isolation_level="snapshot isolation"
        )
        object_id: str = "x"
        tkvs.put(object_id, StoreTestAnomalies.Stuff(1, 0))

        # t_j updates x and commits before t_i begins:
        t_j: int = tkvs.begin_transaction()
        self._write("update", tkvs, object_id, t_j)
        tkvs.commit_transaction(t_j)

        # t_i updates x and commits:
        t_i: int = tkvs.begin_transaction()
        self._write("update", tkvs, object_id, t_i)
        tkvs.commit_transaction(t_i)
        self.assertEqual(tkvs.committed_transactions_trace[-1], t_i)
        self.assertEqual(
            self._value(tkvs.key_value_store[object_id].committed[-1]),
            StoreTestAnomalies.Stuff(1, t_i),
        )

    def test_snapshot_isolation_level_rejects_invalid_configuration(self):
        """The store raises ValueError for an unknown isolation level and for snapshot isolation combined with brute
        force validation (snapshot isolation does not validate reads).
        """
        with self.subTest(case="unknown isolation level"):
            # the message lists the allowed isolation levels (the type checker is told to accept the unknown level):
            with self.assertRaisesRegex(
                ValueError, "'serializable', 'snapshot isolation'"
            ):
                TransactionalKeyValueStore(
                    isolation_level="read committed"  # pyright: ignore[reportArgumentType]
                )
        with self.subTest(case="snapshot isolation with brute force validation"):
            with self.assertRaisesRegex(ValueError, "use_brute_force_validation"):
                TransactionalKeyValueStore(
                    use_brute_force_validation=True,
                    isolation_level="snapshot isolation",
                )

    def test_snapshot_isolation_level_allows_reinsert_after_aborted_insert(self):
        """Under snapshot isolation, a key whose insert was aborted can be inserted again and committed.

        t_i                                 t_j
                                            begin
                                            insert x=(1, t_j)
                                            abort
        begin
        insert x=(1, t_i)
        commit -> succeeds

        After the aborted insert, x has an entry in the store but no committed version.
        """
        tkvs: TransactionalKeyValueStore = TransactionalKeyValueStore(
            isolation_level="snapshot isolation"
        )
        object_id: str = "x"

        # t_j inserts x and aborts:
        t_j: int = tkvs.begin_transaction()
        self._write("insert", tkvs, object_id, t_j)
        tkvs.abort_transaction(t_j)
        self.assertEqual(tkvs.key_value_store[object_id].committed, [])

        # t_i inserts x again and commits:
        t_i: int = tkvs.begin_transaction()
        self._write("insert", tkvs, object_id, t_i)
        tkvs.commit_transaction(t_i)
        self.assertEqual(tkvs.committed_transactions_trace[-1], t_i)
        self.assertEqual(
            self._value(tkvs.key_value_store[object_id].committed[-1]),
            StoreTestAnomalies.Stuff(1, t_i),
        )


if __name__ == "__main__":
    unittest.main(argv=["ignored", "-v"], verbosity=2, exit=False)
