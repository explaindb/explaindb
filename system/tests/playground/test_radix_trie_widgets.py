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
"""Tests for the widgets of the radix trie playground, driven without a kernel via the values of the controls."""

from __future__ import annotations

import re
import unittest
import xml.etree.ElementTree as ET

from system.indexes.radix_trie import RadixTrie
from system.playground.radix_trie_playground import (
    BITS_PER_LEVEL,
    KEY_BITS,
    Lookup,
    TrieShape,
    build_trie,
    lookup_path,
    occupancy_by_level,
    statistics,
)
from system.playground.radix_trie_widgets import (
    BITS_ALPHA,
    CAPTION_HEIGHT,
    DEFAULT_BITS_PER_LEVEL,
    DEFAULT_KEYS,
    DEFAULT_LOOKUP,
    FOOTER_HEIGHT,
    LABEL_FONTS,
    LEAF_HEIGHT,
    LEVEL_HEIGHT,
    LEVEL_RGB,
    MARGIN,
    NODE_HEIGHT,
    PICTURE_ALPHA,
    TREE_WIDTH,
    RadixTriePlayground,
    key_bits_html,
    level_colour,
    level_top,
    node_span,
    parse_key,
    parse_keys,
    path_html,
    slot_label_font,
    statistics_html,
    tree_svg,
)

# the note the error line adds to every message:
LAST_VALID: str = "the view shows the last valid input"
# the name space of the elements of an SVG (Scalable Vector Graphics) picture:
SVG: str = "{http://www.w3.org/2000/svg}"


def picture(view: str) -> ET.Element:
    """Returns the one SVG picture in the given HTML as a tree of elements."""
    pictures: list[str] = re.findall(r"<svg.*?</svg>", view, re.DOTALL)
    if len(pictures) != 1:
        raise AssertionError(f"{len(pictures)} pictures in the view, not one")
    return ET.fromstring(pictures[0])


def drawn(view: str, *classes: str) -> list[ET.Element]:
    """Returns the elements of the picture in the given HTML that have all the given CSS (Cascading Style Sheets)
    classes, in the order of the picture."""
    return [
        element
        for element in picture(view).iter()
        if set(classes) <= set(element.get("class", "").split())
    ]


def captions(view: str) -> list[str]:
    """Returns the texts of the picture in the given HTML other than the labels of the slots, in the order of the
    picture."""
    return [
        text.text or ""
        for text in picture(view).iter(f"{SVG}text")
        if text.get("class") != "rt-label"
    ]


def labels(view: str, level: int | None = None) -> list[ET.Element]:
    """Returns the labels of the slots in the picture in the given HTML, in the order of the picture; with a level,
    only the labels that lie in the row of nodes of that level."""
    return [
        label
        for label in drawn(view, "rt-label")
        if level is None
        or level_top(level)
        <= float(label.get("y", ""))
        <= level_top(level) + NODE_HEIGHT
    ]


def segments(path: ET.Element) -> list[tuple[float, float, float, float]]:
    """Returns the straight lines of a path of the picture, each written as ``M x y L x y`` in its attribute ``d``:
    per line the x and y of its start and the x and y of its end."""
    return [
        (float(start_x), float(start_y), float(end_x), float(end_y))
        for start_x, start_y, end_x, end_y in re.findall(
            r"M([\d.]+) ([\d.]+)L([\d.]+) ([\d.]+)", path.get("d", "")
        )
    ]


def way_counts(view: str) -> tuple[int, int]:
    """Returns how many inner nodes and how many leaves the picture in the given HTML frames as the way of the
    key."""
    return len(drawn(view, "rt-node", "rt-path")), len(
        drawn(view, "rt-leaf", "rt-path")
    )


def size_rows(summary: str) -> list[tuple[int, int, int, int]]:
    """Returns the rows of the table of sizes, built in advance first: the inner nodes, the pointers, the bytes of
    the pointers and the leaves."""
    return [
        (int(inner_nodes), int(pointers), int(pointer_bytes), int(leaves))
        for inner_nodes, pointers, pointer_bytes, leaves in re.findall(
            r'<tr><td class="rt-text">[^<]*</td><td>(\d+)</td><td>(\d+)</td><td>(\d+)</td><td>(\d+)</td></tr>',
            summary,
        )
    ]


def shown(playground: RadixTriePlayground) -> tuple[str, str, int, int, int]:
    """Returns what the playground shows: the path, the sizes, the key looked up, the number of stored keys and the
    bits per level of the trie."""
    return (
        playground.view.value,
        playground.summary.value,
        playground.key,
        playground.trie.size(),
        playground.shape.bits_per_level,
    )


def tree(
    bits_per_level: int, keys: list[int], key: int, revealed: int | None = None
) -> str:
    """Returns the picture of the trie of the given keys and shape with the way of a key, revealed up to the given
    number of levels; without a number, all levels are revealed."""
    shape: TrieShape = TrieShape(bits_per_level)
    trie: RadixTrie[int, int] = build_trie(shape, keys)
    return tree_svg(
        shape,
        occupancy_by_level(trie, shape),
        lookup_path(trie, shape, key),
        shape.levels if revealed is None else revealed,
    )


class ParseKeyTest(unittest.TestCase):
    """One key read from text."""

    def test_decimal_numbers_and_bits(self) -> None:
        """A key is read as a decimal number, leading zeros and spaces around it allowed, or as bits after the prefix
        ``0b`` in either case: "180" and " 0b10110100 " are 180, "0B11" is 3, and "010" is 10.

        Would fail if a leading zero made the number octal or invalid, if the prefix had to be lowercase, or if the
        spaces around a key were not ignored.
        """
        expected: dict[str, int] = {
            "180": 180,
            " 0b10110100 ": 180,
            "0B11": 3,
            "010": 10,
            "0": 0,
            "255": 255,
            "0b11111111": 255,
        }
        for text, key in expected.items():
            with self.subTest(text=text):
                self.assertEqual(key, parse_key(text))

    def test_text_that_is_no_number_is_rejected(self) -> None:
        """A letter, an empty text, a number with a decimal point and bits with the digit 2 raise a ValueError whose
        message names the text in quotes.

        Would fail if such a text were read as a key, or if the message did not say which text is wrong.
        """
        for text in ("x", "", "1.5", "0b12"):
            with self.subTest(text=text):
                with self.assertRaises(ValueError) as raised:
                    parse_key(text)
                self.assertIn(f"'{text}' is not a key", str(raised.exception))

    def test_only_plain_decimal_numbers_and_bits_are_keys(self) -> None:
        """A space, a sign or a second prefix after ``0b``, a prefix without bits, an underscore between digits, a
        digit of another script (the Arabic-Indic digit three) and a plus sign each raise a ValueError whose message
        says that the text is not a key and names it in quotes.

        Would fail if every text that Python's ``int`` reads as a number were a key, e.g. "0b 10" as 2, "1_0" as 10
        or "+5" as 5.
        """
        for text in ("0b 10", "0b+10", "0b0b10", "0b-1", "0b", "1_0", "\u0663", "+5"):
            with self.subTest(text=text):
                with self.assertRaises(ValueError) as raised:
                    parse_key(text)
                self.assertEqual(
                    f"'{text}' is not a key: write a decimal number or bits as 0b...",
                    str(raised.exception),
                )

    def test_number_outside_of_the_range_is_rejected(self) -> None:
        """256 and -1 raise a ValueError that names the number and the range 0 to 255, also when 256 is written in
        bits.

        Would fail if the upper bound were off by one, or if a negative number were accepted.
        """
        for text in ("256", "-1", "0b100000000"):
            with self.subTest(text=text):
                with self.assertRaises(ValueError) as raised:
                    parse_key(text)
                self.assertEqual(
                    f"key {text} is not in the range 0 to 255", str(raised.exception)
                )


