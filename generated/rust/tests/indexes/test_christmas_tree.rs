// Code generated from system/tests/indexes/test_christmas_tree.py. DO NOT EDIT.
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

//! Tests for the Christmas tree index (Python: `system/tests/indexes/test_christmas_tree.py`).

use std::cell::RefCell;
use std::fmt;
use std::rc::Rc;
use std::rc::Weak;

use explaindb::StoreError;
use explaindb::indexes::christmas_tree::{
    BufferedInnerNode, ChristmasTree, ChristmasTreeInnerNodeFactory, ChristmasTreeLeafFactory,
    CrystalBallBufferedInnerNode, NodeConfig, as_buffered, as_buffered_mut, as_crystal_ball_mut,
};
use explaindb::indexes::radix_trie::{
    AbstractNode, DefaultInnerNodeFactory, DefaultLeafFactory, InnerNode, KeyMapping, LeafFactory,
    LeafNode, PrefixDigitMapping, RadixTrie,
};
use explaindb::indexes::utils::{Descriptor, Triangle, Vector};

/// Returns the string `text` as a `String`, for the keys and values of the tests.
fn s(text: &str) -> String {
    text.to_string()
}

/// Returns a new triangle with the corners (0, 0), (300, 0) and (150, 300), the triangle of every test, as the shared
/// descriptor that a tree takes.
fn triangle() -> Rc<dyn Descriptor<Vector>> {
    Rc::new(Triangle::new(
        Vector::new(0.0, 0.0),
        Vector::new(300.0, 0.0),
        Vector::new(150.0, 300.0),
    ))
}

/// Returns a new Christmas tree over `triangle` with `children_per_inner_node` children per inner node, the key
/// mapping `key_mapping`, `number_of_inner_node_levels` inner node levels, inner nodes of the kind `config` and the
/// leaf factory of the Christmas tree (Python writes the constructor with its keyword arguments in every test).
fn new_tree<K, V>(
    children_per_inner_node: usize,
    triangle: Rc<dyn Descriptor<K>>,
    key_mapping: Option<Rc<dyn KeyMapping<K>>>,
    number_of_inner_node_levels: usize,
    config: NodeConfig,
) -> ChristmasTree<K, V>
where
    K: PartialEq + Clone + std::hash::Hash + fmt::Display + fmt::Debug + 'static,
    V: Clone + fmt::Display + fmt::Debug + 'static,
{
    ChristmasTree::new(
        children_per_inner_node,
        triangle,
        key_mapping,
        number_of_inner_node_levels,
        Box::new(ChristmasTreeInnerNodeFactory::new(config)),
        Box::new(ChristmasTreeLeafFactory),
    )
}

/// Returns the inner node `node`, or panics if it is a leaf (Python: `assert isinstance(node, RadixTrie.InnerNode)`).
fn inner<K: 'static, V: 'static>(node: &dyn AbstractNode<K, V>) -> &InnerNode<K, V> {
    node.as_inner().expect("an inner node")
}

/// Returns the leaf `node`, shared, or panics if it is an inner node (Python:
/// `assert isinstance(node, RadixTrie.LeafNode)`).
fn leaf<K: 'static, V: 'static>(node: &dyn AbstractNode<K, V>) -> Rc<RefCell<LeafNode<K, V>>> {
    Rc::clone(node.as_leaf().expect("a leaf"))
}

/// Returns the buffered inner node `node`, or panics if it is no buffered inner node (Python:
/// `assert isinstance(node, ChristmasTree.BufferedInnerNode)`). For a crystal-ball node it is the node's buffered part,
/// so the tests use it for the buffer and its size only.
fn buffered<K: 'static, V: 'static>(node: &dyn AbstractNode<K, V>) -> &BufferedInnerNode<K, V> {
    as_buffered(node).expect("a buffered inner node")
}

/// Returns the buffered inner node `node` so that the test can change it, or panics if it is no buffered inner node;
/// see [`buffered`].
fn buffered_mut<K: 'static, V: 'static>(
    node: &mut dyn AbstractNode<K, V>,
) -> &mut BufferedInnerNode<K, V> {
    as_buffered_mut(node).expect("a buffered inner node")
}

/// Returns the leaves below the node `node` from left to right.
fn leaves<K: 'static, V: 'static>(
    node: &dyn AbstractNode<K, V>,
) -> Vec<Rc<RefCell<LeafNode<K, V>>>> {
    if let Some(leaf) = node.as_leaf() {
        return vec![Rc::clone(leaf)];
    }
    inner(node)
        .children
        .iter()
        .flat_map(|child| leaves(child.as_ref()))
        .collect()
}

/// Returns whether the link `link` leads to the leaf `leaf` (Python: `link is leaf`).
fn links_to<K, V>(
    link: &Option<Weak<RefCell<LeafNode<K, V>>>>,
    leaf: &Rc<RefCell<LeafNode<K, V>>>,
) -> bool {
    link.as_ref()
        .and_then(Weak::upgrade)
        .is_some_and(|linked| Rc::ptr_eq(&linked, leaf))
}

/// Returns whether the descriptor `descriptor` is the descriptor `expected` (Python: `descriptor is expected`); no
/// descriptor is none of them.
fn is_descriptor<K>(
    descriptor: &Option<Rc<dyn Descriptor<K>>>,
    expected: &Rc<dyn Descriptor<K>>,
) -> bool {
    descriptor
        .as_ref()
        .is_some_and(|descriptor| Rc::ptr_eq(descriptor, expected))
}

/// A key mapping that routes every key to the first child of every inner node, unlike the sub-triangles of a
/// Christmas tree (Python: `_FirstChildMapping`).
struct FirstChildMapping;

impl KeyMapping<Vector> for FirstChildMapping {
    /// See [`KeyMapping::map`]: 0 for every key and level.
    fn map(&self, _key: &Vector, _level: usize) -> Result<usize, StoreError> {
        Ok(0)
    }
}

/// A key mapping that routes every key to the fifth child of every inner node, a child that none of the four
/// sub-triangles of a Christmas tree covers (Python: `_FifthChildMapping`).
struct FifthChildMapping;

impl KeyMapping<Vector> for FifthChildMapping {
    /// See [`KeyMapping::map`]: 4 for every key and level.
    fn map(&self, _key: &Vector, _level: usize) -> Result<usize, StoreError> {
        Ok(4)
    }
}

/// Maps a vector key to a child of an inner node by the binary digits of its x coordinate, an integer from 0 to 7
/// written with three binary digits: the inner node on level 0 takes the first (most significant) digit, the one on
/// level 2 the last (Python: `_BinaryDigitsOfXMapping`).
///
/// Example: for Vector(6, 0), 6 is 110 in binary, so the key goes to child 1 on level 0, child 1 on level 1 and child
/// 0 on level 2, i.e. into `leaves[6]`, the leaf numbered 6 when the leaves are counted from 0 at the left (in a trie
/// with 2 children per inner node and 3 inner node levels).
struct BinaryDigitsOfXMapping;

