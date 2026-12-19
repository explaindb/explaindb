// Code generated from system/indexes/btree.py, system/interfaces/indexing/Index.py. DO NOT EDIT.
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

//! B+-tree index with node splitting (Python: `system/indexes/btree.py`).
//!
//! A node is shared as a Python object is: the parent owns it through an `Rc`, and the links of the chain of leaves
//! point to their neighbours through a `Weak`, which owns nothing. So a tree has no cycle of owners and is freed when
//! it is dropped. A link whose leaf has been freed, because no parent holds it any more, leads nowhere: the consistency
//! check reports it as broken (Inv5), a range scan ends there, and the DOT text draws no edge for it.

use std::cell::RefCell;
use std::collections::{BTreeSet, HashSet};
use std::fmt;
use std::mem;
use std::rc::{Rc, Weak};
use std::sync::atomic::{AtomicUsize, Ordering};

use crate::error::StoreError;

/// The counter that gives every node its id, shared by all trees (Python: the class variable `AbstractNode._ids`).
static NODE_IDS: AtomicUsize = AtomicUsize::new(0);

/// The message of the panic of the consistency check on a tree or subtree with counting leaves (Python:
/// `NotImplementedError`).
const COUNTING_LEAVES_NOT_SUPPORTED: &str =
    "the consistency check does not support trees with counting leaves";

/// Returns the next unique id of a node (Python: `next(self._ids)`).
fn next_node_id() -> usize {
    NODE_IDS.fetch_add(1, Ordering::Relaxed)
}

/// Optional information returned by a put of a node, describing the effect of the insertion (Python: the base class
/// `PutInfo` of `system/interfaces/indexing/Index.py` and its subclasses `NoSplit` and `SplitHappens`).
pub enum PutInfo<K, V> {
    /// The put did not cause the node to split (Python: `NoSplit`).
    NoSplit,
    /// The put caused the node to split into two (Python: `SplitHappens`).
    SplitHappens(SplitHappens<K, V>),
}

/// Result of a put that caused a node to split into two (Python: `SplitHappens`).
///
/// Wraps the two nodes produced by the split and the pivot key that separates them: `left_node` holds the keys below
/// the pivot, `right_node` holds the keys at or above it, and `pivot` is the separating key propagated up to the
/// parent.
pub struct SplitHappens<K, V> {
    /// The new node with the keys below the pivot.
    pub left_node: Node<K, V>,
    /// The new node with the keys at or above the pivot.
    pub right_node: Node<K, V>,
    /// The key that separates the two nodes, propagated up to the parent.
    pub pivot: K,
}

/// Returns the leaf that `link` leads to, or `None` if the link is not set or its leaf has been freed.
fn linked_leaf<K, V>(link: &Option<Weak<RefCell<Leaf<K, V>>>>) -> Option<Rc<RefCell<Leaf<K, V>>>> {
    link.as_ref().and_then(Weak::upgrade)
}

/// Returns whether `link` leads to `leaf` (Python: `link is leaf`); a link to a freed leaf leads nowhere.
fn links_to<K, V>(
    link: &Option<Weak<RefCell<Leaf<K, V>>>>,
    leaf: &Rc<RefCell<Leaf<K, V>>>,
) -> bool {
    // a `Weak` keeps the memory of its node reserved, so the address of a freed leaf is never that of a living one:
    link.as_ref()
        .is_some_and(|link| std::ptr::eq(link.as_ptr(), Rc::as_ptr(leaf)))
}

/// Returns the text of the element at position `i` of `items`, or an empty text past their end (Python:
/// `items[i] if i < len(items) else ""`).
fn text_at<T: fmt::Display>(items: &[T], i: usize) -> String {
    match items.get(i) {
        Some(item) => item.to_string(),
        None => String::new(),
    }
}

/// Returns the leftmost leaf of the subtree of a node, i.e. the one reached by always following the first pointer
/// (Python: `_leftmost_leaf`); `node` itself if it is a leaf.
///
/// # Panics
///
/// If the way down ends at a counting leaf, which the consistency check does not support (Python: `AttributeError`
/// when the caller reads its keys).
fn leftmost_leaf<K, V>(node: &Node<K, V>) -> Rc<RefCell<Leaf<K, V>>> {
    let mut node: Node<K, V> = node.clone();
    loop {
        let child: Node<K, V> = match &node {
            Node::Inner(inner) => inner.borrow().children[0].clone(),
            Node::Leaf(leaf) => return Rc::clone(leaf),
            Node::CountingLeaf(_) => panic!("{COUNTING_LEAVES_NOT_SUPPORTED}"),
        };
        node = child;
    }
}

/// Returns the rightmost leaf of the subtree of a node, i.e. the one reached by always following the last pointer
/// (Python: `_rightmost_leaf`); `node` itself if it is a leaf.
///
/// # Panics
///
/// See [`leftmost_leaf`].
fn rightmost_leaf<K, V>(node: &Node<K, V>) -> Rc<RefCell<Leaf<K, V>>> {
    let mut node: Node<K, V> = node.clone();
    loop {
        let child: Node<K, V> = match &node {
            Node::Inner(inner) => {
                inner.borrow().children[inner.borrow().children.len() - 1].clone()
            }
            Node::Leaf(leaf) => return Rc::clone(leaf),
            Node::CountingLeaf(_) => panic!("{COUNTING_LEAVES_NOT_SUPPORTED}"),
        };
        node = child;
    }
}

/// Returns the number of pointers on the way from a node down to its leftmost leaf (Python: `_height`): 0 for a leaf,
/// 1 for an inner node above leaves, and so on.
fn height<K, V>(node: &Node<K, V>) -> usize {
    let mut node: Node<K, V> = node.clone();
    let mut height: usize = 0;
    while let Node::Inner(inner) = &node {
        let child: Node<K, V> = inner.borrow().children[0].clone();
        node = child;
        height += 1;
    }
    height
}

/// Describes how full a node is, for the message of a broken invariant Inv2 (Python: `_fill_of`), e.g. "the leaf [39]
/// holds 1 of 4 entries" or "the inner node [] has 1 of 4 pointers"; the keys are written as `Debug` text.
///
/// # Panics
///
/// For a counting leaf, which the consistency check does not support.
fn fill_of<K: fmt::Debug, V>(node: &Node<K, V>) -> String {
    match node {
        Node::Inner(inner) => {
            let inner = inner.borrow();
            format!(
                "the inner node {:?} has {} of {} pointers",
                inner.keys,
                inner.children.len(),
                inner.capacity + 1
            )
        }
        Node::Leaf(leaf) => {
            let leaf = leaf.borrow();
            format!(
                "the leaf {:?} holds {} of {} entries",
                leaf.keys,
                leaf.keys.len(),
                leaf.capacity
            )
        }
        Node::CountingLeaf(_) => panic!("{COUNTING_LEAVES_NOT_SUPPORTED}"),
    }
}

