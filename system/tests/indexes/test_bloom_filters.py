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
"""Tests for the Bloom filter implementation."""

import unittest
from system.indexes.bloom_filters import BloomFilter
from system.indexes.bit_sequences import (
    BitListBitSequence,
    IntegerBitSequence,
)
from system.data_classes import Address
from system.interfaces.bit_sequence import UncompressedBitSequence


class BloomFilterTests(unittest.TestCase):
    def test_bloom_filters(self):
        """
        Checks functionality of BloomFilter.
        """

        class DeterministicHashIterator(BloomFilter.HashIterator):
            """
            Dummy Iterator for testing.
            """

            def __init__(
                self,
                key: int,
                number_of_hash_functions: int,
                number_of_available_bits: int,
            ):
                self.key: int = key
                self.number_of_hash_functions: int = number_of_hash_functions
                self.number_of_available_bits: int = number_of_available_bits
                self.evaluated_hash_function: int = 0

            def __next__(self):
                if self.evaluated_hash_function == self.number_of_hash_functions:
                    raise StopIteration
                result: int = (
                    self.key + self.evaluated_hash_function
                ) % self.number_of_available_bits
                self.evaluated_hash_function += 1
                return result

        # Create data objects to be used.
        all_addresses: list[Address] = [
            Address(0, "ac", "as", 1),
            Address(1, "bc", "bs", 2),
            Address(4, "cc", "cs", 3),
        ]
        bit_sequence_type: type[UncompressedBitSequence]
        for bit_sequence_type in [
            BitListBitSequence,
            IntegerBitSequence,
        ]:
            bloom_filter_1: BloomFilter = BloomFilter(
                data_objects=all_addresses,
                key_attribute_name="id",
                number_of_available_bits=1,
                bit_sequence_type=bit_sequence_type,
                hash_iterator_type=DeterministicHashIterator,
            )
            self.assertEqual(bloom_filter_1.bit_sequence.as_set(), {0})
            self.assertEqual(bloom_filter_1.number_of_hash_functions, 1)

            # All keys must be contained
            adr: Address
            for adr in all_addresses:
                self.assertTrue(bloom_filter_1.contains_key(adr.id))

            # False positive
            self.assertTrue(bloom_filter_1.contains_key(2))

            # Create bigger bloom filter
            bloom_filter_5: BloomFilter = BloomFilter(
                data_objects=all_addresses,
                key_attribute_name="id",
                number_of_available_bits=5,
                bit_sequence_type=bit_sequence_type,
                hash_iterator_type=DeterministicHashIterator,
            )

            # All keys must be contained
            adr: Address
            for adr in all_addresses:
                self.assertTrue(bloom_filter_5.contains_key(adr.id))
            self.assertEqual(bloom_filter_5.bit_sequence.as_set(), {0, 1, 2, 4})
            # false positive: 5 was never inserted, but its bits 0 and 1 are set:
            self.assertTrue(bloom_filter_5.contains_key(5))
            # True negative
            self.assertFalse(bloom_filter_5.contains_key(3))

            # Check whether rng-based bloom filter also works
            bloom_filter_rng: BloomFilter = BloomFilter(
                data_objects=all_addresses,
                key_attribute_name="id",
                number_of_available_bits=10,
                bit_sequence_type=bit_sequence_type,
                hash_iterator_type=BloomFilter.RNGHashIterator,
            )

            # All keys must be contained
            adr: Address
            for adr in all_addresses:
                self.assertTrue(bloom_filter_rng.contains_key(adr.id))

    def test_number_of_hash_functions_given(self) -> None:
        """A number of hash functions passed to the filter is used as given: the lecture's example with M = 42 bits,
        three keys and k = 3 sets the eight bits of the slides, while the filter would choose k = 10 by itself.

        Would fail if the filter ignored the number passed and took its optimal number ln(2) * (M / n), rounded up,
        instead.
        """

        class SlideHashIterator(BloomFilter.HashIterator):
            """The slides' hash values h1, h2, h3 of the three keys inserted, for M = 42 bits."""

            # the slides' positions of each key:
            POSITIONS: dict[int, tuple[int, int, int]] = {
                424342: (12, 7, 32),
                983764: (30, 17, 19),
                12781: (0, 10, 30),
            }

            def __init__(
                self,
                key: int,
                number_of_hash_functions: int,
                number_of_available_bits: int,
            ):
                """See :meth:`BloomFilter.HashIterator.__init__`."""
                self.values: tuple[int, int, int] = self.POSITIONS[key]
                self.number_of_hash_functions: int = number_of_hash_functions
                self.evaluated_hash_functions: int = 0

            def __next__(self) -> int:
                """See :meth:`BloomFilter.HashIterator.__next__`. A k above 3 runs out of the slides' values."""
                if self.evaluated_hash_functions == self.number_of_hash_functions:
                    raise StopIteration
                self.evaluated_hash_functions += 1
                return self.values[self.evaluated_hash_functions - 1]

        lecture_keys: list[Address] = [
            Address(424342, "ac", "as", 1),
            Address(983764, "bc", "bs", 2),
            Address(12781, "cc", "cs", 3),
        ]
        # the filter with k = 3 keeps it and sets the slides' bits; 30 is hit twice (h1 of 983764, h3 of 12781):
        bloom_filter: BloomFilter = BloomFilter(
            data_objects=lecture_keys,
            number_of_available_bits=42,
            key_attribute_name="id",
            bit_sequence_type=BitListBitSequence,
            hash_iterator_type=SlideHashIterator,
            number_of_hash_functions=3,
        )
        self.assertEqual(3, bloom_filter.number_of_hash_functions)
        self.assertEqual(
            {0, 7, 10, 12, 17, 19, 30, 32}, bloom_filter.bit_sequence.as_set()
        )
        # without a number, the filter takes ln(2) * 42 / 3 = 9.70, rounded up:
        default_filter: BloomFilter = BloomFilter(
            data_objects=lecture_keys,
            number_of_available_bits=42,
            key_attribute_name="id",
            bit_sequence_type=BitListBitSequence,
            hash_iterator_type=BloomFilter.RNGHashIterator,
        )
        self.assertEqual(10, default_filter.number_of_hash_functions)

    def test_universal_hash_iterator(self) -> None:
        """The universal hash functions give one position in [0, M) per function, the same ones for every
        iterator of a key, and a filter built with them contains every key inserted.

        Would fail if the iterator gave another number of positions than k, a position outside the M bits, or other
        coefficients than those drawn from random.Random(i).random(), which changes the pinned positions.
        """
        # the positions of the lecture's first key for k = 3 and M = 42:
        self.assertEqual(
            [37, 32, 0], list(BloomFilter.UniversalHashIterator(424342, 3, 42))
        )
        # eight functions give eight positions, all inside the 42 bits, and a second iterator gives the same:
        positions: list[int] = list(BloomFilter.UniversalHashIterator(983764, 8, 42))
        self.assertEqual(8, len(positions))
        self.assertTrue(all(0 <= position < 42 for position in positions))
        self.assertEqual(
            positions, list(BloomFilter.UniversalHashIterator(983764, 8, 42))
        )
        # a filter with the universal hash functions finds every key inserted:
        lecture_keys: list[Address] = [
            Address(424342, "ac", "as", 1),
            Address(983764, "bc", "bs", 2),
            Address(12781, "cc", "cs", 3),
        ]
        bloom_filter: BloomFilter = BloomFilter(
            data_objects=lecture_keys,
            number_of_available_bits=42,
            key_attribute_name="id",
            bit_sequence_type=IntegerBitSequence,
            hash_iterator_type=BloomFilter.UniversalHashIterator,
            number_of_hash_functions=3,
        )
        for address in lecture_keys:
            self.assertTrue(bloom_filter.contains_key(address.id))

    def test_number_of_hash_functions_below_one(self) -> None:
        """A filter asked for 0 or -1 hash functions raises a ValueError that names the number.

        Would fail if the filter accepted such a k: with 0 it would set no bit and answer "maybe" for every key, and
        with -1 the hash iterators would never stop.
        """
        for hash_functions in (0, -1):
            with self.subTest(hash_functions=hash_functions):
                with self.assertRaisesRegex(
                    ValueError, rf"at least one hash function, not {hash_functions}\."
                ):
                    BloomFilter(
                        data_objects=[Address(424342, "ac", "as", 1)],
                        number_of_available_bits=42,
                        key_attribute_name="id",
                        bit_sequence_type=BitListBitSequence,
                        hash_iterator_type=BloomFilter.UniversalHashIterator,
                        number_of_hash_functions=hash_functions,
                    )

    def test_no_keys_with_a_given_number_of_hash_functions(self) -> None:
        """A filter on no keys with k given has its M bits, all 0, and answers "definitely not" for a key.

        Would fail if the filter computed its optimal number ln(2) * (M / n) although k is given, which divides by
        n = 0.
        """
        bit_sequence_type: type[UncompressedBitSequence]
        for bit_sequence_type in [BitListBitSequence, IntegerBitSequence]:
            with self.subTest(bit_sequence_type=bit_sequence_type.__name__):
                bloom_filter: BloomFilter = BloomFilter(
                    data_objects=[],
                    number_of_available_bits=42,
                    key_attribute_name="id",
                    bit_sequence_type=bit_sequence_type,
                    hash_iterator_type=BloomFilter.UniversalHashIterator,
                    number_of_hash_functions=3,
                )
                # 42 bits, none of them 1, so the lecture's first key is not found:
                self.assertEqual(42, bloom_filter.bit_sequence.get_number_of_bits())
                self.assertEqual(set(), bloom_filter.bit_sequence.as_set())
                self.assertFalse(bloom_filter.contains_key(424342))

    def test_universal_hash_iterator_key_range(self) -> None:
        """The universal hash functions take the keys from 0 to p - 1 = 2 147 483 646: the keys -1 and p raise a
        ValueError, and p - 1 gets k positions in [0, M).

        Would fail if a key outside [0, p) were hashed, although keys that differ by p get the same positions from
        every function, or if the largest key p - 1 were rejected.
        """
        prime: int = BloomFilter.UniversalHashIterator.PRIME
        # one below the range and the first key above it:
        for key in (-1, prime):
            with self.subTest(key=key):
                with self.assertRaisesRegex(
                    ValueError, rf"The key {key} lies outside \[0, {prime}\)"
                ):
                    BloomFilter.UniversalHashIterator(key, 3, 42)
        # the largest key gets its three positions:
        positions: list[int] = list(BloomFilter.UniversalHashIterator(prime - 1, 3, 42))
        self.assertEqual(3, len(positions))
        self.assertTrue(all(0 <= position < 42 for position in positions))

    def test_universal_hash_iterator_many_functions(self) -> None:
        """k = 70 universal hash functions, about the optimal k of the slides' M = 100 000 and n = 1000, give 70
        positions, all in [0, M).

        Would fail if the coefficients were drawn for a fixed number of functions only, e.g. the 8 of the playground's
        step view, or if a later function gave a position outside the bits.
        """
        positions: list[int] = list(
            BloomFilter.UniversalHashIterator(424342, 70, 100_000)
        )
        self.assertEqual(70, len(positions))
        self.assertTrue(all(0 <= position < 100_000 for position in positions))

    def test_universal_hash_coefficients(self) -> None:
        """The first three hash functions have the coefficients (a_i, b_i) the playground shows in its computations:
        (1813382117, 1627694685), (288545017, 1819850091) and (2053067964, 2035444028).

        Would fail if a coefficient were drawn otherwise than a_i = 1 + int(r * (p - 1)) and b_i = int(r * p) from
        random.Random(i).random(), which changes every hash value students recompute by hand.
        """
        self.assertEqual(
            [
                (1813382117, 1627694685),
                (288545017, 1819850091),
                (2053067964, 2035444028),
            ],
            [BloomFilter.UniversalHashIterator.coefficients(i) for i in range(3)],
        )

    def test_keys_a_multiple_of_m_apart(self) -> None:
        """The keys x and x + M get different positions from k = 3 universal hash functions, for M = 42 and every x
        from 0 to 99.

        Would fail if the functions left out "mod p" and computed (a_i * x + b_i) mod M, which gives x and x + M the
        same position under every function.
        """
        for key in range(100):
            with self.subTest(key=key):
                self.assertNotEqual(
                    list(BloomFilter.UniversalHashIterator(key, 3, 42)),
                    list(BloomFilter.UniversalHashIterator(key + 42, 3, 42)),
                )


if __name__ == "__main__":
    unittest.main(
        argv=["ignored", "-v"],
        defaultTest="BloomFilterTests",
        verbosity=2,
        exit=False,
    )
