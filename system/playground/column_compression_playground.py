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

"""Model of the column compression playground: a column, its three encodings, their sizes and their decoding.

A column is a list of values, all integers or all strings. Three lightweight compression schemes encode it:
dictionary encoding (the distinct values once, and a code per value), run-length encoding (RLE: runs of equal
neighbours as pairs (value, count)) and delta encoding (the first value, then the difference of every value to the one
before it). The size model stores every list of integers with one width for all its numbers, the uncompressed column
included (delta encoding stores its first value with the width of the column's values), and every string with 8 bits
per byte of its UTF-8 (Unicode Transformation Format, 8-bit) form plus an 8-bit length. Decoding is recorded as a
:class:`DecodeFrame` per value produced, with counters in each scheme's own units. The notebook
``Column-Compression-Playground.ipynb`` shows it.
"""

from __future__ import annotations

import math
import random
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import NamedTuple, Protocol

# a value of a column: an integer, or a string (a column holds only one of the two):
type Value = int | str

# how many values a column holds at most, how many characters (Unicode code points) a string has at most, and the
# largest absolute value of an integer:
MAX_VALUES: int = 60
MAX_STRING_LENGTH: int = 20
MAX_MAGNITUDE: int = 10**12
# a value that is an integer, maybe with a sign; only the digits 0 to 9, unlike int(), which also reads other scripts'
# digits and underscores ("1_000"):
INTEGER_TOKEN: re.Pattern[str] = re.compile(r"[+-]?[0-9]+")
# how many characters of a value a message shows at most:
SHORTENED_LENGTH: int = 12
# how many digits an integer out of range may have to be shown in full in its message (a shortened number would look
# like a smaller one, which may be in range):
SHOWN_DIGITS: int = 20

# the size model: bits per byte, and the length that precedes every string, in bits:
BITS_PER_BYTE: int = 8
LENGTH_BITS: int = 8

# the schemes, and the name of the column as stored without compression, as the comparison table names them:
DICTIONARY: str = "dictionary"
RUN_LENGTH: str = "RLE"
DELTA: str = "delta"
SCHEMES: tuple[str, ...] = (DICTIONARY, RUN_LENGTH, DELTA)
UNCOMPRESSED: str = "uncompressed"

# the name of the column uncompressed, whose size is counted like that of a list, and the names of the lists the
# encodings store, as the view titles them and the marks of a decode step name them:
COLUMN_PART: str = "column"
DICTIONARY_PART: str = "dictionary"
CODES_PART: str = "codes"
RUN_VALUES_PART: str = "run values"
COUNTS_PART: str = "counts"
FIRST_PART: str = "first value"
DIFFERENCES_PART: str = "differences"

# the lecture's table Colleagues(name, street, city), 12 rows (slides "02 Data Layouts", p53): its city and street
# columns, row by row:
COLLEAGUES_CITY: tuple[str, ...] = (
    "new york",
    "cuppertino",
    "saarbruecken",
    "saarbruecken",
    "new york",
    "cuppertino",
    "new york",
    "saarbruecken",
    "saarbruecken",
    "saarbruecken",
    "new york",
    "saarbruecken",
)
COLLEAGUES_STREET: tuple[str, ...] = (
    "narrowstreet",
    "macstreet",
    "longstreet",
    "unistreet",
    "msstreet",
    "meerweinstreet",
    "narrowstreet",
    "macstreet",
    "unistreet",
    "unistreet",
    "macstreet",
    "narrowstreet",
)
# the lecture's column someID, whose IDs (identifiers) the slides re-assign ("Re-Assign IDs", p70): dictionary encoding
# turns them into 0 1 2 3 4 5 6 5 7 2 8 9:
SOME_ID_VALUES: tuple[int, ...] = (
    22666,
    547437,
    34534534534,
    16123,
    3435,
    345,
    42,
    345,
    2345,
    34534534534,
    121,
    1594258976,
)
# the dictionary codes of the street and the city column (the street IDs and city IDs, p56) after the rows were sorted
# on (streetID, cityID), p66–67; RLE turns them into the slides' runs (0,3),(1,3),(2,1),(3,3),(4,1),(5,1) and
# (0,2),(2,1),(0,1),(1,1),(2,5),(0,1),(1,1):
SORTED_STREET_ID: tuple[int, ...] = (0, 0, 0, 1, 1, 1, 2, 3, 3, 3, 4, 5)
SORTED_CITY_ID: tuple[int, ...] = (0, 0, 2, 0, 1, 2, 2, 2, 2, 2, 0, 1)

