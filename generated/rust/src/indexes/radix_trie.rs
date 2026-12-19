// Code generated from system/indexes/radix_trie.py, system/interfaces/indexing/Index.py. DO NOT EDIT.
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

//! Radix trie (prefix tree of fixed depth) index with pluggable key mapping (Python: `system/indexes/radix_trie.py`).

use std::any::Any;
use std::cell::RefCell;
use std::fmt;
use std::rc::{Rc, Weak};

use crate::error::StoreError;
use crate::indexes::utils::Descriptor;

// Python's classes also draw themselves on an `ipycanvas` canvas (`Drawable`, `draw`); the Rust port draws nothing,
// so the drawing is left out.

/// Maps a key to the child (bucket) of an inner node at a given level (Python: the abstract class `KeyMapping`, whose
/// type parameter `Value` the mapping never uses; it is left out here).
pub trait KeyMapping<K> {
    /// Maps the key `key` to a bucket at the level `level` and returns the bucket index, from 0 to the number of
    /// children of an inner node - 1. Python's optional parameter `descriptor`, which no mapping uses and no caller
    /// passes, is left out.
    ///
    /// # Errors
    ///
    /// [`StoreError::NoChildForKey`] if the mapping cannot map the key (Python: an exception such as `ValueError`).
    fn map(&self, key: &K, level: usize) -> Result<usize, StoreError>;
}

/// A simple implementation of a key mapping that maps a key to a bucket based on a prefix. On each level we take one
/// character of the key and map it to a bucket. The mapping never sees the values, so it works for a trie with any
/// value type.
#[derive(Clone, Copy, Debug, Default)]
pub struct PrefixDigitMapping;

impl KeyMapping<String> for PrefixDigitMapping {
    /// See [`KeyMapping::map`].
    ///
    /// The key is a string of decimal digits; returns the digit at position `level` (counted in characters), so the
    /// key must be longer than `level`, and the digit at each inner-node level must be smaller than the number of
    /// children per inner node.
    ///
    /// # Errors
    ///
    /// [`StoreError::NoChildForKey`] with Python's message of `int` if the character at position `level` is no ASCII
    /// digit (Python: `ValueError`; Python's `int` also accepts other decimal digits, e.g. `٣`).
    ///
    /// # Panics
    ///
    /// If the key has at most `level` characters (Python: `AssertionError`).
    fn map(&self, key: &String, level: usize) -> Result<usize, StoreError> {
        assert!(level < key.chars().count());

        // the digit at position `level`, as Python's int() reads a single character:
        let character: char = key
            .chars()
            .nth(level)
            .expect("the key is longer than the level");
        character
            .to_digit(10)
            .map(|digit| digit as usize)
            .ok_or_else(|| {
                StoreError::NoChildForKey(format!(
                    "invalid literal for int() with base 10: '{character}'"
                ))
            })
    }
}

/// A key mapping for keys that are non-negative whole numbers of a fixed width in bits. The bits of a key are cut into
/// `levels` sections of `bits_per_level` bits each; on each level we take one section, the most significant section on
/// level 0, and use its value as the bucket. The mapping never sees the values, so it works for a trie with any value
/// type.
///
/// Example: with 2 bits per level and 3 levels, the key 0b101101 has the sections 10, 11 and 01, so it is mapped to the
/// buckets 2, 3 and 1 on the levels 0, 1 and 2.
///
/// The keys are `u64`, so the width of a key, `bits_per_level * levels`, is at most 64 bits (Python's whole numbers
/// have any width).
#[derive(Clone, Copy, Debug)]
pub struct BitSliceMapping {
    /// The number of bits of a key used on each level; an inner node then has `2 ** bits_per_level` children.
    pub bits_per_level: usize,
    /// The number of levels, i.e. the number of sections a key is cut into.
    pub levels: usize,
}

impl BitSliceMapping {
    /// Creates a mapping for keys of `bits_per_level * levels` bits. `bits_per_level` is the number of bits of a key
    /// used on each level (an inner node then has `2 ** bits_per_level` children); `levels` is the number of levels,
    /// i.e. the number of sections a key is cut into.
    ///
    /// # Panics
    ///
    /// If `bits_per_level` or `levels` is 0 (Python: `AssertionError`), or if a key would have more than 64 bits, the
    /// width of a `u64` (Rust only).
    pub fn new(bits_per_level: usize, levels: usize) -> BitSliceMapping {
        assert!(bits_per_level > 0 && levels > 0);
        // the keys are u64, so a key has at most 64 bits:
        assert!(
            bits_per_level
                .checked_mul(levels)
                .is_some_and(|width| width <= 64),
            "the keys of a BitSliceMapping have at most 64 bits, not {bits_per_level} * {levels}"
        );
        BitSliceMapping {
            bits_per_level,
            levels,
        }
    }
}

