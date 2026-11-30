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
"""Tests for the bitmap playground's model: the lecture's table Colleagues, its bit lists and predicates on them."""

from __future__ import annotations

import unittest

from system.playground.bitmap_playground import (
    AND,
    CITY,
    COLLEAGUES,
    COLLEAGUES_NAMES,
    EQUAL,
    GREATER,
    GREATER_OR_EQUAL,
    LESS,
    LESS_OR_EQUAL,
    OPERATORS,
    OR,
    STREET,
    YEAR,
    Bits,
    Condition,
    Frame,
    Predicate,
    bit_lists,
    evaluate,
    list_order,
    operators_for,
    scan,
    size_bits,
)


def names(bits: Bits | None) -> list[str]:
    """Returns the names of the rows whose bit is set, in the order of the table; none for no bits."""
    return [name for name, bit in zip(COLLEAGUES_NAMES, bits or ()) if bit]


def offered_predicates() -> list[Predicate]:
    """Returns the predicates the playground's dropdowns offer: every operator with every year of birth, = with every
    street and every city, and every two of these conditions, on the same column or on two, joined by AND and by OR.
    """
    years: list[Condition] = [
        Condition(YEAR, operator, year)
        for operator in operators_for(COLLEAGUES[YEAR])
        for year in list_order(COLLEAGUES[YEAR])
    ]
    streets: list[Condition] = [
        Condition(STREET, EQUAL, street) for street in list_order(COLLEAGUES[STREET])
    ]
    cities: list[Condition] = [
        Condition(CITY, EQUAL, city) for city in list_order(COLLEAGUES[CITY])
    ]
    conditions: list[Condition] = years + streets + cities
    # the conditions alone, then each condition with each condition, itself included:
    return [Predicate(condition) for condition in conditions] + [
        Predicate(first, connective, second)
        for first in conditions
        for second in conditions
        for connective in (AND, OR)
    ]


class ColleaguesTest(unittest.TestCase):
    """The bit lists of the table's columns, as on the slides."""

    def test_list_order(self) -> None:
        """The lists of city come in the order of the values' first appearance (new york, cuppertino, berlin, p4),
        those of year of birth ascending (1979 to 1987, p17).

        Would fail if the strings were sorted alphabetically or the years kept in the order of the table.
        """
        self.assertEqual(
            ("new york", "cuppertino", "berlin"), list_order(COLLEAGUES[CITY])
        )
        self.assertEqual(tuple(range(1979, 1988)), list_order(COLLEAGUES[YEAR]))

    def test_bit_lists_of_city(self) -> None:
        """The list of berlin has the bits of the six colleagues who live there set.

        Would fail if a bit list were built from another column or numbered the rows from another start.
        """
        lists: dict[str | int, Bits] = bit_lists(COLLEAGUES[CITY])
        self.assertEqual(["new york", "cuppertino", "berlin"], list(lists))
        self.assertEqual(
            ["mike", "tim", "olaf", "stefan", "alekh", "jorge"],
            names(lists["berlin"]),
        )

    def test_size_bits(self) -> None:
        """A column's bitmap index has one list of 12 bits per distinct value: 9 years give 108 bits, 3 cities 36
        and 4 streets 48.

        Would fail if the size counted the rows or the distinct values only.
        """
        self.assertEqual(108, size_bits(COLLEAGUES[YEAR]))
        self.assertEqual(36, size_bits(COLLEAGUES[CITY]))
        self.assertEqual(48, size_bits(COLLEAGUES[STREET]))


