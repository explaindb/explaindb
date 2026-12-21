// Code generated from system/query_processing/operators.py. DO NOT EDIT.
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

//! Concrete query-processing operators of the interpreted push model, part I: in-memory relation, table scan,
//! filter, simple hash join, semi-join, anti-join, left and full outer join, projection, map and collect (Python:
//! `system/query_processing/operators.py`).
//!
//! Python's operators also compile a plan into Python code; the Rust port has the interpreter only. Not ported: `Scan`
//! (a pickle file), `Print`, `Count`, and the slot of a Bloom filter of `SHJ` (`join_filter`), which the plan JSON of
//! Rust does not take yet. The union, difference and intersection, `Sort`, `Limit` and `GroupBy` follow in part II.

use std::cell::{Cell, RefCell};
use std::collections::{HashMap, HashSet};
use std::rc::{Rc, Weak};

use crate::interfaces::query_processing::operators::{Operator, indent_};
use crate::interfaces::query_processing::readable_store::ReadableStore;
use crate::query_processing::arithmetic::{self, HashKey, QueryError};
use crate::query_processing::expressions::{Predicate, Tuple, Value};
use crate::query_processing::predicates::Scalar;
use crate::stores::keys::table_prefix;

/// The namespace that holds the catalog, not tables to scan (Python: `CATALOG_NAMESPACE` of
/// `system/catalog/schema.py`).
pub const CATALOG_NAMESPACE: &str = "catalog";

/// The parent of an operator, set by [`Operator::set_parent`]: a weak reference, as the parent owns the operator.
struct Parent(RefCell<Option<Weak<dyn Operator>>>);

impl Parent {
    /// Returns a parent that is not set yet.
    fn new() -> Parent {
        Parent(RefCell::new(None))
    }

    /// Sets the parent to `parent`.
    fn set(&self, parent: Weak<dyn Operator>) {
        *self.0.borrow_mut() = Some(parent);
    }

    /// Pushes `tup` to the parent operator.
    ///
    /// # Errors
    ///
    /// The [`QueryError`] of the parent.
    ///
    /// # Panics
    ///
    /// If there is no parent: the operator pushes to its parent, so it cannot be the root of the QEP (Python:
    /// `assert self.parent is not None`).
    fn push(&self, tup: &Tuple) -> Result<(), QueryError> {
        let parent: Option<Rc<dyn Operator>> = self.0.borrow().as_ref().and_then(Weak::upgrade);
        let Some(parent) = parent else {
            panic!("the operator pushes to its parent, so it cannot be the root of the QEP");
        };
        parent.interpret_next(tup)
    }
}

/// Makes `operator` the parent of each of `children` (Python: `child.set_parent(self)` in `__init__`).
fn adopt<T: Operator + 'static>(operator: &Rc<T>, children: &[&Rc<dyn Operator>]) {
    let parent: Weak<dyn Operator> = Rc::downgrade(operator) as Weak<dyn Operator>;
    for child in children {
        child.set_parent(parent.clone());
    }
}

/// Returns the value of the column `name` of `tup` (Python: `tup[name]`).
///
/// # Panics
///
/// If the tuple has no such column (Python: `KeyError`).
fn column_value<'a>(tup: &'a Tuple, name: &str) -> &'a Scalar {
    tup.get(name)
        .unwrap_or_else(|| panic!("the row has no column {name:?}"))
}

/// Returns `left | right` of Python's dicts: the columns of `left`, then the other columns of `right`; for a column of
/// both, the value of `right` at the position of `left`.
fn merged(left: &Tuple, right: &Tuple) -> Tuple {
    let mut result: Tuple = left.clone();
    for (name, value) in right {
        result.insert(name.clone(), value.clone());
    }
    result
}

/// Returns a tuple with every column of `attributes` set to `None` (Python: `dict.fromkeys(attributes)`).
fn padding_of(attributes: &[String]) -> Tuple {
    attributes
        .iter()
        .map(|name| (name.clone(), Scalar::None))
        .collect()
}

/// Relation operator to iterate over the given list of tuples.
pub struct Relation {
    /// The relation name.
    name: String,
    /// The tuples this operator iterates over.
    data: Vec<Tuple>,
    /// The operator this operator pushes its tuples to.
    parent: Parent,
}

impl Relation {
    /// Creates a relation operator `name` over the in-memory list of tuples `data`.
    pub fn new(name: &str, data: Vec<Tuple>) -> Rc<Relation> {
        Rc::new(Relation {
            name: name.to_string(),
            data,
            parent: Parent::new(),
        })
    }
}

impl Operator for Relation {
    /// See [`Operator::set_parent`].
    fn set_parent(&self, parent: Weak<dyn Operator>) {
        self.parent.set(parent);
    }

    /// See [`Operator::interpret_open`].
    ///
    /// Source operator: pushes every tuple of the in-memory list to the parent.
    fn interpret_open(&self) -> Result<(), QueryError> {
        // iterate over each tuple in list
        for tup in &self.data {
            // push current tuple to parent operator
            self.parent.push(tup)?;
        }
        Ok(())
    }

    /// See [`Operator::interpret_next`].
    ///
    /// Unreachable: a source operator has no child that could push to it.
    fn interpret_next(&self, _tup: &Tuple) -> Result<(), QueryError> {
        // unreachable as this operator does not have a child operator that could call this method
        panic!("Expected to be unreachable");
    }

    /// See [`Operator::interpret_close`].
    ///
    /// Leaf/source operator: no child to close.
    fn interpret_close(&self) {
        // leaf/source operator: no child operator to close
    }

    /// See [`Operator::write_dump`].
    fn write_dump(&self, indent: usize, out: &mut String) {
        out.push_str(&format!("{}Relation({})\n", indent_(indent), self.name));
    }
}

/// Refuses a name of a namespace, table or relation that does not match `[a-z_][a-z0-9_]*` (Python: `check_name` of
/// `system/catalog/schema.py`, which is not ported with the catalog).
///
/// # Panics
///
/// If the name does not match (Python: `ValueError`).
fn check_name(kind: &str, name: &str) {
    let mut characters = name.chars();
    let first_matches: bool = characters
        .next()
        .is_some_and(|c| c.is_ascii_lowercase() || c == '_');
    if !first_matches
        || !characters.all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '_')
    {
        panic!("{kind} name {name:?} does not match [a-z_][a-z0-9_]*");
    }
}

/// Checks the arguments of a table scan and returns the prefix of the object ids of the table, e.g. `tpch/orders/`,
/// for the namespace `namespace` (e.g. `tpch`; not `catalog`) and the table `table` (e.g. `orders`).
///
/// Python also checks that the id of the transaction is an int; in Rust, the type `u64` does.
///
/// # Panics
///
/// If a name does not match `[a-z_][a-z0-9_]*` like every name of the catalog, or the namespace is `catalog` (Python:
/// `ValueError`).
pub fn table_scan_prefix(namespace: &str, table: &str) -> String {
    check_name("namespace", namespace);
    check_name("table", table);
    if namespace == CATALOG_NAMESPACE {
        panic!("the namespace {CATALOG_NAMESPACE} holds the catalog, not tables to scan");
    }
    // the checked names are non-empty and hold neither '/' nor '%', which is all table_prefix asks:
    table_prefix(namespace, table).expect("a checked name is a valid part of an object id")
}

