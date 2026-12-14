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
"""Tests for the widgets of the adaptive radix tree (ART) playground, driven without a kernel via the values of the
controls."""

from __future__ import annotations

import re
import unittest
import xml.etree.ElementTree as ET

import ipywidgets as widgets

from system.indexes.adaptive_radix_tree import (
    AdaptiveRadixTree,
    Descended,
    FirstLeaf,
    InnerNode,
    Leaf,
    LeafAdded,
    LeafSplit,
    Node4,
    NodeGrown,
    PrefixMatched,
    PrefixSplit,
    ValueReplaced,
)
from system.playground.adaptive_radix_tree_playground import (
    InsertStep,
    Lookup,
    PlacedNode,
    TreeLayout,
    build_node,
    build_tree,
    insert_steps,
    layout,
    lookup_path,
    sizes,
)
from system.playground.adaptive_radix_tree_widgets import (
    ARRAY_GUTTER,
    ARRAY_NAME_HEIGHT,
    ARRAY_WIDTH,
    BOX_STYLE,
    BYTE_PATTERN,
    BYTE_RGB,
    CAPTION_CHARACTER_WIDTH,
    CAPTION_HEIGHT,
    DEFAULT_LOOKUP,
    DEFAULT_NODE_LOOKUP,
    ENTRIES_PER_LINE,
    ENTRY_HEIGHT,
    GUTTER,
    INSERT_TITLE,
    KEY_ALPHA,
    LEAF_HEIGHT,
    LOOKUP_TITLE,
    MARGIN,
    MAX_ENTRY_WIDTH,
    MAX_LEAF_WIDTH,
    NODE_HEIGHT,
    NODE_PRESETS,
    OWN_KEYS,
    PASSED_COLOUR,
    PICTURE_ALPHA,
    PRESETS,
    READ_COLOUR,
    ROW_HEIGHT,
    TREE_WIDTH,
    USED_COLOUR,
    AdaptiveRadixTreePlayground,
    NodeLayoutPlayground,
    array_svg,
    byte_colour,
    capacity_of,
    child_label,
    child_spans,
    event_text,
    fitting_caption,
    hexadecimal,
    key_html,
    leaf_span,
    leaf_width,
    lookup_step_text,
    lookup_steps_html,
    node_bytes_text,
    node_captions,
    node_header_html,
    node_layout_svg,
    node_lookup_text,
    outcome_html,
    parse_bytes,
    parse_key,
    parse_keys,
    parse_lookup_byte,
    row_top,
    sizes_html,
    step_html,
    tree_svg,
)
from system.tests.playground.test_adaptive_radix_tree_playground import (
    clustered_key_sets,
)

# the note the error line adds to every message:
LAST_VALID: str = "the view shows the last valid input"
# the name space of the elements of an SVG (Scalable Vector Graphics) picture:
SVG: str = "{http://www.w3.org/2000/svg}"

# the reference keys, in the order of their inserts: the keys of the first set the playground offers. Their tree has
# a root Node4 (children 01 and 07), below 01 a Node4 with the prefix 02 (children 03 and 09), and below 03 a Node16
# (children 04 to 08):
K7: tuple[int, ...] = (
    0x01020304,
    0x01020305,
    0x01020909,
    0x07000000,
    0x01020306,
    0x01020307,
    0x01020308,
)
# the names of the sets of keys with 17 and with 49 keys below one node:
SEVENTEEN: str = "17 keys below one node (Node48)"
FORTY_NINE: str = "49 keys below one node (Node256)"
# the names of the six variants in the table of sizes, in the order of its rows:
VARIANTS: tuple[str, ...] = (
    "adaptive radix tree",
    "without path compression",
    "without lazy expansion",
    "without both",
    "radix trie, nodes of 256 pointers created on demand",
    "radix trie, nodes of 256 pointers built in advance",
)
# the row of the radix trie built in advance, which does not depend on the keys: 1 + 256 + 65,536 + 16,777,216
# nodes of 16 + 256 · 8 = 2,064 bytes each:
IN_ADVANCE: tuple[int, ...] = (0, 0, 0, 16_843_009, 16_843_009, 34_763_970_576)


def picture(view: str) -> ET.Element:
    """Returns the one SVG picture in the given HTML (HyperText Markup Language, the language of web pages) as a
    tree of elements."""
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


def plain_texts(view: str) -> list[str]:
    """Returns the texts of the picture in the given HTML that have no class, in the order of the picture: the
    names of the rows."""
    return [
        text.text or ""
        for text in picture(view).iter(f"{SVG}text")
        if text.get("class") is None
    ]


def shown_captions(view: str) -> list[str]:
    """Returns the captions the picture in the given HTML shows above its inner nodes, in the order of the picture:
    the text of each caption without its title."""
    return [caption.text or "" for caption in drawn(view, "art-caption")]


def caption_titles(view: str) -> list[str]:
    """Returns the titles (the tooltips) of the captions of the inner nodes in the picture in the given HTML, in the
    order of the picture: the full captions."""
    return titles(drawn(view, "art-caption"))


def titles(elements: list[ET.Element]) -> list[str]:
    """Returns the text of the title (the tooltip) of each of the given elements."""
    return [element.findtext(f"{SVG}title") or "" for element in elements]


def edges(element: ET.Element) -> tuple[float, float, float, float]:
    """Returns the left, upper, right and lower edge of a rectangle of the picture."""
    left: float = float(element.get("x", ""))
    top: float = float(element.get("y", ""))
    return (
        left,
        top,
        left + float(element.get("width", "")),
        top + float(element.get("height", "")),
    )


def thin_lines(view: str) -> list[tuple[float, float, float, float]]:
    """Returns the lines with the class ``art-line`` in the picture in the given HTML: the lines from the cells a
    lookup does not select to their children, each written as ``M x y L x y`` in its attribute ``d``: per line the
    x and y of its start and the x and y of its end.
    """
    return [
        (float(start_x), float(start_y), float(end_x), float(end_y))
        for path in drawn(view, "art-line")
        for start_x, start_y, end_x, end_y in re.findall(
            r"M([\d.]+) ([\d.]+)L([\d.]+) ([\d.]+)", path.get("d", "")
        )
    ]


def dividers(view: str) -> list[str]:
    """Returns the dividers between the cells of the nodes in the picture in the given HTML, in the order of the
    picture: the attribute ``d`` of each path without a class."""
    return [
        path.get("d", "")
        for path in picture(view).iter(f"{SVG}path")
        if path.get("class") is None
    ]


def size_rows(summary: str) -> list[tuple[int, ...]]:
    """Returns the numbers of the rows of the table of sizes: the nodes of the four types, the inner nodes and
    their bytes."""
    rows: list[str] = re.findall(r'<tr><td class="art-text">.*?</tr>', summary)
    return [
        tuple(
            int(number.replace(",", ""))
            for number in re.findall(r"<td>([\d,]+)</td>", row)
        )
        for row in rows
    ]


def list_items(view: str) -> list[str]:
    """Returns the texts of the items of the one numbered list in the given HTML, in their order, each as a reader
    sees it; an empty list if the HTML has no numbered list."""
    lists: list[str] = re.findall(r"<ol.*?</ol>", view, re.DOTALL)
    if not lists:
        return []
    if len(lists) != 1:
        raise AssertionError(f"{len(lists)} numbered lists in the view, not one")
    # the list is read as a tree of elements, which fails for a character that is not escaped:
    numbered: ET.Element = ET.fromstring(lists[0])
    if any(item.tag != "li" or len(item) for item in numbered):
        raise AssertionError("the numbered list holds more than items of text")
    return [item.text or "" for item in numbered]


def lookup_items(keys: tuple[int, ...], key: int) -> list[str]:
    """Returns the items of the list of steps of the lookup of a key in the tree of the given keys."""
    return list_items(lookup_steps_html(lookup_path(build_tree(keys), key)))


def tree_of(keys: tuple[int, ...], key: int | None = None) -> str:
    """Returns the picture of the tree of the given keys, with the way of a lookup key if one is given."""
    tree: AdaptiveRadixTree[int] = build_tree(keys)
    return tree_svg(layout(tree), None if key is None else lookup_path(tree, key))


def shown(
    playground: AdaptiveRadixTreePlayground,
) -> tuple[str, str, str, tuple[int, ...], int]:
    """Returns what the playground shows: the picture, the caption, the sizes, the stored keys and the key looked
    up."""
    return (
        playground.view.value,
        playground.caption.value,
        playground.summary.value,
        playground.stored,
        playground.key,
    )


class ParseKeyTest(unittest.TestCase):
    """One key read from text."""

    def test_decimal_and_hexadecimal_numbers(self) -> None:
        """A key is read as a decimal number, leading zeros and spaces around it allowed, or as hexadecimal digits
        after the prefix ``0x`` in either case: "66000" and " 0x000101d0 " are 66000, "0XFF" is 255, "010" is 10, and
        the largest key 2^32 - 1 is read in both ways.

        Would fail if a leading zero made the number octal or invalid, if the prefix had to be lowercase, if the
        spaces around a key were not ignored, or if the upper bound of the range were off by one.
        """
        expected: dict[str, int] = {
            "66000": 66000,
            " 0x000101d0 ": 66000,
            "0XFF": 255,
            "0xAbCd": 43981,
            "010": 10,
            "0": 0,
            "4294967295": 2**32 - 1,
            "0xffffffff": 2**32 - 1,
        }
        for text, key in expected.items():
            with self.subTest(text=text):
                self.assertEqual(key, parse_key(text))

    def test_only_decimal_numbers_and_hexadecimal_digits_are_keys(self) -> None:
        """A letter, an empty text, a number with a decimal point, a prefix without digits, a letter that is no
        hexadecimal digit, a space after the prefix, an underscore between digits, a plus sign and a digit of another
        script (the Arabic-Indic digit three) each raise a ValueError whose message says that the text is not a key
        and names it in quotes.

        Would fail if every text that Python's ``int`` reads as a number were a key, e.g. "0x 10" as 16, "1_0" as 10
        or "+5" as 5, or if the message did not say which text is wrong.
        """
        for text in ("x", "", "1.5", "0x", "0xg1", "0x 10", "1_0", "+5", "٣"):
            with self.subTest(text=text):
                with self.assertRaises(ValueError) as raised:
                    parse_key(text)
                self.assertEqual(
                    f"'{text}' is not a key: write a decimal number or hexadecimal digits as 0x...",
                    str(raised.exception),
                )

    def test_number_outside_of_the_range_is_rejected(self) -> None:
        """2^32 as a decimal number and in hexadecimal digits, and -1, raise a ValueError that names the text as it
        was written and the range 0 to 4294967295.

        Would fail if a key of 5 bytes or a negative number were accepted, or if the message showed a number in
        hexadecimal digits as a decimal number the reader did not write.
        """
        for text in ("4294967296", "0x100000000", "-1"):
            with self.subTest(text=text):
                with self.assertRaises(ValueError) as raised:
                    parse_key(text)
                self.assertEqual(
                    f"key {text} is not in the range 0 to 4294967295",
                    str(raised.exception),
                )


class ParseKeysTest(unittest.TestCase):
    """A list of keys read from text."""

    def test_commas_and_spaces_separate_keys(self) -> None:
        """Keys are separated by commas, spaces, line breaks or several of them, and keep the order of the text:
        "5, 23,0x2a  7" gives 5, 23, 42, 7.

        Would fail if a comma without a space, several spaces in a row or a line break of the text field did not
        separate two keys, or if the keys were sorted.
        """
        self.assertEqual((5, 23, 42, 7), parse_keys("5, 23,0x2a  7"))
        self.assertEqual((9, 1), parse_keys("9\n1"))
        self.assertEqual((66000,), parse_keys("0x000101d0"))

    def test_text_without_keys_is_an_empty_list(self) -> None:
        """An empty text and a text of only spaces and commas give no keys.

        Would fail if the empty parts between the separators were read as keys and rejected.
        """
        self.assertEqual((), parse_keys(""))
        self.assertEqual((), parse_keys(" , "))

    def test_duplicates_are_kept(self) -> None:
        """A key written twice, also once as a decimal number and once in hexadecimal digits, is returned twice.

        Would fail if the parser removed duplicates, which is the task of the model.
        """
        self.assertEqual((5, 5, 5), parse_keys("5 5, 0x05"))

    def test_invalid_part_is_named(self) -> None:
        """A list with one part that is no key raises a ValueError that names this part, not the valid ones; a part
        outside of the range is named in the same way.

        Would fail if the invalid part were skipped, or if the message named the whole text.
        """
        # a part that is no number:
        with self.assertRaises(ValueError) as raised:
            parse_keys("5, x")
        self.assertIn("'x' is not a key", str(raised.exception))
        self.assertNotIn("5", str(raised.exception))

        # a part that is a number of 5 bytes:
        with self.assertRaises(ValueError) as raised:
            parse_keys("7 0x100000000")
        self.assertEqual(
            "key 0x100000000 is not in the range 0 to 4294967295", str(raised.exception)
        )


class KeyHtmlTest(unittest.TestCase):
    """A key in hexadecimal digits, and its bytes in their colours."""

    def test_eight_hexadecimal_digits(self) -> None:
        """A key is written as 8 lowercase hexadecimal digits with leading zeros: 66000 is "000101d0", 0 is
        "00000000" and the largest key is "ffffffff".

        Would fail if the leading zeros were dropped, or if the least significant byte came first.
        """
        self.assertEqual("000101d0", hexadecimal(66000))
        self.assertEqual("00000000", hexadecimal(0))
        self.assertEqual("ffffffff", hexadecimal(2**32 - 1))

    def test_colour_with_its_opacity(self) -> None:
        """The colour of byte 0 with the opacity 0.35 is ``rgba(33,150,243,0.35)``, and that of byte 3 with the
        opacity 0.9 is ``rgba(156,39,176,0.9)``.

        Would fail if the opacity were left out or put first, or if the bytes were counted from 1.
        """
        self.assertEqual("rgba(33,150,243,0.35)", byte_colour(0, 0.35))
        self.assertEqual("rgba(156,39,176,0.9)", byte_colour(3, 0.9))

    def test_every_byte_has_its_own_colour(self) -> None:
        """The four bytes of a key have four distinct colours.

        Would fail if there were fewer colours than bytes, or if two bytes shared a colour.
        """
        colours: list[str] = [byte_colour(position, KEY_ALPHA) for position in range(4)]
        self.assertEqual(4, len(BYTE_RGB))
        self.assertEqual(4, len(set(colours)))

    def test_bytes_of_66000_in_their_colours(self) -> None:
        """The key 66000 is shown as "key 66000" and its bytes 00, 01, 01, d0 in this order, each in the colour of
        its position in the key.

        Would fail if the bytes came in another order, or if the two equal bytes 01 shared the colour of one
        position.
        """
        line: str = key_html(66000)
        self.assertIn("key 66000 = ", line)
        self.assertEqual(
            [
                (byte_colour(0, KEY_ALPHA), "00"),
                (byte_colour(1, KEY_ALPHA), "01"),
                (byte_colour(2, KEY_ALPHA), "01"),
                (byte_colour(3, KEY_ALPHA), "d0"),
            ],
            re.findall(
                r'<span class="art-byte" style="background:([^"]*)">([0-9a-f]{2})</span>',
                line,
            ),
        )


class EventTextTest(unittest.TestCase):
    """The sentence on one event of an insert."""

    def test_first_leaf(self) -> None:
        """The first insert into an empty tree is described as a key that became a leaf of an empty tree.

        Would fail if the first insert were described as a split or as a leaf added to a node.
        """
        sentence: str = event_text(FirstLeaf(0))
        self.assertIn("the tree was empty", sentence)
        self.assertIn("leaf", sentence)
        self.assertNotIn("Node", sentence)

    def test_prefix_matched(self) -> None:
        """A matching prefix of two bytes of a Node16 is named in hexadecimal digits, with the type of its node.

        Would fail if the prefix were shown as a Python bytes literal or as decimal numbers, or without its node.
        """
        sentence: str = event_text(PrefixMatched(1, "Node16", b"\x0a\x0b"))
        self.assertIn("prefix 0a0b", sentence)
        self.assertIn("Node16", sentence)

    def test_descended_counts_the_bytes_from_1(self) -> None:
        """A descent at depth 2 with the partial key 10 in a Node48 says that byte 3 of the key, 0a, selects a
        child of a Node48.

        Would fail if the position of the byte were counted from 0, or if the byte were shown with one digit or as a
        decimal number.
        """
        sentence: str = event_text(Descended(2, "Node48", 10))
        self.assertIn("byte 3 ", sentence)
        self.assertIn("(0a)", sentence)
        self.assertIn("Node48", sentence)

    def test_leaf_added(self) -> None:
        """A leaf added at depth 3 with the partial key 8 to a Node16 names the Node16, byte 4 and 08.

        Would fail if the position of the byte were counted from 0, or if the byte lost its leading zero.
        """
        sentence: str = event_text(LeafAdded(3, "Node16", 8))
        self.assertIn("new leaf", sentence)
        self.assertIn("Node16", sentence)
        self.assertIn("byte 4 ", sentence)
        self.assertIn("(08)", sentence)

    def test_node_grown(self) -> None:
        """A Node48 that grows names the full Node48 first and then the Node256 that replaces it.

        Would fail if the two types were swapped, so that the larger node seemed to be replaced by the smaller.
        """
        sentence: str = event_text(NodeGrown(3, "Node48", "Node256"))
        self.assertRegex(sentence, r"Node48 is full.*replaced by a Node256")

    def test_leaf_split_with_a_prefix(self) -> None:
        """A split of a leaf with the shared bytes c1 c2 c3 names a new Node4 with the prefix c1c2c3 that branches
        on 4a for the old leaf and b5 for the new leaf.

        Would fail if the partial keys of the old and the new leaf were swapped, or if the prefix were left out.
        """
        sentence: str = event_text(LeafSplit(0, b"\xc1\xc2\xc3", 0x4A, 0xB5))
        self.assertIn("Node4 with the prefix c1c2c3", sentence)
        self.assertIn("4a (the old leaf)", sentence)
        self.assertIn("b5 (the new leaf)", sentence)

    def test_leaf_split_without_a_prefix(self) -> None:
        """A split of a leaf whose key differs from the new key in the next byte names a new Node4 without a prefix.

        Would fail if an empty prefix were shown as "with the prefix" followed by nothing.
        """
        sentence: str = event_text(LeafSplit(2, b"", 1, 2))
        self.assertIn("Node4 without a prefix", sentence)
        self.assertNotIn("with the prefix", sentence)
        self.assertIn("01 (the old leaf)", sentence)
        self.assertIn("02 (the new leaf)", sentence)

    def test_prefix_split_names_the_kept_and_the_remaining_prefix(self) -> None:
        """A split of a prefix names the prefix of the new Node4, the partial keys of the old node and of the new
        leaf, and the prefix the old node keeps, each prefix in hexadecimal digits or as "no prefix": the four
        combinations of an empty and a non-empty kept and remaining prefix.

        Would fail if the kept and the remaining prefix were swapped, or if an empty prefix were shown as "the
        prefix" followed by nothing.
        """
        # per case: the kept prefix, the remaining prefix, and how the sentence names the two:
        cases: list[tuple[bytes, bytes, str, str]] = [
            (b"\x0a", b"\x0b\x0c", "with the prefix 0a ", "keeps the prefix 0b0c)"),
            (b"\x01\x02", b"", "with the prefix 0102 ", "keeps no prefix)"),
            (b"", b"\x02", "with no prefix ", "keeps the prefix 02)"),
            (b"", b"", "with no prefix ", "keeps no prefix)"),
        ]
        for kept, remaining, new_node, old_node in cases:
            with self.subTest(kept=kept, remaining=remaining):
                sentence: str = event_text(PrefixSplit(1, kept, 3, 9, remaining))
                self.assertIn("Node4 " + new_node, sentence)
                self.assertIn(old_node, sentence)

                # the old node is the child 03, the new leaf the child 09:
                self.assertIn("03 (the old node", sentence)
                self.assertIn("09 (the new leaf)", sentence)

    def test_value_replaced(self) -> None:
        """An insert of a key that is in the tree says that the key is there already and its value is replaced.

        Would fail if a second insert of a key were described as a new leaf.
        """
        sentence: str = event_text(ValueReplaced(4))
        self.assertIn("already", sentence)
        self.assertIn("value is replaced", sentence)
        self.assertNotIn("new leaf", sentence)


