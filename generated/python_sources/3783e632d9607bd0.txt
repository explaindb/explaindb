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

# Test modules use self-documenting method/class names, so pylint's naming and
# docstring checks are relaxed here.
# pylint: disable=invalid-name,missing-class-docstring,missing-function-docstring
"""Tests for the reads of one table (by id prefix) and of one object in the transactional stores."""

import unittest
from collections.abc import Iterator
from typing import Any

from system.query_processing.expressions import Column, Eq, Lt
from system.query_processing.predicates import WHERE_Clause
from system.stores.IndexedMVCC import IndexedTransactionalKeyValueStore
from system.stores.keys import object_id, table_prefix
from system.stores.MVCC import (
    DuplicateKeyError,
    TransactionAbortedException,
    TransactionalKeyValueStore,
)
from system.tests.abstract_unit_test import AbstractUnitTest

# the transactional store classes the tests run on (the indexed store must behave like its base class here):
STORE_CLASSES: list[type[TransactionalKeyValueStore]] = [
    TransactionalKeyValueStore,
    IndexedTransactionalKeyValueStore,
]

# the two validation methods of the store: method 1 (brute force) and method 2 (write sets):
VALIDATION_METHODS: list[bool] = [False, True]

# the prefixes of the two tables of the tests, and the ids of their rows:
PART: str = table_prefix("tpch", "part")
ORDERS: str = table_prefix("tpch", "orders")
PART_1: str = object_id("tpch", "part", (1,))
PART_2: str = object_id("tpch", "part", (2,))
PART_12: str = object_id("tpch", "part", (12,))
ORDERS_1: str = object_id("tpch", "orders", (1,))


def all_stores() -> Iterator[tuple[str, bool]]:
    """Yields every combination of store class and validation method the tests run on.

    :return: pairs of the name of a class of STORE_CLASSES and whether the store uses brute force validation.
    """
    for store_class in STORE_CLASSES:
        for use_brute_force_validation in VALIDATION_METHODS:
            yield store_class.__name__, use_brute_force_validation


def new_store(
    store_class_name: str, use_brute_force_validation: bool, with_orders: bool = True
) -> TransactionalKeyValueStore:
    """Create a store holding the part rows 1, 2 and 12 (columns p_size, p_tags) and, unless <with_orders> is False,
    the orders row 1 (column o_total only).

    :param store_class_name: The name of the store class, one of STORE_CLASSES.
    :param use_brute_force_validation: Whether the store uses validation method 1 instead of method 2.
    :param with_orders: Whether the store holds the orders row as well.
    :return: The store, before its first transaction.
    """
    store_class: type[TransactionalKeyValueStore] = next(
        c for c in STORE_CLASSES if c.__name__ == store_class_name
    )
    store: TransactionalKeyValueStore = store_class(
        use_brute_force_validation=use_brute_force_validation
    )
    store.put(PART_1, {"p_size": 5, "p_tags": ["small"]})
    store.put(PART_2, {"p_size": 20, "p_tags": []})
    store.put(PART_12, {"p_size": 7, "p_tags": []})
    if with_orders:
        store.put(ORDERS_1, {"o_total": 100})
    return store


def new_autocommit_store(
    store_class_name: str, use_brute_force_validation: bool
) -> TransactionalKeyValueStore:
    """Create a store with autocommit, holding the part rows 1, 2 and 12 and the orders row 1 of :func:`new_store`,
    each inserted by a transaction of its own.

    :param store_class_name: The name of the store class, one of STORE_CLASSES.
    :param use_brute_force_validation: Whether the store uses validation method 1 instead of method 2.
    :return: The store, with no transaction open.
    """
    store_class: type[TransactionalKeyValueStore] = next(
        c for c in STORE_CLASSES if c.__name__ == store_class_name
    )
    store: TransactionalKeyValueStore = store_class(
        use_brute_force_validation=use_brute_force_validation, autocommit=True
    )
    store.put(PART_1, {"p_size": 5, "p_tags": ["small"]})
    store.put(PART_2, {"p_size": 20, "p_tags": []})
    store.put(PART_12, {"p_size": 7, "p_tags": []})
    store.put(ORDERS_1, {"o_total": 100})
    return store


def open_transactions(store: TransactionalKeyValueStore) -> set[int]:
    """Returns the ids of the transactions of <store> that have begun and have neither committed nor aborted.

    :param store: The store to inspect.
    :return: The ids of the open transactions.
    """
    return {
        TA_id for TA_id, entry in store.TD.items() if entry.committed_timestamp is None
    }


