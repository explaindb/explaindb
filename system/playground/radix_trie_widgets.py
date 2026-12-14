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

"""Widgets of the radix trie playground: the whole trie with the way of a key through it, and its sizes.

The view shows the lookup key as a string of bits, cut into one coloured section per level of the trie. Below it, a
picture shows the whole trie: one row per level with all nodes of that level, each node a row of child slots, and the
leaves at the bottom. The nodes on the way of the key are framed; in each of them the section of its level selects one
slot. A table compares the sizes of the trie built in advance with those of a trie that creates its nodes on demand.
"""

from __future__ import annotations

import html
import re
from typing import cast

import ipywidgets as widgets

from system.indexes.radix_trie import RadixTrie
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

# the text of a key: a decimal number, or bits after the prefix 0b:
KEY_PATTERN: re.Pattern[str] = re.compile(r"0[bB][01]+|-?[0-9]+")
# the keys stored when the playground starts: two neighbours (180, 181), which share their way down to the last
# level, and keys spread over the range:
DEFAULT_KEYS: str = "5, 23, 42, 180, 181, 200"
# the key looked up and the bits per level when the playground starts:
DEFAULT_LOOKUP: str = "180"
DEFAULT_BITS_PER_LEVEL: int = 2

# The playground sets no text colour, so its text keeps the colour of the theme; its backgrounds are translucent
# tints, as in the other playgrounds, that show light over a light page and dark over a dark one.

# the colour of each level as red, green, blue: of its section of bits in the key, and of the slot that section
# selects; a trie has at most KEY_BITS levels:
LEVEL_RGB: tuple[str, ...] = (
    "33,150,243",
    "255,152,0",
    "76,175,80",
    "156,39,176",
    "244,67,54",
    "0,188,212",
    "205,180,0",
    "121,85,72",
)
# how opaque a level's colour is behind the bits of the key, and in the picture, whose slots are small:
BITS_ALPHA: float = 0.35
PICTURE_ALPHA: float = 0.9
# the fill of a node or leaf with at least one stored key in or below it:
OCCUPIED_COLOUR: str = "rgba(128,128,128,0.55)"
# the frame of the nodes and the leaf on the way of the key, a grey that shows on light and dark pages:
MARK_FRAME: str = "#808080"

# the picture of the trie, in the units of its own coordinate system; it is scaled to the width of the page.
# the width of the rows of nodes; the 2 ** KEY_BITS leaves get 4 units each:
TREE_WIDTH: int = 1024
# the space left and right of the rows, and above the first row:
MARGIN: int = 8
# the height of a level: its caption, its row of nodes, and the lines to the next level:
LEVEL_HEIGHT: int = 64
CAPTION_HEIGHT: int = 18
NODE_HEIGHT: int = 14
LEAF_HEIGHT: int = 10
# the height below the leaves for the smallest and the largest key:
FOOTER_HEIGHT: int = 16
# a slot narrower than this gets no dividing line to its neighbour:
MIN_SLOT_WIDTH: float = 3.0
# the font sizes tried for the label of a slot, largest first, each with the width of one of its characters; a slot
# too narrow for the smallest gets no label:
LABEL_FONTS: tuple[tuple[int, float], ...] = ((10, 6.2), (8, 5.0))

