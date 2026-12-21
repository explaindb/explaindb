// Code generated from system/query_processing/arithmetic.py. DO NOT EDIT.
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

//! Arithmetic on numbers with DuckDB's types, for values from rows (Python: `system/query_processing/arithmetic.py`).
//!
//! `+ - *` of integers give an integer, with a [`Decimal`] a decimal of at most 38 digits, `/` and any float give a
//! float, as DuckDB's DOUBLE. A float computes as IEEE 754 does, as DuckDB's DOUBLE: a division by zero gives an
//! infinity or NaN, and NaN equals NaN and is larger than every other number in DuckDB's order.
//!
//! [`Scalar::None`] is SQL's NULL, which an aggregate over no row gives (e.g. `sum` without GROUP BY over an empty
//! input), and a CASE without ELSE when no condition is true: arithmetic with a `None` operand gives `None`, and a
//! comparison with it is false, as DuckDB's NULL never makes a condition true.
//!
//! Where Python raises a `ValueError`, a computation DuckDB refuses (e.g. a DECIMAL of more than 38 digits), the
//! functions return a [`QueryError`] with Python's message; where Python raises a `TypeError` (an operand that is no
//! number, which no plan of the SQL translation gives), they panic. Python's integers have no size limit; here they
//! are `i128`, so an integer result beyond 128 bits is a [`QueryError`] (DuckDB already fails beyond 64 bits).

use std::cmp::Ordering;
use std::fmt;

use crate::query_processing::predicates::{
    Date, Decimal, MAX_DECIMAL_SCALE, Natural, Operator, Scalar, ScalarRef, python_float_text,
};

/// The most digits of a DECIMAL in DuckDB.
pub const DECIMAL_DIGITS: u32 = 38;

/// The largest unscaled value (the digits at the scale of the column) of a running sum of DECIMALs: DuckDB adds them
/// in a 128-bit integer (HUGEINT) and fails beyond `2^127 - 1`.
pub const SUM_LIMIT: i128 = i128::MAX;

/// The smallest unscaled value of a running sum of DECIMALs, the smallest 128-bit integer.
pub const SUM_MINIMUM: i128 = i128::MIN;

/// An error of a computation that DuckDB refuses, e.g. a DECIMAL of more than 38 digits or an overflow of a sum
/// (Python: `ValueError`); the message is Python's.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct QueryError {
    /// What went wrong, e.g. `1E+37 * 10 needs more than 38 digits, as DuckDB's DECIMAL`.
    pub message: String,
}

impl QueryError {
    /// Returns an error with the given message.
    pub fn new(message: impl Into<String>) -> QueryError {
        QueryError {
            message: message.into(),
        }
    }
}

impl fmt::Display for QueryError {
    /// Writes the message.
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}", self.message)
    }
}

impl std::error::Error for QueryError {}

/// Computes `left + right` with DuckDB's types; `None` if an operand is `None`.
///
/// # Errors
///
/// For a [`Decimal`] result of more than 38 digits, or more than 38 digits after the point, and for an integer
/// result beyond 128 bits.
///
/// # Panics
///
/// For an operand that is no number (Python: `TypeError`).
pub fn add(left: &Scalar, right: &Scalar) -> Result<Scalar, QueryError> {
    if matches!(left, Scalar::None) || matches!(right, Scalar::None) {
        return Ok(Scalar::None);
    }
    compute("+", left, right)
}

/// Computes `left - right` with DuckDB's types; `None` if an operand is `None`.
///
/// # Errors
///
/// As [`add`].
///
/// # Panics
///
/// As [`add`].
pub fn sub(left: &Scalar, right: &Scalar) -> Result<Scalar, QueryError> {
    if matches!(left, Scalar::None) || matches!(right, Scalar::None) {
        return Ok(Scalar::None);
    }
    compute("-", left, right)
}