class StepHtmlTest(unittest.TestCase):
    """The caption of the view: the insert shown and what it did."""

    def test_no_insert_shown(self) -> None:
        """Without a step the caption says "0 of 7 inserts" and that the tree is empty, and lists no events.

        Would fail if the caption without a step showed the first insert, or an empty list.
        """
        caption: str = step_html(None, 0, 7)
        self.assertIn("0 of 7 inserts", caption)
        self.assertIn("the tree is empty", caption)
        self.assertNotIn("<li>", caption)

    def test_last_insert_of_the_reference_keys(self) -> None:
        """The caption of insert 7 of 7 names the key 16909064 = 01020308 and lists its five events in their order:
        two descents with a matching prefix between them, the full Node4 that is replaced by a Node16, and the new
        leaf of the Node16.

        Would fail if the caption showed the key of another step, left out events, or listed the new leaf before
        the node grew.
        """
        steps: tuple[InsertStep, ...] = insert_steps(K7)
        caption: str = step_html(steps[6], 7, 7)
        self.assertIn("insert 7 of 7", caption)
        self.assertIn("key 16909064 = 01020308", caption)

        # the five events, one item of the list each:
        items: list[str] = re.findall(r"<li>(.*?)</li>", caption)
        self.assertEqual(5, len(items))
        self.assertIn("byte 1 of the key (01)", items[0])
        self.assertIn("prefix 02", items[1])
        self.assertIn("byte 3 of the key (03)", items[2])
        self.assertRegex(items[3], r"Node4 is full.*replaced by a Node16")
        self.assertIn("Node16", items[4])
        self.assertIn("byte 4 (08)", items[4])

    def test_number_of_the_insert_is_the_number_given(self) -> None:
        """The caption of the second step of the reference keys, shown as insert 2 of 7, names the key
        16909061 = 01020305 and has one event, the split of a leaf with the prefix 010203.

        Would fail if the caption always counted up to the last insert, or took the number of events for the number
        of the insert.
        """
        caption: str = step_html(insert_steps(K7)[1], 2, 7)
        self.assertIn("insert 2 of 7", caption)
        self.assertIn("key 16909061 = 01020305", caption)
        self.assertEqual(1, caption.count("<li>"))
        self.assertIn("prefix 010203", caption)


class OutcomeHtmlTest(unittest.TestCase):
    """The line below the picture on how a lookup ended."""

    def outcome(self, keys: tuple[int, ...], key: int) -> str:
        """Returns the line on the lookup of a key in the tree of the given keys."""
        return outcome_html(key, lookup_path(build_tree(keys), key))

    def test_key_found(self) -> None:
        """The lookup of 0x01020305 in the tree of the reference keys names the key as 16909061 = 01020305 and ends
        with "found".

        Would fail if a stored key were shown as not found, or if the key were shown in one notation only.
        """
        line: str = self.outcome(K7, 0x01020305)
        self.assertIn("lookup of 16909061 = 01020305", line)
        self.assertIn("<b>found</b>", line)
        self.assertNotIn("not found", line)

    def test_no_child_for_the_byte(self) -> None:
        """The lookup of 0x01020309 ends in the Node16, which has no child for the byte 09: not found.

        Would fail if the line named another byte of the key than the one that selects no child, e.g. the first.
        """
        line: str = self.outcome(K7, 0x01020309)
        self.assertIn("no child for the byte 09", line)
        self.assertIn("<b>not found</b>", line)

    def test_prefix_differs(self) -> None:
        """The lookup of 0x01030304 ends at the node with the prefix 02, with which the key does not continue: not
        found.

        Would fail if the line named the prefix of another node, or the byte 03 of the key in place of the prefix.
        """
        line: str = self.outcome(K7, 0x01030304)
        self.assertIn("prefix 02 ", line)
        self.assertIn("<b>not found</b>", line)

    def test_leaf_with_another_key(self) -> None:
        """The lookup of 0x07000001 reaches the leaf of 07000000, another key: not found.

        Would fail if a lookup that reaches a leaf were shown as found without comparing the whole key.
        """
        line: str = self.outcome(K7, 0x07000001)
        self.assertIn("lookup of 117440513 = 07000001", line)
        self.assertIn("the leaf holds 07000000, another key", line)
        self.assertIn("<b>not found</b>", line)

    def test_empty_tree(self) -> None:
        """The lookup in a tree without keys says that the tree is empty: not found.

        Would fail if the line of an empty tree named a node or a leaf.
        """
        line: str = self.outcome((), 0x01020305)
        self.assertIn("the tree is empty", line)
        self.assertIn("<b>not found</b>", line)
        self.assertNotIn("leaf", line)


# the first two items of every lookup in the tree of the reference keys that passes the node with the prefix 02:
ROOT_ITEM: str = "byte 1 of the key (01) selects a child of the Node4"
PREFIX_ITEM: str = (
    "the key continues with the prefix 02 of the Node4, and byte 3 of the key (03) selects a child of this node"
)


class LookupStepsHtmlTest(unittest.TestCase):
    """The numbered list below the picture: what a lookup does at each inner node on its way and at the leaf."""

    def test_way_of_a_stored_key(self) -> None:
        """The lookup of 0x01020305 in the tree of the reference keys has four items: byte 1 (01) selects a child of
        the root, a Node4; the key continues with the prefix 02 of the second Node4, in which byte 3 (03) selects a
        child; byte 4 (05) selects a child of the Node16; a leaf is reached, which holds 01020305.

        Would fail if a node on the way had no item, if the items stood in another order than the way, or if the
        node with the prefix named byte 2, its depth in the tree, in place of the byte it branches on.
        """
        self.assertEqual(
            [
                ROOT_ITEM,
                PREFIX_ITEM,
                "byte 4 of the key (05) selects a child of the Node16",
                "a leaf is reached; it holds 01020305, and the lookup compares the whole key with it",
            ],
            lookup_items(K7, 0x01020305),
        )

    def test_way_that_ends_without_a_child(self) -> None:
        """The lookup of 0x01020309 has three items, the last of which says that byte 4 (09) has no child in the
        Node16 and that the lookup ends there; no item names a leaf.

        Would fail if a node without a child for the byte were described as selecting one, or if a leaf item
        followed although the lookup reaches no leaf.
        """
        self.assertEqual(
            [
                ROOT_ITEM,
                PREFIX_ITEM,
                "byte 4 of the key (09) has no child in the Node16: the lookup ends here",
            ],
            lookup_items(K7, 0x01020309),
        )

    def test_way_that_ends_at_a_prefix(self) -> None:
        """The lookup of 0x01030304 has two items, the last of which says that the Node4 has the prefix 02, with
        which the key does not continue, and that the lookup ends there: it names no byte that selects a child.

        Would fail if the node whose prefix differs had no item, or if its item named the byte after the prefix
        although the lookup does not read it.
        """
        self.assertEqual(
            [
                ROOT_ITEM,
                "the Node4 has the prefix 02, and the key does not continue with it: the lookup ends here",
            ],
            lookup_items(K7, 0x01030304),
        )

    def test_way_that_ends_in_the_leaf_of_another_key(self) -> None:
        """The lookup of 0x07000001 has two items: byte 1 (07) selects a child of the root, and a leaf is reached,
        which holds 07000000 and with which the lookup compares the whole key.

        Would fail if the leaf item were shown for a found key only, or if it named the key looked up in place of
        the key the leaf holds.
        """
        self.assertEqual(
            [
                "byte 1 of the key (07) selects a child of the Node4",
                "a leaf is reached; it holds 07000000, and the lookup compares the whole key with it",
            ],
            lookup_items(K7, 0x07000001),
        )

    def test_way_that_ends_in_the_root(self) -> None:
        """The lookup of 0x09000000 has one item: byte 1 (09) has no child in the root, a Node4, and the lookup
        ends there.

        Would fail if a lookup that ends in the root had no list, or an item for a second node.
        """
        self.assertEqual(
            ["byte 1 of the key (09) has no child in the Node4: the lookup ends here"],
            lookup_items(K7, 0x09000000),
        )

    def test_matching_prefix_of_a_node_without_a_child_for_the_byte(self) -> None:
        """The lookup of 0x01020a00 has two items, the last of which says both that the key continues with the
        prefix 02 of the Node4 and that byte 3 (0a) has no child in it.

        Would fail if the comparison of the prefix were left out of the item of a node at which the lookup ends.
        """
        self.assertEqual(
            [
                ROOT_ITEM,
                "the key continues with the prefix 02 of the Node4, and byte 3 of the key (0a) has no child in this "
                "node: the lookup ends here",
            ],
            lookup_items(K7, 0x01020A00),
        )

    def test_tree_without_keys_has_no_list(self) -> None:
        """The steps of a lookup in a tree without keys are an empty text, not a list without items.

        Would fail if an empty tree showed an empty numbered list, or a leaf item.
        """
        lookup: Lookup = lookup_path(build_tree(()), 0x01020305)
        self.assertEqual((), lookup.steps)
        self.assertEqual("", lookup_steps_html(lookup))

    def test_tree_of_one_key_has_the_leaf_item_only(self) -> None:
        """In a tree of the one key 0x01020304, whose leaf is the root, the lookup of that key and the lookup of
        0xffffffff each have one item: the leaf that is reached, which holds 01020304.

        Would fail if the leaf item needed an inner node before it, or if a leaf that is the root were reached by
        its own key only.
        """
        leaf: list[str] = [
            "a leaf is reached; it holds 01020304, and the lookup compares the whole key with it"
        ]
        self.assertEqual(leaf, lookup_items((0x01020304,), 0x01020304))
        self.assertEqual(leaf, lookup_items((0x01020304,), 0xFFFFFFFF))

    def test_position_of_the_byte_counts_the_prefix(self) -> None:
        """The tree of 0x0a0b0c01 and 0x0a0b0c02 is one Node4 with the prefix 0a0b0c; its item says that the key
        continues with that prefix and that byte 4 of the key (01) selects a child, and the leaf item follows.

        Would fail if the position of the byte were the depth of the node plus 1, here byte 1, or counted only a
        part of the prefix.
        """
        self.assertEqual(
            [
                "the key continues with the prefix 0a0b0c of the Node4, and byte 4 of the key (01) selects a child "
                "of this node",
                "a leaf is reached; it holds 0a0b0c01, and the lookup compares the whole key with it",
            ],
            lookup_items((0x0A0B0C01, 0x0A0B0C02), 0x0A0B0C01),
        )

    def test_item_names_the_type_of_a_larger_node(self) -> None:
        """In the trees of the examples with 17 and with 49 keys below one node, the item of the lookup of
        0x0a0b0c05 names a Node48 and a Node256, each once, as the node of the prefix, and calls it "this node" for the child.

        Would fail if every node were called a Node4, or if a sentence named the type of its node twice.
        """
        for name, node_type in ((SEVENTEEN, "Node48"), (FORTY_NINE, "Node256")):
            with self.subTest(example=name):
                tree: AdaptiveRadixTree[int] = build_tree(parse_keys(PRESETS[name]))
                lookup: Lookup = lookup_path(tree, 0x0A0B0C05)
                self.assertEqual(1, len(lookup.steps))
                self.assertEqual(
                    f"the key continues with the prefix 0a0b0c of the {node_type}, and byte 4 of the key (05) "
                    "selects a child of this node",
                    lookup_step_text(lookup.steps[0]),
                )

    def test_one_list_of_plain_items(self) -> None:
        """The steps of the lookup of 0x01020305 are one ``<ol>`` element without a margin that holds nothing but
        ``<li>`` elements, as many as the lookup has items, and no item ends with a full stop.

        Would fail if every item were a list of its own, if text stood between the items, or if the sentences ended
        in different ways.
        """
        steps: str = lookup_steps_html(lookup_path(build_tree(K7), 0x01020305))
        self.assertTrue(steps.startswith('<ol style="margin:0"><li>'))
        self.assertTrue(steps.endswith("</li></ol>"))
        self.assertEqual(
            (1, 4, 3),
            (steps.count("<ol"), steps.count("<li>"), steps.count("</li><li>")),
        )
        for item in list_items(steps):
            self.assertFalse(item.endswith("."))

    def test_one_item_per_node_and_one_for_a_leaf(self) -> None:
        """For random sets of keys that share beginnings, and for each stored key and further keys looked up in
        their trees, the list has one item per inner node on the way, plus one if a leaf is reached; the item of a
        node that selects a byte names the position of that byte after the beginning and the prefix of the node,
        and the byte the key has there; the last item names the key of the leaf.

        Would fail if a node or the leaf were left out or listed twice, if an item named a byte the key does not
        have at that position, or if the list were not well-formed HTML.
        """
        lookups: int = 0
        for number, key_set in enumerate(clustered_key_sets()):
            tree: AdaptiveRadixTree[int] = build_tree(key_set.keys)
            for key in key_set.keys + key_set.probes:
                with self.subTest(key_set=number, key=key):
                    lookup: Lookup = lookup_path(tree, key)
                    reaches_leaf: bool = lookup.leaf_key is not None
                    items: list[str] = list_items(lookup_steps_html(lookup))
                    self.assertEqual(len(lookup.steps) + reaches_leaf, len(items))

                    # the nodes: the byte an item names is the byte of the key at the position it names:
                    for step, item in zip(lookup.steps, items):
                        self.assertEqual(lookup_step_text(step), item)
                        if step.prefix_matches:
                            position: int = len(step.start) + len(step.prefix)
                            self.assertIn(
                                f"byte {position + 1} of the key ({key.to_bytes(4, 'big')[position]:02x}) ",
                                item,
                            )

                    # the leaf, if the lookup reaches one:
                    if lookup.leaf_key is not None:
                        self.assertIn(
                            f"it holds {lookup.leaf_key.to_bytes(4, 'big').hex()},",
                            items[-1],
                        )
                    lookups += 1

        # the sets hold stored keys and keys that are not stored, with and without a leaf at the end of their way:
        self.assertGreater(lookups, 500)


class GeometryTest(unittest.TestCase):
    """Where the leaves and the rows lie in the picture."""

    def test_leaves_share_the_row_but_stay_narrow(self) -> None:
        """The rows are 1024 units wide: 16 leaves are 64 units wide each and 64 leaves 16 units; up to 8 leaves
        each is 128 units wide, the widest a leaf is drawn, and so is the leaf of no leaves at all.

        Would fail if a single leaf were as wide as the picture, if many leaves ran out of the row, or if an empty
        tree divided by zero.
        """
        self.assertEqual((1024, 128.0), (TREE_WIDTH, MAX_LEAF_WIDTH))
        expected: dict[int, float] = {0: 128.0, 1: 128.0, 8: 128.0, 16: 64.0, 64: 16.0}
        for leaves, width in expected.items():
            with self.subTest(leaves=leaves):
                self.assertEqual(width, leaf_width(leaves))

    def test_range_of_leaves(self) -> None:
        """The leaves start 64 units from the left, right of the names of the rows and a margin: of 7 leaves, 128
        units wide each, the first starts at 64, all seven are 896 wide and the sixth starts at 704; of 16 leaves the
        third and the fourth start at 192 and are 128 wide together; the last of 64 leaves ends at the right edge of
        the rows, 1088.

        Would fail if a range left out its last leaf, if the space for the names of the rows were missing, or if the
        leaves were placed by the widest width when there are many.
        """
        self.assertEqual((56, 8), (GUTTER, MARGIN))
        self.assertEqual((64.0, 128.0), leaf_span(0, 0, 1))
        self.assertEqual((64.0, 896.0), leaf_span(0, 6, 7))
        self.assertEqual((704.0, 128.0), leaf_span(5, 5, 7))
        self.assertEqual((192.0, 128.0), leaf_span(2, 3, 16))
        self.assertEqual((1072.0, 16.0), leaf_span(63, 63, 64))
        self.assertEqual(GUTTER + MARGIN + TREE_WIDTH, sum(leaf_span(63, 63, 64)))

    def test_upper_edges_of_the_rows(self) -> None:
        """A row is 72 units high, and its nodes start below the margin of 8 units and their caption of 16 units:
        the nodes of row 0 start at 24, those of row 1 at 96, of row 2 at 168, of row 3 at 240, and the leaves, in
        row 4, at 312.

        Would fail if the caption or the margin were left out, or if the rows were counted from 1.
        """
        self.assertEqual((8, 72, 16), (MARGIN, ROW_HEIGHT, CAPTION_HEIGHT))
        self.assertEqual(MARGIN + CAPTION_HEIGHT, row_top(0))
        self.assertEqual(
            [24, 96, 168, 240, 312], [row_top(row) for row in range(4 + 1)]
        )

    def test_rows_do_not_overlap(self) -> None:
        """The nodes of every row end above the captions of the row below, down to the row of the leaves, and the
        captions of row 0 start at the margin.

        Would fail if a row were lower than its caption and its nodes together, so that the nodes of one row ran
        into the captions or the nodes of the next.
        """
        self.assertEqual(MARGIN, row_top(0) - CAPTION_HEIGHT)
        for row in range(4):
            with self.subTest(row=row):
                self.assertLess(
                    row_top(row) + NODE_HEIGHT, row_top(row + 1) - CAPTION_HEIGHT
                )

    def test_capacities_of_the_node_types(self) -> None:
        """A Node4 holds 4 children, a Node16 16, a Node48 48 and a Node256 256.

        Would fail if the capacity were looked up by the position of a type instead of its name.
        """
        self.assertEqual(
            [4, 16, 48, 256],
            [capacity_of(name) for name in ("Node4", "Node16", "Node48", "Node256")],
        )


class ChildSpansTest(unittest.TestCase):
    """The leaves below each child of a node."""

    def test_children_of_the_reference_tree(self) -> None:
        """In the tree of the reference keys the child 01 of the root spans the leaves 0 to 5 and its child 07 the
        leaf 6; in the node with the prefix 02 the child 03 spans the leaves 0 to 4 and 09 the leaf 5; each of the
        five children 04 to 08 of the Node16 spans one leaf.

        Would fail if a node with a prefix read the byte of its children at the row of the node above, or if a span
        ended at the first leaf of the next child.
        """
        placed: TreeLayout = layout(build_tree(K7))
        self.assertEqual(3, len(placed.nodes))
        self.assertEqual([(1, 0, 5), (7, 6, 6)], child_spans(placed.nodes[0], placed))
        self.assertEqual([(3, 0, 4), (9, 5, 5)], child_spans(placed.nodes[1], placed))
        self.assertEqual(
            [(4, 0, 0), (5, 1, 1), (6, 2, 2), (7, 3, 3), (8, 4, 4)],
            child_spans(placed.nodes[2], placed),
        )


def placed_node(
    node_type: str, children: int, prefix: bytes = b"", leaves: int = 0
) -> PlacedNode:
    """Returns a node of the given type with the given number of children (partial keys from 0) and the given
    prefix, above the given number of leaves (one per child if 0), as a layout places it.
    """
    return PlacedNode(
        start=b"",
        node_type=node_type,
        prefix=prefix,
        row=len(prefix),
        child_bytes=tuple(range(children)),
        first_leaf=0,
        last_leaf=(leaves or children) - 1,
    )


class NodeCaptionsTest(unittest.TestCase):
    """The captions of a node, from the full one to the shortest, and the one that fits into a width."""

    def test_captions_of_a_node_with_a_prefix(self) -> None:
        """A Node4 with two children and the prefix 0102 has the captions "Node4 2/4 prefix 0102", "Node4 0102",
        "Node4" and "N4", in this order.

        Would fail if the captions were not ordered from the longest to the shortest, if the full caption showed the
        capacity in place of the number of children, or if the prefix were written as a decimal number.
        """
        self.assertEqual(
            ["Node4 2/4 prefix 0102", "Node4 0102", "Node4", "N4"],
            node_captions(placed_node("Node4", 2, b"\x01\x02")),
        )

    def test_captions_of_a_node_without_a_prefix(self) -> None:
        """A Node4 with two children and no prefix has the captions "Node4 2/4", "Node4", "Node4" and "N4": nothing
        stands for the missing prefix.

        Would fail if a node without a prefix got the word "prefix" or a space at the end of its captions.
        """
        self.assertEqual(
            ["Node4 2/4", "Node4", "Node4", "N4"],
            node_captions(placed_node("Node4", 2)),
        )

    def test_captions_show_the_capacity_of_each_node_type(self) -> None:
        """A Node16 with 5 children, a Node48 with 17 and a Node256 with 49, each with the prefix 0a0b0c, show their
        capacities 16, 48 and 256 in the full and in the shortest caption.

        Would fail if the shortest caption were always "N4", or if the capacity of another node type were shown.
        """
        expected: dict[tuple[str, int], list[str]] = {
            ("Node16", 5): [
                "Node16 5/16 prefix 0a0b0c",
                "Node16 0a0b0c",
                "Node16",
                "N16",
            ],
            ("Node48", 17): [
                "Node48 17/48 prefix 0a0b0c",
                "Node48 0a0b0c",
                "Node48",
                "N48",
            ],
            ("Node256", 49): [
                "Node256 49/256 prefix 0a0b0c",
                "Node256 0a0b0c",
                "Node256",
                "N256",
            ],
        }
        for (node_type, children), captions in expected.items():
            with self.subTest(node_type=node_type):
                self.assertEqual(
                    captions,
                    node_captions(placed_node(node_type, children, b"\x0a\x0b\x0c")),
                )

    def test_widest_caption_that_fits(self) -> None:
        """A character of a caption counts 5.6 units. Of the captions of a Node4 with two children and the prefix
        0102, "Node4 2/4 prefix 0102" (21 characters) fits from a width of 117.6 on, "Node4 0102" (10) from 56 on,
        "Node4" (5) from 28 on and "N4" (2) from 11.2 on; a narrower node has no caption.

        Would fail if a caption that is exactly as wide as the node were rejected, if a caption wider than the node
        were chosen, or if a narrow node got the shortest caption although a longer one fits.
        """
        self.assertEqual(5.6, CAPTION_CHARACTER_WIDTH)
        node: PlacedNode = placed_node("Node4", 2, b"\x01\x02")
        # per width the caption that fits: each caption at its own width, and the next shorter one just below it:
        expected: list[tuple[float, str]] = [
            (1024.0, "Node4 2/4 prefix 0102"),
            (117.6, "Node4 2/4 prefix 0102"),
            (117.5, "Node4 0102"),
            (56.0, "Node4 0102"),
            (55.9, "Node4"),
            (28.0, "Node4"),
            (27.9, "N4"),
            (11.2, "N4"),
            (11.1, ""),
            (0.0, ""),
        ]
        for width, caption in expected:
            with self.subTest(width=width):
                self.assertEqual(caption, fitting_caption(node, width))

    def test_widest_caption_that_fits_without_a_prefix(self) -> None:
        """Of the captions of a Node4 with two children and no prefix, "Node4 2/4" (9 characters) fits from a width
        of 50.4 on; below that the node shows "Node4" down to a width of 28, then "N4".

        Would fail if a node without a prefix skipped its type as a caption, because its second and third caption
        are the same.
        """
        node: PlacedNode = placed_node("Node4", 2)
        expected: list[tuple[float, str]] = [
            (50.4, "Node4 2/4"),
            (50.3, "Node4"),
            (28.0, "Node4"),
            (27.9, "N4"),
        ]
        for width, caption in expected:
            with self.subTest(width=width):
                self.assertEqual(caption, fitting_caption(node, width))


