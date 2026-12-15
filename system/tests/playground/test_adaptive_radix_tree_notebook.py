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
"""Tests that the numbers of the notebook Adaptive-Radix-Tree-Playground.ipynb, on the adaptive radix tree (ART), are
those its playground gives."""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path
from typing import cast

from system.indexes.adaptive_radix_tree import (
    HEADER_BYTES,
    NODE_TYPES,
    PARTIAL_KEYS,
    POINTER_BYTES,
    AdaptiveRadixTree,
    Descended,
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
    ValueReplaced,
)
from system.playground.adaptive_radix_tree_playground import (
    BOTH,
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
    PlacedNode,
    TreeLayout,
    VariantSizes,
    build_node,
    build_tree,
    insert_steps,
    key_bytes,
    layout,
    lookup_path,
    sizes,
)
from system.playground.adaptive_radix_tree_widgets import (
    DEFAULT_LOOKUP,
    DEFAULT_NODE_LOOKUP,
    NODE_PRESETS,
    OWN_KEYS,
    PASSED_COLOUR,
    PRESETS,
    AdaptiveRadixTreePlayground,
    NodeLayoutPlayground,
    child_label,
    node_bytes_text,
    node_layout_svg,
    node_lookup_text,
    parse_bytes,
    parse_key,
    parse_keys,
)

# the notebook that shows the playground:
NOTEBOOK: Path = (
    Path(__file__).parents[3] / "notebooks" / "Adaptive-Radix-Tree-Playground.ipynb"
)
# the example the tree view starts with, its keys, and the key it looks up first:
FIRST_EXAMPLE: str = next(iter(PRESETS))
KEYS: tuple[int, ...] = parse_keys(PRESETS[FIRST_EXAMPLE])
LOOKUP: int = parse_key(DEFAULT_LOOKUP)
# the partial keys the node view starts with, and the byte it looks up first:
NODE_BYTES: tuple[int, ...] = parse_bytes(next(iter(NODE_PRESETS.values())))
NODE_LOOKUP: int = parse_bytes(DEFAULT_NODE_LOOKUP)[0]
# small numbers as the notebook writes them in words:
WORDS: tuple[str, ...] = (
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
)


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


def table_rows(header: str) -> list[tuple[str, ...]]:
    """Returns the rows of the notebook's Markdown table with the given header line, each as the texts of its
    cells; an empty list if the notebook has no such table."""
    lines: list[str] = [
        line.strip()
        for cell in notebook_cells()
        if cell["cell_type"] == "markdown"
        for line in "".join(cell["source"]).split("\n")
    ]
    if header not in lines:
        return []
    rows: list[tuple[str, ...]] = []
    # the rows follow the header and the line of dashes below it, up to the first line that is no row:
    for line in lines[lines.index(header) + 2 :]:
        if not line.startswith("|"):
            break
        rows.append(tuple(part.strip() for part in line.strip("|").split("|")))
    return rows


def written(key: int) -> str:
    """Returns a key as the notebook writes it: as code, in hexadecimal digits after the prefix 0x."""
    return f"`0x{key_bytes(key).hex()}`"


def quoted(partial_keys: list[int] | tuple[int, ...]) -> list[str]:
    """Returns bytes as the notebook writes them: each as code, in two hexadecimal digits."""
    return [f"`{byte:02x}`" for byte in partial_keys]


def listed(items: list[str]) -> str:
    """Returns items as the notebook lists them in a sentence: separated by commas, the last one after "and"."""
    return ", ".join(items[:-1]) + " and " + items[-1]


def node_example(children: int) -> tuple[int, ...]:
    """Returns the partial keys of the example of the node view with the given number of children."""
    name: str = next(
        name for name in NODE_PRESETS if name.startswith(f"{children} children")
    )
    return parse_bytes(NODE_PRESETS[name])


def key_example(number_of_keys: int) -> tuple[str, tuple[int, ...]]:
    """Returns the name and the keys of the first example of the tree view with the given number of keys."""
    return next(
        (name, parse_keys(text))
        for name, text in PRESETS.items()
        if len(parse_keys(text)) == number_of_keys
    )


def key_bytes_read(
    node: InnerNode[int], byte: int
) -> tuple[list[int], int | None, bool]:
    """Returns what a search from the left reads in the sorted key bytes of a node: the key bytes smaller than the
    byte looked up, the key byte at which the search stops (None if there is none), and whether that is the byte
    looked up."""
    key_bytes_of_node: list[int] = [key for key, _ in node.children()]
    passed: list[int] = [key for key in key_bytes_of_node if key < byte]
    rest: list[int] = key_bytes_of_node[len(passed) :]
    stop: int | None = rest[0] if rest else None
    return passed, stop, stop == byte


def grown_at(keys: tuple[int, ...]) -> dict[int, tuple[str, str]]:
    """Returns the inserts of the given keys at which a node is replaced by a larger one: the number of the insert,
    from 1, with the types of the node before and after."""
    return {
        number: (event.from_type, event.to_type)
        for number, step in enumerate(insert_steps(keys), start=1)
        for event in step.events
        if isinstance(event, NodeGrown)
    }


