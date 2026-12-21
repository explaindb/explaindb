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

"""Tests for the client of the Rust query program, with a stand-in for the program: no cargo needed."""

import datetime
import io
import subprocess
import unittest
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest import mock

from system.benchmarks import rust_engine
from system.benchmarks.rust_engine import (
    CargoNotFoundError,
    LoadAnswer,
    QueryAnswer,
    RustEngine,
    RustEngineError,
    RustQueryError,
)
from system.catalog.schema_checking_store import SchemaCheckingStore
from system.datasets.row_file import read_rows
from system.datasets.shop import load_shop
from system.stores.IndexedMVCC import IndexedTransactionalKeyValueStore


class RecordingStream(io.StringIO):
    """A stream of the stand-in program: keeps what the client writes and records when the client closes it."""

    def __init__(self, events: list[str], name: str = "input", text: str = "") -> None:
        """Creates the stream.

        :param events: The list that ``close`` appends ``"<name> closed"`` to.
        :param name: The name of the stream in the events.
        :param text: The text the stream starts with, e.g. the answers of the program.
        """
        super().__init__(text, newline="\n")
        self.events: list[str] = events
        self.name: str = name

    def close(self) -> None:
        """Records the closing and closes."""
        self.events.append(f"{self.name} closed")
        super().close()


class FakeProcess:
    """The process of the stand-in program: records waiting and killing; ``wait`` may time out once."""

    def __init__(self, events: list[str], hangs: bool = False) -> None:
        """Creates the process.

        :param events: The list that the process appends its events to.
        :param hangs: Whether the first ``wait`` with a timeout times out.
        """
        self.events: list[str] = events
        self.hangs: bool = hangs

    def wait(self, timeout: float | None = None) -> int:
        """Records the wait; times out the first time if the process hangs."""
        self.events.append(f"wait {timeout}")
        if self.hangs and timeout is not None:
            raise subprocess.TimeoutExpired(["run_queries"], timeout)
        return 0

    def kill(self) -> None:
        """Records the kill."""
        self.events.append("kill")


#: the answer of the program to a row file:
LOADED: str = '{"loaded":true,"tables":3,"rows":16,"seconds":0.5}\n'

#: the answer of the program to a query with three rows of every kind of value:
ROWS: str = (
    '{"seconds":[0.25,0.125],"row_count":3,"rows":['
    '[{"int":"1"},{"decimal":"1.50"},{"float":"nan"}],'
    '[{"str":"Ada"},{"date":"2024-01-01"},null],'
    '[{"float":"-0.0"},{"int":"170141183460469231731687303715884105727"},{"float":"1e+16"}]]}\n'
)


def engine_with(answers: str, events: list[str] | None = None) -> RustEngine:
    """An engine that talks to a stand-in program with the answers ``answers``.

    :param answers: The output of the program, its answer lines.
    :param events: The list of the events of the input and the process; a new one if None.
    :return: The engine.
    """
    recorded: list[str] = [] if events is None else events
    return RustEngine(
        RecordingStream(recorded),
        RecordingStream(recorded, "output", answers),
        FakeProcess(recorded),
    )


def written(engine: RustEngine) -> str:
    """The text that an engine has written to the program so far.

    :param engine: The engine of :func:`engine_with`.
    :return: The text.
    """
    stream: Any = engine._requests  # pylint: disable=protected-access
    return stream.getvalue()