class ReadObjectsWithPrefixTest(unittest.TestCase):
    """read_objects with a table prefix reads only the rows of that table, and its validation looks only at them."""

    def test_prefix_returns_only_rows_of_the_table(self) -> None:
        """A read with the prefix of part returns the three part rows, a read with the empty prefix all four rows.

        Would fail if the prefix were ignored, or if the part row 12 were missed or the orders row returned.
        """
        for store_class_name, brute in all_stores():
            with self.subTest(store=store_class_name, brute_force=brute):
                store: TransactionalKeyValueStore = new_store(store_class_name, brute)
                ta: int = store.begin_transaction()

                # the read of part returns the part rows only:
                self.assertEqual(
                    sorted(key for key, _ in store.read_objects(ta, prefix=PART)),
                    sorted([PART_1, PART_2, PART_12]),
                )

                # the read with the empty prefix returns every row:
                self.assertEqual(
                    sorted(key for key, _ in store.read_objects(ta)),
                    sorted([PART_1, PART_2, PART_12, ORDERS_1]),
                )
                store.commit_transaction(ta)

    def test_predicate_is_not_evaluated_on_rows_of_another_table(self) -> None:
        """A predicate on the column p_size of part, read with the prefix of part, returns the matching part rows,
        although the orders row has no column p_size.

        Would fail if the predicate were evaluated on the orders row before the prefix was checked (KeyError).
        """
        for store_class_name, brute in all_stores():
            with self.subTest(store=store_class_name, brute_force=brute):
                store: TransactionalKeyValueStore = new_store(store_class_name, brute)
                ta: int = store.begin_transaction()

                # p_size < 10 matches part rows 1 and 12:
                result: list[tuple[str, Any]] = store.read_objects(
                    ta, Lt(Column("p_size"), 10), prefix=PART
                )
                self.assertEqual(
                    sorted(key for key, _ in result), sorted([PART_1, PART_12])
                )
                store.commit_transaction(ta)

    def test_read_through_an_index_keeps_to_the_prefix(self) -> None:
        """A read of ``a == 1`` through an equality index returns only the rows of the table of the prefix.

        Would fail if the candidates of the index were not filtered by the prefix, so that the row of the other table
        with a = 1 were returned too.
        """
        for brute in VALIDATION_METHODS:
            with self.subTest(brute_force=brute):
                # rows with a = 1 in two tables, and an index on a:
                store: IndexedTransactionalKeyValueStore = (
                    IndexedTransactionalKeyValueStore(use_brute_force_validation=brute)
                )
                store.create_index("a_idx", "a", "=")
                store.put(PART_1, AbstractUnitTest.Stuff(1, 1))
                store.put(PART_2, AbstractUnitTest.Stuff(2, 2))
                store.put(ORDERS_1, AbstractUnitTest.Stuff(1, 3))

                # the read of part through the index returns part row 1 only:
                ta: int = store.begin_transaction()
                self.assertEqual(
                    store.read_objects(ta, WHERE_Clause("a", "==", 1), prefix=PART),
                    [(PART_1, AbstractUnitTest.Stuff(1, 1))],
                )
                store.commit_transaction(ta)

    def test_read_through_an_index_whose_candidates_are_all_in_other_tables(
        self,
    ) -> None:
        """A read of ``a == 2`` through an equality index with the prefix of orders returns no row, as the only row
        with a = 2 is a part row.

        Would fail if the rows the index names were returned without checking their prefix.
        """
        for brute in VALIDATION_METHODS:
            with self.subTest(brute_force=brute):
                # an index on a; the only row with a = 2 is part row 2:
                store: IndexedTransactionalKeyValueStore = (
                    IndexedTransactionalKeyValueStore(use_brute_force_validation=brute)
                )
                store.create_index("a_idx", "a", "=")
                store.put(PART_2, AbstractUnitTest.Stuff(2, 2))
                store.put(ORDERS_1, AbstractUnitTest.Stuff(1, 3))

                # the read of orders through the index finds nothing:
                ta: int = store.begin_transaction()
                self.assertEqual(
                    store.read_objects(ta, WHERE_Clause("a", "==", 2), prefix=ORDERS),
                    [],
                )
                store.commit_transaction(ta)

    def test_validation_of_a_read_through_an_index_keeps_to_the_prefix(
        self,
    ) -> None:
        """A writing reader of part through an equality index on a commits if another transaction committed a
        matching row of orders meanwhile, and aborts if it committed a matching row of part.

        T1                                  T2
        begin
                                            begin
        read part: a == 1 (via index)
                                            insert orders 2 or part 3 with a = 1
                                            commit
        update part 2
        commit -> succeeds for orders 2, aborted for part 3

        Would fail if the validation of a read through the index, by checksum (method 1) or by write sets
        (method 2), looked at rows outside the prefix, or skipped the rows inside it.
        """
        orders_2: str = object_id("tpch", "orders", (2,))
        part_3: str = object_id("tpch", "part", (3,))
        inserted: str
        for brute in VALIDATION_METHODS:
            for inserted in [orders_2, part_3]:
                with self.subTest(brute_force=brute, inserted=inserted):
                    # rows with a = 1 in both tables, and an index on a:
                    store: IndexedTransactionalKeyValueStore = (
                        IndexedTransactionalKeyValueStore(
                            use_brute_force_validation=brute
                        )
                    )
                    store.create_index("a_idx", "a", "=")
                    store.put(PART_1, AbstractUnitTest.Stuff(1, 1))
                    store.put(PART_2, AbstractUnitTest.Stuff(2, 2))
                    store.put(ORDERS_1, AbstractUnitTest.Stuff(1, 3))
                    t1: int = store.begin_transaction()
                    t2: int = store.begin_transaction()

                    # T1 reads the part rows with a = 1 through the index:
                    self.assertEqual(
                        store.read_objects(t1, WHERE_Clause("a", "==", 1), prefix=PART),
                        [(PART_1, AbstractUnitTest.Stuff(1, 1))],
                    )

                    # T2 inserts a row with a = 1 and commits:
                    store.insert_object(inserted, AbstractUnitTest.Stuff(1, 4), t2)
                    store.commit_transaction(t2)

                    # T1 writes; it aborts only if the new row is a part row:
                    store.update_object(PART_2, AbstractUnitTest.Stuff(2, 5), t1)
                    if inserted == part_3:
                        with self.assertRaises(TransactionAbortedException):
                            store.commit_transaction(t1)
                        self.assertNotIn(t1, store.TD)
                    else:
                        store.commit_transaction(t1)
                        self.assertIsNotNone(store.TD[t1].committed_timestamp)

    def test_concurrent_commit_of_a_matching_row_of_a_similar_table_does_not_abort(
        self,
    ) -> None:
        """A writing reader of part, without a predicate or with p_size < 10, commits although another transaction
        committed a row of partsupp with p_size 1 meanwhile, which would match both reads.

        T1                                  T2
        begin
                                            begin
        read part: all, or p_size < 10
                                            insert partsupp (1, 2) = {p_size: 1}
                                            commit
        update part 2
        commit -> succeeds

        Would fail if the validation compared ids with the table name only (``tpch/part``) instead of the prefix
        ending with ``/``, so that the rows of partsupp counted as rows of part.
        """
        partsupp_1_2: str = object_id("tpch", "partsupp", (1, 2))
        where: Any
        for store_class_name, brute in all_stores():
            for where in [None, Lt(Column("p_size"), 10)]:
                with self.subTest(
                    store=store_class_name, brute_force=brute, where=where
                ):
                    store: TransactionalKeyValueStore = new_store(
                        store_class_name, brute
                    )
                    t1: int = store.begin_transaction()
                    t2: int = store.begin_transaction()

                    # T1 reads part; T2 inserts a partsupp row that the read would match, and commits:
                    store.read_objects(t1, where, prefix=PART)
                    store.insert_object(partsupp_1_2, {"p_size": 1, "p_tags": []}, t2)
                    store.commit_transaction(t2)

                    # T1 writes and commits:
                    store.update_object(PART_2, {"p_size": 21, "p_tags": []}, t1)
                    store.commit_transaction(t1)
                    self.assertIsNotNone(store.TD[t1].committed_timestamp)

    def test_concurrent_commit_to_another_table_does_not_abort(self) -> None:
        """A reader of part with a predicate commits although another transaction inserted a row into orders and
        committed meanwhile.

        T1                                  T2
        begin
                                            begin
        read part: p_size < 10
                                            insert orders 2 = {o_total: 5}
                                            commit
        update part 2
        commit -> succeeds

        Would fail if the validation looked at rows outside the prefix of the read: the orders row has no p_size,
        and a validation that evaluated the predicate on it would abort T1.
        """
        for store_class_name, brute in all_stores():
            with self.subTest(store=store_class_name, brute_force=brute):
                store: TransactionalKeyValueStore = new_store(store_class_name, brute)
                t1: int = store.begin_transaction()
                t2: int = store.begin_transaction()

                # T1 reads the small parts:
                store.read_objects(t1, Lt(Column("p_size"), 10), prefix=PART)

                # T2 inserts an orders row and commits:
                orders_2: str = object_id("tpch", "orders", (2,))
                store.insert_object(orders_2, {"o_total": 5}, t2)
                store.commit_transaction(t2)

                # T1 writes, is validated and commits:
                store.update_object(PART_2, {"p_size": 21, "p_tags": []}, t1)
                store.commit_transaction(t1)

                # both writes are visible to a later transaction:
                t3: int = store.begin_transaction()
                self.assertEqual(store.read_object(t3, orders_2), {"o_total": 5})
                self.assertEqual(
                    store.read_object(t3, PART_2), {"p_size": 21, "p_tags": []}
                )
                store.commit_transaction(t3)

    def test_phantom_in_the_same_table_aborts(self) -> None:
        """A reader of part with a predicate aborts if another transaction inserted a matching part row and
        committed meanwhile.

        T1                                  T2
        begin
                                            begin
        read part: p_size < 10
                                            insert part 3 = {p_size: 1}
                                            commit
        update part 2
        commit -> aborted

        Would fail if the prefix check in the validation also skipped rows of the table read.
        """
        for store_class_name, brute in all_stores():
            with self.subTest(store=store_class_name, brute_force=brute):
                store: TransactionalKeyValueStore = new_store(store_class_name, brute)
                t1: int = store.begin_transaction()
                t2: int = store.begin_transaction()

                # T1 reads the small parts:
                store.read_objects(t1, Lt(Column("p_size"), 10), prefix=PART)

                # T2 inserts a small part and commits (a phantom for T1):
                store.insert_object(
                    object_id("tpch", "part", (3,)), {"p_size": 1, "p_tags": []}, t2
                )
                store.commit_transaction(t2)

                # T1 writes and fails the validation:
                store.update_object(PART_2, {"p_size": 21, "p_tags": []}, t1)
                with self.assertRaises(TransactionAbortedException):
                    store.commit_transaction(t1)

    def test_non_str_prefix_is_refused_before_any_read(self) -> None:
        """read_objects with a prefix that is no str raises TypeError, records no read and, under autocommit with the
        transaction id None, begins no transaction.

        Would fail if a prefix such as None or bytes reached ``str.startswith``, which raises only once a row is
        read, or if the refused read left a read-set entry or an open transaction behind.
        """
        bad_prefix: Any
        for store_class_name, brute in all_stores():
            for bad_prefix in [None, b"tpch/part/", 1]:
                with self.subTest(
                    store=store_class_name, brute_force=brute, prefix=bad_prefix
                ):
                    store: TransactionalKeyValueStore = new_store(
                        store_class_name, brute
                    )

                    # in a transaction: refused, and the read set stays empty:
                    ta: int = store.begin_transaction()
                    with self.assertRaisesRegex(TypeError, "a prefix is a str"):
                        store.read_objects(ta, prefix=bad_prefix)
                    self.assertEqual(store.TD[ta].read_clauses, set())
                    store.commit_transaction(ta)

                    # under autocommit without a transaction id: refused before a transaction begins:
                    autocommit_store: TransactionalKeyValueStore = new_autocommit_store(
                        store_class_name, brute
                    )
                    counter: int = autocommit_store.TA_id
                    with self.assertRaisesRegex(TypeError, "a prefix is a str"):
                        autocommit_store.read_objects(None, prefix=bad_prefix)
                    self.assertEqual(autocommit_store.TA_id, counter)

    def test_autocommit_read_keeps_to_the_prefix(self) -> None:
        """Under autocommit, read_objects with the transaction id None and the prefix of part returns only part rows.

        Would fail if the read in a transaction of its own dropped the prefix and returned the orders row as well.
        """
        for store_class_name, brute in all_stores():
            with self.subTest(store=store_class_name, brute_force=brute):
                store: TransactionalKeyValueStore = new_autocommit_store(
                    store_class_name, brute
                )
                self.assertEqual(
                    sorted(key for key, _ in store.read_objects(None, prefix=PART)),
                    sorted([PART_1, PART_2, PART_12]),
                )
                self.assertEqual(open_transactions(store), set())


