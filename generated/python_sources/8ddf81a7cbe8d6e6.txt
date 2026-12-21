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
"""String functions of SQL as DuckDB computes them, for constant folding and for values from rows.

A string is a sequence of Unicode code points, as in DuckDB: ``length``, ``substring``, ``position``, ``trim`` and
the ``_`` of LIKE count code points, not bytes and not the characters a reader sees (``'e\\u0301'``, an e with a
combining accent, has length 2). The generated code of a plan calls these functions too, so the interpreter and the
generated code compute alike.

``None`` is SQL's NULL: every function gives ``None`` if an argument is ``None``, as DuckDB does; :func:`like` gives
false, as a comparison with ``None`` does (see :func:`~system.query_processing.arithmetic.compare`). An argument of
another type raises a ``TypeError``; the translation from SQL checks the types before, so a plan never does.
"""

from __future__ import annotations

import functools
import re
from typing import Any

#: the import line of this module in the generated code of a plan that computes with it:
STRINGS_IMPORT: str = "from system.query_processing import strings"

#: the largest offset and length of a substring that DuckDB accepts (2**32 - 1); a larger one is an error:
SUBSTRING_LARGEST: int = 2**32 - 1

#: the smallest offset and length of a substring that DuckDB accepts (-2**32); a smaller one is an error:
SUBSTRING_SMALLEST: int = -(2**32)

# DuckDB maps each code point to one code point (Unicode's simple case mapping). Python's str.upper and str.lower
# give the full mapping, which may have several code points (ß becomes SS); for one code point they agree with
# DuckDB 1.1.3 except for these code points, found by comparing both over all code points:
_UPPER_EXCEPTIONS: dict[str, str] = {
    # the sharp s becomes the capital sharp s:
    "\u00df": "\u1e9e",
    # the Greek letters with ypogegrammeni become the letters with prosgegrammeni:
    **{
        chr(code_point): chr(code_point + 8)
        for first in (0x1F80, 0x1F90, 0x1FA0)
        for code_point in range(first, first + 8)
    },
    "\u1fb3": "\u1fbc",
    "\u1fc3": "\u1fcc",
    "\u1ff3": "\u1ffc",
}
_LOWER_EXCEPTIONS: dict[str, str] = {
    # the capital I with a dot above becomes a plain i:
    "\u0130": "i",
}


def _check_string(what: str, value: Any) -> None:
    """Refuse a value that is no string.

    :param what: The role of the value, for the message, e.g. ``"upper"``.
    :param value: The value, not ``None``.
    :raises TypeError: If the value is no ``str``.
    """
    if not isinstance(value, str):
        raise TypeError(f"{what} needs a string, not {value!r}")


def _check_integer(what: str, value: Any) -> None:
    """Refuse a value that is no integer, also a ``bool``.

    :param what: The role of the value, for the message, e.g. ``"the start of substring"``.
    :param value: The value, not ``None``.
    :raises TypeError: If the value is not exactly an ``int``.
    """
    if type(value) is not int:  # pylint: disable=unidiomatic-typecheck
        raise TypeError(f"{what} needs an integer, not {value!r}")


def _check_range(what: str, value: int) -> None:
    """Refuse an offset or length of a substring outside of DuckDB's range, with DuckDB's message.

    :param what: ``offset`` or ``length``.
    :param value: The offset or length.
    :raises ValueError: If the value is above :data:`SUBSTRING_LARGEST` or below :data:`SUBSTRING_SMALLEST`.
    """
    if value > SUBSTRING_LARGEST:
        raise ValueError(
            f"Substring {what} outside of supported range (> {SUBSTRING_LARGEST})"
        )
    if value < SUBSTRING_SMALLEST:
        raise ValueError(
            f"Substring {what} outside of supported range (< {SUBSTRING_SMALLEST})"
        )