/// Returns the table of a store scan for `dump`, with `AS relation` if the scan names its columns by one, e.g.
/// `tpch.nation` or `tpch.nation AS n1`.
pub fn table_scan_label(namespace: &str, table: &str, relation: Option<&str>) -> String {
    let label: String = format!("{namespace}.{table}");
    match relation {
        None => label,
        Some(relation) => format!("{label} AS {relation}"),
    }
}

/// Scan operator that reads all rows of one table of a store in a transaction and pushes them one by one.
///
/// The scan reads the rows with one prefix read when it is opened, so it sees the committed rows of the
/// transaction's snapshot and the transaction's own writes up to that moment. It never begins, commits or aborts
/// the transaction. The rows come in the order of the store; the scan does not promise any order. A table that
/// does not exist has no rows: the scan pushes nothing, as checking a table's existence is the task of the layer
/// that builds the plan.
///
/// Without `relation` every row is keyed by the plain column names of the table, e.g. `n_name`. With
/// `relation = Some("n1")` every row is keyed `n1.n_name` and so on, the names of a qualified column
/// ([`Value::qualified_column`]): in a self-join such as `nation n1, nation n2` the two scans then push different
/// keys, and the join keeps the values of both sides. Without `relation` the join merges two rows with the same
/// keys, so only one value per shared column survives.
///
/// The store is shared (`Rc<RefCell<…>>`), as several scans of a plan read it and a read adds to the read set of the
/// transaction.
pub struct TableScan {
    /// The prefix of the object ids of the table, e.g. `tpch/orders/`.
    prefix: String,
    /// The store holding the table.
    store: Rc<RefCell<dyn ReadableStore>>,
    /// The namespace of the table.
    namespace: String,
    /// The name of the table.
    table: String,
    /// The id of the open transaction that the scan reads in.
    ta_id: u64,
    /// The name of the relation in the query that keys every column, if any.
    relation: Option<String>,
    /// The operator this operator pushes its tuples to.
    parent: Parent,
}

impl TableScan {
    /// Creates a scan over the table `table` of the namespace `namespace` (not `catalog`) of the store `store`, which
    /// reads in the open transaction `ta_id`; with `relation`, e.g. `Some("n1")`, every row is keyed
    /// `n1.<column>` instead of `<column>`.
    ///
    /// # Panics
    ///
    /// If a name, including `relation`, does not match `[a-z_][a-z0-9_]*`, or the namespace is `catalog` (Python:
    /// `ValueError`).
    pub fn new(
        store: Rc<RefCell<dyn ReadableStore>>,
        namespace: &str,
        table: &str,
        ta_id: u64,
        relation: Option<&str>,
    ) -> Rc<TableScan> {
        let prefix: String = table_scan_prefix(namespace, table);
        if let Some(relation) = relation {
            check_name("relation", relation);
        }
        Rc::new(TableScan {
            prefix,
            store,
            namespace: namespace.to_string(),
            table: table.to_string(),
            ta_id,
            relation: relation.map(str::to_string),
            parent: Parent::new(),
        })
    }
}

impl Operator for TableScan {
    /// See [`Operator::set_parent`].
    fn set_parent(&self, parent: Weak<dyn Operator>) {
        self.parent.set(parent);
    }

    /// See [`Operator::interpret_open`].
    ///
    /// Source operator: reads the rows of the table in the transaction and pushes each row (a map from column name
    /// to value) to the parent; with `relation` a new row whose keys are `relation.column`, in the column order of
    /// the stored row.
    ///
    /// # Panics
    ///
    /// Also if the store refuses the read, e.g. for a transaction that does not exist or has committed (Python: the
    /// `KeyError` or `RuntimeError` of the store): the plan reads in a transaction its caller keeps open.
    fn interpret_open(&self) -> Result<(), QueryError> {
        // the store returns copies, so the rows can be pushed as they are; the store is borrowed only for the read:
        let rows: Vec<(String, Tuple)> = self
            .store
            .borrow_mut()
            .read_objects(self.ta_id, &self.prefix)
            .unwrap_or_else(|error| panic!("a table scan cannot read: {error}"));
        for (_, row) in rows {
            match &self.relation {
                None => self.parent.push(&row)?,
                Some(relation) => {
                    // key every column by the relation, in the order of the stored row:
                    let tup: Tuple = row
                        .into_iter()
                        .map(|(name, value)| (format!("{relation}.{name}"), value))
                        .collect();
                    self.parent.push(&tup)?;
                }
            }
        }
        Ok(())
    }

    /// See [`Operator::interpret_next`].
    ///
    /// Unreachable: a source operator has no child that could push to it.
    fn interpret_next(&self, _tup: &Tuple) -> Result<(), QueryError> {
        // unreachable as this operator does not have a child operator that could call this method
        panic!("Expected to be unreachable");
    }

    /// See [`Operator::interpret_close`].
    ///
    /// Leaf/source operator: no child to close.
    fn interpret_close(&self) {
        // leaf/source operator: no child operator to close
    }

    /// See [`Operator::write_dump`].
    fn write_dump(&self, indent: usize, out: &mut String) {
        out.push_str(&format!(
            "{}TableScan({})\n",
            indent_(indent),
            table_scan_label(&self.namespace, &self.table, self.relation.as_deref())
        ));
    }
}

/// Filter operator to select tuples according to the given predicate, an expression tree of
/// [`crate::query_processing::expressions`].
///
/// Python checks at run time that the predicate is a `Predicate`; in Rust, the type of the parameter does.
pub struct Filter {
    /// The one child operator.
    child: Rc<dyn Operator>,
    /// The predicate evaluated per tuple.
    predicate: Predicate,
    /// The operator this operator pushes its tuples to.
    parent: Parent,
}

impl Filter {
    /// Creates a filter operator over the single child `child` with the predicate `predicate`, e.g.
    /// `Predicate::lt(Value::column("price"), 10)`.
    pub fn new(child: Rc<dyn Operator>, predicate: Predicate) -> Rc<Filter> {
        let filter: Rc<Filter> = Rc::new(Filter {
            child,
            predicate,
            parent: Parent::new(),
        });
        adopt(&filter, &[&filter.child]);
        filter
    }
}

impl Operator for Filter {
    /// See [`Operator::set_parent`].
    fn set_parent(&self, parent: Weak<dyn Operator>) {
        self.parent.set(parent);
    }

    /// See [`Operator::interpret_open`].
    ///
    /// Opens the single child operator.
    fn interpret_open(&self) -> Result<(), QueryError> {
        // open child operator
        self.child.interpret_open()
    }

