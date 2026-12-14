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
"""Tests for the adaptive radix tree (ART): its four node types, its inserts, its lookups and its sizes."""

from __future__ import annotations

import contextlib
import io
import itertools
import random
import unittest
from typing import Any

from system.indexes.adaptive_radix_tree import (
    NODE_TYPES,
    AdaptiveRadixTree,
    Descended,
    FirstLeaf,
    InnerNode,
    InsertEvent,
    InsertInfo,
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
    ValueReplaced,
)

# the four children of the example of Figure 5 of the paper; their partial keys are 0, 2, 3 and 255:
CHILD_A: Leaf[str] = Leaf(b"a", "a")
CHILD_B: Leaf[str] = Leaf(b"b", "b")
CHILD_C: Leaf[str] = Leaf(b"c", "c")
CHILD_D: Leaf[str] = Leaf(b"d", "d")


def leaf(key_hex: str) -> tuple:
    """Returns the structure of a leaf, see :meth:`AdaptiveRadixTree.structure`.

    @param key_hex: the key of the leaf in hexadecimal digits
    @return: the structure
    """
    return ("Leaf", bytes.fromhex(key_hex))


def tree_of(key_length: int, *keys_hex: str) -> AdaptiveRadixTree[str]:
    """Returns a tree with the given keys, inserted in the given order; the value of a key is its hexadecimal text.

    @param key_length: the length of the keys in bytes
    @param keys_hex: the keys in hexadecimal digits
    @return: the tree
    """
    tree: AdaptiveRadixTree[str] = AdaptiveRadixTree[str](key_length)
    for key_hex in keys_hex:
        tree.put(bytes.fromhex(key_hex), key_hex)
    return tree


def figure_5_node(node_type: type[InnerNode]) -> InnerNode[str]:
    """Returns a node with the children of Figure 5 of the paper, added in the order b, a, c, d.

    @param node_type: the type of the node
    @return: the node
    """
    node: InnerNode[str] = node_type()
    node.add_child(2, CHILD_B)
    node.add_child(0, CHILD_A)
    node.add_child(3, CHILD_C)
    node.add_child(255, CHILD_D)
    return node


def shown(tree: AdaptiveRadixTree) -> str:
    """Returns what :meth:`AdaptiveRadixTree.show` prints.

    @param tree: the tree
    @return: the printed text
    """
    output: io.StringIO = io.StringIO()
    with contextlib.redirect_stdout(output):
        tree.show()
    return output.getvalue()


def inner_nodes_of(tree: AdaptiveRadixTree) -> list[InnerNode]:
    """Returns all inner nodes of a tree, read from its node objects.

    @param tree: the tree
    @return: the inner nodes, in no particular order
    """
    found: list[InnerNode] = []
    to_visit: list[InnerNode | Leaf | None] = [tree.root]
    while to_visit:
        node: InnerNode | Leaf | None = to_visit.pop()
        if isinstance(node, InnerNode):
            found.append(node)
            to_visit.extend(child for _, child in node.children())
    return found


def expected_node_type(number_of_children: int) -> str:
    """Returns the name of the smallest node type that holds a number of children.

    @param number_of_children: the number of children, at least 2
    @return: the name of the type
    """
    if number_of_children <= 4:
        return "Node4"
    if number_of_children <= 16:
        return "Node16"
    if number_of_children <= 48:
        return "Node48"
    return "Node256"


def expected_structure(keys: set[bytes], depth: int = 0) -> tuple:
    """Returns the structure an adaptive radix tree must have for a set of keys, derived from the keys alone and
    without the tree: an inner node stands exactly where the keys continue with at least two different bytes.

    @param keys: the keys below one node, not empty; they are equal in their first ``depth`` bytes
    @param depth: the number of bytes used on the way to that node
    @return: the structure, in the form of :meth:`AdaptiveRadixTree.structure`
    """
    # a single key hangs as a leaf directly below the last node it shares with another key:
    if len(keys) == 1:
        return ("Leaf", next(iter(keys)))

    # the keys branch at the first position at which they continue with different bytes; the equal bytes before
    # it are the compressed prefix of the node:
    branch: int = depth
    while len({key[branch] for key in keys}) == 1:
        branch += 1
    prefix: bytes = next(iter(keys))[depth:branch]

    # one child per byte at the branching position, each with the keys that continue with this byte:
    groups: dict[int, set[bytes]] = {}
    for key in keys:
        groups.setdefault(key[branch], set()).add(key)
    return (
        expected_node_type(len(groups)),
        prefix,
        tuple(
            (byte, expected_structure(groups[byte], branch + 1))
            for byte in sorted(groups)
        ),
    )


def node_types_and_prefixes(structure: tuple) -> tuple[set[str], set[bytes]]:
    """Returns the names of the inner node types and the prefixes that occur in a structure.

    @param structure: the structure, in the form of :meth:`AdaptiveRadixTree.structure`
    @return: the names of the types and the prefixes
    """
    types: set[str] = set()
    prefixes: set[bytes] = set()
    to_visit: list[tuple] = [structure]
    while to_visit:
        node: tuple = to_visit.pop()
        if node[0] != "Leaf":
            types.add(node[0])
            prefixes.add(node[1])
            to_visit.extend(child for _, child in node[2])
    return types, prefixes


def clustered_key_sets() -> dict[str, tuple[int, list[bytes]]]:
    """Returns sets of keys that lie close together, so that they share beginnings and fill nodes of every type.
    Keys with every byte drawn from all 256 values would share almost nothing.

    @return: for each name of a set the key length and the distinct keys, in a shuffled order that is the same on
    every run
    """
    generator: random.Random = random.Random(65)

    # every byte from four values: many shared beginnings and only small nodes:
    small_alphabet: set[bytes] = {
        bytes(generator.choice((0, 1, 7, 255)) for _ in range(4)) for _ in range(60)
    }

    # the numbers 1000 to 1299, most significant byte first: they share the two bytes 00 00 and fill the nodes of
    # the last byte with 24, 256 and 20 children:
    dense_range: set[bytes] = {
        number.to_bytes(4, "big") for number in range(1000, 1300)
    }

    # six bytes: two fixed bytes after the first one give a prefix, a byte from twelve values gives nodes of more
    # than four children:
    mixed: set[bytes] = {
        bytes(
            (
                generator.choice((1, 2)),
                9,
                9,
                generator.choice(range(12)),
                generator.choice((0, 5)),
                generator.choice(range(30)),
            )
        )
        for _ in range(300)
    }

    # a set has no fixed order from run to run, so sort the keys before shuffling them:
    key_sets: dict[str, tuple[int, list[bytes]]] = {}
    for name, key_length, keys in (
        ("small alphabet", 4, small_alphabet),
        ("dense range", 4, dense_range),
        ("mixed", 6, mixed),
    ):
        ordered: list[bytes] = sorted(keys)
        generator.shuffle(ordered)
        key_sets[name] = (key_length, ordered)
    return key_sets


def tree_of_keys(key_length: int, keys: list[bytes]) -> AdaptiveRadixTree[int]:
    """Returns a tree with the given keys, inserted in the given order; the value of a key is its position.

    @param key_length: the length of the keys in bytes
    @param keys: the keys
    @return: the tree
    """
    tree: AdaptiveRadixTree[int] = AdaptiveRadixTree[int](key_length)
    for position, key in enumerate(keys):
        tree.put(key, position)
    return tree


