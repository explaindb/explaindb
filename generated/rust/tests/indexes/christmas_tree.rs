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

//! Rust-only tests of the Christmas tree (Python: `system/indexes/christmas_tree.py`, whose printed text, default
//! configuration and kinds of nodes have no Python tests).

use std::cell::RefCell;
use std::fmt;
use std::hash::Hash;
use std::rc::Rc;

use explaindb::StoreError;
use explaindb::indexes::christmas_tree::BufferedInnerNode;
use explaindb::indexes::christmas_tree::ChristmasTree;
use explaindb::indexes::christmas_tree::ChristmasTreeInnerNodeFactory;
use explaindb::indexes::christmas_tree::ChristmasTreeLeafFactory;
use explaindb::indexes::christmas_tree::CrystalBallBufferedInnerNode;
use explaindb::indexes::christmas_tree::DEFAULT_MAX_BUFFER_SIZE;
use explaindb::indexes::christmas_tree::NodeConfig;
use explaindb::indexes::christmas_tree::as_buffered;
use explaindb::indexes::christmas_tree::as_buffered_mut;
use explaindb::indexes::christmas_tree::as_crystal_ball;
use explaindb::indexes::christmas_tree::as_crystal_ball_mut;
use explaindb::indexes::radix_trie::AbstractNode;
use explaindb::indexes::radix_trie::KeyMapping;
use explaindb::indexes::radix_trie::LeafNode;
use explaindb::indexes::radix_trie::PrefixDigitMapping;
use explaindb::indexes::utils::Descriptor;
use explaindb::indexes::utils::Triangle;
use explaindb::indexes::utils::Vector;

/// Returns the string `text` as a `String`, for the keys and values of the tests.
fn s(text: &str) -> String {
    text.to_string()
}

/// Returns a new triangle with the corners (0, 0), (300, 0) and (150, 300), the triangle of every test with points as
/// keys, as the shared descriptor that a tree takes.
fn triangle() -> Rc<dyn Descriptor<Vector>> {
    Rc::new(Triangle::new(
        Vector::new(0.0, 0.0),
        Vector::new(300.0, 0.0),
        Vector::new(150.0, 300.0),
    ))
}

/// Returns a new Christmas tree over `triangle` with `children_per_inner_node` children per inner node, the key
/// mapping `key_mapping`, `number_of_inner_node_levels` inner node levels, inner nodes of the kind `config` and the
/// leaf factory of the Christmas tree.
fn new_tree<K, V>(
    children_per_inner_node: usize,
    triangle: Rc<dyn Descriptor<K>>,
    key_mapping: Option<Rc<dyn KeyMapping<K>>>,
    number_of_inner_node_levels: usize,
    config: NodeConfig,
) -> ChristmasTree<K, V>
where
    K: PartialEq + Clone + Hash + fmt::Display + fmt::Debug + 'static,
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

/// Returns the node `node` as a buffered inner node, or panics if it is none; for a crystal-ball node it is the node's
/// part `buffered`.
fn buffered<K: 'static, V: 'static>(node: &dyn AbstractNode<K, V>) -> &BufferedInnerNode<K, V> {
    as_buffered(node).expect("a buffered inner node")
}

/// Returns the node `node` as a crystal-ball node, or panics if it is none.
fn crystal_ball<K: 'static, V: 'static>(
    node: &dyn AbstractNode<K, V>,
) -> &CrystalBallBufferedInnerNode<K, V> {
    as_crystal_ball(node).expect("a crystal-ball node")
}

/// Returns the leaves below the node `node` from left to right.
fn leaves<K: 'static, V: 'static>(
    node: &dyn AbstractNode<K, V>,
) -> Vec<Rc<RefCell<LeafNode<K, V>>>> {
    if let Some(leaf) = node.as_leaf() {
        return vec![Rc::clone(leaf)];
    }
    node.as_inner()
        .expect("an inner node")
        .children
        .iter()
        .flat_map(|child| leaves(child.as_ref()))
        .collect()
}

