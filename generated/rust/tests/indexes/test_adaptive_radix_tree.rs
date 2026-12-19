// Code generated from system/tests/indexes/test_adaptive_radix_tree.py. DO NOT EDIT.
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

//! Tests for the adaptive radix tree (ART): its four node types, its inserts, its lookups and its sizes (Python:
//! `system/tests/indexes/test_adaptive_radix_tree.py`).

use std::collections::HashMap;
use std::panic::{AssertUnwindSafe, catch_unwind};

use explaindb::StoreError;
use explaindb::indexes::adaptive_radix_tree::{
    AdaptiveRadixTree, InnerNode, InsertEvent, InsertInfo, Leaf, NODE_TYPES, Node, Node4, Node16,
    Node48, Node256, NodeType, SortedKeysNode, Structure, TreeStatistics,
};
use indexmap::IndexMap;

/// Returns the bytes written in the hexadecimal digits `key_hex`, two per byte (Python: `bytes.fromhex`).
fn from_hex(key_hex: &str) -> Vec<u8> {
    (0..key_hex.len())
        .step_by(2)
        .map(|position| u8::from_str_radix(&key_hex[position..position + 2], 16).unwrap())
        .collect()
}

/// Returns a new leaf of the example of Figure 5 of the paper whose key and value are `letter` (Python: the module
/// constants `CHILD_A` to `CHILD_D`, one object each; a Rust node owns its children, so every use gets a new leaf).
fn child(letter: &str) -> Node<String> {
    Node::Leaf(Leaf {
        key: letter.as_bytes().to_vec(),
        value: letter.to_string(),
    })
}

/// Returns a new leaf with the one-byte key `byte` and the value `value`.
fn leaf_of_byte(byte: u8, value: &str) -> Node<String> {
    Node::Leaf(Leaf {
        key: vec![byte],
        value: value.to_string(),
    })
}

/// Returns the value of the leaf `node`, or `None` if there is no node (Python checks that it is the same leaf object
/// with `assertIs`; here the leaves are told apart by their values).
///
/// # Panics
///
/// If the node is an inner node.
fn value_of(node: Option<&Node<String>>) -> Option<&str> {
    node.map(|node| match node {
        Node::Leaf(leaf) => leaf.value.as_str(),
        Node::Inner(_) => panic!("an inner node, not a leaf"),
    })
}

/// Returns the pairs (partial key, value of the leaf) of the children `children`, which are leaves.
fn values_of(children: Vec<(u8, &Node<String>)>) -> Vec<(u8, &str)> {
    children
        .into_iter()
        .map(|(byte, child)| (byte, value_of(Some(child)).unwrap()))
        .collect()
}

/// Returns the structure of a leaf whose key has the hexadecimal digits `key_hex`, see
/// [`AdaptiveRadixTree::structure`].
fn leaf(key_hex: &str) -> Structure {
    Structure::Leaf(from_hex(key_hex))
}

/// Returns the structure of an inner node of the type `node_type` with the prefix `prefix` and the pairs (partial key,
/// structure of the child) `children` (Python writes the tuple of the structure directly).
fn inner(node_type: NodeType, prefix: &[u8], children: Vec<(u8, Structure)>) -> Structure {
    Structure::Inner {
        node_type,
        prefix: prefix.to_vec(),
        children,
    }
}

/// Returns the numbers of inner nodes of the four types, smallest first, as [`TreeStatistics::nodes`] holds them
/// (Python writes the dict directly).
fn nodes(counts: [usize; 4]) -> IndexMap<NodeType, usize> {
    NODE_TYPES.into_iter().zip(counts).collect()
}

/// Returns a tree with the keys `keys_hex`, written in hexadecimal digits and inserted in the given order; the value of
/// a key is its hexadecimal text; `key_length` is the length of the keys in bytes.
fn tree_of(key_length: usize, keys_hex: &[&str]) -> AdaptiveRadixTree<String> {
    let mut tree: AdaptiveRadixTree<String> = AdaptiveRadixTree::new(key_length).unwrap();
    for key_hex in keys_hex {
        tree.put(&from_hex(key_hex), key_hex.to_string()).unwrap();
    }
    tree
}

/// Returns a new node of the type `node_type` without children and without prefix (Python: calls the class,
/// `node_type()`).
fn new_node(node_type: NodeType) -> Box<dyn InnerNode<String>> {
    match node_type {
        NodeType::Node4 => Box::new(Node4::<String>::new(Vec::new())),
        NodeType::Node16 => Box::new(Node16::<String>::new(Vec::new())),
        NodeType::Node48 => Box::new(Node48::<String>::new(Vec::new())),
        NodeType::Node256 => Box::new(Node256::<String>::new(Vec::new())),
    }
}

/// Adds the children of Figure 5 of the paper to the node `node`, in the order b, a, c, d (Python: returns a new node
/// of a given type with them; here the caller creates the node, so that it can keep its concrete type).
fn figure_5_node(node: &mut dyn InnerNode<String>) {
    node.add_child(2, child("b"));
    node.add_child(0, child("a"));
    node.add_child(3, child("c"));
    node.add_child(255, child("d"));
}

/// Returns the root of `tree`, which is a leaf, or `None` if it is none.
fn root_leaf<V>(tree: &AdaptiveRadixTree<V>) -> Option<&Leaf<V>> {
    match &tree.root {
        Some(Node::Leaf(root)) => Some(root),
        _ => None,
    }
}

/// Runs `operation` and returns the message of its panic, or `None` if it did not panic (Python: `assertRaises`; a
/// copy of the helper of `test_indexing.rs` without its check of an armed attribute read).
fn panic_message<T>(operation: impl FnOnce() -> T) -> Option<String> {
    // AssertUnwindSafe: the test looks at the node after the panic on purpose, as Python's test does after the error:
    let outcome: Result<T, Box<dyn std::any::Any + Send>> =
        catch_unwind(AssertUnwindSafe(operation));

    // a panic carries its message as a `&str` (a literal) or as a `String` (a formatted message):
    let payload: Box<dyn std::any::Any + Send> = outcome.err()?;
    match payload.downcast::<String>() {
        Ok(message) => Some(*message),
        Err(payload) => Some(
            payload
                .downcast_ref::<&str>()
                .map_or_else(String::new, |message| message.to_string()),
        ),
    }
}

// The mapping from partial keys to children, the same for all four node types (Python: the class
// `NodeTypesTest`). Python runs a subtest per node type; here a loop names the type in the assertion messages.

