// Code generated from system/tests/query_processing/test_map.py. DO NOT EDIT.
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

//! Tests for the operator `Map`, which computes new columns (Python: `system/tests/query_processing/test_map.py`).
//!
//! Only the interpreted side is ported: Python's checks of `compile`, imports and generated code have no counterpart,
//! as code generation is not ported. Python's scans of pickle files are `Relation`s over the same rows. Where Python
//! asks DuckDB at test time, the expected rows are literals computed with DuckDB, compared with their types and
//! scales. A `ValueError` or `KeyError` of an operator is a panic.

use std::panic::{AssertUnwindSafe, catch_unwind};
use std::rc::Rc;

use explaindb::Scalar;
use explaindb::interfaces::query_processing::operators::Operator;
use explaindb::query_processing::expressions::{AggregateFunction, Predicate, Tuple, Value};
use explaindb::query_processing::operators::{
    Aggregate, AntiJ, Collect, Filter, GroupBy, Map, Project, Relation, SemiJ, Shj, Sort, SortKey,
};
use explaindb::query_processing::predicates::{Date, Decimal};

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

/// The rows of the table `lineitem` of TPC-H's shape, as DuckDB gives them back: `l_quantity` an INTEGER, the others
/// DECIMAL(15,2) (Python: `self.rows`).
fn lineitem() -> Vec<Tuple> {
    // each row: l_quantity, l_extendedprice, l_discount and l_tax:
    let values: [(i128, i128, i128, i128); 4] = [
        (3, 10000, 5, 8),
        (7, 2050, 10, 0),
        (1, 725, 0, 2),
        (12, 123456, 7, 4),
    ];
    values
        .iter()
        .map(|&(quantity, price, discount, tax)| {
            row(&[
                ("l_quantity", int(quantity)),
                ("l_extendedprice", dec(price, 2)),
                ("l_discount", dec(discount, 2)),
                ("l_tax", dec(tax, 2)),
            ])
        })
        .collect()
}

/// The rows of `orders` of the join tests: one order whose key 3 only the first row of `lineitem` has as quantity.
fn one_order() -> Vec<Tuple> {
    vec![row(&[("o_key", int(3)), ("o_priority", text("1-URGENT"))])]
}

/// The values of each row of `lineitem`, followed by the values of the same row of `new` (Python: `(*row.values(),
/// ...)`).
fn lineitem_with(new: Vec<Vec<Scalar>>) -> Vec<Vec<Scalar>> {
    lineitem()
        .into_iter()
        .zip(new)
        .map(|(tup, added)| tup.into_values().chain(added).collect())
        .collect()
}

/// TPC-H's revenue of Q3, Q5 and Q10: `l_extendedprice * (1 - l_discount)` (Python: `_DISC_PRICE`).
fn disc_price() -> Value {
    Value::mul(col("l_extendedprice"), Value::sub(1, col("l_discount")))
}

/// The revenue of each row of `lineitem` as DuckDB computes it, a DECIMAL with scale 4.
fn revenues() -> Vec<Vec<Scalar>> {
    vec![
        vec![dec(950000, 4)],
        vec![dec(184500, 4)],
        vec![dec(72500, 4)],
        vec![dec(11481408, 4)],
    ]
}

/// The relation `lineitem` over `rows` (Python: a scan of `lineitem.pkl` holding `rows`).
fn lineitem_relation(rows: Vec<Tuple>) -> Rc<Relation> {
    Relation::new("lineitem", rows)
}

/// The plan `map(computations)(lineitem)` over `rows`, with `Collect` at its root.
fn map_plan(rows: Vec<Tuple>, computations: Vec<(&str, Value)>) -> Rc<Collect> {
    Collect::new(Map::new(lineitem_relation(rows), computations))
}

