#
#    This is ExplainDB, educational database systems materials.
#
#    Copyright (C) 2026 Prof. Dr. Jens Dittrich, Saarland University
#
#    This program is free software: you can redistribute it and/or modify
#    it under the terms of the GNU Affero General Public License as
#    published by the Free Software Foundation, either version 3 of the
#    License, or (at your option) any later version.
#
#    This program is distributed in the hope that it will be useful,
#    but WITHOUT ANY WARRANTY; without even the implied warranty of
#    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#    GNU Affero General Public License for more details.
#
#    You should have received a copy of the GNU Affero General Public License
#    along with this program.  If not, see <https://www.gnu.org/licenses/>.
#
#

"""Draws, fills and queries Christmas trees for the notebook ``Christmas-Tree.ipynb``."""

from __future__ import annotations

import math
import random
import time
from collections.abc import Iterable
from dataclasses import dataclass

from ipycanvas import Canvas, hold_canvas

from system.indexes.christmas_tree import ChristmasTree
from system.indexes.utils import Descriptor, Triangle, Vector

# the colours of the squares of draw_containment_grid: a point inside the triangle and a point outside of it:
INSIDE_COLOUR: str = "#FFFFFF"
OUTSIDE_COLOUR: str = "#ff0066"

# the side length of a square of draw_containment_grid, in pixels:
GRID_SQUARE_SIZE: int = 2

# how many random points random_vectors_in tries for one point inside the triangle before it gives up:
MAX_ATTEMPTS_PER_POINT: int = 10_000


def draw_recursive_split(
    descriptor: Descriptor,
    canvas: Canvas,
    canvas_height: int,
    depth: int,
    x_offset: int = 0,
) -> None:
    """Draws the given descriptor and, recursively, the sub-descriptors it splits into.

    @param descriptor: the descriptor to draw, e.g. a triangle
    @param canvas: the canvas to draw on
    @param canvas_height: the height of the canvas (y grows downwards on a canvas, upwards in a descriptor)
    @param depth: the number of levels to draw: 0 draws nothing, 1 only the descriptor itself, 2 also its
    sub-descriptors, and so on
    @param x_offset: how far to the right the drawing is moved
    """
    if depth <= 0:
        return

    # draw the descriptor itself, then each of its sub-descriptors with one level less:
    descriptor.draw(canvas, canvas_height, x_offset, y_offset=0)
    for sub_descriptor in descriptor.split_into_sub_descriptors():
        draw_recursive_split(sub_descriptor, canvas, canvas_height, depth - 1, x_offset)


def draw_split_depths(
    descriptor: Descriptor,
    canvas: Canvas,
    canvas_height: int,
    depths: int,
    slot_width: int,
) -> None:
    """Draws the recursive split of the given descriptor for the depths 1 to ``depths`` side by side.

    The canvas is cut into slots of equal width, counted from 0 at the left; depth d is drawn into slot d - 1.

    @param descriptor: the descriptor to draw, e.g. a triangle
    @param canvas: the canvas to draw on
    @param canvas_height: the height of the canvas
    @param depths: the largest depth to draw, see :func:`draw_recursive_split`
    @param slot_width: the width of a slot, i.e. how far each drawing is to the right of the previous one
    """
    # draw all depths in one shot, each one slot further to the right:
    with hold_canvas():
        for depth in range(1, depths + 1):
            draw_recursive_split(
                descriptor,
                canvas,
                canvas_height,
                depth,
                x_offset=(depth - 1) * slot_width,
            )


