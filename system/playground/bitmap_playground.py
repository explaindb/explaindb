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

"""Model of the bitmap playground: a predicate evaluated on equality-encoded bitmap indexes, list by list.

The table is the lecture's Colleagues (slides "04 Indexing (Part 2)": street and city on p4–8, year of birth on
p17–20). Every column gets a :class:`SortedEqualityEncodedBitmapIndex` with one bit list per distinct value. A
predicate of one or two conditions joined by AND or OR is evaluated as the bitmap index does it: each condition is the
OR of the lists of all values that satisfy it, and the two results are combined with one more AND or OR.
:func:`evaluate` returns the steps of the evaluation as :class:`Frame` objects: the start, one per list read (an OR
goes with the list it reads) or per condition that no value satisfies, and the final frame.
"""

from __future__ import annotations

import operator
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from system.indexes.bit_sequences import IntegerBitSequence
from system.indexes.bitmap_indexes import SortedEqualityEncodedBitmapIndex
from system.interfaces.bit_sequence import BitSequence

# a value of a column: a string or an integer:
type Value = str | int
# a bit list as the view shows it: one bit per row:
type Bits = tuple[bool, ...]

# the lecture's table Colleagues, 12 rows, its names (the row labels) and its columns street, city (p4–5) and year
# of birth (p17), row by row:
COLLEAGUES_NAMES: tuple[str, ...] = (
    "peter",
    "steve",
    "mike",
    "tim",
    "hans",
    "jens",
    "frank",
    "olaf",
    "stefan",
    "alekh",
    "felix",
    "jorge",
)
STREET: str = "street"
CITY: str = "city"
YEAR: str = "year of birth"
COLLEAGUES: dict[str, tuple[Value, ...]] = {
    STREET: (
        "unistreet",
        "macstreet",
        "longstreet",
        "unistreet",
        "msstreet",
        "longstreet",
        "unistreet",
        "macstreet",
        "longstreet",
        "unistreet",
        "macstreet",
        "longstreet",
    ),
    CITY: (
        "new york",
        "cuppertino",
        "berlin",
        "berlin",
        "new york",
        "cuppertino",
        "new york",
        "berlin",
        "berlin",
        "berlin",
        "new york",
        "berlin",
    ),
    YEAR: (1983, 1981, 1979, 1985, 1982, 1983, 1984, 1985, 1981, 1980, 1987, 1986),
}

# the comparison operators of a condition and what they compute:
EQUAL: str = "="
LESS: str = "<"
LESS_OR_EQUAL: str = "≤"
GREATER: str = ">"
GREATER_OR_EQUAL: str = "≥"
OPERATORS: dict[str, Callable[[Value, Value], bool]] = {
    EQUAL: operator.eq,
    LESS: operator.lt,
    LESS_OR_EQUAL: operator.le,
    GREATER: operator.gt,
    GREATER_OR_EQUAL: operator.ge,
}
# the connectives of two conditions:
AND: str = "AND"
OR: str = "OR"


@dataclass(frozen=True)
class Condition:
    """A condition ``column operator constant``, e.g. ``year of birth < 1984``."""

    column: str
    operator: str
    constant: Value

    def holds(self, value: Value) -> bool:
        """Returns whether a value of the column satisfies the condition.

        @param value: the value
        @return: True if ``value operator constant`` holds
        """
        return OPERATORS[self.operator](value, self.constant)

    def __str__(self) -> str:
        """Returns the condition as the view shows it, e.g. ``city = berlin``."""
        return f"{self.column} {self.operator} {self.constant}"


@dataclass(frozen=True)
class Predicate:
    """One condition, or two joined by AND or OR."""

    first: Condition
    connective: str | None = None
    second: Condition | None = None

    def __post_init__(self) -> None:
        """Checks that a connective, AND or OR, is given exactly when there is a second condition.

        @raise ValueError: otherwise
        """
        if (self.second is None) != (
            self.connective is None
        ) or self.connective not in (None, AND, OR):
            raise ValueError(
                f"Two conditions need AND or OR between them, one needs none: {self.connective} with "
                f"{len(self.conditions())} condition(s)."
            )

    def conditions(self) -> tuple[Condition, ...]:
        """Returns the one or two conditions, in their order."""
        return (self.first,) if self.second is None else (self.first, self.second)

    def __str__(self) -> str:
        """Returns the predicate as the view shows it."""
        if self.second is None:
            return str(self.first)
        return f"{self.first} {self.connective} {self.second}"


