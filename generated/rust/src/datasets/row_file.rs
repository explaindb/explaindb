// Code generated from system/datasets/row_file.py. DO NOT EDIT.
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

//! The reader of the row file: the rows of tables as text, typed by a header per table, which Python writes for
//! Rust to load (Python: `system/datasets/row_file.py`; its writer `write_rows` and `load_rows` are not ported).
//!
//! The file holds one table after the other and ends with an end line, so that more text, e.g. query requests, may
//! follow on the same stream:
//!
//! ```text
//! {"format":"explaindb-rows","version":1,"namespace":"shop","table":"nation","rows":2,"columns":[...]}
//! shop/nation/1/<TAB>1<TAB>SPAIN
//! shop/nation/2/<TAB>2<TAB>PORTUGAL
//! {"format":"explaindb-rows-end"}
//! ```
//!
//! The header of a table is one line of JSON with the name and the type of every column (types as in their catalog
//! record, see [`ColumnType::to_record`]). Then come exactly `rows` lines, one per row, in the order in which a table
//! scan of Python pushes them: the object id of the row, then one field per column, separated by tabs. A field is
//! written by the type of its column: an INT in decimal, a DECIMAL with the digits after the point it has (at most
//! the scale of its column) and without exponent, a DATE as `YYYY-MM-DD`, a VARCHAR, and the object id, with `\`,
//! tab, newline and carriage return escaped as `\\`, `\t`, `\n` and `\r`; `\N` is NULL. Lines end with `\n` only.

use std::collections::HashSet;
use std::fmt;
use std::io::BufRead;

use indexmap::IndexMap;

use crate::catalog::schema::{CATALOG_NAMESPACE, Column, check_name};
use crate::catalog::types::{ColumnType, RecordError, TypeKind};
use crate::json::{Json, JsonError, dump_json, parse_json, python_repr};
use crate::query_processing::predicates::{Date, Decimal, MAX_DECIMAL_SCALE, Scalar};
use crate::stores::keys::split_object_id;

/// The name of the format, the value of `"format"` in the header of a table.
pub const FORMAT: &str = "explaindb-rows";

/// The value of `"format"` in the line that ends the rows.
pub const END_FORMAT: &str = "explaindb-rows-end";

/// The version of the format this module reads.
pub const VERSION: i128 = 1;

/// The field of NULL.
pub const NULL_FIELD: &str = "\\N";

/// The rows of one table, as the row file holds them.
#[derive(Clone, Debug, PartialEq)]
pub struct RowTable {
    /// The namespace of the table, e.g. `tpch`.
    pub namespace: String,
    /// The name of the table, e.g. `orders`.
    pub table: String,
    /// The columns of the table, in order.
    pub columns: Vec<Column>,
    /// The rows, each its object id and a map from column name to value, in the order of the file.
    pub rows: Vec<(String, IndexMap<String, Scalar>)>,
}

/// A text that is no row file the reader accepts (Python: `ValueError`), with Python's message.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct RowFileError {
    /// What is wrong, e.g. `row 1 of test.items: '01' is no INT`.
    pub message: String,
}

impl RowFileError {
    /// Creates an error with the message `message`.
    fn new(message: impl fmt::Display) -> RowFileError {
        RowFileError {
            message: message.to_string(),
        }
    }
}

impl fmt::Display for RowFileError {
    /// The message.
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}", self.message)
    }
}

impl std::error::Error for RowFileError {}

impl From<RecordError> for RowFileError {
    /// The error of a name or a column type of a header, with its message.
    fn from(error: RecordError) -> RowFileError {
        RowFileError::new(error.message)
    }
}

impl From<JsonError> for RowFileError {
    /// The error of a header that is no JSON, with its message.
    fn from(error: JsonError) -> RowFileError {
        RowFileError::new(error.message)
    }
}

/// A row of the file: its object id and its values by column name.
type ObjectRow = (String, IndexMap<String, Scalar>);

/// The header of a table: its namespace, its name, its columns and the number of its rows (Python: the tuple that
/// `_header` returns).
struct Header {
    /// The namespace of the table.
    namespace: String,
    /// The name of the table.
    table: String,
    /// The columns of the table, in order.
    columns: Vec<Column>,
    /// The number of rows that follow the header.
    count: i128,
}