    /// See [`Operator::interpret_next`].
    ///
    /// Pushes the tuple to the parent only if the predicate evaluates to true.
    fn interpret_next(&self, tup: &Tuple) -> Result<(), QueryError> {
        // check predicate for given tuple:
        if self.predicate.evaluate(tup)? {
            // push current tuple to parent operator
            self.parent.push(tup)?;
        }
        Ok(())
    }

    /// See [`Operator::interpret_close`].
    ///
    /// Closes the single child operator.
    fn interpret_close(&self) {
        // close child operator
        self.child.interpret_close();
    }

    /// See [`Operator::write_dump`].
    fn write_dump(&self, indent: usize, out: &mut String) {
        out.push_str(&format!(
            "{}Filter on `{}`\n",
            indent_(indent),
            self.predicate
        ));
        self.child.write_dump(indent + 2, out);
    }
}

/// Checks the join keys of both sides of a hash join and returns each as a list of column names (Python:
/// `join_key_columns`), the key of the left child `left_attr` and that of the right child `right_attr`.
///
/// Python also accepts a single string as a key of one column and checks the types of the names; in Rust, a key is
/// always a slice of names, e.g. `&["c_id"]`.
///
/// # Panics
///
/// If a key has no column, or the two keys have different numbers of columns (Python: `ValueError`).
pub fn join_key_columns(left_attr: &[&str], right_attr: &[&str]) -> (Vec<String>, Vec<String>) {
    for (side, key) in [("left", left_attr), ("right", right_attr)] {
        if key.is_empty() {
            panic!("the {side} join key has no column");
        }
    }
    if left_attr.len() != right_attr.len() {
        panic!(
            "the join keys have {} and {} columns, but must have the same number",
            left_attr.len(),
            right_attr.len()
        );
    }
    let names = |key: &[&str]| -> Vec<String> { key.iter().map(|name| name.to_string()).collect() };
    (names(left_attr), names(right_attr))
}

/// Returns the hash key of the tuple `tup` for a hash join on the columns `attrs` (Python: `join_key`): the key of
/// each value by [`arithmetic::key_value`], so that every NaN matches every NaN, as in DuckDB, and `1`, `1.0` and
/// `1.00` match, as in Python's dict.
///
/// Python's key of one column is the bare value, of several columns the tuple of the values; Rust's key is always the
/// list of the keys of the values, which compares alike.
///
/// # Panics
///
/// If the tuple has no column of the key (Python: `KeyError`).
pub fn join_key(tup: &Tuple, attrs: &[String]) -> Vec<HashKey> {
    attrs
        .iter()
        .map(|name| arithmetic::key_value(column_value(tup, name)))
        .collect()
}

/// Returns the join condition of a hash join for its dump (Python: `join_key_text`): the pairs of key columns in
/// order, e.g. `a=x` for one column and `a=x AND b=y` for two; `left_attrs` is the key of the left child (the build
/// key of [`Shj`], the probe key of [`SemiJ`] and [`AntiJ`]), `right_attrs` that of the right child.
pub fn join_key_text(left_attrs: &[String], right_attrs: &[String]) -> String {
    left_attrs
        .iter()
        .zip(right_attrs)
        .map(|(a, b)| format!("{a}={b}"))
        .collect::<Vec<String>>()
        .join(" AND ")
}

/// Simple-hash join operator to join the two children inputs according to the given join attributes (Python:
/// `SHJ`).
///
/// Each side joins on a key of one or more columns, the build side (left child) on `left_attrs`, the probe side
/// (right child) on `right_attrs`; a tuple of the build side matches a tuple of the probe side if their keys are
/// equal column by column, see [`join_key`]. As in DuckDB, NaN matches NaN; `None` matches `None`, as in Python. Each
/// match pushes the probe tuple merged with the build tuple (Python: `tup | tup2`), so a build column wins on a
/// shared name.
///
/// Python's join may also fill a Bloom filter of its build keys (`join_filter`); the Rust port has no such slot yet.
pub struct Shj {
    /// Build-side child operator.
    left_child: Rc<dyn Operator>,
    /// Probe-side child operator.
    right_child: Rc<dyn Operator>,
    /// The column names of the build key.
    left_attrs: Vec<String>,
    /// The column names of the probe key, as many as of the build key.
    right_attrs: Vec<String>,
    /// The hash table: the build tuples by their key, each list in build order (Python: `ht`).
    ht: RefCell<HashMap<Vec<HashKey>, Vec<Tuple>>>,
    /// Whether the left child is being read into the hash table.
    is_build_phase: Cell<bool>,
    /// The operator this operator pushes its tuples to.
    parent: Parent,
}

impl Shj {
    /// Creates a simple-hash join over the left (build) child `left_child` and the right (probe) child `right_child`,
    /// on the build key `left_attr` and the probe key `right_attr`, with as many columns, e.g. `&["c_id"]` and
    /// `&["o_c_id"]`.
    ///
    /// # Panics
    ///
    /// If a key has no column, or the two keys have different numbers of columns (Python: `ValueError`).
    pub fn new(
        left_child: Rc<dyn Operator>,
        right_child: Rc<dyn Operator>,
        left_attr: &[&str],
        right_attr: &[&str],
    ) -> Rc<Shj> {
        let (left_attrs, right_attrs) = join_key_columns(left_attr, right_attr);
        let shj: Rc<Shj> = Rc::new(Shj {
            left_child,
            right_child,
            left_attrs,
            right_attrs,
            ht: RefCell::new(HashMap::new()),
            is_build_phase: Cell::new(true),
            parent: Parent::new(),
        });
        adopt(&shj, &[&shj.left_child, &shj.right_child]);
        shj
    }
}

impl Operator for Shj {
    /// See [`Operator::set_parent`].
    fn set_parent(&self, parent: Weak<dyn Operator>) {
        self.parent.set(parent);
    }

    /// See [`Operator::interpret_open`].
    ///
    /// Builds the hash table from the left child, then probes it with the right child.
    fn interpret_open(&self) -> Result<(), QueryError> {
        // create fresh hash table
        self.ht.borrow_mut().clear();
        // set to build phase
        self.is_build_phase.set(true);
        // open build child operator
        self.left_child.interpret_open()?;
        // set to probe phase
        self.is_build_phase.set(false);
        // open probe child operator
        self.right_child.interpret_open()
    }

    /// See [`Operator::interpret_next`].
    ///
    /// In the build phase inserts (a copy of) the tuple into the hash table; in the probe phase joins it with
    /// matching build tuples and pushes the merged tuples.
    fn interpret_next(&self, tup: &Tuple) -> Result<(), QueryError> {
        // check if build phase is active
        if self.is_build_phase.get() {
            // insert current tuple into hash table
            let key: Vec<HashKey> = join_key(tup, &self.left_attrs);
            self.ht
                .borrow_mut()
                .entry(key)
                .or_default()
                .push(tup.clone());
            return Ok(());
        }
        // probe hash table for current tuple and iterate over results; the table is only read while the parent runs:
        let ht = self.ht.borrow();
        if let Some(matches) = ht.get(&join_key(tup, &self.right_attrs)) {
            for tup2 in matches {
                // merge current tuple with probed result and push it to parent operator
                self.parent.push(&merged(tup, tup2))?;
            }
        }
        Ok(())
    }

