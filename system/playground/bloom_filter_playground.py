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

"""Model of the Bloom filter playground: inserts and lookups key by key, false positives and the optimal k.

The playground shows the false-positive rate and the optimal number k of hash functions, too.

The lecture's example (slides "04 Indexing (Part 2)", p21–28) has M = 42 bits, k = 3 hash functions, inserts 424342,
983764 and 12781 and looks up 983764, 2956 and 7431; its hash values are made up, so :class:`SlideHashIterator`
holds them in a table. Own keys use the universal hash functions of :class:`BloomFilter.UniversalHashIterator`.
:func:`trace` returns a start :class:`BloomFrame` and one per key inserted or looked up; :func:`false_positive_rate`,
:func:`optimal_k` and :func:`measure` give the numbers of p29–30.
"""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Type

from system.indexes.bit_sequences import BitListBitSequence
from system.indexes.bloom_filters import BloomFilter
from system.interfaces.bit_sequence import UncompressedBitSequence

# the lecture's example: M, k, the keys inserted and the keys looked up:
LECTURE_BITS: int = 42
LECTURE_HASH_FUNCTIONS: int = 3
LECTURE_INSERTS: tuple[int, ...] = (424342, 983764, 12781)
LECTURE_LOOKUPS: tuple[int, ...] = (983764, 2956, 7431)
# the slides' hash values h1, h2, h3 of the lecture's keys (p22–28):
SLIDE_HASH_VALUES: dict[int, tuple[int, int, int]] = {
    424342: (12, 7, 32),
    983764: (30, 17, 19),
    12781: (0, 10, 30),
    2956: (7, 16, 41),
    7431: (10, 12, 19),
}
# the bounds of the false-positive view: the number of hash functions k, and the hash values a measurement may compute:
MAX_HASH_FUNCTIONS: int = 100
MAX_MEASURED_HASHES: int = 2_000_000
# the number of keys a measurement looks up, none of them inserted:
MEASURED_LOOKUPS: int = 10_000


class SlideHashIterator(BloomFilter.HashIterator):
    """The slides' hash values of the lecture's five keys, for M = 42 bits and k = 3 hash functions."""

    def __init__(
        self, key: int, number_of_hash_functions: int, number_of_available_bits: int
    ) -> None:
        """See :meth:`BloomFilter.HashIterator.__init__`.

        @raise ValueError: for a key the slides do not hash, or for other M or k than the slides'
        """
        if key not in SLIDE_HASH_VALUES:
            raise ValueError(f"The slides give no hash values for the key {key}.")
        if (number_of_hash_functions, number_of_available_bits) != (
            LECTURE_HASH_FUNCTIONS,
            LECTURE_BITS,
        ):
            raise ValueError(
                f"The slides' hash values are for k = {LECTURE_HASH_FUNCTIONS} and M = {LECTURE_BITS}."
            )
        self.values: tuple[int, ...] = SLIDE_HASH_VALUES[key]
        self.evaluated_hash_functions: int = 0

    def __next__(self) -> int:
        """See :meth:`BloomFilter.HashIterator.__next__`. The values come from the slides."""
        if self.evaluated_hash_functions == len(self.values):
            raise StopIteration
        self.evaluated_hash_functions += 1
        return self.values[self.evaluated_hash_functions - 1]


@dataclass(frozen=True)
class KeyRow:
    """A data object holding one key, the form in which :class:`BloomFilter` takes its keys."""

    key: int


@dataclass(frozen=True)
class Setter:
    """A key that set a bit (or found it set already), and the hash function that led it there (1 for h1)."""

    key: int
    function: int


@dataclass(frozen=True)
class BloomFrame:  # pylint: disable=too-many-instance-attributes
    """One step of the trace: the insert or the lookup of one key, with the hash values it computes.

    @param caption: what the step does
    @param setters: for every bit, the keys and hash functions that set it so far
    @param key: the key inserted or looked up, or None at the start
    @param inserting: True for an insert (and at the start), False for a lookup
    @param positions: the hash values computed, h1(key) first; a lookup that meets a 0 computes no further ones
    @param ones: for each hash value, whether its bit was 1 before the step
    @param verdict: the answer of a lookup: "definitely not", "true positive" or "false positive"; else None
    @param hashes: the number of hash values computed so far
    @param bits_read: the number of bits read by lookups so far
    """

    caption: str
    setters: tuple[tuple[Setter, ...], ...]
    key: int | None
    inserting: bool
    positions: tuple[int, ...]
    ones: tuple[bool, ...]
    verdict: str | None
    hashes: int
    bits_read: int