/// Returns all nodes of a tree, the root first, after checking that the pointers reach each of them exactly once from
/// the root (Python: `_nodes_reached_once`).
///
/// A node reached twice, through a pointer back up or because two inner nodes point to it, would make the other checks
/// of [`BPlusTree::consistency_check`] run forever or look at the node twice. Nodes are told apart by their address
/// (Python: `id(node)`).
///
/// # Panics
///
/// If a node is reached twice (Python: `AssertionError`), or if the tree has counting leaves, which the consistency
/// check does not support (Python: `NotImplementedError`).
fn nodes_reached_once<K, V>(root: &Node<K, V>) -> Vec<Node<K, V>> {
    let mut nodes: Vec<Node<K, V>> = Vec::new();
    let mut seen: HashSet<*const ()> = HashSet::new();
    let mut to_visit: Vec<Node<K, V>> = vec![root.clone()];
    while let Some(node) = to_visit.pop() {
        assert!(
            !seen.contains(&node.address()),
            "the pointers reach a node twice from the root: a pointer leads back up, or a node has two parents"
        );
        if let Node::CountingLeaf(_) = node {
            panic!("{COUNTING_LEAVES_NOT_SUPPORTED}");
        }
        seen.insert(node.address());
        if let Node::Inner(inner) = &node {
            to_visit.extend(inner.borrow().children.iter().cloned());
        }
        nodes.push(node);
    }
    nodes
}

/// A node of a B+-tree: an inner node, a leaf or a counting leaf (Python: the abstract class `BPlusTree.AbstractNode`
/// and its subclasses). A node and its subtree form a valid B+-tree index on their own.
///
/// A `Node` is a shared reference to the node, as a Python variable is: cloning it gives a second reference to the
/// same node, not a copy. The methods of a node reach it through its `RefCell`, so they take `&self`: `put` and
/// `split` borrow the node mutably, the other methods share it. A method panics if a borrow it needs conflicts with
/// one held already: e.g. a mutable borrow that the caller holds, or, in `put` and `split`, a pointer that leads back
/// up to a node on the way down, or a leaf linked to itself.
pub enum Node<K, V> {
    /// An inner node (Python: `BPlusTree.Inner`).
    Inner(Rc<RefCell<Inner<K, V>>>),
    /// A leaf (Python: `BPlusTree.Leaf`).
    Leaf(Rc<RefCell<Leaf<K, V>>>),
    /// A leaf that does not store values but counts the puts (Python: `BPlusTree.CountingLeaf`).
    CountingLeaf(Rc<RefCell<CountingLeaf>>),
}

impl<K, V> Clone for Node<K, V> {
    /// Returns a second reference to the same node, not a copy of the node.
    fn clone(&self) -> Self {
        match self {
            Node::Inner(inner) => Node::Inner(Rc::clone(inner)),
            Node::Leaf(leaf) => Node::Leaf(Rc::clone(leaf)),
            Node::CountingLeaf(counting_leaf) => Node::CountingLeaf(Rc::clone(counting_leaf)),
        }
    }
}

impl<K, V> From<Inner<K, V>> for Node<K, V> {
    /// Returns a node that holds the new inner node `inner`.
    fn from(inner: Inner<K, V>) -> Self {
        Node::Inner(Rc::new(RefCell::new(inner)))
    }
}

impl<K, V> From<Leaf<K, V>> for Node<K, V> {
    /// Returns a node that holds the new leaf `leaf`.
    fn from(leaf: Leaf<K, V>) -> Self {
        Node::Leaf(Rc::new(RefCell::new(leaf)))
    }
}

impl<K, V> From<CountingLeaf> for Node<K, V> {
    /// Returns a node that holds the new counting leaf `counting_leaf`.
    fn from(counting_leaf: CountingLeaf) -> Self {
        Node::CountingLeaf(Rc::new(RefCell::new(counting_leaf)))
    }
}

impl<K, V> Node<K, V> {
    /// Returns the unique id of the node (Python: the attribute `id`).
    pub fn id(&self) -> usize {
        match self {
            Node::Inner(inner) => inner.borrow().id,
            Node::Leaf(leaf) => leaf.borrow().id,
            Node::CountingLeaf(counting_leaf) => counting_leaf.borrow().id,
        }
    }

    /// Returns the capacity of the node, the maximum number of keys it can store (Python: the attribute `capacity`).
    pub fn capacity(&self) -> usize {
        match self {
            Node::Inner(inner) => inner.borrow().capacity,
            Node::Leaf(leaf) => leaf.borrow().capacity,
            Node::CountingLeaf(counting_leaf) => counting_leaf.borrow().capacity,
        }
    }

    /// Returns whether this node and `other` are the same node (Python: `self is other`).
    pub fn ptr_eq(&self, other: &Node<K, V>) -> bool {
        self.address() == other.address()
    }

    /// Returns the address of the node, which tells it apart from every other node (Python: `id(node)`).
    fn address(&self) -> *const () {
        match self {
            Node::Inner(inner) => Rc::as_ptr(inner).cast::<()>(),
            Node::Leaf(leaf) => Rc::as_ptr(leaf).cast::<()>(),
            Node::CountingLeaf(counting_leaf) => Rc::as_ptr(counting_leaf).cast::<()>(),
        }
    }

    /// Returns true if the node is full, otherwise false.
    ///
    /// # Panics
    ///
    /// For a counting leaf, which does not support it (Python: `NotImplementedError`).
    pub fn is_full(&self) -> bool {
        match self {
            Node::Inner(inner) => inner.borrow().is_full(),
            Node::Leaf(leaf) => leaf.borrow().is_full(),
            Node::CountingLeaf(counting_leaf) => counting_leaf.borrow().is_full(),
        }
    }

    /// Returns true if the node is at least half full, otherwise false.
    ///
    /// Every node of a B+-tree except the root must be at least half full (invariant Inv2 of lecture 06a, slide
    /// "B-Tree Invariants and Rules"). For a leaf this counts its entries, for an inner node its pointers to children
    /// (one more than its keys): after a split, an inner node may hold fewer keys than half its capacity c, but never
    /// fewer pointers than half of the c + 1 it can hold.
    ///
    /// # Panics
    ///
    /// For a counting leaf, which does not support it (Python: `NotImplementedError`).
    pub fn is_at_least_half_full(&self) -> bool {
        match self {
            Node::Inner(inner) => inner.borrow().is_at_least_half_full(),
            Node::Leaf(leaf) => leaf.borrow().is_at_least_half_full(),
            Node::CountingLeaf(counting_leaf) => counting_leaf.borrow().is_at_least_half_full(),
        }
    }

    /// Returns the number of keys in the subtree.
    pub fn size(&self) -> usize {
        match self {
            Node::Inner(inner) => inner.borrow().size(),
            Node::Leaf(leaf) => leaf.borrow().size(),
            Node::CountingLeaf(counting_leaf) => counting_leaf.borrow().size(),
        }
    }

    /// Appends the description of the node and its subtree in the DOT format of graphviz to `s` and returns it.
    pub fn dot(&self, s: String) -> String
    where
        K: fmt::Display,
        V: fmt::Display,
    {
        match self {
            Node::Inner(inner) => inner.borrow().dot(s),
            Node::Leaf(leaf) => leaf.borrow().dot(s),
            Node::CountingLeaf(counting_leaf) => counting_leaf.borrow().dot(s),
        }
    }

    /// Shows the content of the node: prints it, here as `Debug` text (Python: `print`, which writes the `repr`).
    pub fn show(&self)
    where
        K: fmt::Debug,
        V: fmt::Debug,
    {
        match self {
            Node::Inner(inner) => inner.borrow().show(),
            Node::Leaf(leaf) => leaf.borrow().show(),
            Node::CountingLeaf(counting_leaf) => counting_leaf.borrow().show(),
        }
    }
}

