// Code generated from system/catalog/schema.py. DO NOT EDIT.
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

//! The columns of a table and the form of the names of namespaces, tables and columns (Python:
//! `system/catalog/schema.py`; only `Column`, `check_name` and `CATALOG_NAMESPACE` are ported, as the row file needs
//! them).

use crate::catalog::types::{ColumnType, RecordError};
use crate::json::python_repr;

/// The namespace that holds the catalog itself; no table of a user lives in it.
pub const CATALOG_NAMESPACE: &str = "catalog";

/// Refuses a name of a namespace, table or column that does not match `[a-z_][a-z0-9_]*`; `kind` says what the name
/// names, for the message.
///
/// The crate has no regular expressions, so the characters are checked one by one: the first is a lowercase ASCII
/// letter or `_`, every other one also an ASCII digit.
///
/// # Errors
///
/// If the name does not match, with Python's message, e.g. `column name 'Name' does not match [a-z_][a-z0-9_]*`.
/// Python also refuses a name that is no `str`, which a `&str` rules out.
pub fn check_name(kind: &str, name: &str) -> Result<(), RecordError> {
    let mut characters = name.chars();
    let first_matches: bool = characters
        .next()
        .is_some_and(|first| first.is_ascii_lowercase() || first == '_');
    let rest_matches: bool = characters.all(|character| {
        character.is_ascii_lowercase() || character.is_ascii_digit() || character == '_'
    });
    if first_matches && rest_matches {
        return Ok(());
    }
    Err(RecordError {
        message: format!(
            "{kind} name {} does not match [a-z_][a-z0-9_]*",
            python_repr(name)
        ),
    })
}

/// A column of a table: its name and its type.
///
/// The fields are private: [`Column::new`] checks the name, so every column has a well-formed one.
#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub struct Column {
    /// The name of the column, e.g. `l_orderkey`.
    name: String,
    /// The type of the column (Python: the field `type`, a keyword in Rust).
    column_type: ColumnType,
}

impl Column {
    /// Returns the column `name` of the type `column_type` (Python: the constructor with `__post_init__`).
    ///
    /// # Errors
    ///
    /// If the name does not match `[a-z_][a-z0-9_]*`, see [`check_name`]. Python also refuses a type that is no
    /// `ColumnType`, which the parameter's type rules out.
    pub fn new(name: &str, column_type: ColumnType) -> Result<Column, RecordError> {
        check_name("column", name)?;
        Ok(Column {
            name: name.to_string(),
            column_type,
        })
    }

    /// Returns the name of the column.
    pub fn name(&self) -> &str {
        &self.name
    }

    /// Returns the type of the column.
    pub fn column_type(&self) -> ColumnType {
        self.column_type
    }
}
