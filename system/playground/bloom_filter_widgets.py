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

"""Widgets of the Bloom filter playground: the step view of inserts and lookups, and the view of false positives.

The step view draws inserts and lookups key by key as on the slides (p22–28); the other view shows the false-positive
rate and the optimal number of hash functions with the two charts of the slides (p29–30).
"""

from __future__ import annotations

import base64
import functools
import html
import io
import sys
from typing import Type

import ipywidgets as widgets
from matplotlib.axes import Axes
from matplotlib.figure import Figure
from matplotlib.legend import Legend

from system.indexes.bloom_filters import BloomFilter
from system.playground.bloom_filter_playground import (
    DEFINITELY_NOT,
    FALSE_POSITIVE,
    LECTURE_BITS,
    LECTURE_HASH_FUNCTIONS,
    LECTURE_INSERTS,
    LECTURE_LOOKUPS,
    MAX_HASH_FUNCTIONS,
    MAX_STEP_BITS,
    MAX_STEP_HASH_FUNCTIONS,
    MEASURED_LOOKUPS,
    SLIDE_CURVES,
    TRUE_POSITIVE,
    BloomFrame,
    Measurement,
    SlideHashIterator,
    best_whole_k,
    counted,
    curve_keys,
    false_positive_exponent,
    false_positive_rate,
    measure,
    optimal_k,
    optimal_k_curve,
    parse_keys,
    rate_curve,
    trace,
)

# the presets of the step view:
LECTURE: str = "lecture example"
OWN_KEYS: str = "own keys"

# The playground sets no text colour, so its text keeps the colour of the theme; its backgrounds are translucent
# tints, as in the other playgrounds, that show light over a light page and dark over a dark one.

# the tints of the hash functions h1 to h8, as on the slides one colour per function: the hues of the charts' palette
# in their fixed order (blue, orange, aqua, yellow, magenta, green, violet, red):
FUNCTION_COLOURS: tuple[str, ...] = (
    "rgba(42,120,214,0.45)",
    "rgba(235,104,52,0.45)",
    "rgba(27,175,122,0.45)",
    "rgba(237,161,0,0.45)",
    "rgba(232,123,164,0.45)",
    "rgba(0,131,0,0.45)",
    "rgba(98,80,214,0.45)",
    "rgba(227,73,72,0.45)",
)
# the backgrounds of the verdicts, and of an error in an input:
VERDICT_COLOURS: dict[str, str] = {
    DEFINITELY_NOT: "rgba(76,175,80,0.3)",
    TRUE_POSITIVE: "rgba(33,150,243,0.25)",
    FALSE_POSITIVE: "rgba(244,67,54,0.35)",
}
ERROR_COLOUR: str = "rgba(244,67,54,0.35)"
# the frame of the bit a step reads or sets, a grey that shows on light and dark pages, and the lines of the cells:
MARK_FRAME: str = "#808080"
LINE_COLOUR: str = "rgba(128,128,128,0.6)"
# the style of the views, shown once in a widget of its own (a style element in an HTML widget applies to the whole
# page): the box, and the two variants of each chart, of which the theme shows one (see the rule of rs-root in
# replacement_selection_widgets.py: JupyterLab and VS Code mark the theme on the body, other pages follow the system's
# colour scheme):
BOX_STYLE: str = (
    "<style>.bf-box {border:1px solid rgba(128,128,128,0.5); background:rgba(128,128,128,0.08); padding:6px; "
    "margin:6px 0; line-height:1.5} "
    ".bf-dark {display:none} "
    "@media (prefers-color-scheme: dark) {.bf-light {display:none} .bf-dark {display:inline}} "
    'body[data-jp-theme-light="true"] .bf-light, body.vscode-light .bf-light {display:inline} '
    'body[data-jp-theme-light="true"] .bf-dark, body.vscode-light .bf-dark {display:none} '
    'body[data-jp-theme-light="false"] .bf-light, body.vscode-dark .bf-light {display:none} '
    'body[data-jp-theme-light="false"] .bf-dark, body.vscode-dark .bf-dark {display:inline}</style>'
)
# the height of the caption: two lines, so that the view below it stays in place when a caption wraps:
CAPTION_HEIGHT: str = "calc(2 * var(--jp-widgets-inline-height))"


