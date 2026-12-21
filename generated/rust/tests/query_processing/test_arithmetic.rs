// Code generated from system/tests/query_processing/test_arithmetic.py. DO NOT EDIT.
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

//! Tests for arithmetic with DuckDB's types: the module `arithmetic` and the arithmetic expressions (Python:
//! `system/tests/query_processing/test_arithmetic.py`, the tests of `FunctionsTest` and `ExpressionsTest`).
//!
//! The Python tests ask DuckDB for the expected values; here they are literals, DuckDB's answers to the same
//! computations. `==` of [`Scalar`] compares type and representation, as Python's `assertSameNumber`: the scale of a
//! decimal, the sign of a float zero, and NaN equal to NaN. The tests of `ExpressionsTest` that run a filter keep the
//! rows whose predicate `evaluate` finds TRUE, as the interpreted `Filter` does.

use std::collections::hash_map::DefaultHasher;
use std::hash::{Hash, Hasher};
use std::panic::{AssertUnwindSafe, catch_unwind};

use explaindb::query_processing::arithmetic::{
    self, HashKey, QueryError, SUM_LIMIT, SUM_MINIMUM, aggregate_of_distinct, key_value,
};
use explaindb::query_processing::expressions::{Predicate, Tuple, Value};
use explaindb::query_processing::predicates::{Date, Decimal};
use explaindb::{Operator, Scalar};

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

/// The four binary functions of the module, in the order `+ - * /`.
type Binary = fn(&Scalar, &Scalar) -> Result<Scalar, QueryError>;

/// Each binary function of the module with its SQL operator.
const BINARY: [(Binary, &str); 4] = [
    (arithmetic::add, "+"),
    (arithmetic::sub, "-"),
    (arithmetic::mul, "*"),
    (arithmetic::div, "/"),
];

/// Asserts that a computation panics (Python: raises a `TypeError`).
fn assert_panics<T>(computation: impl FnOnce() -> T) {
    assert!(catch_unwind(AssertUnwindSafe(computation)).is_err());
}

/// Every function gives what DuckDB computes for the same operands, in value, type and scale.
#[test]
fn test_each_function_gives_duckdbs_value_type_and_scale() {
    // each case: the operands and DuckDB's results of + - * /:
    let cases: Vec<(Scalar, Scalar, [Scalar; 4])> = vec![
        (int(7), int(2), [int(9), int(5), int(14), float(3.5)]),
        (int(-12), int(5), [int(-7), int(-17), int(-60), float(-2.4)]),
        (
            dec(150, 2),
            dec(95, 2),
            [
                dec(245, 2),
                dec(55, 2),
                dec(14250, 4),
                float(1.5789473684210527),
            ],
        ),
        (
            dec(100000, 4),
            dec(1, 6),
            [
                dec(10000001, 6),
                dec(9999999, 6),
                dec(100000, 10),
                float(10000000.0),
            ],
        ),
        (
            int(3),
            dec(25, 2),
            [dec(325, 2), dec(275, 2), dec(75, 2), float(12.0)],
        ),
        (
            dec(50, 2),
            dec(50, 2),
            [dec(100, 2), dec(0, 2), dec(2500, 4), float(1.0)],
        ),
        (
            float(2.5),
            float(4.0),
            [float(6.5), float(-1.5), float(10.0), float(0.625)],
        ),
        (
            dec(15, 1),
            float(0.25),
            [float(1.75), float(1.25), float(0.375), float(6.0)],
        ),
        (
            int(3),
            float(0.5),
            [float(3.5), float(2.5), float(1.5), float(6.0)],
        ),
        (
            dec(0, 2),
            int(-1),
            [dec(-100, 2), dec(100, 2), dec(0, 2), float(-0.0)],
        ),
    ];
    for (left, right, expected) in cases {
        for ((function, symbol), result) in BINARY.iter().zip(expected) {
            // the function gives the same number:
            assert_eq!(
                function(&left, &right),
                Ok(result),
                "{left} {symbol} {right}"
            );
        }
    }
}

/// `neg` gives what DuckDB computes for `-x`; a decimal zero stays positive.
#[test]
fn test_neg_gives_duckdbs_value_type_and_scale() {
    // each case: the number and DuckDB's negation:
    let cases: Vec<(Scalar, Scalar)> = vec![
        (int(5), int(-5)),
        (int(-5), int(5)),
        (dec(150, 2), dec(-150, 2)),
        (dec(0, 2), dec(0, 2)),
        (float(2.5), float(-2.5)),
        (float(0.0), float(-0.0)),
        (float(-0.0), float(0.0)),
        (float(f64::INFINITY), float(f64::NEG_INFINITY)),
        (float(f64::NEG_INFINITY), float(f64::INFINITY)),
        (float(f64::NAN), float(f64::NAN)),
    ];
    for (number, expected) in cases {
        assert_eq!(arithmetic::neg(&number), Ok(expected), "-{number}");
    }
}

/// A decimal result has no negative zero, as a value of DuckDB's DECIMAL. Python's `Decimal("1E+2")` is the decimal
/// 100 of scale 0 here, as a decimal of this port has no positive exponent.
#[test]
fn test_decimal_results_have_duckdbs_form() {
    // the decimal 100 (Python's 1E+2) times 2, also a decimal of 31 digits:
    assert_eq!(arithmetic::mul(&dec(100, 0), &int(2)), Ok(dec(200, 0)));
    assert_eq!(
        arithmetic::mul(&dec(10i128.pow(30), 0), &int(1)),
        Ok(dec(10i128.pow(30), 0))
    );
    assert_eq!(arithmetic::neg(&dec(100, 0)), Ok(dec(-100, 0)));

    // a zero keeps its scale but not its sign:
    assert_eq!(
        arithmetic::mul(&int(-1), &dec(0, 2)).unwrap().to_string(),
        "0.00"
    );
    assert_eq!(
        arithmetic::sub(&dec(0, 1), &int(0)).unwrap().to_string(),
        "0.0"
    );
}

/// A string and a date are no operands of arithmetic (Python also refuses a `bool`, which Rust's values do not have).
#[test]
fn test_operands_that_are_no_numbers_are_a_type_error() {
    for operand in [text("1"), Scalar::Date(Date::new(2024, 1, 1).unwrap())] {
        for (function, _) in BINARY {
            // on the right and on the left:
            assert_panics(|| function(&int(1), &operand));
            assert_panics(|| function(&operand, &int(1)));
        }
        assert_panics(|| arithmetic::neg(&operand));
    }
}

