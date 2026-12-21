// Code generated from system/catalog/types.py, system/catalog/records.py. DO NOT EDIT.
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

//! The types of the columns of a table: INT, DECIMAL(p,s), DATE and VARCHAR, and which values they accept (Python:
//! `system/catalog/types.py`, with the checks of `system/catalog/records.py` that reading a type needs).

use std::fmt;

use indexmap::IndexMap;

use crate::json::{Json, python_repr};
use crate::query_processing::predicates::Scalar;

/// The smallest value of INT, of a signed 64-bit integer.
pub const INT_MIN: i128 = i64::MIN as i128;

/// The largest value of INT.
pub const INT_MAX: i128 = i64::MAX as i128;

/// The kind of a column type; DECIMAL needs a precision and a scale besides.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum TypeKind {
    /// A signed 64-bit integer.
    Int,
    /// A decimal of a precision and a scale.
    Decimal,
    /// A date.
    Date,
    /// A string.
    Varchar,
}

impl TypeKind {
    /// The name of the kind, as SQL and the records write it, e.g. `INT` (Python: the value of the `StrEnum`).
    pub fn name(self) -> &'static str {
        match self {
            TypeKind::Int => "INT",
            TypeKind::Decimal => "DECIMAL",
            TypeKind::Date => "DATE",
            TypeKind::Varchar => "VARCHAR",
        }
    }
}

/// A record of a column type that [`ColumnType::from_record`] refuses, a precision and scale out of range, or a name
/// that [`check_name`](crate::catalog::schema::check_name) refuses (Python: `ValueError`).
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct RecordError {
    /// What is wrong, with Python's message.
    pub message: String,
}

impl fmt::Display for RecordError {
    /// The message.
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}", self.message)
    }
}

impl std::error::Error for RecordError {}

/// The type of a column, e.g. `INT` or `DECIMAL(15,2)`.
///
/// A value of a column has exactly the scalar of its kind: INT a [`Scalar::Int`] of 64 bits, DECIMAL a
/// [`Scalar::Decimal`], DATE a [`Scalar::Date`], VARCHAR a [`Scalar::Str`]. The fields are private: use the constants
/// [`INT`], [`DATE`], [`VARCHAR`] and the function [`decimal`], so every type has passed its checks.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub struct ColumnType {
    /// The kind of the type.
    kind: TypeKind,
    /// For DECIMAL only: the number of digits in all; `None` otherwise.
    precision: Option<u32>,
    /// For DECIMAL only: how many of the digits come after the point; `None` otherwise.
    scale: Option<u32>,
}

/// The type INT.
pub const INT: ColumnType = ColumnType {
    kind: TypeKind::Int,
    precision: None,
    scale: None,
};

/// The type DATE.
pub const DATE: ColumnType = ColumnType {
    kind: TypeKind::Date,
    precision: None,
    scale: None,
};

/// The type VARCHAR.
pub const VARCHAR: ColumnType = ColumnType {
    kind: TypeKind::Varchar,
    precision: None,
    scale: None,
};

/// Returns the type DECIMAL(precision, scale), e.g. `decimal(15, 2)` for prices in TPC-H.
///
/// # Panics
///
/// Unless `1 <= precision` and `scale <= precision` (Python: `ValueError`).
pub fn decimal(precision: u32, scale: u32) -> ColumnType {
    match ColumnType::try_decimal(i128::from(precision), i128::from(scale)) {
        Ok(column_type) => column_type,
        Err(error) => panic!("{error}"),
    }
}

impl ColumnType {
    /// Returns the type DECIMAL(precision, scale), refusing a precision and scale out of range (Python: the checks of
    /// `__post_init__`).
    ///
    /// # Errors
    ///
    /// Unless `1 <= precision` and `0 <= scale <= precision`, with Python's message; also, with a message of its own,
    /// for a precision beyond 32 bits, which Python accepts.
    pub fn try_decimal(precision: i128, scale: i128) -> Result<ColumnType, RecordError> {
        match (u32::try_from(precision), u32::try_from(scale)) {
            (Ok(p), Ok(s)) if 1 <= p && s <= p => Ok(ColumnType {
                kind: TypeKind::Decimal,
                precision: Some(p),
                scale: Some(s),
            }),
            _ if precision < 1 || scale < 0 || scale > precision => Err(RecordError {
                message: format!(
                    "DECIMAL({precision},{scale}) needs 1 <= precision and 0 <= scale <= precision"
                ),
            }),
            _ => Err(RecordError {
                message: format!(
                    "DECIMAL({precision},{scale}) has a precision beyond the 32 bits of the Rust port"
                ),
            }),
        }
    }

    /// Returns the kind of the type.
    pub fn kind(&self) -> TypeKind {
        self.kind
    }

    /// Returns the precision of a DECIMAL, `None` for another kind.
    pub fn precision(&self) -> Option<u32> {
        self.precision
    }

    /// Returns the scale of a DECIMAL, `None` for another kind.
    pub fn scale(&self) -> Option<u32> {
        self.scale
    }

