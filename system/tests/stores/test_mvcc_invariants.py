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
"""Tests that ``TransactionalKeyValueStore.consistency_check`` finds each broken invariant and accepts stopped stores
that break none, and that every test of ``AbstractUnitTest`` runs it at its end."""

import os
import tempfile
import unittest
from typing import Any, cast

from system.stores.IndexedMVCC import IndexedTransactionalKeyValueStore
from system.stores.MVCC import LogWriteFailedError, TransactionalKeyValueStore
from system.stores.VersionedKeyValueStore import VersionedKeyValueStore
from system.tests.abstract_unit_test import AbstractUnitTest
from system.tests.stores.test_mvcc_serializability import (
    StoreThatKeepsVersionsOfAbortedTransactions,
    StoreWithoutCommitTimestamp,
)
from system.tests.stores.test_stores_basics import StandInLog


class BrokenInvariantTest(AbstractUnitTest):
    """The consistency check finds each broken invariant and names it. Every test builds a valid store through its
    operations, checks it, changes one thing by hand and expects the check to fail with the name of the invariant.

    The check tests Inv8 first, then Inv1, Inv2, Inv3 and Inv7 per object, Inv2 and Inv3 per transaction, and then
    Inv4, Inv5 and Inv6; each change breaks no invariant that is checked before the one it is meant to break.
    """

    # the stores are broken on purpose, so they are not checked again at the end of each test:
    check_stores_at_end = False

    # the ids of the transactions of the store built by _valid_store (T2 gets 3, as T1 committed at 2):
    T1: int = 1
    T2: int = 3
    T3: int = 4

    def _valid_store(self) -> TransactionalKeyValueStore:
        """Returns a valid store under serializable, built through its operations and checked: x, y and z are
        loaded; T1 updated x and committed, T2 is still writing y, and T3 read x and committed without writing.

        load phase          T1                  T2                  T3
        bulkload x, y, z
                            begin (1)
                            update x
                            commit (2)
                                                begin (3)
                                                update y
                                                                    begin (4)
                                                                    read x
                                                                    commit (5)

        So the counter is 6, the trace is [T1, T3] with the commit timestamps [2, 5], and each transaction remembers
        the position in the trace of the last commit before its begin: -1 (none) for T1, 0 (T1) for T2 and T3.

        @return: the store
        """
        store: TransactionalKeyValueStore = TransactionalKeyValueStore()
        store.bulkload(
            iter(
                [
                    ("x", self.Stuff(1, 1)),
                    ("y", self.Stuff(2, 2)),
                    ("z", self.Stuff(3, 3)),
                ]
            )
        )

        # T1 updates x and commits; T2 begins and writes y:
        T1: int = store.begin_transaction()
        store.update_object("x", self.Stuff(10, 10), T1)
        store.commit_transaction(T1)
        T2: int = store.begin_transaction()
        store.update_object("y", self.Stuff(20, 20), T2)

        # T3 reads x and commits without writing anything:
        T3: int = store.begin_transaction()
        store.read_object(T3, "x")
        store.commit_transaction(T3)

        # the store has the state shown above and passes the check:
        self.assertEqual(
            (T1, T2, T3, store.TA_id),
            (BrokenInvariantTest.T1, BrokenInvariantTest.T2, BrokenInvariantTest.T3, 6),
        )
        self.assertEqual(store.committed_transactions_trace, [T1, T3])
        self.assertEqual(
            [
                store.TD[TA_id].last_committed_TA_index_in_TA_trace
                for TA_id in [T1, T2, T3]
            ],
            [-1, 0, 0],
        )
        store.consistency_check()
        return store

    def test_inv1_a_version_of_another_type_or_versions_out_of_order(self) -> None:
        """A committed or work-in-progress version that is neither an update nor a delete version, committed versions
        out of order, and two committed versions with the same start timestamp break Inv1.
        """
        # the value written by T1 instead of its version, as if the commit had appended the value itself:
        with self.subTest(case="another type"):
            store: TransactionalKeyValueStore = self._valid_store()
            store.key_value_store["x"].committed[-1] = cast(
                VersionedKeyValueStore.VersionEntry, self.Stuff(10, 10)
            )
            with self.assertRaisesRegex(
                AssertionError,
                r"^Inv1 \(versions ordered\): object x has a committed version of another type",
            ):
                store.consistency_check()

        # the value written by the running T2 instead of its work-in-progress version, as if the update had stored
        # the value itself:
        with self.subTest(case="work in progress of another type"):
            store = self._valid_store()
            store.key_value_store["y"].wip = cast(
                VersionedKeyValueStore.VersionEntry, self.Stuff(20, 20)
            )
            with self.assertRaisesRegex(
                AssertionError,
                r"^Inv1 \(versions ordered\): object y has a work-in-progress version of another type",
            ):
                store.consistency_check()

        # the version of T1 (start timestamp 2) before the loaded one (0):
        with self.subTest(case="out of order"):
            store = self._valid_store()
            store.key_value_store["x"].committed.reverse()
            with self.assertRaisesRegex(
                AssertionError,
                r"^Inv1 \(versions ordered\): the committed versions of object x are not ordered",
            ):
                store.consistency_check()

        # the version of T1 installed twice, so that two versions start at 2 (the order must be strict):
        with self.subTest(case="same start timestamp"):
            store = self._valid_store()
            committed: list[VersionedKeyValueStore.VersionEntry] = (
                store.key_value_store["x"].committed
            )
            committed.append(committed[-1])
            with self.assertRaisesRegex(
                AssertionError,
                r"^Inv1 \(versions ordered\): the committed versions of object x are not ordered",
            ):
                store.consistency_check()

    def test_inv2_a_version_from_the_future_or_before_0(self) -> None:
        """A committed version whose start timestamp is the counter, which no transaction has received yet, or lies
        below 0 breaks Inv2."""
        # the last version of x, the one of T1, starts at 6, the counter (see _valid_store); or the first version of
        # x, the loaded one, starts at -1:
        case: str
        position: int
        start_validity: int
        for case, position, start_validity in [
            ("at the counter", -1, 6),
            ("below 0", 0, -1),
        ]:
            with self.subTest(case=case):
                store: TransactionalKeyValueStore = self._valid_store()
                store.key_value_store["x"].committed[
                    position
                ].start_validity = start_validity
                with self.assertRaisesRegex(
                    AssertionError,
                    r"^Inv2 \(versions committed\): object x has a version from the future or before 0",
                ):
                    store.consistency_check()

    def test_inv2_a_version_of_no_committed_writer(self) -> None:
        """A committed version that is not older than the oldest transaction in the transaction dictionary breaks Inv2
        unless it carries the commit timestamp of a committed transaction that holds the object in its write set. The
        loaded versions start at 0, below the oldest transaction T1, and need no writer (see _valid_store).
        """
        # T1 committed its version of x at 2, but x is gone from its write set:
        with self.subTest(case="object lost from the write set"):
            store: TransactionalKeyValueStore = self._valid_store()
            store.TD[BrokenInvariantTest.T1].write_set.discard("x")
            with self.assertRaisesRegex(
                AssertionError,
                r"^Inv2 \(versions committed\): object x has a version of no committed writer",
            ):
                store.consistency_check()

        # z, which T1 did not write, gets a version with the commit timestamp 2 of T1:
        with self.subTest(case="commit timestamp of a writer of another object"):
            store = self._valid_store()
            store.key_value_store["z"].committed.append(
                VersionedKeyValueStore.UpdateEntry(
                    start_validity=2, value=self.Stuff(30, 30)
                )
            )
            with self.assertRaisesRegex(
                AssertionError,
                r"^Inv2 \(versions committed\): object z has a version of no committed writer",
            ):
                store.consistency_check()

        # z gets a version whose start timestamp is a transaction id instead of a commit timestamp: the id of T1 (1,
        # the oldest transaction in the dictionary), of the running T2 (3) or of T3 (4, committed at 5):
        start_validity: int
        for start_validity in [
            BrokenInvariantTest.T1,
            BrokenInvariantTest.T2,
            BrokenInvariantTest.T3,
        ]:
            with self.subTest(case="transaction id", start_validity=start_validity):
                store = self._valid_store()
                store.key_value_store["z"].committed.append(
                    VersionedKeyValueStore.UpdateEntry(
                        start_validity=start_validity, value=self.Stuff(30, 30)
                    )
                )
                with self.assertRaisesRegex(
                    AssertionError,
                    r"^Inv2 \(versions committed\): object z has a version of no committed writer",
                ):
                    store.consistency_check()

    def test_inv2_a_commit_without_its_version_or_a_written_object_without_entry(
        self,
    ) -> None:
        """A committed transaction breaks Inv2 if an object it wrote holds no version with its commit timestamp or
        has no entry in the store at all."""
        # x without the version of T1, as if its commit had not installed it:
        with self.subTest(case="commit without its version"):
            store: TransactionalKeyValueStore = self._valid_store()
            store.key_value_store["x"].committed.pop()
            with self.assertRaisesRegex(
                AssertionError,
                r"^Inv2 \(versions committed\): transaction 1 committed no version of object x",
            ):
                store.consistency_check()

        # the entry of x, which the committed T1 wrote, is gone:
        with self.subTest(case="written object without entry"):
            store = self._valid_store()
            del store.key_value_store["x"]
            with self.assertRaisesRegex(
                AssertionError,
                r"^Inv2 \(versions committed\): transaction 1 wrote object x, which has no entry",
            ):
                store.consistency_check()

    def test_inv3_a_work_in_progress_version_of_no_running_writer(self) -> None:
        """A work-in-progress version breaks Inv3 if its writer is not in the transaction dictionary, has committed
        already, or runs but does not hold the object in its write set."""
        # T2 is gone from the transaction dictionary, but its version of y is left:
        with self.subTest(case="unknown writer"):
            store: TransactionalKeyValueStore = self._valid_store()
            del store.TD[BrokenInvariantTest.T2]
            with self.assertRaisesRegex(
                AssertionError,
                r"^Inv3 \(one writer\): object y has a work-in-progress version of no running writer",
            ):
                store.consistency_check()

        # T1, which committed x, holds a work-in-progress version of x again:
        with self.subTest(case="committed writer"):
            store = self._valid_store()
            store.key_value_store["x"].wip = VersionedKeyValueStore.UpdateEntry(
                start_validity=BrokenInvariantTest.T1, value=self.Stuff(11, 11)
            )
            with self.assertRaisesRegex(
                AssertionError,
                r"^Inv3 \(one writer\): object x has a work-in-progress version of no running writer",
            ):
                store.consistency_check()

        # T2 runs and holds its version of y, but y is missing in its write set:
        with self.subTest(case="object not in the write set"):
            store = self._valid_store()
            store.TD[BrokenInvariantTest.T2].write_set.discard("y")
            with self.assertRaisesRegex(
                AssertionError,
                r"^Inv3 \(one writer\): object y has a work-in-progress version of no running writer",
            ):
                store.consistency_check()

    def test_inv3_a_running_writer_without_its_work_in_progress_version(
        self,
    ) -> None:
        """A running transaction breaks Inv3 if an object in its write set holds no work-in-progress version of it or
        has no entry in the store at all."""
        # y loses the version of the running T2:
        with self.subTest(case="no work-in-progress version"):
            store: TransactionalKeyValueStore = self._valid_store()
            store.key_value_store["y"].wip = None
            with self.assertRaisesRegex(
                AssertionError,
                r"^Inv3 \(one writer\): running transaction 3 has no work-in-progress version of y",
            ):
                store.consistency_check()

        # the entry of y, which the running T2 writes, is gone:
        with self.subTest(case="written object without entry"):
            store = self._valid_store()
            del store.key_value_store["y"]
            with self.assertRaisesRegex(
                AssertionError,
                r"^Inv3 \(one writer\): transaction 3 wrote object y, which has no entry",
            ):
                store.consistency_check()

    def test_inv4_a_trace_without_exactly_the_committed_transactions(self) -> None:
        """A trace that misses a committed transaction, holds one twice, or holds a running one breaks Inv4."""
        T1: int = BrokenInvariantTest.T1
        T2: int = BrokenInvariantTest.T2
        T3: int = BrokenInvariantTest.T3
        case: str
        trace: list[int]
        for case, trace in [
            ("T3 missing", [T1]),
            ("T1 twice", [T1, T3, T1]),
            ("running T2 in it", [T1, T2, T3]),
        ]:
            with self.subTest(case=case):
                store: TransactionalKeyValueStore = self._valid_store()
                store.committed_transactions_trace = trace
                with self.assertRaisesRegex(
                    AssertionError,
                    r"^Inv4 \(trace\): the trace does not hold exactly the committed transactions, once each",
                ):
                    store.consistency_check()

    def test_inv4_a_trace_out_of_strict_commit_order_or_a_commit_before_the_begin(
        self,
    ) -> None:
        """A trace whose transactions are not in strictly ascending order of their commit timestamps breaks Inv4, be
        it out of order or with two transactions that share one commit timestamp, and so does a commit timestamp that
        is not greater than the id of its transaction."""
        # T3 (commit timestamp 5) before T1 (2):
        with self.subTest(case="out of commit order"):
            store: TransactionalKeyValueStore = self._valid_store()
            store.committed_transactions_trace.reverse()
            with self.assertRaisesRegex(
                AssertionError,
                r"^Inv4 \(trace\): the trace is not in strict commit order",
            ):
                store.consistency_check()

        # T3 commits at 2, the commit timestamp of T1, and the trace stays [T1, T3]; T3 wrote nothing, so no version
        # has to carry that timestamp (Inv2); 2 also lies below the id 4 of T3, but the order is checked first:
        with self.subTest(case="same commit timestamp"):
            store = self._valid_store()
            store.TD[BrokenInvariantTest.T3].committed_timestamp = 2
            self.assertEqual(
                store.committed_transactions_trace,
                [BrokenInvariantTest.T1, BrokenInvariantTest.T3],
            )
            with self.assertRaisesRegex(
                AssertionError,
                r"^Inv4 \(trace\): the trace is not in strict commit order",
            ):
                store.consistency_check()

        # T3 commits at 4, its own id; T3 wrote nothing, so no version has to carry that timestamp (Inv2):
        with self.subTest(case="commit timestamp equal to the id"):
            store = self._valid_store()
            store.TD[BrokenInvariantTest.T3].committed_timestamp = (
                BrokenInvariantTest.T3
            )
            with self.assertRaisesRegex(
                AssertionError,
                r"^Inv4 \(trace\): a transaction committed before it began",
            ):
                store.consistency_check()

    def test_inv5_a_position_outside_the_trace(self) -> None:
        """A remembered position below -1, or at the end of the trace (2 for a trace of two), breaks Inv5."""
        position: int
        for position in [-2, 2]:
            with self.subTest(position=position):
                store: TransactionalKeyValueStore = self._valid_store()
                store.TD[BrokenInvariantTest.T3].last_committed_TA_index_in_TA_trace = (
                    position
                )
                with self.assertRaisesRegex(
                    AssertionError,
                    r"^Inv5 \(trace position\): transaction 4 points outside the trace",
                ):
                    store.consistency_check()

    def test_inv5_a_position_too_late_or_too_early(self) -> None:
        """A transaction breaks Inv5 if its position points to a transaction that committed after it began, or if it
        misses a transaction that committed before it began.

        T1                  T2                  T3                  T4
        begin (1)
        update x
        commit (2)
                            begin (3)
                            update y
                                                begin (4)
                                                read x
                                                commit (5)
                                                                    begin (6)
        """
        # T2 (begin 3) points to T3 at position 1, which committed at 5:
        with self.subTest(case="too late"):
            store: TransactionalKeyValueStore = self._valid_store()
            store.TD[BrokenInvariantTest.T2].last_committed_TA_index_in_TA_trace = 1
            with self.assertRaisesRegex(
                AssertionError,
                r"^Inv5 \(trace position\): transaction 3 points to a transaction that committed after it began",
            ):
                store.consistency_check()

        # T4 begins after T3 committed and remembers position 1; at position 0 (T1) it misses T3:
        with self.subTest(case="too early"):
            store = self._valid_store()
            T4: int = store.begin_transaction()
            self.assertEqual(store.TD[T4].last_committed_TA_index_in_TA_trace, 1)
            store.consistency_check()
            store.TD[T4].last_committed_TA_index_in_TA_trace = 0
            with self.assertRaisesRegex(
                AssertionError,
                r"^Inv5 \(trace position\): transaction 6 misses a transaction that committed before it began",
            ):
                store.consistency_check()

    def test_inv5_position_minus_1_means_no_commit_before_the_begin(self) -> None:
        """The position -1 says that no transaction committed before the begin, also once the trace is not empty. A
        transaction that began after a commit and remembers -1 misses that commit; the check does not take -1 for the
        last transaction of the trace, as Python's index -1 would."""
        # T1 of a new store begins before any commit, with -1 and an empty trace:
        new_store: TransactionalKeyValueStore = TransactionalKeyValueStore()
        T1: int = new_store.begin_transaction()
        self.assertEqual(new_store.TD[T1].last_committed_TA_index_in_TA_trace, -1)
        new_store.consistency_check()

        # in the valid store, T1 remembers -1 although the trace holds T1 and T3 by now, and the store passes the
        # check (see _valid_store); read as the last one of the trace, -1 would point to T3, which committed at 5,
        # after T1 began:
        store: TransactionalKeyValueStore = self._valid_store()
        self.assertEqual(
            store.TD[BrokenInvariantTest.T1].last_committed_TA_index_in_TA_trace, -1
        )

        # T3 began at 4, after T1 committed at 2, so with -1 it misses T1:
        store.TD[BrokenInvariantTest.T3].last_committed_TA_index_in_TA_trace = -1
        with self.assertRaisesRegex(
            AssertionError,
            r"^Inv5 \(trace position\): transaction 4 misses a transaction that committed before it began",
        ):
            store.consistency_check()

    def test_inv6_an_id_or_a_commit_timestamp_not_below_the_counter(self) -> None:
        """A transaction id or a commit timestamp at or above the counter breaks Inv6: the counter hands out both, so
        it lies above all of them."""
        # the counter is set back to 4, the id of T3, so that it would hand out 4 again:
        with self.subTest(case="transaction id"):
            store: TransactionalKeyValueStore = self._valid_store()
            store.TA_id = BrokenInvariantTest.T3
            with self.assertRaisesRegex(
                AssertionError,
                r"^Inv6 \(one counter\): a transaction id lies outside the counter's range",
            ):
                store.consistency_check()

        # T3 commits at 6, the counter, which has not been handed out yet; T3 wrote nothing (Inv2) and is the last
        # one of the trace, so the commit order (Inv4) and the positions (Inv5) still hold:
        with self.subTest(case="commit timestamp"):
            store = self._valid_store()
            store.TD[BrokenInvariantTest.T3].committed_timestamp = store.TA_id
            with self.assertRaisesRegex(
                AssertionError,
                r"^Inv6 \(one counter\): a commit timestamp lies at or above the counter",
            ):
                store.consistency_check()

    def test_inv6_an_id_equal_to_a_commit_timestamp_is_found_as_inv5(self) -> None:
        """A transaction id equal to a commit timestamp, as if the counter had handed out a number twice, is reported
        as Inv5: whatever position the transaction remembers, the commit there is not below its id or the next one is
        not above it, as the commit timestamps in the trace ascend. So Inv6 needs no check of its own for this case.
        """
        # T4 begins after T3 committed (at 5), and the store is valid:
        store: TransactionalKeyValueStore = self._valid_store()
        T4: int = store.begin_transaction()
        store.consistency_check()

        # T4 gets the id 5, the commit timestamp of T3:
        store.TD[5] = store.TD.pop(T4)
        with self.assertRaisesRegex(
            AssertionError,
            r"^Inv5 \(trace position\): transaction 5 points to a transaction that committed after it began",
        ):
            store.consistency_check()

    def test_inv7_a_write_after_a_newer_commit_under_snapshot_isolation(
        self,
    ) -> None:
        """A work-in-progress version that is older than the newest committed version of its object breaks Inv7
        under snapshot isolation. Under serializable, where a blind write may follow a newer commit, the same state
        passes the check.

        T1                          T2
        begin (1)
                                    begin (2)
                                    update x
                                    commit (3)
        update x (blind)
        """
        # the schedule above, through the operations of a store under serializable, which accepts the blind write:
        store: TransactionalKeyValueStore = TransactionalKeyValueStore(
            isolation_level="serializable"
        )
        store.bulkload(iter([("x", self.Stuff(1, 1))]))
        T1: int = store.begin_transaction()
        T2: int = store.begin_transaction()
        store.update_object("x", self.Stuff(20, 20), T2)
        store.commit_transaction(T2)
        store.update_object("x", self.Stuff(10, 10), T1)
        store.consistency_check()

        # the same state under snapshot isolation, which aborts such a write (first updater wins):
        store.isolation_level = "snapshot isolation"
        with self.assertRaisesRegex(
            AssertionError,
            r"^Inv7 \(first updater wins\): object x committed after its writer 1 began",
        ):
            store.consistency_check()

    def test_inv8_an_object_id_that_is_no_str(self) -> None:
        """An object id that is no str breaks Inv8; the check reports it before it sorts the object ids, which would
        raise TypeError for an int among strs."""
        # an object with the id 42 next to x, y and z:
        store: TransactionalKeyValueStore = self._valid_store()
        entries: dict[Any, VersionedKeyValueStore.KVStoreEntry] = cast(
            dict[Any, VersionedKeyValueStore.KVStoreEntry], store.key_value_store
        )
        entries[42] = VersionedKeyValueStore.KVStoreEntry(
            committed=[
                VersionedKeyValueStore.UpdateEntry(
                    start_validity=0, value=self.Stuff(4, 4)
                )
            ]
        )
        with self.assertRaisesRegex(
            AssertionError, r"^Inv8 \(object ids\): an object id is no str"
        ):
            store.consistency_check()