impl KeyMapping<Vector> for BinaryDigitsOfXMapping {
    /// See [`KeyMapping::map`].
    ///
    /// # Panics
    ///
    /// If the x coordinate of the key is not an integer from 0 to 7 (Python: `AssertionError`).
    fn map(&self, key: &Vector, level: usize) -> Result<usize, StoreError> {
        let x: i64 = key.x() as i64;
        assert!((0..8).contains(&x));
        let digit: char = format!("{x:03b}")
            .chars()
            .nth(level)
            .expect("three binary digits");
        Ok(digit.to_digit(2).expect("a binary digit") as usize)
    }
}

/// Maps a key of decimal digits to a child of an inner node with two children by the digit at the level of the node,
/// like [`PrefixDigitMapping`]; unlike that mapping, it rejects a digit of 2 or more, which names no child (Python:
/// `_TwoChildrenDigitMapping`).
///
/// Example: the key "10" goes to child 1 on level 0 and to child 0 on level 1; the key "12" goes to child 1 on level 0
/// and is rejected on level 1.
struct TwoChildrenDigitMapping;

impl KeyMapping<String> for TwoChildrenDigitMapping {
    /// See [`KeyMapping::map`].
    ///
    /// # Errors
    ///
    /// [`StoreError::NoChildForKey`] if the digit is 2 or more (Python: `ValueError`).
    ///
    /// # Panics
    ///
    /// If the key has no decimal digit at the level.
    fn map(&self, key: &String, level: usize) -> Result<usize, StoreError> {
        let digit: usize = key
            .chars()
            .nth(level)
            .and_then(|character| character.to_digit(10))
            .expect("a decimal digit at the level") as usize;
        if digit >= 2 {
            return Err(StoreError::NoChildForKey(format!(
                "digit {digit} of the key {key} names no child of an inner node with two children"
            )));
        }
        Ok(digit)
    }
}

/// A descriptor of all strings: it contains every string and splits into four copies of itself. It stands in for the
/// triangle of a Christmas tree with string keys, which needs a descriptor (Python passes the triangle, which the key
/// mapping does not use; a Rust `Triangle` describes points only).
struct EveryString;

impl fmt::Display for EveryString {
    /// Writes `every string`.
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "every string")
    }
}

impl Descriptor<String> for EveryString {
    /// See [`Descriptor::split_into_sub_descriptors`]: four descriptors of all strings, as many as a triangle has
    /// parts.
    fn split_into_sub_descriptors(&self) -> Vec<Rc<dyn Descriptor<String>>> {
        (0..4)
            .map(|_| Rc::new(EveryString) as Rc<dyn Descriptor<String>>)
            .collect()
    }

    /// See [`Descriptor::contains`]: every string.
    fn contains(&self, _key: &String) -> bool {
        true
    }

    /// See [`Descriptor::center`]: the origin, as a string has no place in the plane.
    fn center(&self) -> Vector {
        Vector::new(0.0, 0.0)
    }
}

/// A node that records every lookup and finds nothing; it stands in for a child of an inner node (Python: a
/// `mock.MagicMock` child). Each child has its own record, so a test sees which child was asked.
struct RecordingChild {
    /// The pairs (key, level) of the lookups, in the order of the calls; the test keeps a second `Rc` to read them.
    gets: Record,
}

impl AbstractNode<Vector, String> for RecordingChild {
    /// See [`AbstractNode::get`]: records the key and the level and returns no value.
    fn get(&self, key: &Vector, level: usize) -> Result<Vec<String>, StoreError> {
        self.gets.borrow_mut().push((*key, level));
        Ok(Vec::new())
    }

    /// See [`AbstractNode::put`]: no test puts a pair into a recording child.
    ///
    /// # Panics
    ///
    /// Always.
    fn put(&mut self, _key: Vector, _value: String, _level: usize) -> Result<(), StoreError> {
        panic!("a recording child takes no pairs")
    }

    /// See [`AbstractNode::size`]: a recording child holds no pairs.
    fn size(&self) -> usize {
        0
    }

    /// See [`AbstractNode::show_text`]: one line that names the recording child.
    fn show_text(&self, indent: &str) -> String {
        format!("{indent}RecordingChild\n")
    }
}

/// The record of the lookups of a recording child: the pairs (key, level), shared by the child and the test.
type Record = Rc<RefCell<Vec<(Vector, usize)>>>;

/// A child of an inner node of a tree with points as keys and strings as values.
type Child = Box<dyn AbstractNode<Vector, String>>;

/// Returns four recording children and, for each, its record of lookups (Python: four `mock.MagicMock` objects).
fn recording_children() -> (Vec<Child>, Vec<Record>) {
    let records: Vec<Record> = (0..4).map(|_| Rc::new(RefCell::new(Vec::new()))).collect();
    let children: Vec<Child> = records
        .iter()
        .map(|gets| {
            Box::new(RecordingChild {
                gets: Rc::clone(gets),
            }) as Child
        })
        .collect();
    (children, records)
}

/// Puts 10 keys into a Christmas tree over the triangle (0, 0), (300, 0), (150, 300): key i, with the value `i` as
/// text, lies in sub-triangle i % 4. So the keys 0, 4 and 8 lie in the lower-left sub-triangle (child 0), 1, 5 and 9 in
/// the top one (child 1), 2 and 6 in the lower-right one (child 2) and 3 and 7 in the centre one (child 3).
fn put_ten_keys_into_the_four_sub_triangles(tree: &mut ChristmasTree<Vector, String>) {
    // one point in each sub-triangle, in the order of the children:
    let points: [Vector; 4] = [
        Vector::new(50.0, 20.0),
        Vector::new(150.0, 250.0),
        Vector::new(250.0, 20.0),
        Vector::new(150.0, 100.0),
    ];

    // key i is the point of its sub-triangle moved up by i, so that no two keys are equal:
    for i in 0..10 {
        tree.put(points[i % 4] + Vector::new(0.0, i as f64), i.to_string())
            .unwrap();
    }
}

// The leaves of a Christmas tree: a tree without inner node levels, and the leaf factory (Python: the class
// `ChristmasTreeLeafTest`):

