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
# pylint: disable=invalid-name,missing-class-docstring,missing-function-docstring,too-many-lines
"""Tests for the widgets of the column compression playground, driven without a kernel via values and clicks."""

from __future__ import annotations

import html
import json
import re
import unittest
from pathlib import Path
from typing import Any

import ipywidgets as widgets

from system.playground.column_compression_playground import (
    CITIES,
    CITY_IDS,
    COLLEAGUES_CITY,
    DEFAULT_COUNT,
    DEFAULT_SEED,
    DELTA,
    DICTIONARY,
    LONG_RUNS,
    MAX_MAGNITUDE,
    MAX_STRING_LENGTH,
    MAX_VALUES,
    PRESETS,
    RUN_LENGTH,
    SOME_ID_VALUES,
    SOME_IDS,
    SORTED_CITY_ID,
    STREET_IDS,
    Value,
    format_column,
    preset_values,
)
from system.playground.column_compression_widgets import (
    BOX_STYLE,
    ERROR_COLOUR,
    FALLBACK_NOTE,
    LEGEND,
    NOTE_COLOUR,
    OWN_INPUT,
    SCHEME_LABELS,
    ColumnCompressionPlayground,
    error_html,
    message_html,
)
from system.tests.playground.test_column_compression_playground import (
    MAX_CAPTION_LENGTH,
)
from system.tests.playground.test_raid_widgets import descendants, press
from system.tests.repo.test_external_merge_sort_notebook import relative_links

# a cell of the view: its classes after "cc-cell" (e.g. " cc-empty cc-mark") and its text:
CELL: re.Pattern[str] = re.compile(
    r'<div class="cc-cell((?: [a-z-]+)*)"(?: style="[^"]*")?>([^<]*)</div>'
)
# the 12 values of Colleagues.city, decoded one per step after the start: 13 steps:
CITY_STEPS: int = len(COLLEAGUES_CITY) + 1
# the opening tag of the caption: bold, and keeping several spaces in a row inside a value:
CAPTION_TAG: str = '<b style="white-space:pre-wrap">'


def cell_texts(fragment: str) -> list[str | None]:
    """Returns the texts of the cells of an HTML fragment, in their order, None for an empty cell (class
    ``cc-empty``)."""
    return [
        None if "cc-empty" in classes.split() else html.unescape(text)
        for classes, text in CELL.findall(fragment)
    ]


def shown_column(playground: ColumnCompressionPlayground) -> list[str | None]:
    """Returns the cells of the column the summary shows, which come before its uncompressed size."""
    return cell_texts(playground.summary.value.split("<div>uncompressed:")[0])


def decoded_row(playground: ColumnCompressionPlayground) -> list[str | None]:
    """Returns the cells of the row "Decoded so far", None for a value not decoded yet."""
    return cell_texts(playground.encoding_view.value.split("Decoded so far")[1])


def offered_schemes(playground: ColumnCompressionPlayground) -> list[str]:
    """Returns the schemes of the scheme buttons, in their order."""
    return [scheme for _, scheme in playground.scheme.options]


def disabled(playground: ColumnCompressionPlayground) -> tuple[bool, bool, bool, bool]:
    """Returns which of the buttons start, back, forward and end are disabled."""
    return (
        playground.start_button.disabled,
        playground.back_button.disabled,
        playground.forward_button.disabled,
        playground.end_button.disabled,
    )


def generator_disabled(playground: ColumnCompressionPlayground) -> tuple[bool, bool]:
    """Returns whether n and the seed are disabled."""
    return playground.count.disabled, playground.seed.disabled


def texts(values: tuple[Value, ...]) -> list[str | None]:
    """Returns the values of a column as the cells of the view write them."""
    return [str(value) for value in values]


# a title of the view, e.g. "codes: 12 numbers × 2 bits = 24 bits" or "Decoded so far":
TITLE: re.Pattern[str] = re.compile(r'<div class="cc-title">([^<]*)</div>')
# a line of the view that is no title, maybe with a style, e.g. "total: 288 bits = 36 bytes":
LINE: re.Pattern[str] = re.compile(r'<div(?: style="[^"]*")?>([^<]*)</div>')
# a row of the comparison table: the scheme (in <b> if it is the one shown), the size in bits and in bytes, the ratio
# and the work of a full decode:
COMPARISON_ROW: re.Pattern[str] = re.compile(
    r'<tr><td>(.*?)</td><td class="cc-number">([^<]*)</td><td class="cc-number">([^<]*)</td>'
    r'<td class="cc-number">([^<]*)</td><td>([^<]*)</td></tr>'
)


def titles(fragment: str) -> list[str]:
    """Returns the titles of an HTML fragment, in their order, e.g. ``codes: 12 numbers × 2 bits = 24 bits``."""
    return [html.unescape(title) for title in TITLE.findall(fragment)]


def lines(fragment: str) -> list[str]:
    """Returns the lines of an HTML fragment that are no title, in their order, e.g. ``total: 288 bits = 36
    bytes``."""
    return [html.unescape(line) for line in LINE.findall(fragment)]


def sections(fragment: str) -> list[tuple[str, str]]:
    """Returns every title of an HTML fragment with the HTML below it, up to the next title, in their order."""
    # split() puts each title between the HTML before and the HTML after it:
    pieces: list[str] = TITLE.split(fragment)
    return [
        (html.unescape(title), body) for title, body in zip(pieces[1::2], pieces[2::2])
    ]


def list_cells(playground: ColumnCompressionPlayground, name: str) -> list[str | None]:
    """Returns the cells of the list ``name`` of the encoding view, e.g. ``codes``, whose title is the name, a colon
    and its size."""
    return next(
        cell_texts(body)
        for title, body in sections(playground.encoding_view.value)
        if title.startswith(f"{name}:")
    )


def marks(playground: ColumnCompressionPlayground) -> dict[str, list[int]]:
    """Returns the positions of the cells framed grey (class ``cc-mark``) in the encoding view, by their list: the
    list's name (its title before the colon, e.g. ``codes``), or ``Decoded so far``; a list with no such cell is left
    out."""
    found: dict[str, list[int]] = {}
    for title, body in sections(playground.encoding_view.value):
        positions: list[int] = [
            position
            for position, (classes, _) in enumerate(CELL.findall(body))
            if "cc-mark" in classes.split()
        ]
        if positions:
            found[title.split(":")[0]] = positions
    return found


def comparison_rows(
    playground: ColumnCompressionPlayground,
) -> list[tuple[str, str, str, str, str]]:
    """Returns the rows of the comparison table below its header: the scheme (in ``<b>`` if it is the one shown), the
    size in bits and in bytes, the ratio and the work of a full decode."""
    return COMPARISON_ROW.findall(playground.summary.value)


def go_forward(playground: ColumnCompressionPlayground, steps: int) -> None:
    """Presses forward ``steps`` times."""
    for _ in range(steps):
        press(playground.forward_button)


def row_of(playground: ColumnCompressionPlayground, widget: widgets.Widget) -> int:
    """Returns the position, from the top, of the row of the view that is ``widget`` or holds it."""
    return next(
        index
        for index, child in enumerate(playground.widget.children)
        if widget in descendants(child)
    )


def caption_text(playground: ColumnCompressionPlayground) -> str:
    """Returns the caption as the reader sees it: without its bold tags, and unescaped."""
    return html.unescape(
        playground.caption.value.removeprefix(CAPTION_TAG).removesuffix("</b>")
    )