impl<K: Ord + Clone, V> Node<K, V> {
    /// Inserts the given `key` and `value` into the node, a new key in order, an existing key with the new value.
    ///
    /// Returns [`PutInfo::NoSplit`] if the pair fit without splitting, or [`PutInfo::SplitHappens`] (wrapping the two
    /// new nodes and the pivot) if this insertion caused a split.
    ///
    /// # Panics
    ///
    /// If a node on the way down is broken, e.g. a leaf that holds more keys than its capacity.
    pub fn put(&self, key: K, value: V) -> PutInfo<K, V> {
        match self {
            Node::Inner(inner) => inner.borrow_mut().put(key, value),
            Node::Leaf(leaf) => leaf.borrow_mut().put(key, value),
            Node::CountingLeaf(counting_leaf) => counting_leaf.borrow_mut().put(key, value),
        }
    }

    /// Split-operation for nodes. Splits the keys and values of this node into two new nodes and returns a
    /// [`SplitHappens`] wrapping the left node, the right node, and the new pivot. Moves the keys and values (or
    /// children) into the new nodes and leaves this node empty (Python copies them and leaves the node as it was); the
    /// tree discards this node either way.
    ///
    /// # Panics
    ///
    /// If the node has no key, or for a counting leaf, which does not support it (Python: `NotImplementedError`).
    pub fn split(&self) -> SplitHappens<K, V> {
        match self {
            Node::Inner(inner) => inner.borrow_mut().split(),
            Node::Leaf(leaf) => leaf.borrow_mut().split(),
            Node::CountingLeaf(counting_leaf) => counting_leaf.borrow().split(),
        }
    }

    /// Returns a copy of the value of `key` (Python: an iterator over the value, see `PointQueryMixIn.get`); a
    /// reference cannot leave the `RefCell` of the leaf.
    ///
    /// # Errors
    ///
    /// [`StoreError::IndexKeyNotFound`] if the key is not in the subtree, at once (Python: a `KeyError` without a
    /// message, when the iterator is advanced).
    ///
    /// # Panics
    ///
    /// If the search reaches a counting leaf, which does not support it (Python: `NotImplementedError`).
    pub fn get(&self, key: &K) -> Result<V, StoreError>
    where
        K: fmt::Display,
        V: Clone,
    {
        match self {
            Node::Inner(inner) => inner.borrow().get(key),
            Node::Leaf(leaf) => leaf.borrow().get(key),
            Node::CountingLeaf(counting_leaf) => counting_leaf.borrow().get(key),
        }
    }

    /// Returns copies of all values whose key lies in the range [`min_key`, `max_key`] (both bounds inclusive), in
    /// the order of their keys (Python: an iterator, see `RangeQueryMixIn.get_all_in_range`). The scan follows the
    /// links of the chain of leaves from the first leaf of the range on, also beyond the subtree.
    ///
    /// # Panics
    ///
    /// If the search reaches a counting leaf, which does not support it (Python: `NotImplementedError`).
    pub fn get_all_in_range(&self, min_key: &K, max_key: &K) -> Vec<V>
    where
        V: Clone,
    {
        match self {
            Node::Inner(inner) => inner.borrow().get_all_in_range(min_key, max_key),
            Node::Leaf(leaf) => leaf.borrow().get_all_in_range(min_key, max_key),
            Node::CountingLeaf(counting_leaf) => {
                counting_leaf.borrow().get_all_in_range(min_key, max_key)
            }
        }
    }

    /// Checks that the subtree of this node is a valid B+-tree with this node as its root.
    ///
    /// Panics if the structure of a node is broken (an inner node with not exactly one more child than keys or with a
    /// child twice, a leaf with not as many values as keys), or if one of the invariants of lecture 06a (slide "B-Tree
    /// Invariants and Rules") does not hold; the message then starts with the name of the invariant:
    ///
    /// - Inv1: each node partitions the keys of its subtree: the subtree of the child between the separators a and b
    ///   holds only keys k with a <= k < b;
    /// - Inv2: every node of the subtree except this one is at least half full (see [`Node::is_at_least_half_full`]);
    /// - Inv3: all leaves of the subtree lie at the same depth;
    /// - Inv4: the keys inside each node are sorted in ascending order, without duplicates, and no node holds more
    ///   keys than its capacity;
    /// - Inv5: each leaf of the subtree is linked to its left and right neighbour in key order; a link to a leaf that
    ///   has been freed counts as broken.
    ///
    /// The links of the leftmost and rightmost leaf may point outside the subtree, as the subtree may be part of a
    /// larger tree. [`BPlusTree::consistency_check`] checks in addition that the chain of leaves begins at the tree's
    /// first leaf and ends at its last, that every node has the capacity of the tree, and that the pointers reach
    /// every node exactly once (a pointer back up would make this check run forever). The check consists of
    /// `assert!`s, which run in every build (Python's `assert` statements do nothing when Python runs with `-O`). The
    /// messages write keys as `Debug` text, which for integers is the text of Python.
    ///
    /// # Panics
    ///
    /// As described above, and for a subtree with counting leaves, which the check does not support (Python:
    /// `NotImplementedError` or `AttributeError`).
    pub fn consistency_check(&self)
    where
        K: fmt::Debug,
    {
        match self {
            Node::Inner(inner) => inner.borrow().consistency_check(),
            Node::Leaf(leaf) => leaf.borrow().consistency_check(),
            Node::CountingLeaf(counting_leaf) => counting_leaf.borrow().consistency_check(),
        }
    }
}

/// Inner node of a B+-tree (Python: `BPlusTree.Inner`). Inner nodes have keys and references to the subtrees of
/// their children, i.e. inner nodes or leaves. An inner node on its own is an index structure.
pub struct Inner<K, V> {
    /// The unique id of the node, used in the DOT text.
    pub id: usize,
    /// The maximum number of keys that can be stored in this node.
    pub capacity: usize,
    /// The keys of the node, which separate the subtrees of its children.
    pub keys: Vec<K>,
    /// The children of the node, one more than keys; the node owns them.
    pub children: Vec<Node<K, V>>,
}

impl<K: Ord, V> Inner<K, V> {
    /// Returns a new inner node with the capacity `capacity` (the maximum number of keys that can be stored in this
    /// node), the keys `keys` and the children `children`.
    ///
    /// # Panics
    ///
    /// If there is not exactly one more child than keys, or if the keys are not sorted (equal neighbouring keys pass).
    pub fn new(capacity: usize, keys: Vec<K>, children: Vec<Node<K, V>>) -> Inner<K, V> {
        let id: usize = next_node_id();
        assert!(
            keys.len() + 1 == children.len(),
            "an inner node has to contain one more child than keys"
        );
        assert!(keys.is_sorted(), "keys need to be sorted");
        Inner {
            id,
            capacity,
            keys,
            children,
        }
    }

    /// See [`Node::split`].
    ///
    /// Splits the keys and children of this node into two new inner nodes plus pivot.
    ///
    /// # Panics
    ///
    /// If the node has no key (Python: `IndexError`), or if it has fewer children than the split needs.
    pub fn split(&mut self) -> SplitHappens<K, V> {
        // find middle (aka pivot) element:
        let mid: usize = self.keys.len() / 2;

        // move the keys and children into two new Inner instances and take out the pivot key,
        // note: this is in spirit similar to what happens in a partitioning step in quicksort:
        // BUT: the pivot is REMOVED from the partitions, it moves up into the parent! (compare with Leaf::split)
        let right_keys: Vec<K> = self.keys.split_off(mid + 1);
        let pivot: K = self
            .keys
            .pop()
            .expect("split_off left the keys up to the pivot");
        let right_children: Vec<Node<K, V>> = self.children.split_off(mid + 1);
        SplitHappens {
            // left node:
            left_node: Node::from(Inner::new(
                self.capacity,
                mem::take(&mut self.keys),
                mem::take(&mut self.children),
            )),
            // right node:
            right_node: Node::from(Inner::new(self.capacity, right_keys, right_children)),
            // the pivot (key) separating the two partitions (aka nodes):
            pivot,
        }
    }
}

