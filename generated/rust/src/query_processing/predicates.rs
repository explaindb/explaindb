// Code generated from system/query_processing/predicates.py. DO NOT EDIT.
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

//! WHERE-clause predicates, clause combinators and the scalar values of query processing (Python:
//! `system/query_processing/predicates.py`, and the values of Python that `system/query_processing/` computes with).

use std::cmp::Ordering;
use std::fmt;
use std::hash::{Hash, Hasher};

/// An exact decimal number (Python: `decimal.Decimal`): the value is `coefficient / 10^scale`, e.g. `9.50` is the
/// coefficient 950 with the scale 2.
///
/// Like Python's `Decimal`, it keeps its scale, so `9.50` is written as `9.50`. Unlike Python's, it holds only finite
/// numbers with at most 38 digits after the point and a coefficient that fits into an `i128`, has no negative zero and
/// no positive exponent (Python's `1E+2` is the coefficient 100 with the scale 0), as the values of DuckDB's DECIMAL.
/// Its `==` compares coefficient and scale, so `1.0` and `1.00` differ; Python's `==` of numbers, which finds them
/// equal, is [`ScalarRef::compare`].
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub struct Decimal {
    /// The digits of the number, without the decimal point.
    coefficient: i128,
    /// The number of digits after the decimal point.
    scale: u32,
}

/// The largest scale of a [`Decimal`], DuckDB's most digits after the point.
pub const MAX_DECIMAL_SCALE: u32 = 38;

impl Decimal {
    /// Returns the decimal `coefficient / 10^scale`, e.g. `Decimal::new(950, 2)` for Python's `Decimal("9.50")`.
    ///
    /// # Panics
    ///
    /// If `scale` is larger than 38.
    pub fn new(coefficient: i128, scale: u32) -> Decimal {
        assert!(
            scale <= MAX_DECIMAL_SCALE,
            "a decimal has at most {MAX_DECIMAL_SCALE} digits after the point, not {scale}"
        );
        Decimal { coefficient, scale }
    }

    /// Returns the digits of the number, without the decimal point.
    pub fn coefficient(&self) -> i128 {
        self.coefficient
    }

    /// Returns the number of digits after the decimal point.
    pub fn scale(&self) -> u32 {
        self.scale
    }

    /// Returns the same value with as few digits after the point as possible, e.g. `1.5` for `1.50`, so that equal
    /// values have equal fields.
    pub fn normalized(self) -> Decimal {
        let mut result: Decimal = self;
        while result.scale > 0 && result.coefficient % 10 == 0 {
            result.coefficient /= 10;
            result.scale -= 1;
        }
        result
    }

    /// Returns the nearest float to the decimal, as Python's `float(Decimal)` does; a zero is `0.0`.
    pub fn to_f64(self) -> f64 {
        // Rust reads a decimal text exactly and rounds once to the nearest float:
        let text: String = format!("{}e-{}", self.coefficient, self.scale);
        text.parse::<f64>().unwrap_or(f64::NAN) + 0.0
    }
}

impl fmt::Display for Decimal {
    /// Writes the decimal as Python's `str` does: with all its digits after the point, e.g. `9.50`, and in
    /// scientific notation if its first digit stands more than six places after the point, e.g. `1E-7` or `0E-7`.
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let sign: &str = if self.coefficient < 0 { "-" } else { "" };
        let digits: String = self.coefficient.unsigned_abs().to_string();
        let scale: usize = self.scale as usize;
        // the exponent of the first digit, e.g. -2 for 0.05:
        let adjusted: i64 = digits.len() as i64 - 1 - scale as i64;
        if adjusted < -6 {
            // scientific notation: the first digit, the others after a point, and the exponent:
            let (first, rest): (&str, &str) = digits.split_at(1);
            let point: &str = if rest.is_empty() { "" } else { "." };
            return write!(f, "{sign}{first}{point}{rest}E{adjusted}");
        }
        if scale == 0 {
            return write!(f, "{sign}{digits}");
        }
        // fill with zeros in front, so that at least one digit stands before the point:
        let padded: String = format!("{digits:0>width$}", width = scale + 1);
        let (whole, fraction): (&str, &str) = padded.split_at(padded.len() - scale);
        write!(f, "{sign}{whole}.{fraction}")
    }
}

/// A calendar date (Python: `datetime.date`) between the years 1 and 9999.
///
/// Dates are ordered by time, as the fields are compared in the order year, month, day.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub struct Date {
    /// The year, 1 to 9999.
    year: i32,
    /// The month, 1 to 12.
    month: u32,
    /// The day of the month, 1 to the length of the month.
    day: u32,
}