class DefaultsTest(unittest.TestCase):
    """The playground as the notebook first shows it."""

    def test_defaults(self) -> None:
        """The playground starts with Colleagues.city encoded with a dictionary, at step 1 of 13; it offers no delta
        encoding for this column of strings, n and the seed are disabled, start and back too, and every control is
        part of the view.

        Would fail if the playground started with another preset, text or scheme, if delta encoding were offered for
        strings, if the stepper did not start at the first of the 13 steps, or if a control were built but left out
        of the view.
        """
        playground = ColumnCompressionPlayground()
        # the city column, in the text and as the column shown:
        self.assertEqual(CITIES, playground.preset.value)
        self.assertEqual(", ".join(COLLEAGUES_CITY), playground.text.value)
        self.assertEqual(texts(COLLEAGUES_CITY), shown_column(playground))
        self.assertEqual(
            (False, "", ""),
            (
                playground.sort_first.value,
                playground.error.value,
                playground.note.value,
            ),
        )
        # dictionary encoding, and no delta encoding for strings:
        self.assertEqual(DICTIONARY, playground.scheme.value)
        self.assertEqual([DICTIONARY, RUN_LENGTH], offered_schemes(playground))
        # the first of 13 steps, from which only forward and end lead somewhere; n and the seed are off:
        self.assertEqual(f"step 1 of {CITY_STEPS}", playground.step_label.value)
        self.assertEqual((True, True, False, False), disabled(playground))
        self.assertEqual((True, True), generator_disabled(playground))
        # every control is shown:
        shown: list[widgets.Widget] = descendants(playground.widget)
        for control in (
            playground.preset,
            playground.count,
            playground.seed,
            playground.text,
            playground.sort_first,
            playground.scheme,
            playground.error,
            playground.note,
            playground.summary,
            playground.start_button,
            playground.back_button,
            playground.forward_button,
            playground.end_button,
            playground.step_label,
            playground.caption,
            playground.encoding_view,
        ):
            with self.subTest(control=control.description or type(control).__name__):
                self.assertIn(control, shown)


class PresetTest(unittest.TestCase):
    """Choosing a preset, n and the seed."""

    def test_integer_preset_offers_delta(self) -> None:
        """Choosing someID shows its column of integers in the text and the view and offers delta encoding besides
        dictionary encoding and RLE (run-length encoding).

        Would fail if the scheme buttons kept the options of the string column before, or if the preset's column
        reached neither the text nor the view.
        """
        playground = ColumnCompressionPlayground()
        playground.preset.value = SOME_IDS
        # the column of integers, in the text and in the view:
        self.assertEqual(format_column(SOME_ID_VALUES), playground.text.value)
        self.assertEqual(texts(SOME_ID_VALUES), shown_column(playground))
        # all three schemes, dictionary encoding still chosen:
        self.assertEqual([DICTIONARY, RUN_LENGTH, DELTA], offered_schemes(playground))
        self.assertEqual(DICTIONARY, playground.scheme.value)
        self.assertEqual(
            f"step 1 of {len(SOME_ID_VALUES) + 1}", playground.step_label.value
        )

    def test_sorted_rows_preset_turns_sort_first_off(self) -> None:
        """Choosing cityID, whose rows are sorted on (streetID, cityID) already, turns a ticked "sort first" off and
        shows the column as the preset holds it, not sorted on its own.

        Would fail if "sort first" stayed on, so that the view showed the cityID column sorted on its own, with other
        runs than on the slides.
        """
        playground = ColumnCompressionPlayground()
        # "sort first" sorts the city column:
        playground.sort_first.value = True
        self.assertEqual(
            texts(tuple(sorted(COLLEAGUES_CITY))), shown_column(playground)
        )
        # cityID turns it off and shows the column as it is:
        playground.preset.value = CITY_IDS
        self.assertFalse(playground.sort_first.value)
        self.assertEqual(SORTED_CITY_ID, playground.column)
        self.assertEqual(texts(SORTED_CITY_ID), shown_column(playground))
        self.assertIn("Column: 12 integers</div>", playground.summary.value)

    def test_generated_preset_follows_n(self) -> None:
        """Choosing "long runs" enables n and the seed and shows the column drawn with the default n and seed; a
        change of n draws a column with n values and shows it from the first step.

        Would fail if n and the seed stayed disabled for a generated preset, if the observer of n were missing, or if
        the stepper kept the length of the column before.
        """
        playground = ColumnCompressionPlayground()
        playground.preset.value = LONG_RUNS
        # n and the seed on, the column of the default n and seed:
        self.assertEqual((False, False), generator_disabled(playground))
        drawn: tuple[Value, ...] = preset_values(LONG_RUNS, DEFAULT_COUNT, DEFAULT_SEED)
        self.assertEqual(format_column(drawn), playground.text.value)
        self.assertEqual(texts(drawn), shown_column(playground))
        # leave the first step, so that the return to it can be seen:
        press(playground.forward_button)
        # n = 10 draws ten values, shown from the first of their 11 steps:
        playground.count.value = 10
        ten: tuple[Value, ...] = preset_values(LONG_RUNS, 10, DEFAULT_SEED)
        self.assertEqual(LONG_RUNS, playground.preset.value)
        self.assertEqual(format_column(ten), playground.text.value)
        self.assertEqual(texts(ten), shown_column(playground))
        self.assertEqual("step 1 of 11", playground.step_label.value)

    def test_generated_preset_follows_the_seed(self) -> None:
        """A change of the seed while "long runs" is chosen draws the column anew with that seed, shows it in the text
        and the view, and restarts the stepper at step 1; the preset stays "long runs".

        Would fail if the observer of the seed were missing, so that the column kept the runs of seed 1, or if the
        stepper stayed at the step it showed before.
        """
        playground = ColumnCompressionPlayground()
        playground.preset.value = LONG_RUNS
        # leave the first step, so that the return to it can be seen:
        press(playground.forward_button)
        self.assertEqual(f"step 2 of {DEFAULT_COUNT + 1}", playground.step_label.value)
        # seed 2 draws other runs, shown from the first step:
        playground.seed.value = 2
        drawn: tuple[Value, ...] = preset_values(LONG_RUNS, DEFAULT_COUNT, 2)
        self.assertNotEqual(
            preset_values(LONG_RUNS, DEFAULT_COUNT, DEFAULT_SEED), drawn
        )
        self.assertEqual(LONG_RUNS, playground.preset.value)
        self.assertEqual(format_column(drawn), playground.text.value)
        self.assertEqual(texts(drawn), shown_column(playground))
        self.assertEqual(f"step 1 of {DEFAULT_COUNT + 1}", playground.step_label.value)

    def test_n_and_seed_change_nothing_for_other_presets(self) -> None:
        """A change of n or the seed while a lecture's column or one's own input is shown changes neither the column,
        nor the text, nor the preset, nor the step shown.

        Would fail if the observers of n and the seed drew a generated column whatever preset is chosen, which would
        replace the lecture's column or the reader's own input with random values.
        """
        # the lecture's city column the playground starts with, and three typed integers, each at step 2:
        for text, preset, column, step in (
            (format_column(COLLEAGUES_CITY), CITIES, COLLEAGUES_CITY, "step 2 of 13"),
            ("3, 1, 4", OWN_INPUT, (3, 1, 4), "step 2 of 4"),
        ):
            with self.subTest(preset=preset):
                playground = ColumnCompressionPlayground()
                if preset == OWN_INPUT:
                    playground.text.value = text
                press(playground.forward_button)
                # n and the seed changed, as by a late value from the browser:
                playground.count.value = 10
                playground.seed.value = 7
                self.assertEqual(
                    (text, column, preset, step),
                    (
                        playground.text.value,
                        playground.column,
                        playground.preset.value,
                        playground.step_label.value,
                    ),
                )

    def test_own_input_in_the_dropdown_only_disables_n_and_seed(self) -> None:
        """Choosing "own input" in the dropdown while "long runs" is shown disables n and the seed and keeps the
        column, the text and the step shown.

        Would fail if choosing "own input" drew a column, cleared the text or went back to the first step, or if n
        and the seed stayed enabled, although they no longer change anything.
        """
        playground = ColumnCompressionPlayground()
        playground.preset.value = LONG_RUNS
        press(playground.forward_button)
        drawn: tuple[Value, ...] = preset_values(LONG_RUNS, DEFAULT_COUNT, DEFAULT_SEED)
        # "own input" chosen by hand:
        playground.preset.value = OWN_INPUT
        self.assertEqual((True, True), generator_disabled(playground))
        # the column, the text and the step stay:
        self.assertEqual(drawn, playground.column)
        self.assertEqual(format_column(drawn), playground.text.value)
        self.assertEqual(f"step 2 of {DEFAULT_COUNT + 1}", playground.step_label.value)

    def test_sort_first_stays_on_for_presets_not_sorted_already(self) -> None:
        """A ticked "sort first" stays ticked when a preset whose rows are not sorted already is chosen, and the
        preset's column is shown sorted: someID as its IDs (identifiers) sorted by value. Of all presets, only
        streetID and cityID, whose rows are sorted on (streetID, cityID), turn it off.

        Would fail if every preset turned "sort first" off, so that the reader had to tick it again after each
        choice, or if another preset than the two of sorted rows turned it off.
        """
        playground = ColumnCompressionPlayground()
        # ticked, then someID: still ticked, and the IDs sorted:
        playground.sort_first.value = True
        playground.preset.value = SOME_IDS
        self.assertTrue(playground.sort_first.value)
        self.assertEqual(tuple(sorted(SOME_ID_VALUES)), playground.column)
        # every preset in turn, each chosen with "sort first" ticked:
        turned_off: list[str] = []
        for name in PRESETS:
            playground.sort_first.value = True
            playground.preset.value = name
            values: tuple[Value, ...] = preset_values(name)
            if playground.sort_first.value:
                self.assertEqual(tuple(sorted(values)), playground.column)
            else:
                turned_off.append(name)
                self.assertEqual(values, playground.column)
        # only the two presets of sorted rows turned it off:
        self.assertEqual([STREET_IDS, CITY_IDS], turned_off)