class ParseKeysTest(unittest.TestCase):
    """A list of keys read from text."""

    def test_commas_and_spaces_separate_keys(self) -> None:
        """Keys are separated by commas, spaces or both, and keep the order of the text: "5, 23,0b101010  7" gives
        5, 23, 42, 7.

        Would fail if a comma without a space or several spaces in a row did not separate two keys, or if the keys
        were sorted.
        """
        self.assertEqual((5, 23, 42, 7), parse_keys("5, 23,0b101010  7"))
        self.assertEqual((180,), parse_keys("180"))

    def test_text_without_keys_is_an_empty_list(self) -> None:
        """An empty text and a text of only spaces and commas give no keys.

        Would fail if the empty parts between the separators were read as keys and rejected.
        """
        self.assertEqual((), parse_keys(""))
        self.assertEqual((), parse_keys("  ,  "))

    def test_duplicates_are_kept(self) -> None:
        """A key written twice is returned twice; only the trie stores it once.

        Would fail if the parser removed duplicates, which is the task of the model.
        """
        self.assertEqual((5, 5), parse_keys("5 5"))

    def test_invalid_part_is_named(self) -> None:
        """A list with one part that is no key raises a ValueError that names this part, not the valid ones.

        Would fail if the invalid part were skipped, or if the message named the whole text.
        """
        with self.assertRaises(ValueError) as raised:
            parse_keys("5, x")
        self.assertIn("'x' is not a key", str(raised.exception))
        self.assertNotIn("5", str(raised.exception))


class LevelColourTest(unittest.TestCase):
    """The colour of a level."""

    def test_colour_with_its_opacity(self) -> None:
        """The colour of level 0 with the opacity 0.35 is ``rgba(33,150,243,0.35)``, and that of level 3 with the
        opacity 0.9 is ``rgba(156,39,176,0.9)``.

        Would fail if the opacity were left out or put first, or if the levels were counted from 1.
        """
        self.assertEqual("rgba(33,150,243,0.35)", level_colour(0, 0.35))
        self.assertEqual("rgba(156,39,176,0.9)", level_colour(3, 0.9))

    def test_every_level_has_its_own_colour(self) -> None:
        """The eight levels of the deepest trie have eight distinct colours.

        Would fail if there were fewer colours than levels, or if two levels shared a colour.
        """
        colours: list[str] = [
            level_colour(level, PICTURE_ALPHA) for level in range(KEY_BITS)
        ]
        self.assertEqual(KEY_BITS, len(LEVEL_RGB))
        self.assertEqual(KEY_BITS, len(set(colours)))


class KeyBitsHtmlTest(unittest.TestCase):
    """The key as a string of coloured sections of bits."""

    def sections(self, shape: TrieShape, key: int) -> list[tuple[str, str]]:
        """Returns the sections the line of the key shows, from left to right: the colour and the bits of each."""
        return re.findall(
            r'<span class="rt-bits" style="background:([^"]*)">([01]+)</span>',
            key_bits_html(shape, key),
        )

    def test_sections_of_180_in_the_colours_of_their_levels(self) -> None:
        """With 2 bits per level the key 180 is shown as "key 180" and the sections 10, 11, 01, 00 in this order, each
        in the colour of its level.

        Would fail if the sections came in another order, or if a section had the colour of another level.
        """
        self.assertIn("key 180 = ", key_bits_html(TrieShape(2), 180))
        self.assertEqual(
            [
                (level_colour(0, BITS_ALPHA), "10"),
                (level_colour(1, BITS_ALPHA), "11"),
                (level_colour(2, BITS_ALPHA), "01"),
                (level_colour(3, BITS_ALPHA), "00"),
            ],
            self.sections(TrieShape(2), 180),
        )

    def test_sections_of_the_deepest_trie(self) -> None:
        """With 1 bit per level the key 180 has eight sections of one bit, each in the colour of its level.

        Would fail if the line of the key ran out of colours for the deepest trie.
        """
        self.assertEqual(
            [
                (level_colour(level, BITS_ALPHA), bit)
                for level, bit in enumerate("10110100")
            ],
            self.sections(TrieShape(1), 180),
        )


class NodeSpanTest(unittest.TestCase):
    """Where a node lies in its row of the picture."""

    def test_nodes_of_a_level_lie_side_by_side(self) -> None:
        """In every shape and on every level, the leaves included, the nodes lie from left to right in the order of
        their positions, inside the width of the picture, each with a width above 0 and without overlapping its
        neighbour.

        Would fail if the nodes of a deep level became wider than their share of the row, ran out of the picture, or
        if the gap between neighbours swallowed a narrow node.
        """
        for bits_per_level in BITS_PER_LEVEL:
            shape: TrieShape = TrieShape(bits_per_level)
            for level in range(shape.levels + 1):
                with self.subTest(bits_per_level=bits_per_level, level=level):
                    spans: list[tuple[float, float]] = [
                        node_span(shape, level, position)
                        for position in range(shape.fan_out**level)
                    ]

                    # the row starts and ends inside the picture:
                    self.assertGreaterEqual(spans[0][0], MARGIN)
                    self.assertLessEqual(sum(spans[-1]), MARGIN + TREE_WIDTH)

                    # each node has a width and ends before its right neighbour starts:
                    self.assertTrue(all(width > 0 for _, width in spans))
                    for (left, width), (next_left, _) in zip(spans, spans[1:]):
                        self.assertLessEqual(left + width, next_left)

    def test_root_spans_the_row(self) -> None:
        """The root starts at the left margin plus half a gap of 6 units and is as wide as the row less this gap.

        Would fail if the root were as narrow as a node of a lower level.
        """
        self.assertEqual(
            (MARGIN + 3.0, TREE_WIDTH - 6.0), node_span(TrieShape(2), 0, 0)
        )

    def test_leaves_share_the_row_evenly(self) -> None:
        """The 256 leaves get 4 units of the row each, of which 3 are the leaf and 1 is the gap: the leaf of key 180
        starts 720.5 units right of the margin, in every shape.

        Would fail if the place of a leaf depended on the shape of the trie above it.
        """
        for bits_per_level in BITS_PER_LEVEL:
            with self.subTest(bits_per_level=bits_per_level):
                shape: TrieShape = TrieShape(bits_per_level)
                self.assertEqual(
                    (MARGIN + 720.5, 3.0), node_span(shape, shape.levels, 180)
                )

    def test_child_lies_below_its_slot(self) -> None:
        """With 2 bits per level, the node at position 11 of level 2, the child 3 of the node at position 2 of
        level 1, has its centre below slot 3 of its parent, i.e. in the last quarter of the parent's width.

        Would fail if the nodes of a level were not placed in the order of the slots of the level above.
        """
        shape: TrieShape = TrieShape(2)
        # the parent, and the slot 3 of its four slots:
        parent_left, parent_width = node_span(shape, 1, 2)
        slot_width: float = parent_width / shape.fan_out
        slot_left: float = parent_left + 3 * slot_width

        # the centre of the child at position 2 · 4 + 3:
        child_left, child_width = node_span(shape, 2, 11)
        centre: float = child_left + child_width / 2
        self.assertEqual((523.0, 250.0), (parent_left, parent_width))
        self.assertEqual(744.0, centre)
        self.assertLessEqual(slot_left, centre)
        self.assertLessEqual(centre, slot_left + slot_width)