impl Date {
    /// Returns the date `year`-`month`-`day`, e.g. `Date::new(1994, 1, 1)` for Python's
    /// `datetime.date(1994, 1, 1)`, or `None` if there is no such date (Python: `ValueError`): a year outside 1 to
    /// 9999, a month outside 1 to 12 or a day that the month does not have, e.g. February 29 in a year that is no
    /// leap year.
    pub fn new(year: i32, month: u32, day: u32) -> Option<Date> {
        if !(1..=9999).contains(&year) || !(1..=12).contains(&month) {
            return None;
        }
        let leap: bool = (year % 4 == 0 && year % 100 != 0) || year % 400 == 0;
        let days_in_month: u32 = match month {
            2 if leap => 29,
            2 => 28,
            4 | 6 | 9 | 11 => 30,
            _ => 31,
        };
        (1..=days_in_month)
            .contains(&day)
            .then_some(Date { year, month, day })
    }

    /// Returns the year.
    pub fn year(&self) -> i32 {
        self.year
    }

    /// Returns the month, 1 to 12.
    pub fn month(&self) -> u32 {
        self.month
    }

    /// Returns the day of the month.
    pub fn day(&self) -> u32 {
        self.day
    }
}

impl fmt::Display for Date {
    /// Writes the date as Python's `str` and `isoformat` do, e.g. `1994-01-01`.
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{:04}-{:02}-{:02}", self.year, self.month, self.day)
    }
}

/// An owned scalar value: the constant of a [`WhereClause`], and the value of a column of a row of a query plan
/// (Python: `int`, `str`, `float`, `decimal.Decimal`, `datetime.date` or `None`, SQL's NULL).
///
/// Python integers have no size limit, Rust uses `i128`, the size of DuckDB's HUGEINT, which a `sum` of BIGINT values
/// gives. Python's `bool` has no counterpart: no column of a query holds one, and the constant of a [`WhereClause`]
/// in Rust is no truth value.
///
/// Two scalars are equal (`==`) if they have the same type and the same representation: the decimals `1.0` and `1.00`
/// differ, `0.0` and `-0.0` differ, and a float NaN equals every NaN. So a test can check a value with its type and
/// scale, and a scalar can be the key of an index. Python's `==` and `<` of values, also across types, are
/// [`ScalarRef::compare`].
#[derive(Clone, Debug)]
pub enum Scalar {
    /// An integer.
    Int(i128),
    /// A string.
    Str(String),
    /// A floating-point number (Python: `float`).
    Float(f64),
    /// An exact decimal number (Python: `decimal.Decimal`).
    Decimal(Decimal),
    /// A calendar date (Python: `datetime.date`).
    Date(Date),
    /// No value (Python: `None`, SQL's NULL).
    None,
}

/// A borrowed scalar value: the value of an attribute of an object, see [`Attributes`].
///
/// It borrows strings from the object, so reading an attribute does not allocate. Its `==` is the one of [`Scalar`].
#[derive(Clone, Copy, Debug)]
pub enum ScalarRef<'a> {
    /// An integer.
    Int(i128),
    /// A string, borrowed from the object.
    Str(&'a str),
    /// A floating-point number (Python: `float`).
    Float(f64),
    /// An exact decimal number (Python: `decimal.Decimal`).
    Decimal(Decimal),
    /// A calendar date (Python: `datetime.date`).
    Date(Date),
    /// No value (Python: `None`).
    None,
}

impl fmt::Display for Scalar {
    /// Writes the value as Python's `str` does, e.g. `10`, `abc` (without quotes), `2.5`, `1e+16`, `nan`, `9.50`,
    /// `1994-01-01` or `None`; an index whose keys are scalars names its key this way in its errors.
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Scalar::Int(value) => write!(formatter, "{value}"),
            Scalar::Str(value) => write!(formatter, "{value}"),
            Scalar::Float(value) => write!(formatter, "{}", python_float_text(*value)),
            Scalar::Decimal(value) => write!(formatter, "{value}"),
            Scalar::Date(value) => write!(formatter, "{value}"),
            Scalar::None => write!(formatter, "None"),
        }
    }
}

