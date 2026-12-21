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

"""Times the TPC-H queries that ExplainDB runs in full: the simple plan in four modes, and DuckDB.

The four modes are the plan interpreted and compiled, each without and with the semi-join reduction; by default
only the two without it run, ``--modes`` chooses others.

Run as ``python -m system.benchmarks.tpch``. Each scale factor runs in its own process, which loads TPC-H into a
store and into DuckDB and times every query in every chosen mode. The results go to a JSON file in
``benchmarks/tpch/``, which git ignores, and a table goes to the standard output; ``--compare`` puts the medians of
an earlier run beside them. The files hold times and row counts only, no TPC-H data, texts or answers.

This workload is derived from the TPC-H Benchmark and is not comparable to published TPC-H Benchmark results, as
this implementation does not comply with all requirements of the TPC-H Benchmark.
"""

from __future__ import annotations

import argparse
import datetime
import functools
import gc
import json
import os
import platform
import statistics
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import duckdb

from system.benchmarks.run import ROOT, cpu_model, run_command
from system.catalog.schema_checking_store import SchemaCheckingStore
from system.datasets.tpch import generate_tpch, load_tpch
from system.query_optimization.simple_plan import run_simple_plan
from system.query_optimization.sql_to_query_graph import sql_to_query_graph
from system.stores.IndexedMVCC import IndexedTransactionalKeyValueStore
from system.tests.query_optimization.test_simple_plan import query_rows_compiled
from system.tests.query_optimization.test_sql_to_query_graph import (
    TpchTest,
    tpch_texts,
)

DISCLAIMER: str = (
    "This workload is derived from the TPC-H Benchmark and is not comparable to published TPC-H Benchmark results, "
    "as this implementation does not comply with all requirements of the TPC-H Benchmark."
)

# runs a query text of the namespace tpch on a store in an open transaction and returns its rows:
Engine = Callable[[str, SchemaCheckingStore, int], list[tuple[Any, ...]]]

# ExplainDB's ways to run a query, timed from the text to the rows, the translation into the query graph included.
# A later optimizer step adds its own entry here:
ENGINES: dict[str, Engine] = {
    "interpreted": lambda text, store, TA_id: run_simple_plan(
        sql_to_query_graph(text, store, TA_id, "tpch"), store, TA_id
    ),
    # end to end: writes the rows of the table scans to files, generates the code and runs it:
    "compiled": lambda text, store, TA_id: query_rows_compiled(
        sql_to_query_graph(text, store, TA_id, "tpch"), store, TA_id
    ),
    # the same plans with the semi-join reduction by Bloom filters of the hash joins, see simple_plan:
    "interpreted+bloom": lambda text, store, TA_id: run_simple_plan(
        sql_to_query_graph(text, store, TA_id, "tpch"),
        store,
        TA_id,
        semi_join_reduction=True,
    ),
    "compiled+bloom": lambda text, store, TA_id: query_rows_compiled(
        sql_to_query_graph(text, store, TA_id, "tpch"),
        store,
        TA_id,
        semi_join_reduction=True,
    ),
}
# the modes in the order of the table: ExplainDB's engines, then DuckDB on the same data:
MODES: tuple[str, ...] = (*ENGINES, "duckdb")
# the engines timed without --modes: those without the semi-join reduction, which doubles the run time:
DEFAULT_MODES: tuple[str, ...] = ("interpreted", "compiled")
DEFAULT_SCALE_FACTORS: tuple[float, ...] = (0.01, 0.1)
DEFAULT_REPETITIONS: int = 3
# DuckDB runs on one thread, as ExplainDB does:
DUCKDB_THREADS: int = 1
# where the results go by default; git ignores this folder:
RESULTS_FOLDER: Path = ROOT / "benchmarks" / "tpch"
# provenance fields that should be equal for a meaningful comparison of two results files:
COMPARABLE_FIELDS: tuple[str, ...] = ("cpu", "machine", "duckdb_threads")

# runs a query in one mode and returns its rows:
QueryRunner = Callable[[], list[tuple[Any, ...]]]


