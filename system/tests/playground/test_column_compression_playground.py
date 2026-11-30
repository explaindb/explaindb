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
"""Tests for the column compression playground's model: the input text, the presets, the encodings, their sizes,
their decoding, and the numbers the notebook quotes from them."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from typing import Any

from system.playground.column_compression_playground import (
    CITIES,
    CITY_IDS,
    CODES_PART,
    COLLEAGUES_CITY,
    COLLEAGUES_STREET,
    COLUMN_PART,
    COUNTS_PART,
    DEFAULT_COUNT,
    DEFAULT_SEED,
    DELTA,
    DICTIONARY,
    DICTIONARY_PART,
    DIFFERENCES_PART,
    FEW_DISTINCT,
    FIRST_PART,
    GENERATED_PRESETS,
    LECTURE_PRESETS,
    LONG_RUNS,
    MAX_MAGNITUDE,
    MAX_STRING_LENGTH,
    MAX_VALUES,
    PRESETS,
    RANDOM_NUMBERS,
    RUN_LENGTH,
    RUN_VALUES_PART,
    SCHEMES,
    SMALL_GAPS,
    SOME_IDS,
    STREET_IDS,
    STREETS,
    UNCOMPRESSED,
    ComparisonRow,
    DecodeFrame,
    Encoding,
    Mark,
    Part,
    Run,
    Value,
    applicable_schemes,
    best_scheme,
    compare,
    delta_encode,
    dictionary_encode,
    encode,
    format_column,
    integer_width,
    list_bits,
    parse_column,
    prepare,
    preset_values,
    run_length_encode,
    size_bytes,
    string_bits,
)

# a short string column for the hand-checked sizes of dictionary encoding and RLE (run-length encoding): two runs of
# two distinct strings:
SHORT_STRINGS: tuple[str, ...] = ("ab", "ab", "ab", "c", "c")
# a short integer column for the hand-checked size of delta encoding: its differences 3, -2 and 0 need a sign bit:
SHORT_INTEGERS: tuple[int, ...] = (100, 103, 101, 101)
# the notebook that explains the playground, whose texts quote numbers of the model:
NOTEBOOK: Path = (
    Path(__file__).parents[3] / "notebooks" / "Column-Compression-Playground.ipynb"
)
# the most characters a caption has: 110 characters fit on one line of a notebook of normal width, the same limit as
# MAX_CAPTION_LENGTH in test_replacement_selection_playground.py; the view keeps room for two lines (see
# CAPTION_HEIGHT in column_compression_widgets.py), so a caption still fits in a narrow window:
MAX_CAPTION_LENGTH: int = 110
# the n of the generated presets whose properties the tests check besides the default n, and the seeds: for n of 29 or
# more, each of the seeds 0 to 199 shows the property, while a small n can miss it by chance:
OTHER_COUNTS: tuple[int, ...] = (30, 45, MAX_VALUES)
OTHER_SEEDS: range = range(10)
# the n from which on every win and loss that the notebook's "Which column suits which scheme" claims holds for each
# of the seeds 0 to 199, as the notebook and the comment on the presets in column_compression_playground.py say, and
# these seeds:
RELIABLE_COUNT: int = 29
SWEEP_SEEDS: range = range(200)


def schemes_for(column: tuple[Value, ...]) -> tuple[str, ...]:
    """Returns the schemes a test encodes a column with: all three for a column of integers, dictionary encoding and
    RLE (run-length encoding) for a column of strings, which delta encoding cannot encode.
    """
    if all(isinstance(value, int) for value in column):
        return (DICTIONARY, RUN_LENGTH, DELTA)
    return (DICTIONARY, RUN_LENGTH)


def row_of(rows: tuple[ComparisonRow, ...], scheme: str) -> ComparisonRow:
    """Returns the only row of the comparison table for ``scheme``."""
    found: list[ComparisonRow] = [row for row in rows if row.scheme == scheme]
    if len(found) != 1:
        raise AssertionError(f"{len(found)} rows of the comparison are for {scheme!r}")
    return found[0]


def counter_values(frame: DecodeFrame) -> list[int]:
    """Returns the numbers of the counters of a decode frame, in their order."""
    return [count.value for count in frame.counts]


def notebook_text(heading: str) -> str:
    """Returns the one Markdown cell of the notebook whose first line is ``heading``, with every run of spaces and line
    breaks turned into one space, so that a phrase is found although the cell breaks its lines.
    """
    cells: list[dict[str, Any]] = json.loads(NOTEBOOK.read_text(encoding="utf-8"))[
        "cells"
    ]
    found: list[str] = [
        " ".join("".join(cell["source"]).split())
        for cell in cells
        if cell["cell_type"] == "markdown"
        and "".join(cell["source"]).splitlines()[:1] == [heading]
    ]
    if len(found) != 1:
        raise AssertionError(f"{len(found)} Markdown cells start with {heading!r}")
    return found[0]


def bits_of(column: tuple[Value, ...]) -> dict[str, int]:
    """Returns the size in bits of a column uncompressed and under every scheme that can encode it, by scheme."""
    return {row.scheme: row.bits for row in compare(column)}


def sizes_of(column: tuple[Value, ...]) -> dict[str, int]:
    """Returns the same sizes as :func:`bits_of`, but without the decode frames that :func:`compare` builds, so that
    a test can size thousands of columns quickly."""
    bits: dict[str, int] = {UNCOMPRESSED: list_bits(column)}
    for scheme in applicable_schemes(column):
        bits[scheme] = encode(scheme, column).size_bits()
    return bits


def smallest_scheme(bits: dict[str, int]) -> str:
    """Returns the scheme of the fewest bits among the sizes of :func:`sizes_of`; of schemes with the same size, the
    first in SCHEMES, as :func:`best_scheme` chooses."""
    return min((scheme for scheme in SCHEMES if scheme in bits), key=bits.__getitem__)


def runs_text(runs: tuple[Run, ...]) -> str:
    """Writes runs in the slides' notation, without spaces, e.g. ``(0,4),(1,2),(2,6)``."""
    return ",".join(f"({run.value},{run.times})" for run in runs)


class LectureColumnsTest(unittest.TestCase):
    """The columns of the lecture's slides and the dictionaries and runs the slides show for them."""

    def test_dictionaries_and_codes_of_the_slides(self) -> None:
        """Dictionary encoding turns Colleagues.city, Colleagues.street and someID into the slides' dictionaries, in
        the order of first appearance, and the slides' codes.

        Would fail if the dictionary were sorted instead of kept in the order of first appearance, if a repeated value
        got a new code, or if a preset held another column than the slides.
        """
        # Colleagues.city: three cities, the code of a city is its position in the dictionary:
        city = dictionary_encode(preset_values(CITIES))
        self.assertEqual(("new york", "cuppertino", "saarbruecken"), city.dictionary)
        self.assertEqual((0, 1, 2, 2, 0, 1, 0, 2, 2, 2, 0, 2), city.codes)
        # Colleagues.street: six streets:
        street = dictionary_encode(preset_values(STREETS))
        self.assertEqual(
            (
                "narrowstreet",
                "macstreet",
                "longstreet",
                "unistreet",
                "msstreet",
                "meerweinstreet",
            ),
            street.dictionary,
        )
        self.assertEqual((0, 1, 2, 3, 4, 5, 0, 1, 3, 3, 1, 0), street.codes)
        # someID: the ten distinct IDs (identifiers) get the codes 0 to 9, the repeated 345 and 34534534534 their old
        # codes 5 and 2:
        some_id = dictionary_encode(preset_values(SOME_IDS))
        self.assertEqual((0, 1, 2, 3, 4, 5, 6, 5, 7, 2, 8, 9), some_id.codes)

    def test_runs_of_the_slides(self) -> None:
        """RLE (run-length encoding) turns the streetID and cityID presets into the slides' runs (value, count).

        Would fail if a value equal to its left neighbour started a new run instead of lengthening it, or if a run
        were cut short or counted one too many.
        """
        # streetID: six runs, one per street:
        self.assertEqual(
            (Run(0, 3), Run(1, 3), Run(2, 1), Run(3, 3), Run(4, 1), Run(5, 1)),
            run_length_encode(preset_values(STREET_IDS)).runs,
        )
        # cityID: seven runs, as the rows are sorted on the street first:
        self.assertEqual(
            (
                Run(0, 2),
                Run(2, 1),
                Run(0, 1),
                Run(1, 1),
                Run(2, 5),
                Run(0, 1),
                Run(1, 1),
            ),
            run_length_encode(preset_values(CITY_IDS)).runs,
        )

    def test_id_presets_are_the_codes_of_the_sorted_rows(self) -> None:
        """The streetID and cityID presets are the dictionary codes of Colleagues.street and Colleagues.city after
        the rows were sorted on (streetID, cityID).

        Would fail if a preset held the codes of the unsorted rows, of rows sorted on another key, or of one column
        sorted on its own.
        """
        # the dictionary codes of both columns, row by row:
        street_ids: tuple[int, ...] = dictionary_encode(COLLEAGUES_STREET).codes
        city_ids: tuple[int, ...] = dictionary_encode(COLLEAGUES_CITY).codes
        # sort the rows, as pairs (streetID, cityID), and split them into the two columns again:
        rows: list[tuple[int, int]] = sorted(zip(street_ids, city_ids))
        self.assertEqual(tuple(street for street, _ in rows), preset_values(STREET_IDS))
        self.assertEqual(tuple(city for _, city in rows), preset_values(CITY_IDS))