class TreeSvgTest(unittest.TestCase):
    """The picture of a tree with the way of a lookup key."""

    def test_first_set_of_keys_is_the_reference(self) -> None:
        """The first set of keys the playground offers is named "splits and a growing node" and holds the seven
        reference keys of these tests in their order.

        Would fail if the set shown at the start changed, so that the hand-written numbers of these tests described
        another tree than the playground shows.
        """
        self.assertEqual("splits and a growing node", next(iter(PRESETS)))
        self.assertEqual(K7, parse_keys(PRESETS["splits and a growing node"]))

    def test_nodes_stand_in_the_rows_of_their_bytes(self) -> None:
        """The picture of the reference tree has three inner nodes and seven leaves; the nodes are captioned
        "Node4 2/4", "Node4 2/4 prefix 02" and "Node16 5/16" and stand in the rows 0, 2 and 3: the node with the
        prefix skips row 1.

        Would fail if a node stood in the row of its depth in the tree instead of the row of the byte it branches
        on, or if a caption showed the capacity in place of the number of children.
        """
        svg: str = tree_of(K7)
        nodes: list[ET.Element] = drawn(svg, "art-node")
        self.assertEqual(3, len(nodes))
        self.assertEqual(7, len(drawn(svg, "art-leaf")))

        # the captions, and the rows of the nodes:
        captions: list[str] = ["Node4 2/4", "Node4 2/4 prefix 02", "Node16 5/16"]
        self.assertEqual(captions, shown_captions(svg))
        self.assertEqual(captions, caption_titles(svg))
        self.assertEqual(
            [str(row_top(0)), str(row_top(2)), str(row_top(3))],
            [node.get("y") for node in nodes],
        )
        self.assertEqual({str(NODE_HEIGHT)}, {node.get("height", "") for node in nodes})

    def test_leaves_stand_in_the_order_of_their_keys(self) -> None:
        """The seven leaves stand in the row below byte 4, from the left in ascending order of their keys, not in
        the order of the inserts; each shows the eight hexadecimal digits of its key and has a title with the key as
        a decimal number.

        Would fail if the leaves stood in the order of the inserts (01020909 third), or if a leaf showed the key of
        its neighbour.
        """
        svg: str = tree_of(K7)
        leaves: list[ET.Element] = drawn(svg, "art-leaf")
        digits: list[str] = [
            "01020304",
            "01020305",
            "01020306",
            "01020307",
            "01020308",
            "01020909",
            "07000000",
        ]

        # the places: one row, and from the left 128 units each with a gap of 1 unit on both sides:
        self.assertEqual({str(row_top(4))}, {leaf.get("y", "") for leaf in leaves})
        self.assertEqual(
            [(65.0 + 128 * position, 191.0 + 128 * position) for position in range(7)],
            [(edges(leaf)[0], edges(leaf)[2]) for leaf in leaves],
        )

        # the keys: as text in the leaf, and with the decimal number in its title:
        self.assertEqual(digits, [key.text for key in drawn(svg, "art-key")])
        self.assertEqual(
            [f"{int(text, 16)} = {text}" for text in digits], titles(leaves)
        )
        self.assertEqual("16909060 = 01020304", titles(leaves)[0])

    def test_cells_are_labelled_with_the_bytes_of_the_children(self) -> None:
        """The cells of the three nodes are labelled 01 07, then 03 09, then 04 05 06 07 08, each label in the row of
        its node and at the centre of the leaves below its child: the label 01 at x = 448, the label 09 at x = 768.

        Would fail if a label showed the number of the child instead of its byte, lost its leading zero, or stood
        below another child.
        """
        svg: str = tree_of(K7)
        labels: list[ET.Element] = drawn(svg, "art-label")
        self.assertEqual(
            ["01", "07", "03", "09", "04", "05", "06", "07", "08"],
            [label.text for label in labels],
        )

        # the rows of the labels: inside the nodes of the rows 0, 2 and 3:
        rows: list[int] = [0] * 2 + [2] * 2 + [3] * 5
        for label, row in zip(labels, rows):
            self.assertLess(row_top(row), float(label.get("y", "")))
            self.assertLess(float(label.get("y", "")), row_top(row) + NODE_HEIGHT)

        # the centres: the leaves 0 to 5 for 01, the leaf 6 for 07, the leaves 0 to 4 for 03, the leaf 5 for 09:
        self.assertEqual(
            ["448.0", "896.0", "384.0", "768.0", "128.0"],
            [label.get("x") for label in labels[:5]],
        )

    def test_node_spans_the_leaves_below_it(self) -> None:
        """The root is as wide as all seven leaves, the node with the prefix 02 as the first six and the Node16 as
        the first five, each with a gap of 1 unit on both sides.

        Would fail if every node were as wide as the row, or if a node were as wide as the number of its children
        instead of the leaves below it.
        """
        nodes: list[ET.Element] = drawn(tree_of(K7), "art-node")
        for node, last in zip(nodes, (6, 5, 4)):
            with self.subTest(last=last):
                left, width = leaf_span(0, last, 7)
                self.assertEqual(f"{left + 1:.1f}", node.get("x"))
                self.assertEqual(f"{width - 2:.1f}", node.get("width"))

        # the same by hand: the root from 65 to 959, the Node16 from 65 to 703:
        self.assertEqual((65.0, 959.0), (edges(nodes[0])[0], edges(nodes[0])[2]))
        self.assertEqual((65.0, 703.0), (edges(nodes[2])[0], edges(nodes[2])[2]))

    def test_lines_lead_from_the_cells_to_the_children(self) -> None:
        """Every cell has a line from the lower edge of its node down to its child, at the centre of the cell: the
        line of the cell 01 of the root skips row 1 and ends above the caption of the node with the prefix, 14 units
        above that node, and the lines of the cells 07 and 09 lead past the rows below to their leaves.

        Would fail if a line ended in the next row although the child stands lower, or ran into the caption of the
        child.
        """
        lines: list[tuple[float, float, float, float]] = thin_lines(tree_of(K7))
        leaves_top: float = float(row_top(4))
        self.assertEqual(
            [
                # the root: to the node with the prefix 02 in row 2, and to the leaf of 07000000:
                (448.0, 40.0, 448.0, 154.0),
                (896.0, 40.0, 896.0, leaves_top),
                # the node with the prefix 02: to the Node16 in row 3, and to the leaf of 01020909:
                (384.0, 184.0, 384.0, 226.0),
                (768.0, 184.0, 768.0, leaves_top),
            ],
            lines[:4],
        )

        # the Node16: one line to each of its five leaves:
        self.assertEqual(
            [(x, 256.0, x, leaves_top) for x in (128.0, 256.0, 384.0, 512.0, 640.0)],
            lines[4:],
        )

    def test_every_cell_has_one_line_and_the_selected_cells_the_lines_of_the_way(
        self,
    ) -> None:
        """The three nodes of the reference tree have 2 + 2 + 5 = 9 cells, each with one line: for the lookup of
        0x01020305 the lines of the three selected cells have the class "art-way" and the other six the class
        "art-line"; without a lookup all nine have the class "art-line".

        Would fail if a selected cell had a line of each class, if a line of the way kept the class of the other
        lines, or if a line had no class, so that the page could not tell the way from the other lines.
        """
        # with the lookup: the way leads through the cells 01, 03 and 05, at the centres of the leaves below them:
        svg: str = tree_of(K7, 0x01020305)
        way: list[ET.Element] = drawn(svg, "art-way")
        self.assertEqual(3, len(way))
        self.assertEqual(
            ["M448.0 40L448.0 154", "M384.0 184L384.0 226", "M256.0 256L256.0 312"],
            [line.get("d") for line in way],
        )
        self.assertEqual({f"{SVG}path"}, {line.tag for line in way})

        # the other six cells: 07 of the root, 09 below it, and 04, 06, 07, 08 of the Node16:
        self.assertEqual(6, len(drawn(svg, "art-line")))
        self.assertEqual(
            [896.0, 768.0, 128.0, 384.0, 512.0, 640.0],
            [line[0] for line in thin_lines(svg)],
        )

        # without a lookup no line belongs to a way:
        self.assertEqual([], drawn(tree_of(K7), "art-way"))
        self.assertEqual(9, len(drawn(tree_of(K7), "art-line")))

    def test_dividers_stand_between_the_cells_of_a_node(self) -> None:
        """A node has a divider at the left edge of each of its cells but the first, as high as the node: the
        reference tree has 1 + 1 + 4 = 6 dividers, with and without a lookup, and the node of 49 cells has 48.

        Would fail if the first cell of a node had a divider as well, which doubles the left edge of the frame, or
        if a divider stood at the centre of a cell or reached below the node.
        """
        # the root: left of the cell 07; the node with the prefix 02: left of the cell 09; the Node16: left of the
        # cells 05 to 08. Each starts at the upper edge of its node and leads 16 units down:
        self.assertEqual(16, NODE_HEIGHT)
        expected: list[str] = [
            "M832.0 24v16",
            "M704.0 168v16",
            "M192.0 240v16",
            "M320.0 240v16",
            "M448.0 240v16",
            "M576.0 240v16",
        ]
        self.assertEqual(expected, dividers(tree_of(K7)))

        # a lookup colours cells and lines, but the dividers stay:
        self.assertEqual(expected, dividers(tree_of(K7, 0x01020305)))

        # one node of 49 cells, and a tree of one leaf without any node:
        self.assertEqual(48, len(dividers(tree_of(parse_keys(PRESETS[FORTY_NINE])))))
        self.assertEqual([], dividers(tree_of((66000,))))

    def test_rows_are_named(self) -> None:
        """The picture names its rows "byte 1" to "byte 4" and "leaves", with a square in the colour of the byte
        left of each of the four names, at the height of the nodes of the row.

        Would fail if the rows were counted from 0, or if a row had the colour of another byte.
        """
        svg: str = tree_of(K7)
        self.assertEqual(
            ["byte 1", "byte 2", "byte 3", "byte 4", "leaves"], plain_texts(svg)[:5]
        )

        # the squares are the rectangles of the picture without a class:
        squares: list[ET.Element] = [
            rectangle
            for rectangle in picture(svg).iter(f"{SVG}rect")
            if rectangle.get("class") is None
        ]
        self.assertEqual(
            [byte_colour(row, PICTURE_ALPHA) for row in range(4)],
            [square.get("fill") for square in squares],
        )
        for row, square in enumerate(squares):
            self.assertLessEqual(row_top(row), edges(square)[1])
            self.assertLessEqual(edges(square)[3], row_top(row) + NODE_HEIGHT)

    def test_picture_holds_all_its_rectangles(self) -> None:
        """The picture is 1096 units wide (the names of the rows, the rows and a margin on both sides) and 384 high
        (down to the leaves and a margin); every rectangle lies inside, for the reference tree and for a tree of 64
        leaves.

        Would fail if the width of the picture left out the space for the names of the rows, so that the leaves on
        the right were cut off, or if the height left out the row of the leaves.
        """
        self.assertEqual(1096, GUTTER + TREE_WIDTH + 2 * MARGIN)
        self.assertEqual(384, row_top(4) + LEAF_HEIGHT + MARGIN)
        for name, keys in (("reference", K7), ("64 leaves", tuple(range(64)))):
            with self.subTest(keys=name):
                svg: ET.Element = picture(tree_of(keys, keys[0]))
                self.assertEqual("0 0 1096 384", svg.get("viewBox"))

                # the nodes, the leaves, the selected cells and the squares of the rows:
                rectangles: list[ET.Element] = list(svg.iter(f"{SVG}rect"))
                self.assertGreater(len(rectangles), len(keys))
                for rectangle in rectangles:
                    left, top, right, bottom = edges(rectangle)
                    self.assertGreaterEqual(left, 0)
                    self.assertGreaterEqual(top, 0)
                    self.assertLessEqual(right, 1096)
                    self.assertLessEqual(bottom, 384)

    def test_way_of_a_stored_key(self) -> None:
        """For the lookup of 0x01020305 all three nodes and the leaf of 01020305 are framed, and one cell per node
        is coloured, in the colours of the bytes 1, 3 and 4 of the key: the node with the prefix branches on byte 3,
        so the colour of byte 2 is not used. The coloured cells are 01 of the root, 03 below it and 05 of the Node16.

        Would fail if the cells had the colours of the depth of their nodes (bytes 1, 2, 3), or if the coloured cell
        were not that of the child the lookup follows.
        """
        svg: str = tree_of(K7, 0x01020305)
        self.assertEqual(3, len(drawn(svg, "art-node", "art-path")))
        self.assertEqual(
            ["16909061 = 01020305"], titles(drawn(svg, "art-leaf", "art-path"))
        )

        # the coloured cells, from the root down:
        cells: list[ET.Element] = drawn(svg, "art-cell")
        self.assertEqual(
            [byte_colour(position, PICTURE_ALPHA) for position in (0, 2, 3)],
            [cell.get("fill") for cell in cells],
        )
        self.assertEqual(
            [str(row_top(0)), str(row_top(2)), str(row_top(3))],
            [cell.get("y") for cell in cells],
        )

        # their places: above the leaves 0 to 5, the leaves 0 to 4 and the leaf 1:
        self.assertEqual(
            [(65.0, 831.0), (65.0, 703.0), (193.0, 319.0)],
            [(edges(cell)[0], edges(cell)[2]) for cell in cells],
        )

        # the lines below the three cells have the colours of the cells:
        self.assertEqual(
            [cell.get("fill") for cell in cells],
            [line.get("stroke") for line in drawn(svg, "art-way")],
        )

    def test_way_that_ends_in_the_leaf_of_another_key(self) -> None:
        """For the lookup of 0x07000001 only the root is framed, its cell 07 has the colour of byte 1, and the leaf
        of 07000000 is framed: the lookup reaches this leaf, although it holds another key.

        Would fail if only the leaf of a found key were framed, so that the picture hid where the lookup compared
        the whole key.
        """
        svg: str = tree_of(K7, 0x07000001)
        self.assertEqual(
            [str(row_top(0))],
            [node.get("y") for node in drawn(svg, "art-node", "art-path")],
        )
        cells: list[ET.Element] = drawn(svg, "art-cell")
        self.assertEqual(
            [byte_colour(0, PICTURE_ALPHA)], [cell.get("fill") for cell in cells]
        )
        self.assertEqual((833.0, 959.0), (edges(cells[0])[0], edges(cells[0])[2]))
        self.assertEqual(
            ["117440512 = 07000000"], titles(drawn(svg, "art-leaf", "art-path"))
        )

    def test_way_that_ends_at_a_prefix(self) -> None:
        """For the lookup of 0x01030304 the root and the node with the prefix 02 are framed, only the cell 01 of the
        root is coloured, as the second node selects no child, and no leaf is framed.

        Would fail if the node whose prefix differs were not shown as visited, or if it coloured a cell.
        """
        svg: str = tree_of(K7, 0x01030304)
        self.assertEqual(
            [str(row_top(0)), str(row_top(2))],
            [node.get("y") for node in drawn(svg, "art-node", "art-path")],
        )
        self.assertEqual(
            [(byte_colour(0, PICTURE_ALPHA), str(row_top(0)))],
            [(cell.get("fill"), cell.get("y")) for cell in drawn(svg, "art-cell")],
        )
        self.assertEqual([], drawn(svg, "art-leaf", "art-path"))

    def test_way_that_ends_without_a_child(self) -> None:
        """For the lookup of 0x09000000 the root is framed, no cell is coloured, as the root has no child for 09,
        and no leaf is framed.

        Would fail if a byte without a child coloured the cell of a neighbouring child.
        """
        svg: str = tree_of(K7, 0x09000000)
        self.assertEqual(
            [str(row_top(0))],
            [node.get("y") for node in drawn(svg, "art-node", "art-path")],
        )
        self.assertEqual([], drawn(svg, "art-cell"))
        self.assertEqual([], drawn(svg, "art-leaf", "art-path"))

    def test_no_lookup(self) -> None:
        """Without a lookup the picture frames no node and no leaf and colours no cell, and has the same nodes and
        leaves as with one.

        Would fail if a picture without a way marked the root or the first leaf.
        """
        svg: str = tree_of(K7)
        self.assertEqual([], drawn(svg, "art-path"))
        self.assertEqual([], drawn(svg, "art-cell"))
        self.assertEqual(3, len(drawn(svg, "art-node")))
        self.assertEqual(7, len(drawn(svg, "art-leaf")))

    def test_empty_tree(self) -> None:
        """The picture of a tree without keys is a picture of the usual size with the names of the rows and no node,
        no leaf and no way, also with a lookup.

        Would fail if an empty tree gave no picture, a picture of height 0, or raised.
        """
        for key in (None, 5):
            with self.subTest(key=key):
                svg: str = tree_of((), key)
                self.assertEqual("0 0 1096 384", picture(svg).get("viewBox"))
                self.assertEqual(
                    ["byte 1", "byte 2", "byte 3", "byte 4", "leaves"], plain_texts(svg)
                )
                self.assertEqual([], drawn(svg, "art-node"))
                self.assertEqual([], drawn(svg, "art-leaf"))
                self.assertEqual([], drawn(svg, "art-path"))

    def test_one_key_is_a_leaf_without_a_node(self) -> None:
        """The tree of the one key 66000 is drawn as one leaf, 128 units wide at the left of the row of the leaves,
        and no inner node; the lookup of 66000 frames the leaf, the lookup of 66001 reaches it as well.

        Would fail if a leaf that is the root were drawn as a node, were as wide as the picture, or were not shown
        as reached.
        """
        svg: str = tree_of((66000,), 66000)
        leaves: list[ET.Element] = drawn(svg, "art-leaf")
        self.assertEqual([], drawn(svg, "art-node"))
        self.assertEqual([], drawn(svg, "art-caption"))
        self.assertEqual(["66000 = 000101d0"], titles(leaves))
        self.assertEqual((65.0, float(row_top(4)), 191.0, 376.0), edges(leaves[0]))

        # the leaf is the whole way of both lookups:
        self.assertEqual("art-leaf art-path", leaves[0].get("class"))
        self.assertEqual(
            1, len(drawn(tree_of((66000,), 66001), "art-leaf", "art-path"))
        )

    def test_49_keys_below_one_node(self) -> None:
        """The 49 keys 0a0b0c00 to 0a0b0c30 give one node, captioned "Node256 49/256 prefix 0a0b0c", in the row of
        byte 4, with 49 leaves below it and one cell per leaf, labelled 00 to 30 in hexadecimal digits.

        Would fail if a node with a prefix of three bytes stood in row 0, if the caption showed a Node48 for 49
        children, or if the narrow cells lost their labels.
        """
        keys: tuple[int, ...] = parse_keys(PRESETS[FORTY_NINE])
        self.assertEqual(49, len(keys))
        svg: str = tree_of(keys)

        # the one node, in the row of the last byte:
        self.assertEqual(["Node256 49/256 prefix 0a0b0c"], shown_captions(svg))
        self.assertEqual(["Node256 49/256 prefix 0a0b0c"], caption_titles(svg))
        self.assertEqual(
            [str(row_top(3))], [node.get("y") for node in drawn(svg, "art-node")]
        )

        # the leaves and the labels of their cells:
        self.assertEqual(49, len(drawn(svg, "art-leaf")))
        self.assertEqual(
            [f"{byte:02x}" for byte in range(49)],
            [label.text for label in drawn(svg, "art-label")],
        )
        self.assertEqual("30", drawn(svg, "art-label")[-1].text)

    def test_narrow_nodes_show_a_shorter_caption(self) -> None:
        """The 64 keys 00000000, 00000001, 01000000, 01000001, ... up to 1f000001 give a root and 32 nodes of two
        leaves each in the row of byte 4. Each of these nodes is 32 units wide (30 inside its frame), so that it shows
        "Node4" and keeps its full caption "Node4 2/4 prefix 0000" as its title; the root shows its full caption
        "Node48 32/48", which is its title as well.

        Would fail if a narrow node showed its full caption, which runs into the captions of its neighbours, if the
        title were shortened together with the caption, or if a wide node got a short caption.
        """
        keys: tuple[int, ...] = tuple(
            (a << 24) | b for a in range(32) for b in range(2)
        )
        svg: str = tree_of(keys)
        nodes: list[ET.Element] = drawn(svg, "art-node")
        self.assertEqual(33, len(nodes))

        # the root, as wide as the row of the leaves:
        self.assertEqual("Node48 32/48", shown_captions(svg)[0])
        self.assertEqual("Node48 32/48", caption_titles(svg)[0])
        self.assertEqual(str(row_top(0)), nodes[0].get("y"))

        # the 32 nodes of the last row, each above two leaves of 16 units:
        self.assertEqual({str(row_top(3))}, {node.get("y") for node in nodes[1:]})
        self.assertEqual({"30.0"}, {node.get("width") for node in nodes[1:]})
        self.assertEqual(["Node4"] * 32, shown_captions(svg)[1:])
        self.assertEqual(["Node4 2/4 prefix 0000"] * 32, caption_titles(svg)[1:])

    def test_no_caption_is_wider_than_its_node(self) -> None:
        """In the picture of each of the five sets of keys the playground offers, and of the 64 keys in 32 pairs,
        every node has one caption, no caption is wider than the frame of its node at 5.6 units per character, and
        every caption ends before the next caption of its row starts.

        Would fail if a caption were chosen by the width of another node or of the whole row, or if the captions of
        neighbouring nodes overlapped.
        """
        sets: dict[str, tuple[int, ...]] = {
            name: parse_keys(keys) for name, keys in PRESETS.items()
        }
        sets["32 pairs"] = tuple((a << 24) | b for a in range(32) for b in range(2))
        self.assertEqual(6, len(sets))
        for name, keys in sets.items():
            with self.subTest(keys=name):
                svg: str = tree_of(keys)
                captions: list[ET.Element] = drawn(svg, "art-caption")
                nodes: list[ET.Element] = drawn(svg, "art-node")
                self.assertEqual(len(nodes), len(captions))
                self.assertGreater(len(nodes), 0)

                # each caption against the frame of its node, which follows it in the picture:
                ends: dict[str, float] = {}
                for caption, node in zip(captions, nodes):
                    width: float = len(caption.text or "") * CAPTION_CHARACTER_WIDTH
                    self.assertLessEqual(width, float(node.get("width", "")))

                    # the captions of a row stand from the left to the right: this one starts after the last:
                    row: str = caption.get("y", "")
                    start: float = float(caption.get("x", ""))
                    self.assertGreaterEqual(start, ends.get(row, 0.0))
                    ends[row] = start + width