def draw_containment_grid(
    triangle: Triangle,
    canvas: Canvas,
    canvas_width: int,
    canvas_height: int,
    step: int,
) -> None:
    """Draws one small square for every grid point of the canvas: white if the triangle contains the point, pink
    otherwise.

    The square is centred on its grid point, so that the squares of the points on the edges of the canvas are partly
    visible.

    @param triangle: the triangle whose :meth:`Triangle.contains` is shown
    @param canvas: the canvas to draw on
    @param canvas_width: the width of the canvas; the grid points have the x coordinates 0, ``step``, 2 * ``step``
    and so on, up to and including ``canvas_width``
    @param canvas_height: the height of the canvas; the y coordinates run the same way up to and including
    ``canvas_height``
    @param step: the distance of two neighbouring grid points, a whole number of at least 1
    @raise ValueError: if ``step`` is smaller than 1
    """
    # check the step before holding the canvas: ipycanvas does not end its hold mode when an error leaves the block:
    if step < 1:
        raise ValueError(f"step must be at least 1, but is {step}")

    with hold_canvas():
        for x in range(0, canvas_width + 1, step):
            for y in range(0, canvas_height + 1, step):
                # choose the colour by the containment check:
                canvas.fill_style = (
                    INSIDE_COLOUR if triangle.contains(Vector(x, y)) else OUTSIDE_COLOUR
                )

                # draw the square centred on the point; y grows downwards on a canvas:
                canvas.fill_rect(
                    x - GRID_SQUARE_SIZE / 2,
                    canvas_height - y - GRID_SQUARE_SIZE / 2,
                    GRID_SQUARE_SIZE,
                    GRID_SQUARE_SIZE,
                )


@dataclass(frozen=True)
class _WholeNumberBox:
    """The whole-number points of the bounding box of a triangle, i.e. of the smallest rectangle with sides parallel
    to the axes that contains the triangle: all (x, y) with ``min_x`` <= x <= ``max_x`` and ``min_y`` <= y <=
    ``max_y``. The box has no such point if ``min_x`` > ``max_x`` or ``min_y`` > ``max_y``.
    """

    min_x: int
    max_x: int
    min_y: int
    max_y: int

    def is_empty(self) -> bool:
        """Returns whether the box has no whole-number point."""
        return self.min_x > self.max_x or self.min_y > self.max_y


def _whole_number_box(triangle: Triangle) -> _WholeNumberBox:
    """Returns the whole-number points of the bounding box of the given triangle.

    @param triangle: the triangle
    @return: the box, computed from the three corners A, A + AB and A + AC of the triangle
    """
    # the three corners of the triangle:
    corners: list[Vector] = [
        triangle.A,
        triangle.A + triangle.AB,
        triangle.A + triangle.AC,
    ]
    xs: list[float] = [corner.x for corner in corners]
    ys: list[float] = [corner.y for corner in corners]

    # round the smallest coordinate up and the largest one down, to stay inside the bounding box:
    return _WholeNumberBox(
        min_x=math.ceil(min(xs)),
        max_x=math.floor(max(xs)),
        min_y=math.ceil(min(ys)),
        max_y=math.floor(max(ys)),
    )


def random_vectors_in(
    triangle: Triangle, count: int, rng: random.Random
) -> list[Vector]:
    """Returns random points with whole-number coordinates inside the given triangle.

    Each point is found by rejection sampling: draw a random whole-number point of the bounding box of the triangle,
    and repeat until :meth:`Triangle.contains` accepts it. A point can come up more than once.

    @param triangle: the triangle; its corners A, A + AB and A + AC must be in counterclockwise order and must not
    lie on one line
    @param count: the number of points
    @param rng: the random number generator to draw from; the same seed gives the same points
    @return: the points, in the order they were drawn
    @raise ValueError: if the corners of the triangle are in clockwise order (:meth:`Triangle.contains` then accepts
    no point) or lie on one line (the triangle then has no area), or if none of ``MAX_ATTEMPTS_PER_POINT`` (10 000)
    random points in a row is inside the triangle, e.g. because the triangle contains no whole-number point
    """
    # the cross product of AB and AC is positive exactly for counterclockwise corners that span an area:
    cross_product: float = triangle.AB.x * triangle.AC.y - triangle.AB.y * triangle.AC.x
    if cross_product <= 0:
        raise ValueError(
            f"the corners of the triangle {triangle} must be in counterclockwise order and must not lie on one line"
        )

    # without a whole-number point in the bounding box, there is none in the triangle either:
    box: _WholeNumberBox = _whole_number_box(triangle)
    if box.is_empty():
        raise ValueError(f"the triangle {triangle} contains no whole-number point")

    # draw the points one by one:
    vectors: list[Vector] = []
    for _ in range(count):
        # draw from the bounding box until a point is inside the triangle:
        for _attempt in range(MAX_ATTEMPTS_PER_POINT):
            candidate: Vector = Vector(
                rng.randint(box.min_x, box.max_x), rng.randint(box.min_y, box.max_y)
            )
            if triangle.contains(candidate):
                vectors.append(candidate)
                break
        else:
            raise ValueError(
                f"none of {MAX_ATTEMPTS_PER_POINT} random whole-number points is inside the triangle {triangle}"
            )
    return vectors


