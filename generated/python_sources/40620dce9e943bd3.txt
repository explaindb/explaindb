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
# Test modules use self-documenting method/class names, so pylint's naming and
# docstring checks are relaxed here.
# pylint: disable=invalid-name,missing-class-docstring,missing-function-docstring
"""Tests for the string functions of :mod:`system.query_processing.strings`, compared with DuckDB."""

import itertools
import unittest
from typing import Any, Callable, cast

import duckdb

from system.query_processing import strings

#: strings with the cases that matter: empty, one code point, ASCII, two-byte and four-byte code points, a combining
#: accent (two code points that look like one character), a joiner between two emoji, spaces and tabs at the ends:
VALUES: list[str] = [
    "",
    "a",
    "hello",
    "héllo😀x",
    "e\u0301x",
    "\U0001f468\u200d\U0001f469y",
    "  ab  ",
    "\t ab \t",
    "xyxabyx",
    "%_!a",
]


class DuckDBTestCase(unittest.TestCase):
    """A DuckDB connection per test, which evaluates SQL over values bound as parameters.

    Parameters are no constants for DuckDB, so it computes per row as with a column, not by its constant folding.
    """

    connection: duckdb.DuckDBPyConnection

    def setUp(self) -> None:
        """Opens an in-memory DuckDB."""
        self.connection = duckdb.connect(":memory:")

    def tearDown(self) -> None:
        """Closes the connection."""
        self.connection.close()

    def duckdb_values(self, sql: str, rows: list[tuple[Any, ...]]) -> list[Any]:
        """Evaluates an SQL expression over each row of parameters, all in one query.

        :param sql: The expression over the columns ``a``, ``b``, ``c`` of the table of the rows, e.g.
            ``substring(a, b, c)``.
        :param rows: The rows of the table, at most three values each, in the order of the columns.
        :return: The value of the expression for each row, in order.
        """
        width: int = len(rows[0])
        types: list[str] = [
            "BIGINT" if isinstance(value, int) else "VARCHAR" for value in rows[0]
        ]
        columns: str = ", ".join(
            f"{name} {kind}" for name, kind in zip("abc", types, strict=False)
        )
        self.connection.execute(f"CREATE OR REPLACE TABLE t (i INTEGER, {columns})")
        self.connection.executemany(
            f"INSERT INTO t VALUES (?{', ?' * width})",
            [(index, *row) for index, row in enumerate(rows)],
        )
        return [
            row[0]
            for row in self.connection.execute(
                f"SELECT {sql} FROM t ORDER BY i"
            ).fetchall()
        ]

    def assertSameAsDuckDB(
        self, sql: str, function: Callable[..., Any], rows: list[tuple[Any, ...]]
    ) -> None:
        """Asserts that a function gives DuckDB's value of an SQL expression on every row of arguments.

        :param sql: The expression over the columns ``a``, ``b``, ``c``.
        :param function: The function of :mod:`strings`, called with the values of a row.
        :param rows: The rows of arguments.
        """
        expected: list[Any] = self.duckdb_values(sql, rows)
        for row, value in zip(rows, expected, strict=True):
            with self.subTest(sql=sql, row=row):
                self.assertEqual(function(*row), value)