class BrokenStoreTest(AbstractUnitTest):
    """The consistency check finds the faults of the broken stores of test_mvcc_serializability right after the
    operation that goes wrong."""

    # the stores are broken on purpose, so they are not checked again at the end of each test:
    check_stores_at_end = False

    def test_versions_left_by_an_abort_break_inv3(self) -> None:
        """An abort that leaves the work-in-progress version of the aborted transaction in place breaks Inv3: the
        version has no running writer."""
        # T1 writes x; the store is valid:
        store: TransactionalKeyValueStore = (
            StoreThatKeepsVersionsOfAbortedTransactions()
        )
        store.bulkload(iter([("x", self.Stuff(1, 1))]))
        T1: int = store.begin_transaction()
        store.update_object("x", self.Stuff(10, 10), T1)
        store.consistency_check()

        # T1 aborts, but its version of x stays:
        store.abort_transaction(T1)
        with self.assertRaisesRegex(
            AssertionError,
            r"^Inv3 \(one writer\): object x has a work-in-progress version of no running writer",
        ):
            store.consistency_check()

    def test_a_commit_without_commit_timestamp_breaks_inv2_or_inv4(self) -> None:
        """A commit that leaves the commit timestamp unset makes the transaction count as running. If it wrote x, this
        breaks Inv2, as x holds the committed version of the transaction, whose commit timestamp no committed
        transaction carries (it also breaks Inv3, as x lacks a work-in-progress version, which the check tests later);
        if it only read x, this breaks Inv4, as the trace holds a transaction that counts as running.
        """
        case: str
        message: str
        for case, message in [
            (
                "writer",
                r"^Inv2 \(versions committed\): object x has a version of no committed writer",
            ),
            (
                "reader",
                r"^Inv4 \(trace\): the trace does not hold exactly the committed transactions",
            ),
        ]:
            with self.subTest(case=case):
                # T1 writes or reads x; the store is valid:
                store: TransactionalKeyValueStore = StoreWithoutCommitTimestamp()
                store.bulkload(iter([("x", self.Stuff(1, 1))]))
                T1: int = store.begin_transaction()
                if case == "writer":
                    store.update_object("x", self.Stuff(10, 10), T1)
                else:
                    store.read_object(T1, "x")
                store.consistency_check()

                # T1 commits, but its commit timestamp is reset to None:
                store.commit_transaction(T1)
                self.assertEqual(store.committed_transactions_trace, [T1])
                with self.assertRaisesRegex(AssertionError, message):
                    store.consistency_check()


