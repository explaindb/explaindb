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

"""Runs query documents of Python in the Rust query program, generated/rust/examples/queries/run_queries.rs.

:func:`build_program` builds the program with ``cargo``; :meth:`RustEngine.start` starts it, writes the rows of the
tables of a store into it as a row file (see :mod:`system.datasets.row_file`) and waits for its answer; then
:meth:`RustEngine.run` sends query documents of :func:`~system.query_optimization.simple_plan.query_to_json` and
returns their rows, read with :func:`~system.query_processing.plan_json.value_from_json`, and the seconds that Rust
took. The program talks over its standard input and output, one line per request and one per answer:

.. code-block:: text

    client writes                                         program answers
    the row file, up to its end line                      {"loaded":true,"tables":8,"rows":86805,"seconds":0.25}
    {"query":DOC,"repetitions":3,"rows":true}             {"seconds":[...],"row_count":4,"rows":[[...],...]}
    {"query":DOC,"repetitions":1,"rows":false}            {"seconds":[...],"row_count":4,"rows":null}
    a malformed line                                      {"error":"..."}

Each run of a query is timed in Rust alone and covers checking the document, building the operators, running the
subqueries and the plan; the pipe and the reading of the answer are not counted. After an error the program reads
the next request; after an error of the row file it ends. One program holds the rows of one store, read in one
transaction, so it serves every query over these rows.

Use the engine as a context manager, so that the program ends::

    program: Path = build_program()
    with RustEngine.start(program, store, TA_id, "tpch", ["region", "nation", ...]) as engine:
        answer: QueryAnswer = engine.run(query_to_json(graph, store, TA_id))
"""

from __future__ import annotations

import io
import shutil
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Any, Protocol, TextIO

from system.benchmarks.run import (
    RUST_FOLDER,
    RUST_TARGET,
    CommandRunner,
    run_command,
)
from system.catalog.schema_checking_store import SchemaCheckingStore
from system.datasets.row_file import write_rows
from system.query_processing.plan_json import dump_json, parse_json, value_from_json

#: the query program, built by :func:`build_program`:
PROGRAM: Path = RUST_TARGET / "release" / "examples" / "run_queries"

#: how many seconds :meth:`RustEngine.close` waits for the program to end after closing its input, before it kills it:
CLOSE_SECONDS: float = 60.0

# the keys of the answers:
_LOADED_KEYS: frozenset[str] = frozenset({"loaded", "tables", "rows", "seconds"})
_QUERY_KEYS: frozenset[str] = frozenset({"seconds", "row_count", "rows"})


class CargoNotFoundError(RuntimeError):
    """``cargo``, which builds the Rust program, is not installed; a caller may skip the Rust part instead."""


class RustEngineError(RuntimeError):
    """The program ended, refused the row file or broke the protocol; it serves no further query."""


class RustQueryError(ValueError):
    """The program answered a query with an error, e.g. a DECIMAL overflow or a malformed document; it serves the next
    query."""


@dataclass(frozen=True)
class LoadAnswer:
    """The answer of the program to the row file."""

    #: the number of tables it loaded:
    tables: int
    #: the number of rows it loaded:
    rows: int
    #: the seconds it took to read and load them, measured in Rust; they include waiting for Python to write the row
    #: file into the pipe:
    seconds: float


@dataclass(frozen=True)
class QueryAnswer:
    """The answer of the program to a query."""

    #: the seconds of each run, in order:
    seconds: tuple[float, ...]
    #: the number of rows of the query:
    row_count: int
    #: the rows of the last run, each a tuple of one value per output, as :func:`run_simple_plan` returns them; None
    #: if the request asked for none:
    rows: list[tuple[Any, ...]] | None


class EngineProcess(Protocol):
    """The part of a :class:`subprocess.Popen` that the engine uses to end the program."""

    def wait(self, timeout: float | None = None) -> int:
        """Waits for the program to end.

        :param timeout: The most seconds to wait, None for no limit.
        :return: The exit status of the program.
        :raises subprocess.TimeoutExpired: If the program has not ended within ``timeout``.
        """
        ...  # pylint: disable=unnecessary-ellipsis

    def kill(self) -> None:
        """Kills the program."""
        ...  # pylint: disable=unnecessary-ellipsis


def build_program(runner: CommandRunner = run_command) -> Path:
    """Builds the query program in release mode into the target folder of the benchmarks, as
    :func:`~system.benchmarks.run.build_rust` builds the benchmark program.

    :param runner: Runs the command of ``cargo`` in the Rust folder.
    :return: The path of the program, :data:`PROGRAM`.
    :raises CargoNotFoundError: If ``cargo`` is not found on the path.
    :raises subprocess.CalledProcessError: If the build fails.
    """
    if shutil.which("cargo") is None:
        raise CargoNotFoundError(
            "cargo is not installed, see generated/rust/README.md, section Installing Rust"
        )
    runner(
        [
            "cargo",
            "build",
            "--release",
            "--locked",
            "--example",
            "run_queries",
            "--target-dir",
            str(RUST_TARGET),
        ],
        RUST_FOLDER,
    )
    return PROGRAM


