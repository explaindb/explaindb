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

# Test modules use self-documenting method/class names, so pylint's naming and
# docstring checks are relaxed here.
# pylint: disable=invalid-name,missing-class-docstring,missing-function-docstring
"""Tests for the semi-join reduction of simple plans by Bloom filters of their hash joins."""

import contextlib
import unittest
from collections import Counter
from collections.abc import Callable, Collection, Iterator
from dataclasses import dataclass, field
from typing import Any, cast
from unittest import mock

import duckdb

from system.catalog.schema_checking_store import SchemaCheckingStore
from system.datasets.tpch import load_tpch
from system.interfaces.query_processing.operators import Operator
from system.query_optimization.query_graph import QueryGraph
from system.query_optimization.simple_plan import (
    query_to_json,
    run_simple_plan,
    simple_plan,
    with_subquery_values,
)
from system.query_optimization.sql_to_query_graph import sql_to_query_graph
from system.query_processing.join_filters import BloomJoinFilter, InJoinFilter
from system.query_processing.plan_json import plan_to_json
from system.query_processing.operators import (
    SHJ,
    Collect,
    Filter,
    Project,
    TableScan,
    join_key,
)
from system.stores.IndexedMVCC import IndexedTransactionalKeyValueStore
from system.tests.datasets.test_tpch import generate_tpch_or_skip
from system.tests.query_optimization.test_simple_plan import (
    ShopDuckDBTestCase,
    query_rows_compiled,
)

# the test classes of these modules are used through the modules, so that unittest does not run them here, too:
from system.tests.query_optimization import test_simple_plan, test_sql_to_query_graph
from system.tests.query_optimization.test_sql_to_query_graph import tpch_texts
from system.tests.query_optimization.tpch_variants import parameter_variant
from system.tests.query_processing.plan_descriptions import typed_rows
from system.tests.query_processing.test_run_compiled_plan import dump_of


def operators_of(operator: Operator) -> Iterator[tuple[Operator, tuple[Operator, ...]]]:
    """Every operator of a plan, from the root down, with its ancestors, the root first.

    :param operator: The root of the plan.
    :return: Pairs of an operator and the operators above it.
    """
    stack: list[tuple[Operator, tuple[Operator, ...]]] = [(operator, ())]
    while stack:
        current, ancestors = stack.pop()
        yield current, ancestors
        for child in reversed(current.children or []):
            stack.append((child, (*ancestors, current)))


def checks_of(root: Operator) -> list[Filter]:
    """The filters of a plan that check a Bloom filter of a hash join, from the root down.

    :param root: The root of the plan.
    :return: The filters whose predicate is an :class:`InJoinFilter`.
    """
    return [
        operator
        for operator, _ in operators_of(root)
        if isinstance(operator, Filter) and isinstance(operator.predicate, InJoinFilter)
    ]


def check_of(operator: Filter) -> InJoinFilter:
    """The predicate of a filter that checks a Bloom filter.

    :param operator: A filter of :func:`checks_of`.
    :return: Its predicate.
    """
    assert isinstance(operator.predicate, InJoinFilter)
    return operator.predicate


def placement_of(root: Operator) -> Counter[tuple[str, str]]:
    """Where the semi-join reduction placed its Bloom filters in a plan.

    :param root: The root of the plan.
    :return: One pair per check: the label of its slot, the relation whose hash join fills it, and the relation whose
        rows it checks, the qualifier of its key columns, e.g. ``("lineitem", "orders")``.
    """
    return Counter(
        (
            check_of(operator).join_filter.label,
            check_of(operator).key_columns[0].split(".")[0],
        )
        for operator in checks_of(root)
    )


def slots_of(root: Operator) -> list[BloomJoinFilter]:
    """The slots that the hash joins of a plan fill.

    :param root: The root of the plan.
    :return: The slot of every :class:`SHJ` that has one, from the root down.
    """
    return [
        operator.join_filter
        for operator, _ in operators_of(root)
        if isinstance(operator, SHJ) and operator.join_filter is not None
    ]


def reduced_plans(
    graph: QueryGraph, store: SchemaCheckingStore, TA_id: int
) -> list[Collect]:
    """The plans of a query with the semi-join reduction, run interpreted: those of its scalar subqueries, then its own.

    :param graph: The query graph.
    :param store: The store holding its tables.
    :param TA_id: The id of the open transaction that the plans read in.
    :return: Each plan after its run, so that its slots hold their counters.
    """
    plans: list[Collect] = []

    def run(query: QueryGraph) -> list[tuple[Any, ...]]:
        """Runs the plan of a query, after those of its subqueries, and keeps it.

        :param query: The graph of the query or of a subquery.
        :return: Its collected rows; a subquery has one output, so they are its values.
        """
        query = with_subquery_values(query, run)
        root: Collect = simple_plan(query, store, TA_id, semi_join_reduction=True)
        root.interpret_open()
        root.interpret_close()
        plans.append(root)
        return root.result

    run(graph)
    return plans


