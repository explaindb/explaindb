// Code generated from system/indexes/adaptive_radix_tree.py, system/interfaces/indexing/Index.py. DO NOT EDIT.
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

//! Adaptive radix tree (ART): a radix tree whose inner nodes grow with their number of children (Python:
//! `system/indexes/adaptive_radix_tree.py`).

use std::fmt;

use indexmap::IndexMap;

use crate::error::StoreError;

// The module follows the paper that introduced the adaptive radix tree: V. Leis, A. Kemper, T. Neumann, "The Adaptive
// Radix Tree: ARTful Indexing for Main-Memory Databases", International Conference on Data Engineering (ICDE) 2013.
// Its terms are used here:
//
// - span: the number of bits of a key that one level uses; here 8, so a level uses one byte, the "partial key";
// - an inner node maps partial keys to children; there are four types of inner nodes, named by their capacity;
// - lazy expansion: an inner node is created only if it is needed to tell at least two leaves apart;
// - path compression: an inner node with a single child is merged into that child, which remembers the partial keys
//   of the merged nodes as its "compressed path", here called prefix.

/// The size of the header of an inner node in bytes, as the paper assumes for its sizes (Table I).
pub const HEADER_BYTES: usize = 16;
/// The size of a pointer in bytes, as the paper assumes for its sizes (Table I).
pub const POINTER_BYTES: usize = 8;
/// The number of values of a partial key of one byte.
pub const PARTIAL_KEYS: usize = 256;

/// A leaf of an adaptive radix tree: one key and its value (a "single-value leaf" of the paper).
///
/// The leaf holds the whole key: with lazy expansion a lookup does not see the bytes of a key below the last inner
/// node on its way, so it compares the key of the leaf with the key it looks for.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Leaf<V> {
    /// The whole key.
    pub key: Vec<u8>,
    /// The value of the key.
    pub value: V,
}

/// A node of an adaptive radix tree: an inner node or a leaf (Python: the type `InnerNode[Value] | Leaf[Value]`).
pub enum Node<V> {
    /// An inner node, of one of the four node types.
    Inner(Box<dyn InnerNode<V>>),
    /// A leaf.
    Leaf(Leaf<V>),
}

/// The four types of inner nodes, named by their capacity (Python: the classes `Node4`, `Node16`, `Node48` and
/// `Node256` as values, e.g. in `NODE_TYPES` and as `type(node)`). Its methods give what Python reads from a class:
/// the capacity, the size and the name.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum NodeType {
    /// The type of a [`Node4`].
    Node4,
    /// The type of a [`Node16`].
    Node16,
    /// The type of a [`Node48`].
    Node48,
    /// The type of a [`Node256`].
    Node256,
}

impl NodeType {
    /// Returns the largest number of children of a node of this type (Python: the class attribute `CAPACITY`).
    pub fn capacity(self) -> usize {
        match self {
            NodeType::Node4 => 4,
            NodeType::Node16 => 16,
            NodeType::Node48 => 48,
            NodeType::Node256 => PARTIAL_KEYS,
        }
    }

    /// Returns the size of a node of this type in bytes, in the layout of the paper (Table I): the header, the
    /// partial keys or the child index, and the pointers (Python: the class attribute `BYTES`).
    pub fn bytes(self) -> usize {
        match self {
            NodeType::Node4 => HEADER_BYTES + 4 + 4 * POINTER_BYTES,
            NodeType::Node16 => HEADER_BYTES + 16 + 16 * POINTER_BYTES,
            NodeType::Node48 => HEADER_BYTES + PARTIAL_KEYS + 48 * POINTER_BYTES,
            NodeType::Node256 => HEADER_BYTES + PARTIAL_KEYS * POINTER_BYTES,
        }
    }

    /// Returns the name of the type, e.g. `"Node4"` (Python: `type(node).__name__`).
    pub fn name(self) -> &'static str {
        match self {
            NodeType::Node4 => "Node4",
            NodeType::Node16 => "Node16",
            NodeType::Node48 => "Node48",
            NodeType::Node256 => "Node256",
        }
    }
}

/// The inner node types, smallest first.
pub const NODE_TYPES: [NodeType; 4] = [
    NodeType::Node4,
    NodeType::Node16,
    NodeType::Node48,
    NodeType::Node256,
];

/// An inner node of an adaptive radix tree: it maps partial keys (bytes) to children.
///
/// The four node types differ only in how they store this mapping and in how many children they can hold. Every
/// inner node also has a prefix: the partial keys of the nodes above it that path compression removed.
///
/// A node owns its children, so a child is in one node only; Python's nodes refer to their children.
pub trait InnerNode<V> {
    /// Returns the prefix of the node (Python: the attribute `prefix`): its compressed path, i.e. the bytes of the
    /// keys below this node that lie between the partial key leading to this node and the partial key this node
    /// branches on.
    fn prefix(&self) -> &[u8];

    /// Replaces the prefix of the node by `prefix` (Python: assigns the attribute `prefix`).
    fn set_prefix(&mut self, prefix: Vec<u8>);

    /// Returns the type of the node (Python: `type(node)`).
    fn node_type(&self) -> NodeType;