class TextInputTest(unittest.TestCase):
    """Typing a column into the text field."""

    def test_valid_text_shows_own_column(self) -> None:
        """A valid column of integers typed into the text switches the preset to "own input", disables n and the
        seed, and shows the new column with all three schemes.

        Would fail if the text's observer were missing, if the preset still named the lecture's column, or if the
        typed numbers were shown as strings, without delta encoding.
        """
        playground = ColumnCompressionPlayground()
        playground.text.value = "3, 1, 4, 1, 5"
        # "own input", n and the seed off, no error:
        self.assertEqual(OWN_INPUT, playground.preset.value)
        self.assertEqual((True, True), generator_disabled(playground))
        self.assertEqual("", playground.error.value)
        # the new column of integers, from the first of its 6 steps:
        self.assertEqual((3, 1, 4, 1, 5), playground.column)
        self.assertEqual(["3", "1", "4", "1", "5"], shown_column(playground))
        self.assertEqual([DICTIONARY, RUN_LENGTH, DELTA], offered_schemes(playground))
        self.assertEqual("step 1 of 6", playground.step_label.value)

    def test_invalid_text_keeps_last_valid_column(self) -> None:
        """An invalid text shows what is wrong and keeps the last valid column in the view.

        Would fail if the error were not shown, or if the invalid text replaced the column, e.g. with the strings "a"
        and "b".
        """
        playground = ColumnCompressionPlayground()
        playground.text.value = "3, 1, 4, 1, 5"
        # an empty value between two commas:
        playground.text.value = "a,,b"
        self.assertEqual(
            error_html(
                "Value 2 of 3 is empty: write a value between every two commas."
            ),
            playground.error.value,
        )
        # the last valid column stays:
        self.assertEqual(OWN_INPUT, playground.preset.value)
        self.assertEqual((3, 1, 4, 1, 5), playground.column)
        self.assertEqual(["3", "1", "4", "1", "5"], shown_column(playground))

    def test_error_goes_away(self) -> None:
        """The error of an invalid text goes away when a valid text is typed, and when a preset is chosen.

        Would fail if the error stayed below the new column, which would tell the reader that the playground still
        shows an older one.
        """
        playground = ColumnCompressionPlayground()
        # an invalid text, then a valid one:
        playground.text.value = "a,,b"
        self.assertNotEqual("", playground.error.value)
        playground.text.value = "5, 6"
        self.assertEqual(("", (5, 6)), (playground.error.value, playground.column))
        # an invalid text, then a preset:
        playground.text.value = "a,,b"
        self.assertNotEqual("", playground.error.value)
        playground.preset.value = SOME_IDS
        self.assertEqual(
            ("", SOME_ID_VALUES), (playground.error.value, playground.column)
        )


class SchemeTest(unittest.TestCase):
    """Choosing the scheme."""

    def test_string_column_falls_back_from_delta_to_dictionary(self) -> None:
        """With delta encoding chosen for a column of integers, a typed column of strings switches the scheme to
        dictionary encoding and the note says why; choosing another scheme by hand clears the note.

        Would fail if the playground tried to delta-encode strings, if the delta button stayed offered, if the note
        were missing, or if it stayed after the reader chose a scheme.
        """
        playground = ColumnCompressionPlayground()
        playground.preset.value = SOME_IDS
        # delta encoding of someID, without a note:
        playground.scheme.value = DELTA
        self.assertEqual(DELTA, playground.encoding.scheme)
        self.assertIn("Encoded with Delta</div>", playground.encoding_view.value)
        self.assertEqual("", playground.note.value)
        # a column of strings falls back to dictionary encoding, and the note says so:
        playground.text.value = "new york, cuppertino, new york"
        self.assertEqual(DICTIONARY, playground.scheme.value)
        self.assertEqual([DICTIONARY, RUN_LENGTH], offered_schemes(playground))
        self.assertEqual(DICTIONARY, playground.encoding.scheme)
        self.assertIn("Encoded with Dictionary</div>", playground.encoding_view.value)
        self.assertEqual(
            message_html(FALLBACK_NOTE, NOTE_COLOUR), playground.note.value
        )
        # choosing RLE (run-length encoding) by hand clears the note:
        playground.scheme.value = RUN_LENGTH
        self.assertEqual(RUN_LENGTH, playground.encoding.scheme)
        self.assertEqual("", playground.note.value)

    def test_preset_of_strings_falls_back_from_delta_to_dictionary(self) -> None:
        """With delta encoding chosen for someID, choosing the preset Colleagues.city, a column of strings, switches
        the scheme to dictionary encoding, offers no delta encoding, shows the note and the first step.

        Would fail if only a typed column, not a preset, led to the fallback, so that choosing a preset of strings
        tried to delta-encode them, or if the note were missing.
        """
        playground = ColumnCompressionPlayground()
        playground.preset.value = SOME_IDS
        playground.scheme.value = DELTA
        press(playground.forward_button)
        # the preset of strings falls back to dictionary encoding, and the note says so:
        playground.preset.value = CITIES
        self.assertEqual(DICTIONARY, playground.scheme.value)
        self.assertEqual([DICTIONARY, RUN_LENGTH], offered_schemes(playground))
        self.assertEqual(
            "Encoded with Dictionary", titles(playground.encoding_view.value)[0]
        )
        self.assertEqual(
            message_html(FALLBACK_NOTE, NOTE_COLOUR), playground.note.value
        )
        self.assertEqual(f"step 1 of {CITY_STEPS}", playground.step_label.value)

    def test_note_goes_away_with_a_new_column(self) -> None:
        """The note of the fallback from delta encoding goes away when the next column is shown, typed or chosen as
        a preset: dictionary encoding, which the fallback chose, can encode it.

        Would fail if the note stayed below every later column, as if each of them had replaced delta encoding.
        """
        playground = ColumnCompressionPlayground()
        # delta encoding of someID, then a typed column of strings: the note:
        playground.preset.value = SOME_IDS
        playground.scheme.value = DELTA
        playground.text.value = "x, y"
        self.assertNotEqual("", playground.note.value)
        # the next typed column clears it:
        playground.text.value = "x, z"
        self.assertEqual(("", ("x", "z")), (playground.note.value, playground.column))
        # the same fallback again, then a preset clears it:
        playground.preset.value = SOME_IDS
        playground.scheme.value = DELTA
        playground.text.value = "x, y"
        self.assertNotEqual("", playground.note.value)
        playground.preset.value = CITIES
        self.assertEqual(
            ("", COLLEAGUES_CITY), (playground.note.value, playground.column)
        )

    def test_sort_first_keeps_the_scheme(self) -> None:
        """Ticking and unticking "sort first" keeps delta encoding chosen for someID, with no note, and encodes the
        column sorted and then as it is.

        Would fail if a change of "sort first" reset the scheme to the first button, dictionary encoding, or showed
        the note, which is meant for a column that delta encoding cannot encode.
        """
        playground = ColumnCompressionPlayground()
        playground.preset.value = SOME_IDS
        playground.scheme.value = DELTA
        # ticked: the sorted column, still delta-encoded:
        playground.sort_first.value = True
        self.assertEqual(tuple(sorted(SOME_ID_VALUES)), playground.column)
        self.assertEqual(
            (DELTA, DELTA, ""),
            (
                playground.scheme.value,
                playground.encoding.scheme,
                playground.note.value,
            ),
        )
        # unticked: the column as it is, still delta-encoded:
        playground.sort_first.value = False
        self.assertEqual(SOME_ID_VALUES, playground.column)
        self.assertEqual(
            (DELTA, DELTA, ""),
            (
                playground.scheme.value,
                playground.encoding.scheme,
                playground.note.value,
            ),
        )