class SlotLabelFontTest(unittest.TestCase):
    """The font size in which the label of a slot fits into the slot."""

    def test_largest_font_that_fits(self) -> None:
        """A label of n bits needs n character widths plus 1 unit: with 2 bits per level a slot 14.5 wide gets the
        font 10 (2 × 6.2 + 1 = 13.4), one 12.0 wide the font 8 (2 × 5.0 + 1 = 11), and one 10.9 wide none; with 1
        bit the limits are 7.2 and 6.0, with 4 bits 25.8 and 21.0.

        Would fail if the width needed did not grow with the bits per level, if the smaller font were tried first,
        or if a slot exactly as wide as its label got no label.
        """
        # per bits per level: slot widths and the font each gets, down to a slot just too narrow for any font:
        expected: dict[int, list[tuple[float, int | None]]] = {
            1: [(7.2, 10), (6.0, 8), (5.9, None)],
            2: [(14.5, 10), (12.0, 8), (10.9, None)],
            4: [(25.8, 10), (21.0, 8), (20.9, None)],
        }
        for bits_per_level, cases in expected.items():
            for slot_width, font in cases:
                with self.subTest(bits_per_level=bits_per_level, slot_width=slot_width):
                    self.assertEqual(
                        font, slot_label_font(TrieShape(bits_per_level), slot_width)
                    )


class LevelTopTest(unittest.TestCase):
    """The upper edge of the row of nodes of a level, and the height of the picture that follows from it."""

    def test_upper_edges_of_the_rows(self) -> None:
        """A level is 64 units high, and its row of nodes starts below the margin of 8 units and its caption of 18
        units: the row of level 0 starts at 26, that of level 1 at 90 and that of level 4 at 282.

        Would fail if the caption or the margin were left out, or if the levels were counted from 1.
        """
        self.assertEqual((8, 64, 18), (MARGIN, LEVEL_HEIGHT, CAPTION_HEIGHT))
        self.assertEqual(26, level_top(0))
        self.assertEqual(90, level_top(1))
        self.assertEqual(282, level_top(4))

    def test_rows_do_not_overlap(self) -> None:
        """The nodes of every level end above the caption of the level below, and the caption of level 0 starts at
        the margin, down to the row of the leaves of the deepest trie.

        Would fail if a level were lower than its caption and its row of nodes together, so that the nodes of one
        level ran into the caption or the nodes of the next.
        """
        self.assertEqual(MARGIN, level_top(0) - CAPTION_HEIGHT)
        for level in range(KEY_BITS):
            with self.subTest(level=level):
                self.assertLess(
                    level_top(level) + NODE_HEIGHT,
                    level_top(level + 1) - CAPTION_HEIGHT,
                )

    def test_picture_holds_all_its_rows(self) -> None:
        """In every shape the picture is as wide as the row of nodes with a margin on both sides, 1040 units, and as
        high as the row of the leaves needs with the line of the smallest and the largest key below it: 564, 308,
        180 and 116 units at 1, 2, 4 and 8 bits per level; every rectangle and every text of the picture lies
        inside.

        Would fail if the height of the picture did not follow the number of levels, so that a deep trie were cut
        off at the bottom, or if a node lay outside of the picture.
        """
        heights: dict[int, int] = {1: 564, 2: 308, 4: 180, 8: 116}
        for bits_per_level, height in heights.items():
            with self.subTest(bits_per_level=bits_per_level):
                shape: TrieShape = TrieShape(bits_per_level)
                svg: ET.Element = picture(
                    tree(bits_per_level, list(parse_keys(DEFAULT_KEYS)), 180)
                )

                # the size of the picture: the rows of the levels, the leaves and the line below them:
                self.assertEqual(
                    height, level_top(shape.levels) + LEAF_HEIGHT + FOOTER_HEIGHT
                )
                self.assertEqual(
                    f"0 0 {TREE_WIDTH + 2 * MARGIN} {height}", svg.get("viewBox")
                )
                self.assertEqual(1040, TREE_WIDTH + 2 * MARGIN)

                # every rectangle lies inside: the nodes, the leaves, the coloured slots and the squares of the
                # captions:
                rectangles: list[ET.Element] = list(svg.iter(f"{SVG}rect"))
                self.assertGreater(len(rectangles), 2**KEY_BITS)
                for rectangle in rectangles:
                    left: float = float(rectangle.get("x", ""))
                    top: float = float(rectangle.get("y", ""))
                    self.assertGreaterEqual(left, 0)
                    self.assertGreaterEqual(top, 0)
                    self.assertLessEqual(
                        left + float(rectangle.get("width", "")),
                        TREE_WIDTH + 2 * MARGIN,
                    )
                    self.assertLessEqual(
                        top + float(rectangle.get("height", "")), height
                    )

                # every text starts inside as well: the captions, the labels and the two keys at the bottom:
                for text in svg.iter(f"{SVG}text"):
                    self.assertTrue(
                        0 <= float(text.get("x", "")) <= TREE_WIDTH + 2 * MARGIN
                    )
                    self.assertTrue(0 < float(text.get("y", "")) <= height)


