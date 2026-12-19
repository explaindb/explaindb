// Code generated from system/indexes/utils.py. DO NOT EDIT.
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

//! Geometry for the descriptors of a radix trie: vectors, descriptors and triangles (Python:
//! `system/indexes/utils.py`, without the drawing on a canvas).

use std::fmt;
use std::hash::{DefaultHasher, Hash, Hasher};
use std::ops::{Add, Mul, Neg};
use std::rc::Rc;

// Python's module also has the interface `Drawable` and a method `draw` in each class, which draw on an `ipycanvas`
// canvas in a notebook. The Rust port draws nothing, so they are left out.

/// A simple implementation of a two-dimensional vector (Python: the frozen dataclass `Vector`).
///
/// A vector cannot be changed once it is made: its coordinates are private and read with [`Vector::x`] and
/// [`Vector::y`], so setting one does not compile (Python: `FrozenInstanceError`). A vector is a value (`Copy`): a trie
/// stores its own copy of a key, so the key keeps the place (and the filter bit) it was put under.
///
/// Setting the x coordinate does not compile:
///
/// ```compile_fail
/// let mut v = explaindb::indexes::utils::Vector::new(1.0, 2.0);
/// v.x = 3.0;
/// ```
///
/// Setting the y coordinate does not compile:
///
/// ```compile_fail
/// let mut v = explaindb::indexes::utils::Vector::new(1.0, 2.0);
/// v.y = 3.0;
/// ```
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Vector {
    /// The x coordinate.
    x: f64,
    /// The y coordinate.
    y: f64,
}

impl Vector {
    /// Returns the vector with the coordinates `x` and `y` (Python: `Vector(x, y)`).
    pub fn new(x: f64, y: f64) -> Vector {
        Vector { x, y }
    }

    /// Returns the x coordinate (Python: the attribute `x`).
    pub fn x(&self) -> f64 {
        self.x
    }

    /// Returns the y coordinate (Python: the attribute `y`).
    pub fn y(&self) -> f64 {
        self.y
    }

    /// Returns a hash value for this vector: the hash that [`Hash`] feeds into the hasher of the standard library
    /// (`DefaultHasher`), the same in every run of a program. Equal vectors have equal hash values. Python returns
    /// `hash((self.x, self.y))`, so the values differ from Python's.
    pub fn my_hash(&self) -> u64 {
        let mut hasher: DefaultHasher = DefaultHasher::new();
        self.hash(&mut hasher);
        hasher.finish()
    }
}

impl Add for Vector {
    /// The sum is a vector.
    type Output = Vector;

    /// Add two vectors together.
    fn add(self, other: Vector) -> Vector {
        Vector::new(self.x + other.x, self.y + other.y)
    }
}

impl Mul<f64> for Vector {
    /// The product is a vector.
    type Output = Vector;

    /// Multiply this vector by the scalar `other`.
    fn mul(self, other: f64) -> Vector {
        Vector::new(self.x * other, self.y * other)
    }
}

impl Neg for Vector {
    /// The negated vector is a vector.
    type Output = Vector;

    /// Negate this vector.
    fn neg(self) -> Vector {
        Vector::new(-self.x, -self.y)
    }
}

impl Hash for Vector {
    /// Hashes the two coordinates, so that equal vectors have equal hashes (Python: the hash of the frozen dataclass,
    /// `hash((x, y))`). `-0.0` and `0.0` are equal (`==`) but differ in their bits, so `-0.0` is hashed as `0.0`.
    fn hash<H: Hasher>(&self, state: &mut H) {
        // the bits of a coordinate, with -0.0 replaced by 0.0:
        let bits = |coordinate: f64| -> u64 {
            if coordinate == 0.0 {
                0.0_f64.to_bits()
            } else {
                coordinate.to_bits()
            }
        };
        bits(self.x).hash(state);
        bits(self.y).hash(state);
    }
}

impl fmt::Display for Vector {
    /// Writes the vector as an `(x, y)` coordinate pair, each coordinate as Rust writes an `f64`: `150` for 150.0 and
    /// `0.5` for 0.5 (Python writes `150` for the integer 150 and `150.0` for the float 150.0).
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "({}, {})", self.x, self.y)
    }
}

/// A simple interface for descriptors (Python: the abstract class `Descriptor`). Descriptors define a subset of a
/// domain. For instance, given a two-dimensional space, a descriptor might define a rectangle or triangle or any other
/// geometric structure in that space. This abstraction is very useful for indexing and querying data in a
/// multidimensional domain.
///
/// `K` is the type of the keys of the domain, e.g. [`Vector`] for the plane, so a descriptor of the plane cannot
/// describe keys of another type (Python's descriptors take any key). A descriptor writes its text with
/// [`fmt::Display`] (Python: `str`), which `show` of a radix trie prints.
pub trait Descriptor<K>: fmt::Display {
    /// Split this descriptor into four sub-descriptors. Each must lie inside this descriptor: every key that a
    /// sub-descriptor contains, this descriptor contains as well. The sub-descriptors are shared (`Rc`), as an inner
    /// node of a radix trie hands each of them on to a child.
    fn split_into_sub_descriptors(&self) -> Vec<Rc<dyn Descriptor<K>>>;

