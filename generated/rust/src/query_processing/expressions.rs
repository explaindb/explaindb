// Code generated from system/query_processing/expressions.py. DO NOT EDIT.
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

//! Expression trees for predicates: columns, constants, arithmetic, aggregate calls, CASE, comparisons, LIKE and
//! logical connectives (Python: `system/query_processing/expressions.py`).
//!
//! A tree is evaluated on a row (a [`Tuple`]): a [`Value`] gives a single value, a [`Predicate`] is TRUE, FALSE or
//! UNKNOWN in SQL's three-valued logic. Comparisons follow DuckDB's semantics (see [`arithmetic::compare`]), the
//! arithmetic DuckDB's types (see [`arithmetic`]) and the string functions DuckDB's results (see [`strings`]).
//!
//! Python has one class per kind of node; Rust has one variant of [`Value`] or [`Predicate`] per kind, built with the
//! functions of the two enums, e.g. `Predicate::lt(Value::column("price"), 10)` for Python's
//! `Lt(Column("price"), 10)`. They check their input as Python's constructors do and panic where Python raises a
//! `TypeError` or `ValueError`; every variant with such checks holds a payload with private fields, so it can only be
//! built by its function. An input that Python refuses by its type (e.g. a predicate as the operand of a comparison)
//! does not compile. Python's `compile` and `imports`, which serve code generation, are not ported.
//!
//! An error that DuckDB reports for a query (Python: `ValueError`), e.g. a DECIMAL of more than 38 digits, the range
//! of a substring or the pattern of LIKE taken from a column, is a [`QueryError`] of `evaluate`; a row without a
//! column the tree reads (Python: `KeyError`) and a value of a wrong type (Python: `TypeError`) are panics.

use std::collections::BTreeSet;
use std::fmt;
use std::hash::{Hash, Hasher};

use indexmap::IndexMap;

use crate::query_processing::arithmetic::{self, QueryError};
use crate::query_processing::predicates::{Date, Decimal, Operator, Scalar, python_float_text};
use crate::query_processing::strings::{self, LikePattern};

/// A row of a query plan (Python: a dict from column names to values), in the order of its columns.
pub type Tuple = IndexMap<String, Scalar>;

/// Returns the value of the column `name` of a row.
///
/// # Panics
///
/// If the row has no such column (Python: `KeyError`).
fn column_value<'a>(row: &'a Tuple, name: &str) -> &'a Scalar {
    row.get(name)
        .unwrap_or_else(|| panic!("the row has no column {name:?}"))
}

/// A constant value: an integer, a float, a string, a decimal or a date.
///
/// A float may be an infinity or NaN, as DuckDB's DOUBLE, e.g. the folded `1 / 0`. Two constants are equal if they
/// have the same type and value, so `Constant::new(1) != Constant::new(1.0)`; the decimals `1.0` and `1.00` are equal,
/// as in Python, two NaN constants are equal, as NaN equals NaN in DuckDB, and `0.0` differs from `-0.0`, as `1 / -0.0`
/// is `-inf`. Its field is private, so every constant is built by [`Constant::new`].
#[derive(Clone)]
pub struct Constant {
    /// The value; never `None`.
    value: Scalar,
}

impl Constant {
    /// Creates a constant.
    ///
    /// A Rust [`Decimal`] is always finite, so Python's check for a decimal NaN or infinity has nothing to refuse, and
    /// the other types that Python refuses (`bool`, `datetime.datetime`, a subclass of `str`) are no [`Scalar`].
    ///
    /// # Panics
    ///
    /// For `None` (Python: `TypeError`): SQL's NULL is [`Value::Null`], so that `= NULL` is not written by mistake.
    pub fn new(value: impl Into<Scalar>) -> Constant {
        let value: Scalar = value.into();
        assert!(
            !matches!(value, Scalar::None),
            "a constant cannot be of type NoneType"
        );
        Constant { value }
    }

    /// Returns the value of the constant.
    pub fn value(&self) -> &Scalar {
        &self.value
    }

    /// Returns whether the constant is a float infinity or NaN.
    pub fn is_not_finite(&self) -> bool {
        matches!(self.value, Scalar::Float(number) if !number.is_finite())
    }

    /// Returns the value with a decimal at as few digits after the point as possible, so that the decimals that
    /// Python's `==` finds equal, e.g. `1.0` and `1.00`, have equal representations.
    fn canonical(&self) -> Scalar {
        match &self.value {
            Scalar::Decimal(number) => Scalar::Decimal(number.normalized()),
            other => other.clone(),
        }
    }
}

impl PartialEq for Constant {
    /// Equal if of the same type and value, see [`Constant`].
    fn eq(&self, other: &Self) -> bool {
        self.canonical() == other.canonical()
    }
}

impl Eq for Constant {}

impl Hash for Constant {
    /// Consistent with `==`: the decimals `1.0` and `1.00` hash alike, as do all NaNs.
    fn hash<H: Hasher>(&self, state: &mut H) {
        self.canonical().hash(state);
    }
}

impl fmt::Display for Constant {
    /// The constant as an SQL literal (Python: `__str__`): a string in single quotes with each `'` doubled, a date as
    /// `DATE '1994-01-01'`, a float infinity or NaN as `'inf'::DOUBLE`, any other number as Python's `str` writes it.
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match &self.value {
            Scalar::Str(text) => write!(f, "'{}'", text.replace('\'', "''")),
            Scalar::Date(date) => write!(f, "DATE '{date}'"),
            Scalar::Float(number) if !number.is_finite() => {
                write!(f, "'{}'::DOUBLE", python_float_text(*number))
            }
            other => write!(f, "{other}"),
        }
    }
}

impl fmt::Debug for Constant {
    /// E.g. `Constant(10)`, `Constant("a")`, `Constant(Decimal("9.50"))` or `Constant(datetime.date(1994, 1, 1))`
    /// (Python: `__repr__`, which writes strings in single quotes, e.g. `Constant('a')`).
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match &self.value {
            Scalar::Str(text) => write!(f, "Constant({text:?})"),
            Scalar::Decimal(number) => write!(f, "Constant(Decimal(\"{number}\"))"),
            Scalar::Date(date) => write!(
                f,
                "Constant(datetime.date({}, {}, {}))",
                date.year(),
                date.month(),
                date.day()
            ),
            other => write!(f, "Constant({other})"),
        }
    }
}

/// Refuses a part of a qualified column that does not match `[a-z_][a-z0-9_]*` (Python: `check_name` of
/// `system/catalog/schema.py`); `kind` says what the name names, for the message.
///
/// # Panics
///
/// If the name does not match (Python: `ValueError`).
fn check_name(kind: &str, name: &str) {
    let mut characters = name.chars();
    let valid: bool = characters
        .next()
        .is_some_and(|first| first.is_ascii_lowercase() || first == '_')
        && characters.all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '_');
    assert!(
        valid,
        "{kind} name {name:?} does not match [a-z_][a-z0-9_]*"
    );
}

/// A column of one relation of a query, e.g. `n1.name`: the column `name` of the relation named `n1`.
///
/// Its name is `relation.column`; a row of a join holds the column under this name, so two relations with a column of
/// the same name, as in a self-join, keep both values apart. Evaluating works as for a [`Value::Column`] of that name,
/// but the two differ as expressions. Its fields are private, so every qualified column passes the checks of
/// [`Value::qualified_column`].
#[derive(Clone, PartialEq, Eq, Hash)]
pub struct QualifiedColumn {
    /// The name of the relation in the query, e.g. `n1`.
    relation: String,
    /// The name of the column in the schema of the relation, e.g. `name`.
    column: String,
    /// The name of the column in a row, `relation.column`.
    name: String,
}

impl QualifiedColumn {
    /// Returns the name of the relation in the query, e.g. `n1`.
    pub fn relation(&self) -> &str {
        &self.relation
    }

    /// Returns the name of the column in the schema of the relation, e.g. `name`.
    pub fn column(&self) -> &str {
        &self.column
    }

    /// Returns the name of the column in a row, e.g. `n1.name`.
    pub fn name(&self) -> &str {
        &self.name
    }
}

/// The aggregate functions of SQL that a grouping computes (Python: the `Literal` type `AggregateFunction`, whose
/// values Python checks at run time and Rust by the type).
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum AggregateFunction {
    /// `count`
    Count,
    /// `sum`
    Sum,
    /// `min`
    Min,
    /// `max`
    Max,
    /// `avg`
    Avg,
}

impl AggregateFunction {
    /// Returns the name of the function in SQL, e.g. `sum`.
    pub fn name(self) -> &'static str {
        match self {
            AggregateFunction::Count => "count",
            AggregateFunction::Sum => "sum",
            AggregateFunction::Min => "min",
            AggregateFunction::Max => "max",
            AggregateFunction::Avg => "avg",
        }
    }
}

impl fmt::Display for AggregateFunction {
    /// The name of the function in SQL, e.g. `sum`.
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}", self.name())
    }
}