/// Reads the tables of a row file written by Python's `write_rows`, one after the other, up to its end line.
///
/// The stream is read line by line and stays after the end line, so the text that follows can be read from it. A
/// line must end with `\n`; nothing is trimmed, so a VARCHAR keeps its trailing blanks. Python yields the tables one
/// by one; Rust returns them all at once, or the first error.
///
/// # Errors
///
/// For a header or an end line that is not the text `write_rows` writes (also an unknown key, another version, a
/// name that is no catalog name, the namespace `catalog`, a column twice, an unknown type), a table twice, fewer or
/// more rows than the header announces, a row with another number of fields, an object id that is not of the form
/// `<namespace>/<table>/<key>/` of the table or occurs twice (the header names no primary key, so the key is not
/// compared with the row), a field that is not in the form of its column's type (numbers without leading zeros) or
/// does not fit it (also a DECIMAL with more digits after the point than its scale, or a negative zero), a `\r`
/// outside an escape, an unknown escape, and a file without its end line. Also for a line that is no UTF-8 and for a
/// stream that cannot be read, with messages of their own (Python: the stream decodes the text and raises the
/// errors of the stream).
pub fn read_rows<R: BufRead>(stream: &mut R) -> Result<Vec<RowTable>, RowFileError> {
    let mut tables: Vec<RowTable> = Vec::new();
    let mut seen: HashSet<(String, String)> = HashSet::new();
    loop {
        let line: String = read_line(stream, "the row file ends without its end line")?;
        // the table read last, whose rows end before the next header:
        if let Some(previous) = tables.last()
            && !line.starts_with('{')
        {
            // a row where a header or the end line belongs:
            return Err(RowFileError::new(format_args!(
                "{}.{} has more rows than its header announces",
                previous.namespace, previous.table
            )));
        }
        let Some(header) = read_header(&line)? else {
            return Ok(tables);
        };
        if !seen.insert((header.namespace.clone(), header.table.clone())) {
            return Err(RowFileError::new(format_args!(
                "the table {}.{} occurs twice",
                header.namespace, header.table
            )));
        }
        let rows: Vec<ObjectRow> = table_rows(stream, &header)?;
        tables.push(RowTable {
            namespace: header.namespace,
            table: header.table,
            columns: header.columns,
            rows,
        });
    }
}

/// Reads one line without its final newline (Python: `_line`); `missing` is the message if the stream has no
/// further line.
///
/// # Errors
///
/// If the stream ends, the line does not end with `\n`, or it holds a `\r`; also if the line is no UTF-8 or the
/// stream cannot be read.
fn read_line<R: BufRead>(stream: &mut R, missing: &str) -> Result<String, RowFileError> {
    let mut bytes: Vec<u8> = Vec::new();
    stream
        .read_until(b'\n', &mut bytes)
        .map_err(|error| RowFileError::new(format_args!("the row file cannot be read: {error}")))?;
    if bytes.is_empty() {
        return Err(RowFileError::new(missing));
    }
    let mut line: String = String::from_utf8(bytes)
        .map_err(|_| RowFileError::new("a line of the row file is no UTF-8"))?;
    if line.pop() != Some('\n') {
        return Err(RowFileError::new(
            "the last line of the row file does not end with a newline",
        ));
    }
    if line.contains('\r') {
        return Err(RowFileError::new(
            "a line of the row file holds a carriage return",
        ));
    }
    Ok(line)
}