class TreeSvgTest(unittest.TestCase):
    """The picture of the whole trie with the way of a key."""

    def test_all_nodes_and_leaves_are_drawn(self) -> None:
        """The picture shows every inner node and every leaf of the trie: 255, 85, 17 or 1 inner nodes at 1, 2, 4 or
        8 bits per level, and always 256 leaves, one row per level and one for the leaves.

        Would fail if the picture showed only the nodes on the way of the key, or left out a level.
        """
        expected: dict[int, int] = {1: 255, 2: 85, 4: 17, 8: 1}
        for bits_per_level, inner_nodes in expected.items():
            with self.subTest(bits_per_level=bits_per_level):
                shape: TrieShape = TrieShape(bits_per_level)
                svg: str = tree(bits_per_level, [5, 180], 180)
                self.assertEqual(inner_nodes, len(drawn(svg, "rt-node")))
                self.assertEqual(256, len(drawn(svg, "rt-leaf")))

                # the rows of the nodes: one upper edge per level, in the order of the levels:
                tops: list[str] = sorted(
                    {node.get("y", "") for node in drawn(svg, "rt-node")}, key=int
                )
                self.assertEqual(
                    [str(level_top(level)) for level in range(shape.levels)], tops
                )
                self.assertEqual(
                    {str(level_top(shape.levels))},
                    {leaf.get("y", "") for leaf in drawn(svg, "rt-leaf")},
                )

    def test_occupied_nodes_and_leaves_are_grey(self) -> None:
        """For the keys 5 and 180 at 2 bits per level, 7 inner nodes (the root and three more for each key) and the
        2 leaves at the positions of the keys 5 and 180 have the class rt-occupied; in the empty trie none has it.

        Would fail if every node on the way of the key were grey, or if a grey leaf were at another place than its
        key.
        """
        shape: TrieShape = TrieShape(2)
        svg: str = tree(2, [5, 180], 7)
        # seven grey inner nodes:
        self.assertEqual(7, len(drawn(svg, "rt-node", "rt-occupied")))

        # two grey leaves, at the places of the keys 5 and 180:
        self.assertEqual(
            [f"{node_span(shape, 4, key)[0]:.1f}" for key in (5, 180)],
            [leaf.get("x") for leaf in drawn(svg, "rt-leaf", "rt-occupied")],
        )

        # no grey node without a stored key:
        self.assertEqual([], drawn(tree(2, [], 7), "rt-occupied"))

    def test_no_level_revealed(self) -> None:
        """With 0 levels revealed no node and no leaf is framed, no slot and no line is coloured, and the captions
        name only the levels: "level 0" to "level 3" and "leaves".

        Would fail if the way of the key were shown before the slider reveals it.
        """
        svg: str = tree(2, [5, 180], 180, revealed=0)
        self.assertEqual([], drawn(svg, "rt-path"))
        self.assertEqual([], drawn(svg, "rt-slot"))
        self.assertEqual([], drawn(svg, "rt-way"))
        self.assertEqual(
            ["level 0", "level 1", "level 2", "level 3", "leaves", "0", "255"],
            captions(svg),
        )

    def test_some_levels_revealed(self) -> None:
        """With 2 of 4 levels revealed for the key 180, the root and the node at position 2 of level 1 are framed,
        two slots and two lines are coloured, the leaf is not framed, and only the captions of levels 0 and 1 say
        which child the section selects.

        Would fail if the picture showed one level more or less than revealed, or framed the leaf before the last
        level.
        """
        shape: TrieShape = TrieShape(2)
        svg: str = tree(2, [5, 180], 180, revealed=2)
        # the framed nodes: the root and the child 2 of the root:
        self.assertEqual(
            [
                (f"{node_span(shape, 0, 0)[0]:.1f}", str(level_top(0))),
                (f"{node_span(shape, 1, 2)[0]:.1f}", str(level_top(1))),
            ],
            [(node.get("x"), node.get("y")) for node in drawn(svg, "rt-path")],
        )
        self.assertEqual((2, 0), way_counts(svg))

        # one slot and one line per revealed level:
        self.assertEqual(2, len(drawn(svg, "rt-slot")))
        self.assertEqual(2, len(drawn(svg, "rt-way")))
        self.assertEqual(
            [
                "level 0: the section 10 selects child 2 of 4",
                "level 1: the section 11 selects child 3 of 4",
                "level 2",
                "level 3",
            ],
            captions(svg)[:4],
        )

    def test_all_levels_revealed(self) -> None:
        """With all levels revealed, one node per level is framed and the leaf at the position of the key, in every
        shape: for the key 180 the framed leaf is the leaf of 180.

        Would fail if the framed leaf were another one than that of the key, or if the way missed a level.
        """
        for bits_per_level in BITS_PER_LEVEL:
            with self.subTest(bits_per_level=bits_per_level):
                shape: TrieShape = TrieShape(bits_per_level)
                svg: str = tree(bits_per_level, [5, 180], 180)
                self.assertEqual((shape.levels, 1), way_counts(svg))

                # one framed node in each row:
                self.assertEqual(
                    [str(level_top(level)) for level in range(shape.levels)],
                    [node.get("y") for node in drawn(svg, "rt-node", "rt-path")],
                )

                # the framed leaf lies where the leaf of 180 lies, and is grey as it holds the key:
                leaf: ET.Element = drawn(svg, "rt-leaf", "rt-path")[0]
                self.assertEqual(
                    f"{node_span(shape, shape.levels, 180)[0]:.1f}", leaf.get("x")
                )
                self.assertIn("rt-occupied", leaf.get("class", ""))

    def test_slots_and_lines_have_the_colours_of_their_levels(self) -> None:
        """For the key 180 at 2 bits per level the slot and the line of level i have the colour of level i, and the
        slot is the one the section selects: slot 2 of the root, then slots 3, 1 and 0 of the framed nodes.

        Would fail if all levels had the colour of level 0, or if the coloured slot were not that of the child the
        lookup follows.
        """
        shape: TrieShape = TrieShape(2)
        svg: str = tree(2, [5, 180], 180)
        slots: list[ET.Element] = drawn(svg, "rt-slot")
        nodes: list[ET.Element] = drawn(svg, "rt-node", "rt-path")

        # the colours, level by level:
        colours: list[str] = [
            level_colour(level, PICTURE_ALPHA) for level in range(shape.levels)
        ]
        self.assertEqual(colours, [slot.get("fill") for slot in slots])
        self.assertEqual(colours, [line.get("stroke") for line in drawn(svg, "rt-way")])

        # the place of each slot in its framed node, as a number of slots from the left edge of the node:
        selected: list[int] = [
            round(
                (float(slot.get("x", "")) - float(node.get("x", "")))
                / float(slot.get("width", ""))
            )
            for slot, node in zip(slots, nodes)
        ]
        self.assertEqual([2, 3, 1, 0], selected)
        self.assertEqual(
            [node.get("y") for node in nodes], [slot.get("y") for slot in slots]
        )

    def test_coloured_lines_lead_from_the_selected_slot_to_the_child(self) -> None:
        """For the key 180 with the default keys at 2 bits per level, the coloured line of each level starts at the
        middle of the lower edge of the selected slot and ends at the middle of the upper edge of the child the
        lookup follows: from the slots 2, 3, 1 and 0 of the nodes at the positions 0, 2, 11 and 45 of their levels
        down to the leaf of 180; the first line ends at x = 648, y = 90.

        Would fail if a line started at another slot than the coloured one, ended at a child off the way, or hung
        at the upper edge of its node.
        """
        shape: TrieShape = TrieShape(2)
        svg: str = tree(2, list(parse_keys(DEFAULT_KEYS)), 180)
        # the nodes on the way from the root down to the leaf, and the slot the key selects in each inner node:
        positions: list[int] = [0, 2, 11, 45, 180]
        selected: list[int] = [2, 3, 1, 0]

        # one coloured line per level, each a single straight line:
        ways: list[list[tuple[float, float, float, float]]] = [
            segments(way) for way in drawn(svg, "rt-way")
        ]
        self.assertEqual([1] * shape.levels, [len(way) for way in ways])
        for level, child in enumerate(selected):
            with self.subTest(level=level):
                start_x, start_y, end_x, end_y = ways[level][0]

                # the start: the centre of the selected slot, at the lower edge of the node; the picture rounds
                # to 0.1:
                left, width = node_span(shape, level, positions[level])
                self.assertAlmostEqual(
                    left + (child + 0.5) * width / shape.fan_out, start_x, delta=0.06
                )
                self.assertEqual(level_top(level) + NODE_HEIGHT, start_y)

                # the end: the centre of the child on the way, at its upper edge:
                child_left, child_width = node_span(
                    shape, level + 1, positions[level + 1]
                )
                self.assertAlmostEqual(child_left + child_width / 2, end_x, delta=0.06)
                self.assertEqual(level_top(level + 1), end_y)

        # the line of level 0 ends at the centre of the child 2 of the root, the line of level 3 above the leaf
        # of 180:
        self.assertEqual((648.0, 90.0), ways[0][0][2:])
        self.assertEqual((MARGIN + 722.0, 282.0), ways[3][0][2:])

    def test_grey_lines_lead_from_every_slot_to_its_child(self) -> None:
        """At 2 bits per level every level has one thin line per slot of each of its nodes: 4, 16, 64 and 256 lines
        on the levels 0 to 3; the 4 lines of the root start at its lower edge and end at the upper edges of its
        children, at their centres 136, 392, 648 and 904.

        Would fail if lines were drawn only for occupied nodes or for the way of the key, or if a line ended beside
        its child.
        """
        shape: TrieShape = TrieShape(2)
        svg: str = tree(2, list(parse_keys(DEFAULT_KEYS)), 180)
        # the thin lines of each level are one path, the only paths with this opacity, from the root down:
        lines: list[list[tuple[float, float, float, float]]] = [
            segments(path)
            for path in picture(svg).iter(f"{SVG}path")
            if path.get("stroke-opacity") == "0.3"
        ]
        self.assertEqual([4, 16, 64, 256], [len(level) for level in lines])

        # the lines of the root: from its lower edge to the upper edge of each child, at the centre of the child:
        self.assertEqual(shape.fan_out, len(lines[0]))
        for child, (_, start_y, end_x, end_y) in enumerate(lines[0]):
            child_left, child_width = node_span(shape, 1, child)
            self.assertEqual(level_top(0) + NODE_HEIGHT, start_y)
            self.assertAlmostEqual(child_left + child_width / 2, end_x, delta=0.06)
            self.assertEqual(level_top(1), end_y)
        self.assertEqual(
            [136.0, 392.0, 648.0, 904.0], [end_x for _, _, end_x, _ in lines[0]]
        )

    def test_way_of_a_key_that_is_not_stored(self) -> None:
        """For the lookup of 7 in the trie of the default keys at 2 bits per level, all four framed nodes are grey,
        as the key 5 lies below them, and the framed leaf, that of 7, is not.

        Would fail if the way ended at the last grey node, or if the leaf of a key that is not stored were grey.
        """
        shape: TrieShape = TrieShape(2)
        svg: str = tree(2, list(parse_keys(DEFAULT_KEYS)), 7)
        # four framed nodes, all grey:
        self.assertEqual((4, 1), way_counts(svg))
        self.assertEqual(4, len(drawn(svg, "rt-node", "rt-path", "rt-occupied")))

        # the framed leaf is that of 7 and holds no key:
        leaf: ET.Element = drawn(svg, "rt-leaf", "rt-path")[0]
        self.assertEqual(f"{node_span(shape, 4, 7)[0]:.1f}", leaf.get("x"))
        self.assertEqual("rt-leaf rt-path", leaf.get("class"))
        self.assertEqual("none", leaf.get("fill"))

    def test_slots_that_are_wide_enough_have_labels(self) -> None:
        """For the default keys every slot of the upper levels has a label and no slot of the narrow levels below:
        with 2 bits per level 4 + 16 + 64 = 84 labels on levels 0 to 2, with 1 bit 2 + 4 + ... + 128 = 254 on levels
        0 to 6, with 4 bits 16 on level 0, and with 8 bits none.

        Would fail if the width of a node instead of that of a slot decided on the label, or if a level drew labels
        for some of its nodes only.
        """
        # the number of labels on each level, from the root down:
        expected: dict[int, list[int]] = {
            1: [2, 4, 8, 16, 32, 64, 128, 0],
            2: [4, 16, 64, 0],
            4: [16, 0],
            8: [0],
        }
        totals: dict[int, int] = {1: 254, 2: 84, 4: 16, 8: 0}
        for bits_per_level, per_level in expected.items():
            with self.subTest(bits_per_level=bits_per_level):
                svg: str = tree(bits_per_level, list(parse_keys(DEFAULT_KEYS)), 180)
                self.assertEqual(
                    per_level,
                    [len(labels(svg, level)) for level in range(len(per_level))],
                )
                self.assertEqual(totals[bits_per_level], len(labels(svg)))

    def test_labels_of_the_root_are_the_bits_of_its_slots(self) -> None:
        """With 2 bits per level the four slots of the root are labelled 00, 01, 10, 11 from left to right, each
        label at the centre of its slot.

        Would fail if a label showed the number of the child instead of its bits, lost its leading zero, or stood at
        the left edge of its slot.
        """
        shape: TrieShape = TrieShape(2)
        svg: str = tree(2, list(parse_keys(DEFAULT_KEYS)), 180)
        # the labels of the root, from left to right:
        root: list[ET.Element] = sorted(
            labels(svg, 0), key=lambda label: float(label.get("x", ""))
        )
        self.assertEqual(["00", "01", "10", "11"], [label.text for label in root])

        # the centre of slot i lies i + 0.5 slots right of the left edge of the root; the picture rounds to 0.1:
        left, width = node_span(shape, 0, 0)
        slot_width: float = width / shape.fan_out
        for i, label in enumerate(root):
            self.assertAlmostEqual(
                left + (i + 0.5) * slot_width, float(label.get("x", "")), delta=0.06
            )

    def test_labels_do_not_depend_on_the_levels_revealed(self) -> None:
        """With 2 bits per level the picture has the same 84 labels, at the same places and in the same fonts,
        whether 0, some or all 4 levels of the way are revealed.

        Would fail if only the revealed levels, or only the nodes on the way of the key, had labels.
        """
        shape: TrieShape = TrieShape(2)
        # the labels of each picture as place, font and bits:
        seen: list[list[tuple[str | None, str | None, str | None, str | None]]] = [
            [
                (label.get("x"), label.get("y"), label.get("font-size"), label.text)
                for label in labels(
                    tree(2, list(parse_keys(DEFAULT_KEYS)), 180, revealed=revealed)
                )
            ]
            for revealed in range(shape.levels + 1)
        ]
        self.assertEqual(84, len(seen[0]))
        for revealed in range(1, shape.levels + 1):
            with self.subTest(revealed=revealed):
                self.assertEqual(seen[0], seen[revealed])

    def test_label_of_the_selected_slot_lies_above_its_colour(self) -> None:
        """For the key 180 at 2 bits per level the selected slots of levels 0, 1 and 2 keep their labels 10, 11 and
        01, and each of these labels comes after the coloured slot of its level in the picture, so it is drawn on
        top of the colour.

        Would fail if the coloured slot were drawn after the labels of its level and so hid the bits of the slot the
        key selects.
        """
        shape: TrieShape = TrieShape(2)
        svg: str = tree(2, list(parse_keys(DEFAULT_KEYS)), 180)
        elements: list[ET.Element] = list(picture(svg).iter())
        slots: list[ET.Element] = [
            element for element in elements if element.get("class") == "rt-slot"
        ]
        self.assertEqual(shape.levels, len(slots))

        # the nodes on the way of 180 lie at the positions 0, 2 and 11, and the key selects their slots 2, 3 and 1:
        for level, (position, child, bits) in enumerate(
            [(0, 2, "10"), (2, 3, "11"), (11, 1, "01")]
        ):
            with self.subTest(level=level):
                # the label in the row of this level at the centre of the selected slot:
                left, width = node_span(shape, level, position)
                centre: float = left + (child + 0.5) * width / shape.fan_out
                found: list[ET.Element] = [
                    element
                    for element in elements
                    if element.get("class") == "rt-label"
                    and level_top(level)
                    <= float(element.get("y", ""))
                    <= level_top(level) + NODE_HEIGHT
                    and abs(float(element.get("x", "")) - centre) <= 0.06
                ]
                self.assertEqual([bits], [label.text for label in found])

                # it comes after the coloured slot of its level:
                self.assertGreater(
                    elements.index(found[0]), elements.index(slots[level])
                )

    def test_labels_are_centred_text_in_one_of_the_fonts(self) -> None:
        """In every shape each label is anchored at its middle, has one of the font sizes on offer, and consists of
        as many bits as a level uses; with 1 bit per level the wide slots of levels 0 to 5 use the font 10 and the
        narrow ones of level 6 the font 8.

        Would fail if a label were anchored at its start and so ran out of its slot to the right, or if narrow slots
        kept the large font.
        """
        sizes: set[str] = {str(size) for size, _ in LABEL_FONTS}
        for bits_per_level in BITS_PER_LEVEL:
            with self.subTest(bits_per_level=bits_per_level):
                svg: str = tree(bits_per_level, list(parse_keys(DEFAULT_KEYS)), 180)
                for label in labels(svg):
                    self.assertEqual("middle", label.get("text-anchor"))
                    self.assertIn(label.get("font-size"), sizes)
                    self.assertRegex(label.text or "", f"^[01]{{{bits_per_level}}}$")

        # the fonts of the levels with 1 bit per level, whose slots are 13 wide on level 5 and 6 wide on level 6:
        svg = tree(1, list(parse_keys(DEFAULT_KEYS)), 180)
        self.assertEqual(
            [{"10"}] * 6 + [{"8"}],
            [
                {label.get("font-size") for label in labels(svg, level)}
                for level in range(7)
            ],
        )