/// A call of an aggregate function in a query, e.g. `sum(o.total * 2)` or `count(*)`.
///
/// A query graph names the aggregates of its outputs and of HAVING by these calls. The grouping of a plan computes
/// each call into a column named by the call's text (its `Display`); above the grouping the call is that column:
/// [`Value::evaluate`] reads it from the row, so arithmetic and comparisons over aggregates work as over any column.
/// [`Value::children`] gives the argument, so a walk over an expression finds the columns the argument reads;
/// [`Value::columns`] gives the one column the call reads above the grouping. A call with DISTINCT, e.g.
/// `count(DISTINCT x)` or `sum(DISTINCT x)`, aggregates the different values of `x` only. Its fields are private, so
/// every call passes the checks of [`AggregateCall::new`].
#[derive(Clone, PartialEq, Eq, Hash)]
pub struct AggregateCall {
    /// The aggregate function.
    function: AggregateFunction,
    /// The value aggregated; `None` for `count(*)`.
    argument: Option<Box<Value>>,
    /// Whether the call aggregates different values only.
    distinct: bool,
    /// The text of the call, the name of its column above the grouping, e.g. `sum(o.total)`.
    name: String,
}

impl AggregateCall {
    /// Creates a call of an aggregate function: `argument` is the value aggregated, e.g.
    /// `QualifiedColumn('o', 'total')`, `None` for `count(*)`; `distinct` tells whether the call aggregates different
    /// values only, e.g. `sum(DISTINCT x)`.
    ///
    /// # Panics
    ///
    /// For a missing argument of any function but `count`, an argument that holds an aggregate, as DuckDB does not
    /// nest aggregates, or `distinct` for `count(*)` (Python: `ValueError`).
    pub fn new(
        function: AggregateFunction,
        argument: Option<Value>,
        distinct: bool,
    ) -> AggregateCall {
        assert!(
            argument.is_some() || function == AggregateFunction::Count,
            "{function} needs an argument"
        );
        if let Some(argument) = &argument {
            assert!(
                !holds_aggregate(Expression::Value(argument)),
                "aggregate function calls cannot be nested: {function}({argument})"
            );
        }
        assert!(
            !(distinct && argument.is_none()),
            "count(*) counts rows, not distinct values"
        );
        let mut call: AggregateCall = AggregateCall {
            function,
            argument: argument.map(Box::new),
            distinct,
            name: String::new(),
        };
        call.name = call.to_string();
        call
    }

    /// Creates a call as [`AggregateCall::new`] does, whose column above the grouping is `name` instead of the call's
    /// text: the reader of the plan JSON takes the column that Python wrote, so that the call reads it also where
    /// Rust's text of a constant differs from Python's (Python's reader checks instead that the column is the text).
    ///
    /// # Panics
    ///
    /// As [`AggregateCall::new`].
    pub fn with_name(
        function: AggregateFunction,
        argument: Option<Value>,
        distinct: bool,
        name: &str,
    ) -> AggregateCall {
        let mut call: AggregateCall = AggregateCall::new(function, argument, distinct);
        call.name = name.to_string();
        call
    }

    /// Returns the aggregate function.
    pub fn function(&self) -> AggregateFunction {
        self.function
    }

    /// Returns the value aggregated; `None` for `count(*)`.
    pub fn argument(&self) -> Option<&Value> {
        self.argument.as_deref()
    }

    /// Returns whether the call aggregates different values only.
    pub fn distinct(&self) -> bool {
        self.distinct
    }

    /// Returns the name of the column of the call above the grouping, its text, e.g. `sum(o.total)`.
    pub fn name(&self) -> &str {
        &self.name
    }
}

impl fmt::Display for AggregateCall {
    /// The call in SQL, e.g. `sum(o.total * 2)`, `count(*)` or `count(DISTINCT o.id)`.
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let distinct: &str = if self.distinct { "DISTINCT " } else { "" };
        match &self.argument {
            None => write!(f, "{}({distinct}*)", self.function),
            Some(argument) => write!(f, "{}({distinct}{argument})", self.function),
        }
    }
}

impl fmt::Debug for AggregateCall {
    /// E.g. `AggregateCall("sum", QualifiedColumn("o", "total"))`, with `distinct=True` if set (Python: `__repr__`,
    /// with single quotes).
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "AggregateCall({:?}, ", self.function.name())?;
        match &self.argument {
            None => write!(f, "None")?,
            Some(argument) => write!(f, "{argument:?}")?,
        }
        if self.distinct {
            write!(f, ", distinct=True")?;
        }
        write!(f, ")")
    }
}

/// `CASE WHEN p1 THEN v1 WHEN p2 THEN v2 … ELSE d END`: the result of the first branch whose condition is true.
///
/// Without a true condition the value is the default, or `None` (SQL's NULL) without one. Only the chosen result is
/// evaluated, as in DuckDB. A condition that is UNKNOWN, e.g. a comparison with `None`, is not true, so it does not
/// choose its branch, as DuckDB's NULL does not. The results are taken as they are: the SQL translation gives them one
/// type, as DuckDB does, before it builds a `Case`. Its fields are private, so every CASE has at least one branch.
#[derive(Clone, PartialEq, Eq, Hash)]
pub struct Case {
    /// The pairs of a condition and its result, in the order they are tried; at least one.
    branches: Vec<(Predicate, Value)>,
    /// The result if no condition is true (ELSE); `None` for none.
    default: Option<Box<Value>>,
}

impl Case {
    /// Creates a CASE expression from its branches, the pairs of a condition and its result in the order they are
    /// tried, and its default (ELSE), `None` for none.
    ///
    /// A condition that is no predicate, or a result that is no value, does not compile (Python: `TypeError`).
    ///
    /// # Panics
    ///
    /// Without a branch (Python: `ValueError`).
    pub fn new(branches: Vec<(Predicate, Value)>, default: Option<Value>) -> Case {
        assert!(!branches.is_empty(), "CASE needs at least one WHEN");
        Case {
            branches,
            default: default.map(Box::new),
        }
    }

    /// Returns the branches: the pairs of a condition and its result, in order.
    pub fn branches(&self) -> &[(Predicate, Value)] {
        &self.branches
    }

    /// Returns the default (ELSE); `None` for none.
    pub fn default(&self) -> Option<&Value> {
        self.default.as_deref()
    }

    /// Returns the results of the branches and the default, if there is one, in order, the default last.
    pub fn results(&self) -> Vec<&Value> {
        self.branches
            .iter()
            .map(|(_, result)| result)
            .chain(self.default.as_deref())
            .collect()
    }

    /// Evaluates the conditions up to the first true one and its result; the default, or `None`, if none is true.
    ///
    /// # Errors
    ///
    /// As [`Value::evaluate`] and [`Predicate::evaluate`].
    fn evaluate(&self, row: &Tuple) -> Result<Scalar, QueryError> {
        for (condition, result) in &self.branches {
            if condition.evaluate(row)? {
                return result.evaluate(row);
            }
        }
        match &self.default {
            None => Ok(Scalar::None),
            Some(default) => default.evaluate(row),
        }
    }
}

impl fmt::Display for Case {
    /// The expression in SQL, e.g. `CASE WHEN p.type LIKE 'PROMO%' THEN l.price ELSE 0 END`.
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "CASE")?;
        for (condition, result) in &self.branches {
            write!(f, " WHEN {condition} THEN {result}")?;
        }
        if let Some(default) = &self.default {
            write!(f, " ELSE {default}")?;
        }
        write!(f, " END")
    }
}

impl fmt::Debug for Case {
    /// E.g. `Case([(Gt(Column("a"), Constant(1)), Constant(1))], Constant(0))`, `None` without a default (Python:
    /// `__repr__`, with single quotes).
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "Case([")?;
        for (i, (condition, result)) in self.branches.iter().enumerate() {
            if i > 0 {
                write!(f, ", ")?;
            }
            write!(f, "({condition:?}, {result:?})")?;
        }
        write!(f, "], ")?;
        match &self.default {
            None => write!(f, "None)"),
            Some(default) => write!(f, "{default:?})"),
        }
    }
}

/// The type of a constant argument of a string function: a string or an integer.
#[derive(Clone, Copy, PartialEq, Eq)]
enum ArgumentKind {
    /// A string (Python: `str`).
    Str,
    /// An integer (Python: `int`).
    Int,
}

/// Checks an argument of a string function (Python: `_as_argument`); `function` is the name of the function, for the
/// message.
///
/// # Panics
///
/// For a constant that is not of the kind, e.g. a decimal where an integer is needed (Python: `TypeError`).
fn as_argument(argument: Value, kind: ArgumentKind, function: &str) -> Value {
    if let Value::Constant(constant) = &argument {
        let fits: bool = match kind {
            ArgumentKind::Str => matches!(constant.value, Scalar::Str(_)),
            ArgumentKind::Int => matches!(constant.value, Scalar::Int(_)),
        };
        let name: &str = if kind == ArgumentKind::Str {
            "str"
        } else {
            "int"
        };
        assert!(fits, "{function} needs a {name}, not {argument:?}");
    }
    argument
}

/// Checks an operand of arithmetic (Python: `_as_number`): a value expression, a plain number having become a
/// constant.
///
/// # Panics
///
/// For a constant that is no number, e.g. a string or a date (Python: `TypeError`).
fn as_number(operand: Value) -> Value {
    if let Value::Constant(constant) = &operand {
        assert!(
            matches!(
                constant.value,
                Scalar::Int(_) | Scalar::Float(_) | Scalar::Decimal(_)
            ),
            "{operand:?} cannot be an operand of arithmetic"
        );
    }
    operand
}