/// Returns the pairs stored in the leaves of the tree `tree`, one list per leaf from left to right.
fn pairs_in_the_leaves(tree: &ChristmasTree<Vector, String>) -> Vec<Vec<(Vector, String)>> {
    leaves(tree.trie.root.as_ref())
        .iter()
        .map(|leaf| leaf.borrow().values.clone())
        .collect()
}

/// Returns key number `i` of the tests: a point in sub-triangle i % 4 of the triangle (0, 0), (300, 0), (150, 300),
/// moved up by i, so that no two keys are equal. Keys 0 to 30 lie inside their sub-triangles, so a tree with 4 children
/// per inner node puts key i into child i % 4 of its root.
fn key(i: usize) -> Vector {
    // one point in each sub-triangle, in the order of the children (lower-left, top, lower-right, centre):
    let points: [Vector; 4] = [
        Vector::new(50.0, 20.0),
        Vector::new(150.0, 250.0),
        Vector::new(250.0, 20.0),
        Vector::new(150.0, 100.0),
    ];
    points[i % 4] + Vector::new(0.0, i as f64)
}

/// A descriptor of all strings: it contains every string and splits into four copies of itself. It stands in for the
/// triangle of a Christmas tree with string keys, which needs a descriptor (a `Triangle` describes points only).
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

// The text of the nodes and of the tree:

/// The text of a buffered inner node is the text of its inner part, followed by the line `Buffer:` and one line
/// `key -> value` per buffered pair, the oldest pair first; the indent comes before each of these lines, and an empty
/// buffer gives the line `Buffer:` alone.
///
/// Would fail if the text left out the inner part or the buffer, wrote the pairs in another order or format, or put
/// no indent before the lines of the buffer.
#[test]
fn show_text_of_a_buffered_node_writes_its_buffer_below_its_inner_part() {
    // build a tree whose root is a buffered node with four leaves; its buffer is empty at first:
    let mut tree: ChristmasTree<Vector, String> =
        new_tree(4, triangle(), None, 1, NodeConfig::Buffered);
    let inner_text: String = tree.trie.root.as_inner().unwrap().show_text("");
    assert!(inner_text.starts_with("InnerNode {\n"));
    assert_eq!(
        tree.trie.root.show_text(""),
        format!("{inner_text}Buffer:\n")
    );

    // buffer two pairs; the text lists them below the inner part, in the order of the puts:
    tree.put(Vector::new(150.0, 100.0), s("a")).unwrap();
    tree.put(Vector::new(50.0, 20.0), s("b")).unwrap();
    let inner_text: String = tree.trie.root.as_inner().unwrap().show_text("");
    assert_eq!(
        tree.trie.root.show_text(""),
        format!("{inner_text}Buffer:\n  (150, 100) -> a\n  (50, 20) -> b\n")
    );

    // with an indent, the indent comes before every line of the buffer as well:
    let inner_text: String = tree.trie.root.as_inner().unwrap().show_text("\t");
    assert_eq!(
        tree.trie.root.show_text("\t"),
        format!("{inner_text}\tBuffer:\n\t  (150, 100) -> a\n\t  (50, 20) -> b\n")
    );
}