def _slice(value: str, start: int, length: int) -> str:
    """The code points of DuckDB's ``substring(value, start, length)``.

    The start counts from 1 at the first code point; a negative start counts from the end (-1 is the last code
    point), and 0 stands just before the first one. A positive length takes code points from the start on, a
    negative one the code points before the start. Whatever lies outside the string is dropped.

    :param value: The string.
    :param start: The start, within DuckDB's range.
    :param length: The length, within DuckDB's range.
    :return: The substring, maybe empty.
    """
    # the index of the start in Python's terms (0 is the first code point), -1 for a start of 0:
    first: int
    if start > 0:
        first = start - 1
    elif start < 0:
        first = len(value) + start
    else:
        first = -1
    # the half-open range of indexes, before cutting it to the string:
    low, high = (first, first + length) if length >= 0 else (first + length, first)
    low, high = max(low, 0), min(high, len(value))
    return value[low:high] if low < high else ""


def substring(value: str | None, start: int | None) -> str | None:
    """``substring(value FROM start)``: the code points from the start to the end, as DuckDB's ``substring(value,
    start)``.

    :param value: The string.
    :param start: The start: 1 is the first code point, -1 the last, 0 just before the first.
    :return: The substring; ``None`` if an argument is ``None``.
    :raises TypeError: For a value that is no string or a start that is no integer.
    :raises ValueError: For a start outside of DuckDB's range, see :data:`SUBSTRING_LARGEST`.
    """
    if value is None or start is None:
        return None
    _check_string("substring", value)
    _check_integer("the start of substring", start)
    _check_range("offset", start)
    # DuckDB takes the largest length it accepts, so a start of 0 keeps the whole string:
    return _slice(value, start, SUBSTRING_LARGEST)


def substring_for(
    value: str | None, start: int | None, length: int | None
) -> str | None:
    """``substring(value FROM start FOR length)``, as DuckDB's ``substring(value, start, length)``.

    :param value: The string.
    :param start: The start: 1 is the first code point, -1 the last, 0 just before the first.
    :param length: The number of code points to take from the start on; a negative length takes the code points
        before the start.
    :return: The substring; ``None`` if an argument is ``None``.
    :raises TypeError: For a value that is no string or a start or length that is no integer.
    :raises ValueError: For a start or length outside of DuckDB's range, see :data:`SUBSTRING_LARGEST`.
    """
    if value is None or start is None or length is None:
        return None
    _check_string("substring", value)
    _check_integer("the start of substring", start)
    _check_integer("the length of substring", length)
    _check_range("offset", start)
    _check_range("length", length)
    return _slice(value, start, length)


def trim(value: str | None, characters: str | None) -> str | None:
    """``trim(BOTH characters FROM value)``: the value without the characters at its start and its end.

    :param value: The string.
    :param characters: The code points to remove, in any order and number, e.g. ``' '`` or ``'xy'``; none for ``''``.
    :return: The trimmed string; ``None`` if an argument is ``None``.
    :raises TypeError: For an argument that is no string.
    """
    if value is None or characters is None:
        return None
    _check_string("trim", value)
    _check_string("trim", characters)
    return value.strip(characters)


def ltrim(value: str | None, characters: str | None) -> str | None:
    """``trim(LEADING characters FROM value)``: the value without the characters at its start.

    :param value: The string.
    :param characters: The code points to remove, see :func:`trim`.
    :return: The trimmed string; ``None`` if an argument is ``None``.
    :raises TypeError: For an argument that is no string.
    """
    if value is None or characters is None:
        return None
    _check_string("ltrim", value)
    _check_string("ltrim", characters)
    return value.lstrip(characters)


def rtrim(value: str | None, characters: str | None) -> str | None:
    """``trim(TRAILING characters FROM value)``: the value without the characters at its end.

    :param value: The string.
    :param characters: The code points to remove, see :func:`trim`.
    :return: The trimmed string; ``None`` if an argument is ``None``.
    :raises TypeError: For an argument that is no string.
    """
    if value is None or characters is None:
        return None
    _check_string("rtrim", value)
    _check_string("rtrim", characters)
    return value.rstrip(characters)


def _mapped(character: str, mapping: str, exceptions: dict[str, str]) -> str:
    """One code point in upper or lower case, by DuckDB's simple case mapping.

    :param character: The code point.
    :param mapping: Python's full mapping of it, e.g. ``character.upper()``.
    :param exceptions: The code points whose simple mapping differs from Python's, see :data:`_UPPER_EXCEPTIONS`.
    :return: The mapped code point; the code point itself if Python maps it to several code points and it is no
        exception.
    """
    exception: str | None = exceptions.get(character)
    if exception is not None:
        return exception
    return mapping if len(mapping) == 1 else character


