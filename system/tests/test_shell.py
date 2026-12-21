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
"""Tests for the SQL shell: splitting statements, the result box, the session, the commands, main and the banner."""

import contextlib
import dataclasses
import io
import json
import re
import unittest
from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from typing import Any
from unittest import mock

from system import shell
from system.catalog import catalog
from system.catalog.schema_checking_store import SchemaCheckingStore
from system.datasets.shop import shop_connection
from system.query_optimization.simple_plan import run_simple_plan
from system.shell import Shell, format_box, split_statements
from system.stores.keys import object_id
from system.tests.datasets.test_tpch import skip_unless_tpch_loads
from system.tests.query_optimization import test_simple_plan
from system.tests.query_optimization.test_sql_to_query_graph import (
    CUSTOMER,
    NATION,
    ORDERS,
)

#: escape codes that set colours or move the cursor:
ESCAPE_CODE: re.Pattern[str] = re.compile(r"\x1b(\[[0-9;?]*[A-Za-z]|[78])")


class FakeTerminal(io.StringIO):
    """A text stream that says it is a terminal."""

    def isatty(self) -> bool:
        """See :meth:`io.IOBase.isatty`; always True."""
        return True


class SplitStatementsTest(unittest.TestCase):
    """Statements end at semicolons outside strings and comments; an open string or comment waits for more."""

    def test_two_statements_on_one_line(self) -> None:
        """Each semicolon ends a statement; the text after the last one is the rest."""
        split = split_statements("SELECT 1; SELECT 2; SELECT")
        self.assertEqual(split.statements, ["SELECT 1", "SELECT 2"])
        self.assertEqual(split.rest, " SELECT")

    def test_semicolons_in_strings_and_comments_do_not_end_a_statement(self) -> None:
        """A semicolon in a string, in a line comment or in a block comment is part of the statement."""
        text: str = "SELECT 'a;b' -- c;\n, /* d; */ 2;"
        self.assertEqual(
            split_statements(text).statements, ["SELECT 'a;b' -- c;\n, /* d; */ 2"]
        )

    def test_pieces_without_tokens_are_dropped(self) -> None:
        """``;;``, a lone ``;`` and a comment between semicolons are no statements."""
        split = split_statements(";; SELECT 1;; -- nothing\n; ")
        self.assertEqual(split.statements, ["SELECT 1"])
        self.assertEqual(split.rest, " ")

    def test_an_unterminated_string_waits_for_more(self) -> None:
        """The statements before an open string are complete; the open one is the rest."""
        split = split_statements("SELECT 1; SELECT 'a;\n")
        self.assertEqual(split.statements, ["SELECT 1"])
        self.assertEqual(split.rest, " SELECT 'a;\n")

        # the next line closes the string and the statement:
        split = split_statements(split.rest + "b';")
        self.assertEqual(split.statements, ["SELECT 'a;\nb'"])

    def test_an_unterminated_comment_without_semicolon_before_is_all_rest(self) -> None:
        """Without a complete statement before an open comment, the whole text is the rest."""
        split = split_statements("SELECT /* open;")
        self.assertEqual(split.statements, [])
        self.assertEqual(split.rest, "SELECT /* open;")


