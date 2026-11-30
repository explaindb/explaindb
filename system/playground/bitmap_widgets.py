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

"""Widgets of the bitmap playground: a predicate built from dropdowns and evaluated on the bit lists, step by step.

The view shows the lecture's table Colleagues with, next to it, the bit lists of the columns the predicate uses (one
column of bits per distinct value, as on the slides), the result of each condition and the result of the predicate.
"""

from __future__ import annotations

import html
from typing import cast

import ipywidgets as widgets

from system.playground.bitmap_playground import (
    AND,
    CITY,
    COLLEAGUES,
    COLLEAGUES_NAMES,
    EQUAL,
    OR,
    STREET,
    Bits,
    Condition,
    Frame,
    Predicate,
    Value,
    bit_lists,
    evaluate,
    list_order,
    operators_for,
    size_bits,
)

# the option of the connective that uses only the first condition:
ONLY_FIRST: str = "only the first"

# The playground sets no text colour, so its text keeps the colour of the theme; its backgrounds are translucent
# tints, as in the other playgrounds, that show light over a light page and dark over a dark one.

# the background of a bit that is 1, of a row that satisfies the predicate, and of a list read so far:
ONE_COLOUR: str = "rgba(33,150,243,0.25)"
RESULT_COLOUR: str = "rgba(76,175,80,0.3)"
READ_COLOUR: str = "rgba(255,152,0,0.25)"
# the frame of the list read in the step shown, a grey that shows on light and dark pages:
MARK_FRAME: str = "#808080"
# the style of the view, shown once in a widget of its own (a style element in an HTML widget applies to the whole
# page): the box, the table, whose rows the theme does not colour, its cells of bits, a list read so far, the list
# read in this step, and a row of the result:
BOX_STYLE: str = (
    "<style>.bm-box {border:1px solid rgba(128,128,128,0.5); background:rgba(128,128,128,0.08); padding:6px; "
    "margin:6px 0; line-height:1.5; overflow-x:auto} "
    "div.bm-box table tr:nth-child(n), div.bm-box table tr:hover {background:transparent} "
    "div.bm-box table {border-collapse:collapse} "
    "div.bm-box th, div.bm-box td {border:1px solid rgba(128,128,128,0.5); padding:1px 6px; text-align:center} "
    "div.bm-box th {font-weight:normal} "
    "div.bm-box th.bm-group {font-weight:bold} "
    "div.bm-box td.bm-text {text-align:left} "
    "div.bm-box td.bm-bit {font-family:monospace} "
    f"div.bm-box td.bm-one {{background:{ONE_COLOUR}}} "
    f"div.bm-box .bm-read {{background:{READ_COLOUR}}} "
    f"div.bm-box .bm-mark {{box-shadow:inset 0 0 0 3px {MARK_FRAME}}} "
    f"div.bm-box td.bm-result {{background:{RESULT_COLOUR}}}</style>"
)
# the height of the caption: two lines of an HTML widget, so that the view below it stays in place when a caption
# wraps (see CAPTION_HEIGHT in replacement_selection_widgets.py):
CAPTION_HEIGHT: str = "calc(2 * var(--jp-widgets-inline-height))"
# the legend above the stepper:
LEGEND: str = (
    "Each bit list has one bit per row: bit i is 1 if row i has the list's value. "
    f'<span style="background:{READ_COLOUR}; padding:0 6px">Orange</span> marks the lists the evaluation has read, '
    f'<span style="box-shadow:inset 0 0 0 3px {MARK_FRAME}; padding:0 6px">grey</span> the list read in the step '
    "shown and the result it goes into, and "
    f'<span style="background:{RESULT_COLOUR}; padding:0 6px">green</span> the rows of the result.'
)


