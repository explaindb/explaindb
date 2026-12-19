// Code generated from system/tests/indexes/test_btree_invariants.py. DO NOT EDIT.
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

//! Tests that `BPlusTree::consistency_check` accepts valid B+-trees and finds each broken invariant (Python:
//! `system/tests/indexes/test_btree_invariants.py`).
//!
//! The five invariants are those of lecture 06a (slide "B-Tree Invariants and Rules"). Most broken trees are the
//! example tree of the lecture with one change each. A link of the chain of leaves does not keep its leaf alive, so
//! each test keeps the trees and leaves it checks in variables (Python keeps a leaf alive as long as a link points to
//! it).

use std::cell::RefCell;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::rc::Rc;

use explaindb::BPlusTree;
use explaindb::indexes::btree::{Inner, Leaf, Node};

use crate::test_indexing::SplitMix64;

/// A leaf of the tests, shared so that it can be linked to its neighbours and changed after the tree is built.
type TestLeaf = Rc<RefCell<Leaf<i64, i64>>>;

/// Returns a new leaf with the capacity `capacity`, the keys `keys` and the values `values` (Python:
/// `BPlusTree.Leaf(capacity, keys, values)`).
fn leaf(capacity: usize, keys: Vec<i64>, values: Vec<i64>) -> TestLeaf {
    Rc::new(RefCell::new(Leaf::new(capacity, keys, values)))
}

/// Links the given leaves to their neighbours in the given order, in both directions, and returns them as a list.
fn linked(leaves: &[TestLeaf]) -> Vec<TestLeaf> {
    for pair in leaves.windows(2) {
        pair[0].borrow_mut().next = Some(Rc::downgrade(&pair[1]));
        pair[1].borrow_mut().previous = Some(Rc::downgrade(&pair[0]));
    }
    leaves.to_vec()
}

/// Returns the given leaves as nodes, the children of an inner node.
fn nodes(leaves: &[TestLeaf]) -> Vec<Node<i64, i64>> {
    leaves
        .iter()
        .map(|leaf| Node::Leaf(Rc::clone(leaf)))
        .collect()
}

/// Returns the six linked leaves of the example tree of lecture 06a, with leaf capacity 4: [3 8 9 11], [14 18 20],
/// [21 22 25 31], [32 34 36], [39 41], [44 46 49], valued 1 to 19.
fn example_leaves() -> Vec<TestLeaf> {
    linked(&[
        leaf(4, vec![3, 8, 9, 11], vec![1, 2, 3, 4]),
        leaf(4, vec![14, 18, 20], vec![5, 6, 7]),
        leaf(4, vec![21, 22, 25, 31], vec![8, 9, 10, 11]),
        leaf(4, vec![32, 34, 36], vec![12, 13, 14]),
        leaf(4, vec![39, 41], vec![15, 16]),
        leaf(4, vec![44, 46, 49], vec![17, 18, 19]),
    ])
}

/// Returns a tree with the capacities `inner_capacity` and `leaf_capacity` whose root is the node `root` (Python
/// passes the capacities 3 and 4 by default).
fn tree_with_root(
    root: Node<i64, i64>,
    inner_capacity: usize,
    leaf_capacity: usize,
) -> BPlusTree<i64, i64> {
    let mut tree: BPlusTree<i64, i64> = BPlusTree::new(inner_capacity, leaf_capacity);
    tree.root = root;
    tree
}

/// Returns the example tree of lecture 06a over the six leaves `leaves` (Python: by default those of
/// [`example_leaves`]): root [32] over the inner nodes [13 21] and [38 43], with inner capacity 3 and leaf capacity
/// 4.
fn example_tree(leaves: &[TestLeaf]) -> BPlusTree<i64, i64> {
    let left: Inner<i64, i64> = Inner::new(3, vec![13, 21], nodes(&leaves[..3]));
    let right: Inner<i64, i64> = Inner::new(3, vec![38, 43], nodes(&leaves[3..]));
    tree_with_root(
        Node::from(Inner::new(
            3,
            vec![32],
            vec![Node::from(left), Node::from(right)],
        )),
        3,
        4,
    )
}

