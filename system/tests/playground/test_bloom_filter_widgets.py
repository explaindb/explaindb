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
"""Tests for the widgets of the Bloom filter playground, driven without a kernel via values and clicks."""

from __future__ import annotations

import base64
import math
import re
import sys
import unittest
import warnings
from collections.abc import Sequence
from dataclasses import dataclass
from typing import cast

from matplotlib.figure import Figure
from matplotlib.lines import Line2D

from system.indexes.bloom_filters import BloomFilter
from system.playground.bloom_filter_playground import (
    DEFINITELY_NOT,
    FALSE_POSITIVE,
    LECTURE_BITS,
    LECTURE_HASH_FUNCTIONS,
    MAX_STEP_HASH_FUNCTIONS,
    TRUE_POSITIVE,
    Measurement,
    SlideHashIterator,
    curve_keys,
    false_positive_rate,
    measure,
    optimal_k,
    optimal_k_curve,
    rate_curve,
)
from system.playground.bloom_filter_widgets import (
    CELL,
    ERROR_COLOUR,
    FUNCTION_COLOURS,
    FUNCTION_STROKES,
    LABEL_CHARACTER,
    LECTURE,
    MIN_SLOT,
    OWN_KEYS,
    BloomFilterPlayground,
    FalsePositivePlayground,
    grouped,
    optimal_figure,
    png,
    rate_figure,
)
from system.tests.playground.test_raid_widgets import press


def disabled(playground: BloomFilterPlayground) -> tuple[bool, bool, bool, bool]:
    """Returns which of the buttons start, back, forward and end are disabled."""
    return (
        playground.start_button.disabled,
        playground.back_button.disabled,
        playground.forward_button.disabled,
        playground.end_button.disabled,
    )


def inputs_disabled(playground: BloomFilterPlayground) -> tuple[bool, bool, bool, bool]:
    """Returns which of the inputs M, k, insert and look up are disabled."""
    return (
        playground.bits.disabled,
        playground.hash_functions.disabled,
        playground.inserts.disabled,
        playground.lookups.disabled,
    )


@dataclass(frozen=True)
class DrawnBit:
    """A bit of the drawing: its number, its value, the width of its frame and the top left corner of its cell."""

    position: int
    value: int
    frame_width: int
    x: float
    y: float


def drawn_bits(view: str) -> list[DrawnBit]:
    """Returns the bits of the view's drawing, in their order."""
    return [
        DrawnBit(int(position), int(value), int(frame_width), float(x), float(y))
        for x, y, frame_width, value, position in re.findall(
            r'<rect x="([\d.]+)" y="([\d.]+)" width="[\d.]+" height="[\d.]+" fill="none" stroke="[^"]*" '
            r'stroke-width="(\d+)"/><text [^>]*>([01])</text><text [^>]*>(\d+)</text>',
            view,
        )
    ]


def ones(view: str) -> set[int]:
    """Returns the numbers of the bits the view shows as 1."""
    return {bit.position for bit in drawn_bits(view) if bit.value == 1}


def marked(view: str) -> list[int]:
    """Returns the numbers of the bits the view frames as read or set in the step shown."""
    return [bit.position for bit in drawn_bits(view) if bit.frame_width == 3]


def key_label(view: str) -> str | None:
    """Returns the text the drawing shows on top, e.g. ``insert(12781)``, or None if it shows none."""
    found: re.Match[str] | None = re.search(r'font-weight="bold">([^<]*)</text>', view)
    return found.group(1) if found else None


def boxes(view: str) -> list[str]:
    """Returns the texts of the hash values' boxes, h1 first, e.g. ``h1 = 0``, or ``h3 = –`` for a value not
    computed."""
    return re.findall(r">(h\d+ = [^<]*)</text>", view)


def arrow_targets(view: str) -> list[int]:
    """Returns the bits the arrows of the drawing point to, h1's first: for each arrow, the bit whose cell has its
    top centre closest to the arrow's tip."""
    drawn: list[DrawnBit] = drawn_bits(view)
    return [
        min(
            (math.dist((bit.x + CELL / 2, bit.y), (float(x), float(y))), bit.position)
            for bit in drawn
        )[1]
        for x, y in re.findall(
            r'<line [^>]*x2="([\d.]+)" y2="([\d.]+)"[^>]*marker-end="[^"]*"/>', view
        )
    ]


@dataclass(frozen=True)
class PaintedBit:
    """A bit of the drawing as its colours show it: the text shown when hovering over it, and the tints of its
    slices, one per hash function that set it, in their order."""

    title: str
    fills: tuple[str, ...]


def painted_bits(view: str) -> dict[int, PaintedBit]:
    """Returns the bits of the view's drawing by their number, each with its title and the tints of its slices."""
    return {
        int(position): PaintedBit(
            title,
            tuple(
                re.findall(
                    r'<rect x="[\d.]+" y="[\d.]+" width="[\d.]+" height="[\d.]+" fill="([^"]+)"/>',
                    body,
                )
            ),
        )
        for title, body, position in re.findall(
            r"<g><title>([^<]*)</title>(.*?)<text [^>]*>(\d+)</text></g>", view
        )
    }


