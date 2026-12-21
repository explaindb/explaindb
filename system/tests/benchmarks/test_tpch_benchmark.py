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

"""Tests for the TPC-H benchmark: timing, results files, the table and a short run in its own process."""

import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any, cast
from unittest import mock

import duckdb

from system.benchmarks import tpch
from system.benchmarks.rust_engine import (
    CargoNotFoundError,
    QueryAnswer,
    RustEngine,
    RustQueryError,
)
from system.benchmarks.tpch import Refusal, ScaleFactorRun, Timing
from system.tests.datasets.test_tpch import skip_unless_tpch_loads

#: whether the test of the real Rust program runs; it runs only with EXPLAINDB_RUST=1, which the proposed CI job of the
#: Rust plans will set:
RUST_REQUIRED: bool = os.environ.get("EXPLAINDB_RUST") == "1"


def example_run(scale_factor: float, interpreted: list[float]) -> ScaleFactorRun:
    """A run of Q6 at a scale factor with the given interpreted seconds and fixed compiled and DuckDB seconds."""
    return ScaleFactorRun(
        scale_factor,
        load_seconds=1.5,
        peak_memory_bytes=300 * 2**20,
        timings=[
            Timing(6, "interpreted", interpreted, 1),
            Timing(6, "compiled", [0.8], 1),
            Timing(6, "duckdb", [0.001], 1),
        ],
    )


def example_rust_run(scale_factor: float) -> ScaleFactorRun:
    """A run of Q6 in the mode rust, with its two parts, and in DuckDB, plus Q1 that the mode rust refused and Q3
    that it failed."""
    return ScaleFactorRun(
        scale_factor,
        load_seconds=1.5,
        peak_memory_bytes=300 * 2**20,
        timings=[
            Timing(1, "duckdb", [0.002], 4),
            Timing(3, "duckdb", [0.003], 10),
            Timing(6, "rust", [0.25, 0.75], 1, [0.2, 0.5], [0.05, 0.25]),
            Timing(6, "duckdb", [0.001, 0.001], 1),
        ],
        rust_load_seconds=0.7,
        refused=[Refusal(1, "rust"), Refusal(3, "rust", "failed")],
    )


class FakeRustEngine:
    """Stands in for the Rust program: answers every request with one run of fixed seconds and one row, or with an
    error."""

    def __init__(self, row_count: int = 1, fails: bool = False) -> None:
        """Creates the stand-in, answering `row_count` rows, or an error to every query if `fails`."""
        self.row_count: int = row_count
        self.fails: bool = fails
        #: the request lines, in order:
        self.requests: list[str] = []
        #: whether the benchmark closed it:
        self.closed: bool = False

    def send(self, line: str) -> QueryAnswer:
        """Records the request and answers 0.25 seconds of Rust, or raises RustQueryError as the client does for an
        error answer."""
        self.requests.append(line)
        if self.fails:
            raise RustQueryError("DECIMAL overflow")
        return QueryAnswer((0.25,), self.row_count, None)

    def __enter__(self) -> "FakeRustEngine":
        """Returns the stand-in itself."""
        return self

    def __exit__(self, *exc_info: object) -> None:
        """Records that the benchmark closed the stand-in."""
        self.closed = True


class TimeRunsTest(unittest.TestCase):
    """``time_runs`` times each repetition and checks that the runs agree on the number of rows."""

    def test_times_each_repetition_and_counts_the_rows(self) -> None:
        """Three repetitions give three non-negative times and the row count of the runs."""
        seconds, rows = tpch.time_runs(lambda: [(1,), (2,)], 3)
        self.assertEqual(len(seconds), 3)
        self.assertTrue(all(second >= 0 for second in seconds))
        self.assertEqual(rows, 2)

    def test_runs_with_different_row_counts_are_refused(self) -> None:
        """A query whose runs return different numbers of rows raises ValueError."""
        results: list[list[tuple[Any, ...]]] = [[(1,)], [(1,), (2,)]]
        with self.assertRaises(ValueError):
            tpch.time_runs(results.pop, 2)