class ReadObjectTest(unittest.TestCase):
    """read_object reads one row by its id and is validated against concurrent changes of that row."""

    def test_returns_a_deep_copy_or_none(self) -> None:
        """read_object returns the row of an id as a deep copy, and None for an id without a row.

        Would fail if read_object handed out the stored version, so that changing the list of the returned row
        changed the store, or if an absent id raised instead of returning None.
        """
        for store_class_name, brute in all_stores():
            with self.subTest(store=store_class_name, brute_force=brute):
                store: TransactionalKeyValueStore = new_store(store_class_name, brute)
                ta: int = store.begin_transaction()

                # change the returned row in place, a column and the content of its list:
                row: Any = store.read_object(ta, PART_1)
                self.assertEqual(row, {"p_size": 5, "p_tags": ["small"]})
                row["p_size"] = 99
                row["p_tags"].append("changed")

                # the next read still returns the row as it was put; an absent id gives None:
                self.assertEqual(
                    store.read_object(ta, PART_1), {"p_size": 5, "p_tags": ["small"]}
                )
                self.assertIsNone(
                    store.read_object(ta, object_id("tpch", "part", (4,)))
                )
                store.commit_transaction(ta)

    def test_concurrent_update_of_the_read_row_aborts(self) -> None:
        """A transaction that read a row with read_object and wrote aborts if another transaction updated that row
        and committed meanwhile.

        T1                                  T2
        begin
                                            begin
        read part 1
                                            update part 1
                                            commit
        update part 2
        commit -> aborted

        Would fail if the ids read by read_object were not validated.
        """
        for store_class_name, brute in all_stores():
            with self.subTest(store=store_class_name, brute_force=brute):
                store: TransactionalKeyValueStore = new_store(store_class_name, brute)
                t1: int = store.begin_transaction()
                t2: int = store.begin_transaction()

                # T1 reads part 1; T2 updates it and commits:
                store.read_object(t1, PART_1)
                store.update_object(PART_1, {"p_size": 6, "p_tags": []}, t2)
                store.commit_transaction(t2)

                # T1 writes another row and fails the validation:
                store.update_object(PART_2, {"p_size": 21, "p_tags": []}, t1)
                with self.assertRaises(TransactionAbortedException):
                    store.commit_transaction(t1)

    def test_concurrent_update_of_another_row_does_not_abort(self) -> None:
        """A transaction that read a row with read_object and wrote commits if another transaction updated only a
        different row meanwhile.

        T1                                  T2
        begin
                                            begin
        read part 1
                                            update part 12
                                            commit
        update part 2
        commit -> succeeds

        Would fail if the validation of read ids aborted on any concurrent commit instead of comparing the rows read.
        """
        for store_class_name, brute in all_stores():
            with self.subTest(store=store_class_name, brute_force=brute):
                store: TransactionalKeyValueStore = new_store(store_class_name, brute)
                t1: int = store.begin_transaction()
                t2: int = store.begin_transaction()

                # T1 reads part 1; T2 updates part 12 and commits:
                store.read_object(t1, PART_1)
                store.update_object(PART_12, {"p_size": 8, "p_tags": []}, t2)
                store.commit_transaction(t2)

                # T1 writes and commits:
                store.update_object(PART_2, {"p_size": 21, "p_tags": []}, t1)
                store.commit_transaction(t1)

    def test_own_uncommitted_write_is_returned_and_not_recorded(self) -> None:
        """read_object of a row the transaction wrote itself returns its own write (the update, or None after a
        delete) and records no read, so the transaction commits although another transaction changed that row
        after it began.

        T1                                  T2
        begin
                                            begin
                                            update part 1
                                            commit
        update or delete part 1 (blind)
        read part 1 -> own write
        commit -> succeeds

        Would fail if a read answered by the transaction's own write were recorded as a read of the store: the
        validation would then compare part 1 in the snapshot of T1 with the version of T2 and abort T1 for a value it
        never read from the store.
        """
        own_write: str
        for store_class_name, brute in all_stores():
            for own_write in ["update", "delete"]:
                with self.subTest(
                    store=store_class_name, brute_force=brute, own_write=own_write
                ):
                    store: TransactionalKeyValueStore = new_store(
                        store_class_name, brute
                    )
                    t1: int = store.begin_transaction()
                    t2: int = store.begin_transaction()

                    # T2 updates part 1 and commits after T1 began:
                    store.update_object(PART_1, {"p_size": 6, "p_tags": []}, t2)
                    store.commit_transaction(t2)

                    # T1 writes part 1 without reading it first, then reads its own write back:
                    if own_write == "update":
                        store.update_object(PART_1, {"p_size": 7, "p_tags": []}, t1)
                        self.assertEqual(
                            store.read_object(t1, PART_1), {"p_size": 7, "p_tags": []}
                        )
                    else:
                        store.delete_object(PART_1, t1)
                        self.assertIsNone(store.read_object(t1, PART_1))
                    self.assertEqual(store.TD[t1].read_ids, set())

                    # T1 commits, and its write is the newest version of part 1:
                    store.commit_transaction(t1)
                    t3: int = store.begin_transaction()
                    self.assertEqual(
                        store.read_object(t3, PART_1),
                        (
                            {"p_size": 7, "p_tags": []}
                            if own_write == "update"
                            else None
                        ),
                    )
                    store.commit_transaction(t3)

    def test_concurrent_insert_of_an_id_read_as_absent(self) -> None:
        """A transaction that read an id as absent and wrote aborts if another transaction inserted that id and
        committed meanwhile; a transaction that only read commits.

        T1                                  T2
        begin
                                            begin
        read part 4 -> None
                                            insert part 4
                                            commit
        update part 2 (only if writing)
        commit -> aborted if writing, else succeeds

        Would fail if the validation of read ids skipped ids without a version in the snapshot of T1, or if it
        validated read-only transactions as well.
        """
        writes: bool
        for store_class_name, brute in all_stores():
            for writes in [True, False]:
                with self.subTest(
                    store=store_class_name, brute_force=brute, writes=writes
                ):
                    store: TransactionalKeyValueStore = new_store(
                        store_class_name, brute
                    )
                    part_4: str = object_id("tpch", "part", (4,))
                    t1: int = store.begin_transaction()
                    t2: int = store.begin_transaction()

                    # T1 finds part 4 absent; T2 inserts it and commits:
                    self.assertIsNone(store.read_object(t1, part_4))
                    store.insert_object(part_4, {"p_size": 1, "p_tags": []}, t2)
                    store.commit_transaction(t2)

                    # T1 aborts only if it wrote something:
                    if writes:
                        store.update_object(PART_2, {"p_size": 21, "p_tags": []}, t1)
                        with self.assertRaises(TransactionAbortedException):
                            store.commit_transaction(t1)
                        self.assertNotIn(t1, store.TD)
                    else:
                        store.commit_transaction(t1)
                        self.assertIsNotNone(store.TD[t1].committed_timestamp)

    def test_concurrent_update_to_an_equal_row_does_not_abort(self) -> None:
        """A transaction that read a row with read_object and wrote commits if another transaction replaced that row
        by an equal one and committed meanwhile.

        T1                                  T2
        begin
                                            begin
        read part 1
                                            update part 1 to an equal row
                                            commit
        update part 2
        commit -> succeeds

        Would fail if the validation compared the versions only by identity (``is``) instead of with ``==``.
        """
        for store_class_name, brute in all_stores():
            with self.subTest(store=store_class_name, brute_force=brute):
                store: TransactionalKeyValueStore = new_store(store_class_name, brute)
                t1: int = store.begin_transaction()
                t2: int = store.begin_transaction()

                # T1 reads part 1; T2 writes a new but equal row and commits:
                store.read_object(t1, PART_1)
                store.update_object(PART_1, {"p_size": 5, "p_tags": ["small"]}, t2)
                store.commit_transaction(t2)

                # T1 writes and commits:
                store.update_object(PART_2, {"p_size": 21, "p_tags": []}, t1)
                store.commit_transaction(t1)
                self.assertIsNotNone(store.TD[t1].committed_timestamp)

    def test_unknown_or_ended_transaction_is_refused(self) -> None:
        """read_object and insert_object raise RuntimeError for a transaction id that never began, that committed or
        that aborted.

        Would fail if a committed transaction could still read or insert, or if an unknown id raised KeyError, which
        a caller of insert_object could not tell from DuplicateKeyError.
        """
        for store_class_name, brute in all_stores():
            with self.subTest(store=store_class_name, brute_force=brute):
                store: TransactionalKeyValueStore = new_store(store_class_name, brute)
                part_4: str = object_id("tpch", "part", (4,))

                # one committed and one aborted transaction, and an id that never began:
                committed: int = store.begin_transaction()
                store.commit_transaction(committed)
                aborted: int = store.begin_transaction()
                store.abort_transaction(aborted)
                unknown: int = 999

                # each is refused by both methods, and part 4 stays absent:
                for ta, message in [
                    (committed, "committed already"),
                    (aborted, "not found"),
                    (unknown, "not found"),
                ]:
                    with self.assertRaisesRegex(RuntimeError, message):
                        store.read_object(ta, PART_1)
                    with self.assertRaisesRegex(RuntimeError, message):
                        store.insert_object(part_4, {"p_size": 1, "p_tags": []}, ta)
                t_last: int = store.begin_transaction()
                self.assertIsNone(store.read_object(t_last, part_4))
                store.commit_transaction(t_last)

    def test_non_str_object_id_is_refused_before_anything_is_recorded(self) -> None:
        """read_object and insert_object with an object id that is no str raise TypeError, record no read and write
        nothing; the transaction stays open and can commit.

        Would fail if an id such as bytes or an int were looked up and recorded in the read ids, or inserted as a
        row that no table prefix can ever find.
        """
        bad_id: Any
        for store_class_name, brute in all_stores():
            for bad_id in [None, b"tpch/part/1/", 1, ("tpch", "part", 1)]:
                with self.subTest(
                    store=store_class_name, brute_force=brute, object_id=bad_id
                ):
                    store: TransactionalKeyValueStore = new_store(
                        store_class_name, brute
                    )
                    ta: int = store.begin_transaction()

                    # both calls are refused:
                    with self.assertRaisesRegex(TypeError, "an object id is a str"):
                        store.read_object(ta, bad_id)
                    with self.assertRaisesRegex(TypeError, "an object id is a str"):
                        store.insert_object(bad_id, {"p_size": 1, "p_tags": []}, ta)

                    # nothing was recorded or written, and the transaction commits:
                    self.assertEqual(store.TD[ta].read_ids, set())
                    self.assertEqual(store.TD[ta].write_set, set())
                    self.assertNotIn(bad_id, store.key_value_store)
                    store.commit_transaction(ta)
                    self.assertIsNotNone(store.TD[ta].committed_timestamp)


