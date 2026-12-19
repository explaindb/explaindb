// Code generated from system/tests/indexes/test_btree_counting_leaves.py. DO NOT EDIT.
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

//! Tests of `BPlusTree::convert_to_counting_leaf_tree`, which replaces the leaves with leaves that only count keys
//! (Python: `system/tests/indexes/test_btree_counting_leaves.py`).

use std::cell::RefCell;
use std::rc::Rc;

use explaindb::BPlusTree;
use explaindb::indexes::btree::{Inner, Node};

/// An inner node of the tests, shared with the tree, so that the test can compare it with the nodes of a later walk.
type InnerRef = Rc<RefCell<Inner<i64, i64>>>;

/// Returns the inner nodes of `tree` level by level, from the root down: one list per level of inner nodes, each
/// from left to right, the root's level first; an empty list if the root is a leaf. The leaves of the tree may be
/// leaves or counting leaves.
fn inner_levels(tree: &BPlusTree<i64, i64>) -> Vec<Vec<InnerRef>> {
    let mut levels: Vec<Vec<InnerRef>> = Vec::new();
    let mut level: Vec<Node<i64, i64>> = vec![tree.root.clone()];

    // all leaves lie at the same depth, so a level holds either inner nodes only or
    // leaves only; walk down until the level of the leaves:
    loop {
        let inner_nodes: Vec<InnerRef> = level
            .iter()
            .filter_map(|node| match node {
                Node::Inner(inner) => Some(Rc::clone(inner)),
                _ => None,
            })
            .collect();
        if inner_nodes.is_empty() {
            return levels;
        }
        level = inner_nodes
            .iter()
            .flat_map(|node| node.borrow().children.clone())
            .collect();
        levels.push(inner_nodes);
    }
}

/// Returns the children of the inner nodes of `level`, from left to right.
fn children_of(level: &[InnerRef]) -> Vec<Node<i64, i64>> {
    level
        .iter()
        .flat_map(|node| node.borrow().children.clone())
        .collect()
}

/// Converting a tree whose leaves already count replaces them with new counting leaves, whose counts start at zero,
/// and keeps the inner nodes.
///
/// Checked for a tree with one level of inner nodes and for one with three. Would fail if the conversion recognised
/// only leaves that store keys, not counting leaves, as the level below the last level of inner nodes.
#[test]
fn test_converting_twice_replaces_the_counting_leaves() {
    for (label, number_of_keys, number_of_inner_levels) in
        [("two levels", 5, 1), ("four levels", 30, 3)]
    {
        // a tree with inner capacity 3 and leaf capacity 4 that holds the
        // keys 0 to number_of_keys - 1:
        let keys: Vec<i64> = (0..number_of_keys).collect();
        let mut tree: BPlusTree<i64, i64> = BPlusTree::new(3, 4);
        for key in &keys {
            tree.put(*key, *key);
        }

        // the first conversion; the counting leaves then count every key
        // put into the tree again:
        tree.convert_to_counting_leaf_tree().unwrap();
        for key in &keys {
            tree.put(*key, *key);
        }
        assert_eq!(number_of_keys as usize, tree.size(), "case {label}");

        // remember the inner nodes of each level and a copy of their keys;
        // the number of levels makes sure the label of the case is right:
        let levels: Vec<Vec<InnerRef>> = inner_levels(&tree);
        assert_eq!(number_of_inner_levels, levels.len(), "case {label}");
        let keys_per_level: Vec<Vec<Vec<i64>>> = levels
            .iter()
            .map(|level| {
                level
                    .iter()
                    .map(|node| node.borrow().keys.clone())
                    .collect()
            })
            .collect();

        // remember the counting leaves of the first conversion:
        let old_leaves: Vec<Node<i64, i64>> = children_of(&levels[levels.len() - 1]);

        // the second conversion keeps every inner node, level by level:
        tree.convert_to_counting_leaf_tree().unwrap();
        let levels_after: Vec<Vec<InnerRef>> = inner_levels(&tree);
        assert_eq!(
            levels.iter().map(Vec::len).collect::<Vec<usize>>(),
            levels_after.iter().map(Vec::len).collect::<Vec<usize>>(),
            "case {label}"
        );
        for (level, level_after) in levels.iter().zip(&levels_after) {
            for (node, node_after) in level.iter().zip(level_after) {
                assert!(Rc::ptr_eq(node, node_after), "case {label}");
            }
        }

        // the inner nodes keep their keys:
        let keys_per_level_after: Vec<Vec<Vec<i64>>> = levels_after
            .iter()
            .map(|level| {
                level
                    .iter()
                    .map(|node| node.borrow().keys.clone())
                    .collect()
            })
            .collect();
        assert_eq!(keys_per_level, keys_per_level_after, "case {label}");

        // every child of the last level of inner nodes is a counting leaf
        // whose count starts at zero, so the tree counts no key yet:
        let new_leaves: Vec<Node<i64, i64>> = children_of(&levels_after[levels_after.len() - 1]);
        for child in &new_leaves {
            assert!(matches!(child, Node::CountingLeaf(_)), "case {label}");
            assert_eq!(0, child.size(), "case {label}");
        }
        assert_eq!(0, tree.size(), "case {label}");

        // each of these counting leaves is a new one, not one of the first
        // conversion:
        assert_eq!(old_leaves.len(), new_leaves.len(), "case {label}");
        for (old_leaf, new_leaf) in old_leaves.iter().zip(&new_leaves) {
            assert!(!old_leaf.ptr_eq(new_leaf), "case {label}");
        }

        // the new counting leaves count every key put into the tree again:
        for key in &keys {
            tree.put(*key, *key);
        }
        assert_eq!(number_of_keys as usize, tree.size(), "case {label}");
    }
}