class StepperTest(unittest.TestCase):
    """The buttons that step through the decoding."""

    def test_buttons_step_through_the_decoding(self) -> None:
        """Forward and back move one step, end and start jump to the last and the first one; the step label, the
        caption and the decoded values follow, and each button is disabled where it leads nowhere. At the end, the
        row "Decoded so far" holds the whole column.

        Would fail if a button moved by another number of steps, if the caption or the decoded row did not follow
        the step, or if back stayed enabled at the start or forward at the end.
        """
        playground = ColumnCompressionPlayground()
        # at the start, nothing is decoded and only forward and end lead somewhere:
        self.assertEqual(
            f"{CAPTION_TAG}Start: decode 12 codes with a dictionary of 3 values</b>",
            playground.caption.value,
        )
        self.assertEqual([None] * 12, decoded_row(playground))
        # forward reads the first code and appends "new york":
        press(playground.forward_button)
        self.assertEqual(f"step 2 of {CITY_STEPS}", playground.step_label.value)
        self.assertEqual(
            f"{CAPTION_TAG}Read code 0, look up entry 0 of the dictionary: &quot;new york&quot;, append it</b>",
            playground.caption.value,
        )
        self.assertEqual(["new york"] + [None] * 11, decoded_row(playground))
        self.assertEqual((False, False, False, False), disabled(playground))
        # forward and back return to the same step:
        press(playground.forward_button)
        self.assertEqual(f"step 3 of {CITY_STEPS}", playground.step_label.value)
        press(playground.back_button)
        self.assertEqual(f"step 2 of {CITY_STEPS}", playground.step_label.value)
        # end shows the whole column, decoded with 12 codes read and 12 lookups:
        press(playground.end_button)
        self.assertEqual(
            f"step {CITY_STEPS} of {CITY_STEPS}", playground.step_label.value
        )
        self.assertEqual(
            f"{CAPTION_TAG}Read code 2, look up entry 2 of the dictionary: &quot;saarbruecken&quot;, append it</b>",
            playground.caption.value,
        )
        self.assertEqual(texts(COLLEAGUES_CITY), decoded_row(playground))
        self.assertIn(
            "<div>12 codes read, 12 lookups</div>", playground.encoding_view.value
        )
        self.assertEqual((False, False, True, True), disabled(playground))
        # start goes back to the first step:
        press(playground.start_button)
        self.assertEqual(f"step 1 of {CITY_STEPS}", playground.step_label.value)
        self.assertEqual([None] * 12, decoded_row(playground))
        self.assertEqual((True, True, False, False), disabled(playground))

    def test_go_outside_the_steps(self) -> None:
        """A position past the last step shows the last step, a position before the first one the first step, with
        the buttons set for that step.

        Would fail if a late click past either end raised an IndexError, or if a negative position showed a step
        counted from the end.
        """
        playground = ColumnCompressionPlayground()
        # past the end: the whole column decoded:
        playground.go(CITY_STEPS + 5)
        self.assertEqual(
            f"step {CITY_STEPS} of {CITY_STEPS}", playground.step_label.value
        )
        self.assertEqual(texts(COLLEAGUES_CITY), decoded_row(playground))
        self.assertEqual((False, False, True, True), disabled(playground))
        # before the start: nothing decoded:
        playground.go(-3)
        self.assertEqual(f"step 1 of {CITY_STEPS}", playground.step_label.value)
        self.assertEqual([None] * 12, decoded_row(playground))
        self.assertEqual((True, True, False, False), disabled(playground))

    def test_column_of_one_value_has_two_steps(self) -> None:
        """A column of one value has two steps under every scheme, the start and the value: forward leads from the
        first straight to the last, which holds the value.

        Would fail if the stepper counted the steps without the start, so that the start and the end were the same
        step and every button was disabled, or if the delta stepper added a step for the empty list of differences.
        """
        playground = ColumnCompressionPlayground()
        playground.text.value = "7"
        for scheme in (DICTIONARY, RUN_LENGTH, DELTA):
            with self.subTest(scheme=scheme):
                playground.scheme.value = scheme
                # the start, from which forward and end lead to the value:
                self.assertEqual("step 1 of 2", playground.step_label.value)
                self.assertEqual((True, True, False, False), disabled(playground))
                # forward reaches the end:
                press(playground.forward_button)
                self.assertEqual("step 2 of 2", playground.step_label.value)
                self.assertEqual(["7"], decoded_row(playground))
                self.assertEqual((False, False, True, True), disabled(playground))

    def test_symbols_of_the_buttons_are_text(self) -> None:
        """The buttons read "⏮ start", "◀ back", "forward ▶" and "end ⏭", in this order: each of ⏮ and ⏭ is followed
        by the variation selector U+FE0E, which asks for the symbol as text.

        Would fail if the start or the end button lost its variation selector, so that its symbol showed as a coloured
        emoji beside the plain ◀ and ▶, if the selector stood before the symbol, where it selects nothing, or if the
        view put the buttons in another order.
        """
        playground = ColumnCompressionPlayground()
        # the row of the view that holds the buttons, read in the order it shows them:
        row: widgets.Widget = playground.widget.children[
            row_of(playground, playground.start_button)
        ]
        assert isinstance(row, widgets.HBox)
        self.assertEqual(
            ["⏮\ufe0e start", "◀ back", "forward ▶", "end ⏭\ufe0e"],
            [
                child.description
                for child in row.children
                if isinstance(child, widgets.Button)
            ],
        )