class PathHtmlTest(unittest.TestCase):
    """The view of a lookup: the key in bits, the picture, and the line on the leaf."""

    def setUp(self) -> None:
        """Builds the trie of the keys 5 and 180 with 2 bits per level and looks up 180 in it."""
        self.shape: TrieShape = TrieShape(2)
        self.trie: RadixTrie[int, int] = build_trie(self.shape, [5, 180])
        self.occupancy: list[tuple[bool, ...]] = occupancy_by_level(
            self.trie, self.shape
        )
        self.lookup: Lookup = lookup_path(self.trie, self.shape, 180)

    def test_some_levels_revealed(self) -> None:
        """With 0 or 2 of 4 levels revealed the view is the line of the bits of the key and then the picture with as
        many levels revealed, and no line on the leaf.

        Would fail if the key came below the picture, if the picture ignored the number of revealed levels, or if the
        view said what the leaf holds before the last level.
        """
        for revealed in (0, 2):
            with self.subTest(revealed=revealed):
                self.assertEqual(
                    key_bits_html(self.shape, 180)
                    + tree_svg(self.shape, self.occupancy, self.lookup, revealed),
                    path_html(self.shape, 180, self.occupancy, self.lookup, revealed),
                )

    def test_all_levels_revealed_for_a_stored_key(self) -> None:
        """With all 4 levels revealed the view starts with the bits of the key, holds one picture with the whole way
        and ends with the line on the leaf of 180, which holds the key: found.

        Would fail if the line on the leaf were missing, or if a stored key were shown as not found.
        """
        path: str = path_html(self.shape, 180, self.occupancy, self.lookup, 4)
        self.assertTrue(path.startswith(key_bits_html(self.shape, 180) + "<svg "))
        self.assertEqual(1, path.count("<svg "))
        self.assertEqual((4, 1), way_counts(path))
        self.assertTrue(
            path.endswith(
                "</svg><div>leaf of the key 180: it holds 180: <b>found</b></div>"
            )
        )

    def test_all_levels_revealed_for_a_key_that_is_not_stored(self) -> None:
        """With all 4 levels revealed the view of the key 7, which is not stored, shows the whole way and ends with
        an empty leaf: not found.

        Would fail if the way ended above the leaf for a key that is not stored, or if the view showed it as found.
        """
        path: str = path_html(
            self.shape, 7, self.occupancy, lookup_path(self.trie, self.shape, 7), 4
        )
        self.assertEqual((4, 1), way_counts(path))
        self.assertTrue(
            path.endswith(
                "</svg><div>leaf of the key 7: it is empty: <b>not found</b></div>"
            )
        )
        self.assertNotIn("<b>found</b>", path)


