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

import contextlib
import io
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


class _FifthChildMapping(KeyMapping[Vector, str]):
    """A key mapping that routes every key to the fifth child of every inner node, a child that none of the four
    sub-triangles of a Christmas tree covers."""

    def map(self, key: Vector, level: int, descriptor: Descriptor | None = None) -> int:
        """See :meth:`KeyMapping.map`.

        Returns 4 for every key and level; ``descriptor`` is ignored.
        """
        return 4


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


class _TwoChildrenDigitMapping(KeyMapping[str, str]):
    """Maps a key of decimal digits to a child of an inner node with two children by the digit at the level of the
    node, like :class:`PrefixDigitMapping`; unlike that mapping, it rejects a digit of 2 or more, which names no child.

    Example: the key "10" goes to child 1 on level 0 and to child 0 on level 1; the key "12" goes to child 1 on level
    0 and is rejected on level 1.
    """

    def map(self, key: str, level: int, descriptor: Descriptor | None = None) -> int:
        """See :meth:`KeyMapping.map`.

        Raises a ValueError if the digit is 2 or more; ``descriptor`` is ignored.
        """
        digit: int = int(key[level])
        if digit >= 2:
            raise ValueError(
                f"digit {digit} of the key {key} names no child of an inner node with two children"
            )
        return digit


def _put_ten_keys_into_the_four_sub_triangles(tree: ChristmasTree[Vector, str]) -> None:
    """Puts 10 keys into a Christmas tree over the triangle (0, 0), (300, 0), (150, 300): key i, with the value
    ``str(i)``, lies in sub-triangle i % 4. So the keys 0, 4 and 8 lie in the lower-left sub-triangle (child 0), 1, 5
    and 9 in the top one (child 1), 2 and 6 in the lower-right one (child 2) and 3 and 7 in the centre one (child 3).
    """
    # one point in each sub-triangle, in the order of the children:
    points: list[Vector] = [
        Vector(50, 20),
        Vector(150, 250),
        Vector(250, 20),
        Vector(150, 100),
    ]

    # key i is the point of its sub-triangle moved up by i, so that no two keys are equal:
    for i in range(10):
        tree.put(points[i % 4] + Vector(0, i), str(i))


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


