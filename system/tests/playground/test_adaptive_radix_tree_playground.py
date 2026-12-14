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
"""Tests for the model of the playground of the adaptive radix tree (ART): inserts, lookups, layout and sizes."""

from __future__ import annotations

import itertools
import random
import unittest
from collections import Counter
from dataclasses import dataclass
from typing import TypeAlias

from system.indexes.adaptive_radix_tree import (
    AdaptiveRadixTree,
    FirstLeaf,
    InnerNode,
    InsertEvent,
    Leaf,
    LeafAdded,
    LeafSplit,
    Node4,
    Node16,
    Node48,
    Node256,
    NodeGrown,
    PrefixMatched,
    PrefixSplit,
    TreeStatistics,
)
from system.playground.adaptive_radix_tree_playground import (
    BOTH,
    EMPTY_TREE,
    FOUND,
    KEY_BYTES,
    MAX_KEYS,
    NEITHER,
    NO_CHILD,
    NO_LAZY_EXPANSION,
    NO_PATH_COMPRESSION,
    OTHER_KEY,
    PREFIX_DIFFERS,
    TRIE_IN_ADVANCE,
    TRIE_ON_DEMAND,
    InsertStep,
    Lookup,
    LookupStep,
    PlacedLeaf,
    PlacedNode,
    TreeLayout,
    VariantSizes,
    build_node,
    build_tree,
    distinct_keys,
    insert_steps,
    key_bytes,
    key_number,
    layout,
    lookup_path,
    node_type_name,
    sizes,
)

# the reference keys of this module, in the order of their inserts. Their tree:
#
#   Node4, no prefix
#   ├── 01 -> Node4, prefix 02
#   │         ├── 03 -> Node4, no prefix
#   │         │         ├── 04 -> leaf 01020304
#   │         │         └── 05 -> leaf 01020305
#   │         └── 09 -> leaf 01020909
#   └── 07 -> leaf 07000000
K: list[int] = [0x01020304, 0x01020305, 0x01020909, 0x07000000]

# the bytes of the four node types in the layout of the paper: 16 bytes of header, pointers of 8 bytes, and 4, 16,
# 256 and 0 bytes for the partial keys or the index of the children:
NODE4_BYTES: int = 52
NODE16_BYTES: int = 160
NODE48_BYTES: int = 656
NODE256_BYTES: int = 2064

# the nodes of a radix trie built in advance for keys of 4 bytes: 1 + 256 + 65,536 + 16,777,216:
NODES_IN_ADVANCE: int = 16_843_009


def hexadecimal(digits: str) -> bytes:
    """Returns the bytes written as hexadecimal digits, e.g. the two bytes 01 and 02 for "0102"."""
    return bytes.fromhex(digits)


def node_counts(
    node4: int = 0, node16: int = 0, node48: int = 0, node256: int = 0
) -> dict[str, int]:
    """Returns the number of nodes of each of the four types by the name of the type."""
    return {"Node4": node4, "Node16": node16, "Node48": node48, "Node256": node256}


@dataclass(frozen=True)
class KeySet:
    """A set of keys that share beginnings, and further keys to look up."""

    # the keys to store, in a random order, without duplicates:
    keys: tuple[int, ...]
    # keys to look up besides the stored ones; most of them are not stored but share beginnings with stored keys:
    probes: tuple[int, ...]


# the bytes a key may have at each of its 4 positions: few values per position, so that the keys share beginnings.
# The first gives nodes of at most 4 children, the second of at most 6, the third two nodes of up to 40 children:
ALPHABETS: tuple[tuple[tuple[int, ...], ...], ...] = (
    ((0x00, 0x01, 0x07, 0xFF),) * KEY_BYTES,
    (tuple(range(6)),) * KEY_BYTES,
    ((0x00,), (0x00,), (0x00, 0x01), tuple(range(40))),
)


def clustered_key_sets() -> list[KeySet]:
    """Returns random sets of 0 to 64 keys whose bytes come from the small alphabets above, always the same ones."""
    generator: random.Random = random.Random(65)
    key_sets: list[KeySet] = []
    for alphabets in ALPHABETS:
        # all keys that can be written with these alphabets:
        possible: list[int] = [
            int.from_bytes(bytes(combination), "big")
            for combination in itertools.product(*alphabets)
        ]
        for number_of_keys in (0, 1, 2, 5, 20, 64):
            keys: tuple[int, ...] = tuple(generator.sample(possible, number_of_keys))
            # look up keys of the same alphabets, stored or not, and a few keys from the whole range:
            probes: tuple[int, ...] = tuple(generator.sample(possible, 40)) + tuple(
                generator.randrange(2 ** (8 * KEY_BYTES)) for _ in range(10)
            )
            key_sets.append(KeySet(keys, probes))
    return key_sets


class ConstantsTest(unittest.TestCase):
    """The fixed numbers of the playground."""

    def test_keys_have_4_bytes_and_at_most_64_are_stored(self) -> None:
        """A key has 4 bytes and the playground stores at most 64 keys.

        Would fail if a constant changed, which makes every number written by hand in this module wrong.
        """
        self.assertEqual(4, KEY_BYTES)
        self.assertEqual(64, MAX_KEYS)


class KeyBytesTest(unittest.TestCase):
    """A key as a number and as the bytes the tree stores."""

    def test_bytes_of_keys(self) -> None:
        """180 is 00 00 00 b4, 66000 is 00 01 01 d0, the smallest key 0 is four bytes 00 and the largest key
        2**32 - 1 is four bytes ff.

        Would fail if the least significant byte came first, or if the leading bytes 00 were left out.
        """
        self.assertEqual(hexadecimal("000000b4"), key_bytes(180))
        self.assertEqual(hexadecimal("000101d0"), key_bytes(66000))
        self.assertEqual(hexadecimal("00000000"), key_bytes(0))
        self.assertEqual(hexadecimal("ffffffff"), key_bytes(2**32 - 1))

    def test_number_of_bytes(self) -> None:
        """The bytes 00 01 01 d0 are the key 66000, and the bytes of every key give that key back.

        Would fail if `key_number` read the bytes in another order than `key_bytes` writes them.
        """
        self.assertEqual(66000, key_number(hexadecimal("000101d0")))
        self.assertEqual(0x01020304, key_number(hexadecimal("01020304")))

        for key in (0, 180, 66000, 0x01020304, 0xFF000000, 2**32 - 1):
            with self.subTest(key=key):
                self.assertEqual(key, key_number(key_bytes(key)))

    def test_bytes_of_another_length_are_rejected(self) -> None:
        """No bytes and 5 bytes raise an AssertionError, as a key of the playground has 4 bytes.

        Would fail if bytes of any length were read as a number, which gives 0 for no bytes and a number above
        the largest key for 5 bytes.
        """
        for key in (b"", hexadecimal("0000000000"), hexadecimal("0102030405")):
            with self.subTest(key=key.hex()):
                with self.assertRaises(AssertionError):
                    key_number(key)

    def test_key_outside_of_the_range_is_rejected(self) -> None:
        """The keys -1 and 2**32 raise a ValueError whose message names the key.

        Would fail if a key of 5 bytes or a negative key were turned into bytes, or if the message did not say
        which key is wrong.
        """
        for key in (-1, 2**32):
            with self.subTest(key=key):
                with self.assertRaisesRegex(ValueError, f"key {key} "):
                    key_bytes(key)