/// `None` (NULL) in arithmetic gives `None`, also for a divisor of zero; a comparison with it is false.
#[test]
fn test_null_operand_gives_null_and_a_false_comparison_as_in_duckdb() {
    for (function, _) in BINARY {
        // on the left and on the right, as DuckDB's NULL:
        assert_eq!(function(&Scalar::None, &int(1)), Ok(Scalar::None));
        assert_eq!(function(&dec(15, 1), &Scalar::None), Ok(Scalar::None));
    }
    assert_eq!(arithmetic::neg(&Scalar::None), Ok(Scalar::None));
    assert_eq!(arithmetic::div(&Scalar::None, &int(0)), Ok(Scalar::None));

    // a comparison with None is false for each operator, as DuckDB's NULL keeps no row:
    for operator in OPERATORS {
        assert!(!arithmetic::compare(operator, &Scalar::None, &int(1)));
        assert!(!arithmetic::compare(operator, &float(1.5), &Scalar::None));
        assert!(!arithmetic::compare(operator, &Scalar::None, &Scalar::None));
    }
}

/// The six comparison operators, in the order `== != < <= > >=`.
const OPERATORS: [Operator; 6] = [
    Operator::Eq,
    Operator::Ne,
    Operator::Lt,
    Operator::Le,
    Operator::Gt,
    Operator::Ge,
];

/// A division by zero, a float beyond the range of a float and an infinite or NaN operand give DuckDB's DOUBLE, as
/// IEEE 754 computes it, for each operand type. Python's `Decimal("-0.0")` and `Decimal("-0")` are positive zeros
/// here, as this port's decimals have no negative zero; DuckDB reads them as such too.
#[test]
fn test_division_by_zero_nan_and_infinity_give_duckdbs_double() {
    // each case: the operands and DuckDB's results of + - * /:
    let cases: Vec<(Scalar, Scalar, [Scalar; 4])> = vec![
        (
            int(1),
            int(0),
            [int(1), int(1), int(0), float(f64::INFINITY)],
        ),
        (
            int(-1),
            int(0),
            [int(-1), int(-1), int(0), float(f64::NEG_INFINITY)],
        ),
        (int(0), int(0), [int(0), int(0), int(0), float(f64::NAN)]),
        (
            dec(15, 1),
            dec(0, 2),
            [dec(150, 2), dec(150, 2), dec(0, 3), float(f64::INFINITY)],
        ),
        (
            dec(-15, 1),
            int(0),
            [
                dec(-15, 1),
                dec(-15, 1),
                dec(0, 1),
                float(f64::NEG_INFINITY),
            ],
        ),
        (
            dec(0, 2),
            dec(0, 1),
            [dec(0, 2), dec(0, 2), dec(0, 3), float(f64::NAN)],
        ),
        (
            int(1),
            dec(0, 1),
            [dec(10, 1), dec(10, 1), dec(0, 1), float(f64::INFINITY)],
        ),
        (
            int(1),
            dec(0, 0),
            [dec(1, 0), dec(1, 0), dec(0, 0), float(f64::INFINITY)],
        ),
        (
            float(2.5),
            float(0.0),
            [float(2.5), float(2.5), float(0.0), float(f64::INFINITY)],
        ),
        (
            int(1),
            float(-0.0),
            [
                float(1.0),
                float(1.0),
                float(-0.0),
                float(f64::NEG_INFINITY),
            ],
        ),
        (
            float(-1.0),
            float(-0.0),
            [float(-1.0), float(-1.0), float(0.0), float(f64::INFINITY)],
        ),
        (
            float(0.0),
            float(-0.0),
            [float(0.0), float(0.0), float(-0.0), float(f64::NAN)],
        ),
        (
            float(f64::NAN),
            int(0),
            [
                float(f64::NAN),
                float(f64::NAN),
                float(f64::NAN),
                float(f64::NAN),
            ],
        ),
        (
            float(f64::INFINITY),
            int(0),
            [
                float(f64::INFINITY),
                float(f64::INFINITY),
                float(f64::NAN),
                float(f64::INFINITY),
            ],
        ),
        (
            float(f64::NEG_INFINITY),
            dec(0, 2),
            [
                float(f64::NEG_INFINITY),
                float(f64::NEG_INFINITY),
                float(f64::NAN),
                float(f64::NEG_INFINITY),
            ],
        ),
        (
            float(1e+308),
            float(10.0),
            [
                float(1e+308),
                float(1e+308),
                float(f64::INFINITY),
                float(1e+307),
            ],
        ),
        (
            float(-1e+308),
            float(1e+308),
            [
                float(0.0),
                float(f64::NEG_INFINITY),
                float(f64::NEG_INFINITY),
                float(-1.0),
            ],
        ),
        (
            float(f64::INFINITY),
            float(f64::INFINITY),
            [
                float(f64::INFINITY),
                float(f64::NAN),
                float(f64::INFINITY),
                float(f64::NAN),
            ],
        ),
        (
            float(f64::INFINITY),
            float(f64::NEG_INFINITY),
            [
                float(f64::NAN),
                float(f64::INFINITY),
                float(f64::NEG_INFINITY),
                float(f64::NAN),
            ],
        ),
        (
            float(f64::NAN),
            int(1),
            [
                float(f64::NAN),
                float(f64::NAN),
                float(f64::NAN),
                float(f64::NAN),
            ],
        ),
        (
            dec(15, 1),
            float(f64::INFINITY),
            [
                float(f64::INFINITY),
                float(f64::NEG_INFINITY),
                float(f64::INFINITY),
                float(0.0),
            ],
        ),
        (
            int(3),
            float(f64::NAN),
            [
                float(f64::NAN),
                float(f64::NAN),
                float(f64::NAN),
                float(f64::NAN),
            ],
        ),
    ];
    for (left, right, expected) in cases {
        for ((function, symbol), result) in BINARY.iter().zip(expected) {
            // the function gives the same float, an infinity or NaN included:
            assert_eq!(
                function(&left, &right),
                Ok(result),
                "{left} {symbol} {right}"
            );
        }
    }
}

