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

"""Adaptive radix tree (ART): a radix tree whose inner nodes grow with their number of children."""

from __future__ import annotations

import copy
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import ClassVar, Iterator

from system.interfaces.indexing.Index import KeyValueStore, PutInfo

# The module follows the paper that introduced the adaptive radix tree: V. Leis, A. Kemper, T. Neumann, "The Adaptive
# Radix Tree: ARTful Indexing for Main-Memory Databases", International Conference on Data Engineering (ICDE) 2013.
# Its terms are used here:
#
# - span: the number of bits of a key that one level uses; here 8, so a level uses one byte, the "partial key";
# - an inner node maps partial keys to children; there are four types of inner nodes, named by their capacity;
# - lazy expansion: an inner node is created only if it is needed to tell at least two leaves apart;
# - path compression: an inner node with a single child is merged into that child, which remembers the partial keys
#   of the merged nodes as its "compressed path", here called prefix.

# the size of the header of an inner node and of a pointer in bytes, as the paper assumes for its sizes (Table I):
HEADER_BYTES: int = 16
POINTER_BYTES: int = 8
# the number of values of a partial key of one byte:
PARTIAL_KEYS: int = 256


@dataclass
class Leaf[Value]:
    """A leaf of an adaptive radix tree: one key and its value (a "single-value leaf" of the paper).

    The leaf holds the whole key: with lazy expansion a lookup does not see the bytes of a key below the last inner
    node on its way, so it compares the key of the leaf with the key it looks for.
    """

    # the whole key:
    key: bytes
    # the value of the key:
    value: Value


class InnerNode[Value](ABC):
    """An inner node of an adaptive radix tree: it maps partial keys (bytes) to children.

    The four node types differ only in how they store this mapping and in how many children they can hold. Every
    inner node also has a prefix: the partial keys of the nodes above it that path compression removed.
    """

    # the largest number of children of a node of this type:
    CAPACITY: ClassVar[int]
    # the size of a node of this type in bytes, in the layout of the paper (Table I):
    BYTES: ClassVar[int]

    def __init__(self, prefix: bytes = b""):
        """Creates an inner node without children.

        @param prefix: the compressed path of the node: the bytes of the keys below this node that lie between the
        partial key leading to this node and the partial key this node branches on
        """
        self.prefix: bytes = prefix

    @abstractmethod
    def find_child(self, byte: int) -> InnerNode[Value] | Leaf[Value] | None:
        """Returns the child of a partial key.

        @param byte: the partial key, from 0 to 255
        @return: the child, or None if the node has no child for this partial key
        """

    @abstractmethod
    def add_child(self, byte: int, child: InnerNode[Value] | Leaf[Value]) -> None:
        """Adds a child for a partial key that has no child yet; the node must not be full.

        @param byte: the partial key, from 0 to 255
        @param child: the child
        """

    @abstractmethod
    def replace_child(self, byte: int, child: InnerNode[Value] | Leaf[Value]) -> None:
        """Replaces the child of a partial key that has a child.

        @param byte: the partial key, from 0 to 255
        @param child: the new child
        """

    @abstractmethod
    def children(self) -> list[tuple[int, InnerNode[Value] | Leaf[Value]]]:
        """Returns the children of the node with their partial keys.

        @return: the pairs (partial key, child), ordered by partial key
        """

    @abstractmethod
    def grown(self) -> InnerNode[Value]:
        """Returns a node of the next larger type with the prefix and the children of this node.

        @return: the larger node
        @raise ValueError: if there is no larger node type
        """

    def number_of_children(self) -> int:
        """Returns the number of children of the node."""
        return len(self.children())

    def is_full(self) -> bool:
        """Returns whether the node holds as many children as its type allows."""
        return self.number_of_children() == self.CAPACITY

    def _move_children_to(self, larger: InnerNode[Value]) -> InnerNode[Value]:
        """Adds all children of this node to another node and returns that node.

        @param larger: an empty node with room for the children of this node
        @return: the other node
        """
        for byte, child in self.children():
            larger.add_child(byte, child)
        return larger


