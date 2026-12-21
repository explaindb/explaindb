// Code generated from system/query_processing/plan_json.py. DO NOT EDIT.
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

//! Plans as JSON: the reader of the versioned encoding of plans, values, types and expressions that Python writes,
//! which checks every part, and the runner of a query document (Python: `system/query_processing/plan_json.py`).
//!
//! A plan of the push-based operators is written as a tree of JSON objects, one per operator and one per expression,
//! each tagged `"op"` with the name of its Python class, e.g.
//! `{"op": "Filter", "child": {...}, "predicate": {"op": "Gt", "left": ..., "right": ...}}`. A value is a tagged
//! object, e.g. `{"decimal": "1.50"}`, so that `1`, `1.0` and `Decimal("1")` stay apart and `1.50` keeps its scale. A
//! **query document** holds the plan of a query, the plans of its scalar subqueries and the positions of its outputs
//! in the collected rows:
//!
//! ```text
//! {"format": "explaindb-plan", "version": 1,
//!  "query": {"subqueries": [<query>, ...], "plan": <Collect>, "outputs": [0, 2, 2]}}
//! ```
//!
//! The outer plan refers to subquery `n` by `{"op": "ScalarSubquery", "number": n}`; [`run_query_json`] runs the
//! subqueries first and puts their values into the plan as constants while it builds the plan, as Python's
//! `with_subquery_values` does for a query graph.
//!
//! The reader refuses everything the writer does not write: an unknown tag or key, a missing key, a value of another
//! type (`true` is no int), a number in the wrong form, nesting deeper than [`MAX_DEPTH`], and every plan that the
//! constructors of the operators and expressions refuse. Each error is a [`PlanError`] whose message names the path to
//! the wrong part, e.g. `query.plan.child.child.predicate.left`. The constructors of the operators and expressions
//! panic where Python's raise, so the reader checks what they check before it calls them (Python: `_built` turns
//! their error into a `ValueError`).
//!
//! Python produces the plans and Rust only reads them: the writers `expression_to_json`, `plan_to_json` and
//! `query_body` are not ported. [`value_to_json`] is, as Rust writes the rows of a query back to Python.

use std::cell::RefCell;
use std::collections::HashSet;
use std::fmt;
use std::rc::Rc;

use indexmap::IndexMap;

use crate::catalog::schema::{CATALOG_NAMESPACE, check_name};
use crate::catalog::types::ColumnType;
use crate::interfaces::query_processing::operators::Operator;
use crate::interfaces::query_processing::readable_store::ReadableStore;
use crate::json::{Json, python_repr};
use crate::query_processing::arithmetic::{DECIMAL_DIGITS, QueryError};
use crate::query_processing::expressions::{
    AggregateCall, AggregateFunction, Expression, Predicate, Value, aggregates_in,
};
use crate::query_processing::operators::{
    Aggregate, AntiJ, Collect, ExceptAll, Filter, FullOuterJ, GroupBy, IntersectAll, LeftOuterJ,
    Limit, Map, Project, SemiJ, Shj, Sort, SortKey, TableScan, UnionAll,
};
use crate::query_processing::predicates::{Date, Decimal, Scalar, python_float_text};
use crate::query_processing::strings::{LikePattern, check_escape};

/// The deepest nesting the reader accepts: of queries, operators and expressions in a document, as of arrays and
/// objects in JSON.
///
/// The limit secures reading: each kind of expression and operator is read by a small function of its own, so a
/// plan within the limit is read on the 2 MiB stack of a thread, also in a debug build (about 1.4 MiB at most). Running
/// a plan within the limit can still need more: the operators and expressions recurse while they evaluate, e.g. a map
/// with a CASE nested 251 times over 252 semi-joins needs about 3 MiB in a debug build. A program that runs documents
/// it does not control runs them in a thread with a larger stack.
pub use crate::json::MAX_DEPTH;

/// The name of the format, the value of `"format"` in a query document.
pub const FORMAT: &str = "explaindb-plan";

/// The version of the format this module reads.
pub const VERSION: i128 = 1;

/// Every integer field (version, number, count, outputs) lies below this bound, so it has at most 15 digits and is
/// exact in every JSON reader, also in one that reads numbers as doubles.
pub const FIELD_LIMIT: i128 = 1_000_000_000_000_000;

/// The smallest int value, that of a 128-bit integer, as DuckDB's HUGEINT and the int of the Rust port.
pub const INT_MINIMUM: i128 = i128::MIN;

/// The largest int value.
pub const INT_MAXIMUM: i128 = i128::MAX;

/// The message of a scalar subquery with more than one row, the same as that of Python's `with_subquery_values`;
/// `{number}` stands for the number of the subquery.
const MORE_THAN_ONE_ROW: &str = "More than one row returned by subquery {number}, used as an expression - scalar \
                                 subqueries can only return a single row";

/// JSON that the writers of Python's `plan_json.py` do not write, or a plan that the constructors of the operators
/// and expressions refuse (Python: `ValueError`); the message starts with the path to the wrong part, e.g.
/// `plan.child.count: an integer from 0 below 1000000000000000, not -1`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct PlanError {
    /// What is wrong, with Python's message.
    pub message: String,
}

impl PlanError {
    /// Creates an error with the message `message`.
    fn new(message: impl fmt::Display) -> PlanError {
        PlanError {
            message: message.to_string(),
        }
    }
}

impl fmt::Display for PlanError {
    /// The message.
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}", self.message)
    }
}

impl std::error::Error for PlanError {}

/// An error of [`run_query_json`] (Python: `ValueError` for both kinds): a document the reader refuses, or an error
/// that DuckDB reports for the query while it runs.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum RunError {
    /// A document the reader refuses, also a plan whose constructor refuses the value of a subquery.
    Plan(PlanError),
    /// An error of running: a scalar subquery with more than one row, or the [`QueryError`] of an operator.
    Query(QueryError),
}

impl fmt::Display for RunError {
    /// The message of the error.
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            RunError::Plan(error) => write!(f, "{error}"),
            RunError::Query(error) => write!(f, "{error}"),
        }
    }
}

impl std::error::Error for RunError {}

impl From<PlanError> for RunError {
    /// The error of the reader.
    fn from(error: PlanError) -> RunError {
        RunError::Plan(error)
    }
}

impl From<QueryError> for RunError {
    /// The error of running.
    fn from(error: QueryError) -> RunError {
        RunError::Query(error)
    }
}

// ---------------------------------------------------------------------------------------------------------- values

/// Returns the JSON of a value of a row or of a constant.
///
/// `None` (SQL's NULL) is `null`; every other value is an object with one key, its type: `{"int": "123"}`,
/// `{"decimal": "1.50"}`, `{"float": "0.1"}`, `{"str": "abc"}`, `{"date": "1994-01-01"}`. Numbers are written as
/// text, so an int beyond 2^53 and the scale of a decimal survive any JSON reader. A decimal is written without
/// exponent (`0.00000001`, not Python's `str`, `1E-8`); a float as Python's `repr` (`1e+16`, `1e-05`, `-0.0`), an
/// infinity as `inf` or `-inf`, NaN as `nan`. So Rust writes the text that Python writes for the same value.
///
/// A [`Scalar`] holds no `bool`, no int beyond 128 bits, no decimal that is not finite, has a positive exponent or a
/// negative zero, and no lone surrogate, which Python refuses or brings into DuckDB's form.
///
/// # Errors
///
/// For a decimal of more than 38 digits, which the type [`Decimal`] can hold, with the message of Python's
/// `arithmetic._normalized`.
pub fn value_to_json(value: &Scalar) -> Result<Json, QueryError> {
    let (tag, text): (&str, String) = match value {
        Scalar::None => return Ok(Json::Null),
        Scalar::Int(number) => ("int", number.to_string()),
        Scalar::Decimal(number) => {
            if number.coefficient().unsigned_abs() >= 10u128.pow(DECIMAL_DIGITS) {
                return Err(QueryError::new(format!(
                    "{number} needs more than {DECIMAL_DIGITS} digits, as DuckDB's DECIMAL"
                )));
            }
            ("decimal", decimal_text(*number))
        }
        Scalar::Float(number) => ("float", python_float_text(*number)),
        Scalar::Str(text) => ("str", text.clone()),
        Scalar::Date(date) => ("date", date.to_string()),
    };
    Ok(Json::Object(IndexMap::from([(
        tag.to_string(),
        Json::Str(text),
    )])))
}

/// Returns a decimal as Python's `format(d, "f")` writes it: all its digits, without exponent, e.g. `0.00000001`.
fn decimal_text(number: Decimal) -> String {
    let sign: &str = if number.coefficient() < 0 { "-" } else { "" };
    let digits: String = number.coefficient().unsigned_abs().to_string();
    let scale: usize = number.scale() as usize;
    if scale == 0 {
        return format!("{sign}{digits}");
    }
    // fill with zeros in front, so that at least one digit stands before the point:
    let padded: String = format!("{digits:0>width$}", width = scale + 1);
    let (whole, fraction): (&str, &str) = padded.split_at(padded.len() - scale);
    format!("{sign}{whole}.{fraction}")
}

/// Reads a value written by [`value_to_json`]; `path` is where the value is, for the message (Python's default is
/// `value`).
///
/// The text of a number must have the form the writer gives, without leading zeros, blanks or `_`: an int of 128
/// bits, `0` or `-?[1-9][0-9]*`; a decimal `-?(0|[1-9][0-9]*)(.[0-9]+)?` with at most 38 digits after the point and
/// fewer than 10^38 as its digits without the point, not a negative zero (its scale is kept: `"1.50"` has scale 2); a
/// float as Python's `repr` writes it, with a point or an exponent with a sign (`1.0`, `1e+16`, `2.5e-07`), finite,
/// or `inf`, `-inf`, `nan`; a date `YYYY-MM-DD` of the calendar.
///
/// # Errors
///
/// For JSON that [`value_to_json`] does not write.
pub fn value_from_json(data: &Json, path: &str) -> Result<Scalar, PlanError> {
    let (tag, text): (&String, &Json) = match data {
        Json::Null => return Ok(Scalar::None),
        Json::Object(pairs) if pairs.len() == 1 => pairs.first(),
        _ => None,
    }
    .ok_or_else(|| {
        PlanError::new(format_args!(
            "{path}: a value is null or an object with one key, not {}",
            data.python_repr()
        ))
    })?;
    if !["int", "decimal", "float", "str", "date"].contains(&tag.as_str()) {
        return Err(PlanError::new(format_args!(
            "{path}: unknown type of value {}",
            python_repr(tag)
        )));
    }
    let text: &str = string(text, &format!("{path}.{tag}"))?;
    match tag.as_str() {
        "str" => Ok(Scalar::Str(text.to_string())),
        "int" => int_from_text(text, path).map(Scalar::Int),
        "decimal" => decimal_from_text(text, path).map(Scalar::Decimal),
        "float" => float_from_text(text, path).map(Scalar::Float),
        _ => date_from_text(text, path).map(Scalar::Date),
    }
}