# the verdicts of a lookup:
DEFINITELY_NOT: str = "definitely not"
TRUE_POSITIVE: str = "true positive"
FALSE_POSITIVE: str = "false positive"


def positions(
    key: int,
    hash_functions: int,
    bits: int,
    hash_iterator_type: Type[BloomFilter.HashIterator],
) -> tuple[int, ...]:
    """Returns the bits a key hashes to, one per hash function.

    @param key: the key
    @param hash_functions: k
    @param bits: M
    @param hash_iterator_type: the hash functions
    @return: h1(key), ..., hk(key)
    """
    return tuple(hash_iterator_type(key, hash_functions, bits))


def counted(number: int, noun: str) -> str:
    """Returns a number with its noun, in the plural unless the number is 1: ``1 bit``, ``42 bits``.

    @param number: the number
    @param noun: the noun in the singular
    @return: the number and the noun
    """
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def enumeration(items: Sequence[str]) -> str:
    """Returns items as a list in a sentence: ``a``, ``a and b``, ``a, b and c``.

    @param items: the items, at least one
    @return: the list
    """
    if len(items) == 1:
        return items[0]
    return ", ".join(items[:-1]) + " and " + items[-1]


def trace(
    bits: int,
    hash_functions: int,
    inserts: Sequence[int],
    lookups: Sequence[int],
    hash_iterator_type: Type[BloomFilter.HashIterator],
) -> tuple[BloomFrame, ...]:
    """Inserts keys into an empty Bloom filter and looks keys up, one key per step.

    @param bits: M, the number of bits
    @param hash_functions: k
    @param inserts: the keys inserted, in this order
    @param lookups: the keys looked up afterwards, in this order
    @param hash_iterator_type: the hash functions
    @return: the start frame, one frame per insert and one per lookup; a lookup stops at the first bit that is 0
    """
    setters: list[list[Setter]] = [[] for _ in range(bits)]
    hashes: int = 0
    bits_read: int = 0
    frames: list[BloomFrame] = [
        BloomFrame(
            caption=f"An empty Bloom filter: {counted(bits, 'bit')}, all 0, and "
            f"{counted(hash_functions, 'hash function')}.",
            setters=tuple(() for _ in range(bits)),
            key=None,
            inserting=True,
            positions=(),
            ones=(),
            verdict=None,
            hashes=0,
            bits_read=0,
        )
    ]
    # an insert computes all k hash values and sets their bits:
    for key in inserts:
        found: tuple[int, ...] = positions(
            key, hash_functions, bits, hash_iterator_type
        )
        ones: tuple[bool, ...] = tuple(bool(setters[position]) for position in found)
        for function, position in enumerate(found, start=1):
            setters[position].append(Setter(key, function))
        hashes += len(found)
        # the bits that were 1 before, each named once:
        already: list[str] = list(
            dict.fromkeys(str(p) for p, one in zip(found, ones) if one)
        )
        caption: str = (
            f"insert({key}): the hash value {found[0]}; its bit is set to 1."
            if len(found) == 1
            else f"insert({key}): the hash values {enumeration([str(p) for p in found])}; their bits are set to 1."
        )
        if already:
            caption += (
                f" Bit {already[0]} was 1 already."
                if len(already) == 1
                else f" Bits {enumeration(already)} were 1 already."
            )
        frames.append(
            BloomFrame(
                caption=caption,
                setters=tuple(tuple(bit) for bit in setters),
                key=key,
                inserting=True,
                positions=found,
                ones=ones,
                verdict=None,
                hashes=hashes,
                bits_read=bits_read,
            )
        )
    # a lookup computes the hash values one after the other and stops at the first bit that is 0:
    inserted: set[int] = set(inserts)
    for key in lookups:
        computed: list[int] = []
        read: list[bool] = []
        for position in positions(key, hash_functions, bits, hash_iterator_type):
            computed.append(position)
            read.append(bool(setters[position]))
            if not read[-1]:
                break
        hashes += len(computed)
        bits_read += len(computed)
        verdict: str
        if not read[-1]:
            verdict = DEFINITELY_NOT
            caption = (
                f"lookup({key}): bit {computed[-1]} (h{len(computed)}) is 0, so {key} is definitely not in the set"
                + (
                    "; the remaining hash values are not computed."
                    if len(computed) < hash_functions
                    else "."
                )
            )
        else:
            # all bits are 1: one bit with one hash function, several with several:
            found_ones: str = (
                f"bit {computed[0]} is 1"
                if len(computed) == 1
                else f"bits {enumeration([str(p) for p in computed])} are all 1"
            )
            if key in inserted:
                verdict = TRUE_POSITIVE
                caption = f"lookup({key}): {found_ones}, so {key} may be in the set, and it is (true positive)."
            else:
                verdict = FALSE_POSITIVE
                caption = (
                    f"lookup({key}): {found_ones}, so {key} may be in the set, but it was never inserted "
                    "(false positive)."
                )
        frames.append(
            BloomFrame(
                caption=caption,
                setters=tuple(tuple(bit) for bit in setters),
                key=key,
                inserting=False,
                positions=tuple(computed),
                ones=tuple(read),
                verdict=verdict,
                hashes=hashes,
                bits_read=bits_read,
            )
        )
    return tuple(frames)