class ChristmasTreeChildrenAndSubTrianglesTest(unittest.TestCase):
    """Christmas trees whose inner nodes have more or fewer children than a triangle has sub-triangles."""

    def test_tree_with_more_children_than_sub_triangles_on_two_inner_node_levels_builds_and_stores_and_finds_keys(
        self,
    ) -> None:
        """A Christmas tree with two inner node levels whose inner nodes have five children, one more than a
        triangle has sub-triangles, can be built if it routes by a key mapping: the first four children of the root
        cover the four sub-triangles of the root, the fifth child and its leaves carry no descriptor, and the tree
        stores and finds a key that the mapping sends to the fifth child.
        """
        # build a tree with 5 children per inner node and two inner node levels, i.e. the root, 5 inner nodes and 25
        # leaves; the key mapping routes every key to the fifth child:
        tree: ChristmasTree[Vector, str] = ChristmasTree[Vector, str](
            children_per_inner_node=5,
            descriptor=Triangle(Vector(0, 0), Vector(300, 0), Vector(150, 300)),
            key_mapping=_FifthChildMapping(),
            number_of_inner_node_levels=2,
        )
        self.assertEqual(tree.number_of_nodes(), 31)
        root: RadixTrie.AbstractNode[Vector, str] = tree.root
        assert isinstance(root, RadixTrie.InnerNode)
        assert root.children_descriptors is not None
        self.assertEqual(len(root.children), 5)

        # child i of the first four children of the root is an inner node over sub-triangle i of the root (Triangle
        # has no equality of its own, so the check is by identity):
        for i in range(4):
            child: RadixTrie.AbstractNode[Vector, str] = root.children[i]
            self.assertIsInstance(child, RadixTrie.InnerNode)
            assert isinstance(child, RadixTrie.InnerNode)
            self.assertIs(child.parent_descriptor, root.children_descriptors[i])

        # the fifth child covers no part of the triangle, so neither it nor any of its five leaves has a descriptor:
        fifth: RadixTrie.AbstractNode[Vector, str] = root.children[4]
        self.assertIsInstance(fifth, RadixTrie.InnerNode)
        assert isinstance(fifth, RadixTrie.InnerNode)
        self.assertIsNone(fifth.parent_descriptor)
        self.assertIsNone(fifth.children_descriptors)
        fifth_leaves: list[RadixTrie.LeafNode] = _leaves(fifth)
        self.assertEqual(len(fifth_leaves), 5)
        for leaf in fifth_leaves:
            self.assertIsNone(leaf.parent_descriptor)

        # the mapping sends the key to the fifth leaf of the fifth child, and the tree finds it there:
        tree.put(Vector(100, 50), "a")
        self.assertEqual(fifth_leaves[4].values, [(Vector(100, 50), "a")])
        self.assertEqual(list(tree.get(Vector(100, 50))), ["a"])

    def test_show_of_a_tree_with_more_children_than_sub_triangles_prints_every_sub_triangle_and_every_leaf(
        self,
    ) -> None:
        """show prints a Christmas tree whose inner node has five children, one more than a triangle has
        sub-triangles: one descriptor line for each of the four sub-triangles, in the order of the children, and all
        five leaves.
        """
        # build a tree with 5 children per inner node and one inner node level; the key mapping routes every key to
        # the first child:
        tree: ChristmasTree[Vector, str] = ChristmasTree[Vector, str](
            children_per_inner_node=5,
            descriptor=Triangle(Vector(0, 0), Vector(300, 0), Vector(150, 300)),
            key_mapping=_FirstChildMapping(),
            number_of_inner_node_levels=1,
        )
        root: RadixTrie.AbstractNode[Vector, str] = tree.root
        assert isinstance(root, RadixTrie.InnerNode)
        assert root.children_descriptors is not None

        # print the tree into a string instead of onto the screen:
        output: io.StringIO = io.StringIO()
        with contextlib.redirect_stdout(output):
            tree.show()
        lines: list[str] = output.getvalue().splitlines()

        # there is one descriptor line per sub-triangle, and line i shows sub-triangle i:
        descriptor_lines: list[str] = [line for line in lines if "descriptor:" in line]
        self.assertEqual(len(descriptor_lines), 4)
        for i in range(4):
            self.assertIn(str(root.children_descriptors[i]), descriptor_lines[i])

        # all five leaves are printed:
        leaf_lines: list[str] = [line for line in lines if line.strip() == "LeafNode {"]
        self.assertEqual(len(leaf_lines), 5)

    def test_key_in_a_sub_triangle_without_a_child_is_rejected_and_not_stored(
        self,
    ) -> None:
        """A Christmas tree that routes by the sub-triangles and whose inner node has three children, one fewer than a
        triangle has sub-triangles, rejects a key in the fourth sub-triangle, which has no child, with a ValueError,
        both when the key is put and when it is looked up; the key is neither stored nor counted. A key in a
        sub-triangle with a child is still stored and found.
        """
        # build a tree with 3 children per inner node and one inner node level, routed by the sub-triangles:
        tree: ChristmasTree[Vector, str] = ChristmasTree[Vector, str](
            children_per_inner_node=3,
            descriptor=Triangle(Vector(0, 0), Vector(300, 0), Vector(150, 300)),
            number_of_inner_node_levels=1,
        )
        leaves: list[RadixTrie.LeafNode] = _leaves(tree.root)
        self.assertEqual(len(leaves), 3)

        # the point (150, 100) lies in the centre sub-triangle (sub-triangle 3), for which the root has no child: the
        # put raises, the tree is still empty, and no leaf holds a pair:
        with self.assertRaisesRegex(ValueError, "names no child"):
            tree.put(Vector(150, 100), "x")
        self.assertEqual(tree.size(), 0)
        for leaf in leaves:
            self.assertEqual(leaf.values, [])

        # a lookup of the point raises as well; it is read out in full, as get may return a lazy iterator:
        with self.assertRaisesRegex(ValueError, "names no child"):
            list(tree.get(Vector(150, 100)))

        # the point (50, 20) lies in the lower-left sub-triangle (child 0): it is stored in the first leaf and found:
        tree.put(Vector(50, 20), "a")
        self.assertEqual(leaves[0].values, [(Vector(50, 20), "a")])
        self.assertEqual(list(tree.get(Vector(50, 20))), ["a"])
        self.assertEqual(tree.size(), 1)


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

    def test_get_of_a_key_outside_the_triangle_returns_nothing_until_its_filter_bit_is_set(
        self,
    ) -> None:
        """A lookup of a key outside the triangle returns nothing while the filter bit of the key is unset, as the
        node answers it itself; once the bit is set, the node routes the key, which no sub-triangle contains, and
        raises a ValueError.
        """
        root: ChristmasTree.CrystalBallBufferedInnerNode = self._new_root()
        outside: Vector = Vector(-1, -1)

        # the fresh node has no filter bit set, so it answers the lookup without routing the key:
        self.assertEqual(list(root.get(outside)), [])

        # set every filter bit, as many puts would, so that the bit of the key is set whatever its hash value is; now
        # the node routes the key and finds no child for it:
        root.poor_mans_bloom_filter = [True] * root.poor_mans_bloom_filter_size
        with self.assertRaisesRegex(
            ValueError, "not contained in any child descriptor"
        ):
            list(root.get(outside))

    def test_put_of_a_key_outside_the_triangle_raises_and_sets_no_filter_bit(
        self,
    ) -> None:
        """A crystal-ball node rejects a key that no sub-triangle contains with a ValueError and sets no filter bit
        for it, so that a later lookup of the key returns nothing.
        """
        root: ChristmasTree.CrystalBallBufferedInnerNode = self._new_root()
        outside: Vector = Vector(-1, -1)

        # the put raises at once:
        with self.assertRaisesRegex(
            ValueError, "not contained in any child descriptor"
        ):
            root.put(outside, "x")

        # the filter is still empty, and nothing was buffered:
        self.assertEqual(
            root.poor_mans_bloom_filter, [False] * root.poor_mans_bloom_filter_size
        )
        self.assertEqual(root.buffer, [])

        # so the node answers a lookup of the key itself, with nothing:
        self.assertEqual(list(root.get(outside)), [])

    def test_put_of_a_key_the_filter_cannot_hash_raises_and_stores_nothing(
        self,
    ) -> None:
        """A crystal-ball node computes the filter bit of a key before it stores the key, so a key the filter cannot
        hash is not stored: a string has no ``my_hash``, so its put raises an AttributeError, and the buffer, the
        filter and the sizes of the node and of the tree stay empty.
        """
        # build a tree whose root is a crystal-ball node with 2 leaves, routed by the digits of the string keys; a
        # Christmas tree needs a triangle, which the mapping does not use:
        tree: ChristmasTree[str, str] = ChristmasTree[str, str](
            children_per_inner_node=2,
            descriptor=Triangle(Vector(0, 0), Vector(300, 0), Vector(150, 300)),
            key_mapping=PrefixDigitMapping(),
            number_of_inner_node_levels=1,
            inner_node_factory=ChristmasTree.InnerNodeFactory[str, str](
                config="crystalball"
            ),
        )
        root: RadixTrie.AbstractNode[str, str] = tree.root
        assert isinstance(root, ChristmasTree.CrystalBallBufferedInnerNode)

        # the digit 1 of the key "1" names child 1 of the root, but the filter cannot hash the key, so the put raises:
        with self.assertRaisesRegex(AttributeError, "my_hash"):
            tree.put("1", "a")

        # nothing was buffered, the node and the tree are empty, and no filter bit is set:
        self.assertEqual(root.buffer, [])
        self.assertEqual(root.size(), 0)
        self.assertEqual(tree.size(), 0)
        self.assertEqual(
            root.poor_mans_bloom_filter, [False] * root.poor_mans_bloom_filter_size
        )


