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
"""Tests for the radix trie: the key mapping that cuts a whole number into bit sections, and the routing of keys."""

from __future__ import annotations

import unittest

from system.indexes.radix_trie import BitSliceMapping, KeyMapping, RadixTrie
from system.indexes.utils import Descriptor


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


class _ConstantMapping(KeyMapping[str, str]):
    """A key mapping that routes every key on every level to the same child, given by its number."""

    def __init__(self, child: int):
        """Creates a mapping that names the given child for every key.

        @param child: the number of the child that ``map`` returns, even if no inner node has a child of that number.
        """
        self.child: int = child

    def map(self, key: str, level: int, descriptor: Descriptor | None = None) -> int:
        """See :meth:`KeyMapping.map`.

        Returns the child number given to the constructor for every key and level; ``descriptor`` is ignored.
        """
        return self.child


class InnerNodeRoutingTest(unittest.TestCase):
    """The child to which an inner node of a radix trie routes a key, as its key mapping names it."""

    def test_key_mapped_to_a_child_the_inner_node_does_not_have_is_rejected(
        self,
    ) -> None:
        """A radix trie whose key mapping names a child that the inner node does not have (-1 or 2 for an inner node
        with two children) rejects the key with a ValueError, both when the key is put and when it is looked up; the
        key is neither stored nor counted.

        Would fail if the inner node took -1 as its last child, as a negative list index does in Python, or if it
        raised a bare IndexError for a child number beyond its last child.
        """
        for child in [-1, 2]:
            with self.subTest(child=child):
                # build a trie with one inner node above 2 leaves, whose mapping names the given child for every key:
                trie: RadixTrie[str, str] = RadixTrie[str, str](
                    key_mapping=_ConstantMapping(child),
                    children_per_inner_node=2,
                    number_of_inner_node_levels=1,
                )
                root: RadixTrie.AbstractNode[str, str] = trie.root
                assert isinstance(root, RadixTrie.InnerNode)
                self.assertEqual(len(root.children), 2)

                # the put raises, the trie is still empty, and both leaves are empty:
                with self.assertRaisesRegex(ValueError, "names no child"):
                    trie.put("a", "x")
                self.assertEqual(trie.size(), 0)
                for leaf in root.children:
                    assert isinstance(leaf, RadixTrie.LeafNode)
                    self.assertEqual(leaf.values, [])

                # a lookup of the key raises as well; it is read out in full, as get may return a lazy iterator:
                with self.assertRaisesRegex(ValueError, "names no child"):
                    list(trie.get("a"))