# the style of the view, shown once in a widget of its own (a style element in an HTML widget applies to the whole
# page): the box, the table of sizes, whose rows the theme does not colour, and the bits of the key:
BOX_STYLE: str = (
    "<style>.rt-box {border:1px solid rgba(128,128,128,0.5); background:rgba(128,128,128,0.08); padding:6px; "
    "margin:6px 0; line-height:1.5; overflow-x:auto} "
    "div.rt-box table tr:nth-child(n), div.rt-box table tr:hover {background:transparent} "
    "div.rt-box table {border-collapse:collapse; margin:2px 0 8px 0} "
    "div.rt-box th, div.rt-box td {border:1px solid rgba(128,128,128,0.5); padding:1px 6px; text-align:center} "
    "div.rt-box th {font-weight:normal} "
    "div.rt-box td.rt-text {text-align:left} "
    "div.rt-box .rt-bits {font-family:monospace; padding:1px 4px; margin-right:2px} "
    "div.rt-box svg {width:100%; min-width:640px; max-width:1100px; display:block}</style>"
)
# the legend above the view:
LEGEND: str = (
    "Each row of the picture is one level of the trie and shows all its nodes; a node is a row of child slots, one "
    "per value of a section of bits; where a slot is wide enough, it shows the bits that select it. The bottom row "
    "shows the leaves, one per key from 0 to 255. "
    f'<span style="background:{OCCUPIED_COLOUR}; padding:0 6px">Grey</span> nodes and leaves have at least one '
    "stored key in or below them: these are the nodes a trie that creates its nodes on demand would have. A "
    f'<span style="box-shadow:inset 0 0 0 3px {MARK_FRAME}; padding:0 6px">frame</span> marks the nodes on the way '
    "of the lookup key; the slot its section selects has the colour of that section."
)


def level_colour(level: int, alpha: float) -> str:
    """Returns the colour of a level with the given opacity.

    @param level: the level, from 0
    @param alpha: the opacity, from 0 (transparent) to 1
    @return: the colour as a CSS ``rgba(...)`` value
    """
    return f"rgba({LEVEL_RGB[level]},{alpha})"


def parse_key(text: str) -> int:
    """Reads one key from text: a decimal number, or a number in bits written as ``0b...``.

    @param text: the text, e.g. ``"180"`` or ``"0b10110100"``; spaces around it are ignored
    @return: the key
    @raise ValueError: if the text is not such a number, or the number is outside the range 0 to
    ``2 ** KEY_BITS - 1``; the message names the text
    """
    token: str = text.strip()
    # only a decimal number, with a sign so that a negative number is reported as outside the range, or bits after
    # the prefix 0b are a key; Python's int alone would also read spaces, underscores and other digits:
    if KEY_PATTERN.fullmatch(token) is None:
        raise ValueError(
            f"'{token}' is not a key: write a decimal number or bits as 0b..."
        )
    key: int = int(token, 2) if token[:2].lower() == "0b" else int(token)

    if not 0 <= key < 2**KEY_BITS:
        raise ValueError(f"key {token} is not in the range 0 to {2**KEY_BITS - 1}")
    return key


def parse_keys(text: str) -> tuple[int, ...]:
    """Reads a list of keys from text, separated by commas or spaces; see :func:`parse_key` for one key.

    @param text: the text, e.g. ``"5, 23, 0b101010"``; an empty text is an empty list
    @return: the keys in the order of the text, duplicates included
    @raise ValueError: if a part of the text is not a key in the range; the message names the part
    """
    return tuple(parse_key(token) for token in text.replace(",", " ").split())


def key_bits_html(shape: TrieShape, key: int) -> str:
    """Returns the key as a string of bits, each section in the colour of its level.

    @param shape: the shape of the trie
    @param key: the key
    @return: a line of HTML: the key as a decimal number and its sections of bits
    """
    sections: str = "".join(
        f'<span class="rt-bits" style="background:{level_colour(level, BITS_ALPHA)}">{bits}</span>'
        for level, bits in enumerate(key_sections(shape, key))
    )
    return f"<div>key {key} = {sections}</div>"


def node_span(shape: TrieShape, level: int, position: int) -> tuple[float, float]:
    """Returns where a node lies in its row of the picture.

    @param shape: the shape of the trie
    @param level: the level of the node, from 0 for the root to ``shape.levels`` for the leaves
    @param position: the position of the node in its level, from the left
    @return: the left edge and the width of the node; the nodes of a level share the width of the row evenly, with
    a gap between neighbours
    """
    cell: float = TREE_WIDTH / shape.fan_out**level
    gap: float = min(6.0, cell / 4)
    return MARGIN + position * cell + gap / 2, cell - gap