def arrow_colours(view: str) -> list[tuple[str, str]]:
    """Returns the colour of each arrow's line and the arrowhead it ends in, h1's arrow first."""
    return re.findall(
        r'<line [^>]*stroke="([^"]*)"[^>]*marker-end="url\(#([^)]*)\)"/>', view
    )


def box_extents(view: str) -> list[tuple[float, float]]:
    """Returns the left edge and the width of each hash value's box, h1's first."""
    return [
        (float(x), float(width))
        for x, width in re.findall(
            r'<rect x="(-?[\d.]+)" y="[\d.]+" width="(-?[\d.]+)" height="[\d.]+" rx="4"',
            view,
        )
    ]


def drawing_width(view: str) -> float:
    """Returns the width of the view's drawing, that of its viewBox."""
    found: re.Match[str] | None = re.search(r'<svg viewBox="0 0 ([\d.]+) ', view)
    assert found is not None
    return float(found.group(1))


def computations(view: str) -> list[str]:
    """Returns the lines of the view that show how the hash values are computed, without their markup."""
    found: re.Match[str] | None = re.search(
        r'<div style="font-family:monospace[^"]*">(.*?)</div>', view
    )
    if found is None:
        return []
    return [re.sub(r"<[^>]+>", "", line) for line in found.group(1).split("<br>")]


def images(charts: str) -> list[tuple[str, str, bytes]]:
    """Returns the images of the charts: per image its class, its alternative text and its decoded data."""
    return [
        (classes, alt, base64.b64decode(data))
        for classes, alt, data in re.findall(
            r'<img class="([^"]*)" alt="([^"]*)" src="data:image/png;base64,([^"]*)">',
            charts,
        )
    ]


def plotted(figure: Figure) -> dict[str, Line2D]:
    """Returns the lines of a chart by their label, e.g. ``k = 3``."""
    return {str(line.get_label()): line for line in figure.axes[0].get_lines()}


def coordinates(line: Line2D) -> tuple[list[float], list[float]]:
    """Returns the x and the y values of a line of a chart."""
    return (
        [float(x) for x in cast(Sequence[float], line.get_xdata())],
        [float(y) for y in cast(Sequence[float], line.get_ydata())],
    )