/// The one operand of `-`, `extract(year FROM …)`, `upper`, `lower` or `char_length`. Its field is private, so the
/// operand has passed the checks of the building function, e.g. [`Value::neg`].
#[derive(Clone, PartialEq, Eq, Hash)]
pub struct Operand {
    /// The operand.
    operand: Box<Value>,
}

impl Operand {
    /// Returns the operand.
    pub fn operand(&self) -> &Value {
        &self.operand
    }
}

/// The two operands of `+`, `-`, `*`, `/` or `||`. Its fields are private, so the operands have passed the checks
/// of the building function, e.g. [`Value::add`].
#[derive(Clone, PartialEq, Eq, Hash)]
pub struct Operands {
    /// The left operand.
    left: Box<Value>,
    /// The right operand.
    right: Box<Value>,
}

impl Operands {
    /// Returns the left operand.
    pub fn left(&self) -> &Value {
        &self.left
    }

    /// Returns the right operand.
    pub fn right(&self) -> &Value {
        &self.right
    }
}

/// The arguments of `substring(operand FROM start [FOR length])`. Its fields are private, so the arguments have
/// passed the checks of [`Value::substring`] or [`Value::substring_for`].
#[derive(Clone, PartialEq, Eq, Hash)]
pub struct Substring {
    /// The string.
    operand: Box<Value>,
    /// The start: 1 is the first code point, -1 the last, 0 just before the first.
    start: Box<Value>,
    /// The number of code points; `None` for all up to the end (no `FOR`).
    length: Option<Box<Value>>,
}

impl Substring {
    /// Returns the string.
    pub fn operand(&self) -> &Value {
        &self.operand
    }

    /// Returns the start.
    pub fn start(&self) -> &Value {
        &self.start
    }

    /// Returns the number of code points; `None` for all up to the end.
    pub fn length(&self) -> Option<&Value> {
        self.length.as_deref()
    }
}

/// The arguments of `trim(side characters FROM operand)`. Its fields are private, so the arguments have passed the
/// checks of [`Value::trim`], [`Value::ltrim`] or [`Value::rtrim`].
#[derive(Clone, PartialEq, Eq, Hash)]
pub struct TrimArguments {
    /// The string to trim.
    operand: Box<Value>,
    /// The code points to remove.
    characters: Box<Value>,
}

impl TrimArguments {
    /// Returns the string to trim.
    pub fn operand(&self) -> &Value {
        &self.operand
    }

    /// Returns the code points to remove.
    pub fn characters(&self) -> &Value {
        &self.characters
    }
}

/// The arguments of `position(needle IN haystack)`. Its fields are private, so the arguments have passed the checks
/// of [`Value::position`].
#[derive(Clone, PartialEq, Eq, Hash)]
pub struct Position {
    /// The string to find.
    needle: Box<Value>,
    /// The string to search.
    haystack: Box<Value>,
}

impl Position {
    /// Returns the string to find.
    pub fn needle(&self) -> &Value {
        &self.needle
    }

    /// Returns the string to search.
    pub fn haystack(&self) -> &Value {
        &self.haystack
    }
}

/// An expression that gives a single value: a column, a constant, arithmetic over values, a string function, an
/// aggregate call or a CASE (Python: the subclasses of `Value`).
///
/// Build it with the functions of this enum, e.g. [`Value::add`], which check their input as Python's constructors
/// do; a plain value given as an operand, e.g. `10`, `2.5`, `"R"`, a [`Decimal`] or a [`Date`], becomes a
/// [`Constant`]. Every variant with such checks holds a payload with private fields, so it can only be built by its
/// function. Two values are equal if they are of the same kind with equal parts, and equal values hash alike, so
/// values can be kept in sets.
#[derive(Clone, PartialEq, Eq, Hash)]
pub enum Value {
    /// The value of a column of the row (Python: `Column`).
    Column(String),
    /// The value of a column of one relation of a query, e.g. `n1.name` (Python: `QualifiedColumn`).
    QualifiedColumn(QualifiedColumn),
    /// A constant value (Python: `Constant`).
    Constant(Constant),
    /// SQL's NULL, e.g. the value of a scalar subquery that gives no row (Python: `Null`). Arithmetic over it gives
    /// `None`, and a comparison with it is UNKNOWN. Every NULL equals every other, as an expression.
    Null,
    /// `left + right` (Python: `Add`).
    Add(Operands),
    /// `left - right` (Python: `Sub`).
    Sub(Operands),
    /// `left * right` (Python: `Mul`).
    Mul(Operands),
    /// `left / right`, always a float, as DuckDB's `/` gives a DOUBLE; `x / 0` is an infinity or NaN (Python: `Div`).
    Div(Operands),
    /// `-operand` (Python: `Neg`).
    Neg(Operand),
    /// `extract(year FROM operand)`: the year of a date, an integer, as DuckDB's BIGINT; `None` for `None` (Python:
    /// `ExtractYear`).
    ExtractYear(Operand),
    /// `upper(operand)`: each code point in upper case, see [`strings::upper`] (Python: `Upper`).
    Upper(Operand),
    /// `lower(operand)`: each code point in lower case, see [`strings::lower`] (Python: `Lower`).
    Lower(Operand),
    /// `char_length(operand)`: the number of code points, an integer, as DuckDB's `length` (Python: `CharLength`).
    CharLength(Operand),
    /// `substring(operand FROM start [FOR length])`, see [`strings::substring_for`]; no length for all up to the end
    /// (Python: `Substring`).
    Substring(Substring),
    /// `trim(BOTH characters FROM operand)`: removes the characters at both ends (Python: `Trim`).
    Trim(TrimArguments),
    /// `trim(LEADING characters FROM operand)`: removes the characters at the start (Python: `LTrim`).
    LTrim(TrimArguments),
    /// `trim(TRAILING characters FROM operand)`: removes the characters at the end (Python: `RTrim`).
    RTrim(TrimArguments),
    /// `position(needle IN haystack)`: where the needle first occurs, an integer counted from 1, 0 if nowhere, see
    /// [`strings::position`] (Python: `Position`).
    Position(Position),
    /// `left || right`: the two strings one after the other, `None` if one is `None`, see [`strings::concat`]
    /// (Python: `Concat`).
    Concat(Operands),
    /// A call of an aggregate function, read as the column of the aggregate (Python: `AggregateCall`).
    AggregateCall(AggregateCall),
    /// `CASE WHEN … THEN … ELSE … END` (Python: `Case`).
    Case(Case),
}

impl Value {
    /// Returns a reference to the column `name` (Python: `Column(name)`); Python's check that the name is exactly a
    /// `str` is done by the type of the parameter.
    pub fn column(name: &str) -> Value {
        Value::Column(name.to_string())
    }

    /// Returns a reference to the column `column` of the relation named `relation` in the query, e.g. `n1.name`
    /// (Python: `QualifiedColumn(relation, column)`).
    ///
    /// # Panics
    ///
    /// If a part does not match `[a-z_][a-z0-9_]*`, so neither part contains a dot (Python: `ValueError`).
    pub fn qualified_column(relation: &str, column: &str) -> Value {
        check_name("relation", relation);
        check_name("column", column);
        Value::QualifiedColumn(QualifiedColumn {
            relation: relation.to_string(),
            column: column.to_string(),
            name: format!("{relation}.{column}"),
        })
    }

    /// Returns the constant `value` (Python: `Constant(value)`).
    ///
    /// # Panics
    ///
    /// As [`Constant::new`].
    pub fn constant(value: impl Into<Scalar>) -> Value {
        Value::Constant(Constant::new(value))
    }

    /// Returns `left + right` (Python: `Add(left, right)`); a plain number becomes a constant.
    ///
    /// # Panics
    ///
    /// If an operand is a constant that is no number, e.g. a string (Python: `TypeError`).
    pub fn add(left: impl Into<Value>, right: impl Into<Value>) -> Value {
        Value::Add(numbers(left, right))
    }

    /// Returns `left - right` (Python: `Sub(left, right)`), see [`Value::add`].
    ///
    /// # Panics
    ///
    /// As [`Value::add`].
    pub fn sub(left: impl Into<Value>, right: impl Into<Value>) -> Value {
        Value::Sub(numbers(left, right))
    }

    /// Returns `left * right` (Python: `Mul(left, right)`), see [`Value::add`].
    ///
    /// # Panics
    ///
    /// As [`Value::add`].
    pub fn mul(left: impl Into<Value>, right: impl Into<Value>) -> Value {
        Value::Mul(numbers(left, right))
    }

    /// Returns `left / right` (Python: `Div(left, right)`), see [`Value::add`].
    ///
    /// # Panics
    ///
    /// As [`Value::add`].
    pub fn div(left: impl Into<Value>, right: impl Into<Value>) -> Value {
        Value::Div(numbers(left, right))
    }