def slot_label_font(shape: TrieShape, slot_width: float) -> int | None:
    """Returns the font size in which the label of a slot, the bits that select it, fits into the slot.

    @param shape: the shape of the trie; a label has ``shape.bits_per_level`` characters
    @param slot_width: the width of the slot in the picture
    @return: the largest font size of :data:`LABEL_FONTS` in which the label fits, or None if it fits in none
    """
    for size, character_width in LABEL_FONTS:
        if shape.bits_per_level * character_width + 1 <= slot_width:
            return size
    return None


def level_top(level: int) -> int:
    """Returns the upper edge of the row of nodes of a level in the picture.

    @param level: the level, from 0
    @return: the upper edge, below the caption of the level
    """
    return MARGIN + level * LEVEL_HEIGHT + CAPTION_HEIGHT


def tree_svg(  # pylint: disable=too-many-locals
    shape: TrieShape,
    occupancy: list[tuple[bool, ...]],
    lookup: Lookup,
    revealed: int,
) -> str:
    """Returns the picture of the whole trie, with the way of a key as far as it is revealed.

    @param shape: the shape of the trie
    @param occupancy: for every node whether stored keys lie in or below it, from
    :func:`~system.playground.radix_trie_playground.occupancy_by_level`
    @param lookup: the way of the key, from :func:`~system.playground.radix_trie_playground.lookup_path`
    @param revealed: the number of levels of the way to show, from 0 to the number of levels of the trie; with all
    levels shown, the leaf at the end is marked as well
    @return: an SVG picture: per level a caption and a row with all nodes of the level, lines from every slot to its
    child, and the row of the leaves; the element of a node has the class ``rt-node``, that of a leaf ``rt-leaf``,
    with ``rt-occupied`` if stored keys lie in or below it and ``rt-path`` if it is on the revealed way; a slot that
    is wide enough holds the bits that select it, in an element of the class ``rt-label``
    """
    parts: list[str] = []
    # the position of the node of the way on each level: the root, then the child each step selects:
    on_way: list[int] = [0]
    for step in lookup.steps:
        on_way.append(on_way[-1] * shape.fan_out + step.child)

    for level in range(shape.levels):
        top: int = level_top(level)
        below: int = level_top(level + 1)
        shown: bool = level < revealed
        step = lookup.steps[level]

        # the caption of the level; a revealed level says which child its section selects:
        caption: str = f"level {level}"
        if shown:
            caption += f": the section {step.bits} selects child {step.child} of {shape.fan_out}"
            parts.append(
                f'<rect x="{MARGIN}" y="{top - CAPTION_HEIGHT + 3}" width="10" height="10" '
                f'fill="{level_colour(level, PICTURE_ALPHA)}"/>'
            )
        parts.append(
            f'<text x="{MARGIN + (14 if shown else 0)}" y="{top - 6}" font-size="12" fill="currentColor">'
            f"{caption}</text>"
        )

        # the lines from every slot to its child, the dividing lines between the slots, the labels of the slots,
        # and the nodes:
        lines: list[str] = []
        dividers: list[str] = []
        labels: list[str] = []
        for position, occupied in enumerate(occupancy[level]):
            left, width = node_span(shape, level, position)
            slot: float = width / shape.fan_out
            font: int | None = slot_label_font(shape, slot)
            for child in range(shape.fan_out):
                child_left, child_width = node_span(
                    shape, level + 1, position * shape.fan_out + child
                )
                lines.append(
                    f"M{left + (child + 0.5) * slot:.1f} {top + NODE_HEIGHT}"
                    f"L{child_left + child_width / 2:.1f} {below}"
                )
                # the label of a slot is the section of bits that selects it, e.g. 00, 01, 10, 11:
                if font is not None:
                    labels.append(
                        f'<text class="rt-label" x="{left + (child + 0.5) * slot:.1f}" '
                        f'y="{top + NODE_HEIGHT - 3.5}" font-size="{font}" font-family="monospace" '
                        f'text-anchor="middle" fill="currentColor">'
                        f"{format(child, f'0{shape.bits_per_level}b')}</text>"
                    )
                if child > 0 and slot >= MIN_SLOT_WIDTH:
                    dividers.append(f"M{left + child * slot:.1f} {top}v{NODE_HEIGHT}")

            # a node with stored keys below it is grey; the node of the revealed way is framed:
            classes: str = "rt-node" + (" rt-occupied" if occupied else "")
            way: bool = shown and position == on_way[level]
            parts.append(
                f'<rect class="{classes}{" rt-path" if way else ""}" x="{left:.1f}" y="{top}" '
                f'width="{width:.1f}" height="{NODE_HEIGHT}" '
                f'fill="{OCCUPIED_COLOUR if occupied else "none"}" '
                f'stroke="{MARK_FRAME if way else "currentColor"}" '
                f'stroke-width="{2.5 if way else 0.5}" stroke-opacity="{1 if way else 0.5}"/>'
            )
        parts.append(
            f'<path d="{"".join(lines)}" stroke="currentColor" stroke-width="0.5" stroke-opacity="0.3" '
            'fill="none"/>'
        )
        if dividers:
            parts.append(
                f'<path d="{"".join(dividers)}" stroke="currentColor" stroke-width="0.5" '
                'stroke-opacity="0.5" fill="none"/>'
            )

        # on a revealed level the selected slot and its line to the child have the colour of the level:
        if shown:
            left, width = node_span(shape, level, on_way[level])
            slot = width / shape.fan_out
            child_left, child_width = node_span(shape, level + 1, on_way[level + 1])
            colour: str = level_colour(level, PICTURE_ALPHA)
            parts.append(
                f'<rect class="rt-slot" x="{left + step.child * slot:.1f}" y="{top}" width="{slot:.1f}" '
                f'height="{NODE_HEIGHT}" fill="{colour}"/>'
                f'<path class="rt-way" d="M{left + (step.child + 0.5) * slot:.1f} {top + NODE_HEIGHT}'
                f'L{child_left + child_width / 2:.1f} {below}" stroke="{colour}" '
                'stroke-width="2.5" fill="none"/>'
            )

        # the labels lie above everything else of the level, so that the coloured slot does not hide its own:
        parts.extend(labels)

    # the row of the leaves; the leaf of the key is framed once the whole way is revealed:
    top = level_top(shape.levels)
    parts.append(
        f'<text x="{MARGIN}" y="{top - 6}" font-size="12" fill="currentColor">leaves</text>'
    )
    for position, occupied in enumerate(occupancy[shape.levels]):
        left, width = node_span(shape, shape.levels, position)
        classes = "rt-leaf" + (" rt-occupied" if occupied else "")
        way = revealed >= shape.levels and position == on_way[shape.levels]
        parts.append(
            f'<rect class="{classes}{" rt-path" if way else ""}" x="{left:.1f}" y="{top}" width="{width:.1f}" '
            f'height="{LEAF_HEIGHT}" fill="{OCCUPIED_COLOUR if occupied else "none"}" '
            f'stroke="{MARK_FRAME if way else "currentColor"}" stroke-width="{2.5 if way else 0.5}" '
            f'stroke-opacity="{1 if way else 0.5}"/>'
        )

    # below the leaves, the smallest and the largest key:
    bottom: int = top + LEAF_HEIGHT + FOOTER_HEIGHT
    parts.append(
        f'<text x="{MARGIN}" y="{bottom - 3}" font-size="11" fill="currentColor">0</text>'
        f'<text x="{MARGIN + TREE_WIDTH}" y="{bottom - 3}" font-size="11" fill="currentColor" '
        f'text-anchor="end">{2**KEY_BITS - 1}</text>'
    )
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {TREE_WIDTH + 2 * MARGIN} {bottom}">'
        + "".join(parts)
        + "</svg>"
    )