/// Reads the header of a table, or the end line (Python: `_header`): the header, or `None` for the end line.
///
/// # Errors
///
/// For any other line, also one whose text is not exactly the text `write_rows` writes.
fn read_header(line: &str) -> Result<Option<Header>, RowFileError> {
    let document: Json = parse_json(line)?;
    let Json::Object(fields) = &document else {
        return Err(RowFileError::new(format_args!(
            "a header of the row file is an object, not {}",
            python_repr(line)
        )));
    };
    if fields.len() == 1 && fields.get("format") == Some(&Json::Str(END_FORMAT.to_string())) {
        if dump_json(&document)? != line {
            return Err(RowFileError::new(format_args!(
                "the end line of the row file is not written as {}",
                python_repr(line)
            )));
        }
        return Ok(None);
    }
    if fields.get("format") != Some(&Json::Str(FORMAT.to_string())) {
        return Err(RowFileError::new(format_args!(
            "a header of the row file has the format {}",
            python_repr(FORMAT)
        )));
    }
    // a truth value is no integer, as in Python's check of the exact type:
    match fields.get("version") {
        Some(Json::Int(VERSION)) => {}
        version => {
            return Err(RowFileError::new(format_args!(
                "unsupported row file version {}",
                version.map_or("None".to_string(), Json::python_repr)
            )));
        }
    }
    check_keys(fields)?;
    let namespace: &str = checked_name("namespace", &fields["namespace"])?;
    let table: &str = checked_name("table", &fields["table"])?;
    if namespace == CATALOG_NAMESPACE {
        return Err(RowFileError::new(format_args!(
            "the namespace {CATALOG_NAMESPACE} holds the catalog, not rows"
        )));
    }
    let count: i128 = match &fields["rows"] {
        Json::Int(count) if *count >= 0 => *count,
        other => {
            return Err(RowFileError::new(format_args!(
                "the number of rows of {namespace}.{table} is {}",
                other.python_repr()
            )));
        }
    };
    let columns: Vec<Column> = read_columns(&fields["columns"], &format!("{namespace}.{table}"))?;

    // the text must be the one write_rows writes, in its key order, without blanks or escapes the writer avoids:
    let column_records: Vec<Json> = columns
        .iter()
        .map(|column| {
            let mut record: IndexMap<String, Json> = IndexMap::new();
            record.insert("name".to_string(), Json::Str(column.name().to_string()));
            record.insert("type".to_string(), column.column_type().to_record());
            Json::Object(record)
        })
        .collect();
    let mut written: IndexMap<String, Json> = IndexMap::new();
    written.insert("format".to_string(), Json::Str(FORMAT.to_string()));
    written.insert("version".to_string(), Json::Int(VERSION));
    written.insert("namespace".to_string(), Json::Str(namespace.to_string()));
    written.insert("table".to_string(), Json::Str(table.to_string()));
    written.insert("rows".to_string(), Json::Int(count));
    written.insert("columns".to_string(), Json::Array(column_records));
    if dump_json(&Json::Object(written))? != line {
        return Err(RowFileError::new(format_args!(
            "the header of {namespace}.{table} is not written as write_rows writes it"
        )));
    }
    Ok(Some(Header {
        namespace: namespace.to_string(),
        table: table.to_string(),
        columns,
        count,
    }))
}

/// Checks that a header has exactly the keys that `write_rows` writes (Python: the check of `set(document)` in
/// `_header`).
///
/// # Errors
///
/// If the keys differ, naming both as sorted lists, as Python writes them.
fn check_keys(fields: &IndexMap<String, Json>) -> Result<(), RowFileError> {
    let mut expected: Vec<&str> =
        vec!["format", "version", "namespace", "table", "rows", "columns"];
    expected.sort_unstable();
    let mut actual: Vec<&str> = fields.keys().map(String::as_str).collect();
    actual.sort_unstable();
    if expected == actual {
        return Ok(());
    }
    // the keys as Python writes a sorted list of str:
    let list = |names: &[&str]| -> String {
        let quoted: Vec<String> = names.iter().map(|name| python_repr(name)).collect();
        format!("[{}]", quoted.join(", "))
    };
    Err(RowFileError::new(format_args!(
        "a header of the row file has the keys {}, not {}",
        list(&expected),
        list(&actual)
    )))
}

/// Checks a name of a header with [`check_name`]; `kind` says what it names. Returns the name.
///
/// # Errors
///
/// If the name is no string or does not match `[a-z_][a-z0-9_]*`, with the message of Python's `check_name`.
fn checked_name<'a>(kind: &str, name: &'a Json) -> Result<&'a str, RowFileError> {
    match name {
        Json::Str(text) => {
            check_name(kind, text)?;
            Ok(text)
        }
        other => Err(RowFileError::new(format_args!(
            "{kind} name {} does not match [a-z_][a-z0-9_]*",
            other.python_repr()
        ))),
    }
}

/// Reads the columns of a header (Python: `_columns`): `data` is the JSON, a non-empty list of
/// `{"name": ..., "type": ...}`, and `table` names the table for the message.
///
/// # Errors
///
/// For other JSON, a name that is no catalog name, an unknown type, or a name twice.
fn read_columns(data: &Json, table: &str) -> Result<Vec<Column>, RowFileError> {
    let entries: &Vec<Json> = match data {
        Json::Array(entries) if !entries.is_empty() => entries,
        _ => {
            return Err(RowFileError::new(format_args!(
                "the columns of {table} are a non-empty list"
            )));
        }
    };
    let mut columns: Vec<Column> = Vec::new();
    for (index, entry) in entries.iter().enumerate() {
        let fields: &IndexMap<String, Json> = match entry {
            Json::Object(fields)
                if fields.len() == 2
                    && fields.contains_key("name")
                    && fields.contains_key("type") =>
            {
                fields
            }
            _ => {
                return Err(RowFileError::new(format_args!(
                    "column {index} of {table} is an object with a name and a type"
                )));
            }
        };
        let name: &str = checked_name("column", &fields["name"])?;
        // the type as type_from_json of the plan JSON reads it, its path in front of the message:
        let column_type: ColumnType =
            ColumnType::from_record(&fields["type"]).map_err(|error| {
                RowFileError::new(format_args!("{table}.columns[{index}].type: {error}"))
            })?;
        columns.push(Column::new(name, column_type)?);
    }
    let names: HashSet<&str> = columns.iter().map(Column::name).collect();
    if names.len() != columns.len() {
        return Err(RowFileError::new(format_args!(
            "a column of {table} occurs twice"
        )));
    }
    Ok(columns)
}

