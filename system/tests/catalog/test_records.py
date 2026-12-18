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
"""Tests for the strict reading of catalog records in ``system/catalog/records.py``."""

import unittest
from enum import StrEnum
from typing import Any

from system.catalog.records import (
    record_fields,
    record_int,
    record_list,
    record_str,
    record_str_tuple,
)


class RecordHelpersTest(unittest.TestCase):
    """Each helper returns a value of exactly the expected form and refuses any other with a ValueError."""

    def test_record_fields(self) -> None:
        """A dict with exactly the given keys is returned; no dict, a missing or an extra key raises ValueError."""
        # exactly the keys:
        record: dict[str, Any] = {"kind": "INT"}
        self.assertIs(record_fields(record, {"kind"}, "a column type"), record)

        # no dict, a missing key, an extra key:
        with self.assertRaisesRegex(ValueError, "a record of a column type is a dict"):
            record_fields([("kind", "INT")], {"kind"}, "a column type")
        for wrong in [{}, {"kind": "INT", "scale": 2}]:
            with self.subTest(record=wrong):
                with self.assertRaisesRegex(ValueError, r"has the keys \['kind'\]"):
                    record_fields(wrong, {"kind"}, "a column type")

    def test_record_fields_refuses_keys_that_are_no_str(self) -> None:
        """A key that is an int or a StrEnum member raises ValueError, also if it equals an expected key, and also
        beside str keys, where sorting the mixed keys for the message would raise TypeError.
        """

        class Key(StrEnum):
            """An enum whose member equals the str ``"kind"``."""

            KIND = "kind"

        # an int key, a StrEnum member equal to "kind", and an int key beside a str key:
        cases: list[tuple[str, dict[Any, Any]]] = [
            ("an int key", {1: "INT"}),
            ("a StrEnum member as key", {Key.KIND: "INT"}),
            ("an int key beside a str key", {"kind": "INT", 1: 2}),
        ]
        for label, record in cases:
            with self.subTest(label):
                with self.assertRaisesRegex(
                    ValueError, "a record of a column type has keys that are no str"
                ):
                    record_fields(record, {"kind"}, "a column type")

    def test_record_str(self) -> None:
        """A str is returned; an int, None, bytes and a str subclass raise ValueError."""

        class Name(str):
            """A subclass of str."""

        self.assertEqual(record_str("tpch", "the namespace"), "tpch")
        for value in [1, None, b"tpch", Name("tpch")]:
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "the namespace in a record"):
                    record_str(value, "the namespace")

    def test_record_int(self) -> None:
        """An int is returned; a bool, a float and a str raise ValueError."""
        self.assertEqual(record_int(15, "the precision"), 15)
        for value in [True, 15.0, "15"]:
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "the precision in a record"):
                    record_int(value, "the precision")

    def test_record_list(self) -> None:
        """A list, also an empty one, is returned; a tuple and a str raise ValueError."""
        self.assertEqual(record_list([], "the columns"), [])
        for value in [("a",), "a", None]:
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "the columns in a record"):
                    record_list(value, "the columns")

    def test_record_str_tuple(self) -> None:
        """A list of str is returned as a tuple; a tuple, a str or a list holding a non-str raises ValueError."""
        self.assertEqual(record_str_tuple(["a", "b"], "a key column"), ("a", "b"))
        self.assertEqual(record_str_tuple([], "a key column"), ())
        for value in [("a", "b"), "ab", ["a", 1], [None]]:
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "a key column in a record"):
                    record_str_tuple(value, "a key column")


if __name__ == "__main__":
    unittest.main()
