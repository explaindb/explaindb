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
"""Tests for the widgets of the bitmap playground, driven without a kernel via values and clicks."""

from __future__ import annotations

import re
import unittest

from system.playground.bitmap_playground import (
    CITY,
    COLLEAGUES_NAMES,
    EQUAL,
    LESS,
    OR,
    STREET,
    YEAR,
)
from system.playground.bitmap_widgets import ONLY_FIRST, BitmapPlayground
from system.tests.playground.test_raid_widgets import press


def disabled(playground: BitmapPlayground) -> tuple[bool, bool, bool, bool]:
    """Returns which of the buttons start, back, forward and end are disabled."""
    return (
        playground.start_button.disabled,
        playground.back_button.disabled,
        playground.forward_button.disabled,
        playground.end_button.disabled,
    )


def result_names(view: str) -> list[str]:
    """Returns the names of the rows the view marks as the result, from the top down."""
    return re.findall(r'<tr><td class="bm-text bm-result">([^<]*)</td>', view)


def result_cells(view: str) -> list[list[tuple[str, str]]]:
    """Returns the last three cells of each row of the view's table, from the top down: the results of the two
    conditions and their combination, each cell as its CSS classes, separated by single spaces, and its text; an empty
    cell gives two empty strings."""
    return [
        [
            (" ".join(classes.split()), text)
            for classes, text in re.findall(
                r'<td(?: class="([^"]*)")?>([^<]*)</td>', row
            )
        ][-3:]
        for row in re.findall(r'<tr><td class="bm-text.*?</tr>', view)
    ]


def counters(view: str) -> tuple[int, int, int]:
    """Returns the counters the view shows: lists read, bit operations and bits read."""
    found: re.Match[str] | None = re.search(
        r"lists read: <b>(\d+)</b> · bit operations \(OR, AND\): <b>(\d+)</b> · bits read: <b>(\d+)</b>",
        view,
    )
    if found is None:
        raise AssertionError(f"no counters in {view!r}")
    return int(found.group(1)), int(found.group(2)), int(found.group(3))