/// The four types hold 4, 16, 48 and 256 children and take 52, 160, 656 and 2064 bytes (Table I of the paper), and
/// `NODE_TYPES` lists them smallest first.
///
/// Would fail if a size counted the header, the keys or the pointers with another width, or if the order of the
/// types changed.
#[test]
fn test_capacities_and_sizes_of_the_paper() {
    assert_eq!(
        [
            NodeType::Node4,
            NodeType::Node16,
            NodeType::Node48,
            NodeType::Node256
        ],
        NODE_TYPES
    );
    assert_eq!(
        vec![4, 16, 48, 256],
        NODE_TYPES
            .iter()
            .map(|node_type| node_type.capacity())
            .collect::<Vec<usize>>()
    );
    assert_eq!(
        vec![52, 160, 656, 2064],
        NODE_TYPES
            .iter()
            .map(|node_type| node_type.bytes())
            .collect::<Vec<usize>>()
    );
}

/// A node with children for the partial keys 255, 0 and 17 returns exactly these children, and `None` for the
/// partial keys next to them.
///
/// Would fail if the smallest or the largest partial key were not stored, or if an absent partial key led to the
/// child of another one.
#[test]
fn test_find_child_of_present_and_absent_partial_keys() {
    for node_type in NODE_TYPES {
        // a node with three children, the largest partial key added first:
        let mut node: Box<dyn InnerNode<String>> = new_node(node_type);
        node.add_child(255, child("a"));
        node.add_child(0, child("b"));
        node.add_child(17, child("c"));

        // the three partial keys lead to their children:
        assert_eq!(Some("a"), value_of(node.find_child(255)), "{node_type:?}");
        assert_eq!(Some("b"), value_of(node.find_child(0)), "{node_type:?}");
        assert_eq!(Some("c"), value_of(node.find_child(17)), "{node_type:?}");
        assert_eq!(3, node.number_of_children(), "{node_type:?}");

        // their neighbours have no child:
        for absent in [1, 16, 18, 254] {
            assert!(
                node.find_child(absent).is_none(),
                "{node_type:?}, partial key {absent}"
            );
        }
    }
}

/// A new node has no children: no partial key leads to a child.
///
/// Would fail if a new node came with a child for some partial key, e.g. by an array filled with position 0.
#[test]
fn test_node_without_children_finds_nothing() {
    for node_type in NODE_TYPES {
        let node: Box<dyn InnerNode<String>> = new_node(node_type);

        assert!(node.children().is_empty(), "{node_type:?}");
        assert_eq!(0, node.number_of_children(), "{node_type:?}");
        for byte in [0, 1, 255] {
            assert!(
                node.find_child(byte).is_none(),
                "{node_type:?}, partial key {byte}"
            );
        }
    }
}

/// Children added for the partial keys 200, 3, 255 and 0 are returned in the order 0, 3, 200, 255.
///
/// Would fail if the children came in the order in which they were added.
#[test]
fn test_children_are_ordered_by_partial_key() {
    for node_type in NODE_TYPES {
        let mut node: Box<dyn InnerNode<String>> = new_node(node_type);
        node.add_child(200, child("c"));
        node.add_child(3, child("b"));
        node.add_child(255, child("d"));
        node.add_child(0, child("a"));

        assert_eq!(
            vec![(0, "a"), (3, "b"), (200, "c"), (255, "d")],
            values_of(node.children()),
            "{node_type:?}"
        );
    }
}

/// Replacing the child of partial key 2 leaves the other three children and the number of children as they are.
///
/// Would fail if the new child were added next to the old one, or if it took the place of another child.
#[test]
fn test_replace_child_changes_one_child_only() {
    for node_type in NODE_TYPES {
        let mut node: Box<dyn InnerNode<String>> = new_node(node_type);
        figure_5_node(node.as_mut());

        node.replace_child(2, child("e"));

        assert_eq!(Some("e"), value_of(node.find_child(2)), "{node_type:?}");
        assert_eq!(
            vec![(0, "a"), (2, "e"), (3, "c"), (255, "d")],
            values_of(node.children()),
            "{node_type:?}"
        );
        assert_eq!(4, node.number_of_children(), "{node_type:?}");
    }
}

/// A node is full with 4, 16, 48 and 256 children, and not with one child less.
///
/// Would fail if a node counted as full one child early or late, so that it grew too early or overflowed.
#[test]
fn test_node_is_full_exactly_at_its_capacity() {
    // the capacities of the paper, written out so that the test does not take them from the node types:
    let capacities: HashMap<&str, usize> = HashMap::from([
        ("Node4", 4),
        ("Node16", 16),
        ("Node48", 48),
        ("Node256", 256),
    ]);
    for node_type in NODE_TYPES {
        let capacity: usize = capacities[node_type.name()];
        let last: u8 = u8::try_from(capacity - 1).unwrap();

        // one child less than the capacity:
        let mut node: Box<dyn InnerNode<String>> = new_node(node_type);
        for byte in 0..last {
            node.add_child(byte, leaf_of_byte(byte, "value"));
        }
        assert!(!node.is_full(), "{node_type:?}");

        // the last child fills the node:
        node.add_child(last, leaf_of_byte(last, "value"));
        assert!(node.is_full(), "{node_type:?}");
        assert_eq!(capacity, node.number_of_children(), "{node_type:?}");
    }
}

/// Adding a child to a full Node4, Node16 or Node48 panics (Python: `AssertionError`).
///
/// Would fail if a full node silently took a child beyond the size its type stands for.
#[test]
fn test_full_node_takes_no_further_child() {
    for node_type in [NodeType::Node4, NodeType::Node16, NodeType::Node48] {
        let mut node: Box<dyn InnerNode<String>> = new_node(node_type);
        for byte in 0..u8::try_from(node_type.capacity()).unwrap() {
            node.add_child(byte, leaf_of_byte(byte, "value"));
        }

        assert_eq!(
            Some("the node is full".to_string()),
            panic_message(|| node.add_child(255, child("d"))),
            "{node_type:?}"
        );
    }
}

/// Adding a second child for a partial key that has a child panics (Python: `AssertionError`).
///
/// Would fail if the second child were stored next to the first one or silently took its place.
#[test]
fn test_partial_key_takes_one_child_only() {
    for node_type in NODE_TYPES {
        let mut node: Box<dyn InnerNode<String>> = new_node(node_type);
        node.add_child(7, child("a"));

        assert_eq!(
            Some("the partial key has a child already".to_string()),
            panic_message(|| node.add_child(7, child("b"))),
            "{node_type:?}"
        );
    }
}

/// Replacing the child of a partial key that has no child panics (Python: `AssertionError`), and the node keeps its
/// children as they are.
///
/// Would fail if a node type added the new child instead, or replaced the child of another partial key.
#[test]
fn test_replace_child_needs_a_child_to_replace() {
    for node_type in NODE_TYPES {
        let mut node: Box<dyn InnerNode<String>> = new_node(node_type);
        figure_5_node(node.as_mut());

        // the partial keys 1 and 254 lie between the stored ones and have no child:
        for absent in [1, 254] {
            assert_eq!(
                Some("the partial key has no child".to_string()),
                panic_message(|| node.replace_child(absent, child("e"))),
                "{node_type:?}, partial key {absent}"
            );
        }

        // the four children are untouched:
        assert_eq!(
            vec![(0, "a"), (2, "b"), (3, "c"), (255, "d")],
            values_of(node.children()),
            "{node_type:?}"
        );
    }
}

