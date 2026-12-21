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

"""Bloom filter implementation for approximate set-membership tests."""

from system.interfaces.bit_sequence import UncompressedBitSequence
from collections.abc import Collection
from typing import Any, Self, Type
import math
from abc import ABC, abstractmethod
import random


class BloomFilter:
    """
    Implements a bloom filters for efficient filtering.
    """

    class HashIterator(ABC):
        """
        Abstract iterator to iterate through all hash values for a given key.
        """

        @abstractmethod
        def __init__(
            self, key: int, number_of_hash_functions: int, number_of_available_bits: int
        ):
            """
            Initializes the iterator.
            :param key: The key to be used.
            :param number_of_hash_functions: The number of hash functions to be evaluated.
            :param number_of_available_bits: The number of bits in the bloom filter.
            """

        def __iter__(self) -> Self:
            return self

        @abstractmethod
        def __next__(self) -> int:
            """Returns the next hash value of the key.

            @return: A bit position in ``[0, number_of_available_bits)``.
            @raise StopIteration: Once one value has been returned per hash function.
            """

    class RNGHashIterator(HashIterator):
        """
        Iterator making use of RNGs to create pseudo hash values. NEVER USE THIS IN A PRODUCTION SYSTEM!!
        """

        def __init__(
            self, key: int, number_of_hash_functions: int, number_of_available_bits: int
        ):
            """
            Initializes the iterator.
            :param key: The key to be used.
            :param number_of_hash_functions: The number of hash functions to be evaluated.
            :param number_of_available_bits: The number of bits in the bloom filter.
            """
            self.rng: random.Random = random.Random(key)
            self.number_of_hash_functions: int = number_of_hash_functions
            self.number_of_available_bits: int = number_of_available_bits
            self.evaluated_hash_functions: int = 0

        def __next__(self):
            """See :meth:`BloomFilter.HashIterator.__next__`. Consecutive values come from the RNG seeded with
            the key, so the same key always yields the same sequence of positions.
            """
            # If all hash functions have been evaluated, stop the iteration
            if self.evaluated_hash_functions == self.number_of_hash_functions:
                raise StopIteration
            # Use RNG to evaluate next "hash" value
            self.evaluated_hash_functions += 1
            return self.rng.randint(0, self.number_of_available_bits - 1)

    class UniversalHashIterator(HashIterator):
        """
        Iterator over hash functions of the universal family of Carter and Wegman: the i-th function (from 0) maps a
        key x to h_i(x) = ((a_i * x + b_i) mod p) mod M, where p = 2^31 - 1 is a prime, M is the number of bits of
        the bloom filter, and a_i in [1, p) and b_i in [0, p) are the function's coefficients. The family is
        universal if the coefficients are drawn at random; here they are drawn once, from a generator seeded with i,
        so every run, and everyone who recomputes a position, gets the same functions.
        """

        # the prime p of the hash functions:
        PRIME: int = 2**31 - 1
        # the coefficients (a_i, b_i) of the functions drawn so far, at index i; drawn on demand, see coefficients():
        drawn_coefficients: list[tuple[int, int]] = []

        def __init__(
            self, key: int, number_of_hash_functions: int, number_of_available_bits: int
        ) -> None:
            """See :meth:`BloomFilter.HashIterator.__init__`. The key must lie in [0, p), as keys that differ by a
            multiple of p would get the same positions from every function.
            :raise ValueError: If the key lies outside [0, p).
            """
            if not 0 <= key < self.PRIME:
                raise ValueError(
                    f"The key {key} lies outside [0, {self.PRIME}), the keys of the universal hash functions."
                )
            self.key: int = key
            self.number_of_hash_functions: int = number_of_hash_functions
            self.number_of_available_bits: int = number_of_available_bits
            self.evaluated_hash_functions: int = 0

        @classmethod
        def coefficients(cls, index: int) -> tuple[int, int]:
            """
            Returns the coefficients of a hash function, drawing those of the functions up to it if not done yet.
            Function i draws a_i and then b_i from random.Random(i).random(), the one method of the random module
            whose numbers Python keeps the same across its versions.
            :param index: The index i of the function, from 0.
            :return: The pair (a_i, b_i).
            """
            while len(cls.drawn_coefficients) <= index:
                generator: random.Random = random.Random(len(cls.drawn_coefficients))
                a: int = 1 + int(generator.random() * (cls.PRIME - 1))
                b: int = int(generator.random() * cls.PRIME)
                cls.drawn_coefficients.append((a, b))
            return cls.drawn_coefficients[index]

        def __next__(self) -> int:
            """See :meth:`BloomFilter.HashIterator.__next__`. The i-th value is h_i(key) = ((a_i * key + b_i) mod p)
            mod M.
            """
            # If all hash functions have been evaluated, stop the iteration
            if self.evaluated_hash_functions == self.number_of_hash_functions:
                raise StopIteration
            a, b = self.coefficients(self.evaluated_hash_functions)
            self.evaluated_hash_functions += 1
            return ((a * self.key + b) % self.PRIME) % self.number_of_available_bits

    def __init__(
        self,
        data_objects: list[Any],
        number_of_available_bits: int,
        key_attribute_name: str,
        bit_sequence_type: Type[UncompressedBitSequence],
        hash_iterator_type: Type[HashIterator] = RNGHashIterator,
        number_of_hash_functions: int | None = None,
    ) -> None:
        """
        Builds a bloom filter for efficient filtering.
        :param data_objects: The objects to build the filter on.
        :param number_of_available_bits: The number of bits in the bloom filter.
        :param key_attribute_name: The name of the key attribute.
        :param bit_sequence_type: The type of bit-sequence to use.
        :param hash_iterator_type: The type of hash iterator to use.
        :param number_of_hash_functions: The number of hash functions k, at least 1; None takes the optimal number
            ln(2) * (m / n), rounded up, for m bits and n data objects.
        :raise ValueError: If the number of hash functions is given and smaller than 1.
        """
        self.number_of_available_bits: int = number_of_available_bits
        if number_of_hash_functions is None:
            # Optimal number of hash function = ln(2) * (m / n)
            number_of_hash_functions = int(
                math.ceil(math.log(2) * (number_of_available_bits / len(data_objects)))
            )
        elif number_of_hash_functions < 1:
            raise ValueError(
                f"A bloom filter needs at least one hash function, not {number_of_hash_functions}."
            )
        self.number_of_hash_functions: int = number_of_hash_functions
        self.bit_sequence: UncompressedBitSequence = (
            bit_sequence_type.create_all_false_bit_sequence(
                self.number_of_available_bits
            )
        )
        self.hash_iterator: Type[BloomFilter.HashIterator] = hash_iterator_type
        for obj in data_objects:
            key: int = getattr(obj, key_attribute_name)
            self._set_bits_for_key(key)

    @classmethod
    def from_keys(
        cls,
        keys: Collection[int],
        number_of_available_bits: int,
        bit_sequence_type: Type[UncompressedBitSequence],
        hash_iterator_type: Type[HashIterator] = RNGHashIterator,
        number_of_hash_functions: int | None = None,
    ) -> Self:
        """
        Builds a bloom filter from the keys themselves instead of from objects with a key attribute.
        :param keys: The keys to insert.
        :param number_of_available_bits: The number of bits in the bloom filter.
        :param bit_sequence_type: The type of bit-sequence to use.
        :param hash_iterator_type: The type of hash iterator to use.
        :param number_of_hash_functions: The number of hash functions k, at least 1; None takes the optimal number
            ln(2) * (m / n), rounded up, for m bits and n keys (one key if there is none).
        :return: The bloom filter holding the keys.
        :raise ValueError: If the number of hash functions, given or computed, is smaller than 1; it is computed as 0
            for a filter of 0 bits.
        """
        if number_of_hash_functions is None:
            number_of_hash_functions = int(
                math.ceil(math.log(2) * (number_of_available_bits / max(1, len(keys))))
            )
        # an empty filter of the given size, as the constructor builds it for no objects:
        bloom_filter: Self = cls(
            [],
            number_of_available_bits,
            "",
            bit_sequence_type,
            hash_iterator_type,
            number_of_hash_functions,
        )
        for key in keys:
            bloom_filter._set_bits_for_key(key)
        return bloom_filter

    def _set_bits_for_key(self, key: int) -> None:
        """
        Set all bits for the given key.
        :param key: The key to be inserted into the bloom filter.
        """
        # Go through each hash value and add it to the bit_sequence
        for hash_value in self.hash_iterator(
            key, self.number_of_hash_functions, self.number_of_available_bits
        ):
            assert hash_value < self.number_of_available_bits
            self.bit_sequence.set_bit(hash_value)

    def contains_key(self, key: int) -> bool:
        """
        Checks if the given key is present in the bloom filter. Can be a false positive!
        :param key: The key to be checked.
        :return: True if the key is present in the bloom filter (might be a false positive), False otherwise.
        """
        # Check for each hash value if it is contained in the bit_sequence.
        for hash_value in self.hash_iterator(
            key, self.number_of_hash_functions, self.number_of_available_bits
        ):
            if hash_value not in self.bit_sequence:
                return False
        return True