/// The text of a crystal-ball node is the text of its buffered part, followed by the line `Poor man's bloom filter:`
/// and a line with the 142 bits of the filter, written as Rust writes a list of `bool` (`[false, ..., true, ...]`) in
/// the order of the field; after one put exactly one bit is `true`. The indent comes before both lines.
///
/// Would fail if the text left out the buffer or the filter, or wrote the bits in another form or order.
#[test]
fn show_text_of_a_crystal_ball_node_writes_its_filter_below_its_buffer() {
    // build a tree whose root is a crystal-ball node and put one pair, which waits in its buffer:
    let mut tree: ChristmasTree<Vector, String> =
        new_tree(4, triangle(), None, 1, NodeConfig::CrystalBall);
    tree.put(Vector::new(150.0, 100.0), s("a")).unwrap();
    let root: &dyn AbstractNode<Vector, String> = tree.trie.root.as_ref();

    // the text begins with the text of the buffered part, which ends with the buffered pair:
    let buffered_text: String = buffered(root).show_text("");
    assert!(buffered_text.ends_with("Buffer:\n  (150, 100) -> a\n"));
    let text: String = root.show_text("");
    let filter_text: &str = text
        .strip_prefix(buffered_text.as_str())
        .expect("the text of the buffered part first");

    // then come the heading of the filter and one line with its 142 bits, one of them true:
    let bits: Vec<&str> = filter_text
        .strip_prefix("Poor man's bloom filter:\n  [")
        .and_then(|rest| rest.strip_suffix("]\n"))
        .expect("the heading and the line of the bits")
        .split(", ")
        .collect();
    assert_eq!(bits.len(), 142);
    assert_eq!(bits.iter().filter(|bit| **bit == "true").count(), 1);
    assert_eq!(bits.iter().filter(|bit| **bit == "false").count(), 141);

    // the true bit of the text is the set bit of the filter:
    let expected: Vec<&str> = crystal_ball(root)
        .poor_mans_bloom_filter
        .iter()
        .map(|bit| if *bit { "true" } else { "false" })
        .collect();
    assert_eq!(bits, expected);

    // with an indent, the indent comes before both lines of the filter as well:
    assert!(root.show_text("\t").ends_with(&format!(
        "\tBuffer:\n\t  (150, 100) -> a\n\tPoor man's bloom filter:\n\t  [{}]\n",
        expected.join(", ")
    )));
}

/// The text of a Christmas tree is the line `Christmas tree:`, the triangle, and the text of its radix trie, which
/// writes the root with the root's own text, so a buffered root shows its buffer.
///
/// Would fail if the tree left out the heading or the triangle, or wrote the root as a plain inner node.
#[test]
fn display_of_a_christmas_tree_writes_the_triangle_and_then_the_radix_trie() {
    // build a tree whose root is a buffered node and put one pair, which waits in its buffer:
    let mut tree: ChristmasTree<Vector, String> =
        new_tree(4, triangle(), None, 1, NodeConfig::Buffered);
    tree.put(Vector::new(150.0, 100.0), s("a")).unwrap();

    // the heading and the triangle come first, then the text of the radix trie:
    let text: String = format!("{tree}");
    assert_eq!(
        text,
        format!(
            "Christmas tree:\n∆((0, 0), (300, 0), (150, 300))\n{}",
            tree.trie
        )
    );
    assert!(text.starts_with(
        "Christmas tree:\n∆((0, 0), (300, 0), (150, 300))\nRadixTrie:\n\tInnerNode {\n"
    ));

    // the radix trie writes the root, indented by a tab, with its buffer:
    assert!(text.ends_with("\t}\n\tBuffer:\n\t  (150, 100) -> a\n"));
}

// The leaves of a Christmas tree:

/// The leaf factory of the Christmas tree chains the leaves of a tree from left to right, also across inner nodes: the
/// first leaf has no left sibling, and every other leaf links to the leaf before it (Python checks the chain in a test
/// that draws it, which is not ported).
///
/// Would fail if the factory ignored the previous leaf, or the build passed another leaf as the previous one.
#[test]
fn leaves_of_a_christmas_tree_form_a_chain_from_left_to_right() {
    for config in [
        NodeConfig::Inner,
        NodeConfig::Buffered,
        NodeConfig::CrystalBall,
    ] {
        // build a tree with two inner node levels, i.e. 16 leaves below 4 inner nodes:
        let tree: ChristmasTree<Vector, String> = new_tree(4, triangle(), None, 2, config);
        let all_leaves: Vec<Rc<RefCell<LeafNode<Vector, String>>>> =
            leaves(tree.trie.root.as_ref());
        assert_eq!(all_leaves.len(), 16, "{config:?}");

        // the first leaf starts the chain:
        assert!(all_leaves[0].borrow().left_sibling.is_none(), "{config:?}");

        // every other leaf links to the leaf before it, also across inner nodes:
        for (index, pair) in all_leaves.windows(2).enumerate() {
            let left_sibling: Option<Rc<RefCell<LeafNode<Vector, String>>>> = pair[1]
                .borrow()
                .left_sibling
                .as_ref()
                .and_then(|link| link.upgrade());
            assert!(
                left_sibling.is_some_and(|left| Rc::ptr_eq(&left, &pair[0])),
                "{config:?}: leaf {}",
                index + 1
            );
        }
    }
}