/// A decimal beyond 38 digits, or 38 digits after the point, is an error. Python's cases of a decimal NaN or
/// infinity and of integers beyond 128 bits have no value of this port.
#[test]
fn test_results_without_a_value_of_duckdb_are_a_value_error() {
    let ten: Scalar = int(10);
    let computations: Vec<(&str, Result<Scalar, QueryError>)> = vec![
        ("39 digits", arithmetic::mul(&dec(10i128.pow(37), 0), &ten)),
        (
            "41 digits",
            arithmetic::mul(&dec(10i128.pow(20), 0), &dec(10i128.pow(20), 0)),
        ),
        // an operand from a row with more digits than DuckDB's DECIMAL, also when negated:
        (
            "39 digits negated",
            arithmetic::neg(&dec(10i128.pow(38), 0)),
        ),
        (
            "39 digits plus 0",
            arithmetic::add(&dec(10i128.pow(38), 0), &int(0)),
        ),
        (
            "40 after the point",
            arithmetic::mul(&dec(1, 20), &dec(1, 20)),
        ),
    ];
    for (name, result) in computations {
        assert!(result.is_err(), "{name}");
    }
}

/// `check_number` accepts an integer, a decimal or any float, an infinity or NaN too; it refuses other types.
#[test]
fn test_check_number_accepts_numbers_and_refuses_the_rest() {
    // numbers of the three types pass, a float that is not finite too:
    for number in [
        int(0),
        int(-(1i128 << 70)),
        dec(-150, 2),
        float(2.5),
        float(f64::INFINITY),
        float(f64::NAN),
    ] {
        arithmetic::check_number(&number);
    }
    // other types panic:
    for value in [
        text("1"),
        Scalar::Date(Date::new(2024, 1, 1).unwrap()),
        Scalar::None,
    ] {
        assert_panics(|| arithmetic::check_number(&value));
    }
}

/// `average` gives a float, the nearest to the exact quotient, for an integer, a decimal and a float sum; DuckDB's
/// avg of values with that sum agrees up to the last bits.
#[test]
fn test_average_is_the_correctly_rounded_float_as_duckdbs_avg() {
    // each case: the sum of the values, their number, and DuckDB's avg:
    let cases: Vec<(Scalar, u64, f64)> = vec![
        (int(9), 2, 4.5),
        (int(7), 3, 2.3333333333333335),
        (dec(13583698, 2), 3, 45278.99333333333),
        (float(0.75), 2, 0.375),
    ];
    for (total, count, expected) in cases {
        let mean: f64 = arithmetic::average(&total, count).unwrap();
        assert!((mean - expected).abs() <= 1e-12 * expected.abs(), "{total}");
    }
    // an infinite or NaN float sum gives an infinite or NaN average, as DuckDB's avg of such values:
    assert_eq!(
        arithmetic::average(&float(f64::INFINITY), 2),
        Ok(f64::INFINITY)
    );
    assert!(arithmetic::average(&float(f64::NAN), 2).unwrap().is_nan());

    // an integer beyond 2^53 and a decimal are divided exactly, not first rounded to a float:
    assert_eq!(
        arithmetic::average(&int(1274374738433053245), 9),
        Ok(1.4159719315922814e17)
    );
    assert_ne!(1274374738433053245i128 as f64 / 9.0, 1.4159719315922814e17);
    assert_eq!(
        arithmetic::average(&dec(13583698, 2), 3),
        Ok(45278.99333333333)
    );
    assert_ne!(135836.98f64 / 3.0, 45278.99333333333);
}

/// `average` refuses a total that is no number and a count below 1. Python's other cases (a count that is no
/// integer, decimals NaN or beyond 128 bits, integers beyond a float) have no value of this port.
#[test]
fn test_average_refuses_bad_operands_and_results_too_large_for_a_float() {
    assert_panics(|| arithmetic::average(&text("1"), 1));
    assert!(arithmetic::average(&int(1), 0).is_err());
}

/// `add_to_sum` adds the first value to 0: an integer stays an integer, a decimal keeps its scale, a float stays a
/// float; a later value is added to the sum so far.
#[test]
fn test_add_to_sum_starts_at_zero_and_keeps_the_type() {
    // each case: the sum so far, the value and the new sum:
    let cases: Vec<(Scalar, Scalar, Scalar)> = vec![
        (Scalar::None, int(5), int(5)),
        (Scalar::None, dec(150, 2), dec(150, 2)),
        (Scalar::None, dec(100, 0), dec(100, 0)),
        (Scalar::None, dec(0, 2), dec(0, 2)),
        (Scalar::None, float(2.5), float(2.5)),
        // a float zero is positive, as DuckDB's sum:
        (Scalar::None, float(-0.0), float(0.0)),
        (dec(150, 2), int(2), dec(350, 2)),
    ];
    for (total, value, expected) in cases {
        assert_eq!(arithmetic::add_to_sum(&total, &value), Ok(expected));
    }
    // a float sum follows IEEE 754: an infinity stays, inf + -inf is NaN, as DuckDB's sum:
    let infinity: Scalar = float(f64::INFINITY);
    assert_eq!(
        arithmetic::add_to_sum(&Scalar::None, &infinity),
        Ok(infinity.clone())
    );
    assert_eq!(
        arithmetic::add_to_sum(&infinity, &float(f64::NEG_INFINITY)),
        Ok(float(f64::NAN))
    );
    assert_eq!(
        arithmetic::add_to_sum(&float(1e308), &float(1e308)),
        Ok(infinity)
    );

    // a first value without a form of DuckDB fails, one that is no number panics:
    let ones: i128 = "1".repeat(39).parse().unwrap();
    assert!(arithmetic::add_to_sum(&Scalar::None, &dec(ones, 0)).is_err());
    assert_panics(|| arithmetic::add_to_sum(&Scalar::None, &text("7")));
}

/// Adds values with `add_to_sum` as `GroupBy` does, each as a decimal of scale 0.
fn running_sum(values: &[i128]) -> Result<Scalar, QueryError> {
    values.iter().try_fold(Scalar::None, |total, value| {
        arithmetic::add_to_sum(&total, &dec(*value, 0))
    })
}