class TestSubstring(DuckDBTestCase):
    """``substring`` with and without a length, also with a start or length of zero, negative or out of the string."""

    def test_every_start_and_length_as_duckdb(self) -> None:
        """For every value, every start from -9 to 9 and every length from -9 to 9 (and none), the substring is
        DuckDB's."""
        starts: range = range(-9, 10)
        self.assertSameAsDuckDB(
            "substring(a, b)",
            strings.substring,
            [(value, start) for value in VALUES for start in starts],
        )
        self.assertSameAsDuckDB(
            "substring(a, b, c)",
            strings.substring_for,
            [
                (value, start, length)
                for value in VALUES
                for start in starts
                for length in range(-9, 10)
            ],
        )

    def test_examples(self) -> None:
        """A few cases spelled out: 0 stands before the first code point, a negative start counts from the end, a
        negative length takes the code points before the start, and code points are counted, not bytes.
        """
        self.assertEqual(strings.substring_for("hello", 2, 3), "ell")
        self.assertEqual(strings.substring_for("hello", 0, 3), "he")
        self.assertEqual(strings.substring_for("hello", -2, 5), "lo")
        self.assertEqual(strings.substring_for("hello", 3, -2), "he")
        self.assertEqual(strings.substring_for("hello", 10, 2), "")
        self.assertEqual(strings.substring("hello", 0), "hello")
        self.assertEqual(strings.substring_for("héllo😀x", 6, 1), "😀")

    def test_range_of_start_and_length_as_duckdb(self) -> None:
        """The largest and smallest start and length that DuckDB takes give its values; one beyond is a ValueError
        with DuckDB's message, as DuckDB fails."""
        largest, smallest = strings.SUBSTRING_LARGEST, strings.SUBSTRING_SMALLEST

        # the bounds themselves give DuckDB's values (on non-ASCII strings, see test_duckdbs_ascii_path_differs):
        self.assertSameAsDuckDB(
            "substring(a, b)",
            strings.substring,
            [("héllo", largest), ("héllo", smallest), ("héllo", -5)],
        )
        self.assertSameAsDuckDB(
            "substring(a, b, c)",
            strings.substring_for,
            [
                ("héllo", 1, largest),
                ("héllo", 1, smallest),
                ("héllo", smallest, largest),
                ("héllo", largest, smallest),
            ],
        )

        # one beyond is refused, by DuckDB and here:
        cases: list[tuple[str, tuple[Any, ...], str]] = [
            ("substring('hello', 4294967296)", ("hello", largest + 1), "offset"),
            ("substring('hello', -4294967297)", ("hello", smallest - 1), "offset"),
            (
                "substring('hello', 1, 4294967296)",
                ("hello", 1, largest + 1),
                "length",
            ),
            (
                "substring('hello', 1, -4294967297)",
                ("hello", 1, smallest - 1),
                "length",
            ),
        ]
        for sql, arguments, what in cases:
            with self.subTest(sql=sql):
                with self.assertRaises(duckdb.OutOfRangeException):
                    self.connection.execute(f"SELECT {sql}").fetchall()
                function: Callable[..., Any] = (
                    strings.substring if len(arguments) == 2 else strings.substring_for
                )
                with self.assertRaisesRegex(
                    ValueError, f"Substring {what} outside of supported range"
                ):
                    function(*arguments)

    def test_duckdbs_ascii_path_differs_for_a_start_outside_of_the_string(self) -> None:
        """DuckDB 1.1.3 computes a batch of ASCII strings another way: it moves a start outside of the string to its
        nearest end before it applies the length. Its constant folding and its path for other strings do not, and
        neither does ``substring_for``; for a start inside the string all agree."""
        # a batch of ASCII strings, a batch with a non-ASCII string, and constants:
        ascii_only: list[Any] = self.duckdb_values(
            "substring(a, b, c)", [("hello", -6, 3), ("hello", 7, -2)]
        )
        mixed: list[Any] = self.duckdb_values(
            "substring(a, b, c)", [("hello", -6, 3), ("hello", 7, -2), ("é", 1, 1)]
        )
        folded: Any = self.connection.execute(
            "SELECT substring('hello', -6, 3), substring('hello', 7, -2)"
        ).fetchone()
        self.assertEqual(ascii_only, ["hel", "lo"])
        self.assertEqual(mixed[:2], ["he", "o"])
        self.assertEqual(list(folded), ["he", "o"])

        # substring_for computes as the constant folding:
        self.assertEqual(strings.substring_for("hello", -6, 3), "he")
        self.assertEqual(strings.substring_for("hello", 7, -2), "o")

    def test_none_and_wrong_types(self) -> None:
        """A ``None`` argument gives ``None`` before any check; a value of the wrong type is a TypeError."""
        self.assertIsNone(strings.substring(None, 1))
        self.assertIsNone(strings.substring("a", None))
        self.assertIsNone(strings.substring_for("a", 1, None))
        self.assertIsNone(strings.substring_for(None, 2**40, 2**40))
        for arguments in [(1, 1), ("a", "1"), ("a", True), ("a", 1.0)]:
            with self.subTest(arguments=arguments):
                with self.assertRaises(TypeError):
                    strings.substring(*arguments)
        with self.assertRaises(TypeError):
            strings.substring_for("a", 1, cast(Any, "2"))


