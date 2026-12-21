#!/usr/bin/env python3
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

"""Records a short session of the SQL shell (``system/shell.py``) as an animated SVG for the README.

Usage (macOS or Linux, from the repository root; standard library only)::

    uv run python tools/record_shell_demo.py                  # writes docs/images/sql-shell.svg
    uv run python tools/record_shell_demo.py /tmp/demo.svg

The tool starts the real shell, ``python -m system.shell --shop``, in a pseudo-terminal of :data:`COLUMNS` ×
:data:`ROWS` with 24-bit colours, types the statements of :data:`SESSION` key by key and reads what the shell writes
back. A small terminal emulator (:class:`Terminal`) turns the output into screens, and :func:`render_svg` turns the
screens into one SVG whose CSS animation shows each line while it is on the screen and scrolls like a terminal. GitLab
and GitHub show such an SVG in a README like a picture; it loops.

The time line is not the wall clock but a logical clock: each key takes :data:`KEY_SECONDS`, the frames of the banner
:data:`~system.shell.FRAME_SECONDS`, each output line :data:`LINE_SECONDS`, and a statement is followed by its pause,
however long the shell took to answer. So recording again gives the same file unless the shell's output changed.
Re-record after a change of the shell's banner, prompt, intro or result format, and look at the film before committing
it. The session uses the shop sample tables (:mod:`system.datasets.shop`), never TPC-H, whose data must not be part of
the repository.
"""

from __future__ import annotations

import argparse
import codecs
import html
import os
import random
import re
import select
import struct
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT: Path = Path(__file__).resolve().parents[1]
#: where the film goes by default, shown by README.md:
DEFAULT_OUT: Path = REPO_ROOT / "docs" / "images" / "sql-shell.svg"

#: the size of the terminal in characters:
COLUMNS: int = 100
ROWS: int = 30

#: the logical seconds of one typed key, on average; the keys vary a little around it, as a person types:
KEY_SECONDS: float = 0.022
#: the logical seconds between two lines of output, so that long output scrolls visibly:
LINE_SECONDS: float = 0.02
#: the logical seconds of one frame of the banner (the same as in the shell):
FRAME_SECONDS: float = 0.035
#: how long the last screen stays before the film starts again:
HOLD_SECONDS: float = 3.0

#: the command line shown, typed at a shell prompt, before the SQL shell starts:
COMMAND_LINE: str = "uv run python -m system.shell --shop"
#: the prompt of that shell:
OUTER_PROMPT: str = "$ "
#: the prompts of the SQL shell, after which it waits for a line:
PROMPTS: tuple[str, ...] = ("explaindb> ", "      ...> ")


@dataclass(frozen=True)
class Step:
    """One line typed into the SQL shell, followed by Enter, and the logical seconds the film then waits; optionally
    also a wait in the middle of the output, before the first line that starts with a text.
    """

    line: str
    pause: float
    hold_at: str | None = None
    hold: float = 0.0


#: the session of the film: the tables, a join with GROUP BY, EXPLAIN, then the compiled engine with Bloom filters:
SESSION: tuple[Step, ...] = (
    Step(".tables", 1.2),
    Step("SELECT n.name AS nation, count(*) AS orders, sum(o.total) AS revenue", 0.2),
    Step("FROM nation n, customer c, orders o", 0.2),
    Step("WHERE n.id = c.nation_id AND c.id = o.customer_id", 0.2),
    Step("GROUP BY n.name ORDER BY revenue DESC;", 2.5),
    Step(
        "EXPLAIN SELECT c.name, o.total FROM customer c, orders o "
        "WHERE c.id = o.customer_id;",
        1.5,
        # the query graph fits into the window, the plan's JSON scrolls on:
        hold_at="plan:",
        hold=2.5,
    ),
    Step(".engine compiled", 0.4),
    Step(".bloom on", 0.4),
    Step("SELECT c.name, o.total FROM customer c, orders o", 0.2),
    Step("WHERE c.id = o.customer_id ORDER BY o.total DESC LIMIT 3;", 1.0),
)

# ---------------------------------------------------------------------------------------------------------------
# the terminal emulator

RGB = tuple[int, int, int]