class StoppedStoreTest(AbstractUnitTest):
    """The consistency check runs on a store that a failed log write stopped. The store passes it if the versions of
    the commit were installed completely or not at all; an installation that stops in the middle breaks Inv2.
    """

    def _new_log(self) -> StandInLog:
        """Creates an empty stand-in log (see test_stores_basics) in a temporary folder; log and folder are removed
        after the test.

        @return: the log, to be given to a store
        """
        folder: tempfile.TemporaryDirectory[str] = (
            tempfile.TemporaryDirectory()  # pylint: disable=consider-using-with
        )
        self.addCleanup(folder.cleanup)
        log: StandInLog = StandInLog(os.path.join(folder.name, "log-000001.jsonl"))
        self.addCleanup(log.close)
        return log

    def _store_stopped_before_installing(
        self,
    ) -> tuple[TransactionalKeyValueStore, int]:
        """Returns a store with a log whose commit of T1, which wrote x and y, failed to force its record to disk:
        the store is stopped, and the counter is 3, as T1 received the commit timestamp 2.

        @return: the store and the id of T1
        """
        # x and y are loaded; T1 writes both:
        log: StandInLog = self._new_log()
        store: TransactionalKeyValueStore = TransactionalKeyValueStore(log=log)
        store.bulkload(iter([("x", 1), ("y", 2)]))
        T1: int = store.begin_transaction()
        store.update_object("x", 10, T1)
        store.update_object("y", 20, T1)

        # the forced write of the commit fails, which stops the store:
        log.flush_error = OSError("disk failed")
        with self.assertRaises(LogWriteFailedError):
            store.commit_transaction(T1)
        self.assertTrue(store.stopped)
        self.assertEqual(store.TA_id, 3)
        return store, T1

    def test_a_commit_whose_forced_write_fails_leaves_a_valid_store(self) -> None:
        """A commit whose log record cannot be forced to disk stops the store before it installs any version: the
        transaction still counts as running and holds its work-in-progress versions, so the stopped store passes the
        check."""
        store: TransactionalKeyValueStore
        T1: int
        store, T1 = self._store_stopped_before_installing()

        # T1 is not committed, and x and y still hold its work-in-progress versions:
        self.assertIsNone(store.TD[T1].committed_timestamp)
        self.assertEqual(store.committed_transactions_trace, [])
        for object_id in ["x", "y"]:
            wip: VersionedKeyValueStore.VersionEntry | None = store.key_value_store[
                object_id
            ].wip
            assert wip is not None
            self.assertEqual(wip.start_validity, T1)
        store.consistency_check()

    def test_a_group_whose_forced_write_fails_leaves_a_valid_store(self) -> None:
        """A group commit whose forced write fails stops the store after it installed the versions of the group: its
        transactions count as committed, although their records may not be on disk, and the stopped store passes the
        check.

        T1                          T2
        begin (1)
                                    begin (2)
        update x
                                    update y
        ------- commit_transactions([T1, T2]) -------
        commit (3)
                                    commit (4)
        forced write fails
        """
        # T1 writes x and T2 writes y:
        log: StandInLog = self._new_log()
        store: TransactionalKeyValueStore = TransactionalKeyValueStore(log=log)
        T1: int = store.begin_transaction()
        T2: int = store.begin_transaction()
        store.update_object("x", 10, T1)
        store.update_object("y", 20, T2)

        # the forced write of the group fails after both transactions installed their versions:
        log.flush_error = OSError("disk failed")
        with self.assertRaises(LogWriteFailedError):
            store.commit_transactions([T1, T2])
        self.assertTrue(store.stopped)
        self.assertEqual(store.committed_transactions_trace, [T1, T2])
        store.consistency_check()

    def test_an_installation_stopped_in_the_middle_breaks_inv2(self) -> None:
        """An installation that stops after the first of two objects, e.g. by an interrupt, leaves a stopped store
        that breaks Inv2: the transaction still counts as running, but x holds its committed version, whose commit
        timestamp no committed transaction carries (x also lacks its work-in-progress version, Inv3, which the check
        tests later). A test cannot interrupt an operation at that point, so the state is built by hand: from a store
        stopped before installing, the version of x is installed as the commit does it.
        """
        store: TransactionalKeyValueStore
        T1: int
        store, T1 = self._store_stopped_before_installing()

        # x gets the version of T1 under its commit timestamp 2, y keeps the work-in-progress version:
        entry: VersionedKeyValueStore.KVStoreEntry = store.key_value_store["x"]
        wip: VersionedKeyValueStore.VersionEntry | None = entry.wip
        assert wip is not None
        wip.start_validity = 2
        entry.committed.append(wip)
        entry.wip = None
        self.assertIsNone(store.TD[T1].committed_timestamp)
        with self.assertRaisesRegex(
            AssertionError,
            r"^Inv2 \(versions committed\): object x has a version of no committed writer",
        ):
            store.consistency_check()


