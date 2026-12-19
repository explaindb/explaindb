// Code generated from system/tests/indexes/test_btree_dot.py. DO NOT EDIT.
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

//! Tests of the DOT text that `BPlusTree::show` prints to draw a B+-tree, the text Python's `show` hands to graphviz
//! (Python: `system/tests/indexes/test_btree_dot.py`).

use explaindb::BPlusTree;
use explaindb::indexes::btree::Node;

/// The first line of the HTML-like table that draws a node.
const TABLE: &str =
    "\t\t<TABLE BORDER=\"0\" CELLBORDER=\"1\" CELLSPACING=\"0\" CELLPADDING=\"4\">\n";

/// Returns a B+-tree with inner capacity 1 and leaf capacity 2 that maps the keys 1, 2, 3 to "a", "b", "c": a tree
/// whose root holds the key 2 above the leaves [1] and [2, 3].
fn small_tree() -> BPlusTree<i64, String> {
    let mut tree: BPlusTree<i64, String> = BPlusTree::new(1, 2);
    for (key, value) in [(1, "a"), (2, "b"), (3, "c")] {
        tree.put(key, value.to_string());
    }
    tree
}

/// Returns the two children of the root of `tree`, from left to right (Python: `cast` to `Inner` and
/// `left, right = root.children`); panics if the root is not an inner node with two children.
fn children_of_root(tree: &BPlusTree<i64, String>) -> [Node<i64, String>; 2] {
    match &tree.root {
        Node::Inner(inner) => inner.borrow().children.clone().try_into().unwrap_or_else(
            |children: Vec<Node<i64, String>>| {
                panic!("expected a root with two children, not {}", children.len())
            },
        ),
        _ => panic!("expected an inner node as the root"),
    }
}

/// The DOT text draws each node as an HTML-like table whose rows hold only table cells.
///
/// The inner node is one row of pointers (ports p0, p1) around its key; each leaf is a row of keys above a row of
/// values, with one cell per slot. Edges lead from each pointer to its child and link the two leaves.
#[test]
fn test_dot_text_of_a_tree_with_leaves() {
    // the root holds the key 2 above the leaves [1] and [2, 3]:
    let tree: BPlusTree<i64, String> = small_tree();
    let [left, right]: [Node<i64, String>; 2] = children_of_root(&tree);

    // the expected DOT text, node by node from the root; the node ids come from a counter shared by all trees:
    let expected: String = format!(
        concat!(
            // the root: one row with the pointers p0 and p1 around the key 2, and an edge from each pointer:
            "\t{root} [label=<\n",
            "{table}",
            "\t\t\t<TR><TD BGCOLOR=\"royalblue\" PORT=\"p0\"></TD><TD BGCOLOR=\"khaki1\" WIDTH=\"20\">2</TD>",
            "<TD BGCOLOR=\"royalblue\" PORT=\"p1\"></TD></TR>\n",
            "\t\t</TABLE>\n",
            "\t>, shape=plaintext];\n",
            "\t{root}:p0 -> {left};\n",
            "\t{root}:p1 -> {right};\n",
            // the left leaf: the key 1 above the value "a", an empty slot, and the link to the right leaf:
            "\t{left} [label=<\n",
            "{table}",
            "\t\t\t<TR><TD BGCOLOR=\"lightgreen\" WIDTH=\"20\">1</TD><TD BGCOLOR=\"lightgreen\" WIDTH=\"20\"></TD></TR>\n",
            "\t\t\t<TR><TD BGCOLOR=\"silver\" WIDTH=\"20\">a</TD><TD BGCOLOR=\"silver\" WIDTH=\"20\"></TD></TR>\n",
            "\t\t</TABLE>\n",
            "\t>, shape=plaintext, margin=0];\n",
            "\t{left} -> {right} [dir=both, arrowsize=0.5, constraint=false];\n",
            // the right leaf: the keys 2 and 3 above the values "b" and "c", and no link, as it is the last leaf:
            "\t{right} [label=<\n",
            "{table}",
            "\t\t\t<TR><TD BGCOLOR=\"lightgreen\" WIDTH=\"20\">2</TD><TD BGCOLOR=\"lightgreen\" WIDTH=\"20\">3</TD></TR>\n",
            "\t\t\t<TR><TD BGCOLOR=\"silver\" WIDTH=\"20\">b</TD><TD BGCOLOR=\"silver\" WIDTH=\"20\">c</TD></TR>\n",
            "\t\t</TABLE>\n",
            "\t>, shape=plaintext, margin=0];\n",
        ),
        root = tree.root.id(),
        left = left.id(),
        right = right.id(),
        table = TABLE
    );
    assert_eq!(expected, tree.root.dot(String::new()));
}

/// The DOT text draws each counting leaf as an HTML-like table whose rows hold only table cells.
///
/// A counting leaf is a row with the word "count" above a row with the number of put calls, 15 points high for small
/// counts.
#[test]
fn test_dot_text_of_a_tree_with_counting_leaves() {
    // the same tree with counting leaves, whose counts start at zero; putting the keys 1, 2, 3 again counts one
    // put call in the left leaf (key 1) and two in the right leaf (keys 2 and 3):
    let mut tree: BPlusTree<i64, String> = small_tree();
    tree.convert_to_counting_leaf_tree().unwrap();
    for (key, value) in [(1, "a"), (2, "b"), (3, "c")] {
        tree.put(key, value.to_string());
    }
    let [left, right]: [Node<i64, String>; 2] = children_of_root(&tree);

    // the expected DOT text, node by node from the root:
    let expected: String = format!(
        concat!(
            // the root, as in the tree with leaves:
            "\t{root} [label=<\n",
            "{table}",
            "\t\t\t<TR><TD BGCOLOR=\"royalblue\" PORT=\"p0\"></TD><TD BGCOLOR=\"khaki1\" WIDTH=\"20\">2</TD>",
            "<TD BGCOLOR=\"royalblue\" PORT=\"p1\"></TD></TR>\n",
            "\t\t</TABLE>\n",
            "\t>, shape=plaintext];\n",
            "\t{root}:p0 -> {left};\n",
            "\t{root}:p1 -> {right};\n",
            // the left counting leaf has counted one put call; counting leaves are not linked to each other:
            "\t{left} [label=<\n",
            "{table}",
            "\t\t\t<TR><TD BGCOLOR=\"lightgreen\" WIDTH=\"20\">count</TD></TR>\n",
            "\t\t\t<TR><TD BGCOLOR=\"silver\" WIDTH=\"20\" HEIGHT=\"15\">1</TD></TR>\n",
            "\t\t</TABLE>\n",
            "\t>, shape=plaintext, margin=0];\n",
            // the right counting leaf has counted two put calls:
            "\t{right} [label=<\n",
            "{table}",
            "\t\t\t<TR><TD BGCOLOR=\"lightgreen\" WIDTH=\"20\">count</TD></TR>\n",
            "\t\t\t<TR><TD BGCOLOR=\"silver\" WIDTH=\"20\" HEIGHT=\"15\">2</TD></TR>\n",
            "\t\t</TABLE>\n",
            "\t>, shape=plaintext, margin=0];\n",
        ),
        root = tree.root.id(),
        left = left.id(),
        right = right.id(),
        table = TABLE
    );
    assert_eq!(expected, tree.root.dot(String::new()));
}