#: the colours of the window: background, text, title bar and its text:
BACKGROUND: RGB = (24, 24, 32)
FOREGROUND: RGB = (220, 220, 220)
TITLE_BAR: RGB = (48, 48, 60)
#: the 16 colours of ``ESC[30–37m`` and ``ESC[90–97m``, as in xterm:
ANSI_COLOURS: tuple[RGB, ...] = (
    (0, 0, 0),
    (205, 49, 49),
    (13, 188, 121),
    (229, 229, 16),
    (36, 114, 200),
    (188, 63, 188),
    (17, 168, 205),
    (229, 229, 229),
    (102, 102, 102),
    (241, 76, 76),
    (35, 209, 139),
    (245, 245, 67),
    (59, 142, 234),
    (214, 112, 214),
    (41, 184, 219),
    (255, 255, 255),
)


def colour_256(number: int) -> RGB:
    """The colour of a number of the 256-colour palette, as in xterm.

    @param number: 0 to 255
    @return: the colour
    """
    if number < 16:
        return ANSI_COLOURS[number]
    if number < 232:
        red, green, blue = (
            (number - 16) // 36,
            (number - 16) // 6 % 6,
            (number - 16) % 6,
        )
        return (
            0 if red == 0 else 55 + 40 * red,
            0 if green == 0 else 55 + 40 * green,
            0 if blue == 0 else 55 + 40 * blue,
        )
    grey: int = 8 + 10 * (number - 232)
    return (grey, grey, grey)


@dataclass(frozen=True)
class Style:
    """How a character is drawn: its colour (None for the default), bold and dim."""

    colour: RGB | None = None
    bold: bool = False
    dim: bool = False


#: one character on the screen and its style:
Cell = tuple[str, Style]
#: a line of the screen, without trailing blanks:
Line = tuple[Cell, ...]

PLAIN: Style = Style()


@dataclass(frozen=True)
class Screen:
    """What the terminal shows at one moment: all lines written so far (the scrollback, too), the first line in the
    window, and the cursor (line and column), or None while it is hidden."""

    lines: tuple[Line, ...]
    top: int
    cursor: tuple[int, int] | None