// The configuration of the inner node factory:

/// The default configuration is plain inner nodes, also for the default inner node factory, whose tree then has a
/// plain inner node as its root.
///
/// Would fail if the default were buffered or crystal-ball nodes.
#[test]
fn node_config_and_inner_node_factory_default_to_plain_inner_nodes() {
    // the configuration and the factory default to plain inner nodes:
    assert_eq!(NodeConfig::default(), NodeConfig::Inner);
    let factory: ChristmasTreeInnerNodeFactory = ChristmasTreeInnerNodeFactory::default();
    assert_eq!(factory.config, NodeConfig::Inner);

    // a tree with one inner node level built by the default factory has a plain inner node as its root:
    let tree: ChristmasTree<Vector, String> = ChristmasTree::new(
        4,
        triangle(),
        None,
        1,
        Box::new(factory),
        Box::new(ChristmasTreeLeafFactory),
    );
    assert!(tree.trie.root.as_inner().is_some());
    assert!(as_buffered(tree.trie.root.as_ref()).is_none());
}

/// The buffered and crystal-ball nodes of the factory hold `DEFAULT_MAX_BUFFER_SIZE` (30) pairs in their buffer: the
/// first 30 puts into a tree with one inner node level stay in the buffer of the root, and the 31st put flushes these
/// 30 pairs into the leaves and buffers the new pair; the tree and the root count all 31 pairs.
///
/// Would fail if the factory gave the nodes another buffer size, or a full buffer were flushed one put too early or too
/// late.
#[test]
fn buffered_nodes_of_the_factory_flush_their_buffer_at_the_thirty_first_put() {
    assert_eq!(DEFAULT_MAX_BUFFER_SIZE, 30);
    for config in [NodeConfig::Buffered, NodeConfig::CrystalBall] {
        // build a tree whose root is a buffered node of the factory, with four leaves:
        let mut tree: ChristmasTree<Vector, String> = new_tree(4, triangle(), None, 1, config);
        let root: &BufferedInnerNode<Vector, String> = buffered(tree.trie.root.as_ref());
        assert_eq!(root.max_buffer_size, DEFAULT_MAX_BUFFER_SIZE, "{config:?}");

        // put 30 keys: they all wait in the buffer of the root, and the leaves are empty:
        for i in 0..30 {
            tree.put(key(i), i.to_string()).unwrap();
        }
        assert_eq!(
            buffered(tree.trie.root.as_ref()).buffer.len(),
            30,
            "{config:?}"
        );
        assert_eq!(pairs_in_the_leaves(&tree), vec![vec![]; 4], "{config:?}");

        // the 31st put flushes the 30 keys into the leaves of their sub-triangles; the new key waits in the buffer:
        tree.put(key(30), s("30")).unwrap();
        assert_eq!(
            buffered(tree.trie.root.as_ref()).buffer,
            vec![(key(30), s("30"))],
            "{config:?}"
        );
        let sizes: Vec<usize> = pairs_in_the_leaves(&tree).iter().map(Vec::len).collect();
        assert_eq!(sizes, vec![8, 8, 7, 7], "{config:?}");

        // the tree and the root count all 31 keys, and a flushed key is found in its leaf:
        assert_eq!(tree.size(), 31, "{config:?}");
        assert_eq!(tree.trie.root.size(), 31, "{config:?}");
        assert_eq!(tree.get(&key(0)), Ok(vec![s("0")]), "{config:?}");
    }
}