/// Computes `left * right` with DuckDB's types; `None` if an operand is `None`.
///
/// # Errors
///
/// As [`add`].
///
/// # Panics
///
/// As [`add`].
pub fn mul(left: &Scalar, right: &Scalar) -> Result<Scalar, QueryError> {
    if matches!(left, Scalar::None) || matches!(right, Scalar::None) {
        return Ok(Scalar::None);
    }
    compute("*", left, right)
}

/// Computes `left / right`, always a float, as DuckDB's `/` gives a DOUBLE; `None` if an operand is `None`, whatever the
/// divisor. A division by zero is an infinity or NaN, as IEEE 754 computes it.
///
/// # Errors
///
/// None in this port: Python's errors for an operand too large for a float cannot occur with 128-bit integers and
/// decimals of 38 digits; the result type keeps the signature of the other functions.
///
/// # Panics
///
/// As [`add`].
pub fn div(left: &Scalar, right: &Scalar) -> Result<Scalar, QueryError> {
    if matches!(left, Scalar::None) || matches!(right, Scalar::None) {
        return Ok(Scalar::None);
    }
    check_number(left);
    check_number(right);
    Ok(Scalar::Float(compute_floats("/", left, right)))
}

/// Computes `-number` exactly; `None` for `None`.
///
/// A decimal zero stays positive, as in DuckDB (`-0.0` is `0.0`), and a decimal result is checked as one of
/// `compute`; a float is negated as IEEE 754 does, so `-0.0` is the negation of `0.0`.
///
/// # Errors
///
/// For a decimal of more than 38 digits, and for the negation of the smallest 128-bit integer.
///
/// # Panics
///
/// For an operand that is no number (Python: `TypeError`).
pub fn neg(number: &Scalar) -> Result<Scalar, QueryError> {
    match number {
        Scalar::None => Ok(Scalar::None),
        Scalar::Int(value) => value
            .checked_neg()
            .map(Scalar::Int)
            .ok_or_else(|| integer_overflow(&format!("-{value}"))),
        Scalar::Decimal(value) => Ok(Scalar::Decimal(normalized(
            &Exact::from_decimal(*value).negated(),
            || format!("-{value}"),
        )?)),
        Scalar::Float(value) => Ok(Scalar::Float(-value)),
        other => {
            check_number(other);
            unreachable!("check_number refuses every value that is no number")
        }
    }
}

/// Adds a value to the running sum of a `sum` or an `avg`, as `GroupBy` does for every value of a group;
/// `total` is `None` before the first value.
///
/// Every value, the first too, is checked: a decimal of more than 38 digits fails. A running sum of decimals is exact
/// and keeps the scale, as DuckDB's `sum`, which adds the unscaled values (the digits at the scale of the column) in a
/// 128-bit integer: on the way it may need 39 digits, e.g. `6E37 + 6E37 - 6E37`, and it fails only when its unscaled
/// value leaves `[-2^127, 2^127 - 1]`, see [`SUM_MINIMUM`] and [`SUM_LIMIT`]. Values of different scales, which a
/// column of SQL never has, count at the larger scale. The 38 digits of the final sum are checked by [`sum_result`].
///
/// Without a decimal the value is added with [`add`], to `0` if it is the first: an integer sum stays an integer,
/// and a float makes the sum a float (`-0.0` becomes `0.0`, as DuckDB's `sum`), which may become an infinity or NaN
/// (`inf + -inf`).
///
/// # Errors
///
/// For a decimal value of more than 38 digits, a decimal sum beyond DuckDB's 128-bit sum, and an integer sum beyond
/// 128 bits.
///
/// # Panics
///
/// For a value or sum that is no number (Python: `TypeError`).
pub fn add_to_sum(total: &Scalar, value: &Scalar) -> Result<Scalar, QueryError> {
    let start: Scalar = match total {
        Scalar::None => Scalar::Int(0),
        other => other.clone(),
    };
    check_number(&start);
    check_number(value);
    let decimal: bool = matches!(start, Scalar::Decimal(_)) || matches!(value, Scalar::Decimal(_));
    let float: bool = matches!(start, Scalar::Float(_)) || matches!(value, Scalar::Float(_));
    // integers, or a float, are added by add:
    if !decimal || float {
        return add(&start, value);
    }
    // the value alone must be a value of DuckDB's DECIMAL; an integer too:
    let checked: Decimal = normalized(&Exact::from_number(value), || value.to_string())?;
    let result: Exact = Exact::from_number(&start).plus(&Exact::from_decimal(checked));
    // the sum must stay within the 128-bit sum of its scale:
    result.to_decimal().map(Scalar::Decimal).ok_or_else(|| {
        QueryError::new(format!(
            "{start} + {value} overflows DuckDB's 128-bit sum of DECIMALs"
        ))
    })
}