    /// Returns the child of the partial key `byte`, or `None` if the node has no child for this partial key.
    fn find_child(&self, byte: u8) -> Option<&Node<V>>;

    /// Returns the child of the partial key `byte` so that the caller can change it, or `None` if the node has no
    /// child for this partial key (no Python counterpart: the child that Python's `find_child` returns can be
    /// changed; Rust needs a mutable reference for that).
    fn find_child_mut(&mut self, byte: u8) -> Option<&mut Node<V>>;

    /// Adds the child `child` for the partial key `byte`, which has no child yet; the node must not be full.
    ///
    /// # Panics
    ///
    /// If the partial key has a child already, or if the node is full (Python: `AssertionError`).
    fn add_child(&mut self, byte: u8, child: Node<V>);

    /// Replaces the child of the partial key `byte`, which has a child, by `child`.
    ///
    /// # Panics
    ///
    /// If the partial key has no child (Python: `AssertionError`).
    fn replace_child(&mut self, byte: u8, child: Node<V>);

    /// Returns the children of the node with their partial keys: the pairs (partial key, child), ordered by partial
    /// key.
    fn children(&self) -> Vec<(u8, &Node<V>)>;

    /// Removes all children from the node and returns them with their partial keys: the pairs (partial key, child),
    /// ordered by partial key (no Python counterpart: Python adds the children that `children` returns to a second
    /// node and leaves them in the first one, too; a Rust node owns its children, so they move).
    fn take_children(&mut self) -> Vec<(u8, Node<V>)>;

    /// Returns a node of the next larger type with the prefix and the children of this node. The children move to the
    /// new node, so this node is left without children; it keeps its prefix (Python's node keeps its children as
    /// well, as both nodes refer to the same ones).
    ///
    /// # Panics
    ///
    /// If there is no larger node type, i.e. for a [`Node256`] (Python: `ValueError`).
    fn grown(&mut self) -> Box<dyn InnerNode<V>>;

    /// Returns the number of children of the node.
    fn number_of_children(&self) -> usize {
        self.children().len()
    }

    /// Returns whether the node holds as many children as its type allows.
    fn is_full(&self) -> bool {
        self.number_of_children() == self.node_type().capacity()
    }
}

/// Moves all children of the node `smaller` to the node `larger`, an empty node with room for them, and returns
/// `larger` (Python: the method `_move_children_to`).
fn move_children_to<V>(
    smaller: &mut dyn InnerNode<V>,
    mut larger: Box<dyn InnerNode<V>>,
) -> Box<dyn InnerNode<V>> {
    for (byte, child) in smaller.take_children() {
        larger.add_child(byte, child);
    }
    larger
}

/// An inner node that stores its partial keys in a sorted array and its children in a second array, at the same
/// positions: the layout of [`Node4`] and [`Node16`], which differ only in their capacity `CAPACITY` (Python: the
/// class `_SortedKeysNode` with its subclasses `Node4` and `Node16`).
///
/// Example with the partial keys 0, 2, 3 and 255 leading to the children a, b, c and d (Figure 5 of the paper):
///
/// ```text
/// keys:      0   2   3   255
/// children:  a   b   c   d
/// ```
///
/// Only the capacities 4 and 16 are node types: [`SortedKeysNode::new`] refuses any other. A node with another
/// capacity can only be built from its fields; [`InnerNode::node_type`] panics for it, and so do the methods that ask
/// for the type (`is_full`, `add_child` and `grown`).
pub struct SortedKeysNode<V, const CAPACITY: usize> {
    /// The prefix, see [`InnerNode::prefix`].
    pub prefix: Vec<u8>,
    /// The partial keys, sorted.
    pub keys: Vec<u8>,
    /// The child of each partial key, at the position of the key.
    pub child_pointers: Vec<Node<V>>,
}

/// The smallest inner node: up to 4 partial keys in a sorted array, and 4 pointers.
///
/// Size in the paper: 16 bytes of header, 4 bytes of keys and 4 pointers of 8 bytes, 52 bytes in all.
pub type Node4<V> = SortedKeysNode<V, 4>;

/// An inner node of up to 16 partial keys in a sorted array, and 16 pointers.
///
/// Size in the paper: 16 bytes of header, 16 bytes of keys and 16 pointers of 8 bytes, 160 bytes in all.
pub type Node16<V> = SortedKeysNode<V, 16>;

impl<V, const CAPACITY: usize> SortedKeysNode<V, CAPACITY> {
    /// Creates the node without children, with the prefix `prefix` (see [`InnerNode::prefix`]).
    ///
    /// # Panics
    ///
    /// If `CAPACITY` is neither 4 nor 16, the capacities of [`Node4`] and [`Node16`].
    pub fn new(prefix: Vec<u8>) -> SortedKeysNode<V, CAPACITY> {
        assert!(
            CAPACITY == 4 || CAPACITY == 16,
            "no node type keeps {CAPACITY} sorted partial keys"
        );
        SortedKeysNode {
            prefix,
            keys: Vec::with_capacity(CAPACITY),
            child_pointers: Vec::with_capacity(CAPACITY),
        }
    }

