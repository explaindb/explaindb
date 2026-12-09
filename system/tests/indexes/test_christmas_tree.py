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
"""Tests for the Christmas tree index (system/indexes/christmas_tree.py)."""

import unittest
from typing import cast
from unittest import mock

from system.indexes.christmas_tree import ChristmasTree
from system.indexes.radix_trie import KeyMapping, PrefixDigitMapping, RadixTrie
from system.indexes.utils import Descriptor, Triangle, Vector


class _FirstChildMapping(KeyMapping[Vector, str]):
    """A key mapping that routes every key to the first child of every inner node, unlike the sub-triangles of a
    Christmas tree."""

    def map(self, key: Vector, level: int, descriptor: Descriptor | None = None) -> int:
        """See :meth:`KeyMapping.map`.

        Returns 0 for every key and level; ``descriptor`` is ignored.
        """
        return 0


class ChristmasTreeLeafTest(unittest.TestCase):
    """The leaves of a Christmas tree: a tree without inner node levels, and the leaf factory."""

    def test_tree_without_inner_node_levels_is_a_single_leaf_that_stores_and_finds_keys(
        self,
    ) -> None:
        """A Christmas tree without inner node levels is a single leaf that stores and finds keys."""
        triangle: Triangle = Triangle(Vector(0, 0), Vector(300, 0), Vector(150, 300))

        # build a tree with the default number of inner node levels:
        tree: ChristmasTree[Vector, str] = ChristmasTree[Vector, str](
            children_per_inner_node=4, descriptor=triangle
        )
        self.assertEqual(tree.number_of_inner_node_levels, 0)
        self.assertEqual(tree.number_of_nodes(), 1)

        # the root is the only leaf: it covers the whole triangle and has no left sibling:
        root: RadixTrie.AbstractNode | None = tree.root
        self.assertIsInstance(root, RadixTrie.LeafNode)
        assert isinstance(root, RadixTrie.LeafNode)
        self.assertIs(root.parent_descriptor, triangle)
        self.assertIsNone(root.left_sibling)

        # put three pairs, two of them under the same key:
        tree.put(Vector(150, 100), "a")
        tree.put(Vector(100, 50), "b")
        tree.put(Vector(150, 100), "c")
        self.assertEqual(tree.size(), 3)

        # the leaf returns all values of a key in the order they were put, and nothing for a point that was not stored:
        self.assertEqual(list(tree.get(Vector(150, 100))), ["a", "c"])
        self.assertEqual(list(tree.get(Vector(100, 50))), ["b"])
        self.assertEqual(list(tree.get(Vector(200, 50))), [])

    def test_leaf_factory_takes_the_previous_leaf_by_keyword(self) -> None:
        """The leaf factory of the Christmas tree takes the arguments of RadixTrie.LeafFactory.new_instance by
        keyword and chains the new leaf to the previous leaf.
        """
        triangle: Triangle = Triangle(Vector(0, 0), Vector(300, 0), Vector(150, 300))

        # create the previous leaf directly, without the factory under test:
        first: RadixTrie.LeafNode[Vector, str] = RadixTrie.LeafNode[Vector, str](
            triangle
        )

        # create the next leaf through the factory, passing both arguments by keyword:
        leaf: RadixTrie.LeafNode[Vector, str] = ChristmasTree.LeafFactory[
            Vector, str
        ]().new_instance(parent_descriptor=triangle, previous_leaf=first)
        self.assertIs(leaf.left_sibling, first)
        self.assertIs(leaf.parent_descriptor, triangle)