# the presets: the lecture's columns, then columns generated from n and a seed, each with the property that lets one
# scheme win, and random numbers, which no scheme compresses unless they are sorted first; from n = 29 on, every seed
# from 0 to 199 shows this, while with fewer values chance has more say:
CITIES: str = "Colleagues.city (lecture)"
STREETS: str = "Colleagues.street (lecture)"
SOME_IDS: str = "someID (lecture)"
STREET_IDS: str = "streetID, rows sorted (lecture)"
CITY_IDS: str = "cityID, rows sorted (lecture)"
FEW_DISTINCT: str = "few distinct values"
LONG_RUNS: str = "long runs"
SMALL_GAPS: str = "sorted IDs, small gaps"
RANDOM_NUMBERS: str = "random numbers"
LECTURE_PRESETS: tuple[str, ...] = (CITIES, STREETS, SOME_IDS, STREET_IDS, CITY_IDS)
GENERATED_PRESETS: tuple[str, ...] = (
    FEW_DISTINCT,
    LONG_RUNS,
    SMALL_GAPS,
    RANDOM_NUMBERS,
)
PRESETS: tuple[str, ...] = LECTURE_PRESETS + GENERATED_PRESETS
# the presets that turn "sort first" off: their rows are already sorted on (streetID, cityID), and sorting the cityID
# column on its own would give other runs, (0,4),(1,2),(2,6):
PRESORTED_PRESETS: tuple[str, ...] = (STREET_IDS, CITY_IDS)
# the n and the seed the generated presets start with:
DEFAULT_COUNT: int = 24
DEFAULT_SEED: int = 1
# the values of the generated presets: the strings of "few distinct values"; the range of the run values of "long
# runs" and of "random numbers", and how long a run is; the range of the first ID and the gaps of "sorted IDs, small
# gaps":
FEW_DISTINCT_POOL: tuple[str, ...] = (
    "saarbruecken",
    "new york",
    "cuppertino",
    "kaiserslautern",
)
RUN_VALUE_LIMIT: int = 1000
MIN_RUN: int = 4
MAX_RUN: int = 8
RANDOM_LIMIT: int = 1_000_000
FIRST_ID_RANGE: tuple[int, int] = (100_000, 999_999)
MAX_GAP: int = 4


class Run(NamedTuple):
    """A run of equal neighbours, in the slides' notation (x,y): value x appears y times."""

    value: Value
    times: int


class Mark(NamedTuple):
    """A place of an encoded list that a decode step reads, or repeats a value from (the later values of an RLE run)."""

    # the list, one of the *_PART names:
    part: str
    # the position in it, from 0:
    position: int


class Count(NamedTuple):
    """A counter of a decode, in the unit of its scheme."""

    # the unit after 1 and after any other number, e.g. "code read" and "codes read":
    singular: str
    plural: str
    value: int

    def __str__(self) -> str:
        """The number with its unit, e.g. ``12 codes read`` or ``1 code read``."""
        return f"{self.value} {self.singular if self.value == 1 else self.plural}"