class BloomFilterPlaygroundTest(unittest.TestCase):
    """The step view, driven through its values and button clicks."""

    def test_starts_with_the_lecture_example(self) -> None:
        """The playground starts with the lecture's example at the first of its 7 steps: all 42 bits 0, no key, no
        hash values and no arrows drawn yet, and the inputs disabled.

        Would fail if the playground started with another preset or the universal hash functions, drew a key or
        hash values before the first insert, or let the lecture's inputs be changed.
        """
        playground = BloomFilterPlayground()
        view: str = playground.view.value
        # the lecture's example at its start, all 42 bits 0:
        self.assertEqual(LECTURE, playground.preset.value)
        self.assertEqual("step 1 of 7", playground.step_label.value)
        self.assertEqual(
            "<b>An empty Bloom filter: 42 bits, all 0, and 3 hash functions.</b>",
            playground.caption.value,
        )
        self.assertEqual(42, len(drawn_bits(view)))
        self.assertEqual(set(), ones(view))
        # nothing above the bits yet:
        self.assertEqual(
            (None, [], []), (key_label(view), boxes(view), arrow_targets(view))
        )
        self.assertEqual((True, True, False, False), disabled(playground))
        # the inputs are fixed, and the hash values come from the slides:
        self.assertEqual((True, True, True, True), inputs_disabled(playground))
        self.assertIs(SlideHashIterator, playground.hash_iterator_type)

    def test_buttons_step_through_the_trace(self) -> None:
        """Three steps forward show the last insert, 12781, with its key on top, its hash values 0, 10 and 30 in
        boxes and an arrow from each box to its framed bit; back from the end shows the lookup of 2956, whose third
        hash value is not computed, and start goes back to the first step.

        Would fail if forward moved by another number of steps, if the drawing left out the key, a box or an arrow,
        or framed other bits than those of the step, if a lookup drew a value or an arrow it does not compute, or if
        forward and end stayed enabled at the last step.
        """
        playground = BloomFilterPlayground()
        # three steps forward: the insert of 12781, whose bit 30 is 1 already:
        for _ in range(3):
            press(playground.forward_button)
        view: str = playground.view.value
        self.assertEqual("step 4 of 7", playground.step_label.value)
        self.assertEqual(
            "<b>insert(12781): the hash values 0, 10 and 30; their bits are set to 1. Bit 30 was 1 already.</b>",
            playground.caption.value,
        )
        # the key on top, a box per hash value and an arrow from each box to its bit, which is framed:
        self.assertEqual("insert(12781)", key_label(view))
        self.assertEqual(["h1 = 0", "h2 = 10", "h3 = 30"], boxes(view))
        self.assertEqual([0, 10, 30], arrow_targets(view))
        self.assertEqual([0, 10, 30], marked(view))
        # the slides' eight bits are 1, and their made-up hash values come without a computation:
        self.assertEqual({0, 7, 10, 12, 17, 19, 30, 32}, ones(view))
        self.assertEqual([], computations(view))
        # end: the lookup of 7431 finds its three bits 1, a false positive:
        press(playground.end_button)
        self.assertEqual("step 7 of 7", playground.step_label.value)
        self.assertIn(
            "7431 may be in the set, but it was never inserted (false positive).</b>",
            playground.caption.value,
        )
        self.assertIn(">false positive</span>", playground.caption.value)
        self.assertEqual((False, False, True, True), disabled(playground))
        # the counters of the whole trace: 9 hash values for the inserts and 8 for the lookups, each a bit read:
        self.assertIn(
            "hash values computed: <b>17</b> · bits read by lookups: <b>8</b>",
            playground.view.value,
        )
        # back: the lookup of 2956 stops at bit 16, so h3 gets a box without a value and without an arrow:
        press(playground.back_button)
        view = playground.view.value
        self.assertEqual("step 6 of 7", playground.step_label.value)
        self.assertEqual("lookup(2956)", key_label(view))
        self.assertEqual(["h1 = 7", "h2 = 16", "h3 = –"], boxes(view))
        self.assertEqual([7, 16], arrow_targets(view))
        self.assertEqual([7, 16], marked(view))
        self.assertIn(">definitely not</span>", playground.caption.value)
        # start shows the empty filter:
        press(playground.start_button)
        self.assertEqual("step 1 of 7", playground.step_label.value)
        self.assertEqual((True, True, False, False), disabled(playground))

    def test_colours_and_titles_of_the_bits(self) -> None:
        """At the insert of 12781 bit 30, set by h1 of 983764 and found set by h3 of 12781, shows the title
        "h1(983764), h3(12781)" and two slices, in the tints of h1 and h3; bit 0, set by h1 of 12781 only, one slice
        in the tint of h1; and the arrows of h1, h2 and h3 are drawn in their functions' colours.

        Would fail if a bit set twice showed only one of its setters, in its title or in its slices, if a slice took
        the colour of its place in the bit instead of that of its hash function, or if an arrow took another
        function's colour.
        """
        playground = BloomFilterPlayground()
        # three steps forward: the insert of 12781:
        for _ in range(3):
            press(playground.forward_button)
        bits: dict[int, PaintedBit] = painted_bits(playground.view.value)
        # bit 30 in the tints of h1 and h3, bit 0 in that of h1:
        self.assertEqual(
            PaintedBit(
                "h1(983764), h3(12781)", (FUNCTION_COLOURS[0], FUNCTION_COLOURS[2])
            ),
            bits[30],
        )
        self.assertEqual(PaintedBit("h1(12781)", (FUNCTION_COLOURS[0],)), bits[0])
        # the arrows of h1, h2 and h3, each line and arrowhead in its function's colour:
        self.assertEqual(
            [(FUNCTION_STROKES[i], f"bf-arrow-{i}") for i in range(3)],
            arrow_colours(playground.view.value),
        )

    def test_verdicts_in_their_colours(self) -> None:
        """The caption of each lookup of the lecture's example ends with its verdict on the verdict's own background:
        983764 a true positive, 2956 definitely not and 7431 a false positive.

        Would fail if a verdict took the background of another verdict, e.g. a false positive the green of
        "definitely not", or if the verdict were left out of the caption.
        """
        playground = BloomFilterPlayground()
        # the three inserts, then one lookup per step:
        for _ in range(3):
            press(playground.forward_button)
        # each verdict with its own tint: blue for a true positive, green for definitely not, red for a false positive:
        for verdict, colour in (
            (TRUE_POSITIVE, "rgba(33,150,243,0.25)"),
            (DEFINITELY_NOT, "rgba(76,175,80,0.3)"),
            (FALSE_POSITIVE, "rgba(244,67,54,0.35)"),
        ):
            with self.subTest(verdict=verdict):
                press(playground.forward_button)
                expected: str = (
                    f'</b> <span style="background:{colour}; padding:0 6px">{verdict}</span>'
                )
                self.assertEqual(expected, playground.caption.value[-len(expected) :])

    def test_one_bit_and_one_hash_function_in_the_singular(self) -> None:
        """Own keys with M = 1 and k = 1 start with the caption "An empty Bloom filter: 1 bit, all 0, and 1 hash
        function." and a drawing that screen readers announce as "Bloom filter of 1 bit".

        Would fail if the caption or the drawing's label counted one bit or one hash function in the plural.
        """
        playground = BloomFilterPlayground()
        # own keys with one bit and one hash function:
        playground.preset.value = OWN_KEYS
        playground.bits.value = 1
        playground.hash_functions.value = 1
        # the caption of the start and the drawing's label in the singular:
        self.assertEqual(
            "<b>An empty Bloom filter: 1 bit, all 0, and 1 hash function.</b>",
            playground.caption.value,
        )
        self.assertIn('aria-label="Bloom filter of 1 bit"', playground.view.value)

    def test_error_of_a_key_with_markup(self) -> None:
        """A key typed as ``<b>x`` shows its error with the markup escaped, ``&lt;b&gt;x is not a key``, on the red
        tint of an error.

        Would fail if the typed text reached the page as markup, which would show the rest of the message in bold, or
        run a script typed as a key.
        """
        playground = BloomFilterPlayground()
        # own keys, a key typed with markup:
        playground.preset.value = OWN_KEYS
        playground.inserts.value = "<b>x"
        # the message with the markup escaped, and no tag of it left:
        self.assertEqual(
            f'<div style="background:{ERROR_COLOUR}; padding:2px 6px">&lt;b&gt;x is not a key: keys are whole '
            "numbers from 0.</div>",
            playground.error.value,
        )
        self.assertNotIn("<b>x", playground.error.value)

    def test_drawing_at_the_bounds_of_the_inputs(self) -> None:
        """With k = 8 hash functions, the most the view offers, the drawing is at least 8 · 84 pixels wide for M = 1
        and for M = 10, so that each of the 8 boxes of the insert of 424342 lies inside it, is at least 60 pixels
        wide and has its centre at least 84 pixels from the next one; with M = 1, k = 1 and the largest key, the
        drawing is at least 10 pixels wide per character of the key's line.

        Would fail if the drawing were only as wide as its rows of bits, so that the boxes of many hash functions over
        few bits got a negative width and overlapped, or if the key's line were cut off.
        """
        # own keys, whose M and k can be chosen:
        playground = BloomFilterPlayground()
        playground.preset.value = OWN_KEYS
        for bits in (1, 10):
            with self.subTest(bits=bits):
                # the insert of 424342 into M bits with k = 8:
                playground.bits.value = bits
                playground.hash_functions.value = MAX_STEP_HASH_FUNCTIONS
                playground.inserts.value = "424342"
                playground.lookups.value = ""
                press(playground.forward_button)
                # the drawing has room for 8 boxes of 84 pixels:
                view: str = playground.view.value
                width: float = drawing_width(view)
                self.assertGreaterEqual(width, MAX_STEP_HASH_FUNCTIONS * MIN_SLOT)
                # 8 boxes, each inside the drawing and at least 60 pixels wide:
                extents: list[tuple[float, float]] = box_extents(view)
                self.assertEqual(MAX_STEP_HASH_FUNCTIONS, len(extents))
                for left, box_width in extents:
                    self.assertGreaterEqual(box_width, 60)
                    self.assertGreaterEqual(left, 0)
                    self.assertLessEqual(left + box_width, width)
                # the centres of two neighbouring boxes are at least 84 pixels apart:
                centres: list[float] = [left + w / 2 for left, w in extents]
                for left_centre, right_centre in zip(centres, centres[1:]):
                    self.assertGreaterEqual(right_centre - left_centre, MIN_SLOT)
        # the largest key into one bit with one hash function: its line is wider than the bit and the box:
        playground.bits.value = 1
        playground.hash_functions.value = 1
        playground.inserts.value = "2147483646"
        press(playground.forward_button)
        label: str = "insert(2147483646)"
        self.assertEqual(label, key_label(playground.view.value))
        self.assertGreaterEqual(
            drawing_width(playground.view.value), len(label) * LABEL_CHARACTER
        )

    def test_own_keys_use_universal_hash_functions(self) -> None:
        """With own keys the inputs are enabled, the hash values come from the universal hash functions, and the view
        shows one computation per hash value computed: three for the insert of 424342, h1(424342) = 37 first for
        M = 42, and one for the lookup of 1, whose first bit is 0.

        Would fail if own keys kept the slides' hash values or the lecture's inputs fixed, if a computation used other
        coefficients than those of its hash function, or if a lookup showed computations of values it does not
        compute.
        """
        playground = BloomFilterPlayground()
        # own keys enable the inputs and use the universal hash functions:
        playground.preset.value = OWN_KEYS
        self.assertEqual((False, False, False, False), inputs_disabled(playground))
        self.assertIs(BloomFilter.UniversalHashIterator, playground.hash_iterator_type)
        # one key inserted and one looked up: the start and two steps:
        playground.inserts.value = "424342"
        playground.lookups.value = "1"
        self.assertEqual("step 1 of 3", playground.step_label.value)
        # the insert computes h1, h2 and h3 of 424342, each with its own coefficients:
        press(playground.forward_button)
        self.assertEqual(
            [
                "h1(424342) = ((1813382117 · 424342 + 1627694685) mod 2147483647) mod 42 = 891659071 mod 42 = 37",
                "h2(424342) = ((288545017 · 424342 + 1819850091) mod 2147483647) mod 42 = 514352906 mod 42 = 32",
                "h3(424342) = ((2053067964 · 424342 + 2035444028) mod 2147483647) mod 42 = 950606874 mod 42 = 0",
            ],
            computations(playground.view.value),
        )
        self.assertEqual({0, 32, 37}, ones(playground.view.value))
        # the caption names the hash values only, without their computation:
        self.assertEqual(
            "<b>insert(424342): the hash values 37, 32 and 0; their bits are set to 1.</b>",
            playground.caption.value,
        )
        # the lookup of 1 finds its bit h1(1) = 1 to be 0 and computes no further hash value:
        press(playground.forward_button)
        self.assertEqual(
            [
                "h1(1) = ((1813382117 · 1 + 1627694685) mod 2147483647) mod 42 = 1293593155 mod 42 = 1"
            ],
            computations(playground.view.value),
        )

    def test_invalid_keys_keep_the_trace_and_its_inputs(self) -> None:
        """After an invalid key text the last valid trace stays: another M and k only show the error, and stepping
        still draws the trace's 42 bits and 3 hash values, computed mod 42.

        Would fail if a step were drawn or computed with the M or k of the inputs instead of those of the trace
        shown.
        """
        playground = BloomFilterPlayground()
        # own keys: 424342 inserted with M = 42 and k = 3, nothing looked up:
        playground.preset.value = OWN_KEYS
        playground.inserts.value = "424342"
        playground.lookups.value = ""
        self.assertEqual("step 1 of 2", playground.step_label.value)
        # an invalid key, then another M and k: the error stays, and the trace is not redone:
        playground.inserts.value = "424342, x"
        playground.bits.value = 100
        playground.hash_functions.value = 5
        self.assertIn("x is not a key", playground.error.value)
        self.assertEqual("step 1 of 2", playground.step_label.value)
        # the insert of 424342 is drawn and computed with the trace's M = 42 and k = 3:
        press(playground.forward_button)
        view: str = playground.view.value
        self.assertIn('aria-label="Bloom filter of 42 bits"', view)
        self.assertEqual(["h1 = 37", "h2 = 32", "h3 = 0"], boxes(view))
        self.assertEqual({0, 32, 37}, ones(view))
        self.assertEqual(
            [" mod 42 = 37", " mod 42 = 32", " mod 42 = 0"],
            [line[line.rindex(" mod ") :] for line in computations(view)],
        )

    def test_lecture_preset_restores_the_example(self) -> None:
        """Going back to the lecture's example after own keys restores its M, k and keys, disables the inputs and
        shows its 7 steps again.

        Would fail if the preset kept the own keys or left the inputs enabled.
        """
        playground = BloomFilterPlayground()
        # own keys with another M, k and keys:
        playground.preset.value = OWN_KEYS
        playground.bits.value = 100
        playground.hash_functions.value = 2
        playground.inserts.value = "1, 2"
        playground.lookups.value = "3"
        # the lecture's example again:
        playground.preset.value = LECTURE
        self.assertEqual(
            (LECTURE_BITS, LECTURE_HASH_FUNCTIONS),
            (playground.bits.value, playground.hash_functions.value),
        )
        self.assertEqual(
            ("424342, 983764, 12781", "983764, 2956, 7431"),
            (playground.inserts.value, playground.lookups.value),
        )
        self.assertEqual((True, True, True, True), inputs_disabled(playground))
        self.assertEqual("step 1 of 7", playground.step_label.value)
        self.assertIs(SlideHashIterator, playground.hash_iterator_type)

    def test_bits_in_rows_of_50(self) -> None:
        """Own keys with M = 120 draw the bits in rows of 50: 0 to 49, 50 to 99 and 100 to 119, each row from the
        left; the key 25227, inserted with k = 2, has the hash values 10 and 60, and the arrow to bit 60 ends in the
        second row, below the end of the arrow to bit 10.

        Would fail if the bits were drawn in one row or in rows of another length, or if an arrow ended at the column
        of its bit but in the first row.
        """
        playground = BloomFilterPlayground()
        # own keys: 25227 inserted into 120 bits with two hash functions, nothing looked up:
        playground.preset.value = OWN_KEYS
        playground.bits.value = 120
        playground.hash_functions.value = 2
        playground.inserts.value = "25227"
        playground.lookups.value = ""
        press(playground.forward_button)
        view: str = playground.view.value
        # three rows of 50, 50 and 20 bits, each starting at the left:
        bits: list[DrawnBit] = drawn_bits(view)
        tops: list[float] = sorted({bit.y for bit in bits})
        self.assertEqual(
            [0] * 50 + [1] * 50 + [2] * 20, [tops.index(bit.y) for bit in bits]
        )
        self.assertEqual(bits[0].x, bits[50].x)
        self.assertEqual(bits[0].x, bits[100].x)
        # the arrows to bits 10 and 60, the second ending lower, in the second row:
        self.assertEqual(["h1 = 10", "h2 = 60"], boxes(view))
        self.assertEqual([10, 60], arrow_targets(view))
        tips: list[float] = [
            float(y)
            for y in re.findall(r'<line [^>]*y2="([\d.]+)"[^>]*marker-end=', view)
        ]
        self.assertLess(tips[0], tips[1])