class EvaluateTest(unittest.TestCase):
    """Predicates of the lecture evaluated list by list."""

    def test_year_of_birth_before_1984(self) -> None:
        """``year of birth < 1984`` reads the five lists 1979 to 1983, ORs four of them into the first and selects
        seven rows, the same as a scan of the table.

        Would fail if the evaluation read a list of a year that does not satisfy the condition, counted the first
        list read as an OR, or OR-ed the lists wrongly.
        """
        predicate: Predicate = Predicate(Condition(YEAR, LESS, 1984))
        frames: tuple[Frame, ...] = evaluate(COLLEAGUES, predicate)
        # the start, one frame per list read, and the result:
        self.assertEqual(7, len(frames))
        self.assertEqual(
            [None, 1979, 1980, 1981, 1982, 1983, None], [f.read for f in frames]
        )
        # five lists read, four ORs, seven rows:
        final: Frame = frames[-1]
        self.assertEqual((5, 4), (final.lists_read, final.operations))
        self.assertEqual(
            ["peter", "steve", "mike", "hans", "jens", "stefan", "alekh"],
            names(final.final),
        )
        self.assertEqual("7 of 12 rows satisfy year of birth < 1984.", final.caption)
        # the scan gives the same rows:
        self.assertEqual(scan(COLLEAGUES, predicate), final.final)

    def test_result_so_far_of_a_range(self) -> None:
        """``year of birth < 1984`` shows its result so far growing list by list: no rows at the start, mike after
        the list of 1979, alekh added by 1980, steve and stefan by 1981, hans by 1982, peter and jens by 1983; the
        final frame shows these seven rows as the result of the condition and of the predicate.

        Would fail if a frame showed only the list it reads instead of the OR of all lists read so far, or the result
        of the next or the previous frame.
        """
        frames: tuple[Frame, ...] = evaluate(
            COLLEAGUES, Predicate(Condition(YEAR, LESS, 1984))
        )
        # the result so far at the start and after each of the five lists:
        self.assertEqual(
            [
                [],
                ["mike"],
                ["mike", "alekh"],
                ["steve", "mike", "stefan", "alekh"],
                ["steve", "mike", "hans", "stefan", "alekh"],
                ["peter", "steve", "mike", "hans", "jens", "stefan", "alekh"],
            ],
            [names(frame.partial) for frame in frames[:6]],
        )
        # the final frame: no result so far any more, the seven rows as the condition's and the predicate's result:
        final: Frame = frames[-1]
        seven: list[str] = ["peter", "steve", "mike", "hans", "jens", "stefan", "alekh"]
        self.assertIsNone(final.partial)
        self.assertEqual([seven], [names(result) for result in final.results])
        self.assertEqual(seven, names(final.final))

    def test_city_berlin_and_street_unistreet(self) -> None:
        """``city = berlin AND street = unistreet`` reads one list per condition and ANDs the two results once,
        which gives tim and alekh, the same as a scan of the table.

        Would fail if the two results were combined with OR, or if a condition with one matching value counted an
        operation for its only list.
        """
        predicate: Predicate = Predicate(
            Condition(CITY, EQUAL, "berlin"), AND, Condition(STREET, EQUAL, "unistreet")
        )
        frames: tuple[Frame, ...] = evaluate(COLLEAGUES, predicate)
        # the start, the list of each condition, and the AND of their results:
        self.assertEqual(4, len(frames))
        final: Frame = frames[-1]
        self.assertEqual(((CITY, "berlin"), (STREET, "unistreet")), final.read_lists)
        self.assertEqual((2, 1), (final.lists_read, final.operations))
        # the result is tim and alekh, as by the scan:
        self.assertEqual(["tim", "alekh"], names(final.final))
        self.assertEqual(scan(COLLEAGUES, predicate), final.final)

    def test_results_of_two_conditions_step_by_step(self) -> None:
        """``city = berlin AND street = unistreet`` first shows the list of berlin as the result so far; the next frame
        keeps berlin's rows as the result of the first condition and shows the list of unistreet (peter, tim, frank
        and alekh) as the result so far of the second; the final frame shows both results.

        Would fail if the second condition started from the result of the first instead of its own list, or if the
        result of the first condition were dropped or not finished when the second one starts.
        """
        frames: tuple[Frame, ...] = evaluate(
            COLLEAGUES,
            Predicate(
                Condition(CITY, EQUAL, "berlin"),
                AND,
                Condition(STREET, EQUAL, "unistreet"),
            ),
        )
        berlin: list[str] = ["mike", "tim", "olaf", "stefan", "alekh", "jorge"]
        unistreet: list[str] = ["peter", "tim", "frank", "alekh"]
        # per frame after the start: the condition evaluated, its result so far, and the results finished:
        self.assertEqual(
            [
                (0, berlin, []),
                (1, unistreet, [berlin]),
                (None, [], [berlin, unistreet]),
            ],
            [
                (
                    frame.condition,
                    names(frame.partial),
                    [names(r) for r in frame.results],
                )
                for frame in frames[1:]
            ],
        )

    def test_two_conditions_on_the_same_column(self) -> None:
        """``year of birth ≥ 1980 AND year of birth ≤ 1983`` evaluates each condition on its own lists: the eight lists
        of 1980 to 1987 with seven ORs, then the five lists of 1979 to 1983 with four ORs, so the lists of 1980 to
        1983 are read twice; with the AND of the two results that makes 13 lists, 12 operations and 156 bits, and the
        result is the six rows born from 1980 to 1983, the same as a scan.

        Would fail if the second condition reused the lists or the result of the first because both are on the same
        column, or if a list read again were not counted.
        """
        predicate: Predicate = Predicate(
            Condition(YEAR, GREATER_OR_EQUAL, 1980),
            AND,
            Condition(YEAR, LESS_OR_EQUAL, 1983),
        )
        frames: tuple[Frame, ...] = evaluate(COLLEAGUES, predicate)
        # the lists read: 1980 to 1987 for the first condition, 1979 to 1983 for the second:
        self.assertEqual(
            [None] + list(range(1980, 1988)) + list(range(1979, 1984)) + [None],
            [frame.read for frame in frames],
        )
        # 13 lists, 7 + 4 ORs and one AND, 13 × 12 bits:
        final: Frame = frames[-1]
        self.assertEqual(
            (13, 12, 156), (final.lists_read, final.operations, final.bits_read)
        )
        # the rows born from 1980 to 1983, as by the scan:
        self.assertEqual(
            ["peter", "steve", "hans", "jens", "stefan", "alekh"], names(final.final)
        )
        self.assertEqual(scan(COLLEAGUES, predicate), final.final)

    def test_or_of_two_conditions(self) -> None:
        """``city = cuppertino OR year of birth ≥ 1986`` reads three lists and ORs twice, once inside the second
        condition and once to combine the two results, which gives the same four rows as a scan.

        Would fail if the two results were combined with AND, or if the combining OR were not counted.
        """
        predicate: Predicate = Predicate(
            Condition(CITY, EQUAL, "cuppertino"),
            OR,
            Condition(YEAR, GREATER_OR_EQUAL, 1986),
        )
        final: Frame = evaluate(COLLEAGUES, predicate)[-1]
        # three lists, one OR inside the second condition and one OR of the results:
        self.assertEqual((3, 2), (final.lists_read, final.operations))
        # steve and jens live in cuppertino, felix and jorge are born 1986 or later:
        self.assertEqual(["steve", "jens", "felix", "jorge"], names(final.final))
        self.assertEqual(scan(COLLEAGUES, predicate), final.final)

    def test_every_offered_predicate_agrees_with_the_scan(self) -> None:
        """Every predicate of :func:`offered_predicates` (each operator with each year, = with each street and city,
        and every two of these conditions, also two on the same column, joined by AND and by OR) selects the same rows
        on the bit lists as a scan of the table.

        Would fail if the evaluation read the lists of other values than those that satisfy a condition, e.g. at the
        ends of the years (< 1979, > 1987), OR-ed a list wrongly, combined two results with the other connective, or
        mixed up the results of two conditions on the same column.
        """
        for predicate in offered_predicates():
            with self.subTest(predicate=str(predicate)):
                self.assertEqual(
                    scan(COLLEAGUES, predicate),
                    evaluate(COLLEAGUES, predicate)[-1].final,
                )

    def test_each_operator_on_1984(self) -> None:
        """On year of birth with the constant 1984, = selects frank only, < seven rows, ≤ eight, > four and ≥ five.

        Would fail if an operator computed another comparison, e.g. ≤ the same as <, which the comparison with the
        scan cannot see, as both use the same operators.
        """
        # the number of rows each operator selects:
        selected: dict[str, int] = {}
        for operator in OPERATORS:
            predicate: Predicate = Predicate(Condition(YEAR, operator, 1984))
            selected[operator] = len(names(evaluate(COLLEAGUES, predicate)[-1].final))
        self.assertEqual(
            {EQUAL: 1, LESS: 7, LESS_OR_EQUAL: 8, GREATER: 4, GREATER_OR_EQUAL: 5},
            selected,
        )

    def test_caption_of_a_single_row(self) -> None:
        """A result of one row is counted in the singular: "1 of 12 rows satisfies year of birth = 1984.".

        Would fail if the final caption used "satisfy" for one row, as it does for 0 or 7 rows.
        """
        final: Frame = evaluate(COLLEAGUES, Predicate(Condition(YEAR, EQUAL, 1984)))[-1]
        self.assertEqual("1 of 12 rows satisfies year of birth = 1984.", final.caption)

    def test_counters_of_every_frame(self) -> None:
        """In every frame of every offered predicate the bits read are the lists read times the 12 rows, the lists
        read are those named in ``read_lists``, and no counter goes down; ``year of birth < 1984`` counts one list
        per frame and an OR from its second list on, and ``year of birth < 1979 OR city = berlin`` reads only the list
        of berlin and counts only the OR of the two results.

        Would fail if a frame counted the bits of another number of lists, if the first list of a condition counted as
        an OR, or if a condition no value satisfies counted a list or an operation.
        """
        # the invariants of every frame:
        for predicate in offered_predicates():
            with self.subTest(predicate=str(predicate)):
                frames: tuple[Frame, ...] = evaluate(COLLEAGUES, predicate)
                for frame in frames:
                    self.assertEqual(len(frame.read_lists), frame.lists_read)
                    self.assertEqual(frame.lists_read * 12, frame.bits_read)
                for before, after in zip(frames, frames[1:]):
                    self.assertLessEqual(before.lists_read, after.lists_read)
                    self.assertLessEqual(before.operations, after.operations)
        # lists read and operations frame by frame of a range:
        self.assertEqual(
            [(0, 0), (1, 0), (2, 1), (3, 2), (4, 3), (5, 4), (5, 4)],
            [
                (f.lists_read, f.operations)
                for f in evaluate(COLLEAGUES, Predicate(Condition(YEAR, LESS, 1984)))
            ],
        )
        # ... and of a condition no value satisfies, OR-ed with one that reads a list:
        self.assertEqual(
            [(0, 0), (0, 0), (1, 0), (1, 1)],
            [
                (f.lists_read, f.operations)
                for f in evaluate(
                    COLLEAGUES,
                    Predicate(
                        Condition(YEAR, LESS, 1979),
                        OR,
                        Condition(CITY, EQUAL, "berlin"),
                    ),
                )
            ],
        )

    def test_condition_no_value_satisfies(self) -> None:
        """``year of birth < 1979`` reads no list: its frames are the start, a frame whose result is all zeros, and the
        result, no row, after no list read and no bit operation.

        Would fail if a condition without a matching value read a list, e.g. the first one, or failed on an empty
        list of values.
        """
        frames: tuple[Frame, ...] = evaluate(
            COLLEAGUES, Predicate(Condition(YEAR, LESS, 1979))
        )
        self.assertEqual(3, len(frames))
        # the middle frame: no list read, the result all zeros:
        self.assertEqual(
            "No value of year of birth satisfies year of birth < 1979: its result is all zeros, "
            "without reading a list.",
            frames[1].caption,
        )
        self.assertEqual((None, (False,) * 12), (frames[1].read, frames[1].partial))
        # the result: no row, nothing read, nothing computed:
        final: Frame = frames[-1]
        self.assertEqual((False,) * 12, final.final)
        self.assertEqual(
            (0, 0, 0), (final.lists_read, final.operations, final.bits_read)
        )
        self.assertEqual("0 of 12 rows satisfy year of birth < 1979.", final.caption)


