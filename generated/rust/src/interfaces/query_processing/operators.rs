// Code generated from system/interfaces/query_processing/operators.py. DO NOT EDIT.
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

//! Abstract interface for query-processing operators (Python: `system/interfaces/query_processing/operators.py`).

use std::rc::Weak;

use crate::query_processing::arithmetic::QueryError;
use crate::query_processing::expressions::Tuple;

/// Abstract operator interface to construct QEPs, in the push-based iterator model.
///
/// Every operator is shared as an `Rc<dyn Operator>`: its parent owns it, and it reaches its parent through a weak
/// reference set by [`Operator::set_parent`], so that the tree has no cycle of owners (Python: the attributes
/// `parent` and `children`). The methods take `&self`, as a child calls its parent while the parent runs one of its
/// own methods; the state an operator changes in a run, e.g. a hash table, lies in a `Cell` or `RefCell`.
///
/// An error that DuckDB reports for a query, e.g. a DECIMAL of more than 38 digits, is a [`QueryError`] that
/// `interpret_open` and `interpret_next` pass up to the root; a programming error, e.g. a missing column, panics.
/// Python's `compile`, `indent_emit_` and the code generation behind them are not ported.
pub trait Operator {
    /// Sets the parent operator that this operator pushes its output tuples to.
    fn set_parent(&self, parent: Weak<dyn Operator>);

    /// Interpreter: `open()` method in push-based iterator model, i.e., initializes the operator; a source pushes its
    /// tuples to the parent.
    ///
    /// # Errors
    ///
    /// A [`QueryError`] of an operator of the QEP rooted at `self`, see [`Operator::interpret_next`].
    ///
    /// # Panics
    ///
    /// If an operator pushes a tuple without a parent, i.e. is the root of the QEP although it is no sink (Python:
    /// `AssertionError`), and where [`Operator::interpret_next`] panics.
    fn interpret_open(&self) -> Result<(), QueryError>;

    /// Interpreter: `next()` method in push-based iterator model, i.e., processes the pushed tuple `tup` and
    /// optionally pushes the next tuple to the parent operator.
    ///
    /// # Errors
    ///
    /// A [`QueryError`] of an expression the operator evaluates, or of an operator above it.
    ///
    /// # Panics
    ///
    /// If the operator reads a column the tuple does not have (Python: `KeyError`), if an expression panics, if it
    /// pushes without a parent, and for a source operator, which has no child that could call it (Python:
    /// `AssertionError`).
    fn interpret_next(&self, tup: &Tuple) -> Result<(), QueryError>;

    /// Interpreter: `close()` method in push-based iterator model, i.e., closes the operator. This may be used to free
    /// resources like temporary files.
    fn interpret_close(&self);

    /// Writes the QEP rooted at `self` into `out`, one line per operator, indented by `indent` spaces; a child is
    /// indented two spaces more than its parent. The text that [`Operator::dump`] prints.
    fn write_dump(&self, indent: usize, out: &mut String);

    /// Prints the QEP rooted at `self`, indented by `indent` spaces, see [`Operator::write_dump`].
    fn dump(&self, indent: usize) {
        let mut out: String = String::new();
        self.write_dump(indent, &mut out);
        print!("{out}");
    }
}

/// Creates an indentation of `n` spaces (Python: `Operator.indent_`).
pub fn indent_(n: usize) -> String {
    " ".repeat(n)
}
