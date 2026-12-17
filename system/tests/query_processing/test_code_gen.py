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
"""Tests for query-plan code generation and operator execution."""

import os
import pickle
import tempfile
from pathlib import Path
from collections.abc import Callable
from typing import Any

from system.data_classes import *
from faker import Faker
import unittest
from unittest import mock

from system.query_processing.operators import (
    Scan,
    Filter,
    SHJ,
    Collect,
    Relation,
    SemiJ,
)

Faker.seed(42)
fake = Faker()

num_runs = 5
number_of_tuples = 1000


class MyTest(unittest.TestCase):
    @staticmethod
    def create_data() -> None:
        persons = [Person(fake.name(), fake.date()) for _ in range(number_of_tuples)]
        books = [
            Book(
                fake.sentence(),
                persons[i % number_of_tuples].name,
                fake.pyfloat(min_value=0, max_value=100, right_digits=2),
            )
            for i in range(number_of_tuples)
        ]
        with open("persons.pkl", "wb") as f:
            pickle.dump([vars(person) for person in persons], f)
        with open("books.pkl", "wb") as f:
            pickle.dump([vars(book) for book in books], f)

    @staticmethod
    def create_qep():
        scan_persons = Scan(
            "persons.pkl", fake.pyint(min_value=1, max_value=number_of_tuples)
        )
        scan_books = Scan(
            "books.pkl", fake.pyint(min_value=1, max_value=number_of_tuples)
        )
        filter_books = Filter(
            scan_books,
            f"price < {fake.pyfloat(min_value=0, max_value=100, right_digits=2)}",
        )
        join = SHJ(scan_persons, filter_books, "name", "author")
        return Collect(join)

    def test_codegen_results_end_to_end(self):
        for _ in range(num_runs):
            self.create_data()
            query_plan = self.create_qep()

            query_plan.interpret_open()
            res1 = query_plan.result

            code = query_plan.compile()
            # the generated code binds ``result`` to a list of tuples:
            loc: dict[str, Any] = {"result": None}
            exec(code, {}, loc)
            res2 = loc["result"]

            self.assertListEqual(res1, res2)

    def test_compiled_scan_reads_file_whose_path_contains_quotes_and_a_backslash(self):
        """The compiled code of a scan reads its file even if the path contains quotes and a backslash.

        The double quote and the backslash are there because code that only escaped the
        single quote, used double quotes or wrote a raw string would still break on them:
        the ``"`` would end the string literal, and the backslash followed by ``n`` would
        become a line break. The scan also reads the file if it is given the path as a
        ``pathlib.Path`` instead of a string.
        """
        with tempfile.TemporaryDirectory() as directory:
            # pick a subdirectory name with quotes and a backslash (``\\n`` is a
            # backslash and the letter n, not a line break); Windows forbids ``"`` in
            # names, but its temporary path already contains backslashes as separators:
            if os.name != "nt":
                subdirectory: str = os.path.join(directory, 'it\'s "a" \\n dir')
            else:
                subdirectory = os.path.join(directory, "it's")
            os.mkdir(subdirectory)

            # write three tuples into a file in that subdirectory:
            path: str = os.path.join(subdirectory, "persons.pkl")
            with open(path, "wb") as f:
                pickle.dump(
                    [
                        {"name": "John", "age": 30},
                        {"name": "Jane", "age": 25},
                        {"name": "Bob", "age": 41},
                    ],
                    f,
                )

            # compile and run an unbounded scan and a scan bounded to two tuples, each
            # given the path once as a string and once as a ``pathlib.Path``; the
            # generated code binds ``result`` to a list of tuples:
            cases: list[tuple[str, Scan, list[tuple[str, int]]]] = [
                ("unbounded", Scan(path), [("John", 30), ("Jane", 25), ("Bob", 41)]),
                ("bounded", Scan(path, 2), [("John", 30), ("Jane", 25)]),
                (
                    "Path object",
                    Scan(Path(path)),
                    [("John", 30), ("Jane", 25), ("Bob", 41)],
                ),
                (
                    "bounded Path object",
                    Scan(Path(path), 2),
                    [("John", 30), ("Jane", 25)],
                ),
            ]
            for label, scan, expected in cases:
                with self.subTest(label):
                    code: str = Collect(scan).compile()
                    loc: dict[str, Any] = {"result": None}
                    exec(code, {}, loc)
                    self.assertEqual(loc["result"], expected)


