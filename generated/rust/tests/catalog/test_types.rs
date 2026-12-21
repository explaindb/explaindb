// Code generated from system/tests/catalog/test_types.py. DO NOT EDIT.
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

//! Tests for the column types (Python: `system/tests/catalog/test_types.py`).

use std::panic::catch_unwind;

use explaindb::Scalar;
use explaindb::catalog::types::{
    ColumnType, DATE, INT, INT_MAX, INT_MIN, TypeKind, VARCHAR, decimal,
};
use explaindb::json::{Json, parse_json};
use explaindb::query_processing::predicates::{Date, Decimal};

/// A decimal written as Python's `Decimal` text, e.g. `"-1234567890123.45"` (without exponent).
fn dec(text: &str) -> Scalar {
    let negative: bool = text.starts_with('-');
    let digits: &str = text.trim_start_matches('-');
    let (whole, fraction): (&str, &str) = digits.split_once('.').unwrap_or((digits, ""));
    let coefficient: i128 = format!("{whole}{fraction}").parse().unwrap();
    let scale: u32 = u32::try_from(fraction.len()).unwrap();
    Scalar::Decimal(Decimal::new(
        if negative { -coefficient } else { coefficient },
        scale,
    ))
}

/// A date.
fn date(year: i32, month: u32, day: u32) -> Scalar {
    Scalar::Date(Date::new(year, month, day).unwrap())
}

/// A string.
fn text(value: &str) -> Scalar {
    Scalar::Str(value.to_string())
}

/// The JSON of a text.
fn json(text: &str) -> Json {
    parse_json(text).unwrap()
}

/// Each kind accepts values of exactly its scalar and refuses those of the other kinds.
#[test]
fn test_accepts_per_kind() {
    // for each type, values it accepts and values it refuses:
    let cases: Vec<(ColumnType, Vec<Scalar>, Vec<Scalar>)> = vec![
        (
            INT,
            vec![
                Scalar::Int(0),
                Scalar::Int(-7),
                Scalar::Int(INT_MIN),
                Scalar::Int(INT_MAX),
            ],
            vec![text("1"), dec("1"), date(2000, 1, 1)],
        ),
        (
            DATE,
            vec![date(1995, 3, 15)],
            vec![text("1995-03-15"), Scalar::Int(19950315)],
        ),
        (
            VARCHAR,
            vec![text(""), text("Customer#000000001")],
            vec![Scalar::Int(1), date(2000, 1, 1)],
        ),
        (
            decimal(15, 2),
            vec![dec("17.00"), dec("-3")],
            vec![Scalar::Int(17), text("17.00")],
        ),
    ];
    for (column_type, accepted, refused) in cases {
        for value in accepted {
            assert!(column_type.accepts(&value), "{column_type} {value}");
        }
        for value in refused {
            assert!(!column_type.accepts(&value), "{column_type} {value}");
        }
    }
}

/// DECIMAL(15,2), the type of prices in TPC-H, takes 13 digits before and 2 after the point.
#[test]
fn test_decimal_15_2() {
    let price: ColumnType = decimal(15, 2);
    assert_eq!(price.to_string(), "DECIMAL(15,2)");

    // values that fit, also with fewer digits written:
    for value in ["0", "0.05", "1.5", "-1234567890123.45", "9999999999999.99"] {
        assert!(price.accepts(&dec(value)), "{value}");
    }
    // a third digit after the point, and a 14th digit before it:
    for value in ["1.234", "12345678901234"] {
        assert!(!price.accepts(&dec(value)), "{value}");
    }
}

/// A type is written as in SQL.
#[test]
fn test_str() {
    let written: Vec<String> = [INT, DATE, VARCHAR, decimal(12, 0)]
        .iter()
        .map(ColumnType::to_string)
        .collect();
    assert_eq!(written, ["INT", "DATE", "VARCHAR", "DECIMAL(12,0)"]);
}