@dataclass
class Terminal:
    """A small terminal emulator for the output of the shell: text, line feeds, colours and the cursor movements of the
    banner and of ``readline``; other escape sequences are read and ignored.

    The lines are kept from the first one on: the window shows the last :attr:`rows` of them, as a terminal that
    scrolls. A line wraps at :attr:`columns`.
    """

    columns: int = COLUMNS
    rows: int = ROWS
    lines: list[list[Cell]] = field(default_factory=lambda: [[]])
    row: int = 0
    column: int = 0
    style: Style = PLAIN
    cursor_visible: bool = True
    saved: tuple[int, int] = (0, 0)
    # the start of an escape sequence that the last text ended in, completed by the next text:
    _pending: str = ""

    @property
    def top(self) -> int:
        """The first line in the window."""
        return max(0, len(self.lines) - self.rows)

    def screen(self) -> Screen:
        """What the terminal shows now.

        @return: the lines without trailing blanks, the first line in the window and the cursor
        """
        lines: tuple[Line, ...] = tuple(
            tuple(_without_trailing_blanks(line)) for line in self.lines
        )
        return Screen(
            lines, self.top, (self.row, self.column) if self.cursor_visible else None
        )

    def feed(self, text: str) -> None:
        """Writes text to the terminal, escape sequences included.

        @param text: the text; an escape sequence cut off at its end is completed by the next call
        """
        text = self._pending + text
        self._pending = ""
        index: int = 0
        while index < len(text):
            char: str = text[index]
            if char == "\x1b":
                end: int | None = self._escape(text, index)
                if end is None:
                    self._pending = text[index:]
                    return
                index = end
                continue
            if char == "\n":
                self._line_feed()
            elif char == "\r":
                self.column = 0
            elif char == "\b":
                self.column = max(0, self.column - 1)
            elif char == "\a":
                pass
            elif char >= " ":
                self._put(char)
            index += 1

    def _put(self, char: str) -> None:
        """Writes one character at the cursor and moves it on, to the next line at the right margin.

        @param char: the character
        """
        if self.column >= self.columns:
            self._line_feed()
            self.column = 0
        line: list[Cell] = self.lines[self.row]
        while len(line) < self.column:
            line.append((" ", PLAIN))
        cell: Cell = (char, self.style)
        if self.column < len(line):
            line[self.column] = cell
        else:
            line.append(cell)
        self.column += 1

    def _line_feed(self) -> None:
        """Moves the cursor down a line, adding a line (and so scrolling) below the last."""
        self.row += 1
        if self.row == len(self.lines):
            self.lines.append([])

    def _escape(self, text: str, start: int) -> int | None:
        """Runs the escape sequence at a position.

        @param text: the text
        @param start: the position of its ``ESC``
        @return: the position after the sequence, or None if the text ends inside it
        """
        if start + 1 >= len(text):
            return None
        kind: str = text[start + 1]
        if kind == "[":
            index: int = start + 2
            while index < len(text) and not "\x40" <= text[index] <= "\x7e":
                index += 1
            if index >= len(text):
                return None
            self._control(text[start + 2 : index], text[index])
            return index + 1
        if kind == "]":
            # an operating system command, e.g. the window title, ends with BEL or ESC \:
            for terminator in ("\a", "\x1b\\"):
                end: int = text.find(terminator, start + 2)
                if end >= 0:
                    return end + len(terminator)
            return None
        if kind == "7":
            self.saved = (self.row, self.column)
        elif kind == "8":
            self.row, self.column = self.saved
        return start + 2

    def _control(self, parameters: str, final: str) -> None:
        """Runs a control sequence ``ESC [ parameters final``.

        @param parameters: the text between ``ESC [`` and the final character
        @param final: the final character
        """
        if parameters.startswith("?"):
            if parameters == "?25" and final in "hl":
                self.cursor_visible = final == "h"
            return
        numbers: list[int] = [
            int(part) if part else 0 for part in parameters.split(";")
        ]
        count: int = max(numbers[0], 1)
        if final == "m":
            self._select_style(numbers)
        elif final == "A":
            self.row = max(self.top, self.row - count)
        elif final == "B":
            self.row = min(len(self.lines) - 1, self.row + count)
        elif final == "C":
            self.column = min(self.columns - 1, self.column + count)
        elif final == "D":
            self.column = max(0, self.column - count)
        elif final == "G":
            self.column = min(self.columns - 1, count - 1)
        elif final == "K":
            line: list[Cell] = self.lines[self.row]
            if numbers[0] == 0:
                del line[self.column :]
            elif numbers[0] == 1:
                line[: self.column] = [(" ", PLAIN)] * min(self.column, len(line))
            else:
                line.clear()
        elif final == "J" and numbers[0] == 0:
            del self.lines[self.row][self.column :]
            del self.lines[self.row + 1 :]

    def _select_style(self, numbers: list[int]) -> None:
        """Changes the style by the numbers of ``ESC [ … m``.

        @param numbers: the numbers, e.g. ``[38, 2, 255, 0, 0]`` for red text
        """
        index: int = 0
        while index < len(numbers):
            number: int = numbers[index]
            if number == 0:
                self.style = PLAIN
            elif number == 1:
                self.style = Style(self.style.colour, True, self.style.dim)
            elif number == 2:
                self.style = Style(self.style.colour, self.style.bold, True)
            elif number == 22:
                self.style = Style(self.style.colour)
            elif 30 <= number <= 37 or 90 <= number <= 97:
                colour: RGB = ANSI_COLOURS[number - 30 if number < 90 else number - 82]
                self.style = Style(colour, self.style.bold, self.style.dim)
            elif number == 39:
                self.style = Style(None, self.style.bold, self.style.dim)
            elif number == 38 and numbers[index + 1 : index + 2] == [2]:
                rgb: list[int] = numbers[index + 2 : index + 5]
                self.style = Style(
                    (rgb[0], rgb[1], rgb[2]), self.style.bold, self.style.dim
                )
                index += 4
            elif number == 38 and numbers[index + 1 : index + 2] == [5]:
                self.style = Style(
                    colour_256(numbers[index + 2]), self.style.bold, self.style.dim
                )
                index += 2
            index += 1


