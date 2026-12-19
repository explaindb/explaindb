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
"""Tests that the transactional store reads dict rows with the predicates of ``expressions.py`` and validates them."""

import unittest
from datetime import date
from decimal import Decimal
from typing import Any

from system.query_processing.expressions import (
    And,
    Column,
    Eq,
    Gte,
    Like,
    Lt,
    Not,
    Predicate,
)
from system.stores.MVCC import TransactionAbortedException, TransactionalKeyValueStore

# the two validation methods of the store: method 1 (brute force) and method 2 (write sets):
VALIDATION_METHODS: list[bool] = [True, False]


def new_store(use_brute_force_validation: bool) -> TransactionalKeyValueStore:
    """Create a store holding the dict rows A = {a: 1, b: 10} and B = {a: 2, b: 20}.

    :param use_brute_force_validation: Whether the store uses validation method 1 instead of method 2.
    :return: The store, before its first transaction.
    """
    store: TransactionalKeyValueStore = TransactionalKeyValueStore(
        use_brute_force_validation=use_brute_force_validation
    )
    store.put("A", {"a": 1, "b": 10})
    store.put("B", {"a": 2, "b": 20})
    return store


class StoreReadsWithPredicatesTest(unittest.TestCase):
    """read_objects takes a Predicate as where clause for a store of dict rows, for both validation methods."""

    def test_read_and_commit(self) -> None:
        """A transaction reads the rows matching a predicate and commits.

        Would fail if read_objects or the validation could not evaluate a Predicate on a dict row.
        """
        for use_brute_force_validation in VALIDATION_METHODS:
            with self.subTest(use_brute_force_validation=use_brute_force_validation):
                store: TransactionalKeyValueStore = new_store(
                    use_brute_force_validation
                )
                ta: int = store.begin_transaction()

                # the read returns A only:
                result: list[tuple[str, Any]] = store.read_objects(
                    ta, Eq(Column("a"), 1)
                )
                self.assertEqual(result, [("A", {"a": 1, "b": 10})])

                # a write makes the transaction be validated, which it passes:
                store.update_object("B", {"a": 2, "b": 21}, ta)
                store.commit_transaction(ta)
                self.assertEqual(
                    store.read_objects(store.begin_transaction(), Eq(Column("b"), 21)),
                    [("B", {"a": 2, "b": 21})],
                )

    def test_phantom_aborts(self) -> None:
        """A transaction aborts if another one committed the insert of a row that matches its predicate read.

        T1                                  T2
        begin
                                            begin
        read a = 1 -> sees A
                                            insert C = {a: 1, b: 30}
                                            commit
        update B
        commit -> aborted

        Would fail if a validation method did not evaluate the Predicate on the inserted row.
        """
        for use_brute_force_validation in VALIDATION_METHODS:
            with self.subTest(use_brute_force_validation=use_brute_force_validation):
                store: TransactionalKeyValueStore = new_store(
                    use_brute_force_validation
                )
                t1: int = store.begin_transaction()
                t2: int = store.begin_transaction()

                # T1 reads the rows with a = 1:
                self.assertEqual(
                    store.read_objects(t1, Eq(Column("a"), 1)),
                    [("A", {"a": 1, "b": 10})],
                )

                # T2 inserts a matching row and commits (a phantom for T1):
                store.update_object("C", {"a": 1, "b": 30}, t2)
                store.commit_transaction(t2)

                # T1 writes, so it is validated, and fails:
                store.update_object("B", {"a": 2, "b": 21}, t1)
                with self.assertRaises(TransactionAbortedException):
                    store.commit_transaction(t1)

    def test_insert_not_matching_does_not_abort(self) -> None:
        """A transaction commits if the row another one inserted meanwhile does not match its predicate read.

        T1                                  T2
        begin
                                            begin
        read a = 1 -> sees A
                                            insert C = {a: 3, b: 30}
                                            commit
        update B
        commit -> succeeds

        Would fail if the validation aborted on every concurrent insert instead of evaluating the predicate.
        """
        for use_brute_force_validation in VALIDATION_METHODS:
            with self.subTest(use_brute_force_validation=use_brute_force_validation):
                store: TransactionalKeyValueStore = new_store(
                    use_brute_force_validation
                )
                t1: int = store.begin_transaction()
                t2: int = store.begin_transaction()

                # T1 reads the rows with a = 1:
                store.read_objects(t1, Eq(Column("a"), 1))

                # T2 inserts a row with a = 3 and commits:
                store.update_object("C", {"a": 3, "b": 30}, t2)
                store.commit_transaction(t2)

                # T1 writes and passes the validation:
                store.update_object("B", {"a": 2, "b": 21}, t1)
                store.commit_transaction(t1)

    def test_compound_predicate_read_twice(self) -> None:
        """A transaction that read twice with equal compound predicates aborts on a matching phantom only.

        T1                                          T2
        begin
                                                    begin
        read price >= 10.00 AND d < 1995-01-01
        read price >= 10.00 AND d < 1995-01-01
                                                    insert C
                                                    commit
        update A
        commit -> aborted if C matches, else succeeds

        Would fail if the validation lost one of two equal predicates in the read set, or evaluated only one part of
        the And on the inserted row.
        """
        # C matches both parts; the others miss the price part or the date part:
        inserts: list[tuple[dict[str, Any], bool]] = [
            ({"price": Decimal("10.00"), "d": date(1994, 12, 31)}, True),
            ({"price": Decimal("9.99"), "d": date(1994, 12, 31)}, False),
            ({"price": Decimal("10.00"), "d": date(1995, 1, 1)}, False),
        ]
        for use_brute_force_validation in VALIDATION_METHODS:
            for row, aborts in inserts:
                with self.subTest(
                    use_brute_force_validation=use_brute_force_validation, row=row
                ):
                    store: TransactionalKeyValueStore = TransactionalKeyValueStore(
                        use_brute_force_validation=use_brute_force_validation
                    )
                    store.put("A", {"price": Decimal("12.00"), "d": date(1994, 6, 1)})
                    store.put("B", {"price": Decimal("5.00"), "d": date(1994, 6, 1)})
                    t1: int = store.begin_transaction()
                    t2: int = store.begin_transaction()

                    # T1 reads twice with two equal predicates, built separately, and sees A each time:
                    for _ in range(2):
                        predicate: Predicate = And(
                            Gte(Column("price"), Decimal("10.00")),
                            Lt(Column("d"), date(1995, 1, 1)),
                        )
                        self.assertEqual(
                            [key for key, _ in store.read_objects(t1, predicate)],
                            ["A"],
                        )

                    # T2 inserts C and commits:
                    store.update_object("C", row, t2)
                    store.commit_transaction(t2)

                    # T1 writes, so it is validated: it aborts if C matches its predicate:
                    store.update_object(
                        "A", {"price": Decimal("13.00"), "d": date(1994, 6, 1)}, t1
                    )
                    if aborts:
                        with self.assertRaises(TransactionAbortedException):
                            store.commit_transaction(t1)
                    else:
                        store.commit_transaction(t1)

    def test_like_and_not_like(self) -> None:
        """read_objects takes Like and Not(Like); a phantom that matches the pattern makes the reader of Like abort.

        T1                                  T2
        begin
                                            begin
        read name LIKE '%red%' -> sees B
                                            insert C
                                            commit
        update A
        commit -> aborted if C matches, else succeeds

        Would fail if the store or a validation method could not evaluate Like on a dict row.
        """
        red: Predicate = Like(Column("name"), "%red%")
        # C with a matching name, and with a name that differs only in case:
        inserts: list[tuple[str, bool]] = [("red car", True), ("Red car", False)]
        for use_brute_force_validation in VALIDATION_METHODS:
            for name, aborts in inserts:
                with self.subTest(
                    use_brute_force_validation=use_brute_force_validation, name=name
                ):
                    store: TransactionalKeyValueStore = TransactionalKeyValueStore(
                        use_brute_force_validation=use_brute_force_validation
                    )
                    store.put("A", {"name": "blue bike"})
                    store.put("B", {"name": "dark red"})
                    t1: int = store.begin_transaction()
                    t2: int = store.begin_transaction()

                    # a read with Not(Like) sees A:
                    self.assertEqual(
                        store.read_objects(store.begin_transaction(), Not(red)),
                        [("A", {"name": "blue bike"})],
                    )

                    # T1 reads with Like and sees B:
                    self.assertEqual(
                        store.read_objects(t1, red), [("B", {"name": "dark red"})]
                    )

                    # T2 inserts C and commits:
                    store.update_object("C", {"name": name}, t2)
                    store.commit_transaction(t2)

                    # T1 writes, so it is validated: it aborts if C matches one of its reads:
                    store.update_object("A", {"name": "blue"}, t1)
                    if aborts:
                        with self.assertRaises(TransactionAbortedException):
                            store.commit_transaction(t1)
                    else:
                        store.commit_transaction(t1)


if __name__ == "__main__":
    unittest.main()