# the solid colours of the arrows of h1 to h8, the same hues as the tints:
FUNCTION_STROKES: tuple[str, ...] = (
    "#2a78d6",
    "#eb6834",
    "#1baf7a",
    "#eda100",
    "#e87ba4",
    "#008300",
    "#6250d6",
    "#e34948",
)
# the drawing of the filter, in pixels: the bits per row (all of them up to this many), the width of a bit's cell and
# the distance of two cells, the margin, the height of the key's line and of a hash value's box, the room for the
# arrows below the boxes, and the height of a row of bits with its numbers:
BITS_PER_ROW: int = 50
CELL: int = 22
PITCH: int = 24
SVG_MARGIN: int = 4
LABEL_HEIGHT: int = 22
BOX_HEIGHT: int = 26
ARROW_ROOM: int = 56
ROW_HEIGHT: int = 44
# the least room of a hash value's box, and of a character of the key's line, so that few bits under many hash
# functions still give every box room for its text:
MIN_SLOT: int = 84
LABEL_CHARACTER: int = 10


def function_index(function: int) -> int:
    """Returns the index of a hash function's colour.

    @param function: the function, 1 for h1
    @return: its index into FUNCTION_COLOURS and FUNCTION_STROKES
    """
    return (function - 1) % len(FUNCTION_COLOURS)


def cell_anchor(position: int, per_row: int) -> tuple[float, float]:
    """Returns the top left corner of a bit's cell in the drawing.

    @param position: the bit
    @param per_row: the bits per row
    @return: (x, y)
    """
    row, column = divmod(position, per_row)
    top: float = LABEL_HEIGHT + BOX_HEIGHT + ARROW_ROOM + row * ROW_HEIGHT
    return SVG_MARGIN + column * PITCH, top