    /// Returns `-operand` (Python: `Neg(operand)`), see [`Value::add`].
    ///
    /// # Panics
    ///
    /// As [`Value::add`].
    pub fn neg(operand: impl Into<Value>) -> Value {
        Value::Neg(Operand {
            operand: Box::new(as_number(operand.into())),
        })
    }

    /// Returns the year of a date (Python: `ExtractYear(operand)`), e.g. of
    /// `Value::qualified_column("o", "order_date")`.
    ///
    /// # Panics
    ///
    /// If the operand is a constant that is no date (Python: `TypeError`).
    pub fn extract_year(operand: Value) -> Value {
        if let Value::Constant(constant) = &operand {
            assert!(
                matches!(constant.value, Scalar::Date(_)),
                "extract(year FROM …) needs a date, not {operand:?}"
            );
        }
        Value::ExtractYear(Operand {
            operand: Box::new(operand),
        })
    }

    /// Returns `upper(operand)` (Python: `Upper(operand)`); a plain string becomes a constant.
    ///
    /// # Panics
    ///
    /// If the operand is a constant that is no string (Python: `TypeError`).
    pub fn upper(operand: impl Into<Value>) -> Value {
        Value::Upper(string_operand(operand, "upper"))
    }

    /// Returns `lower(operand)` (Python: `Lower(operand)`), see [`Value::upper`].
    ///
    /// # Panics
    ///
    /// As [`Value::upper`].
    pub fn lower(operand: impl Into<Value>) -> Value {
        Value::Lower(string_operand(operand, "lower"))
    }

    /// Returns `char_length(operand)` (Python: `CharLength(operand)`), see [`Value::upper`].
    ///
    /// # Panics
    ///
    /// As [`Value::upper`].
    pub fn char_length(operand: impl Into<Value>) -> Value {
        Value::CharLength(string_operand(operand, "char_length"))
    }

    /// Returns `substring(operand FROM start)` (Python: `Substring(operand, start)`): 1 is the first code point, -1
    /// the last, 0 just before the first; a plain string or integer becomes a constant.
    ///
    /// # Panics
    ///
    /// If the operand is a constant that is no string or the start a constant that is no integer (Python:
    /// `TypeError`).
    pub fn substring(operand: impl Into<Value>, start: impl Into<Value>) -> Value {
        Value::Substring(Substring {
            operand: Box::new(as_argument(operand.into(), ArgumentKind::Str, "substring")),
            start: Box::new(as_argument(start.into(), ArgumentKind::Int, "substring")),
            length: None,
        })
    }

    /// Returns `substring(operand FROM start FOR length)` (Python: `Substring(operand, start, length)`), see
    /// [`Value::substring`]; `length` is the number of code points.
    ///
    /// # Panics
    ///
    /// As [`Value::substring`], and if the length is a constant that is no integer.
    pub fn substring_for(
        operand: impl Into<Value>,
        start: impl Into<Value>,
        length: impl Into<Value>,
    ) -> Value {
        Value::Substring(Substring {
            operand: Box::new(as_argument(operand.into(), ArgumentKind::Str, "substring")),
            start: Box::new(as_argument(start.into(), ArgumentKind::Int, "substring")),
            length: Some(Box::new(as_argument(
                length.into(),
                ArgumentKind::Int,
                "substring",
            ))),
        })
    }

    /// Returns `trim(BOTH characters FROM operand)` (Python: `Trim(operand, characters)`): `characters` are the code
    /// points to remove, `" "` for SQL's default (Python's default argument); a plain string becomes a constant.
    ///
    /// # Panics
    ///
    /// If an argument is a constant that is no string (Python: `TypeError`).
    pub fn trim(operand: impl Into<Value>, characters: impl Into<Value>) -> Value {
        Value::Trim(trim_arguments(operand, characters))
    }

    /// Returns `trim(LEADING characters FROM operand)` (Python: `LTrim(operand, characters)`), see [`Value::trim`].
    ///
    /// # Panics
    ///
    /// As [`Value::trim`].
    pub fn ltrim(operand: impl Into<Value>, characters: impl Into<Value>) -> Value {
        Value::LTrim(trim_arguments(operand, characters))
    }

    /// Returns `trim(TRAILING characters FROM operand)` (Python: `RTrim(operand, characters)`), see [`Value::trim`].
    ///
    /// # Panics
    ///
    /// As [`Value::trim`].
    pub fn rtrim(operand: impl Into<Value>, characters: impl Into<Value>) -> Value {
        Value::RTrim(trim_arguments(operand, characters))
    }

    /// Returns `position(needle IN haystack)` (Python: `Position(needle, haystack)`); a plain string becomes a
    /// constant.
    ///
    /// # Panics
    ///
    /// If an argument is a constant that is no string (Python: `TypeError`).
    pub fn position(needle: impl Into<Value>, haystack: impl Into<Value>) -> Value {
        Value::Position(Position {
            needle: Box::new(as_argument(needle.into(), ArgumentKind::Str, "position")),
            haystack: Box::new(as_argument(haystack.into(), ArgumentKind::Str, "position")),
        })
    }

    /// Returns `left || right` (Python: `Concat(left, right)`); a plain string becomes a constant.
    ///
    /// # Panics
    ///
    /// If an argument is a constant that is no string (Python: `TypeError`).
    pub fn concat(left: impl Into<Value>, right: impl Into<Value>) -> Value {
        Value::Concat(Operands {
            left: Box::new(as_argument(left.into(), ArgumentKind::Str, "||")),
            right: Box::new(as_argument(right.into(), ArgumentKind::Str, "||")),
        })
    }

    /// Returns a call of an aggregate function (Python: `AggregateCall(function, argument, distinct)`), see
    /// [`AggregateCall::new`].
    ///
    /// # Panics
    ///
    /// As [`AggregateCall::new`].
    pub fn aggregate_call(
        function: AggregateFunction,
        argument: Option<Value>,
        distinct: bool,
    ) -> Value {
        Value::AggregateCall(AggregateCall::new(function, argument, distinct))
    }

    /// Returns a CASE expression (Python: `Case(branches, default)`), see [`Case::new`].
    ///
    /// # Panics
    ///
    /// As [`Case::new`].
    pub fn case(branches: Vec<(Predicate, Value)>, default: Option<Value>) -> Value {
        Value::Case(Case::new(branches, default))
    }

    /// Evaluates this value on a row (Python: `evaluate`): the value of a column, a constant, or the value that the
    /// arithmetic, the string function, the aggregate's column or the CASE gives.
    ///
    /// Arithmetic computes with DuckDB's types (see [`arithmetic`]): an operand `None` (NULL) gives `None`. A string
    /// function computes as DuckDB (see [`strings`]): a `None` argument gives `None`.
    ///
    /// # Errors
    ///
    /// For a computation DuckDB refuses (Python: `ValueError`): a decimal result of more than 38 digits, an integer
    /// beyond 128 bits, a substring whose start or length lies outside DuckDB's range, and the errors of a LIKE in a
    /// CASE condition.
    ///
    /// # Panics
    ///
    /// For a column the row does not have (Python: `KeyError`), for an operand of a wrong type, e.g. a string in
    /// arithmetic or a number in a string function (Python: `TypeError`), and for a value of `extract(year FROM …)`
    /// that is no date and not `None` (Python: `AttributeError`, as the value has no `year`).
    pub fn evaluate(&self, row: &Tuple) -> Result<Scalar, QueryError> {
        Ok(match self {
            Value::Column(name) => column_value(row, name).clone(),
            Value::QualifiedColumn(column) => column_value(row, &column.name).clone(),
            Value::Constant(constant) => constant.value.clone(),
            Value::Null => Scalar::None,
            Value::Add(operands) => arithmetic::add(
                &operands.left.evaluate(row)?,
                &operands.right.evaluate(row)?,
            )?,
            Value::Sub(operands) => arithmetic::sub(
                &operands.left.evaluate(row)?,
                &operands.right.evaluate(row)?,
            )?,
            Value::Mul(operands) => arithmetic::mul(
                &operands.left.evaluate(row)?,
                &operands.right.evaluate(row)?,
            )?,
            Value::Div(operands) => arithmetic::div(
                &operands.left.evaluate(row)?,
                &operands.right.evaluate(row)?,
            )?,
            Value::Neg(operand) => arithmetic::neg(&operand.operand.evaluate(row)?)?,
            Value::ExtractYear(operand) => match operand.operand.evaluate(row)? {
                Scalar::None => Scalar::None,
                Scalar::Date(date) => Scalar::Int(i128::from(date.year())),
                other => panic!("extract(year FROM …) needs a date, not {other:?}"),
            },
            Value::Upper(operand) => strings::upper(&operand.operand.evaluate(row)?),
            Value::Lower(operand) => strings::lower(&operand.operand.evaluate(row)?),
            Value::CharLength(operand) => strings::char_length(&operand.operand.evaluate(row)?),
            Value::Substring(substring) => {
                let operand: Scalar = substring.operand.evaluate(row)?;
                let start: Scalar = substring.start.evaluate(row)?;
                match &substring.length {
                    None => strings::substring(&operand, &start)?,
                    Some(length) => {
                        strings::substring_for(&operand, &start, &length.evaluate(row)?)?
                    }
                }
            }
            Value::Trim(arguments) => strings::trim(
                &arguments.operand.evaluate(row)?,
                &arguments.characters.evaluate(row)?,
            ),
            Value::LTrim(arguments) => strings::ltrim(
                &arguments.operand.evaluate(row)?,
                &arguments.characters.evaluate(row)?,
            ),
            Value::RTrim(arguments) => strings::rtrim(
                &arguments.operand.evaluate(row)?,
                &arguments.characters.evaluate(row)?,
            ),
            Value::Position(position) => strings::position(
                &position.needle.evaluate(row)?,
                &position.haystack.evaluate(row)?,
            ),
            Value::Concat(operands) => strings::concat(
                &operands.left.evaluate(row)?,
                &operands.right.evaluate(row)?,
            ),
            // the column of the aggregate, which the grouping computed:
            Value::AggregateCall(call) => column_value(row, &call.name).clone(),
            Value::Case(case) => case.evaluate(row)?,
        })
    }

