// Code generated from system/indexes/radix_trie.py, system/indexes/utils.py. DO NOT EDIT.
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

//! Rust-only tests of the radix trie, its key mappings and the vectors and triangles of its descriptors (Python:
//! `system/indexes/radix_trie.py` and `system/indexes/utils.py`): cases that the translated tests of
//! `test_radix_trie.py`, `test_utils.py` and `test_indexing.py` do not check.

use std::cell::Cell;
use std::cell::RefCell;
use std::panic::AssertUnwindSafe;
use std::panic::catch_unwind;
use std::rc::Rc;
use std::rc::Weak;

use explaindb::RadixTrie;
use explaindb::StoreError;
use explaindb::indexes::radix_trie::AbstractNode;
use explaindb::indexes::radix_trie::BitSliceMapping;
use explaindb::indexes::radix_trie::DefaultInnerNodeFactory;
use explaindb::indexes::radix_trie::DefaultLeafFactory;
use explaindb::indexes::radix_trie::InnerNode;
use explaindb::indexes::radix_trie::InnerNodeFactory;
use explaindb::indexes::radix_trie::KeyMapping;
use explaindb::indexes::radix_trie::LeafFactory;
use explaindb::indexes::radix_trie::LeafNode;
use explaindb::indexes::radix_trie::PrefixDigitMapping;
use explaindb::indexes::utils::Descriptor;
use explaindb::indexes::utils::Triangle;
use explaindb::indexes::utils::Vector;

/// A leaf of a trie with string keys and values, shared as the trie holds it.
type StringLeaf = Rc<RefCell<LeafNode<String, String>>>;

/// A key mapping of the tests that maps every point to the first child, on every level, so that a trie with a
/// descriptor does not need the descriptor to route a key.
struct FirstChildMapping;

impl KeyMapping<Vector> for FirstChildMapping {
    /// See [`KeyMapping::map`]: always the first child, 0.
    fn map(&self, _key: &Vector, _level: usize) -> Result<usize, StoreError> {
        Ok(0)
    }
}