/// A Christmas tree without inner node levels is a single leaf that stores and finds keys.
#[test]
fn test_tree_without_inner_node_levels_is_a_single_leaf_that_stores_and_finds_keys() {
    let triangle: Rc<dyn Descriptor<Vector>> = triangle();

    // build a tree without inner node levels (Python's default):
    let mut tree: ChristmasTree<Vector, String> =
        new_tree(4, Rc::clone(&triangle), None, 0, NodeConfig::Inner);
    assert_eq!(tree.trie.number_of_inner_node_levels, 0);
    assert_eq!(tree.number_of_nodes(), 1);

    // the root is the only leaf: it covers the whole triangle and has no left sibling:
    let root: Rc<RefCell<LeafNode<Vector, String>>> = leaf(tree.trie.root.as_ref());
    assert!(is_descriptor(&root.borrow().parent_descriptor, &triangle));
    assert!(root.borrow().left_sibling.is_none());

    // put three pairs, two of them under the same key:
    tree.put(Vector::new(150.0, 100.0), s("a")).unwrap();
    tree.put(Vector::new(100.0, 50.0), s("b")).unwrap();
    tree.put(Vector::new(150.0, 100.0), s("c")).unwrap();
    assert_eq!(tree.size(), 3);

    // the leaf returns all values of a key in the order they were put, and nothing for a point that was not stored:
    assert_eq!(
        tree.get(&Vector::new(150.0, 100.0)),
        Ok(vec![s("a"), s("c")])
    );
    assert_eq!(tree.get(&Vector::new(100.0, 50.0)), Ok(vec![s("b")]));
    assert_eq!(tree.get(&Vector::new(200.0, 50.0)), Ok(vec![]));
}

/// The leaf factory of the Christmas tree chains the new leaf to the previous leaf and gives it the descriptor (Python
/// passes both arguments by keyword, as `RadixTrie.LeafFactory.new_instance` names them; Rust has no keyword
/// arguments, so they are passed by position).
#[test]
fn test_leaf_factory_takes_the_previous_leaf_by_keyword() {
    let triangle: Rc<dyn Descriptor<Vector>> = triangle();

    // create the previous leaf directly, without the factory under test:
    let first: Rc<RefCell<LeafNode<Vector, String>>> = Rc::new(RefCell::new(LeafNode::new(
        Some(Rc::clone(&triangle)),
        None,
    )));

    // create the next leaf through the factory:
    let leaf: Rc<RefCell<LeafNode<Vector, String>>> =
        ChristmasTreeLeafFactory.new_instance(Some(Rc::clone(&triangle)), Some(&first));
    assert!(links_to(&leaf.borrow().left_sibling, &first));
    assert!(is_descriptor(&leaf.borrow().parent_descriptor, &triangle));
}

// A Christmas tree with a key mapping (Python: the class `ChristmasTreeKeyMappingTest`):

/// A Christmas tree with a key mapping and the default inner node factory routes keys with the mapping in every inner
/// node, not with the sub-triangles.
#[test]
fn test_default_inner_nodes_route_keys_with_the_key_mapping() {
    // build a tree with two inner node levels, the mapping and the default inner node factory:
    let mapping: Rc<dyn KeyMapping<Vector>> = Rc::new(FirstChildMapping);
    let mut tree: ChristmasTree<Vector, String> = new_tree(
        4,
        triangle(),
        Some(Rc::clone(&mapping)),
        2,
        NodeConfig::default(),
    );

    // put a point that lies in the top sub-triangle (child 1) on both levels: the sub-triangles would route it to
    // root.children[1].children[1], the mapping routes it to root.children[0].children[0]:
    tree.put(Vector::new(150.0, 250.0), s("a")).unwrap();

    // find the inner nodes on both paths:
    let root: &InnerNode<Vector, String> = inner(tree.trie.root.as_ref());
    let first_child: &InnerNode<Vector, String> = inner(root.children[0].as_ref());
    let second_child: &InnerNode<Vector, String> = inner(root.children[1].as_ref());

    // the pair is in the first leaf, and the leaf the sub-triangles would choose is empty:
    let mapping_leaf: Rc<RefCell<LeafNode<Vector, String>>> =
        leaf(first_child.children[0].as_ref());
    let triangle_leaf: Rc<RefCell<LeafNode<Vector, String>>> =
        leaf(second_child.children[1].as_ref());
    assert_eq!(
        mapping_leaf.borrow().values,
        vec![(Vector::new(150.0, 250.0), s("a"))]
    );
    assert_eq!(triangle_leaf.borrow().values, vec![]);

    // the root and each of its four children carry the mapping:
    let mut nodes: Vec<&InnerNode<Vector, String>> = vec![root];
    nodes.extend(root.children.iter().map(|child| inner(child.as_ref())));
    for node in nodes {
        let node_mapping: &Rc<dyn KeyMapping<Vector>> =
            node.key_mapping.as_ref().expect("a key mapping");
        assert!(Rc::ptr_eq(node_mapping, &mapping));
    }

    // the tree finds the value under its key again:
    assert_eq!(tree.get(&Vector::new(150.0, 250.0)), Ok(vec![s("a")]));
}

// Flushing the buffers of a Christmas tree whose inner nodes are buffered (Python: the class
// `ChristmasTreeFlushTest`):

/// Flushing all buffers of a Christmas tree with a key mapping moves every buffered key into the leaf that the key
/// mapping names; every inner node routes its buffered keys by its own depth.
#[test]
fn test_flush_all_buffers_moves_every_key_into_the_leaf_its_key_mapping_names() {
    for config in [NodeConfig::Buffered, NodeConfig::CrystalBall] {
        // build a tree with 2 children per inner node and 3 levels of buffered inner nodes, which route by the key
        // mapping:
        let mut tree: ChristmasTree<Vector, String> = new_tree(
            2,
            triangle(),
            Some(Rc::new(BinaryDigitsOfXMapping)),
            3,
            config,
        );

        // put 8 keys; they all stay in the root buffer, as it holds up to 30 pairs:
        for x in 0..8 {
            tree.put(Vector::new(x as f64, 0.0), x.to_string()).unwrap();
        }
        assert_eq!(
            buffered(tree.trie.root.as_ref()).buffer.len(),
            8,
            "{config:?}"
        );

        // flush all buffers down to the 8 leaves:
        tree.flush_all_buffers().unwrap();
        let leaves: Vec<Rc<RefCell<LeafNode<Vector, String>>>> = leaves(tree.trie.root.as_ref());
        assert_eq!(leaves.len(), 8, "{config:?}");

        // every leaf holds exactly the key whose binary digits name it, and get finds every key:
        for (x, leaf) in leaves.iter().enumerate() {
            let key: Vector = Vector::new(x as f64, 0.0);
            assert_eq!(
                leaf.borrow().values,
                vec![(key, x.to_string())],
                "{config:?}"
            );
            assert_eq!(tree.get(&key), Ok(vec![x.to_string()]), "{config:?}");
        }
    }
}

// The descriptor of a leaf: the part of the region of its parent inner node that the leaf covers (Python: the class
// `ChristmasTreeLeafDescriptorTest`):

