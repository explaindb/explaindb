// Code generated for the Rust port (no Python source). DO NOT EDIT.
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

//! Rust-only tests of the module `operators`: what the port adds to Python's operators, i.e. a `QueryError` that a
//! plan returns to its root, the panic of a table scan whose store refuses the read, and plans opened twice; and what
//! the port keeps in its own way: the first-seen values of a group (Python: the keys of a dict) and the order of
//! numbers of different types in a sort (Python: `<`).
//!
//! The expected rows and messages are those of Python's interpreter for the same plans
//! (`system/query_processing/operators.py`).

use std::cell::RefCell;
use std::rc::{Rc, Weak};

use explaindb::interfaces::query_processing::operators::{Operator, indent_};
use explaindb::query_processing::arithmetic::QueryError;
use explaindb::query_processing::expressions::{AggregateFunction, Tuple, Value};
use explaindb::query_processing::operators::{
    Aggregate, Collect, GroupBy, Map, Relation, Shj, Sort, SortKey, TableScan,
};
use explaindb::query_processing::predicates::Decimal;
use explaindb::stores::mvcc::{TransactionalKeyValueStore, TransactionalStore};
use explaindb::{KeyPart, Scalar, object_id};

/// Builds a tuple from its columns, in order.
fn row(cells: &[(&str, Scalar)]) -> Tuple {
    cells
        .iter()
        .map(|(name, value)| (name.to_string(), value.clone()))
        .collect()
}

/// The plan `map(big = p * 10000000000)(SHJ on k=k (b, a))` with a DECIMAL constant: the build side `b` has one
/// tuple with `k = 1`, the probe side `a` the tuples `p = 2.00` and `p = 999…9` (30 nines), both with `k = 1`; the
/// product of the second needs more than 38 digits.
fn overflowing_plan() -> Rc<Collect> {
    let build: Vec<Tuple> = vec![row(&[("k", Scalar::Int(1)), ("x", Scalar::Int(7))])];
    let probe: Vec<Tuple> = vec![
        row(&[
            ("k", Scalar::Int(1)),
            ("p", Scalar::Decimal(Decimal::new(200, 2))),
        ]),
        row(&[
            ("k", Scalar::Int(1)),
            ("p", Scalar::Decimal(Decimal::new(10i128.pow(30) - 1, 0))),
        ]),
    ];
    let join: Rc<Shj> = Shj::new(
        Relation::new("b", build),
        Relation::new("a", probe),
        &["k"],
        &["k"],
    );
    let factor: Value = Value::constant(Decimal::new(10i128.pow(10), 0));
    Collect::new(Map::new(
        join,
        [("big", Value::mul(Value::column("p"), factor))],
    ))
}

/// A `QueryError` of an expression in a map above a join is returned by `interpret_open` of the root, with Python's
/// message; `Collect` keeps the rows pushed before the error, and opening the plan again gives the same.
#[test]
fn test_query_error_under_a_join_is_returned_to_the_root() {
    let plan: Rc<Collect> = overflowing_plan();
    let expected_error: QueryError = QueryError::new(
        "999999999999999999999999999999 * 10000000000 needs more than 38 digits, as DuckDB's DECIMAL",
    );
    let expected_rows: Vec<Vec<Scalar>> = vec![vec![
        Scalar::Int(1),
        Scalar::Decimal(Decimal::new(200, 2)),
        Scalar::Int(7),
        Scalar::Decimal(Decimal::new(2_000_000_000_000, 2)),
    ]];

    // each run returns the error, after the row of the first probe tuple:
    for _ in 0..2 {
        assert_eq!(plan.interpret_open(), Err(expected_error.clone()));
        assert_eq!(plan.result(), expected_rows);
        plan.interpret_close();
    }
}

/// A table scan in a transaction that has committed panics with the error of the store, as the caller must keep the
/// transaction open.
#[test]
#[should_panic(expected = "a table scan cannot read: transaction 1 committed already")]
fn test_table_scan_in_a_committed_transaction_panics() {
    // begin and commit a transaction:
    let mut store: TransactionalKeyValueStore<Tuple> = TransactionalKeyValueStore::new();
    let ta_id: u64 = store.begin_transaction().unwrap();
    store.commit_transaction(ta_id).unwrap();

    // a scan in that transaction cannot read:
    let shared: Rc<RefCell<TransactionalKeyValueStore<Tuple>>> = Rc::new(RefCell::new(store));
    let plan: Rc<Collect> = Collect::new(TableScan::new(shared, "shop", "orders", ta_id, None));
    let _ = plan.interpret_open();
}

/// A sink that keeps every row pushed to it as the tuple it is, to check the column names of a scan.
struct RowRecorder {
    /// The operator whose rows are kept.
    child: Rc<dyn Operator>,
    /// The rows of the last run.
    rows: RefCell<Vec<Tuple>>,
}

impl Operator for RowRecorder {
    /// See [`Operator::set_parent`]: a sink pushes nothing, so it keeps no parent.
    fn set_parent(&self, _parent: Weak<dyn Operator>) {}

