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
"""Tests for the set operators UnionAll, ExceptAll and IntersectAll, interpreted and compiled, over small relations."""

import contextlib
import io
import math
import os
import re
import tempfile
import unittest
from collections.abc import Callable
from typing import Any

from system.interfaces.query_processing.operators import Operator
from system.query_processing.arithmetic import ARITHMETIC_IMPORT
from system.query_processing.operators import (
    SHJ,
    Collect,
    ExceptAll,
    IntersectAll,
    Limit,
    Relation,
    Scan,
    UnionAll,
    _imports_of,
)
from system.tests.query_processing.plan_descriptions import (
    Row,
    interpret,
    run_code,
    store_relations,
)

# builds the operators of a plan, without its sink, over the leaves it is given by relation name:
type PlanBuilder = Callable[[dict[str, Operator]], Operator]

# the class of a counting set operation, ExceptAll or IntersectAll:
type Counting = type[ExceptAll] | type[IntersectAll]


def _books(*rows: tuple[Any, Any]) -> list[dict[str, Any]]:
    """Return a hand-made relation of books with a title and a year, one per given pair, in the given order.

    :param rows: The pairs (title, year).
    :return: The books as dicts.
    """
    return [{"title": title, "year": year} for title, year in rows]


def _values(rows: list[dict[str, Any]]) -> list[Row]:
    """Return the rows that Collect makes of the given dicts, in the same order.

    :param rows: The tuples as dicts.
    :return: The values of each tuple as a tuple.
    """
    return [tuple(row.values()) for row in rows]


def _nan_as_text(rows: list[Row]) -> list[Row]:
    """Return the rows with every NaN replaced by the text ``"NaN"``, so that rows with NaN compare equal.

    :param rows: The rows.
    :return: The rows, NaN replaced.
    """
    return [
        tuple(
            "NaN" if isinstance(value, float) and math.isnan(value) else value
            for value in row
        )
        for row in rows
    ]