class TestTrim(DuckDBTestCase):
    """``trim``, ``ltrim`` and ``rtrim`` with a space or a set of characters."""

    #: the sets of characters to remove: none, a space, one and several code points, a four-byte one:
    CHARACTERS: list[str] = ["", " ", "x", "xy", "yx", "ab", "a ", "😀x", "\u0301e"]

    def test_every_side_and_set_as_duckdb(self) -> None:
        """For every value and every set of characters, each side gives DuckDB's value."""
        rows: list[tuple[Any, ...]] = [
            (value, characters) for value in VALUES for characters in self.CHARACTERS
        ]
        for function in ("trim", "ltrim", "rtrim"):
            with self.subTest(function=function):
                self.assertSameAsDuckDB(
                    f"{function}(a, b)", getattr(strings, function), rows
                )

    def test_without_characters_only_spaces_are_removed(self) -> None:
        """DuckDB's trim without characters removes spaces only, not tabs; a space as the set does the same."""
        self.assertSameAsDuckDB(
            "trim(a)", lambda value: strings.trim(value, " "), [(v,) for v in VALUES]
        )
        self.assertEqual(strings.trim("\t ab \t", " "), "\t ab \t")

    def test_none_and_wrong_types(self) -> None:
        """A ``None`` argument gives ``None``; a value that is no string is a TypeError."""
        for function in (strings.trim, strings.ltrim, strings.rtrim):
            with self.subTest(function=function.__name__):
                self.assertIsNone(function(None, " "))
                self.assertIsNone(function("a", None))
                with self.assertRaises(TypeError):
                    function(cast(Any, 1), " ")
                with self.assertRaises(TypeError):
                    function("a", cast(Any, 1))


class TestUpperAndLower(DuckDBTestCase):
    """``upper`` and ``lower`` map each code point as DuckDB does, also where Python's mapping differs."""

    def test_every_code_point_as_duckdb(self) -> None:
        """Each code point but the surrogates and U+0000 is mapped as DuckDB maps it, one by one and all in one
        string."""
        # DuckDB maps every code point in one query, made by its function chr:
        rows: list[tuple[Any, ...]] = self.connection.execute(
            "SELECT chr(i::INTEGER), upper(chr(i::INTEGER)), lower(chr(i::INTEGER)) FROM range(1, 1114112) AS r(i) "
            "WHERE i < 55296 OR i > 57343 ORDER BY i"
        ).fetchall()
        characters: list[str] = [row[0] for row in rows]
        self.assertEqual(len(characters), 0x110000 - 1 - 2048)
        rows = [row[1:] for row in rows]

        # each code point is mapped alike, counted rather than asserted one by one:
        upper_differs: list[str] = [
            character
            for character, (upper, _) in zip(characters, rows, strict=True)
            if strings.upper(character) != upper
        ]
        lower_differs: list[str] = [
            character
            for character, (_, lower) in zip(characters, rows, strict=True)
            if strings.lower(character) != lower
        ]
        self.assertEqual(upper_differs, [])
        self.assertEqual(lower_differs, [])

    def test_examples_where_python_differs(self) -> None:
        """ß becomes ẞ (Python: SS), İ becomes i (Python: i and a dot), a final Σ becomes σ (Python: ς), ŉ stays (Python:
        ʼN); the length never changes."""
        self.assertEqual(strings.upper("straße"), "STRAẞE")
        self.assertEqual(strings.lower("İ"), "i")
        self.assertEqual(strings.lower("ΟΔΟΣ"), "οδοσ")
        self.assertEqual(strings.upper("ŉ"), "ŉ")
        self.assertSameAsDuckDB(
            "upper(a)", strings.upper, [("straße",), ("ΟΔΟΣ",), ("ᾳ ŉ",)]
        )
        self.assertSameAsDuckDB("lower(a)", strings.lower, [("ΟΔΟΣ",), ("İSTANBUL",)])

    def test_none_and_wrong_types(self) -> None:
        """``None`` gives ``None``; a value that is no string is a TypeError."""
        self.assertIsNone(strings.upper(None))
        self.assertIsNone(strings.lower(None))
        with self.assertRaises(TypeError):
            strings.upper(cast(Any, 1))
        with self.assertRaises(TypeError):
            strings.lower(cast(Any, b"a"))