/// Returns whether a text is one or more ASCII digits (Python's regular expression `[0-9]+`).
fn is_digits(text: &str) -> bool {
    !text.is_empty() && text.bytes().all(|byte| byte.is_ascii_digit())
}

/// Returns whether a text is a whole number without leading zeros and without sign: `0|[1-9][0-9]*`.
fn is_natural(text: &str) -> bool {
    is_digits(text) && (text == "0" || !text.starts_with('0'))
}

/// Reads the text of an int value; `path` is where the value is, for the message.
///
/// # Errors
///
/// If the text is not `0` or `-?[1-9][0-9]*`, or the int does not fit 128 bits.
fn int_from_text(text: &str, path: &str) -> Result<i128, PlanError> {
    let refusal = || {
        PlanError::new(format_args!(
            "{path}: {} is no int of 128 bits",
            python_repr(text)
        ))
    };
    // the form `0|-?[1-9][0-9]*`, so neither `-0` nor `01`:
    let well_formed: bool = match text.strip_prefix('-') {
        Some(rest) => is_natural(rest) && rest != "0",
        None => is_natural(text),
    };
    // 40 characters hold every int of 128 bits, so a longer text is refused before it is converted:
    if !well_formed || text.len() > 40 {
        return Err(refusal());
    }
    text.parse::<i128>().map_err(|_| refusal())
}

/// Reads the text of a decimal value, keeping its scale; `path` is where the value is, for the message.
///
/// # Errors
///
/// If the text is not `-?(0|[1-9][0-9]*)(.[0-9]+)?`, has more than 38 digits after the point, 10^38 or more as its
/// digits without the point, or is a negative zero.
fn decimal_from_text(text: &str, path: &str) -> Result<Decimal, PlanError> {
    let negative: bool = text.starts_with('-');
    let unsigned: &str = text.strip_prefix('-').unwrap_or(text);
    let (whole, fraction): (&str, Option<&str>) = match unsigned.split_once('.') {
        Some((whole, fraction)) => (whole, Some(fraction)),
        None => (unsigned, None),
    };
    if !is_natural(whole) || fraction.is_some_and(|fraction| !is_digits(fraction)) {
        return Err(PlanError::new(format_args!(
            "{path}: {} is no DECIMAL",
            python_repr(text)
        )));
    }
    let fraction: &str = fraction.unwrap_or("");
    if fraction.len() > DECIMAL_DIGITS as usize {
        return Err(PlanError::new(format_args!(
            "{path}: {} has more than {DECIMAL_DIGITS} digits after the point",
            python_repr(text)
        )));
    }
    let all_digits: String = format!("{whole}{fraction}");
    let digits: &str = all_digits.trim_start_matches('0');
    if digits.len() > DECIMAL_DIGITS as usize {
        return Err(PlanError::new(format_args!(
            "{path}: {} has more than {DECIMAL_DIGITS} digits",
            python_repr(text)
        )));
    }
    if negative && digits.is_empty() {
        return Err(PlanError::new(format_args!(
            "{path}: {} is a negative zero",
            python_repr(text)
        )));
    }
    // at most 38 digits fit 128 bits:
    let magnitude: i128 = if digits.is_empty() {
        0
    } else {
        digits
            .parse::<i128>()
            .expect("at most 38 digits fit 128 bits")
    };
    let coefficient: i128 = if negative { -magnitude } else { magnitude };
    Ok(Decimal::new(coefficient, fraction.len() as u32))
}

/// Returns whether a text is a float as Python's `repr` writes it (Python's regular expression
/// `-?(?:(?:0|[1-9][0-9]*)(?:\.[0-9]+(?:e[+-][0-9]+)?|e[+-][0-9]+)|inf)|nan`).
fn is_float_text(text: &str) -> bool {
    if text == "nan" {
        return true;
    }
    let unsigned: &str = text.strip_prefix('-').unwrap_or(text);
    if unsigned == "inf" {
        return true;
    }
    // the digits before the point, a fraction or an exponent with a sign, or both:
    let (mantissa, exponent): (&str, Option<&str>) = match unsigned.split_once('e') {
        Some((mantissa, exponent)) => (mantissa, Some(exponent)),
        None => (unsigned, None),
    };
    let (whole, fraction): (&str, Option<&str>) = match mantissa.split_once('.') {
        Some((whole, fraction)) => (whole, Some(fraction)),
        None => (mantissa, None),
    };
    let signed_digits = |exponent: &str| -> bool {
        exponent
            .strip_prefix('+')
            .or_else(|| exponent.strip_prefix('-'))
            .is_some_and(is_digits)
    };
    is_natural(whole)
        && fraction.is_none_or(is_digits)
        && exponent.is_none_or(signed_digits)
        && (fraction.is_some() || exponent.is_some())
}

/// Reads the text of a float value; `path` is where the value is, for the message.
///
/// # Errors
///
/// If the text is not a float as Python's `repr` writes it, or a finite text so large that it rounds to an infinity.
fn float_from_text(text: &str, path: &str) -> Result<f64, PlanError> {
    if !is_float_text(text) {
        return Err(PlanError::new(format_args!(
            "{path}: {} is no float",
            python_repr(text)
        )));
    }
    // Rust's parse reads `inf`, `-inf` and `nan` too, and gives the nearest float, as Python's float() does:
    let number: f64 = text.parse::<f64>().expect("a checked float text parses");
    // a finite text so large that it rounds to an infinity is no text of the writer:
    if number.is_infinite() && text != "inf" && text != "-inf" {
        return Err(PlanError::new(format_args!(
            "{path}: {} is beyond the range of a float",
            python_repr(text)
        )));
    }
    Ok(number)
}

/// Reads the text of a date value; `path` is where the value is, for the message.
///
/// # Errors
///
/// If the text is not `YYYY-MM-DD`, or no date of the calendar (also the year 0).
fn date_from_text(text: &str, path: &str) -> Result<Date, PlanError> {
    let parts: Vec<&str> = text.split('-').collect();
    let well_formed: bool = parts.len() == 3
        && [4, 2, 2]
            .iter()
            .zip(&parts)
            .all(|(length, part)| part.len() == *length && is_digits(part));
    if !well_formed {
        return Err(PlanError::new(format_args!(
            "{path}: {} is no date YYYY-MM-DD",
            python_repr(text)
        )));
    }
    let number = |part: &str| -> u32 { part.parse().expect("at most four digits are a number") };
    Date::new(number(parts[0]) as i32, number(parts[1]), number(parts[2])).ok_or_else(|| {
        PlanError::new(format_args!(
            "{path}: {} is no date of the calendar",
            python_repr(text)
        ))
    })
}

/// Returns the JSON of a column type: its catalog record, e.g. `{"kind": "DECIMAL", "precision": 15, "scale": 2}`,
/// see [`ColumnType::to_record`].
pub fn type_to_json(column_type: &ColumnType) -> Json {
    column_type.to_record()
}

/// Reads a column type written by [`type_to_json`]; `path` is where the type is, for the message (Python's default
/// is `type`).
///
/// # Errors
///
/// For JSON that [`ColumnType::from_record`] refuses.
pub fn type_from_json(data: &Json, path: &str) -> Result<ColumnType, PlanError> {
    ColumnType::from_record(data).map_err(|error| PlanError::new(format_args!("{path}: {error}")))
}

// ----------------------------------------------------------------------------------------------------- expressions

/// An expression read from JSON: a value or a predicate (Python: an `Expression`, whose two kinds are two enums in
/// Rust).
#[derive(Clone, PartialEq, Eq)]
pub enum AnyExpression {
    /// A value, e.g. a column or a sum.
    Value(Value),
    /// A predicate, e.g. a comparison.
    Predicate(Predicate),
}

impl fmt::Debug for AnyExpression {
    /// The `Debug` text of the value or the predicate (Python: `__repr__`).
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            AnyExpression::Value(value) => write!(f, "{value:?}"),
            AnyExpression::Predicate(predicate) => write!(f, "{predicate:?}"),
        }
    }
}

impl fmt::Display for AnyExpression {
    /// The text of the value or the predicate in SQL (Python: `__str__`).
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            AnyExpression::Value(value) => write!(f, "{value}"),
            AnyExpression::Predicate(predicate) => write!(f, "{predicate}"),
        }
    }
}

impl From<Value> for AnyExpression {
    /// The value as an expression.
    fn from(value: Value) -> AnyExpression {
        AnyExpression::Value(value)
    }
}

impl From<Predicate> for AnyExpression {
    /// The predicate as an expression.
    fn from(predicate: Predicate) -> AnyExpression {
        AnyExpression::Predicate(predicate)
    }
}

/// What a reader allows and puts in place of a `ScalarSubquery` while it reads an expression (Python: `_Scope`).
#[derive(Clone, Copy)]
struct Scope<'a> {
    /// The number of subqueries of the query whose plan is read; 0 outside a query document.
    subqueries: usize,
    /// The values of the subqueries, or `None` while a document is only checked.
    values: Option<&'a [Scalar]>,
    /// Whether the reader is inside the argument of an aggregate call, where no subquery may stand.
    in_aggregate: bool,
}

/// The scope outside a query document: no subqueries.
const NO_SUBQUERIES: Scope<'static> = Scope {
    subqueries: 0,
    values: None,
    in_aggregate: false,
};

