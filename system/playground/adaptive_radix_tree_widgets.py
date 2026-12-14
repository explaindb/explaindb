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

"""Widgets of the adaptive radix tree playground: the tree after each insert, the way of a key, and its sizes.

The view shows an adaptive radix tree (ART) over keys of 4 bytes. Its picture has one row per byte of a key and a
row of leaves: an inner node stands in the row of the byte it branches on, so a node with a prefix (compressed path)
stands lower than its place in the tree, and the line to it skips rows. A slider steps through the inserts, a caption
says what the last insert did, a lookup key shows its way with a list of its steps, and a table compares the sizes of
the tree with those of its variants and of a radix trie.

A second view shows a single inner node as its type stores its children: the arrays of key bytes, of the child index
and of pointers, with the entries a lookup of a byte reads.

The views are text in HTML (HyperText Markup Language, the language of web pages), styled with CSS (Cascading Style
Sheets), and their pictures are SVG (Scalable Vector Graphics, pictures written as text), so that a test can read them.
"""

from __future__ import annotations

import html
import re
from typing import cast

import ipywidgets as widgets

from system.indexes.adaptive_radix_tree import (
    HEADER_BYTES,
    NODE_TYPES,
    POINTER_BYTES,
    AdaptiveRadixTree,
    Descended,
    FirstLeaf,
    InnerNode,
    InsertEvent,
    Leaf,
    LeafAdded,
    LeafSplit,
    Node48,
    Node256,
    NodeGrown,
    PrefixMatched,
    PrefixSplit,
    ValueReplaced,
)
from system.playground.adaptive_radix_tree_playground import (
    FOUND,
    KEY_BYTES,
    MAX_KEYS,
    NO_CHILD,
    OTHER_KEY,
    PREFIX_DIFFERS,
    InsertStep,
    Lookup,
    LookupStep,
    PlacedNode,
    TreeLayout,
    VariantSizes,
    build_node,
    build_tree,
    distinct_keys,
    insert_steps,
    key_bytes,
    layout,
    lookup_path,
    sizes,
)

# the text of a key: a decimal number, or hexadecimal digits after the prefix 0x:
KEY_PATTERN: re.Pattern[str] = re.compile(r"0[xX][0-9a-fA-F]+|-?[0-9]+")

# the sets of keys the playground offers, by their names; the first is shown at the start. Its keys cause, in this
# order: a first leaf, a leaf split, two splits of a prefix, and a fifth child that makes a Node4 grow:
PRESETS: dict[str, str] = {
    "splits and a growing node": (
        "0x01020304, 0x01020305, 0x01020909, 0x07000000, 0x01020306, 0x01020307, 0x01020308"
    ),
    "17 keys below one node (Node48)": ", ".join(
        f"0x0a0b0c{byte:02x}" for byte in range(17)
    ),
    "49 keys below one node (Node256)": ", ".join(
        f"0x0a0b0c{byte:02x}" for byte in range(49)
    ),
    "the numbers 0 to 63": ", ".join(str(number) for number in range(64)),
    "keys far apart": "0x00000001, 0x40000000, 0x80000000, 0xc0000000, 0xffffffff",
}
# the entry of the examples that stands for keys the reader wrote, shown after the stored keys were edited:
OWN_KEYS: str = "your own keys"
# the key looked up when the playground starts:
DEFAULT_LOOKUP: str = "0x01020305"

# The playground sets no text colour, so its text keeps the colour of the theme; its backgrounds are translucent
# tints, as in the other playgrounds, that show light over a light page and dark over a dark one.

# the colour of each byte of a key as red, green, blue: of the byte in the key, of the row of the picture in which
# the nodes branch on it, and of the child a lookup selects there:
BYTE_RGB: tuple[str, ...] = (
    "33,150,243",
    "255,152,0",
    "76,175,80",
    "156,39,176",
)
# how opaque a byte's colour is behind the bytes of the key, and in the picture, whose cells are small:
KEY_ALPHA: float = 0.35
PICTURE_ALPHA: float = 0.9
# the frame of the nodes and the leaf on the way of the lookup key, a grey that shows on light and dark pages:
MARK_FRAME: str = "#808080"
# the background of the leaves:
LEAF_COLOUR: str = "rgba(128,128,128,0.25)"

# the picture of the tree, in the units of its own coordinate system; it is scaled to the width of the page.
# the width of the rows of nodes, and the space left of them for the names of the rows:
TREE_WIDTH: int = 1024
GUTTER: int = 56
MARGIN: int = 8
# the height of a row of inner nodes: the caption of a node, the node, and the lines to the next row:
ROW_HEIGHT: int = 72
CAPTION_HEIGHT: int = 16
NODE_HEIGHT: int = 16
# the height of a leaf, which holds its key written from bottom to top, and the widest a leaf is drawn:
LEAF_HEIGHT: int = 64
MAX_LEAF_WIDTH: float = 128.0
# the width of a character of the caption of a node, to choose a caption that fits above the node:
CAPTION_CHARACTER_WIDTH: float = 5.6

# the style of the view, shown once in a widget of its own (a style element in an HTML widget applies to the whole
# page): the box, the table of sizes, whose rows the theme does not colour, and the bytes of a key:
BOX_STYLE: str = (
    "<style>.art-box {border:1px solid rgba(128,128,128,0.5); background:rgba(128,128,128,0.08); padding:6px; "
    "margin:6px 0; line-height:1.5; overflow-x:auto} "
    "div.art-box table tr:nth-child(n), div.art-box table tr:hover {background:transparent} "
    "div.art-box table {border-collapse:collapse; margin:2px 0 8px 0} "
    "div.art-box th, div.art-box td {border:1px solid rgba(128,128,128,0.5); padding:1px 6px; text-align:right} "
    "div.art-box th {font-weight:normal; text-align:center} "
    "div.art-box td.art-text {text-align:left} "
    "div.art-box .art-byte {font-family:monospace; padding:1px 4px; margin-right:2px} "
    "div.art-box .art-title {font-weight:bold; text-transform:uppercase; font-size:85%; opacity:0.75} "
    "div.art-box svg {width:100%; min-width:640px; max-width:1100px; display:block}</style>"
)
# the titles of the two boxes of the tree view: what the last insert did, and the lookup in the tree shown:
INSERT_TITLE: str = '<div class="art-title">Last insert</div>'
LOOKUP_TITLE: str = '<div class="art-title">Lookup in the tree shown</div>'
# the legend above the view:
LEGEND: str = (
    "Each row of the picture belongs to one byte of a key: an inner node stands in the row of the byte it branches "
    "on and shows one cell per child, labelled with that byte in hexadecimal digits. Above a node stand its type, "
    "how many of its places are used, and its prefix: the bytes that path compression merged into it. A narrow "
    "node has a shorter caption, e.g. only its type; rest the pointer on it to read the full one. The bottom row "
    "shows the leaves with their keys. A "
    f'<span style="box-shadow:inset 0 0 0 3px {MARK_FRAME}; padding:0 6px">frame</span> marks the nodes on the way '
    "of the lookup key; the cell it selects has the colour of its byte."
)


