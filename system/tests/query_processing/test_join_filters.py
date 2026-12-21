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
"""Tests for the Bloom filters that a hash join builds and a filter checks."""

import contextlib
import datetime
import io
import math
import os
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from decimal import Decimal
from fractions import Fraction
from typing import Any

import numpy

from system.indexes.bit_sequences import BitListBitSequence
from system.indexes.bloom_filters import BloomFilter
from system.interfaces.query_processing.operators import Operator
from system.query_processing import arithmetic
from system.query_processing.compiled import run_compiled_plan
from system.query_processing.join_filters import (
    BloomJoinFilter,
    InJoinFilter,
    bloom_key,
    bloom_of,
)
from system.query_processing.operators import (
    SHJ,
    Collect,
    Filter,
    Relation,
    Scan,
    TableScan,
)
from system.tests.query_processing.plan_descriptions import (
    Row,
    interpret,
    run_code,
    store_relations,
    typed_rows,
)
from system.tests.query_processing.test_table_scan import small_store

# the keys of the universal hash functions lie in [0, PRIME):
PRIME: int = BloomFilter.UniversalHashIterator.PRIME


def false_positive_rate(build: list[Any], probe: list[Any]) -> float:
    """The share of the probe keys not in ``build`` that pass the Bloom filter of ``build`` (10 bits per key).

    :param build: The keys of the hash table.
    :param probe: The keys to check; those in ``build`` are left out.
    :return: The share of false positives among the absent keys.
    """
    bloom: BloomFilter = bloom_of(set(build), 10)
    present: set[Any] = set(build)
    absent: list[Any] = [key for key in probe if key not in present]
    return sum(bloom.contains_key(bloom_key(key)) for key in absent) / len(absent)


def dump_of(plan: Collect) -> str:
    """The text that :meth:`Collect.dump` prints for a plan.

    :param plan: The plan.
    :return: The printed text.
    """
    output: io.StringIO = io.StringIO()
    with contextlib.redirect_stdout(output):
        plan.dump()
    return output.getvalue()