    /// Returns the position of the partial key `byte` among the keys, or `None` if the node has no child for it.
    ///
    /// Searches the partial keys one by one. For a Node16 the paper uses a binary search or compares all 16 keys at
    /// once with one processor instruction; the result is the same.
    fn position_of(&self, byte: u8) -> Option<usize> {
        self.keys.iter().position(|key| *key == byte)
    }
}

impl<V: 'static, const CAPACITY: usize> InnerNode<V> for SortedKeysNode<V, CAPACITY> {
    /// See [`InnerNode::prefix`].
    fn prefix(&self) -> &[u8] {
        &self.prefix
    }

    /// See [`InnerNode::set_prefix`].
    fn set_prefix(&mut self, prefix: Vec<u8>) {
        self.prefix = prefix;
    }

    /// See [`InnerNode::node_type`]: [`NodeType::Node4`] for the capacity 4, [`NodeType::Node16`] for 16.
    ///
    /// # Panics
    ///
    /// If `CAPACITY` is neither 4 nor 16, which only a node built from its fields can have (see [`SortedKeysNode`]).
    fn node_type(&self) -> NodeType {
        match CAPACITY {
            4 => NodeType::Node4,
            16 => NodeType::Node16,
            _ => panic!("no node type keeps {CAPACITY} sorted partial keys"),
        }
    }

    /// See [`InnerNode::find_child`]. Searches the partial keys one by one, see `position_of`.
    fn find_child(&self, byte: u8) -> Option<&Node<V>> {
        self.position_of(byte)
            .map(|position| &self.child_pointers[position])
    }

    /// See [`InnerNode::find_child_mut`]. Searches the partial keys one by one, see `position_of`.
    fn find_child_mut(&mut self, byte: u8) -> Option<&mut Node<V>> {
        self.position_of(byte)
            .map(|position| &mut self.child_pointers[position])
    }

    /// See [`InnerNode::add_child`].
    ///
    /// Keeps the partial keys sorted: the keys greater than the new one and their children move one position up.
    fn add_child(&mut self, byte: u8, child: Node<V>) {
        assert!(
            !self.keys.contains(&byte),
            "the partial key has a child already"
        );
        assert!(!self.is_full(), "the node is full");

        // the position of the first partial key greater than the new one:
        let mut position: usize = 0;
        while position < self.keys.len() && self.keys[position] < byte {
            position += 1;
        }
        self.keys.insert(position, byte);
        self.child_pointers.insert(position, child);
    }

    /// See [`InnerNode::replace_child`].
    fn replace_child(&mut self, byte: u8, child: Node<V>) {
        let position: usize = self
            .position_of(byte)
            .expect("the partial key has no child");
        self.child_pointers[position] = child;
    }

    /// See [`InnerNode::children`].
    fn children(&self) -> Vec<(u8, &Node<V>)> {
        self.keys
            .iter()
            .copied()
            .zip(self.child_pointers.iter())
            .collect()
    }

    /// See [`InnerNode::take_children`].
    fn take_children(&mut self) -> Vec<(u8, Node<V>)> {
        std::mem::take(&mut self.keys)
            .into_iter()
            .zip(std::mem::take(&mut self.child_pointers))
            .collect()
    }

    /// See [`InnerNode::grown`]. The next larger type is [`Node16`] for a [`Node4`] and [`Node48`] for a [`Node16`].
    fn grown(&mut self) -> Box<dyn InnerNode<V>> {
        let prefix: Vec<u8> = self.prefix.clone();
        match self.node_type() {
            NodeType::Node4 => move_children_to(self, Box::new(Node16::<V>::new(prefix))),
            _ => move_children_to(self, Box::new(Node48::<V>::new(prefix))),
        }
    }
}

/// An inner node of up to 48 children that stores no partial keys: an array with one entry per possible partial key
/// holds the position of its child in an array of 48 pointers, or nothing.
///
/// Example with the partial keys 0, 2, 3 and 255 leading to the children a, b, c and d, added in the order b, a, c,
/// d (Figure 5 of the paper):
///
/// ```text
/// child index:  position 0 -> 1, position 2 -> 0, position 3 -> 2, position 255 -> 3, all others empty
/// children:     b   a   c   d
/// ```
///
/// Size in the paper: 16 bytes of header, 256 bytes of child index and 48 pointers of 8 bytes, 656 bytes in all.
pub struct Node48<V> {
    /// The prefix, see [`InnerNode::prefix`].
    pub prefix: Vec<u8>,
    /// For each partial key the position of its child in `child_pointers`, `None` if it has no child.
    pub child_index: [Option<u8>; PARTIAL_KEYS],
    /// The children, in the order in which they were added.
    pub child_pointers: Vec<Node<V>>,
}

impl<V> Node48<V> {
    /// Creates the node without children, with the prefix `prefix` (see [`InnerNode::prefix`]).
    pub fn new(prefix: Vec<u8>) -> Node48<V> {
        Node48 {
            prefix,
            child_index: [None; PARTIAL_KEYS],
            child_pointers: Vec::with_capacity(NodeType::Node48.capacity()),
        }
    }
}