/// Each type is written as a record with the kind as a string and read back equal.
#[test]
fn test_record_round_trip() {
    // the records as written:
    assert_eq!(INT.to_record(), json(r#"{"kind": "INT"}"#));
    assert_eq!(
        decimal(15, 2).to_record(),
        json(r#"{"kind": "DECIMAL", "precision": 15, "scale": 2}"#)
    );

    // every type comes back equal from its record:
    for column_type in [INT, DATE, VARCHAR, decimal(15, 2)] {
        assert_eq!(
            ColumnType::from_record(&column_type.to_record()),
            Ok(column_type)
        );
    }
    assert_eq!(
        ColumnType::from_record(&json(r#"{"kind": "DATE"}"#))
            .unwrap()
            .kind(),
        TypeKind::Date
    );
}

/// INT_MIN and INT_MAX are accepted, one beyond either bound is refused.
#[test]
fn test_bounds() {
    // the bounds are those of a signed 64-bit integer:
    assert_eq!((INT_MIN, INT_MAX), (-(1i128 << 63), (1i128 << 63) - 1));

    // the bounds themselves fit, one beyond them does not:
    assert!(INT.accepts(&Scalar::Int(INT_MIN)));
    assert!(INT.accepts(&Scalar::Int(INT_MAX)));
    assert!(!INT.accepts(&Scalar::Int(INT_MIN - 1)));
    assert!(!INT.accepts(&Scalar::Int(INT_MAX + 1)));
}

/// INT refuses a float, also a whole one, and None (Python also refuses a `bool`, which Rust's scalars do not have).
#[test]
fn test_refuses_other_numbers() {
    for value in [Scalar::Float(1.0), Scalar::Float(0.5), Scalar::None] {
        assert!(!INT.accepts(&value), "{value}");
    }
}

/// A float, an int, a string and None are refused by DECIMAL, also if their value would fit.
#[test]
fn test_refuses_other_types() {
    for value in [
        Scalar::Float(1.5),
        Scalar::Int(1),
        text("1.5"),
        Scalar::None,
    ] {
        assert!(!decimal(15, 2).accepts(&value), "{value}");
    }
}

/// Trailing zeros after the point count: DECIMAL(15,1) takes 1.5 but refuses 1.50 and 0.00.
#[test]
fn test_fraction_digits_count_as_written() {
    let one_digit: ColumnType = decimal(15, 1);
    assert!(one_digit.accepts(&dec("1.5")));
    assert!(!one_digit.accepts(&dec("1.50")));
    assert!(!one_digit.accepts(&dec("0.00")));
}

/// DECIMAL(5,2) takes 3 digits before the point, negative values alike, but not a 4th.
#[test]
fn test_integer_digits_boundary() {
    let small: ColumnType = decimal(5, 2);
    // 3 digits before the point fit, with either sign:
    for value in ["999.99", "-999.99", "100"] {
        assert!(small.accepts(&dec(value)), "{value}");
    }
    // a 4th digit before the point does not fit, with either sign:
    for value in ["1000", "-1000", "1000.0"] {
        assert!(!small.accepts(&dec(value)), "{value}");
    }
}

/// DECIMAL(2,2) takes only values below 1 such as 0.99 and zero, but not 1.0.
#[test]
fn test_scale_equal_to_precision() {
    let fraction: ColumnType = decimal(2, 2);
    for value in ["0.99", "-0.01", "0", "0.00"] {
        assert!(fraction.accepts(&dec(value)), "{value}");
    }
    assert!(!fraction.accepts(&dec("1.0")));
}

/// A value of Python's exponent forms counts the digits it stands for: `1E+2` is 100 of scale 0 here, 3 digits before
/// the point; `5E-3` is 0.005, 3 after it; `0E+5` is the zero of scale 0.
#[test]
fn test_exponent_forms() {
    // 1E+2 is 100, 3 digits before the point:
    assert!(decimal(3, 0).accepts(&dec("100")));
    assert!(!decimal(2, 0).accepts(&dec("100")));

    // 5E-3 is 0.005, 3 digits after the point:
    assert!(decimal(3, 3).accepts(&dec("0.005")));
    assert!(!decimal(15, 2).accepts(&dec("0.005")));

    // zero has no digit before the point; after the point, those written count:
    assert!(decimal(1, 0).accepts(&dec("0")));
    assert!(!decimal(15, 2).accepts(&dec("0.000")));
}

/// DATE accepts a date and refuses its ISO text.
#[test]
fn test_refuses_datetime_and_str() {
    assert!(DATE.accepts(&date(1992, 1, 1)));
    assert!(!DATE.accepts(&text("1992-01-01")));
}

/// The empty string and non-ASCII text such as umlauts and emoji are accepted.
#[test]
fn test_accepts_empty_and_non_ascii() {
    for value in ["", "ä", "Größe", "日本", "\u{1f600}"] {
        assert!(VARCHAR.accepts(&text(value)), "{value}");
    }
}

/// DECIMAL needs 1 <= precision and scale <= precision: `decimal` panics (Python: `ValueError`), `try_decimal`
/// returns the error, also for a negative precision or scale.
#[test]
fn test_decimal_out_of_range() {
    // decimal panics:
    for (precision, scale) in [(0, 0), (2, 3)] {
        assert!(
            catch_unwind(|| decimal(precision, scale)).is_err(),
            "{precision} {scale}"
        );
    }
    // try_decimal returns Python's message:
    for (precision, scale) in [(0, 0), (-1, 0), (2, 3), (2, -1)] {
        let error = ColumnType::try_decimal(precision, scale).unwrap_err();
        assert!(
            error.message.contains("needs 1 <= precision"),
            "{precision} {scale}"
        );
    }
    // a precision beyond 32 bits, which Python accepts, is refused with a message of its own:
    let error = ColumnType::try_decimal(1 << 32, 0).unwrap_err();
    assert!(error.message.contains("beyond the 32 bits"));
}

/// DECIMAL(1,0) and DECIMAL(1,1), the smallest types, are valid.
#[test]
fn test_decimal_boundaries_accepted() {
    assert_eq!(decimal(1, 0).to_string(), "DECIMAL(1,0)");
    assert_eq!(decimal(1, 1).to_string(), "DECIMAL(1,1)");
}

/// A record that is no object, has other keys, values of other types or an unknown kind is refused with a message
/// that names the reason.
#[test]
fn test_refuses_malformed_records() {
    // for each record, a label and a fragment of the message that names why it is refused:
    let cases: [(&str, &str, &str); 15] = [
        // no object at all:
        (
            "a str",
            r#""INT""#,
            "a record of a column type is a dict, not 'INT'",
        ),
        (
            "a list",
            r#"["INT"]"#,
            "a record of a column type is a dict, not ['INT']",
        ),
        (
            "None",
            "null",
            "a record of a column type is a dict, not None",
        ),
        // missing or extra keys:
        ("no key", "{}", "has the keys ['kind'], not []"),
        (
            "INT with a precision",
            r#"{"kind": "INT", "precision": 15}"#,
            "a column type has the keys ['kind']",
        ),
        (
            "DECIMAL without a scale",
            r#"{"kind": "DECIMAL", "precision": 15}"#,
            "a DECIMAL type has the keys ['kind', 'precision', 'scale']",
        ),
        (
            "DECIMAL with an extra key",
            r#"{"kind": "DECIMAL", "precision": 15, "scale": 2, "extra": 0}"#,
            "a DECIMAL type has the keys ['kind', 'precision', 'scale']",
        ),
        // values of other types:
        (
            "an int kind",
            r#"{"kind": 1}"#,
            "the kind in a record is a str",
        ),
        (
            "a str precision",
            r#"{"kind": "DECIMAL", "precision": "15", "scale": 2}"#,
            "the precision of DECIMAL in a record is an int, not '15'",
        ),
        (
            "a bool scale",
            r#"{"kind": "DECIMAL", "precision": 15, "scale": true}"#,
            "the scale of DECIMAL in a record is an int, not True",
        ),
        (
            "a float precision",
            r#"{"kind": "DECIMAL", "precision": 15.0, "scale": 2}"#,
            "the precision of DECIMAL in a record is an int, not 15.0",
        ),
        // unknown kinds, also in another case:
        (
            "an unknown kind",
            r#"{"kind": "BLOB"}"#,
            "unknown kind of column type 'BLOB'",
        ),
        (
            "a lowercase kind",
            r#"{"kind": "int"}"#,
            "unknown kind of column type 'int'",
        ),
        // precision and scale out of range:
        (
            "a scale above the precision",
            r#"{"kind": "DECIMAL", "precision": 2, "scale": 3}"#,
            "needs 1 <= precision",
        ),
        (
            "a precision of 0",
            r#"{"kind": "DECIMAL", "precision": 0, "scale": 0}"#,
            "needs 1 <= precision",
        ),
    ];
    for (label, record, message) in cases {
        let error = ColumnType::from_record(&json(record)).unwrap_err();
        assert!(
            error.message.contains(message),
            "{label}: {}",
            error.message
        );
    }
}