/// Gives the result of a `sum` from its running sum, as [`add_to_sum`] computes it.
///
/// A decimal sum must fit into DuckDB's DECIMAL of 38 digits. DuckDB itself gives a sum of 39 digits within its
/// 128-bit sum, a value outside its type that fails in the next computation; here it fails at once. An integer, a
/// float and `None` (a group without a value) are the result as they are.
///
/// # Errors
///
/// For a decimal sum of more than 38 digits.
pub fn sum_result(total: &Scalar) -> Result<Scalar, QueryError> {
    match total {
        Scalar::Decimal(value) => Ok(Scalar::Decimal(normalized(
            &Exact::from_decimal(*value),
            || format!("the sum {value}"),
        )?)),
        other => Ok(other.clone()),
    }
}

/// Computes the average `total / count` as the float nearest to the exact quotient, as DuckDB's `avg`.
///
/// A decimal or an integer total is divided exactly and rounded once, by long division: `float(total) / count`
/// would round twice and can be one unit in the last place off. A float is divided with `/`. A float total that is an
/// infinity or NaN gives that infinity or NaN, as DuckDB's `avg`.
///
/// # Errors
///
/// For a `count` of 0.
///
/// # Panics
///
/// For a total that is no number (Python: `TypeError`).
pub fn average(total: &Scalar, count: u64) -> Result<f64, QueryError> {
    check_number(total);
    if count < 1 {
        return Err(QueryError::new(format!(
            "average needs a count of at least 1, not {count}"
        )));
    }
    Ok(match total {
        Scalar::Decimal(value) => {
            let mut denominator: Natural = Natural::from_u128(u128::from(count));
            for _ in 0..value.scale() {
                denominator.multiply_by(10);
            }
            nearest_float(value.coefficient(), &denominator)
        }
        Scalar::Int(value) => nearest_float(*value, &Natural::from_u128(u128::from(count))),
        Scalar::Float(value) => value / count as f64,
        _ => unreachable!("check_number refuses every value that is no number"),
    })
}

/// Returns the float nearest to the fraction `numerator / denominator`, ties to even, as Python's `/` of two
/// integers gives it; `0.0` for a numerator of 0.
///
/// The quotient is computed bit by bit, as long division on paper: 54 bits, the last for rounding, and whether a
/// remainder is left. A quotient of a 128-bit numerator and a denominator below `2^192` is far from the limits of a
/// float, so neither an infinity nor a subnormal float occurs.
///
/// # Panics
///
/// For a denominator of zero.
fn nearest_float(numerator: i128, denominator: &Natural) -> f64 {
    assert!(!denominator.is_zero(), "division by zero");
    if numerator == 0 {
        return 0.0;
    }
    let mut remainder: Natural = Natural::from_u128(numerator.unsigned_abs());
    let mut divisor: Natural = denominator.clone();
    // shift one side so that both have the same number of bits; the quotient then lies in [1/2, 2):
    let bits = |natural: &Natural| -> i32 {
        let mut count: i32 = 0;
        let mut probe: Natural = Natural::from_u128(1);
        while probe <= *natural {
            probe.shift_left(1);
            count += 1;
        }
        count
    };
    let mut exponent: i32 = bits(&remainder) - bits(&divisor);
    if exponent > 0 {
        divisor.shift_left(exponent as u32);
    } else {
        remainder.shift_left((-exponent) as u32);
    }
    // bring the quotient into [1, 2):
    if remainder < divisor {
        remainder.shift_left(1);
        exponent -= 1;
    }
    // 53 bits of the mantissa and one bit for rounding:
    let mut quotient: u64 = 0;
    for _ in 0..54 {
        quotient <<= 1;
        if remainder >= divisor {
            remainder = remainder.subtract(&divisor);
            quotient |= 1;
        }
        remainder.shift_left(1);
    }
    let sticky: bool = !remainder.is_zero();
    let round_bit: bool = quotient & 1 == 1;
    let mut mantissa: u64 = quotient >> 1;
    // round half to even:
    if round_bit && (sticky || mantissa & 1 == 1) {
        mantissa += 1;
    }
    if mantissa == 1 << 53 {
        mantissa >>= 1;
        exponent += 1;
    }
    let magnitude: f64 = mantissa as f64 * 2f64.powi(exponent - 52);
    if numerator < 0 { -magnitude } else { magnitude }
}