class SizesHtmlTest(unittest.TestCase):
    """The sizes of the tree and its variants as a table."""

    def test_sizes_of_the_reference_keys(self) -> None:
        """The table of the reference keys has one row per variant, in the order of the model. A Node4 has 52 bytes,
        a Node16 160 and a Node256 2,064: the adaptive radix tree has 2 Node4 and 1 Node16, 264 bytes; without path
        compression 3 Node4 and 1 Node16, 316 bytes; without lazy expansion 4 and 1, 368 bytes; without both 7 and
        1, 524 bytes; the trie on demand 8 Node256, 16,512 bytes; the trie in advance 16,843,009 Node256,
        34,763,970,576 bytes.

        Would fail if two rows or two columns were swapped, or if the column of the inner nodes showed the nodes of
        one type only.
        """
        table: str = sizes_html(sizes(K7))
        # the columns: the four types, the inner nodes and their bytes:
        self.assertIn(
            "<th>Node4</th><th>Node16</th><th>Node48</th><th>Node256</th><th>inner nodes</th><th>bytes</th>",
            table,
        )

        # the rows, in the order of the variants:
        self.assertEqual(
            list(VARIANTS), re.findall(r'<td class="art-text">([^<]*)</td>', table)
        )
        self.assertEqual(
            [
                (2, 1, 0, 0, 3, 264),
                (3, 1, 0, 0, 4, 316),
                (4, 1, 0, 0, 5, 368),
                (7, 1, 0, 0, 8, 524),
                (0, 0, 0, 8, 8, 16_512),
                IN_ADVANCE,
            ],
            size_rows(table),
        )

    def test_large_numbers_have_thousands_separators(self) -> None:
        """The table writes 16,512 bytes, 16,843,009 nodes and 34,763,970,576 bytes with a comma after every three
        digits.

        Would fail if the eleven digits of the bytes of the trie built in advance were written without separators.
        """
        table: str = sizes_html(sizes(K7))
        for number in ("16,512", "16,843,009", "34,763,970,576"):
            with self.subTest(number=number):
                self.assertIn(f"<td>{number}</td>", table)

    def test_sizes_without_keys(self) -> None:
        """Without keys every variant has no inner node and 0 bytes, but the trie built in advance, which has all
        its 16,843,009 nodes.

        Would fail if the table of an empty tree left out rows, or if the trie built in advance depended on the
        keys.
        """
        self.assertEqual(
            [(0, 0, 0, 0, 0, 0)] * 5 + [IN_ADVANCE], size_rows(sizes_html(sizes(())))
        )