// Flushing a tree without buffers:

/// `flush_all_buffers` of a tree whose root is a plain inner node or a leaf returns `Ok(())` and changes nothing: the
/// leaves hold the same pairs, and the size and the lookups are the same. A tree without inner node levels has a leaf
/// as its root even if its factory makes buffered nodes.
///
/// Would fail if the flush expected a buffered root, or changed the leaves of a tree without buffers.
#[test]
fn flush_all_buffers_of_a_tree_without_a_buffered_root_changes_nothing() {
    for (config, levels) in [
        (NodeConfig::Inner, 1),
        (NodeConfig::Inner, 0),
        (NodeConfig::Buffered, 0),
    ] {
        // build the tree and put 5 keys, which go straight into the leaves:
        let mut tree: ChristmasTree<Vector, String> = new_tree(4, triangle(), None, levels, config);
        assert!(as_buffered(tree.trie.root.as_ref()).is_none());
        for i in 0..5 {
            tree.put(key(i), i.to_string()).unwrap();
        }
        let pairs_before: Vec<Vec<(Vector, String)>> = pairs_in_the_leaves(&tree);

        // the flush succeeds and leaves the pairs where they are:
        assert_eq!(tree.flush_all_buffers(), Ok(()), "{config:?}, {levels}");
        assert_eq!(
            pairs_in_the_leaves(&tree),
            pairs_before,
            "{config:?}, {levels}"
        );

        // the tree counts and finds the same keys as before:
        assert_eq!(tree.size(), 5, "{config:?}, {levels}");
        for i in 0..5 {
            assert_eq!(
                tree.get(&key(i)),
                Ok(vec![i.to_string()]),
                "{config:?}, {levels}"
            );
        }
    }
}

// The kinds of nodes: as_buffered and as_crystal_ball:

/// `as_buffered` and `as_crystal_ball` and their variants for changes return a node exactly for the kinds of root
/// that they name: neither for a plain inner node nor for a leaf, only `as_buffered` for a buffered node, and both for
/// a crystal-ball node.
///
/// Would fail if a function took a node of another kind for its own, or a variant for changes disagreed with the
/// shared one.
#[test]
fn as_buffered_and_as_crystal_ball_recognize_the_kind_of_the_root() {
    // the configuration and the number of inner node levels of each tree, and whether its root is a buffered node and
    // a crystal-ball node; without inner node levels, the root is a leaf:
    let cases: [(NodeConfig, usize, bool, bool); 4] = [
        (NodeConfig::Inner, 1, false, false),
        (NodeConfig::CrystalBall, 0, false, false),
        (NodeConfig::Buffered, 1, true, false),
        (NodeConfig::CrystalBall, 1, true, true),
    ];
    for (config, levels, is_buffered, is_crystal_ball) in cases {
        let mut tree: ChristmasTree<Vector, String> = new_tree(4, triangle(), None, levels, config);
        assert_eq!(tree.trie.root.as_leaf().is_some(), levels == 0);

        // the shared variants:
        let root: &dyn AbstractNode<Vector, String> = tree.trie.root.as_ref();
        assert_eq!(
            as_buffered(root).is_some(),
            is_buffered,
            "{config:?}, {levels}"
        );
        assert_eq!(
            as_crystal_ball(root).is_some(),
            is_crystal_ball,
            "{config:?}, {levels}"
        );

        // the variants for changes:
        let root: &mut dyn AbstractNode<Vector, String> = tree.trie.root.as_mut();
        assert_eq!(
            as_buffered_mut(root).is_some(),
            is_buffered,
            "{config:?}, {levels}"
        );
        assert_eq!(
            as_crystal_ball_mut(root).is_some(),
            is_crystal_ball,
            "{config:?}, {levels}"
        );
    }
}