class DistinctKeysTest(unittest.TestCase):
    """Which keys the playground stores."""

    def test_duplicates_are_kept_once_in_the_order_of_their_first_occurrence(
        self,
    ) -> None:
        """Of the keys 0x07000000, 0x01020304, 0x07000000, 0x01020304 the distinct keys are 0x07000000 and
        0x01020304, in this order.

        Would fail if the distinct keys were sorted, or kept in the order of their last occurrence.
        """
        self.assertEqual(
            (0x07000000, 0x01020304),
            distinct_keys([0x07000000, 0x01020304, 0x07000000, 0x01020304]),
        )
        self.assertEqual((), distinct_keys([]))

    def test_keys_from_a_generator_are_all_read(self) -> None:
        """Keys that can be read only once, as from a generator, are all returned and all stored.

        Would fail if the keys were read once for the range check and were used up before they are stored.
        """
        self.assertEqual(tuple(K), distinct_keys(key for key in K))

        tree: AdaptiveRadixTree[int] = build_tree(key for key in K)
        self.assertEqual(4, tree.size())

    def test_key_outside_of_the_range_is_rejected(self) -> None:
        """The keys 2**32 and -1 among valid keys raise a ValueError whose message names the key.

        Would fail if a key outside the range reached the tree, or if only the first key were checked.
        """
        for key in (2**32, -1):
            with self.subTest(key=key):
                # the list of distinct keys rejects the key:
                with self.assertRaisesRegex(ValueError, f"key {key} "):
                    distinct_keys([0x01020304, key])
                # so does everything that is built from that list:
                with self.assertRaisesRegex(ValueError, f"key {key} "):
                    build_tree([0x01020304, key])
                with self.assertRaisesRegex(ValueError, f"key {key} "):
                    insert_steps([0x01020304, key])
                with self.assertRaisesRegex(ValueError, f"key {key} "):
                    sizes([0x01020304, key])

    def test_at_most_64_distinct_keys_are_accepted(self) -> None:
        """64 distinct keys are accepted; 65 raise a ValueError whose message names the 65 keys and the limit of 64.

        Would fail if the limit were checked with >= instead of >, or if the message did not say how many keys are
        allowed.
        """
        # exactly as many keys as the playground stores:
        self.assertEqual(tuple(range(64)), distinct_keys(range(64)))
        self.assertEqual(64, build_tree(range(64)).size())

        # one key more is rejected by everything that takes keys:
        with self.assertRaisesRegex(ValueError, "65 keys.* 64"):
            distinct_keys(range(65))
        with self.assertRaisesRegex(ValueError, "65 keys.* 64"):
            build_tree(range(65))
        with self.assertRaisesRegex(ValueError, "65 keys.* 64"):
            insert_steps(range(65))
        with self.assertRaisesRegex(ValueError, "65 keys.* 64"):
            sizes(range(65))

    def test_duplicates_do_not_count_towards_the_limit(self) -> None:
        """128 keys of which 64 are distinct are accepted.

        Would fail if the limit were checked against the number of given keys instead of the distinct ones.
        """
        twice: list[int] = list(range(64)) + list(range(64))

        self.assertEqual(tuple(range(64)), distinct_keys(twice))
        self.assertEqual(64, build_tree(twice).size())


class BuildTreeTest(unittest.TestCase):
    """The tree the playground builds from its keys."""

    def test_every_key_is_stored_as_its_own_value(self) -> None:
        """The tree of the reference keys, one of them given twice, stores four keys, each with itself as its value,
        and no other key.

        Would fail if a key were stored under other bytes than `key_bytes` gives, or with another value.
        """
        tree: AdaptiveRadixTree[int] = build_tree(K + [0x01020305])

        self.assertEqual(4, tree.size())
        for key in K:
            with self.subTest(key=hex(key)):
                self.assertEqual([key], list(tree.get(key_bytes(key))))
        self.assertEqual([], list(tree.get(key_bytes(0x01020306))))

    def test_no_keys_build_an_empty_tree(self) -> None:
        """An empty list of keys builds a tree that stores nothing and has no root.

        Would fail if building a tree needed at least one key.
        """
        tree: AdaptiveRadixTree[int] = build_tree([])

        self.assertEqual(0, tree.size())
        self.assertIsNone(tree.structure())

    def test_structure_of_the_reference_tree(self) -> None:
        """The tree of the reference keys has the three inner nodes drawn at the top of this module.

        Would fail if the keys were stored with another byte order, which gives another tree than the one all
        expectations of this module are written for.
        """
        # the node below 01 02 03 with the two leaves that differ in their last byte only:
        lowest: tuple = (
            "Node4",
            b"",
            (
                (0x04, ("Leaf", hexadecimal("01020304"))),
                (0x05, ("Leaf", hexadecimal("01020305"))),
            ),
        )
        # the node below 01: all its keys continue with 02, which is its prefix:
        middle: tuple = (
            "Node4",
            hexadecimal("02"),
            ((0x03, lowest), (0x09, ("Leaf", hexadecimal("01020909")))),
        )
        # the root branches on the first byte, and 07 leads to a leaf at once:
        root: tuple = (
            "Node4",
            b"",
            ((0x01, middle), (0x07, ("Leaf", hexadecimal("07000000")))),
        )

        self.assertEqual(root, build_tree(K).structure())


class InsertStepsTest(unittest.TestCase):
    """What each insert of the playground did."""

    def test_events_of_the_reference_keys(self) -> None:
        """The four inserts of the reference keys make the first leaf, split that leaf, and split a prefix twice.

        Would fail if the events of an insert were attached to another key, or if an insert ran on another tree
        than the one of the keys before it.
        """
        steps: tuple[InsertStep, ...] = insert_steps(K)
        self.assertEqual(K, [step.key for step in steps])

        # 01020304 is the first key and becomes the root:
        self.assertEqual((FirstLeaf(0),), steps[0].events)

        # 01020305 meets the leaf 01020304: the new node has the three equal bytes as its prefix and branches on
        # the last byte:
        self.assertEqual(
            (LeafSplit(0, hexadecimal("010203"), 0x04, 0x05),), steps[1].events
        )

        # 01020909 leaves the prefix 01 02 03 at its third byte: the new node keeps 01 02 and branches on 03
        # against 09, so nothing of the prefix remains in the old node:
        self.assertEqual(
            (PrefixSplit(0, hexadecimal("0102"), 0x03, 0x09, b""),), steps[2].events
        )

        # 07000000 leaves the prefix 01 02 at its first byte: the new node has no prefix and branches on 01
        # against 07, and the old node keeps 02:
        self.assertEqual(
            (PrefixSplit(0, b"", 0x01, 0x07, hexadecimal("02")),), steps[3].events
        )

    def test_fifth_child_grows_the_node(self) -> None:
        """Of the keys 0x00000000 to 0x00000004 the fifth finds a full Node4 with the prefix 00 00 00, which grows
        into a Node16 before it takes the new leaf.

        Would fail if the events of an insert were cut after the first one, or given in another order.
        """
        steps: tuple[InsertStep, ...] = insert_steps(range(0x00000000, 0x00000005))
        self.assertEqual(5, len(steps))

        # the fourth key still fits into the Node4:
        prefix: bytes = hexadecimal("000000")
        self.assertEqual(
            (PrefixMatched(0, "Node4", prefix), LeafAdded(3, "Node4", 0x03)),
            steps[3].events,
        )

        # the fifth key does not:
        self.assertEqual(0x00000004, steps[4].key)
        self.assertEqual(
            (
                PrefixMatched(0, "Node4", prefix),
                NodeGrown(3, "Node4", "Node16"),
                LeafAdded(3, "Node16", 0x04),
            ),
            steps[4].events,
        )

    def test_duplicates_give_no_step(self) -> None:
        """A key given a second time has no step: three given keys of which two are distinct give two steps.

        Would fail if a duplicate were inserted again, which gives a step that replaces a value.
        """
        steps: tuple[InsertStep, ...] = insert_steps(
            [0x01020304, 0x01020305, 0x01020304]
        )

        self.assertEqual([0x01020304, 0x01020305], [step.key for step in steps])
        self.assertEqual((), insert_steps([]))

    def test_step_k_is_the_insert_into_the_tree_of_the_keys_before_it(self) -> None:
        """The events of the k-th step are those of putting the k-th key into `build_tree` of the keys before it,
        for the reference keys and for random keys that share beginnings.

        Would fail if the tree after the first k steps were not the tree of the first k distinct keys, e.g. if the
        keys were inserted in another order than given.
        """
        for keys in [tuple(K)] + [key_set.keys for key_set in clustered_key_sets()]:
            with self.subTest(keys=len(keys)):
                steps: tuple[InsertStep, ...] = insert_steps(keys)
                self.assertEqual(keys, tuple(step.key for step in steps))

                for k, key in enumerate(keys):
                    # build the tree of the keys before the k-th one and insert the k-th key into it:
                    tree: AdaptiveRadixTree[int] = build_tree(keys[:k])
                    events: list[InsertEvent] = tree.put(key_bytes(key), key).events
                    self.assertEqual(tuple(events), steps[k].events)

                    # that gives the tree of the first k + 1 keys:
                    self.assertEqual(
                        build_tree(keys[: k + 1]).structure(), tree.structure()
                    )

    def test_steps_of_the_first_keys_do_not_change_when_keys_follow(self) -> None:
        """The steps of the first k reference keys are the first k steps of all reference keys.

        Would fail if a step held nodes of the tree instead of values, as later inserts change the nodes.
        """
        steps: tuple[InsertStep, ...] = insert_steps(K)

        for k in range(len(K) + 1):
            with self.subTest(k=k):
                self.assertEqual(steps[:k], insert_steps(K[:k]))