impl<K, V> Inner<K, V> {
    /// Returns true if the node is full, otherwise false.
    pub fn is_full(&self) -> bool {
        self.keys.len() == self.capacity
    }

    /// See [`Node::is_at_least_half_full`].
    ///
    /// Counts the pointers to children: a node with capacity c has up to c + 1 of them, so it needs at least
    /// (c + 1) / 2, rounded up.
    pub fn is_at_least_half_full(&self) -> bool {
        self.children.len() >= (self.capacity + 1).div_ceil(2)
    }

    /// Returns the number of keys mapped by this subtree: the sum of the numbers of keys of the subtrees of its
    /// children.
    pub fn size(&self) -> usize {
        self.children.iter().map(Node::size).sum()
    }

    /// See [`Node::dot`].
    ///
    /// Draws a row of `capacity` keys with a port for a pointer before each, a last port after them, an edge to each
    /// child, and then the subtrees of the children.
    pub fn dot(&self, mut s: String) -> String
    where
        K: fmt::Display,
        V: fmt::Display,
    {
        s += &format!("\t{} [label=<\n", self.id);
        s += "\t\t<TABLE BORDER=\"0\" CELLBORDER=\"1\" CELLSPACING=\"0\" CELLPADDING=\"4\">\n";
        s += "\t\t\t<TR>";
        for i in 0..self.capacity {
            s += &format!("<TD BGCOLOR=\"royalblue\" PORT=\"p{i}\"></TD>");
            s += &format!(
                "<TD BGCOLOR=\"khaki1\" WIDTH=\"20\">{}</TD>",
                text_at(&self.keys, i)
            );
        }

        s += &format!(
            "<TD BGCOLOR=\"royalblue\" PORT=\"p{}\"></TD>",
            self.keys.len()
        );
        s += "</TR>\n";
        s += "\t\t</TABLE>\n";
        s += "\t>, shape=plaintext];\n";
        // draw edges
        for (i, child) in self.children.iter().enumerate() {
            s += &format!("\t{}:p{i} -> {};\n", self.id, child.id());
        }
        // recursively dot children
        for child in &self.children {
            s = child.dot(s);
        }
        s
    }

    /// Shows the content of the inner node: prints its keys, then the content of each child.
    pub fn show(&self)
    where
        K: fmt::Debug,
        V: fmt::Debug,
    {
        println!("{:?}", self.keys);
        for child in &self.children {
            child.show();
        }
    }
}

impl<K: Ord + Clone, V> Inner<K, V> {
    /// See [`Node::put`].
    ///
    /// Puts the pair into the child whose subtree covers the key. If that child split, this node puts the two new
    /// children and the pivot in its place; if it is full, it first takes the pivot as one key more than its capacity
    /// (a temporary overflow) and then splits itself.
    ///
    /// # Panics
    ///
    /// See [`Node::put`].
    pub fn put(&mut self, key: K, value: V) -> PutInfo<K, V> {
        // perform binary search to find the position to insert the key (Python: `bisect.bisect`):
        let pos: usize = self.keys.partition_point(|separator| separator <= &key);
        let put_info: PutInfo<K, V> = self.children[pos].put(key, value);

        // a split happened in the layer immediately below this node:
        if let PutInfo::SplitHappens(split_happens) = put_info {
            // check if this node is full:
            if self.is_full() {
                // the position of the pivot (Python: `bisect.bisect_left`):
                let pivot_pos: usize = self
                    .keys
                    .partition_point(|separator| separator < &split_happens.pivot);
                // remove old child and replace with the two new children (obtained through split in layer below):
                self.children.remove(pivot_pos);
                // insert the two new children at the correct position:
                self.children.insert(pivot_pos, split_happens.left_node);
                self.children
                    .insert(pivot_pos + 1, split_happens.right_node);
                // insert the pivot: this node now overflows temporarily, as it holds capacity + 1 keys, one more
                // than allowed; the split right below replaces it by two new nodes:
                self.keys.insert(pivot_pos, split_happens.pivot);

                // split this node:
                return PutInfo::SplitHappens(self.split());
            }

            // post condition: this node is not full and has room to insert the new pivot returned from the split;
            // remove old child and replace with the two new children (obtained through split in layer below):
            self.children.remove(pos);
            self.children.insert(pos, split_happens.left_node);
            self.children.insert(pos + 1, split_happens.right_node);
            self.keys.insert(pos, split_happens.pivot);
        }

        PutInfo::NoSplit
    }

    /// See [`Node::get`].
    ///
    /// Finds the subtree to search for `key` and calls `get` on that subtree.
    ///
    /// # Errors
    ///
    /// See [`Node::get`].
    ///
    /// # Panics
    ///
    /// See [`Node::get`]; also if this node has fewer children than keys + 1, so that the subtree of the key is
    /// missing.
    pub fn get(&self, key: &K) -> Result<V, StoreError>
    where
        K: fmt::Display,
        V: Clone,
    {
        // find subtree (Python: `bisect.bisect`):
        let pos: usize = self.keys.partition_point(|separator| separator <= key);

        // delegate to subtree:
        self.children[pos].get(key)
    }

    /// See [`Node::get_all_in_range`].
    ///
    /// Finds the subtree to search for the given key range and calls `get_all_in_range` on that subtree.
    ///
    /// # Panics
    ///
    /// See [`Node::get_all_in_range`]; also if this node has fewer children than keys + 1, so that the subtree of
    /// `min_key` is missing.
    pub fn get_all_in_range(&self, min_key: &K, max_key: &K) -> Vec<V>
    where
        V: Clone,
    {
        // find subtree (Python: `bisect.bisect`):
        let pos: usize = self.keys.partition_point(|separator| separator <= min_key);

        // delegate to subtree:
        self.children[pos].get_all_in_range(min_key, max_key)
    }

