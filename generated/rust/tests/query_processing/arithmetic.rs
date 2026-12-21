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

//! Rust-only tests of the module `arithmetic` and the value types of `predicates`: what Python's own types do and
//! the port has to rebuild, e.g. the text of a float, 128-bit limits, the rounding of an average and dict keys.
//!
//! The expected values are Python's answers to the same computations (`repr`, `str`, `float`, `==`, a dict, and the
//! functions of `system/query_processing/arithmetic.py`).

use std::collections::HashSet;
use std::panic::{AssertUnwindSafe, catch_unwind};

use explaindb::query_processing::arithmetic::{self, HashKey, QueryError, key_value};
use explaindb::query_processing::predicates::{Date, Decimal, python_float_text};
use explaindb::{Operator, Scalar, ScalarRef};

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

/// A date that exists.
fn date(year: i32, month: u32, day: u32) -> Scalar {
    Scalar::Date(Date::new(year, month, day).unwrap())
}

/// `python_float_text` writes a float as Python's `repr`: shortest digits (correctly rounded where all 17 are
/// needed), `.0` for whole numbers, scientific
/// notation from `1e16` on and below `1e-4`, a two-digit exponent at least, and `nan`, `inf`, `-inf`.
#[test]
fn test_python_float_text_matches_pythons_repr() {
    // each case: the float and Python's repr of it:
    let cases: Vec<(f64, &str)> = vec![
        (0.1, "0.1"),
        (1e16, "1e+16"),
        (1.5e16, "1.5e+16"),
        (9999999999999998.0, "9999999999999998.0"),
        (1e-5, "1e-05"),
        (0.0001, "0.0001"),
        (123.456, "123.456"),
        (-0.0, "-0.0"),
        (0.0, "0.0"),
        (5e-324, "5e-324"),
        (1.7976931348623157e308, "1.7976931348623157e+308"),
        (f64::INFINITY, "inf"),
        (f64::NEG_INFINITY, "-inf"),
        (f64::NAN, "nan"),
        (1e22, "1e+22"),
        (2.5, "2.5"),
        // a tie in the last of fewer digits (823849900334458.25 and 97610977572194.625 exactly): Python rounds to the
        // even one:
        (823849900334458.2, "823849900334458.2"),
        (97610977572194.62, "97610977572194.62"),
        // 17 digits on a tie between two last digits (3.44599151611328125 and -1871062060253205.25 exactly):
        // Python rounds to the even one:
        (f64::from_bits(0x400b_9164_0000_0000), "3.4459915161132812"),
        (f64::from_bits(0xc31a_96e2_55d1_0055), "-1871062060253205.2"),
    ];
    for (value, expected) in cases {
        assert_eq!(python_float_text(value), expected);
        // a scalar float is written the same way:
        assert_eq!(float(value).to_string(), expected);
    }
}

/// A decimal is written as Python's `str(Decimal)`: with all digits of its scale, and in scientific notation once
/// its first digit stands more than six places after the point, a zero too.
#[test]
fn test_decimal_display_matches_pythons_str() {
    // each case: coefficient and scale, and Python's str of that Decimal:
    let cases: Vec<(i128, u32, &str)> = vec![
        (950, 2, "9.50"),
        (1, 7, "1E-7"),
        (0, 7, "0E-7"),
        (-5, 2, "-0.05"),
        (123, 0, "123"),
        (1, 6, "0.000001"),
    ];
    for (coefficient, scale, expected) in cases {
        assert_eq!(Decimal::new(coefficient, scale).to_string(), expected);
    }
}

/// `Decimal::to_f64` gives the nearest float, as Python's `float(Decimal)`, also for 38 digits and a negative zero
/// never appears.
#[test]
fn test_decimal_to_f64_matches_pythons_float() {
    // each case: coefficient and scale, and Python's float of that Decimal:
    let cases: Vec<(i128, u32, f64)> = vec![
        (
            12345678901234567890123456789012345678,
            0,
            1.2345678901234568e37,
        ),
        (
            -12345678901234567890123456789012345678,
            19,
            -1.2345678901234568e18,
        ),
        (i128::MAX, 38, 1.7014118346046923),
        (1, 1, 0.1),
        (-5, 2, -0.05),
    ];
    for (coefficient, scale, expected) in cases {
        let value: f64 = Decimal::new(coefficient, scale).to_f64();
        assert_eq!(value, expected, "{coefficient}E-{scale}");
    }
    // a decimal zero is the positive float zero:
    assert_eq!(Decimal::new(0, 7).to_f64().to_bits(), 0.0f64.to_bits());
}