    /// Returns the direct sub-expressions of this value, left to right (Python: `children`): none for a column, a
    /// constant or NULL; the length of a substring last, if there is one; the argument of an aggregate call, none for
    /// `count(*)`; each condition of a CASE before its result, the default last.
    pub fn children(&self) -> Vec<Expression<'_>> {
        match self {
            Value::Column(_) | Value::QualifiedColumn(_) | Value::Constant(_) | Value::Null => {
                Vec::new()
            }
            Value::Neg(operand)
            | Value::ExtractYear(operand)
            | Value::Upper(operand)
            | Value::Lower(operand)
            | Value::CharLength(operand) => vec![Expression::Value(&operand.operand)],
            Value::Add(operands)
            | Value::Sub(operands)
            | Value::Mul(operands)
            | Value::Div(operands)
            | Value::Concat(operands) => vec![
                Expression::Value(&operands.left),
                Expression::Value(&operands.right),
            ],
            Value::Trim(arguments) | Value::LTrim(arguments) | Value::RTrim(arguments) => vec![
                Expression::Value(&arguments.operand),
                Expression::Value(&arguments.characters),
            ],
            Value::Position(position) => vec![
                Expression::Value(&position.needle),
                Expression::Value(&position.haystack),
            ],
            Value::Substring(substring) => [Some(&substring.operand), Some(&substring.start)]
                .into_iter()
                .chain([substring.length.as_ref()])
                .flatten()
                .map(|part| Expression::Value(part))
                .collect(),
            Value::AggregateCall(call) => {
                call.argument().map(Expression::Value).into_iter().collect()
            }
            Value::Case(case) => case
                .branches
                .iter()
                .flat_map(|(condition, result)| {
                    [Expression::Predicate(condition), Expression::Value(result)]
                })
                .chain(case.default.as_deref().map(Expression::Value))
                .collect(),
        }
    }

    /// Returns the names of the columns this value reads (Python: `columns`): the name of a column; for an aggregate
    /// call the column of the aggregate, not the columns of its argument; else those of the children.
    pub fn columns(&self) -> BTreeSet<String> {
        match self {
            Value::Column(name) => BTreeSet::from([name.clone()]),
            Value::QualifiedColumn(column) => BTreeSet::from([column.name.clone()]),
            Value::AggregateCall(call) => BTreeSet::from([call.name.clone()]),
            _ => columns_of(&self.children()),
        }
    }

    /// Returns whether this value is arithmetic (Python: an instance of `_Arithmetic`).
    fn is_arithmetic(&self) -> bool {
        matches!(
            self,
            Value::Add(_) | Value::Sub(_) | Value::Mul(_) | Value::Div(_) | Value::Neg(_)
        )
    }

    /// Returns the name of the Python class of this value, e.g. `Mul`, for its `Debug` text.
    fn python_class(&self) -> &'static str {
        match self {
            Value::Column(_) => "Column",
            Value::QualifiedColumn(_) => "QualifiedColumn",
            Value::Constant(_) => "Constant",
            Value::Null => "Null",
            Value::Add(_) => "Add",
            Value::Sub(_) => "Sub",
            Value::Mul(_) => "Mul",
            Value::Div(_) => "Div",
            Value::Neg(_) => "Neg",
            Value::ExtractYear(_) => "ExtractYear",
            Value::Upper(_) => "Upper",
            Value::Lower(_) => "Lower",
            Value::CharLength(_) => "CharLength",
            Value::Substring(_) => "Substring",
            Value::Trim(_) => "Trim",
            Value::LTrim(_) => "LTrim",
            Value::RTrim(_) => "RTrim",
            Value::Position(_) => "Position",
            Value::Concat(_) => "Concat",
            Value::AggregateCall(_) => "AggregateCall",
            Value::Case(_) => "Case",
        }
    }
}

/// Checks the two operands of arithmetic, see [`Value::add`].
///
/// # Panics
///
/// If an operand is a constant that is no number (Python: `TypeError`).
fn numbers(left: impl Into<Value>, right: impl Into<Value>) -> Operands {
    Operands {
        left: Box::new(as_number(left.into())),
        right: Box::new(as_number(right.into())),
    }
}

/// Checks the one operand of a string function, see [`Value::upper`]; `function` is its name, for the message.
///
/// # Panics
///
/// If the operand is a constant that is no string (Python: `TypeError`).
fn string_operand(operand: impl Into<Value>, function: &str) -> Operand {
    Operand {
        operand: Box::new(as_argument(operand.into(), ArgumentKind::Str, function)),
    }
}

/// Checks the two arguments of a trim, see [`Value::trim`].
///
/// # Panics
///
/// If an argument is a constant that is no string (Python: `TypeError`).
fn trim_arguments(operand: impl Into<Value>, characters: impl Into<Value>) -> TrimArguments {
    TrimArguments {
        operand: Box::new(as_argument(operand.into(), ArgumentKind::Str, "trim")),
        characters: Box::new(as_argument(characters.into(), ArgumentKind::Str, "trim")),
    }
}

/// Returns the union of the columns of expressions.
fn columns_of(expressions: &[Expression<'_>]) -> BTreeSet<String> {
    expressions
        .iter()
        .flat_map(|expression| expression.columns())
        .collect()
}

/// An operand of a binary arithmetic operator or of IS NULL in SQL, in parentheses if needed (Python:
/// `_sql_operand`).
///
/// Nested arithmetic is always put in parentheses, so the order of the computation never depends on SQL's
/// precedence; so is an operand that starts with `-`, so `--` (an SQL comment) never appears.
fn sql_operand(operand: &Value) -> String {
    let text: String = operand.to_string();
    if operand.is_arithmetic() || text.starts_with('-') {
        format!("({text})")
    } else {
        text
    }
}

impl fmt::Display for Value {
    /// The value in SQL (Python: `__str__`), e.g. `price * (1 - discount)`, `-(x)`, `length(c.name)`,
    /// `substring(c.phone FROM 1 FOR 2)`, `trim(LEADING ' ' FROM c.name)`, `position('a' IN c.name)`, `(a || b) || c`
    /// or `extract(year FROM o.order_date)`.
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        /// Writes `left <symbol> right` with the operands in parentheses where needed.
        fn binary(f: &mut fmt::Formatter<'_>, operands: &Operands, symbol: &str) -> fmt::Result {
            let (left, right): (String, String) =
                (sql_operand(&operands.left), sql_operand(&operands.right));
            write!(f, "{left} {symbol} {right}")
        }
        /// Writes `trim(side characters FROM operand)`.
        fn trim(f: &mut fmt::Formatter<'_>, side: &str, arguments: &TrimArguments) -> fmt::Result {
            write!(
                f,
                "trim({side} {} FROM {})",
                arguments.characters, arguments.operand
            )
        }
        match self {
            Value::Column(name) => write!(f, "{name}"),
            Value::QualifiedColumn(column) => write!(f, "{}", column.name),
            Value::Constant(constant) => write!(f, "{constant}"),
            Value::Null => write!(f, "NULL"),
            Value::Add(operands) => binary(f, operands, "+"),
            Value::Sub(operands) => binary(f, operands, "-"),
            Value::Mul(operands) => binary(f, operands, "*"),
            Value::Div(operands) => binary(f, operands, "/"),
            // the operand is always put in parentheses, so -- (an SQL comment) never appears:
            Value::Neg(operand) => write!(f, "-({})", operand.operand),
            Value::ExtractYear(operand) => write!(f, "extract(year FROM {})", operand.operand),
            Value::Upper(operand) => write!(f, "upper({})", operand.operand),
            Value::Lower(operand) => write!(f, "lower({})", operand.operand),
            // as DuckDB names the function:
            Value::CharLength(operand) => write!(f, "length({})", operand.operand),
            Value::Substring(substring) => {
                write!(
                    f,
                    "substring({} FROM {}",
                    substring.operand, substring.start
                )?;
                if let Some(length) = &substring.length {
                    write!(f, " FOR {length}")?;
                }
                write!(f, ")")
            }
            Value::Trim(arguments) => trim(f, "BOTH", arguments),
            Value::LTrim(arguments) => trim(f, "LEADING", arguments),
            Value::RTrim(arguments) => trim(f, "TRAILING", arguments),
            Value::Position(position) => {
                write!(f, "position({} IN {})", position.needle, position.haystack)
            }
            Value::Concat(operands) => {
                // a nested concatenation is put in parentheses:
                let side = |value: &Value| -> String {
                    if matches!(value, Value::Concat(_)) {
                        format!("({value})")
                    } else {
                        value.to_string()
                    }
                };
                write!(f, "{} || {}", side(&operands.left), side(&operands.right))
            }
            Value::AggregateCall(call) => write!(f, "{call}"),
            Value::Case(case) => write!(f, "{case}"),
        }
    }
}

