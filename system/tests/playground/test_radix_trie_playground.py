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
"""Tests for the radix trie playground's model: the shape of a trie, the way of a key through it and its sizes."""

from __future__ import annotations

import unittest

from system.indexes.radix_trie import RadixTrie
from system.playground.radix_trie_playground import (
    BITS_PER_LEVEL,
    KEY_BITS,
    POINTER_BYTES,
    Lookup,
    TrieShape,
    TrieStatistics,
    build_trie,
    distinct_keys,
    key_sections,
    lookup_path,
    occupancy_by_level,
    statistics,
)


def leaves_in_order(trie: RadixTrie[int, int]) -> list[RadixTrie.LeafNode[int, int]]:
    """Returns the leaves of the trie from left to right, read from the chain of the leaves."""
    # go down to the last leaf: it is the last child on every level:
    node: RadixTrie.AbstractNode[int, int] = trie.root
    while isinstance(node, RadixTrie.InnerNode):
        node = node.children[-1]
    assert isinstance(node, RadixTrie.LeafNode)

    # the leaves are chained by left_sibling, which runs from right to left, so collect them from the last leaf on
    # and reverse the result:
    leaves: list[RadixTrie.LeafNode[int, int]] = []
    leaf: RadixTrie.LeafNode[int, int] | None = node
    while leaf is not None:
        leaves.append(leaf)
        leaf = leaf.left_sibling
    leaves.reverse()
    return leaves


class ConstantsTest(unittest.TestCase):
    """The fixed numbers of the playground."""

    def test_keys_have_8_bits_and_pointers_8_bytes(self) -> None:
        """A key has 8 bits, a level may use 1, 2, 4 or 8 of them, and a pointer takes 8 bytes.

        Would fail if a constant changed, which makes every number written by hand in this module and in the
        notebook wrong.
        """
        self.assertEqual(8, KEY_BITS)
        self.assertEqual((1, 2, 4, 8), BITS_PER_LEVEL)
        self.assertEqual(8, POINTER_BYTES)


class TrieShapeTest(unittest.TestCase):
    """The levels and the fan-out (the number of children of an inner node) that follow from the bits per level."""

    def test_levels_and_fan_out(self) -> None:
        """1, 2, 4 and 8 bits per level give 8, 4, 2 and 1 levels with a fan-out of 2, 4, 16 and 256.

        Would fail if the levels and the fan-out were swapped, or the fan-out were the number of bits.
        """
        expected: dict[int, tuple[int, int]] = {
            1: (8, 2),
            2: (4, 4),
            4: (2, 16),
            8: (1, 256),
        }
        for bits_per_level, (levels, fan_out) in expected.items():
            with self.subTest(bits_per_level=bits_per_level):
                shape: TrieShape = TrieShape(bits_per_level)
                self.assertEqual(levels, shape.levels)
                self.assertEqual(fan_out, shape.fan_out)

    def test_other_numbers_of_bits_are_rejected(self) -> None:
        """3, 0 and 16 bits per level raise a ValueError: 3 does not divide the 8 bits of a key, 0 uses no bit, and
        16 is wider than a key.

        Would fail if a shape were accepted whose levels cut a key with a rest or into no level at all.
        """
        for bits_per_level in (3, 0, 16):
            with self.subTest(bits_per_level=bits_per_level):
                with self.assertRaises(ValueError):
                    TrieShape(bits_per_level)


class KeySectionsTest(unittest.TestCase):
    """The sections of bits a key is cut into."""

    def test_sections_of_180(self) -> None:
        """The key 180 (0b10110100) is cut into four sections of 2 bits, two of 4 bits, one of 8 bits, or eight
        single bits, most significant section first.

        Would fail if the sections came least significant first or had another length than the bits per level.
        """
        self.assertEqual(["10", "11", "01", "00"], key_sections(TrieShape(2), 180))
        self.assertEqual(["1011", "0100"], key_sections(TrieShape(4), 180))
        self.assertEqual(["10110100"], key_sections(TrieShape(8), 180))
        self.assertEqual(
            ["1", "0", "1", "1", "0", "1", "0", "0"], key_sections(TrieShape(1), 180)
        )

    def test_leading_zeros_are_kept(self) -> None:
        """The key 5 (0b00000101) keeps its leading zeros, so it has as many sections as any other key.

        Would fail if the key were written as "101" only, which gives too few sections.
        """
        self.assertEqual(["00", "00", "01", "01"], key_sections(TrieShape(2), 5))
        self.assertEqual(["0000", "0101"], key_sections(TrieShape(4), 5))

    def test_key_outside_of_the_range_is_rejected(self) -> None:
        """The keys -1 and 256 raise a ValueError, as a key is a number from 0 to 255.

        Would fail if a key of 9 bits were cut into sections anyway, one bit too long.
        """
        for key in (-1, 256):
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    key_sections(TrieShape(2), key)