class StatisticsHtmlTest(unittest.TestCase):
    """The sizes of the trie as a table."""

    def test_sizes_of_two_keys(self) -> None:
        """For the keys 5 and 180 at 2 bits per level the row built in advance holds 85 inner nodes (1 + 4 + 16 + 64),
        340 pointers, 2720 bytes and 256 leaves, and the row on demand 7 inner nodes (the root and three more for
        each key), 28 pointers, 224 bytes and 2 leaves; the line above names 4 levels and 4 pointers per inner node.

        Would fail if the two rows or two of their columns were swapped, or if the line above showed the levels in
        place of the fan-out (the number of children of an inner node).
        """
        shape: TrieShape = TrieShape(2)
        sizes: str = statistics_html(
            shape, statistics(build_trie(shape, [5, 180]), shape)
        )

        # the row built in advance, then the row on demand:
        self.assertEqual([(85, 340, 2720, 256), (7, 28, 224, 2)], size_rows(sizes))
        self.assertLess(sizes.index("built in advance"), sizes.index("on demand"))

        # the columns in the order of the numbers, and the line on the shape:
        self.assertIn(
            "<th>inner nodes</th><th>pointers</th><th>bytes of the pointers</th><th>leaves</th>",
            sizes,
        )
        self.assertIn(
            "<div>2 bit(s) per level: 4 level(s), 4 pointers per inner node, 8 bytes per pointer</div>",
            sizes,
        )

    def test_line_on_the_shape_of_the_wide_node(self) -> None:
        """At 8 bits per level the line above the table names 1 level and 256 pointers per inner node.

        Would fail if the line kept the numbers of another shape.
        """
        shape: TrieShape = TrieShape(8)
        sizes: str = statistics_html(shape, statistics(build_trie(shape, [180]), shape))
        self.assertIn(
            "8 bit(s) per level: 1 level(s), 256 pointers per inner node", sizes
        )
        self.assertEqual([(1, 256, 2048, 256), (1, 256, 2048, 1)], size_rows(sizes))