class FalsePositivePlaygroundTest(unittest.TestCase):
    """The view of the false-positive rate, driven through its values and button clicks."""

    def test_charts_in_two_variants(self) -> None:
        """Each of the two charts is shown as two PNG images, one for light pages (class bf-light) and one for dark
        pages (class bf-dark).

        Would fail if a chart came in one variant only, if the variants had other classes than the style's, or if an
        image held no PNG.
        """
        playground = FalsePositivePlayground()
        shown: list[tuple[str, str, bytes]] = images(playground.charts.value)
        # the rate chart and the chart of the optimal k, each light and dark:
        self.assertEqual(
            [
                ("bf-light", "false-positive rate over n"),
                ("bf-dark", "false-positive rate over n"),
                ("bf-light", "optimal k over n"),
                ("bf-dark", "optimal k over n"),
            ],
            [(classes, alt) for classes, alt, _ in shown],
        )
        # every image is a PNG, and the two variants of a chart differ:
        for _, _, data in shown:
            self.assertEqual(b"\x89PNG", data[:4])
        self.assertNotEqual(shown[0][2], shown[1][2])
        self.assertNotEqual(shown[2][2], shown[3][2])

    def test_measure(self) -> None:
        """A click on measure with M = 2000, n = 200 and k = 7 shows the measured false positives of 10 000 lookups
        and redraws the rate chart with the measured point, while the chart of the optimal k stays the same.

        Would fail if the measurement used other inputs than those shown, if the measured line were missing, or if
        the measure button stayed disabled after the measurement.
        """
        playground = FalsePositivePlayground()
        # M = 2000 and n = 200 with the start's k = 7, nothing measured yet:
        playground.bits.value = 2000
        playground.keys.value = 200
        self.assertEqual("", playground.measured.value)
        before: list[tuple[str, str, bytes]] = images(playground.charts.value)
        # the measurement of the inputs shown, with the default seed 1:
        press(playground.measure_button)
        expected: Measurement | None = measure(2000, 200, 7, 1)
        assert expected is not None
        # numbers of more than three digits are written in groups, with a narrow space between them:
        self.assertIn(
            f"measured: <b>{expected.false_positives} of 10\u202f000</b> lookups of keys never inserted",
            playground.measured.value,
        )
        self.assertIn(
            f"{grouped(expected.set_bits)} of 2\u202f000 bits are 1",
            playground.measured.value,
        )
        self.assertFalse(playground.measure_button.disabled)
        # the rate chart now shows the measured point, the chart of the optimal k is unchanged:
        after: list[tuple[str, str, bytes]] = images(playground.charts.value)
        self.assertNotEqual(before[0][2], after[0][2])
        self.assertNotEqual(before[1][2], after[1][2])
        self.assertEqual(before[2:], after[2:])

    def test_optimal_k_button(self) -> None:
        """A click on "optimal k" sets k to the best whole number, 7 for M = 100 000 and n = 10 000, whose optimal k
        is 6.93, and the rate shown follows: 0.0951626 for k = 1 before the click, 0.00819372 for k = 7 after it.

        Would fail if the button rounded 6.93 down, or if the rate shown did not follow the new k.
        """
        # M = 100 000 and n = 10 000 of the start, with k = 1:
        playground = FalsePositivePlayground()
        self.assertEqual(
            (100_000, 10_000), (playground.bits.value, playground.keys.value)
        )
        playground.hash_functions.value = 1
        self.assertIn("the false-positive rate for k = 1", playground.numbers.value)
        self.assertIn("<b>0.0951626</b>", playground.numbers.value)
        # the button sets k to 7, and the numbers follow:
        press(playground.optimal_button)
        self.assertEqual(7, playground.hash_functions.value)
        self.assertIn("the false-positive rate for k = 7", playground.numbers.value)
        self.assertIn("<b>0.00819372</b>", playground.numbers.value)
        self.assertIn("<b>6.93</b>", playground.numbers.value)
        self.assertIn("the best whole k is 7", playground.numbers.value)

    def test_best_whole_k_up_to_100(self) -> None:
        """For M = 1 000 000 and n = 1 the optimal k is about 693 147; the numbers say "the best whole k up to 100 is
        100", and the "optimal k" button sets k to 100.

        Would fail if the text claimed 100 to be the best whole k without its bound, or if the button left k at the
        start value 7 when the optimal k lies above the largest k offered.
        """
        playground = FalsePositivePlayground()
        playground.bits.value = 1_000_000
        playground.keys.value = 1
        self.assertIn(f"<b>{grouped(693_147)}</b>", playground.numbers.value)
        # a single candidate, the largest k offered:
        self.assertEqual(1, playground.numbers.value.count("p ≈</td>"))
        self.assertIn("k = 100:", playground.numbers.value)
        self.assertIn("the largest k offered", playground.numbers.value)
        self.assertIn("the best whole k up to 100 is 100", playground.numbers.value)
        # the button sets the largest k offered:
        press(playground.optimal_button)
        self.assertEqual(100, playground.hash_functions.value)

    def test_rate_too_small_for_a_float(self) -> None:
        """For M = 1 000 000, n = 1 and k = 100 the rate, about 10^-400, is too small for a floating-point number:
        the numbers write it as a power of ten, and the rate chart keeps its axis from 10^-6 and leaves out the
        point of the n chosen.

        Would fail if the view wrote p = 0, or set a lower limit of 0 on the logarithmic axis.
        """
        playground = FalsePositivePlayground()
        playground.bits.value = 1_000_000
        playground.keys.value = 1
        playground.hash_functions.value = 100
        # the rate as a power of ten, for the k chosen and for the best whole k:
        self.assertIn("<td><b>10<sup>−400</sup></b></td>", playground.numbers.value)
        self.assertIn("<sup>100</sup> ≈ 10<sup>−400</sup>", playground.numbers.value)
        # the chart: its axis as on the slide, no point of the n chosen among the plotted lines:
        figure: Figure = rate_figure(1_000_000, 1, 100, None, "light")
        self.assertEqual(1e-6, figure.axes[0].get_ylim()[0])
        self.assertNotIn("n chosen (formula)", plotted(figure))

    def test_rate_below_the_smallest_normal_float(self) -> None:
        """For M = 171 000, n = 1 and k = 100 the rate, about 10^-323, is above 0 but below the smallest normal
        floating-point number, about 2.2 · 10^-308, where it has lost its digits: the numbers write it as a power of
        ten, and the rate chart leaves out the point of the n chosen and is drawn without a warning.

        Would fail if only a rate of 0 counted as too small, so that the view wrote digits the rate does not have, or
        drew its point with an axis limit of half the rate, which is 0 and which matplotlib ignores with a warning.
        """
        # the rate lies above 0 and below the smallest normal floating-point number:
        rate: float = false_positive_rate(171_000, 1, 100)
        self.assertGreater(rate, 0.0)
        self.assertLess(rate, sys.float_info.min)
        # the view of these inputs and the rate chart, drawn while warnings are recorded, all but the deprecation
        # warnings that pyparsing gives on matplotlib's use of it:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            warnings.simplefilter("ignore", DeprecationWarning)
            playground = FalsePositivePlayground()
            playground.bits.value = 171_000
            playground.keys.value = 1
            playground.hash_functions.value = 100
            figure: Figure = rate_figure(171_000, 1, 100, None, "light")
            png(figure)
        self.assertEqual([], [str(warning.message) for warning in caught])
        # the rate as a power of ten, for the k chosen and for the best whole k, 100 as well:
        self.assertIn("<td><b>10<sup>−323</sup></b></td>", playground.numbers.value)
        self.assertIn("<sup>100</sup> ≈ 10<sup>−323</sup>", playground.numbers.value)
        # no point of the n chosen:
        self.assertNotIn("n chosen (formula)", plotted(figure))

    def test_derivation_of_the_start_values(self) -> None:
        """For the start values M = 100 000, n = 10 000 and k = 7 the numbers put the values into the formulas, step
        by step: k_opt = (100 000 / 10 000) · ln 2 ≈ 10 · 0.6931 ≈ 6.93; p = (1 − e^(−7 · 10 000 / 100 000))^7
        = (1 − e^(−0.7))^7 ≈ (1 − 0.4966)^7 ≈ 0.5034^7 ≈ 0.00819372; k = 6 gives 0.4512^6 ≈ 0.00843621, so the best
        whole k is 7.

        Would fail if a step lost its values, the sections or steps came in another order, the exponent 0.7 were
        not marked as exact, or the best whole k were chosen by another rate.
        """
        numbers: str = FalsePositivePlayground().numbers.value
        # the three sections and their steps, in this order: the optimal k (M over n as a fraction, times ln 2), the
        # rate for k = 7 (the values put in, the share of 0s, the share of 1s, the rate), and the best whole k:
        steps: list[str] = [
            "the optimal number of hash functions",
            f"<span>{grouped(100_000)}</span><span>{grouped(10_000)}</span>",
            "10 · 0.6931",
            "<b>6.93</b>",
            "the false-positive rate for k = 7",
            f"(1 − e<sup>−7 · {grouped(10_000)} / {grouped(100_000)}</sup>)<sup>7</sup>",
            "(1 − e<sup>−0.7</sup>)<sup>7</sup>",
            "(1 − 0.4966)<sup>7</sup>",
            "0.5034<sup>7</sup>",
            "<b>0.00819372</b>",
            "the best whole k",
            "0.4512<sup>6</sup> ≈ 0.00843621",
            "0.5034<sup>7</sup> ≈ 0.00819372",
            "the lower p wins: the best whole k is 7",
        ]
        positions: list[int] = [numbers.index(step) for step in steps]
        self.assertEqual(sorted(positions), positions)
        # 7 · 10 000 / 100 000 is exactly 0.7, so that step is an equation:
        self.assertIn("<td>=</td><td>(1 − e<sup>−0.7</sup>)<sup>7</sup>", numbers)

    def test_new_seed_clears_the_measurement(self) -> None:
        """A new seed after a measurement removes the measured numbers and shows the charts without the measured
        point again.

        Would fail if a measurement of the old seed stayed on screen as if it belonged to the new one.
        """
        playground = FalsePositivePlayground()
        playground.bits.value = 2000
        playground.keys.value = 200
        before: list[tuple[str, str, bytes]] = images(playground.charts.value)
        # a measurement, then another seed:
        press(playground.measure_button)
        self.assertNotEqual("", playground.measured.value)
        playground.seed.value = 2
        # the measurement is gone, and the charts are those before it:
        self.assertEqual("", playground.measured.value)
        self.assertIsNone(playground.measurement)
        self.assertEqual(before, images(playground.charts.value))

    def test_no_false_positive_measured(self) -> None:
        """A measurement without a false positive, M = 100 000, n = 10 and k = 7, shows "0 of 10 000" and the rate
        as "below 1 in 10 000", written with a narrow no-break space (U+202F) between the digit groups, and draws no
        measured point.

        Would fail if a rate of 0 were shown as 0.00000, or if it were drawn on the logarithmic rate axis.
        """
        # n = 10 with the start's M = 100 000 and k = 7, measured:
        playground = FalsePositivePlayground()
        playground.keys.value = 10
        before: list[tuple[str, str, bytes]] = images(playground.charts.value)
        press(playground.measure_button)
        # no false positive, and the rate shown as a bound:
        self.assertIn("measured: <b>0 of 10\u202f000</b>", playground.measured.value)
        self.assertIn("(below 1 in 10\u202f000)", playground.measured.value)
        # the charts stay as before, and the rate chart of a measured 0 has no measured line:
        self.assertEqual(before, images(playground.charts.value))
        self.assertNotIn("measured", plotted(rate_figure(100_000, 10, 7, 0.0, "light")))

    def test_measurement_above_the_limit(self) -> None:
        """A measurement of more than 2 000 000 hash values, k = 100 with n = 10 001, does not run: the view says so
        and keeps the measure button enabled.

        Would fail if the view tried to show the missing measurement, or if the button stayed disabled.
        """
        # k = 100 and n = 10 001, one key above the limit, measured:
        playground = FalsePositivePlayground()
        playground.hash_functions.value = 100
        playground.keys.value = 10_001
        press(playground.measure_button)
        # the view says why there is no measurement, and the button stays usable:
        self.assertEqual(
            "This measurement would compute too many hash values to run here; the formula still holds.",
            playground.measured.value,
        )
        self.assertIsNone(playground.measurement)
        self.assertFalse(playground.measure_button.disabled)


