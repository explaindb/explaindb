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
"""Tests for the Bloom filter playground's model: the lecture's trace, the false-positive rate and the optimal k."""

from __future__ import annotations

import math
import random
import unittest

from system.indexes.bloom_filters import BloomFilter
from system.playground.bloom_filter_playground import (
    DEFINITELY_NOT,
    FALSE_POSITIVE,
    LECTURE_BITS,
    LECTURE_HASH_FUNCTIONS,
    LECTURE_INSERTS,
    LECTURE_LOOKUPS,
    MAX_HASH_FUNCTIONS,
    MAX_KEYS,
    MAX_MEASURED_HASHES,
    MEASURED_LOOKUPS,
    TRUE_POSITIVE,
    BloomFrame,
    Measurement,
    Setter,
    SlideHashIterator,
    best_whole_k,
    build_filter,
    counted,
    curve_keys,
    false_positive_rate,
    measure,
    measurement_fits,
    optimal_k,
    optimal_k_curve,
    parse_keys,
    rate_curve,
    trace,
)


def set_bits(frame: BloomFrame) -> set[int]:
    """Returns the bits that are 1 in a frame."""
    return {position for position, setters in enumerate(frame.setters) if setters}


class FixedHashIterator(BloomFilter.HashIterator):
    """Hash values chosen by hand for up to k = 3 hash functions and M = 10 bits; fewer functions give the first
    values."""

    # the positions h1, h2, h3 of each key:
    POSITIONS: dict[int, tuple[int, int, int]] = {
        1: (3, 5, 8),
        2: (3, 5, 3),
        3: (3, 5, 8),
        7: (4, 4, 6),
        9: (3, 5, 6),
    }

    def __init__(
        self, key: int, number_of_hash_functions: int, number_of_available_bits: int
    ) -> None:
        """See :meth:`BloomFilter.HashIterator.__init__`."""
        self.values: tuple[int, ...] = self.POSITIONS[key][:number_of_hash_functions]
        self.evaluated_hash_functions: int = 0

    def __next__(self) -> int:
        """See :meth:`BloomFilter.HashIterator.__next__`."""
        if self.evaluated_hash_functions == len(self.values):
            raise StopIteration
        self.evaluated_hash_functions += 1
        return self.values[self.evaluated_hash_functions - 1]