impl<V: 'static> InnerNode<V> for Node48<V> {
    /// See [`InnerNode::prefix`].
    fn prefix(&self) -> &[u8] {
        &self.prefix
    }

    /// See [`InnerNode::set_prefix`].
    fn set_prefix(&mut self, prefix: Vec<u8>) {
        self.prefix = prefix;
    }

    /// See [`InnerNode::node_type`]: always [`NodeType::Node48`].
    fn node_type(&self) -> NodeType {
        NodeType::Node48
    }

    /// See [`InnerNode::find_child`]. Two array lookups: the child index, then the pointer.
    fn find_child(&self, byte: u8) -> Option<&Node<V>> {
        self.child_index[usize::from(byte)]
            .map(|position| &self.child_pointers[usize::from(position)])
    }

    /// See [`InnerNode::find_child_mut`]. Two array lookups: the child index, then the pointer.
    fn find_child_mut(&mut self, byte: u8) -> Option<&mut Node<V>> {
        self.child_index[usize::from(byte)]
            .map(|position| &mut self.child_pointers[usize::from(position)])
    }

    /// See [`InnerNode::add_child`]. The child goes to the next free position of the pointers.
    fn add_child(&mut self, byte: u8, child: Node<V>) {
        assert!(
            self.child_index[usize::from(byte)].is_none(),
            "the partial key has a child already"
        );
        assert!(!self.is_full(), "the node is full");
        // the node holds fewer than 48 children, so the position fits into a byte:
        self.child_index[usize::from(byte)] = Some(self.child_pointers.len() as u8);
        self.child_pointers.push(child);
    }

    /// See [`InnerNode::replace_child`].
    fn replace_child(&mut self, byte: u8, child: Node<V>) {
        let position: u8 =
            self.child_index[usize::from(byte)].expect("the partial key has no child");
        self.child_pointers[usize::from(position)] = child;
    }

    /// See [`InnerNode::children`].
    fn children(&self) -> Vec<(u8, &Node<V>)> {
        (0..=u8::MAX)
            .zip(self.child_index.iter())
            .filter_map(|(byte, position)| {
                position.map(|position| (byte, &self.child_pointers[usize::from(position)]))
            })
            .collect()
    }

    /// See [`InnerNode::take_children`].
    fn take_children(&mut self) -> Vec<(u8, Node<V>)> {
        // the children leave in the order of their partial keys, which is not the order of the pointers, so each
        // pointer becomes empty when its child leaves:
        let mut pointers: Vec<Option<Node<V>>> = std::mem::take(&mut self.child_pointers)
            .into_iter()
            .map(Some)
            .collect();
        let mut children: Vec<(u8, Node<V>)> = Vec::with_capacity(pointers.len());
        for (byte, position) in (0..=u8::MAX).zip(self.child_index.iter_mut()) {
            if let Some(position) = position.take()
                && let Some(child) = pointers[usize::from(position)].take()
            {
                children.push((byte, child));
            }
        }
        children
    }

    /// See [`InnerNode::grown`]. The next larger type is [`Node256`].
    fn grown(&mut self) -> Box<dyn InnerNode<V>> {
        let prefix: Vec<u8> = self.prefix.clone();
        move_children_to(self, Box::new(Node256::<V>::new(prefix)))
    }
}

/// The largest inner node: an array of 256 pointers, one per possible partial key, as in a plain radix trie.
///
/// Example with the partial keys 0, 2, 3 and 255 leading to the children a, b, c and d (Figure 5 of the paper):
///
/// ```text
/// children:  position 0 -> a, position 2 -> b, position 3 -> c, position 255 -> d, all others empty
/// ```
///
/// Size in the paper: 16 bytes of header and 256 pointers of 8 bytes, 2064 bytes in all.
pub struct Node256<V> {
    /// The prefix, see [`InnerNode::prefix`].
    pub prefix: Vec<u8>,
    /// For each partial key its child, `None` if it has no child.
    pub child_pointers: [Option<Node<V>>; PARTIAL_KEYS],
}

impl<V> Node256<V> {
    /// Creates the node without children, with the prefix `prefix` (see [`InnerNode::prefix`]).
    pub fn new(prefix: Vec<u8>) -> Node256<V> {
        Node256 {
            prefix,
            child_pointers: std::array::from_fn(|_| None),
        }
    }
}