class MarkTest(unittest.TestCase):
    """The grey marks of a decode step: the places of the encoded lists it reads, and the value it appends."""

    def test_start_marks_nothing(self) -> None:
        """The first step, the start of the decoding, marks no cell, under every scheme, also after going back to it.

        Would fail if the start marked the first places of the lists, as if it had read them, or the first cell of
        the row "Decoded so far", which holds no value yet, or if a mark of a later step stayed after start.
        """
        playground = ColumnCompressionPlayground()
        playground.preset.value = SOME_IDS
        for scheme in (DICTIONARY, RUN_LENGTH, DELTA):
            with self.subTest(scheme=scheme):
                # a step that marks cells, then back to the start:
                playground.scheme.value = scheme
                press(playground.forward_button)
                self.assertNotEqual({}, marks(playground))
                press(playground.start_button)
                self.assertNotIn("cc-mark", playground.encoding_view.value)

    def test_dictionary_marks_the_code_and_its_entry(self) -> None:
        """A step of dictionary decoding marks the code it reads, the dictionary entry the code points to, and the
        value it appends: for the fifth value of Colleagues.city, the code at position 4, which is 0, entry 0 ("new
        york") and position 4 of the row "Decoded so far"; at the end, the code at position 11, entry 2 and position
        11.

        Would fail if the entry marked were the position of the code instead of its value, if only one of the two
        lists were marked, or if the row "Decoded so far" marked another value than the one just appended, or more
        than one.
        """
        playground = ColumnCompressionPlayground()
        # the fifth value, "new york", from code 0 at position 4:
        go_forward(playground, 5)
        self.assertEqual(
            {"dictionary": [0], "codes": [4], "Decoded so far": [4]},
            marks(playground),
        )
        # the last value, "saarbruecken", from code 2 at position 11:
        press(playground.end_button)
        self.assertEqual(
            {"dictionary": [2], "codes": [11], "Decoded so far": [11]},
            marks(playground),
        )

    def test_rle_marks_the_run_also_on_a_repeat(self) -> None:
        """A step of RLE (run-length encoding) decoding marks the value and the count of its run, also when it only
        repeats the run's value: for Colleagues.city, run 2, (saarbruecken,2), is marked in both lists when the third
        value is read from it and again when the fourth repeats it; the row "Decoded so far" marks the third and then
        the fourth value.

        Would fail if a repeat step marked nothing or the next run, if only one of the two lists were marked, or if
        the row "Decoded so far" kept marking the first value of the run.
        """
        playground = ColumnCompressionPlayground()
        playground.scheme.value = RUN_LENGTH
        # the third value reads run 2:
        go_forward(playground, 3)
        self.assertEqual(
            {"run values": [2], "counts": [2], "Decoded so far": [2]},
            marks(playground),
        )
        # the fourth value repeats it:
        press(playground.forward_button)
        self.assertEqual(
            f"{CAPTION_TAG}Append &quot;saarbruecken&quot; again (2 of 2), from run 2</b>",
            playground.caption.value,
        )
        self.assertEqual(
            {"run values": [2], "counts": [2], "Decoded so far": [3]},
            marks(playground),
        )

    def test_delta_marks_the_first_value_then_the_differences(self) -> None:
        """A step of delta decoding marks the number it reads: for someID, the first value in the first step after
        the start, then difference 0 and difference 1, never the first value again; the row "Decoded so far" marks
        the value just appended.

        Would fail if the second value marked difference 1 instead of difference 0 (one off), if the first value
        stayed marked for the later values, or if the row "Decoded so far" marked another value.
        """
        playground = ColumnCompressionPlayground()
        playground.preset.value = SOME_IDS
        playground.scheme.value = DELTA
        # the first value is read as it is:
        press(playground.forward_button)
        self.assertEqual({"first value": [0], "Decoded so far": [0]}, marks(playground))
        # the second and the third value each read one difference:
        press(playground.forward_button)
        self.assertEqual({"differences": [0], "Decoded so far": [1]}, marks(playground))
        press(playground.forward_button)
        self.assertEqual({"differences": [1], "Decoded so far": [2]}, marks(playground))


class SizeTest(unittest.TestCase):
    """The sizes the view shows: the comparison table, and the size of every list."""

    def test_comparison_of_a_column_of_strings(self) -> None:
        """For Colleagues.city, the comparison has a row for the column uncompressed, dictionary encoding and RLE
        (run-length encoding), none for delta encoding: each with its size in bits and in whole bytes, the ratio with
        two decimals and the work of a full decode. Dictionary encoding, the scheme shown, is the only name in bold.

        Would fail if a row were missing or one for delta encoding were shown, if the bytes were rounded down (794
        bits take 100 bytes, not 99), if the ratio had another number of decimals, or if no row or another row were
        bold.
        """
        playground = ColumnCompressionPlayground()
        self.assertEqual(
            [
                ("uncompressed", "1088", "136", "1.00", "12 values read"),
                ("<b>Dictionary</b>", "288", "36", "3.78", "12 codes read, 12 lookups"),
                ("RLE", "794", "100", "1.37", "9 runs read, 12 values produced"),
            ],
            comparison_rows(playground),
        )
        self.assertEqual(1, playground.summary.value.count("<b>"))

    def test_comparison_of_a_column_of_integers(self) -> None:
        """For someID with delta encoding shown, the comparison has a row for the column uncompressed and one for
        each of the three schemes; the bold moves to delta encoding, and RLE, which finds no two equal neighbours, and
        delta encoding, whose differences take a sign bit more than the values, have a ratio below 1.

        Would fail if the bold stayed on dictionary encoding after the scheme was changed, if two rows were bold, or
        if a ratio below 1 lost its leading 0 or its second decimal.
        """
        playground = ColumnCompressionPlayground()
        playground.preset.value = SOME_IDS
        playground.scheme.value = DELTA
        self.assertEqual(
            [
                ("uncompressed", "432", "54", "1.00", "12 values read"),
                ("Dictionary", "408", "51", "1.06", "12 codes read, 12 lookups"),
                ("RLE", "444", "56", "0.97", "12 runs read, 12 values produced"),
                ("<b>Delta</b>", "443", "56", "0.98", "12 numbers read, 11 additions"),
            ],
            comparison_rows(playground),
        )
        self.assertEqual(1, playground.summary.value.count("<b>"))

    def test_sizes_of_the_lists(self) -> None:
        """For Colleagues.city, the column and the lists of its dictionary encoding show their sizes: strings as "3
        strings, 8 bits per byte + 8 bits of length each = 264 bits", numbers as "12 numbers × 2 bits = 24 bits",
        then the total in bits and whole bytes.

        Would fail if a list's title lost its size, if the codes were counted with the width of the strings, or if
        the total were missing or did not add up the two lists.
        """
        playground = ColumnCompressionPlayground()
        # the column and its size uncompressed:
        self.assertEqual(
            ["Column: 12 strings", "Comparison"], titles(playground.summary.value)
        )
        self.assertEqual(
            [
                "uncompressed: 12 strings, 8 bits per byte + 8 bits of length each = 1088 bits"
            ],
            lines(playground.summary.value),
        )
        # the two lists with their sizes, the total and the counters:
        self.assertEqual(
            [
                "Encoded with Dictionary",
                "dictionary: 3 strings, 8 bits per byte + 8 bits of length each = 264 bits",
                "codes: 12 numbers × 2 bits = 24 bits",
                "Decoded so far",
            ],
            titles(playground.encoding_view.value),
        )
        self.assertEqual(
            ["total: 288 bits = 36 bytes", "0 codes read, 0 lookups"],
            lines(playground.encoding_view.value),
        )

    def test_runs_in_the_slides_notation(self) -> None:
        """RLE of cityID, rows sorted, first writes its runs as on the slides, (0,2) (2,1) (0,1) (1,1) (2,5) (0,1)
        (1,1), then its two lists of 7 numbers, the values with 2 bits and the counts with 3 bits, 35 bits in total.

        Would fail if the line of runs were missing, if it wrote a run as (count, value), or if the counts took the
        width of the values, which is too small for the count 5.
        """
        playground = ColumnCompressionPlayground()
        playground.preset.value = CITY_IDS
        playground.scheme.value = RUN_LENGTH
        # the runs, then the total and the counters:
        self.assertEqual(
            [
                "runs (value, count): (0,2) (2,1) (0,1) (1,1) (2,5) (0,1) (1,1)",
                "total: 35 bits = 5 bytes",
                "0 runs read, 0 values produced",
            ],
            lines(playground.encoding_view.value),
        )
        # the two lists with their sizes:
        self.assertEqual(
            [
                "Encoded with RLE",
                "run values: 7 numbers × 2 bits = 14 bits",
                "counts: 7 numbers × 3 bits = 21 bits",
                "Decoded so far",
            ],
            titles(playground.encoding_view.value),
        )

    def test_delta_sizes_of_some_id(self) -> None:
        """Delta encoding of someID shows the first value with the 36 bits of the column's values, although 22666
        alone takes 15, the 11 differences with 36 bits plus a sign bit, 37 each, and the total of 443 bits, 56
        bytes.

        Would fail if the view computed the width of a list from its values instead of taking the width the model
        stores it with, so that the first value showed "1 number × 15 bits = 36 bits".
        """
        playground = ColumnCompressionPlayground()
        playground.preset.value = SOME_IDS
        playground.scheme.value = DELTA
        # the two lists with their sizes:
        self.assertEqual(
            [
                "Encoded with Delta",
                "first value: 1 number × 36 bits = 36 bits",
                "differences: 11 numbers × 37 bits = 407 bits",
                "Decoded so far",
            ],
            titles(playground.encoding_view.value),
        )
        # the total and the counters:
        self.assertEqual(
            ["total: 443 bits = 56 bytes", "0 numbers read, 0 additions"],
            lines(playground.encoding_view.value),
        )

    def test_one_value_in_the_singular(self) -> None:
        """A column of the one value 1 is "Column: 1 integer", uncompressed "1 number × 1 bit = 1 bit"; delta encoding
        stores the first value and an empty list of differences ("differences: empty: 0 bits"), "total: 1 bit = 1
        byte"; the comparison counts "1 value read", "1 code read, 1 lookup", "1 run read, 1 value produced" and "1
        number read, 0 additions".

        Would fail if a count of 1 took the plural, as in "1 bits", or if the empty list of differences were written
        as "0 numbers × 0 bits = 0 bits".
        """
        playground = ColumnCompressionPlayground()
        playground.text.value = "1"
        playground.scheme.value = DELTA
        # the column of one integer:
        self.assertEqual("Column: 1 integer", titles(playground.summary.value)[0])
        self.assertEqual(
            ["uncompressed: 1 number × 1 bit = 1 bit"], lines(playground.summary.value)
        )
        # the first value, the empty differences and the total:
        self.assertEqual(
            [
                "Encoded with Delta",
                "first value: 1 number × 1 bit = 1 bit",
                "differences: empty: 0 bits",
                "Decoded so far",
            ],
            titles(playground.encoding_view.value),
        )
        self.assertEqual(
            ["total: 1 bit = 1 byte", "0 numbers read, 0 additions"],
            lines(playground.encoding_view.value),
        )
        # the comparison:
        self.assertEqual(
            [
                ("uncompressed", "1", "1", "1.00", "1 value read"),
                ("Dictionary", "2", "1", "0.50", "1 code read, 1 lookup"),
                ("RLE", "2", "1", "0.50", "1 run read, 1 value produced"),
                ("<b>Delta</b>", "1", "1", "1.00", "1 number read, 0 additions"),
            ],
            comparison_rows(playground),
        )