/// Reads the rows of the table of a header from the stream after the header (Python: `_table_rows`): each row its
/// object id and its values by column name.
///
/// # Errors
///
/// As [`read_rows`].
fn table_rows<R: BufRead>(stream: &mut R, header: &Header) -> Result<Vec<ObjectRow>, RowFileError> {
    let (namespace, table): (&str, &str) = (&header.namespace, &header.table);
    let prefix: String = format!("{namespace}/{table}/");
    let mut rows: Vec<ObjectRow> = Vec::new();
    let mut ids: HashSet<String> = HashSet::new();
    let fewer: String = format!("{namespace}.{table} has fewer rows than its header announces");
    for number in 1..=header.count {
        let line: String = read_line(stream, &fewer)?;
        let fields: Vec<&str> = line.split('\t').collect();
        let where_: String = format!("row {number} of {namespace}.{table}");
        if fields.len() != header.columns.len() + 1 {
            return Err(RowFileError::new(format_args!(
                "{where_} has {} fields, not {}",
                fields.len(),
                header.columns.len() + 1
            )));
        }

        // the object id: of the table, written as object_id writes it, and not of an earlier row:
        let object_id: String = unescaped(fields[0], &where_)?;
        if !object_id.starts_with(&prefix) {
            return Err(RowFileError::new(format_args!(
                "{where_} has the object id {}, not one of {prefix}",
                python_repr(&object_id)
            )));
        }
        split_object_id(&object_id).map_err(RowFileError::new)?;
        if !ids.insert(object_id.clone()) {
            return Err(RowFileError::new(format_args!(
                "{where_} has the object id {} of an earlier row",
                python_repr(&object_id)
            )));
        }

        // the values, by column name:
        let mut row: IndexMap<String, Scalar> = IndexMap::new();
        for (field, column) in fields[1..].iter().zip(&header.columns) {
            row.insert(column.name().to_string(), value(field, column, &where_)?);
        }
        rows.push((object_id, row));
    }
    Ok(rows)
}

/// Reads the field of a value in its column (Python: `_value`); `where_` names the row for the message (Python:
/// `where`, a keyword in Rust).
///
/// The crate has no regular expressions, so the forms of INT, DECIMAL and DATE are checked by [`is_int_field`],
/// [`is_decimal_field`] and [`is_date_field`].
///
/// # Errors
///
/// If the field is not in the form of the column's type or the value does not fit it. A DECIMAL value with more than
/// 38 digits after the point or whose digits do not fit an `i128` (beyond 38 digits) does not fit, as the Rust
/// [`Decimal`] cannot hold it; Python reads it for a column of a larger precision.
fn value(field: &str, column: &Column, where_: &str) -> Result<Scalar, RowFileError> {
    if field == NULL_FIELD {
        return Ok(Scalar::None);
    }
    let column_type: ColumnType = column.column_type();
    let value: Option<Scalar> = match column_type.kind() {
        TypeKind::Int => {
            if !is_int_field(field) {
                return Err(RowFileError::new(format_args!(
                    "{where_}: {} is no INT",
                    python_repr(field)
                )));
            }
            // at most 20 characters hold every INT, and fit an i128:
            if field.len() <= 20 {
                field.parse::<i128>().ok().map(Scalar::Int)
            } else {
                None
            }
        }
        TypeKind::Decimal => {
            if !is_decimal_field(field) {
                return Err(RowFileError::new(format_args!(
                    "{where_}: {} is no DECIMAL",
                    python_repr(field)
                )));
            }
            // a sign, the digits of the precision, a point and a 0 before it hold every value of the column:
            let precision: usize = column_type.precision().unwrap_or(0) as usize;
            let value: Option<Decimal> = if field.len() <= precision.saturating_add(3) {
                decimal_of(field)
            } else {
                None
            };
            if value.is_some_and(|number| number.coefficient() == 0) && field.starts_with('-') {
                return Err(RowFileError::new(format_args!(
                    "{where_}: {} is a negative zero",
                    python_repr(field)
                )));
            }
            value.map(Scalar::Decimal)
        }
        TypeKind::Date => Some(Scalar::Date(date(field, where_)?)),
        TypeKind::Varchar => Some(Scalar::Str(unescaped(field, where_)?)),
    };
    match value {
        Some(value) if column_type.accepts(&value) => Ok(value),
        _ => Err(RowFileError::new(format_args!(
            "{where_}: {} does not fit the column {} {column_type}",
            python_repr(field),
            column.name()
        ))),
    }
}