@dataclass(frozen=True)
class Part:
    """A list with its size under the model (see :attr:`bits`): a list that an encoding stores, or the uncompressed
    column (:data:`COLUMN_PART`), whose size is counted the same way."""

    # what the list is, one of the *_PART names:
    name: str
    values: tuple[Value, ...]
    # the bits of each number of a list of integers that does not take the width of its own numbers: delta encoding
    # stores its first value with the width of the column's values; None for the width of its own numbers:
    given_width: int | None = None

    @property
    def bits(self) -> int:
        """The size of the list in bits: its length times :attr:`given_width` if that is set, else see
        :func:`list_bits`."""
        if self.given_width is not None:
            return len(self.values) * self.given_width
        return list_bits(self.values)

    @property
    def width(self) -> int | None:
        """The bits of each number of a list of integers, None for a list of strings, whose strings differ in size."""
        numbers: list[int] | None = integers_or_none(self.values)
        if numbers is None:
            return None
        return integer_width(numbers) if self.given_width is None else self.given_width


@dataclass(frozen=True)
class DecodeFrame:
    """What the view shows after one step of decoding."""

    # what the step did:
    caption: str
    # the values produced so far, from the first one:
    output: tuple[Value, ...]
    # the counters after the step, in the units of the scheme:
    counts: tuple[Count, ...]
    # the places of the encoded lists the step read or repeated a value from:
    marks: frozenset[Mark] = frozenset()


class Encoding(Protocol):
    """An encoded column: the lists it stores, its size, and how decoding it produces the column again."""

    @property
    def scheme(self) -> str:
        """The compression scheme.

        @return: one of :data:`SCHEMES`
        """
        ...

    def parts(self) -> tuple[Part, ...]:
        """Returns the lists the encoding stores, in the order the view shows them.

        @return: the lists, each with its name and values
        """
        ...

    def size_bits(self) -> int:
        """Returns the size of the encoding under the model: the sum of the sizes of its lists (see :attr:`Part.bits`).

        @return: the size in bits
        """
        ...

    def decode(self) -> tuple[Value, ...]:
        """Decodes the whole column.

        @return: the values of the column that was encoded, in their order
        """
        ...

    def frames(self) -> tuple[DecodeFrame, ...]:
        """Returns the decoding of the whole column step by step: a start frame with no value produced and all counters
        at 0, then one frame per value produced. The last frame's output is :meth:`decode`'s result, and its counters
        are the totals of a full decode.

        @return: the frames, from the start to the last value
        """
        ...


@dataclass(frozen=True)
class DictionaryEncoding:
    """Dictionary encoding: the distinct values in the order of their first appearance, as on the slides, and for every
    value its code, the position of the value in the dictionary (positions are not stored).
    """

    dictionary: tuple[Value, ...]
    codes: tuple[int, ...]

    @property
    def scheme(self) -> str:
        """See :meth:`Encoding.scheme`."""
        return DICTIONARY

    def parts(self) -> tuple[Part, ...]:
        """See :meth:`Encoding.parts`."""
        return Part(DICTIONARY_PART, self.dictionary), Part(CODES_PART, self.codes)

    def size_bits(self) -> int:
        """See :meth:`Encoding.size_bits`."""
        return sum(part.bits for part in self.parts())

    def decode(self) -> tuple[Value, ...]:
        """See :meth:`Encoding.decode`."""
        return tuple(self.dictionary[code] for code in self.codes)

    def frames(self) -> tuple[DecodeFrame, ...]:
        """See :meth:`Encoding.frames`.

        Each step reads one code and looks it up in the dictionary; it counts codes read and dictionary lookups.
        """
        frames: list[DecodeFrame] = [
            DecodeFrame(
                f"Start: decode {plural(len(self.codes), 'code')} with a dictionary of "
                f"{plural(len(self.dictionary), 'value')}",
                (),
                dictionary_counts(0),
            )
        ]
        # one step per code: read it, look its value up, append the value:
        output: list[Value] = []
        for position, code in enumerate(self.codes):
            value: Value = self.dictionary[code]
            output.append(value)
            frames.append(
                DecodeFrame(
                    f"Read code {code}, look up entry {code} of the dictionary: {value_text(value)}, append it",
                    tuple(output),
                    dictionary_counts(len(output)),
                    frozenset(
                        {Mark(CODES_PART, position), Mark(DICTIONARY_PART, code)}
                    ),
                )
            )
        return tuple(frames)