    /// See [`Node::consistency_check`].
    ///
    /// Checks this node and the borders between the subtrees of its children, then the subtree of each child. That is
    /// enough: in a valid subtree the keys ascend from its leftmost to its rightmost leaf, its leaves lie at one depth,
    /// and its leaves are linked to each other. So this node only needs to compare the first and the last key of each
    /// subtree with its separators, the heights of the subtrees, and the one link where two neighbouring subtrees meet.
    /// A node is walked over at most once per level above it, and in total the check takes time about linear in the
    /// size of the tree.
    ///
    /// # Panics
    ///
    /// See [`Node::consistency_check`].
    pub fn consistency_check(&self)
    where
        K: fmt::Debug,
    {
        // the structure of the node: one more child than keys, each child only once:
        assert!(
            self.keys.len() + 1 == self.children.len(),
            "an inner node has to contain one more child than keys"
        );
        let distinct_children: HashSet<*const ()> =
            self.children.iter().map(Node::address).collect();
        assert!(
            distinct_children.len() == self.children.len(),
            "an inner node has to point to each child only once"
        );

        // at most `capacity` keys, in strictly ascending order (Inv4):
        assert!(
            self.keys.len() <= self.capacity,
            "Inv4: the inner node {:?} holds {} keys, more than its capacity {}",
            self.keys,
            self.keys.len(),
            self.capacity
        );
        assert!(
            self.keys.windows(2).all(|pair| pair[0] < pair[1]),
            "Inv4: the keys of the inner node {:?} are not sorted in ascending order without duplicates",
            self.keys
        );

        // each child is at least half full, as it is not the root (Inv2):
        for child in &self.children {
            assert!(
                child.is_at_least_half_full(),
                "Inv2: {}, less than half, although it is not the root",
                fill_of(child)
            );
        }

        // the subtree of each child holds only keys between the separators left and right of its pointer (Inv1);
        // the first and the last child have no separator on one side. The keys of a valid subtree ascend from its
        // leftmost to its rightmost leaf, so the first key of the one and the last key of the other suffice:
        for (i, child) in self.children.iter().enumerate() {
            let first: Rc<RefCell<Leaf<K, V>>> = leftmost_leaf(child);
            let last: Rc<RefCell<Leaf<K, V>>> = rightmost_leaf(child);
            if i > 0
                && let Some(first_key) = first.borrow().keys.first()
            {
                assert!(
                    first_key >= &self.keys[i - 1],
                    "Inv1: key {:?} is less than the separator {:?} left of the pointer that leads to its leaf",
                    first_key,
                    self.keys[i - 1]
                );
            }
            if i < self.keys.len()
                && let Some(last_key) = last.borrow().keys.last()
            {
                assert!(
                    last_key < &self.keys[i],
                    "Inv1: key {:?} is not less than the separator {:?} right of the pointer that leads to its leaf",
                    last_key,
                    self.keys[i]
                );
            }
        }

        // the subtrees of all children are equally high (Inv3); in a valid subtree all leaves lie at one depth,
        // so all leaves below this node then lie at the same depth:
        let heights: Vec<usize> = self.children.iter().map(height).collect();
        let distinct_heights: HashSet<usize> = heights.iter().copied().collect();
        assert!(
            distinct_heights.len() == 1,
            "Inv3: the subtrees below the inner node {:?} have different heights {:?}, so its leaves lie at different depths",
            self.keys,
            heights
        );

        // where two neighbouring subtrees meet, the rightmost leaf of the left one and the leftmost leaf of the
        // right one are linked to each other, in both directions (Inv5):
        for pair in self.children.windows(2) {
            let left_leaf: Rc<RefCell<Leaf<K, V>>> = rightmost_leaf(&pair[0]);
            let right_leaf: Rc<RefCell<Leaf<K, V>>> = leftmost_leaf(&pair[1]);
            assert!(
                links_to(&left_leaf.borrow().next, &right_leaf)
                    && links_to(&right_leaf.borrow().previous, &left_leaf),
                "Inv5: the neighbouring leaves {:?} and {:?} are not linked to each other in both directions",
                left_leaf.borrow().keys,
                right_leaf.borrow().keys
            );
        }

        // the same inside the subtree of each child:
        for child in &self.children {
            child.consistency_check();
        }
    }
}

/// Leaf node of a B+-tree (Python: `BPlusTree.Leaf`). Leaf nodes have keys and values, and links to their neighbours
/// in the chain of leaves.
///
/// The links do not own the neighbours: a leaf lives as long as a parent, or another `Rc`, holds it. A link whose
/// leaf has been freed leads nowhere (Python keeps a leaf alive as long as a link points to it).
pub struct Leaf<K, V> {
    /// The unique id of the node, used in the DOT text.
    pub id: usize,
    /// The maximum number of keys that can be stored in this node.
    pub capacity: usize,
    /// The keys of the leaf, in ascending order.
    pub keys: Vec<K>,
    /// The values of the leaf, one per key.
    pub values: Vec<V>,
    /// The link to the left neighbour, for sequential scans in both directions (ISAM).
    pub previous: Option<Weak<RefCell<Leaf<K, V>>>>,
    /// The link to the right neighbour, for sequential scans in both directions (ISAM).
    pub next: Option<Weak<RefCell<Leaf<K, V>>>>,
}

impl<K, V> Leaf<K, V> {
    /// Returns a new leaf with the capacity `capacity` (the maximum number of keys that can be stored in this node),
    /// the keys `keys` and the values `values`, without links to neighbours. An empty leaf gets empty vectors (Python:
    /// the default `None`).
    ///
    /// # Panics
    ///
    /// If both `keys` and `values` are non-empty and differ in length or exceed the capacity.
    pub fn new(capacity: usize, keys: Vec<K>, values: Vec<V>) -> Leaf<K, V> {
        let id: usize = next_node_id();
        if !keys.is_empty() && !values.is_empty() {
            assert!(
                keys.len() == values.len(),
                "keys and values need to have same length"
            );
            assert!(
                keys.len() <= capacity,
                "number of leaf entries exceeds max capacity"
            );
        }

        Leaf {
            id,
            capacity,
            keys,
            values,
            // links for ISAM: sequential scanning on leaves in both directions:
            previous: None,
            next: None,
        }
    }

    /// Returns whether `leaf` is this leaf (Python: `leaf is self`).
    fn is_same_as(&self, leaf: &Rc<RefCell<Leaf<K, V>>>) -> bool {
        std::ptr::eq(leaf.as_ptr(), self)
    }

    /// Returns whether `link` leads to this leaf (Python: `link == self`); a link to a freed leaf leads nowhere.
    fn is_target_of(&self, link: &Option<Weak<RefCell<Leaf<K, V>>>>) -> bool {
        linked_leaf(link).is_some_and(|leaf| self.is_same_as(&leaf))
    }

    /// Returns true if the node is full, otherwise false.
    pub fn is_full(&self) -> bool {
        self.keys.len() == self.capacity
    }

    /// See [`Node::is_at_least_half_full`].
    ///
    /// Counts the entries: a leaf with capacity c needs at least c / 2 of them, rounded up.
    pub fn is_at_least_half_full(&self) -> bool {
        self.keys.len() >= self.capacity.div_ceil(2)
    }

    /// Returns the number of keys mapped by this leaf, i.e., the number of keys in the leaf.
    pub fn size(&self) -> usize {
        self.keys.len()
    }

    /// See [`Node::dot`].
    ///
    /// Draws a row of `capacity` keys above a row of their values, and an edge to the right neighbour; a link to a
    /// freed leaf gets no edge.
    pub fn dot(&self, mut s: String) -> String
    where
        K: fmt::Display,
        V: fmt::Display,
    {
        s += &format!("\t{} [label=<\n", self.id);
        s += "\t\t<TABLE BORDER=\"0\" CELLBORDER=\"1\" CELLSPACING=\"0\" CELLPADDING=\"4\">\n";
        let mut dot_keys: String = String::new();
        let mut dot_values: String = String::new();
        for i in 0..self.capacity {
            dot_keys += &format!(
                "<TD BGCOLOR=\"lightgreen\" WIDTH=\"20\">{}</TD>",
                text_at(&self.keys, i)
            );
            dot_values += &format!(
                "<TD BGCOLOR=\"silver\" WIDTH=\"20\">{}</TD>",
                text_at(&self.values, i)
            );
        }
        s += &format!("\t\t\t<TR>\"{dot_keys}</TR>\n");
        s += &format!("\t\t\t<TR>\"{dot_values}</TR>\n");
        s += "\t\t</TABLE>\n";
        s += "\t>, shape=plaintext, margin=0];\n";
        // draw links between leaves
        if let Some(next) = linked_leaf(&self.next) {
            s += &format!(
                "\t{} -> {} [dir=both, arrowsize=0.5, constraint=false];\n",
                self.id,
                next.borrow().id
            );
        }
        s
    }

    /// Shows the content of the leaf: prints its keys, then its values.
    pub fn show(&self)
    where
        K: fmt::Debug,
        V: fmt::Debug,
    {
        println!("{:?}", self.keys);
        println!("{:?}", self.values);
    }
}