class TimeRustRunsTest(unittest.TestCase):
    """``time_rust_runs`` times the front end in Python and takes the seconds of each run in Rust from its answer."""

    def test_each_repetition_sends_its_own_document_once(self) -> None:
        """Two repetitions give two front-end times, Rust's 0.25 s twice and one request per repetition, each with
        one repetition and without rows."""
        engine: FakeRustEngine = FakeRustEngine()
        front_end, rust, rows = tpch.time_rust_runs(
            lambda: '{"doc":1}', cast(RustEngine, engine), 2
        )
        self.assertEqual(len(front_end), 2)
        self.assertTrue(all(second >= 0 for second in front_end))
        self.assertEqual(rust, [0.25, 0.25])
        self.assertEqual(rows, 1)

        # the document goes into the request as it is:
        self.assertEqual(
            engine.requests,
            ['{"query":{"doc":1},"repetitions":1,"rows":false}'] * 2,
        )

    def test_a_refused_plan_reaches_the_caller(self) -> None:
        """A front end that refuses the plan raises QueryRefusedError before anything is sent."""
        engine: FakeRustEngine = FakeRustEngine()

        def refuse() -> str:
            """Refuses like rust_front_end does for a plan without a document."""
            raise tpch.QueryRefusedError("no document")

        with self.assertRaises(tpch.QueryRefusedError):
            tpch.time_rust_runs(refuse, cast(RustEngine, engine), 1)
        self.assertEqual(engine.requests, [])