class LectureTraceTest(unittest.TestCase):
    """The lecture's example: M = 42, k = 3, inserts 424342, 983764, 12781 and looks up 983764, 2956, 7431."""

    def setUp(self) -> None:
        """Traces the lecture's example with the slides' hash values."""
        self.frames: tuple[BloomFrame, ...] = trace(
            LECTURE_BITS,
            LECTURE_HASH_FUNCTIONS,
            LECTURE_INSERTS,
            LECTURE_LOOKUPS,
            SlideHashIterator,
        )

    def test_number_of_frames(self) -> None:
        """The trace has 7 frames: the start, one per insert and one per lookup, each with the key it inserts or
        looks up.

        Would fail if a key took more than one step, or if a lookup were marked as an insert.
        """
        self.assertEqual(7, len(self.frames))
        # the keys of the frames after the start, the three inserts first:
        self.assertEqual(
            [
                (424342, True),
                (983764, True),
                (12781, True),
                (983764, False),
                (2956, False),
                (7431, False),
            ],
            [(frame.key, frame.inserting) for frame in self.frames[1:]],
        )

    def test_bits_after_the_inserts(self) -> None:
        """After the three inserts the slides' eight bits are 1, and bit 30 was set by h1 of 983764 and found set by
        h3 of 12781 (the slides ask "which color is bit 30?").

        Would fail if a bit hit a second time lost its first setter, if a key set other bits than its hash values,
        or if ``ones`` were read after the insert had set its bits.
        """
        after_inserts: BloomFrame = self.frames[3]
        self.assertEqual({0, 7, 10, 12, 17, 19, 30, 32}, set_bits(after_inserts))
        self.assertEqual(
            (Setter(983764, 1), Setter(12781, 3)), after_inserts.setters[30]
        )
        # 12781 computes all three hash values, and only bit 30 was 1 before:
        self.assertEqual(
            ((0, 10, 30), (False, False, True)),
            (after_inserts.positions, after_inserts.ones),
        )
        self.assertEqual(
            "insert(12781): the hash values 0, 10 and 30; their bits are set to 1. Bit 30 was 1 already.",
            after_inserts.caption,
        )

    def test_verdicts_of_the_lookups(self) -> None:
        """983764 is a true positive, 2956 is definitely not in the set after its second bit, and 7431 is a false
        positive, as all three of its bits were set by other keys.

        Would fail if a key never inserted whose bits are all 1 were called a true positive, if a lookup computed
        hash values after a bit that is 0, or if the counters left out a step's hash values.
        """
        # the verdicts, one per lookup and none for the inserts:
        self.assertEqual(
            [(983764, TRUE_POSITIVE), (2956, DEFINITELY_NOT), (7431, FALSE_POSITIVE)],
            [(f.key, f.verdict) for f in self.frames if f.verdict is not None],
        )
        # the hash values each lookup computes and whether their bits are 1; 2956 stops at bit 16, its second:
        self.assertEqual(
            [
                ((30, 17, 19), (True, True, True)),
                ((7, 16), (True, False)),
                ((10, 12, 19), (True, True, True)),
            ],
            [(f.positions, f.ones) for f in self.frames[4:]],
        )
        self.assertEqual(
            "lookup(2956): bit 16 (h2) is 0, so 2956 is definitely not in the set; the remaining hash values are "
            "not computed.",
            self.frames[5].caption,
        )
        # the counters step by step: 9 hash values for the inserts, then 3, 2 and 3 for the lookups, each a bit read:
        self.assertEqual(
            [(0, 0), (3, 0), (6, 0), (9, 0), (12, 3), (14, 5), (17, 8)],
            [(f.hashes, f.bits_read) for f in self.frames],
        )

    def test_trace_agrees_with_the_bloom_filter(self) -> None:
        """The bits of the trace's last frame are those of the repository's Bloom filter built on the same keys, and
        the filter answers the three lookups as the trace does.

        Would fail if the trace set its bits differently from :class:`BloomFilter`, or if its verdicts disagreed
        with ``contains_key``.
        """
        bloom_filter: BloomFilter = build_filter(
            LECTURE_BITS, LECTURE_HASH_FUNCTIONS, LECTURE_INSERTS, SlideHashIterator
        )
        self.assertEqual(bloom_filter.bit_sequence.as_set(), set_bits(self.frames[-1]))
        # 983764 and 7431 answer "maybe", 2956 "no":
        self.assertEqual(
            [True, False, True],
            [bloom_filter.contains_key(key) for key in LECTURE_LOOKUPS],
        )

    def test_slide_hash_values_only_for_the_lecture_example(self) -> None:
        """The slides' hash values exist only for the lecture's five keys with k = 3 and M = 42: another key, another
        k or another M each raise a ValueError that says so.

        Would fail if the iterator hashed a key the slides do not list, or handed out the slides' positions for another
        k or M, which they were not made for: h3(2956) = 41, for example, lies outside a filter of 41 bits.
        """
        for key, hash_functions, bits, message in (
            (1, 3, 42, "The slides give no hash values for the key 1."),
            (424342, 2, 42, "The slides' hash values are for k = 3 and M = 42."),
            (424342, 3, 41, "The slides' hash values are for k = 3 and M = 42."),
        ):
            with self.subTest(key=key, hash_functions=hash_functions, bits=bits):
                with self.assertRaises(ValueError) as raised:
                    SlideHashIterator(key, hash_functions, bits)
                self.assertEqual(message, str(raised.exception))