class _SortedKeysNode[Value](InnerNode[Value]):
    """An inner node that stores its partial keys in a sorted array and its children in a second array, at the same
    positions: the layout of Node4 and Node16.

    Example with the partial keys 0, 2, 3 and 255 leading to the children a, b, c and d (Figure 5 of the paper)::

        keys:      0   2   3   255
        children:  a   b   c   d
    """

    def __init__(self, prefix: bytes = b""):
        """Creates the node without children; see :class:`InnerNode` for the prefix."""
        super().__init__(prefix)
        # the partial keys, sorted, and the child of each at the same position:
        self.keys: list[int] = []
        self.child_pointers: list[InnerNode[Value] | Leaf[Value]] = []

    def find_child(self, byte: int) -> InnerNode[Value] | Leaf[Value] | None:
        """See :meth:`InnerNode.find_child`.

        Searches the partial keys one by one. For a Node16 the paper uses a binary search or compares all 16 keys at
        once with one processor instruction; the result is the same.
        """
        for position, key in enumerate(self.keys):
            if key == byte:
                return self.child_pointers[position]
        return None

    def add_child(self, byte: int, child: InnerNode[Value] | Leaf[Value]) -> None:
        """See :meth:`InnerNode.add_child`.

        Keeps the partial keys sorted: the keys greater than the new one and their children move one position up.
        """
        assert byte not in self.keys, "the partial key has a child already"
        assert not self.is_full(), "the node is full"

        # the position of the first partial key greater than the new one:
        position: int = 0
        while position < len(self.keys) and self.keys[position] < byte:
            position += 1
        self.keys.insert(position, byte)
        self.child_pointers.insert(position, child)

    def replace_child(self, byte: int, child: InnerNode[Value] | Leaf[Value]) -> None:
        """See :meth:`InnerNode.replace_child`."""
        assert byte in self.keys, "the partial key has no child"
        self.child_pointers[self.keys.index(byte)] = child

    def children(self) -> list[tuple[int, InnerNode[Value] | Leaf[Value]]]:
        """See :meth:`InnerNode.children`."""
        return list(zip(self.keys, self.child_pointers))


class Node4[Value](_SortedKeysNode[Value]):
    """The smallest inner node: up to 4 partial keys in a sorted array, and 4 pointers.

    Size in the paper: 16 bytes of header, 4 bytes of keys and 4 pointers of 8 bytes, 52 bytes in all.
    """

    CAPACITY = 4
    BYTES = HEADER_BYTES + 4 + 4 * POINTER_BYTES

    def grown(self) -> InnerNode[Value]:
        """See :meth:`InnerNode.grown`. The next larger type is :class:`Node16`."""
        return self._move_children_to(Node16[Value](self.prefix))


class Node16[Value](_SortedKeysNode[Value]):
    """An inner node of up to 16 partial keys in a sorted array, and 16 pointers.

    Size in the paper: 16 bytes of header, 16 bytes of keys and 16 pointers of 8 bytes, 160 bytes in all.
    """

    CAPACITY = 16
    BYTES = HEADER_BYTES + 16 + 16 * POINTER_BYTES

    def grown(self) -> InnerNode[Value]:
        """See :meth:`InnerNode.grown`. The next larger type is :class:`Node48`."""
        return self._move_children_to(Node48[Value](self.prefix))


class Node48[Value](InnerNode[Value]):
    """An inner node of up to 48 children that stores no partial keys: an array with one entry per possible partial
    key holds the position of its child in an array of 48 pointers, or nothing.

    Example with the partial keys 0, 2, 3 and 255 leading to the children a, b, c and d, added in the order b, a, c,
    d (Figure 5 of the paper)::

        child index:  position 0 -> 1, position 2 -> 0, position 3 -> 2, position 255 -> 3, all others empty
        children:     b   a   c   d

    Size in the paper: 16 bytes of header, 256 bytes of child index and 48 pointers of 8 bytes, 656 bytes in all.
    """

    CAPACITY = 48
    BYTES = HEADER_BYTES + PARTIAL_KEYS + 48 * POINTER_BYTES

    def __init__(self, prefix: bytes = b""):
        """Creates the node without children; see :class:`InnerNode` for the prefix."""
        super().__init__(prefix)
        # for each partial key the position of its child in child_pointers, None if it has no child:
        self.child_index: list[int | None] = [None] * PARTIAL_KEYS
        # the children, in the order in which they were added:
        self.child_pointers: list[InnerNode[Value] | Leaf[Value]] = []

    def find_child(self, byte: int) -> InnerNode[Value] | Leaf[Value] | None:
        """See :meth:`InnerNode.find_child`. Two array lookups: the child index, then the pointer."""
        position: int | None = self.child_index[byte]
        return None if position is None else self.child_pointers[position]

    def add_child(self, byte: int, child: InnerNode[Value] | Leaf[Value]) -> None:
        """See :meth:`InnerNode.add_child`. The child goes to the next free position of the pointers."""
        assert self.child_index[byte] is None, "the partial key has a child already"
        assert not self.is_full(), "the node is full"
        self.child_index[byte] = len(self.child_pointers)
        self.child_pointers.append(child)

    def replace_child(self, byte: int, child: InnerNode[Value] | Leaf[Value]) -> None:
        """See :meth:`InnerNode.replace_child`."""
        position: int | None = self.child_index[byte]
        assert position is not None, "the partial key has no child"
        self.child_pointers[position] = child

    def children(self) -> list[tuple[int, InnerNode[Value] | Leaf[Value]]]:
        """See :meth:`InnerNode.children`."""
        return [
            (byte, self.child_pointers[position])
            for byte, position in enumerate(self.child_index)
            if position is not None
        ]

    def grown(self) -> InnerNode[Value]:
        """See :meth:`InnerNode.grown`. The next larger type is :class:`Node256`."""
        return self._move_children_to(Node256[Value](self.prefix))


