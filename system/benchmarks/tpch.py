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

"""Times the TPC-H queries that ExplainDB runs in full: the simple plan in five modes, and DuckDB.

Four modes run the plan in Python, interpreted and compiled, each without and with the semi-join reduction; the mode
``rust`` runs the plan of ``interpreted`` in the Rust query program (see :mod:`system.benchmarks.rust_engine`). By
default only ``interpreted`` and ``compiled`` run, ``--modes`` chooses others.

Run as ``python -m system.benchmarks.tpch``. Each scale factor runs in its own process, which loads TPC-H into a
store and into DuckDB and times every query in every chosen mode. The results go to a JSON file in
``benchmarks/tpch/``, which git ignores, and a table goes to the standard output; ``--compare`` puts the medians of
an earlier run beside them. The files hold times and row counts only, no TPC-H data, texts or answers.

The mode ``rust`` builds the query program with ``cargo`` once per scale factor (not timed), starts it and writes the
rows of the store into it (timed as ``rust_load_seconds``). Each repetition then has two parts: the Python front end,
from the query text over the query graph to the plan document as JSON text (``front_end_seconds``), and the run in
Rust, timed by the program itself (``rust_seconds``); the time of the repetition is their sum. The pipe, Rust's
parsing of the request line and the answer back to Python are not counted; at scale factor 0.01 they are under 1 %
of a query. A query whose plan has no document yet is listed as refused, one that Rust answers with an error as
failed. Without ``cargo`` the mode is skipped with a warning, and the results say so.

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
import shutil
import statistics
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from contextlib import ExitStack
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import duckdb

from system.benchmarks.run import RUST_FOLDER, ROOT, cpu_model, run_command
from system.benchmarks.rust_engine import (
    CargoNotFoundError,
    QueryAnswer,
    RustEngine,
    RustQueryError,
    build_program,
)
from system.catalog.schema_checking_store import SchemaCheckingStore
from system.datasets.tpch import TPCH_TABLES, generate_tpch, load_tpch
from system.query_optimization.query_graph import QueryGraph
from system.query_optimization.simple_plan import query_to_json, run_simple_plan
from system.query_optimization.sql_to_query_graph import sql_to_query_graph
from system.query_processing.plan_json import dump_json
from system.stores.IndexedMVCC import IndexedTransactionalKeyValueStore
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
    # end to end: generates the code of the plan and runs it on the store:
    "compiled": lambda text, store, TA_id: run_simple_plan(
        sql_to_query_graph(text, store, TA_id, "tpch"), store, TA_id, compiled=True
    ),
    # the same plans with the semi-join reduction by Bloom filters of the hash joins, see simple_plan:
    "interpreted+bloom": lambda text, store, TA_id: run_simple_plan(
        sql_to_query_graph(text, store, TA_id, "tpch"),
        store,
        TA_id,
        semi_join_reduction=True,
    ),
    "compiled+bloom": lambda text, store, TA_id: run_simple_plan(
        sql_to_query_graph(text, store, TA_id, "tpch"),
        store,
        TA_id,
        semi_join_reduction=True,
        compiled=True,
    ),
}
# the plan of "interpreted", run in the Rust query program; timed apart from ENGINES, see time_rust_runs:
RUST_MODE: str = "rust"
# the modes of ExplainDB that --modes chooses from:
EXPLAINDB_MODES: tuple[str, ...] = (*ENGINES, RUST_MODE)
# the modes in the order of the table: ExplainDB's engines, then DuckDB on the same data:
MODES: tuple[str, ...] = (*EXPLAINDB_MODES, "duckdb")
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
# makes the plan document of a query and returns it as JSON text:
FrontEnd = Callable[[], str]


class QueryRefusedError(ValueError):
    """The plan of a query has no query document, e.g. as :func:`query_to_json` does not cover it yet."""


@dataclass(frozen=True)
class Timing:
    """The timed runs of one query in one mode at one scale factor."""

    # the number of the TPC-H query:
    query: int
    # one of MODES:
    mode: str
    # the seconds of each repetition; in the mode rust the sum of the two parts below:
    seconds: list[float]
    # the number of rows the query returned, the same in every mode:
    rows: int
    # only in the mode rust: the seconds of the Python front end of each repetition:
    front_end_seconds: list[float] | None = None
    # only in the mode rust: the seconds of the run in Rust of each repetition:
    rust_seconds: list[float] | None = None

    @property
    def median(self) -> float:
        """The median seconds of the repetitions."""
        return statistics.median(self.seconds)


@dataclass(frozen=True)
class Refusal:
    """A query that a mode could not run; the reason goes to the terminal only, as it may quote the query or its
    data."""

    # the number of the TPC-H query:
    query: int
    # one of MODES:
    mode: str
    # "refused": the plan has no query document; "failed": the Rust program answered the query with an error:
    kind: str = "refused"


@dataclass(frozen=True)
class ScaleFactorRun:
    """All timings at one scale factor, measured in one process."""

    scale_factor: float
    # the seconds to load TPC-H into the store with load_tpch (dbgen in DuckDB included):
    load_seconds: float
    # the peak resident memory of the whole process (store, DuckDB, not the Rust program), in bytes:
    peak_memory_bytes: int
    timings: list[Timing]
    # the seconds to start the Rust program and write the rows of the store into it; None without the mode rust:
    rust_load_seconds: float | None = None
    # the queries that a mode refused or failed, without a timing:
    refused: list[Refusal] = field(default_factory=list)
    # whether the mode rust was chosen but skipped, as cargo is not installed:
    rust_skipped: bool = False

    def to_json(self) -> dict[str, Any]:
        """Returns the run as JSON values, with the median of each timing added for the reader of the file."""
        data: dict[str, Any] = asdict(self)
        for timing, entry in zip(self.timings, data["timings"]):
            entry["median_seconds"] = timing.median
        return data

    @staticmethod
    def from_json(data: dict[str, Any]) -> ScaleFactorRun:
        """Reads a run written by :meth:`to_json`; the medians are computed again, not read. A file written before
        the mode rust existed lacks its fields, which then are None or empty."""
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
                    _seconds_or_none(entry.get("front_end_seconds")),
                    _seconds_or_none(entry.get("rust_seconds")),
                )
                for entry in data["timings"]
            ],
            rust_load_seconds=(
                None
                if data.get("rust_load_seconds") is None
                else float(data["rust_load_seconds"])
            ),
            refused=[
                Refusal(
                    int(entry["query"]),
                    str(entry["mode"]),
                    str(entry.get("kind", "refused")),
                )
                for entry in data.get("refused", [])
            ],
            rust_skipped=bool(data.get("rust_skipped", False)),
        )


def _seconds_or_none(data: Any) -> list[float] | None:
    """Reads a list of seconds of a results file, or None if the file has none.

    :param data: The JSON list of numbers, or None.
    :return: The seconds as floats, or None.
    """
    return None if data is None else [float(second) for second in data]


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


def rust_front_end(text: str, store: SchemaCheckingStore, TA_id: int) -> str:
    """The Python part of the mode rust: translates a query text of the namespace tpch into its query graph, plans it
    and returns its query document as JSON text, ready for the Rust program.

    :param text: The query text.
    :param store: The store holding the tables of TPC-H.
    :param TA_id: The id of the open transaction.
    :return: The document of :func:`query_to_json`, as one line of JSON.
    :raises QueryRefusedError: If :func:`query_to_json` or :func:`dump_json` refuses the plan.
    """
    graph: QueryGraph = sql_to_query_graph(text, store, TA_id, "tpch")
    try:
        return dump_json(query_to_json(graph, store, TA_id))
    except ValueError as error:
        raise QueryRefusedError(str(error)) from error


def rust_request(document: str) -> str:
    """The request line that runs a query document once in the Rust program, answered with the row count only.

    :param document: The document as JSON text, e.g. of :func:`rust_front_end`.
    :return: The line, without a line end.
    """
    return f'{{"query":{document},"repetitions":1,"rows":false}}'


def time_rust_runs(
    front_end: FrontEnd, engine: RustEngine, repetitions: int
) -> tuple[list[float], list[float], int]:
    """Times `repetitions` runs of a query in the mode rust, each in two parts: the front end in Python, with the
    garbage collector off as in :func:`time_runs`, and one run in Rust, timed by the program.

    Each repetition sends its own document in a request with one repetition, so that the front end and the Rust run
    of a repetition belong together; the pipe and the reading of the answer are not counted.

    :param front_end: Makes the plan document of the query as JSON text, e.g. :func:`rust_front_end`.
    :param engine: The running Rust program, holding the rows of the store.
    :param repetitions: The number of timed runs, at least 1.
    :return: The seconds of the front end and of Rust of each run, and the number of rows the runs returned.
    :raises QueryRefusedError: As `front_end`.
    :raises ValueError: If the runs return different numbers of rows.
    :raises RustQueryError: If the program answers with an error.
    :raises RustEngineError: If the program ended or broke the protocol.
    """
    front_end_seconds: list[float] = []
    rust_seconds: list[float] = []
    counts: set[int] = set()
    for _ in range(repetitions):
        gc.collect()
        gc.disable()
        try:
            start: float = time.perf_counter()
            document: str = front_end()
            front_end_seconds.append(time.perf_counter() - start)
        finally:
            gc.enable()
        answer: QueryAnswer = engine.send(rust_request(document))
        rust_seconds.append(answer.seconds[0])
        counts.add(answer.row_count)
    if len(counts) != 1:
        raise ValueError(f"the runs returned different numbers of rows: {counts}")
    return front_end_seconds, rust_seconds, counts.pop()


def start_rust_engine(
    store: SchemaCheckingStore, TA_id: int
) -> tuple[RustEngine, float] | None:
    """Builds the Rust program (not timed), starts it and writes the TPC-H tables of the store into it (timed).

    :param store: The store holding the tables of TPC-H.
    :param TA_id: The id of the open transaction that the rows are read in.
    :return: The running program and the seconds it took to start and load it, or None if ``cargo`` is not installed,
        after a warning on the error output.
    """
    try:
        program: Path = build_program()
    except CargoNotFoundError as error:
        print(f"warning: the mode rust is skipped: {error}", file=sys.stderr)
        return None
    start: float = time.perf_counter()
    engine: RustEngine = RustEngine.start(
        program, store, TA_id, "tpch", [table.name for table in TPCH_TABLES]
    )
    return engine, time.perf_counter() - start


def time_in_rust(
    number: int, front_end: FrontEnd, engine: RustEngine, repetitions: int
) -> Timing | Refusal:
    """Times a query in the mode rust with :func:`time_rust_runs`.

    A plan without a document gives a refusal of the kind ``refused``, an error answer of the program one of the kind
    ``failed``; each prints a warning, which names the query but shows neither its text nor rows.

    :param number: The number of the TPC-H query.
    :param front_end: Makes its plan document, e.g. :func:`rust_front_end` with the text of the query.
    :param engine: The running Rust program.
    :param repetitions: The number of timed runs, at least 1.
    :return: The timing, whose row count is not checked yet, or the refusal.
    :raises ValueError: If the runs return different numbers of rows.
    :raises RustEngineError: If the program ended or broke the protocol.
    """
    try:
        front_end_seconds, rust_seconds, rows = time_rust_runs(
            front_end, engine, repetitions
        )
    except QueryRefusedError as error:
        print(f"warning: Q{number} rust: refused: {error}", file=sys.stderr)
        return Refusal(number, RUST_MODE, "refused")
    except RustQueryError:
        # the message of the program may quote values of the data, so it is not shown:
        print(
            f"warning: Q{number} rust: failed: the program answered with an error",
            file=sys.stderr,
        )
        return Refusal(number, RUST_MODE, "failed")
    return Timing(
        number,
        RUST_MODE,
        [a + b for a, b in zip(front_end_seconds, rust_seconds)],
        rows,
        front_end_seconds,
        rust_seconds,
    )


def time_scale_factor(  # pylint: disable=too-many-locals
    scale_factor: float,
    queries: Sequence[int],
    repetitions: int,
    progress: Callable[[str], None] = lambda message: None,
    modes: Sequence[str] = DEFAULT_MODES,
) -> ScaleFactorRun:
    """Loads TPC-H at one scale factor into a store and into DuckDB, and times each query in the given modes and in
    DuckDB.

    Every mode is timed from the query text to the rows; the mode rust as described in :func:`time_rust_runs`, after
    :func:`start_rust_engine`, and without it if ``cargo`` is not installed. DuckDB runs on one thread, after one
    untimed run that warms up its caches; ExplainDB's modes get no untimed run, so their first timed run also pays any
    one-off cost of the process, which the median of several repetitions hides. Each mode must return as many rows as
    DuckDB; that the rows are the same is checked by the tests of the simple plan and of the Rust plans. A query that
    the mode rust refuses or fails gets a :class:`Refusal` instead of a timing, see :func:`time_in_rust`.

    :param scale_factor: The scale factor of ``dbgen``.
    :param queries: The numbers of the queries, each one of ``TpchTest.FULL_QUERIES``.
    :param repetitions: The timed runs per query and mode, at least 1.
    :param progress: Called with a line of text before each query.
    :param modes: The modes of ExplainDB to time, each one of ``EXPLAINDB_MODES``.
    :return: The timings in the order of ``MODES``, with the load times and the peak memory of this process.
    :raises ValueError: If `repetitions` is less than 1, a query is not one of ``TpchTest.FULL_QUERIES``, a mode is
        not one of ``EXPLAINDB_MODES``, or a mode returns another number of rows than DuckDB.
    :raises RustEngineError: If the Rust program ended or broke the protocol.
    """
    if repetitions < 1:
        raise ValueError("at least one repetition is needed")
    unknown_modes: list[str] = [mode for mode in modes if mode not in EXPLAINDB_MODES]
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

    with ExitStack() as cleanup:
        # the Rust program, if the mode rust is chosen and cargo is installed:
        started: tuple[RustEngine, float] | None = (
            start_rust_engine(store, TA_id) if RUST_MODE in modes else None
        )
        engine: RustEngine | None = (
            cleanup.enter_context(started[0]) if started is not None else None
        )

        connection: duckdb.DuckDBPyConnection = generate_tpch(scale_factor)
        cleanup.callback(connection.close)
        connection.execute(f"SET threads = {DUCKDB_THREADS}")
        timings: list[Timing] = []
        refused: list[Refusal] = []
        for number in queries:
            progress(f"scale factor {scale_factor}: Q{number}")
            text: str = texts[number]

            # DuckDB first, as its row count is the one the other modes must return:
            in_duckdb: QueryRunner = functools.partial(duckdb_rows, connection, text)
            in_duckdb()
            measured: dict[str, Timing] = {
                "duckdb": Timing(number, "duckdb", *time_runs(in_duckdb, repetitions))
            }
            for mode in modes:
                if mode != RUST_MODE:
                    in_mode: QueryRunner = functools.partial(
                        ENGINES[mode], text, store, TA_id
                    )
                    measured[mode] = Timing(
                        number, mode, *time_runs(in_mode, repetitions)
                    )
            if engine is not None:
                outcome: Timing | Refusal = time_in_rust(
                    number,
                    functools.partial(rust_front_end, text, store, TA_id),
                    engine,
                    repetitions,
                )
                if isinstance(outcome, Refusal):
                    refused.append(outcome)
                else:
                    measured[RUST_MODE] = outcome

            # the row counts agree with DuckDB's:
            expected: int = measured["duckdb"].rows
            for mode in (mode for mode in MODES if mode in measured):
                timing: Timing = measured[mode]
                if timing.rows != expected:
                    raise ValueError(
                        f"Q{number} {mode}: {timing.rows} rows instead of DuckDB's {expected}"
                    )
                timings.append(timing)
    return ScaleFactorRun(
        scale_factor,
        load_seconds,
        peak_memory_bytes(),
        timings,
        started[1] if started is not None else None,
        refused,
        rust_skipped=RUST_MODE in modes and started is None,
    )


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
        # the compiler of the mode rust, None if it is not installed:
        "rustc": (
            run_command(["rustc", "--version"], RUST_FOLDER).strip()
            if shutil.which("rustc") is not None
            else None
        ),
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


def format_table(  # pylint: disable=too-many-locals
    runs: list[ScaleFactorRun], baseline: list[ScaleFactorRun] | None = None
) -> str:
    """Formats the medians of the runs as one table per scale factor, one line per query and one column per mode
    that the runs timed; the mode rust shows the sum of its two parts, and ``refused`` or ``failed`` for a query
    without a timing.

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
    # the modes the runs timed or refused, in the order of MODES:
    timed: list[str] = [
        mode
        for mode in MODES
        if any(timing.mode == mode for run in runs for timing in run.timings)
        or any(refusal.mode == mode for run in runs for refusal in run.refused)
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
        rust_load: str = (
            ""
            if run.rust_load_seconds is None
            else f", load into Rust {run.rust_load_seconds:.1f} s"
        )
        if run.rust_skipped:
            rust_load = ", rust skipped: cargo is not installed"
        lines.append(
            f"scale factor {run.scale_factor}: load {run.load_seconds:.1f} s{rust_load}, "
            f"peak memory {run.peak_memory_bytes / 2**20:.0f} MiB"
        )
        lines.append(
            "".join(f"{column:>{width}}" for column, width in zip(columns, widths))
        )
        by_query: dict[int, dict[str, Timing]] = {}
        for timing in run.timings:
            by_query.setdefault(timing.query, {})[timing.mode] = timing
        refusals: dict[tuple[int, str], str] = {
            (refusal.query, refusal.mode): refusal.kind for refusal in run.refused
        }
        for query, timings in by_query.items():
            cells: list[str] = [f"Q{query}", str(next(iter(timings.values())).rows)]
            for mode in timed:
                current: Timing | None = timings.get(mode)
                if current is not None:
                    cells.append(f"{current.median:.4f}")
                else:
                    cells.append(refusals.get((query, mode), "-"))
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
        "Medians from the query text to the rows; compiled includes generating the code of the plan. "
        "Peak memory is that of the whole process, DuckDB's copy of the data included."
    )
    if RUST_MODE in timed:
        lines.append(
            "rust: the sum of the Python front end (from the text to the plan document as JSON) and the run in Rust; "
            "the results file keeps both parts. It leaves out the pipe, Rust's parsing of the request line and the "
            "answer back to Python, under 1 % of a query at scale factor 0.01. Peak memory does not include the Rust "
            "program; refused: the plan has no document yet; failed: Rust answered with an error."
        )
    lines.append(DISCLAIMER)
    return "\n".join(lines)


def main(arguments: list[str]) -> None:
    """Times the queries at each scale factor in its own process, writes the results and prints the table."""
    parser: argparse.ArgumentParser = argparse.ArgumentParser(
        prog="python -m system.benchmarks.tpch",
        description="Times the TPC-H queries ExplainDB runs in full, interpreted and compiled, each without and with "
        "the semi-join reduction, and in Rust (--modes), and in DuckDB. " + DISCLAIMER,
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
        choices=list(EXPLAINDB_MODES),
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