def bytes_per_key_bound() -> int:
    """Returns the bytes per key that the inner nodes never exceed, by the argument of the paper: every leaf gets a
    budget of bytes, and an inner node pays its size from the budgets of its children and must have one budget left
    for its own parent. A node of ``s`` bytes with ``c`` children can do so if the budget is at least
    ``s / (c - 1)``; the bound is the largest of these quotients over the node types, each with the fewest children
    a node of the type can have."""
    quotients: list[int] = []
    # the fewest children: 2 for the smallest type, and one more than the capacity of the next smaller type:
    fewest: int = 2
    for node_type in NODE_TYPES:
        # rounded up, so that a whole number of bytes is enough:
        quotients.append(-(-node_type.BYTES // (fewest - 1)))
        fewest = node_type.CAPACITY + 1
    return max(quotients)


def signed_key_bytes(number: int) -> bytes:
    """Returns the binary-comparable key of a whole number with a sign, as the paper transforms it: the number in
    the two's complement of :data:`KEY_BYTES` bytes, with its sign bit flipped, most significant byte first.
    """
    bits: int = 8 * KEY_BYTES
    return ((number % 2**bits) ^ 2 ** (bits - 1)).to_bytes(KEY_BYTES, "big")


def keys_in_order(tree: AdaptiveRadixTree[int]) -> list[bytes]:
    """Returns the keys of a tree as a walk finds them that visits the children of every node in the order in which
    the node lists them."""
    found: list[bytes] = []
    # a stack of the nodes still to visit, the next one on top, so the children go on it in reverse order:
    to_visit: list[InnerNode[int] | Leaf[int]] = (
        [tree.root] if tree.root is not None else []
    )
    while to_visit:
        node: InnerNode[int] | Leaf[int] = to_visit.pop()
        if isinstance(node, Leaf):
            found.append(node.key)
        else:
            to_visit.extend(child for _, child in reversed(node.children()))
    return found


def variant(keys: tuple[int, ...], name: str) -> VariantSizes:
    """Returns the sizes of the variant with the given name for the given keys."""
    return next(sizes_of for sizes_of in sizes(keys) if sizes_of.name == name)


class NodeNumbersTest(unittest.TestCase):
    """The numbers of the notebook's text on a single node, each computed by the playground, and each found in the
    text."""

    def setUp(self) -> None:
        """Reads the notebook's text."""
        self.text: str = notebook_text()

    def assert_quoted(self, *phrases: str) -> None:
        """Asserts that the notebook's text contains each phrase, white space compared as single spaces."""
        for phrase in phrases:
            self.assertIn(phrase, self.text)

    def test_table_of_node_sizes(self) -> None:
        """The table of the four node types gives for each its range of children (2 to 4, 5 to 16, 17 to 48, 49 to
        256), its arrays and its bytes as a sum: 52, 160, 656 and 2064.

        Would fail if a capacity, the size of a header or of a pointer, or the sum the node view shows for a type
        changed without the notebook's table.
        """
        expected: list[tuple[str, ...]] = []
        fewest: int = 2
        for node_type in NODE_TYPES:
            # a node with the fewest and with the most children of the range has this type:
            capacity: int = node_type.CAPACITY
            smallest: InnerNode[int] = build_node(range(fewest))
            self.assertEqual(
                (node_type, node_type),
                (type(smallest), type(build_node(range(capacity)))),
            )

            # the sum the node view shows adds up to the bytes of the type:
            sum_text: str = node_bytes_text(smallest).removesuffix(" bytes")
            terms, total = sum_text.split(" = ")
            products: list[list[int]] = [
                [int(factor) for factor in term.split(" · ")]
                for term in terms.split(" + ")
            ]
            self.assertEqual(
                node_type.BYTES,
                sum(product[0] * (product[1:] or [1])[0] for product in products),
            )
            self.assertEqual(str(node_type.BYTES), total)

            # the arrays of the type, as the table names them:
            if node_type is Node256:
                arrays: str = f"{capacity} pointers"
            elif node_type is Node48:
                arrays = f"child index of {PARTIAL_KEYS} entries, one byte each, and {capacity} pointers"
            else:
                arrays = f"{capacity} key bytes, {capacity} pointers"
            expected.append(
                (node_type.__name__, f"{fewest} to {capacity}", arrays, sum_text)
            )
            fewest = capacity + 1

        # the rows of the notebook, and the sizes the docstring of this test names:
        self.assertEqual(expected, table_rows("| Type | Children | Arrays | Bytes |"))
        self.assertEqual(
            [52, 160, 656, 2064], [node_type.BYTES for node_type in NODE_TYPES]
        )

    def test_smallest_node_has_two_children(self) -> None:
        """Every inner node of the trees of all examples has at least two children, as the notebook says of lazy
        expansion and path compression, so the table lets the range of a Node4 begin at 2.

        Would fail if an insert left an inner node with a single child.
        """
        for name, text in PRESETS.items():
            with self.subTest(example=name):
                placed: TreeLayout = layout(build_tree(parse_keys(text)))
                self.assertGreaterEqual(
                    min(len(node.child_bytes) for node in placed.nodes), 2
                )
        self.assert_quoted(
            "With lazy expansion and path compression, every inner node has at least two children."
        )

    def test_header_pointers_and_node_types(self) -> None:
        """A node has a header of 16 bytes and pointers of 8 bytes; the four types hold at most 4, 16, 48 or 256
        children, the largest one pointer per value of a byte; the child index of a Node48 takes 256 bytes, one per
        value of a byte, where a sequence of 256 bits would take 32.

        Would fail if a constant of the layout or a capacity changed without the notebook's text.
        """
        capacities: list[str] = [str(node_type.CAPACITY) for node_type in NODE_TYPES]
        # the four types and the sizes of the layout:
        self.assert_quoted(
            f"for at most {', '.join(capacities[:-1])} or {capacities[-1]} children",
            f"starts with a **header** of {HEADER_BYTES} bytes",
            f"With pointers of {POINTER_BYTES} bytes, the paper gives these sizes:",
            f"{HEADER_BYTES} bytes of header and pointers of {POINTER_BYTES} bytes",
        )

        # the largest type is the node of a plain radix trie, with one pointer per value of a byte:
        self.assertEqual(PARTIAL_KEYS, Node256.CAPACITY)
        self.assert_quoted(
            f"an array of {PARTIAL_KEYS} pointers, one per value of a byte",
            f"| Node256 | at position `b` | {PARTIAL_KEYS} pointers, also for children that do not exist |",
            f"- **Node256:** an array of {Node256.CAPACITY} pointers.",
        )

        # the child index: one entry of one byte per value of a byte, against one bit per value:
        index_bytes: int = len(Node48[int]().child_index)
        self.assertEqual(
            Node48.BYTES - HEADER_BYTES - Node48.CAPACITY * POINTER_BYTES, index_bytes
        )
        self.assert_quoted(
            f"| Node48 | at the position that entry `b` of a child index holds | a child index of {index_bytes} "
            "bytes |",
            f"one entry of one byte for each of the {index_bytes} values of a byte",
            f"an array of {Node48.CAPACITY} pointers, or is empty",
            f"That costs {index_bytes} bytes instead of {index_bytes // 8}",
        )

        # the two types with key bytes:
        self.assert_quoted(
            f"| Node16, Node4 | next to the key byte `b` | a search among up to {Node16.CAPACITY} or "
            f"{Node4.CAPACITY} key bytes |",
            f"- **Node4:** an array of {Node4.CAPACITY} **key bytes**, sorted, and an array of {Node4.CAPACITY} "
            "**pointers** at the same positions.",
            f"- **Node16:** the same with {Node16.CAPACITY} key bytes and {Node16.CAPACITY} pointers.",
            f"the paper compares all {Node16.CAPACITY} at once",
        )

    def test_start_values_of_the_node_view(self) -> None:
        """The node view starts with the partial keys 02, 00, 03 and ff, all four children added, and the lookup of
        03, as the notebook says, and its widgets show these values.

        Would fail if the first example of the node view or its lookup byte changed without the notebook's text.
        """
        # the defaults as the widgets show them:
        playground = NodeLayoutPlayground()
        self.assertEqual(
            (next(iter(NODE_PRESETS.values())), DEFAULT_NODE_LOOKUP, len(NODE_BYTES)),
            (
                playground.partial_keys.value,
                playground.lookup_byte.value,
                playground.added.value,
            ),
        )
        self.assertIn("the example of the paper", cast(str, playground.preset.value))
        self.assert_quoted(
            f"The view starts with the example of the paper: the partial keys {listed(quoted(NODE_BYTES))}, added "
            f"in this order, and the lookup of {quoted([NODE_LOOKUP])[0]}."
        )

    def test_bytes_and_pointers_as_the_node_view_writes_them(self) -> None:
        """The node view writes a byte as two hexadecimal digits, from 00 to ff, which is 255 as a decimal number,
        and a pointer as an arrow with the byte of its child: the pointer to the child ff of the node the view
        starts with reads →ff, and the 17 pointers of a Node48 are arrows as well. In a Node256 a pointer in use is
        a dot: the node of 49 children shows 49 dots and no arrow.

        Would fail if the largest byte, the digits the view reads for it, or the way the view labels a pointer of a
        node type changed without the notebook's text.
        """
        # the smallest and the largest byte, as the view reads and writes them:
        largest: int = PARTIAL_KEYS - 1
        self.assertEqual(255, largest)
        self.assertEqual((0, largest), parse_bytes("00 ff"))
        with self.assertRaises(ValueError):
            parse_bytes(f"{largest + 1:02x}")

        # the pointer to the child of the largest byte in the node the view starts with:
        node: InnerNode[int] = build_node(NODE_BYTES)
        self.assertIn(largest, NODE_BYTES)
        arrow: str = child_label(node.find_child(largest))
        self.assertEqual("→ff", arrow)
        self.assertIn(f">{arrow}<", node_layout_svg(node))
        self.assert_quoted(
            f"It writes a byte as two **hexadecimal digits**, from {quoted([0])[0]} to {quoted([largest])[0]} "
            f"({largest} as a decimal number), and a pointer as an arrow with the byte of its child, e.g. "
            f"`{arrow}`. In a Node256, where the position of a pointer already is the byte, a pointer in use is "
            "a dot."
        )

        # a Node48 writes each of its pointers as an arrow, and none as a dot:
        with_index: InnerNode[int] = build_node(node_example(Node16.CAPACITY + 1))
        self.assertIsInstance(with_index, Node48)
        drawn_index: str = node_layout_svg(with_index)
        self.assertEqual(
            (Node16.CAPACITY + 1, 0),
            (drawn_index.count(">→"), drawn_index.count(">•<")),
        )

        # a Node256 writes each pointer in use as a dot, and none as an arrow:
        children: int = Node48.CAPACITY + 1
        pointers_only: InnerNode[int] = build_node(node_example(children))
        self.assertIsInstance(pointers_only, Node256)
        drawn_pointers: str = node_layout_svg(pointers_only)
        self.assertEqual(
            (children, 0), (drawn_pointers.count(">•<"), drawn_pointers.count("→"))
        )

    def test_sorted_key_bytes(self) -> None:
        """The Node4 of the start values keeps its key bytes as 00, 02, 03, ff; the lookup of 03 passes 00 and 02
        and finds 03; the lookup of 04 passes 00, 02 and 03 and stops at ff, which is no match.

        Would fail if a Node4 kept its key bytes in the order of their arrival, or if the picture marked other key
        bytes for a search than the notebook names.
        """
        node: InnerNode[int] = build_node(NODE_BYTES)
        self.assertIsInstance(node, Node4)
        in_node: list[int] = [byte for byte, _ in node.children()]
        self.assertNotEqual(list(NODE_BYTES), in_node)

        # the lookup the view starts with: it finds its byte:
        passed, stop, found = key_bytes_read(node, NODE_LOOKUP)
        self.assertTrue(found)
        self.assertIsNotNone(node.find_child(NODE_LOOKUP))
        self.assertEqual(
            len(passed), node_layout_svg(node, NODE_LOOKUP).count(PASSED_COLOUR)
        )
        looked_up: str = quoted([NODE_LOOKUP])[0]
        self.assert_quoted(
            f"The Node4 keeps its key bytes as {', '.join(quoted(in_node))}, whatever the order",
            f"The lookup of {looked_up} passes {listed(quoted(passed))} and finds {looked_up}.",
        )

        # the lookup of a byte that has no child: it stops at the first greater key byte:
        absent: int = 0x04
        passed, stop, found = key_bytes_read(node, absent)
        self.assertFalse(found)
        self.assertIsNone(node.find_child(absent))
        self.assertIsNotNone(stop)
        self.assertEqual(
            len(passed) + 1, node_layout_svg(node, absent).count(PASSED_COLOUR)
        )
        self.assert_quoted(
            f"Look up {quoted([absent])[0]}: the search passes {listed(quoted(passed))} and stops at "
            f"{quoted([cast(int, stop)])[0]}, the first key byte that is greater."
        )

    def test_node4_grows_to_node16(self) -> None:
        """The example with 5 children is a Node4 after 4 children and a Node16 after 5: the same arrays, four
        times as long, and 160 bytes instead of 52.

        Would fail if a Node4 took a fifth child, or if the size of a Node16 changed without the notebook's text.
        """
        partial_keys: tuple[int, ...] = node_example(Node4.CAPACITY + 1)
        before: InnerNode[int] = build_node(partial_keys[: Node4.CAPACITY])
        after: InnerNode[int] = build_node(partial_keys)
        self.assertEqual((Node4, Node16), (type(before), type(after)))

        # both types show key bytes and pointers; the larger has four times the places:
        for node in (before, after):
            picture: str = node_layout_svg(node)
            self.assertIn("art-keys", picture)
            self.assertIn("art-pointers", picture)
        self.assertEqual(4, after.CAPACITY // before.CAPACITY)
        self.assert_quoted(
            f"Choose the example with {len(partial_keys)} children and move **children added** from "
            f"{Node4.CAPACITY} to {len(partial_keys)}: the node becomes a Node16 with the same two kinds of arrays, "
            f"four times as long. It takes {after.BYTES} bytes instead of {before.BYTES}."
        )

    def test_node16_grows_to_node48(self) -> None:
        """The example with 17 children is a Node16 with key bytes after 16 children and a Node48 with a child
        index after 17; its child index holds 3 at position 25, a hexadecimal number that is 37 as a decimal number,
        and is empty at position 26; its first 16 pointers are sorted, and the 17th leads to 50, which is not the
        greatest byte.

        Would fail if the child index of the example held other positions than the notebook names, if the decimal
        number the notebook gives for the position were not that of the byte, or if a Node48 sorted its pointers.
        """
        partial_keys: tuple[int, ...] = node_example(Node16.CAPACITY + 1)
        before: InnerNode[int] = build_node(partial_keys[: Node16.CAPACITY])
        after: InnerNode[int] = build_node(partial_keys)
        self.assertEqual((Node16, Node48), (type(before), type(after)))

        # the key bytes are gone, a child index is there:
        self.assertIn("art-keys", node_layout_svg(before))
        self.assertNotIn("art-keys", node_layout_svg(after))
        self.assertIn("art-index", node_layout_svg(after))
        self.assert_quoted(
            f"Choose the example with {len(partial_keys)} children and move the slider from {Node16.CAPACITY} to "
            f"{len(partial_keys)}: the key bytes are gone."
        )

        # the two lookups of the notebook: a byte with a child and a byte without:
        node: Node48[int] = cast(Node48[int], after)
        present, absent = 0x25, 0x26
        position: int | None = node.child_index[present]
        self.assertIsNotNone(position)
        self.assertIsNone(node.child_index[absent])

        # the notebook names the position of the byte with a child in hexadecimal digits and as a decimal number:
        # the decimal number is the one the sentence of the node view on this lookup names for the byte 25:
        named: re.Match[str] | None = re.search(
            r"position (\d+) \(hexadecimal 25\) holds (\d+),",
            node_lookup_text(node, parse_bytes("25")[0]),
        )
        assert named is not None, "the sentence names the position of the byte"
        self.assertEqual(("37", str(position)), named.groups())
        self.assertEqual(int(named.group(1)), present)
        self.assert_quoted(
            f"Look up {quoted([present])[0]}: the child index holds {position} at position {quoted([present])[0]} "
            f"(hexadecimal; that is position {named.group(1)} as a decimal number), so the child is the pointer at "
            f"position {position}. Look up {quoted([absent])[0]}: its entry is empty, so there is no child, after "
            "a single array access."
        )

        # the pointers: those of the Node16 in the order of their bytes, then the last child added:
        pointers: list[str] = [child_label(child) for child in node.child_pointers]
        from_node16: list[str] = pointers[: Node16.CAPACITY]
        self.assertEqual(sorted(from_node16), from_node16)
        self.assertEqual(Node16.CAPACITY + 1, len(pointers))
        self.assertLess(partial_keys[-1], max(partial_keys))
        self.assert_quoted(
            f"In the same Node48 the first {Node16.CAPACITY} pointers are sorted, as they came from the Node16, "
            f"and the {len(pointers)}th, `{pointers[-1]}`, stands behind them although "
            f"{quoted([partial_keys[-1]])[0]} is not the greatest byte."
        )

    def test_node48_grows_to_node256(self) -> None:
        """The example with 49 children is a Node48 with a child index after 48 children and a Node256 without one
        after 49, which takes 2064 bytes with 49 pointers in use.

        Would fail if a Node48 took a 49th child, or if the size of a Node256 changed without the notebook's text.
        """
        partial_keys: tuple[int, ...] = node_example(Node48.CAPACITY + 1)
        before: InnerNode[int] = build_node(partial_keys[: Node48.CAPACITY])
        after: InnerNode[int] = build_node(partial_keys)
        self.assertEqual((Node48, Node256), (type(before), type(after)))

        # the child index is gone, and every pointer in use stands at the position of its byte:
        self.assertIn("art-index", node_layout_svg(before))
        self.assertNotIn("art-index", node_layout_svg(after))
        node: Node256[int] = cast(Node256[int], after)
        in_use: list[int] = [
            position
            for position, child in enumerate(node.child_pointers)
            if child is not None
        ]
        self.assertEqual(sorted(partial_keys), in_use)
        self.assert_quoted(
            f"Choose the example with {len(partial_keys)} children and move the slider from {Node48.CAPACITY} to "
            f"{len(partial_keys)}: the child index is gone as well, and a pointer stands at the position of its "
            f"byte. The node takes {after.BYTES} bytes, of which {len(in_use)} pointers are in use."
        )

    def test_bytes_per_child(self) -> None:
        """A full Node4 takes 13 bytes per child, a full Node16 10, a full Node48 about 13.7 and a full Node256
        about 8.1; a Node256 with 49 children, the fewest it can have, takes about 42.

        Would fail if the size or the capacity of a node type changed without the notebook's text.
        """
        # the bytes per child of a full node of each type:
        full: dict[str, float] = {
            node_type.__name__: node_type.BYTES / node_type.CAPACITY
            for node_type in NODE_TYPES
        }
        self.assertEqual((13.0, 10.0), (full["Node4"], full["Node16"]))
        self.assert_quoted(
            f"a Node4 with {Node4.CAPACITY} children takes {full['Node4']:.0f} bytes per child, a Node16 with "
            f"{Node16.CAPACITY} children {full['Node16']:.0f}, a Node48 with {Node48.CAPACITY} children about "
            f"{full['Node48']:.1f}, and a Node256 with {Node256.CAPACITY} children about {full['Node256']:.1f}."
        )

        # the largest type with the fewest children it can have:
        fewest: int = Node48.CAPACITY + 1
        self.assertIsInstance(build_node(range(fewest)), Node256)
        self.assert_quoted(
            f"a Node256 with {fewest} children takes about {Node256.BYTES / fewest:.0f} bytes per child."
        )


class TreeNumbersTest(unittest.TestCase):
    """The numbers of the notebook's text on inserts and lookups, each computed by the playground, and each found
    in the text."""

    def setUp(self) -> None:
        """Reads the notebook's text and inserts the keys of the first example."""
        self.text: str = notebook_text()
        self.steps: tuple[InsertStep, ...] = insert_steps(KEYS)

    def assert_quoted(self, *phrases: str) -> None:
        """Asserts that the notebook's text contains each phrase, white space compared as single spaces."""
        for phrase in phrases:
            self.assertIn(phrase, self.text)

    def bottom_node(self, inserts: int) -> PlacedNode:
        """Returns the lowest inner node of the tree after the given number of inserts of the first example."""
        return max(layout(build_tree(KEYS[:inserts])).nodes, key=lambda node: node.row)

    def test_keys_of_the_playground(self) -> None:
        """A key has 32 bits, i.e. 4 bytes, and goes from 0 to 4,294,967,295; `0x01020304` has the bytes 01, 02, 03,
        04; 66000 is `0x000101d0`; a key given twice is inserted once, and storing a key again replaces its value;
        the playground stores at most 64 keys; a prefix has at most 3 bytes.

        Would fail if the length of a key or the limit of the keys changed without the notebook's text, or if the
        two ways to write a key gave different keys.
        """
        # the range of the keys: the largest is a key, the next number is not:
        largest: int = 2 ** (8 * KEY_BYTES) - 1
        self.assertEqual(largest, parse_key(str(largest)))
        with self.assertRaises(ValueError):
            parse_key(str(largest + 1))
        self.assert_quoted(
            f"whole numbers of **{8 * KEY_BYTES} bits**, from 0 to {largest:,}.",
            f"**{KEY_BYTES} bytes**, most significant byte first",
        )

        # the two examples of a key in hexadecimal digits:
        key, decimal = 0x01020304, 66000
        self.assertEqual(decimal, parse_key(f"0x{key_bytes(decimal).hex()}"))
        self.assert_quoted(
            f"{written(key)} is the key with the bytes {', '.join(quoted(tuple(key_bytes(key))))}.",
            f"a decimal number (`{decimal}`) or in hexadecimal digits with the prefix `0x` ({written(decimal)})",
        )

        # a key given twice: one insert in the playground, and a new value in the index:
        self.assertEqual(len(KEYS), len(insert_steps(KEYS + KEYS)))
        tree: AdaptiveRadixTree[int] = build_tree(KEYS)
        again: list[InsertEvent] = tree.put(key_bytes(KEYS[0]), 1).events
        self.assertIsInstance(again[-1], ValueReplaced)
        self.assertEqual([1], list(tree.get(key_bytes(KEYS[0]))))
        self.assert_quoted(
            "A key given twice is inserted once.",
            "**One value per key.** Storing a key again replaces its value.",
        )

        # the limit of the keys: as many are stored, one more is not:
        self.assertEqual(MAX_KEYS, build_tree(range(MAX_KEYS)).size())
        with self.assertRaises(ValueError):
            build_tree(range(MAX_KEYS + 1))
        self.assert_quoted(
            f"The playground stores at most {MAX_KEYS} keys.",
            f"**Keys of {KEY_BYTES} bytes, at most {MAX_KEYS} of them,**",
            f"With keys of {KEY_BYTES} bytes a prefix has at most {KEY_BYTES - 1} bytes",
        )

    def test_start_values_of_the_tree_view(self) -> None:
        """The tree view starts with the example "splits and a growing node", all its seven keys inserted, and the
        lookup of `0x01020305`; after the stored keys were edited, the example shows "your own keys".

        Would fail if the first example, its keys or the lookup key changed without the notebook's text.
        """
        # the defaults as the widgets show them:
        playground = AdaptiveRadixTreePlayground()
        self.assertEqual(
            (FIRST_EXAMPLE, PRESETS[FIRST_EXAMPLE], DEFAULT_LOOKUP, len(KEYS)),
            (
                playground.preset.value,
                playground.keys.value,
                playground.lookup_key.value,
                playground.inserts.value,
            ),
        )
        self.assert_quoted(
            f'The playground starts with the example "{FIRST_EXAMPLE}": {WORDS[len(KEYS)]} keys, and the lookup of '
            f"{written(LOOKUP)}.",
            f"For the {WORDS[len(KEYS)]} keys of the first example:",
        )

        # keys the reader writes switch the example:
        playground.keys.value = "1, 2"
        self.assertEqual(OWN_KEYS, playground.preset.value)
        self.assert_quoted(
            f'After you changed the stored keys yourself, it shows "{OWN_KEYS}".'
        )

    def test_step_1_first_leaf(self) -> None:
        """The insert of `0x01020304` into the empty tree makes the key a leaf that is the root, without any inner
        node.

        Would fail if the first insert created an inner node above its leaf.
        """
        self.assertEqual((FirstLeaf(0),), self.steps[0].events)
        tree: AdaptiveRadixTree[int] = build_tree(KEYS[:1])
        self.assertIsInstance(tree.root, Leaf)
        self.assertEqual(0, tree.statistics().inner_nodes)
        self.assert_quoted(
            f"1. **{written(KEYS[0])}: lazy expansion.** The tree is empty, so the key becomes a leaf, and the "
            "leaf is the root. There is no inner node at all."
        )

    def test_step_2_leaf_split(self) -> None:
        """The insert of `0x01020305` splits the leaf of step 1: a new Node4 with the prefix 010203 branches on
        byte 4, the first byte in which the two keys differ.

        Would fail if the new node kept another part of the two keys as its prefix than the notebook says.
        """
        events: tuple[InsertEvent, ...] = self.steps[1].events
        self.assertEqual(1, len(events))
        split: InsertEvent = events[0]
        assert isinstance(split, LeafSplit)

        # the two keys share the prefix, and the node branches on the byte after it:
        old, new = key_bytes(KEYS[0]), key_bytes(KEYS[1])
        self.assertEqual((old[:3], new[:3]), (split.prefix, split.prefix))
        self.assertEqual((old[3], new[3]), (split.old_byte, split.new_byte))
        branches_on: int = split.depth + len(split.prefix) + 1
        self.assertEqual(KEY_BYTES, branches_on)
        self.assertIsInstance(build_tree(KEYS[:2]).root, Node4)
        self.assert_quoted(
            f"2. **{written(KEYS[1])}: a leaf is split.** The insert meets the leaf of step 1. The two keys share "
            "their first three bytes and differ in the fourth, so a new Node4 takes the place of the leaf. It "
            f"branches on byte {branches_on} and has the prefix `{split.prefix.hex()}`: one node stands for "
            f"{WORDS[KEY_BYTES]} levels, {WORDS[len(split.prefix)]} of them in its prefix."
        )

    def test_step_3_prefix_split(self) -> None:
        """The insert of `0x01020909` splits the prefix 010203: a new Node4 with the prefix 0102 branches on byte 3,
        where 03 leads to the old node, which keeps no prefix, and 09 to the new leaf.

        Would fail if the prefix were divided between the two nodes in another way than the notebook says.
        """
        old_prefix: bytes = cast(LeafSplit, self.steps[1].events[0]).prefix
        events: tuple[InsertEvent, ...] = self.steps[2].events
        self.assertEqual(1, len(events))
        split: InsertEvent = events[0]
        assert isinstance(split, PrefixSplit)

        # the new node keeps the shared part, the old node what follows the byte they branch on:
        self.assertEqual(b"", split.remaining_prefix)
        self.assertEqual(
            old_prefix, split.prefix + bytes([split.old_byte]) + split.remaining_prefix
        )
        branches_on: int = split.depth + len(split.prefix) + 1
        self.assert_quoted(
            f"3. **{written(KEYS[2])}: a prefix is split.** This key shares only `{split.prefix.hex()}` with the "
            f"prefix `{old_prefix.hex()}`. A new Node4 with the prefix `{split.prefix.hex()}` is put above the old "
            f"node and branches on byte {branches_on}: {quoted([split.old_byte])[0]} leads to the old node, which "
            f"keeps no prefix, and {quoted([split.new_byte])[0]} to the new leaf."
        )

    def test_step_4_prefix_split_at_its_first_byte(self) -> None:
        """The insert of `0x07000000` splits the prefix 0102 at its first byte: the new root has no prefix and
        branches on byte 1, the node below it keeps the prefix 02, and the new leaf hangs below the root with three
        bytes of its key unread.

        Would fail if the node below the new root kept another prefix, or if the new leaf got inner nodes of its
        own.
        """
        events: tuple[InsertEvent, ...] = self.steps[3].events
        self.assertEqual(1, len(events))
        split: InsertEvent = events[0]
        assert isinstance(split, PrefixSplit)
        self.assertEqual((0, b""), (split.depth, split.prefix))

        # the new leaf hangs below the root, which is in the row of the first byte:
        placed: TreeLayout = layout(build_tree(KEYS[:4]))
        parent_row: int | None = next(
            leaf.parent_row for leaf in placed.leaves if leaf.key == KEYS[3]
        )
        self.assertEqual(0, parent_row)
        self.assertEqual((b"", 0), (placed.nodes[0].prefix, placed.nodes[0].row))
        unread: int = KEY_BYTES - 1
        self.assert_quoted(
            f"4. **{written(KEYS[3])}: the prefix is split again**, now at its first byte. The new root has no "
            f"prefix and branches on byte {split.depth + 1}; the node below it keeps the prefix "
            f"`{split.remaining_prefix.hex()}`. The new leaf hangs directly below the root, although "
            f"{WORDS[unread]} bytes of its key are still unread."
        )

    def test_step_5_plain_inserts(self) -> None:
        """The inserts of `0x01020306` and `0x01020307` follow the bytes 01 and 03, compare the prefix 02 on their
        way and add a leaf to the bottom node, a Node4 that then has 4 children and is full.

        Would fail if one of the two inserts changed a node other than by adding a leaf, or if the bottom node
        were not full after them.
        """
        followed: list[list[int]] = []
        prefixes: list[bytes] = []
        for step in self.steps[4:6]:
            # each insert: two children followed, one prefix compared, one leaf added:
            kinds: list[type] = [type(event) for event in step.events]
            self.assertEqual([Descended, PrefixMatched, Descended, LeafAdded], kinds)
            followed.append(
                [event.byte for event in step.events if isinstance(event, Descended)]
            )
            prefixes.append(cast(PrefixMatched, step.events[1]).prefix)

        # both inserts take the same way: the bytes 01 and 03, with the prefix 02 between them:
        self.assertEqual([[0x01, 0x03], [0x01, 0x03]], followed)
        self.assertEqual([b"\x02", b"\x02"], prefixes)

        # the bottom node after both inserts:
        bottom: PlacedNode = self.bottom_node(6)
        self.assertEqual(
            ("Node4", Node4.CAPACITY), (bottom.node_type, len(bottom.child_bytes))
        )
        self.assert_quoted(
            f"5. **{written(KEYS[4])} and {written(KEYS[5])}: plain inserts.** The insert follows the bytes "
            f"{listed(quoted(followed[0]))}, compares the prefix `{prefixes[0].hex()}` on its way, and adds a leaf to "
            f"the node at the bottom, which now has {len(bottom.child_bytes)} children: it is full."
        )

    def test_step_6_node_grows(self) -> None:
        """The insert of `0x01020308`, the seventh key, replaces the full Node4 at the bottom by a Node16 and adds
        the new leaf to that; it is the only insert of the example at which a node grows.

        Would fail if a Node4 grew at another insert than the fifth child, or into another type than a Node16.
        """
        self.assertEqual({len(KEYS): ("Node4", "Node16")}, grown_at(KEYS))

        # the leaf is added after the node was replaced, to the larger node:
        events: tuple[InsertEvent, ...] = self.steps[-1].events
        self.assertIsInstance(events[-2], NodeGrown)
        added: InsertEvent = events[-1]
        assert isinstance(added, LeafAdded)
        self.assertEqual("Node16", added.node_type)
        bottom: PlacedNode = self.bottom_node(len(KEYS))
        self.assertEqual(
            ("Node16", Node4.CAPACITY + 1), (bottom.node_type, len(bottom.child_bytes))
        )
        self.assert_quoted(
            f"6. **{written(KEYS[-1])}: a node grows.** The Node4 is full, so it is replaced by a Node16, and the "
            "new leaf is added to that."
        )

    def test_lookups_in_the_full_tree(self) -> None:
        """In the tree of all seven keys `0x01020305` is found after three nodes; `0x01020309` has no child in the
        Node16; `0x01030304` leaves the prefix 02 of the second node; `0x07000001` reaches the leaf of `0x07000000`
        after one node, having read only the first byte.

        Would fail if one of the four lookups ended in another way, or after another number of nodes, than the
        notebook says.
        """
        tree: AdaptiveRadixTree[int] = build_tree(KEYS)

        # a key that is stored:
        found: Lookup = lookup_path(tree, LOOKUP)
        self.assertEqual((FOUND, LOOKUP), (found.outcome, found.leaf_key))
        self.assert_quoted(
            f"- **{written(LOOKUP)}** is found: {WORDS[len(found.steps)]} nodes, and the leaf holds the key."
        )

        # a key whose last byte has no child in the bottom node:
        no_child_key: int = 0x01020309
        no_child: Lookup = lookup_path(tree, no_child_key)
        self.assertEqual(NO_CHILD, no_child.outcome)
        self.assert_quoted(
            f"- **{written(no_child_key)}** selects a cell that does not exist in the "
            f"{no_child.steps[-1].node_type}: not found."
        )

        # a key that leaves the prefix of a node:
        other_prefix_key: int = 0x01030304
        other_prefix: Lookup = lookup_path(tree, other_prefix_key)
        self.assertEqual(PREFIX_DIFFERS, other_prefix.outcome)
        self.assertEqual(2, len(other_prefix.steps))
        self.assert_quoted(
            f"- **{written(other_prefix_key)}** does not continue with the prefix "
            f"`{other_prefix.steps[-1].prefix.hex()}` of the second node: not found, after "
            f"{WORDS[len(other_prefix.steps)]} nodes."
        )

        # a key that reaches the leaf of another key, as the bytes below the last node are not read:
        other_leaf_key: int = 0x07000001
        other_leaf: Lookup = lookup_path(tree, other_leaf_key)
        self.assertEqual(OTHER_KEY, other_leaf.outcome)
        self.assertIsNotNone(other_leaf.leaf_key)
        self.assertEqual(
            (b"", b""), (other_leaf.steps[0].start, other_leaf.steps[0].prefix)
        )
        self.assert_quoted(
            f"- **{written(other_leaf_key)}** reaches the leaf of {written(cast(int, other_leaf.leaf_key))} after "
            f"{WORDS[len(other_leaf.steps)]} node. The lookup has read only the first byte, so it must compare the "
            "whole key with the key of the leaf: not found."
        )

    def test_names_of_the_two_boxes(self) -> None:
        """The notebook calls the box on the last insert "Last insert" and the box on the lookup "Lookup in the tree
        shown", the titles the tree view shows at the top of its two boxes.

        Would fail if a title of the view changed without the notebook's text, so that the text named a box the
        reader does not find.
        """
        playground = AdaptiveRadixTreePlayground()
        # the title of each box, as the view shows it:
        title: re.Pattern[str] = re.compile(r'<div class="art-title">(.*?)</div>')
        insert_titles: list[str] = title.findall(playground.caption.value)
        lookup_titles: list[str] = title.findall(playground.view.value)
        self.assertEqual(
            (["Last insert"], ["Lookup in the tree shown"]),
            (insert_titles, lookup_titles),
        )
        self.assert_quoted(
            f'The box "{insert_titles[0]}" says what the last of these inserts did.',
            f'the box "{lookup_titles[0]}" looks the key up in the tree after the inserts shown',
        )

    def test_key_inserted_later_is_not_found_yet(self) -> None:
        """The lookup is done in the tree the view shows: with three of the seven inserts shown, the fifth key
        `0x01020306` is not found, and with all seven it is found.

        Would fail if the view looked the key up in the tree of all stored keys whatever the slider selects.
        """
        later: int = KEYS[4]
        self.assertEqual(0x01020306, later)
        playground = AdaptiveRadixTreePlayground()
        playground.lookup_key.value = f"0x{key_bytes(later).hex()}"

        # all inserts are shown: the key is in the tree:
        self.assertEqual(len(KEYS), playground.inserts.value)
        self.assertTrue(lookup_path(playground.tree, later).found)
        self.assertIn("<b>found</b>", playground.view.value)

        # three inserts are shown: the key is inserted later, so the tree shown does not hold it:
        playground.inserts.value = 3
        self.assertLess(playground.inserts.value, KEYS.index(later) + 1)
        self.assertFalse(lookup_path(playground.tree, later).found)
        self.assertIn("<b>not found</b>", playground.view.value)
        self.assertNotIn("<b>found</b>", playground.view.value)
        self.assert_quoted(
            "looks the key up in the tree after the inserts shown, so a key that is inserted later is not found yet."
        )

    def test_examples_of_the_larger_node_types(self) -> None:
        """The example of 17 keys below one node gives a single Node48, that of 49 keys a single Node256, and their
        node is replaced at the 5th, the 17th and the 49th key.

        Would fail if a node grew at another key than the one after its capacity, or if the examples named another
        type than their trees have.
        """
        # the inserts at which a node is full: one more key than each capacity but the largest:
        growing: list[int] = [node_type.CAPACITY + 1 for node_type in NODE_TYPES[:-1]]
        for number_of_keys, node_type in ((growing[1], Node48), (growing[2], Node256)):
            with self.subTest(keys=number_of_keys):
                name, keys = key_example(number_of_keys)
                self.assertIn(node_type.__name__, name)

                # the tree is one node of the type the example names:
                nodes: dict[str, int] = build_tree(keys).statistics().nodes
                self.assertEqual(
                    {node_type.__name__: 1},
                    {name: number for name, number in nodes.items() if number},
                )
                self.assertEqual(
                    [number for number in growing if number <= number_of_keys],
                    list(grown_at(keys)),
                )
        self.assert_quoted(
            f"{growing[1]} keys below one node need a **Node48**, {growing[2]} keys a **Node256**. Step through "
            f"them and watch the node being replaced at the {growing[0]}th, the {growing[1]}th and the "
            f"{growing[2]}th key."
        )


class SizesNumbersTest(unittest.TestCase):
    """The numbers of the notebook's text on the sizes of the tree and its variants, each computed by the
    playground, and each found in the text."""

    def setUp(self) -> None:
        """Reads the notebook's text."""
        self.text: str = notebook_text()

    def assert_quoted(self, *phrases: str) -> None:
        """Asserts that the notebook's text contains each phrase, white space compared as single spaces."""
        for phrase in phrases:
            self.assertIn(phrase, self.text)

    def test_table_of_sizes(self) -> None:
        """Each row of the notebook's table gives a variant with its inner nodes and bytes for the seven keys of
        the first example: 3 / 264, 4 / 316, 5 / 368, 8 / 524, 8 / 16,512 and 16,843,009 / 34,763,970,576; the
        first row is the tree that is built.

        Would fail if a number of the table differed from what the playground shows for the first example.
        """
        variants: tuple[VariantSizes, ...] = sizes(KEYS)
        # the rows the playground computes, written as its table of sizes writes them:
        expected: list[tuple[str, ...]] = [
            (
                sizes_of.name,
                f"{sizes_of.inner_nodes:,}",
                f"{sizes_of.inner_node_bytes:,}",
            )
            for sizes_of in variants
        ]
        self.assertEqual(expected, table_rows("| Variant | Inner nodes | Bytes |"))

        # the first row is the tree itself, the others are its variants:
        built: AdaptiveRadixTree[int] = build_tree(KEYS)
        self.assertEqual(
            (built.statistics().inner_nodes, built.statistics().inner_node_bytes),
            (variants[0].inner_nodes, variants[0].inner_node_bytes),
        )
        self.assert_quoted(
            f"compares the tree with {WORDS[len(variants) - 1]} variants for the keys shown",
            f"next to {WORDS[len(variants) - 1]} variants",
        )

    def test_adaptive_nodes(self) -> None:
        """Without lazy expansion and path compression the tree of the seven keys has the same 8 nodes as the radix
        trie on demand, which take 524 bytes instead of 16,512.

        Would fail if the variant without both optimisations had nodes at other places than the radix trie on
        demand.
        """
        neither: VariantSizes = variant(KEYS, NEITHER)
        trie: VariantSizes = variant(KEYS, TRIE_ON_DEMAND)
        self.assertEqual(trie.inner_nodes, neither.inner_nodes)
        self.assert_quoted(
            f"without both optimisations the tree has the same {neither.inner_nodes} nodes as the radix trie on "
            f"demand, but they take {neither.inner_node_bytes:,} bytes instead of {trie.inner_node_bytes:,}."
        )

    def test_lazy_expansion(self) -> None:
        """Without lazy expansion the tree of the seven keys has 5 nodes instead of 3: one more for each of the two
        leaves that hang higher than the last row, 01020909 and 07000000.

        Would fail if other leaves hung above the last row than the notebook names, or if the variant without lazy
        expansion counted another number of nodes for them.
        """
        both: VariantSizes = variant(KEYS, BOTH)
        lazy_off: VariantSizes = variant(KEYS, NO_LAZY_EXPANSION)

        # the leaves whose node does not branch on the last byte of a key, from the left:
        higher: list[str] = [
            f"`{key_bytes(leaf.key).hex()}`"
            for leaf in layout(build_tree(KEYS)).leaves
            if leaf.parent_row != KEY_BYTES - 1
        ]
        self.assertEqual(lazy_off.inner_nodes - both.inner_nodes, len(higher))
        self.assert_quoted(
            f"the {WORDS[len(higher)]} leaves that hang higher than the last row, {listed(higher)}, each get a "
            f"node of their own in the last row: {lazy_off.inner_nodes} nodes instead of {both.inner_nodes}."
        )

    def test_path_compression(self) -> None:
        """Without path compression the tree of the seven keys has 4 nodes instead of 3: the prefix 02, the only
        prefix of the tree, is a node of its own.

        Would fail if the tree had other prefixes than the notebook names, or if the variant without path
        compression counted another number of nodes for them.
        """
        both: VariantSizes = variant(KEYS, BOTH)
        compression_off: VariantSizes = variant(KEYS, NO_PATH_COMPRESSION)

        # the prefixes of the tree: each of their bytes is a node without path compression:
        prefixes: list[bytes] = [
            node.prefix for node in layout(build_tree(KEYS)).nodes if node.prefix
        ]
        self.assertEqual(1, len(prefixes))
        self.assertEqual(
            compression_off.inner_nodes - both.inner_nodes,
            sum(len(prefix) for prefix in prefixes),
        )
        self.assert_quoted(
            f"the prefix `{prefixes[0].hex()}` is a node of its own with one child: {compression_off.inner_nodes} "
            f"nodes instead of {both.inner_nodes}."
        )

    def test_trie_built_in_advance(self) -> None:
        """A radix trie built in advance for keys of 32 bits has 1 + 256 + 65,536 + 16,777,216 = 16,843,009 inner
        nodes of 2064 bytes each, about 34.8 gigabytes, for the keys of every example.

        Would fail if the trie built in advance depended on the keys, or if its number of nodes or the size of its
        nodes changed without the notebook's text.
        """
        per_level: list[int] = [Node256.CAPACITY**level for level in range(KEY_BYTES)]
        in_advance: VariantSizes = variant(KEYS, TRIE_IN_ADVANCE)

        # the same nodes for every example, all of the largest type:
        for name, text in PRESETS.items():
            with self.subTest(example=name):
                self.assertEqual(
                    in_advance.nodes, variant(parse_keys(text), TRIE_IN_ADVANCE).nodes
                )
        self.assertEqual(sum(per_level), in_advance.nodes["Node256"])
        self.assertEqual(sum(per_level), in_advance.inner_nodes)
        self.assertEqual(sum(per_level) * Node256.BYTES, in_advance.inner_node_bytes)
        self.assert_quoted(
            f"a radix trie for keys of {8 * KEY_BYTES} bits has "
            f"{' + '.join(f'{number:,}' for number in per_level)} = {in_advance.inner_nodes:,} inner nodes of "
            f"{Node256.BYTES} bytes each, about {in_advance.inner_node_bytes / 10**9:.1f} gigabytes, whatever the "
            "keys are."
        )

    def test_keys_far_apart(self) -> None:
        """The five keys of the example "keys far apart" differ in their first byte and need one Node16 of 160
        bytes; without lazy expansion they need 6 nodes, without both 16.

        Would fail if the keys of the example shared a first byte, or if the sizes of its variants changed without
        the notebook's text.
        """
        name: str = "keys far apart"
        keys: tuple[int, ...] = parse_keys(PRESETS[name])
        self.assertEqual(len(keys), len({key_bytes(key)[0] for key in keys}))

        # the tree: a single node, of the type for five children:
        both: VariantSizes = variant(keys, BOTH)
        self.assertEqual(
            {"Node16": 1},
            {name: number for name, number in both.nodes.items() if number},
        )
        self.assert_quoted(
            f'**The example "{name}"** shows lazy expansion alone: {WORDS[len(keys)]} keys that differ in their '
            f"first byte need one Node16 of {both.inner_node_bytes} bytes; without lazy expansion they need "
            f"{variant(keys, NO_LAZY_EXPANSION).inner_nodes} nodes, without both "
            f"{variant(keys, NEITHER).inner_nodes}."
        )

    def test_bytes_per_key_are_bounded(self) -> None:
        """For every example the inner nodes of the tree, the first row of the table of sizes, take at most 52
        bytes per key.

        Would fail if the tree of an example took more bytes than the bound the notebook asks to compare with, or
        if the size or the capacity of a node type changed, so that the bound of the notebook's text no longer held.
        """
        # the bound follows from the sizes of the node types: the largest size divided by the fewest children less
        # one, which is a Node4 of 52 bytes with 2 children (the other types give 40, 41 and 43):
        bound: int = bytes_per_key_bound()
        self.assertEqual(52, bound)
        self.assertEqual(Node4.BYTES, bound)
        for name, text in PRESETS.items():
            with self.subTest(example=name):
                keys: tuple[int, ...] = parse_keys(text)
                # the first row is the tree that is built:
                first_row: VariantSizes = sizes(keys)[0]
                self.assertEqual(BOTH, first_row.name)
                self.assertEqual(
                    build_tree(keys).statistics().inner_node_bytes,
                    first_row.inner_node_bytes,
                )
                self.assertLessEqual(first_row.inner_node_bytes, bound * len(keys))
        self.assert_quoted(
            f"never take more than {bound} bytes per key, however long the keys are. Compare the "
            f"bytes of the first row with {bound} times the number of keys."
        )


class AssumptionsTest(unittest.TestCase):
    """The assumptions of the notebook on the keys and on range scans, each checked against the tree, and each
    found in the text."""

    def setUp(self) -> None:
        """Reads the notebook's text."""
        self.text: str = notebook_text()

    def test_signed_keys_with_flipped_sign_bit(self) -> None:
        """Whole numbers with a sign, each with its sign bit flipped, are stored in the order of the numbers: ``-1``
        becomes ``7fffffff`` and ``1`` becomes ``80000001``.

        Would fail if the transformation of the notebook's text did not give the bytes it names, or if the tree did
        not keep the transformed keys in the order of the numbers.
        """
        # the two examples of the text:
        self.assertEqual("7fffffff", signed_key_bytes(-1).hex())
        self.assertEqual("80000001", signed_key_bytes(1).hex())
        self.assertIn(
            "flipped: `-1` (`ffffffff`) becomes `7fffffff`, and `1` (`00000001`) becomes `80000001`.",
            self.text,
        )

        # the bytes of -1 that the text names, without the transformation: those of the greatest number without a
        # sign:
        self.assertEqual(
            "ffffffff", (-1 % 2 ** (8 * KEY_BYTES)).to_bytes(KEY_BYTES, "big").hex()
        )

        # insert numbers of both signs in a mixed order: a walk over the tree finds them sorted by number:
        numbers: list[int] = [3, -1, 0, -(2**31), 1, -300, 2**31 - 1, 256]
        tree: AdaptiveRadixTree[int] = AdaptiveRadixTree(KEY_BYTES)
        for number in numbers:
            tree.put(signed_key_bytes(number), number)
        self.assertEqual(
            [signed_key_bytes(number) for number in sorted(numbers)],
            keys_in_order(tree),
        )

    def test_keys_of_one_length(self) -> None:
        """The tree takes only keys of its one length, so no key is the beginning of another.

        Would fail if the tree stored a key that is shorter or longer than the key length, while the notebook's text
        says that all keys have the same length.
        """
        tree: AdaptiveRadixTree[int] = AdaptiveRadixTree(KEY_BYTES)
        for key in (b"ab", b"abc", bytes(KEY_BYTES + 1)):
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    tree.put(key, 1)
        self.assertEqual(0, tree.size())
        self.assertIn(
            "**All keys have the same length,** so no key is the beginning of another, and every key ends at a leaf.",
            self.text,
        )

    def test_keys_in_sorted_order(self) -> None:
        """A walk that visits the children of every node in the order in which the node lists them finds the keys
        of every example in sorted order, the order a range scan needs, whether the keys were inserted in their own
        order or in reverse.

        Would fail if a node type listed its children in another order than that of their bytes, e.g. a Node16 or a
        Node48 in the order in which they were added.
        """
        for name, text in PRESETS.items():
            keys: tuple[int, ...] = parse_keys(text)
            # the examples insert most of their keys in ascending order, so the reverse order differs from the
            # order of the bytes:
            for order, inserted in (("own", keys), ("reverse", keys[::-1])):
                with self.subTest(example=name, order=order):
                    self.assertEqual(
                        sorted(key_bytes(key) for key in keys),
                        keys_in_order(build_tree(inserted)),
                    )
        self.assertIn(
            "A node can list its children in the order of their bytes, so the tree can visit its keys in sorted "
            "order,",
            self.text,
        )


class NotebookCellsTest(unittest.TestCase):
    """The code cells of the notebook."""

    def test_widget_cells_show_the_two_views(self) -> None:
        """One code cell imports ``NodeLayoutPlayground`` and one ``AdaptiveRadixTreePlayground`` from
        ``system.playground.adaptive_radix_tree_widgets``; each ends with the widget of its view, and the node view
        comes before the tree view.

        Would fail if the notebook built a view from another module, held logic of its own, or showed the tree
        before the single node its text explains first.
        """
        sources: list[str] = [
            "".join(cell["source"])
            for cell in notebook_cells()
            if cell["cell_type"] == "code"
        ]
        # the two cells, each an import and the widget of the view:
        cells: list[str] = [
            f"from system.playground.adaptive_radix_tree_widgets import {view.__name__}\n\n"
            f"{view.__name__}().widget"
            for view in (NodeLayoutPlayground, AdaptiveRadixTreePlayground)
        ]
        for cell in cells:
            self.assertEqual(1, sources.count(cell))
        self.assertLess(sources.index(cells[0]), sources.index(cells[1]))