/// `as_buffered` of a crystal-ball node returns the node's part `buffered`, with the node's buffer; `as_buffered_mut`
/// returns the same node as `as_buffered`, for a buffered and a crystal-ball root, so a change through it shows through
/// `as_buffered`, and a change through `as_crystal_ball_mut` shows through `as_buffered` as well.
///
/// Would fail if `as_buffered` of a crystal-ball node returned another node than its part, or a variant for changes
/// returned a copy or another node.
#[test]
fn as_buffered_of_a_crystal_ball_node_is_its_buffered_part() {
    // build a tree whose root is a crystal-ball node and put one pair, which waits in its buffer:
    let mut tree: ChristmasTree<Vector, String> =
        new_tree(4, triangle(), None, 1, NodeConfig::CrystalBall);
    tree.put(Vector::new(150.0, 100.0), s("a")).unwrap();

    // as_buffered gives the very part buffered of the crystal-ball node, with the buffered pair:
    let root: &dyn AbstractNode<Vector, String> = tree.trie.root.as_ref();
    assert!(std::ptr::eq(buffered(root), &crystal_ball(root).buffered));
    assert_eq!(
        buffered(root).buffer,
        vec![(Vector::new(150.0, 100.0), s("a"))]
    );

    // a change through as_crystal_ball_mut shows through as_buffered:
    as_crystal_ball_mut(tree.trie.root.as_mut())
        .expect("a crystal-ball node")
        .buffered
        .max_buffer_size = 7;
    assert_eq!(buffered(tree.trie.root.as_ref()).max_buffer_size, 7);

    // for a buffered and a crystal-ball root, a change through as_buffered_mut shows through as_buffered:
    for config in [NodeConfig::Buffered, NodeConfig::CrystalBall] {
        let mut tree: ChristmasTree<Vector, String> = new_tree(4, triangle(), None, 1, config);
        as_buffered_mut(tree.trie.root.as_mut())
            .expect("a buffered inner node")
            .max_buffer_size = 5;
        assert_eq!(
            buffered(tree.trie.root.as_ref()).max_buffer_size,
            5,
            "{config:?}"
        );
    }
}

/// The `get` of the buffered part of a crystal-ball node skips the filter: in a fresh node, whose filter bits are all
/// unset, the part routes a key outside the triangle and returns the error, while the node itself answers from its
/// filter, with nothing.
///
/// Would fail if the part consulted the filter of its crystal-ball node, or the node skipped its own filter.
#[test]
fn get_through_the_buffered_part_of_a_crystal_ball_node_skips_the_filter() {
    // build a tree whose root is a fresh crystal-ball node, whose filter has no bit set:
    let tree: ChristmasTree<Vector, String> =
        new_tree(4, triangle(), None, 1, NodeConfig::CrystalBall);
    let root: &dyn AbstractNode<Vector, String> = tree.trie.root.as_ref();
    assert_eq!(crystal_ball(root).poor_mans_bloom_filter, vec![false; 142]);

    // the node itself finds nothing for the point (-1, -1), while its buffered part routes it and finds no child:
    let outside: Vector = Vector::new(-1.0, -1.0);
    assert_eq!(root.get(&outside, 0), Ok(vec![]));
    assert_eq!(
        buffered(root).get(&outside, 0),
        Err(StoreError::NoChildForKey(s(
            "Key (-1, -1) not contained in any child descriptor"
        )))
    );
}