/// `Date::new` accepts the dates Python's `datetime.date` accepts and refuses the others; a date is written as
/// Python's `str` writes it, with four digits of the year.
#[test]
fn test_date_new_accepts_pythons_dates_and_display_matches_str() {
    // a leap day exists in 2000, divisible by 400, but not in 1900, divisible by 100:
    assert!(Date::new(2000, 2, 29).is_some());
    assert_eq!(Date::new(1900, 2, 29), None);
    // a month, year or day outside the calendar of Python:
    for (year, month, day) in [
        (2000, 13, 1),
        (0, 1, 1),
        (10000, 1, 1),
        (2023, 4, 31),
        (2023, 1, 0),
    ] {
        assert_eq!(Date::new(year, month, day), None, "{year}-{month}-{day}");
    }
    // the first and the last date of Python's calendar exist:
    assert!(Date::new(1, 1, 1).is_some());
    assert!(Date::new(9999, 12, 31).is_some());

    // Display pads with zeros as Python's str:
    assert_eq!(Date::new(7, 3, 9).unwrap().to_string(), "0007-03-09");
    assert_eq!(Date::new(1994, 1, 1).unwrap().to_string(), "1994-01-01");
}

/// An integer result beyond `i128` is a `QueryError`, where Python's unbounded integer gives the exact result: the
/// documented deviation of the port.
#[test]
fn test_integer_results_beyond_i128_are_a_query_error() {
    let computations: Vec<(&str, Result<Scalar, QueryError>)> = vec![
        ("max + 1", arithmetic::add(&int(i128::MAX), &int(1))),
        ("min - 1", arithmetic::sub(&int(i128::MIN), &int(1))),
        ("max * 2", arithmetic::mul(&int(i128::MAX), &int(2))),
        ("min * -1", arithmetic::mul(&int(i128::MIN), &int(-1))),
        ("-min", arithmetic::neg(&int(i128::MIN))),
        (
            "running sum",
            arithmetic::add_to_sum(&int(i128::MAX), &int(1)),
        ),
    ];
    for (name, result) in computations {
        // an error that names the 128 bits, not a wrapped integer:
        let error: QueryError = result.expect_err(name);
        assert!(error.message.contains("128 bits"), "{name}: {error}");
    }
    // the largest and smallest integer themselves are still results:
    assert_eq!(
        arithmetic::add(&int(i128::MAX - 1), &int(1)),
        Ok(int(i128::MAX))
    );
    assert_eq!(arithmetic::neg(&int(i128::MAX)), Ok(int(-i128::MAX)));
}

/// A decimal sum whose larger-scale operand does not fit an `i128` once rescaled, but whose exact result has at most
/// 38 digits, is Python's exact result.
#[test]
fn test_decimal_sum_exact_when_rescaled_operand_exceeds_i128() {
    // 1.8E37 with scale 0 at scale 1 is 1.8E38 > 2^127; the other operand has 38 nines at scale 1:
    let large: i128 = 18 * 10i128.pow(36);
    let nines: i128 = 10i128.pow(38) - 1;
    let expected: Scalar = dec(80000000000000000000000000000000000001, 1);
    assert!(large.checked_mul(10).is_none());

    // Python: 8000000000000000000000000000000000000.1, on either side and as a subtraction:
    assert_eq!(
        arithmetic::add(&dec(large, 0), &dec(-nines, 1)),
        Ok(expected.clone())
    );
    assert_eq!(
        arithmetic::add(&dec(-nines, 1), &int(large)),
        Ok(expected.clone())
    );
    assert_eq!(
        arithmetic::sub(&dec(large, 0), &dec(nines, 1)),
        Ok(expected)
    );
}