class AdaptiveRadixTreePlaygroundTest(unittest.TestCase):
    """The playground's widgets, driven through the values of their controls."""

    def test_starts_with_the_first_set_of_keys_and_all_inserts(self) -> None:
        """The playground starts with the first set of keys, all seven inserted, and the lookup of 0x01020305: the
        slider goes up to 7 and stands at 7, the caption shows insert 7 of 7, the picture has three nodes and seven
        leaves with the way of the key, the view ends with "found", and there is no error.

        Would fail if the playground started with an empty view, with the slider at 0, or with other keys than its
        field shows.
        """
        playground: AdaptiveRadixTreePlayground = AdaptiveRadixTreePlayground()
        # the controls show the defaults:
        self.assertEqual("splits and a growing node", playground.preset.value)
        self.assertEqual([*PRESETS, OWN_KEYS], list(playground.preset.options))
        self.assertEqual(PRESETS["splits and a growing node"], playground.keys.value)
        self.assertEqual("0x01020305", DEFAULT_LOOKUP)
        self.assertEqual(DEFAULT_LOOKUP, playground.lookup_key.value)
        self.assertEqual(
            (0, 7, 7),
            (playground.inserts.min, playground.inserts.max, playground.inserts.value),
        )

        # the keys, their steps, the key looked up and the tree:
        self.assertEqual("", playground.error.value)
        self.assertEqual(K7, playground.stored)
        self.assertEqual(K7, tuple(step.key for step in playground.steps))
        self.assertEqual(0x01020305, playground.key)
        self.assertEqual(7, playground.tree.size())

        # the caption and the picture with the way of the key:
        self.assertIn("insert 7 of 7", playground.caption.value)
        self.assertIn("key 16909064 = 01020308", playground.caption.value)
        self.assertEqual(3, len(drawn(playground.view.value, "art-node", "art-path")))
        self.assertEqual(7, len(drawn(playground.view.value, "art-leaf")))
        self.assertIn(key_html(0x01020305), playground.view.value)
        self.assertIn("<b>found</b>", playground.view.value)

        # the sizes in the one table of the playground:
        self.assertEqual(1, playground.summary.value.count("<table>"))
        self.assertEqual((2, 1, 0, 0, 3, 264), size_rows(playground.summary.value)[0])

        # the notebook's widget holds the controls and the views:
        for part in (
            playground.preset,
            playground.keys,
            playground.lookup_key,
            playground.error,
            playground.inserts,
            playground.caption,
            playground.view,
            playground.summary,
        ):
            self.assertIn(part, playground.widget.children)

    def test_examples_end_with_the_entry_for_own_keys(self) -> None:
        """The dropdown offers the five examples in their order and, last, the entry "your own keys", which is no
        example itself; the field of the stored keys has one line, so that Enter applies its keys.

        Would fail if the entry for own keys were missing or stood before an example, if it had the name of an
        example, or if the field were a text area, in which Enter starts a new line.
        """
        playground: AdaptiveRadixTreePlayground = AdaptiveRadixTreePlayground()
        # the five examples and then the entry for own keys:
        self.assertEqual(
            (
                "splits and a growing node",
                SEVENTEEN,
                FORTY_NINE,
                "the numbers 0 to 63",
                "keys far apart",
                "your own keys",
            ),
            tuple(playground.preset.options),
        )
        self.assertEqual([*PRESETS, OWN_KEYS], list(playground.preset.options))
        self.assertNotIn(OWN_KEYS, PRESETS)

        # the field of the stored keys has one line, and nothing is being written into it:
        self.assertIsInstance(playground.keys, widgets.Text)
        self.assertFalse(playground.writing_example)

    def test_chosen_example_stays_selected(self) -> None:
        """Choosing each example, from the last to the first, keeps the dropdown on that example and shows its keys
        in the field and in the views, with all inserts.

        Would fail if the keys of an example, written into the field, counted as keys written by hand and switched
        the dropdown to the entry for own keys.
        """
        playground: AdaptiveRadixTreePlayground = AdaptiveRadixTreePlayground()
        # from the last example to the first, so that every choice changes the dropdown:
        for name in reversed(PRESETS):
            with self.subTest(preset=name):
                playground.preset.value = name
                keys: tuple[int, ...] = tuple(parse_keys(PRESETS[name]))

                # the dropdown stays, and the field and the views show the keys of the example:
                self.assertEqual(name, playground.preset.value)
                self.assertEqual(PRESETS[name], playground.keys.value)
                self.assertEqual(keys, playground.stored)
                self.assertEqual(
                    (len(keys), len(keys)),
                    (playground.inserts.max, playground.inserts.value),
                )
                self.assertEqual("", playground.error.value)
                self.assertFalse(playground.writing_example)

    def test_keys_written_by_hand_select_the_entry_for_own_keys(self) -> None:
        """With 2 of 7 inserts of the first example shown, writing the stored keys "1, 2, 3" switches the dropdown
        to the entry for own keys and shows all three inserts: three leaves, without an error.

        Would fail if the dropdown kept the name of an example whose keys the field no longer shows, or if keys
        written by hand started with a part of their inserts hidden.
        """
        playground: AdaptiveRadixTreePlayground = AdaptiveRadixTreePlayground()
        playground.inserts.value = 2
        # the keys written by hand: the dropdown names them as own keys:
        playground.keys.value = "1, 2, 3"
        self.assertEqual(OWN_KEYS, playground.preset.value)
        self.assertEqual("1, 2, 3", playground.keys.value)
        self.assertEqual("", playground.error.value)
        self.assertFalse(playground.writing_example)

        # all three inserts are shown:
        self.assertEqual((1, 2, 3), playground.stored)
        self.assertEqual((3, 3), (playground.inserts.max, playground.inserts.value))
        self.assertEqual(
            ["1 = 00000001", "2 = 00000002", "3 = 00000003"],
            titles(drawn(playground.view.value, "art-leaf")),
        )
        self.assertIn("insert 3 of 3", playground.caption.value)

    def test_first_example_chosen_again_after_own_keys_shows_its_keys(self) -> None:
        """After the stored keys of the first example were replaced by "1, 2, 3", choosing the first example in the
        dropdown writes its seven keys into the field again and shows all seven inserts, as at the start.

        Would fail if the dropdown still stood on the first example while the field shows own keys, so that
        choosing this example changed nothing.
        """
        playground: AdaptiveRadixTreePlayground = AdaptiveRadixTreePlayground()
        first: str = next(iter(PRESETS))
        start: tuple[str, str, str, tuple[int, ...], int] = shown(playground)
        self.assertEqual(first, playground.preset.value)
        # the keys written by hand replace those of the first example:
        playground.keys.value = "1, 2, 3"
        self.assertEqual(OWN_KEYS, playground.preset.value)
        self.assertEqual((1, 2, 3), playground.stored)

        # the first example, chosen again: its keys in the field, and the dropdown stays on it:
        playground.preset.value = first
        self.assertEqual(first, playground.preset.value)
        self.assertEqual(PRESETS[first], playground.keys.value)
        self.assertEqual("", playground.error.value)
        self.assertFalse(playground.writing_example)

        # all seven inserts, with the views of the start:
        self.assertEqual(K7, playground.stored)
        self.assertEqual((7, 7), (playground.inserts.max, playground.inserts.value))
        self.assertEqual(7, len(drawn(playground.view.value, "art-leaf")))
        self.assertIn("insert 7 of 7", playground.caption.value)
        self.assertEqual(start, shown(playground))

    def test_entry_for_own_keys_changes_nothing_but_the_dropdown(self) -> None:
        """With 3 of 7 inserts of the first example shown, choosing the entry for own keys in the dropdown leaves
        the field, the stored keys, the slider and the views as they are; the dropdown stays on the entry.

        Would fail if the entry for own keys were looked up among the examples, emptied the field, or showed all
        inserts again.
        """
        playground: AdaptiveRadixTreePlayground = AdaptiveRadixTreePlayground()
        playground.inserts.value = 3
        before: tuple[str, str, str, tuple[int, ...], int] = shown(playground)
        # the entry for own keys, chosen in the dropdown:
        playground.preset.value = OWN_KEYS
        self.assertEqual(OWN_KEYS, playground.preset.value)
        self.assertFalse(playground.writing_example)

        # the field, the keys, the slider and the views are those of the first example:
        self.assertEqual(PRESETS["splits and a growing node"], playground.keys.value)
        self.assertEqual("", playground.error.value)
        self.assertEqual(K7, playground.stored)
        self.assertEqual((7, 3), (playground.inserts.max, playground.inserts.value))
        self.assertEqual(before, shown(playground))

    def test_invalid_keys_written_by_hand_select_the_entry_for_own_keys(self) -> None:
        """With 3 of 7 inserts of the first example shown, writing the stored keys "1, x" switches the dropdown to
        the entry for own keys, shows the error line and keeps the view of the three inserts; choosing the first
        example then clears the error line and shows its seven inserts.

        Would fail if invalid keys left the dropdown on the example, so that this example could not be chosen to
        get its keys back, or if the error line stayed after an example was chosen.
        """
        playground: AdaptiveRadixTreePlayground = AdaptiveRadixTreePlayground()
        first: str = next(iter(PRESETS))
        playground.inserts.value = 3
        before: tuple[str, str, str, tuple[int, ...], int] = shown(playground)
        # the invalid keys: own keys in the dropdown, an error line, and the view as before:
        playground.keys.value = "1, x"
        self.assertEqual(OWN_KEYS, playground.preset.value)
        self.assertIn("&#x27;x&#x27; is not a key", playground.error.value)
        self.assertIn(LAST_VALID, playground.error.value)
        self.assertEqual(before, shown(playground))
        self.assertEqual((7, 3), (playground.inserts.max, playground.inserts.value))
        self.assertFalse(playground.writing_example)

        # the first example: its keys in the field, no error line, and all seven inserts:
        playground.preset.value = first
        self.assertEqual(first, playground.preset.value)
        self.assertEqual(PRESETS[first], playground.keys.value)
        self.assertEqual("", playground.error.value)
        self.assertEqual(K7, playground.stored)
        self.assertEqual((7, 7), (playground.inserts.max, playground.inserts.value))
        self.assertIn("insert 7 of 7", playground.caption.value)
        self.assertFalse(playground.writing_example)

    def test_slider_at_0_shows_the_empty_tree(self) -> None:
        """With the slider at 0 the caption says "0 of 7 inserts", the picture has no node and no leaf, the lookup
        ends in an empty tree, and the table shows no inner node but those of the trie built in advance.

        Would fail if the slider at 0 kept the picture of the last step, or showed the first insert.
        """
        playground: AdaptiveRadixTreePlayground = AdaptiveRadixTreePlayground()
        playground.inserts.value = 0
        # the caption and the empty picture:
        self.assertIn("0 of 7 inserts", playground.caption.value)
        self.assertIn("the tree is empty", playground.caption.value)
        self.assertEqual([], drawn(playground.view.value, "art-node"))
        self.assertEqual([], drawn(playground.view.value, "art-leaf"))
        self.assertEqual(0, playground.tree.size())

        # the lookup and the sizes of no keys; the stored keys stay:
        self.assertIn("the tree is empty: <b>not found</b>", playground.view.value)
        self.assertEqual(
            [(0, 0, 0, 0, 0, 0)] * 5 + [IN_ADVANCE],
            size_rows(playground.summary.value),
        )
        self.assertEqual(K7, playground.stored)

    def test_slider_steps_through_the_inserts(self) -> None:
        """With the slider at 1 to 7 the picture has as many leaves as inserts shown, the caption names the insert
        and its key, and the first row of the table counts the inner nodes of the picture: none after one insert,
        one Node4 after two, two Node4 after three, three Node4 after four to six, and two Node4 and one Node16
        after seven.

        Would fail if the picture, the caption or the sizes showed all stored keys instead of the keys inserted so
        far.
        """
        playground: AdaptiveRadixTreePlayground = AdaptiveRadixTreePlayground()
        # per number of inserts: the Node4 and the Node16 of the tree:
        expected: dict[int, tuple[int, int]] = {
            1: (0, 0),
            2: (1, 0),
            3: (2, 0),
            4: (3, 0),
            5: (3, 0),
            6: (3, 0),
            7: (2, 1),
        }
        for number, (node4, node16) in expected.items():
            with self.subTest(inserts=number):
                playground.inserts.value = number
                # the leaves and the nodes of the picture:
                self.assertEqual(number, len(drawn(playground.view.value, "art-leaf")))
                self.assertEqual(
                    node4 + node16, len(drawn(playground.view.value, "art-node"))
                )
                self.assertEqual(number, playground.tree.size())

                # the caption of this insert:
                key: int = K7[number - 1]
                self.assertIn(f"insert {number} of 7", playground.caption.value)
                self.assertIn(f"key {key} = {key:08x}", playground.caption.value)

                # the first row of the sizes: a Node4 has 52 bytes, a Node16 160:
                self.assertEqual(
                    (node4, node16, 0, 0, node4 + node16, 52 * node4 + 160 * node16),
                    size_rows(playground.summary.value)[0],
                )

    def test_second_insert_shows_a_node_with_a_long_prefix(self) -> None:
        """After two inserts the picture shows one node, captioned "Node4 2/4 prefix 010203", in the row of byte 4,
        and the caption says that a leaf was split; the lookup of 0x01020305, the key just inserted, is found.

        Would fail if the tree of a step were built from all keys, or if the node of two keys that differ in their
        last byte stood in row 0.
        """
        playground: AdaptiveRadixTreePlayground = AdaptiveRadixTreePlayground()
        playground.inserts.value = 2
        self.assertEqual(
            ["Node4 2/4 prefix 010203"], shown_captions(playground.view.value)
        )
        self.assertEqual(
            ["Node4 2/4 prefix 010203"], caption_titles(playground.view.value)
        )
        self.assertEqual(
            [str(row_top(3))],
            [node.get("y") for node in drawn(playground.view.value, "art-node")],
        )
        self.assertIn("prefix 010203", playground.caption.value)
        self.assertIn("<b>found</b>", playground.view.value)

    def test_new_lookup_key_keeps_the_inserts_shown(self) -> None:
        """With 3 of 7 inserts shown, looking up 0x01020909 keeps the slider at 3 and shows the way of the new key
        in the tree of three keys: found, with its leaf framed.

        Would fail if a new lookup key showed all inserts again, or if the view kept the way of the old key.
        """
        playground: AdaptiveRadixTreePlayground = AdaptiveRadixTreePlayground()
        playground.inserts.value = 3
        # the new key, at the same number of inserts:
        playground.lookup_key.value = "0x01020909"
        self.assertEqual(0x01020909, playground.key)
        self.assertEqual((7, 3), (playground.inserts.max, playground.inserts.value))
        self.assertEqual(3, len(drawn(playground.view.value, "art-leaf")))
        self.assertIn("insert 3 of 7", playground.caption.value)

        # the way of the new key:
        self.assertIn(key_html(0x01020909), playground.view.value)
        self.assertEqual(
            ["16910601 = 01020909"],
            titles(drawn(playground.view.value, "art-leaf", "art-path")),
        )
        self.assertIn("<b>found</b>", playground.view.value)

    def test_new_stored_keys_show_all_inserts(self) -> None:
        """With 3 of 7 inserts shown, storing five other keys sets the slider to 5 of 5 and shows five leaves;
        storing two keys while 5 are shown sets it to 2 of 2.

        Would fail if the slider kept its old value, so that new keys started with a part of their inserts hidden,
        or kept a value above its new maximum.
        """
        playground: AdaptiveRadixTreePlayground = AdaptiveRadixTreePlayground()
        playground.inserts.value = 3
        # more keys than inserts shown:
        playground.keys.value = "1, 2, 3, 4, 0x05"
        self.assertEqual((1, 2, 3, 4, 5), playground.stored)
        self.assertEqual((5, 5), (playground.inserts.max, playground.inserts.value))
        self.assertEqual(5, len(drawn(playground.view.value, "art-leaf")))
        self.assertIn("insert 5 of 5", playground.caption.value)
        self.assertEqual(
            ["Node16 5/16 prefix 000000"], shown_captions(playground.view.value)
        )
        self.assertEqual(
            ["Node16 5/16 prefix 000000"], caption_titles(playground.view.value)
        )

        # fewer keys than inserts shown:
        playground.keys.value = "9 1"
        self.assertEqual((2, 2), (playground.inserts.max, playground.inserts.value))
        self.assertEqual(
            ["1 = 00000001", "9 = 00000009"],
            titles(drawn(playground.view.value, "art-leaf")),
        )
        self.assertIn(
            "insert 2 of 2: key 1 = 00000001",
            re.sub(r"</?b>", "", playground.caption.value),
        )

    def test_set_of_17_keys_grows_a_node48(self) -> None:
        """Choosing the set of 17 keys writes its keys into the field and shows all 17 inserts: one node, captioned
        "Node48 17/48 prefix 0a0b0c"; one step back, the node is a full Node16.

        Would fail if a chosen set left the field or the slider at the old keys, or if the node grew one insert too
        early or too late.
        """
        playground: AdaptiveRadixTreePlayground = AdaptiveRadixTreePlayground()
        playground.inserts.value = 3
        playground.preset.value = SEVENTEEN
        # the field, the slider and the tree of the 17 keys:
        self.assertEqual(PRESETS[SEVENTEEN], playground.keys.value)
        self.assertEqual("", playground.error.value)
        self.assertEqual((17, 17), (playground.inserts.max, playground.inserts.value))
        self.assertEqual(
            ["Node48 17/48 prefix 0a0b0c"], shown_captions(playground.view.value)
        )
        self.assertEqual(
            ["Node48 17/48 prefix 0a0b0c"], caption_titles(playground.view.value)
        )
        self.assertEqual(17, len(drawn(playground.view.value, "art-leaf")))
        self.assertRegex(
            playground.caption.value, r"Node16 is full.*replaced by a Node48"
        )

        # one insert earlier the Node16 is full:
        playground.inserts.value = 16
        self.assertEqual(
            ["Node16 16/16 prefix 0a0b0c"], shown_captions(playground.view.value)
        )
        self.assertEqual(
            ["Node16 16/16 prefix 0a0b0c"], caption_titles(playground.view.value)
        )

    def test_set_of_49_keys_grows_a_node256(self) -> None:
        """Choosing the set of 49 keys shows all 49 inserts: one node, captioned "Node256 49/256 prefix 0a0b0c", and
        the first row of the table counts one Node256 of 2,064 bytes; one step back, the node is a full Node48.

        Would fail if the table of sizes kept the keys of the set shown before, or if a Node48 held 49 children.
        """
        playground: AdaptiveRadixTreePlayground = AdaptiveRadixTreePlayground()
        playground.preset.value = FORTY_NINE
        self.assertEqual((49, 49), (playground.inserts.max, playground.inserts.value))
        self.assertEqual(
            ["Node256 49/256 prefix 0a0b0c"], shown_captions(playground.view.value)
        )
        self.assertEqual(
            ["Node256 49/256 prefix 0a0b0c"], caption_titles(playground.view.value)
        )
        self.assertEqual((0, 0, 0, 1, 1, 2064), size_rows(playground.summary.value)[0])

        # one insert earlier the Node48 is full:
        playground.inserts.value = 48
        self.assertEqual(
            ["Node48 48/48 prefix 0a0b0c"], shown_captions(playground.view.value)
        )
        self.assertEqual(
            ["Node48 48/48 prefix 0a0b0c"], caption_titles(playground.view.value)
        )

    def test_every_set_of_keys_is_valid(self) -> None:
        """Each set of keys the playground offers is shown without an error, with all its inserts and one leaf per
        key: 7, 17, 49, 64 and 5 keys.

        Would fail if a set held more keys than the playground stores, a key written wrongly, or a key twice.
        """
        counts: list[int] = [7, 17, 49, 64, 5]
        self.assertEqual(len(counts), len(PRESETS))
        playground: AdaptiveRadixTreePlayground = AdaptiveRadixTreePlayground()
        for name, count in zip(PRESETS, counts):
            with self.subTest(preset=name):
                playground.preset.value = name
                self.assertEqual("", playground.error.value)
                self.assertEqual(count, len(parse_keys(PRESETS[name])))
                self.assertEqual(
                    (count, count), (playground.inserts.max, playground.inserts.value)
                )
                self.assertEqual(count, len(drawn(playground.view.value, "art-leaf")))

    def test_key_given_twice_is_inserted_once(self) -> None:
        """The stored keys "5, 5, 0x05, 9" give two inserts and a tree of two leaves, without an error.

        Would fail if a duplicate were rejected as invalid input, or got a step of its own on the slider.
        """
        playground: AdaptiveRadixTreePlayground = AdaptiveRadixTreePlayground()
        playground.keys.value = "5, 5, 0x05, 9"
        self.assertEqual("", playground.error.value)
        self.assertEqual((5, 9), playground.stored)
        self.assertEqual((2, 2), (playground.inserts.max, playground.inserts.value))
        self.assertEqual(2, len(drawn(playground.view.value, "art-leaf")))
        self.assertIn("insert 2 of 2", playground.caption.value)

    def test_invalid_input_shows_an_error_and_keeps_the_view(self) -> None:
        """Stored keys with a part that is no key, 65 distinct stored keys, a lookup key outside of the range and an
        empty lookup key each show a message that names the problem and says that the view shows the last valid
        input; the picture, the caption, the sizes, the stored keys, the key looked up and the slider stay as they
        are, and the next valid input clears the message.

        Would fail if invalid input emptied or half-updated the views, raised out of the observer, or if the message
        stayed after the input was corrected.
        """
        too_many: str = ", ".join(str(number) for number in range(65))
        # per case: the control to change, the invalid text, the message, and a valid text that follows:
        cases: list[tuple[str, str, str, str]] = [
            ("keys", "1, x", "&#x27;x&#x27; is not a key", "1, 2"),
            (
                "keys",
                too_many,
                "65 keys are too many: the playground stores at most 64",
                "1, 2",
            ),
            (
                "lookup_key",
                "0x100000000",
                "key 0x100000000 is not in the range 0 to 4294967295",
                "7",
            ),
            ("lookup_key", "", "enter a key to look up", "7"),
            ("lookup_key", "   ", "enter a key to look up", "7"),
        ]
        for control, invalid, message, valid in cases:
            with self.subTest(control=control, invalid=invalid[:12]):
                playground: AdaptiveRadixTreePlayground = AdaptiveRadixTreePlayground()
                before: tuple[str, str, str, tuple[int, ...], int] = shown(playground)

                # the invalid input: a message, and everything else as before:
                getattr(playground, control).value = invalid
                self.assertIn(message, playground.error.value)
                self.assertIn(LAST_VALID, playground.error.value)
                self.assertEqual(before, shown(playground))
                self.assertEqual(
                    (7, 7), (playground.inserts.max, playground.inserts.value)
                )
                self.assertEqual(7, playground.tree.size())

                # the valid input that follows: no message, and a new view:
                getattr(playground, control).value = valid
                self.assertEqual("", playground.error.value)
                self.assertNotEqual(before, shown(playground))

    def test_stored_keys_entered_during_an_invalid_lookup_key_show_all_inserts(
        self,
    ) -> None:
        """With 7 of 7 inserts shown and an empty lookup key, choosing the set of 17 keys keeps the error line and
        the view of the seven keys; entering the lookup key 5 then shows all 17 inserts of the new keys.

        Would fail if stored keys that were entered while the lookup key was invalid kept the old number of inserts
        shown, 7 of 17, when the lookup key is corrected.
        """
        playground: AdaptiveRadixTreePlayground = AdaptiveRadixTreePlayground()
        self.assertEqual((7, 7), (playground.inserts.max, playground.inserts.value))
        # the empty lookup key: an error line:
        playground.lookup_key.value = ""
        self.assertIn("enter a key to look up", playground.error.value)

        # the set of 17 keys: the error stays, and the views keep the seven keys:
        playground.preset.value = SEVENTEEN
        self.assertEqual(PRESETS[SEVENTEEN], playground.keys.value)
        self.assertIn("enter a key to look up", playground.error.value)
        self.assertEqual(K7, playground.stored)
        self.assertEqual((7, 7), (playground.inserts.max, playground.inserts.value))

        # the valid lookup key: no error, and all inserts of the 17 keys:
        playground.lookup_key.value = "5"
        self.assertEqual("", playground.error.value)
        self.assertEqual(5, playground.key)
        self.assertEqual((17, 17), (playground.inserts.max, playground.inserts.value))
        self.assertEqual(17, len(drawn(playground.view.value, "art-leaf")))
        self.assertIn("insert 17 of 17", playground.caption.value)

    def test_corrected_lookup_key_keeps_the_inserts_shown(self) -> None:
        """With 3 of 7 inserts shown, an empty lookup key and then the lookup key 5, with the stored keys unchanged,
        keep the slider at 3 of 7.

        Would fail if every valid input after an error line showed all inserts, also if the stored keys are those
        the views show.
        """
        playground: AdaptiveRadixTreePlayground = AdaptiveRadixTreePlayground()
        playground.inserts.value = 3
        # the invalid and then the valid lookup key:
        playground.lookup_key.value = ""
        self.assertIn(LAST_VALID, playground.error.value)
        playground.lookup_key.value = "5"
        self.assertEqual("", playground.error.value)
        self.assertEqual((7, 3), (playground.inserts.max, playground.inserts.value))
        self.assertIn("insert 3 of 7", playground.caption.value)

    def test_slider_moves_during_invalid_input(self) -> None:
        """While the stored keys are invalid, moving the slider to 2 shows the tree of the first two of the last
        valid keys, and the message stays.

        Would fail if the slider stepped through the invalid text of the field, or cleared the message although the
        input is still invalid.
        """
        playground: AdaptiveRadixTreePlayground = AdaptiveRadixTreePlayground()
        playground.keys.value = "1, x"
        playground.inserts.value = 2
        self.assertIn(LAST_VALID, playground.error.value)
        self.assertEqual(K7, playground.stored)
        self.assertIn("insert 2 of 7", playground.caption.value)
        self.assertEqual(
            ["16909060 = 01020304", "16909061 = 01020305"],
            titles(drawn(playground.view.value, "art-leaf")),
        )

    def test_no_stored_keys(self) -> None:
        """An empty text of stored keys is valid: the slider goes up to 0, the caption says "0 of 0 inserts", the
        picture has no node and no leaf, and the lookup ends in an empty tree.

        Would fail if an empty list of keys were treated as invalid input, or if the view kept the keys stored
        before.
        """
        playground: AdaptiveRadixTreePlayground = AdaptiveRadixTreePlayground()
        playground.keys.value = ""
        # no error, and nothing to step through:
        self.assertEqual("", playground.error.value)
        self.assertEqual((), playground.stored)
        self.assertEqual((0, 0), (playground.inserts.max, playground.inserts.value))
        self.assertIn("0 of 0 inserts", playground.caption.value)

        # the empty picture, the lookup and the sizes:
        self.assertEqual([], drawn(playground.view.value, "art-node"))
        self.assertEqual([], drawn(playground.view.value, "art-leaf"))
        self.assertIn("the tree is empty: <b>not found</b>", playground.view.value)
        self.assertEqual(
            [(0, 0, 0, 0, 0, 0)] * 5 + [IN_ADVANCE],
            size_rows(playground.summary.value),
        )

    def test_appended_keys_do_not_change_an_earlier_step(self) -> None:
        """The picture, the caption and the sizes at 3 inserts are the same before and after two keys are appended
        to the stored keys; only the number of all inserts in the caption grows from 7 to 9.

        Would fail if the tree of a step depended on keys inserted later, e.g. if every step showed the tree of all
        keys with some leaves left out.
        """
        playground: AdaptiveRadixTreePlayground = AdaptiveRadixTreePlayground()
        # the third step of the seven keys:
        playground.inserts.value = 3
        view: str = playground.view.value
        caption: str = playground.caption.value
        summary: str = playground.summary.value
        self.assertEqual(3, len(drawn(view, "art-leaf")))

        # two more keys, of which one lies below the node of the third step: all nine inserts are shown:
        playground.keys.value = playground.keys.value + ", 0x01020a00, 0xff000000"
        self.assertEqual((9, 9), (playground.inserts.max, playground.inserts.value))
        self.assertNotEqual(view, playground.view.value)

        # back at the third step: the same tree, way and sizes:
        playground.inserts.value = 3
        self.assertEqual(view, playground.view.value)
        self.assertEqual(summary, playground.summary.value)
        self.assertEqual(
            caption.replace("insert 3 of 7", "insert 3 of 9"), playground.caption.value
        )

    def test_boxes_start_with_their_titles(self) -> None:
        """The box of the caption starts with the title "Last insert" and the box of the view with the title
        "Lookup in the tree shown", each an element of the class ``art-title``, for which the style of
        the playground has a rule; this holds with all inserts shown and with none.

        Would fail if the two titles were swapped or missing in one of the boxes, if a title stood below the
        content of its box, or if the titles had a class the style does not know.
        """
        self.assertEqual('<div class="art-title">Last insert</div>', INSERT_TITLE)
        self.assertEqual(
            '<div class="art-title">Lookup in the tree shown</div>',
            LOOKUP_TITLE,
        )
        playground: AdaptiveRadixTreePlayground = AdaptiveRadixTreePlayground()
        for inserts in (7, 0):
            with self.subTest(inserts=inserts):
                playground.inserts.value = inserts
                # each box starts with its own title and holds no other:
                self.assertTrue(
                    playground.caption.value.startswith(
                        '<div class="art-box"><div class="art-title">Last insert</div><div><b>'
                    )
                )
                self.assertTrue(
                    playground.view.value.startswith(
                        '<div class="art-box"><div class="art-title">Lookup in the tree shown</div>'
                        "<div>key 16909061 = "
                    )
                )
                self.assertEqual(1, playground.caption.value.count("art-title"))
                self.assertEqual(1, playground.view.value.count("art-title"))

        # the style of the playground, the first part of its widget, has a rule for the titles; the table of the
        # sizes has no title:
        self.assertIn("div.art-box .art-title {", BOX_STYLE)
        self.assertEqual(BOX_STYLE, playground.widget.children[0].value)
        self.assertNotIn("art-title", playground.summary.value)

    def test_view_shows_the_steps_of_the_lookup_between_the_picture_and_the_outcome(
        self,
    ) -> None:
        """At the start the box of the view holds, in this order: its title, the bytes of the key 0x01020305, the
        picture, the list of the four steps of the lookup, and the line that says that the key is found.

        Would fail if the list of steps stood above the picture or below the outcome, or if the view showed the
        events of the last insert in place of the steps of the lookup.
        """
        playground: AdaptiveRadixTreePlayground = AdaptiveRadixTreePlayground()
        view: str = playground.view.value
        # the parts of the box follow one another without anything between them:
        self.assertTrue(view.startswith(f'<div class="art-box">{LOOKUP_TITLE}'))
        for joint in (
            LOOKUP_TITLE + key_html(0x01020305) + "<svg ",
            '</svg><ol style="margin:0"><li>',
            "</li></ol><div>lookup of 16909061 = 01020305: the leaf holds the key: <b>found</b></div></div>",
        ):
            with self.subTest(joint=joint):
                self.assertEqual(1, view.count(joint))
        self.assertTrue(view.endswith("<b>found</b></div></div>"))

        # the list: the three nodes and the leaf on the way of the key:
        self.assertEqual(
            [
                ROOT_ITEM,
                PREFIX_ITEM,
                "byte 4 of the key (05) selects a child of the Node16",
                "a leaf is reached; it holds 01020305, and the lookup compares the whole key with it",
            ],
            list_items(view),
        )

    def test_steps_of_the_lookup_follow_the_inserts_shown(self) -> None:
        """The key 0x01020305 looked up at the start is the second key inserted: with one insert shown, the list
        has one item, the leaf that holds 01020304, and the outcome says that the leaf holds another key; with two
        inserts shown the key is found after one node with the prefix 010203; with no insert shown there is no list
        and the outcome says that the tree is empty.

        Would fail if the list showed the steps of the lookup in the tree of all keys whatever the slider selects,
        or if an empty tree showed an empty list.
        """
        playground: AdaptiveRadixTreePlayground = AdaptiveRadixTreePlayground()
        # one insert: the tree is the leaf of the first key:
        playground.inserts.value = 1
        self.assertEqual(
            [
                "a leaf is reached; it holds 01020304, and the lookup compares the whole key with it"
            ],
            list_items(playground.view.value),
        )
        self.assertIn(
            "the leaf holds 01020304, another key: <b>not found</b>",
            playground.view.value,
        )

        # two inserts: one Node4 with the prefix of three bytes, and the leaf of the key:
        playground.inserts.value = 2
        self.assertEqual(
            [
                "the key continues with the prefix 010203 of the Node4, and byte 4 of the key (05) selects a child "
                "of this node",
                "a leaf is reached; it holds 01020305, and the lookup compares the whole key with it",
            ],
            list_items(playground.view.value),
        )
        self.assertIn("<b>found</b>", playground.view.value)

        # no insert: no list, and the picture is followed by the outcome:
        playground.inserts.value = 0
        self.assertNotIn("<ol", playground.view.value)
        self.assertNotIn("<li>", playground.view.value)
        self.assertIn(
            "</svg><div>lookup of 16909061 = 01020305: the tree is empty: <b>not found</b></div>",
            playground.view.value,
        )

    def test_new_lookup_key_changes_the_steps_of_the_lookup(self) -> None:
        """With all seven inserts shown, the lookup key 0x09000000 replaces the four steps of the start by one: byte
        1 (09) has no child in the root; the lookup key 0x07000001 then shows two, a node and the leaf of 07000000.

        Would fail if the list kept the steps of the key looked up before, or if the list were built for the key
        of the last insert.
        """
        playground: AdaptiveRadixTreePlayground = AdaptiveRadixTreePlayground()
        self.assertEqual(4, len(list_items(playground.view.value)))
        # a key whose first byte has no child in the root:
        playground.lookup_key.value = "0x09000000"
        self.assertEqual(7, playground.inserts.value)
        self.assertEqual(
            ["byte 1 of the key (09) has no child in the Node4: the lookup ends here"],
            list_items(playground.view.value),
        )

        # a key that reaches the leaf of another key:
        playground.lookup_key.value = "0x07000001"
        self.assertEqual(
            [
                "byte 1 of the key (07) selects a child of the Node4",
                "a leaf is reached; it holds 07000000, and the lookup compares the whole key with it",
            ],
            list_items(playground.view.value),
        )


# the partial keys of the example of the paper, in the order in which their children are added:
PAPER: tuple[int, ...] = (2, 0, 3, 255)
# 49 partial keys in no particular order: every 37th byte. The first 17 in hexadecimal digits: 00, 25, 4a, 6f, 94,
# b9, de, 03, 28, 4d, 72, 97, bc, e1, 06, 2b and, as the 17th, 50:
EVERY_37TH: tuple[int, ...] = tuple(37 * number % 256 for number in range(49))
# the pointers of the Node48 of the first 17 of these bytes: the 16 of the Node16 it replaced, sorted, and then 50:
POINTERS_OF_17: list[str] = [
    "→00",
    "→03",
    "→06",
    "→25",
    "→28",
    "→2b",
    "→4a",
    "→4d",
    "→6f",
    "→72",
    "→94",
    "→97",
    "→b9",
    "→bc",
    "→de",
    "→e1",
    "→50",
]
# the classes of the entries of the three kinds of arrays of the node view:
ARRAYS: tuple[str, ...] = ("art-keys", "art-index", "art-pointers")
# the names of the examples of the node view, each with the type and the number of children its name promises:
NODE_EXAMPLES: tuple[tuple[str, str, int], ...] = (
    ("4 children: the example of the paper", "Node4", 4),
    ("5 children: a Node16", "Node16", 5),
    ("16 children: a full Node16", "Node16", 16),
    ("17 children: a Node48", "Node48", 17),
    ("48 children: a full Node48", "Node48", 48),
    ("49 children: a Node256", "Node256", 49),
)