def filter_svg(frame: BloomFrame, bits: int, hash_functions: int) -> str:
    """Draws a step as on the slides: the key on top, below it its k hash values side by side, an arrow from each
    value to its bit, and the rows of bits, a bit that is 1 in the colour of the function (or functions) that set it.

    @param frame: the step
    @param bits: M
    @param hash_functions: k
    @return: an SVG element that scales down to the width of the page
    """
    per_row: int = min(bits, BITS_PER_ROW)
    rows: int = -(-bits // per_row)
    # as wide as the rows of bits, the k boxes of the hash values or the key's line, whichever is widest:
    label: str = (
        ""
        if frame.key is None
        else f"{'insert' if frame.inserting else 'lookup'}({frame.key})"
    )
    width: int = 2 * SVG_MARGIN + max(
        per_row * PITCH, hash_functions * MIN_SLOT, len(label) * LABEL_CHARACTER
    )
    height: int = LABEL_HEIGHT + BOX_HEIGHT + ARROW_ROOM + rows * ROW_HEIGHT
    parts: list[str] = []
    # the arrowheads, one per colour:
    parts.append(
        "<defs>"
        + "".join(
            f'<marker id="bf-arrow-{i}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
            f'orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="{colour}"/></marker>'
            for i, colour in enumerate(FUNCTION_STROKES)
        )
        + "</defs>"
    )
    # the key, and its hash values side by side, each with an arrow to its bit; a lookup's values after its first 0
    # are not computed:
    if frame.key is not None:
        parts.append(
            f'<text x="{width / 2}" y="{LABEL_HEIGHT - 6}" text-anchor="middle" fill="currentColor" '
            f'font-weight="bold">{label}</text>'
        )
        slot: float = (width - 2 * SVG_MARGIN) / hash_functions
        box_width: float = min(120.0, slot - 8)
        for number in range(hash_functions):
            centre: float = SVG_MARGIN + (number + 0.5) * slot
            top: float = LABEL_HEIGHT
            colour: int = function_index(number + 1)
            if number < len(frame.positions):
                position: int = frame.positions[number]
                parts.append(
                    f'<rect x="{centre - box_width / 2}" y="{top}" width="{box_width}" height="{BOX_HEIGHT}" '
                    f'rx="4" fill="{FUNCTION_COLOURS[colour]}" stroke="{FUNCTION_STROKES[colour]}"/>'
                    f'<text x="{centre}" y="{top + 18}" text-anchor="middle" fill="currentColor" '
                    f'font-family="monospace">h{number + 1} = {position}</text>'
                )
                x, y = cell_anchor(position, per_row)
                parts.append(
                    f'<line x1="{centre}" y1="{top + BOX_HEIGHT}" x2="{x + CELL / 2}" y2="{y - 2}" '
                    f'stroke="{FUNCTION_STROKES[colour]}" stroke-width="2" marker-end="url(#bf-arrow-{colour})"/>'
                )
            else:
                parts.append(
                    f'<rect x="{centre - box_width / 2}" y="{top}" width="{box_width}" height="{BOX_HEIGHT}" '
                    f'rx="4" fill="none" stroke="{MARK_FRAME}" stroke-dasharray="4 3"/>'
                    f'<text x="{centre}" y="{top + 18}" text-anchor="middle" fill="currentColor" opacity="0.6" '
                    f'font-family="monospace">h{number + 1} = –</text>'
                )
    # the bits, each with its number below it; a bit that is 1 is filled with the tints of the functions that set
    # it, side by side, and the bits of the step are framed:
    marked: set[int] = set(frame.positions)
    for position, setters in enumerate(frame.setters):
        x, y = cell_anchor(position, per_row)
        functions: list[int] = list(dict.fromkeys(s.function for s in setters))
        title: str = html.escape(", ".join(f"h{s.function}({s.key})" for s in setters))
        parts.append(f"<g><title>{title or 'bit ' + str(position)}</title>")
        for slice_number, function in enumerate(functions):
            slice_width: float = CELL / len(functions)
            parts.append(
                f'<rect x="{x + slice_number * slice_width}" y="{y}" width="{slice_width}" height="{CELL}" '
                f'fill="{FUNCTION_COLOURS[function_index(function)]}"/>'
            )
        frame_width: float = 3 if position in marked else 1
        frame_colour: str = MARK_FRAME if position in marked else LINE_COLOUR
        parts.append(
            f'<rect x="{x}" y="{y}" width="{CELL}" height="{CELL}" fill="none" stroke="{frame_colour}" '
            f'stroke-width="{frame_width}"/>'
            f'<text x="{x + CELL / 2}" y="{y + 16}" text-anchor="middle" fill="currentColor" '
            f'font-family="monospace" font-size="13">{int(bool(setters))}</text>'
            f'<text x="{x + CELL / 2}" y="{y + CELL + 12}" text-anchor="middle" fill="currentColor" opacity="0.7" '
            f'font-size="9">{position}</text></g>'
        )
    return (
        f'<svg viewBox="0 0 {width} {height}" width="{width}" style="max-width:100%; height:auto" '
        f'role="img" aria-label="Bloom filter of {counted(bits, "bit")}">{"".join(parts)}</svg>'
    )


def computations_html(
    frame: BloomFrame, bits: int, hash_iterator_type: Type[BloomFilter.HashIterator]
) -> str:
    """Returns how the step's hash values are computed by the universal hash functions; the slides' values are made
    up, so the lecture's example shows none.

    @param frame: the step
    @param bits: M
    @param hash_iterator_type: the hash functions
    @return: one line per hash value computed, empty for the slides' values and at the start
    """
    if hash_iterator_type is SlideHashIterator or frame.key is None:
        return ""
    prime: int = BloomFilter.UniversalHashIterator.PRIME
    lines: list[str] = []
    for number, position in enumerate(frame.positions):
        a, b = BloomFilter.UniversalHashIterator.coefficients(number)
        inner: int = (a * frame.key + b) % prime
        lines.append(
            f'<span style="background:{FUNCTION_COLOURS[function_index(number + 1)]}; padding:0 4px">'
            f"h{number + 1}({frame.key})</span> = (({a} · {frame.key} + {b}) mod {prime}) mod {bits} "
            f"= {inner} mod {bits} = {position}"
        )
    return (
        '<div style="font-family:monospace; font-size:0.85em">'
        + "<br>".join(lines)
        + "</div>"
    )


def grouped(number: int) -> str:
    """Returns a whole number with its digits in groups of three, as the notebook writes them: 100 000.

    @param number: the number
    @return: the digits, a narrow space between the groups
    """
    return f"{number:,}".replace(",", "\u202f")


def rate_html(bits: int, keys: int, hash_functions: int) -> str:
    """Returns the probability of a false positive as the view writes it: with six significant digits, or, if it is
    too small for a normal floating-point number (below about 10^-308), as a power of ten.

    @param bits: M
    @param keys: n
    @param hash_functions: k
    @return: e.g. ``0.00819372`` or ``about 10<sup>−400</sup>``
    """
    rate: float = false_positive_rate(bits, keys, hash_functions)
    # a rate below the smallest normal floating-point number has lost its digits:
    if rate >= sys.float_info.min:
        return f"{rate:.6g}"
    exponent: int = round(false_positive_exponent(bits, keys, hash_functions))
    return f"about 10<sup>{exponent}</sup>".replace("-", "−")


def error_html(message: str) -> str:
    """Returns an error message on a red tint.

    @param message: the message
    @return: HTML, the message escaped
    """
    return f'<div style="background:{ERROR_COLOUR}; padding:2px 6px">{html.escape(message)}</div>'


class BloomFilterPlayground:  # pylint: disable=too-many-instance-attributes
    """The step view: the preset, M, k and the keys, the stepper and the drawing of the filter; :attr:`widget` is
    what the notebook shows."""

    def __init__(self) -> None:
        """Builds the widgets with the lecture's example, at its start."""
        # set while the playground sets its own inputs, whose observers would otherwise trace them one by one:
        self.refreshing: bool = False
        # the preset, M, k and the keys inserted and looked up:
        self.preset = widgets.ToggleButtons(
            options=[LECTURE, OWN_KEYS], value=LECTURE, style={"button_width": "auto"}
        )
        self.bits = widgets.BoundedIntText(
            value=LECTURE_BITS,
            min=1,
            max=MAX_STEP_BITS,
            description="M",
            layout=widgets.Layout(width="160px"),
        )
        self.hash_functions = widgets.BoundedIntText(
            value=LECTURE_HASH_FUNCTIONS,
            min=1,
            max=MAX_STEP_HASH_FUNCTIONS,
            description="k",
            layout=widgets.Layout(width="160px"),
        )
        self.inserts = widgets.Text(
            value=", ".join(map(str, LECTURE_INSERTS)),
            description="insert",
            continuous_update=False,
            layout=widgets.Layout(width="95%"),
        )
        self.lookups = widgets.Text(
            value=", ".join(map(str, LECTURE_LOOKUPS)),
            description="look up",
            continuous_update=False,
            layout=widgets.Layout(width="95%"),
        )
        # the error of the keys, the stepper, its caption and the drawing; the variation selector U+FE0E draws ⏮ and
        # ⏭ as text, like ◀ and ▶, not as coloured emoji:
        self.error = widgets.HTML()
        self.start_button = widgets.Button(description="⏮︎ start")
        self.back_button = widgets.Button(description="◀ back")
        self.forward_button = widgets.Button(description="forward ▶")
        self.end_button = widgets.Button(description="end ⏭︎")
        self.step_label = widgets.Label()
        self.caption = widgets.HTML(
            layout=widgets.Layout(height=CAPTION_HEIGHT, overflow="auto")
        )
        self.view = widgets.HTML()
        # the trace shown, its M, k and hash functions, and the step shown:
        self.trace_bits: int = LECTURE_BITS
        self.trace_hash_functions: int = LECTURE_HASH_FUNCTIONS
        self.hash_iterator_type: Type[BloomFilter.HashIterator] = SlideHashIterator
        self.frames: tuple[BloomFrame, ...] = ()
        self.position: int = 0
        # the observers of the inputs and the buttons:
        self.preset.observe(lambda _: self.preset_changed(), names="value")
        for control in (self.bits, self.hash_functions, self.inserts, self.lookups):
            control.observe(lambda _: self.input_changed(), names="value")
        self.start_button.on_click(lambda _: self.go(0))
        self.back_button.on_click(lambda _: self.go(self.position - 1))
        self.forward_button.on_click(lambda _: self.go(self.position + 1))
        self.end_button.on_click(lambda _: self.go(len(self.frames) - 1))
        # the inputs and the stepper above the drawing they change:
        self.widget = widgets.VBox(
            [
                widgets.HTML(BOX_STYLE),
                self.preset,
                widgets.HBox([self.bits, self.hash_functions]),
                self.inserts,
                self.lookups,
                self.error,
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
            ]
        )
        self.preset_changed()

    def preset_changed(self) -> None:
        """Shows the lecture's example with its inputs fixed, or enables the inputs for own keys."""
        lecture: bool = self.preset.value == LECTURE
        if lecture:
            self.refreshing = True
            try:
                self.bits.value = LECTURE_BITS
                self.hash_functions.value = LECTURE_HASH_FUNCTIONS
                self.inserts.value = ", ".join(map(str, LECTURE_INSERTS))
                self.lookups.value = ", ".join(map(str, LECTURE_LOOKUPS))
            finally:
                self.refreshing = False
        for control in (self.bits, self.hash_functions, self.inserts, self.lookups):
            control.disabled = lecture
        self.input_changed()

    def input_changed(self) -> None:
        """Traces the inputs if they are valid, else shows what is wrong and keeps the last trace."""
        if self.refreshing:
            return
        try:
            inserts: tuple[int, ...] = parse_keys(self.inserts.value)
            lookups: tuple[int, ...] = parse_keys(self.lookups.value)
        except ValueError as error:
            self.error.value = error_html(str(error))
            return
        self.error.value = ""
        self.hash_iterator_type = (
            SlideHashIterator
            if self.preset.value == LECTURE
            else BloomFilter.UniversalHashIterator
        )
        self.trace_bits = self.bits.value
        self.trace_hash_functions = self.hash_functions.value
        self.frames = trace(
            self.trace_bits,
            self.trace_hash_functions,
            inserts,
            lookups,
            self.hash_iterator_type,
        )
        self.go(0)

    def go(self, position: int) -> None:
        """Shows a step and enables the buttons that lead somewhere from it.

        @param position: the step's position, from 0
        """
        self.position = max(0, min(position, len(self.frames) - 1))
        frame: BloomFrame = self.frames[self.position]
        self.step_label.value = f"step {self.position + 1} of {len(self.frames)}"
        # the caption with the verdict of a lookup, and the drawing with the computations and the counters:
        verdict: str = (
            f' <span style="background:{VERDICT_COLOURS[frame.verdict]}; padding:0 6px">{frame.verdict}</span>'
            if frame.verdict
            else ""
        )
        self.caption.value = f"<b>{html.escape(frame.caption)}</b>{verdict}"
        self.view.value = (
            f'<div class="bf-box">{filter_svg(frame, self.trace_bits, self.trace_hash_functions)}'
            + computations_html(frame, self.trace_bits, self.hash_iterator_type)
            + f"<div>hash values computed: <b>{frame.hashes}</b> · bits read by lookups: <b>{frame.bits_read}</b>"
            "</div></div>"
        )
        # the buttons that would lead nowhere are disabled:
        at_start: bool = self.position == 0
        at_end: bool = self.position == len(self.frames) - 1
        self.start_button.disabled = at_start
        self.back_button.disabled = at_start
        self.forward_button.disabled = at_end
        self.end_button.disabled = at_end


# the colours of the charts by theme, from the reference palette of the charts: the surface, the ink of the title and
# the markers, the secondary ink of labels and ticks, the muted axes and the hairline grid:
CHART_THEMES: dict[str, dict[str, str]] = {
    "light": {
        "surface": "#fcfcfb",
        "ink": "#0b0b0b",
        "secondary": "#52514e",
        "muted": "#898781",
        "grid": "#e1e0d9",
    },
    "dark": {
        "surface": "#1a1a19",
        "ink": "#f0efec",
        "secondary": "#c3c2b7",
        "muted": "#898781",
        "grid": "#2c2c2a",
    },
}
# the colours of the curves of k = 1, 2, 3, 4, 6 by theme, the palette's first five hues in its fixed order:
SERIES_COLOURS: dict[str, tuple[str, ...]] = {
    "light": ("#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4"),
    "dark": ("#3987e5", "#d95926", "#199e70", "#c98500", "#d55181"),
}
# the lowest rate the chart of p29 shows, as on the slide:
LOWEST_RATE: float = 1e-6


def styled_axes(figure: Figure, theme: str) -> Axes:
    """Returns the axes of a chart with the theme's surface, recessive axes and a hairline grid.

    @param figure: the chart
    @param theme: "light" or "dark"
    @return: the axes
    """
    colours: dict[str, str] = CHART_THEMES[theme]
    # the surface behind the figure and the axes:
    figure.set_facecolor(colours["surface"])
    axes: Axes = figure.add_subplot()
    axes.set_facecolor(colours["surface"])
    # recessive axes: no frame on top and right, muted lines, secondary ink for ticks and labels, a hairline grid:
    for side in ("top", "right"):
        axes.spines[side].set_visible(False)
    for side in ("bottom", "left"):
        axes.spines[side].set_color(colours["muted"])
    axes.tick_params(colors=colours["secondary"], which="both")
    axes.grid(True, color=colours["grid"], linewidth=0.6)
    axes.xaxis.label.set_color(colours["secondary"])
    axes.yaxis.label.set_color(colours["secondary"])
    return axes


def png(figure: Figure) -> bytes:
    """Returns a chart as PNG.

    @param figure: the chart
    @return: the PNG's bytes
    """
    buffer: io.BytesIO = io.BytesIO()
    figure.savefig(
        buffer, format="png", facecolor=figure.get_facecolor(), bbox_inches="tight"
    )
    return buffer.getvalue()


def rate_figure(
    bits: int, keys: int, hash_functions: int, measured: float | None, theme: str
) -> Figure:
    """Draws the chart of p29: the false-positive rate over n for k = 1, 2, 3, 4, 6 and the k chosen, with the point
    of the n chosen (unless its rate is too small for a normal floating-point number, below about 10^-308) and, if
    measured and above 0, the measured rate. The rate axis starts at 10^-6, as on the slide, or lower if a point lies
    below it.

    @param bits: M
    @param keys: the n chosen
    @param hash_functions: the k chosen
    @param measured: the measured rate, or None
    @param theme: "light" or "dark"
    @return: the chart
    """
    colours: dict[str, str] = CHART_THEMES[theme]
    figure: Figure = Figure(figsize=(5.2, 3.4), dpi=100)
    axes: Axes = styled_axes(figure, theme)
    xs: tuple[float, ...] = curve_keys(bits, keys)
    # the slide's curves, the one of the k chosen wider, and a dashed curve for a k the slide does not draw:
    for k, colour in zip(SLIDE_CURVES, SERIES_COLOURS[theme]):
        width: float = 3.0 if k == hash_functions else 1.6
        axes.plot(
            xs, rate_curve(bits, xs, k), color=colour, linewidth=width, label=f"k = {k}"
        )
    if hash_functions not in SLIDE_CURVES:
        axes.plot(
            xs,
            rate_curve(bits, xs, hash_functions),
            color=colours["ink"],
            linewidth=2.0,
            linestyle="--",
            label=f"k = {hash_functions}",
        )
    # the point of the n and k chosen (if its rate is not too small for a floating-point number), and the measured
    # rate:
    chosen: float = false_positive_rate(bits, keys, hash_functions)
    if chosen >= sys.float_info.min:
        axes.plot(
            [keys],
            [chosen],
            marker="o",
            markersize=8,
            color=colours["ink"],
            markeredgecolor=colours["surface"],
            linestyle="none",
            label="n chosen (formula)",
        )
    if measured:
        axes.plot(
            [keys],
            [measured],
            marker="D",
            markersize=8,
            color=colours["surface"],
            markeredgecolor=colours["ink"],
            markeredgewidth=2,
            linestyle="none",
            label="measured",
        )
    # logarithmic axes; the rate axis reaches below the lowest point drawn:
    axes.set_xscale("log")
    axes.set_yscale("log")
    points: list[float] = [
        point for point in (chosen, measured) if point and point >= sys.float_info.min
    ]
    axes.set_ylim(min([LOWEST_RATE] + [point / 2 for point in points]), 1.5)
    axes.set_xlabel("n (keys inserted)")
    axes.set_ylabel("p (false-positive rate)")
    legend: Legend = axes.legend(loc="upper left", fontsize=8, frameon=False)
    for text in legend.get_texts():
        text.set_color(colours["secondary"])
    axes.set_title(f"M = {grouped(bits)} bits", color=colours["ink"], fontsize=10)
    return figure


def optimal_figure(bits: int, keys: int, theme: str) -> Figure:
    """Draws the chart of p30: the optimal k over n, with the point of the n chosen.

    @param bits: M
    @param keys: the n chosen
    @param theme: "light" or "dark"
    @return: the chart
    """
    colours: dict[str, str] = CHART_THEMES[theme]
    figure: Figure = Figure(figsize=(5.2, 3.4), dpi=100)
    axes: Axes = styled_axes(figure, theme)
    # the curve of the optimal k, and the point of the n chosen:
    xs: tuple[float, ...] = curve_keys(bits, keys)
    axes.plot(
        xs, optimal_k_curve(bits, xs), color=SERIES_COLOURS[theme][0], linewidth=2.0
    )
    axes.plot(
        [keys],
        [optimal_k(bits, keys)],
        marker="o",
        markersize=8,
        color=colours["ink"],
        markeredgecolor=colours["surface"],
        linestyle="none",
    )
    # a logarithmic n axis, as on the slide:
    axes.set_xscale("log")
    axes.set_xlabel("n (keys inserted)")
    axes.set_ylabel("optimal k = (M/n) · ln 2")
    axes.set_title(f"M = {grouped(bits)} bits", color=colours["ink"], fontsize=10)
    return figure


# a chart is drawn again only for inputs it was not drawn for lately: the chart of the optimal k not when only k or the
# seed changes, the rate chart not when only the seed changes:
@functools.lru_cache(maxsize=16)
def rate_chart(
    bits: int, keys: int, hash_functions: int, measured: float | None, theme: str
) -> bytes:
    """Returns the chart of p29 as PNG; see :func:`rate_figure`."""
    return png(rate_figure(bits, keys, hash_functions, measured, theme))


@functools.lru_cache(maxsize=16)
def optimal_chart(bits: int, keys: int, theme: str) -> bytes:
    """Returns the chart of p30 as PNG; see :func:`optimal_figure`."""
    return png(optimal_figure(bits, keys, theme))


def chart_html(light: bytes, dark: bytes, alt: str) -> str:
    """Returns a chart in both variants; the theme shows one of them.

    @param light: the PNG for light pages
    @param dark: the PNG for dark pages
    @param alt: the text of the chart for screen readers
    @return: two img elements
    """
    return "".join(
        f'<img class="bf-{theme}" alt="{html.escape(alt, quote=True)}" '
        f'src="data:image/png;base64,{base64.b64encode(data).decode("ascii")}">'
        for theme, data in (("light", light), ("dark", dark))
    )


class FalsePositivePlayground:  # pylint: disable=too-many-instance-attributes
    """The view of the false-positive rate: M, n and k, the optimal k, a measurement and the two charts;
    :attr:`widget` is what the notebook shows."""

    def __init__(self) -> None:
        """Builds the widgets with the slides' M = 100 000 bits, n = 10 000 keys and the best whole k for them, 7."""
        # M, n, k and the seed of a measurement:
        self.bits = widgets.BoundedIntText(
            value=100_000,
            min=1,
            max=1_000_000,
            description="M",
            layout=widgets.Layout(width="200px"),
        )
        self.keys = widgets.BoundedIntText(
            value=10_000,
            min=1,
            max=100_000,
            description="n",
            layout=widgets.Layout(width="200px"),
        )
        self.hash_functions = widgets.BoundedIntText(
            value=7,
            min=1,
            max=MAX_HASH_FUNCTIONS,
            description="k",
            layout=widgets.Layout(width="160px"),
        )
        self.seed = widgets.BoundedIntText(
            value=1,
            min=0,
            max=999_999,
            description="seed",
            layout=widgets.Layout(width="160px"),
        )
        # the buttons, the numbers of the formula, the measurement and the charts:
        self.optimal_button = widgets.Button(description="optimal k")
        self.measure_button = widgets.Button(description="measure")
        self.numbers = widgets.HTML()
        self.measured = widgets.HTML()
        self.charts = widgets.HTML()
        self.measurement: Measurement | None = None
        # every input makes the measurement stale and shows the numbers and the charts again (a chart whose inputs did
        # not change comes from the cache):
        for control in (self.bits, self.keys, self.hash_functions, self.seed):
            control.observe(lambda _: self.inputs_changed(), names="value")
        self.optimal_button.on_click(lambda _: self.use_optimal_k())
        self.measure_button.on_click(lambda _: self.run_measurement())
        # the inputs and the buttons above the numbers, the measurement and the charts they change:
        self.widget = widgets.VBox(
            [
                widgets.HTML(BOX_STYLE),
                widgets.HBox(
                    [self.bits, self.keys, self.hash_functions, self.optimal_button]
                ),
                widgets.HBox([self.seed, self.measure_button]),
                self.numbers,
                self.measured,
                self.charts,
            ]
        )
        self.inputs_changed()

    def clear_measurement(self) -> None:
        """Forgets the measurement, which no longer fits the inputs."""
        self.measurement = None
        self.measured.value = ""

    def inputs_changed(self) -> None:
        """Shows the numbers and the charts of the inputs, without a measurement."""
        self.clear_measurement()
        self.show()

    def use_optimal_k(self) -> None:
        """Sets k to the best whole number of hash functions."""
        self.hash_functions.value = best_whole_k(self.bits.value, self.keys.value)

    def run_measurement(self) -> None:
        """Measures the false-positive rate of the inputs and shows it."""
        # the measurement, with the button disabled while it runs:
        self.measure_button.disabled = True
        self.measured.value = "measuring …"
        try:
            self.measurement = measure(
                self.bits.value,
                self.keys.value,
                self.hash_functions.value,
                self.seed.value,
            )
        finally:
            self.measure_button.disabled = False
        # a measurement above the limit does not run:
        if self.measurement is None:
            self.measured.value = (
                "This measurement would compute too many hash values to run here; "
                "the formula still holds."
            )
            return
        # the measured rate, or its bound if no lookup was a false positive:
        measurement: Measurement = self.measurement
        rate_text: str = (
            f"{measurement.rate:.5f}"
            if measurement.false_positives
            else f"below 1 in {grouped(MEASURED_LOOKUPS)}"
        )
        # the share of bits that are 1: a key never inserted finds all k of its bits set with a probability of about the
        # share's k-th power:
        share: float = measurement.set_bits / self.bits.value
        self.measured.value = (
            '<div class="bf-box">measured: '
            f"<b>{grouped(measurement.false_positives)} of {grouped(measurement.lookups)}</b> "
            f'lookups of keys never inserted answered "maybe" ({rate_text}). After the inserts '
            f"{grouped(measurement.set_bits)} of {grouped(self.bits.value)} bits are 1, so a key never inserted "
            f"finds all k of its bits set with a probability of about ({share:.4f})<sup>k</sup> = "
            f"{share ** self.hash_functions.value:.5f}.</div>"
        )
        self.show()

    def show(self) -> None:
        """Shows the formula's rate, the optimal k and the charts."""
        bits: int = self.bits.value
        keys: int = self.keys.value
        k: int = self.hash_functions.value
        best: float = optimal_k(bits, keys)
        whole: int = best_whole_k(bits, keys)
        # above the largest k offered, the best whole k is that largest one:
        best_text: str = (
            f"the best whole k up to {MAX_HASH_FUNCTIONS} is {whole}"
            if best > MAX_HASH_FUNCTIONS
            else f"the best whole k is {whole}"
        )
        self.numbers.value = (
            f'<div class="bf-box">p = (1 − e<sup>−kn/M</sup>)<sup>k</sup> = '
            f"<b>{rate_html(bits, keys, k)}</b> for k = {k}; optimal k = (M/n) · ln 2 = "
            f"<b>{best:.1f}</b>, {best_text} (p = {rate_html(bits, keys, whole)})</div>"
        )
        # the charts, each in a light and a dark variant:
        measured: float | None = self.measurement.rate if self.measurement else None
        self.charts.value = chart_html(
            rate_chart(bits, keys, k, measured, "light"),
            rate_chart(bits, keys, k, measured, "dark"),
            "false-positive rate over n",
        ) + chart_html(
            optimal_chart(bits, keys, "light"),
            optimal_chart(bits, keys, "dark"),
            "optimal k over n",
        )