class ChristmasTreeKeyMappingTest(unittest.TestCase):
    """A Christmas tree with a key mapping."""

    def test_default_inner_nodes_route_keys_with_the_key_mapping(self) -> None:
        """A Christmas tree with a key mapping and the default inner node factory routes keys with the mapping in
        every inner node, not with the sub-triangles.
        """
        triangle: Triangle = Triangle(Vector(0, 0), Vector(300, 0), Vector(150, 300))

        # build a tree with two inner node levels, the mapping and the default inner node factory:
        mapping: _FirstChildMapping = _FirstChildMapping()
        tree: ChristmasTree[Vector, str] = ChristmasTree[Vector, str](
            children_per_inner_node=4,
            descriptor=triangle,
            key_mapping=mapping,
            number_of_inner_node_levels=2,
        )

        # put a point that lies in the top sub-triangle (child 1) on both levels: the sub-triangles would route it to
        # root.children[1].children[1], the mapping routes it to root.children[0].children[0]:
        tree.put(Vector(150, 250), "a")

        # find the inner nodes on both paths:
        root: RadixTrie.AbstractNode | None = tree.root
        self.assertIsInstance(root, RadixTrie.InnerNode)
        assert isinstance(root, RadixTrie.InnerNode)
        first_child: RadixTrie.AbstractNode = root.children[0]
        second_child: RadixTrie.AbstractNode = root.children[1]
        self.assertIsInstance(first_child, RadixTrie.InnerNode)
        assert isinstance(first_child, RadixTrie.InnerNode)
        self.assertIsInstance(second_child, RadixTrie.InnerNode)
        assert isinstance(second_child, RadixTrie.InnerNode)

        # the pair is in the first leaf, and the leaf the sub-triangles would choose is empty:
        mapping_leaf: RadixTrie.AbstractNode = first_child.children[0]
        triangle_leaf: RadixTrie.AbstractNode = second_child.children[1]
        self.assertIsInstance(mapping_leaf, RadixTrie.LeafNode)
        assert isinstance(mapping_leaf, RadixTrie.LeafNode)
        self.assertIsInstance(triangle_leaf, RadixTrie.LeafNode)
        assert isinstance(triangle_leaf, RadixTrie.LeafNode)
        self.assertEqual(mapping_leaf.values, [(Vector(150, 250), "a")])
        self.assertEqual(triangle_leaf.values, [])

        # the root and each of its four children carry the mapping:
        for node in [root, *root.children]:
            self.assertIsInstance(node, RadixTrie.InnerNode)
            assert isinstance(node, RadixTrie.InnerNode)
            self.assertIs(node.key_mapping, mapping)

        # the tree finds the value under its key again:
        self.assertEqual(list(tree.get(Vector(150, 250))), ["a"])


class _BinaryDigitsOfXMapping(KeyMapping[Vector, str]):
    """Maps a vector key to a child of an inner node by the binary digits of its x coordinate, an integer from 0 to 7
    written with three binary digits: the inner node on level 0 takes the first (most significant) digit, the one on
    level 2 the last.

    Example: for Vector(6, 0), 6 is 110 in binary, so the key goes to child 1 on level 0, child 1 on level 1 and child
    0 on level 2, i.e. into ``leaves[6]``, the leaf numbered 6 when the leaves are counted from 0 at the left (in a
    trie with 2 children per inner node and 3 inner node levels).
    """

    def map(self, key: Vector, level: int, descriptor: Descriptor | None = None) -> int:
        """See :meth:`KeyMapping.map`.

        The x coordinate of the key must be an integer from 0 to 7; ``descriptor`` is ignored.
        """
        assert 0 <= int(key.x) < 8
        return int(f"{int(key.x):03b}"[level])


def _leaves(node: RadixTrie.AbstractNode) -> list[RadixTrie.LeafNode]:
    """Returns the leaves below the given node from left to right."""
    if isinstance(node, RadixTrie.LeafNode):
        return [node]
    assert isinstance(node, RadixTrie.InnerNode)
    return [leaf for child in node.children for leaf in _leaves(child)]