/// Reads an expression written by Python's `expression_to_json`, without scalar subqueries; `path` is where the
/// expression is, for the message (Python's default is `expression`).
///
/// The forms, with `E` an expression and `P` a predicate:
///
/// ```text
/// {"op": "Column", "name": "price"}
/// {"op": "QualifiedColumn", "relation": "l", "column": "l_extendedprice"}
/// {"op": "Constant", "value": {"decimal": "0.06"}}
/// {"op": "Null"}
/// {"op": "Add", "left": E, "right": E}                    also Sub, Mul, Div
/// {"op": "Neg", "operand": E}
/// {"op": "ExtractYear", "operand": E}
/// {"op": "AggregateCall", "function": "sum", "argument": E or null, "distinct": false, "column": "sum(x)"}
/// {"op": "Case", "branches": [[P, E], ...], "default": E or null}
/// {"op": "Eq", "left": E, "right": E}                     also Ne, Lt, Lte, Gt, Gte
/// {"op": "And", "parts": [P, ...]}                        also Or
/// {"op": "Not", "part": P}
/// {"op": "IsNull", "operand": E}
/// {"op": "Like", "operand": E, "pattern": "%green%"}     a constant pattern
/// {"op": "Like", "operand": E, "pattern": E}             any other pattern
/// {"op": "Like", "operand": E, "pattern": …, "escape": "!"}   with ESCAPE
/// {"op": "Upper", "operand": E}                           also Lower, CharLength
/// {"op": "Substring", "operand": E, "start": E, "length": E or null}
/// {"op": "Trim", "operand": E, "characters": E}           also LTrim, RTrim
/// {"op": "Position", "needle": E, "haystack": E}
/// {"op": "Concat", "left": E, "right": E}
/// {"op": "ScalarSubquery", "number": 1}
/// ```
///
/// The `column` of an aggregate call, the column that holds its result above the grouping, must be the text of the
/// call, as Rust's `Display` writes Python's `str`.
///
/// # Errors
///
/// For JSON that Python's `expression_to_json` does not write, an expression its constructor refuses, or a
/// `ScalarSubquery` (allowed only in a query document, see [`run_query_json`]).
pub fn expression_from_json(data: &Json, path: &str) -> Result<AnyExpression, PlanError> {
    expression(data, path, NO_SUBQUERIES, 0)
}

/// Reads an expression, see [`expression_from_json`]; `scope` holds the subqueries the expression may refer to and
/// their values, `depth` is the number of queries, operators and expressions around this one.
///
/// Each kind of expression is read by a function of its own, so that the frames on the stack stay small while the
/// reader descends [`MAX_DEPTH`] levels.
///
/// # Errors
///
/// As [`expression_from_json`]; a `ScalarSubquery` is read within the scope.
fn expression(
    data: &Json,
    path: &str,
    scope: Scope<'_>,
    depth: usize,
) -> Result<AnyExpression, PlanError> {
    let op: &str = op(data, path, depth)?;
    let node: Node<'_> = Node {
        data,
        path,
        op,
        scope,
        depth,
    };
    match op {
        "Column" | "QualifiedColumn" | "Constant" | "Null" | "ScalarSubquery" => {
            leaf(data, path, op, scope)
        }
        "Add" | "Sub" | "Mul" | "Div" | "Eq" | "Ne" | "Lt" | "Lte" | "Gt" | "Gte" => binary(node),
        "Neg" | "ExtractYear" | "IsNull" => operand(node),
        "AggregateCall" => aggregate_call(data, path, scope, depth),
        "Case" => case(data, path, scope, depth),
        "And" | "Or" => connective(node),
        "Not" => negation(node),
        "Like" => like(data, path, scope, depth),
        "Upper" | "Lower" | "CharLength" => string_function(node),
        "Trim" | "LTrim" | "RTrim" => trim(node),
        "Position" => position(node),
        "Concat" => concat(node),
        "Substring" => substring(node),
        _ => Err(PlanError::new(format_args!(
            "{path}: unknown expression {}",
            python_repr(op)
        ))),
    }
}

/// An expression to read: its JSON, its path, its tag, and the scope and depth as for [`expression`].
#[derive(Clone, Copy)]
struct Node<'a> {
    /// The JSON of the expression.
    data: &'a Json,
    /// Where the expression is, for the message.
    path: &'a str,
    /// The tag of the expression.
    op: &'a str,
    /// The subqueries the expression may refer to, and their values.
    scope: Scope<'a>,
    /// The number of queries, operators and expressions around this one.
    depth: usize,
}

impl Node<'_> {
    /// Returns the keys of the expression, which must be exactly `keys`.
    ///
    /// # Errors
    ///
    /// For other keys.
    fn fields(&self, keys: &[&str]) -> Result<&IndexMap<String, Json>, PlanError> {
        fields(self.data, self.path, keys)
    }

    /// Reads the sub-expression under the key `name`.
    ///
    /// # Errors
    ///
    /// As [`expression`].
    fn child(&self, name: &str) -> Result<AnyExpression, PlanError> {
        let Json::Object(pairs) = self.data else {
            unreachable!("the keys of the expression have been checked");
        };
        expression(
            &pairs[name],
            &format!("{}.{name}", self.path),
            self.scope,
            self.depth + 1,
        )
    }
}

/// Reads an arithmetic operation or a comparison: `Add`, `Sub`, `Mul`, `Div`, `Eq`, `Ne`, `Lt`, `Lte`, `Gt`, `Gte`.
///
/// # Errors
///
/// As [`expression`]; an operand of arithmetic that is a constant but no number.
fn binary(node: Node<'_>) -> Result<AnyExpression, PlanError> {
    node.fields(&["op", "left", "right"])?;
    let left: AnyExpression = node.child("left")?;
    let right: AnyExpression = node.child("right")?;
    built(node.path, || {
        let (left, right): (Value, Value) = (value(left)?, value(right)?);
        Ok(match node.op {
            "Add" => Value::add(number(left)?, number(right)?).into(),
            "Sub" => Value::sub(number(left)?, number(right)?).into(),
            "Mul" => Value::mul(number(left)?, number(right)?).into(),
            "Div" => Value::div(number(left)?, number(right)?).into(),
            "Eq" => Predicate::eq(left, right).into(),
            "Ne" => Predicate::ne(left, right).into(),
            "Lt" => Predicate::lt(left, right).into(),
            "Lte" => Predicate::lte(left, right).into(),
            "Gt" => Predicate::gt(left, right).into(),
            _ => Predicate::gte(left, right).into(),
        })
    })
}

/// Reads an expression of one operand: `Neg`, `ExtractYear` or `IsNull`.
///
/// # Errors
///
/// As [`expression`]; an operand of `Neg` that is a constant but no number, of `ExtractYear` one but no date.
fn operand(node: Node<'_>) -> Result<AnyExpression, PlanError> {
    node.fields(&["op", "operand"])?;
    let operand: AnyExpression = node.child("operand")?;
    built(node.path, || {
        let operand: Value = value(operand)?;
        Ok(match node.op {
            "Neg" => Value::neg(number(operand)?).into(),
            "ExtractYear" => Value::extract_year(date_operand(operand)?).into(),
            _ => Predicate::is_null(operand).into(),
        })
    })
}

/// Reads a conjunction or a disjunction: `And` or `Or`.
///
/// # Errors
///
/// As [`expression`]; a part that is no predicate.
fn connective(node: Node<'_>) -> Result<AnyExpression, PlanError> {
    let fields: &IndexMap<String, Json> = node.fields(&["op", "parts"])?;
    let parts_path: String = format!("{}.parts", node.path);
    let mut parts: Vec<AnyExpression> = Vec::new();
    for (index, part) in list(&fields["parts"], &parts_path, 1)?.iter().enumerate() {
        parts.push(expression(
            part,
            &format!("{parts_path}[{index}]"),
            node.scope,
            node.depth + 1,
        )?);
    }
    built(node.path, || {
        let parts: Vec<Predicate> = parts.into_iter().map(predicate).collect::<Result<_, _>>()?;
        Ok(if node.op == "And" {
            Predicate::and(parts).into()
        } else {
            Predicate::or(parts).into()
        })
    })
}

/// Reads a negation: `Not`.
///
/// # Errors
///
/// As [`expression`]; a part that is no predicate.
fn negation(node: Node<'_>) -> Result<AnyExpression, PlanError> {
    node.fields(&["op", "part"])?;
    let part: AnyExpression = node.child("part")?;
    built(node.path, || Ok(Predicate::negate(predicate(part)?).into()))
}

/// Reads a string function of one operand: `Upper`, `Lower` or `CharLength`.
///
/// # Errors
///
/// As [`expression`]; an operand that is a constant but no string.
fn string_function(node: Node<'_>) -> Result<AnyExpression, PlanError> {
    node.fields(&["op", "operand"])?;
    let operand: AnyExpression = node.child("operand")?;
    built(node.path, || {
        let operand: Value = value(operand)?;
        Ok(match node.op {
            "Upper" => Value::upper(argument(operand, Kind::Str, "upper")?),
            "Lower" => Value::lower(argument(operand, Kind::Str, "lower")?),
            _ => Value::char_length(argument(operand, Kind::Str, "char_length")?),
        }
        .into())
    })
}

/// Reads a trim: `Trim`, `LTrim` or `RTrim`.
///
/// # Errors
///
/// As [`expression`]; an argument that is a constant but no string.
fn trim(node: Node<'_>) -> Result<AnyExpression, PlanError> {
    node.fields(&["op", "operand", "characters"])?;
    let operand: AnyExpression = node.child("operand")?;
    let characters: AnyExpression = node.child("characters")?;
    built(node.path, || {
        let (operand, characters): (Value, Value) = (value(operand)?, value(characters)?);
        let operand: Value = argument(operand, Kind::Str, "trim")?;
        let characters: Value = argument(characters, Kind::Str, "trim")?;
        Ok(match node.op {
            "Trim" => Value::trim(operand, characters),
            "LTrim" => Value::ltrim(operand, characters),
            _ => Value::rtrim(operand, characters),
        }
        .into())
    })
}

/// Reads a `Position`.
///
/// # Errors
///
/// As [`expression`]; an argument that is a constant but no string.
fn position(node: Node<'_>) -> Result<AnyExpression, PlanError> {
    node.fields(&["op", "needle", "haystack"])?;
    let needle: AnyExpression = node.child("needle")?;
    let haystack: AnyExpression = node.child("haystack")?;
    built(node.path, || {
        let (needle, haystack): (Value, Value) = (value(needle)?, value(haystack)?);
        Ok(Value::position(
            argument(needle, Kind::Str, "position")?,
            argument(haystack, Kind::Str, "position")?,
        )
        .into())
    })
}

/// Reads a `Concat`.
///
/// # Errors
///
/// As [`expression`]; an operand that is a constant but no string.
fn concat(node: Node<'_>) -> Result<AnyExpression, PlanError> {
    node.fields(&["op", "left", "right"])?;
    let left: AnyExpression = node.child("left")?;
    let right: AnyExpression = node.child("right")?;
    built(node.path, || {
        let (left, right): (Value, Value) = (value(left)?, value(right)?);
        Ok(Value::concat(
            argument(left, Kind::Str, "||")?,
            argument(right, Kind::Str, "||")?,
        )
        .into())
    })
}