def _without_trailing_blanks(line: list[Cell]) -> list[Cell]:
    """A line without the blanks at its end, which draw nothing.

    @param line: the line
    @return: the line up to its last character that is not a blank
    """
    end: int = len(line)
    while end > 0 and line[end - 1][0] == " ":
        end -= 1
    return line[:end]


# ---------------------------------------------------------------------------------------------------------------
# recording


@dataclass(frozen=True)
class Frame:
    """A screen and the logical second from which on it is shown."""

    time: float
    screen: Screen


class Recorder:
    """Runs the shell in a pseudo-terminal and collects the frames of the film on a logical clock."""

    def __init__(self, terminal: Terminal) -> None:
        """Starts with an empty film at second 0.

        @param terminal: the emulator that the output goes to
        """
        self.terminal: Terminal = terminal
        self.frames: list[Frame] = []
        self.time: float = 0.0
        self.master: int = -1
        self.process: subprocess.Popen[bytes] | None = None
        self._decoder: codecs.IncrementalDecoder = codecs.getincrementaldecoder(
            "utf-8"
        )(errors="replace")
        # the typing speed varies the same way in every recording:
        self._random: random.Random = random.Random(42)

    def snapshot(self, seconds: float) -> None:
        """Adds the current screen as a frame, unless it equals the last one, and advances the clock.

        @param seconds: the logical seconds until the next frame
        """
        screen: Screen = self.terminal.screen()
        if not self.frames or self.frames[-1].screen != screen:
            self.frames.append(Frame(round(self.time, 3), screen))
        self.time += seconds

    def key_seconds(self) -> float:
        """The logical seconds of the next typed key: :data:`KEY_SECONDS` give or take a half.

        @return: the seconds
        """
        return KEY_SECONDS * self._random.uniform(0.5, 1.5)

    def start(self, command: list[str], environ: dict[str, str]) -> None:
        """Starts a program in a new pseudo-terminal of the terminal's size.

        @param command: the program and its arguments
        @param environ: its environment
        """
        # imported here, as they exist on macOS and Linux only, so that the module loads on Windows, too:
        # pylint: disable=import-outside-toplevel
        import fcntl
        import pty
        import termios

        # pylint: enable=import-outside-toplevel

        self.master, slave = pty.openpty()
        size: bytes = struct.pack(
            "HHHH", self.terminal.rows, self.terminal.columns, 0, 0
        )
        fcntl.ioctl(slave, termios.TIOCSWINSZ, size)
        try:
            # pylint: disable-next=consider-using-with
            self.process = subprocess.Popen(
                command,
                stdin=slave,
                stdout=slave,
                stderr=slave,
                cwd=REPO_ROOT,
                env=environ,
                start_new_session=True,
            )
        finally:
            os.close(slave)

    def stop(self) -> None:
        """Ends the program and closes the pseudo-terminal."""
        if self.process is not None:
            self.process.kill()
            self.process.wait()
        if self.master >= 0:
            os.close(self.master)
            self.master = -1

    def read(self, done: str = "quiet", timeout: float = 60.0) -> str:
        """Reads what the program writes, until it is done.

        @param done: ``quiet`` to read until nothing came for a moment after the first output, ``prompt`` to read until
            the text ends with a prompt of the SQL shell and nothing follows
        @param timeout: the wall-clock seconds after which the program is taken to hang
        @return: the text read
        @raise TimeoutError: if the program is not done in time
        """
        deadline: float = time.monotonic() + timeout
        text: str = ""
        while True:
            if time.monotonic() > deadline:
                raise TimeoutError(
                    f"the shell did not answer in time; it wrote {text!r}"
                )
            ready, _, _ = select.select([self.master], [], [], 0.05)
            if ready:
                try:
                    data: bytes = os.read(self.master, 65536)
                except OSError:
                    data = b""
                if not data:
                    raise EOFError(f"the shell ended; it wrote {text!r}")
                text += self._decoder.decode(data)
                continue
            # nothing came for 50 ms:
            if done == "quiet" and text:
                return text
            if done == "prompt" and text.endswith(PROMPTS):
                return text

    def type_line(self, line: str) -> None:
        """Types a line into the program key by key, with a frame after each echo, then Enter.

        @param line: the line
        """
        for char in line:
            os.write(self.master, char.encode())
            self.terminal.feed(self.read("quiet"))
            self.snapshot(self.key_seconds())
        os.write(self.master, b"\r")

    def show_output(self, text: str, step: Step) -> None:
        """Writes the output of a statement to the terminal line by line, one frame per line.

        @param text: the output
        @param step: the step whose output it is, with the line to wait before, if any
        """
        # split at line feeds only: a carriage return of readline does not start a line of output:
        for line in re.findall(r"[^\n]*\n|[^\n]+", text):
            if step.hold_at is not None and line.startswith(step.hold_at):
                self.snapshot(step.hold)
            self.terminal.feed(line)
            self.snapshot(LINE_SECONDS)