impl KeyMapping<u64> for BitSliceMapping {
    /// See [`KeyMapping::map`].
    ///
    /// Returns the value of the section of bits of the key at `level`; the key must fit into
    /// `bits_per_level * levels` bits and `level` must be smaller than `levels`. Never returns an error.
    ///
    /// # Panics
    ///
    /// If `level` is not smaller than `levels`, or if the key needs more bits than the mapping has (Python:
    /// `AssertionError`); also if the bucket does not fit into a `usize`, which can only happen on a machine with
    /// addresses of less than 64 bits.
    fn map(&self, key: &u64, level: usize) -> Result<usize, StoreError> {
        assert!(level < self.levels);
        // the key fits into the width of the mapping; Rust cannot shift a u64 by 64 bits, and every key fits into 64:
        let width: usize = self.bits_per_level * self.levels;
        assert!(width == 64 || *key >> width == 0);

        // move the section of this level to the lowest bits (the sections of the levels after it lie below it) and
        // cut off the sections of the levels before it:
        let sections_below: usize = self.levels - 1 - level;
        let section: u64 = (*key >> (self.bits_per_level * sections_below))
            & (u64::MAX >> (64 - self.bits_per_level));
        Ok(usize::try_from(section).expect("the bucket fits into a usize"))
    }
}

/// Abstract node of a radix trie (Python: the abstract class `RadixTrie.AbstractNode`). A node is itself a valid
/// key-value store: it is either an inner node that routes keys to children by radix, or a leaf node that stores the
/// key-value pairs.
///
/// The parameter `level` of `get` and `put` is the current depth of the node in the trie (0 for the root).
///
/// The trait extends [`Any`], so that a node can be asked for its concrete type (Python: `isinstance`), e.g. for the
/// buffered nodes of the Christmas tree; so a node and its keys and values have no borrowed parts (`'static`). A node
/// has no `delete` and `flush`: Python's raise `NotImplementedError` in every case.
pub trait AbstractNode<K, V>: Any {
    /// Returns the values associated with the key `key`, in the order in which they were put: copies of them, collected
    /// at the call (Python: an iterator over the values).
    ///
    /// # Errors
    ///
    /// [`StoreError::NoChildForKey`] if an inner node on the way down finds no child for the key (Python:
    /// `ValueError`).
    fn get(&self, key: &K, level: usize) -> Result<Vec<V>, StoreError>;

    /// Adds (puts) a new key->value mapping into this node or below it; the node takes ownership of key and value. It
    /// returns no information on the put (Python: `None`; the interface also allows a `PutInfo`).
    ///
    /// # Errors
    ///
    /// [`StoreError::NoChildForKey`] if an inner node on the way down finds no child for the key (Python:
    /// `ValueError`); the pair is not stored then.
    fn put(&mut self, key: K, value: V, level: usize) -> Result<(), StoreError>;

    /// Returns the number of keys mapped by this node and the nodes below it.
    fn size(&self) -> usize;

    /// Returns the text that [`AbstractNode::show`] prints, each line starting with `indent` and ending with a line
    /// break (no Python counterpart: Python's `show` prints the lines directly; a test can compare the text).
    fn show_text(&self, indent: &str) -> String;

    /// Shows the content of this node: prints [`AbstractNode::show_text`]. The `indent` parameter is a prefix
    /// prepended to every printed line for nesting.
    fn show(&self, indent: &str) {
        print!("{}", self.show_text(indent));
    }

    /// Returns this node as an inner node, or `None` for a leaf (Python: `isinstance(node, RadixTrie.InnerNode)`).
    ///
    /// A node that Python derives from `InnerNode`, such as a buffered node of the Christmas tree, holds its inner node
    /// as a part and returns that part. The part's `get`, `put` and `size` see only the children, not what the outer
    /// node adds (e.g. a buffer); Python's `isinstance` gives the node itself, so its own methods apply. Use the part
    /// to walk to the children and to read its fields, and the node itself to get, put and count.
    fn as_inner(&self) -> Option<&InnerNode<K, V>> {
        None
    }