class NodeTypesTest(unittest.TestCase):
    """The mapping from partial keys to children, the same for all four node types."""

    def test_capacities_and_sizes_of_the_paper(self) -> None:
        """The four types hold 4, 16, 48 and 256 children and take 52, 160, 656 and 2064 bytes (Table I of the
        paper), and NODE_TYPES lists them smallest first.

        Would fail if a size counted the header, the keys or the pointers with another width, or if the order of the
        types changed.
        """
        self.assertEqual((Node4, Node16, Node48, Node256), NODE_TYPES)
        self.assertEqual(
            [4, 16, 48, 256], [node_type.CAPACITY for node_type in NODE_TYPES]
        )
        self.assertEqual(
            [52, 160, 656, 2064], [node_type.BYTES for node_type in NODE_TYPES]
        )

    def test_find_child_of_present_and_absent_partial_keys(self) -> None:
        """A node with children for the partial keys 255, 0 and 17 returns exactly these children, and None for the
        partial keys next to them.

        Would fail if the smallest or the largest partial key were not stored, or if an absent partial key led to
        the child of another one.
        """
        for node_type in NODE_TYPES:
            with self.subTest(node_type=node_type.__name__):
                # a node with three children, the largest partial key added first:
                node: InnerNode[str] = node_type()
                node.add_child(255, CHILD_A)
                node.add_child(0, CHILD_B)
                node.add_child(17, CHILD_C)

                # the three partial keys lead to their children:
                self.assertIs(CHILD_A, node.find_child(255))
                self.assertIs(CHILD_B, node.find_child(0))
                self.assertIs(CHILD_C, node.find_child(17))
                self.assertEqual(3, node.number_of_children())

                # their neighbours have no child:
                for absent in (1, 16, 18, 254):
                    self.assertIsNone(node.find_child(absent))

    def test_node_without_children_finds_nothing(self) -> None:
        """A new node has no children: no partial key leads to a child.

        Would fail if a new node came with a child for some partial key, e.g. by an array filled with position 0.
        """
        for node_type in NODE_TYPES:
            with self.subTest(node_type=node_type.__name__):
                node: InnerNode[str] = node_type()

                self.assertEqual([], node.children())
                self.assertEqual(0, node.number_of_children())
                for byte in (0, 1, 255):
                    self.assertIsNone(node.find_child(byte))

    def test_children_are_ordered_by_partial_key(self) -> None:
        """Children added for the partial keys 200, 3, 255 and 0 are returned in the order 0, 3, 200, 255.

        Would fail if the children came in the order in which they were added.
        """
        for node_type in NODE_TYPES:
            with self.subTest(node_type=node_type.__name__):
                node: InnerNode[str] = node_type()
                node.add_child(200, CHILD_C)
                node.add_child(3, CHILD_B)
                node.add_child(255, CHILD_D)
                node.add_child(0, CHILD_A)

                self.assertEqual(
                    [(0, CHILD_A), (3, CHILD_B), (200, CHILD_C), (255, CHILD_D)],
                    node.children(),
                )

    def test_replace_child_changes_one_child_only(self) -> None:
        """Replacing the child of partial key 2 leaves the other three children and the number of children as they
        are.

        Would fail if the new child were added next to the old one, or if it took the place of another child.
        """
        replacement: Leaf[str] = Leaf(b"e", "e")
        for node_type in NODE_TYPES:
            with self.subTest(node_type=node_type.__name__):
                node: InnerNode[str] = figure_5_node(node_type)

                node.replace_child(2, replacement)

                self.assertIs(replacement, node.find_child(2))
                self.assertEqual(
                    [(0, CHILD_A), (2, replacement), (3, CHILD_C), (255, CHILD_D)],
                    node.children(),
                )
                self.assertEqual(4, node.number_of_children())

    def test_node_is_full_exactly_at_its_capacity(self) -> None:
        """A node is full with 4, 16, 48 and 256 children, and not with one child less.

        Would fail if a node counted as full one child early or late, so that it grew too early or overflowed.
        """
        capacities: dict[str, int] = {
            "Node4": 4,
            "Node16": 16,
            "Node48": 48,
            "Node256": 256,
        }
        for node_type in NODE_TYPES:
            with self.subTest(node_type=node_type.__name__):
                capacity: int = capacities[node_type.__name__]

                # one child less than the capacity:
                node: InnerNode[str] = node_type()
                for byte in range(capacity - 1):
                    node.add_child(byte, Leaf(bytes([byte]), "value"))
                self.assertFalse(node.is_full())

                # the last child fills the node:
                node.add_child(capacity - 1, Leaf(bytes([capacity - 1]), "value"))
                self.assertTrue(node.is_full())
                self.assertEqual(capacity, node.number_of_children())

    def test_full_node_takes_no_further_child(self) -> None:
        """Adding a child to a full Node4, Node16 or Node48 raises an AssertionError.

        Would fail if a full node silently took a child beyond the size its type stands for.
        """
        for node_type in (Node4, Node16, Node48):
            with self.subTest(node_type=node_type.__name__):
                node: InnerNode[str] = node_type()
                for byte in range(node_type.CAPACITY):
                    node.add_child(byte, Leaf(bytes([byte]), "value"))

                with self.assertRaises(AssertionError):
                    node.add_child(255, CHILD_D)

    def test_partial_key_takes_one_child_only(self) -> None:
        """Adding a second child for a partial key that has a child raises an AssertionError.

        Would fail if the second child were stored next to the first one or silently took its place.
        """
        for node_type in NODE_TYPES:
            with self.subTest(node_type=node_type.__name__):
                node: InnerNode[str] = node_type()
                node.add_child(7, CHILD_A)

                with self.assertRaises(AssertionError):
                    node.add_child(7, CHILD_B)

    def test_replace_child_needs_a_child_to_replace(self) -> None:
        """Replacing the child of a partial key that has no child raises an AssertionError, and the node keeps its
        children as they are.

        Would fail if a node type added the new child instead, or replaced the child of another partial key.
        """
        for node_type in NODE_TYPES:
            with self.subTest(node_type=node_type.__name__):
                node: InnerNode[str] = figure_5_node(node_type)

                # the partial keys 1 and 254 lie between the stored ones and have no child:
                for absent in (1, 254):
                    with self.assertRaises(AssertionError):
                        node.replace_child(absent, Leaf(b"e", "e"))

                # the four children are untouched:
                self.assertEqual(
                    [(0, CHILD_A), (2, CHILD_B), (3, CHILD_C), (255, CHILD_D)],
                    node.children(),
                )


class NodeLayoutTest(unittest.TestCase):
    """The arrays of the four node types for the example of Figure 5 of the paper: the partial keys 0, 2, 3 and 255
    lead to the children a, b, c and d, which are added in the order b, a, c, d."""

    def test_node4_and_node16_keep_keys_and_children_sorted(self) -> None:
        """A Node4 and a Node16 hold the partial keys 0, 2, 3, 255 in this order and the children a, b, c, d at the
        same positions.

        Would fail if the keys stood in the order in which they were added, or if a child did not move along with
        its key.
        """
        for node_type in (Node4, Node16):
            with self.subTest(node_type=node_type.__name__):
                node: InnerNode[str] = figure_5_node(node_type)
                assert isinstance(node, (Node4, Node16))

                self.assertEqual([0, 2, 3, 255], node.keys)
                self.assertEqual(
                    [CHILD_A, CHILD_B, CHILD_C, CHILD_D], node.child_pointers
                )

    def test_node48_indexes_children_in_the_order_they_were_added(self) -> None:
        """A Node48 holds the children in the order b, a, c, d, and its child index of 256 entries holds the
        positions 1, 0, 2 and 3 at the partial keys 0, 2, 3 and 255 and nothing elsewhere.

        Would fail if the children were sorted, or if the child index held a position at a partial key without a
        child.
        """
        node: InnerNode[str] = figure_5_node(Node48)
        assert isinstance(node, Node48)

        # the pointers stand in the order in which the children were added:
        self.assertEqual([CHILD_B, CHILD_A, CHILD_C, CHILD_D], node.child_pointers)

        # the child index leads from each partial key to the position of its child:
        self.assertEqual(256, len(node.child_index))
        self.assertEqual(1, node.child_index[0])
        self.assertEqual(0, node.child_index[2])
        self.assertEqual(2, node.child_index[3])
        self.assertEqual(3, node.child_index[255])

        # all other entries of the child index are empty:
        self.assertEqual(
            [0, 2, 3, 255],
            [
                byte
                for byte, position in enumerate(node.child_index)
                if position is not None
            ],
        )

    def test_node48_tells_position_0_from_no_child(self) -> None:
        """A Node48 with one child, at position 0 of its pointers, finds no child for any other partial key.

        Would fail if an empty entry of the child index were read as position 0, which is the first child.
        """
        node: Node48[str] = Node48[str]()
        node.add_child(7, CHILD_A)

        self.assertEqual(0, node.child_index[7])
        self.assertIs(CHILD_A, node.find_child(7))
        for absent in (0, 6, 8, 255):
            self.assertIsNone(node.find_child(absent))
        self.assertEqual([(7, CHILD_A)], node.children())

    def test_node256_holds_each_child_at_its_partial_key(self) -> None:
        """A Node256 holds the children a, b, c, d at the positions 0, 2, 3 and 255 of its 256 pointers, and the
        other 252 pointers are empty.

        Would fail if the children were packed at the beginning of the array, as in the smaller node types.
        """
        node: InnerNode[str] = figure_5_node(Node256)
        assert isinstance(node, Node256)

        # the four children stand at their partial keys:
        self.assertEqual(256, len(node.child_pointers))
        self.assertIs(CHILD_A, node.child_pointers[0])
        self.assertIs(CHILD_B, node.child_pointers[2])
        self.assertIs(CHILD_C, node.child_pointers[3])
        self.assertIs(CHILD_D, node.child_pointers[255])

        # everything else is empty:
        self.assertEqual(
            252, sum(1 for pointer in node.child_pointers if pointer is None)
        )