class RoundTripTest(unittest.TestCase):
    """Decoding gives back the column that was encoded."""

    def test_decode_returns_the_column(self) -> None:
        """Every scheme's decode returns the encoded column, for the lecture presets and the generated presets at
        the default n and seed; delta encoding only for the columns of integers.

        Would fail if a code looked up the wrong dictionary entry, if a run were repeated a wrong number of times, if
        a difference were added to the wrong value, or if ``encode`` chose another scheme than the one asked for.
        """
        for name in LECTURE_PRESETS + GENERATED_PRESETS:
            column: tuple[Value, ...] = preset_values(name)
            for scheme in schemes_for(column):
                with self.subTest(preset=name, scheme=scheme):
                    # encode with the scheme asked for, then decode:
                    encoding: Encoding = encode(scheme, column)
                    self.assertEqual(scheme, encoding.scheme)
                    self.assertEqual(column, encoding.decode())

    def test_text_round_trip(self) -> None:
        """Reading the text that ``format_column`` writes for a preset gives back the preset's column, the same
        values of the same type in the same order.

        Would fail if ``format_column`` wrote another separator than ``parse_column`` reads, if the space in
        "new york" split the value, or if an integer column were read back as strings.
        """
        for name in PRESETS:
            with self.subTest(preset=name):
                column: tuple[Value, ...] = preset_values(name)
                self.assertEqual(column, parse_column(format_column(column)))


class SizeTest(unittest.TestCase):
    """The sizes of small columns, checked by hand against the size model."""

    def test_uncompressed_size(self) -> None:
        """An uncompressed column of integers takes its length times one width, with a sign bit if a number is
        negative; a column of strings takes 8 bits per byte of each string plus an 8-bit length.

        Would fail if the sign bit were left out, if each number got its own width, or if the length of a string
        were not counted.
        """
        # integers: the largest absolute value 6 = 110 in binary takes 3 bits, -5 adds a sign bit, so 3 × 4 = 12
        # bits, 2 bytes:
        integers: tuple[int, ...] = (6, -5, 0)
        self.assertEqual(4, integer_width(integers))
        self.assertEqual(12, list_bits(integers))
        self.assertEqual(2, size_bytes(12))
        # strings: "ab" takes 8 · 2 + 8 = 24 bits, "c" takes 8 · 1 + 8 = 16 bits, so 3 · 24 + 2 · 16 = 104 bits, 13
        # bytes:
        self.assertEqual((24, 16), (string_bits("ab"), string_bits("c")))
        row: ComparisonRow = row_of(compare(SHORT_STRINGS), UNCOMPRESSED)
        self.assertEqual((104, 13, 1.0), (row.bits, row.bytes, row.ratio))

    def test_dictionary_size(self) -> None:
        """Dictionary encoding takes the size of its dictionary plus the size of its codes.

        Would fail if the dictionary or the codes were left out of the size, or if the codes took more bits than
        the largest code needs.
        """
        # the dictionary "ab", "c" takes 24 + 16 = 40 bits; the codes 0 0 0 1 1 take 1 bit each, 5 bits; together
        # 45 bits, 6 bytes (45 / 8 = 5.6, rounded up), ratio 104 / 45:
        encoding: Encoding = encode(DICTIONARY, SHORT_STRINGS)
        self.assertEqual([40, 5], [part.bits for part in encoding.parts()])
        self.assertEqual(45, encoding.size_bits())
        row: ComparisonRow = row_of(compare(SHORT_STRINGS), DICTIONARY)
        self.assertEqual((45, 6), (row.bits, row.bytes))
        self.assertAlmostEqual(104 / 45, row.ratio)

    def test_run_length_size(self) -> None:
        """RLE (run-length encoding) takes the size of the values of its runs plus the size of their counts.

        Would fail if the counts were left out of the size, or if the run values were counted once per value of the
        column instead of once per run.
        """
        # the run values "ab", "c" take 24 + 16 = 40 bits; the counts 3 = 11 in binary and 2 take 2 bits each, 4
        # bits; together 44 bits, 6 bytes (44 / 8 = 5.5, rounded up), ratio 104 / 44:
        encoding: Encoding = encode(RUN_LENGTH, SHORT_STRINGS)
        self.assertEqual([40, 4], [part.bits for part in encoding.parts()])
        self.assertEqual(44, encoding.size_bits())
        row: ComparisonRow = row_of(compare(SHORT_STRINGS), RUN_LENGTH)
        self.assertEqual((44, 6), (row.bits, row.bytes))
        self.assertAlmostEqual(104 / 44, row.ratio)

    def test_delta_size(self) -> None:
        """Delta encoding takes the first value, with the width of the column's values, plus the differences with
        one width, with a sign bit if a difference is negative.

        Would fail if the first value took the width of the differences, if the sign bit of the negative difference
        were left out, or if the differences were computed to the first value instead of to the value before.
        """
        # the first value takes the 7 bits of the column's values (100 = 1100100 and 103 = 1100111 in binary); the
        # differences 3, -2, 0 take 2 bits for 3 = 11 in binary plus a sign bit, 3 · 3 = 9 bits; together 16 bits, 2
        # bytes:
        encoding: Encoding = encode(DELTA, SHORT_INTEGERS)
        self.assertEqual(
            [(100,), (3, -2, 0)], [part.values for part in encoding.parts()]
        )
        self.assertEqual([7, 9], [part.bits for part in encoding.parts()])
        self.assertEqual(16, encoding.size_bits())
        # uncompressed, the four numbers take 7 bits each (103 = 1100111 in binary), 28 bits, so the ratio is
        # 28 / 16 = 1.75:
        rows: tuple[ComparisonRow, ...] = compare(SHORT_INTEGERS)
        self.assertEqual(28, row_of(rows, UNCOMPRESSED).bits)
        row: ComparisonRow = row_of(rows, DELTA)
        self.assertEqual((16, 2, 1.75), (row.bits, row.bytes, row.ratio))

    def test_first_value_takes_the_column_width(self) -> None:
        """Delta encoding stores its first value with the width of the column's values, not with a width of its own:
        in the column 0, 64, the first value 0 takes the 7 bits of 64 = 1000000 in binary, and the difference 64 takes
        7 bits too, so delta encoding takes 14 bits, as many as the column.

        Would fail if the first value took its own width, 1 bit for 0, so that delta encoding seemed to save 6 bits on
        a column whose only difference is as wide as its values.
        """
        # the first value and the difference, each with 7 bits:
        encoding: Encoding = encode(DELTA, (0, 64))
        self.assertEqual(
            [(FIRST_PART, (0,), 7, 7), (DIFFERENCES_PART, (64,), 7, 7)],
            [
                (part.name, part.values, part.width, part.bits)
                for part in encoding.parts()
            ],
        )
        # as many bits as the column:
        bits: dict[str, int] = bits_of((0, 64))
        self.assertEqual((14, 14), (bits[UNCOMPRESSED], bits[DELTA]))


class BestSchemeTest(unittest.TestCase):
    """Each generated preset shows the property that lets one scheme win."""

    def test_each_generated_preset_is_won_by_its_scheme(self) -> None:
        """At the default n and seed and with "sort first" off, few distinct values are won by dictionary encoding,
        long runs by RLE (run-length encoding), and sorted IDs (identifiers) with small gaps by delta encoding; each
        winner takes fewer bits than the uncompressed column.

        Would fail if a generator lost the property its preset is named after, e.g. if the runs of "long runs" were
        too short for RLE to win, if ``best_scheme`` chose the largest encoding instead of the smallest, or if the
        winner were only the smallest of the schemes but still larger than the column itself.
        """
        # the scheme each preset is meant to show:
        expected: dict[str, str] = {
            FEW_DISTINCT: DICTIONARY,
            LONG_RUNS: RUN_LENGTH,
            SMALL_GAPS: DELTA,
        }
        for name, scheme in expected.items():
            with self.subTest(preset=name):
                # the column at the default n and seed, as it is, is won by that scheme:
                column: tuple[Value, ...] = prepare(
                    preset_values(name), sort_first=False
                )
                self.assertEqual(scheme, best_scheme(column))
                # and the winner is smaller than the column itself:
                bits: dict[str, int] = bits_of(column)
                self.assertLess(bits[scheme], bits[UNCOMPRESSED])

    def test_random_numbers_grow_under_every_scheme(self) -> None:
        """At the default n and seed and with "sort first" off, random numbers take more bits under dictionary
        encoding, under RLE (run-length encoding) and under delta encoding than uncompressed, under dictionary encoding
        most of all, as the notebook says that no scheme helps on them.

        Would fail if the random numbers held repeats, runs or small gaps, so that the preset no longer showed a
        column that no scheme can compress, or if another scheme grew more than dictionary encoding.
        """
        rows: tuple[ComparisonRow, ...] = compare(
            prepare(preset_values(RANDOM_NUMBERS), sort_first=False)
        )
        # every scheme is larger than the column:
        uncompressed: int = row_of(rows, UNCOMPRESSED).bits
        self.assertGreater(row_of(rows, DICTIONARY).bits, uncompressed)
        self.assertGreater(row_of(rows, RUN_LENGTH).bits, uncompressed)
        self.assertGreater(row_of(rows, DELTA).bits, uncompressed)
        # dictionary encoding most of all:
        self.assertGreater(row_of(rows, DICTIONARY).bits, row_of(rows, RUN_LENGTH).bits)
        self.assertGreater(row_of(rows, DICTIONARY).bits, row_of(rows, DELTA).bits)

    def test_dictionary_grows_on_distinct_values(self) -> None:
        """Without repeats, dictionary encoding is larger than the uncompressed column: 1, 2, 3, 4 take 4 · 3 = 12
        bits uncompressed, while the dictionary takes the same 12 bits and the codes 0 to 3 add 4 · 2 = 8 bits, 20
        bits in all.

        Would fail if the codes were not counted, or if the dictionary were stored with a smaller width than the
        column, so that dictionary encoding seemed to win without a single repeat.
        """
        bits: dict[str, int] = bits_of((1, 2, 3, 4))
        self.assertEqual((12, 20), (bits[UNCOMPRESSED], bits[DICTIONARY]))

    def test_a_tie_goes_to_the_first_scheme(self) -> None:
        """Of schemes with the same size, ``best_scheme`` chooses the first in SCHEMES: 5, 5, 5, 5 takes 6 bits under
        RLE (run-length encoding) and under delta encoding, and RLE, which comes first, wins.

        Would fail if a tie went to the last of the smallest schemes, delta encoding.
        """
        # RLE and delta encoding tie, dictionary encoding is larger:
        self.assertEqual(
            {UNCOMPRESSED: 12, DICTIONARY: 7, RUN_LENGTH: 6, DELTA: 6},
            bits_of((5, 5, 5, 5)),
        )
        # the first of the two wins:
        self.assertEqual(RUN_LENGTH, best_scheme((5, 5, 5, 5)))


