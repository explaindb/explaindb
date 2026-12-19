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
"""Tests for the key mapping of the radix trie that cuts the bits of a whole number into one section per level."""

from __future__ import annotations

import unittest

from system.indexes.radix_trie import BitSliceMapping


class BitSliceMappingTest(unittest.TestCase):
    """The bucket a key is mapped to on each level, written out by hand."""

    def test_most_significant_section_is_used_on_level_0(self) -> None:
        """With 2 bits per level and 3 levels, the key 0b101101 has the sections 10, 11 and 01 and is mapped to the
        buckets 2, 3 and 1 on the levels 0, 1 and 2.

        Would fail if the sections were read from the least significant end, which gives 1, 3, 2.
        """
        mapping: BitSliceMapping[int] = BitSliceMapping[int](bits_per_level=2, levels=3)

        self.assertEqual(2, mapping.map(0b101101, 0))
        self.assertEqual(3, mapping.map(0b101101, 1))
        self.assertEqual(1, mapping.map(0b101101, 2))

    def test_smallest_and_largest_key(self) -> None:
        """The key 0 is mapped to bucket 0 on every level, the largest key 0b111111 to bucket 3 on every level.

        Would fail if a section took a bit too many or too few, or if the largest key were rejected as too wide.
        """
        mapping: BitSliceMapping[int] = BitSliceMapping[int](bits_per_level=2, levels=3)

        self.assertEqual([0, 0, 0], [mapping.map(0, level) for level in range(3)])
        self.assertEqual(
            [3, 3, 3], [mapping.map(0b111111, level) for level in range(3)]
        )

    def test_one_bit_per_level(self) -> None:
        """With 1 bit per level and 8 levels, the key 180 (0b10110100) is mapped to its bits from left to right.

        Would fail if the mapping skipped a level or counted the levels from the wrong end.
        """
        mapping: BitSliceMapping[int] = BitSliceMapping[int](bits_per_level=1, levels=8)

        self.assertEqual(
            [1, 0, 1, 1, 0, 1, 0, 0], [mapping.map(180, level) for level in range(8)]
        )

    def test_all_bits_on_one_level(self) -> None:
        """With 8 bits per level and a single level, the key 180 is mapped to bucket 180.

        Would fail if a single section were shifted or cut shorter than the whole key.
        """
        mapping: BitSliceMapping[int] = BitSliceMapping[int](bits_per_level=8, levels=1)

        self.assertEqual(180, mapping.map(180, 0))

    def test_key_outside_of_the_width_is_rejected(self) -> None:
        """A key that needs more bits than the mapping has (64 at 2 bits on 3 levels) and a negative key raise an
        AssertionError.

        Would fail if such a key were silently mapped by its lowest bits, to the bucket of another key.
        """
        mapping: BitSliceMapping[int] = BitSliceMapping[int](bits_per_level=2, levels=3)

        with self.assertRaises(AssertionError):
            mapping.map(64, 0)
        with self.assertRaises(AssertionError):
            mapping.map(-1, 0)

    def test_level_equal_to_the_number_of_levels_is_rejected(self) -> None:
        """A level equal to the number of levels raises an AssertionError, as the levels count from 0.

        Would fail if the mapping returned a bucket for a level that has no section of the key.
        """
        mapping: BitSliceMapping[int] = BitSliceMapping[int](bits_per_level=2, levels=3)

        with self.assertRaises(AssertionError):
            mapping.map(0b101101, 3)
