// Code generated from system/tests/query_processing/test_group_by.py. DO NOT EDIT.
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

//! Tests for the sums and averages of the operator `GroupBy` with DuckDB's types (Python:
//! `system/tests/query_processing/test_group_by.py`).
//!
//! Only the interpreted side is ported, as code generation is not, and Python's scans of pickle files are
//! `Relation`s over the same rows. Where Python asks DuckDB at test time, the input rows are literals of the rows
//! DuckDB gives back, and the expected rows are literals of the rows of Python's interpreter, which the Python test
//! finds equal to DuckDB's (a float of an avg up to a relative tolerance of 1e-12, as DuckDB divides in a wider type);
//! the Rust rows must be the same exactly, with type and scale, and in Python's order, where Python compares in any
//! order. A `ValueError` of a query is a `QueryError`, a `TypeError` or a `ValueError` of a constructor a panic. The
//! cases whose values the port has no counterpart for (a `bool`, a decimal NaN or infinity, a decimal of more than 39
//! digits) are left out.

use std::panic::{AssertUnwindSafe, catch_unwind};
use std::rc::Rc;

use explaindb::Scalar;
use explaindb::interfaces::query_processing::operators::Operator;
use explaindb::query_processing::arithmetic::QueryError;
use explaindb::query_processing::expressions::{AggregateFunction, Tuple, Value};
use explaindb::query_processing::operators::{
    Aggregate, AggregateState, Collect, GroupBy, Map, Relation,
};
use explaindb::query_processing::predicates::Decimal;

/// The rows of a plan: the values of each row, in the order of its columns.
type Rows = Vec<Vec<Scalar>>;

/// An integer.
fn int(value: i128) -> Scalar {
    Scalar::Int(value)
}

/// A float.
fn float(value: f64) -> Scalar {
    Scalar::Float(value)
}