class LookupPathTest(unittest.TestCase):
    """The way of a key through the tree and how it ends."""

    def test_stored_key_below_three_nodes(self) -> None:
        """The lookup of 0x01020305 in the reference tree visits the root (byte 01), the node with the prefix 02
        (byte 03) and the node below 01 02 03 (byte 05), and finds the key.

        Would fail if the start of a node included its prefix, or if the byte of a step were taken before the
        prefix instead of after it.
        """
        lookup: Lookup = lookup_path(build_tree(K), 0x01020305)

        self.assertEqual(
            (
                LookupStep(b"", "Node4", b"", True, 0x01, True),
                LookupStep(
                    hexadecimal("01"), "Node4", hexadecimal("02"), True, 0x03, True
                ),
                LookupStep(hexadecimal("010203"), "Node4", b"", True, 0x05, True),
            ),
            lookup.steps,
        )
        self.assertEqual(FOUND, lookup.outcome)
        self.assertTrue(lookup.found)
        self.assertEqual(0x01020305, lookup.leaf_key)

    def test_node_has_no_child_for_the_last_byte(self) -> None:
        """The lookup of 0x01020306 goes the same way as 0x01020305 and ends at the third node, which has no child
        for the byte 06.

        Would fail if a missing child were reported as a leaf with another key, or if the last step were left out.
        """
        lookup: Lookup = lookup_path(build_tree(K), 0x01020306)

        self.assertEqual(3, len(lookup.steps))
        self.assertEqual(
            LookupStep(hexadecimal("010203"), "Node4", b"", True, 0x06, False),
            lookup.steps[2],
        )
        self.assertEqual(NO_CHILD, lookup.outcome)
        self.assertFalse(lookup.found)
        self.assertIsNone(lookup.leaf_key)

    def test_key_leaves_the_prefix_of_a_node(self) -> None:
        """The lookup of 0x01030304 ends at the second node: after 01 the key continues with 03, the prefix of the
        node is 02. The step of that node has no byte and no child.

        Would fail if the prefix were skipped without comparing it, which leads on to the leaf 01020304.
        """
        lookup: Lookup = lookup_path(build_tree(K), 0x01030304)

        self.assertEqual(
            (
                LookupStep(b"", "Node4", b"", True, 0x01, True),
                LookupStep(
                    hexadecimal("01"), "Node4", hexadecimal("02"), False, None, False
                ),
            ),
            lookup.steps,
        )
        self.assertEqual(PREFIX_DIFFERS, lookup.outcome)
        self.assertFalse(lookup.found)
        self.assertIsNone(lookup.leaf_key)

    def test_leaf_holds_another_key(self) -> None:
        """The lookup of 0x07000001 reaches the leaf 07000000 after one step, as the root leads to that leaf by the
        first byte alone (lazy expansion), and the leaf holds another key.

        Would fail if a key counted as found once a leaf is reached, without comparing the whole key.
        """
        lookup: Lookup = lookup_path(build_tree(K), 0x07000001)

        self.assertEqual(
            (LookupStep(b"", "Node4", b"", True, 0x07, True),), lookup.steps
        )
        self.assertEqual(OTHER_KEY, lookup.outcome)
        self.assertFalse(lookup.found)
        self.assertEqual(0x07000000, lookup.leaf_key)

    def test_root_has_no_child_for_the_first_byte(self) -> None:
        """The lookup of 0x09000000 ends at the root, which has children for 01 and 07 only.

        Would fail if the byte 09 were confused with the child 09 of the node below 01.
        """
        lookup: Lookup = lookup_path(build_tree(K), 0x09000000)

        self.assertEqual(
            (LookupStep(b"", "Node4", b"", True, 0x09, False),), lookup.steps
        )
        self.assertEqual(NO_CHILD, lookup.outcome)
        self.assertIsNone(lookup.leaf_key)

    def test_empty_tree(self) -> None:
        """A lookup in a tree without keys visits no node and says that the tree is empty.

        Would fail if the lookup read the root of an empty tree as a node.
        """
        self.assertEqual(
            Lookup((), EMPTY_TREE, None), lookup_path(build_tree([]), 0x01020304)
        )
        self.assertFalse(lookup_path(build_tree([]), 0x01020304).found)

    def test_tree_of_one_key(self) -> None:
        """In a tree of one key the root is a leaf: the lookup of that key finds it without a step, and the lookup
        of another key reaches the same leaf and says that it holds another key.

        Would fail if a root that is a leaf were treated as an inner node or as an empty tree.
        """
        tree: AdaptiveRadixTree[int] = build_tree([0x01020304])

        self.assertEqual(Lookup((), FOUND, 0x01020304), lookup_path(tree, 0x01020304))
        self.assertEqual(
            Lookup((), OTHER_KEY, 0x01020304), lookup_path(tree, 0x07000000)
        )

    def test_node_types_and_prefixes_of_larger_nodes(self) -> None:
        """In the tree of the keys 0x00000000 to 0x00000004 the only step of a lookup names a Node16 with the
        prefix 00 00 00 and takes the fourth byte of the key.

        Would fail if a step always named a Node4, or if the byte were taken at the position of the node's start
        instead of after its prefix.
        """
        tree: AdaptiveRadixTree[int] = build_tree(range(0x00000000, 0x00000005))

        self.assertEqual(
            Lookup(
                (LookupStep(b"", "Node16", hexadecimal("000000"), True, 0x04, True),),
                FOUND,
                0x00000004,
            ),
            lookup_path(tree, 0x00000004),
        )

    def test_lookup_agrees_with_the_tree(self) -> None:
        """For random keys that share beginnings, a lookup finds a key exactly when the tree yields a value for it,
        for stored keys and for keys that are not stored; a found key is the key of the reached leaf.

        Would fail if the way read from the nodes differed from the way the tree itself goes, e.g. at a prefix or
        at a leaf reached by lazy expansion.
        """
        for number, key_set in enumerate(clustered_key_sets()):
            with self.subTest(key_set=number):
                tree: AdaptiveRadixTree[int] = build_tree(key_set.keys)

                # every stored key is found:
                for key in key_set.keys:
                    self.assertEqual(FOUND, lookup_path(tree, key).outcome)

                # the other keys are found exactly when the tree has them:
                for key in key_set.probes:
                    lookup: Lookup = lookup_path(tree, key)
                    stored: bool = list(tree.get(key_bytes(key))) == [key]
                    self.assertEqual(stored, lookup.found)
                    self.assertEqual(stored, key in key_set.keys)
                    if lookup.found:
                        self.assertEqual(key, lookup.leaf_key)

    def test_key_outside_of_the_range_is_rejected(self) -> None:
        """The lookups of the keys 2**32 and -1 raise a ValueError, in a tree with keys and in an empty one.

        Would fail if the key were checked only after the test for an empty tree.
        """
        for key in (2**32, -1):
            with self.subTest(key=key):
                with self.assertRaisesRegex(ValueError, f"key {key} "):
                    lookup_path(build_tree(K), key)
                with self.assertRaisesRegex(ValueError, f"key {key} "):
                    lookup_path(build_tree([]), key)