class Node256[Value](InnerNode[Value]):
    """The largest inner node: an array of 256 pointers, one per possible partial key, as in a plain radix trie.

    Example with the partial keys 0, 2, 3 and 255 leading to the children a, b, c and d (Figure 5 of the paper)::

        children:  position 0 -> a, position 2 -> b, position 3 -> c, position 255 -> d, all others empty

    Size in the paper: 16 bytes of header and 256 pointers of 8 bytes, 2064 bytes in all.
    """

    CAPACITY = PARTIAL_KEYS
    BYTES = HEADER_BYTES + PARTIAL_KEYS * POINTER_BYTES

    def __init__(self, prefix: bytes = b""):
        """Creates the node without children; see :class:`InnerNode` for the prefix."""
        super().__init__(prefix)
        # for each partial key its child, None if it has no child:
        self.child_pointers: list[InnerNode[Value] | Leaf[Value] | None] = [
            None
        ] * PARTIAL_KEYS

    def find_child(self, byte: int) -> InnerNode[Value] | Leaf[Value] | None:
        """See :meth:`InnerNode.find_child`. One array lookup."""
        return self.child_pointers[byte]

    def add_child(self, byte: int, child: InnerNode[Value] | Leaf[Value]) -> None:
        """See :meth:`InnerNode.add_child`."""
        assert self.child_pointers[byte] is None, "the partial key has a child already"
        self.child_pointers[byte] = child

    def replace_child(self, byte: int, child: InnerNode[Value] | Leaf[Value]) -> None:
        """See :meth:`InnerNode.replace_child`."""
        assert self.child_pointers[byte] is not None, "the partial key has no child"
        self.child_pointers[byte] = child

    def children(self) -> list[tuple[int, InnerNode[Value] | Leaf[Value]]]:
        """See :meth:`InnerNode.children`."""
        return [
            (byte, child)
            for byte, child in enumerate(self.child_pointers)
            if child is not None
        ]

    def grown(self) -> InnerNode[Value]:
        """See :meth:`InnerNode.grown`. There is no larger type: always raises ``ValueError``."""
        raise ValueError("a Node256 cannot grow")


# the inner node types, smallest first:
NODE_TYPES: tuple[type[InnerNode], ...] = (Node4, Node16, Node48, Node256)


@dataclass(frozen=True)
class InsertEvent:
    """One thing an insert did. An event holds values only, no nodes, so it stays true when later inserts change
    the tree."""

    # the number of bytes of the key used before this event, i.e. the position in the key at which it happened:
    depth: int


@dataclass(frozen=True)
class FirstLeaf(InsertEvent):
    """The tree was empty: the new leaf became the root."""


@dataclass(frozen=True)
class PrefixMatched(InsertEvent):
    """The prefix (compressed path) of an inner node was compared with the key and found equal."""

    # the type of the node, e.g. "Node4", and its prefix:
    node_type: str
    prefix: bytes


@dataclass(frozen=True)
class Descended(InsertEvent):
    """The insert followed the child of a partial key down from an inner node."""

    # the type of the node, e.g. "Node4", and the partial key that selected the child:
    node_type: str
    byte: int


@dataclass(frozen=True)
class LeafAdded(InsertEvent):
    """A new leaf was added to an inner node that had no child for the partial key."""

    # the type of the node after the leaf was added, and the partial key of the new leaf:
    node_type: str
    byte: int