@dataclass(frozen=True)
class RunLengthEncoding:
    """Run-length encoding (RLE): the runs of equal neighbours as pairs (value, count). The view shows the values and
    the counts as two lists, as the model stores them."""

    runs: tuple[Run, ...]

    @property
    def scheme(self) -> str:
        """See :meth:`Encoding.scheme`."""
        return RUN_LENGTH

    def parts(self) -> tuple[Part, ...]:
        """See :meth:`Encoding.parts`."""
        return (
            Part(RUN_VALUES_PART, tuple(run.value for run in self.runs)),
            Part(COUNTS_PART, tuple(run.times for run in self.runs)),
        )

    def size_bits(self) -> int:
        """See :meth:`Encoding.size_bits`."""
        return sum(part.bits for part in self.parts())

    def decode(self) -> tuple[Value, ...]:
        """See :meth:`Encoding.decode`."""
        return tuple(run.value for run in self.runs for _ in range(run.times))

    def frames(self) -> tuple[DecodeFrame, ...]:
        """See :meth:`Encoding.frames`.

        The first value of a run reads the run; the others repeat its value. It counts runs read (one more only on the
        first value of a run) and values produced.
        """
        frames: list[DecodeFrame] = [
            DecodeFrame(
                f"Start: decode {plural(len(self.runs), 'run')} (value, count)",
                (),
                run_length_counts(0, 0),
            )
        ]
        output: list[Value] = []
        for index, run in enumerate(self.runs):
            # both lists hold the run at the same position:
            marks: frozenset[Mark] = frozenset(
                {Mark(RUN_VALUES_PART, index), Mark(COUNTS_PART, index)}
            )
            for repeat in range(run.times):
                output.append(run.value)
                # the first value of the run reads it, the others repeat its value:
                caption: str = (
                    f"Read run {index}: ({value_text(run.value)}, {run.times}), append {value_text(run.value)} "
                    f"(1 of {run.times})"
                    if repeat == 0
                    else f"Append {value_text(run.value)} again ({repeat + 1} of {run.times}), from run {index}"
                )
                frames.append(
                    DecodeFrame(
                        caption,
                        tuple(output),
                        run_length_counts(index + 1, len(output)),
                        marks,
                    )
                )
        return tuple(frames)


@dataclass(frozen=True)
class DeltaEncoding:
    """Delta encoding of a column of integers: the first value, with the width of the column's values, then the
    difference of every value to the one before it (negative where a value is smaller than the one before).
    """

    first: int
    differences: tuple[int, ...]

    @property
    def scheme(self) -> str:
        """See :meth:`Encoding.scheme`."""
        return DELTA

    def parts(self) -> tuple[Part, ...]:
        """See :meth:`Encoding.parts`.

        The first value takes the width of the column's values, as in the uncompressed column, not a width of its
        own, so that delta encoding gains no bits on it that the column does not have.
        """
        column_width: int = integer_width(self.decode())
        return (
            Part(FIRST_PART, (self.first,), column_width),
            Part(DIFFERENCES_PART, self.differences),
        )

    def size_bits(self) -> int:
        """See :meth:`Encoding.size_bits`."""
        return sum(part.bits for part in self.parts())

    def decode(self) -> tuple[int, ...]:
        """See :meth:`Encoding.decode`."""
        values: list[int] = [self.first]
        current: int = self.first
        for difference in self.differences:
            current += difference
            values.append(current)
        return tuple(values)

    def frames(self) -> tuple[DecodeFrame, ...]:
        """See :meth:`Encoding.frames`.

        The first step reads the first value; every later step reads a difference and adds it to the value before. It
        counts numbers read and additions.
        """
        # the start, then the first value, which is read as it is:
        frames: list[DecodeFrame] = [
            DecodeFrame(
                f"Start: decode the first value and {plural(len(self.differences), 'difference')}",
                (),
                delta_counts(0, 0),
            ),
            DecodeFrame(
                f"Read the first value {self.first}, append it",
                (self.first,),
                delta_counts(1, 0),
                frozenset({Mark(FIRST_PART, 0)}),
            ),
        ]
        # one step per difference: read it and add it to the value before:
        current: int = self.first
        output: list[Value] = [self.first]
        for index, difference in enumerate(self.differences):
            before: int = current
            current += difference
            output.append(current)
            sign: str = "-" if difference < 0 else "+"
            frames.append(
                DecodeFrame(
                    f"Read difference {difference:+d}: {before} {sign} {abs(difference)} = {current}, append it",
                    tuple(output),
                    delta_counts(len(output), len(output) - 1),
                    frozenset({Mark(DIFFERENCES_PART, index)}),
                )
            )
        return tuple(frames)