class BloomKeyTest(unittest.TestCase):
    """``bloom_key`` gives keys that the hash table treats as one the same integer, in every process."""

    def test_equal_numbers_get_the_same_key(self) -> None:
        """An int, a bool, a Decimal and a float that are equal get one key, also negative and huge ones."""
        for group in (
            [1, True, Decimal("1.00"), 1.0],
            [0, False, Decimal("0"), 0.0, -0.0],
            [-1, Decimal("-1"), -1.0],
            [2**70, Decimal(2**70), float(2**70)],
            [Decimal("0.5"), 0.5, Fraction(1, 2)],
            [math.inf, Decimal("Infinity")],
            [-math.inf, Decimal("-Infinity")],
            [5, numpy.int64(5), numpy.float32(5)],
            [1, numpy.True_],
            [1, numpy.timedelta64(1, "D")],
        ):
            with self.subTest(group=group):
                self.assertEqual(len({bloom_key(value) for value in group}), 1)

    def test_keys_lie_in_the_domain_of_the_hash_functions(self) -> None:
        """Every key lies in [0, p), the keys of the universal hash functions."""
        for value in (
            -(2**80),
            -1,
            2**61 - 1,
            2**100,
            -math.inf,
            math.inf,
            1e300,
            Decimal("-123.45"),
            "",
            "Ünïcode \ud800",
            datetime.date(1, 1, 1),
            datetime.date(9999, 12, 31),
            (-5, "x", None),
        ):
            with self.subTest(value=value):
                self.assertTrue(0 <= bloom_key(value) < PRIME)

    def test_nan_and_none_get_fixed_keys(self) -> None:
        """Every NaN, also a Decimal one, gets one key, ``None`` another one."""
        nans: list[Any] = [
            arithmetic.NAN,
            float("nan"),
            Decimal("NaN"),
            Decimal("sNaN"),
            numpy.float64("nan"),
        ]
        self.assertEqual(len({bloom_key(nan) for nan in nans}), 1)
        self.assertNotEqual(bloom_key(None), bloom_key(arithmetic.NAN))

    def test_tuples_combine_their_parts_in_order(self) -> None:
        """A key of several columns depends on the order of its parts, and equal parts give the same key."""
        # the order of the parts matters:
        self.assertNotEqual(bloom_key((1, 2)), bloom_key((2, 1)))
        # equal parts of different types give the same key:
        self.assertEqual(bloom_key((1, "a")), bloom_key((Decimal("1.0"), "a")))

    def test_other_types_share_one_key(self) -> None:
        """A value of a type without a key of its own, e.g. a datetime or bytes, gets one fixed key."""
        others: list[Any] = [datetime.datetime(2020, 1, 1), b"x", frozenset()]
        self.assertEqual(len({bloom_key(value) for value in others}), 1)
        # a datetime is a date, but is never equal to one, so the date keeps its own key:
        self.assertNotEqual(
            bloom_key(datetime.date(2020, 1, 1)),
            bloom_key(datetime.datetime(2020, 1, 1)),
        )

        # a subclass of date that is no datetime is keyed as the equal date:
        class Day(datetime.date):
            """A date of its own class."""

        self.assertEqual(
            bloom_key(Day(2020, 1, 1)), bloom_key(datetime.date(2020, 1, 1))
        )

    def test_keys_are_the_same_in_another_process(self) -> None:
        """Strings and dates, whose Python hash is randomised per process, get the same keys in another process."""
        values: str = (
            "['Customer#000000001', datetime.date(1995, 3, 15), ('a', 1, None)]"
        )
        script: str = (
            "import datetime\n"
            "from system.query_processing.join_filters import bloom_key\n"
            f"print([bloom_key(v) for v in {values}])\n"
        )
        # run the same keys in two processes with different hash seeds:
        outputs: list[str] = []
        for seed in ("1", "2"):
            environment: dict[str, str] = dict(os.environ, PYTHONHASHSEED=seed)
            completed: subprocess.CompletedProcess[str] = subprocess.run(
                [sys.executable, "-c", script],
                capture_output=True,
                text=True,
                check=True,
                env=environment,
            )
            outputs.append(completed.stdout)
        self.assertEqual(outputs[0], outputs[1])
        self.assertEqual(
            outputs[0],
            str(
                [
                    bloom_key(v)
                    for v in [
                        "Customer#000000001",
                        datetime.date(1995, 3, 15),
                        ("a", 1, None),
                    ]
                ]
            )
            + "\n",
        )


