// Code generated from system/indexes/christmas_tree.py. DO NOT EDIT.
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

//! Christmas tree index: a radix trie augmented with buffer-tree-style node buffers (Python:
//! `system/indexes/christmas_tree.py`).

use std::any::Any;
use std::cell::RefCell;
use std::fmt;
use std::hash::{DefaultHasher, Hash, Hasher};
use std::rc::Rc;

use crate::error::StoreError;
use crate::indexes::radix_trie::{
    AbstractNode, InnerNode, InnerNodeFactory, KeyMapping, LeafFactory, LeafNode, RadixTrie,
};
use crate::indexes::utils::Descriptor;

// Python's nodes also draw themselves on an `ipycanvas` canvas (a red candle for the fill level of a buffer, a crystal
// ball for the filter); the Rust port draws nothing, so the drawing is left out.

/// The number of key-value pairs that the buffer of a buffered inner node holds unless the node is created with
/// another number (Python: the default of the parameter `max_buffer_size`).
pub const DEFAULT_MAX_BUFFER_SIZE: usize = 30;

/// A simple implementation of an inner node in a Christmas tree adding buffer tree-style buffers (Python:
/// `ChristmasTree.BufferedInnerNode`, a subclass of `RadixTrie.InnerNode`, which is the field `inner` here).
pub struct BufferedInnerNode<K, V> {
    /// The inner node that this node extends (Python: the superclass `RadixTrie.InnerNode`): its key mapping, its
    /// descriptors and its children.
    pub inner: InnerNode<K, V>,
    /// The pairs put into this node and not pushed down to its children yet, the oldest first.
    pub buffer: Vec<(K, V)>,
    /// The maximum number of key-value pairs that can be buffered in this node.
    pub max_buffer_size: usize,
}

impl<K, V> BufferedInnerNode<K, V> {
    /// Create a new buffered inner node with the key mapping `key_mapping` and the parent descriptor
    /// `parent_descriptor` (see [`InnerNode::new`]), whose buffer holds up to `max_buffer_size` key-value pairs. Rust
    /// has no default arguments; Python's default of `max_buffer_size` is [`DEFAULT_MAX_BUFFER_SIZE`].
    ///
    /// # Errors
    ///
    /// [`StoreError::InvalidConfiguration`] if `max_buffer_size` is smaller than 1 (Python: `ValueError`).
    pub fn new(
        key_mapping: Option<Rc<dyn KeyMapping<K>>>,
        parent_descriptor: Option<Rc<dyn Descriptor<K>>>,
        max_buffer_size: usize,
    ) -> Result<BufferedInnerNode<K, V>, StoreError> {
        if max_buffer_size < 1 {
            return Err(StoreError::InvalidConfiguration(format!(
                "max_buffer_size must be at least 1, but is {max_buffer_size}"
            )));
        }
        Ok(BufferedInnerNode {
            inner: InnerNode::new(key_mapping, parent_descriptor),
            buffer: Vec::new(),
            max_buffer_size,
        })
    }
}

impl<K: Clone + fmt::Display + 'static, V: Clone + 'static> BufferedInnerNode<K, V> {
    /// Flush the buffer to the children (Python: `_flush_buffer`); `level` is the depth of this node in the trie.
    ///
    /// Each pair leaves the buffer as soon as its child has taken it. If a child rejects a pair, the error reaches the
    /// caller, and that pair stays at the front of the buffer, followed by the pairs not pushed yet: no pair is lost or
    /// stored twice, and every later flush of this node returns the error again for that pair.
    ///
    /// # Errors
    ///
    /// [`StoreError::NoChildForKey`] if this node or a node below it finds no child for a buffered key.
    ///
    /// # Panics
    ///
    /// See [`BufferedInnerNode::flush_all_buffers`].
    fn flush_buffer(&mut self, level: usize) -> Result<(), StoreError> {
        // push down the buffered pairs in the order they were put, the oldest first; a copy of the pair goes down, so
        // that the pair stays in the buffer if the child rejects it:
        while let Some((k, v)) = self.buffer.first().cloned() {
            let radix: usize = self.inner.get_radix(&k, level)?;
            self.inner.children[radix].put(k, v, level + 1)?;

            // the child holds the pair now, so remove it from the buffer:
            self.buffer.remove(0);
        }
        Ok(())
    }