class NodeGrowthTest(unittest.TestCase):
    """The replacement of a node by a node of the next larger type."""

    def test_each_type_grows_into_the_next_with_prefix_and_children(self) -> None:
        """A full Node4 grows into a Node16, that one into a Node48 and that one into a Node256; each keeps the
        prefix and all pairs of partial key and child.

        Would fail if growing skipped a type, lost the prefix, or lost or renumbered a child.
        """
        # a full Node4 with a prefix; its partial keys go down from 255, so they are not added in sorted order:
        children: list[Leaf[str]] = [
            Leaf(bytes([byte]), f"value {byte}") for byte in range(256)
        ]
        node: InnerNode[str] = Node4[str](b"\x07\x08")
        for byte in range(255, 251, -1):
            node.add_child(byte, children[byte])

        # grow three times; before each further growth fill the node up to the capacity of its type:
        steps: list[tuple[type[InnerNode], int]] = [
            (Node16, 16),
            (Node48, 48),
            (Node256, 256),
        ]
        for larger_type, capacity in steps:
            with self.subTest(larger_type=larger_type.__name__):
                smaller: InnerNode[str] = node
                pairs: list[tuple[int, InnerNode[str] | Leaf[str]]] = smaller.children()

                # the larger node is a new node of the next type with the same prefix and children:
                node = smaller.grown()
                self.assertIs(larger_type, type(node))
                self.assertIsNot(smaller, node)
                self.assertEqual(b"\x07\x08", node.prefix)
                self.assertEqual(pairs, node.children())
                for byte, child in pairs:
                    self.assertIs(child, node.find_child(byte))

                # fill it with the next smaller partial keys:
                for byte in range(255 - len(pairs), 255 - capacity, -1):
                    node.add_child(byte, children[byte])
                self.assertTrue(node.is_full())

        # the Node256 holds all 256 children at their partial keys:
        self.assertEqual(list(enumerate(children)), node.children())

    def test_node256_does_not_grow(self) -> None:
        """Growing a Node256 raises a ValueError, as there is no larger type.

        Would fail if a Node256 returned itself or another node, which hides a mistake of the caller.
        """
        node: InnerNode[str] = figure_5_node(Node256)

        with self.assertRaises(ValueError):
            node.grown()


class TreeBasicsTest(unittest.TestCase):
    """The empty tree, the tree of one key, and the checks of put and get."""

    def test_empty_tree(self) -> None:
        """A new tree has no root, no keys, no structure, only zeros as statistics, and shows as "(empty)".

        Would fail if a new tree came with a node, or if a method did not handle the missing root.
        """
        tree: AdaptiveRadixTree[str] = AdaptiveRadixTree[str](4)

        # no root and no keys:
        self.assertIsNone(tree.root)
        self.assertEqual(0, tree.size())
        self.assertEqual([], list(tree.get(bytes.fromhex("01020304"))))
        self.assertIsNone(tree.structure())

        # all sizes are zero:
        self.assertEqual(
            TreeStatistics(
                keys=0,
                nodes={"Node4": 0, "Node16": 0, "Node48": 0, "Node256": 0},
                inner_node_bytes=0,
                height=0,
            ),
            tree.statistics(),
        )
        self.assertEqual(0, tree.statistics().inner_nodes)

        # the printed tree says that it is empty:
        self.assertEqual("AdaptiveRadixTree:\n\t(empty)\n", shown(tree))

    def test_one_key_is_a_leaf_as_root(self) -> None:
        """The first key becomes a leaf that is the root: the tree has no inner node and the height 0.

        Would fail if the first key created an inner node, which lazy expansion avoids.
        """
        tree: AdaptiveRadixTree[str] = AdaptiveRadixTree[str](4)

        # the insert reports the first leaf:
        info: InsertInfo = tree.put(bytes.fromhex("01020304"), "a")
        self.assertEqual([FirstLeaf(0)], info.events)

        # the root is the leaf with the whole key and the value:
        self.assertEqual(Leaf(bytes.fromhex("01020304"), "a"), tree.root)
        self.assertEqual(leaf("01020304"), tree.structure())
        self.assertEqual(1, tree.size())
        self.assertEqual(["a"], list(tree.get(bytes.fromhex("01020304"))))

        # one key, no inner node:
        self.assertEqual(
            TreeStatistics(
                keys=1,
                nodes={"Node4": 0, "Node16": 0, "Node48": 0, "Node256": 0},
                inner_node_bytes=0,
                height=0,
            ),
            tree.statistics(),
        )
        self.assertEqual("AdaptiveRadixTree:\n\tLeaf 01020304: a\n", shown(tree))

    def test_put_get_and_size(self) -> None:
        """Three keys are found with their own values, a fourth key is not found, and the size is 3.

        Would fail if a lookup returned the value of another key or if the size did not count every new key.
        """
        tree: AdaptiveRadixTree[str] = AdaptiveRadixTree[str](4)
        tree.put(bytes.fromhex("01020304"), "a")
        tree.put(bytes.fromhex("01020305"), "b")
        tree.put(bytes.fromhex("ff000000"), "c")

        self.assertEqual(3, tree.size())
        self.assertEqual(["a"], list(tree.get(bytes.fromhex("01020304"))))
        self.assertEqual(["b"], list(tree.get(bytes.fromhex("01020305"))))
        self.assertEqual(["c"], list(tree.get(bytes.fromhex("ff000000"))))
        self.assertEqual([], list(tree.get(bytes.fromhex("ff000001"))))

    def test_key_length_below_1_is_rejected(self) -> None:
        """A tree for keys of 0 bytes or of a negative length raises a ValueError.

        Would fail if a tree were created whose keys have no byte to branch on.
        """
        for key_length in (0, -1):
            with self.subTest(key_length=key_length):
                with self.assertRaises(ValueError):
                    AdaptiveRadixTree[str](key_length)

    def test_put_rejects_a_key_of_another_length(self) -> None:
        """Putting a key of 3 or of 5 bytes into a tree for keys of 4 bytes raises a ValueError and stores nothing.

        Would fail if a shorter key were stored, which can be the beginning of another key, or if the insert ran
        past the end of a key.
        """
        tree: AdaptiveRadixTree[str] = tree_of(4, "01020304", "01020305")
        before: tuple | None = tree.structure()

        # a key that is too short, one that is too long, and the empty key:
        for key_hex in ("010203", "0102030405", ""):
            with self.subTest(key=key_hex):
                with self.assertRaises(ValueError):
                    tree.put(bytes.fromhex(key_hex), "x")

        # the tree is as before:
        self.assertEqual(2, tree.size())
        self.assertEqual(before, tree.structure())

    def test_get_rejects_a_key_of_another_length_at_the_call(self) -> None:
        """Getting a key of 3 or of 5 bytes from a tree for keys of 4 bytes raises a ValueError at the call of get,
        before the returned iterator is used.

        Would fail if get were a generator, which raises only when its first value is asked for, or if a short key
        were looked up and read past its end.
        """
        tree: AdaptiveRadixTree[str] = tree_of(4, "01020304", "01020305")

        for key_hex in ("010203", "0102030405", ""):
            with self.subTest(key=key_hex):
                with self.assertRaises(ValueError):
                    tree.get(bytes.fromhex(key_hex))

    def test_put_and_get_reject_a_key_that_is_not_of_type_bytes(self) -> None:
        """Putting or getting a bytearray or a string of 4 characters as key of a tree for keys of 4 bytes raises a
        TypeError at the call, and the tree stays empty.

        Would fail if a key were stored that its owner can change afterwards (a bytearray), or whose parts are
        characters instead of bytes (a string), or if get raised only when its iterator is used.
        """
        tree: AdaptiveRadixTree[str] = AdaptiveRadixTree[str](4)

        # the keys have the right length, only their type is wrong; Any lets them pass the type check:
        wrong_keys: list[Any] = [bytearray.fromhex("01020304"), "abcd"]
        for key in wrong_keys:
            with self.subTest(key_type=type(key).__name__):
                with self.assertRaises(TypeError):
                    tree.put(key, "x")
                with self.assertRaises(TypeError):
                    tree.get(key)

        # nothing was stored:
        self.assertIsNone(tree.root)
        self.assertEqual(0, tree.size())

    def test_delete_and_flush_are_not_supported(self) -> None:
        """Deleting a stored key and flushing raise a NotImplementedError, and the key stays in the tree.

        Would fail if one of them did nothing without saying so.
        """
        tree: AdaptiveRadixTree[str] = tree_of(4, "01020304")

        with self.assertRaises(NotImplementedError):
            tree.delete(bytes.fromhex("01020304"))
        with self.assertRaises(NotImplementedError):
            tree.flush()
        self.assertEqual(["01020304"], list(tree.get(bytes.fromhex("01020304"))))

    def test_value_is_copied_on_put(self) -> None:
        """A list stored as a value keeps its content when the caller changes the list afterwards.

        Would fail if the tree stored the object of the caller instead of a copy.
        """
        tree: AdaptiveRadixTree[list[int]] = AdaptiveRadixTree[list[int]](4)
        value: list[int] = [1, 2, 3]

        tree.put(bytes.fromhex("01020304"), value)
        value.append(4)

        self.assertEqual([[1, 2, 3]], list(tree.get(bytes.fromhex("01020304"))))

    def test_value_is_copied_on_replace(self) -> None:
        """A list that replaces the value of a key keeps its content when the caller changes the list afterwards.

        Would fail if only the first value of a key were copied and a replacing value were stored as it is.
        """
        tree: AdaptiveRadixTree[list[int]] = AdaptiveRadixTree[list[int]](4)
        tree.put(bytes.fromhex("01020304"), [1, 2, 3])
        replacement: list[int] = [7, 8]

        tree.put(bytes.fromhex("01020304"), replacement)
        replacement.append(9)

        self.assertEqual([[7, 8]], list(tree.get(bytes.fromhex("01020304"))))