/// Returns the inner node of `tree` reached from the root through the children at the positions `path`, e.g.
/// `inner_node(&tree, &[1])` for the second child of the root.
///
/// # Panics
///
/// If a node on the way is not an inner node.
fn inner_node(tree: &BPlusTree<i64, i64>, path: &[usize]) -> Rc<RefCell<Inner<i64, i64>>> {
    let mut node: Node<i64, i64> = tree.root.clone();
    // follow the path; only an inner node has children:
    for position in path {
        let Node::Inner(inner) = &node else {
            panic!("expected an inner node on the path {path:?}");
        };
        let child: Node<i64, i64> = inner.borrow().children[*position].clone();
        node = child;
    }
    match node {
        Node::Inner(inner) => inner,
        _ => panic!("expected an inner node at the end of the path {path:?}"),
    }
}

/// Runs `operation` and returns the message of its panic, or `None` if it did not panic (Python: the message of the
/// `AssertionError` or `NotImplementedError`).
fn panic_message(operation: impl FnOnce()) -> Option<String> {
    // AssertUnwindSafe: the test only reads the message after the panic:
    let payload: Box<dyn std::any::Any + Send> = catch_unwind(AssertUnwindSafe(operation)).err()?;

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

/// Asserts that the consistency check of `tree` panics with a message that starts with `expected` (Python:
/// `assertRaisesRegex` with `^expected`); `case` names the case in the assertion messages (Python: the subtest).
fn assert_check_fails(tree: &BPlusTree<i64, i64>, expected: &str, case: &str) {
    let message: Option<String> = panic_message(|| tree.consistency_check());
    assert!(
        message
            .as_deref()
            .is_some_and(|message| message.starts_with(expected)),
        "case {case}: expected a panic starting with {expected:?}, got {message:?}"
    );
}

// Valid B+-trees pass the consistency check (Python: `ValidTreeTest`):

/// The example tree of lecture 06a keeps all five invariants.
#[test]
fn test_the_example_tree_of_the_lecture_is_valid() {
    example_tree(&example_leaves()).consistency_check();
}

/// A tree keeps all five invariants after every single put, for several capacities and insert orders.
///
/// The smallest capacities split the most nodes; inner capacity 1 creates inner nodes with no key and one pointer, the
/// fewest that a node with room for two pointers may have. Ascending and descending keys always split the same end of
/// the tree.
#[test]
fn test_every_tree_built_by_put_is_valid() {
    let mut shuffler: SplitMix64 = SplitMix64::new(42);
    for (inner_capacity, leaf_capacity) in [(1, 1), (1, 3), (2, 1), (2, 2), (3, 4), (4, 3), (5, 2)]
    {
        for order in ["ascending", "descending", "random"] {
            let case: String =
                format!("inner={inner_capacity}, leaf={leaf_capacity}, order={order}");

            // the keys 0 to 99 in the given order:
            let mut keys: Vec<i64> = (0..100).collect();
            if order == "descending" {
                keys.reverse();
            } else if order == "random" {
                shuffler.shuffle(&mut keys);
            }

            // put them one by one and check the tree after each put:
            let mut tree: BPlusTree<i64, i64> = BPlusTree::new(inner_capacity, leaf_capacity);
            for key in keys {
                tree.put(key, key * 10);
                if let Some(message) = panic_message(|| tree.consistency_check()) {
                    panic!("case {case}, after the put of {key}: {message}");
                }
            }
            assert_eq!(100, tree.size(), "case {case}");
        }
    }
}

/// A root may be less than half full: an empty tree and a root leaf with one of four entries are valid.
#[test]
fn test_a_root_may_be_less_than_half_full() {
    // the empty tree, a single empty leaf:
    BPlusTree::<i64, i64>::new(3, 4).consistency_check();

    // a root leaf with one key:
    let mut tree: BPlusTree<i64, i64> = BPlusTree::new(3, 4);
    tree.put(7, 70);
    tree.consistency_check();
}

/// The right subtree of the example tree is a valid B+-tree on its own, although its first leaf has a left neighbour.
#[test]
fn test_a_subtree_is_valid_on_its_own() {
    // the tree stays alive while its right subtree is checked, as the left neighbour of the subtree's first leaf
    // belongs to the left subtree:
    let tree: BPlusTree<i64, i64> = example_tree(&example_leaves());
    let subtree: Node<i64, i64> = Node::Inner(inner_node(&tree, &[1]));
    subtree.consistency_check();
}

// The consistency check finds each broken invariant of lecture 06a and names it (Python: `BrokenInvariantTest`):

/// A key outside the interval of its leaf breaks Inv1, below or above it.
#[test]
fn test_inv1_a_key_on_the_wrong_side_of_a_separator() {
    // 31 in the leaf right of the root's separator 32; also with the value of the 31 in the leaf left of it, as
    // the check looks at where a key is, not at its value:
    for value in [12, 11] {
        let leaves: Vec<TestLeaf> = example_leaves();
        leaves[3].borrow_mut().keys[0] = 31;
        leaves[3].borrow_mut().values[0] = value;
        let tree: BPlusTree<i64, i64> = example_tree(&leaves);
        assert_check_fails(
            &tree,
            "Inv1: key 31 is less than the separator 32 left",
            &format!("31 right of 32, value {value}"),
        );
    }

    // 13 in the first leaf, whose interval in its parent ends below the separator 13:
    let leaves: Vec<TestLeaf> = example_leaves();
    let last: usize = leaves[0].borrow().keys.len() - 1;
    leaves[0].borrow_mut().keys[last] = 13;
    let tree: BPlusTree<i64, i64> = example_tree(&leaves);
    assert_check_fails(
        &tree,
        "Inv1: key 13 is not less than the separator 13 right",
        "13 not below 13",
    );
}

/// A node other than the root that is less than half full breaks Inv2.
///
/// A leaf with capacity c needs c / 2 entries, an inner node with capacity c needs (c + 1) / 2 pointers, both rounded
/// up; the odd capacities 3 (leaf) and 4 (inner node) show the rounding.
#[test]
fn test_inv2_a_node_less_than_half_full() {
    // the leaf [39 41] with 39 only, 1 of 4 entries:
    let leaves: Vec<TestLeaf> = example_leaves();
    leaves[4].borrow_mut().keys = vec![39];
    leaves[4].borrow_mut().values = vec![15];
    let tree: BPlusTree<i64, i64> = example_tree(&leaves);
    assert_check_fails(
        &tree,
        "Inv2: the leaf [39] holds 1 of 4 entries",
        "leaf, capacity 4",
    );

    // a leaf with 1 of 3 entries, which needs 2:
    let leaves: Vec<TestLeaf> =
        linked(&[leaf(3, vec![1, 2], vec![1, 2]), leaf(3, vec![10], vec![3])]);
    let tree: BPlusTree<i64, i64> =
        tree_with_root(Node::from(Inner::new(3, vec![10], nodes(&leaves))), 3, 3);
    assert_check_fails(
        &tree,
        "Inv2: the leaf [10] holds 1 of 3 entries",
        "leaf, capacity 3",
    );

    // an inner node with no key and a single pointer, 1 of 4, to one leaf with the keys 32 to 41:
    let mut first_four: Vec<TestLeaf> = example_leaves()[..3].to_vec();
    first_four.push(leaf(4, vec![32, 34, 39, 41], vec![1, 2, 3, 4]));
    let leaves: Vec<TestLeaf> = linked(&first_four);
    let left: Inner<i64, i64> = Inner::new(3, vec![13, 21], nodes(&leaves[..3]));
    let right: Inner<i64, i64> = Inner::new(3, vec![], nodes(&leaves[3..]));
    let tree: BPlusTree<i64, i64> = tree_with_root(
        Node::from(Inner::new(
            3,
            vec![32],
            vec![Node::from(left), Node::from(right)],
        )),
        3,
        4,
    );
    assert_check_fails(
        &tree,
        "Inv2: the inner node [] has 1 of 4 pointers",
        "inner node, capacity 3",
    );

    // an inner node with 2 of 5 pointers, which needs 3:
    let leaves: Vec<TestLeaf> =
        linked(&[1, 10, 20, 30, 40].map(|k: i64| leaf(2, vec![k, k + 1], vec![k, k + 1])));
    let left: Inner<i64, i64> = Inner::new(4, vec![10], nodes(&leaves[..2]));
    let right: Inner<i64, i64> = Inner::new(4, vec![30, 40], nodes(&leaves[2..]));
    let tree: BPlusTree<i64, i64> = tree_with_root(
        Node::from(Inner::new(
            4,
            vec![20],
            vec![Node::from(left), Node::from(right)],
        )),
        4,
        2,
    );
    assert_check_fails(
        &tree,
        "Inv2: the inner node [10] has 2 of 5 pointers",
        "inner node, capacity 4",
    );
}

/// Leaves at different depths break Inv3: the root points to an inner node and directly to a leaf.
#[test]
fn test_inv3_leaves_at_different_depths() {
    // the three left leaves below an inner node, a fourth leaf directly below the root, which ends the chain:
    let leaves: Vec<TestLeaf> = linked(&example_leaves()[..4]);
    leaves[3].borrow_mut().next = None;
    let left: Inner<i64, i64> = Inner::new(3, vec![13, 21], nodes(&leaves[..3]));
    let tree: BPlusTree<i64, i64> = tree_with_root(
        Node::from(Inner::new(
            3,
            vec![32],
            vec![Node::from(left), Node::Leaf(Rc::clone(&leaves[3]))],
        )),
        3,
        4,
    );
    assert_check_fails(
        &tree,
        "Inv3: the subtrees below the inner node [32] have different heights [1, 0]",
        "leaf beside an inner node",
    );
}

/// Keys out of order or twice inside a node, and more keys than its capacity, break Inv4.
#[test]
fn test_inv4_keys_out_of_order_or_too_many() {
    // 8 before 3 in the first leaf:
    let leaves: Vec<TestLeaf> = example_leaves();
    leaves[0].borrow_mut().keys[..2].copy_from_slice(&[8, 3]);
    let tree: BPlusTree<i64, i64> = example_tree(&leaves);
    assert_check_fails(
        &tree,
        "Inv4: the keys of the leaf [8, 3, 9, 11] are not sorted",
        "leaf out of order",
    );

    // 8 twice in the first leaf:
    let leaves: Vec<TestLeaf> = example_leaves();
    leaves[0].borrow_mut().keys[2] = 8;
    let tree: BPlusTree<i64, i64> = example_tree(&leaves);
    assert_check_fails(
        &tree,
        "Inv4: the leaf [3, 8, 8, 11] holds a key twice",
        "key twice in a leaf",
    );

    // the separators [21 13] of the left inner node out of order; this also leaves a pointer with an empty
    // interval (Inv1), but the order of the keys is checked first:
    let tree: BPlusTree<i64, i64> = example_tree(&example_leaves());
    inner_node(&tree, &[0]).borrow_mut().keys = vec![21, 13];
    assert_check_fails(
        &tree,
        "Inv4: the keys of the inner node [21, 13] are not sorted",
        "inner node out of order",
    );

    // the separator 43 twice in the right inner node, over four leaves; this, too, leaves an empty interval:
    let leaves: Vec<TestLeaf> = example_leaves();
    let extra: TestLeaf = leaf(4, vec![50, 51], vec![1, 2]);
    linked(&[Rc::clone(&leaves[5]), Rc::clone(&extra)]);
    let left: Inner<i64, i64> = Inner::new(3, vec![13, 21], nodes(&leaves[..3]));
    let mut right_children: Vec<Node<i64, i64>> = nodes(&leaves[3..]);
    right_children.push(Node::Leaf(Rc::clone(&extra)));
    let right: Inner<i64, i64> = Inner::new(3, vec![38, 43, 43], right_children);
    let tree: BPlusTree<i64, i64> = tree_with_root(
        Node::from(Inner::new(
            3,
            vec![32],
            vec![Node::from(left), Node::from(right)],
        )),
        3,
        4,
    );
    assert_check_fails(
        &tree,
        "Inv4: the keys of the inner node [38, 43, 43] are not sorted",
        "separator twice",
    );

    // five entries in a leaf of capacity 4:
    let leaves: Vec<TestLeaf> = example_leaves();
    leaves[0].borrow_mut().keys = vec![3, 8, 9, 10, 11];
    leaves[0].borrow_mut().values = vec![1, 2, 3, 4, 5];
    let tree: BPlusTree<i64, i64> = example_tree(&leaves);
    assert_check_fails(
        &tree,
        "Inv4: the leaf [3, 8, 9, 10, 11] holds 5 entries, more than its capacity 4",
        "leaf over capacity",
    );

    // four keys in a root of capacity 3, over five leaves:
    let leaves: Vec<TestLeaf> =
        linked(&[0, 10, 20, 30, 40].map(|k: i64| leaf(4, vec![k, k + 1], vec![k, k + 1])));
    let tree: BPlusTree<i64, i64> = tree_with_root(
        Node::from(Inner::new(3, vec![10, 20, 30, 40], nodes(&leaves))),
        3,
        4,
    );
    assert_check_fails(
        &tree,
        "Inv4: the inner node [10, 20, 30, 40] holds 4 keys, more than its capacity 3",
        "inner node over capacity",
    );
}

/// A missing link, links in the wrong order or backwards, and links beyond the first or last leaf break Inv5.
///
/// A link that points backwards would make a range query run in a circle; the check finds it without following the
/// links.
#[test]
fn test_inv5_leaves_not_linked_to_their_neighbours() {
    // the third leaf without a link to the fourth, which lies in the other subtree of the root:
    let leaves: Vec<TestLeaf> = example_leaves();
    leaves[2].borrow_mut().next = None;
    let tree: BPlusTree<i64, i64> = example_tree(&leaves);
    assert_check_fails(
        &tree,
        "Inv5: the neighbouring leaves [21, 22, 25, 31] and [32, 34, 36] are not linked",
        "missing link between subtrees",
    );

    // the first leaf without a link to the second, both below the same inner node:
    let leaves: Vec<TestLeaf> = example_leaves();
    leaves[0].borrow_mut().next = None;
    let tree: BPlusTree<i64, i64> = example_tree(&leaves);
    assert_check_fails(
        &tree,
        "Inv5: the neighbouring leaves [3, 8, 9, 11] and [14, 18, 20] are not linked",
        "missing link inside a subtree",
    );

    // the first two leaves linked in the wrong order, with links in both directions that fit each other:
    let leaves: Vec<TestLeaf> = example_leaves();
    linked(&[
        Rc::clone(&leaves[1]),
        Rc::clone(&leaves[0]),
        Rc::clone(&leaves[2]),
    ]);
    leaves[1].borrow_mut().previous = None;
    let tree: BPlusTree<i64, i64> = example_tree(&leaves);
    assert_check_fails(
        &tree,
        "Inv5: the neighbouring leaves [3, 8, 9, 11] and [14, 18, 20] are not linked",
        "links in the wrong order",
    );

    // the third leaf linked back to the first:
    let leaves: Vec<TestLeaf> = example_leaves();
    leaves[2].borrow_mut().next = Some(Rc::downgrade(&leaves[0]));
    let tree: BPlusTree<i64, i64> = example_tree(&leaves);
    assert_check_fails(
        &tree,
        "Inv5: the neighbouring leaves [21, 22, 25, 31] and [32, 34, 36] are not linked",
        "link backwards",
    );

    // a leaf outside the tree linked before the first leaf, and one after the last leaf, in both directions; the
    // variables keep the leaves outside the tree alive:
    let leaves: Vec<TestLeaf> = example_leaves();
    let before_first: TestLeaf = leaf(4, vec![1, 2], vec![1, 2]);
    linked(&[Rc::clone(&before_first), Rc::clone(&leaves[0])]);
    let tree: BPlusTree<i64, i64> = example_tree(&leaves);
    assert_check_fails(
        &tree,
        "Inv5: the first leaf [3, 8, 9, 11] has a left neighbour",
        "link beyond the first leaf",
    );
    let leaves: Vec<TestLeaf> = example_leaves();
    let after_last: TestLeaf = leaf(4, vec![50, 51], vec![1, 2]);
    linked(&[Rc::clone(&leaves[5]), Rc::clone(&after_last)]);
    let tree: BPlusTree<i64, i64> = example_tree(&leaves);
    assert_check_fails(
        &tree,
        "Inv5: the last leaf [44, 46, 49] has a right neighbour",
        "link beyond the last leaf",
    );
}

// The consistency check finds trees whose nodes do not fit together, and fails instead of running forever (Python:
// `BrokenStructureTest`):

/// A leaf of capacity 1 in a tree of leaf capacity 4 is reported, although it would count as half full.
#[test]
fn test_a_node_with_another_capacity_than_the_tree() {
    let mut leaves: Vec<TestLeaf> = example_leaves();
    leaves[4] = leaf(1, vec![39], vec![15]);
    let leaves: Vec<TestLeaf> = linked(&leaves);
    let tree: BPlusTree<i64, i64> = example_tree(&leaves);
    assert_check_fails(
        &tree,
        "the leaf [39] has capacity 1, the tree's leaves 4",
        "leaf of capacity 1",
    );
}

/// A pointer back up to the root, and a leaf with two parents, are reported instead of looping forever.
#[test]
fn test_a_node_reached_twice() {
    // the first pointer of the left inner node leads back up to the root; the cycle of owners keeps this tree from
    // ever being freed, which only this test does:
    let tree: BPlusTree<i64, i64> = example_tree(&example_leaves());
    inner_node(&tree, &[0]).borrow_mut().children[0] = tree.root.clone();
    assert_check_fails(&tree, "the pointers reach a node twice", "pointer back up");

    // the third leaf is also the first child of the right inner node:
    let tree: BPlusTree<i64, i64> = example_tree(&example_leaves());
    let third_leaf: Node<i64, i64> = inner_node(&tree, &[0]).borrow().children[2].clone();
    inner_node(&tree, &[1]).borrow_mut().children[0] = third_leaf;
    assert_check_fails(
        &tree,
        "the pointers reach a node twice",
        "leaf with two parents",
    );
}

/// A tree whose leaves only count (see `convert_to_counting_leaf_tree`) is not supported: the check panics with a
/// message that says so (Python: `NotImplementedError`).
#[test]
fn test_a_tree_with_counting_leaves_is_not_supported() {
    // a tree of four levels, three of inner nodes and the leaves, whose leaves are then replaced by counting leaves:
    let mut tree: BPlusTree<i64, i64> = BPlusTree::new(3, 4);
    for key in 0..30 {
        tree.put(key, key);
    }
    tree.convert_to_counting_leaf_tree().unwrap();

    assert_eq!(
        panic_message(|| tree.consistency_check()),
        Some("the consistency check does not support trees with counting leaves".to_string())
    );
}