@dataclass
class PartnerCounts:
    """What :func:`counting_partners` records for the checks of the plans run inside it."""

    #: the keys of the hash table of each slot, by the id of the slot, from its last fill:
    keys: dict[int, frozenset[Any]] = field(default_factory=dict)
    #: the rows that each check saw whose key is in the hash table, by the id of the check:
    partners: Counter[int] = field(default_factory=Counter)
    #: the rows with a key in the hash table that a check dropped, which must never happen:
    lost: int = 0


@contextlib.contextmanager
def counting_partners() -> Iterator[PartnerCounts]:
    """Records, while interpreted plans run inside it, the keys of every hash table that fills a Bloom filter and, for
    every check, the rows whose key is in that hash table: the rows that the exact semi-join keeps.

    :return: The counts, filled while the plans run.
    """
    counts: PartnerCounts = PartnerCounts()
    fill: Callable[[BloomJoinFilter, Collection[Any]], None] = BloomJoinFilter.fill
    evaluate: Callable[[InJoinFilter, Any], bool] = InJoinFilter.evaluate

    def recording_fill(slot: BloomJoinFilter, keys: Collection[Any]) -> None:
        """Keeps the keys of the hash table, then fills the slot as usual.

        :param slot: The slot that the hash join fills.
        :param keys: The keys of its hash table.
        """
        kept: list[Any] = list(keys)
        counts.keys[id(slot)] = frozenset(kept)
        fill(slot, kept)

    def recording_evaluate(check: InJoinFilter, row: dict[str, Any]) -> bool:
        """Checks the row as usual and counts it if its key is in the hash table, and if it is dropped all the same.

        :param check: The check of the Bloom filter.
        :param row: The row it checks.
        :return: Whether the row passes.
        """
        passes: bool = evaluate(check, row)
        if join_key(row, check.key_columns) in counts.keys[id(check.join_filter)]:
            counts.partners[id(check)] += 1
            counts.lost += not passes
        return passes

    with (
        mock.patch.object(BloomJoinFilter, "fill", recording_fill),
        mock.patch.object(InJoinFilter, "evaluate", recording_evaluate),
    ):
        yield counts


@dataclass(frozen=True)
class ReductionCase:
    """A query over the shop tables and the Bloom filters that its reduced plan places, with DuckDB's counts."""

    #: the query over nation n, customer c and orders o:
    sql: str
    #: for each check, as (label of the slot, relation checked), DuckDB's count of the rows the check sees and of
    #: those with a partner in the reduced build side, the exact semi-join:
    checks: dict[tuple[str, str], tuple[str, str]]


