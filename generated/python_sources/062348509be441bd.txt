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

# Test modules use self-documenting method/class names, so pylint's naming and
# docstring checks are relaxed here.
# pylint: disable=invalid-name,missing-class-docstring,missing-function-docstring
"""Tests for the Limit operator, interpreted and compiled, over small hand-made relations."""

import contextlib
import io
import os
import re
import tempfile
import unittest
from collections.abc import Callable
from typing import Any

from system.interfaces.query_processing.operators import Operator
from system.query_processing.operators import (
    SHJ,
    Collect,
    Limit,
    Relation,
    Scan,
    Sort,
    SortKey,
)
from system.tests.query_processing.plan_descriptions import (
    Row,
    interpret,
    run_code,
    store_relations,
)

# builds the operators of a plan, without its sink, over the leaves it is given by relation name:
type PlanBuilder = Callable[[dict[str, Operator]], Operator]


def _books() -> list[dict[str, Any]]:
    """Return a small hand-made relation of four books, not sorted by price."""
    return [
        {"title": "Dune", "price": 12},
        {"title": "Emma", "price": 8},
        {"title": "Persuasion", "price": 15},
        {"title": "Ubik", "price": 10},
    ]


def _authors_and_novels() -> dict[str, list[dict[str, Any]]]:
    """Return two hand-made relations: two authors of the same name and three novels that each match both."""
    return {
        "authors": [
            {"name": "Austen", "born": 1775},
            {"name": "Austen", "born": 1776},
        ],
        "novels": [
            {"author": "Austen", "title": "Emma"},
            {"author": "Austen", "title": "Persuasion"},
            {"author": "Austen", "title": "Sanditon"},
        ],
    }


def _rows(books: list[dict[str, Any]]) -> list[Row]:
    """Return the rows that Collect makes of the given books, in the same order.

    :param books: The books as dicts.
    :return: The values of each book as a tuple.
    """
    return [tuple(book.values()) for book in books]


