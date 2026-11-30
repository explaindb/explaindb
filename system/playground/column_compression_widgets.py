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

"""Widgets of the column compression playground: a column, its encodings compared, and its decoding step by step.

The view shows the column as cells; a table that compares its size uncompressed with its size under every scheme that
can encode it, and the work of a full decode; the lists that the chosen scheme stores, each with its width; and a
stepper that decodes the column again, marking in every step the places of the lists it reads and the value it
appends.
"""

from __future__ import annotations

import html
from collections.abc import Sequence, Set
from typing import cast

import ipywidgets as widgets

from system.playground.column_compression_playground import (
    BITS_PER_BYTE,
    CITIES,
    COLLEAGUES_CITY,
    COLUMN_PART,
    DEFAULT_COUNT,
    DEFAULT_SEED,
    DELTA,
    DICTIONARY,
    GENERATED_PRESETS,
    LENGTH_BITS,
    MAX_VALUES,
    PRESETS,
    PRESORTED_PRESETS,
    RUN_LENGTH,
    ComparisonRow,
    DecodeFrame,
    Encoding,
    Mark,
    Part,
    RunLengthEncoding,
    Value,
    applicable_schemes,
    compare,
    encode,
    format_column,
    is_integer_column,
    parse_column,
    plural,
    prepare,
    preset_values,
    size_bytes,
)

# the preset dropdown shows this when the reader chooses it, and after the column text was changed by hand (valid or
# not):
OWN_INPUT: str = "own input"
# the largest seed of the generated presets:
MAX_SEED: int = 999_999
# the labels of the scheme buttons (RLE: run-length encoding):
SCHEME_LABELS: dict[str, str] = {
    DICTIONARY: "Dictionary",
    RUN_LENGTH: "RLE",
    DELTA: "Delta",
}
# what the view says when a column of strings replaced a column of integers while delta encoding was chosen:
FALLBACK_NOTE: str = (
    "Delta encoding needs a column of integers, so the playground shows dictionary encoding."
)

# The playground sets no text colour, so its text keeps the colour of the theme; its backgrounds are translucent
# tints, as in the MVCC, RAID and replacement selection playgrounds, that show light over a light page and dark over a
# dark one.

# the backgrounds of the cells: the column's values, the values in the encoded lists, and the values decoded so far:
COLUMN_COLOUR: str = "rgba(128,128,128,0.15)"
ENCODED_COLOUR: str = "rgba(33,150,243,0.2)"
OUTPUT_COLOUR: str = "rgba(76,175,80,0.25)"
# the background of an error in the column text, and of the note on the scheme:
ERROR_COLOUR: str = "rgba(244,67,54,0.35)"
NOTE_COLOUR: str = "rgba(255,152,0,0.3)"
# the frame of what a decode step reads and appends, a grey that shows on light and dark pages:
MARK_FRAME: str = "#808080"
# the lines of the cells:
LINE_COLOUR: str = "rgba(128,128,128,0.6)"
# the size in pixels of a cell (wider for a longer value) and of the gap between two cells:
CELL_MIN_WIDTH: int = 34
CELL_HEIGHT: int = 28
CELL_GAP: int = 2
# the style of the view, shown once in a widget of its own (a style element in an HTML widget applies to the whole
# page): the box, its rows of cells, a cell with its position below it, a marked cell, an empty cell, the titles, and
# the comparison table, whose rows the theme does not colour (see BOX_STYLE in mvcc_widgets.py):
BOX_STYLE: str = (
    "<style>.cc-box {border:1px solid rgba(128,128,128,0.5); background:rgba(128,128,128,0.08); padding:6px; "
    "margin:6px 0; line-height:1.5} "
    f".cc-row {{display:flex; flex-wrap:wrap; gap:{CELL_GAP}px; align-items:flex-start}} "
    f".cc-cell {{box-sizing:border-box; min-width:{CELL_MIN_WIDTH}px; height:{CELL_HEIGHT}px; padding:0 4px; "
    f"line-height:{CELL_HEIGHT - 2}px; text-align:center; font-family:monospace; white-space:pre; "
    f"border:1px solid {LINE_COLOUR}}} "
    f".cc-mark {{box-shadow:inset 0 0 0 3px {MARK_FRAME}}} "
    ".cc-empty {border-style:dashed} "
    ".cc-slot {display:flex; flex-direction:column; align-items:center} "
    ".cc-index {font-size:0.75em; opacity:0.7; line-height:1.4} "
    ".cc-title {font-weight:bold; margin:6px 0 2px} "
    "div.cc-box table tr:nth-child(n), div.cc-box table tr:hover {background:transparent} "
    "div.cc-box table {border-collapse:collapse} "
    "div.cc-box th, div.cc-box td {border:1px solid rgba(128,128,128,0.5); padding:2px 8px; text-align:left} "
    "div.cc-box td.cc-number {text-align:right; font-family:monospace}</style>"
)
# the height of the caption: two lines of an HTML widget, so that the view below it stays in place when a caption
# wraps in a narrow window (see CAPTION_HEIGHT in replacement_selection_widgets.py):
CAPTION_HEIGHT: str = "calc(2 * var(--jp-widgets-inline-height))"
# the legend above the stepper:
LEGEND: str = (
    "The small number below a cell is its position, from 0; a value's dictionary code is its position in the "
    f'dictionary. <span style="box-shadow:inset 0 0 0 3px {MARK_FRAME}; padding:0 6px">Grey</span> marks the places '
    "of the encoded lists that a decode step reads (or, for the later values of a run, repeats), and the value it "
    "appends."
)