@dataclass(frozen=True)
class Timing:
    """The timed runs of one query in one mode at one scale factor."""

    # the number of the TPC-H query:
    query: int
    # one of MODES:
    mode: str
    # the seconds of each repetition:
    seconds: list[float]
    # the number of rows the query returned, the same in every mode:
    rows: int

    @property
    def median(self) -> float:
        """The median seconds of the repetitions."""
        return statistics.median(self.seconds)


@dataclass(frozen=True)
class ScaleFactorRun:
    """All timings at one scale factor, measured in one process."""

    scale_factor: float
    # the seconds to load TPC-H into the store with load_tpch (dbgen in DuckDB included):
    load_seconds: float
    # the peak resident memory of the whole process (store, DuckDB, the files of compiled runs), in bytes:
    peak_memory_bytes: int
    timings: list[Timing]

    def to_json(self) -> dict[str, Any]:
        """Returns the run as JSON values, with the median of each timing added for the reader of the file."""
        data: dict[str, Any] = asdict(self)
        for timing, entry in zip(self.timings, data["timings"]):
            entry["median_seconds"] = timing.median
        return data

    @staticmethod
    def from_json(data: dict[str, Any]) -> ScaleFactorRun:
        """Reads a run written by :meth:`to_json`; the medians are computed again, not read."""
        return ScaleFactorRun(
            scale_factor=float(data["scale_factor"]),
            load_seconds=float(data["load_seconds"]),
            peak_memory_bytes=int(data["peak_memory_bytes"]),
            timings=[
                Timing(
                    int(entry["query"]),
                    str(entry["mode"]),
                    [float(second) for second in entry["seconds"]],
                    int(entry["rows"]),
                )
                for entry in data["timings"]
            ],
        )


def peak_memory_bytes() -> int:
    """Returns the peak resident memory of this process so far, in bytes (``ru_maxrss`` counts KiB on Linux); 0 on
    Windows, which has no module ``resource``."""
    if sys.platform == "win32":
        return 0
    import resource  # pylint: disable=import-outside-toplevel

    peak: int = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak if sys.platform == "darwin" else peak * 1024


def duckdb_rows(
    connection: duckdb.DuckDBPyConnection, text: str
) -> list[tuple[Any, ...]]:
    """Runs a query in DuckDB and returns all its rows."""
    return connection.execute(text).fetchall()


def time_runs(run: QueryRunner, repetitions: int) -> tuple[list[float], int]:
    """Times `repetitions` runs of a query, with the garbage collector off during each run, as ``timeit`` does.

    :param run: Runs the query and returns its rows.
    :param repetitions: The number of timed runs, at least 1.
    :return: The seconds of each run, and the number of rows the runs returned.
    :raises ValueError: If the runs return different numbers of rows.
    """
    seconds: list[float] = []
    counts: set[int] = set()
    for _ in range(repetitions):
        gc.collect()
        gc.disable()
        try:
            start: float = time.perf_counter()
            rows: list[tuple[Any, ...]] = run()
            seconds.append(time.perf_counter() - start)
        finally:
            gc.enable()
        counts.add(len(rows))
        del rows
    if len(counts) != 1:
        raise ValueError(f"the runs returned different numbers of rows: {counts}")
    return seconds, counts.pop()