/// Compares two values as DuckDB compares them, for every comparison of a predicate.
///
/// A decimal or an integer compared with a float is converted to float first, as DuckDB casts a DECIMAL or an integer
/// to DOUBLE then: `1 / 10 = 0.1` is true, although the float `0.1` is not exactly the decimal `0.1`, and `2^53 + 1`
/// equals the float `2^53`. A NaN compared with a number follows DuckDB's order: NaN equals NaN and is larger than
/// every other number, `inf` included. Other values are compared as Python's operators compare them, see
/// [`ScalarRef::compare`]. A comparison with `None` (NULL) is false, as DuckDB's is NULL (UNKNOWN), which keeps no
/// row; `NOT` of it is UNKNOWN too, which the expression `Not` tests by the opposite comparison, also false with
/// `None`.
///
/// # Panics
///
/// For `<`, `<=`, `>` and `>=` between values that Python cannot order, e.g. an integer and a string (Python:
/// `TypeError`).
pub fn compare(operator: Operator, left: &Scalar, right: &Scalar) -> bool {
    if matches!(left, Scalar::None) || matches!(right, Scalar::None) {
        return false;
    }
    let (mut left_value, mut right_value): (ScalarRef<'_>, ScalarRef<'_>) =
        (left.as_scalar_ref(), right.as_scalar_ref());
    if matches!(right, Scalar::Float(_)) && matches!(left, Scalar::Int(_) | Scalar::Decimal(_)) {
        left_value = ScalarRef::Float(as_float(left));
    } else if matches!(left, Scalar::Float(_))
        && matches!(right, Scalar::Int(_) | Scalar::Decimal(_))
    {
        right_value = ScalarRef::Float(as_float(right));
    }
    let left_nan: bool = matches!(left_value, ScalarRef::Float(number) if number.is_nan());
    let right_nan: bool = matches!(right_value, ScalarRef::Float(number) if number.is_nan());
    // with a NaN and a number, compare the ranks: 1 for a NaN, 0 for any other number:
    if (left_nan || right_nan) && is_number(left) && is_number(right) {
        return ScalarRef::Int(i128::from(left_nan))
            .compare(operator, ScalarRef::Int(i128::from(right_nan)));
    }
    left_value.compare(operator, right_value)
}

/// Gives the smaller of two values in DuckDB's order, for `min` of `GroupBy`: a NaN is larger than every number.
/// Returns `right` if it is smaller, else `left`; on a tie `left`.
///
/// # Panics
///
/// For values that Python cannot order (Python: `TypeError`).
pub fn minimum(left: &Scalar, right: &Scalar) -> Scalar {
    let smaller: bool = right
        .as_scalar_ref()
        .compare(Operator::Lt, left.as_scalar_ref())
        || (is_nan(left) && !is_nan(right));
    if smaller { right.clone() } else { left.clone() }
}