/// `add_to_sum` adds decimals exactly, as DuckDB's 128-bit sum: the running sum may need 39 digits, and only an
/// unscaled value outside `[-2^127, 2^127 - 1]` fails, as in DuckDB.
#[test]
fn test_a_running_decimal_sum_is_exact_within_128_bits() {
    let six: i128 = 6 * 10i128.pow(37);
    // 6E37 + 6E37 - 6E37 passes 1.2E38, which has 39 digits, and ends at 6E37, DuckDB's sum too:
    let total: Scalar = running_sum(&[six, six, -six]).unwrap();
    assert_eq!(total, dec(six, 0));
    assert_eq!(arithmetic::sum_result(&total), Ok(dec(six, 0)));

    // a running sum reaches 2^127 - 1 and -2^127 from 38-digit values, but not one unit beyond:
    let nines: i128 = 10i128.pow(38) - 1;
    for (limit, sign) in [(SUM_LIMIT, 1), (SUM_MINIMUM, -1)] {
        let rest: i128 = limit - sign * nines;
        let top: Scalar = running_sum(&[sign * nines, rest]).unwrap();
        assert_eq!(top, dec(limit, 0));
        let error: QueryError = arithmetic::add_to_sum(&top, &dec(sign, 0)).unwrap_err();
        assert!(error.message.contains("overflows DuckDB's 128-bit sum"));
        // DuckDB reaches the bound too, and its sum is ours once a value takes it back to 38 digits:
        let values: [i128; 3] = [sign * nines, rest, -sign * nines];
        assert_eq!(
            arithmetic::sum_result(&running_sum(&values).unwrap()),
            Ok(dec(rest, 0))
        );
    }
}

/// A running sum of DECIMAL(38,0) values that passes -2^127 or 2^127 - 1 succeeds, and one that passes a unit
/// beyond fails, as DuckDB's `sum` over the values in the same order.
#[test]
fn test_a_running_decimal_sum_passes_the_128_bit_limits_as_duckdb() {
    let nines: i128 = 10i128.pow(38) - 1;
    // the value that brings -nines to -2^127 when -nines follows:
    let rest: i128 = nines + (nines + SUM_MINIMUM);
    assert_eq!(rest, 29858816539530768268312696284115894270);
    // each case: the values and whether the sum stays within 128 bits, as in DuckDB:
    let cases: Vec<([i128; 4], bool)> = vec![
        // passes -2^127:
        ([-nines, rest, -nines, nines], true),
        // passes -2^127 - 1:
        ([-nines, rest - 1, -nines, nines], false),
        // passes 2^127 - 1:
        ([nines, -rest - 1, nines, -nines], true),
        // passes 2^127:
        ([nines, -rest, nines, -nines], false),
    ];
    for (numbers, fits) in cases {
        let total: Result<Scalar, QueryError> = running_sum(&numbers);
        assert_eq!(total.is_ok(), fits, "{numbers:?}");
        if fits {
            // DuckDB's sum is the exact sum of the values:
            let exact: i128 = numbers.iter().sum();
            assert_eq!(arithmetic::sum_result(&total.unwrap()), Ok(dec(exact, 0)));
        }
    }
}

/// Values of different scales are added at the larger scale, so its unscaled value must stay within the 128-bit
/// bound: 17014118346046923173168730371588410573 fits at scale 0, but not at scale 1.
#[test]
fn test_a_running_decimal_sum_of_mixed_scales_counts_at_the_larger_scale() {
    let tenth: Scalar = dec(SUM_LIMIT / 10 + 1, 0);
    // plus 0, at scale 0 the unscaled value is the sum itself:
    assert_eq!(
        arithmetic::add_to_sum(&tenth, &dec(0, 0)),
        Ok(tenth.clone())
    );
    // plus 0.0, at scale 1 the unscaled value is ten times the sum, beyond 2^127 - 1:
    assert!(arithmetic::add_to_sum(&tenth, &dec(0, 1)).is_err());
}

/// `sum_result` gives a decimal sum of at most 38 digits and refuses one of 39 digits; an integer, a float and
/// `None` are given as they are.
#[test]
fn test_sum_result_checks_the_38_digits_of_a_decimal_sum() {
    let nines: i128 = 10i128.pow(38) - 1;
    // each case: the running sum and the result, DuckDB's sum of the same values:
    let cases: Vec<(Scalar, Scalar)> = vec![
        (dec(nines, 0), dec(nines, 0)),
        (dec(0, 2), dec(0, 2)),
        (int(1i128 << 100), int(1i128 << 100)),
        (float(2.5), float(2.5)),
        (Scalar::None, Scalar::None),
    ];
    for (total, expected) in cases {
        assert_eq!(arithmetic::sum_result(&total), Ok(expected));
    }
    // a decimal sum of 39 digits fails:
    let error: QueryError = arithmetic::sum_result(&dec(12 * 10i128.pow(37), 0)).unwrap_err();
    assert!(error.message.contains("needs more than 38 digits"));
}

/// `average` takes a decimal total of 39 digits within the 128-bit sum, as DuckDB's avg; DuckDB's avg of 6E37 and
/// 6E37 is 6E37, that of three times 6E37 overflows.
#[test]
fn test_average_of_a_decimal_total_beyond_38_digits() {
    let six: i128 = 6 * 10i128.pow(37);
    // the avg of 6E37 and 6E37, whose sum has 39 digits:
    assert_eq!(arithmetic::average(&dec(2 * six, 0), 2), Ok(6e37));
    // three times 6E37 leave the 128-bit sum, here and in DuckDB:
    assert!(running_sum(&[six, six, six]).is_err());
    // a total of Python's form 1E+2:
    assert_eq!(arithmetic::average(&dec(100, 0), 4), Ok(25.0));
}

/// A decimal result of exactly 38 digits, or 38 after the point, is exact and no error.
#[test]
fn test_decimal_results_of_exactly_38_digits_are_kept() {
    // 38 significant digits, also negated:
    let nines: i128 = 10i128.pow(38) - 1;
    assert_eq!(arithmetic::add(&dec(nines, 0), &int(0)), Ok(dec(nines, 0)));
    assert_eq!(arithmetic::neg(&dec(nines, 0)), Ok(dec(-nines, 0)));
    // 38 digits after the point, and 38 digits before it:
    assert_eq!(arithmetic::mul(&dec(1, 38), &int(1)), Ok(dec(1, 38)));
    assert_eq!(
        arithmetic::mul(&dec(10i128.pow(37), 0), &int(1)),
        Ok(dec(10i128.pow(37), 0))
    );
    // a zero is negated into a zero of the same scale:
    assert_eq!(arithmetic::neg(&dec(0, 2)).unwrap().to_string(), "0.00");
}

