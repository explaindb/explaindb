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
"""Tests for the vectorized operators: batches, selection vectors, filters, joins and sinks."""

import contextlib
import io
import math
import os
import pickle
import tempfile
import unittest
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import duckdb

from system.query_processing.operators import SHJ, Collect, Count, Scan
from system.query_processing.vectorized_operators import (
    PythonBatch,
    VectorizedCollect,
    VectorizedCount,
    VectorizedFilter,
    VectorizedOperator,
    VectorizedScan,
    VectorizedSHJ,
)


class RecordBatches(VectorizedOperator):
    """A sink that keeps every batch pushed to it, so that a test can look at the batches themselves."""

    # the list with the one child operator, never None as __init__ always sets it:
    children: list[VectorizedOperator]

    def __init__(self, child: VectorizedOperator) -> None:
        """Create the sink over a single child.

        :param child: The child operator whose batches are kept.
        """
        super().__init__(None, [child])
        self.batches: list[PythonBatch] = []
        child.set_parent(self)

    def interpret_open(self) -> None:
        """See :meth:`VectorizedOperator.interpret_open`."""
        self.batches = []
        self.children[0].interpret_open()

    def interpret_next(self, batch: PythonBatch) -> None:
        """See :meth:`VectorizedOperator.interpret_next`."""
        self.batches.append(batch)

    def interpret_close(self) -> None:
        """See :meth:`VectorizedOperator.interpret_close`."""
        self.children[0].interpret_close()

    def dump(self, indent: int = 0) -> None:
        """See :meth:`VectorizedOperator.dump`."""
        print(self.indent_(indent) + "RecordBatches")
        self.children[0].dump(indent + 2)


class CloseSpy(VectorizedOperator):
    """A source that pushes nothing and remembers whether it was closed, so that a test can see a close arrive."""

    def __init__(self) -> None:
        """Create the source, not closed yet."""
        super().__init__(None, None)
        self.closed: bool = False

    def interpret_open(self) -> None:
        """See :meth:`VectorizedOperator.interpret_open`; pushes no batch."""

    def interpret_next(self, batch: PythonBatch) -> None:
        """See :meth:`VectorizedOperator.interpret_next`; unreachable for a source."""
        raise AssertionError("Expected to be unreachable")

    def interpret_close(self) -> None:
        """See :meth:`VectorizedOperator.interpret_close`; remembers the call."""
        self.closed = True

    def dump(self, indent: int = 0) -> None:
        """See :meth:`VectorizedOperator.dump`."""
        print(self.indent_(indent) + "CloseSpy")


class BatchSource(VectorizedOperator):
    """A source that pushes given batches, as they are, and counts how often it was closed.

    A test uses it to push batches with a selection vector into a join, which a scan never pushes.
    """

    def __init__(self, batches: list[PythonBatch]) -> None:
        """Create the source, not closed yet.

        :param batches: The batches to push on every open, in this order.
        """
        super().__init__(None, None)
        self.batches: list[PythonBatch] = batches
        self.closes: int = 0

    def interpret_open(self) -> None:
        """See :meth:`VectorizedOperator.interpret_open`; pushes the given batches to the parent."""
        assert self.parent is not None
        for batch in self.batches:
            self.parent.interpret_next(batch)

    def interpret_next(self, batch: PythonBatch) -> None:
        """See :meth:`VectorizedOperator.interpret_next`; unreachable for a source."""
        raise AssertionError("Expected to be unreachable")

    def interpret_close(self) -> None:
        """See :meth:`VectorizedOperator.interpret_close`; counts the call."""
        self.closes += 1

    def dump(self, indent: int = 0) -> None:
        """See :meth:`VectorizedOperator.dump`."""
        print(self.indent_(indent) + "BatchSource")


def store(tuples: list[dict[str, Any]], folder: str, name: str) -> str:
    """Store ``tuples`` as a pickled list of dicts in ``folder``, the format the scans read.

    :param tuples: The tuples to store.
    :param folder: The folder to store the file in.
    :param name: The name of the file.
    :return: The path of the file.
    """
    path: str = os.path.join(folder, name)
    with open(path, "wb") as f:
        pickle.dump(tuples, f)
    return path