    /// Flush all buffers in this node and its children. `level` is the depth of this node in the trie (0 for the
    /// root); the key mapping routes the buffered keys by it (ignored when the node finds the child of a key by its
    /// child descriptors).
    ///
    /// # Errors
    ///
    /// [`StoreError::NoChildForKey`] if a node finds no child for a buffered key; the buffers flushed before stay
    /// flushed, and the rejected pair stays at the front of its buffer. A buffered node checks the child of a key when
    /// it takes the key, at the level of that put; a flush at another `level`, or a change of the public fields
    /// `buffer` or `inner.children`, can still name a child that the node does not have.
    ///
    /// # Panics
    ///
    /// Where routing a buffered key panics, in this node or in a node below it: if a node has neither a key mapping
    /// nor child descriptors, or if the key mapping panics for the key (see the `# Panics` of its `map`).
    pub fn flush_all_buffers(&mut self, level: usize) -> Result<(), StoreError> {
        // flush this node's buffer at its own depth, then the buffered children one level deeper:
        self.flush_buffer(level)?;
        for c in &mut self.inner.children {
            // TODO: refactor to get rid of the type check, shown here for educational purposes how not to do this ;-)
            if let Some(c) = as_buffered_mut(c.as_mut()) {
                c.flush_all_buffers(level + 1)?;
            }
        }
        Ok(())
    }
}

impl<K: PartialEq + Clone + fmt::Display + 'static, V: Clone + fmt::Display + 'static>
    AbstractNode<K, V> for BufferedInnerNode<K, V>
{
    /// See [`AbstractNode::get`].
    ///
    /// Buffer-tree variant: returns the values returned by the children first and then the matching values from this
    /// node's buffer, so pairs still sitting in the buffer are not missed. A pair below this node was put before every
    /// pair still in its buffer, so the values of a key come back in the order they were put, before and after a
    /// flush.
    ///
    /// # Panics
    ///
    /// See [`AbstractNode::get`] of [`InnerNode`].
    fn get(&self, key: &K, level: usize) -> Result<Vec<V>, StoreError> {
        // delegate get() to the child (which one is done by the inner node):
        let mut values: Vec<V> = self.inner.get(key, level)?;

        // in addition, the values of the pairs in the buffer with the given search key, the newer values last:
        values.extend(
            self.buffer
                .iter()
                .filter(|(k, _)| k == key)
                .map(|(_, v)| v.clone()),
        );
        Ok(values)
    }

    /// See [`AbstractNode::put`].
    ///
    /// Buffer-tree variant: appends the pair to this node's in-memory buffer instead of pushing it down immediately;
    /// when the buffer is full it is first flushed to the children. The child of the key is computed first, so a key
    /// that no child takes (such as a point outside the triangle) is refused before anything is buffered or flushed.
    ///
    /// # Errors
    ///
    /// [`StoreError::NoChildForKey`] if no child takes the key, also if the key mapping names a child that the node
    /// does not have (Python: `ValueError`), or if the flush of the full buffer fails; the pair is not buffered then.
    ///
    /// # Panics
    ///
    /// If the node has neither a key mapping nor child descriptors, or if the key mapping panics for the key (see
    /// [`AbstractNode::get`] of [`InnerNode`]), and where the flush of a full buffer panics (see
    /// [`BufferedInnerNode::flush_all_buffers`]).
    fn put(&mut self, key: K, value: V, level: usize) -> Result<(), StoreError> {
        // find the child of the key before anything is buffered or flushed, so that a key that no child takes fails
        // here:
        self.inner.get_radix(&key, level)?;

        if self.buffer.len() >= self.max_buffer_size {
            // buffer is full, then flush it:
            self.flush_buffer(level)?;
        }

        // append to internal buffer:
        self.buffer.push((key, value));
        Ok(())
    }

    /// See [`AbstractNode::size`].
    ///
    /// Also counts the pairs that wait in this node's buffer.
    fn size(&self) -> usize {
        self.inner.size() + self.buffer.len()
    }

    /// See [`AbstractNode::show_text`].
    ///
    /// In addition to the inner node written by the inner part, writes the key-value pairs currently held in this
    /// node's buffer, one per line.
    fn show_text(&self, indent: &str) -> String {
        let mut text: String = self.inner.show_text(indent);
        text.push_str(&format!("{indent}Buffer:\n"));
        for (k, v) in &self.buffer {
            text.push_str(&format!("{indent}  {k} -> {v}\n"));
        }
        text
    }

    /// See [`AbstractNode::as_inner`]: the inner part, whose methods skip the buffer.
    fn as_inner(&self) -> Option<&InnerNode<K, V>> {
        Some(&self.inner)
    }

    /// See [`AbstractNode::as_inner_mut`]: the inner part, whose methods skip the buffer.
    fn as_inner_mut(&mut self) -> Option<&mut InnerNode<K, V>> {
        Some(&mut self.inner)
    }
}