def grid_points_in(triangle: Triangle, step: int = 1) -> list[Vector]:
    """Returns all points inside the given triangle that lie on a grid of whole-number points.

    The grid starts at the smallest whole-number x and y coordinates of the bounding box of the triangle; from there,
    its points are ``step`` apart in both directions.

    @param triangle: the triangle
    @param step: the distance of two neighbouring grid points, a whole number of at least 1
    @return: the grid points the triangle contains, ordered by x and then by y
    @raise ValueError: if ``step`` is smaller than 1
    """
    if step < 1:
        raise ValueError(f"step must be at least 1, but is {step}")

    # check every grid point of the bounding box:
    box: _WholeNumberBox = _whole_number_box(triangle)
    return [
        Vector(x, y)
        for x in range(box.min_x, box.max_x + 1, step)
        for y in range(box.min_y, box.max_y + 1, step)
        if triangle.contains(Vector(x, y))
    ]


def insert_random_keys(
    tree: ChristmasTree[Vector, str], triangle: Triangle, count: int, rng: random.Random
) -> list[Vector]:
    """Puts random points of the given triangle into the tree; the value of a point is its running number.

    @param tree: the tree to put the points into
    @param triangle: the triangle to take the points from, see :func:`random_vectors_in`; usually the triangle of
    the tree
    @param count: the number of points
    @param rng: the random number generator to draw from
    @return: the points put, in that order; point i (counted from 0) has the value ``str(i)``
    @raise ValueError: see :func:`random_vectors_in`
    """
    # draw all keys first, then put them with their running number:
    keys: list[Vector] = random_vectors_in(triangle, count, rng)
    for i, key in enumerate(keys):
        tree.put(key, str(i))
    return keys


def animate_growth(
    tree: ChristmasTree[Vector, str],
    triangle: Triangle,
    canvas: Canvas,
    canvas_height: int,
    frames: int,
    keys_per_frame: int,
    rng: random.Random,
    pause: float = 0.2,
) -> None:
    """Shows the tree growing: every frame puts more random points into the tree and draws it again in the same
    place.

    @param tree: the tree to fill and draw
    @param triangle: the triangle to take the points from, see :func:`insert_random_keys`
    @param canvas: the canvas to draw on; it is cleared before every frame
    @param canvas_height: the height of the canvas
    @param frames: the number of frames
    @param keys_per_frame: the number of points put before each frame is drawn
    @param rng: the random number generator to draw from
    @param pause: the seconds to wait after each frame; 0 does not wait
    @raise ValueError: see :func:`random_vectors_in`
    """
    for _ in range(frames):
        # put the keys before holding the canvas: ipycanvas does not end its hold mode when an error leaves the
        # block, so nothing that can fail (such as drawing the random keys) happens inside it:
        insert_random_keys(tree, triangle, keys_per_frame, rng)

        # replace the previous frame by the tree with more keys, in one shot:
        with hold_canvas():
            canvas.clear()
            tree.draw(canvas, canvas_height=canvas_height)

        # give the viewer time to see the frame:
        if pause > 0:
            time.sleep(pause)


