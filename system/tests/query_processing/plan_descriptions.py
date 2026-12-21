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
``test*.py``) nor pytest collects it. :func:`run_compiled_plan` also runs a built plan whose table scans read a store
compiled.
"""

import itertools
import math
import os
import pickle
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, cast

from system.interfaces.query_processing.operators import Operator
from system.interfaces.query_processing.readable_store import ReadableStore
from system.query_processing.expressions import Column, Eq, Gt, Gte, Lt, Lte, Ne
from system.query_processing.numpy_operators import NumpyFilter, NumpyScan, ToPython
from system.query_processing.operators import (
    SHJ,
    AntiJ,
    Collect,
    ExceptAll,
    Filter,
    FullOuterJ,
    GroupBy,
    IntersectAll,
    LeftOuterJ,
    Limit,
    Map,
    Project,
    Scan,
    SemiJ,
    Sort,
    TableScan,
    UnionAll,
)
from system.query_processing.vectorized_operators import (
    VectorizedCollect,
    VectorizedFilter,
    VectorizedOperator,
    VectorizedScan,
    VectorizedSHJ,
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
    """A filter over ``child`` that keeps the tuples for which ``attribute op constant`` holds, e.g. ``price < 3.5``."""

    child: "PlanDesc"
    attribute: str
    op: str
    constant: int | float | str


@dataclass(frozen=True)
class JoinDesc:
    """A simple hash join that builds its hash table from ``left`` and probes it with ``right``.

    It joins the tuples whose ``left_attr`` on the left equals ``right_attr`` on the right; each is one column name
    or a tuple of column names, a key of several columns.
    """

    left: "PlanDesc"
    right: "PlanDesc"
    left_attr: str | tuple[str, ...]
    right_attr: str | tuple[str, ...]


# the predicate class of each comparison operator of a FilterDesc:
COMPARISONS: dict[str, type[Eq | Ne | Lt | Lte | Gt | Gte]] = {
    "==": Eq,
    "!=": Ne,
    "<": Lt,
    "<=": Lte,
    ">": Gt,
    ">=": Gte,
}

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
            return Filter(
                build_operator(child, folder),
                COMPARISONS[op](Column(attribute), constant),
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


class _RowCollector(Collect):
    """A sink that collects each tuple as the dict it is pushed as, column names included, not only its values."""

    def interpret_next(self, tup):
        """See :meth:`Collect.interpret_next`.

        Appends a copy of the whole tuple, a dict from column name to value.
        """
        self.result.append(dict(tup))


def _store_scan_rows(
    scan: TableScan, store: ReadableStore, TA_id: int, file: str
) -> None:
    """Read the rows a table scan pushes and store them as a pickled list of dicts, the format :class:`Scan` reads.

    :param scan: The table scan; its table and its relation name are used, its own store and transaction are not.
    :param store: The store holding the table.
    :param TA_id: The id of the open transaction that the rows are read in.
    :param file: The file to write.
    """
    # a new scan of the same table, so the rows are keyed exactly as the table scan keys them:
    collector: _RowCollector = _RowCollector(
        TableScan(store, scan.namespace, scan.table, TA_id, relation=scan.relation)
    )
    collector.interpret_open()
    collector.interpret_close()
    rows: list[dict[str, Any]] = collector.result
    with open(file, "wb") as f:
        pickle.dump(rows, f)


_COMPILABLE: tuple[type[Operator], ...] = (
    TableScan,
    Scan,
    Filter,
    Project,
    Map,
    Sort,
    Limit,
    GroupBy,
    SHJ,
    LeftOuterJ,
    FullOuterJ,
    SemiJ,
    AntiJ,
    UnionAll,
    ExceptAll,
    IntersectAll,
)
"""The operators that :func:`_rebuild` copies, by their exact class."""


def _refuse_uncompilable(operator: Operator) -> None:
    """Refuse a plan that holds an operator :func:`_rebuild` cannot copy, before any table is scanned.

    The operators are checked from the root down, so of two such operators the outer one is named.

    :param operator: The root of the plan to check, below the sink.
    :raises TypeError: For any operator not in :data:`_COMPILABLE`, e.g. a sink inside the plan or a subclass of an
        operator.
    """
    # the exact class is checked, so a subclass, which may behave differently, is refused as unknown:
    if type(operator) not in _COMPILABLE:
        raise TypeError(
            f"run_compiled_plan does not know the operator {type(operator).__name__}"
        )
    for child in operator.children or []:
        _refuse_uncompilable(child)


def _rebuild(
    operator: Operator,
    store: ReadableStore,
    TA_id: int,
    folder: str,
    numbers: Iterator[int],
) -> Operator:
    """Build a copy of a plan without its sink in which every table scan is a :class:`Scan` over a pickle of its rows.

    Every other operator is built anew with the parameters of the old one over the copies of its children, so the
    old plan is not changed: the constructor of an operator sets the parent of its children. A hash join keeps the
    slot of its Bloom filter, as a filter of the copy keeps its predicate, which checks that slot.

    :param operator: The root of the plan to copy, below the sink.
    :param store: The store holding the tables of the table scans.
    :param TA_id: The id of the open transaction that the rows are read in.
    :param folder: The folder for the pickles, one file ``scan_<number>.pkl`` per table scan.
    :param numbers: The numbers of the files, one taken per table scan.
    :return: The root of the copy.
    """
    # the copies of the children, built first, as the constructor of the new operator takes them:
    children: list[Operator] = [
        _rebuild(child, store, TA_id, folder, numbers)
        for child in operator.children or []
    ]
    if type(operator) is TableScan:  # pylint: disable=unidiomatic-typecheck
        file: str = os.path.join(folder, f"scan_{next(numbers)}.pkl")
        _store_scan_rows(operator, store, TA_id, file)
        return Scan(file)
    if type(operator) is Scan:  # pylint: disable=unidiomatic-typecheck
        return Scan(operator.file, operator.num_tuples)
    if type(operator) is Filter:  # pylint: disable=unidiomatic-typecheck
        return Filter(children[0], operator.predicate)
    if type(operator) is Project:  # pylint: disable=unidiomatic-typecheck
        return Project(children[0], list(operator.attributes))
    if type(operator) is Map:  # pylint: disable=unidiomatic-typecheck
        return Map(children[0], operator.computations)
    if type(operator) is Sort:  # pylint: disable=unidiomatic-typecheck
        return Sort(children[0], list(operator.keys))
    if type(operator) is Limit:  # pylint: disable=unidiomatic-typecheck
        return Limit(children[0], operator.count)
    if type(operator) is GroupBy:  # pylint: disable=unidiomatic-typecheck
        return GroupBy(
            children[0], list(operator.group_attributes), list(operator.aggregates)
        )
    if type(operator) is SHJ:  # pylint: disable=unidiomatic-typecheck
        # the same slot of the Bloom filter, which the filters of the copy still check:
        return SHJ(
            children[0],
            children[1],
            operator.left_attrs,
            operator.right_attrs,
            operator.join_filter,
        )
    if type(operator) is LeftOuterJ:  # pylint: disable=unidiomatic-typecheck
        return LeftOuterJ(
            children[0],
            children[1],
            operator.left_attrs,
            operator.right_attrs,
            operator.right_attributes,
        )
    if type(operator) is FullOuterJ:  # pylint: disable=unidiomatic-typecheck
        return FullOuterJ(
            children[0],
            children[1],
            operator.left_attrs,
            operator.right_attrs,
            operator.left_attributes,
            operator.right_attributes,
        )
    if type(operator) is SemiJ:  # pylint: disable=unidiomatic-typecheck
        return SemiJ(
            children[0],
            children[1],
            operator.left_attrs,
            operator.right_attrs,
            operator.residual,
        )
    if type(operator) is UnionAll:  # pylint: disable=unidiomatic-typecheck
        return UnionAll(children[0], children[1])
    if type(operator) in (ExceptAll, IntersectAll):
        counting: type[ExceptAll] | type[IntersectAll] = type(
            cast(ExceptAll | IntersectAll, operator)
        )
        return counting(
            children[0],
            children[1],
            list(cast(ExceptAll | IntersectAll, operator).attributes),
        )
    if type(operator) is AntiJ:  # pylint: disable=unidiomatic-typecheck
        return AntiJ(
            children[0],
            children[1],
            operator.left_attrs,
            operator.right_attrs,
            operator.residual,
        )
    raise AssertionError("_refuse_uncompilable refuses every other operator")


def run_compiled_plan(
    plan: Collect, store: ReadableStore, TA_id: int, folder: str
) -> list[Row]:
    """Run a plan with table scans compiled: each :class:`TableScan` reads a pickle of its rows instead of the store.

    A :class:`TableScan` does not compile, as the generated code has no handle to the store. This helper reads the
    rows of every table scan in the open transaction, keyed as the scan keys them (with ``relation``, by qualified
    names such as ``n.n_name``), stores them in ``folder`` and builds a new plan in which a :class:`Scan` over that
    file takes the place of the table scan. Then it compiles the new plan and runs the code. The given plan is not
    changed, so it can still be interpreted.

    :param plan: The plan to run, with a :class:`Collect` at its root; below it, it may hold :class:`TableScan`,
        :class:`Scan`, :class:`Filter`, :class:`Project`, :class:`Map`, :class:`Sort`, :class:`Limit`,
        :class:`GroupBy`, :class:`SHJ`, :class:`SemiJ`, :class:`AntiJ`, :class:`LeftOuterJ` and
        :class:`FullOuterJ`.
    :param store: The store holding the tables of the table scans.
    :param TA_id: The id of the open transaction that the rows are read in.
    :param folder: An existing folder for the pickles of the rows, e.g. a temporary directory.
    :return: The rows that the compiled plan returns, in the order it returns them.
    :raises TypeError: If the root is no :class:`Collect`, or the plan holds an operator not listed above.
    """
    if type(plan) is not Collect:  # pylint: disable=unidiomatic-typecheck
        raise TypeError(
            f"run_compiled_plan needs a plan with a Collect at its root, not {type(plan).__name__}"
        )
    # the whole plan is checked first, so a plan that cannot run compiled leaves no pickle in the folder:
    _refuse_uncompilable(plan.children[0])
    copy: Collect = Collect(
        _rebuild(plan.children[0], store, TA_id, folder, itertools.count(1))
    )
    return run_code(copy.compile())


def run_compiled(desc: PlanDesc, folder: str) -> list[Row]:
    """Build the plan ``desc``, compile it into Python code and run that code.

    :param desc: The plan to run.
    :param folder: The folder that holds the stored relations.
    :return: The rows that the plan returns, in the order it returns them.
    """
    return run_code(Collect(build_operator(desc, folder)).compile())


def build_vectorized(
    desc: PlanDesc, folder: str, batch_size: int
) -> VectorizedOperator:
    """Build the vectorized operators described by ``desc``, without a sink at the root.

    :param desc: The plan to build.
    :param folder: The folder that holds the stored relations.
    :param batch_size: The maximum number of rows per batch of every scan and every join.
    :return: The root operator of the built plan.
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
        case JoinDesc(left, right, left_attr, right_attr):
            return VectorizedSHJ(
                build_vectorized(left, folder, batch_size),
                build_vectorized(right, folder, batch_size),
                left_attr,
                right_attr,
                batch_size,
            )