class BuildTrieTest(unittest.TestCase):
    """Which keys a trie stores."""

    def test_duplicates_are_stored_once(self) -> None:
        """Of the keys 5, 180, 5 the distinct keys are 5 and 180, in the order of their first occurrence, and the
        trie stores two keys.

        Would fail if a key given twice were put twice, or the distinct keys were sorted or reversed.
        """
        self.assertEqual((5, 180), distinct_keys([5, 180, 5]))
        self.assertEqual((180, 5), distinct_keys([180, 5, 180]))

        trie: RadixTrie[int, int] = build_trie(TrieShape(2), [5, 180, 5])
        self.assertEqual(2, trie.size())

    def test_keys_from_a_generator_are_stored(self) -> None:
        """Keys that can be read only once, as from a generator, are all stored.

        Would fail if the keys were read once for the range check and were used up before they are stored.
        """
        trie: RadixTrie[int, int] = build_trie(
            TrieShape(4), (key for key in [5, 180, 5])
        )

        self.assertEqual(2, trie.size())
        self.assertEqual([180], list(trie.get(180)))

        # the same holds for the distinct keys alone:
        self.assertEqual((5, 180), distinct_keys(key for key in [5, 180, 5]))

    def test_key_outside_of_the_range_is_rejected(self) -> None:
        """The keys 256 and -1 raise a ValueError whose message names the key.

        Would fail if a key outside the range reached the trie, or if the message did not say which key is wrong.
        """
        for key in (256, -1):
            with self.subTest(key=key):
                # the list of distinct keys rejects the key:
                with self.assertRaisesRegex(ValueError, f"key {key} "):
                    distinct_keys([5, key])
                # so does the trie, which is built from that list:
                with self.assertRaisesRegex(ValueError, f"key {key} "):
                    build_trie(TrieShape(2), [5, key])

    def test_no_keys_build_an_empty_trie(self) -> None:
        """An empty list of keys has no distinct keys and builds a trie that stores nothing.

        Would fail if building a trie needed at least one key.
        """
        self.assertEqual((), distinct_keys([]))
        self.assertEqual(0, build_trie(TrieShape(2), []).size())