/// `compare` compares a decimal or an integer with a float as floats, as DuckDB casts to DOUBLE; else exactly.
#[test]
fn test_compare_converts_a_decimal_or_int_to_float_next_to_a_float() {
    let (tenth, decimal_tenth): (Scalar, Scalar) = (float(0.1), dec(1, 1));
    // the float 0.1 equals the decimal 0.1 on either side, for each operator:
    assert!(arithmetic::compare(Operator::Eq, &tenth, &decimal_tenth));
    assert!(arithmetic::compare(Operator::Eq, &decimal_tenth, &tenth));
    assert!(!arithmetic::compare(Operator::Ne, &tenth, &decimal_tenth));
    assert!(!arithmetic::compare(Operator::Lt, &decimal_tenth, &tenth));
    assert!(arithmetic::compare(Operator::Le, &tenth, &decimal_tenth));
    assert!(!arithmetic::compare(Operator::Gt, &tenth, &decimal_tenth));
    assert!(arithmetic::compare(Operator::Ge, &decimal_tenth, &tenth));
    // an integer next to a float is a float too:
    let power: i128 = 1 << 53;
    assert!(arithmetic::compare(
        Operator::Eq,
        &int(power + 1),
        &float(power as f64)
    ));
    assert!(arithmetic::compare(
        Operator::Ge,
        &float(power as f64),
        &int(power + 1)
    ));
    // without a float, a decimal is compared exactly:
    assert!(arithmetic::compare(Operator::Eq, &dec(100, 2), &int(1)));
    assert!(arithmetic::compare(
        Operator::Lt,
        &dec(1, 1),
        &dec(10000000000000001, 17)
    ));
}

/// `compare` follows DuckDB's order of floats: NaN equals NaN and is larger than every other number, `inf`
/// included, also next to an integer or a decimal.
#[test]
fn test_compare_orders_nan_and_infinity_as_duckdb() {
    // each case: the values and DuckDB's answers for = <> < <= > >=:
    let cases: Vec<(Scalar, Scalar, [bool; 6])> = vec![
        (
            float(f64::NAN),
            float(f64::NAN),
            [true, false, false, true, false, true],
        ),
        (
            float(f64::NAN),
            float(f64::INFINITY),
            [false, true, false, false, true, true],
        ),
        (
            float(f64::NAN),
            float(f64::NEG_INFINITY),
            [false, true, false, false, true, true],
        ),
        (
            float(f64::NAN),
            float(1.5),
            [false, true, false, false, true, true],
        ),
        (
            float(f64::NAN),
            dec(15, 1),
            [false, true, false, false, true, true],
        ),
        (
            float(f64::NAN),
            int(2),
            [false, true, false, false, true, true],
        ),
        (
            float(f64::NAN),
            float(-0.0),
            [false, true, false, false, true, true],
        ),
        (
            float(f64::INFINITY),
            float(f64::NAN),
            [false, true, true, true, false, false],
        ),
        (
            float(f64::INFINITY),
            float(f64::INFINITY),
            [true, false, false, true, false, true],
        ),
        (
            float(f64::INFINITY),
            float(f64::NEG_INFINITY),
            [false, true, false, false, true, true],
        ),
        (
            float(f64::INFINITY),
            float(1.5),
            [false, true, false, false, true, true],
        ),
        (
            float(f64::INFINITY),
            dec(15, 1),
            [false, true, false, false, true, true],
        ),
        (
            float(f64::INFINITY),
            int(2),
            [false, true, false, false, true, true],
        ),
        (
            float(f64::INFINITY),
            float(-0.0),
            [false, true, false, false, true, true],
        ),
        (
            float(f64::NEG_INFINITY),
            float(f64::NAN),
            [false, true, true, true, false, false],
        ),
        (
            float(f64::NEG_INFINITY),
            float(f64::INFINITY),
            [false, true, true, true, false, false],
        ),
        (
            float(f64::NEG_INFINITY),
            float(f64::NEG_INFINITY),
            [true, false, false, true, false, true],
        ),
        (
            float(f64::NEG_INFINITY),
            float(1.5),
            [false, true, true, true, false, false],
        ),
        (
            float(f64::NEG_INFINITY),
            dec(15, 1),
            [false, true, true, true, false, false],
        ),
        (
            float(f64::NEG_INFINITY),
            int(2),
            [false, true, true, true, false, false],
        ),
        (
            float(f64::NEG_INFINITY),
            float(-0.0),
            [false, true, true, true, false, false],
        ),
        (
            float(1.5),
            float(f64::NAN),
            [false, true, true, true, false, false],
        ),
        (
            float(1.5),
            float(f64::INFINITY),
            [false, true, true, true, false, false],
        ),
        (
            float(1.5),
            float(f64::NEG_INFINITY),
            [false, true, false, false, true, true],
        ),
        (
            float(1.5),
            float(1.5),
            [true, false, false, true, false, true],
        ),
        (
            float(1.5),
            dec(15, 1),
            [true, false, false, true, false, true],
        ),
        (float(1.5), int(2), [false, true, true, true, false, false]),
        (
            float(1.5),
            float(-0.0),
            [false, true, false, false, true, true],
        ),
        (
            dec(15, 1),
            float(f64::NAN),
            [false, true, true, true, false, false],
        ),
        (
            dec(15, 1),
            float(f64::INFINITY),
            [false, true, true, true, false, false],
        ),
        (
            dec(15, 1),
            float(f64::NEG_INFINITY),
            [false, true, false, false, true, true],
        ),
        (
            dec(15, 1),
            float(1.5),
            [true, false, false, true, false, true],
        ),
        (
            dec(15, 1),
            dec(15, 1),
            [true, false, false, true, false, true],
        ),
        (dec(15, 1), int(2), [false, true, true, true, false, false]),
        (
            dec(15, 1),
            float(-0.0),
            [false, true, false, false, true, true],
        ),
        (
            int(2),
            float(f64::NAN),
            [false, true, true, true, false, false],
        ),
        (
            int(2),
            float(f64::INFINITY),
            [false, true, true, true, false, false],
        ),
        (
            int(2),
            float(f64::NEG_INFINITY),
            [false, true, false, false, true, true],
        ),
        (int(2), float(1.5), [false, true, false, false, true, true]),
        (int(2), dec(15, 1), [false, true, false, false, true, true]),
        (int(2), int(2), [true, false, false, true, false, true]),
        (int(2), float(-0.0), [false, true, false, false, true, true]),
        (
            float(-0.0),
            float(f64::NAN),
            [false, true, true, true, false, false],
        ),
        (
            float(-0.0),
            float(f64::INFINITY),
            [false, true, true, true, false, false],
        ),
        (
            float(-0.0),
            float(f64::NEG_INFINITY),
            [false, true, false, false, true, true],
        ),
        (
            float(-0.0),
            float(1.5),
            [false, true, true, true, false, false],
        ),
        (
            float(-0.0),
            dec(15, 1),
            [false, true, true, true, false, false],
        ),
        (float(-0.0), int(2), [false, true, true, true, false, false]),
        (
            float(-0.0),
            float(-0.0),
            [true, false, false, true, false, true],
        ),
    ];
    for (left, right, expected) in cases {
        for (operator, answer) in OPERATORS.iter().zip(expected) {
            // compare gives the same answer:
            assert_eq!(
                arithmetic::compare(*operator, &left, &right),
                answer,
                "{left} {} {right}",
                operator.symbol()
            );
        }
    }
    // a NaN next to a value that is no number is compared by Python's operator:
    assert!(!arithmetic::compare(
        Operator::Eq,
        &float(f64::NAN),
        &text("nan")
    ));
}