/// Returns a float written as Python's `str` and `repr` write it: the shortest digits that give the float back,
/// with `.0` for a whole number, in scientific notation for magnitudes from `10^16` on and below `10^-4`, e.g.
/// `1e+16` or `1e-05`, and `nan`, `inf` or `-inf` for the floats without digits.
pub fn python_float_text(value: f64) -> String {
    if value.is_nan() {
        return "nan".to_string();
    }
    let sign: &str = if value.is_sign_negative() { "-" } else { "" };
    if value.is_infinite() {
        return format!("{sign}inf");
    }
    // Rust's `{:e}` gives the shortest number of digits that give the float back, e.g. `1.25e3`, as Python's `repr`;
    // but on a tie in the last of these digits, Python takes the correctly rounded one (to the even digit), as Rust's
    // exact `{:.precision$e}` does with as many digits, so the digits are written again that way:
    let shortest: String = format!("{:e}", value.abs());
    let digit_count: usize = shortest
        .split_once('e')
        .map_or(1, |(mantissa, _)| mantissa.replace('.', "").len());
    let scientific: String = format!("{:.precision$e}", value.abs(), precision = digit_count - 1);
    let (mantissa, exponent): (&str, &str) =
        scientific.split_once('e').unwrap_or((&scientific, "0"));
    let exponent: i32 = exponent.parse().unwrap_or(0);
    let digits: String = mantissa.replace('.', "");
    // the point stands after the first `point` digits:
    let point: i32 = exponent + 1;
    if (-3..=16).contains(&point) {
        let length: i32 = digits.len() as i32;
        let text: String = if point <= 0 {
            format!("0.{}{digits}", "0".repeat((-point) as usize))
        } else if point >= length {
            format!("{digits}{}.0", "0".repeat((point - length) as usize))
        } else {
            let (whole, fraction): (&str, &str) = digits.split_at(point as usize);
            format!("{whole}.{fraction}")
        };
        return format!("{sign}{text}");
    }
    let exponent_sign: char = if exponent < 0 { '-' } else { '+' };
    format!("{sign}{mantissa}e{exponent_sign}{:02}", exponent.abs())
}

impl Scalar {
    /// Returns this scalar as a borrowed [`ScalarRef`].
    pub fn as_scalar_ref(&self) -> ScalarRef<'_> {
        match self {
            Scalar::Int(value) => ScalarRef::Int(*value),
            Scalar::Str(value) => ScalarRef::Str(value),
            Scalar::Float(value) => ScalarRef::Float(*value),
            Scalar::Decimal(value) => ScalarRef::Decimal(*value),
            Scalar::Date(value) => ScalarRef::Date(*value),
            Scalar::None => ScalarRef::None,
        }
    }
}