class SortFirstTest(unittest.TestCase):
    """The checkbox "sort first"."""

    def test_sort_first_and_back(self) -> None:
        """Ticking "sort first" shows Colleagues.city sorted and titled ", sorted first", with the dictionary in
        sorted order (cuppertino, new york, saarbruecken) and the codes 0 0 1 1 1 1 2 2 2 2 2 2, from step 1 again;
        unticking it shows the input order with the lecture's codes 0 1 2 2 0 1 0 2 2 2 0 2. The text and the preset
        stay as they are.

        Would fail if the dictionary kept the order of the unsorted column, if the stepper stayed at the step before,
        if unticking did not restore the input order, or if sorting wrote the sorted column into the text, which
        would turn the preset into "own input".
        """
        playground = ColumnCompressionPlayground()
        press(playground.forward_button)
        # ticked: the column sorted, its dictionary and codes in sorted order, from step 1:
        playground.sort_first.value = True
        self.assertEqual(
            texts(tuple(sorted(COLLEAGUES_CITY))), shown_column(playground)
        )
        self.assertEqual(
            "Column: 12 strings, sorted first", titles(playground.summary.value)[0]
        )
        self.assertEqual(
            ["cuppertino", "new york", "saarbruecken"],
            list_cells(playground, "dictionary"),
        )
        self.assertEqual(
            "0 0 1 1 1 1 2 2 2 2 2 2".split(), list_cells(playground, "codes")
        )
        self.assertEqual(f"step 1 of {CITY_STEPS}", playground.step_label.value)
        # unticked: the input order and the lecture's codes:
        playground.sort_first.value = False
        self.assertEqual(texts(COLLEAGUES_CITY), shown_column(playground))
        self.assertEqual("Column: 12 strings", titles(playground.summary.value)[0])
        self.assertEqual(
            ["new york", "cuppertino", "saarbruecken"],
            list_cells(playground, "dictionary"),
        )
        self.assertEqual(
            "0 1 2 2 0 1 0 2 2 2 0 2".split(), list_cells(playground, "codes")
        )
        # the text and the preset stayed:
        self.assertEqual(format_column(COLLEAGUES_CITY), playground.text.value)
        self.assertEqual(CITIES, playground.preset.value)


class EscapeTest(unittest.TestCase):
    """Values and messages that look like HTML."""

    def test_value_with_markup_is_shown_as_text(self) -> None:
        """A typed value ``<b>x</b>`` shows as text, escaped, in every step of dictionary encoding and RLE: in the
        cells of the column, of the encoded lists and of the row "Decoded so far", in the caption and in the line of
        runs; never as a tag.

        Would fail if a value reached any part of the view unescaped, which would make the rest of the view bold, or
        worse, run what a typed value holds.
        """
        playground = ColumnCompressionPlayground()
        playground.text.value = "<b>x</b>, <b>x</b>, y"
        self.assertEqual(["<b>x</b>", "<b>x</b>", "y"], shown_column(playground))
        for scheme in (DICTIONARY, RUN_LENGTH):
            playground.scheme.value = scheme
            # no part of the view holds the value as a tag, in any step:
            for _ in range(4):
                with self.subTest(scheme=scheme, step=playground.step_label.value):
                    for view in (
                        playground.summary,
                        playground.caption,
                        playground.encoding_view,
                    ):
                        self.assertNotIn("<b>x", view.value)
                press(playground.forward_button)
            self.assertEqual("step 4 of 4", playground.step_label.value)
        # dictionary encoding: the dictionary, the caption and the decoded row show the value as text:
        playground.scheme.value = DICTIONARY
        press(playground.forward_button)
        self.assertEqual(["<b>x</b>", "y"], list_cells(playground, "dictionary"))
        self.assertEqual(
            f"{CAPTION_TAG}Read code 0, look up entry 0 of the dictionary: &quot;&lt;b&gt;x&lt;/b&gt;&quot;, "
            "append it</b>",
            playground.caption.value,
        )
        self.assertEqual(["<b>x</b>", None, None], decoded_row(playground))
        # RLE: the line of runs, the run values and the caption:
        playground.scheme.value = RUN_LENGTH
        press(playground.forward_button)
        self.assertEqual(
            "runs (value, count): (<b>x</b>,2) (y,1)",
            lines(playground.encoding_view.value)[0],
        )
        self.assertEqual(["<b>x</b>", "y"], list_cells(playground, "run values"))
        self.assertEqual(
            f"{CAPTION_TAG}Read run 0: (&quot;&lt;b&gt;x&lt;/b&gt;&quot;, 2), "
            "append &quot;&lt;b&gt;x&lt;/b&gt;&quot; (1 of 2)</b>",
            playground.caption.value,
        )

    def test_error_is_escaped(self) -> None:
        """An error that quotes a value too long, ``<script>alert(1)</script>``, shows its first 12 characters
        escaped, not as markup.

        Would fail if the error showed the typed value as HTML, which could start a script or break the rest of the
        page.
        """
        playground = ColumnCompressionPlayground()
        playground.text.value = "<script>alert(1)</script>, a"
        self.assertIn(
            "Value 1 of 2, &lt;script&gt;aler…, is too long", playground.error.value
        )
        self.assertNotIn("<script", playground.error.value)


