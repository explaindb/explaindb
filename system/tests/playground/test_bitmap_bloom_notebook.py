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
"""Tests that the numbers of the notebook Bitmap-and-Bloom-Filter-Playground.ipynb are those its playgrounds give."""

from __future__ import annotations

import json
import math
import random
import re
import unittest
from pathlib import Path

from system.indexes.bloom_filters import BloomFilter
from system.playground.bitmap_playground import (
    CITY,
    COLLEAGUES,
    COLLEAGUES_NAMES,
    EQUAL,
    GREATER_OR_EQUAL,
    LESS,
    STREET,
    YEAR,
    Bits,
    Condition,
    Frame,
    Predicate,
    Value,
    evaluate,
    list_order,
    operators_for,
    size_bits,
)
from system.playground.bitmap_widgets import BitmapPlayground
from system.playground.bloom_filter_playground import (
    LECTURE_BITS,
    LECTURE_HASH_FUNCTIONS,
    LECTURE_INSERTS,
    LECTURE_LOOKUPS,
    MAX_KEYS,
    MAX_MEASURED_HASHES,
    MAX_STEP_HASH_FUNCTIONS,
    MEASURED_LOOKUPS,
    SLIDE_CURVES,
    SLIDE_HASH_VALUES,
    BloomFrame,
    Measurement,
    Setter,
    SlideHashIterator,
    best_whole_k,
    enumeration,
    false_positive_rate,
    measure,
    optimal_k,
    trace,
)
from system.playground.bloom_filter_widgets import (
    FUNCTION_COLOURS,
    FUNCTION_STROKES,
    BloomFilterPlayground,
    FalsePositivePlayground,
    grouped,
)
from system.tests.playground.test_raid_widgets import press

# the notebook that shows both playgrounds:
NOTEBOOK: Path = (
    Path(__file__).parents[3] / "notebooks" / "Bitmap-and-Bloom-Filter-Playground.ipynb"
)


def notebook_text() -> str:
    """Returns the text of the notebook's Markdown cells, each run of white space, a line break included, as one
    space."""
    cells: list[dict] = json.loads(NOTEBOOK.read_text(encoding="utf-8"))["cells"]
    return " ".join(
        " ".join("".join(cell["source"]).split())
        for cell in cells
        if cell["cell_type"] == "markdown"
    )


def names(bits: Bits | None) -> list[str]:
    """Returns the names of the rows whose bit is set, in the order of the table; none for no bits."""
    return [name for name, bit in zip(COLLEAGUES_NAMES, bits or ()) if bit]


def result(predicate: Predicate) -> tuple[int, int, int, list[str]]:
    """Returns what the evaluation of a predicate ends with: the lists read, the bit operations, the bits read and
    the names of the rows of the result."""
    final: Frame = evaluate(COLLEAGUES, predicate)[-1]
    return final.lists_read, final.operations, final.bits_read, names(final.final)


def digits(number: float, significant: int) -> str:
    """Returns a number with as many significant digits as the notebook gives it, trailing zeros kept: 0.00120."""
    return f"{number:#.{significant}g}"


def written(number: int) -> str:
    """Returns a whole number as the notebook's text writes it: up to four digits as they are (1000), more in groups
    of three as the view writes them (10 000), with a plain space between the groups, as :func:`notebook_text` turns
    every run of white space into one."""
    return str(number) if number < 10_000 else " ".join(grouped(number).split())