impl<V: 'static> InnerNode<V> for Node256<V> {
    /// See [`InnerNode::prefix`].
    fn prefix(&self) -> &[u8] {
        &self.prefix
    }

    /// See [`InnerNode::set_prefix`].
    fn set_prefix(&mut self, prefix: Vec<u8>) {
        self.prefix = prefix;
    }

    /// See [`InnerNode::node_type`]: always [`NodeType::Node256`].
    fn node_type(&self) -> NodeType {
        NodeType::Node256
    }

    /// See [`InnerNode::find_child`]. One array lookup.
    fn find_child(&self, byte: u8) -> Option<&Node<V>> {
        self.child_pointers[usize::from(byte)].as_ref()
    }

    /// See [`InnerNode::find_child_mut`]. One array lookup.
    fn find_child_mut(&mut self, byte: u8) -> Option<&mut Node<V>> {
        self.child_pointers[usize::from(byte)].as_mut()
    }

    /// See [`InnerNode::add_child`].
    fn add_child(&mut self, byte: u8, child: Node<V>) {
        assert!(
            self.child_pointers[usize::from(byte)].is_none(),
            "the partial key has a child already"
        );
        self.child_pointers[usize::from(byte)] = Some(child);
    }

    /// See [`InnerNode::replace_child`].
    fn replace_child(&mut self, byte: u8, child: Node<V>) {
        assert!(
            self.child_pointers[usize::from(byte)].is_some(),
            "the partial key has no child"
        );
        self.child_pointers[usize::from(byte)] = Some(child);
    }

    /// See [`InnerNode::children`].
    fn children(&self) -> Vec<(u8, &Node<V>)> {
        (0..=u8::MAX)
            .zip(self.child_pointers.iter())
            .filter_map(|(byte, child)| child.as_ref().map(|child| (byte, child)))
            .collect()
    }

    /// See [`InnerNode::take_children`]. The tree never calls it, as a Node256 does not grow; the node type has it for
    /// the contract of [`InnerNode`], which every node type fulfils.
    fn take_children(&mut self) -> Vec<(u8, Node<V>)> {
        (0..=u8::MAX)
            .zip(self.child_pointers.iter_mut())
            .filter_map(|(byte, child)| child.take().map(|child| (byte, child)))
            .collect()
    }

    /// See [`InnerNode::grown`]. There is no larger type: always panics (Python: always raises `ValueError`).
    fn grown(&mut self) -> Box<dyn InnerNode<V>> {
        panic!("a Node256 cannot grow")
    }
}

/// One thing an insert did (Python: the class `InsertEvent` and its subclasses, one per variant). An event holds
/// values only, no nodes, so it stays true when later inserts change the tree.
///
/// Every event has the field `depth`: the number of bytes of the key used before this event, i.e. the position in
/// the key at which it happened.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum InsertEvent {
    /// The tree was empty: the new leaf became the root.
    FirstLeaf {
        /// The position in the key, see [`InsertEvent`].
        depth: usize,
    },
    /// The prefix (compressed path) of an inner node was compared with the key and found equal.
    PrefixMatched {
        /// The position in the key, see [`InsertEvent`].
        depth: usize,
        /// The type of the node.
        node_type: NodeType,
        /// The prefix of the node.
        prefix: Vec<u8>,
    },
    /// The insert followed the child of a partial key down from an inner node.
    Descended {
        /// The position in the key, see [`InsertEvent`].
        depth: usize,
        /// The type of the node.
        node_type: NodeType,
        /// The partial key that selected the child.
        byte: u8,
    },
    /// A new leaf was added to an inner node that had no child for the partial key.
    LeafAdded {
        /// The position in the key, see [`InsertEvent`].
        depth: usize,
        /// The type of the node after the leaf was added.
        node_type: NodeType,
        /// The partial key of the new leaf.
        byte: u8,
    },
    /// A full inner node was replaced by a node of the next larger type.
    NodeGrown {
        /// The position in the key, see [`InsertEvent`].
        depth: usize,
        /// The type of the node before.
        from_type: NodeType,
        /// The type of the node after.
        to_type: NodeType,
    },
    /// The insert reached a leaf with another key: a new Node4 took its place, with both leaves as children.
    ///
    /// This is how lazy expansion is undone as far as needed: the new node branches on the first byte in which the
    /// two keys differ, and the equal bytes before it became its prefix.
    LeafSplit {
        /// The position in the key, see [`InsertEvent`].
        depth: usize,
        /// The prefix of the new node: the bytes both keys share from the depth on.
        prefix: Vec<u8>,
        /// The partial key of the leaf that was there, in the new node.
        old_byte: u8,
        /// The partial key of the new leaf in the new node.
        new_byte: u8,
    },
    /// The key differed from the prefix (compressed path) of an inner node: a new Node4 was put above that node, with
    /// the node and a new leaf as children, and the prefix was divided between the two nodes.
    PrefixSplit {
        /// The position in the key, see [`InsertEvent`].
        depth: usize,
        /// The prefix of the new node: the part of the old prefix the key shares.
        prefix: Vec<u8>,
        /// The partial key of the old node in the new node.
        old_byte: u8,
        /// The partial key of the new leaf in the new node.
        new_byte: u8,
        /// The prefix that remains in the old node.
        remaining_prefix: Vec<u8>,
    },
    /// The key was in the tree already: its value was replaced.
    ValueReplaced {
        /// The position in the key, see [`InsertEvent`].
        depth: usize,
    },
}

/// What [`AdaptiveRadixTree::put`] did for one key: its events in the order in which they happened (Python: a
/// subclass of `PutInfo` of `system/interfaces/indexing/Index.py`, which has no fields).
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct InsertInfo {
    /// The events, in the order in which they happened.
    pub events: Vec<InsertEvent>,
}

/// Sizes of an adaptive radix tree.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct TreeStatistics {
    /// The number of keys, i.e. of leaves.
    pub keys: usize,
    /// The number of inner nodes of each type, for all four types, smallest first (Python: a dict by the name of the
    /// type).
    pub nodes: IndexMap<NodeType, usize>,
    /// The bytes of all inner nodes in the layout of the paper (Table I); leaves are not counted.
    pub inner_node_bytes: usize,
    /// The largest number of inner nodes on a way from the root to a leaf; 0 for a tree of at most one key.
    pub height: usize,
}