def cell(
    text: str, background: str | None = None, marked: bool = False, empty: bool = False
) -> str:
    """Shows one value, or an empty place, as a cell.

    @param text: the value as text, empty for an empty place
    @param background: the cell's background, None for none
    @param marked: whether to frame the cell grey
    @param empty: whether to dash the cell's lines (``cc-empty``), as for a value not decoded yet
    @return: the HTML
    """
    classes: str = (
        "cc-cell" + (" cc-empty" if empty else "") + (" cc-mark" if marked else "")
    )
    style: str = "" if background is None else f' style="background:{background}"'
    return f'<div class="{classes}"{style}>{html.escape(text)}</div>'


def cells_html(
    values: Sequence[Value | None], background: str, marked: Set[int] = frozenset()
) -> str:
    """Shows a list as a row of cells, each with its position below it.

    @param values: the values, None for an empty place
    @param background: the background of a cell that holds a value
    @param marked: the positions to frame grey
    @return: the HTML
    """
    slots: str = "".join(
        '<div class="cc-slot">'
        + (
            cell("", empty=True, marked=position in marked)
            if value is None
            else cell(str(value), background, position in marked)
        )
        + f'<div class="cc-index">{html.escape(str(position))}</div></div>'
        for position, value in enumerate(values)
    )
    return f'<div class="cc-row">{slots}</div>'


def size_text(part: Part) -> str:
    """Says how the model counts the size of a list.

    @param part: the list
    @return: e.g. ``12 numbers × 2 bits = 24 bits``, ``3 strings, 8 bits per byte + 8 bits of length each = 264
        bits`` or ``empty: 0 bits``
    """
    width: int | None = part.width
    if not part.values:
        return "empty: 0 bits"
    if width is not None:
        return f"{plural(len(part.values), 'number')} × {plural(width, 'bit')} = {plural(part.bits, 'bit')}"
    return (
        f"{plural(len(part.values), 'string')}, {BITS_PER_BYTE} bits per byte + {LENGTH_BITS} bits of length each "
        f"= {plural(part.bits, 'bit')}"
    )


def column_html(column: Sequence[Value], sorted_first: bool) -> str:
    """Shows the column that is encoded, as cells, with its size uncompressed.

    @param column: the column, after sorting if ``sorted_first``
    @param sorted_first: whether the column was sorted first
    @return: the HTML
    """
    kind: str = "integer" if is_integer_column(column) else "string"
    title: str = f"Column: {plural(len(column), kind)}" + (
        ", sorted first" if sorted_first else ""
    )
    uncompressed: str = size_text(Part(COLUMN_PART, tuple(column)))
    return (
        f'<div class="cc-title">{html.escape(title)}</div>'
        + cells_html(column, COLUMN_COLOUR)
        + f"<div>uncompressed: {html.escape(uncompressed)}</div>"
    )