class OperatorTest(unittest.TestCase):
    @staticmethod
    def create_data():
        persons = [
            Person("John", "1992-17-03"),
            Person("Bob", "1987-08-05"),
            Person("Jane", "1968-12-12"),
        ]
        orders = [
            Order("John", "Echoes of Time"),
            Order("Jane", "Echoes of Time"),
            Order("Bob", "Shadows of Dawn"),
            Order("Bob", "Echoes of Dawn"),
            Order("John", "Shadows of Dawn"),
            Order("Jane", "Beneath the Stars"),
        ]
        books = [
            Book("Forgotten Dreams", "Alice", 54.92),
            Book("Echoes of Time", "Marie", 44.09),
            Book("Shadows of Dawn", "Alan", 32.99),
            Book("Beneath the Stars", "Ted", 78.21),
        ]
        return persons, orders, books

    def test_relation(self):
        persons, _, _ = self.create_data()
        persons_tuples = [
            ("John", "1992-17-03"),
            ("Bob", "1987-08-05"),
            ("Jane", "1968-12-12"),
        ]
        rel_persons = Collect(Relation("persons", [vars(e) for e in persons]))
        rel_persons.interpret_open()
        self.assertListEqual(rel_persons.result, persons_tuples)

    def test_set_parent_accepts_a_parent_of_another_operator_class(self) -> None:
        """A relation accepts a collect operator as its parent.

        pyright, which the continuous integration (CI) job type_check runs over ``system/``,
        also checks the call to ``set_parent``: the parent of an operator may be of any
        operator class, not only of the class of the child.
        """
        _, orders, books = self.create_data()
        # a relation without a parent, and a collect operator built over another relation:
        relation: Relation = Relation("orders", [vars(e) for e in orders])
        collect: Collect = Collect(Relation("books", [vars(e) for e in books]))
        self.assertIsNone(relation.parent)

        # attach the collect operator as the parent of the relation:
        relation.set_parent(collect)
        self.assertIs(relation.parent, collect)

    def test_semij(self):
        _, orders, books = self.create_data()
        result_tuples = [
            ("Echoes of Time", "Marie", 44.09),
            ("Shadows of Dawn", "Alan", 32.99),
            ("Beneath the Stars", "Ted", 78.21),
        ]
        rel_orders = Relation("orders", [vars(e) for e in orders])
        rel_books = Relation("books", [vars(e) for e in books])
        semi_join = SemiJ(rel_books, rel_orders, "title", "book_title")
        query = Collect(semi_join)
        query.interpret_open()
        self.assertListEqual(query.result, result_tuples)

    def test_interpret_close_propagates_to_leaves(self):
        """Closing a query closes each leaf relation below a join exactly once, without raising.

        Would fail if a leaf ``Relation.interpret_close`` raised, or if closing stopped reaching
        every leaf under an inner operator.
        """
        _, orders, books = self.create_data()
        rel_orders = Relation("orders", [vars(e) for e in orders])
        rel_books = Relation("books", [vars(e) for e in books])
        join = SHJ(rel_books, rel_orders, "title", "book_title")
        query = Collect(join)
        query.interpret_open()

        # wrap each leaf's interpret_close to record whether close reaches the leaves
        with (
            mock.patch.object(
                rel_orders, "interpret_close", wraps=rel_orders.interpret_close
            ) as orders_close,
            mock.patch.object(
                rel_books, "interpret_close", wraps=rel_books.interpret_close
            ) as books_close,
        ):
            # closing the query closes the leaf relations without raising:
            query.interpret_close()

        # close must reach BOTH leaves exactly once
        orders_close.assert_called_once()
        books_close.assert_called_once()

    def test_shj_build_and_probe_end_to_end(self):
        """``SHJ.interpret_open`` opens both inputs, the one it builds its hash table from and the one
        it probes with, and emits the joined rows.

        Would fail if the simple hash join opened only one child and thus produced an empty
        result.
        """
        _, orders, books = self.create_data()
        rel_orders = Relation("orders", [vars(e) for e in orders])
        rel_books = Relation("books", [vars(e) for e in books])
        join = SHJ(rel_books, rel_orders, "title", "book_title")
        query = Collect(join)
        query.interpret_open()

        # independently derive the expected join via a plain nested-loop join over the raw data;
        # SHJ probes orders against books and emits order_dict | book_dict, which Collect turns
        # into (person_name, book_title, title, author, price)
        expected = [
            (
                order.person_name,
                order.book_title,
                book.title,
                book.author,
                book.price,
            )
            for order in orders
            for book in books
            if order.book_title == book.title
        ]

        # a hash join does not guarantee output order, so compare order-insensitively
        self.assertCountEqual(query.result, expected)
        # the join opened its probe input, too, so the result is not empty:
        self.assertTrue(query.result)

    def _run_both(
        self,
        make_plan: Callable[[str], Collect],
        relations: dict[str, list[dict[str, Any]]],
    ) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]]]:
        """Run a plan once interpreted and once compiled over the same stored relations.

        :param make_plan: Builds a fresh plan whose scans read from the given directory.
        :param relations: The tuples of each relation, stored as ``<name>.pkl``.
        :return: The interpreted result and the compiled result.
        """
        with tempfile.TemporaryDirectory() as directory:
            # store each relation as a pickled list of dicts:
            for name, tuples in relations.items():
                with open(os.path.join(directory, f"{name}.pkl"), "wb") as f:
                    pickle.dump(tuples, f)

            # run a fresh plan with the interpreter:
            interpreted_plan: Collect = make_plan(directory)
            interpreted_plan.interpret_open()
            interpreted: list[tuple[Any, ...]] = interpreted_plan.result

            # compile another fresh plan and execute the generated code:
            code: str = make_plan(directory).compile()
            loc: dict[str, Any] = {"result": None}
            exec(code, {}, loc)  # pylint: disable=exec-used
            compiled: list[tuple[Any, ...]] = loc["result"]
        return interpreted, compiled

    def test_compiled_join_over_join_on_the_probe_side(self) -> None:
        """The compiled code of a join whose probe input is another join returns the same rows
        as the interpreter."""
        relations: dict[str, list[dict[str, Any]]] = {
            "a": [{"x": 1, "av": "a1"}, {"x": 2, "av": "a2"}],
            "b": [{"y": 1, "bv": "b1"}, {"y": 2, "bv": "b2"}],
            "c": [{"z": 1, "cv": "c1"}],
        }

        # C is the build side of the outer join, the join of A and B its probe side:
        def make_plan(directory: str) -> Collect:
            """Build the plan C join (A join B) over the relations in ``directory``."""
            inner: SHJ = SHJ(
                Scan(os.path.join(directory, "a.pkl")),
                Scan(os.path.join(directory, "b.pkl")),
                "x",
                "y",
            )
            return Collect(SHJ(Scan(os.path.join(directory, "c.pkl")), inner, "z", "x"))

        # each row is the probe tuple B|A followed by the build tuple C:
        interpreted, compiled = self._run_both(make_plan, relations)
        expected: list[tuple[Any, ...]] = [(1, "b1", 1, "a1", 1, "c1")]
        for mode, result in (("interpreted", interpreted), ("compiled", compiled)):
            with self.subTest(mode=mode):
                self.assertCountEqual(result, expected)

    def test_compiled_join_over_join_on_the_build_side(self) -> None:
        """The compiled code of a join whose build input is another join returns the same rows
        as the interpreter."""
        relations: dict[str, list[dict[str, Any]]] = {
            "a": [{"x": 1, "av": "a1"}, {"x": 2, "av": "a2"}],
            "b": [{"y": 1, "bv": "b1"}, {"y": 2, "bv": "b2"}],
            "c": [{"k": 1}, {"k": 2}, {"k": "a1"}],
        }

        # the join of A and B is the build side of the outer join, C its probe side:
        def make_plan(directory: str) -> Collect:
            """Build the plan (A join B) join C over the relations in ``directory``."""
            inner: SHJ = SHJ(
                Scan(os.path.join(directory, "a.pkl")),
                Scan(os.path.join(directory, "b.pkl")),
                "x",
                "y",
            )
            return Collect(
                SHJ(inner, Scan(os.path.join(directory, "c.pkl")), "av", "k")
            )

        # only k="a1" matches; each row is the probe tuple C followed by the build tuple B|A:
        interpreted, compiled = self._run_both(make_plan, relations)
        expected: list[tuple[Any, ...]] = [("a1", 1, "b1", 1, "a1")]
        for mode, result in (("interpreted", interpreted), ("compiled", compiled)):
            with self.subTest(mode=mode):
                self.assertCountEqual(result, expected)

    def test_compiled_nested_join_probes_with_its_own_tuple(self) -> None:
        """The outer join probes with the ``w`` of the inner join's output for every match of
        the inner join, in compiled code as in the interpreter.

        B and C share the column ``w``; in the output of the outer join its value comes from C,
        the build side. A has two rows that match B, so the inner join emits two tuples, and
        each of them must probe the outer hash table with B's ``w=10``.
        """
        relations: dict[str, list[dict[str, Any]]] = {
            "a": [{"x": 1, "av": "a1"}, {"x": 1, "av": "a2"}],
            "b": [{"y": 1, "w": 10}],
            "c": [{"z": 10, "w": 99}, {"z": 99, "w": 5}],
        }

        # C is the build side of the outer join, which probes with the column w:
        def make_plan(directory: str) -> Collect:
            """Build the plan C join (A join B) on z = w over the relations in ``directory``."""
            inner: SHJ = SHJ(
                Scan(os.path.join(directory, "a.pkl")),
                Scan(os.path.join(directory, "b.pkl")),
                "x",
                "y",
            )
            return Collect(SHJ(Scan(os.path.join(directory, "c.pkl")), inner, "z", "w"))

        # both rows of B|A join with C's first row only; w=99 is taken from C:
        interpreted, compiled = self._run_both(make_plan, relations)
        expected: list[tuple[Any, ...]] = [
            (1, 99, 1, "a1", 10),
            (1, 99, 1, "a2", 10),
        ]
        for mode, result in (("interpreted", interpreted), ("compiled", compiled)):
            with self.subTest(mode=mode):
                self.assertCountEqual(result, expected)

    def test_compiling_a_plan_twice_gives_the_same_code(self) -> None:
        """Compiling a plan with nested joins gives the same code each time, for the same plan
        object and for a fresh plan of the same shape."""

        def make_plan() -> Collect:
            """Build the plan C join (A join B); compiling does not read the files."""
            inner: SHJ = SHJ(Scan("a.pkl"), Scan("b.pkl"), "x", "y")
            return Collect(SHJ(Scan("c.pkl"), inner, "z", "x"))

        # compile one plan object twice:
        plan: Collect = make_plan()
        first: str = plan.compile()
        second: str = plan.compile()

        # compile a fresh plan of the same shape once:
        fresh: str = make_plan().compile()
        self.assertEqual(second, first)
        self.assertEqual(fresh, first)


if __name__ == "__main__":
    # only execute a specific test class
    unittest.main(argv=["ignored", "-v"], verbosity=2, exit=False)