/// A decimal result beyond 38 digits, also a product of 76 digits, is a `QueryError` with Python's message.
#[test]
fn test_decimal_errors_carry_pythons_message() {
    let nines: i128 = 10i128.pow(38) - 1;
    // each case: the computation and Python's str of its ValueError:
    let cases: Vec<(Result<Scalar, QueryError>, String)> = vec![
        (
            arithmetic::mul(&dec(nines, 0), &dec(nines, 0)),
            format!("{nines} * {nines} needs more than 38 digits, as DuckDB's DECIMAL"),
        ),
        (
            arithmetic::mul(&dec(1, 20), &dec(1, 20)),
            "1E-20 * 1E-20 needs more than 38 digits after the point, as DuckDB's DECIMAL".to_string(),
        ),
        (
            arithmetic::add(&dec(nines, 0), &int(1)),
            format!("{nines} + 1 needs more than 38 digits, as DuckDB's DECIMAL"),
        ),
        (
            arithmetic::neg(&dec(10i128.pow(38), 0)),
            "-100000000000000000000000000000000000000 needs more than 38 digits, as DuckDB's DECIMAL"
                .to_string(),
        ),
    ];
    for (result, message) in cases {
        assert_eq!(result, Err(QueryError::new(message)));
    }
}

/// `average` of an integer total near the limits of `i128` is the correctly rounded float, as Python's `/` of
/// integers, for small and very large counts.
#[test]
fn test_average_of_integers_near_the_i128_limits_is_correctly_rounded() {
    let half: i128 = 1 << 126;
    // each case: the total, the count and Python's average:
    let cases: Vec<(i128, u64, f64)> = vec![
        (i128::MAX, 1, 1.7014118346046923e38),
        (i128::MAX, 3, 5.671372782015641e37),
        (i128::MAX, 7, 2.4305883351495603e37),
        (i128::MAX, 10u64.pow(18), 1.7014118346046924e20),
        (i128::MIN, 1, -1.7014118346046923e38),
        (i128::MIN, 3, -5.671372782015641e37),
        (i128::MIN, 7, -2.4305883351495603e37),
        (i128::MIN, 10u64.pow(18), -1.7014118346046924e20),
        (half + 1, 3, 2.8356863910078204e37),
        (-half - 3, 7, -1.2152941675747802e37),
    ];
    for (total, count, expected) in cases {
        assert_eq!(
            arithmetic::average(&int(total), count),
            Ok(expected),
            "{total} / {count}"
        );
    }
}

/// `average` of a decimal total of scale 38, the largest, is the correctly rounded float, as Python's division of the
/// exact fraction.
#[test]
fn test_average_of_decimals_of_scale_38_is_correctly_rounded() {
    let nines: i128 = 10i128.pow(38) - 1;
    // each case: the coefficient at scale 38, the count and Python's average:
    let cases: Vec<(i128, u64, f64)> = vec![
        (i128::MAX, 1, 1.7014118346046923),
        (i128::MAX, 3, 0.5671372782015641),
        (i128::MAX, 7, 0.24305883351495605),
        (i128::MAX, 10u64.pow(18), 1.7014118346046924e-18),
        (i128::MIN, 7, -0.24305883351495605),
        (i128::MIN, 10u64.pow(18), -1.7014118346046924e-18),
        (nines, 1, 1.0),
        (nines, 3, 0.3333333333333333),
        (-nines, 7, -0.14285714285714285),
        (nines, 10u64.pow(18), 1e-18),
    ];
    for (coefficient, count, expected) in cases {
        assert_eq!(
            arithmetic::average(&dec(coefficient, 38), count),
            Ok(expected),
            "{coefficient}E-38 / {count}"
        );
    }
}

/// `average` rounds an exact quotient halfway between two floats to the one with an even mantissa, and a quotient just
/// above halfway up, as Python's `/` of integers.
#[test]
fn test_average_rounds_ties_to_even() {
    let power: i128 = 1 << 53;
    // each case: the total, the count and Python's average; floats here lie 2 apart:
    let cases: Vec<(Scalar, u64, f64)> = vec![
        // 2^53 + 1 is halfway between 2^53 and 2^53 + 2, the even one wins:
        (int(power + 1), 1, 9007199254740992.0),
        (int(-power - 1), 1, -9007199254740992.0),
        // 2^53 + 3 is halfway between 2^53 + 2 and 2^53 + 4, the even one wins:
        (int(power + 3), 1, 9007199254740996.0),
        // the same ties as quotients:
        (int(2 * power + 2), 2, 9007199254740992.0),
        (int(2 * power + 6), 2, 9007199254740996.0),
        (int(3 * (power + 1)), 3, 9007199254740992.0),
        (dec(10 * (power + 1), 1), 1, 9007199254740992.0),
        // 2^53 + 1.5 is above halfway, so it rounds up:
        (int(2 * power + 3), 2, 9007199254740994.0),
    ];
    for (total, count, expected) in cases {
        assert_eq!(
            arithmetic::average(&total, count),
            Ok(expected),
            "{total} / {count}"
        );
    }
}