impl fmt::Debug for Value {
    /// The Python class name with the `Debug` texts of the children (Python: `__repr__`, with single quotes), e.g.
    /// `Mul(Column("price"), Constant(2))`, `QualifiedColumn("n1", "name")` or `Null()`.
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Value::Column(name) => write!(f, "Column({name:?})"),
            Value::QualifiedColumn(column) => {
                write!(
                    f,
                    "QualifiedColumn({:?}, {:?})",
                    column.relation, column.column
                )
            }
            Value::Constant(constant) => write!(f, "{constant:?}"),
            Value::AggregateCall(call) => write!(f, "{call:?}"),
            Value::Case(case) => write!(f, "{case:?}"),
            _ => {
                write!(f, "{}(", self.python_class())?;
                write_debug_list(f, &self.children())?;
                write!(f, ")")
            }
        }
    }
}

/// Writes the `Debug` texts of expressions, separated by commas.
fn write_debug_list(f: &mut fmt::Formatter<'_>, expressions: &[Expression<'_>]) -> fmt::Result {
    for (i, expression) in expressions.iter().enumerate() {
        if i > 0 {
            write!(f, ", ")?;
        }
        write!(f, "{expression:?}")?;
    }
    Ok(())
}

// Plain values given as operands become constants (Python: `_as_value`, `_as_number`, `_as_argument`). As for
// `Scalar`, `i64` is the only integer type converted, so that an integer literal such as `10` compiles.
impl From<i64> for Value {
    /// Wraps an integer into a constant.
    fn from(value: i64) -> Self {
        Value::constant(value)
    }
}

impl From<f64> for Value {
    /// Wraps a float, which may be an infinity or NaN, into a constant.
    fn from(value: f64) -> Self {
        Value::constant(value)
    }
}

impl From<&str> for Value {
    /// Wraps a copy of a string into a constant.
    fn from(value: &str) -> Self {
        Value::constant(value)
    }
}

impl From<Decimal> for Value {
    /// Wraps a decimal into a constant.
    fn from(value: Decimal) -> Self {
        Value::constant(value)
    }
}

impl From<Date> for Value {
    /// Wraps a date into a constant.
    fn from(value: Date) -> Self {
        Value::constant(value)
    }
}

impl From<Constant> for Value {
    /// A constant as a value.
    fn from(constant: Constant) -> Self {
        Value::Constant(constant)
    }
}

/// The parts of an `AND` or an `OR` (Python: `_Connective`): one or more predicates. Its field is private, so every
/// connective is built by [`Predicate::and`] or [`Predicate::or`] and has at least one part.
#[derive(Clone, PartialEq, Eq, Hash)]
pub struct Connective {
    /// The connected predicates, at least one.
    parts: Vec<Predicate>,
}

impl Connective {
    /// Returns the connective over `parts`; `name` (`And` or `Or`) is only used for the message of the panic.
    ///
    /// # Panics
    ///
    /// If `parts` is empty (Python: `ValueError`).
    fn new(name: &str, parts: Vec<Predicate>) -> Connective {
        assert!(!parts.is_empty(), "{name} needs at least one predicate");
        Connective { parts }
    }

    /// Returns the connected predicates.
    pub fn parts(&self) -> &[Predicate] {
        &self.parts
    }

    /// Writes the parts joined by `word`, a nested `AND`/`OR` in parentheses.
    fn write_joined(&self, f: &mut fmt::Formatter<'_>, word: &str) -> fmt::Result {
        for (i, part) in self.parts.iter().enumerate() {
            if i > 0 {
                write!(f, " {word} ")?;
            }
            match part {
                Predicate::And(_) | Predicate::Or(_) => write!(f, "({part})")?,
                _ => write!(f, "{part}")?,
            }
        }
        Ok(())
    }
}

/// True if a string matches an SQL `LIKE` pattern, optionally with an escape character (`ESCAPE`) (Python: `Like`).
///
/// In the pattern, `%` matches any sequence of code points (also none, also newlines) and `_` exactly one code point;
/// every other character matches itself, case-sensitively. Without an escape character `\` is an ordinary character,
/// as in DuckDB without `ESCAPE`; with one, the character after it matches itself, also `%`, `_` and the escape
/// character. A constant pattern is translated once, when the predicate is built, into a [`LikePattern`] (Python: a
/// regular expression, see `strings.like_regex`); any other pattern, e.g. a column, is translated per row by
/// [`strings::like`]. A `None` value or pattern (NULL) makes it UNKNOWN, as DuckDB's `NULL LIKE …` and `… LIKE NULL`
/// are NULL: neither TRUE nor FALSE, so `NOT` of it keeps no row either. `NOT LIKE` is `Predicate::negate` of a LIKE.
///
/// DuckDB raises the error of a pattern that ends with its escape character only for a row whose match reaches the
/// end of the pattern, and with `ESCAPE '%'` it takes a `%` at the end of the pattern for a wildcard once the value is
/// used up; `Like` raises the error for every such pattern and treats an escaped `%` as a literal. The translation from
/// SQL refuses both cases. Its fields are private, so every LIKE passes the checks of [`Predicate::like_escape`].
#[derive(Clone)]
pub struct Like {
    /// The string to match.
    operand: Box<Value>,
    /// The pattern.
    pattern: Box<Value>,
    /// The escape character, a string constant; `None` for none.
    escape: Option<Box<Value>>,
    /// The text of the escape character, `""` for none.
    escape_text: String,
    /// The translation of a constant pattern; `None` for any other pattern (Python: `regex`).
    translated: Option<LikePattern>,
}

impl Like {
    /// Returns the string to match.
    pub fn operand(&self) -> &Value {
        &self.operand
    }

    /// Returns the pattern.
    pub fn pattern(&self) -> &Value {
        &self.pattern
    }

    /// Returns the escape character, a string constant; `None` for none.
    pub fn escape(&self) -> Option<&Value> {
        self.escape.as_deref()
    }

    /// Returns the translation of a constant pattern; `None` for any other pattern (Python: `regex`).
    pub fn translated(&self) -> Option<&LikePattern> {
        self.translated.as_ref()
    }

    /// Returns the escape character, `""` for none.
    fn escape_text(&self) -> &str {
        &self.escape_text
    }

    /// Whether the whole value matches the pattern; false if the value or the pattern is `None`.
    ///
    /// # Errors
    ///
    /// For a pattern that is no constant and ends with the escape character.
    ///
    /// # Panics
    ///
    /// For a value or a pattern that is no string and not `None` (Python: `TypeError`).
    fn evaluate(&self, row: &Tuple) -> Result<bool, QueryError> {
        let value: Scalar = self.operand.evaluate(row)?;
        match &self.translated {
            None => strings::like(&value, &self.pattern.evaluate(row)?, self.escape_text()),
            Some(pattern) => Ok(match &value {
                Scalar::None => false,
                Scalar::Str(text) => pattern.matches(text),
                other => panic!("LIKE needs a string, not {other:?}"),
            }),
        }
    }

    /// Whether a value and a pattern that are not `None` do not match.
    ///
    /// # Errors
    ///
    /// As [`Like::evaluate`].
    ///
    /// # Panics
    ///
    /// As [`Like::evaluate`].
    fn evaluate_false(&self, row: &Tuple) -> Result<bool, QueryError> {
        let value: Scalar = self.operand.evaluate(row)?;
        match &self.translated {
            None => strings::not_like(&value, &self.pattern.evaluate(row)?, self.escape_text()),
            Some(pattern) => Ok(match &value {
                Scalar::None => false,
                Scalar::Str(text) => !pattern.matches(text),
                other => panic!("LIKE needs a string, not {other:?}"),
            }),
        }
    }
}

impl PartialEq for Like {
    /// Equal if the operands, the patterns and the escapes are equal (Python: equal children).
    fn eq(&self, other: &Self) -> bool {
        self.operand == other.operand
            && self.pattern == other.pattern
            && self.escape == other.escape
    }
}

impl Eq for Like {}

impl Hash for Like {
    /// Consistent with `==`.
    fn hash<H: Hasher>(&self, state: &mut H) {
        self.operand.hash(state);
        self.pattern.hash(state);
        self.escape.hash(state);
    }
}

impl fmt::Display for Like {
    /// `… LIKE '…'`, with `ESCAPE '…'` if there is an escape.
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{} LIKE {}", self.operand, self.pattern)?;
        if let Some(escape) = &self.escape {
            write!(f, " ESCAPE {escape}")?;
        }
        Ok(())
    }
}