class VectorizedOperatorsTest(unittest.TestCase):
    """Runs small plans of vectorized operators over a stored relation of five tuples."""

    # five tuples with an int, a str and a float column; ``price`` is NULL in the fourth tuple:
    TUPLES: list[dict[str, Any]] = [
        {"id": 1, "name": "apple", "price": 1.5},
        {"id": 2, "name": "pear", "price": 3.0},
        {"id": 3, "name": "plum", "price": 0.5},
        {"id": 4, "name": "kiwi", "price": None},
        {"id": 5, "name": "fig", "price": 2.0},
    ]

    def setUp(self) -> None:
        """Store :attr:`TUPLES` as a pickled list of dicts in a temporary folder."""
        self._folder: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        self.file: str = store(self.TUPLES, self._folder.name, "fruit.pkl")

    def tearDown(self) -> None:
        """Remove the temporary folder."""
        self._folder.cleanup()

    def run_plan(self, sink: VectorizedOperator) -> None:
        """Open and close the plan with the sink ``sink`` at its root.

        :param sink: The root of the plan.
        """
        sink.interpret_open()
        sink.interpret_close()

    def test_scan_cuts_the_input_into_batches(self) -> None:
        """A scan pushes batches of ``batch_size`` rows, the last one smaller, stored column by column."""
        # five tuples in batches of two:
        plan: RecordBatches = RecordBatches(VectorizedScan(self.file, batch_size=2))
        self.run_plan(plan)

        # three batches of 2, 2 and 1 rows, with all rows alive:
        self.assertEqual([b.num_rows() for b in plan.batches], [2, 2, 1])
        self.assertEqual([b.sel for b in plan.batches], [None, None, None])

        # the first batch holds the first two tuples as columns:
        self.assertEqual(
            plan.batches[0].columns,
            {"id": [1, 2], "name": ["apple", "pear"], "price": [1.5, 3.0]},
        )

    def test_bounded_scan_ends_inside_a_batch(self) -> None:
        """A scan bounded to 3 tuples with batches of two pushes a full batch and one of a single row."""
        plan: RecordBatches = RecordBatches(VectorizedScan(self.file, 3, batch_size=2))
        self.run_plan(plan)
        self.assertEqual([b.columns["id"] for b in plan.batches], [[1, 2], [3]])

    def test_filter_sets_a_selection_vector(self) -> None:
        """A filter pushes the same columns with a selection vector of the qualifying positions of the batch."""
        # filter ``id > 1`` over batches of three rows:
        scan: VectorizedScan = VectorizedScan(self.file, batch_size=3)
        plan: RecordBatches = RecordBatches(VectorizedFilter(scan, "id", ">", 1))
        self.run_plan(plan)

        # the positions are relative to each batch: rows 1 and 2 of the first batch, both rows of the second:
        self.assertEqual([b.sel for b in plan.batches], [[1, 2], [0, 1]])
        self.assertEqual(plan.batches[0].columns["id"], [1, 2, 3])

    def test_filter_does_not_change_its_input_batch(self) -> None:
        """A filter leaves the batch it receives as it was and pushes a new one."""
        # push one batch by hand into a filter whose parent records it:
        columns: dict[str, list[Any]] = {"id": [1, 2, 3]}
        received: PythonBatch = PythonBatch(columns, 3, [0, 1, 2])
        filter_op: VectorizedFilter = VectorizedFilter(
            VectorizedScan(self.file), "id", "!=", 2
        )
        sink: RecordBatches = RecordBatches(filter_op)
        filter_op.interpret_next(received)

        # the received batch keeps its selection vector and columns; the pushed one has its own vector:
        self.assertEqual(received.sel, [0, 1, 2])
        self.assertEqual(received.columns, {"id": [1, 2, 3]})
        self.assertEqual(sink.batches[0].sel, [0, 2])

    def test_filter_over_filter_combines_both_conditions(self) -> None:
        """A filter over a filter keeps only the rows that pass both, compared on strings and floats."""
        # ``name < "pear"`` keeps apple, kiwi and fig; ``price >= 1.5`` then drops kiwi (NULL):
        scan: VectorizedScan = VectorizedScan(self.file, batch_size=2)
        names: VectorizedFilter = VectorizedFilter(scan, "name", "<", "pear")
        plan: VectorizedCollect = VectorizedCollect(
            VectorizedFilter(names, "price", ">=", 1.5)
        )
        self.run_plan(plan)
        self.assertEqual(plan.result, [(1, "apple", 1.5), (5, "fig", 2.0)])

    def test_null_never_qualifies(self) -> None:
        """Every comparison with 2.0 keeps exactly the rows whose price passes it; kiwi (``None``) passes none."""
        # the prices are apple 1.5, pear 3.0, plum 0.5, kiwi None and fig 2.0:
        expected: dict[str, list[str]] = {
            "<": ["apple", "plum"],
            "<=": ["apple", "plum", "fig"],
            ">": ["pear"],
            ">=": ["pear", "fig"],
            "==": ["fig"],
            "!=": ["apple", "pear", "plum"],
        }
        for op, names in expected.items():
            with self.subTest(op=op):
                # batches of two put kiwi next to fig in the last full batch:
                plan: VectorizedCollect = VectorizedCollect(
                    VectorizedFilter(
                        VectorizedScan(self.file, batch_size=2), "price", op, 2.0
                    )
                )
                self.run_plan(plan)
                self.assertEqual([row[1] for row in plan.result], names)

    def test_filter_compares_nan_and_decimal_as_duckdb(self) -> None:
        """A filter keeps DuckDB's rows: NaN is larger than 2 and equals NaN, so ``!= NaN`` drops it, and the
        ``Decimal`` 0.10 equals the ``float`` 0.1, as DuckDB compares a DECIMAL with a DOUBLE as DOUBLE.
        """
        # a DOUBLE column with NaN and NULL and a DECIMAL column, in a file and in DuckDB:
        tuples: list[dict[str, Any]] = [
            {"id": 1, "ratio": math.nan, "total": Decimal("0.10")},
            {"id": 2, "ratio": 3.0, "total": Decimal("0.20")},
            {"id": 3, "ratio": 1.0, "total": Decimal("1.00")},
            {"id": 4, "ratio": None, "total": Decimal("0.30")},
        ]
        path: str = store(tuples, self._folder.name, "ratios.pkl")
        connection: duckdb.DuckDBPyConnection = duckdb.connect(":memory:")
        self.addCleanup(connection.close)
        connection.execute(
            "CREATE TABLE r (id INTEGER, ratio DOUBLE, total DECIMAL(15, 2))"
        )
        connection.executemany(
            "INSERT INTO r VALUES (?, ?, ?)",
            [(t["id"], t["ratio"], t["total"]) for t in tuples],
        )

        # (column, operator, constant, the ids DuckDB keeps):
        cases: list[tuple[str, str, float, list[int]]] = [
            ("ratio", ">", 2.0, [1, 2]),
            ("ratio", "==", math.nan, [1]),
            ("ratio", "!=", math.nan, [2, 3]),
            ("total", "==", 0.1, [1]),
        ]
        for column, op, constant, ids in cases:
            with self.subTest(column=column, op=op, constant=constant):
                # DuckDB keeps these rows:
                symbol: str = {"==": "=", "!=": "<>"}.get(op, op)
                rows: list[tuple[Any, ...]] = connection.execute(
                    f"SELECT id FROM r WHERE {column} {symbol} ? ORDER BY id",
                    [constant],
                ).fetchall()
                self.assertEqual([row[0] for row in rows], ids)

                # so does the filter, over batches of two:
                plan: VectorizedCollect = VectorizedCollect(
                    VectorizedFilter(
                        VectorizedScan(path, batch_size=2), column, op, constant
                    )
                )
                self.run_plan(plan)
                self.assertEqual([row[0] for row in plan.result], ids)

    def test_collect_returns_the_rows_of_collect(self) -> None:
        """The vectorized collect returns exactly the rows of the tuple-at-a-time collect."""
        # the same file, read tuple at a time and in batches of two:
        tuple_plan: Collect = Collect(Scan(self.file))
        tuple_plan.interpret_open()
        tuple_plan.interpret_close()
        plan: VectorizedCollect = VectorizedCollect(
            VectorizedScan(self.file, batch_size=2)
        )
        self.run_plan(plan)

        # the same rows, and every value has the same type (``==`` alone would let 1 and 1.0 pass):
        self.assertEqual(plan.result, tuple_plan.result)
        self.assertEqual(
            [[type(value) for value in row] for row in plan.result],
            [[type(value) for value in row] for row in tuple_plan.result],
        )

    def test_count_counts_the_alive_rows(self) -> None:
        """Count adds up the alive rows of all batches, not the rows stored in them."""
        # ``id <= 4`` keeps four of the five tuples, spread over batches of three:
        plan: VectorizedCount = VectorizedCount(
            VectorizedFilter(VectorizedScan(self.file, batch_size=3), "id", "<=", 4)
        )
        self.run_plan(plan)
        self.assertEqual(plan.num_tuples, 4)

    def test_plan_opened_twice(self) -> None:
        """A plan object that is opened twice returns the same rows both times."""
        plan: VectorizedCollect = VectorizedCollect(
            VectorizedScan(self.file, batch_size=2)
        )
        # a copy of the first result, so that a second run cannot change it:
        self.run_plan(plan)
        first: list[tuple[Any, ...]] = list(plan.result)
        self.assertEqual(len(first), 5)
        self.assertEqual([row[0] for row in first], [1, 2, 3, 4, 5])

        # the second run returns the same five rows, not ten:
        self.run_plan(plan)
        self.assertEqual(plan.result, first)

    def test_dump(self) -> None:
        """Dump prints the plan from the root down, each child indented by two more spaces."""
        plan: VectorizedCollect = VectorizedCollect(
            VectorizedFilter(VectorizedScan("r.pkl", 3, batch_size=2), "id", "<", 2)
        )
        out: io.StringIO = io.StringIO()
        with contextlib.redirect_stdout(out):
            plan.dump()
        self.assertEqual(
            out.getvalue().splitlines(),
            [
                "VectorizedCollect",
                "  VectorizedFilter on `id < 2`",
                "    VectorizedScan(r.pkl, 3, batch_size=2)",
            ],
        )

    def test_tuples_without_columns(self) -> None:
        """Tuples without any column are rows, too: collect returns one empty tuple and count one per tuple."""
        # three tuples ``{}``, read tuple at a time and in batches of two:
        path: str = store([{}, {}, {}], self._folder.name, "empty_tuples.pkl")
        tuple_collect: Collect = Collect(Scan(path))
        tuple_collect.interpret_open()
        tuple_count: Count = Count(Scan(path))
        tuple_count.interpret_open()
        collect: VectorizedCollect = VectorizedCollect(
            VectorizedScan(path, batch_size=2)
        )
        self.run_plan(collect)
        count: VectorizedCount = VectorizedCount(VectorizedScan(path, batch_size=2))
        self.run_plan(count)

        # both models see three empty rows:
        self.assertEqual(collect.result, [(), (), ()])
        self.assertEqual(collect.result, tuple_collect.result)
        self.assertEqual(count.num_tuples, 3)
        self.assertEqual(count.num_tuples, tuple_count.num_tuples)

    def test_bounds_read_as_many_tuples_as_scan(self) -> None:
        """Every bound reads exactly as many tuples as the tuple scan: none for nan, -inf, 0 or less."""
        for bound, expected_count in (
            (math.nan, 0),
            (-math.inf, 0),
            (-1, 0),
            (0, 0),
            (0.5, 1),
            (2.5, 3),
            (3, 3),
            (100, 5),
            (math.inf, 5),
        ):
            with self.subTest(num_tuples=bound):
                # the tuple scan gives the reference rows:
                tuple_plan: Collect = Collect(Scan(self.file, bound))
                tuple_plan.interpret_open()
                self.assertEqual(len(tuple_plan.result), expected_count)

                # the vectorized scan reads the same rows, in batches of two:
                plan: VectorizedCollect = VectorizedCollect(
                    VectorizedScan(self.file, bound, batch_size=2)
                )
                self.run_plan(plan)
                self.assertEqual(plan.result, tuple_plan.result)

    def test_columns_must_agree_over_the_whole_input(self) -> None:
        """A tuple with other columns, or the same columns in another order, raises for every batch size."""
        cases: dict[str, list[dict[str, Any]]] = {
            "other columns": [{"a": 1, "b": 2}, {"a": 3, "c": 4}],
            "other order": [{"a": 1, "b": 2}, {"b": 4, "a": 3}],
        }
        for case, tuples in cases.items():
            path: str = store(tuples, self._folder.name, "mixed.pkl")
            # with batch size 1 the two tuples land in different batches, with 2 in the same one:
            for batch_size in (1, 2):
                with self.subTest(case=case, batch_size=batch_size):
                    plan: RecordBatches = RecordBatches(
                        VectorizedScan(path, batch_size=batch_size)
                    )
                    with self.assertRaises(ValueError):
                        plan.interpret_open()

                    # the check runs before any batch is pushed:
                    self.assertEqual(plan.batches, [])

    def test_columns_are_checked_only_for_the_tuples_read(self) -> None:
        """A bounded scan checks only the tuples it reads, so a different tuple behind the bound does no harm."""
        path: str = store([{"a": 1}, {"b": 2}], self._folder.name, "mixed.pkl")
        plan: VectorizedCollect = VectorizedCollect(VectorizedScan(path, 1))
        self.run_plan(plan)
        self.assertEqual(plan.result, [(1,)])

    def test_batch_size_must_be_positive(self) -> None:
        """A batch size of 0 or less raises a ``ValueError``."""
        for batch_size in (0, -1):
            with self.subTest(batch_size=batch_size):
                with self.assertRaises(ValueError):
                    VectorizedScan(self.file, batch_size=batch_size)

    def test_batch_size_must_be_an_int(self) -> None:
        """A batch size that is no int raises a ``TypeError``, also a bool, which Python counts as an int."""
        for batch_size in (True, False, 1.5):
            with self.subTest(batch_size=batch_size):
                with self.assertRaises(TypeError):
                    VectorizedScan(self.file, batch_size=batch_size)  # type: ignore[arg-type]

    def test_constant_must_be_int_float_or_str(self) -> None:
        """A bool or ``None`` as constant raises a ``TypeError``; an int, a float and a str are accepted."""
        for constant in (True, False, None, [1]):
            with self.subTest(constant=constant):
                with self.assertRaises(TypeError):
                    VectorizedFilter(VectorizedScan(self.file), "id", "<", constant)  # type: ignore[arg-type]

        # the accepted types keep the constant as it is:
        for constant in (1, 1.5, "a"):
            with self.subTest(constant=constant):
                filter_op: VectorizedFilter = VectorizedFilter(
                    VectorizedScan(self.file), "id", "<", constant
                )
                self.assertEqual(filter_op.constant, constant)

    def test_unknown_operator(self) -> None:
        """An operator other than the six comparisons raises a ``ValueError``."""
        for op in ("=", "<>", "in", ""):
            with self.subTest(op=op):
                with self.assertRaises(ValueError):
                    VectorizedFilter(VectorizedScan(self.file), "id", op, 1)

    def test_filter_drops_a_whole_batch(self) -> None:
        """A batch in which no row qualifies is not pushed at all."""
        # ``id > 2`` over batches of two drops the whole first batch (ids 1 and 2):
        scan: VectorizedScan = VectorizedScan(self.file, batch_size=2)
        plan: RecordBatches = RecordBatches(VectorizedFilter(scan, "id", ">", 2))
        self.run_plan(plan)

        # only the second and the third batch arrive, with all their rows alive:
        self.assertEqual([b.columns["id"] for b in plan.batches], [[3, 4], [5]])
        self.assertEqual([b.sel for b in plan.batches], [[0, 1], [0]])

    def test_close_reaches_the_source(self) -> None:
        """Closing the root of a plan closes every operator down to the source."""
        sinks: dict[str, type[VectorizedCollect] | type[VectorizedCount]] = {
            "collect": VectorizedCollect,
            "count": VectorizedCount,
        }
        for name, sink in sinks.items():
            with self.subTest(sink=name):
                # a sink over a filter over the spy:
                spy: CloseSpy = CloseSpy()
                plan: VectorizedOperator = sink(VectorizedFilter(spy, "id", "<", 1))
                plan.interpret_open()
                self.assertFalse(spy.closed)

                # the close passes through the filter down to the spy:
                plan.interpret_close()
                self.assertTrue(spy.closed)

    def test_count_opened_twice(self) -> None:
        """A count that is opened twice counts the rows of one run only."""
        plan: VectorizedCount = VectorizedCount(VectorizedScan(self.file, batch_size=2))
        self.run_plan(plan)
        self.run_plan(plan)
        self.assertEqual(plan.num_tuples, 5)

    def test_dump_of_count_and_unbounded_scan(self) -> None:
        """Dump shows a count, a filter with a string constant in quotes and a scan without a bound."""
        plan: VectorizedCount = VectorizedCount(
            VectorizedFilter(VectorizedScan("r.pkl"), "name", ">=", "m")
        )
        out: io.StringIO = io.StringIO()
        with contextlib.redirect_stdout(out):
            plan.dump()
        self.assertEqual(
            out.getvalue().splitlines(),
            [
                "VectorizedCount",
                "  VectorizedFilter on `name >= 'm'`",
                "    VectorizedScan(r.pkl, batch_size=1024)",
            ],
        )

    def test_a_source_receives_no_batch(self) -> None:
        """Pushing a batch into a scan is a programming error, as a source has no child."""
        with self.assertRaises(AssertionError):
            VectorizedScan(self.file).interpret_next(PythonBatch({}, 0))

    def test_empty_input_pushes_no_batch(self) -> None:
        """A scan over a relation without tuples pushes no batch at all, not even an empty one."""
        path: str = store([], self._folder.name, "empty.pkl")
        plan: RecordBatches = RecordBatches(VectorizedScan(path, batch_size=2))
        self.run_plan(plan)
        self.assertEqual(plan.batches, [])

    def test_filter_looks_only_at_alive_rows(self) -> None:
        """A filter keeps only positions of the received selection vector, even if other rows would qualify."""
        # rows 1 and 3 (ids 2 and 4) are alive; ids 1 and 3 would pass ``id != 2`` but are not alive:
        columns: dict[str, list[Any]] = {"id": [1, 2, 3, 4]}
        received: PythonBatch = PythonBatch(columns, 4, [1, 3])
        filter_op: VectorizedFilter = VectorizedFilter(
            VectorizedScan(self.file), "id", "!=", 2
        )
        sink: RecordBatches = RecordBatches(filter_op)
        filter_op.interpret_next(received)

        # only row 3 is pushed, and the received batch keeps its vector and columns:
        self.assertEqual([b.sel for b in sink.batches], [[3]])
        self.assertEqual(received.sel, [1, 3])
        self.assertEqual(received.columns, {"id": [1, 2, 3, 4]})

    def test_join_matches_rows_on_the_join_columns(self) -> None:
        """A join pushes one row per pair of matching rows, in probe order, with the probe columns first."""
        # three orders, two of them for apple (id 1), one for a fruit that does not exist (id 9):
        orders: str = store(
            [
                {"order": 10, "fruit": 1},
                {"order": 11, "fruit": 9},
                {"order": 12, "fruit": 1},
            ],
            self._folder.name,
            "orders.pkl",
        )

        # build on the fruit, probe with the orders:
        plan: VectorizedCollect = VectorizedCollect(
            VectorizedSHJ(
                VectorizedScan(self.file, batch_size=2),
                VectorizedScan(orders, batch_size=2),
                "id",
                "fruit",
            )
        )
        self.run_plan(plan)

        # the columns of the order come first, then those of the fruit; order 11 finds no fruit:
        self.assertEqual(
            plan.result,
            [(10, 1, 1, "apple", 1.5), (12, 1, 1, "apple", 1.5)],
        )

    def test_join_with_a_shared_column_name(self) -> None:
        """A column on both sides keeps its position from the probe side and takes its value from the build side.

        This is what ``probe | build`` gives in ``SHJ``. Within one key, the rows come in build order.
        """
        # both sides have the columns ``key`` and ``name``; the build side has two rows with key 1:
        build: str = store(
            [
                {"key": 1, "name": "bone", "size": 5},
                {"key": 2, "name": "btwo", "size": 6},
                {"key": 1, "name": "bthree", "size": 7},
            ],
            self._folder.name,
            "build.pkl",
        )
        probe: str = store(
            [{"name": "pone", "key": 1}, {"name": "ptwo", "key": 2}],
            self._folder.name,
            "probe.pkl",
        )
        plan: VectorizedCollect = VectorizedCollect(
            VectorizedSHJ(VectorizedScan(build), VectorizedScan(probe), "key", "key")
        )
        self.run_plan(plan)

        # columns (name, key, size): the probe order of name and key, then size; name comes from the build side:
        self.assertEqual(
            plan.result,
            [("bone", 1, 5), ("bthree", 1, 7), ("btwo", 2, 6)],
        )

    def test_join_pushes_batches_of_at_most_batch_size_rows(self) -> None:
        """A probe batch with more matches than ``batch_size`` pushes them in several batches, in order."""
        # five build rows with the same key, one probe row that matches all of them:
        build: str = store(
            [{"key": 0, "n": n} for n in range(5)], self._folder.name, "build.pkl"
        )
        probe: str = store([{"key": 0}], self._folder.name, "probe.pkl")
        plan: RecordBatches = RecordBatches(
            VectorizedSHJ(VectorizedScan(build), VectorizedScan(probe), "key", "key", 2)
        )
        self.run_plan(plan)

        # five joined rows in batches of 2, 2 and 1 rows:
        self.assertEqual([b.columns["n"] for b in plan.batches], [[0, 1], [2, 3], [4]])

    def test_join_with_exactly_full_batches_pushes_no_empty_batch(self) -> None:
        """A probe batch whose matches fill whole batches pushes just these, without an empty batch at the end."""
        # four build rows with the same key, one probe row that matches all of them:
        build: str = store(
            [{"key": 0, "n": n} for n in range(4)], self._folder.name, "build.pkl"
        )
        probe: str = store([{"key": 0}], self._folder.name, "probe.pkl")
        plan: RecordBatches = RecordBatches(
            VectorizedSHJ(VectorizedScan(build), VectorizedScan(probe), "key", "key", 2)
        )
        self.run_plan(plan)

        # four joined rows in exactly two full batches of 2 rows:
        self.assertEqual([b.columns["n"] for b in plan.batches], [[0, 1], [2, 3]])

    def test_dump_of_join(self) -> None:
        """Dump shows a join with its join columns and batch size, the build side above the probe side."""
        plan: VectorizedSHJ = VectorizedSHJ(
            VectorizedScan("a.pkl"), VectorizedScan("b.pkl"), "x", "y"
        )
        out: io.StringIO = io.StringIO()
        with contextlib.redirect_stdout(out):
            plan.dump()
        self.assertEqual(
            out.getvalue().splitlines(),
            [
                "VectorizedSHJ on `x=y`, batch_size=1024",
                "  VectorizedScan(a.pkl, batch_size=1024)",
                "  VectorizedScan(b.pkl, batch_size=1024)",
            ],
        )

    def test_join_batch_size_must_be_positive(self) -> None:
        """A join with a batch size of 0 or less raises a ``ValueError``."""
        for batch_size in (0, -1):
            with self.subTest(batch_size=batch_size):
                with self.assertRaises(ValueError):
                    VectorizedSHJ(
                        VectorizedScan(self.file),
                        VectorizedScan(self.file),
                        "id",
                        "id",
                        batch_size,
                    )

    def test_join_batch_size_must_be_an_int(self) -> None:
        """A join with a batch size that is no int, also a bool, raises a ``TypeError``."""
        for batch_size in (True, False, 1.5):
            with self.subTest(batch_size=batch_size):
                with self.assertRaises(TypeError):
                    VectorizedSHJ(
                        VectorizedScan(self.file),
                        VectorizedScan(self.file),
                        "id",
                        "id",
                        batch_size,  # type: ignore[arg-type]
                    )

    def test_join_probes_only_alive_rows(self) -> None:
        """Only the alive rows of a probe batch join, even if a dead row has a matching key."""
        # the build side has the keys 1, 2 and 3; of the probe rows with keys 1, 2 and 3 only 1 and 3 are alive:
        build: BatchSource = BatchSource(
            [PythonBatch({"k": [1, 2, 3], "b": ["x", "y", "z"]}, 3)]
        )
        probe: BatchSource = BatchSource(
            [PythonBatch({"k": [1, 2, 3], "p": [10, 20, 30]}, 3, [0, 2])]
        )
        plan: VectorizedCollect = VectorizedCollect(
            VectorizedSHJ(build, probe, "k", "k")
        )
        self.run_plan(plan)

        # the dead probe row with key 2 finds no partner:
        self.assertEqual(plan.result, [(1, 10, "x"), (3, 30, "z")])

    def test_join_builds_only_alive_rows(self) -> None:
        """Only the alive rows of a build batch go into the hash table, even if a dead row has a matching key."""
        # the build rows with keys 1, 2 and 3, of which only 2 is alive; the probe side has all three keys:
        build: BatchSource = BatchSource(
            [PythonBatch({"k": [1, 2, 3], "b": ["x", "y", "z"]}, 3, [1])]
        )
        probe: BatchSource = BatchSource(
            [PythonBatch({"k": [1, 2, 3], "p": [10, 20, 30]}, 3)]
        )
        plan: VectorizedCollect = VectorizedCollect(
            VectorizedSHJ(build, probe, "k", "k")
        )
        self.run_plan(plan)

        # only key 2 is in the hash table:
        self.assertEqual(plan.result, [(2, 20, "y")])

    def test_join_builds_all_columns_of_the_alive_rows(self) -> None:
        """Each alive row of a build batch joins with the values of all its build columns at its own position."""
        # four build rows with three build-only columns, of which rows 1 and 3 are alive:
        build: BatchSource = BatchSource(
            [
                PythonBatch(
                    {
                        "k": [1, 2, 3, 4],
                        "a": ["w", "x", "y", "z"],
                        "b": [10, 20, 30, 40],
                        "c": [0.1, 0.2, 0.3, 0.4],
                    },
                    4,
                    [1, 3],
                )
            ]
        )
        # the probe side has all four keys:
        probe: BatchSource = BatchSource([PythonBatch({"k": [1, 2, 3, 4]}, 4)])
        plan: RecordBatches = RecordBatches(VectorizedSHJ(build, probe, "k", "k"))
        self.run_plan(plan)

        # one batch with the rows of keys 2 and 4, each with the values of its own build row:
        self.assertEqual(len(plan.batches), 1)
        self.assertEqual(
            plan.batches[0].columns,
            {"k": [2, 4], "a": ["x", "z"], "b": [20, 40], "c": [0.2, 0.4]},
        )

    def test_join_matches_none_with_none(self) -> None:
        """``None`` joins ``None``, as in ``SHJ``; this differs from SQL, where ``NULL`` joins nothing."""
        # one build and one probe row with the key None, and a build row with key 1 that finds no partner:
        build: str = store(
            [{"k": None, "b": "x"}, {"k": 1, "b": "y"}], self._folder.name, "build.pkl"
        )
        probe: str = store([{"k": None, "p": 10}], self._folder.name, "probe.pkl")

        # the tuple join gives the reference rows:
        tuple_plan: Collect = Collect(SHJ(Scan(build), Scan(probe), "k", "k"))
        tuple_plan.interpret_open()
        tuple_plan.interpret_close()

        # the vectorized join returns the same single row:
        plan: VectorizedCollect = VectorizedCollect(
            VectorizedSHJ(VectorizedScan(build), VectorizedScan(probe), "k", "k")
        )
        self.run_plan(plan)
        self.assertEqual(plan.result, [(None, 10, "x")])
        self.assertEqual(plan.result, tuple_plan.result)

    def test_join_matches_nan_with_nan(self) -> None:
        """Two distinct NaN objects join, on a key of one column and on a key of two columns, as in ``SHJ`` and
        in DuckDB; Python's dict alone would keep them apart."""
        # each NaN is a float object of its own, and a build row with key 1.5 finds no partner:
        build: str = store(
            [{"k": float("nan"), "t": 1, "b": "x"}, {"k": 1.5, "t": 1, "b": "y"}],
            self._folder.name,
            "build.pkl",
        )
        probe: str = store(
            [
                {"k": float("nan"), "t": 1, "p": 10},
                {"k": float("nan"), "t": 2, "p": 20},
            ],
            self._folder.name,
            "probe.pkl",
        )

        for keys in ("k", ["k", "t"]):
            with self.subTest(keys=keys):
                # the tuple join gives the reference rows:
                tuple_plan: Collect = Collect(SHJ(Scan(build), Scan(probe), keys, keys))
                tuple_plan.interpret_open()
                tuple_plan.interpret_close()

                # the vectorized join returns the same rows, both probe rows on k alone, the first on k and t:
                plan: VectorizedCollect = VectorizedCollect(
                    VectorizedSHJ(
                        VectorizedScan(build), VectorizedScan(probe), keys, keys
                    )
                )
                self.run_plan(plan)
                self.assertEqual(
                    [(row[2], row[3]) for row in plan.result],
                    [(10, "x"), (20, "x")] if keys == "k" else [(10, "x")],
                )
                self.assertEqual(
                    [(row[2], row[3]) for row in tuple_plan.result],
                    [(row[2], row[3]) for row in plan.result],
                )

    def test_join_on_a_composite_key_across_batch_boundaries(self) -> None:
        """A join on a key of two columns finds every match even if the matching rows of both sides lie in
        different batches, and returns the rows of ``SHJ``."""
        # five build and five probe rows; the keys (1, 1) and (2, 1) appear in several batches of two rows:
        build: str = store(
            [
                {"x": 1, "y": 1, "b": "b0"},
                {"x": 1, "y": 2, "b": "b1"},
                {"x": 2, "y": 1, "b": "b2"},
                {"x": 3, "y": 3, "b": "b3"},
                {"x": 1, "y": 1, "b": "b4"},
            ],
            self._folder.name,
            "build.pkl",
        )
        probe: str = store(
            [
                {"u": 2, "v": 1, "p": 0},
                {"u": 9, "v": 9, "p": 1},
                {"u": 1, "v": 2, "p": 2},
                {"u": 2, "v": 2, "p": 3},
                {"u": 1, "v": 1, "p": 4},
            ],
            self._folder.name,
            "probe.pkl",
        )

        # the tuple join gives the reference rows:
        tuple_plan: Collect = Collect(
            SHJ(Scan(build), Scan(probe), ("x", "y"), ("u", "v"))
        )
        tuple_plan.interpret_open()
        tuple_plan.interpret_close()

        # scans and join with batches of two rows:
        plan: VectorizedCollect = VectorizedCollect(
            VectorizedSHJ(
                VectorizedScan(build, batch_size=2),
                VectorizedScan(probe, batch_size=2),
                ("x", "y"),
                ("u", "v"),
                2,
            )
        )
        self.run_plan(plan)

        # probe 0 meets b2, probe 2 meets b1, probe 4 meets b0 and b4; probe 1 and 3 meet nothing:
        self.assertEqual(
            plan.result,
            [
                (2, 1, 0, 2, 1, "b2"),
                (1, 2, 2, 1, 2, "b1"),
                (1, 1, 4, 1, 1, "b0"),
                (1, 1, 4, 1, 1, "b4"),
            ],
        )
        self.assertEqual(plan.result, tuple_plan.result)

    def test_join_on_a_composite_key_looks_only_at_alive_rows(self) -> None:
        """On a key of two columns, only the alive rows of a build batch and of a probe batch join, even if a dead
        row has a matching key."""
        # the build rows with keys (1, 1), (1, 2) and (2, 2), of which (1, 2) is dead:
        build: BatchSource = BatchSource(
            [
                PythonBatch(
                    {"x": [1, 1, 2], "y": [1, 2, 2], "b": ["p", "q", "r"]}, 3, [0, 2]
                )
            ]
        )
        # the probe rows with the same keys, of which (2, 2) is dead:
        probe: BatchSource = BatchSource(
            [
                PythonBatch(
                    {"u": [1, 1, 2], "v": [1, 2, 2], "n": [10, 20, 30]}, 3, [0, 1]
                )
            ]
        )
        plan: VectorizedCollect = VectorizedCollect(
            VectorizedSHJ(build, probe, ("x", "y"), ("u", "v"))
        )
        self.run_plan(plan)

        # only (1, 1) is alive on both sides:
        self.assertEqual(plan.result, [(1, 1, 10, 1, 1, "p")])

    def test_dump_of_joins_on_keys_of_one_and_of_two_columns(self) -> None:
        """Dump shows a key given as a tuple of one name like a single name, and a key of two columns as the pairs
        of columns in order, joined by ``AND``."""
        cases: dict[str, tuple[Any, Any, str]] = {
            "tuple of one name": (
                ("x",),
                ["y"],
                "VectorizedSHJ on `x=y`, batch_size=4",
            ),
            "two columns": (
                ("x", "z"),
                ["y", "w"],
                "VectorizedSHJ on `x=y AND z=w`, batch_size=4",
            ),
        }
        # the join gets batch_size=4 and the scans keep the default 1024, so dump shows the join's own batch size:
        for case, (left, right, first_line) in cases.items():
            with self.subTest(case=case):
                plan: VectorizedSHJ = VectorizedSHJ(
                    VectorizedScan("a.pkl"), VectorizedScan("b.pkl"), left, right, 4
                )

                # capture what dump prints:
                out: io.StringIO = io.StringIO()
                with contextlib.redirect_stdout(out):
                    plan.dump()
                self.assertEqual(
                    out.getvalue().splitlines(),
                    [
                        first_line,
                        "  VectorizedScan(a.pkl, batch_size=1024)",
                        "  VectorizedScan(b.pkl, batch_size=1024)",
                    ],
                )

    def test_both_joins_check_their_keys(self) -> None:
        """``SHJ`` and ``VectorizedSHJ`` refuse a key that is no column name or list or tuple of names, a name that
        is not exactly a ``str``, an empty key and keys of different lengths, each with a message naming the
        reason."""

        class Name(str):
            """A subclass of str, which a join refuses as a column name."""

        # each case gives the left and the right key, the expected exception and its message as a regex:
        cases: dict[str, tuple[Any, Any, type[Exception], str]] = {
            "str subclass": (
                Name("x"),
                "y",
                TypeError,
                r"of the left join key must be a str",
            ),
            "str subclass in a list": (
                "x",
                ["y", Name("z")],
                TypeError,
                r"of the right join key must be a str",
            ),
            "str subclass in a tuple": (
                (Name("x"),),
                ("y",),
                TypeError,
                r"of the left join key must be a str",
            ),
            "int in a list": ([1], ["y"], TypeError, r"must be a str, not 1$"),
            "bytes in a tuple": (
                ("x",),
                (b"y",),
                TypeError,
                r"must be a str, not b'y'$",
            ),
            "empty list": ([], "y", ValueError, r"^the left join key has no column$"),
            "empty tuple": ("x", (), ValueError, r"^the right join key has no column$"),
            "set": ({"x"}, "y", TypeError, r"^the left join key must be a column name"),
            "generator": (
                "x",
                (name for name in ["y"]),
                TypeError,
                r"^the right join key must be a column name",
            ),
            "None": (None, "y", TypeError, r"^the left join key must be a column name"),
            "different lengths": (
                ("x", "z"),
                "y",
                ValueError,
                r"^the join keys have 2 and 1 columns",
            ),
        }
        joins: dict[str, Callable[[Any, Any], object]] = {
            "SHJ": lambda left, right: SHJ(Scan("a.pkl"), Scan("b.pkl"), left, right),
            "VectorizedSHJ": lambda left, right: VectorizedSHJ(
                VectorizedScan("a.pkl"), VectorizedScan("b.pkl"), left, right
            ),
        }

        # every join raises the same exception for every case:
        for join, build in joins.items():
            for case, (left, right, error, message) in cases.items():
                with self.subTest(join=join, case=case):
                    with self.assertRaisesRegex(error, message):
                        build(left, right)

    def test_changing_the_key_list_after_creating_a_join_changes_nothing(self) -> None:
        """Both joins copy a key given as a list, so changing the list afterwards changes neither the key columns
        of the join nor its rows."""
        # the build side joins on (id, name); the probe side holds one matching and one other tuple:
        probe: str = store(
            [{"fid": 2, "fname": "pear"}, {"fid": 2, "fname": "plum"}],
            self._folder.name,
            "probe.pkl",
        )
        for kind in ("SHJ", "VectorizedSHJ"):
            with self.subTest(join=kind):
                left: list[str] = ["id", "name"]
                right: list[str] = ["fid", "fname"]
                join: SHJ | VectorizedSHJ
                plan: Collect | VectorizedCollect
                if kind == "SHJ":
                    join = SHJ(Scan(self.file), Scan(probe), left, right)
                    plan = Collect(join)
                else:
                    join = VectorizedSHJ(
                        VectorizedScan(self.file), VectorizedScan(probe), left, right
                    )
                    plan = VectorizedCollect(join)

                # change both lists after the join was created:
                left[1] = "price"
                right.append("fid")

                # the join keeps its own tuples of the original names:
                self.assertEqual(join.left_attrs, ("id", "name"))
                self.assertEqual(join.right_attrs, ("fid", "fname"))

                # it still joins on (id, name) = (fid, fname), so only pear matches:
                plan.interpret_open()
                plan.interpret_close()
                self.assertEqual(plan.result, [(2, "pear", 2, "pear", 3.0)])

    def test_join_with_an_empty_side_pushes_nothing(self) -> None:
        """A join whose build or probe side is empty pushes no batch at all, not even an empty one."""
        empty: str = store([], self._folder.name, "empty.pkl")
        cases: dict[str, tuple[str, str]] = {
            "empty build side": (empty, self.file),
            "empty probe side": (self.file, empty),
        }
        for case, (build, probe) in cases.items():
            with self.subTest(case=case):
                plan: RecordBatches = RecordBatches(
                    VectorizedSHJ(
                        VectorizedScan(build), VectorizedScan(probe), "id", "id"
                    )
                )
                self.run_plan(plan)
                self.assertEqual(plan.batches, [])

    def test_join_closes_both_children_once(self) -> None:
        """Closing a join closes its build child and its probe child exactly once each."""
        # two sources without batches, so that only the calls of open and close matter:
        build: BatchSource = BatchSource([])
        probe: BatchSource = BatchSource([])
        plan: VectorizedCollect = VectorizedCollect(
            VectorizedSHJ(build, probe, "k", "k")
        )
        plan.interpret_open()
        self.assertEqual((build.closes, probe.closes), (0, 0))

        # the close reaches each child once:
        plan.interpret_close()
        self.assertEqual((build.closes, probe.closes), (1, 1))

    def test_join_opened_twice(self) -> None:
        """A join that is opened twice returns the same rows both times, as it builds a fresh hash table."""
        # the fruit joined with itself on the id: one row per fruit:
        plan: VectorizedCollect = VectorizedCollect(
            VectorizedSHJ(
                VectorizedScan(self.file, batch_size=2),
                VectorizedScan(self.file, batch_size=2),
                "id",
                "id",
            )
        )
        self.run_plan(plan)
        first: list[tuple[Any, ...]] = list(plan.result)
        self.assertEqual([row[0] for row in first], [1, 2, 3, 4, 5])

        # the second run returns the same five rows, not each of them twice:
        self.run_plan(plan)
        self.assertEqual(plan.result, first)


if __name__ == "__main__":
    unittest.main()