class RadixTriePlaygroundTest(unittest.TestCase):
    """The playground's widgets, driven through the values of their controls."""

    def test_starts_with_the_default_keys_and_all_levels(self) -> None:
        """The playground starts with 2 bits per level, the six default keys and the lookup of 180: the slider goes
        up to 4 and reveals all 4 levels, the picture frames four nodes and the leaf, the view ends with "found",
        and there is no error.

        Would fail if the playground started with an empty view, with the slider at 0, or with another shape than its
        buttons show.
        """
        playground = RadixTriePlayground()
        # the controls show the defaults:
        self.assertEqual(2, DEFAULT_BITS_PER_LEVEL)
        self.assertEqual(DEFAULT_BITS_PER_LEVEL, playground.bits.value)
        self.assertEqual(DEFAULT_KEYS, playground.keys.value)
        self.assertEqual(DEFAULT_LOOKUP, playground.lookup_key.value)
        self.assertEqual(
            (0, 4, 4),
            (playground.levels.min, playground.levels.max, playground.levels.value),
        )

        # the trie, the key and its way, as the views show them:
        self.assertEqual("", playground.error.value)
        self.assertEqual(180, playground.key)
        self.assertEqual(6, playground.trie.size())
        self.assertEqual(
            occupancy_by_level(playground.trie, playground.shape), playground.occupancy
        )
        self.assertEqual((4, 1), way_counts(playground.view.value))
        self.assertEqual(
            14, len(drawn(playground.view.value, "rt-node", "rt-occupied"))
        )
        self.assertIn(
            "leaf of the key 180: it holds 180: <b>found</b>", playground.view.value
        )

        # the sizes in the one table of the playground:
        self.assertEqual(1, playground.summary.value.count("<table>"))
        self.assertEqual(0, playground.view.value.count("<table>"))
        self.assertEqual(
            [(85, 340, 2720, 256), (14, 56, 448, 6)],
            size_rows(playground.summary.value),
        )

        # the notebook's widget holds the controls and the views:
        for part in (
            playground.bits,
            playground.error,
            playground.levels,
            playground.view,
            playground.summary,
        ):
            self.assertIn(part, playground.widget.children)

    def test_bits_per_level_change_the_shape_and_reveal_all_levels(self) -> None:
        """Choosing 8, 1 and 4 bits per level sets the maximum of the slider to 1, 8 and 2 levels and reveals all of
        them each time; the six stored keys stay, and the picture shows the trie of the new shape.

        Would fail if the slider kept the maximum of the old shape, if a new shape started with hidden levels, if
        the picture kept the grey nodes of the old shape, or if a change of the shape emptied the trie.
        """
        playground = RadixTriePlayground()
        for bits_per_level, levels, inner_nodes in ((8, 1, 1), (1, 8, 255), (4, 2, 17)):
            with self.subTest(bits_per_level=bits_per_level):
                playground.bits.value = bits_per_level
                # the slider covers the levels of the new shape, all revealed:
                self.assertEqual(
                    (levels, levels),
                    (playground.levels.max, playground.levels.value),
                )
                self.assertEqual((levels, 1), way_counts(playground.view.value))
                self.assertIn("<b>found</b>", playground.view.value)

                # the trie has the new shape and the same keys, and the picture shows it:
                self.assertEqual(bits_per_level, playground.shape.bits_per_level)
                self.assertEqual(6, playground.trie.size())
                self.assertEqual(
                    inner_nodes, len(drawn(playground.view.value, "rt-node"))
                )
                self.assertEqual(
                    6, len(drawn(playground.view.value, "rt-leaf", "rt-occupied"))
                )
                self.assertIn(
                    f"{bits_per_level} bit(s) per level: {levels} level(s)",
                    playground.summary.value,
                )

    def test_slider_reveals_the_levels(self) -> None:
        """With 1 bit per level, moving the slider to 3 frames 3 of the 8 nodes of the way and no leaf, and moving it
        to 0 frames nothing; the view says what the leaf holds only at 8.

        Would fail if the view did not follow the slider.
        """
        playground = RadixTriePlayground()
        playground.bits.value = 1
        # three levels, without the leaf:
        playground.levels.value = 3
        self.assertEqual((3, 0), way_counts(playground.view.value))
        self.assertNotIn("leaf of the key", playground.view.value)

        # no level: the key in bits and the trie without a way:
        playground.levels.value = 0
        self.assertEqual((0, 0), way_counts(playground.view.value))
        self.assertIn(key_bits_html(TrieShape(1), 180), playground.view.value)

        # all levels: the way down to the leaf:
        playground.levels.value = 8
        self.assertEqual((8, 1), way_counts(playground.view.value))
        self.assertIn("leaf of the key 180", playground.view.value)

    def test_new_lookup_key_keeps_the_levels_shown(self) -> None:
        """With 3 of 8 levels shown, looking up 181 in place of 180 keeps the slider at 3 and shows the first 3 nodes
        of the way of 181.

        Would fail if a new lookup key revealed all levels again, or if the view kept the way of the old key.
        """
        playground = RadixTriePlayground()
        playground.bits.value = 1
        playground.levels.value = 3
        # the new key, at the same number of levels:
        playground.lookup_key.value = "181"
        self.assertEqual(181, playground.key)
        self.assertEqual((8, 3), (playground.levels.max, playground.levels.value))
        self.assertEqual((3, 0), way_counts(playground.view.value))
        self.assertIn("key 181 = ", playground.view.value)

    def test_new_stored_keys_keep_the_levels_shown(self) -> None:
        """With 2 of 4 levels shown, storing other keys keeps the slider at 2 and updates the picture and the sizes.

        Would fail if a change of the stored keys revealed all levels again, or left the grey nodes or the sizes of
        the old keys.
        """
        playground = RadixTriePlayground()
        playground.levels.value = 2
        # only the keys 5 and 180:
        playground.keys.value = "5, 180"
        self.assertEqual(2, playground.levels.value)
        self.assertEqual((2, 0), way_counts(playground.view.value))
        self.assertEqual(2, playground.trie.size())

        # seven grey nodes in the picture, as in the row on demand:
        self.assertEqual(7, len(drawn(playground.view.value, "rt-node", "rt-occupied")))
        self.assertEqual(
            [(85, 340, 2720, 256), (7, 28, 224, 2)], size_rows(playground.summary.value)
        )

    def test_slider_never_exceeds_the_levels_of_the_shape(self) -> None:
        """With all 8 levels of the trie with 1 bit per level shown, choosing 2 bits per level sets the slider to 4,
        its new maximum, and the view shows the way through 4 nodes to the leaf.

        Would fail if the slider kept a value above its new maximum, or if the view drew before the slider was set.
        """
        playground = RadixTriePlayground()
        playground.bits.value = 1
        playground.levels.value = 8
        # back to 2 bits per level:
        playground.bits.value = 2
        self.assertEqual((4, 4), (playground.levels.max, playground.levels.value))
        self.assertEqual((4, 1), way_counts(playground.view.value))
        self.assertIn("<b>found</b>", playground.view.value)

    def test_invalid_input_shows_an_error_and_keeps_the_view(self) -> None:
        """Stored keys with a part that is no key, a lookup key outside of the range and an empty lookup key each
        show a message that names the problem and says that the view shows the last valid input; the path, the sizes,
        the key and the trie stay as they are, and the next valid input clears the message.

        Would fail if invalid input emptied or half-updated the view, raised out of the observer, or if the message
        stayed after the input was corrected.
        """
        # per case: the control to change, the invalid text, the message, and a valid text that follows:
        cases: list[tuple[str, str, str, str]] = [
            ("keys", "5, x", "&#x27;x&#x27; is not a key", "5, 9"),
            ("lookup_key", "300", "key 300 is not in the range 0 to 255", "7"),
            ("lookup_key", "", "enter a key to look up", "7"),
            ("lookup_key", "   ", "enter a key to look up", "7"),
        ]
        for control, invalid, message, valid in cases:
            with self.subTest(control=control, invalid=invalid):
                playground = RadixTriePlayground()
                before: tuple[str, str, int, int, int] = shown(playground)
                occupancy: list[tuple[bool, ...]] = playground.occupancy

                # the invalid input: a message, and everything else as before:
                getattr(playground, control).value = invalid
                self.assertIn(message, playground.error.value)
                self.assertIn(LAST_VALID, playground.error.value)
                self.assertEqual(before, shown(playground))
                self.assertEqual(occupancy, playground.occupancy)
                self.assertEqual(4, playground.levels.value)

                # the valid input that follows: no message, and a new view:
                getattr(playground, control).value = valid
                self.assertEqual("", playground.error.value)
                self.assertNotEqual(before, shown(playground))

    def test_shape_chosen_during_invalid_input_applies_with_the_next_valid_input(
        self,
    ) -> None:
        """While the stored keys are invalid, choosing 1 bit per level changes nothing in the view, which shows 4 of
        4 levels; once the keys are valid again, the trie has 1 bit per level, the slider goes up to 8 and reveals
        all 8 levels, and the view shows the way down to the leaf.

        Would fail if the buttons and the trie showed different shapes after the input was corrected, or if the new
        shape kept the 4 levels shown before and so started with half of its way hidden.
        """
        playground = RadixTriePlayground()
        before: tuple[str, str, int, int, int] = shown(playground)
        # invalid keys, then another shape: the view still shows the last valid input:
        playground.keys.value = "5, x"
        playground.bits.value = 1
        self.assertIn(LAST_VALID, playground.error.value)
        self.assertEqual(before, shown(playground))

        # valid keys: the shape of the buttons applies:
        playground.keys.value = "5, 180"
        self.assertEqual("", playground.error.value)
        self.assertEqual(1, playground.shape.bits_per_level)
        self.assertEqual((8, 8), (playground.levels.max, playground.levels.value))
        self.assertEqual(255, len(drawn(playground.view.value, "rt-node")))
        self.assertIn("1 bit(s) per level: 8 level(s)", playground.summary.value)

        # the whole way of the new shape: 8 framed nodes, the framed leaf and the line on the leaf:
        self.assertEqual((8, 1), way_counts(playground.view.value))
        self.assertIn(
            "leaf of the key 180: it holds 180: <b>found</b>", playground.view.value
        )

    def test_shape_chosen_and_taken_back_during_invalid_input_keeps_the_levels_shown(
        self,
    ) -> None:
        """With 2 of 4 levels shown and invalid stored keys, choosing 1 bit per level and then 2 bits again leaves
        the shape the view shows; the next valid keys keep the slider at 2 of 4 levels.

        Would fail if every click on the buttons, also one that is taken back, revealed all levels with the next
        valid input.
        """
        playground = RadixTriePlayground()
        playground.levels.value = 2
        # invalid keys, another shape, and back to the shape the view shows:
        playground.keys.value = "5, x"
        playground.bits.value = 1
        playground.bits.value = 2
        self.assertIn(LAST_VALID, playground.error.value)

        # valid keys: the same shape, so the levels shown stay:
        playground.keys.value = "5, 180"
        self.assertEqual("", playground.error.value)
        self.assertEqual(2, playground.trie.size())
        self.assertEqual((4, 2), (playground.levels.max, playground.levels.value))
        self.assertEqual((2, 0), way_counts(playground.view.value))
        self.assertNotIn("leaf of the key", playground.view.value)

    def test_no_stored_keys(self) -> None:
        """An empty text of stored keys is valid: the trie is empty, the row on demand shows no inner node, no
        pointer and no leaf, no node of the picture is grey, and the lookup of 180 ends with "not found".

        Would fail if an empty list of keys were treated as invalid input, or if the view kept the keys stored
        before.
        """
        playground = RadixTriePlayground()
        playground.keys.value = ""
        # no error, and an empty trie with all its nodes built in advance:
        self.assertEqual("", playground.error.value)
        self.assertEqual(0, playground.trie.size())
        self.assertEqual(
            [(85, 340, 2720, 256), (0, 0, 0, 0)], size_rows(playground.summary.value)
        )

        # the way of 180 passes no grey node and ends in an empty leaf:
        self.assertEqual((4, 1), way_counts(playground.view.value))
        self.assertEqual([], drawn(playground.view.value, "rt-occupied"))
        self.assertIn(
            "leaf of the key 180: it is empty: <b>not found</b>", playground.view.value
        )

    def test_key_given_twice_is_stored_once(self) -> None:
        """The stored keys "5, 5, 180" give a trie of two keys and no error.

        Would fail if a duplicate were rejected as invalid input or counted twice in the sizes.
        """
        playground = RadixTriePlayground()
        playground.keys.value = "5, 5, 180"
        self.assertEqual("", playground.error.value)
        self.assertEqual(2, playground.trie.size())
        self.assertEqual((7, 28, 224, 2), size_rows(playground.summary.value)[1])
        self.assertEqual(2, len(drawn(playground.view.value, "rt-leaf", "rt-occupied")))

    def test_lookup_key_in_bits(self) -> None:
        """The lookup key ``0b10110100`` is the key 180: after the lookup of 5 the view shows the way of 180 again.

        Would fail if the lookup key accepted only decimal numbers.
        """
        playground = RadixTriePlayground()
        playground.lookup_key.value = "5"
        self.assertEqual(5, playground.key)
        # the same key as at the start, written in bits:
        playground.lookup_key.value = "0b10110100"
        self.assertEqual("", playground.error.value)
        self.assertEqual(180, playground.key)
        self.assertIn(
            "leaf of the key 180: it holds 180: <b>found</b>", playground.view.value
        )

    def test_lookup_of_a_key_that_is_not_stored(self) -> None:
        """Looking up 7 with the default keys frames all 4 nodes of its way and its leaf and ends with "not found";
        the four nodes are grey and the leaf is not.

        Would fail if the view stopped at the last grey node, or kept the result of the key looked up before.
        """
        playground = RadixTriePlayground()
        playground.lookup_key.value = "7"
        # four framed nodes and the framed leaf, which is empty:
        self.assertEqual((4, 1), way_counts(playground.view.value))
        self.assertIn(
            "leaf of the key 7: it is empty: <b>not found</b>", playground.view.value
        )

        # the nodes of the way are grey, the leaf is not:
        self.assertEqual(
            4, len(drawn(playground.view.value, "rt-node", "rt-path", "rt-occupied"))
        )
        self.assertEqual(
            [], drawn(playground.view.value, "rt-leaf", "rt-path", "rt-occupied")
        )