    /// Returns this node as an inner node that the caller can change, or `None` for a leaf; see
    /// [`AbstractNode::as_inner`].
    fn as_inner_mut(&mut self) -> Option<&mut InnerNode<K, V>> {
        None
    }

    /// Returns this node as a leaf, shared as the trie holds it, or `None` for an inner node (Python:
    /// `isinstance(node, RadixTrie.LeafNode)`).
    fn as_leaf(&self) -> Option<&Rc<RefCell<LeafNode<K, V>>>> {
        None
    }
}

/// Inner node of a radix trie (Python: `RadixTrie.InnerNode`). Holds a list of children and routes each key to the
/// matching child by computing its radix (either via the key mapping or via the child descriptors).
///
/// It has no counter of stored pairs (Python's `count` stays 0 on an inner node), as its size is the sum of the sizes
/// of its children.
pub struct InnerNode<K, V> {
    /// The descriptors of the parts of `parent_descriptor`, one per child: used to locate the child of a key when there
    /// is no key mapping (Python also draws them); `None` if the node has no descriptor.
    pub children_descriptors: Option<Vec<Rc<dyn Descriptor<K>>>>,
    /// The descriptor of the region covered by this node, or `None`.
    pub parent_descriptor: Option<Rc<dyn Descriptor<K>>>,
    /// The mapping used to compute the child (radix) for a key; if `None`, the child descriptors locate the child.
    pub key_mapping: Option<Rc<dyn KeyMapping<K>>>,
    /// The children, from left to right.
    pub children: Vec<Box<dyn AbstractNode<K, V>>>,
}

impl<K, V> InnerNode<K, V> {
    /// Creates a new inner node without children.
    ///
    /// `key_mapping` is the mapping used to compute the child (radix) for a key; if `None`, children descriptors are
    /// used to locate the matching child instead. `parent_descriptor` is the descriptor of the region covered by this
    /// node; when given, it is split into per-child descriptors, which locate the child of a key when there is no key
    /// mapping (Python also draws them).
    pub fn new(
        key_mapping: Option<Rc<dyn KeyMapping<K>>>,
        parent_descriptor: Option<Rc<dyn Descriptor<K>>>,
    ) -> InnerNode<K, V> {
        // derive the child descriptors:
        let children_descriptors: Option<Vec<Rc<dyn Descriptor<K>>>> = parent_descriptor
            .as_ref()
            .map(|descriptor| descriptor.split_into_sub_descriptors());
        InnerNode {
            children_descriptors,
            parent_descriptor,
            key_mapping,
            children: Vec::new(),
        }
    }
}

impl<K: fmt::Display, V> InnerNode<K, V> {
    /// Returns the radix (the index of the child, i.e. the position of its child) for the key `key` at the level
    /// `level` (Python: `_get_radix`): the bucket of the key mapping, or, without a key mapping, the first child whose
    /// descriptor contains the key.
    ///
    /// # Errors
    ///
    /// [`StoreError::NoChildForKey`] if the key mapping returns it, if no child descriptor contains the key, or if the
    /// radix names no child of this node, e.g. one that the key mapping computes beyond the last child, or a child
    /// descriptor of a node with fewer children than child descriptors (Python: `ValueError`).
    ///
    /// # Panics
    ///
    /// If the node has neither a key mapping nor child descriptors (Python: `AssertionError`), and where the key
    /// mapping panics (see the `# Panics` of its `map`, e.g. of [`PrefixDigitMapping`] for a key with too few
    /// characters; Python: `AssertionError`).
    pub(crate) fn get_radix(&self, key: &K, level: usize) -> Result<usize, StoreError> {
        let radix: usize = if let Some(key_mapping) = &self.key_mapping {
            // descriptor-free search:
            key_mapping.map(key, level)?
        } else {
            // use descriptors to find the correct child:
            let children_descriptors: &Vec<Rc<dyn Descriptor<K>>> = self
                .children_descriptors
                .as_ref()
                .expect("an inner node without key mapping needs a descriptor");
            // check each child descriptor for containment; the first match wins:
            children_descriptors
                .iter()
                .position(|descriptor| descriptor.contains(key))
                .ok_or_else(|| {
                    StoreError::NoChildForKey(format!(
                        "Key {key} not contained in any child descriptor"
                    ))
                })?
        };

        // a key mapping, or a node with fewer children than child descriptors, may name a child that the node does
        // not have (a negative child, which Python also rejects, cannot be written as a usize):
        if radix >= self.children.len() {
            return Err(StoreError::NoChildForKey(format!(
                "Key {key} names no child: child {radix} of {}",
                self.children.len()
            )));
        }
        Ok(radix)
    }
}

