// Code generated from system/indexes/btree.py. DO NOT EDIT.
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

//! Rust-only tests of the B+-tree (no Python counterpart): the order of insert and split, the errors, the DOT text
//! of single nodes (that of whole trees: `test_btree_dot.rs`), the nodes and the links of the leaves.

use std::any::Any;
use std::cell::RefCell;
use std::panic::AssertUnwindSafe;
use std::panic::catch_unwind;
use std::rc::Rc;
use std::rc::Weak;

use explaindb::BPlusTree;
use explaindb::StoreError;
use explaindb::indexes::btree::CountingLeaf;
use explaindb::indexes::btree::Inner;
use explaindb::indexes::btree::Leaf;
use explaindb::indexes::btree::Node;
use explaindb::indexes::btree::SplitHappens;

/// The shape of a node of a tree with `i64` keys and values, to compare a whole tree at once with the one Python
/// builds.
#[derive(Debug, PartialEq)]
enum Shape {
    /// An inner node: its keys and the shapes of its children, from left to right.
    Inner(Vec<i64>, Vec<Shape>),
    /// A leaf: its keys and its values, one per key.
    Leaf(Vec<i64>, Vec<i64>),
}

/// Returns the shape of `node` and its subtree.
///
/// # Panics
///
/// If the subtree holds a counting leaf, which has no keys.
fn shape(node: &Node<i64, i64>) -> Shape {
    match node {
        Node::Inner(inner) => {
            let inner = inner.borrow();
            Shape::Inner(
                inner.keys.clone(),
                inner.children.iter().map(shape).collect(),
            )
        }
        Node::Leaf(leaf) => {
            let leaf = leaf.borrow();
            Shape::Leaf(leaf.keys.clone(), leaf.values.clone())
        }
        Node::CountingLeaf(_) => panic!("a counting leaf has no shape"),
    }
}

/// Returns a tree with the capacities `inner_capacity` and `leaf_capacity` after the puts of `keys` in this order,
/// each key with the value key * 10.
fn tree_after_puts(
    inner_capacity: usize,
    leaf_capacity: usize,
    keys: &[i64],
) -> BPlusTree<i64, i64> {
    let mut tree: BPlusTree<i64, i64> = BPlusTree::new(inner_capacity, leaf_capacity);
    for key in keys {
        tree.put(*key, key * 10);
    }
    tree
}

// The order of insert and split, and the errors of the B+-tree:

/// A full leaf first inserts the new key, which makes it overflow by one, and then splits at the middle of its keys,
/// the pivot staying in the right leaf; a full inner node first inserts the pivot from below and then splits. The
/// trees have the shapes that Python builds.
///
/// The first case tells the two orders apart: splitting the full leaf [1 2 3 4] before inserting 0 would give the
/// leaves [0 1 2] and [3 4] below the pivot 3. Would fail if a full node split before it inserted.
#[test]
fn put_into_a_full_node_inserts_first_and_then_splits() {
    // the full leaf [1 2 3 4] takes 0 and splits [0 1 2 3 4] at position 2 into [0 1] and [2 3 4]:
    let tree: BPlusTree<i64, i64> = tree_after_puts(3, 4, &[1, 2, 3, 4, 0]);
    assert_eq!(
        shape(&tree.root),
        Shape::Inner(
            vec![2],
            vec![
                Shape::Leaf(vec![0, 1], vec![0, 10]),
                Shape::Leaf(vec![2, 3, 4], vec![20, 30, 40]),
            ]
        )
    );
    tree.consistency_check();

    // the full leaf [1 2 3 4] takes 5 and splits [1 2 3 4 5] into [1 2] and [3 4 5]:
    let tree: BPlusTree<i64, i64> = tree_after_puts(3, 4, &[1, 2, 3, 4, 5]);
    assert_eq!(
        shape(&tree.root),
        Shape::Inner(
            vec![3],
            vec![
                Shape::Leaf(vec![1, 2], vec![10, 20]),
                Shape::Leaf(vec![3, 4, 5], vec![30, 40, 50]),
            ]
        )
    );
    tree.consistency_check();

    // inner capacity 1: the full root [20] takes the pivot 30 of the split of the leaf [20 30 40], splits [20 30]
    // into [20] and [], and 30 moves up into a new root; 5 and 25 then fill the leaves [10] and [20]:
    let tree: BPlusTree<i64, i64> = tree_after_puts(1, 2, &[10, 20, 30, 40, 5, 25]);
    assert_eq!(
        shape(&tree.root),
        Shape::Inner(
            vec![30],
            vec![
                Shape::Inner(
                    vec![20],
                    vec![
                        Shape::Leaf(vec![5, 10], vec![50, 100]),
                        Shape::Leaf(vec![20, 25], vec![200, 250]),
                    ]
                ),
                Shape::Inner(vec![], vec![Shape::Leaf(vec![30, 40], vec![300, 400])]),
            ]
        )
    );
    tree.consistency_check();
}