def comparison_html(rows: Sequence[ComparisonRow], selected: str) -> str:
    """Shows the comparison table: the size of the column uncompressed and under every scheme that can encode it, the
    compression ratio and the work of a full decode.

    @param rows: the rows of :func:`compare`
    @param selected: the scheme shown below the table, whose row is bold
    @return: the HTML
    """
    header: str = (
        "<tr><th>scheme</th><th>size (bits)</th><th>size (bytes)</th>"
        "<th>ratio (uncompressed / compressed)</th><th>full decode</th></tr>"
    )
    body: str = ""
    for row in rows:
        label: str = SCHEME_LABELS.get(row.scheme, row.scheme)
        # the scheme shown below the table in bold:
        name: str = (
            f"<b>{html.escape(label)}</b>"
            if row.scheme == selected
            else html.escape(label)
        )
        body += (
            f'<tr><td>{name}</td><td class="cc-number">{row.bits}</td><td class="cc-number">{row.bytes}</td>'
            f'<td class="cc-number">{row.ratio:.2f}</td><td>{html.escape(row.decode_work)}</td></tr>'
        )
    return f'<div class="cc-title">Comparison</div><table>{header}{body}</table>'


def part_html(part: Part, marks: frozenset[Mark]) -> str:
    """Shows one list that an encoding stores, with its size and the places a decode step reads marked.

    @param part: the list
    @param marks: the places the decode step reads
    @return: the HTML
    """
    marked: set[int] = {mark.position for mark in marks if mark.part == part.name}
    return (
        f'<div class="cc-title">{html.escape(part.name)}: {html.escape(size_text(part))}</div>'
        + cells_html(part.values, ENCODED_COLOUR, marked)
    )


def encoding_html(encoding: Encoding, frame: DecodeFrame) -> str:
    """Shows what an encoding stores: for RLE the runs in the slides' notation, then every list with its size, the
    places the decode step reads marked, and the total size.

    @param encoding: the encoding
    @param frame: the decode step shown
    @return: the HTML
    """
    parts: str = ""
    # RLE also writes its runs as on the slides, (value, count), keeping several spaces in a row inside a value:
    if isinstance(encoding, RunLengthEncoding):
        runs: str = " ".join(f"({run.value},{run.times})" for run in encoding.runs)
        parts += f'<div style="white-space:pre-wrap">runs (value, count): {html.escape(runs)}</div>'
    parts += "".join(part_html(part, frame.marks) for part in encoding.parts())
    bits: int = encoding.size_bits()
    total: str = f"total: {plural(bits, 'bit')} = {plural(size_bytes(bits), 'byte')}"
    return (
        f'<div class="cc-title">Encoded with {html.escape(SCHEME_LABELS[encoding.scheme])}</div>'
        + parts
        + f"<div>{html.escape(total)}</div>"
    )


def output_html(frame: DecodeFrame, length: int) -> str:
    """Shows the values decoded so far, the one appended in this step marked, and the counters.

    @param frame: the decode step shown
    @param length: the number of values of the column, so that the row keeps its size from step to step
    @return: the HTML
    """
    produced: int = len(frame.output)
    values: list[Value | None] = [*frame.output, *([None] * (length - produced))]
    # the value appended by this step, none at the start:
    marked: frozenset[int] = frozenset({produced - 1}) if produced else frozenset()
    counts: str = ", ".join(str(count) for count in frame.counts)
    return (
        '<div class="cc-title">Decoded so far</div>'
        + cells_html(values, OUTPUT_COLOUR, marked)
        + f"<div>{html.escape(counts)}</div>"
    )


def message_html(message: str, background: str) -> str:
    """Shows a message on a background, keeping several spaces in a row, as in a value it quotes.

    @param message: the message
    @param background: the background
    @return: the HTML
    """
    return (
        f'<div style="background:{background}; padding:4px 8px; white-space:pre-wrap">'
        f"{html.escape(message)}</div>"
    )


def error_html(message: str) -> str:
    """Shows an error in the column text, on red.

    @param message: what is wrong
    @return: the HTML
    """
    return message_html(
        f"{message} The playground still shows the last valid column.", ERROR_COLOUR
    )