/// Add a crystal ball to the buffered inner node: a small Bloom filter that answers the lookup of a key that was never
/// put into the node at once (Python: `ChristmasTree.CrystalBallBufferedInnerNode`, a subclass of `BufferedInnerNode`,
/// which is the field `buffered` here).
///
/// The filter hashes the keys with Rust's [`Hash`] (Python: with the method `my_hash`, which only a `Vector` has), so a
/// node takes keys of every type that implements [`Hash`], such as `String`; for a `Vector`, the hash is the value of
/// its `my_hash`.
pub struct CrystalBallBufferedInnerNode<K, V> {
    /// The buffered inner node that this node extends (Python: the superclass `BufferedInnerNode`).
    pub buffered: BufferedInnerNode<K, V>,
    /// The number of bits of the filter.
    pub poor_mans_bloom_filter_size: usize,
    /// The bits of the filter: the bit of a key is set once the node has taken the key.
    pub poor_mans_bloom_filter: Vec<bool>,
}

impl<K, V> CrystalBallBufferedInnerNode<K, V> {
    /// See [`BufferedInnerNode::new`].
    ///
    /// Additionally allocates a small fixed-size "poor man's" bloom filter of 142 bits used to skip lookups for keys
    /// that were provably never inserted into this node.
    ///
    /// # Errors
    ///
    /// See [`BufferedInnerNode::new`].
    pub fn new(
        key_mapping: Option<Rc<dyn KeyMapping<K>>>,
        parent_descriptor: Option<Rc<dyn Descriptor<K>>>,
        max_buffer_size: usize,
    ) -> Result<CrystalBallBufferedInnerNode<K, V>, StoreError> {
        let buffered: BufferedInnerNode<K, V> =
            BufferedInnerNode::new(key_mapping, parent_descriptor, max_buffer_size)?;
        // poor man's bloom- filter:
        // TODO: replace with full-blown implementation
        let poor_mans_bloom_filter_size: usize = 142;
        Ok(CrystalBallBufferedInnerNode {
            buffered,
            poor_mans_bloom_filter_size,
            poor_mans_bloom_filter: vec![false; poor_mans_bloom_filter_size],
        })
    }
}