// The arrays of the four node types for the example of Figure 5 of the paper: the partial keys 0, 2, 3 and 255 lead
// to the children a, b, c and d, which are added in the order b, a, c, d (Python: the class `NodeLayoutTest`).

/// A Node4 and a Node16 hold the partial keys 0, 2, 3, 255 in this order and the children a, b, c, d at the same
/// positions.
///
/// Would fail if the keys stood in the order in which they were added, or if a child did not move along with its
/// key.
#[test]
fn test_node4_and_node16_keep_keys_and_children_sorted() {
    let mut node4: Node4<String> = Node4::new(Vec::new());
    figure_5_node(&mut node4);
    let mut node16: Node16<String> = Node16::new(Vec::new());
    figure_5_node(&mut node16);

    for (node_type, keys, child_pointers) in [
        ("Node4", &node4.keys, &node4.child_pointers),
        ("Node16", &node16.keys, &node16.child_pointers),
    ] {
        assert_eq!(&vec![0, 2, 3, 255], keys, "{node_type}");
        assert_eq!(
            vec!["a", "b", "c", "d"],
            child_pointers
                .iter()
                .map(|pointer| value_of(Some(pointer)).unwrap())
                .collect::<Vec<&str>>(),
            "{node_type}"
        );
    }
}

/// A Node48 holds the children in the order b, a, c, d, and its child index of 256 entries holds the positions 1, 0,
/// 2 and 3 at the partial keys 0, 2, 3 and 255 and nothing elsewhere.
///
/// Would fail if the children were sorted, or if the child index held a position at a partial key without a child.
#[test]
fn test_node48_indexes_children_in_the_order_they_were_added() {
    let mut node: Node48<String> = Node48::new(Vec::new());
    figure_5_node(&mut node);

    // the pointers stand in the order in which the children were added:
    assert_eq!(
        vec!["b", "a", "c", "d"],
        node.child_pointers
            .iter()
            .map(|pointer| value_of(Some(pointer)).unwrap())
            .collect::<Vec<&str>>()
    );

    // the child index leads from each partial key to the position of its child:
    assert_eq!(256, node.child_index.len());
    assert_eq!(Some(1), node.child_index[0]);
    assert_eq!(Some(0), node.child_index[2]);
    assert_eq!(Some(2), node.child_index[3]);
    assert_eq!(Some(3), node.child_index[255]);

    // all other entries of the child index are empty:
    assert_eq!(
        vec![0, 2, 3, 255],
        (0..=u8::MAX)
            .zip(node.child_index.iter())
            .filter(|(_, position)| position.is_some())
            .map(|(byte, _)| byte)
            .collect::<Vec<u8>>()
    );
}

/// A Node48 with one child, at position 0 of its pointers, finds no child for any other partial key.
///
/// Would fail if an empty entry of the child index were read as position 0, which is the first child.
#[test]
fn test_node48_tells_position_0_from_no_child() {
    let mut node: Node48<String> = Node48::new(Vec::new());
    node.add_child(7, child("a"));

    assert_eq!(Some(0), node.child_index[7]);
    assert_eq!(Some("a"), value_of(node.find_child(7)));
    for absent in [0, 6, 8, 255] {
        assert!(node.find_child(absent).is_none(), "partial key {absent}");
    }
    assert_eq!(vec![(7, "a")], values_of(node.children()));
}

/// A Node256 holds the children a, b, c, d at the positions 0, 2, 3 and 255 of its 256 pointers, and the other 252
/// pointers are empty.
///
/// Would fail if the children were packed at the beginning of the array, as in the smaller node types.
#[test]
fn test_node256_holds_each_child_at_its_partial_key() {
    let mut node: Node256<String> = Node256::new(Vec::new());
    figure_5_node(&mut node);

    // the four children stand at their partial keys:
    assert_eq!(256, node.child_pointers.len());
    assert_eq!(Some("a"), value_of(node.child_pointers[0].as_ref()));
    assert_eq!(Some("b"), value_of(node.child_pointers[2].as_ref()));
    assert_eq!(Some("c"), value_of(node.child_pointers[3].as_ref()));
    assert_eq!(Some("d"), value_of(node.child_pointers[255].as_ref()));

    // everything else is empty:
    assert_eq!(
        252,
        node.child_pointers
            .iter()
            .filter(|pointer| pointer.is_none())
            .count()
    );
}

// The replacement of a node by a node of the next larger type (Python: the class `NodeGrowthTest`).

/// A full Node4 grows into a Node16, that one into a Node48 and that one into a Node256; each keeps the prefix and
/// all pairs of partial key and child.
///
/// Would fail if growing skipped a type, lost the prefix, or lost or renumbered a child. Python also checks that the
/// larger node is another object than the smaller one; a Rust node that `grown` returns is always a new one.
#[test]
fn test_each_type_grows_into_the_next_with_prefix_and_children() {
    // a full Node4 with a prefix; its partial keys go down from 255, so they are not added in sorted order:
    let value_for = |byte: u8| format!("value {byte}");
    let mut node: Box<dyn InnerNode<String>> = Box::new(Node4::<String>::new(vec![0x07, 0x08]));
    for byte in (252..=255).rev() {
        node.add_child(byte, leaf_of_byte(byte, &value_for(byte)));
    }

    // grow three times; before each further growth fill the node up to the capacity of its type:
    let steps: [(NodeType, usize); 3] = [
        (NodeType::Node16, 16),
        (NodeType::Node48, 48),
        (NodeType::Node256, 256),
    ];
    for (larger_type, capacity) in steps {
        let pairs: Vec<(u8, String)> = values_of(node.children())
            .into_iter()
            .map(|(byte, value)| (byte, value.to_string()))
            .collect();

        // the larger node is a node of the next type with the same prefix and children:
        node = node.grown();
        assert_eq!(larger_type, node.node_type());
        assert_eq!(&[0x07, 0x08], node.prefix(), "{larger_type:?}");
        assert_eq!(
            pairs
                .iter()
                .map(|(byte, value)| (*byte, value.as_str()))
                .collect::<Vec<(u8, &str)>>(),
            values_of(node.children()),
            "{larger_type:?}"
        );
        for (byte, value) in &pairs {
            assert_eq!(
                Some(value.as_str()),
                value_of(node.find_child(*byte)),
                "{larger_type:?}"
            );
        }

        // fill it with the next smaller partial keys:
        for byte in (256 - capacity..=255 - pairs.len()).rev() {
            let byte: u8 = u8::try_from(byte).unwrap();
            node.add_child(byte, leaf_of_byte(byte, &value_for(byte)));
        }
        assert!(node.is_full(), "{larger_type:?}");
    }

    // the Node256 holds all 256 children at their partial keys:
    let all: Vec<(u8, String)> = (0..=u8::MAX).map(|byte| (byte, value_for(byte))).collect();
    assert_eq!(
        all.iter()
            .map(|(byte, value)| (*byte, value.as_str()))
            .collect::<Vec<(u8, &str)>>(),
        values_of(node.children())
    );
}