    /// See [`Operator::interpret_open`]: forgets the rows of a former run and opens the child.
    fn interpret_open(&self) -> Result<(), QueryError> {
        self.rows.borrow_mut().clear();
        self.child.interpret_open()
    }

    /// See [`Operator::interpret_next`]: keeps the row.
    fn interpret_next(&self, tup: &Tuple) -> Result<(), QueryError> {
        self.rows.borrow_mut().push(tup.clone());
        Ok(())
    }

    /// See [`Operator::interpret_close`]: closes the child.
    fn interpret_close(&self) {
        self.child.interpret_close();
    }

    /// See [`Operator::write_dump`].
    fn write_dump(&self, indent: usize, out: &mut String) {
        out.push_str(&format!("{}RowRecorder\n", indent_(indent)));
        self.child.write_dump(indent + 2, out);
    }
}

/// A scan with a relation keys every column of every row by the relation, in the order of the stored row, also when
/// the rows of a table have different columns: other names, another order, fewer or more columns, none at all.
#[test]
fn test_a_scan_with_a_relation_qualifies_rows_of_different_columns() {
    let shapes: Vec<Vec<&str>> = vec![
        vec!["id", "a", "b"],
        vec!["id", "a", "b"],
        vec!["id", "b", "a"],
        vec!["id", "a"],
        vec!["id", "a", "b", "c"],
        vec![],
        vec!["x"],
        vec!["id", "a", "b"],
    ];

    // write one row of each shape under the keys 1 to 8, in an open transaction:
    let mut store: TransactionalKeyValueStore<Tuple> = TransactionalKeyValueStore::new();
    let ta_id: u64 = store.begin_transaction().unwrap();
    for (key, names) in shapes.iter().enumerate() {
        let tup: Tuple = names
            .iter()
            .map(|name| (name.to_string(), Scalar::Int(key as i128)))
            .collect();
        let id: String = object_id("shop", "t", &[KeyPart::Int(key as i64 + 1)]).unwrap();
        store.insert_object(&id, tup, ta_id).unwrap();
    }

    // scan the table with the relation r and keep the rows as tuples, twice:
    let shared: Rc<RefCell<TransactionalKeyValueStore<Tuple>>> = Rc::new(RefCell::new(store));
    let recorder: Rc<RowRecorder> = Rc::new(RowRecorder {
        child: TableScan::new(shared, "shop", "t", ta_id, Some("r")),
        rows: RefCell::new(Vec::new()),
    });
    recorder
        .child
        .set_parent(Rc::downgrade(&recorder) as Weak<dyn Operator>);
    for _ in 0..2 {
        recorder.interpret_open().expect("no query error");
        recorder.interpret_close();

        // every row has the names of its own shape, qualified, in order:
        let keys: Vec<Vec<String>> = recorder
            .rows
            .borrow()
            .iter()
            .map(|tup| tup.keys().cloned().collect())
            .collect();
        let expected: Vec<Vec<String>> = shapes
            .iter()
            .map(|names| names.iter().map(|name| format!("r.{name}")).collect())
            .collect();
        assert_eq!(keys, expected);
    }
}

/// A join plan opened twice gives the same rows: each run starts with an empty hash table and an empty result.
#[test]
fn test_join_plan_opened_twice_gives_the_same_rows() {
    let build: Vec<Tuple> = vec![
        row(&[("c_id", Scalar::Int(1)), ("c_name", Scalar::from("Ada"))]),
        row(&[("c_id", Scalar::Int(2)), ("c_name", Scalar::from("Bob"))]),
    ];
    let probe: Vec<Tuple> = vec![
        row(&[("o_id", Scalar::Int(10)), ("o_c_id", Scalar::Int(2))]),
        row(&[("o_id", Scalar::Int(11)), ("o_c_id", Scalar::Int(1))]),
        row(&[("o_id", Scalar::Int(12)), ("o_c_id", Scalar::Int(2))]),
    ];
    let plan: Rc<Collect> = Collect::new(Shj::new(
        Relation::new("customer", build),
        Relation::new("orders", probe),
        &["c_id"],
        &["o_c_id"],
    ));
    let expected: Vec<Vec<Scalar>> = vec![
        vec![
            Scalar::Int(10),
            Scalar::Int(2),
            Scalar::Int(2),
            Scalar::from("Bob"),
        ],
        vec![
            Scalar::Int(11),
            Scalar::Int(1),
            Scalar::Int(1),
            Scalar::from("Ada"),
        ],
        vec![
            Scalar::Int(12),
            Scalar::Int(2),
            Scalar::Int(2),
            Scalar::from("Bob"),
        ],
    ];

    // two runs of the same plan give the same rows, in the order of the probe side:
    for _ in 0..2 {
        plan.interpret_open().unwrap();
        plan.interpret_close();
        assert_eq!(plan.result(), expected);
    }
}

/// A decimal `coefficient / 10^scale`.
fn dec(coefficient: i128, scale: u32) -> Scalar {
    Scalar::Decimal(Decimal::new(coefficient, scale))
}