def _run_both(
    build: PlanBuilder, relations: dict[str, list[dict[str, Any]]]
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


def _counting(counting: Counting) -> PlanBuilder:
    """Return a builder of the plan ``counting(left, right)`` on the attributes title and year.

    :param counting: ExceptAll or IntersectAll.
    :return: The builder.
    """
    return lambda leaves: counting(leaves["left"], leaves["right"], ["title", "year"])


class UnionAllTest(unittest.TestCase):

    def test_union_all_pushes_the_left_rows_then_the_right_rows(self) -> None:
        """A union pushes every left tuple, then every right tuple, each as often as its child pushes it, in compiled
        code as in the interpreter."""
        left: list[dict[str, Any]] = _books(
            ("Emma", 1815), ("Ubik", 1969), ("Emma", 1815)
        )
        right: list[dict[str, Any]] = _books(("Ubik", 1969), ("Dune", 1965))
        results: dict[str, list[Row]] = _run_both(
            lambda leaves: UnionAll(leaves["left"], leaves["right"]),
            {"left": left, "right": right},
        )
        for mode, result in results.items():
            with self.subTest(mode=mode):
                self.assertListEqual(result, _values(left + right))

    def test_union_all_with_an_empty_side(self) -> None:
        """A union with an empty child pushes the tuples of the other child; with two empty children it pushes
        nothing, in compiled code as in the interpreter."""
        books: list[dict[str, Any]] = _books(("Emma", 1815), ("Emma", 1815))
        for left, right in ((books, []), ([], books), ([], [])):
            results: dict[str, list[Row]] = _run_both(
                lambda leaves: UnionAll(leaves["left"], leaves["right"]),
                {"left": left, "right": right},
            )
            for mode, result in results.items():
                with self.subTest(left=len(left), right=len(right), mode=mode):
                    self.assertListEqual(result, _values(left + right))

    def test_limit_above_a_union_counts_over_both_children(self) -> None:
        """A limit over a union counts the tuples of both children with one counter: it stops inside the left child,
        at its end or inside the right child, in compiled code, where the limit's code stands twice, as in the
        interpreter."""
        left: list[dict[str, Any]] = _books(("Emma", 1815), ("Ubik", 1969))
        right: list[dict[str, Any]] = _books(("Dune", 1965), ("Ubik", 1969))
        for count in (1, 2, 3, 10):
            results: dict[str, list[Row]] = _run_both(
                lambda leaves, n=count: Limit(
                    UnionAll(leaves["left"], leaves["right"]), n
                ),
                {"left": left, "right": right},
            )
            for mode, result in results.items():
                with self.subTest(count=count, mode=mode):
                    self.assertListEqual(result, _values((left + right)[:count]))

    def test_hash_join_above_a_union_on_either_side(self) -> None:
        """A hash join whose build side is a union finds the tuples of both children in its one hash table; one whose
        probe side is a union probes with the tuples of both children, in compiled code, where the join's code stands
        twice, as in the interpreter."""
        relations: dict[str, list[dict[str, Any]]] = {
            "old": [{"author": "Austen", "title": "Emma"}],
            "new": [
                {"author": "Dick", "title": "Ubik"},
                {"author": "Austen", "title": "Sanditon"},
            ],
            "writers": [
                {"name": "Austen", "born": 1775},
                {"name": "Dick", "born": 1928},
            ],
        }

        # the union of the novels as build side: each writer is probed against all three novels:
        results: dict[str, list[Row]] = _run_both(
            lambda leaves: SHJ(
                UnionAll(leaves["old"], leaves["new"]),
                leaves["writers"],
                "author",
                "name",
            ),
            relations,
        )
        for mode, result in results.items():
            with self.subTest(build="union", mode=mode):
                self.assertListEqual(
                    result,
                    [
                        ("Austen", 1775, "Austen", "Emma"),
                        ("Austen", 1775, "Austen", "Sanditon"),
                        ("Dick", 1928, "Dick", "Ubik"),
                    ],
                )

        # the union of the novels as probe side: the novels of both children find their writer, in their order:
        results = _run_both(
            lambda leaves: SHJ(
                leaves["writers"],
                UnionAll(leaves["old"], leaves["new"]),
                "name",
                "author",
            ),
            relations,
        )
        for mode, result in results.items():
            with self.subTest(probe="union", mode=mode):
                self.assertListEqual(
                    result,
                    [
                        ("Austen", "Emma", "Austen", 1775),
                        ("Dick", "Ubik", "Dick", 1928),
                        ("Austen", "Sanditon", "Austen", 1775),
                    ],
                )


class CountingSetOperationTest(unittest.TestCase):
    """ExceptAll and IntersectAll, which count the right tuples and let each left tuple take one count."""

    def test_except_all_keeps_max_zero_l_minus_r_copies_of_each_row(self) -> None:
        """A row that the left child pushes l times and the right child r times comes out max(0, l - r) times; equal
        rows are equal in every attribute; the kept copies are the last ones, in left order, in compiled code as in
        the interpreter."""
        # Emma 1815: l = 3, r = 1; Emma 1816: l = 1, r = 0 (another year); Ubik: l = 1, r = 2; Dune: l = 2, r = 0:
        left: list[dict[str, Any]] = _books(
            ("Emma", 1815),
            ("Dune", 1965),
            ("Emma", 1815),
            ("Ubik", 1969),
            ("Emma", 1816),
            ("Emma", 1815),
            ("Dune", 1965),
        )
        right: list[dict[str, Any]] = _books(
            ("Ubik", 1969), ("Emma", 1815), ("Ubik", 1969), ("Solaris", 1961)
        )
        results: dict[str, list[Row]] = _run_both(
            _counting(ExceptAll), {"left": left, "right": right}
        )

        # the first Emma 1815 takes the one count, Ubik takes one of its two:
        expected: list[Row] = [
            ("Dune", 1965),
            ("Emma", 1815),
            ("Emma", 1816),
            ("Emma", 1815),
            ("Dune", 1965),
        ]
        for mode, result in results.items():
            with self.subTest(mode=mode):
                self.assertListEqual(result, expected)

    def test_intersect_all_keeps_min_l_r_copies_of_each_row(self) -> None:
        """A row that the left child pushes l times and the right child r times comes out min(l, r) times; equal
        rows are equal in every attribute, in compiled code as in the interpreter."""
        # Emma 1815: l = 3, r = 2; Emma 1816: l = 1, r = 0; Ubik: l = 1, r = 2; Solaris: l = 0, r = 1:
        left: list[dict[str, Any]] = _books(
            ("Emma", 1815),
            ("Ubik", 1969),
            ("Emma", 1815),
            ("Emma", 1816),
            ("Emma", 1815),
        )
        right: list[dict[str, Any]] = _books(
            ("Emma", 1815),
            ("Ubik", 1969),
            ("Solaris", 1961),
            ("Ubik", 1969),
            ("Emma", 1815),
        )
        results: dict[str, list[Row]] = _run_both(
            _counting(IntersectAll), {"left": left, "right": right}
        )

        # the first two Emma 1815 take both counts, the third finds none:
        expected: list[Row] = [("Emma", 1815), ("Ubik", 1969), ("Emma", 1815)]
        for mode, result in results.items():
            with self.subTest(mode=mode):
                self.assertListEqual(result, expected)

    def test_null_equals_null(self) -> None:
        """A NULL (None) in a row equals a NULL in the same attribute of another row, in compiled code as in the
        interpreter."""
        left: list[dict[str, Any]] = _books((None, 1815), (None, 1815), (None, None))
        right: list[dict[str, Any]] = _books((None, 1815), (None, None))
        for counting, expected in (
            (ExceptAll, [(None, 1815)]),
            (IntersectAll, [(None, 1815), (None, None)]),
        ):
            results: dict[str, list[Row]] = _run_both(
                _counting(counting), {"left": left, "right": right}
            )
            for mode, result in results.items():
                with self.subTest(operator=counting.__name__, mode=mode):
                    self.assertListEqual(result, expected)

    def test_every_nan_equals_every_nan(self) -> None:
        """A NaN equals every other NaN object, also one that is not the same object, in compiled code as in the
        interpreter."""
        # three different NaN objects, each its own float:
        left: list[dict[str, Any]] = [
            {"title": "Emma", "year": float("nan")},
            {"title": "Emma", "year": float("nan")},
            {"title": "Emma", "year": 1815.0},
        ]
        right: list[dict[str, Any]] = [{"title": "Emma", "year": float("nan")}]
        self.assertIsNot(left[0]["year"], right[0]["year"])
        for counting, expected in (
            (ExceptAll, [("Emma", "NaN"), ("Emma", 1815.0)]),
            (IntersectAll, [("Emma", "NaN")]),
        ):
            results: dict[str, list[Row]] = _run_both(
                _counting(counting), {"left": left, "right": right}
            )
            for mode, result in results.items():
                with self.subTest(operator=counting.__name__, mode=mode):
                    self.assertListEqual(_nan_as_text(result), expected)

    def test_negative_zero_equals_zero_and_the_left_row_is_kept(self) -> None:
        """-0.0 equals 0.0, so it takes the count of the other; an intersection pushes the left row with its own sign,
        in compiled code as in the interpreter."""
        for left_zero, right_zero in ((-0.0, 0.0), (0.0, -0.0)):
            relations: dict[str, list[dict[str, Any]]] = {
                "left": [{"title": "Emma", "year": left_zero}],
                "right": [{"title": "Emma", "year": right_zero}],
            }

            # the difference is empty, as the zeros are equal:
            results: dict[str, list[Row]] = _run_both(_counting(ExceptAll), relations)
            for mode, result in results.items():
                with self.subTest(operator="ExceptAll", left=left_zero, mode=mode):
                    self.assertListEqual(result, [])

            # the intersection pushes the left zero, with the left sign:
            results = _run_both(_counting(IntersectAll), relations)
            for mode, result in results.items():
                with self.subTest(operator="IntersectAll", left=left_zero, mode=mode):
                    self.assertListEqual(result, [("Emma", 0.0)])
                    self.assertEqual(
                        math.copysign(1.0, result[0][1]), math.copysign(1.0, left_zero)
                    )

    def test_empty_sides(self) -> None:
        """With an empty right child a difference pushes every left row and an intersection none; with an empty left
        child both push nothing, in compiled code as in the interpreter."""
        books: list[dict[str, Any]] = _books(("Emma", 1815), ("Emma", 1815))
        for counting, left, right, expected in (
            (ExceptAll, books, [], _values(books)),
            (ExceptAll, [], books, []),
            (ExceptAll, [], [], []),
            (IntersectAll, books, [], []),
            (IntersectAll, [], books, []),
            (IntersectAll, [], [], []),
        ):
            results: dict[str, list[Row]] = _run_both(
                _counting(counting), {"left": left, "right": right}
            )
            for mode, result in results.items():
                with self.subTest(
                    operator=counting.__name__,
                    left=len(left),
                    right=len(right),
                    mode=mode,
                ):
                    self.assertListEqual(result, expected)

    def test_nested_set_operations(self) -> None:
        """A difference over a union on its left, and an intersection over a union on its right, all nested in one
        plan, keep counts of their own, in compiled code, where each counting operator gets a dict of its own and the
        parent's code of a union stands twice, as in the interpreter.

        The plan is (a UNION ALL b) EXCEPT ALL ((c UNION ALL d) INTERSECT ALL e)."""
        relations: dict[str, list[dict[str, Any]]] = {
            "a": _books(("Emma", 1815), ("Ubik", 1969)),
            "b": _books(("Emma", 1815), ("Dune", 1965), ("Emma", 1815)),
            "c": _books(("Emma", 1815), ("Dune", 1965)),
            "d": _books(("Emma", 1815), ("Solaris", 1961)),
            "e": _books(("Emma", 1815), ("Emma", 1815), ("Emma", 1815), ("Dune", 1965)),
        }

        def build(leaves: dict[str, Operator]) -> Operator:
            """Build the nested plan over the given leaves."""
            removed: Operator = IntersectAll(
                UnionAll(leaves["c"], leaves["d"]), leaves["e"], ["title", "year"]
            )
            return ExceptAll(
                UnionAll(leaves["a"], leaves["b"]), removed, ["title", "year"]
            )

        # the intersection gives Emma twice and Dune once, which removes the first two Emma and the Dune of a ∪ b:
        results: dict[str, list[Row]] = _run_both(build, relations)
        for mode, result in results.items():
            with self.subTest(mode=mode):
                self.assertListEqual(result, [("Ubik", 1969), ("Emma", 1815)])

        # the compiled code has two count dicts of different names:
        code: str = Collect(
            build({name: Scan(f"{name}.pkl") for name in relations})
        ).compile()
        dicts: list[str] = re.findall(r"^(counts_\d+) = dict\(\)$", code, re.MULTILINE)
        self.assertEqual(len(dicts), 2)
        self.assertEqual(len(set(dicts)), 2)

    def test_counting_operator_directly_inside_another(self) -> None:
        """A difference whose left child is an intersection and whose right child is a difference keeps three
        separate counts, in compiled code as in the interpreter.

        The plan is (a INTERSECT ALL b) EXCEPT ALL (c EXCEPT ALL d)."""
        relations: dict[str, list[dict[str, Any]]] = {
            "a": _books(("Emma", 1815), ("Emma", 1815), ("Ubik", 1969)),
            "b": _books(("Emma", 1815), ("Emma", 1815), ("Ubik", 1969)),
            "c": _books(("Emma", 1815), ("Ubik", 1969)),
            "d": _books(("Ubik", 1969)),
        }
        results: dict[str, list[Row]] = _run_both(
            lambda leaves: ExceptAll(
                IntersectAll(leaves["a"], leaves["b"], ["title", "year"]),
                ExceptAll(leaves["c"], leaves["d"], ["title", "year"]),
                ["title", "year"],
            ),
            relations,
        )

        # a ∩ b is Emma, Emma, Ubik; c − d is Emma; so one Emma and Ubik remain:
        for mode, result in results.items():
            with self.subTest(mode=mode):
                self.assertListEqual(result, [("Emma", 1815), ("Ubik", 1969)])

    def test_opening_a_plan_again_starts_with_fresh_counts(self) -> None:
        """Opening the same interpreted plan again gives the same rows, as the counts are built anew on every open;
        running the same compiled code again gives the same rows too."""
        relations: dict[str, list[dict[str, Any]]] = {
            "left": _books(("Emma", 1815), ("Emma", 1815), ("Ubik", 1969)),
            "right": _books(("Emma", 1815)),
        }
        for counting, expected in (
            (ExceptAll, [("Emma", 1815), ("Ubik", 1969)]),
            (IntersectAll, [("Emma", 1815)]),
        ):
            # open one interpreted plan twice; the second run must not see the counts of the first:
            plan: Collect = Collect(
                _counting(counting)(
                    {name: Relation(name, rows) for name, rows in relations.items()}
                )
            )
            for run in (1, 2):
                with self.subTest(
                    operator=counting.__name__, mode="interpreted", run=run
                ):
                    self.assertListEqual(interpret(plan), expected)

            # run the code of one compiled plan twice; every run starts with fresh variables:
            with tempfile.TemporaryDirectory() as folder:
                store_relations(relations, folder)
                code: str = Collect(
                    _counting(counting)(
                        {
                            name: Scan(os.path.join(folder, f"{name}.pkl"))
                            for name in relations
                        }
                    )
                ).compile()
                for run in (1, 2):
                    with self.subTest(
                        operator=counting.__name__, mode="compiled", run=run
                    ):
                        self.assertListEqual(run_code(code), expected)

    def test_attributes_that_are_refused(self) -> None:
        """No attribute, a repeated attribute, an attribute that is no str and a subclass of str are refused when
        the operator is built."""

        class MyStr(str):
            """A subclass of str, which a set operation refuses."""

        for counting in (ExceptAll, IntersectAll):
            for attributes, error in (
                ([], ValueError),
                (["title", "title"], ValueError),
                (["title", 1], TypeError),
                ([None], TypeError),
                ([MyStr("title")], TypeError),
            ):
                with self.subTest(operator=counting.__name__, attributes=attributes):
                    with self.assertRaises(error):
                        counting(
                            Relation("left", []), Relation("right", []), attributes  # type: ignore[arg-type]
                        )


class SetOperationTextTest(unittest.TestCase):
    """The dump and the imports of the generated code of the set operators."""

    def test_dump_of_set_operations(self) -> None:
        """``dump`` prints each set operator, a counting one with its attributes, and its left, then its right child,
        indented by two more spaces."""
        plan: Collect = Collect(
            ExceptAll(
                UnionAll(Scan("a.pkl"), Scan("b.pkl")),
                IntersectAll(Scan("c.pkl"), Scan("d.pkl"), ["title", "year"]),
                ["title", "year"],
            )
        )

        # capture what dump prints:
        output: io.StringIO = io.StringIO()
        with contextlib.redirect_stdout(output):
            plan.dump()
        self.assertListEqual(
            output.getvalue().splitlines(),
            [
                "Collect",
                "  ExceptAll on `title, year`",
                "    UnionAll",
                "      Scan(a.pkl)",
                "      Scan(b.pkl)",
                "    IntersectAll on `title, year`",
                "      Scan(c.pkl)",
                "      Scan(d.pkl)",
            ],
        )

    def test_imports_of_set_operations(self) -> None:
        """A difference and an intersection need the import of the module ``arithmetic`` for the one NaN of a key; a
        union does not, but keeps the imports of the operators below it."""
        for counting in (ExceptAll, IntersectAll):
            with self.subTest(operator=counting.__name__):
                self.assertEqual(
                    _imports_of(counting(Scan("a.pkl"), Scan("b.pkl"), ["title"])),
                    {ARITHMETIC_IMPORT},
                )

        # a union alone needs no import, a union over a difference the one of the difference:
        self.assertEqual(
            _imports_of(UnionAll(Scan("a.pkl"), Scan("b.pkl"))), frozenset()
        )
        self.assertEqual(
            _imports_of(
                UnionAll(
                    Scan("a.pkl"), ExceptAll(Scan("b.pkl"), Scan("c.pkl"), ["title"])
                )
            ),
            {ARITHMETIC_IMPORT},
        )


if __name__ == "__main__":
    unittest.main()