class ResultsFileTest(unittest.TestCase):
    """Results files hold the runs, the medians and the disclaimer, and can be read back."""

    def test_a_run_survives_the_round_trip_through_json(self) -> None:
        """A run written with ``to_json`` and dumped as JSON reads back equal, and the file shows the medians."""
        run: ScaleFactorRun = example_run(0.01, [0.3, 0.1, 0.2])
        data: dict[str, Any] = json.loads(json.dumps(run.to_json()))

        # the median is in the file for the reader, but read back from the seconds:
        self.assertEqual(data["timings"][0]["median_seconds"], 0.2)
        self.assertEqual(ScaleFactorRun.from_json(data), run)

    def test_a_rust_run_keeps_both_parts_and_its_refusals(self) -> None:
        """A run with the mode rust keeps its front-end and Rust seconds, its load into Rust and its refused queries
        through JSON; the other modes have no parts."""
        run: ScaleFactorRun = example_rust_run(0.01)
        data: dict[str, Any] = json.loads(json.dumps(run.to_json()))
        self.assertEqual(ScaleFactorRun.from_json(data), run)

        # the parts are in the file beside the totals:
        rust: dict[str, Any] = data["timings"][2]
        self.assertEqual(rust["seconds"], [0.25, 0.75])
        self.assertEqual(rust["front_end_seconds"], [0.2, 0.5])
        self.assertEqual(rust["rust_seconds"], [0.05, 0.25])
        self.assertIsNone(data["timings"][0]["rust_seconds"])
        self.assertEqual(data["rust_load_seconds"], 0.7)
        self.assertEqual(
            data["refused"],
            [
                {"query": 1, "mode": "rust", "kind": "refused"},
                {"query": 3, "mode": "rust", "kind": "failed"},
            ],
        )
        self.assertFalse(data["rust_skipped"])

    def test_a_file_from_before_the_mode_rust_reads(self) -> None:
        """A run without the fields of the mode rust, as earlier files have it, reads with none of them."""
        data: dict[str, Any] = {
            "scale_factor": 0.01,
            "load_seconds": 1.5,
            "peak_memory_bytes": 1,
            "timings": [{"query": 6, "mode": "compiled", "seconds": [0.8], "rows": 1}],
        }
        run: ScaleFactorRun = ScaleFactorRun.from_json(data)
        self.assertEqual(run.timings, [Timing(6, "compiled", [0.8], 1)])
        self.assertIsNone(run.rust_load_seconds)
        self.assertEqual(run.refused, [])
        self.assertFalse(run.rust_skipped)

        # a refusal written before the kinds existed reads as refused:
        data["refused"] = [{"query": 1, "mode": "rust"}]
        self.assertEqual(
            ScaleFactorRun.from_json(data).refused, [Refusal(1, "rust", "refused")]
        )

    def test_results_carry_the_disclaimer_and_the_repetitions(self) -> None:
        """The contents of a results file start with the TPC-H disclaimer and name the repetitions."""
        data: dict[str, Any] = tpch.results_json(
            {"git_commit": "abc"}, 3, [example_run(0.01, [0.2])]
        )
        self.assertIn("not comparable to published TPC-H", data["disclaimer"])
        self.assertEqual(data["repetitions"], 3)
        self.assertEqual(data["scale_factors"][0]["scale_factor"], 0.01)

    def test_default_output_lies_in_the_folder_git_ignores(self) -> None:
        """The default results file is named after date and commit and lies in a folder that git ignores."""
        path = tpch.default_output(
            {"date": "2026-12-20T10:11:12+00:00", "git_commit": "0123456789abcdef"}
        )
        self.assertEqual(path.name, "2026-12-20T101112Z-01234567.json")
        self.assertEqual(path.parent, tpch.RESULTS_FOLDER)

        # git ignores the file, so no results are committed by accident:
        if shutil.which("git") is None:
            self.skipTest("git is not installed")
        checked: subprocess.CompletedProcess[str] = subprocess.run(
            ["git", "check-ignore", "-q", str(path)],
            cwd=tpch.ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        if checked.returncode == 128:
            self.skipTest("not a git checkout")
        self.assertEqual(checked.returncode, 0)


class FormatTableTest(unittest.TestCase):
    """The table on the standard output shows the medians and, with a baseline, the ratios."""

    def test_table_shows_medians_load_memory_and_the_disclaimer(self) -> None:
        """One line per query with the median of each mode, a header with load time and peak memory."""
        table: str = tpch.format_table([example_run(0.01, [0.3, 0.1, 0.2])])
        self.assertIn("scale factor 0.01: load 1.5 s, peak memory 300 MiB", table)
        self.assertIn("0.2000", table)
        self.assertIn("0.8000", table)
        self.assertNotIn("old/new", table)
        self.assertTrue(table.endswith(tpch.DISCLAIMER))

    def test_baseline_gives_old_over_new_ratios(self) -> None:
        """Against a baseline whose interpreted median was twice as long, the ratio is 2.00; a scale factor the
        baseline lacks shows ``-``."""
        table: str = tpch.format_table(
            [example_run(0.01, [0.2]), example_run(0.1, [2.0])],
            [example_run(0.01, [0.4])],
        )
        lines: list[str] = table.splitlines()

        # Q6 at 0.01: interpreted 0.2 s now, 0.4 s before; compiled and DuckDB unchanged:
        q6_small: list[str] = lines[2].split()
        self.assertEqual(
            q6_small,
            ["Q6", "1", "0.2000", "2.00", "0.8000", "1.00"] + ["0.0010", "1.00"],
        )

        # Q6 at 0.1 has no baseline:
        q6_large: list[str] = lines[6].split()
        self.assertEqual(q6_large[3], "-")

    def test_table_has_a_column_for_each_mode_the_runs_timed(self) -> None:
        """A mode that no run timed has no column; a mode that one run timed has one, with ``-`` where another run
        lacks it."""
        # the second run also timed the compiled plan with the semi-join reduction:
        with_bloom: ScaleFactorRun = example_run(0.1, [2.0])
        with_bloom.timings.append(Timing(6, "compiled+bloom", [0.5], 1))
        table: str = tpch.format_table([example_run(0.01, [0.2]), with_bloom])
        lines: list[str] = table.splitlines()

        # the columns: interpreted, compiled, compiled+bloom and DuckDB, in the order of MODES:
        self.assertEqual(
            lines[1].split(),
            ["query", "rows"]
            + ["interpreted", "[s]", "compiled", "[s]", "compiled+bloom", "[s]"]
            + ["duckdb", "[s]"],
        )
        self.assertNotIn("interpreted+bloom", table)

        # the first run lacks compiled+bloom, the second has it:
        self.assertEqual(
            lines[2].split(), ["Q6", "1", "0.2000", "0.8000", "-", "0.0010"]
        )
        self.assertEqual(
            lines[6].split(), ["Q6", "1", "2.0000", "0.8000", "0.5000", "0.0010"]
        )

    def test_rust_shows_the_total_its_load_and_its_refusals(self) -> None:
        """The column rust shows the median of the totals, ``refused`` or ``failed`` for a query without a timing,
        the header the load into Rust, and a footnote says what the total is and leaves out.
        """
        table: str = tpch.format_table([example_rust_run(0.01)])
        lines: list[str] = table.splitlines()
        self.assertEqual(
            lines[0],
            "scale factor 0.01: load 1.5 s, load into Rust 0.7 s, peak memory 300 MiB",
        )
        self.assertEqual(
            lines[1].split(), ["query", "rows", "rust", "[s]", "duckdb", "[s]"]
        )

        # Q1 refused and Q3 failed in Rust; Q6 has the median 0.5 of the totals 0.25 and 0.75:
        self.assertEqual(lines[2].split(), ["Q1", "4", "refused", "0.0020"])
        self.assertEqual(lines[3].split(), ["Q3", "10", "failed", "0.0030"])
        self.assertEqual(lines[4].split(), ["Q6", "1", "0.5000", "0.0010"])
        self.assertIn("rust: the sum of the Python front end", table)
        self.assertIn("It leaves out the pipe", table)

        # without the mode rust, neither the load into Rust nor the footnote:
        other: str = tpch.format_table([example_run(0.01, [0.2])])
        self.assertNotIn("Rust", other)

    def test_comparison_warns_about_other_machines_and_repetitions(self) -> None:
        """Runs on other CPUs or with other repetitions give one warning each; equal runs give none."""
        new: dict[str, Any] = {"cpu": "A", "machine": "arm64", "duckdb_threads": 1}
        self.assertEqual(tpch.comparison_warnings(new, dict(new), (3, 3)), [])
        warnings: list[str] = tpch.comparison_warnings(new, {**new, "cpu": "B"}, (3, 7))
        self.assertEqual(len(warnings), 2)


class ProvenanceTest(unittest.TestCase):
    """The provenance names the Rust compiler, or None where it is not installed."""

    def test_rustc_is_none_without_rust(self) -> None:
        """Without rustc on the path, the provenance holds ``rustc: None``."""
        with mock.patch.object(tpch.shutil, "which", return_value=None):
            self.assertIsNone(tpch.provenance()["rustc"])


class TimeScaleFactorTest(unittest.TestCase):
    """A short benchmark run at scale factor 0.01: one query, one repetition, in its own process."""

    def test_refuses_queries_that_do_not_run_in_full(self) -> None:
        """A query outside ``TpchTest.FULL_QUERIES`` or no repetition raises ValueError before anything is loaded."""
        with self.assertRaises(ValueError):
            tpch.time_scale_factor(0.01, [23], 1)
        with self.assertRaises(ValueError):
            tpch.time_scale_factor(0.01, [6], 0)

    def test_a_mode_with_another_row_count_than_duckdb_fails_the_run(self) -> None:
        """A mode that returns another number of rows than DuckDB raises ValueError naming the query and the mode."""
        # no TPC-H is loaded; DuckDB returns one row, the compiled mode none:
        engines: dict[str, tpch.Engine] = {
            "interpreted": lambda text, store, TA_id: [(1,)],
            "compiled": lambda text, store, TA_id: [],
        }
        with (
            mock.patch.object(tpch, "tpch_texts", return_value={6: "SELECT 1"}),
            mock.patch.object(tpch, "load_tpch"),
            mock.patch.object(
                tpch, "generate_tpch", side_effect=lambda scale_factor: duckdb.connect()
            ),
            mock.patch.dict(tpch.ENGINES, engines),
        ):
            with self.assertRaises(ValueError) as raised:
                tpch.time_scale_factor(0.01, [6], 1)
        self.assertIn(
            "Q6 compiled: 0 rows instead of DuckDB's 1", str(raised.exception)
        )

    def test_only_the_given_modes_run_and_unknown_modes_are_refused(self) -> None:
        """The given modes and DuckDB are timed, in the order of MODES; the other modes do not run. A mode that is
        not a key of ENGINES raises ValueError before anything is loaded."""
        # no TPC-H is loaded; each mode returns DuckDB's single row and records that it ran:
        ran: list[str] = []
        engines: dict[str, tpch.Engine] = {
            mode: lambda text, store, TA_id, mode=mode: ran.append(mode) or [(1,)]
            for mode in tpch.ENGINES
        }
        with (
            mock.patch.object(tpch, "tpch_texts", return_value={6: "SELECT 1"}),
            mock.patch.object(tpch, "load_tpch"),
            mock.patch.object(
                tpch, "generate_tpch", side_effect=lambda scale_factor: duckdb.connect()
            ),
            mock.patch.dict(tpch.ENGINES, engines),
        ):
            run: ScaleFactorRun = tpch.time_scale_factor(
                0.01, [6], 1, modes=["compiled+bloom", "interpreted"]
            )
        self.assertEqual(ran, ["compiled+bloom", "interpreted"])
        self.assertEqual(
            [timing.mode for timing in run.timings],
            ["interpreted", "compiled+bloom", "duckdb"],
        )

        # an unknown mode:
        with self.assertRaises(ValueError):
            tpch.time_scale_factor(0.01, [6], 1, modes=["vectorized"])

    def fake_rust_benchmark(
        self, engine: FakeRustEngine | None, front_end: Any
    ) -> tuple[ScaleFactorRun, str]:
        """Times Q6 with a stand-in text in the modes interpreted and rust, without TPC-H, cargo or Rust.

        :param engine: The stand-in for the Rust program, or None for a machine without cargo.
        :param front_end: Stands in for rust_front_end.
        :return: The run and what the benchmark wrote to the error output.
        """
        building: dict[str, Any] = (
            {"return_value": Path("run_queries")}
            if engine is not None
            else {"side_effect": CargoNotFoundError("cargo is not installed")}
        )
        errors: io.StringIO = io.StringIO()
        with (
            mock.patch.object(tpch, "tpch_texts", return_value={6: "SELECT 1"}),
            mock.patch.object(tpch, "load_tpch"),
            mock.patch.object(
                tpch, "generate_tpch", side_effect=lambda scale_factor: duckdb.connect()
            ),
            mock.patch.dict(
                tpch.ENGINES, {"interpreted": lambda text, store, TA_id: [(1,)]}
            ),
            mock.patch.object(tpch, "build_program", **building),
            mock.patch.object(tpch.RustEngine, "start", return_value=engine) as start,
            mock.patch.object(tpch, "rust_front_end", side_effect=front_end),
            mock.patch("sys.stderr", errors),
        ):
            run: ScaleFactorRun = tpch.time_scale_factor(
                0.01, [6], 2, modes=["rust", "interpreted"]
            )
        # the program is started only if it could be built:
        self.assertEqual(start.called, engine is not None)
        return run, errors.getvalue()

    def test_rust_times_the_front_end_and_rust_of_each_repetition(self) -> None:
        """The mode rust gives totals of the front end and the 0.25 s of Rust per repetition and keeps both parts; its
        timing stands after the modes in Python and before DuckDB, in the order of MODES; the program is closed.
        """
        engine: FakeRustEngine = FakeRustEngine()
        run, errors = self.fake_rust_benchmark(engine, lambda text, store, TA_id: "{}")
        self.assertEqual(errors, "")
        self.assertEqual(
            [timing.mode for timing in run.timings], ["interpreted", "rust", "duckdb"]
        )

        # each total is its front end plus Rust's 0.25 s, one request per repetition:
        rust: Timing = run.timings[1]
        assert rust.front_end_seconds is not None
        self.assertEqual(rust.rust_seconds, [0.25, 0.25])
        self.assertEqual(
            rust.seconds, [front_end + 0.25 for front_end in rust.front_end_seconds]
        )
        self.assertEqual(rust.rows, 1)
        self.assertEqual(len(engine.requests), 2)

        # the load into Rust is measured, and the program is closed at the end:
        self.assertIsNotNone(run.rust_load_seconds)
        self.assertTrue(engine.closed)
        self.assertEqual(run.refused, [])

    def test_rust_with_another_row_count_than_duckdb_fails_the_run(self) -> None:
        """The mode rust must return DuckDB's row count, as the other modes; the program is closed all the same."""
        engine: FakeRustEngine = FakeRustEngine(row_count=0)
        with self.assertRaises(ValueError) as raised:
            self.fake_rust_benchmark(engine, lambda text, store, TA_id: "{}")
        self.assertIn("Q6 rust: 0 rows instead of DuckDB's 1", str(raised.exception))
        self.assertTrue(engine.closed)

    def test_a_query_that_fails_in_rust_is_listed_not_timed(self) -> None:
        """A query that the program answers with an error gives a failure and a warning without the error's text; the
        run goes on and the other modes run."""
        engine: FakeRustEngine = FakeRustEngine(fails=True)
        run, errors = self.fake_rust_benchmark(engine, lambda text, store, TA_id: "{}")
        self.assertEqual(run.refused, [Refusal(6, "rust", "failed")])
        self.assertEqual(
            [timing.mode for timing in run.timings], ["interpreted", "duckdb"]
        )

        # the warning names the query, not what the program answered:
        self.assertIn("Q6 rust: failed", errors)
        self.assertNotIn("DECIMAL overflow", errors)
        self.assertTrue(engine.closed)

    def test_a_query_the_rust_mode_refuses_is_listed_not_timed(self) -> None:
        """A query without a plan document gives a refusal and a warning, no timing in Rust; the other modes run."""

        def refuse(text: str, store: Any, TA_id: int) -> str:
            """Refuses the plan as query_to_json does for a plan it does not cover."""
            raise tpch.QueryRefusedError("a scalar subquery in an aggregate")

        engine: FakeRustEngine = FakeRustEngine()
        run, errors = self.fake_rust_benchmark(engine, refuse)
        self.assertEqual(run.refused, [Refusal(6, "rust", "refused")])
        self.assertEqual(
            [timing.mode for timing in run.timings], ["interpreted", "duckdb"]
        )
        self.assertIn("Q6 rust: refused: a scalar subquery in an aggregate", errors)
        self.assertEqual(engine.requests, [])

    def test_without_cargo_the_rust_mode_is_skipped_with_a_warning(self) -> None:
        """Without cargo the mode rust warns and times nothing; the other modes run."""
        run, errors = self.fake_rust_benchmark(None, lambda text, store, TA_id: "{}")
        self.assertIn(
            "warning: the mode rust is skipped: cargo is not installed", errors
        )
        self.assertEqual(
            [timing.mode for timing in run.timings], ["interpreted", "duckdb"]
        )
        self.assertIsNone(run.rust_load_seconds)

        # the results and the table say that the mode was skipped:
        self.assertTrue(run.rust_skipped)
        self.assertIn(
            "rust skipped: cargo is not installed",
            tpch.format_table([run]).splitlines()[0],
        )

    @unittest.skipUnless(RUST_REQUIRED, "set EXPLAINDB_RUST=1 to run the Rust program")
    def test_q6_runs_in_rust(self) -> None:
        """Q6, derived from TPC-H, timed once in the real Rust program, returns DuckDB's single row, with both parts
        and the load into Rust measured."""
        skip_unless_tpch_loads()
        run: ScaleFactorRun = tpch.time_scale_factor(0.01, [6], 1, modes=["rust"])

        # one timing in Rust and one in DuckDB, each with one row:
        self.assertEqual([timing.mode for timing in run.timings], ["rust", "duckdb"])
        rust: Timing = run.timings[0]
        self.assertEqual(rust.rows, 1)
        assert rust.front_end_seconds is not None and rust.rust_seconds is not None
        self.assertGreater(rust.front_end_seconds[0], 0)
        self.assertGreater(rust.rust_seconds[0], 0)
        self.assertEqual(
            rust.seconds, [rust.front_end_seconds[0] + rust.rust_seconds[0]]
        )
        assert run.rust_load_seconds is not None
        self.assertGreater(run.rust_load_seconds, 0)

    def test_q6_runs_in_every_mode_in_its_own_process(self) -> None:
        """Q6, derived from TPC-H, timed once per mode of Python in a worker process, returns one row in every
        mode."""
        skip_unless_tpch_loads()
        run: ScaleFactorRun = tpch.run_in_process(0.01, [6], 1, list(tpch.ENGINES))

        # one timing per mode, each with one repetition and DuckDB's single row:
        self.assertEqual(run.scale_factor, 0.01)
        self.assertEqual(
            [timing.mode for timing in run.timings], [*tpch.ENGINES, "duckdb"]
        )
        for timing in run.timings:
            self.assertEqual(timing.query, 6)
            self.assertEqual(len(timing.seconds), 1)
            self.assertGreater(timing.seconds[0], 0)
            self.assertEqual(timing.rows, 1)

        # the load and the memory are measured:
        self.assertGreater(run.load_seconds, 0)
        self.assertGreater(run.peak_memory_bytes, 0)


class MainTest(unittest.TestCase):
    """``main`` runs each scale factor in its own process, writes the results file and compares with an earlier one."""

    def test_writes_the_results_and_compares_with_an_earlier_file(self) -> None:
        """Two scale factors give a results file with both runs and a table with ratios against the earlier file."""
        runs: dict[float, ScaleFactorRun] = {
            0.01: example_run(0.01, [0.2]),
            0.1: example_run(0.1, [2.0]),
        }
        with tempfile.TemporaryDirectory() as folder:
            # an earlier results file with Q6 at 0.01 twice as slow:
            earlier: Path = Path(folder) / "earlier.json"
            earlier.write_text(
                json.dumps(tpch.results_json({}, 1, [example_run(0.01, [0.4])])),
                encoding="utf-8",
            )
            output: Path = Path(folder) / "new" / "results.json"
            with (
                mock.patch.object(
                    tpch,
                    "run_in_process",
                    side_effect=lambda scale_factor, queries, repetitions, modes: runs[
                        scale_factor
                    ],
                ) as run_in_process,
                mock.patch("builtins.print") as printed,
            ):
                tpch.main(
                    [
                        "--scale-factors", "0.01", "0.1",
                        "--queries", "6",
                        "--repetitions", "1",
                        f"--output={output}",
                        f"--compare={earlier}",
                    ]
                )  # fmt: skip

            # each scale factor ran in its own process with the given queries and repetitions, in the modes without
            # the semi-join reduction:
            self.assertEqual(
                [call.args for call in run_in_process.call_args_list],
                [
                    (0.01, [6], 1, ["interpreted", "compiled"]),
                    (0.1, [6], 1, ["interpreted", "compiled"]),
                ],
            )

            # the results file holds both runs:
            data: dict[str, Any] = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(
                [ScaleFactorRun.from_json(run) for run in data["scale_factors"]],
                [runs[0.01], runs[0.1]],
            )

        # the table shows the ratio against the earlier file, and the comparison warns about other repetitions:
        texts: list[str] = [str(call.args[0]) for call in printed.call_args_list]
        self.assertIn("old/new", "\n".join(texts))
        self.assertTrue(any("the runs differ in" in text for text in texts))

    def test_modes_choose_the_modes_of_explaindb(self) -> None:
        """``--modes`` passes the given modes to each process; a mode that is not a key of ENGINES is refused."""
        with tempfile.TemporaryDirectory() as folder:
            output: Path = Path(folder) / "results.json"
            with (
                mock.patch.object(
                    tpch, "run_in_process", return_value=example_run(0.01, [0.2])
                ) as run_in_process,
                mock.patch("builtins.print"),
            ):
                tpch.main(
                    [
                        "--scale-factors", "0.01",
                        "--modes", "interpreted+bloom", "compiled+bloom",
                        f"--output={output}",
                    ]
                )  # fmt: skip
        self.assertEqual(
            run_in_process.call_args.args[3], ["interpreted+bloom", "compiled+bloom"]
        )

        # an unknown mode, refused before anything runs:
        with mock.patch("sys.stderr"), self.assertRaises(SystemExit):
            tpch.main(["--modes", "vectorized"])

    def test_a_worker_runs_exactly_one_scale_factor(self) -> None:
        """``--worker`` with two scale factors and fewer than one repetition are refused before anything runs."""
        for arguments in (
            ["--worker=run.json", "--scale-factors", "0.01", "0.1"],
            ["--repetitions", "0"],
        ):
            with self.subTest(arguments=arguments):
                with mock.patch("sys.stderr"), self.assertRaises(SystemExit):
                    tpch.main(arguments)


if __name__ == "__main__":
    unittest.main()