class LayoutTest(unittest.TestCase):
    """Where the nodes and the leaves of a tree stand in a picture."""

    def test_nodes_of_the_reference_tree(self) -> None:
        """The three inner nodes of the reference tree come each before the nodes below it: the root in row 0 over
        the leaves 0 to 3, the node below 01 with the prefix 02 in row 2 over the leaves 0 to 2, and the node below
        01 02 03 in row 3 over the leaves 0 and 1.

        Would fail if the row of a node ignored its prefix, or if a node spanned its own leaves only and not those
        of the nodes below it.
        """
        placed: TreeLayout = layout(build_tree(K))

        self.assertEqual(
            (
                PlacedNode(b"", "Node4", b"", 0, (0x01, 0x07), 0, 3),
                PlacedNode(
                    hexadecimal("01"), "Node4", hexadecimal("02"), 2, (0x03, 0x09), 0, 2
                ),
                PlacedNode(hexadecimal("010203"), "Node4", b"", 3, (0x04, 0x05), 0, 1),
            ),
            placed.nodes,
        )

    def test_leaves_of_the_reference_tree(self) -> None:
        """The four leaves of the reference tree stand in the order of their keys, each with the row of the node it
        hangs below and its byte there: 01020304 and 01020305 below row 3, 01020909 below row 2, 07000000 below
        the root.

        Would fail if a leaf named the row of the root instead of its own parent, or if the leaves came in the
        order of the inserts.
        """
        # insert the keys in another order than the one of their numbers:
        placed: TreeLayout = layout(
            build_tree([0x07000000, 0x01020909, 0x01020305, 0x01020304])
        )

        self.assertEqual(
            (
                PlacedLeaf(0x01020304, 0, 3, 0x04),
                PlacedLeaf(0x01020305, 1, 3, 0x05),
                PlacedLeaf(0x01020909, 2, 2, 0x09),
                PlacedLeaf(0x07000000, 3, 0, 0x07),
            ),
            placed.leaves,
        )

    def test_empty_tree_and_tree_of_one_key(self) -> None:
        """An empty tree has no nodes and no leaves; a tree of one key has one leaf at position 0 without a parent
        row and without a byte, and no inner node.

        Would fail if the layout needed an inner node as the root.
        """
        self.assertEqual(TreeLayout((), ()), layout(build_tree([])))
        self.assertEqual(
            TreeLayout((), (PlacedLeaf(0x01020304, 0, None, None),)),
            layout(build_tree([0x01020304])),
        )

    def test_leaves_are_in_the_order_of_their_keys(self) -> None:
        """For random keys that share beginnings, the leaves are the stored keys in ascending order at the
        positions 0, 1, 2, ..., and the byte of a leaf is the byte of its key at the row of its parent.

        Would fail if the children of a node were visited in the order in which they were added, as a Node48 keeps
        them, or if a leaf named a byte of another position of its key.
        """
        for number, key_set in enumerate(clustered_key_sets()):
            with self.subTest(key_set=number):
                placed: TreeLayout = layout(build_tree(key_set.keys))

                # the keys from the left and their positions:
                self.assertEqual(
                    sorted(key_set.keys), [leaf.key for leaf in placed.leaves]
                )
                self.assertEqual(
                    list(range(len(key_set.keys))),
                    [leaf.position for leaf in placed.leaves],
                )

                # a leaf below an inner node hangs at the byte its key has in the row of that node:
                for leaf in placed.leaves:
                    if leaf.parent_row is not None:
                        self.assertEqual(
                            key_bytes(leaf.key)[leaf.parent_row], leaf.byte
                        )

    def test_rows_and_spans_of_the_nodes(self) -> None:
        """For random keys that share beginnings, the row of every node is the length of its start plus the length
        of its prefix and lies between 0 and 3; a node spans exactly the leaves whose keys begin with its start and
        its prefix, so its span contains the spans of the nodes below it; its child bytes are ascending.

        Would fail if the last leaf of a node were not set after its subtrees were placed, or if a start lacked
        the prefix or the byte of a node above.
        """
        for number, key_set in enumerate(clustered_key_sets()):
            with self.subTest(key_set=number):
                placed: TreeLayout = layout(build_tree(key_set.keys))

                for node in placed.nodes:
                    # the row is the position of the byte the node branches on:
                    self.assertEqual(len(node.start) + len(node.prefix), node.row)
                    self.assertTrue(0 <= node.row <= KEY_BYTES - 1)
                    self.assertEqual(sorted(node.child_bytes), list(node.child_bytes))

                    # the leaves below the node are those whose keys begin like the node:
                    beginning: bytes = node.start + node.prefix
                    below: list[int] = [
                        leaf.position
                        for leaf in placed.leaves
                        if key_bytes(leaf.key).startswith(beginning)
                    ]
                    self.assertEqual(
                        list(range(node.first_leaf, node.last_leaf + 1)), below
                    )

                    # every node whose start continues that beginning stands below the node and within its span:
                    for other in placed.nodes:
                        if other.start.startswith(beginning) and other is not node:
                            self.assertGreater(other.row, node.row)
                            self.assertLessEqual(node.first_leaf, other.first_leaf)
                            self.assertLessEqual(other.last_leaf, node.last_leaf)

    def test_every_node_of_the_tree_is_placed_once(self) -> None:
        """For random keys that share beginnings, the layout has as many nodes of each type as the statistics of
        the tree count, one leaf per key, and no two nodes with the same start.

        Would fail if a subtree were left out or placed twice.
        """
        for number, key_set in enumerate(clustered_key_sets()):
            with self.subTest(key_set=number):
                tree: AdaptiveRadixTree[int] = build_tree(key_set.keys)
                placed: TreeLayout = layout(tree)
                statistics: TreeStatistics = tree.statistics()

                # count the placed nodes by their type; the statistics list the types without nodes as well:
                placed_by_type: Counter[str] = Counter(
                    node.node_type for node in placed.nodes
                )
                self.assertEqual(
                    {name: count for name, count in statistics.nodes.items() if count},
                    dict(placed_by_type),
                )
                self.assertEqual(statistics.keys, len(placed.leaves))
                self.assertEqual(
                    len(placed.nodes), len({node.start for node in placed.nodes})
                )

    def test_layout_does_not_depend_on_the_order_of_the_inserts(self) -> None:
        """For random keys that share beginnings, the keys inserted in ascending, descending and random order give
        the same layout.

        Would fail if the layout followed the arrays of a node, which a Node48 fills in the order of the inserts.
        """
        for number, key_set in enumerate(clustered_key_sets()):
            with self.subTest(key_set=number):
                expected: TreeLayout = layout(build_tree(key_set.keys))

                self.assertEqual(expected, layout(build_tree(sorted(key_set.keys))))
                self.assertEqual(
                    expected, layout(build_tree(sorted(key_set.keys, reverse=True)))
                )

    def test_node48_of_the_layout(self) -> None:
        """The 17 keys 0x00000000 to 0x00000010, inserted in descending order, give one Node48 with the prefix
        00 00 00 in row 3 over the leaves 0 to 16, with the child bytes 00 to 10 in ascending order.

        Would fail if the type of a placed node were always Node4, or its children came in the order of the
        inserts.
        """
        placed: TreeLayout = layout(build_tree(range(0x00000010, -1, -1)))

        self.assertEqual(
            (
                PlacedNode(
                    b"", "Node48", hexadecimal("000000"), 3, tuple(range(0x11)), 0, 16
                ),
            ),
            placed.nodes,
        )
        self.assertEqual(PlacedLeaf(0x00000010, 16, 3, 0x10), placed.leaves[16])