/// Gives the larger of two values in DuckDB's order, for `max` of `GroupBy`: a NaN is larger than every number.
/// Returns `right` if it is larger, else `left`; on a tie `left`.
///
/// # Panics
///
/// For values that Python cannot order (Python: `TypeError`).
pub fn maximum(left: &Scalar, right: &Scalar) -> Scalar {
    let larger: bool = left
        .as_scalar_ref()
        .compare(Operator::Lt, right.as_scalar_ref())
        || (is_nan(right) && !is_nan(left));
    if larger { right.clone() } else { left.clone() }
}

/// A value as a part of the key of a hash table, of a group or of a hash join (Python: the value that `key_value`
/// gives, with Python's `==` and `hash` of a dict key).
///
/// Python's dict finds a key by `==`: the integer `1`, the decimal `1.00` and the float `1.0` are one key, the decimal
/// `0.1` and the float `0.1` are two, all NaNs are one key (by `key_value`), and `0.0` and `-0.0` are one. So every
/// number that equals a decimal of this port is that decimal with as few digits after the point as possible, and every
/// other float is kept by its bits.
#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub enum HashKey {
    /// A number equal to a decimal of this port: an integer, a decimal, or a float of such a value.
    Number(Decimal),
    /// Any other float, by its bits; all NaNs have the same bits.
    Float(u64),
    /// A string.
    Str(String),
    /// A date.
    Date(Date),
    /// `None`, which equals itself as a key, as in Python's dict.
    None,
}

impl fmt::Display for HashKey {
    /// The value of the key as Python's `str` writes it, e.g. in the message of an index that has no such key: a
    /// number as its decimal (`1` for the integer 1 and the float 1.0), any other float as Python writes it.
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            HashKey::Number(decimal) => write!(f, "{decimal}"),
            HashKey::Float(bits) => write!(f, "{}", python_float_text(f64::from_bits(*bits))),
            HashKey::Str(text) => write!(f, "{text}"),
            HashKey::Date(date) => write!(f, "{date}"),
            HashKey::None => write!(f, "None"),
        }
    }
}

/// The key of a value in a hash table, see [`HashKey`] (Python: `key_value`, which makes every NaN the one NaN).
pub fn key_value(value: &Scalar) -> HashKey {
    match value {
        Scalar::Int(value) => HashKey::Number(Decimal::new(*value, 0)),
        Scalar::Decimal(value) => HashKey::Number(value.normalized()),
        Scalar::Float(value) => float_key(*value),
        Scalar::Str(value) => HashKey::Str(value.clone()),
        Scalar::Date(value) => HashKey::Date(*value),
        Scalar::None => HashKey::None,
    }
}

/// The key of a float: the decimal it equals exactly, if a decimal of this port has its value, else its bits.
fn float_key(value: f64) -> HashKey {
    if value.is_nan() {
        return HashKey::Float(f64::NAN.to_bits());
    }
    if value == 0.0 {
        return HashKey::Number(Decimal::new(0, 0));
    }
    if value.is_infinite() {
        return HashKey::Float(value.to_bits());
    }
    let bits: u64 = value.to_bits();
    let exponent_bits: i32 = ((bits >> 52) & 0x7ff) as i32;
    let fraction: u64 = bits & ((1u64 << 52) - 1);
    // the value is mantissa * 2^exponent:
    let (mut mantissa, mut exponent): (u64, i32) = if exponent_bits == 0 {
        (fraction, -1074)
    } else {
        (fraction | (1u64 << 52), exponent_bits - 1075)
    };
    // an odd mantissa, so that the decimal below has no zero at its end:
    while mantissa % 2 == 0 {
        mantissa /= 2;
        exponent += 1;
    }
    let sign: i128 = if value < 0.0 { -1 } else { 1 };
    let exact: Option<Decimal> = if exponent >= 0 {
        // a whole number: mantissa * 2^exponent, below 2^(width + exponent), if it fits into an i128; -2^127 is
        // the one value of 128 bits that does:
        let width: i32 = (u64::BITS - mantissa.leading_zeros()) as i32;
        if width + exponent <= 127 {
            Some(Decimal::new(sign * (i128::from(mantissa) << exponent), 0))
        } else if mantissa == 1 && exponent == 127 && sign < 0 {
            Some(Decimal::new(i128::MIN, 0))
        } else {
            None
        }
    } else {
        // mantissa / 2^k = mantissa * 5^k / 10^k, with k digits after the point:
        let k: u32 = (-exponent) as u32;
        if k > MAX_DECIMAL_SCALE {
            None
        } else {
            (0..k)
                .try_fold(i128::from(mantissa), |product, _| product.checked_mul(5))
                .map(|coefficient| Decimal::new(sign * coefficient, k))
        }
    };
    exact.map_or(HashKey::Float(value.to_bits()), HashKey::Number)
}