    /// See [`Operator::interpret_close`].
    ///
    /// Closes both child operators.
    fn interpret_close(&self) {
        // close children operators
        self.left_child.interpret_close();
        self.right_child.interpret_close();
    }

    /// See [`Operator::write_dump`].
    fn write_dump(&self, indent: usize, out: &mut String) {
        out.push_str(&format!(
            "{}SHJ on `{}`\n",
            indent_(indent),
            join_key_text(&self.left_attrs, &self.right_attrs)
        ));
        self.left_child.write_dump(indent + 2, out);
        self.right_child.write_dump(indent + 2, out);
    }
}

/// The hash join inside [`SemiJ`] and [`AntiJ`] (Python: `_HashSemiJoin`); only they build one: it keeps or drops each tuple of the left
/// input, unchanged, depending on whether the right input has a tuple with an equal key.
///
/// The right child is the build side: the join collects the keys of its tuples in a set. The left child is the probe
/// side: each of its tuples is pushed to the parent as it is, never merged with a right tuple, and at most once,
/// however many right tuples match. Each side has a key of one or more columns, as in [`Shj`]; as in DuckDB, NaN
/// matches NaN, see [`join_key`]. `None` matches `None`, as in [`Shj`], unlike SQL's NULL in DuckDB; no column of the
/// catalog can hold NULL yet, and the translation from SQL refuses a key over a column of a derived table that may be
/// NULL, so SQL never gives such a key.
///
/// An optional **residual** is a predicate over a left tuple merged with a right tuple, e.g. `l1.l_suppkey <>
/// l2.l_suppkey`: a left tuple then matches only a right tuple with an equal key for which the residual is true. With
/// a residual, the join keeps the right tuples themselves, by key, instead of only their keys.
pub struct HashSemiJoin {
    /// Probe-side child operator, whose tuples are kept or dropped.
    left_child: Rc<dyn Operator>,
    /// Build-side child operator.
    right_child: Rc<dyn Operator>,
    /// The column names of the probe key.
    left_attrs: Vec<String>,
    /// The column names of the build key, as many as of the probe key.
    right_attrs: Vec<String>,
    /// The predicate a left tuple merged with a right tuple of equal key must fulfil for a match, if any.
    residual: Option<Predicate>,
    /// Whether a left tuple is pushed if a right tuple matches it (semi-join) or if none does (anti-join).
    keeps_matches: bool,
    /// The name of the operator in its dump.
    name: &'static str,
    /// The keys of the build tuples, used without a residual.
    keys: RefCell<HashSet<Vec<HashKey>>>,
    /// The build tuples by key, used with a residual.
    ht: RefCell<HashMap<Vec<HashKey>, Vec<Tuple>>>,
    /// Whether the right child is being read.
    is_build_phase: Cell<bool>,
    /// The operator this operator pushes its tuples to.
    parent: Parent,
}

impl HashSemiJoin {
    /// Creates the join over a left (probe) child and a right (build) child, see [`SemiJ::new`].
    ///
    /// # Panics
    ///
    /// If a key has no column, or the two keys have different numbers of columns (Python: `ValueError`).
    fn new(
        left_child: Rc<dyn Operator>,
        right_child: Rc<dyn Operator>,
        left_attr: &[&str],
        right_attr: &[&str],
        residual: Option<Predicate>,
        keeps_matches: bool,
        name: &'static str,
    ) -> HashSemiJoin {
        let (left_attrs, right_attrs) = join_key_columns(left_attr, right_attr);
        HashSemiJoin {
            left_child,
            right_child,
            left_attrs,
            right_attrs,
            residual,
            keeps_matches,
            name,
            keys: RefCell::new(HashSet::new()),
            ht: RefCell::new(HashMap::new()),
            is_build_phase: Cell::new(true),
            parent: Parent::new(),
        }
    }

    /// See [`Operator::interpret_open`].
    ///
    /// Collects the keys of the RIGHT child (with a residual: its tuples by key), then probes them with the LEFT
    /// child.
    fn interpret_open(&self) -> Result<(), QueryError> {
        // create a fresh set of the build keys and a fresh hash table of the build tuples, used with a residual:
        self.keys.borrow_mut().clear();
        self.ht.borrow_mut().clear();
        // set to build phase
        self.is_build_phase.set(true);
        // open RIGHT child as build operator
        self.right_child.interpret_open()?;
        // set to probe phase
        self.is_build_phase.set(false);
        // open LEFT child as probe operator
        self.left_child.interpret_open()
    }

    /// See [`Operator::interpret_next`].
    ///
    /// In the build phase adds the key of the right tuple to the set of keys (with a residual: the tuple to the hash
    /// table); in the probe phase pushes the left tuple unchanged if it has a match (semi-join) or has none
    /// (anti-join).
    fn interpret_next(&self, tup: &Tuple) -> Result<(), QueryError> {
        if self.is_build_phase.get() {
            // remember the key of the right tuple, with a residual the tuple itself:
            let key: Vec<HashKey> = join_key(tup, &self.right_attrs);
            if self.residual.is_none() {
                self.keys.borrow_mut().insert(key);
            } else {
                self.ht
                    .borrow_mut()
                    .entry(key)
                    .or_default()
                    .push(tup.clone());
            }
            return Ok(());
        }
        let key: Vec<HashKey> = join_key(tup, &self.left_attrs);
        // a match is a right tuple with an equal key for which the residual, if any, is true:
        let matches: bool = match &self.residual {
            None => self.keys.borrow().contains(&key),
            Some(residual) => {
                let ht = self.ht.borrow();
                let mut found: bool = false;
                for right in ht.get(&key).into_iter().flatten() {
                    if residual.evaluate(&merged(tup, right))? {
                        found = true;
                        break;
                    }
                }
                found
            }
        };
        if matches == self.keeps_matches {
            // push the left tuple as it is:
            self.parent.push(tup)?;
        }
        Ok(())
    }

    /// See [`Operator::interpret_close`].
    ///
    /// Closes both child operators.
    fn interpret_close(&self) {
        // close children operators
        self.left_child.interpret_close();
        self.right_child.interpret_close();
    }

    /// See [`Operator::write_dump`].
    fn write_dump(&self, indent: usize, out: &mut String) {
        let residual: String = match &self.residual {
            None => String::new(),
            Some(residual) => format!(" AND {residual}"),
        };
        out.push_str(&format!(
            "{}{} on `{}{}`\n",
            indent_(indent),
            self.name,
            join_key_text(&self.left_attrs, &self.right_attrs),
            residual
        ));
        self.left_child.write_dump(indent + 2, out);
        self.right_child.write_dump(indent + 2, out);
    }
}