class LookupPathTest(unittest.TestCase):
    """The way of a key from the root to its leaf."""

    def test_every_key_is_routed_to_its_own_leaf(self) -> None:
        """In a trie of any shape that stores every key from 0 to 255, the steps of the lookup of key k lead from the
        root to the k-th leaf from the left, and that leaf holds the key k only.

        Would fail if a step named another child than the one the trie stores the key below, e.g. with the sections
        in the wrong order, or if two keys shared a leaf.
        """
        for bits_per_level in BITS_PER_LEVEL:
            with self.subTest(bits_per_level=bits_per_level):
                # store every key and read the leaves from left to right; there is one leaf per key:
                shape: TrieShape = TrieShape(bits_per_level)
                trie: RadixTrie[int, int] = build_trie(shape, range(256))
                leaves: list[RadixTrie.LeafNode[int, int]] = leaves_in_order(trie)
                self.assertEqual(256, len(leaves))

                for key in range(256):
                    # the lookup finds the key after one step per level:
                    lookup: Lookup = lookup_path(trie, shape, key)
                    self.assertTrue(lookup.found)
                    self.assertEqual(shape.levels, len(lookup.steps))

                    # follow the child of every step from the root down:
                    node: RadixTrie.AbstractNode[int, int] = trie.root
                    for step in lookup.steps:
                        assert isinstance(node, RadixTrie.InnerNode)
                        node = node.children[step.child]

                    # the way ends at the leaf of the key, which holds the key as its own value and nothing else:
                    self.assertIs(leaves[key], node)
                    self.assertEqual([(key, key)], leaves[key].values)

    def test_steps_of_a_stored_key(self) -> None:
        """In a trie with 2 bits per level that stores 5 and 180, the lookup of 180 (0b10110100) visits the levels
        0 to 3, uses the sections 10, 11, 01, 00, selects the children 2, 3, 1, 0 and finds the key.

        Would fail if the sections and the children of the steps did not belong together or the levels were not
        numbered from the root.
        """
        shape: TrieShape = TrieShape(2)
        lookup: Lookup = lookup_path(build_trie(shape, [5, 180]), shape, 180)

        self.assertTrue(lookup.found)
        self.assertEqual([0, 1, 2, 3], [step.level for step in lookup.steps])
        self.assertEqual(["10", "11", "01", "00"], [step.bits for step in lookup.steps])
        self.assertEqual([2, 3, 1, 0], [step.child for step in lookup.steps])

    def test_occupied_children(self) -> None:
        """In a trie with 2 bits per level that stores 5 and 180, the root has stored keys below its children 0 and 2
        only (5 = 0b00000101 lies below child 0, 180 = 0b10110100 below child 2); one level down on the way of 180
        only child 3 has a stored key below it.

        Would fail if `occupied` marked the selected child only, every child, or the children of another node.
        """
        shape: TrieShape = TrieShape(2)
        lookup: Lookup = lookup_path(build_trie(shape, [5, 180]), shape, 180)

        self.assertEqual((True, False, True, False), lookup.steps[0].occupied)
        self.assertEqual((False, False, False, True), lookup.steps[1].occupied)

    def test_key_that_is_not_stored(self) -> None:
        """The lookup of 7 (0b00000111) in a trie that stores 5 and 180 does not find the key, and still has one step
        per level, down to the empty leaf of 7.

        Would fail if the walk stopped at the first node without a stored key below the selected child, or if a
        key were reported as found because another key shares a part of its way.
        """
        shape: TrieShape = TrieShape(2)
        lookup: Lookup = lookup_path(build_trie(shape, [5, 180]), shape, 7)

        self.assertFalse(lookup.found)
        self.assertEqual(4, len(lookup.steps))
        self.assertEqual([0, 0, 1, 3], [step.child for step in lookup.steps])
        # 5 and 7 share the way down to the last inner node, where only the child of 5 has a stored key:
        self.assertEqual((False, True, False, False), lookup.steps[3].occupied)

    def test_empty_trie(self) -> None:
        """In a trie that stores nothing, a lookup finds nothing and no child on its way has a stored key below it.

        Would fail if `occupied` said that a child exists instead of that a key is stored below it.
        """
        shape: TrieShape = TrieShape(2)
        lookup: Lookup = lookup_path(build_trie(shape, []), shape, 180)

        self.assertFalse(lookup.found)
        self.assertEqual(4, len(lookup.steps))
        for step in lookup.steps:
            self.assertEqual((False, False, False, False), step.occupied)

    def test_key_outside_of_the_range_is_rejected(self) -> None:
        """The lookup of the key 256 raises a ValueError.

        Would fail if a key outside the range reached the key mapping of the trie, which stops with an assertion.
        """
        shape: TrieShape = TrieShape(2)
        with self.assertRaises(ValueError):
            lookup_path(build_trie(shape, [5]), shape, 256)


def occupied_positions(row: tuple[bool, ...]) -> list[int]:
    """Returns the positions of the nodes of one level that have a stored key in or below them, from the left."""
    return [position for position, occupied in enumerate(row) if occupied]