def byte_colour(position: int, alpha: float) -> str:
    """Returns the colour of a byte of a key with the given opacity.

    @param position: the position of the byte in the key, from 0
    @param alpha: the opacity, from 0 (transparent) to 1
    @return: the colour as a CSS ``rgba(...)`` value
    """
    return f"rgba({BYTE_RGB[position]},{alpha})"


def parse_key(text: str) -> int:
    """Reads one key from text: a decimal number, or a number in hexadecimal digits written as ``0x...``.

    @param text: the text, e.g. ``"66000"`` or ``"0x000101d0"``; spaces around it are ignored
    @return: the key
    @raise ValueError: if the text is not such a number, or the number is not a key of 4 bytes; the message names
    the text
    """
    token: str = text.strip()
    # only a decimal number, with a sign so that a negative number is reported as outside the range, or hexadecimal
    # digits after the prefix 0x are a key; Python's int alone would also read spaces, underscores and other digits:
    if KEY_PATTERN.fullmatch(token) is None:
        raise ValueError(
            f"'{token}' is not a key: write a decimal number or hexadecimal digits as 0x..."
        )
    key: int = int(token, 16) if token[:2].lower() == "0x" else int(token)

    # the model checks the range; its message names the number, this one the text as it was written:
    try:
        key_bytes(key)
    except ValueError:
        raise ValueError(
            f"key {token} is not in the range 0 to {2 ** (8 * KEY_BYTES) - 1}"
        ) from None
    return key


def parse_keys(text: str) -> tuple[int, ...]:
    """Reads a list of keys from text, separated by commas or spaces; see :func:`parse_key` for one key.

    @param text: the text, e.g. ``"5, 0x17 42"``; an empty text is an empty list
    @return: the keys in the order of the text, duplicates included
    @raise ValueError: if a part of the text is not a key; the message names the part
    """
    return tuple(parse_key(token) for token in text.replace(",", " ").split())


def hexadecimal(key: int) -> str:
    """Returns a key as 8 hexadecimal digits, e.g. ``"000101d0"`` for 66000.

    @param key: the key
    @return: its 4 bytes in hexadecimal digits, most significant byte first
    """
    return key_bytes(key).hex()


def key_html(key: int) -> str:
    """Returns the key as its 4 bytes in hexadecimal digits, each byte in its colour.

    @param key: the key
    @return: a line of HTML: the key as a decimal number and its bytes
    """
    coloured: str = "".join(
        f'<span class="art-byte" style="background:{byte_colour(position, KEY_ALPHA)}">{byte:02x}</span>'
        for position, byte in enumerate(key_bytes(key))
    )
    return f"<div>key {key} = {coloured}</div>"


def event_text(event: InsertEvent) -> str:
    """Says in a sentence what an event of an insert did.

    @param event: the event
    @return: the sentence, without a full stop
    """
    # the position of a byte in the key, counted from 1 for the reader:
    position: str = f"byte {event.depth + 1}"
    if isinstance(event, FirstLeaf):
        return "the tree was empty: the key became a leaf, which is the root"
    if isinstance(event, PrefixMatched):
        return f"the key continues with the prefix {event.prefix.hex()} of a {event.node_type}"
    if isinstance(event, Descended):
        return f"{position} of the key ({event.byte:02x}) selects a child of a {event.node_type}"
    if isinstance(event, NodeGrown):
        return f"the {event.from_type} is full and is replaced by a {event.to_type}"
    if isinstance(event, LeafAdded):
        return f"a new leaf is added to the {event.node_type} for {position} ({event.byte:02x})"
    if isinstance(event, LeafSplit):
        shared: str = (
            f"with the prefix {event.prefix.hex()}"
            if event.prefix
            else "without a prefix"
        )
        return (
            f"a leaf with another key is in the way: a new Node4 {shared} takes its place and branches on "
            f"{event.old_byte:02x} (the old leaf) and {event.new_byte:02x} (the new leaf)"
        )
    if isinstance(event, PrefixSplit):
        kept: str = f"the prefix {event.prefix.hex()}" if event.prefix else "no prefix"
        rest: str = (
            f"the prefix {event.remaining_prefix.hex()}"
            if event.remaining_prefix
            else "no prefix"
        )
        return (
            f"the key leaves the prefix of a node: a new Node4 with {kept} is put above it and branches on "
            f"{event.old_byte:02x} (the old node, which keeps {rest}) and {event.new_byte:02x} (the new leaf)"
        )
    assert isinstance(event, ValueReplaced), "an event of an insert"
    return "the key is in the tree already: its value is replaced"


def step_html(step: InsertStep | None, number: int, total: int) -> str:
    """Returns the caption of the view: which insert it shows and what that insert did.

    @param step: the last insert shown, None if no insert is shown yet
    @param number: the number of inserts shown
    @param total: the number of all inserts
    @return: a line on the insert and a list of its events
    """
    if step is None:
        return f"<div><b>0 of {total} inserts:</b> the tree is empty</div>"
    events: str = "".join(
        f"<li>{html.escape(event_text(event))}</li>" for event in step.events
    )
    return (
        f"<div><b>insert {number} of {total}:</b> key {step.key} = {hexadecimal(step.key)}</div>"
        f'<ol style="margin:0">{events}</ol>'
    )