class TestPositionLengthAndConcat(DuckDBTestCase):
    """``position``, ``length`` and ``||``."""

    #: needles: empty, absent, at the start, in the middle, a four-byte code point, a combining accent:
    NEEDLES: list[str] = ["", "q", "h", "l", "lo", "😀", "\u0301", "ab", "y", "%"]

    def test_position_as_duckdb(self) -> None:
        """For every needle in every value, the position is DuckDB's: counted in code points, 0 if absent, 1 for an
        empty needle."""
        self.assertSameAsDuckDB(
            "position(b IN a)",
            lambda haystack, needle: strings.position(needle, haystack),
            [(value, needle) for value in VALUES for needle in self.NEEDLES],
        )

    def test_length_as_duckdb(self) -> None:
        """The length of every value is DuckDB's: the number of code points."""
        self.assertSameAsDuckDB(
            "length(a)", strings.char_length, [(value,) for value in VALUES]
        )
        self.assertEqual(strings.char_length("e\u0301x"), 3)

    def test_concat_as_duckdb(self) -> None:
        """Every pair of values is concatenated as by DuckDB's ||."""
        self.assertSameAsDuckDB(
            "a || b",
            strings.concat,
            [(left, right) for left in VALUES for right in VALUES[:4]],
        )

    def test_none_gives_none_as_in_duckdb(self) -> None:
        """A NULL argument gives NULL in DuckDB and ``None`` here, also for || (DuckDB's concat skips NULL)."""
        nulls: Any = self.connection.execute(
            "SELECT position(NULL IN 'a'), position('a' IN NULL), length(NULL), 'a' || NULL, NULL || 'a'"
        ).fetchone()
        self.assertEqual(list(nulls), [None] * 5)
        self.assertIsNone(strings.position(None, "a"))
        self.assertIsNone(strings.position("a", None))
        self.assertIsNone(strings.char_length(None))
        self.assertIsNone(strings.concat("a", None))
        self.assertIsNone(strings.concat(None, "a"))

    def test_wrong_types(self) -> None:
        """An argument that is no string is a TypeError."""
        for function, arguments in [
            (strings.position, (1, "a")),
            (strings.position, ("a", 1)),
            (strings.char_length, (1,)),
            (strings.concat, ("a", 1)),
            (strings.concat, (1, "a")),
        ]:
            with self.subTest(function=function.__name__, arguments=arguments):
                with self.assertRaises(TypeError):
                    function(*arguments)


