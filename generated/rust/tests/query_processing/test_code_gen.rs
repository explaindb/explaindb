// Code generated from system/tests/query_processing/test_code_gen.py. DO NOT EDIT.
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

//! Tests for operator execution (Python: `system/tests/query_processing/test_code_gen.py`, class `OperatorTest`).
//!
//! Only the interpreted side is ported, as code generation is not: a test that compares the interpreted rows with
//! those of the compiled code checks the interpreted rows against the expected literals. A plan over a pickle file
//! (`Scan`) reads the same rows from a [`Relation`], whose dump is `Relation(<name>)` instead of `Scan(<file>)`.
//! Where Python's result order is deterministic, the test checks it, also where Python compares without order. A
//! `ValueError` of a constructor or a `KeyError` of a missing column is a panic.

use std::cell::Cell;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::rc::{Rc, Weak};

use explaindb::Scalar;
use explaindb::interfaces::query_processing::operators::Operator;
use explaindb::query_processing::arithmetic::QueryError;
use explaindb::query_processing::expressions::{Predicate, Tuple, Value};
use explaindb::query_processing::operators::{
    AntiJ, Collect, Filter, FullOuterJ, LeftOuterJ, Project, Relation, SemiJ, Shj,
};
use explaindb::query_processing::predicates::Decimal;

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

/// A reference to the column `name` (Python: `Column(name)`).
fn col(name: &str) -> Value {
    Value::column(name)
}

/// A row of the given columns and values (Python: a dict).
fn row(cells: &[(&str, Scalar)]) -> Tuple {
    cells
        .iter()
        .map(|(name, value)| (name.to_string(), value.clone()))
        .collect()
}

/// A relation operator `name` over `rows` (Python: `Relation(name, rows)`, or `Scan` over a pickle file of the rows).
fn relation(name: &str, rows: Vec<Tuple>) -> Rc<dyn Operator> {
    Relation::new(name, rows)
}

/// Runs a collect operator over `child` with the interpreter and returns the collected rows (Python:
/// `interpret_open` and `result`).
fn run(child: Rc<dyn Operator>) -> Vec<Vec<Scalar>> {
    let sink: Rc<Collect> = Collect::new(child);
    sink.interpret_open().expect("no query error");
    sink.result()
}

/// The lines of the dump of a collect operator over `child` (Python: what `dump` prints).
fn dump_lines(child: Rc<dyn Operator>) -> Vec<String> {
    Collect::new(child)
        .dump_text()
        .lines()
        .map(str::to_string)
        .collect()
}

/// The message of a computation that panicked, written with or without arguments.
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

/// Asserts that a computation panics with a message that contains `expected`.
fn assert_panics_with<T>(expected: &str, computation: impl FnOnce() -> T) {
    let message: String = panic_message(computation);
    assert!(
        message.contains(expected),
        "the message {message:?} does not contain {expected:?}"
    );
}

/// A leaf operator that counts the calls of `interpret_close` and otherwise is the relation it wraps (Python:
/// `mock.patch.object(leaf, "interpret_close", wraps=leaf.interpret_close)`).
struct CountingLeaf {
    /// The relation that pushes the tuples.
    relation: Rc<Relation>,
    /// The number of calls of `interpret_close`.
    closes: Cell<usize>,
}

impl CountingLeaf {
    /// Creates a counting leaf over the relation `name` with the tuples `rows`.
    fn new(name: &str, rows: Vec<Tuple>) -> Rc<CountingLeaf> {
        Rc::new(CountingLeaf {
            relation: Relation::new(name, rows),
            closes: Cell::new(0),
        })
    }
}

impl Operator for CountingLeaf {
    /// See [`Operator::set_parent`]: the relation pushes to the parent of the leaf.
    fn set_parent(&self, parent: Weak<dyn Operator>) {
        self.relation.set_parent(parent);
    }

    /// See [`Operator::interpret_open`].
    fn interpret_open(&self) -> Result<(), QueryError> {
        self.relation.interpret_open()
    }

    /// See [`Operator::interpret_next`].
    fn interpret_next(&self, tup: &Tuple) -> Result<(), QueryError> {
        self.relation.interpret_next(tup)
    }

    /// See [`Operator::interpret_close`]; also counts the call.
    fn interpret_close(&self) {
        self.closes.set(self.closes.get() + 1);
        self.relation.interpret_close();
    }

    /// See [`Operator::write_dump`].
    fn write_dump(&self, indent: usize, out: &mut String) {
        self.relation.write_dump(indent, out);
    }
}

/// The persons, orders and books of the tests (Python: `create_data`, the attributes of the data classes `Person`,
/// `Order` and `Book` as rows).
fn create_data() -> (Vec<Tuple>, Vec<Tuple>, Vec<Tuple>) {
    let persons: Vec<Tuple> = [
        ("John", "1992-17-03"),
        ("Bob", "1987-08-05"),
        ("Jane", "1968-12-12"),
    ]
    .iter()
    .map(|(name, birthday)| row(&[("name", text(name)), ("birthday", text(birthday))]))
    .collect();
    let orders: Vec<Tuple> = [
        ("John", "Echoes of Time"),
        ("Jane", "Echoes of Time"),
        ("Bob", "Shadows of Dawn"),
        ("Bob", "Echoes of Dawn"),
        ("John", "Shadows of Dawn"),
        ("Jane", "Beneath the Stars"),
    ]
    .iter()
    .map(|(person, book)| row(&[("person_name", text(person)), ("book_title", text(book))]))
    .collect();
    let books: Vec<Tuple> = [
        ("Forgotten Dreams", "Alice", 54.92),
        ("Echoes of Time", "Marie", 44.09),
        ("Shadows of Dawn", "Alan", 32.99),
        ("Beneath the Stars", "Ted", 78.21),
    ]
    .iter()
    .map(|(title, author, price)| {
        row(&[
            ("title", text(title)),
            ("author", text(author)),
            ("price", float(*price)),
        ])
    })
    .collect();
    (persons, orders, books)
}