/// Runs `operation` and returns the message of its panic, or `None` if it did not panic (a copy of the helper of
/// `test_adaptive_radix_tree.rs`).
fn panic_message<T>(operation: impl FnOnce() -> T) -> Option<String> {
    // AssertUnwindSafe: a test may use the trie again after a panic, which comes before the trie changes anything:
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

/// Returns the triangle of the tests with the corners (0, 0), (300, 0) and (150, 300): the corner A = (0, 0) and the
/// edges AB = (300, 0) and AC = (150, 300).
fn triangle() -> Triangle {
    Triangle::new(
        Vector::new(0.0, 0.0),
        Vector::new(300.0, 0.0),
        Vector::new(150.0, 300.0),
    )
}

/// Returns an empty radix trie of points with string values, with the triangle of the tests as descriptor, the key
/// mapping `key_mapping` (`None`: the child descriptors route a key), `children_per_inner_node` children per inner
/// node, `number_of_inner_node_levels` inner node levels and the default factories.
fn triangle_trie(
    key_mapping: Option<Rc<dyn KeyMapping<Vector>>>,
    children_per_inner_node: usize,
    number_of_inner_node_levels: usize,
) -> RadixTrie<Vector, String> {
    RadixTrie::new(
        key_mapping,
        children_per_inner_node,
        Box::new(DefaultInnerNodeFactory),
        Box::new(DefaultLeafFactory),
        Some(Rc::new(triangle())),
        number_of_inner_node_levels,
    )
}

/// Returns an empty radix trie with string keys and values that routes by the digits of the key
/// (`PrefixDigitMapping`), with `children_per_inner_node` children per inner node, `number_of_inner_node_levels` inner
/// node levels, no descriptor and the default factories.
fn digit_trie(
    children_per_inner_node: usize,
    number_of_inner_node_levels: usize,
) -> RadixTrie<String, String> {
    RadixTrie::new(
        Some(Rc::new(PrefixDigitMapping)),
        children_per_inner_node,
        Box::new(DefaultInnerNodeFactory),
        Box::new(DefaultLeafFactory),
        None,
        number_of_inner_node_levels,
    )
}

/// Returns the leaves below `node` from left to right, each as the trie holds it; `node` itself if it is a leaf.
///
/// # Panics
///
/// If a node is neither a leaf nor an inner node.
fn leaves<K: 'static, V: 'static>(
    node: &dyn AbstractNode<K, V>,
) -> Vec<Rc<RefCell<LeafNode<K, V>>>> {
    // a leaf is its own only leaf:
    if let Some(leaf) = node.as_leaf() {
        return vec![Rc::clone(leaf)];
    }

    // an inner node has the leaves of its children, from left to right:
    let inner: &InnerNode<K, V> = node.as_inner().expect("a leaf or an inner node");
    inner
        .children
        .iter()
        .flat_map(|child| leaves(child.as_ref()))
        .collect()
}

// The vectors and the triangles of the descriptors:

/// Adding two vectors adds their coordinates, multiplying a vector by a number multiplies both coordinates by it, and
/// negating a vector negates both coordinates.
///
/// Would fail if an operation mixed up the two coordinates or changed only one of them.
#[test]
fn vector_adds_scales_and_negates_both_coordinates() {
    // the sum of (1, 2) and (3, 5), coordinate by coordinate:
    assert_eq!(
        Vector::new(1.0, 2.0) + Vector::new(3.0, 5.0),
        Vector::new(4.0, 7.0)
    );

    // (3, -4) times 0.5 and times -2:
    assert_eq!(Vector::new(3.0, -4.0) * 0.5, Vector::new(1.5, -2.0));
    assert_eq!(Vector::new(3.0, -4.0) * -2.0, Vector::new(-6.0, 8.0));

    // the negation of (3, -4):
    assert_eq!(-Vector::new(3.0, -4.0), Vector::new(-3.0, 4.0));
}

/// A vector writes itself as `(x, y)`, each coordinate as Rust writes an `f64`: a whole number without a decimal point,
/// other numbers with their decimals, a negative number with its sign.
///
/// Would fail if the coordinates were swapped, written with a fixed number of decimals, or without their sign.
#[test]
fn vector_writes_its_coordinates_as_rust_writes_an_f64() {
    assert_eq!(Vector::new(150.0, 100.0).to_string(), "(150, 100)");
    assert_eq!(Vector::new(0.5, -1.0).to_string(), "(0.5, -1)");
}

/// The vectors (0, 1) and (-0, 1) are equal and have the same `my_hash`, and so have (1, 0) and (1, -0); the different
/// vectors (1, 2) and (2, 1) have different `my_hash` values.
///
/// Would fail if `my_hash` hashed the bits of -0.0 as they are, which differ from those of 0.0, in either coordinate,
/// or if it combined the two coordinates in a way that ignores their order.
#[test]
fn equal_vectors_hash_alike_and_vectors_with_swapped_coordinates_do_not() {
    // a negative zero in either coordinate gives an equal vector with the same hash:
    for (zero, negative_zero) in [
        (Vector::new(0.0, 1.0), Vector::new(-0.0, 1.0)),
        (Vector::new(1.0, 0.0), Vector::new(1.0, -0.0)),
    ] {
        assert_eq!(zero, negative_zero);
        assert_eq!(zero.my_hash(), negative_zero.my_hash(), "{zero:?}");
    }

    // two vectors with the same coordinates in another order:
    assert_ne!(
        Vector::new(1.0, 2.0).my_hash(),
        Vector::new(2.0, 1.0).my_hash()
    );
}

/// A triangle writes itself as `∆` followed by its corner A and its two edges AB and AC, and has its centroid as
/// center: (150, 100) for the triangle of the tests, (160, 120) for the same triangle moved by (10, 20).
///
/// Would fail if the text named the corners B and C instead of the edges, or if the center were not the mean of the
/// three corners.
#[test]
fn triangle_writes_its_corner_and_edges_and_has_its_centroid_as_center() {
    // the triangle of the tests, whose corner A is the origin, so its edges equal the corners B and C:
    assert_eq!(triangle().to_string(), "∆((0, 0), (300, 0), (150, 300))");
    assert_eq!(triangle().center(), Vector::new(150.0, 100.0));

    // moved by (10, 20), the corner A moves, the edges stay:
    let moved: Triangle = Triangle::new(
        Vector::new(10.0, 20.0),
        Vector::new(300.0, 0.0),
        Vector::new(150.0, 300.0),
    );
    assert_eq!(moved.to_string(), "∆((10, 20), (300, 0), (150, 300))");
    assert_eq!(moved.center(), Vector::new(160.0, 120.0));
}

/// A triangle splits into four sub-triangles with half its edges, in the order lower-left, top, lower-right and centre;
/// the centre one starts at the middle of the edge BC and has the negated half edges, so it points down. Each
/// sub-triangle contains its own center, and so does the whole triangle.
///
/// Would fail if the order of the sub-triangles changed, which changes the leaf a key goes to, or if the centre one
/// pointed up and so covered the top sub-triangle, or had its corners in the other direction and so contained no point
/// inside it.
#[test]
fn triangle_splits_into_lower_left_top_lower_right_and_inverted_centre() {
    let sub_triangles: Vec<Rc<dyn Descriptor<Vector>>> = triangle().split_into_sub_descriptors();

    // the four sub-triangles, the centre one with negative edges (Rust writes -0.0 as -0, so its sign shows):
    let texts: Vec<String> = sub_triangles
        .iter()
        .map(|sub_triangle| sub_triangle.to_string())
        .collect();
    assert_eq!(
        texts,
        vec![
            "∆((0, 0), (150, 0), (75, 150))",
            "∆((75, 150), (150, 0), (75, 150))",
            "∆((150, 0), (150, 0), (75, 150))",
            "∆((225, 150), (-150, -0), (-75, -150))",
        ]
    );

    // the center of every sub-triangle lies in that sub-triangle and in the whole triangle:
    for sub_triangle in &sub_triangles {
        let center: Vector = sub_triangle.center();
        assert!(sub_triangle.contains(&center), "{sub_triangle}");
        assert!(triangle().contains(&center), "{sub_triangle}");
    }
}

/// A triangle contains the points inside it and on its border, its corners and the middle of each edge, and no point
/// outside: not (-1, -1) below the corner A, not (150, 301) above the corner C, and not a point just outside each of
/// the three edges.
///
/// Would fail if the test of one of the three edges were missing or looked at the wrong side of it, or if a point on
/// the border were left out.
#[test]
fn triangle_contains_its_inside_and_border_but_no_point_outside() {
    let triangle: Triangle = triangle();

    // the corners A, B and C, the middle of the edges AB, BC and CA, and the center:
    for point in [
        Vector::new(0.0, 0.0),
        Vector::new(300.0, 0.0),
        Vector::new(150.0, 300.0),
        Vector::new(150.0, 0.0),
        Vector::new(225.0, 150.0),
        Vector::new(75.0, 150.0),
        Vector::new(150.0, 100.0),
    ] {
        assert!(triangle.contains(&point), "{point}");
    }

    // outside of the corners A and C, and just outside of the edges AB, BC and CA, one at a time:
    for point in [
        Vector::new(-1.0, -1.0),
        Vector::new(150.0, 301.0),
        Vector::new(150.0, -1.0),
        Vector::new(226.0, 150.0),
        Vector::new(74.0, 150.0),
    ] {
        assert!(!triangle.contains(&point), "{point}");
    }
}

// A trie without key mapping, which routes a key by the descriptors:

/// A trie without key mapping, with the triangle as descriptor and one inner node level of 4 children, puts a point
/// into the leaf of the sub-triangle that contains it, and `get` finds it there.
///
/// Would fail if the inner node routed a key by another rule than its child descriptors, or if the leaves were attached
/// in another order than the sub-triangles.
#[test]
fn trie_without_key_mapping_puts_a_point_into_the_leaf_of_its_sub_triangle() {
    // one point inside each sub-triangle, in the order of the sub-triangles:
    let points: [(Vector, &str); 4] = [
        (Vector::new(75.0, 50.0), "lower-left"),
        (Vector::new(150.0, 200.0), "top"),
        (Vector::new(225.0, 50.0), "lower-right"),
        (Vector::new(150.0, 100.0), "centre"),
    ];
    let mut trie: RadixTrie<Vector, String> = triangle_trie(None, 4, 1);
    for (point, name) in points {
        trie.put(point, name.to_string()).unwrap();
    }

    // the leaf at the index of each sub-triangle holds its point, and get finds it:
    let root: &InnerNode<Vector, String> = trie.root.as_inner().unwrap();
    for (index, (point, name)) in points.iter().enumerate() {
        let leaf: &Rc<RefCell<LeafNode<Vector, String>>> = root.children[index].as_leaf().unwrap();
        assert_eq!(leaf.borrow().values, vec![(*point, name.to_string())]);
        assert_eq!(trie.get(point), Ok(vec![name.to_string()]));
    }
}

/// A point on the border of several sub-triangles goes into the leaf of the first one that contains it: (150, 0), a
/// corner of the lower-left, the lower-right and the centre sub-triangle, goes into leaf 0.
///
/// Would fail if another sub-triangle that contains the point won, e.g. the last one.
#[test]
fn point_on_the_border_of_sub_triangles_goes_into_the_first_that_contains_it() {
    // the point lies in the sub-triangles 0, 2 and 3:
    let point: Vector = Vector::new(150.0, 0.0);
    let containing: Vec<bool> = triangle()
        .split_into_sub_descriptors()
        .iter()
        .map(|sub_triangle| sub_triangle.contains(&point))
        .collect();
    assert_eq!(containing, vec![true, false, true, true]);

    // it goes into leaf 0 only, where get finds it:
    let mut trie: RadixTrie<Vector, String> = triangle_trie(None, 4, 1);
    trie.put(point, "corner".to_string()).unwrap();
    let sizes: Vec<usize> = leaves(trie.root.as_ref())
        .iter()
        .map(|leaf| leaf.size())
        .collect();
    assert_eq!(sizes, vec![1, 0, 0, 0]);
    assert_eq!(trie.get(&point), Ok(vec!["corner".to_string()]));
}

/// A point outside of the triangle, (-1, -1), lies in no sub-triangle: `put` and `get` return
/// [`StoreError::NoChildForKey`] with Python's message, and `put` neither stores nor counts the pair.
///
/// Would fail if the inner node fell back to some child for a key that no descriptor contains, or if the trie counted a
/// pair its root rejected.
#[test]
fn point_outside_of_the_triangle_is_rejected_and_not_counted() {
    // a trie with one point inside the triangle:
    let mut trie: RadixTrie<Vector, String> = triangle_trie(None, 4, 1);
    trie.put(Vector::new(75.0, 50.0), "inside".to_string())
        .unwrap();
    let expected: StoreError =
        StoreError::NoChildForKey("Key (-1, -1) not contained in any child descriptor".to_string());

    // put rejects the point outside, and neither the trie nor a leaf counts it:
    let outside: Vector = Vector::new(-1.0, -1.0);
    assert_eq!(
        trie.put(outside, "outside".to_string()),
        Err(expected.clone())
    );
    assert_eq!(trie.size(), 1);
    assert_eq!(trie.root.size(), 1);

    // get rejects it the same way:
    assert_eq!(trie.get(&outside), Err(expected));
}

/// An inner node with neither key mapping nor descriptor cannot route a key: `put` and `get` of a trie with one inner
/// node level, no key mapping and no descriptor panic with "an inner node without key mapping needs a descriptor"
/// (Python: `AssertionError`).
///
/// Would fail if such a node chose a child anyway, or returned an error as for a key outside of the descriptor.
#[test]
fn inner_node_without_key_mapping_and_descriptor_panics() {
    let mut trie: RadixTrie<String, String> = RadixTrie::new(
        None,
        2,
        Box::new(DefaultInnerNodeFactory),
        Box::new(DefaultLeafFactory),
        None,
        1,
    );

    // put and get panic with the same message:
    let message: Option<String> =
        Some("an inner node without key mapping needs a descriptor".to_string());
    assert_eq!(
        panic_message(|| trie.put("1".to_string(), "a".to_string())),
        message
    );
    assert_eq!(panic_message(|| trie.get(&"1".to_string())), message);
}

// The key mappings:

/// A key mapping that names a child the inner node does not have, the digit 5 in a trie of 2 children per inner node,
/// makes `put` and `get` return [`StoreError::NoChildForKey`] with Python's message; `put` neither stores nor counts
/// the pair.
///
/// Would fail if the inner node clamped the bucket to its last child, or wrapped it around to child 5 % 2 = 1.
#[test]
fn key_mapping_naming_a_missing_child_is_rejected_and_not_counted() {
    let mut trie: RadixTrie<String, String> = digit_trie(2, 1);
    let expected: StoreError =
        StoreError::NoChildForKey("Key 5 names no child: child 5 of 2".to_string());

    // put rejects the key, and neither the trie nor a leaf holds it:
    assert_eq!(
        trie.put("5".to_string(), "a".to_string()),
        Err(expected.clone())
    );
    assert_eq!(trie.size(), 0);
    assert_eq!(trie.root.size(), 0);

    // get rejects it the same way:
    assert_eq!(trie.get(&"5".to_string()), Err(expected));
}

/// `PrefixDigitMapping` maps a key on every level below its length and panics on a level beyond the key (Python:
/// `AssertionError`): "12" has its digit 2 on level 1, but no digit on level 2.
///
/// Would fail if the check of the level were off by one, rejecting the last digit or reading past the key.
#[test]
fn prefix_digit_mapping_panics_for_a_level_beyond_the_key() {
    let key: String = "12".to_string();

    // the last digit is on level 1:
    assert_eq!(PrefixDigitMapping.map(&key, 1), Ok(2));

    // level 2 is beyond the key; the message is the one of assert!:
    assert!(
        panic_message(|| PrefixDigitMapping.map(&key, 2))
            .is_some_and(|message| message.contains("assertion failed"))
    );
}

/// `PrefixDigitMapping` counts the levels in characters, not in bytes: the digit 1 of "é1", whose "é" takes two bytes,
/// is on level 1, and the "é" on level 0 is no digit.
///
/// Would fail if the mapping read the byte at position `level`, the second byte of "é".
#[test]
fn prefix_digit_mapping_counts_levels_in_characters() {
    let key: String = "é1".to_string();

    assert_eq!(PrefixDigitMapping.map(&key, 1), Ok(1));
    assert_eq!(
        PrefixDigitMapping.map(&key, 0),
        Err(StoreError::NoChildForKey(
            "invalid literal for int() with base 10: 'é'".to_string()
        ))
    );
}

/// A character that is no ASCII digit cannot be mapped: `PrefixDigitMapping::map` returns
/// [`StoreError::NoChildForKey`] with the message of Python's `int`, and `RadixTrie::put` returns the same error and
/// does not count the pair.
///
/// Would fail if the mapping read a letter as a digit of a larger base, e.g. 'a' as 10, or if the trie counted a pair
/// its root rejected.
#[test]
fn character_that_is_no_digit_is_rejected_and_not_counted() {
    let expected: StoreError =
        StoreError::NoChildForKey("invalid literal for int() with base 10: 'a'".to_string());

    // the mapping returns the error, which writes Python's message:
    assert_eq!(
        PrefixDigitMapping.map(&"a".to_string(), 0),
        Err(expected.clone())
    );
    assert_eq!(
        expected.to_string(),
        "invalid literal for int() with base 10: 'a'"
    );

    // the trie returns it from put and counts nothing:
    let mut trie: RadixTrie<String, String> = digit_trie(2, 1);
    assert_eq!(trie.put("a".to_string(), "x".to_string()), Err(expected));
    assert_eq!(trie.size(), 0);
    assert_eq!(trie.root.size(), 0);
}

/// `BitSliceMapping::new` panics for 0 bits per level and for 0 levels (Python: `AssertionError`), and for keys of more
/// than 64 bits with a message that names both numbers, also when their product does not fit into a `usize`.
///
/// Would fail if a mapping of 0 bits or 0 levels were made, whose sections are empty, or if the product of the two
/// numbers wrapped around to a width of at most 64 bits: (1 << 63) * 2 wraps around to 0.
#[test]
fn bit_slice_mapping_rejects_zero_bits_zero_levels_and_more_than_64_bits() {
    // 0 bits per level or 0 levels; the message is the one of assert!:
    assert!(
        panic_message(|| BitSliceMapping::new(0, 3))
            .is_some_and(|message| message.contains("assertion failed"))
    );
    assert!(
        panic_message(|| BitSliceMapping::new(3, 0))
            .is_some_and(|message| message.contains("assertion failed"))
    );

    // 66 bits:
    assert_eq!(
        panic_message(|| BitSliceMapping::new(33, 2)),
        Some("the keys of a BitSliceMapping have at most 64 bits, not 33 * 2".to_string())
    );

    // a product that does not fit into a usize (the test assumes 64-bit addresses):
    let bits_per_level: usize = 1 << 63;
    assert_eq!(
        panic_message(|| BitSliceMapping::new(bits_per_level, 2)),
        Some(format!(
            "the keys of a BitSliceMapping have at most 64 bits, not {bits_per_level} * 2"
        ))
    );
}

/// A mapping of exactly 64 bits works for every `u64` key: one level of 64 bits maps a key to itself, 8 levels of 8
/// bits map the bytes of a key to the levels, the highest byte first, and 64 levels of 1 bit map the bits. The test
/// assumes a machine with 64-bit addresses, whose `usize` has 64 bits.
///
/// Would fail if the mapping shifted a `u64` by 64 bits, which Rust does not allow, to check the width of a key or to
/// cut out a section, or if it read the levels from the wrong end.
#[test]
fn bit_slice_mapping_of_exactly_64_bits_maps_every_section() {
    // one level of 64 bits:
    let mapping: BitSliceMapping = BitSliceMapping::new(64, 1);
    assert_eq!(mapping.map(&u64::MAX, 0), Ok(usize::MAX));

    // 8 levels of 8 bits, one byte each:
    let mapping: BitSliceMapping = BitSliceMapping::new(8, 8);
    let all_ones: Vec<usize> = (0..8)
        .map(|level| mapping.map(&u64::MAX, level).unwrap())
        .collect();
    assert_eq!(all_ones, vec![255; 8]);
    let bytes: Vec<usize> = (0..8)
        .map(|level| mapping.map(&0x0102030405060708, level).unwrap())
        .collect();
    assert_eq!(bytes, vec![1, 2, 3, 4, 5, 6, 7, 8]);

    // 64 levels of 1 bit: the highest bit on level 0, the lowest bit on level 63:
    let mapping: BitSliceMapping = BitSliceMapping::new(1, 64);
    assert_eq!(mapping.map(&(1 << 63), 0), Ok(1));
    assert_eq!(mapping.map(&(1 << 63), 1), Ok(0));
    assert_eq!(mapping.map(&1, 63), Ok(1));
    assert_eq!(mapping.map(&1, 0), Ok(0));
}

/// A trie of `u64` keys with 2 bits per level on 2 inner node levels of 4 children has 16 leaves and puts the key i
/// into leaf i counted from the left: 14 = 0b1110 goes to child 3 of the root and to child 2 below it. `get` finds the
/// value of every key; a second put of a key keeps both values in the order of the puts, and `size` counts every put.
///
/// Would fail if an inner node handed its own level instead of the next one down to its child, so that both levels
/// read the same section of the key, or if a second put replaced the first value.
#[test]
fn bit_slice_trie_puts_key_i_into_leaf_i_and_keeps_every_value() {
    // the keys 0 to 15, each with the value key * 10:
    let mut trie: RadixTrie<u64, i64> = RadixTrie::new(
        Some(Rc::new(BitSliceMapping::new(2, 2))),
        4,
        Box::new(DefaultInnerNodeFactory),
        Box::new(DefaultLeafFactory),
        None,
        2,
    );
    for key in 0..16_u64 {
        trie.put(key, key as i64 * 10).unwrap();
    }

    // the key 14 is in child 2 of child 3 of the root:
    let child: &InnerNode<u64, i64> = trie.root.as_inner().unwrap().children[3]
        .as_inner()
        .unwrap();
    let leaf: &Rc<RefCell<LeafNode<u64, i64>>> = child.children[2].as_leaf().unwrap();
    assert_eq!(leaf.borrow().values, vec![(14, 140)]);

    // leaf i holds the key i only, and get finds the value of every key:
    let all_leaves: Vec<Rc<RefCell<LeafNode<u64, i64>>>> = leaves(trie.root.as_ref());
    assert_eq!(all_leaves.len(), 16);
    for (key, leaf) in (0..16_u64).zip(&all_leaves) {
        assert_eq!(leaf.borrow().values, vec![(key, key as i64 * 10)]);
        assert_eq!(trie.get(&key), Ok(vec![key as i64 * 10]));
    }

    // a second put of 14 keeps both values, and every put is counted:
    trie.put(14, 141).unwrap();
    assert_eq!(trie.get(&14), Ok(vec![140, 141]));
    assert_eq!(all_leaves[14].size(), 2);
    assert_eq!(trie.size(), 17);
}

// The leaves and their links:

/// The leaves of a trie of 2 or 3 inner node levels of 2 children form a chain from left to right: the first leaf has
/// no left sibling, and the left sibling of every other leaf is the leaf before it, also across inner nodes.
///
/// The leaves are chained in the order they are made, and the Rust port attaches each inner node to its parent only
/// after it has built all levels, so with 3 levels the chain also checks that node j of a level hangs below node
/// j / 2 of the level above. Would fail if the chain started anew below each inner node, linked a leaf to itself or to
/// the leaf after it, or if an inner node were attached to another parent or position.
#[test]
fn leaves_form_a_chain_from_left_to_right_across_inner_nodes() {
    for number_of_inner_node_levels in [2, 3] {
        let trie: RadixTrie<String, String> = digit_trie(2, number_of_inner_node_levels);
        let all_leaves: Vec<StringLeaf> = leaves(trie.root.as_ref());
        assert_eq!(all_leaves.len(), 1 << number_of_inner_node_levels);

        // the first leaf starts the chain:
        assert!(all_leaves[0].borrow().left_sibling.is_none());

        // every other leaf links to the leaf before it, also across inner nodes:
        for index in 1..all_leaves.len() {
            let left_sibling: Option<StringLeaf> = all_leaves[index]
                .borrow()
                .left_sibling
                .as_ref()
                .and_then(Weak::upgrade);
            assert!(
                left_sibling.is_some_and(|sibling| Rc::ptr_eq(&sibling, &all_leaves[index - 1])),
                "leaf {index} of {number_of_inner_node_levels} levels"
            );
        }
    }
}

/// A leaf's link to its left sibling does not keep that leaf alive: a leaf that `DefaultLeafFactory` makes with a
/// previous leaf leads to it while it lives, and nowhere once it has been freed.
///
/// Would fail if the factory did not link the new leaf to the previous one, or kept the previous leaf alive with a
/// strong reference of its own.
#[test]
fn link_to_a_freed_left_sibling_leads_nowhere() {
    // a leaf made with a previous leaf links to it:
    let previous: StringLeaf = DefaultLeafFactory.new_instance(None, None);
    let leaf: StringLeaf = DefaultLeafFactory.new_instance(None, Some(&previous));
    let linked: Option<StringLeaf> = leaf.borrow().left_sibling.as_ref().and_then(Weak::upgrade);
    assert!(linked.is_some_and(|sibling| Rc::ptr_eq(&sibling, &previous)));

    // the previous leaf freed, the link leads nowhere:
    drop(previous);
    let left_sibling: &Option<Weak<RefCell<LeafNode<String, String>>>> =
        &leaf.borrow().left_sibling;
    assert!(
        left_sibling
            .as_ref()
            .is_some_and(|link| link.upgrade().is_none())
    );
}

// The text of a trie:

/// A trie writes itself as the line "RadixTrie:" and the text of its root, indented by a tab: an inner node with the
/// text of each child one tab further in, and a leaf with its pairs as Rust's `Debug` writes them.
///
/// Would fail if a level of the text had the wrong indent, a leaf left out its pairs or the comma after its brace, or
/// an inner node without descriptor wrote descriptor lines.
#[test]
fn display_of_a_trie_writes_every_node_with_its_pairs() {
    let mut trie: RadixTrie<String, String> = digit_trie(2, 1);
    trie.put("1".to_string(), "a".to_string()).unwrap();

    assert_eq!(
        trie.to_string(),
        concat!(
            "RadixTrie:\n",
            "\tInnerNode {\n",
            "\t\tLeafNode {\n",
            "\t\t  values: []\n",
            "\t\t},\n",
            "\t\tLeafNode {\n",
            "\t\t  values: [(\"1\", \"a\")]\n",
            "\t\t},\n",
            "\t}\n",
        )
    );
}

/// With a descriptor, an inner node writes the line "descriptor:  " (two spaces, as Python's `print` puts a space
/// between its two arguments) with the sub-triangle of each child before the text of that child.
///
/// Would fail if the descriptor lines were left out, came after their child, or named the sub-triangles in another
/// order than the children.
#[test]
fn display_of_a_trie_with_descriptor_writes_the_sub_triangle_before_each_child() {
    let trie: RadixTrie<Vector, String> = triangle_trie(Some(Rc::new(FirstChildMapping)), 4, 1);

    assert_eq!(
        trie.to_string(),
        concat!(
            "RadixTrie:\n",
            "\tInnerNode {\n",
            "\t\tdescriptor:  ∆((0, 0), (150, 0), (75, 150))\n",
            "\t\tLeafNode {\n",
            "\t\t  values: []\n",
            "\t\t},\n",
            "\t\tdescriptor:  ∆((75, 150), (150, 0), (75, 150))\n",
            "\t\tLeafNode {\n",
            "\t\t  values: []\n",
            "\t\t},\n",
            "\t\tdescriptor:  ∆((150, 0), (150, 0), (75, 150))\n",
            "\t\tLeafNode {\n",
            "\t\t  values: []\n",
            "\t\t},\n",
            "\t\tdescriptor:  ∆((225, 150), (-150, -0), (-75, -150))\n",
            "\t\tLeafNode {\n",
            "\t\t  values: []\n",
            "\t\t},\n",
            "\t}\n",
        )
    );
}

// More or fewer children than sub-triangles:

/// With 5 children per inner node, one more than a triangle has sub-triangles, a trie of one inner node level is built,
/// its fifth leaf without descriptor, and takes keys by its key mapping; its text has a descriptor line before each of
/// the first four leaves only.
///
/// Would fail if the build gave the fifth leaf the descriptor of another position, or if the text wrote a descriptor
/// line before the fifth leaf or panicked there.
#[test]
fn more_children_than_sub_triangles_build_one_level_whose_fifth_leaf_has_no_descriptor() {
    // the first four leaves have the sub-triangles, the fifth has none:
    let mut trie: RadixTrie<Vector, String> = triangle_trie(Some(Rc::new(FirstChildMapping)), 5, 1);
    let has_descriptor: Vec<bool> = leaves(trie.root.as_ref())
        .iter()
        .map(|leaf| leaf.borrow().parent_descriptor.is_some())
        .collect();
    assert_eq!(has_descriptor, vec![true, true, true, true, false]);

    // the trie takes a key by its key mapping:
    trie.put(Vector::new(10.0, 10.0), "p".to_string()).unwrap();
    assert_eq!(trie.size(), 1);

    // the text has four descriptor lines and five leaves, and the fifth leaf follows the end of the fourth directly:
    let text: String = trie.to_string();
    let lines: Vec<&str> = text.lines().collect();
    assert_eq!(
        lines
            .iter()
            .filter(|line| line.contains("descriptor:"))
            .count(),
        4
    );
    let leaf_lines: Vec<usize> = (0..lines.len())
        .filter(|&i| lines[i].trim() == "LeafNode {")
        .collect();
    assert_eq!(leaf_lines.len(), 5);
    assert_eq!(lines[leaf_lines[4] - 1].trim(), "},");
}

/// With 5 children per inner node, a trie of two inner node levels with a descriptor is built: the first four inner
/// nodes of the second level have the sub-triangles of the root, the fifth and its five leaves have no descriptor.
///
/// Would fail if the build gave the fifth inner node or one of its leaves a descriptor, or gave one of the first four
/// inner nodes the sub-triangle of another position.
#[test]
fn more_children_than_sub_triangles_build_two_levels_whose_fifth_inner_node_has_no_descriptor() {
    let trie: RadixTrie<Vector, String> = triangle_trie(Some(Rc::new(FirstChildMapping)), 5, 2);
    assert_eq!(trie.number_of_nodes(), 1 + 5 + 25);
    let root: &InnerNode<Vector, String> = trie.root.as_inner().unwrap();
    let root_parts: &Vec<Rc<dyn Descriptor<Vector>>> = root.children_descriptors.as_ref().unwrap();

    // inner node i of the first four has sub-triangle i of the root:
    for (i, root_part) in root_parts.iter().enumerate() {
        let child: &InnerNode<Vector, String> = root.children[i].as_inner().unwrap();
        assert!(
            Rc::ptr_eq(child.parent_descriptor.as_ref().unwrap(), root_part),
            "inner node {i}"
        );
    }

    // the fifth inner node has no descriptor, and neither has any of its leaves:
    let fifth: &InnerNode<Vector, String> = root.children[4].as_inner().unwrap();
    assert!(fifth.parent_descriptor.is_none());
    assert!(fifth.children_descriptors.is_none());
    let fifth_leaves: Vec<Rc<RefCell<LeafNode<Vector, String>>>> =
        leaves(root.children[4].as_ref());
    assert_eq!(fifth_leaves.len(), 5);
    assert!(
        fifth_leaves
            .iter()
            .all(|leaf| leaf.borrow().parent_descriptor.is_none())
    );
}

/// With 3 children per inner node, one fewer than a triangle has sub-triangles, a trie without key mapping rejects a
/// point in the centre sub-triangle, the fourth, which has no child: `put` and `get` return
/// [`StoreError::NoChildForKey`] with Python's message, and `put` neither stores nor counts the pair. A point in the
/// lower-left sub-triangle still goes into the first leaf.
///
/// Would fail if the inner node took the last child for a point beyond it, or panicked at the index of the child.
#[test]
fn fewer_children_than_sub_triangles_reject_a_point_in_the_sub_triangle_without_child() {
    let mut trie: RadixTrie<Vector, String> = triangle_trie(None, 3, 1);
    let centre: Vector = Vector::new(150.0, 100.0);
    let expected: StoreError =
        StoreError::NoChildForKey("Key (150, 100) names no child: child 3 of 3".to_string());

    // put rejects the point in the centre, and neither the trie nor a leaf holds it:
    assert_eq!(trie.put(centre, "x".to_string()), Err(expected.clone()));
    assert_eq!(trie.size(), 0);
    assert_eq!(trie.root.size(), 0);

    // get rejects it the same way:
    assert_eq!(trie.get(&centre), Err(expected));

    // a point in the lower-left sub-triangle goes into the first leaf:
    let lower_left: Vector = Vector::new(50.0, 20.0);
    trie.put(lower_left, "a".to_string()).unwrap();
    assert_eq!(
        leaves(trie.root.as_ref())[0].borrow().values,
        vec![(lower_left, "a".to_string())]
    );
    assert_eq!(trie.get(&lower_left), Ok(vec!["a".to_string()]));
}

// The root and the nodes of a trie:

/// A trie without inner node levels is a single leaf: its root is a leaf and no inner node, its descriptor is the
/// descriptor of the whole trie (the same `Rc`), and it takes every key, even one outside of the descriptor, as no
/// inner node routes it; `get` returns the values of the matching key only.
///
/// Would fail if the trie built an inner node above the leaf, if the leaf got no descriptor or another one, or if the
/// leaf returned the values of other keys than the one asked for.
#[test]
fn trie_without_inner_node_levels_is_a_single_leaf_with_the_trie_descriptor() {
    // the root is a leaf with the trie's descriptor:
    let mut trie: RadixTrie<Vector, String> = triangle_trie(None, 4, 0);
    assert!(trie.root.as_inner().is_none());
    let root: Rc<RefCell<LeafNode<Vector, String>>> = Rc::clone(trie.root.as_leaf().unwrap());
    assert!(Rc::ptr_eq(
        root.borrow().parent_descriptor.as_ref().unwrap(),
        trie.descriptor.as_ref().unwrap()
    ));

    // the leaf takes a point outside of the triangle next to one inside:
    let outside: Vector = Vector::new(-1.0, -1.0);
    let inside: Vector = Vector::new(150.0, 100.0);
    trie.put(outside, "outside".to_string()).unwrap();
    trie.put(inside, "inside".to_string()).unwrap();
    assert_eq!(root.borrow().values.len(), 2);

    // get returns the value of each point only:
    assert_eq!(trie.get(&outside), Ok(vec!["outside".to_string()]));
    assert_eq!(trie.get(&inside), Ok(vec!["inside".to_string()]));
}

/// A trie with inner node levels has an inner node as root, which is no leaf; the size of an inner node is the sum of
/// the sizes of its children, down to the leaves.
///
/// Would fail if an inner node counted only its first child or its direct children, or kept a count of its own.
#[test]
fn inner_root_has_the_sum_of_the_sizes_of_its_children_as_size() {
    // the keys 00, 01, 01 and 11 go into the leaves 0, 1, 1 and 3:
    let mut trie: RadixTrie<String, String> = digit_trie(2, 2);
    for key in ["00", "01", "01", "11"] {
        trie.put(key.to_string(), key.to_string()).unwrap();
    }
    assert!(trie.root.as_leaf().is_none());
    let root: &InnerNode<String, String> = trie.root.as_inner().unwrap();

    // each inner node of the second level has the pairs of its two leaves, the root those of all four:
    assert_eq!(root.children[0].size(), 3);
    assert_eq!(root.children[1].size(), 1);
    assert_eq!(root.size(), 4);
}

/// In a trie of 2 inner node levels with a descriptor, every node below the root gets the sub-descriptor of its parent
/// at its own position (the same `Rc`), so a point goes down to the leaf of the smallest triangle that contains it: the
/// center (187.5, 175) of the lower-right part of the top sub-triangle goes into leaf 1 * 4 + 2 = 6.
///
/// Would fail if the build handed a node the sub-descriptor of another position, or attached the inner nodes of the
/// second level, which the Rust port attaches after it has built all levels, in another order than their
/// sub-descriptors.
#[test]
fn every_node_gets_the_sub_descriptor_of_its_parent_at_its_position() {
    let mut trie: RadixTrie<Vector, String> = triangle_trie(None, 4, 2);
    let root: &InnerNode<Vector, String> = trie.root.as_inner().unwrap();
    let root_parts: &Vec<Rc<dyn Descriptor<Vector>>> = root.children_descriptors.as_ref().unwrap();

    // each inner node of the second level, and each leaf below it, has its parent's sub-descriptor at its position:
    for (i, child) in root.children.iter().enumerate() {
        let child: &InnerNode<Vector, String> = child.as_inner().unwrap();
        let child_parts: &Vec<Rc<dyn Descriptor<Vector>>> =
            child.children_descriptors.as_ref().unwrap();
        assert!(
            Rc::ptr_eq(child.parent_descriptor.as_ref().unwrap(), &root_parts[i]),
            "inner node {i}"
        );
        for (j, leaf) in child.children.iter().enumerate() {
            let leaf: &Rc<RefCell<LeafNode<Vector, String>>> = leaf.as_leaf().unwrap();
            assert!(
                Rc::ptr_eq(
                    leaf.borrow().parent_descriptor.as_ref().unwrap(),
                    &child_parts[j]
                ),
                "leaf {i}.{j}"
            );
        }
    }

    // the point goes into leaf 6, where get finds it:
    let point: Vector = Vector::new(187.5, 175.0);
    trie.put(point, "top, lower-right".to_string()).unwrap();
    let all_leaves: Vec<Rc<RefCell<LeafNode<Vector, String>>>> = leaves(trie.root.as_ref());
    assert_eq!(
        all_leaves[6].borrow().values,
        vec![(point, "top, lower-right".to_string())]
    );
    assert_eq!(trie.get(&point), Ok(vec!["top, lower-right".to_string()]));
}

// Lookups of keys that the trie routes but does not hold:

/// A lookup of a key that the trie can route but that was never put returns no value: for a key whose leaf is empty
/// and for a key whose leaf holds other keys, with a key mapping and with descriptors.
///
/// Would fail if a leaf returned an error or panicked when no stored pair matches, or returned the values of other
/// keys.
#[test]
fn get_of_a_key_that_was_not_put_returns_no_value() {
    // a trie routed by the first digit, with a pair in leaf 1:
    let mut trie: RadixTrie<String, String> = digit_trie(4, 1);
    trie.put("1".to_string(), "a".to_string()).unwrap();

    // "2" goes into the empty leaf 2, "13" into leaf 1, which holds "1" only:
    assert_eq!(trie.get(&"2".to_string()), Ok(vec![]));
    assert_eq!(trie.get(&"13".to_string()), Ok(vec![]));
    assert_eq!(trie.get(&"1".to_string()), Ok(vec!["a".to_string()]));

    // a trie routed by the sub-triangles, with a pair in the lower-left one: another point of the lower-left
    // sub-triangle and a point of the top one find nothing:
    let mut trie: RadixTrie<Vector, String> = triangle_trie(None, 4, 1);
    trie.put(Vector::new(50.0, 20.0), "p".to_string()).unwrap();
    assert_eq!(trie.get(&Vector::new(60.0, 20.0)), Ok(vec![]));
    assert_eq!(trie.get(&Vector::new(150.0, 250.0)), Ok(vec![]));
}

// Factories other than the default ones:

/// An inner node factory of the tests that counts the nodes it creates and creates the default inner nodes.
struct CountingInnerNodeFactory {
    /// The number of nodes created so far; the test keeps a second `Rc` to read it.
    created: Rc<Cell<usize>>,
}

impl InnerNodeFactory<String, String> for CountingInnerNodeFactory {
    /// See [`InnerNodeFactory::new_instance`]: counts the call and returns a new [`InnerNode`].
    fn new_instance(
        &self,
        key_mapping: Option<Rc<dyn KeyMapping<String>>>,
        new_descriptor: Option<Rc<dyn Descriptor<String>>>,
    ) -> Box<dyn AbstractNode<String, String>> {
        self.created.set(self.created.get() + 1);
        Box::new(InnerNode::<String, String>::new(
            key_mapping,
            new_descriptor,
        ))
    }
}

/// A leaf factory of the tests that records, for every leaf it creates, whether it got a previous leaf, and creates
/// the default leaves.
struct RecordingLeafFactory {
    /// For every leaf created so far, in order, whether the trie passed a previous leaf; the test keeps a second `Rc`
    /// to read it.
    with_previous_leaf: Rc<RefCell<Vec<bool>>>,
}

impl LeafFactory<String, String> for RecordingLeafFactory {
    /// See [`LeafFactory::new_instance`]: records whether there is a previous leaf and returns a new [`LeafNode`].
    fn new_instance(
        &self,
        parent_descriptor: Option<Rc<dyn Descriptor<String>>>,
        previous_leaf: Option<&StringLeaf>,
    ) -> StringLeaf {
        self.with_previous_leaf
            .borrow_mut()
            .push(previous_leaf.is_some());
        DefaultLeafFactory.new_instance(parent_descriptor, previous_leaf)
    }
}

/// An inner node factory of the tests that creates leaves instead of inner nodes, which a trie cannot use.
struct LeafMakingInnerNodeFactory;

impl InnerNodeFactory<String, String> for LeafMakingInnerNodeFactory {
    /// See [`InnerNodeFactory::new_instance`]: returns a leaf, which is no inner node.
    fn new_instance(
        &self,
        _key_mapping: Option<Rc<dyn KeyMapping<String>>>,
        new_descriptor: Option<Rc<dyn Descriptor<String>>>,
    ) -> Box<dyn AbstractNode<String, String>> {
        Box::new(DefaultLeafFactory.new_instance(new_descriptor, None))
    }
}

/// A trie creates all its inner nodes with its inner node factory and all its leaves with its leaf factory, from left
/// to right: the first leaf without a previous leaf, every other leaf with one.
///
/// Would fail if the trie created a node with a default factory in place of the one it was given, or passed no
/// previous leaf.
#[test]
fn trie_creates_its_nodes_with_the_factories_it_is_given() {
    // build a trie of two inner node levels of 2 children: 1 + 2 inner nodes and 4 leaves:
    let created: Rc<Cell<usize>> = Rc::new(Cell::new(0));
    let with_previous_leaf: Rc<RefCell<Vec<bool>>> = Rc::new(RefCell::new(Vec::new()));
    let mut trie: RadixTrie<String, String> = RadixTrie::new(
        Some(Rc::new(PrefixDigitMapping)),
        2,
        Box::new(CountingInnerNodeFactory {
            created: Rc::clone(&created),
        }),
        Box::new(RecordingLeafFactory {
            with_previous_leaf: Rc::clone(&with_previous_leaf),
        }),
        None,
        2,
    );

    // the factories created every node:
    assert_eq!(created.get(), 3);
    assert_eq!(*with_previous_leaf.borrow(), vec![false, true, true, true]);
    assert_eq!(trie.number_of_nodes(), 7);

    // the trie works with these nodes:
    trie.put("10".to_string(), "a".to_string()).unwrap();
    assert_eq!(trie.get(&"10".to_string()), Ok(vec!["a".to_string()]));
}

/// A trie whose inner node factory creates no inner nodes panics in `RadixTrie::new`, with one inner node level (the
/// root gets no leaves) and with two (the root gets no inner nodes).
///
/// Would fail if the trie took the node as it is, or put children into a node of another kind.
#[test]
fn trie_whose_inner_node_factory_makes_no_inner_nodes_panics_in_new() {
    for number_of_inner_node_levels in [1, 2] {
        let message: Option<String> = panic_message(|| {
            RadixTrie::<String, String>::new(
                Some(Rc::new(PrefixDigitMapping)),
                2,
                Box::new(LeafMakingInnerNodeFactory),
                Box::new(DefaultLeafFactory),
                None,
                number_of_inner_node_levels,
            )
        });
        assert_eq!(
            message,
            Some("not an inner node".to_string()),
            "{number_of_inner_node_levels} inner node levels"
        );
    }
}
