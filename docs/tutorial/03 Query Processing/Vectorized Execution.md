# Vectorized Execution

The push model of [Operators & the Push Model](<Operators & the Push Model.md>) hands **one tuple** per call to the
parent operator. Every tuple therefore pays for a function call per operator, and every comparison of a filter runs
in the interpreter on its own. **Vectorized execution**, as in DuckDB or Vectorwise, pushes a whole **batch** of
rows per call instead: the cost of a call is paid once per batch, and the work inside an operator becomes a tight
loop over a column. [Code Generation](<Code Generation.md>) attacks the same cost from the other side, by removing
the calls altogether.

## Batches, columns and the selection vector

A batch stores its rows **column by column**: one list (or array) per attribute, all of the same length. Row `i` of
the batch is position `i` of every column.

A filter does not copy the rows that pass. It pushes the **same columns** together with a **selection vector**:
the positions of the rows that are still alive. The next filter only looks at these positions and pushes a shorter
selection vector. A batch in which no row survives is not pushed at all. Only the sinks and the build side of the
hash join turn the alive rows back into tuples.

```
columns:      name  ['Ann', 'Bob', 'Eve', 'Joe']      the columns are shared, never copied
              price [  8.5,  12.0,  None,   3.0]
Filter price < 10   →  sel = [0, 3]                    None never qualifies, as NULL in SQL
Filter name != 'Joe' → sel = [0]                       looks at positions 0 and 3 only
```

The **batch size** decides how many rows a scan puts into one batch (default 1024). A batch size of 1 is
tuple-at-a-time again; a very large batch no longer fits into the CPU caches. The result never depends on the batch
size, only the running time does.

## The vectorized hash join

`VectorizedSHJ` works like the simple hash join `SHJ`: it builds a hash table from the alive rows of its left
input, then probes it with every batch of its right input. A probe batch of 1024 rows may find many partners, so the
join pushes its output in new batches of at most `batch_size` rows. An output row holds the columns of the probe
row, followed by the columns that only the build row has.

Like `SHJ`, it also joins on a key of several columns, given as a list or tuple of names per side:

```python
from system.query_processing.vectorized_operators import VectorizedScan, VectorizedSHJ

VectorizedSHJ(
    VectorizedScan("partsupp.pkl"),
    VectorizedScan("lineitem.pkl"),
    ("ps_partkey", "ps_suppkey"),
    ("l_partkey", "l_suppkey"),
).dump()
```

```
VectorizedSHJ on `ps_partkey=l_partkey AND ps_suppkey=l_suppkey`, batch_size=1024
  VectorizedScan(partsupp.pkl, batch_size=1024)
  VectorizedScan(lineitem.pkl, batch_size=1024)
```

## Scan and filter with numpy

The pure-Python batches still compare value by value in the interpreter. The operators of
[`numpy_operators.py`](../../../system/query_processing/numpy_operators.py) keep each column in a **numpy array**,
so a filter compares a whole column in one call that numpy runs in C. numpy is used only for the operators local to
one relation, the scan (`NumpyScan`) and the filter (`NumpyFilter`):

- bool, int and float columns become arrays of the types `bool`, `int64` and `float64`;
- every column has a **validity mask**, as in Apache Arrow: `True` where the row holds a value, `False` where it
  holds `None` (`NULL`); the array stores a meaningless placeholder there;
- a str column is **dictionary-encoded**: its distinct strings, sorted, form the dictionary, and the array stores
  the position of each string (its *code*). As the dictionary is sorted, the codes compare like the strings, so
  `name < 'Bob'` becomes a comparison of integers;
- a column holding only `None` has no type, and no comparison holds for any of its rows;
- a column whose values have different types, e.g. ints and strings, stays a Python list and is compared in Python.

```python
NumpyColumn.from_values(["b", "a", None, "b"])
# values = [1, 0, 0, 1], valid = [True, True, False, True], dictionary = ['a', 'b']
```

The operator **`ToPython`** marks the boundary: it turns every numpy batch into a Python batch, whose columns are
Python lists again, so that the join and
the sinks above it run in plain Python. Its values leave numpy through `tolist()` and have the Python types bool,
int, float and str again, exactly as in the tuple-at-a-time plan.

The numpy filter keeps the same rows as the other filters, which compare as DuckDB does
(`arithmetic.compare`). numpy follows IEEE 754 instead, where every comparison with NaN is false except `!=`; in
DuckDB, NaN equals NaN and is larger than every other number, infinity included. The numpy filter therefore finds
the NaN rows with `np.isnan` and gives them DuckDB's result. An int compared with a float is compared as a float, as
DuckDB casts an integer to DOUBLE, so `2**53 + 1 = 2.0**53` holds.

## In this repo

- **Implementation:**
  [`system/query_processing/vectorized_operators.py`](../../../system/query_processing/vectorized_operators.py)
  (`PythonBatch`, `VectorizedScan`, `VectorizedTableScan`, `VectorizedFilter`, `VectorizedSHJ`, `VectorizedCollect`,
  `VectorizedCount`) and
  [`system/query_processing/numpy_operators.py`](../../../system/query_processing/numpy_operators.py) (`NumpyBatch`,
  `NumpyScan`, `NumpyFilter`, `ToPython`).
- **Tests:**
  [`test_vectorized_operators.py`](../../../system/tests/query_processing/test_vectorized_operators.py),
  [`test_numpy_operators.py`](../../../system/tests/query_processing/test_numpy_operators.py), and
  [`test_execution_modes.py`](../../../system/tests/query_processing/test_execution_modes.py), which runs random
  plans interpreted, compiled, vectorized and with numpy, for several batch sizes, and checks that all of them return
  the same rows.

## The idea in one picture

```
VectorizedCollect                          one call per batch, not per tuple
  VectorizedSHJ on `name=author`           build: persons, probe: the books that pass
    VectorizedScan(persons.pkl)            Python batches
    ToPython                               ─── boundary: numpy arrays → Python lists
      NumpyFilter on `price < 10`          one numpy comparison per batch
        NumpyScan(books.pkl)               numpy columns with validity masks and dictionaries
```

## Try it

In [`CodeGen.ipynb`](../../../notebooks/CodeGen.ipynb), run the cells up to the one that writes `persons.pkl` and
`books.pkl`. Then build the plan of the picture in a new cell, print it with `dump()` and run it:

```python
from system.query_processing.numpy_operators import NumpyFilter, NumpyScan, ToPython
from system.query_processing.vectorized_operators import (
    VectorizedCollect,
    VectorizedFilter,
    VectorizedScan,
    VectorizedSHJ,
)

plan = VectorizedCollect(
    VectorizedSHJ(
        VectorizedScan("persons.pkl"),
        ToPython(NumpyFilter(NumpyScan("books.pkl", batch_size=2), "price", "<", 10)),
        "name",
        "author",
    )
)
plan.dump()
plan.interpret_open()
print(plan.result)
plan.interpret_close()
```

Change `batch_size` and check that the result stays the same. Then replace `NumpyScan` and `NumpyFilter` by
`VectorizedScan` and `VectorizedFilter`, drop `ToPython`, and compare.
