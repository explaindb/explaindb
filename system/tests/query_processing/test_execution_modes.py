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
"""Tests that the interpreted, the compiled, the vectorized and the numpy execution of a plan return the same rows."""

import keyword
import math
import os
import random
import string
import tempfile
import unittest
from collections.abc import Callable, Sequence
from typing import Any

import duckdb

from system.query_processing.expressions import And, Column, IsNull, Not, Predicate
from system.query_processing.operators import Collect, Filter, Scan
from system.tests.duckdb_rows import DuckDBRowsTestCase
from system.tests.query_processing.plan_descriptions import (
    COMPARISONS,
    FilterDesc,
    JoinDesc,
    PlanDesc,
    Relations,
    Row,
    ScanDesc,
    build_operator,
    interpret,
    run_code,
    run_compiled,
    run_interpreted,
    run_numpy,
    run_vectorized,
    store_relations,
    typed_rows,
)

# the seeds of the random data; every test with random data runs once per seed:
SEEDS: list[int] = [0, 1, 2, 3, 4, 5, 6, 7]

# the comparison operators a generated filter uses:
FILTER_OPS: tuple[str, ...] = ("<", "<=", ">", ">=", "==", "!=")

# the smallest and the largest value of DuckDB's BIGINT:
INT64_MIN: int = -(2**63)
INT64_MAX: int = 2**63 - 1

# an execution mode: runs a plan over the relations stored in a folder and returns its rows:
type Mode = Callable[[PlanDesc, str], list[Row]]


def vectorized_mode(batch_size: int) -> Mode:
    """Return the vectorized execution mode with batches of up to ``batch_size`` rows.

    :param batch_size: The maximum number of rows per batch.
    :return: The mode.
    """

    def run(desc: PlanDesc, folder: str) -> list[Row]:
        """Run ``desc`` vectorized with the batch size of the enclosing mode."""
        return run_vectorized(desc, folder, batch_size)

    return run


def numpy_mode(batch_size: int) -> Mode:
    """Return the numpy execution mode with batches of up to ``batch_size`` rows.

    :param batch_size: The maximum number of rows per batch.
    :return: The mode.
    """

    def run(desc: PlanDesc, folder: str) -> list[Row]:
        """Run ``desc`` with numpy for each relation, with the batch size of the enclosing mode."""
        return run_numpy(desc, folder, batch_size)

    return run


# the batch sizes of the vectorized modes: one row per batch, batches that end inside the data, and one batch
# larger than every input of the tests:
VECTORIZED_BATCH_SIZES: tuple[int, ...] = (1, 7, 1024)

# the execution modes compared with each other; the first one is the reference:
MODES: dict[str, Mode] = (
    {
        "interpreted": run_interpreted,
        "compiled": run_compiled,
    }
    | {
        f"vectorized, batch size {size}": vectorized_mode(size)
        for size in VECTORIZED_BATCH_SIZES
    }
    | {f"numpy, batch size {size}": numpy_mode(size) for size in VECTORIZED_BATCH_SIZES}
)


class RandomData:
    """Generates random relations, attribute names and filter constants from a seed.

    Attribute names consist of lowercase letters and are no Python keyword, filter constants are numbers that
    ``repr`` never writes in exponent notation, and ``None`` appears only in payload columns, which no filter and no
    join reads (except in the test of strings and ``None``, whose filters guard against it).
    """

    def __init__(self, seed: int) -> None:
        """Start a generator whose output depends on ``seed`` only.

        :param seed: The seed of the random generator.
        """
        self.rng: random.Random = random.Random(seed)
        # names handed out so far, so that no two columns of a plan share a name by accident:
        self._used_names: set[str] = set()

    def name(self) -> str:
        """Return a new attribute name of three to six lowercase letters that is no Python keyword.

        :return: A name not returned before by this generator.
        """
        while True:
            candidate: str = "".join(
                self.rng.choices(string.ascii_lowercase, k=self.rng.randint(3, 6))
            )
            if not keyword.iskeyword(candidate) and candidate not in self._used_names:
                self._used_names.add(candidate)
                return candidate

    def number(self, kind: str = "mixed") -> int | float:
        """Return an int or a float with two decimals between -50 and 50, never written in exponent notation.

        :param kind: ``"int"`` for an int, ``"float"`` for a float, ``"mixed"`` for either, each with probability 1/2.
        :return: The number.
        """
        if kind == "int" or (kind == "mixed" and self.rng.random() < 0.5):
            return self.rng.randint(-50, 50)
        return round(self.rng.uniform(-50, 50), 2)

    def payload(self) -> Any:
        """Return a value for a payload column: a string, an int, a float, a bool or ``None``.

        :return: The value.
        """
        kind: int = self.rng.randrange(5)
        if kind == 0:
            return "".join(self.rng.choices(string.ascii_letters, k=4))
        if kind == 1:
            return self.rng.randint(-1000, 1000)
        if kind == 2:
            return self.rng.uniform(-1000, 1000)
        if kind == 3:
            return self.rng.random() < 0.5
        return None

    def relation(
        self,
        key_attrs: list[str],
        number_attrs: list[str],
        payload_attrs: list[str],
        size: int | None = None,
    ) -> list[dict[str, Any]]:
        """Return tuples with the given columns, all in the same column order.

        :param key_attrs: Join columns; their values are ints between 0 and 5, so that tuples find several partners.
        :param number_attrs: Filter columns; their values come from :meth:`number`. Each column holds only ints,
            only floats or both, chosen at random, so that the numpy scan stores it as an ``int64`` array, a
            ``float64`` array or a Python list.
        :param payload_attrs: Columns no filter and no join reads; their values come from :meth:`payload`.
        :param size: The number of tuples; ``None`` picks a random number between 0 and 30.
        :return: The tuples, as dicts from column name to value.
        """
        if size is None:
            size = self.rng.randint(0, 30)
        kinds: dict[str, str] = {
            attr: self.rng.choice(["int", "float", "mixed"]) for attr in number_attrs
        }
        tuples: list[dict[str, Any]] = []
        for _ in range(size):
            tup: dict[str, Any] = {}
            for attr in key_attrs:
                tup[attr] = self.rng.randint(0, 5)
            for attr in number_attrs:
                tup[attr] = self.number(kinds[attr])
            for attr in payload_attrs:
                tup[attr] = self.payload()
            tuples.append(tup)
        return tuples

    def filter(
        self, child: PlanDesc, attrs: list[str], ops: Sequence[str] = FILTER_OPS
    ) -> FilterDesc:
        """Return a filter over ``child`` on one of ``attrs`` with a random comparison and constant.

        :param child: The input of the filter.
        :param attrs: Number columns of the input, one of which the filter reads.
        :param ops: The comparison operators to choose from.
        :return: The filter.
        """
        return FilterDesc(
            child, self.rng.choice(attrs), self.rng.choice(ops), self.number()
        )