impl<K: Ord + Clone, V> Leaf<K, V> {
    /// See [`Node::split`].
    ///
    /// Splits the keys and values of this leaf into two new leaves and links them into the chain of leaves in place of
    /// this leaf; the neighbours that are alive link to the new leaves.
    ///
    /// # Panics
    ///
    /// If the leaf has no key (Python: `IndexError`), has fewer values than keys, or is linked to itself.
    pub fn split(&mut self) -> SplitHappens<K, V> {
        // find middle (aka pivot) element:
        let mid: usize = self.keys.len() / 2;

        // move the keys and values into two new Leaf instances,
        // note: this is in spirit similar to what happens in a partitioning step in quicksort:
        let right_keys: Vec<K> = self.keys.split_off(mid);
        let right_values: Vec<V> = self.values.split_off(mid);
        let pivot: K = right_keys[0].clone();
        let left_leaf: Rc<RefCell<Leaf<K, V>>> = Rc::new(RefCell::new(Leaf::new(
            self.capacity,
            mem::take(&mut self.keys),
            mem::take(&mut self.values),
        )));
        let right_leaf: Rc<RefCell<Leaf<K, V>>> = Rc::new(RefCell::new(Leaf::new(
            self.capacity,
            right_keys,
            right_values,
        )));

        // redirect leaf pointers for sequential scanning:
        // is there a leaf to the left of self?: update its next pointer:
        if let Some(previous) = linked_leaf(&self.previous) {
            previous.borrow_mut().next = Some(Rc::downgrade(&left_leaf));
        }

        // new left node points to the previous leaf:
        left_leaf.borrow_mut().previous = self.previous.clone();
        // new left node points to the right node (just created by the split):
        left_leaf.borrow_mut().next = Some(Rc::downgrade(&right_leaf));

        // new right node points to the new left node (just created by the split):
        right_leaf.borrow_mut().previous = Some(Rc::downgrade(&left_leaf));
        // new right node points to the next leaf:
        right_leaf.borrow_mut().next = self.next.clone();

        // is there a leaf to the right of self?: update its previous pointer:
        if let Some(next) = linked_leaf(&self.next) {
            next.borrow_mut().previous = Some(Rc::downgrade(&right_leaf));
        }

        // return the two new leaves and the pivot key separating them; unlike in Inner::split, the pivot stays in
        // the right leaf as its least key:
        SplitHappens {
            left_node: Node::Leaf(left_leaf),
            right_node: Node::Leaf(right_leaf),
            pivot,
        }
    }

    /// See [`Node::put`].
    ///
    /// A full leaf first inserts the pair, which makes it overflow temporarily with one key more than its capacity,
    /// and then splits.
    ///
    /// # Panics
    ///
    /// If the leaf holds more keys than its capacity, or fewer values than keys.
    pub fn put(&mut self, key: K, value: V) -> PutInfo<K, V> {
        // find the position to insert the key (Python: `bisect.bisect_left`):
        let pos: usize = self.keys.partition_point(|stored| stored < &key);

        // does the key already exist in the leaf?
        if pos != self.keys.len() && self.keys[pos] == key {
            // update: replace value of already existing key
            self.values[pos] = value;

            return PutInfo::NoSplit;
        }

        if !self.is_full() {
            // leaf was not full _before_ inserting the new key-value pair:
            assert!(self.keys.len() < self.capacity);
            self.keys.insert(pos, key);
            self.values.insert(pos, value);

            return PutInfo::NoSplit;
        }

        // the leaf is full:
        assert!(self.keys.len() == self.capacity);

        // maximum capacity reached (before inserting!): split the leaf
        // variant implemented: first insert allowing for overflow, then split
        // (1.) insert key-value pair at correct position:
        self.keys.insert(pos, key);
        self.values.insert(pos, value);

        // the leaf overflows temporarily: it holds one key more than allowed:
        assert!(self.keys.len() == self.capacity + 1);

        // (2.) split the leaf into two new leaves, which take its place in the chain of leaves, and return the
        // split information up the call stack:
        PutInfo::SplitHappens(self.split())
    }

    /// See [`Node::get`].
    ///
    /// # Errors
    ///
    /// See [`Node::get`].
    pub fn get(&self, key: &K) -> Result<V, StoreError>
    where
        K: fmt::Display,
        V: Clone,
    {
        // perform binary search to find the position of the key (Python: `bisect.bisect_left`):
        let pos: usize = self.keys.partition_point(|stored| stored < key);

        // check if that key is contained in the keys list:
        if pos != self.keys.len() && &self.keys[pos] == key {
            Ok(self.values[pos].clone())
        } else {
            Err(StoreError::IndexKeyNotFound(key.to_string()))
        }
    }

    /// Scans the leaf from the position `start_pos` on and adds a copy of the value of each key that is less than or
    /// equal to `max_key` to `result` (Python: `_scan_leaf`, whose `start_pos` defaults to 0).
    ///
    /// Returns true if we need to scan the next leaf as well, otherwise false.
    fn scan_leaf(&self, max_key: &K, result: &mut Vec<V>, start_pos: usize) -> bool
    where
        V: Clone,
    {
        for (key, value) in self.keys[start_pos..].iter().zip(&self.values[start_pos..]) {
            // inclusive `max_key`:
            if key > max_key {
                return false;
            }
            result.push(value.clone());
        }

        true
    }

    /// See [`Node::get_all_in_range`].
    ///
    /// Implements ISAM-like sequential scanning: scans this leaf from the first key at or above `min_key` on, and then
    /// the next leaves, until a key exceeds `max_key` or the chain ends. A link to a freed leaf ends the chain.
    pub fn get_all_in_range(&self, min_key: &K, max_key: &K) -> Vec<V>
    where
        V: Clone,
    {
        let mut result: Vec<V> = Vec::new();
        let pos: usize = self.keys.partition_point(|stored| stored < min_key);

        // scan this leaf and check whether we have to continue scanning with next leaf:
        let mut continue_scan: bool = self.scan_leaf(max_key, &mut result, pos);
        let mut next_leaf: Option<Rc<RefCell<Leaf<K, V>>>> = linked_leaf(&self.next);

        // keep on scanning the next leaf until we reach the end of the range:
        while continue_scan && let Some(leaf) = next_leaf {
            // scan next_leaf:
            continue_scan = leaf.borrow().scan_leaf(max_key, &mut result, 0);
            // update next leaf:
            next_leaf = linked_leaf(&leaf.borrow().next);
        }

        result
    }

    /// See [`Node::consistency_check`].
    ///
    /// A leaf on its own is a tree of one node, its root, so Inv2 does not apply to it; its parent checks it. The links
    /// point to leaves only, so Python's checks that a neighbour is a leaf are not needed.
    ///
    /// # Panics
    ///
    /// See [`Node::consistency_check`].
    pub fn consistency_check(&self)
    where
        K: fmt::Debug,
    {
        assert!(
            self.keys.len() == self.values.len(),
            "keys and values need to have same length"
        );
        assert!(
            self.keys.len() <= self.capacity,
            "Inv4: the leaf {:?} holds {} entries, more than its capacity {}",
            self.keys,
            self.keys.len(),
            self.capacity
        );
        assert!(
            self.keys.is_sorted(),
            "Inv4: the keys of the leaf {:?} are not sorted in ascending order",
            self.keys
        );
        let distinct_keys: BTreeSet<&K> = self.keys.iter().collect();
        assert!(
            distinct_keys.len() == self.keys.len(),
            "Inv4: the leaf {:?} holds a key twice",
            self.keys
        );

        // check ISAM links:
        // check pointer to left sibling:
        if self.previous.is_some() {
            let previous: Option<Rc<RefCell<Leaf<K, V>>>> = linked_leaf(&self.previous);
            assert!(
                previous
                    .as_ref()
                    .is_some_and(|previous| self.is_target_of(&previous.borrow().next)),
                "Inv5: the left neighbour of the leaf {:?} does not link back to it",
                self.keys
            );
            assert!(
                !previous.is_some_and(|previous| self.is_same_as(&previous)),
                "Inv5: the leaf {:?} is its own left neighbour",
                self.keys
            );
        }

        // check pointer to right sibling:
        if self.next.is_some() {
            let next: Option<Rc<RefCell<Leaf<K, V>>>> = linked_leaf(&self.next);
            assert!(
                next.as_ref()
                    .is_some_and(|next| self.is_target_of(&next.borrow().previous)),
                "Inv5: the right neighbour of the leaf {:?} does not link back to it",
                self.keys
            );
            assert!(
                !next.is_some_and(|next| self.is_same_as(&next)),
                "Inv5: the leaf {:?} is its own right neighbour",
                self.keys
            );
        }
    }
}