class BitmapPlaygroundTest(unittest.TestCase):
    """The playground's widgets, driven through their values and button clicks."""

    def test_starts_with_the_lecture_predicate(self) -> None:
        """The playground starts with ``city = berlin AND street = unistreet`` at the first of its four steps,
        nothing read yet, and shows the sizes of the two bitmap indexes.

        Would fail if the playground started with another predicate, at another step, or with start and back
        enabled where they lead nowhere.
        """
        playground = BitmapPlayground()
        # the lecture's predicate at its start:
        self.assertEqual("step 1 of 4", playground.step_label.value)
        self.assertEqual(
            "<b>Evaluate city = berlin AND street = unistreet on the bit lists of the columns. "
            "Nothing is read yet.</b>",
            playground.caption.value,
        )
        self.assertEqual((True, True, False, False), disabled(playground))
        self.assertEqual((0, 0, 0), counters(playground.view.value))
        # the sizes of the indexes of city and street:
        self.assertIn(
            "the bitmap index of city: 3 lists × 12 bits = <b>36 bits</b>",
            playground.summary.value,
        )
        self.assertIn(
            "the bitmap index of street: 4 lists × 12 bits = <b>48 bits</b>",
            playground.summary.value,
        )

    def test_buttons_step_through_the_evaluation(self) -> None:
        """Forward reads the list of berlin and marks it, end shows the AND of the two results with tim and alekh,
        back goes one step back and start to the first step.

        Would fail if a button moved by another number of steps, if the view did not mark the list read, or if
        forward and end stayed enabled at the last step.
        """
        playground = BitmapPlayground()
        # forward reads the list of berlin, marked as read and as the list of this step:
        press(playground.forward_button)
        self.assertEqual("step 2 of 4", playground.step_label.value)
        self.assertEqual(
            "<b>city = berlin: read the list of berlin.</b>", playground.caption.value
        )
        self.assertIn('<th class="bm-read bm-mark">berlin</th>', playground.view.value)
        self.assertEqual((1, 0, 12), counters(playground.view.value))
        # end shows the result, tim and alekh, after two lists and one AND:
        press(playground.end_button)
        self.assertEqual("step 4 of 4", playground.step_label.value)
        self.assertEqual(
            "<b>AND the results of the two conditions: 2 of 12 rows satisfy city = berlin AND "
            "street = unistreet.</b>",
            playground.caption.value,
        )
        self.assertEqual(["tim", "alekh"], result_names(playground.view.value))
        self.assertEqual((2, 1, 24), counters(playground.view.value))
        self.assertEqual((False, False, True, True), disabled(playground))
        # back reads the list of unistreet again, start returns to the first step:
        press(playground.back_button)
        self.assertEqual(
            "<b>street = unistreet: read the list of unistreet.</b>",
            playground.caption.value,
        )
        press(playground.start_button)
        self.assertEqual("step 1 of 4", playground.step_label.value)
        self.assertEqual((True, True, False, False), disabled(playground))

    def test_result_columns_while_the_second_condition_runs(self) -> None:
        """At step 3 of ``city = berlin AND street = unistreet`` the column of city = berlin shows the rows of berlin
        as a finished result, the column of street = unistreet shows the rows of unistreet as the result in progress,
        framed in every row, and the column of the AND is still empty.

        Would fail if a finished result were still framed, if the result in progress were drawn in the column of the
        other condition or without its frame, or if the AND were shown before the two results are combined.
        """
        playground = BitmapPlayground()
        # two steps forward: the list of unistreet is read:
        press(playground.forward_button)
        press(playground.forward_button)
        self.assertEqual("step 3 of 4", playground.step_label.value)
        cells: list[list[tuple[str, str]]] = result_cells(playground.view.value)
        self.assertEqual(12, len(cells))
        # the column of city = berlin: the rows of berlin:
        self.assertEqual(
            ["mike", "tim", "olaf", "stefan", "alekh", "jorge"],
            [name for name, row in zip(COLLEAGUES_NAMES, cells) if row[0][1] == "1"],
        )
        # the column of street = unistreet: the rows of unistreet:
        self.assertEqual(
            ["peter", "tim", "frank", "alekh"],
            [name for name, row in zip(COLLEAGUES_NAMES, cells) if row[1][1] == "1"],
        )
        # in every row a bit in both result columns, only the second framed, and an empty cell for the AND:
        self.assertEqual(
            [(True, False, True, True, ("", ""))] * 12,
            [
                (
                    row[0][1] in ("0", "1"),
                    "bm-mark" in row[0][0].split(),
                    row[1][1] in ("0", "1"),
                    "bm-mark" in row[1][0].split(),
                    row[2],
                )
                for row in cells
            ],
        )

    def test_dropdowns_build_a_predicate(self) -> None:
        """Choosing year of birth offers its years as constants; ``year of birth < 1984`` alone then takes seven
        steps, reads five lists with four ORs and selects seven rows, and the second condition's dropdowns are
        disabled.

        Would fail if a new column kept the old column's constants, if "only the first" still used the second
        condition, or if the summary kept the sizes of the old columns.
        """
        playground = BitmapPlayground()
        # the column year of birth offers its years, starting with the first:
        playground.columns[0].value = YEAR
        self.assertEqual(
            list(range(1979, 1988)),
            [value for _, value in playground.constants[0].options],
        )
        self.assertEqual(1979, playground.constants[0].value)
        # the condition year of birth < 1984 alone, without the second condition:
        playground.operators[0].value = LESS
        playground.constants[0].value = 1984
        playground.connective.value = ONLY_FIRST
        self.assertEqual("step 1 of 7", playground.step_label.value)
        self.assertEqual(
            [True, True, True],
            [
                playground.columns[1].disabled,
                playground.operators[1].disabled,
                playground.constants[1].disabled,
            ],
        )
        # its end: five lists, four ORs, seven rows:
        press(playground.end_button)
        self.assertEqual(
            "<b>7 of 12 rows satisfy year of birth &lt; 1984.</b>",
            playground.caption.value,
        )
        self.assertEqual((5, 4, 60), counters(playground.view.value))
        self.assertEqual(
            ["peter", "steve", "mike", "hans", "jens", "stefan", "alekh"],
            result_names(playground.view.value),
        )
        # the summary shows the size of the index of year of birth only:
        self.assertEqual(
            '<div class="bm-box"><div>the bitmap index of year of birth: 9 lists × 12 bits = '
            "<b>108 bits</b></div></div>",
            playground.summary.value,
        )

    def test_column_offers_its_operators(self) -> None:
        """Choosing street offers only = and its streets, year of birth offers all five operators, and a < chosen on
        year of birth falls back to = when the column changes to city, which then starts with its first value.

        Would fail if a column of strings kept the operators of year of birth, or if the evaluation kept a < that the
        dropdown of a column of strings no longer offers.
        """
        playground = BitmapPlayground()
        # street: only =, and the streets in the order of their lists:
        playground.columns[0].value = STREET
        self.assertEqual((EQUAL,), playground.operators[0].options)
        self.assertEqual(
            ["unistreet", "macstreet", "longstreet", "msstreet"],
            [value for _, value in playground.constants[0].options],
        )
        # year of birth: all five operators, of which < is chosen:
        playground.columns[0].value = YEAR
        self.assertEqual(("=", "<", "≤", ">", "≥"), playground.operators[0].options)
        playground.operators[0].value = LESS
        # city again: = instead of <, and its first value:
        playground.columns[0].value = CITY
        self.assertEqual((EQUAL,), playground.operators[0].options)
        self.assertEqual(EQUAL, playground.operators[0].value)
        self.assertEqual(
            "<b>Evaluate city = new york AND street = unistreet on the bit lists of the columns. Nothing is read "
            "yet.</b>",
            playground.caption.value,
        )

    def test_second_column_changes_the_second_condition(self) -> None:
        """Choosing year of birth for the second condition offers its years there and leaves the first condition,
        city = berlin, as it is.

        Would fail if the observer of the second column were bound to the first condition and changed its dropdowns
        instead.
        """
        playground = BitmapPlayground()
        playground.columns[1].value = YEAR
        # the second condition offers the years, the first keeps berlin:
        self.assertEqual(
            list(range(1979, 1988)),
            [value for _, value in playground.constants[1].options],
        )
        self.assertEqual(
            ("berlin", 1979),
            (playground.constants[0].value, playground.constants[1].value),
        )
        self.assertEqual(
            "<b>Evaluate city = berlin AND year of birth = 1979 on the bit lists of the columns. Nothing is read "
            "yet.</b>",
            playground.caption.value,
        )

    def test_or_after_only_the_first(self) -> None:
        """Choosing OR after "only the first" enables the second condition's dropdowns again and uses the second
        condition: city = berlin OR street = unistreet reads two lists, ORs them once and selects eight rows.

        Would fail if the dropdowns stayed disabled, or if the predicate kept only the first condition.
        """
        playground = BitmapPlayground()
        playground.connective.value = ONLY_FIRST
        playground.connective.value = OR
        # the second condition's dropdowns are enabled again:
        self.assertEqual(
            [False, False, False],
            [
                playground.columns[1].disabled,
                playground.operators[1].disabled,
                playground.constants[1].disabled,
            ],
        )
        # its end: the rows of berlin and of unistreet, two lists and one OR:
        press(playground.end_button)
        self.assertEqual("step 4 of 4", playground.step_label.value)
        self.assertEqual(
            ["peter", "mike", "tim", "frank", "olaf", "stefan", "alekh", "jorge"],
            result_names(playground.view.value),
        )
        self.assertEqual((2, 1, 24), counters(playground.view.value))