class InsertCasesTest(unittest.TestCase):
    """The cases of an insert, each with the structure of the tree and the events of the insert written by hand.
    The keys have 4 bytes."""

    def test_second_key_splits_the_leaf(self) -> None:
        """The keys 01020304 and 01020305 differ in their last byte only: the second insert puts a Node4 with the
        prefix 010203 in place of the leaf, with both leaves below the partial keys 04 and 05.

        Would fail if the shared bytes became a chain of nodes instead of a prefix, or if the two partial keys were
        reported the wrong way round.
        """
        tree: AdaptiveRadixTree[str] = tree_of(4, "01020304")

        info: InsertInfo = tree.put(bytes.fromhex("01020305"), "b")

        # one event: the leaf was split at depth 0, the three shared bytes are the prefix:
        self.assertEqual(
            [LeafSplit(depth=0, prefix=b"\x01\x02\x03", old_byte=4, new_byte=5)],
            info.events,
        )
        self.assertEqual(
            ("Node4", b"\x01\x02\x03", ((4, leaf("01020304")), (5, leaf("01020305")))),
            tree.structure(),
        )
        self.assertEqual(2, tree.size())

    def test_key_leaving_the_prefix_at_its_last_byte_splits_it(self) -> None:
        """The key 01020909 shares only 0102 of the prefix 010203: a new Node4 with the prefix 0102 stands above
        the old node, which keeps no prefix.

        Would fail if the byte the new node branches on (03) stayed in the prefix of the old node, or if the key
        were added below the old node.
        """
        tree: AdaptiveRadixTree[str] = tree_of(4, "01020304", "01020305")

        info: InsertInfo = tree.put(bytes.fromhex("01020909"), "c")

        self.assertEqual(
            [
                PrefixSplit(
                    depth=0,
                    prefix=b"\x01\x02",
                    old_byte=3,
                    new_byte=9,
                    remaining_prefix=b"",
                )
            ],
            info.events,
        )
        self.assertEqual(
            (
                "Node4",
                b"\x01\x02",
                (
                    (3, ("Node4", b"", ((4, leaf("01020304")), (5, leaf("01020305"))))),
                    (9, leaf("01020909")),
                ),
            ),
            tree.structure(),
        )
        self.assertEqual(3, tree.size())

    def test_key_leaving_the_prefix_at_its_first_byte_splits_it(self) -> None:
        """The key 07000000 shares nothing of the prefix 0102 of the root: a new root without prefix branches on
        01 and 07, and the old root keeps the prefix 02. The tree then has three Node4 in a chain: 156 bytes and
        the height 3.

        Would fail if the old root kept its whole prefix 0102, so that the byte 01 were used twice on the way down.
        """
        tree: AdaptiveRadixTree[str] = tree_of(4, "01020304", "01020305", "01020909")

        info: InsertInfo = tree.put(bytes.fromhex("07000000"), "07000000")

        # the prefix of the root is split before its first byte:
        self.assertEqual(
            [
                PrefixSplit(
                    depth=0,
                    prefix=b"",
                    old_byte=1,
                    new_byte=7,
                    remaining_prefix=b"\x02",
                )
            ],
            info.events,
        )

        # the whole tree:
        self.assertEqual(
            (
                "Node4",
                b"",
                (
                    (
                        1,
                        (
                            "Node4",
                            b"\x02",
                            (
                                (
                                    3,
                                    (
                                        "Node4",
                                        b"",
                                        ((4, leaf("01020304")), (5, leaf("01020305"))),
                                    ),
                                ),
                                (9, leaf("01020909")),
                            ),
                        ),
                    ),
                    (7, leaf("07000000")),
                ),
            ),
            tree.structure(),
        )

        # four keys, three Node4 of 52 bytes each, one below the other:
        self.assertEqual(
            TreeStatistics(
                keys=4,
                nodes={"Node4": 3, "Node16": 0, "Node48": 0, "Node256": 0},
                inner_node_bytes=156,
                height=3,
            ),
            tree.statistics(),
        )
        self.assertEqual(3, tree.statistics().inner_nodes)

        # all four keys are found:
        for key_hex in ("01020304", "01020305", "01020909", "07000000"):
            self.assertEqual([key_hex], list(tree.get(bytes.fromhex(key_hex))))

    def test_prefix_of_three_bytes_is_split_at_each_of_its_bytes(self) -> None:
        """A key that leaves the prefix 0a0b0c at its first, middle or last byte gives a new Node4 with the bytes
        before that byte as prefix; the old node keeps the bytes after it.

        Would fail if the byte at which the key leaves the prefix were kept in one of the two prefixes or if a
        prefix were cut one byte off.
        """
        # the old node below the new one: only its prefix depends on where the prefix was split:
        old_children: tuple = ((1, leaf("0a0b0c01")), (2, leaf("0a0b0c02")))

        # for each new key: the event and the structure of the tree after its insert:
        cases: dict[str, tuple[PrefixSplit, tuple]] = {
            "ff0b0c01": (
                PrefixSplit(0, b"", 0x0A, 0xFF, b"\x0b\x0c"),
                (
                    "Node4",
                    b"",
                    (
                        (0x0A, ("Node4", b"\x0b\x0c", old_children)),
                        (0xFF, leaf("ff0b0c01")),
                    ),
                ),
            ),
            "0aff0c01": (
                PrefixSplit(0, b"\x0a", 0x0B, 0xFF, b"\x0c"),
                (
                    "Node4",
                    b"\x0a",
                    (
                        (0x0B, ("Node4", b"\x0c", old_children)),
                        (0xFF, leaf("0aff0c01")),
                    ),
                ),
            ),
            "0a0bff01": (
                PrefixSplit(0, b"\x0a\x0b", 0x0C, 0xFF, b""),
                (
                    "Node4",
                    b"\x0a\x0b",
                    (
                        (0x0C, ("Node4", b"", old_children)),
                        (0xFF, leaf("0a0bff01")),
                    ),
                ),
            ),
        }
        for key_hex, (event, structure) in cases.items():
            with self.subTest(key=key_hex):
                # a tree of one node with the prefix 0a0b0c:
                tree: AdaptiveRadixTree[str] = tree_of(4, "0a0b0c01", "0a0b0c02")

                info: InsertInfo = tree.put(bytes.fromhex(key_hex), key_hex)

                # the event, the structure, and all three keys are found:
                self.assertEqual([event], info.events)
                self.assertEqual(structure, tree.structure())
                for stored in ("0a0b0c01", "0a0b0c02", key_hex):
                    self.assertEqual([stored], list(tree.get(bytes.fromhex(stored))))

    def test_prefix_is_split_below_the_root(self) -> None:
        """The key 01050000 follows the root to the node with the prefix 02 and leaves that prefix: the split
        happens at depth 1, and the root gets the new Node4 as child of the partial key 01.

        Would fail if the new node were not hung into its parent, or if the prefix were compared with the key from
        its first byte instead of from the depth of the node.
        """
        tree: AdaptiveRadixTree[str] = tree_of(
            4, "01020304", "01020305", "01020909", "07000000"
        )

        info: InsertInfo = tree.put(bytes.fromhex("01050000"), "e")

        # the root has no prefix, so there is no comparison to report before the way down:
        self.assertEqual(
            [
                Descended(depth=0, node_type="Node4", byte=1),
                PrefixSplit(
                    depth=1, prefix=b"", old_byte=2, new_byte=5, remaining_prefix=b""
                ),
            ],
            info.events,
        )

        # the new node stands between the root and the old node, which has no prefix left:
        self.assertEqual(
            (
                "Node4",
                b"",
                (
                    (
                        1,
                        (
                            "Node4",
                            b"",
                            (
                                (
                                    2,
                                    (
                                        "Node4",
                                        b"",
                                        (
                                            (
                                                3,
                                                (
                                                    "Node4",
                                                    b"",
                                                    (
                                                        (4, leaf("01020304")),
                                                        (5, leaf("01020305")),
                                                    ),
                                                ),
                                            ),
                                            (9, leaf("01020909")),
                                        ),
                                    ),
                                ),
                                (5, leaf("01050000")),
                            ),
                        ),
                    ),
                    (7, leaf("07000000")),
                ),
            ),
            tree.structure(),
        )
        self.assertEqual(["e"], list(tree.get(bytes.fromhex("01050000"))))
        self.assertEqual(["01020909"], list(tree.get(bytes.fromhex("01020909"))))

    def test_leaf_is_split_below_the_root(self) -> None:
        """The key 07000001 reaches the leaf 07000000 below the root: the new Node4 gets the prefix 0000, the bytes
        both keys share after the byte 07 that led to the leaf.

        Would fail if the prefix of the new node started at the first byte of the keys and so repeated the byte 07.
        """
        tree: AdaptiveRadixTree[str] = tree_of(4, "01020304", "07000000")

        info: InsertInfo = tree.put(bytes.fromhex("07000001"), "c")

        self.assertEqual(
            [
                Descended(depth=0, node_type="Node4", byte=7),
                LeafSplit(depth=1, prefix=b"\x00\x00", old_byte=0, new_byte=1),
            ],
            info.events,
        )
        self.assertEqual(
            (
                "Node4",
                b"",
                (
                    (1, leaf("01020304")),
                    (
                        7,
                        (
                            "Node4",
                            b"\x00\x00",
                            ((0, leaf("07000000")), (1, leaf("07000001"))),
                        ),
                    ),
                ),
            ),
            tree.structure(),
        )
        self.assertEqual(["c"], list(tree.get(bytes.fromhex("07000001"))))

    def test_new_leaf_is_added_to_the_root(self) -> None:
        """The key 01020306 has the prefix 010203 of the root, which has no child for 06: the key becomes a third
        leaf of the root.

        Would fail if a key that fits into an existing node created a new node.
        """
        tree: AdaptiveRadixTree[str] = tree_of(4, "01020304", "01020305")

        info: InsertInfo = tree.put(bytes.fromhex("01020306"), "c")

        self.assertEqual(
            [
                PrefixMatched(depth=0, node_type="Node4", prefix=b"\x01\x02\x03"),
                LeafAdded(depth=3, node_type="Node4", byte=6),
            ],
            info.events,
        )
        self.assertEqual(
            (
                "Node4",
                b"\x01\x02\x03",
                ((4, leaf("01020304")), (5, leaf("01020305")), (6, leaf("01020306"))),
            ),
            tree.structure(),
        )
        self.assertEqual(3, tree.size())

    def test_new_leaf_is_added_two_nodes_below_the_root(self) -> None:
        """The key 01020306 goes down from the root over 01, matches the prefix 02, goes down over 03 and becomes
        a leaf of the node there.

        Would fail if the depths of the events did not count the bytes of a prefix, or if a node without prefix
        reported a comparison.
        """
        tree: AdaptiveRadixTree[str] = tree_of(
            4, "01020304", "01020305", "01020909", "07000000"
        )

        info: InsertInfo = tree.put(bytes.fromhex("01020306"), "e")

        # the way down, byte by byte of the key:
        self.assertEqual(
            [
                Descended(depth=0, node_type="Node4", byte=1),
                PrefixMatched(depth=1, node_type="Node4", prefix=b"\x02"),
                Descended(depth=2, node_type="Node4", byte=3),
                LeafAdded(depth=3, node_type="Node4", byte=6),
            ],
            info.events,
        )

        # only the lowest node changed:
        self.assertEqual(
            (
                "Node4",
                b"",
                (
                    (
                        1,
                        (
                            "Node4",
                            b"\x02",
                            (
                                (
                                    3,
                                    (
                                        "Node4",
                                        b"",
                                        (
                                            (4, leaf("01020304")),
                                            (5, leaf("01020305")),
                                            (6, leaf("01020306")),
                                        ),
                                    ),
                                ),
                                (9, leaf("01020909")),
                            ),
                        ),
                    ),
                    (7, leaf("07000000")),
                ),
            ),
            tree.structure(),
        )
        self.assertEqual(5, tree.size())

    def test_same_key_twice_replaces_the_value_of_the_root_leaf(self) -> None:
        """Putting the only key of a tree again replaces its value: the root stays a leaf and the size stays 1.

        Would fail if the second put counted as a new key or split the leaf.
        """
        tree: AdaptiveRadixTree[str] = AdaptiveRadixTree[str](4)
        tree.put(bytes.fromhex("01020304"), "old")

        info: InsertInfo = tree.put(bytes.fromhex("01020304"), "new")

        self.assertEqual([ValueReplaced(0)], info.events)
        self.assertEqual(Leaf(bytes.fromhex("01020304"), "new"), tree.root)
        self.assertEqual(1, tree.size())
        self.assertEqual(["new"], list(tree.get(bytes.fromhex("01020304"))))

    def test_same_key_again_replaces_the_value_of_a_deeper_leaf(self) -> None:
        """Putting a key again that is a leaf below an inner node replaces its value: structure and size stay as
        they are, and the other key keeps its value.

        Would fail if the size grew with every put, or if the value of the neighbouring leaf were replaced.
        """
        tree: AdaptiveRadixTree[str] = tree_of(4, "01020304", "01020305")
        before: tuple | None = tree.structure()

        info: InsertInfo = tree.put(bytes.fromhex("01020305"), "new")

        # the way to the leaf, then the replacement after all four bytes of the key:
        self.assertEqual(
            [
                PrefixMatched(depth=0, node_type="Node4", prefix=b"\x01\x02\x03"),
                Descended(depth=3, node_type="Node4", byte=5),
                ValueReplaced(depth=4),
            ],
            info.events,
        )

        # nothing but the value changed:
        self.assertEqual(before, tree.structure())
        self.assertEqual(2, tree.size())
        self.assertEqual(["new"], list(tree.get(bytes.fromhex("01020305"))))
        self.assertEqual(["01020304"], list(tree.get(bytes.fromhex("01020304"))))

    def test_smallest_and_largest_key(self) -> None:
        """The keys 00000000 and ffffffff differ in their first byte: the root is a Node4 without prefix that
        branches on 00 and ff.

        Would fail if the byte ff were treated as a negative number or as an end marker.
        """
        tree: AdaptiveRadixTree[str] = tree_of(4, "00000000")

        info: InsertInfo = tree.put(bytes.fromhex("ffffffff"), "largest")

        self.assertEqual(
            [LeafSplit(depth=0, prefix=b"", old_byte=0, new_byte=255)], info.events
        )
        self.assertEqual(
            ("Node4", b"", ((0, leaf("00000000")), (255, leaf("ffffffff")))),
            tree.structure(),
        )
        self.assertEqual(["00000000"], list(tree.get(bytes.fromhex("00000000"))))
        self.assertEqual(["largest"], list(tree.get(bytes.fromhex("ffffffff"))))
        self.assertEqual([], list(tree.get(bytes.fromhex("00ffffff"))))
        self.assertEqual([], list(tree.get(bytes.fromhex("ff000000"))))

    def test_two_keys_of_12_bytes_share_a_prefix_of_10_bytes(self) -> None:
        """Two keys of 12 bytes that differ first in their eleventh byte give a Node4 with a prefix of 10 bytes,
        longer than the 8 bytes a node of the paper stores; a lookup compares all 10 bytes.

        Would fail if a prefix were cut to 8 bytes, so that a key that differs in the ninth or tenth byte were
        taken for a stored one or a stored key were not found.
        """
        first: str = "000102030405060708090a0b"
        second: str = "00010203040506070809630b"
        tree: AdaptiveRadixTree[str] = tree_of(12, first)

        info: InsertInfo = tree.put(bytes.fromhex(second), second)

        # the ten shared bytes are the prefix, the eleventh byte selects the leaf:
        prefix: bytes = bytes.fromhex("00010203040506070809")
        self.assertEqual(
            [LeafSplit(depth=0, prefix=prefix, old_byte=0x0A, new_byte=0x63)],
            info.events,
        )
        self.assertEqual(
            ("Node4", prefix, ((0x0A, leaf(first)), (0x63, leaf(second)))),
            tree.structure(),
        )

        # both keys are found:
        self.assertEqual([first], list(tree.get(bytes.fromhex(first))))
        self.assertEqual([second], list(tree.get(bytes.fromhex(second))))

        # keys that differ from the first key in byte 9, in byte 10 or in the last byte are not found:
        for absent in (
            "0001020304050607ff090a0b",
            "000102030405060708ff0a0b",
            "000102030405060708090aff",
        ):
            with self.subTest(absent=absent):
                self.assertEqual([], list(tree.get(bytes.fromhex(absent))))