class NodeTypeNameTest(unittest.TestCase):
    """The smallest node type for a number of children."""

    def test_smallest_type_at_the_limits_of_each_type(self) -> None:
        """1 and 4 children fit a Node4, 5 and 16 a Node16, 17 and 48 a Node48, 49 and 256 a Node256.

        Would fail if a limit were checked with < instead of <=, which puts a full node into the next larger type.
        """
        expected: dict[int, str] = {
            1: "Node4",
            4: "Node4",
            5: "Node16",
            16: "Node16",
            17: "Node48",
            48: "Node48",
            49: "Node256",
            256: "Node256",
        }
        for children, name in expected.items():
            with self.subTest(children=children):
                self.assertEqual(name, node_type_name(children))

    def test_more_than_256_children_are_rejected(self) -> None:
        """257 children raise a ValueError whose message names the number, as no node holds that many.

        Would fail if the largest type were returned for any number of children.
        """
        with self.assertRaisesRegex(ValueError, "257"):
            node_type_name(257)

    def test_fewer_than_1_child_is_rejected(self) -> None:
        """0 and -1 children raise a ValueError whose message names the number, as an inner node has at least one
        child.

        Would fail if a number below 1 were answered with the smallest type, the Node4.
        """
        for children in (0, -1):
            with self.subTest(children=children):
                with self.assertRaisesRegex(ValueError, f"{children} children"):
                    node_type_name(children)


def by_name(variants: tuple[VariantSizes, ...]) -> dict[str, VariantSizes]:
    """Returns the sizes of the variants by the name of the variant."""
    return {variant.name: variant for variant in variants}


# a radix trie built by the tests to count the nodes of the variants without the rules of `sizes`: an inner node is
# a dict from each next byte to the child below it, and a leaf is its key as a number:
Trie: TypeAlias = "dict[int, Trie | int]"


def full_trie(keys: tuple[int, ...]) -> Trie | None:
    """Returns the radix trie of the given keys with one inner node per byte of every key, i.e. 4 levels of inner
    nodes above the leaves: the tree without lazy expansion and without path compression. None for no keys.
    """
    if not keys:
        return None
    root: Trie = {}
    for key in keys:
        # walk down the first three bytes of the key and create the inner nodes that are missing:
        node: Trie = root
        for byte in key.to_bytes(4, "big")[:3]:
            child: Trie | int = node.setdefault(byte, {})
            assert isinstance(child, dict), "the first three levels hold inner nodes"
            node = child
        # the node of the last byte points to the leaf:
        node[key & 0xFF] = key
    return root


def keys_below(node: Trie | int) -> int:
    """Returns the number of keys in the subtree of a node; a leaf holds one key."""
    if isinstance(node, int):
        return 1
    return sum(keys_below(child) for child in node.values())


def with_lazy_expansion(node: Trie | int) -> Trie | int:
    """Returns a copy of the subtree of a node with lazy expansion: every inner node whose subtree holds exactly
    one key is removed, so the leaf of that key takes the place of the topmost such node.
    """
    if isinstance(node, int):
        return node
    if keys_below(node) == 1:
        # follow the only way down to the leaf:
        (child,) = node.values()
        return with_lazy_expansion(child)
    return {byte: with_lazy_expansion(child) for byte, child in node.items()}


def with_path_compression(node: Trie | int) -> Trie | int:
    """Returns a copy of the subtree of a node with path compression: every inner node with exactly one child that
    is an inner node is removed (it is merged into that child); an inner node whose one child is a leaf stays.
    """
    if isinstance(node, int):
        return node
    compressed: Trie = {
        byte: with_path_compression(child) for byte, child in node.items()
    }
    if len(compressed) == 1:
        (child,) = compressed.values()
        if isinstance(child, dict):
            return child
    return compressed


def inner_nodes(node: Trie | int | None) -> list[Trie]:
    """Returns the inner nodes of the subtree of a node, each before the nodes below it; none for an empty tree."""
    if node is None or isinstance(node, int):
        return []
    below: list[Trie] = [node]
    for child in node.values():
        below.extend(inner_nodes(child))
    return below


def counted(node: Trie | int | None) -> tuple[dict[str, int], int]:
    """Returns the inner nodes of the subtree of a node by their type, and their bytes; a node has the smallest
    type that holds its children: up to 4, 16, 48 or 256."""
    nodes: dict[str, int] = node_counts()
    node_bytes: int = 0
    for inner in inner_nodes(node):
        # the type and the bytes of the node follow from the number of its children:
        children: int = len(inner)
        if children <= 4:
            name, size = "Node4", NODE4_BYTES
        elif children <= 16:
            name, size = "Node16", NODE16_BYTES
        elif children <= 48:
            name, size = "Node48", NODE48_BYTES
        else:
            name, size = "Node256", NODE256_BYTES
        nodes[name] += 1
        node_bytes += size
    return nodes, node_bytes


