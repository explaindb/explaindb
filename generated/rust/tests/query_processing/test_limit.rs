// Code generated from system/tests/query_processing/test_limit.py. DO NOT EDIT.
//
//    This is ExplainDB, educational database systems materials.
//
//    Copyright (C) 2026 Prof. Dr. Jens Dittrich, Saarland University
//
//    This program is free software: you can redistribute it and/or modify
//    it under the terms of the GNU Affero General Public License as
//    published by the Free Software Foundation, either version 3 of the
//    License, or (at your option) any later version.
//
//    This program is distributed in the hope that it will be useful,
//    but WITHOUT ANY WARRANTY; without even the implied warranty of
//    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
//    GNU Affero General Public License for more details.
//
//    You should have received a copy of the GNU Affero General Public License
//    along with this program.  If not, see <https://www.gnu.org/licenses/>.
//
//

//! Tests for the operator `Limit` over small hand-made relations (Python:
//! `system/tests/query_processing/test_limit.py`).
//!
//! Only the interpreted side is ported, as code generation is not: a test that runs a plan interpreted and compiled
//! checks the interpreted rows against the expected literals. A plan over a pickle file (`Scan`) reads the same rows
//! from a [`Relation`], whose dump is `Relation(<name>)` instead of `Scan(<file>)`. A `ValueError` of a constructor
//! is a panic.

use std::panic::{AssertUnwindSafe, catch_unwind};
use std::rc::Rc;

use explaindb::Scalar;
use explaindb::interfaces::query_processing::operators::Operator;
use explaindb::query_processing::expressions::Tuple;
use explaindb::query_processing::operators::{Collect, Limit, Relation, Shj, Sort, SortKey};

/// An integer.
fn int(value: i128) -> Scalar {
    Scalar::Int(value)
}

/// A string.
fn text(value: &str) -> Scalar {
    Scalar::Str(value.to_string())
}

/// A row of the given columns and values (Python: a dict).
fn row(cells: &[(&str, Scalar)]) -> Tuple {
    cells
        .iter()
        .map(|(name, value)| (name.to_string(), value.clone()))
        .collect()
}

/// A small hand-made relation of four books, not sorted by price (Python: `_books`).
fn books() -> Vec<Tuple> {
    [("Dune", 12), ("Emma", 8), ("Persuasion", 15), ("Ubik", 10)]
        .iter()
        .map(|(title, price)| row(&[("title", text(title)), ("price", int(*price))]))
        .collect()
}

/// Two hand-made relations: two authors of the same name and three novels that each match both (Python:
/// `_authors_and_novels`).
fn authors_and_novels() -> (Rc<dyn Operator>, Rc<dyn Operator>) {
    let authors: Vec<Tuple> = [1775, 1776]
        .iter()
        .map(|born| row(&[("name", text("Austen")), ("born", int(*born))]))
        .collect();
    let novels: Vec<Tuple> = ["Emma", "Persuasion", "Sanditon"]
        .iter()
        .map(|title| row(&[("author", text("Austen")), ("title", text(title))]))
        .collect();
    (
        Relation::new("authors", authors),
        Relation::new("novels", novels),
    )
}

/// The rows that `Collect` makes of the given books, in the same order (Python: `_rows`).
fn rows(books: &[Tuple]) -> Vec<Vec<Scalar>> {
    books
        .iter()
        .map(|tup| tup.values().cloned().collect())
        .collect()
}

/// Runs the plan `Collect(child)` with the interpreter and returns its rows (Python: `interpret`).
fn run(child: Rc<dyn Operator>) -> Vec<Vec<Scalar>> {
    let plan: Rc<Collect> = Collect::new(child);
    plan.interpret_open().expect("no query error");
    plan.interpret_close();
    plan.result()
}

/// The message of the panic of `computation`, written with or without arguments.
fn panic_message<T>(computation: impl FnOnce() -> T) -> String {
    let Err(payload) = catch_unwind(AssertUnwindSafe(computation)) else {
        panic!("the computation did not panic");
    };
    match payload.downcast::<String>() {
        Ok(message) => *message,
        Err(payload) => payload
            .downcast::<&str>()
            .map(|message| message.to_string())
            .unwrap_or_default(),
    }
}

/// A limit of n pushes the first n tuples in the child's order: none for n = 0, all of them if n is the number of
/// tuples or larger.
#[test]
fn test_limit_pushes_the_first_count_tuples() {
    for (count, expected) in [(0, 0), (2, 2), (4, 4), (10, 4)] {
        let result = run(Limit::new(Relation::new("books", books()), count));
        assert_eq!(result, rows(&books()[..expected]), "count {count}");
    }
}

