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

# Test modules use self-documenting method/class names and module-level
# fixtures, so pylint's naming and docstring checks are relaxed here.
# pylint: disable=invalid-name,missing-class-docstring,missing-function-docstring
"""Tests for the helpers of the Christmas tree notebook (system/playground/christmas_tree_playground.py)."""

import random
import unittest
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, cast
from unittest import mock

from ipycanvas import Canvas

from system.indexes.christmas_tree import ChristmasTree
from system.indexes.radix_trie import RadixTrie
from system.indexes.utils import Triangle, Vector
from system.playground.christmas_tree_playground import (
    GRID_SQUARE_SIZE,
    INSIDE_COLOUR,
    OUTSIDE_COLOUR,
    LookupDemo,
    animate_growth,
    draw_containment_grid,
    draw_growth_snapshots,
    draw_recursive_split,
    draw_split_depths,
    grid_points_in,
    insert_random_keys,
    lookup_demo,
    random_vectors_in,
)


@dataclass(frozen=True)
class _Square:
    """A rectangle filled on a :class:`_RecordingCanvas`: its upper left corner, its width and height, and the fill
    colour set at the time it was drawn."""

    x: float
    y: float
    width: float
    height: float
    colour: object


class _RecordingCanvas:
    """Stands in for an ipycanvas Canvas: records the polygons and rectangles filled on it, how often it was
    cleared and the names of all methods called on it, and accepts every other drawing call without doing anything.
    """

    def __init__(self) -> None:
        """Creates a canvas on which nothing was drawn yet."""
        # the current fill colour, set by the drawing code like on a real canvas:
        self.fill_style: object = None
        # the corner points of every filled polygon, in drawing order:
        self.polygons: list[list[tuple[float, float]]] = []
        # every filled rectangle, in drawing order:
        self.squares: list[_Square] = []
        # how often clear() was called:
        self.clear_calls: int = 0
        # the name of every method called, in calling order, e.g. "clear" or "fill_polygon":
        self.calls: list[str] = []

    def fill_polygon(self, points: list[tuple[float, float]]) -> None:
        """Records the corner points of a filled polygon."""
        self.calls.append("fill_polygon")
        self.polygons.append(list(points))

    def fill_rect(self, x: float, y: float, width: float, height: float) -> None:
        """Records the upper left corner, the width and the height of a filled rectangle together with the current
        fill colour."""
        self.calls.append("fill_rect")
        self.squares.append(_Square(x, y, width, height, self.fill_style))

    def clear(self) -> None:
        """Counts the call."""
        self.calls.append("clear")
        self.clear_calls += 1

    def __getattr__(self, name: str) -> Callable[..., None]:
        """Returns a function that accepts any arguments and only notes its name in ``calls``, for every drawing
        method without a recorder of its own (Python calls this only for attributes the canvas does not have).
        """
        return lambda *args, **kwargs: self.calls.append(name)

    def as_canvas(self) -> Canvas:
        """Returns this object typed as a Canvas, to pass it to code that expects one."""
        return cast(Canvas, cast(Any, self))


def _new_triangle(size: int) -> Triangle:
    """Returns the triangle with the corners (0, 0), (size, 0) and (size / 2, size)."""
    return Triangle(Vector(0, 0), Vector(size, 0), Vector(size / 2, size))


def _new_crystal_ball_tree(
    triangle: Triangle, number_of_inner_node_levels: int = 1
) -> ChristmasTree[Vector, str]:
    """Returns an empty Christmas tree over the given triangle with 4 children per inner node, whose inner nodes
    are crystal-ball nodes (buffered nodes with a bloom filter)."""
    return ChristmasTree[Vector, str](
        children_per_inner_node=4,
        descriptor=triangle,
        number_of_inner_node_levels=number_of_inner_node_levels,
        inner_node_factory=ChristmasTree.InnerNodeFactory[Vector, str](
            config="crystalball"
        ),
    )


