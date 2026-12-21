// Code generated from system/tests/query_processing/test_set_operations.py. DO NOT EDIT.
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

//! Tests for the set operators `UnionAll`, `ExceptAll` and `IntersectAll` over small relations (Python:
//! `system/tests/query_processing/test_set_operations.py`).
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
use explaindb::query_processing::operators::{
    Collect, ExceptAll, IntersectAll, Limit, Relation, Shj, UnionAll,
};

/// An integer.
fn int(value: i128) -> Scalar {
    Scalar::Int(value)
}

/// A float.
fn float(value: f64) -> Scalar {
    Scalar::Float(value)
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

/// A hand-made relation of books with a title and a year, one per given pair, in the given order (Python: `_books`).
fn books(rows: &[(&str, i128)]) -> Vec<Tuple> {
    rows.iter()
        .map(|(title, year)| row(&[("title", text(title)), ("year", int(*year))]))
        .collect()
}

/// The rows that `Collect` makes of the given tuples, in the same order (Python: `_values`).
fn values(rows: &[Tuple]) -> Vec<Vec<Scalar>> {
    rows.iter()
        .map(|tup| tup.values().cloned().collect())
        .collect()
}

/// A relation operator `name` over `rows`.
fn relation(name: &str, rows: Vec<Tuple>) -> Rc<dyn Operator> {
    Relation::new(name, rows)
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

/// A counting set operation, `ExceptAll` or `IntersectAll` (Python: the type `Counting`).
#[derive(Clone, Copy, Debug)]
enum Counting {
    /// `ExceptAll`.
    Except,
    /// `IntersectAll`.
    Intersect,
}

impl Counting {
    /// Builds the operation over `left` and `right` on `attributes`.
    fn build(
        self,
        left: Rc<dyn Operator>,
        right: Rc<dyn Operator>,
        attributes: &[&str],
    ) -> Rc<dyn Operator> {
        match self {
            Counting::Except => ExceptAll::new(left, right, attributes),
            Counting::Intersect => IntersectAll::new(left, right, attributes),
        }
    }

    /// Runs the operation over the relations `left` and `right` on the attributes title and year (Python:
    /// `_counting`).
    fn run(self, left: Vec<Tuple>, right: Vec<Tuple>) -> Vec<Vec<Scalar>> {
        run(self.build(
            relation("left", left),
            relation("right", right),
            &["title", "year"],
        ))
    }
}

/// A union pushes every left tuple, then every right tuple, each as often as its child pushes it.
#[test]
fn test_union_all_pushes_the_left_rows_then_the_right_rows() {
    let left: Vec<Tuple> = books(&[("Emma", 1815), ("Ubik", 1969), ("Emma", 1815)]);
    let right: Vec<Tuple> = books(&[("Ubik", 1969), ("Dune", 1965)]);
    let expected: Vec<Vec<Scalar>> = values(&[left.clone(), right.clone()].concat());
    let result = run(UnionAll::new(
        relation("left", left),
        relation("right", right),
    ));
    assert_eq!(result, expected);
}

/// A union with an empty child pushes the tuples of the other child; with two empty children it pushes nothing.
#[test]
fn test_union_all_with_an_empty_side() {
    let tuples: Vec<Tuple> = books(&[("Emma", 1815), ("Emma", 1815)]);
    for (left, right) in [
        (tuples.clone(), Vec::new()),
        (Vec::new(), tuples.clone()),
        (Vec::new(), Vec::new()),
    ] {
        let expected: Vec<Vec<Scalar>> = values(&[left.clone(), right.clone()].concat());
        let result = run(UnionAll::new(
            relation("left", left),
            relation("right", right),
        ));
        assert_eq!(result, expected);
    }
}

/// A limit over a union counts the tuples of both children with one counter: it stops inside the left child, at its
/// end or inside the right child.
#[test]
fn test_limit_above_a_union_counts_over_both_children() {
    let left: Vec<Tuple> = books(&[("Emma", 1815), ("Ubik", 1969)]);
    let right: Vec<Tuple> = books(&[("Dune", 1965), ("Ubik", 1969)]);
    let all: Vec<Vec<Scalar>> = values(&[left.clone(), right.clone()].concat());
    for count in [1, 2, 3, 10] {
        let union: Rc<UnionAll> = UnionAll::new(
            relation("left", left.clone()),
            relation("right", right.clone()),
        );
        let expected: Vec<Vec<Scalar>> = all.iter().take(count).cloned().collect();
        assert_eq!(
            run(Limit::new(union, count as i128)),
            expected,
            "count {count}"
        );
    }
}

/// A hash join whose build side is a union finds the tuples of both children in its one hash table; one whose probe
/// side is a union probes with the tuples of both children.
#[test]
fn test_hash_join_above_a_union_on_either_side() {
    let old = || {
        relation(
            "old",
            vec![row(&[("author", text("Austen")), ("title", text("Emma"))])],
        )
    };
    let new = || {
        relation(
            "new",
            vec![
                row(&[("author", text("Dick")), ("title", text("Ubik"))]),
                row(&[("author", text("Austen")), ("title", text("Sanditon"))]),
            ],
        )
    };
    let writers = || {
        relation(
            "writers",
            vec![
                row(&[("name", text("Austen")), ("born", int(1775))]),
                row(&[("name", text("Dick")), ("born", int(1928))]),
            ],
        )
    };

    // the union of the novels as build side: each writer is probed against all three novels:
    let join: Rc<Shj> = Shj::new(
        UnionAll::new(old(), new()),
        writers(),
        &["author"],
        &["name"],
    );
    let expected: Vec<Vec<Scalar>> = vec![
        vec![text("Austen"), int(1775), text("Austen"), text("Emma")],
        vec![text("Austen"), int(1775), text("Austen"), text("Sanditon")],
        vec![text("Dick"), int(1928), text("Dick"), text("Ubik")],
    ];
    assert_eq!(run(join), expected);

    // the union of the novels as probe side: the novels of both children find their writer, in their order:
    let join: Rc<Shj> = Shj::new(
        writers(),
        UnionAll::new(old(), new()),
        &["name"],
        &["author"],
    );
    let expected: Vec<Vec<Scalar>> = vec![
        vec![text("Austen"), text("Emma"), text("Austen"), int(1775)],
        vec![text("Dick"), text("Ubik"), text("Dick"), int(1928)],
        vec![text("Austen"), text("Sanditon"), text("Austen"), int(1775)],
    ];
    assert_eq!(run(join), expected);
}

/// A row that the left child pushes l times and the right child r times comes out max(0, l - r) times; equal rows are
/// equal in every attribute; the kept copies are the last ones, in left order.
#[test]
fn test_except_all_keeps_max_zero_l_minus_r_copies_of_each_row() {
    // Emma 1815: l = 3, r = 1; Emma 1816: l = 1, r = 0 (another year); Ubik: l = 1, r = 2; Dune: l = 2, r = 0:
    let left: Vec<Tuple> = books(&[
        ("Emma", 1815),
        ("Dune", 1965),
        ("Emma", 1815),
        ("Ubik", 1969),
        ("Emma", 1816),
        ("Emma", 1815),
        ("Dune", 1965),
    ]);
    let right: Vec<Tuple> = books(&[
        ("Ubik", 1969),
        ("Emma", 1815),
        ("Ubik", 1969),
        ("Solaris", 1961),
    ]);

    // the first Emma 1815 takes the one count, Ubik takes one of its two:
    let expected: Vec<Vec<Scalar>> = values(&books(&[
        ("Dune", 1965),
        ("Emma", 1815),
        ("Emma", 1816),
        ("Emma", 1815),
        ("Dune", 1965),
    ]));
    assert_eq!(Counting::Except.run(left, right), expected);
}

/// A row that the left child pushes l times and the right child r times comes out min(l, r) times; equal rows are
/// equal in every attribute.
#[test]
fn test_intersect_all_keeps_min_l_r_copies_of_each_row() {
    // Emma 1815: l = 3, r = 2; Emma 1816: l = 1, r = 0; Ubik: l = 1, r = 2; Solaris: l = 0, r = 1:
    let left: Vec<Tuple> = books(&[
        ("Emma", 1815),
        ("Ubik", 1969),
        ("Emma", 1815),
        ("Emma", 1816),
        ("Emma", 1815),
    ]);
    let right: Vec<Tuple> = books(&[
        ("Emma", 1815),
        ("Ubik", 1969),
        ("Solaris", 1961),
        ("Ubik", 1969),
        ("Emma", 1815),
    ]);

    // the first two Emma 1815 take both counts, the third finds none:
    let expected: Vec<Vec<Scalar>> =
        values(&books(&[("Emma", 1815), ("Ubik", 1969), ("Emma", 1815)]));
    assert_eq!(Counting::Intersect.run(left, right), expected);
}

/// A NULL (None) in a row equals a NULL in the same attribute of another row.
#[test]
fn test_null_equals_null() {
    let book = |year: Scalar| row(&[("title", Scalar::None), ("year", year)]);
    let left: Vec<Tuple> = vec![book(int(1815)), book(int(1815)), book(Scalar::None)];
    let right: Vec<Tuple> = vec![book(int(1815)), book(Scalar::None)];
    for (counting, expected) in [
        (Counting::Except, vec![vec![Scalar::None, int(1815)]]),
        (
            Counting::Intersect,
            vec![
                vec![Scalar::None, int(1815)],
                vec![Scalar::None, Scalar::None],
            ],
        ),
    ] {
        assert_eq!(
            counting.run(left.clone(), right.clone()),
            expected,
            "{counting:?}"
        );
    }
}

/// A NaN equals every other NaN, also one with other bits.
#[test]
fn test_every_nan_equals_every_nan() {
    // three NaNs, one with the sign bit set, so that their bits differ:
    let emma = |year: f64| row(&[("title", text("Emma")), ("year", float(year))]);
    let left: Vec<Tuple> = vec![emma(f64::NAN), emma(-f64::NAN), emma(1815.0)];
    let right: Vec<Tuple> = vec![emma(f64::NAN)];
    for (counting, expected) in [
        (
            Counting::Except,
            vec![
                vec![text("Emma"), float(f64::NAN)],
                vec![text("Emma"), float(1815.0)],
            ],
        ),
        (
            Counting::Intersect,
            vec![vec![text("Emma"), float(f64::NAN)]],
        ),
    ] {
        // the scalars of the rows count every NaN as equal:
        assert_eq!(
            counting.run(left.clone(), right.clone()),
            expected,
            "{counting:?}"
        );
    }
}

/// -0.0 equals 0.0, so it takes the count of the other; an intersection pushes the left row with its own sign.
#[test]
fn test_negative_zero_equals_zero_and_the_left_row_is_kept() {
    let emma = |year: f64| vec![row(&[("title", text("Emma")), ("year", float(year))])];
    for (left_zero, right_zero) in [(-0.0, 0.0), (0.0, -0.0)] {
        // the difference is empty, as the zeros are equal:
        assert!(
            Counting::Except
                .run(emma(left_zero), emma(right_zero))
                .is_empty()
        );

        // the intersection pushes the left zero, with the left sign; the scalars tell the two zeros apart:
        let result = Counting::Intersect.run(emma(left_zero), emma(right_zero));
        assert_eq!(result, vec![vec![text("Emma"), float(left_zero)]]);
    }
}

/// With an empty right child a difference pushes every left row and an intersection none; with an empty left child
/// both push nothing.
#[test]
fn test_empty_sides() {
    let tuples: Vec<Tuple> = books(&[("Emma", 1815), ("Emma", 1815)]);
    for (counting, left, right, expected) in [
        (
            Counting::Except,
            tuples.clone(),
            Vec::new(),
            values(&tuples),
        ),
        (Counting::Except, Vec::new(), tuples.clone(), Vec::new()),
        (Counting::Except, Vec::new(), Vec::new(), Vec::new()),
        (Counting::Intersect, tuples.clone(), Vec::new(), Vec::new()),
        (Counting::Intersect, Vec::new(), tuples.clone(), Vec::new()),
        (Counting::Intersect, Vec::new(), Vec::new(), Vec::new()),
    ] {
        let sizes: (usize, usize) = (left.len(), right.len());
        assert_eq!(
            counting.run(left, right),
            expected,
            "{counting:?} {sizes:?}"
        );
    }
}

/// A difference over a union on its left, and an intersection over a union on its right, all nested in one plan,
/// keep counts of their own.
///
/// The plan is (a UNION ALL b) EXCEPT ALL ((c UNION ALL d) INTERSECT ALL e).
#[test]
fn test_nested_set_operations() {
    let a: Vec<Tuple> = books(&[("Emma", 1815), ("Ubik", 1969)]);
    let b: Vec<Tuple> = books(&[("Emma", 1815), ("Dune", 1965), ("Emma", 1815)]);
    let c: Vec<Tuple> = books(&[("Emma", 1815), ("Dune", 1965)]);
    let d: Vec<Tuple> = books(&[("Emma", 1815), ("Solaris", 1961)]);
    let e: Vec<Tuple> = books(&[
        ("Emma", 1815),
        ("Emma", 1815),
        ("Emma", 1815),
        ("Dune", 1965),
    ]);
    let removed: Rc<IntersectAll> = IntersectAll::new(
        UnionAll::new(relation("c", c), relation("d", d)),
        relation("e", e),
        &["title", "year"],
    );
    let plan: Rc<ExceptAll> = ExceptAll::new(
        UnionAll::new(relation("a", a), relation("b", b)),
        removed,
        &["title", "year"],
    );

    // the intersection gives Emma twice and Dune once, which removes the first two Emma and the Dune of a ∪ b:
    assert_eq!(run(plan), values(&books(&[("Ubik", 1969), ("Emma", 1815)])));
}

/// A difference whose left child is an intersection and whose right child is a difference keeps three separate
/// counts.
///
/// The plan is (a INTERSECT ALL b) EXCEPT ALL (c EXCEPT ALL d).
#[test]
fn test_counting_operator_directly_inside_another() {
    let a: Vec<Tuple> = books(&[("Emma", 1815), ("Emma", 1815), ("Ubik", 1969)]);
    let b: Vec<Tuple> = books(&[("Emma", 1815), ("Emma", 1815), ("Ubik", 1969)]);
    let c: Vec<Tuple> = books(&[("Emma", 1815), ("Ubik", 1969)]);
    let d: Vec<Tuple> = books(&[("Ubik", 1969)]);
    let plan: Rc<ExceptAll> = ExceptAll::new(
        IntersectAll::new(relation("a", a), relation("b", b), &["title", "year"]),
        ExceptAll::new(relation("c", c), relation("d", d), &["title", "year"]),
        &["title", "year"],
    );

    // a ∩ b is Emma, Emma, Ubik; c − d is Emma; so one Emma and Ubik remain:
    assert_eq!(run(plan), values(&books(&[("Emma", 1815), ("Ubik", 1969)])));
}

/// Opening the same interpreted plan again gives the same rows, as the counts are built anew on every open.
#[test]
fn test_opening_a_plan_again_starts_with_fresh_counts() {
    for (counting, expected) in [
        (Counting::Except, books(&[("Emma", 1815), ("Ubik", 1969)])),
        (Counting::Intersect, books(&[("Emma", 1815)])),
    ] {
        let plan: Rc<Collect> = Collect::new(counting.build(
            relation(
                "left",
                books(&[("Emma", 1815), ("Emma", 1815), ("Ubik", 1969)]),
            ),
            relation("right", books(&[("Emma", 1815)])),
            &["title", "year"],
        ));

        // open one plan twice; the second run must not see the counts of the first:
        for run in [1, 2] {
            plan.interpret_open().expect("no query error");
            plan.interpret_close();
            assert_eq!(plan.result(), values(&expected), "{counting:?} run {run}");
        }
    }
}

/// No attribute and a repeated attribute are refused when the operator is built (Python: `ValueError`).
#[test]
fn test_attributes_that_are_refused() {
    for counting in [Counting::Except, Counting::Intersect] {
        for (attributes, message) in [
            (&[][..], "a set operation compares at least one attribute"),
            (
                &["title", "title"][..],
                "the attributes of a set operation repeat: [\"title\", \"title\"]",
            ),
        ] {
            let found: String = panic_message(|| {
                counting.build(
                    relation("left", Vec::new()),
                    relation("right", Vec::new()),
                    attributes,
                )
            });
            assert_eq!(found, message, "{counting:?}");
        }
    }
}

/// `dump` writes each set operator, a counting one with its attributes, and its left, then its right child, indented
/// by two more spaces.
#[test]
fn test_dump_of_set_operations() {
    let plan: Rc<Collect> = Collect::new(ExceptAll::new(
        UnionAll::new(relation("a", Vec::new()), relation("b", Vec::new())),
        IntersectAll::new(
            relation("c", Vec::new()),
            relation("d", Vec::new()),
            &["title", "year"],
        ),
        &["title", "year"],
    ));
    let lines: Vec<String> = plan.dump_text().lines().map(str::to_string).collect();
    assert_eq!(
        lines,
        [
            "Collect",
            "  ExceptAll on `title, year`",
            "    UnionAll",
            "      Relation(a)",
            "      Relation(b)",
            "    IntersectAll on `title, year`",
            "      Relation(c)",
            "      Relation(d)",
        ]
    );
}