class NodeGrowthInTheTreeTest(unittest.TestCase):
    """The replacement of a full node by a larger one during inserts."""

    def test_events_of_the_insert_that_grows_a_node4(self) -> None:
        """The fifth key below a Node4 reports the match of the prefix, the growth from Node4 to Node16 and the new
        leaf in the Node16, in this order.

        Would fail if the leaf were reported for the old type, or if the growth were reported after the leaf.
        """
        tree: AdaptiveRadixTree[str] = tree_of(
            4, "0a0b0c00", "0a0b0c01", "0a0b0c02", "0a0b0c03"
        )

        info: InsertInfo = tree.put(bytes.fromhex("0a0b0c04"), "fifth")

        self.assertEqual(
            [
                PrefixMatched(depth=0, node_type="Node4", prefix=b"\x0a\x0b\x0c"),
                NodeGrown(depth=3, from_type="Node4", to_type="Node16"),
                LeafAdded(depth=3, node_type="Node16", byte=4),
            ],
            info.events,
        )

    def test_node_grows_with_its_5th_17th_and_49th_child(self) -> None:
        """Of 256 keys that differ in their last byte only, exactly the 5th, the 17th and the 49th insert report a
        growth, and the root is a Node4, Node16, Node48 and Node256 in turn; all keys are found afterwards.

        Would fail if a node grew one child early or late, if the larger node did not take the place of the smaller
        one as root, or if a child got lost when a node grew.
        """
        # the inserts that grow the root, and the type of the root after some numbers of keys:
        expected_growth: dict[int, list[NodeGrown]] = {
            5: [NodeGrown(depth=3, from_type="Node4", to_type="Node16")],
            17: [NodeGrown(depth=3, from_type="Node16", to_type="Node48")],
            49: [NodeGrown(depth=3, from_type="Node48", to_type="Node256")],
        }
        expected_root: dict[int, type] = {
            1: Leaf,
            2: Node4,
            4: Node4,
            5: Node16,
            16: Node16,
            17: Node48,
            48: Node48,
            49: Node256,
            256: Node256,
        }

        # insert the keys with the last byte going down from 255, so that every key goes before the ones there:
        tree: AdaptiveRadixTree[int] = AdaptiveRadixTree[int](4)
        for count in range(1, 257):
            byte: int = 256 - count
            info: InsertInfo = tree.put(bytes([0x0A, 0x0B, 0x0C, byte]), byte)

            # a growth is reported by exactly the three inserts above:
            grown: list[InsertEvent] = [
                event for event in info.events if isinstance(event, NodeGrown)
            ]
            self.assertEqual(expected_growth.get(count, []), grown, f"key {count}")
            if count in expected_root:
                self.assertIs(expected_root[count], type(tree.root), f"key {count}")

        # the root is a full Node256 that kept the prefix:
        root: InnerNode[int] | Leaf[int] | None = tree.root
        assert isinstance(root, Node256)
        self.assertEqual(b"\x0a\x0b\x0c", root.prefix)
        self.assertEqual(256, root.number_of_children())
        self.assertTrue(root.is_full())
        self.assertEqual(256, tree.size())

        # every key is found with its own value:
        for byte in range(256):
            self.assertEqual([byte], list(tree.get(bytes([0x0A, 0x0B, 0x0C, byte]))))

    def test_keys_of_one_byte_fill_the_root_without_a_prefix(self) -> None:
        """With keys of one byte the root is a leaf, then a Node4, Node16, Node48 and Node256, never with a prefix;
        with all 256 keys it takes 2064 bytes and the tree has the height 1.

        Would fail if a key of one byte were read past its end when a leaf is split, or if the single level got a
        second one.
        """
        tree: AdaptiveRadixTree[int] = AdaptiveRadixTree[int](1)

        # the first two keys: a leaf, then a Node4 that branches on the only byte:
        self.assertEqual([FirstLeaf(0)], tree.put(b"\x00", 0).events)
        self.assertEqual(
            [LeafSplit(depth=0, prefix=b"", old_byte=0, new_byte=1)],
            tree.put(b"\x01", 1).events,
        )

        # the other keys; the root has no prefix whatever its type:
        expected_root: dict[int, type] = {
            3: Node4,
            4: Node16,
            16: Node48,
            48: Node256,
            255: Node256,
        }
        for byte in range(2, 256):
            tree.put(bytes([byte]), byte)
            root: InnerNode[int] | Leaf[int] | None = tree.root
            assert isinstance(root, InnerNode)
            self.assertEqual(b"", root.prefix)
            if byte in expected_root:
                self.assertIs(expected_root[byte], type(root), f"byte {byte}")

        # one Node256 with 256 leaves:
        self.assertEqual(
            TreeStatistics(
                keys=256,
                nodes={"Node4": 0, "Node16": 0, "Node48": 0, "Node256": 1},
                inner_node_bytes=2064,
                height=1,
            ),
            tree.statistics(),
        )
        self.assertEqual(
            (
                "Node256",
                b"",
                tuple((byte, ("Leaf", bytes([byte]))) for byte in range(256)),
            ),
            tree.structure(),
        )
        for byte in range(256):
            self.assertEqual([byte], list(tree.get(bytes([byte]))))