def upper(value: str | None) -> str | None:
    """``upper(value)``: each code point in upper case, as DuckDB, so ``ß`` becomes ``ẞ``, not ``SS``.

    :param value: The string.
    :return: The string in upper case, as long as the value; ``None`` for ``None``.
    :raises TypeError: For a value that is no string.
    """
    if value is None:
        return None
    _check_string("upper", value)
    if value.isascii():
        return value.upper()
    return "".join(
        _mapped(character, character.upper(), _UPPER_EXCEPTIONS) for character in value
    )


def lower(value: str | None) -> str | None:
    """``lower(value)``: each code point in lower case, as DuckDB, so a final ``Σ`` becomes ``σ``, not ``ς``.

    :param value: The string.
    :return: The string in lower case, as long as the value; ``None`` for ``None``.
    :raises TypeError: For a value that is no string.
    """
    if value is None:
        return None
    _check_string("lower", value)
    if value.isascii():
        return value.lower()
    return "".join(
        _mapped(character, character.lower(), _LOWER_EXCEPTIONS) for character in value
    )


def position(needle: str | None, haystack: str | None) -> int | None:
    """``position(needle IN haystack)``: where the needle first occurs in the haystack.

    :param needle: The string to find.
    :param haystack: The string to search.
    :return: The position of its first code point, counted from 1; 0 if it does not occur, 1 for an empty needle;
        ``None`` if an argument is ``None``.
    :raises TypeError: For an argument that is no string.
    """
    if needle is None or haystack is None:
        return None
    _check_string("position", needle)
    _check_string("position", haystack)
    return haystack.find(needle) + 1


def char_length(value: str | None) -> int | None:
    """``char_length(value)``, DuckDB's ``length(value)``: the number of code points.

    :param value: The string.
    :return: The number of code points; ``None`` for ``None``.
    :raises TypeError: For a value that is no string.
    """
    if value is None:
        return None
    _check_string("length", value)
    return len(value)


def concat(left: str | None, right: str | None) -> str | None:
    """``left || right``: the two strings one after the other.

    :param left: The first string.
    :param right: The second string.
    :return: The concatenation; ``None`` if a side is ``None``, as DuckDB's ``||`` (its ``concat`` skips NULL).
    :raises TypeError: For a side that is no string.
    """
    if left is None or right is None:
        return None
    _check_string("||", left)
    _check_string("||", right)
    return left + right


def check_escape(escape: str) -> None:
    """Refuse an escape character of LIKE that DuckDB refuses, with DuckDB's message.

    DuckDB counts the bytes of the escape in UTF-8, so the escape is an ASCII character.

    :param escape: The escape: ``''`` for none, or one ASCII character.
    :raises TypeError: For an escape that is no string.
    :raises ValueError: For an escape of more than one byte in UTF-8, e.g. ``'!!'`` or ``'é'``.
    """
    _check_string("ESCAPE", escape)
    if len(escape.encode()) > 1:
        raise ValueError(
            "Invalid escape string. Escape string must be empty or one character."
        )


def _like_tokens(pattern: str, escape: str) -> list[tuple[bool, str]]:
    """Split a LIKE pattern into its wildcards and its literal code points.

    :param pattern: The pattern.
    :param escape: The escape character, or ``''`` for none; the code point after it is literal, also ``%``, ``_``
        and the escape character itself.
    :return: Pairs of whether the token is a wildcard and its code point.
    :raises ValueError: If the pattern ends with the escape character, as in DuckDB.
    """
    tokens: list[tuple[bool, str]] = []
    escaped: bool = False
    for character in pattern:
        if escaped:
            tokens.append((False, character))
            escaped = False
        elif escape and character == escape:
            escaped = True
        else:
            tokens.append((character in "%_", character))
    if escaped:
        raise ValueError("Like pattern must not end with escape character!")
    return tokens


