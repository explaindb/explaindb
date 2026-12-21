<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/logo/explaindb-logo-dark.svg">
    <img src="docs/images/logo/explaindb-logo-light.svg" width="360"
         alt="ExplainDB logo: an orange robot sits on the line in place of the letters ai, which stand on its belly">
  </picture>
</p>

# ExplainDB - a Database System built for Understandability

[![License: AGPL v3](https://img.shields.io/github/license/explaindb/explaindb)](LICENSE)
[![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)](https://www.python.org/downloads/)
[![uv](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/uv/main/assets/badge/v0.json)](https://github.com/astral-sh/uv)
[![Code style: black](https://img.shields.io/badge/code%20style-black-000000.svg)](https://github.com/psf/black)
[![Jupyter notebooks](https://img.shields.io/github/directory-file-count/explaindb/explaindb/notebooks?type=file&extension=ipynb&label=Jupyter%20notebooks&logo=jupyter&logoColor=white&color=F37626)](notebooks/)
[![Last commit](https://img.shields.io/github/last-commit/explaindb/explaindb)](https://github.com/explaindb/explaindb/commits/main)
[![GitHub stars](https://img.shields.io/github/stars/explaindb/explaindb?style=social)](https://github.com/explaindb/explaindb)
[![Binder](https://mybinder.org/badge_logo.svg)](https://mybinder.org/v2/gh/explaindb/explaindb/main?urlpath=lab/tree/notebooks)

Teaching materials for a database systems course: a collection of Jupyter notebooks and a didactic
DBMS implemented in Python (the `system/` package). The lecture that uses this code is available on
YouTube: [Database Systems 2024/25](https://www.youtube.com/playlist?list=PLC4UZxBVGKteZpmLGukzu2BpNDifaTe9G)
(Prof. Dr. Jens Dittrich, Big Data Analytics Group, Saarland University).

![A session of the ExplainDB SQL shell: the colourful ExplainDB banner, .tables, a join of three tables with GROUP BY
and ORDER BY and its result box, EXPLAIN of a join showing its query graph and plan, then the same kind of query with
the compiled engine and Bloom filters](docs/images/sql-shell.svg)

Try the SQL shell yourself (see [SQL Shell](#sql-shell); to install uv, see
[Setting Up the Environment with uv](#setting-up-the-environment-with-uv)):

```sh
uv run python -m system.shell --shop
```

## What's Inside the `system/` Package

A small DBMS written for reading, not for speed. Interfaces in
[`system/interfaces/`](system/interfaces) carry the contracts; the other folders implement them:

- **Storage** ([`storage/`](system/storage)): the storage hierarchy (DRAM, caches, SSD, disk) and RAID
  block assignment (RAID 0/1/4/5) with a reliability and performance cost model.
- **Indexes** ([`indexes/`](system/indexes)): B⁺-tree, bitmap indexes (equality- and range-encoded),
  Bloom filters, radix tries, the "Christmas tree" (a radix trie with node buffers) and the adaptive radix tree
  (a radix tree whose nodes grow with their number of children).
- **Bit sequences** ([`indexes/bit_sequences.py`](system/indexes/bit_sequences.py)): plain and WAH-compressed bit
  sequences used by the bitmap indexes.
- **Transactional stores** ([`stores/`](system/stores)): a versioned key-value store and MVCC
  (multi-version concurrency control), also with an index. On request the MVCC store writes a durable log, one
  record per committed transaction and per load of the initial state, and keeps a journal of the operations of
  each transaction in main memory.
- **Catalog** ([`catalog/`](system/catalog)): column types, table schemas with primary and foreign keys, and the
  catalog records that describe the tables, kept in the store itself; a schema-checking store wraps a store and checks
  every change against the catalog.
- **Query processing** ([`query_processing/`](system/query_processing)): operators such as table scan,
  filter, hash join (also on a key of several columns), semi and anti join, left and full outer join, map, projection,
  group-by with aggregates, sort, limit and count, over expression trees: comparisons, `LIKE`, `CASE`, and arithmetic
  with DuckDB's types and results. Scan, filter and hash join also come vectorized, in pure Python and (scan and
  filter) with numpy.
- **Sorting and queues** ([`query_processing/sorting.py`](system/query_processing/sorting.py),
  [`query_processing/queues/`](system/query_processing/queues)): external merge sort, its runs made by
  sorting chunks or by replacement selection, with in-memory and disk-backed queues. The folder also holds the
  durable queue ([`durable_queues.py`](system/query_processing/queues/durable_queues.py)): a queue on a named file
  whose flushed entries survive a crash; the MVCC store uses it as the file of its log.
- **Query optimization** ([`query_optimization/`](system/query_optimization)): join graphs (chain,
  star, cycle, clique), cardinality estimation, the C_out cost function, plan tables and the
  dynamic-programming join-order enumeration algorithms DPsize, DPsub and DPccp; also the translator from SQL to a
  query graph and the simple plans that run it, see [SQL](#sql).

[`DBMS.py`](system/DBMS.py) ties these parts together: it manages stores, prepared queries and query
optimization. Unit tests for all of this live in [`system/tests/`](system/tests).

**TPC-H**, the decision-support benchmark of the Transaction Processing Performance Council (22 analytical queries
over 8 tables): [`datasets/tpch.py`](system/datasets/tpch.py) generates TPC-H with DuckDB at run time and loads it
into a schema-checking store; the query texts, too, come from DuckDB at run time, so none are part of this
repository. All 22 queries translate and run in full, with the same rows as in DuckDB. The tests also run these
queries with other constants, as TPC-H does, a nightly CI job compares them with DuckDB at scale factor 0.1 with new
constants each night (see
[CONTRIBUTING.md](CONTRIBUTING.md#tpc-h-nightly)), and `uv run python -m system.benchmarks.tpch` times them
interpreted, compiled and in DuckDB (see [Running the Tests](#running-the-tests)). This workload is derived from the
TPC-H Benchmark and is not comparable to published TPC-H Benchmark results, as this implementation does not comply
with all requirements of the TPC-H Benchmark.

**SQL shell**: [`shell.py`](system/shell.py), see [SQL Shell](#sql-shell).

An AI-generated port of the store core to Rust, in progress, lives in [`generated/rust/`](generated/rust): a language
model generates it from the Python code (change the Python, then regenerate), with the Python names where Rust's
naming rules allow and Rust versions of the Python tests of the ported parts; see
[`generated/rust/README.md`](generated/rust/README.md), which also explains the benchmarks that compare both stores
([`benchmarks/`](benchmarks)).

## SQL

ExplainDB translates a query written in SQL (Structured Query Language, parsed with
[sqlglot](https://github.com/tobymao/sqlglot)) into a query graph
([`sql_to_query_graph.py`](system/query_optimization/sql_to_query_graph.py)). A simple plan runs the graph with the
joins in the order of `FROM`, interpreted or compiled to Python code. The tests compare its rows with those of DuckDB
1.1.3. The tutorial pages
[From SQL to the Query Graph](<docs/tutorial/04 Query Optimization/From SQL to the Query Graph.md>) and
[From the Query Graph to a Plan](<docs/tutorial/04 Query Optimization/From the Query Graph to a Plan.md>) explain
the translation and the plans.

**TPC-H: all 22 queries run in full** and give the same rows as DuckDB; the TPC-H paragraph in
[What's Inside](#whats-inside-the-system-package) says how they are loaded, tested and timed.

What it translates:

- **Queries**: `SELECT [DISTINCT] … FROM … WHERE … GROUP BY columns HAVING … ORDER BY outputs LIMIT n`, `WITH`,
  derived tables `(SELECT …) AS t`, and `UNION`, `EXCEPT` and `INTERSECT`, each with or without `ALL`. An output
  that is a function, `CASE` or subquery needs a name (`AS`), and two outputs need different names.
- **Joins**: tables separated by commas, `[INNER] JOIN … ON`, `LEFT`, `RIGHT` and `FULL [OUTER] JOIN … ON`, `SEMI
  JOIN` and `ANTI JOIN … ON`, and `CROSS JOIN` with the join condition in `WHERE`. Every table needs an equality of
  two columns that links it to the other tables.
- **Subqueries** that read no column of the outer query: scalar subqueries `(SELECT one value …)` in `SELECT`, `WHERE`
  and `HAVING` of the outermost query and of derived tables, and `column [NOT] IN (SELECT …)` as an `AND` part of
  `WHERE`. Correlated scalar subqueries in `WHERE` and in the `SELECT` list of a query without grouping whose value is
  computed from aggregates and which read the query only by equalities, e.g.
  `o.total > (SELECT avg(x.total) FROM orders x WHERE x.customer_id = c.id)`: they are unnested into a grouped derived
  table, following Neumann and Kemper (BTW 2015). An `IN` subquery may also read the table of its left side. Also
  `[NOT] EXISTS (SELECT … FROM t WHERE …)` as an `AND` part of the outermost `WHERE` or of a derived table, linked to
  one table of the query by an equality of columns; `t` may also be a derived table or a query of `WITH`. A correlated
  `EXISTS` or `IN` over several tables or with `GROUP BY` is unnested, too: its body becomes a derived table and its
  correlation is pulled above it. `IN` and `EXISTS` become semi and anti joins.
- **Expressions**: comparisons, `AND`, `OR` and `NOT` with SQL's three-valued logic (true, false, unknown),
  `BETWEEN`, `IN (list)`, `LIKE … [ESCAPE …]`, `IS [NOT] NULL`, `IS [NOT] DISTINCT FROM`, `CASE`, `COALESCE`,
  `NULLIF`; arithmetic `+ - * /` with DuckDB's types; the string functions `substring`, `trim`, `upper`, `lower`,
  `position`, `length` (`char_length`) and `||`; dates as `DATE '2024-03-15'` or `CAST('2024-03-15' AS DATE)`, and
  only the year of a date, `extract(year FROM …)`; the aggregates `count`, `sum`, `avg`, `min` and `max`, also over
  `DISTINCT` values.

What it does not translate yet, among others: other correlated scalar subqueries, correlated `IN` and `EXISTS`
subqueries that read another table of the query, aggregate all their rows or read a column that is no group key, scalar
subqueries other than correlated ones that are unnested and `EXISTS` inside an `IN` subquery or a scalar subquery, an
`IN` subquery inside an `EXISTS` subquery or, over several tables or with a subquery of its own, inside an `IN`
subquery, `EXISTS` under `OR` or with an aggregate; cross products, joins only by `<` or `OR`, and conditions over three
or more tables; `JOIN … USING` and `NATURAL JOIN`; `GROUP BY` an expression, `ORDER BY` a column that is no output;
window functions (`OVER`), `ROLLUP`, `CUBE` and `GROUPING SETS`; `OFFSET` and `NULLS FIRST`; `WITH RECURSIVE`; `SELECT`
without `FROM`; date arithmetic (`INTERVAL`), `CAST` to other types and further functions such as `abs`. Only queries
run: `CREATE`, `INSERT` and other statements are refused. A query that cannot run yet ends in an error, mostly an
`UnsupportedSQLError` that names the construct and often how to write it instead.

## SQL Shell

[`shell.py`](system/shell.py) is a small shell modelled on the DuckDB CLI: type a query and see its rows, or
`EXPLAIN` it to see its query graph and plan. A statement ends with a semicolon and may span several lines; each runs
in a transaction of its own that only reads.

```sh
uv run python -m system.shell --shop                                # the three sample tables
uv run python -m system.shell --tpch 0.01                           # TPC-H at scale factor 0.01
uv run python -m system.shell --shop -c "SELECT name FROM nation;"  # run statements, then exit
```

`--shop` loads three small sample tables, `nation`, `customer` and `orders`
([`datasets/shop.py`](system/datasets/shop.py)); `--tpch SF` loads TPC-H at scale factor `SF`, generated by DuckDB at
run time; without either the shell has no tables. `-c` runs statements and commands without the interactive prompt,
`--no-banner` skips the animated banner. Commands start with a dot:

| Command                          | What it does                                                                |
|----------------------------------|-----------------------------------------------------------------------------|
| `.tables`                        | list the tables                                                             |
| `.engine interpreted\|compiled`  | run the plans interpreted or compiled to Python code                        |
| `.bloom on\|off`                 | reduce the tables of acyclic queries by Bloom filters (semi-join reduction) |
| `.help`                          | list all commands                                                           |
| `.exit` or `.quit` (or Ctrl-D)   | leave the shell                                                             |

`.engine` and `.bloom` without an argument show the current setting. The animation at the top is a recording of the
shell, made by [`tools/record_shell_demo.py`](tools/record_shell_demo.py).

## Visualizations

Standalone animations in [`visualizations/`](visualizations).

### [validation-interval-to-point](https://htmlpreview.github.io/?https://github.com/explaindb/explaindb/blob/main/visualizations/validation-interval-to-point.html)

[<img src="docs/images/visualizations/validation-interval-to-point.jpg" width="480" alt="Transactions as intervals on a time axis, with the validation window and the serial schedule">](https://htmlpreview.github.io/?https://github.com/explaindb/explaindb/blob/main/visualizations/validation-interval-to-point.html)

MVCC validation under the isolation level serializable: a transaction that passes validation shrinks from its interval
[begin, commit] to a single point in time, a read-only transaction to its begin; the points form an equivalent serial
schedule.

Notebook: [MVCC-Playground](notebooks/MVCC-Playground.ipynb)
[![Open MVCC-Playground on Binder](https://mybinder.org/badge_logo.svg)](https://mybinder.org/v2/gh/explaindb/explaindb/main?urlpath=lab/tree/notebooks/MVCC-Playground.ipynb)

### [elasticity-resources-follow-demand](https://htmlpreview.github.io/?https://github.com/explaindb/explaindb/blob/main/visualizations/elasticity-resources-follow-demand.html)

[<img src="docs/images/visualizations/elasticity-resources-follow-demand.jpg" width="480" alt="One day of demand and capacity, with the DBMS tier as the bottleneck during an overload">](https://htmlpreview.github.io/?https://github.com/explaindb/explaindb/blob/main/visualizations/elasticity-resources-follow-demand.html)

Elasticity: one day of a teaching platform with the tiers App (scales out) and DBMS (scales up), run on premise, with
hosting, IaaS, PaaS (also with scheduled scaling by a timetable) or SaaS; shows bottlenecks, scale-up and scale-out, and
whether the capacity follows the demand.

### [call-through-dbms](https://htmlpreview.github.io/?https://github.com/explaindb/explaindb/blob/main/visualizations/call-through-dbms.html)

[<img src="docs/images/visualizations/call-through-dbms.jpg" width="480" alt="The DBMS as a factory building in cross-section, with the store floor and its robots">](https://htmlpreview.github.io/?https://github.com/explaindb/explaindb/blob/main/visualizations/call-through-dbms.html)

The architecture of a DBMS as a factory building in cross-section: its floors are the layers, box robots are the
components; orders go down the stairs on paper, results ride the lift up. `SELECT * FROM R WHERE id = 2` brings up one
box; `SELECT a, COUNT(*) FROM R GROUP BY a` reads every row and folds the copies into a bar chart, the only thing that
rides up to the application; a prepared query is planned once (`PREPARE q1 … WHERE id = ?`: the DBMS files the plan in a
key rack and hands back its name) and then run with a key (`EXECUTE q1 (id = 7)`): a copy of the plan goes on a VIP
ticket, and a VIP lift takes it straight down to the store (in 3D, with three.js; a synthetic voice speaks the narration
once the sound is switched on).

### [clock-scan](https://htmlpreview.github.io/?https://github.com/explaindb/explaindb/blob/main/visualizations/clock-scan.html)

[<img src="docs/images/visualizations/clock-scan.jpg" width="480" alt="Three query robots ride the scan car round the clock">](https://htmlpreview.github.io/?https://github.com/explaindb/explaindb/blob/main/visualizations/clock-scan.html)

Clock scan, as in QPipe and Crescando: one scan runs round a key-value store laid out like a clock and never stops;
three queries on different attributes get on at any hour, ride exactly once round and get off at their hour again, so
the one scan serves them all (19 values read instead of 36 with a scan per query; in 3D, with three.js; a synthetic
voice speaks the narration once the sound is switched on).

Notebook: [Shared-Scan](notebooks/Shared-Scan.ipynb)
[![Open Shared-Scan on Binder](https://mybinder.org/badge_logo.svg)](https://mybinder.org/v2/gh/explaindb/explaindb/main?urlpath=lab/tree/notebooks/Shared-Scan.ipynb)

### [yannakakis](https://htmlpreview.github.io/?https://github.com/explaindb/explaindb/blob/main/visualizations/yannakakis.html)

[<img src="docs/images/visualizations/yannakakis.jpg" width="480" alt="The join tree of R′, T′′′, U′ and S′ with the eight rows left outlined green, beside the query on the original relations and, equal to it, on the reduced ones">](https://htmlpreview.github.io/?https://github.com/explaindb/explaindb/blob/main/visualizations/yannakakis.html)

Yannakakis' semi-join reduction on an acyclic query: the joins of R, T, U and S form a tree with root R; each relation
shows only its keys and join attributes, as coloured boxes. For a semi-join a box robot carries just a column of keys
along an edge; at the other end the column is drawn out beside the rows of that relation, and a row stays only if its
key is in the column. Bottom-up (T′, T″, R′), then top-down (T′′′, U′, S′): 18 rows become 8, each one a part of the
join, and the query on the reduced relations gives the same result as on the original ones (with three.js; a synthetic
voice speaks the narration once the sound is switched on).

Notebook: [Result-DB](notebooks/Result-DB.ipynb)
[![Open Result-DB on Binder](https://mybinder.org/badge_logo.svg)](https://mybinder.org/v2/gh/explaindb/explaindb/main?urlpath=lab/tree/notebooks/Result-DB.ipynb)

### [b-tree](https://htmlpreview.github.io/?https://github.com/explaindb/explaindb/blob/main/visualizations/b-tree.html)

[<img src="docs/images/visualizations/b-tree.jpg" width="480" alt="A robot in a room of the index reads the interval signs over the holes in its floor; below the key row, chutes lead down to the next level">](https://htmlpreview.github.io/?https://github.com/explaindb/explaindb/blob/main/visualizations/b-tree.html)

A B⁺-tree as a warehouse: each leaf is a section of a rack on rails, holding up to 16 parcels sorted by key, linked to
its neighbours by chains; above it hangs the index, each inner node a room with up to 8 keys and a chute from each hole
in its floor down to a child. A robot runs a point query and a range query, then inserts three keys: one that fits, one
that splits a leaf and one whose splits go up to the root, so that a new root opens and the tree grows at the top. The
trees are those of the repository's `BPlusTree(8, 16)` (in 3D, with three.js; a synthetic voice speaks the narration
once the sound is switched on).

Notebook: [B-tree](notebooks/B-tree.ipynb)
[![Open B-tree on Binder](https://mybinder.org/badge_logo.svg)](https://mybinder.org/v2/gh/explaindb/explaindb/main?urlpath=lab/tree/notebooks/B-tree.ipynb)

### [storage-hierarchy](https://htmlpreview.github.io/?https://github.com/explaindb/explaindb/blob/main/visualizations/storage-hierarchy.html)

[<img src="docs/images/visualizations/storage-hierarchy.jpg" width="480" alt="The Earth in cross-section, a quarter cut away to show its mantle and core, the mine shaft from the DBMS house running down towards the centre">](https://htmlpreview.github.io/?https://github.com/explaindb/explaindb/blob/main/visualizations/storage-hierarchy.html)

The storage hierarchy as a mine shaft under the House DBMS, its depth to scale as access time: one CPU cycle
(5.7 GHz) is 11.2 cm, so L1 lies 45 cm under the basement floor, main memory 64 m, an NVMe SSD 32 km down and a hard
disk at the Earth's centre. A cage rides down at one constant speed; a stopwatch shows the cycles, the real time and
the time in a human scale (one cycle is half a second), while the film fast-forwards with the depth. A crate is one
cache line, eight values side by side: at each level the robot pulls one into the cage, on its way up a copy stays in
every faster level, and back at the floor the robot puts the value into a register. An SSD or a hard disk delivers a
page of 64 crates; the hard disk is a platter that turns, the Earth cut open to show it (in 3D, with three.js; a
synthetic voice speaks the narration once the sound is switched on).

### [external-sorting](https://htmlpreview.github.io/?https://github.com/explaindb/explaindb/blob/main/visualizations/external-sorting.html)

[<img src="docs/images/visualizations/external-sorting.jpg" width="480" alt="The workbench of main memory in the final merge: three input pages on places filled in their colours, the heap stand with two values on coloured plates, the output page filling up in green">](https://htmlpreview.github.io/?https://github.com/explaindb/explaindb/blob/main/visualizations/external-sorting.html)

External merge sort, seen from above, in the warehouse of the B-tree page: table R is 36 rack sections, each a page of
16 values; main memory is a workbench with room for 4 pages, and cables in the floor pull the pages between disk and
memory. Pass 0 reads R four pages at a time, sorts them with quicksort and writes nine runs; merge level 1 merges them
three at a time, with the merge's heap on a stand on the bench (one value per input run, the smallest at the root);
the final merge streams its pages to the query: 108 page reads and 72 writes. The runs and the merge groups are those
of the repository's `ExternalMergeSort` (in 3D, with three.js; a synthetic voice speaks the narration once the sound is
switched on).

Notebook: [External-Merge-Sort](notebooks/External-Merge-Sort.ipynb)
[![Open External-Merge-Sort on Binder](https://mybinder.org/badge_logo.svg)](https://mybinder.org/v2/gh/explaindb/explaindb/main?urlpath=lab/tree/notebooks/External-Merge-Sort.ipynb)

Notebook: [Replacement-Selection-Playground](notebooks/Replacement-Selection-Playground.ipynb)
[![Open Replacement-Selection-Playground on Binder](https://mybinder.org/badge_logo.svg)](https://mybinder.org/v2/gh/explaindb/explaindb/main?urlpath=lab/tree/notebooks/Replacement-Selection-Playground.ipynb)

### [row-or-column](https://htmlpreview.github.io/?https://github.com/explaindb/explaindb/blob/main/visualizations/row-or-column.html)

[<img src="docs/images/visualizations/row-or-column.jpg" width="480" alt="Row layout in 3D: four cache lines loaded, three quarters of their bytes unused">](https://htmlpreview.github.io/?https://github.com/explaindb/explaindb/blob/main/visualizations/row-or-column.html)

Row vs. column layout in main memory, and PAX (Partition Attributes Across): eight books stored row by row, column by
column, and in PAX, which keeps the row layout's pages of 128 bytes but groups each page by column inside. The database
reads whole pages, the processor (CPU) loads memory one 64-byte cache line at a time, so `SELECT MAX(price)` reads 2
pages and 4 cache lines of the row layout, 1 page and 1 cache line of the column layout, and 2 pages and 2 cache lines
of PAX. Pages of 4 KB (4,096 bytes) with 512 books show the same at real size: PAX loads as few cache lines as the
column layout (64), but reads every page, like the row layout (4 pages, where the column layout reads 1). The receipt at
the end counts both: I/O (input/output: the pages read) and memory traffic (the cache lines loaded). In 3D, with
three.js; a synthetic voice speaks the narration once the sound is switched on.

Notebook: [Data-Layout](notebooks/Data-Layout.ipynb)
[![Open Data-Layout on Binder](https://mybinder.org/badge_logo.svg)](https://mybinder.org/v2/gh/explaindb/explaindb/main?urlpath=lab/tree/notebooks/Data-Layout.ipynb)

### [compression-press](https://htmlpreview.github.io/?https://github.com/explaindb/explaindb/blob/main/visualizations/compression-press.html)

[<img src="docs/images/visualizations/compression-press.jpg" width="480" alt="A press flattens racks of parcels at X; a cart takes three pressed racks over a canal to Y">](https://htmlpreview.github.io/?https://github.com/explaindb/explaindb/blob/main/visualizations/compression-press.html)

Compression to save bandwidth, along the slides' formula: 15 racks (pages of the column city) go from X to Y, where a
customer waits for them; a bridge connects X and Y, and together two carts carry one rack per second over it: the
bandwidth. Without compression every rack needs its own trip: 15 s. With a cheap compression a press at X flattens three
racks onto one cart, the cart drives, and a pump station at Y blows them up again: 3 + 5 + 0.5 = 8.5 s. With an
expensive one a heavy press flattens them to a fifth but needs ten seconds a rack: 150 + 3 + 6 = 159 s, slower than
without. Compressed beforehand, X needs no press: 5 + 0.5 = 5.5 s; and if the customer can read them pressed, Y needs no
pump either: 5 s. Signs over the press, the bridge and the pump station show the terms of the formula, an LED their sum;
a table at the end sets the five ways side by side (in 3D, with three.js; a synthetic voice speaks the narration once
the sound is switched on).

### [database-buffer](https://htmlpreview.github.io/?https://github.com/explaindb/explaindb/blob/main/visualizations/database-buffer.html)

[<img src="docs/images/visualizations/database-buffer.jpg" width="480" alt="Six wooden picture frames, each with a page fixed by a red clip, in front of a wall of blocks; beside them the pseudo-code of GET">](https://htmlpreview.github.io/?https://github.com/explaindb/explaindb/blob/main/visualizations/database-buffer.html)

How a database buffer works, along the slides' pseudo-code of GET: the disk is a wall of thousands of blocks, main
memory a small platform in front of it with six picture frames, the slots of the buffer. A miss copies a block across
the gap into a frame, a hit finds the page there. A fix is a red clip turned across the page, one per GET, with the
letter of the process that holds it: the page cannot be taken out of its frame. A page changed in memory turns amber
and is written back to its block before it may leave; a clean one is just dropped. When every page is fixed, GET has
to wait. The page simulates the buffer (the least recently used page that is not fixed goes) and shows that
simulation; labels under the frames show for how many GETs each page has not been used, and the header counts hits, misses, disk reads and disk
writes (in 3D, with three.js; a synthetic voice speaks the narration once the sound is switched on).

### [landscape](https://htmlpreview.github.io/?https://github.com/explaindb/explaindb/blob/main/visualizations/landscape.html)

[<img src="docs/images/visualizations/landscape.jpg" width="480" alt="The whole landscape from afar: three wooded hills cut open at the front, each with a website on its summit and houses on its slope; under the middle one a great brick hall and a lift shaft down through the strata">](https://htmlpreview.github.io/?https://github.com/explaindb/explaindb/blob/main/visualizations/landscape.html)

All visualizations in one world, as a table of contents: a flight over a hillside with the website on its summit,
the app below it and the DBMS house further down, then through a great hall beside the house with the house's three
floors (queries, store, data store) and down the lift shaft to main memory. Every other page has its place there,
built from that page's own parts: the clock, the Yannakakis join tree as a relief, the index warehouse, external merge
sort, the press at the canal, the buffer's frames; Row or Column runs in a small cinema. A list names the places; a
click on a place, or the button "Watch the film", lays its page over the landscape, and "Back to the landscape"
returns to the same place (in 3D, with three.js; a synthetic voice speaks the narration once the sound is switched
on).

## Notebooks

The notebooks are grouped by the chapters of the [tutorial](docs/tutorial/README.md), which explains each
topic and points to the code that implements it. The launch badge opens a notebook directly on Binder.

### Try It in the Browser

[![Binder](https://mybinder.org/badge_logo.svg)](https://mybinder.org/v2/gh/explaindb/explaindb/main?urlpath=lab/tree/notebooks)

Click the badge to open the notebooks in JupyterLab on [mybinder.org](https://mybinder.org), with no
installation needed. The start can take a few minutes the first time, after a change to the repository,
or after a longer pause, while Binder builds the environment. Sessions are temporary: they end after a
period of inactivity, or after a few hours at most, and all your changes are lost. Download any notebook
you want to keep (**File → Download**). mybinder.org is a free public service: do not upload private or
confidential data, and do not enter passwords in a Binder session.

### Storage & Data Layout

| Notebook | Topic | Launch |
|---|---|---|
| [Column-Compression-Playground](notebooks/Column-Compression-Playground.ipynb) | Compressing a column with dictionary encoding, run-length encoding (RLE) and delta encoding: the lecture's examples, generated columns or your own, their sizes compared, and the decoding step by step | [![Open Column-Compression-Playground on Binder](https://mybinder.org/badge_logo.svg)](https://mybinder.org/v2/gh/explaindb/explaindb/main?urlpath=lab/tree/notebooks/Column-Compression-Playground.ipynb) |
| [Data-Layout](notebooks/Data-Layout.ipynb) | Row vs. column layout: how much each layout has to read for different queries | [![Open Data-Layout on Binder](https://mybinder.org/badge_logo.svg)](https://mybinder.org/v2/gh/explaindb/explaindb/main?urlpath=lab/tree/notebooks/Data-Layout.ipynb) |
| [MVCC-Playground](notebooks/MVCC-Playground.ipynb) | Building schedules of transactions by clicking and running them operation by operation on the MVCC store, serializable, under snapshot isolation or without validation | [![Open MVCC-Playground on Binder](https://mybinder.org/badge_logo.svg)](https://mybinder.org/v2/gh/explaindb/explaindb/main?urlpath=lab/tree/notebooks/MVCC-Playground.ipynb) |
| [RAID-Nesting-Trade-offs](notebooks/RAID-Nesting-Trade-offs.ipynb) | Nesting RAID 0 arrays and its effect on sequential read performance | [![Open RAID-Nesting-Trade-offs on Binder](https://mybinder.org/badge_logo.svg)](https://mybinder.org/v2/gh/explaindb/explaindb/main?urlpath=lab/tree/notebooks/RAID-Nesting-Trade-offs.ipynb) |
| [RAID-Playground](notebooks/RAID-Playground.ipynb) | Building RAID arrays of one or two levels by clicking, failing disks and seeing which blocks survive, and comparing their cost, speed and failure tolerance | [![Open RAID-Playground on Binder](https://mybinder.org/badge_logo.svg)](https://mybinder.org/v2/gh/explaindb/explaindb/main?urlpath=lab/tree/notebooks/RAID-Playground.ipynb) |

### Indexing

| Notebook | Topic | Launch |
|---|---|---|
| [Adaptive-Radix-Tree-Playground](notebooks/Adaptive-Radix-Tree-Playground.ipynb) | An adaptive radix tree (ART) built key by key: nodes of four sizes that grow, lazy expansion and path compression, the way of a lookup key, and its sizes next to a radix trie | [![Open Adaptive-Radix-Tree-Playground on Binder](https://mybinder.org/badge_logo.svg)](https://mybinder.org/v2/gh/explaindb/explaindb/main?urlpath=lab/tree/notebooks/Adaptive-Radix-Tree-Playground.ipynb) |
| [B-tree](notebooks/B-tree.ipynb) | Building a B⁺-tree step by step, with visualized splits and leaf chain | [![Open B-tree on Binder](https://mybinder.org/badge_logo.svg)](https://mybinder.org/v2/gh/explaindb/explaindb/main?urlpath=lab/tree/notebooks/B-tree.ipynb) |
| [Bitmaps-and-Bloom-Filters](notebooks/Bitmaps-and-Bloom-Filters.ipynb) | Bitmap indexes, their compression (WAH), and Bloom filters for fast "is this value present?" checks | [![Open Bitmaps-and-Bloom-Filters on Binder](https://mybinder.org/badge_logo.svg)](https://mybinder.org/v2/gh/explaindb/explaindb/main?urlpath=lab/tree/notebooks/Bitmaps-and-Bloom-Filters.ipynb) |
| [Bitmap-and-Bloom-Filter-Playground](notebooks/Bitmap-and-Bloom-Filter-Playground.ipynb) | Predicates on the lecture's table evaluated list by list on equality-encoded bitmap indexes, a Bloom filter inserting and looking up keys one by one, drawn as on the slides, and its false-positive rate with the optimal number of hash functions, computed and measured | [![Open Bitmap-and-Bloom-Filter-Playground on Binder](https://mybinder.org/badge_logo.svg)](https://mybinder.org/v2/gh/explaindb/explaindb/main?urlpath=lab/tree/notebooks/Bitmap-and-Bloom-Filter-Playground.ipynb) |
| [Bit-Sequences-in-Pandas](notebooks/Bit-Sequences-in-Pandas.ipynb) | Boolean masks in pandas as bit sequences: filtering rows and combining masks with AND | [![Open Bit-Sequences-in-Pandas on Binder](https://mybinder.org/badge_logo.svg)](https://mybinder.org/v2/gh/explaindb/explaindb/main?urlpath=lab/tree/notebooks/Bit-Sequences-in-Pandas.ipynb) |
| [Christmas-Tree](notebooks/Christmas-Tree.ipynb) | Radix and descriptor tries, with buffered and "crystal ball" variants | [![Open Christmas-Tree on Binder](https://mybinder.org/badge_logo.svg)](https://mybinder.org/v2/gh/explaindb/explaindb/main?urlpath=lab/tree/notebooks/Christmas-Tree.ipynb) |
| [Radix-Trie-Playground](notebooks/Radix-Trie-Playground.ipynb) | The way of a key through a radix trie, level by level, for 1, 2, 4 or 8 bits per level, and what each shape costs in nodes and pointers, built in advance or on demand | [![Open Radix-Trie-Playground on Binder](https://mybinder.org/badge_logo.svg)](https://mybinder.org/v2/gh/explaindb/explaindb/main?urlpath=lab/tree/notebooks/Radix-Trie-Playground.ipynb) |
| [Recursive-Model-Index](notebooks/Recursive-Model-Index.ipynb) | A learned index (RMI) for searching sorted data | [![Open Recursive-Model-Index on Binder](https://mybinder.org/badge_logo.svg)](https://mybinder.org/v2/gh/explaindb/explaindb/main?urlpath=lab/tree/notebooks/Recursive-Model-Index.ipynb) |

### Query Processing

| Notebook | Topic | Launch |
|---|---|---|
| [Result-DB](notebooks/Result-DB.ipynb) | Result subdatabases (`SELECT RESULTDB`): only the tuples of each relation that take part in a join result, via SQL rewrites or Yannakakis' semi-joins | [![Open Result-DB on Binder](https://mybinder.org/badge_logo.svg)](https://mybinder.org/v2/gh/explaindb/explaindb/main?urlpath=lab/tree/notebooks/Result-DB.ipynb) |
| [CodeGen](notebooks/CodeGen.ipynb) | Compiling a join query plan into Python code and comparing its speed with interpreting the plan | [![Open CodeGen on Binder](https://mybinder.org/badge_logo.svg)](https://mybinder.org/v2/gh/explaindb/explaindb/main?urlpath=lab/tree/notebooks/CodeGen.ipynb) |
| [Shared-Scan](notebooks/Shared-Scan.ipynb) | Several concurrent queries sharing one pass over the data | [![Open Shared-Scan on Binder](https://mybinder.org/badge_logo.svg)](https://mybinder.org/v2/gh/explaindb/explaindb/main?urlpath=lab/tree/notebooks/Shared-Scan.ipynb) |
| [External-Merge-Sort](notebooks/External-Merge-Sort.ipynb) | Sorting data larger than main memory with the repo's external merge sort: runs by quicksort or replacement selection, a small example after the lecture's drawn as merge trees, elements written and read counted as memory shrinks or the fan-in grows | [![Open External-Merge-Sort on Binder](https://mybinder.org/badge_logo.svg)](https://mybinder.org/v2/gh/explaindb/explaindb/main?urlpath=lab/tree/notebooks/External-Merge-Sort.ipynb) |
| [Replacement-Selection-Playground](notebooks/Replacement-Selection-Playground.ipynb) | Run generation by replacement selection on your own input, step by step: main memory as one array, with the heap at its front drawn as a tree, its maintenance comparison by comparison and swap by swap, the linear bulk load included, the list for the next run behind it, and the output runs | [![Open Replacement-Selection-Playground on Binder](https://mybinder.org/badge_logo.svg)](https://mybinder.org/v2/gh/explaindb/explaindb/main?urlpath=lab/tree/notebooks/Replacement-Selection-Playground.ipynb) |
| [Top-k](notebooks/Top-k.ipynb) | `ORDER BY title LIMIT 10` without sorting all rows | [![Open Top-k on Binder](https://mybinder.org/badge_logo.svg)](https://mybinder.org/v2/gh/explaindb/explaindb/main?urlpath=lab/tree/notebooks/Top-k.ipynb) |
| [Online-Aggregation](notebooks/Online-Aggregation.ipynb) | A running estimate of an aggregate before the scan completes | [![Open Online-Aggregation on Binder](https://mybinder.org/badge_logo.svg)](https://mybinder.org/v2/gh/explaindb/explaindb/main?urlpath=lab/tree/notebooks/Online-Aggregation.ipynb) |

### Query Optimization

| Notebook | Topic | Launch |
|---|---|---|
| [PlanEnumeration](notebooks/PlanEnumeration.ipynb) | Join-order enumeration algorithms (DPsize, DPsub, DPccp) | [![Open PlanEnumeration on Binder](https://mybinder.org/badge_logo.svg)](https://mybinder.org/v2/gh/explaindb/explaindb/main?urlpath=lab/tree/notebooks/PlanEnumeration.ipynb) |
| [Distributed-Joins](notebooks/Distributed-Joins.ipynb) | Executing a join across several nodes | [![Open Distributed-Joins on Binder](https://mybinder.org/badge_logo.svg)](https://mybinder.org/v2/gh/explaindb/explaindb/main?urlpath=lab/tree/notebooks/Distributed-Joins.ipynb) |

### Multidimensional

| Notebook | Topic | Launch |
|---|---|---|
| [Z-Order-Curve](notebooks/Z-Order-Curve.ipynb) | Z-codes (Morton codes): mapping 2-D data to 1-D while preserving locality | [![Open Z-Order-Curve on Binder](https://mybinder.org/badge_logo.svg)](https://mybinder.org/v2/gh/explaindb/explaindb/main?urlpath=lab/tree/notebooks/Z-Order-Curve.ipynb) |

## Setting Up the Environment with uv

This repository uses [uv](https://docs.astral.sh/uv/) to manage its Python version and dependencies.
uv installs the correct Python interpreter for you, so no separate Python installation is required.

### 1. Install uv

- **macOS/Linux**:
    ```sh
    curl -LsSf https://astral.sh/uv/install.sh | sh
    ```
- **Windows** (PowerShell):
    ```sh
    powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
    ```

See the [uv installation docs](https://docs.astral.sh/uv/getting-started/installation/) for
alternatives (Homebrew, pipx, etc.).

### 2. Clone the Repository

```sh
git clone https://github.com/explaindb/explaindb.git
cd explaindb
```

### 3. Install Dependencies

```sh
uv sync
```

This creates a virtual environment in `.venv/`, installs Python 3.12 if needed, and installs all
required packages from `uv.lock`.

### 4. Run Jupyter Notebook

```sh
uv run jupyter notebook
```

This opens a browser window listing the files in the current directory. The notebooks live in the
`notebooks/` directory; open them from there. Any command can be run inside the project environment by
prefixing it with `uv run` — no manual environment activation needed.

Alternatively, you may run the notebooks in an IDE like
[PyCharm](https://www.jetbrains.com/pycharm/); point its interpreter at the `.venv/` created by uv.

## Running the Tests

```sh
uv run python -m unittest discover system/tests/
```

The TPC-H benchmark times every TPC-H query that ExplainDB runs in full (`TpchTest.FULL_QUERIES`), its simple plan
interpreted and compiled and DuckDB on the same data, at the scale factors 0.01 and 0.1 (about 15 minutes); a run at
0.01 alone is quicker. The mode `rust` runs the same plans in Rust (it needs `cargo`, see
[generated/rust](generated/rust/README.md)):

```sh
uv run python -m system.benchmarks.tpch --scale-factors 0.01 --repetitions 1
uv run python -m system.benchmarks.tpch --scale-factors 0.01 --repetitions 1 --modes interpreted compiled rust
```

See [CONTRIBUTING.md](CONTRIBUTING.md#tpc-h-benchmark) for its options and for comparing two runs.

## API Documentation

The API documentation, generated from the source docstrings, is available online at
<https://bigdata.uni-saarland.de/software/explaindb/index.html>. How to build it locally is described in
[CONTRIBUTING.md](CONTRIBUTING.md#api-documentation).

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for the code formatting, the docstring conventions, and how
dependencies, notebooks and the API documentation are maintained.

## License

ExplainDB is licensed under the [GNU Affero General Public License v3.0](LICENSE) (AGPL-3.0).
Copyright (C) 2026 Prof. Dr. Jens Dittrich, Saarland University.

The pages `visualizations/row-or-column.html`, `visualizations/call-through-dbms.html`,
`visualizations/clock-scan.html`, `visualizations/yannakakis.html`, `visualizations/b-tree.html`,
`visualizations/storage-hierarchy.html`, `visualizations/external-sorting.html`,
`visualizations/compression-press.html` and `visualizations/database-buffer.html` also embed third-party code and
fonts under their own licenses: three.js (MIT License) and the fonts Archivo and JetBrains Mono (SIL Open Font License
1.1). Each page gives their copyright and license notices. All nine pages also embed a synthetic voice, spoken with the model Ming-3.0-tts (MIT License, voice
UK_George); each page names it.
`visualizations/landscape.html` embeds three.js, the two fonts and the same synthetic voice as well, which it names
too, and code of the other pages' scenes. It also embeds a short silent film clip of a lecture (the lecturer at the
blackboard).
`visualizations/storage-hierarchy.html` also embeds map data from Natural Earth (public domain).

## Contributors

People, in order of number of commits:

- [Jens Dittrich](https://bigdata.uni-saarland.de/people/jensdittrich.html)
- [Marcel Maltry](https://bigdata.uni-saarland.de/people/marcelmaltry.html)
- [Simon Rink](https://bigdata.uni-saarland.de/people/simonrink.html)
- [Luca Gretscher](https://bigdata.uni-saarland.de/people/lucagretscher.html)
- [Joris Nix](https://bigdata.uni-saarland.de/people/jorisnix.html)
- [Su Yılmaz](https://bigdata.uni-saarland.de/people/suyilmaz.html)

With help from [Claude](https://claude.com/claude-code), an AI coding assistant by Anthropic, credited as
co-author on commits.