/// Values that Python's dict finds equal form one group, which pushes the key as its first tuple has it, e.g. the
/// decimal `10.00` with its scale; a distinct sum adds the values as first seen, `1.0` and `2` to `3.0`.
#[test]
fn test_a_group_keeps_the_values_it_first_saw() {
    // the key 10 as the decimals 10.00 and 10.0, the integer 10 and the float 10.0; the values 1 three times and 2:
    let rows: Vec<Tuple> = vec![
        row(&[("k", dec(1000, 2)), ("v", dec(10, 1))]),
        row(&[("k", Scalar::Int(10)), ("v", Scalar::Int(1))]),
        row(&[("k", Scalar::Float(10.0)), ("v", dec(100, 2))]),
        row(&[("k", dec(100, 1)), ("v", Scalar::Int(2))]),
    ];
    let aggregates: Vec<Aggregate> = vec![
        Aggregate::new(AggregateFunction::Count, None, "n", false),
        Aggregate::new(AggregateFunction::Sum, Some("v"), "s", true),
        Aggregate::new(AggregateFunction::Min, Some("v"), "m", false),
    ];
    let plan: Rc<Collect> =
        Collect::new(GroupBy::new(Relation::new("t", rows), &["k"], aggregates));
    plan.interpret_open().expect("no query error");

    // one group, as Python's interpreter gives it: (Decimal('10.00'), 4, Decimal('3.0'), Decimal('1.0')):
    let expected: Vec<Scalar> = vec![dec(1000, 2), Scalar::Int(4), dec(30, 1), dec(10, 1)];
    assert_eq!(plan.result(), vec![expected]);
}

/// A sort orders numbers of different types by their exact values, as Python's `<`: the float 2^53 before the
/// integer 2^53 + 1, which it would equal as a float; equal values (`-0.0` and `0`, `1` and `1.00`) keep their order.
#[test]
fn test_a_sort_orders_numbers_of_different_types_exactly() {
    let two_53: i128 = 1 << 53;
    let values: Vec<Scalar> = vec![
        Scalar::Int(1),
        dec(5, 1),
        Scalar::Float(0.75),
        Scalar::Int(two_53 + 1),
        Scalar::Float(two_53 as f64),
        dec(100, 2),
        Scalar::Float(-0.0),
        Scalar::Int(0),
    ];
    let rows: Vec<Tuple> = values
        .into_iter()
        .enumerate()
        .map(|(i, x)| row(&[("i", Scalar::Int(i as i128)), ("x", x)]))
        .collect();

    // the orders of Python's interpreter, ascending and descending:
    for (descending, order) in [
        (false, [6, 7, 1, 2, 0, 5, 4, 3]),
        (true, [3, 4, 0, 5, 2, 1, 6, 7]),
    ] {
        let plan: Rc<Collect> = Collect::new(Sort::new(
            Relation::new("t", rows.clone()),
            vec![SortKey::new("x", descending)],
        ));
        plan.interpret_open().expect("no query error");
        let positions: Vec<Scalar> = plan
            .result()
            .into_iter()
            .map(|values| values[0].clone())
            .collect();
        let expected: Vec<Scalar> = order.iter().map(|i| Scalar::Int(*i)).collect();
        assert_eq!(positions, expected, "descending {descending}");
    }
}

/// A sort of a single tuple that lacks the attribute of its key panics, as Python's sort raises a `KeyError`
/// although it compares nothing.
#[test]
#[should_panic(expected = "the row has no column \"b\"")]
fn test_a_sort_of_one_tuple_without_the_key_column_panics() {
    let plan: Rc<Collect> = Collect::new(Sort::new(
        Relation::new("t", vec![row(&[("a", Scalar::Int(1))])]),
        vec![SortKey::new("b", false)],
    ));
    let _ = plan.interpret_open();
}

/// A `QueryError` of the final sum of a grouping is returned by `interpret_open` of the root through a sort above
/// it, with Python's message; the sort pushes nothing.
#[test]
fn test_query_error_of_a_grouping_is_returned_through_a_sort() {
    let six: Scalar = dec(6 * 10i128.pow(37), 0);
    let rows: Vec<Tuple> = vec![row(&[("v", six.clone())]), row(&[("v", six)])];
    let grouped: Rc<GroupBy> = GroupBy::new(
        Relation::new("t", rows),
        &[],
        vec![Aggregate::new(
            AggregateFunction::Sum,
            Some("v"),
            "s",
            false,
        )],
    );
    let plan: Rc<Collect> = Collect::new(Sort::new(grouped, vec![SortKey::new("s", false)]));

    // the error is Python's ValueError, and no row reaches the root:
    let expected_error: QueryError = QueryError::new(
        "the sum 120000000000000000000000000000000000000 needs more than 38 digits, as DuckDB's DECIMAL",
    );
    assert_eq!(plan.interpret_open(), Err(expected_error));
    assert!(plan.result().is_empty());
}