/// Every leaf of a Christmas tree carries its own sub-triangle as its descriptor: leaf i of an inner node has the i-th
/// child descriptor of that node.
#[test]
fn test_every_leaf_carries_the_sub_triangle_of_its_parent_inner_node_at_its_own_index() {
    // build a tree with 4 children per inner node and two inner node levels, i.e. 4 inner nodes above 16 leaves:
    let tree: ChristmasTree<Vector, String> = new_tree(4, triangle(), None, 2, NodeConfig::Inner);
    let root: &InnerNode<Vector, String> = inner(tree.trie.root.as_ref());
    assert_eq!(root.children.len(), 4);

    // visit the four inner nodes of the last inner node level; each has four sub-triangles and four leaves:
    for child in &root.children {
        let node: &InnerNode<Vector, String> = inner(child.as_ref());
        let children_descriptors: &Vec<Rc<dyn Descriptor<Vector>>> = node
            .children_descriptors
            .as_ref()
            .expect("child descriptors");
        assert_eq!(children_descriptors.len(), 4);
        assert_eq!(node.children.len(), 4);

        // leaf i carries the very object that is sub-triangle i of its parent (Triangle has no equality of its own,
        // so the check is by identity):
        for (child, descriptor) in node.children.iter().zip(children_descriptors) {
            let leaf: Rc<RefCell<LeafNode<Vector, String>>> = leaf(child.as_ref());
            assert!(is_descriptor(&leaf.borrow().parent_descriptor, descriptor));
        }
    }
}

/// The leaves of a radix trie that routes by a key mapping and has no descriptor carry no descriptor, and the trie
/// stores and finds keys.
#[test]
fn test_leaves_of_a_radix_trie_without_descriptor_have_no_descriptor_and_store_and_find_keys() {
    // build a radix trie with 2 children per inner node and two inner node levels that routes by the digits of the
    // key; a Christmas tree cannot be used here, as it always needs a descriptor:
    let mut trie: RadixTrie<String, String> = RadixTrie::new(
        Some(Rc::new(PrefixDigitMapping)),
        2,
        Box::new(DefaultInnerNodeFactory),
        Box::new(DefaultLeafFactory),
        None,
        2,
    );

    // none of the four leaves has a descriptor:
    let leaves: Vec<Rc<RefCell<LeafNode<String, String>>>> = leaves(trie.root.as_ref());
    assert_eq!(leaves.len(), 4);
    for leaf in &leaves {
        assert!(leaf.borrow().parent_descriptor.is_none());
    }

    // put two pairs; the digits 1 and 0 of the key "10" name the third leaf from the left:
    trie.put(s("10"), s("a")).unwrap();
    trie.put(s("01"), s("b")).unwrap();
    assert_eq!(leaves[2].borrow().values, vec![(s("10"), s("a"))]);

    // the trie finds both values under their keys, and nothing under a key that was not stored:
    assert_eq!(trie.get(&s("10")), Ok(vec![s("a")]));
    assert_eq!(trie.get(&s("01")), Ok(vec![s("b")]));
    assert_eq!(trie.get(&s("11")), Ok(vec![]));
}

/// A Christmas tree with one inner node level whose inner node has more children than a triangle has sub-triangles
/// can be built if it routes by a key mapping: the leaves beyond the fourth carry no descriptor, and the tree stores
/// and finds keys.
#[test]
fn test_trie_with_more_children_per_inner_node_than_sub_descriptors_builds_and_stores_and_finds_keys()
 {
    // build a tree with 5 children per inner node and one inner node level over a triangle, which splits into only
    // four sub-triangles; the key mapping routes every key to the first child:
    let mut tree: ChristmasTree<Vector, String> = new_tree(
        5,
        triangle(),
        Some(Rc::new(FirstChildMapping)),
        1,
        NodeConfig::Inner,
    );

    // the first four leaves carry the four sub-triangles, the fifth leaf carries no descriptor:
    {
        let root: &InnerNode<Vector, String> = inner(tree.trie.root.as_ref());
        let children_descriptors: &Vec<Rc<dyn Descriptor<Vector>>> = root
            .children_descriptors
            .as_ref()
            .expect("child descriptors");
        let leaves: Vec<Rc<RefCell<LeafNode<Vector, String>>>> = leaves(tree.trie.root.as_ref());
        assert_eq!(leaves.len(), 5);
        assert_eq!(children_descriptors.len(), 4);
        for (leaf, descriptor) in leaves.iter().zip(children_descriptors) {
            assert!(is_descriptor(&leaf.borrow().parent_descriptor, descriptor));
        }
        assert!(leaves[4].borrow().parent_descriptor.is_none());
    }

    // the tree stores a pair and finds it again:
    tree.put(Vector::new(100.0, 50.0), s("a")).unwrap();
    assert_eq!(tree.get(&Vector::new(100.0, 50.0)), Ok(vec![s("a")]));
}

/// Every key that a Christmas tree stores in a leaf lies inside the descriptor of that leaf.
#[test]
fn test_every_key_stored_in_a_leaf_lies_inside_the_descriptor_of_that_leaf() {
    let triangle: Rc<dyn Descriptor<Vector>> = triangle();

    // build a tree with 4 children per inner node and two levels of plain inner nodes, i.e. 16 leaves:
    let mut tree: ChristmasTree<Vector, String> =
        new_tree(4, Rc::clone(&triangle), None, 2, NodeConfig::Inner);

    // put ten points with whole-number coordinates that all lie inside the triangle:
    let points: Vec<Vector> = (0..10)
        .map(|i| Vector::new((100 + 7 * i) as f64, (20 + 5 * i) as f64))
        .collect();
    for (i, point) in points.iter().enumerate() {
        assert!(triangle.contains(point));
        tree.put(*point, i.to_string()).unwrap();
    }

    // plain inner nodes have no buffer, so all ten pairs are in the leaves:
    let leaves: Vec<Rc<RefCell<LeafNode<Vector, String>>>> = leaves(tree.trie.root.as_ref());
    assert_eq!(leaves.len(), 16);
    let stored: usize = leaves.iter().map(|leaf| leaf.borrow().values.len()).sum();
    assert_eq!(stored, 10);

    // every leaf has a descriptor, and the 16 leaves carry 16 different descriptors, one sub-triangle each (Python
    // counts the ids):
    let descriptors: Vec<Rc<dyn Descriptor<Vector>>> = leaves
        .iter()
        .map(|leaf| {
            let descriptor: Option<Rc<dyn Descriptor<Vector>>> =
                leaf.borrow().parent_descriptor.clone();
            descriptor.expect("a descriptor")
        })
        .collect();
    for k in 0..16 {
        for m in k + 1..16 {
            assert!(
                !Rc::ptr_eq(&descriptors[k], &descriptors[m]),
                "leaves {k} and {m}"
            );
        }
    }

    // the descriptor of every leaf contains every key the leaf stores:
    for (leaf, descriptor) in leaves.iter().zip(&descriptors) {
        for (key, _) in &leaf.borrow().values {
            assert!(descriptor.contains(key));
        }
    }
}

// Christmas trees whose inner nodes have more or fewer children than a triangle has sub-triangles (Python: the class
// `ChristmasTreeChildrenAndSubTrianglesTest`):