impl TreeStatistics {
    /// Returns the number of inner nodes of all types (Python: the property `inner_nodes`).
    pub fn inner_nodes(&self) -> usize {
        self.nodes.values().sum()
    }
}

/// A tree as nested values, to compare two trees by what they map and not by their arrays (Python: nested tuples,
/// `("Leaf", key)` for a leaf and `(name of its type, prefix, ((partial key, structure of the child), ...))` for an
/// inner node).
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Structure {
    /// A leaf, with its key.
    Leaf(Vec<u8>),
    /// An inner node.
    Inner {
        /// The type of the node.
        node_type: NodeType,
        /// The prefix of the node.
        prefix: Vec<u8>,
        /// The pairs (partial key, structure of the child), ordered by partial key.
        children: Vec<(u8, Structure)>,
    },
}

/// An adaptive radix tree (ART): a radix tree with a span of one byte per level whose inner nodes have one of four
/// sizes, chosen by their number of children, and whose nodes exist only where keys are.
///
/// The keys are byte strings of one fixed length, so that no key is the beginning of another. They are ordered byte
/// by byte; to index non-negative whole numbers in their order, write them most significant byte first (big-endian).
/// A key has one value.
///
/// Lazy expansion and path compression are always on, so every inner node has at least two children:
///
/// - a key that shares its beginning with no other key hangs as a leaf directly below the last node it shares;
/// - a chain of nodes with one child each is one node with a prefix.
///
/// The paper stores at most 8 bytes of a prefix in a node and, for a longer prefix, skips the rest during a lookup
/// and checks the whole key at the leaf. This implementation stores the whole prefix at any length and compares it
/// during a lookup; it compares the key at the leaf as well, as lazy expansion requires.
///
/// The sizes of [`AdaptiveRadixTree::statistics`] are those of the layout of the paper, not of the Rust values.
///
/// An insert calls itself once per inner node on its way down, as the algorithm of the paper does. The stack of the
/// thread limits such a chain of calls, and a longer chain aborts the program; only keys of many thousand bytes that
/// share long beginnings reach it (Python raises a `RecursionError` after about 1000 calls). The keys of a database
/// index are far shorter.
///
/// The tree has no `delete`, `flush` and `bulkload`: Python's `delete` and `flush` raise `NotImplementedError` in
/// every case, and its `bulkload` comes from the interface `Index`, for which the port has no trait.
pub struct AdaptiveRadixTree<V> {
    /// The length of every key in bytes, at least 1.
    pub key_length: usize,
    /// The root: `None` for the empty tree, a leaf for a tree of one key, otherwise an inner node.
    pub root: Option<Node<V>>,
    /// The number of keys.
    pub count: usize,
}