/// (Left) Semi-join operator to reduce the first input relation based on the join results according to the given
/// join attributes with the second input relation.
///
/// It pushes every tuple of the left child that has at least one tuple of the right child with an equal key (and a true
/// residual, if any), once and unchanged; see [`HashSemiJoin`] for keys, residuals, NaN and `None`.
pub struct SemiJ(HashSemiJoin);

/// (Left) Anti-join operator, the opposite of [`SemiJ`]: it keeps the tuples of the first input relation that have
/// no join partner in the second input relation according to the given join attributes.
///
/// It pushes every tuple of the left child that has no tuple of the right child with an equal key (and a true residual,
/// if any), once and unchanged; see [`HashSemiJoin`] for keys, residuals, NaN and `None`.
pub struct AntiJ(HashSemiJoin);

impl SemiJ {
    /// Creates the semi-join over the left (probe) child `left_child`, whose tuples are kept or dropped, and the right
    /// (build) child `right_child`, on the probe key `left_attr` and the build key `right_attr`, with as many
    /// columns; `residual` is the predicate that a left tuple merged with a right tuple of equal key must fulfil for
    /// a match, `None` if an equal key suffices.
    ///
    /// # Panics
    ///
    /// If a key has no column, or the two keys have different numbers of columns (Python: `ValueError`).
    pub fn new(
        left_child: Rc<dyn Operator>,
        right_child: Rc<dyn Operator>,
        left_attr: &[&str],
        right_attr: &[&str],
        residual: Option<Predicate>,
    ) -> Rc<SemiJ> {
        let join: Rc<SemiJ> = Rc::new(SemiJ(HashSemiJoin::new(
            left_child,
            right_child,
            left_attr,
            right_attr,
            residual,
            true,
            "SemiJ",
        )));
        adopt(&join, &[&join.0.left_child, &join.0.right_child]);
        join
    }
}

impl AntiJ {
    /// Creates the anti-join over the left (probe) child `left_child` and the right (build) child `right_child`, with
    /// the arguments of [`SemiJ::new`].
    ///
    /// # Panics
    ///
    /// If a key has no column, or the two keys have different numbers of columns (Python: `ValueError`).
    pub fn new(
        left_child: Rc<dyn Operator>,
        right_child: Rc<dyn Operator>,
        left_attr: &[&str],
        right_attr: &[&str],
        residual: Option<Predicate>,
    ) -> Rc<AntiJ> {
        let join: Rc<AntiJ> = Rc::new(AntiJ(HashSemiJoin::new(
            left_child,
            right_child,
            left_attr,
            right_attr,
            residual,
            false,
            "AntiJ",
        )));
        adopt(&join, &[&join.0.left_child, &join.0.right_child]);
        join
    }
}

impl Operator for SemiJ {
    /// See [`Operator::set_parent`].
    fn set_parent(&self, parent: Weak<dyn Operator>) {
        self.0.parent.set(parent);
    }

    /// See [`Operator::interpret_open`], as [`HashSemiJoin`] describes it.
    fn interpret_open(&self) -> Result<(), QueryError> {
        self.0.interpret_open()
    }

    /// See [`Operator::interpret_next`], as [`HashSemiJoin`] describes it.
    fn interpret_next(&self, tup: &Tuple) -> Result<(), QueryError> {
        self.0.interpret_next(tup)
    }

    /// See [`Operator::interpret_close`], as [`HashSemiJoin`] describes it.
    fn interpret_close(&self) {
        self.0.interpret_close();
    }

    /// See [`Operator::write_dump`].
    fn write_dump(&self, indent: usize, out: &mut String) {
        self.0.write_dump(indent, out);
    }
}

impl Operator for AntiJ {
    /// See [`Operator::set_parent`].
    fn set_parent(&self, parent: Weak<dyn Operator>) {
        self.0.parent.set(parent);
    }

    /// See [`Operator::interpret_open`], as [`HashSemiJoin`] describes it.
    fn interpret_open(&self) -> Result<(), QueryError> {
        self.0.interpret_open()
    }

    /// See [`Operator::interpret_next`], as [`HashSemiJoin`] describes it.
    fn interpret_next(&self, tup: &Tuple) -> Result<(), QueryError> {
        self.0.interpret_next(tup)
    }

    /// See [`Operator::interpret_close`], as [`HashSemiJoin`] describes it.
    fn interpret_close(&self) {
        self.0.interpret_close();
    }

    /// See [`Operator::write_dump`].
    fn write_dump(&self, indent: usize, out: &mut String) {
        self.0.write_dump(indent, out);
    }
}

/// Whether no column of a join key holds `None` (Python: `_key_without_none`), for the tuple `tup` and the column
/// names `attrs` of the key.
///
/// # Panics
///
/// If the tuple has no column of the key (Python: `KeyError`).
fn key_without_none(tup: &Tuple, attrs: &[String]) -> bool {
    attrs
        .iter()
        .all(|name| !matches!(column_value(tup, name), Scalar::None))
}

/// Checks the attributes of one side of an outer join and returns them as a list.
///
/// # Panics
///
/// If an attribute repeats, or a column of the key `key` is not one of them (Python: `ValueError`).
fn outer_join_attributes(side: &str, attributes: &[&str], key: &[String]) -> Vec<String> {
    let names: Vec<String> = attributes.iter().map(|name| name.to_string()).collect();
    let unique: HashSet<&String> = names.iter().collect();
    if unique.len() != names.len() {
        panic!("a {side} attribute occurs twice: {names:?}");
    }
    for name in key {
        if !names.contains(name) {
            panic!(
                "the {side} join key column {name} is not one of the {side} attributes {names:?}"
            );
        }
    }
    names
}

/// Left outer join operator: joins the left input with the right input on a key of one or more columns, as SQL's
/// `LEFT OUTER JOIN`, and keeps every left tuple without a match, with `None` (NULL) for every column of the right
/// input.
///
/// It builds a hash table from the RIGHT child, then probes it with the LEFT child, as [`SemiJ`] does: the left
/// child is the input whose tuples are kept, the right child the input that may be missing. A left tuple is pushed
/// once per matching right tuple, merged with it; without a match, it is pushed once, merged with
/// `right_attributes` all set to `None`. As in DuckDB, `None` in a key matches nothing, not even `None`: a right tuple
/// with `None` in a key column is not put into the hash table, so a left tuple with `None` in its key, e.g. one padded
/// by an earlier outer join, finds no match. NaN matches NaN, see [`join_key`].
pub struct LeftOuterJ {
    /// Probe-side child operator, whose tuples are all kept.
    left_child: Rc<dyn Operator>,
    /// Build-side child operator.
    right_child: Rc<dyn Operator>,
    /// The column names of the probe key.
    left_attrs: Vec<String>,
    /// The column names of the build key, as many as of the probe key.
    right_attrs: Vec<String>,
    /// All column names of the tuples of the right child.
    right_attributes: Vec<String>,
    /// The right tuples by key, each list in build order; never an empty list (Python: `ht`).
    ht: RefCell<HashMap<Vec<HashKey>, Vec<Tuple>>>,
    /// The right columns of a left tuple without a match, all `None`.
    padding: Tuple,
    /// Whether the right child is being read.
    is_build_phase: Cell<bool>,
    /// The operator this operator pushes its tuples to.
    parent: Parent,
}