/// Returns whether a field has the form of an INT, `0|-?[1-9][0-9]*` (Python: `_INT_FIELD`).
fn is_int_field(field: &str) -> bool {
    let digits: &str = field.strip_prefix('-').unwrap_or(field);
    field == "0" || (digits.starts_with(|c: char| ('1'..='9').contains(&c)) && is_digits(digits))
}

/// Returns whether a field has the form of a DECIMAL, `-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?` (Python: `_DECIMAL_FIELD`).
fn is_decimal_field(field: &str) -> bool {
    let digits: &str = field.strip_prefix('-').unwrap_or(field);
    let (whole, fraction): (&str, Option<&str>) = match digits.split_once('.') {
        Some((whole, fraction)) => (whole, Some(fraction)),
        None => (digits, None),
    };
    let whole_matches: bool =
        whole == "0" || (whole.starts_with(|c: char| ('1'..='9').contains(&c)) && is_digits(whole));
    whole_matches && fraction.is_none_or(|fraction| !fraction.is_empty() && is_digits(fraction))
}

/// Returns whether a field has the form of a DATE, `[0-9]{4}-[0-9]{2}-[0-9]{2}` (Python: `_DATE_FIELD`).
fn is_date_field(field: &str) -> bool {
    let bytes: &[u8] = field.as_bytes();
    bytes.len() == 10
        && bytes.iter().enumerate().all(|(index, byte)| match index {
            4 | 7 => *byte == b'-',
            _ => byte.is_ascii_digit(),
        })
}

/// Returns whether a text consists of ASCII digits only.
fn is_digits(text: &str) -> bool {
    text.bytes().all(|byte| byte.is_ascii_digit())
}

/// The decimal of a field in the form of a DECIMAL (Python: `Decimal(field)`), or `None` if the Rust [`Decimal`]
/// cannot hold it: more than 38 digits after the point, or digits that do not fit an `i128`.
fn decimal_of(field: &str) -> Option<Decimal> {
    let (whole, fraction): (&str, &str) = field.split_once('.').unwrap_or((field, ""));
    let scale: u32 = u32::try_from(fraction.len())
        .ok()
        .filter(|scale| *scale <= MAX_DECIMAL_SCALE)?;
    // the sign stays in front of the whole part, so the coefficient keeps it:
    let coefficient: i128 = format!("{whole}{fraction}").parse().ok()?;
    Some(Decimal::new(coefficient, scale))
}

/// Reads the field of a DATE (Python: `_date`); `where_` names the row for the message.
///
/// # Errors
///
/// If it is not `YYYY-MM-DD` of the calendar.
fn date(field: &str, where_: &str) -> Result<Date, RowFileError> {
    if !is_date_field(field) {
        return Err(RowFileError::new(format_args!(
            "{where_}: {} is no DATE",
            python_repr(field)
        )));
    }
    // the form has only ASCII digits around the two hyphens, so the numbers parse:
    let year: i32 = field[0..4].parse().unwrap_or(0);
    let month: u32 = field[5..7].parse().unwrap_or(0);
    let day: u32 = field[8..10].parse().unwrap_or(0);
    Date::new(year, month, day).ok_or_else(|| {
        RowFileError::new(format_args!(
            "{where_}: {} is no date of the calendar",
            python_repr(field)
        ))
    })
}

/// Undoes the escapes of a VARCHAR field or an object id (Python: `_unescaped`); `where_` names the row for the
/// message.
///
/// # Errors
///
/// For a backslash that starts no escape of the format.
fn unescaped(field: &str, where_: &str) -> Result<String, RowFileError> {
    let mut characters: String = String::new();
    let mut escaped: bool = false;
    for character in field.chars() {
        if escaped {
            characters.push(match character {
                '\\' => '\\',
                't' => '\t',
                'n' => '\n',
                'r' => '\r',
                _ => {
                    return Err(RowFileError::new(format_args!(
                        "{where_}: unknown escape \\{character} in {}",
                        python_repr(field)
                    )));
                }
            });
            escaped = false;
        } else if character == '\\' {
            escaped = true;
        } else {
            characters.push(character);
        }
    }
    if escaped {
        return Err(RowFileError::new(format_args!(
            "{where_}: {} ends with a backslash",
            python_repr(field)
        )));
    }
    Ok(characters)
}