class AbsentKeysTest(unittest.TestCase):
    """Lookups of keys that are not in the tree but look like a stored key on the way down."""

    def test_key_differing_in_a_byte_skipped_by_lazy_expansion(self) -> None:
        """The keys 0a0b0c0d and 0a990c0d branch on their second byte, so the way to a leaf does not look at the
        third and fourth byte; a key that differs from a stored one only there is not found.

        Would fail if a lookup returned the leaf it reaches without comparing the whole key.
        """
        tree: AdaptiveRadixTree[str] = tree_of(4, "0a0b0c0d", "0a990c0d")

        # the tree branches on the second byte only:
        self.assertEqual(
            ("Node4", b"\x0a", ((0x0B, leaf("0a0b0c0d")), (0x99, leaf("0a990c0d")))),
            tree.structure(),
        )

        # a different third byte, a different last byte, and both:
        for absent in ("0a0bff0d", "0a0b0c0e", "0a99ffff"):
            with self.subTest(absent=absent):
                self.assertEqual([], list(tree.get(bytes.fromhex(absent))))

        # the stored keys are found:
        self.assertEqual(["0a0b0c0d"], list(tree.get(bytes.fromhex("0a0b0c0d"))))
        self.assertEqual(["0a990c0d"], list(tree.get(bytes.fromhex("0a990c0d"))))

    def test_key_differing_inside_a_compressed_prefix(self) -> None:
        """Below a root with the prefix 0a0b0c, a key that differs from a stored one only in the first, the middle
        or the last byte of the prefix is not found.

        Would fail if a lookup trusted the leaf it reaches over the last byte, comparing neither the whole prefix
        nor the whole key.
        """
        tree: AdaptiveRadixTree[str] = tree_of(4, "0a0b0c01", "0a0b0c02")

        for absent in ("ff0b0c01", "0aff0c01", "0a0bff01"):
            with self.subTest(absent=absent):
                self.assertEqual([], list(tree.get(bytes.fromhex(absent))))
        self.assertEqual(["0a0b0c01"], list(tree.get(bytes.fromhex("0a0b0c01"))))

    def test_key_selecting_an_empty_slot_of_each_node_type(self) -> None:
        """Below a root of each type (3, 10, 20 and 60 children), a key whose last byte has no child is not found,
        and the keys with the smallest and the largest stored last byte are found.

        Would fail if a node type returned a child for a partial key it does not hold.
        """
        children_of_type: dict[str, int] = {
            "Node4": 3,
            "Node16": 10,
            "Node48": 20,
            "Node256": 60,
        }
        for type_name, children in children_of_type.items():
            with self.subTest(node_type=type_name):
                # the last bytes are the multiples of 3 below 3 * children; all other bytes are equal:
                tree: AdaptiveRadixTree[int] = AdaptiveRadixTree[int](4)
                for number in range(children):
                    tree.put(bytes([0x0A, 0x0B, 0x0C, 3 * number]), number)
                self.assertEqual(type_name, type(tree.root).__name__)

                # the bytes between two stored ones, and those after the last one, have no child:
                for absent in (1, 2, 4, 3 * children, 255):
                    self.assertEqual(
                        [], list(tree.get(bytes([0x0A, 0x0B, 0x0C, absent])))
                    )

                # the first and the last stored key:
                self.assertEqual([0], list(tree.get(bytes([0x0A, 0x0B, 0x0C, 0]))))
                self.assertEqual(
                    [children - 1],
                    list(tree.get(bytes([0x0A, 0x0B, 0x0C, 3 * (children - 1)]))),
                )

    def test_key_equal_to_a_stored_one_except_its_last_byte(self) -> None:
        """In the tree of the keys 01020304, 01020305, 01020909 and 07000000, keys that differ from a stored one
        in the last byte only are not found, whether the last byte selects a child or is not looked at.

        Would fail if a lookup stopped comparing one byte before the end of the key.
        """
        tree: AdaptiveRadixTree[str] = tree_of(
            4, "01020304", "01020305", "01020909", "07000000"
        )

        for absent in ("01020303", "01020306", "01020908", "07000001"):
            with self.subTest(absent=absent):
                self.assertEqual([], list(tree.get(bytes.fromhex(absent))))