impl<K: fmt::Display + 'static, V: 'static> AbstractNode<K, V> for InnerNode<K, V> {
    /// See [`AbstractNode::get`].
    ///
    /// Computes the radix for the key at this level and delegates the lookup to the matching child at the next level.
    ///
    /// # Panics
    ///
    /// If the node has neither a key mapping nor child descriptors, and where the key mapping panics (see
    /// `get_radix`).
    fn get(&self, key: &K, level: usize) -> Result<Vec<V>, StoreError> {
        let radix: usize = self.get_radix(key, level)?;
        self.children[radix].get(key, level + 1)
    }

    /// See [`AbstractNode::put`].
    ///
    /// Computes the radix for the key at this level and delegates the insertion to the matching child at the next
    /// level.
    ///
    /// # Panics
    ///
    /// See [`AbstractNode::get`] of [`InnerNode`].
    fn put(&mut self, key: K, value: V, level: usize) -> Result<(), StoreError> {
        let radix: usize = self.get_radix(&key, level)?;
        self.children[radix].put(key, value, level + 1)
    }

    /// See [`AbstractNode::size`].
    ///
    /// An inner node stores no pairs itself, so its size is the sum of the sizes of its children.
    fn size(&self) -> usize {
        self.children.iter().map(|child| child.size()).sum()
    }

    /// See [`AbstractNode::show_text`].
    ///
    /// Writes this inner node and the text of every child, indenting each level further by a tab; a child is preceded
    /// by its sub-descriptor if the node has one at its position.
    fn show_text(&self, indent: &str) -> String {
        let mut text: String = format!("{indent}InnerNode {{\n");
        for (index, child) in self.children.iter().enumerate() {
            if let Some(descriptor) = self
                .children_descriptors
                .as_ref()
                .and_then(|descriptors| descriptors.get(index))
            {
                // Python's print puts a space between its two arguments, after the one in "descriptor: ":
                text.push_str(&format!("{indent}\tdescriptor:  {descriptor}\n"));
            }
            text.push_str(&child.show_text(&format!("{indent}\t")));
        }
        text.push_str(&format!("{indent}}}\n"));
        text
    }

    /// See [`AbstractNode::as_inner`]: the node itself.
    fn as_inner(&self) -> Option<&InnerNode<K, V>> {
        Some(self)
    }

    /// See [`AbstractNode::as_inner_mut`]: the node itself.
    fn as_inner_mut(&mut self) -> Option<&mut InnerNode<K, V>> {
        Some(self)
    }
}

/// Leaf node of a radix trie (Python: `RadixTrie.LeafNode`). Stores the key-value pairs and is chained to its left
/// sibling so that all leaves form a sequence for ISAM-style scanning.
///
/// A trie holds a leaf as `Rc<RefCell<LeafNode>>`, which is the type that implements [`AbstractNode`], as the right
/// sibling links to it. The link does not own the sibling: a leaf lives as long as its parent, or another `Rc`, holds
/// it, and a link whose leaf has been freed leads nowhere (Python keeps a leaf alive as long as a link points to it).
pub struct LeafNode<K, V> {
    /// The number of pairs stored in this leaf.
    pub count: usize,
    /// The sub-descriptor of the parent inner node at the position of this leaf, i.e. this leaf's own part of the
    /// parent's region (the name matches [`InnerNode::parent_descriptor`], which is also the region of that node
    /// itself). In a trie without inner node levels the only leaf gets the descriptor of the whole trie; a leaf whose
    /// parent has no sub-descriptor at its position gets `None`. It is the region of the keys in this leaf only if the
    /// trie routes by descriptors; with a key mapping, the mapping alone decides where a key goes. A lookup does not
    /// need it; Python's visualization draws the chain of the leaves through its center.
    pub parent_descriptor: Option<Rc<dyn Descriptor<K>>>,
    /// The stored pairs (key, value), in the order in which they were put; duplicates are kept.
    pub values: Vec<(K, V)>,
    /// The left sibling of this leaf node, `None` for the first leaf. This allows us to put all leaves in a chain, as
    /// in ISAM (Indexed Sequential Access Method, a static index whose leaves are read in sequence).
    pub left_sibling: Option<Weak<RefCell<LeafNode<K, V>>>>,
}