impl LeftOuterJ {
    /// Creates a left outer join over the left (probe, kept) child `left_child` and the right (build) child
    /// `right_child`, on the probe key `left_attr` and the build key `right_attr`, with as many columns;
    /// `right_attributes` are all column names of the tuples of the right child, the key columns included, each
    /// `None` in the tuple pushed for a left tuple without a match.
    ///
    /// # Panics
    ///
    /// If a key has no column, the two keys have different numbers of columns, a right attribute repeats, or a
    /// column of the right key is not one of `right_attributes` (Python: `ValueError`).
    pub fn new(
        left_child: Rc<dyn Operator>,
        right_child: Rc<dyn Operator>,
        left_attr: &[&str],
        right_attr: &[&str],
        right_attributes: &[&str],
    ) -> Rc<LeftOuterJ> {
        let (left_attrs, right_attrs) = join_key_columns(left_attr, right_attr);
        let right_attributes: Vec<String> =
            outer_join_attributes("right", right_attributes, &right_attrs);
        let join: Rc<LeftOuterJ> = Rc::new(LeftOuterJ {
            left_child,
            right_child,
            left_attrs,
            right_attrs,
            padding: padding_of(&right_attributes),
            right_attributes,
            ht: RefCell::new(HashMap::new()),
            is_build_phase: Cell::new(true),
            parent: Parent::new(),
        });
        adopt(&join, &[&join.left_child, &join.right_child]);
        join
    }

    /// Returns all column names of the tuples of the right child.
    pub fn right_attributes(&self) -> &[String] {
        &self.right_attributes
    }
}

impl Operator for LeftOuterJ {
    /// See [`Operator::set_parent`].
    fn set_parent(&self, parent: Weak<dyn Operator>) {
        self.parent.set(parent);
    }

    /// See [`Operator::interpret_open`].
    ///
    /// Builds the hash table from the RIGHT child, then probes it with the LEFT child.
    fn interpret_open(&self) -> Result<(), QueryError> {
        // create fresh hash table
        self.ht.borrow_mut().clear();
        // open RIGHT child as build operator
        self.is_build_phase.set(true);
        self.right_child.interpret_open()?;
        // open LEFT child as probe operator
        self.is_build_phase.set(false);
        self.left_child.interpret_open()
    }

    /// See [`Operator::interpret_next`].
    ///
    /// In the build phase inserts the right tuple into the hash table unless its key holds `None`; in the probe
    /// phase pushes the left tuple merged with each matching right tuple, or merged with the padding if none
    /// matches.
    fn interpret_next(&self, tup: &Tuple) -> Result<(), QueryError> {
        if self.is_build_phase.get() {
            // None in a key matches nothing, so such a tuple is not inserted:
            if key_without_none(tup, &self.right_attrs) {
                self.ht
                    .borrow_mut()
                    .entry(join_key(tup, &self.right_attrs))
                    .or_default()
                    .push(tup.clone());
            }
            return Ok(());
        }
        // the build lists are never empty, so a missing key gives the padding as the only match:
        let ht = self.ht.borrow();
        match ht.get(&join_key(tup, &self.left_attrs)) {
            Some(matches) => {
                for tup2 in matches {
                    self.parent.push(&merged(tup, tup2))?;
                }
            }
            None => self.parent.push(&merged(tup, &self.padding))?,
        }
        Ok(())
    }

    /// See [`Operator::interpret_close`].
    ///
    /// Closes both child operators.
    fn interpret_close(&self) {
        self.left_child.interpret_close();
        self.right_child.interpret_close();
    }

    /// See [`Operator::write_dump`].
    fn write_dump(&self, indent: usize, out: &mut String) {
        out.push_str(&format!(
            "{}LeftOuterJ on `{}`\n",
            indent_(indent),
            join_key_text(&self.left_attrs, &self.right_attrs)
        ));
        self.left_child.write_dump(indent + 2, out);
        self.right_child.write_dump(indent + 2, out);
    }
}

/// Full outer join operator: SQL's `FULL OUTER JOIN`, a [`LeftOuterJ`] that also keeps every right tuple without a
/// match, with `None` (NULL) for every column of the left input.
///
/// It builds the hash table from the RIGHT child and probes it with the LEFT child, as [`LeftOuterJ`] does, and
/// pushes the same tuples. A right tuple matches if a left tuple has an equal key; as all right tuples of one key
/// match together, the operator remembers the keys a probe finds. Once the LEFT child is done, it pushes every right
/// tuple with `None` in a key column (which matches nothing), then every right tuple of a key no probe found, in the
/// order the keys entered the hash table, each merged into `left_attributes` all set to `None`.
///
/// Python keeps a copy of the hash table from which a probe removes the key it finds, and pushes what is left; Rust
/// keeps the found keys in a set and skips them, which gives the same tuples in the same order.
pub struct FullOuterJ {
    /// The left outer join this operator extends; its parent is not used.
    join: LeftOuterJ,
    /// All column names of the tuples of the left child.
    left_attributes: Vec<String>,
    /// The keys of the hash table in the order they came, which is the order of the right tuples without a match
    /// (Python: the order of the dict `ht`).
    ordered: RefCell<indexmap::IndexMap<Vec<HashKey>, ()>>,
    /// The right tuples with `None` in a key column, which match nothing (Python: `unkeyed`).
    unkeyed: RefCell<Vec<Tuple>>,
    /// The keys a left tuple has found (Python: the keys removed from `unmatched`).
    matched: RefCell<HashSet<Vec<HashKey>>>,
    /// The operator this operator pushes its tuples to.
    parent: Parent,
}

impl FullOuterJ {
    /// Creates a full outer join over the left (probe) child `left_child` and the right (build) child `right_child`,
    /// both kept, with the arguments of [`LeftOuterJ::new`] and `left_attributes`, all column names of the tuples of
    /// the left child, the key columns included.
    ///
    /// # Panics
    ///
    /// As [`LeftOuterJ::new`], also if a left attribute repeats, is a right attribute, or a column of the left key is
    /// not one of `left_attributes` (Python: `ValueError`).
    pub fn new(
        left_child: Rc<dyn Operator>,
        right_child: Rc<dyn Operator>,
        left_attr: &[&str],
        right_attr: &[&str],
        left_attributes: &[&str],
        right_attributes: &[&str],
    ) -> Rc<FullOuterJ> {
        let (left_attrs, right_attrs) = join_key_columns(left_attr, right_attr);
        let right_attributes: Vec<String> =
            outer_join_attributes("right", right_attributes, &right_attrs);
        let left_attributes: Vec<String> =
            outer_join_attributes("left", left_attributes, &left_attrs);
        if left_attributes
            .iter()
            .any(|name| right_attributes.contains(name))
        {
            panic!(
                "the left attributes {left_attributes:?} and the right attributes {right_attributes:?} overlap"
            );
        }
        let join: Rc<FullOuterJ> = Rc::new(FullOuterJ {
            join: LeftOuterJ {
                left_child,
                right_child,
                left_attrs,
                right_attrs,
                padding: padding_of(&right_attributes),
                right_attributes,
                ht: RefCell::new(HashMap::new()),
                is_build_phase: Cell::new(true),
                parent: Parent::new(),
            },
            left_attributes,
            ordered: RefCell::new(indexmap::IndexMap::new()),
            unkeyed: RefCell::new(Vec::new()),
            matched: RefCell::new(HashSet::new()),
            parent: Parent::new(),
        });
        adopt(&join, &[&join.join.left_child, &join.join.right_child]);
        join
    }
}

