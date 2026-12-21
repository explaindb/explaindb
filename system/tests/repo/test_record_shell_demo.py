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
# Test modules use self-documenting method/class names, so pylint's naming and
# docstring checks are relaxed here.
# pylint: disable=invalid-name,missing-class-docstring,missing-function-docstring
"""Tests for ``tools/record_shell_demo.py``, which records a session of the SQL shell as an animated SVG.

The tool is a script in ``tools/``, not part of a package, so it is loaded from its file path. The recording itself
needs a pseudo-terminal and is skipped where there is none (Windows).
"""

import importlib.util
import re
import sys
import unittest
from xml.etree import ElementTree
from pathlib import Path
from types import ModuleType

REPO_ROOT: Path = Path(__file__).resolve().parents[3]
TOOL_PATH: Path = REPO_ROOT / "tools" / "record_shell_demo.py"
#: the film that README.md shows:
FILM: Path = REPO_ROOT / "docs" / "images" / "sql-shell.svg"
#: the largest film that the README may show, in bytes:
FILM_BUDGET: int = 1024 * 1024


def load_tool() -> ModuleType:
    """Loads ``tools/record_shell_demo.py`` as a module."""
    spec = importlib.util.spec_from_file_location("record_shell_demo", TOOL_PATH)
    assert spec is not None and spec.loader is not None
    module: ModuleType = importlib.util.module_from_spec(spec)
    # its dataclasses look the module up by its name while the module loads:
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


tool: ModuleType = load_tool()


def text_of(terminal: object) -> list[str]:
    """The characters of every line of a terminal, without their styles."""
    return ["".join(char for char, _ in line) for line in terminal.screen().lines]  # type: ignore[attr-defined]


class TerminalTest(unittest.TestCase):
    """The emulator: text, line feeds, scrolling, colours and the cursor movements of the banner and of readline."""

    def test_lines_wrap_and_scroll(self) -> None:
        """A line wraps at the right margin; beyond the last row the window shows the last rows."""
        terminal = tool.Terminal(columns=4, rows=2)
        terminal.feed("abcdef\r\nxy\r\n")
        self.assertEqual(text_of(terminal), ["abcd", "ef", "xy", ""])
        self.assertEqual(terminal.screen().top, 2)
        self.assertEqual(terminal.screen().cursor, (3, 0))

    def test_colours_bold_dim_and_reset(self) -> None:
        """24-bit and 256 colours, bold and dim set the style of the following characters; 0 resets it."""
        terminal = tool.Terminal()
        terminal.feed("\x1b[38;2;255;214;0ma\x1b[1;38;5;196mb\x1b[0m\x1b[2mc\x1b[22md")
        styles = [style for _, style in terminal.screen().lines[0]]
        self.assertEqual(styles[0], tool.Style((255, 214, 0)))
        self.assertEqual(styles[1], tool.Style((255, 0, 0), bold=True))
        self.assertEqual(styles[2], tool.Style(dim=True))
        self.assertEqual(styles[3], tool.PLAIN)

    def test_restore_cursor_and_erase_redraw_a_frame(self) -> None:
        """As the banner does: save the cursor, write, restore it and write over the first frame, erasing its rest."""
        terminal = tool.Terminal()
        terminal.feed("\r\n\r\n\x1b[2A\x1b7long line\x1b[K\r\nsecond\x1b[K\r\n")
        terminal.feed("\x1b8short\x1b[K\r\n\x1b[?25l")
        self.assertEqual(text_of(terminal), ["short", "second", ""])
        self.assertIsNone(terminal.screen().cursor)

    def test_an_escape_sequence_cut_between_two_writes(self) -> None:
        """A sequence that one write ends in is completed by the next."""
        terminal = tool.Terminal()
        terminal.feed("a\x1b[38;2;1")
        terminal.feed(";2;3mb")
        self.assertEqual(text_of(terminal), ["ab"])
        self.assertEqual(terminal.screen().lines[0][1][1], tool.Style((1, 2, 3)))

    def test_other_sequences_are_ignored(self) -> None:
        """Bracketed paste of readline and a window title leave no trace."""
        terminal = tool.Terminal()
        terminal.feed("\x1b[?2004hx\x1b]0;title\ay\x1b[?2004l")
        self.assertEqual(text_of(terminal), ["xy"])