class DecodeFramesTest(unittest.TestCase):
    """The frames of a decode, value by value, and their counters."""

    def test_counters_are_consistent(self) -> None:
        """For every scheme on every lecture column, the start frame has no output and all counters at 0, each later
        frame appends one value; dictionary decoding counts one code read and one lookup per value, RLE (run-length
        encoding) one more run read only on the first value of a run, delta decoding one more number read per value
        and one addition fewer; the last frame's output is the column, and its counters are the comparison table's
        text for the scheme.

        Would fail if a step appended no value or two, if RLE counted a run read on every value, if delta decoding
        counted an addition for the first value, or if the comparison table showed other totals than the last frame.
        """
        for name in LECTURE_PRESETS:
            column: tuple[Value, ...] = preset_values(name)
            rows: tuple[ComparisonRow, ...] = compare(column)
            for scheme in schemes_for(column):
                with self.subTest(preset=name, scheme=scheme):
                    encoding: Encoding = encode(scheme, column)
                    frames: tuple[DecodeFrame, ...] = encoding.frames()
                    # the start frame: no value produced yet, all counters at 0:
                    self.assertEqual((), frames[0].output)
                    self.assertEqual([0, 0], counter_values(frames[0]))
                    # one frame per value, each appends the next value of the column:
                    self.assertEqual(len(column) + 1, len(frames))
                    for step in range(1, len(frames)):
                        self.assertEqual(column[:step], frames[step].output)
                    # the counters, step by step, in the units of the scheme:
                    self.assertEqual(
                        [
                            expected_counters(scheme, column, step)
                            for step in range(len(frames))
                        ],
                        [counter_values(frame) for frame in frames],
                    )
                    # the last frame: the column, and the totals of the comparison table:
                    self.assertEqual(column, frames[-1].output)
                    self.assertEqual(column, encoding.decode())
                    self.assertEqual(
                        row_of(rows, scheme).decode_work,
                        ", ".join(str(count) for count in frames[-1].counts),
                    )

    def test_delta_captions(self) -> None:
        """Delta decoding of 100, 103, 101, 101 says in every step what it does: it starts with the first value and 3
        differences, reads the first value, then reads each difference with its sign and adds it to the value before,
        a negative one written as a subtraction, the difference 0 as "+0".

        Would fail if a caption added a difference to the wrong value, lost the sign of a difference, or wrote a
        negative difference as "+ -2".
        """
        self.assertEqual(
            [
                "Start: decode the first value and 3 differences",
                "Read the first value 100, append it",
                "Read difference +3: 100 + 3 = 103, append it",
                "Read difference -2: 103 - 2 = 101, append it",
                "Read difference +0: 101 + 0 = 101, append it",
            ],
            [frame.caption for frame in encode(DELTA, SHORT_INTEGERS).frames()],
        )


def expected_counters(scheme: str, column: tuple[Value, ...], step: int) -> list[int]:
    """Returns the counters a decode of ``column`` shows after ``step`` values were produced, counted from the column
    itself: codes read and lookups for dictionary encoding, runs read and values produced for RLE (run-length
    encoding), numbers read and additions for delta encoding."""
    if scheme == DICTIONARY:
        return [step, step]
    if scheme == RUN_LENGTH:
        # a value starts a run if it is the first one or differs from its left neighbour:
        runs: int = sum(
            1
            for position in range(step)
            if position == 0 or column[position] != column[position - 1]
        )
        return [runs, step]
    return [step, max(0, step - 1)]