    /// Returns whether a value may be stored in a column of this type: it has exactly the scalar of the kind and lies
    /// within its range (Python: `accepts`).
    ///
    /// A DECIMAL value counts its digits as written, trailing zeros included, so the decimal 1.50 has two digits
    /// after the point, and DECIMAL(15,1) refuses it. Zero has no digit before the point. A Rust string is always
    /// UTF-8, so every [`Scalar::Str`] fits VARCHAR; Python refuses a string with a lone surrogate.
    pub fn accepts(&self, value: &Scalar) -> bool {
        match (self.kind, value) {
            (TypeKind::Int, Scalar::Int(number)) => (INT_MIN..=INT_MAX).contains(number),
            (TypeKind::Decimal, Scalar::Decimal(number)) => {
                let (precision, scale): (u32, u32) =
                    (self.precision.unwrap_or(0), self.scale.unwrap_or(0));
                // e.g. 123.45 is the coefficient 12345 with the scale 2: 2 digits after the point, 3 before it; zero
                // has no digit:
                let digits: u32 = number
                    .coefficient()
                    .unsigned_abs()
                    .checked_ilog10()
                    .map_or(0, |log| log + 1);
                let integer_digits: u32 = digits.saturating_sub(number.scale());
                number.scale() <= scale && integer_digits <= precision - scale
            }
            (TypeKind::Date, Scalar::Date(_)) | (TypeKind::Varchar, Scalar::Str(_)) => true,
            _ => false,
        }
    }

    /// Returns the type as a catalog record (Python: `to_record`): `{"kind": "INT"}` or
    /// `{"kind": "DECIMAL", "precision": 15, "scale": 2}`.
    pub fn to_record(&self) -> Json {
        let mut record: IndexMap<String, Json> = IndexMap::new();
        record.insert("kind".to_string(), Json::Str(self.kind.name().to_string()));
        if let (Some(precision), Some(scale)) = (self.precision, self.scale) {
            record.insert("precision".to_string(), Json::Int(i128::from(precision)));
            record.insert("scale".to_string(), Json::Int(i128::from(scale)));
        }
        Json::Object(record)
    }

    /// Reads a type back from a record written by [`ColumnType::to_record`] (Python: `from_record`).
    ///
    /// # Errors
    ///
    /// If the record is no object, has other keys than `to_record` writes, holds a value of another type, names an
    /// unknown kind, or gives a precision and scale out of range; with Python's messages.
    pub fn from_record(record: &Json) -> Result<ColumnType, RecordError> {
        let decimal_kind: Json = Json::Str(TypeKind::Decimal.name().to_string());
        if let Json::Object(fields) = record
            && fields.get("kind") == Some(&decimal_kind)
        {
            let fields: &IndexMap<String, Json> =
                record_fields(record, &["kind", "precision", "scale"], "a DECIMAL type")?;
            return ColumnType::try_decimal(
                record_int(&fields["precision"], "the precision of DECIMAL")?,
                record_int(&fields["scale"], "the scale of DECIMAL")?,
            );
        }
        let fields: &IndexMap<String, Json> = record_fields(record, &["kind"], "a column type")?;
        let kind: &str = record_str(&fields["kind"], "the kind")?;
        match kind {
            "INT" => Ok(INT),
            "DATE" => Ok(DATE),
            "VARCHAR" => Ok(VARCHAR),
            _ => Err(RecordError {
                message: format!("unknown kind of column type {}", python_repr(kind)),
            }),
        }
    }
}

impl fmt::Display for ColumnType {
    /// The type as in SQL, e.g. `INT` or `DECIMAL(15,2)` (Python: `__str__`).
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match (self.precision, self.scale) {
            (Some(precision), Some(scale)) => write!(f, "DECIMAL({precision},{scale})"),
            _ => write!(f, "{}", self.kind.name()),
        }
    }
}

/// Checks that a record is an object with exactly the given keys (Python: `record_fields`; the keys of a JSON
/// object are always strings, so Python's check of keys that are no `str` has nothing to refuse); `what` names what
/// the record describes.
///
/// # Errors
///
/// If the record is no object or its keys differ from the given ones.
fn record_fields<'a>(
    record: &'a Json,
    keys: &[&str],
    what: &str,
) -> Result<&'a IndexMap<String, Json>, RecordError> {
    let Json::Object(fields) = record else {
        return Err(RecordError {
            message: format!("a record of {what} is a dict, not {}", record.python_repr()),
        });
    };
    let mut expected: Vec<&str> = keys.to_vec();
    expected.sort_unstable();
    let mut actual: Vec<&str> = fields.keys().map(String::as_str).collect();
    actual.sort_unstable();
    if expected != actual {
        // the keys as Python writes a sorted list of str:
        let list = |names: &[&str]| -> String {
            let quoted: Vec<String> = names.iter().map(|name| python_repr(name)).collect();
            format!("[{}]", quoted.join(", "))
        };
        return Err(RecordError {
            message: format!(
                "a record of {what} has the keys {}, not {}",
                list(&expected),
                list(&actual)
            ),
        });
    }
    Ok(fields)
}

/// Checks that a value of a record is a string (Python: `record_str`); `what` names the value.
///
/// # Errors
///
/// If the value is no string.
fn record_str<'a>(value: &'a Json, what: &str) -> Result<&'a str, RecordError> {
    match value {
        Json::Str(text) => Ok(text),
        other => Err(RecordError {
            message: format!("{what} in a record is a str, not {}", other.python_repr()),
        }),
    }
}

/// Checks that a value of a record is an integer, not a truth value or a float (Python: `record_int`); `what` names
/// the value.
///
/// # Errors
///
/// If the value is no integer.
fn record_int(value: &Json, what: &str) -> Result<i128, RecordError> {
    match value {
        Json::Int(number) => Ok(*number),
        other => Err(RecordError {
            message: format!("{what} in a record is an int, not {}", other.python_repr()),
        }),
    }
}