def lookup_step_text(step: LookupStep) -> str:
    """Says in a sentence what a lookup does at one inner node on its way.

    @param step: the step of the lookup at the node
    @return: the sentence, without a full stop: the comparison of the prefix, if the node has one, and the byte of
    the key that selects a child, with its position in the key counted from 1
    """
    # the position in the key of the byte the node branches on, counted from 1 for the reader:
    position: int = len(step.start) + len(step.prefix) + 1
    if not step.prefix_matches:
        return (
            f"the {step.node_type} has the prefix {step.prefix.hex()}, and the key does not continue with it: "
            "the lookup ends here"
        )
    assert step.byte is not None, "a lookup that passed the prefix selects a byte"
    prefix: str = (
        f"the key continues with the prefix {step.prefix.hex()} of the {step.node_type}, and "
        if step.prefix
        else ""
    )
    selects: str = f"byte {position} of the key ({step.byte:02x})"
    # a sentence that named the node with its prefix calls it "this node" the second time:
    node: str = "this node" if step.prefix else f"the {step.node_type}"
    if not step.has_child:
        return f"{prefix}{selects} has no child in {node}: the lookup ends here"
    return f"{prefix}{selects} selects a child of {node}"


def lookup_steps_html(lookup: Lookup) -> str:
    """Returns the steps of a lookup as a numbered list: one per inner node on its way, and the leaf at the end.

    @param lookup: the way of the key, from :func:`~system.playground.adaptive_radix_tree_playground.lookup_path`
    @return: a list of HTML with one item per node, and a last item for the leaf if the lookup reaches one; an
    empty text for a lookup in an empty tree
    """
    items: list[str] = [lookup_step_text(step) for step in lookup.steps]
    # a leaf ends the way: only there the lookup compares the whole key:
    if lookup.leaf_key is not None:
        items.append(
            f"a leaf is reached; it holds {hexadecimal(lookup.leaf_key)}, and the lookup compares the whole key "
            "with it"
        )
    if not items:
        return ""
    return (
        '<ol style="margin:0">'
        + "".join(f"<li>{html.escape(item)}</li>" for item in items)
        + "</ol>"
    )


def outcome_html(key: int, lookup: Lookup) -> str:
    """Returns the line below the picture that says how the lookup ended.

    @param key: the key looked up
    @param lookup: the way of the key, from :func:`~system.playground.adaptive_radix_tree_playground.lookup_path`
    @return: a line of HTML
    """
    name: str = f"{key} = {hexadecimal(key)}"
    if lookup.outcome == FOUND:
        return f"<div>lookup of {name}: the leaf holds the key: <b>found</b></div>"
    if lookup.outcome == OTHER_KEY:
        assert lookup.leaf_key is not None, "the lookup reached a leaf"
        return (
            f"<div>lookup of {name}: the leaf holds {hexadecimal(lookup.leaf_key)}, another key: "
            "<b>not found</b></div>"
        )
    if lookup.outcome == PREFIX_DIFFERS:
        prefix: str = lookup.steps[-1].prefix.hex()
        return (
            f"<div>lookup of {name}: the key does not continue with the prefix {prefix} of the node: "
            "<b>not found</b></div>"
        )
    if lookup.outcome == NO_CHILD:
        byte: int | None = lookup.steps[-1].byte
        assert byte is not None, "the lookup selected a byte"
        return f"<div>lookup of {name}: the node has no child for the byte {byte:02x}: <b>not found</b></div>"
    return f"<div>lookup of {name}: the tree is empty: <b>not found</b></div>"


def leaf_width(leaves: int) -> float:
    """Returns the width of a leaf in the picture.

    @param leaves: the number of leaves
    @return: the leaves share the width of the rows evenly, but a leaf is at most :data:`MAX_LEAF_WIDTH` wide
    """
    return min(TREE_WIDTH / max(leaves, 1), MAX_LEAF_WIDTH)


def leaf_span(first: int, last: int, leaves: int) -> tuple[float, float]:
    """Returns where the leaves of a range lie in the picture.

    @param first: the position of the first leaf of the range, from 0
    @param last: the position of the last leaf of the range
    @param leaves: the number of all leaves
    @return: the left edge of the first leaf and the width of the range
    """
    width: float = leaf_width(leaves)
    return GUTTER + MARGIN + first * width, (last - first + 1) * width


def row_top(row: int) -> int:
    """Returns the upper edge of the nodes of a row in the picture.

    @param row: the row, from 0; the row after the last byte of a key is the row of the leaves
    @return: the upper edge, below the captions of the nodes of the row
    """
    return MARGIN + row * ROW_HEIGHT + CAPTION_HEIGHT


def child_spans(node: PlacedNode, placed: TreeLayout) -> list[tuple[int, int, int]]:
    """Returns for each child of a node the leaves below it.

    @param node: the node
    @param placed: the layout the node belongs to
    @return: one entry per child, in the order of the partial keys: the partial key and the positions of the first
    and the last leaf below the child
    """
    # the leaves below the node, in their order, belong to its children in the order of the partial keys; the byte
    # of a key at the row of the node says to which child:
    spans: dict[int, tuple[int, int]] = {}
    for leaf in placed.leaves[node.first_leaf : node.last_leaf + 1]:
        byte: int = key_bytes(leaf.key)[node.row]
        first, _ = spans.get(byte, (leaf.position, leaf.position))
        spans[byte] = (first, leaf.position)
    return [(byte, *spans[byte]) for byte in node.child_bytes]


def capacity_of(node_type: str) -> int:
    """Returns the capacity of a node type by its name.

    @param node_type: the name of the type, e.g. "Node4"
    @return: the largest number of children of a node of this type
    """
    return next(
        candidate.CAPACITY
        for candidate in NODE_TYPES
        if candidate.__name__ == node_type
    )


def node_captions(node: PlacedNode) -> list[str]:
    """Returns the captions of a node, from the full one to shorter ones for narrow nodes.

    @param node: the node
    @return: the full caption (type, used places of its capacity, prefix), e.g. ``"Node4 2/4 prefix 0102"``; then
    the type with the prefix, the type alone, and ``"N"`` with the capacity, e.g. ``"N4"``
    """
    capacity: int = capacity_of(node.node_type)
    full: str = f"{node.node_type} {len(node.child_bytes)}/{capacity}"
    medium: str = node.node_type
    if node.prefix:
        full += f" prefix {node.prefix.hex()}"
        medium += f" {node.prefix.hex()}"
    return [full, medium, node.node_type, f"N{capacity}"]