/// Growing a Node256 panics, as there is no larger type (Python: `ValueError`).
///
/// Would fail if a Node256 returned itself or another node, which hides a mistake of the caller.
#[test]
fn test_node256_does_not_grow() {
    let mut node: Box<dyn InnerNode<String>> = new_node(NodeType::Node256);
    figure_5_node(node.as_mut());

    assert_eq!(
        Some("a Node256 cannot grow".to_string()),
        panic_message(|| node.grown())
    );
}

// The empty tree, the tree of one key, and the checks of put and get (Python: the class `TreeBasicsTest`).

/// A new tree has no root, no keys, no structure, only zeros as statistics, and shows as "(empty)".
///
/// Would fail if a new tree came with a node, or if a method did not handle the missing root.
#[test]
fn test_empty_tree() {
    let tree: AdaptiveRadixTree<String> = AdaptiveRadixTree::new(4).unwrap();

    // no root and no keys:
    assert!(tree.root.is_none());
    assert_eq!(0, tree.size());
    assert_eq!(Ok(None), tree.get(&from_hex("01020304")));
    assert_eq!(None, tree.structure());

    // all sizes are zero:
    assert_eq!(
        TreeStatistics {
            keys: 0,
            nodes: nodes([0, 0, 0, 0]),
            inner_node_bytes: 0,
            height: 0,
        },
        tree.statistics()
    );
    assert_eq!(0, tree.statistics().inner_nodes());

    // the printed tree says that it is empty:
    assert_eq!("AdaptiveRadixTree:\n\t(empty)\n", tree.to_string());
}

/// The first key becomes a leaf that is the root: the tree has no inner node and the height 0.
///
/// Would fail if the first key created an inner node, which lazy expansion avoids.
#[test]
fn test_one_key_is_a_leaf_as_root() {
    let mut tree: AdaptiveRadixTree<String> = AdaptiveRadixTree::new(4).unwrap();

    // the insert reports the first leaf:
    let info: InsertInfo = tree.put(&from_hex("01020304"), "a".to_string()).unwrap();
    assert_eq!(vec![InsertEvent::FirstLeaf { depth: 0 }], info.events);

    // the root is the leaf with the whole key and the value:
    assert_eq!(
        Some(&Leaf {
            key: from_hex("01020304"),
            value: "a".to_string()
        }),
        root_leaf(&tree)
    );
    assert_eq!(Some(leaf("01020304")), tree.structure());
    assert_eq!(1, tree.size());
    assert_eq!(Ok(Some(&"a".to_string())), tree.get(&from_hex("01020304")));

    // one key, no inner node:
    assert_eq!(
        TreeStatistics {
            keys: 1,
            nodes: nodes([0, 0, 0, 0]),
            inner_node_bytes: 0,
            height: 0,
        },
        tree.statistics()
    );
    assert_eq!("AdaptiveRadixTree:\n\tLeaf 01020304: a\n", tree.to_string());
}

/// Three keys are found with their own values, a fourth key is not found, and the size is 3.
///
/// Would fail if a lookup returned the value of another key or if the size did not count every new key.
#[test]
fn test_put_get_and_size() {
    let mut tree: AdaptiveRadixTree<String> = AdaptiveRadixTree::new(4).unwrap();
    tree.put(&from_hex("01020304"), "a".to_string()).unwrap();
    tree.put(&from_hex("01020305"), "b".to_string()).unwrap();
    tree.put(&from_hex("ff000000"), "c".to_string()).unwrap();

    assert_eq!(3, tree.size());
    assert_eq!(Ok(Some(&"a".to_string())), tree.get(&from_hex("01020304")));
    assert_eq!(Ok(Some(&"b".to_string())), tree.get(&from_hex("01020305")));
    assert_eq!(Ok(Some(&"c".to_string())), tree.get(&from_hex("ff000000")));
    assert_eq!(Ok(None), tree.get(&from_hex("ff000001")));
}

/// A tree for keys of 0 bytes is refused with `InvalidConfiguration` and Python's message (Python: `ValueError`; it
/// also refuses a negative length, which a `usize` cannot hold).
///
/// Would fail if a tree were created whose keys have no byte to branch on.
#[test]
fn test_key_length_below_1_is_rejected() {
    let refused: Option<StoreError> = AdaptiveRadixTree::<String>::new(0).err();

    assert_eq!(
        Some(StoreError::InvalidConfiguration(
            "the key length must be at least 1, not 0".to_string()
        )),
        refused
    );
    assert_eq!(
        "the key length must be at least 1, not 0",
        refused.unwrap().to_string()
    );
}

/// Putting a key of 3 or of 5 bytes into a tree for keys of 4 bytes is refused with `WrongKeyLength` and Python's
/// message (Python: `ValueError`), and stores nothing.
///
/// Would fail if a shorter key were stored, which can be the beginning of another key, or if the insert ran past the
/// end of a key.
#[test]
fn test_put_rejects_a_key_of_another_length() {
    let mut tree: AdaptiveRadixTree<String> = tree_of(4, &["01020304", "01020305"]);
    let before: Option<Structure> = tree.structure();

    // a key that is too short, one that is too long, and the empty key:
    for key_hex in ["010203", "0102030405", ""] {
        let refused: Result<InsertInfo, StoreError> = tree.put(&from_hex(key_hex), "x".to_string());
        assert_eq!(
            Err(StoreError::WrongKeyLength {
                key: key_hex.to_string(),
                length: key_hex.len() / 2,
                key_length: 4,
            }),
            refused,
            "key {key_hex}"
        );
        assert_eq!(
            format!(
                "the key {key_hex} has {} bytes, the keys of this tree have 4",
                key_hex.len() / 2
            ),
            refused.unwrap_err().to_string()
        );
    }

    // the tree is as before:
    assert_eq!(2, tree.size());
    assert_eq!(before, tree.structure());
}