def bit_cell(bit: bool, classes: str = "") -> str:
    """Returns a table cell of one bit.

    @param bit: the bit
    @param classes: further CSS classes of the cell
    @return: the cell, its background tinted if the bit is 1
    """
    tint: str = " bm-one" if bit else ""
    return f'<td class="bm-bit{tint} {classes}">{int(bit)}</td>'


def table_html(
    frame: Frame,
    predicate: Predicate,
    table: dict[str, tuple[Value, ...]],
    names: tuple[str, ...],
) -> str:
    """Returns the table with the bit lists of the predicate's columns, the results of its conditions and its result.

    @param frame: the step shown
    @param predicate: the predicate
    @param table: the columns of the table
    @param names: the label of each row
    @return: an HTML table, one row per row of the table
    """
    conditions: tuple[Condition, ...] = predicate.conditions()
    # the columns whose lists are shown, each once, and their lists:
    columns: tuple[str, ...] = tuple(
        dict.fromkeys(condition.column for condition in conditions)
    )
    lists: dict[str, dict[Value, Bits]] = {
        column: bit_lists(table[column]) for column in columns
    }
    # the lists read so far and the one read in this step:
    read: set[tuple[str, Value]] = set(frame.read_lists)
    marked: tuple[str, Value] | None = (
        None
        if frame.condition is None or frame.read is None
        else (conditions[frame.condition].column, frame.read)
    )
    # the header: the table's columns, the lists of each column used, the results:
    head: str = (
        '<tr><th class="bm-group" rowspan="2">name</th>'
        + "".join(
            f'<th class="bm-group" rowspan="2">{html.escape(column)}</th>'
            for column in table
        )
        + "".join(
            f'<th class="bm-group" colspan="{len(lists[column])}">bit lists of {html.escape(column)}</th>'
            for column in columns
        )
        + "".join(
            f'<th class="bm-group" rowspan="2">{html.escape(str(condition))}</th>'
            for condition in conditions
        )
        + (
            f'<th class="bm-group" rowspan="2">{html.escape(predicate.connective or "")}</th>'
            if len(conditions) == 2
            else ""
        )
        + "</tr><tr>"
    )
    for column in columns:
        for value in lists[column]:
            classes: str = "bm-read" if (column, value) in read else ""
            if marked == (column, value):
                classes += " bm-mark"
            head += f'<th class="{classes}">{html.escape(str(value))}</th>'
    head += "</tr>"
    # one row per row of the table:
    body: str = ""
    for row, name in enumerate(names):
        satisfied: bool = frame.final is not None and frame.final[row]
        result_class: str = "bm-result" if satisfied else ""
        body += f'<tr><td class="bm-text {result_class}">{html.escape(name)}</td>'
        body += "".join(
            f'<td class="bm-text {result_class}">{html.escape(str(table[column][row]))}</td>'
            for column in table
        )
        for column in columns:
            for value, bits in lists[column].items():
                classes = "bm-read" if (column, value) in read else ""
                if marked == (column, value):
                    classes += " bm-mark"
                body += bit_cell(bits[row], classes)
        # the result of each condition: finished, in progress, or not yet started:
        for number in range(len(conditions)):
            if number < len(frame.results):
                body += bit_cell(frame.results[number][row])
            elif number == frame.condition and frame.partial is not None:
                body += bit_cell(frame.partial[row], "bm-mark")
            else:
                body += "<td></td>"
        if len(conditions) == 2:
            body += (
                bit_cell(frame.final[row]) if frame.final is not None else "<td></td>"
            )
        body += "</tr>"
    return f"<table>{head}{body}</table>"


def counters_html(frame: Frame, rows: int) -> str:
    """Returns the counters of the step shown.

    @param frame: the step
    @param rows: the number of rows, the bits of a list
    @return: lists read, bit operations and bits read
    """
    return (
        f"<div>lists read: <b>{frame.lists_read}</b> · bit operations (OR, AND): <b>{frame.operations}</b> · "
        f"bits read: <b>{frame.bits_read}</b> ({frame.lists_read} × {rows})</div>"
    )