class OccupancyByLevelTest(unittest.TestCase):
    """Which nodes of each level have a stored key in or below them."""

    def test_one_row_per_level_and_one_for_the_leaves(self) -> None:
        """The result has one row per level of inner nodes and a last one for the leaves; the row of level i has one
        entry per node of that level: 1, 4, 16, 64 and 256 entries at 2 bits per level, 1 and 256 at 8 bits, and
        1, 2, 4, ..., 128, 256 at 1 bit.

        Would fail if the row of the leaves were missing, if a level were left out, or if a row held the children of
        one node only.
        """
        expected: dict[int, list[int]] = {
            1: [1, 2, 4, 8, 16, 32, 64, 128, 256],
            2: [1, 4, 16, 64, 256],
            4: [1, 16, 256],
            8: [1, 256],
        }
        for bits_per_level, lengths in expected.items():
            with self.subTest(bits_per_level=bits_per_level):
                shape: TrieShape = TrieShape(bits_per_level)
                rows: list[tuple[bool, ...]] = occupancy_by_level(
                    build_trie(shape, [5, 180]), shape
                )
                self.assertEqual(shape.levels + 1, len(rows))
                self.assertEqual(lengths, [len(row) for row in rows])

    def test_one_key_with_4_bits_per_level(self) -> None:
        """With 4 bits per level and the stored key 180 (sections 1011 and 0100) the root is occupied, of the 16
        nodes of level 1 only the one at position 11, and of the 256 leaves only the one at position 180.

        Would fail if the nodes of a level were listed from right to left, or a leaf were not at the position of its
        key.
        """
        shape: TrieShape = TrieShape(4)
        rows: list[tuple[bool, ...]] = occupancy_by_level(
            build_trie(shape, [180]), shape
        )
        self.assertEqual((True,), rows[0])
        self.assertEqual([11], occupied_positions(rows[1]))
        self.assertEqual([180], occupied_positions(rows[2]))

    def test_two_keys_with_2_bits_per_level(self) -> None:
        """With 2 bits per level the keys 5 (sections 00, 00, 01, 01) and 180 (sections 10, 11, 01, 00) share only the
        root: on level 1 the nodes 0 and 2 are occupied, on level 2 the nodes 0 and 11 (2 · 4 + 3), on level 3 the
        nodes 1 and 45 (11 · 4 + 1), and the leaves 5 and 180.

        Would fail if the position of a node in its level did not follow from the sections of the key, e.g. if the
        children of the nodes of a level were collected in another order.
        """
        shape: TrieShape = TrieShape(2)
        rows: list[tuple[bool, ...]] = occupancy_by_level(
            build_trie(shape, [5, 180]), shape
        )
        self.assertEqual(
            [[0], [0, 2], [0, 11], [1, 45], [5, 180]],
            [occupied_positions(row) for row in rows],
        )

    def test_empty_trie(self) -> None:
        """In a trie without keys no node and no leaf is occupied, the root included, in every shape.

        Would fail if a node counted as occupied because it exists.
        """
        for bits_per_level in BITS_PER_LEVEL:
            with self.subTest(bits_per_level=bits_per_level):
                shape: TrieShape = TrieShape(bits_per_level)
                rows: list[tuple[bool, ...]] = occupancy_by_level(
                    build_trie(shape, []), shape
                )
                self.assertEqual(
                    [[]] * (shape.levels + 1),
                    [occupied_positions(row) for row in rows],
                )

    def test_occupied_nodes_are_the_nodes_built_on_demand(self) -> None:
        """For the keys 5, 23, 42, 180, 181 and 200 and each shape, the occupied inner nodes are as many as the inner
        nodes of a trie built on demand, the occupied leaves as many as its leaves, and the occupied leaves are
        exactly those of the stored keys.

        Would fail if the picture of the playground, which draws the occupied nodes grey, showed other nodes than
        the table of sizes counts.
        """
        keys: list[int] = [5, 23, 42, 180, 181, 200]
        for bits_per_level in BITS_PER_LEVEL:
            with self.subTest(bits_per_level=bits_per_level):
                shape: TrieShape = TrieShape(bits_per_level)
                trie: RadixTrie[int, int] = build_trie(shape, keys)
                rows: list[tuple[bool, ...]] = occupancy_by_level(trie, shape)
                sizes: TrieStatistics = statistics(trie, shape)

                # the inner rows against the inner nodes on demand, the last row against the leaves:
                self.assertEqual(
                    sizes.on_demand_inner_nodes, sum(sum(row) for row in rows[:-1])
                )
                self.assertEqual(sizes.on_demand_leaves, sum(rows[-1]))
                self.assertEqual(keys, occupied_positions(rows[-1]))