def build_filter(
    bits: int,
    hash_functions: int,
    inserts: Sequence[int],
    hash_iterator_type: Type[BloomFilter.HashIterator],
) -> BloomFilter:
    """Builds the repository's Bloom filter on the keys.

    @param bits: M
    @param hash_functions: k
    @param inserts: the keys
    @param hash_iterator_type: the hash functions
    @return: the filter
    """
    return BloomFilter(
        data_objects=[KeyRow(key) for key in inserts],
        number_of_available_bits=bits,
        key_attribute_name="key",
        bit_sequence_type=BitListBitSequence,
        hash_iterator_type=hash_iterator_type,
        number_of_hash_functions=hash_functions,
    )


def false_positive_rate(bits: int, keys: int, hash_functions: int) -> float:
    """Returns the probability of a false positive after n inserts: (1 - e^(-kn/M))^k.

    @param bits: M
    @param keys: n
    @param hash_functions: k
    @return: the probability
    """
    # 1 - e^(-x) computed as -expm1(-x), which stays exact for small x:
    return (-math.expm1(-hash_functions * keys / bits)) ** hash_functions


def false_positive_exponent(bits: int, keys: int, hash_functions: int) -> float:
    """Returns the decimal logarithm of the probability of a false positive, k * log10(1 - e^(-kn/M)): it stays
    finite where the probability itself is too small for a floating-point number, below about 10^-308.

    @param bits: M
    @param keys: n
    @param hash_functions: k
    @return: log10 of the probability
    """
    return hash_functions * math.log10(-math.expm1(-hash_functions * keys / bits))


def optimal_k(bits: int, keys: int) -> float:
    """Returns the number of hash functions with the lowest false-positive rate: (M/n) * ln 2.

    @param bits: M
    @param keys: n, at least 1
    @return: the optimal k, a real number
    """
    return bits / keys * math.log(2)


def best_whole_k(bits: int, keys: int) -> int:
    """Returns the whole number of hash functions with the lowest false-positive rate: the optimal k rounded down or
    up, whichever gives the lower rate, at least 1 and at most :data:`MAX_HASH_FUNCTIONS`.

    @param bits: M
    @param keys: n, at least 1
    @return: k
    """
    best: float = optimal_k(bits, keys)
    candidates: set[int] = {
        min(MAX_HASH_FUNCTIONS, max(1, math.floor(best))),
        min(MAX_HASH_FUNCTIONS, max(1, math.ceil(best))),
    }
    # sorted, so that of two candidates with the same rate the smaller k wins:
    return min(sorted(candidates), key=lambda k: false_positive_rate(bits, keys, k))


@dataclass(frozen=True)
class Measurement:
    """A measured false-positive rate.

    @param false_positives: the number of lookups of keys never inserted that answered "maybe"
    @param lookups: the number of lookups
    @param set_bits: the number of bits that are 1 after the inserts
    """

    false_positives: int
    lookups: int
    set_bits: int

    @property
    def rate(self) -> float:
        """The share of the lookups that were false positives."""
        return self.false_positives / self.lookups


def measurement_fits(keys: int, hash_functions: int) -> bool:
    """Returns whether a measurement runs quickly enough here: it computes k hash values for each of the n keys
    inserted and at most k for each of the :data:`MEASURED_LOOKUPS` keys looked up.

    @param keys: n
    @param hash_functions: k
    @return: True if that is at most :data:`MAX_MEASURED_HASHES` hash values
    """
    return hash_functions * (keys + MEASURED_LOOKUPS) <= MAX_MEASURED_HASHES