class AnswerTest(unittest.TestCase):
    """The answers of the program become typed rows, and errors become exceptions."""

    def test_a_query_answer_gives_typed_rows(self) -> None:
        """The values of the rows are read as Python writes them: ints, Decimals with their scale, floats, strings,
        dates and None."""
        engine: RustEngine = engine_with(ROWS)
        answer: QueryAnswer = engine.run({"format": "explaindb-plan"}, repetitions=2)

        # the seconds of both runs and the number of rows:
        self.assertEqual(answer.seconds, (0.25, 0.125))
        self.assertEqual(answer.row_count, 3)

        # every value with its type:
        assert answer.rows is not None
        first, second, third = answer.rows
        self.assertEqual(first[:2], (1, Decimal("1.50")))
        self.assertEqual(first[1].as_tuple(), Decimal("1.50").as_tuple())
        self.assertNotEqual(first[2], first[2])
        self.assertEqual(second, ("Ada", datetime.date(2024, 1, 1), None))
        self.assertEqual(str(third[0]), "-0.0")
        self.assertEqual(third[1:], (2**127 - 1, 1e16))
        self.assertIs(type(third[2]), float)

    def test_the_request_is_one_line_of_json(self) -> None:
        """A query is sent as one line with the document, the repetitions and whether the rows are wanted."""
        engine: RustEngine = engine_with(
            '{"seconds":[0.5],"row_count":0,"rows":null}\n'
        )
        answer: QueryAnswer = engine.run({"a": [1, "ü"]}, repetitions=1, rows=False)
        self.assertEqual(answer, QueryAnswer((0.5,), 0, None))
        self.assertEqual(
            written(engine), '{"query":{"a":[1,"ü"]},"repetitions":1,"rows":false}\n'
        )

    def test_an_error_answer_is_a_rust_query_error_and_the_next_query_runs(
        self,
    ) -> None:
        """An error answer raises RustQueryError with its message; the engine reads the next answer after it."""
        engine: RustEngine = engine_with(
            '{"error":"1 * 10 needs more than 38 digits"}\n' + ROWS
        )
        with self.assertRaises(RustQueryError) as raised:
            engine.send("{not json")
        self.assertEqual(str(raised.exception), "1 * 10 needs more than 38 digits")
        self.assertEqual(engine.run({}).row_count, 3)

    def test_answers_outside_the_protocol_are_rust_engine_errors(self) -> None:
        """An answer that is no JSON object, lacks a key, has wrong types or other rows than announced, or no answer
        at all, is a RustEngineError, whose message shows no value."""
        wrong: list[tuple[str, str]] = [
            ("", "no answer"),
            ('{"error":"cut off"}', "a line without its end"),
            ("not json\n", "no JSON"),
            ("[1]\n", "no object"),
            ('{"seconds":[0.5],"row_count":0}\n', "a key missing"),
            ('{"seconds":[],"row_count":0,"rows":null}\n', "no seconds"),
            ('{"seconds":[1],"row_count":0,"rows":null}\n', "seconds no float"),
            ('{"seconds":[0.5],"row_count":true,"rows":null}\n', "a bool as count"),
            ('{"seconds":[0.5],"row_count":2,"rows":[[]]}\n', "fewer rows"),
            ('{"seconds":[0.5],"row_count":1,"rows":[1]}\n', "a row no list"),
            (
                '{"seconds":[0.5],"row_count":1,"rows":[[{"int":"secret"}]]}\n',
                "no value",
            ),
            ('{"error":7}\n', "an error that is no text"),
        ]
        for answers, case in wrong:
            with self.subTest(case=case):
                with self.assertRaises(RustEngineError) as raised:
                    engine_with(answers).run({})
                self.assertNotIn("secret", str(raised.exception))

    def test_a_request_of_several_lines_is_refused(self) -> None:
        """send refuses a line end inside the request, which would make two requests."""
        engine: RustEngine = engine_with(ROWS)
        with self.assertRaises(ValueError):
            engine.send('{"query":1}\n{"query":2}')
        self.assertEqual(written(engine), "")


class LoadTest(unittest.TestCase):
    """The rows of a store go to the program as a row file, and its answer is read."""

    def setUp(self) -> None:
        """Creates a store with the shop tables and their sample rows, in an open transaction."""
        self.store: SchemaCheckingStore = SchemaCheckingStore(
            IndexedTransactionalKeyValueStore()
        )
        self.TA_id: int = self.store.begin_transaction()
        load_shop(self.store, self.TA_id)

    def test_the_rows_of_the_store_are_written_as_a_row_file(self) -> None:
        """load writes the row file of the tables, in the order given, and returns the answer of the program."""
        engine: RustEngine = engine_with(LOADED)
        answer: LoadAnswer = engine.load(
            self.store, self.TA_id, "shop", ["orders", "nation"]
        )
        self.assertEqual(answer, LoadAnswer(3, 16, 0.5))
        self.assertEqual(engine.loaded, answer)

        # the text written is a row file of both tables:
        tables = list(read_rows(io.StringIO(written(engine), newline="\n")))
        self.assertEqual([table.table for table in tables], ["orders", "nation"])

    def test_a_refused_row_file_is_a_rust_engine_error_with_the_message(
        self,
    ) -> None:
        """An error answer to the row file raises RustEngineError with the message of the program."""
        engine: RustEngine = engine_with('{"error":"row 1 of shop.orders: bad"}\n')
        with self.assertRaisesRegex(RustEngineError, "row 1 of shop.orders: bad"):
            engine.load(self.store, self.TA_id, "shop", ["orders"])

    def test_other_answers_to_the_row_file_are_rust_engine_errors(self) -> None:
        """An answer to the row file without its keys, or with wrong types, is a RustEngineError."""
        for answers in (
            '{"loaded":false,"tables":3,"rows":16,"seconds":0.5}\n',
            '{"loaded":true,"tables":3,"rows":-1,"seconds":0.5}\n',
            '{"loaded":true,"tables":3,"rows":16}\n',
            ROWS,
        ):
            with self.subTest(answers=answers):
                with self.assertRaises(RustEngineError):
                    engine_with(answers).load(
                        self.store, self.TA_id, "shop", ["nation"]
                    )