impl<K, V> LeafNode<K, V> {
    /// Create a new leaf node without pairs, with the descriptor `parent_descriptor` (see
    /// [`LeafNode::parent_descriptor`]) and linked to the left sibling `left_sibling`, if given (see
    /// [`LeafNode::left_sibling`]).
    pub fn new(
        parent_descriptor: Option<Rc<dyn Descriptor<K>>>,
        left_sibling: Option<&Rc<RefCell<LeafNode<K, V>>>>,
    ) -> LeafNode<K, V> {
        LeafNode {
            count: 0,
            parent_descriptor,
            values: Vec::new(),
            left_sibling: left_sibling.map(Rc::downgrade),
        }
    }
}

impl<K: PartialEq + fmt::Debug + 'static, V: Clone + fmt::Debug + 'static> AbstractNode<K, V>
    for Rc<RefCell<LeafNode<K, V>>>
{
    /// See [`AbstractNode::get`].
    ///
    /// Scans this leaf and returns the value of every stored pair whose key equals the search key. Never returns an
    /// error.
    fn get(&self, key: &K, _level: usize) -> Result<Vec<V>, StoreError> {
        Ok(self
            .borrow()
            .values
            .iter()
            .filter(|(k, _)| k == key)
            .map(|(_, v)| v.clone())
            .collect())
    }

    /// See [`AbstractNode::put`].
    ///
    /// Appends the (key, value) pair to this leaf and increments its element count; duplicates are kept. Never returns
    /// an error.
    fn put(&mut self, key: K, value: V, _level: usize) -> Result<(), StoreError> {
        let mut leaf = self.borrow_mut();
        leaf.count += 1;
        leaf.values.push((key, value));
        Ok(())
    }

    /// See [`AbstractNode::size`]: the number of pairs stored in this leaf.
    fn size(&self) -> usize {
        self.borrow().count
    }

    /// See [`AbstractNode::show_text`].
    ///
    /// Writes the key/value pairs stored in this leaf, as Rust's `Debug` text (Python: `repr`).
    fn show_text(&self, indent: &str) -> String {
        format!(
            "{indent}LeafNode {{\n{indent}  values: {:?}\n{indent}}},\n",
            self.borrow().values
        )
    }

    /// See [`AbstractNode::as_leaf`]: the leaf itself.
    fn as_leaf(&self) -> Option<&Rc<RefCell<LeafNode<K, V>>>> {
        Some(self)
    }
}

/// A factory that creates the inner nodes of a radix trie (Python: the class `RadixTrie.InnerNodeFactory`, whose
/// subclasses override `new_instance`; its own body is that of [`DefaultInnerNodeFactory`]).
pub trait InnerNodeFactory<K, V> {
    /// Creates and returns a new inner node: an [`InnerNode`], or a node of another kind that holds one (see
    /// [`AbstractNode::as_inner`]).
    ///
    /// `key_mapping` is the key mapping to pass to the new inner node; `new_descriptor` is the descriptor of the region
    /// covered by the new inner node.
    fn new_instance(
        &self,
        key_mapping: Option<Rc<dyn KeyMapping<K>>>,
        new_descriptor: Option<Rc<dyn Descriptor<K>>>,
    ) -> Box<dyn AbstractNode<K, V>>;
}

/// A factory that creates new [`InnerNode`]s (Python: an instance of the class `RadixTrie.InnerNodeFactory`, the
/// default of a trie).
#[derive(Clone, Copy, Debug, Default)]
pub struct DefaultInnerNodeFactory;

impl<K: fmt::Display + 'static, V: 'static> InnerNodeFactory<K, V> for DefaultInnerNodeFactory {
    /// See [`InnerNodeFactory::new_instance`]: returns a new [`InnerNode`].
    fn new_instance(
        &self,
        key_mapping: Option<Rc<dyn KeyMapping<K>>>,
        new_descriptor: Option<Rc<dyn Descriptor<K>>>,
    ) -> Box<dyn AbstractNode<K, V>> {
        Box::new(InnerNode::<K, V>::new(key_mapping, new_descriptor))
    }
}