def entry_fills(view: str, css_class: str) -> list[str]:
    """Returns the background of each entry of an array of the node view in the given HTML, in the order of the
    array: a colour, or "none" for an entry without a background."""
    return [entry.get("fill", "") for entry in drawn(view, css_class)]


def entry_labels(view: str, css_class: str) -> list[str]:
    """Returns the label of each entry of an array of the node view in the given HTML, in the order of the array:
    the text that is centred in the entry, or "" for an entry without a text."""
    # the centred texts of the picture, each with the point it is anchored at:
    centred: list[tuple[float, float, str]] = [
        (float(text.get("x", "")), float(text.get("y", "")), text.text or "")
        for text in picture(view).iter(f"{SVG}text")
        if text.get("text-anchor") == "middle"
    ]
    labels: list[str] = []
    for entry in drawn(view, css_class):
        left, top, right, bottom = edges(entry)
        inside: list[str] = [
            label for x, y, label in centred if left < x < right and top < y < bottom
        ]
        if len(inside) > 1:
            raise AssertionError(f"{len(inside)} texts in one entry: {inside}")
        labels.append(inside[0] if inside else "")
    return labels


def line_starts(view: str) -> list[str]:
    """Returns the texts left of the lines of the arrays of the node view in the given HTML, in the order of the
    picture: the texts that end at their anchor."""
    return [
        text.text or ""
        for text in picture(view).iter(f"{SVG}text")
        if text.get("text-anchor") == "end"
    ]


def positions_with(fills: list[str], colour: str) -> list[int]:
    """Returns the positions of the entries that have the given background."""
    return [position for position, fill in enumerate(fills) if fill == colour]


def node_shown(
    playground: NodeLayoutPlayground,
) -> tuple[str, tuple[int, ...], int | None, int, int]:
    """Returns what the node view shows: the view, the partial keys, the byte looked up, and the largest and the
    current number of children added."""
    return (
        playground.view.value,
        playground.bytes,
        playground.lookup,
        playground.added.max,
        playground.added.value,
    )


class NodeViewConstantsTest(unittest.TestCase):
    """The fixed values of the node view."""

    def test_colours_differ_and_an_array_of_256_entries_has_4_lines(self) -> None:
        """The backgrounds of an entry in use, of an entry a lookup reads and of an entry a lookup passes by are
        three different colours, a line of an array holds 64 entries, and the view starts with the lookup of 03 in
        the example of the paper, whose text is "02, 00, 03, ff".

        Would fail if two of the colours were the same, which makes every check of a colour in this module say
        nothing, or if a number written by hand in this module no longer fitted the constants.
        """
        self.assertEqual(3, len({USED_COLOUR, READ_COLOUR, PASSED_COLOUR}))
        self.assertNotIn("none", (USED_COLOUR, READ_COLOUR, PASSED_COLOUR))
        self.assertEqual(64, ENTRIES_PER_LINE)
        self.assertEqual("03", DEFAULT_NODE_LOOKUP)
        self.assertEqual("02, 00, 03, ff", next(iter(NODE_PRESETS.values())))


class ParseBytesTest(unittest.TestCase):
    """Partial keys read from text."""

    def test_bytes_of_one_or_two_hexadecimal_digits(self) -> None:
        """The text "02, 00, 03, ff" is read as 2, 0, 3, 255 in the order of the text; one digit, capital digits,
        and spaces instead of commas are read as well.

        Would fail if the bytes were read as decimal numbers, sorted, or if a single digit or a capital digit were
        rejected.
        """
        self.assertEqual((2, 0, 3, 255), parse_bytes("02, 00, 03, ff"))
        self.assertEqual((10,), parse_bytes("a"))
        self.assertEqual((255,), parse_bytes("FF"))
        self.assertEqual((16, 9, 171), parse_bytes("  10 9,Ab ,"))

    def test_text_without_bytes_is_an_empty_list(self) -> None:
        """An empty text, spaces and commas alone give no bytes.

        Would fail if an empty text were reported as an invalid byte.
        """
        self.assertEqual((), parse_bytes(""))
        self.assertEqual((), parse_bytes("  "))
        self.assertEqual((), parse_bytes(" , ,"))

    def test_duplicates_are_kept(self) -> None:
        """The text "05, 5, 05, 09" is read as 5, 5, 5, 9: the list keeps a byte given several times.

        Would fail if reading the text removed duplicates, which is the task of the node that is built from it.
        """
        self.assertEqual((5, 5, 5, 9), parse_bytes("05, 5, 05, 09"))

    def test_invalid_part_is_named(self) -> None:
        """Three digits, the prefix 0x, letters that are no hexadecimal digits, a digit followed by such a letter,
        and a sign each raise a ValueError whose message names the part in quotes, also behind valid bytes.

        Would fail if 100 were read as a number above 255, if Python's int read "0x0a" or "-1", if only the first
        character of a part were checked, or if the message did not say which part is wrong.
        """
        for part in ("100", "0x0a", "zz", "1g", "g1", "-1", "0_1"):
            with self.subTest(part=part):
                with self.assertRaisesRegex(ValueError, f"^'{part}' is not a byte"):
                    parse_bytes(part)
                with self.assertRaisesRegex(ValueError, f"^'{part}' is not a byte"):
                    parse_bytes(f"02, ff {part}, 03")

    def test_pattern_of_a_byte_covers_the_whole_text(self) -> None:
        """The pattern of a byte matches one or two hexadecimal digits as a whole text, and neither no digit nor
        three.

        Would fail if the pattern allowed an empty text or a third digit.
        """
        for text in ("0", "f", "00", "Ff"):
            with self.subTest(text=text):
                self.assertIsNotNone(BYTE_PATTERN.fullmatch(text))
        for text in ("", "000", "0g"):
            with self.subTest(text=text):
                self.assertIsNone(BYTE_PATTERN.fullmatch(text))


class ParseLookupByteTest(unittest.TestCase):
    """The byte to look up in the node view, read from text."""

    def test_one_byte_of_one_or_two_hexadecimal_digits(self) -> None:
        """The text "03" is read as 3, " ff " with spaces around it as 255, the single digit "a" as 10, and capital
        digits as well; "00" is the byte 0, not an empty field.

        Would fail if the byte were read as a decimal number, if the spaces around it or a single digit were
        rejected, or if the byte 0 were taken for no byte.
        """
        expected: dict[str, int] = {
            "03": 3,
            " ff ": 255,
            "a": 10,
            "FF": 255,
            "10": 16,
            "00": 0,
        }
        for text, byte in expected.items():
            with self.subTest(text=text):
                self.assertEqual(byte, parse_lookup_byte(text))

    def test_empty_text_is_no_byte(self) -> None:
        """An empty text and a text of spaces alone give None, which stands for no lookup.

        Would fail if an empty field were reported as an invalid byte, or read as the byte 0.
        """
        self.assertIsNone(parse_lookup_byte(""))
        self.assertIsNone(parse_lookup_byte("  "))

    def test_text_that_is_not_one_byte_is_named(self) -> None:
        """Two bytes, a byte followed by a comma, a comma alone, letters that are no hexadecimal digits, three
        digits and the prefix 0x each raise a ValueError whose message names the whole text in quotes and says how
        to write a byte.

        Would fail if the first of two bytes were looked up, if a comma were dropped as in a list of partial keys,
        so that "," counted as an empty field, if 100 were read as a number above 255, or if Python's int read
        "0x03".
        """
        for text in ("02 03", "03,", ",", "zz", "100", "0x03"):
            with self.subTest(text=text):
                with self.assertRaises(ValueError) as raised:
                    parse_lookup_byte(text)
                self.assertEqual(
                    f"'{text}' is not a byte: write one or two hexadecimal digits, e.g. 0a or ff",
                    str(raised.exception),
                )


class NodeBytesTextTest(unittest.TestCase):
    """The size of a node as a sum."""

    def test_sum_of_each_node_type(self) -> None:
        """A Node4 has 16 + 4 + 4 · 8 = 52 bytes, a Node16 16 + 16 + 16 · 8 = 160, a Node48 16 + 256 + 48 · 8 = 656
        and a Node256 16 + 256 · 8 = 2064, whether the node is full or not.

        Would fail if the Node48 counted 48 bytes for its child index instead of 256, if the Node256 counted key
        bytes, or if the sum depended on the number of children instead of the capacity.
        """
        # per number of children the sum of the type of its node:
        expected: list[tuple[int, str]] = [
            (0, "16 + 4 + 4 · 8 = 52 bytes"),
            (4, "16 + 4 + 4 · 8 = 52 bytes"),
            (5, "16 + 16 + 16 · 8 = 160 bytes"),
            (17, "16 + 256 + 48 · 8 = 656 bytes"),
            (49, "16 + 256 · 8 = 2064 bytes"),
        ]
        for children, text in expected:
            with self.subTest(children=children):
                self.assertEqual(
                    text, node_bytes_text(build_node(EVERY_37TH[:children]))
                )


class ArraySvgTest(unittest.TestCase):
    """The picture of one array of a node."""

    def test_entries_in_lines_with_their_labels_and_backgrounds(self) -> None:
        """Five entries with two per line stand in three lines below the name of the array: each line starts with
        its first position, 00, 02, 04, an entry has its label and its background, an entry without a background is
        not filled, and the array ends 6 units below its last line.

        Would fail if the entries stood in one line, if a label or a background belonged to another entry, or if
        the next array started inside this one.
        """
        array, below = array_svg(
            "name of the array",
            ["a", "", "c", "d", ""],
            [USED_COLOUR, None, READ_COLOUR, None, PASSED_COLOUR],
            100,
            "art-keys",
            2,
        )
        view: str = f'<svg xmlns="http://www.w3.org/2000/svg">{array}</svg>'
        # the name, the labels and the backgrounds of the entries, and the first position of each line:
        self.assertIn("name of the array", plain_texts(view))
        self.assertEqual(["a", "", "c", "d", ""], entry_labels(view, "art-keys"))
        self.assertEqual(
            [USED_COLOUR, "none", READ_COLOUR, "none", PASSED_COLOUR],
            entry_fills(view, "art-keys"),
        )
        self.assertEqual(["00", "02", "04"], line_starts(view))

        # three lines of entries below the name; an entry is no wider than the widest entry:
        top: int = 100 + ARRAY_NAME_HEIGHT
        self.assertEqual(
            [
                (ARRAY_GUTTER, top),
                (ARRAY_GUTTER + MAX_ENTRY_WIDTH, top),
                (ARRAY_GUTTER, top + ENTRY_HEIGHT),
                (ARRAY_GUTTER + MAX_ENTRY_WIDTH, top + ENTRY_HEIGHT),
                (ARRAY_GUTTER, top + 2 * ENTRY_HEIGHT),
            ],
            [edges(entry)[:2] for entry in drawn(view, "art-keys")],
        )
        self.assertEqual(top + 3 * ENTRY_HEIGHT + 6, below)

    def test_array_of_one_line_names_no_position_at_its_left(self) -> None:
        """Four entries with four per line stand in one line without a position at its left.

        Would fail if an array of a single line were labelled with 00, which says nothing.
        """
        array, below = array_svg(
            "keys", ["00", "02", "", ""], [None] * 4, 4, "art-keys", 4
        )
        view: str = f'<svg xmlns="http://www.w3.org/2000/svg">{array}</svg>'

        self.assertEqual([], line_starts(view))
        self.assertEqual(
            {4.0 + ARRAY_NAME_HEIGHT},
            {edges(entry)[1] for entry in drawn(view, "art-keys")},
        )
        self.assertEqual(4 + ARRAY_NAME_HEIGHT + ENTRY_HEIGHT + 6, below)


class ChildLabelTest(unittest.TestCase):
    """The text of a pointer of the node view."""

    def test_arrow_and_the_byte_of_the_leaf(self) -> None:
        """The pointer to the leaf of the byte ff reads "→ff", to the leaf of 0 "→00", and a pointer that is not in
        use has no text.

        Would fail if the byte were written as a decimal number or without its leading zero, or if an unused
        pointer got a text, which would count it as in use.
        """
        self.assertEqual("→ff", child_label(Leaf(b"\xff", 255)))
        self.assertEqual("→00", child_label(Leaf(b"\x00", 0)))
        self.assertEqual("", child_label(None))

    def test_inner_node_as_a_child_is_rejected(self) -> None:
        """A child that is an inner node raises an AssertionError, as the children of the node view are leaves.

        Would fail if an inner node, which has no key, were given a label.
        """
        with self.assertRaises(AssertionError):
            child_label(Node4[int]())