/// A limit over a child without tuples pushes nothing.
#[test]
fn test_limit_over_an_empty_relation_gives_no_rows() {
    assert!(run(Limit::new(Relation::new("books", Vec::new()), 3)).is_empty());
}

/// A limit over a sort pushes the cheapest books in the sorted order.
#[test]
fn test_limit_over_sort_keeps_the_sorted_order() {
    let sorted: Rc<Sort> = Sort::new(
        Relation::new("books", books()),
        vec![SortKey::new("price", false)],
    );

    // the two cheapest books are Emma (8) and Ubik (10), in this order:
    let expected: Vec<Vec<Scalar>> = vec![vec![text("Emma"), int(8)], vec![text("Ubik"), int(10)]];
    assert_eq!(run(Limit::new(sorted, 2)), expected);
}

/// Two limits stacked in one plan keep counters of their own: the smaller count decides, whichever limit has it.
#[test]
fn test_two_limits_in_one_plan_count_separately() {
    for (outer, inner, expected) in [(3, 2, 2), (2, 3, 2), (3, 5, 3)] {
        let plan: Rc<Limit> = Limit::new(Limit::new(Relation::new("books", books()), inner), outer);
        assert_eq!(
            run(plan),
            rows(&books()[..expected]),
            "outer {outer}, inner {inner}"
        );
    }
}

/// A limit over a join stops after the given number of joined tuples, also in the middle of the matches of one probe
/// tuple.
#[test]
fn test_limit_over_a_join_counts_every_match_of_a_probe_tuple() {
    // each of the three novels matches both authors, so the join gives six tuples; the limit keeps the first three
    // and is reached in the middle of the matches of the second novel, before the last novel is probed:
    let (authors, novels) = authors_and_novels();
    let plan: Rc<Limit> = Limit::new(Shj::new(authors, novels, &["name"], &["author"]), 3);
    let expected: Vec<Vec<Scalar>> = vec![
        vec![text("Austen"), text("Emma"), text("Austen"), int(1775)],
        vec![text("Austen"), text("Emma"), text("Austen"), int(1776)],
        vec![
            text("Austen"),
            text("Persuasion"),
            text("Austen"),
            int(1775),
        ],
    ];
    assert_eq!(run(plan), expected);
}

/// A limit on the build side of a join and a limit over the join keep counters of their own.
#[test]
fn test_limits_below_and_above_a_join_count_separately() {
    // the limit below keeps only the first author, so each novel has one match; the limit above keeps two:
    let (authors, novels) = authors_and_novels();
    let join: Rc<Shj> = Shj::new(Limit::new(authors, 1), novels, &["name"], &["author"]);
    let expected: Vec<Vec<Scalar>> = vec![
        vec![text("Austen"), text("Emma"), text("Austen"), int(1775)],
        vec![
            text("Austen"),
            text("Persuasion"),
            text("Austen"),
            int(1775),
        ],
    ];
    assert_eq!(run(Limit::new(join, 2)), expected);
}

/// Opening the same interpreted plan again gives the same rows, as the counter is reset to 0 on every open.
#[test]
fn test_running_a_plan_again_starts_counting_at_zero() {
    let plan: Rc<Collect> = Collect::new(Limit::new(Relation::new("books", books()), 2));

    // open one plan twice; the second run must not see the count of the first:
    for run in [1, 2] {
        plan.interpret_open().expect("no query error");
        plan.interpret_close();
        assert_eq!(plan.result(), rows(&books()[..2]), "run {run}");
    }
}

/// A negative count is refused when the limit is built (Python: `ValueError`); a count of 0 is allowed.
#[test]
fn test_negative_count_raises_value_error() {
    let message: String = panic_message(|| Limit::new(Relation::new("books", books()), -1));
    assert_eq!(message, "a limit needs a count of 0 or larger, not -1");
    assert_eq!(Limit::new(Relation::new("books", books()), 0).count(), 0);
}

/// `dump` writes the limit with its count and its child indented by two more spaces.
#[test]
fn test_dump_of_limit() {
    let sorted: Rc<Sort> = Sort::new(
        Relation::new("books", Vec::new()),
        vec![SortKey::new("price", false)],
    );
    let plan: Rc<Collect> = Collect::new(Limit::new(sorted, 10));
    let lines: Vec<String> = plan.dump_text().lines().map(str::to_string).collect();
    assert_eq!(
        lines,
        [
            "Collect",
            "  Limit to `10` rows",
            "    Sort on `price ASC`",
            "      Relation(books)",
        ]
    );
}