class StructureFromTheKeysTest(unittest.TestCase):
    """The structure of a tree follows from its set of keys alone; the expected structure is derived from the keys
    by :func:`expected_structure`, which does not use the tree."""

    def test_structure_of_clustered_keys(self) -> None:
        """For three sets of keys that lie close together, the tree has an inner node exactly where the keys
        continue with at least two different bytes, of the smallest type that holds its children and with the
        bytes skipped above it as prefix.

        Would fail if an insert left a node with one child, chose a type too large or too small, or cut a prefix
        wrongly in a combination of cases the hand-written tests do not reach.
        """
        types: set[str] = set()
        prefixes: set[bytes] = set()
        for name, (key_length, keys) in clustered_key_sets().items():
            with self.subTest(key_set=name):
                tree: AdaptiveRadixTree[int] = tree_of_keys(key_length, keys)
                expected: tuple = expected_structure(set(keys))

                self.assertEqual(expected, tree.structure())
                self.assertEqual(len(keys), tree.size())

                # remember which node types and prefixes this set of keys contains:
                types_of_set, prefixes_of_set = node_types_and_prefixes(expected)
                types |= types_of_set
                prefixes |= prefixes_of_set

        # the sets together exercise all four node types and prefixes of some length:
        self.assertEqual({"Node4", "Node16", "Node48", "Node256"}, types)
        self.assertTrue(any(len(prefix) >= 2 for prefix in prefixes))
        self.assertIn(b"", prefixes)

    def test_every_order_of_six_keys_gives_the_same_structure(self) -> None:
        """Six keys that need a leaf split, two prefix splits and two plain additions give the same tree in all 720
        orders of insertion.

        Would fail if the tree depended on which of two keys came first, e.g. if a prefix split and a leaf split
        of the same keys cut the prefix differently.
        """
        keys: list[bytes] = [
            bytes.fromhex(key_hex)
            for key_hex in (
                "01020304",
                "01020305",
                "01020306",
                "01020909",
                "07000000",
                "08000000",
            )
        ]
        expected: tuple = (
            "Node4",
            b"",
            (
                (
                    1,
                    (
                        "Node4",
                        b"\x02",
                        (
                            (
                                3,
                                (
                                    "Node4",
                                    b"",
                                    (
                                        (4, leaf("01020304")),
                                        (5, leaf("01020305")),
                                        (6, leaf("01020306")),
                                    ),
                                ),
                            ),
                            (9, leaf("01020909")),
                        ),
                    ),
                ),
                (7, leaf("07000000")),
                (8, leaf("08000000")),
            ),
        )

        for order in itertools.permutations(keys):
            tree: AdaptiveRadixTree[int] = tree_of_keys(4, list(order))
            self.assertEqual(expected, tree.structure(), f"order {order}")

    def test_shuffled_keys_with_a_node48_give_the_same_structure(self) -> None:
        """Twenty keys that differ in their last byte and one key that differs in its first byte give the same
        structure in ten shuffled orders, although a Node48 keeps its pointers in the order of the inserts.

        Would fail if the structure of a Node48 showed the order of its pointers instead of its partial keys, or if
        a child got lost when the node grew at another moment.
        """
        keys: list[bytes] = [bytes([0x0A, 0x0B, 0x0C, byte]) for byte in range(20)]
        keys.append(bytes.fromhex("ff000000"))
        expected: tuple = (
            "Node4",
            b"",
            (
                (
                    0x0A,
                    (
                        "Node48",
                        b"\x0b\x0c",
                        tuple(
                            (byte, ("Leaf", bytes([0x0A, 0x0B, 0x0C, byte])))
                            for byte in range(20)
                        ),
                    ),
                ),
                (0xFF, leaf("ff000000")),
            ),
        )

        # ten orders, the same on every run:
        generator: random.Random = random.Random(48)
        for _ in range(10):
            order: list[bytes] = list(keys)
            generator.shuffle(order)
            tree: AdaptiveRadixTree[int] = tree_of_keys(4, order)
            self.assertEqual(expected, tree.structure(), f"order {order}")

    def test_every_inner_node_has_at_least_two_children(self) -> None:
        """In the trees of the three sets of clustered keys, every inner node has at least two children and at most
        as many as its type holds.

        Would fail if lazy expansion or path compression left a node with a single child.
        """
        for name, (key_length, keys) in clustered_key_sets().items():
            with self.subTest(key_set=name):
                tree: AdaptiveRadixTree[int] = tree_of_keys(key_length, keys)
                nodes: list[InnerNode] = inner_nodes_of(tree)

                self.assertGreater(len(nodes), 0)
                for node in nodes:
                    self.assertGreaterEqual(node.number_of_children(), 2)
                    self.assertLessEqual(node.number_of_children(), node.CAPACITY)