class CaptionTest(unittest.TestCase):
    """The captions of inserts and lookups with hash values chosen by hand (:class:`FixedHashIterator`), and the
    counts they write."""

    def test_counted(self) -> None:
        """A number goes with its noun in the singular only for 1: 0 bits, 1 bit, 2 bits.

        Would fail if 0 took the singular or 1 the plural.
        """
        self.assertEqual(
            ["0 bits", "1 bit", "2 bits"], [counted(n, "bit") for n in (0, 1, 2)]
        )

    def test_start_caption_counts_bits_and_hash_functions(self) -> None:
        """The start caption counts each of M and k in the singular for 1 and in the plural otherwise: "1 bit, all 0,
        and 1 hash function" for M = k = 1, "10 bits, all 0, and 1 hash function" for M = 10 and k = 1.

        Would fail if "bits" or "hash functions" stood in the plural for 1, or if both nouns followed the same number.
        """
        for bits, hash_functions, caption in (
            (1, 1, "An empty Bloom filter: 1 bit, all 0, and 1 hash function."),
            (10, 1, "An empty Bloom filter: 10 bits, all 0, and 1 hash function."),
        ):
            with self.subTest(bits=bits, hash_functions=hash_functions):
                start: BloomFrame = trace(
                    bits, hash_functions, (), (), FixedHashIterator
                )[0]
                self.assertEqual(caption, start.caption)

    def test_bits_that_were_1_already(self) -> None:
        """An insert names each bit that was 1 before it once: "Bits 3 and 5 were 1 already." for hash values 3, 5
        and 3, "Bits 3, 5 and 8" for three of them; an insert whose h1 and h2 hit the same new bit names none.

        Would fail if a bit hit twice were named twice, if more than one bit used the singular, or if the bits were
        compared with the bits set during the insert itself instead of before it.
        """
        frames: tuple[BloomFrame, ...] = trace(
            10, 3, (7, 1, 2, 3), (), FixedHashIterator
        )
        # 7 sets bit 4 twice, but no bit was 1 before:
        self.assertEqual(
            "insert(7): the hash values 4, 4 and 6; their bits are set to 1.",
            frames[1].caption,
        )
        # 2 hits bit 3 twice and bit 5 once, both set by the insert of 1 before:
        self.assertEqual(
            "insert(2): the hash values 3, 5 and 3; their bits are set to 1. Bits 3 and 5 were 1 already.",
            frames[3].caption,
        )
        self.assertEqual((True, True, True), frames[3].ones)
        # 3 finds all three of its bits set:
        self.assertEqual(
            "insert(3): the hash values 3, 5 and 8; their bits are set to 1. Bits 3, 5 and 8 were 1 already.",
            frames[4].caption,
        )

    def test_lookup_whose_last_hash_value_finds_a_0(self) -> None:
        """A lookup whose first bit that is 0 is its last hash value, h3, computes all three values, and its caption
        ends with a full stop, without the remark that the remaining hash values are not computed.

        Would fail if the remark were added although no hash value is left, or if the lookup stopped one value early.
        """
        frames: tuple[BloomFrame, ...] = trace(10, 3, (1,), (9,), FixedHashIterator)
        lookup: BloomFrame = frames[-1]
        self.assertEqual(
            ((3, 5, 6), (True, True, False)), (lookup.positions, lookup.ones)
        )
        self.assertEqual(
            "lookup(9): bit 6 (h3) is 0, so 9 is definitely not in the set.",
            lookup.caption,
        )
        self.assertEqual(DEFINITELY_NOT, lookup.verdict)

    def test_captions_of_one_hash_function(self) -> None:
        """With k = 1 the captions use the singular: the insert of 1 names "the hash value 3" and "its bit", the
        insert of 2 adds that bit 3 was 1 already, and the lookups of 1 and of 9, which both hash to bit 3, say
        "bit 3 is 1" for a true and for a false positive.

        Would fail if one hash value were written as a list of hash values or bits, e.g. "the hash values 3; their
        bits are set to 1" or "bits 3 are all 1".
        """
        frames: tuple[BloomFrame, ...] = trace(10, 1, (1, 2), (1, 9), FixedHashIterator)
        # the inserts of 1 and 2, both to bit 3:
        self.assertEqual(
            [
                "insert(1): the hash value 3; its bit is set to 1.",
                "insert(2): the hash value 3; its bit is set to 1. Bit 3 was 1 already.",
            ],
            [frame.caption for frame in frames[1:3]],
        )
        # the lookup of 1, which was inserted, and of 9, which was not:
        self.assertEqual(
            [
                (
                    "lookup(1): bit 3 is 1, so 1 may be in the set, and it is (true positive).",
                    TRUE_POSITIVE,
                ),
                (
                    "lookup(9): bit 3 is 1, so 9 may be in the set, but it was never inserted (false positive).",
                    FALSE_POSITIVE,
                ),
            ],
            [(frame.caption, frame.verdict) for frame in frames[3:]],
        )


