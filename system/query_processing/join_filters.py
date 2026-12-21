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

"""Bloom filters that a hash join builds over the keys of its hash table and a filter checks on another input."""

import datetime
import hashlib
import math
import numbers
from collections.abc import Collection
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import numpy

from system.indexes.bit_sequences import BitListBitSequence
from system.indexes.bloom_filters import BloomFilter
from system.query_processing import arithmetic
from system.query_processing.expressions import Predicate
from system.query_processing.operators import (
    JOIN_FILTERS_IMPORT,
    JoinKey,
    join_key,
    join_key_code,
    join_key_columns,
)

# the keys of the universal hash functions lie in [0, p) for this prime p:
_PRIME: int = BloomFilter.UniversalHashIterator.PRIME

# the fixed keys of the values that have no key of their own: None (NULL), NaN and every type not listed in bloom_key;
# large, so that they do not share the key of a small integer, which is the integer itself:
_NONE_KEY: int = 1_570_793_611
_NAN_KEY: int = 1_570_793_612
_OTHER_KEY: int = 1_570_793_613

# the factor with which bloom_key combines the keys of the parts of a tuple, a prime below p:
_TUPLE_FACTOR: int = 1_000_003


def bloom_key(key: Any) -> int:
    """Map a join key to an integer key of the universal hash functions of :class:`BloomFilter`, in ``[0, 2^31 - 1)``.

    Two keys that the hash table of a join treats as one, as they are equal, get the same integer, so the Bloom filter
    never rejects a key of the hash table. The integer is the same in every run and every process:

    - a number (``int``, ``bool``, ``Decimal``, ``float``, any other :class:`numbers.Number`) by Python's ``hash``,
      which is equal for equal numbers (``1``, ``True``, ``Decimal('1.00')`` and ``1.0``) and not randomised, modulo
      the prime;
    - a numpy time span (``numpy.timedelta64``), which equals the int of its count, e.g. ``timedelta64(1, "D") == 1``,
      by its ``hash`` too, which is that count;
    - a NaN (every NaN is :data:`~system.query_processing.arithmetic.NAN` in a join key) and ``None`` by fixed numbers;
    - a ``str`` by ``blake2b`` of its UTF-8 bytes and a ``datetime.date`` by its ordinal, as Python randomises their
      ``hash`` per process;
    - a tuple, the key of several columns, by combining the integers of its parts in their order;
    - every other value (e.g. a ``datetime.datetime`` or ``bytes``) by one fixed number. It is equal to no value of
      the kinds above, so this is correct; only every such key passes the filter if one does.

    :param key: The join key, as :func:`~system.query_processing.operators.join_key` returns it.
    :return: The integer key.
    """
    if key is None:
        return _NONE_KEY
    # a numpy time span equals the int of its count with the same hash, so the hash table joins them; its item()
    # would be a datetime.timedelta, which equals no int:
    if isinstance(key, numpy.timedelta64):
        return hash(key) % _PRIME
    # a numpy scalar, e.g. numpy.True_, which equals 1, is keyed as the Python value it stands for:
    if isinstance(key, numpy.generic):
        key = key.item()
    if isinstance(key, tuple):
        combined: int = 0
        for part in key:
            combined = (combined * _TUPLE_FACTOR + bloom_key(part)) % _PRIME
        return combined
    if isinstance(key, Decimal):
        # a Decimal NaN, also a signalling one, which cannot be compared, gets the fixed key of NaN:
        return _NAN_KEY if key.is_nan() else hash(key) % _PRIME
    if isinstance(key, numbers.Number):
        # NaN is the only number that differs from itself; its hash is that of the object, so it gets a fixed key:
        if key != key:  # pylint: disable=comparison-with-itself
            return _NAN_KEY
        return hash(key) % _PRIME
    if isinstance(key, str):
        digest: bytes = hashlib.blake2b(
            key.encode("utf-8", "surrogatepass"), digest_size=8
        ).digest()
        return int.from_bytes(digest, "big") % _PRIME
    # a datetime is a date, too, but never equal to one, so only a date that is no datetime is keyed by its ordinal:
    if isinstance(key, datetime.date) and not isinstance(key, datetime.datetime):
        return key.toordinal()
    return _OTHER_KEY