/// The number of different keys among values, as `len` of a Python dict with these values as keys.
fn distinct_keys(values: &[Scalar]) -> usize {
    values
        .iter()
        .map(key_value)
        .collect::<HashSet<HashKey>>()
        .len()
}

/// `key_value` makes two numbers one key exactly when Python's `==` finds them equal, as a Python dict does.
#[test]
fn test_key_value_follows_pythons_dict_key_equality() {
    // 1, Decimal("1.00") and 1.0 are one key:
    assert_eq!(distinct_keys(&[int(1), dec(100, 2), float(1.0)]), 1);
    // Decimal("0.1") and the float 0.1 are two keys, as 0.1 is not exactly a tenth:
    assert_eq!(distinct_keys(&[dec(1, 1), float(0.1)]), 2);
    // 0.0 and -0.0 are one key, also with the integer 0 and a decimal zero:
    assert_eq!(
        distinct_keys(&[float(0.0), float(-0.0), int(0), dec(0, 3)]),
        1
    );

    // 0.5 is exactly a decimal, and 2.0**100 exactly an integer:
    assert_eq!(key_value(&float(0.5)), key_value(&dec(5, 1)));
    let big: i128 = 1 << 100;
    assert_eq!(key_value(&float(big as f64)), key_value(&int(big)));
    assert_eq!(
        key_value(&float(-(big as f64))),
        key_value(&dec(-big * 100, 2))
    );
}

/// A float whose exact value no decimal of the port has gets a key equal to no other value's key, but equal to its
/// own: Python's `1e-30 == Decimal("1E-30")` and `2.0**127 == 2**127 - 1` are false.
#[test]
fn test_key_value_of_floats_without_an_exact_decimal() {
    // 1e-30 needs more than 38 digits after the point as a decimal:
    let tiny: Scalar = float(1e-30);
    assert_eq!(key_value(&tiny), key_value(&float(1e-30)));
    assert_ne!(key_value(&tiny), key_value(&dec(1, 30)));
    assert_ne!(key_value(&tiny), key_value(&int(0)));

    // 2.0**127 is one above the largest i128:
    let beyond: Scalar = float(2f64.powi(127));
    assert_eq!(key_value(&beyond), key_value(&float(2f64.powi(127))));
    assert_ne!(key_value(&beyond), key_value(&int(i128::MAX)));
    assert_ne!(key_value(&beyond), key_value(&dec(i128::MAX, 0)));

    // infinities are keys of their own:
    assert_eq!(
        distinct_keys(&[
            float(f64::INFINITY),
            float(f64::NEG_INFINITY),
            int(i128::MAX),
            int(i128::MIN)
        ]),
        4
    );
}

/// A float that equals an `i128` has the key of that integer, also at the edges of `i128`: Python's `2.0**126 ==
/// 2**126` and `-2.0**127 == -(2**127)` are true.
#[test]
fn test_key_value_of_floats_at_the_edges_of_i128() {
    // 2^126 and 3 * 2^125 are below 2^127, so they are integers of the port:
    for whole in [1i128 << 126, 3i128 << 125] {
        assert_eq!(
            key_value(&float(whole as f64)),
            key_value(&int(whole)),
            "{whole}"
        );
    }
    // -2^127 is the smallest i128:
    assert_eq!(
        key_value(&float(-(2f64.powi(127)))),
        key_value(&int(i128::MIN))
    );
}

/// A string, a date and `None` are keys different from every number, as in a Python dict.
#[test]
fn test_key_value_of_other_types_differs_from_numbers() {
    let values: Vec<Scalar> = vec![
        int(1),
        text("1"),
        text("1.0"),
        date(2001, 1, 1),
        text("2001-01-01"),
        Scalar::None,
        int(0),
        text("None"),
    ];
    // every value has a key of its own:
    assert_eq!(distinct_keys(&values), values.len());
    // equal strings, dates and None are one key each:
    assert_eq!(distinct_keys(&[text("a"), text("a")]), 1);
    assert_eq!(distinct_keys(&[date(2001, 1, 1), date(2001, 1, 1)]), 1);
    assert_eq!(distinct_keys(&[Scalar::None, Scalar::None]), 1);
}

