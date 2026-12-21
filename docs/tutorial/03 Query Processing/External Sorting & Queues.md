# External Sorting & Queues

Sorting is everywhere in a database (ORDER BY, sort-merge joins, grouping). When the data does not fit in
memory, you need **external sorting**. The classic algorithm is **external merge sort**:

1. **Run generation:** read as much as fits in memory, sort it in memory, write the sorted **run** to
   disk. Repeat until the input is consumed.
2. **Merge:** merge the sorted runs together — reading a bit from each — into longer runs, repeating in
   passes until a single sorted output remains.

The workhorse underneath is an **external queue**: a FIFO that transparently spills to disk when it grows
beyond memory, so the algorithm can be written as if everything were in memory.

## In this repo

- **Notebook:** [`External-Merge-Sort.ipynb`](../../../notebooks/External-Merge-Sort.ipynb) — runs the repo's
  external merge sort: a small example after the lecture's drawn as merge trees (quicksort and replacement
  selection, merges of three runs), runs written to disk, and the elements written and read counted next to the
  cost formula.
- **Notebook:** [`Replacement-Selection-Playground.ipynb`](../../../notebooks/Replacement-Selection-Playground.ipynb)
  — follow run generation by replacement selection on your own input, step by step: main memory as one array, with
  the heap at its front drawn as a tree, its maintenance comparison by comparison and swap by swap, the linear bulk
  load included, the list for the next run behind it, and the output runs.
- **Visualization:** [`external-sorting.html`](../../../visualizations/external-sorting.html) — external merge sort
  as an animation (open it in a browser): pass 0 sorts a table of 36 pages four pages at a time into nine runs, the
  merges combine them three at a time with a heap, and the page reads and writes are counted. The runs and the merge
  groups are those of the repository's `ExternalMergeSort`.
- **Implementation:** [`system/query_processing/sorting.py`](../../../system/query_processing/sorting.py) and the
  queues in [`system/query_processing/queues/`](../../../system/query_processing/queues/) — `external_queues.py`
  (spill-to-disk), `list_queues.py` (in-memory), and `queue_factories.py`.
- **Interface:** [`system/interfaces/queues.py`](../../../system/interfaces/queues.py).
- **Operator:** the sort operator `Sort` in
  [`system/query_processing/operators.py`](../../../system/query_processing/operators.py) sorts in memory only; a
  plan that sorts more data than fits in memory would need it to use the external merge sort above.
- **Tests:** [`system/tests/query_processing/test_sorting.py`](../../../system/tests/query_processing/test_sorting.py),
  [`system/tests/query_processing/queues/test_queues.py`](../../../system/tests/query_processing/queues/test_queues.py),
  [`system/tests/query_processing/queues/test_external_queues.py`](../../../system/tests/query_processing/queues/test_external_queues.py).

## The idea in one picture

```
input ─► [sort in-memory chunks] ─► run1 run2 run3 …  (on disk)
                                      \   |   /
                                       merge passes ─► fully sorted output
```

## Replacement selection

Run generation can also make runs longer than memory. **Replacement selection** keeps M elements in one array of M
places: a heap for the current run at the front and a list for the next run behind it. It writes the heap's smallest
element, its root, to the current run and reads the next input element: if that is not smaller than the element just
written, it still fits into the current run and goes into the heap; otherwise the heap's last element moves up into
the root's place, the heap gives up its last place, and the new element waits there, in the list. So the heap
shrinks while the list grows. When the heap is empty, the list is bulk-loaded in place into a heap (in linear time)
and the next run starts. On random input the runs are about 2M long; on sorted input there is a single run. Every
run but the last holds at least M elements, so it never makes more runs than sorting memory-sized chunks, and on
such inputs far fewer.
In `sorting.py`, switch it on with `ExternalMergeSort(..., replacement_selection=True)` (or `RunGenerator`); the
iterator `ReplacementSelection` implements it with the heap functions `sift_down` and `bulkload` on one array,
`memory`, whose first `heap_size` places hold the heap.

## Try it

In `External-Merge-Sort.ipynb`, shrink the in-memory budget and watch the number of runs and merges
grow — the whole point of doing it externally.