class NodeLayoutSvgTest(unittest.TestCase):
    """The picture of the arrays of one inner node."""

    def test_node4_of_the_example_of_the_paper(self) -> None:
        """The Node4 of 2, 0, 3, 255 has four key bytes 00, 02, 03, ff and four pointers →00, →02, →03, →ff at the
        same positions, all with the background of an entry in use, and no child index; without a lookup no entry
        has a colour of the lookup.

        Would fail if the key bytes stood in the order in which they were added, if a pointer stood at another
        position than its key byte, or if a lookup were marked although none was asked for.
        """
        view: str = node_layout_svg(build_node(PAPER))
        # the two arrays at the same positions:
        self.assertEqual(["00", "02", "03", "ff"], entry_labels(view, "art-keys"))
        self.assertEqual(
            ["→00", "→02", "→03", "→ff"], entry_labels(view, "art-pointers")
        )
        self.assertEqual([], drawn(view, "art-index"))

        # every entry is in use, and none is read:
        self.assertEqual([USED_COLOUR] * 4, entry_fills(view, "art-keys"))
        self.assertEqual([USED_COLOUR] * 4, entry_fills(view, "art-pointers"))
        self.assertNotIn(READ_COLOUR, view)
        self.assertNotIn(PASSED_COLOUR, view)

    def test_node4_lookup_of_a_byte_with_a_child(self) -> None:
        """The lookup of 03 in the Node4 of 00, 02, 03, ff passes by the key bytes 00 and 02, reads 03 and its
        pointer, and does not touch ff; the lookup of 00 reads only the first key byte and its pointer.

        Would fail if the search went on behind the byte it found, if the pointer of another position were marked,
        or if the search started at the right.
        """
        node: InnerNode[int] = build_node(PAPER)
        # the lookup of 03: two key bytes passed, the third read with its pointer:
        view: str = node_layout_svg(node, 3)
        self.assertEqual(
            [PASSED_COLOUR, PASSED_COLOUR, READ_COLOUR, USED_COLOUR],
            entry_fills(view, "art-keys"),
        )
        self.assertEqual(
            [USED_COLOUR, USED_COLOUR, READ_COLOUR, USED_COLOUR],
            entry_fills(view, "art-pointers"),
        )

        # the lookup of 00: the first key byte is read at once:
        first: str = node_layout_svg(node, 0)
        self.assertEqual(
            [READ_COLOUR, USED_COLOUR, USED_COLOUR, USED_COLOUR],
            entry_fills(first, "art-keys"),
        )
        self.assertEqual(
            [READ_COLOUR, USED_COLOUR, USED_COLOUR, USED_COLOUR],
            entry_fills(first, "art-pointers"),
        )

        # the labels are those of the picture without a lookup:
        self.assertEqual(["00", "02", "03", "ff"], entry_labels(view, "art-keys"))
        self.assertEqual(
            ["→00", "→02", "→03", "→ff"], entry_labels(view, "art-pointers")
        )

    def test_node4_lookup_of_a_byte_without_a_child(self) -> None:
        """The lookup of 04 in the Node4 of 00, 02, 03, ff passes by all four key bytes, as it stops at ff, the
        first greater byte, and reads no pointer; the lookup of 09 in a Node4 of 00, 02, 03 passes by the three key
        bytes in use and leaves the empty fourth entry as it is.

        Would fail if the first greater byte were marked as found, if a pointer were marked although there is no
        child, or if the search ran into the entries that are not in use.
        """
        # the search stops at ff, the first byte greater than 04:
        view: str = node_layout_svg(build_node(PAPER), 4)
        self.assertEqual([PASSED_COLOUR] * 4, entry_fills(view, "art-keys"))
        self.assertEqual([USED_COLOUR] * 4, entry_fills(view, "art-pointers"))
        self.assertNotIn(READ_COLOUR, view)

        # no greater byte: the search ends behind the last key byte in use:
        three: str = node_layout_svg(build_node([2, 0, 3]), 9)
        self.assertEqual([PASSED_COLOUR] * 3 + ["none"], entry_fills(three, "art-keys"))
        self.assertEqual(
            [USED_COLOUR] * 3 + ["none"], entry_fills(three, "art-pointers")
        )
        self.assertNotIn(READ_COLOUR, three)

    def test_lookup_of_a_byte_without_a_child_stops_at_the_first_greater_key_byte(
        self,
    ) -> None:
        """The lookup of 01 in the Node4 of 00, 02, 03, ff passes by 00 and by 02, the first greater byte, where
        the search stops, and leaves 03 and ff as they are; the lookup of 30 in the Node16 of 00, 25, 4a, 6f, 94
        passes by 00, 25 and 4a and leaves 6f and 94 as they are. Neither reads a pointer.

        Would fail if the search of a byte without a child went on to the last key byte in use, or stopped before
        the greater byte that shows that there is no child.
        """
        # the Node4: the search stops at 02, the second key byte:
        four: str = node_layout_svg(build_node(PAPER), 0x01)
        self.assertEqual(["00", "02", "03", "ff"], entry_labels(four, "art-keys"))
        self.assertEqual(
            [PASSED_COLOUR, PASSED_COLOUR, USED_COLOUR, USED_COLOUR],
            entry_fills(four, "art-keys"),
        )
        self.assertEqual([USED_COLOUR] * 4, entry_fills(four, "art-pointers"))
        self.assertNotIn(READ_COLOUR, four)

        # the Node16: the search stops at 4a, the third of its five key bytes:
        sixteen: str = node_layout_svg(build_node(EVERY_37TH[:5]), 0x30)
        self.assertEqual(
            ["00", "25", "4a", "6f", "94"] + [""] * 11,
            entry_labels(sixteen, "art-keys"),
        )
        self.assertEqual(
            [PASSED_COLOUR] * 3 + [USED_COLOUR] * 2 + ["none"] * 11,
            entry_fills(sixteen, "art-keys"),
        )
        self.assertEqual(
            [USED_COLOUR] * 5 + ["none"] * 11, entry_fills(sixteen, "art-pointers")
        )
        self.assertNotIn(READ_COLOUR, sixteen)

    def test_node4_of_two_children_has_two_empty_entries(self) -> None:
        """A Node4 of the bytes 09 and 01 shows four key bytes and four pointers, of which the last two have no
        label and no background; a Node4 without children shows eight empty entries.

        Would fail if the arrays were as long as the number of children instead of the capacity, or if an empty
        entry were tinted as in use.
        """
        view: str = node_layout_svg(build_node([9, 1]))
        # two entries in use and two empty ones in each array:
        self.assertEqual(["01", "09", "", ""], entry_labels(view, "art-keys"))
        self.assertEqual(
            [USED_COLOUR, USED_COLOUR, "none", "none"], entry_fills(view, "art-keys")
        )
        self.assertEqual(["→01", "→09", "", ""], entry_labels(view, "art-pointers"))
        self.assertEqual(
            [USED_COLOUR, USED_COLOUR, "none", "none"],
            entry_fills(view, "art-pointers"),
        )

        # the node without children, also with a lookup, which finds nothing to read:
        for lookup in (None, 3):
            with self.subTest(lookup=lookup):
                empty: str = node_layout_svg(build_node([]), lookup)
                self.assertEqual([""] * 4, entry_labels(empty, "art-keys"))
                self.assertEqual(["none"] * 4, entry_fills(empty, "art-keys"))
                self.assertEqual(["none"] * 4, entry_fills(empty, "art-pointers"))

    def test_node16_of_five_children(self) -> None:
        """The Node16 of the bytes 00, 25, 4a, 6f, 94 has 16 key bytes and 16 pointers, the first five of each in
        use and sorted, and no child index; the lookup of 4a passes by 00 and 25 and reads 4a and its pointer.

        Would fail if a Node16 were drawn with the four entries of a Node4, or if its lookup marked other positions
        than a search from the left reads.
        """
        node: InnerNode[int] = build_node([0x94, 0x00, 0x6F, 0x25, 0x4A])
        view: str = node_layout_svg(node)
        # 16 entries per array, five in use:
        self.assertEqual(
            ["00", "25", "4a", "6f", "94"] + [""] * 11, entry_labels(view, "art-keys")
        )
        self.assertEqual(
            ["→00", "→25", "→4a", "→6f", "→94"] + [""] * 11,
            entry_labels(view, "art-pointers"),
        )
        self.assertEqual(
            [USED_COLOUR] * 5 + ["none"] * 11, entry_fills(view, "art-keys")
        )
        self.assertEqual(
            [USED_COLOUR] * 5 + ["none"] * 11, entry_fills(view, "art-pointers")
        )
        self.assertEqual([], drawn(view, "art-index"))

        # the lookup of 4a, the third key byte:
        found: str = node_layout_svg(node, 0x4A)
        self.assertEqual(
            [PASSED_COLOUR, PASSED_COLOUR, READ_COLOUR, USED_COLOUR, USED_COLOUR]
            + ["none"] * 11,
            entry_fills(found, "art-keys"),
        )
        self.assertEqual(
            [2], positions_with(entry_fills(found, "art-pointers"), READ_COLOUR)
        )
        self.assertEqual(
            [0, 1, 3, 4],
            positions_with(entry_fills(found, "art-pointers"), USED_COLOUR),
        )

    def test_node48_of_17_children(self) -> None:
        """The Node48 of 17 bytes, every 37th, has a child index of 256 entries in 4 lines of 64, of which the 17
        at the positions of the bytes are in use: the entry of 25 holds 3 and that of 50 holds 16; its 48 pointers
        have the first 17 in use, the 16 of the Node16 sorted and then 50; it has no key bytes.

        Would fail if the child index were drawn with 48 entries, if an entry held the byte instead of the position
        of its pointer, or if the pointers were sorted anew when the 17th child is added.
        """
        view: str = node_layout_svg(build_node(EVERY_37TH[:17]))
        index: list[str] = entry_labels(view, "art-index")
        # the child index: 256 entries, in use at the positions of the 17 bytes:
        self.assertEqual(256, len(index))
        self.assertEqual(
            sorted(EVERY_37TH[:17]),
            [position for position, label in enumerate(index) if label],
        )
        self.assertEqual(
            sorted(EVERY_37TH[:17]),
            positions_with(entry_fills(view, "art-index"), USED_COLOUR),
        )
        self.assertEqual(239, entry_fills(view, "art-index").count("none"))
        self.assertEqual(("3", "16", ""), (index[0x25], index[0x50], index[0x26]))

        # the entries hold the positions 0 to 16, each once, and lead to the pointer of their byte:
        pointers: list[str] = entry_labels(view, "art-pointers")
        self.assertEqual(
            list(range(17)), sorted(int(label) for label in index if label)
        )
        for byte in EVERY_37TH[:17]:
            self.assertEqual(f"→{byte:02x}", pointers[int(index[byte])])

        # the pointers: 48 entries, the first 17 in use:
        self.assertEqual(POINTERS_OF_17 + [""] * 31, pointers)
        self.assertEqual(
            [USED_COLOUR] * 17 + ["none"] * 31, entry_fills(view, "art-pointers")
        )
        self.assertEqual([], drawn(view, "art-keys"))
        self.assertNotIn(READ_COLOUR, view)
        self.assertNotIn(PASSED_COLOUR, view)

    def test_node48_lookup_reads_the_child_index_and_one_pointer(self) -> None:
        """The lookup of 25 in the Node48 of 17 bytes reads the entry 25 of the child index and the pointer at
        position 3, which leads to 25, and nothing else; the lookup of 26 reads only the entry 26 of the child
        index, which is empty, and no pointer.

        Would fail if the pointer at the position of the byte were marked instead of the one the child index names,
        if a pointer were marked for an empty entry, or if the lookup passed by entries as a search does.
        """
        node: InnerNode[int] = build_node(EVERY_37TH[:17])
        # the byte with a child: one entry of the child index and the pointer it names:
        found: str = node_layout_svg(node, 0x25)
        self.assertEqual(
            [0x25], positions_with(entry_fills(found, "art-index"), READ_COLOUR)
        )
        self.assertEqual("3", entry_labels(found, "art-index")[0x25])
        self.assertEqual(
            [3], positions_with(entry_fills(found, "art-pointers"), READ_COLOUR)
        )
        self.assertEqual("→25", entry_labels(found, "art-pointers")[3])
        self.assertEqual(16, entry_fills(found, "art-index").count(USED_COLOUR))
        self.assertEqual(16, entry_fills(found, "art-pointers").count(USED_COLOUR))
        self.assertNotIn(PASSED_COLOUR, found)

        # the byte without a child: the empty entry of the child index, and no pointer:
        missing: str = node_layout_svg(node, 0x26)
        self.assertEqual(
            [0x26], positions_with(entry_fills(missing, "art-index"), READ_COLOUR)
        )
        self.assertEqual("", entry_labels(missing, "art-index")[0x26])
        self.assertEqual(
            [USED_COLOUR] * 17 + ["none"] * 31, entry_fills(missing, "art-pointers")
        )
        self.assertEqual(17, entry_fills(missing, "art-index").count(USED_COLOUR))
        self.assertNotIn(PASSED_COLOUR, missing)

        # the last child added, 50, whose pointer stands behind the sorted ones:
        last: str = node_layout_svg(node, 0x50)
        self.assertEqual(
            [16], positions_with(entry_fills(last, "art-pointers"), READ_COLOUR)
        )

    def test_node256_of_49_children(self) -> None:
        """The Node256 of 49 bytes, every 37th, has one array of 256 pointers in 4 lines of 64; the 49 at the
        positions of the bytes are in use and show a dot; it has no key bytes and no child index.

        Would fail if the pointers stood in the order in which the children were added instead of at the positions
        of their bytes, or if a Node256 were drawn with a child index.
        """
        view: str = node_layout_svg(build_node(EVERY_37TH))
        labels: list[str] = entry_labels(view, "art-pointers")
        # 256 pointers, a dot at the position of each of the 49 bytes:
        self.assertEqual(256, len(labels))
        self.assertEqual(49, len(set(EVERY_37TH)))
        self.assertEqual(
            ["•" if position in EVERY_37TH else "" for position in range(256)], labels
        )
        self.assertEqual(
            [
                USED_COLOUR if position in EVERY_37TH else "none"
                for position in range(256)
            ],
            entry_fills(view, "art-pointers"),
        )

        # no other array:
        self.assertEqual([], drawn(view, "art-keys"))
        self.assertEqual([], drawn(view, "art-index"))

    def test_node256_lookup_reads_the_pointer_at_the_position_of_the_byte(self) -> None:
        """The lookup of 25 in the Node256 of 49 bytes reads the pointer at position 25, which is in use; the
        lookup of 26 reads the pointer at position 26, which is empty; the lookups of 00 and ff read the first and
        the last pointer.

        Would fail if only a pointer in use were marked, so that a lookup without a child showed no access, or if
        the position were counted from 1.
        """
        node: InnerNode[int] = build_node(EVERY_37TH)
        # per byte looked up whether its pointer is in use:
        for lookup, in_use in (
            (0x25, True),
            (0x26, False),
            (0x00, True),
            (0xFF, False),
        ):
            with self.subTest(lookup=lookup):
                view: str = node_layout_svg(node, lookup)
                fills: list[str] = entry_fills(view, "art-pointers")
                self.assertEqual([lookup], positions_with(fills, READ_COLOUR))
                self.assertEqual(49 - in_use, fills.count(USED_COLOUR))
                self.assertEqual(
                    "•" if in_use else "", entry_labels(view, "art-pointers")[lookup]
                )
                self.assertNotIn(PASSED_COLOUR, view)

    def test_entries_do_not_overlap_and_lie_inside_the_picture(self) -> None:
        """In the pictures of a Node4, a Node16, a Node48 and a Node256 no two entries overlap, every entry lies
        inside the picture right of the space for the positions of the lines, is as high as an entry and at most as
        wide as the widest entry, and all entries of a line are equally wide.

        Would fail if a line of an array ran out of the picture, if an array were drawn over the one above it, if
        the picture were cut off above its last array, or if an entry were wider or narrower than its neighbours in
        the line.
        """
        for children in (4, 5, 17, 49):
            with self.subTest(children=children):
                view: str = node_layout_svg(build_node(EVERY_37TH[:children]), 0x25)
                # the picture is as wide as an array with the space left of it:
                _, _, width, height = (
                    float(number) for number in picture(view).get("viewBox", "").split()
                )
                self.assertEqual(ARRAY_GUTTER + ARRAY_WIDTH + 4, width)

                # every entry lies inside the picture and has the size of an entry:
                boxes: list[tuple[float, float, float, float]] = [
                    edges(entry)
                    for css_class in ARRAYS
                    for entry in drawn(view, css_class)
                ]
                for left, top, right, bottom in boxes:
                    self.assertGreaterEqual(left, ARRAY_GUTTER)
                    self.assertLessEqual(right, width)
                    self.assertGreaterEqual(top, 0)
                    self.assertLessEqual(bottom, height)
                    self.assertEqual(ENTRY_HEIGHT, bottom - top)
                    self.assertLessEqual(right - left, MAX_ENTRY_WIDTH + 0.01)
                    self.assertGreater(right - left, 0)

                # the entries of one line, those with the same upper edge, are equally wide; the picture writes
                # a width with one decimal place:
                widths_of_lines: dict[float, list[float]] = {}
                for left, top, right, _ in boxes:
                    widths_of_lines.setdefault(top, []).append(right - left)
                for top, widths in widths_of_lines.items():
                    self.assertAlmostEqual(
                        min(widths), max(widths), delta=0.01, msg=f"line at {top}"
                    )

                # no two entries overlap: two entries of one line stand side by side, others in different lines:
                boxes.sort(key=lambda box: (box[1], box[0]))
                for (left, top, right, bottom), (next_left, next_top, _, _) in zip(
                    boxes, boxes[1:]
                ):
                    if top == next_top:
                        self.assertLessEqual(right, next_left + 0.01)
                    else:
                        self.assertLessEqual(bottom, next_top)

    def test_array_of_256_entries_has_4_lines_of_64(self) -> None:
        """The child index of a Node48 and the pointers of a Node256 stand in 4 lines of 64 entries, one below the
        other, and the lines are labelled with their first positions 00, 40, 80, c0; the arrays of one line, as the
        48 pointers of a Node48, have no such labels.

        Would fail if the 256 entries stood in one line, in which nothing can be read, if a line had another number
        of entries, or if the labels counted in decimal numbers.
        """
        for children, css_class in ((17, "art-index"), (49, "art-pointers")):
            with self.subTest(children=children):
                view: str = node_layout_svg(build_node(EVERY_37TH[:children]))
                tops: list[float] = [
                    edges(entry)[1] for entry in drawn(view, css_class)
                ]
                # 4 lines of 64 entries, in the order of the positions, each line one entry below the last:
                first: float = tops[0]
                self.assertEqual(
                    [
                        first + line * ENTRY_HEIGHT
                        for line in range(4)
                        for _ in range(64)
                    ],
                    tops,
                )
                lefts: list[float] = [
                    edges(entry)[0] for entry in drawn(view, css_class)
                ]
                self.assertEqual(lefts[:64] * 4, lefts)
                self.assertEqual(sorted(set(lefts[:64])), lefts[:64])

                # the first position of each line, and of no line of another array:
                self.assertEqual(["00", "40", "80", "c0"], line_starts(view))

        # the arrays of a Node4 and a Node16 have one line each:
        self.assertEqual([], line_starts(node_layout_svg(build_node(PAPER))))
        self.assertEqual([], line_starts(node_layout_svg(build_node(EVERY_37TH[:5]))))
        pointers: list[ET.Element] = drawn(
            node_layout_svg(build_node(EVERY_37TH[:17])), "art-pointers"
        )
        self.assertEqual(1, len({edges(entry)[1] for entry in pointers}))

    def test_every_entry_names_its_position(self) -> None:
        """Every entry of every array has a title (the tooltip) that names its position in the array as a decimal
        number and in hexadecimal digits, counted from 0.

        Would fail if the entries of the long arrays, which are too narrow to show their positions, could not be
        told apart, or if the positions were counted from 1.
        """
        for children in (4, 5, 17, 49):
            for css_class in ARRAYS:
                with self.subTest(children=children, css_class=css_class):
                    view: str = node_layout_svg(build_node(EVERY_37TH[:children]))
                    entries: list[ET.Element] = drawn(view, css_class)
                    self.assertEqual(
                        [
                            f"position {position} (hexadecimal {position:02x})"
                            for position in range(len(entries))
                        ],
                        titles(entries),
                    )

        # the title of the entry of the byte 25 in a child index:
        index: list[ET.Element] = drawn(
            node_layout_svg(build_node(EVERY_37TH[:17])), "art-index"
        )
        self.assertEqual("position 37 (hexadecimal 25)", titles(index)[0x25])

    def test_every_array_has_a_name(self) -> None:
        """Above the arrays stand their names: key bytes and pointers with their number for a Node4 and a Node16,
        the child index and the pointers for a Node48, and the pointers for a Node256.

        Would fail if an array had no name, or if a Node16 named the four entries of a Node4.
        """
        # per number of children the beginnings of the names of the arrays:
        expected: list[tuple[int, list[str]]] = [
            (4, ["key bytes (4, sorted)", "pointers (4,"]),
            (5, ["key bytes (16, sorted)", "pointers (16,"]),
            (17, ["child index (256 entries", "pointers (48,"]),
            (49, ["pointers (256,"]),
        ]
        for children, beginnings in expected:
            with self.subTest(children=children):
                view: str = node_layout_svg(build_node(EVERY_37TH[:children]))
                names: list[str] = [
                    text.text or ""
                    for text in picture(view).iter(f"{SVG}text")
                    if text.get("text-anchor") is None
                ]
                self.assertEqual(len(beginnings), len(names))
                for beginning, name in zip(beginnings, names):
                    self.assertTrue(name.startswith(beginning), name)


class NodeLookupTextTest(unittest.TestCase):
    """The sentence on how a node finds the child of a byte."""

    def test_node4_compares_the_key_bytes_one_after_the_other(self) -> None:
        """For a Node4 the sentence names the byte in hexadecimal digits, says that the node compares the key bytes
        one after the other, and ends with the child found for 03 and with no child for 04.

        Would fail if the sentence said "found" for a byte without a child, or described the search of another node
        type.
        """
        node: InnerNode[int] = build_node(PAPER)
        found: str = node_lookup_text(node, 3)
        # the byte with a child:
        self.assertIn("lookup of 03:", found)
        self.assertIn("compares the key bytes one after the other", found)
        self.assertIn("the child is found", found)
        self.assertNotIn("no child", found)

        # the byte without a child:
        missing: str = node_lookup_text(node, 4)
        self.assertIn("lookup of 04:", missing)
        self.assertIn("compares the key bytes one after the other", missing)
        self.assertIn("there is <b>no child</b>", missing)
        self.assertNotIn("found", missing)

    def test_node16_searches_the_sorted_key_bytes(self) -> None:
        """For a Node16 the sentence says that the node searches the sorted key bytes, and ends with the child
        found for 4a and with no child for 4b.

        Would fail if a Node16 were described as a Node4, which compares one byte after the other.
        """
        node: InnerNode[int] = build_node(EVERY_37TH[:5])
        found: str = node_lookup_text(node, 0x4A)
        self.assertIn("lookup of 4a:", found)
        self.assertIn("searches the sorted key bytes", found)
        self.assertNotIn("one after the other", found)
        self.assertIn("the child is found", found)

        missing: str = node_lookup_text(node, 0x4B)
        self.assertIn("searches the sorted key bytes", missing)
        self.assertIn("there is <b>no child</b>", missing)

    def test_node48_takes_one_array_access_for_an_empty_entry_and_two_for_an_entry_in_use(
        self,
    ) -> None:
        """For a Node48 the sentence on 25 says "two array accesses" and names the position 37 of the child index,
        hexadecimal 25, the 3 it holds and the pointer at position 3; the sentence on 26 says "one array access",
        that the child index at position 38 is empty and that there is no child, and names no pointer.

        Would fail if the sentence counted a second array access for an empty entry of the child index, named the
        byte as the position of the pointer, or named a pointer for an empty entry.
        """
        node: InnerNode[int] = build_node(EVERY_37TH[:17])
        # the byte with a child: the entry of the child index and the pointer it names, two arrays:
        self.assertEqual(
            "lookup of 25: two array accesses. The child index at position 37 (hexadecimal 25) holds 3, so the "
            "child is the pointer at position 3: the child is found.",
            node_lookup_text(node, 0x25),
        )

        # the last child added: its pointer stands at position 16:
        self.assertIn(
            "position 80 (hexadecimal 50) holds 16, so the child is the pointer at position 16:",
            node_lookup_text(node, 0x50),
        )

        # the byte without a child: the empty entry ends the lookup after the first array, and no pointer is named:
        missing: str = node_lookup_text(node, 0x26)
        self.assertEqual(
            "lookup of 26: one array access. The child index at position 38 (hexadecimal 26) is empty: there is "
            "<b>no child</b>.",
            missing,
        )
        self.assertNotIn("pointer", missing)
        self.assertNotIn("two array accesses", missing)

    def test_node256_takes_one_array_access(self) -> None:
        """For a Node256 the sentence says "one array access" and names the pointer at the position of the byte: in
        use and found for 25, empty and no child for 26.

        Would fail if a Node256 were described with a child index, or if an empty pointer counted as a child.
        """
        node: InnerNode[int] = build_node(EVERY_37TH)
        found: str = node_lookup_text(node, 0x25)
        self.assertIn("lookup of 25: one array access", found)
        self.assertIn("pointer at position 37 (hexadecimal 25) is in use", found)
        self.assertIn("the child is found", found)

        missing: str = node_lookup_text(node, 0x26)
        self.assertIn("lookup of 26: one array access", missing)
        self.assertIn("pointer at position 38 (hexadecimal 26) is empty", missing)
        self.assertIn("there is <b>no child</b>", missing)


class NodeHeaderHtmlTest(unittest.TestCase):
    """The line above the picture of a node."""

    def test_type_children_size_and_arrays_of_each_node_type(self) -> None:
        """The line names the type of the node in bold, how many of its places have a child, its size as a sum, and
        its parts: header, key bytes and pointers for a Node4 and a Node16, header, child index and pointers for a
        Node48, header and pointers for a Node256.

        Would fail if the line counted the capacity as the children, or listed key bytes for a node type that has
        none.
        """
        # per number of children the parts of the line:
        expected: list[tuple[int, str, str, str, str]] = [
            (
                4,
                "Node4",
                "4 of 4",
                "16 + 4 + 4 · 8 = 52 bytes",
                "header, key bytes, pointers",
            ),
            (
                2,
                "Node4",
                "2 of 4",
                "16 + 4 + 4 · 8 = 52 bytes",
                "header, key bytes, pointers",
            ),
            (
                0,
                "Node4",
                "0 of 4",
                "16 + 4 + 4 · 8 = 52 bytes",
                "header, key bytes, pointers",
            ),
            (
                5,
                "Node16",
                "5 of 16",
                "16 + 16 + 16 · 8 = 160 bytes",
                "header, key bytes, pointers",
            ),
            (
                17,
                "Node48",
                "17 of 48",
                "16 + 256 + 48 · 8 = 656 bytes",
                "header, child index, pointers",
            ),
            (
                49,
                "Node256",
                "49 of 256",
                "16 + 256 · 8 = 2064 bytes",
                "header, pointers",
            ),
        ]
        for children, name, used, size, arrays in expected:
            with self.subTest(children=children):
                self.assertEqual(
                    f"<div><b>{name}</b>: {used} children; {size} ({arrays})</div>",
                    node_header_html(build_node(EVERY_37TH[:children])),
                )