def run_vectorized(desc: PlanDesc, folder: str, batch_size: int) -> list[Row]:
    """Build the plan ``desc`` with vectorized operators and run it, one batch of up to ``batch_size`` rows at a time.

    :param desc: The plan to run.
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


def is_local(desc: PlanDesc) -> bool:
    """Return whether ``desc`` reads one relation only: a scan, or filters over a scan.

    :param desc: The plan to check.
    :return: ``True`` for a scan and for a filter over a plan that reads one relation only.
    """
    match desc:
        case ScanDesc():
            return True
        case FilterDesc(child):
            return is_local(child)
        case JoinDesc():
            return False


def build_numpy_local(
    desc: ScanDesc | FilterDesc, folder: str, batch_size: int
) -> VectorizedOperator:
    """Build the numpy operators of a plan that reads one relation only; they push numpy batches.

    :param desc: The plan to build; :func:`is_local` holds for it.
    :param folder: The folder that holds the stored relations.
    :param batch_size: The maximum number of rows per batch of the scan.
    :return: The root operator of the built plan.
    """
    match desc:
        case ScanDesc(relation, num_tuples):
            # a scan without a bound reads all tuples, which the operator expresses as infinity:
            bound: int | float = math.inf if num_tuples is None else num_tuples
            return NumpyScan(os.path.join(folder, f"{relation}.pkl"), bound, batch_size)
        case FilterDesc(child, attribute, op, constant):
            # the child of a local filter is local, too, so a scan or a filter:
            assert isinstance(child, (ScanDesc, FilterDesc))
            return NumpyFilter(
                build_numpy_local(child, folder, batch_size), attribute, op, constant
            )


def build_numpy(desc: PlanDesc, folder: str, batch_size: int) -> VectorizedOperator:
    """Build the plan ``desc`` with numpy for each relation and the pure-Python vectorized operators above.

    Every part that reads one relation only runs in numpy and gets a :class:`ToPython` on top; the joins, and the
    filters above a join, are those of the pure-Python vectorized mode.

    :param desc: The plan to build.
    :param folder: The folder that holds the stored relations.
    :param batch_size: The maximum number of rows per batch of every scan and every join.
    :return: The root operator of the built plan; it pushes Python batches.
    """
    if is_local(desc):
        assert isinstance(desc, (ScanDesc, FilterDesc))
        return ToPython(build_numpy_local(desc, folder, batch_size))
    match desc:
        case FilterDesc(child, attribute, op, constant):
            return VectorizedFilter(
                build_numpy(child, folder, batch_size), attribute, op, constant
            )
        case JoinDesc(left, right, left_attr, right_attr):
            return VectorizedSHJ(
                build_numpy(left, folder, batch_size),
                build_numpy(right, folder, batch_size),
                left_attr,
                right_attr,
                batch_size,
            )
        case ScanDesc():
            raise AssertionError("a scan is local, so it is built above")


def run_numpy(desc: PlanDesc, folder: str, batch_size: int) -> list[Row]:
    """Build the plan ``desc`` with :func:`build_numpy` and run it, one batch of up to ``batch_size`` rows at a time.

    :param desc: The plan to run.
    :param folder: The folder that holds the stored relations.
    :param batch_size: The maximum number of rows per batch.
    :return: The rows that the plan returns, in the order it returns them.
    """
    plan: VectorizedCollect = VectorizedCollect(build_numpy(desc, folder, batch_size))
    plan.interpret_open()
    plan.interpret_close()
    return plan.result


def typed_rows(rows: list[Row]) -> list[tuple[tuple[str, Any], ...]]:
    """Pair every value of ``rows`` with the name of its type, so that a comparison also compares the types.

    ``1 == 1.0 == True`` holds in Python; ``("int", 1)``, ``("float", 1.0)`` and ``("bool", True)`` differ. A
    ``Decimal`` is paired as its text, which shows its scale: ``Decimal("1.5") == Decimal("1.50")`` holds, but
    ``("Decimal", "1.5")`` and ``("Decimal", "1.50")`` differ, as DuckDB's DECIMAL(2,1) and DECIMAL(3,2) do.

    :param rows: The rows to convert.
    :return: The rows, with every value replaced by the pair (type name, value), a ``Decimal`` by
        (``"Decimal"``, its text).
    """
    return [tuple(_typed(value) for value in row) for row in rows]


def _typed(value: Any) -> tuple[str, Any]:
    """Pair a value with the name of its type, a ``Decimal`` with its text, see :func:`typed_rows`.

    :param value: The value.
    :return: The pair.
    """
    if type(value) is Decimal:  # pylint: disable=unidiomatic-typecheck
        return ("Decimal", str(value))
    return (type(value).__name__, value)