class ChristmasTreeSizeTest(unittest.TestCase):
    """The number of keys in a Christmas tree and in each of its nodes."""

    def test_size_of_every_buffered_node_counts_the_keys_in_its_buffer_and_below_it(
        self,
    ) -> None:
        """The size of a buffered inner node is the number of pairs in its buffer and below it, so the root has the
        size of the tree, whether the keys wait in buffers or have reached the leaves.
        """
        triangle: Triangle = Triangle(Vector(0, 0), Vector(300, 0), Vector(150, 300))

        # build a tree with two levels of buffered inner nodes: the root and its four children, above 16 leaves:
        tree: ChristmasTree[Vector, str] = ChristmasTree[Vector, str](
            children_per_inner_node=4,
            descriptor=triangle,
            number_of_inner_node_levels=2,
            inner_node_factory=ChristmasTree.InnerNodeFactory[Vector, str](
                config="buffered"
            ),
        )
        root: RadixTrie.AbstractNode[Vector, str] = tree.root
        assert isinstance(root, ChristmasTree.BufferedInnerNode)

        # let the root buffer 4 pairs and each child 1 pair, so that a few puts move keys down:
        root.max_buffer_size = 4
        for child in root.children:
            assert isinstance(child, ChristmasTree.BufferedInnerNode)
            child.max_buffer_size = 1

        # put 10 keys: the puts of the keys 4 and 8 flush the root, so keys 0 to 3 reach the leaves, keys 4 to 7 wait
        # in the buffers of the children, and keys 8 and 9 wait in the buffer of the root:
        _put_ten_keys_into_the_four_sub_triangles(tree)
        self.assertEqual(len(root.buffer), 2)
        for child in root.children:
            assert isinstance(child, ChristmasTree.BufferedInnerNode)
            self.assertEqual(len(child.buffer), 1)

        # each child holds two keys, one in its buffer and one in a leaf; the root counts all 10 keys:
        self.assertEqual([child.size() for child in root.children], [2, 2, 2, 2])
        self.assertEqual(root.size(), 10)
        self.assertEqual(tree.size(), 10)

        # after flushing, all keys are in the leaves: the children hold 3, 3, 2 and 2 keys, and the root still 10:
        tree.flush_all_buffers()
        self.assertEqual([child.size() for child in root.children], [3, 3, 2, 2])
        self.assertEqual(root.size(), 10)
        self.assertEqual(tree.size(), 10)

    def test_size_of_every_plain_inner_node_counts_the_keys_below_it(self) -> None:
        """The size of a plain inner node is the number of pairs in the leaves below it, so the root has the size of
        the tree.
        """
        triangle: Triangle = Triangle(Vector(0, 0), Vector(300, 0), Vector(150, 300))

        # build a tree with two levels of plain inner nodes, which pass every key straight on to the leaves:
        tree: ChristmasTree[Vector, str] = ChristmasTree[Vector, str](
            children_per_inner_node=4,
            descriptor=triangle,
            number_of_inner_node_levels=2,
            inner_node_factory=ChristmasTree.InnerNodeFactory[Vector, str](
                config="inner"
            ),
        )
        root: RadixTrie.AbstractNode[Vector, str] = tree.root
        assert isinstance(root, RadixTrie.InnerNode)

        # put 10 keys; the four children hold 3, 3, 2 and 2 of them, and the root all 10:
        _put_ten_keys_into_the_four_sub_triangles(tree)
        self.assertEqual([child.size() for child in root.children], [3, 3, 2, 2])
        self.assertEqual(root.size(), 10)
        self.assertEqual(tree.size(), 10)

    def test_put_of_a_key_outside_the_triangle_raises_and_leaves_the_size_unchanged(
        self,
    ) -> None:
        """A put whose key no sub-triangle contains raises a ValueError and is not counted in the size of the tree."""
        triangle: Triangle = Triangle(Vector(0, 0), Vector(300, 0), Vector(150, 300))

        # build a tree with one level of plain inner nodes:
        tree: ChristmasTree[Vector, str] = ChristmasTree[Vector, str](
            children_per_inner_node=4,
            descriptor=triangle,
            number_of_inner_node_levels=1,
            inner_node_factory=ChristmasTree.InnerNodeFactory[Vector, str](
                config="inner"
            ),
        )

        # the point (-1, -1) lies outside the triangle: the put raises, and the tree is still empty:
        with self.assertRaisesRegex(
            ValueError, "not contained in any child descriptor"
        ):
            tree.put(Vector(-1, -1), "x")
        self.assertEqual(tree.size(), 0)

    def test_delete_is_not_supported_and_leaves_the_size_unchanged(self) -> None:
        """delete raises a NotImplementedError and leaves the size of the tree as it was, both for an empty tree and
        for a tree with one key.
        """
        triangle: Triangle = Triangle(Vector(0, 0), Vector(300, 0), Vector(150, 300))
        tree: ChristmasTree[Vector, str] = ChristmasTree[Vector, str](
            children_per_inner_node=4,
            descriptor=triangle,
            number_of_inner_node_levels=1,
        )

        # deleting from the empty tree raises, and the tree stays empty:
        with self.assertRaises(NotImplementedError):
            tree.delete(Vector(150, 100), "a")
        self.assertEqual(tree.size(), 0)

        # deleting the only pair of a tree raises, and the tree still has the pair:
        tree.put(Vector(150, 100), "a")
        with self.assertRaises(NotImplementedError):
            tree.delete(Vector(150, 100), "a")
        self.assertEqual(tree.size(), 1)
        self.assertEqual(list(tree.get(Vector(150, 100))), ["a"])