class WithoutTransactionIdTest(unittest.TestCase):
    """read_object and insert_object with the transaction id None need autocommit and then run on their own."""

    def test_autocommit_runs_each_call_in_a_transaction_of_its_own(self) -> None:
        """Under autocommit, read_object and insert_object with the transaction id None each begin and commit a
        transaction; a refused insert leaves none open.

        Would fail if None reached the transaction dictionary, or if a DuplicateKeyError left the transaction of the
        refused insert open.
        """
        for store_class_name, brute in all_stores():
            with self.subTest(store=store_class_name, brute_force=brute):
                store: TransactionalKeyValueStore = new_autocommit_store(
                    store_class_name, brute
                )
                part_4: str = object_id("tpch", "part", (4,))

                # read_object runs in a transaction of its own, which uses up counter values and is not left open:
                counter: int = store.TA_id
                self.assertEqual(
                    store.read_object(None, PART_1), {"p_size": 5, "p_tags": ["small"]}
                )
                self.assertGreater(store.TA_id, counter)
                self.assertEqual(open_transactions(store), set())
                self.assertIsNone(store.read_object(None, part_4))

                # insert_object commits the row, so a later transaction sees it:
                store.insert_object(part_4, {"p_size": 1, "p_tags": []}, None)
                self.assertEqual(open_transactions(store), set())
                ta: int = store.begin_transaction()
                self.assertEqual(
                    store.read_object(ta, part_4), {"p_size": 1, "p_tags": []}
                )
                store.commit_transaction(ta)

                # a second insert of part 4 is refused and leaves no transaction open:
                with self.assertRaises(DuplicateKeyError):
                    store.insert_object(part_4, {"p_size": 2, "p_tags": []}, None)
                self.assertEqual(open_transactions(store), set())
                self.assertEqual(
                    store.read_object(None, part_4), {"p_size": 1, "p_tags": []}
                )

    def test_autocommit_put_and_bulkload_insert_rows(self) -> None:
        """Under autocommit, put and bulkload insert rows that a later read_object returns, and refuse an id that
        exists with DuplicateKeyError; a refused bulkload inserts none of its rows.

        Would fail if put or bulkload under autocommit overwrote an existing row instead of inserting through
        insert_object, or if a refused bulkload kept the rows before the duplicate.
        """
        for store_class_name, brute in all_stores():
            with self.subTest(store=store_class_name, brute_force=brute):
                store: TransactionalKeyValueStore = new_autocommit_store(
                    store_class_name, brute
                )
                part_3: str = object_id("tpch", "part", (3,))
                part_4: str = object_id("tpch", "part", (4,))
                part_5: str = object_id("tpch", "part", (5,))

                # put and bulkload insert new rows:
                store.put(part_3, {"p_size": 3, "p_tags": []})
                store.bulkload(iter([(part_4, {"p_size": 4, "p_tags": []})]))
                self.assertEqual(
                    store.read_object(None, part_3), {"p_size": 3, "p_tags": []}
                )
                self.assertEqual(
                    store.read_object(None, part_4), {"p_size": 4, "p_tags": []}
                )

                # a put of an existing id is refused and keeps the row:
                with self.assertRaises(DuplicateKeyError):
                    store.put(PART_1, {"p_size": 9, "p_tags": []})
                self.assertEqual(
                    store.read_object(None, PART_1), {"p_size": 5, "p_tags": ["small"]}
                )

                # a bulkload with an existing id is refused and inserts none of its rows:
                with self.assertRaises(DuplicateKeyError):
                    store.bulkload(
                        iter(
                            [
                                (part_5, {"p_size": 5, "p_tags": []}),
                                (PART_2, {"p_size": 9, "p_tags": []}),
                            ]
                        )
                    )
                self.assertIsNone(store.read_object(None, part_5))
                self.assertEqual(
                    store.read_object(None, PART_2), {"p_size": 20, "p_tags": []}
                )
                self.assertEqual(open_transactions(store), set())

    def test_without_autocommit_none_is_refused(self) -> None:
        """Without autocommit, read_object and insert_object with the transaction id None raise RuntimeError and
        begin no transaction.

        Would fail if a call without a transaction id read or wrote outside of any transaction.
        """
        for store_class_name, brute in all_stores():
            with self.subTest(store=store_class_name, brute_force=brute):
                store: TransactionalKeyValueStore = new_store(store_class_name, brute)
                counter: int = store.TA_id

                # both calls are refused at once:
                with self.assertRaisesRegex(
                    RuntimeError,
                    "^read_object without a transaction id needs autocommit=True$",
                ):
                    store.read_object(None, PART_1)
                with self.assertRaisesRegex(
                    RuntimeError,
                    "^insert_object without a transaction id needs autocommit=True$",
                ):
                    store.insert_object(
                        object_id("tpch", "part", (4,)), {"p_size": 1}, None
                    )

                # no transaction began, and part 4 was not inserted:
                self.assertEqual(store.TA_id, counter)
                self.assertNotIn(object_id("tpch", "part", (4,)), store.key_value_store)