class SpacesTest(unittest.TestCase):
    """Several spaces in a row inside a value."""

    def test_spaces_in_a_row_stay_in_the_caption_and_the_runs(self) -> None:
        """A value with two spaces in a row, "a  b", keeps both in the caption and in the line of runs of RLE
        (run-length encoding): both are styled ``white-space:pre-wrap``, under which a browser keeps every space and
        still wraps long lines, as the cells keep their spaces with ``white-space:pre``.

        Would fail if the caption or the line of runs lost its style, so that the browser showed "a b" with one space,
        or if the rule of the class cc-cell lost ``white-space:pre``.
        """
        playground = ColumnCompressionPlayground()
        playground.text.value = "a  b, c"
        self.assertEqual(("a  b", "c"), playground.column)
        # the caption of the first step of dictionary decoding:
        press(playground.forward_button)
        self.assertEqual(
            '<b style="white-space:pre-wrap">Read code 0, look up entry 0 of the dictionary: &quot;a  b&quot;, '
            "append it</b>",
            playground.caption.value,
        )
        # the line of runs of RLE:
        playground.scheme.value = RUN_LENGTH
        self.assertIn(
            '<div style="white-space:pre-wrap">runs (value, count): (a  b,1) (c,1)</div>',
            playground.encoding_view.value,
        )
        # the cells of the column keep the spaces too, by the rule of the class cc-cell:
        cell_rule: re.Match[str] | None = re.search(r"\.cc-cell \{([^}]*)\}", BOX_STYLE)
        assert cell_rule is not None
        self.assertIn("white-space:pre;", cell_rule.group(1))
        self.assertEqual(["a  b", "c"], shown_column(playground))

    def test_spaces_in_a_row_stay_in_the_error(self) -> None:
        """The error for a value that is too long, "a  " followed by 20 b's, quotes its first 12 characters with
        both spaces: the message is styled ``white-space:pre-wrap``.

        Would fail if the message lost its style, so that the browser showed "a bbbbbbbbb…" with one space.
        """
        playground = ColumnCompressionPlayground()
        playground.text.value = "a  " + "b" * MAX_STRING_LENGTH
        self.assertEqual(
            f'<div style="background:{ERROR_COLOUR}; padding:4px 8px; white-space:pre-wrap">Value 1 of 1, '
            "a  bbbbbbbbb…, is too long: a value has at most 20 characters. The playground still shows the last "
            "valid column.</div>",
            playground.error.value,
        )


class ThemeTest(unittest.TestCase):
    """Text colours and backgrounds under light and dark themes."""

    def test_no_fixed_text_colour(self) -> None:
        """Neither the style, the legend, the caption, the encoding view, the summary, the error nor the note sets a
        text colour of its own, in any step of any scheme, for someID (integers) and for Colleagues.city (strings).

        Would fail if black text were set anywhere, which is unreadable on the dark backgrounds of a dark theme.
        """
        # a text colour in CSS, but not a background-color:
        text_colour: re.Pattern[str] = re.compile(r"(?<![-\w])color\s*:")
        self.assertIsNone(text_colour.search(BOX_STYLE))
        self.assertIsNone(text_colour.search(LEGEND))
        # every step of every scheme, for a column of integers and one of strings:
        playground = ColumnCompressionPlayground()
        for preset in (SOME_IDS, CITIES):
            playground.preset.value = preset
            for scheme in offered_schemes(playground):
                playground.scheme.value = scheme
                for _ in range(len(playground.frames)):
                    with self.subTest(
                        preset=preset, scheme=scheme, step=playground.step_label.value
                    ):
                        for view in (
                            playground.caption,
                            playground.encoding_view,
                            playground.summary,
                        ):
                            self.assertIsNone(text_colour.search(view.value))
                    press(playground.forward_button)
                # the last step was among those checked:
                self.assertEqual("step 13 of 13", playground.step_label.value)
        # the note of the fallback from delta encoding:
        playground.preset.value = SOME_IDS
        playground.scheme.value = DELTA
        playground.preset.value = CITIES
        self.assertNotEqual("", playground.note.value)
        self.assertIsNone(text_colour.search(playground.note.value))
        # the error in the column text:
        playground.text.value = "a,,b"
        self.assertNotEqual("", playground.error.value)
        self.assertIsNone(text_colour.search(playground.error.value))

    def test_rows_of_the_comparison_table_are_transparent(self) -> None:
        """The style the view shows makes every row of a table inside the box transparent, also under the mouse, and
        the comparison table sits inside such a box.

        Would fail if the rule were dropped, so that a theme striped the rows or lit them under the mouse in its own
        colours (white rows on a dark page), or if the table moved out of the box, where the rule does not apply.
        """
        playground = ColumnCompressionPlayground()
        # the rule, in the style the view shows:
        self.assertIn(
            "div.cc-box table tr:nth-child(n), div.cc-box table tr:hover {background:transparent}",
            BOX_STYLE,
        )
        self.assertIn(
            BOX_STYLE,
            [
                widget.value
                for widget in descendants(playground.widget)
                if isinstance(widget, widgets.HTML)
            ],
        )
        # the table inside the box, which closes right after it:
        self.assertTrue(playground.summary.value.startswith('<div class="cc-box">'))
        self.assertIn("<table>", playground.summary.value)
        self.assertTrue(playground.summary.value.endswith("</table></div>"))


class CaptionTest(unittest.TestCase):
    """The caption above the encoded lists."""

    def test_view_shows_the_captions_of_the_model(self) -> None:
        """For the longest values the playground takes (60 different strings of 20 characters, 60 equal ones, which
        form one run of 60, and 60 integers alternating between 10^12 and -10^12, whose differences are ±2 · 10^12), the
        caption of every step and scheme is the model's caption of that step, bold and escaped, and has at most
        MAX_CAPTION_LENGTH characters. The lengths of the model's captions are checked in detail by
        ``CaptionLengthTest`` in test_column_compression_playground.py.

        Would fail if the view showed the caption of another step, cut or changed the model's caption, or if a
        caption of these columns outgrew the limit.
        """
        playground = ColumnCompressionPlayground()
        # 60 different strings of 20 characters, 60 equal ones, and 60 integers alternating between the bounds:
        columns: list[tuple[Value, ...]] = [
            tuple(
                f"{index:02d}" + "x" * (MAX_STRING_LENGTH - 2)
                for index in range(MAX_VALUES)
            ),
            ("y" * MAX_STRING_LENGTH,) * MAX_VALUES,
            tuple(
                MAX_MAGNITUDE if index % 2 == 0 else -MAX_MAGNITUDE
                for index in range(MAX_VALUES)
            ),
        ]
        for column in columns:
            # the column is taken as typed:
            playground.text.value = format_column(column)
            self.assertEqual(column, playground.column)
            for scheme in offered_schemes(playground):
                playground.scheme.value = scheme
                # every step shows the model's caption of that step, short enough:
                for _ in range(len(playground.frames)):
                    with self.subTest(
                        column=str(column[0]),
                        scheme=scheme,
                        step=playground.step_label.value,
                    ):
                        caption: str = playground.frames[playground.position].caption
                        self.assertEqual(
                            f"{CAPTION_TAG}{html.escape(caption)}</b>",
                            playground.caption.value,
                        )
                        self.assertLessEqual(
                            len(caption_text(playground)), MAX_CAPTION_LENGTH
                        )
                    press(playground.forward_button)
                self.assertEqual(
                    f"step {MAX_VALUES + 1} of {MAX_VALUES + 1}",
                    playground.step_label.value,
                )

    def test_caption_is_two_lines_high(self) -> None:
        """The caption is two lines high, whatever it says: its layout has a fixed height of twice the height
        ipywidgets gives a line of an HTML widget (--jp-widgets-inline-height), and a caption that needs more lines
        scrolls within it. The height stays at the end and after a new column.

        Would fail if the caption's height followed its text, as an HTML widget's does by default, so that a caption
        that wraps pushed the encoded lists down, or if it were one line high.
        """
        playground = ColumnCompressionPlayground()
        # the caption's height and overflow at the start, at the end and after a new column:
        shown: list[tuple[str, str]] = [
            (playground.caption.layout.height, playground.caption.layout.overflow)
        ]
        press(playground.end_button)
        shown.append(
            (playground.caption.layout.height, playground.caption.layout.overflow)
        )
        playground.text.value = "5, 3, 8"
        shown.append(
            (playground.caption.layout.height, playground.caption.layout.overflow)
        )
        self.assertEqual(
            [("calc(2 * var(--jp-widgets-inline-height))", "auto")] * 3, shown
        )
        # the new column is shown:
        self.assertEqual((5, 3, 8), playground.column)