/// A Christmas tree with two inner node levels whose inner nodes have five children, one more than a triangle has
/// sub-triangles, can be built if it routes by a key mapping: the first four children of the root cover the four
/// sub-triangles of the root, the fifth child and its leaves carry no descriptor, and the tree stores and finds a key
/// that the mapping sends to the fifth child.
#[test]
fn test_tree_with_more_children_than_sub_triangles_on_two_inner_node_levels_builds_and_stores_and_finds_keys()
 {
    // build a tree with 5 children per inner node and two inner node levels, i.e. the root, 5 inner nodes and 25
    // leaves; the key mapping routes every key to the fifth child:
    let mut tree: ChristmasTree<Vector, String> = new_tree(
        5,
        triangle(),
        Some(Rc::new(FifthChildMapping)),
        2,
        NodeConfig::Inner,
    );
    assert_eq!(tree.number_of_nodes(), 31);
    let fifth_leaves: Vec<Rc<RefCell<LeafNode<Vector, String>>>>;
    {
        let root: &InnerNode<Vector, String> = inner(tree.trie.root.as_ref());
        let children_descriptors: &Vec<Rc<dyn Descriptor<Vector>>> = root
            .children_descriptors
            .as_ref()
            .expect("child descriptors");
        assert_eq!(root.children.len(), 5);

        // child i of the first four children of the root is an inner node over sub-triangle i of the root (the check
        // is by identity, as in Python):
        assert_eq!(children_descriptors.len(), 4);
        for (i, (child, descriptor)) in root.children.iter().zip(children_descriptors).enumerate() {
            let child: &InnerNode<Vector, String> = inner(child.as_ref());
            assert!(
                is_descriptor(&child.parent_descriptor, descriptor),
                "child {i}"
            );
        }

        // the fifth child covers no part of the triangle, so neither it nor any of its five leaves has a descriptor:
        let fifth: &InnerNode<Vector, String> = inner(root.children[4].as_ref());
        assert!(fifth.parent_descriptor.is_none());
        assert!(fifth.children_descriptors.is_none());
        fifth_leaves = leaves(root.children[4].as_ref());
        assert_eq!(fifth_leaves.len(), 5);
        for leaf in &fifth_leaves {
            assert!(leaf.borrow().parent_descriptor.is_none());
        }
    }

    // the mapping sends the key to the fifth leaf of the fifth child, and the tree finds it there:
    tree.put(Vector::new(100.0, 50.0), s("a")).unwrap();
    assert_eq!(
        fifth_leaves[4].borrow().values,
        vec![(Vector::new(100.0, 50.0), s("a"))]
    );
    assert_eq!(tree.get(&Vector::new(100.0, 50.0)), Ok(vec![s("a")]));
}

/// The text of a Christmas tree whose inner node has five children, one more than a triangle has sub-triangles, has one
/// descriptor line for each of the four sub-triangles, in the order of the children, and all five leaves.
#[test]
fn test_show_of_a_tree_with_more_children_than_sub_triangles_prints_every_sub_triangle_and_every_leaf()
 {
    // build a tree with 5 children per inner node and one inner node level; the key mapping routes every key to the
    // first child:
    let tree: ChristmasTree<Vector, String> = new_tree(
        5,
        triangle(),
        Some(Rc::new(FirstChildMapping)),
        1,
        NodeConfig::Inner,
    );
    let root: &InnerNode<Vector, String> = inner(tree.trie.root.as_ref());
    let children_descriptors: &Vec<Rc<dyn Descriptor<Vector>>> = root
        .children_descriptors
        .as_ref()
        .expect("child descriptors");

    // write the text that show prints into a string (Python: show, with its output redirected into a string):
    let text: String = tree.to_string();
    let lines: Vec<&str> = text.lines().collect();

    // there is one descriptor line per sub-triangle, and line i shows sub-triangle i:
    let descriptor_lines: Vec<&str> = lines
        .iter()
        .copied()
        .filter(|line| line.contains("descriptor:"))
        .collect();
    assert_eq!(descriptor_lines.len(), 4);
    for (line, descriptor) in descriptor_lines.iter().zip(children_descriptors) {
        assert!(line.contains(&descriptor.to_string()), "{line}");
    }

    // all five leaves are written:
    assert_eq!(
        lines
            .iter()
            .filter(|line| line.trim() == "LeafNode {")
            .count(),
        5
    );
}

/// A Christmas tree that routes by the sub-triangles and whose inner node has three children, one fewer than a
/// triangle has sub-triangles, rejects a key in the fourth sub-triangle, which has no child, with
/// [`StoreError::NoChildForKey`] (Python: `ValueError`), both when the key is put and when it is looked up; the key is
/// neither stored nor counted. A key in a sub-triangle with a child is still stored and found.
#[test]
fn test_key_in_a_sub_triangle_without_a_child_is_rejected_and_not_stored() {
    // build a tree with 3 children per inner node and one inner node level, routed by the sub-triangles:
    let mut tree: ChristmasTree<Vector, String> =
        new_tree(3, triangle(), None, 1, NodeConfig::Inner);
    let leaves: Vec<Rc<RefCell<LeafNode<Vector, String>>>> = leaves(tree.trie.root.as_ref());
    assert_eq!(leaves.len(), 3);
    let centre: Vector = Vector::new(150.0, 100.0);
    let expected: StoreError =
        StoreError::NoChildForKey(s("Key (150, 100) names no child: child 3 of 3"));

    // the point (150, 100) lies in the centre sub-triangle (sub-triangle 3), for which the root has no child: the put
    // fails, the tree is still empty, and no leaf holds a pair:
    assert_eq!(tree.put(centre, s("x")), Err(expected.clone()));
    assert_eq!(tree.size(), 0);
    for leaf in &leaves {
        assert!(leaf.borrow().values.is_empty());
    }

    // a lookup of the point fails as well:
    assert_eq!(tree.get(&centre), Err(expected));

    // the point (50, 20) lies in the lower-left sub-triangle (child 0): it is stored in the first leaf and found:
    tree.put(Vector::new(50.0, 20.0), s("a")).unwrap();
    assert_eq!(
        leaves[0].borrow().values,
        vec![(Vector::new(50.0, 20.0), s("a"))]
    );
    assert_eq!(tree.get(&Vector::new(50.0, 20.0)), Ok(vec![s("a")]));
    assert_eq!(tree.size(), 1);
}

// The bloom filter of a crystal-ball node: which keys it may contain, and which lookups it answers itself (Python: the
// class `ChristmasTreeCrystalBallFilterTest`):

/// Returns a new Christmas tree with one level of crystal-ball inner nodes and 4 leaves; its only inner node is the
/// root (Python: `_new_root` returns the root; a Rust node cannot leave the tree that owns it, so the tests reach the
/// root through the tree with [`crystal_ball_root`]).
fn new_tree_with_a_crystal_ball_root() -> ChristmasTree<Vector, String> {
    new_tree(4, triangle(), None, 1, NodeConfig::CrystalBall)
}