/// A small hand-made relation of books with a tie on the author (Python: `_books`).
fn books() -> Vec<Tuple> {
    [
        ("Dune", "Herbert", 12),
        ("Emma", "Austen", 8),
        ("Persuasion", "Austen", 15),
        ("Ubik", "Dick", 10),
    ]
    .iter()
    .map(|(title, author, price)| {
        row(&[
            ("title", text(title)),
            ("author", text(author)),
            ("price", int(*price)),
        ])
    })
    .collect()
}

/// A collect operator over a relation pushes the values of each tuple, in the order of the relation.
#[test]
fn test_relation() {
    let (persons, _, _) = create_data();
    let expected: Vec<Vec<Scalar>> = vec![
        vec![text("John"), text("1992-17-03")],
        vec![text("Bob"), text("1987-08-05")],
        vec![text("Jane"), text("1968-12-12")],
    ];
    assert_eq!(run(relation("persons", persons)), expected);
}

/// A semi-join pushes each book that has an order, once and unchanged, in the order of the books.
#[test]
fn test_semij() {
    let (_, orders, books) = create_data();
    let expected: Vec<Vec<Scalar>> = vec![
        vec![text("Echoes of Time"), text("Marie"), float(44.09)],
        vec![text("Shadows of Dawn"), text("Alan"), float(32.99)],
        vec![text("Beneath the Stars"), text("Ted"), float(78.21)],
    ];
    let semi_join: Rc<dyn Operator> = SemiJ::new(
        relation("books", books),
        relation("orders", orders),
        &["title"],
        &["book_title"],
        None,
    );
    assert_eq!(run(semi_join), expected);
}

/// Closing a query closes each leaf relation below a join exactly once.
#[test]
fn test_interpret_close_propagates_to_leaves() {
    let (_, orders, books) = create_data();
    let leaf_orders: Rc<CountingLeaf> = CountingLeaf::new("orders", orders);
    let leaf_books: Rc<CountingLeaf> = CountingLeaf::new("books", books);
    let join: Rc<dyn Operator> = Shj::new(
        leaf_books.clone(),
        leaf_orders.clone(),
        &["title"],
        &["book_title"],
    );
    let query: Rc<Collect> = Collect::new(join);
    query.interpret_open().expect("no query error");

    // opening closes nothing:
    assert_eq!(leaf_orders.closes.get(), 0);
    assert_eq!(leaf_books.closes.get(), 0);

    // closing the query reaches both leaves exactly once:
    query.interpret_close();
    assert_eq!(leaf_orders.closes.get(), 1);
    assert_eq!(leaf_books.closes.get(), 1);
}

/// A simple hash join opens both inputs, the one it builds its hash table from and the one it probes with, and
/// pushes each order merged with its book, in the order of the orders.
#[test]
fn test_shj_build_and_probe_end_to_end() {
    let (_, orders, books) = create_data();
    let join: Rc<dyn Operator> = Shj::new(
        relation("books", books),
        relation("orders", orders),
        &["title"],
        &["book_title"],
    );

    // each row is (person_name, book_title, title, author, price); the order of Echoes of Dawn has no book:
    let row_of = |person: &str, title: &str, author: &str, price: f64| -> Vec<Scalar> {
        vec![
            text(person),
            text(title),
            text(title),
            text(author),
            float(price),
        ]
    };
    let expected: Vec<Vec<Scalar>> = vec![
        row_of("John", "Echoes of Time", "Marie", 44.09),
        row_of("Jane", "Echoes of Time", "Marie", 44.09),
        row_of("Bob", "Shadows of Dawn", "Alan", 32.99),
        row_of("John", "Shadows of Dawn", "Alan", 32.99),
        row_of("Jane", "Beneath the Stars", "Ted", 78.21),
    ];
    assert_eq!(run(join), expected);
}

/// The relations A and B of the tests of nested joins, joined on `x = y`.
fn a_and_b() -> (Vec<Tuple>, Vec<Tuple>) {
    let a: Vec<Tuple> = vec![
        row(&[("x", int(1)), ("av", text("a1"))]),
        row(&[("x", int(2)), ("av", text("a2"))]),
    ];
    let b: Vec<Tuple> = vec![
        row(&[("y", int(1)), ("bv", text("b1"))]),
        row(&[("y", int(2)), ("bv", text("b2"))]),
    ];
    (a, b)
}

