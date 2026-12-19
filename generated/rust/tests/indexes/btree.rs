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

//! Rust-only tests of the B+-tree (no Python counterpart): the order of insert and split, and the errors.

use explaindb::BPlusTree;
use explaindb::StoreError;
use explaindb::indexes::btree::Node;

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