/// Computes an aggregate over the different values of a group, for `sum(DISTINCT x)` and the like of `GroupBy`.
///
/// The values are added, compared and counted as `GroupBy` does for an aggregate without DISTINCT: a sum by
/// [`add_to_sum`] and [`sum_result`], an average by [`average`], min and max by [`minimum`] and [`maximum`]. The
/// values are folded in the order given; `GroupBy` gives them in the order it first saw them. `function` is one of
/// `count`, `sum`, `avg`, `min` and `max`; `values` are the different values of the group, without `None`. Returns
/// the number of values for `count`; for the others the aggregate, `None` without any value.
///
/// # Errors
///
/// As [`add_to_sum`] and [`sum_result`].
///
/// # Panics
///
/// For another function, and as [`add_to_sum`], [`minimum`] and [`maximum`].
pub fn aggregate_of_distinct<'a>(
    function: &str,
    values: impl IntoIterator<Item = &'a Scalar>,
) -> Result<Scalar, QueryError> {
    assert!(
        matches!(function, "count" | "sum" | "avg" | "min" | "max"),
        "unknown aggregate function: '{function}'"
    );
    let mut total: Scalar = Scalar::None;
    let mut count: u64 = 0;
    for value in values {
        count += 1;
        total = match function {
            "sum" | "avg" => add_to_sum(&total, value)?,
            _ if count == 1 => value.clone(),
            "min" => minimum(&total, value),
            "max" => maximum(&total, value),
            _ => total,
        };
    }
    match function {
        "count" => Ok(Scalar::Int(i128::from(count))),
        "sum" => sum_result(&total),
        "avg" if count > 0 => Ok(Scalar::Float(average(&total, count)?)),
        "avg" => Ok(Scalar::None),
        _ => Ok(total),
    }
}

/// Returns whether a value is a float NaN, the only value of DuckDB that differs from itself.
fn is_nan(value: &Scalar) -> bool {
    matches!(value, Scalar::Float(number) if number.is_nan())
}

/// Returns whether a value is a number: an integer, a decimal or a float.
fn is_number(value: &Scalar) -> bool {
    matches!(
        value,
        Scalar::Int(_) | Scalar::Decimal(_) | Scalar::Float(_)
    )
}

/// Converts a decimal or an integer to float for a comparison with a float, as DuckDB casts to DOUBLE: the nearest
/// float.
fn as_float(value: &Scalar) -> f64 {
    match value {
        // `as` rounds to the nearest float, ties to even, as Python's float(int):
        Scalar::Int(number) => *number as f64,
        Scalar::Decimal(number) => number.to_f64(),
        Scalar::Float(number) => *number,
        _ => unreachable!("only numbers are converted"),
    }
}

/// Checks that an operand is a number: an integer, a decimal or a float, which may be an infinity or NaN, as DuckDB's
/// DOUBLE.
///
/// # Panics
///
/// If it is no number, e.g. a string, a date or `None` (Python: `TypeError`).
pub fn check_number(operand: &Scalar) {
    assert!(
        is_number(operand),
        "arithmetic needs numbers, not {} {:?}",
        operand.as_scalar_ref().python_type_name(),
        operand
    );
}