/// `ScalarRef::compare` compares numbers of different types by their exact value, as Python, not as floats as
/// DuckDB's comparison does.
#[test]
fn test_scalar_ref_compare_across_number_types_as_python() {
    let one: Decimal = Decimal::new(1, 1);
    let half: Decimal = Decimal::new(5, 1);
    // 1 == 1.0, Decimal("0.5") == 0.5, but Decimal("0.1") != 0.1:
    assert!(ScalarRef::Int(1).compare(Operator::Eq, ScalarRef::Float(1.0)));
    assert!(ScalarRef::Decimal(half).compare(Operator::Eq, ScalarRef::Float(0.5)));
    assert!(!ScalarRef::Decimal(one).compare(Operator::Eq, ScalarRef::Float(0.1)));
    assert!(ScalarRef::Decimal(one).compare(Operator::Ne, ScalarRef::Float(0.1)));
    // the float 0.1 is slightly above a tenth:
    assert!(ScalarRef::Decimal(one).compare(Operator::Lt, ScalarRef::Float(0.1)));

    // 2^53 + 1 is larger than the float 2^53, although it converts to it:
    let power: i128 = 1 << 53;
    let (exact, rounded): (ScalarRef<'_>, ScalarRef<'_>) =
        (ScalarRef::Int(power + 1), ScalarRef::Float(power as f64));
    assert!(exact.compare(Operator::Gt, rounded));
    assert!(!exact.compare(Operator::Eq, rounded));
    assert!(rounded.compare(Operator::Lt, exact));
}

/// With a float NaN, every comparison of `ScalarRef::compare` is false but `!=`, also NaN with itself, as in Python;
/// for `<`, `<=`, `>` and `>=` between a decimal and a NaN, Python raises instead (a deviation of the README).
#[test]
fn test_scalar_ref_compare_with_nan_is_false_but_not_equal() {
    let nan: ScalarRef<'_> = ScalarRef::Float(f64::NAN);
    for other in [
        nan,
        ScalarRef::Int(1),
        ScalarRef::Decimal(Decimal::new(15, 1)),
    ] {
        // on either side:
        for (left, right) in [(nan, other), (other, nan)] {
            assert!(left.compare(Operator::Ne, right));
            for operator in [
                Operator::Eq,
                Operator::Lt,
                Operator::Le,
                Operator::Gt,
                Operator::Ge,
            ] {
                assert!(
                    !left.compare(operator, right),
                    "{left:?} {operator:?} {right:?}"
                );
            }
        }
    }
}

/// Ordering an integer and a string panics with Python's `TypeError` text; `==` between them is false.
#[test]
fn test_scalar_ref_order_of_int_and_str_panics() {
    // == and != work across the types:
    assert!(!ScalarRef::Int(1).compare(Operator::Eq, ScalarRef::Str("1")));
    assert!(ScalarRef::Int(1).compare(Operator::Ne, ScalarRef::Str("1")));

    // < panics with Python's message:
    let panic = catch_unwind(AssertUnwindSafe(|| {
        ScalarRef::Int(1).compare(Operator::Lt, ScalarRef::Str("a"))
    }))
    .expect_err("ordering int and str must panic");
    let message: String = panic.downcast_ref::<String>().cloned().unwrap_or_default();
    assert_eq!(
        message,
        "'<' not supported between instances of 'int' and 'str'"
    );
}

/// `==` of `Scalar` compares type and representation, not Python's value equality: scale, the sign of a zero and the
/// type count, and NaN equals NaN.
#[test]
fn test_scalar_eq_is_by_representation() {
    // the same value in another representation:
    assert_ne!(dec(10, 1), dec(100, 2));
    assert_ne!(float(0.0), float(-0.0));
    assert_ne!(int(1), float(1.0));
    assert_ne!(int(1), dec(1, 0));
    // the same representation, NaN included:
    assert_eq!(float(f64::NAN), float(f64::NAN));
    assert_eq!(float(f64::NAN), float(-f64::NAN));
    assert_eq!(dec(10, 1), dec(10, 1));
}
