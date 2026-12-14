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
"""Tests that the numbers of the notebook Radix-Trie-Playground.ipynb are those its playground gives."""

from __future__ import annotations

import json
import re
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from system.playground.radix_trie_playground import (
    BITS_PER_LEVEL,
    KEY_BITS,
    POINTER_BYTES,
    Lookup,
    TrieShape,
    TrieStatistics,
    build_trie,
    key_sections,
    lookup_path,
    occupancy_by_level,
    statistics,
)
from system.playground.radix_trie_widgets import (
    DEFAULT_BITS_PER_LEVEL,
    DEFAULT_KEYS,
    DEFAULT_LOOKUP,
    NODE_HEIGHT,
    RadixTriePlayground,
    level_top,
    parse_key,
    parse_keys,
    tree_svg,
)

# the notebook that shows the playground:
NOTEBOOK: Path = Path(__file__).parents[3] / "notebooks" / "Radix-Trie-Playground.ipynb"
# the keys the playground starts with, and the key it looks up first:
KEYS: tuple[int, ...] = parse_keys(DEFAULT_KEYS)
LOOKUP: int = parse_key(DEFAULT_LOOKUP)


def notebook_cells() -> list[dict]:
    """Returns the cells of the notebook."""
    return json.loads(NOTEBOOK.read_text(encoding="utf-8"))["cells"]


def notebook_text() -> str:
    """Returns the text of the notebook's Markdown cells, each run of white space, a line break included, as one
    space."""
    return " ".join(
        " ".join("".join(cell["source"]).split())
        for cell in notebook_cells()
        if cell["cell_type"] == "markdown"
    )


def bits_of(key: int) -> str:
    """Returns a key as the notebook writes it in bits: all bits of the key, leading zeros included."""
    return "".join(key_sections(TrieShape(KEY_BITS), key))


def quoted(items: list[str]) -> str:
    """Returns sections of bits as the notebook lists them: each as code, separated by commas."""
    return ", ".join(f"`{item}`" for item in items)


def listed(numbers: list[int] | tuple[int, ...]) -> str:
    """Returns numbers as the notebook lists them, separated by commas."""
    return ", ".join(str(number) for number in numbers)


def way(bits_per_level: int, key: int, keys: tuple[int, ...] = KEYS) -> Lookup:
    """Returns the way of a key through the trie of the given keys with the given bits per level."""
    shape: TrieShape = TrieShape(bits_per_level)
    return lookup_path(build_trie(shape, keys), shape, key)


def children(lookup: Lookup) -> list[int]:
    """Returns the positions of the children a lookup follows, from the root down."""
    return [step.child for step in lookup.steps]


def sizes(bits_per_level: int, keys: tuple[int, ...] = KEYS) -> TrieStatistics:
    """Returns the sizes of the trie of the given keys with the given bits per level."""
    shape: TrieShape = TrieShape(bits_per_level)
    return statistics(build_trie(shape, keys), shape)