class ChristmasTreeBufferTest(unittest.TestCase):
    """The buffers of the buffered inner nodes of a Christmas tree: their size, the keys they take, how they are
    flushed and the order in which a lookup returns the values in them."""

    def test_buffer_must_hold_at_least_one_pair(self) -> None:
        """A buffered node needs room for at least one pair: a maximum buffer size of 0 or below raises a
        ValueError, and 1 is accepted.
        """
        triangle: Triangle = Triangle(Vector(0, 0), Vector(300, 0), Vector(150, 300))

        # a buffer without room, or with less than none, is rejected:
        for max_buffer_size in [0, -1]:
            with self.subTest(max_buffer_size=max_buffer_size):
                with self.assertRaisesRegex(
                    ValueError, "max_buffer_size must be at least 1"
                ):
                    ChristmasTree.BufferedInnerNode(
                        parent_descriptor=triangle, max_buffer_size=max_buffer_size
                    )

        # a buffer for a single pair is the smallest one:
        node: ChristmasTree.BufferedInnerNode = ChristmasTree.BufferedInnerNode(
            parent_descriptor=triangle, max_buffer_size=1
        )
        self.assertEqual(node.max_buffer_size, 1)

    def test_put_of_a_key_outside_the_triangle_raises_before_it_is_buffered(
        self,
    ) -> None:
        """A buffered node rejects a key that no sub-triangle contains with a ValueError at once, without buffering
        it; flushing afterwards works, the keys put before are found once, and the tree counts only them.
        """
        triangle: Triangle = Triangle(Vector(0, 0), Vector(300, 0), Vector(150, 300))

        # build a tree whose root is a buffered node with four leaves:
        tree: ChristmasTree[Vector, str] = ChristmasTree[Vector, str](
            children_per_inner_node=4,
            descriptor=triangle,
            number_of_inner_node_levels=1,
            inner_node_factory=ChristmasTree.InnerNodeFactory[Vector, str](
                config="buffered"
            ),
        )
        root: RadixTrie.AbstractNode[Vector, str] = tree.root
        assert isinstance(root, ChristmasTree.BufferedInnerNode)

        # put a key inside the triangle; it waits in the buffer of the root:
        inside: Vector = Vector(150, 100)
        tree.put(inside, "a")
        self.assertEqual(root.buffer, [(inside, "a")])

        # the point (-1, -1) lies outside the triangle: the put raises, and the buffer is as before:
        with self.assertRaisesRegex(
            ValueError, "not contained in any child descriptor"
        ):
            tree.put(Vector(-1, -1), "x")
        self.assertEqual(root.buffer, [(inside, "a")])

        # flushing moves the inside key into its leaf; it is found once, and the tree counts one key:
        tree.flush_all_buffers()
        self.assertEqual(root.buffer, [])
        self.assertEqual(list(tree.get(inside)), ["a"])
        self.assertEqual(tree.size(), 1)

    def test_put_of_a_key_whose_digit_names_no_child_raises_before_it_is_buffered(
        self,
    ) -> None:
        """A buffered node routed by a key mapping rejects a key whose digit names no child with a ValueError at
        once, without buffering or counting it; flushing afterwards works, and the key put before is found once.
        """
        # build a tree with two levels of buffered inner nodes and 2 children each, routed by the digits of the key;
        # a Christmas tree needs a triangle, which the mapping does not use:
        tree: ChristmasTree[str, str] = ChristmasTree[str, str](
            children_per_inner_node=2,
            descriptor=Triangle(Vector(0, 0), Vector(300, 0), Vector(150, 300)),
            key_mapping=PrefixDigitMapping(),
            number_of_inner_node_levels=2,
            inner_node_factory=ChristmasTree.InnerNodeFactory[str, str](
                config="buffered"
            ),
        )
        root: RadixTrie.AbstractNode[str, str] = tree.root
        assert isinstance(root, ChristmasTree.BufferedInnerNode)

        # put the key "10", whose digits name child 1 and then leaf 0; it waits in the buffer of the root:
        tree.put("10", "a")
        self.assertEqual(root.buffer, [("10", "a")])

        # the digit 9 of the key "9" names no child of the root, which has only 2: the put raises, the buffer is as
        # before, and the root and the tree still count one key:
        with self.assertRaisesRegex(ValueError, "names no child"):
            tree.put("9", "x")
        self.assertEqual(root.buffer, [("10", "a")])
        self.assertEqual(root.size(), 1)
        self.assertEqual(tree.size(), 1)

        # flushing moves the key "10" into its leaf; it is found once, and the tree counts one key:
        tree.flush_all_buffers()
        self.assertEqual(root.buffer, [])
        self.assertEqual(list(tree.get("10")), ["a"])
        self.assertEqual(tree.size(), 1)

    def test_pair_whose_push_fails_stays_at_the_front_of_the_buffer(self) -> None:
        """If a child rejects a pair while the root flushes its buffer, the flush raises; the pairs pushed before
        are in the child exactly once, and the rejected pair stays at the front of the buffer of the root, so the next
        flush raises again, and still nothing is lost or duplicated.
        """
        # build a tree with two levels of buffered inner nodes and 2 children each, routed by the digits of the key;
        # a Christmas tree needs a triangle, which the mapping does not use:
        tree: ChristmasTree[str, str] = ChristmasTree[str, str](
            children_per_inner_node=2,
            descriptor=Triangle(Vector(0, 0), Vector(300, 0), Vector(150, 300)),
            key_mapping=_TwoChildrenDigitMapping(),
            number_of_inner_node_levels=2,
            inner_node_factory=ChristmasTree.InnerNodeFactory[str, str](
                config="buffered"
            ),
        )
        root: RadixTrie.AbstractNode[str, str] = tree.root
        assert isinstance(root, ChristmasTree.BufferedInnerNode)

        # put the key "10", then the key "12": the root takes both, as their first digit names its child 1; they wait
        # in the buffer of the root:
        tree.put("10", "a")
        tree.put("12", "b")
        self.assertEqual(root.buffer, [("10", "a"), ("12", "b")])

        # flushing pushes "10" into child 1, which then rejects "12", as its second digit names no child:
        with self.assertRaisesRegex(ValueError, "names no child"):
            tree.flush_all_buffers()

        # "10" is found exactly once, and "12" is still at the front of the buffer of the root:
        self.assertEqual(list(tree.get("10")), ["a"])
        self.assertEqual(root.buffer, [("12", "b")])

        # the next flush raises again and changes nothing:
        with self.assertRaisesRegex(ValueError, "names no child"):
            tree.flush_all_buffers()
        self.assertEqual(list(tree.get("10")), ["a"])
        self.assertEqual(root.buffer, [("12", "b")])

    def _check_values_of_a_key_come_back_in_insertion_order(
        self, tree: ChristmasTree[Vector, str], key: Vector, filler: Vector
    ) -> None:
        """Puts the values "a", "b" and "c" under the given key, with values of the filler key in between, so that
        "a" lands in a leaf, "b" in the buffer of child 1 of the root and "c" in the buffer of the root; checks that
        a lookup returns them in this order, before and after all buffers are flushed.

        @param tree: an empty tree with two levels of buffered inner nodes
        @param key: a key that the tree routes to child 1 of the root and on to leaf 1 of that child
        @param filler: a key that the tree routes to child 0 of the root
        """
        root: RadixTrie.AbstractNode[Vector, str] = tree.root
        assert isinstance(root, ChristmasTree.BufferedInnerNode)

        # let the root buffer 2 pairs and each of its children 1 pair, so that a few puts fill the buffers:
        root.max_buffer_size = 2
        for child in root.children:
            assert isinstance(child, ChristmasTree.BufferedInnerNode)
            child.max_buffer_size = 1

        # put the values of the key with filler values in between: the puts of "y" and "z" find the buffer of the root
        # full and flush it, so first "a" and then "b" move into child 1, where "b" pushes "a" on into the leaf:
        pairs: list[tuple[Vector, str]] = [
            (key, "a"),
            (filler, "x"),
            (filler, "y"),
            (key, "b"),
            (filler, "z"),
            (key, "c"),
        ]
        for k, v in pairs:
            tree.put(k, v)

        # "a" is in leaf 1 of child 1, "b" in the buffer of child 1 and "c" in the buffer of the root:
        child: RadixTrie.AbstractNode[Vector, str] = root.children[1]
        assert isinstance(child, ChristmasTree.BufferedInnerNode)
        leaf: RadixTrie.AbstractNode[Vector, str] = child.children[1]
        assert isinstance(leaf, RadixTrie.LeafNode)
        self.assertEqual(leaf.values, [(key, "a")])
        self.assertEqual(child.buffer, [(key, "b")])
        self.assertEqual(root.buffer, [(filler, "z"), (key, "c")])

        # a lookup returns the values in the order they were put:
        self.assertEqual(list(tree.get(key)), ["a", "b", "c"])

        # after flushing, all three values are in the leaf, and a lookup returns them in the same order:
        tree.flush_all_buffers()
        self.assertEqual(leaf.values, [(key, "a"), (key, "b"), (key, "c")])
        self.assertEqual(list(tree.get(key)), ["a", "b", "c"])

    def test_values_of_a_key_routed_by_sub_triangles_come_back_in_insertion_order(
        self,
    ) -> None:
        """A lookup returns the values of a key in the order they were put, wherever they wait: in a leaf, in the
        buffer of a child or in the buffer of the root; here the sub-triangles route the keys.
        """
        # build a tree with two levels of buffered inner nodes over the triangle, with 4 children each:
        tree: ChristmasTree[Vector, str] = ChristmasTree[Vector, str](
            children_per_inner_node=4,
            descriptor=Triangle(Vector(0, 0), Vector(300, 0), Vector(150, 300)),
            number_of_inner_node_levels=2,
            inner_node_factory=ChristmasTree.InnerNodeFactory[Vector, str](
                config="buffered"
            ),
        )

        # the key (150, 250) lies in the top sub-triangle (child 1) on both levels, the filler (50, 20) in the
        # lower-left one (child 0):
        self._check_values_of_a_key_come_back_in_insertion_order(
            tree, key=Vector(150, 250), filler=Vector(50, 20)
        )

    def test_values_of_a_key_routed_by_a_key_mapping_come_back_in_insertion_order(
        self,
    ) -> None:
        """A lookup returns the values of a key in the order they were put, wherever they wait: in a leaf, in the
        buffer of a child or in the buffer of the root; here a key mapping routes the keys.
        """
        # build a tree with two levels of buffered inner nodes with 2 children each, routed by the binary digits of x:
        tree: ChristmasTree[Vector, str] = ChristmasTree[Vector, str](
            children_per_inner_node=2,
            descriptor=Triangle(Vector(0, 0), Vector(300, 0), Vector(150, 300)),
            key_mapping=_BinaryDigitsOfXMapping(),
            number_of_inner_node_levels=2,
            inner_node_factory=ChristmasTree.InnerNodeFactory[Vector, str](
                config="buffered"
            ),
        )

        # 6 is 110 in binary, so the key (6, 0) goes to child 1 and on to its leaf 1; 1 is 001, so the filler (1, 0)
        # goes to child 0:
        self._check_values_of_a_key_come_back_in_insertion_order(
            tree, key=Vector(6, 0), filler=Vector(1, 0)
        )


if __name__ == "__main__":
    unittest.main()