/// `convert_to_counting_leaf_tree` of a tree whose root is a leaf returns [`StoreError::RootNotInner`] and leaves the
/// tree as it was.
///
/// Would fail if the conversion replaced the root leaf, or changed the tree before it failed.
#[test]
fn convert_to_counting_leaf_tree_of_a_root_leaf_fails_and_keeps_the_tree() {
    // a tree with two keys, whose root is still a leaf:
    let mut tree: BPlusTree<i64, i64> = tree_after_puts(3, 4, &[1, 2]);
    let root_before: Node<i64, i64> = tree.root.clone();

    // the conversion fails with an error that says why:
    let result: Result<(), StoreError> = tree.convert_to_counting_leaf_tree();
    assert_eq!(result, Err(StoreError::RootNotInner));
    assert_eq!(
        StoreError::RootNotInner.to_string(),
        "root is not an inner node"
    );

    // the root is the same leaf, with the same keys and values:
    assert!(tree.root.ptr_eq(&root_before));
    assert!(matches!(tree.root, Node::Leaf(_)));
    assert_eq!(tree.size(), 2);
    assert_eq!(tree.get(&1), Ok(10));
}

/// `get` of a missing key returns [`StoreError::IndexKeyNotFound`] with the key, whose message is "Key <key> not
/// found", on an empty tree and on a tree with inner nodes, for keys below, between and above the stored ones.
///
/// Would fail if the search below an inner node found a neighbouring key instead, or if the error lost the key.
#[test]
fn get_of_a_missing_key_returns_index_key_not_found() {
    // an empty tree, whose root is an empty leaf:
    let empty: BPlusTree<i64, i64> = BPlusTree::default();
    let error: StoreError = empty.get(&5).unwrap_err();
    assert_eq!(error, StoreError::IndexKeyNotFound("5".to_string()));
    assert_eq!(error.to_string(), "Key 5 not found");

    // a tree with the keys 10, 20, ..., 100, an inner node over four leaves:
    let keys: Vec<i64> = (10..=100).step_by(10).collect();
    let tree: BPlusTree<i64, i64> = tree_after_puts(3, 4, &keys);
    assert!(matches!(tree.root, Node::Inner(_)));

    // keys below, between and above the stored ones:
    for key in [5, 15, 55, 95, 105] {
        let error: StoreError = tree.get(&key).unwrap_err();
        assert_eq!(error, StoreError::IndexKeyNotFound(key.to_string()));
        assert_eq!(error.to_string(), format!("Key {key} not found"));
    }
}

// The DOT text, keys of another type, range scans, bulkload, the constructors of the nodes, a split inside the
// chain of leaves and the checks of the links of a single leaf:

/// A leaf of the tests, shared so that it can be linked to its neighbours.
type TestLeaf = Rc<RefCell<Leaf<i64, i64>>>;

/// Returns a new leaf with the capacity `capacity`, the keys `keys` and the values `values`, without links.
fn leaf(capacity: usize, keys: Vec<i64>, values: Vec<i64>) -> TestLeaf {
    Rc::new(RefCell::new(Leaf::new(capacity, keys, values)))
}

/// Links the leaf `left` to the leaf `right` as its right neighbour, in both directions.
fn link(left: &TestLeaf, right: &TestLeaf) {
    left.borrow_mut().next = Some(Rc::downgrade(right));
    right.borrow_mut().previous = Some(Rc::downgrade(left));
}

/// Returns whether `link` leads to the living leaf `leaf`.
fn leads_to(link: &Option<Weak<RefCell<Leaf<i64, i64>>>>, leaf: &TestLeaf) -> bool {
    link.as_ref()
        .and_then(Weak::upgrade)
        .is_some_and(|linked| Rc::ptr_eq(&linked, leaf))
}

/// Returns the leaf that `node` holds.
///
/// # Panics
///
/// If `node` is not a leaf.
fn as_leaf(node: &Node<i64, i64>) -> TestLeaf {
    match node {
        Node::Leaf(leaf) => Rc::clone(leaf),
        _ => panic!("expected a leaf"),
    }
}