def dictionary_counts(codes: int) -> tuple[Count, ...]:
    """Returns the counters of dictionary decoding.

    @param codes: how many codes were read; each was looked up once
    @return: codes read and dictionary lookups
    """
    return Count("code read", "codes read", codes), Count("lookup", "lookups", codes)


def run_length_counts(runs: int, values: int) -> tuple[Count, ...]:
    """Returns the counters of RLE decoding.

    @param runs: how many runs were read
    @param values: how many values were produced
    @return: runs read and values produced
    """
    return Count("run read", "runs read", runs), Count(
        "value produced", "values produced", values
    )


def delta_counts(numbers: int, additions: int) -> tuple[Count, ...]:
    """Returns the counters of delta decoding.

    @param numbers: how many numbers were read, the first value and the differences
    @param additions: how many differences were added
    @return: numbers read and additions
    """
    return Count("number read", "numbers read", numbers), Count(
        "addition", "additions", additions
    )


def plural(count: int, noun: str) -> str:
    """Writes a count with its noun.

    @param count: the count
    @param noun: the noun in the singular, which takes an "s" in the plural
    @return: e.g. ``1 value`` or ``4 values``
    """
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def value_text(value: Value) -> str:
    """Writes a value for a caption.

    @param value: the value
    @return: an integer as it is, a string in double quotes, so that spaces in it show (``"new york"``)
    """
    return str(value) if isinstance(value, int) else f'"{value}"'


def shorten(token: str) -> str:
    """Shortens a value of the input text for a message.

    @param token: the value
    @return: the value, or its first :data:`SHORTENED_LENGTH` characters and an ellipsis if it is longer
    """
    if len(token) <= SHORTENED_LENGTH:
        return token
    return token[:SHORTENED_LENGTH] + "…"


def parse_integer(token: str) -> int:
    """Reads an integer of the input text.

    @param token: a value that matches :data:`INTEGER_TOKEN`
    @return: the integer
    @raise ValueError: with a message for the reader if its absolute value is larger than :data:`MAX_MAGNITUDE`
    """
    # the digits without sign and leading zeros ("0" for zero) decide the length check, so that int() never sees a
    # long token (it refuses more than 4300 digits with a message meant for programmers); the minus is put back:
    digits: str = token.lstrip("+-").lstrip("0") or "0"
    signed_digits: str = ("-" if token.startswith("-") else "") + digits
    if len(digits) > len(str(MAX_MAGNITUDE)) or int(digits) > MAX_MAGNITUDE:
        # the number in full, or, if it is very long, its count of digits; cut short, it would look in range:
        shown: str = (
            signed_digits
            if len(digits) <= SHOWN_DIGITS
            else f"A number of {len(digits)} digits"
        )
        raise ValueError(f"{shown} is out of range: integers go from -10^12 to 10^12.")
    return int(signed_digits)