def record(session: tuple[Step, ...] = SESSION) -> list[Frame]:
    """Records the film: the command line typed at a shell prompt, the banner, then the session.

    @param session: the lines to type
    @return: the frames, the last one followed by :data:`HOLD_SECONDS`
    """
    terminal: Terminal = Terminal()
    recorder: Recorder = Recorder(terminal)

    # the command line, typed at the prompt of an outer shell, drawn by the emulator alone:
    terminal.feed(OUTER_PROMPT)
    recorder.snapshot(0.6)
    for char in COMMAND_LINE:
        terminal.feed(char)
        recorder.snapshot(recorder.key_seconds())
    recorder.snapshot(0.3)
    terminal.feed("\r\n")

    with tempfile.TemporaryDirectory() as home:
        # a clean environment, so that no setting of the user's terminal or readline changes the film:
        environ: dict[str, str] = {
            name: value
            for name, value in os.environ.items()
            if name not in ("NO_COLOR", "COLUMNS", "LINES")
        }
        environ.update(
            TERM="xterm-256color",
            COLORTERM="truecolor",
            INPUTRC=os.devnull,
            HOME=home,
            PYTHONUTF8="1",
            LANG="C.UTF-8",
        )
        try:
            recorder.start([sys.executable, "-m", "system.shell", "--shop"], environ)
            # the banner: every frame starts by restoring the cursor, and lasts FRAME_SECONDS:
            pieces: list[str] = recorder.read("prompt").split("\x1b8")
            terminal.feed(pieces[0])
            for piece in pieces[1:-1]:
                terminal.feed("\x1b8" + piece)
                recorder.snapshot(FRAME_SECONDS)
            # the rest: the intro and the prompt:
            terminal.feed("\x1b8" + pieces[-1] if len(pieces) > 1 else "")
            recorder.snapshot(1.5)

            for step in session:
                recorder.type_line(step.line)
                recorder.show_output(recorder.read("prompt"), step)
                recorder.snapshot(step.pause)
        finally:
            recorder.stop()
    return recorder.frames


# ---------------------------------------------------------------------------------------------------------------
# the SVG

#: the size of the text and of one character cell, in pixels:
FONT_SIZE: float = 14
CELL_WIDTH: float = 8.4
CELL_HEIGHT: float = 17
#: the blank around the text and the height of the title bar, in pixels:
PADDING: float = 14
TITLE_HEIGHT: float = 28
FONTS: str = (
    'ui-monospace, "SF Mono", Menlo, Consolas, "DejaVu Sans Mono", '
    '"Liberation Mono", monospace'
)
#: the characters drawn as filled rectangles, so that they join without gaps whatever the font:
FULL_BLOCK: str = "█"


def hex_colour(colour: RGB) -> str:
    """A colour as ``#rrggbb``.

    @param colour: the colour
    @return: the text
    """
    return f"#{colour[0]:02x}{colour[1]:02x}{colour[2]:02x}"


def colour_of(style: Style) -> RGB:
    """The colour that a style draws in; dim text is halfway to the background.

    @param style: the style
    @return: the colour
    """
    colour: RGB = style.colour or FOREGROUND
    if style.dim:
        colour = (
            (colour[0] + BACKGROUND[0]) // 2,
            (colour[1] + BACKGROUND[1]) // 2,
            (colour[2] + BACKGROUND[2]) // 2,
        )
    return colour