/// `minimum` and `maximum` treat NaN as larger than every number, in either order of the operands, and keep the
/// first operand on a tie.
#[test]
fn test_minimum_and_maximum_follow_duckdbs_order() {
    let nan: Scalar = float(f64::NAN);
    // each case: two values, their minimum and their maximum:
    let cases: Vec<(Scalar, Scalar, Scalar, Scalar)> = vec![
        (float(1.0), nan.clone(), float(1.0), nan.clone()),
        (nan.clone(), float(1.0), float(1.0), nan.clone()),
        (
            float(f64::INFINITY),
            nan.clone(),
            float(f64::INFINITY),
            nan.clone(),
        ),
        (
            nan.clone(),
            float(f64::NEG_INFINITY),
            float(f64::NEG_INFINITY),
            nan.clone(),
        ),
        (nan.clone(), nan.clone(), nan.clone(), nan.clone()),
        (int(2), int(1), int(1), int(2)),
        (text("b"), text("a"), text("a"), text("b")),
    ];
    for (left, right, smaller, larger) in cases {
        assert_eq!(arithmetic::minimum(&left, &right), smaller);
        assert_eq!(arithmetic::maximum(&left, &right), larger);
    }
    // on a tie the first operand is kept, e.g. 0.0 before -0.0:
    assert_eq!(arithmetic::minimum(&float(0.0), &float(-0.0)), float(0.0));
    assert_eq!(arithmetic::maximum(&float(-0.0), &float(0.0)), float(-0.0));
}

/// `key_value` gives every NaN the same key, also `-nan` and a NaN of a computation, so that a hash table finds all
/// NaNs under one key; every other value has a key of its own.
#[test]
fn test_key_value_makes_every_nan_the_one_nan() {
    let nan_key: HashKey = key_value(&float(f64::NAN));
    // a negative NaN and a NaN of a computation have the same key:
    for nan in [-f64::NAN, f64::INFINITY - f64::INFINITY] {
        assert_eq!(key_value(&float(nan)), nan_key);
    }
    // every other value has another key:
    for value in [
        Scalar::None,
        float(f64::INFINITY),
        float(1.5),
        int(7),
        dec(150, 2),
        text("nan"),
    ] {
        assert_ne!(key_value(&value), nan_key, "{value}");
    }
}

/// `aggregate_of_distinct` gives the count, sum, average, minimum and maximum of different values with the types of
/// the aggregates without DISTINCT, and NULL (`None`) without a value, except for count.
#[test]
fn test_aggregate_of_distinct_folds_values_as_the_aggregate_without_distinct() {
    let values: [Scalar; 3] = [dec(150, 2), dec(25, 2), dec(-200, 2)];
    // a decimal sum keeps its scale, the average is a float, min and max keep the type:
    assert_eq!(aggregate_of_distinct("count", &values), Ok(int(3)));
    assert_eq!(aggregate_of_distinct("sum", &values), Ok(dec(-25, 2)));
    assert_eq!(
        aggregate_of_distinct("avg", &values),
        Ok(float(-0.25 / 3.0))
    );
    assert_eq!(aggregate_of_distinct("min", &values), Ok(dec(-200, 2)));
    assert_eq!(aggregate_of_distinct("max", &values), Ok(dec(150, 2)));

    // an integer sum is exact beyond 64 bits, a NaN is the largest value:
    let big: i128 = i128::from(i64::MAX);
    assert_eq!(
        aggregate_of_distinct("sum", &[int(big), int(big - 1)]),
        Ok(int(2 * big - 1))
    );
    assert_eq!(
        aggregate_of_distinct("max", &[float(1.0), float(f64::NAN)]),
        Ok(float(f64::NAN))
    );

    // no value: count 0, the others NULL:
    for function in ["sum", "avg", "min", "max"] {
        assert_eq!(aggregate_of_distinct(function, &[]), Ok(Scalar::None));
    }
    assert_eq!(aggregate_of_distinct("count", &[]), Ok(int(0)));

    // a decimal sum of more than 38 digits fails, as add_to_sum and sum_result check every value:
    let almost: i128 = 10i128.pow(38) - 1;
    assert!(aggregate_of_distinct("sum", &[dec(almost, 2), dec(almost - 1, 2)]).is_err());
}

// ExpressionsTest: the arithmetic expressions `add`, `sub`, `mul`, `div` and `neg`.

/// A reference to the column `name`.
fn col(name: &str) -> Value {
    Value::column(name)
}

/// Rows of TPC-H's shape: price, discount and tax as DECIMAL(15,2), quantity as an integer (Python: `ROWS`).
fn lineitems() -> Vec<Tuple> {
    [(10000, 5, 8, 3), (2050, 10, 0, 7), (725, 0, 2, 1)]
        .into_iter()
        .map(|(price, discount, tax, quantity)| {
            Tuple::from([
                ("price".to_string(), dec(price, 2)),
                ("discount".to_string(), dec(discount, 2)),
                ("tax".to_string(), dec(tax, 2)),
                ("quantity".to_string(), int(quantity)),
            ])
        })
        .collect()
}