def fitting_caption(node: PlacedNode, width: float) -> str:
    """Returns the longest caption of a node that fits into a width, so that captions of neighbours do not overlap.

    @param node: the node
    @param width: the width of the node in the picture
    @return: the first caption of :func:`node_captions` that is at most ``width`` wide, or an empty text if none is
    """
    for caption in node_captions(node):
        if len(caption) * CAPTION_CHARACTER_WIDTH <= width:
            return caption
    return ""


def tree_svg(  # pylint: disable=too-many-locals
    placed: TreeLayout, lookup: Lookup | None
) -> str:
    """Returns the picture of a tree, with the way of a lookup key.

    @param placed: the nodes and leaves of the tree, from
    :func:`~system.playground.adaptive_radix_tree_playground.layout`
    @param lookup: the way of the lookup key, None to show no way
    @return: an SVG picture: one row per byte of a key with the nodes that branch on that byte, each node a row of
    cells, one per child, with a line from every cell to its child, and the row of the leaves. The element of a
    node has the class ``art-node``, that of a leaf ``art-leaf``, with ``art-path`` if it is on the way of the
    lookup; the cell a lookup selects has the class ``art-cell``, the line from it ``art-way``, any other line
    from a cell ``art-line``
    """
    parts: list[str] = []
    leaves: int = len(placed.leaves)
    leaves_top: int = row_top(KEY_BYTES)

    # the names of the rows, each in the colour of its byte:
    for row in range(KEY_BYTES):
        parts.append(
            f'<rect x="{MARGIN}" y="{row_top(row) + 3}" width="10" height="10" '
            f'fill="{byte_colour(row, PICTURE_ALPHA)}"/>'
            f'<text x="{MARGIN + 14}" y="{row_top(row) + 12}" font-size="11" fill="currentColor">'
            f"byte {row + 1}</text>"
        )
    parts.append(
        f'<text x="{MARGIN}" y="{leaves_top + 12}" font-size="11" fill="currentColor">leaves</text>'
    )

    # the nodes on the way of the lookup: for each its start, and the byte the lookup selects in it:
    way: dict[bytes, int | None] = (
        {} if lookup is None else {step.start: step.byte for step in lookup.steps}
    )
    # the upper edge of whatever stands below a cell: an inner node by its start, a leaf otherwise:
    row_of_start: dict[bytes, int] = {node.start: node.row for node in placed.nodes}

    for node in placed.nodes:
        top: int = row_top(node.row)
        left, width = leaf_span(node.first_leaf, node.last_leaf, leaves)
        on_way: bool = node.start in way
        selected: int | None = way.get(node.start)

        # the caption of the node: its type, how many of its places are used, and its prefix; a narrow node gets a
        # shorter caption, and the full one shows when the pointer rests on it:
        parts.append(
            f'<text class="art-caption" x="{left + 2:.1f}" y="{top - 4}" font-size="10" fill="currentColor">'
            f"{fitting_caption(node, width - 2)}<title>{node_captions(node)[0]}</title></text>"
        )

        # one cell per child, as wide as the leaves below that child, with a line to the child:
        for byte, first, last in child_spans(node, placed):
            cell_left, cell_width = leaf_span(first, last, leaves)
            centre: float = cell_left + cell_width / 2
            # the child is an inner node if a node starts with the beginning that leads through this cell:
            below: bytes = node.start + node.prefix + bytes([byte])
            child_top: int = (
                row_top(row_of_start[below]) - CAPTION_HEIGHT + 2
                if below in row_of_start
                else leaves_top
            )
            chosen: bool = on_way and selected == byte
            colour: str = byte_colour(node.row, PICTURE_ALPHA)
            if chosen:
                parts.append(
                    f'<rect class="art-cell" x="{cell_left + 1:.1f}" y="{top}" width="{cell_width - 2:.1f}" '
                    f'height="{NODE_HEIGHT}" fill="{colour}"/>'
                )
            parts.append(
                f'<path class="{"art-way" if chosen else "art-line"}" '
                f'd="M{centre:.1f} {top + NODE_HEIGHT}L{centre:.1f} {child_top}" '
                f'stroke="{colour if chosen else "currentColor"}" stroke-width="{2.5 if chosen else 0.6}" '
                f'stroke-opacity="{1 if chosen else 0.45}" fill="none"/>'
            )
            if first > node.first_leaf:
                parts.append(
                    f'<path d="M{cell_left:.1f} {top}v{NODE_HEIGHT}" stroke="currentColor" stroke-width="0.5" '
                    'stroke-opacity="0.5" fill="none"/>'
                )
            # a cell is at least as wide as a leaf, which is wide enough for the two digits of its byte:
            parts.append(
                f'<text class="art-label" x="{centre:.1f}" y="{top + NODE_HEIGHT - 4}" font-size="10" '
                f'font-family="monospace" text-anchor="middle" fill="currentColor">{byte:02x}</text>'
            )

        # the frame of the node; a node on the way of the lookup has the frame of the way:
        parts.append(
            f'<rect class="art-node{" art-path" if on_way else ""}" x="{left + 1:.1f}" y="{top}" '
            f'width="{width - 2:.1f}" height="{NODE_HEIGHT}" fill="none" '
            f'stroke="{MARK_FRAME if on_way else "currentColor"}" stroke-width="{2.5 if on_way else 0.8}" '
            f'stroke-opacity="{1 if on_way else 0.6}"/>'
        )

    # the row of the leaves, each with its key written from bottom to top; the leaf a lookup reaches is framed:
    for leaf in placed.leaves:
        left, width = leaf_span(leaf.position, leaf.position, leaves)
        reached: bool = lookup is not None and lookup.leaf_key == leaf.key
        text: str = hexadecimal(leaf.key)
        centre = left + width / 2
        parts.append(
            f'<rect class="art-leaf{" art-path" if reached else ""}" x="{left + 1:.1f}" y="{leaves_top}" '
            f'width="{width - 2:.1f}" height="{LEAF_HEIGHT}" fill="{LEAF_COLOUR}" '
            f'stroke="{MARK_FRAME if reached else "currentColor"}" stroke-width="{2.5 if reached else 0.5}" '
            f'stroke-opacity="{1 if reached else 0.5}"><title>{leaf.key} = {text}</title></rect>'
            f'<text class="art-key" transform="translate({centre + 3.5:.1f} {leaves_top + LEAF_HEIGHT - 5}) '
            f'rotate(-90)" font-size="10" font-family="monospace" fill="currentColor">{text}</text>'
        )

    height: int = leaves_top + LEAF_HEIGHT + MARGIN
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {GUTTER + TREE_WIDTH + 2 * MARGIN} {height}">'
        + "".join(parts)
        + "</svg>"
    )