impl<V: 'static> AdaptiveRadixTree<V> {
    /// Creates an empty tree for keys of `key_length` bytes.
    ///
    /// # Errors
    ///
    /// [`StoreError::InvalidConfiguration`] if `key_length` is 0 (Python: `ValueError` for a key length below 1).
    pub fn new(key_length: usize) -> Result<AdaptiveRadixTree<V>, StoreError> {
        if key_length < 1 {
            return Err(StoreError::InvalidConfiguration(format!(
                "the key length must be at least 1, not {key_length}"
            )));
        }
        Ok(AdaptiveRadixTree {
            key_length,
            root: None,
            count: 0,
        })
    }

    /// Returns the number of keys mapped by this index.
    pub fn size(&self) -> usize {
        self.count
    }

    /// Adds (puts) a new mapping from `key` to `value` into the tree and returns the events of this insert, see
    /// [`InsertInfo`]. A key has one value: if the key is in the tree already, its value is replaced. The tree takes
    /// ownership of the value (Python copies it).
    ///
    /// # Errors
    ///
    /// [`StoreError::WrongKeyLength`] if the key does not have the key length of the tree (Python: `ValueError`); the
    /// tree stays as it is.
    pub fn put(&mut self, key: &[u8], value: V) -> Result<InsertInfo, StoreError> {
        self.check_key(key)?;
        let mut info: InsertInfo = InsertInfo::default();
        match &mut self.root {
            // case 1 of the insert, the tree is empty: the leaf becomes the root:
            None => {
                info.events.push(InsertEvent::FirstLeaf { depth: 0 });
                self.root = Some(Node::Leaf(Leaf {
                    key: key.to_vec(),
                    value,
                }));
            }
            Some(root) => Self::insert(root, key, value, 0, &mut info.events),
        }

        // a new key was added unless the insert ended with the replacement of a value:
        if !matches!(info.events.last(), Some(InsertEvent::ValueReplaced { .. })) {
            self.count += 1;
        }
        Ok(info)
    }

    /// Inserts `key` with `value` into the subtree of the node `node` (Figure 9 of the paper); `depth` is the number
    /// of bytes of the key used on the way to the node, and the insert appends its events to `events`.
    ///
    /// The cases are those of Python's `_insert`, but where a new node takes the place of the old one, the insert puts
    /// it into the place of the node directly (`node` refers to that place). Python's `_insert` returns the node that
    /// now stands there instead, and the caller puts it into the parent with `replace_child` if it changed. Case 1, the
    /// empty tree, is handled by [`AdaptiveRadixTree::put`], as there is no node yet.
    fn insert(
        node: &mut Node<V>,
        key: &[u8],
        value: V,
        depth: usize,
        events: &mut Vec<InsertEvent>,
    ) {
        let inner: &mut Box<dyn InnerNode<V>> = match node {
            // case 2, a leaf: the same key gets the new value; another key shares the leaf's way up to here, so a new
            // node takes the place of the leaf, branches on the first byte in which the two keys differ, and keeps
            // the equal bytes before it as its prefix:
            Node::Leaf(leaf) => {
                if leaf.key == key {
                    leaf.value = value;
                    events.push(InsertEvent::ValueReplaced { depth });
                    return;
                }
                let mut differ: usize = depth;
                while key[differ] == leaf.key[differ] {
                    differ += 1;
                }
                let old_byte: u8 = leaf.key[differ];
                let mut parent: Node4<V> = Node4::new(key[depth..differ].to_vec());
                parent.add_child(
                    key[differ],
                    Node::Leaf(Leaf {
                        key: key.to_vec(),
                        value,
                    }),
                );
                events.push(InsertEvent::LeafSplit {
                    depth,
                    prefix: parent.prefix.clone(),
                    old_byte,
                    new_byte: key[differ],
                });
                put_above(node, parent, old_byte);
                return;
            }
            Node::Inner(inner) => inner,
        };

        // case 3, the key leaves the prefix of the node: a new node above it keeps the part of the prefix the key
        // shares and branches on the byte in which they differ; the node keeps the rest of its prefix after that
        // byte:
        let prefix: &[u8] = inner.prefix();
        let mut matched: usize = 0;
        while matched < prefix.len() && prefix[matched] == key[depth + matched] {
            matched += 1;
        }
        if matched < prefix.len() {
            let old_byte: u8 = prefix[matched];
            let remaining_prefix: Vec<u8> = prefix[matched + 1..].to_vec();
            let mut parent: Node4<V> = Node4::new(prefix[..matched].to_vec());
            parent.add_child(
                key[depth + matched],
                Node::Leaf(Leaf {
                    key: key.to_vec(),
                    value,
                }),
            );
            events.push(InsertEvent::PrefixSplit {
                depth,
                prefix: parent.prefix.clone(),
                old_byte,
                new_byte: key[depth + matched],
                remaining_prefix: remaining_prefix.clone(),
            });
            inner.set_prefix(remaining_prefix);
            put_above(node, parent, old_byte);
            return;
        }
        if !prefix.is_empty() {
            events.push(InsertEvent::PrefixMatched {
                depth,
                node_type: inner.node_type(),
                prefix: prefix.to_vec(),
            });
        }

        // the key has the prefix of the node, so the next byte of the key selects a child:
        let depth: usize = depth + prefix.len();
        let byte: u8 = key[depth];
        let node_type: NodeType = inner.node_type();

        // case 4, there is a child: insert below it, in its place:
        if let Some(child) = inner.find_child_mut(byte) {
            events.push(InsertEvent::Descended {
                depth,
                node_type,
                byte,
            });
            Self::insert(child, key, value, depth + 1, events);
            return;
        }

        // case 5, there is no child: the key becomes a new leaf of the node; a full node is first replaced by a node
        // of the next larger type:
        if inner.is_full() {
            let larger: Box<dyn InnerNode<V>> = inner.grown();
            events.push(InsertEvent::NodeGrown {
                depth,
                from_type: node_type,
                to_type: larger.node_type(),
            });
            *inner = larger;
        }
        inner.add_child(
            byte,
            Node::Leaf(Leaf {
                key: key.to_vec(),
                value,
            }),
        );
        events.push(InsertEvent::LeafAdded {
            depth,
            node_type: inner.node_type(),
            byte,
        });
    }

    /// Returns the value of `key`, or `None` if the key is not in the tree (Python returns an iterator over the value
    /// or over nothing).
    ///
    /// # Errors
    ///
    /// [`StoreError::WrongKeyLength`] if the key does not have the key length of the tree (Python: `ValueError`).
    pub fn get(&self, key: &[u8]) -> Result<Option<&V>, StoreError> {
        self.check_key(key)?;
        Ok(self.find_leaf(key).map(|leaf| &leaf.value))
    }

    /// Returns the leaf that holds `key`, a key of the key length of the tree, or `None` if the key is not in the tree
    /// (Python: `_find_leaf`; Figure 7 of the paper).
    fn find_leaf(&self, key: &[u8]) -> Option<&Leaf<V>> {
        let mut node: Option<&Node<V>> = self.root.as_ref();
        let mut depth: usize = 0;
        while let Some(Node::Inner(inner)) = node {
            // the key must continue with the prefix of the node:
            let prefix: &[u8] = inner.prefix();
            if key[depth..depth + prefix.len()] != *prefix {
                return None;
            }
            depth += prefix.len();
            // the next byte selects the child:
            node = inner.find_child(key[depth]);
            depth += 1;
        }

        // lazy expansion: the bytes of the key after the last node were not looked at, so compare the whole key:
        match node {
            Some(Node::Leaf(leaf)) if leaf.key == key => Some(leaf),
            _ => None,
        }
    }

    /// Returns the tree as nested values, to compare two trees by what they map and not by their arrays; `None` for
    /// the empty tree, see [`Structure`].
    ///
    /// The pointers of a [`Node48`] stand in the order in which its children were added, so two trees with the same
    /// keys can differ in their arrays; their structures are equal.
    pub fn structure(&self) -> Option<Structure> {
        self.root.as_ref().map(structure)
    }

    /// Counts the nodes of the tree and the bytes of its inner nodes and returns these sizes, see
    /// [`TreeStatistics`].
    pub fn statistics(&self) -> TreeStatistics {
        let mut nodes: IndexMap<NodeType, usize> =
            NODE_TYPES.iter().map(|node_type| (*node_type, 0)).collect();
        let mut inner_node_bytes: usize = 0;
        let mut height: usize = 0;

        // visit every node once, each with the number of inner nodes on the way to it, itself included:
        let mut to_visit: Vec<(&Node<V>, usize)> = self.root.iter().map(|root| (root, 1)).collect();
        while let Some((node, level)) = to_visit.pop() {
            let Node::Inner(inner) = node else {
                continue;
            };
            nodes[&inner.node_type()] += 1;
            inner_node_bytes += inner.node_type().bytes();
            height = height.max(level);
            to_visit.extend(
                inner
                    .children()
                    .into_iter()
                    .map(|(_, child)| (child, level + 1)),
            );
        }

        TreeStatistics {
            keys: self.count,
            nodes,
            inner_node_bytes,
            height,
        }
    }

    /// Checks that `key` has the key length of the tree (Python: `_check_key`, which also checks that the key is of the
    /// type `bytes`; here the type of the parameter ensures that).
    ///
    /// # Errors
    ///
    /// [`StoreError::WrongKeyLength`] if it has another length (Python: `ValueError`).
    fn check_key(&self, key: &[u8]) -> Result<(), StoreError> {
        if key.len() != self.key_length {
            return Err(StoreError::WrongKeyLength {
                key: hex(key),
                length: key.len(),
                key_length: self.key_length,
            });
        }
        Ok(())
    }
}