def _left_edges(polygons: list[list[tuple[float, float]]], width: int) -> list[float]:
    """Returns the smallest x of every recorded polygon that is as wide as given, in drawing order."""
    return [
        min(x for x, _ in points)
        for points in polygons
        if max(x for x, _ in points) - min(x for x, _ in points) == width
    ]


def _noting_draw(
    tree: ChristmasTree[Vector, str], note: Callable[[], None]
) -> Callable[..., None]:
    """Returns a stand-in for ``tree.draw`` that first calls ``note`` and then draws the tree with its own draw
    method, so that a test can note something at every drawing and still check what was drawn.

    @param tree: the tree whose draw method the stand-in replaces; it must not be replaced yet
    @param note: the function to call before every drawing, e.g. one that notes the size of the tree
    @return: a function that takes the arguments of ``tree.draw``, to pass as ``side_effect`` of a mock
    """
    # keep the draw method of the tree, before a test replaces it by the stand-in:
    draw: Callable[..., None] = tree.draw

    def noting_draw(*args: Any, **kwargs: Any) -> None:
        """Calls ``note``, then draws the tree with the given arguments."""
        note()
        draw(*args, **kwargs)

    return noting_draw


class RecursiveSplitDrawingTest(unittest.TestCase):
    """Drawing a triangle and the sub-triangles it splits into."""

    def test_each_further_depth_draws_four_times_as_many_new_triangles(self) -> None:
        """Depth 0 draws nothing, depth 1 the triangle itself, and every further depth adds four sub-triangles per
        triangle of the depth before: 0, 1, 1 + 4 = 5 and 1 + 4 + 16 = 21 triangles for the depths 0 to 3.
        """
        triangle: Triangle = _new_triangle(120)

        # draw each depth onto a canvas of its own and count the triangles:
        counts: list[int] = []
        for depth in range(4):
            canvas: _RecordingCanvas = _RecordingCanvas()
            draw_recursive_split(triangle, canvas.as_canvas(), 120, depth)
            counts.append(len(canvas.polygons))
        self.assertEqual(counts, [0, 1, 5, 21])

    def test_x_offset_moves_every_corner_to_the_right_and_keeps_its_height(
        self,
    ) -> None:
        """With an x offset, every corner of every drawn triangle is that much further to the right; its y is
        unchanged."""
        triangle: Triangle = _new_triangle(120)

        # draw the same split twice, once without offset and once 50 to the right:
        plain: _RecordingCanvas = _RecordingCanvas()
        shifted: _RecordingCanvas = _RecordingCanvas()
        draw_recursive_split(triangle, plain.as_canvas(), 120, 2)
        draw_recursive_split(triangle, shifted.as_canvas(), 120, 2, x_offset=50)

        # the outer triangle comes first: its corners (0, 0), (120, 0) and (60, 120) are drawn with y turned around:
        self.assertEqual(plain.polygons[0], [(0, 120), (120, 120), (60, 0)])
        self.assertEqual(
            shifted.polygons,
            [[(x + 50, y) for x, y in points] for points in plain.polygons],
        )

    def test_split_depths_are_drawn_side_by_side_starting_in_the_first_slot(
        self,
    ) -> None:
        """Depth d is drawn into slot d - 1, so depth 1 is at the very left and no slot stays empty."""
        triangle: Triangle = _new_triangle(120)
        canvas: _RecordingCanvas = _RecordingCanvas()
        draw_split_depths(triangle, canvas.as_canvas(), 120, depths=3, slot_width=130)

        # the depths 1 to 3 draw 1 + 5 + 21 triangles in total:
        self.assertEqual(len(canvas.polygons), 27)

        # each depth draws the outer triangle (120 wide) once, at the left edge of its slot:
        self.assertEqual(_left_edges(canvas.polygons, 120), [0, 130, 260])