/// Runs `operation` and returns the message of its panic, or `None` if it did not panic.
fn panic_message(operation: impl FnOnce()) -> Option<String> {
    // AssertUnwindSafe: the test only reads the message after the panic:
    let payload: Box<dyn Any + Send> = catch_unwind(AssertUnwindSafe(operation)).err()?;

    // a panic carries its message as a `&str` (a literal) or as a `String` (a formatted message):
    match payload.downcast::<String>() {
        Ok(message) => Some(*message),
        Err(payload) => Some(
            payload
                .downcast_ref::<&str>()
                .map_or_else(String::new, |message| message.to_string()),
        ),
    }
}

/// Returns the DOT text that Python writes for a leaf with the id `id`, the capacity 4 and the single entry `key` ->
/// `value`, without an edge to a right neighbour.
fn single_entry_leaf_dot(id: usize, key: i64, value: i64) -> String {
    format!(
        concat!(
            "\t{id} [label=<\n",
            "\t\t<TABLE BORDER=\"0\" CELLBORDER=\"1\" CELLSPACING=\"0\" CELLPADDING=\"4\">\n",
            "\t\t\t<TR>",
            "<TD BGCOLOR=\"lightgreen\" WIDTH=\"20\">{key}</TD>",
            "<TD BGCOLOR=\"lightgreen\" WIDTH=\"20\"></TD>",
            "<TD BGCOLOR=\"lightgreen\" WIDTH=\"20\"></TD>",
            "<TD BGCOLOR=\"lightgreen\" WIDTH=\"20\"></TD>",
            "</TR>\n",
            "\t\t\t<TR>",
            "<TD BGCOLOR=\"silver\" WIDTH=\"20\">{value}</TD>",
            "<TD BGCOLOR=\"silver\" WIDTH=\"20\"></TD>",
            "<TD BGCOLOR=\"silver\" WIDTH=\"20\"></TD>",
            "<TD BGCOLOR=\"silver\" WIDTH=\"20\"></TD>",
            "</TR>\n",
            "\t\t</TABLE>\n",
            "\t>, shape=plaintext, margin=0];\n",
        ),
        id = id,
        key = key,
        value = value
    )
}

/// The DOT text of a leaf has a row of `capacity` key cells above a row of as many value cells, the empty ones
/// blank, as in Python.
///
/// Would fail if the leaf drew only its entries instead of all `capacity` cells, changed the text of Python, or
/// replaced the text it gets instead of appending to it.
#[test]
fn dot_of_a_leaf_draws_a_cell_per_entry_of_its_capacity() {
    let leaf: Leaf<i64, i64> = Leaf::new(4, vec![3, 8], vec![30, 80]);

    // the ids come from a counter shared by all tests, so the expected text takes the leaf's id:
    let expected: String = format!(
        concat!(
            "\t{id} [label=<\n",
            "\t\t<TABLE BORDER=\"0\" CELLBORDER=\"1\" CELLSPACING=\"0\" CELLPADDING=\"4\">\n",
            "\t\t\t<TR>",
            "<TD BGCOLOR=\"lightgreen\" WIDTH=\"20\">3</TD>",
            "<TD BGCOLOR=\"lightgreen\" WIDTH=\"20\">8</TD>",
            "<TD BGCOLOR=\"lightgreen\" WIDTH=\"20\"></TD>",
            "<TD BGCOLOR=\"lightgreen\" WIDTH=\"20\"></TD>",
            "</TR>\n",
            "\t\t\t<TR>",
            "<TD BGCOLOR=\"silver\" WIDTH=\"20\">30</TD>",
            "<TD BGCOLOR=\"silver\" WIDTH=\"20\">80</TD>",
            "<TD BGCOLOR=\"silver\" WIDTH=\"20\"></TD>",
            "<TD BGCOLOR=\"silver\" WIDTH=\"20\"></TD>",
            "</TR>\n",
            "\t\t</TABLE>\n",
            "\t>, shape=plaintext, margin=0];\n",
        ),
        id = leaf.id
    );

    // the leaf appends its text to the text it gets:
    assert_eq!(leaf.dot(String::new()), expected);
    let earlier: String = "\tearlier text;\n".to_string();
    assert_eq!(leaf.dot(earlier.clone()), format!("{earlier}{expected}"));
}

