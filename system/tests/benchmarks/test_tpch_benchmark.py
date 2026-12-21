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

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import duckdb

from system.benchmarks import tpch
from system.benchmarks.tpch import ScaleFactorRun, Timing
from system.tests.datasets.test_tpch import skip_unless_tpch_loads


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


class ResultsFileTest(unittest.TestCase):
    """Results files hold the runs, the medians and the disclaimer, and can be read back."""

    def test_a_run_survives_the_round_trip_through_json(self) -> None:
        """A run written with ``to_json`` and dumped as JSON reads back equal, and the file shows the medians."""
        run: ScaleFactorRun = example_run(0.01, [0.3, 0.1, 0.2])
        data: dict[str, Any] = json.loads(json.dumps(run.to_json()))

        # the median is in the file for the reader, but read back from the seconds:
        self.assertEqual(data["timings"][0]["median_seconds"], 0.2)
        self.assertEqual(ScaleFactorRun.from_json(data), run)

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

    def test_comparison_warns_about_other_machines_and_repetitions(self) -> None:
        """Runs on other CPUs or with other repetitions give one warning each; equal runs give none."""
        new: dict[str, Any] = {"cpu": "A", "machine": "arm64", "duckdb_threads": 1}
        self.assertEqual(tpch.comparison_warnings(new, dict(new), (3, 3)), [])
        warnings: list[str] = tpch.comparison_warnings(new, {**new, "cpu": "B"}, (3, 7))
        self.assertEqual(len(warnings), 2)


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

    def test_q6_runs_in_every_mode_in_its_own_process(self) -> None:
        """Q6, derived from TPC-H, timed once per mode in a worker process, returns one row in every mode."""
        skip_unless_tpch_loads()
        run: ScaleFactorRun = tpch.run_in_process(0.01, [6], 1, list(tpch.ENGINES))

        # one timing per mode, each with one repetition and DuckDB's single row:
        self.assertEqual(run.scale_factor, 0.01)
        self.assertEqual([timing.mode for timing in run.timings], list(tpch.MODES))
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