def time_scale_factor(  # pylint: disable=too-many-locals
    scale_factor: float,
    queries: Sequence[int],
    repetitions: int,
    progress: Callable[[str], None] = lambda message: None,
    modes: Sequence[str] = DEFAULT_MODES,
) -> ScaleFactorRun:
    """Loads TPC-H at one scale factor into a store and into DuckDB, and times each query in the given modes and in
    DuckDB.

    Every mode is timed from the query text to the rows. DuckDB runs on one thread, after one untimed run that warms
    up its caches; ExplainDB's modes get no untimed run, so their first timed run also pays any one-off cost of
    the process, which the median of several repetitions hides. Each mode must return as many rows as DuckDB; that
    the rows are the same is checked by the tests of the simple plan.

    :param scale_factor: The scale factor of ``dbgen``.
    :param queries: The numbers of the queries, each one of ``TpchTest.FULL_QUERIES``.
    :param repetitions: The timed runs per query and mode, at least 1.
    :param progress: Called with a line of text before each query.
    :param modes: The modes of ExplainDB to time, each a key of ``ENGINES``.
    :return: The timings in the order of ``MODES``, with the load time and the peak memory of this process.
    :raises ValueError: If `repetitions` is less than 1, a query is not one of ``TpchTest.FULL_QUERIES``, a mode is
        not a key of ``ENGINES``, or a mode returns another number of rows than DuckDB.
    """
    if repetitions < 1:
        raise ValueError("at least one repetition is needed")
    unknown_modes: list[str] = [mode for mode in modes if mode not in ENGINES]
    if unknown_modes:
        raise ValueError(f"the modes {unknown_modes} do not exist")
    unknown: list[int] = [q for q in queries if q not in TpchTest.FULL_QUERIES]
    if unknown:
        raise ValueError(f"the queries {unknown} do not run in full")
    texts: dict[int, str] = tpch_texts()

    # the store, loaded in a transaction left open, as in the TPC-H tests:
    start: float = time.perf_counter()
    store: SchemaCheckingStore = SchemaCheckingStore(
        IndexedTransactionalKeyValueStore()
    )
    TA_id: int = store.begin_transaction()
    load_tpch(store, TA_id, scale_factor=scale_factor)
    load_seconds: float = time.perf_counter() - start

    connection: duckdb.DuckDBPyConnection = generate_tpch(scale_factor)
    try:
        connection.execute(f"SET threads = {DUCKDB_THREADS}")
        timings: list[Timing] = []
        for number in queries:
            progress(f"scale factor {scale_factor}: Q{number}")
            text: str = texts[number]

            # DuckDB first, as its row count is the one the other modes must return:
            in_duckdb: QueryRunner = functools.partial(duckdb_rows, connection, text)
            in_duckdb()
            measured: dict[str, tuple[list[float], int]] = {
                "duckdb": time_runs(in_duckdb, repetitions)
            }
            for mode in modes:
                measured[mode] = time_runs(
                    functools.partial(ENGINES[mode], text, store, TA_id), repetitions
                )

            # the row counts agree with DuckDB's:
            expected: int = measured["duckdb"][1]
            for mode in (mode for mode in MODES if mode in measured):
                seconds, rows = measured[mode]
                if rows != expected:
                    raise ValueError(
                        f"Q{number} {mode}: {rows} rows instead of DuckDB's {expected}"
                    )
                timings.append(Timing(number, mode, seconds, rows))
    finally:
        connection.close()
    return ScaleFactorRun(scale_factor, load_seconds, peak_memory_bytes(), timings)


def run_in_process(
    scale_factor: float,
    queries: Sequence[int],
    repetitions: int,
    modes: Sequence[str] = DEFAULT_MODES,
) -> ScaleFactorRun:
    """Runs :func:`time_scale_factor` in a new Python process, so that the peak memory is that of one scale factor.

    The process writes its run to a temporary file, as anything that the code under test prints would spoil the
    standard output; its progress and errors go to the terminal. The parameters are those of
    :func:`time_scale_factor`.

    :return: The run that the process wrote.
    :raises ValueError: If `modes` is empty.
    :raises subprocess.CalledProcessError: If the process fails.
    """
    if not modes:
        raise ValueError("at least one mode is needed")
    with tempfile.TemporaryDirectory() as folder:
        result: Path = Path(folder) / "run.json"
        run_command(
            [
                sys.executable,
                "-m",
                "system.benchmarks.tpch",
                f"--worker={result}",
                "--scale-factors",
                repr(scale_factor),
                "--repetitions",
                str(repetitions),
                "--queries",
                *(str(number) for number in queries),
                "--modes",
                *modes,
            ],
            ROOT,
        )
        return ScaleFactorRun.from_json(json.loads(result.read_text(encoding="utf-8")))