class RustEngine:
    """The query program, started once per store: it holds the rows of the store and runs query documents over them.

    The engine writes requests to the program's input and reads its answers from the program's output, both text with
    ``\\n`` line ends. Created by :meth:`start`, or directly with streams of one's own, e.g. in tests.
    """

    def __init__(
        self,
        requests: TextIO,
        answers: TextIO,
        process: EngineProcess | None = None,
    ) -> None:
        """Creates an engine that talks over two streams; :meth:`load` then writes the row file.

        :param requests: The input of the program, opened with ``newline="\\n"``.
        :param answers: The output of the program, opened with ``newline="\\n"``.
        :param process: The running program, which :meth:`close` waits for; None if there is none to wait for.
        """
        self._requests: TextIO = requests
        self._answers: TextIO = answers
        self._process: EngineProcess | None = process
        #: the answer to the row file, once :meth:`load` has it:
        self.loaded: LoadAnswer | None = None
        # whether close has run:
        self._closed: bool = False

    @classmethod
    def start(
        cls,
        program: Path,
        store: SchemaCheckingStore,
        TA_id: int,
        namespace: str,
        tables: Sequence[str],
    ) -> RustEngine:
        """Starts the program and loads the rows of tables of a store into it, see :meth:`load`.

        The program is started without a shell; its error output goes to the error output of Python.

        :param program: The program, e.g. of :func:`build_program`.
        :param store: The store holding the tables and their schemas.
        :param TA_id: The id of the open transaction that the rows are read in.
        :param namespace: The namespace of the tables, e.g. ``tpch``.
        :param tables: The names of the tables, each once.
        :return: The engine, with :attr:`loaded` set.
        :raises RustEngineError: As :meth:`load`.
        :raises ValueError: As :func:`~system.datasets.row_file.write_rows`.
        :raises OSError: If the program cannot be started.
        """
        process: subprocess.Popen[bytes] = subprocess.Popen(
            [str(program)], stdin=subprocess.PIPE, stdout=subprocess.PIPE
        )
        assert process.stdin is not None and process.stdout is not None
        engine: RustEngine = cls(
            io.TextIOWrapper(process.stdin, encoding="utf-8", newline="\n"),
            io.TextIOWrapper(process.stdout, encoding="utf-8", newline="\n"),
            process,
        )
        try:
            engine.load(store, TA_id, namespace, tables)
        except BaseException:
            engine.close()
            raise
        return engine

    def load(
        self,
        store: SchemaCheckingStore,
        TA_id: int,
        namespace: str,
        tables: Sequence[str],
    ) -> LoadAnswer:
        """Writes the rows of tables of a store as a row file to the program and reads its answer.

        :param store: The store holding the tables and their schemas.
        :param TA_id: The id of the open transaction that the rows are read in.
        :param namespace: The namespace of the tables, e.g. ``tpch``.
        :param tables: The names of the tables, each once.
        :return: The answer, also kept in :attr:`loaded`.
        :raises RustEngineError: If the program refuses the row file (with its message), ends or answers anything else,
            or the engine is closed.
        :raises ValueError: As :func:`~system.datasets.row_file.write_rows`.
        """
        self._check_open()
        try:
            write_rows(store, TA_id, namespace, tables, self._requests)
            self._requests.flush()
        except BrokenPipeError:
            # the program ended early; its answer, if any, says why:
            pass
        data: dict[str, Any] = self._answer()
        if set(data) == {"error"}:
            raise RustEngineError(f"the program refused the rows: {data['error']}")
        if (
            set(data) != _LOADED_KEYS
            or data["loaded"] is not True
            or not _is_count(data["tables"])
            or not _is_count(data["rows"])
            or not _is_seconds(data["seconds"])
        ):
            raise RustEngineError("the program answered the rows with something else")
        self.loaded = LoadAnswer(data["tables"], data["rows"], data["seconds"])
        return self.loaded

    def run(
        self, document: dict[str, Any], repetitions: int = 1, rows: bool = True
    ) -> QueryAnswer:
        """Runs a query document ``repetitions`` times in the program and returns the answer.

        There is no timeout: the call waits as long as the program takes to answer, see :meth:`_answer`.

        :param document: The document, e.g. of :func:`~system.query_optimization.simple_plan.query_to_json`.
        :param repetitions: How often the query runs, each run timed alone, from 1 to 1000.
        :param rows: Whether the answer holds the rows of the last run, or only their number.
        :return: The answer.
        :raises RustQueryError: If the program answers with an error.
        :raises RustEngineError: As :meth:`send`.
        :raises ValueError: As :func:`~system.query_processing.plan_json.dump_json`.
        """
        request: str = dump_json(
            {"query": document, "repetitions": repetitions, "rows": rows}
        )
        return self.send(request)

    def send(self, line: str) -> QueryAnswer:
        """Sends one request line as it is, also a malformed one, and returns the answer.

        :param line: The request, without a line end.
        :return: The answer.
        :raises ValueError: If the line holds a line end.
        :raises RustQueryError: If the program answers with an error.
        :raises RustEngineError: If the program ended or answers anything else, or the engine is closed.
        """
        self._check_open()
        if "\n" in line or "\r" in line:
            raise ValueError("a request is one line")
        try:
            self._requests.write(line + "\n")
            self._requests.flush()
        except BrokenPipeError as error:
            raise RustEngineError("the program has ended") from error
        data: dict[str, Any] = self._answer()
        if set(data) == {"error"} and isinstance(data["error"], str):
            raise RustQueryError(data["error"])
        if (
            set(data) != _QUERY_KEYS
            or not isinstance(data["seconds"], list)
            or not data["seconds"]
            or not all(_is_seconds(seconds) for seconds in data["seconds"])
            or not _is_count(data["row_count"])
        ):
            raise RustEngineError("the program answered the query with something else")
        return QueryAnswer(
            tuple(data["seconds"]),
            data["row_count"],
            _rows(data["rows"], data["row_count"]),
        )

    def _answer(self) -> dict[str, Any]:
        """Reads one answer line.

        There is no timeout on an answer: a query that runs for long, or a program that hangs without ending, keeps the
        caller waiting; only a program that ends gives an error at once.

        :return: The answer, a JSON object.
        :raises RustEngineError: If the program ended before the end of the line, or the line is no JSON object.
        """
        line: str = self._answers.readline()
        if not line.endswith("\n"):
            raise RustEngineError("the program ended without an answer")
        try:
            data: Any = parse_json(line[:-1])
        except ValueError as error:
            raise RustEngineError("the program answered no JSON") from error
        if not isinstance(data, dict):
            raise RustEngineError("the program answered no JSON object")
        return data

    def _check_open(self) -> None:
        """Checks that the engine is not closed.

        :raises RustEngineError: If :meth:`close` has run.
        """
        if self._closed:
            raise RustEngineError("the engine is closed")

    def close(self) -> None:
        """Closes the input and the output of the program, so that it ends, then waits for it; kills it after
        :data:`CLOSE_SECONDS`. Closing twice does nothing more.

        Both streams are closed before waiting: a program that waits for more input, or that is blocked writing an
        answer nobody reads, ends at once and cannot make the caller wait for ever.
        """
        if self._closed:
            return
        self._closed = True
        for stream in (self._requests, self._answers):
            try:
                stream.close()
            except OSError:
                # the program ended without reading what was written last:
                pass
        if self._process is not None:
            try:
                self._process.wait(timeout=CLOSE_SECONDS)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait()

    def __enter__(self) -> RustEngine:
        """Returns the engine itself."""
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Closes the engine, see :meth:`close`."""
        self.close()


def _is_count(value: Any) -> bool:
    """Whether a JSON value is a count: an int (not a bool) of 0 or more.

    :param value: The value.
    :return: True for a count.
    """
    return type(value) is int and value >= 0  # pylint: disable=unidiomatic-typecheck


def _is_seconds(value: Any) -> bool:
    """Whether a JSON value is a number of seconds: a float of 0 or more.

    :param value: The value.
    :return: True for seconds.
    """
    return type(value) is float and value >= 0  # pylint: disable=unidiomatic-typecheck


def _rows(data: Any, row_count: int) -> list[tuple[Any, ...]] | None:
    """Reads the rows of an answer.

    :param data: The JSON of the rows: a list of lists of values of
        :func:`~system.query_processing.plan_json.value_to_json`, or None.
    :param row_count: The number of rows the answer announces.
    :return: The rows, each a tuple, or None.
    :raises RustEngineError: If the rows are no list of lists of values, or not ``row_count`` many.
    """
    if data is None:
        return None
    if not isinstance(data, list) or len(data) != row_count:
        raise RustEngineError("the program answered the query with other rows")
    rows: list[tuple[Any, ...]] = []
    for index, row in enumerate(data):
        if not isinstance(row, list):
            raise RustEngineError(f"the program answered row {index} as no list")
        try:
            rows.append(
                tuple(
                    value_from_json(value, f"rows[{index}][{position}]")
                    for position, value in enumerate(row)
                )
            )
        except ValueError:
            # the message names the row only, as the value may be data of a benchmark ("from None" drops the
            # message of the reader, which shows it):
            raise RustEngineError(
                f"the program answered row {index} with something that is no value"
            ) from None
    return rows