    /// Return whether the key `key` is contained in this descriptor.
    fn contains(&self, key: &K) -> bool;

    /// Return the center of this descriptor: a point of the plane (Python: a value of any type; the only descriptor,
    /// [`Triangle`], returns a point).
    fn center(&self) -> Vector;
}

/// A simple implementation of a triangle data structure: the corner `a` and the vectors `ab` and `ac` from it to the
/// other two corners (Python: the attributes `A`, `AB` and `AC`).
#[derive(Clone, Copy, Debug)]
pub struct Triangle {
    /// The first vertex of the triangle (Python: `A`).
    pub a: Vector,
    /// The vector from A to B (Python: `AB`).
    pub ab: Vector,
    /// The vector from A to C (Python: `AC`).
    pub ac: Vector,
}

impl Triangle {
    /// Create a new triangle with the first vertex `a`, the vector `ab` from A to B and the vector `ac` from A to C.
    pub fn new(a: Vector, ab: Vector, ac: Vector) -> Triangle {
        Triangle { a, ab, ac }
    }

    /// Splits this triangle into four sub-triangles of equal size (lower-left, top, lower-right, and a central
    /// inverted triangle), in this order, and returns them as triangles, whose corners and edges a caller can read
    /// (Python: `split_into_sub_descriptors`, which yields triangles; in Rust, that method returns them as
    /// descriptors).
    pub fn split_into_four_sub_triangles(&self) -> [Triangle; 4] {
        // linear algebra to the rescue:
        // Note: all four sub-triangles have the same length of AB and AC, i.e. AB_half and AC_half:
        let ab_half: Vector = self.ab * 0.5;
        let ac_half: Vector = self.ac * 0.5;

        [
            // Triangle 1 (lower-left)
            // same start vector A as self:
            Triangle::new(self.a, ab_half, ac_half),
            // Triangle 2 (top)
            // same start vector A as self except A is moved up by AC_half:
            Triangle::new(self.a + ac_half, ab_half, ac_half),
            // Triangle 3 (lower right)
            // same start vector A as self except A is moved right by AB_half:
            Triangle::new(self.a + ab_half, ab_half, ac_half),
            // Triangle 4 (center)
            // same start vector A as self except A is moved right by AB_half and up by AC_half
            // then we go backwards by -AB_half and -AC_half:
            Triangle::new(self.a + ab_half + ac_half, -ab_half, -ac_half),
        ]
    }
}

impl Descriptor<Vector> for Triangle {
    /// See [`Descriptor::split_into_sub_descriptors`].
    ///
    /// Splits this triangle into four sub-triangles of equal size (lower-left, top, lower-right, and a central
    /// inverted triangle), in this order; see [`Triangle::split_into_four_sub_triangles`], which returns them as
    /// triangles.
    fn split_into_sub_descriptors(&self) -> Vec<Rc<dyn Descriptor<Vector>>> {
        self.split_into_four_sub_triangles()
            .into_iter()
            .map(|triangle| Rc::new(triangle) as Rc<dyn Descriptor<Vector>>)
            .collect()
    }

    /// See [`Descriptor::contains`].
    ///
    /// Point-in-triangle test: the point `key` is contained iff it lies on the same side of all three edges, which is
    /// checked via the sign of the cross products. A point on an edge is contained.
    fn contains(&self, key: &Vector) -> bool {
        // linear algebra to the rescue:
        let b: Vector = self.a + self.ab;
        let c: Vector = self.a + self.ac;

        // check if the point is on the same side of the lines AB, BC, and CA
        // as the triangle's vertices A, B, and C
        sign(self.a, b, *key) >= 0 // AB
            && sign(b, c, *key) >= 0 // BC
            && sign(c, self.a, *key) >= 0 // CA
    }

    /// See [`Descriptor::center`].
    ///
    /// Returns the centroid of the triangle.
    fn center(&self) -> Vector {
        let b: Vector = self.a + self.ab;
        let c: Vector = self.a + self.ac;
        (self.a + b + c) * (1.0 / 3.0) // centroid
    }
}

impl fmt::Display for Triangle {
    /// Writes the triangle as `∆` followed by its origin vertex and the two edge vectors, e.g.
    /// `∆((0, 0), (300, 0), (150, 300))`.
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "∆({}, {}, {})", self.a, self.ab, self.ac)
    }
}

/// Return the sign of the determinant of the matrix formed by the points `a`, `b` and `c`: 1 if `c` lies to the left
/// of the line from `a` to `b`, -1 if it lies to the right, and 0 if it lies on the line (Python: the local function
/// `sign` of `Triangle.contains`).
fn sign(a: Vector, b: Vector, c: Vector) -> i32 {
    // cross product:
    let cross: f64 = (b.x - a.x) * (c.y - a.y) - (b.y - a.y) * (c.x - a.x);

    if cross > 0.0 {
        return 1;
    }
    if cross < 0.0 {
        return -1;
    }
    0
}