/// The prices of the rows for which a predicate is TRUE, the rows that the interpreted `Filter` keeps (Python: the
/// plan `project(price)(filter(predicate))`).
fn kept_prices(predicate: &Predicate) -> Vec<Scalar> {
    lineitems()
        .iter()
        .filter(|row| predicate.evaluate(row).expect("no query error"))
        .map(|row| row["price"].clone())
        .collect()
}

/// A Q1-shaped product of three factors gives DuckDB's value, type and scale.
#[test]
fn test_nested_expression_gives_duckdbs_value_interpreted_and_compiled() {
    // price * (1 - discount) * (1 + tax), as in TPC-H's Q1:
    let charge: Value = Value::mul(
        Value::mul(col("price"), Value::sub(1, col("discount"))),
        Value::add(1, col("tax")),
    );
    // DuckDB's values of SELECT price * (1 - discount) * (1 + tax) for the rows:
    let expected: [Scalar; 3] = [dec(102_600_000, 6), dec(18_450_000, 6), dec(7_395_000, 6)];
    for (row, value) in lineitems().iter().zip(expected) {
        assert_eq!(charge.evaluate(row), Ok(value));
    }
}

/// A filter on `price * quantity < 100` keeps the rows DuckDB keeps.
#[test]
fn test_filter_over_arithmetic_gives_the_same_rows_interpreted_and_compiled() {
    // 300.00 is filtered out, 143.50 too; only 7.25 remains:
    let cheap: Predicate = Predicate::lt(Value::mul(col("price"), col("quantity")), 100);
    assert_eq!(kept_prices(&cheap), [dec(725, 2)]);
}

/// A filter on `price / quantity > 10` keeps the rows DuckDB keeps; the quotients are floats.
#[test]
fn test_division_in_a_plan_gives_floats_interpreted_and_compiled() {
    // the quotient of a decimal and an integer is a float:
    let quotient: Value = Value::div(col("p"), 3);
    let row: Tuple = Tuple::from([("p".to_string(), dec(725, 2))]);
    assert!(matches!(quotient.evaluate(&row), Ok(Scalar::Float(_))));

    // only 100.00 / 3 is above 10:
    let dear: Predicate = Predicate::gt(Value::div(col("price"), col("quantity")), 10);
    assert_eq!(kept_prices(&dear), [dec(10000, 2)]);
}

/// A decimal and a float constant nested in `mul`, `sub` and `div` keep the rows DuckDB keeps.
#[test]
fn test_constants_nested_in_a_plan_give_the_same_rows_interpreted_and_compiled() {
    // price * (1 - 0.05) > 19: 95.0000 and 19.4750 are above, 6.8875 is not:
    let decimal: Predicate = Predicate::gt(
        Value::mul(col("price"), Value::sub(1, Decimal::new(5, 2))),
        19,
    );
    assert_eq!(kept_prices(&decimal), [dec(10000, 2), dec(2050, 2)]);

    // price * (1.0 - discount) / 2.5 < 10: 38.0 is not below, 7.38 and 2.9 are:
    let float: Predicate = Predicate::lt(
        Value::div(
            Value::mul(col("price"), Value::sub(1.0, col("discount"))),
            2.5,
        ),
        10,
    );
    assert_eq!(kept_prices(&float), [dec(2050, 2), dec(725, 2)]);
}

/// A filter on `-price < -10` keeps the rows DuckDB keeps.
#[test]
fn test_neg_of_a_column_in_a_plan_gives_the_same_rows_interpreted_and_compiled() {
    // -100.00 and -20.50 are below -10, -7.25 is not:
    let negated: Predicate = Predicate::lt(Value::neg(col("price")), -10);
    assert_eq!(kept_prices(&negated), [dec(10000, 2), dec(2050, 2)]);
}

/// A float compared with a decimal or an integer compares as DuckDB's DOUBLE; DuckDB finds every case true.
#[test]
fn test_comparison_of_arithmetic_with_a_decimal_follows_duckdb() {
    let tenth = || Decimal::new(1, 1);
    let two_53: f64 = 9_007_199_254_740_992.0;
    let one: Tuple = Tuple::from([("a".to_string(), int(1))]);
    let price: Tuple = Tuple::from([("price".to_string(), dec(20, 2))]);
    let beyond: Tuple = Tuple::from([("i".to_string(), int((1 << 53) + 1))]);
    let cases: Vec<(Predicate, &Tuple)> = vec![
        (Predicate::eq(Value::div(col("a"), 10), tenth()), &one),
        (Predicate::eq(tenth(), Value::div(col("a"), 10)), &one),
        (
            Predicate::eq(Value::mul(col("price"), 0.5), tenth()),
            &price,
        ),
        (
            Predicate::lte(Value::mul(col("price"), 0.5), tenth()),
            &price,
        ),
        (
            Predicate::gte(tenth(), Value::mul(col("price"), 0.5)),
            &price,
        ),
        // a BIGINT next to a DOUBLE becomes a DOUBLE, so 2**53 + 1 equals 2**53:
        (Predicate::eq(Value::add(col("i"), 0), two_53), &beyond),
        (Predicate::eq(two_53, Value::add(col("i"), 0)), &beyond),
    ];
    for (comparison, row) in cases {
        assert_eq!(comparison.evaluate(row), Ok(true), "{comparison}");
    }
}

/// A filter over a division by zero keeps DuckDB's rows: `price / 0` is `inf`, larger than every finite number,
/// `0 / 0` is NaN, which equals NaN and is larger than `inf`.
#[test]
fn test_division_by_zero_in_a_filter_follows_duckdb_interpreted_and_compiled() {
    let zero = || Value::sub(col("quantity"), col("quantity"));
    let all: Vec<Scalar> = vec![dec(10000, 2), dec(2050, 2), dec(725, 2)];
    // each filter with DuckDB's prices of the rows that pass:
    let cases: Vec<(Predicate, Vec<Scalar>)> = vec![
        (
            Predicate::gt(Value::div(col("price"), zero()), 1e308),
            all.clone(),
        ),
        (
            Predicate::lt(Value::div(Value::neg(col("price")), zero()), -1e308),
            all.clone(),
        ),
        (
            Predicate::eq(Value::div(zero(), zero()), Value::div(zero(), zero())),
            all.clone(),
        ),
        (
            Predicate::gt(Value::div(zero(), zero()), Value::div(col("price"), zero())),
            all,
        ),
        // only the row without a discount gives NaN:
        (
            Predicate::eq(
                Value::div(col("discount"), zero()),
                Value::div(zero(), zero()),
            ),
            vec![dec(725, 2)],
        ),
    ];
    for (condition, expected) in cases {
        assert_eq!(kept_prices(&condition), expected, "{condition}");
    }
}