/// Reads a `Substring`, with or without a length.
///
/// # Errors
///
/// As [`expression`]; an operand that is a constant but no string, a start or a length one but no integer.
fn substring(node: Node<'_>) -> Result<AnyExpression, PlanError> {
    let fields: &IndexMap<String, Json> = node.fields(&["op", "operand", "start", "length"])?;
    let operand: AnyExpression = node.child("operand")?;
    let start: AnyExpression = node.child("start")?;
    let length: Option<AnyExpression> = match &fields["length"] {
        Json::Null => None,
        _ => Some(node.child("length")?),
    };
    built(node.path, || {
        let operand: Value = value(operand)?;
        let start: Value = value(start)?;
        let length: Option<Value> = length.map(value).transpose()?;
        let operand: Value = argument(operand, Kind::Str, "substring")?;
        let start: Value = argument(start, Kind::Int, "substring")?;
        Ok(match length {
            None => Value::substring(operand, start),
            Some(length) => {
                Value::substring_for(operand, start, argument(length, Kind::Int, "substring")?)
            }
        }
        .into())
    })
}

/// Reads a LIKE, see [`expression_from_json`]; `scope` and `depth` as for [`expression`].
///
/// # Errors
///
/// For JSON that Python's `expression_to_json` does not write, or a LIKE its constructor refuses: an operand or a
/// pattern that is a constant but no string, an escape of more than one byte, or a constant pattern that ends with the
/// escape character.
fn like(
    data: &Json,
    path: &str,
    scope: Scope<'_>,
    depth: usize,
) -> Result<AnyExpression, PlanError> {
    let has_escape: bool = matches!(data, Json::Object(pairs) if pairs.contains_key("escape"));
    let keys: &[&str] = if has_escape {
        &["op", "operand", "pattern", "escape"]
    } else {
        &["op", "operand", "pattern"]
    };
    let fields: &IndexMap<String, Json> = fields(data, path, keys)?;
    let operand: AnyExpression = expression(
        &fields["operand"],
        &format!("{path}.operand"),
        scope,
        depth + 1,
    )?;
    // a constant pattern is a string, any other an expression:
    let pattern_path: String = format!("{path}.pattern");
    let pattern: AnyExpression = match &fields["pattern"] {
        Json::Object(_) => expression(&fields["pattern"], &pattern_path, scope, depth + 1)?,
        other => Value::constant(string(other, &pattern_path)?).into(),
    };
    let escape: Option<&str> = match fields.get("escape") {
        Some(escape) => Some(string(escape, &format!("{path}.escape"))?),
        None => None,
    };
    built(path, || {
        let (operand, pattern): (Value, Value) = (value(operand)?, value(pattern)?);
        // the checks of Python's Like: the escape, the operand, the pattern, and the translation of a constant one:
        if let Some(escape) = escape {
            check_escape(escape).map_err(|error| error.message)?;
        }
        let operand: Value = argument(operand, Kind::Str, "LIKE")?;
        let pattern: Value = argument(pattern, Kind::Str, "LIKE")?;
        if let Value::Constant(constant) = &pattern
            && let Scalar::Str(text) = constant.value()
        {
            LikePattern::new(text, escape.unwrap_or("")).map_err(|error| error.message)?;
        }
        Ok(match escape {
            None => Predicate::like(operand, pattern).into(),
            Some(escape) => Predicate::like_escape(operand, pattern, escape).into(),
        })
    })
}

/// Reads an expression without sub-expressions: a column, a constant, NULL or a scalar subquery; `op` is its tag.
///
/// A subquery with a value in the scope becomes that value as a constant, or NULL. While a document is only checked,
/// it becomes NULL too, as Rust has no expression of a subquery (Python keeps a `ScalarSubquery`): like it, NULL is a
/// value that is no constant, so every constructor takes it in the same places.
///
/// # Errors
///
/// For JSON that Python's `expression_to_json` does not write, a subquery outside the scope or in the argument of an
/// aggregate call.
fn leaf(data: &Json, path: &str, op: &str, scope: Scope<'_>) -> Result<AnyExpression, PlanError> {
    match op {
        "Column" => {
            let fields: &IndexMap<String, Json> = fields(data, path, &["op", "name"])?;
            let name: &str = string(&fields["name"], &format!("{path}.name"))?;
            Ok(Value::column(name).into())
        }
        "QualifiedColumn" => {
            let fields: &IndexMap<String, Json> =
                fields(data, path, &["op", "relation", "column"])?;
            let relation: &str = string(&fields["relation"], &format!("{path}.relation"))?;
            let column: &str = string(&fields["column"], &format!("{path}.column"))?;
            built(path, || {
                checked_name("relation", relation)?;
                checked_name("column", column)?;
                Ok(Value::qualified_column(relation, column).into())
            })
        }
        "Constant" => {
            let fields: &IndexMap<String, Json> = fields(data, path, &["op", "value"])?;
            match value_from_json(&fields["value"], &format!("{path}.value"))? {
                Scalar::None => Err(PlanError::new(format_args!(
                    "{path}: a Constant is never null; NULL is Null"
                ))),
                value => Ok(Value::constant(value).into()),
            }
        }
        "Null" => {
            fields(data, path, &["op"])?;
            Ok(Value::Null.into())
        }
        _ => {
            let fields: &IndexMap<String, Json> = fields(data, path, &["op", "number"])?;
            let number: i128 = field_int(&fields["number"], &format!("{path}.number"))?;
            if !(1..=scope.subqueries as i128).contains(&number) {
                return Err(PlanError::new(format_args!(
                    "{path}: the query has {} subqueries, no subquery {number}",
                    scope.subqueries
                )));
            }
            if scope.in_aggregate {
                return Err(PlanError::new(format_args!(
                    "{path}: a subquery cannot stand in the argument of an aggregate call"
                )));
            }
            Ok(
                match scope.values.map(|values| &values[number as usize - 1]) {
                    None | Some(Scalar::None) => Value::Null,
                    Some(value) => Value::constant(value.clone()),
                }
                .into(),
            )
        }
    }
}

/// Reads an aggregate call, see [`expression_from_json`].
///
/// # Errors
///
/// For JSON that Python's `expression_to_json` does not write, a call its constructor refuses (an unknown function,
/// no argument for a function other than `count`, an argument that holds an aggregate call, or `distinct` without an
/// argument), or a `column` that is not the text of the call.
fn aggregate_call(
    data: &Json,
    path: &str,
    scope: Scope<'_>,
    depth: usize,
) -> Result<AnyExpression, PlanError> {
    let fields: &IndexMap<String, Json> = fields(
        data,
        path,
        &["op", "function", "argument", "distinct", "column"],
    )?;
    let function: &str = string(&fields["function"], &format!("{path}.function"))?;
    let argument: Option<AnyExpression> = match &fields["argument"] {
        Json::Null => None,
        argument => Some(expression(
            argument,
            &format!("{path}.argument"),
            Scope {
                in_aggregate: true,
                ..scope
            },
            depth + 1,
        )?),
    };
    let distinct: bool = boolean(&fields["distinct"], &format!("{path}.distinct"))?;
    let column: &str = string(&fields["column"], &format!("{path}.column"))?;
    let call: AggregateCall = built(path, || {
        let function: AggregateFunction = aggregate_function(function)?;
        let argument: Option<Value> = argument.map(value).transpose()?;
        // the checks of Python's AggregateCall:
        match &argument {
            None if function != AggregateFunction::Count => {
                return Err(format!("{function} needs an argument"));
            }
            Some(argument) if !aggregates_in(Expression::Value(argument)).is_empty() => {
                return Err(format!(
                    "aggregate function calls cannot be nested: {function}({argument})"
                ));
            }
            None if distinct => {
                return Err("count(*) counts rows, not distinct values".to_string());
            }
            _ => {}
        }
        Ok(AggregateCall::new(function, argument, distinct))
    })?;
    // the column is the text of the call:
    if column != call.to_string() {
        return Err(PlanError::new(format_args!(
            "{path}: the column of {call} is {}, not {}",
            python_repr(&call.to_string()),
            python_repr(column)
        )));
    }
    Ok(Value::AggregateCall(call).into())
}

/// Reads a CASE expression; `scope` and `depth` as for [`expression`].
///
/// # Errors
///
/// For JSON that Python's `expression_to_json` does not write (also a branch that is no pair), a condition that is no
/// predicate, or a result or default that is no value.
fn case(
    data: &Json,
    path: &str,
    scope: Scope<'_>,
    depth: usize,
) -> Result<AnyExpression, PlanError> {
    let fields: &IndexMap<String, Json> = fields(data, path, &["op", "branches", "default"])?;
    let mut branches: Vec<(AnyExpression, AnyExpression)> = Vec::new();
    for (index, branch) in list(&fields["branches"], &format!("{path}.branches"), 1)?
        .iter()
        .enumerate()
    {
        let where_: String = format!("{path}.branches[{index}]");
        let pair: &Vec<Json> = match branch {
            Json::Array(pair) if pair.len() == 2 => pair,
            _ => {
                return Err(PlanError::new(format_args!(
                    "{where_}: a branch is a list of a condition and a result"
                )));
            }
        };
        branches.push((
            expression(&pair[0], &format!("{where_}[0]"), scope, depth + 1)?,
            expression(&pair[1], &format!("{where_}[1]"), scope, depth + 1)?,
        ));
    }
    let default: Option<AnyExpression> = match &fields["default"] {
        Json::Null => None,
        default => Some(expression(
            default,
            &format!("{path}.default"),
            scope,
            depth + 1,
        )?),
    };
    built(path, || {
        let branches: Vec<(Predicate, Value)> = branches
            .into_iter()
            .map(|(condition, result)| Ok((predicate(condition)?, value(result)?)))
            .collect::<Result<_, String>>()?;
        let default: Option<Value> = default.map(value).transpose()?;
        Ok(Value::case(branches, default).into())
    })
}

// ------------------------------------------------------------------------------------------------------- operators

/// What the reader of a plan passes down: the store and transaction of the scans and the scope of subqueries (Python:
/// `_Reader`).
#[derive(Clone, Copy)]
struct Reader<'a> {
    /// The store that the table scans of the plan read.
    store: &'a Rc<RefCell<dyn ReadableStore>>,
    /// The id of the open transaction that the table scans read in.
    ta_id: u64,
    /// The subqueries the expressions of the plan may refer to, and their values.
    scope: Scope<'a>,
}