@dataclass(frozen=True)
class NodeGrown(InsertEvent):
    """A full inner node was replaced by a node of the next larger type."""

    # the type of the node before and after:
    from_type: str
    to_type: str


@dataclass(frozen=True)
class LeafSplit(InsertEvent):
    """The insert reached a leaf with another key: a new Node4 took its place, with both leaves as children.

    This is how lazy expansion is undone as far as needed: the new node branches on the first byte in which the two
    keys differ, and the equal bytes before it became its prefix.
    """

    # the prefix of the new node: the bytes both keys share from the depth on:
    prefix: bytes
    # the partial keys of the leaf that was there and of the new leaf in the new node:
    old_byte: int
    new_byte: int


@dataclass(frozen=True)
class PrefixSplit(InsertEvent):
    """The key differed from the prefix (compressed path) of an inner node: a new Node4 was put above that node,
    with the node and a new leaf as children, and the prefix was divided between the two nodes.
    """

    # the prefix of the new node: the part of the old prefix the key shares:
    prefix: bytes
    # the partial keys of the old node and of the new leaf in the new node:
    old_byte: int
    new_byte: int
    # the prefix that remains in the old node:
    remaining_prefix: bytes


@dataclass(frozen=True)
class ValueReplaced(InsertEvent):
    """The key was in the tree already: its value was replaced."""


@dataclass
class InsertInfo(PutInfo):
    """What :meth:`AdaptiveRadixTree.put` did for one key: its events in the order in which they happened."""

    events: list[InsertEvent] = field(default_factory=list)


@dataclass(frozen=True)
class TreeStatistics:
    """Sizes of an adaptive radix tree."""

    # the number of keys, i.e. of leaves:
    keys: int
    # the number of inner nodes of each type, by the name of the type ("Node4", "Node16", "Node48", "Node256"):
    nodes: dict[str, int]
    # the bytes of all inner nodes in the layout of the paper (Table I); leaves are not counted:
    inner_node_bytes: int
    # the largest number of inner nodes on a way from the root to a leaf; 0 for a tree of at most one key:
    height: int

    @property
    def inner_nodes(self) -> int:
        """The number of inner nodes of all types."""
        return sum(self.nodes.values())