def sizes_html(variants: tuple[VariantSizes, ...]) -> str:
    """Returns the sizes of the tree and of its variants as a table.

    @param variants: the sizes, from :func:`~system.playground.adaptive_radix_tree_playground.sizes`
    @return: a table with one row per variant: its inner nodes by type, their number and their bytes; the bytes
    count the inner nodes in the layout of the paper, not the leaves
    """
    names: list[str] = [node_type.__name__ for node_type in NODE_TYPES]
    header: str = "".join(f"<th>{name}</th>" for name in names)
    rows: str = "".join(
        f'<tr><td class="art-text">{html.escape(variant.name)}</td>'
        + "".join(f"<td>{variant.nodes[name]:,}</td>" for name in names)
        + f"<td>{variant.inner_nodes:,}</td><td>{variant.inner_node_bytes:,}</td></tr>"
        for variant in variants
    )
    return (
        "<div>inner nodes for the keys shown, and their bytes (16 bytes of header and pointers of 8 bytes per "
        "node; leaves not counted); all rows but the first are computed, not built</div>"
        f"<table><tr><th></th>{header}<th>inner nodes</th><th>bytes</th></tr>{rows}</table>"
    )


# the text of a partial key in the node view: one or two hexadecimal digits:
BYTE_PATTERN: re.Pattern[str] = re.compile(r"[0-9a-fA-F]{1,2}")
# the partial keys of the examples of the node view, in the order in which their children are added. The first is
# the example of the paper (its Figure 5: the partial keys 0, 2, 3 and 255); the others take every 37th byte, so
# that the children arrive in no particular order:
NODE_PRESETS: dict[str, str] = {
    "4 children: the example of the paper": "02, 00, 03, ff",
    "5 children: a Node16": ", ".join(
        f"{37 * number % 256:02x}" for number in range(5)
    ),
    "16 children: a full Node16": ", ".join(
        f"{37 * number % 256:02x}" for number in range(16)
    ),
    "17 children: a Node48": ", ".join(
        f"{37 * number % 256:02x}" for number in range(17)
    ),
    "48 children: a full Node48": ", ".join(
        f"{37 * number % 256:02x}" for number in range(48)
    ),
    "49 children: a Node256": ", ".join(
        f"{37 * number % 256:02x}" for number in range(49)
    ),
}
# the partial key looked up when the node view starts:
DEFAULT_NODE_LOOKUP: str = "03"

# the backgrounds of the node view: an entry of an array that is in use, an entry a lookup reads, and an entry a
# lookup reads and passes by:
USED_COLOUR: str = "rgba(128,128,128,0.3)"
READ_COLOUR: str = "rgba(255,152,0,0.75)"
PASSED_COLOUR: str = "rgba(255,152,0,0.25)"
# the picture of a node, in the units of its own coordinate system: the width of an array, the space left of it
# for the first position of each line, the height of an entry and of the name of an array, and the number of
# entries in one line of an array of 256 entries:
ARRAY_WIDTH: int = 1024
ARRAY_GUTTER: int = 30
ENTRY_HEIGHT: int = 16
ARRAY_NAME_HEIGHT: int = 18
ENTRIES_PER_LINE: int = 64
# the widest an entry is drawn:
MAX_ENTRY_WIDTH: float = 48.0


def parse_bytes(text: str) -> tuple[int, ...]:
    """Reads partial keys from text: bytes written as one or two hexadecimal digits, separated by commas or spaces.

    @param text: the text, e.g. ``"02, 00, 03, ff"``; an empty text is an empty list
    @return: the bytes in the order of the text, duplicates included
    @raise ValueError: if a part of the text is not a byte in hexadecimal digits; the message names the part
    """
    partial_keys: list[int] = []
    for token in text.replace(",", " ").split():
        if BYTE_PATTERN.fullmatch(token) is None:
            raise ValueError(
                f"'{token}' is not a byte: write one or two hexadecimal digits, e.g. 0a or ff"
            )
        partial_keys.append(int(token, 16))
    return tuple(partial_keys)


def parse_lookup_byte(text: str) -> int | None:
    """Reads the byte to look up in the node view: one byte in hexadecimal digits, or nothing.

    @param text: the text, e.g. ``"03"``; spaces around it are ignored
    @return: the byte, or None for an empty text, which shows no lookup
    @raise ValueError: if the text is neither empty nor one byte in hexadecimal digits; the message names it
    """
    token: str = text.strip()
    if not token:
        return None
    if BYTE_PATTERN.fullmatch(token) is None:
        raise ValueError(
            f"'{token}' is not a byte: write one or two hexadecimal digits, e.g. 0a or ff"
        )
    return int(token, 16)


def node_bytes_text(node: InnerNode[int]) -> str:
    """Returns the size of a node as the sum the paper gives for its type.

    @param node: the node
    @return: e.g. ``"16 + 4 + 4 · 8 = 52 bytes"`` for a Node4: its header, its key bytes or child index, if it has
    them, and its pointers of 8 bytes each
    """
    capacity: int = node.CAPACITY
    pointers: str = f"{capacity} · {POINTER_BYTES}"
    if isinstance(node, Node256):
        parts: str = f"{HEADER_BYTES} + {pointers}"
    elif isinstance(node, Node48):
        parts = f"{HEADER_BYTES} + 256 + {pointers}"
    else:
        parts = f"{HEADER_BYTES} + {capacity} + {pointers}"
    return f"{parts} = {node.BYTES} bytes"