/// Reads a plan written by Python's `plan_to_json`, without scalar subqueries: its table scans read the store `store`
/// in the open transaction `ta_id`. The plan is not yet opened.
///
/// The forms, with `O` an operator, `P` a predicate and `E` an expression (see [`expression_from_json`]):
///
/// ```text
/// {"op": "Collect", "child": O}                           only at the root, over a Project
/// {"op": "TableScan", "namespace": "tpch", "table": "orders", "relation": "o" or null}
/// {"op": "Filter", "child": O, "predicate": P}
/// {"op": "SHJ", "build": O, "probe": O, "build_key": ["o.o_custkey"], "probe_key": ["c.c_custkey"]}
/// {"op": "SemiJ", "probe": O, "build": O, "probe_key": [...], "build_key": [...], "residual": P or null}
///                                                         also AntiJ
/// {"op": "LeftOuterJ", "probe": O, "build": O, "probe_key": [...], "build_key": [...],
///  "right_attributes": [...]}
/// {"op": "FullOuterJ", "probe": O, "build": O, "probe_key": [...], "build_key": [...],
///  "left_attributes": [...], "right_attributes": [...]}
/// {"op": "Project", "child": O, "attributes": [...]}
/// {"op": "Map", "child": O, "computations": [["name", E], ...]}
/// {"op": "Sort", "child": O, "keys": [{"attribute": "a", "descending": false}, ...]}
/// {"op": "Limit", "child": O, "count": 10}
/// {"op": "GroupBy", "child": O, "group_attributes": [...],
///  "aggregates": [{"function": "sum", "attribute": "x" or null, "name": "sum(x)", "distinct": false}, ...]}
/// {"op": "UnionAll", "left": O, "right": O}
/// {"op": "ExceptAll", "probe": O, "build": O, "attributes": [...]}     also IntersectAll
/// ```
///
/// A join names its children by role; the reader passes them in the order of the constructor (`Shj::new(build,
/// probe, …)`, `SemiJ::new(probe, build, …)`).
///
/// # Errors
///
/// For JSON that Python's `plan_to_json` does not write, an operator or expression its constructor refuses, or a
/// `ScalarSubquery` (allowed only in a query document, see [`run_query_json`]).
pub fn plan_from_json(
    data: &Json,
    store: &Rc<RefCell<dyn ReadableStore>>,
    ta_id: u64,
) -> Result<Rc<Collect>, PlanError> {
    let reader: Reader<'_> = Reader {
        store,
        ta_id,
        scope: NO_SUBQUERIES,
    };
    root(data, "plan", reader, 0).map(|(plan, _)| plan)
}

/// Reads the root of a plan, a [`Collect`] directly over a [`Project`]; `depth` is the number of queries and
/// operators around the plan, its own query included. Returns the root and the number of values of its rows, the
/// attributes of the projection.
///
/// # Errors
///
/// As [`plan_from_json`].
fn root(
    data: &Json,
    path: &str,
    reader: Reader<'_>,
    depth: usize,
) -> Result<(Rc<Collect>, usize), PlanError> {
    if op(data, path, depth)? != "Collect" {
        return Err(PlanError::new(format_args!(
            "{path}: the root of a plan is a Collect"
        )));
    }
    let fields: &IndexMap<String, Json> = fields(data, path, &["op", "child"])?;
    let child_path: String = format!("{path}.child");
    if op(&fields["child"], &child_path, depth + 1)? != "Project" {
        return Err(PlanError::new(format_args!(
            "{child_path}: the child of the root is a Project"
        )));
    }
    let child: Rc<dyn Operator> = operator(&fields["child"], &child_path, reader, depth + 1)?;
    // the projection has been read, so its attributes are a list of names:
    let project: &IndexMap<String, Json> = self::fields(
        &fields["child"],
        &child_path,
        &["op", "child", "attributes"],
    )?;
    let attributes: &Json = &project["attributes"];
    let width: usize = list(attributes, &child_path, 1)?.len();
    Ok((Collect::new(child), width))
}

/// Reads an operator below the root; `depth` is the number of operators around this one.
///
/// Each operator is read by a function of its own, so that the frames on the stack stay small while the reader
/// descends [`MAX_DEPTH`] levels.
///
/// # Errors
///
/// As [`plan_from_json`].
fn operator(
    data: &Json,
    path: &str,
    reader: Reader<'_>,
    depth: usize,
) -> Result<Rc<dyn Operator>, PlanError> {
    let op: &str = op(data, path, depth)?;
    let node: OperatorNode<'_> = OperatorNode {
        data,
        path,
        op,
        reader,
        depth,
    };
    match op {
        "TableScan" => table_scan(node),
        "SHJ" => hash_join(node),
        "SemiJ" | "AntiJ" => semi_join(node),
        "LeftOuterJ" => left_outer_join(node),
        "FullOuterJ" => full_outer_join(node),
        "Filter" => filter(node),
        "Project" => project(node),
        "Map" => map(node),
        "Sort" => sort(node),
        "Limit" => limit(node),
        "GroupBy" => group_by(node),
        "UnionAll" => union_all(node),
        "ExceptAll" | "IntersectAll" => counting_set_operation(node),
        _ => Err(PlanError::new(format_args!(
            "{path}: unknown operator {}",
            python_repr(op)
        ))),
    }
}

/// An operator to read: its JSON, its path, its tag, the reader and the depth as for [`operator`].
#[derive(Clone, Copy)]
struct OperatorNode<'a> {
    /// The JSON of the operator.
    data: &'a Json,
    /// Where the operator is, for the message.
    path: &'a str,
    /// The tag of the operator.
    op: &'a str,
    /// The store, the transaction and the scope of subqueries.
    reader: Reader<'a>,
    /// The number of queries and operators around this one.
    depth: usize,
}

impl OperatorNode<'_> {
    /// Returns the keys of the operator, which must be exactly `keys`.
    ///
    /// # Errors
    ///
    /// For other keys.
    fn fields(&self, keys: &[&str]) -> Result<&IndexMap<String, Json>, PlanError> {
        fields(self.data, self.path, keys)
    }

    /// Returns the path of the key `name`.
    fn at(&self, name: &str) -> String {
        format!("{}.{name}", self.path)
    }

    /// Reads the child operator under the key `name`.
    ///
    /// # Errors
    ///
    /// As [`operator`].
    fn child(&self, name: &str) -> Result<Rc<dyn Operator>, PlanError> {
        let Json::Object(pairs) = self.data else {
            unreachable!("the keys of the operator have been checked");
        };
        operator(&pairs[name], &self.at(name), self.reader, self.depth + 1)
    }

    /// Reads the expression under the key `name`, within the scope of the reader.
    ///
    /// # Errors
    ///
    /// As [`expression`].
    fn expression(&self, name: &str) -> Result<AnyExpression, PlanError> {
        let Json::Object(pairs) = self.data else {
            unreachable!("the keys of the operator have been checked");
        };
        expression(
            &pairs[name],
            &self.at(name),
            self.reader.scope,
            self.depth + 1,
        )
    }
}

/// Reads a `TableScan`.
///
/// # Errors
///
/// As [`plan_from_json`]; a name that does not match `[a-z_][a-z0-9_]*`, or the namespace of the catalog.
fn table_scan(node: OperatorNode<'_>) -> Result<Rc<dyn Operator>, PlanError> {
    let fields: &IndexMap<String, Json> = node.fields(&["op", "namespace", "table", "relation"])?;
    let namespace: &str = string(&fields["namespace"], &node.at("namespace"))?;
    let table: &str = string(&fields["table"], &node.at("table"))?;
    let relation: Option<&str> = match &fields["relation"] {
        Json::Null => None,
        relation => Some(string(relation, &node.at("relation"))?),
    };
    built(node.path, || {
        // the checks of Python's TableScan:
        checked_name("namespace", namespace)?;
        checked_name("table", table)?;
        if namespace == CATALOG_NAMESPACE {
            return Err(format!(
                "the namespace {CATALOG_NAMESPACE} holds the catalog, not tables to scan"
            ));
        }
        if let Some(relation) = relation {
            checked_name("relation", relation)?;
        }
        let scan: Rc<dyn Operator> = TableScan::new(
            Rc::clone(node.reader.store),
            namespace,
            table,
            node.reader.ta_id,
            relation,
        );
        Ok(scan)
    })
}

/// Reads the build and the probe side of a join and their keys, checked to have the same length; `extra` are the
/// keys of the join besides these.
///
/// # Errors
///
/// As [`plan_from_json`].
fn join_sides<'a>(node: &OperatorNode<'a>, extra: &[&str]) -> Result<JoinSides<'a>, PlanError> {
    let keys: Vec<&str> = ["op", "build", "probe", "build_key", "probe_key"]
        .into_iter()
        .chain(extra.iter().copied())
        .collect();
    let fields: &'a IndexMap<String, Json> = fields(node.data, node.path, &keys)?;
    let build: Rc<dyn Operator> = node.child("build")?;
    let probe: Rc<dyn Operator> = node.child("probe")?;
    let build_key: Vec<&str> = names(&fields["build_key"], &node.at("build_key"), 1)?;
    let probe_key: Vec<&str> = names(&fields["probe_key"], &node.at("probe_key"), 1)?;
    Ok(JoinSides {
        fields,
        build,
        probe,
        build_key,
        probe_key,
    })
}

/// The parts that every join has: its keys, its two children and their join keys.
struct JoinSides<'a> {
    /// The keys of the join, also those beyond the sides.
    fields: &'a IndexMap<String, Json>,
    /// The side the join builds its hash table from.
    build: Rc<dyn Operator>,
    /// The side the join probes the hash table with.
    probe: Rc<dyn Operator>,
    /// The join key of the build side.
    build_key: Vec<&'a str>,
    /// The join key of the probe side.
    probe_key: Vec<&'a str>,
}

/// Reads a hash join, `SHJ`.
///
/// # Errors
///
/// As [`plan_from_json`]; keys of different lengths.
fn hash_join(node: OperatorNode<'_>) -> Result<Rc<dyn Operator>, PlanError> {
    let sides: JoinSides<'_> = join_sides(&node, &[])?;
    built(node.path, || {
        same_length(&sides.build_key, &sides.probe_key)?;
        let join: Rc<dyn Operator> =
            Shj::new(sides.build, sides.probe, &sides.build_key, &sides.probe_key);
        Ok(join)
    })
}