def line_svg(line: Line, y: float) -> str:
    """The SVG elements of one line: a rectangle per run of full blocks of one colour, a text per run of other
    characters of one style, each stretched to its cells so that the columns hold in any monospace font.

    @param line: the line
    @param y: the top of the line in pixels
    @return: the elements
    """
    parts: list[str] = []
    column: int = 0
    while column < len(line):
        char, style = line[column]
        end: int = column + 1
        if char == " ":
            column = end
            continue
        block: bool = char == FULL_BLOCK
        # the run: the same style, and either all blocks or no blocks:
        while (
            end < len(line)
            and line[end][1] == style
            and (line[end][0] == FULL_BLOCK) == block
        ):
            end += 1
        cells: list[Cell] = list(line[column:end])
        if not block:
            cells = _without_trailing_blanks(cells)
        x: float = column * CELL_WIDTH
        fill: str = hex_colour(colour_of(style))
        width: float = len(cells) * CELL_WIDTH
        if block:
            parts.append(
                f'<rect x="{x:g}" y="{y:g}" width="{width + 0.5:g}" height="{CELL_HEIGHT + 0.5:g}" fill="{fill}"/>'
            )
        else:
            text: str = html.escape("".join(char for char, _ in cells), quote=False)
            weight: str = ' font-weight="bold"' if style.bold else ""
            parts.append(
                f'<text x="{x:g}" y="{y + FONT_SIZE - 1:g}" textLength="{width:g}" '
                f'lengthAdjust="spacingAndGlyphs" fill="{fill}"{weight}>{text}</text>'
            )
        column = end
    return "".join(parts)


def percent(seconds: float, total: float) -> str:
    """A moment of the film as a percentage of its length, for a CSS key frame.

    @param seconds: the moment
    @param total: the length of the film
    @return: e.g. ``12.3456%``
    """
    return f"{100 * seconds / total:.4f}".rstrip("0").rstrip(".") + "%"