impl ScalarRef<'_> {
    /// Returns an owned copy of this scalar.
    pub fn to_scalar(self) -> Scalar {
        match self {
            ScalarRef::Int(value) => Scalar::Int(value),
            ScalarRef::Str(value) => Scalar::Str(value.to_string()),
            ScalarRef::Float(value) => Scalar::Float(value),
            ScalarRef::Decimal(value) => Scalar::Decimal(value),
            ScalarRef::Date(value) => Scalar::Date(value),
            ScalarRef::None => Scalar::None,
        }
    }

    /// Returns the name of the Python type of this value, e.g. `int`, for messages.
    pub fn python_type_name(self) -> &'static str {
        match self {
            ScalarRef::Int(_) => "int",
            ScalarRef::Str(_) => "str",
            ScalarRef::Float(_) => "float",
            ScalarRef::Decimal(_) => "decimal.Decimal",
            ScalarRef::Date(_) => "datetime.date",
            ScalarRef::None => "NoneType",
        }
    }

    /// Returns this value as an exact number if it is one of Python's numbers (`int`, `float`, `Decimal`), and `None`
    /// for a string, `None` or a date.
    fn as_number(self) -> Option<Number> {
        match self {
            ScalarRef::Int(value) => Some(Number::integer(value)),
            ScalarRef::Float(value) => Some(Number::float(value)),
            ScalarRef::Decimal(value) => Some(Number::Finite {
                negative: value.coefficient < 0,
                magnitude: value.coefficient.unsigned_abs(),
                power_of_two: 0,
                power_of_ten: -(value.scale as i32),
            }),
            ScalarRef::Str(_) | ScalarRef::None | ScalarRef::Date(_) => None,
        }
    }

    /// Returns whether `self operator other` holds, as Python's comparison operators decide it.
    ///
    /// `==` and `!=` hold across types as in Python: numbers (`int`, `float`, `Decimal`) compare by their exact value,
    /// e.g. `1 == 1.0` and the decimal `0.5 == 0.5` (float) hold and the decimal `0.1 == 0.1` (float) does not,
    /// `None == None` holds, and values of other different types are never equal. `<`, `<=`, `>` and `>=` order numbers
    /// by their exact value, strings by their characters and dates by time; with a float NaN, every comparison but
    /// `!=` is false (Python raises `decimal.InvalidOperation` for `<`, `<=`, `>` and `>=` between a decimal and a
    /// float NaN, see the deviations in the README).
    ///
    /// # Panics
    ///
    /// For `<`, `<=`, `>` and `>=` between values that Python cannot order, e.g. an integer and a string or `None`
    /// and a number (Python: `TypeError`).
    pub fn compare(self, operator: Operator, other: ScalarRef<'_>) -> bool {
        match operator {
            Operator::Eq => self.python_eq(other),
            Operator::Ne => !self.python_eq(other),
            Operator::Lt => self.order(operator, other) == Some(Ordering::Less),
            Operator::Le => matches!(
                self.order(operator, other),
                Some(Ordering::Less | Ordering::Equal)
            ),
            Operator::Gt => self.order(operator, other) == Some(Ordering::Greater),
            Operator::Ge => matches!(
                self.order(operator, other),
                Some(Ordering::Greater | Ordering::Equal)
            ),
        }
    }

    /// Returns whether Python's `self == other` holds, see [`ScalarRef::compare`].
    fn python_eq(self, other: ScalarRef<'_>) -> bool {
        if let (Some(left), Some(right)) = (self.as_number(), other.as_number()) {
            return left.compare(&right) == Some(Ordering::Equal);
        }
        match (self, other) {
            (ScalarRef::Str(left), ScalarRef::Str(right)) => left == right,
            (ScalarRef::Date(left), ScalarRef::Date(right)) => left == right,
            (ScalarRef::None, ScalarRef::None) => true,
            _ => false,
        }
    }

    /// Returns the order of `self` and `other` as Python's `<` decides it, or `None` if they are unordered (a float
    /// NaN); `operator` is only used for the message of the panic.
    ///
    /// # Panics
    ///
    /// If Python cannot order the two values (Python: `TypeError`).
    pub fn order(self, operator: Operator, other: ScalarRef<'_>) -> Option<Ordering> {
        if let (Some(left), Some(right)) = (self.as_number(), other.as_number()) {
            return left.compare(&right);
        }
        match (self, other) {
            (ScalarRef::Str(left), ScalarRef::Str(right)) => Some(left.cmp(right)),
            (ScalarRef::Date(left), ScalarRef::Date(right)) => Some(left.cmp(&right)),
            _ => panic!(
                "'{}' not supported between instances of '{}' and '{}'",
                operator.symbol(),
                self.python_type_name(),
                other.python_type_name()
            ),
        }
    }

    /// Returns whether the two values have the same type and representation; the `==` of [`Scalar`] and
    /// [`ScalarRef`].
    fn same_representation(self, other: ScalarRef<'_>) -> bool {
        match (self, other) {
            (ScalarRef::Int(left), ScalarRef::Int(right)) => left == right,
            (ScalarRef::Str(left), ScalarRef::Str(right)) => left == right,
            (ScalarRef::Float(left), ScalarRef::Float(right)) => {
                float_bits(left) == float_bits(right)
            }
            (ScalarRef::Decimal(left), ScalarRef::Decimal(right)) => left == right,
            (ScalarRef::Date(left), ScalarRef::Date(right)) => left == right,
            (ScalarRef::None, ScalarRef::None) => true,
            _ => false,
        }
    }

    /// Feeds the type and the representation into `state`, so that values equal by
    /// [`ScalarRef::same_representation`] hash alike.
    fn representation_hash<H: Hasher>(self, state: &mut H) {
        std::mem::discriminant(&self).hash(state);
        match self {
            ScalarRef::Int(value) => value.hash(state),
            ScalarRef::Str(value) => value.hash(state),
            ScalarRef::Float(value) => float_bits(value).hash(state),
            ScalarRef::Decimal(value) => value.hash(state),
            ScalarRef::Date(value) => value.hash(state),
            ScalarRef::None => {}
        }
    }
}

/// Returns the bits of a float, the same for every NaN.
fn float_bits(value: f64) -> u64 {
    if value.is_nan() {
        f64::NAN.to_bits()
    } else {
        value.to_bits()
    }
}

impl PartialEq for ScalarRef<'_> {
    /// Equal if of the same type and representation, see [`Scalar`].
    fn eq(&self, other: &Self) -> bool {
        self.same_representation(*other)
    }
}

impl Eq for ScalarRef<'_> {}

impl Hash for ScalarRef<'_> {
    /// Consistent with `==`.
    fn hash<H: Hasher>(&self, state: &mut H) {
        self.representation_hash(state);
    }
}

impl PartialEq for Scalar {
    /// Equal if of the same type and representation, see [`Scalar`].
    fn eq(&self, other: &Self) -> bool {
        self.as_scalar_ref()
            .same_representation(other.as_scalar_ref())
    }
}

impl Eq for Scalar {}

impl Hash for Scalar {
    /// Consistent with `==`.
    fn hash<H: Hasher>(&self, state: &mut H) {
        self.as_scalar_ref().representation_hash(state);
    }
}