class BloomOfTest(unittest.TestCase):
    """``bloom_of`` builds a filter that passes every key of the hash table and few others."""

    def test_every_key_passes(self) -> None:
        """Keys of every type of the catalog, keys of two columns and ``None`` all pass their own filter."""
        keys: list[Any] = (
            list(range(-50, 50))
            + [Decimal("12.34"), 0.25, True, None, arithmetic.NAN]
            + [f"name {i}" for i in range(50)]
            + [
                datetime.date(1995, 1, 1) + datetime.timedelta(days=i)
                for i in range(50)
            ]
            + [(i, f"s{i}") for i in range(50)]
        )
        bloom: BloomFilter = bloom_of(keys, 10)
        self.assertTrue(all(bloom.contains_key(bloom_key(key)) for key in keys))

    def test_every_equal_key_passes(self) -> None:
        """A key equal to a key of the hash table, but of another type, passes as well."""
        bloom: BloomFilter = bloom_of([1, 2, 3], 10)
        for key in (Decimal("1.00"), 2.0, True):
            with self.subTest(key=key):
                self.assertTrue(bloom.contains_key(bloom_key(key)))

    def test_empty_hash_table_rejects_every_key(self) -> None:
        """The filter of an empty hash table has no bit set, so it rejects every key."""
        bloom: BloomFilter = bloom_of([], 10)
        self.assertFalse(any(bloom.contains_key(bloom_key(key)) for key in range(1000)))

    def test_size_and_number_of_hash_functions(self) -> None:
        """A filter has at least 64 bits and always 7 hash functions for 10 bits per key, also for a single key."""
        one: BloomFilter = bloom_of([42], 10)
        self.assertEqual(one.number_of_available_bits, 64)
        self.assertEqual(one.number_of_hash_functions, 7)
        many: BloomFilter = bloom_of(range(1000), 10)
        self.assertEqual(many.number_of_available_bits, 10_000)
        self.assertEqual(many.number_of_hash_functions, 7)

    def test_false_positive_rate_on_structured_keys(self) -> None:
        """Absent keys pass in less than 2 % of the cases (theory: 0.8 %), also for keys with a regular pattern."""
        n: int = 10_000
        # TPC-H's order keys use the first 8 of every 32 numbers:
        order_keys: list[int] = [i for i in range(4 * n) if i % 32 < 8]
        cases: dict[str, tuple[list[Any], list[Any]]] = {
            "consecutive": (list(range(n)), list(range(n, 3 * n))),
            "every 4th": (list(range(0, 4 * n, 4)), list(range(4 * n))),
            "order keys": (order_keys, list(range(4 * n))),
            "strings": (
                [f"Customer#{i:09d}" for i in range(n)],
                [f"Customer#{i:09d}" for i in range(n, 3 * n)],
            ),
            "dates": (
                [
                    datetime.date(1992, 1, 1) + datetime.timedelta(days=2 * i)
                    for i in range(1000)
                ],
                [
                    datetime.date(1992, 1, 1) + datetime.timedelta(days=i)
                    for i in range(2000)
                ],
            ),
            "pairs": (
                [(i, i % 7) for i in range(n)],
                [(i, (i + 1) % 7) for i in range(n)],
            ),
        }
        for name, (build, probe) in cases.items():
            with self.subTest(name=name):
                self.assertLess(false_positive_rate(build, probe), 0.02)

    def test_from_keys_takes_the_optimal_number_of_hash_functions(self) -> None:
        """Without a number of hash functions, ``from_keys`` takes ln(2) * m / n, rounded up."""
        bloom: BloomFilter = BloomFilter.from_keys(
            [1, 2, 3, 4], 80, BitListBitSequence, BloomFilter.UniversalHashIterator
        )
        self.assertEqual(bloom.number_of_hash_functions, math.ceil(math.log(2) * 20))
        self.assertTrue(all(bloom.contains_key(key) for key in (1, 2, 3, 4)))

        # without keys, m is divided by one key; the filter rejects every key:
        empty: BloomFilter = BloomFilter.from_keys([], 8, BitListBitSequence)
        self.assertEqual(empty.number_of_hash_functions, math.ceil(math.log(2) * 8))
        self.assertFalse(any(empty.contains_key(key) for key in range(100)))

        # a number of hash functions below 1 is refused:
        with self.assertRaises(ValueError):
            BloomFilter.from_keys(
                [1], 64, BitListBitSequence, number_of_hash_functions=0
            )