/// A join whose probe input is another join pushes the probe tuple B|A followed by the build tuple C.
#[test]
fn test_compiled_join_over_join_on_the_probe_side() {
    let (a, b) = a_and_b();
    let c: Vec<Tuple> = vec![row(&[("z", int(1)), ("cv", text("c1"))])];

    // C is the build side of the outer join, the join of A and B its probe side:
    let inner: Rc<dyn Operator> = Shj::new(relation("a", a), relation("b", b), &["x"], &["y"]);
    let plan: Rc<dyn Operator> = Shj::new(relation("c", c), inner, &["z"], &["x"]);
    let expected: Vec<Vec<Scalar>> = vec![vec![
        int(1),
        text("b1"),
        int(1),
        text("a1"),
        int(1),
        text("c1"),
    ]];
    assert_eq!(run(plan), expected);
}

/// A join whose build input is another join pushes the probe tuple C followed by the build tuple B|A.
#[test]
fn test_compiled_join_over_join_on_the_build_side() {
    let (a, b) = a_and_b();
    let c: Vec<Tuple> = vec![
        row(&[("k", int(1))]),
        row(&[("k", int(2))]),
        row(&[("k", text("a1"))]),
    ];

    // the join of A and B is the build side of the outer join, C its probe side; only k = "a1" matches:
    let inner: Rc<dyn Operator> = Shj::new(relation("a", a), relation("b", b), &["x"], &["y"]);
    let plan: Rc<dyn Operator> = Shj::new(inner, relation("c", c), &["av"], &["k"]);
    let expected: Vec<Vec<Scalar>> = vec![vec![text("a1"), int(1), text("b1"), int(1), text("a1")]];
    assert_eq!(run(plan), expected);
}

/// The outer join probes with the `w` of the inner join's output for every match of the inner join: B and C share
/// the column `w`, whose value in the output comes from C, the build side; A has two rows that match B, and each of
/// them probes the outer hash table with B's `w = 10`.
#[test]
fn test_compiled_nested_join_probes_with_its_own_tuple() {
    let a: Vec<Tuple> = vec![
        row(&[("x", int(1)), ("av", text("a1"))]),
        row(&[("x", int(1)), ("av", text("a2"))]),
    ];
    let b: Vec<Tuple> = vec![row(&[("y", int(1)), ("w", int(10))])];
    let c: Vec<Tuple> = vec![
        row(&[("z", int(10)), ("w", int(99))]),
        row(&[("z", int(99)), ("w", int(5))]),
    ];

    // C is the build side of the outer join, which probes with the column w:
    let inner: Rc<dyn Operator> = Shj::new(relation("a", a), relation("b", b), &["x"], &["y"]);
    let plan: Rc<dyn Operator> = Shj::new(relation("c", c), inner, &["z"], &["w"]);

    // both rows of B|A join with C's first row only; w = 99 is taken from C:
    let expected: Vec<Vec<Scalar>> = vec![
        vec![int(1), int(99), int(1), text("a1"), int(10)],
        vec![int(1), int(99), int(1), text("a2"), int(10)],
    ];
    assert_eq!(run(plan), expected);
}

/// A join key of two columns joins on both columns.
#[test]
fn test_join_on_a_key_given_as_a_list_of_two_columns() {
    // the second build tuple matches the probe tuple on x only, the first on both x and y:
    let a: Vec<Tuple> = vec![
        row(&[("x", int(1)), ("y", int(1)), ("av", text("a11"))]),
        row(&[("x", int(1)), ("y", int(2)), ("av", text("a12"))]),
    ];
    let b: Vec<Tuple> = vec![row(&[("u", int(1)), ("v", int(1)), ("bv", text("b11"))])];
    let plan: Rc<dyn Operator> =
        Shj::new(relation("a", a), relation("b", b), &["x", "y"], &["u", "v"]);

    // only a11 matches; the row is the probe tuple B followed by the build tuple A:
    let expected: Vec<Vec<Scalar>> = vec![vec![
        int(1),
        int(1),
        text("b11"),
        int(1),
        int(1),
        text("a11"),
    ]];
    assert_eq!(run(plan), expected);
}

/// The dump writes the join condition of a key of one column as `z=x` and that of a key of two columns as the pairs
/// of columns in order, joined by `AND`.
#[test]
fn test_dump_of_joins_on_keys_of_one_and_of_two_columns() {
    let inner: Rc<dyn Operator> = Shj::new(
        relation("a", vec![]),
        relation("b", vec![]),
        &["x", "y"],
        &["u", "v"],
    );
    let plan: Rc<dyn Operator> = Shj::new(relation("c", vec![]), inner, &["z"], &["x"]);
    assert_eq!(
        dump_lines(plan),
        [
            "Collect",
            "  SHJ on `z=x`",
            "    Relation(c)",
            "    SHJ on `x=u AND y=v`",
            "      Relation(a)",
            "      Relation(b)",
        ]
    );
}

/// The customers and orders of the tests of outer joins, with the orders of the customer 9 taken from `orders`.
fn customers_and_orders(orders: &[(i128, i128)]) -> (Vec<Tuple>, Vec<Tuple>) {
    let customers: Vec<Tuple> = vec![
        row(&[("c_id", int(1)), ("c_name", text("Ada"))]),
        row(&[("c_id", int(2)), ("c_name", text("Bob"))]),
    ];
    let orders: Vec<Tuple> = orders
        .iter()
        .map(|(id, customer)| row(&[("o_id", int(*id)), ("o_c", int(*customer))]))
        .collect();
    (customers, orders)
}