class AdaptiveRadixTree[Value](KeyValueStore[bytes, Value]):
    """An adaptive radix tree (ART): a radix tree with a span of one byte per level whose inner nodes have one of
    four sizes, chosen by their number of children, and whose nodes exist only where keys are.

    The keys are byte strings of one fixed length, so that no key is the beginning of another. They are ordered
    byte by byte; to index non-negative whole numbers in their order, write them most significant byte first
    (big-endian). A key has one value.

    Lazy expansion and path compression are always on, so every inner node has at least two children:

    - a key that shares its beginning with no other key hangs as a leaf directly below the last node it shares;
    - a chain of nodes with one child each is one node with a prefix.

    The paper stores at most 8 bytes of a prefix in a node and, for a longer prefix, skips the rest during a lookup
    and checks the whole key at the leaf. This implementation stores the whole prefix at any length and compares it
    during a lookup; it compares the key at the leaf as well, as lazy expansion requires.

    The sizes of :meth:`statistics` are those of the layout of the paper, not of the Python objects.

    An insert calls itself once per inner node on its way down, as the algorithm of the paper does. Python limits
    such a chain of calls (to about 1000), so keys of several hundred bytes that share long beginnings can exceed
    it; the keys of a database index are far shorter.
    """

    def __init__(self, key_length: int):
        """Creates an empty tree.

        @param key_length: the length of every key in bytes, at least 1
        @raise ValueError: if ``key_length`` is smaller than 1
        """
        if key_length < 1:
            raise ValueError(f"the key length must be at least 1, not {key_length}")
        self.key_length: int = key_length
        # the root: None for the empty tree, a leaf for a tree of one key, otherwise an inner node:
        self.root: InnerNode[Value] | Leaf[Value] | None = None
        # the number of keys:
        self.count: int = 0

    def size(self) -> int:
        """See :meth:`Index.size`."""
        return self.count

    def put(self, key: bytes, value: Value) -> InsertInfo:
        """See :meth:`Index.put`.

        A key has one value: if the key is in the tree already, its value is replaced. The value is copied.

        @return: the events of this insert, see :class:`InsertInfo`
        @raise TypeError: if the key is not of the type ``bytes``
        @raise ValueError: if the key does not have the key length of the tree
        """
        self._check_key(key)
        info: InsertInfo = InsertInfo()
        self.root = self._insert(self.root, key, copy.copy(value), 0, info.events)

        # a new key was added unless the insert ended with the replacement of a value:
        if not isinstance(info.events[-1], ValueReplaced):
            self.count += 1
        return info

    def _insert(
        self,
        node: InnerNode[Value] | Leaf[Value] | None,
        key: bytes,
        value: Value,
        depth: int,
        events: list[InsertEvent],
    ) -> InnerNode[Value] | Leaf[Value]:
        """Inserts a key into the subtree of a node (Figure 9 of the paper).

        @param node: the root of the subtree, None for the empty tree
        @param key: the key
        @param value: the value, already copied
        @param depth: the number of bytes of the key used on the way to the node
        @param events: the events of the insert so far; this method appends its own
        @return: the node that now stands where ``node`` stood: the same node, or a new one that took its place
        """
        # case 1, the tree is empty: the leaf becomes the root:
        if node is None:
            events.append(FirstLeaf(depth))
            return Leaf(key, value)

        # case 2, a leaf: the same key gets the new value; another key shares the leaf's way up to here, so a new
        # node takes the place of the leaf, branches on the first byte in which the two keys differ, and keeps the
        # equal bytes before it as its prefix:
        if isinstance(node, Leaf):
            if node.key == key:
                node.value = value
                events.append(ValueReplaced(depth))
                return node
            differ: int = depth
            while key[differ] == node.key[differ]:
                differ += 1
            parent: Node4[Value] = Node4[Value](key[depth:differ])
            parent.add_child(key[differ], Leaf(key, value))
            parent.add_child(node.key[differ], node)
            events.append(
                LeafSplit(depth, parent.prefix, node.key[differ], key[differ])
            )
            return parent

        # case 3, the key leaves the prefix of the node: a new node above it keeps the part of the prefix the key
        # shares and branches on the byte in which they differ; the node keeps the rest of its prefix after that
        # byte:
        matched: int = 0
        while (
            matched < len(node.prefix) and node.prefix[matched] == key[depth + matched]
        ):
            matched += 1
        if matched < len(node.prefix):
            parent = Node4[Value](node.prefix[:matched])
            parent.add_child(key[depth + matched], Leaf(key, value))
            parent.add_child(node.prefix[matched], node)
            events.append(
                PrefixSplit(
                    depth,
                    parent.prefix,
                    node.prefix[matched],
                    key[depth + matched],
                    node.prefix[matched + 1 :],
                )
            )
            node.prefix = node.prefix[matched + 1 :]
            return parent
        if node.prefix:
            events.append(PrefixMatched(depth, type(node).__name__, node.prefix))

        # the key has the prefix of the node, so the next byte of the key selects a child:
        depth += len(node.prefix)
        byte: int = key[depth]
        child: InnerNode[Value] | Leaf[Value] | None = node.find_child(byte)

        # case 4, there is a child: insert below it, and take over the node that now stands in its place:
        if child is not None:
            events.append(Descended(depth, type(node).__name__, byte))
            below: InnerNode[Value] | Leaf[Value] = self._insert(
                child, key, value, depth + 1, events
            )
            if below is not child:
                node.replace_child(byte, below)
            return node

        # case 5, there is no child: the key becomes a new leaf of the node; a full node is first replaced by a
        # node of the next larger type:
        if node.is_full():
            larger: InnerNode[Value] = node.grown()
            events.append(NodeGrown(depth, type(node).__name__, type(larger).__name__))
            node = larger
        node.add_child(byte, Leaf(key, value))
        events.append(LeafAdded(depth, type(node).__name__, byte))
        return node

    def get(self, key: bytes) -> Iterator[Value]:
        """See :meth:`PointQueryMixIn.get`.

        Yields the value of the key, or nothing if the key is not in the tree.

        @raise TypeError: if the key is not of the type ``bytes``
        @raise ValueError: if the key does not have the key length of the tree; both are raised at the call, not
        when the returned iterator is advanced
        """
        self._check_key(key)
        leaf: Leaf[Value] | None = self._find_leaf(key)
        return iter(() if leaf is None else (leaf.value,))

    def _find_leaf(self, key: bytes) -> Leaf[Value] | None:
        """Returns the leaf of a key (Figure 7 of the paper).

        @param key: the key, of the key length of the tree
        @return: the leaf that holds the key, or None if the key is not in the tree
        """
        node: InnerNode[Value] | Leaf[Value] | None = self.root
        depth: int = 0
        while isinstance(node, InnerNode):
            # the key must continue with the prefix of the node:
            if key[depth : depth + len(node.prefix)] != node.prefix:
                return None
            depth += len(node.prefix)
            # the next byte selects the child:
            node = node.find_child(key[depth])
            depth += 1

        # lazy expansion: the bytes of the key after the last node were not looked at, so compare the whole key:
        if node is None or node.key != key:
            return None
        return node

    def delete(self, key: bytes, value: Value | None = None) -> None:
        """See :meth:`Index.delete`.

        Not supported: always raises ``NotImplementedError``.
        """
        raise NotImplementedError

    def flush(self, key: bytes | None = None) -> None:
        """See :meth:`Index.flush`.

        Not supported: always raises ``NotImplementedError``.
        """
        raise NotImplementedError

    def show(self) -> None:
        """See :meth:`Index.show`.

        Prints one line per node, children indented below their node and labelled with their partial key in
        hexadecimal digits; an empty tree prints ``(empty)``.
        """
        print("AdaptiveRadixTree:")
        if self.root is None:
            print("\t(empty)")
            return

        # visit the nodes from the root down, each with the text that leads to it and its indentation:
        to_show: list[tuple[str, InnerNode[Value] | Leaf[Value], int]] = [
            ("", self.root, 1)
        ]
        while to_show:
            label, node, indentation = to_show.pop()
            if isinstance(node, Leaf):
                print(
                    "\t" * indentation + f"{label}Leaf {node.key.hex()}: {node.value}"
                )
                continue
            print(
                "\t" * indentation
                + f"{label}{type(node).__name__} prefix={node.prefix.hex() or '-'}"
            )
            # the children are taken from the end of the list, so put them there in reverse order:
            for byte, child in reversed(node.children()):
                to_show.append((f"{byte:02x} -> ", child, indentation + 1))

    def structure(self) -> tuple | None:
        """Returns the tree as nested tuples, to compare two trees by what they map and not by their arrays.

        The pointers of a :class:`Node48` stand in the order in which its children were added, so two trees with
        the same keys can differ in their arrays; their structures are equal.

        @return: None for the empty tree; for a leaf ``("Leaf", key)``; for an inner node
        ``(name of its type, prefix, ((partial key, structure of the child), ...))`` with the children ordered by
        partial key
        """
        return None if self.root is None else _structure(self.root)

    def statistics(self) -> TreeStatistics:
        """Counts the nodes of the tree and the bytes of its inner nodes.

        @return: the sizes, see :class:`TreeStatistics`
        """
        nodes: dict[str, int] = {node_type.__name__: 0 for node_type in NODE_TYPES}
        inner_node_bytes: int = 0
        height: int = 0

        # visit every node once, each with the number of inner nodes on the way to it, itself included:
        to_visit: list[tuple[InnerNode[Value] | Leaf[Value], int]] = (
            [] if self.root is None else [(self.root, 1)]
        )
        while to_visit:
            node, level = to_visit.pop()
            if isinstance(node, Leaf):
                continue
            nodes[type(node).__name__] += 1
            inner_node_bytes += node.BYTES
            height = max(height, level)
            to_visit.extend((child, level + 1) for _, child in node.children())

        return TreeStatistics(self.count, nodes, inner_node_bytes, height)

    def _check_key(self, key: bytes) -> None:
        """Checks that a key is a byte string of the key length of the tree.

        @param key: the key
        @raise TypeError: if it is not of the type ``bytes``, which cannot change after it was stored
        @raise ValueError: if it has another length
        """
        if not isinstance(key, bytes):
            raise TypeError(f"a key must be of type bytes, not {type(key).__name__}")
        if len(key) != self.key_length:
            raise ValueError(
                f"the key {key.hex()} has {len(key)} bytes, the keys of this tree have {self.key_length}"
            )


def _structure(node: InnerNode | Leaf) -> tuple:
    """Returns the subtree of a node as nested tuples, see :meth:`AdaptiveRadixTree.structure`.

    @param node: the root of the subtree
    @return: the nested tuples
    """
    if isinstance(node, Leaf):
        return ("Leaf", node.key)
    return (
        type(node).__name__,
        node.prefix,
        tuple((byte, _structure(child)) for byte, child in node.children()),
    )