class NodeLayoutPlaygroundTest(unittest.TestCase):
    """The widgets of the node view, driven through the values of their controls."""

    def test_starts_with_the_example_of_the_paper_and_all_children(self) -> None:
        """The node view starts with the first example: the field of the partial keys shows "02, 00, 03, ff", the
        slider goes up to 4 and stands at 4, the byte to look up is 03, there is no error, and the view shows a
        full Node4 with the lookup of 03, whose child is found.

        Would fail if the view started empty, with the slider at 0, or with other partial keys than its field
        shows.
        """
        playground: NodeLayoutPlayground = NodeLayoutPlayground()
        # the controls show the defaults:
        self.assertEqual(
            "4 children: the example of the paper", playground.preset.value
        )
        self.assertEqual([*NODE_PRESETS, OWN_KEYS], list(playground.preset.options))
        self.assertEqual("02, 00, 03, ff", playground.partial_keys.value)
        self.assertEqual(
            (0, 4, 4),
            (playground.added.min, playground.added.max, playground.added.value),
        )
        self.assertEqual("03", playground.lookup_byte.value)

        # the partial keys in the order of the field, the byte looked up, and no error:
        self.assertEqual("", playground.error.value)
        self.assertEqual(PAPER, playground.bytes)
        self.assertEqual(3, playground.lookup)
        self.assertFalse(playground.writing_example)
        self.assertFalse(playground.refreshing)

        # the view: the line of the node, its arrays with the lookup, and the sentence of the lookup:
        view: str = playground.view.value
        self.assertIn("<b>Node4</b>: 4 of 4 children", view)
        self.assertEqual(["00", "02", "03", "ff"], entry_labels(view, "art-keys"))
        self.assertEqual(
            [PASSED_COLOUR, PASSED_COLOUR, READ_COLOUR, USED_COLOUR],
            entry_fills(view, "art-keys"),
        )
        self.assertIn("lookup of 03:", view)
        self.assertIn("the child is found", view)

        # the notebook's widget holds the controls and the views; the slider and the byte share a line:
        for part in (
            playground.preset,
            playground.partial_keys,
            playground.error,
            playground.view,
        ):
            self.assertIn(part, playground.widget.children)
        lines: list[tuple[widgets.Widget, ...]] = [
            part.children
            for part in playground.widget.children
            if isinstance(part, widgets.HBox)
        ]
        self.assertEqual([(playground.added, playground.lookup_byte)], lines)

    def test_examples_end_with_the_entry_for_own_keys(self) -> None:
        """The dropdown offers the six examples in their order and, last, the entry "your own keys", which is no
        example itself; the fields of the partial keys and of the byte have one line, so that Enter applies them.

        Would fail if the entry for own keys were missing or had the name of an example, or if an example of this
        module no longer existed.
        """
        playground: NodeLayoutPlayground = NodeLayoutPlayground()
        self.assertEqual(
            tuple(name for name, _, _ in NODE_EXAMPLES) + ("your own keys",),
            tuple(playground.preset.options),
        )
        self.assertNotIn(OWN_KEYS, NODE_PRESETS)
        self.assertIsInstance(playground.partial_keys, widgets.Text)
        self.assertIsInstance(playground.lookup_byte, widgets.Text)

    def test_slider_adds_the_children_one_by_one(self) -> None:
        """With the slider at 0 to 4 the Node4 of the first example has as many key bytes and pointers in use as
        the slider says, the children added first: none, then 02, then 00 and 02, then 00, 02, 03, then all four.

        Would fail if the slider added the children in their sorted order instead of the order of the field, or if
        the slider at 0 kept the node of the last step.
        """
        playground: NodeLayoutPlayground = NodeLayoutPlayground()
        # per number of children added the key bytes in use:
        steps: list[list[str]] = [
            [],
            ["02"],
            ["00", "02"],
            ["00", "02", "03"],
            ["00", "02", "03", "ff"],
        ]
        for added, keys in enumerate(steps):
            with self.subTest(added=added):
                playground.added.value = added
                view: str = playground.view.value

                # the line of the node, and the entries in use of its two arrays:
                self.assertIn(f"<b>Node4</b>: {added} of 4 children", view)
                self.assertEqual(
                    keys + [""] * (4 - added), entry_labels(view, "art-keys")
                )
                self.assertEqual(
                    4 - added, entry_fills(view, "art-pointers").count("none")
                )
                self.assertEqual(4 - added, entry_fills(view, "art-keys").count("none"))
                self.assertEqual(
                    (4, added), (playground.added.max, playground.added.value)
                )
                self.assertEqual(PAPER, playground.bytes)
                self.assertFalse(playground.refreshing)

        # the lookup of 03 finds its child only when the third child is added:
        playground.added.value = 2
        self.assertIn("there is <b>no child</b>", playground.view.value)
        self.assertNotIn(READ_COLOUR, playground.view.value)
        playground.added.value = 3
        self.assertIn("the child is found", playground.view.value)

    def test_every_example_shows_the_node_type_of_its_name(self) -> None:
        """Each of the six examples is valid input and shows, with all its children added, the node type its name
        promises: a Node4 of 4 children, a Node16 of 5 and of 16, a Node48 of 17 and of 48, and a Node256 of 49;
        the dropdown stays on the example.

        Would fail if the keys of an example held a duplicate or a part that is no byte, if an example showed
        another node type than its name says, or if writing its keys switched the dropdown to the entry for own
        keys.
        """
        capacities: dict[str, int] = {
            "Node4": 4,
            "Node16": 16,
            "Node48": 48,
            "Node256": 256,
        }
        playground: NodeLayoutPlayground = NodeLayoutPlayground()
        # from the last example to the first, so that every choice changes the dropdown:
        for name, node_type, children in reversed(NODE_EXAMPLES):
            with self.subTest(preset=name):
                playground.preset.value = name

                # the dropdown stays, the field shows the keys of the example, and all children are added:
                self.assertEqual(name, playground.preset.value)
                self.assertEqual(NODE_PRESETS[name], playground.partial_keys.value)
                self.assertEqual("", playground.error.value)
                self.assertEqual(
                    EVERY_37TH[:children] if children > 4 else PAPER, playground.bytes
                )
                self.assertEqual(
                    (children, children), (playground.added.max, playground.added.value)
                )
                self.assertIn(
                    f"<b>{node_type}</b>: {children} of {capacities[node_type]} children",
                    playground.view.value,
                )
                self.assertFalse(playground.writing_example)
                self.assertFalse(playground.refreshing)

    def test_one_more_child_replaces_a_full_node_by_the_next_larger_type(self) -> None:
        """In the example of 5 children the slider at 4 shows a full Node4 and at 5 a Node16; in the example of 17
        children 16 show a full Node16 and 17 a Node48; in the example of 49 children 48 show a full Node48 and 49
        a Node256.

        Would fail if the view showed the node type of all partial keys at every step of the slider, or if a node
        were replaced one child too early or too late.
        """
        # per example the last step of the smaller type and the first of the larger one:
        cases: list[tuple[str, str, str]] = [
            ("5 children: a Node16", "<b>Node4</b>: 4 of 4", "<b>Node16</b>: 5 of 16"),
            (
                "17 children: a Node48",
                "<b>Node16</b>: 16 of 16",
                "<b>Node48</b>: 17 of 48",
            ),
            (
                "49 children: a Node256",
                "<b>Node48</b>: 48 of 48",
                "<b>Node256</b>: 49 of 256",
            ),
        ]
        playground: NodeLayoutPlayground = NodeLayoutPlayground()
        for name, full, grown in cases:
            with self.subTest(preset=name):
                playground.preset.value = name
                children: int = playground.added.max
                self.assertIn(grown, playground.view.value)

                # one child less: the smaller type, full:
                playground.added.value = children - 1
                self.assertIn(full, playground.view.value)
                self.assertNotIn(grown, playground.view.value)

                # the last child again: the larger type:
                playground.added.value = children
                self.assertIn(grown, playground.view.value)

    def test_node48_of_the_example_of_17_children(self) -> None:
        """The example of 17 children with the lookup of 25 shows a child index whose entry 25 is read and holds 3,
        and the 17 pointers with the one at position 3 read; at 16 children the same partial keys show the 16 key
        bytes of a Node16, sorted.

        Would fail if the view drew another node than the one the slider selects, or if the lookup of the field
        did not reach the picture.
        """
        playground: NodeLayoutPlayground = NodeLayoutPlayground()
        playground.preset.value = "17 children: a Node48"
        playground.lookup_byte.value = "25"
        view: str = playground.view.value
        # the Node48 with the lookup of 25:
        self.assertEqual(37, playground.lookup)
        self.assertEqual(POINTERS_OF_17 + [""] * 31, entry_labels(view, "art-pointers"))
        self.assertEqual(
            [0x25], positions_with(entry_fills(view, "art-index"), READ_COLOUR)
        )
        self.assertEqual(
            [3], positions_with(entry_fills(view, "art-pointers"), READ_COLOUR)
        )
        self.assertIn("two array accesses", view)

        # one child less: the Node16 with its sorted key bytes:
        playground.added.value = 16
        self.assertEqual(
            [label[1:] for label in POINTERS_OF_17[:16]],
            entry_labels(playground.view.value, "art-keys"),
        )
        self.assertEqual([], drawn(playground.view.value, "art-index"))
        self.assertIn("searches the sorted key bytes", playground.view.value)

    def test_new_lookup_byte_keeps_the_children_added(self) -> None:
        """With 2 of 4 children added, the lookup byte ff keeps the slider at 2 of 4 and shows the lookup of ff in
        the Node4 of 00 and 02, which has no child for it; a single digit, 2, is read as the byte 02.

        Would fail if a new lookup byte added all children again, or if the view kept the lookup of the byte
        before.
        """
        playground: NodeLayoutPlayground = NodeLayoutPlayground()
        playground.added.value = 2
        # the lookup of ff, whose child is not added yet:
        playground.lookup_byte.value = "ff"
        self.assertEqual("", playground.error.value)
        self.assertEqual(255, playground.lookup)
        self.assertEqual((4, 2), (playground.added.max, playground.added.value))
        self.assertIn("<b>Node4</b>: 2 of 4 children", playground.view.value)
        self.assertIn("lookup of ff:", playground.view.value)
        self.assertIn("there is <b>no child</b>", playground.view.value)

        # the lookup of 2: the second key byte is read:
        playground.lookup_byte.value = "2"
        self.assertEqual(2, playground.lookup)
        self.assertEqual((4, 2), (playground.added.max, playground.added.value))
        self.assertEqual(
            [PASSED_COLOUR, READ_COLOUR, "none", "none"],
            entry_fills(playground.view.value, "art-keys"),
        )
        self.assertIn("lookup of 02:", playground.view.value)
        self.assertFalse(playground.refreshing)

    def test_empty_lookup_byte_shows_the_node_without_a_lookup(self) -> None:
        """An empty field of the byte to look up, or spaces alone, is valid: the view shows the node with the
        children added as before, without a sentence on a lookup and without an entry in a colour of the lookup.

        Would fail if an empty byte were reported as invalid input, kept the marks of the lookup before, or added
        all children again.
        """
        for text in ("", "  "):
            with self.subTest(text=text):
                playground: NodeLayoutPlayground = NodeLayoutPlayground()
                playground.added.value = 3
                playground.lookup_byte.value = text

                # no error, no lookup, and the three children as before:
                self.assertEqual("", playground.error.value)
                self.assertIsNone(playground.lookup)
                self.assertEqual((4, 3), (playground.added.max, playground.added.value))
                self.assertNotIn("lookup of", playground.view.value)
                self.assertNotIn(READ_COLOUR, playground.view.value)
                self.assertNotIn(PASSED_COLOUR, playground.view.value)
                self.assertEqual(
                    [USED_COLOUR] * 3 + ["none"],
                    entry_fills(playground.view.value, "art-keys"),
                )

    def test_invalid_input_shows_an_error_and_keeps_the_view(self) -> None:
        """Two bytes in the field of the byte to look up, a byte followed by a comma, a text there that is no byte,
        and partial keys with a part that is no byte each show a message that names the text in quotes, says that it
        is not a byte and that the view shows the last valid input; the view, the partial keys, the byte looked up
        and the slider stay as they are, and the next valid input clears the message.

        Would fail if invalid input emptied or half-updated the view, raised out of the observer, if the field of
        the byte to look up read the first of two bytes or dropped a comma as a list of bytes does, or if the
        message stayed after the input was corrected.
        """
        # per case: the control to change, the invalid text, the message, and a valid text that follows:
        cases: list[tuple[str, str, str, str]] = [
            ("lookup_byte", "02 03", "&#x27;02 03&#x27; is not a byte: ", "02"),
            ("lookup_byte", "03,", "&#x27;03,&#x27; is not a byte: ", "02"),
            ("lookup_byte", "zz", "&#x27;zz&#x27; is not a byte: ", "02"),
            ("lookup_byte", "100", "&#x27;100&#x27; is not a byte: ", "02"),
            ("partial_keys", "02, 1g", "&#x27;1g&#x27; is not a byte: ", "02, 10"),
        ]
        for control, invalid, message, valid in cases:
            with self.subTest(control=control, invalid=invalid):
                playground: NodeLayoutPlayground = NodeLayoutPlayground()
                playground.added.value = 3
                before: tuple[str, tuple[int, ...], int | None, int, int] = node_shown(
                    playground
                )

                # the invalid input: a message, and everything else as before:
                getattr(playground, control).value = invalid
                self.assertIn(message, playground.error.value)
                self.assertIn(LAST_VALID, playground.error.value)
                self.assertEqual(before, node_shown(playground))
                self.assertEqual((PAPER, 3), (playground.bytes, playground.lookup))
                self.assertFalse(playground.writing_example)
                self.assertFalse(playground.refreshing)

                # the valid input that follows: no message, and a new view:
                getattr(playground, control).value = valid
                self.assertEqual("", playground.error.value)
                self.assertNotEqual(before, node_shown(playground))
                self.assertFalse(playground.refreshing)

    def test_comma_alone_as_the_lookup_byte_is_an_error(self) -> None:
        """A comma alone in the field of the byte to look up shows the message that ',' is not a byte and that the
        view shows the last valid input; the lookup of 03 and the view with its marks stay as they are.

        Would fail if a comma alone were read as an empty field, as it is in a list of partial keys, so that the
        view dropped its lookup without a message.
        """
        playground: NodeLayoutPlayground = NodeLayoutPlayground()
        before: tuple[str, tuple[int, ...], int | None, int, int] = node_shown(
            playground
        )

        # the comma: an error line that names it:
        playground.lookup_byte.value = ","
        self.assertEqual(
            "<b>&#x27;,&#x27; is not a byte: write one or two hexadecimal digits, e.g. 0a or ff</b> — "
            + LAST_VALID,
            playground.error.value,
        )

        # the lookup of 03 is still shown, with the entries it reads:
        self.assertEqual(3, playground.lookup)
        self.assertEqual(before, node_shown(playground))
        self.assertIn("lookup of 03:", playground.view.value)
        self.assertEqual(
            [PASSED_COLOUR, PASSED_COLOUR, READ_COLOUR, USED_COLOUR],
            entry_fills(playground.view.value, "art-keys"),
        )
        self.assertFalse(playground.refreshing)

    def test_slider_moves_during_invalid_input(self) -> None:
        """While the partial keys are invalid, moving the slider to 1 shows the node of the first of the last valid
        partial keys, and the message stays.

        Would fail if the slider stepped through the invalid text of the field, or cleared the message although the
        input is still invalid.
        """
        playground: NodeLayoutPlayground = NodeLayoutPlayground()
        playground.partial_keys.value = "02, 1g"
        playground.added.value = 1
        self.assertIn(LAST_VALID, playground.error.value)
        self.assertEqual(PAPER, playground.bytes)
        self.assertEqual(
            ["02", "", "", ""], entry_labels(playground.view.value, "art-keys")
        )

    def test_partial_keys_written_by_hand_select_the_entry_for_own_keys(self) -> None:
        """With 2 of 4 children of the first example added, writing the partial keys "0a, 01, 07, 05, 09" switches
        the dropdown to the entry for own keys and adds all five children: a Node16 of 01, 05, 07, 09, 0a.

        Would fail if the dropdown kept the name of an example whose keys the field no longer shows, or if keys
        written by hand started with a part of their children left out.
        """
        playground: NodeLayoutPlayground = NodeLayoutPlayground()
        playground.added.value = 2
        # the keys written by hand: the dropdown names them as own keys:
        playground.partial_keys.value = "0a, 01, 07, 05, 09"
        self.assertEqual(OWN_KEYS, playground.preset.value)
        self.assertEqual("0a, 01, 07, 05, 09", playground.partial_keys.value)
        self.assertEqual("", playground.error.value)
        self.assertFalse(playground.writing_example)
        self.assertFalse(playground.refreshing)

        # all five children are added:
        self.assertEqual((10, 1, 7, 5, 9), playground.bytes)
        self.assertEqual((5, 5), (playground.added.max, playground.added.value))
        self.assertIn("<b>Node16</b>: 5 of 16 children", playground.view.value)
        self.assertEqual(
            ["01", "05", "07", "09", "0a"] + [""] * 11,
            entry_labels(playground.view.value, "art-keys"),
        )

    def test_first_example_chosen_again_after_own_keys_shows_its_keys(self) -> None:
        """After the partial keys of the first example were replaced by "0a, 01", choosing the first example in the
        dropdown writes its four keys into the field again and shows the view of the start.

        Would fail if the dropdown still stood on the first example while the field shows own keys, so that
        choosing this example changed nothing.
        """
        playground: NodeLayoutPlayground = NodeLayoutPlayground()
        first: str = next(iter(NODE_PRESETS))
        start: tuple[str, tuple[int, ...], int | None, int, int] = node_shown(
            playground
        )
        # the keys written by hand replace those of the first example:
        playground.partial_keys.value = "0a, 01"
        self.assertEqual(OWN_KEYS, playground.preset.value)
        self.assertEqual((10, 1), playground.bytes)

        # the first example, chosen again: its keys in the field, and the dropdown stays on it:
        playground.preset.value = first
        self.assertEqual(first, playground.preset.value)
        self.assertEqual("02, 00, 03, ff", playground.partial_keys.value)
        self.assertEqual("", playground.error.value)
        self.assertEqual(start, node_shown(playground))
        self.assertFalse(playground.writing_example)
        self.assertFalse(playground.refreshing)

    def test_entry_for_own_keys_changes_nothing_but_the_dropdown(self) -> None:
        """With 3 of 4 children of the first example added, choosing the entry for own keys in the dropdown leaves
        the field, the partial keys, the slider and the view as they are; the dropdown stays on the entry.

        Would fail if the entry for own keys were looked up among the examples, emptied the field, or added all
        children again.
        """
        playground: NodeLayoutPlayground = NodeLayoutPlayground()
        playground.added.value = 3
        before: tuple[str, tuple[int, ...], int | None, int, int] = node_shown(
            playground
        )
        # the entry for own keys, chosen in the dropdown:
        playground.preset.value = OWN_KEYS
        self.assertEqual(OWN_KEYS, playground.preset.value)
        self.assertEqual("02, 00, 03, ff", playground.partial_keys.value)
        self.assertEqual("", playground.error.value)
        self.assertEqual(before, node_shown(playground))
        self.assertFalse(playground.writing_example)
        self.assertFalse(playground.refreshing)

    def test_partial_key_given_twice_is_added_once(self) -> None:
        """The partial keys "05, 05, 5, 09, 05" give two children and a slider up to 2, without an error; five
        partial keys of which four are distinct stay in a Node4.

        Would fail if a duplicate were rejected as invalid input, got a step of its own on the slider, or counted
        towards the capacity of the node.
        """
        playground: NodeLayoutPlayground = NodeLayoutPlayground()
        playground.partial_keys.value = "05, 05, 5, 09, 05"
        # two children, the first of them 05:
        self.assertEqual("", playground.error.value)
        self.assertEqual((5, 9), playground.bytes)
        self.assertEqual((2, 2), (playground.added.max, playground.added.value))
        self.assertEqual(
            ["05", "09", "", ""], entry_labels(playground.view.value, "art-keys")
        )

        # four distinct partial keys among five:
        playground.partial_keys.value = "04, 03, 02, 01, 04"
        self.assertEqual((4, 4), (playground.added.max, playground.added.value))
        self.assertIn("<b>Node4</b>: 4 of 4 children", playground.view.value)

    def test_no_partial_keys(self) -> None:
        """An empty field of partial keys is valid: the slider goes up to 0 and the view shows an empty Node4, in
        which the lookup of 03 finds no child.

        Would fail if an empty list of partial keys were treated as invalid input, or if the view kept the node
        shown before.
        """
        playground: NodeLayoutPlayground = NodeLayoutPlayground()
        playground.partial_keys.value = ""
        # no error, and nothing to step through:
        self.assertEqual("", playground.error.value)
        self.assertEqual((), playground.bytes)
        self.assertEqual((0, 0), (playground.added.max, playground.added.value))

        # the empty node and the lookup in it:
        self.assertIn("<b>Node4</b>: 0 of 4 children", playground.view.value)
        self.assertEqual(["none"] * 4, entry_fills(playground.view.value, "art-keys"))
        self.assertIn("there is <b>no child</b>", playground.view.value)
        self.assertFalse(playground.refreshing)

    def test_partial_keys_entered_during_an_invalid_lookup_byte_add_all_children(
        self,
    ) -> None:
        """With 2 of 4 children added and the lookup byte "zz", choosing the example of 17 children keeps the error
        line and the view of the two children; the lookup byte 25 then shows the Node48 with all 17 children.

        Would fail if partial keys that were entered while the lookup byte was invalid kept the old number of
        children added, 2 of 17, when the lookup byte is corrected.
        """
        playground: NodeLayoutPlayground = NodeLayoutPlayground()
        playground.added.value = 2
        # the invalid lookup byte, and then the example of 17 children: the view keeps the two children:
        playground.lookup_byte.value = "zz"
        playground.preset.value = "17 children: a Node48"
        self.assertIn("is not a byte", playground.error.value)
        self.assertEqual(PAPER, playground.bytes)
        self.assertEqual((4, 2), (playground.added.max, playground.added.value))
        self.assertIn("<b>Node4</b>: 2 of 4 children", playground.view.value)

        # the valid lookup byte: no error, and all children of the 17 partial keys:
        playground.lookup_byte.value = "25"
        self.assertEqual("", playground.error.value)
        self.assertEqual(EVERY_37TH[:17], playground.bytes)
        self.assertEqual((17, 17), (playground.added.max, playground.added.value))
        self.assertIn("<b>Node48</b>: 17 of 48 children", playground.view.value)