/// A left tuple is pushed once per matching right tuple, merged with it, and once with `None` for every right column
/// if nothing matches; right tuples without a partner are dropped.
#[test]
fn test_left_outer_join_keeps_every_left_tuple_and_pads_it_with_none() {
    let (customers, orders) = customers_and_orders(&[(10, 1), (11, 1), (12, 9)]);
    let plan: Rc<dyn Operator> = LeftOuterJ::new(
        relation("c", customers),
        relation("o", orders),
        &["c_id"],
        &["o_c"],
        &["o_id", "o_c"],
    );

    // Ada has two orders, Bob none; the order of customer 9 has no partner:
    let expected: Vec<Vec<Scalar>> = vec![
        vec![int(1), text("Ada"), int(10), int(1)],
        vec![int(1), text("Ada"), int(11), int(1)],
        vec![int(2), text("Bob"), Scalar::None, Scalar::None],
    ];
    assert_eq!(run(plan), expected);
}

/// Without any right tuple, every left tuple is pushed once with `None` for every right attribute.
#[test]
fn test_left_outer_join_over_an_empty_right_input_pads_every_left_tuple() {
    let customers: Vec<Tuple> = vec![row(&[("c_id", int(1))]), row(&[("c_id", int(2))])];
    let plan: Rc<dyn Operator> = LeftOuterJ::new(
        relation("c", customers),
        relation("o", vec![]),
        &["c_id"],
        &["o_c"],
        &["o_id", "o_c"],
    );

    // both customers come with two Nones:
    let expected: Vec<Vec<Scalar>> = vec![
        vec![int(1), Scalar::None, Scalar::None],
        vec![int(2), Scalar::None, Scalar::None],
    ];
    assert_eq!(run(plan), expected);
}

/// Without any left tuple, nothing is pushed, whatever the right input holds.
#[test]
fn test_left_outer_join_over_an_empty_left_input_pushes_nothing() {
    let orders: Vec<Tuple> = vec![row(&[("o_id", int(10)), ("o_c", int(1))])];
    let plan: Rc<dyn Operator> = LeftOuterJ::new(
        relation("c", vec![]),
        relation("o", orders),
        &["c_id"],
        &["o_c"],
        &["o_id", "o_c"],
    );
    assert!(run(plan).is_empty());
}

/// Rows of two columns of a key, `None`, `1` and NaN among their values; `names` are the names of the two columns.
fn key_rows(names: [&str; 2], values: &[(Scalar, Scalar)]) -> Vec<Tuple> {
    values
        .iter()
        .map(|(first, second)| row(&[(names[0], first.clone()), (names[1], second.clone())]))
        .collect()
}

/// The right relation of the tests of `None` in a key: `(None, 1)`, `(1, None)`, `(1, 1)` and `(NaN, 2)`.
fn right_with_none() -> Vec<Tuple> {
    key_rows(
        ["rx", "ry"],
        &[
            (Scalar::None, int(1)),
            (int(1), Scalar::None),
            (int(1), int(1)),
            (float(f64::NAN), int(2)),
        ],
    )
}

/// `None` in a key matches nothing, not even `None`, as NULL in DuckDB: a right tuple with `None` in a key column is
/// never joined, and a left tuple with `None` in its key is padded. NaN matches NaN.
#[test]
fn test_left_outer_join_matches_no_none_key() {
    let left: Vec<Tuple> = key_rows(
        ["ax", "ay"],
        &[
            (Scalar::None, int(1)),
            (int(1), Scalar::None),
            (int(1), int(1)),
            (float(f64::NAN), int(2)),
        ],
    );
    let plan: Rc<dyn Operator> = LeftOuterJ::new(
        relation("a", left),
        relation("r", right_with_none()),
        &["ax", "ay"],
        &["rx", "ry"],
        &["rx", "ry"],
    );

    // only (1, 1) and (NaN, 2) match; the tuples with None are padded (a Scalar NaN equals a NaN):
    let expected: Vec<Vec<Scalar>> = vec![
        vec![Scalar::None, int(1), Scalar::None, Scalar::None],
        vec![int(1), Scalar::None, Scalar::None, Scalar::None],
        vec![int(1), int(1), int(1), int(1)],
        vec![float(f64::NAN), int(2), float(f64::NAN), int(2)],
    ];
    assert_eq!(run(plan), expected);
}

/// A second left outer join whose key reads a column padded by the first finds no match there and pads again; its
/// key of two columns reads both earlier inputs.
#[test]
fn test_left_outer_join_over_a_padded_row_and_a_key_of_two_columns() {
    let a: Vec<Tuple> = vec![
        row(&[("a_id", int(1)), ("a_k", int(5))]),
        row(&[("a_id", int(2)), ("a_k", int(6))]),
    ];
    let r: Vec<Tuple> = vec![row(&[("r_a", int(1)), ("r_k", int(7))])];
    let s: Vec<Tuple> = vec![
        row(&[("s_k", int(5)), ("s_r", int(7)), ("s_v", text("x"))]),
        row(&[("s_k", int(6)), ("s_r", int(7)), ("s_v", text("y"))]),
    ];

    // (a LEFT OUTER JOIN r ON a_id = r_a) LEFT OUTER JOIN s ON (a_k, r_k) = (s_k, s_r):
    let first: Rc<dyn Operator> = LeftOuterJ::new(
        relation("a", a),
        relation("r", r),
        &["a_id"],
        &["r_a"],
        &["r_a", "r_k"],
    );
    let plan: Rc<dyn Operator> = LeftOuterJ::new(
        first,
        relation("s", s),
        &["a_k", "r_k"],
        &["s_k", "s_r"],
        &["s_k", "s_r", "s_v"],
    );

    // a_id 1 matches r and then s on (5, 7); a_id 2 has no r, so r_k is None and s finds no match:
    let expected: Vec<Vec<Scalar>> = vec![
        vec![int(1), int(5), int(1), int(7), int(5), int(7), text("x")],
        vec![
            int(2),
            int(6),
            Scalar::None,
            Scalar::None,
            Scalar::None,
            Scalar::None,
            Scalar::None,
        ],
    ];
    assert_eq!(run(plan), expected);
}