def bloom_of(keys: Collection[Any], bits_per_key: int) -> BloomFilter:
    """Build the Bloom filter of the keys of a hash table; the interpreter and the generated code both call this.

    The filter has ``max(64, bits_per_key * n)`` bits for ``n`` keys and ``ceil(ln(2) * bits_per_key)`` hash
    functions of the universal family (7 for 10 bits per key, about 0.8 % false positives). An empty set of keys
    gives a filter whose bits are all false, so it rejects every key.

    :param keys: The distinct join keys, e.g. the keys of the dict of a hash join.
    :param bits_per_key: The number of bits per key, at least 1.
    :return: The Bloom filter of the keys.
    """
    return BloomFilter.from_keys(
        [bloom_key(key) for key in keys],
        max(64, bits_per_key * len(keys)),
        BitListBitSequence,
        BloomFilter.UniversalHashIterator,
        math.ceil(math.log(2) * bits_per_key),
    )


@dataclass(eq=False)
class BloomJoinFilter:
    """The Bloom filter of one hash join, shared by the :class:`~system.query_processing.operators.SHJ` that fills it
    and the :class:`InJoinFilter` predicates that check it.

    The join fills it once its hash table is complete and drops it when its probe side is done (interpreted), and
    names it only while it compiles its probe side; a predicate must therefore sit in the probe subtree of that join.
    The counters stay until the next fill. Two slots are never equal, even with the same fields.
    """

    #: the name of the slot in dumps, e.g. the relation that the join builds its hash table from:
    label: str
    #: the number of bits of the filter per key of the hash table:
    bits_per_key: int = 10
    #: the filter, built by the interpreted join; None outside of the join's probe phase:
    bloom: BloomFilter | None = None
    #: the name of the filter in the generated code; None outside of the compilation of the join's probe side:
    variable: str | None = None
    #: the number of keys the interpreter checked, and of those that passed, since the last fill:
    checked: int = 0
    passed: int = 0

    def __post_init__(self) -> None:
        """Check the number of bits per key, which becomes a literal of the generated code.

        :raises TypeError: If the number of bits per key is not exactly an ``int``.
        :raises ValueError: If it is smaller than 1.
        """
        if type(self.bits_per_key) is not int:  # pylint: disable=unidiomatic-typecheck
            raise TypeError(
                f"the bits per key must be an int, not {type(self.bits_per_key).__name__}"
            )
        if self.bits_per_key < 1:
            raise ValueError(
                f"a Bloom filter needs at least 1 bit per key, not {self.bits_per_key}"
            )

    def clear(self) -> None:
        """Drop the filter, so that a check before the next fill raises; the counters stay."""
        self.bloom = None

    def fill(self, keys: Collection[Any]) -> None:
        """Build the filter from the keys of the hash table and reset the counters.

        :param keys: The distinct join keys of the hash table.
        """
        self.bloom = bloom_of(keys, self.bits_per_key)
        self.checked = 0
        self.passed = 0

    def compile_fill(self, ht: str, number: int) -> str:
        """Name the filter in the generated code and return the line that builds it from a hash table there.

        :param ht: The variable of the hash table in the generated code, e.g. ``ht_1``.
        :param number: The number of the join, e.g. 1 for the variable ``bloom_1``.
        :return: The line, e.g. ``bloom_1 = join_filters.bloom_of(ht_1, 10)``.
        """
        self.variable = f"bloom_{number}"
        return f"{self.variable} = join_filters.bloom_of({ht}, {self.bits_per_key!r})"

    def __str__(self) -> str:
        """E.g. ``BLOOM(lineitem)``."""
        return f"BLOOM({self.label})"