class ChristmasTreeFlushTest(unittest.TestCase):
    """Flushing the buffers of a Christmas tree whose inner nodes are buffered."""

    def test_flush_all_buffers_moves_every_key_into_the_leaf_its_key_mapping_names(
        self,
    ) -> None:
        """Flushing all buffers of a Christmas tree with a key mapping moves every buffered key into the leaf that the
        key mapping names; every inner node routes its buffered keys by its own depth.
        """
        triangle: Triangle = Triangle(Vector(0, 0), Vector(300, 0), Vector(150, 300))

        for config in ["buffered", "crystalball"]:
            with self.subTest(config=config):
                # build a tree with 2 children per inner node and 3 levels of buffered inner nodes, which route by
                # the key mapping:
                tree: ChristmasTree[Vector, str] = ChristmasTree[Vector, str](
                    children_per_inner_node=2,
                    descriptor=triangle,
                    key_mapping=_BinaryDigitsOfXMapping(),
                    number_of_inner_node_levels=3,
                    inner_node_factory=ChristmasTree.InnerNodeFactory[Vector, str](
                        config=config
                    ),
                )

                # put 8 keys; they all stay in the root buffer, as it holds up to 30 pairs:
                for x in range(8):
                    tree.put(Vector(x, 0), str(x))
                root: RadixTrie.AbstractNode | None = tree.root
                self.assertIsInstance(root, ChristmasTree.BufferedInnerNode)
                assert isinstance(root, ChristmasTree.BufferedInnerNode)
                self.assertEqual(len(root.buffer), 8)

                # flush all buffers down to the 8 leaves:
                tree.flush_all_buffers()
                leaves: list[RadixTrie.LeafNode] = _leaves(tree.root)
                self.assertEqual(len(leaves), 8)

                # every leaf holds exactly the key whose binary digits name it, and get finds every key:
                for x in range(8):
                    self.assertEqual(leaves[x].values, [(Vector(x, 0), str(x))])
                    self.assertEqual(list(tree.get(Vector(x, 0))), [str(x)])


def _recorded_drawing(
    canvas: mock.MagicMock,
) -> list[tuple[str, list[tuple[float, float]]]]:
    """Returns what was drawn onto a mock canvas as a list of (method name, (x, y) points), in the order of the calls.

    Setting an attribute such as ``fill_style`` is not a call and is not recorded. A call of a method this helper does
    not know raises an AssertionError naming the method, so that a new kind of canvas call cannot slip past a test
    unnoticed.
    """
    drawing: list[tuple[str, list[tuple[float, float]]]] = []
    for name, args, _ in canvas.method_calls:
        # rectangles, circles and path steps get one point as their first two arguments:
        if name in ("fill_rect", "fill_arc", "move_to", "line_to"):
            drawing.append((name, [(args[0], args[1])]))
        # a gradient gets its start and its end point:
        elif name == "create_linear_gradient":
            drawing.append((name, [(args[0], args[1]), (args[2], args[3])]))
        # a polygon gets the list of its corners:
        elif name == "fill_polygon":
            drawing.append((name, list(args[0])))
        # starting and stroking a path take no points:
        elif name in ("begin_path", "stroke"):
            drawing.append((name, []))
        else:
            raise AssertionError(f"unexpected canvas call: {name}")
    return drawing