/// The key columns of the right side must be right attributes, the keys must have the same length, the right
/// attributes are distinct, and the dump writes the condition with the left (kept) input first.
#[test]
fn test_left_outer_join_checks_its_keys_and_dumps_its_condition() {
    // a right key column that is no right attribute, keys of different lengths, a repeated right attribute:
    let join = |left_attr: &[&str], right_attributes: &[&str]| -> Rc<LeftOuterJ> {
        LeftOuterJ::new(
            relation("a", vec![]),
            relation("b", vec![]),
            left_attr,
            &["y"],
            right_attributes,
        )
    };
    assert_panics_with("is not one of the right attributes", || {
        join(&["x"], &["z"])
    });
    assert_panics_with("same number", || join(&["x", "w"], &["y"]));
    assert_panics_with("occurs twice", || join(&["x"], &["y", "y"]));

    // the dump of a valid join:
    assert_eq!(
        dump_lines(join(&["x"], &["y"])),
        [
            "Collect",
            "  LeftOuterJ on `x=y`",
            "    Relation(a)",
            "    Relation(b)"
        ]
    );
}

/// A full outer join pushes what a left outer join pushes and, after the left input, every right tuple without a
/// partner once, with `None` for every left column; on either side an input may be empty.
#[test]
fn test_full_outer_join_keeps_the_tuples_without_a_match_of_both_sides() {
    let (customers, orders) = customers_and_orders(&[(10, 1), (11, 1), (12, 9), (13, 9)]);
    let data = |name: &str| -> Vec<Tuple> {
        match name {
            "c" => customers.clone(),
            "o" => orders.clone(),
            _ => vec![],
        }
    };
    let none: Scalar = Scalar::None;

    // Ada has two orders, Bob none; the two orders of customer 9 have no partner; one empty input pads the other:
    let cases: Vec<(&str, &str, Vec<Vec<Scalar>>)> = vec![
        (
            "c",
            "o",
            vec![
                vec![int(1), text("Ada"), int(10), int(1)],
                vec![int(1), text("Ada"), int(11), int(1)],
                vec![int(2), text("Bob"), none.clone(), none.clone()],
                vec![none.clone(), none.clone(), int(12), int(9)],
                vec![none.clone(), none.clone(), int(13), int(9)],
            ],
        ),
        (
            "c",
            "empty",
            vec![
                vec![int(1), text("Ada"), none.clone(), none.clone()],
                vec![int(2), text("Bob"), none.clone(), none.clone()],
            ],
        ),
        (
            "empty",
            "o",
            vec![
                vec![none.clone(), none.clone(), int(10), int(1)],
                vec![none.clone(), none.clone(), int(11), int(1)],
                vec![none.clone(), none.clone(), int(12), int(9)],
                vec![none.clone(), none.clone(), int(13), int(9)],
            ],
        ),
        ("empty", "empty", vec![]),
    ];

    // each case in the order of Python's interpreter:
    for (left, right, expected) in cases {
        let plan: Rc<dyn Operator> = FullOuterJ::new(
            relation(left, data(left)),
            relation(right, data(right)),
            &["c_id"],
            &["o_c"],
            &["c_id", "c_name"],
            &["o_id", "o_c"],
        );
        assert_eq!(run(plan), expected, "{left} FULL OUTER JOIN {right}");
    }
}

/// `None` in a key matches nothing, not even `None`: a left tuple with `None` in its key is pushed with `None` for
/// the right columns, a right tuple with `None` in its key once with `None` for the left columns. NaN matches NaN.
/// The right tuples without a match come last: first those with `None` in a key, then the others.
#[test]
fn test_full_outer_join_matches_no_none_key_and_keeps_both_tuples() {
    let left: Vec<Tuple> = key_rows(
        ["ax", "ay"],
        &[
            (Scalar::None, int(1)),
            (int(1), int(1)),
            (float(f64::NAN), int(2)),
        ],
    );
    let plan: Rc<dyn Operator> = FullOuterJ::new(
        relation("a", left),
        relation("r", right_with_none()),
        &["ax", "ay"],
        &["rx", "ry"],
        &["ax", "ay"],
        &["rx", "ry"],
    );

    // (1, 1) and (NaN, 2) match; each tuple with None comes once, padded, also (None, 1) on both sides:
    let none: Scalar = Scalar::None;
    let expected: Vec<Vec<Scalar>> = vec![
        vec![none.clone(), int(1), none.clone(), none.clone()],
        vec![int(1), int(1), int(1), int(1)],
        vec![float(f64::NAN), int(2), float(f64::NAN), int(2)],
        vec![none.clone(), none.clone(), none.clone(), int(1)],
        vec![none.clone(), none.clone(), int(1), none.clone()],
    ];
    assert_eq!(run(plan), expected);
}