/// An exact number for comparisons across Python's number types: an integer, a float or a decimal.
#[derive(Clone, Copy, Debug)]
enum Number {
    /// The finite number `(-1 if negative) * magnitude * 2^power_of_two * 10^power_of_ten`.
    Finite {
        /// Whether the number is below zero.
        negative: bool,
        /// The digits of the number.
        magnitude: u128,
        /// The power of two the magnitude is multiplied with (for a float).
        power_of_two: i32,
        /// The power of ten the magnitude is multiplied with (for a decimal).
        power_of_ten: i32,
    },
    /// Infinity, negative or positive.
    Infinite {
        /// Whether it is minus infinity.
        negative: bool,
    },
    /// A float NaN, which is unordered with every number.
    Nan,
}

impl Number {
    /// Returns the integer `value` as an exact number.
    fn integer(value: i128) -> Number {
        Number::Finite {
            negative: value < 0,
            magnitude: value.unsigned_abs(),
            power_of_two: 0,
            power_of_ten: 0,
        }
    }

    /// Returns the float `value` as an exact number, from the mantissa and the exponent of its bits.
    fn float(value: f64) -> Number {
        if value.is_nan() {
            return Number::Nan;
        }
        let negative: bool = value.is_sign_negative();
        if value.is_infinite() {
            return Number::Infinite { negative };
        }
        let bits: u64 = value.to_bits();
        let exponent_bits: i32 = ((bits >> 52) & 0x7ff) as i32;
        let fraction: u64 = bits & ((1u64 << 52) - 1);
        // a subnormal float has no hidden leading 1 and the smallest exponent:
        let (mantissa, power_of_two): (u64, i32) = if exponent_bits == 0 {
            (fraction, -1074)
        } else {
            (fraction | (1u64 << 52), exponent_bits - 1075)
        };
        Number::Finite {
            negative,
            magnitude: u128::from(mantissa),
            power_of_two,
            power_of_ten: 0,
        }
    }

    /// Returns the order of two exact numbers, or `None` if one of them is NaN.
    fn compare(&self, other: &Number) -> Option<Ordering> {
        // the sign of a number: -1, 0 or 1, and whether it is infinite:
        let rank = |number: &Number| -> (i8, bool) {
            match *number {
                Number::Finite {
                    negative,
                    magnitude,
                    ..
                } => (
                    if magnitude == 0 {
                        0
                    } else if negative {
                        -1
                    } else {
                        1
                    },
                    false,
                ),
                Number::Infinite { negative } => (if negative { -1 } else { 1 }, true),
                Number::Nan => (0, false),
            }
        };
        if matches!(self, Number::Nan) || matches!(other, Number::Nan) {
            return None;
        }
        let ((left_sign, left_infinite), (right_sign, right_infinite)) = (rank(self), rank(other));
        if left_sign != right_sign {
            return Some(left_sign.cmp(&right_sign));
        }
        if left_sign == 0 {
            return Some(Ordering::Equal);
        }
        // both have the same sign; compare the magnitudes and turn the result around below zero:
        let magnitudes: Ordering = match (left_infinite, right_infinite) {
            (true, true) => Ordering::Equal,
            (true, false) => Ordering::Greater,
            (false, true) => Ordering::Less,
            (false, false) => compare_magnitudes(self, other),
        };
        Some(if left_sign < 0 {
            magnitudes.reverse()
        } else {
            magnitudes
        })
    }
}

/// Compares the magnitudes of two finite numbers exactly: both are scaled to whole numbers with the same powers of
/// two and ten, written as natural numbers of any size, and compared.
fn compare_magnitudes(left: &Number, right: &Number) -> Ordering {
    // the magnitude and the powers of a finite number; other numbers do not reach this function:
    let parts = |number: &Number| -> (u128, i32, i32) {
        match *number {
            Number::Finite {
                magnitude,
                power_of_two,
                power_of_ten,
                ..
            } => (magnitude, power_of_two, power_of_ten),
            Number::Infinite { .. } | Number::Nan => (0, 0, 0),
        }
    };
    let (left_magnitude, left_two, left_ten) = parts(left);
    let (right_magnitude, right_two, right_ten) = parts(right);
    // multiply both by the same powers, so that no negative power is left:
    let (two, ten): (i32, i32) = (left_two.min(right_two), left_ten.min(right_ten));
    let scaled = |magnitude: u128, power_of_two: i32, power_of_ten: i32| -> Natural {
        let mut natural: Natural = Natural::from_u128(magnitude);
        natural.shift_left((power_of_two - two) as u32);
        for _ in 0..(power_of_ten - ten) {
            natural.multiply_by(10);
        }
        natural
    };
    scaled(left_magnitude, left_two, left_ten).cmp(&scaled(right_magnitude, right_two, right_ten))
}

/// A natural number of any size, as digits in base `2^32`, the lowest first, without zero digits at the top (Python's
/// `int` of any size, for the exact comparisons here and the exact decimal arithmetic of
/// [`crate::query_processing::arithmetic`]).
#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct Natural(Vec<u32>);