class CloseTest(unittest.TestCase):
    """The engine closes the input and the output of the program before it waits for it."""

    def test_close_closes_both_streams_before_waiting(self) -> None:
        """The input and the output are closed first, then the engine waits for the program with a timeout."""
        events: list[str] = []
        with engine_with("", events):
            pass
        self.assertEqual(
            events,
            ["input closed", "output closed", f"wait {rust_engine.CLOSE_SECONDS}"],
        )

    def test_a_program_that_does_not_end_is_killed(self) -> None:
        """A program still running after the timeout is killed and waited for."""
        events: list[str] = []
        engine: RustEngine = RustEngine(
            RecordingStream(events),
            RecordingStream(events, "output"),
            FakeProcess(events, hangs=True),
        )
        engine.close()
        self.assertEqual(
            events,
            [
                "input closed",
                "output closed",
                f"wait {rust_engine.CLOSE_SECONDS}",
                "kill",
                "wait None",
            ],
        )

    def test_a_closed_engine_raises_rust_engine_error(self) -> None:
        """After close, run, send and load raise RustEngineError, and a second close does nothing."""
        events: list[str] = []
        engine: RustEngine = engine_with(ROWS, events)
        engine.close()

        # every use of the engine is refused:
        with self.assertRaisesRegex(RustEngineError, "closed"):
            engine.run({})
        with self.assertRaisesRegex(RustEngineError, "closed"):
            engine.send("{}")
        with self.assertRaisesRegex(RustEngineError, "closed"):
            engine.load(
                SchemaCheckingStore(IndexedTransactionalKeyValueStore()), 1, "shop", []
            )

        # closing again neither closes nor waits again:
        engine.close()
        self.assertEqual(len(events), 3)


class BuildTest(unittest.TestCase):
    """The program is built by cargo in release mode, as the benchmark program."""

    def test_cargo_builds_the_example_into_the_target_folder(self) -> None:
        """build_program runs cargo with the example and the target folder of the benchmarks in the Rust folder."""
        commands: list[tuple[list[str], Path]] = []

        def runner(arguments: list[str], directory: Path) -> str:
            """Records the command instead of running it."""
            commands.append((arguments, directory))
            return ""

        with mock.patch.object(rust_engine.shutil, "which", return_value="/bin/cargo"):
            program: Path = rust_engine.build_program(runner)
        self.assertEqual(
            program, rust_engine.RUST_TARGET / "release/examples/run_queries"
        )
        self.assertEqual(
            commands,
            [
                (
                    [
                        "cargo",
                        "build",
                        "--release",
                        "--locked",
                        "--example",
                        "run_queries",
                        "--target-dir",
                        str(rust_engine.RUST_TARGET),
                    ],
                    rust_engine.RUST_FOLDER,
                )
            ],
        )

    def test_without_cargo_the_build_raises_cargo_not_found(self) -> None:
        """Without cargo on the path, build_program raises CargoNotFoundError and runs nothing."""
        runner: mock.Mock = mock.Mock()
        with mock.patch.object(rust_engine.shutil, "which", return_value=None):
            with self.assertRaises(CargoNotFoundError):
                rust_engine.build_program(runner)
        runner.assert_not_called()


if __name__ == "__main__":
    unittest.main()
