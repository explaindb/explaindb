// Code generated from system/tests/indexes/test_utils.py. DO NOT EDIT.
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

//! Tests for the vectors and triangles of the descriptors of a radix trie (Python:
//! `system/tests/indexes/test_utils.py`).

use std::rc::Rc;

use explaindb::indexes::utils::{Descriptor, Triangle, Vector};

/// A vector has the coordinates it was made with; the sum of two vectors and a vector times a number are vectors, and
/// a vector has the same hash value as an equal vector (Python checks the value of `hash((3, 4))`, which Rust's hasher
/// does not give).
#[test]
fn test_vector() {
    // the coordinates of a vector:
    let v: Vector = Vector::new(1.0, 2.0);
    assert_eq!(v.x(), 1.0);
    assert_eq!(v.y(), 2.0);

    // the sum of two vectors:
    let v2: Vector = Vector::new(3.0, 4.0);
    let v3: Vector = v + v2;
    assert_eq!(v3.x(), 4.0);
    assert_eq!(v3.y(), 6.0);

    // a vector times a number:
    let v4: Vector = v * 2.0;
    assert_eq!(v4.x(), 2.0);
    assert_eq!(v4.y(), 4.0);

    // the hash value of a vector is the one of an equal vector:
    let i: u64 = v2.my_hash();
    assert_eq!(i, Vector::new(3.0, 4.0).my_hash());
}

/// A triangle splits into four sub-triangles: the lower-left one, the top one, the lower-right one and the inverted one
/// in the centre, each with half the edges of the triangle.
#[test]
fn test_triangle() {
    let t: Triangle = Triangle::new(
        Vector::new(0.0, 0.0),
        Vector::new(1.0, 0.0),
        Vector::new(0.5, 1.0),
    );
    let triangles: [Triangle; 4] = t.split_into_four_sub_triangles();

    // the lower-left sub-triangle starts at the corner of the triangle:
    assert_eq!(triangles.len(), 4);
    assert_eq!(triangles[0].a.x(), 0.0);
    assert_eq!(triangles[0].a.y(), 0.0);
    assert_eq!(triangles[0].ab.x(), 0.5);
    assert_eq!(triangles[0].ab.y(), 0.0);
    assert_eq!(triangles[0].ac.x(), 0.25);
    assert_eq!(triangles[0].ac.y(), 0.5);

    // the top sub-triangle starts half way up the edge AC:
    assert_eq!(triangles[1].a.x(), 0.25);
    assert_eq!(triangles[1].a.y(), 0.5);
    assert_eq!(triangles[1].ab.x(), 0.5);
    assert_eq!(triangles[1].ab.y(), 0.0);
    assert_eq!(triangles[1].ac.x(), 0.25);
    assert_eq!(triangles[1].ac.y(), 0.5);

    // the lower-right sub-triangle starts half way along the edge AB:
    assert_eq!(triangles[2].a.x(), 0.5);
    assert_eq!(triangles[2].a.y(), 0.0);
    assert_eq!(triangles[2].ab.x(), 0.5);
    assert_eq!(triangles[2].ab.y(), 0.0);
    assert_eq!(triangles[2].ac.x(), 0.25);
    assert_eq!(triangles[2].ac.y(), 0.5);

    // the centre sub-triangle starts at the far corner and has the negated half edges (-0.0 equals 0.0):
    assert_eq!(triangles[3].a.x(), 0.75);
    assert_eq!(triangles[3].a.y(), 0.5);
    assert_eq!(triangles[3].ab.x(), -0.5);
    assert_eq!(triangles[3].ab.y(), 0.0);
    assert_eq!(triangles[3].ac.x(), -0.25);
    assert_eq!(triangles[3].ac.y(), -0.5);
}

/// A point inside a triangle lies in one of its four sub-triangles.
#[test]
fn test_triangle_half_open() {
    let triangle: Triangle = Triangle::new(
        Vector::new(0.0, 0.0),
        Vector::new(300.0, 0.0),
        Vector::new(150.0, 300.0),
    );
    let triangles: Vec<Rc<dyn Descriptor<Vector>>> = triangle.split_into_sub_descriptors();
    assert_eq!(triangles.len(), 4);

    // the point lies in the triangle and in one of its sub-triangles:
    let v: Vector = Vector::new(107.0, 86.0);
    assert!(triangle.contains(&v));
    assert!(
        triangles[0].contains(&v)
            || triangles[1].contains(&v)
            || triangles[2].contains(&v)
            || triangles[3].contains(&v)
    );
}