class ContainmentGridTest(unittest.TestCase):
    """Drawing which grid points of the canvas a triangle contains."""

    def test_grid_has_one_square_per_grid_point_coloured_by_containment(self) -> None:
        """Every grid point of the canvas gets exactly one square, GRID_SQUARE_SIZE wide and high and centred on the
        point: white if the triangle contains the point, pink otherwise."""
        triangle: Triangle = _new_triangle(120)
        canvas: _RecordingCanvas = _RecordingCanvas()
        draw_containment_grid(
            triangle, canvas.as_canvas(), canvas_width=120, canvas_height=120, step=20
        )

        # x and y each take the 7 values 0, 20, ..., 120, and no point is drawn twice:
        self.assertEqual(len(canvas.squares), 49)
        colours: dict[tuple[float, float], object] = {
            (square.x, square.y): square.colour for square in canvas.squares
        }
        self.assertEqual(len(colours), 49)

        # every square is GRID_SQUARE_SIZE, i.e. 2, wide and high, so its upper left corner is 1 to the left of and 1
        # above its point:
        self.assertEqual(GRID_SQUARE_SIZE, 2)
        for square in canvas.squares:
            self.assertEqual(
                (square.width, square.height), (GRID_SQUARE_SIZE, GRID_SQUARE_SIZE)
            )

        # the point (60, 20) is inside the triangle; on the canvas, its y is 120 - 20 = 100:
        self.assertEqual(INSIDE_COLOUR, "#FFFFFF")
        self.assertEqual(colours[(59, 99)], INSIDE_COLOUR)

        # the point (0, 100) is left of the triangle; on the canvas, its y is 120 - 100 = 20:
        self.assertEqual(OUTSIDE_COLOUR, "#ff0066")
        self.assertEqual(colours[(-1, 19)], OUTSIDE_COLOUR)

        # the squares are white exactly for the grid points the triangle contains:
        for square in canvas.squares:
            point: Vector = Vector(square.x + 1, 120 - (square.y + 1))
            self.assertEqual(square.colour == INSIDE_COLOUR, triangle.contains(point))

        # the square of the lower right corner point (120, 0) of the canvas starts inside the canvas, so a part of
        # it is visible:
        self.assertIn((119, 119), colours)

    def test_step_below_1_is_rejected_before_the_canvas_is_held(self) -> None:
        """A step below 1 raises a ValueError that names the step, before the canvas is held, and nothing is drawn."""
        triangle: Triangle = _new_triangle(120)

        for step in [0, -10]:
            with self.subTest(step=step):
                canvas: _RecordingCanvas = _RecordingCanvas()

                # draw with hold_canvas of the module replaced by a mock, which notes whether the canvas was held:
                with mock.patch(
                    "system.playground.christmas_tree_playground.hold_canvas"
                ) as hold_canvas:
                    with self.assertRaisesRegex(
                        ValueError, f"step must be at least 1, but is {step}"
                    ):
                        draw_containment_grid(
                            triangle,
                            canvas.as_canvas(),
                            canvas_width=120,
                            canvas_height=120,
                            step=step,
                        )

                # the canvas was neither held nor drawn on:
                hold_canvas.assert_not_called()
                self.assertEqual(canvas.calls, [])