/// The DOT text of an inner node has a port before each of its `capacity` key cells and one after them, an edge from
/// the port of each child to that child, and then the texts of its children, as in Python.
///
/// The last port is named after the number of keys, `p1` here, as in Python. Would fail if the inner node left out
/// the edges or the texts of its children, or replaced the text it gets instead of appending to it.
#[test]
fn dot_of_an_inner_node_draws_its_ports_its_edges_and_its_children() {
    // an inner node over two leaves that are not linked:
    let first_child: Node<i64, i64> = Node::from(Leaf::new(4, vec![3], vec![1]));
    let second_child: Node<i64, i64> = Node::from(Leaf::new(4, vec![13], vec![2]));
    let inner: Inner<i64, i64> =
        Inner::new(3, vec![13], vec![first_child.clone(), second_child.clone()]);

    // the inner node's own text, its edges, then the text of each child:
    let expected: String = format!(
        concat!(
            "\t{id} [label=<\n",
            "\t\t<TABLE BORDER=\"0\" CELLBORDER=\"1\" CELLSPACING=\"0\" CELLPADDING=\"4\">\n",
            "\t\t\t<TR>",
            "<TD BGCOLOR=\"royalblue\" PORT=\"p0\"></TD>",
            "<TD BGCOLOR=\"khaki1\" WIDTH=\"20\">13</TD>",
            "<TD BGCOLOR=\"royalblue\" PORT=\"p1\"></TD>",
            "<TD BGCOLOR=\"khaki1\" WIDTH=\"20\"></TD>",
            "<TD BGCOLOR=\"royalblue\" PORT=\"p2\"></TD>",
            "<TD BGCOLOR=\"khaki1\" WIDTH=\"20\"></TD>",
            "<TD BGCOLOR=\"royalblue\" PORT=\"p1\"></TD>",
            "</TR>\n",
            "\t\t</TABLE>\n",
            "\t>, shape=plaintext];\n",
            "\t{id}:p0 -> {first};\n",
            "\t{id}:p1 -> {second};\n",
            "{first_text}{second_text}",
        ),
        id = inner.id,
        first = first_child.id(),
        second = second_child.id(),
        first_text = single_entry_leaf_dot(first_child.id(), 3, 1),
        second_text = single_entry_leaf_dot(second_child.id(), 13, 2)
    );

    // the inner node appends its text to the text it gets:
    assert_eq!(inner.dot(String::new()), expected);
    let earlier: String = "\tearlier text;\n".to_string();
    assert_eq!(inner.dot(earlier.clone()), format!("{earlier}{expected}"));
}

/// The DOT text of a counting leaf shows its count in a cell whose height is the count / 100, at least 15 and at most
/// 200, as in Python.
///
/// Would fail if the height of the cell were computed differently, e.g. from the count without dividing it, or without
/// one of its two bounds, or if the counting leaf replaced the text it gets instead of appending to it.
#[test]
fn dot_of_a_counting_leaf_draws_its_count() {
    // no put gives the least height 15, 1600 puts the height 16, 25000 puts the greatest height 200:
    for (puts, height) in [(0, 15), (1600, 16), (25000, 200)] {
        let counting_leaf: Node<i64, i64> = Node::from(CountingLeaf::new());
        for key in 0..puts {
            counting_leaf.put(key, key * 10);
        }

        // the expected text takes the id of the counting leaf:
        let expected: String = format!(
            concat!(
                "\t{id} [label=<\n",
                "\t\t<TABLE BORDER=\"0\" CELLBORDER=\"1\" CELLSPACING=\"0\" CELLPADDING=\"4\">\n",
                "\t\t\t<TR><TD BGCOLOR=\"lightgreen\" WIDTH=\"20\">count</TD></TR>\n",
                "\t\t\t<TR><TD BGCOLOR=\"silver\" WIDTH=\"20\" HEIGHT=\"{height}\">{puts}</TD></TR>\n",
                "\t\t</TABLE>\n",
                "\t>, shape=plaintext, margin=0];\n",
            ),
            id = counting_leaf.id(),
            height = height,
            puts = puts
        );
        assert_eq!(counting_leaf.dot(String::new()), expected, "{puts} puts");

        // the counting leaf appends its text to the text it gets:
        let earlier: String = "\tearlier text;\n".to_string();
        assert_eq!(
            counting_leaf.dot(earlier.clone()),
            format!("{earlier}{expected}"),
            "{puts} puts"
        );
    }
}