def array_svg(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    name: str,
    labels: list[str],
    fills: list[str | None],
    top: int,
    css_class: str,
    per_line: int,
) -> tuple[str, int]:
    """Returns the picture of one array of a node: its name and its entries, in lines.

    @param name: the name of the array, written above it
    @param labels: the text of each entry, empty for an entry that is not in use
    @param fills: the background of each entry, None for none
    @param top: the upper edge of the name of the array in the picture
    @param css_class: the class of the elements of the entries
    @param per_line: the number of entries in one line
    @return: the SVG elements of the array, and the upper edge of whatever comes below it
    """
    parts: list[str] = [
        f'<text x="{ARRAY_GUTTER}" y="{top + ARRAY_NAME_HEIGHT - 5}" font-size="11" fill="currentColor">'
        f"{name}</text>"
    ]
    width: float = min(ARRAY_WIDTH / per_line, MAX_ENTRY_WIDTH)
    lines: int = (len(labels) + per_line - 1) // per_line
    for position, (label, fill) in enumerate(zip(labels, fills)):
        line, column = divmod(position, per_line)
        left: float = ARRAY_GUTTER + column * width
        entry_top: int = top + ARRAY_NAME_HEIGHT + line * ENTRY_HEIGHT
        # an array of several lines says at the left of each line which position the line starts with:
        if column == 0 and lines > 1:
            parts.append(
                f'<text x="{ARRAY_GUTTER - 4}" y="{entry_top + 12}" font-size="9" font-family="monospace" '
                f'text-anchor="end" fill="currentColor">{position:02x}</text>'
            )
        parts.append(
            f'<rect class="{css_class}" x="{left:.1f}" y="{entry_top}" width="{width:.1f}" '
            f'height="{ENTRY_HEIGHT}" fill="{fill or "none"}" stroke="currentColor" stroke-width="0.5" '
            f'stroke-opacity="0.5"><title>position {position} (hexadecimal {position:02x})</title></rect>'
        )
        if label:
            parts.append(
                f'<text x="{left + width / 2:.1f}" y="{entry_top + 12}" font-size="9" font-family="monospace" '
                f'text-anchor="middle" fill="currentColor">{label}</text>'
            )
    return "".join(parts), top + ARRAY_NAME_HEIGHT + lines * ENTRY_HEIGHT + 6


def child_label(child: InnerNode[int] | Leaf[int] | None) -> str:
    """Returns the text of a pointer in the node view: an arrow and the partial key of the child it leads to.

    @param child: the child, a leaf built by
    :func:`~system.playground.adaptive_radix_tree_playground.build_node`, or None for a pointer that is not in use
    @return: e.g. ``"→ff"``; an empty text for no child
    """
    if child is None:
        return ""
    assert isinstance(child, Leaf), "the children of the node view are leaves"
    return f"→{child.key.hex()}"


def node_layout_svg(  # pylint: disable=too-many-locals
    node: InnerNode[int], lookup: int | None = None
) -> str:
    """Returns the picture of the arrays of one inner node, as its type stores its children.

    A Node4 and a Node16 have an array of key bytes, sorted, and an array of pointers at the same positions. A
    Node48 has a child index with one entry per value of a byte, which holds the position of a pointer, and an
    array of 48 pointers. A Node256 has an array of 256 pointers, one per value of a byte.

    @param node: the node, built by :func:`~system.playground.adaptive_radix_tree_playground.build_node`
    @param lookup: the partial key to look up, None to show no lookup
    @return: an SVG picture of the arrays; an entry in use is tinted, the entries a lookup reads have the colour of
    the lookup. The entries of the key bytes have the class ``art-keys``, of the child index ``art-index``, of the
    pointers ``art-pointers``
    """
    parts: list[str] = []
    top: int = 4
    if isinstance(node, Node256):
        # one array: the byte is the position of the pointer, so a dot for a pointer in use says everything:
        labels: list[str] = [
            "" if child is None else "•" for child in node.child_pointers
        ]
        fills: list[str | None] = [USED_COLOUR if label else None for label in labels]
        if lookup is not None:
            fills[lookup] = READ_COLOUR
        array, top = array_svg(
            "pointers (256, one per value of the byte; a dot is a pointer in use, and its position is the byte "
            "of its child)",
            labels,
            fills,
            top,
            "art-pointers",
            ENTRIES_PER_LINE,
        )
        parts.append(array)
    elif isinstance(node, Node48):
        # two arrays: the byte is the position in the child index, whose entry is the position of the pointer:
        labels = [
            "" if position is None else str(position) for position in node.child_index
        ]
        fills = [USED_COLOUR if label else None for label in labels]
        pointer: int | None = None if lookup is None else node.child_index[lookup]
        if lookup is not None:
            fills[lookup] = READ_COLOUR
        array, top = array_svg(
            "child index (256 entries of one byte, one per value of the byte; an entry holds the position "
            "of a pointer)",
            labels,
            fills,
            top,
            "art-index",
            ENTRIES_PER_LINE,
        )
        parts.append(array)
        labels = [child_label(child) for child in node.child_pointers]
        labels += [""] * (node.CAPACITY - len(labels))
        fills = [USED_COLOUR if label else None for label in labels]
        if pointer is not None:
            fills[pointer] = READ_COLOUR
        array, top = array_svg(
            "pointers (48, in the order in which the children were added; the first 16 came sorted from "
            "the Node16 this node replaced)",
            labels,
            fills,
            top,
            "art-pointers",
            node.CAPACITY,
        )
        parts.append(array)
    else:
        # two arrays at the same positions: the key bytes, sorted, and the pointers:
        pairs: list[tuple[int, InnerNode[int] | Leaf[int]]] = node.children()
        labels = [f"{byte:02x}" for byte, _ in pairs]
        labels += [""] * (node.CAPACITY - len(labels))
        fills = [USED_COLOUR if label else None for label in labels]
        found: int | None = None
        if lookup is not None:
            # the lookup compares the key bytes from the left until it finds the byte or a greater one:
            for position, (byte, _) in enumerate(pairs):
                fills[position] = READ_COLOUR if byte == lookup else PASSED_COLOUR
                if byte >= lookup:
                    found = position if byte == lookup else None
                    break
        array, top = array_svg(
            f"key bytes ({node.CAPACITY}, sorted)",
            labels,
            fills,
            top,
            "art-keys",
            node.CAPACITY,
        )
        parts.append(array)
        labels = [child_label(child) for _, child in pairs]
        labels += [""] * (node.CAPACITY - len(labels))
        fills = [USED_COLOUR if label else None for label in labels]
        if found is not None:
            fills[found] = READ_COLOUR
        array, top = array_svg(
            f"pointers ({node.CAPACITY}, at the positions of their key bytes)",
            labels,
            fills,
            top,
            "art-pointers",
            node.CAPACITY,
        )
        parts.append(array)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {ARRAY_GUTTER + ARRAY_WIDTH + 4} {top}">'
        + "".join(parts)
        + "</svg>"
    )