class StatisticsTest(unittest.TestCase):
    """The numbers of inner nodes, pointers and leaves, computed by hand."""

    def assert_on_demand(
        self,
        keys: list[int],
        expected: dict[int, tuple[int, int, int]],
    ) -> None:
        """Checks the inner nodes, pointers and leaves of a trie built on demand for the given keys.

        @param keys: the keys to store
        @param expected: for each number of bits per level the inner nodes, the pointers and the leaves
        """
        for bits_per_level, numbers in expected.items():
            with self.subTest(bits_per_level=bits_per_level):
                shape: TrieShape = TrieShape(bits_per_level)
                sizes: TrieStatistics = statistics(build_trie(shape, keys), shape)
                self.assertEqual(
                    numbers,
                    (
                        sizes.on_demand_inner_nodes,
                        sizes.on_demand_pointers,
                        sizes.on_demand_leaves,
                    ),
                )

    def test_built_in_advance(self) -> None:
        """A trie built in advance has, whatever it stores, 255 inner nodes with 510 pointers at 1 bit per level,
        85 with 340 at 2 bits, 17 with 272 at 4 bits and 1 with 256 at 8 bits, and always 256 leaves.

        Would fail if the leaves were counted as inner nodes, or the built numbers depended on the stored keys.
        """
        expected: dict[int, tuple[int, int, int]] = {
            1: (255, 510, 256),
            2: (85, 340, 256),
            4: (17, 272, 256),
            8: (1, 256, 256),
        }
        for bits_per_level, numbers in expected.items():
            # the numbers are the same for no key, one key and two keys:
            for keys in ([], [180], [5, 180]):
                with self.subTest(bits_per_level=bits_per_level, keys=keys):
                    shape: TrieShape = TrieShape(bits_per_level)
                    sizes: TrieStatistics = statistics(build_trie(shape, keys), shape)
                    self.assertEqual(
                        numbers,
                        (
                            sizes.built_inner_nodes,
                            sizes.built_pointers,
                            sizes.built_leaves,
                        ),
                    )

    def test_on_demand_with_one_key(self) -> None:
        """A trie built on demand for the key 180 alone has one inner node per level and one leaf: 8 inner nodes with
        16 pointers at 1 bit per level, 4 with 16 at 2 bits, 2 with 32 at 4 bits and 1 with 256 at 8 bits.

        Would fail if a node without a stored key below it were counted, or only the pointers in use.
        """
        self.assert_on_demand(
            [180], {1: (8, 16, 1), 2: (4, 16, 1), 4: (2, 32, 1), 8: (1, 256, 1)}
        )

    def test_on_demand_with_two_keys(self) -> None:
        """A trie built on demand for 5 and 180 shares only the root, as the two keys differ in their first bit:
        15 inner nodes with 30 pointers at 1 bit per level, 7 with 28 at 2 bits, 3 with 48 at 4 bits and 1 with 256
        at 8 bits, and two leaves each.

        Would fail if the shared root were counted once per key, or the numbers of one key were only doubled.
        """
        self.assert_on_demand(
            [5, 180], {1: (15, 30, 2), 2: (7, 28, 2), 4: (3, 48, 2), 8: (1, 256, 2)}
        )

    def test_on_demand_with_no_key(self) -> None:
        """A trie built on demand for no key has no inner node, no pointer and no leaf.

        Would fail if the root were counted although no key needs it.
        """
        self.assert_on_demand(
            [], {1: (0, 0, 0), 2: (0, 0, 0), 4: (0, 0, 0), 8: (0, 0, 0)}
        )

    def test_on_demand_with_every_key(self) -> None:
        """For a trie that stores every key from 0 to 255, building on demand saves nothing: the numbers equal those
        of the trie built in advance.

        Would fail if a node with a stored key below it were left out of the on-demand numbers.
        """
        self.assert_on_demand(
            list(range(256)),
            {
                1: (255, 510, 256),
                2: (85, 340, 256),
                4: (17, 272, 256),
                8: (1, 256, 256),
            },
        )

    def test_narrow_levels_pay_off_on_demand_only(self) -> None:
        """With one stored key, 1 bit per level needs fewer pointers than 8 bits per level when the trie is built on
        demand (16 against 256), but more when it is built in advance (510 against 256).

        Would fail if the two variants were mixed up, which turns the comparison of the playground around.
        """
        # the same key in the narrowest and in the widest trie:
        narrow: TrieStatistics = statistics(
            build_trie(TrieShape(1), [180]), TrieShape(1)
        )
        wide: TrieStatistics = statistics(build_trie(TrieShape(8), [180]), TrieShape(8))

        # on demand the narrow trie is smaller:
        self.assertEqual(16, narrow.on_demand_pointers)
        self.assertEqual(256, wide.on_demand_pointers)
        self.assertLess(narrow.on_demand_pointers, wide.on_demand_pointers)

        # built in advance the narrow trie is larger:
        self.assertEqual(510, narrow.built_pointers)
        self.assertEqual(256, wide.built_pointers)
        self.assertGreater(narrow.built_pointers, wide.built_pointers)

    def test_bytes(self) -> None:
        """The memory is 8 bytes per pointer: with 2 bits per level and the key 180 alone, 340 pointers built in
        advance take 2720 bytes and 16 pointers built on demand 128 bytes.

        Would fail if the memory counted the nodes instead of the pointers, or mixed up the two variants.
        """
        shape: TrieShape = TrieShape(2)
        sizes: TrieStatistics = statistics(build_trie(shape, [180]), shape)

        self.assertEqual(2720, sizes.built_bytes)
        self.assertEqual(128, sizes.on_demand_bytes)
