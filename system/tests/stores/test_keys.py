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
"""Tests for the object ids of table rows in ``system/stores/keys.py``."""

import unittest
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from system.stores.keys import KeyPart, object_id, split_object_id, table_prefix


class KeysTest(unittest.TestCase):
    """Object ids ``<namespace>/<table>/<key>/`` are written, split and compared by prefix."""

    def test_object_id_and_split_round_trip(self) -> None:
        """An object id starts with its table prefix and splits back into namespace, table and the key parts as str.

        Would fail if a part of type int, str or date were written in another form, or if the escapes of ``/`` and
        ``%`` were not undone on splitting.
        """
        # each key, with the id it gets and the key parts that splitting the id gives back:
        cases: list[tuple[tuple[KeyPart, ...], str, tuple[str, ...]]] = [
            ((1,), "tpch/lineitem/1/", ("1",)),
            ((1, 3), "tpch/lineitem/1/3/", ("1", "3")),
            (("a/b",), "tpch/lineitem/a%2Fb/", ("a/b",)),
            (("100%",), "tpch/lineitem/100%25/", ("100%",)),
            (("%2F",), "tpch/lineitem/%252F/", ("%2F",)),
            ((date(1995, 3, 15),), "tpch/lineitem/1995-03-15/", ("1995-03-15",)),
            (
                (7, "x/%y", date(1998, 12, 1)),
                "tpch/lineitem/7/x%2F%25y/1998-12-01/",
                ("7", "x/%y", "1998-12-01"),
            ),
        ]
        for key, expected_id, expected_parts in cases:
            with self.subTest(key=key):
                # the id is the table prefix followed by the escaped key parts:
                written: str = object_id("tpch", "lineitem", key)
                self.assertEqual(written, expected_id)
                self.assertTrue(written.startswith(table_prefix("tpch", "lineitem")))

                # splitting it gives back the names and the key parts as str:
                self.assertEqual(
                    split_object_id(written), ("tpch", "lineitem", expected_parts)
                )

    def test_no_table_prefix_is_prefix_of_another(self) -> None:
        """Neither the prefix of table partsupp nor the id of a partsupp row starts with the prefix of table part.

        Would fail if a table prefix did not end with ``/``, so that a read of part also returned rows of partsupp.
        """
        part: str = table_prefix("tpch", "part")
        self.assertEqual(part, "tpch/part/")
        self.assertFalse(table_prefix("tpch", "partsupp").startswith(part))
        self.assertFalse(object_id("tpch", "partsupp", (1, 2)).startswith(part))

    def test_no_row_id_is_prefix_of_another(self) -> None:
        """Within one table, the id of the row with key 1 is no prefix of the id of the row with key 12.

        Would fail if a row id did not end with ``/``, so that a read by prefix of the rows with key 1 (e.g. all rows
        of a table with a composite key whose first part is 1) would also return the row with key 12.
        """
        self.assertFalse(
            object_id("tpch", "orders", (12,)).startswith(
                object_id("tpch", "orders", (1,))
            )
        )

    def test_empty_text_key_part_round_trips(self) -> None:
        """The empty str as a key part gives an empty segment, which splits back into the empty str.

        Would fail if splitting dropped empty segments, so that ``tpch/part//`` had no key, or if the length check
        counted ``tpch/part//`` like the bare prefix ``tpch/part/``.
        """
        written: str = object_id("tpch", "part", ("",))
        self.assertEqual(written, "tpch/part//")
        self.assertEqual(split_object_id(written), ("tpch", "part", ("",)))

        # an empty part between two others keeps its place:
        self.assertEqual(
            split_object_id(object_id("tpch", "part", (1, "", 2))),
            ("tpch", "part", ("1", "", "2")),
        )

    def test_key_parts_of_other_types_are_refused(self) -> None:
        """A key part that is a bool, a datetime, a float, a Decimal or None raises ValueError.

        Would fail if the type check used isinstance, so that True were written as ``True`` (an int subclass) or a
        datetime as a date with a time, or if a Decimal were written, giving two ids for equal values.
        """
        part: Any
        for part in [
            True,
            False,
            datetime(1995, 3, 15, 12, 0),
            1.5,
            Decimal("1"),
            None,
        ]:
            with self.subTest(part=part):
                with self.assertRaisesRegex(ValueError, "is an int, a str or a date"):
                    object_id("tpch", "lineitem", (1, part))

    def test_key_that_is_no_non_empty_tuple_is_refused(self) -> None:
        """A key that is the empty tuple, a list or a single int raises ValueError.

        Would fail if the empty key gave the table prefix itself as a row id, or if a list were accepted, whose
        parts the caller may still change.
        """
        key: Any
        for key in [(), [1], 1]:
            with self.subTest(key=key):
                with self.assertRaisesRegex(ValueError, "non-empty tuple"):
                    object_id("tpch", "lineitem", key)

    def test_bad_namespace_and_table_names_are_refused(self) -> None:
        """A namespace or table name that is empty, holds ``/`` or ``%``, or is no str raises ValueError, in
        table_prefix and in object_id.

        Would fail if a name with ``/`` were accepted, so that ``a/b`` + ``c`` and ``a`` + ``b/c`` gave the same
        prefix, or if a name with ``%`` made the id ambiguous to split.
        """
        name: Any
        for name in ["", "a/b", "100%", "%2F", 1, None]:
            with self.subTest(name=name):
                # as namespace and as table, in both functions:
                with self.assertRaisesRegex(ValueError, "^namespace "):
                    table_prefix(name, "part")
                with self.assertRaisesRegex(ValueError, "^table "):
                    table_prefix("tpch", name)
                with self.assertRaisesRegex(ValueError, "^namespace "):
                    object_id(name, "part", (1,))
                with self.assertRaisesRegex(ValueError, "^table "):
                    object_id("tpch", name, (1,))

    def test_split_refuses_an_id_that_is_no_str(self) -> None:
        """split_object_id raises ValueError for an id that is no str."""
        for bad_id in (None, 1, b"tpch/part/1/"):
            with self.subTest(bad_id=bad_id):
                with self.assertRaises(ValueError):
                    split_object_id(bad_id)  # pyright: ignore[reportArgumentType]

    def test_split_refuses_ids_not_written_by_object_id(self) -> None:
        """split_object_id raises ValueError for an id without the final ``/``, without a key, with a ``%`` that
        starts no escape, or with a bad namespace or table name.

        Would fail if splitting accepted ids that object_id never writes, e.g. a bare table prefix as a row or
        ``%41`` decoded as ``A``, so that two different ids split into the same key.
        """
        # each bad id, with a part of the message it raises:
        cases: list[tuple[str, str]] = [
            ("tpch/part/1", "does not end with '/'"),
            ("tpch/part/", "has no namespace, table and key"),
            ("tpch/", "has no namespace, table and key"),
            ("/", "has no namespace, table and key"),
            ("tpch/part/%/", "starts no escape"),
            ("tpch/part/%41/", "starts no escape"),
            ("tpch/part/%2f/", "starts no escape"),
            ("tpch/part/1/a%/", "starts no escape"),
            ("/part/1/", "^namespace "),
            ("tp%ch/part/1/", "^namespace "),
            ("tpch//1/", "^table "),
        ]
        for bad_id, message in cases:
            with self.subTest(object_id=bad_id):
                with self.assertRaisesRegex(ValueError, message):
                    split_object_id(bad_id)


if __name__ == "__main__":
    unittest.main()