/// Returns the root of the tree `tree`, a crystal-ball node, so that the test can change it.
fn crystal_ball_root(
    tree: &mut ChristmasTree<Vector, String>,
) -> &mut CrystalBallBufferedInnerNode<Vector, String> {
    as_crystal_ball_mut(tree.trie.root.as_mut()).expect("a crystal-ball node")
}

/// A fresh crystal-ball node reports that it does not contain a key that was never put into it.
#[test]
fn test_fresh_node_does_not_claim_to_contain_a_key() {
    let mut tree: ChristmasTree<Vector, String> = new_tree_with_a_crystal_ball_root();
    let root: &mut CrystalBallBufferedInnerNode<Vector, String> = crystal_ball_root(&mut tree);
    assert!(!root.might_contain(&Vector::new(150.0, 100.0)));
}

/// A crystal-ball node reports for a key that was put into it that it might contain it.
#[test]
fn test_node_might_contain_a_key_after_the_key_was_put() {
    let mut tree: ChristmasTree<Vector, String> = new_tree_with_a_crystal_ball_root();
    let root: &mut CrystalBallBufferedInnerNode<Vector, String> = crystal_ball_root(&mut tree);
    root.put(Vector::new(150.0, 100.0), s("a"), 0).unwrap();
    assert!(root.might_contain(&Vector::new(150.0, 100.0)));
}

/// A lookup of a key whose filter bit is not set returns nothing, and the node does not ask any child.
#[test]
fn test_get_of_a_key_whose_filter_bit_is_unset_does_not_ask_any_child() {
    let mut tree: ChristmasTree<Vector, String> = new_tree_with_a_crystal_ball_root();
    let root: &mut CrystalBallBufferedInnerNode<Vector, String> = crystal_ball_root(&mut tree);

    // replace the four leaves by recording children (Python: mock objects that record every call):
    let (children, records) = recording_children();
    root.buffered.inner.children = children;

    // look up a key in the fresh node, whose filter has no bit set:
    assert!(!root.might_contain(&Vector::new(150.0, 100.0)));
    assert_eq!(root.get(&Vector::new(150.0, 100.0), 0), Ok(vec![]));
    for gets in &records {
        assert_eq!(*gets.borrow(), vec![]);
    }
}

/// A lookup of a key whose filter bit is set goes on to the child whose sub-triangle contains the key.
#[test]
fn test_get_of_a_key_whose_filter_bit_is_set_asks_the_child_of_the_key() {
    let mut tree: ChristmasTree<Vector, String> = new_tree_with_a_crystal_ball_root();
    let root: &mut CrystalBallBufferedInnerNode<Vector, String> = crystal_ball_root(&mut tree);

    // put the key, which sets its filter bit; the pair stays in the buffer of the node:
    let key: Vector = Vector::new(150.0, 250.0);
    root.put(key, s("a"), 0).unwrap();
    assert!(root.might_contain(&key));

    // replace the four leaves by recording children whose lookups find nothing:
    let (children, records) = recording_children();
    root.buffered.inner.children = children;

    // the lookup returns the buffered value and asks only the child of the top sub-triangle (child 1), one level below
    // the node:
    assert_eq!(root.get(&key, 0), Ok(vec![s("a")]));
    assert_eq!(*records[1].borrow(), vec![(key, 1)]);
    for child in [0, 2, 3] {
        assert_eq!(*records[child].borrow(), vec![], "child {child}");
    }
}

/// A lookup of a key outside the triangle returns nothing while the filter bit of the key is unset, as the node answers
/// it itself; once the bit is set, the node routes the key, which no sub-triangle contains, and returns the error
/// (Python: `ValueError`).
#[test]
fn test_get_of_a_key_outside_the_triangle_returns_nothing_until_its_filter_bit_is_set() {
    let mut tree: ChristmasTree<Vector, String> = new_tree_with_a_crystal_ball_root();
    let root: &mut CrystalBallBufferedInnerNode<Vector, String> = crystal_ball_root(&mut tree);
    let outside: Vector = Vector::new(-1.0, -1.0);

    // the fresh node has no filter bit set, so it answers the lookup without routing the key:
    assert_eq!(root.get(&outside, 0), Ok(vec![]));

    // set every filter bit, as many puts would, so that the bit of the key is set whatever its hash value is; now the
    // node routes the key and finds no child for it:
    root.poor_mans_bloom_filter = vec![true; root.poor_mans_bloom_filter_size];
    assert_eq!(
        root.get(&outside, 0),
        Err(StoreError::NoChildForKey(s(
            "Key (-1, -1) not contained in any child descriptor"
        )))
    );
}

/// A crystal-ball node rejects a key that no sub-triangle contains with an error (Python: `ValueError`) and sets no
/// filter bit for it, so that a later lookup of the key returns nothing.
#[test]
fn test_put_of_a_key_outside_the_triangle_raises_and_sets_no_filter_bit() {
    let mut tree: ChristmasTree<Vector, String> = new_tree_with_a_crystal_ball_root();
    let root: &mut CrystalBallBufferedInnerNode<Vector, String> = crystal_ball_root(&mut tree);
    let outside: Vector = Vector::new(-1.0, -1.0);

    // the put fails at once:
    assert_eq!(
        root.put(outside, s("x"), 0),
        Err(StoreError::NoChildForKey(s(
            "Key (-1, -1) not contained in any child descriptor"
        )))
    );

    // the filter is still empty, and nothing was buffered:
    assert_eq!(
        root.poor_mans_bloom_filter,
        vec![false; root.poor_mans_bloom_filter_size]
    );
    assert_eq!(root.buffered.buffer, vec![]);

    // so the node answers a lookup of the key itself, with nothing:
    assert_eq!(root.get(&outside, 0), Ok(vec![]));
}

// The number of keys in a Christmas tree and in each of its nodes (Python: the class `ChristmasTreeSizeTest`):

/// The size of a buffered inner node is the number of pairs in its buffer and below it, so the root has the size of
/// the tree, whether the keys wait in buffers or have reached the leaves.
#[test]
fn test_size_of_every_buffered_node_counts_the_keys_in_its_buffer_and_below_it() {
    // build a tree with two levels of buffered inner nodes: the root and its four children, above 16 leaves:
    let mut tree: ChristmasTree<Vector, String> =
        new_tree(4, triangle(), None, 2, NodeConfig::Buffered);

    // let the root buffer 4 pairs and each child 1 pair, so that a few puts move keys down:
    let root: &mut BufferedInnerNode<Vector, String> = buffered_mut(tree.trie.root.as_mut());
    root.max_buffer_size = 4;
    for child in &mut root.inner.children {
        buffered_mut(child.as_mut()).max_buffer_size = 1;
    }

    // put 10 keys: the puts of the keys 4 and 8 flush the root, so keys 0 to 3 reach the leaves, keys 4 to 7 wait in
    // the buffers of the children, and keys 8 and 9 wait in the buffer of the root:
    put_ten_keys_into_the_four_sub_triangles(&mut tree);
    let root: &BufferedInnerNode<Vector, String> = buffered(tree.trie.root.as_ref());
    assert_eq!(root.buffer.len(), 2);
    for child in &root.inner.children {
        assert_eq!(buffered(child.as_ref()).buffer.len(), 1);
    }

    // each child holds two keys, one in its buffer and one in a leaf; the root counts all 10 keys:
    let sizes: Vec<usize> = root
        .inner
        .children
        .iter()
        .map(|child| child.size())
        .collect();
    assert_eq!(sizes, vec![2, 2, 2, 2]);
    assert_eq!(tree.trie.root.size(), 10);
    assert_eq!(tree.size(), 10);

    // after flushing, all keys are in the leaves: the children hold 3, 3, 2 and 2 keys, and the root still 10:
    tree.flush_all_buffers().unwrap();
    let root: &InnerNode<Vector, String> = inner(tree.trie.root.as_ref());
    let sizes: Vec<usize> = root.children.iter().map(|child| child.size()).collect();
    assert_eq!(sizes, vec![3, 3, 2, 2]);
    assert_eq!(tree.trie.root.size(), 10);
    assert_eq!(tree.size(), 10);
}