class ShopSemiJoinReductionTest(ShopDuckDBTestCase):
    """The semi-join reduction over the sample rows of the shop tables: where it places filters, and that the rows stay
    those of DuckDB."""

    #: the queries, each with its checks:
    CASES: list[ReductionCase] = [
        # a chain n - c - o with a filter on the leaf o: o's hash join fills a filter that c checks; c is the first
        # join, so the root n gets none:
        ReductionCase(
            "SELECT n.name AS n_name, c.name AS c_name, o.id AS o_id FROM nation n, customer c, orders o "
            "WHERE n.id = c.nation_id AND c.id = o.customer_id AND o.total > 1",
            {
                ("o", "c"): (
                    "SELECT count(*) FROM customer c",
                    "SELECT count(*) FROM customer c "
                    "WHERE c.id IN (SELECT o.customer_id FROM orders o WHERE o.total > 1)",
                )
            },
        ),
        # the same chain with a join predicate between c and o, which changes nothing:
        ReductionCase(
            "SELECT n.name AS n_name, c.name AS c_name, o.id AS o_id FROM nation n, customer c, orders o "
            "WHERE n.id = c.nation_id AND c.id = o.customer_id AND o.total > 1 AND o.id > c.id",
            {
                ("o", "c"): (
                    "SELECT count(*) FROM customer c",
                    "SELECT count(*) FROM customer c "
                    "WHERE c.id IN (SELECT o.customer_id FROM orders o WHERE o.total > 1)",
                )
            },
        ),
        # a star around the root c: n is the first join and gets no filter, o the second, which the root checks:
        ReductionCase(
            "SELECT c.name AS c_name, n.name AS n_name, o.total FROM customer c, nation n, orders o "
            "WHERE c.nation_id = n.id AND o.customer_id = c.id AND n.name <> 'ITALY' AND o.total < 6",
            {
                ("o", "c"): (
                    "SELECT count(*) FROM customer c",
                    "SELECT count(*) FROM customer c "
                    "WHERE c.id IN (SELECT o.customer_id FROM orders o WHERE o.total < 6)",
                )
            },
        ),
        # a key of two columns:
        ReductionCase(
            "SELECT c.id AS c_id, o.id AS o_id FROM nation n, customer c, orders o "
            "WHERE n.id = c.nation_id AND c.id = o.customer_id AND c.nation_id = o.customer_id AND o.total > 1",
            {
                ("o", "c"): (
                    "SELECT count(*) FROM customer c",
                    "SELECT count(*) FROM customer c WHERE EXISTS (SELECT * FROM orders o WHERE o.total > 1 "
                    "AND o.customer_id = c.id AND o.customer_id = c.nation_id)",
                )
            },
        ),
        # the root has a semi join, so the first join fills a filter, too, which the root checks below its SemiJ:
        ReductionCase(
            "SELECT c.name AS c_name FROM customer c, nation n "
            "WHERE c.nation_id = n.id AND n.name = 'SPAIN' AND EXISTS (SELECT * FROM orders o "
            "WHERE o.customer_id = c.id)",
            {
                ("n", "c"): (
                    "SELECT count(*) FROM customer c",
                    "SELECT count(*) FROM customer c "
                    "WHERE c.nation_id IN (SELECT n.id FROM nation n WHERE n.name = 'SPAIN')",
                )
            },
        ),
        # a chain a - n - c - o: o's filter reduces c, and c, which is not the first join, then fills a filter that
        # n checks:
        ReductionCase(
            "SELECT a.name AS a_name, c.name AS c_name, o.id AS o_id FROM customer a, nation n, customer c, orders o "
            "WHERE a.nation_id = n.id AND n.id = c.nation_id AND c.id = o.customer_id AND o.total > 5",
            {
                ("o", "c"): (
                    "SELECT count(*) FROM customer c",
                    "SELECT count(*) FROM customer c "
                    "WHERE c.id IN (SELECT o.customer_id FROM orders o WHERE o.total > 5)",
                ),
                ("c", "n"): (
                    "SELECT count(*) FROM nation n",
                    "SELECT count(*) FROM nation n WHERE n.id IN (SELECT c.nation_id FROM customer c "
                    "WHERE c.id IN (SELECT o.customer_id FROM orders o WHERE o.total > 5))",
                ),
            },
        ),
        # two checks on the root, which has a semi join, in the order of their joins; the second check sees the rows
        # the first passes, which are exactly those with a partner here, as the first passes no false positive:
        ReductionCase(
            "SELECT c.name AS c_name, o.id AS o_id FROM customer c, orders o, nation n "
            "WHERE c.id = o.customer_id AND c.nation_id = n.id AND o.total < 6 AND n.name <> 'ITALY' "
            "AND EXISTS (SELECT * FROM orders o2 WHERE o2.customer_id = c.id AND o2.total > 1)",
            {
                ("o", "c"): (
                    "SELECT count(*) FROM customer c",
                    "SELECT count(*) FROM customer c "
                    "WHERE c.id IN (SELECT o.customer_id FROM orders o WHERE o.total < 6)",
                ),
                ("n", "c"): (
                    "SELECT count(*) FROM customer c "
                    "WHERE c.id IN (SELECT o.customer_id FROM orders o WHERE o.total < 6)",
                    "SELECT count(*) FROM customer c "
                    "WHERE c.id IN (SELECT o.customer_id FROM orders o WHERE o.total < 6) "
                    "AND c.nation_id IN (SELECT n.id FROM nation n WHERE n.name <> 'ITALY')",
                ),
            },
        ),
        # an anti join on the root: a filter below it, none from its joined relation:
        ReductionCase(
            "SELECT c.name AS c_name, n.name AS n_name FROM customer c, nation n "
            "WHERE c.nation_id = n.id AND n.name <> 'SPAIN' "
            "AND NOT EXISTS (SELECT * FROM orders o WHERE o.customer_id = c.id AND o.total > 5)",
            {
                ("n", "c"): (
                    "SELECT count(*) FROM customer c",
                    "SELECT count(*) FROM customer c "
                    "WHERE c.nation_id IN (SELECT n.id FROM nation n WHERE n.name <> 'SPAIN')",
                )
            },
        ),
        # NOT IN is an anti join, too:
        ReductionCase(
            "SELECT c.id AS c_id, n.name AS n_name FROM customer c, nation n "
            "WHERE c.nation_id = n.id AND n.name <> 'ITALY' "
            "AND c.id NOT IN (SELECT o.customer_id FROM orders o WHERE o.total > 5)",
            {
                ("n", "c"): (
                    "SELECT count(*) FROM customer c",
                    "SELECT count(*) FROM customer c "
                    "WHERE c.nation_id IN (SELECT n.id FROM nation n WHERE n.name <> 'ITALY')",
                )
            },
        ),
        # the preserved side of a LEFT JOIN is checked below the LeftOuterJ; customers 5 and 6 keep no order:
        ReductionCase(
            "SELECT c.id AS c_id, o.id AS o_id, n.name AS n_name FROM customer c "
            "LEFT JOIN orders o ON c.id = o.customer_id, nation n WHERE n.id = c.nation_id AND n.name <> 'SPAIN'",
            {
                ("n", "c"): (
                    "SELECT count(*) FROM customer c",
                    "SELECT count(*) FROM customer c "
                    "WHERE c.nation_id IN (SELECT n.id FROM nation n WHERE n.name <> 'SPAIN')",
                )
            },
        ),
        # so is the preserved side of a RIGHT JOIN, which comes first:
        ReductionCase(
            "SELECT c.id AS c_id, o.id AS o_id, n.name AS n_name FROM orders o "
            "RIGHT JOIN customer c ON c.id = o.customer_id AND o.total > 1, nation n "
            "WHERE n.id = c.nation_id AND n.name <> 'SPAIN'",
            {
                ("n", "c"): (
                    "SELECT count(*) FROM customer c",
                    "SELECT count(*) FROM customer c "
                    "WHERE c.nation_id IN (SELECT n.id FROM nation n WHERE n.name <> 'SPAIN')",
                )
            },
        ),
        # no filter from or to the nullable relation of a LEFT or a FULL JOIN, also where o is filtered and not the
        # first join; a filter on c would drop the customers without an order:
        ReductionCase(
            "SELECT n.name AS n_name, c.id AS c_id, o.id AS o_id FROM nation n, customer c "
            "LEFT JOIN orders o ON c.id = o.customer_id AND o.total > 1 WHERE n.id = c.nation_id",
            {},
        ),
        ReductionCase(
            "SELECT c.id AS c_id, o.id AS o_id FROM customer c LEFT JOIN orders o ON c.id = o.customer_id AND "
            "o.total > 1",
            {},
        ),
        ReductionCase(
            "SELECT c.id AS c_id, o.id AS o_id FROM customer c FULL JOIN orders o ON c.id = o.customer_id",
            {},
        ),
        # a cycle n - c - o - n keeps its plan:
        ReductionCase(
            "SELECT n.id AS n_id, c.id AS c_id, o.id AS o_id FROM nation n, customer c, orders o "
            "WHERE n.id = c.nation_id AND c.id = o.customer_id AND o.id = n.id AND o.total > 1",
            {},
        ),
        # a derived table as a child is reduced, and so is the plan of its query, on its own:
        ReductionCase(
            "SELECT c.name AS c_name, per.orders_count FROM customer c, nation n, "
            "(SELECT c2.id AS customer_id, count(*) AS orders_count FROM nation n2, customer c2, orders o "
            "WHERE n2.id = c2.nation_id AND c2.id = o.customer_id AND o.total > 1 GROUP BY c2.id) AS per "
            "WHERE c.nation_id = n.id AND per.customer_id = c.id",
            {
                ("per", "c"): (
                    "SELECT count(*) FROM customer c",
                    "SELECT count(*) FROM customer c "
                    "WHERE c.id IN (SELECT o.customer_id FROM orders o WHERE o.total > 1)",
                ),
                ("o", "c2"): (
                    "SELECT count(*) FROM customer c",
                    "SELECT count(*) FROM customer c "
                    "WHERE c.id IN (SELECT o.customer_id FROM orders o WHERE o.total > 1)",
                ),
            },
        ),
        # a grouped derived table as the root is checked above its plan, by its second join:
        ReductionCase(
            "SELECT t.cid, t.s, c.name AS c_name, o2.id AS o2_id FROM "
            "(SELECT o.customer_id AS cid, sum(o.total) AS s FROM orders o GROUP BY o.customer_id) t, "
            "customer c, orders o2 WHERE t.cid = c.id AND t.cid = o2.customer_id AND o2.total > 5",
            {
                ("o2", "t"): (
                    "SELECT count(DISTINCT o.customer_id) FROM orders o",
                    "SELECT count(DISTINCT o.customer_id) FROM orders o "
                    "WHERE o.customer_id IN (SELECT o2.customer_id FROM orders o2 WHERE o2.total > 5)",
                )
            },
        ),
        # a derived table joined by a semi join is reduced on its own:
        ReductionCase(
            "SELECT c.name AS c_name FROM customer c SEMI JOIN "
            "(SELECT c2.id AS cid FROM nation n2, customer c2, orders o "
            "WHERE n2.id = c2.nation_id AND c2.id = o.customer_id AND o.total > 5) t ON c.id = t.cid",
            {
                ("o", "c2"): (
                    "SELECT count(*) FROM customer c",
                    "SELECT count(*) FROM customer c "
                    "WHERE c.id IN (SELECT o.customer_id FROM orders o WHERE o.total > 5)",
                )
            },
        ),
        # a scalar subquery is reduced on its own, and its value filters o, which the root then checks:
        ReductionCase(
            "SELECT c.name AS c_name, o.id AS o_id FROM customer c, nation n, orders o "
            "WHERE c.nation_id = n.id AND o.customer_id = c.id AND o.total > (SELECT min(o2.total) "
            "FROM nation n2, customer c2, orders o2 WHERE n2.id = c2.nation_id AND c2.id = o2.customer_id "
            "AND o2.total > 1)",
            {
                ("o", "c"): (
                    "SELECT count(*) FROM customer c",
                    "SELECT count(*) FROM customer c WHERE c.id IN (SELECT o.customer_id FROM orders o "
                    "WHERE o.total > (SELECT min(o2.total) FROM orders o2 WHERE o2.total > 1))",
                ),
                ("o2", "c2"): (
                    "SELECT count(*) FROM customer c",
                    "SELECT count(*) FROM customer c "
                    "WHERE c.id IN (SELECT o.customer_id FROM orders o WHERE o.total > 1)",
                ),
            },
        ),
    ]

    def case_of(self, start: str) -> str:
        """The query of the first case that starts with the given text.

        :param start: The start of the query.
        :return: The query.
        """
        return next(case.sql for case in self.CASES if case.sql.startswith(start))

    def rows_of(self, sql: str, reduction: bool) -> dict[str, list[tuple[Any, ...]]]:
        """The rows of a query's simple plan, interpreted and compiled.

        :param sql: The query.
        :param reduction: Whether the plan reduces its relations.
        :return: The rows of each mode, in the order of the plan.
        """
        graph: QueryGraph = self.graph_of(sql)
        return {
            "interpreted": run_simple_plan(
                graph, self.store, self.TA_id, semi_join_reduction=reduction
            ),
            "compiled": query_rows_compiled(
                graph, self.store, self.TA_id, semi_join_reduction=reduction
            ),
        }

    def test_reduced_plans_return_the_rows_of_duckdb_in_both_modes(self) -> None:
        """Every query returns DuckDB's rows with the reduction, interpreted and compiled, in the order of the plan
        without the reduction."""
        for case in self.CASES:
            with self.subTest(sql=case.sql):
                # DuckDB's rows, which every query has:
                expected: Counter[Any] = Counter(
                    typed_rows(self.connection.execute(case.sql).fetchall())
                )
                self.assertGreater(len(expected), 0)

                # the rows of both modes with the reduction are DuckDB's, in the order without it:
                reduced: dict[str, list[tuple[Any, ...]]] = self.rows_of(case.sql, True)
                plain: dict[str, list[tuple[Any, ...]]] = self.rows_of(case.sql, False)
                for mode, rows in reduced.items():
                    with self.subTest(mode=mode):
                        self.assertEqual(Counter(typed_rows(rows)), expected)
                        self.assertEqual(typed_rows(rows), typed_rows(plain[mode]))

    def test_filters_are_placed_and_pass_at_least_the_exact_semi_join(self) -> None:
        """Each query gets exactly its checks; each check sees DuckDB's count of rows and passes at least those with a
        partner in the reduced build side (DuckDB's IN), and at most those it sees."""
        for case in self.CASES:
            with self.subTest(sql=case.sql):
                plans: list[Collect] = reduced_plans(
                    self.graph_of(case.sql), self.store, self.TA_id
                )

                # the checks of all plans, the subqueries' included, are those of the case:
                placed: Counter[tuple[str, str]] = sum(
                    (placement_of(plan) for plan in plans), Counter()
                )
                self.assertEqual(placed, Counter(case.checks.keys()))

                # every check sees DuckDB's rows and passes at least the exact semi-join:
                for plan in plans:
                    for operator in checks_of(plan):
                        check: InJoinFilter = check_of(operator)
                        seen_sql, partners_sql = case.checks[
                            (
                                check.join_filter.label,
                                check.key_columns[0].split(".")[0],
                            )
                        ]
                        seen: int = self.connection.execute(seen_sql).fetchall()[0][0]
                        partners: int = self.connection.execute(
                            partners_sql
                        ).fetchall()[0][0]
                        self.assertEqual(check.join_filter.checked, seen)
                        self.assertGreaterEqual(check.join_filter.passed, partners)
                        self.assertLessEqual(check.join_filter.passed, seen)

    def test_reduction_is_off_by_default(self) -> None:
        """Without the switch, no plan of a case has a slot or a check (the plan dumps of test_simple_plan are those of
        the plans without the reduction)."""
        for case in self.CASES:
            with self.subTest(sql=case.sql):
                graph: QueryGraph = self.graph_of(case.sql)
                if graph.subqueries:
                    graph = with_subquery_values(
                        graph,
                        lambda query: run_simple_plan(query, self.store, self.TA_id),
                    )
                plan: Collect = simple_plan(graph, self.store, self.TA_id)
                self.assertEqual(slots_of(plan), [])
                self.assertEqual(checks_of(plan), [])

    def test_the_other_shop_queries_return_the_same_rows_with_the_reduction(
        self,
    ) -> None:
        """Every query of the other shop tests returns the same rows in the same order with the reduction as without,
        interpreted and compiled."""
        # the queries of every shop test class of test_simple_plan, some with the tolerance of their floats:
        queries: list[str] = [
            query if isinstance(query, str) else query[0]
            for test_class in vars(test_simple_plan).values()
            if isinstance(test_class, type)
            and issubclass(test_class, ShopDuckDBTestCase)
            for query in getattr(test_class, "QUERIES", [])
        ]
        reduced_queries: int = 0
        for sql in queries:
            with self.subTest(sql=sql):
                # the same rows, in the same order, in both modes:
                reduced: dict[str, list[tuple[Any, ...]]] = self.rows_of(sql, True)
                plain: dict[str, list[tuple[Any, ...]]] = self.rows_of(sql, False)
                for mode, rows in reduced.items():
                    with self.subTest(mode=mode):
                        self.assertEqual(typed_rows(rows), typed_rows(plain[mode]))
                reduced_queries += bool(
                    sum(
                        (
                            placement_of(plan)
                            for plan in reduced_plans(
                                self.graph_of(sql), self.store, self.TA_id
                            )
                        ),
                        Counter(),
                    )
                )
        # some of them get filters:
        self.assertGreater(reduced_queries, 0)

    def test_plan_of_a_chain(self) -> None:
        """In the chain n - c - o, the join of o fills the filter, and c checks it above its scan, inside the probe side
        of that join."""
        plan: Collect = simple_plan(
            self.graph_of(
                self.case_of(
                    "SELECT n.name AS n_name, c.name AS c_name, o.id AS o_id FROM nation n"
                )
            ),
            self.store,
            self.TA_id,
            semi_join_reduction=True,
        )
        self.assertEqual(
            dump_of(plan).splitlines(),
            [
                "Collect",
                "  Project on `n.name, c.name, o.id`",
                "    SHJ on `o.customer_id=c.id`, fills BLOOM(o)",
                "      Filter on `o.total > 1`",
                "        TableScan(shop.orders AS o)",
                "      SHJ on `c.nation_id=n.id`",
                "        Filter on `c.id IN BLOOM(o)`",
                "          TableScan(shop.customer AS c)",
                "        TableScan(shop.nation AS n)",
            ],
        )

    def test_plan_json_refuses_a_reduced_plan_and_writes_the_plan_without_it(
        self,
    ) -> None:
        """Plan JSON cannot write a hash join with a Bloom filter, so it refuses a reduced plan with ValueError;
        :func:`query_to_json` writes the plan without the reduction."""
        graph: QueryGraph = self.graph_of(
            self.case_of(
                "SELECT n.name AS n_name, c.name AS c_name, o.id AS o_id FROM nation n"
            )
        )

        # the reduced plan of the chain n - c - o is refused:
        with self.assertRaises(ValueError):
            plan_to_json(
                simple_plan(graph, self.store, self.TA_id, semi_join_reduction=True)
            )

        # the query document holds the plan without the reduction:
        self.assertEqual(
            query_to_json(graph, self.store, self.TA_id)["query"]["plan"],
            plan_to_json(simple_plan(graph, self.store, self.TA_id)),
        )

    def test_checks_sit_below_semi_and_anti_joins(self) -> None:
        """The root's check stands directly above its scan, below its anti join."""
        plan: Collect = simple_plan(
            self.graph_of(
                self.case_of(
                    "SELECT c.name AS c_name, n.name AS n_name FROM customer c, nation n"
                )
            ),
            self.store,
            self.TA_id,
            semi_join_reduction=True,
        )
        self.assertEqual(
            dump_of(plan).splitlines(),
            [
                "Collect",
                "  Project on `c.name, n.name`",
                "    SHJ on `n.id=c.nation_id`, fills BLOOM(n)",
                "      Filter on `n.name <> 'SPAIN'`",
                "        TableScan(shop.nation AS n)",
                "      AntiJ on `c.id=o.customer_id`",
                "        Filter on `c.nation_id IN BLOOM(n)`",
                "          TableScan(shop.customer AS c)",
                "        Filter on `o.total > 5`",
                "          TableScan(shop.orders AS o)",
            ],
        )

    def test_a_plan_run_twice_counts_each_run_anew(self) -> None:
        """A reduced plan opened twice returns the same rows, and its filter counts the rows of the last run only."""
        plan: Collect = simple_plan(
            self.graph_of(
                self.case_of(
                    "SELECT n.name AS n_name, c.name AS c_name, o.id AS o_id FROM nation n"
                )
            ),
            self.store,
            self.TA_id,
            semi_join_reduction=True,
        )
        slot: BloomJoinFilter = slots_of(plan)[0]

        # the first run:
        plan.interpret_open()
        plan.interpret_close()
        first: list[tuple[Any, ...]] = list(plan.result)
        counts: tuple[int, int] = (slot.checked, slot.passed)

        # the second run gives the same rows and the same counts, not twice as many:
        plan.interpret_open()
        plan.interpret_close()
        self.assertEqual(plan.result, first)
        self.assertEqual((slot.checked, slot.passed), counts)
        self.assertEqual(slot.checked, 6)