class FormulaTest(unittest.TestCase):
    """The false-positive rate (1 - e^(-kn/M))^k and the optimal k = (M/n) * ln 2 of the slides (p29-30)."""

    def test_false_positive_rate(self) -> None:
        """The lecture's example has a false-positive rate of about 0.0072; with M = 100 000 and n = 1000, one hash
        function gives about 0.00995 and two about 0.00039.

        Would fail if the exponent or the power of the formula used another number than k.
        """
        self.assertAlmostEqual(0.0072, false_positive_rate(42, 3, 3), places=4)
        self.assertAlmostEqual(0.00995, false_positive_rate(100_000, 1000, 1), places=5)
        self.assertAlmostEqual(0.00039, false_positive_rate(100_000, 1000, 2), places=5)

    def test_optimal_k(self) -> None:
        """The optimal k is about 9.70 for the lecture's example and about 69.3 for M = 100 000 and n = 1000; the
        best whole k of the example is 10.

        Would fail if the optimal k divided n by M, or if the best whole k rounded 9.70 down although 10 gives the
        lower rate.
        """
        self.assertAlmostEqual(9.70, optimal_k(42, 3), places=2)
        self.assertAlmostEqual(69.3, optimal_k(100_000, 1000), places=1)
        self.assertEqual(10, best_whole_k(42, 3))

    def test_curves(self) -> None:
        """The curves of p29-30 for M = 100 000 and n = 10 000 run from n = 1000 to 100 000 on 60 points, and each
        point of a curve is the formula's value at its n.

        Would fail if the curves spanned another range than M/100 to M, or computed another value than the formulas
        of a single point.
        """
        xs: tuple[float, ...] = curve_keys(100_000, 10_000)
        # 60 points from 1000 to 100 000, ascending:
        self.assertEqual(60, len(xs))
        self.assertAlmostEqual(1000.0, xs[0])
        self.assertAlmostEqual(100_000.0, xs[-1])
        self.assertEqual(sorted(xs), list(xs))
        # each point of a curve is the formula at its n:
        for k in (1, 2, 3, 4, 6):
            self.assertEqual(
                (
                    false_positive_rate(100_000, 1000, k),
                    false_positive_rate(100_000, 10_000, k),
                ),
                rate_curve(100_000, (1000, 10_000), k),
            )
        self.assertEqual(
            (optimal_k(100_000, 1000), optimal_k(100_000, 10_000)),
            optimal_k_curve(100_000, (1000, 10_000)),
        )

    def test_curve_keys_evenly_spaced_on_a_log_axis(self) -> None:
        """The values of n of a curve grow by the same factor from one to the next: for M = 100 000 and n = 10 000 the
        factor is 100^(1/59), as 60 points span a factor of 100.

        Would fail if the points were spaced evenly on a linear axis, which would crowd them at the right end of the
        logarithmic axis of the charts and leave the left end with few points.
        """
        xs: tuple[float, ...] = curve_keys(100_000, 10_000)
        for left, right in zip(xs, xs[1:]):
            self.assertAlmostEqual(100 ** (1 / 59), right / left)

    def test_curve_keys_include_the_n_chosen(self) -> None:
        """The curves are widened to include the n chosen: for M = 1000 and n = 100 000 they end at 100 000 instead of
        M; for M = 1 000 000 and n = 1 they start at 1 instead of M/100 = 10 000.

        Would fail if the curves always ran from M/100 to M, so that the point of the n chosen stood beside them.
        """
        # an n above M widens the right end:
        self.assertAlmostEqual(100_000, curve_keys(1000, 100_000)[-1])
        # an n below M/100 widens the left end:
        self.assertEqual(1, curve_keys(1_000_000, 1)[0])

    def test_best_whole_k_within_its_bounds(self) -> None:
        """The best whole k is at least 1 and at most 100: M = n = 100 000 gives the optimal k 0.69 and the best whole
        k 1; M = 1 000 000 and n = 1, the smallest n, give the optimal k 693 147 and the best whole k 100.

        Would fail if an optimal k below 1 were rounded down to 0 hash functions, or if one above 100 gave a k the
        view does not offer.
        """
        self.assertEqual(1, best_whole_k(100_000, 100_000))
        self.assertEqual(MAX_HASH_FUNCTIONS, best_whole_k(1_000_000, 1))

    def test_best_whole_k_compares_both_neighbours(self) -> None:
        """The best whole k is the neighbour of the optimal k with the lower rate: for M = 4617 and n = 1000 the
        optimal k is 3.20 and k = 3 gives a lower rate than k = 4, so the best whole k is 3; for M = 2100 and
        n = 1000 the optimal k is 1.46, nearer to 1, but k = 2 gives a lower rate than k = 1, so it is 2.

        Would fail if the best whole k always rounded the optimal k up, or rounded it to the nearest whole number
        instead of comparing the rates of both neighbours.
        """
        # the lower neighbour wins:
        self.assertAlmostEqual(3.20, optimal_k(4617, 1000), places=2)
        self.assertLess(
            false_positive_rate(4617, 1000, 3), false_positive_rate(4617, 1000, 4)
        )
        self.assertEqual(3, best_whole_k(4617, 1000))
        # the upper neighbour wins, although the optimal k lies nearer to the lower one:
        self.assertAlmostEqual(1.46, optimal_k(2100, 1000), places=2)
        self.assertLess(
            false_positive_rate(2100, 1000, 2), false_positive_rate(2100, 1000, 1)
        )
        self.assertEqual(2, best_whole_k(2100, 1000))