/// Getting a key of 3 or of 5 bytes from a tree for keys of 4 bytes is refused with `WrongKeyLength` and Python's
/// message (Python: `ValueError` at the call of `get`, before the returned iterator is used; Rust's `get` returns no
/// iterator).
///
/// Would fail if a short key were looked up and read past its end.
#[test]
fn test_get_rejects_a_key_of_another_length_at_the_call() {
    let tree: AdaptiveRadixTree<String> = tree_of(4, &["01020304", "01020305"]);

    for key_hex in ["010203", "0102030405", ""] {
        let refused: Result<Option<&String>, StoreError> = tree.get(&from_hex(key_hex));
        assert_eq!(
            Err(StoreError::WrongKeyLength {
                key: key_hex.to_string(),
                length: key_hex.len() / 2,
                key_length: 4,
            }),
            refused,
            "key {key_hex}"
        );
        assert_eq!(
            format!(
                "the key {key_hex} has {} bytes, the keys of this tree have 4",
                key_hex.len() / 2
            ),
            refused.unwrap_err().to_string()
        );
    }
}

// The cases of an insert, each with the structure of the tree and the events of the insert written by hand. The keys
// have 4 bytes (Python: the class `InsertCasesTest`).

/// The keys 01020304 and 01020305 differ in their last byte only: the second insert puts a Node4 with the prefix
/// 010203 in place of the leaf, with both leaves below the partial keys 04 and 05.
///
/// Would fail if the shared bytes became a chain of nodes instead of a prefix, or if the two partial keys were
/// reported the wrong way round.
#[test]
fn test_second_key_splits_the_leaf() {
    let mut tree: AdaptiveRadixTree<String> = tree_of(4, &["01020304"]);

    let info: InsertInfo = tree.put(&from_hex("01020305"), "b".to_string()).unwrap();

    // one event: the leaf was split at depth 0, the three shared bytes are the prefix:
    assert_eq!(
        vec![InsertEvent::LeafSplit {
            depth: 0,
            prefix: b"\x01\x02\x03".to_vec(),
            old_byte: 4,
            new_byte: 5,
        }],
        info.events
    );
    assert_eq!(
        Some(inner(
            NodeType::Node4,
            b"\x01\x02\x03",
            vec![(4, leaf("01020304")), (5, leaf("01020305"))]
        )),
        tree.structure()
    );
    assert_eq!(2, tree.size());
}

/// The key 01020909 shares only 0102 of the prefix 010203: a new Node4 with the prefix 0102 stands above the old
/// node, which keeps no prefix.
///
/// Would fail if the byte the new node branches on (03) stayed in the prefix of the old node, or if the key were
/// added below the old node.
#[test]
fn test_key_leaving_the_prefix_at_its_last_byte_splits_it() {
    let mut tree: AdaptiveRadixTree<String> = tree_of(4, &["01020304", "01020305"]);

    let info: InsertInfo = tree.put(&from_hex("01020909"), "c".to_string()).unwrap();

    assert_eq!(
        vec![InsertEvent::PrefixSplit {
            depth: 0,
            prefix: b"\x01\x02".to_vec(),
            old_byte: 3,
            new_byte: 9,
            remaining_prefix: b"".to_vec(),
        }],
        info.events
    );
    assert_eq!(
        Some(inner(
            NodeType::Node4,
            b"\x01\x02",
            vec![
                (
                    3,
                    inner(
                        NodeType::Node4,
                        b"",
                        vec![(4, leaf("01020304")), (5, leaf("01020305"))]
                    )
                ),
                (9, leaf("01020909")),
            ]
        )),
        tree.structure()
    );
    assert_eq!(3, tree.size());
}

/// The key 07000000 shares nothing of the prefix 0102 of the root: a new root without prefix branches on 01 and 07,
/// and the old root keeps the prefix 02. The tree then has three Node4 in a chain: 156 bytes and the height 3.
///
/// Would fail if the old root kept its whole prefix 0102, so that the byte 01 were used twice on the way down.
#[test]
fn test_key_leaving_the_prefix_at_its_first_byte_splits_it() {
    let mut tree: AdaptiveRadixTree<String> = tree_of(4, &["01020304", "01020305", "01020909"]);

    let info: InsertInfo = tree
        .put(&from_hex("07000000"), "07000000".to_string())
        .unwrap();

    // the prefix of the root is split before its first byte:
    assert_eq!(
        vec![InsertEvent::PrefixSplit {
            depth: 0,
            prefix: b"".to_vec(),
            old_byte: 1,
            new_byte: 7,
            remaining_prefix: b"\x02".to_vec(),
        }],
        info.events
    );

    // the whole tree:
    assert_eq!(
        Some(inner(
            NodeType::Node4,
            b"",
            vec![
                (
                    1,
                    inner(
                        NodeType::Node4,
                        b"\x02",
                        vec![
                            (
                                3,
                                inner(
                                    NodeType::Node4,
                                    b"",
                                    vec![(4, leaf("01020304")), (5, leaf("01020305"))]
                                )
                            ),
                            (9, leaf("01020909")),
                        ]
                    )
                ),
                (7, leaf("07000000")),
            ]
        )),
        tree.structure()
    );

    // four keys, three Node4 of 52 bytes each, one below the other:
    assert_eq!(
        TreeStatistics {
            keys: 4,
            nodes: nodes([3, 0, 0, 0]),
            inner_node_bytes: 156,
            height: 3,
        },
        tree.statistics()
    );
    assert_eq!(3, tree.statistics().inner_nodes());

    // all four keys are found:
    for key_hex in ["01020304", "01020305", "01020909", "07000000"] {
        assert_eq!(
            Ok(Some(&key_hex.to_string())),
            tree.get(&from_hex(key_hex)),
            "key {key_hex}"
        );
    }
}