class RenderTest(unittest.TestCase):
    """The SVG: well-formed, each line version shown during its time, escaped text, and the scrolling."""

    def frames(self) -> list:
        """Three frames: a line typed in two steps, then a line below it."""
        terminal = tool.Terminal(columns=10, rows=1)
        frames: list = []
        for time, text in ((0.0, "a<"), (1.0, "&b"), (2.0, "\r\nc")):
            terminal.feed(text)
            frames.append(tool.Frame(time, terminal.screen()))
        return frames

    def test_each_version_of_a_line_has_its_own_interval(self) -> None:
        """A line is shown as ``a<`` from 0 to 1 s and as ``a<&b`` from 1 s to the end of the film."""
        svg: str = tool.render_svg(self.frames())
        root: ElementTree.Element = ElementTree.fromstring(svg)
        namespace: str = "{http://www.w3.org/2000/svg}"
        # the text of each group and the class of its interval:
        groups: dict[str, str] = {
            "".join(group.itertext()): group.attrib["class"]
            for group in root.iter(f"{namespace}g")
            if group.attrib.get("class", "").startswith("v")
        }
        self.assertEqual(set(groups), {"a<", "a<&b", "c"})
        total: float = 2.0 + tool.HOLD_SECONDS
        # a< from 0 % to 1 s, a<&b from 1 s on, c from 2 s on:
        self.assertIn(
            f"@keyframes {groups['a<']}{{0%{{opacity:1}}{tool.percent(1.0, total)}{{opacity:0}}}}",
            svg,
        )
        self.assertIn(
            f"@keyframes {groups['a<&b']}{{0%{{opacity:0}}{tool.percent(1.0, total)}{{opacity:1}}100%{{opacity:1}}}}",
            svg,
        )
        # the window of one row scrolls down by one line at 2 s:
        self.assertIn(
            f"{tool.percent(2.0, total)}{{transform:translateY(-{tool.CELL_HEIGHT:g}px)}}",
            svg,
        )

    def test_full_blocks_are_rectangles(self) -> None:
        """A run of full blocks of one colour is one rectangle, the rest text stretched to its cells."""
        terminal = tool.Terminal()
        terminal.feed("\x1b[38;2;0;198;255m███╗x")
        svg: str = tool.line_svg(terminal.screen().lines[0], 0)
        self.assertEqual(svg.count("<rect"), 1)
        self.assertIn(f'width="{3 * tool.CELL_WIDTH + 0.5:g}" ', svg)
        self.assertIn(f'textLength="{2 * tool.CELL_WIDTH:g}"', svg)


class FilmTest(unittest.TestCase):
    """The film in the repository is what README.md shows: a self-contained SVG within the budget."""

    def test_the_readme_shows_the_film(self) -> None:
        """README.md shows the film as an image."""
        self.assertIn(
            "docs/images/sql-shell.svg",
            (REPO_ROOT / "README.md").read_text(encoding="utf-8"),
        )

    def test_the_film_is_small_and_self_contained(self) -> None:
        """It parses, stays within the budget and loads nothing: no script, no external reference."""
        text: str = FILM.read_text(encoding="utf-8")
        ElementTree.fromstring(text)
        self.assertLess(len(text.encode()), FILM_BUDGET)
        self.assertNotIn("<script", text)
        self.assertEqual(re.findall(r'(?:href|src)="(?!#)', text), [])
        self.assertIn("generated by tools/record_shell_demo.py", text)


@unittest.skipUnless(sys.platform != "win32", "needs a pseudo-terminal")
class RecordTest(unittest.TestCase):
    """A short session of the real shell, recorded twice."""

    def test_a_recording_is_reproducible(self) -> None:
        """The film shows the banner, the typed command and its output, and recording again gives the same film."""
        session = (tool.Step(".tables", 0.5),)
        frames: list = tool.record(session)
        last: list[str] = [
            "".join(char for char, _ in line) for line in frames[-1].screen.lines
        ]
        # the command line, the logo, the command and its output, then the prompt:
        self.assertEqual(last[0], "$ " + tool.COMMAND_LINE)
        self.assertIn("███████╗██╗  ██╗", last[1])
        self.assertIn("explaindb> .tables", last)
        self.assertEqual(last[-4:], ["customer", "nation", "orders", "explaindb>"])

        # recording again gives the same film:
        self.assertEqual(tool.render_svg(tool.record(session)), tool.render_svg(frames))


if __name__ == "__main__":
    unittest.main()