def node_lookup_text(node: InnerNode[int], lookup: int) -> str:
    """Says how a node of its type finds the child of a partial key, and what it finds.

    @param node: the node
    @param lookup: the partial key to look up
    @return: a sentence of HTML
    """
    byte: str = f"{lookup:02x}"
    found: bool = node.find_child(lookup) is not None
    result: str = "the child is found" if found else "there is <b>no child</b>"
    if isinstance(node, Node256):
        return (
            f"lookup of {byte}: one array access. The pointer at position {lookup} (hexadecimal {byte}) is "
            f"{'in use' if found else 'empty'}: {result}."
        )
    if isinstance(node, Node48):
        position: int | None = node.child_index[lookup]
        where: str = f"the child index at position {lookup} (hexadecimal {byte})"
        # an empty entry ends the lookup after the first array; otherwise the entry leads to the pointer:
        if position is None:
            return f"lookup of {byte}: one array access. {where.capitalize()} is empty: {result}."
        return (
            f"lookup of {byte}: two array accesses. {where.capitalize()} holds {position}, so the child is the "
            f"pointer at position {position}: {result}."
        )
    how: str = (
        "compares the key bytes one after the other"
        if node.CAPACITY == 4
        else "searches the sorted key bytes (the paper compares all 16 at once with one processor instruction, "
        "or uses a binary search; the picture marks a search from the left)"
    )
    return f"lookup of {byte}: the node {how}: {result}."


def node_header_html(node: InnerNode[int]) -> str:
    """Returns the line above the picture of a node: its type, its children and its size.

    @param node: the node
    @return: a line of HTML
    """
    return (
        f"<div><b>{type(node).__name__}</b>: {node.number_of_children()} of {node.CAPACITY} children; "
        f"{node_bytes_text(node)} (header, "
        + (
            ""
            if isinstance(node, Node256)
            else "child index, " if isinstance(node, Node48) else "key bytes, "
        )
        + "pointers)</div>"
    )


class NodeLayoutPlayground:  # pylint: disable=too-many-instance-attributes
    """The widgets of the node view: partial keys added to one inner node, and the arrays of the node; the node
    is replaced by the next larger type when it is full. :attr:`widget` is what the notebook shows.
    """

    def __init__(self) -> None:
        """Builds the widgets with the example of the paper, all its children added, and the default lookup."""
        # set while the view writes the keys of an example into its field:
        self.writing_example: bool = False
        # set while the view sets its own slider, whose observer would otherwise react:
        self.refreshing: bool = False
        first_preset: str = next(iter(NODE_PRESETS))
        # the controls: an example, the partial keys, the number of children added and the byte to look up:
        self.preset = widgets.Dropdown(
            options=[*NODE_PRESETS, OWN_KEYS],
            value=first_preset,
            description="example:",
            style={"description_width": "initial"},
            layout=widgets.Layout(width="360px"),
        )
        self.partial_keys = widgets.Text(
            value=NODE_PRESETS[first_preset],
            description="partial keys:",
            continuous_update=False,
            style={"description_width": "initial"},
            layout=widgets.Layout(width="700px"),
        )
        self.added = widgets.IntSlider(
            value=0,
            min=0,
            max=1,
            description="children added:",
            style={"description_width": "initial"},
            layout=widgets.Layout(width="420px"),
        )
        self.lookup_byte = widgets.Text(
            value=DEFAULT_NODE_LOOKUP,
            description="look up byte:",
            continuous_update=False,
            style={"description_width": "initial"},
            layout=widgets.Layout(width="200px"),
        )
        # the line for invalid input and the view:
        self.error = widgets.HTML()
        self.view = widgets.HTML()
        # the partial keys in the order in which they are added, and the byte looked up, None for none:
        self.bytes: tuple[int, ...] = ()
        self.lookup: int | None = None
        # the observers of the controls:
        self.preset.observe(lambda _: self.preset_changed(), names="value")
        self.partial_keys.observe(lambda _: self.keys_changed(), names="value")
        self.lookup_byte.observe(lambda _: self.input_changed(), names="value")
        self.added.observe(lambda _: self.show_node(), names="value")
        self.widget = widgets.VBox(
            [
                widgets.HTML(BOX_STYLE),
                self.preset,
                self.partial_keys,
                widgets.HBox([self.added, self.lookup_byte]),
                self.error,
                self.view,
            ]
        )
        self.input_changed(show_all=True)

    def preset_changed(self) -> None:
        """Writes the partial keys of the chosen example into their field; the entry for the reader's own keys
        leaves the field as it is."""
        name: str = cast(str, self.preset.value)
        if name == OWN_KEYS:
            return
        self.writing_example = True
        self.partial_keys.value = NODE_PRESETS[name]
        self.writing_example = False

    def keys_changed(self) -> None:
        """Shows the partial keys of the field; keys the reader wrote switch the examples to the entry for own
        keys."""
        if not self.writing_example:
            self.preset.value = OWN_KEYS
        self.input_changed(show_all=True)

    def input_changed(self, show_all: bool = False) -> None:
        """Reads the controls and shows the node; invalid input shows an error line instead, and the view keeps
        what it showed for the last valid input.

        @param show_all: whether to add all children, as after a change of the partial keys; otherwise the number
        of children added stays
        """
        # read the partial keys and the byte to look up, which may be left empty:
        try:
            partial_keys: tuple[int, ...] = tuple(
                dict.fromkeys(parse_bytes(self.partial_keys.value))
            )
            looked_up: int | None = parse_lookup_byte(self.lookup_byte.value)
        except ValueError as error:
            self.error.value = f"<b>{html.escape(str(error))}</b> — the view shows the last valid input"
            return
        self.error.value = ""
        show_all = show_all or partial_keys != self.bytes
        self.bytes = partial_keys
        self.lookup = looked_up

        # the slider covers the children of these keys; its own observer must not draw before it is set:
        self.refreshing = True
        shown: int = (
            len(partial_keys) if show_all else min(self.added.value, len(partial_keys))
        )
        self.added.max = len(partial_keys)
        self.added.value = shown
        self.refreshing = False
        self.show_node()

    def show_node(self) -> None:
        """Shows the node with the children the slider selects, and the lookup in it."""
        if self.refreshing:
            return
        node: InnerNode[int] = build_node(self.bytes[: self.added.value])
        lookup: str = (
            ""
            if self.lookup is None
            else f"<div>{node_lookup_text(node, self.lookup)}</div>"
        )
        self.view.value = (
            '<div class="art-box">'
            + node_header_html(node)
            + node_layout_svg(node, self.lookup)
            + lookup
            + "</div>"
        )