class ChristmasTreeDrawTest(unittest.TestCase):
    """Drawing the nodes of a Christmas tree onto a canvas."""

    def test_crystal_ball_node_draws_everything_shifted_by_the_same_y_offset(
        self,
    ) -> None:
        """A crystal-ball node draws its child triangles, children, candle and crystal ball shifted by the same y
        offset.
        """
        # build a tree whose root is a crystal-ball node with four leaves:
        tree: ChristmasTree[Vector, str] = ChristmasTree[Vector, str](
            children_per_inner_node=4,
            descriptor=Triangle(Vector(0, 0), Vector(300, 0), Vector(150, 300)),
            number_of_inner_node_levels=1,
            inner_node_factory=ChristmasTree.InnerNodeFactory[Vector, str](
                config="crystalball"
            ),
        )

        # put 35 points inside the triangle: the 31st put flushes the full buffer (30 pairs) into the leaves, and
        # the last 5 pairs stay in the buffer:
        for i in range(35):
            tree.put(Vector(100 + i, 50 + i), str(i))
        root: RadixTrie.AbstractNode[Vector, str] = tree.root
        self.assertIsInstance(root, ChristmasTree.CrystalBallBufferedInnerNode)
        assert isinstance(root, ChristmasTree.CrystalBallBufferedInnerNode)
        self.assertEqual(len(root.buffer), 5)

        # draw the root twice, onto two mock canvases that record every call, once with y offset 0 and once with
        # y offset 40:
        canvas_0: mock.MagicMock = mock.MagicMock()
        canvas_40: mock.MagicMock = mock.MagicMock()
        root.draw(canvas_0, canvas_height=300, x_offset=0, y_offset=0)
        root.draw(canvas_40, canvas_height=300, x_offset=0, y_offset=40)

        # the drawing with y offset 0 has the candle, the four child triangles, and 31 dots (the 30 keys in the
        # leaves and the crystal ball):
        recorded_0: list[tuple[str, list[tuple[float, float]]]] = _recorded_drawing(
            canvas_0
        )
        names_0: list[str] = [name for name, _ in recorded_0]
        self.assertEqual(names_0.count("fill_rect"), 1)
        self.assertEqual(names_0.count("fill_polygon"), 4)
        self.assertEqual(names_0.count("fill_arc"), 31)

        # a higher y offset moves every point up, i.e. its canvas y is 40 smaller and its x stays the same; exact
        # equality is safe, as all coordinates here are whole numbers or halves:
        recorded_40: list[tuple[str, list[tuple[float, float]]]] = _recorded_drawing(
            canvas_40
        )
        self.assertEqual(
            recorded_40,
            [(name, [(x, y - 40) for x, y in points]) for name, points in recorded_0],
        )

    def test_crystal_ball_lies_on_the_side_of_the_first_sub_triangle(self) -> None:
        """The crystal ball of a node is drawn 25 to the left or right of the center of its triangle: on the side
        on which the first sub-triangle lies. A node and its middle child, which share their center, get opposite
        sides.
        """
        # build a tree with two levels of crystal-ball nodes: the root and its four children:
        tree: ChristmasTree[Vector, str] = ChristmasTree[Vector, str](
            children_per_inner_node=4,
            descriptor=Triangle(Vector(0, 0), Vector(300, 0), Vector(150, 300)),
            number_of_inner_node_levels=2,
            inner_node_factory=ChristmasTree.InnerNodeFactory[Vector, str](
                config="crystalball"
            ),
        )
        root: RadixTrie.AbstractNode[Vector, str] = tree.root
        assert isinstance(root, ChristmasTree.CrystalBallBufferedInnerNode)

        # draw the root and each of its children onto an own mock canvas, and take the x of the last circle, which
        # is the crystal ball of the drawn node, relative to the center of the triangle of the node:
        shifts: list[float] = []
        for node in [root, *root.children]:
            assert isinstance(node, ChristmasTree.CrystalBallBufferedInnerNode)
            assert node.parent_descriptor is not None
            canvas: mock.MagicMock = mock.MagicMock()
            node.draw(canvas, canvas_height=300)
            balls: list[float] = [
                points[0][0]
                for name, points in _recorded_drawing(canvas)
                if name == "fill_arc"
            ]
            shifts.append(balls[-1] - node.parent_descriptor.center().x)

        # the root and its lower-left, top and lower-right child stand on their base: their first sub-triangle is the
        # lower-left one, so the ball is on the left; the middle child stands on its tip: its first sub-triangle is
        # the upper-right one, so the ball is on the right; the centers are thirds of the corners, so the shifts are
        # compared up to rounding:
        self.assertEqual(len(shifts), 5)
        for shift, expected in zip(shifts, [-25, -25, -25, -25, 25]):
            self.assertAlmostEqual(shift, expected)