class NotebookNumbersTest(unittest.TestCase):
    """The numbers of the notebook's text, each computed by the playground, and each found in the text."""

    def setUp(self) -> None:
        """Reads the notebook's text."""
        self.text: str = notebook_text()

    def assert_quoted(self, *phrases: str) -> None:
        """Asserts that the notebook's text contains each phrase, white space compared as single spaces."""
        for phrase in phrases:
            self.assertIn(phrase, self.text)

    def test_start_values(self) -> None:
        """The playground starts with the keys 5, 23, 42, 180, 181, 200, with 2 bits per level, and looks up 180, as
        the notebook says, and its widgets show these values.

        Would fail if a default of the playground changed without the notebook's text.
        """
        # the defaults as the widgets show them:
        playground = RadixTriePlayground()
        self.assertEqual(
            (DEFAULT_KEYS, DEFAULT_BITS_PER_LEVEL, DEFAULT_LOOKUP),
            (
                playground.keys.value,
                playground.bits.value,
                playground.lookup_key.value,
            ),
        )
        self.assert_quoted(
            f"The playground starts with the keys {listed(KEYS)}, with {DEFAULT_BITS_PER_LEVEL} bits per level, and "
            f"looks up {LOOKUP}."
        )

    def test_shapes(self) -> None:
        """A key has 8 bits, so the keys go from 0 to 255; 1, 2, 4 or 8 bits per level give 8, 4, 2 or 1 levels and
        2, 4, 16 or 256 children per node; the bottom row of the picture shows the 256 leaves, from the leaf of key 0
        on the left to that of key 255 on the right; a pointer takes 8 bytes, as on a machine with addresses of 64
        bits.

        Would fail if the width of a key, the shapes on offer or the size of a pointer changed without the notebook's
        text.
        """
        shapes: list[TrieShape] = [TrieShape(bits) for bits in BITS_PER_LEVEL]
        # the keys and the shapes:
        self.assert_quoted(
            f"the whole numbers from 0 to {2**KEY_BITS - 1}, i.e. numbers of **{KEY_BITS} bits**",
            "how many bits of a key one level uses: "
            + " or ".join(listed(BITS_PER_LEVEL).rsplit(", ", 1)),
            f"as all {KEY_BITS} bits must be used: "
            + " or ".join(listed([shape.levels for shape in shapes]).rsplit(", ", 1))
            + " levels",
            "so "
            + " or ".join(listed([shape.fan_out for shape in shapes]).rsplit(", ", 1))
            + " children",
        )

        # the row of the leaves has one leaf per key in every shape, and the size of a pointer:
        leaves: int = 2**KEY_BITS
        for shape in shapes:
            self.assertEqual(
                leaves, len(occupancy_by_level(build_trie(shape, KEYS), shape)[-1])
            )
        self.assert_quoted(
            f"The bottom row shows the {leaves} leaves, the leaf of key 0 on the left and that of key {leaves - 1} on "
            "the right.",
            f"{POINTER_BYTES} bytes each, as on a machine with addresses of {8 * POINTER_BYTES} bits",
        )

    def test_levels_shown(self) -> None:
        """The slider of the levels shown goes from 0 to all levels of the trie: at 0 the view holds the key in bits
        and the picture of the trie, but no framed node, no coloured slot or line and no line on the leaf; at all 4
        levels it frames the leaf of the key and says what the leaf holds, as the notebook says.

        Would fail if the view at 0 levels already showed a part of the way, or if the last position of the slider
        stopped above the leaf, without the notebook's text.
        """
        playground = RadixTriePlayground()
        shape: TrieShape = TrieShape(DEFAULT_BITS_PER_LEVEL)
        self.assertEqual(
            (0, shape.levels), (playground.levels.min, playground.levels.max)
        )

        # no level shown: the key and the trie, no way yet:
        playground.levels.value = 0
        nothing: str = playground.view.value
        self.assertIn(f"key {LOOKUP} = ", nothing)
        self.assertEqual(1, nothing.count("<svg "))
        self.assertEqual(
            sum(shape.fan_out**level for level in range(shape.levels)),
            nothing.count('class="rt-node'),
        )
        for part in ("rt-path", "rt-slot", "rt-way", "leaf of the key"):
            self.assertNotIn(part, nothing)

        # all levels shown: one framed node per level, the framed leaf, and the line on the leaf:
        playground.levels.value = shape.levels
        everything: str = playground.view.value
        self.assertEqual(shape.levels + 1, everything.count(" rt-path"))
        self.assertEqual(
            1, len(re.findall(r'class="rt-leaf[^"]* rt-path"', everything))
        )
        self.assertIn(f"leaf of the key {LOOKUP}: it holds {LOOKUP}", everything)
        self.assert_quoted(
            "**Levels shown:** reveals the way level by level, from 0 (the key and the trie, no way yet) to all "
            "levels and the leaf."
        )

    def test_labels_of_the_slots(self) -> None:
        """With 2 bits per level the picture labels the four slots of the root 00, 01, 10, 11 from left to right, as
        the notebook says of a slot that is wide enough.

        Would fail if the picture labelled its slots in another way, e.g. with the numbers of the children, or not at
        all, without the notebook's text.
        """
        # the picture the playground starts with:
        shape: TrieShape = TrieShape(DEFAULT_BITS_PER_LEVEL)
        svg: ET.Element = ET.fromstring(
            tree_svg(
                shape,
                occupancy_by_level(build_trie(shape, KEYS), shape),
                way(DEFAULT_BITS_PER_LEVEL, LOOKUP),
                shape.levels,
            )
        )

        # the labels in the row of the root, from left to right:
        root: list[ET.Element] = sorted(
            (
                element
                for element in svg.iter()
                if element.get("class") == "rt-label"
                and level_top(0)
                <= float(element.get("y", ""))
                <= level_top(0) + NODE_HEIGHT
            ),
            key=lambda label: float(label.get("x", "")),
        )
        self.assertEqual(shape.fan_out, len(root))
        self.assert_quoted(
            "A slot that is wide enough shows the bits that select it: "
            f"{quoted([label.text or '' for label in root])} with {DEFAULT_BITS_PER_LEVEL} bits per level."
        )

    def test_way_of_180(self) -> None:
        """180 is ``10110100``; with 2 bits per level its sections are 10, 11, 01, 00, so the lookup follows the
        children 2, 3, 1, 0 through 4 levels and finds the key.

        Would fail if the sections or the children of the start key changed without the notebook's text.
        """
        shape: TrieShape = TrieShape(DEFAULT_BITS_PER_LEVEL)
        lookup: Lookup = way(DEFAULT_BITS_PER_LEVEL, LOOKUP)
        self.assertTrue(lookup.found)
        self.assert_quoted(
            f"{LOOKUP} is `{bits_of(LOOKUP)}` in bits. With {DEFAULT_BITS_PER_LEVEL} bits per level its sections are "
            f"{quoted(key_sections(shape, LOOKUP))}, so the lookup follows the children "
            f"{listed(children(lookup))}.",
            f"Move **levels shown** from 0 to {shape.levels} to follow it step by step.",
        )

    def test_neighbours_share_their_way(self) -> None:
        """181 is ``10110101`` with the sections 10, 11, 01, 01; its lookup follows the same children as that of 180
        on the first three levels and another child on the last.

        Would fail if 180 and 181 parted on another level than the notebook says.
        """
        neighbour: int = 181
        self.assertIn(neighbour, KEYS)
        # the two ways, child by child:
        own: list[int] = children(way(DEFAULT_BITS_PER_LEVEL, LOOKUP))
        other: list[int] = children(way(DEFAULT_BITS_PER_LEVEL, neighbour))
        self.assertEqual(own[:3], other[:3])
        self.assertNotEqual(own[3], other[3])
        self.assert_quoted(
            f"Look up {neighbour} (`{bits_of(neighbour)}`): its sections are "
            f"{quoted(key_sections(TrieShape(DEFAULT_BITS_PER_LEVEL), neighbour))}. It goes the same way as {LOOKUP} "
            "on the first three levels and leaves it only on the last one."
        )

    def test_key_that_is_not_stored(self) -> None:
        """7 is ``00000111`` and not stored: its lookup visits all 4 levels and ends in an empty leaf; all four nodes
        it visits are occupied, as 5 (``00000101``) shares its first three sections and so lies below each of them,
        and the leaf of 7 is not.

        Would fail if the lookup of a key that is not stored ended early, or if the grey nodes on its way were others
        than the notebook says.
        """
        absent, stored = 7, 5
        shape: TrieShape = TrieShape(DEFAULT_BITS_PER_LEVEL)
        self.assertNotIn(absent, KEYS)
        self.assertIn(stored, KEYS)

        # the way of 7: all levels, and no key at its end:
        lookup: Lookup = way(DEFAULT_BITS_PER_LEVEL, absent)
        self.assertFalse(lookup.found)
        self.assertEqual(shape.levels, len(lookup.steps))

        # the slots it follows are occupied where 5 goes the same way:
        self.assertEqual(
            [True, True, True, False],
            [step.occupied[step.child] for step in lookup.steps],
        )
        self.assertEqual(
            key_sections(shape, stored)[:3], key_sections(shape, absent)[:3]
        )

        # the positions of the nodes it visits in their levels, and of the leaf it ends in:
        positions: list[int] = [0]
        for step in lookup.steps:
            positions.append(positions[-1] * shape.fan_out + step.child)
        self.assertEqual(absent, positions[-1])

        # all four nodes are occupied, the leaf is not:
        occupancy: list[tuple[bool, ...]] = occupancy_by_level(
            build_trie(shape, KEYS), shape
        )
        self.assertEqual(
            [True, True, True, True, False],
            [row[position] for row, position in zip(occupancy, positions)],
        )

        # 5 alone makes these four nodes occupied:
        only_stored: list[tuple[bool, ...]] = occupancy_by_level(
            build_trie(shape, (stored,)), shape
        )
        self.assertEqual(
            [True, True, True, True, False],
            [row[position] for row, position in zip(only_stored, positions)],
        )
        self.assert_quoted(
            f"Look up {absent} (`{bits_of(absent)}`). The lookup still visits all {shape.levels} levels, as every "
            "node of this trie exists, and ends in an empty leaf. All four nodes it visits are grey, as "
            f"{stored} (`{bits_of(stored)}`) lies below them; only the leaf at the end is not.",
        )

    def test_way_of_180_in_the_other_shapes(self) -> None:
        """With 1 bit per level the way of 180 has 8 levels of 2 slots (children 1, 0, 1, 1, 0, 1, 0, 0), with 4 bits
        2 levels of 16 slots (children 11, 4), and with 8 bits a single node of 256 slots in which 180 selects slot
        180.

        Would fail if the children of 180 in another shape changed without the notebook's text.
        """
        # the ways with 1 and with 4 bits per level:
        narrow, wide, widest = TrieShape(1), TrieShape(4), TrieShape(8)
        narrow_children: list[int] = children(way(1, LOOKUP))
        wide_children: list[int] = children(way(4, LOOKUP))
        self.assertEqual(
            (narrow.levels, wide.levels), (len(narrow_children), len(wide_children))
        )

        # the single step with 8 bits per level:
        only: list[int] = children(way(8, LOOKUP))
        self.assertEqual(1, widest.levels)
        self.assert_quoted(
            f"With 1 bit the way of {LOOKUP} has {narrow.levels} levels of {narrow.fan_out} slots each (children "
            f"{listed(narrow_children)}), with 4 bits {wide.levels} levels of {wide.fan_out} slots (children "
            f"{listed(wide_children)}), and with 8 bits a single node of {widest.fan_out} slots in which {LOOKUP} "
            f"selects slot {listed(only)}."
        )

    def test_table_of_sizes(self) -> None:
        """Each row of the notebook's table gives, for 1, 2, 4 and 8 bits per level, the levels, the fan-out (the
        number of children of an inner node), and the inner nodes and pointers built in advance and on demand for the
        six start keys: 255 / 510 and 30 / 60, 85 / 340 and 14 / 56, 17 / 272 and 6 / 96, 1 / 256 and 1 / 256.

        Would fail if a number of the table differed from what the playground shows for the start keys.
        """
        # the rows of the table, as the notebook writes them:
        rows: list[tuple[int, ...]] = [
            tuple(int(number) for number in row)
            for row in re.findall(
                r"\| (\d+) \| (\d+) \| (\d+) \| (\d+) / (\d+) \| (\d+) / (\d+) \|",
                self.text,
            )
        ]

        # the rows the playground computes, one per shape:
        expected: list[tuple[int, ...]] = []
        for bits_per_level in BITS_PER_LEVEL:
            shape: TrieShape = TrieShape(bits_per_level)
            numbers: TrieStatistics = sizes(bits_per_level)
            expected.append(
                (
                    bits_per_level,
                    shape.levels,
                    shape.fan_out,
                    numbers.built_inner_nodes,
                    numbers.built_pointers,
                    numbers.on_demand_inner_nodes,
                    numbers.on_demand_pointers,
                )
            )
        self.assertEqual(expected, rows)
        self.assert_quoted(
            "| Bits per level | Levels | Fan-out | Built in advance: inner nodes / pointers | On demand: inner nodes "
            "/ pointers |",
            "For the six keys the playground starts with:",
        )
        self.assertEqual(6, len(KEYS))

    def test_which_shape_is_smallest(self) -> None:
        """Built in advance, the single node of 256 pointers is the smallest trie, and every shape has the same 256
        leaves; on demand, 2 bits per level need the fewest pointers (56) for the six start keys, the 4 pointers of
        each of the 14 grey inner nodes of the picture, while its 6 grey leaves have no pointers; the wide node needs
        all its 256 pointers although only six of them are used.

        Would fail if another shape needed the fewest pointers than the notebook names, or if the picture showed
        other numbers of grey inner nodes or grey leaves than the notebook asks to count.
        """
        all_sizes: dict[int, TrieStatistics] = {
            bits_per_level: sizes(bits_per_level) for bits_per_level in BITS_PER_LEVEL
        }
        # built in advance: the fewer levels, the fewer inner nodes and pointers, above the same leaves:
        built: list[int] = [all_sizes[bits].built_pointers for bits in BITS_PER_LEVEL]
        self.assertEqual(sorted(built, reverse=True), built)
        self.assertEqual(
            {2**KEY_BITS}, {numbers.built_leaves for numbers in all_sizes.values()}
        )
        self.assert_quoted(
            f"one node of {built[-1]} pointers is the smallest trie",
            f"Narrow levels only add nodes above the same {2**KEY_BITS} leaves.",
        )

        # on demand: one shape needs fewer pointers than every other:
        on_demand: dict[int, int] = {
            bits: numbers.on_demand_pointers for bits, numbers in all_sizes.items()
        }
        best: int = min(on_demand, key=lambda bits: on_demand[bits])
        self.assertEqual(1, list(on_demand.values()).count(on_demand[best]))

        # the pointers of that shape: one per child of each grey inner node of the picture:
        shape: TrieShape = TrieShape(best)
        occupancy: list[tuple[bool, ...]] = occupancy_by_level(
            build_trie(shape, KEYS), shape
        )
        grey: int = sum(sum(row) for row in occupancy[:-1])
        self.assertEqual(all_sizes[best].on_demand_inner_nodes, grey)
        self.assertEqual(on_demand[best], grey * shape.fan_out)

        # the grey leaves of the picture, one per stored key, which add no pointers:
        grey_leaves: int = sum(occupancy[-1])
        self.assertEqual(all_sizes[best].on_demand_leaves, grey_leaves)
        self.assertEqual(
            (DEFAULT_BITS_PER_LEVEL, 14, 4, 56, 6),
            (best, grey, shape.fan_out, on_demand[best], grey_leaves),
        )
        self.assert_quoted(
            f"With these six keys, {best} bits per level need the fewest pointers ({on_demand[best]}): count the "
            f"{grey} grey inner nodes of the picture, {shape.fan_out} pointers each; the {grey_leaves} grey leaves "
            "have no pointers."
        )

        # the wide node: all its pointers, of which one per stored key is used:
        used: int = sum(way(8, LOOKUP).steps[0].occupied)
        self.assertEqual(6, used)
        self.assert_quoted(
            f"The single wide node still needs all its {on_demand[8]} pointers, although only six of them are used."
        )

    def test_one_key(self) -> None:
        """With only 180 stored, a trie built on demand needs 8 nodes with 16 pointers at 1 bit per level, 4 nodes
        with 16 pointers at 2 bits, 2 nodes with 32 pointers at 4 bits and 1 node with 256 pointers at 8 bits.

        Would fail if the on-demand numbers of a single key changed without the notebook's text.
        """
        one: dict[int, TrieStatistics] = {
            bits_per_level: sizes(bits_per_level, (LOOKUP,))
            for bits_per_level in BITS_PER_LEVEL
        }
        self.assert_quoted(
            f"Store only {LOOKUP}: on demand, 1 bit per level needs {one[1].on_demand_inner_nodes} nodes with "
            f"{one[1].on_demand_pointers} pointers, 2 bits {one[2].on_demand_inner_nodes} nodes with "
            f"{one[2].on_demand_pointers} pointers, 4 bits {one[4].on_demand_inner_nodes} nodes with "
            f"{one[4].on_demand_pointers} pointers, and 8 bits {one[8].on_demand_inner_nodes} node with "
            f"{one[8].on_demand_pointers} pointers."
        )

    def test_all_keys(self) -> None:
        """With all 256 keys stored, the on-demand numbers of every shape equal the numbers built in advance; with
        the six start keys they are smaller for every shape but the single wide node.

        Would fail if a trie built on demand for every key had other nodes than the trie built in advance.
        """
        every_key: tuple[int, ...] = tuple(range(2**KEY_BITS))
        for bits_per_level in BITS_PER_LEVEL:
            with self.subTest(bits_per_level=bits_per_level):
                # all keys: both variants have the same nodes, pointers and leaves:
                full: TrieStatistics = sizes(bits_per_level, every_key)
                self.assertEqual(
                    (full.built_inner_nodes, full.built_pointers, full.built_leaves),
                    (
                        full.on_demand_inner_nodes,
                        full.on_demand_pointers,
                        full.on_demand_leaves,
                    ),
                )

                # the six start keys: fewer pointers on demand, unless the trie is a single node:
                start: TrieStatistics = sizes(bits_per_level)
                if TrieShape(bits_per_level).levels > 1:
                    self.assertLess(start.on_demand_pointers, start.built_pointers)
        self.assert_quoted(
            f"with all {len(every_key)} keys stored they are equal",
        )


class NotebookCellsTest(unittest.TestCase):
    """The code cells of the notebook."""

    def test_widget_cell_shows_the_playground(self) -> None:
        """One code cell imports ``RadixTriePlayground`` from ``system.playground.radix_trie_widgets`` and ends with
        the playground's widget.

        Would fail if the notebook built the playground from another module or held logic of its own.
        """
        sources: list[str] = [
            "".join(cell["source"])
            for cell in notebook_cells()
            if cell["cell_type"] == "code"
        ]
        self.assertIn(
            "from system.playground.radix_trie_widgets import RadixTriePlayground\n\n"
            "RadixTriePlayground().widget",
            sources,
        )
