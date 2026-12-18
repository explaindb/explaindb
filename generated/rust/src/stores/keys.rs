// Code generated from system/stores/keys.py. DO NOT EDIT.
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

//! Object ids of the rows of a table in the key-value store: `<namespace>/<table>/<key>/`.

use crate::error::StoreError;

/// A part of a key (Python: the type `KeyPart = int | str | datetime.date`). It has exactly these three kinds, so a
/// bool or a date with a time, which Python refuses when it writes the id, cannot be written in Rust.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum KeyPart {
    /// An integer, written in decimal (Python: `int`).
    Int(i64),
    /// A text, written with `%` and `/` escaped (Python: `str`).
    Str(String),
    /// A date, written as `YYYY-MM-DD` (Python: `datetime.date`). It holds `year`, `month` and `day` as given: Python's
    /// `datetime.date` refuses a date that does not exist, e.g. the month 13, when it is created; Rust does not check
    /// the date, so it also accepts e.g. the year 0, and writes a year above 9999 with five digits.
    Date {
        /// The year, written with at least four digits.
        year: u16,
        /// The month, written with two digits.
        month: u8,
        /// The day of the month, written with two digits.
        day: u8,
    },
}

/// The escapes of a text key part, each with the character it stands for, undone in one pass by `unescape`; any other
/// `%` is refused (Python: `_ESCAPES`; Python's regular expression `_ESCAPE` that finds them becomes the scan of
/// `unescape`).
const ESCAPES: [(&str, char); 2] = [("%25", '%'), ("%2F", '/')];

/// Refuses a namespace or table name `name` that is empty or holds `/` or `%` (Python: `_check_name`); `kind` says
/// what the name names, for the message.
///
/// # Errors
///
/// Returns [`StoreError::InvalidObjectId`] if the name is empty or holds `/` or `%`.
fn check_name(kind: &str, name: &str) -> Result<(), StoreError> {
    if name.is_empty() || name.contains('/') || name.contains('%') {
        return Err(StoreError::InvalidObjectId(format!(
            "{kind} {name:?} is no non-empty str without '/' and '%'"
        )));
    }
    Ok(())
}

/// Returns the prefix of the object ids of a table, e.g. `tpch/lineitem/`, for the namespace `namespace` (like a
/// schema of PostgreSQL, e.g. `tpch`) and the name of the table `table`; the prefix ends with `/`.
///
/// No table prefix is the prefix of another one, as every name ends with `/`: `tpch/part/` is no prefix of
/// `tpch/partsupp/`.
///
/// # Errors
///
/// Returns [`StoreError::InvalidObjectId`] if a name is empty or holds `/` or `%`.
pub fn table_prefix(namespace: &str, table: &str) -> Result<String, StoreError> {
    check_name("namespace", namespace)?;
    check_name("table", table)?;
    Ok(format!("{namespace}/{table}/"))
}

/// Writes one part of a key (Python: `_key_part`): an integer in decimal, a date as `YYYY-MM-DD`, a text with `%` and
/// `/` escaped. Returns the part `part` as written in an object id, without the final `/`. Python raises a
/// `ValueError` for a part of another type; a [`KeyPart`] has no other kind.
fn key_part(part: &KeyPart) -> String {
    match part {
        KeyPart::Int(number) => number.to_string(),
        KeyPart::Date { year, month, day } => format!("{year:04}-{month:02}-{day:02}"),
        // `%` first, so that the `%` of an escape of `/` is not escaped again:
        KeyPart::Str(text) => text.replace('%', "%25").replace('/', "%2F"),
    }
}

/// Returns the object id of a row, e.g. `tpch/lineitem/1/3/` for the key `[KeyPart::Int(1), KeyPart::Int(3)]` of
/// `lineitem`, for the namespace `namespace`, the name of the table `table` and the parts of the primary key `key`, at
/// least one (Python: a tuple); the id ends with `/`.
///
/// Within one table whose keys have a fixed number of parts, no row id is the prefix of another one: `…/1/` is no
/// prefix of `…/12/`.
///
/// # Errors
///
/// Returns [`StoreError::InvalidObjectId`] if the key is empty, or if a name is empty or holds `/` or `%`.
pub fn object_id(namespace: &str, table: &str, key: &[KeyPart]) -> Result<String, StoreError> {
    // the key is checked first, as in Python; an empty one would make the table prefix itself a row id:
    if key.is_empty() {
        return Err(StoreError::InvalidObjectId(format!(
            "a key is a non-empty slice, not {key:?}"
        )));
    }

    // the table prefix, then every key part followed by `/`:
    let mut written: String = table_prefix(namespace, table)?;
    for part in key {
        written.push_str(&key_part(part));
        written.push('/');
    }
    Ok(written)
}

/// Undoes the escaping of `key_part` in one pass (Python: `_unescape`) and returns the key part `part` as it was
/// before it was written. Python replaces the matches of a regular expression; Rust looks for each `%` and looks the
/// escape that starts there up in `ESCAPES`.
///
/// # Errors
///
/// Returns [`StoreError::InvalidObjectId`] for a `%` that starts no escape.
fn unescape(part: &str) -> Result<String, StoreError> {
    let mut unescaped: String = String::with_capacity(part.len());
    let mut rest: &str = part;
    while let Some(position) = rest.find('%') {
        // copy the text before the `%`, then find the escape that starts at it:
        unescaped.push_str(&rest[..position]);
        let escape: &str = &rest[position..];
        let Some((written, character)) = ESCAPES
            .iter()
            .find(|(written, _)| escape.starts_with(*written))
        else {
            return Err(StoreError::InvalidObjectId(format!(
                "{part:?} holds a % that starts no escape"
            )));
        };

        // write its character and go on after it:
        unescaped.push(*character);
        rest = &escape[written.len()..];
    }

    // the text after the last escape:
    unescaped.push_str(rest);
    Ok(unescaped)
}

/// Splits the object id `object_id_` into namespace, table and key parts, see [`object_id`].
///
/// The key parts come back as text: the id does not tell whether `1` was the integer 1 or the text "1".
///
/// # Errors
///
/// Returns [`StoreError::InvalidObjectId`] if the id is not written as [`object_id`] writes it: it does not end with
/// `/`, has no namespace, table and key, has a bad namespace or table name, or holds a `%` that starts no escape.
pub fn split_object_id(object_id_: &str) -> Result<(String, String, Vec<String>), StoreError> {
    // the id ends with `/`; without it, the id splits into namespace, table and at least one key part:
    let Some(without_final_slash) = object_id_.strip_suffix('/') else {
        return Err(StoreError::InvalidObjectId(format!(
            "object id {object_id_:?} does not end with '/'"
        )));
    };
    let parts: Vec<&str> = without_final_slash.split('/').collect();
    if parts.len() < 3 {
        return Err(StoreError::InvalidObjectId(format!(
            "object id {object_id_:?} has no namespace, table and key"
        )));
    }

    // the names are checked as table_prefix checks them, and the key parts unescaped:
    let (namespace, table): (&str, &str) = (parts[0], parts[1]);
    check_name("namespace", namespace)?;
    check_name("table", table)?;
    let key: Vec<String> = parts[2..]
        .iter()
        .map(|part| unescape(part))
        .collect::<Result<Vec<String>, StoreError>>()?;
    Ok((namespace.to_string(), table.to_string(), key))
}