/// A key that leaves the prefix 0a0b0c at its first, middle or last byte gives a new Node4 with the bytes before that
/// byte as prefix; the old node keeps the bytes after it.
///
/// Would fail if the byte at which the key leaves the prefix were kept in one of the two prefixes or if a prefix were
/// cut one byte off.
#[test]
fn test_prefix_of_three_bytes_is_split_at_each_of_its_bytes() {
    // the old node below the new one: only its prefix depends on where the prefix was split:
    let old_children = || vec![(1, leaf("0a0b0c01")), (2, leaf("0a0b0c02"))];

    // for each new key: the event and the structure of the tree after its insert:
    let cases: [(&str, InsertEvent, Structure); 3] = [
        (
            "ff0b0c01",
            InsertEvent::PrefixSplit {
                depth: 0,
                prefix: b"".to_vec(),
                old_byte: 0x0A,
                new_byte: 0xFF,
                remaining_prefix: b"\x0b\x0c".to_vec(),
            },
            inner(
                NodeType::Node4,
                b"",
                vec![
                    (0x0A, inner(NodeType::Node4, b"\x0b\x0c", old_children())),
                    (0xFF, leaf("ff0b0c01")),
                ],
            ),
        ),
        (
            "0aff0c01",
            InsertEvent::PrefixSplit {
                depth: 0,
                prefix: b"\x0a".to_vec(),
                old_byte: 0x0B,
                new_byte: 0xFF,
                remaining_prefix: b"\x0c".to_vec(),
            },
            inner(
                NodeType::Node4,
                b"\x0a",
                vec![
                    (0x0B, inner(NodeType::Node4, b"\x0c", old_children())),
                    (0xFF, leaf("0aff0c01")),
                ],
            ),
        ),
        (
            "0a0bff01",
            InsertEvent::PrefixSplit {
                depth: 0,
                prefix: b"\x0a\x0b".to_vec(),
                old_byte: 0x0C,
                new_byte: 0xFF,
                remaining_prefix: b"".to_vec(),
            },
            inner(
                NodeType::Node4,
                b"\x0a\x0b",
                vec![
                    (0x0C, inner(NodeType::Node4, b"", old_children())),
                    (0xFF, leaf("0a0bff01")),
                ],
            ),
        ),
    ];
    for (key_hex, event, structure) in cases {
        // a tree of one node with the prefix 0a0b0c:
        let mut tree: AdaptiveRadixTree<String> = tree_of(4, &["0a0b0c01", "0a0b0c02"]);

        let info: InsertInfo = tree.put(&from_hex(key_hex), key_hex.to_string()).unwrap();

        // the event, the structure, and all three keys are found:
        assert_eq!(vec![event], info.events, "key {key_hex}");
        assert_eq!(Some(structure), tree.structure(), "key {key_hex}");
        for stored in ["0a0b0c01", "0a0b0c02", key_hex] {
            assert_eq!(
                Ok(Some(&stored.to_string())),
                tree.get(&from_hex(stored)),
                "key {key_hex}, stored {stored}"
            );
        }
    }
}

/// The key 01050000 follows the root to the node with the prefix 02 and leaves that prefix: the split happens at
/// depth 1, and the root gets the new Node4 as child of the partial key 01.
///
/// Would fail if the new node were not hung into its parent, or if the prefix were compared with the key from its
/// first byte instead of from the depth of the node.
#[test]
fn test_prefix_is_split_below_the_root() {
    let mut tree: AdaptiveRadixTree<String> =
        tree_of(4, &["01020304", "01020305", "01020909", "07000000"]);

    let info: InsertInfo = tree.put(&from_hex("01050000"), "e".to_string()).unwrap();

    // the root has no prefix, so there is no comparison to report before the way down:
    assert_eq!(
        vec![
            InsertEvent::Descended {
                depth: 0,
                node_type: NodeType::Node4,
                byte: 1,
            },
            InsertEvent::PrefixSplit {
                depth: 1,
                prefix: b"".to_vec(),
                old_byte: 2,
                new_byte: 5,
                remaining_prefix: b"".to_vec(),
            },
        ],
        info.events
    );

    // the new node stands between the root and the old node, which has no prefix left:
    assert_eq!(
        Some(inner(
            NodeType::Node4,
            b"",
            vec![
                (
                    1,
                    inner(
                        NodeType::Node4,
                        b"",
                        vec![
                            (
                                2,
                                inner(
                                    NodeType::Node4,
                                    b"",
                                    vec![
                                        (
                                            3,
                                            inner(
                                                NodeType::Node4,
                                                b"",
                                                vec![(4, leaf("01020304")), (5, leaf("01020305")),]
                                            )
                                        ),
                                        (9, leaf("01020909")),
                                    ]
                                )
                            ),
                            (5, leaf("01050000")),
                        ]
                    )
                ),
                (7, leaf("07000000")),
            ]
        )),
        tree.structure()
    );
    assert_eq!(Ok(Some(&"e".to_string())), tree.get(&from_hex("01050000")));
    assert_eq!(
        Ok(Some(&"01020909".to_string())),
        tree.get(&from_hex("01020909"))
    );
}

/// The key 07000001 reaches the leaf 07000000 below the root: the new Node4 gets the prefix 0000, the bytes both keys
/// share after the byte 07 that led to the leaf.
///
/// Would fail if the prefix of the new node started at the first byte of the keys and so repeated the byte 07.
#[test]
fn test_leaf_is_split_below_the_root() {
    let mut tree: AdaptiveRadixTree<String> = tree_of(4, &["01020304", "07000000"]);

    let info: InsertInfo = tree.put(&from_hex("07000001"), "c".to_string()).unwrap();

    assert_eq!(
        vec![
            InsertEvent::Descended {
                depth: 0,
                node_type: NodeType::Node4,
                byte: 7,
            },
            InsertEvent::LeafSplit {
                depth: 1,
                prefix: b"\x00\x00".to_vec(),
                old_byte: 0,
                new_byte: 1,
            },
        ],
        info.events
    );
    assert_eq!(
        Some(inner(
            NodeType::Node4,
            b"",
            vec![
                (1, leaf("01020304")),
                (
                    7,
                    inner(
                        NodeType::Node4,
                        b"\x00\x00",
                        vec![(0, leaf("07000000")), (1, leaf("07000001"))]
                    )
                ),
            ]
        )),
        tree.structure()
    );
    assert_eq!(Ok(Some(&"c".to_string())), tree.get(&from_hex("07000001")));
}

/// The key 01020306 has the prefix 010203 of the root, which has no child for 06: the key becomes a third leaf of
/// the root.
///
/// Would fail if a key that fits into an existing node created a new node.
#[test]
fn test_new_leaf_is_added_to_the_root() {
    let mut tree: AdaptiveRadixTree<String> = tree_of(4, &["01020304", "01020305"]);

    let info: InsertInfo = tree.put(&from_hex("01020306"), "c".to_string()).unwrap();

    assert_eq!(
        vec![
            InsertEvent::PrefixMatched {
                depth: 0,
                node_type: NodeType::Node4,
                prefix: b"\x01\x02\x03".to_vec(),
            },
            InsertEvent::LeafAdded {
                depth: 3,
                node_type: NodeType::Node4,
                byte: 6,
            },
        ],
        info.events
    );
    assert_eq!(
        Some(inner(
            NodeType::Node4,
            b"\x01\x02\x03",
            vec![
                (4, leaf("01020304")),
                (5, leaf("01020305")),
                (6, leaf("01020306"))
            ]
        )),
        tree.structure()
    );
    assert_eq!(3, tree.size());
}