def measure(bits: int, keys: int, hash_functions: int, seed: int) -> Measurement | None:
    """Measures the false-positive rate: inserts n random keys into the repository's Bloom filter with universal hash
    functions and looks up :data:`MEASURED_LOOKUPS` other random keys.

    @param bits: M
    @param keys: n
    @param hash_functions: k
    @param seed: the seed of the random keys
    @return: the measurement, or None if it would compute more than :data:`MAX_MEASURED_HASHES` hash values
    """
    if not measurement_fits(keys, hash_functions):
        return None
    # n + lookups distinct keys, so that no key looked up was inserted:
    drawn: list[int] = random.Random(seed).sample(
        range(BloomFilter.UniversalHashIterator.PRIME), keys + MEASURED_LOOKUPS
    )
    bloom_filter: BloomFilter = build_filter(
        bits, hash_functions, drawn[:keys], BloomFilter.UniversalHashIterator
    )
    # the filter's bits as a list, counted in one pass:
    bit_sequence: UncompressedBitSequence = bloom_filter.bit_sequence
    assert isinstance(bit_sequence, BitListBitSequence)
    bit_list: list[bool] = bit_sequence.bit_list
    false_positives: int = sum(bloom_filter.contains_key(key) for key in drawn[keys:])
    return Measurement(
        false_positives=false_positives,
        lookups=MEASURED_LOOKUPS,
        set_bits=bit_list.count(True),
    )


# the numbers of hash functions of the curves on p29, and the points of a curve:
SLIDE_CURVES: tuple[int, ...] = (1, 2, 3, 4, 6)
CURVE_POINTS: int = 60


def curve_keys(bits: int, keys: int) -> tuple[float, ...]:
    """Returns the numbers of keys n at which the curves are drawn: from M/100 to M, as on p29 (1000 to 100 000 for
    M = 100 000), widened to include the n chosen, evenly spaced on a logarithmic axis.

    @param bits: M
    @param keys: the n chosen, at least 1
    @return: the values of n, ascending
    """
    low: float = max(1.0, min(bits / 100, keys))
    high: float = max(float(bits), float(keys), low * 10)
    step: float = (math.log(high) - math.log(low)) / (CURVE_POINTS - 1)
    return tuple(math.exp(math.log(low) + i * step) for i in range(CURVE_POINTS))


def rate_curve(
    bits: int, keys: Sequence[float], hash_functions: int
) -> tuple[float, ...]:
    """Returns the false-positive rate at each n for one k: a curve of p29.

    @param bits: M
    @param keys: the values of n
    @param hash_functions: k
    @return: the rates
    """
    return tuple(
        (-math.expm1(-hash_functions * n / bits)) ** hash_functions for n in keys
    )


def optimal_k_curve(bits: int, keys: Sequence[float]) -> tuple[float, ...]:
    """Returns the optimal k at each n: the curve of p30.

    @param bits: M
    @param keys: the values of n
    @return: (M/n) * ln 2 for each n
    """
    return tuple(bits / n * math.log(2) for n in keys)


# the bounds of the step view: the bits M, the hash functions k (one colour each) and the keys of each input:
MAX_STEP_BITS: int = 200
MAX_STEP_HASH_FUNCTIONS: int = 8
MAX_KEYS: int = 30


def parse_keys(text: str) -> tuple[int, ...]:
    """Reads keys separated by commas or spaces.

    @param text: the text, e.g. ``424342, 983764, 12781``
    @return: the keys, in their order, repeated keys included
    @raise ValueError: for a part that is not a whole number, a key outside [0, p) or more than :data:`MAX_KEYS` keys
    """
    parts: list[str] = text.replace(",", " ").split()
    # the longest key, p - 1, has this many digits:
    longest: int = len(str(BloomFilter.UniversalHashIterator.PRIME - 1))
    if len(parts) > MAX_KEYS:
        raise ValueError(f"At most {MAX_KEYS} keys, not {len(parts)}.")
    keys: list[int] = []
    for part in parts:
        # digits 0 to 9 only (str.isdigit alone would also take digits of other scripts, such as ²):
        if not (part.isascii() and part.isdigit()):
            raise ValueError(
                f"{part[:20]} is not a key: keys are whole numbers from 0."
            )
        if len(part) > longest:
            raise ValueError(
                f"{part[:20]} is too long: keys go up to {BloomFilter.UniversalHashIterator.PRIME - 1}."
            )
        key: int = int(part)
        if key >= BloomFilter.UniversalHashIterator.PRIME:
            raise ValueError(
                f"{part[:20]} is too large: keys go up to {BloomFilter.UniversalHashIterator.PRIME - 1}."
            )
        keys.append(key)
    return tuple(keys)
