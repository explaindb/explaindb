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

"""Tests for the CI helper ``.ci/assign_tests.py`` that spreads the test modules over the parallel py_test jobs.

``.ci`` is not an importable package, so the module is loaded from its file path.
"""

import contextlib
import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from unittest import mock

REPO_ROOT: Path = Path(__file__).resolve().parents[3]
SCRIPT_PATH: Path = REPO_ROOT / ".ci" / "assign_tests.py"

# prints, in a fresh process, the dotted names of the test modules that `unittest discover system/tests/` imports
# (its packages' __init__ modules left out), relative to system/tests as discovery names them:
DISCOVERY_SCRIPT: str = """
import unittest

class RecordingLoader(unittest.TestLoader):
    def loadTestsFromModule(self, module, *args, **kwargs):
        if not module.__file__.endswith("__init__.py"):
            print(module.__name__)
        return super().loadTestsFromModule(module, *args, **kwargs)

RecordingLoader().discover("system/tests/")
"""


def _load_script() -> ModuleType:
    """Loads ``.ci/assign_tests.py`` as a module."""
    spec = importlib.util.spec_from_file_location("assign_tests", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module: ModuleType = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class DiscoveryTest(unittest.TestCase):
    """Checks that the script finds the same test modules as ``unittest discover system/tests/``."""

    def test_modules_are_those_of_unittest_discovery(self) -> None:
        """The modules equal those that unittest's discovery imports, as dotted names from the repository root."""
        script: ModuleType = _load_script()

        # let unittest discover the tests in a process of its own, so that its imports do not touch this one:
        discovered: str = subprocess.run(
            [sys.executable, "-c", DISCOVERY_SCRIPT],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        self.assertEqual(
            sorted(f"system.tests.{name}" for name in discovered.split()),
            script.discover_test_modules(),
        )

    def test_only_test_files_in_packages_are_found(self) -> None:
        """Files named test*.py with a valid module name are found, also deeper down, but not in a folder without an
        ``__init__.py``."""
        script: ModuleType = _load_script()
        with tempfile.TemporaryDirectory(dir=REPO_ROOT / "system") as root:
            tests_dir: Path = Path(root)

            # test files and other files, in the start folder, in a package, in a nested package and in a plain
            # folder:
            for relative in [
                "test_a.py",
                "helper.py",
                "test-dash.py",
                "pkg/__init__.py",
                "pkg/test_b.py",
                "pkg/sub/__init__.py",
                "pkg/sub/test_c.py",
                "plain/test_d.py",
            ]:
                (tests_dir / relative).parent.mkdir(parents=True, exist_ok=True)
                (tests_dir / relative).touch()

            # only the test modules reachable through packages are found:
            prefix: str = f"system.{tests_dir.name}"
            self.assertEqual(
                [
                    f"{prefix}.pkg.sub.test_c",
                    f"{prefix}.pkg.test_b",
                    f"{prefix}.test_a",
                ],
                script.discover_test_modules(tests_dir),
            )


class PackingTest(unittest.TestCase):
    """Checks that the printed shares of the CI instances together run every test module exactly once."""

    def setUp(self) -> None:
        """Loads the script."""
        self.script: ModuleType = _load_script()

    def _share(self, index: int, total: int) -> list[str]:
        """Returns the modules that the script prints for instance ``index`` of ``total``."""
        output: io.StringIO = io.StringIO()
        environment: dict[str, str] = {
            "CI_NODE_INDEX": str(index),
            "CI_NODE_TOTAL": str(total),
        }
        # the packing log on stderr is not checked here:
        with (
            mock.patch.dict(os.environ, environment),
            mock.patch.object(sys, "argv", ["assign_tests.py"]),
            contextlib.redirect_stdout(output),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.script.main()
        return output.getvalue().splitlines()

    def test_shares_are_disjoint_and_cover_every_module(self) -> None:
        """For several numbers of instances, no module is printed twice and together they are all modules."""
        modules: list[str] = self.script.discover_test_modules()
        for total in [1, 2, 3, 4, 5, 8]:
            with self.subTest(total=total):
                # collect the shares of all instances:
                printed: list[str] = []
                for index in range(1, total + 1):
                    printed.extend(self._share(index, total))

                # each module appears once, and no module is missing:
                self.assertEqual(sorted(modules), sorted(printed))

    def test_processes_with_different_hash_seeds_agree(self) -> None:
        """Each CI job computes the packing in a process of its own; with a different hash seed (string hashes, and so
        the order of sets, differ between processes) the four shares are still disjoint and cover every module.
        """
        printed: list[str] = []
        for index in range(1, 5):
            # instance index runs with hash seed index, as if each were a CI job of its own:
            environment: dict[str, str] = os.environ | {
                "CI_NODE_INDEX": str(index),
                "CI_NODE_TOTAL": "4",
                "PYTHONHASHSEED": str(index),
            }
            printed.extend(
                subprocess.run(
                    [sys.executable, str(SCRIPT_PATH)],
                    env=environment,
                    capture_output=True,
                    text=True,
                    check=True,
                ).stdout.split()
            )

        # each module appears once, and no module is missing:
        self.assertEqual(self.script.discover_test_modules(), sorted(printed))

    def test_unknown_module_gets_the_default_weight(self) -> None:
        """A module without a weight counts DEFAULT_WEIGHT, so it lands on the instance with the least load."""
        bins: list[list[str]] = self.script.assign(
            ["heavy", "light", "new"], {"heavy": 100.0, "light": 1.0}, 2
        )
        self.assertEqual([["heavy"], ["new", "light"]], bins)

    def test_weights_name_only_existing_modules(self) -> None:
        """Every module in ``test_weights.tsv`` exists; a removed or renamed module must be removed there too."""
        weights: dict[str, float] = self.script.load_weights()
        self.assertTrue(weights)
        self.assertEqual(set(), set(weights) - set(self.script.discover_test_modules()))

    def test_instance_without_modules_fails(self) -> None:
        """An instance with no module stops with an error instead of printing nothing, as ``python -m unittest``
        without names would run the tests of the working directory instead."""
        total: int = len(self.script.discover_test_modules()) + 1
        with self.assertRaises(SystemExit) as raised:
            self._share(total, total)
        self.assertIn("has no test module", str(raised.exception.code))


if __name__ == "__main__":
    unittest.main()