/// A full outer join as the left input of a left outer join: the padded right tuples of the inner join probe the
/// outer one, too.
#[test]
fn test_full_outer_join_nested_in_a_left_outer_join_names_its_variables_apart() {
    let a: Vec<Tuple> = vec![row(&[("a_id", int(1))]), row(&[("a_id", int(2))])];
    let r: Vec<Tuple> = vec![
        row(&[("r_a", int(1)), ("r_k", int(5))]),
        row(&[("r_a", int(3)), ("r_k", int(6))]),
    ];
    let s: Vec<Tuple> = vec![row(&[("s_k", int(6)), ("s_v", text("x"))])];

    // (a FULL OUTER JOIN r ON a_id = r_a) LEFT OUTER JOIN s ON r_k = s_k:
    let full: Rc<dyn Operator> = FullOuterJ::new(
        relation("a", a),
        relation("r", r),
        &["a_id"],
        &["r_a"],
        &["a_id"],
        &["r_a", "r_k"],
    );
    let plan: Rc<dyn Operator> =
        LeftOuterJ::new(full, relation("s", s), &["r_k"], &["s_k"], &["s_k", "s_v"]);

    // only the unmatched r tuple (3, 6), padded on the left, finds a partner in s:
    let none: Scalar = Scalar::None;
    let expected: Vec<Vec<Scalar>> = vec![
        vec![int(1), int(1), int(5), none.clone(), none.clone()],
        vec![
            int(2),
            none.clone(),
            none.clone(),
            none.clone(),
            none.clone(),
        ],
        vec![none.clone(), int(3), int(6), int(6), text("x")],
    ];
    assert_eq!(run(plan), expected);
}

/// The key columns of each side must be attributes of that side, the attributes of a side are distinct and those of
/// the two sides are disjoint, and the dump writes the condition.
#[test]
fn test_full_outer_join_checks_its_attributes_and_dumps_its_condition() {
    let join = |left_attributes: &[&str]| -> Rc<FullOuterJ> {
        FullOuterJ::new(
            relation("a", vec![]),
            relation("b", vec![]),
            &["x"],
            &["y"],
            left_attributes,
            &["y"],
        )
    };

    // a left key column that is no left attribute, a repeated left attribute, an attribute of both sides:
    assert_panics_with("is not one of the left attributes", || join(&["z"]));
    assert_panics_with("occurs twice", || join(&["x", "x"]));
    assert_panics_with("overlap", || join(&["x", "y"]));

    // the dump of a valid join:
    assert_eq!(
        dump_lines(join(&["x"])),
        [
            "Collect",
            "  FullOuterJ on `x=y`",
            "    Relation(a)",
            "    Relation(b)"
        ]
    );
}

/// A semi-join (`semi`) or an anti-join over `left` and `right` on the keys `left_attr` and `right_attr`, with the
/// residual `residual` if any.
fn semi_or_anti(
    semi: bool,
    left: Rc<dyn Operator>,
    right: Rc<dyn Operator>,
    left_attr: &[&str],
    right_attr: &[&str],
    residual: Option<Predicate>,
) -> Rc<dyn Operator> {
    if semi {
        SemiJ::new(left, right, left_attr, right_attr, residual)
    } else {
        AntiJ::new(left, right, left_attr, right_attr, residual)
    }
}

/// The values of the third column of each row, and whether every row has three columns.
fn third_values(rows: &[Vec<Scalar>]) -> (Vec<Scalar>, bool) {
    let values: Vec<Scalar> = rows.iter().map(|row| row[2].clone()).collect();
    (values, rows.iter().all(|row| row.len() == 3))
}

/// A semi-join pushes each left tuple with a match once and unchanged, however many right tuples match, and an
/// anti-join each left tuple without a match, on keys of one and of two columns, in the order of the left input;
/// either side may be empty.
#[test]
fn test_semi_and_anti_join_on_keys_of_one_and_of_two_columns() {
    // two key columns per side, the left ones with quotes and a backslash in their names:
    let left_keys: [&str; 2] = ["it's", "a \"b\\n\""];
    let a: Vec<Tuple> = [(1, 1, "a11"), (1, 2, "a12"), (2, 2, "a22")]
        .iter()
        .map(|(first, second, av)| {
            row(&[
                (left_keys[0], int(*first)),
                (left_keys[1], int(*second)),
                ("av", text(av)),
            ])
        })
        .collect();

    // (1, 2) twice, (1, 3) once; no tuple of b matches a22 on the first column:
    let b: Vec<Tuple> = [(1, 2), (1, 2), (1, 3)]
        .iter()
        .map(|(u, v)| row(&[("u", int(*u)), ("v", int(*v))]))
        .collect();
    let data = |name: &str| -> Vec<Tuple> {
        match name {
            "a" => a.clone(),
            "b" => b.clone(),
            _ => vec![],
        }
    };

    // per case: semi-join or not, its keys, the left and the right relation and the values av it pushes:
    /// A case: semi-join or not, the left and the right key, the left and the right relation, the values av.
    type Case<'a> = (
        bool,
        &'a [&'a str],
        &'a [&'a str],
        &'a str,
        &'a str,
        &'a [&'a str],
    );
    let cases: Vec<Case> = vec![
        (true, &left_keys[..1], &["u"], "a", "b", &["a11", "a12"]),
        (false, &left_keys[..1], &["u"], "a", "b", &["a22"]),
        (true, &left_keys, &["u", "v"], "a", "b", &["a12"]),
        (false, &left_keys, &["u", "v"], "a", "b", &["a11", "a22"]),
        (true, &left_keys[..1], &["u"], "a", "empty", &[]),
        (
            false,
            &left_keys[..1],
            &["u"],
            "a",
            "empty",
            &["a11", "a12", "a22"],
        ),
        (true, &["u"], &left_keys[..1], "empty", "a", &[]),
        (false, &["u"], &left_keys[..1], "empty", "a", &[]),
    ];

    // each join pushes the left tuples, unchanged and in their order:
    for (semi, left_key, right_key, left, right, values) in cases {
        let plan: Rc<dyn Operator> = semi_or_anti(
            semi,
            relation(left, data(left)),
            relation(right, data(right)),
            left_key,
            right_key,
            None,
        );
        let expected: Vec<Scalar> = values.iter().map(|value| text(value)).collect();
        let label: String = format!("semi={semi} key={left_key:?} left={left} right={right}");
        assert_eq!(third_values(&run(plan)), (expected, true), "{label}");
    }
}