impl Natural {
    /// Returns `value` as a natural number.
    pub(crate) fn from_u128(value: u128) -> Natural {
        let mut natural: Natural = Natural((0..4).map(|i| (value >> (32 * i)) as u32).collect());
        natural.trim();
        natural
    }

    /// Drops the zero digits at the top.
    fn trim(&mut self) {
        while self.0.last() == Some(&0) {
            self.0.pop();
        }
    }

    /// Multiplies the number by `2^bits`.
    pub(crate) fn shift_left(&mut self, bits: u32) {
        let (digits, bits): (usize, u32) = ((bits / 32) as usize, bits % 32);
        if bits > 0 {
            let mut carry: u32 = 0;
            for digit in &mut self.0 {
                let shifted: u64 = (u64::from(*digit) << bits) | u64::from(carry);
                *digit = shifted as u32;
                carry = (shifted >> 32) as u32;
            }
            self.0.push(carry);
        }
        self.0.splice(0..0, std::iter::repeat_n(0, digits));
        self.trim();
    }

    /// Multiplies the number by `factor`.
    pub(crate) fn multiply_by(&mut self, factor: u32) {
        let mut carry: u64 = 0;
        for digit in &mut self.0 {
            let product: u64 = u64::from(*digit) * u64::from(factor) + carry;
            *digit = product as u32;
            carry = product >> 32;
        }
        self.0.push(carry as u32);
        self.trim();
    }
}

impl Natural {
    /// Returns whether the number is zero.
    pub(crate) fn is_zero(&self) -> bool {
        self.0.is_empty()
    }

    /// Returns the number as a `u128`, or `None` if it has more than 128 bits.
    pub(crate) fn to_u128(&self) -> Option<u128> {
        if self.0.len() > 4 {
            return None;
        }
        Some(
            self.0
                .iter()
                .rev()
                .fold(0u128, |value, digit| (value << 32) | u128::from(*digit)),
        )
    }

    /// Returns the sum `self + other`.
    pub(crate) fn add(&self, other: &Natural) -> Natural {
        let mut digits: Vec<u32> = Vec::with_capacity(self.0.len().max(other.0.len()) + 1);
        let mut carry: u64 = 0;
        for i in 0..self.0.len().max(other.0.len()) {
            let sum: u64 = u64::from(self.0.get(i).copied().unwrap_or(0))
                + u64::from(other.0.get(i).copied().unwrap_or(0))
                + carry;
            digits.push(sum as u32);
            carry = sum >> 32;
        }
        digits.push(carry as u32);
        let mut result: Natural = Natural(digits);
        result.trim();
        result
    }

    /// Returns the difference `self - other`.
    ///
    /// # Panics
    ///
    /// If `other` is larger than `self`.
    pub(crate) fn subtract(&self, other: &Natural) -> Natural {
        assert!(*other <= *self, "a natural number cannot become negative");
        let mut digits: Vec<u32> = Vec::with_capacity(self.0.len());
        let mut borrow: i64 = 0;
        for i in 0..self.0.len() {
            let mut difference: i64 =
                i64::from(self.0[i]) - i64::from(other.0.get(i).copied().unwrap_or(0)) - borrow;
            borrow = 0;
            if difference < 0 {
                difference += 1 << 32;
                borrow = 1;
            }
            digits.push(difference as u32);
        }
        let mut result: Natural = Natural(digits);
        result.trim();
        result
    }

    /// Returns the product `self * other`, digit by digit as on paper.
    pub(crate) fn multiply(&self, other: &Natural) -> Natural {
        let mut digits: Vec<u32> = vec![0; self.0.len() + other.0.len() + 1];
        for (i, left) in self.0.iter().enumerate() {
            let mut carry: u64 = 0;
            for (j, right) in other.0.iter().enumerate() {
                let product: u64 =
                    u64::from(*left) * u64::from(*right) + u64::from(digits[i + j]) + carry;
                digits[i + j] = product as u32;
                carry = product >> 32;
            }
            let mut k: usize = i + other.0.len();
            while carry > 0 {
                let sum: u64 = u64::from(digits[k]) + carry;
                digits[k] = sum as u32;
                carry = sum >> 32;
                k += 1;
            }
        }
        let mut result: Natural = Natural(digits);
        result.trim();
        result
    }
}

impl PartialOrd for Natural {
    /// See [`Ord`].
    fn partial_cmp(&self, other: &Natural) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}

impl Ord for Natural {
    /// A number with more digits is larger; with as many digits, the highest differing digit decides.
    fn cmp(&self, other: &Natural) -> Ordering {
        self.0
            .len()
            .cmp(&other.0.len())
            .then_with(|| self.0.iter().rev().cmp(other.0.iter().rev()))
    }
}

