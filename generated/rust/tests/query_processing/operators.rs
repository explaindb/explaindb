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
//! plan returns to its root, the panic of a table scan whose store refuses the read, and plans opened twice.
//!
//! The expected rows and messages are those of Python's interpreter for the same plans
//! (`system/query_processing/operators.py`).

use std::cell::RefCell;
use std::rc::Rc;

use explaindb::Scalar;
use explaindb::interfaces::query_processing::operators::Operator;
use explaindb::query_processing::arithmetic::QueryError;
use explaindb::query_processing::expressions::{Tuple, Value};
use explaindb::query_processing::operators::{Collect, Map, Relation, Shj, TableScan};
use explaindb::query_processing::predicates::Decimal;
use explaindb::stores::mvcc::{TransactionalKeyValueStore, TransactionalStore};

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