class ChristmasTreeLeafDescriptorTest(unittest.TestCase):
    """The descriptor of a leaf: the part of the region of its parent inner node that the leaf covers."""

    def test_every_leaf_carries_the_sub_triangle_of_its_parent_inner_node_at_its_own_index(
        self,
    ) -> None:
        """Every leaf of a Christmas tree carries its own sub-triangle as its descriptor: leaf i of an inner node has
        the i-th child descriptor of that node.
        """
        # build a tree with 4 children per inner node and two inner node levels, i.e. 4 inner nodes above 16 leaves:
        tree: ChristmasTree[Vector, str] = ChristmasTree[Vector, str](
            children_per_inner_node=4,
            descriptor=Triangle(Vector(0, 0), Vector(300, 0), Vector(150, 300)),
            number_of_inner_node_levels=2,
        )
        root: RadixTrie.AbstractNode[Vector, str] = tree.root
        self.assertIsInstance(root, RadixTrie.InnerNode)
        assert isinstance(root, RadixTrie.InnerNode)
        self.assertEqual(len(root.children), 4)

        # visit the four inner nodes of the last inner node level; each has four sub-triangles and four leaves:
        for node in root.children:
            self.assertIsInstance(node, RadixTrie.InnerNode)
            assert isinstance(node, RadixTrie.InnerNode)
            assert node.children_descriptors is not None
            self.assertEqual(len(node.children_descriptors), 4)
            self.assertEqual(len(node.children), 4)

            # leaf i carries the very object that is sub-triangle i of its parent (Triangle has no equality of its
            # own, so the check is by identity):
            for i in range(4):
                leaf: RadixTrie.AbstractNode = node.children[i]
                self.assertIsInstance(leaf, RadixTrie.LeafNode)
                assert isinstance(leaf, RadixTrie.LeafNode)
                self.assertIs(leaf.parent_descriptor, node.children_descriptors[i])

    def test_chain_of_the_leaves_is_drawn_from_the_centre_of_each_sub_triangle_to_the_centre_of_the_next(
        self,
    ) -> None:
        """The chain of the leaves is drawn as one line per pair of neighbouring leaves, from the centre of the
        sub-triangle of the left leaf to the centre of the sub-triangle of the right leaf.
        """
        # build a tree whose root is a plain inner node with four leaves, and store no keys:
        tree: ChristmasTree[Vector, str] = ChristmasTree[Vector, str](
            children_per_inner_node=4,
            descriptor=Triangle(Vector(0, 0), Vector(300, 0), Vector(150, 300)),
            number_of_inner_node_levels=1,
            inner_node_factory=ChristmasTree.InnerNodeFactory[Vector, str](
                config="inner"
            ),
        )
        root: RadixTrie.AbstractNode[Vector, str] = tree.root
        self.assertIsInstance(root, RadixTrie.InnerNode)
        assert isinstance(root, RadixTrie.InnerNode)
        assert root.children_descriptors is not None

        # compute the centres of the four sub-triangles in canvas coordinates: the canvas is 300 high and its y axis
        # points down, so a point (x, y) of the tree is drawn at (x, 300 - y):
        centres: list[tuple[float, float]] = [
            (descriptor.center().x, 300 - descriptor.center().y)
            for descriptor in root.children_descriptors
        ]
        self.assertEqual(len(centres), 4)

        # the four centres are four different points, so every line below has a length:
        for k in range(4):
            for m in range(k + 1, 4):
                self.assertNotEqual(centres[k], centres[m])

        # draw the root onto a mock canvas that records every call, and keep the start and end points of the lines:
        canvas: mock.MagicMock = mock.MagicMock()
        root.draw(canvas, canvas_height=300)
        recorded: list[tuple[str, list[tuple[float, float]]]] = _recorded_drawing(
            canvas
        )
        starts: list[tuple[float, float]] = [
            points[0] for name, points in recorded if name == "move_to"
        ]
        ends: list[tuple[float, float]] = [
            points[0] for name, points in recorded if name == "line_to"
        ]

        # four leaves are chained by three lines:
        self.assertEqual(len(starts), 3)
        self.assertEqual(len(ends), 3)

        # line k runs from the centre of sub-triangle k to the centre of sub-triangle k + 1; the comparison allows
        # for rounding, as a centre is computed with a division by 3:
        for k in range(3):
            self.assertAlmostEqual(starts[k][0], centres[k][0])
            self.assertAlmostEqual(starts[k][1], centres[k][1])
            self.assertAlmostEqual(ends[k][0], centres[k + 1][0])
            self.assertAlmostEqual(ends[k][1], centres[k + 1][1])

    def test_leaves_of_a_radix_trie_without_descriptor_have_no_descriptor_and_store_and_find_keys(
        self,
    ) -> None:
        """The leaves of a radix trie that routes by a key mapping and has no descriptor carry no descriptor, and the
        trie stores and finds keys.
        """
        # build a radix trie with 2 children per inner node and two inner node levels that routes by the digits of
        # the key; a Christmas tree cannot be used here, as it always needs a descriptor:
        trie: RadixTrie[str, str] = RadixTrie[str, str](
            key_mapping=PrefixDigitMapping(),
            children_per_inner_node=2,
            number_of_inner_node_levels=2,
        )

        # none of the four leaves has a descriptor:
        leaves: list[RadixTrie.LeafNode] = _leaves(trie.root)
        self.assertEqual(len(leaves), 4)
        for leaf in leaves:
            self.assertIsNone(leaf.parent_descriptor)

        # put two pairs; the digits 1 and 0 of the key "10" name the third leaf from the left:
        trie.put("10", "a")
        trie.put("01", "b")
        self.assertEqual(leaves[2].values, [("10", "a")])

        # the trie finds both values under their keys, and nothing under a key that was not stored:
        self.assertEqual(list(trie.get("10")), ["a"])
        self.assertEqual(list(trie.get("01")), ["b"])
        self.assertEqual(list(trie.get("11")), [])

    def test_trie_with_more_children_per_inner_node_than_sub_descriptors_builds_and_stores_and_finds_keys(
        self,
    ) -> None:
        """A Christmas tree with one inner node level whose inner node has more children than a triangle has
        sub-triangles can be built if it routes by a key mapping: the leaves beyond the fourth carry no descriptor,
        and the tree stores and finds keys.
        """
        # build a tree with 5 children per inner node and one inner node level over a triangle, which splits into
        # only four sub-triangles; the key mapping routes every key to the first child:
        tree: ChristmasTree[Vector, str] = ChristmasTree[Vector, str](
            children_per_inner_node=5,
            descriptor=Triangle(Vector(0, 0), Vector(300, 0), Vector(150, 300)),
            key_mapping=_FirstChildMapping(),
            number_of_inner_node_levels=1,
        )
        root: RadixTrie.AbstractNode[Vector, str] = tree.root
        assert isinstance(root, RadixTrie.InnerNode)
        assert root.children_descriptors is not None

        # the first four leaves carry the four sub-triangles, the fifth leaf carries no descriptor:
        leaves: list[RadixTrie.LeafNode] = _leaves(root)
        self.assertEqual(len(leaves), 5)
        for i in range(4):
            self.assertIs(leaves[i].parent_descriptor, root.children_descriptors[i])
        self.assertIsNone(leaves[4].parent_descriptor)

        # the tree stores a pair and finds it again:
        tree.put(Vector(100, 50), "a")
        self.assertEqual(list(tree.get(Vector(100, 50))), ["a"])

    def test_every_key_stored_in_a_leaf_lies_inside_the_descriptor_of_that_leaf(
        self,
    ) -> None:
        """Every key that a Christmas tree stores in a leaf lies inside the descriptor of that leaf."""
        triangle: Triangle = Triangle(Vector(0, 0), Vector(300, 0), Vector(150, 300))

        # build a tree with 4 children per inner node and two levels of plain inner nodes, i.e. 16 leaves:
        tree: ChristmasTree[Vector, str] = ChristmasTree[Vector, str](
            children_per_inner_node=4,
            descriptor=triangle,
            number_of_inner_node_levels=2,
        )

        # put ten points with whole-number coordinates that all lie inside the triangle:
        points: list[Vector] = [Vector(100 + 7 * i, 20 + 5 * i) for i in range(10)]
        for i, point in enumerate(points):
            self.assertTrue(triangle.contains(point))
            tree.put(point, str(i))

        # plain inner nodes have no buffer, so all ten pairs are in the leaves:
        leaves: list[RadixTrie.LeafNode] = _leaves(tree.root)
        self.assertEqual(len(leaves), 16)
        self.assertEqual(sum(len(leaf.values) for leaf in leaves), 10)

        # the 16 leaves carry 16 different descriptors, one sub-triangle each:
        self.assertEqual(len({id(leaf.parent_descriptor) for leaf in leaves}), 16)

        # every leaf has a descriptor, and that descriptor contains every key the leaf stores:
        for leaf in leaves:
            self.assertIsNotNone(leaf.parent_descriptor)
            assert leaf.parent_descriptor is not None
            for key, _ in leaf.values:
                self.assertTrue(leaf.parent_descriptor.contains(key))