/// Runs the plan with the interpreter and returns its rows (Python: `interpret`).
fn interpret(plan: &Rc<Collect>) -> Vec<Vec<Scalar>> {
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

/// The message of the panic of running the plan with the interpreter (Python: the message of the exception of
/// `errors_of_both`).
fn panic_of(plan: &Rc<Collect>) -> String {
    panic_message(|| plan.interpret_open())
}

/// Asserts the same rows in any order: every row of `actual` is one of `expected`, each used once.
fn assert_same_rows_in_any_order(actual: &[Vec<Scalar>], expected: &[Vec<Scalar>]) {
    assert_eq!(actual.len(), expected.len());
    let mut unused: Vec<&Vec<Scalar>> = expected.iter().collect();
    for actual_row in actual {
        let position: usize = unused
            .iter()
            .position(|expected_row| *expected_row == actual_row)
            .unwrap_or_else(|| panic!("an unexpected row: {actual_row:?}"));
        unused.remove(position);
    }
}

/// The rows of `lefts`: `l_id`, `l_num`, `l_den` and `l_tag`; the ratio `l_num / l_den` is NaN for `0 / 0` and
/// `nan / 1`, `inf`, `1.5` and `2.0` for the others (Python: `_ratio_tables`).
fn lefts() -> Vec<Tuple> {
    let values: [(i128, f64, f64, i128); 5] = [
        (1, 0.0, 0.0, 1),
        (2, 1.0, 0.0, 1),
        (3, f64::NAN, 1.0, 2),
        (4, 3.0, 2.0, 1),
        (5, 2.0, 1.0, 1),
    ];
    values
        .iter()
        .map(|&(id, num, den, tag)| {
            row(&[
                ("l_id", int(id)),
                ("l_num", float(num)),
                ("l_den", float(den)),
                ("l_tag", int(tag)),
            ])
        })
        .collect()
}

/// The rows of `rights`: `r_id`, `r_num`, `r_den` and `r_tag`; the ratio `r_num / r_den` is NaN for `nan / 2` and
/// `inf / inf`, `1.5` and `inf` for the others (Python: `_ratio_tables`).
fn rights() -> Vec<Tuple> {
    let values: [(i128, f64, f64, i128); 4] = [
        (10, f64::NAN, 2.0, 1),
        (11, f64::INFINITY, f64::INFINITY, 2),
        (12, 3.0, 2.0, 2),
        (13, 5.0, 0.0, 1),
    ];
    values
        .iter()
        .map(|&(id, num, den, tag)| {
            row(&[
                ("r_id", int(id)),
                ("r_num", float(num)),
                ("r_den", float(den)),
                ("r_tag", int(tag)),
            ])
        })
        .collect()
}

/// The maps `map(l_ratio = l_num / l_den)(lefts)` and `map(r_ratio = r_num / r_den)(rights)` (Python:
/// `_ratio_join_plan` without the join).
fn ratio_maps() -> (Rc<Map>, Rc<Map>) {
    let left: Rc<Map> = Map::new(
        Relation::new("lefts", lefts()),
        [("l_ratio", Value::div(col("l_num"), col("l_den")))],
    );
    let right: Rc<Map> = Map::new(
        Relation::new("rights", rights()),
        [("r_ratio", Value::div(col("r_num"), col("r_den")))],
    );
    (left, right)
}

/// A map computing `l_extendedprice * l_discount` (Q6) and an integer product, then summed, gives DuckDB's sums in
/// value, type and scale.
#[test]
fn test_q6_shaped_map_then_sum_gives_duckdbs_typed_values() {
    // the plan sum(revenue), sum(double_quantity) over map(revenue, double_quantity)(lineitem):
    let computed: Rc<Map> = Map::new(
        lineitem_relation(lineitem()),
        [
            (
                "revenue",
                Value::mul(col("l_extendedprice"), col("l_discount")),
            ),
            ("double_quantity", Value::mul(col("l_quantity"), 2)),
        ],
    );
    let grouped: Rc<GroupBy> = GroupBy::new(
        computed,
        &[],
        vec![
            Aggregate::new(AggregateFunction::Sum, Some("revenue"), "revenue", false),
            Aggregate::new(
                AggregateFunction::Sum,
                Some("double_quantity"),
                "double_quantity",
                false,
            ),
        ],
    );

    // DuckDB's sums: a DECIMAL with scale 4 and an integer:
    assert_eq!(
        interpret(&Collect::new(grouped)),
        vec![vec![dec(934692, 4), int(46)]]
    );
}

/// A map keeps all columns of the input and appends the new column, as `SELECT *, expr AS revenue`.
#[test]
fn test_map_then_collect_keeps_the_input_columns_and_appends_the_new_one() {
    // DuckDB's rows, with the new column after the columns of the table:
    let expected: Vec<Vec<Scalar>> = lineitem_with(revenues());
    let plan: Rc<Collect> = map_plan(lineitem(), vec![("revenue", disc_price())]);
    assert_eq!(interpret(&plan), expected);
}

/// Q1's `charge` is computed from `disc_price` by a second map above the one that computes it.
#[test]
fn test_a_map_above_a_map_computes_a_column_from_a_computed_one() {
    // DuckDB's rows with both columns, disc_price with scale 4, charge with scale 6:
    let expected: Vec<Vec<Scalar>> = lineitem_with(vec![
        vec![dec(950000, 4), dec(102600000, 6)],
        vec![dec(184500, 4), dec(18450000, 6)],
        vec![dec(72500, 4), dec(7395000, 6)],
        vec![dec(11481408, 4), dec(1194066432, 6)],
    ]);

    // the plan map(charge)(map(disc_price)(lineitem)):
    let disc: Rc<Map> = Map::new(
        lineitem_relation(lineitem()),
        [("disc_price", disc_price())],
    );
    let charge: Rc<Map> = Map::new(
        disc,
        [(
            "charge",
            Value::mul(col("disc_price"), Value::add(1, col("l_tax"))),
        )],
    );
    assert_eq!(interpret(&Collect::new(charge)), expected);
}

/// An entry that uses the column of another entry of the same map fails like a missing column.
#[test]
fn test_an_entry_cannot_use_a_sibling() {
    // the plan map(one = 1, two = one + 1)(lineitem) panics, naming the missing column:
    let plan: Rc<Collect> = map_plan(
        lineitem(),
        vec![
            ("one", Value::constant(1)),
            ("two", Value::add(col("one"), 1)),
        ],
    );
    assert_eq!(panic_of(&plan), "the row has no column \"one\"");
}

/// A new column named like a column of the input panics with a message that names the column, even if its
/// expression uses a missing column: the names are checked before any expression is evaluated.
#[test]
fn test_a_new_column_with_the_name_of_an_input_column_is_a_value_error() {
    // the entries of the map and the input column they clash with:
    let cases: Vec<(Vec<(&str, Value)>, &str)> = vec![
        (vec![("l_tax", Value::mul(col("l_tax"), 2))], "l_tax"),
        (
            vec![("revenue", disc_price()), ("l_discount", col("missing"))],
            "l_discount",
        ),
    ];

    // each map panics with a message that names the existing column only:
    for (entries, clash) in cases {
        let message: String = panic_of(&map_plan(lineitem(), entries));
        assert_eq!(
            message,
            format!("a map cannot add columns that exist: {clash}")
        );
        assert!(!message.contains("revenue"));
    }
}

/// The names are checked per tuple, so a clashing map over an empty input gives no rows.
#[test]
fn test_a_clash_on_an_empty_input_raises_nothing() {
    let plan: Rc<Collect> = map_plan(Vec::new(), vec![("l_tax", Value::constant(1))]);
    assert_eq!(interpret(&plan), Vec::<Vec<Scalar>>::new());
}

/// A map over a `Relation` leaves the relation's tuples unchanged, so a second run gives the same rows.
#[test]
fn test_the_input_tuples_are_not_changed() {
    let plan: Rc<Collect> = map_plan(lineitem(), vec![("revenue", disc_price())]);

    // the first run adds the column to its output only:
    let first: Vec<Vec<Scalar>> = interpret(&plan);
    assert_eq!(first[0].len(), lineitem()[0].len() + 1);

    // a second run of the same plan finds no clash and gives the same rows:
    assert_eq!(interpret(&plan), first);
}

/// A map with a decimal constant in its arithmetic and a decimal constant alone gives DuckDB's typed values.
#[test]
fn test_imports_of_a_map_alone_are_in_the_generated_code() {
    // the plan map(rebate = l_extendedprice * 0.10, fee = 1.50)(lineitem):
    let rebate: Value = Value::mul(col("l_extendedprice"), Value::constant(Decimal::new(10, 2)));
    let plan: Rc<Collect> = map_plan(
        lineitem(),
        vec![
            ("rebate", rebate),
            ("fee", Value::constant(Decimal::new(150, 2))),
        ],
    );

    // DuckDB's typed values, the rebate with scale 4:
    let expected: Vec<Vec<Scalar>> = lineitem_with(vec![
        vec![dec(100000, 4), dec(150, 2)],
        vec![dec(20500, 4), dec(150, 2)],
        vec![dec(7250, 4), dec(150, 2)],
        vec![dec(1234560, 4), dec(150, 2)],
    ]);
    assert_eq!(interpret(&plan), expected);
}

/// A map needs at least one entry, and no entry has the empty name.
#[test]
fn test_construction_refuses_bad_computations() {
    // each case: the entries and a part of the message of the panic:
    let cases: Vec<(Vec<(&str, Value)>, &str)> = vec![
        (Vec::new(), "at least one"),
        (vec![("", disc_price())], "empty"),
    ];
    for (computations, message) in cases {
        let text: String = panic_message(|| Map::new(lineitem_relation(lineitem()), computations));
        assert!(text.contains(message), "{text}");
    }
}

/// A new column may have a qualified name such as `l.revenue`, as the query graph uses them.
#[test]
fn test_a_qualified_name_works_in_both_modes() {
    // the column is appended with DuckDB's values:
    let plan: Rc<Collect> = map_plan(lineitem(), vec![("l.revenue", disc_price())]);
    assert_eq!(interpret(&plan), lineitem_with(revenues()));
}

/// The map copies the caller's entries, so an entry added to them afterwards is not computed.
#[test]
fn test_changing_the_callers_dict_later_does_not_change_the_map() {
    // build the map from the caller's entries, then change them:
    let mut computations: Vec<(&str, Value)> = vec![("revenue", disc_price())];
    let computed: Rc<Map> = Map::new(lineitem_relation(lineitem()), computations.iter().cloned());
    computations.push(("extra", Value::constant(1)));

    // the map computes only revenue, one column after the columns of the table:
    assert_eq!(computed.names(), vec!["revenue"]);
    let plan: Rc<Collect> = Collect::new(computed);
    let rows: Vec<Vec<Scalar>> = interpret(&plan);
    assert_eq!(rows.len(), lineitem().len());
    for (result_row, input_row) in rows.iter().zip(lineitem()) {
        let input: Vec<Scalar> = input_row.into_values().collect();
        assert_eq!(result_row.len(), input.len() + 1);
        assert_eq!(result_row[..input.len()], input[..]);
    }
}

/// `dump` writes the computations in SQL, in one backtick span, separated by commas.
#[test]
fn test_dump_of_a_map_with_two_entries() {
    let plan: Rc<Collect> = map_plan(
        lineitem(),
        vec![
            ("disc_price", disc_price()),
            ("tax", Value::mul(col("l_extendedprice"), col("l_tax"))),
        ],
    );
    assert_eq!(
        plan.dump_text().lines().collect::<Vec<&str>>(),
        vec![
            "Collect",
            "  Map computing `disc_price = l_extendedprice * (1 - l_discount), tax = l_extendedprice * l_tax`",
            "    Relation(lineitem)",
        ]
    );
}

/// A map above a hash join gives the joined tuple with the revenue.
#[test]
fn test_compiling_a_map_above_a_join_twice_gives_the_same_code() {
    // the plan map(revenue)(orders join lineitem on o_key = l_quantity):
    let join: Rc<Shj> = Shj::new(
        Relation::new("orders", one_order()),
        lineitem_relation(lineitem()),
        &["o_key"],
        &["l_quantity"],
    );
    let plan: Rc<Collect> = Collect::new(Map::new(join, [("revenue", disc_price())]));

    // the probe tuple of lineitem, the build tuple of orders, then the revenue:
    let expected: Vec<Vec<Scalar>> = vec![vec![
        int(3),
        dec(10000, 2),
        dec(5, 2),
        dec(8, 2),
        int(3),
        text("1-URGENT"),
        dec(950000, 4),
    ]];
    assert_eq!(interpret(&plan), expected);
}

/// A name with quotes and a backslash works; a clash on such a name is named in the message.
#[test]
fn test_names_with_quotes_and_a_backslash() {
    let name: &str = "it's \"odd\" \\";

    // the column is appended:
    let expected: Vec<Vec<Scalar>> = lineitem_with(vec![
        vec![int(4)],
        vec![int(8)],
        vec![int(2)],
        vec![int(13)],
    ]);
    let computations = || vec![(name, Value::add(col("l_quantity"), 1))];
    assert_eq!(interpret(&map_plan(lineitem(), computations())), expected);

    // an input column with that name is a clash, and the message names it:
    let clashing: Vec<Tuple> = lineitem()
        .into_iter()
        .map(|mut tup| {
            tup.insert(name.to_string(), int(0));
            tup
        })
        .collect();
    assert!(panic_of(&map_plan(clashing, computations())).ends_with(name));
}

/// A column under a new name, a negation and a division give DuckDB's values; the negation of `0.00` is `0.00`.
#[test]
fn test_column_neg_and_div_give_duckdbs_typed_values() {
    // DuckDB's rows: the copy keeps the type, the negation the scale, the division gives a DOUBLE:
    let expected: Vec<Vec<Scalar>> = lineitem_with(vec![
        vec![dec(10000, 2), dec(-5, 2), float(33.333333333333336)],
        vec![dec(2050, 2), dec(-10, 2), float(2.9285714285714284)],
        vec![dec(725, 2), dec(0, 2), float(7.25)],
        vec![dec(123456, 2), dec(-7, 2), float(102.88)],
    ]);

    // the plan map(price, minus_discount, unit_price)(lineitem):
    let plan: Rc<Collect> = map_plan(
        lineitem(),
        vec![
            ("price", col("l_extendedprice")),
            ("minus_discount", Value::neg(col("l_discount"))),
            (
                "unit_price",
                Value::div(col("l_extendedprice"), col("l_quantity")),
            ),
        ],
    );
    assert_eq!(interpret(&plan), expected);
}

/// A division by a zero discount, which only the third tuple has, gives DuckDB's DOUBLE: `inf` for a price, NaN for
/// `0 / 0`.
#[test]
fn test_a_division_by_zero_gives_duckdbs_infinity_and_nan() {
    // DuckDB's rows: ratio is inf for the zero discount, nan is NaN there:
    let expected: Vec<Vec<Scalar>> = lineitem_with(vec![
        vec![float(2000.0), float(0.0)],
        vec![float(205.0), float(0.0)],
        vec![float(f64::INFINITY), float(f64::NAN)],
        vec![float(17636.571428571428), float(0.0)],
    ]);

    // the plan map(ratio = l_extendedprice / l_discount, nan = (l_discount - l_discount) / l_discount):
    let zero: Value = Value::sub(col("l_discount"), col("l_discount"));
    let plan: Rc<Collect> = map_plan(
        lineitem(),
        vec![
            (
                "ratio",
                Value::div(col("l_extendedprice"), col("l_discount")),
            ),
            ("nan", Value::div(zero, col("l_discount"))),
        ],
    );
    assert_eq!(interpret(&plan), expected);
}

/// A map whose expression is a date constant appends the date.
#[test]
fn test_a_date_constant_imports_datetime() {
    let cutoff: Date = Date::new(1994, 1, 1).expect("a valid date");
    let plan: Rc<Collect> = map_plan(lineitem(), vec![("cutoff", Value::constant(cutoff))]);

    // each row gets the date:
    let expected: Vec<Vec<Scalar>> = lineitem_with(vec![vec![Scalar::Date(cutoff)]; 4]);
    assert_eq!(interpret(&plan), expected);
}

/// A filter on the computed column gives DuckDB's rows.
#[test]
fn test_a_filter_over_a_map_gives_duckdbs_rows_and_imports_once() {
    // the plan filter(revenue > 50.00 * 1)(map(revenue, fee = 1.50)(lineitem)):
    let computed: Rc<Map> = Map::new(
        lineitem_relation(lineitem()),
        [
            ("revenue", disc_price()),
            ("fee", Value::constant(Decimal::new(150, 2))),
        ],
    );
    let threshold: Value = Value::mul(Decimal::new(5000, 2), 1);
    let plan: Rc<Collect> = Collect::new(Filter::new(
        computed,
        Predicate::gt(col("revenue"), threshold),
    ));

    // DuckDB's rows with a revenue above 50, with the fee after the revenue:
    let expected: Vec<Vec<Scalar>> = vec![
        vec![
            int(3),
            dec(10000, 2),
            dec(5, 2),
            dec(8, 2),
            dec(950000, 4),
            dec(150, 2),
        ],
        vec![
            int(12),
            dec(123456, 2),
            dec(7, 2),
            dec(4, 2),
            dec(11481408, 4),
            dec(150, 2),
        ],
    ];
    assert_eq!(interpret(&plan), expected);
}

/// A filter `ratio > 2` over a map that computes `ratio = num / den` keeps the rows whose ratio is NaN, e.g. `0.0 /
/// 0.0`, as DuckDB orders NaN above every other number.
#[test]
fn test_a_filter_keeps_a_nan_that_a_map_computed_as_duckdb() {
    // the plan filter(ratio > 2)(map(ratio = l_num / l_den)(lefts)):
    let computed: Rc<Map> = Map::new(
        Relation::new("lefts", lefts()),
        [("ratio", Value::div(col("l_num"), col("l_den")))],
    );
    let plan: Rc<Collect> = Collect::new(Filter::new(computed, Predicate::gt(col("ratio"), 2)));

    // DuckDB keeps the rows 1 (0 / 0) and 3 (nan / 1) with NaN and 2 with inf, but not 4 with 1.5 and 5 with 2.0:
    let expected: Vec<Vec<Scalar>> = vec![
        vec![int(1), float(0.0), float(0.0), int(1), float(f64::NAN)],
        vec![int(2), float(1.0), float(0.0), int(1), float(f64::INFINITY)],
        vec![int(3), float(f64::NAN), float(1.0), int(2), float(f64::NAN)],
    ];
    assert_eq!(interpret(&plan), expected);
}

/// A projection to the computed column and a sort by it give DuckDB's rows.
#[test]
fn test_project_and_sort_over_a_map_give_duckdbs_rows() {
    // the plan project(revenue)(map(revenue)(lineitem)):
    let computed: Rc<Map> = Map::new(lineitem_relation(lineitem()), [("revenue", disc_price())]);
    let plan: Rc<Collect> = Collect::new(Project::new(computed, &["revenue"]));

    // DuckDB's rows hold only the revenue:
    assert_eq!(interpret(&plan), revenues());

    // the plan sort(revenue DESC)(map(revenue)(lineitem)):
    let computed: Rc<Map> = Map::new(lineitem_relation(lineitem()), [("revenue", disc_price())]);
    let plan: Rc<Collect> = Collect::new(Sort::new(computed, vec![SortKey::new("revenue", true)]));

    // DuckDB's rows of SELECT *, revenue ORDER BY revenue DESC: the fourth row of lineitem first, then the others:
    let rows: Vec<Vec<Scalar>> = lineitem_with(revenues());
    let expected: Vec<Vec<Scalar>> = [3, 0, 1, 2].iter().map(|&i| rows[i].clone()).collect();
    assert_eq!(interpret(&plan), expected);
}

/// A map above a grouping computes a column from a sum, as DuckDB does.
#[test]
fn test_a_map_over_a_group_by_computes_from_the_aggregates() {
    // the plan map(twice = total * 2)(group by () sum(l_quantity) AS total (lineitem)):
    let grouped: Rc<GroupBy> = GroupBy::new(
        lineitem_relation(lineitem()),
        &[],
        vec![Aggregate::new(
            AggregateFunction::Sum,
            Some("l_quantity"),
            "total",
            false,
        )],
    );
    let plan: Rc<Collect> =
        Collect::new(Map::new(grouped, [("twice", Value::mul(col("total"), 2))]));

    // DuckDB's row: the sum 23 and the sum times 2:
    assert_eq!(interpret(&plan), vec![vec![int(23), int(46)]]);
}

/// A map on the build or the probe side of a hash join gives the joined rows.
#[test]
fn test_a_map_below_either_side_of_a_hash_join() {
    // the first row of lineitem with its revenue, and the order that joins with it:
    let mapped: Vec<Scalar> = lineitem_with(revenues()).remove(0);
    let order: Vec<Scalar> = vec![int(3), text("1-URGENT")];

    // map on the build side: the probe tuple of orders first:
    let items: Rc<Map> = Map::new(lineitem_relation(lineitem()), [("revenue", disc_price())]);
    let join: Rc<Shj> = Shj::new(
        items,
        Relation::new("orders", one_order()),
        &["l_quantity"],
        &["o_key"],
    );
    let expected: Vec<Scalar> = order.iter().chain(&mapped).cloned().collect();
    assert_eq!(interpret(&Collect::new(join)), vec![expected]);

    // map on the probe side: the probe tuple of lineitem first:
    let items: Rc<Map> = Map::new(lineitem_relation(lineitem()), [("revenue", disc_price())]);
    let join: Rc<Shj> = Shj::new(
        Relation::new("orders", one_order()),
        items,
        &["o_key"],
        &["l_quantity"],
    );
    let expected: Vec<Scalar> = mapped.iter().chain(&order).cloned().collect();
    assert_eq!(interpret(&Collect::new(join)), vec![expected]);
}

/// A map on the probe or the build side of a semi-join gives the matching rows.
#[test]
fn test_a_map_below_either_side_of_a_semi_join() {
    // map on the probe side: the first row of lineitem with its revenue is kept:
    let items: Rc<Map> = Map::new(lineitem_relation(lineitem()), [("revenue", disc_price())]);
    let join: Rc<SemiJ> = SemiJ::new(
        items,
        Relation::new("orders", one_order()),
        &["l_quantity"],
        &["o_key"],
        None,
    );
    let mapped: Vec<Scalar> = lineitem_with(revenues()).remove(0);
    assert_eq!(interpret(&Collect::new(join)), vec![mapped]);

    // map on the build side: the order is kept:
    let items: Rc<Map> = Map::new(lineitem_relation(lineitem()), [("revenue", disc_price())]);
    let join: Rc<SemiJ> = SemiJ::new(
        Relation::new("orders", one_order()),
        items,
        &["o_key"],
        &["l_quantity"],
        None,
    );
    assert_eq!(
        interpret(&Collect::new(join)),
        vec![vec![int(3), text("1-URGENT")]]
    );
}

/// A hash join on a column that a map below it computed gives DuckDB's rows, the map on the build or on the probe
/// side.
#[test]
fn test_a_hash_join_on_a_column_a_map_computed() {
    // orders whose keys match twice the quantity of lineitem's first two rows, and one key that matches none:
    let orders = || {
        vec![
            row(&[("o_key", int(14)), ("o_priority", text("2-HIGH"))]),
            row(&[("o_key", int(6)), ("o_priority", text("1-URGENT"))]),
            row(&[("o_key", int(5)), ("o_priority", text("3-MEDIUM"))]),
        ]
    };
    let twice = || {
        Map::new(
            lineitem_relation(lineitem()),
            [("twice", Value::mul(col("l_quantity"), 2))],
        )
    };

    // map on the build side: DuckDB's rows with the columns of orders first, in the order of orders:
    let join: Rc<Shj> = Shj::new(
        twice(),
        Relation::new("orders", orders()),
        &["twice"],
        &["o_key"],
    );
    let expected: Vec<Vec<Scalar>> = vec![
        vec![
            int(14),
            text("2-HIGH"),
            int(7),
            dec(2050, 2),
            dec(10, 2),
            dec(0, 2),
            int(14),
        ],
        vec![
            int(6),
            text("1-URGENT"),
            int(3),
            dec(10000, 2),
            dec(5, 2),
            dec(8, 2),
            int(6),
        ],
    ];
    assert_eq!(interpret(&Collect::new(join)), expected);

    // map on the probe side: DuckDB's rows with the columns of lineitem first, in the order of lineitem:
    let join: Rc<Shj> = Shj::new(
        Relation::new("orders", orders()),
        twice(),
        &["o_key"],
        &["twice"],
    );
    let expected: Vec<Vec<Scalar>> = vec![
        vec![
            int(3),
            dec(10000, 2),
            dec(5, 2),
            dec(8, 2),
            int(6),
            int(6),
            text("1-URGENT"),
        ],
        vec![
            int(7),
            dec(2050, 2),
            dec(10, 2),
            dec(0, 2),
            int(14),
            int(14),
            text("2-HIGH"),
        ],
    ];
    assert_eq!(interpret(&Collect::new(join)), expected);
}

/// A hash join on ratios that maps on both sides computed matches every NaN with every NaN, as DuckDB does, on a key
/// of one column and on a key of two columns.
#[test]
fn test_a_hash_join_matches_nan_with_nan_as_duckdb() {
    let nan: f64 = f64::NAN;
    let inf: f64 = f64::INFINITY;

    // one column: DuckDB joins the two NaNs of each side with each other, and also inf and 1.5; each row holds rights
    // with r_ratio, then lefts with l_ratio:
    let (left, right) = ratio_maps();
    let join: Rc<Shj> = Shj::new(left, right, &["l_ratio"], &["r_ratio"]);
    let expected: Vec<Vec<Scalar>> = [
        (11, inf, inf, 2, nan, 1, 0.0, 0.0, 1, nan),
        (13, 5.0, 0.0, 1, inf, 2, 1.0, 0.0, 1, inf),
        (11, inf, inf, 2, nan, 3, nan, 1.0, 2, nan),
        (12, 3.0, 2.0, 2, 1.5, 4, 3.0, 2.0, 1, 1.5),
        (10, nan, 2.0, 1, nan, 1, 0.0, 0.0, 1, nan),
        (10, nan, 2.0, 1, nan, 3, nan, 1.0, 2, nan),
    ]
    .iter()
    .map(
        |&(r_id, r_num, r_den, r_tag, r_ratio, l_id, l_num, l_den, l_tag, l_ratio)| {
            vec![
                int(r_id),
                float(r_num),
                float(r_den),
                int(r_tag),
                float(r_ratio),
                int(l_id),
                float(l_num),
                float(l_den),
                int(l_tag),
                float(l_ratio),
            ]
        },
    )
    .collect();
    assert_same_rows_in_any_order(&interpret(&Collect::new(join)), &expected);

    // two columns: the ratio and the tag must both match:
    let (left, right) = ratio_maps();
    let join: Rc<Shj> = Shj::new(left, right, &["l_ratio", "l_tag"], &["r_ratio", "r_tag"]);
    let expected: Vec<Vec<Scalar>> = vec![
        expected[4].clone(),
        expected[1].clone(),
        expected[2].clone(),
    ];
    assert_same_rows_in_any_order(&interpret(&Collect::new(join)), &expected);
}

/// A semi-join on ratios that maps on both sides computed keeps a left row with a NaN ratio, and an anti-join drops
/// it, as DuckDB's SEMI JOIN and ANTI JOIN do.
#[test]
fn test_semi_and_anti_joins_match_nan_with_nan_as_duckdb() {
    // each row of lefts with its ratio, as DuckDB computes it:
    let mapped: Vec<Vec<Scalar>> = [f64::NAN, f64::INFINITY, f64::NAN, 1.5, 2.0]
        .iter()
        .zip(lefts())
        .map(|(&ratio, tup)| tup.into_values().chain([float(ratio)]).collect())
        .collect();

    // semi-join: the rows 1 and 3 with NaN, 2 with inf and 4 with 1.5, but not 5 with 2.0:
    let (left, right) = ratio_maps();
    let semi: Rc<SemiJ> = SemiJ::new(left, right, &["l_ratio"], &["r_ratio"], None);
    assert_eq!(interpret(&Collect::new(semi)), mapped[..4].to_vec());

    // anti-join: only the row 5 with 2.0:
    let (left, right) = ratio_maps();
    let anti: Rc<AntiJ> = AntiJ::new(left, right, &["l_ratio"], &["r_ratio"], None);
    assert_eq!(interpret(&Collect::new(anti)), mapped[4..].to_vec());
}

/// An outer map that computes a column the inner map already computed panics, naming the column.
#[test]
fn test_a_map_that_names_a_column_of_a_map_below_is_a_value_error() {
    // the plan map(revenue)(map(revenue)(lineitem)):
    let inner: Rc<Map> = Map::new(lineitem_relation(lineitem()), [("revenue", disc_price())]);
    let plan: Rc<Collect> = Collect::new(Map::new(inner, [("revenue", Value::constant(0))]));
    assert!(panic_of(&plan).ends_with(": revenue"));
}

/// A map with two clashing columns, declared out of alphabetical order, names both sorted and separated by commas.
#[test]
fn test_several_clashes_are_named_sorted_and_the_same_in_both_modes() {
    let plan: Rc<Collect> = map_plan(
        lineitem(),
        vec![
            ("l_tax", Value::constant(0)),
            ("revenue", disc_price()),
            ("l_discount", Value::constant(0)),
        ],
    );
    assert!(panic_of(&plan).ends_with(": l_discount, l_tax"));
}

/// The names are checked on every tuple: if only the second tuple has the new column, the map panics after it pushed
/// the first tuple.
#[test]
fn test_a_clash_on_a_later_tuple_is_found() {
    // the second tuple already has the column revenue:
    let mut rows: Vec<Tuple> = lineitem();
    rows[1].insert("revenue".to_string(), dec(0, 2));
    let plan: Rc<Collect> = map_plan(rows, vec![("revenue", disc_price())]);

    // the map names the column, and the sink got the first tuple before:
    assert!(panic_of(&plan).ends_with(": revenue"));
    assert_eq!(plan.result().len(), 1);
}