class InsertObjectTest(unittest.TestCase):
    """insert_object refuses a key that exists, also when the other insert ran concurrently."""

    def test_second_insert_in_a_later_transaction_raises(self) -> None:
        """Inserting an id that a committed transaction inserted raises DuplicateKeyError, a KeyError, and leaves
        the row as it was.

        Would fail if insert_object overwrote an existing row instead of refusing it.
        """
        for store_class_name, brute in all_stores():
            with self.subTest(store=store_class_name, brute_force=brute):
                store: TransactionalKeyValueStore = new_store(store_class_name, brute)
                part_3: str = object_id("tpch", "part", (3,))

                # T1 inserts part 3 and commits:
                t1: int = store.begin_transaction()
                store.insert_object(part_3, {"p_size": 1, "p_tags": []}, t1)
                store.commit_transaction(t1)

                # T2 inserts part 3 again and is refused:
                t2: int = store.begin_transaction()
                with self.assertRaises(DuplicateKeyError) as raised:
                    store.insert_object(part_3, {"p_size": 2, "p_tags": []}, t2)
                self.assertIsInstance(raised.exception, KeyError)
                self.assertEqual(
                    store.read_object(t2, part_3), {"p_size": 1, "p_tags": []}
                )
                store.commit_transaction(t2)

    def test_concurrent_inserts_of_one_key_cannot_both_commit(self) -> None:
        """Of two concurrent transactions inserting the same id, the second one aborts at its commit.

        T1                                  T2
        begin
                                            begin
        insert part 3 = {p_size: 1}
        commit
                                            insert part 3 = {p_size: 2}
                                            commit -> aborted

        Would fail if insert_object did not record the id it found absent, so that T2, whose snapshot has no part 3,
        overwrote the row of T1.
        """
        for store_class_name, brute in all_stores():
            with self.subTest(store=store_class_name, brute_force=brute):
                store: TransactionalKeyValueStore = new_store(store_class_name, brute)
                part_3: str = object_id("tpch", "part", (3,))
                t1: int = store.begin_transaction()
                t2: int = store.begin_transaction()

                # T1 inserts part 3 and commits:
                store.insert_object(part_3, {"p_size": 1, "p_tags": []}, t1)
                store.commit_transaction(t1)

                # T2 does not see part 3, so its insert passes, but its commit fails:
                store.insert_object(part_3, {"p_size": 2, "p_tags": []}, t2)
                with self.assertRaises(TransactionAbortedException):
                    store.commit_transaction(t2)

                # the row of T1 stays:
                t3: int = store.begin_transaction()
                self.assertEqual(
                    store.read_object(t3, part_3), {"p_size": 1, "p_tags": []}
                )
                store.commit_transaction(t3)

    def test_insert_of_a_key_another_open_transaction_inserted_aborts(self) -> None:
        """Of two transactions inserting the same id, the second one aborts at its insert while the first one has
        not committed yet; the first one commits.

        T1                                  T2
        begin
                                            begin
        insert part 3 = {p_size: 1}
                                            insert part 3 = {p_size: 2} -> aborted
        commit -> succeeds

        Would fail if insert_object, which finds part 3 absent in the snapshot of T2, overwrote the
        work-in-progress version of T1 instead of aborting T2.
        """
        for store_class_name, brute in all_stores():
            with self.subTest(store=store_class_name, brute_force=brute):
                store: TransactionalKeyValueStore = new_store(store_class_name, brute)
                part_3: str = object_id("tpch", "part", (3,))
                t1: int = store.begin_transaction()
                t2: int = store.begin_transaction()

                # T1 inserts part 3; T2's insert of part 3 meets T1's work-in-progress version and aborts T2:
                store.insert_object(part_3, {"p_size": 1, "p_tags": []}, t1)
                with self.assertRaises(TransactionAbortedException):
                    store.insert_object(part_3, {"p_size": 2, "p_tags": []}, t2)
                self.assertNotIn(t2, store.TD)

                # T1 commits, and its row is the one a later transaction reads:
                store.commit_transaction(t1)
                t3: int = store.begin_transaction()
                self.assertEqual(
                    store.read_object(t3, part_3), {"p_size": 1, "p_tags": []}
                )
                store.commit_transaction(t3)

    def test_second_insert_in_the_same_transaction_raises(self) -> None:
        """Inserting an id twice in one transaction raises DuplicateKeyError on the second insert, which keeps the
        first row; the transaction can still commit.

        Would fail if insert_object looked only at the snapshot and not at the transaction's own writes, so that the
        second insert overwrote the first one.
        """
        for store_class_name, brute in all_stores():
            with self.subTest(store=store_class_name, brute_force=brute):
                store: TransactionalKeyValueStore = new_store(store_class_name, brute)
                part_3: str = object_id("tpch", "part", (3,))
                ta: int = store.begin_transaction()

                # the first insert passes, the second one is refused:
                store.insert_object(part_3, {"p_size": 1, "p_tags": []}, ta)
                with self.assertRaises(DuplicateKeyError):
                    store.insert_object(part_3, {"p_size": 2, "p_tags": []}, ta)

                # the first row is committed:
                store.commit_transaction(ta)
                t2: int = store.begin_transaction()
                self.assertEqual(
                    store.read_object(t2, part_3), {"p_size": 1, "p_tags": []}
                )
                store.commit_transaction(t2)

    def test_concurrent_delete_after_a_refused_insert_aborts(self) -> None:
        """A transaction whose insert was refused goes on; it aborts at its commit if another transaction deleted
        that row and committed meanwhile, and commits if no one did.

        T1                                  T2
        begin
                                            begin
        insert part 1 -> DuplicateKeyError
                                            delete part 1
                                            commit
        insert part 3
        commit -> aborted

        Would fail if the refused insert did not record the id: T1 acted on part 1 existing (e.g. it wrote part 3
        instead), and committing after part 1 vanished would be a write skew.
        """
        deleted: bool
        for store_class_name, brute in all_stores():
            for deleted in [True, False]:
                with self.subTest(
                    store=store_class_name, brute_force=brute, deleted=deleted
                ):
                    store: TransactionalKeyValueStore = new_store(
                        store_class_name, brute
                    )
                    part_3: str = object_id("tpch", "part", (3,))
                    t1: int = store.begin_transaction()
                    t2: int = store.begin_transaction()

                    # T1 tries to insert the existing part 1 and is refused:
                    with self.assertRaises(DuplicateKeyError):
                        store.insert_object(PART_1, {"p_size": 9, "p_tags": []}, t1)
                    self.assertEqual(store.TD[t1].read_ids, {PART_1})

                    # T2 deletes part 1 and commits, or just commits:
                    if deleted:
                        store.delete_object(PART_1, t2)
                    store.commit_transaction(t2)

                    # T1 goes on with another insert; its commit fails only if part 1 was deleted:
                    store.insert_object(part_3, {"p_size": 1, "p_tags": []}, t1)
                    if deleted:
                        with self.assertRaises(TransactionAbortedException):
                            store.commit_transaction(t1)
                        self.assertNotIn(t1, store.TD)
                    else:
                        store.commit_transaction(t1)
                        self.assertIsNotNone(store.TD[t1].committed_timestamp)