def sizes_html(predicate: Predicate, table: dict[str, tuple[Value, ...]]) -> str:
    """Returns the sizes of the bitmap indexes of the predicate's columns.

    @param predicate: the predicate
    @param table: the columns of the table
    @return: one line per column: distinct values × rows = bits
    """
    columns: tuple[str, ...] = tuple(
        dict.fromkeys(condition.column for condition in predicate.conditions())
    )
    lines: list[str] = []
    for column in columns:
        values: tuple[Value, ...] = table[column]
        lines.append(
            f"the bitmap index of {html.escape(column)}: {len(set(values))} lists × {len(values)} bits = "
            f"<b>{size_bits(values)} bits</b>"
        )
    return "<div>" + "<br>".join(lines) + "</div>"


class BitmapPlayground:  # pylint: disable=too-many-instance-attributes
    """The bitmap playground's widgets: two conditions and their connective, the stepper and the table with the bit
    lists; :attr:`widget` is what the notebook shows.
    """

    def __init__(self) -> None:
        """Builds the widgets with the lecture's predicate ``city = berlin AND street = unistreet``, at its start."""
        # the table, the lecture's Colleagues, and the label of each row:
        self.table: dict[str, tuple[Value, ...]] = COLLEAGUES
        self.names: tuple[str, ...] = COLLEAGUES_NAMES
        # set while the playground sets its own controls, whose observers would otherwise react:
        self.refreshing: bool = False
        # the two conditions, each a column, an operator and a constant, and the connective:
        self.columns: list[widgets.Dropdown] = []
        self.operators: list[widgets.Dropdown] = []
        self.constants: list[widgets.Dropdown] = []
        for column, value in ((CITY, "berlin"), (STREET, "unistreet")):
            self.columns.append(
                widgets.Dropdown(
                    options=list(self.table),
                    value=column,
                    layout=widgets.Layout(width="150px"),
                )
            )
            self.operators.append(
                widgets.Dropdown(
                    options=list(operators_for(self.table[column])),
                    value=EQUAL,
                    layout=widgets.Layout(width="60px"),
                )
            )
            self.constants.append(
                widgets.Dropdown(
                    options=self.constant_options(column),
                    value=value,
                    layout=widgets.Layout(width="140px"),
                )
            )
        self.connective = widgets.ToggleButtons(
            options=[AND, OR, ONLY_FIRST],
            value=AND,
            style={"button_width": "auto"},
        )
        # the variation selector U+FE0E draws ⏮ and ⏭ as text, like ◀ and ▶, not as coloured emoji:
        self.start_button = widgets.Button(description="⏮︎ start")
        self.back_button = widgets.Button(description="◀ back")
        self.forward_button = widgets.Button(description="forward ▶")
        self.end_button = widgets.Button(description="end ⏭︎")
        self.step_label = widgets.Label()
        self.caption = widgets.HTML(
            layout=widgets.Layout(height=CAPTION_HEIGHT, overflow="auto")
        )
        self.view = widgets.HTML()
        self.summary = widgets.HTML()
        # the predicate, its frames and the one shown:
        self.predicate: Predicate = self.read_predicate()
        self.frames: tuple[Frame, ...] = ()
        self.position: int = 0
        # the observers of the controls and the buttons:
        for number in range(2):
            self.columns[number].observe(
                lambda _, number=number: self.column_changed(number), names="value"
            )
            self.operators[number].observe(
                lambda _: self.predicate_changed(), names="value"
            )
            self.constants[number].observe(
                lambda _: self.predicate_changed(), names="value"
            )
        self.connective.observe(lambda _: self.predicate_changed(), names="value")
        self.start_button.on_click(lambda _: self.go(0))
        self.back_button.on_click(lambda _: self.go(self.position - 1))
        self.forward_button.on_click(lambda _: self.go(self.position + 1))
        self.end_button.on_click(lambda _: self.go(len(self.frames) - 1))
        # the controls and the stepper above everything they change, then the table and the sizes:
        self.widget = widgets.VBox(
            [
                widgets.HTML(BOX_STYLE),
                widgets.HBox([self.columns[0], self.operators[0], self.constants[0]]),
                self.connective,
                widgets.HBox([self.columns[1], self.operators[1], self.constants[1]]),
                widgets.HTML(LEGEND),
                widgets.HBox(
                    [
                        self.start_button,
                        self.back_button,
                        self.forward_button,
                        self.end_button,
                        self.step_label,
                    ]
                ),
                self.caption,
                self.view,
                self.summary,
            ]
        )
        self.show_predicate()

    def constant_options(self, column: str) -> list[tuple[str, Value]]:
        """Returns the options of a constant: the column's distinct values, in the order of its lists.

        @param column: the column
        @return: a (label, value) pair per value
        """
        return [(str(value), value) for value in list_order(self.table[column])]

    def read_predicate(self) -> Predicate:
        """Returns the predicate the controls show."""
        conditions: list[Condition] = [
            Condition(
                cast(str, self.columns[number].value),
                cast(str, self.operators[number].value),
                cast(Value, self.constants[number].value),
            )
            for number in range(2)
        ]
        if self.connective.value == ONLY_FIRST:
            return Predicate(conditions[0])
        return Predicate(conditions[0], cast(str, self.connective.value), conditions[1])

    def column_changed(self, number: int) -> None:
        """Offers the values and the operators of the column just chosen, and shows the predicate.

        @param number: the condition whose column changed, 0 or 1
        """
        if self.refreshing:
            return
        self.refreshing = True
        try:
            column: str = cast(str, self.columns[number].value)
            self.constants[number].options = self.constant_options(column)
            self.constants[number].value = list_order(self.table[column])[0]
            # a column of strings offers only =, so its operator falls back to = if it was another:
            operators: tuple[str, ...] = operators_for(self.table[column])
            self.operators[number].options = list(operators)
            if self.operators[number].value not in operators:
                self.operators[number].value = EQUAL
        finally:
            self.refreshing = False
        self.predicate_changed()

    def predicate_changed(self) -> None:
        """Shows the predicate the controls show now, at its start."""
        if self.refreshing:
            return
        self.show_predicate()

    def show_predicate(self) -> None:
        """Evaluates the predicate the controls show and goes to its start; the second condition's controls are
        disabled when only the first is used."""
        only_first: bool = self.connective.value == ONLY_FIRST
        for control in (self.columns[1], self.operators[1], self.constants[1]):
            control.disabled = only_first
        self.predicate = self.read_predicate()
        self.frames = evaluate(self.table, self.predicate)
        self.summary.value = (
            f'<div class="bm-box">{sizes_html(self.predicate, self.table)}</div>'
        )
        self.go(0)

    def go(self, position: int) -> None:
        """Shows a step of the evaluation and enables the buttons that lead somewhere from it.

        @param position: the step's position, from 0; a position outside the steps shows the first or the last step
        """
        self.position = max(0, min(position, len(self.frames) - 1))
        frame: Frame = self.frames[self.position]
        self.step_label.value = f"step {self.position + 1} of {len(self.frames)}"
        # the caption, and the table with the lists and the counters:
        self.caption.value = f"<b>{html.escape(frame.caption)}</b>"
        self.view.value = (
            f'<div class="bm-box">{table_html(frame, self.predicate, self.table, self.names)}'
            + counters_html(frame, len(self.names))
            + "</div>"
        )
        # the buttons that would lead nowhere are disabled:
        at_start: bool = self.position == 0
        at_end: bool = self.position == len(self.frames) - 1
        self.start_button.disabled = at_start
        self.back_button.disabled = at_start
        self.forward_button.disabled = at_end
        self.end_button.disabled = at_end
