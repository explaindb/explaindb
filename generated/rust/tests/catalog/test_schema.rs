// Code generated from system/tests/catalog/test_schema.py. DO NOT EDIT.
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

//! Tests for the columns of a table and the form of names (Python: `system/tests/catalog/test_schema.py`; only the
//! tests of `check_name` and `Column` are ported).

use explaindb::catalog::schema::{Column, check_name};
use explaindb::catalog::types::INT;

/// Lowercase letters, digits after the first character and underscores are accepted.
#[test]
fn test_accepts_well_formed_names() {
    for name in ["a", "_", "l_orderkey", "_tmp", "t1", "catalog"] {
        assert_eq!(check_name("column", name), Ok(()), "{name:?}");
    }
}

/// Uppercase, a leading digit, a hyphen, a space, non-ASCII, a newline and the empty name are refused.
#[test]
fn test_refuses_malformed_names() {
    for name in ["Name", "1st", "l-orderkey", "a b", "größe", "id\n", ""] {
        let error = check_name("column", name).unwrap_err();
        assert!(
            error.message.contains("does not match"),
            "{name:?}: {error}"
        );
    }

    // the message names the kind and quotes the name as Python's repr does:
    assert_eq!(
        check_name("table", "id\n").unwrap_err().message,
        "table name 'id\\n' does not match [a-z_][a-z0-9_]*"
    );
}

/// A malformed name is refused.
#[test]
fn test_refuses_malformed_name() {
    assert!(Column::new("L_ORDERKEY", INT).is_err());

    // a well-formed name gives the column with its name and type:
    let column: Column = Column::new("l_orderkey", INT).unwrap();
    assert_eq!((column.name(), column.column_type()), ("l_orderkey", INT));
}