class ValidationErrorTest(unittest.TestCase):
    """A commit whose validation raises aborts the transaction."""

    def test_predicate_on_a_row_without_the_column_aborts(self) -> None:
        """A transaction that read all rows (empty prefix) with a predicate on p_size aborts at its commit if another
        transaction committed a row without p_size meanwhile; the KeyError is the cause, and the store keeps working.

        T1                                  T2
        begin
                                            begin
        read all: p_size < 10
                                            insert orders 1 = {o_total: 100}
                                            commit
        update part 2
        commit -> aborted (KeyError)

        Would fail if the error of the validation escaped commit_transaction and left T1 open, with its
        work-in-progress version of part 2 blocking later writers.
        """
        for store_class_name, brute in all_stores():
            with self.subTest(store=store_class_name, brute_force=brute):
                # only part rows, so the read with the empty prefix can evaluate p_size on every row:
                store: TransactionalKeyValueStore = new_store(
                    store_class_name, brute, with_orders=False
                )
                t1: int = store.begin_transaction()
                t2: int = store.begin_transaction()

                # T1 reads all rows with p_size < 10:
                self.assertEqual(
                    sorted(
                        key
                        for key, _ in store.read_objects(t1, Lt(Column("p_size"), 10))
                    ),
                    sorted([PART_1, PART_12]),
                )

                # T2 inserts an orders row without p_size and commits:
                store.insert_object(ORDERS_1, {"o_total": 100}, t2)
                store.commit_transaction(t2)

                # T1 writes; its validation meets the orders row and raises, which aborts T1:
                store.update_object(PART_2, {"p_size": 21, "p_tags": []}, t1)
                with self.assertRaises(TransactionAbortedException) as raised:
                    store.commit_transaction(t1)
                self.assertIsInstance(raised.exception.__cause__, KeyError)
                self.assertNotIn(t1, store.TD)

                # the store keeps working: T3 updates part 2 itself, which T1 left untouched, and commits:
                t3: int = store.begin_transaction()
                self.assertEqual(
                    store.read_objects(t3, Eq(Column("p_size"), 20), prefix=PART),
                    [(PART_2, {"p_size": 20, "p_tags": []})],
                )
                store.update_object(PART_2, {"p_size": 22, "p_tags": []}, t3)
                store.commit_transaction(t3)


if __name__ == "__main__":
    unittest.main()