def provenance() -> dict[str, Any]:
    """Returns where and when the results are measured: machine, versions and git commit, without host or user name.

    Like :func:`system.benchmarks.run.provenance`, with DuckDB instead of Rust.
    """
    return {
        "date": datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds"),
        "cpu": cpu_model(run_command),
        # the processor architecture, e.g. arm64:
        "machine": platform.machine(),
        "cores": os.cpu_count(),
        "os": platform.platform(terse=True),
        "python": platform.python_version(),
        "duckdb": duckdb.__version__,
        "duckdb_threads": DUCKDB_THREADS,
        "git_commit": run_command(["git", "rev-parse", "HEAD"], ROOT).strip(),
        "git_dirty": run_command(["git", "status", "--porcelain"], ROOT).strip() != "",
    }


def results_json(
    started_from: dict[str, Any], repetitions: int, runs: list[ScaleFactorRun]
) -> dict[str, Any]:
    """Returns the contents of a results file: the disclaimer, the provenance and the runs."""
    return {
        "disclaimer": DISCLAIMER,
        "provenance": started_from,
        "repetitions": repetitions,
        "scale_factors": [run.to_json() for run in runs],
    }


def default_output(started_from: dict[str, Any]) -> Path:
    """Returns a file in RESULTS_FOLDER named after the start of the run, to the second, and its commit."""
    stamp: str = started_from["date"].replace(":", "").replace("+0000", "Z")
    return RESULTS_FOLDER / f"{stamp}-{started_from['git_commit'][:8]}.json"


def comparison_warnings(
    new: dict[str, Any], old: dict[str, Any], repetitions: tuple[int, int]
) -> list[str]:
    """Returns a warning for each provenance field of COMPARABLE_FIELDS that differs between two runs, and for
    different repetitions.

    :param new: The provenance of the new run.
    :param old: The provenance of the earlier run.
    :param repetitions: The repetitions of the new and of the earlier run.
    """
    warnings: list[str] = [
        f"the runs differ in {name}: {old.get(name)!r} before, {new.get(name)!r} now"
        for name in COMPARABLE_FIELDS
        if new.get(name) != old.get(name)
    ]
    if repetitions[0] != repetitions[1]:
        warnings.append(
            f"the runs differ in repetitions: {repetitions[1]} before, {repetitions[0]} now"
        )
    return warnings


def format_table(
    runs: list[ScaleFactorRun], baseline: list[ScaleFactorRun] | None = None
) -> str:
    """Formats the medians of the runs as one table per scale factor, one line per query and one column per mode
    that the runs timed.

    With a baseline, each mode also shows the baseline's median divided by this median (above 1: faster now) where
    both runs have the scale factor, query and mode; ``-`` where the baseline has none.

    :param runs: The runs to show.
    :param baseline: The runs of an earlier results file, or None.
    :return: The tables, a note on what is timed, and the disclaimer.
    """
    old: dict[tuple[float, int, str], float] = {
        (run.scale_factor, timing.query, timing.mode): timing.median
        for run in baseline or []
        for timing in run.timings
    }
    # the modes the runs timed, in the order of MODES:
    timed: list[str] = [
        mode
        for mode in MODES
        if any(timing.mode == mode for run in runs for timing in run.timings)
    ]
    columns: list[str] = ["query", "rows"]
    for mode in timed:
        columns.append(f"{mode} [s]")
        if baseline is not None:
            columns.append("old/new")
    # each column 16 characters wide, or one more than its header, so that a long header keeps a space before it:
    widths: list[int] = [max(16, len(column) + 1) for column in columns]
    lines: list[str] = []
    for run in runs:
        lines.append(
            f"scale factor {run.scale_factor}: load {run.load_seconds:.1f} s, "
            f"peak memory {run.peak_memory_bytes / 2**20:.0f} MiB"
        )
        lines.append(
            "".join(f"{column:>{width}}" for column, width in zip(columns, widths))
        )
        by_query: dict[int, dict[str, Timing]] = {}
        for timing in run.timings:
            by_query.setdefault(timing.query, {})[timing.mode] = timing
        for query, timings in by_query.items():
            cells: list[str] = [f"Q{query}", str(next(iter(timings.values())).rows)]
            for mode in timed:
                current: Timing | None = timings.get(mode)
                cells.append("-" if current is None else f"{current.median:.4f}")
                if baseline is not None:
                    before: float | None = old.get((run.scale_factor, query, mode))
                    cells.append(
                        "-"
                        if current is None or before is None
                        else f"{before / current.median:.2f}"
                    )
            lines.append(
                "".join(f"{cell:>{width}}" for cell, width in zip(cells, widths))
            )
        lines.append("")
    lines.append(
        "Medians from the query text to the rows; compiled includes writing the rows of the table scans to files "
        "and generating the code. Peak memory is that of the whole process, DuckDB's copy of the data included."
    )
    lines.append(DISCLAIMER)
    return "\n".join(lines)