class FormatBoxTest(unittest.TestCase):
    """The box looks like the one of DuckDB's ``.show()``, without the row of types (checked with DuckDB 1.1.3)."""

    def test_values_of_every_type(self) -> None:
        """Numbers and NULL are right-aligned, text, dates and booleans left; headers are centred."""
        box: str = format_box(
            ["id", "name", "total", "d", "b", "n", "f"],
            [
                (1, "Ada", Decimal("1.50"), date(2024, 1, 1), True, None, 0.1),
                (
                    22,
                    "Bobby Tables",
                    Decimal("-10.00"),
                    date(2025, 1, 1),
                    False,
                    3,
                    2.5,
                ),
            ],
        )
        self.assertEqual(
            box,
            "┌────┬──────────────┬────────┬────────────┬───────┬──────┬─────┐\n"
            "│ id │     name     │ total  │     d      │   b   │  n   │  f  │\n"
            "├────┼──────────────┼────────┼────────────┼───────┼──────┼─────┤\n"
            "│  1 │ Ada          │   1.50 │ 2024-01-01 │ true  │ NULL │ 0.1 │\n"
            "│ 22 │ Bobby Tables │ -10.00 │ 2025-01-01 │ false │    3 │ 2.5 │\n"
            "└────┴──────────────┴────────┴────────────┴───────┴──────┴─────┘\n",
        )

    def test_a_decimal_keeps_its_scale_and_a_newline_is_escaped(self) -> None:
        """A Decimal shows all digits of its scale without exponent; a newline in a string shows as ``\\n``."""
        box: str = format_box(["x", "s"], [(Decimal("1E-7"), "a\nb")])
        self.assertIn("│ 0.0000001 │ a\\nb │", box)

    def test_no_rows(self) -> None:
        """An empty result shows ``0 rows`` across all columns."""
        self.assertEqual(
            format_box(["id", "name", "z"], []),
            "┌────┬──────┬───┐\n"
            "│ id │ name │ z │\n"
            "├────┴──────┴───┤\n"
            "│    0 rows     │\n"
            "└───────────────┘\n",
        )

    def test_no_rows_of_a_narrow_column(self) -> None:
        """A column narrower than ``0 rows`` is widened, as in DuckDB."""
        self.assertEqual(
            format_box(["x"], []),
            "┌────────┐\n│   x    │\n├────────┤\n│ 0 rows │\n└────────┘\n",
        )


class ShopShellTestCase(test_simple_plan.ShopDuckDBTestCase):
    """A shell over the shop tables with the sample rows, committed, with its output and errors in strings."""

    def setUp(self) -> None:
        """Commits the sample rows and opens a shell on them."""
        super().setUp()
        self.store.commit_transaction(self.TA_id)
        self.out: io.StringIO = io.StringIO()
        self.err: io.StringIO = io.StringIO()
        self.shell: Shell = Shell(self.store, "shop", self.out, self.err)

    def transactions(self) -> int:
        """The number of entries in the transaction table of the store."""
        return len(self.store.store.TD)