class RandomVectorsTest(unittest.TestCase):
    """Random whole-number points inside a triangle, and all grid points inside a triangle."""

    def test_random_vectors_are_whole_number_points_inside_the_triangle(self) -> None:
        """The function returns as many points as asked for; each has whole-number coordinates and is inside the
        triangle."""
        triangle: Triangle = _new_triangle(300)
        vectors: list[Vector] = random_vectors_in(triangle, 200, random.Random(42))

        # check the number of points and both properties of every point:
        self.assertEqual(len(vectors), 200)
        for vector in vectors:
            self.assertTrue(triangle.contains(vector))
            self.assertIsInstance(vector.x, int)
            self.assertIsInstance(vector.y, int)

    def test_same_seed_gives_the_same_random_vectors(self) -> None:
        """Two random number generators with the same seed give the same list of points."""
        triangle: Triangle = _new_triangle(300)
        first: list[Vector] = random_vectors_in(triangle, 50, random.Random(7))
        second: list[Vector] = random_vectors_in(triangle, 50, random.Random(7))
        self.assertEqual(first, second)

    def test_count_zero_gives_no_random_vectors(self) -> None:
        """Asking for 0 points returns an empty list."""
        self.assertEqual(random_vectors_in(_new_triangle(300), 0, random.Random(1)), [])

    def test_triangle_without_area_or_with_clockwise_corners_is_rejected(self) -> None:
        """A triangle whose corners lie on one line, or are in clockwise order, raises a ValueError that names the
        problem."""
        # all three corners on the x axis: the triangle has no area:
        flat: Triangle = Triangle(Vector(0, 0), Vector(100, 0), Vector(200, 0))
        with self.assertRaisesRegex(ValueError, "counterclockwise"):
            random_vectors_in(flat, 1, random.Random(1))

        # the corners (0, 0), (150, 300) and (300, 0) are in clockwise order:
        clockwise: Triangle = Triangle(Vector(0, 0), Vector(150, 300), Vector(300, 0))
        with self.assertRaisesRegex(ValueError, "counterclockwise"):
            random_vectors_in(clockwise, 1, random.Random(1))

    def test_triangle_without_whole_number_point_is_rejected(self) -> None:
        """A triangle that contains no whole-number point raises a ValueError instead of sampling forever."""
        # a small triangle strictly between the grid lines; its bounding box has no whole-number point:
        between: Triangle = Triangle(
            Vector(0.2, 0.2), Vector(0.5, 0), Vector(0.25, 0.5)
        )
        with self.assertRaisesRegex(ValueError, "no whole-number point"):
            random_vectors_in(between, 1, random.Random(1))

        # a thin triangle with the corners (0.6, 0.3), (0.7, 0.3) and (1.4, 2.1): its bounding box has the
        # whole-number points (1, 1) and (1, 2), but at x = 1 the triangle only covers y from about 1.07 to 1.2, so
        # it contains neither, and every attempt is rejected, up to the limit:
        thin: Triangle = Triangle(Vector(0.6, 0.3), Vector(0.1, 0), Vector(0.8, 1.8))
        with self.assertRaisesRegex(ValueError, "none of 10000 random"):
            random_vectors_in(thin, 1, random.Random(1))

    def test_grid_points_are_all_points_of_the_grid_inside_the_triangle(self) -> None:
        """The grid points of a triangle are inside it, lie on the grid of the given step and include a known
        point; with step 1 they are all whole-number points of the triangle."""
        triangle: Triangle = _new_triangle(300)

        # a grid of step 10: all points are inside and multiples of 10, e.g. the point (150, 100):
        coarse: list[Vector] = grid_points_in(triangle, step=10)
        for vector in coarse:
            self.assertTrue(triangle.contains(vector))
            self.assertEqual((vector.x % 10, vector.y % 10), (0, 0))
        self.assertIn(Vector(150, 100), coarse)
        self.assertNotIn(Vector(0, 100), coarse)

        # a small triangle with step 1: exactly its whole-number points, ordered by x and then by y:
        small: Triangle = Triangle(Vector(0, 0), Vector(2, 0), Vector(0, 2))
        self.assertEqual(
            grid_points_in(small),
            [
                Vector(0, 0),
                Vector(0, 1),
                Vector(0, 2),
                Vector(1, 0),
                Vector(1, 1),
                Vector(2, 0),
            ],
        )

        # a step below 1 is rejected:
        with self.assertRaisesRegex(ValueError, "step must be at least 1"):
            grid_points_in(triangle, step=0)