/// The key 01020306 goes down from the root over 01, matches the prefix 02, goes down over 03 and becomes a leaf of
/// the node there.
///
/// Would fail if the depths of the events did not count the bytes of a prefix, or if a node without prefix reported
/// a comparison.
#[test]
fn test_new_leaf_is_added_two_nodes_below_the_root() {
    let mut tree: AdaptiveRadixTree<String> =
        tree_of(4, &["01020304", "01020305", "01020909", "07000000"]);

    let info: InsertInfo = tree.put(&from_hex("01020306"), "e".to_string()).unwrap();

    // the way down, byte by byte of the key:
    assert_eq!(
        vec![
            InsertEvent::Descended {
                depth: 0,
                node_type: NodeType::Node4,
                byte: 1,
            },
            InsertEvent::PrefixMatched {
                depth: 1,
                node_type: NodeType::Node4,
                prefix: b"\x02".to_vec(),
            },
            InsertEvent::Descended {
                depth: 2,
                node_type: NodeType::Node4,
                byte: 3,
            },
            InsertEvent::LeafAdded {
                depth: 3,
                node_type: NodeType::Node4,
                byte: 6,
            },
        ],
        info.events
    );

    // only the lowest node changed:
    assert_eq!(
        Some(inner(
            NodeType::Node4,
            b"",
            vec![
                (
                    1,
                    inner(
                        NodeType::Node4,
                        b"\x02",
                        vec![
                            (
                                3,
                                inner(
                                    NodeType::Node4,
                                    b"",
                                    vec![
                                        (4, leaf("01020304")),
                                        (5, leaf("01020305")),
                                        (6, leaf("01020306")),
                                    ]
                                )
                            ),
                            (9, leaf("01020909")),
                        ]
                    )
                ),
                (7, leaf("07000000")),
            ]
        )),
        tree.structure()
    );
    assert_eq!(5, tree.size());
}

/// Putting the only key of a tree again replaces its value: the root stays a leaf and the size stays 1.
///
/// Would fail if the second put counted as a new key or split the leaf.
#[test]
fn test_same_key_twice_replaces_the_value_of_the_root_leaf() {
    let mut tree: AdaptiveRadixTree<String> = AdaptiveRadixTree::new(4).unwrap();
    tree.put(&from_hex("01020304"), "old".to_string()).unwrap();

    let info: InsertInfo = tree.put(&from_hex("01020304"), "new".to_string()).unwrap();

    assert_eq!(vec![InsertEvent::ValueReplaced { depth: 0 }], info.events);
    assert_eq!(
        Some(&Leaf {
            key: from_hex("01020304"),
            value: "new".to_string()
        }),
        root_leaf(&tree)
    );
    assert_eq!(1, tree.size());
    assert_eq!(
        Ok(Some(&"new".to_string())),
        tree.get(&from_hex("01020304"))
    );
}

/// Putting a key again that is a leaf below an inner node replaces its value: structure and size stay as they are,
/// and the other key keeps its value.
///
/// Would fail if the size grew with every put, or if the value of the neighbouring leaf were replaced.
#[test]
fn test_same_key_again_replaces_the_value_of_a_deeper_leaf() {
    let mut tree: AdaptiveRadixTree<String> = tree_of(4, &["01020304", "01020305"]);
    let before: Option<Structure> = tree.structure();

    let info: InsertInfo = tree.put(&from_hex("01020305"), "new".to_string()).unwrap();

    // the way to the leaf, then the replacement after all four bytes of the key:
    assert_eq!(
        vec![
            InsertEvent::PrefixMatched {
                depth: 0,
                node_type: NodeType::Node4,
                prefix: b"\x01\x02\x03".to_vec(),
            },
            InsertEvent::Descended {
                depth: 3,
                node_type: NodeType::Node4,
                byte: 5,
            },
            InsertEvent::ValueReplaced { depth: 4 },
        ],
        info.events
    );

    // nothing but the value changed:
    assert_eq!(before, tree.structure());
    assert_eq!(2, tree.size());
    assert_eq!(
        Ok(Some(&"new".to_string())),
        tree.get(&from_hex("01020305"))
    );
    assert_eq!(
        Ok(Some(&"01020304".to_string())),
        tree.get(&from_hex("01020304"))
    );
}

/// The keys 00000000 and ffffffff differ in their first byte: the root is a Node4 without prefix that branches on 00
/// and ff.
///
/// Would fail if the byte ff were treated as a negative number or as an end marker.
#[test]
fn test_smallest_and_largest_key() {
    let mut tree: AdaptiveRadixTree<String> = tree_of(4, &["00000000"]);

    let info: InsertInfo = tree
        .put(&from_hex("ffffffff"), "largest".to_string())
        .unwrap();

    assert_eq!(
        vec![InsertEvent::LeafSplit {
            depth: 0,
            prefix: b"".to_vec(),
            old_byte: 0,
            new_byte: 255,
        }],
        info.events
    );
    assert_eq!(
        Some(inner(
            NodeType::Node4,
            b"",
            vec![(0, leaf("00000000")), (255, leaf("ffffffff"))]
        )),
        tree.structure()
    );
    assert_eq!(
        Ok(Some(&"00000000".to_string())),
        tree.get(&from_hex("00000000"))
    );
    assert_eq!(
        Ok(Some(&"largest".to_string())),
        tree.get(&from_hex("ffffffff"))
    );
    assert_eq!(Ok(None), tree.get(&from_hex("00ffffff")));
    assert_eq!(Ok(None), tree.get(&from_hex("ff000000")));
}

/// Two keys of 12 bytes that differ first in their eleventh byte give a Node4 with a prefix of 10 bytes, longer than
/// the 8 bytes a node of the paper stores; a lookup compares all 10 bytes.
///
/// Would fail if a prefix were cut to 8 bytes, so that a key that differs in the ninth or tenth byte were taken for a
/// stored one or a stored key were not found.
#[test]
fn test_two_keys_of_12_bytes_share_a_prefix_of_10_bytes() {
    let first: &str = "000102030405060708090a0b";
    let second: &str = "00010203040506070809630b";
    let mut tree: AdaptiveRadixTree<String> = tree_of(12, &[first]);

    let info: InsertInfo = tree.put(&from_hex(second), second.to_string()).unwrap();

    // the ten shared bytes are the prefix, the eleventh byte selects the leaf:
    let prefix: Vec<u8> = from_hex("00010203040506070809");
    assert_eq!(
        vec![InsertEvent::LeafSplit {
            depth: 0,
            prefix: prefix.clone(),
            old_byte: 0x0A,
            new_byte: 0x63,
        }],
        info.events
    );
    assert_eq!(
        Some(inner(
            NodeType::Node4,
            &prefix,
            vec![(0x0A, leaf(first)), (0x63, leaf(second))]
        )),
        tree.structure()
    );

    // both keys are found:
    assert_eq!(Ok(Some(&first.to_string())), tree.get(&from_hex(first)));
    assert_eq!(Ok(Some(&second.to_string())), tree.get(&from_hex(second)));

    // keys that differ from the first key in byte 9, in byte 10 or in the last byte are not found:
    for absent in [
        "0001020304050607ff090a0b",
        "000102030405060708ff0a0b",
        "000102030405060708090aff",
    ] {
        assert_eq!(Ok(None), tree.get(&from_hex(absent)), "absent {absent}");
    }
}