class LookupsAgainstADictTest(unittest.TestCase):
    """The tree answers as a dict that got the same puts."""

    def test_stored_and_absent_keys_of_a_small_alphabet(self) -> None:
        """Of the 256 keys with every byte from 0, 1, 7 and 255, the tree finds exactly those that were put, each
        with its latest value, and its size is the number of distinct keys.

        Would fail if a key were found that was never put, if a replaced value survived, or if the size counted a
        key twice.
        """
        key_length, keys = clustered_key_sets()["small alphabet"]
        tree: AdaptiveRadixTree[int] = AdaptiveRadixTree[int](key_length)
        reference: dict[bytes, int] = {}

        # put every key, then put every third key again with another value:
        for position, key in enumerate(keys):
            tree.put(key, position)
            reference[key] = position
        for position, key in enumerate(keys[::3]):
            tree.put(key, -position - 1)
            reference[key] = -position - 1
        self.assertEqual(len(reference), tree.size())

        # ask for all 256 keys of the alphabet; some of them were never put:
        absent: int = 0
        for combination in itertools.product((0, 1, 7, 255), repeat=4):
            key = bytes(combination)
            if key in reference:
                self.assertEqual([reference[key]], list(tree.get(key)))
            else:
                absent += 1
                self.assertEqual([], list(tree.get(key)))
        self.assertEqual(256 - len(reference), absent)
        self.assertGreater(absent, 0)

    def test_stored_and_absent_keys_around_a_dense_range(self) -> None:
        """Of the numbers 900 to 1399 as keys of 4 bytes, the tree finds exactly the 300 numbers 1000 to 1299 that
        were put.

        Would fail if a number next to the stored range were found in a Node48 or Node256, or if a stored number
        at the edge of a node were lost.
        """
        key_length, keys = clustered_key_sets()["dense range"]
        tree: AdaptiveRadixTree[int] = AdaptiveRadixTree[int](key_length)
        for key in keys:
            tree.put(key, int.from_bytes(key, "big"))
        self.assertEqual(300, tree.size())

        for number in range(900, 1400):
            found: list[int] = list(tree.get(number.to_bytes(4, "big")))
            self.assertEqual([number] if 1000 <= number < 1300 else [], found)


class StatisticsTest(unittest.TestCase):
    """The numbers of nodes, their bytes and the height of the tree."""

    def test_sixteen_keys_of_two_values_per_byte(self) -> None:
        """The 16 keys of 4 bytes with every byte 0 or 1 give a full binary tree of 15 Node4: 780 bytes, which is
        52 bytes for each key but one, and the height 4.

        Would fail if the leaves were counted as nodes or bytes, or if the height counted the leaves as a level.
        """
        tree: AdaptiveRadixTree[int] = AdaptiveRadixTree[int](4)
        for number, combination in enumerate(itertools.product((0, 1), repeat=4)):
            tree.put(bytes(combination), number)

        statistics: TreeStatistics = tree.statistics()

        self.assertEqual(
            TreeStatistics(
                keys=16,
                nodes={"Node4": 15, "Node16": 0, "Node48": 0, "Node256": 0},
                inner_node_bytes=780,
                height=4,
            ),
            statistics,
        )
        self.assertEqual(15, statistics.inner_nodes)

    def test_nodes_of_each_type_are_counted_with_their_bytes(self) -> None:
        """The numbers 1000 to 1299 as keys give a Node4 as root with two Node48 (24 and 20 children) and one
        Node256 below it: 52 + 2 * 656 + 2064 = 3428 bytes and the height 2.

        Would fail if all nodes were counted with the bytes of one type, or if a type were counted under the name
        of another.
        """
        key_length, keys = clustered_key_sets()["dense range"]
        tree: AdaptiveRadixTree[int] = tree_of_keys(key_length, keys)

        self.assertEqual(
            TreeStatistics(
                keys=300,
                nodes={"Node4": 1, "Node16": 0, "Node48": 2, "Node256": 1},
                inner_node_bytes=3428,
                height=2,
            ),
            tree.statistics(),
        )

    def test_statistics_do_not_change_when_a_value_is_replaced(self) -> None:
        """Putting a stored key again leaves the number of keys and all other sizes as they are.

        Would fail if the number of keys of the statistics counted puts instead of keys.
        """
        tree: AdaptiveRadixTree[str] = tree_of(4, "01020304", "01020305", "07000000")
        before: TreeStatistics = tree.statistics()

        tree.put(bytes.fromhex("07000000"), "new")

        self.assertEqual(3, before.keys)
        self.assertEqual(before, tree.statistics())

    def test_inner_nodes_take_at_most_52_bytes_per_key(self) -> None:
        """For the three sets of clustered keys the inner nodes take at most 52 bytes per key, the bound the paper
        proves for its node sizes.

        Would fail if nodes were larger than their number of children requires, e.g. if a node grew before it was
        full, or if nodes with one child existed.
        """
        for name, (key_length, keys) in clustered_key_sets().items():
            with self.subTest(key_set=name):
                tree: AdaptiveRadixTree[int] = tree_of_keys(key_length, keys)
                statistics: TreeStatistics = tree.statistics()

                self.assertEqual(len(keys), statistics.keys)
                self.assertGreater(statistics.inner_node_bytes, 0)
                self.assertLessEqual(statistics.inner_node_bytes, 52 * len(keys))


class ShowTest(unittest.TestCase):
    """The printed tree."""

    def test_show_prints_one_line_per_node(self) -> None:
        """The tree of the keys 01020304, 01020305, 01020909 and 07000000 prints its three Node4 and four leaves,
        each child one tab further in than its node, labelled with its partial key in two hexadecimal digits, and
        in the order of the partial keys.

        Would fail if the children were printed in reverse order, if a node without prefix did not print "-", or
        if a child were not indented below its node.
        """
        tree: AdaptiveRadixTree[str] = AdaptiveRadixTree[str](4)
        tree.put(bytes.fromhex("01020304"), "a")
        tree.put(bytes.fromhex("01020305"), "b")
        tree.put(bytes.fromhex("01020909"), "c")
        tree.put(bytes.fromhex("07000000"), "d")

        expected: str = (
            "AdaptiveRadixTree:\n"
            "\tNode4 prefix=-\n"
            "\t\t01 -> Node4 prefix=02\n"
            "\t\t\t03 -> Node4 prefix=-\n"
            "\t\t\t\t04 -> Leaf 01020304: a\n"
            "\t\t\t\t05 -> Leaf 01020305: b\n"
            "\t\t\t09 -> Leaf 01020909: c\n"
            "\t\t07 -> Leaf 07000000: d\n"
        )
        self.assertEqual(expected, shown(tree))
