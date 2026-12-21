// Code generated from system/tests/query_processing/test_expressions.py. DO NOT EDIT.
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

//! Tests for expressions and predicates (Python: `system/tests/query_processing/test_expressions.py`).
//!
//! Only the interpreted side is ported: Python's checks of `compile`, `imports` and generated code have no
//! counterpart, as code generation is not ported. Where Python asks DuckDB at test time, the expected values are
//! literals computed with Python, whose test finds them equal to DuckDB's. A `TypeError` or `ValueError` of a
//! constructor is a panic.

use std::collections::HashSet;
use std::collections::hash_map::DefaultHasher;
use std::hash::{Hash, Hasher};
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::rc::Rc;

use explaindb::interfaces::query_processing::operators::Operator as _;
use explaindb::query_processing::expressions::{
    AggregateFunction, Expression, Like, Predicate, Tuple, Value, aggregates_in,
};
use explaindb::query_processing::operators::{Collect, Filter, Relation};
use explaindb::query_processing::predicates::{Date, Decimal};
use explaindb::query_processing::strings::LikePattern;
use explaindb::{Operator, Scalar};
use sha2::{Digest, Sha256};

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

/// The date `year`-`month`-`day`.
fn date(year: i32, month: u32, day: u32) -> Date {
    Date::new(year, month, day).expect("a valid date")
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

/// The hash of a value, to check that equal expressions hash alike.
fn hash_of<T: Hash>(value: &T) -> u64 {
    let mut hasher: DefaultHasher = DefaultHasher::new();
    value.hash(&mut hasher);
    hasher.finish()
}

/// Asserts that a computation panics (Python: raises a `TypeError` or a `ValueError`).
fn assert_panics<T>(computation: impl FnOnce() -> T) {
    assert!(catch_unwind(AssertUnwindSafe(computation)).is_err());
}

/// The message of a computation that panicked, written with or without arguments.
fn panic_message<T>(result: std::thread::Result<T>) -> String {
    let Err(payload) = result else {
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

/// Evaluates a value on a row that gives no error.
fn value_of(value: &Value, tuple: &Tuple) -> Scalar {
    value.evaluate(tuple).expect("no query error")
}

/// Evaluates a predicate on a row that gives no error.
fn holds(predicate: &Predicate, tuple: &Tuple) -> bool {
    predicate.evaluate(tuple).expect("no query error")
}

/// The value of a predicate in SQL's three-valued logic, from its two tests: `Some(true)` for TRUE, `Some(false)` for
/// FALSE, `None` for UNKNOWN (Python: `truth_value`, interpreted).
///
/// # Panics
///
/// If both tests are true, which no predicate may be.
fn truth_value(predicate: &Predicate, tuple: &Tuple) -> Option<bool> {
    let is_true: bool = holds(predicate, tuple);
    let is_false: bool = predicate.evaluate_false(tuple).expect("no query error");
    assert!(!(is_true && is_false), "{predicate} is both TRUE and FALSE");
    if is_true {
        Some(true)
    } else if is_false {
        Some(false)
    } else {
        None
    }
}

/// A truth value written as a letter: `T` for TRUE, `F` for FALSE, `U` for UNKNOWN (DuckDB's NULL).
fn letter(value: Option<bool>) -> char {
    match value {
        Some(true) => 'T',
        Some(false) => 'F',
        None => 'U',
    }
}

/// The LIKE of a predicate built by `Predicate::like` or `Predicate::like_escape`.
fn like_of(predicate: &Predicate) -> &Like {
    match predicate {
        Predicate::Like(like) => like,
        other => panic!("{other:?} is no LIKE"),
    }
}

/// A child that is a value, cloned.
fn value_child(expression: Expression<'_>) -> Value {
    match expression {
        Expression::Value(value) => value.clone(),
        Expression::Predicate(predicate) => panic!("{predicate:?} is no value"),
    }
}

/// The comparison of the given operator (Python: the classes `Eq`, `Ne`, `Lt`, `Lte`, `Gt`, `Gte`).
fn comparison(operator: Operator, left: Value, right: Value) -> Predicate {
    match operator {
        Operator::Eq => Predicate::eq(left, right),
        Operator::Ne => Predicate::ne(left, right),
        Operator::Lt => Predicate::lt(left, right),
        Operator::Le => Predicate::lte(left, right),
        Operator::Gt => Predicate::gt(left, right),
        Operator::Ge => Predicate::gte(left, right),
    }
}

/// The six comparison operators with their SQL symbols.
const OPERATORS: [(Operator, &str); 6] = [
    (Operator::Eq, "="),
    (Operator::Ne, "<>"),
    (Operator::Lt, "<"),
    (Operator::Le, "<="),
    (Operator::Gt, ">"),
    (Operator::Ge, ">="),
];

// TestEvaluate: evaluating expressions on a row.

/// A column gives the value of the row, a constant gives its own value.
#[test]
fn test_column_and_constant() {
    let tuple: Tuple = row(&[("price", int(7)), ("name", text("Ada"))]);
    assert_eq!(value_of(&col("price"), &tuple), int(7));
    assert_eq!(value_of(&Value::constant("Bob"), &tuple), text("Bob"));
}

/// Each comparison compares the two operands as Python does (Python: `TestEvaluate.test_comparisons`).
#[test]
fn test_evaluate_comparisons() {
    let tuple: Tuple = row(&[("price", int(10))]);

    // every comparison of price = 10 with 10 and with 11:
    let expected: Vec<(Predicate, bool)> = vec![
        (Predicate::eq(col("price"), 10), true),
        (Predicate::eq(col("price"), 11), false),
        (Predicate::ne(col("price"), 10), false),
        (Predicate::ne(col("price"), 11), true),
        (Predicate::lt(col("price"), 10), false),
        (Predicate::lt(col("price"), 11), true),
        (Predicate::lte(col("price"), 10), true),
        (Predicate::lte(col("price"), 9), false),
        (Predicate::gt(col("price"), 10), false),
        (Predicate::gt(col("price"), 9), true),
        (Predicate::gte(col("price"), 10), true),
        (Predicate::gte(col("price"), 11), false),
    ];
    for (predicate, result) in expected {
        assert_eq!(holds(&predicate, &tuple), result, "{predicate:?}");
    }
}

/// A plain value given as operand of a comparison is wrapped into a constant.
#[test]
fn test_plain_operand_becomes_constant() {
    // both sides of a comparison may be plain values:
    let Predicate::Comparison(_, left, right) = Predicate::lt(3, col("price")) else {
        panic!("no comparison");
    };
    assert_eq!(left, Value::constant(3));
    assert_eq!(right, col("price"));
}

/// And, Or, Not and IsNull combine and test values as in Python.
#[test]
fn test_connectives_and_is_null() {
    let tuple: Tuple = row(&[("price", int(10)), ("discount", Scalar::None)]);
    let cheap: Predicate = Predicate::lt(col("price"), 20);
    let expensive: Predicate = Predicate::gt(col("price"), 100);

    // And needs all parts, Or one part:
    let both: Predicate = Predicate::and(vec![cheap.clone(), expensive.clone()]);
    assert!(!holds(&both, &tuple));
    let cheap_not_expensive: Predicate =
        Predicate::and(vec![cheap.clone(), Predicate::negate(expensive.clone())]);
    assert!(holds(&cheap_not_expensive, &tuple));
    assert!(holds(
        &Predicate::or(vec![cheap.clone(), expensive.clone()]),
        &tuple
    ));
    let neither: Predicate = Predicate::or(vec![expensive, Predicate::negate(cheap)]);
    assert!(!holds(&neither, &tuple));

    // IsNull is true only for None:
    assert!(holds(&Predicate::is_null(col("discount")), &tuple));
    assert!(!holds(&Predicate::is_null(col("price")), &tuple));
}

/// And and Or with one part give that part's value; with three parts they combine all three.
#[test]
fn test_connectives_of_one_and_three_parts() {
    let a: Predicate = Predicate::lt(col("a"), 1);
    let b: Predicate = Predicate::gt(col("b"), 2);
    let c: Predicate = Predicate::eq(col("c"), 3);
    let three: Vec<Predicate> = vec![a.clone(), b, c];

    // rows where only the third part decides:
    let cases: Vec<(Predicate, Tuple, bool)> = vec![
        (Predicate::and(vec![a.clone()]), row(&[("a", int(0))]), true),
        (Predicate::or(vec![a]), row(&[("a", int(5))]), false),
        (
            Predicate::and(three.clone()),
            row(&[("a", int(0)), ("b", int(3)), ("c", int(3))]),
            true,
        ),
        (
            Predicate::and(three.clone()),
            row(&[("a", int(0)), ("b", int(3)), ("c", int(4))]),
            false,
        ),
        (
            Predicate::or(three.clone()),
            row(&[("a", int(5)), ("b", int(0)), ("c", int(3))]),
            true,
        ),
        (
            Predicate::or(three),
            row(&[("a", int(5)), ("b", int(0)), ("c", int(4))]),
            false,
        ),
    ];
    for (predicate, tuple, result) in cases {
        assert_eq!(
            holds(&predicate, &tuple),
            result,
            "{predicate} on {tuple:?}"
        );
    }
}

// TestNanAndNone: comparisons of NaN and None follow DuckDB.

/// Two columns that hold NaN are equal, as DuckDB's NaN equals NaN.
#[test]
fn test_two_nans_are_equal() {
    let tuple: Tuple = row(&[("x", float(f64::NAN)), ("y", float(-f64::NAN))]);
    assert!(holds(&Predicate::eq(col("x"), col("y")), &tuple));
    assert!(!holds(&Predicate::ne(col("x"), col("y")), &tuple));
}

/// A comparison with None (NULL) is false for every operator, also None against None or a NaN, as DuckDB's comparison
/// with NULL is NULL and keeps no row.
#[test]
fn test_a_comparison_with_none_is_false_as_in_duckdb() {
    let cases: Vec<(Predicate, Tuple)> = vec![
        (Predicate::eq(col("x"), 1), row(&[("x", Scalar::None)])),
        (Predicate::ne(col("x"), 1), row(&[("x", Scalar::None)])),
        (
            Predicate::eq(col("x"), col("y")),
            row(&[("x", Scalar::None), ("y", Scalar::None)]),
        ),
        (
            Predicate::eq(col("x"), col("y")),
            row(&[("x", Scalar::None), ("y", float(f64::NAN))]),
        ),
        (Predicate::lt(col("x"), 1), row(&[("x", Scalar::None)])),
        (
            Predicate::gt(col("x"), col("y")),
            row(&[("x", float(f64::NAN)), ("y", Scalar::None)]),
        ),
    ];
    for (predicate, tuple) in cases {
        assert!(!holds(&predicate, &tuple), "{predicate} on {tuple:?}");
    }
}

/// The value Null is None: arithmetic over it is None, a comparison with it false.
#[test]
fn test_null_is_none_in_arithmetic_and_comparisons() {
    let tuple: Tuple = row(&[("x", int(2))]);

    // Null itself, arithmetic over it and its negation are None:
    for value in [
        Value::Null,
        Value::add(col("x"), Value::Null),
        Value::mul(Value::Null, 2),
        Value::neg(Value::Null),
    ] {
        assert_eq!(value_of(&value, &tuple), Scalar::None, "{value}");
    }

    // a comparison with it is false, also = and <>:
    for predicate in [
        Predicate::eq(col("x"), Value::Null),
        Predicate::ne(Value::Null, col("x")),
    ] {
        assert!(!holds(&predicate, &tuple), "{predicate}");
    }
}

/// Null is written NULL in SQL and `Null()` as its Debug text; every Null equals every other, no constant.
#[test]
fn test_null_text_and_equality() {
    assert_eq!(Predicate::gt(col("x"), Value::Null).to_string(), "x > NULL");
    assert_eq!(format!("{:?}", Value::Null), "Null()");
    assert_eq!(Value::Null, Value::Null);
    assert_eq!(hash_of(&Value::Null), hash_of(&Value::Null));
    assert_ne!(Value::Null, Value::constant(0));
}

// TestThreeValuedLogic: predicates follow SQL's three-valued logic as DuckDB does.

/// The row that makes the leaves TRUE, FALSE and UNKNOWN.
fn three_valued_row() -> Tuple {
    row(&[("t", int(1)), ("f", int(0)), ("u", Scalar::None)])
}

/// The leaves TRUE, FALSE and UNKNOWN over [`three_valued_row`].
fn leaves() -> [Predicate; 3] {
    [
        Predicate::eq(col("t"), 1),
        Predicate::eq(col("f"), 1),
        Predicate::eq(col("u"), 1),
    ]
}

/// Every leaf, every leaf under NOT, every AND and OR of two of these, NOT of every such connective, and five nested
/// formulas, in the order of Python's `formulas`.
fn formulas() -> Vec<Predicate> {
    let [true_leaf, false_leaf, unknown] = leaves();
    let mut units: Vec<Predicate> = leaves().to_vec();
    units.extend(leaves().into_iter().map(Predicate::negate));
    let mut result: Vec<Predicate> = units.clone();
    for left in &units {
        for right in &units {
            result.push(Predicate::and(vec![left.clone(), right.clone()]));
            result.push(Predicate::or(vec![left.clone(), right.clone()]));
        }
    }

    // NOT over a connective, twice NOT, and connectives of three parts:
    let negated: Vec<Predicate> = result
        .iter()
        .filter(|predicate| matches!(predicate, Predicate::And(_) | Predicate::Or(_)))
        .map(|predicate| Predicate::negate(predicate.clone()))
        .collect();
    result.extend(negated);
    result.extend([
        Predicate::negate(Predicate::negate(unknown.clone())),
        Predicate::negate(Predicate::negate(false_leaf.clone())),
        Predicate::and(vec![true_leaf.clone(), unknown.clone(), false_leaf.clone()]),
        Predicate::or(vec![false_leaf.clone(), unknown.clone(), true_leaf.clone()]),
        Predicate::negate(Predicate::and(vec![
            unknown,
            Predicate::or(vec![false_leaf, Predicate::negate(true_leaf)]),
        ])),
    ]);
    result
}

/// NOT, AND and OR over TRUE, FALSE and UNKNOWN, also nested, give DuckDB's value.
#[test]
fn test_truth_tables_of_not_and_or_as_duckdb() {
    // DuckDB's values of the formulas in their order:
    let expected: &str = concat!(
        "TFUFTUTTFTUTFTTTUTFTFFFUFFFTFUUTFUUUFUUTUUFTFFFUFFFTFUTTFTUTFTTTUTUTFUUUFUUTUUFFTFUFTFFFUFTFTTTUTTTFTUUFTUUU",
        "TUUFUUTFTTTUTTTFTUFFTFUFTFFFUFUFTUUUTUUFUUUFFTT",
    );
    let formulas: Vec<Predicate> = formulas();
    assert_eq!(formulas.len(), expected.len());

    // every formula gives DuckDB's value:
    let tuple: Tuple = three_valued_row();
    for (predicate, value) in formulas.iter().zip(expected.chars()) {
        assert_eq!(letter(truth_value(predicate, &tuple)), value, "{predicate}");
    }

    // all three values occur:
    for value in ['T', 'F', 'U'] {
        assert!(expected.contains(value));
    }
}

/// Every comparison with NULL on either side, or on both, is UNKNOWN, also under NOT.
#[test]
fn test_every_comparison_with_null_is_unknown() {
    let sides: Vec<(Value, Value)> = vec![
        (col("x"), Value::Null),
        (Value::Null, col("x")),
        (col("u"), col("x")),
        (col("u"), col("u")),
        (col("n"), col("u")),
    ];
    let tuple: Tuple = row(&[("x", int(1)), ("u", Scalar::None), ("n", float(f64::NAN))]);
    for (operator, _) in OPERATORS {
        for (left, right) in &sides {
            let predicate: Predicate = comparison(operator, left.clone(), right.clone());
            assert_eq!(truth_value(&predicate, &tuple), None, "{predicate}");
            let negated: Predicate = Predicate::negate(predicate);
            assert_eq!(truth_value(&negated, &tuple), None, "{negated}");
        }
    }
}

/// Without NULL, a comparison is TRUE or FALSE and its NOT the opposite, also with NaN and with a DECIMAL against a
/// DOUBLE, as DuckDB compares them.
#[test]
fn test_comparisons_without_null_are_true_or_false() {
    let values: [Scalar; 6] = [
        int(1),
        int(2),
        float(f64::NAN),
        float(f64::INFINITY),
        dec(10, 2),
        float(0.1),
    ];
    // DuckDB's values for every left value, right value and operator, in this order:
    let expected: &str = concat!(
        "TFFTFTFTTTFFFTTTFFFTTTFFFTFFTTFTFFTTFTFFTTTFFTFTFTTTFFFTTTFFFTFFTTFTFFTTFTFFTTFTFFTTTFFTFTFTFFTTFTFFTTFTFF",
        "TTFTFFTTFTFFTTFTTTFFTFFTFTFTFFTTFTFFTTFTTTFFFTTTFFFTTTFFFTTTFFTFFTFTTFFTFTFTTTFFFTTTFFFTTTFFFTTTFFTFFTFTTFFTFT",
    );
    let mut letters = expected.chars();
    for left in &values {
        for right in &values {
            for (operator, symbol) in OPERATORS {
                let value: bool = letters.next() == Some('T');
                let tuple: Tuple = row(&[("a", left.clone()), ("b", right.clone())]);
                let predicate: Predicate = comparison(operator, col("a"), col("b"));

                // the comparison is DuckDB's value, its NOT the opposite:
                let case: String = format!("{left:?} {symbol} {right:?}");
                assert_eq!(truth_value(&predicate, &tuple), Some(value), "{case}");
                let negated: Predicate = Predicate::negate(predicate);
                assert_eq!(truth_value(&negated, &tuple), Some(!value), "NOT {case}");
            }
        }
    }
    assert_eq!(letters.next(), None);
}

/// LIKE over NULL is UNKNOWN, also NOT LIKE; over a string it is TRUE or FALSE; another value panics in both tests.
#[test]
fn test_like_of_null_is_unknown() {
    let like: Predicate = Predicate::like(col("s"), "a%");
    let negated: Predicate = Predicate::negate(like.clone());
    for (value, expected) in [
        (Scalar::None, None),
        (text("abc"), Some(true)),
        (text("xyz"), Some(false)),
    ] {
        let tuple: Tuple = row(&[("s", value)]);
        assert_eq!(truth_value(&like, &tuple), expected);
        assert_eq!(truth_value(&negated, &tuple), expected.map(|v| !v));
    }
    assert_panics(|| like.evaluate_false(&row(&[("s", int(5))])));
}

/// LIKE with a pattern that is no constant is UNKNOWN when the value or the pattern is NULL, also NOT LIKE; otherwise
/// TRUE or FALSE.
#[test]
fn test_like_with_a_null_pattern_is_unknown() {
    let like: Predicate = Predicate::like(col("s"), col("p"));
    let negated: Predicate = Predicate::negate(like.clone());
    let cases: Vec<(Tuple, Option<bool>)> = vec![
        (row(&[("s", text("abc")), ("p", Scalar::None)]), None),
        (row(&[("s", Scalar::None), ("p", text("a%"))]), None),
        (row(&[("s", text("abc")), ("p", text("a%"))]), Some(true)),
        (row(&[("s", text("xyz")), ("p", text("a%"))]), Some(false)),
    ];
    for (tuple, expected) in cases {
        assert_eq!(truth_value(&like, &tuple), expected, "{tuple:?}");
        assert_eq!(
            truth_value(&negated, &tuple),
            expected.map(|v| !v),
            "{tuple:?}"
        );
    }
}

/// IS NULL is TRUE or FALSE over any value, a column, NULL, arithmetic, a CASE or an aggregate's column, and IS NOT
/// NULL the opposite.
#[test]
fn test_is_null_is_never_unknown() {
    let tuple: Tuple = row(&[
        ("x", int(1)),
        ("u", Scalar::None),
        ("count(*)", int(0)),
        ("max(x)", Scalar::None),
    ]);
    let big: Predicate = Predicate::gt(col("x"), 5);
    let cases: Vec<(Value, bool)> = vec![
        (col("x"), false),
        (col("u"), true),
        (Value::Null, true),
        (Value::constant(5), false),
        (Value::add(col("x"), col("u")), true),
        (Value::mul(col("x"), 2), false),
        (Value::case(vec![(big.clone(), col("x"))], None), true),
        (
            Value::case(vec![(big, col("x"))], Some(Value::constant(0))),
            false,
        ),
        (
            Value::aggregate_call(AggregateFunction::Count, None, false),
            false,
        ),
        (
            Value::aggregate_call(AggregateFunction::Max, Some(col("x")), false),
            true,
        ),
    ];
    for (value, expected) in cases {
        let is_null: Predicate = Predicate::is_null(value);
        assert_eq!(truth_value(&is_null, &tuple), Some(expected), "{is_null}");
        let is_not_null: Predicate = Predicate::negate(is_null);
        assert_eq!(
            truth_value(&is_not_null, &tuple),
            Some(!expected),
            "{is_not_null}"
        );
    }
}

/// The NOT of IS NULL is written IS NOT NULL; arithmetic is put in parentheses.
#[test]
fn test_is_not_null_text() {
    let is_null = |value: Value| Predicate::is_null(value);
    assert_eq!(
        Predicate::negate(is_null(col("x"))).to_string(),
        "x IS NOT NULL"
    );
    assert_eq!(
        Predicate::negate(is_null(Value::add(col("x"), 1))).to_string(),
        "(x + 1) IS NOT NULL"
    );
    assert_eq!(
        is_null(Value::mul(col("x"), 2)).to_string(),
        "(x * 2) IS NULL"
    );
    assert_eq!(
        Predicate::negate(Predicate::negate(is_null(col("x")))).to_string(),
        "NOT (x IS NOT NULL)"
    );
}

/// A condition that is UNKNOWN, also NOT of UNKNOWN, does not choose its branch, as in DuckDB, whose
/// `CASE WHEN NULL = 1 THEN 1 WHEN NOT (NULL = 1) THEN 2 ELSE 3 END` is 3.
#[test]
fn test_case_takes_a_branch_only_if_its_condition_is_true() {
    let unknown: Predicate = Predicate::eq(col("u"), 1);
    let case: Value = Value::case(
        vec![
            (unknown.clone(), Value::constant(1)),
            (Predicate::negate(unknown), Value::constant(2)),
        ],
        Some(Value::constant(3)),
    );
    assert_eq!(value_of(&case, &three_valued_row()), int(3));
}

// TestSql: the SQL text that Display gives.

/// Comparisons use the SQL operators, so Eq is = and Ne is <> (Python: `TestSql.test_comparisons`).
#[test]
fn test_sql_comparisons() {
    assert_eq!(Predicate::lt(col("price"), 10).to_string(), "price < 10");
    assert_eq!(Predicate::eq(col("price"), 10).to_string(), "price = 10");
    assert_eq!(Predicate::ne(col("price"), 10).to_string(), "price <> 10");
    assert_eq!(Predicate::lte(col("a"), col("b")).to_string(), "a <= b");
    assert_eq!(Predicate::is_null(col("x")).to_string(), "x IS NULL");
}

/// And, Or and Not use the SQL keywords; nested connectives are put in parentheses.
#[test]
fn test_connectives() {
    let a: Predicate = Predicate::lt(col("a"), 1);
    let b: Predicate = Predicate::gt(col("b"), 2);
    let nested: Predicate = Predicate::and(vec![a.clone(), Predicate::or(vec![a, b.clone()])]);
    assert_eq!(nested.to_string(), "a < 1 AND (a < 1 OR b > 2)");
    assert_eq!(Predicate::negate(b).to_string(), "NOT (b > 2)");
}

/// Constants are SQL literals: strings quoted with '' doubled, dates as DATE '…', decimals as text.
#[test]
fn test_constants() {
    assert_eq!(Value::constant("O'Brien").to_string(), "'O''Brien'");
    assert_eq!(
        Value::constant(date(1994, 1, 1)).to_string(),
        "DATE '1994-01-01'"
    );
    assert_eq!(Value::constant(Decimal::new(5, 2)).to_string(), "0.05");
    assert_eq!(Value::constant(2.5).to_string(), "2.5");
}

// TestColumnsAndImports: the columns an expression reads.

/// `columns` collects the names of all columns in the tree, without constants.
#[test]
fn test_columns() {
    let predicate: Predicate = Predicate::and(vec![
        Predicate::lt(col("price"), 10),
        Predicate::or(vec![
            Predicate::eq(col("flag"), "R"),
            Predicate::negate(Predicate::is_null(col("discount"))),
        ]),
        Predicate::gt(col("price"), col("tax")),
    ]);
    let names: Vec<String> = predicate.columns().into_iter().collect();
    assert_eq!(names, ["discount", "flag", "price", "tax"]);
    assert!(Value::constant(1).columns().is_empty());
}

// TestReprEqualityHash: Debug, equality and hash of expressions.

/// Debug shows the class names and the Debug texts of the operands (Python: `TestReprEqualityHash.test_repr`).
#[test]
fn test_expression_repr() {
    assert_eq!(
        format!("{:?}", Predicate::lt(col("price"), 10)),
        "Lt(Column(\"price\"), Constant(10))"
    );
    let nested: Predicate = Predicate::negate(Predicate::and(vec![
        Predicate::is_null(col("x")),
        Predicate::eq(col("y"), "a"),
    ]));
    assert_eq!(
        format!("{nested:?}"),
        "Not(And(IsNull(Column(\"x\")), Eq(Column(\"y\"), Constant(\"a\"))))"
    );
}

/// Expressions built the same way are equal and hash alike; type and kind of the node count (Python:
/// `TestReprEqualityHash.test_equality_and_hash`).
#[test]
fn test_expression_equality_and_hash() {
    // the same tree twice is equal and has the same hash:
    let build = || {
        Predicate::and(vec![
            Predicate::lt(col("price"), 10),
            Predicate::negate(Predicate::is_null(col("x"))),
        ])
    };
    let (first, second): (Predicate, Predicate) = (build(), build());
    assert_eq!(first, second);
    assert_eq!(hash_of(&first), hash_of(&second));

    // a constant of another type, another operator or another column differs:
    assert_ne!(Value::constant(1), Value::constant(1.0));
    assert_ne!(
        Predicate::lt(col("price"), 10),
        Predicate::lte(col("price"), 10)
    );
    assert_ne!(
        Predicate::lt(col("price"), 10),
        Predicate::lt(col("cost"), 10)
    );
    assert_ne!(
        Predicate::and(vec![first.clone()]),
        Predicate::or(vec![first])
    );
}

/// Predicates can be kept in a set, where equal predicates count once.
#[test]
fn test_usable_in_a_set() {
    let predicates: HashSet<Predicate> = HashSet::from([
        Predicate::lt(col("price"), 10),
        Predicate::lt(col("price"), 10),
        Predicate::lt(col("price"), 10.0),
        Predicate::eq(col("flag"), "R"),
    ]);
    assert_eq!(predicates.len(), 3);
    assert!(predicates.contains(&Predicate::eq(col("flag"), "R")));
}

/// Decimal constants are equal if Python's == says so, e.g. 1.0 and 1.00, and hash alike. Python's `Decimal("-0.0")`
/// is a positive zero in Rust, which has no negative decimal zero.
#[test]
fn test_equal_values_of_one_type() {
    let pairs: [(Value, Value); 2] = [
        (
            Value::constant(Decimal::new(0, 1)),
            Value::constant(Decimal::new(0, 2)),
        ),
        (
            Value::constant(Decimal::new(10, 1)),
            Value::constant(Decimal::new(100, 2)),
        ),
    ];
    for (first, second) in pairs {
        assert_eq!(first, second);
        assert_eq!(hash_of(&first), hash_of(&second), "{first:?} {second:?}");
    }
}

/// `0.0` and `-0.0` constants differ and hash differently, as `1 / -0.0` is `-inf` in DuckDB.
#[test]
fn test_float_constants_of_different_sign_differ() {
    // the float zeros differ, also inside a comparison:
    assert_ne!(Value::constant(0.0), Value::constant(-0.0));
    assert_ne!(
        hash_of(&Value::constant(0.0)),
        hash_of(&Value::constant(-0.0))
    );
    assert_ne!(Predicate::gt(col("r"), 0.0), Predicate::gt(col("r"), -0.0));
    assert_eq!(Value::constant(-0.0), Value::constant(-0.0));
    assert_eq!(
        hash_of(&Value::constant(-0.0)),
        hash_of(&Value::constant(-0.0))
    );
}

// TestQualifiedColumn: columns of one relation of a query, named `relation.column`.

/// A qualified column reads the row under the name `relation.column`.
#[test]
fn test_name_evaluate_and_compile() {
    // the parts and the name that joins them with a dot:
    let column: Value = Value::qualified_column("c", "name");
    let Value::QualifiedColumn(parts) = &column else {
        panic!("no qualified column");
    };
    assert_eq!(
        (parts.relation(), parts.column(), parts.name()),
        ("c", "name", "c.name")
    );

    // a row of a join holds the column under its qualified name:
    let tuple: Tuple = row(&[("c.name", text("Ada")), ("n.name", text("FRANCE"))]);
    assert_eq!(value_of(&column, &tuple), text("Ada"));
    assert_eq!(column.columns().into_iter().collect::<Vec<_>>(), ["c.name"]);
}

/// Display gives the column as in SQL, also inside a comparison.
#[test]
fn test_str() {
    assert_eq!(Value::qualified_column("n1", "name").to_string(), "n1.name");
    let join: Predicate = Predicate::eq(
        Value::qualified_column("n1", "id"),
        Value::qualified_column("c", "nation_id"),
    );
    assert_eq!(join.to_string(), "n1.id = c.nation_id");
}

/// Debug names the kind and both parts, so it differs from that of a plain column of the same name (Python:
/// `TestQualifiedColumn.test_repr`).
#[test]
fn test_qualified_column_repr() {
    assert_eq!(
        format!("{:?}", Value::qualified_column("n1", "name")),
        "QualifiedColumn(\"n1\", \"name\")"
    );
}

/// Qualified columns with equal parts are equal; a plain column of the same name is not (Python:
/// `TestQualifiedColumn.test_equality_and_hash`).
#[test]
fn test_qualified_column_equality_and_hash() {
    // equal parts give equal columns with equal hashes:
    let qualified = || Value::qualified_column("c", "id");
    assert_eq!(qualified(), qualified());
    assert_eq!(hash_of(&qualified()), hash_of(&qualified()));
    assert_ne!(qualified(), Value::qualified_column("o", "id"));

    // a plain column named "c.id" differs, from both sides of ==:
    assert_ne!(qualified(), col("c.id"));
    assert_ne!(col("c.id"), qualified());
    assert_eq!(HashSet::from([qualified(), col("c.id")]).len(), 2);
}

/// A comparison on a plain column named `a.x` differs from the same comparison on the qualified `a.x`.
#[test]
fn test_inequality_inside_a_comparison() {
    let plain: Predicate = Predicate::eq(col("a.x"), 1);
    let qualified: Predicate = Predicate::eq(Value::qualified_column("a", "x"), 1);
    assert_ne!(plain, qualified);
    assert_ne!(qualified, plain);
    assert_eq!(HashSet::from([plain, qualified]).len(), 2);
}

/// A relation or column part that does not match `[a-z_][a-z0-9_]*` is refused; parts that are no string do not
/// compile.
#[test]
fn test_invalid_parts() {
    // every bad part, given once as the relation and once as the column:
    for part in ["N1", "n.1", "", "1n"] {
        let relation = catch_unwind(|| Value::qualified_column(part, "name"));
        let message: String = panic_message(relation);
        assert!(message.contains(&format!("relation name {part:?} does not match")));
        let column = catch_unwind(|| Value::qualified_column("n1", part));
        let message: String = panic_message(column);
        assert!(message.contains(&format!("column name {part:?} does not match")));
    }
}

// TestAggregateCall: above the grouping an aggregate call reads the column of the aggregate.

/// The call `function(argument)`, without DISTINCT.
fn call(function: AggregateFunction, argument: Option<Value>) -> Value {
    Value::aggregate_call(function, argument, false)
}

/// The text is SQL, and evaluating reads the column named by the text.
#[test]
fn test_text_evaluate_and_compile() {
    let total: Value = call(
        AggregateFunction::Sum,
        Some(Value::add(Value::qualified_column("o", "total"), 1)),
    );
    let count: Value = call(AggregateFunction::Count, None);
    assert_eq!(total.to_string(), "sum(o.total + 1)");
    assert_eq!(count.to_string(), "count(*)");

    // the row above the grouping holds the aggregates under their texts:
    let tuple: Tuple = row(&[("sum(o.total + 1)", dec(350, 2)), ("count(*)", int(2))]);
    assert_eq!(value_of(&total, &tuple), dec(350, 2));
    assert_eq!(value_of(&count, &tuple), int(2));
}

/// The call reads its own column; its child is the argument.
#[test]
fn test_columns_children_and_imports() {
    let argument: Value = Value::add(Value::qualified_column("o", "total"), Decimal::new(15, 1));
    let average: Value = call(AggregateFunction::Avg, Some(argument.clone()));
    let own: Vec<String> = vec!["avg(o.total + 1.5)".to_string()];
    assert_eq!(average.columns().into_iter().collect::<Vec<_>>(), own);
    assert_eq!(average.children(), [Expression::Value(&argument)]);
    assert!(call(AggregateFunction::Count, None).children().is_empty());

    // arithmetic over a call reads the call's column:
    assert_eq!(
        Value::add(average, 1)
            .columns()
            .into_iter()
            .collect::<Vec<_>>(),
        own
    );
}

/// Calls are equal if function and argument are equal (Python: `TestAggregateCall.test_repr_equality_and_hash`).
#[test]
fn test_aggregate_call_repr_equality_and_hash() {
    let column = || Value::qualified_column("o", "id");
    let max = || call(AggregateFunction::Max, Some(column()));
    assert_eq!(
        format!("{:?}", max()),
        "AggregateCall(\"max\", QualifiedColumn(\"o\", \"id\"))"
    );
    assert_eq!(max(), max());
    assert_eq!(hash_of(&max()), hash_of(&max()));
    assert_ne!(max(), call(AggregateFunction::Min, Some(column())));
    assert_ne!(
        call(AggregateFunction::Count, Some(column())),
        call(AggregateFunction::Count, None)
    );
    assert_ne!(max(), column());
}

/// `count(DISTINCT x)` reads the column named by its text, differs from `count(x)`, every function of a value may be
/// distinct, and `count(*)` may not.
#[test]
fn test_distinct_count() {
    let column = || Value::qualified_column("o", "id");
    let distinct = || Value::aggregate_call(AggregateFunction::Count, Some(column()), true);

    // the text, the Debug text and the column read above the grouping:
    assert_eq!(distinct().to_string(), "count(DISTINCT o.id)");
    assert_eq!(
        format!("{:?}", distinct()),
        "AggregateCall(\"count\", QualifiedColumn(\"o\", \"id\"), distinct=True)"
    );
    let tuple: Tuple = row(&[("count(DISTINCT o.id)", int(4))]);
    assert_eq!(value_of(&distinct(), &tuple), int(4));

    // equal to the same distinct count only:
    assert_eq!(distinct(), distinct());
    assert_eq!(hash_of(&distinct()), hash_of(&distinct()));
    assert_ne!(distinct(), call(AggregateFunction::Count, Some(column())));

    // every other function of a value can be distinct, too, and is written so:
    for function in [
        AggregateFunction::Sum,
        AggregateFunction::Avg,
        AggregateFunction::Min,
        AggregateFunction::Max,
    ] {
        let with: Value = Value::aggregate_call(function, Some(column()), true);
        assert_eq!(with.to_string(), format!("{function}(DISTINCT o.id)"));
        assert_ne!(with, call(function, Some(column())));
    }

    // count(*) counts rows and cannot be distinct:
    let refused = catch_unwind(|| Value::aggregate_call(AggregateFunction::Count, None, true));
    let message: String = panic_message(refused);
    assert!(message.contains("distinct values"));
}

/// A function that builds a value, for a case of a test that expects it to panic.
type Build = Box<dyn Fn() -> Value>;

/// A missing argument and a nested aggregate are refused; an unknown function or a predicate as the argument do not
/// compile.
#[test]
fn test_refused_calls() {
    let cases: Vec<(Build, &str)> = vec![
        (
            Box::new(|| call(AggregateFunction::Sum, None)),
            "sum needs an argument",
        ),
        (
            Box::new(|| {
                call(
                    AggregateFunction::Sum,
                    Some(Value::add(call(AggregateFunction::Count, None), 1)),
                )
            }),
            "cannot be nested",
        ),
    ];
    for (build, expected) in cases {
        let refused = catch_unwind(AssertUnwindSafe(build));
        let message: String = panic_message(refused);
        assert!(message.contains(expected), "{message}");
    }
}

/// The calls of an expression are found in order, with repetitions, also inside comparisons.
#[test]
fn test_aggregates_in() {
    let count: Value = call(AggregateFunction::Count, None);
    let total: Value = call(
        AggregateFunction::Sum,
        Some(Value::qualified_column("o", "total")),
    );
    let predicate: Predicate =
        Predicate::gt(Value::add(total.clone(), count.clone()), count.clone());
    let found: Vec<Value> = aggregates_in(Expression::Predicate(&predicate))
        .into_iter()
        .map(|found| Value::AggregateCall(found.clone()))
        .collect();
    assert_eq!(found, [total, count.clone(), count]);
    let column: Value = Value::qualified_column("o", "id");
    assert!(aggregates_in(Expression::Value(&column)).is_empty());
}

/// A DECIMAL aggregate compared with a float is compared as DOUBLE, as DuckDB compares 0.10 = 1 / 10.
#[test]
fn test_comparison_with_a_call_compares_as_duckdb() {
    let total: Value = call(
        AggregateFunction::Sum,
        Some(Value::qualified_column("o", "total")),
    );
    let tuple: Tuple = row(&[("sum(o.total)", dec(10, 2))]);
    assert!(holds(&Predicate::eq(total, 1.0 / 10.0), &tuple));
}

/// An aggregate over no row is `None` (NULL): arithmetic over it is `None` and a comparison with it false.
#[test]
fn test_null_aggregate_gives_null_arithmetic_and_false_comparisons() {
    let total = || {
        call(
            AggregateFunction::Sum,
            Some(Value::qualified_column("o", "total")),
        )
    };
    let count: Value = call(AggregateFunction::Count, None);
    let tuple: Tuple = row(&[("sum(o.total)", Scalar::None), ("count(*)", int(0))]);

    // the arithmetic is None, also None / 0:
    for value in [
        Value::mul(total(), 2),
        Value::div(total(), count),
        Value::neg(total()),
    ] {
        assert_eq!(value_of(&value, &tuple), Scalar::None, "{value}");
    }

    // every comparison is false:
    for predicate in [
        Predicate::gt(total(), 1),
        Predicate::ne(total(), 1),
        Predicate::lte(Value::neg(total()), 1),
    ] {
        assert!(!holds(&predicate, &tuple), "{predicate}");
    }
}

// TestCaseExpression: CASE gives the result of its first true condition, else its default, else None.

/// `CASE WHEN a > 2 THEN a * 2 WHEN a > 0 THEN 1.50 ELSE 0.00 END` (Python: `GRADED`).
fn graded() -> Value {
    Value::case(
        vec![
            (Predicate::gt(col("a"), 2), Value::mul(col("a"), 2)),
            (
                Predicate::gt(col("a"), 0),
                Value::constant(Decimal::new(150, 2)),
            ),
        ],
        Some(Value::constant(Decimal::new(0, 2))),
    )
}

/// The first true condition chooses its result, also when a later one is true too; else the default.
#[test]
fn test_first_true_condition_or_default() {
    for (a, expected) in [(5, int(10)), (1, dec(150, 2)), (0, dec(0, 2))] {
        assert_eq!(
            value_of(&graded(), &row(&[("a", int(a))])),
            expected,
            "a = {a}"
        );
    }
}

/// Without a default and without a true condition, the value is None (NULL); a condition that compares with None is
/// false, so it does not choose its branch.
#[test]
fn test_without_default_none() {
    let case: Value = Value::case(
        vec![(Predicate::gt(col("a"), 2), Value::constant("big"))],
        None,
    );
    for a in [int(1), Scalar::None] {
        assert_eq!(value_of(&case, &row(&[("a", a)])), Scalar::None);
    }
}

/// A result whose condition is false is not evaluated: here it reads a column the row does not have.
#[test]
fn test_only_the_chosen_result_is_evaluated() {
    let case: Value = Value::case(
        vec![(Predicate::eq(col("a"), 1), col("missing"))],
        Some(col("a")),
    );
    assert_eq!(value_of(&case, &row(&[("a", int(2))])), int(2));
}

/// The text is SQL; Debug shows the branches and the default.
#[test]
fn test_compile_sql_and_repr() {
    assert_eq!(
        graded().to_string(),
        "CASE WHEN a > 2 THEN a * 2 WHEN a > 0 THEN 1.50 ELSE 0.00 END"
    );
    let simple: Value = Value::case(vec![(Predicate::gt(col("a"), 1), Value::constant(1))], None);
    assert_eq!(
        format!("{simple:?}"),
        "Case([(Gt(Column(\"a\"), Constant(1)), Constant(1))], None)"
    );

    // a connective as a condition and a nested CASE as a result need no parentheses of their own:
    let nested: Value = Value::case(
        vec![(
            Predicate::or(vec![Predicate::lt(col("a"), 0), Predicate::gt(col("a"), 9)]),
            Value::case(
                vec![(Predicate::eq(col("b"), 1), Value::constant("x"))],
                None,
            ),
        )],
        Some(Value::constant("y")),
    );
    assert_eq!(
        nested.to_string(),
        "CASE WHEN a < 0 OR a > 9 THEN CASE WHEN b = 1 THEN 'x' END ELSE 'y' END"
    );
    for (a, b, expected) in [(-1, 1, text("x")), (10, 2, Scalar::None), (5, 1, text("y"))] {
        let tuple: Tuple = row(&[("a", int(a)), ("b", int(b))]);
        assert_eq!(value_of(&nested, &tuple), expected, "{tuple:?}");
    }
}

/// The children are each condition before its result, the default last; the columns are theirs.
#[test]
fn test_children_columns_and_imports() {
    let condition: Predicate = Predicate::gt(col("a"), 2);
    let parts: (Value, Predicate, Value, Value) = (
        Value::mul(col("a"), 2),
        Predicate::gt(col("a"), 0),
        Value::constant(Decimal::new(150, 2)),
        Value::constant(Decimal::new(0, 2)),
    );
    let expected: Vec<Expression<'_>> = vec![
        Expression::Predicate(&condition),
        Expression::Value(&parts.0),
        Expression::Predicate(&parts.1),
        Expression::Value(&parts.2),
        Expression::Value(&parts.3),
    ];
    assert_eq!(graded().children(), expected);

    // without a default the children end with the last result:
    let without: Value = Value::case(vec![(condition.clone(), col("b"))], None);
    assert_eq!(
        without.children(),
        [
            Expression::Predicate(&condition),
            Expression::Value(&col("b"))
        ]
    );
    let with: Value = Value::case(vec![(condition, col("b"))], Some(col("c")));
    assert_eq!(
        with.columns().into_iter().collect::<Vec<_>>(),
        ["a", "b", "c"]
    );
}

/// Two CASE expressions are equal if conditions, results and defaults are; a missing default differs (Python:
/// `TestCaseExpression.test_equality_and_hash`).
#[test]
fn test_case_equality_and_hash() {
    let condition = || Predicate::gt(col("a"), 2);
    let with_default = || {
        Value::case(
            vec![(condition(), Value::constant(1))],
            Some(Value::constant(0)),
        )
    };
    assert_eq!(with_default(), with_default());
    assert_eq!(hash_of(&with_default()), hash_of(&with_default()));
    assert_ne!(
        with_default(),
        Value::case(vec![(condition(), Value::constant(1))], None)
    );
    assert_ne!(
        with_default(),
        Value::case(
            vec![(condition(), Value::constant(1))],
            Some(Value::constant(2))
        )
    );
    // two branches differ from one branch with a default:
    assert_ne!(
        Value::case(
            vec![
                (condition(), Value::constant(1)),
                (condition(), Value::constant(0))
            ],
            None
        ),
        with_default()
    );
}

/// No branch is refused; a condition that is no predicate, or a result or default that is no value, does not
/// compile.
#[test]
fn test_refused_parts() {
    assert_panics(|| Value::case(Vec::new(), None));
}

// TestExtractYear: `extract(year FROM date)` gives the year of a date.

/// The year of a date column is an integer; the text is SQL.
#[test]
fn test_evaluate_compile_and_text() {
    let year: Value = Value::extract_year(Value::qualified_column("o", "order_date"));
    let tuple: Tuple = row(&[("o.order_date", Scalar::Date(date(1995, 3, 1)))]);
    assert_eq!(value_of(&year, &tuple), int(1995));
    assert_eq!(year.to_string(), "extract(year FROM o.order_date)");
    assert_eq!(
        year.columns().into_iter().collect::<Vec<_>>(),
        ["o.order_date"]
    );

    // over a date constant:
    let constant: Value = Value::extract_year(Value::constant(date(2024, 12, 31)));
    assert_eq!(value_of(&constant, &Tuple::new()), int(2024));
}

/// The year of NULL, e.g. of `min` over no row, is NULL.
#[test]
fn test_none_gives_none() {
    let year: Value = Value::extract_year(call(
        AggregateFunction::Min,
        Some(Value::qualified_column("o", "order_date")),
    ));
    let tuple: Tuple = row(&[("min(o.order_date)", Scalar::None)]);
    assert_eq!(value_of(&year, &tuple), Scalar::None);
}

/// Two extractions are equal if their operands are equal (Python: `TestExtractYear.test_repr_equality_and_hash`).
#[test]
fn test_extract_year_repr_equality_and_hash() {
    let year = || Value::extract_year(col("d"));
    assert_eq!(format!("{:?}", year()), "ExtractYear(Column(\"d\"))");
    assert_eq!(year(), year());
    assert_eq!(hash_of(&year()), hash_of(&year()));
    assert_ne!(year(), Value::extract_year(col("e")));
    assert_ne!(year(), col("d"));
}

/// A constant that is no date cannot be the operand; a predicate does not compile.
#[test]
fn test_operand_that_is_no_date_value_is_refused() {
    assert_panics(|| Value::extract_year(Value::constant(1995)));
    assert_panics(|| Value::extract_year(Value::constant("1995-01-01")));
}

// TestStringFunctions: the string functions compute as the module `strings`.

/// Each string function over the columns s and t, its value on [`string_row`] and its SQL text (Python: `CASES`).
fn string_cases() -> Vec<(Value, Scalar, Option<&'static str>)> {
    vec![
        (
            Value::upper(col("s")),
            text("HÉLLO WORLD"),
            Some("upper(s)"),
        ),
        (Value::lower(col("t")), text("ab"), Some("lower(t)")),
        (Value::char_length(col("s")), int(11), Some("length(s)")),
        (
            Value::substring_for(col("s"), 2, 3),
            text("éll"),
            Some("substring(s FROM 2 FOR 3)"),
        ),
        (
            Value::substring(col("s"), -5),
            text("world"),
            Some("substring(s FROM -5)"),
        ),
        (
            Value::substring_for(col("s"), col("i"), col("i")),
            text("llo"),
            Some("substring(s FROM i FOR i)"),
        ),
        (
            Value::trim(col("p"), " "),
            text("x y"),
            Some("trim(BOTH ' ' FROM p)"),
        ),
        (
            Value::ltrim(col("p"), " x"),
            text("y  "),
            Some("trim(LEADING ' x' FROM p)"),
        ),
        (
            Value::rtrim(col("p"), col("t")),
            text("  x y  "),
            Some("trim(TRAILING t FROM p)"),
        ),
        (
            Value::position("o", col("s")),
            int(5),
            Some("position('o' IN s)"),
        ),
        (
            Value::position(col("t"), col("s")),
            int(0),
            Some("position(t IN s)"),
        ),
        (Value::concat(col("t"), "!"), text("AB!"), Some("t || '!'")),
        (
            Value::concat(Value::concat("<", col("t")), Value::concat(col("t"), ">")),
            text("<ABAB>"),
            Some("('<' || t) || (t || '>')"),
        ),
        (
            Value::upper(Value::substring_for(
                Value::concat(col("t"), col("s")),
                1,
                4,
            )),
            text("ABHÉ"),
            None,
        ),
    ]
}

/// A row with a non-ASCII string, an ASCII one, a padded one and an integer (Python: `ROW`).
fn string_row() -> Tuple {
    row(&[
        ("s", text("héllo world")),
        ("t", text("AB")),
        ("p", text("  x y  ")),
        ("i", int(3)),
    ])
}

/// Builds a string function of the kind of `function` from new children, in the order of `children` (Python:
/// `type(f)(*children)`).
fn rebuild(function: &Value, children: Vec<Value>) -> Value {
    let mut parts = children.into_iter();
    let mut next = || parts.next().expect("a child");
    match function {
        Value::Upper(_) => Value::upper(next()),
        Value::Lower(_) => Value::lower(next()),
        Value::CharLength(_) => Value::char_length(next()),
        Value::Substring(substring) if substring.length().is_none() => {
            Value::substring(next(), next())
        }
        Value::Substring(_) => Value::substring_for(next(), next(), next()),
        Value::Trim(..) => Value::trim(next(), next()),
        Value::LTrim(..) => Value::ltrim(next(), next()),
        Value::RTrim(..) => Value::rtrim(next(), next()),
        Value::Position(..) => Value::position(next(), next()),
        Value::Concat(..) => Value::concat(next(), next()),
        other => panic!("{other:?} is no string function"),
    }
}

/// Every function gives its value and prints as SQL (Python: compiled too).
#[test]
fn test_interpreted_and_compiled_values_and_text() {
    for (expression, expected, sql) in string_cases() {
        assert_eq!(
            value_of(&expression, &string_row()),
            expected,
            "{expression:?}"
        );
        if let Some(sql) = sql {
            assert_eq!(expression.to_string(), sql);
        }
    }
}

/// A `None` argument, e.g. a column padded by an outer join, gives `None`.
#[test]
fn test_none_argument_gives_none() {
    let tuple: Tuple = row(&[("s", Scalar::None), ("t", text("ab")), ("i", Scalar::None)]);
    for expression in [
        Value::upper(col("s")),
        Value::char_length(col("s")),
        Value::substring(col("t"), col("i")),
        Value::substring_for(col("t"), 1, col("i")),
        Value::trim(col("t"), col("s")),
        Value::position(col("s"), col("t")),
        Value::concat(col("t"), col("s")),
        Value::concat(Value::Null, col("t")),
    ] {
        assert_eq!(
            value_of(&expression, &tuple),
            Scalar::None,
            "{expression:?}"
        );
    }
}

/// Each function is rebuilt from its children, as the binding of scalar subqueries does, also with NULL in place of
/// any child (Python: `TestStringFunctions.test_a_copy_by_its_children_is_equal`).
#[test]
fn test_string_functions_a_copy_by_its_children_is_equal() {
    for (expression, _, _) in string_cases() {
        let children: Vec<Value> = expression.children().into_iter().map(value_child).collect();
        assert_eq!(rebuild(&expression, children.clone()), expression);

        // NULL in place of each child gives NULL:
        for index in 0..children.len() {
            let mut replaced: Vec<Value> = children.clone();
            replaced[index] = Value::Null;
            let copy: Value = rebuild(&expression, replaced);
            assert_eq!(value_of(&copy, &string_row()), Scalar::None, "{copy:?}");
        }
    }
}

/// Functions are equal if they are of the same kind over equal children; the side of a trim counts (Python:
/// `TestStringFunctions.test_repr_equality_and_hash`).
#[test]
fn test_string_functions_repr_equality_and_hash() {
    assert_eq!(
        format!("{:?}", Value::substring_for(col("s"), 1, 2)),
        "Substring(Column(\"s\"), Constant(1), Constant(2))"
    );
    assert_eq!(Value::upper(col("s")), Value::upper(col("s")));
    assert_eq!(
        hash_of(&Value::upper(col("s"))),
        hash_of(&Value::upper(col("s")))
    );
    assert_ne!(Value::upper(col("s")), Value::lower(col("s")));
    assert_ne!(Value::trim(col("s"), " "), Value::ltrim(col("s"), " "));
    assert_ne!(
        Value::substring(col("s"), 1),
        Value::substring_for(col("s"), 1, 2)
    );
    assert_eq!(
        Value::upper(col("s"))
            .columns()
            .into_iter()
            .collect::<Vec<_>>(),
        ["s"]
    );
}

/// A constant of the wrong type cannot be an argument: a number where a string is needed, a string or a decimal
/// where an integer is needed; a predicate does not compile.
#[test]
fn test_refused_arguments() {
    let cases: Vec<Build> = vec![
        Box::new(|| Value::upper(Value::constant(1))),
        Box::new(|| Value::lower(1)),
        Box::new(|| Value::char_length(Value::constant(date(2024, 1, 1)))),
        Box::new(|| Value::substring(col("s"), "1")),
        Box::new(|| Value::substring_for(col("s"), 1, Decimal::new(1, 0))),
        Box::new(|| Value::trim(col("s"), 1)),
        Box::new(|| Value::position(col("s"), Value::constant(1))),
        Box::new(|| Value::concat(col("s"), 1.5)),
    ];
    for (index, case) in cases.into_iter().enumerate() {
        let refused = catch_unwind(AssertUnwindSafe(case));
        assert!(refused.is_err(), "case {index}");
    }
}

// TestLikeWithValuesAndEscape: LIKE with an operand or pattern that is any string value, and with an escape.

/// A pattern from a column is matched per row; NULL on either side makes it false.
#[test]
fn test_pattern_from_a_column_interpreted_and_compiled() {
    let like: Predicate = Predicate::like(col("s"), col("p"));
    let cases: Vec<(Tuple, bool)> = vec![
        (row(&[("s", text("abc")), ("p", text("a%"))]), true),
        (row(&[("s", text("abc")), ("p", text("b%"))]), false),
        (row(&[("s", text("a%c")), ("p", text("a!%c"))]), false),
        (row(&[("s", Scalar::None), ("p", text("%"))]), false),
        (row(&[("s", text("abc")), ("p", Scalar::None)]), false),
    ];
    for (tuple, expected) in cases {
        assert_eq!(holds(&like, &tuple), expected, "{tuple:?}");
    }
    assert_eq!(like.to_string(), "s LIKE p");
    assert_eq!(format!("{like:?}"), "Like(Column(\"s\"), Column(\"p\"))");
    assert!(like_of(&like).translated().is_none());
}

/// The operand and the pattern may be string functions, e.g. `upper(s) LIKE t || '%'`.
#[test]
fn test_expression_operand_and_pattern() {
    let like: Predicate = Predicate::like(Value::upper(col("s")), Value::concat(col("t"), "%"));
    assert!(holds(&like, &row(&[("s", text("abc")), ("t", text("AB"))])));
    assert_eq!(like.to_string(), "upper(s) LIKE t || '%'");
}

/// With ESCAPE '!', `!%` is a literal %, for a constant pattern and for one from a column.
#[test]
fn test_escape_with_a_constant_and_a_column_pattern() {
    let constant: Predicate = Predicate::like_escape(col("s"), "100!%", "!");
    let column: Predicate = Predicate::like_escape(col("s"), col("p"), "!");
    for (value, expected) in [("100%", true), ("1000", false)] {
        assert_eq!(holds(&constant, &row(&[("s", text(value))])), expected);
        let tuple: Tuple = row(&[("s", text(value)), ("p", text("100!%"))]);
        assert_eq!(holds(&column, &tuple), expected);
    }
    assert_eq!(constant.to_string(), "s LIKE '100!%' ESCAPE '!'");
    assert_eq!(
        format!("{constant:?}"),
        "Like(Column(\"s\"), \"100!%\", escape=\"!\")"
    );
}

/// Two LIKEs with the same pattern and different escapes, or with and without one, differ.
#[test]
fn test_the_escape_tells_likes_apart() {
    let bang = || Predicate::like_escape(col("s"), "a!%", "!");
    assert_ne!(bang(), Predicate::like(col("s"), "a!%"));
    assert_ne!(bang(), Predicate::like_escape(col("s"), "a!%", "#"));
    assert_eq!(hash_of(&bang()), hash_of(&bang()));
}

/// A LIKE is rebuilt from its children: a bound constant pattern is translated as a string pattern is, and NULL makes
/// it false (Python: `TestLikeWithValuesAndEscape.test_a_copy_by_its_children_is_equal`).
#[test]
fn test_like_a_copy_by_its_children_is_equal() {
    for like in [
        Predicate::like(col("s"), "a%"),
        Predicate::like_escape(col("s"), "a!%", "!"),
        Predicate::like(col("s"), col("p")),
    ] {
        let children: Vec<Value> = like.children().into_iter().map(value_child).collect();
        let copy: Predicate = match <[Value; 2]>::try_from(children) {
            Ok([operand, pattern]) => Predicate::like(operand, pattern),
            Err(children) => {
                let [operand, pattern, escape]: [Value; 3] = children.try_into().unwrap();
                Predicate::like_escape(operand, pattern, escape)
            }
        };
        assert_eq!(copy, like);
    }

    // a bound constant pattern is translated, so its escaped % is a literal:
    let bound: Predicate =
        Predicate::like_escape(col("s"), Value::constant("a!%"), Value::constant("!"));
    let translated: &LikePattern = like_of(&bound).translated().expect("a constant pattern");
    assert!(translated.matches("a%"));
    assert!(!translated.matches("ab"));
    assert!(!holds(
        &Predicate::like(col("s"), Value::Null),
        &row(&[("s", text("a"))])
    ));
}

/// An escape of more than one byte or a constant pattern that ends with its escape is refused, as in DuckDB; so is
/// an escape that is no string constant.
#[test]
fn test_refused_escapes() {
    for escape in ["!!", "é"] {
        assert_panics(|| Predicate::like_escape(col("s"), "a", escape));
    }
    assert_panics(|| Predicate::like_escape(col("s"), "a!", "!"));
    for escape in [Value::constant(1), col("e"), Value::Null] {
        assert_panics(|| Predicate::like_escape(col("s"), "a", escape.clone()));
    }
}

// TestFilter: the operator Filter with a predicate, interpreted.

/// The line items of the filter tests (Python: `LINEITEMS`).
fn lineitems() -> Vec<Tuple> {
    [
        (1, dec(950, 2), date(1993, 12, 31), "R"),
        (2, dec(1200, 2), date(1994, 1, 1), "N"),
        (3, dec(1100, 2), date(1994, 6, 15), "A"),
        (4, dec(325, 2), date(1995, 2, 1), "R"),
        (5, dec(2000, 2), date(1992, 3, 3), "N"),
    ]
    .into_iter()
    .map(|(orderkey, price, shipdate, flag)| {
        row(&[
            ("orderkey", int(orderkey)),
            ("price", price),
            ("shipdate", Scalar::Date(shipdate)),
            ("flag", text(flag)),
        ])
    })
    .collect()
}

/// Runs a collect operator over a filter with `predicate` over `rows` in memory with the interpreter and returns the
/// collected rows (Python: `interpret_rows`).
fn interpret_rows(rows: Vec<Tuple>, predicate: Predicate) -> Vec<Vec<Scalar>> {
    let sink: Rc<Collect> = Collect::new(Filter::new(Relation::new("r", rows), predicate));
    sink.interpret_open().expect("no query error");
    sink.interpret_close();
    sink.result()
}

/// The values of the first column of each row.
fn first_values(rows: &[Vec<Scalar>]) -> Vec<Scalar> {
    rows.iter().map(|row| row[0].clone()).collect()
}

/// A filter with Decimal and date constants and an And/Or/Not mix keeps the line items 2 and 4; 3 fails on price and
/// on flag 'A'.
#[test]
fn test_filter_interpreted_equals_compiled() {
    let predicate: Predicate = Predicate::and(vec![
        Predicate::gte(col("shipdate"), date(1994, 1, 1)),
        Predicate::or(vec![
            Predicate::lt(col("price"), Decimal::new(1050, 2)),
            Predicate::negate(Predicate::eq(col("flag"), "A")),
        ]),
    ]);
    let interpreted: Vec<Vec<Scalar>> = interpret_rows(lineitems(), predicate);
    assert_eq!(first_values(&interpreted), [int(2), int(4)]);
}

/// A filter with a float infinity or NaN constant keeps DuckDB's rows: NaN equals NaN and is larger than every other
/// number, `inf` included.
#[test]
fn test_constants_that_are_not_finite_compare_as_duckdb() {
    let rows: Vec<Tuple> = [1.5, f64::NAN, f64::INFINITY, f64::NEG_INFINITY]
        .into_iter()
        .map(|ratio| row(&[("ratio", float(ratio))]))
        .collect();

    // each predicate with the SQL condition DuckDB runs for it and DuckDB's rows, as strings:
    let cases: Vec<(Predicate, &str, Vec<&str>)> = vec![
        (
            Predicate::eq(col("ratio"), f64::NAN),
            "ratio = 'nan'::DOUBLE",
            vec!["nan"],
        ),
        (
            Predicate::lt(col("ratio"), f64::NAN),
            "ratio < 'nan'::DOUBLE",
            vec!["1.5", "inf", "-inf"],
        ),
        (
            Predicate::gte(col("ratio"), f64::INFINITY),
            "ratio >= 'inf'::DOUBLE",
            vec!["nan", "inf"],
        ),
        (
            Predicate::ne(f64::INFINITY, col("ratio")),
            "'inf'::DOUBLE <> ratio",
            vec!["1.5", "nan", "-inf"],
        ),
        (
            Predicate::gt(col("ratio"), f64::NEG_INFINITY),
            "ratio > '-inf'::DOUBLE",
            vec!["1.5", "nan", "inf"],
        ),
    ];
    for (predicate, sql, expected) in cases {
        // the SQL of the predicate is DuckDB's condition:
        assert_eq!(predicate.to_string(), sql);

        // the interpreter keeps DuckDB's rows:
        let kept: Vec<String> = first_values(&interpret_rows(rows.clone(), predicate))
            .iter()
            .map(Scalar::to_string)
            .collect();
        assert_eq!(kept, expected, "{sql}");
    }
}

/// Two NaN constants are equal with the same hash, but differ from an infinity and from the string 'nan'; Python's
/// checks of the generated code are not ported.
#[test]
fn test_constant_that_is_not_finite_compiles_and_compares_as_equal() {
    let nan: Value = Value::constant(f64::NAN);
    assert_eq!(nan, Value::constant(f64::NAN));
    assert_eq!(hash_of(&nan), hash_of(&Value::constant(f64::NAN)));
    assert_eq!(
        Predicate::lt(col("r"), f64::NAN),
        Predicate::lt(col("r"), f64::NAN)
    );
    assert_ne!(nan, Value::constant(f64::INFINITY));
    assert_ne!(nan, Value::constant("nan"));
}

/// A filter with a Decimal constant keeps the line items 1, 3 and 4 (Python: `Print` over the filter; Rust collects
/// the rows, as `Print` is not ported).
#[test]
fn test_print_with_decimal_filter() {
    let predicate: Predicate = Predicate::lt(col("price"), Decimal::new(1150, 2));
    let interpreted: Vec<Vec<Scalar>> = interpret_rows(lineitems(), predicate);
    assert_eq!(first_values(&interpreted), [int(1), int(3), int(4)]);
}

/// A filter with a date constant keeps three line items (Python: `Count` over the filter; Rust counts the collected
/// rows, as `Count` is not ported).
#[test]
fn test_count_with_date_filter() {
    let predicate: Predicate = Predicate::gte(col("shipdate"), date(1994, 1, 1));
    assert_eq!(interpret_rows(lineitems(), predicate).len(), 3);
}

// TestRefusedInput: expressions refuse every input that is no valid constant or predicate.

/// A constant cannot be `None`; Python's other refused types (bool, datetime, a str subclass, a list) are no
/// scalars.
#[test]
fn test_constant_of_wrong_type() {
    assert_panics(|| Value::constant(Scalar::None));
}

/// And and Or without a part are refused.
#[test]
fn test_empty_connective() {
    assert_panics(|| Predicate::and(Vec::new()));
    assert_panics(|| Predicate::or(Vec::new()));
}

// TestMissingColumn: a filter on a column that a row lacks panics.

/// The interpreted filter panics for a column that is not in the row (Python: `KeyError`), instead of reading it as
/// None or as "does not match", which would hide typos.
#[test]
fn test_missing_column() {
    let predicate: Predicate = Predicate::lt(col("pirce"), 10);
    let message: String = panic_message(catch_unwind(AssertUnwindSafe(|| {
        interpret_rows(lineitems(), predicate)
    })));
    assert!(message.contains("pirce"), "{message}");
}

// TestLike: the predicate LIKE with the wildcards % and _.

/// Patterns for the end, the start, any position and two parts in order match only the right strings.
#[test]
fn test_prefix_suffix_infix_and_not_like() {
    let cases: [(&str, &str, bool); 9] = [
        // '%xyz' asks for the end of the string:
        ("%xyz", "big xyz", true),
        ("%xyz", "xyz", true),
        ("%xyz", "xyz big", false),
        // 'abc%' asks for the start, '%red%' for any position, case-sensitively:
        ("abc%", "abc def", true),
        ("abc%", "a abc", false),
        ("%red%", "a red car", true),
        ("%red%", "Red", false),
        // '%a%b%' asks for the two parts in this order:
        ("%a%b%", "xa ... by", true),
        ("%a%b%", "b before a", false),
    ];
    for (pattern, value, expected) in cases {
        // LIKE gives the expected result, NOT LIKE the opposite:
        let like: Predicate = Predicate::like(col("label"), pattern);
        let tuple: Tuple = row(&[("label", text(value))]);
        assert_eq!(holds(&like, &tuple), expected, "{value:?} LIKE {pattern:?}");
        assert_eq!(holds(&Predicate::negate(like), &tuple), !expected);
    }
}

/// % matches any sequence, also an empty one; _ matches exactly one character.
#[test]
fn test_wildcards() {
    let cases: [(&str, &str, bool); 6] = [
        ("ab%", "ab", true),
        ("a_", "ab", true),
        ("a__", "ab", false),
        ("_", "ab", false),
        ("%", "", true),
        ("_", "", false),
    ];
    for (pattern, value, expected) in cases {
        let like: Predicate = Predicate::like(col("s"), pattern);
        assert_eq!(holds(&like, &row(&[("s", text(value))])), expected);
    }
}

/// A run of % and _ means the same as its _ followed by one %: Python compares the regular expressions, Rust compares
/// the translation with that of the rewritten pattern. Every pattern, also one without such a run, rejects a long
/// value without its last literal and accepts it with the pattern appended.
#[test]
fn test_regex_without_backtracking() {
    let long: String = "%".repeat(50) + "x";
    // each pattern with the pattern its runs are rewritten into, none if it has no run to rewrite:
    let cases: [(&str, Option<&str>); 7] = [
        ("%%x", Some("%x")),
        (&long, Some("%x")),
        ("a%%%_%%b", Some("a_%b")),
        ("%_%_%_%_%_%_x", Some("______%x")),
        ("%a%b%", None),
        ("%a%a%a%a%a%a%b", None),
        ("a%_b%_c", Some("a_%b_%c")),
    ];
    for (pattern, rewritten) in cases {
        // the translation is that of the rewritten pattern:
        let like: Predicate = Predicate::like(col("s"), pattern);
        if let Some(rewritten) = rewritten {
            let expected: LikePattern = LikePattern::new(rewritten, "").unwrap();
            assert_eq!(like_of(&like).translated(), Some(&expected), "{pattern}");
        }

        // a long value without the last literal is rejected; the same value followed by the pattern, with every %
        // left out and every _ written as a, is accepted:
        let many: String = "a".repeat(2000);
        assert!(!holds(&like, &row(&[("s", text(&many))])));
        let matching: String = many + &pattern.replace('%', "").replace('_', "a");
        assert!(holds(&like, &row(&[("s", text(&matching))])));
    }
}

/// Characters with a meaning in regular expressions match only themselves.
#[test]
fn test_regex_characters_are_literal() {
    let matches = |pattern: &str, value: &str| {
        holds(
            &Predicate::like(col("s"), pattern),
            &row(&[("s", text(value))]),
        )
    };

    // a dot matches a dot, not any character:
    assert!(matches("a.c", "a.c"));
    assert!(!matches("a.c", "abc"));

    // parentheses and a star match themselves, not a repeated group:
    assert!(matches("(x)*", "(x)*"));
    assert!(!matches("(x)*", "xx"));

    // a backslash does not escape the %, and $ is no end anchor:
    assert!(matches("\\%$", "\\ $"));
}

/// A `None` value (NULL) makes LIKE false, as DuckDB's NULL LIKE is NULL and keeps no row.
#[test]
fn test_none_matches_no_pattern_as_null_in_duckdb() {
    for pattern in ["%", "A%", ""] {
        let like: Predicate = Predicate::like(col("s"), pattern);
        assert!(!holds(&like, &row(&[("s", Scalar::None)])), "{pattern:?}");
    }

    // a value that is no string is still refused:
    assert_panics(|| Predicate::like(col("s"), "%").evaluate(&row(&[("s", int(1))])));
}

/// LIKE prints as SQL and as its constructor call; equal patterns give equal predicates.
#[test]
fn test_str_repr_equality_and_hash() {
    let like = || Predicate::like(col("label"), "%O'XYZ");
    assert_eq!(like().to_string(), "label LIKE '%O''XYZ'");
    assert_eq!(
        Predicate::negate(like()).to_string(),
        "NOT (label LIKE '%O''XYZ')"
    );
    assert_eq!(
        format!("{:?}", like()),
        "Like(Column(\"label\"), \"%O'XYZ\")"
    );

    // equality and hash follow the column and the pattern:
    assert_eq!(like(), like());
    assert_eq!(hash_of(&like()), hash_of(&like()));
    assert_ne!(
        Predicate::like(col("s"), "a%"),
        Predicate::like(col("s"), "a_")
    );
    assert_ne!(
        Predicate::like(col("s"), "a%"),
        Predicate::like(col("t"), "a%")
    );
}

/// LIKE gives the same result as DuckDB's LIKE, also on tricky values and patterns; DuckDB has no escape character
/// without an ESCAPE clause, so a backslash matches itself.
#[test]
fn test_same_result_as_duckdb_interpreted_and_compiled() {
    // each value and pattern with DuckDB's result:
    let cases: [(&str, &str, bool); 54] = [
        // a suffix and a prefix, a newline under %, an ä under _, case sensitivity:
        ("big xyz", "%xyz", true),
        ("abc def", "abc%", true),
        ("xa ... by", "%a%b%", true),
        // a run of % means the same as one %:
        ("ax", "%%%x", true),
        ("ab", "a%%%%b", true),
        ("abx", "a%%_%%x", true),
        ("a", "a%%_", false),
        // runs of % and _, and segments that repeat or overlap:
        ("abx", "%_%_x", true),
        ("ax", "%_%_x", false),
        ("aab", "%a%a%b", true),
        ("ab", "%a%a%b", false),
        ("aXbYc", "a%_b%_c", true),
        ("abc", "a%_b%_c", false),
        ("abab", "%ab%ab%", true),
        ("aba", "%ab%ab%", false),
        ("aba", "%a_a%", true),
        ("aa", "%a_a%", false),
        ("aaa", "%aa%aa", false),
        ("aaaa", "%aa%aa", true),
        ("a\nb", "a%b", true),
        ("ä", "_", true),
        ("äb", "__", true),
        ("aXb", "a_b", true),
        ("AB", "ab", false),
        ("Ä", "ä", false),
        // the empty pattern and the empty value:
        ("", "", true),
        ("a", "", false),
        ("", "%", true),
        ("", "_", false),
        // a newline under _, and newlines in the pattern itself:
        ("a\nb", "a_b", true),
        ("\n", "_", true),
        ("a\nb", "a\nb", true),
        ("a\nbc", "a\n%", true),
        // quotes and backslashes:
        ("it's", "it's", true),
        ("say \"hi\"", "%\"hi\"", true),
        ("a\\b", "a\\b", true),
        ("a%b", "a\\%b", false),
        ("a\\xb", "a\\%b", true),
        ("ab", "a\\b", false),
        ("x\\", "%\\", true),
        // characters with a meaning in regular expressions match only themselves:
        ("a.c", "a_c", true),
        ("abc", "a.c", false),
        ("^a$", "^a$", true),
        ("a", "^a$", false),
        ("[a]", "[a]", true),
        ("a", "[a]", false),
        ("a{2}", "a{2}", true),
        ("aa", "a{2}", false),
        ("a|b", "a|b", true),
        ("a", "a|b", false),
        ("aa", "a+", false),
        ("", "a?", false),
        ("\\d", "\\d", true),
        ("1", "\\d", false),
    ];
    for (value, pattern, expected) in cases {
        let like: Predicate = Predicate::like(col("s"), pattern);
        let result: bool = holds(&like, &row(&[("s", text(value))]));
        assert_eq!(result, expected, "{value:?} LIKE {pattern:?}");
    }
}

/// Rewrites every run of % and _ in a pattern into its _ followed by one %, if it holds a %, to group the patterns
/// that mean the same (Python: the `re.sub` of the test).
fn group_of(pattern: &str) -> String {
    let mut group: String = String::new();
    let (mut underscores, mut percent): (usize, bool) = (0, false);
    for character in pattern.chars().chain(['$']) {
        if character == '_' || character == '%' {
            underscores += usize::from(character == '_');
            percent |= character == '%';
            continue;
        }
        group.push_str(&"_".repeat(underscores));
        if percent {
            group.push('%');
        }
        (underscores, percent) = (0, false);
        if character != '$' {
            group.push(character);
        }
    }
    group
}

/// Every string of `length` characters over `alphabet`, in the order of Python's `itertools.product`.
fn strings_over(alphabet: &[char], length: usize) -> Vec<String> {
    (0..length).fold(vec![String::new()], |prefixes, _| {
        prefixes
            .iter()
            .flat_map(|prefix| alphabet.iter().map(move |c| format!("{prefix}{c}")))
            .collect()
    })
}

/// LIKE agrees with DuckDB on all short patterns over a, b, % and _ and all values over a and b: every pattern of up
/// to four characters, plus the first of every group of patterns of five or six characters with at least one %.
///
/// The test compares the SHA-256 digest of the results, each `1` or `0` followed by the byte 1, for every pattern and
/// every value in this order, with that of Python's results, which the Python test finds equal to DuckDB's:
/// `hashlib.sha256("".join(str(int(r)) + "\x01" for r in results).encode()).hexdigest()`.
#[test]
fn test_every_short_pattern_as_duckdb() {
    // the patterns: all of up to four characters, the first of every group of the longer ones with a %:
    let mut patterns: Vec<String> = Vec::new();
    let mut groups: HashSet<String> = HashSet::new();
    for length in 0..7 {
        for pattern in strings_over(&['a', 'b', '%', '_'], length) {
            if length <= 4 || (pattern.contains('%') && groups.insert(group_of(&pattern))) {
                patterns.push(pattern);
            }
        }
    }
    let values: Vec<String> = (0..7)
        .flat_map(|length| strings_over(&['a', 'b'], length))
        .collect();
    assert_eq!((patterns.len(), values.len()), (2387, 127));

    // the patterns hold runs of several % and _, two segments in a row, and a segment of two characters between two
    // %:
    for kept in ["%%", "%_%", "a%%_", "%a%b%a", "%ab%ab", "%aa%aa"] {
        assert!(patterns.iter().any(|pattern| pattern == kept), "{kept}");
    }

    // the digest of the results of every pair:
    let mut hasher: Sha256 = Sha256::new();
    for pattern in &patterns {
        let like: Predicate = Predicate::like(col("s"), pattern.as_str());
        for value in &values {
            let result: bool = holds(&like, &row(&[("s", text(value))]));
            hasher.update(if result { b"1\x01" } else { b"0\x01" });
        }
    }
    let digest: String = hasher
        .finalize()
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect();
    assert_eq!(
        digest,
        "5dce3a8948a3d062d2e92ce70c636dba1088b38e7e50046d90306bf898d0ee9a"
    );
}

/// An operand or a pattern that is a constant but no string is refused; a predicate does not compile.
#[test]
fn test_refused_input() {
    // operands that are no string value: a constant number and a plain number:
    assert_panics(|| Predicate::like(Value::constant(1), "a%"));
    assert_panics(|| Predicate::like(1, "a%"));

    // patterns that are no string value:
    assert_panics(|| Predicate::like(col("s"), 1));
    assert_panics(|| Predicate::like(col("s"), Value::constant(1)));
}

/// Evaluating LIKE on a value that is no string and not None panics (Python: `TypeError`).
#[test]
fn test_value_that_is_no_string() {
    let like: Predicate = Predicate::like(col("s"), "a%");
    for value in [int(1), dec(1, 0)] {
        assert_panics(|| like.evaluate(&row(&[("s", value.clone())])));
    }
}

/// Debug shows the pattern as a string literal; a LIKE differs from an Eq on the same column and string.
#[test]
fn test_repr_round_trip_and_other_predicates() {
    let like: Predicate = Predicate::like(col("label"), "%O'XYZ\\n\n");
    assert_eq!(
        format!("{like:?}"),
        "Like(Column(\"label\"), \"%O'XYZ\\\\n\\n\")"
    );

    // LIKE and Eq differ, from both sides, and count twice in a set:
    let eq: Predicate = Predicate::eq(col("s"), Value::constant("a"));
    assert_ne!(Predicate::like(col("s"), "a"), eq);
    assert_ne!(eq, Predicate::like(col("s"), "a"));
    assert_eq!(HashSet::from([Predicate::like(col("s"), "a"), eq]).len(), 2);
}

// TestLikeInFilter: a filter with LIKE, interpreted.

/// A filter with LIKE and NOT LIKE keeps the rows 1 and 4.
#[test]
fn test_like_in_filter_interpreted_equals_compiled() {
    let rows: Vec<Tuple> = [
        (1, "big xyz"),
        (2, "old xyz"),
        (3, "small abc"),
        (4, "new xyz"),
    ]
    .into_iter()
    .map(|(id, label)| row(&[("id", int(id)), ("label", text(label))]))
    .collect();
    let predicate: Predicate = Predicate::and(vec![
        Predicate::like(col("label"), "%xyz"),
        Predicate::negate(Predicate::like(col("label"), "old%")),
    ]);
    assert_eq!(
        first_values(&interpret_rows(rows, predicate)),
        [int(1), int(4)]
    );
}

/// A pattern with quotes, a backslash, a newline and `'); import os; ('` is data: it matches the rows 1 and 4 only.
#[test]
fn test_nasty_pattern() {
    let pattern: &str = "%'); import os; ('\"'\\\n%";
    // the nasty constant of TestCodeInjection holds the injection text, but other quotes follow, so it must not
    // match:
    let nasty_value: &str = "'); import os; ('\"\"\"'''\\\n\0";
    let rows: Vec<Tuple> = [
        (1, "x'); import os; ('\"'\\\ny"),
        (2, "'); import os; ('"),
        (3, nasty_value),
        (4, "'); import os; ('\"'\\\n"),
    ]
    .into_iter()
    .map(|(n, s)| row(&[("n", int(n)), ("s", text(s))]))
    .collect();
    let predicate: Predicate = Predicate::like(col("s"), pattern);
    assert_eq!(
        first_values(&interpret_rows(rows, predicate)),
        [int(1), int(4)]
    );
}

/// A filter with LIKE panics for a missing column (Python: `KeyError`).
#[test]
fn test_like_in_filter_missing_column() {
    let rows: Vec<Tuple> = vec![row(&[("name", text("big xyz"))])];
    let predicate: Predicate = Predicate::negate(Predicate::like(col("label"), "%xyz"));
    let message: String = panic_message(catch_unwind(AssertUnwindSafe(|| {
        interpret_rows(rows, predicate)
    })));
    assert!(message.contains("label"), "{message}");
}

/// A filter with LIKE keeps no row whose value is None, as DuckDB keeps no row of NULL LIKE: DuckDB's result of
/// `SELECT n, label FROM (VALUES (1, NULL), (2, 'big xyz')) r(n, label) WHERE label LIKE '%'` is `(2, 'big xyz')`.
#[test]
fn test_none_is_filtered_out_as_by_duckdb() {
    let rows: Vec<Tuple> = vec![
        row(&[("n", int(1)), ("label", Scalar::None)]),
        row(&[("n", int(2)), ("label", text("big xyz"))]),
    ];
    let predicate: Predicate = Predicate::like(col("label"), "%");
    assert_eq!(
        interpret_rows(rows, predicate),
        [vec![int(2), text("big xyz")]]
    );
}