class InJoinFilter(Predicate):
    """True if the key of the given columns may be a key of the hash table of a join: a check of its Bloom filter.

    A key of the hash table always passes; another key passes only as a false positive, which the join then drops,
    as it finds no partner. So a filter with this predicate on the probe side of the join never changes the result
    of the join, only the number of rows that reach it, if its columns hold the probe key of the join and every
    operator between the filter and the join treats each row on its own and keeps its key: filters, projections that
    keep the key columns, inner joins. Below a grouping, a limit, an anti-join, the preserved side of an outer join or
    a map that changes a key column, dropping rows would change the result. Nothing checks this: whoever places the
    filter must. The interpreter counts the keys checked and passed in the slot.
    """

    def __init__(self, join_filter: BloomJoinFilter, columns: JoinKey):
        """Check the key of ``columns`` against the Bloom filter in ``join_filter``.

        :param join_filter: The slot of the join that fills the filter.
        :param columns: The key: a column name, or a list or tuple of names, matching the build key of the join.
        :raises TypeError: If the key is no column name or list or tuple of them, or a name is not exactly a str.
        :raises ValueError: If the key has no column.
        """
        self.join_filter: BloomJoinFilter
        self.key_columns: tuple[str, ...]
        object.__setattr__(self, "join_filter", join_filter)
        object.__setattr__(self, "key_columns", join_key_columns(columns, columns)[0])

    def evaluate(self, _object: Any) -> bool:
        """See :meth:`Expression.evaluate`; counts the check, and the pass, in the slot.

        :raises RuntimeError: If the join has not filled the slot yet.
        """
        bloom: BloomFilter | None = self.join_filter.bloom
        if bloom is None:
            raise RuntimeError(
                f"{self.join_filter} is checked before its hash join has built it"
            )
        passes: bool = bloom.contains_key(
            bloom_key(join_key(_object, self.key_columns))
        )
        self.join_filter.checked += 1
        self.join_filter.passed += passes
        return passes

    def evaluate_false(self, _object: Any) -> bool:
        """See :meth:`~system.query_processing.expressions.Predicate.evaluate_false`; the check never is UNKNOWN, so
        it is FALSE where it does not pass."""
        return not self.evaluate(_object)

    def compile_false(self) -> str:
        """See :meth:`~system.query_processing.expressions.Predicate.compile_false` and :meth:`evaluate_false`."""
        return f"not ({self.compile()})"

    def compile(self) -> str:
        """See :meth:`Expression.compile`; a call of ``contains_key`` of the filter the join's code built.

        :raises RuntimeError: If the join has not named the filter yet, as it is compiled after this predicate.
        """
        if self.join_filter.variable is None:
            raise RuntimeError(
                f"{self.join_filter} is compiled before its hash join has named it"
            )
        return (
            f"{self.join_filter.variable}.contains_key("
            f"join_filters.bloom_key({join_key_code('tup', self.key_columns)}))"
        )

    def columns(self) -> frozenset[str]:
        """See :meth:`Expression.columns`."""
        return frozenset(self.key_columns)

    def imports(self) -> frozenset[str]:
        """See :meth:`Expression.imports`; this module and ``arithmetic`` for the key."""
        return frozenset({JOIN_FILTERS_IMPORT, arithmetic.ARITHMETIC_IMPORT})

    def __eq__(self, other: object) -> bool:
        """Equal to a check of the same slot on the same columns."""
        if not isinstance(other, InJoinFilter):
            return NotImplemented
        return (
            other.join_filter is self.join_filter
            and other.key_columns == self.key_columns
        )

    def __hash__(self) -> int:
        """Consistent with ``__eq__``."""
        return hash((id(self.join_filter), self.key_columns))

    def __str__(self) -> str:
        """E.g. ``o_orderkey IN BLOOM(lineitem)`` or ``(a, b) IN BLOOM(r)``."""
        key: str = ", ".join(self.key_columns)
        if len(self.key_columns) > 1:
            key = f"({key})"
        return f"{key} IN {self.join_filter}"

    def __repr__(self) -> str:
        """E.g. ``InJoinFilter(BLOOM(lineitem), ('o_orderkey',))``."""
        return f"InJoinFilter({self.join_filter}, {self.key_columns!r})"