/// Computes `left <operator> right` with the types of DuckDB, for `+ - *`.
///
/// Any float operand gives a float, as DuckDB computes in DOUBLE then. `+ - *` of two integers give an integer; with
/// a decimal operand they give the exact decimal, which must fit into 38 digits, as DuckDB's DECIMAL: DuckDB fails
/// rather than round.
///
/// # Errors
///
/// For a decimal result that needs more than 38 digits, or more than 38 digits after the point, and an integer
/// result beyond 128 bits.
///
/// # Panics
///
/// For an operand that is no number.
fn compute(operator: &str, left: &Scalar, right: &Scalar) -> Result<Scalar, QueryError> {
    check_number(left);
    check_number(right);
    if matches!(left, Scalar::Float(_)) || matches!(right, Scalar::Float(_)) {
        return Ok(Scalar::Float(compute_floats(operator, left, right)));
    }
    // the text of the computation, for an error only:
    let text = || format!("{left} {operator} {right}");
    if let (Scalar::Int(a), Scalar::Int(b)) = (left, right) {
        let result: Option<i128> = match operator {
            "+" => a.checked_add(*b),
            "-" => a.checked_sub(*b),
            _ => a.checked_mul(*b),
        };
        return result
            .map(Scalar::Int)
            .ok_or_else(|| integer_overflow(&text()));
    }
    let (a, b): (Exact, Exact) = (Exact::from_number(left), Exact::from_number(right));
    let result: Exact = match operator {
        "+" => a.plus(&b),
        "-" => a.plus(&b.negated()),
        _ => a.times(&b),
    };
    Ok(Scalar::Decimal(normalized(&result, text)?))
}

/// The error of an integer result beyond 128 bits, where Python's integer has no limit.
fn integer_overflow(text: &str) -> QueryError {
    QueryError::new(format!(
        "{text} is beyond the 128 bits of an integer of the Rust port"
    ))
}

/// Brings an exact decimal result into the form of a value of DuckDB's DECIMAL, or refuses it: at most 38 digits, at
/// most 38 after the point, and a zero is never negative (`-1 * 0.00` is `0.00`). `text` gives the text of the
/// computation for the message of an error; it runs only then, as building the text costs more than the check.
///
/// # Errors
///
/// If the result needs more than 38 digits, or more than 38 digits after the point.
fn normalized(result: &Exact, text: impl FnOnce() -> String) -> Result<Decimal, QueryError> {
    // the 38 digits are checked first, as Python's decimal context does while it computes:
    let digits: Option<i128> = result
        .magnitude
        .to_u128()
        .filter(|magnitude| *magnitude < 10u128.pow(DECIMAL_DIGITS))
        .map(|magnitude| magnitude as i128);
    let Some(magnitude) = digits else {
        return Err(QueryError::new(format!(
            "{} needs more than {DECIMAL_DIGITS} digits, as DuckDB's DECIMAL",
            text()
        )));
    };
    // the digits after the point count too: 1e-20 * 1e-20 has one significant digit but 40 after the point:
    if result.scale > DECIMAL_DIGITS {
        return Err(QueryError::new(format!(
            "{} needs more than {DECIMAL_DIGITS} digits after the point, as DuckDB's DECIMAL",
            text()
        )));
    }
    let coefficient: i128 = if result.negative {
        -magnitude
    } else {
        magnitude
    };
    Ok(Decimal::new(coefficient, result.scale))
}

/// Computes `left <operator> right` in floats, as DuckDB computes in DOUBLE with IEEE 754.
///
/// A result beyond the range of a float is an infinity (`1e308 * 10`), and an infinity or NaN operand gives what IEEE
/// 754 gives (`inf - inf` is NaN). A division by zero is an infinity with the sign of the quotient, the signs of
/// dividend and zero multiplied (`1 / -0.0` is `-inf`), and `0 / 0` and `NaN / 0` are NaN.
fn compute_floats(operator: &str, left: &Scalar, right: &Scalar) -> f64 {
    let (a, b): (f64, f64) = (as_double(left), as_double(right));
    match operator {
        "+" => a + b,
        "-" => a - b,
        "*" => a * b,
        _ if b == 0.0 => {
            if a == 0.0 || a.is_nan() {
                f64::NAN
            } else {
                f64::INFINITY.copysign(a) * 1f64.copysign(b)
            }
        }
        _ => a / b,
    }
}