class NotebookNumbersTest(unittest.TestCase):
    """The numbers of the notebook's text, each computed by the playgrounds, and each found in the text."""

    def setUp(self) -> None:
        """Reads the notebook's text."""
        self.text: str = notebook_text()

    def assert_quoted(self, *phrases: str) -> None:
        """Asserts that the notebook's text contains each phrase, white space compared as single spaces."""
        for phrase in phrases:
            self.assertIn(phrase, self.text)

    def test_bitmap_and(self) -> None:
        """The bitmap playground starts with ``city = berlin AND street = unistreet``, which reads 2 lists, does 1 bit
        operation, reads 24 bits and selects tim and alekh, as the notebook says.

        Would fail if the playground's start predicate or its counters changed without the notebook's text.
        """
        # the playground's start predicate and what its evaluation ends with:
        predicate: Predicate = BitmapPlayground().predicate
        second: Condition | None = predicate.second
        assert second is not None
        lists, operations, bits, rows = result(predicate)
        self.assert_quoted(
            f"starts with `{predicate}`",
            f"It reads the list of {predicate.first.constant} and the list of {second.constant} and "
            f"{predicate.connective}s them",
            f"{lists} lists, {operations} bit operation, {bits} bits read, and the rows {enumeration(rows)}",
        )

    def test_bitmap_ranges(self) -> None:
        """``year of birth < 1984`` reads the 5 lists of 1979 to 1983 with 4 ORs, 60 bits and selects 7 rows; ``= 1984``
        reads one list (frank), ``≥ 1986`` two lists with one OR (felix and jorge), and ``< 1979`` no list.

        Would fail if a range read other lists than the notebook names, or if its counters or rows changed.
        """
        # year of birth < 1984, list by list:
        before_1984: Predicate = Predicate(Condition(YEAR, LESS, 1984))
        read: list[str] = [
            str(f.read) for f in evaluate(COLLEAGUES, before_1984) if f.read is not None
        ]
        lists, operations, bits, rows = result(before_1984)
        self.assert_quoted(
            f"reads the lists of {enumeration(read)}: {lists} lists and {operations} ORs, {bits} bits read, "
            f"{len(rows)} rows."
        )
        # one list, two lists with one OR, no list:
        single: Predicate = Predicate(Condition(YEAR, EQUAL, 1984))
        single_lists, _, _, single_rows = result(single)
        self.assertEqual(1, single_lists)
        two: Predicate = Predicate(Condition(YEAR, GREATER_OR_EQUAL, 1986))
        two_lists, two_operations, _, two_rows = result(two)
        self.assertEqual((2, 1), (two_lists, two_operations))
        none: Predicate = Predicate(Condition(YEAR, LESS, 1979))
        self.assertEqual((0, 0, 0, []), result(none))
        self.assert_quoted(
            f"`{single}` reads a single list ({enumeration(single_rows)})",
            f"`{two}` two lists with one OR ({enumeration(two_rows)})",
            f"`{none}` reads no list at all",
        )

    def test_bitmap_operators_and_sizes(self) -> None:
        """Year of birth has the lists of the years 1979 to 1987 and offers =, <, ≤, >, ≥, street and city only =; a
        list has 12 bits, one per row, and the bitmap indexes of city, street and year of birth have 36 (3 × 12), 48
        (4 × 12) and 108 (9 × 12) bits.

        Would fail if the years, the operators of a column or the size of an index changed without the notebook's
        text.
        """
        # the years of the lists of year of birth, each year from the first to the last:
        years: tuple[Value, ...] = list_order(COLLEAGUES[YEAR])
        self.assertEqual(
            tuple(range(int(years[0]), int(years[-1]) + 1)),
            years,
        )
        # the operators of the three columns:
        self.assertEqual(
            ((EQUAL,), (EQUAL,)),
            (operators_for(COLLEAGUES[STREET]), operators_for(COLLEAGUES[CITY])),
        )
        # the size of each index: one list per distinct value, one bit per row in each list:
        rows: int = len(COLLEAGUES_NAMES)
        lists: dict[str, int] = {
            column: len(list_order(COLLEAGUES[column]))
            for column in (CITY, STREET, YEAR)
        }
        sizes: dict[str, int] = {
            column: size_bits(COLLEAGUES[column]) for column in (CITY, STREET, YEAR)
        }
        self.assertEqual({column: lists[column] * rows for column in lists}, sizes)
        self.assert_quoted(
            f"as on the slides about the years {years[0]} to {years[-1]}",
            f"every operator works ({', '.join(operators_for(COLLEAGUES[YEAR]))}); street and city offer only "
            f"{EQUAL}",
            f"bits read, {rows} per list, one per row",
            f"{sizes[CITY]} bits for city ({lists[CITY]} lists × {rows} rows), {sizes[STREET]} for street "
            f"({lists[STREET]} × {rows}) and {sizes[YEAR]} for year of birth ({lists[YEAR]} × {rows})",
        )

    def test_lecture_bloom_filter(self) -> None:
        """The lecture's filter (M = 42, k = 3) inserts 12781 into bits 0, 10 and 30, bit 30 set before by h1 of
        983764; the lookup of 2956 finds bit 7 (h1) set and bit 16 (h2) 0, the slide's h3(2956) being 41; 7431 finds
        bits 10, 12 and 19 set by 12781, 424342 and 983764; 983764 is a true positive; at the end 17 hash values are
        computed and 8 bits read.

        Would fail if the slides' hash values or the trace changed without the notebook's text.
        """
        frames: tuple[BloomFrame, ...] = trace(
            LECTURE_BITS,
            LECTURE_HASH_FUNCTIONS,
            LECTURE_INSERTS,
            LECTURE_LOOKUPS,
            SlideHashIterator,
        )
        # the steps of the insert of 12781 and of the three lookups:
        insert, true_positive, definitely_not, false_positive = frames[3:7]
        # the filter and its keys:
        self.assert_quoted(
            f"a Bloom filter of M = {LECTURE_BITS} bits with k = {LECTURE_HASH_FUNCTIONS} hash functions",
            f"the keys {enumeration([str(key) for key in LECTURE_INSERTS])} are inserted, then "
            f"{enumeration([str(key) for key in LECTURE_LOOKUPS])} are looked up",
        )
        # the insert of 12781 finds one bit set, by one key before it:
        found_set: list[int] = [
            position for position, one in zip(insert.positions, insert.ones) if one
        ]
        self.assertEqual(1, len(found_set))
        setters: tuple[Setter, ...] = frames[2].setters[found_set[0]]
        self.assertEqual(1, len(setters))
        self.assert_quoted(
            f"Step to the insert of {insert.key}: its hash values are "
            f"{enumeration([str(position) for position in insert.positions])}, and bit {found_set[0]} is 1 already, "
            f"set by h{setters[0].function} of {setters[0].key}"
        )
        # 2956 finds its first bit set and stops at its second; the slide gives h3 all the same:
        self.assertEqual((True, False), definitely_not.ones)
        self.assert_quoted(
            f"the lookup of {definitely_not.key} finds bit {definitely_not.positions[0]} (h1) set but bit "
            f"{definitely_not.positions[1]} (h2) 0",
            f"the slide shows h3({definitely_not.key}) = {SLIDE_HASH_VALUES[LECTURE_LOOKUPS[1]][2]}",
        )
        # 7431 finds all three of its bits set, each by another key, and 983764 is a true positive:
        self.assertEqual((True, True, True), false_positive.ones)
        keys: list[int] = [
            false_positive.setters[bit][0].key for bit in false_positive.positions
        ]
        self.assertEqual(3, len(set(keys)))
        self.assert_quoted(
            f"the lookup of {false_positive.key} finds bits "
            f"{enumeration([str(position) for position in false_positive.positions])} all set, by three different "
            f"keys ({enumeration([str(key) for key in keys])})",
            f"The lookup of {true_positive.key} finds its own bits: a {true_positive.verdict}.",
        )
        # the counters at the end:
        self.assert_quoted(
            f"the filter has computed {frames[-1].hashes} hash values and the lookups have read "
            f"{frames[-1].bits_read} bits"
        )

    def test_own_keys(self) -> None:
        """The universal hash functions send 424342 to bits 37, 32 and 0 for M = 42 and k = 3, with the prime
        p = 2^31 - 1 = 2 147 483 647, whose keys go from 0 to 2 147 483 646.

        Would fail if the hash functions or their prime changed without the notebook's text.
        """
        # the hash values of 424342 for M = 42 and k = 3:
        key, bits, hash_functions = 424342, 42, 3
        positions: list[int] = list(
            BloomFilter.UniversalHashIterator(key, hash_functions, bits)
        )
        # the prime, and the keys below it:
        prime: int = BloomFilter.UniversalHashIterator.PRIME
        self.assertEqual(2**31 - 1, prime)
        self.assert_quoted(
            f"insert {key} with M = {bits} and k = {hash_functions}: the universal hash functions send it to the "
            f"bits {enumeration([str(position) for position in positions])}",
            f"p = 2³¹ − 1 = {written(prime)}",
            f"whole numbers from 0 to {written(prime - 1)}",
        )

    def test_seeds_of_the_hash_functions(self) -> None:
        """The coefficients of h1 are drawn from random.Random(0) and those of h2 from random.Random(1), first
        a_i = 1 + int(r · (p - 1)), then b_i = int(r · p), and h1 and h2 of 424342 for M = 42 are computed with them,
        as the notebook says: "seeded with 0 for h1, 1 for h2 and so on".

        Would fail if h_i were seeded with i instead of i - 1, or if the iterator used other coefficients than those
        of its function, without the notebook's text.
        """
        # h1 and h2 of 424342 for M = 42:
        prime: int = BloomFilter.UniversalHashIterator.PRIME
        positions: list[int] = list(BloomFilter.UniversalHashIterator(424342, 2, 42))
        for seed in range(2):
            with self.subTest(seed=seed):
                # the coefficients drawn with the seed, as the docstring of the hash functions describes:
                generator: random.Random = random.Random(seed)
                a: int = 1 + int(generator.random() * (prime - 1))
                b: int = int(generator.random() * prime)
                self.assertEqual(
                    (a, b), BloomFilter.UniversalHashIterator.coefficients(seed)
                )
                # the hash function seeded so, h1 for the seed 0, computes this position:
                self.assertEqual(((a * 424342 + b) % prime) % 42, positions[seed])
        self.assert_quoted(
            "drawn once, from a generator seeded with "
            + ", ".join(f"{seed} for h{seed + 1}" for seed in range(2))
            + " and so on"
        )

    def test_bounds_of_the_step_view(self) -> None:
        """The step view takes M from 1 to 200, k from 1 to 8, one colour for each, and at most 30 keys per input.

        Would fail if a bound of an input changed without the notebook's text, or if k could be larger than the
        number of colours.
        """
        playground = BloomFilterPlayground()
        # one colour per hash function, for each k the view offers:
        self.assertEqual(MAX_STEP_HASH_FUNCTIONS, playground.hash_functions.max)
        self.assertEqual(
            (MAX_STEP_HASH_FUNCTIONS, MAX_STEP_HASH_FUNCTIONS),
            (len(FUNCTION_COLOURS), len(FUNCTION_STROKES)),
        )
        self.assert_quoted(
            f"the bits of the filter ({playground.bits.min} to {playground.bits.max}) and the hash functions "
            f"({playground.hash_functions.min} to {len(FUNCTION_COLOURS)}, one colour each)",
            f"at most {MAX_KEYS} each",
        )

    def test_bounds_of_the_rate_view(self) -> None:
        """The view of the false-positive rate takes M up to 1 000 000, n up to 100 000 and k up to 100, starts with
        M = 100 000, n = 10 000 and k = 7, and measures with 10 000 lookups and at most 2 000 000 hash values; its
        chart has the slide's curves of k = 1, 2, 3, 4 and 6; a measurement without a false positive shows the rate
        as "below 1 in 10 000".

        Would fail if a bound, a start value, a curve or the text of a rate too small to measure changed without the
        notebook's text.
        """
        playground = FalsePositivePlayground()
        # the bounds and the start values of the inputs:
        self.assert_quoted(
            f"the bits (up to {written(playground.bits.max)}), the keys inserted (up to "
            f"{written(playground.keys.max)}) and the hash functions (up to {playground.hash_functions.max})",
            f"The view starts with the slides' M = {written(playground.bits.value)} bits, "
            f"n = {written(playground.keys.value)} keys and k = {playground.hash_functions.value}",
        )
        # the measurement and the curves:
        self.assert_quoted(
            f"looks up {written(MEASURED_LOOKUPS)} other random keys",
            f"A measurement that would compute more than {written(MAX_MEASURED_HASHES)} hash values does not run",
            f"p over n for k = {enumeration([str(k) for k in SLIDE_CURVES])}",
        )
        # a measurement without a false positive, n = 10, and the rate the view writes for it:
        playground.keys.value = 10
        press(playground.measure_button)
        found: re.Match[str] | None = re.search(
            r"\((below [^)]*)\)", playground.measured.value
        )
        assert found is not None
        shown: str = " ".join(found.group(1).split())
        self.assert_quoted(
            f"With {written(MEASURED_LOOKUPS)} lookups, a rate below 1 in {written(MEASURED_LOOKUPS)} cannot be "
            f'measured: if no lookup is a false positive, the view says "{shown}".'
        )

    def test_slides_curves(self) -> None:
        """For M = 100 000 and n = 1000, k = 1 gives p = 0.00995, k = 2 gives 0.00039 and the optimal k is 69.3; at
        n = 25 000 the optimal k is 2.77, and k = 6 gives p = 0.220 against 0.147 for k = 3.

        Would fail if the formulas changed without the notebook's text.
        """
        bits: int = 100_000
        # few keys: the rates of one and two hash functions, and the optimal k:
        few: int = 1000
        self.assert_quoted(
            f"with M = {written(bits)} and n = {written(few)}, one hash function gives p = "
            f"{digits(false_positive_rate(bits, few, 1), 3)} and two give "
            f"{digits(false_positive_rate(bits, few, 2), 2)}; the optimal k is {digits(optimal_k(bits, few), 3)}"
        )
        # more keys: the optimal k, and the rates of six and three hash functions:
        many: int = 25_000
        self.assert_quoted(
            f"at n = {written(many)} it is {digits(optimal_k(bits, many), 3)}, and k = 6 gives p = "
            f"{digits(false_positive_rate(bits, many, 6), 3)} against "
            f"{digits(false_positive_rate(bits, many, 3), 3)} for k = 3"
        )

    def test_start_values(self) -> None:
        """M = 100 000 and n = 10 000 give the optimal k 6.93, the best whole k 7 and p = 0.00819; a measurement with
        the view's start values finds about 80 false positives among its 10 000 lookups (between 60 and 100).

        Would fail if the formulas, the start seed or the measurement changed so much that the notebook's "about 80"
        no longer held.
        """
        # the view's start values, and the best whole k for them:
        playground = FalsePositivePlayground()
        bits: int = playground.bits.value
        keys: int = playground.keys.value
        whole: int = best_whole_k(bits, keys)
        # the measurement with the view's start values:
        measurement: Measurement | None = measure(
            bits, keys, playground.hash_functions.value, playground.seed.value
        )
        assert measurement is not None
        self.assertGreaterEqual(measurement.false_positives, 60)
        self.assertLessEqual(measurement.false_positives, 100)
        self.assert_quoted(
            f"M = {written(bits)} and n = {written(keys)} give the optimal k = {digits(optimal_k(bits, keys), 3)}, "
            f"so the best whole k is {whole} and p = {digits(false_positive_rate(bits, keys, whole), 3)}",
            f"about 80 of the {written(measurement.lookups)} lookups are false positives",
        )

    def test_why_more_keys_mean_fewer_hash_functions(self) -> None:
        """The notebook derives the optimal k in four steps, and each step holds: (1 - 1/M)^(kn) is about e^(-kn/M);
        p ≈ (1 - e^(-kn/M))^k, which is the rate of the playground; with q = e^(-kn/M), ln p = -(M/n) · ln q ·
        ln(1 - q), where ln q · ln(1 - q) is symmetric and largest at q = 1/2; so k_opt = (M/n) · ln 2 ≈ 0.69 · M/n
        with p_opt = (1/2)^k_opt, which the rate of the best whole k only just exceeds, and twice as many keys halve
        the optimal k.

        Would fail if the formula of the optimal k changed without the notebook's text, or if the text quoted another
        formula.
        """
        bits: int = 100_000
        keys: int = 10_000
        best: float = optimal_k(bits, keys)
        # step 1: the share of bits still 0 is about e^(-kn/M), here for the start values:
        self.assertAlmostEqual(
            (1 - 1 / bits) ** (7 * keys), math.exp(-7 * keys / bits), places=5
        )

        # step 3: ln p of the playground's rate is -(M/n) · ln q · ln(1 - q), and that product is the same for q and
        # 1 - q, and largest at q = 1/2:
        def product(q: float) -> float:
            """Returns ln q · ln(1 - q)."""
            return math.log(q) * math.log(1 - q)

        self.assertAlmostEqual(
            math.log(false_positive_rate(bits, keys, 7)),
            -(bits / keys) * product(math.exp(-7 * keys / bits)),
        )
        for q in (i / 100 for i in range(1, 100)):
            self.assertAlmostEqual(product(q), product(1 - q))
            self.assertLessEqual(product(q), product(0.5))
        # step 4: at the optimal k half of the bits are still 0, p is (1/2)^k_opt there, the rate of the best whole
        # k, 7, lies less than 1 % above it, and twice as many keys halve k_opt:
        self.assertAlmostEqual(math.exp(-best * keys / bits), 0.5)
        p_opt: float = 0.5**best
        self.assertAlmostEqual((-math.expm1(-best * keys / bits)) ** best / p_opt, 1.0)
        whole_rate: float = false_positive_rate(bits, keys, best_whole_k(bits, keys))
        self.assertGreater(whole_rate, p_opt)
        self.assertLess(whole_rate, 1.01 * p_opt)
        self.assertAlmostEqual(optimal_k(bits, 2 * keys), best / 2)
        # the formulas of the four steps as the notebook writes them:
        self.assert_quoted(
            r"$$\left(1 - \frac{1}{M}\right)^{kn} = \left(\left(1 - \frac{1}{M}\right)^{M}\right)^{kn/M} "
            r"\approx e^{-kn/M},$$",
            r"$$p \approx \left(1 - e^{-kn/M}\right)^{k}.$$",
            r"$$\ln p = k \cdot \ln(1 - q) = -\frac{M}{n} \cdot \ln q \cdot \ln(1 - q).$$",
            r"k_\text{opt} = \frac{M}{n} \cdot \ln 2 \approx "
            + digits(math.log(2), 2)
            + r" \cdot \frac{M}{n}, \qquad p_\text{opt} = \left(\frac{1}{2}\right)^{k_\text{opt}}.$$",
        )

    def test_lecture_filter_rates(self) -> None:
        """The lecture's filter, M = 42, n = 3 and k = 3, has p = 0.0072; its optimal k is 9.7, k = 10 gives
        p = 0.00120 and k = 9 gives 0.00121, so the best whole k is 10.

        Would fail if the formulas or the choice of the best whole k changed without the notebook's text.
        """
        # the lecture's filter: its M, and its keys inserted:
        bits: int = LECTURE_BITS
        keys: int = len(LECTURE_INSERTS)
        # the optimal k, and its upper neighbour, the best whole k:
        best: float = optimal_k(bits, keys)
        upper, lower = math.ceil(best), math.floor(best)
        self.assertEqual(upper, best_whole_k(bits, keys))
        self.assert_quoted(
            f"M = {bits}, n = {keys} and k = {LECTURE_HASH_FUNCTIONS} give p = "
            f"{digits(false_positive_rate(bits, keys, LECTURE_HASH_FUNCTIONS), 2)}. The optimal k is "
            f"{digits(best, 2)}: k = {upper} gives p = {digits(false_positive_rate(bits, keys, upper), 3)} and "
            f"k = {lower} gives {digits(false_positive_rate(bits, keys, lower), 3)}, so the best whole k is {upper}."
        )

    def test_full_filter(self) -> None:
        """M = n = 100 000 give the optimal k 0.69, the best whole k 1 and p = 0.632.

        Would fail if an optimal k below 1 gave another best whole k, or if the formula changed without the notebook's
        text.
        """
        bits: int = 100_000
        whole: int = best_whole_k(bits, bits)
        self.assert_quoted(
            f"M = n = {written(bits)} give the optimal k = {digits(optimal_k(bits, bits), 2)}; the best whole k is "
            f"{whole}, and p = {digits(false_positive_rate(bits, bits, whole), 3)}"
        )
