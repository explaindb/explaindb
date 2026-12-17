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

"""Plan descriptions as data and functions that run one description in each execution mode of the query engine.

The tests in ``test_execution_modes.py`` describe each plan once and run it in every mode. This module holds no tests
itself: its name does not start with ``test``, so neither ``python -m unittest discover system/tests/`` (pattern
``test*.py``) nor pytest collects it.
"""

import math
import os
import pickle
from dataclasses import dataclass
from typing import Any

from system.interfaces.query_processing.operators import Operator
from system.query_processing.operators import SHJ, Collect, Filter, Scan
from system.query_processing.vectorized_operators import (
    VectorizedCollect,
    VectorizedFilter,
    VectorizedOperator,
    VectorizedScan,
)


@dataclass(frozen=True)
class ScanDesc:
    """A scan of the stored relation ``relation``, i.e. of the file ``<relation>.pkl`` of the data folder.

    ``num_tuples`` bounds the number of tuples read; ``None`` reads all of them.
    """

    relation: str
    num_tuples: int | None = None


@dataclass(frozen=True)
class FilterDesc:
    """A filter over ``child`` that keeps the tuples for which ``attribute op constant`` holds, e.g. ``price < 3.5``.

    A str constant only works in the interpreted and the vectorized mode; the compiled filter cannot handle it.
    """

    child: "PlanDesc"
    attribute: str
    op: str
    constant: int | float | str


@dataclass(frozen=True)
class JoinDesc:
    """A simple hash join that builds its hash table from ``left`` and probes it with ``right``.

    It joins the tuples whose ``left_attr`` on the left equals ``right_attr`` on the right.
    """

    left: "PlanDesc"
    right: "PlanDesc"
    left_attr: str
    right_attr: str


# a plan described as data; every execution mode builds its own operators from it:
type PlanDesc = ScanDesc | FilterDesc | JoinDesc

# a result row: one value per column, in the order of the columns:
type Row = tuple[Any, ...]

# the tuples of each stored relation, by relation name; a tuple maps each column name to its value:
type Relations = dict[str, list[dict[str, Any]]]


def store_relations(relations: Relations, folder: str) -> None:
    """Store each relation as a pickled list of dicts, the format the scans read.

    :param relations: The tuples of each relation, by relation name.
    :param folder: The folder in which the relation ``name`` is stored as ``<name>.pkl``.
    """
    for name, tuples in relations.items():
        with open(os.path.join(folder, f"{name}.pkl"), "wb") as f:
            pickle.dump(tuples, f)


def build_operator(desc: PlanDesc, folder: str) -> Operator:
    """Build the operators described by ``desc``, without a sink at the root.

    :param desc: The plan to build.
    :param folder: The folder that holds the stored relations.
    :return: The root operator of the built plan.
    """
    match desc:
        case ScanDesc(relation, num_tuples):
            # a scan without a bound reads all tuples, which the operator expresses as infinity:
            bound: int | float = math.inf if num_tuples is None else num_tuples
            return Scan(os.path.join(folder, f"{relation}.pkl"), bound)
        case FilterDesc(child, attribute, op, constant):
            # the constant is written with repr, so a float keeps its point, e.g. 3.0:
            return Filter(
                build_operator(child, folder), f"{attribute} {op} {constant!r}"
            )
        case JoinDesc(left, right, left_attr, right_attr):
            return SHJ(
                build_operator(left, folder),
                build_operator(right, folder),
                left_attr,
                right_attr,
            )


def interpret(plan: Collect) -> list[Row]:
    """Run the already built plan ``plan`` with the interpreter, one tuple at a time.

    The same plan object can be run several times; every run starts with an empty result.

    :param plan: The plan to run, with a sink at its root.
    :return: The rows that the plan returns, in the order it returns them.
    """
    plan.interpret_open()
    plan.interpret_close()
    return plan.result


def run_interpreted(desc: PlanDesc, folder: str) -> list[Row]:
    """Build the plan ``desc`` and run it with the interpreter, one tuple at a time.

    :param desc: The plan to run.
    :param folder: The folder that holds the stored relations.
    :return: The rows that the plan returns, in the order it returns them.
    """
    return interpret(Collect(build_operator(desc, folder)))


def run_code(code: str) -> list[Row]:
    """Run the Python code that a plan with the sink ``Collect`` at its root was compiled into.

    :param code: The generated code; it binds ``result`` to the list of rows.
    :return: The rows that the code collects, in the order it collects them.
    """
    loc: dict[str, Any] = {"result": None}
    # the code comes from the operators of this repository, which compile plans the tests built themselves:
    exec(code, {}, loc)  # pylint: disable=exec-used
    return loc["result"]


def run_compiled(desc: PlanDesc, folder: str) -> list[Row]:
    """Build the plan ``desc``, compile it into Python code and run that code.

    :param desc: The plan to run.
    :param folder: The folder that holds the stored relations.
    :return: The rows that the plan returns, in the order it returns them.
    """
    return run_code(Collect(build_operator(desc, folder)).compile())


def contains_join(desc: PlanDesc) -> bool:
    """Tell whether the plan ``desc`` contains a join anywhere.

    :param desc: The plan to inspect.
    :return: ``True`` if ``desc`` or one of its inputs is a join.
    """
    match desc:
        case ScanDesc():
            return False
        case FilterDesc(child):
            return contains_join(child)
        case JoinDesc():
            return True


def build_vectorized(
    desc: PlanDesc, folder: str, batch_size: int
) -> VectorizedOperator:
    """Build the vectorized operators described by ``desc``, without a sink at the root.

    Vectorized joins do not exist yet (they follow with ``vectorized-join``), so ``desc`` must not contain a join.

    :param desc: The plan to build.
    :param folder: The folder that holds the stored relations.
    :param batch_size: The maximum number of rows per batch of every scan.
    :return: The root operator of the built plan.
    :raises NotImplementedError: If ``desc`` contains a join.
    """
    match desc:
        case ScanDesc(relation, num_tuples):
            # a scan without a bound reads all tuples, which the operator expresses as infinity:
            bound: int | float = math.inf if num_tuples is None else num_tuples
            return VectorizedScan(
                os.path.join(folder, f"{relation}.pkl"), bound, batch_size
            )
        case FilterDesc(child, attribute, op, constant):
            return VectorizedFilter(
                build_vectorized(child, folder, batch_size), attribute, op, constant
            )
        case JoinDesc():
            raise NotImplementedError("vectorized joins follow with vectorized-join")


def run_vectorized(desc: PlanDesc, folder: str, batch_size: int) -> list[Row]:
    """Build the plan ``desc`` with vectorized operators and run it, one batch of up to ``batch_size`` rows at a time.

    :param desc: The plan to run; it must not contain a join yet.
    :param folder: The folder that holds the stored relations.
    :param batch_size: The maximum number of rows per batch.
    :return: The rows that the plan returns, in the order it returns them.
    """
    plan: VectorizedCollect = VectorizedCollect(
        build_vectorized(desc, folder, batch_size)
    )
    plan.interpret_open()
    plan.interpret_close()
    return plan.result


def typed_rows(rows: list[Row]) -> list[tuple[tuple[str, Any], ...]]:
    """Pair every value of ``rows`` with the name of its type, so that a comparison also compares the types.

    ``1 == 1.0 == True`` holds in Python; ``("int", 1)``, ``("float", 1.0)`` and ``("bool", True)`` differ.

    :param rows: The rows to convert.
    :return: The rows, with every value replaced by the pair (type name, value).
    """
    return [tuple((type(value).__name__, value) for value in row) for row in rows]