// Rust-only tests without a Python counterpart: they check what is left of the smaller node after `grown`, as a Rust
// node owns its children and they move to the larger node (Python's smaller node keeps referring to the same children),
// the methods that only the Rust nodes have (`find_child_mut`, `take_children`) on all four node types, and the panics
// of a `SortedKeysNode` whose capacity is no node type:

/// After `grown`, a full Node4, Node16 or Node48 has no children left but keeps its prefix and its type, and the larger
/// node holds all of its children.
///
/// Would fail if the smaller node kept its partial keys (a Node4 or Node16) or the entries of its child index (a
/// Node48) after its children left, or if `grown` handed the prefix of the smaller node over instead of copying it.
#[test]
fn test_grown_leaves_the_smaller_node_empty_with_its_prefix() {
    let value_for = |byte: u8| format!("value {byte}");
    for (node_type, larger_type) in [
        (NodeType::Node4, NodeType::Node16),
        (NodeType::Node16, NodeType::Node48),
        (NodeType::Node48, NodeType::Node256),
    ] {
        // the partial keys of a full node, alternately from the small and the large end: 0, 255, 1, 254, ...:
        let bytes: Vec<u8> = (0..node_type.capacity())
            .map(|added: usize| {
                if added.is_multiple_of(2) {
                    added / 2
                } else {
                    255 - added / 2
                }
            })
            .map(|byte: usize| u8::try_from(byte).unwrap())
            .collect();

        // a node with a prefix, filled with one leaf per partial key in this order:
        let mut node: Box<dyn InnerNode<String>> = new_node(node_type);
        node.set_prefix(vec![0x07, 0x08]);
        for byte in &bytes {
            node.add_child(*byte, leaf_of_byte(*byte, &value_for(*byte)));
        }
        assert!(node.is_full(), "{node_type:?}");

        // grow it:
        let larger: Box<dyn InnerNode<String>> = node.grown();

        // the smaller node keeps its type and its prefix, but has no children, and no partial key finds one:
        assert_eq!(node_type, node.node_type());
        assert_eq!(&[0x07, 0x08], node.prefix(), "{node_type:?}");
        assert_eq!(0, node.number_of_children(), "{node_type:?}");
        assert!(node.children().is_empty(), "{node_type:?}");
        for byte in &bytes {
            assert!(
                node.find_child(*byte).is_none(),
                "{node_type:?}, partial key {byte}"
            );
        }

        // the larger node holds all the children, ordered by partial key:
        let mut sorted: Vec<u8> = bytes.clone();
        sorted.sort();
        let values: Vec<String> = sorted.iter().map(|byte| value_for(*byte)).collect();
        assert_eq!(larger_type, larger.node_type(), "{node_type:?}");
        assert_eq!(
            sorted
                .iter()
                .zip(&values)
                .map(|(byte, value)| (*byte, value.as_str()))
                .collect::<Vec<(u8, &str)>>(),
            values_of(larger.children()),
            "{node_type:?}"
        );
    }
}

/// `find_child_mut` of each of the four node types returns the child of a partial key so that it can be changed in
/// its place, and `None` for a partial key without a child.
///
/// Would fail if a node type returned `None` or the child of another partial key, e.g. a Node48 that took the partial
/// key for the position in its pointers.
#[test]
fn test_find_child_mut_changes_the_child_of_its_partial_key() {
    for node_type in NODE_TYPES {
        let mut node: Box<dyn InnerNode<String>> = new_node(node_type);
        figure_5_node(node.as_mut());

        // replace the leaf of the partial key 2 through the returned reference:
        let found: &mut Node<String> = node
            .find_child_mut(2)
            .unwrap_or_else(|| panic!("{node_type:?}: no child for the partial key 2"));
        *found = child("e");

        // only that child changed:
        assert_eq!(
            vec![(0, "a"), (2, "e"), (3, "c"), (255, "d")],
            values_of(node.children()),
            "{node_type:?}"
        );

        // the partial keys between the stored ones have no child:
        for absent in [1, 4, 254] {
            assert!(
                node.find_child_mut(absent).is_none(),
                "{node_type:?}, partial key {absent}"
            );
        }
    }
}

/// `take_children` of each of the four node types returns the children ordered by partial key, also where they were
/// added in another order, and leaves an empty node that takes new children again.
///
/// Would fail if a node type returned the children in the order of its pointers (a Node48), kept a child or an entry of
/// its child index, or returned nothing (a Node256, whose `take_children` the tree never calls).
#[test]
fn test_take_children_empties_the_node_in_the_order_of_the_partial_keys() {
    for node_type in NODE_TYPES {
        // the children of Figure 5, added in the order b, a, c, d:
        let mut node: Box<dyn InnerNode<String>> = new_node(node_type);
        figure_5_node(node.as_mut());

        // all four leave, ordered by partial key:
        let taken: Vec<(u8, Node<String>)> = node.take_children();
        assert_eq!(
            vec![(0, "a"), (2, "b"), (3, "c"), (255, "d")],
            taken
                .iter()
                .map(|(byte, child)| (*byte, value_of(Some(child)).unwrap()))
                .collect::<Vec<(u8, &str)>>(),
            "{node_type:?}"
        );

        // the node is empty, and no partial key finds a child:
        assert_eq!(0, node.number_of_children(), "{node_type:?}");
        for byte in [0, 2, 3, 255] {
            assert!(
                node.find_child(byte).is_none(),
                "{node_type:?}, partial key {byte}"
            );
        }

        // the empty node takes a new child:
        node.add_child(2, child("e"));
        assert_eq!(vec![(2, "e")], values_of(node.children()), "{node_type:?}");
    }
}

/// A `SortedKeysNode` whose capacity is neither 4 nor 16 is refused by `new`, and one built from its fields panics
/// when it is asked for its type or whether it is full.
///
/// Would fail if such a node counted as a Node4 or Node16, so that its type and size in the statistics were wrong.
#[test]
fn test_sorted_keys_node_of_another_capacity_panics() {
    let message: String = "no node type keeps 5 sorted partial keys".to_string();

    // new refuses the capacity 5:
    assert_eq!(
        Some(message.clone()),
        panic_message(|| SortedKeysNode::<String, 5>::new(Vec::new()))
    );

    // a node of capacity 5 built from its fields has no type:
    let node: SortedKeysNode<String, 5> = SortedKeysNode {
        prefix: Vec::new(),
        keys: Vec::new(),
        child_pointers: Vec::new(),
    };
    assert_eq!(Some(message.clone()), panic_message(|| node.node_type()));
    assert_eq!(Some(message), panic_message(|| node.is_full()));
}