@dataclass(frozen=True)
class Frame:  # pylint: disable=too-many-instance-attributes
    """One step of the evaluation of a predicate.

    @param caption: what the step does
    @param condition: the index of the condition being evaluated (0 or 1), or None at the start and in the final
        frame
    @param read: the value whose list the step reads, or None
    @param read_lists: the lists read so far, this step's included, as (column, value) pairs
    @param partial: the result so far of the current condition, or None at the start and in the final frame
    @param results: the results of the conditions evaluated completely
    @param final: the result of the predicate, in the last frame only
    @param lists_read: the number of lists read so far, in all conditions
    @param operations: the number of bit operations (OR, AND) done so far
    @param bits_read: the number of bits of the lists read so far, one per row in each list
    """

    caption: str
    condition: int | None
    read: Value | None
    read_lists: tuple[tuple[str, Value], ...]
    partial: Bits | None
    results: tuple[Bits, ...]
    final: Bits | None
    lists_read: int
    operations: int
    bits_read: int


def operators_for(values: Sequence[Value]) -> tuple[str, ...]:
    """Returns the operators a condition on a column may use: all of them on a column of integers, only = on a
    column of strings, whose lists stand in the order of first appearance, an order that <, ≤, > and ≥ would not
    follow.

    @param values: the column
    @return: the operators
    """
    if all(isinstance(value, int) for value in values):
        return tuple(OPERATORS)
    return (EQUAL,)


def list_order(values: Sequence[Value]) -> tuple[Value, ...]:
    """Returns the distinct values of a column in the order of their bit lists on the slides: strings in the order of
    their first appearance (new york, cuppertino, berlin, p4), integers ascending (1979 to 1987, p17).

    @param values: the column
    @return: its distinct values, each once
    """
    distinct: tuple[Value, ...] = tuple(dict.fromkeys(values))
    if all(isinstance(value, int) for value in distinct):
        return tuple(sorted(distinct, key=int))
    return distinct


def build_index(
    values: Sequence[Value],
) -> SortedEqualityEncodedBitmapIndex[Value, int]:
    """Builds the equality-encoded bitmap index of a column: one bit list per distinct value, whose bit i is set if
    row i has that value.

    @param values: the column
    @return: the index, bulkloaded with the pairs (value, row)
    """
    index: SortedEqualityEncodedBitmapIndex[Value, int] = (
        SortedEqualityEncodedBitmapIndex(bit_sequence_type=IntegerBitSequence)
    )
    index.bulkload(iter([(value, row) for row, value in enumerate(values)]))
    return index


def as_bits(bit_sequence: BitSequence, rows: int) -> Bits:
    """Returns a bit sequence as the view shows it.

    @param bit_sequence: the bit sequence
    @param rows: the number of rows
    @return: one bit per row
    """
    positions: set[int] = bit_sequence.as_set()
    return tuple(row in positions for row in range(rows))


def bit_lists(values: Sequence[Value]) -> dict[Value, Bits]:
    """Returns the bit lists of a column's equality-encoded bitmap index, in the slides' order.

    @param values: the column
    @return: the list of each distinct value
    """
    index: SortedEqualityEncodedBitmapIndex[Value, int] = build_index(values)
    return {value: as_bits(index[value], len(values)) for value in list_order(values)}


def size_bits(values: Sequence[Value]) -> int:
    """Returns the size of a column's bitmap index: one bit per row in each list, one list per distinct value.

    @param values: the column
    @return: the number of bits
    """
    return len(set(values)) * len(values)