def _break_inv2(store: TransactionalKeyValueStore) -> None:
    """Breaks Inv2 in <store>, which holds x: the newest committed version of x gets the counter as its start
    timestamp, which no transaction has received yet.

    @param store: the store
    """
    store.key_value_store["x"].committed[-1].start_validity = store.TA_id


def _broken_store(
    store_class: type[TransactionalKeyValueStore] = TransactionalKeyValueStore,
) -> TransactionalKeyValueStore:
    """Creates a store of <store_class>, loads x into it and breaks Inv2 (see :func:`_break_inv2`).

    @param store_class: the class of the store
    @return: the store
    """
    store: TransactionalKeyValueStore = store_class()
    store.bulkload(iter([("x", 1)]))
    _break_inv2(store)
    return store


def _run_alone(test_class: type[AbstractUnitTest]) -> unittest.TestResult:
    """Runs the method test_store of <test_class> as a test of its own, outside the current test run.

    @param test_class: a test class with the method test_store
    @return: the result of the run, with the failures and errors of the test
    """
    result: unittest.TestResult = unittest.TestResult()
    test_class("test_store").run(result)
    return result


class EndOfTestCheckTest(unittest.TestCase):
    """At the end of every test of :class:`AbstractUnitTest`, the consistency check runs on every MVCC store that the
    test created and that is not stopped, unless the test switched the check off. Each test here defines a small test
    of that class, runs it on its own and looks at its result. This class is a plain test case, so that nothing checks
    stores at the end of its own tests."""

    def test_a_test_that_leaves_a_valid_store_passes(self) -> None:
        """A test whose store is valid at its end, also with a transaction still running, passes; the store gets the
        arguments the test created it with."""

        class ValidStore(AbstractUnitTest):
            """Leaves a valid store under snapshot isolation."""

            def test_store(self) -> None:
                """T1 writes x and commits; then T2 writes x and is still running at the end of the test."""
                # the store keeps the isolation level it was created with:
                store: TransactionalKeyValueStore = TransactionalKeyValueStore(
                    isolation_level="snapshot isolation"
                )
                self.assertEqual(store.isolation_level, "snapshot isolation")
                store.bulkload(iter([("x", 1)]))

                # T1 commits its write, T2 begins after that commit and writes x, too:
                T1: int = store.begin_transaction()
                store.update_object("x", 10, T1)
                store.commit_transaction(T1)
                T2: int = store.begin_transaction()
                store.update_object("x", 20, T2)

        result: unittest.TestResult = _run_alone(ValidStore)
        self.assertEqual((result.testsRun, result.failures, result.errors), (1, [], []))

    def test_a_broken_store_fails_the_test_at_its_end(self) -> None:
        """A test that leaves a broken store fails, although its own body passes: the check at its end reports the
        broken invariant as a failure of the test."""

        class BrokenStore(AbstractUnitTest):
            """Breaks a store and checks nothing itself."""

            def test_store(self) -> None:
                """Leaves a store that breaks Inv2."""
                _broken_store()

        # the test fails once, with the message of the check:
        result: unittest.TestResult = _run_alone(BrokenStore)
        self.assertEqual(
            (result.testsRun, len(result.failures), result.errors), (1, 1, [])
        )
        self.assertIn(
            "AssertionError: Inv2 (versions committed): object x has a version from the future",
            result.failures[0][1],
        )

    def test_a_test_can_switch_the_check_off(self) -> None:
        """A test that sets check_stores_at_end to False, inside the test or as a class attribute, passes with a
        broken store."""

        class SwitchedOffInTheTest(AbstractUnitTest):
            """Switches the check off inside its test."""

            def test_store(self) -> None:
                """Switches the check off and leaves a store that breaks Inv2."""
                self.check_stores_at_end = False
                _broken_store()

        class SwitchedOffForTheClass(AbstractUnitTest):
            """Switches the check off for all of its tests."""

            check_stores_at_end = False

            def test_store(self) -> None:
                """Leaves a store that breaks Inv2."""
                _broken_store()

        test_class: type[AbstractUnitTest]
        for test_class in [SwitchedOffInTheTest, SwitchedOffForTheClass]:
            with self.subTest(test_class=test_class.__name__):
                result: unittest.TestResult = _run_alone(test_class)
                self.assertEqual(
                    (result.testsRun, result.failures, result.errors), (1, [], [])
                )

    def test_a_stopped_store_is_not_checked(self) -> None:
        """A store that a failed log write stopped is not checked at the end of the test, even if it is broken: a
        commit interrupted while it installs its versions may leave a stopped store that breaks an invariant.
        """

        class StoppedBrokenStore(StoppedStoreTest):
            """Uses the store of :class:`StoppedStoreTest` that a failed commit stopped."""

            def test_store(self) -> None:
                """Leaves a stopped store that breaks Inv2."""
                # the commit of T1 fails to force its log record to disk, which stops the store:
                store: TransactionalKeyValueStore
                store, _ = self._store_stopped_before_installing()

                # the stopped store is broken by hand, and the check finds it:
                _break_inv2(store)
                with self.assertRaisesRegex(AssertionError, r"^Inv2 \("):
                    store.consistency_check()

        result: unittest.TestResult = _run_alone(StoppedBrokenStore)
        self.assertEqual((result.testsRun, result.failures, result.errors), (1, [], []))

    def test_an_indexed_store_and_every_further_store_is_checked(self) -> None:
        """A store of a subclass, here the indexed store, is checked at the end of the test, and so is every store
        the test created, not only its first one."""

        class ValidAndBrokenIndexedStore(AbstractUnitTest):
            """Leaves a valid store and a broken indexed store."""

            def test_store(self) -> None:
                """Creates a valid store first and then an indexed store that breaks Inv2."""
                TransactionalKeyValueStore()
                _broken_store(IndexedTransactionalKeyValueStore)

        # the test fails with the message of the check on the indexed store:
        result: unittest.TestResult = _run_alone(ValidAndBrokenIndexedStore)
        self.assertEqual(
            (result.testsRun, len(result.failures), result.errors), (1, 1, [])
        )
        self.assertIn(
            "AssertionError: Inv2 (versions committed): object x has a version from the future",
            result.failures[0][1],
        )

    def test_every_broken_store_is_reported_as_a_failure_of_its_own(self) -> None:
        """A test that leaves two broken stores fails twice, once for each of them, named by the position of the
        store among those the test created; the check of the second store runs although the first one failed.
        """

        class TwoBrokenStores(AbstractUnitTest):
            """Leaves a broken store, a valid one and another broken one."""

            def test_store(self) -> None:
                """Creates the stores 0 and 2, which break Inv2, and the valid store 1 between them."""
                _broken_store()
                TransactionalKeyValueStore()
                _broken_store()

        # the test fails twice, for store 0 and store 2, and not for the valid store 1:
        result: unittest.TestResult = _run_alone(TwoBrokenStores)
        self.assertEqual(
            (result.testsRun, len(result.failures), result.errors), (1, 2, [])
        )
        # the id of a failed subtest is the id of its test followed by the parameters of subTest, e.g.
        # "... (store=0)"; unittest offers no other public way to read them:
        self.assertEqual(
            [test.id().rsplit(" ", 1)[-1] for test, _ in result.failures],
            ["(store=0)", "(store=2)"],
        )

        # each failure carries the message of the check on its store:
        text: str
        for _, text in result.failures:
            self.assertIn(
                "AssertionError: Inv2 (versions committed): object x has a version from the future",
                text,
            )

    def test_the_original_constructor_is_back_after_the_test(self) -> None:
        """During a test, the constructor of the store is replaced by one that records every store; after the test,
        passed or failed, the original constructor is back, so that stores created outside tests are not recorded.
        """
        original_init: Any = TransactionalKeyValueStore.__init__

        class ReplacedConstructor(AbstractUnitTest):
            """Checks that the constructor is replaced during the test and leaves a valid store."""

            def test_store(self) -> None:
                """Creates a store with the replaced constructor."""
                self.assertIsNot(TransactionalKeyValueStore.__init__, original_init)
                TransactionalKeyValueStore()

        class ReplacedConstructorAndBrokenStore(AbstractUnitTest):
            """Checks that the constructor is replaced during the test and leaves a broken store, so that the check at
            the end fails."""

            def test_store(self) -> None:
                """Creates a store with the replaced constructor and breaks Inv2."""
                self.assertIsNot(TransactionalKeyValueStore.__init__, original_init)
                _broken_store()

        # the passed test has no failure, the failed one only the failure of the check at its end; after both, the
        # class has its original constructor again:
        test_class: type[AbstractUnitTest]
        failures: int
        for test_class, failures in [
            (ReplacedConstructor, 0),
            (ReplacedConstructorAndBrokenStore, 1),
        ]:
            with self.subTest(test_class=test_class.__name__):
                result: unittest.TestResult = _run_alone(test_class)
                self.assertEqual(
                    (
                        result.testsRun,
                        ["Inv2 (" in text for _, text in result.failures],
                        result.errors,
                    ),
                    (1, [True] * failures, []),
                )
                self.assertIs(TransactionalKeyValueStore.__init__, original_init)


if __name__ == "__main__":
    unittest.main()