def render_svg(frames: list[Frame]) -> str:
    """Turns the frames into an animated SVG that loops.

    Each version of a line, from the moment it appears until it changes, is one group of elements, shown by a CSS
    animation only during that time; versions shown during the same time share their animation. The lines lie one
    below the other as in the scrollback, and a second animation moves them up as the terminal scrolls.

    @param frames: the frames, in the order of their times
    @return: the SVG document
    """
    total: float = frames[-1].time + HOLD_SECONDS
    times: list[float] = [frame.time for frame in frames] + [total]
    rows: int = max(len(frame.screen.lines) for frame in frames)
    intervals: dict[tuple[float, float], str] = {}

    def interval(start: float, end: float) -> str:
        """The class of the animation that shows an element from start to end."""
        return intervals.setdefault((start, end), f"v{len(intervals)}")

    # every version of every line, and of the cursor:
    groups: list[str] = []
    for row in range(rows):
        start: int = 0
        for index in range(1, len(frames) + 1):
            current: Line = _line_of(frames[start].screen, row)
            if index < len(frames) and _line_of(frames[index].screen, row) == current:
                continue
            if current:
                name: str = interval(times[start], times[index])
                groups.append(
                    f'<g class="{name}">{line_svg(current, row * CELL_HEIGHT)}</g>'
                )
            start = index
    start = 0
    for index in range(1, len(frames) + 1):
        cursor: tuple[int, int] | None = frames[start].screen.cursor
        if index < len(frames) and frames[index].screen.cursor == cursor:
            continue
        if cursor is not None:
            name = interval(times[start], times[index])
            groups.append(
                f'<rect class="{name}" x="{cursor[1] * CELL_WIDTH:g}" y="{cursor[0] * CELL_HEIGHT:g}" '
                f'width="{CELL_WIDTH:g}" height="{CELL_HEIGHT:g}" fill="{hex_colour(FOREGROUND)}" fill-opacity="0.7"/>'
            )
        start = index

    # the key frames: each version is hidden, then shown from its start to its end (steps: no fading):
    styles: list[str] = [
        f"text{{font-family:{FONTS};font-size:{FONT_SIZE:g}px;white-space:pre}}",
        f".l>*{{opacity:0;animation:{total:g}s steps(1,end) infinite}}",
        f".s{{animation:s {total:g}s steps(1,end) infinite}}",
    ]
    for (start_time, end_time), name in intervals.items():
        keys: list[str] = []
        if start_time > 0:
            keys.append("0%{opacity:0}")
        keys.append(f"{percent(start_time, total)}{{opacity:1}}")
        keys.append(
            f"{percent(end_time, total)}{{opacity:{0 if end_time < total else 1}}}"
        )
        styles.append(
            f"@keyframes {name}{{{''.join(keys)}}}.l>.{name}{{animation-name:{name}}}"
        )
    # the scrolling: the first line in the window moves to the top of the window:
    scroll_keys: list[str] = []
    top: int = -1
    for frame in frames:
        if frame.screen.top != top:
            top = frame.screen.top
            scroll_keys.append(
                f"{percent(frame.time, total)}{{transform:translateY({-top * CELL_HEIGHT:g}px)}}"
            )
    scroll_keys.append(f"100%{{transform:translateY({-top * CELL_HEIGHT:g}px)}}")
    styles.append(f"@keyframes s{{{''.join(scroll_keys)}}}")

    width: float = COLUMNS * CELL_WIDTH + 2 * PADDING
    height: float = TITLE_HEIGHT + ROWS * CELL_HEIGHT + 2 * PADDING
    dots: str = "".join(
        f'<circle cx="{PADDING + 4 + 18 * index:g}" cy="{TITLE_HEIGHT / 2:g}" r="6" fill="{colour}"/>'
        for index, colour in enumerate(("#ff5f57", "#febc2e", "#28c840"))
    )
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width:g}" height="{height:g}" '
        f'viewBox="0 0 {width:g} {height:g}" role="img">\n'
        "<!-- generated by tools/record_shell_demo.py; do not edit -->\n"
        "<title>A session of the ExplainDB SQL shell</title>\n"
        f"<style>{''.join(styles)}</style>\n"
        f'<rect width="{width:g}" height="{height:g}" rx="10" fill="{hex_colour(BACKGROUND)}"/>\n'
        f'<path d="M0 10a10 10 0 0 1 10-10h{width - 20:g}a10 10 0 0 1 10 10v{TITLE_HEIGHT - 10:g}h{-width:g}z" '
        f'fill="{hex_colour(TITLE_BAR)}"/>\n'
        f"{dots}\n"
        f'<text x="{width / 2:g}" y="{TITLE_HEIGHT / 2 + 4:g}" text-anchor="middle" fill="#a0a0b0" '
        f'style="font-size:12px">{html.escape(COMMAND_LINE, quote=False)}</text>\n'
        f'<clipPath id="c"><rect x="0" y="{TITLE_HEIGHT + PADDING:g}" width="{width:g}" '
        f'height="{ROWS * CELL_HEIGHT:g}"/></clipPath>\n'
        f'<g clip-path="url(#c)"><g transform="translate({PADDING:g} {TITLE_HEIGHT + PADDING:g})">'
        f'<g class="s"><g class="l">\n'
        + "\n".join(groups)
        + "\n</g></g></g></g>\n</svg>\n"
    )


def _line_of(screen: Screen, row: int) -> Line:
    """A line of a screen, empty below its last line.

    @param screen: the screen
    @param row: the number of the line
    @return: the line
    """
    return screen.lines[row] if row < len(screen.lines) else ()


def main(argv: list[str] | None = None) -> None:
    """Records the session and writes the SVG (see the module docstring).

    @param argv: the arguments, or None for those of the process
    """
    parser = argparse.ArgumentParser(description=str(__doc__).splitlines()[0])
    parser.add_argument(
        "out",
        type=Path,
        nargs="?",
        default=DEFAULT_OUT,
        help=f"the SVG to write (default {DEFAULT_OUT.relative_to(REPO_ROOT)})",
    )
    options: argparse.Namespace = parser.parse_args(argv)
    frames: list[Frame] = record()
    svg: str = render_svg(frames)
    options.out.write_text(svg, encoding="utf-8")
    print(
        f"{options.out}: {len(frames)} frames, {frames[-1].time + HOLD_SECONDS:.1f} s, "
        f"{len(svg.encode()) / 1024:.0f} KiB"
    )


if __name__ == "__main__":
    main()