def scan(table: dict[str, tuple[Value, ...]], predicate: Predicate) -> Bits:
    """Evaluates a predicate row by row, without an index: the result the bitmap index must give.

    @param table: the columns of the table
    @param predicate: the predicate
    @return: one bit per row, set if the row satisfies the predicate
    """
    rows: int = len(next(iter(table.values())))
    results: list[Bits] = [
        tuple(condition.holds(table[condition.column][row]) for row in range(rows))
        for condition in predicate.conditions()
    ]
    if len(results) == 1:
        return results[0]
    combine: Callable[[bool, bool], bool] = (
        operator.and_ if predicate.connective == AND else operator.or_
    )
    return tuple(combine(left, right) for left, right in zip(*results))


def evaluate(
    table: dict[str, tuple[Value, ...]], predicate: Predicate
) -> tuple[Frame, ...]:
    """Evaluates a predicate on the equality-encoded bitmap indexes of the table's columns, step by step.

    @param table: the columns of the table
    @param predicate: the predicate
    @return: the start frame, a frame per list read (the first list of a condition is read, every further one is
        OR-ed into the result so far) or per condition that no value satisfies, and the final frame, which for two
        conditions also combines their results
    """
    rows: int = len(next(iter(table.values())))
    frames: list[Frame] = [
        Frame(
            caption=f"Evaluate {predicate} on the bit lists of the columns. Nothing is read yet.",
            condition=None,
            read=None,
            read_lists=(),
            partial=None,
            results=(),
            final=None,
            lists_read=0,
            bits_read=0,
            operations=0,
        )
    ]
    read_lists: list[tuple[str, Value]] = []
    operations: int = 0
    # the results of the conditions evaluated completely, as bit sequences of the index and as the view shows them:
    sequences: list[BitSequence] = []
    results: list[Bits] = []
    for number, condition in enumerate(predicate.conditions()):
        index: SortedEqualityEncodedBitmapIndex[Value, int] = build_index(
            table[condition.column]
        )
        matching: tuple[Value, ...] = tuple(
            value
            for value in list_order(table[condition.column])
            if condition.holds(value)
        )
        # a condition no value satisfies: its result is all zeros, and no list is read:
        if not matching:
            sequences.append(IntegerBitSequence.create_all_false_bit_sequence(rows))
            frames.append(
                Frame(
                    caption=f"No value of {condition.column} satisfies {condition}: its result is all zeros, "
                    "without reading a list.",
                    condition=number,
                    read=None,
                    read_lists=tuple(read_lists),
                    partial=(False,) * rows,
                    results=tuple(results),
                    final=None,
                    lists_read=len(read_lists),
                    bits_read=len(read_lists) * rows,
                    operations=operations,
                )
            )
            results.append((False,) * rows)
            continue
        # the first list is read as it is, every further one OR-ed into the result so far:
        result: BitSequence = index[matching[0]]
        for position, value in enumerate(matching):
            read_lists.append((condition.column, value))
            if position == 0:
                caption: str = f"{condition}: read the list of {value}."
            else:
                result = result | index[value]
                operations += 1
                caption = f"{condition}: OR the list of {value} into the result so far."
            frames.append(
                Frame(
                    caption=caption,
                    condition=number,
                    read=value,
                    read_lists=tuple(read_lists),
                    partial=as_bits(result, rows),
                    results=tuple(results),
                    final=None,
                    lists_read=len(read_lists),
                    bits_read=len(read_lists) * rows,
                    operations=operations,
                )
            )
        sequences.append(result)
        results.append(as_bits(result, rows))
    # one condition: its result is the predicate's; two: their results are combined with one more AND or OR:
    final: Bits = results[0]
    prefix: str = ""
    if len(results) == 2:
        combined: BitSequence = (
            sequences[0] & sequences[1]
            if predicate.connective == AND
            else sequences[0] | sequences[1]
        )
        final = as_bits(combined, rows)
        operations += 1
        prefix = f"{predicate.connective} the results of the two conditions: "
    frames.append(
        Frame(
            caption=f"{prefix}{sum(final)} of {rows} rows "
            + ("satisfies" if sum(final) == 1 else "satisfy")
            + f" {predicate}.",
            condition=None,
            read=None,
            read_lists=tuple(read_lists),
            partial=None,
            results=tuple(results),
            final=final,
            lists_read=len(read_lists),
            bits_read=len(read_lists) * rows,
            operations=operations,
        )
    )
    return tuple(frames)