class PredicateTest(unittest.TestCase):
    """The predicates and the operators a column offers."""

    def test_connective_exactly_with_a_second_condition(self) -> None:
        """A second condition without a connective, a connective without a second condition, and a connective other
        than AND or OR each raise a ValueError.

        Would fail if such a predicate were accepted, which the evaluation would silently combine with OR or show
        with a connective it ignores.
        """
        berlin: Condition = Condition(CITY, EQUAL, "berlin")
        unistreet: Condition = Condition(STREET, EQUAL, "unistreet")
        for connective, second in ((None, unistreet), (AND, None), ("XOR", unistreet)):
            with self.subTest(connective=connective, second=second):
                with self.assertRaisesRegex(ValueError, "need AND or OR between them"):
                    Predicate(berlin, connective, second)

    def test_operators_for(self) -> None:
        """Year of birth offers all five operators =, <, ≤, >, ≥; street and city offer only =.

        Would fail if a column of strings offered <, ≤, > or ≥, whose lists stand in the order of first appearance and
        not in the order of a range, or if year of birth lost an operator.
        """
        self.assertEqual(
            (EQUAL, LESS, LESS_OR_EQUAL, GREATER, GREATER_OR_EQUAL),
            operators_for(COLLEAGUES[YEAR]),
        )
        self.assertEqual((EQUAL,), operators_for(COLLEAGUES[STREET]))
        self.assertEqual((EQUAL,), operators_for(COLLEAGUES[CITY]))
