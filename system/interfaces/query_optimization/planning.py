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

"""Abstract interfaces for join-order enumeration: the plan table and the plan enumerator."""

from __future__ import annotations

from abc import ABC, abstractmethod

from system.interfaces.cost_functions import CostFunction
from system.query_optimization.cardinality_table import CardinalityTable
from system.query_optimization.query_graph import QueryGraph
from system.query_optimization.problems import Problem


class PlanTable(ABC):
    """
    A plan table stores information relevant for the enumeration to make use of dynamic programming.
    For example, it can store for each problem the corresponding costs and plan.
    """

    def _create_base_entries(
        self,
        query_graph: QueryGraph,
        cost_function: CostFunction,
        cardinality_table: CardinalityTable,
    ):
        """
        Initialize the plan table with the entries for singleton problems.
        :param query_graph: The underlying query graph.
        :param cost_function: The cost function to be used.
        :param cardinality_table: The cardinality table.
        """
        for relation_id in query_graph:
            relation_problem: Problem = Problem.get_problem_for_relation(
                relation_id, len(query_graph)
            )
            self._create_base_entry(
                relation_problem,
                cost_function.estimate_filter_costs(
                    relation_problem, cardinality_table
                ),
            )

    def update_table(
        self,
        s1: Problem,
        s2: Problem,
        cardinality_table: CardinalityTable,
        cost_function: CostFunction,
    ):
        """
        Updates the table for the given csg-cmp pair (S1, S2)
        :param s1: The csg problem.
        :param s2: The cmp problem.
        :param cardinality_table: The cardinality table to be used.
        :param cost_function: The cost function to be used.
        """
        # Combined problem
        combined: Problem = s1 | s2

        # Use the smallest input as left input (by convention)
        if cardinality_table.get_cardinality_estimation(
            s1
        ) <= cardinality_table.get_cardinality_estimation(s2):
            left, right = s1, s2
        else:
            left, right = s2, s1

        # Compute plan costs
        plan_costs: int = cost_function.estimate_join_costs(
            left=left, right=right, cardinality_table=cardinality_table, plan_table=self
        )

        # Update plan table
        if combined not in self or plan_costs < self.get_costs_for_problem(combined):
            self._update_join_entry(left, right, plan_costs)

    @abstractmethod
    def _create_base_entry(self, entry: Problem, cost: int):
        """
        Creates the base entry for given entry.
        :param entry: The entry as a problem.
        :param cost: The cost to be inserted.
        """

    @abstractmethod
    def _update_join_entry(self, left: Problem, right: Problem, costs: int):
        """
        Updates the entry corresponding to the problem obtained by combining left and right problems.
        :param left: The left problem.
        :param right: The right problem.
        :param costs: The new costs.
        """

    @abstractmethod
    def __contains__(self, problem: Problem) -> bool:
        """
        Check whether the problem is contained in the plantable
        :param problem: The problem to check
        :return: True, if the problem is contained, False if not
        """

    @abstractmethod
    def get_costs_for_problem(self, problem: Problem) -> int:
        """
        Returns the current best costs for the problem.
        :param problem: The problem.
        :return: The costs for the problem.
        """

    @abstractmethod
    def get_plan_for_problem(self, problem: Problem):
        """
        Returns the current best plan for the problem.
        :param problem: The problem.
        :return: The plan for the problem.
        """


class PlanEnumerator(ABC):
    """
    Abstract enumerator class to enumerate the join plans for a given query graph.
    """

    @abstractmethod
    def enumerate(
        self,
        query_graph: QueryGraph,
        cardinality_table: CardinalityTable,
        cost_function: CostFunction,
        print_info: bool = False,
    ) -> tuple[int, tuple | int, int]:
        """Computes and returns the best join plan (a join tree without cross products) for the given query graph.

        @param query_graph: A connected query graph.
        @param cardinality_table: The cardinality table to be used.
        @param cost_function: A cost function determining the cost of different operations.
        @param print_info: A flag indicating whether additional info should be printed during enumeration.
        @return: A tuple, consisting of the costs of the best plan, the best plan and the number of pairs that were
        enumerated. The plan is a nested tuple (left, right) of relation ids, or a single relation id for a query graph
        with one relation.
        """