class BloomJoinFilterTest(unittest.TestCase):
    """The slot and the predicate: checks, errors, equality and text."""

    def test_bits_per_key_are_checked(self) -> None:
        """The bits per key, which become a literal of the generated code, must be an int of at least 1."""
        with self.assertRaises(ValueError):
            BloomJoinFilter("r", 0)
        with self.assertRaises(TypeError):
            BloomJoinFilter("r", 10.0)  # type: ignore[arg-type]

    def test_check_before_fill_raises(self) -> None:
        """A predicate whose slot is not filled raises, and one whose slot is not named does not compile."""
        predicate: InJoinFilter = InJoinFilter(BloomJoinFilter("r"), "a")
        with self.assertRaises(RuntimeError):
            predicate.evaluate({"a": 1})
        with self.assertRaises(RuntimeError):
            predicate.compile()

    def test_fill_resets_the_counters(self) -> None:
        """Filling the slot again counts from zero."""
        slot: BloomJoinFilter = BloomJoinFilter("r")
        predicate: InJoinFilter = InJoinFilter(slot, "a")

        # the first fill, then two checks, one of which passes:
        slot.fill([1])
        predicate.evaluate({"a": 1})
        predicate.evaluate({"a": 2})
        self.assertEqual((slot.checked, slot.passed), (2, 1))

        # a new fill starts with zero:
        slot.fill([2])
        self.assertEqual((slot.checked, slot.passed), (0, 0))
        self.assertTrue(predicate.evaluate({"a": 2}))

    def test_equal_only_for_the_same_slot_and_columns(self) -> None:
        """Two checks are equal if they read the same slot on the same columns, never across slots."""
        first: BloomJoinFilter = BloomJoinFilter("r")
        second: BloomJoinFilter = BloomJoinFilter("r")
        self.assertEqual(InJoinFilter(first, "a"), InJoinFilter(first, ["a"]))
        self.assertEqual(
            hash(InJoinFilter(first, "a")), hash(InJoinFilter(first, ("a",)))
        )
        self.assertNotEqual(InJoinFilter(first, "a"), InJoinFilter(second, "a"))
        self.assertNotEqual(InJoinFilter(first, "a"), InJoinFilter(first, "b"))

    def test_text(self) -> None:
        """The predicate reads ``key IN BLOOM(label)``, a key of several columns in parentheses."""
        slot: BloomJoinFilter = BloomJoinFilter("lineitem")
        self.assertEqual(
            str(InJoinFilter(slot, "o_orderkey")), "o_orderkey IN BLOOM(lineitem)"
        )
        self.assertEqual(
            str(InJoinFilter(slot, ("a", "b"))), "(a, b) IN BLOOM(lineitem)"
        )
        self.assertEqual(
            repr(InJoinFilter(slot, "a")), "InJoinFilter(BLOOM(lineitem), ('a',))"
        )
        self.assertEqual(
            InJoinFilter(slot, ("a", "b")).columns(), frozenset({"a", "b"})
        )

    def test_bad_columns_are_refused(self) -> None:
        """The key is checked as the key of a hash join."""
        with self.assertRaises(ValueError):
            InJoinFilter(BloomJoinFilter("r"), [])
        with self.assertRaises(TypeError):
            InJoinFilter(BloomJoinFilter("r"), 1)  # type: ignore[arg-type]