class MeasureTest(unittest.TestCase):
    """A measured false-positive rate."""

    def test_measure(self) -> None:
        """A measurement with M = 2000, n = 200, k = 7 looks up 10 000 keys never inserted, finds a rate close to the
        formula's 0.0082, and gives the same numbers again for the same seed.

        Would fail if the keys looked up overlapped the keys inserted, or if the seed did not fix the keys. A rate
        within 0.003 of the formula's does not pin k, as k = 5 to 9 all give such a rate here; that the filter uses
        the k given is checked by :meth:`test_set_bits_of_a_measurement` and
        :meth:`test_measured_rates_follow_the_share_of_ones`.
        """
        measurement: Measurement | None = measure(2000, 200, 7, seed=1)
        assert measurement is not None
        self.assertEqual(MEASURED_LOOKUPS, measurement.lookups)
        # the rate lies close to the formula's, as 10 000 lookups give about 82 false positives:
        self.assertAlmostEqual(
            false_positive_rate(2000, 200, 7), measurement.rate, delta=0.003
        )
        # the same seed gives the same measurement:
        self.assertEqual(measurement, measure(2000, 200, 7, seed=1))

    def test_set_bits_of_a_measurement(self) -> None:
        """The bits a measurement with M = 2000, n = 50, k = 7 and seed 1 counts as 1 are the distinct hash values of
        the 50 keys it inserts, the first of the keys drawn with random.Random(1); they are far fewer than half of the
        bits.

        Would fail if the measurement counted the bits that are 0, or the hash values computed instead of the bits
        they set, which counts a bit set by two keys twice.
        """
        # a measurement of few keys, which set few bits:
        measurement: Measurement | None = measure(2000, 50, 7, seed=1)
        assert measurement is not None
        # the keys inserted: the first n of the n + 10 000 distinct keys drawn with the seed:
        keys: list[int] = random.Random(1).sample(
            range(BloomFilter.UniversalHashIterator.PRIME), 50 + MEASURED_LOOKUPS
        )[:50]
        # their distinct hash values, fewer than half of the 2000 bits and fewer than the 350 hash values computed:
        distinct: set[int] = {
            position
            for key in keys
            for position in BloomFilter.UniversalHashIterator(key, 7, 2000)
        }
        self.assertLess(len(distinct), 1000)
        self.assertLess(len(distinct), 50 * 7)
        self.assertEqual(len(distinct), measurement.set_bits)

    def test_measurement_fits_up_to_its_limit(self) -> None:
        """A measurement fits as long as it computes at most 2 000 000 hash values: k = 100 with n = 10 000 computes
        100 · (10 000 + 10 000) = 2 000 000 and fits, n = 10 001 does not, and :func:`measure` then returns None.

        Would fail if the limit itself were excluded, if the lookups were left out of the count, or if a measurement
        above the limit ran anyway.
        """
        self.assertEqual((10_000, 2_000_000), (MEASURED_LOOKUPS, MAX_MEASURED_HASHES))
        # at the limit, and one key above it:
        self.assertTrue(measurement_fits(10_000, 100))
        self.assertFalse(measurement_fits(10_001, 100))
        self.assertIsNone(measure(100_000, 10_001, 100, seed=1))

    def test_measured_rates_follow_the_share_of_ones(self) -> None:
        """For M = 2000, n = 200, k = 7 and each seed from 0 to 9, the share of bits that are 1 lies within 0.025
        (about four standard deviations) of 1 - e^(-kn/M), and the false positives of the 10 000 lookups lie within
        four binomial standard deviations of 10 000 · q, where q = (share of 1s)^k.

        Would fail if the hash functions sent keys to some bits more often than to others, so that fewer bits were
        set than the formula expects, or if the lookups were not independent of the inserts, e.g. if keys looked up
        had been inserted.
        """
        expected_share: float = 1 - math.exp(-7 * 200 / 2000)
        for seed in range(10):
            with self.subTest(seed=seed):
                measurement: Measurement | None = measure(2000, 200, 7, seed=seed)
                assert measurement is not None
                # the share of 1s after the inserts:
                share: float = measurement.set_bits / 2000
                self.assertAlmostEqual(expected_share, share, delta=0.025)
                # the false positives, a binomial count of 10 000 lookups with the probability q:
                q: float = share**7
                deviation: float = math.sqrt(MEASURED_LOOKUPS * q * (1 - q))
                self.assertAlmostEqual(
                    MEASURED_LOOKUPS * q,
                    measurement.false_positives,
                    delta=4 * deviation,
                )