class TreeGrowthTest(unittest.TestCase):
    """Filling a Christmas tree with random keys and drawing it while it grows."""

    def test_insert_random_keys_puts_each_key_with_its_running_number(self) -> None:
        """The returned keys are in the tree, and the value of key i is the text of i."""
        triangle: Triangle = _new_triangle(300)
        tree: ChristmasTree[Vector, str] = _new_crystal_ball_tree(triangle)
        keys: list[Vector] = insert_random_keys(tree, triangle, 40, random.Random(3))

        # 40 keys were put, all inside the triangle:
        self.assertEqual(len(keys), 40)
        self.assertEqual(tree.size(), 40)
        self.assertTrue(all(triangle.contains(key) for key in keys))

        # a lookup of key i finds the value str(i) (and more values if the same point was drawn twice):
        for i, key in enumerate(keys):
            self.assertIn(str(i), list(tree.get(key)))

    def test_animation_clears_the_canvas_and_inserts_keys_once_per_frame(self) -> None:
        """An animation of 3 frames with 10 keys per frame puts 10 more keys into the tree before it draws each
        frame, so the frames show 10, 20 and 30 keys; it clears the canvas 3 times, each time before it draws the
        frame, and with pause 0 it does not wait."""
        triangle: Triangle = _new_triangle(300)
        tree: ChristmasTree[Vector, str] = _new_crystal_ball_tree(triangle)
        canvas: _RecordingCanvas = _RecordingCanvas()

        # run the animation with pause 0, with the sleep function of the module replaced by a mock and the draw
        # method of the tree by a stand-in that notes the size of the tree and then draws it:
        sizes: list[int] = []
        with (
            mock.patch.object(
                tree,
                "draw",
                side_effect=_noting_draw(tree, lambda: sizes.append(tree.size())),
            ),
            mock.patch(
                "system.playground.christmas_tree_playground.time.sleep"
            ) as sleep,
        ):
            animate_growth(
                tree,
                triangle,
                canvas.as_canvas(),
                canvas_height=300,
                frames=3,
                keys_per_frame=10,
                rng=random.Random(5),
                pause=0,
            )
        sleep.assert_not_called()

        # each frame is drawn after 10 more keys were put:
        self.assertEqual(sizes, [10, 20, 30])
        self.assertEqual(tree.size(), 30)
        self.assertEqual(canvas.clear_calls, 3)

        # every frame draws the outer triangle (300 wide) at the same place:
        self.assertEqual(_left_edges(canvas.polygons, 300), [0, 0, 0])

        # cut the calls on the canvas into frames, each starting with a clear: the very first call is a clear, so
        # nothing is drawn before it, and every clear is followed by the drawing of its frame:
        self.assertEqual(canvas.calls[0], "clear")
        frames: list[list[str]] = []
        for call in canvas.calls:
            if call == "clear":
                frames.append([])
            else:
                frames[-1].append(call)
        self.assertEqual(len(frames), 3)
        for calls_of_frame in frames:
            self.assertIn("fill_polygon", calls_of_frame)

    def test_animation_waits_for_the_pause_after_every_frame(self) -> None:
        """With a pause above 0, the animation sleeps for the pause once after each frame: it draws a frame, then
        waits, and only then draws the next frame."""
        triangle: Triangle = _new_triangle(300)
        tree: ChristmasTree[Vector, str] = _new_crystal_ball_tree(triangle)
        canvas: _RecordingCanvas = _RecordingCanvas()

        # run 2 frames with a pause of half a second; the mock in place of sleep returns at once; it and the stand-in
        # for the draw method of the tree note each pause and each drawing in one list:
        events: list[str] = []
        with (
            mock.patch.object(
                tree,
                "draw",
                side_effect=_noting_draw(tree, lambda: events.append("draw")),
            ),
            mock.patch(
                "system.playground.christmas_tree_playground.time.sleep",
                side_effect=lambda seconds: events.append("sleep"),
            ) as sleep,
        ):
            animate_growth(
                tree,
                triangle,
                canvas.as_canvas(),
                canvas_height=300,
                frames=2,
                keys_per_frame=5,
                rng=random.Random(5),
                pause=0.5,
            )
        self.assertEqual(sleep.call_args_list, [mock.call(0.5), mock.call(0.5)])

        # every pause follows the drawing of its frame:
        self.assertEqual(events, ["draw", "sleep", "draw", "sleep"])

    def test_failing_insert_raises_before_anything_is_cleared_or_drawn(self) -> None:
        """If the keys of a frame or snapshot cannot be inserted, the error reaches the caller, and the canvas is
        neither cleared nor drawn on for that frame or snapshot."""
        tree: ChristmasTree[Vector, str] = _new_crystal_ball_tree(_new_triangle(300))

        # a triangle with clockwise corners, from which no random key can be taken:
        clockwise: Triangle = Triangle(Vector(0, 0), Vector(150, 300), Vector(300, 0))

        # the animation fails in its first frame without touching the canvas:
        animation_canvas: _RecordingCanvas = _RecordingCanvas()
        with self.assertRaisesRegex(ValueError, "counterclockwise"):
            animate_growth(
                tree,
                clockwise,
                animation_canvas.as_canvas(),
                canvas_height=300,
                frames=2,
                keys_per_frame=5,
                rng=random.Random(5),
                pause=0,
            )
        self.assertEqual(animation_canvas.calls, [])

        # the row of snapshots fails in its first snapshot without touching the canvas:
        snapshot_canvas: _RecordingCanvas = _RecordingCanvas()
        with self.assertRaisesRegex(ValueError, "counterclockwise"):
            draw_growth_snapshots(
                tree,
                clockwise,
                snapshot_canvas.as_canvas(),
                canvas_height=300,
                snapshots=2,
                keys_per_snapshot=5,
                rng=random.Random(5),
                slot_width=300,
                gap=20,
            )
        self.assertEqual(snapshot_canvas.calls, [])
        self.assertEqual(tree.size(), 0)

    def test_snapshots_are_drawn_side_by_side_without_clearing(self) -> None:
        """A row of 3 snapshots with 10 keys each puts 10 more keys into the tree before it draws each snapshot, so
        the snapshots show 10, 20 and 30 keys; it never clears the canvas and draws snapshot s at the x offset
        s * (slot width + gap)."""
        triangle: Triangle = _new_triangle(200)
        tree: ChristmasTree[Vector, str] = _new_crystal_ball_tree(triangle)
        canvas: _RecordingCanvas = _RecordingCanvas()

        # draw 3 snapshots that are 200 wide, with 20 free space in between, with the draw method of the tree
        # replaced by a stand-in that notes the size of the tree and then draws it:
        sizes: list[int] = []
        with mock.patch.object(
            tree,
            "draw",
            side_effect=_noting_draw(tree, lambda: sizes.append(tree.size())),
        ):
            draw_growth_snapshots(
                tree,
                triangle,
                canvas.as_canvas(),
                canvas_height=200,
                snapshots=3,
                keys_per_snapshot=10,
                rng=random.Random(5),
                slot_width=200,
                gap=20,
            )

        # each snapshot is drawn after 10 more keys were put:
        self.assertEqual(sizes, [10, 20, 30])
        self.assertEqual(tree.size(), 30)
        self.assertEqual(canvas.clear_calls, 0)

        # the outer triangle (200 wide) of the snapshots starts at 0, 220 and 440:
        self.assertEqual(_left_edges(canvas.polygons, 200), [0, 220, 440])