def parse_column(text: str) -> tuple[Value, ...]:
    """Reads a column from a text of values separated by commas.

    Spaces around a value are trimmed, spaces inside it stay (``new york`` is one value). The column is a column of
    integers if every value is an integer (see :data:`INTEGER_TOKEN`), else a column of strings, in which numbers are
    strings too.

    @param text: e.g. ``new york, cuppertino, new york`` or ``22666, 547437, 345``
    @return: the values in their order: all integers or all strings
    @raise ValueError: with a message for the reader if the text holds no value, more than :data:`MAX_VALUES` values or
        an empty value, if an integer of a column of integers is out of range (see :func:`parse_integer`), or if a
        string of a column of strings has more than :data:`MAX_STRING_LENGTH` characters or cannot be stored as UTF-8
    """
    # no value at all, or too many:
    if not text.strip():
        raise ValueError(
            "Type at least one value, e.g. new york, cuppertino, new york."
        )
    tokens: list[str] = [token.strip() for token in text.split(",")]
    if len(tokens) > MAX_VALUES:
        raise ValueError(
            f"{len(tokens)} values are too many: the playground takes at most {MAX_VALUES}."
        )
    # an empty value: two commas with nothing between them, or a comma at the start or the end:
    for position, token in enumerate(tokens, start=1):
        if not token:
            raise ValueError(
                f"Value {position} of {len(tokens)} is empty: write a value between every two commas."
            )
    # a column of integers if every value is one; an integer out of range is an error, not a string:
    if all(INTEGER_TOKEN.fullmatch(token) for token in tokens):
        return tuple(parse_integer(token) for token in tokens)
    # a column of strings: every string storable as UTF-8 (a lone surrogate, one half of a pair of code points that
    # only together form a character, is not) and short enough:
    for position, token in enumerate(tokens, start=1):
        try:
            token.encode("utf-8")
        except UnicodeEncodeError as error:
            raise ValueError(
                f"Value {position} of {len(tokens)} holds a character that UTF-8 cannot store."
            ) from error
        if len(token) > MAX_STRING_LENGTH:
            raise ValueError(
                f"Value {position} of {len(tokens)}, {shorten(token)}, is too long: a value has at most "
                f"{MAX_STRING_LENGTH} characters."
            )
    return tuple(tokens)


def format_column(values: Sequence[Value]) -> str:
    """Writes a column as the input text shows it, so that :func:`parse_column` reads it back.

    @param values: the values
    @return: the values separated by a comma and a space, e.g. ``new york, cuppertino``
    """
    return ", ".join(str(value) for value in values)


def integers_or_none(values: Sequence[Value]) -> list[int] | None:
    """Returns the values of a list of integers.

    @param values: a list of integers or a list of strings
    @return: the integers; None if the list holds a string. An empty list counts as a list of integers
    """
    numbers: list[int] = [value for value in values if isinstance(value, int)]
    return numbers if len(numbers) == len(values) else None


def is_integer_column(values: Sequence[Value]) -> bool:
    """Tells a column of integers from a column of strings.

    @param values: the column, at least one value
    @return: whether every value is an integer
    """
    return integers_or_none(values) is not None


def integer_width(numbers: Sequence[int]) -> int:
    """Returns the width of a list of integers under the model: one width for all its numbers, the bits of the largest
    absolute value (at least 1, so that 0 takes 1 bit), plus a sign bit if any number is negative.

    @param numbers: the list
    @return: the bits per number, e.g. 3 for [0, 5] and 4 + 1 = 5 for [-8, 3]; 0 for an empty list
    """
    if not numbers:
        return 0
    largest: int = max(abs(number) for number in numbers)
    sign: int = 1 if any(number < 0 for number in numbers) else 0
    return max(1, largest.bit_length()) + sign


def string_bits(value: str) -> int:
    """Returns the size of a string under the model: 8 bits per byte of its UTF-8 form, plus an 8-bit length.

    @param value: the string
    @return: the size in bits, e.g. 8 · 8 + 8 = 72 for "new york" and 8 · 12 + 8 = 104 for "saarbrücken" (11
        characters, 12 bytes, as ü takes two)
    """
    return BITS_PER_BYTE * len(value.encode("utf-8")) + LENGTH_BITS


def list_bits(values: Sequence[Value]) -> int:
    """Returns the size of a list under the model: a list of integers takes its length times its width (see
    :func:`integer_width`), a list of strings the sum of their sizes (see :func:`string_bits`). The length of the list
    and its width are not counted.

    @param values: a list of integers or a list of strings
    @return: the size in bits; 0 for an empty list
    """
    numbers: list[int] | None = integers_or_none(values)
    if numbers is not None:
        return len(numbers) * integer_width(numbers)
    return sum(string_bits(str(value)) for value in values)