class NotebookNumbersTest(unittest.TestCase):
    """The numbers and claims of the notebook's texts, each written into the text the test looks for from the model's
    own results, so that a text that no longer matches the model fails."""

    def test_limits_of_the_introduction(self) -> None:
        """The introduction names the model's limits: n from 1 to 60, at most 60 values, strings of at most 20
        characters, integers from -10^12 to 10^12.

        Would fail if a limit of the model changed without the introduction, or the other way round.
        """
        # the largest absolute value of an integer, which the introduction writes as a power of ten:
        text: str = notebook_text("# Column Compression Playground")
        self.assertEqual(10**12, MAX_MAGNITUDE)
        # each limit, in the words of the introduction:
        for phrase in (
            f"**n** values (1 to {MAX_VALUES})",
            f"At most {MAX_VALUES} values",
            f"a string has at most {MAX_STRING_LENGTH} characters",
            "an integer goes from -10^12 to 10^12",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, text)

    def test_lecture_dictionaries(self) -> None:
        """ "The lecture's dictionaries": the dictionary of Colleagues.city and its codes, and the six streets of
        Colleagues.street with their codes, as dictionary encoding gives them.

        Would fail if the notebook quoted another dictionary or other codes than the model computes.
        """
        text: str = notebook_text("## Things to try")
        # the city column: its dictionary, the codes 0, 1, 2 of its entries, and its codes:
        city = dictionary_encode(preset_values(CITIES))
        self.assertIn(
            f"the dictionary is {', '.join(map(str, city.dictionary))} (codes 0, 1, 2) and the codes are "
            f"{' '.join(map(str, city.codes))}, as on the slides",
            text,
        )
        self.assertEqual(3, len(city.dictionary))
        # the street column: six streets and their codes:
        street = dictionary_encode(preset_values(STREETS))
        self.assertEqual(6, len(street.dictionary))
        self.assertIn(f"six streets, codes {' '.join(map(str, street.codes))}.", text)

    def test_re_assign_ids(self) -> None:
        """ "Re-Assign IDs": the codes of someID take 4 bits instead of 36, which saves 12 · 32 = 384 bits; the
        dictionary of its 10 distinct values takes 10 · 36 = 360 bits once; with only two values repeated, dictionary
        encoding takes 408 bits against 432 uncompressed. Delta encoding takes 36 + 11 · 37 = 443 bits, more than the
        column: its first value takes the 36 bits of the column's values, and its differences 36 bits plus a sign bit.

        Would fail if the model counted the dictionary or the codes differently, e.g. the codes with the width of the
        values, so that the notebook's sums no longer held, or if the first value of delta encoding took its own
        width, 15 bits for 22666, so that delta encoding took 422 bits.
        """
        # the codes of someID, as on the slides:
        text: str = notebook_text("## Things to try")
        column: tuple[Value, ...] = preset_values(SOME_IDS)
        encoding = dictionary_encode(column)
        self.assertIn(
            f"The codes are {' '.join(map(str, encoding.codes))}, as on the slides",
            text,
        )
        # the widths of the codes and of the uncompressed column, and what the codes save on the 12 values:
        code_width: int | None = Part(CODES_PART, encoding.codes).width
        column_width: int | None = Part(COLUMN_PART, column).width
        assert code_width is not None and column_width is not None
        saved: int = len(column) * (column_width - code_width)
        self.assertIn(
            f"every value of the column takes {code_width} bits instead of the {column_width} bits of the "
            f"uncompressed column, {len(column)} · {column_width - code_width} = {saved} bits less",
            text,
        )
        # the dictionary, paid once:
        distinct: int = len(encoding.dictionary)
        self.assertIn(
            f"its {distinct} distinct values take {distinct} · {column_width} = "
            f"{list_bits(encoding.dictionary)} bits",
            text,
        )
        # two values repeat, so the sizes are close:
        self.assertEqual(2, len(column) - distinct)
        bits: dict[str, int] = bits_of(column)
        self.assertEqual(
            bits[DICTIONARY], list_bits(encoding.dictionary) + list_bits(encoding.codes)
        )
        self.assertIn("Only two values repeat", text)
        self.assertIn(
            f"dictionary encoding takes {bits[DICTIONARY]} bits against {bits[UNCOMPRESSED]} uncompressed",
            text,
        )
        # delta encoding: the first value as wide as the column's values, the differences as wide plus a sign bit:
        delta = delta_encode(column)
        first, differences = delta.parts()
        self.assertEqual(column_width, first.width)
        self.assertEqual(
            column_width, integer_width([abs(number) for number in delta.differences])
        )
        self.assertEqual(column_width + 1, differences.width)
        # together more than the column:
        self.assertEqual(
            column_width + len(delta.differences) * (column_width + 1), bits[DELTA]
        )
        self.assertGreater(bits[DELTA], bits[UNCOMPRESSED])
        self.assertIn(
            f"the differences take {column_width} bits plus a sign bit, {column_width + 1} bits each, and delta "
            f"encoding takes {column_width} + {len(delta.differences)} · {column_width + 1} = {bits[DELTA]} bits, "
            f"more than the {bits[UNCOMPRESSED]} of the column.",
            text,
        )

    def test_run_length_with_and_without_sorting(self) -> None:
        """ "RLE with and without sorting": Colleagues.city has 9 runs, sorted first 3; the cityID column sorted on its
        own has the runs (0,4),(1,2),(2,6).

        Would fail if the notebook quoted other run counts or runs than RLE (run-length encoding) computes.
        """
        text: str = notebook_text("## Things to try")
        # Colleagues.city as it is, and sorted first:
        city: tuple[Value, ...] = preset_values(CITIES)
        unsorted_runs: int = len(run_length_encode(city).runs)
        sorted_runs: int = len(run_length_encode(prepare(city, sort_first=True)).runs)
        self.assertIn(f"**RLE**: {unsorted_runs} runs", text)
        self.assertIn(f"Tick **sort first**: {sorted_runs} runs", text)
        # cityID sorted on its own:
        city_ids = run_length_encode(prepare(preset_values(CITY_IDS), sort_first=True))
        self.assertIn(
            f"Tick **sort first** on cityID: {runs_text(city_ids.runs)}, fewer runs",
            text,
        )

    def test_street_ids_in_bits(self) -> None:
        """ "The slides' ID columns in bits", streetID: uncompressed, its values 0 to 5 take 3 bits each, 36 bits; RLE
        takes 30 bits, delta encoding 14, 3 for the first value, as wide as the column's values, and 1 for each of
        the 11 differences, which are only 0 or 1; the values are their own dictionary codes, so dictionary encoding
        stores the same 36 bits of codes and adds the dictionary: 36 + 18 = 54 bits.

        Would fail if the notebook quoted other sizes than the model computes, or if delta encoding no longer beat
        RLE on this column.
        """
        # the uncompressed column, at the width of its largest value:
        text: str = notebook_text("## Things to try")
        column: tuple[Value, ...] = preset_values(STREET_IDS)
        bits: dict[str, int] = bits_of(column)
        width: int | None = Part(COLUMN_PART, column).width
        self.assertIn(
            f"its values {min(column)} to {max(column)} take {width} bits each, {bits[UNCOMPRESSED]} bits",
            text,
        )
        # delta encoding: the first value as wide as the column's values, and every difference 0 or 1, 1 bit each:
        first, differences = encode(DELTA, column).parts()
        self.assertEqual((FIRST_PART, width), (first.name, first.width))
        self.assertEqual(DIFFERENCES_PART, differences.name)
        self.assertEqual(({0, 1}, 1), (set(differences.values), differences.width))
        self.assertEqual(first.bits + len(differences.values), bits[DELTA])
        # which beats RLE:
        self.assertLess(bits[DELTA], bits[RUN_LENGTH])
        self.assertIn(
            f"takes {bits[RUN_LENGTH]} bits; delta encoding beats it with {bits[DELTA]} bits, {first.bits} for the "
            f"first value and 1 for each of the {len(differences.values)} differences, which are only 0 or 1.",
            text,
        )
        # the values are their own codes, so the dictionary comes on top:
        encoding = dictionary_encode(column)
        self.assertEqual(column, encoding.codes)
        self.assertIn(
            f"adds the dictionary: {list_bits(encoding.codes)} + {list_bits(encoding.dictionary)} = "
            f"{bits[DICTIONARY]} bits.",
            text,
        )

    def test_city_ids_in_bits(self) -> None:
        """ "The slides' ID columns in bits", cityID: no scheme beats the 24 bits of the uncompressed column
        (dictionary encoding 30, delta encoding 35, RLE 35), as the values 0 to 2 take 2 bits each and the 12 values
        form 7 short runs.

        Would fail if the notebook quoted other sizes than the model computes, or if a scheme beat the uncompressed
        column.
        """
        text: str = notebook_text("## Things to try")
        column: tuple[Value, ...] = preset_values(CITY_IDS)
        bits: dict[str, int] = bits_of(column)
        # every scheme is larger than the uncompressed column:
        self.assertEqual(
            [],
            [
                scheme
                for scheme, size in bits.items()
                if scheme != UNCOMPRESSED and size <= bits[UNCOMPRESSED]
            ],
        )
        self.assertIn(
            f"no scheme beats the {bits[UNCOMPRESSED]} bits of the uncompressed column (dictionary encoding takes "
            f"{bits[DICTIONARY]}, delta encoding {bits[DELTA]}, RLE {bits[RUN_LENGTH]})",
            text,
        )
        # the narrow values and the short runs:
        width: int | None = Part(COLUMN_PART, column).width
        runs: int = len(run_length_encode(column).runs)
        self.assertIn(
            f"its values {min(column)} to {max(column)} take only {width} bits each and its {len(column)} values "
            f"form {runs} short runs.",
            text,
        )

    def test_generated_presets_sorted_first(self) -> None:
        """ "Which column suits which scheme": the generated presets start with n = 24 and seed 1; sorted first, random
        numbers are smaller under delta encoding than uncompressed, and few distinct values are smaller under RLE than
        under dictionary encoding. (The winners without sorting are checked by :class:`BestSchemeTest`.)

        Would fail if the notebook named another start for n or the seed, or if sorting first no longer changed the
        comparison as the notebook says.
        """
        text: str = notebook_text("## Things to try")
        self.assertIn(
            f"(they start with n = {DEFAULT_COUNT} and seed {DEFAULT_SEED})", text
        )
        # sorted random numbers: delta encoding pays off:
        random_sorted: dict[str, int] = bits_of(
            prepare(preset_values(RANDOM_NUMBERS), sort_first=True)
        )
        self.assertLess(random_sorted[DELTA], random_sorted[UNCOMPRESSED])
        # sorted few distinct values: RLE overtakes dictionary encoding:
        few_sorted: dict[str, int] = bits_of(
            prepare(preset_values(FEW_DISTINCT), sort_first=True)
        )
        self.assertLess(few_sorted[RUN_LENGTH], few_sorted[DICTIONARY])

    def test_random_numbers_and_chance(self) -> None:
        """ "Which column suits which scheme": on random numbers, all three schemes are larger than the column,
        dictionary encoding most of all: as no value repeats, the dictionary alone is as large as the column, and every
        code adds 5 bits at n = 24, while RLE (run-length encoding) adds a count of 1 bit to every value and delta
        encoding a sign bit to every difference. From n = 29 on, the wins and losses of the item hold for every seed
        tried (0 to 199), while with fewer values another scheme may win, or delta encoding may compress random numbers
        by a few bits. (The sizes behind these claims for other n and seeds are checked by
        :class:`GeneratedPresetsTest`.)

        Would fail if the notebook named another n or other seeds than the tests check, or if a scheme added other
        bits to the random numbers than the notebook says.
        """
        text: str = notebook_text("## Things to try")
        column: tuple[Value, ...] = preset_values(RANDOM_NUMBERS)
        bits: dict[str, int] = bits_of(column)
        column_width: int | None = Part(COLUMN_PART, column).width
        assert column_width is not None
        # dictionary encoding: no value repeats, so the dictionary is the column, and every code adds its width:
        encoding = dictionary_encode(column)
        code_width: int | None = Part(CODES_PART, encoding.codes).width
        assert code_width is not None
        self.assertEqual(column, encoding.dictionary)
        self.assertEqual(
            bits[UNCOMPRESSED] + len(column) * code_width, bits[DICTIONARY]
        )
        # RLE: a run of one per value, whose count 1 takes 1 bit:
        counts: Part = run_length_encode(column).parts()[1]
        self.assertEqual(((1,) * len(column), 1), (counts.values, counts.width))
        self.assertEqual(bits[UNCOMPRESSED] + len(column), bits[RUN_LENGTH])
        # delta encoding: every difference takes a sign bit more than a value:
        self.assertEqual(column_width + 1, delta_encode(column).parts()[1].width)
        self.assertEqual(bits[UNCOMPRESSED] + len(column) - 1, bits[DELTA])
        self.assertIn(
            "On **random numbers** no scheme helps: all three are larger than the column itself, dictionary encoding "
            "most of all. As no value repeats, the dictionary alone is as large as the column, and every code adds "
            f"{code_width} bits (at n = {DEFAULT_COUNT}); RLE adds a count of 1 bit to every value, and delta "
            "encoding a sign bit to every difference.",
            text,
        )
        # the n and the seeds from which on the item's wins and losses hold, and what chance can do below that n:
        self.assertIn(
            f"From n = {RELIABLE_COUNT} on, these wins and losses hold for every seed we tried ({SWEEP_SEEDS[0]} to "
            f"{SWEEP_SEEDS[-1]}); other seeds may still, rarely, differ. With fewer values, chance has more say: "
            "another scheme may win, or delta encoding may even compress random numbers by a few bits.",
            text,
        )

    def test_work_of_decoding(self) -> None:
        """ "The work of decoding": a full decode of the uncompressed column reads its n values, as the comparison
        says.

        Would fail if the comparison counted the uncompressed column in other units than the notebook names.
        """
        text: str = notebook_text("## Things to try")
        self.assertIn("Uncompressed, it reads the n values", text)
        self.assertEqual(
            "12 values read", row_of(compare(COLLEAGUES_CITY), UNCOMPRESSED).decode_work
        )

    def test_assumptions(self) -> None:
        """ "What the model assumes": 0 takes 1 bit; [-8, 3] takes 4 + 1 = 5 bits per number; delta encoding stores
        its first value with the width of the column's values; "saarbrücken" has 11 characters, 12 bytes, and takes
        12 · 8 + 8 = 104 bits.

        Would fail if the model's width rule or string size changed without the notebook, or the other way round.
        """
        text: str = notebook_text("## What the model assumes")
        # the width rule:
        self.assertEqual(1, integer_width([0]))
        self.assertIn("0 takes 1 bit", text)
        self.assertEqual((4, 5), ((8).bit_length(), integer_width([-8, 3])))
        self.assertIn("[-8, 3] takes 4 + 1 = 5 bits per number", text)
        # the first value of delta encoding, 0 in the column 0, 64, takes the 7 bits of 64, not the 1 bit of 0:
        self.assertEqual(7, encode(DELTA, (0, 64)).parts()[0].width)
        self.assertIn(
            "delta encoding stores its first value with the width of the column's values, not with a width of its "
            "own.",
            text,
        )
        # a string with a character of two bytes:
        name: str = "saarbrücken"
        size: int = len(name.encode("utf-8"))
        self.assertIn(
            f'"{name}" has {len(name)} characters but {size} bytes, as ü takes two: {size} · 8 + 8 = '
            f"{string_bits(name)} bits",
            text,
        )