/// A leaf node that does not store values but counts the number of put-calls (Python: `BPlusTree.CountingLeaf`).
pub struct CountingLeaf {
    /// The unique id of the node, used in the DOT text.
    pub id: usize,
    /// The capacity of the node, always 0.
    pub capacity: usize,
    /// The number of put calls counted so far.
    pub put_calls: usize,
}

impl Default for CountingLeaf {
    /// Returns a new counting leaf, see [`CountingLeaf::new`].
    fn default() -> Self {
        CountingLeaf::new()
    }
}

impl CountingLeaf {
    /// Returns a new counting leaf with capacity 0 and a put-call counter set to zero.
    pub fn new() -> CountingLeaf {
        CountingLeaf {
            id: next_node_id(),
            capacity: 0,
            put_calls: 0,
        }
    }

    /// See [`Node::put`].
    ///
    /// Does not store the value; only increments the counter of put calls. Returns [`PutInfo::NoSplit`] (Python:
    /// `None`, which its callers treat as no split).
    pub fn put<K, V>(&mut self, _key: K, _value: V) -> PutInfo<K, V> {
        self.put_calls += 1;
        PutInfo::NoSplit
    }

    /// Counting leaves are never split: always panics (Python: `NotImplementedError`).
    ///
    /// # Panics
    ///
    /// Always.
    pub fn split<K, V>(&self) -> SplitHappens<K, V> {
        panic!("a counting leaf does not support split")
    }

    /// See [`Node::get`].
    ///
    /// Not supported for counting leaves: always panics (Python: `NotImplementedError`).
    ///
    /// # Errors
    ///
    /// None: it panics instead.
    ///
    /// # Panics
    ///
    /// Always.
    pub fn get<K, V>(&self, _key: &K) -> Result<V, StoreError> {
        panic!("a counting leaf does not support get")
    }

    /// See [`Node::get_all_in_range`].
    ///
    /// Not supported for counting leaves: always panics (Python: `NotImplementedError`).
    ///
    /// # Panics
    ///
    /// Always.
    pub fn get_all_in_range<K, V>(&self, _min_key: &K, _max_key: &K) -> Vec<V> {
        panic!("a counting leaf does not support get_all_in_range")
    }

    /// Not supported for counting leaves: always panics (Python: `NotImplementedError`).
    ///
    /// # Panics
    ///
    /// Always.
    pub fn is_full(&self) -> bool {
        panic!("a counting leaf does not support is_full")
    }

    /// Not supported for counting leaves: always panics (Python: `NotImplementedError`).
    ///
    /// # Panics
    ///
    /// Always.
    pub fn is_at_least_half_full(&self) -> bool {
        panic!("a counting leaf does not support is_at_least_half_full")
    }

    /// See [`Node::size`].
    ///
    /// Returns the number of put calls counted so far.
    pub fn size(&self) -> usize {
        self.put_calls
    }

    /// See [`Node::dot`].
    ///
    /// Draws the number of put calls in a cell whose height grows with it.
    pub fn dot(&self, mut s: String) -> String {
        s += &format!("\t{} [label=<\n", self.id);
        s += "\t\t<TABLE BORDER=\"0\" CELLBORDER=\"1\" CELLSPACING=\"0\" CELLPADDING=\"4\">\n";
        let mut dot_keys: String = String::new();
        let mut dot_values: String = String::new();
        dot_keys += "<TD BGCOLOR=\"lightgreen\" WIDTH=\"20\">count</TD>";
        // TODO: overfitting the data, need max over all leaves here
        // (Python: `min(max(15, self.put_calls // 100), 200)`):
        let height: usize = (self.put_calls / 100).clamp(15, 200);
        dot_values += &format!(
            "<TD BGCOLOR=\"silver\" WIDTH=\"20\" HEIGHT=\"{height}\">{}</TD>",
            self.put_calls
        );
        s += &format!("\t\t\t<TR>\"{dot_keys}</TR>\n");
        s += &format!("\t\t\t<TR>\"{dot_values}</TR>\n");
        s += "\t\t</TABLE>\n";
        s += "\t>, shape=plaintext, margin=0];\n";
        s
    }

    /// Not supported for counting leaves: always panics (Python: `NotImplementedError`).
    ///
    /// # Panics
    ///
    /// Always.
    pub fn consistency_check(&self) {
        panic!("a counting leaf does not support consistency_check")
    }

    /// See [`Node::show`].
    ///
    /// Prints the number of put calls counted so far.
    pub fn show(&self) {
        println!("{}", self.put_calls);
    }
}

/// A simple, educational B+-tree implementation with support for inserts, splits, as well as point, and range
/// queries (Python: `BPlusTree`, which implements the interface `AbstractBTree` of
/// `system/interfaces/indexing/Index.py`). Deletes and merges are not supported.
///
/// Note that this outside struct is simply a wrapper around the actual tree, which is held as a reference. So this is
/// a Decorator Design Pattern. The only purpose of the outside wrapper is to keep track of basic capacity parameters
/// AND handle the root node in case of a split.
///
/// A key type implements `Ord` (Python: the protocol `_OrderedKey`, whose keys compare with `<`, `>` and `>=`): the
/// tree sorts its keys, finds them by binary search and compares them. Keys are `Clone`, as the pivot of a leaf split
/// stays in the right leaf and also moves up into the parent.
pub struct BPlusTree<K, V> {
    /// The maximum number of keys that can be stored in an inner node.
    pub inner_capacity: usize,
    /// The maximum number of keys that can be stored in a leaf node.
    pub leaf_capacity: usize,
    /// The root of the tree, a leaf until the first split.
    pub root: Node<K, V>,
}

impl<K, V> Default for BPlusTree<K, V> {
    /// Returns an empty tree with inner capacity 3 and leaf capacity 4 (Python: the default arguments of
    /// `BPlusTree()`).
    fn default() -> Self {
        BPlusTree::new(3, 4)
    }
}

impl<K, V> fmt::Display for BPlusTree<K, V> {
    /// Writes a short representation of the tree showing its inner and leaf node capacities (Python: `__str__`).
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(
            f,
            "BPlusTree(inner_capacity={}, leaf_capacity={})",
            self.inner_capacity, self.leaf_capacity
        )
    }
}

impl<K, V> BPlusTree<K, V> {
    /// Returns an empty B+-tree whose inner nodes hold up to `inner_capacity` keys and whose leaves hold up to
    /// `leaf_capacity` keys; its root is an empty leaf.
    pub fn new(inner_capacity: usize, leaf_capacity: usize) -> BPlusTree<K, V> {
        BPlusTree {
            inner_capacity,
            leaf_capacity,
            root: Node::from(Leaf::new(leaf_capacity, Vec::new(), Vec::new())),
        }
    }