/// Reads a semi-join or an anti-join, `SemiJ` or `AntiJ`.
///
/// # Errors
///
/// As [`plan_from_json`]; keys of different lengths, or a residual that is no predicate.
fn semi_join(node: OperatorNode<'_>) -> Result<Rc<dyn Operator>, PlanError> {
    let sides: JoinSides<'_> = join_sides(&node, &["residual"])?;
    let residual: Option<AnyExpression> = match &sides.fields["residual"] {
        Json::Null => None,
        _ => Some(node.expression("residual")?),
    };
    built(node.path, || {
        let residual: Option<Predicate> = residual.map(predicate).transpose()?;
        same_length(&sides.probe_key, &sides.build_key)?;
        let join: Rc<dyn Operator> = if node.op == "SemiJ" {
            SemiJ::new(
                sides.probe,
                sides.build,
                &sides.probe_key,
                &sides.build_key,
                residual,
            )
        } else {
            AntiJ::new(
                sides.probe,
                sides.build,
                &sides.probe_key,
                &sides.build_key,
                residual,
            )
        };
        Ok(join)
    })
}

/// Reads a left outer join, `LeftOuterJ`.
///
/// # Errors
///
/// As [`plan_from_json`]; keys of different lengths, or right attributes that repeat or miss the build key.
fn left_outer_join(node: OperatorNode<'_>) -> Result<Rc<dyn Operator>, PlanError> {
    let sides: JoinSides<'_> = join_sides(&node, &["right_attributes"])?;
    let right_attributes: Vec<&str> = names(
        &sides.fields["right_attributes"],
        &node.at("right_attributes"),
        1,
    )?;
    built(node.path, || {
        same_length(&sides.probe_key, &sides.build_key)?;
        outer_join_attributes("right", &right_attributes, &sides.build_key)?;
        let join: Rc<dyn Operator> = LeftOuterJ::new(
            sides.probe,
            sides.build,
            &sides.probe_key,
            &sides.build_key,
            &right_attributes,
        );
        Ok(join)
    })
}

/// Reads a full outer join, `FullOuterJ`.
///
/// # Errors
///
/// As [`plan_from_json`]; keys of different lengths, attributes of a side that repeat or miss its key, or left and
/// right attributes that overlap.
fn full_outer_join(node: OperatorNode<'_>) -> Result<Rc<dyn Operator>, PlanError> {
    let sides: JoinSides<'_> = join_sides(&node, &["left_attributes", "right_attributes"])?;
    let right_attributes: Vec<&str> = names(
        &sides.fields["right_attributes"],
        &node.at("right_attributes"),
        1,
    )?;
    let left_attributes: Vec<&str> = names(
        &sides.fields["left_attributes"],
        &node.at("left_attributes"),
        1,
    )?;
    built(node.path, || {
        // the checks of Python's FullOuterJ, after those of its base class LeftOuterJ:
        same_length(&sides.probe_key, &sides.build_key)?;
        outer_join_attributes("right", &right_attributes, &sides.build_key)?;
        if repeats(&left_attributes) {
            return Err(format!(
                "a left attribute occurs twice: {}",
                python_tuple(&left_attributes)
            ));
        }
        if left_attributes
            .iter()
            .any(|name| right_attributes.contains(name))
        {
            return Err(format!(
                "the left attributes {} and the right attributes {} overlap",
                python_tuple(&left_attributes),
                python_tuple(&right_attributes)
            ));
        }
        outer_join_attributes("left", &left_attributes, &sides.probe_key)?;
        let join: Rc<dyn Operator> = FullOuterJ::new(
            sides.probe,
            sides.build,
            &sides.probe_key,
            &sides.build_key,
            &left_attributes,
            &right_attributes,
        );
        Ok(join)
    })
}

/// Reads a `Filter`.
///
/// # Errors
///
/// As [`plan_from_json`]; a condition that is no predicate.
fn filter(node: OperatorNode<'_>) -> Result<Rc<dyn Operator>, PlanError> {
    node.fields(&["op", "child", "predicate"])?;
    let child: Rc<dyn Operator> = node.child("child")?;
    let condition: AnyExpression = node.expression("predicate")?;
    built(node.path, || {
        let filter: Rc<dyn Operator> = Filter::new(child, predicate(condition)?);
        Ok(filter)
    })
}

/// Reads a `Project`.
///
/// # Errors
///
/// As [`plan_from_json`]; attributes that repeat.
fn project(node: OperatorNode<'_>) -> Result<Rc<dyn Operator>, PlanError> {
    let fields: &IndexMap<String, Json> = node.fields(&["op", "child", "attributes"])?;
    let child: Rc<dyn Operator> = node.child("child")?;
    let attributes_path: String = node.at("attributes");
    let attributes: Vec<&str> = names(&fields["attributes"], &attributes_path, 1)?;
    if repeats(&attributes) {
        return Err(PlanError::new(format_args!(
            "{attributes_path}: an attribute occurs twice"
        )));
    }
    let project: Rc<dyn Operator> = Project::new(child, &attributes);
    Ok(project)
}

/// Reads a `Map`.
///
/// # Errors
///
/// As [`plan_from_json`]; see [`computations`], and a column with the empty name.
fn map(node: OperatorNode<'_>) -> Result<Rc<dyn Operator>, PlanError> {
    let fields: &IndexMap<String, Json> = node.fields(&["op", "child", "computations"])?;
    let child: Rc<dyn Operator> = node.child("child")?;
    let computations: Vec<(String, Value)> = computations(
        &fields["computations"],
        &node.at("computations"),
        node.reader.scope,
        node.depth,
    )?;
    built(node.path, || {
        // the check of Python's Map that the reader of the computations leaves:
        if computations.iter().any(|(name, _)| name.is_empty()) {
            return Err("a column name must not be empty".to_string());
        }
        let map: Rc<dyn Operator> = Map::new(child, computations);
        Ok(map)
    })
}

/// Reads a `Sort`.
///
/// # Errors
///
/// As [`plan_from_json`].
fn sort(node: OperatorNode<'_>) -> Result<Rc<dyn Operator>, PlanError> {
    let fields: &IndexMap<String, Json> = node.fields(&["op", "child", "keys"])?;
    let child: Rc<dyn Operator> = node.child("child")?;
    let keys_path: String = node.at("keys");
    let keys: Vec<SortKey> = list(&fields["keys"], &keys_path, 1)?
        .iter()
        .enumerate()
        .map(|(index, key)| sort_key(key, &format!("{keys_path}[{index}]")))
        .collect::<Result<_, _>>()?;
    let sort: Rc<dyn Operator> = Sort::new(child, keys);
    Ok(sort)
}

/// Reads a `Limit`.
///
/// # Errors
///
/// As [`plan_from_json`].
fn limit(node: OperatorNode<'_>) -> Result<Rc<dyn Operator>, PlanError> {
    let fields: &IndexMap<String, Json> = node.fields(&["op", "child", "count"])?;
    let child: Rc<dyn Operator> = node.child("child")?;
    let count: i128 = field_int(&fields["count"], &node.at("count"))?;
    let limit: Rc<dyn Operator> = Limit::new(child, count);
    Ok(limit)
}

/// Reads a `GroupBy`.
///
/// # Errors
///
/// As [`plan_from_json`]; see [`aggregate`], and output names that repeat.
fn group_by(node: OperatorNode<'_>) -> Result<Rc<dyn Operator>, PlanError> {
    let fields: &IndexMap<String, Json> =
        node.fields(&["op", "child", "group_attributes", "aggregates"])?;
    let child: Rc<dyn Operator> = node.child("child")?;
    let group_attributes: Vec<&str> =
        names(&fields["group_attributes"], &node.at("group_attributes"), 0)?;
    let aggregates_path: String = node.at("aggregates");
    let aggregates: Vec<Aggregate> = list(&fields["aggregates"], &aggregates_path, 0)?
        .iter()
        .enumerate()
        .map(|(index, data)| aggregate(data, &format!("{aggregates_path}[{index}]")))
        .collect::<Result<_, _>>()?;
    built(node.path, || {
        // the check of Python's GroupBy:
        let names: Vec<&str> = group_attributes
            .iter()
            .copied()
            .chain(aggregates.iter().map(Aggregate::name))
            .collect();
        if repeats(&names) {
            return Err(format!(
                "output attributes must be unique: {}",
                python_list(&names)
            ));
        }
        let group_by: Rc<dyn Operator> = GroupBy::new(child, &group_attributes, aggregates);
        Ok(group_by)
    })
}

/// Reads a `UnionAll`.
///
/// # Errors
///
/// As [`plan_from_json`].
fn union_all(node: OperatorNode<'_>) -> Result<Rc<dyn Operator>, PlanError> {
    node.fields(&["op", "left", "right"])?;
    let left: Rc<dyn Operator> = node.child("left")?;
    let right: Rc<dyn Operator> = node.child("right")?;
    let union: Rc<dyn Operator> = UnionAll::new(left, right);
    Ok(union)
}

/// Reads a difference or an intersection, `ExceptAll` or `IntersectAll`.
///
/// # Errors
///
/// As [`plan_from_json`]; attributes that repeat.
fn counting_set_operation(node: OperatorNode<'_>) -> Result<Rc<dyn Operator>, PlanError> {
    let fields: &IndexMap<String, Json> = node.fields(&["op", "probe", "build", "attributes"])?;
    let probe: Rc<dyn Operator> = node.child("probe")?;
    let build: Rc<dyn Operator> = node.child("build")?;
    let attributes: Vec<&str> = names(&fields["attributes"], &node.at("attributes"), 1)?;
    built(node.path, || {
        // the check of Python's _CountingSetOperation:
        if repeats(&attributes) {
            return Err(format!(
                "the attributes of a set operation repeat: {}",
                python_list(&attributes)
            ));
        }
        let operation: Rc<dyn Operator> = if node.op == "ExceptAll" {
            ExceptAll::new(probe, build, &attributes)
        } else {
            IntersectAll::new(probe, build, &attributes)
        };
        Ok(operation)
    })
}