def size_bytes(bits: int) -> int:
    """Returns how many whole bytes a number of bits takes.

    @param bits: the size in bits
    @return: the bits divided by 8, rounded up
    """
    return math.ceil(bits / BITS_PER_BYTE)


def dictionary_encode(values: Sequence[Value]) -> DictionaryEncoding:
    """Encodes a column with a dictionary.

    @param values: the column
    @return: its distinct values in the order of their first appearance, and for every value its code
    """
    # a dict keeps the order in which its keys were added, which is the order of first appearance:
    codes_of: dict[Value, int] = {}
    codes: list[int] = []
    for value in values:
        codes.append(codes_of.setdefault(value, len(codes_of)))
    return DictionaryEncoding(tuple(codes_of), tuple(codes))


def run_length_encode(values: Sequence[Value]) -> RunLengthEncoding:
    """Encodes a column with RLE (run-length encoding).

    @param values: the column
    @return: its runs of equal neighbours, from the first value on
    """
    runs: list[Run] = []
    for value in values:
        # a value equal to its left neighbour lengthens that run; any other value starts a new one:
        if runs and runs[-1].value == value:
            runs[-1] = Run(value, runs[-1].times + 1)
        else:
            runs.append(Run(value, 1))
    return RunLengthEncoding(tuple(runs))


def delta_encode(values: Sequence[Value]) -> DeltaEncoding:
    """Encodes a column of integers with delta encoding.

    @param values: the column, at least one value
    @return: its first value and the differences of every later value to the one before it
    @raise ValueError: if the column is a column of strings
    """
    numbers: list[int] | None = integers_or_none(values)
    if numbers is None:
        raise ValueError("Delta encoding needs a column of integers.")
    return DeltaEncoding(
        numbers[0],
        tuple(after - before for before, after in zip(numbers, numbers[1:])),
    )


def applicable_schemes(values: Sequence[Value]) -> tuple[str, ...]:
    """Returns the schemes that can encode a column.

    @param values: the column
    @return: all :data:`SCHEMES` for a column of integers; dictionary encoding and RLE for a column of strings
    """
    if is_integer_column(values):
        return SCHEMES
    return tuple(scheme for scheme in SCHEMES if scheme != DELTA)


def encode(scheme: str, values: Sequence[Value]) -> Encoding:
    """Encodes a column with a scheme.

    @param scheme: one of :data:`SCHEMES`
    @param values: the column, at least one value
    @return: the encoding
    @raise ValueError: if the scheme is unknown, or if it is delta encoding and the column a column of strings
    """
    if scheme == DICTIONARY:
        return dictionary_encode(values)
    if scheme == RUN_LENGTH:
        return run_length_encode(values)
    if scheme == DELTA:
        return delta_encode(values)
    raise ValueError(f"The scheme must be one of {SCHEMES}, got {scheme!r}.")


def prepare(values: Sequence[Value], sort_first: bool) -> tuple[Value, ...]:
    """Returns the column that is encoded: the input, or with "sort first" the input sorted (integers by value,
    strings by their Unicode code points, so that "Z" comes before "a").

    @param values: the input, all integers or all strings
    @param sort_first: whether to sort it first
    @return: the column
    """
    return tuple(sorted(values)) if sort_first else tuple(values)


@dataclass(frozen=True)
class ComparisonRow:
    """A row of the comparison table: the column uncompressed, or one scheme."""

    # UNCOMPRESSED or one of SCHEMES:
    scheme: str
    bits: int
    # the uncompressed size divided by this size, both in bits (1 for the uncompressed column):
    ratio: float
    # the work of a full decode: its counters in the units of the scheme, e.g. "12 codes read, 12 lookups":
    decode_work: str

    @property
    def bytes(self) -> int:
        """The size in whole bytes (see :func:`size_bytes`)."""
        return size_bytes(self.bits)