/// The DOT text of a leaf ends with an edge to its right neighbour while that leaf lives, and has none once the
/// neighbour has been freed.
///
/// Would fail if the leaf drew an edge for a link that leads nowhere, or none for a living neighbour.
#[test]
fn dot_of_a_leaf_draws_an_edge_to_a_living_right_neighbour_only() {
    // the text of a leaf without a right neighbour:
    let left: TestLeaf = leaf(4, vec![3, 8], vec![30, 80]);
    let right: TestLeaf = leaf(4, vec![13], vec![130]);
    let unlinked: String = left.borrow().dot(String::new());

    // linked to a living right neighbour, the text ends with an edge to it:
    link(&left, &right);
    let edge: String = format!(
        "\t{} -> {} [dir=both, arrowsize=0.5, constraint=false];\n",
        left.borrow().id,
        right.borrow().id
    );
    assert_eq!(
        left.borrow().dot(String::new()),
        format!("{unlinked}{edge}")
    );

    // the right neighbour freed, the link leads nowhere and the edge is gone:
    drop(right);
    assert_eq!(left.borrow().dot(String::new()), unlinked);
}

/// A tree writes itself as its two capacities, as Python's `__str__` does; the default tree has the capacities 3
/// and 4.
///
/// Would fail if the two capacities were swapped, the default capacities differed from Python's, or the text did not
/// take the capacities from the tree.
#[test]
fn display_of_a_tree_names_its_capacities() {
    // the default tree:
    let tree: BPlusTree<i64, i64> = BPlusTree::default();
    assert_eq!(
        tree.to_string(),
        "BPlusTree(inner_capacity=3, leaf_capacity=4)"
    );

    // a tree with other capacities:
    let tree: BPlusTree<i64, i64> = BPlusTree::new(5, 7);
    assert_eq!(
        tree.to_string(),
        "BPlusTree(inner_capacity=5, leaf_capacity=7)"
    );
}

/// A tree with `String` keys keeps them in the order of the strings: `get` finds a key, a range query with bounds that
/// are no keys returns the values in key order, and the error of a missing key writes the key without quotes.
///
/// Would fail if a part of the tree compared the keys in another way than by their order, e.g. by their length.
#[test]
fn tree_with_string_keys_keeps_them_in_order() {
    // nine fruits put out of order, each with its name in capitals as value:
    let mut tree: BPlusTree<String, String> = BPlusTree::default();
    for fruit in [
        "pear", "apple", "fig", "kiwi", "banana", "cherry", "date", "grape", "lemon",
    ] {
        tree.put(fruit.to_string(), fruit.to_uppercase());
    }
    tree.consistency_check();

    // the root split into an inner node with the separators of Python:
    let Node::Inner(root) = &tree.root else {
        panic!("expected an inner node as root");
    };
    assert_eq!(root.borrow().keys, vec!["fig", "kiwi"]);
    assert_eq!(tree.size(), 9);

    // get and a range query, whose bounds "b" and "kz" lie just below "banana" and above "kiwi":
    assert_eq!(tree.get(&"cherry".to_string()), Ok("CHERRY".to_string()));
    assert_eq!(
        tree.get_all_in_range(&"b".to_string(), &"kz".to_string()),
        vec!["BANANA", "CHERRY", "DATE", "FIG", "GRAPE", "KIWI"]
    );

    // the error of a missing key:
    let error: StoreError = tree.get(&"mango".to_string()).unwrap_err();
    assert_eq!(error, StoreError::IndexKeyNotFound("mango".to_string()));
    assert_eq!(error.to_string(), "Key mango not found");
}

/// A range query returns nothing if its lower bound exceeds its upper bound, if no key lies in the range, inside a
/// leaf or between two leaves, if the range lies below or above all keys, and on an empty tree.
///
/// Would fail if the scan did not stop at the first key above the upper bound, e.g. when it starts in the next leaf.
#[test]
fn get_all_in_range_of_an_empty_or_outside_range_returns_nothing() {
    // the even keys 0 to 38; the range [9, 9] lies between the keys of the leaf [8 10], and the ranges [11, 10] and
    // [11, 11] start after its last key, so the scan moves on to the next leaf and stops at its first key 12:
    let keys: Vec<i64> = (0..40).step_by(2).collect();
    let tree: BPlusTree<i64, i64> = tree_after_puts(3, 4, &keys);
    for (min_key, max_key) in [(10, 5), (9, 9), (11, 10), (11, 11), (-5, -1), (39, 100)] {
        assert_eq!(
            tree.get_all_in_range(&min_key, &max_key),
            Vec::<i64>::new(),
            "range [{min_key}, {max_key}]"
        );
    }

    // an empty tree:
    let empty: BPlusTree<i64, i64> = BPlusTree::default();
    assert_eq!(empty.get_all_in_range(&0, &100), Vec::<i64>::new());
}