class SizesTest(unittest.TestCase):
    """The inner nodes of the adaptive radix tree and of its variants."""

    def test_six_variants_in_their_order(self) -> None:
        """The sizes come in the order: adaptive radix tree, without path compression, without lazy expansion,
        without both, radix trie on demand, radix trie in advance.

        Would fail if a variant were missing or two variants changed places, which mixes up the rows of the table
        the playground shows.
        """
        self.assertEqual(
            [
                "adaptive radix tree",
                "without path compression",
                "without lazy expansion",
                "without both",
                "radix trie, nodes of 256 pointers created on demand",
                "radix trie, nodes of 256 pointers built in advance",
            ],
            [variant.name for variant in sizes(K)],
        )
        self.assertEqual(
            [
                BOTH,
                NO_PATH_COMPRESSION,
                NO_LAZY_EXPANSION,
                NEITHER,
                TRIE_ON_DEMAND,
                TRIE_IN_ADVANCE,
            ],
            [variant.name for variant in sizes([])],
        )

    def test_every_variant_lists_the_four_node_types(self) -> None:
        """Every one of the six variants has exactly the entries Node4, Node16, Node48 and Node256 in its nodes,
        for no key, for the reference keys and for 49 keys below one node; the two radix tries have 0 nodes of
        the three smaller types.

        Would fail if a variant listed only the types it has nodes of, so that reading the number of its Node4
        stops with a KeyError.
        """
        names: list[str] = ["Node4", "Node16", "Node48", "Node256"]

        for keys in ([], K, list(range(0x00000000, 0x00000031))):
            with self.subTest(keys=len(keys)):
                variants: tuple[VariantSizes, ...] = sizes(keys)
                self.assertEqual(6, len(variants))

                # the entries of every variant, in the order from the smallest type to the largest:
                for variant in variants:
                    self.assertEqual(names, list(variant.nodes), variant.name)

                # a radix trie has nodes of 256 pointers only:
                for trie in variants[4:]:
                    self.assertEqual(
                        [0, 0, 0], [trie.nodes[name] for name in names[:3]], trie.name
                    )

    def test_sizes_of_the_reference_keys(self) -> None:
        """The reference keys need 3 inner nodes in the adaptive radix tree, 4 without path compression, 5 without
        lazy expansion, 8 without both, and 8 nodes of 256 pointers in a radix trie created on demand.

        Would fail if the rule of a variant counted the wrong beginnings of the keys, e.g. if lazy expansion and
        path compression were swapped.
        """
        variants: dict[str, VariantSizes] = by_name(sizes(K))

        # the beginnings of the keys 01020304, 01020305, 01020909, 07000000 with their keys and following bytes:
        #
        #   beginning   keys   bytes that follow
        #   (none)      4      01, 07
        #   01          3      02
        #   0102        3      03, 09
        #   010203      2      04, 05
        #   010209      1      09
        #   07          1      00
        #   0700        1      00
        #   070000      1      00
        #
        # the adaptive radix tree has a node where at least 2 bytes follow: (none), 0102, 010203:
        self.assertEqual(node_counts(node4=3), variants[BOTH].nodes)
        self.assertEqual(3, variants[BOTH].inner_nodes)
        self.assertEqual(156, variants[BOTH].inner_node_bytes)

        # without path compression there is a node where at least 2 keys begin: 01 comes on top:
        self.assertEqual(node_counts(node4=4), variants[NO_PATH_COMPRESSION].nodes)
        self.assertEqual(208, variants[NO_PATH_COMPRESSION].inner_node_bytes)

        # without lazy expansion every leaf hangs below a node of the last byte: 010209 and 070000 come on top of
        # the three nodes of the adaptive radix tree; the nodes 07 and 0700 on the way are compressed away:
        self.assertEqual(node_counts(node4=5), variants[NO_LAZY_EXPANSION].nodes)
        self.assertEqual(260, variants[NO_LAZY_EXPANSION].inner_node_bytes)

        # without both there is a node at each of the 8 beginnings, and none has more than 4 children:
        self.assertEqual(node_counts(node4=8), variants[NEITHER].nodes)
        self.assertEqual(416, variants[NEITHER].inner_node_bytes)

        # the radix trie on demand has the same 8 nodes, each with 256 pointers: 8 * 2064 bytes:
        self.assertEqual(node_counts(node256=8), variants[TRIE_ON_DEMAND].nodes)
        self.assertEqual(16512, variants[TRIE_ON_DEMAND].inner_node_bytes)

        # the radix trie in advance has every node of the four levels:
        self.assertEqual(16_843_009, variants[TRIE_IN_ADVANCE].inner_nodes)
        self.assertEqual(34_763_970_576, variants[TRIE_IN_ADVANCE].inner_node_bytes)

    def test_sizes_of_one_key(self) -> None:
        """The single key 180 needs no inner node in the adaptive radix tree and none without path compression, one
        node without lazy expansion, and four without both or in a radix trie on demand.

        Would fail if a beginning with one key counted as a node of the adaptive radix tree, or if the node above
        a leaf were missing without lazy expansion.
        """
        variants: dict[str, VariantSizes] = by_name(sizes([180]))

        # the key is a leaf as the root, with or without path compression:
        self.assertEqual(node_counts(), variants[BOTH].nodes)
        self.assertEqual(0, variants[BOTH].inner_node_bytes)
        self.assertEqual(0, variants[NO_PATH_COMPRESSION].inner_nodes)

        # without lazy expansion the leaf hangs below one node, whose prefix is 00 00 00:
        self.assertEqual(node_counts(node4=1), variants[NO_LAZY_EXPANSION].nodes)
        self.assertEqual(52, variants[NO_LAZY_EXPANSION].inner_node_bytes)

        # without both and in the radix trie there is one node per byte of the key:
        self.assertEqual(node_counts(node4=4), variants[NEITHER].nodes)
        self.assertEqual(208, variants[NEITHER].inner_node_bytes)
        self.assertEqual(node_counts(node256=4), variants[TRIE_ON_DEMAND].nodes)
        self.assertEqual(8256, variants[TRIE_ON_DEMAND].inner_node_bytes)

    def test_sizes_of_no_key(self) -> None:
        """Without keys every variant has no inner node and 0 bytes, except the radix trie built in advance.

        Would fail if the root of a radix trie on demand were counted before a key needs it.
        """
        variants: dict[str, VariantSizes] = by_name(sizes([]))

        for name in (BOTH, NO_PATH_COMPRESSION, NO_LAZY_EXPANSION, NEITHER):
            with self.subTest(variant=name):
                self.assertEqual(node_counts(), variants[name].nodes)
                self.assertEqual(0, variants[name].inner_node_bytes)
        self.assertEqual(node_counts(node256=0), variants[TRIE_ON_DEMAND].nodes)
        self.assertEqual(0, variants[TRIE_ON_DEMAND].inner_node_bytes)
        self.assertEqual(NODES_IN_ADVANCE, variants[TRIE_IN_ADVANCE].inner_nodes)

    def test_trie_in_advance_does_not_depend_on_the_keys(self) -> None:
        """The radix trie built in advance has 1 + 256 + 65,536 + 16,777,216 nodes of 2064 bytes for no key, one
        key and 64 keys.

        Would fail if the levels were counted from 256 on, without the root, or with a fifth level for the leaves.
        """
        nodes: int = 1 + 256 + 65_536 + 16_777_216
        self.assertEqual(NODES_IN_ADVANCE, nodes)

        for keys in ([], [180], list(range(0xFFFFFFC0, 0x100000000))):
            with self.subTest(keys=len(keys)):
                in_advance: VariantSizes = by_name(sizes(keys))[TRIE_IN_ADVANCE]
                self.assertEqual(node_counts(node256=nodes), in_advance.nodes)
                self.assertEqual(nodes * NODE256_BYTES, in_advance.inner_node_bytes)

    def test_sizes_of_49_keys_below_one_node(self) -> None:
        """The 49 keys 0x00000000 to 0x00000030 differ in their last byte only: the adaptive radix tree is one
        Node256 with the prefix 00 00 00, with or without lazy expansion; without path compression three Node4
        with one child each lead to it; the radix trie on demand has 4 nodes.

        Would fail if the type of a node followed from the number of keys below it instead of the number of
        different bytes, which makes the three nodes above the Node256 too large.
        """
        keys: range = range(0x00000000, 0x00000031)
        variants: dict[str, VariantSizes] = by_name(sizes(keys))

        # the tree itself: 49 children do not fit a Node48:
        self.assertEqual(
            ("Node256", hexadecimal("000000")), (build_tree(keys).structure() or ())[:2]
        )

        # the beginnings (none), 00 and 0000 have 49 keys and one following byte, 000000 has 49 following bytes.
        # with path compression only 000000 is a node; every leaf hangs below it, so lazy expansion saves nothing:
        self.assertEqual(node_counts(node256=1), variants[BOTH].nodes)
        self.assertEqual(2064, variants[BOTH].inner_node_bytes)
        self.assertEqual(node_counts(node256=1), variants[NO_LAZY_EXPANSION].nodes)
        self.assertEqual(2064, variants[NO_LAZY_EXPANSION].inner_node_bytes)

        # without path compression the three beginnings above are nodes of one child: 3 * 52 + 2064 bytes:
        self.assertEqual(
            node_counts(node4=3, node256=1), variants[NO_PATH_COMPRESSION].nodes
        )
        self.assertEqual(2220, variants[NO_PATH_COMPRESSION].inner_node_bytes)
        self.assertEqual(node_counts(node4=3, node256=1), variants[NEITHER].nodes)
        self.assertEqual(2220, variants[NEITHER].inner_node_bytes)

        # the radix trie on demand has the same four nodes, all of 256 pointers:
        self.assertEqual(node_counts(node256=4), variants[TRIE_ON_DEMAND].nodes)
        self.assertEqual(8256, variants[TRIE_ON_DEMAND].inner_node_bytes)

    def test_node_type_follows_the_number_of_children(self) -> None:
        """Keys that differ in their last byte only give one node of the adaptive radix tree: a Node4 for 4 keys, a
        Node16 for 5 and 16, a Node48 for 17 and 48, a Node256 for 49, each with the bytes of its type.

        Would fail if every counted node were a Node4, or if the bytes of a type were those of another type.
        """
        expected: dict[int, tuple[dict[str, int], int]] = {
            4: (node_counts(node4=1), NODE4_BYTES),
            5: (node_counts(node16=1), NODE16_BYTES),
            16: (node_counts(node16=1), NODE16_BYTES),
            17: (node_counts(node48=1), NODE48_BYTES),
            48: (node_counts(node48=1), NODE48_BYTES),
            49: (node_counts(node256=1), NODE256_BYTES),
        }
        for number_of_keys, (nodes, node_bytes) in expected.items():
            with self.subTest(number_of_keys=number_of_keys):
                adaptive: VariantSizes = by_name(sizes(range(number_of_keys)))[BOTH]
                self.assertEqual(nodes, adaptive.nodes)
                self.assertEqual(node_bytes, adaptive.inner_node_bytes)

    def test_adaptive_radix_tree_equals_the_statistics_of_the_built_tree(self) -> None:
        """For the reference keys and for random keys that share beginnings, the computed nodes per type and bytes
        of the adaptive radix tree are those the statistics of the built tree count.

        Would fail if the rule "at least 2 different bytes follow a beginning" did not describe the nodes the tree
        really has.
        """
        for keys in [tuple(K)] + [key_set.keys for key_set in clustered_key_sets()]:
            with self.subTest(keys=len(keys)):
                adaptive: VariantSizes = by_name(sizes(keys))[BOTH]
                statistics: TreeStatistics = build_tree(keys).statistics()

                self.assertEqual(statistics.nodes, adaptive.nodes)
                self.assertEqual(statistics.inner_node_bytes, adaptive.inner_node_bytes)
                self.assertEqual(statistics.inner_nodes, adaptive.inner_nodes)

    def test_each_optimization_removes_nodes(self) -> None:
        """For random keys that share beginnings, the adaptive radix tree has at most as many inner nodes as each
        of the variants without one optimization, these have at most as many as the variant without both, and that
        one has as many nodes as the radix trie on demand.

        Would fail if a variant counted beginnings the variant without both does not have, or if the radix trie on
        demand counted other beginnings than the variant without both.
        """
        for number, key_set in enumerate(clustered_key_sets()):
            with self.subTest(key_set=number):
                variants: dict[str, VariantSizes] = by_name(sizes(key_set.keys))
                adaptive: int = variants[BOTH].inner_nodes
                neither: int = variants[NEITHER].inner_nodes

                # one optimization switched off never saves nodes, both switched off never save more:
                for name in (NO_PATH_COMPRESSION, NO_LAZY_EXPANSION):
                    self.assertLessEqual(adaptive, variants[name].inner_nodes)
                    self.assertLessEqual(variants[name].inner_nodes, neither)
                    self.assertLessEqual(
                        variants[BOTH].inner_node_bytes,
                        variants[name].inner_node_bytes,
                    )

                # without both the tree is a radix trie on demand with smaller nodes:
                self.assertEqual(neither, variants[TRIE_ON_DEMAND].inner_nodes)
                self.assertLessEqual(
                    variants[NEITHER].inner_node_bytes,
                    variants[TRIE_ON_DEMAND].inner_node_bytes,
                )

    def test_optimizations_below_a_shared_beginning(self) -> None:
        """The keys 0x0a0b0c01, 0x0a0b0c02, 0x0a0b0d00 and 0x0a0e0000 all begin with 0a and three of them with
        0a 0b: they need 3 inner nodes in the adaptive radix tree, 4 without path compression, 5 without lazy
        expansion and 7 without both, so each optimization alone removes other nodes than the other one.

        Would fail if a node above the first branching, which only path compression removes, were dropped without
        path compression as well, or if the node above a single leaf at the last byte, which only lazy expansion
        removes, were dropped without lazy expansion as well.
        """
        keys: list[int] = [0x0A0B0C01, 0x0A0B0C02, 0x0A0B0D00, 0x0A0E0000]
        variants: dict[str, VariantSizes] = by_name(sizes(keys))

        # the radix trie with one node per byte, whose children are the bytes that follow the beginning:
        #
        #   beginning   keys   bytes that follow
        #   (none)      4      0a
        #   0a          4      0b, 0e
        #   0a0b        3      0c, 0d
        #   0a0b0c      2      01, 02
        #   0a0b0d      1      00
        #   0a0e        1      00
        #   0a0e00      1      00
        #
        # without both, all 7 beginnings are nodes of at most 2 children: 7 * 52 bytes:
        self.assertEqual(node_counts(node4=7), variants[NEITHER].nodes)
        self.assertEqual(364, variants[NEITHER].inner_node_bytes)
        self.assertEqual(node_counts(node256=7), variants[TRIE_ON_DEMAND].nodes)
        self.assertEqual(14448, variants[TRIE_ON_DEMAND].inner_node_bytes)

        # lazy expansion alone removes the nodes above a single key, 0a0b0d, 0a0e and 0a0e00; the root stays with
        # its one child 0a. 4 nodes remain: (none), 0a, 0a0b, 0a0b0c:
        self.assertEqual(node_counts(node4=4), variants[NO_PATH_COMPRESSION].nodes)
        self.assertEqual(208, variants[NO_PATH_COMPRESSION].inner_node_bytes)

        # path compression alone removes the nodes with one child that is an inner node, (none) and 0a0e; 0a0b0d and
        # 0a0e00 stay, as their one child is a leaf. 5 nodes remain: 0a, 0a0b, 0a0b0c, 0a0b0d, 0a0e00:
        self.assertEqual(node_counts(node4=5), variants[NO_LAZY_EXPANSION].nodes)
        self.assertEqual(260, variants[NO_LAZY_EXPANSION].inner_node_bytes)

        # both together leave the nodes at which the keys branch: 0a, 0a0b, 0a0b0c:
        self.assertEqual(node_counts(node4=3), variants[BOTH].nodes)
        self.assertEqual(156, variants[BOTH].inner_node_bytes)

        # the built tree has these three nodes; the root took the byte 0a as its prefix:
        structure: tuple = build_tree(keys).structure() or ()
        self.assertEqual(("Node4", hexadecimal("0a")), structure[:2])
        self.assertEqual(3, build_tree(keys).statistics().inner_nodes)

    def test_variants_equal_a_radix_trie_transformed_by_the_optimizations(
        self,
    ) -> None:
        """For the reference keys, 49 keys below one node, keys below a shared beginning and random keys that share
        beginnings, the nodes per type and the bytes of the four variants of the tree are those of a radix trie
        built here with one node per byte of every key, from which lazy expansion removes the inner nodes above a
        single key and path compression the inner nodes with one child that is an inner node; the radix trie on
        demand has as many nodes as that trie, of 2064 bytes each.

        Would fail if the rule of a variant in `sizes` kept or dropped a node the optimization does not, or took
        the type of a node from another number than the children the node has in that variant.
        """
        key_sets: list[tuple[int, ...]] = [
            tuple(K),
            tuple(range(0x00000000, 0x00000031)),
            (0x0A0B0C01, 0x0A0B0C02, 0x0A0B0D00, 0x0A0E0000),
        ] + [key_set.keys for key_set in clustered_key_sets()]

        for number, keys in enumerate(key_sets):
            with self.subTest(key_set=number, keys=len(keys)):
                variants: dict[str, VariantSizes] = by_name(sizes(keys))

                # the trie without both optimizations, and the tries with one of them and with both; with both,
                # lazy expansion comes first:
                neither: Trie | None = full_trie(keys)
                lazy: Trie | int | None = (
                    None if neither is None else with_lazy_expansion(neither)
                )
                tries: dict[str, Trie | int | None] = {
                    NEITHER: neither,
                    NO_PATH_COMPRESSION: lazy,
                    NO_LAZY_EXPANSION: (
                        None if neither is None else with_path_compression(neither)
                    ),
                    BOTH: None if lazy is None else with_path_compression(lazy),
                }

                # the transformed tries are trees of these keys: the full trie has one node per beginning of a
                # key, and with both optimizations every inner node branches:
                self.assertEqual(
                    len(
                        {key_bytes(key)[:length] for key in keys for length in range(4)}
                    ),
                    len(inner_nodes(neither)),
                )
                for trie in tries.values():
                    self.assertEqual(len(keys), 0 if trie is None else keys_below(trie))
                for node in inner_nodes(tries[BOTH]):
                    self.assertGreaterEqual(len(node), 2)

                # the nodes by type and their bytes, variant by variant:
                for name, trie in tries.items():
                    nodes, node_bytes = counted(trie)
                    self.assertEqual(nodes, variants[name].nodes, name)
                    self.assertEqual(node_bytes, variants[name].inner_node_bytes, name)

                # the radix trie on demand: the nodes of the full trie, each with 256 pointers:
                on_demand: int = len(inner_nodes(neither))
                self.assertEqual(
                    node_counts(node256=on_demand), variants[TRIE_ON_DEMAND].nodes
                )
                self.assertEqual(
                    on_demand * NODE256_BYTES,
                    variants[TRIE_ON_DEMAND].inner_node_bytes,
                )

    def test_duplicates_count_once(self) -> None:
        """The reference keys given twice, in another order, have the sizes of the reference keys.

        Would fail if a key given twice counted as two keys with one beginning, which makes a node without path
        compression out of a single key.
        """
        self.assertEqual(sizes(K), sizes(K + list(reversed(K))))
        self.assertEqual(sizes([180]), sizes([180, 180]))