/// Reads the computations of a map: a list of pairs of a new column's name and its expression, in the order of the
/// list; `depth` is the number of operators around the map.
///
/// # Errors
///
/// For an empty list, an entry that is no pair of a name and an expression, a name that occurs twice, or an
/// expression that is no value.
fn computations(
    data: &Json,
    path: &str,
    scope: Scope<'_>,
    depth: usize,
) -> Result<Vec<(String, Value)>, PlanError> {
    let mut computations: Vec<(String, Value)> = Vec::new();
    for (index, entry) in list(data, path, 1)?.iter().enumerate() {
        let where_: String = format!("{path}[{index}]");
        let pair: &Vec<Json> = match entry {
            Json::Array(pair) if pair.len() == 2 => pair,
            _ => {
                return Err(PlanError::new(format_args!(
                    "{where_}: a computation is a list of a name and an expression"
                )));
            }
        };
        let name: &str = string(&pair[0], &format!("{where_}[0]"))?;
        if computations.iter().any(|(computed, _)| computed == name) {
            return Err(PlanError::new(format_args!(
                "{where_}[0]: the column {} is computed twice",
                python_repr(name)
            )));
        }
        let expression_path: String = format!("{where_}[1]");
        let computed: AnyExpression = expression(&pair[1], &expression_path, scope, depth + 1)?;
        computations.push((
            name.to_string(),
            built(&expression_path, || value(computed))?,
        ));
    }
    Ok(computations)
}

/// Reads a key of a sort: `{"attribute": "a", "descending": false}`.
///
/// # Errors
///
/// For other JSON.
fn sort_key(data: &Json, path: &str) -> Result<SortKey, PlanError> {
    let fields: &IndexMap<String, Json> = fields(data, path, &["attribute", "descending"])?;
    let attribute: &str = string(&fields["attribute"], &format!("{path}.attribute"))?;
    let descending: bool = boolean(&fields["descending"], &format!("{path}.descending"))?;
    Ok(SortKey::new(attribute, descending))
}

/// Reads an aggregate of a grouping: `{"function": "sum", "attribute": "x", "name": "sum(x)", "distinct": false}`.
///
/// # Errors
///
/// For other JSON, or an aggregate its constructor refuses: an unknown function, no attribute for a function other
/// than `count`, or `distinct` without an attribute.
fn aggregate(data: &Json, path: &str) -> Result<Aggregate, PlanError> {
    let fields: &IndexMap<String, Json> =
        fields(data, path, &["function", "attribute", "name", "distinct"])?;
    let function: &str = string(&fields["function"], &format!("{path}.function"))?;
    let attribute: Option<&str> = match &fields["attribute"] {
        Json::Null => None,
        attribute => Some(string(attribute, &format!("{path}.attribute"))?),
    };
    let name: &str = string(&fields["name"], &format!("{path}.name"))?;
    let distinct: bool = boolean(&fields["distinct"], &format!("{path}.distinct"))?;
    built(path, || {
        // the checks of Python's Aggregate:
        let function: AggregateFunction = aggregate_function(function)?;
        if attribute.is_none() && function != AggregateFunction::Count {
            return Err(format!("{function} needs an attribute"));
        }
        if distinct && attribute.is_none() {
            return Err("count(*) counts rows, not distinct values".to_string());
        }
        Ok(Aggregate::new(function, attribute, name, distinct))
    })
}

// --------------------------------------------------------------------------------------------------- query documents

/// Returns the query document of a query: its body with the name and the version of the format,
/// `{"format": "explaindb-plan", "version": 1, "query": body}`.
pub fn query_document(body: Json) -> Json {
    Json::Object(IndexMap::from([
        ("format".to_string(), Json::Str(FORMAT.to_string())),
        ("version".to_string(), Json::Int(VERSION)),
        ("query".to_string(), body),
    ]))
}

/// Runs the query of a query document over the store `store` in the open transaction `ta_id` and returns its rows,
/// as Python's `run_simple_plan` returns them: one list of values per row, one value per output.
///
/// First the whole document is checked, every subquery included, so that a wrong document fails before any plan
/// runs. Then subquery 1, 2, … runs once each, in this order, also one the plan does not refer to, each with its own
/// subqueries first; as in Python's `with_subquery_values`, a subquery without a row or whose value is `None` gives
/// [`Value::Null`], one with more than one row is an error, and every other value becomes a constant. The plan is then
/// built with these values in place of its `ScalarSubquery` placeholders, run, and each row gives the values at the
/// positions of `outputs`.
///
/// The depth limit [`MAX_DEPTH`] secures reading the document; running a plan near the limit can need a stack larger
/// than the 2 MiB of a thread (see [`MAX_DEPTH`]).
///
/// # Errors
///
/// A [`RunError::Plan`] for a document of another format or version, any JSON that the writers of Python's
/// `plan_json.py` do not write (a subquery must have exactly one output, and every output position must lie within
/// the projection of the plan), and a plan whose constructor refuses the value of a subquery; a [`RunError::Query`]
/// for a subquery with more than one row and the [`QueryError`] of running a plan.
pub fn run_query_json(
    document: &Json,
    store: &Rc<RefCell<dyn ReadableStore>>,
    ta_id: u64,
) -> Result<Vec<Vec<Scalar>>, RunError> {
    // the format and the version first, as another version may have other keys:
    let Json::Object(pairs) = document else {
        return Err(PlanError::new(format_args!(
            "document: an object, not {}",
            document.python_repr()
        ))
        .into());
    };
    let format: &Json = pairs.get("format").unwrap_or(&Json::Null);
    if !matches!(format, Json::Str(text) if text == FORMAT) {
        return Err(PlanError::new(format_args!(
            "document: the format is {}, not {}",
            python_repr(FORMAT),
            format.python_repr()
        ))
        .into());
    }
    let version: i128 = field_int(
        pairs.get("version").unwrap_or(&Json::Null),
        "document.version",
    )?;
    if version != VERSION {
        return Err(
            PlanError::new(format_args!("unsupported plan format version {version}")).into(),
        );
    }
    let fields: &IndexMap<String, Json> =
        fields(document, "document", &["format", "version", "query"])?;
    check_query(&fields["query"], "query", store, ta_id, 0)?;
    run_query(&fields["query"], "query", store, ta_id, 0)
}

/// Checks the body of a query and its subqueries by building their plans with the placeholders kept; `depth` is the
/// number of queries around this one. Returns the number of outputs of the query.
///
/// # Errors
///
/// As [`run_query_json`], except for the errors of running.
fn check_query(
    data: &Json,
    path: &str,
    store: &Rc<RefCell<dyn ReadableStore>>,
    ta_id: u64,
    depth: usize,
) -> Result<usize, PlanError> {
    if depth >= MAX_DEPTH {
        return Err(PlanError::new(format_args!(
            "{path}: nested deeper than {MAX_DEPTH} queries"
        )));
    }
    let fields: &IndexMap<String, Json> = fields(data, path, &["subqueries", "plan", "outputs"])?;
    let subqueries: &Vec<Json> = list(&fields["subqueries"], &format!("{path}.subqueries"), 0)?;
    for (index, subquery) in subqueries.iter().enumerate() {
        let where_: String = format!("{path}.subqueries[{index}]");
        if check_query(subquery, &where_, store, ta_id, depth + 1)? != 1 {
            return Err(PlanError::new(format_args!(
                "{where_}: a subquery has exactly one output"
            )));
        }
    }
    let reader: Reader<'_> = Reader {
        store,
        ta_id,
        scope: Scope {
            subqueries: subqueries.len(),
            values: None,
            in_aggregate: false,
        },
    };
    let (_, width): (Rc<Collect>, usize) =
        root(&fields["plan"], &format!("{path}.plan"), reader, depth + 1)?;
    let outputs: &Vec<Json> = list(&fields["outputs"], &format!("{path}.outputs"), 1)?;
    for (index, position) in outputs.iter().enumerate() {
        let where_: String = format!("{path}.outputs[{index}]");
        let position: i128 = field_int(position, &where_)?;
        if position >= width as i128 {
            return Err(PlanError::new(format_args!(
                "{where_}: the rows of the plan have {width} values, no position {position}"
            )));
        }
    }
    Ok(outputs.len())
}

/// Runs the body of a checked query: its subqueries, then its plan with their values; `depth` is the number of
/// queries around this one.
///
/// # Errors
///
/// A subquery with more than one row, the [`QueryError`] of running a plan, and a plan whose constructor refuses the
/// value of a subquery.
fn run_query(
    data: &Json,
    path: &str,
    store: &Rc<RefCell<dyn ReadableStore>>,
    ta_id: u64,
    depth: usize,
) -> Result<Vec<Vec<Scalar>>, RunError> {
    // the body has been checked, so reading its parts again does not fail:
    let fields: &IndexMap<String, Json> = fields(data, path, &["subqueries", "plan", "outputs"])?;
    let mut values: Vec<Scalar> = Vec::new();
    for (index, subquery) in list(&fields["subqueries"], path, 0)?.iter().enumerate() {
        let rows: Vec<Vec<Scalar>> = run_query(
            subquery,
            &format!("{path}.subqueries[{index}]"),
            store,
            ta_id,
            depth + 1,
        )?;
        if rows.len() > 1 {
            return Err(QueryError::new(
                MORE_THAN_ONE_ROW.replace("{number}", &(index + 1).to_string()),
            )
            .into());
        }
        values.push(rows.first().map_or(Scalar::None, |row| row[0].clone()));
    }
    let reader: Reader<'_> = Reader {
        store,
        ta_id,
        scope: Scope {
            subqueries: values.len(),
            values: Some(&values),
            in_aggregate: false,
        },
    };
    let (plan, _): (Rc<Collect>, usize) =
        root(&fields["plan"], &format!("{path}.plan"), reader, depth + 1)?;
    plan.interpret_open()?;
    plan.interpret_close();
    let mut outputs: Vec<usize> = Vec::new();
    for (index, position) in list(&fields["outputs"], path, 1)?.iter().enumerate() {
        outputs.push(field_int(position, &format!("{path}.outputs[{index}]"))? as usize);
    }
    Ok(plan
        .result()
        .into_iter()
        .map(|row| {
            outputs
                .iter()
                .map(|position| row[*position].clone())
                .collect()
        })
        .collect())
}

// ----------------------------------------------------------------------------------------------------- the checks

/// Returns the tag of an expression or an operator, checked before its keys; `depth` is the number of queries,
/// operators and expressions around it.
///
/// # Errors
///
/// If the JSON is no object with a string `"op"`, or nested deeper than [`MAX_DEPTH`].
fn op<'a>(data: &'a Json, path: &str, depth: usize) -> Result<&'a str, PlanError> {
    if depth >= MAX_DEPTH {
        return Err(PlanError::new(format_args!(
            "{path}: nested deeper than {MAX_DEPTH} queries, operators and expressions"
        )));
    }
    let Json::Object(pairs) = data else {
        return Err(PlanError::new(format_args!(
            "{path}: an object with the key 'op', not {}",
            data.python_repr()
        )));
    };
    match pairs.get("op") {
        None => Err(PlanError::new(format_args!(
            "{path}: the key 'op' is missing"
        ))),
        Some(op) => string(op, &format!("{path}.op")),
    }
}