/// A range query that spans several leaves below different inner nodes returns the values of all keys in it, both
/// bounds included, in key order.
///
/// Would fail if the scan lost a leaf where two subtrees meet, or left out a key equal to a bound.
#[test]
fn get_all_in_range_across_several_leaves_returns_the_values_in_key_order() {
    // the even keys 0 to 38 lie in the leaves [0 2] [4 6] [8 10] | [12 14] [16 18] [20 22] | [24 26] [28 30]
    // [32 34 36 38] below three inner nodes (as Python builds them):
    let keys: Vec<i64> = (0..40).step_by(2).collect();
    let tree: BPlusTree<i64, i64> = tree_after_puts(3, 4, &keys);

    // bounds that are the first key of a leaf and the last key of another, below other inner nodes:
    assert_eq!(
        tree.get_all_in_range(&8, &30),
        vec![80, 100, 120, 140, 160, 180, 200, 220, 240, 260, 280, 300]
    );

    // bounds that are no keys:
    assert_eq!(
        tree.get_all_in_range(&3, &21),
        vec![40, 60, 80, 100, 120, 140, 160, 180, 200]
    );
}

/// `bulkload` of key-value pairs builds the same tree as the puts of the pairs in the same order.
///
/// Would fail if `bulkload` lost, reordered or changed a pair.
#[test]
fn bulkload_builds_the_same_tree_as_the_puts() {
    // the keys 0 to 49 in a mixed order (37 and 50 have no common divisor, so i * 37 % 50 runs through all of them):
    let keys: Vec<i64> = (0..50).map(|i| i * 37 % 50).collect();
    let put_tree: BPlusTree<i64, i64> = tree_after_puts(3, 4, &keys);
    let mut bulkloaded: BPlusTree<i64, i64> = BPlusTree::new(3, 4);
    bulkloaded.bulkload(keys.iter().map(|key| (*key, key * 10)));
    bulkloaded.consistency_check();

    // the same nodes with the same keys and values:
    assert_eq!(shape(&bulkloaded.root), shape(&put_tree.root));

    // the same size, values and range result:
    assert_eq!(bulkloaded.size(), 50);
    for key in &keys {
        assert_eq!(bulkloaded.get(key), Ok(key * 10));
    }
    assert_eq!(
        bulkloaded.get_all_in_range(&0, &49),
        (0..50).map(|key| key * 10).collect::<Vec<i64>>()
    );
}

/// `Leaf::new` panics if it gets keys and values, both non-empty, of different numbers.
///
/// Would fail if a new leaf could hold two keys with only one value.
#[test]
#[should_panic(expected = "keys and values need to have same length")]
fn leaf_new_with_different_numbers_of_keys_and_values_panics() {
    let _leaf: Leaf<i64, i64> = Leaf::new(4, vec![1, 2], vec![10]);
}

/// `Leaf::new` panics if it gets more entries than its capacity.
///
/// Would fail if a new leaf could start out over its capacity.
#[test]
#[should_panic(expected = "number of leaf entries exceeds max capacity")]
fn leaf_new_with_more_entries_than_its_capacity_panics() {
    let _leaf: Leaf<i64, i64> = Leaf::new(2, vec![1, 2, 3], vec![10, 20, 30]);
}

/// `Leaf::new` checks the entries only if both keys and values are given, as Python does: keys without values pass,
/// and so do values without keys, also more of them than the capacity.
///
/// Would fail if Rust checked more than Python here.
#[test]
fn leaf_new_with_only_keys_or_only_values_checks_nothing() {
    // keys without values:
    let leaf: Leaf<i64, i64> = Leaf::new(2, vec![1, 2, 3], vec![]);
    assert_eq!(leaf.keys, vec![1, 2, 3]);
    assert_eq!(leaf.values, Vec::<i64>::new());

    // values without keys:
    let leaf: Leaf<i64, i64> = Leaf::new(2, vec![], vec![10, 20, 30]);
    assert_eq!(leaf.keys, Vec::<i64>::new());
    assert_eq!(leaf.values, vec![10, 20, 30]);
}