/// A factory that creates the leaves of a radix trie (Python: the class `RadixTrie.LeafFactory`, whose subclasses
/// override `new_instance`; its own body is that of [`DefaultLeafFactory`]). A factory returns a [`LeafNode`], the only
/// kind of leaf (a Python subclass may return a leaf of a class of its own).
pub trait LeafFactory<K, V> {
    /// Creates and returns a new leaf node, shared as the trie holds it.
    ///
    /// `parent_descriptor` is the descriptor of the region covered by the new leaf; `previous_leaf` is the leaf to the
    /// left of the new leaf, used to chain leaves for ISAM.
    fn new_instance(
        &self,
        parent_descriptor: Option<Rc<dyn Descriptor<K>>>,
        previous_leaf: Option<&Rc<RefCell<LeafNode<K, V>>>>,
    ) -> Rc<RefCell<LeafNode<K, V>>>;
}

/// A factory that creates new [`LeafNode`]s (Python: an instance of the class `RadixTrie.LeafFactory`, the default of a
/// trie).
#[derive(Clone, Copy, Debug, Default)]
pub struct DefaultLeafFactory;

impl<K, V> LeafFactory<K, V> for DefaultLeafFactory {
    /// See [`LeafFactory::new_instance`].
    fn new_instance(
        &self,
        parent_descriptor: Option<Rc<dyn Descriptor<K>>>,
        previous_leaf: Option<&Rc<RefCell<LeafNode<K, V>>>>,
    ) -> Rc<RefCell<LeafNode<K, V>>> {
        Rc::new(RefCell::new(LeafNode::new(
            parent_descriptor,
            previous_leaf,
        )))
    }
}

/// A simple implementation of a radix trie data structure (Python: `RadixTrie`): a trie of fixed depth whose nodes are
/// all built when it is created. Every inner node has `children_per_inner_node` children; the inner nodes on the last
/// inner node level have leaves as children, chained from left to right.
///
/// A key goes down by the key mapping, or, without one, by the descriptors of the regions of the children. The trie
/// has no `delete`, `flush` and `bulkload`: Python's `delete` and `flush` raise `NotImplementedError` in every case,
/// and its `bulkload` comes from the interface `Index`, for which the port has no trait.
pub struct RadixTrie<K, V> {
    /// The mapping used by inner nodes to compute the child (radix) for a key; if `None`, inner nodes use the child
    /// descriptors to locate the matching child instead, which needs a `descriptor`.
    pub key_mapping: Option<Rc<dyn KeyMapping<K>>>,
    /// The fan-out, i.e. the number of children of each inner node.
    pub children_per_inner_node: usize,
    /// The factory used to create inner nodes.
    pub inner_node_factory: Box<dyn InnerNodeFactory<K, V>>,
    /// The factory used to create leaf nodes.
    pub leaf_factory: Box<dyn LeafFactory<K, V>>,
    /// The descriptor of the whole region covered by the trie; without a key mapping, used to locate the child of a key
    /// (Python also draws it).
    pub descriptor: Option<Rc<dyn Descriptor<K>>>,
    /// The number of inner-node levels; 0 means the trie is a single leaf.
    pub number_of_inner_node_levels: usize,
    /// The element count for the entire trie.
    pub count: usize,
    /// The root node: a leaf if the trie has no inner node levels, otherwise an inner node.
    pub root: Box<dyn AbstractNode<K, V>>,
    /// The number of nodes in this trie (inner nodes and leaves).
    pub node_count: usize,
}