impl fmt::Debug for Like {
    /// E.g. `Like(Column("label"), "%xyz")`, `Like(Column("s"), Column("p"))` or `Like(Column("s"), "a!%",
    /// escape="!")` (Python: `__repr__`, with single quotes).
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "Like({:?}, ", self.operand)?;
        match self.pattern.as_ref() {
            Value::Constant(Constant {
                value: Scalar::Str(text),
            }) => write!(f, "{text:?}")?,
            other => write!(f, "{other:?}")?,
        }
        if self.escape.is_some() {
            write!(f, ", escape={:?}", self.escape_text())?;
        }
        write!(f, ")")
    }
}

/// An expression that is TRUE, FALSE or UNKNOWN for a row: SQL's three-valued logic (Python: the subclasses of
/// `Predicate`).
///
/// A comparison with NULL (`None`) is UNKNOWN, e.g. `x = NULL` for every `x`, and so is `NOT` of UNKNOWN. `AND` and
/// `OR` follow Kleene's logic: `FALSE AND UNKNOWN` is FALSE, `TRUE OR UNKNOWN` is TRUE, and `TRUE AND UNKNOWN` and
/// `FALSE OR UNKNOWN` are UNKNOWN. A filter keeps a row only if its predicate is TRUE.
///
/// The three values are told apart by two tests: [`Predicate::evaluate`] tells whether the predicate is TRUE,
/// [`Predicate::evaluate_false`] whether it is FALSE; UNKNOWN is neither. `NOT p` is TRUE where `p` is FALSE and FALSE
/// where `p` is TRUE, so `Not` swaps the two tests, and a NULL never makes `NOT p` true. A filter, the condition of a
/// CASE and the residual of a join read only `evaluate`.
///
/// Build it with the functions of this enum, e.g. [`Predicate::lt`]. Two predicates are equal if they are of the
/// same kind with equal parts, and equal predicates hash alike, so predicates can be kept in sets.
#[derive(Clone, PartialEq, Eq, Hash)]
pub enum Predicate {
    /// A comparison `left <operator> right` of two values (Python: `Eq`, `Ne`, `Lt`, `Lte`, `Gt`, `Gte`).
    Comparison(Operator, Value, Value),
    /// TRUE if all parts are TRUE, FALSE if one is FALSE, else UNKNOWN (Python: `And`).
    And(Connective),
    /// TRUE if at least one part is TRUE, FALSE if all are FALSE, else UNKNOWN (Python: `Or`).
    Or(Connective),
    /// TRUE if the part is FALSE, FALSE if it is TRUE, UNKNOWN if it is UNKNOWN (Python: `Not`).
    Not(Box<Predicate>),
    /// TRUE if the value is `None` (SQL `IS NULL`), else FALSE; never UNKNOWN (Python: `IsNull`).
    IsNull(Value),
    /// SQL's `LIKE` (Python: `Like`).
    Like(Like),
}

/// Returns the operator of the comparison that is TRUE exactly where a comparison with `operator` is FALSE, for the
/// values that are not NULL (Python: `_OPPOSITES`).
fn opposite(operator: Operator) -> Operator {
    match operator {
        Operator::Eq => Operator::Ne,
        Operator::Ne => Operator::Eq,
        Operator::Lt => Operator::Ge,
        Operator::Ge => Operator::Lt,
        Operator::Gt => Operator::Le,
        Operator::Le => Operator::Gt,
    }
}

impl Predicate {
    /// Returns the comparison `left = right` (Python: `Eq(left, right)`); a plain value becomes a constant.
    pub fn eq(left: impl Into<Value>, right: impl Into<Value>) -> Predicate {
        Predicate::Comparison(Operator::Eq, left.into(), right.into())
    }

    /// Returns the comparison `left <> right` (Python: `Ne(left, right)`), see [`Predicate::eq`].
    pub fn ne(left: impl Into<Value>, right: impl Into<Value>) -> Predicate {
        Predicate::Comparison(Operator::Ne, left.into(), right.into())
    }

    /// Returns the comparison `left < right` (Python: `Lt(left, right)`), see [`Predicate::eq`].
    pub fn lt(left: impl Into<Value>, right: impl Into<Value>) -> Predicate {
        Predicate::Comparison(Operator::Lt, left.into(), right.into())
    }

    /// Returns the comparison `left <= right` (Python: `Lte(left, right)`), see [`Predicate::eq`].
    pub fn lte(left: impl Into<Value>, right: impl Into<Value>) -> Predicate {
        Predicate::Comparison(Operator::Le, left.into(), right.into())
    }

    /// Returns the comparison `left > right` (Python: `Gt(left, right)`), see [`Predicate::eq`].
    pub fn gt(left: impl Into<Value>, right: impl Into<Value>) -> Predicate {
        Predicate::Comparison(Operator::Gt, left.into(), right.into())
    }

    /// Returns the comparison `left >= right` (Python: `Gte(left, right)`), see [`Predicate::eq`].
    pub fn gte(left: impl Into<Value>, right: impl Into<Value>) -> Predicate {
        Predicate::Comparison(Operator::Ge, left.into(), right.into())
    }

    /// Returns the conjunction of `parts` (Python: `And(*parts)`).
    ///
    /// # Panics
    ///
    /// If `parts` is empty (Python: `ValueError`).
    pub fn and(parts: Vec<Predicate>) -> Predicate {
        Predicate::And(Connective::new("And", parts))
    }

    /// Returns the disjunction of `parts` (Python: `Or(*parts)`).
    ///
    /// # Panics
    ///
    /// If `parts` is empty (Python: `ValueError`).
    pub fn or(parts: Vec<Predicate>) -> Predicate {
        Predicate::Or(Connective::new("Or", parts))
    }

    /// Returns the negation of `part` (Python: `Not(part)`).
    pub fn negate(part: Predicate) -> Predicate {
        Predicate::Not(Box::new(part))
    }

    /// Returns the test of a value for `None` (Python: `IsNull(operand)`), e.g. of a column, a CASE or an aggregate; a
    /// constant is never `None`.
    pub fn is_null(operand: Value) -> Predicate {
        Predicate::IsNull(operand)
    }

    /// Returns `operand LIKE pattern` without an escape character (Python: `Like(operand, pattern)`); a plain string
    /// becomes a constant, and a constant pattern is translated at once.
    ///
    /// # Panics
    ///
    /// If the operand or the pattern is a constant that is no string (Python: `TypeError`).
    pub fn like(operand: impl Into<Value>, pattern: impl Into<Value>) -> Predicate {
        Predicate::Like(Like::new(operand.into(), pattern.into(), None))
    }

    /// Returns `operand LIKE pattern ESCAPE escape` (Python: `Like(operand, pattern, escape)`): `escape` is the escape
    /// character, `""` for none, a string or a string constant.
    ///
    /// # Panics
    ///
    /// If the operand or the pattern is a constant that is no string, or the escape is no string constant (Python:
    /// `TypeError`); for an escape of more than one byte in UTF-8, or a constant pattern that ends with the escape
    /// character, as DuckDB (Python: `ValueError`).
    pub fn like_escape(
        operand: impl Into<Value>,
        pattern: impl Into<Value>,
        escape: impl Into<Value>,
    ) -> Predicate {
        Predicate::Like(Like::new(
            operand.into(),
            pattern.into(),
            Some(escape.into()),
        ))
    }

    /// Evaluates this predicate on a row (Python: `evaluate`): whether it is TRUE; false for UNKNOWN.
    ///
    /// A comparison compares as DuckDB, by [`arithmetic::compare`]: DuckDB casts a DECIMAL to DOUBLE when it compares
    /// it with a DOUBLE, NaN equals NaN and is larger than every other number, and a value `None` (NULL) makes the
    /// comparison UNKNOWN, so not TRUE. `And` stops at the first part that is not TRUE, `Or` at the first TRUE part,
    /// which makes it TRUE also next to an UNKNOWN one. `Not` is whether its part is FALSE.
    ///
    /// # Errors
    ///
    /// As [`Value::evaluate`], and for the pattern of a LIKE that is no constant and ends with the escape character.
    ///
    /// # Panics
    ///
    /// As [`Value::evaluate`]; for `<`, `<=`, `>` and `>=` between values that cannot be ordered, e.g. a number and a
    /// string, and for a LIKE over a value that is no string and not `None` (Python: `TypeError`).
    pub fn evaluate(&self, row: &Tuple) -> Result<bool, QueryError> {
        match self {
            Predicate::Comparison(operator, left, right) => Ok(arithmetic::compare(
                *operator,
                &left.evaluate(row)?,
                &right.evaluate(row)?,
            )),
            Predicate::And(connective) => {
                for part in &connective.parts {
                    if !part.evaluate(row)? {
                        return Ok(false);
                    }
                }
                Ok(true)
            }
            Predicate::Or(connective) => {
                for part in &connective.parts {
                    if part.evaluate(row)? {
                        return Ok(true);
                    }
                }
                Ok(false)
            }
            Predicate::Not(part) => part.evaluate_false(row),
            Predicate::IsNull(operand) => Ok(matches!(operand.evaluate(row)?, Scalar::None)),
            Predicate::Like(like) => like.evaluate(row),
        }
    }