class LookupDemoTest(unittest.TestCase):
    """Finding keys that are not stored and that the bloom filter of the root filters out or lets through."""

    def test_lookup_demo_finds_a_filtered_out_key_and_a_false_positive(self) -> None:
        """Both keys of the demo are not stored in the tree; the root cannot contain the first one and might
        contain the second one."""
        triangle: Triangle = _new_triangle(300)

        for levels in [1, 2]:
            with self.subTest(number_of_inner_node_levels=levels):
                # put 40 random keys into a tree with crystal-ball nodes:
                tree: ChristmasTree[Vector, str] = _new_crystal_ball_tree(
                    triangle, number_of_inner_node_levels=levels
                )
                keys: list[Vector] = insert_random_keys(
                    tree, triangle, 40, random.Random(11)
                )

                # choose the two keys among all whole-number points of the triangle:
                demo: LookupDemo = lookup_demo(tree, grid_points_in(triangle))

                # neither key was inserted, and a lookup finds nothing for either:
                self.assertNotIn(demo.filtered_out, keys)
                self.assertNotIn(demo.false_positive, keys)
                self.assertEqual(list(tree.get(demo.filtered_out)), [])
                self.assertEqual(list(tree.get(demo.false_positive)), [])

                # the bloom filter of the root tells them apart:
                root: RadixTrie.AbstractNode | None = tree.root
                assert isinstance(root, ChristmasTree.CrystalBallBufferedInnerNode)
                self.assertFalse(root.might_contain(demo.filtered_out))
                self.assertTrue(root.might_contain(demo.false_positive))

    def test_lookup_demo_needs_a_tree_whose_root_has_a_bloom_filter(self) -> None:
        """A tree whose root is a buffered node without bloom filter raises a TypeError."""
        triangle: Triangle = _new_triangle(300)
        tree: ChristmasTree[Vector, str] = ChristmasTree[Vector, str](
            children_per_inner_node=4,
            descriptor=triangle,
            number_of_inner_node_levels=1,
            inner_node_factory=ChristmasTree.InnerNodeFactory[Vector, str](
                config="buffered"
            ),
        )
        with self.assertRaisesRegex(TypeError, "not a crystal-ball node"):
            lookup_demo(tree, grid_points_in(triangle, step=10))

    def test_lookup_demo_reports_which_kind_of_key_is_missing(self) -> None:
        """If the candidates lack a filtered-out key, a false positive or both, a ValueError names exactly the
        missing kinds."""
        triangle: Triangle = _new_triangle(300)
        unset: str = "whose filter bit at the root is not set"
        false_positive: str = (
            r"whose filter bit at the root is set \(a false positive\)"
        )

        # an empty tree has no filter bit set, so no candidate is a false positive:
        empty_tree: ChristmasTree[Vector, str] = _new_crystal_ball_tree(triangle)
        with self.assertRaisesRegex(
            ValueError, f"is not stored and {false_positive}; pass more candidates"
        ):
            lookup_demo(empty_tree, grid_points_in(triangle, step=10))

        # put 40 keys into a tree and collect points that are not stored but whose filter bit is set:
        tree: ChristmasTree[Vector, str] = _new_crystal_ball_tree(triangle)
        keys: list[Vector] = insert_random_keys(tree, triangle, 40, random.Random(11))
        root: RadixTrie.AbstractNode | None = tree.root
        assert isinstance(root, ChristmasTree.CrystalBallBufferedInnerNode)
        let_through: list[Vector] = [
            point
            for point in grid_points_in(triangle, step=5)
            if point not in keys and root.might_contain(point)
        ]
        self.assertGreater(len(let_through), 0)

        # with only such points as candidates, no key is filtered out:
        with self.assertRaisesRegex(
            ValueError, f"is not stored and {unset}; pass more candidates"
        ):
            lookup_demo(tree, let_through)

        # the stored keys themselves are skipped, so with them as the only candidates both kinds are missing; the
        # same holds without any candidate:
        both: str = (
            f"is not stored: neither one {unset} nor one {false_positive}; pass more candidates"
        )
        with self.assertRaisesRegex(ValueError, both):
            lookup_demo(tree, keys)
        with self.assertRaisesRegex(ValueError, both):
            lookup_demo(tree, [])

    def test_lookup_demo_says_so_when_every_bit_of_the_filter_of_the_root_is_set(
        self,
    ) -> None:
        """If every bit of the bloom filter of the root is set, the filter lets every key through; the ValueError
        says so and asks for fewer stored keys, as more candidates cannot help."""
        triangle: Triangle = _new_triangle(300)

        # put 3000 keys into a tree: far more than the filter of the root has bits, so all its bits are set:
        tree: ChristmasTree[Vector, str] = _new_crystal_ball_tree(triangle)
        insert_random_keys(tree, triangle, 3000, random.Random(11))
        root: RadixTrie.AbstractNode | None = tree.root
        assert isinstance(root, ChristmasTree.CrystalBallBufferedInnerNode)
        self.assertTrue(all(root.poor_mans_bloom_filter))

        # even with every whole-number point of the triangle as candidate, no key is filtered out:
        with self.assertRaisesRegex(
            ValueError,
            "every bit of the bloom filter of the root is set.*store fewer keys",
        ):
            lookup_demo(tree, grid_points_in(triangle))


if __name__ == "__main__":
    unittest.main()