impl<K: PartialEq + fmt::Debug + 'static, V: Clone + fmt::Debug + 'static> RadixTrie<K, V> {
    /// Creates a radix trie and eagerly builds its fixed node structure. Rust has no default arguments, so every call
    /// gives all six (Python's defaults: the factories `DefaultInnerNodeFactory` and `DefaultLeafFactory`, no
    /// descriptor and 0 inner node levels).
    ///
    /// `key_mapping` is the mapping used by inner nodes to compute the child (radix) for a key; if `None`, inner nodes
    /// use the child descriptors to locate the matching child instead, which needs a `descriptor`.
    /// `children_per_inner_node` is the fan-out, i.e. the number of children of each inner node.
    /// `inner_node_factory` and `leaf_factory` are the factories used to create inner nodes and leaf nodes.
    /// `descriptor` is the descriptor of the whole region covered by the trie; without a key mapping, it locates the
    /// child of a key. `number_of_inner_node_levels` is the number of inner-node levels; 0 means the trie is a single
    /// leaf.
    ///
    /// # Panics
    ///
    /// If the inner node factory returns a node that is no inner node (see [`AbstractNode::as_inner`]; Python:
    /// `AssertionError` or `AttributeError`).
    pub fn new(
        key_mapping: Option<Rc<dyn KeyMapping<K>>>,
        children_per_inner_node: usize,
        inner_node_factory: Box<dyn InnerNodeFactory<K, V>>,
        leaf_factory: Box<dyn LeafFactory<K, V>>,
        descriptor: Option<Rc<dyn Descriptor<K>>>,
        number_of_inner_node_levels: usize,
    ) -> RadixTrie<K, V> {
        let (root, node_count): (Box<dyn AbstractNode<K, V>>, usize) = Self::build_trie(
            &key_mapping,
            children_per_inner_node,
            inner_node_factory.as_ref(),
            leaf_factory.as_ref(),
            &descriptor,
            number_of_inner_node_levels,
        );
        RadixTrie {
            key_mapping,
            children_per_inner_node,
            inner_node_factory,
            leaf_factory,
            descriptor,
            number_of_inner_node_levels,
            // element count for the entire trie:
            count: 0,
            root,
            node_count,
        }
    }

    /// Builds the trie based on `number_of_inner_node_levels` and the node and leaf factories given, with the other
    /// parameters of [`RadixTrie::new`]. Returns the root and the number of nodes in this trie (Python: `_build_trie`,
    /// which sets the root itself and returns the number).
    ///
    /// The nodes are created level by level, in the same order as in Python. A Rust node owns its children, so a new
    /// node waits in the list of its level until the levels below it are complete; then the levels are attached to
    /// their parents from the bottom up. Python appends each node to its parent at once, as the list and the parent
    /// refer to the same object.
    ///
    /// # Panics
    ///
    /// See [`RadixTrie::new`].
    fn build_trie(
        key_mapping: &Option<Rc<dyn KeyMapping<K>>>,
        children_per_inner_node: usize,
        inner_node_factory: &dyn InnerNodeFactory<K, V>,
        leaf_factory: &dyn LeafFactory<K, V>,
        descriptor: &Option<Rc<dyn Descriptor<K>>>,
        number_of_inner_node_levels: usize,
    ) -> (Box<dyn AbstractNode<K, V>>, usize) {
        let mut node_count: usize = 0;

        if number_of_inner_node_levels == 0 {
            // no inner nodes, simply create a leaf node and return:
            let root: Rc<RefCell<LeafNode<K, V>>> =
                leaf_factory.new_instance(descriptor.clone(), None);
            node_count = 1;
            return (Box::new(root), node_count);
        }

        // post condition: at least one inner node level:

        // the nodes of each level, the root's level first: a helper structure to break up the recursion into a
        // level-wise construction of the trie:
        let mut nodes_to_process: Vec<Vec<Box<dyn AbstractNode<K, V>>>> = Vec::new();

        // get the root node and add it as the only node of level 0:
        let root: Box<dyn AbstractNode<K, V>> =
            inner_node_factory.new_instance(key_mapping.clone(), descriptor.clone());
        node_count += 1;
        nodes_to_process.push(vec![root]);

        // level-wise construction (expansion) of the trie:
        for trie_level in 1..number_of_inner_node_levels {
            let mut new_level: Vec<Box<dyn AbstractNode<K, V>>> = Vec::new();

            // get all nodes from the previous trie_level:
            for node in &nodes_to_process[trie_level - 1] {
                let node: &InnerNode<K, V> = node.as_inner().expect("not an inner node");
                // for each of those nodes, create children inner nodes; each gets the sub-descriptor of its own
                // position, and none if the node has no sub-descriptor at that position (no descriptor at all, or more
                // children than its descriptor has parts):
                for i in 0..children_per_inner_node {
                    let new_inner_node: Box<dyn AbstractNode<K, V>> = inner_node_factory
                        .new_instance(
                            key_mapping.clone(),
                            node.children_descriptors
                                .as_ref()
                                .and_then(|descriptors| descriptors.get(i))
                                .cloned(),
                        );
                    node_count += 1;
                    // add to the list of nodes of the next level; it becomes a child of `node` once its level is
                    // complete:
                    new_level.push(new_inner_node);
                }
            }
            nodes_to_process.push(new_level);
        }

        // get the inner nodes from the last level of the trie and create leaf nodes as their children, chained from
        // left to right; like an inner node, each leaf gets the sub-descriptor of its own position, or none:
        let mut previous_leaf: Option<Rc<RefCell<LeafNode<K, V>>>> = None;
        for node in nodes_to_process
            .last_mut()
            .expect("at least one inner node level")
        {
            let node: &mut InnerNode<K, V> = node.as_inner_mut().expect("not an inner node");
            for i in 0..children_per_inner_node {
                let leaf_descriptor: Option<Rc<dyn Descriptor<K>>> = node
                    .children_descriptors
                    .as_ref()
                    .and_then(|descriptors| descriptors.get(i))
                    .cloned();
                let new_leaf: Rc<RefCell<LeafNode<K, V>>> =
                    leaf_factory.new_instance(leaf_descriptor, previous_leaf.as_ref());
                node.children.push(Box::new(Rc::clone(&new_leaf)));
                node_count += 1;
                previous_leaf = Some(new_leaf);
            }
        }

        // attach the levels to their parents from the bottom up: the nodes of a level are in the order of their
        // parents, so node j of a level is a child of node j / children_per_inner_node of the level above:
        while nodes_to_process.len() > 1 {
            let level: Vec<Box<dyn AbstractNode<K, V>>> =
                nodes_to_process.pop().expect("a level below the root");
            let parents: &mut Vec<Box<dyn AbstractNode<K, V>>> = nodes_to_process
                .last_mut()
                .expect("the level of the parents");
            for (j, node) in level.into_iter().enumerate() {
                parents[j / children_per_inner_node]
                    .as_inner_mut()
                    .expect("not an inner node")
                    .children
                    .push(node);
            }
        }

        // only the level of the root is left:
        let root: Box<dyn AbstractNode<K, V>> = nodes_to_process
            .pop()
            .and_then(|level| level.into_iter().next())
            .expect("the level of the root holds the root");
        (root, node_count)
    }
}