def like_regex(pattern: str, escape: str = "") -> str:
    """Translate a ``LIKE`` pattern into a regular expression that matches without backtracking.

    A naive translation (``%`` into ``.*``) lets the regex engine try every way to split a value among the ``.*``:
    for ``'%a%a%a%b'`` on a long value without a ``b``, that takes time with a power of the length of the value.
    Instead, the pattern is cut at every ``%`` into segments; a segment has a fixed length, since each of its
    characters, ``_`` included, matches exactly one character. Every segment between two ``%`` is searched for at
    its earliest position, ``(?>.*?seg)``: ``.*?`` skips as few characters as possible, and the atomic group
    ``(?>…)`` keeps the position once found, so the engine never comes back to try a later one. The earliest
    position is always the right one for ``LIKE``: it leaves the most room for the rest of the pattern. The last
    segment after a ``%`` must end the value, so it becomes ``.*seg`` (``fullmatch`` anchors it at the end).

    Before that, a run of the wildcards ``%`` and ``_`` with at least one ``%`` is rewritten into its ``_`` followed by
    one ``%``, e.g. ``'%_%_'`` into ``'__%'``, which matches the same strings; so no segment between two ``%`` is
    empty. An escaped ``%`` or ``_`` is a literal and ends such a run.

    :param pattern: The ``LIKE`` pattern.
    :param escape: The escape character, ``''`` for none, see :func:`check_escape`.
    :return: The regular expression, for ``re.fullmatch`` with ``re.DOTALL``.
    :raises ValueError: For an escape of more than one code point or a pattern that ends with the escape character.
    """
    check_escape(escape)
    tokens: list[tuple[bool, str]] = _like_tokens(pattern, escape)
    # each run of wildcards that holds a % becomes its _ followed by one %; the segments are cut at each %:
    segments: list[list[tuple[bool, str]]] = [[]]
    index: int = 0
    while index < len(tokens):
        end: int = index
        while end < len(tokens) and tokens[end][0]:
            end += 1
        run: list[tuple[bool, str]] = tokens[index:end]
        if any(character == "%" for _, character in run):
            segments[-1].extend(token for token in run if token[1] == "_")
            segments.append([])
        else:
            segments[-1].extend(run)
        if end < len(tokens):
            segments[-1].append(tokens[end])
        index = end + 1
    # translate each segment: _ becomes ., every literal code point is escaped:
    regexes: list[str] = [
        "".join(
            "." if wildcard else re.escape(character) for wildcard, character in segment
        )
        for segment in segments
    ]
    if len(regexes) == 1:
        return regexes[0]
    # the first segment starts the value, the middle ones are found at their earliest position, the last one ends it:
    middle: str = "".join(f"(?>.*?{regex})" for regex in regexes[1:-1])
    return regexes[0] + middle + ".*" + regexes[-1]


@functools.lru_cache(maxsize=1024)
def _compiled_like(pattern: str, escape: str) -> re.Pattern[str]:
    """The compiled regular expression of a LIKE pattern, kept for the next row with the same pattern.

    :param pattern: The pattern.
    :param escape: The escape character, ``''`` for none.
    :return: The compiled expression, see :func:`like_regex`.
    :raises ValueError: As :func:`like_regex`.
    """
    return re.compile(like_regex(pattern, escape), re.DOTALL)


def like(value: str | None, pattern: str | None, escape: str = "") -> bool:
    """``value LIKE pattern ESCAPE escape`` for a pattern known only per row, e.g. a column.

    :param value: The string to match.
    :param pattern: The pattern, see :func:`like_regex`.
    :param escape: The escape character, ``''`` for none.
    :return: Whether the whole value matches; false if the value or the pattern is ``None``.
    :raises TypeError: For a value or a pattern that is no string.
    :raises ValueError: As :func:`like_regex`.
    """
    if value is None or pattern is None:
        return False
    _check_string("LIKE", value)
    _check_string("LIKE", pattern)
    return _compiled_like(pattern, escape).fullmatch(value) is not None


def not_like(value: str | None, pattern: str | None, escape: str = "") -> bool:
    """Whether ``value LIKE pattern ESCAPE escape`` is FALSE, for a pattern known only per row, e.g. a column.

    :param value: The string to match.
    :param pattern: The pattern, see :func:`like_regex`.
    :param escape: The escape character, ``''`` for none.
    :return: Whether the whole value does not match; false if the value or the pattern is ``None``, as the result is
        then UNKNOWN.
    :raises TypeError: For a value or a pattern that is no string.
    :raises ValueError: As :func:`like_regex`.
    """
    if value is None or pattern is None:
        return False
    return not like(value, pattern, escape)