/// The decimal `coefficient / 10^scale`.
fn dec(coefficient: i128, scale: u32) -> Scalar {
    Scalar::Decimal(Decimal::new(coefficient, scale))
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

/// The aggregate `function` over `attribute` (`None` for `count(*)`) named `name`, without DISTINCT.
fn aggregate(function: AggregateFunction, attribute: Option<&str>, name: &str) -> Aggregate {
    Aggregate::new(function, attribute, name, false)
}

/// Every aggregate function over one attribute, and count(*): count(*), count, sum, min, max and avg of the
/// attribute, each named after its function (Python: `_every_function`).
fn every_function(attribute: &str) -> Vec<Aggregate> {
    vec![
        aggregate(AggregateFunction::Count, None, "rows"),
        aggregate(AggregateFunction::Count, Some(attribute), "values"),
        aggregate(AggregateFunction::Sum, Some(attribute), "total"),
        aggregate(AggregateFunction::Min, Some(attribute), "least"),
        aggregate(AggregateFunction::Max, Some(attribute), "most"),
        aggregate(AggregateFunction::Avg, Some(attribute), "mean"),
    ]
}

/// Runs the plan `Collect(GroupBy(child))` with the interpreter and returns its rows or its query error.
fn run_grouping(
    child: Rc<dyn Operator>,
    keys: &[&str],
    aggregates: Vec<Aggregate>,
) -> Result<Vec<Vec<Scalar>>, QueryError> {
    let plan: Rc<Collect> = Collect::new(GroupBy::new(child, keys, aggregates));
    let opened: Result<(), QueryError> = plan.interpret_open();
    plan.interpret_close();
    opened.map(|()| plan.result())
}

/// Runs a grouping over the relation `t` holding `rows` and returns its rows or its query error (Python: the plan of
/// `_grouping`).
fn try_group(
    rows: Vec<Tuple>,
    keys: &[&str],
    aggregates: Vec<Aggregate>,
) -> Result<Vec<Vec<Scalar>>, QueryError> {
    run_grouping(Relation::new("t", rows), keys, aggregates)
}

/// Runs a grouping over the relation `t` holding `rows` and returns its rows.
fn group(rows: Vec<Tuple>, keys: &[&str], aggregates: Vec<Aggregate>) -> Vec<Vec<Scalar>> {
    try_group(rows, keys, aggregates).expect("no query error")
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

/// The cases of the types of DuckDB: a name and the rows `(k, v)` that DuckDB gives back for the column `v` of the
/// type; the values are chosen so that the sums need many digits and the averages are not exact (Python:
/// `_TYPE_CASES`, read back by `_table`).
fn type_cases() -> Vec<(&'static str, Vec<Tuple>)> {
    vec![
        (
            "INTEGER",
            vec![
                row(&[("k", text("a")), ("v", int(3))]),
                row(&[("k", text("b")), ("v", int(-7))]),
                row(&[("k", text("a")), ("v", int(12))]),
                row(&[("k", text("b")), ("v", Scalar::None)]),
                row(&[("k", text("a")), ("v", int(2147483647))]),
            ],
        ),
        (
            "BIGINT near 2^63",
            vec![
                row(&[("k", text("a")), ("v", int(9223372036854775807))]),
                row(&[("k", text("a")), ("v", int(9223372036854775806))]),
                row(&[("k", text("b")), ("v", int(-9223372036854775808))]),
                row(&[("k", text("b")), ("v", int(-9223372036854775807))]),
                row(&[("k", text("b")), ("v", int(5))]),
            ],
        ),
        (
            "DECIMAL(15,2)",
            vec![
                row(&[("k", text("a")), ("v", dec(3910509, 2))]),
                row(&[("k", text("a")), ("v", dec(5799891, 2))]),
                row(&[("k", text("a")), ("v", dec(3873298, 2))]),
                row(&[("k", text("b")), ("v", dec(1, 2))]),
                row(&[("k", text("b")), ("v", dec(-1, 2))]),
                row(&[("k", text("b")), ("v", Scalar::None)]),
            ],
        ),
        (
            "DECIMAL(38,2) of 29 to 35 digits",
            vec![
                row(&[
                    ("k", text("a")),
                    ("v", dec(9999999999999999999999999999999999, 2)),
                ]),
                row(&[
                    ("k", text("a")),
                    ("v", dec(9999999999999999999999999999999999, 2)),
                ]),
                row(&[
                    ("k", text("b")),
                    ("v", dec(1234567890123456789012345678901, 2)),
                ]),
                row(&[("k", text("b")), ("v", dec(-2, 2))]),
                row(&[("k", text("b")), ("v", dec(100, 2))]),
            ],
        ),
        (
            "DOUBLE with infinities and NaN",
            vec![
                row(&[("k", text("a")), ("v", float(f64::INFINITY))]),
                row(&[("k", text("a")), ("v", float(1.5))]),
                row(&[("k", text("b")), ("v", float(f64::NAN))]),
                row(&[("k", text("b")), ("v", float(2.0))]),
                row(&[("k", text("b")), ("v", float(f64::NEG_INFINITY))]),
                row(&[("k", text("c")), ("v", float(f64::INFINITY))]),
                row(&[("k", text("c")), ("v", float(f64::NEG_INFINITY))]),
                row(&[("k", text("d")), ("v", float(f64::NAN))]),
                row(&[("k", text("d")), ("v", Scalar::None)]),
                row(&[("k", text("e")), ("v", float(1e308))]),
                row(&[("k", text("e")), ("v", float(1e308))]),
            ],
        ),
    ]
}

/// For INTEGER, BIGINT near 2^63, DECIMAL(15,2), DECIMAL(38,2) and DOUBLE with infinities and NaN, every function
/// with and without a key gives DuckDB's value and type: an int sum is exact, a Decimal sum keeps the scale, every avg
/// is a float, a float sum follows IEEE 754 (`inf + -inf` is NaN), and NaN is the largest value for min and max.
#[test]
fn test_every_function_of_each_type_gives_duckdbs_values_and_types() {
    // the rows grouped by k and over the whole table, per type:
    let expected: Vec<[Rows; 2]> = vec![
        [
            vec![
                vec![
                    text("a"),
                    int(3),
                    int(3),
                    int(2147483662),
                    int(3),
                    int(2147483647),
                    float(715827887.3333334),
                ],
                vec![
                    text("b"),
                    int(2),
                    int(1),
                    int(-7),
                    int(-7),
                    int(-7),
                    float(-7.0),
                ],
            ],
            vec![vec![
                int(5),
                int(4),
                int(2147483655),
                int(-7),
                int(2147483647),
                float(536870913.75),
            ]],
        ],
        [
            vec![
                vec![
                    text("a"),
                    int(2),
                    int(2),
                    int(18446744073709551613),
                    int(9223372036854775806),
                    int(9223372036854775807),
                    float(9.223372036854776e18),
                ],
                vec![
                    text("b"),
                    int(3),
                    int(3),
                    int(-18446744073709551610),
                    int(-9223372036854775808),
                    int(5),
                    float(-6.148914691236517e18),
                ],
            ],
            vec![vec![
                int(5),
                int(5),
                int(3),
                int(-9223372036854775808),
                int(9223372036854775807),
                float(0.6),
            ]],
        ],
        [
            vec![
                vec![
                    text("a"),
                    int(3),
                    int(3),
                    dec(13583698, 2),
                    dec(3873298, 2),
                    dec(5799891, 2),
                    float(45278.99333333333),
                ],
                vec![
                    text("b"),
                    int(3),
                    int(2),
                    dec(0, 2),
                    dec(-1, 2),
                    dec(1, 2),
                    float(0.0),
                ],
            ],
            vec![vec![
                int(6),
                int(5),
                dec(13583698, 2),
                dec(-1, 2),
                dec(5799891, 2),
                float(27167.396),
            ]],
        ],
        [
            vec![
                vec![
                    text("a"),
                    int(2),
                    int(2),
                    dec(19999999999999999999999999999999998, 2),
                    dec(9999999999999999999999999999999999, 2),
                    dec(9999999999999999999999999999999999, 2),
                    float(1e32),
                ],
                vec![
                    text("b"),
                    int(3),
                    int(3),
                    dec(1234567890123456789012345678999, 2),
                    dec(-2, 2),
                    dec(1234567890123456789012345678901, 2),
                    float(4.1152263004115226e27),
                ],
            ],
            vec![vec![
                int(5),
                int(5),
                dec(20001234567890123456789012345678997, 2),
                dec(-2, 2),
                dec(9999999999999999999999999999999999, 2),
                float(4.000246913578025e31),
            ]],
        ],
        [
            vec![
                vec![
                    text("a"),
                    int(2),
                    int(2),
                    float(f64::INFINITY),
                    float(1.5),
                    float(f64::INFINITY),
                    float(f64::INFINITY),
                ],
                vec![
                    text("b"),
                    int(3),
                    int(3),
                    float(f64::NAN),
                    float(f64::NEG_INFINITY),
                    float(f64::NAN),
                    float(f64::NAN),
                ],
                vec![
                    text("c"),
                    int(2),
                    int(2),
                    float(f64::NAN),
                    float(f64::NEG_INFINITY),
                    float(f64::INFINITY),
                    float(f64::NAN),
                ],
                vec![
                    text("d"),
                    int(2),
                    int(1),
                    float(f64::NAN),
                    float(f64::NAN),
                    float(f64::NAN),
                    float(f64::NAN),
                ],
                vec![
                    text("e"),
                    int(2),
                    int(2),
                    float(f64::INFINITY),
                    float(1e308),
                    float(1e308),
                    float(f64::INFINITY),
                ],
            ],
            vec![vec![
                int(11),
                int(10),
                float(f64::NAN),
                float(f64::NEG_INFINITY),
                float(f64::NAN),
                float(f64::NAN),
            ]],
        ],
    ];
    for ((name, rows), [by_key, whole]) in type_cases().into_iter().zip(expected) {
        assert_eq!(
            group(rows.clone(), &["k"], every_function("v")),
            by_key,
            "{name} by k"
        );
        assert_eq!(group(rows, &[], every_function("v")), whole, "{name}");
    }
}

/// Every NaN of a DOUBLE grouping attribute falls into one group, apart from infinity and NULL, as in DuckDB, also
/// NaNs with other bits.
#[test]
fn test_all_nans_form_one_group() {
    // the third NaN is DuckDB's '-nan', with the sign bit set:
    let rows: Vec<Tuple> = vec![
        row(&[("k", float(f64::NAN)), ("v", int(1))]),
        row(&[("k", float(f64::INFINITY)), ("v", int(2))]),
        row(&[("k", float(f64::NAN)), ("v", int(3))]),
        row(&[("k", Scalar::None), ("v", int(4))]),
        row(&[("k", float(-f64::NAN)), ("v", int(5))]),
        row(&[("k", float(1.5)), ("v", int(6))]),
        row(&[("k", float(f64::INFINITY)), ("v", int(7))]),
    ];

    // DuckDB's four groups, in the order they first appear:
    let expected: Vec<Vec<Scalar>> = vec![
        vec![float(f64::NAN), int(3), int(9)],
        vec![float(f64::INFINITY), int(2), int(9)],
        vec![Scalar::None, int(1), int(4)],
        vec![float(1.5), int(1), int(6)],
    ];
    let aggregates: Vec<Aggregate> = vec![
        aggregate(AggregateFunction::Count, None, "rows"),
        aggregate(AggregateFunction::Sum, Some("v"), "total"),
    ];
    assert_eq!(group(rows, &["k"], aggregates), expected);
}

/// `count(DISTINCT v)` counts the different values of a group, skips NULL and counts all NaNs as one value, next to
/// `count(v)`, `count(*)` and a second distinct count, with and without a key and over no row, as DuckDB.
#[test]
fn test_a_distinct_count_counts_each_value_once() {
    let aggregates = || {
        vec![
            Aggregate::new(AggregateFunction::Count, Some("v"), "different", true),
            aggregate(AggregateFunction::Count, Some("v"), "values"),
            aggregate(AggregateFunction::Count, None, "rows"),
            Aggregate::new(AggregateFunction::Count, Some("k"), "keys", true),
        ]
    };

    // repeated values, NULL, NaNs (one of them DuckDB's '-nan') and a group of only NULL:
    let rows: Vec<Tuple> = vec![
        row(&[("k", text("a")), ("v", float(1.0))]),
        row(&[("k", text("a")), ("v", float(1.0))]),
        row(&[("k", text("a")), ("v", float(2.0))]),
        row(&[("k", text("a")), ("v", Scalar::None)]),
        row(&[("k", text("b")), ("v", float(f64::NAN))]),
        row(&[("k", text("b")), ("v", float(-f64::NAN))]),
        row(&[("k", text("b")), ("v", float(f64::NAN))]),
        row(&[("k", text("b")), ("v", Scalar::None)]),
        row(&[("k", text("c")), ("v", Scalar::None)]),
    ];
    assert_eq!(
        group(rows.clone(), &["k"], aggregates()),
        vec![
            vec![text("a"), int(2), int(3), int(4), int(1)],
            vec![text("b"), int(1), int(3), int(4), int(1)],
            vec![text("c"), int(0), int(0), int(1), int(1)]
        ]
    );
    assert_eq!(
        group(rows, &[], aggregates()),
        vec![vec![int(3), int(6), int(9), int(3)]]
    );

    // no row: no group with a key, one group with counts 0 without:
    assert!(group(Vec::new(), &["k"], aggregates()).is_empty());
    assert_eq!(
        group(Vec::new(), &[], aggregates()),
        vec![vec![int(0), int(0), int(0), int(0)]]
    );
}

/// For every type of `type_cases`, each function over DISTINCT values gives DuckDB's value and type, with and without
/// a key, next to the function without DISTINCT.
#[test]
fn test_every_function_over_distinct_values_gives_duckdbs_values_and_types() {
    let functions: [(AggregateFunction, &str); 5] = [
        (AggregateFunction::Count, "count"),
        (AggregateFunction::Sum, "sum"),
        (AggregateFunction::Avg, "avg"),
        (AggregateFunction::Min, "min"),
        (AggregateFunction::Max, "max"),
    ];
    let aggregates = || -> Vec<Aggregate> {
        let distinct = functions.iter().map(|(function, name)| {
            Aggregate::new(*function, Some("v"), &format!("{name}_distinct"), true)
        });
        let plain = functions
            .iter()
            .map(|(function, name)| aggregate(*function, Some("v"), name));
        distinct.chain(plain).collect()
    };

    // the rows grouped by k and over the whole table, per type:
    let expected: Vec<[Rows; 2]> = vec![
        [
            vec![
                vec![
                    text("a"),
                    int(3),
                    int(2147483662),
                    float(715827887.3333334),
                    int(3),
                    int(2147483647),
                    int(6),
                    int(4294967324),
                    float(715827887.3333334),
                    int(3),
                    int(2147483647),
                ],
                vec![
                    text("b"),
                    int(1),
                    int(-7),
                    float(-7.0),
                    int(-7),
                    int(-7),
                    int(2),
                    int(-14),
                    float(-7.0),
                    int(-7),
                    int(-7),
                ],
            ],
            vec![vec![
                int(4),
                int(2147483655),
                float(536870913.75),
                int(-7),
                int(2147483647),
                int(8),
                int(4294967310),
                float(536870913.75),
                int(-7),
                int(2147483647),
            ]],
        ],
        [
            vec![
                vec![
                    text("a"),
                    int(2),
                    int(18446744073709551613),
                    float(9.223372036854776e18),
                    int(9223372036854775806),
                    int(9223372036854775807),
                    int(4),
                    int(36893488147419103226),
                    float(9.223372036854776e18),
                    int(9223372036854775806),
                    int(9223372036854775807),
                ],
                vec![
                    text("b"),
                    int(3),
                    int(-18446744073709551610),
                    float(-6.148914691236517e18),
                    int(-9223372036854775808),
                    int(5),
                    int(6),
                    int(-36893488147419103220),
                    float(-6.148914691236517e18),
                    int(-9223372036854775808),
                    int(5),
                ],
            ],
            vec![vec![
                int(5),
                int(3),
                float(0.6),
                int(-9223372036854775808),
                int(9223372036854775807),
                int(10),
                int(6),
                float(0.6),
                int(-9223372036854775808),
                int(9223372036854775807),
            ]],
        ],
        [
            vec![
                vec![
                    text("a"),
                    int(3),
                    dec(13583698, 2),
                    float(45278.99333333333),
                    dec(3873298, 2),
                    dec(5799891, 2),
                    int(6),
                    dec(27167396, 2),
                    float(45278.99333333333),
                    dec(3873298, 2),
                    dec(5799891, 2),
                ],
                vec![
                    text("b"),
                    int(2),
                    dec(0, 2),
                    float(0.0),
                    dec(-1, 2),
                    dec(1, 2),
                    int(4),
                    dec(0, 2),
                    float(0.0),
                    dec(-1, 2),
                    dec(1, 2),
                ],
            ],
            vec![vec![
                int(5),
                dec(13583698, 2),
                float(27167.396),
                dec(-1, 2),
                dec(5799891, 2),
                int(10),
                dec(27167396, 2),
                float(27167.396),
                dec(-1, 2),
                dec(5799891, 2),
            ]],
        ],
        [
            vec![
                vec![
                    text("a"),
                    int(1),
                    dec(9999999999999999999999999999999999, 2),
                    float(1e32),
                    dec(9999999999999999999999999999999999, 2),
                    dec(9999999999999999999999999999999999, 2),
                    int(4),
                    dec(39999999999999999999999999999999996, 2),
                    float(1e32),
                    dec(9999999999999999999999999999999999, 2),
                    dec(9999999999999999999999999999999999, 2),
                ],
                vec![
                    text("b"),
                    int(3),
                    dec(1234567890123456789012345678999, 2),
                    float(4.1152263004115226e27),
                    dec(-2, 2),
                    dec(1234567890123456789012345678901, 2),
                    int(6),
                    dec(2469135780246913578024691357998, 2),
                    float(4.1152263004115226e27),
                    dec(-2, 2),
                    dec(1234567890123456789012345678901, 2),
                ],
            ],
            vec![vec![
                int(4),
                dec(10001234567890123456789012345678998, 2),
                float(2.500308641972531e31),
                dec(-2, 2),
                dec(9999999999999999999999999999999999, 2),
                int(10),
                dec(40002469135780246913578024691357994, 2),
                float(4.000246913578025e31),
                dec(-2, 2),
                dec(9999999999999999999999999999999999, 2),
            ]],
        ],
        [
            vec![
                vec![
                    text("a"),
                    int(2),
                    float(f64::INFINITY),
                    float(f64::INFINITY),
                    float(1.5),
                    float(f64::INFINITY),
                    int(4),
                    float(f64::INFINITY),
                    float(f64::INFINITY),
                    float(1.5),
                    float(f64::INFINITY),
                ],
                vec![
                    text("b"),
                    int(3),
                    float(f64::NAN),
                    float(f64::NAN),
                    float(f64::NEG_INFINITY),
                    float(f64::NAN),
                    int(6),
                    float(f64::NAN),
                    float(f64::NAN),
                    float(f64::NEG_INFINITY),
                    float(f64::NAN),
                ],
                vec![
                    text("c"),
                    int(2),
                    float(f64::NAN),
                    float(f64::NAN),
                    float(f64::NEG_INFINITY),
                    float(f64::INFINITY),
                    int(4),
                    float(f64::NAN),
                    float(f64::NAN),
                    float(f64::NEG_INFINITY),
                    float(f64::INFINITY),
                ],
                vec![
                    text("d"),
                    int(1),
                    float(f64::NAN),
                    float(f64::NAN),
                    float(f64::NAN),
                    float(f64::NAN),
                    int(2),
                    float(f64::NAN),
                    float(f64::NAN),
                    float(f64::NAN),
                    float(f64::NAN),
                ],
                vec![
                    text("e"),
                    int(1),
                    float(1e308),
                    float(1e308),
                    float(1e308),
                    float(1e308),
                    int(4),
                    float(f64::INFINITY),
                    float(f64::INFINITY),
                    float(1e308),
                    float(1e308),
                ],
            ],
            vec![vec![
                int(6),
                float(f64::NAN),
                float(f64::NAN),
                float(f64::NEG_INFINITY),
                float(f64::NAN),
                int(20),
                float(f64::NAN),
                float(f64::NAN),
                float(f64::NEG_INFINITY),
                float(f64::NAN),
            ]],
        ],
    ];
    for ((name, rows), [by_key, whole]) in type_cases().into_iter().zip(expected) {
        // every row twice, so DISTINCT has repetitions to remove:
        let twice: Vec<Tuple> = [rows.clone(), rows].concat();
        assert_eq!(
            group(twice.clone(), &["k"], aggregates()),
            by_key,
            "{name} by k"
        );
        assert_eq!(group(twice, &[], aggregates()), whole, "{name}");
    }
}

/// Over DISTINCT values, sum, avg, min and max skip NULL, take all NaNs for one value and give NULL for a group
/// without a value and over no row, as DuckDB.
#[test]
fn test_distinct_values_skip_null_and_count_all_nans_once() {
    let aggregates = || -> Vec<Aggregate> {
        [
            (AggregateFunction::Sum, "sum"),
            (AggregateFunction::Avg, "avg"),
            (AggregateFunction::Min, "min"),
            (AggregateFunction::Max, "max"),
        ]
        .iter()
        .map(|(function, name)| Aggregate::new(*function, Some("v"), name, true))
        .collect()
    };

    // repeated values, NULL, NaNs (one of them DuckDB's '-nan') and a group of only NULL:
    let rows: Vec<Tuple> = vec![
        row(&[("k", text("a")), ("v", float(1.0))]),
        row(&[("k", text("a")), ("v", float(1.0))]),
        row(&[("k", text("a")), ("v", float(2.0))]),
        row(&[("k", text("a")), ("v", Scalar::None)]),
        row(&[("k", text("b")), ("v", float(f64::NAN))]),
        row(&[("k", text("b")), ("v", float(-f64::NAN))]),
        row(&[("k", text("b")), ("v", float(3.0))]),
        row(&[("k", text("c")), ("v", Scalar::None)]),
    ];
    assert_eq!(
        group(rows.clone(), &["k"], aggregates()),
        vec![
            vec![text("a"), float(3.0), float(1.5), float(1.0), float(2.0)],
            vec![
                text("b"),
                float(f64::NAN),
                float(f64::NAN),
                float(3.0),
                float(f64::NAN)
            ],
            vec![
                text("c"),
                Scalar::None,
                Scalar::None,
                Scalar::None,
                Scalar::None
            ]
        ]
    );
    assert_eq!(
        group(rows, &[], aggregates()),
        vec![vec![
            float(f64::NAN),
            float(f64::NAN),
            float(1.0),
            float(f64::NAN)
        ]]
    );

    // no row: no group with a key, one group of NULLs without:
    assert!(group(Vec::new(), &["k"], aggregates()).is_empty());
    assert_eq!(
        group(Vec::new(), &[], aggregates()),
        vec![vec![Scalar::None, Scalar::None, Scalar::None, Scalar::None]]
    );
}

/// A float sum over DISTINCT values adds the values in the order the grouping first saw them: rounding makes the sum
/// depend on the order, e.g. `1e100 + -1e100 + 1.0` is 1.0, `1e100 + 1.0 + -1e100` 0.0.
#[test]
fn test_distinct_values_are_folded_in_the_order_of_first_sight() {
    // each case: the values in the order of the rows, with repetitions, and the sum in the order of first sight:
    let cases: [(&[f64], f64); 3] = [
        (&[1e100, -1e100, 1e100, 1.0], 1.0),
        (&[0.2, 0.3, 0.2, 0.1], 0.6),
        (&[3.0, 1e16, -1e16, 1.0, 3.0], 5.0),
    ];
    for (values, total) in cases {
        let rows: Vec<Tuple> = values
            .iter()
            .map(|value| row(&[("v", float(*value))]))
            .collect();
        let aggregates: Vec<Aggregate> = vec![Aggregate::new(
            AggregateFunction::Sum,
            Some("v"),
            "total",
            true,
        )];
        assert_eq!(
            group(rows, &[], aggregates),
            vec![vec![float(total)]],
            "{values:?}"
        );
    }
}

/// A grouping without aggregates, the plan of SELECT DISTINCT, gives each different key once: NULL once, all NaNs
/// once, as DuckDB's DISTINCT.
#[test]
fn test_grouping_without_aggregates_keeps_each_key_once() {
    let rows: Vec<Tuple> = vec![
        row(&[("k", text("a")), ("v", float(1.0))]),
        row(&[("k", text("a")), ("v", float(1.0))]),
        row(&[("k", text("a")), ("v", Scalar::None)]),
        row(&[("k", text("b")), ("v", Scalar::None)]),
        row(&[("k", text("a")), ("v", Scalar::None)]),
        row(&[("k", text("b")), ("v", float(f64::NAN))]),
        row(&[("k", text("b")), ("v", float(f64::NAN))]),
    ];
    let result: Vec<Vec<Scalar>> = group(rows, &["k", "v"], Vec::new());
    assert_eq!(
        result,
        vec![
            vec![text("a"), float(1.0)],
            vec![text("a"), Scalar::None],
            vec![text("b"), Scalar::None],
            vec![text("b"), float(f64::NAN)]
        ]
    );
    assert_eq!(result.len(), 4);
}

/// A sum of two DECIMAL(38,2) values needs 35 digits; it is exact and keeps the scale 2.
#[test]
fn test_a_decimal_sum_of_more_than_28_digits_is_exact() {
    let value: Scalar = dec(9999999999999999999999999999999999, 2);
    let rows: Vec<Tuple> = vec![row(&[("v", value.clone())]), row(&[("v", value)])];
    let aggregates: Vec<Aggregate> = vec![aggregate(AggregateFunction::Sum, Some("v"), "total")];

    // DuckDB's sum, written out:
    assert_eq!(
        group(rows, &[], aggregates),
        vec![vec![dec(19999999999999999999999999999999998, 2)]]
    );
}

/// The avg of three DECIMAL(15,2) values is the float nearest to the exact quotient, as DuckDB's; dividing the sum
/// converted to float by the count would be one unit in the last place larger.
#[test]
fn test_an_average_of_decimals_is_the_correctly_rounded_float() {
    let values: [i128; 3] = [3910509, 5799891, 3873298];

    // the naive quotient is another float:
    assert_eq!(135836.98_f64 / 3.0, 45278.99333333334);

    // the grouping gives the correctly rounded average, which is DuckDB's:
    let rows: Vec<Tuple> = values
        .iter()
        .map(|value| row(&[("v", dec(*value, 2))]))
        .collect();
    let aggregates: Vec<Aggregate> = vec![aggregate(AggregateFunction::Avg, Some("v"), "mean")];
    assert_eq!(
        group(rows, &[], aggregates),
        vec![vec![float(45278.99333333333)]]
    );
}

/// The DECIMAL(38,0) values 6E37, 6E37, -6E37 sum to 6E37 in both orders, as in DuckDB, which adds them in a 128-bit
/// integer: the running sum 1.2E38 of the first order has 39 digits but stays within 128 bits.
#[test]
fn test_a_running_decimal_sum_may_pass_38_digits_in_any_order() {
    let six: i128 = 6 * 10_i128.pow(37);
    for (order, expected) in [
        (
            [six, six, -six],
            vec![vec![
                int(3),
                int(3),
                dec(60000000000000000000000000000000000000, 0),
                dec(-60000000000000000000000000000000000000, 0),
                dec(60000000000000000000000000000000000000, 0),
                float(2e37),
            ]],
        ),
        (
            [six, -six, six],
            vec![vec![
                int(3),
                int(3),
                dec(60000000000000000000000000000000000000, 0),
                dec(-60000000000000000000000000000000000000, 0),
                dec(60000000000000000000000000000000000000, 0),
                float(2e37),
            ]],
        ),
    ] {
        // sum and avg give DuckDB's values, the sum 6E37:
        let rows: Vec<Tuple> = order
            .iter()
            .map(|value| row(&[("v", dec(*value, 0))]))
            .collect();
        assert_eq!(group(rows, &[], every_function("v")), expected, "{order:?}");
    }
}

/// The sum of the DECIMAL(38,0) values 6E37 and 6E37 has 39 digits: a query error. DuckDB gives it as a
/// DECIMAL(38,0), a value outside its type that fails in the next computation; the avg is DuckDB's.
#[test]
fn test_a_final_decimal_sum_of_more_than_38_digits_is_a_value_error() {
    let six: Scalar = dec(6 * 10_i128.pow(37), 0);
    let rows: Vec<Tuple> = vec![row(&[("v", six.clone())]), row(&[("v", six)])];

    // the sum fails:
    let error: QueryError = try_group(
        rows.clone(),
        &[],
        vec![aggregate(AggregateFunction::Sum, Some("v"), "total")],
    )
    .unwrap_err();
    assert!(
        error.message.contains("needs more than 38 digits"),
        "{error}"
    );

    // the avg is DuckDB's:
    let aggregates: Vec<Aggregate> = vec![aggregate(AggregateFunction::Avg, Some("v"), "mean")];
    assert_eq!(group(rows, &[], aggregates), vec![vec![float(6e37)]]);
}

/// The DECIMAL(38,0) values n, n, -n, -n with n = 10^38 - 1 sum to 0, but the running sum 2n exceeds 2^127 - 1:
/// DuckDB fails with an overflow of its 128-bit sum, and sum and avg fail with a query error.
#[test]
fn test_a_running_decimal_sum_beyond_128_bits_is_a_value_error() {
    let n: i128 = 10_i128.pow(38) - 1;
    let rows: Vec<Tuple> = [n, n, -n, -n]
        .iter()
        .map(|value| row(&[("v", dec(*value, 0))]))
        .collect();
    for function in [AggregateFunction::Sum, AggregateFunction::Avg] {
        let error: QueryError = try_group(
            rows.clone(),
            &[],
            vec![aggregate(function, Some("v"), "result")],
        )
        .unwrap_err();
        assert!(
            error.message.contains("overflows DuckDB's 128-bit sum"),
            "{function}: {error}"
        );
    }
}

/// sum and avg check every value, the first of a group too: a group of one string panics (Python: `TypeError`).
#[test]
fn test_a_value_that_is_no_number_raises_also_alone_in_its_group() {
    for function in [AggregateFunction::Sum, AggregateFunction::Avg] {
        let rows: Vec<Tuple> = vec![row(&[("k", text("a")), ("v", text("7"))])];
        let message: String = panic_message(|| {
            try_group(rows, &["k"], vec![aggregate(function, Some("v"), "result")])
        });
        assert!(
            message.contains("arithmetic needs"),
            "{function}: {message}"
        );
    }
}

/// The only value of a group is added like every other: `1E+2` (the decimal 100 of scale 0) sums to `100`, `-0.00`
/// (the decimal 0.00, as a decimal has no negative zero) to `0.00`, and the average is the float of the value.
#[test]
fn test_a_lone_decimal_gets_duckdbs_form() {
    // each case: the one value, its sum and its average:
    for (value, total, mean) in [
        (dec(100, 0), dec(100, 0), 100.0),
        (dec(0, 2), dec(0, 2), 0.0),
    ] {
        let aggregates: Vec<Aggregate> = vec![
            aggregate(AggregateFunction::Sum, Some("v"), "total"),
            aggregate(AggregateFunction::Avg, Some("v"), "mean"),
        ];
        let rows: Vec<Tuple> = vec![row(&[("k", text("a")), ("v", value.clone())])];
        assert_eq!(
            group(rows, &["k"], aggregates),
            vec![vec![text("a"), total, float(mean)]],
            "{value}"
        );
    }
}

/// A group of one decimal of 39 digits fails in sum and avg with a query error.
#[test]
fn test_a_lone_decimal_without_a_form_of_duckdb_is_a_value_error() {
    let value: i128 = "1".repeat(39).parse().expect("39 ones fit into an i128");
    for function in [AggregateFunction::Sum, AggregateFunction::Avg] {
        let rows: Vec<Tuple> = vec![row(&[("k", text("a")), ("v", dec(value, 0))])];
        let error: QueryError =
            try_group(rows, &["k"], vec![aggregate(function, Some("v"), "result")]).unwrap_err();
        assert!(
            error.message.contains("needs more than 38 digits"),
            "{function}: {error}"
        );
    }
}

/// Every function over DOUBLE values that a map computes by a division gives DuckDB's values, with and without a
/// key; the quotients are exact in binary, so the sums do not depend on the order of the additions.
#[test]
fn test_doubles_from_a_map_with_a_division() {
    let rows: Vec<Tuple> = vec![
        row(&[("k", text("x")), ("a", int(1)), ("b", int(2))]),
        row(&[("k", text("x")), ("a", int(3)), ("b", int(4))]),
        row(&[("k", text("y")), ("a", int(5)), ("b", int(8))]),
        row(&[("k", text("x")), ("a", int(-7)), ("b", int(4))]),
        row(&[("k", text("y")), ("a", int(9)), ("b", int(16))]),
    ];
    for (keys, expected) in [
        (
            &["k"][..],
            vec![
                vec![
                    text("x"),
                    int(3),
                    int(3),
                    float(-0.5),
                    float(-1.75),
                    float(0.75),
                    float(-0.16666666666666666),
                ],
                vec![
                    text("y"),
                    int(2),
                    int(2),
                    float(1.1875),
                    float(0.5625),
                    float(0.625),
                    float(0.59375),
                ],
            ],
        ),
        (
            &[][..],
            vec![vec![
                int(5),
                int(5),
                float(0.6875),
                float(-1.75),
                float(0.75),
                float(0.1375),
            ]],
        ),
    ] {
        // the grouping over map(q = a / b)(t):
        let computed: Rc<Map> = Map::new(
            Relation::new("t", rows.clone()),
            [("q", Value::div(Value::column("a"), Value::column("b")))],
        );
        let result = run_grouping(computed, keys, every_function("q")).expect("no query error");
        assert_eq!(result, expected, "{keys:?}");
    }
}

/// Over an empty input, a grouping with a key gives no row, and one without a key gives one row with count 0 and
/// None for sum, min, max and avg, as DuckDB, for each type.
#[test]
fn test_every_function_over_an_empty_input() {
    // the rows grouped by k and over the whole table, per type of type_cases:
    let expected: Vec<[Rows; 2]> = vec![
        [
            vec![],
            vec![vec![
                int(0),
                int(0),
                Scalar::None,
                Scalar::None,
                Scalar::None,
                Scalar::None,
            ]],
        ],
        [
            vec![],
            vec![vec![
                int(0),
                int(0),
                Scalar::None,
                Scalar::None,
                Scalar::None,
                Scalar::None,
            ]],
        ],
        [
            vec![],
            vec![vec![
                int(0),
                int(0),
                Scalar::None,
                Scalar::None,
                Scalar::None,
                Scalar::None,
            ]],
        ],
        [
            vec![],
            vec![vec![
                int(0),
                int(0),
                Scalar::None,
                Scalar::None,
                Scalar::None,
                Scalar::None,
            ]],
        ],
        [
            vec![],
            vec![vec![
                int(0),
                int(0),
                Scalar::None,
                Scalar::None,
                Scalar::None,
                Scalar::None,
            ]],
        ],
    ];
    for ((name, _), [by_key, whole]) in type_cases().into_iter().zip(expected) {
        assert_eq!(
            group(Vec::new(), &["k"], every_function("v")),
            by_key,
            "{name} by k"
        );
        assert_eq!(group(Vec::new(), &[], every_function("v")), whole, "{name}");
    }
}

/// A group whose values are all NULL gives count 0 and None for sum, min, max and avg, beside a group with values, as
/// DuckDB, with and without a key.
#[test]
fn test_groups_of_only_none() {
    // per type: the rows, and the rows grouped by k, over the whole table and over the rows of only NULLs:
    let cases: Vec<(&str, Vec<Tuple>, [Rows; 3])> = vec![
        (
            "INTEGER",
            vec![
                row(&[("k", text("a")), ("v", Scalar::None)]),
                row(&[("k", text("b")), ("v", int(2))]),
                row(&[("k", text("a")), ("v", Scalar::None)]),
                row(&[("k", text("b")), ("v", int(3))]),
            ],
            [
                vec![
                    vec![
                        text("a"),
                        int(2),
                        int(0),
                        Scalar::None,
                        Scalar::None,
                        Scalar::None,
                        Scalar::None,
                    ],
                    vec![
                        text("b"),
                        int(2),
                        int(2),
                        int(5),
                        int(2),
                        int(3),
                        float(2.5),
                    ],
                ],
                vec![vec![int(4), int(2), int(5), int(2), int(3), float(2.5)]],
                vec![vec![
                    int(2),
                    int(0),
                    Scalar::None,
                    Scalar::None,
                    Scalar::None,
                    Scalar::None,
                ]],
            ],
        ),
        (
            "DECIMAL(15,2)",
            vec![
                row(&[("k", text("a")), ("v", Scalar::None)]),
                row(&[("k", text("b")), ("v", dec(200, 2))]),
                row(&[("k", text("a")), ("v", Scalar::None)]),
                row(&[("k", text("b")), ("v", dec(300, 2))]),
            ],
            [
                vec![
                    vec![
                        text("a"),
                        int(2),
                        int(0),
                        Scalar::None,
                        Scalar::None,
                        Scalar::None,
                        Scalar::None,
                    ],
                    vec![
                        text("b"),
                        int(2),
                        int(2),
                        dec(500, 2),
                        dec(200, 2),
                        dec(300, 2),
                        float(2.5),
                    ],
                ],
                vec![vec![
                    int(4),
                    int(2),
                    dec(500, 2),
                    dec(200, 2),
                    dec(300, 2),
                    float(2.5),
                ]],
                vec![vec![
                    int(2),
                    int(0),
                    Scalar::None,
                    Scalar::None,
                    Scalar::None,
                    Scalar::None,
                ]],
            ],
        ),
        (
            "DOUBLE",
            vec![
                row(&[("k", text("a")), ("v", Scalar::None)]),
                row(&[("k", text("b")), ("v", float(2.0))]),
                row(&[("k", text("a")), ("v", Scalar::None)]),
                row(&[("k", text("b")), ("v", float(3.0))]),
            ],
            [
                vec![
                    vec![
                        text("a"),
                        int(2),
                        int(0),
                        Scalar::None,
                        Scalar::None,
                        Scalar::None,
                        Scalar::None,
                    ],
                    vec![
                        text("b"),
                        int(2),
                        int(2),
                        float(5.0),
                        float(2.0),
                        float(3.0),
                        float(2.5),
                    ],
                ],
                vec![vec![
                    int(4),
                    int(2),
                    float(5.0),
                    float(2.0),
                    float(3.0),
                    float(2.5),
                ]],
                vec![vec![
                    int(2),
                    int(0),
                    Scalar::None,
                    Scalar::None,
                    Scalar::None,
                    Scalar::None,
                ]],
            ],
        ),
    ];
    for (name, rows, [by_key, whole, only_nulls]) in cases {
        assert_eq!(
            group(rows.clone(), &["k"], every_function("v")),
            by_key,
            "{name} by k"
        );
        assert_eq!(
            group(rows.clone(), &[], every_function("v")),
            whole,
            "{name}"
        );

        // a table of only NULLs, without a key:
        let nulls: Vec<Tuple> = rows
            .into_iter()
            .filter(|tup| tup["k"] == text("a"))
            .collect();
        assert_eq!(
            group(nulls, &[], every_function("v")),
            only_nulls,
            "{name} only NULLs"
        );
    }
}

/// The shape of TPC-H Q1: a map computes the discounted price and the charge, a grouping on two keys sums and
/// averages them, and the result is DuckDB's.
#[test]
fn test_q1_shaped_grouping_over_a_map() {
    let rows: Vec<Tuple> = vec![
        row(&[
            ("l_returnflag", text("A")),
            ("l_linestatus", text("F")),
            ("l_quantity", dec(1700, 2)),
            ("l_extendedprice", dec(2116823, 2)),
            ("l_discount", dec(4, 2)),
            ("l_tax", dec(2, 2)),
        ]),
        row(&[
            ("l_returnflag", text("N")),
            ("l_linestatus", text("O")),
            ("l_quantity", dec(3600, 2)),
            ("l_extendedprice", dec(4598316, 2)),
            ("l_discount", dec(9, 2)),
            ("l_tax", dec(6, 2)),
        ]),
        row(&[
            ("l_returnflag", text("A")),
            ("l_linestatus", text("F")),
            ("l_quantity", dec(800, 2)),
            ("l_extendedprice", dec(1330960, 2)),
            ("l_discount", dec(10, 2)),
            ("l_tax", dec(2, 2)),
        ]),
        row(&[
            ("l_returnflag", text("R")),
            ("l_linestatus", text("F")),
            ("l_quantity", dec(2800, 2)),
            ("l_extendedprice", dec(2895564, 2)),
            ("l_discount", dec(9, 2)),
            ("l_tax", dec(6, 2)),
        ]),
        row(&[
            ("l_returnflag", text("N")),
            ("l_linestatus", text("O")),
            ("l_quantity", dec(2400, 2)),
            ("l_extendedprice", dec(2282448, 2)),
            ("l_discount", dec(10, 2)),
            ("l_tax", dec(4, 2)),
        ]),
        row(&[
            ("l_returnflag", text("A")),
            ("l_linestatus", text("F")),
            ("l_quantity", dec(3200, 2)),
            ("l_extendedprice", dec(4962016, 2)),
            ("l_discount", dec(7, 2)),
            ("l_tax", dec(2, 2)),
        ]),
        row(&[
            ("l_returnflag", text("R")),
            ("l_linestatus", text("F")),
            ("l_quantity", dec(3800, 2)),
            ("l_extendedprice", dec(4469446, 2)),
            ("l_discount", dec(0, 2)),
            ("l_tax", dec(5, 2)),
        ]),
    ];

    // the plan group by returnflag, linestatus over map(disc_price, charge)(lineitem):
    let disc_price: Value = Value::mul(
        Value::column("l_extendedprice"),
        Value::sub(1, Value::column("l_discount")),
    );
    let charge: Value = Value::mul(disc_price.clone(), Value::add(1, Value::column("l_tax")));
    let computed: Rc<Map> = Map::new(
        Relation::new("lineitem", rows),
        [("disc_price", disc_price), ("charge", charge)],
    );
    let aggregates: Vec<Aggregate> = vec![
        aggregate(AggregateFunction::Sum, Some("l_quantity"), "sum_qty"),
        aggregate(
            AggregateFunction::Sum,
            Some("l_extendedprice"),
            "sum_base_price",
        ),
        aggregate(AggregateFunction::Sum, Some("disc_price"), "sum_disc_price"),
        aggregate(AggregateFunction::Sum, Some("charge"), "sum_charge"),
        aggregate(AggregateFunction::Avg, Some("l_quantity"), "avg_qty"),
        aggregate(AggregateFunction::Avg, Some("l_extendedprice"), "avg_price"),
        aggregate(AggregateFunction::Avg, Some("l_discount"), "avg_disc"),
        aggregate(AggregateFunction::Count, None, "count_order"),
    ];
    let result = run_grouping(computed, &["l_returnflag", "l_linestatus"], aggregates);

    // Q1 without its filter on the date and its ORDER BY, as DuckDB computes it:
    assert_eq!(
        result.expect("no query error"),
        vec![
            vec![
                text("A"),
                text("F"),
                dec(5700, 2),
                dec(8409799, 2),
                dec(784468896, 4),
                dec(80015827392, 6),
                float(19.0),
                float(28032.663333333334),
                float(0.07),
                int(3)
            ],
            vec![
                text("N"),
                text("O"),
                dec(6000, 2),
                dec(6880764, 2),
                dec(623867076, 4),
                dec(65719069416, 6),
                float(30.0),
                float(34403.82),
                float(0.095),
                int(2)
            ],
            vec![
                text("R"),
                text("F"),
                dec(6600, 2),
                dec(7365010, 2),
                dec(710440924, 4),
                dec(74859793344, 6),
                float(33.0),
                float(36825.05),
                float(0.045),
                int(2)
            ]
        ]
    );
}

/// With a key a grouping without aggregates gives one row per distinct key, none for an empty input; without a key
/// it gives one empty row, also for an empty input.
#[test]
fn test_without_aggregates() {
    let rows: Vec<Tuple> = ["a", "b", "a"]
        .iter()
        .map(|key| row(&[("k", text(key))]))
        .collect();

    // each case: the keys, the input and the rows:
    let cases: Vec<(&[&str], Vec<Tuple>, Rows)> = vec![
        (&["k"], rows.clone(), vec![vec![text("a")], vec![text("b")]]),
        (&["k"], Vec::new(), Vec::new()),
        (&[], rows, vec![Vec::new()]),
        (&[], Vec::new(), vec![Vec::new()]),
    ];
    for (keys, data, expected) in cases {
        let size: usize = data.len();
        assert_eq!(
            group(data, keys, Vec::new()),
            expected,
            "{keys:?} over {size} rows"
        );
    }
}

/// A distinct `count(*)` panics (Python: `ValueError`); every function of an attribute may be distinct, and its
/// intermediate value is a map of the values seen, in the order of first sight, empty at first.
#[test]
fn test_every_aggregate_of_an_attribute_may_be_distinct() {
    // count(*) counts rows:
    let message: String =
        panic_message(|| Aggregate::new(AggregateFunction::Count, None, "r", true));
    assert_eq!(message, "count(*) counts rows, not distinct values");

    // every function of an attribute keeps the values seen:
    for function in [
        AggregateFunction::Count,
        AggregateFunction::Sum,
        AggregateFunction::Avg,
        AggregateFunction::Min,
        AggregateFunction::Max,
    ] {
        let state: AggregateState = Aggregate::new(function, Some("v"), "r", true).state();
        assert_eq!(
            state,
            AggregateState::Seen(Default::default()),
            "{function}"
        );
    }
}