class StatementTest(ShopShellTestCase):
    """Statements run in a transaction of their own; errors go to the error stream and the session goes on."""

    QUERY: str = (
        "SELECT o.id AS o_id, c.name AS c_name, o.total, o.order_date FROM customer c, orders o "
        "WHERE c.id = o.customer_id AND o.total > 1 ORDER BY o.id"
    )

    def test_rows_are_those_of_duckdb_with_every_engine_and_bloom_setting(self) -> None:
        """The shell passes the engine and the Bloom setting on, and shows DuckDB's rows in the order of ORDER BY."""
        # the rows of DuckDB, as the box shows them:
        expected: list[tuple[Any, ...]] = self.connection.execute(self.QUERY).fetchall()
        expected_box: str = format_box(
            ["o_id", "c_name", "total", "order_date"], expected
        )
        for engine in shell.ENGINES:
            for bloom in ("off", "on"):
                with self.subTest(engine=engine, bloom=bloom):
                    # switch the settings and run the query:
                    self.out.seek(0)
                    self.out.truncate()
                    self.shell.run_text(
                        f".engine {engine}\n.bloom {bloom}\n{self.QUERY};"
                    )
                    self.assertEqual(self.out.getvalue(), expected_box)
                    self.assertEqual(self.err.getvalue(), "")

    def test_engine_and_bloom_reach_the_runner(self) -> None:
        """``.engine`` chooses ``compiled`` of the runner, ``.bloom`` its ``semi_join_reduction``."""
        with mock.patch.object(
            shell, "run_simple_plan", wraps=run_simple_plan
        ) as runner:
            # interpreted with the reduction:
            self.shell.run_text(".bloom on\nSELECT n.name FROM nation n;")
            self.assertTrue(runner.call_args.kwargs["semi_join_reduction"])
            self.assertFalse(runner.call_args.kwargs["compiled"])

            # compiled without it:
            self.shell.run_text(
                ".bloom off\n.engine compiled\nSELECT n.name FROM nation n;"
            )
            self.assertFalse(runner.call_args.kwargs["semi_join_reduction"])
            self.assertTrue(runner.call_args.kwargs["compiled"])
            self.assertEqual(runner.call_count, 2)

    def test_errors_go_to_the_error_stream_and_the_session_goes_on(self) -> None:
        """Unsupported SQL, an unknown table, a parse error and INSERT are errors; the next statement still runs."""
        before: int = self.transactions()
        self.shell.run_text(
            "SELECT row_number() OVER () FROM nation n;\n"
            "SELECT x FROM missing;\n"
            "SELEC 1;\n"
            "INSERT INTO nation VALUES (9, 'X');\n"
            "SELECT n.id FROM nation n WHERE n.id = 1;"
        )
        # one line per error, nothing of it in the results:
        errors: list[str] = [
            line
            for line in self.err.getvalue().splitlines()
            if line.startswith("Error: ")
        ]
        self.assertEqual(len(errors), 4, self.err.getvalue())
        self.assertNotIn("\x1b", self.err.getvalue())
        self.assertIn("is not supported", errors[0])
        self.assertIn("missing", errors[1])
        self.assertIn("INSERT", errors[3])

        # the last statement ran, and no transaction is left behind:
        self.assertEqual(self.out.getvalue(), format_box(["id"], [(1,)]))
        self.assertTrue(self.shell.failed)
        self.assertEqual(self.transactions(), before)

    def test_an_internal_error_is_reported_without_a_traceback(self) -> None:
        """An exception other than ValueError or ArithmeticError is an internal error, named by its type."""
        with mock.patch.object(
            shell, "run_simple_plan", side_effect=RuntimeError("boom")
        ):
            self.shell.run_text("SELECT n.name FROM nation n;")
        self.assertEqual(self.err.getvalue(), "Internal error (RuntimeError): boom\n")

    def test_an_interrupted_statement_leaves_no_transaction(self) -> None:
        """Ctrl-C during a run reaches the caller, after the transaction of the statement is aborted."""
        before: int = self.transactions()
        with (
            mock.patch.object(shell, "run_simple_plan", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.shell.run_text("SELECT n.name FROM nation n;")
        self.assertEqual(self.transactions(), before)

    def test_a_statement_spans_lines_and_the_last_needs_no_semicolon(self) -> None:
        """Lines collect until a semicolon; at the end of the input the rest runs as a statement."""
        self.shell.feed_line("SELECT n.id")
        self.assertTrue(self.shell.pending)
        self.shell.feed_line("FROM nation n WHERE n.id = 2")
        self.assertEqual(self.out.getvalue(), "")

        # the end of the input runs the rest:
        self.shell.finish()
        self.assertEqual(self.out.getvalue(), format_box(["id"], [(2,)]))
        self.assertFalse(self.shell.pending)

    def test_input_ending_inside_a_string_is_an_error(self) -> None:
        """A string that is still open at the end of the input is an error."""
        self.shell.run_text("SELECT 'open")
        self.assertEqual(
            self.err.getvalue(), "Error: the input ends inside a string or a comment\n"
        )
        self.assertTrue(self.shell.failed)


class ExplainTest(ShopShellTestCase):
    """EXPLAIN shows the query graph and the plan as JSON instead of the rows."""

    def test_explain_shows_graph_and_plan(self) -> None:
        """The graph's text, then the query document, which is valid JSON."""
        self.shell.run_text("explain SELECT n.name FROM nation n WHERE n.id < 3;")
        text: str = self.out.getvalue()
        # the graph, indented:
        self.assertTrue(text.startswith("query graph:\n  nodes:\n"), text)
        self.assertIn("    filter: n.id < 3\n", text)

        # the plan, a query document:
        plan: str = text.split("plan:\n", 1)[1]
        self.assertEqual(json.loads(plan)["format"], "explaindb-plan")
        self.assertEqual(self.err.getvalue(), "")

    def test_explain_with_bloom_notes_the_missing_filters(self) -> None:
        """With ``.bloom on``, a note says that the plan shown lacks the Bloom filters."""
        self.shell.run_text(".bloom on\nEXPLAIN SELECT n.name FROM nation n;")
        self.assertIn("without the Bloom filters", self.out.getvalue())

    def test_explain_of_a_subquery_in_a_derived_table_shows_the_graph_then_the_error(
        self,
    ) -> None:
        """A query whose derived table has a scalar subquery shows its graph; its plan has no query document yet, which
        the error says."""
        self.shell.run_text(
            "EXPLAIN SELECT t.id FROM (SELECT n.id FROM nation n "
            "WHERE n.id = (SELECT max(c.nation_id) FROM customer c)) t;"
        )
        self.assertTrue(self.out.getvalue().startswith("query graph:\n"))
        self.assertNotIn("plan:", self.out.getvalue())
        self.assertIn("derived table", self.err.getvalue())

    def test_explain_analyze_is_not_supported(self) -> None:
        """EXPLAIN ANALYZE is refused as not supported."""
        self.shell.run_text("EXPLAIN ANALYZE SELECT n.name FROM nation n;")
        self.assertIn("EXPLAIN ANALYZE is not supported", self.err.getvalue())
        self.assertEqual(self.out.getvalue(), "")


class DotCommandTest(ShopShellTestCase):
    """The commands that start with a dot."""

    def test_tables(self) -> None:
        """``.tables`` lists the tables, without the default namespace."""
        self.shell.run_text(".tables")
        self.assertEqual(self.out.getvalue(), "customer\nnation\norders\n")

    def test_settings_without_argument_show_the_current_value(self) -> None:
        """``.engine`` and ``.bloom`` alone show their setting."""
        self.shell.run_text(
            ".engine\n.bloom\n.engine compiled\n.bloom on\n.engine\n.bloom"
        )
        self.assertEqual(self.out.getvalue(), "interpreted\noff\ncompiled\non\n")

    def test_unknown_commands_and_arguments_are_errors(self) -> None:
        """An unknown command or a wrong argument is an error and changes nothing."""
        self.shell.run_text(".mode csv\n.engine vectorized\n.bloom maybe")
        self.assertEqual(len(self.err.getvalue().splitlines()), 3)
        self.assertEqual((self.shell.engine, self.shell.bloom), ("interpreted", False))
        self.assertTrue(self.shell.failed)

    def test_quit_stops_reading(self) -> None:
        """Nothing after ``.quit`` runs."""
        self.shell.run_text(".quit\nSELECT n.name FROM nation n;")
        self.assertTrue(self.shell.done)
        self.assertEqual(self.out.getvalue(), "")

    def test_help(self) -> None:
        """``.help`` lists every command."""
        self.shell.run_text(".help")
        for command in (
            ".bloom",
            ".engine",
            ".exit",
            ".help",
            ".quit",
            ".tables",
            "EXPLAIN",
        ):
            self.assertIn(command, self.out.getvalue())


def load_shop(
    store: SchemaCheckingStore, TA_id: int, namespace: str, scale_factor: float
) -> None:
    """Loads the shop tables with two nations into a namespace, in place of TPC-H; the scale factor is ignored.

    :param store: The store.
    :param TA_id: The open transaction.
    :param namespace: The namespace, ``tpch`` in the shell.
    :param scale_factor: Ignored.
    """
    del scale_factor
    catalog.create_namespace(store, namespace, TA_id)
    for schema in (NATION, CUSTOMER, ORDERS):
        catalog.create_table(
            store, dataclasses.replace(schema, namespace=namespace), TA_id
        )
    for key, name in ((1, "SPAIN"), (2, "ITALY")):
        store.insert_object(
            object_id(namespace, "nation", (key,)), {"id": key, "name": name}, TA_id
        )


class MainTest(unittest.TestCase):
    """The command line: ``-c``, a script on the standard input, the exit status and what goes where."""

    def run_main(
        self,
        arguments: Sequence[str],
        stdin: str = "",
        environ: dict[str, str] | None = None,
    ) -> tuple[int, str, str]:
        """Runs main with the shop tables in place of TPC-H.

        :param arguments: The command line.
        :param stdin: The standard input.
        :param environ: The environment.
        :return: The exit status, the standard output and the standard error.
        """
        out: io.StringIO = io.StringIO()
        err: io.StringIO = io.StringIO()
        status: int = shell.main(
            arguments,
            io.StringIO(stdin),
            out,
            err,
            load=load_shop,
            environ=environ or {},
        )
        return status, out.getvalue(), err.getvalue()

    def test_commands_without_semicolon(self) -> None:
        """``-c`` runs a statement without a semicolon; the box goes to stdout, the disclaimer to stderr."""
        status, out, err = self.run_main(
            ["--tpch", "0.01", "-c", "SELECT n.name FROM nation n ORDER BY n.name"]
        )
        self.assertEqual(status, 0)
        self.assertEqual(out, format_box(["name"], [("ITALY",), ("SPAIN",)]))
        self.assertIn("derived from the TPC-H Benchmark", err)

    def test_a_script_with_a_failing_statement(self) -> None:
        """A script on stdin runs every statement; one failure makes the exit status 1."""
        status, out, err = self.run_main(
            ["--tpch", "0.01"],
            "SELECT n.name FROM nation n WHERE n.id = 1;\nSELECT x FROM missing;\n"
            "SELECT n.name FROM nation n WHERE n.id = 2;\n",
        )
        self.assertEqual(status, 1)
        self.assertEqual(
            out, format_box(["name"], [("SPAIN",)]) + format_box(["name"], [("ITALY",)])
        )
        self.assertEqual(
            len([line for line in err.splitlines() if line.startswith("Error:")]), 1
        )

    def test_without_tpch_there_are_no_tables(self) -> None:
        """Without ``--tpch`` nothing is loaded and queries fail."""
        status, out, _ = self.run_main(["-c", ".tables"])
        self.assertEqual(status, 0)
        self.assertIn("no tables", out)
        status, _, err = self.run_main(["-c", "SELECT n.name FROM nation n"])
        self.assertEqual(status, 1)
        self.assertTrue(err.startswith("Error: "), err)

    def test_shop_loads_the_sample_tables(self) -> None:
        """``--shop`` loads the sample tables into the namespace ``shop``, which the queries use, and no disclaimer."""
        # the rows of DuckDB over the same sample tables:
        query: str = (
            "SELECT c.name, o.total FROM customer c, orders o WHERE c.id = o.customer_id ORDER BY o.total"
        )
        connection = shop_connection()
        expected: list[tuple[Any, ...]] = connection.execute(query).fetchall()
        connection.close()

        # the shell lists the three tables and shows the same rows:
        status, out, err = self.run_main(["--shop", "-c", f".tables\n{query}"])
        self.assertEqual(status, 0)
        self.assertEqual(
            out, "customer\nnation\norders\n" + format_box(["name", "total"], expected)
        )
        self.assertEqual(err, "")

    def test_shop_and_tpch_exclude_each_other(self) -> None:
        """``--shop`` with ``--tpch`` is a usage error."""
        with contextlib.redirect_stderr(io.StringIO()) as usage:
            with self.assertRaises(SystemExit) as raised:
                self.run_main(["--shop", "--tpch", "0.01", "-c", ".tables"])
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("not allowed with argument", usage.getvalue())

    def test_the_intro_names_the_loaded_data(self) -> None:
        """Interactive, the lines after the banner name the sample tables, TPC-H or the options that load data."""
        cases: list[tuple[list[str], str]] = [
            (["--shop"], "sample tables in shop"),
            (["--tpch", "0.01"], "TPC-H at scale factor 0.01 in tpch"),
            ([], "no tables (--tpch SF loads TPC-H, --shop sample tables)"),
        ]
        for arguments, expected in cases:
            with self.subTest(arguments=arguments):
                out: FakeTerminal = FakeTerminal()
                with mock.patch("builtins.input", side_effect=EOFError):
                    status: int = shell.main(
                        [*arguments, "--no-banner"],
                        FakeTerminal(),
                        out,
                        io.StringIO(),
                        load=load_shop,
                        environ={},
                    )
                self.assertEqual(status, 0)
                self.assertIn(expected, out.getvalue())

    def test_an_invalid_scale_factor_is_an_error(self) -> None:
        """A scale factor that the loader refuses ends the shell with status 1 and the loader's message."""
        err: io.StringIO = io.StringIO()
        status: int = shell.main(
            ["--tpch", "-1", "-c", ".tables"],
            io.StringIO(),
            io.StringIO(),
            err,
            environ={},
        )
        self.assertEqual(status, 1)
        self.assertTrue(err.getvalue().startswith("Error: "), err.getvalue())

    def test_an_interrupt_ends_a_script_with_status_130(self) -> None:
        """Ctrl-C outside the interactive mode ends the shell with status 130."""
        with mock.patch.object(shell, "run_simple_plan", side_effect=KeyboardInterrupt):
            status, _, err = self.run_main(
                ["--tpch", "0.01"], "SELECT n.name FROM nation n;\n"
            )
        self.assertEqual(status, 130)
        self.assertIn("Interrupted", err)

    def test_no_banner_outside_a_terminal(self) -> None:
        """Piped input, ``-c``, ``--no-banner``, ``NO_COLOR`` or ``TERM=dumb`` start without the banner."""
        cases: list[tuple[list[str], dict[str, str], bool]] = [
            # (arguments, environment, stdin is a terminal):
            ([], {}, False),
            (["-c", ".quit"], {}, True),
            (["--no-banner"], {}, True),
            ([], {"NO_COLOR": "1"}, True),
            ([], {"TERM": "dumb"}, True),
        ]
        for arguments, environ, terminal in cases:
            with self.subTest(arguments=arguments, environ=environ, terminal=terminal):
                stdin: io.StringIO = (
                    FakeTerminal(".quit\n") if terminal else io.StringIO(".quit\n")
                )
                out: FakeTerminal = FakeTerminal()
                # a terminal wide enough for the banner, so only the case at hand turns it off:
                with (
                    mock.patch.object(shell, "play_banner") as play,
                    mock.patch("builtins.input", side_effect=EOFError),
                    mock.patch.object(
                        shell.shutil,
                        "get_terminal_size",
                        return_value=mock.Mock(columns=100),
                    ),
                ):
                    shell.main(
                        arguments,
                        stdin,
                        out,
                        io.StringIO(),
                        load=load_shop,
                        environ=environ,
                    )
                play.assert_not_called()
                self.assertNotIn("\x1b", out.getvalue())

    def test_banner_on_a_terminal(self) -> None:
        """Interactive on a wide terminal, the banner plays before the prompt."""
        with (
            mock.patch.object(shell, "play_banner") as play,
            mock.patch("builtins.input", side_effect=EOFError),
            mock.patch.object(
                shell.shutil, "get_terminal_size", return_value=mock.Mock(columns=100)
            ),
        ):
            status: int = shell.main(
                [], FakeTerminal(), FakeTerminal(), io.StringIO(), environ={}
            )
        self.assertEqual(status, 0)
        play.assert_called_once()

    def test_real_tpch_lists_lineitem(self) -> None:
        """With the real loader at scale factor 0.01, ``.tables`` lists the TPC-H tables."""
        skip_unless_tpch_loads()
        out: io.StringIO = io.StringIO()
        status: int = shell.main(
            ["--tpch", "0.01", "-c", ".tables"],
            io.StringIO(),
            out,
            io.StringIO(),
            environ={},
        )
        self.assertEqual(status, 0)
        self.assertIn("lineitem\n", out.getvalue())


class BannerTest(unittest.TestCase):
    """The frames of the animated banner and how they are drawn."""

    def test_frames_are_deterministic(self) -> None:
        """Two calls give the same frames."""
        self.assertEqual(shell.banner_frames(True), shell.banner_frames(True))

    def test_the_last_frame_is_the_logo(self) -> None:
        """Without its colour codes, the last frame is the logo, indented, in both colour modes."""
        for truecolour in (True, False):
            with self.subTest(truecolour=truecolour):
                last: list[str] = shell.banner_frames(truecolour)[-1]
                self.assertEqual(
                    [ESCAPE_CODE.sub("", line) for line in last],
                    [shell.INDENT + line for line in shell.LOGO],
                )

    def test_every_frame_has_the_width_of_the_logo(self) -> None:
        """Every line of every frame is as wide as the indented logo, so frames overwrite each other fully."""
        width: int = len(shell.INDENT) + len(shell.LOGO[0])
        frames: list[list[str]] = shell.banner_frames(False)
        self.assertEqual(len(frames), shell.FRAME_COUNT)
        for frame in frames:
            self.assertEqual(len(frame), len(shell.LOGO))
            for line in frame:
                self.assertEqual(len(ESCAPE_CODE.sub("", line)), width)

    def test_the_logo_is_revealed_from_left_to_right(self) -> None:
        """The first frame shows only a part of the logo, each later frame at least as much."""
        frames: list[list[str]] = shell.banner_frames(True)
        shown: list[int] = [
            sum(len(ESCAPE_CODE.sub("", line).strip()) for line in frame)
            for frame in frames
        ]
        self.assertLess(shown[0], shown[-1])
        self.assertEqual(shown, sorted(shown))

    def test_colour_codes(self) -> None:
        """24-bit colours as they are, else the nearest colour of the 256-colour cube."""
        self.assertEqual(shell.colour_code((0, 198, 255), True), "\x1b[38;2;0;198;255m")
        # (0, 198, 255) is (0, 4, 5) in the cube: 16 + 0 * 36 + 4 * 6 + 5:
        self.assertEqual(shell.colour_code((0, 198, 255), False), "\x1b[38;5;45m")

    def test_the_letters_a_and_i_have_colours_of_their_own(self) -> None:
        """In the whole logo, the letters A and I are drawn in the warm colours of AI_GRADIENT, the rest not."""
        # the columns hold exactly the letters A and I (the second line shows them between L and N):
        self.assertEqual(
            shell.LOGO[1][shell.AI_COLUMNS.start - 1 : shell.AI_COLUMNS.stop + 1],
            " ██╔══██╗██║█",
        )
        self.assertEqual(
            shell.LOGO[2][shell.AI_COLUMNS.start : shell.AI_COLUMNS.stop], "███████║██║"
        )

        # the top line of the last frame: a cell of A has the first AI colour, the cells beside A and I do not:
        top: str = shell.banner_frames(True)[-1][0]
        ai_code: str = shell.colour_code(shell.AI_GRADIENT[0], True)
        cells: list[tuple[str, str]] = []
        code: str = ""
        for part in re.findall(r"\x1b\[[0-9;]*m|.", top[len(shell.INDENT) :]):
            if part.startswith("\x1b"):
                code = part
            else:
                cells.append((code, part))
        self.assertEqual(cells[shell.AI_COLUMNS.start + 1], (ai_code, "█"))
        self.assertNotEqual(cells[shell.AI_COLUMNS.start - 2][0], ai_code)
        self.assertNotEqual(cells[shell.AI_COLUMNS.stop + 2][0], ai_code)

    def test_the_gradient_runs_through_its_colours(self) -> None:
        """The ends of the gradient are its first and last colour, the middle its middle one."""
        self.assertEqual(shell.gradient_colour(0), shell.GRADIENT[0])
        self.assertEqual(shell.gradient_colour(0.5), shell.GRADIENT[1])
        self.assertEqual(shell.gradient_colour(1), shell.GRADIENT[-1])

    def test_play_restores_the_cursor_and_the_colours(self) -> None:
        """After the frames, the colours are reset and the cursor is shown."""
        out: io.StringIO = io.StringIO()
        shell.play_banner(out, shell.banner_frames(False), sleep=lambda seconds: None)
        self.assertTrue(out.getvalue().endswith(shell.RESET + "\x1b[?25h"))

    def test_ctrl_c_skips_to_the_last_frame(self) -> None:
        """Ctrl-C during the animation draws the last frame at once and still restores the terminal."""
        frames: list[list[str]] = shell.banner_frames(False)
        out: io.StringIO = io.StringIO()
        shell.play_banner(out, frames, sleep=mock.Mock(side_effect=KeyboardInterrupt))
        text: str = out.getvalue()
        # the first frame, then the last, then the reset:
        self.assertEqual(text.count("\x1b8"), 2)
        self.assertIn("".join(line + "\x1b[K\n" for line in frames[-1]), text)
        self.assertTrue(text.endswith(shell.RESET + "\x1b[?25h"))


if __name__ == "__main__":
    unittest.main()