// Keep `i64` the only integer type converted to `Scalar`: an integer literal such as `0` in
// `WhereClause::new("a", "<", 0)` compiles only because there is exactly one such conversion.
impl From<i64> for Scalar {
    /// Wraps an integer.
    fn from(value: i64) -> Self {
        Scalar::Int(i128::from(value))
    }
}

impl From<&str> for Scalar {
    /// Copies a string.
    fn from(value: &str) -> Self {
        Scalar::Str(value.to_string())
    }
}

impl From<String> for Scalar {
    /// Wraps a string.
    fn from(value: String) -> Self {
        Scalar::Str(value)
    }
}

impl From<f64> for Scalar {
    /// Wraps a float.
    fn from(value: f64) -> Self {
        Scalar::Float(value)
    }
}

impl From<Decimal> for Scalar {
    /// Wraps a decimal.
    fn from(value: Decimal) -> Self {
        Scalar::Decimal(value)
    }
}

impl From<Date> for Scalar {
    /// Wraps a date.
    fn from(value: Date) -> Self {
        Scalar::Date(value)
    }
}

/// Access to the attributes of an object by name, so that a [`WhereClause`] can read them.
///
/// Python's `WHERE_Clause` reads attributes with `getattr`; in Rust, each value type that should be filtered by a
/// [`WhereClause`] implements this trait.
pub trait Attributes {
    /// Returns the value of the attribute `name` of this object, or `None` if the object has no attribute of that
    /// name.
    fn attribute(&self, name: &str) -> Option<ScalarRef<'_>>;
}

impl Attributes for i64 {
    /// See [`Attributes::attribute`]; a number has no attributes (Python: `hasattr(5, "a")` is `False`), so a store of
    /// numbers can have an index, which then lists no object.
    fn attribute(&self, _name: &str) -> Option<ScalarRef<'_>> {
        None
    }
}

impl<T: Attributes> Attributes for Option<T> {
    /// See [`Attributes::attribute`]; `None` has no attributes (Python: `hasattr(None, "a")` is `False`), `Some(value)`
    /// has those of `value`.
    fn attribute(&self, name: &str) -> Option<ScalarRef<'_>> {
        self.as_ref()?.attribute(name)
    }
}

/// Interface for a WHERE-clause predicate that can be evaluated against a single object (row) of type `V`.
///
/// Every clause implements `Debug`, so that clauses can be printed, e.g. the clauses of a [`Disjunction`].
pub trait Clause<V>: fmt::Debug {
    /// Evaluates this clause against a single object (row) and returns `true` if the object satisfies the clause.
    ///
    /// # Panics
    ///
    /// Implementations may panic if the object does not fit the clause, see [`WhereClause`].
    fn evaluate(&self, object: &V) -> bool;

    /// Returns this clause as a single comparison [`WhereClause`] if it is one, otherwise `None` (the default). An
    /// indexed store asks this to find reads that an index can answer (Python: `isinstance(where_clause,
    /// WHERE_Clause)`). A clause that wraps a [`WhereClause`] may return the wrapped one, but only if it selects
    /// exactly the objects the wrapped one selects, as the index takes its candidates from the returned clause.
    fn as_where_clause(&self) -> Option<&WhereClause> {
        None
    }
}

/// A comparison operator of a [`WhereClause`].
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum Operator {
    /// `==`
    Eq,
    /// `!=`
    Ne,
    /// `<`
    Lt,
    /// `<=`
    Le,
    /// `>`
    Gt,
    /// `>=`
    Ge,
}

impl Operator {
    /// Returns the operator written as `symbol`, e.g. `"<="`, or `None` if the symbol is not one of the six allowed
    /// operators.
    pub fn parse(symbol: &str) -> Option<Operator> {
        match symbol {
            "==" => Some(Operator::Eq),
            "!=" => Some(Operator::Ne),
            "<" => Some(Operator::Lt),
            "<=" => Some(Operator::Le),
            ">" => Some(Operator::Gt),
            ">=" => Some(Operator::Ge),
            _ => None,
        }
    }

    /// Returns the symbol of this operator, e.g. `"<="`.
    pub fn symbol(self) -> &'static str {
        match self {
            Operator::Eq => "==",
            Operator::Ne => "!=",
            Operator::Lt => "<",
            Operator::Le => "<=",
            Operator::Gt => ">",
            Operator::Ge => ">=",
        }
    }
}

/// A WHERE clause in SQL is a clause that specifies a filter condition for selecting data (Python:
/// `WHERE_Clause`).
///
/// This clause has the form `attribute operator constant`, e.g. `a < 0`, and evaluates to true or false. Its fields
/// are private, so every clause is built by [`WhereClause::new`] and has passed its checks.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct WhereClause {
    /// Name of the attribute to read from the tested object.
    attribute: String,
    /// Comparison operator.
    operator: Operator,
    /// Constant value the attribute is compared against.
    constant: Scalar,
}