/// Rows of one column `name` with the integers `values`.
fn ints(name: &str, values: impl IntoIterator<Item = i128>) -> Vec<Tuple> {
    values
        .into_iter()
        .map(|value| row(&[(name, int(value))]))
        .collect()
}

/// A semi-join whose left side is an anti-join and whose right side is a semi-join keeps the tuples of A that are
/// not in B and are in C semi-joined with D.
#[test]
fn test_semi_and_anti_joins_nested_in_each_other() {
    // semi(anti(A, B), semi(C, D)):
    let anti: Rc<dyn Operator> = AntiJ::new(
        relation("a", ints("x", 0..6)),
        relation("b", ints("y", [0, 1])),
        &["x"],
        &["y"],
        None,
    );
    let semi: Rc<dyn Operator> = SemiJ::new(
        relation("c", ints("z", [2, 3, 4])),
        relation("d", ints("w", [3, 4, 5])),
        &["z"],
        &["w"],
        None,
    );
    let plan: Rc<dyn Operator> = SemiJ::new(anti, semi, &["x"], &["z"], None);

    // A without 0 and 1 (anti-join with B), restricted to 3 and 4 (C semi-joined with D):
    assert_eq!(run(plan), vec![vec![int(3)], vec![int(4)]]);
}

/// The dump writes a semi-join and an anti-join with the pairs of their key columns, the left child first.
#[test]
fn test_dump_of_semi_and_anti_joins() {
    let semi: Rc<dyn Operator> = SemiJ::new(
        relation("a", vec![]),
        relation("b", vec![]),
        &["x"],
        &["u"],
        None,
    );
    let plan: Rc<dyn Operator> =
        AntiJ::new(semi, relation("c", vec![]), &["x", "y"], &["v", "w"], None);
    assert_eq!(
        dump_lines(plan),
        [
            "Collect",
            "  AntiJ on `x=v AND y=w`",
            "    SemiJ on `x=u`",
            "      Relation(a)",
            "      Relation(b)",
            "    Relation(c)",
        ]
    );
}

/// With a residual, a left tuple matches only a right tuple of equal key for which the residual on their merge is
/// true: the semi-join pushes it once if one does, the anti-join if none does; a residual that reads only the left
/// tuple decides for every right tuple of equal key alike.
#[test]
fn test_semi_and_anti_joins_with_a_residual() {
    // key k, the left value s, the right value t:
    let a: Vec<Tuple> = [(1, 10, "a1"), (2, 20, "a2"), (3, 30, "a3"), (4, 40, "a4")]
        .iter()
        .map(|(k, s, av)| row(&[("k", int(*k)), ("s", int(*s)), ("av", text(av))]))
        .collect();

    // k = 1: one right tuple with t = s, one with t <> s; k = 2: only t = s, twice; k = 3: only t <> s; no 4:
    let b: Vec<Tuple> = [(1, 10), (1, 11), (2, 20), (2, 20), (3, 31)]
        .iter()
        .map(|(k2, t)| row(&[("k2", int(*k2)), ("t", int(*t))]))
        .collect();

    // per case: semi-join or not, its residual and the values av of the left tuples it pushes:
    let cases: Vec<(bool, Predicate, Vec<&str>)> = vec![
        (true, Predicate::ne(col("s"), col("t")), vec!["a1", "a3"]),
        (false, Predicate::ne(col("s"), col("t")), vec!["a2", "a4"]),
        // an OR over both tuples and a Decimal constant:
        (
            true,
            Predicate::or(vec![
                Predicate::lt(col("t"), col("s")),
                Predicate::gt(col("t"), Decimal::new(305, 1)),
            ]),
            vec!["a3"],
        ),
        // a residual over the left tuple only: true for a3 and a4, but a4 has no right tuple of equal key:
        (true, Predicate::gt(col("s"), 25), vec!["a3"]),
        (false, Predicate::gt(col("s"), 25), vec!["a1", "a2", "a4"]),
    ];

    // each join pushes the left tuples, unchanged and in their order:
    for (semi, residual, values) in cases {
        let label: String = format!("semi={semi} residual={residual}");
        let plan: Rc<dyn Operator> = semi_or_anti(
            semi,
            relation("a", a.clone()),
            relation("b", b.clone()),
            &["k"],
            &["k2"],
            Some(residual),
        );
        let expected: Vec<Scalar> = values.iter().map(|value| text(value)).collect();
        assert_eq!(third_values(&run(plan)), (expected, true), "{label}");
    }
}