/// Converts an operand to float, as DuckDB casts an integer or a DECIMAL to DOUBLE. A float stays as it is, an
/// infinity or NaN too; an integer or decimal zero becomes `0.0`, never `-0.0`, as DuckDB's integers and DECIMAL have
/// no negative zero.
fn as_double(operand: &Scalar) -> f64 {
    match operand {
        Scalar::Float(value) => *value,
        // adding 0.0 turns -0.0 into 0.0 and keeps every other value:
        other => as_float(other) + 0.0,
    }
}

/// An exact decimal of any size: `(-1 if negative) * magnitude / 10^scale` (Python: a `Decimal` computed without
/// rounding, before it is checked against DuckDB's limits).
#[derive(Clone, Debug)]
struct Exact {
    /// Whether the number is below zero; never true for zero.
    negative: bool,
    /// The digits of the number, without the decimal point.
    magnitude: Natural,
    /// The number of digits after the decimal point.
    scale: u32,
}

impl Exact {
    /// Returns a decimal as an exact number.
    fn from_decimal(value: Decimal) -> Exact {
        Exact::new(value.coefficient(), value.scale())
    }

    /// Returns an integer or a decimal as an exact number.
    ///
    /// # Panics
    ///
    /// For any other value.
    fn from_number(value: &Scalar) -> Exact {
        match value {
            Scalar::Int(number) => Exact::new(*number, 0),
            Scalar::Decimal(number) => Exact::from_decimal(*number),
            _ => unreachable!("only integers and decimals are exact"),
        }
    }

    /// Returns `coefficient / 10^scale`.
    fn new(coefficient: i128, scale: u32) -> Exact {
        Exact {
            negative: coefficient < 0,
            magnitude: Natural::from_u128(coefficient.unsigned_abs()),
            scale,
        }
    }

    /// Returns the number with the opposite sign; zero stays positive.
    fn negated(&self) -> Exact {
        Exact {
            negative: !self.negative && !self.magnitude.is_zero(),
            ..self.clone()
        }
    }

    /// Returns the magnitude at a larger scale: multiplied by `10^(scale - self.scale)`.
    fn magnitude_at(&self, scale: u32) -> Natural {
        let mut magnitude: Natural = self.magnitude.clone();
        for _ in self.scale..scale {
            magnitude.multiply_by(10);
        }
        magnitude
    }

    /// Returns the exact sum, at the larger of the two scales.
    fn plus(&self, other: &Exact) -> Exact {
        let scale: u32 = self.scale.max(other.scale);
        let (a, b): (Natural, Natural) = (self.magnitude_at(scale), other.magnitude_at(scale));
        let (negative, magnitude): (bool, Natural) = if self.negative == other.negative {
            (self.negative, a.add(&b))
        } else {
            match a.cmp(&b) {
                Ordering::Less => (other.negative, b.subtract(&a)),
                _ => (self.negative, a.subtract(&b)),
            }
        };
        Exact {
            negative: negative && !magnitude.is_zero(),
            magnitude,
            scale,
        }
    }

    /// Returns the exact product, at the sum of the two scales.
    fn times(&self, other: &Exact) -> Exact {
        let magnitude: Natural = self.magnitude.multiply(&other.magnitude);
        Exact {
            negative: (self.negative != other.negative) && !magnitude.is_zero(),
            magnitude,
            scale: self.scale + other.scale,
        }
    }

    /// Returns the number as a decimal if its unscaled value fits into an `i128`, else `None`; the scale is kept.
    fn to_decimal(&self) -> Option<Decimal> {
        let magnitude: u128 = self.magnitude.to_u128()?;
        if self.scale > MAX_DECIMAL_SCALE {
            return None;
        }
        let coefficient: i128 = if self.negative {
            0i128.checked_sub_unsigned(magnitude)?
        } else {
            i128::try_from(magnitude).ok()?
        };
        Some(Decimal::new(coefficient, self.scale))
    }
}
