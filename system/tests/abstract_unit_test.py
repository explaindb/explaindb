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
"""Abstract base class for unit tests."""

import unittest
from dataclasses import dataclass
from typing import Any
from unittest import mock

from faker import Faker

from system.stores.MVCC import TransactionalKeyValueStore


class AbstractUnitTest(unittest.TestCase):
    """Base class of unit tests: provides fake data and checks every MVCC store a test creates.

    At the end of each test, :meth:`TransactionalKeyValueStore.consistency_check` runs on every store of that class
    or a subclass that the test created and that is not stopped, so every test of such a store also shows that the
    invariants of the MVCC state hold after it. A test that changes the state of a store by hand into one that no
    operation produces sets ``check_stores_at_end`` to False. Only stores built by the constructor while the test
    runs are recorded: not those of ``setUpClass``, not copies made by ``copy.deepcopy``, and none at all if a
    subclass overrides ``setUp`` without calling ``super().setUp()``.
    """

    # whether the stores the test created are checked at its end (see the class docstring):
    check_stores_at_end: bool = True

    # frozen (read-only) dataclass implicitly creates __eq__ and __hash__ methods
    @dataclass(frozen=True)
    class Stuff:
        a: int
        b: int

    @staticmethod
    def _create_fake_data(number_of_tuples: int = 100):
        fake = Faker()

        return [
            (
                str(i),
                AbstractUnitTest.Stuff(
                    fake.pyint(max_value=1000), fake.pyint(max_value=2000)
                ),
            )
            for i in range(number_of_tuples)
        ]

    def setUp(self) -> None:
        """Records every MVCC store the test creates, to check it at the end of the test."""
        super().setUp()
        stores: list[TransactionalKeyValueStore] = []
        original_init = TransactionalKeyValueStore.__init__

        def recording_init(
            store: TransactionalKeyValueStore, *args: Any, **kwargs: Any
        ) -> None:
            """Initializes <store> as before and records it."""
            original_init(store, *args, **kwargs)
            stores.append(store)

        # the cleanups run in reverse order: first the original __init__ comes back, then the stores are checked:
        self.addCleanup(self._check_stores, stores)
        patcher = mock.patch.object(
            TransactionalKeyValueStore, "__init__", recording_init
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _check_stores(self, stores: list[TransactionalKeyValueStore]) -> None:
        """Checks every store in <stores> that is not stopped, unless the test switched the check off; each broken
        store is reported as a failure of its own.

        @param stores: the stores the test created
        """
        if not self.check_stores_at_end:
            return
        position: int
        store: TransactionalKeyValueStore
        for position, store in enumerate(stores):
            if not store.stopped:
                with self.subTest(store=position):
                    store.consistency_check()