class ParseColumnTest(unittest.TestCase):
    """Reading a column from the input text, and the messages for the reader when the text holds no column."""

    def assert_message(self, text: str, message: str) -> None:
        """Checks that reading ``text`` raises a ValueError with exactly ``message``."""
        with self.assertRaises(ValueError) as caught:
            parse_column(text)
        self.assertEqual(message, str(caught.exception))

    def test_no_value(self) -> None:
        """An empty input and an input of only spaces, tabs or line breaks hold no value, and the message gives an
        example of a column.

        Would fail if a text of only spaces were read as a column of one empty value ("Value 1 of 1 is empty"), or if
        it reached the encodings as an empty column.
        """
        for text in ("", "   ", "\t\n "):
            with self.subTest(text=text):
                self.assert_message(
                    text,
                    "Type at least one value, e.g. new york, cuppertino, new york.",
                )

    def test_empty_value(self) -> None:
        """A value with nothing in it, between two commas, before the first comma, after the last one, or of spaces
        only, is an error that names its position, from 1, and the number of values.

        Would fail if empty values were dropped silently, so that "a,,b" became a column of two values, or if the
        position counted from 0.
        """
        expected: dict[str, str] = {
            "a,,b": "Value 2 of 3 is empty: write a value between every two commas.",
            ",a": "Value 1 of 2 is empty: write a value between every two commas.",
            "a,": "Value 2 of 2 is empty: write a value between every two commas.",
            "a, ,b": "Value 2 of 3 is empty: write a value between every two commas.",
        }
        for text, message in expected.items():
            with self.subTest(text=text):
                self.assert_message(text, message)

    def test_spaces_around_and_inside_a_value(self) -> None:
        """Spaces around a value are trimmed, spaces inside it stay: "  new york , x" is the two values "new york" and
        "x".

        Would fail if the text were split at spaces as well as at commas, so that "new york" became two values, or if
        the spaces around a value were kept.
        """
        self.assertEqual(("new york", "x"), parse_column("  new york , x"))

    def test_at_most_60_values(self) -> None:
        """A text of 60 values is read; 61 values are too many, and the message names both numbers.

        Would fail if the limit were off by one (60 values refused, or 61 read), or not checked at all.
        """
        # 60 values, the most allowed:
        sixty: str = ", ".join(str(number) for number in range(MAX_VALUES))
        self.assertEqual(tuple(range(MAX_VALUES)), parse_column(sixty))
        # one more is too many:
        self.assert_message(
            sixty + ", 60", "61 values are too many: the playground takes at most 60."
        )

    def test_string_length(self) -> None:
        """A string of 20 characters (Unicode code points) is read, also if each of its characters takes two bytes in
        UTF-8 (Unicode Transformation Format, 8-bit); a string of 21 characters is an error that names its position
        and shows its first 12 characters and an ellipsis.

        Would fail if the length were counted in bytes, so that "ü" * 20 (40 bytes) were too long, if the limit were
        off by one, or if the message showed the whole value or the wrong position.
        """
        # 20 characters, of one byte and of two bytes each:
        for value in ("x" * MAX_STRING_LENGTH, "ü" * MAX_STRING_LENGTH):
            with self.subTest(value=value):
                self.assertEqual((value,), parse_column(value))
        # 21 characters, alone and as the second value:
        self.assert_message(
            "ü" * 21,
            "Value 1 of 1, üüüüüüüüüüüü…, is too long: a value has at most 20 characters.",
        )
        self.assert_message(
            "new york, " + "b" * 21,
            "Value 2 of 2, bbbbbbbbbbbb…, is too long: a value has at most 20 characters.",
        )

    def test_integer_bounds(self) -> None:
        """The integers 10^12 and -10^12 are read; one more in absolute value is out of range, and the message shows
        the value in full, the minus included, and the range.

        Would fail if the bounds were exclusive, if the check compared the signed value so that -(10^12 + 1) passed,
        or if an integer out of range silently turned the column into a column of strings.
        """
        # the bounds themselves:
        self.assertEqual(
            (MAX_MAGNITUDE, -MAX_MAGNITUDE),
            parse_column(f"{MAX_MAGNITUDE}, {-MAX_MAGNITUDE}"),
        )
        # one beyond, on either side (13 digits):
        self.assert_message(
            str(MAX_MAGNITUDE + 1),
            "1000000000001 is out of range: integers go from -10^12 to 10^12.",
        )
        self.assert_message(
            str(-(MAX_MAGNITUDE + 1)),
            "-1000000000001 is out of range: integers go from -10^12 to 10^12.",
        )

    def test_integer_of_5000_digits(self) -> None:
        """An integer of 5000 digits is out of range with the playground's message, which names its count of digits,
        although Python's int() refuses more than 4300 digits with a message of its own.

        Would fail if the value went to int() before the length check, which raises "Exceeds the limit (4300 digits)
        for integer string conversion" instead.
        """
        self.assert_message(
            "1" * 5000,
            "A number of 5000 digits is out of range: integers go from -10^12 to 10^12.",
        )

    def test_long_integer_out_of_range_is_shown_in_full_up_to_20_digits(self) -> None:
        """An integer out of range is shown in full up to 20 digits; with 21 digits the message names its count of
        digits instead, so that no shortened number looks like a smaller one in range.

        Would fail if the message cut the number short, or if the limit were 19 or 21 digits.
        """
        # 20 digits, in full:
        self.assert_message(
            "9" * 20,
            f"{'9' * 20} is out of range: integers go from -10^12 to 10^12.",
        )
        # 21 digits, by their count:
        self.assert_message(
            "9" * 21,
            "A number of 21 digits is out of range: integers go from -10^12 to 10^12.",
        )

    def test_sign_and_leading_zeros(self) -> None:
        """A plus sign and leading zeros are allowed: "+5" is 5, "007" is 7, "-007" is -7, and a 5 after 19 zeros is
        5, although its 20 characters are more than the 13 digits of 10^12.

        Would fail if a column with a plus sign or leading zeros were read as strings, or if the range check counted
        the leading zeros as digits.
        """
        self.assertEqual((5, 7, -7), parse_column("+5, 007, -007"))
        self.assertEqual((5,), parse_column("0" * 19 + "5"))

    def test_5000_leading_zeros(self) -> None:
        """A 5 after 5000 zeros is 5: the zeros are dropped before the range check and before int(), which refuses
        more than 4300 digits, leading zeros included.

        Would fail if int() read the whole value, which raises "Exceeds the limit (4300 digits) for integer string
        conversion", or if the range check counted the zeros as digits.
        """
        self.assertEqual((5,), parse_column("0" * 5000 + "5"))

    def test_column_of_strings(self) -> None:
        """A column is a column of integers only if every value is one: with one word in it, its numbers are strings
        too; "1_000" and the Arabic-Indic digit "٣" (three), which Python's int() reads as 1000 and 3, make a column
        of strings.

        Would fail if the numbers of a mixed column became integers, or if the playground recognised integers with
        int() alone, which accepts underscores and the digits of other scripts.
        """
        expected: dict[str, tuple[Value, ...]] = {
            "1, a, 2": ("1", "a", "2"),
            "1_000": ("1_000",),
            "٣": ("٣",),
            "1, ٣": ("1", "٣"),
        }
        for text, column in expected.items():
            with self.subTest(text=text):
                self.assertEqual(column, parse_column(text))

    def test_lone_surrogate(self) -> None:
        """A value with a lone surrogate (one half of a pair of code points that only together form a character) is
        an error that names its position, as UTF-8 (Unicode Transformation Format, 8-bit) cannot store it.

        Would fail if the value reached the size model, which crashes with a UnicodeEncodeError on it, or if the
        message named the wrong position.
        """
        self.assert_message(
            "\ud800", "Value 1 of 1 holds a character that UTF-8 cannot store."
        )
        self.assert_message(
            "a, \ud800", "Value 2 of 2 holds a character that UTF-8 cannot store."
        )