impl<K: Hash, V> CrystalBallBufferedInnerNode<K, V> {
    /// Returns the position of the filter bit of the key `key`, from 0 to `poor_mans_bloom_filter_size` - 1 (Python:
    /// `_filter_slot`): the hash of the key, by [`Hash`] and the hasher of the standard library, modulo the size of
    /// the filter.
    fn filter_slot(&self, key: &K) -> usize {
        // the bloom filter hashes the key with the hasher of the standard library, as `Vector::my_hash` does:
        let mut hasher: DefaultHasher = DefaultHasher::new();
        key.hash(&mut hasher);
        // the remainder is smaller than the size of the filter, a usize:
        (hasher.finish() % self.poor_mans_bloom_filter_size as u64) as usize
    }

    /// Returns whether the filter bit of the key `key` is set: `false` if the key was never put into this node; `true`
    /// if it may have been put into it (other keys can set the same bit).
    ///
    /// # Panics
    ///
    /// If `poor_mans_bloom_filter_size` is 0 or larger than the filter, which only a change of the fields can cause.
    pub fn might_contain(&self, key: &K) -> bool {
        self.poor_mans_bloom_filter[self.filter_slot(key)]
    }
}

impl<K: Clone + fmt::Display + 'static, V: Clone + 'static> CrystalBallBufferedInnerNode<K, V> {
    /// See [`BufferedInnerNode::flush_all_buffers`] (Python: inherited from `BufferedInnerNode`). The filter keeps its
    /// bits, as the flushed keys stay below this node.
    ///
    /// # Errors
    ///
    /// See [`BufferedInnerNode::flush_all_buffers`].
    ///
    /// # Panics
    ///
    /// See [`BufferedInnerNode::flush_all_buffers`].
    pub fn flush_all_buffers(&mut self, level: usize) -> Result<(), StoreError> {
        self.buffered.flush_all_buffers(level)
    }
}

impl<K: PartialEq + Clone + Hash + fmt::Display + 'static, V: Clone + fmt::Display + 'static>
    AbstractNode<K, V> for CrystalBallBufferedInnerNode<K, V>
{
    /// See [`AbstractNode::get`] of [`BufferedInnerNode`].
    ///
    /// Consults the bloom filter first: if the key's bit is not set the key cannot be present, so no value is returned
    /// without descending; otherwise the buffered-node lookup is delegated to. A key that no child takes (such as a
    /// point outside the triangle) is never put into the node, so the empty answer for an unset bit is right for it as
    /// well; if other keys have set its bit, the lookup goes on to the routing, which returns the error for it.
    ///
    /// # Panics
    ///
    /// See [`AbstractNode::get`] of [`InnerNode`] and `might_contain`.
    fn get(&self, key: &K, level: usize) -> Result<Vec<V>, StoreError> {
        // only a key whose filter bit is set can be in this node or below it:
        if self.might_contain(key) {
            return self.buffered.get(key, level);
        }
        Ok(Vec::new())
    }

    /// See [`AbstractNode::put`] of [`BufferedInnerNode`].
    ///
    /// Additionally records the key in the bloom filter: its bit is computed before and set after the buffered node
    /// has taken the key, so a key that the node rejects sets no bit.
    ///
    /// # Panics
    ///
    /// See [`AbstractNode::put`] of [`BufferedInnerNode`] and `might_contain`.
    fn put(&mut self, key: K, value: V, level: usize) -> Result<(), StoreError> {
        // compute the filter bit of the key first, as Python does:
        let slot: usize = self.filter_slot(&key);
        self.buffered.put(key, value, level)?;

        // the node has taken the key, so set its filter bit:
        self.poor_mans_bloom_filter[slot] = true;
        Ok(())
    }

    /// See [`AbstractNode::size`] of [`BufferedInnerNode`].
    fn size(&self) -> usize {
        self.buffered.size()
    }

    /// See [`AbstractNode::show_text`] of [`BufferedInnerNode`].
    ///
    /// Additionally writes the contents of this node's bloom filter, as Rust's `Debug` text of the bits (`false` and
    /// `true`; Python: `False` and `True`).
    fn show_text(&self, indent: &str) -> String {
        let mut text: String = self.buffered.show_text(indent);
        text.push_str(&format!("{indent}Poor man's bloom filter:\n"));
        text.push_str(&format!("{indent}  {:?}\n", self.poor_mans_bloom_filter));
        text
    }

    /// See [`AbstractNode::as_inner`]: the inner part, whose methods skip the buffer and the filter.
    fn as_inner(&self) -> Option<&InnerNode<K, V>> {
        Some(&self.buffered.inner)
    }

    /// See [`AbstractNode::as_inner_mut`]: the inner part, whose methods skip the buffer and the filter.
    fn as_inner_mut(&mut self) -> Option<&mut InnerNode<K, V>> {
        Some(&mut self.buffered.inner)
    }
}