/// `Inner::new` panics if it does not get exactly one more child than keys: with as many children as keys, and with
/// two more.
///
/// Would fail if an inner node could have a key without a subtree on each side, or a subtree without a key that
/// separates it from its neighbour.
#[test]
fn inner_new_without_one_more_child_than_keys_panics() {
    // three leaves, of which each case takes the first two or all three:
    let children: Vec<Node<i64, i64>> = vec![
        Node::from(Leaf::new(4, vec![1], vec![10])),
        Node::from(Leaf::new(4, vec![15], vec![150])),
        Node::from(Leaf::new(4, vec![25], vec![250])),
    ];
    let expected: Option<String> =
        Some("an inner node has to contain one more child than keys".to_string());

    // two keys with two children, too few:
    let too_few: Vec<Node<i64, i64>> = children[..2].to_vec();
    assert_eq!(
        panic_message(|| {
            Inner::new(3, vec![10, 20], too_few);
        }),
        expected
    );

    // one key with three children, too many:
    let too_many: Vec<Node<i64, i64>> = children.clone();
    assert_eq!(
        panic_message(|| {
            Inner::new(3, vec![10], too_many);
        }),
        expected
    );
}

/// `Inner::new` panics if its keys are not sorted.
///
/// Would fail if an inner node could start with separators out of order.
#[test]
#[should_panic(expected = "keys need to be sorted")]
fn inner_new_with_unsorted_keys_panics() {
    let children: Vec<Node<i64, i64>> = vec![
        Node::from(Leaf::new(4, vec![1], vec![10])),
        Node::from(Leaf::new(4, vec![15], vec![150])),
        Node::from(Leaf::new(4, vec![25], vec![250])),
    ];
    let _inner: Inner<i64, i64> = Inner::new(3, vec![20, 10], children);
}

/// `Inner::new` accepts equal neighbouring keys, which are sorted, as Python does; only the consistency check rejects
/// them.
///
/// Would fail if Rust checked for strictly ascending keys here.
#[test]
fn inner_new_accepts_equal_neighbouring_keys() {
    let children: Vec<Node<i64, i64>> = vec![
        Node::from(Leaf::new(4, vec![1], vec![10])),
        Node::from(Leaf::new(4, vec![10], vec![100])),
        Node::from(Leaf::new(4, vec![15], vec![150])),
    ];
    let inner: Inner<i64, i64> = Inner::new(3, vec![10, 10], children);
    assert_eq!(inner.keys, vec![10, 10]);
    assert_eq!(inner.children.len(), 3);
}

/// `split` of a leaf in the middle of a chain of three leaves returns two new leaves with its lower and its upper half
/// and the least key of the upper half as pivot, links them into the chain in its place, and leaves the old leaf
/// empty.
///
/// Would fail if a neighbour still linked to the old leaf, or the new leaves were not linked to each other.
#[test]
fn split_of_a_leaf_in_a_chain_links_the_new_leaves_in_its_place() {
    // the chain [1 2] <-> [10 20 30 40] <-> [50 60]:
    let left_neighbour: TestLeaf = leaf(4, vec![1, 2], vec![10, 20]);
    let middle: TestLeaf = leaf(4, vec![10, 20, 30, 40], vec![100, 200, 300, 400]);
    let right_neighbour: TestLeaf = leaf(4, vec![50, 60], vec![500, 600]);
    link(&left_neighbour, &middle);
    link(&middle, &right_neighbour);

    // split the middle leaf: the pivot 30 is the least key of the right half, which keeps it:
    let split: SplitHappens<i64, i64> = Node::Leaf(Rc::clone(&middle)).split();
    assert_eq!(split.pivot, 30);
    let new_left: TestLeaf = as_leaf(&split.left_node);
    let new_right: TestLeaf = as_leaf(&split.right_node);
    assert_eq!(new_left.borrow().keys, vec![10, 20]);
    assert_eq!(new_left.borrow().values, vec![100, 200]);
    assert_eq!(new_right.borrow().keys, vec![30, 40]);
    assert_eq!(new_right.borrow().values, vec![300, 400]);

    // the chain now runs [1 2] <-> [10 20] <-> [30 40] <-> [50 60], in both directions:
    assert!(leads_to(&left_neighbour.borrow().next, &new_left));
    assert!(leads_to(&new_left.borrow().previous, &left_neighbour));
    assert!(leads_to(&new_left.borrow().next, &new_right));
    assert!(leads_to(&new_right.borrow().previous, &new_left));
    assert!(leads_to(&new_right.borrow().next, &right_neighbour));
    assert!(leads_to(&right_neighbour.borrow().previous, &new_right));

    // so a scan from the left neighbour passes through both new leaves:
    assert_eq!(
        left_neighbour.borrow().get_all_in_range(&1, &60),
        vec![10, 20, 100, 200, 300, 400, 500, 600]
    );

    // the keys and values moved out of the old leaf:
    assert_eq!(middle.borrow().keys, Vec::<i64>::new());
    assert_eq!(middle.borrow().values, Vec::<i64>::new());
}