    /// Returns whether this predicate is FALSE for a row (Python: `evaluate_false`); neither this nor
    /// [`Predicate::evaluate`] is true if it is UNKNOWN.
    ///
    /// A comparison is FALSE exactly where the opposite comparison is TRUE, e.g. `>=` for `<`, as DuckDB's order of
    /// values without NULL is total (NaN is the largest number); with a `None` both are false. `And` is FALSE if one
    /// part is FALSE, also next to an UNKNOWN one, `Or` only if every part is FALSE; `Not` is whether its part is
    /// TRUE; `IsNull` whether the value is not `None`, as IS NULL is never UNKNOWN; `Like` whether a value and a
    /// pattern that are not `None` do not match.
    ///
    /// # Errors
    ///
    /// As [`Predicate::evaluate`].
    ///
    /// # Panics
    ///
    /// As [`Predicate::evaluate`].
    pub fn evaluate_false(&self, row: &Tuple) -> Result<bool, QueryError> {
        match self {
            Predicate::Comparison(operator, left, right) => Ok(arithmetic::compare(
                opposite(*operator),
                &left.evaluate(row)?,
                &right.evaluate(row)?,
            )),
            Predicate::And(connective) => {
                for part in &connective.parts {
                    if part.evaluate_false(row)? {
                        return Ok(true);
                    }
                }
                Ok(false)
            }
            Predicate::Or(connective) => {
                for part in &connective.parts {
                    if !part.evaluate_false(row)? {
                        return Ok(false);
                    }
                }
                Ok(true)
            }
            Predicate::Not(part) => part.evaluate(row),
            Predicate::IsNull(operand) => Ok(!matches!(operand.evaluate(row)?, Scalar::None)),
            Predicate::Like(like) => like.evaluate_false(row),
        }
    }

    /// Returns the direct sub-expressions of this predicate, left to right (Python: `children`); for a LIKE the
    /// escape last, if there is one.
    pub fn children(&self) -> Vec<Expression<'_>> {
        match self {
            Predicate::Comparison(_, left, right) => {
                vec![Expression::Value(left), Expression::Value(right)]
            }
            Predicate::And(connective) | Predicate::Or(connective) => {
                connective.parts.iter().map(Expression::Predicate).collect()
            }
            Predicate::Not(part) => vec![Expression::Predicate(part)],
            Predicate::IsNull(operand) => vec![Expression::Value(operand)],
            Predicate::Like(like) => [Some(like.operand.as_ref()), Some(like.pattern.as_ref())]
                .into_iter()
                .chain([like.escape.as_deref()])
                .flatten()
                .map(Expression::Value)
                .collect(),
        }
    }

    /// Returns the names of the columns this predicate reads (Python: `columns`).
    pub fn columns(&self) -> BTreeSet<String> {
        columns_of(&self.children())
    }

    /// Returns the name of the Python class of a comparison, e.g. `Lte` for `<=`.
    fn comparison_class(operator: Operator) -> &'static str {
        match operator {
            Operator::Eq => "Eq",
            Operator::Ne => "Ne",
            Operator::Lt => "Lt",
            Operator::Le => "Lte",
            Operator::Gt => "Gt",
            Operator::Ge => "Gte",
        }
    }

    /// Returns the operator of a comparison in SQL (Python: `sql_symbol`), e.g. `=` for `==` and `<>` for `!=`.
    fn sql_symbol(operator: Operator) -> &'static str {
        match operator {
            Operator::Eq => "=",
            Operator::Ne => "<>",
            other => other.symbol(),
        }
    }
}

impl Like {
    /// Checks the parts of a LIKE and translates a constant pattern (Python: `Like.__init__`).
    ///
    /// # Panics
    ///
    /// As [`Predicate::like_escape`].
    fn new(operand: Value, pattern: Value, escape: Option<Value>) -> Like {
        let mut escape_text: String = String::new();
        let escape: Option<Box<Value>> = escape.map(|escape| {
            let escape: Value = as_argument(escape, ArgumentKind::Str, "ESCAPE");
            let Value::Constant(Constant {
                value: Scalar::Str(text),
            }) = &escape
            else {
                panic!("the escape of LIKE is a constant, not {escape:?}");
            };
            if let Err(error) = strings::check_escape(text) {
                panic!("{error}");
            }
            escape_text = text.clone();
            Box::new(escape)
        });
        let mut like: Like = Like {
            operand: Box::new(as_argument(operand, ArgumentKind::Str, "LIKE")),
            pattern: Box::new(as_argument(pattern, ArgumentKind::Str, "LIKE")),
            escape,
            escape_text,
            translated: None,
        };
        if let Value::Constant(Constant {
            value: Scalar::Str(text),
        }) = like.pattern.as_ref()
        {
            like.translated = Some(
                LikePattern::new(text, like.escape_text())
                    .unwrap_or_else(|error| panic!("{error}")),
            );
        }
        like
    }
}

impl fmt::Display for Predicate {
    /// The predicate in SQL (Python: `__str__`), e.g. `price < 10`, `a < 1 AND (a < 1 OR b > 2)`, `NOT (b > 2)`,
    /// `x IS NULL` or `(x + 1) IS NOT NULL`; a nested `AND`/`OR` is put in parentheses, the part of a `NOT` always,
    /// and the NOT of IS NULL is written IS NOT NULL.
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Predicate::Comparison(operator, left, right) => {
                write!(f, "{left} {} {right}", Predicate::sql_symbol(*operator))
            }
            Predicate::And(connective) => connective.write_joined(f, "AND"),
            Predicate::Or(connective) => connective.write_joined(f, "OR"),
            Predicate::Not(part) => match part.as_ref() {
                Predicate::IsNull(operand) => write!(f, "{} IS NOT NULL", sql_operand(operand)),
                other => write!(f, "NOT ({other})"),
            },
            Predicate::IsNull(operand) => write!(f, "{} IS NULL", sql_operand(operand)),
            Predicate::Like(like) => write!(f, "{like}"),
        }
    }
}

impl fmt::Debug for Predicate {
    /// The Python class name with the `Debug` texts of the children (Python: `__repr__`, with single quotes), e.g.
    /// `Lt(Column("price"), Constant(10))` or `Not(IsNull(Column("x")))`.
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let class: &str = match self {
            Predicate::Comparison(operator, _, _) => Predicate::comparison_class(*operator),
            Predicate::And(_) => "And",
            Predicate::Or(_) => "Or",
            Predicate::Not(_) => "Not",
            Predicate::IsNull(_) => "IsNull",
            Predicate::Like(like) => return write!(f, "{like:?}"),
        };
        write!(f, "{class}(")?;
        write_debug_list(f, &self.children())?;
        write!(f, ")")
    }
}

/// A node of an expression tree, borrowed: a value or a predicate (Python: `Expression`, the base class of both), as
/// [`Value::children`] and [`Predicate::children`] give it.
#[derive(Clone, Copy, PartialEq, Eq, Hash)]
pub enum Expression<'a> {
    /// A value.
    Value(&'a Value),
    /// A predicate.
    Predicate(&'a Predicate),
}

impl<'a> Expression<'a> {
    /// Returns the direct sub-expressions of this expression, left to right.
    pub fn children(self) -> Vec<Expression<'a>> {
        match self {
            Expression::Value(value) => value.children(),
            Expression::Predicate(predicate) => predicate.children(),
        }
    }

    /// Returns the names of the columns this expression reads.
    pub fn columns(self) -> BTreeSet<String> {
        match self {
            Expression::Value(value) => value.columns(),
            Expression::Predicate(predicate) => predicate.columns(),
        }
    }
}

impl fmt::Display for Expression<'_> {
    /// The SQL text of the value or the predicate.
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Expression::Value(value) => write!(f, "{value}"),
            Expression::Predicate(predicate) => write!(f, "{predicate}"),
        }
    }
}

impl fmt::Debug for Expression<'_> {
    /// The `Debug` text of the value or the predicate.
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Expression::Value(value) => write!(f, "{value:?}"),
            Expression::Predicate(predicate) => write!(f, "{predicate:?}"),
        }
    }
}

impl<'a> From<&'a Value> for Expression<'a> {
    /// A value as an expression.
    fn from(value: &'a Value) -> Self {
        Expression::Value(value)
    }
}

impl<'a> From<&'a Predicate> for Expression<'a> {
    /// A predicate as an expression.
    fn from(predicate: &'a Predicate) -> Self {
        Expression::Predicate(predicate)
    }
}

/// Returns whether an expression is or contains an aggregate call (Python: `_holds_aggregate`).
fn holds_aggregate(expression: Expression<'_>) -> bool {
    matches!(expression, Expression::Value(Value::AggregateCall(_)))
        || expression.children().into_iter().any(holds_aggregate)
}

/// Returns the aggregate calls of an expression, outermost first, in the order they occur, with repetitions, e.g. of
/// `Div(AggregateCall('sum', a), AggregateCall('count', None))`; the argument of a call is not searched, as calls do
/// not nest.
pub fn aggregates_in(expression: Expression<'_>) -> Vec<&AggregateCall> {
    if let Expression::Value(Value::AggregateCall(call)) = expression {
        return vec![call];
    }
    expression
        .children()
        .into_iter()
        .flat_map(aggregates_in)
        .collect()
}