impl Operator for FullOuterJ {
    /// See [`Operator::set_parent`].
    fn set_parent(&self, parent: Weak<dyn Operator>) {
        self.parent.set(parent);
    }

    /// See [`Operator::interpret_open`].
    ///
    /// Builds the hash table from the RIGHT child, probes it with the LEFT child, then pushes the right tuples
    /// without a match.
    fn interpret_open(&self) -> Result<(), QueryError> {
        // create fresh hash table, the right tuples that cannot match, and the found keys:
        self.join.ht.borrow_mut().clear();
        self.ordered.borrow_mut().clear();
        self.unkeyed.borrow_mut().clear();
        self.matched.borrow_mut().clear();
        // open RIGHT child as build operator
        self.join.is_build_phase.set(true);
        self.join.right_child.interpret_open()?;
        // open LEFT child as probe operator
        self.join.is_build_phase.set(false);
        self.join.left_child.interpret_open()?;
        // the right tuples without a match: first those with None in a key, then those of the keys no probe found;
        // taken out of the cells, so that no borrow is held while the parent runs:
        let mut rest: Vec<Tuple> = std::mem::take(&mut *self.unkeyed.borrow_mut());
        let ordered = std::mem::take(&mut *self.ordered.borrow_mut());
        let mut ht = std::mem::take(&mut *self.join.ht.borrow_mut());
        let matched = std::mem::take(&mut *self.matched.borrow_mut());
        for key in ordered.into_keys() {
            if !matched.contains(&key) {
                rest.extend(ht.remove(&key).unwrap_or_default());
            }
        }
        let left_padding: Tuple = padding_of(&self.left_attributes);
        for tup in &rest {
            self.parent.push(&merged(&left_padding, tup))?;
        }
        Ok(())
    }

    /// See [`Operator::interpret_next`].
    ///
    /// As [`LeftOuterJ`]'s `interpret_next`; in the build phase a right tuple with `None` in its key is kept apart, in
    /// the probe phase the key of the left tuple is remembered as found.
    fn interpret_next(&self, tup: &Tuple) -> Result<(), QueryError> {
        let join: &LeftOuterJ = &self.join;
        if join.is_build_phase.get() {
            // None in a key matches nothing, so such a tuple is kept apart for the end:
            if !key_without_none(tup, &join.right_attrs) {
                self.unkeyed.borrow_mut().push(tup.clone());
                return Ok(());
            }
            let key: Vec<HashKey> = join_key(tup, &join.right_attrs);
            self.ordered.borrow_mut().insert(key.clone(), ());
            join.ht
                .borrow_mut()
                .entry(key)
                .or_default()
                .push(tup.clone());
            return Ok(());
        }
        let key: Vec<HashKey> = join_key(tup, &join.left_attrs);
        // the build lists are never empty, so a missing key gives the padding as the only match:
        let ht = join.ht.borrow();
        match ht.get(&key) {
            Some(matches) => {
                self.matched.borrow_mut().insert(key.clone());
                for tup2 in matches {
                    self.parent.push(&merged(tup, tup2))?;
                }
            }
            None => self.parent.push(&merged(tup, &join.padding))?,
        }
        Ok(())
    }

    /// See [`Operator::interpret_close`].
    ///
    /// Closes both child operators.
    fn interpret_close(&self) {
        self.join.interpret_close();
    }

    /// See [`Operator::write_dump`].
    fn write_dump(&self, indent: usize, out: &mut String) {
        out.push_str(&format!(
            "{}FullOuterJ on `{}`\n",
            indent_(indent),
            join_key_text(&self.join.left_attrs, &self.join.right_attrs)
        ));
        self.join.left_child.write_dump(indent + 2, out);
        self.join.right_child.write_dump(indent + 2, out);
    }
}

/// Projection operator to keep only the given attributes of each tuple, in the given order.
///
/// Like SQL without `DISTINCT`, it keeps duplicates. The order of the attributes is the order of the values in
/// the output of [`Collect`].
pub struct Project {
    /// The one child operator.
    child: Rc<dyn Operator>,
    /// The attributes to keep, in the order of the output tuple.
    attributes: Vec<String>,
    /// The operator this operator pushes its tuples to.
    parent: Parent,
}

impl Project {
    /// Creates a projection over the single child `child` that keeps `attributes`, in the order of the output tuple.
    pub fn new(child: Rc<dyn Operator>, attributes: &[&str]) -> Rc<Project> {
        let project: Rc<Project> = Rc::new(Project {
            child,
            attributes: attributes.iter().map(|name| name.to_string()).collect(),
            parent: Parent::new(),
        });
        adopt(&project, &[&project.child]);
        project
    }
}

impl Operator for Project {
    /// See [`Operator::set_parent`].
    fn set_parent(&self, parent: Weak<dyn Operator>) {
        self.parent.set(parent);
    }

    /// See [`Operator::interpret_open`].
    ///
    /// Opens the single child operator.
    fn interpret_open(&self) -> Result<(), QueryError> {
        self.child.interpret_open()
    }

    /// See [`Operator::interpret_next`].
    ///
    /// Pushes a new tuple with only the given attributes, in the given order.
    fn interpret_next(&self, tup: &Tuple) -> Result<(), QueryError> {
        let projected: Tuple = self
            .attributes
            .iter()
            .map(|name| (name.clone(), column_value(tup, name).clone()))
            .collect();
        self.parent.push(&projected)
    }

    /// See [`Operator::interpret_close`].
    ///
    /// Closes the single child operator.
    fn interpret_close(&self) {
        self.child.interpret_close();
    }

    /// See [`Operator::write_dump`].
    fn write_dump(&self, indent: usize, out: &mut String) {
        out.push_str(&format!(
            "{}Project on `{}`\n",
            indent_(indent),
            self.attributes.join(", ")
        ));
        self.child.write_dump(indent + 2, out);
    }
}

/// The start of the message of the panic of a map whose new column already is a column of the tuple.
const MAP_CLASH_MESSAGE: &str = "a map cannot add columns that exist: ";