def path_html(
    shape: TrieShape,
    key: int,
    occupancy: list[tuple[bool, ...]],
    lookup: Lookup,
    revealed: int,
) -> str:
    """Returns the view of a lookup: the key in bits, the picture of the trie, and what the leaf holds.

    @param shape: the shape of the trie
    @param key: the key looked up
    @param occupancy: for every node whether stored keys lie in or below it, see :func:`tree_svg`
    @param lookup: the way of the key, from :func:`~system.playground.radix_trie_playground.lookup_path`
    @param revealed: the number of levels of the way to show, from 0 (only the key and the trie) to the number of
    levels of the trie; with all levels shown, the view says what the leaf at the end holds
    @return: the key in bits, the picture of :func:`tree_svg` and, at the end, a line on the leaf
    """
    parts: list[str] = [
        key_bits_html(shape, key),
        tree_svg(shape, occupancy, lookup, revealed),
    ]

    # below the last level lies the leaf of the key:
    if revealed >= shape.levels:
        result: str = (
            f"it holds {key}: <b>found</b>"
            if lookup.found
            else "it is empty: <b>not found</b>"
        )
        parts.append(f"<div>leaf of the key {key}: {result}</div>")
    return "".join(parts)


def statistics_html(shape: TrieShape, sizes: TrieStatistics) -> str:
    """Returns the sizes of the trie as a table: built in advance and built on demand.

    @param shape: the shape of the trie
    @param sizes: the sizes, from :func:`~system.playground.radix_trie_playground.statistics`
    @return: a line on the shape and a table with one row per variant; the memory counts the pointers of the inner
    nodes only, :data:`~system.playground.radix_trie_playground.POINTER_BYTES` bytes each
    """
    rows: list[tuple[str, int, int, int, int]] = [
        (
            "built in advance (as this trie is)",
            sizes.built_inner_nodes,
            sizes.built_pointers,
            sizes.built_bytes,
            sizes.built_leaves,
        ),
        (
            "nodes created on demand (computed)",
            sizes.on_demand_inner_nodes,
            sizes.on_demand_pointers,
            sizes.on_demand_bytes,
            sizes.on_demand_leaves,
        ),
    ]
    body: str = "".join(
        f'<tr><td class="rt-text">{html.escape(label)}</td><td>{inner_nodes}</td><td>{pointers}</td>'
        f"<td>{pointer_bytes}</td><td>{leaves}</td></tr>"
        for label, inner_nodes, pointers, pointer_bytes, leaves in rows
    )
    return (
        f"<div>{shape.bits_per_level} bit(s) per level: {shape.levels} level(s), {shape.fan_out} pointers per "
        f"inner node, {POINTER_BYTES} bytes per pointer</div>"
        "<table><tr><th></th><th>inner nodes</th><th>pointers</th><th>bytes of the pointers</th>"
        f"<th>leaves</th></tr>{body}</table>"
    )