class SizeEdgeCaseTest(unittest.TestCase):
    """The sizes of columns at the edges of the size model: one value, equal values, zeros, negative numbers and
    strings with characters of two bytes."""

    def test_single_value(self) -> None:
        """A column of one value has a size and a decode under every scheme: RLE (run-length encoding) stores one run
        of count 1, delta encoding the first value and no differences, which take 0 bits; every decode has two
        frames, the start and the value.

        Would fail if a scheme needed two values, e.g. if the width of the empty differences came from max() of an
        empty list, or if RLE left the last run out.
        """
        column: tuple[Value, ...] = (7,)
        # 7 = 111 in binary takes 3 bits; the code 0 and the count 1 take 1 bit each:
        self.assertEqual(
            {UNCOMPRESSED: 3, DICTIONARY: 4, RUN_LENGTH: 4, DELTA: 3}, bits_of(column)
        )
        self.assertEqual((Run(7, 1),), run_length_encode(column).runs)
        # delta encoding: the first value, and no differences, which take 0 bits:
        self.assertEqual(
            [(FIRST_PART, (7,), 3), (DIFFERENCES_PART, (), 0)],
            [
                (part.name, part.values, part.bits)
                for part in encode(DELTA, column).parts()
            ],
        )
        # every scheme decodes it in two frames:
        for scheme in SCHEMES:
            with self.subTest(scheme=scheme):
                frames: tuple[DecodeFrame, ...] = encode(scheme, column).frames()
                self.assertEqual([(), (7,)], [frame.output for frame in frames])

    def test_all_values_equal(self) -> None:
        """A column of four equal values is one run under RLE (run-length encoding), a dictionary of one entry with
        codes 0 of 1 bit each, and differences 0 of 1 bit each under delta encoding.

        Would fail if a code 0 or a difference 0 took 0 bits, or if RLE split the equal values into several runs.
        """
        column: tuple[Value, ...] = (5, 5, 5, 5)
        # one run, one dictionary entry, three differences 0:
        self.assertEqual((Run(5, 4),), run_length_encode(column).runs)
        dictionary = dictionary_encode(column)
        self.assertEqual(
            ((5,), (0, 0, 0, 0)), (dictionary.dictionary, dictionary.codes)
        )
        self.assertEqual(
            [(5,), (0, 0, 0)], [part.values for part in encode(DELTA, column).parts()]
        )
        # 5 = 101 in binary takes 3 bits: uncompressed 4 · 3 = 12; dictionary 3 + 4 · 1 = 7; RLE 3 + 3 for the count
        # 4 = 100 in binary; delta 3 + 3 · 1 = 6:
        self.assertEqual(
            {UNCOMPRESSED: 12, DICTIONARY: 7, RUN_LENGTH: 6, DELTA: 6}, bits_of(column)
        )

    def test_all_zeros(self) -> None:
        """A column of zeros takes 1 bit per value uncompressed, n bits for n values, and its differences 0 take 1 bit
        each under delta encoding.

        Would fail if 0 took the 0 bits of its bit_length(), so that a column of zeros took no space at all.
        """
        column: tuple[Value, ...] = (0, 0, 0)
        # delta encoding: the first value 0 and the differences 0, 0, all of width 1:
        self.assertEqual([1, 1], [part.width for part in encode(DELTA, column).parts()])
        # uncompressed 3 · 1 = 3; dictionary 1 + 3 · 1 = 4; RLE 1 + 2 for the count 3 = 11 in binary; delta
        # 1 + 2 · 1 = 3:
        self.assertEqual(
            {UNCOMPRESSED: 3, DICTIONARY: 4, RUN_LENGTH: 3, DELTA: 3}, bits_of(column)
        )

    def test_negative_width(self) -> None:
        """The width of a list with a negative number is the bits of its largest absolute value plus a sign bit: -9
        takes 4 + 1 = 5 bits, 9 alone 4; [-9, 1] takes 5 bits per number, and so does [-1, 9].

        Would fail if the width came from the largest value instead of the largest absolute value ([-9, 1] would take
        1 + 1 = 2 bits), or if the sign bit were added only when the number of the largest absolute value is negative
        ([-1, 9] would take 4).
        """
        expected: dict[tuple[int, ...], int] = {
            (-9,): 5,
            (9,): 4,
            (-9, 1): 5,
            (-1, 9): 5,
        }
        for numbers, width in expected.items():
            with self.subTest(numbers=numbers):
                self.assertEqual(width, integer_width(numbers))
        # the uncompressed column -9 takes these 5 bits:
        self.assertEqual(5, row_of(compare((-9,)), UNCOMPRESSED).bits)

    def test_negative_differences(self) -> None:
        """A falling column of positive integers has negative differences, which take a sign bit under delta
        encoding, while its first value takes none: 20, 17, 14 is the first value 20 (5 bits) and the differences
        -3, -3 (2 + 1 = 3 bits each), 11 bits.

        Would fail if the differences were computed the other way round (3, 3, without a sign bit), or if the first
        value took the sign bit of the differences.
        """
        encoding: Encoding = encode(DELTA, (20, 17, 14))
        self.assertEqual([(20,), (-3, -3)], [part.values for part in encoding.parts()])
        self.assertEqual([5, 3], [part.width for part in encoding.parts()])
        self.assertEqual(11, encoding.size_bits())

    def test_first_value_takes_the_sign_bit_of_the_column(self) -> None:
        """In the column 1, -9, the first value 1 takes the width of the column's values, 4 bits for 9 = 1001 in
        binary plus a sign bit, as -9 is negative: 5 bits, although 1 alone takes 1. The difference -10 takes 4 + 1 =
        5 bits too, so delta encoding takes 10 bits, as much as the column.

        Would fail if the first value took its own width, 1 bit, or the width of the column without its sign bit, 4.
        """
        # the first value and the difference, each with 5 bits:
        encoding: Encoding = encode(DELTA, (1, -9))
        self.assertEqual(
            [(FIRST_PART, (1,), 5, 5), (DIFFERENCES_PART, (-10,), 5, 5)],
            [
                (part.name, part.values, part.width, part.bits)
                for part in encoding.parts()
            ],
        )
        # as much as the column:
        bits: dict[str, int] = bits_of((1, -9))
        self.assertEqual((10, 10), (bits[UNCOMPRESSED], bits[DELTA]))

    def test_string_sizes_count_bytes(self) -> None:
        """A string takes 8 bits per byte of its UTF-8 (Unicode Transformation Format, 8-bit) form plus an 8-bit
        length: "new york" (8 characters, the space included) takes 72 bits, "saarbrücken" (11 characters, 12 bytes,
        as ü takes two) 104; the column of both, read from the input text, takes 176 bits, 22 bytes.

        Would fail if a string's size were counted in characters instead of bytes (96 bits for "saarbrücken"), or if
        the space of "new york" were lost on the way from the input text to the size.
        """
        column: tuple[Value, ...] = parse_column("new york, saarbrücken")
        # the characters and the bytes of each value, and its size:
        self.assertEqual(
            [(8, 8), (11, 12)],
            [(len(str(value)), len(str(value).encode("utf-8"))) for value in column],
        )
        self.assertEqual([72, 104], [string_bits(str(value)) for value in column])
        # the column uncompressed:
        row: ComparisonRow = row_of(compare(column), UNCOMPRESSED)
        self.assertEqual((176, 22), (row.bits, row.bytes))

    def test_size_bytes_rounds_up(self) -> None:
        """Bits become whole bytes, rounded up: 0 bits take 0 bytes, 1 to 8 bits 1 byte, 9 to 16 bits 2 bytes.

        Would fail if the bits were divided rounding down (1 bit in 0 bytes) or to the nearest byte (9 bits in 1
        byte).
        """
        expected: dict[int, int] = {0: 0, 1: 1, 8: 1, 9: 2, 16: 2, 17: 3}
        self.assertEqual(expected, {bits: size_bytes(bits) for bits in expected})


class DecodeEdgeCaseTest(unittest.TestCase):
    """The frames of a decode on long columns, on runs of one value, on sorted columns and on a column of one
    value."""

    def test_every_frame_produces_one_value(self) -> None:
        """For every scheme on every generated preset with 60 values, each frame after the start appends exactly one
        value to the output of the frame before, and the counter of values in the unit of the scheme (codes read,
        values produced, numbers read) equals the number of values produced.

        Would fail if a frame appended no value or two, if a frame changed a value produced before, or if the counter
        of values lagged one behind the output.
        """
        # the counter that counts the values, by the unit of each scheme:
        units: dict[str, str] = {
            DICTIONARY: "codes read",
            RUN_LENGTH: "values produced",
            DELTA: "numbers read",
        }
        for name in GENERATED_PRESETS:
            column: tuple[Value, ...] = preset_values(name, MAX_VALUES, DEFAULT_SEED)
            for scheme in schemes_for(column):
                with self.subTest(preset=name, scheme=scheme):
                    frames: tuple[DecodeFrame, ...] = encode(scheme, column).frames()
                    # the output grows by one value per frame and keeps the values before:
                    self.assertEqual(
                        list(range(MAX_VALUES + 1)),
                        [len(frame.output) for frame in frames],
                    )
                    for before, after in zip(frames, frames[1:]):
                        self.assertEqual(before.output, after.output[:-1])
                    # the counter of values follows the output:
                    self.assertEqual(
                        list(range(MAX_VALUES + 1)),
                        [
                            next(
                                count.value
                                for count in frame.counts
                                if count.plural == units[scheme]
                            )
                            for frame in frames
                        ],
                    )

    def test_run_read_on_the_first_value_of_a_run(self) -> None:
        """RLE (run-length encoding) decoding of 4, 4, 4, 7, 9, 9, with runs of 3, 1 and 2 values, counts one more run
        read only on the first value of each run, and one more value produced on every value.

        Would fail if a run read were counted on every value, or only on a run's last value, or if a run of one value
        were not counted.
        """
        frames: tuple[DecodeFrame, ...] = encode(
            RUN_LENGTH, (4, 4, 4, 7, 9, 9)
        ).frames()
        # runs read and values produced, frame by frame:
        self.assertEqual(
            [[0, 0], [1, 1], [1, 2], [1, 3], [2, 4], [3, 5], [3, 6]],
            [counter_values(frame) for frame in frames],
        )

    def test_last_frame_is_the_sorted_column(self) -> None:
        """With "sort first", the last frame of every scheme holds the sorted column: Colleagues.city, someID
        (integers, sorted by value), and "b", "Z", "a", "Z", whose strings sort by their Unicode code points, so that
        "Z" comes before "a".

        Would fail if "sort first" sorted the integers as text (121 before 42), or the strings ignoring case ("a"
        before "Z"), or if a decode of a sorted column gave another order than the one encoded.
        """
        expected: dict[tuple[Value, ...], tuple[Value, ...]] = {
            COLLEAGUES_CITY: ("cuppertino",) * 2
            + ("new york",) * 4
            + ("saarbruecken",) * 6,
            preset_values(SOME_IDS): (
                42,
                121,
                345,
                345,
                2345,
                3435,
                16123,
                22666,
                547437,
                1594258976,
                34534534534,
                34534534534,
            ),
            ("b", "Z", "a", "Z"): ("Z", "Z", "a", "b"),
        }
        for column, ordered in expected.items():
            with self.subTest(column=column[:3]):
                # sorting first gives the sorted column:
                prepared: tuple[Value, ...] = prepare(column, sort_first=True)
                self.assertEqual(ordered, prepared)
                # every scheme decodes it to the end:
                for scheme in schemes_for(prepared):
                    with self.subTest(scheme=scheme):
                        encoding: Encoding = encode(scheme, prepared)
                        self.assertEqual(ordered, encoding.frames()[-1].output)
                        self.assertEqual(ordered, encoding.decode())

    def test_decode_work_of_sorted_columns(self) -> None:
        """The comparison table's decode work of a sorted column is the counters of its last frame: sorted
        Colleagues.city takes 12 codes read, 12 lookups under dictionary encoding and 3 runs read, 12 values produced
        under RLE (run-length encoding); sorted someID 10 runs read under RLE and 12 numbers read, 11 additions under
        delta encoding.

        Would fail if the table took the counters of another frame than the last, e.g. the start frame's zeros, or if
        RLE counted a run on each of the two pairs of equal neighbours of sorted someID (12 runs read).
        """
        expected: dict[str, dict[str, str]] = {
            CITIES: {
                UNCOMPRESSED: "12 values read",
                DICTIONARY: "12 codes read, 12 lookups",
                RUN_LENGTH: "3 runs read, 12 values produced",
            },
            SOME_IDS: {
                UNCOMPRESSED: "12 values read",
                DICTIONARY: "12 codes read, 12 lookups",
                RUN_LENGTH: "10 runs read, 12 values produced",
                DELTA: "12 numbers read, 11 additions",
            },
        }
        for name, work in expected.items():
            with self.subTest(preset=name):
                # the table's text for every row:
                column: tuple[Value, ...] = prepare(
                    preset_values(name), sort_first=True
                )
                self.assertEqual(
                    work, {row.scheme: row.decode_work for row in compare(column)}
                )
                # the same text from the counters of the last frame:
                for scheme in schemes_for(column):
                    last: DecodeFrame = encode(scheme, column).frames()[-1]
                    self.assertEqual(
                        work[scheme], ", ".join(str(count) for count in last.counts)
                    )

    def test_decode_work_of_one_value(self) -> None:
        """For a column of one value, the comparison table writes every count of 1 in the singular and the count 0 in
        the plural: "1 value read", "1 code read, 1 lookup", "1 run read, 1 value produced", "1 number read, 0
        additions".

        Would fail if a count of 1 took the plural ("1 codes read"), or the count 0 the singular ("0 addition").
        """
        self.assertEqual(
            {
                UNCOMPRESSED: "1 value read",
                DICTIONARY: "1 code read, 1 lookup",
                RUN_LENGTH: "1 run read, 1 value produced",
                DELTA: "1 number read, 0 additions",
            },
            {row.scheme: row.decode_work for row in compare((7,))},
        )

    def test_start_captions_of_one_value(self) -> None:
        """For a column of one value, the start captions write 1 in the singular and 0 in the plural: "Start: decode 1
        code with a dictionary of 1 value", "Start: decode 1 run (value, count)", "Start: decode the first value and 0
        differences".

        Would fail if a caption wrote "1 codes", "1 runs" or "0 difference".
        """
        self.assertEqual(
            {
                DICTIONARY: "Start: decode 1 code with a dictionary of 1 value",
                RUN_LENGTH: "Start: decode 1 run (value, count)",
                DELTA: "Start: decode the first value and 0 differences",
            },
            {scheme: encode(scheme, (7,)).frames()[0].caption for scheme in SCHEMES},
        )