class ColumnCompressionPlayground:  # pylint: disable=too-many-instance-attributes
    """The playground's widgets: the column and its preset, the option to sort it first, the scheme, the comparison,
    the encoded lists and the stepper of the decoding; :attr:`widget` is what the notebook shows.
    """

    def __init__(self) -> None:
        """Builds the widgets with the lecture's city column, encoded with a dictionary, at the start of its
        decoding."""
        # set while the playground sets its own controls, whose observers would otherwise react:
        self.refreshing: bool = False
        # the preset, n and the seed of a generated preset, and the column as text:
        self.preset = widgets.Dropdown(
            options=[*PRESETS, OWN_INPUT],
            value=CITIES,
            description="preset",
            layout=widgets.Layout(width="360px"),
        )
        self.count = widgets.IntSlider(
            value=DEFAULT_COUNT,
            min=1,
            max=MAX_VALUES,
            description="n",
            continuous_update=False,
        )
        self.seed = widgets.BoundedIntText(
            value=DEFAULT_SEED,
            min=0,
            max=MAX_SEED,
            description="seed",
            layout=widgets.Layout(width="180px"),
        )
        self.text = widgets.Text(
            value=format_column(COLLEAGUES_CITY),
            description="column",
            continuous_update=False,
            layout=widgets.Layout(width="95%"),
        )
        # "sort first", the scheme shown, the error and the note below them, and the summary (the column and the
        # comparison):
        self.sort_first = widgets.Checkbox(value=False, description="sort first")
        self.scheme = widgets.ToggleButtons(
            options=scheme_options(applicable_schemes(COLLEAGUES_CITY)),
            value=DICTIONARY,
            description="scheme",
            style={"button_width": "auto"},
        )
        self.error = widgets.HTML()
        self.note = widgets.HTML()
        self.summary = widgets.HTML()
        # the variation selector U+FE0E draws ⏮ and ⏭ as text, like ◀ and ▶, not as coloured emoji:
        self.start_button = widgets.Button(description="⏮\ufe0e start")
        self.back_button = widgets.Button(description="◀ back")
        self.forward_button = widgets.Button(description="forward ▶")
        self.end_button = widgets.Button(description="end ⏭\ufe0e")
        self.step_label = widgets.Label()
        self.caption = widgets.HTML(
            layout=widgets.Layout(height=CAPTION_HEIGHT, overflow="auto")
        )
        # the encoded lists and the values decoded so far, in the step shown:
        self.encoding_view = widgets.HTML()
        # the input, the column encoded (the input, maybe sorted), its encoding, the decode frames and the one shown:
        self.values: tuple[Value, ...] = COLLEAGUES_CITY
        self.column: tuple[Value, ...] = COLLEAGUES_CITY
        self.encoding: Encoding = encode(DICTIONARY, COLLEAGUES_CITY)
        self.frames: tuple[DecodeFrame, ...] = ()
        self.position: int = 0
        # the observers of the controls and the buttons:
        self.preset.observe(lambda _: self.apply_preset(), names="value")
        for control in (self.count, self.seed):
            control.observe(lambda _: self.generator_changed(), names="value")
        self.text.observe(lambda _: self.text_changed(), names="value")
        self.sort_first.observe(lambda _: self.sort_changed(), names="value")
        self.scheme.observe(lambda _: self.scheme_changed(), names="value")
        self.start_button.on_click(lambda _: self.go(0))
        self.back_button.on_click(lambda _: self.go(self.position - 1))
        self.forward_button.on_click(lambda _: self.go(self.position + 1))
        self.end_button.on_click(lambda _: self.go(len(self.frames) - 1))
        # the controls and the stepper above everything they change (as in the replacement selection playground), then
        # the encoded lists with the output, and below them the column with the comparison:
        self.widget = widgets.VBox(
            [
                widgets.HTML(BOX_STYLE),
                widgets.HBox([self.preset, self.count, self.seed]),
                self.text,
                widgets.HBox([self.sort_first, self.scheme]),
                self.error,
                self.note,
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
                self.encoding_view,
                self.summary,
            ]
        )
        self.enable_generator()
        self.show_column(COLLEAGUES_CITY)

    def enable_generator(self) -> None:
        """Enables n and the seed for the generated presets only, not for the lecture's columns or one's own
        input."""
        fixed: bool = self.preset.value not in GENERATED_PRESETS
        self.count.disabled = fixed
        self.seed.disabled = fixed

    def apply_preset(self) -> None:
        """Puts the chosen preset's column into the text and shows it; the lecture's ID (identifier) columns, whose
        rows are sorted already, turn "sort first" off. Choosing ``own input`` only disables n and the seed.
        """
        if self.refreshing:
            return
        if self.preset.value == OWN_INPUT:
            self.enable_generator()
            return
        name: str = cast(str, self.preset.value)
        values: tuple[Value, ...] = preset_values(
            name, self.count.value, self.seed.value
        )
        # the text and "sort first" set without reacting to them:
        self.refreshing = True
        try:
            self.text.value = format_column(values)
            if name in PRESORTED_PRESETS:
                self.sort_first.value = False
            self.error.value = ""
        finally:
            self.refreshing = False
        self.enable_generator()
        self.show_column(values)

    def generator_changed(self) -> None:
        """Draws the column of a generated preset anew after a change of n or the seed."""
        if self.preset.value in GENERATED_PRESETS:
            self.apply_preset()

    def text_changed(self) -> None:
        """Reads the column text: if it is valid, shows the column, else shows what is wrong and keeps the last valid
        column. Either way the text is no longer the preset's, so the preset shows ``own input``.
        """
        if self.refreshing:
            return
        try:
            values: tuple[Value, ...] = parse_column(self.text.value)
        except ValueError as error:
            self.error.value = error_html(str(error))
            self.show_own_input()
            return
        self.error.value = ""
        self.show_own_input()
        self.show_column(values)

    def sort_changed(self) -> None:
        """Shows the input sorted first or as it is, after a click on "sort first"."""
        if self.refreshing:
            return
        self.show_column(self.values)

    def show_own_input(self) -> None:
        """Lets the preset show ``own input``, without reacting to it, and disables n and the seed."""
        self.refreshing = True
        try:
            self.preset.value = OWN_INPUT
        finally:
            self.refreshing = False
        self.enable_generator()

    def refresh_schemes(self) -> None:
        """Offers the schemes that can encode the column: no delta encoding for a column of strings. If delta
        encoding was chosen for it, falls back to dictionary encoding and says so."""
        schemes: tuple[str, ...] = applicable_schemes(self.column)
        chosen: str = cast(str, self.scheme.value)
        fallback: bool = chosen not in schemes
        # the buttons rebuilt only if the schemes changed, set without reacting to them:
        self.refreshing = True
        try:
            if self.scheme.options != scheme_options(schemes):
                self.scheme.options = scheme_options(schemes)
            self.scheme.value = DICTIONARY if fallback else chosen
        finally:
            self.refreshing = False
        self.note.value = message_html(FALLBACK_NOTE, NOTE_COLOUR) if fallback else ""

    def show_column(self, values: tuple[Value, ...]) -> None:
        """Shows a new input: the column (sorted if "sort first" is on), the comparison, and the chosen scheme's
        encoding at the start of its decoding.

        @param values: the input
        """
        self.values = values
        self.column = prepare(values, self.sort_first.value)
        self.refresh_schemes()
        self.show_encoding()

    def scheme_changed(self) -> None:
        """Shows the column encoded with the scheme just chosen, at the start of its decoding."""
        if self.refreshing:
            return
        self.note.value = ""
        self.show_encoding()

    def show_encoding(self) -> None:
        """Encodes the column with the chosen scheme, shows the column and the comparison with that scheme's row in
        bold, and goes to the start of the decoding."""
        self.encoding = encode(cast(str, self.scheme.value), self.column)
        self.frames = self.encoding.frames()
        self.summary.value = (
            '<div class="cc-box">'
            + column_html(self.column, self.sort_first.value)
            + comparison_html(compare(self.column), self.encoding.scheme)
            + "</div>"
        )
        self.go(0)

    def go(self, position: int) -> None:
        """Shows a step of the decoding and enables the buttons that lead somewhere from it.

        @param position: the step's position, from 0; a position outside the steps (from a late click, before the
            browser has disabled the button) shows the first or the last step
        """
        self.position = max(0, min(position, len(self.frames) - 1))
        frame: DecodeFrame = self.frames[self.position]
        self.step_label.value = f"step {self.position + 1} of {len(self.frames)}"
        # the caption keeps several spaces in a row inside a value, as the cells do:
        self.caption.value = (
            f'<b style="white-space:pre-wrap">{html.escape(frame.caption)}</b>'
        )
        self.encoding_view.value = (
            f'<div class="cc-box">{encoding_html(self.encoding, frame)}'
            + output_html(frame, len(self.column))
            + "</div>"
        )
        # the buttons that would lead nowhere are disabled:
        at_start: bool = self.position == 0
        at_end: bool = self.position == len(self.frames) - 1
        self.start_button.disabled = at_start
        self.back_button.disabled = at_start
        self.forward_button.disabled = at_end
        self.end_button.disabled = at_end


def scheme_options(schemes: Sequence[str]) -> tuple[tuple[str, str], ...]:
    """Returns the options of the scheme buttons.

    @param schemes: the schemes that can encode the column
    @return: a (label, scheme) pair per scheme
    """
    return tuple((SCHEME_LABELS[scheme], scheme) for scheme in schemes)