    /// Returns the number of keys mapped by this index.
    pub fn size(&self) -> usize {
        self.root.size()
    }
}

impl<K: Ord + Clone, V> BPlusTree<K, V> {
    /// Adds (puts) a new key->value mapping into the tree; an existing key gets the new value. Takes ownership of the
    /// value instead of copying it (Python: `copy.copy`). If the root split, a new inner node holding the two halves
    /// and the separating pivot becomes the root.
    ///
    /// # Panics
    ///
    /// See [`Node::put`].
    pub fn put(&mut self, key: K, value: V) {
        let put_info: PutInfo<K, V> = self.root.put(key, value);

        // the root split (at first a single leaf): a new inner node above the two halves becomes the root:
        if let PutInfo::SplitHappens(split_happens) = put_info {
            self.root = Node::from(Inner::new(
                self.inner_capacity,
                vec![split_happens.pivot],
                vec![split_happens.left_node, split_happens.right_node],
            ));
        }
    }

    /// Returns a copy of the value of `key`; this simple B+-tree maps a key to one value (Python: an iterator over
    /// the values, see `PointQueryMixIn.get`).
    ///
    /// # Errors
    ///
    /// See [`Node::get`].
    ///
    /// # Panics
    ///
    /// See [`Node::get`].
    pub fn get(&self, key: &K) -> Result<V, StoreError>
    where
        K: fmt::Display,
        V: Clone,
    {
        // TODO: our b-tree currently does not support multiple values for the same key
        self.root.get(key)
    }

    /// See [`Node::get_all_in_range`].
    ///
    /// # Panics
    ///
    /// See [`Node::get_all_in_range`].
    pub fn get_all_in_range(&self, min_key: &K, max_key: &K) -> Vec<V>
    where
        V: Clone,
    {
        self.root.get_all_in_range(min_key, max_key)
    }

    /// Bulkloads the given key->value mappings `input_data` into the index: puts each pair (Python: `Index.bulkload`,
    /// which this simple B+-tree does not override).
    ///
    /// # Panics
    ///
    /// See [`Node::put`].
    pub fn bulkload(&mut self, input_data: impl IntoIterator<Item = (K, V)>) {
        for (key, value) in input_data {
            self.put(key, value);
        }
    }

    /// Checks that the tree is a valid B+-tree, i.e. that the five invariants of lecture 06a hold (slide "B-Tree
    /// Invariants and Rules").
    ///
    /// See [`Node::consistency_check`], applied to the root. In addition: the pointers reach every node exactly once
    /// from the root, every node has the capacity of the tree (`inner_capacity` or `leaf_capacity`), and the chain of
    /// leaves begins at the tree's first leaf and ends at its last (Inv5): the first has no link to a left neighbour,
    /// the last none to a right neighbour. The root always exists, so Python's check that it is not `None` is not
    /// needed.
    ///
    /// # Panics
    ///
    /// As described in [`Node::consistency_check`], and for a tree with counting leaves (see
    /// [`BPlusTree::convert_to_counting_leaf_tree`]), with the message "the consistency check does not support trees
    /// with counting leaves" (Python: `NotImplementedError`).
    pub fn consistency_check(&self)
    where
        K: fmt::Debug,
    {
        // every node is reached exactly once and has the capacity of the tree; without the first, the checks below
        // could run forever, and without the second, a node of another size could seem half full:
        for node in nodes_reached_once(&self.root) {
            if let Node::Inner(inner) = &node {
                let inner = inner.borrow();
                assert!(
                    inner.capacity == self.inner_capacity,
                    "the inner node {:?} has capacity {}, the tree's inner nodes {}",
                    inner.keys,
                    inner.capacity,
                    self.inner_capacity
                );
            } else if let Node::Leaf(leaf) = &node {
                let leaf = leaf.borrow();
                assert!(
                    leaf.capacity == self.leaf_capacity,
                    "the leaf {:?} has capacity {}, the tree's leaves {}",
                    leaf.keys,
                    leaf.capacity,
                    self.leaf_capacity
                );
            }
        }

        self.root.consistency_check();

        // the chain of leaves begins at the first leaf and ends at the last one (Inv5):
        let first: Rc<RefCell<Leaf<K, V>>> = leftmost_leaf(&self.root);
        let last: Rc<RefCell<Leaf<K, V>>> = rightmost_leaf(&self.root);
        assert!(
            first.borrow().previous.is_none(),
            "Inv5: the first leaf {:?} has a left neighbour",
            first.borrow().keys
        );
        assert!(
            last.borrow().next.is_none(),
            "Inv5: the last leaf {:?} has a right neighbour",
            last.borrow().keys
        );
    }

    /// Shows the tree: prints its description in the DOT format of graphviz (Python: draws it with graphviz in the
    /// notebook).
    pub fn show(&self)
    where
        K: fmt::Display,
        V: fmt::Display,
    {
        let mut s: String =
            String::from("digraph BTree {\n\tgraph [nodesep=0.4];\n\tnode [shape=record];\n\n");
        s = self.root.dot(s);
        s += "\n}";
        println!("{s}");
    }

    /// Returns all inner nodes of the last level of the subtree of the inner node `node`, from left to right (Python:
    /// `_get_lastlevel_inner_nodes`, which returns a set).
    ///
    /// # Panics
    ///
    /// If a level of the subtree mixes inner nodes with leaves (Python: `AttributeError`).
    fn get_lastlevel_inner_nodes(
        &self,
        node: &Rc<RefCell<Inner<K, V>>>,
    ) -> Vec<Rc<RefCell<Inner<K, V>>>> {
        let inner: std::cell::Ref<'_, Inner<K, V>> = node.borrow();
        // last inner before leaf level? its children are leaves, or counting leaves of an earlier conversion:
        if !matches!(inner.children[0], Node::Inner(_)) {
            return vec![Rc::clone(node)];
        }
        // more inner nodes; as all leaves lie at the same depth (Inv3), all children are inner nodes, too:
        let mut inner_nodes: Vec<Rc<RefCell<Inner<K, V>>>> = Vec::new();
        for child in &inner.children {
            let Node::Inner(child) = child else {
                panic!("the leaves of the tree lie at different depths");
            };
            inner_nodes.extend(self.get_lastlevel_inner_nodes(child));
        }
        inner_nodes
    }

    /// Keeps all inner nodes but replaces all leaves with counting leaves. On a tree whose leaves already count, it
    /// replaces them with new counting leaves, whose counts start at zero.
    ///
    /// # Errors
    ///
    /// [`StoreError::RootNotInner`] if the root is not an inner node (Python: `ValueError`); the tree is unchanged.
    ///
    /// # Panics
    ///
    /// If a level of the tree mixes inner nodes with leaves (Python: `AttributeError`).
    pub fn convert_to_counting_leaf_tree(&mut self) -> Result<(), StoreError> {
        // get all inner nodes before the leaf level:
        let Node::Inner(root) = &self.root else {
            return Err(StoreError::RootNotInner);
        };
        let inner_nodes: Vec<Rc<RefCell<Inner<K, V>>>> = self.get_lastlevel_inner_nodes(root);
        for inner_node in inner_nodes {
            // convert children to counting leaves:
            for child in inner_node.borrow_mut().children.iter_mut() {
                *child = Node::from(CountingLeaf::new());
            }
        }
        Ok(())
    }
}