class HashJoinWithBloomFilterTest(unittest.TestCase):
    """A hash join fills its slot after its build phase; a filter on its probe side drops rows without a partner."""

    folder: str

    def setUp(self) -> None:
        """Creates a folder for the stored relations of the compiled runs."""
        temporary: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = temporary.name

    def join(
        self,
        build: Operator,
        probe: Operator,
        build_key: str | tuple[str, ...],
        probe_key: str | tuple[str, ...],
        slot: BloomJoinFilter | None,
    ) -> Collect:
        """A hash join whose probe side is filtered by the slot, if any.

        :param build: The build side.
        :param probe: The probe side, below the filter.
        :param build_key: The key of the build side.
        :param probe_key: The key of the probe side.
        :param slot: The slot of the Bloom filter, or None for a join without one.
        :return: The plan with a ``Collect`` at its root.
        """
        if slot is not None:
            probe = Filter(probe, InJoinFilter(slot, probe_key))
        return Collect(SHJ(build, probe, build_key, probe_key, slot))

    def stored_scan(self, name: str, rows: list[dict[str, Any]]) -> Scan:
        """A scan of rows stored in the folder, so that the plan compiles.

        :param name: The name of the relation, and of its file.
        :param rows: The rows.
        :return: The scan.
        """
        store_relations({name: rows}, self.folder)
        return Scan(os.path.join(self.folder, f"{name}.pkl"))

    def assertSameRowsBothModes(
        self,
        build_rows: list[dict[str, Any]],
        probe_rows: list[dict[str, Any]],
        build_key: str | tuple[str, ...],
        probe_key: str | tuple[str, ...],
    ) -> BloomJoinFilter:
        """Asserts that the join gives the same rows with and without a Bloom filter, interpreted and compiled.

        :param build_rows: The rows of the build side.
        :param probe_rows: The rows of the probe side.
        :param build_key: The key of the build side.
        :param probe_key: The key of the probe side.
        :return: The slot after the interpreted run with the filter, with its counters.
        """
        # the rows of the join without a filter, interpreted:
        expected: list[Row] = interpret(
            self.join(
                Relation("b", build_rows),
                Relation("p", probe_rows),
                build_key,
                probe_key,
                None,
            )
        )

        # with a filter, interpreted, the rows and their types are the same:
        slot: BloomJoinFilter = BloomJoinFilter("b")
        interpreted: list[Row] = interpret(
            self.join(
                Relation("b", build_rows),
                Relation("p", probe_rows),
                build_key,
                probe_key,
                slot,
            )
        )
        self.assertEqual(typed_rows(interpreted), typed_rows(expected))

        # with a filter, compiled, too:
        compiled_slot: BloomJoinFilter = BloomJoinFilter("b")
        plan: Collect = self.join(
            self.stored_scan("b", build_rows),
            self.stored_scan("p", probe_rows),
            build_key,
            probe_key,
            compiled_slot,
        )
        # compared by their text, as a NaN read from a stored file is another object, which differs from the
        # NaN of the expected rows:
        self.assertEqual(
            repr(typed_rows(run_code(plan.compile()))), repr(typed_rows(expected))
        )
        return slot

    def test_rows_without_partner_are_dropped_before_the_join(self) -> None:
        """The filter passes the probe rows with a partner and drops the others; the join gives the same rows."""
        build: list[dict[str, Any]] = [
            {"c_id": i, "c_name": f"c{i}"} for i in range(0, 1000, 10)
        ]
        probe: list[dict[str, Any]] = [{"o_id": i, "o_c_id": i} for i in range(1000)]
        slot: BloomJoinFilter = self.assertSameRowsBothModes(
            build, probe, "c_id", "o_c_id"
        )
        # every probe row is checked; the 100 with a partner pass, and of the 900 others less than 2 %:
        self.assertEqual(slot.checked, 1000)
        self.assertGreaterEqual(slot.passed, 100)
        self.assertLess(slot.passed - 100, 18)

    def test_false_positive_reaches_the_join_and_is_dropped_there(self) -> None:
        """A key that passes the filter without being in the hash table is dropped by the join itself."""
        build_keys: list[int] = list(range(0, 1000, 7))
        bloom: BloomFilter = bloom_of(build_keys, 10)
        # find the first key that is not in the hash table but passes its filter:
        false_positive: int = next(
            key for key in range(1000, 1_000_000) if bloom.contains_key(bloom_key(key))
        )
        build: list[dict[str, Any]] = [{"k": key} for key in build_keys]
        probe: list[dict[str, Any]] = [{"p": 0}, {"p": false_positive}]

        # both rows pass the filter, but only the one with a partner is joined:
        slot: BloomJoinFilter = self.assertSameRowsBothModes(build, probe, "k", "p")
        self.assertEqual((slot.checked, slot.passed), (2, 2))
        plan: Collect = self.join(
            Relation("b", build), Relation("p", probe), "k", "p", BloomJoinFilter("b")
        )
        self.assertEqual(interpret(plan), [(0, 0)])

    def test_keys_of_two_columns(self) -> None:
        """A key of two columns passes only if both values match a key of the hash table."""
        build: list[dict[str, Any]] = [
            {"ps_partkey": 1, "ps_suppkey": 7},
            {"ps_partkey": 2, "ps_suppkey": 8},
        ]
        probe: list[dict[str, Any]] = [
            {"l_partkey": p, "l_suppkey": s} for p in (1, 2) for s in (7, 8)
        ]
        slot: BloomJoinFilter = self.assertSameRowsBothModes(
            build, probe, ("ps_partkey", "ps_suppkey"), ("l_partkey", "l_suppkey")
        )
        self.assertEqual((slot.checked, slot.passed), (4, 2))

    def test_int_keys_meet_decimal_and_float_keys(self) -> None:
        """Probe keys of type Decimal and float pass the filter of equal int keys and are joined."""
        build: list[dict[str, Any]] = [{"k": 1}, {"k": 2}, {"k": 3}]
        probe: list[dict[str, Any]] = [
            {"p": Decimal("1.00")},
            {"p": 2.0},
            {"p": Decimal("3.5")},
            {"p": arithmetic.NAN},
        ]
        slot: BloomJoinFilter = self.assertSameRowsBothModes(build, probe, "k", "p")
        self.assertEqual((slot.checked, slot.passed), (4, 2))

    def test_none_and_nan_keys(self) -> None:
        """A ``None`` or NaN key passes exactly when the hash table has such a key, as the join matches them."""
        build: list[dict[str, Any]] = [{"k": None}, {"k": math.nan}, {"k": 1}]
        probe: list[dict[str, Any]] = [{"p": None}, {"p": float("nan")}, {"p": 2}]
        slot: BloomJoinFilter = self.assertSameRowsBothModes(build, probe, "k", "p")
        self.assertEqual((slot.checked, slot.passed), (3, 2))

        # a hash table without such keys drops both:
        slot = self.assertSameRowsBothModes([{"k": 1}], probe, "k", "p")
        self.assertEqual(slot.passed, 0)

    def test_empty_build_side_drops_every_row(self) -> None:
        """An empty hash table drops every probe row at the filter."""
        slot: BloomJoinFilter = self.assertSameRowsBothModes(
            [], [{"p": i} for i in range(5)], "k", "p"
        )
        self.assertEqual((slot.checked, slot.passed), (5, 0))

    def test_plan_run_twice_fills_anew(self) -> None:
        """Running the same plan again builds the filter from the new hash table and counts from zero."""
        build: list[dict[str, Any]] = [{"k": 1}]
        probe: list[dict[str, Any]] = [{"p": 1}, {"p": 2}]
        slot: BloomJoinFilter = BloomJoinFilter("b")
        plan: Collect = self.join(
            Relation("b", build), Relation("p", probe), "k", "p", slot
        )

        # the first run passes the key 1:
        self.assertEqual(interpret(plan), [(1, 1)])
        self.assertEqual((slot.checked, slot.passed), (2, 1))

        # the build side now holds the key 2, which the second run passes instead:
        build[0]["k"] = 2
        self.assertEqual(interpret(plan), [(2, 2)])
        self.assertEqual((slot.checked, slot.passed), (2, 1))

    def test_check_on_the_build_side_raises(self) -> None:
        """A filter on the build side of its own join runs before the filter is built: it raises, also on a rerun,
        and does not compile, also on a second compilation."""
        slot: BloomJoinFilter = BloomJoinFilter("b")
        rows: list[dict[str, Any]] = [{"k": 1}]

        # interpreted, on the first and on a second run:
        plan: Collect = Collect(
            SHJ(
                Filter(Relation("b", rows), InJoinFilter(slot, "k")),
                Relation("p", [{"p": 1}]),
                "k",
                "p",
                slot,
            )
        )
        for _ in range(2):
            with self.assertRaises(RuntimeError):
                interpret(plan)

        # compiled, on the first and on a second compilation:
        compiled: Collect = Collect(
            SHJ(
                Filter(self.stored_scan("b", rows), InJoinFilter(slot, "k")),
                self.stored_scan("p", [{"p": 1}]),
                "k",
                "p",
                slot,
            )
        )
        for _ in range(2):
            with self.assertRaises(RuntimeError):
                compiled.compile()

    def test_check_before_its_join_raises_after_a_good_run(self) -> None:
        """A filter on the build side of a parent join, before the join that fills its slot, raises even after another
        plan has run and compiled with that slot, as the slot holds its filter only during the probe phase.
        """
        slot: BloomJoinFilter = BloomJoinFilter("b")
        b_rows: list[dict[str, Any]] = [{"k": 1}]
        p_rows: list[dict[str, Any]] = [{"p": 1}]

        # a correct plan runs and compiles with the slot:
        good: Collect = self.join(
            self.stored_scan("b", b_rows), self.stored_scan("p", p_rows), "k", "p", slot
        )
        self.assertEqual(interpret(good), [(1, 1)])
        good.compile()
        self.assertIsNone(slot.bloom)
        self.assertIsNone(slot.variable)

        # a plan that checks the slot on the build side of a parent join, before the inner join fills it:
        wrong: Collect = Collect(
            SHJ(
                Filter(self.stored_scan("x", [{"x": 1}]), InJoinFilter(slot, "x")),
                SHJ(
                    self.stored_scan("b", b_rows),
                    self.stored_scan("p", p_rows),
                    "k",
                    "p",
                    slot,
                ),
                "x",
                "p",
            )
        )
        with self.assertRaises(RuntimeError):
            interpret(wrong)
        with self.assertRaises(RuntimeError):
            wrong.compile()

    def test_two_joins_with_two_filters(self) -> None:
        """In a right-deep plan of two joins, both filters check the lowest probe side; string and date keys, the
        same rows with and without the filters, interpreted and compiled."""
        nations: list[dict[str, Any]] = [{"n_name": "FRANCE"}, {"n_name": "PERU"}]
        days: list[dict[str, Any]] = [
            {"d_date": datetime.date(1995, 3, 15) + datetime.timedelta(days=i)}
            for i in range(0, 20, 4)
        ]
        facts: list[dict[str, Any]] = [
            {
                "f_nation": ("FRANCE", "PERU", "CHINA")[i % 3],
                "f_date": datetime.date(1995, 3, 15) + datetime.timedelta(days=i % 20),
            }
            for i in range(60)
        ]

        def plan(
            nation: Operator, day: Operator, fact: Operator, filtered: bool
        ) -> Collect:
            """``nation ⋈ (day ⋈ fact)``, with both filters on ``fact`` if ``filtered``.

            :param nation: The outer build side.
            :param day: The inner build side.
            :param fact: The lowest probe side.
            :param filtered: Whether the joins fill slots that filters on ``fact`` check.
            :return: The plan.
            """
            outer: BloomJoinFilter | None = (
                BloomJoinFilter("nation") if filtered else None
            )
            inner: BloomJoinFilter | None = BloomJoinFilter("day") if filtered else None
            if outer is not None and inner is not None:
                fact = Filter(
                    Filter(fact, InJoinFilter(inner, "f_date")),
                    InJoinFilter(outer, "f_nation"),
                )
            return Collect(
                SHJ(
                    nation,
                    SHJ(day, fact, "d_date", "f_date", inner),
                    "n_name",
                    "f_nation",
                    outer,
                )
            )

        # the rows without filters, interpreted:
        expected: list[Row] = interpret(
            plan(
                Relation("n", nations), Relation("d", days), Relation("f", facts), False
            )
        )
        self.assertEqual(len(expected), 2 * 60 // 3 // 4)

        # the same rows with filters, interpreted and compiled:
        self.assertEqual(
            interpret(
                plan(
                    Relation("n", nations),
                    Relation("d", days),
                    Relation("f", facts),
                    True,
                )
            ),
            expected,
        )
        compiled: Collect = plan(
            self.stored_scan("n", nations),
            self.stored_scan("d", days),
            self.stored_scan("f", facts),
            True,
        )
        code: str = compiled.compile()
        self.assertIn("bloom_1 = join_filters.bloom_of(ht_1, 10)", code)
        self.assertIn("bloom_2 = join_filters.bloom_of(ht_2, 10)", code)
        self.assertEqual(run_code(code), expected)

    def test_generated_code_builds_the_filter_between_the_loops(self) -> None:
        """The code builds ``bloom_1`` after the build loop and checks it in the probe loop; it imports the module."""
        slot: BloomJoinFilter = BloomJoinFilter("b")
        code: str = self.join(
            self.stored_scan("b", [{"k": 1}]),
            self.stored_scan("p", [{"p": 1}]),
            "k",
            "p",
            slot,
        ).compile()
        self.assertIn("from system.query_processing import join_filters\n", code)
        fill: int = code.index("bloom_1 = join_filters.bloom_of(ht_1, 10)\n")
        check: int = code.index(
            "if bloom_1.contains_key(join_filters.bloom_key(arithmetic.key_value(tup['p']))):"
        )
        self.assertLess(code.index("ht_1.setdefault("), fill)
        self.assertLess(fill, check)
        self.assertLess(check, code.index("for tup2 in ht_1.get("))
        # the name is valid only while the join compiles its probe side:
        self.assertIsNone(slot.variable)

    def test_join_whose_filter_is_not_checked_compiles(self) -> None:
        """A join that fills a filter which no predicate checks imports the module itself, so its code runs."""
        plan: Collect = Collect(
            SHJ(
                self.stored_scan("b", [{"k": 1}, {"k": 2}]),
                self.stored_scan("p", [{"p": 2}, {"p": 3}]),
                "k",
                "p",
                BloomJoinFilter("b"),
            )
        )
        self.assertEqual(run_code(plan.compile()), [(2, 2)])

    def test_dump_names_the_filter(self) -> None:
        """The dump shows which join fills the filter and where it is checked."""
        slot: BloomJoinFilter = BloomJoinFilter("customer")
        plan: Collect = self.join(
            Relation("customer", []), Relation("orders", []), "c_id", "o_c_id", slot
        )
        self.assertEqual(
            dump_of(plan),
            "Collect\n"
            "  SHJ on `c_id=o_c_id`, fills BLOOM(customer)\n"
            "    Relation(customer)\n"
            "    Filter on `o_c_id IN BLOOM(customer)`\n"
            "      Relation(orders)\n",
        )

    def test_join_with_a_bloom_filter_over_table_scans_runs_compiled(self) -> None:
        """A join with a Bloom filter over table scans gives the rows of the interpreter compiled, in either order.

        The plan is compiled as it is: compiling it twice gives the same code, and it can be interpreted before and
        after.
        """
        store = small_store()
        TA_id: int = store.begin_transaction()
        slot: BloomJoinFilter = BloomJoinFilter("customer")
        plan: Collect = self.join(
            TableScan(store, "shop", "customer", TA_id),
            TableScan(store, "shop", "orders", TA_id),
            "c_id",
            "o_c_id",
            slot,
        )
        # interpreted first, then compiled, then interpreted again: the same five orders with their customers:
        interpreted: list[Row] = interpret(plan)
        compiled: list[Row] = run_compiled_plan(plan, store, TA_id)
        self.assertEqual(
            Counter(typed_rows(compiled)), Counter(typed_rows(interpreted))
        )
        self.assertEqual(
            Counter(typed_rows(interpret(plan))), Counter(typed_rows(interpreted))
        )
        self.assertEqual(len(compiled), 5)

        # the code checks the filter that the join builds, and the same plan always gives the same code:
        code: str = plan.compile()
        self.assertIn("bloom_1 = join_filters.bloom_of(ht_1, ", code)
        self.assertIn("bloom_1.contains_key(", code)
        self.assertEqual(plan.compile(), code)


if __name__ == "__main__":
    unittest.main()