class AdaptiveRadixTreePlayground:  # pylint: disable=too-many-instance-attributes
    """The adaptive radix tree playground's widgets: the sets of keys, the keys, the lookup key, the inserts to
    show, and the views of the tree and its sizes; :attr:`widget` is what the notebook shows.
    """

    def __init__(self) -> None:
        """Builds the widgets with the first set of keys, all of them inserted, and the default lookup key."""
        # set while the playground sets its own controls, whose observers would otherwise react:
        self.refreshing: bool = False
        # set while the keys of an example are written into the field of the stored keys:
        self.writing_example: bool = False
        first_preset: str = next(iter(PRESETS))
        # the controls: a set of keys to start from, the keys, the lookup key and the number of inserts shown:
        self.preset = widgets.Dropdown(
            options=[*PRESETS, OWN_KEYS],
            value=first_preset,
            description="example:",
            style={"description_width": "initial"},
            layout=widgets.Layout(width="360px"),
        )
        self.keys = widgets.Text(
            value=PRESETS[first_preset],
            description="stored keys:",
            continuous_update=False,
            style={"description_width": "initial"},
            layout=widgets.Layout(width="700px"),
        )
        self.lookup_key = widgets.Text(
            value=DEFAULT_LOOKUP,
            description="look up key:",
            continuous_update=False,
            style={"description_width": "initial"},
            layout=widgets.Layout(width="260px"),
        )
        self.inserts = widgets.IntSlider(
            value=0,
            min=0,
            max=1,
            description="inserts shown:",
            style={"description_width": "initial"},
            layout=widgets.Layout(width="420px"),
        )
        # the line for invalid input, the caption of the step, the picture and the sizes:
        self.error = widgets.HTML()
        self.caption = widgets.HTML()
        self.view = widgets.HTML()
        self.summary = widgets.HTML()
        # the keys in the order of their inserts, their steps, the key looked up, and the tree the views show:
        self.stored: tuple[int, ...] = ()
        self.steps: tuple[InsertStep, ...] = ()
        self.key: int = 0
        self.tree: AdaptiveRadixTree[int] = build_tree(())
        # the observers of the controls:
        self.preset.observe(lambda _: self.preset_changed(), names="value")
        self.keys.observe(lambda _: self.keys_changed(), names="value")
        self.lookup_key.observe(lambda _: self.input_changed(), names="value")
        self.inserts.observe(lambda _: self.show_step(), names="value")
        # the controls above everything they change, then the caption, the picture and the sizes:
        self.widget = widgets.VBox(
            [
                widgets.HTML(BOX_STYLE),
                self.preset,
                self.keys,
                self.lookup_key,
                self.error,
                widgets.HTML(LEGEND),
                self.inserts,
                self.caption,
                self.view,
                self.summary,
            ]
        )
        self.input_changed(show_all=True)

    def preset_changed(self) -> None:
        """Writes the keys of the chosen example into the field of the stored keys, which shows them; the entry
        for the reader's own keys leaves the field as it is."""
        name: str = cast(str, self.preset.value)
        if name == OWN_KEYS:
            return
        self.writing_example = True
        self.keys.value = PRESETS[name]
        self.writing_example = False

    def keys_changed(self) -> None:
        """Shows the stored keys of the field; keys the reader wrote switch the examples to the entry for own keys,
        so that every example can be chosen again."""
        if not self.writing_example:
            self.preset.value = OWN_KEYS
        self.input_changed(show_all=True)

    def input_changed(self, show_all: bool = False) -> None:
        """Reads the controls and shows the tree; invalid input shows an error line instead, and the views keep
        what they showed for the last valid input.

        @param show_all: whether to show all inserts; otherwise the number of inserts shown stays. Stored keys
        other than those the views show always show all their inserts, also if they were entered while the lookup
        key was invalid.
        """
        if self.refreshing:
            return

        # read the stored keys and the lookup key; on invalid input say what is wrong and change nothing else:
        try:
            stored: tuple[int, ...] = distinct_keys(parse_keys(self.keys.value))
            if not self.lookup_key.value.strip():
                raise ValueError("enter a key to look up")
            key: int = parse_key(self.lookup_key.value)
        except ValueError as error:
            self.error.value = f"<b>{html.escape(str(error))}</b> — the view shows the last valid input"
            return
        self.error.value = ""
        show_all = show_all or stored != self.stored
        self.stored = stored
        self.steps = insert_steps(stored)
        self.key = key

        # the slider covers the inserts of these keys; its own observer must not draw before it is set:
        self.refreshing = True
        shown: int = len(stored) if show_all else min(self.inserts.value, len(stored))
        self.inserts.max = len(stored)
        self.inserts.value = shown
        self.refreshing = False
        self.show_step()

    def show_step(self) -> None:
        """Shows the tree after the inserts the slider selects, the way of the lookup key in it, and its sizes."""
        if self.refreshing:
            return
        shown: int = self.inserts.value
        keys: tuple[int, ...] = self.stored[:shown]

        # the events hold values only, so the tree of a step is built again from its keys:
        self.tree = build_tree(keys)
        lookup: Lookup = lookup_path(self.tree, self.key)
        # two boxes, each under its own title: what the last insert did, and the lookup in the tree after it:
        self.caption.value = (
            f'<div class="art-box">{INSERT_TITLE}'
            + step_html(
                self.steps[shown - 1] if shown else None, shown, len(self.stored)
            )
            + "</div>"
        )
        self.view.value = (
            f'<div class="art-box">{LOOKUP_TITLE}'
            + key_html(self.key)
            + tree_svg(layout(self.tree), lookup)
            + lookup_steps_html(lookup)
            + outcome_html(self.key, lookup)
            + "</div>"
        )
        self.summary.value = f'<div class="art-box">{sizes_html(sizes(keys))}</div>'