/// Returns the node `node` as a buffered inner node, or `None` for another kind of node (Python:
/// `isinstance(node, ChristmasTree.BufferedInnerNode)`).
///
/// For a crystal-ball node, which Python derives from `BufferedInnerNode`, it returns the node's part `buffered`: the
/// part's `get` and `put` skip the filter, and its `show_text` leaves the filter out; Python's `isinstance` gives the
/// node itself, so its own methods apply. Use the part for the buffer, its size and the flush, and the node itself
/// (or [`as_crystal_ball`]) to get and put.
pub fn as_buffered<K: 'static, V: 'static>(
    node: &dyn AbstractNode<K, V>,
) -> Option<&BufferedInnerNode<K, V>> {
    // a node is also a value of any type, which can be asked for its concrete type:
    let node: &dyn Any = node;
    node.downcast_ref::<BufferedInnerNode<K, V>>().or_else(|| {
        node.downcast_ref::<CrystalBallBufferedInnerNode<K, V>>()
            .map(|crystal_ball| &crystal_ball.buffered)
    })
}

/// Returns the node `node` as a buffered inner node that the caller can change, or `None` for another kind of node;
/// see [`as_buffered`].
pub fn as_buffered_mut<K: 'static, V: 'static>(
    node: &mut dyn AbstractNode<K, V>,
) -> Option<&mut BufferedInnerNode<K, V>> {
    // a node is also a value of any type, which can be asked for its concrete type:
    let node: &mut dyn Any = node;
    if node.is::<BufferedInnerNode<K, V>>() {
        return node.downcast_mut::<BufferedInnerNode<K, V>>();
    }
    node.downcast_mut::<CrystalBallBufferedInnerNode<K, V>>()
        .map(|crystal_ball| &mut crystal_ball.buffered)
}

/// Returns the node `node` as a crystal-ball node, or `None` for another kind of node (Python:
/// `isinstance(node, ChristmasTree.CrystalBallBufferedInnerNode)`).
pub fn as_crystal_ball<K: 'static, V: 'static>(
    node: &dyn AbstractNode<K, V>,
) -> Option<&CrystalBallBufferedInnerNode<K, V>> {
    // a node is also a value of any type, which can be asked for its concrete type:
    let node: &dyn Any = node;
    node.downcast_ref::<CrystalBallBufferedInnerNode<K, V>>()
}

/// Returns the node `node` as a crystal-ball node that the caller can change, or `None` for another kind of node; see
/// [`as_crystal_ball`].
pub fn as_crystal_ball_mut<K: 'static, V: 'static>(
    node: &mut dyn AbstractNode<K, V>,
) -> Option<&mut CrystalBallBufferedInnerNode<K, V>> {
    // a node is also a value of any type, which can be asked for its concrete type:
    let node: &mut dyn Any = node;
    node.downcast_mut::<CrystalBallBufferedInnerNode<K, V>>()
}