class LayoutTest(unittest.TestCase):
    """The order of the widgets in the view."""

    def test_order_of_the_widgets(self) -> None:
        """From the top: the row of the preset, the column text, the row of "sort first" and the scheme, the row of
        the stepper, the caption, the encoding view, and last the summary with the column and the comparison.

        Would fail if the stepper moved below the lists it steps through, so that each click moved the buttons, if
        the caption left its place between the stepper and the encoding view, or if the summary were not last.
        """
        playground = ColumnCompressionPlayground()
        order: list[int] = [
            row_of(playground, widget)
            for widget in (
                playground.preset,
                playground.text,
                playground.sort_first,
                playground.start_button,
                playground.caption,
                playground.encoding_view,
                playground.summary,
            )
        ]
        # each in a row of its own, from the top down:
        self.assertEqual(sorted(set(order)), order)
        # the summary is the last row:
        self.assertEqual(len(playground.widget.children) - 1, order[-1])


# the notebook that shows the playground:
NOTEBOOK: Path = (
    Path(__file__).parents[3] / "notebooks" / "Column-Compression-Playground.ipynb"
)


def read_notebook() -> dict[str, Any]:
    """Returns the notebook as stored in the repo, with its cells under ``cells``."""
    return json.loads(NOTEBOOK.read_text(encoding="utf-8"))


def code_cells() -> list[dict[str, Any]]:
    """Returns the code cells of the notebook, in their order."""
    return [cell for cell in read_notebook()["cells"] if cell["cell_type"] == "code"]


class NotebookTest(unittest.TestCase):
    """The notebook that shows the playground."""

    def test_notebook_shows_the_playground(self) -> None:
        """One code cell imports the playground from ``column_compression_widgets`` and ends with
        ``ColumnCompressionPlayground().widget``, which Jupyter shows as the cell's output.

        Would fail if the cell ended with another line, e.g. an assignment, which Jupyter does not show, or if it
        imported the playground from another module.
        """
        # the one code cell whose last line is the playground's widget:
        sources: list[str] = ["".join(cell["source"]) for cell in code_cells()]
        shown: list[str] = [
            source
            for source in sources
            if (source.strip().splitlines() or [""])[-1]
            == "ColumnCompressionPlayground().widget"
        ]
        self.assertEqual(1, len(shown))
        # it imports the playground from the widget module:
        self.assertIn(
            "from system.playground.column_compression_widgets import ColumnCompressionPlayground",
            shown[0].splitlines(),
        )

    def test_code_cells_open_collapsed(self) -> None:
        """The notebook has two code cells, and each opens with its code collapsed, so that the playground comes
        first.

        Would fail if a code cell were added or dropped, or if saving the notebook dropped the cells'
        "source_hidden" metadata.
        """
        cells: list[dict[str, Any]] = code_cells()
        self.assertEqual(2, len(cells))
        for position, cell in enumerate(cells):
            with self.subTest(code_cell=position):
                self.assertEqual(
                    {"source_hidden": True}, cell["metadata"].get("jupyter")
                )

    def test_introduction_comes_before_the_setup(self) -> None:
        """The introduction, the one cell with the heading "# Column Compression Playground", stands before the first
        code cell, as in the other playgrounds.

        Would fail if the notebook opened with the cell that sets up the import path, or if the heading moved below
        the code or appeared twice.
        """
        cells: list[dict[str, Any]] = read_notebook()["cells"]
        first_code: int = next(
            index for index, cell in enumerate(cells) if cell["cell_type"] == "code"
        )
        # the one cell with the heading as a line of its own, before the first code cell:
        headings: list[int] = [
            index
            for index, cell in enumerate(cells)
            if "# Column Compression Playground" in "".join(cell["source"]).splitlines()
        ]
        self.assertEqual(1, len(headings))
        self.assertLess(headings[0], first_code)

    def test_no_stored_outputs(self) -> None:
        """No code cell holds a stored output or an execution count: the playground shows only when the notebook
        runs.

        Would fail if the notebook were saved after a run, with the state of widgets that are gone when it is opened
        again, and a change in the repository after every run.
        """
        for position, cell in enumerate(code_cells()):
            with self.subTest(code_cell=position):
                self.assertEqual(([], None), (cell["outputs"], cell["execution_count"]))

    def test_every_relative_link_leads_to_a_file(self) -> None:
        """Every relative link of the notebook, resolved from ``notebooks/``, leads to an existing file; the links
        include the notebooks Data-Layout and Bitmaps-and-Bloom-Filters and the tutorial page "Row vs Column Layout",
        whose target is written in angle brackets because of its spaces.

        Would fail if a linked file were renamed or moved without the link, or if the links were no longer found, so
        that nothing was checked.
        """
        # the links to the other notebooks and to the tutorial page are found:
        targets: list[str] = relative_links(read_notebook())
        for expected in (
            "Data-Layout.ipynb",
            "Bitmaps-and-Bloom-Filters.ipynb",
            "../docs/tutorial/01 Storage & Data Layout/Row vs Column Layout.md",
        ):
            self.assertIn(expected, targets)
        # each link leads to a file:
        for target in targets:
            with self.subTest(target=target):
                self.assertTrue((NOTEBOOK.parent / target).is_file())

    def test_data_layout_links_to_the_playground(self) -> None:
        """The notebook Data-Layout links its remark that the values of a column "compress well" to the playground,
        and the link leads to the playground's notebook.

        Would fail if the link were dropped from Data-Layout, or if the playground's notebook were renamed without it.
        """
        data_layout: Path = NOTEBOOK.parent / "Data-Layout.ipynb"
        notebook: dict[str, Any] = json.loads(data_layout.read_text(encoding="utf-8"))
        # the link on "compress well", among the relative links of Data-Layout:
        self.assertIn(
            f"[compress well]({NOTEBOOK.name})",
            "".join("".join(cell["source"]) for cell in notebook["cells"]),
        )
        self.assertIn(NOTEBOOK.name, relative_links(notebook))
        self.assertTrue((data_layout.parent / NOTEBOOK.name).is_file())

    def test_things_to_try_names_what_the_view_offers(self) -> None:
        """Every name in bold in "Things to try", other than the bold heading of an item (which ends with a colon),
        is a preset (without " (lecture)"), a scheme button or "sort first", so that the reader finds what the text
        tells them to choose.

        Would fail if a preset, a scheme button or the checkbox were renamed without the text, e.g. if the preset
        "streetID, rows sorted (lecture)" became "streetID (lecture)".
        """
        playground = ColumnCompressionPlayground()
        # the names the view offers:
        offered: set[str] = (
            {name.removesuffix(" (lecture)") for name in PRESETS}
            | set(SCHEME_LABELS.values())
            | {playground.sort_first.description}
        )
        # the names in bold in "Things to try", with the line breaks of the cell turned into spaces:
        things_to_try: str = next(
            " ".join("".join(cell["source"]).split())
            for cell in read_notebook()["cells"]
            if "".join(cell["source"]).startswith("## Things to try")
        )
        named: list[str] = [
            name
            for name in re.findall(r"\*\*([^*]+)\*\*", things_to_try)
            if not name.endswith(":")
        ]
        self.assertIn("streetID, rows sorted", named)
        for name in named:
            with self.subTest(name=name):
                self.assertIn(name, offered)