def compare(values: Sequence[Value]) -> tuple[ComparisonRow, ...]:
    """Compares the column uncompressed with every scheme that can encode it.

    @param values: the column, at least one value
    @return: the uncompressed column first, whose decode reads every value, then the schemes in the order of
        :data:`SCHEMES`, each with the counters of its last decode frame
    """
    uncompressed: int = list_bits(values)
    rows: list[ComparisonRow] = [
        ComparisonRow(
            UNCOMPRESSED, uncompressed, 1.0, f"{plural(len(values), 'value')} read"
        )
    ]
    # each scheme with its size, its ratio and the counters after the last value:
    for scheme in applicable_schemes(values):
        encoding: Encoding = encode(scheme, values)
        bits: int = encoding.size_bits()
        totals: tuple[Count, ...] = encoding.frames()[-1].counts
        rows.append(
            ComparisonRow(
                scheme,
                bits,
                uncompressed / bits,
                ", ".join(str(count) for count in totals),
            )
        )
    return tuple(rows)


def best_scheme(values: Sequence[Value]) -> str:
    """Returns the scheme that encodes a column in the fewest bits.

    @param values: the column, at least one value
    @return: one of :data:`SCHEMES`; of schemes with the same size, the first in :data:`SCHEMES`
    """
    rows: list[ComparisonRow] = [
        row for row in compare(values) if row.scheme != UNCOMPRESSED
    ]
    return min(rows, key=lambda row: row.bits).scheme


def preset_values(
    name: str, count: int = DEFAULT_COUNT, seed: int = DEFAULT_SEED
) -> tuple[Value, ...]:
    """Returns the column of a preset.

    @param name: one of :data:`PRESETS`
    @param count: n, the number of values of a generated preset (one of :data:`GENERATED_PRESETS`)
    @param seed: the seed of the random draw of a generated preset
    @return: a lecture column; or ``count`` values drawn with ``random.Random(seed)``: strings drawn from a few
        (few distinct values), runs of 4 to 8 equal integers below 1000 (long runs), IDs that grow by 1 to 4 from a
        random six-digit start (sorted IDs, small gaps), or integers below one million (random numbers)
    @raise ValueError: if the name is not a preset, or ``count`` is not between 1 and :data:`MAX_VALUES` for a
        generated preset
    """
    # the lecture's columns as they are:
    lecture: dict[str, tuple[Value, ...]] = {
        CITIES: COLLEAGUES_CITY,
        STREETS: COLLEAGUES_STREET,
        SOME_IDS: SOME_ID_VALUES,
        STREET_IDS: SORTED_STREET_ID,
        CITY_IDS: SORTED_CITY_ID,
    }
    if name in lecture:
        return lecture[name]
    if name not in GENERATED_PRESETS:
        raise ValueError(f"The preset must be one of {PRESETS}, got {name!r}.")
    if not 1 <= count <= MAX_VALUES:
        raise ValueError(f"n goes from 1 to {MAX_VALUES}, got {count}.")
    generator: random.Random = random.Random(seed)
    # few distinct strings in random order, so that equal values repeat often but seldom form long runs:
    if name == FEW_DISTINCT:
        return tuple(generator.choice(FEW_DISTINCT_POOL) for _ in range(count))
    # runs of equal integers, the last one cut at n:
    if name == LONG_RUNS:
        runs: list[int] = []
        while len(runs) < count:
            runs += [generator.randrange(RUN_VALUE_LIMIT)] * generator.randint(
                MIN_RUN, MAX_RUN
            )
        return tuple(runs[:count])
    # IDs that grow by small gaps from a large start:
    if name == SMALL_GAPS:
        ids: list[int] = [generator.randint(*FIRST_ID_RANGE)]
        while len(ids) < count:
            ids.append(ids[-1] + generator.randint(1, MAX_GAP))
        return tuple(ids)
    # random numbers:
    return tuple(generator.randrange(RANDOM_LIMIT) for _ in range(count))