/// The `put` of the buffered part of a crystal-ball node skips the filter as well: the pair waits in the buffer, but
/// its filter bit stays unset, so the node itself does not find it, while the part does.
///
/// Would fail if the part set the filter bit of its crystal-ball node.
#[test]
fn put_through_the_buffered_part_of_a_crystal_ball_node_sets_no_filter_bit() {
    // build a tree whose root is a crystal-ball node and put a pair through its buffered part:
    let mut tree: ChristmasTree<Vector, String> =
        new_tree(4, triangle(), None, 1, NodeConfig::CrystalBall);
    let key: Vector = Vector::new(150.0, 100.0);
    as_buffered_mut(tree.trie.root.as_mut())
        .expect("a buffered inner node")
        .put(key, s("a"), 0)
        .unwrap();

    // the pair waits in the buffer, but no filter bit is set:
    let root: &dyn AbstractNode<Vector, String> = tree.trie.root.as_ref();
    assert_eq!(buffered(root).buffer, vec![(key, s("a"))]);
    assert_eq!(crystal_ball(root).poor_mans_bloom_filter, vec![false; 142]);

    // so the node itself finds nothing, and its buffered part finds the value in the buffer:
    assert_eq!(root.get(&key, 0), Ok(vec![]));
    assert_eq!(buffered(root).get(&key, 0), Ok(vec![s("a")]));
}

// Creating a crystal-ball node, and its keys:

/// A crystal-ball node needs room for at least one pair: a maximum buffer size of 0 returns an error, as for a
/// buffered node; a new node with room for one pair has an empty buffer and a filter of 142 unset bits.
///
/// Would fail if the crystal-ball node skipped the check of the buffered node, or started with another filter.
#[test]
fn crystal_ball_node_needs_room_for_one_pair_and_starts_with_an_empty_filter() {
    // a buffer without room is rejected:
    let error: Option<StoreError> =
        CrystalBallBufferedInnerNode::<Vector, String>::new(None, Some(triangle()), 0).err();
    assert_eq!(
        error,
        Some(StoreError::InvalidConfiguration(s(
            "max_buffer_size must be at least 1, but is 0"
        )))
    );

    // a node with room for one pair starts with an empty buffer and 142 unset filter bits:
    let node: CrystalBallBufferedInnerNode<Vector, String> =
        CrystalBallBufferedInnerNode::new(None, Some(triangle()), 1).unwrap();
    assert_eq!(node.buffered.max_buffer_size, 1);
    assert_eq!(node.buffered.buffer, vec![]);
    assert_eq!(node.poor_mans_bloom_filter_size, 142);
    assert_eq!(node.poor_mans_bloom_filter, vec![false; 142]);
}

/// A crystal-ball tree takes keys of every type that implements `Hash`, such as strings (Python's filter hashes only
/// vectors, with `my_hash`): a tree with string keys, routed by their digits, takes the key "1", sets one filter bit
/// for it and finds its value.
///
/// Would fail if the filter of a node with string keys set no bit, or the lookup of a string key skipped the value.
#[test]
fn crystal_ball_tree_with_string_keys_takes_and_finds_a_key() {
    // build a tree with one level of crystal-ball nodes and 2 children, routed by the digits of the key; a Christmas
    // tree needs a descriptor, which the mapping does not use:
    let mut tree: ChristmasTree<String, String> = new_tree(
        2,
        Rc::new(EveryString),
        Some(Rc::new(PrefixDigitMapping)),
        1,
        NodeConfig::CrystalBall,
    );
    tree.put(s("1"), s("a")).unwrap();

    // the pair waits in the buffer of the root, and its filter bit is set, the only one:
    let root: &dyn AbstractNode<String, String> = tree.trie.root.as_ref();
    assert_eq!(buffered(root).buffer, vec![(s("1"), s("a"))]);
    assert!(crystal_ball(root).might_contain(&s("1")));
    let set_bits: usize = crystal_ball(root)
        .poor_mans_bloom_filter
        .iter()
        .filter(|bit| **bit)
        .count();
    assert_eq!(set_bits, 1);

    // the tree finds the value under its key:
    assert_eq!(tree.get(&s("1")), Ok(vec![s("a")]));
}

/// A key mapping of the tests that routes a point by the binary digits of its x coordinate, an integer from 0 to 3:
/// the inner node on level 0 takes the first digit, the one on level 1 the second. So the point (x, 0) goes into the
/// leaf numbered x, counted from 0 at the left, in a trie with 2 children per inner node and 2 inner node levels.
struct BinaryDigitsOfX;

