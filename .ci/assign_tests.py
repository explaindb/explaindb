#!/usr/bin/env python3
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

"""Assign the unit test modules to the parallel CI jobs of ``py_test`` by measured run time.

The job ``py_test`` runs with GitLab's ``parallel`` keyword across several
instances. This script finds the test modules that ``unittest discover
system/tests/`` would run, packs them onto the instances with the same LPT
bin-packing as ``assign_notebooks.py`` (heaviest module first, onto the least
loaded instance), using the run times in ``test_weights.tsv`` next to this
file, and prints the modules of this instance (``CI_NODE_INDEX`` of
``CI_NODE_TOTAL``, 1-based) as dotted names, one per line, for
``python -m unittest``. Every module goes to exactly one instance.

A module missing from the weights file gets DEFAULT_WEIGHT and still runs; a
name in the weights file that no longer exists is reported on stderr.

``--measure`` instead runs every module on its own under coverage, as CI does,
and prints a new weights file (see CONTRIBUTING.md, section Tests).
"""

from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import ModuleType

# the repository root and the start directory of `unittest discover system/tests/`:
REPO_ROOT: Path = Path(__file__).resolve().parents[1]
TESTS_DIR: Path = REPO_ROOT / "system" / "tests"

# the run time in seconds of every test module under coverage, read by load_weights of assign_notebooks.py:
WEIGHTS_FILE: Path = Path(__file__).with_name("test_weights.tsv")

# seconds assumed for a test module missing from the weights file: a little above the mean of the measured modules
# (3.7 s), so that a new module neither piles onto one instance nor counts as free:
DEFAULT_WEIGHT: float = 5.0

# the file names unittest's discovery imports as test modules: its pattern test*.py, restricted to valid module names
# (unittest.loader.VALID_MODULE_NAME):
TEST_MODULE: re.Pattern[str] = re.compile(r"test\w*\.py")


def _load_assign_notebooks() -> ModuleType:
    """Loads ``assign_notebooks.py`` next to this file, whose weights parser and LPT packing this script shares.

    ``.ci`` is no package, so the module is loaded from its file path.

    @return: the module
    """
    spec = importlib.util.spec_from_file_location(
        "assign_notebooks", Path(__file__).with_name("assign_notebooks.py")
    )
    assert spec is not None and spec.loader is not None
    module: ModuleType = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_ASSIGN_NOTEBOOKS: ModuleType = _load_assign_notebooks()


def load_weights(path: Path = WEIGHTS_FILE) -> dict[str, float]:
    """Returns the run time in seconds of every test module in the weights file, see
    ``assign_notebooks.load_weights``.

    @param path: the weights file
    @return: the run time of each module named in the file
    """
    return _ASSIGN_NOTEBOOKS.load_weights(path)


def discover_test_modules(tests_dir: Path = TESTS_DIR) -> list[str]:
    """Returns the test modules that ``unittest discover`` run on ``tests_dir`` imports, as sorted dotted names.

    As unittest's discovery, it takes every file matching TEST_MODULE and goes into a subdirectory only if the
    subdirectory has an ``__init__.py``. The names start at the repository root (``system.tests.repo.test_x``), so
    that ``python -m unittest`` run from the root imports them.

    @param tests_dir: the start directory of the discovery, below REPO_ROOT
    @return: the dotted names of the test modules
    """
    prefix: str = ".".join(tests_dir.relative_to(REPO_ROOT).parts)
    modules: list[str] = []
    for directory, subdirectories, files in os.walk(tests_dir):
        path: Path = Path(directory)
        # go only into packages, as unittest's discovery does:
        subdirectories[:] = [
            name for name in subdirectories if (path / name / "__init__.py").is_file()
        ]
        package: str = ".".join(
            [prefix, *path.relative_to(tests_dir).parts]
        ).removesuffix(".")
        modules.extend(
            f"{package}.{name.removesuffix('.py')}"
            for name in files
            if TEST_MODULE.fullmatch(name)
        )
    return sorted(modules)


def assign(
    modules: list[str], weights: dict[str, float], num_bins: int
) -> list[list[str]]:
    """Packs the test modules into ``num_bins`` bins of about the same run time.

    The packing is the LPT bin-packing of ``assign_notebooks.assign``; a module without a weight counts
    DEFAULT_WEIGHT.

    @param modules: the dotted names of the test modules
    @param weights: the run time in seconds of each module with a known run time
    @param num_bins: the number of bins (CI instances)
    @return: the modules of each bin; every module is in exactly one bin
    """
    known: dict[str, float] = {
        module: weights.get(module, DEFAULT_WEIGHT) for module in modules
    }
    return _ASSIGN_NOTEBOOKS.assign(modules, known, num_bins)


def measure(modules: list[str]) -> list[tuple[float, str]]:
    """Runs every test module in a process of its own under coverage, as py_test does, and times it.

    The coverage data goes to a temporary file, which is removed afterwards. A failing module is timed all the same.

    @param modules: the dotted names of the test modules
    @return: (seconds, module) for each module, slowest first
    """
    times: list[tuple[float, str]] = []
    with tempfile.TemporaryDirectory() as data_dir:
        for module in modules:
            start: float = time.perf_counter()
            subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "coverage",
                    "run",
                    f"--data-file={Path(data_dir) / '.coverage'}",
                    "-m",
                    "unittest",
                    "-q",
                    module,
                ],
                cwd=REPO_ROOT,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            seconds: float = time.perf_counter() - start
            print(f"[measure] {seconds:7.1f}s  {module}", file=sys.stderr)
            times.append((seconds, module))
    return sorted(times, key=lambda entry: (-entry[0], entry[1]))


def main() -> None:
    """Prints this CI instance's test modules, one per line; with ``--measure``, a new weights file."""
    modules: list[str] = discover_test_modules()
    if sys.argv[1:] == ["--measure"]:
        print(
            "# Run time in seconds of every test module under coverage, used by assign_tests.py to\n"
            "# balance the parallel py_test jobs. Format: <seconds><TAB><module>. Written by\n"
            "# `uv run python .ci/assign_tests.py --measure` (see CONTRIBUTING.md, section Tests)."
        )
        for seconds, module in measure(modules):
            print(f"{seconds:.1f}\t{module}")
        return

    num_bins: int = int(os.environ.get("CI_NODE_TOTAL", "1"))
    index: int = int(os.environ.get("CI_NODE_INDEX", "1"))  # 1-based
    weights: dict[str, float] = load_weights()
    for stale in sorted(set(weights) - set(modules)):
        print(
            f"[pack] {stale} in {WEIGHTS_FILE.name} no longer exists", file=sys.stderr
        )
    bins: list[list[str]] = assign(modules, weights, num_bins)

    # log the full packing to stderr, so that the CI log shows how balanced it is:
    for bin_index, names in enumerate(bins, start=1):
        total: float = sum(weights.get(name, DEFAULT_WEIGHT) for name in names)
        print(
            f"[pack] node {bin_index}/{num_bins}: {total:6.1f}s  {len(names)} modules",
            file=sys.stderr,
        )

    # an empty list would make `python -m unittest` discover and run the tests of the working directory instead:
    if not bins[index - 1]:
        sys.exit(f"node {index}/{num_bins} has no test module")
    for name in bins[index - 1]:
        print(name)


if __name__ == "__main__":
    main()