/// An anti-join with a residual whose left side is a semi-join with a residual pushes the left tuples of the
/// semi-join, not a merge, to its parent.
#[test]
fn test_semi_joins_with_residuals_nested_in_each_other() {
    let a: Vec<Tuple> = (0..6)
        .map(|x| row(&[("x", int(x)), ("s", int(x % 2))]))
        .collect();
    let b: Vec<Tuple> = (0..6)
        .map(|y| row(&[("y", int(y)), ("t", int(0))]))
        .collect();
    let c: Vec<Tuple> = vec![
        row(&[("z", int(1)), ("u", int(1))]),
        row(&[("z", int(5)), ("u", int(0))]),
    ];

    // anti(semi(A, B), C):
    let semi: Rc<dyn Operator> = SemiJ::new(
        relation("a", a),
        relation("b", b),
        &["x"],
        &["y"],
        Some(Predicate::ne(col("s"), col("t"))),
    );
    let plan: Rc<dyn Operator> = AntiJ::new(
        semi,
        relation("c", c),
        &["x"],
        &["z"],
        Some(Predicate::ne(col("s"), col("u"))),
    );

    // A with an odd s (semi-join with B, whose t is 0), without 5, whose s differs from u of C; 1 stays, as its s
    // equals u, and 3 has no z in C:
    assert_eq!(run(plan), vec![vec![int(1), int(1)], vec![int(3), int(1)]]);
}

/// The dump writes the residual after the pairs of the key columns.
#[test]
fn test_dump_of_a_semi_join_with_a_residual() {
    let plan: Rc<dyn Operator> = SemiJ::new(
        relation("a", vec![]),
        relation("b", vec![]),
        &["x"],
        &["u"],
        Some(Predicate::ne(col("y"), col("v"))),
    );
    assert_eq!(dump_lines(plan)[1], "  SemiJ on `x=u AND y <> v`");
}

/// A semi-join and an anti-join refuse keys as the hash join does: no column, or different numbers of columns.
#[test]
fn test_semi_and_anti_joins_check_their_keys() {
    for semi in [true, false] {
        // a left key without a column:
        assert_panics_with("has no column", || {
            semi_or_anti(
                semi,
                relation("a", vec![]),
                relation("b", vec![]),
                &[],
                &["u"],
                None,
            )
        });

        // keys of two and of one column:
        assert_panics_with("same number", || {
            semi_or_anti(
                semi,
                relation("a", vec![]),
                relation("b", vec![]),
                &["x", "y"],
                &["u"],
                None,
            )
        });
    }
}

/// A projection pushes tuples with only the given attributes, in the given order, and keeps duplicate output rows.
#[test]
fn test_project_keeps_the_given_attributes_in_the_given_order() {
    let books: Vec<Tuple> = [
        ("Emma", "Austen", 8),
        ("Ubik", "Dick", 10),
        ("Emma", "Austen", 9),
    ]
    .iter()
    .map(|(title, author, price)| {
        row(&[
            ("title", text(title)),
            ("author", text(author)),
            ("price", int(*price)),
        ])
    })
    .collect();

    // keep author before title, drop price:
    let plan: Rc<dyn Operator> = Project::new(relation("books", books), &["author", "title"]);

    // the first and the last book differ only in price, so their projections are kept twice:
    let expected: Vec<Vec<Scalar>> = vec![
        vec![text("Austen"), text("Emma")],
        vec![text("Dick"), text("Ubik")],
        vec![text("Austen"), text("Emma")],
    ];
    assert_eq!(run(plan), expected);
}

/// A projection over a filter keeps only the tuples the filter lets through and only the projected attributes.
#[test]
fn test_project_over_filter() {
    // keep the books costing more than 10, then only their price and title:
    let expensive: Rc<dyn Operator> =
        Filter::new(relation("books", books()), Predicate::gt(col("price"), 10));
    let plan: Rc<dyn Operator> = Project::new(expensive, &["price", "title"]);

    // Emma (8) and Ubik (10) are filtered out; the input order is kept:
    let expected: Vec<Vec<Scalar>> = vec![
        vec![int(12), text("Dune")],
        vec![int(15), text("Persuasion")],
    ];
    assert_eq!(run(plan), expected);
}

/// A projection panics when the tuples lack one of the given attributes (Python: `KeyError`).
#[test]
fn test_project_of_a_missing_attribute_raises_key_error() {
    let plan: Rc<dyn Operator> = Project::new(relation("books", books()), &["title", "isbn"]);
    assert_panics_with("isbn", || run(plan));
}

/// Closing an interpreted plan with a projection closes the leaf below it exactly once.
#[test]
fn test_interpret_close_of_project_closes_the_leaf() {
    let leaf: Rc<CountingLeaf> = CountingLeaf::new("books", books());
    let plan: Rc<Collect> = Collect::new(Project::new(leaf.clone(), &["title"]));
    plan.interpret_open().expect("no query error");

    // closing the plan reaches the leaf exactly once:
    plan.interpret_close();
    assert_eq!(leaf.closes.get(), 1);
}