impl<K: 'static, V: 'static> RadixTrie<K, V> {
    /// Returns the total number of nodes (inner nodes and leaves) in the trie.
    pub fn number_of_nodes(&self) -> usize {
        self.node_count
    }

    /// Returns the values associated with the key `key`, in the order in which they were put: copies of them,
    /// collected at the call (Python: an iterator over the values).
    ///
    /// # Errors
    ///
    /// [`StoreError::NoChildForKey`] if an inner node on the way down finds no child for the key, e.g. as the key
    /// mapping or the child descriptors name a child that the node does not have (Python: `ValueError`).
    ///
    /// # Panics
    ///
    /// If an inner node has neither a key mapping nor child descriptors (Python: `AssertionError`), or where the key
    /// mapping panics (see the `# Panics` of its `map`, e.g. of [`PrefixDigitMapping`] for a key with
    /// too few characters; Python: `AssertionError`).
    pub fn get(&self, key: &K) -> Result<Vec<V>, StoreError> {
        self.root.get(key, 0)
    }

    /// Adds (puts) a new key->value mapping into the trie; the trie takes ownership of key and value, and keeps
    /// duplicates. Returns no information on the put (Python: `None`).
    ///
    /// # Errors
    ///
    /// [`StoreError::NoChildForKey`] if an inner node on the way down finds no child for the key (Python:
    /// `ValueError`); the pair is neither stored nor counted then.
    ///
    /// # Panics
    ///
    /// See [`RadixTrie::get`].
    pub fn put(&mut self, key: K, value: V) -> Result<(), StoreError> {
        self.root.put(key, value, 0)?;
        // count the pair only once the root has taken it, so a rejected key is not counted:
        self.count += 1;
        Ok(())
    }

    /// Returns the number of keys mapped by this index.
    pub fn size(&self) -> usize {
        self.count
    }

    /// Shows the content of the index: prints the text of [`fmt::Display`].
    pub fn show(&self) {
        print!("{self}");
    }
}

impl<K: 'static, V: 'static> fmt::Display for RadixTrie<K, V> {
    /// Writes the text that [`RadixTrie::show`] prints: the line `RadixTrie:` and the text of the root, indented by a
    /// tab (Python's `show` prints it; the Python trie has no `__str__`).
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        writeln!(f, "RadixTrie:")?;
        write!(f, "{}", self.root.show_text("\t"))
    }
}