impl KeyMapping<Vector> for BinaryDigitsOfX {
    /// See [`KeyMapping::map`].
    ///
    /// # Panics
    ///
    /// If the x coordinate of the key is 4 or more, or the level is 2 or more.
    fn map(&self, key: &Vector, level: usize) -> Result<usize, StoreError> {
        // the cast truncates x to a whole number, and makes a negative x or NaN 0:
        let x: usize = key.x() as usize;
        assert!(x < 4 && level < 2);
        Ok((x >> (1 - level)) & 1)
    }
}

/// A crystal-ball node flushes its buffer as a buffered node does (Python: the method `flush_all_buffers` it inherits
/// from `BufferedInnerNode`): the pairs move into the buffers of its children, which flush them one level deeper into
/// their leaves; a node flushed on its own routes the keys by the level it is given; and the filter keeps the bits of
/// the flushed keys, so the node still finds them.
///
/// Would fail if the crystal-ball node flushed only its own buffer, or ignored its level, or if the flush cleared the
/// filter.
#[test]
fn crystal_ball_node_flushes_its_buffer_and_keeps_its_filter() {
    // a tree with two levels of crystal-ball nodes and 2 children each, routed by the binary digits of x; the keys
    // (0, 0) to (3, 0) wait in the buffer of the root:
    let mut tree: ChristmasTree<Vector, String> = new_tree(
        2,
        triangle(),
        Some(Rc::new(BinaryDigitsOfX)),
        2,
        NodeConfig::CrystalBall,
    );
    for x in 0..4 {
        tree.put(Vector::new(x as f64, 0.0), x.to_string()).unwrap();
    }
    let filter: Vec<bool> = crystal_ball(tree.trie.root.as_ref())
        .poor_mans_bloom_filter
        .clone();

    // flush the root through the method of the crystal-ball node; its buffer is empty and its filter unchanged then:
    let root: &mut CrystalBallBufferedInnerNode<Vector, String> =
        as_crystal_ball_mut(tree.trie.root.as_mut()).expect("a crystal-ball node");
    root.flush_all_buffers(0).unwrap();
    assert!(root.buffered.buffer.is_empty());
    assert_eq!(root.poor_mans_bloom_filter, filter);

    // the children flushed their buffers as well: the key (x, 0) is in leaf x, and the tree finds every value:
    let all_leaves: Vec<Rc<RefCell<LeafNode<Vector, String>>>> = leaves(tree.trie.root.as_ref());
    for (x, leaf) in all_leaves.iter().enumerate() {
        assert_eq!(
            leaf.borrow().values,
            vec![(Vector::new(x as f64, 0.0), x.to_string())]
        );
        assert_eq!(
            tree.get(&Vector::new(x as f64, 0.0)),
            Ok(vec![x.to_string()])
        );
    }

    // put (2, 0) and (3, 0) once more, straight into child 1 of the root, and flush that child on its own, on level
    // 1: the second digit of x sends (2, 0) into its leaf 0 and (3, 0) into its leaf 1:
    let root: &mut CrystalBallBufferedInnerNode<Vector, String> =
        as_crystal_ball_mut(tree.trie.root.as_mut()).expect("a crystal-ball node");
    let child: &mut CrystalBallBufferedInnerNode<Vector, String> =
        as_crystal_ball_mut(root.buffered.inner.children[1].as_mut()).expect("a crystal-ball node");
    child.put(Vector::new(2.0, 0.0), s("b2"), 1).unwrap();
    child.put(Vector::new(3.0, 0.0), s("b3"), 1).unwrap();
    child.flush_all_buffers(1).unwrap();
    assert_eq!(
        all_leaves[2].borrow().values,
        vec![
            (Vector::new(2.0, 0.0), s("2")),
            (Vector::new(2.0, 0.0), s("b2"))
        ]
    );
    assert_eq!(
        all_leaves[3].borrow().values,
        vec![
            (Vector::new(3.0, 0.0), s("3")),
            (Vector::new(3.0, 0.0), s("b3"))
        ]
    );
}