class DecodeMarksTest(unittest.TestCase):
    """The places of the encoded lists that each step of a decode marks."""

    def test_dictionary_marks(self) -> None:
        """Dictionary decoding of "b", "a", "b" marks, in step i, code i and the dictionary entry it looks up: in the
        third step code 2 and entry 0.

        Would fail if a step marked the dictionary entry at the position of the code instead of the entry the code
        names (entry 2 in the third step, which does not exist), or left one of the two marks out.
        """
        frames: tuple[DecodeFrame, ...] = encode(DICTIONARY, ("b", "a", "b")).frames()
        self.assertEqual(
            [
                frozenset({Mark(CODES_PART, 0), Mark(DICTIONARY_PART, 0)}),
                frozenset({Mark(CODES_PART, 1), Mark(DICTIONARY_PART, 1)}),
                frozenset({Mark(CODES_PART, 2), Mark(DICTIONARY_PART, 0)}),
            ],
            [frame.marks for frame in frames[1:]],
        )

    def test_run_length_marks(self) -> None:
        """RLE (run-length encoding) decoding of 4, 4, 4, 7 marks the value and the count of the run it reads or
        repeats: run 0 in the first three steps, on the run's first value and on its two repeats, and run 1 in the
        fourth step.

        Would fail if the marks followed the position of the value produced (3 in the fourth step) instead of the
        run, or if the repeats of a run marked nothing.
        """
        run_0: frozenset[Mark] = frozenset(
            {Mark(RUN_VALUES_PART, 0), Mark(COUNTS_PART, 0)}
        )
        run_1: frozenset[Mark] = frozenset(
            {Mark(RUN_VALUES_PART, 1), Mark(COUNTS_PART, 1)}
        )
        frames: tuple[DecodeFrame, ...] = encode(RUN_LENGTH, (4, 4, 4, 7)).frames()
        self.assertEqual(
            [run_0, run_0, run_0, run_1], [frame.marks for frame in frames[1:]]
        )

    def test_delta_marks(self) -> None:
        """Delta decoding of 10, 12, 11 marks the first value in the first step and difference i in step i + 2:
        difference 0 in the second step, difference 1 in the third.

        Would fail if the step of a difference marked the difference after or before it, or if the first step marked
        difference 0 instead of the first value.
        """
        frames: tuple[DecodeFrame, ...] = encode(DELTA, (10, 12, 11)).frames()
        self.assertEqual(
            [
                frozenset({Mark(FIRST_PART, 0)}),
                frozenset({Mark(DIFFERENCES_PART, 0)}),
                frozenset({Mark(DIFFERENCES_PART, 1)}),
            ],
            [frame.marks for frame in frames[1:]],
        )

    def test_start_frame_marks_nothing(self) -> None:
        """The start frame of every scheme marks no place, as nothing has been read yet.

        Would fail if the start frame marked the first place the first step reads, so that the view showed a read
        before any step.
        """
        for scheme in SCHEMES:
            with self.subTest(scheme=scheme):
                self.assertEqual(
                    frozenset(), encode(scheme, (10, 12, 11)).frames()[0].marks
                )


class GeneratedPresetsTest(unittest.TestCase):
    """The generated presets at other n and seeds than the default ones, and their limits."""

    def test_each_preset_is_won_by_its_scheme_at_other_n_and_seeds(self) -> None:
        """For n = 30, 45 and 60 and the seeds 0 to 9, with "sort first" off, few distinct values are won by
        dictionary encoding, long runs by RLE (run-length encoding), and sorted IDs (identifiers) with small gaps by
        delta encoding; each winner takes fewer bits than the uncompressed column.

        Would fail if a generator showed its property only at the default n and seed, e.g. if the runs of "long runs"
        got shorter or the gaps of "sorted IDs, small gaps" larger for a larger n.
        """
        # the scheme each preset is meant to show:
        expected: dict[str, str] = {
            FEW_DISTINCT: DICTIONARY,
            LONG_RUNS: RUN_LENGTH,
            SMALL_GAPS: DELTA,
        }
        for name, scheme in expected.items():
            for count in OTHER_COUNTS:
                for seed in OTHER_SEEDS:
                    with self.subTest(preset=name, n=count, seed=seed):
                        # the column, as it is, is won by that scheme:
                        column: tuple[Value, ...] = prepare(
                            preset_values(name, count, seed), sort_first=False
                        )
                        self.assertEqual(scheme, best_scheme(column))
                        # and the winner is smaller than the column itself:
                        bits: dict[str, int] = bits_of(column)
                        self.assertLess(bits[scheme], bits[UNCOMPRESSED])

    def test_random_numbers_grow_at_other_n_and_seeds(self) -> None:
        """For n = 30, 45 and 60 and the seeds 0 to 9, with "sort first" off, random numbers take more bits under
        dictionary encoding, under RLE (run-length encoding) and under delta encoding than uncompressed.

        Would fail if the random numbers held repeats, runs or small gaps at some n or seed, so that the preset no
        longer showed a column that no scheme can compress.
        """
        for count in OTHER_COUNTS:
            for seed in OTHER_SEEDS:
                with self.subTest(n=count, seed=seed):
                    bits: dict[str, int] = bits_of(
                        prepare(
                            preset_values(RANDOM_NUMBERS, count, seed), sort_first=False
                        )
                    )
                    # every scheme is larger than the uncompressed column:
                    self.assertGreater(bits[DICTIONARY], bits[UNCOMPRESSED])
                    self.assertGreater(bits[RUN_LENGTH], bits[UNCOMPRESSED])
                    self.assertGreater(bits[DELTA], bits[UNCOMPRESSED])

    def test_claims_hold_from_n_29_on(self) -> None:
        """For every n from 29 to 60 and every seed from 0 to 199, the generated presets show what the notebook's
        "Which column suits which scheme" and the comment on the presets say. With "sort first" off, few distinct
        values are won by dictionary encoding, long runs by RLE (run-length encoding), sorted IDs (identifiers) with
        small gaps by delta encoding, each winner smaller than the column; random numbers are larger than the column
        under every scheme, under dictionary encoding most of all. Sorted first, random numbers are smaller under
        delta encoding than the column, and few distinct values smaller under RLE than under dictionary encoding. At
        n = 28, seed 68 draws random numbers that delta encoding stores in as many bits as the column, 560, so 29 is
        the smallest n for which all of these wins and losses hold.

        Would fail if a generator lost its property at some n or seed from 29 on, or if the random numbers at n = 28
        no longer tied, so that the notebook named a larger n than needed.
        """
        winners: dict[str, str] = {
            FEW_DISTINCT: DICTIONARY,
            LONG_RUNS: RUN_LENGTH,
            SMALL_GAPS: DELTA,
        }
        failures: list[str] = []
        for count in range(RELIABLE_COUNT, MAX_VALUES + 1):
            for seed in SWEEP_SEEDS:
                # with "sort first" off, each preset is won by its scheme, which is smaller than the column:
                for name, scheme in winners.items():
                    bits: dict[str, int] = sizes_of(preset_values(name, count, seed))
                    if (
                        smallest_scheme(bits) != scheme
                        or bits[scheme] >= bits[UNCOMPRESSED]
                    ):
                        failures.append(f"{name}, n = {count}, seed {seed}: {bits}")
                # random numbers: every scheme larger than the column, dictionary encoding most of all:
                bits = sizes_of(preset_values(RANDOM_NUMBERS, count, seed))
                if not (
                    bits[UNCOMPRESSED] < min(bits[RUN_LENGTH], bits[DELTA])
                    and max(bits[RUN_LENGTH], bits[DELTA]) < bits[DICTIONARY]
                ):
                    failures.append(f"random numbers, n = {count}, seed {seed}: {bits}")
                # sorted first: delta encoding compresses random numbers, RLE beats dictionary encoding on few
                # distinct values:
                random_sorted: dict[str, int] = sizes_of(
                    prepare(preset_values(RANDOM_NUMBERS, count, seed), sort_first=True)
                )
                few_sorted: dict[str, int] = sizes_of(
                    prepare(preset_values(FEW_DISTINCT, count, seed), sort_first=True)
                )
                if (
                    random_sorted[DELTA] >= random_sorted[UNCOMPRESSED]
                    or few_sorted[RUN_LENGTH] >= few_sorted[DICTIONARY]
                ):
                    failures.append(
                        f"sorted first, n = {count}, seed {seed}: {random_sorted}, {few_sorted}"
                    )
        self.assertEqual([], failures)
        # one value fewer, and delta encoding of random numbers can tie with the column:
        bits = sizes_of(preset_values(RANDOM_NUMBERS, RELIABLE_COUNT - 1, 68))
        self.assertEqual((560, 560), (bits[UNCOMPRESSED], bits[DELTA]))

    def test_small_n_leaves_more_to_chance(self) -> None:
        """With fewer than 29 values, chance has more say, as the notebook says: at n = 3 and seed 1, few distinct
        values are three different cities, which RLE (run-length encoding) stores in fewer bits than dictionary
        encoding; at n = 2 and seed 1, delta encoding stores the random numbers 140891, 596853 in 39 bits, one fewer
        than the column; and for n from 1 to 28 and the seeds 0 to 199, delta encoding saves at most 8 bits on random
        numbers, a few bits, as the notebook says.

        Would fail if these generated columns changed, or if delta encoding of random numbers saved more than a few
        bits at a small n.
        """
        # few distinct values that are all different: RLE wins:
        cities: tuple[Value, ...] = preset_values(FEW_DISTINCT, 3, DEFAULT_SEED)
        self.assertEqual(("new york", "saarbruecken", "cuppertino"), cities)
        self.assertEqual(RUN_LENGTH, best_scheme(cities))
        # two random numbers whose difference, positive, takes 19 bits, one fewer than the 20 of the larger number:
        # delta encoding saves a bit:
        numbers: tuple[Value, ...] = preset_values(RANDOM_NUMBERS, 2, DEFAULT_SEED)
        self.assertEqual((140891, 596853), numbers)
        bits: dict[str, int] = bits_of(numbers)
        self.assertEqual((40, 39), (bits[UNCOMPRESSED], bits[DELTA]))
        # the most delta encoding saves on random numbers below n = 29:
        savings: list[int] = []
        for count in range(1, RELIABLE_COUNT):
            for seed in SWEEP_SEEDS:
                column: tuple[Value, ...] = preset_values(RANDOM_NUMBERS, count, seed)
                savings.append(list_bits(column) - encode(DELTA, column).size_bits())
        self.assertEqual(8, max(savings))

    def test_n_values_and_the_same_column_for_the_same_seed(self) -> None:
        """A generated preset has exactly n values, for n = 1, 24 and 60, also where "long runs" cuts its last run;
        the same n and seed give the same column again, and the seeds 0 and 1 give different columns.

        Would fail if "long runs" did not cut its last run at n, if the draw used Python's shared random generator
        instead of one seeded per call, or if the seed were ignored.
        """
        for name in GENERATED_PRESETS:
            for count in (1, DEFAULT_COUNT, MAX_VALUES):
                with self.subTest(preset=name, n=count):
                    # exactly n values, and the same again for the same n and seed:
                    column: tuple[Value, ...] = preset_values(name, count, DEFAULT_SEED)
                    self.assertEqual(count, len(column))
                    self.assertEqual(column, preset_values(name, count, DEFAULT_SEED))
            # another seed draws another column:
            with self.subTest(preset=name, seeds=(0, 1)):
                self.assertNotEqual(
                    preset_values(name, DEFAULT_COUNT, 0),
                    preset_values(name, DEFAULT_COUNT, 1),
                )

    def test_n_out_of_range(self) -> None:
        """A generated preset with n = 0 or n = 61 raises a ValueError that names the range and the n given.

        Would fail if n = 0 returned an empty column, which delta encoding cannot encode, or if n = 61 went beyond the
        limit of the input text.
        """
        for name in GENERATED_PRESETS:
            for count in (0, MAX_VALUES + 1):
                with self.subTest(preset=name, n=count):
                    with self.assertRaises(ValueError) as caught:
                        preset_values(name, count, DEFAULT_SEED)
                    self.assertEqual(
                        f"n goes from 1 to 60, got {count}.", str(caught.exception)
                    )

    def test_unknown_preset(self) -> None:
        """A name that is not a preset raises a ValueError that names the presets and the name given.

        Would fail if an unknown name fell through to a generated preset, e.g. to random numbers, the last branch of
        the generator.
        """
        with self.assertRaises(ValueError) as caught:
            preset_values("zipf distribution")
        self.assertEqual(
            f"The preset must be one of {PRESETS}, got 'zipf distribution'.",
            str(caught.exception),
        )