def every_shape(seed: int) -> tuple[dict[str, PlanDesc], Relations]:
    """Return one plan of every shape the tests cover, all over the same random relations.

    :param seed: The seed of the random data.
    :return: The plans, by the name of their shape, and the relations they scan.
    """
    # three joinable relations; A and B carry number columns for filters, B a second join column:
    data: RandomData = RandomData(seed)
    a_key, a_num, b_key, b_outer_key, b_num, c_key = (data.name() for _ in range(6))
    relations: Relations = {
        "a": data.relation([a_key], [a_num], [data.name()]),
        "b": data.relation([b_key, b_outer_key], [b_num], [data.name()]),
        "c": data.relation([c_key], [], [data.name()]),
    }

    # every shape, from a single scan up to a join over a join and a self-join of B on its two key columns, swapped:
    inner: JoinDesc = JoinDesc(ScanDesc("a"), ScanDesc("b"), a_key, b_key)
    shapes: dict[str, PlanDesc] = {
        "scan": ScanDesc("a"),
        "bounded scan": ScanDesc("a", len(relations["a"]) // 2),
        "filter": data.filter(ScanDesc("a"), [a_num]),
        "filter over filter": data.filter(data.filter(ScanDesc("b"), [b_num]), [b_num]),
        "join": inner,
        "filter under build side": JoinDesc(
            data.filter(ScanDesc("a"), [a_num]), ScanDesc("b"), a_key, b_key
        ),
        "join over join, probe side": JoinDesc(
            ScanDesc("c"), inner, c_key, b_outer_key
        ),
        "join over join, build side": JoinDesc(
            inner, ScanDesc("c"), b_outer_key, c_key
        ),
        "join on a key of two columns": JoinDesc(
            ScanDesc("b"), ScanDesc("b"), (b_key, b_outer_key), (b_outer_key, b_key)
        ),
    }
    return shapes, relations


class ExecutionModesAgreeTest(unittest.TestCase):
    """Runs plans of every shape in every execution mode and compares the rows."""

    def assert_modes_agree(self, desc: PlanDesc, relations: Relations) -> list[Row]:
        """Assert that every execution mode returns the same rows as the first, with the same types and order.

        :param desc: The plan to run.
        :param relations: The tuples of each relation the plan scans.
        :return: The rows of the first mode, so that a test can check that its case is not trivial.
        """
        with tempfile.TemporaryDirectory() as folder:
            store_relations(relations, folder)
            results: dict[str, list[Row]] = {
                name: run(desc, folder) for name, run in MODES.items()
            }
        reference_name, *other_names = list(results)
        for name in other_names:
            with self.subTest(mode=name, reference=reference_name):
                self.assertEqual(
                    typed_rows(results[name]), typed_rows(results[reference_name])
                )
        return results[reference_name]

    def assert_most_runs_give_rows(self, row_counts: list[int]) -> None:
        """Assert that more than half of the runs of a random test return at least one row.

        A plan that returns no row agrees with any mode that wrongly returns no row, so a random test is only
        meaningful if most of its plans return rows.

        :param row_counts: The number of rows of each run, as the first mode returned them.
        """
        non_empty: int = sum(1 for count in row_counts if count > 0)
        self.assertGreater(non_empty, len(row_counts) / 2, f"row counts {row_counts}")

    def test_scan(self) -> None:
        """A scan returns the same rows in every mode, unbounded and bounded to a random number inside the data."""
        row_counts: list[int] = []
        for seed in SEEDS:
            with self.subTest(seed=seed):
                # one relation with a number column and two payload columns:
                data: RandomData = RandomData(seed)
                rows: list[dict[str, Any]] = data.relation(
                    [], [data.name()], [data.name(), data.name()]
                )
                relations: Relations = {"r": rows}

                # scan all tuples, then only some of them:
                bound: int = data.rng.randint(0, len(rows))
                for desc in (ScanDesc("r"), ScanDesc("r", bound)):
                    row_counts.append(len(self.assert_modes_agree(desc, relations)))

        # most runs return rows, so that the comparison is not trivial:
        self.assert_most_runs_give_rows(row_counts)

    def test_scan_bounds(self) -> None:
        """A scan bounded to 0 tuples returns no row, and one bounded inside the data returns that many rows."""
        # ten tuples, so that the bound 4 lies inside the data:
        data: RandomData = RandomData(0)
        relations: Relations = {
            "r": data.relation([], [data.name()], [data.name()], size=10)
        }

        # a bound of 0 reads nothing, a bound of 4 the first four tuples:
        for bound, expected_count in ((0, 0), (4, 4)):
            with self.subTest(num_tuples=bound):
                rows: list[Row] = self.assert_modes_agree(
                    ScanDesc("r", bound), relations
                )
                self.assertEqual(len(rows), expected_count)

    def test_bounded_scans_under_join(self) -> None:
        """A join of two scans bounded inside the data returns the same rows in every mode."""
        row_counts: list[int] = []
        for seed in SEEDS:
            with self.subTest(seed=seed):
                # two relations of 20 tuples each, joined on their key columns:
                data: RandomData = RandomData(seed)
                left_key: str = data.name()
                right_key: str = data.name()
                relations: Relations = {
                    "a": data.relation([left_key], [], [data.name()], size=20),
                    "b": data.relation([right_key], [], [data.name()], size=20),
                }

                # both scans read only a part of their relation:
                desc: JoinDesc = JoinDesc(
                    ScanDesc("a", data.rng.randint(1, 19)),
                    ScanDesc("b", data.rng.randint(1, 19)),
                    left_key,
                    right_key,
                )
                row_counts.append(len(self.assert_modes_agree(desc, relations)))

        # most runs return rows, so that the comparison is not trivial:
        self.assert_most_runs_give_rows(row_counts)

    def test_filter(self) -> None:
        """A filter with a random comparison and constant keeps the same rows in every mode."""
        row_counts: list[int] = []
        for seed in SEEDS:
            with self.subTest(seed=seed):
                # one relation with two number columns and a payload column:
                data: RandomData = RandomData(seed)
                numbers: list[str] = [data.name(), data.name()]
                relations: Relations = {"r": data.relation([], numbers, [data.name()])}

                # filter one of the number columns with a random operator and constant:
                desc: FilterDesc = data.filter(ScanDesc("r"), numbers)
                row_counts.append(len(self.assert_modes_agree(desc, relations)))

        # most runs return rows, so that the comparison is not trivial:
        self.assert_most_runs_give_rows(row_counts)

    def test_filter_over_filter(self) -> None:
        """A filter over a filter, each on a random number column, keeps the same rows in every mode."""
        row_counts: list[int] = []
        for seed in SEEDS:
            with self.subTest(seed=seed):
                # one relation of 30 tuples with two number columns and a payload column:
                data: RandomData = RandomData(seed)
                numbers: list[str] = [data.name(), data.name()]
                relations: Relations = {
                    "r": data.relation([], numbers, [data.name()], size=30)
                }

                # two filters stacked on each other, possibly on the same column; without ``==``, which random
                # floats hardly ever meet, so that rows usually pass both filters:
                ops: list[str] = [op for op in FILTER_OPS if op != "=="]
                desc: FilterDesc = data.filter(
                    data.filter(ScanDesc("r"), numbers, ops), numbers, ops
                )
                row_counts.append(len(self.assert_modes_agree(desc, relations)))

        # most runs return rows, so that the comparison is not trivial:
        self.assert_most_runs_give_rows(row_counts)

    def test_filter_drops_every_row(self) -> None:
        """A filter that no tuple passes returns no row in any mode."""
        for seed in SEEDS:
            with self.subTest(seed=seed):
                # a relation of 20 tuples whose number column lies between -50 and 50:
                data: RandomData = RandomData(seed)
                number: str = data.name()
                relations: Relations = {
                    "r": data.relation([], [number], [data.name()], size=20)
                }

                # every value is at least -50, so none is below -51:
                desc: FilterDesc = FilterDesc(ScanDesc("r"), number, "<", -51)
                self.assertEqual(self.assert_modes_agree(desc, relations), [])

    def test_vectorized_batch_sizes(self) -> None:
        """A scan, a bounded scan and a filter return the rows of the interpreter for every batch size from 1 to 11.

        With 10 tuples, these batch sizes cut the data into batches that end inside it, exactly at its end and
        beyond it; the bound 6 ends inside a batch for most of them.
        """
        # ten tuples with a number column and a payload column:
        data: RandomData = RandomData(0)
        number: str = data.name()
        relations: Relations = {
            "r": data.relation([], [number], [data.name()], size=10)
        }
        descs: dict[str, PlanDesc] = {
            "scan": ScanDesc("r"),
            "bounded scan": ScanDesc("r", 6),
            "filter": FilterDesc(ScanDesc("r"), number, ">=", 0),
        }

        with tempfile.TemporaryDirectory() as folder:
            store_relations(relations, folder)
            for case, desc in descs.items():
                # the interpreter gives the reference rows; none of the cases is empty, so the comparison
                # is not trivial:
                expected: list[Row] = run_interpreted(desc, folder)
                self.assertGreater(len(expected), 0)

                # every batch size returns exactly these rows:
                for batch_size in range(1, 12):
                    with self.subTest(case=case, batch_size=batch_size):
                        self.assertEqual(
                            typed_rows(run_vectorized(desc, folder, batch_size)),
                            typed_rows(expected),
                        )

    def test_strings_and_null(self) -> None:
        """Filters on string columns and on columns with ``None`` return the same rows in every mode.

        The vectorized filter drops ``None`` for every comparison, as ``NULL`` in SQL; the tuple filter does not (it
        keeps ``None`` for ``!=`` and crashes for ``<``), so the interpreted and the compiled filter run the guarded
        predicate ``a is not None and a op c``.
        """
        row_counts: list[int] = []
        for seed in SEEDS:
            # a string column and a number column, both ``None`` in about every fourth tuple:
            data: RandomData = RandomData(seed)
            word, number = data.name(), data.name()
            tuples: list[dict[str, Any]] = [
                {
                    word: (
                        None
                        if data.rng.random() < 0.25
                        else "".join(data.rng.choices("abc", k=2))
                    ),
                    number: None if data.rng.random() < 0.25 else data.number(),
                }
                for _ in range(20)
            ]
            constants: dict[str, int | float | str] = {
                word: "".join(data.rng.choices("abc", k=2)),
                number: data.number(),
            }

            with tempfile.TemporaryDirectory() as folder:
                store_relations({"r": tuples}, folder)
                for attr, constant in constants.items():
                    for op in FILTER_OPS:
                        # the guard in the predicate skips None; the interpreted filter gives the expected rows:
                        guarded: Predicate = And(
                            Not(IsNull(Column(attr))),
                            COMPARISONS[op](Column(attr), constant),
                        )
                        plan: Collect = Collect(
                            Filter(Scan(os.path.join(folder, "r.pkl")), guarded)
                        )
                        expected: list[Row] = interpret(plan)
                        row_counts.append(len(expected))

                        # the compiled filter with the same guard returns exactly these rows:
                        with self.subTest(seed=seed, attr=attr, op=op, mode="compiled"):
                            self.assertEqual(
                                typed_rows(run_code(plan.compile())),
                                typed_rows(expected),
                            )

                        # the vectorized and the numpy filter return exactly these rows for every batch size:
                        desc: FilterDesc = FilterDesc(ScanDesc("r"), attr, op, constant)
                        for batch_size in VECTORIZED_BATCH_SIZES:
                            with self.subTest(
                                seed=seed, attr=attr, op=op, batch_size=batch_size
                            ):
                                self.assertEqual(
                                    typed_rows(
                                        run_vectorized(desc, folder, batch_size)
                                    ),
                                    typed_rows(expected),
                                )
                                self.assertEqual(
                                    typed_rows(run_numpy(desc, folder, batch_size)),
                                    typed_rows(expected),
                                )

        # most runs return rows, so that the comparison is not trivial:
        self.assert_most_runs_give_rows(row_counts)

    def test_join(self) -> None:
        """A join of two relations returns the same rows in every mode."""
        row_counts: list[int] = []
        for seed in SEEDS:
            with self.subTest(seed=seed):
                # two relations, each with its own join column and payload:
                data: RandomData = RandomData(seed)
                left_key: str = data.name()
                right_key: str = data.name()
                relations: Relations = {
                    "a": data.relation([left_key], [data.name()], [data.name()]),
                    "b": data.relation([right_key], [], [data.name()]),
                }

                # build the hash table from A and probe it with B:
                desc: JoinDesc = JoinDesc(
                    ScanDesc("a"), ScanDesc("b"), left_key, right_key
                )
                row_counts.append(len(self.assert_modes_agree(desc, relations)))

        # most runs return rows, so that the comparison is not trivial:
        self.assert_most_runs_give_rows(row_counts)

    def test_filter_under_build_side(self) -> None:
        """A join whose build input is a filter returns the same rows in every mode."""
        row_counts: list[int] = []
        for seed in SEEDS:
            with self.subTest(seed=seed):
                # A carries a number column for the filter, B only its join column and payload:
                data: RandomData = RandomData(seed)
                left_key, number, right_key = data.name(), data.name(), data.name()
                relations: Relations = {
                    "a": data.relation([left_key], [number], [data.name()]),
                    "b": data.relation([right_key], [], [data.name()]),
                }

                # filter A before its tuples enter the hash table:
                desc: JoinDesc = JoinDesc(
                    data.filter(ScanDesc("a"), [number]),
                    ScanDesc("b"),
                    left_key,
                    right_key,
                )
                row_counts.append(len(self.assert_modes_agree(desc, relations)))

        # most runs return rows, so that the comparison is not trivial:
        self.assert_most_runs_give_rows(row_counts)

    def test_filter_over_join(self) -> None:
        """A filter over a join returns the same rows in every mode."""
        row_counts: list[int] = []
        for seed in SEEDS:
            with self.subTest(seed=seed):
                # A carries a number column for the filter, B only its join column and payload:
                data: RandomData = RandomData(seed)
                left_key, number, right_key = data.name(), data.name(), data.name()
                relations: Relations = {
                    "a": data.relation([left_key], [number], [data.name()]),
                    "b": data.relation([right_key], [], [data.name()]),
                }

                # filter the joined rows on the number column of A; without ``==``, which random floats hardly
                # ever meet, so that rows usually pass:
                ops: list[str] = [op for op in FILTER_OPS if op != "=="]
                desc: FilterDesc = data.filter(
                    JoinDesc(ScanDesc("a"), ScanDesc("b"), left_key, right_key),
                    [number],
                    ops,
                )
                row_counts.append(len(self.assert_modes_agree(desc, relations)))

        # most runs return rows, so that the comparison is not trivial:
        self.assert_most_runs_give_rows(row_counts)

    def test_probe_rows_of_one_key_in_two_batches(self) -> None:
        """Probe tuples with the same key in two different probe batches each find all their matches in every mode.

        The probe tuples with key 1 sit at positions 0 and 9, so batches of 7 rows put them into two batches.
        """
        # two build tuples with key 1; ten probe tuples, of which the first and the last have key 1:
        relations: Relations = {
            "a": [
                {"key": 1, "a": "aone"},
                {"key": 2, "a": "atwo"},
                {"key": 1, "a": "athree"},
            ],
            "b": [{"key": 1 if i in (0, 9) else 3, "b": i} for i in range(10)],
        }

        # with batches of 7 rows, positions 0 and 9 land in the first and the second batch:
        self.assertIn(7, VECTORIZED_BATCH_SIZES)
        self.assertNotEqual(0 // 7, 9 // 7)

        # each probe tuple with key 1 meets both build tuples with key 1, in build order:
        rows: list[Row] = self.assert_modes_agree(
            JoinDesc(ScanDesc("a"), ScanDesc("b"), "key", "key"), relations
        )
        self.assertEqual(
            rows,
            [(1, 0, "aone"), (1, 0, "athree"), (1, 9, "aone"), (1, 9, "athree")],
        )

    def test_probe_batch_with_more_rows_than_batch_size(self) -> None:
        """A probe batch that matches more rows than the batch size returns the same rows in every mode.

        Every one of the 30 probe tuples meets all 40 build tuples, so every probe batch of every vectorized mode
        produces more rows than its batch size, also the single batch of the largest batch size.
        """
        # 40 build tuples and 30 probe tuples, all with key 0:
        relations: Relations = {
            "a": [{"key": 0, "a": i} for i in range(40)],
            "b": [{"key": 0, "b": i} for i in range(30)],
        }

        # a probe batch holds min(size, 30) tuples, each with 40 matches, which is more than the batch size:
        for size in VECTORIZED_BATCH_SIZES:
            self.assertGreater(min(size, 30) * 40, size)

        # all 1200 pairs come back, in probe order and within one probe tuple in build order:
        rows: list[Row] = self.assert_modes_agree(
            JoinDesc(ScanDesc("a"), ScanDesc("b"), "key", "key"), relations
        )
        self.assertEqual(rows, [(0, b, a) for b in range(30) for a in range(40)])

    def test_join_with_shared_column_names(self) -> None:
        """A join whose sides share the name of the join column and of a payload column agrees in every mode."""
        row_counts: list[int] = []
        for seed in SEEDS:
            with self.subTest(seed=seed):
                # 20 tuples per side over 6 key values, so that some keys have several build matches:
                data: RandomData = RandomData(seed)
                key, shared = data.name(), data.name()
                relations: Relations = {
                    "a": data.relation([key], [], [shared, data.name()], size=20),
                    "b": data.relation([key], [], [shared], size=20),
                }

                # the same name on both sides, for the join column and for a payload column:
                desc: JoinDesc = JoinDesc(ScanDesc("a"), ScanDesc("b"), key, key)
                row_counts.append(len(self.assert_modes_agree(desc, relations)))

        # most runs return rows, so that the comparison is not trivial:
        self.assert_most_runs_give_rows(row_counts)

    def test_several_build_matches_per_key(self) -> None:
        """A probe tuple with several build matches gives one row per match, the same in every mode.

        Both sides also share the names of the join column and of a payload column. The join merges each probe tuple
        with a build tuple into ``probe | build``: the columns come in the order of the probe tuple, and for a shared
        name the value of the build tuple wins. Each row is therefore ``(key, name)`` with the ``name`` of A.
        """
        # three build tuples with key 1 and one with key 2; both sides have a column ``name``:
        relations: Relations = {
            "a": [
                {"key": 1, "name": "aone"},
                {"key": 1, "name": "atwo"},
                {"key": 2, "name": "athree"},
                {"key": 1, "name": "afour"},
            ],
            "b": [{"key": 1, "name": "bone"}, {"key": 3, "name": "btwo"}],
        }

        # the probe tuple with key 1 meets three build tuples, the one with key 3 none:
        rows: list[Row] = self.assert_modes_agree(
            JoinDesc(ScanDesc("a"), ScanDesc("b"), "key", "key"), relations
        )
        self.assertEqual(rows, [(1, "aone"), (1, "atwo"), (1, "afour")])

    def test_empty_input(self) -> None:
        """A plan over an empty relation returns no row in any mode, whichever side of a join is empty."""
        # a relation with 10 tuples and an empty one, both with the join column ``key``:
        data: RandomData = RandomData(0)
        number: str = data.name()
        relations: Relations = {
            "full": data.relation(["key"], [number], [data.name()], size=10),
            "empty": [],
        }

        # every plan reads the empty relation at least once:
        cases: dict[str, PlanDesc] = {
            "scan": ScanDesc("empty"),
            "filter": FilterDesc(ScanDesc("empty"), number, "<", 0),
            "empty build side": JoinDesc(
                ScanDesc("empty"), ScanDesc("full"), "key", "key"
            ),
            "empty probe side": JoinDesc(
                ScanDesc("full"), ScanDesc("empty"), "key", "key"
            ),
            "both sides empty": JoinDesc(
                ScanDesc("empty"), ScanDesc("empty"), "key", "key"
            ),
        }
        for case, desc in cases.items():
            with self.subTest(case=case):
                self.assertEqual(self.assert_modes_agree(desc, relations), [])

    def test_join_on_a_key_of_two_columns_needs_both_columns_to_match(self) -> None:
        """A join on a key of two columns returns only the pairs that match on both columns, in every mode.

        The probe tuple ``b13`` matches two build tuples on the first key column, but none on the second, so a join
        that looked at the first column only would return it.
        """
        # A and B share no column names; the keys are (k1, k2) on A and (l1, l2) on B:
        relations: Relations = {
            "a": [
                {"k1": 1, "k2": 1, "a": "a11"},
                {"k1": 1, "k2": 2, "a": "a12"},
                {"k1": 2, "k2": 1, "a": "a21"},
            ],
            "b": [
                {"l1": 1, "l2": 2, "b": "b12"},
                {"l1": 1, "l2": 3, "b": "b13"},
                {"l1": 2, "l2": 1, "b": "b21"},
            ],
        }

        # only b12 and b21 meet a build tuple with the same two key values; each row is B's tuple, then A's:
        rows: list[Row] = self.assert_modes_agree(
            JoinDesc(ScanDesc("a"), ScanDesc("b"), ("k1", "k2"), ("l1", "l2")),
            relations,
        )
        self.assertEqual(rows, [(1, 2, "b12", 1, 2, "a12"), (2, 1, "b21", 2, 1, "a21")])

        # the join on the first column alone returns more rows, so the fixture tells both joins apart:
        first_only: list[Row] = self.assert_modes_agree(
            JoinDesc(ScanDesc("a"), ScanDesc("b"), "k1", "l1"), relations
        )
        self.assertEqual(len(first_only), 5)

    def test_join_on_a_key_of_two_columns_with_random_data(self) -> None:
        """A join on a key of two random columns returns, in every mode, the rows of a nested-loop join."""
        row_counts: list[int] = []
        for seed in SEEDS:
            with self.subTest(seed=seed):
                # two relations with two key columns each; key values lie between 0 and 5, so many tuples match
                # on one key column but not on the other:
                data: RandomData = RandomData(seed)
                left_keys: tuple[str, str] = (data.name(), data.name())
                right_keys: tuple[str, str] = (data.name(), data.name())
                relations: Relations = {
                    "a": data.relation(list(left_keys), [], [data.name()]),
                    "b": data.relation(list(right_keys), [], [data.name()]),
                }

                # every mode returns the same rows:
                rows: list[Row] = self.assert_modes_agree(
                    JoinDesc(ScanDesc("a"), ScanDesc("b"), left_keys, right_keys),
                    relations,
                )
                row_counts.append(len(rows))

                # a nested loop over probe tuples, then build tuples, gives the same rows in the same order:
                expected: list[Row] = [
                    tuple((b | a).values())
                    for b in relations["b"]
                    for a in relations["a"]
                    if (a[left_keys[0]], a[left_keys[1]])
                    == (b[right_keys[0]], b[right_keys[1]])
                ]
                self.assertEqual(typed_rows(rows), typed_rows(expected))

        # most runs return rows, so that the comparison is not trivial:
        self.assert_most_runs_give_rows(row_counts)

    def test_key_of_one_column_as_a_name_or_a_one_tuple_joins_the_same_rows(
        self,
    ) -> None:
        """A key of one column joins the same rows whether a side names it as a string or as a tuple of one name."""
        row_counts: list[int] = []
        for seed in SEEDS:
            with self.subTest(seed=seed):
                # two relations, each with its own join column and payload:
                data: RandomData = RandomData(seed)
                left_key, right_key = data.name(), data.name()
                relations: Relations = {
                    "a": data.relation([left_key], [], [data.name()]),
                    "b": data.relation([right_key], [], [data.name()]),
                }

                # the join with two plain names gives the reference rows:
                reference: list[Row] = self.assert_modes_agree(
                    JoinDesc(ScanDesc("a"), ScanDesc("b"), left_key, right_key),
                    relations,
                )
                row_counts.append(len(reference))

                # the mixed forms and the form with two 1-tuples give the same rows in every mode:
                for left, right in (
                    (left_key, (right_key,)),
                    ((left_key,), right_key),
                    ((left_key,), (right_key,)),
                ):
                    with self.subTest(left=left, right=right):
                        rows: list[Row] = self.assert_modes_agree(
                            JoinDesc(ScanDesc("a"), ScanDesc("b"), left, right),
                            relations,
                        )
                        self.assertEqual(typed_rows(rows), typed_rows(reference))

        # most runs return rows, so that the comparison is not trivial:
        self.assert_most_runs_give_rows(row_counts)

    def test_key_of_two_columns_from_two_relations_on_one_side(self) -> None:
        """A join whose build key takes one column from each of two joined relations agrees in every mode.

        This is the shape of a cut through a cyclic query such as TPC-H Q5, where the join of two relations meets a
        third relation on a column of each.
        """
        row_counts: list[int] = []
        first_column_counts: list[int] = []
        for seed in SEEDS:
            with self.subTest(seed=seed):
                # A and B are joined first; C has one key column for A's and one for B's column; key values lie
                # between 0 and 5, so many tuples match on one key column but not on the other:
                data: RandomData = RandomData(seed)
                a_key, a_out, b_key, b_out, c_a, c_b = (data.name() for _ in range(6))
                relations: Relations = {
                    "a": data.relation([a_key, a_out], [], [data.name()]),
                    "b": data.relation([b_key, b_out], [], [data.name()]),
                    "c": data.relation([c_a, c_b], [], [data.name()]),
                }
                inner: JoinDesc = JoinDesc(ScanDesc("a"), ScanDesc("b"), a_key, b_key)

                # the join of A and B is the build side; its key has one column of A and one of B:
                desc: JoinDesc = JoinDesc(
                    inner, ScanDesc("c"), (a_out, b_out), (c_a, c_b)
                )
                row_counts.append(len(self.assert_modes_agree(desc, relations)))

                # the join on the first key column alone returns at least as many rows:
                first_only: JoinDesc = JoinDesc(inner, ScanDesc("c"), a_out, c_a)
                first_column_counts.append(
                    len(self.assert_modes_agree(first_only, relations))
                )
                self.assertLessEqual(row_counts[-1], first_column_counts[-1])

        # most runs return rows, and over all runs the second key column drops rows, so the data tells a join on
        # both columns apart from a join on the first one:
        self.assert_most_runs_give_rows(row_counts)
        self.assertLess(sum(row_counts), sum(first_column_counts))

    def test_composite_key_with_none_matches_only_the_same_values(self) -> None:
        """A key ``(None, 1)`` joins ``(None, 1)`` but neither ``(None, 2)`` nor ``(1, None)``, in every mode.

        As for a key of one column, ``None`` joins ``None``, unlike ``NULL`` in SQL.
        """
        # the build keys (None, 1), (None, 2) and (1, None); the probe keys (None, 1), (1, 1) and (None, None):
        relations: Relations = {
            "a": [
                {"k1": None, "k2": 1, "a": "an1"},
                {"k1": None, "k2": 2, "a": "an2"},
                {"k1": 1, "k2": None, "a": "a1n"},
            ],
            "b": [
                {"l1": None, "l2": 1, "b": "bn1"},
                {"l1": 1, "l2": 1, "b": "b11"},
                {"l1": None, "l2": None, "b": "bnn"},
            ],
        }

        # only the probe key (None, 1) finds a partner, the build key (None, 1):
        rows: list[Row] = self.assert_modes_agree(
            JoinDesc(ScanDesc("a"), ScanDesc("b"), ("k1", "k2"), ("l1", "l2")),
            relations,
        )
        self.assertEqual(rows, [(None, 1, "bn1", None, 1, "an1")])

    def test_join_on_a_key_of_three_columns(self) -> None:
        """A join on a key of three columns returns only the pairs that match on all three columns, in every mode."""
        # every build tuple but a123 differs from the probe key (1, 2, 3) in exactly one column:
        relations: Relations = {
            "a": [
                {"k1": 1, "k2": 2, "k3": 4, "a": "a124"},
                {"k1": 1, "k2": 2, "k3": 3, "a": "a123"},
                {"k1": 1, "k2": 5, "k3": 3, "a": "a153"},
                {"k1": 6, "k2": 2, "k3": 3, "a": "a623"},
            ],
            "b": [
                {"l1": 1, "l2": 2, "l3": 3, "b": "b123"},
                {"l1": 9, "l2": 9, "l3": 9, "b": "b999"},
            ],
        }

        # b123 meets a123 only, b999 meets nothing:
        rows: list[Row] = self.assert_modes_agree(
            JoinDesc(
                ScanDesc("a"), ScanDesc("b"), ("k1", "k2", "k3"), ("l1", "l2", "l3")
            ),
            relations,
        )
        self.assertEqual(rows, [(1, 2, 3, "b123", 1, 2, 3, "a123")])

    def test_key_that_names_one_column_twice(self) -> None:
        """A key that names the same column twice, ``(k, k)``, joins the tuples whose two partner columns both equal
        ``k``, in every mode and on either side of the join."""
        # A has one key column; of the B tuples, only b11 and b22 hold the same value in x and y:
        relations: Relations = {
            "a": [{"k": 1, "a": "a1"}, {"k": 2, "a": "a2"}],
            "b": [
                {"x": 1, "y": 1, "b": "b11"},
                {"x": 1, "y": 2, "b": "b12"},
                {"x": 2, "y": 2, "b": "b22"},
            ],
        }

        # the repeated column on the build side: each row is B's tuple, then A's:
        rows: list[Row] = self.assert_modes_agree(
            JoinDesc(ScanDesc("a"), ScanDesc("b"), ("k", "k"), ("x", "y")), relations
        )
        self.assertEqual(rows, [(1, 1, "b11", 1, "a1"), (2, 2, "b22", 2, "a2")])

        # the repeated column on the probe side: each row is A's tuple, then B's:
        rows = self.assert_modes_agree(
            JoinDesc(ScanDesc("b"), ScanDesc("a"), ("x", "y"), ("k", "k")), relations
        )
        self.assertEqual(rows, [(1, "a1", 1, 1, "b11"), (2, "a2", 2, 2, "b22")])

    def test_keys_with_the_same_names_in_swapped_order(self) -> None:
        """A join of ``(p, q)`` on the build side with ``(q, p)`` on the probe side compares ``p`` with ``q`` and
        ``q`` with ``p``, in every mode.

        Both relations have the columns ``p`` and ``q``, so a join that matched the names instead of the positions
        would join a21 with b21.
        """
        # b21 has p=2, q=1, so its probe key (q, p) is (1, 2), the build key (p, q) of a12:
        relations: Relations = {
            "a": [{"p": 1, "q": 2, "a": "a12"}, {"p": 2, "q": 1, "a": "a21"}],
            "b": [{"p": 2, "q": 1, "b": "b21"}, {"p": 3, "q": 3, "b": "b33"}],
        }

        # b21 meets a12 only; p and q are shared columns, so they keep B's position and take A's values:
        rows: list[Row] = self.assert_modes_agree(
            JoinDesc(ScanDesc("a"), ScanDesc("b"), ("p", "q"), ("q", "p")), relations
        )
        self.assertEqual(rows, [(1, 2, "b21", "a12")])

    def test_composite_key_under_filters_on_both_sides(self) -> None:
        """A join on a key of two columns over a filtered build side and a filtered probe side returns, in every
        mode, the rows of a nested-loop join over the tuples that pass the filters.

        The key values repeat every six tuples, so many tuples that a filter drops have the key of a tuple that
        passes on the other side. With batches of 1 and 7 rows, the vectorized modes join batches whose selection
        vector leaves out such tuples.
        """
        # twelve tuples per side; the keys (i % 2, i % 3) repeat every six tuples:
        relations: Relations = {
            "a": [{"k1": i % 2, "k2": i % 3, "n": i, "a": f"a{i}"} for i in range(12)],
            "b": [{"l1": j % 2, "l2": j % 3, "m": j, "b": f"b{j}"} for j in range(12)],
        }
        build: FilterDesc = FilterDesc(ScanDesc("a"), "n", ">=", 5)
        probe: FilterDesc = FilterDesc(ScanDesc("b"), "m", "<", 7)

        # every mode returns the same rows:
        rows: list[Row] = self.assert_modes_agree(
            JoinDesc(build, probe, ("k1", "k2"), ("l1", "l2")), relations
        )

        # a nested loop over the tuples that pass, probe tuples first, gives the same rows in the same order:
        expected: list[Row] = [
            tuple((b | a).values())
            for b in relations["b"]
            if b["m"] < 7
            for a in relations["a"]
            if a["n"] >= 5 and (a["k1"], a["k2"]) == (b["l1"], b["l2"])
        ]
        self.assertEqual(typed_rows(rows), typed_rows(expected))
        self.assertTrue(rows)

        # without the filters the join returns more rows, so the dropped tuples had partners:
        unfiltered: list[Row] = self.assert_modes_agree(
            JoinDesc(ScanDesc("a"), ScanDesc("b"), ("k1", "k2"), ("l1", "l2")),
            relations,
        )
        self.assertGreater(len(unfiltered), len(rows))

    def test_join_over_join(self) -> None:
        """A join whose build or probe input is another join returns the same rows in every mode."""
        row_counts: list[int] = []
        for seed in SEEDS:
            # three relations; B carries a second join column for the outer join:
            data: RandomData = RandomData(seed)
            a_key, b_key, b_outer_key, c_key = (data.name() for _ in range(4))
            relations: Relations = {
                "a": data.relation([a_key], [], [data.name()]),
                "b": data.relation([b_key, b_outer_key], [], [data.name()]),
                "c": data.relation([c_key], [], [data.name()]),
            }
            inner: JoinDesc = JoinDesc(ScanDesc("a"), ScanDesc("b"), a_key, b_key)

            # the inner join once as the probe input and once as the build input:
            shapes: dict[str, JoinDesc] = {
                "probe side": JoinDesc(ScanDesc("c"), inner, c_key, b_outer_key),
                "build side": JoinDesc(inner, ScanDesc("c"), b_outer_key, c_key),
            }
            for shape, desc in shapes.items():
                with self.subTest(seed=seed, shape=shape):
                    row_counts.append(len(self.assert_modes_agree(desc, relations)))

        # most runs return rows, so that the comparison is not trivial:
        self.assert_most_runs_give_rows(row_counts)

    def test_every_shape_gives_rows(self) -> None:
        """Every shape of :func:`every_shape` returns at least one row for at least one seed.

        The tests that run every shape compare rows, which is only meaningful if each shape returns rows.
        """
        # count the seeds for which each shape returns rows:
        seeds_with_rows: dict[str, int] = {}
        for seed in SEEDS:
            shapes, relations = every_shape(seed)
            for shape, desc in shapes.items():
                rows: list[Row] = self.assert_modes_agree(desc, relations)
                seeds_with_rows[shape] = seeds_with_rows.get(shape, 0) + (
                    1 if rows else 0
                )

        # no shape returns no row for every seed:
        for shape, count in seeds_with_rows.items():
            with self.subTest(shape=shape):
                self.assertGreater(count, 0)

    def test_interpreted_plan_opened_twice(self) -> None:
        """An interpreted plan object that is opened twice returns the same rows both times."""
        for seed in SEEDS:
            shapes, relations = every_shape(seed)
            with tempfile.TemporaryDirectory() as folder:
                store_relations(relations, folder)
                for shape, desc in shapes.items():
                    with self.subTest(seed=seed, shape=shape):
                        # open one plan object twice:
                        plan: Collect = Collect(build_operator(desc, folder))
                        first: list[Row] = interpret(plan)
                        second: list[Row] = interpret(plan)

                        # the second run neither loses nor repeats rows of the first:
                        self.assertEqual(typed_rows(second), typed_rows(first))
                        self.assertEqual(
                            typed_rows(first), typed_rows(run_interpreted(desc, folder))
                        )

    def test_plan_compiled_twice(self) -> None:
        """A plan object that is compiled twice gives the same code both times, and that code returns the right rows."""
        for seed in SEEDS:
            shapes, relations = every_shape(seed)
            with tempfile.TemporaryDirectory() as folder:
                store_relations(relations, folder)
                for shape, desc in shapes.items():
                    with self.subTest(seed=seed, shape=shape):
                        # compile one plan object twice:
                        plan: Collect = Collect(build_operator(desc, folder))
                        code: str = plan.compile()
                        code_again: str = plan.compile()

                        # both codes are the same and return the rows of the interpreter:
                        self.assertEqual(code_again, code)
                        expected: list[Row] = run_interpreted(desc, folder)
                        self.assertEqual(
                            typed_rows(run_code(code)), typed_rows(expected)
                        )


class FilterLikeDuckDBTest(DuckDBRowsTestCase):
    """Runs one filter in every execution mode and compares the rows with DuckDB's, for NaN, the infinities and ints
    beyond 2**53."""

    #: the values of a DOUBLE column: NaN, the infinities, both zeros, None and floats at the bounds of 2**53 and 2**63:
    DOUBLES: list[float | None] = [
        1.5,
        -0.0,
        0.0,
        math.nan,
        math.inf,
        -math.inf,
        None,
        2.0**53,
        -(2.0**53),
        2.0**63,
        -2.25,
    ]

    #: the values of a BIGINT column: ints beyond 2**53, which no float holds exactly, and the bounds of int64:
    BIGINTS: list[int | None] = [
        2**53 + 1,
        2**53,
        -(2**53) - 1,
        3,
        -2,
        None,
        INT64_MAX,
        INT64_MIN,
    ]

    #: the float constants, DuckDB's DOUBLE:
    FLOAT_CONSTANTS: list[float] = [
        math.nan,
        math.inf,
        -math.inf,
        2.0,
        -0.0,
        1.5,
        2.0**53,
        -(2.0**53),
        2.0**63,
        -(2.0**63),
    ]

    #: the int constants, DuckDB's BIGINT:
    INT_CONSTANTS: list[int] = [2, 2**53 + 1, -(2**53) - 1, INT64_MAX, INT64_MIN]

    def assert_like_duckdb(
        self, sql_type: str, values: list[Any], constants: Sequence[int | float]
    ) -> None:
        """Run ``x op c`` over a relation with the one column ``x`` in every mode and compare with DuckDB.

        :param sql_type: DuckDB's type of the column, ``DOUBLE`` or ``BIGINT``.
        :param values: The values of the column; ``None`` is NULL.
        :param constants: The constants ``c``; a ``float`` is a DOUBLE in DuckDB, an ``int`` a BIGINT.
        """
        connection: duckdb.DuckDBPyConnection = duckdb.connect()
        self.addCleanup(connection.close)
        connection.execute(f"CREATE TABLE t (x {sql_type})")
        connection.executemany(
            "INSERT INTO t VALUES (?)", [[value] for value in values]
        )
        with tempfile.TemporaryDirectory() as folder:
            store_relations({"t": [{"x": value} for value in values]}, folder)
            for constant in constants:
                for op in FILTER_OPS:
                    # DuckDB's rows, with the constant cast to the type it has here:
                    constant_type: str = (
                        "DOUBLE" if isinstance(constant, float) else "BIGINT"
                    )
                    sql_op: str = {"==": "=", "!=": "<>"}.get(op, op)
                    expected: list[Row] = connection.execute(
                        f"SELECT x FROM t WHERE x {sql_op} CAST('{constant!r}' AS {constant_type})"
                    ).fetchall()

                    # every mode keeps the same rows:
                    desc: FilterDesc = FilterDesc(ScanDesc("t"), "x", op, constant)
                    for mode, run in MODES.items():
                        with self.subTest(constant=constant, op=op, mode=mode):
                            self.assertSameRowsInAnyOrder(run(desc, folder), expected)

    def test_double_column_with_double_constants(self) -> None:
        """A DOUBLE column against DOUBLE constants: NaN equals NaN and is larger than every number, inf included."""
        self.assert_like_duckdb("DOUBLE", self.DOUBLES, self.FLOAT_CONSTANTS)

    def test_double_column_with_bigint_constants(self) -> None:
        """A DOUBLE column against BIGINT constants: the constant is compared as a DOUBLE."""
        self.assert_like_duckdb("DOUBLE", self.DOUBLES, self.INT_CONSTANTS)

    def test_bigint_column_with_double_constants(self) -> None:
        """A BIGINT column against DOUBLE constants: every value is compared as a DOUBLE and lies below NaN."""
        self.assert_like_duckdb("BIGINT", self.BIGINTS, self.FLOAT_CONSTANTS)

    def test_bigint_column_with_bigint_constants(self) -> None:
        """A BIGINT column against BIGINT constants is compared exactly."""
        self.assert_like_duckdb("BIGINT", self.BIGINTS, self.INT_CONSTANTS)


if __name__ == "__main__":
    unittest.main()