/// The size of a plain inner node is the number of pairs in the leaves below it, so the root has the size of the tree.
#[test]
fn test_size_of_every_plain_inner_node_counts_the_keys_below_it() {
    // build a tree with two levels of plain inner nodes, which pass every key straight on to the leaves:
    let mut tree: ChristmasTree<Vector, String> =
        new_tree(4, triangle(), None, 2, NodeConfig::Inner);

    // put 10 keys; the four children hold 3, 3, 2 and 2 of them, and the root all 10:
    put_ten_keys_into_the_four_sub_triangles(&mut tree);
    let root: &InnerNode<Vector, String> = inner(tree.trie.root.as_ref());
    let sizes: Vec<usize> = root.children.iter().map(|child| child.size()).collect();
    assert_eq!(sizes, vec![3, 3, 2, 2]);
    assert_eq!(tree.trie.root.size(), 10);
    assert_eq!(tree.size(), 10);
}

/// A put whose key no sub-triangle contains returns an error (Python: `ValueError`) and is not counted in the size of
/// the tree.
#[test]
fn test_put_of_a_key_outside_the_triangle_raises_and_leaves_the_size_unchanged() {
    // build a tree with one level of plain inner nodes:
    let mut tree: ChristmasTree<Vector, String> =
        new_tree(4, triangle(), None, 1, NodeConfig::Inner);

    // the point (-1, -1) lies outside the triangle: the put fails, and the tree is still empty:
    assert_eq!(
        tree.put(Vector::new(-1.0, -1.0), s("x")),
        Err(StoreError::NoChildForKey(s(
            "Key (-1, -1) not contained in any child descriptor"
        )))
    );
    assert_eq!(tree.size(), 0);
}

// The buffers of the buffered inner nodes of a Christmas tree: their size, the keys they take, how they are flushed and
// the order in which a lookup returns the values in them (Python: the class `ChristmasTreeBufferTest`):

/// A buffered node needs room for at least one pair: a maximum buffer size of 0 returns an error (Python: `ValueError`;
/// Python also refuses -1, which a `usize` cannot hold), and 1 is accepted.
#[test]
fn test_buffer_must_hold_at_least_one_pair() {
    let triangle: Rc<dyn Descriptor<Vector>> = triangle();

    // a buffer without room is rejected:
    let error: Option<StoreError> =
        BufferedInnerNode::<Vector, String>::new(None, Some(Rc::clone(&triangle)), 0).err();
    assert_eq!(
        error,
        Some(StoreError::InvalidConfiguration(s(
            "max_buffer_size must be at least 1, but is 0"
        )))
    );

    // a buffer for a single pair is the smallest one:
    let node: BufferedInnerNode<Vector, String> =
        BufferedInnerNode::new(None, Some(triangle), 1).unwrap();
    assert_eq!(node.max_buffer_size, 1);
}

/// A buffered node rejects a key that no sub-triangle contains with an error at once (Python: `ValueError`), without
/// buffering it; flushing afterwards works, the keys put before are found once, and the tree counts only them.
#[test]
fn test_put_of_a_key_outside_the_triangle_raises_before_it_is_buffered() {
    // build a tree whose root is a buffered node with four leaves:
    let mut tree: ChristmasTree<Vector, String> =
        new_tree(4, triangle(), None, 1, NodeConfig::Buffered);

    // put a key inside the triangle; it waits in the buffer of the root:
    let inside: Vector = Vector::new(150.0, 100.0);
    tree.put(inside, s("a")).unwrap();
    assert_eq!(
        buffered(tree.trie.root.as_ref()).buffer,
        vec![(inside, s("a"))]
    );

    // the point (-1, -1) lies outside the triangle: the put fails, and the buffer is as before:
    assert_eq!(
        tree.put(Vector::new(-1.0, -1.0), s("x")),
        Err(StoreError::NoChildForKey(s(
            "Key (-1, -1) not contained in any child descriptor"
        )))
    );
    assert_eq!(
        buffered(tree.trie.root.as_ref()).buffer,
        vec![(inside, s("a"))]
    );

    // flushing moves the inside key into its leaf; it is found once, and the tree counts one key:
    tree.flush_all_buffers().unwrap();
    assert_eq!(buffered(tree.trie.root.as_ref()).buffer, vec![]);
    assert_eq!(tree.get(&inside), Ok(vec![s("a")]));
    assert_eq!(tree.size(), 1);
}

/// A buffered node routed by a key mapping rejects a key whose digit names no child with an error at once (Python:
/// `ValueError`), without buffering or counting it; flushing afterwards works, and the key put before is found once.
#[test]
fn test_put_of_a_key_whose_digit_names_no_child_raises_before_it_is_buffered() {
    // build a tree with two levels of buffered inner nodes and 2 children each, routed by the digits of the key; a
    // Christmas tree needs a descriptor, which the mapping does not use (Python: the triangle):
    let mut tree: ChristmasTree<String, String> = new_tree(
        2,
        Rc::new(EveryString),
        Some(Rc::new(PrefixDigitMapping)),
        2,
        NodeConfig::Buffered,
    );

    // put the key "10", whose digits name child 1 and then leaf 0; it waits in the buffer of the root:
    tree.put(s("10"), s("a")).unwrap();
    assert_eq!(
        buffered(tree.trie.root.as_ref()).buffer,
        vec![(s("10"), s("a"))]
    );

    // the digit 9 of the key "9" names no child of the root, which has only 2: the put fails, the buffer is as before,
    // and the root and the tree still count one key:
    assert_eq!(
        tree.put(s("9"), s("x")),
        Err(StoreError::NoChildForKey(s(
            "Key 9 names no child: child 9 of 2"
        )))
    );
    assert_eq!(
        buffered(tree.trie.root.as_ref()).buffer,
        vec![(s("10"), s("a"))]
    );
    assert_eq!(tree.trie.root.size(), 1);
    assert_eq!(tree.size(), 1);

    // flushing moves the key "10" into its leaf; it is found once, and the tree counts one key:
    tree.flush_all_buffers().unwrap();
    assert_eq!(buffered(tree.trie.root.as_ref()).buffer, vec![]);
    assert_eq!(tree.get(&s("10")), Ok(vec![s("a")]));
    assert_eq!(tree.size(), 1);
}