class CaptionLengthTest(unittest.TestCase):
    """Every caption fits into the room the view keeps for it."""

    def test_every_caption_fits(self) -> None:
        """No caption of any scheme has more than MAX_CAPTION_LENGTH characters, with and without "sort first": on the
        lecture presets, on every generated preset with 60 values (seeds 0 to 2), and on the columns that reach the
        longest caption of each scheme. These are 60 distinct strings of 20 characters, whose codes have two digits
        (dictionary encoding, 83 characters: ``Read code 10, look up entry 10 of the dictionary:
        "10xxxxxxxxxxxxxxxxxx", append it``); ten runs of one string each, then a run of 50, so that a run's position
        and its count both have two digits (RLE (run-length encoding), 82 characters: ``Read run 10:
        ("zzzzzzzzzzzzzzzzzzzz", 50), append "zzzzzzzzzzzzzzzzzzzz" (1 of 50)``), and 60 equal strings of 20
        characters, one run of count 60; and 60 integers alternating between -10^12 and 10^12, whose differences are
        ±2 · 10^12 (delta encoding, 89 characters, the longest of all: ``Read difference +2000000000000:
        -1000000000000 + 2000000000000 = 1000000000000, append it``).

        Would fail if a caption outgrew the limit at the playground's extremes (60 values, strings of 20 characters,
        integers of 13 digits and a sign); and, as the test checks the longest caption of each scheme by its length,
        if one of them changed without this docstring, e.g. if the RLE caption of a run's first value wrote its string
        a third time (about 104 characters, within the limit, but no longer 82).
        """
        # the lecture presets and the generated presets with 60 values:
        columns: list[tuple[Value, ...]] = [
            preset_values(name) for name in LECTURE_PRESETS
        ]
        for name in GENERATED_PRESETS:
            for seed in range(3):
                columns.append(preset_values(name, MAX_VALUES, seed))
        # 60 distinct strings of 20 characters; ten runs of one of them and a run of 50; 60 equal strings:
        distinct: tuple[Value, ...] = tuple(
            f"{number:02d}" + "x" * (MAX_STRING_LENGTH - 2)
            for number in range(MAX_VALUES)
        )
        columns.append(distinct)
        columns.append(distinct[:10] + ("z" * MAX_STRING_LENGTH,) * (MAX_VALUES - 10))
        columns.append(("ü" * MAX_STRING_LENGTH,) * MAX_VALUES)
        # integers at the bounds, alternating, so that every difference is ±2 · 10^12:
        columns.append(
            tuple(
                MAX_MAGNITUDE if position % 2 else -MAX_MAGNITUDE
                for position in range(MAX_VALUES)
            )
        )
        # the captions of every scheme, with and without sorting first:
        captions: dict[str, set[str]] = {scheme: set() for scheme in SCHEMES}
        for column in columns:
            for sort_first in (False, True):
                prepared: tuple[Value, ...] = prepare(column, sort_first)
                for scheme in applicable_schemes(prepared):
                    captions[scheme].update(
                        frame.caption for frame in encode(scheme, prepared).frames()
                    )
        # none is too long:
        self.assertEqual(
            [],
            sorted(
                caption
                for texts in captions.values()
                for caption in texts
                if len(caption) > MAX_CAPTION_LENGTH
            ),
        )
        # the longest caption of each scheme:
        self.assertEqual(
            {DICTIONARY: 83, RUN_LENGTH: 82, DELTA: 89},
            {
                scheme: max(len(caption) for caption in texts)
                for scheme, texts in captions.items()
            },
        )


class SchemesTest(unittest.TestCase):
    """Which schemes can encode a column, and the errors of ``encode``."""

    def test_unknown_scheme(self) -> None:
        """``encode`` with a scheme that is not one of SCHEMES raises a ValueError that names the schemes and the
        scheme given.

        Would fail if an unknown scheme fell through to one of the schemes, e.g. to delta encoding, the last one
        checked.
        """
        with self.assertRaises(ValueError) as caught:
            encode("huffman", (1, 2))
        self.assertEqual(
            "The scheme must be one of ('dictionary', 'RLE', 'delta'), got 'huffman'.",
            str(caught.exception),
        )

    def test_delta_needs_integers(self) -> None:
        """``encode`` with delta encoding raises a ValueError for a column of strings, also for one whose values are
        mostly numbers.

        Would fail if delta encoding subtracted the strings and crashed with a TypeError, or turned strings of digits
        into integers.
        """
        for column in (("a", "b"), parse_column("1, 2, x")):
            with self.subTest(column=column):
                with self.assertRaises(ValueError) as caught:
                    encode(DELTA, column)
                self.assertEqual(
                    "Delta encoding needs a column of integers.", str(caught.exception)
                )

    def test_string_column_has_no_delta(self) -> None:
        """A column of strings, also one whose values are mostly numbers, gets dictionary encoding and RLE (run-length
        encoding) but no delta encoding, among the applicable schemes and in the comparison table; a column of
        integers gets all three.

        Would fail if a column of strings offered delta encoding, on which the comparison would then raise, or if a
        column of integers lost a scheme.
        """
        strings: tuple[Value, ...] = parse_column("1, 2, x")
        self.assertEqual((DICTIONARY, RUN_LENGTH), applicable_schemes(strings))
        self.assertEqual(
            [UNCOMPRESSED, DICTIONARY, RUN_LENGTH],
            [row.scheme for row in compare(strings)],
        )
        # a column of integers gets all three:
        self.assertEqual(SCHEMES, applicable_schemes(parse_column("1, 2, 3")))