/// Checks that the JSON is an object with exactly the keys `keys` and returns it.
///
/// # Errors
///
/// If it is no object, has another key or misses a key; the message names the first such key in sorted order.
fn fields<'a>(
    data: &'a Json,
    path: &str,
    keys: &[&str],
) -> Result<&'a IndexMap<String, Json>, PlanError> {
    let Json::Object(pairs) = data else {
        return Err(PlanError::new(format_args!(
            "{path}: an object, not {}",
            data.python_repr()
        )));
    };
    let unknown: Option<&String> = pairs
        .keys()
        .filter(|key| !keys.contains(&key.as_str()))
        .min();
    if let Some(key) = unknown {
        return Err(PlanError::new(format_args!(
            "{path}: unknown key {}",
            python_repr(key)
        )));
    }
    let missing: Option<&&str> = keys.iter().filter(|key| !pairs.contains_key(**key)).min();
    if let Some(key) = missing {
        return Err(PlanError::new(format_args!(
            "{path}: the key {} is missing",
            python_repr(key)
        )));
    }
    Ok(pairs)
}

/// Checks that the JSON is a string and returns it; a Rust string holds no lone surrogate, which Python also refuses.
///
/// # Errors
///
/// Otherwise.
fn string<'a>(data: &'a Json, path: &str) -> Result<&'a str, PlanError> {
    match data {
        Json::Str(text) => Ok(text),
        _ => Err(PlanError::new(format_args!(
            "{path}: a string, not {}",
            data.python_repr()
        ))),
    }
}

/// Checks that the JSON is `true` or `false` and returns it (Python: `_bool`).
///
/// # Errors
///
/// Otherwise.
fn boolean(data: &Json, path: &str) -> Result<bool, PlanError> {
    match data {
        Json::Bool(value) => Ok(*value),
        _ => Err(PlanError::new(format_args!(
            "{path}: true or false, not {}",
            data.python_repr()
        ))),
    }
}

/// Checks that the JSON is an integer field: exactly an int (`true` is none), at least 0 and below [`FIELD_LIMIT`].
///
/// # Errors
///
/// Otherwise.
fn field_int(data: &Json, path: &str) -> Result<i128, PlanError> {
    let Json::Int(number) = data else {
        return Err(PlanError::new(format_args!(
            "{path}: an integer, not {}",
            data.python_repr()
        )));
    };
    if !(0..FIELD_LIMIT).contains(number) {
        return Err(PlanError::new(format_args!(
            "{path}: an integer from 0 below {FIELD_LIMIT}, not {number}"
        )));
    }
    Ok(*number)
}

/// Checks that the JSON is a list with at least `minimum` entries and returns it.
///
/// # Errors
///
/// Otherwise.
fn list<'a>(data: &'a Json, path: &str, minimum: usize) -> Result<&'a Vec<Json>, PlanError> {
    let Json::Array(items) = data else {
        return Err(PlanError::new(format_args!(
            "{path}: a list, not {}",
            data.python_repr()
        )));
    };
    if items.len() < minimum {
        return Err(PlanError::new(format_args!(
            "{path}: a list of at least {minimum} entries"
        )));
    }
    Ok(items)
}

/// Checks that the JSON is a list of at least `minimum` strings, e.g. the columns of a key, and returns them.
///
/// # Errors
///
/// Otherwise.
fn names<'a>(data: &'a Json, path: &str, minimum: usize) -> Result<Vec<&'a str>, PlanError> {
    list(data, path, minimum)?
        .iter()
        .enumerate()
        .map(|(index, name)| string(name, &format!("{path}[{index}]")))
        .collect()
}

/// Calls a constructor after the checks it does, and turns their refusal into a [`PlanError`] that names the path
/// (Python: `_built`, which turns the constructor's `TypeError` or `ValueError` into a `ValueError`).
///
/// `build` runs the checks of the constructor, each a `Result` whose error is the constructor's message, and then the
/// constructor, which panics where Python raises: so the constructor never panics.
///
/// # Errors
///
/// The refusal of `build`, as `path: message`.
fn built<T>(path: &str, build: impl FnOnce() -> Result<T, String>) -> Result<T, PlanError> {
    build().map_err(|message| PlanError::new(format_args!("{path}: {message}")))
}

/// Checks that an expression gives a value, where a constructor needs one (Python: `_value`).
///
/// # Errors
///
/// If it is no value, e.g. a predicate (Python: `TypeError`).
fn value(expression: AnyExpression) -> Result<Value, String> {
    match expression {
        AnyExpression::Value(value) => Ok(value),
        AnyExpression::Predicate(predicate) => Err(format!("{predicate:?} is no value")),
    }
}

/// Checks that an expression is a predicate, where a constructor needs one (Python: `_predicate`).
///
/// # Errors
///
/// If it is no predicate, e.g. a column (Python: `TypeError`).
fn predicate(expression: AnyExpression) -> Result<Predicate, String> {
    match expression {
        AnyExpression::Predicate(predicate) => Ok(predicate),
        AnyExpression::Value(value) => Err(format!("{value:?} is no predicate")),
    }
}

/// Returns the aggregate function of a name (Python: `_function`).
///
/// # Errors
///
/// For another name than `count`, `sum`, `min`, `max` and `avg`.
fn aggregate_function(name: &str) -> Result<AggregateFunction, String> {
    match name {
        "count" => Ok(AggregateFunction::Count),
        "sum" => Ok(AggregateFunction::Sum),
        "min" => Ok(AggregateFunction::Min),
        "max" => Ok(AggregateFunction::Max),
        "avg" => Ok(AggregateFunction::Avg),
        _ => Err(format!("unknown aggregate function: {}", python_repr(name))),
    }
}

/// Checks an operand of arithmetic as Python's `_as_number` does: a value that is a constant must be a number.
///
/// # Errors
///
/// For a constant that is no number, e.g. a string (Python: `TypeError`), with the message of the panic of
/// [`Value::add`].
fn number(operand: Value) -> Result<Value, String> {
    if let Value::Constant(constant) = &operand
        && !matches!(
            constant.value(),
            Scalar::Int(_) | Scalar::Float(_) | Scalar::Decimal(_)
        )
    {
        return Err(format!("{operand:?} cannot be an operand of arithmetic"));
    }
    Ok(operand)
}

/// Checks the operand of `extract(year FROM …)` as Python's `ExtractYear` does: a constant must be a date.
///
/// # Errors
///
/// For a constant that is no date (Python: `TypeError`).
fn date_operand(operand: Value) -> Result<Value, String> {
    if let Value::Constant(constant) = &operand
        && !matches!(constant.value(), Scalar::Date(_))
    {
        return Err(format!(
            "extract(year FROM …) needs a date, not {operand:?}"
        ));
    }
    Ok(operand)
}

/// The type of a constant argument of a string function: a string or an integer.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Kind {
    /// A string (Python: `str`).
    Str,
    /// An integer (Python: `int`).
    Int,
}

/// Checks an argument of a string function or of LIKE as Python's `_as_argument` does: a constant must be of the
/// kind; `function` is the name of the function, for the message.
///
/// # Errors
///
/// For a constant that is not of the kind, e.g. a decimal where an integer is needed (Python: `TypeError`).
fn argument(argument: Value, kind: Kind, function: &str) -> Result<Value, String> {
    if let Value::Constant(constant) = &argument {
        let (fits, name): (bool, &str) = match kind {
            Kind::Str => (matches!(constant.value(), Scalar::Str(_)), "str"),
            Kind::Int => (matches!(constant.value(), Scalar::Int(_)), "int"),
        };
        if !fits {
            return Err(format!("{function} needs a {name}, not {argument:?}"));
        }
    }
    Ok(argument)
}

/// Checks a name of the catalog with [`check_name`]; `kind` says what the name names, for the message.
///
/// # Errors
///
/// If the name does not match `[a-z_][a-z0-9_]*`, with the message of [`check_name`].
fn checked_name(kind: &str, name: &str) -> Result<(), String> {
    check_name(kind, name).map_err(|error| error.message)
}

/// Checks that two join keys have the same number of columns, as Python's `join_key_columns` does; `left` is the key
/// of the left child. A key without a column is refused before, by the reader of names.
///
/// # Errors
///
/// Otherwise.
fn same_length(left: &[&str], right: &[&str]) -> Result<(), String> {
    if left.len() != right.len() {
        return Err(format!(
            "the join keys have {} and {} columns, but must have the same number",
            left.len(),
            right.len()
        ));
    }
    Ok(())
}

/// Checks the attributes of one side of an outer join as Python's `LeftOuterJ` and `FullOuterJ` do: none repeats,
/// and each column of the side's key `key` is one of them; `side` is `left` or `right`.
///
/// # Errors
///
/// Otherwise.
fn outer_join_attributes(side: &str, attributes: &[&str], key: &[&str]) -> Result<(), String> {
    if repeats(attributes) {
        return Err(format!(
            "a {side} attribute occurs twice: {}",
            python_tuple(attributes)
        ));
    }
    if let Some(name) = key.iter().find(|name| !attributes.contains(name)) {
        return Err(format!(
            "the {side} join key column {name} is not one of the {side} attributes {}",
            python_tuple(attributes)
        ));
    }
    Ok(())
}

/// Returns whether a name occurs twice in `names`.
fn repeats(names: &[&str]) -> bool {
    names.iter().collect::<HashSet<_>>().len() != names.len()
}

/// Returns names as Python's `repr` writes a list of them, e.g. `['id', 'id']`.
fn python_list(names: &[&str]) -> String {
    let texts: Vec<String> = names.iter().map(|name| python_repr(name)).collect();
    format!("[{}]", texts.join(", "))
}

/// Returns names as Python's `repr` writes a tuple of them, e.g. `('id', 'id')` or `('id',)`.
fn python_tuple(names: &[&str]) -> String {
    let texts: Vec<String> = names.iter().map(|name| python_repr(name)).collect();
    if texts.len() == 1 {
        return format!("({},)", texts[0]);
    }
    format!("({})", texts.join(", "))
}