class TestLike(DuckDBTestCase):
    """``like`` and ``like_regex`` with and without an escape character."""

    def test_every_short_pattern_with_every_escape_as_duckdb(self) -> None:
        """All values and patterns of up to three characters over a, b, %, _ and ! match as in DuckDB, with the
        escapes !, _, a and none.

        Patterns that end with their escape character are left out: DuckDB fails on them only for the rows whose
        match reaches the end; the escape % is left out too, as DuckDB takes a % at the end of the pattern for a
        wildcard once the value is used up (both are refused by the translation from SQL).
        """
        words: list[str] = [
            "".join(letters)
            for length in range(4)
            for letters in itertools.product("ab%_!", repeat=length)
        ]
        for escape in ("!", "_", "a", ""):
            with self.subTest(escape=escape):
                rows: list[tuple[Any, ...]] = [
                    (value, pattern, escape)
                    for pattern in words
                    if not (escape and pattern.endswith(escape))
                    for value in words
                ]
                self.assertSameAsDuckDB("a LIKE b ESCAPE c", strings.like, rows)

    def test_escaped_wildcards_and_escape_examples(self) -> None:
        """An escaped % and _ match only themselves, the escape escapes itself, and any other escaped character is
        itself; also with non-ASCII values and patterns."""
        rows: list[tuple[Any, ...]] = [
            ("a%", "a!%", "!"),
            ("ab", "a!%", "!"),
            ("a_", "a!_", "!"),
            ("ab", "a!_", "!"),
            ("a!", "a!!", "!"),
            ("ab", "a!b", "!"),
            ("100%", "%!%", "!"),
            ("50% off", "%!%%", "!"),
            ("a\\b", "a\\\\b", "\\"),
            ("a\\b", "a\\b", ""),
            ("héllo😀", "h_llo_", "!"),
            ("😀%", "_!%", "!"),
            ("e\u0301", "_", ""),
            ("e\u0301", "__", ""),
            ("x\ny", "x%y", ""),
        ]
        self.assertSameAsDuckDB("a LIKE b ESCAPE c", strings.like, rows)

    def test_escape_of_more_than_one_byte_is_refused_as_by_duckdb(self) -> None:
        """An escape of two characters or of one non-ASCII character is refused by DuckDB and here, with its
        message."""
        for escape in ("!!", "é", "😀"):
            with self.subTest(escape=escape):
                with self.assertRaisesRegex(
                    duckdb.Error, "Escape string must be empty or one character"
                ):
                    self.connection.execute(
                        "SELECT 'a' LIKE 'a' ESCAPE ?", [escape]
                    ).fetchall()
                with self.assertRaisesRegex(
                    ValueError, "Escape string must be empty or one character"
                ):
                    strings.like_regex("a", escape)

    def test_pattern_that_ends_with_its_escape_is_refused(self) -> None:
        """A pattern that ends with an escape that escapes nothing is a ValueError with DuckDB's message, also for a
        row DuckDB would not fail on; an escaped escape at the end is fine."""
        for pattern in ("!", "a!", "a!!!"):
            with self.subTest(pattern=pattern):
                with self.assertRaisesRegex(
                    ValueError, "Like pattern must not end with escape character!"
                ):
                    strings.like("a", pattern, "!")
        self.assertTrue(strings.like("a!", "a!!", "!"))

    def test_regex_of_escaped_wildcards(self) -> None:
        """An escaped % ends a run of wildcards and is a literal, so ``%!%%`` finds a % anywhere."""
        self.assertEqual(strings.like_regex("a!%", "!"), "a%")
        self.assertEqual(strings.like_regex("%!%%", "!"), "(?>.*?%).*")
        self.assertEqual(strings.like_regex("%_%_"), "__".replace("_", ".") + ".*")

    def test_none_and_wrong_types(self) -> None:
        """A ``None`` value or pattern gives false for LIKE and NOT LIKE; a value or pattern that is no string is a
        TypeError."""
        self.assertFalse(strings.like(None, "a"))
        self.assertFalse(strings.like("a", None))
        # NOT LIKE is not TRUE either, as the result is UNKNOWN:
        self.assertFalse(strings.not_like(None, "a"))
        self.assertFalse(strings.not_like("a", None))
        self.assertTrue(strings.not_like("b", "a"))
        self.assertFalse(strings.not_like("a", "a"))
        with self.assertRaises(TypeError):
            strings.like(cast(Any, 1), "a")
        with self.assertRaises(TypeError):
            strings.like("a", cast(Any, 1))
        with self.assertRaises(TypeError):
            strings.check_escape(cast(Any, 1))


if __name__ == "__main__":
    unittest.main()