impl<V: fmt::Display> AdaptiveRadixTree<V> {
    /// Prints one line per node, children indented below their node and labelled with their partial key in
    /// hexadecimal digits; an empty tree prints `(empty)`. The text is the one of [`fmt::Display`].
    pub fn show(&self) {
        print!("{self}");
    }
}

impl<V: fmt::Display> fmt::Display for AdaptiveRadixTree<V> {
    /// Writes the text that [`AdaptiveRadixTree::show`] prints, each line ending with a line break (Python's `show`
    /// prints it; the Python tree has no `__str__`).
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        writeln!(f, "AdaptiveRadixTree:")?;
        let Some(root) = &self.root else {
            return writeln!(f, "\t(empty)");
        };

        // visit the nodes from the root down, each with the text that leads to it and its indentation:
        let mut to_show: Vec<(String, &Node<V>, usize)> = vec![(String::new(), root, 1)];
        while let Some((label, node, indentation)) = to_show.pop() {
            let tabs: String = "\t".repeat(indentation);
            let inner: &dyn InnerNode<V> = match node {
                Node::Leaf(leaf) => {
                    writeln!(f, "{tabs}{label}Leaf {}: {}", hex(&leaf.key), leaf.value)?;
                    continue;
                }
                Node::Inner(inner) => inner.as_ref(),
            };
            let prefix: String = if inner.prefix().is_empty() {
                "-".to_string()
            } else {
                hex(inner.prefix())
            };
            writeln!(
                f,
                "{tabs}{label}{} prefix={prefix}",
                inner.node_type().name()
            )?;
            // the children are taken from the end of the list, so put them there in reverse order:
            for (byte, child) in inner.children().into_iter().rev() {
                to_show.push((format!("{byte:02x} -> "), child, indentation + 1));
            }
        }
        Ok(())
    }
}

/// Puts the new node `parent` into the place of `node` and hangs the old node below it, as the child of the partial
/// key `byte`: the last step of a leaf split and of a prefix split (Python: `parent.add_child(byte, node)`, after
/// which `_insert` returns `parent`, which takes the place of `node`).
fn put_above<V: 'static>(node: &mut Node<V>, parent: Node4<V>, byte: u8) {
    // the new node takes the place; the old node, now out of its place, becomes its child:
    let old: Node<V> = std::mem::replace(node, Node::Inner(Box::new(parent)));
    if let Node::Inner(parent) = node {
        parent.add_child(byte, old);
    }
}

/// Returns the subtree of the node `node` as nested values, see [`AdaptiveRadixTree::structure`] (Python:
/// `_structure`).
fn structure<V>(node: &Node<V>) -> Structure {
    match node {
        Node::Leaf(leaf) => Structure::Leaf(leaf.key.clone()),
        Node::Inner(inner) => Structure::Inner {
            node_type: inner.node_type(),
            prefix: inner.prefix().to_vec(),
            children: inner
                .children()
                .into_iter()
                .map(|(byte, child)| (byte, structure(child)))
                .collect(),
        },
    }
}

/// Returns the bytes `bytes` in hexadecimal digits, two per byte (Python: `bytes.hex()`).
fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|byte| format!("{byte:02x}")).collect()
}