/// The kind of inner nodes that a [`ChristmasTreeInnerNodeFactory`] creates (Python: the configuration strings
/// `"inner"`, `"buffered"` and `"crystalball"`). Another configuration cannot be written, so Python's check of it (an
/// assertion, and a `ValueError` in `new_instance`) is left out.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum NodeConfig {
    /// Plain inner nodes, [`InnerNode`] (Python: `"inner"`, the default).
    #[default]
    Inner,
    /// Buffered inner nodes, [`BufferedInnerNode`] (Python: `"buffered"`).
    Buffered,
    /// Buffered inner nodes with a crystal ball, [`CrystalBallBufferedInnerNode`] (Python: `"crystalball"`).
    CrystalBall,
}

/// A factory for creating the inner nodes of a Christmas tree (Python: `ChristmasTree.InnerNodeFactory`, a subclass of
/// `RadixTrie.InnerNodeFactory`).
///
/// It creates the nodes of every configuration, so the keys and values must meet the needs of all of them, whatever the
/// configuration: keys implement [`Hash`] for the filter of a crystal-ball node (Python: only a crystal-ball node
/// needs `my_hash`, and only when it gets a key), keys and values implement [`Clone`] for the flush of a buffer, which
/// pushes a copy of a pair down, and [`fmt::Display`] for the text of a buffer.
#[derive(Clone, Copy, Debug, Default)]
pub struct ChristmasTreeInnerNodeFactory {
    /// The configuration of the node factory: the kind of the nodes it creates.
    pub config: NodeConfig,
}

impl ChristmasTreeInnerNodeFactory {
    /// Create a new node factory with the configuration `config`.
    pub fn new(config: NodeConfig) -> ChristmasTreeInnerNodeFactory {
        ChristmasTreeInnerNodeFactory { config }
    }
}

impl<K: PartialEq + Clone + Hash + fmt::Display + 'static, V: Clone + fmt::Display + 'static>
    InnerNodeFactory<K, V> for ChristmasTreeInnerNodeFactory
{
    /// See [`InnerNodeFactory::new_instance`]: a new node of the kind that the configuration names; a buffered node
    /// holds up to [`DEFAULT_MAX_BUFFER_SIZE`] pairs in its buffer.
    fn new_instance(
        &self,
        key_mapping: Option<Rc<dyn KeyMapping<K>>>,
        new_descriptor: Option<Rc<dyn Descriptor<K>>>,
    ) -> Box<dyn AbstractNode<K, V>> {
        match self.config {
            NodeConfig::Inner => Box::new(InnerNode::<K, V>::new(key_mapping, new_descriptor)),
            NodeConfig::Buffered => Box::new(
                BufferedInnerNode::<K, V>::new(
                    key_mapping,
                    new_descriptor,
                    DEFAULT_MAX_BUFFER_SIZE,
                )
                .expect("the default size of a buffer is at least 1"),
            ),
            NodeConfig::CrystalBall => Box::new(
                CrystalBallBufferedInnerNode::<K, V>::new(
                    key_mapping,
                    new_descriptor,
                    DEFAULT_MAX_BUFFER_SIZE,
                )
                .expect("the default size of a buffer is at least 1"),
            ),
        }
    }
}

/// A factory for creating leaf nodes in a Christmas tree (Python: `ChristmasTree.LeafFactory`, a subclass of
/// `RadixTrie.LeafFactory`): it creates the same leaves as
/// [`DefaultLeafFactory`](crate::indexes::radix_trie::DefaultLeafFactory).
#[derive(Clone, Copy, Debug, Default)]
pub struct ChristmasTreeLeafFactory;