class RadixTriePlayground:  # pylint: disable=too-many-instance-attributes
    """The radix trie playground's widgets: the bits per level, the stored keys, the lookup key, the levels to
    reveal, and the views of the path and the sizes; :attr:`widget` is what the notebook shows.
    """

    def __init__(self) -> None:
        """Builds the widgets with the default keys, shape and lookup key, and all levels revealed."""
        # set while the playground sets its own controls, whose observers would otherwise react:
        self.refreshing: bool = False
        # the controls: the shape, the stored keys, the lookup key and the number of levels to reveal:
        self.bits = widgets.ToggleButtons(
            options=[(str(bits), bits) for bits in BITS_PER_LEVEL],
            value=DEFAULT_BITS_PER_LEVEL,
            description="bits per level:",
            style={"button_width": "auto", "description_width": "initial"},
        )
        self.keys = widgets.Text(
            value=DEFAULT_KEYS,
            description="stored keys:",
            continuous_update=False,
            style={"description_width": "initial"},
            layout=widgets.Layout(width="420px"),
        )
        self.lookup_key = widgets.Text(
            value=DEFAULT_LOOKUP,
            description="look up key:",
            continuous_update=False,
            style={"description_width": "initial"},
            layout=widgets.Layout(width="220px"),
        )
        self.levels = widgets.IntSlider(
            value=0,
            min=0,
            max=1,
            description="levels shown:",
            style={"description_width": "initial"},
        )
        # the line for invalid input, the path and the sizes:
        self.error = widgets.HTML()
        self.view = widgets.HTML()
        self.summary = widgets.HTML()
        # the shape, the trie, which of its nodes have stored keys below them, the key looked up and its way, as
        # the views show them:
        self.shape: TrieShape = TrieShape(DEFAULT_BITS_PER_LEVEL)
        self.trie: RadixTrie[int, int] = build_trie(self.shape, ())
        self.occupancy: list[tuple[bool, ...]] = occupancy_by_level(
            self.trie, self.shape
        )
        self.key: int = 0
        self.lookup: Lookup = lookup_path(self.trie, self.shape, self.key)
        # the observers of the controls:
        self.bits.observe(lambda _: self.input_changed(reveal_all=True), names="value")
        self.keys.observe(lambda _: self.input_changed(), names="value")
        self.lookup_key.observe(lambda _: self.input_changed(), names="value")
        self.levels.observe(lambda _: self.show_path(), names="value")
        # the controls above everything they change, then the path and the sizes:
        self.widget = widgets.VBox(
            [
                widgets.HTML(BOX_STYLE),
                self.bits,
                widgets.HBox([self.keys, self.lookup_key]),
                self.error,
                widgets.HTML(LEGEND),
                self.levels,
                self.view,
                self.summary,
            ]
        )
        self.input_changed(reveal_all=True)

    def input_changed(self, reveal_all: bool = False) -> None:
        """Reads the controls, rebuilds the trie and shows the lookup; invalid input shows an error line instead,
        and the views keep what they showed for the last valid input.

        @param reveal_all: whether to show all levels of the path; otherwise the number of levels shown stays,
        limited to the levels of the trie. A shape other than the one the views show always reveals all levels, also
        if it was chosen while another input was invalid.
        """
        if self.refreshing:
            return

        # read the stored keys and the lookup key; on invalid input say what is wrong and change nothing else:
        try:
            stored: tuple[int, ...] = parse_keys(self.keys.value)
            if not self.lookup_key.value.strip():
                raise ValueError("enter a key to look up")
            key: int = parse_key(self.lookup_key.value)
        except ValueError as error:
            self.error.value = f"<b>{html.escape(str(error))}</b> — the view shows the last valid input"
            return
        self.error.value = ""

        # build the trie of the shape the buttons show, and look the key up in it; a new shape shows its whole way:
        shape: TrieShape = TrieShape(cast(int, self.bits.value))
        reveal_all = reveal_all or shape != self.shape
        self.shape = shape
        self.trie = build_trie(self.shape, stored)
        self.occupancy = occupancy_by_level(self.trie, self.shape)
        self.key = key
        self.lookup = lookup_path(self.trie, self.shape, key)

        # the slider covers the levels of this shape; its own observer must not draw before it is set:
        self.refreshing = True
        shown: int = self.shape.levels if reveal_all else self.levels.value
        self.levels.max = self.shape.levels
        self.levels.value = min(shown, self.shape.levels)
        self.refreshing = False

        self.summary.value = f'<div class="rt-box">{statistics_html(self.shape, statistics(self.trie, self.shape))}</div>'
        self.show_path()

    def show_path(self) -> None:
        """Shows the way of the key as far as the slider reveals it."""
        if self.refreshing:
            return
        self.view.value = (
            '<div class="rt-box">'
            + path_html(
                self.shape, self.key, self.occupancy, self.lookup, self.levels.value
            )
            + "</div>"
        )