class ChristmasTreeCrystalBallFilterTest(unittest.TestCase):
    """The bloom filter of a crystal-ball node: which keys it may contain, and which lookups it answers itself."""

    def _new_root(self) -> ChristmasTree.CrystalBallBufferedInnerNode:
        """Returns the root of a new Christmas tree with one level of crystal-ball inner nodes and 4 leaves."""
        triangle: Triangle = Triangle(Vector(0, 0), Vector(300, 0), Vector(150, 300))

        # build the tree; its only inner node is the root:
        tree: ChristmasTree[Vector, str] = ChristmasTree[Vector, str](
            children_per_inner_node=4,
            descriptor=triangle,
            number_of_inner_node_levels=1,
            inner_node_factory=ChristmasTree.InnerNodeFactory[Vector, str](
                config="crystalball"
            ),
        )
        root: RadixTrie.AbstractNode | None = tree.root
        assert isinstance(root, ChristmasTree.CrystalBallBufferedInnerNode)
        return root

    def test_fresh_node_does_not_claim_to_contain_a_key(self) -> None:
        """A fresh crystal-ball node reports that it does not contain a key that was never put into it."""
        root: ChristmasTree.CrystalBallBufferedInnerNode = self._new_root()
        self.assertFalse(root.might_contain(Vector(150, 100)))

    def test_node_might_contain_a_key_after_the_key_was_put(self) -> None:
        """A crystal-ball node reports for a key that was put into it that it might contain it."""
        root: ChristmasTree.CrystalBallBufferedInnerNode = self._new_root()
        root.put(Vector(150, 100), "a")
        self.assertTrue(root.might_contain(Vector(150, 100)))

    def test_get_of_a_key_whose_filter_bit_is_unset_does_not_ask_any_child(
        self,
    ) -> None:
        """A lookup of a key whose filter bit is not set returns nothing, and the node does not ask any child."""
        root: ChristmasTree.CrystalBallBufferedInnerNode = self._new_root()

        # replace the four leaves by mock objects that record every call:
        children: list[mock.MagicMock] = [mock.MagicMock() for _ in range(4)]
        root.children = cast(list[RadixTrie.AbstractNode], children)

        # look up a key in the fresh node, whose filter has no bit set:
        self.assertFalse(root.might_contain(Vector(150, 100)))
        self.assertEqual(list(root.get(Vector(150, 100))), [])
        for child in children:
            child.get.assert_not_called()

    def test_get_of_a_key_whose_filter_bit_is_set_asks_the_child_of_the_key(
        self,
    ) -> None:
        """A lookup of a key whose filter bit is set goes on to the child whose sub-triangle contains the key."""
        root: ChristmasTree.CrystalBallBufferedInnerNode = self._new_root()

        # put the key, which sets its filter bit; the pair stays in the buffer of the node:
        key: Vector = Vector(150, 250)
        root.put(key, "a")
        self.assertTrue(root.might_contain(key))

        # replace the four leaves by mock objects whose lookups find nothing:
        children: list[mock.MagicMock] = [mock.MagicMock() for _ in range(4)]
        for child in children:
            child.get.return_value = iter([])
        root.children = cast(list[RadixTrie.AbstractNode], children)

        # the lookup returns the buffered value and asks only the child of the top sub-triangle (child 1), one level
        # below the node:
        self.assertEqual(list(root.get(key)), ["a"])
        children[1].get.assert_called_once_with(key, 1)
        for child in [children[0], children[2], children[3]]:
            child.get.assert_not_called()


if __name__ == "__main__":
    unittest.main()