# 17 partial keys in no particular order: every 37th byte. In hexadecimal digits: 00, 25, 4a, 6f, 94, b9, de, 03,
# 28, 4d, 72, 97, bc, e1, 06, 2b and, as the 17th, 50:
EVERY_37TH: list[int] = [37 * number % 256 for number in range(17)]


def child_keys(node: InnerNode[int]) -> list[str]:
    """Returns the keys of the leaves below a node in hexadecimal digits, in the order of their partial keys."""
    keys: list[str] = []
    for _, child in node.children():
        assert isinstance(
            child, Leaf
        ), "the children of a node of the node view are leaves"
        keys.append(child.key.hex())
    return keys


class BuildNodeTest(unittest.TestCase):
    """The single inner node the node view shows."""

    def test_node4_of_the_example_of_the_paper(self) -> None:
        """The partial keys 2, 0, 3, 255 build a Node4 without a prefix whose key bytes are 0, 2, 3, 255, sorted,
        with the leaves of the bytes 00, 02, 03, ff at the same positions; each leaf holds its byte as its key and
        as its value.

        Would fail if the children stood in the order in which they were added, or if a pointer led to the leaf of
        another byte than the key byte at its position.
        """
        node: InnerNode[int] = build_node([2, 0, 3, 255])
        # a Node4 with its four key bytes, sorted:
        assert isinstance(node, Node4)
        self.assertEqual(b"", node.prefix)
        self.assertEqual([0, 2, 3, 255], node.keys)

        # the pointers at the same positions lead to the leaves of these bytes:
        self.assertEqual(
            [Leaf(b"\x00", 0), Leaf(b"\x02", 2), Leaf(b"\x03", 3), Leaf(b"\xff", 255)],
            node.child_pointers,
        )
        self.assertEqual(["00", "02", "03", "ff"], child_keys(node))

    def test_no_partial_keys_build_an_empty_node4(self) -> None:
        """No partial keys build a Node4 without children.

        Would fail if a node needed at least one child, or if the node of no children were not a Node4.
        """
        node: InnerNode[int] = build_node([])

        self.assertIs(Node4, type(node))
        self.assertEqual(0, node.number_of_children())
        self.assertEqual([], node.children())

    def test_node_type_at_the_limits_of_each_type(self) -> None:
        """4 partial keys build a Node4, 5 and 16 a Node16, 17 and 48 a Node48, 49 and 256 a Node256, each with all
        its children in the order of their partial keys.

        Would fail if a node were replaced by the next larger type one child too early or too late, or if children
        were lost when a node is replaced.
        """
        # per number of children the type of the node:
        expected: list[tuple[int, type]] = [
            (1, Node4),
            (4, Node4),
            (5, Node16),
            (16, Node16),
            (17, Node48),
            (48, Node48),
            (49, Node256),
            (256, Node256),
        ]
        for children, node_type in expected:
            with self.subTest(children=children):
                # the first bytes of a fixed random order of all 256 bytes:
                partial_keys: list[int] = random.Random(65).sample(range(256), children)
                node: InnerNode[int] = build_node(partial_keys)

                # the type, and every child below its partial key:
                self.assertIs(node_type, type(node))
                self.assertEqual(children, node.number_of_children())
                self.assertEqual(
                    [bytes([byte]).hex() for byte in sorted(partial_keys)],
                    child_keys(node),
                )
                self.assertEqual(
                    sorted(partial_keys), [byte for byte, _ in node.children()]
                )

    def test_node256_of_all_bytes_has_every_pointer_in_use(self) -> None:
        """The 256 partial keys 255 down to 0 build a Node256 whose pointer at each position leads to the leaf of
        that byte.

        Would fail if the smallest or the largest byte were rejected, or if a pointer stood at another position
        than its byte.
        """
        node: InnerNode[int] = build_node(range(255, -1, -1))

        assert isinstance(node, Node256)
        self.assertTrue(node.is_full())
        self.assertEqual(
            [Leaf(bytes([byte]), byte) for byte in range(256)], node.child_pointers
        )

    def test_duplicates_are_added_once(self) -> None:
        """The partial keys 7, 1, 7, 1, 9 build a Node4 of the three children 01, 07, 09; five partial keys of which
        four are distinct stay in a Node4.

        Would fail if a partial key given twice were added twice, or counted towards the capacity of the node.
        """
        node: InnerNode[int] = build_node([7, 1, 7, 1, 9])
        self.assertIs(Node4, type(node))
        self.assertEqual(["01", "07", "09"], child_keys(node))

        # four distinct partial keys among five do not fill more than a Node4:
        four: InnerNode[int] = build_node([4, 3, 2, 1, 4])
        self.assertIs(Node4, type(four))
        self.assertEqual(["01", "02", "03", "04"], child_keys(four))

    def test_partial_keys_from_a_generator(self) -> None:
        """Partial keys that can be read only once, as from a generator, are all added.

        Would fail if the partial keys were read once for a check and were used up before their children are added.
        """
        node: InnerNode[int] = build_node(byte for byte in [2, 0, 3, 255, 9])

        self.assertIs(Node16, type(node))
        self.assertEqual(["00", "02", "03", "09", "ff"], child_keys(node))

    def test_number_that_is_no_byte_is_rejected(self) -> None:
        """The partial keys 256 and -1, alone or after valid partial keys, raise a ValueError whose message names
        the number.

        Would fail if a number outside of 0 to 255 reached a node, where -1 would be read as the last position of
        an array, or if the message did not say which number is wrong.
        """
        for byte in (256, -1):
            with self.subTest(byte=byte):
                with self.assertRaisesRegex(ValueError, f"^{byte} is not a byte"):
                    build_node([byte])
                with self.assertRaisesRegex(ValueError, f"^{byte} is not a byte"):
                    build_node([0, 255, byte])

    def test_node48_keeps_the_sorted_children_of_its_node16_and_appends(self) -> None:
        """Of 17 partial keys, every 37th byte, the Node48 holds the pointers of the first 16 in the sorted order of
        the Node16 it replaced, and the 17th child, 50, behind them; the child index holds for a byte the position
        of its pointer and nothing for a byte without a child.

        Would fail if the Node48 kept its pointers in the order in which the children were added to the Node16, if
        the 17th child were sorted in, or if an entry of the child index led to another pointer.
        """
        self.assertEqual(0x50, EVERY_37TH[16])
        node: InnerNode[int] = build_node(EVERY_37TH)
        assert isinstance(node, Node48)
        # the pointers: the 16 of the Node16, sorted, and then the 17th child:
        pointers: list[str] = []
        for child in node.child_pointers:
            assert isinstance(child, Leaf)
            pointers.append(child.key.hex())
        self.assertEqual(
            [
                "00",
                "03",
                "06",
                "25",
                "28",
                "2b",
                "4a",
                "4d",
                "6f",
                "72",
                "94",
                "97",
                "b9",
                "bc",
                "de",
                "e1",
                "50",
            ],
            pointers,
        )

        # the child index: the position of the pointer of a byte, nothing for a byte without a child:
        self.assertEqual(256, len(node.child_index))
        self.assertEqual(3, node.child_index[0x25])
        self.assertEqual(16, node.child_index[0x50])
        self.assertIsNone(node.child_index[0x26])
        self.assertEqual(17, sum(position is not None for position in node.child_index))