impl WhereClause {
    /// Builds a WHERE clause of the form `attribute operator constant` and sanitizes it, i.e. checks it for
    /// security reasons (Python: `__init__` and `sanitize`).
    ///
    /// `attribute` is the name of the attribute to read from the tested object, `operator` one of `==`, `!=`, `<`,
    /// `<=`, `>`, `>=`, and `constant` the scalar the attribute is compared against.
    ///
    /// Python's `isalpha` and `isalnum` also accept non-ASCII letters such as `ä`; this port accepts ASCII only.
    ///
    /// # Panics
    ///
    /// With the message of the first check that fails, in this order, as Python's asserts do:
    /// - `"invalid operator"`: the operator is not one of the six above;
    /// - `"invalid attribute"`: the attribute is empty or contains a character other than an ASCII letter;
    /// - `"invalid constant"`: the constant is a string that is empty or contains a character other than an ASCII
    ///   letter or digit.
    pub fn new(attribute: &str, operator: &str, constant: impl Into<Scalar>) -> WhereClause {
        let Some(operator) = Operator::parse(operator) else {
            panic!("invalid operator");
        };
        assert!(
            !attribute.is_empty() && attribute.chars().all(|c| c.is_ascii_alphabetic()),
            "invalid attribute"
        );
        let constant: Scalar = constant.into();
        if let Scalar::Str(text) = &constant {
            assert!(
                !text.is_empty() && text.chars().all(|c| c.is_ascii_alphanumeric()),
                "invalid constant"
            );
        }
        WhereClause {
            attribute: attribute.to_string(),
            operator,
            constant,
        }
    }

    /// Returns the name of the attribute read from the tested object.
    pub fn attribute(&self) -> &str {
        &self.attribute
    }

    /// Returns the comparison operator.
    pub fn operator(&self) -> Operator {
        self.operator
    }

    /// Returns the constant the attribute is compared against.
    pub fn constant(&self) -> &Scalar {
        &self.constant
    }
}

impl<V: Attributes> Clause<V> for WhereClause {
    /// See [`Clause::evaluate`].
    ///
    /// Reads the attribute from the object and compares it against the constant using the operator, as Python does
    /// (see [`ScalarRef::compare`]): `==` and `!=` between an integer and a string give `false` and `true`.
    ///
    /// # Panics
    ///
    /// If the object has no such attribute (Python: `AttributeError`), and for `<`, `<=`, `>`, `>=` between values
    /// that Python cannot order, e.g. an integer and a string (Python: `TypeError`).
    fn evaluate(&self, object: &V) -> bool {
        let Some(value) = object.attribute(&self.attribute) else {
            panic!("object has no attribute '{}'", self.attribute);
        };
        value.compare(self.operator, self.constant.as_scalar_ref())
    }

    /// See [`Clause::as_where_clause`]; a [`WhereClause`] returns itself.
    fn as_where_clause(&self) -> Option<&WhereClause> {
        Some(self)
    }
}

/// A disjunction is a logical operation that outputs true if at least one of the operands is true.
pub struct Disjunction<V> {
    /// The operand clauses combined by logical OR.
    pub clauses: Vec<Box<dyn Clause<V>>>,
}

impl<V> Disjunction<V> {
    /// Builds a disjunction (logical OR) over the given clauses (Python: `Disjunction(*clauses)`).
    pub fn new(clauses: Vec<Box<dyn Clause<V>>>) -> Disjunction<V> {
        Disjunction { clauses }
    }
}

impl<V> fmt::Debug for Disjunction<V> {
    /// Shows the operand clauses; written by hand so that `V` need not implement `Debug`.
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("Disjunction")
            .field("clauses", &self.clauses)
            .finish()
    }
}

impl<V> Clause<V> for Disjunction<V> {
    /// See [`Clause::evaluate`].
    ///
    /// Returns `true` as soon as any of the contained clauses evaluates to `true` (logical OR); the remaining clauses
    /// are not evaluated, as with Python's `any`. Without clauses, returns `false`. A panic of a clause, e.g. of a
    /// [`WhereClause`] on a missing attribute, passes through to the caller.
    fn evaluate(&self, object: &V) -> bool {
        self.clauses.iter().any(|clause| clause.evaluate(object))
    }
}

/// A clause that always evaluates to true.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct TrueClause;

impl<V> Clause<V> for TrueClause {
    /// See [`Clause::evaluate`].
    ///
    /// Always returns `true`.
    fn evaluate(&self, _object: &V) -> bool {
        true
    }
}

/// A clause that always evaluates to false.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct FalseClause;

impl<V> Clause<V> for FalseClause {
    /// See [`Clause::evaluate`].
    ///
    /// Always returns `false`.
    fn evaluate(&self, _object: &V) -> bool {
        false
    }
}