def main(arguments: list[str]) -> None:
    """Times the queries at each scale factor in its own process, writes the results and prints the table."""
    parser: argparse.ArgumentParser = argparse.ArgumentParser(
        prog="python -m system.benchmarks.tpch",
        description="Times the TPC-H queries ExplainDB runs in full, interpreted and compiled, each without and with "
        "the semi-join reduction (--modes), and in DuckDB. " + DISCLAIMER,
    )
    parser.add_argument(
        "--scale-factors",
        type=float,
        nargs="+",
        default=list(DEFAULT_SCALE_FACTORS),
        help="the scale factors (default 0.01 0.1)",
    )
    parser.add_argument(
        "--queries",
        type=int,
        nargs="+",
        default=list(TpchTest.FULL_QUERIES),
        help="the query numbers (default: all queries that run in full)",
    )
    parser.add_argument(
        "--repetitions",
        type=int,
        default=DEFAULT_REPETITIONS,
        help=f"timed runs per query and mode, at least 1 (default {DEFAULT_REPETITIONS})",
    )
    parser.add_argument(
        "--modes",
        nargs="+",
        choices=list(ENGINES),
        default=list(DEFAULT_MODES),
        help="the modes of ExplainDB to time; DuckDB always runs (default: "
        + " ".join(DEFAULT_MODES)
        + ")",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="where to write the results (default: a new file in benchmarks/tpch/)",
    )
    parser.add_argument(
        "--compare",
        type=Path,
        help="an earlier results file whose medians are shown beside the new ones",
    )
    # used by run_in_process: runs one scale factor in this process and writes its run to the given file:
    parser.add_argument("--worker", type=Path, help=argparse.SUPPRESS)
    options: argparse.Namespace = parser.parse_args(arguments)
    if options.repetitions < 1:
        parser.error("--repetitions must be at least 1")

    if options.worker is not None:
        if len(options.scale_factors) != 1:
            parser.error("--worker runs exactly one scale factor")
        run: ScaleFactorRun = time_scale_factor(
            options.scale_factors[0],
            options.queries,
            options.repetitions,
            lambda message: print(message, file=sys.stderr),
            options.modes,
        )
        options.worker.write_text(json.dumps(run.to_json()), encoding="utf-8")
        return

    # the earlier results are read first, so that a wrong path fails before the long run:
    old: dict[str, Any] | None = (
        json.loads(options.compare.read_text(encoding="utf-8"))
        if options.compare is not None
        else None
    )
    started_from: dict[str, Any] = provenance()
    output: Path = options.output or default_output(started_from)
    output.parent.mkdir(parents=True, exist_ok=True)
    # the file is written again after each scale factor, so that a failure later keeps the runs before it:
    runs: list[ScaleFactorRun] = []
    for scale_factor in options.scale_factors:
        runs.append(
            run_in_process(
                scale_factor, options.queries, options.repetitions, options.modes
            )
        )
        output.write_text(
            json.dumps(results_json(started_from, options.repetitions, runs), indent=2)
            + "\n",
            encoding="utf-8",
        )
    baseline: list[ScaleFactorRun] | None = None
    if old is not None:
        baseline = [ScaleFactorRun.from_json(run) for run in old["scale_factors"]]
        for warning in comparison_warnings(
            started_from, old["provenance"], (options.repetitions, old["repetitions"])
        ):
            print(f"warning: {warning}", file=sys.stderr)
    print(format_table(runs, baseline))
    print(f"wrote {output}", file=sys.stderr)


if __name__ == "__main__":
    main(sys.argv[1:])