impl<K, V> LeafFactory<K, V> for ChristmasTreeLeafFactory {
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

/// A simple implementation of a Christmas tree data structure (Python: `ChristmasTree`, a subclass of `RadixTrie`,
/// which is the field `trie` here): a radix trie over a triangle whose inner nodes are plain, buffered, or buffered
/// with a crystal ball, as its inner node factory creates them.
pub struct ChristmasTree<K, V> {
    /// The radix trie that this tree extends (Python: the superclass `RadixTrie`): its root, its descriptor, its
    /// factories and its counters.
    pub trie: RadixTrie<K, V>,
}

impl<K: PartialEq + fmt::Debug + 'static, V: Clone + fmt::Debug + 'static> ChristmasTree<K, V> {
    /// Create a new Christmas tree with the given triangle as the base.
    ///
    /// See [`RadixTrie::new`] for the parameters; unlike there, the `descriptor` (the triangle) is required, and
    /// Python's default of `key_mapping` is `None`, so that the inner nodes locate the child of a key via the child
    /// descriptors (the sub-triangles). Rust has no default arguments; Python's other defaults are 0 inner node levels,
    /// a [`ChristmasTreeInnerNodeFactory`] with [`NodeConfig::Inner`] and a [`ChristmasTreeLeafFactory`].
    ///
    /// # Panics
    ///
    /// See [`RadixTrie::new`].
    pub fn new(
        children_per_inner_node: usize,
        descriptor: Rc<dyn Descriptor<K>>,
        key_mapping: Option<Rc<dyn KeyMapping<K>>>,
        number_of_inner_node_levels: usize,
        inner_node_factory: Box<dyn InnerNodeFactory<K, V>>,
        leaf_factory: Box<dyn LeafFactory<K, V>>,
    ) -> ChristmasTree<K, V> {
        ChristmasTree {
            trie: RadixTrie::new(
                key_mapping,
                children_per_inner_node,
                inner_node_factory,
                leaf_factory,
                Some(descriptor),
                number_of_inner_node_levels,
            ),
        }
    }
}

impl<K: 'static, V: 'static> ChristmasTree<K, V> {
    /// See [`RadixTrie::number_of_nodes`].
    pub fn number_of_nodes(&self) -> usize {
        self.trie.number_of_nodes()
    }

    /// See [`RadixTrie::get`].
    ///
    /// # Errors
    ///
    /// See [`RadixTrie::get`].
    ///
    /// # Panics
    ///
    /// See [`RadixTrie::get`].
    pub fn get(&self, key: &K) -> Result<Vec<V>, StoreError> {
        self.trie.get(key)
    }

    /// See [`RadixTrie::put`].
    ///
    /// # Errors
    ///
    /// See [`RadixTrie::put`].
    ///
    /// # Panics
    ///
    /// See [`RadixTrie::put`].
    pub fn put(&mut self, key: K, value: V) -> Result<(), StoreError> {
        self.trie.put(key, value)
    }

    /// See [`RadixTrie::size`].
    pub fn size(&self) -> usize {
        self.trie.size()
    }

    /// Show the Christmas tree: prints the text of [`fmt::Display`].
    pub fn show(&self) {
        print!("{self}");
    }
}

impl<K: Clone + fmt::Display + 'static, V: Clone + 'static> ChristmasTree<K, V> {
    /// Flush the buffers to the children. Makes sense only if the root is a buffered inner node; for another root it
    /// does nothing.
    ///
    /// # Errors
    ///
    /// See [`BufferedInnerNode::flush_all_buffers`].
    ///
    /// # Panics
    ///
    /// See [`BufferedInnerNode::flush_all_buffers`].
    pub fn flush_all_buffers(&mut self) -> Result<(), StoreError> {
        if let Some(root) = as_buffered_mut(self.trie.root.as_mut()) {
            root.flush_all_buffers(0)?;
        }
        Ok(())
    }
}

impl<K: 'static, V: 'static> fmt::Display for ChristmasTree<K, V> {
    /// Writes the text that [`ChristmasTree::show`] prints: the line `Christmas tree:`, the text of the descriptor
    /// (`None` without one) and the text of the radix trie (see [`fmt::Display`] of [`RadixTrie`]).
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        writeln!(f, "Christmas tree:")?;
        match &self.trie.descriptor {
            Some(descriptor) => writeln!(f, "{descriptor}")?,
            None => writeln!(f, "None")?,
        }
        write!(f, "{}", self.trie)
    }
}