/// The consistency check of a single leaf finds a left or right neighbour that does not link back to it (Inv5), and a
/// link to a freed leaf counts as such a neighbour.
///
/// The check of a tree reaches these messages only through the outer link of its first or its last leaf; a broken link
/// between two leaves of the tree is reported first by the check of the inner node above them. Would fail if a link to
/// a freed leaf passed the check, on either side.
#[test]
fn consistency_check_of_a_leaf_finds_a_neighbour_that_does_not_link_back() {
    // a left neighbour whose right link is missing:
    let left: TestLeaf = leaf(4, vec![1, 2], vec![10, 20]);
    let middle: TestLeaf = leaf(4, vec![10, 20], vec![100, 200]);
    link(&left, &middle);
    left.borrow_mut().next = None;
    assert_eq!(
        panic_message(|| middle.borrow().consistency_check()),
        Some("Inv5: the left neighbour of the leaf [10, 20] does not link back to it".to_string())
    );

    // a right neighbour whose left link is missing:
    let middle: TestLeaf = leaf(4, vec![10, 20], vec![100, 200]);
    let right: TestLeaf = leaf(4, vec![50, 60], vec![500, 600]);
    link(&middle, &right);
    right.borrow_mut().previous = None;
    assert_eq!(
        panic_message(|| middle.borrow().consistency_check()),
        Some("Inv5: the right neighbour of the leaf [10, 20] does not link back to it".to_string())
    );

    // a left neighbour that has been freed:
    let freed: TestLeaf = leaf(4, vec![1, 2], vec![10, 20]);
    let middle: TestLeaf = leaf(4, vec![10, 20], vec![100, 200]);
    link(&freed, &middle);
    drop(freed);
    assert_eq!(
        panic_message(|| middle.borrow().consistency_check()),
        Some("Inv5: the left neighbour of the leaf [10, 20] does not link back to it".to_string())
    );
    // a right neighbour that has been freed:
    let middle: TestLeaf = leaf(4, vec![10, 20], vec![100, 200]);
    let freed: TestLeaf = leaf(4, vec![50, 60], vec![500, 600]);
    link(&middle, &freed);
    drop(freed);
    assert_eq!(
        panic_message(|| middle.borrow().consistency_check()),
        Some("Inv5: the right neighbour of the leaf [10, 20] does not link back to it".to_string())
    );
}

/// The consistency check of a single leaf linked to itself on both sides reports that it is its own left neighbour
/// (Inv5), as Python does.
///
/// Its links lead back to itself, so the check that the neighbour links back passes. Would fail if the check took a
/// leaf linked to itself for a valid chain.
#[test]
fn consistency_check_of_a_leaf_finds_a_leaf_linked_to_itself() {
    let alone: TestLeaf = leaf(4, vec![10, 20], vec![100, 200]);
    link(&alone, &alone);
    assert_eq!(
        panic_message(|| alone.borrow().consistency_check()),
        Some("Inv5: the leaf [10, 20] is its own left neighbour".to_string())
    );
}

/// A range scan ends at a link to a freed leaf, even if leaves behind it still live.
///
/// Would fail if the scan followed a link that leads nowhere, or skipped to a leaf behind it.
#[test]
fn range_scan_ends_at_a_link_to_a_freed_leaf() {
    // the chain [1 2] <-> [3 4] <-> [5 6]; a scan from the first leaf reaches all three:
    let first: TestLeaf = leaf(4, vec![1, 2], vec![10, 20]);
    let second: TestLeaf = leaf(4, vec![3, 4], vec![30, 40]);
    let third: TestLeaf = leaf(4, vec![5, 6], vec![50, 60]);
    link(&first, &second);
    link(&second, &third);
    assert_eq!(
        first.borrow().get_all_in_range(&1, &6),
        vec![10, 20, 30, 40, 50, 60]
    );

    // the second leaf freed, the scan ends after the first:
    drop(second);
    assert_eq!(first.borrow().get_all_in_range(&1, &6), vec![10, 20]);
    assert_eq!(third.borrow().keys, vec![5, 6]);
}