def draw_growth_snapshots(
    tree: ChristmasTree[Vector, str],
    triangle: Triangle,
    canvas: Canvas,
    canvas_height: int,
    snapshots: int,
    keys_per_snapshot: int,
    rng: random.Random,
    slot_width: int,
    gap: int,
) -> None:
    """Shows the tree growing as a row of snapshots: before each snapshot, more random points are put into the tree;
    the snapshots are drawn side by side, and the canvas is not cleared.

    @param tree: the tree to fill and draw
    @param triangle: the triangle to take the points from, see :func:`insert_random_keys`
    @param canvas: the canvas to draw on
    @param canvas_height: the height of the canvas
    @param snapshots: the number of snapshots
    @param keys_per_snapshot: the number of points put before each snapshot is drawn
    @param rng: the random number generator to draw from
    @param slot_width: the width of a snapshot, usually the width of the triangle of the tree
    @param gap: the free space between two neighbouring snapshots; snapshot s (counted from 0) is drawn
    s * (``slot_width`` + ``gap``) to the right
    @raise ValueError: see :func:`random_vectors_in`
    """
    for snapshot in range(snapshots):
        # put the keys before holding the canvas: ipycanvas does not end its hold mode when an error leaves the
        # block, so nothing that can fail (such as drawing the random keys) happens inside it:
        insert_random_keys(tree, triangle, keys_per_snapshot, rng)

        # draw the tree into the next slot, in one shot:
        with hold_canvas():
            tree.draw(
                canvas,
                canvas_height=canvas_height,
                x_offset=snapshot * (slot_width + gap),
            )


@dataclass
class LookupDemo:
    """Two keys that are not stored in a tree and that the bloom filter of its root treats differently, see
    :func:`lookup_demo`."""

    # a key whose filter bit at the root is not set: the root answers the lookup without asking a child:
    filtered_out: Vector
    # a key whose filter bit at the root is set by other keys (a false positive): the root lets the lookup through,
    # and nothing is found:
    false_positive: Vector


def lookup_demo(
    tree: ChristmasTree[Vector, str], candidates: Iterable[Vector]
) -> LookupDemo:
    """Finds two keys that are not stored in the tree: one that the bloom filter of the root filters out, and one
    that it lets through (a false positive).

    Only candidates for which :meth:`ChristmasTree.get` yields nothing are considered, so neither key is stored.
    Which filter bits are set depends on the hash values of the stored keys and thus on the Python build, so pass
    many candidates, e.g. :func:`grid_points_in` of the triangle of the tree.

    @param tree: the tree; its root must be a :class:`ChristmasTree.CrystalBallBufferedInnerNode`
    @param candidates: the keys to choose from, in the order they are tried; each must lie inside the triangle of
    the tree
    @return: the first candidate of each kind
    @raise TypeError: if the root of the tree is not a crystal-ball node, i.e. has no bloom filter
    @raise ValueError: if one of the two kinds, or both, do not exist among the candidates; the message names the
    missing kinds. If every bit of the filter of the root is set, no key can be filtered out, and the message says
    so
    """
    # only a crystal-ball node has a bloom filter:
    root = tree.root
    if not isinstance(root, ChristmasTree.CrystalBallBufferedInnerNode):
        raise TypeError(
            "the root of the tree is not a crystal-ball node, so it has no bloom filter; build the tree with "
            'ChristmasTree.InnerNodeFactory(config="crystalball") and at least one inner node level'
        )

    filtered_out: Vector | None = None
    false_positive: Vector | None = None
    for candidate in candidates:
        # skip the keys that are stored in the tree:
        if any(True for _ in tree.get(candidate)):
            continue

        # keep the first key of each kind:
        if root.might_contain(candidate):
            if false_positive is None:
                false_positive = candidate
        elif filtered_out is None:
            filtered_out = candidate

        # stop as soon as both kinds are found:
        if filtered_out is not None and false_positive is not None:
            return LookupDemo(filtered_out=filtered_out, false_positive=false_positive)

    # a filter whose bits are all set lets every key through, so no candidate can be filtered out:
    if filtered_out is None and all(root.poor_mans_bloom_filter):
        raise ValueError(
            "every bit of the bloom filter of the root is set, so the filter lets every key through and no key is "
            "filtered out; store fewer keys in the tree"
        )

    # name the kinds that are missing:
    missing_kinds: list[str] = []
    if filtered_out is None:
        missing_kinds.append("whose filter bit at the root is not set")
    if false_positive is None:
        missing_kinds.append("whose filter bit at the root is set (a false positive)")
    if len(missing_kinds) == 2:
        raise ValueError(
            f"none of the candidates is a key that is not stored: neither one {missing_kinds[0]} nor one "
            f"{missing_kinds[1]}; pass more candidates"
        )
    raise ValueError(
        f"none of the candidates is a key that is not stored and {missing_kinds[0]}; pass more candidates"
    )