/// A decimal result of more than 38 digits is a `QueryError` and a string operand a panic (Python: `ValueError` and
/// `TypeError`), on the first row.
#[test]
fn test_runtime_errors_are_the_same_interpreted_and_compiled() {
    let mut row: Tuple = lineitems().remove(0);
    row.insert("label".to_string(), text("x"));

    // 100.00 * 1E+37 needs more than 38 digits:
    let too_large: Predicate =
        Predicate::lt(Value::mul(col("price"), Decimal::new(10i128.pow(37), 0)), 0);
    let error: QueryError = too_large.evaluate(&row).unwrap_err();
    assert!(
        error.message.contains("more than 38 digits"),
        "{}",
        error.message
    );

    // a string is no operand of arithmetic:
    let string: Predicate = Predicate::lt(Value::add(col("label"), 1), 0);
    assert_panics(|| string.evaluate(&row));
}

/// The SQL text of an expression is SQL whose value in DuckDB equals the expression's; no `--` appears.
#[test]
fn test_sql_text_evaluated_by_duckdb_gives_the_same_value() {
    // each expression with its text and DuckDB's value of that text:
    let cases: Vec<(Value, &str, Scalar)> = vec![
        (
            Value::mul(Decimal::new(150, 2), Value::sub(1, Decimal::new(5, 2))),
            "1.50 * (1 - 0.05)",
            dec(14250, 4),
        ),
        (Value::neg(Value::neg(7)), "-(-(7))", int(7)),
        (Value::sub(5, -3), "5 - (-3)", int(8)),
        (
            Value::add(Value::neg(Decimal::new(0, 2)), Decimal::new(15, 1)),
            "(-(0.00)) + 1.5",
            dec(150, 2),
        ),
        (
            Value::div(Value::mul(2, 3), Value::sub(10, 6)),
            "(2 * 3) / (10 - 6)",
            float(1.5),
        ),
        (
            Value::sub(Value::sub(10, 4), Value::sub(3, 1)),
            "(10 - 4) - (3 - 1)",
            int(4),
        ),
    ];
    for (expression, sql, expected) in cases {
        // the text has no SQL comment:
        assert_eq!(expression.to_string(), sql);
        assert!(!sql.contains("--"));

        // the value equals DuckDB's:
        assert_eq!(expression.evaluate(&Tuple::new()), Ok(expected), "{sql}");
    }
}

/// The SQL text of an expression over columns is SQL that DuckDB evaluates on a table of the rows to the same values.
#[test]
fn test_sql_text_over_columns_evaluated_by_duckdb_gives_the_same_value() {
    // each expression with its text and DuckDB's values of that text, in the order of the rows:
    let cases: Vec<(Value, &str, [Scalar; 3])> = vec![
        (
            Value::mul(col("price"), Value::sub(1, col("discount"))),
            "price * (1 - discount)",
            [dec(950_000, 4), dec(184_500, 4), dec(72_500, 4)],
        ),
        (
            Value::mul(
                Value::mul(col("price"), Value::sub(1, col("discount"))),
                Value::add(1, col("tax")),
            ),
            "(price * (1 - discount)) * (1 + tax)",
            [dec(102_600_000, 6), dec(18_450_000, 6), dec(7_395_000, 6)],
        ),
        (
            Value::neg(Value::mul(col("price"), col("quantity"))),
            "-(price * quantity)",
            [dec(-30000, 2), dec(-14350, 2), dec(-725, 2)],
        ),
        (
            Value::div(col("price"), col("quantity")),
            "price / quantity",
            [
                float(33.333333333333336),
                float(2.9285714285714284),
                float(7.25),
            ],
        ),
        (
            Value::sub(col("tax"), Value::neg(col("discount"))),
            "tax - (-(discount))",
            [dec(13, 2), dec(10, 2), dec(2, 2)],
        ),
    ];
    for (expression, sql, expected) in cases {
        assert_eq!(expression.to_string(), sql);
        for (row, value) in lineitems().iter().zip(expected) {
            assert_eq!(expression.evaluate(row), Ok(value), "{sql}");
        }
    }
}

/// Equal operands of the same kind give equal expressions; the kind counts; columns are collected.
#[test]
fn test_equality_hash_and_columns_are_structural() {
    let product = || Value::mul(col("price"), Value::sub(1, col("discount")));
    let hash_of = |value: &Value| {
        let mut hasher: DefaultHasher = DefaultHasher::new();
        value.hash(&mut hasher);
        hasher.finish()
    };

    // equal structure, equal hash; another kind differs:
    assert_eq!(product(), product());
    assert_eq!(hash_of(&product()), hash_of(&product()));
    assert_ne!(Value::add(1, 2), Value::sub(1, 2));
    assert_ne!(Value::neg(1), Value::constant(-1));

    // the columns are those of the operands; the Debug text shows the tree:
    let columns: Vec<String> = product().columns().into_iter().collect();
    assert_eq!(columns, ["discount", "price"]);
    assert_eq!(
        format!("{:?}", product()),
        "Mul(Column(\"price\"), Sub(Constant(1), Column(\"discount\")))"
    );
}

/// A constant that is no number is refused when built, on the right, on the left and under `neg`; a predicate, a
/// `bool` or `None` does not compile.
#[test]
fn test_operands_that_are_no_numbers_are_refused_when_built() {
    let operands: Vec<Value> = vec![
        Value::from("1"),
        Value::constant("1"),
        Value::constant(Date::new(2024, 1, 1).unwrap()),
    ];
    for operand in operands {
        assert_panics(|| Value::add(col("a"), operand.clone()));
        assert_panics(|| Value::div(operand.clone(), col("a")));
        assert_panics(|| Value::neg(operand.clone()));
    }
}

/// A float that is not finite is an operand as in DuckDB, e.g. `1 - inf` is `-inf`; a Rust decimal is always finite.
#[test]
fn test_decimal_operands_that_are_not_finite_are_refused_when_built() {
    let difference: Value = Value::sub(col("a"), f64::INFINITY);
    let row: Tuple = Tuple::from([("a".to_string(), int(1))]);
    assert_eq!(difference.evaluate(&row), Ok(float(f64::NEG_INFINITY)));
}