/// Map operator to compute new columns: each entry of `computations` adds one column, the value of an expression
/// of [`crate::query_processing::expressions`], e.g. `("revenue", Value::mul(Value::column("price"),
/// Value::column("discount")))`.
///
/// Every expression is evaluated on the input tuple, like the items of one SQL `SELECT` list, so an entry cannot
/// use the column of another entry of the same map: that column is missing, which panics. A column computed from
/// another one needs a second map above the first. The output tuple is a new tuple with the columns of the input
/// tuple followed by the new columns in the order of `computations`; the input tuple is never changed.
///
/// A new column must not have the name of a column of the input tuple. As the operator knows no schema, it checks
/// this for every tuple, before any expression is evaluated, and panics (Python: `ValueError`); so an empty input
/// never panics.
pub struct Map {
    /// The one child operator.
    child: Rc<dyn Operator>,
    /// The new columns: the name of each column with the expression that computes it, in order.
    computations: indexmap::IndexMap<String, Value>,
    /// The operator this operator pushes its tuples to.
    parent: Parent,
}

impl Map {
    /// Creates a map over the single child `child` that computes `computations`: the name of each new column with the
    /// expression that computes it, in the order of the output tuple.
    ///
    /// Python takes a dict, so its names are unique; Rust takes the pairs in order and refuses a repeated name.
    /// Python's checks of the types of names and expressions are done by Rust's types.
    ///
    /// # Panics
    ///
    /// If `computations` is empty, a name is the empty string or repeats (Python: `ValueError`).
    pub fn new<S: Into<String>>(
        child: Rc<dyn Operator>,
        computations: impl IntoIterator<Item = (S, Value)>,
    ) -> Rc<Map> {
        let mut copied: indexmap::IndexMap<String, Value> = indexmap::IndexMap::new();
        for (name, expression) in computations {
            let name: String = name.into();
            if name.is_empty() {
                panic!("a column name must not be empty");
            }
            if copied.contains_key(&name) {
                panic!("a map computes the column {name:?} twice");
            }
            copied.insert(name, expression);
        }
        if copied.is_empty() {
            panic!("a map needs at least one column to compute");
        }
        let map: Rc<Map> = Rc::new(Map {
            child,
            computations: copied,
            parent: Parent::new(),
        });
        adopt(&map, &[&map.child]);
        map
    }

    /// Returns the names of the new columns, in order.
    pub fn names(&self) -> Vec<&str> {
        self.computations.keys().map(String::as_str).collect()
    }

    /// Panics if a new column has the name of a column of the tuple `tup`.
    ///
    /// # Panics
    ///
    /// If a new column already is a column of the tuple (Python: `ValueError`); the message names these columns,
    /// sorted.
    fn check_new_names(&self, tup: &Tuple) {
        let mut clashes: Vec<&str> = self
            .computations
            .keys()
            .filter(|name| tup.contains_key(*name))
            .map(String::as_str)
            .collect();
        if !clashes.is_empty() {
            clashes.sort_unstable();
            panic!("{MAP_CLASH_MESSAGE}{}", clashes.join(", "));
        }
    }
}

impl Operator for Map {
    /// See [`Operator::set_parent`].
    fn set_parent(&self, parent: Weak<dyn Operator>) {
        self.parent.set(parent);
    }

    /// See [`Operator::interpret_open`].
    ///
    /// Opens the single child operator.
    fn interpret_open(&self) -> Result<(), QueryError> {
        self.child.interpret_open()
    }

    /// See [`Operator::interpret_next`].
    ///
    /// Pushes a new tuple with the columns of the given tuple and the new columns.
    fn interpret_next(&self, tup: &Tuple) -> Result<(), QueryError> {
        self.check_new_names(tup);
        // evaluate every expression on the input tuple, before any new column exists:
        let mut values: Vec<(String, Scalar)> = Vec::with_capacity(self.computations.len());
        for (name, expression) in &self.computations {
            values.push((name.clone(), expression.evaluate(tup)?));
        }
        let mut output: Tuple = tup.clone();
        output.extend(values);
        self.parent.push(&output)
    }

    /// See [`Operator::interpret_close`].
    ///
    /// Closes the single child operator.
    fn interpret_close(&self) {
        self.child.interpret_close();
    }

    /// See [`Operator::write_dump`].
    fn write_dump(&self, indent: usize, out: &mut String) {
        let computations: Vec<String> = self
            .computations
            .iter()
            .map(|(name, expression)| format!("{name} = {expression}"))
            .collect();
        out.push_str(&format!(
            "{}Map computing `{}`\n",
            indent_(indent),
            computations.join(", ")
        ));
        self.child.write_dump(indent + 2, out);
    }
}

/// Collect operator to collect all resulting tuples.
pub struct Collect {
    /// The one child operator.
    child: Rc<dyn Operator>,
    /// The values of each collected tuple, in the order of its columns (Python: `result`, a list of tuples).
    result: RefCell<Vec<Vec<Scalar>>>,
    /// The parent, which a sink at the root of the QEP does not use.
    parent: Parent,
}

impl Collect {
    /// Creates a collect operator over the single child `child`.
    pub fn new(child: Rc<dyn Operator>) -> Rc<Collect> {
        let collect: Rc<Collect> = Rc::new(Collect {
            child,
            result: RefCell::new(Vec::new()),
            parent: Parent::new(),
        });
        adopt(&collect, &[&collect.child]);
        collect
    }

    /// Returns a copy of the rows collected by the last run: the values of each tuple, in the order of its columns.
    pub fn result(&self) -> Vec<Vec<Scalar>> {
        self.result.borrow().clone()
    }

    /// Writes the QEP rooted at this sink, as Python's `dump` of a sink prints it: `Collect` and its child indented
    /// by two spaces.
    pub fn dump_text(&self) -> String {
        let mut out: String = String::new();
        self.write_dump(0, &mut out);
        out
    }
}

impl Operator for Collect {
    /// See [`Operator::set_parent`].
    fn set_parent(&self, parent: Weak<dyn Operator>) {
        self.parent.set(parent);
    }

    /// See [`Operator::interpret_open`].
    ///
    /// Resets the result list and opens the single child operator.
    fn interpret_open(&self) -> Result<(), QueryError> {
        // create fresh result list
        self.result.borrow_mut().clear();
        // open child operator
        self.child.interpret_open()
    }

    /// See [`Operator::interpret_next`].
    ///
    /// Appends the tuple's values to the result list; this is a sink, so nothing is pushed.
    fn interpret_next(&self, tup: &Tuple) -> Result<(), QueryError> {
        // add current tuple to result
        self.result
            .borrow_mut()
            .push(tup.values().cloned().collect());
        Ok(())
    }

    /// See [`Operator::interpret_close`].
    ///
    /// Closes the single child operator.
    fn interpret_close(&self) {
        // close child operator
        self.child.interpret_close();
    }

    /// See [`Operator::write_dump`].
    ///
    /// Sink operator: writes `Collect` without indentation whatever `indent` is (Python's `dump` of a sink takes no
    /// `indent`), then the child indented by two spaces.
    fn write_dump(&self, _indent: usize, out: &mut String) {
        out.push_str("Collect\n");
        self.child.write_dump(2, out);
    }
}
