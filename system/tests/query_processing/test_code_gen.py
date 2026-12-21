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

import contextlib
import io
import itertools
import math
import os
import pickle
import tempfile
from pathlib import Path
from collections.abc import Callable
from typing import Any

from system.data_classes import *
import duckdb
from faker import Faker
import unittest
from unittest import mock

from decimal import Decimal

from system.query_processing.expressions import Column, Constant, Gt, Lt, Ne, Or
from system.query_processing.operators import (
    Scan,
    Filter,
    SHJ,
    Collect,
    Relation,
    SemiJ,
    AntiJ,
    JoinKey,
    Project,
    Sort,
    SortKey,
    GroupBy,
    Aggregate,
    LeftOuterJ,
    FullOuterJ,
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
            Lt(
                Column("price"),
                fake.pyfloat(min_value=0, max_value=100, right_digits=2),
            ),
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

    def test_compiled_join_on_columns_whose_names_contain_quotes_and_a_backslash(
        self,
    ) -> None:
        """The compiled code of a join runs and returns the rows of the interpreter even if the names of the join
        columns contain quotes and a backslash.

        As for the path of a scan, the double quote and the backslash are there because code that only escaped the
        single quote or used double quotes would still break on them.
        """
        # one name per side, each with a single quote; the probe side's also with a double quote and a backslash:
        build_key: str = "it's"
        probe_key: str = 'o\'k "x" \\n'
        relations: dict[str, list[dict[str, Any]]] = {
            "a": [{build_key: 1, "av": "a1"}, {build_key: 2, "av": "a2"}],
            "b": [{probe_key: 2, "bv": "b2"}, {probe_key: 3, "bv": "b3"}],
        }

        def make_plan(directory: str) -> Collect:
            """Build the plan A join B on the two quoted names over the relations in ``directory``."""
            return Collect(
                SHJ(
                    Scan(os.path.join(directory, "a.pkl")),
                    Scan(os.path.join(directory, "b.pkl")),
                    build_key,
                    probe_key,
                )
            )

        # only the key 2 matches; each row is the probe tuple B followed by the build tuple A:
        interpreted, compiled = self._run_both(make_plan, relations)
        expected: list[tuple[Any, ...]] = [(2, "b2", 2, "a2")]
        for mode, result in (("interpreted", interpreted), ("compiled", compiled)):
            with self.subTest(mode=mode):
                self.assertEqual(result, expected)

    def test_join_on_a_key_given_as_a_list_of_two_columns(self) -> None:
        """A join key given as a list of two names joins on both columns, in compiled code as in the
        interpreter, and the generated code builds the key as a tuple of both values, each passed through
        ``arithmetic.key_value``."""
        # the second build tuple matches the probe tuple on x only, the first on both x and y:
        relations: dict[str, list[dict[str, Any]]] = {
            "a": [{"x": 1, "y": 1, "av": "a11"}, {"x": 1, "y": 2, "av": "a12"}],
            "b": [{"u": 1, "v": 1, "bv": "b11"}],
        }

        def make_plan(directory: str) -> Collect:
            """Build the plan A join B on (x, y) = (u, v) over the relations in ``directory``."""
            return Collect(
                SHJ(
                    Scan(os.path.join(directory, "a.pkl")),
                    Scan(os.path.join(directory, "b.pkl")),
                    ["x", "y"],
                    ["u", "v"],
                )
            )

        # only a11 matches; each row is the probe tuple B followed by the build tuple A:
        interpreted, compiled = self._run_both(make_plan, relations)
        for mode, result in (("interpreted", interpreted), ("compiled", compiled)):
            with self.subTest(mode=mode):
                self.assertEqual(result, [(1, 1, "b11", 1, 1, "a11")])

        # build and probe compute the key as a tuple of the values of both columns:
        code: str = make_plan("data").compile()
        self.assertIn(
            "ht_1.setdefault((arithmetic.key_value(tup['x']), arithmetic.key_value(tup['y'])), list())",
            code,
        )
        self.assertIn(
            "ht_1.get((arithmetic.key_value(probe_1['u']), arithmetic.key_value(probe_1['v'])), list())",
            code,
        )

    def test_key_of_one_name_in_a_tuple_or_list_compiles_like_the_bare_name(
        self,
    ) -> None:
        """A key given as a tuple or a list of one name compiles into exactly the code of the bare name, which
        hashes by ``arithmetic.key_value(tup['x'])``, not by a tuple."""

        def make_plan(left: Any, right: Any) -> Collect:
            """Build the plan A join B on the given keys; compiling does not read the files."""
            return Collect(SHJ(Scan("a.pkl"), Scan("b.pkl"), left, right))

        # the bare names give the reference code, which hashes by the single values, not by tuples:
        reference: str = make_plan("x", "y").compile()
        self.assertIn(
            "ht_1.setdefault(arithmetic.key_value(tup['x']), list())", reference
        )
        self.assertIn("ht_1.get(arithmetic.key_value(probe_1['y']), list())", reference)

        # every form with one-element tuples or lists gives the same code, character for character:
        for left, right in (
            (("x",), ("y",)),
            (["x"], ["y"]),
            ("x", ("y",)),
            (["x"], "y"),
        ):
            with self.subTest(left=left, right=right):
                self.assertEqual(make_plan(left, right).compile(), reference)

    def test_compiled_join_on_a_composite_key_whose_names_contain_quotes_and_a_backslash(
        self,
    ) -> None:
        """The compiled code of a join on a key of two columns runs and returns the rows of the interpreter even if
        the names of the key columns contain quotes and a backslash."""
        # two key columns per side, with single and double quotes and a backslash in their names:
        build_keys: tuple[str, str] = ("it's", 'a "b"')
        probe_keys: tuple[str, str] = ("o'k \\n", "\\'")
        relations: dict[str, list[dict[str, Any]]] = {
            "a": [
                {build_keys[0]: 1, build_keys[1]: 1, "av": "a11"},
                {build_keys[0]: 1, build_keys[1]: 2, "av": "a12"},
            ],
            "b": [
                {probe_keys[0]: 1, probe_keys[1]: 2, "bv": "b12"},
                {probe_keys[0]: 2, probe_keys[1]: 1, "bv": "b21"},
            ],
        }

        def make_plan(directory: str) -> Collect:
            """Build the plan A join B on the two quoted keys over the relations in ``directory``."""
            return Collect(
                SHJ(
                    Scan(os.path.join(directory, "a.pkl")),
                    Scan(os.path.join(directory, "b.pkl")),
                    build_keys,
                    probe_keys,
                )
            )

        # only (1, 2) matches; each row is the probe tuple B followed by the build tuple A:
        interpreted, compiled = self._run_both(make_plan, relations)
        expected: list[tuple[Any, ...]] = [(1, 2, "b12", 1, 2, "a12")]
        for mode, result in (("interpreted", interpreted), ("compiled", compiled)):
            with self.subTest(mode=mode):
                self.assertEqual(result, expected)

    def test_dump_of_joins_on_keys_of_one_and_of_two_columns(self) -> None:
        """``dump`` prints the join condition of a key of one column as before and that of a key of
        two columns as the pairs of columns in order, joined by ``AND``."""
        plan: Collect = Collect(
            SHJ(
                Scan("c.pkl"),
                SHJ(Scan("a.pkl"), Scan("b.pkl"), ("x", "y"), ("u", "v")),
                "z",
                "x",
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
                "  SHJ on `z=x`",
                "    Scan(c.pkl)",
                "    SHJ on `x=u AND y=v`",
                "      Scan(a.pkl)",
                "      Scan(b.pkl)",
            ],
        )

    def test_left_outer_join_keeps_every_left_tuple_and_pads_it_with_none(self) -> None:
        """A left tuple is pushed once per matching right tuple, merged with it, and once with ``None`` for every right
        column if nothing matches; right tuples without a partner are dropped. Both modes give the same rows.
        """
        relations: dict[str, list[dict[str, Any]]] = {
            "c": [{"c_id": 1, "c_name": "Ada"}, {"c_id": 2, "c_name": "Bob"}],
            "o": [
                {"o_id": 10, "o_c": 1},
                {"o_id": 11, "o_c": 1},
                {"o_id": 12, "o_c": 9},
            ],
        }

        def make_plan(directory: str) -> Collect:
            """Build c LEFT OUTER JOIN o ON c_id = o_c over the relations in ``directory``."""
            return Collect(
                LeftOuterJ(
                    Scan(os.path.join(directory, "c.pkl")),
                    Scan(os.path.join(directory, "o.pkl")),
                    "c_id",
                    "o_c",
                    ["o_id", "o_c"],
                )
            )

        # Ada has two orders, Bob none; the order of customer 9 has no partner:
        interpreted, compiled = self._run_both(make_plan, relations)
        expected: list[tuple[Any, ...]] = [
            (1, "Ada", 10, 1),
            (1, "Ada", 11, 1),
            (2, "Bob", None, None),
        ]
        for mode, result in (("interpreted", interpreted), ("compiled", compiled)):
            with self.subTest(mode=mode):
                self.assertCountEqual(result, expected)

    def test_left_outer_join_over_an_empty_right_input_pads_every_left_tuple(
        self,
    ) -> None:
        """Without any right tuple, every left tuple is pushed once with ``None`` for every right attribute."""
        relations: dict[str, list[dict[str, Any]]] = {
            "c": [{"c_id": 1}, {"c_id": 2}],
            "o": [],
        }

        def make_plan(directory: str) -> Collect:
            """Build c LEFT OUTER JOIN o, whose right input is empty."""
            return Collect(
                LeftOuterJ(
                    Scan(os.path.join(directory, "c.pkl")),
                    Scan(os.path.join(directory, "o.pkl")),
                    "c_id",
                    "o_c",
                    ["o_id", "o_c"],
                )
            )

        # both customers come with two Nones:
        interpreted, compiled = self._run_both(make_plan, relations)
        for mode, result in (("interpreted", interpreted), ("compiled", compiled)):
            with self.subTest(mode=mode):
                self.assertCountEqual(result, [(1, None, None), (2, None, None)])

    def test_left_outer_join_over_an_empty_left_input_pushes_nothing(self) -> None:
        """Without any left tuple, nothing is pushed, whatever the right input holds."""
        relations: dict[str, list[dict[str, Any]]] = {
            "c": [],
            "o": [{"o_id": 10, "o_c": 1}],
        }

        def make_plan(directory: str) -> Collect:
            """Build c LEFT OUTER JOIN o, whose left input is empty."""
            return Collect(
                LeftOuterJ(
                    Scan(os.path.join(directory, "c.pkl")),
                    Scan(os.path.join(directory, "o.pkl")),
                    "c_id",
                    "o_c",
                    ["o_id", "o_c"],
                )
            )

        # no row in either mode:
        interpreted, compiled = self._run_both(make_plan, relations)
        self.assertEqual((interpreted, compiled), ([], []))

    def test_left_outer_join_matches_no_none_key(self) -> None:
        """``None`` in a key matches nothing, not even ``None``, as NULL in DuckDB: a right tuple with ``None`` in a
        key column is never joined, and a left tuple with ``None`` in its key is padded. NaN matches NaN.
        """
        relations: dict[str, list[dict[str, Any]]] = {
            "a": [
                {"ax": None, "ay": 1},
                {"ax": 1, "ay": None},
                {"ax": 1, "ay": 1},
                {"ax": math.nan, "ay": 2},
            ],
            "r": [
                {"rx": None, "ry": 1},
                {"rx": 1, "ry": None},
                {"rx": 1, "ry": 1},
                {"rx": math.nan, "ry": 2},
            ],
        }

        def make_plan(directory: str) -> Collect:
            """Build a LEFT OUTER JOIN r on the key (ax, ay) = (rx, ry)."""
            return Collect(
                LeftOuterJ(
                    Scan(os.path.join(directory, "a.pkl")),
                    Scan(os.path.join(directory, "r.pkl")),
                    ("ax", "ay"),
                    ("rx", "ry"),
                    ["rx", "ry"],
                )
            )

        # only (1, 1) and (NaN, 2) match; the tuples with None are padded:
        interpreted, compiled = self._run_both(make_plan, relations)
        for mode, result in (("interpreted", interpreted), ("compiled", compiled)):
            with self.subTest(mode=mode):
                self.assertEqual(len(result), 4)
                self.assertIn((None, 1, None, None), result)
                self.assertIn((1, None, None, None), result)
                self.assertIn((1, 1, 1, 1), result)
                # NaN is unequal to itself, so its row is checked by its parts:
                (nan_row,) = [row for row in result if row[1] == 2]
                self.assertTrue(math.isnan(nan_row[0]) and math.isnan(nan_row[2]))
                self.assertEqual(nan_row[3], 2)

    def test_left_outer_join_over_a_padded_row_and_a_key_of_two_columns(
        self,
    ) -> None:
        """A second left outer join whose key reads a column padded by the first finds no match there and pads
        again; its key of two columns reads both earlier inputs."""
        relations: dict[str, list[dict[str, Any]]] = {
            "a": [{"a_id": 1, "a_k": 5}, {"a_id": 2, "a_k": 6}],
            "r": [{"r_a": 1, "r_k": 7}],
            "s": [{"s_k": 5, "s_r": 7, "s_v": "x"}, {"s_k": 6, "s_r": 7, "s_v": "y"}],
        }

        def make_plan(directory: str) -> Collect:
            """Build (a LEFT OUTER JOIN r ON a_id = r_a) LEFT OUTER JOIN s ON (a_k, r_k) = (s_k, s_r)."""
            first: LeftOuterJ = LeftOuterJ(
                Scan(os.path.join(directory, "a.pkl")),
                Scan(os.path.join(directory, "r.pkl")),
                "a_id",
                "r_a",
                ["r_a", "r_k"],
            )
            return Collect(
                LeftOuterJ(
                    first,
                    Scan(os.path.join(directory, "s.pkl")),
                    ("a_k", "r_k"),
                    ("s_k", "s_r"),
                    ["s_k", "s_r", "s_v"],
                )
            )

        # a_id 1 matches r and then s on (5, 7); a_id 2 has no r, so r_k is None and s finds no match:
        interpreted, compiled = self._run_both(make_plan, relations)
        expected: list[tuple[Any, ...]] = [
            (1, 5, 1, 7, 5, 7, "x"),
            (2, 6, None, None, None, None, None),
        ]
        for mode, result in (("interpreted", interpreted), ("compiled", compiled)):
            with self.subTest(mode=mode):
                self.assertCountEqual(result, expected)

        # the compiled code skips a build key with None and probes with the padding as the default:
        code: str = make_plan("data").compile()
        self.assertIn("if tup['s_k'] is not None and tup['s_r'] is not None:", code)
        self.assertIn("padding_1 = {'s_k': None, 's_r': None, 's_v': None}", code)
        self.assertIn(
            "for tup2 in ht_1.get((arithmetic.key_value(probe_1['a_k']), "
            "arithmetic.key_value(probe_1['r_k'])), [padding_1]):",
            code,
        )

    def test_left_outer_join_checks_its_keys_and_dumps_its_condition(self) -> None:
        """The key columns of the right side must be right attributes, the keys must have the same length, the right
        attributes are a list or tuple of distinct strs, and ``dump`` prints the condition with the left (kept) input
        first."""
        # a right key column that is no right attribute, keys of different lengths, a repeated right attribute:
        with self.assertRaises(ValueError):
            LeftOuterJ(Scan("a.pkl"), Scan("b.pkl"), "x", "y", ["z"])
        with self.assertRaises(ValueError):
            LeftOuterJ(Scan("a.pkl"), Scan("b.pkl"), ("x", "w"), "y", ["y"])
        with self.assertRaises(ValueError):
            LeftOuterJ(Scan("a.pkl"), Scan("b.pkl"), "x", "y", ["y", "y"])

        # right attributes as a str, which is a sequence of its characters, or with a name that is no str:
        wrong: Any
        for wrong in ("yz", ["y", 1]):
            with self.subTest(right_attributes=wrong):
                with self.assertRaises(TypeError):
                    LeftOuterJ(Scan("a.pkl"), Scan("b.pkl"), "x", "y", wrong)

        # capture what dump prints:
        output: io.StringIO = io.StringIO()
        with contextlib.redirect_stdout(output):
            Collect(LeftOuterJ(Scan("a.pkl"), Scan("b.pkl"), "x", "y", ["y"])).dump()
        self.assertListEqual(
            output.getvalue().splitlines(),
            ["Collect", "  LeftOuterJ on `x=y`", "    Scan(a.pkl)", "    Scan(b.pkl)"],
        )

    def test_full_outer_join_keeps_the_tuples_without_a_match_of_both_sides(
        self,
    ) -> None:
        """A full outer join pushes what a left outer join pushes and, after the left input, every right tuple without
        a partner once, with ``None`` for every left column; on either side an input may be empty. Both modes give the
        same rows."""
        relations: dict[str, list[dict[str, Any]]] = {
            "c": [{"c_id": 1, "c_name": "Ada"}, {"c_id": 2, "c_name": "Bob"}],
            "o": [
                {"o_id": 10, "o_c": 1},
                {"o_id": 11, "o_c": 1},
                {"o_id": 12, "o_c": 9},
                {"o_id": 13, "o_c": 9},
            ],
            "empty": [],
        }

        def make_plan(directory: str, left: str = "c", right: str = "o") -> Collect:
            """Build ``left`` FULL OUTER JOIN ``right`` ON c_id = o_c over the relations in ``directory``."""
            return Collect(
                FullOuterJ(
                    Scan(os.path.join(directory, f"{left}.pkl")),
                    Scan(os.path.join(directory, f"{right}.pkl")),
                    "c_id",
                    "o_c",
                    ["c_id", "c_name"],
                    ["o_id", "o_c"],
                )
            )

        # Ada has two orders, Bob none; the two orders of customer 9 have no partner; one empty input pads the other:
        cases: list[tuple[str, str, list[tuple[Any, ...]]]] = [
            (
                "c",
                "o",
                [
                    (1, "Ada", 10, 1),
                    (1, "Ada", 11, 1),
                    (2, "Bob", None, None),
                    (None, None, 12, 9),
                    (None, None, 13, 9),
                ],
            ),
            ("c", "empty", [(1, "Ada", None, None), (2, "Bob", None, None)]),
            (
                "empty",
                "o",
                [
                    (None, None, 10, 1),
                    (None, None, 11, 1),
                    (None, None, 12, 9),
                    (None, None, 13, 9),
                ],
            ),
            ("empty", "empty", []),
        ]
        for left, right, expected in cases:
            with self.subTest(left=left, right=right):
                interpreted, compiled = self._run_both(
                    lambda directory, l=left, r=right: make_plan(directory, l, r),
                    relations,
                )
                for mode, result in (
                    ("interpreted", interpreted),
                    ("compiled", compiled),
                ):
                    with self.subTest(mode=mode):
                        self.assertCountEqual(result, expected)

    def test_full_outer_join_matches_no_none_key_and_keeps_both_tuples(self) -> None:
        """``None`` in a key matches nothing, not even ``None``: a left tuple with ``None`` in its key is pushed with
        ``None`` for the right columns, a right tuple with ``None`` in its key once with ``None`` for the left columns.
        NaN matches NaN."""
        relations: dict[str, list[dict[str, Any]]] = {
            "a": [
                {"ax": None, "ay": 1},
                {"ax": 1, "ay": 1},
                {"ax": math.nan, "ay": 2},
            ],
            "r": [
                {"rx": None, "ry": 1},
                {"rx": 1, "ry": None},
                {"rx": 1, "ry": 1},
                {"rx": math.nan, "ry": 2},
            ],
        }

        def make_plan(directory: str) -> Collect:
            """Build a FULL OUTER JOIN r on the key (ax, ay) = (rx, ry)."""
            return Collect(
                FullOuterJ(
                    Scan(os.path.join(directory, "a.pkl")),
                    Scan(os.path.join(directory, "r.pkl")),
                    ("ax", "ay"),
                    ("rx", "ry"),
                    ["ax", "ay"],
                    ["rx", "ry"],
                )
            )

        # (1, 1) and (NaN, 2) match; each tuple with None comes once, padded, also (None, 1) on both sides:
        interpreted, compiled = self._run_both(make_plan, relations)
        for mode, result in (("interpreted", interpreted), ("compiled", compiled)):
            with self.subTest(mode=mode):
                self.assertEqual(len(result), 5)
                self.assertIn((None, 1, None, None), result)
                self.assertIn((None, None, None, 1), result)
                self.assertIn((None, None, 1, None), result)
                self.assertIn((1, 1, 1, 1), result)
                # NaN is unequal to itself, so its row is checked by its parts:
                (nan_row,) = [row for row in result if row[1] == 2]
                self.assertTrue(math.isnan(nan_row[0]) and math.isnan(nan_row[2]))
                self.assertEqual(nan_row[3], 2)

    def test_full_outer_join_nested_in_a_left_outer_join_names_its_variables_apart(
        self,
    ) -> None:
        """A full outer join as the left input of a left outer join: the padded right tuples of the inner join probe
        the outer one, too, and each join has variables of its own in the generated code.
        """
        relations: dict[str, list[dict[str, Any]]] = {
            "a": [{"a_id": 1}, {"a_id": 2}],
            "r": [{"r_a": 1, "r_k": 5}, {"r_a": 3, "r_k": 6}],
            "s": [{"s_k": 6, "s_v": "x"}],
        }

        def make_plan(directory: str) -> Collect:
            """Build (a FULL OUTER JOIN r ON a_id = r_a) LEFT OUTER JOIN s ON r_k = s_k."""
            return Collect(
                LeftOuterJ(
                    FullOuterJ(
                        Scan(os.path.join(directory, "a.pkl")),
                        Scan(os.path.join(directory, "r.pkl")),
                        "a_id",
                        "r_a",
                        ["a_id"],
                        ["r_a", "r_k"],
                    ),
                    Scan(os.path.join(directory, "s.pkl")),
                    "r_k",
                    "s_k",
                    ["s_k", "s_v"],
                )
            )

        # only the unmatched r tuple (3, 6), padded on the left, finds a partner in s:
        interpreted, compiled = self._run_both(make_plan, relations)
        expected: list[tuple[Any, ...]] = [
            (1, 1, 5, None, None),
            (2, None, None, None, None),
            (None, 3, 6, 6, "x"),
        ]
        for mode, result in (("interpreted", interpreted), ("compiled", compiled)):
            with self.subTest(mode=mode):
                self.assertCountEqual(result, expected)

        # the outer join draws number 1, the full outer join number 2, whose final loop pads with its left padding:
        code: str = make_plan("data").compile()
        self.assertIn("unmatched_2 = dict(ht_2)", code)
        self.assertIn(
            "unmatched_2.pop(arithmetic.key_value(probe_2['a_id']), None)", code
        )
        self.assertIn("left_padding_2 = {'a_id': None}", code)
        self.assertIn("for tup2 in rest_2:", code)
        self.assertNotIn("rest_1", code)

    def test_full_outer_join_checks_its_attributes_and_dumps_its_condition(
        self,
    ) -> None:
        """The key columns of each side must be attributes of that side, the attributes of the two sides are distinct,
        the left attributes are a list or tuple of distinct strs, and ``dump`` prints the condition.
        """
        # a left key column that is no left attribute, a repeated left attribute, an attribute of both sides:
        for left_attributes in (["z"], ["x", "x"], ["x", "y"]):
            with self.subTest(left_attributes=left_attributes):
                with self.assertRaises(ValueError):
                    FullOuterJ(
                        Scan("a.pkl"), Scan("b.pkl"), "x", "y", left_attributes, ["y"]
                    )

        # left attributes as a str, which is a sequence of its characters, or with a name that is no str:
        wrong: Any
        for wrong in ("xz", ["x", 1]):
            with self.subTest(left_attributes=wrong):
                with self.assertRaises(TypeError):
                    FullOuterJ(Scan("a.pkl"), Scan("b.pkl"), "x", "y", wrong, ["y"])

        # capture what dump prints:
        output: io.StringIO = io.StringIO()
        with contextlib.redirect_stdout(output):
            Collect(
                FullOuterJ(Scan("a.pkl"), Scan("b.pkl"), "x", "y", ["x"], ["y"])
            ).dump()
        self.assertListEqual(
            output.getvalue().splitlines(),
            ["Collect", "  FullOuterJ on `x=y`", "    Scan(a.pkl)", "    Scan(b.pkl)"],
        )

    def test_semi_and_anti_join_on_keys_of_one_and_of_two_columns(self) -> None:
        """A semi-join pushes each left tuple with a match once and unchanged, however many right tuples match, and
        an anti-join each left tuple without a match, on keys of one and of two columns, in both modes; either side
        may be empty, and names with quotes and a backslash compile."""
        # two key columns per side, the left ones with quotes and a backslash in their names:
        left_keys: tuple[str, str] = ("it's", 'a "b\\n"')
        relations: dict[str, list[dict[str, Any]]] = {
            "a": [
                {left_keys[0]: 1, left_keys[1]: 1, "av": "a11"},
                {left_keys[0]: 1, left_keys[1]: 2, "av": "a12"},
                {left_keys[0]: 2, left_keys[1]: 2, "av": "a22"},
            ],
            # (1, 2) twice, (1, 3) once; no tuple of b matches a22 on the first column:
            "b": [
                {"u": 1, "v": 2},
                {"u": 1, "v": 2},
                {"u": 1, "v": 3},
            ],
            "empty": [],
        }
        # per case: the join, its keys, the left and the right relation and the values av of the left tuples it pushes:
        cases: list[
            tuple[type[SemiJ] | type[AntiJ], JoinKey, JoinKey, str, str, list[str]]
        ] = [
            (SemiJ, left_keys[0], "u", "a", "b", ["a11", "a12"]),
            (AntiJ, left_keys[0], "u", "a", "b", ["a22"]),
            (SemiJ, left_keys, ("u", "v"), "a", "b", ["a12"]),
            (AntiJ, left_keys, ["u", "v"], "a", "b", ["a11", "a22"]),
            (SemiJ, left_keys[0], "u", "a", "empty", []),
            (AntiJ, left_keys[0], "u", "a", "empty", ["a11", "a12", "a22"]),
            (SemiJ, "u", left_keys[0], "empty", "a", []),
            (AntiJ, "u", left_keys[0], "empty", "a", []),
        ]
        for join, left_key, right_key, left, right, values in cases:

            def make_plan(
                directory: str,
                join: type[SemiJ] | type[AntiJ] = join,
                left_key: JoinKey = left_key,
                right_key: JoinKey = right_key,
                left: str = left,
                right: str = right,
            ) -> Collect:
                """Build the plan join(left, right) over the relations in ``directory``."""
                return Collect(
                    join(
                        Scan(os.path.join(directory, f"{left}.pkl")),
                        Scan(os.path.join(directory, f"{right}.pkl")),
                        left_key,
                        right_key,
                    )
                )

            # both modes push the left tuples, unchanged and in their order:
            interpreted, compiled = self._run_both(make_plan, relations)
            for mode, result in (("interpreted", interpreted), ("compiled", compiled)):
                with self.subTest(
                    join.__name__, key=left_key, left=left, right=right, mode=mode
                ):
                    self.assertEqual([row[2] for row in result], values)
                    self.assertTrue(all(len(row) == 3 for row in result))

    def test_semi_and_anti_joins_nested_in_each_other(self) -> None:
        """A semi-join whose left side is an anti-join and whose right side is a semi-join compiles with a set of keys
        per join and gives the rows of the interpreter."""
        relations: dict[str, list[dict[str, Any]]] = {
            "a": [{"x": x} for x in range(6)],
            "b": [{"y": 0}, {"y": 1}],
            "c": [{"z": 2}, {"z": 3}, {"z": 4}],
            "d": [{"w": 3}, {"w": 4}, {"w": 5}],
        }

        def make_plan(directory: str) -> Collect:
            """Build the plan semi(anti(A, B), semi(C, D)) over the relations in ``directory``."""

            def scan(name: str) -> Scan:
                """The scan of one relation in ``directory``."""
                return Scan(os.path.join(directory, f"{name}.pkl"))

            return Collect(
                SemiJ(
                    AntiJ(scan("a"), scan("b"), "x", "y"),
                    SemiJ(scan("c"), scan("d"), "z", "w"),
                    "x",
                    "z",
                )
            )

        # the code holds a set of keys per join, numbered from the root down:
        code: str = make_plan("unused").compile()
        for number in (1, 2, 3):
            self.assertIn(f"keys_{number} = set()", code)

        # A without 0 and 1 (anti-join with B), restricted to 3 and 4 (C semi-joined with D):
        interpreted, compiled = self._run_both(make_plan, relations)
        self.assertEqual(interpreted, [(3,), (4,)])
        self.assertEqual(compiled, interpreted)

    def test_dump_of_semi_and_anti_joins(self) -> None:
        """``dump`` prints a semi-join and an anti-join with the pairs of their key columns, the left child first."""
        plan: Collect = Collect(
            AntiJ(
                SemiJ(Scan("a.pkl"), Scan("b.pkl"), "x", "u"),
                Scan("c.pkl"),
                ("x", "y"),
                ("v", "w"),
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
                "  AntiJ on `x=v AND y=w`",
                "    SemiJ on `x=u`",
                "      Scan(a.pkl)",
                "      Scan(b.pkl)",
                "    Scan(c.pkl)",
            ],
        )

    def test_semi_and_anti_joins_with_a_residual(self) -> None:
        """With a residual, a left tuple matches only a right tuple of equal key for which the residual on their merge
        is true: the semi-join pushes it once if one does, the anti-join if none does, in both modes; a residual that
        reads only the left tuple decides for every right tuple of equal key alike."""
        relations: dict[str, list[dict[str, Any]]] = {
            # key k, the left value s, the right value t:
            "a": [
                {"k": 1, "s": 10, "av": "a1"},
                {"k": 2, "s": 20, "av": "a2"},
                {"k": 3, "s": 30, "av": "a3"},
                {"k": 4, "s": 40, "av": "a4"},
            ],
            # k = 1: one right tuple with t = s, one with t <> s; k = 2: only t = s, twice; k = 3: only t <> s; no 4:
            "b": [
                {"k2": 1, "t": 10},
                {"k2": 1, "t": 11},
                {"k2": 2, "t": 20},
                {"k2": 2, "t": 20},
                {"k2": 3, "t": 31},
            ],
        }
        # per case: the join, its residual and the values av of the left tuples it pushes:
        cases: list[tuple[type[SemiJ] | type[AntiJ], Any, list[str]]] = [
            (SemiJ, Ne(Column("s"), Column("t")), ["a1", "a3"]),
            (AntiJ, Ne(Column("s"), Column("t")), ["a2", "a4"]),
            # an OR over both tuples and a Decimal constant, whose import the compiled code needs:
            (
                SemiJ,
                Or(
                    Lt(Column("t"), Column("s")),
                    Gt(Column("t"), Constant(Decimal("30.5"))),
                ),
                ["a3"],
            ),
            # a residual over the left tuple only: true for a3 and a4, but a4 has no right tuple of equal key:
            (SemiJ, Gt(Column("s"), Constant(25)), ["a3"]),
            (AntiJ, Gt(Column("s"), Constant(25)), ["a1", "a2", "a4"]),
        ]
        for join, residual, values in cases:

            def make_plan(
                directory: str,
                join: type[SemiJ] | type[AntiJ] = join,
                residual: Any = residual,
            ) -> Collect:
                """Build the plan join(a, b) with the residual over the relations in ``directory``."""
                return Collect(
                    join(
                        Scan(os.path.join(directory, "a.pkl")),
                        Scan(os.path.join(directory, "b.pkl")),
                        "k",
                        "k2",
                        residual,
                    )
                )

            # both modes push the left tuples, unchanged and in their order:
            interpreted, compiled = self._run_both(make_plan, relations)
            for mode, result in (("interpreted", interpreted), ("compiled", compiled)):
                with self.subTest(join.__name__, residual=str(residual), mode=mode):
                    self.assertEqual([row[2] for row in result], values)
                    self.assertTrue(all(len(row) == 3 for row in result))

    def test_semi_joins_with_residuals_nested_in_each_other(self) -> None:
        """An anti-join with a residual whose left side is a semi-join with a residual compiles with a hash table and a
        probe tuple per join and gives the rows of the interpreter; the parent sees the left tuple, not a merge.
        """
        relations: dict[str, list[dict[str, Any]]] = {
            "a": [{"x": x, "s": x % 2} for x in range(6)],
            "b": [{"y": y, "t": 0} for y in range(6)],
            "c": [{"z": 1, "u": 1}, {"z": 5, "u": 0}],
        }

        def make_plan(directory: str) -> Collect:
            """Build the plan anti(semi(A, B), C) over the relations in ``directory``."""

            def scan(name: str) -> Scan:
                """The scan of one relation in ``directory``."""
                return Scan(os.path.join(directory, f"{name}.pkl"))

            return Collect(
                AntiJ(
                    SemiJ(scan("a"), scan("b"), "x", "y", Ne(Column("s"), Column("t"))),
                    scan("c"),
                    "x",
                    "z",
                    Ne(Column("s"), Column("u")),
                )
            )

        # the code holds a hash table and a probe tuple per join, numbered from the root down:
        code: str = make_plan("unused").compile()
        for number in (1, 2):
            self.assertIn(f"ht_{number} = dict()", code)
            self.assertIn(f"probe_{number} = tup", code)

        # A with an odd s (semi-join with B, whose t is 0), without 5, whose s differs from u of C; 1 stays, as its s
        # equals u, and 3 has no z in C:
        interpreted, compiled = self._run_both(make_plan, relations)
        self.assertEqual(interpreted, [(1, 1), (3, 1)])
        self.assertEqual(compiled, interpreted)

    def test_dump_of_a_semi_join_with_a_residual(self) -> None:
        """``dump`` prints the residual after the pairs of the key columns."""
        plan: Collect = Collect(
            SemiJ(Scan("a.pkl"), Scan("b.pkl"), "x", "u", Ne(Column("y"), Column("v")))
        )

        # capture what dump prints:
        output: io.StringIO = io.StringIO()
        with contextlib.redirect_stdout(output):
            plan.dump()
        self.assertEqual(
            output.getvalue().splitlines()[1], "  SemiJ on `x=u AND y <> v`"
        )

    def test_semi_and_anti_joins_check_their_keys(self) -> None:
        """A semi-join and an anti-join refuse keys as the hash join does: no column, or different numbers of
        columns."""
        for join in (SemiJ, AntiJ):
            with self.subTest(join.__name__):
                with self.assertRaisesRegex(ValueError, "has no column"):
                    join(Scan("a.pkl"), Scan("b.pkl"), [], "u")
                with self.assertRaisesRegex(ValueError, "same number"):
                    join(Scan("a.pkl"), Scan("b.pkl"), ("x", "y"), "u")
                with self.assertRaisesRegex(TypeError, "must be a str"):
                    join(Scan("a.pkl"), Scan("b.pkl"), [1], "u")  # type: ignore[list-item]
                with self.assertRaisesRegex(TypeError, "a residual is a Predicate"):
                    join(Scan("a.pkl"), Scan("b.pkl"), "x", "u", "x <> u")  # type: ignore[arg-type]

    @staticmethod
    def _books() -> list[dict[str, Any]]:
        """Return a small hand-made relation of books with a tie on the author."""
        return [
            {"title": "Dune", "author": "Herbert", "price": 12},
            {"title": "Emma", "author": "Austen", "price": 8},
            {"title": "Persuasion", "author": "Austen", "price": 15},
            {"title": "Ubik", "author": "Dick", "price": 10},
        ]

    @staticmethod
    def _sort_plan(relation: str, keys: list[SortKey]) -> Callable[[str], Collect]:
        """Return a builder for the plan sort(keys) over one stored relation.

        :param relation: The name of the relation, stored as ``<relation>.pkl``.
        :param keys: The keys to sort by, the most significant first.
        :return: A function building the plan over the relation in a given directory.
        """

        def build(directory: str) -> Collect:
            """Build the plan sort(keys) over the relation in ``directory``."""
            return Collect(Sort(Scan(os.path.join(directory, f"{relation}.pkl")), keys))

        return build

    def test_project_keeps_the_given_attributes_in_the_given_order(self) -> None:
        """Project pushes tuples with only the given attributes, in the given order, and keeps
        duplicate output rows, in compiled code as in the interpreter."""
        relations: dict[str, list[dict[str, Any]]] = {
            "books": [
                {"title": "Emma", "author": "Austen", "price": 8},
                {"title": "Ubik", "author": "Dick", "price": 10},
                {"title": "Emma", "author": "Austen", "price": 9},
            ]
        }

        # keep author before title, drop price:
        def make_plan(directory: str) -> Collect:
            """Build the plan project(author, title) over the books in ``directory``."""
            return Collect(
                Project(Scan(os.path.join(directory, "books.pkl")), ["author", "title"])
            )

        # the first and the last book differ only in price, so their projections are kept twice:
        interpreted, compiled = self._run_both(make_plan, relations)
        expected: list[tuple[Any, ...]] = [
            ("Austen", "Emma"),
            ("Dick", "Ubik"),
            ("Austen", "Emma"),
        ]
        for mode, result in (("interpreted", interpreted), ("compiled", compiled)):
            with self.subTest(mode=mode):
                self.assertListEqual(result, expected)

    def test_sort_by_one_key_ascending_and_descending(self) -> None:
        """Sort orders the tuples by one key from the smallest to the largest value, or the other
        way round with a descending key, in compiled code as in the interpreter."""
        relations: dict[str, list[dict[str, Any]]] = {"books": self._books()}

        # the expected titles from the cheapest to the most expensive book:
        ascending: list[str] = ["Emma", "Ubik", "Dune", "Persuasion"]
        for descending, titles in ((False, ascending), (True, ascending[::-1])):
            interpreted, compiled = self._run_both(
                self._sort_plan("books", [SortKey("price", descending=descending)]),
                relations,
            )
            for mode, result in (("interpreted", interpreted), ("compiled", compiled)):
                with self.subTest(descending=descending, mode=mode):
                    self.assertListEqual([row[0] for row in result], titles)

    def test_sort_by_two_keys_with_mixed_directions(self) -> None:
        """Sort orders by the first key and breaks its ties by the second key, each in its own
        direction, in compiled code as in the interpreter."""
        relations: dict[str, list[dict[str, Any]]] = {"books": self._books()}

        # author ascending, and within the tie on Austen price descending:
        def make_plan(directory: str) -> Collect:
            """Build the plan sort(author ASC, price DESC) over the books in ``directory``."""
            return Collect(
                Sort(
                    Scan(os.path.join(directory, "books.pkl")),
                    [SortKey("author"), SortKey("price", descending=True)],
                )
            )

        # Persuasion (15) comes before Emma (8), both by Austen:
        interpreted, compiled = self._run_both(make_plan, relations)
        expected: list[tuple[Any, ...]] = [
            ("Persuasion", "Austen", 15),
            ("Emma", "Austen", 8),
            ("Ubik", "Dick", 10),
            ("Dune", "Herbert", 12),
        ]
        for mode, result in (("interpreted", interpreted), ("compiled", compiled)):
            with self.subTest(mode=mode):
                self.assertListEqual(result, expected)

    def test_project_over_sort(self) -> None:
        """A projection over a sort keeps the sorted order and only the projected attributes,
        in compiled code as in the interpreter."""
        relations: dict[str, list[dict[str, Any]]] = {"books": self._books()}

        # sort by price descending, then keep only title and price:
        def make_plan(directory: str) -> Collect:
            """Build the plan project(title, price)(sort(price DESC)) over the books in ``directory``."""
            ordered: Sort = Sort(
                Scan(os.path.join(directory, "books.pkl")),
                [SortKey("price", descending=True)],
            )
            return Collect(Project(ordered, ["title", "price"]))

        # the most expensive book first, without the author:
        interpreted, compiled = self._run_both(make_plan, relations)
        expected: list[tuple[Any, ...]] = [
            ("Persuasion", 15),
            ("Dune", 12),
            ("Ubik", 10),
            ("Emma", 8),
        ]
        for mode, result in (("interpreted", interpreted), ("compiled", compiled)):
            with self.subTest(mode=mode):
                self.assertListEqual(result, expected)

    def test_sort_puts_none_last_in_both_directions(self) -> None:
        """Sort puts ``None`` last, when sorting ascending and when sorting descending, as DuckDB does,
        in compiled code as in the interpreter.
        """
        relations: dict[str, list[dict[str, Any]]] = {
            "books": [
                {"title": "Dune", "price": 12},
                {"title": "Draft", "price": None},
                {"title": "Emma", "price": 8},
            ]
        }

        # the book without a price is at the end in both directions:
        expected: dict[bool, list[str]] = {
            False: ["Emma", "Dune", "Draft"],
            True: ["Dune", "Emma", "Draft"],
        }
        for descending, titles in expected.items():
            interpreted, compiled = self._run_both(
                self._sort_plan("books", [SortKey("price", descending=descending)]),
                relations,
            )
            for mode, result in (("interpreted", interpreted), ("compiled", compiled)):
                with self.subTest(descending=descending, mode=mode):
                    self.assertListEqual([row[0] for row in result], titles)

    def test_sort_puts_nan_after_every_number_as_duckdb(self) -> None:
        """Sort treats a NaN as larger than every number, ``inf`` included, and two NaNs as equal, as DuckDB does,
        and puts ``None`` last in both directions. Both modes give DuckDB's order.
        """
        prices: list[float | None] = [
            math.nan,
            1.0,
            math.inf,
            None,
            -math.inf,
            math.nan,
            0.5,
        ]
        relations: dict[str, list[dict[str, Any]]] = {
            "books": [{"seq": i, "price": price} for i, price in enumerate(prices)]
        }
        values: str = ", ".join(
            f"({i}, {'NULL' if price is None else repr(str(price)) + '::DOUBLE'})"
            for i, price in enumerate(prices)
        )
        for descending in (False, True):
            # DuckDB's order of the rows, ties in input order, NULL last by DuckDB's default:
            direction: str = "DESC" if descending else "ASC"
            expected: list[int] = [
                row[0]
                for row in duckdb.sql(
                    f"SELECT seq FROM (VALUES {values}) t(seq, price) ORDER BY price {direction}, seq"
                ).fetchall()
            ]

            # both modes sort the rows into this order:
            interpreted, compiled = self._run_both(
                self._sort_plan("books", [SortKey("price", descending=descending)]),
                relations,
            )
            for mode, result in (("interpreted", interpreted), ("compiled", compiled)):
                with self.subTest(descending=descending, mode=mode):
                    self.assertListEqual([row[0] for row in result], expected)

    def test_sort_keeps_the_input_order_of_tuples_with_equal_keys(self) -> None:
        """Sort is stable: tuples with equal keys keep the order in which the child pushed them,
        ascending and descending, in compiled code as in the interpreter."""
        # three tuples with key 1 and two with key 2, interleaved; ``seq`` is their input order:
        relations: dict[str, list[dict[str, Any]]] = {
            "rows": [
                {"key": 1, "seq": "a"},
                {"key": 2, "seq": "b"},
                {"key": 1, "seq": "c"},
                {"key": 2, "seq": "d"},
                {"key": 1, "seq": "e"},
            ]
        }

        # within each key the rows stay in input order, in both directions:
        expected: dict[bool, list[str]] = {
            False: ["a", "c", "e", "b", "d"],
            True: ["b", "d", "a", "c", "e"],
        }
        for descending, order in expected.items():
            interpreted, compiled = self._run_both(
                self._sort_plan("rows", [SortKey("key", descending=descending)]),
                relations,
            )
            for mode, result in (("interpreted", interpreted), ("compiled", compiled)):
                with self.subTest(descending=descending, mode=mode):
                    self.assertListEqual([row[1] for row in result], order)

    def test_sort_and_project_over_an_empty_relation_give_no_rows(self) -> None:
        """Sort and Project over an empty relation give an empty result, in compiled code as in
        the interpreter."""
        relations: dict[str, list[dict[str, Any]]] = {"books": []}

        # one plan with a sort, one with a projection, each over the empty relation:
        def make_sort(directory: str) -> Collect:
            """Build the plan sort(price) over the books in ``directory``."""
            return Collect(
                Sort(Scan(os.path.join(directory, "books.pkl")), [SortKey("price")])
            )

        def make_project(directory: str) -> Collect:
            """Build the plan project(title) over the books in ``directory``."""
            return Collect(
                Project(Scan(os.path.join(directory, "books.pkl")), ["title"])
            )

        # neither plan produces a row:
        for name, make_plan in (("sort", make_sort), ("project", make_project)):
            interpreted, compiled = self._run_both(make_plan, relations)
            for mode, result in (("interpreted", interpreted), ("compiled", compiled)):
                with self.subTest(plan=name, mode=mode):
                    self.assertListEqual(result, [])

    def test_sort_over_sort(self) -> None:
        """A sort over another sort orders by its own key and keeps the order of the inner sort
        for its ties, in compiled code as in the interpreter, where each sort has its own buffer.
        """
        relations: dict[str, list[dict[str, Any]]] = {"books": self._books()}

        # the inner sort orders by price, the outer one by author:
        def make_plan(directory: str) -> Collect:
            """Build the plan sort(author)(sort(price DESC)) over the books in ``directory``."""
            inner: Sort = Sort(
                Scan(os.path.join(directory, "books.pkl")),
                [SortKey("price", descending=True)],
            )
            return Collect(Sort(inner, [SortKey("author")]))

        # within the tie on Austen, Persuasion (15) stays before Emma (8) as in the inner sort:
        interpreted, compiled = self._run_both(make_plan, relations)
        expected: list[tuple[Any, ...]] = [
            ("Persuasion", "Austen", 15),
            ("Emma", "Austen", 8),
            ("Ubik", "Dick", 10),
            ("Dune", "Herbert", 12),
        ]
        for mode, result in (("interpreted", interpreted), ("compiled", compiled)):
            with self.subTest(mode=mode):
                self.assertListEqual(result, expected)

    def test_sort_by_a_key_with_an_int_and_a_str_raises_type_error(self) -> None:
        """Sort raises a ``TypeError`` when one key holds values of different types, an int and a
        str, both when interpreting and when running the compiled code."""
        books: list[dict[str, Any]] = [
            {"title": "Dune", "price": 12},
            {"title": "Emma", "price": "cheap"},
        ]
        with tempfile.TemporaryDirectory() as directory:
            # store the books and build a plan sorting them by price:
            path: str = os.path.join(directory, "books.pkl")
            with open(path, "wb") as f:
                pickle.dump(books, f)
            plan: Collect = Collect(Sort(Scan(path), [SortKey("price")]))

            # the interpreter raises while sorting its buffer:
            with self.subTest(mode="interpreted"):
                with self.assertRaises(TypeError):
                    plan.interpret_open()

            # the compiled code raises when it runs:
            with self.subTest(mode="compiled"):
                code: str = plan.compile()
                with self.assertRaises(TypeError):
                    exec(code, {}, {"result": None})  # pylint: disable=exec-used

    def test_opening_an_interpreted_sort_twice_gives_the_same_result(self) -> None:
        """Opening the same interpreted plan with a sort a second time gives the same rows again,
        as the sort starts with an empty buffer on every open."""
        plan: Collect = Collect(
            Sort(Relation("books", self._books()), [SortKey("price")])
        )
        expected: list[str] = ["Emma", "Ubik", "Dune", "Persuasion"]

        # open the plan twice; the second run must not see the tuples of the first:
        for run in (1, 2):
            plan.interpret_open()
            with self.subTest(run=run):
                self.assertListEqual([row[0] for row in plan.result], expected)

    def test_interpret_close_of_sort_frees_its_buffer_and_closes_the_leaf(self) -> None:
        """Closing an interpreted plan empties the buffer of the sort and closes the leaf below it
        exactly once."""
        leaf: Relation = Relation("books", self._books())
        sort: Sort = Sort(leaf, [SortKey("price")])
        plan: Collect = Collect(sort)
        plan.interpret_open()
        self.assertEqual(len(sort.buffer), 4)

        # close the plan while recording the calls of the leaf's interpret_close:
        with mock.patch.object(
            leaf, "interpret_close", wraps=leaf.interpret_close
        ) as leaf_close:
            plan.interpret_close()
        self.assertListEqual(sort.buffer, [])
        leaf_close.assert_called_once()

    def test_dump_of_project_and_sort(self) -> None:
        """``dump`` prints Project with its attributes and Sort with its keys and directions,
        each child indented by two more spaces."""
        plan: Collect = Collect(
            Project(
                Sort(
                    Scan("books.pkl"),
                    [SortKey("author"), SortKey("price", descending=True)],
                ),
                ["author", "title"],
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
                "  Project on `author, title`",
                "    Sort on `author ASC, price DESC`",
                "      Scan(books.pkl)",
            ],
        )

    def test_project_over_filter(self) -> None:
        """A projection over a filter keeps only the tuples the filter lets through and only the
        projected attributes, in compiled code as in the interpreter."""
        relations: dict[str, list[dict[str, Any]]] = {"books": self._books()}

        # keep the books costing more than 10, then only their price and title:
        def make_plan(directory: str) -> Collect:
            """Build the plan project(price, title)(filter(price > 10)) over the books in ``directory``."""
            expensive: Filter = Filter(
                Scan(os.path.join(directory, "books.pkl")), Gt(Column("price"), 10)
            )
            return Collect(Project(expensive, ["price", "title"]))

        # Emma (8) and Ubik (10) are filtered out; the input order is kept:
        interpreted, compiled = self._run_both(make_plan, relations)
        expected: list[tuple[Any, ...]] = [(12, "Dune"), (15, "Persuasion")]
        for mode, result in (("interpreted", interpreted), ("compiled", compiled)):
            with self.subTest(mode=mode):
                self.assertListEqual(result, expected)

    def test_project_of_a_missing_attribute_raises_key_error(self) -> None:
        """Project raises a ``KeyError`` when the tuples lack one of the given attributes, both
        when interpreting and when running the compiled code."""
        with tempfile.TemporaryDirectory() as directory:
            # store the books and build a plan projecting an attribute they do not have:
            path: str = os.path.join(directory, "books.pkl")
            with open(path, "wb") as f:
                pickle.dump(self._books(), f)
            plan: Collect = Collect(Project(Scan(path), ["title", "isbn"]))

            # the interpreter raises on the first tuple it projects:
            with self.subTest(mode="interpreted"):
                with self.assertRaises(KeyError):
                    plan.interpret_open()

            # the compiled code raises when it runs:
            with self.subTest(mode="compiled"):
                code: str = plan.compile()
                with self.assertRaises(KeyError):
                    exec(code, {}, {"result": None})  # pylint: disable=exec-used

    def test_sort_by_two_keys_with_none_and_ties(self) -> None:
        """Sort with two keys puts ``None`` last in the descending first key and in the ascending
        second key, which breaks the ties of the first key, in compiled code as in the interpreter.
        """
        # the first key has a None group and a tie on 1; the second key has a None in both:
        relations: dict[str, list[dict[str, Any]]] = {
            "rows": [
                {"seq": "a", "k1": 1, "k2": None},
                {"seq": "b", "k1": None, "k2": 2},
                {"seq": "c", "k1": 2, "k2": 1},
                {"seq": "d", "k1": 1, "k2": 3},
                {"seq": "e", "k1": None, "k2": None},
                {"seq": "f", "k1": 1, "k2": 1},
                {"seq": "g", "k1": None, "k2": 1},
            ]
        }
        keys: list[SortKey] = [SortKey("k1", descending=True), SortKey("k2")]

        # k1 descending: 2 (c), then 1 (f, d, a), then None (g, b, e); within each group
        # k2 ascending with None last:
        interpreted, compiled = self._run_both(self._sort_plan("rows", keys), relations)
        expected: list[str] = ["c", "f", "d", "a", "g", "b", "e"]
        for mode, result in (("interpreted", interpreted), ("compiled", compiled)):
            with self.subTest(mode=mode):
                self.assertListEqual([row[0] for row in result], expected)

    def test_sort_by_three_keys_in_mixed_directions_gives_duckdbs_order(self) -> None:
        """Sort by three keys over values with ``None``, NaN, infinities, strings and ties gives DuckDB's order for
        every mix of directions, in compiled code as in the interpreter: ``None`` last and NaN after every number
        ascending, before every number descending; rows with equal keys in input order.
        """
        # x is a DOUBLE with NaNs (separate objects), infinities, None and ties; s is a string with None and ties;
        # n is an INTEGER with None:
        values: list[tuple[float | None, str | None, int | None]] = [
            (1.0, "b", 2),
            (float("nan"), None, 1),
            (None, "a", None),
            (1.0, None, 1),
            (math.inf, "a", 3),
            (float("nan"), "b", None),
            (None, None, 2),
            (-math.inf, "b", 1),
            (1.0, "a", None),
            (float("nan"), "a", 2),
            (None, "a", 1),
            (1.0, "b", None),
            (math.inf, None, 2),
            # full duplicates of earlier rows, whose order only the input order decides:
            (None, None, 2),
            (float("nan"), "a", 2),
            (1.0, "b", None),
        ]
        relations: dict[str, list[dict[str, Any]]] = {
            "rows": [
                {"seq": seq, "x": x, "s": s, "n": n}
                for seq, (x, s, n) in enumerate(values)
            ]
        }

        # the same rows in DuckDB:
        connection: duckdb.DuckDBPyConnection = duckdb.connect(":memory:")
        self.addCleanup(connection.close)
        connection.execute(
            "CREATE TABLE t (seq INTEGER, x DOUBLE, s VARCHAR, n INTEGER)"
        )
        connection.executemany(
            "INSERT INTO t VALUES (?, ?, ?, ?)",
            [(seq, x, s, n) for seq, (x, s, n) in enumerate(values)],
        )

        for directions in itertools.product((False, True), repeat=3):
            keys: list[SortKey] = [
                SortKey(attribute, descending=descending)
                for attribute, descending in zip(("x", "s", "n"), directions)
            ]
            # DuckDB's order, with the input position as the last key for the ties:
            order_by: str = ", ".join(
                f"{key.attribute} {'DESC' if key.descending else 'ASC'}" for key in keys
            )
            expected: list[int] = [
                row[0]
                for row in connection.execute(
                    f"SELECT seq FROM t ORDER BY {order_by}, seq"
                ).fetchall()
            ]

            # both modes sort the rows into this order:
            interpreted, compiled = self._run_both(
                self._sort_plan("rows", keys), relations
            )
            for mode, result in (("interpreted", interpreted), ("compiled", compiled)):
                with self.subTest(order_by=order_by, mode=mode):
                    self.assertListEqual([row[0] for row in result], expected)

    def test_interpret_close_of_project_closes_the_leaf(self) -> None:
        """Closing an interpreted plan with a projection closes the leaf below it exactly once."""
        leaf: Relation = Relation("books", self._books())
        plan: Collect = Collect(Project(leaf, ["title"]))
        plan.interpret_open()

        # close the plan while recording the calls of the leaf's interpret_close:
        with mock.patch.object(
            leaf, "interpret_close", wraps=leaf.interpret_close
        ) as leaf_close:
            plan.interpret_close()
        leaf_close.assert_called_once()

    def test_group_by_one_attribute_computes_every_aggregate_function(self) -> None:
        """GroupBy pushes one tuple per author, in the order the authors first appear, with the
        author followed by count(*), sum, min, max and avg of the price, in compiled code as in the
        interpreter."""
        relations: dict[str, list[dict[str, Any]]] = {"books": self._books()}

        # group the books by author and aggregate their prices:
        def make_plan(directory: str) -> Collect:
            """Build the plan group by author with all aggregate functions over ``directory``."""
            return Collect(
                GroupBy(
                    Scan(os.path.join(directory, "books.pkl")),
                    ["author"],
                    [
                        Aggregate("count", None, "books"),
                        Aggregate("sum", "price", "total"),
                        Aggregate("min", "price", "cheapest"),
                        Aggregate("max", "price", "dearest"),
                        Aggregate("avg", "price", "mean"),
                    ],
                )
            )

        # Herbert comes first, Austen has the two books priced 8 and 15:
        interpreted, compiled = self._run_both(make_plan, relations)
        expected: list[tuple[Any, ...]] = [
            ("Herbert", 1, 12, 12, 12, 12.0),
            ("Austen", 2, 23, 8, 15, 11.5),
            ("Dick", 1, 10, 10, 10, 10.0),
        ]
        for mode, result in (("interpreted", interpreted), ("compiled", compiled)):
            with self.subTest(mode=mode):
                self.assertListEqual(result, expected)

    def test_group_by_two_attributes(self) -> None:
        """GroupBy with two grouping attributes forms one group per distinct pair of values,
        in the order the pairs first appear, in compiled code as in the interpreter."""
        relations: dict[str, list[dict[str, Any]]] = {
            "sales": [
                {"region": "north", "product": "tea", "amount": 3},
                {"region": "south", "product": "tea", "amount": 5},
                {"region": "north", "product": "coffee", "amount": 2},
                {"region": "north", "product": "tea", "amount": 4},
                {"region": "south", "product": "tea", "amount": 1},
            ]
        }

        # group the sales by region and product, count them and sum their amounts:
        def make_plan(directory: str) -> Collect:
            """Build the plan group by region, product over the sales in ``directory``."""
            return Collect(
                GroupBy(
                    Scan(os.path.join(directory, "sales.pkl")),
                    ["region", "product"],
                    [
                        Aggregate("count", None, "sales"),
                        Aggregate("sum", "amount", "total"),
                    ],
                )
            )

        # north/tea and south/tea occur twice, north/coffee once:
        interpreted, compiled = self._run_both(make_plan, relations)
        expected: list[tuple[Any, ...]] = [
            ("north", "tea", 2, 7),
            ("south", "tea", 2, 6),
            ("north", "coffee", 1, 2),
        ]
        for mode, result in (("interpreted", interpreted), ("compiled", compiled)):
            with self.subTest(mode=mode):
                self.assertListEqual(result, expected)

    def test_group_by_without_grouping_attributes_gives_one_row(self) -> None:
        """GroupBy without grouping attributes pushes exactly one tuple with the aggregates over
        the whole input, in compiled code as in the interpreter."""
        relations: dict[str, list[dict[str, Any]]] = {"books": self._books()}

        # aggregate the prices of all books:
        def make_plan(directory: str) -> Collect:
            """Build the plan of aggregates over all books in ``directory``."""
            return Collect(
                GroupBy(
                    Scan(os.path.join(directory, "books.pkl")),
                    [],
                    [
                        Aggregate("count", None, "books"),
                        Aggregate("sum", "price", "total"),
                        Aggregate("min", "price", "cheapest"),
                        Aggregate("max", "price", "dearest"),
                        Aggregate("avg", "price", "mean"),
                    ],
                )
            )

        # the four prices are 12, 8, 15 and 10:
        interpreted, compiled = self._run_both(make_plan, relations)
        expected: list[tuple[Any, ...]] = [(4, 45, 8, 15, 11.25)]
        for mode, result in (("interpreted", interpreted), ("compiled", compiled)):
            with self.subTest(mode=mode):
                self.assertListEqual(result, expected)

    def test_sort_over_group_by(self) -> None:
        """A sort over a grouping orders the groups by an aggregate, in compiled code as in the
        interpreter, so the generated code of both operators works together."""
        relations: dict[str, list[dict[str, Any]]] = {"books": self._books()}

        # count the books per author, then order by the count descending and the author:
        def make_plan(directory: str) -> Collect:
            """Build the plan sort(books DESC, author)(group by author) over ``directory``."""
            grouped: GroupBy = GroupBy(
                Scan(os.path.join(directory, "books.pkl")),
                ["author"],
                [
                    Aggregate("count", None, "books"),
                    Aggregate("sum", "price", "total"),
                ],
            )
            return Collect(
                Sort(grouped, [SortKey("books", descending=True), SortKey("author")])
            )

        # Austen has two books; Dick and Herbert, one each, are ordered by name:
        interpreted, compiled = self._run_both(make_plan, relations)
        expected: list[tuple[Any, ...]] = [
            ("Austen", 2, 23),
            ("Dick", 1, 10),
            ("Herbert", 1, 12),
        ]
        for mode, result in (("interpreted", interpreted), ("compiled", compiled)):
            with self.subTest(mode=mode):
                self.assertListEqual(result, expected)

    def test_group_by_skips_none_in_an_aggregated_attribute(self) -> None:
        """Every aggregate over an attribute skips ``None``, while count(*) counts the row.

        A group whose values are all ``None`` gives ``None`` for sum, min, max and avg and 0 for the
        count of the attribute, in compiled code as in the interpreter.
        """
        # group a has the values 4 and 2 besides a None; group b has only None:
        relations: dict[str, list[dict[str, Any]]] = {
            "rows": [
                {"g": "a", "v": 4},
                {"g": "a", "v": None},
                {"g": "b", "v": None},
                {"g": "a", "v": 2},
                {"g": "b", "v": None},
            ]
        }

        # group by g and compute every aggregate function over v:
        def make_plan(directory: str) -> Collect:
            """Build the plan group by g with all aggregate functions over the rows in
            ``directory``."""
            return Collect(
                GroupBy(
                    Scan(os.path.join(directory, "rows.pkl")),
                    ["g"],
                    [
                        Aggregate("count", None, "rows"),
                        Aggregate("count", "v", "values"),
                        Aggregate("sum", "v", "total"),
                        Aggregate("min", "v", "least"),
                        Aggregate("max", "v", "most"),
                        Aggregate("avg", "v", "mean"),
                    ],
                )
            )

        # a: three rows, two values; b: two rows, no value:
        interpreted, compiled = self._run_both(make_plan, relations)
        expected: list[tuple[Any, ...]] = [
            ("a", 3, 2, 6, 2, 4, 3.0),
            ("b", 2, 0, None, None, None, None),
        ]
        for mode, result in (("interpreted", interpreted), ("compiled", compiled)):
            with self.subTest(mode=mode):
                self.assertListEqual(result, expected)

    def test_group_by_forms_a_group_for_none_in_a_grouping_attribute(self) -> None:
        """``None`` in a grouping attribute forms a group of its own, which comes out in the order
        in which it first appears, in compiled code as in the interpreter."""
        # None appears first, then x, then y:
        relations: dict[str, list[dict[str, Any]]] = {
            "rows": [
                {"k": None, "v": 1},
                {"k": "x", "v": 2},
                {"k": None, "v": 3},
                {"k": "y", "v": 4},
                {"k": "x", "v": 5},
            ]
        }

        # group by k, count the rows and sum v:
        def make_plan(directory: str) -> Collect:
            """Build the plan group by k over the rows in ``directory``."""
            return Collect(
                GroupBy(
                    Scan(os.path.join(directory, "rows.pkl")),
                    ["k"],
                    [Aggregate("count", None, "rows"), Aggregate("sum", "v", "total")],
                )
            )

        interpreted, compiled = self._run_both(make_plan, relations)
        expected: list[tuple[Any, ...]] = [(None, 2, 4), ("x", 2, 7), ("y", 1, 4)]
        for mode, result in (("interpreted", interpreted), ("compiled", compiled)):
            with self.subTest(mode=mode):
                self.assertListEqual(result, expected)

    def test_group_by_over_an_empty_relation(self) -> None:
        """Over an empty relation, GroupBy with grouping attributes gives no row and GroupBy
        without grouping attributes gives exactly one row with count 0 and ``None`` for the other
        aggregates, in compiled code as in the interpreter."""
        relations: dict[str, list[dict[str, Any]]] = {"books": []}
        aggregates: list[Aggregate] = [
            Aggregate("count", None, "books"),
            Aggregate("count", "price", "prices"),
            Aggregate("sum", "price", "total"),
            Aggregate("min", "price", "cheapest"),
            Aggregate("max", "price", "dearest"),
            Aggregate("avg", "price", "mean"),
        ]

        # one plan grouping by author, one without grouping attributes:
        def make_grouped(directory: str) -> Collect:
            """Build the plan group by author over the books in ``directory``."""
            return Collect(
                GroupBy(
                    Scan(os.path.join(directory, "books.pkl")), ["author"], aggregates
                )
            )

        def make_whole(directory: str) -> Collect:
            """Build the plan of aggregates over all books in ``directory``."""
            return Collect(
                GroupBy(Scan(os.path.join(directory, "books.pkl")), [], aggregates)
            )

        # only the plan without grouping attributes produces a row:
        for name, make_plan, expected in (
            ("grouped", make_grouped, []),
            ("whole", make_whole, [(0, 0, None, None, None, None)]),
        ):
            interpreted, compiled = self._run_both(make_plan, relations)
            for mode, result in (("interpreted", interpreted), ("compiled", compiled)):
                with self.subTest(plan=name, mode=mode):
                    self.assertListEqual(result, expected)

    def test_group_by_avg_of_ints_is_a_float(self) -> None:
        """avg over int values gives a float, also when the average is a whole number, in
        compiled code as in the interpreter."""
        relations: dict[str, list[dict[str, Any]]] = {"books": self._books()}

        # average the int prices per author:
        def make_plan(directory: str) -> Collect:
            """Build the plan group by author with avg(price) over the books in ``directory``."""
            return Collect(
                GroupBy(
                    Scan(os.path.join(directory, "books.pkl")),
                    ["author"],
                    [Aggregate("avg", "price", "mean")],
                )
            )

        # Herbert and Dick average to a whole number, Austen to 11.5; all are floats:
        interpreted, compiled = self._run_both(make_plan, relations)
        expected: list[tuple[str, float, type]] = [
            ("Herbert", 12.0, float),
            ("Austen", 11.5, float),
            ("Dick", 10.0, float),
        ]
        for mode, result in (("interpreted", interpreted), ("compiled", compiled)):
            with self.subTest(mode=mode):
                self.assertListEqual(
                    [(author, mean, type(mean)) for author, mean in result], expected
                )

    def test_group_by_over_group_by(self) -> None:
        """A grouping over another grouping aggregates the groups of the inner one, in compiled
        code as in the interpreter, where each grouping has its own dict of groups."""
        relations: dict[str, list[dict[str, Any]]] = {"books": self._books()}

        # count the books per author, then count the authors per number of books:
        def make_plan(directory: str) -> Collect:
            """Build the plan group by books(group by author) over the books in ``directory``."""
            inner: GroupBy = GroupBy(
                Scan(os.path.join(directory, "books.pkl")),
                ["author"],
                [Aggregate("count", None, "books"), Aggregate("sum", "price", "total")],
            )
            return Collect(
                GroupBy(
                    inner,
                    ["books"],
                    [
                        Aggregate("count", None, "authors"),
                        Aggregate("max", "total", "dearest"),
                    ],
                )
            )

        # Herbert (12) and Dick (10) have one book each, Austen (23) has two:
        interpreted, compiled = self._run_both(make_plan, relations)
        expected: list[tuple[Any, ...]] = [(1, 2, 12), (2, 1, 23)]
        for mode, result in (("interpreted", interpreted), ("compiled", compiled)):
            with self.subTest(mode=mode):
                self.assertListEqual(result, expected)

    def test_aggregate_and_group_by_reject_invalid_arguments(self) -> None:
        """Aggregate rejects an unknown function and a missing attribute for a function other than
        count; GroupBy rejects an output name equal to a grouping attribute or used twice, each with
        a message naming the reason."""
        # each case builds the invalid object and gives the expected message as a regex:
        cases: list[tuple[str, Callable[[], object], str]] = [
            (
                "unknown function",
                lambda: Aggregate(
                    "median", "price", "m"  # pyright: ignore[reportArgumentType]
                ),
                r"^unknown aggregate function: 'median'$",
            ),
            (
                "sum without attribute",
                lambda: Aggregate("sum", None, "s"),
                r"^sum needs an attribute$",
            ),
            (
                "name equals grouping attribute",
                lambda: GroupBy(
                    Relation("books", []),
                    ["author"],
                    [Aggregate("count", None, "author")],
                ),
                r"^output attributes must be unique: \['author', 'author'\]$",
            ),
            (
                "duplicated name",
                lambda: GroupBy(
                    Relation("books", []),
                    ["author"],
                    [Aggregate("count", None, "n"), Aggregate("sum", "price", "n")],
                ),
                r"^output attributes must be unique: \['author', 'n', 'n'\]$",
            ),
        ]

        # every case raises a ValueError with its own reason:
        for case, build, message in cases:
            with self.subTest(case=case):
                with self.assertRaisesRegex(ValueError, message):
                    build()

    def test_aggregate_state_holds_the_initial_intermediate_values(self) -> None:
        """``Aggregate.state`` gives only a count of 0 for count, and for every other function a
        count of 0 and the value ``None``, both named after the aggregate's output name.
        """
        # count keeps only its count, also when it counts the values of an attribute:
        self.assertDictEqual(
            Aggregate("count", None, "books").state(), {"books_count": 0}
        )
        self.assertDictEqual(
            Aggregate("count", "price", "prices").state(), {"prices_count": 0}
        )

        # every other function keeps a value besides its count:
        for function in ("sum", "min", "max", "avg"):
            with self.subTest(function=function):
                self.assertDictEqual(
                    Aggregate(function, "price", "total").state(),
                    {"total_value": None, "total_count": 0},
                )

    def test_compiled_join_of_two_group_bys(self) -> None:
        """A join of two groupings in separate subtrees joins the groups of both, in compiled code
        as in the interpreter, where the two groupings keep their groups in dicts of their own.
        """
        relations: dict[str, list[dict[str, Any]]] = {"books": self._books()}

        # count the books per author on the build side, sum the prices per author on the probe side:
        def make_plan(directory: str) -> Collect:
            """Build the plan (group by author: count) join (group by author: sum) over
            ``directory``."""
            counts: GroupBy = GroupBy(
                Scan(os.path.join(directory, "books.pkl")),
                ["author"],
                [Aggregate("count", None, "books")],
            )
            totals: GroupBy = GroupBy(
                Scan(os.path.join(directory, "books.pkl")),
                ["author"],
                [Aggregate("sum", "price", "total")],
            )
            return Collect(SHJ(counts, totals, "author", "author"))

        # the join merges the probe tuple with the build tuple, so a row is (author, total, books):
        interpreted, compiled = self._run_both(make_plan, relations)
        expected: list[tuple[Any, ...]] = [
            ("Herbert", 12, 1),
            ("Austen", 23, 2),
            ("Dick", 10, 1),
        ]
        for mode, result in (("interpreted", interpreted), ("compiled", compiled)):
            with self.subTest(mode=mode):
                # a hash join does not guarantee output order, so compare order-insensitively:
                self.assertCountEqual(result, expected)

    def test_opening_an_interpreted_group_by_twice_gives_the_same_result(self) -> None:
        """Opening the same interpreted plan with a grouping a second time gives the same rows
        again, as the grouping starts with no groups on every open."""
        plan: Collect = Collect(
            GroupBy(
                Relation("books", self._books()),
                ["author"],
                [Aggregate("count", None, "books"), Aggregate("sum", "price", "total")],
            )
        )
        expected: list[tuple[Any, ...]] = [
            ("Herbert", 1, 12),
            ("Austen", 2, 23),
            ("Dick", 1, 10),
        ]

        # open the plan twice; the second run must not add to the groups of the first:
        for run in (1, 2):
            plan.interpret_open()
            with self.subTest(run=run):
                self.assertListEqual(plan.result, expected)

    def test_interpret_close_of_group_by_frees_its_groups_and_closes_the_leaf(
        self,
    ) -> None:
        """Closing an interpreted plan empties the groups of the grouping and closes the leaf
        below it exactly once."""
        leaf: Relation = Relation("books", self._books())
        group_by: GroupBy = GroupBy(
            leaf, ["author"], [Aggregate("count", None, "books")]
        )
        plan: Collect = Collect(group_by)
        plan.interpret_open()
        self.assertEqual(len(group_by.groups), 3)

        # close the plan while recording the calls of the leaf's interpret_close:
        with mock.patch.object(
            leaf, "interpret_close", wraps=leaf.interpret_close
        ) as leaf_close:
            plan.interpret_close()
        self.assertDictEqual(group_by.groups, {})
        leaf_close.assert_called_once()

    def test_dump_of_group_by(self) -> None:
        """``dump`` prints GroupBy with its grouping attributes and its aggregates, count(*) with
        a star, and the child indented by two more spaces."""
        plan: Collect = Collect(
            GroupBy(
                Scan("books.pkl"),
                ["author"],
                [Aggregate("count", None, "books"), Aggregate("avg", "price", "mean")],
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
                "  GroupBy `author` computing `count(*) AS books, avg(price) AS mean`",
                "    Scan(books.pkl)",
            ],
        )


if __name__ == "__main__":
    # only execute a specific test class
    unittest.main(argv=["ignored", "-v"], verbosity=2, exit=False)