class ParseKeysTest(unittest.TestCase):
    """The keys typed into the playground."""

    def test_commas_and_spaces(self) -> None:
        """Keys separated by a comma and a space, or by a space only, are read in their order.

        Would fail if a comma were taken as part of a key or a space did not separate two keys.
        """
        self.assertEqual((424342, 983764, 12781), parse_keys("424342, 983764 12781"))

    def test_invalid_keys(self) -> None:
        """A part that is not a whole number from 0, a key of more digits than p - 1 or p itself, and more than 30 keys
        each raise a ValueError whose message names the part, cut to its first 20 characters, and what is wrong with
        it.

        Would fail if a key outside [0, p) were accepted, which the universal hash functions cannot hash, or a digit
        of another script, such as ² or the full-width ３ (U+FF13), which int() reads as 3, or if the message did not
        say which part is wrong.
        """
        for text, message in (
            ("x", "x is not a key: keys are whole numbers from 0."),
            ("²", "² is not a key: keys are whole numbers from 0."),
            ("３", "３ is not a key: keys are whole numbers from 0."),
            ("-5", "-5 is not a key: keys are whole numbers from 0."),
            ("1.5", "1.5 is not a key: keys are whole numbers from 0."),
            ("12345678901", "12345678901 is too long: keys go up to 2147483646."),
            (
                "1234567890123456789012345",
                "12345678901234567890 is too long: keys go up to 2147483646.",
            ),
            ("2147483647", "2147483647 is too large: keys go up to 2147483646."),
            (" ".join(["1"] * (MAX_KEYS + 1)), "At most 30 keys, not 31."),
        ):
            with self.subTest(text=text):
                with self.assertRaises(ValueError) as raised:
                    parse_keys(text)
                self.assertEqual(message, str(raised.exception))

    def test_empty_and_repeated_keys(self) -> None:
        """An empty text gives no keys, a key typed twice is kept twice, and the bounds are accepted: 30 keys and the
        largest key p - 1 = 2147483646.

        Would fail if repeated keys were merged, so that the trace inserted a key once although it was typed twice,
        or if a bound itself were rejected.
        """
        self.assertEqual((), parse_keys(""))
        self.assertEqual((5, 7, 5), parse_keys("5, 7, 5"))
        # 30 keys, and the largest key:
        self.assertEqual(MAX_KEYS, len(parse_keys(" ".join(["1"] * MAX_KEYS))))
        self.assertEqual((2147483646,), parse_keys("2147483646"))