class TpchSemiJoinReductionTest(unittest.TestCase):
    """The semi-join reduction of the TPC-H queries that run in full, at scale factor 0.01: where it places filters,
    and that no filter drops a row with a partner. That the rows stay DuckDB's is checked by ``TpchSimplePlanTest``.

    The query texts are not part of this repository: DuckDB provides them at run time.

    This workload is derived from the TPC-H Benchmark and is not comparable to published TPC-H Benchmark results, as
    this implementation does not comply with all requirements of the TPC-H Benchmark.
    """

    #: the checks of each query with filters, as (label of the slot, relation checked), its subqueries' and derived
    #: tables' included (Q2's are those of its unnested subquery, as the query itself is cyclic); the other queries read
    #: one table, are cyclic (Q5), or have no reduced relation below the first join (Q7, Q9):
    PLACEMENTS: dict[int, Counter[tuple[str, str]]] = {
        2: Counter({("region_1", "nation_1"): 1, ("nation_1", "supplier_1"): 1}),
        3: Counter({("lineitem", "orders"): 1}),
        8: Counter(
            {
                ("region", "n1"): 1,
                ("n1", "customer"): 1,
                ("customer", "orders"): 1,
                ("orders", "lineitem"): 1,
            }
        ),
        10: Counter({("lineitem", "orders"): 1}),
        11: Counter({("nation", "supplier"): 2}),
        16: Counter({("part", "partsupp"): 1}),
        17: Counter({("unnested_1", "part"): 1}),
        20: Counter({("nation", "supplier"): 1, ("unnested_1", "partsupp"): 1}),
        21: Counter({("orders", "l1"): 1, ("nation", "supplier"): 1}),
    }

    texts: dict[int, str]
    duckdb_connection: duckdb.DuckDBPyConnection
    store: SchemaCheckingStore
    TA_id: int

    @classmethod
    def setUpClass(cls) -> None:
        """Generates TPC-H at scale factor 0.01 in DuckDB and loads it into a store, in a transaction left open.

        Skips the class outside CI if DuckDB cannot load its extension ``tpch``; in CI, the error stands.
        """
        cls.duckdb_connection = generate_tpch_or_skip()
        cls.texts = tpch_texts()
        cls.store = SchemaCheckingStore(IndexedTransactionalKeyValueStore())
        cls.TA_id = cls.store.begin_transaction()
        load_tpch(cls.store, cls.TA_id)

    @classmethod
    def tearDownClass(cls) -> None:
        """Closes the DuckDB connection."""
        cls.duckdb_connection.close()

    def graph_of(self, sql: str) -> QueryGraph:
        """Translates a TPC-H query in the open transaction.

        :param sql: The query.
        :return: Its query graph.
        """
        return sql_to_query_graph(sql, self.store, self.TA_id, "tpch")

    def test_filters_are_placed_on_the_acyclic_queries(self) -> None:
        """With the reduction, each query has the checks of PLACEMENTS, the others none; without it, no query has a
        slot or a check."""
        for number in test_sql_to_query_graph.TpchTest.FULL_QUERIES:
            with self.subTest(query=number):
                graph: QueryGraph = self.graph_of(self.texts[number])
                plans: list[Collect] = reduced_plans(graph, self.store, self.TA_id)
                placed: Counter[tuple[str, str]] = sum(
                    (placement_of(plan) for plan in plans), Counter()
                )
                self.assertEqual(placed, self.PLACEMENTS.get(number, Counter()))

                # every slot is checked, and every check has a slot:
                self.assertEqual(
                    sum(len(slots_of(plan)) for plan in plans), sum(placed.values())
                )

                # without the reduction, the plan has neither:
                plain: Collect = simple_plan(
                    with_subquery_values(
                        graph,
                        lambda query: run_simple_plan(query, self.store, self.TA_id),
                    ),
                    self.store,
                    self.TA_id,
                )
                self.assertEqual((slots_of(plain), checks_of(plain)), ([], []))

    def test_each_check_sits_above_its_scan_in_the_probe_side_of_its_join(self) -> None:
        """Each check is in the probe side of the hash join that fills its slot, and below it there are only filters
        down to the scan of the relation it checks, or the projection of its derived table.
        """
        for number in self.PLACEMENTS:
            with self.subTest(query=number):
                plans: list[Collect] = reduced_plans(
                    self.graph_of(self.texts[number]), self.store, self.TA_id
                )
                for plan in plans:
                    for operator, ancestors in operators_of(plan):
                        if not (
                            isinstance(operator, Filter)
                            and isinstance(operator.predicate, InJoinFilter)
                        ):
                            continue
                        check: InJoinFilter = operator.predicate

                        # the join that fills the slot is above the check, which is in its probe (right) side:
                        joins: list[int] = [
                            position
                            for position, ancestor in enumerate(ancestors)
                            if isinstance(ancestor, SHJ)
                            and ancestor.join_filter is check.join_filter
                        ]
                        self.assertEqual(len(joins), 1)
                        below_join: Operator = (*ancestors, operator)[joins[0] + 1]
                        join: SHJ = cast(SHJ, ancestors[joins[0]])
                        self.assertIs(below_join, join.children[1])

                        # below the check: filters, then the scan of the checked relation or a derived table:
                        source: Operator = operator.children[0]
                        while isinstance(source, Filter):
                            source = source.children[0]
                        relation: str = check.key_columns[0].split(".")[0]
                        if isinstance(source, TableScan):
                            self.assertEqual(source.relation, relation)
                        else:
                            self.assertIsInstance(source, Project)

    def test_no_check_drops_a_row_with_a_partner(self) -> None:
        """For each query with filters and its variants, every check passes each row whose key is in the hash table
        of its join, and at most the rows it sees: the rows of the exact semi-join and some false positives.
        """
        for number in self.PLACEMENTS:
            for index in range(-1, test_simple_plan.TpchSimplePlanTest.VARIANTS):
                with self.subTest(query=number, variant=index):
                    sql: str = (
                        self.texts[number]
                        if index < 0
                        else parameter_variant(
                            self.texts[number],
                            self.duckdb_connection,
                            seed=100 * number + index,
                        )
                    )
                    with counting_partners() as counts:
                        plans: list[Collect] = reduced_plans(
                            self.graph_of(sql), self.store, self.TA_id
                        )

                    # no row with a partner is dropped, and each check passes between its partners and its rows; the
                    # recording saw rows with partners, so it did take part, unless the query selects no row (as Q17
                    # does at this scale factor, where no part has its brand and container):
                    self.assertEqual(counts.lost, 0)
                    if not test_simple_plan.is_empty(
                        self.duckdb_connection.execute(sql).fetchall()
                    ):
                        self.assertGreater(sum(counts.partners.values()), 0)
                    for plan in plans:
                        for operator in checks_of(plan):
                            check: InJoinFilter = check_of(operator)
                            self.assertGreaterEqual(
                                check.join_filter.passed, counts.partners[id(check)]
                            )
                            self.assertLessEqual(
                                check.join_filter.passed, check.join_filter.checked
                            )


if __name__ == "__main__":
    unittest.main()
