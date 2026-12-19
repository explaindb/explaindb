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
"""Tests of the DOT text that ``BPlusTree.show`` hands to graphviz to draw a B+-tree."""

import unittest
from typing import cast

from system.indexes.btree import BPlusTree

# the first line of the HTML-like table that draws a node:
TABLE: str = '\t\t<TABLE BORDER="0" CELLBORDER="1" CELLSPACING="0" CELLPADDING="4">\n'


def small_tree() -> BPlusTree[int, str]:
    """Returns a B+-tree with inner capacity 1 and leaf capacity 2 that maps the keys 1, 2, 3 to "a", "b", "c".

    @return: a tree whose root holds the key 2 above the leaves [1] and [2, 3]
    """
    tree: BPlusTree[int, str] = BPlusTree[int, str](inner_capacity=1, leaf_capacity=2)
    for key, value in [(1, "a"), (2, "b"), (3, "c")]:
        tree.put(key, value)
    return tree


class DotTest(unittest.TestCase):
    """Tests for the ``dot`` methods of the nodes of :class:`BPlusTree`."""

    def test_dot_text_of_a_tree_with_leaves(self) -> None:
        """The DOT text draws each node as an HTML-like table whose rows hold only table cells.

        The inner node is one row of pointers (ports p0, p1) around its key; each leaf is a row of keys above a row of
        values, with one cell per slot. Edges lead from each pointer to its child and link the two leaves.
        """
        # the root holds the key 2 above the leaves [1] and [2, 3]:
        tree: BPlusTree[int, str] = small_tree()
        root: BPlusTree.Inner = cast(BPlusTree.Inner, tree.root)
        left, right = root.children

        # the expected DOT text, node by node from the root; the node ids come from a counter shared by all trees:
        expected: str = "".join(
            [
                # the root: one row with the pointers p0 and p1 around the key 2, and an edge from each pointer:
                f"\t{root.id} [label=<\n",
                TABLE,
                '\t\t\t<TR><TD BGCOLOR="royalblue" PORT="p0"></TD><TD BGCOLOR="khaki1" WIDTH="20">2</TD>'
                '<TD BGCOLOR="royalblue" PORT="p1"></TD></TR>\n',
                "\t\t</TABLE>\n",
                "\t>, shape=plaintext];\n",
                f"\t{root.id}:p0 -> {left.id};\n",
                f"\t{root.id}:p1 -> {right.id};\n",
                # the left leaf: the key 1 above the value "a", an empty slot, and the link to the right leaf:
                f"\t{left.id} [label=<\n",
                TABLE,
                '\t\t\t<TR><TD BGCOLOR="lightgreen" WIDTH="20">1</TD><TD BGCOLOR="lightgreen" WIDTH="20"></TD></TR>\n',
                '\t\t\t<TR><TD BGCOLOR="silver" WIDTH="20">a</TD><TD BGCOLOR="silver" WIDTH="20"></TD></TR>\n',
                "\t\t</TABLE>\n",
                "\t>, shape=plaintext, margin=0];\n",
                f"\t{left.id} -> {right.id} [dir=both, arrowsize=0.5, constraint=false];\n",
                # the right leaf: the keys 2 and 3 above the values "b" and "c", and no link, as it is the last leaf:
                f"\t{right.id} [label=<\n",
                TABLE,
                '\t\t\t<TR><TD BGCOLOR="lightgreen" WIDTH="20">2</TD><TD BGCOLOR="lightgreen" WIDTH="20">3</TD></TR>\n',
                '\t\t\t<TR><TD BGCOLOR="silver" WIDTH="20">b</TD><TD BGCOLOR="silver" WIDTH="20">c</TD></TR>\n',
                "\t\t</TABLE>\n",
                "\t>, shape=plaintext, margin=0];\n",
            ]
        )
        self.assertEqual(expected, root.dot(""))

    def test_dot_text_of_a_tree_with_counting_leaves(self) -> None:
        """The DOT text draws each counting leaf as an HTML-like table whose rows hold only table cells.

        A counting leaf is a row with the word "count" above a row with the number of put calls, 15 points high for
        small counts.
        """
        # the same tree with counting leaves, whose counts start at zero; putting the keys 1, 2, 3 again counts one
        # put call in the left leaf (key 1) and two in the right leaf (keys 2 and 3):
        tree: BPlusTree[int, str] = small_tree()
        tree.convert_to_counting_leaf_tree()
        for key, value in [(1, "a"), (2, "b"), (3, "c")]:
            tree.put(key, value)
        root: BPlusTree.Inner = cast(BPlusTree.Inner, tree.root)
        left, right = root.children

        # the expected DOT text, node by node from the root:
        expected: str = "".join(
            [
                # the root, as in the tree with leaves:
                f"\t{root.id} [label=<\n",
                TABLE,
                '\t\t\t<TR><TD BGCOLOR="royalblue" PORT="p0"></TD><TD BGCOLOR="khaki1" WIDTH="20">2</TD>'
                '<TD BGCOLOR="royalblue" PORT="p1"></TD></TR>\n',
                "\t\t</TABLE>\n",
                "\t>, shape=plaintext];\n",
                f"\t{root.id}:p0 -> {left.id};\n",
                f"\t{root.id}:p1 -> {right.id};\n",
                # the left counting leaf has counted one put call; counting leaves are not linked to each other:
                f"\t{left.id} [label=<\n",
                TABLE,
                '\t\t\t<TR><TD BGCOLOR="lightgreen" WIDTH="20">count</TD></TR>\n',
                '\t\t\t<TR><TD BGCOLOR="silver" WIDTH="20" HEIGHT="15">1</TD></TR>\n',
                "\t\t</TABLE>\n",
                "\t>, shape=plaintext, margin=0];\n",
                # the right counting leaf has counted two put calls:
                f"\t{right.id} [label=<\n",
                TABLE,
                '\t\t\t<TR><TD BGCOLOR="lightgreen" WIDTH="20">count</TD></TR>\n',
                '\t\t\t<TR><TD BGCOLOR="silver" WIDTH="20" HEIGHT="15">2</TD></TR>\n',
                "\t\t</TABLE>\n",
                "\t>, shape=plaintext, margin=0];\n",
            ]
        )
        self.assertEqual(expected, root.dot(""))


if __name__ == "__main__":
    unittest.main()