class LimitTest(unittest.TestCase):

    def _run_both(
        self, build: PlanBuilder, relations: dict[str, list[dict[str, Any]]]
    ) -> dict[str, list[Row]]:
        """Run a plan once interpreted over in-memory relations and once compiled over the same relations stored.

        :param build: Builds the plan without its sink over the given leaves.
        :param relations: The tuples of each relation, by relation name.
        :return: The rows of each mode, by the mode's name.
        """
        # interpret the plan over in-memory relations, which cannot be compiled:
        leaves: dict[str, Operator] = {
            name: Relation(name, tuples) for name, tuples in relations.items()
        }
        interpreted: list[Row] = interpret(Collect(build(leaves)))

        # compile the plan over scans of the stored relations and run the code:
        with tempfile.TemporaryDirectory() as folder:
            store_relations(relations, folder)
            scans: dict[str, Operator] = {
                name: Scan(os.path.join(folder, f"{name}.pkl")) for name in relations
            }
            compiled: list[Row] = run_code(Collect(build(scans)).compile())
        return {"interpreted": interpreted, "compiled": compiled}

    def test_limit_pushes_the_first_count_tuples(self) -> None:
        """A limit of n pushes the first n tuples in the child's order: none for n = 0, all of them if n is the number
        of tuples or larger, in compiled code as in the interpreter."""
        books: list[dict[str, Any]] = _books()
        for count, expected in (
            (0, []),
            (2, books[:2]),
            (4, books),
            (10, books),
        ):
            results: dict[str, list[Row]] = self._run_both(
                lambda leaves, n=count: Limit(leaves["books"], n), {"books": books}
            )
            for mode, result in results.items():
                with self.subTest(count=count, mode=mode):
                    self.assertListEqual(result, _rows(expected))

    def test_limit_over_an_empty_relation_gives_no_rows(self) -> None:
        """A limit over a child without tuples pushes nothing, in compiled code as in the interpreter."""
        results: dict[str, list[Row]] = self._run_both(
            lambda leaves: Limit(leaves["books"], 3), {"books": []}
        )
        for mode, result in results.items():
            with self.subTest(mode=mode):
                self.assertListEqual(result, [])

    def test_limit_over_sort_keeps_the_sorted_order(self) -> None:
        """A limit over a sort pushes the cheapest books in the sorted order, in compiled code as in the
        interpreter."""
        books: list[dict[str, Any]] = _books()

        # the two cheapest books are Emma (8) and Ubik (10), in this order:
        results: dict[str, list[Row]] = self._run_both(
            lambda leaves: Limit(Sort(leaves["books"], [SortKey("price")]), 2),
            {"books": books},
        )
        for mode, result in results.items():
            with self.subTest(mode=mode):
                self.assertListEqual(result, [("Emma", 8), ("Ubik", 10)])

    def test_two_limits_in_one_plan_count_separately(self) -> None:
        """Two limits stacked in one plan keep counters of their own: the smaller count decides, whichever limit has
        it, in compiled code as in the interpreter."""
        books: list[dict[str, Any]] = _books()
        for outer, inner, expected in ((3, 2, 2), (2, 3, 2), (3, 5, 3)):
            results: dict[str, list[Row]] = self._run_both(
                lambda leaves, o=outer, i=inner: Limit(Limit(leaves["books"], i), o),
                {"books": books},
            )
            for mode, result in results.items():
                with self.subTest(outer=outer, inner=inner, mode=mode):
                    self.assertListEqual(result, _rows(books[:expected]))

    def test_limit_over_a_join_counts_every_match_of_a_probe_tuple(self) -> None:
        """A limit over a join stops after the given number of joined tuples, also in the middle of the matches of one
        probe tuple, in compiled code as in the interpreter."""
        # each of the three novels matches both authors, so the join gives six tuples; the limit keeps the first
        # three and is reached in the middle of the matches of the second novel, before the last novel is probed:
        results: dict[str, list[Row]] = self._run_both(
            lambda leaves: Limit(
                SHJ(leaves["authors"], leaves["novels"], "name", "author"), 3
            ),
            _authors_and_novels(),
        )
        expected: list[Row] = [
            ("Austen", "Emma", "Austen", 1775),
            ("Austen", "Emma", "Austen", 1776),
            ("Austen", "Persuasion", "Austen", 1775),
        ]
        for mode, result in results.items():
            with self.subTest(mode=mode):
                self.assertListEqual(result, expected)

    def test_limits_below_and_above_a_join_count_separately(self) -> None:
        """A limit on the build side of a join and a limit over the join keep counters of their own, next to the
        join's own variables, in compiled code as in the interpreter."""

        # the limit below keeps only the first author, so each novel has one match; the limit above keeps two:
        results: dict[str, list[Row]] = self._run_both(
            lambda leaves: Limit(
                SHJ(Limit(leaves["authors"], 1), leaves["novels"], "name", "author"),
                2,
            ),
            _authors_and_novels(),
        )
        expected: list[Row] = [
            ("Austen", "Emma", "Austen", 1775),
            ("Austen", "Persuasion", "Austen", 1775),
        ]
        for mode, result in results.items():
            with self.subTest(mode=mode):
                self.assertListEqual(result, expected)

    def test_running_a_plan_again_starts_counting_at_zero(self) -> None:
        """Opening the same interpreted plan again gives the same rows, as the counter is reset to 0 on every open;
        running the same compiled code again gives the same rows too."""
        books: list[dict[str, Any]] = _books()
        expected: list[Row] = _rows(books[:2])

        # open one interpreted plan twice; the second run must not see the count of the first:
        plan: Collect = Collect(Limit(Relation("books", books), 2))
        for run in (1, 2):
            with self.subTest(mode="interpreted", run=run):
                self.assertListEqual(interpret(plan), expected)

        # run the code of one compiled plan twice; every run starts with fresh variables, so this half cannot
        # catch a missing reset and only checks that the code gives the same rows each time:
        with tempfile.TemporaryDirectory() as folder:
            store_relations({"books": books}, folder)
            code: str = Collect(
                Limit(Scan(os.path.join(folder, "books.pkl")), 2)
            ).compile()
            for run in (1, 2):
                with self.subTest(mode="compiled, fresh variables per run", run=run):
                    self.assertListEqual(run_code(code), expected)

    def test_compiling_a_plan_twice_gives_the_same_code(self) -> None:
        """Compiling a plan with two limits gives the same code each time, for the same plan object and for a fresh
        plan of the same shape, with a counter of its own for each limit."""

        def make_plan() -> Collect:
            """Build the plan limit 3 over limit 5 over a scan; compiling does not read the file."""
            return Collect(Limit(Limit(Scan("books.pkl"), 5), 3))

        # compile one plan object twice and a fresh plan once:
        plan: Collect = make_plan()
        first: str = plan.compile()
        self.assertEqual(plan.compile(), first)
        self.assertEqual(make_plan().compile(), first)

        # the two limits set two distinct counters of the form limit_N to 0:
        counters: list[str] = re.findall(r"^(limit_\d+) = 0$", first, re.MULTILINE)
        self.assertEqual(len(counters), 2)
        self.assertEqual(len(set(counters)), 2)

    def test_count_that_is_not_exactly_an_int_raises_type_error(self) -> None:
        """A count that is not exactly an int, such as a bool, a float, a str, None or a subclass of int, is refused
        when the limit is built."""

        class MyInt(int):
            """A subclass of int, which a limit refuses as it refuses bool."""

        for count in (True, False, 2.0, "2", None, MyInt(2)):
            with self.subTest(count=count):
                with self.assertRaises(TypeError):
                    Limit(Relation("books", _books()), count)  # type: ignore[arg-type]

    def test_negative_count_raises_value_error(self) -> None:
        """A negative count is refused when the limit is built; a count of 0 is allowed."""
        with self.assertRaises(ValueError):
            Limit(Relation("books", _books()), -1)
        self.assertEqual(Limit(Relation("books", _books()), 0).count, 0)

    def test_dump_of_limit(self) -> None:
        """``dump`` prints the limit with its count and its child indented by two more spaces."""
        plan: Collect = Collect(Limit(Sort(Scan("books.pkl"), [SortKey("price")]), 10))

        # capture what dump prints:
        output: io.StringIO = io.StringIO()
        with contextlib.redirect_stdout(output):
            plan.dump()
        self.assertListEqual(
            output.getvalue().splitlines(),
            [
                "Collect",
                "  Limit to `10` rows",
                "    Sort on `price ASC`",
                "      Scan(books.pkl)",
            ],
        )


if __name__ == "__main__":
    unittest.main()