class ChartsTest(unittest.TestCase):
    """The data of the two charts, read from their figures."""

    def test_rate_axis_reaches_below_the_chosen_rate(self) -> None:
        """The rate axis starts at 10^-6, as on the slide, for M = 100 000, n = 10 000 and k = 7 (p = 0.0082), and at
        half the chosen rate when that lies below 10^-6: M = 100 000, n = 1000 and k = 7 give p = 6.5 · 10^-9.

        Would fail if the axis always started at 10^-6, which would cut off the point of the n chosen.
        """
        # a chosen rate above 10^-6:
        self.assertEqual(
            1e-6,
            rate_figure(100_000, 10_000, 7, None, "light").axes[0].get_ylim()[0],
        )
        # a chosen rate below 10^-6:
        bottom: float = (
            rate_figure(100_000, 1000, 7, None, "light").axes[0].get_ylim()[0]
        )
        self.assertLess(bottom, 1e-6)
        self.assertAlmostEqual(
            false_positive_rate(100_000, 1000, 7) / 2, bottom, delta=1e-12
        )

    def test_curves_of_the_rate_chart(self) -> None:
        """The rate chart for M = 100 000 and n = 1000 draws the slide's curves of k = 1, 2, 3, 4 and 6, the chosen
        k = 3 wider than the others, plus the point of the n chosen; k = 7 adds a dashed curve of its own, and a
        measured rate adds the measured point.

        Would fail if a curve of the slide were missing, if the k chosen were not marked, if a k outside the slide's
        curves were left out, or if a curve held other values than the formula's.
        """
        # k = 3: the slide's five curves and the point of the n chosen:
        lines: dict[str, Line2D] = plotted(rate_figure(100_000, 1000, 3, None, "light"))
        self.assertEqual(
            ["k = 1", "k = 2", "k = 3", "k = 4", "k = 6", "n chosen (formula)"],
            list(lines),
        )
        # the chosen k is wider than the others:
        self.assertEqual(
            [1.6, 1.6, 3.0, 1.6, 1.6],
            [lines[f"k = {k}"].get_linewidth() for k in (1, 2, 3, 4, 6)],
        )
        # each curve holds its k's rate at each n of the curve:
        xs: tuple[float, ...] = curve_keys(100_000, 1000)
        self.assertEqual(
            (list(xs), list(rate_curve(100_000, xs, 4))),
            coordinates(lines["k = 4"]),
        )
        # k = 7 adds a dashed curve, a measured rate its point:
        lines = plotted(rate_figure(100_000, 1000, 7, 0.004, "light"))
        self.assertEqual("--", lines["k = 7"].get_linestyle())
        self.assertEqual(([1000.0], [0.004]), coordinates(lines["measured"]))

    def test_optimal_chart(self) -> None:
        """The chart of the optimal k for M = 100 000 and n = 10 000 draws (M/n) · ln 2 at each n of the curve and the
        point of the n chosen at 6.93.

        Would fail if the curve or the point showed another value than the formula's optimal k.
        """
        lines: list[Line2D] = (
            optimal_figure(100_000, 10_000, "light").axes[0].get_lines()
        )
        # the curve: the optimal k at each n of the curve:
        xs: tuple[float, ...] = curve_keys(100_000, 10_000)
        self.assertEqual(
            (list(xs), list(optimal_k_curve(100_000, xs))), coordinates(lines[0])
        )
        # the point of the n chosen, at 6.93:
        self.assertEqual(
            ([10_000.0], [optimal_k(100_000, 10_000)]), coordinates(lines[1])
        )
        self.assertAlmostEqual(6.93, coordinates(lines[1])[1][0], places=2)