/// If a child rejects a pair while the root flushes its buffer, the flush returns the error; the pairs pushed before
/// are in the child exactly once, and the rejected pair stays at the front of the buffer of the root, so the next flush
/// returns the error again, and still nothing is lost or duplicated.
#[test]
fn test_pair_whose_push_fails_stays_at_the_front_of_the_buffer() {
    // build a tree with two levels of buffered inner nodes and 2 children each, routed by the digits of the key; a
    // Christmas tree needs a descriptor, which the mapping does not use (Python: the triangle):
    let mut tree: ChristmasTree<String, String> = new_tree(
        2,
        Rc::new(EveryString),
        Some(Rc::new(TwoChildrenDigitMapping)),
        2,
        NodeConfig::Buffered,
    );
    let rejected: Result<(), StoreError> = Err(StoreError::NoChildForKey(s(
        "digit 2 of the key 12 names no child of an inner node with two children",
    )));

    // put the key "10", then the key "12": the root takes both, as their first digit names its child 1; they wait in
    // the buffer of the root:
    tree.put(s("10"), s("a")).unwrap();
    tree.put(s("12"), s("b")).unwrap();
    assert_eq!(
        buffered(tree.trie.root.as_ref()).buffer,
        vec![(s("10"), s("a")), (s("12"), s("b"))]
    );

    // flushing pushes "10" into child 1, which then rejects "12", as its second digit names no child:
    assert_eq!(tree.flush_all_buffers(), rejected);

    // "10" is found exactly once, and "12" is still at the front of the buffer of the root:
    assert_eq!(tree.get(&s("10")), Ok(vec![s("a")]));
    assert_eq!(
        buffered(tree.trie.root.as_ref()).buffer,
        vec![(s("12"), s("b"))]
    );

    // the next flush fails again and changes nothing:
    assert_eq!(tree.flush_all_buffers(), rejected);
    assert_eq!(tree.get(&s("10")), Ok(vec![s("a")]));
    assert_eq!(
        buffered(tree.trie.root.as_ref()).buffer,
        vec![(s("12"), s("b"))]
    );
}

/// Puts the values "a", "b" and "c" under the key `key`, with values of the key `filler` in between, so that "a" lands
/// in a leaf, "b" in the buffer of child 1 of the root and "c" in the buffer of the root; checks that a lookup returns
/// them in this order, before and after all buffers are flushed.
///
/// `tree` is an empty tree with two levels of buffered inner nodes, `key` a key that the tree routes to child 1 of the
/// root and on to leaf 1 of that child, and `filler` a key that the tree routes to child 0 of the root.
fn check_values_of_a_key_come_back_in_insertion_order(
    mut tree: ChristmasTree<Vector, String>,
    key: Vector,
    filler: Vector,
) {
    // let the root buffer 2 pairs and each of its children 1 pair, so that a few puts fill the buffers:
    let root: &mut BufferedInnerNode<Vector, String> = buffered_mut(tree.trie.root.as_mut());
    root.max_buffer_size = 2;
    for child in &mut root.inner.children {
        buffered_mut(child.as_mut()).max_buffer_size = 1;
    }

    // put the values of the key with filler values in between: the puts of "y" and "z" find the buffer of the root
    // full and flush it, so first "a" and then "b" move into child 1, where "b" pushes "a" on into the leaf:
    let pairs: [(Vector, &str); 6] = [
        (key, "a"),
        (filler, "x"),
        (filler, "y"),
        (key, "b"),
        (filler, "z"),
        (key, "c"),
    ];
    for (k, v) in pairs {
        tree.put(k, s(v)).unwrap();
    }

    // "a" is in leaf 1 of child 1, "b" in the buffer of child 1 and "c" in the buffer of the root:
    let root: &BufferedInnerNode<Vector, String> = buffered(tree.trie.root.as_ref());
    let child: &BufferedInnerNode<Vector, String> = buffered(root.inner.children[1].as_ref());
    let leaf: Rc<RefCell<LeafNode<Vector, String>>> = leaf(child.inner.children[1].as_ref());
    assert_eq!(leaf.borrow().values, vec![(key, s("a"))]);
    assert_eq!(child.buffer, vec![(key, s("b"))]);
    assert_eq!(root.buffer, vec![(filler, s("z")), (key, s("c"))]);

    // a lookup returns the values in the order they were put:
    assert_eq!(tree.get(&key), Ok(vec![s("a"), s("b"), s("c")]));

    // after flushing, all three values are in the leaf, and a lookup returns them in the same order:
    tree.flush_all_buffers().unwrap();
    assert_eq!(
        leaf.borrow().values,
        vec![(key, s("a")), (key, s("b")), (key, s("c"))]
    );
    assert_eq!(tree.get(&key), Ok(vec![s("a"), s("b"), s("c")]));
}

/// A lookup returns the values of a key in the order they were put, wherever they wait: in a leaf, in the buffer of a
/// child or in the buffer of the root; here the sub-triangles route the keys.
#[test]
fn test_values_of_a_key_routed_by_sub_triangles_come_back_in_insertion_order() {
    // build a tree with two levels of buffered inner nodes over the triangle, with 4 children each:
    let tree: ChristmasTree<Vector, String> =
        new_tree(4, triangle(), None, 2, NodeConfig::Buffered);

    // the key (150, 250) lies in the top sub-triangle (child 1) on both levels, the filler (50, 20) in the lower-left
    // one (child 0):
    check_values_of_a_key_come_back_in_insertion_order(
        tree,
        Vector::new(150.0, 250.0),
        Vector::new(50.0, 20.0),
    );
}

/// A lookup returns the values of a key in the order they were put, wherever they wait: in a leaf, in the buffer of a
/// child or in the buffer of the root; here a key mapping routes the keys.
#[test]
fn test_values_of_a_key_routed_by_a_key_mapping_come_back_in_insertion_order() {
    // build a tree with two levels of buffered inner nodes with 2 children each, routed by the binary digits of x:
    let tree: ChristmasTree<Vector, String> = new_tree(
        2,
        triangle(),
        Some(Rc::new(BinaryDigitsOfXMapping)),
        2,
        NodeConfig::Buffered,
    );

    // 6 is 110 in binary, so the key (6, 0) goes to child 1 and on to its leaf 1; 1 is 001, so the filler (1, 0) goes
    // to child 0:
    check_values_of_a_key_come_back_in_insertion_order(
        tree,
        Vector::new(6.0, 0.0),
        Vector::new(1.0, 0.0),
    );
}
