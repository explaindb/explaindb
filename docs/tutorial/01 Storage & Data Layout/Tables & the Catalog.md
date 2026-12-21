# Tables & the Catalog

The key-value store of this repository keeps objects under ids and knows nothing about their content. A relational
database system knows more: it has **tables** with named, typed **columns**, a **primary key** that identifies each
row, and **foreign keys** that name rows of other tables. This description of the data is the **schema**, and the
place where a database system keeps it is the **catalog**. SQL needs the catalog to resolve the names in a query
(which table has a column `l_quantity`?), and the query optimizer uses the keys to estimate the sizes of results
and to plan the joins.

This page shows how ExplainDB describes a schema, how a row of a table is stored in the key-value store, and how a
schema itself becomes data.

## In this repo

- **Implementation:** [`system/catalog/types.py`](../../../system/catalog/types.py) (the column types),
  [`system/catalog/schema.py`](../../../system/catalog/schema.py) (`Column`, `PrimaryKey`, `ForeignKey`,
  `TableSchema`), [`system/catalog/records.py`](../../../system/catalog/records.py) (reading catalog records back),
  [`system/stores/keys.py`](../../../system/stores/keys.py) (the ids of rows and the prefixes of tables),
  [`system/catalog/schema_checking_store.py`](../../../system/catalog/schema_checking_store.py) (the store that
  checks every change), [`system/catalog/catalog.py`](../../../system/catalog/catalog.py) (creating and listing
  namespaces and tables) and [`system/datasets/tpch.py`](../../../system/datasets/tpch.py) (loading TPC-H).
- **Tests:** [`system/tests/catalog/`](../../../system/tests/catalog) — every value a type accepts or refuses, every
  malformed schema, row and record.
- **Design records:** [`docs/changes/catalog-schema/DECISION.md`](../../changes/catalog-schema/DECISION.md),
  [`docs/changes/schema-checking-store/DECISION.md`](../../changes/schema-checking-store/DECISION.md),
  [`docs/changes/tpch-loader/DECISION.md`](../../changes/tpch-loader/DECISION.md) and
  [`docs/changes/table-reads/DECISION.md`](../../changes/table-reads/DECISION.md).

## Column types

ExplainDB has four column types, enough for the TPC-H benchmark. Each type says exactly which Python values a
column of that type holds:

| Type | Python value | Accepted | Refused |
|---|---|---|---|
| `INT` | signed 64-bit `int`, like Rust's `i64` | `1`, `-(2**63)` | `True`, `1.0`, `2**63` |
| `DECIMAL(p,s)` | finite `decimal.Decimal` with at most `p - s` digits before the point and at most `s` after it | `Decimal("17.00")` in `DECIMAL(15,2)` | `Decimal("17.005")`, `17.0`, `Decimal("NaN")` |
| `DATE` | `datetime.date` | `date(1996, 3, 13)` | a `datetime`, the string `"1996-03-13"` |
| `VARCHAR` | `str` that can be written as UTF-8 | `""`, `"ä"` | `b"abc"`, a lone surrogate `"\ud800"` |

The checks are strict on purpose. In Python, `bool` is a subclass of `int` and `datetime` a subclass of `date`, so `INT`
explicitly refuses `True` and `False`, and `DATE` refuses a `datetime`. Prices are `Decimal`, not `float`: `0.1 + 0.2`
is not `0.3` in binary floating point, and a sum of prices must be exact. A `DECIMAL` counts its digits as written:
`Decimal("1.50")` has two digits after the point, so `DECIMAL(15,1)` refuses it. The log keeps every written digit (see
[Durability & the Log](<Durability & the Log.md>)), so a value comes back from a crash exactly as it was committed.

```python
from decimal import Decimal
from system.catalog.types import INT, decimal

decimal(15, 2).accepts(Decimal("1.50"))  # True
decimal(15, 1).accepts(Decimal("1.50"))  # False
INT.accepts(True)                        # False
```

## A table: columns and keys

A `TableSchema` names its namespace, its name, its columns, its primary key and its foreign keys. Here is a part
of TPC-H's `lineitem`, whose primary key spans two columns and whose foreign key names a row of `orders`:

```python
from system.catalog.schema import Column, ForeignKey, PrimaryKey, TableSchema
from system.catalog.types import INT, decimal

lineitem = TableSchema(
    "tpch",
    "lineitem",
    [Column("l_orderkey", INT), Column("l_linenumber", INT), Column("l_quantity", decimal(15, 2))],
    PrimaryKey(["l_orderkey", "l_linenumber"]),
    [ForeignKey(["l_orderkey"], "tpch", "orders", ["o_orderkey"])],
)
```

A schema checks itself when it is built, so a broken schema never exists:

- names match `[a-z_][a-z0-9_]*`, so they can never carry quotes, dots or slashes into an id or generated code;
- no column is named twice, and every key names existing columns;
- a primary key has no `DECIMAL` column: a key becomes part of an id, and an id holds only ints, strings and dates;
- the columns of a key are given as a list or a tuple (and kept as a tuple), never as a single string:
  `PrimaryKey("id")` raises a `TypeError`, because turning the string into a tuple, `tuple("id")`, would silently
  make it the two columns `"i"` and `"d"`.

A foreign key stays a value in the row, as in SQL: `l_orderkey` holds the number of an order, not a pointer to the
order's object. A schema does not check whether the target table exists; that needs the catalog in the store
(see [the schema-checking store](#the-schema-checking-store)).

## A row and its id

A row is a dict with exactly the columns of the table as keys and no `None` value: unlike in SQL, no column may be
NULL yet. `check_row` refuses a row that does not fit the schema, with a message that names the column or columns:

```python
row = {"l_orderkey": 1, "l_linenumber": 3, "l_quantity": Decimal("17.00")}
lineitem.check_row(row)               # fits
lineitem.check_row(dict(row, l_quantity=None))
# ValueError: column l_quantity of tpch.lineitem is not nullable
lineitem.check_row(dict(row, l_quantity=17.0))
# ValueError: column l_quantity of tpch.lineitem is a DECIMAL(15,2), which does not accept 17.0
```

The primary key turns a row into its id in the store. `key_of` always gives a tuple, also for a key of one column,
and `object_id` joins namespace, table and key into an id in which every part ends with `/`:

```python
from system.stores.keys import object_id, table_prefix

lineitem.primary_key.key_of(row)          # (1, 3)
object_id("tpch", "lineitem", (1, 3))     # 'tpch/lineitem/1/3/'
table_prefix("tpch", "lineitem")          # 'tpch/lineitem/'
```

All rows of a table share the table's prefix, so reading a table means reading all ids with that prefix; how the
MVCC store reads and validates one table is explained in
[MVCC & Versioned Stores](<MVCC & Versioned Stores.md#tables-as-prefixes>).

## Namespaces

The first part of an id is a **namespace**. PostgreSQL calls this a `SCHEMA`, a different use of the word than the
schema of a table above: it groups tables, the TPC-H tables
live in `tpch`, the tables of another database in another namespace, and a query may join tables of several
namespaces. The namespace `catalog` is reserved for the catalog itself; a table may still be called `catalog`.

## The catalog is data

PostgreSQL keeps its catalog in ordinary tables (`pg_class` for the tables, `pg_attribute` for the columns), stored like
the user's data. ExplainDB does the same: a table's schema is written as a **catalog record**, a plain dict of dicts,
lists, strings and ints, which lives in the same transactional store as the rows. So a schema is versioned, logged and
recovered after a crash like any row.

```python
lineitem.to_record()
# {"namespace": "tpch", "name": "lineitem",
#  "columns": [{"name": "l_orderkey", "type": {"kind": "INT"}}, ...,
#              {"name": "l_quantity", "type": {"kind": "DECIMAL", "precision": 15, "scale": 2}}],
#  "primary_key": ["l_orderkey", "l_linenumber"],
#  "foreign_keys": [{"columns": ["l_orderkey"], "target_namespace": "tpch",
#                    "target_table": "orders", "target_columns": ["o_orderkey"]}]}
```

`TableSchema.from_record` reads such a record back strictly: exactly the expected keys, exactly the expected types
(no `bool` for an `int`, no `tuple` for a `list`, and keys and values of type `str` itself, not of a subclass such
as an enum), and then the checks of a schema described above. A record
is data that anyone with access to the store could have written, so nothing in it is trusted.

The catalog records live under ids in the namespace `catalog`, built like the ids of rows: one record per namespace,
`catalog/namespaces/<namespace>/`, and one per table, `catalog/tables/<namespace>/<table>/`. So the catalog is itself
a group of tables, as `pg_class` is in PostgreSQL.

## The schema-checking store

The MVCC store accepts any object under any id; it knows nothing about tables. Changing it to check rows would tie
the store to the catalog, and its many tests, which store arbitrary objects, would need a switch. ExplainDB instead
wraps the store in a **decorator**: an object with the same operations as the store, which holds a reference to the
store and hands every call on to it, after checking it if it changes data.

```text
SchemaCheckingStore            same operations as the store
│   insert_object, update_object, delete_object, put, delete, bulkload  → check against the catalog, then hand on
│   begin/commit/abort, read_objects, read_object, get, indexes, …      → hand on unchanged
▼
IndexedTransactionalKeyValueStore   (the MVCC store, unchanged)
```

Before the decorator hands on a change of a row, it reads the table's catalog record **in the same transaction**,
checks the row with `check_row`, checks that the id is the one built from the row's key, and hands on a copy of the
row with its columns in the order of the schema. As the catalog record is read through the store, it is in the
read set of the transaction: under the serializable isolation level, a concurrent change of that record aborts the
transaction. Today a catalog record is only inserted, never updated or deleted, so this matters for a table that a
concurrent transaction creates, and later for dropping or changing a table. Catalog records are checked as well: a
table's namespace must exist, and every foreign key must name an existing table (or the table itself), its primary
key columns in their order, with the same types.

```python
from system.catalog import catalog
from system.catalog.schema import Column, PrimaryKey, TableSchema
from system.catalog.schema_checking_store import SchemaCheckingStore
from system.catalog.types import INT, VARCHAR
from system.stores.IndexedMVCC import IndexedTransactionalKeyValueStore

customer = TableSchema("shop", "customer", [Column("c_id", INT), Column("c_name", VARCHAR)], PrimaryKey(["c_id"]))
store = SchemaCheckingStore(IndexedTransactionalKeyValueStore())
t = store.begin_transaction()
catalog.create_namespace(store, "shop", t)
catalog.create_table(store, customer, t)
store.insert_object("shop/customer/1/", {"c_name": "Ada", "c_id": 1}, t)  # kept as {"c_id": 1, "c_name": "Ada"}
store.insert_object("shop/customer/2/", {"c_id": 2, "c_name": None}, t)
# ValueError: column c_name of shop.customer is not nullable
store.insert_object("shop/order/1/", {"o_id": 1}, t)
# ValueError: table shop.order does not exist
store.insert_object("shop/customer/3/", {"c_id": 4, "c_name": "Bob"}, t)
# ValueError: the row with the key (4,) has the id shop/customer/4/, not shop/customer/3/
store.update_object("catalog/tables/shop/customer/", {}, t)
# ValueError: the catalog record catalog/tables/shop/customer/ cannot be changed
store.commit_transaction(t)
```

A refused change writes nothing, and the transaction goes on. The schema of a table is read once per transaction
and kept until it ends, so loading many rows reads the catalog once per table. The decorated store is the one a
database system uses. Whoever uses the undecorated store directly, as the store's own tests do, can still write
anything: the check is a layer on top of the store, not a part of it.

## Loading TPC-H

[TPC-H](https://www.tpc.org/tpch/) is the standard benchmark of analytical queries: eight tables about parts,
suppliers, customers, orders and their line items, and 22 queries over them. ExplainDB loads it into the
schema-checking store with [`system/datasets/tpch.py`](../../../system/datasets/tpch.py); most of its queries run on
these tables, and the tests compare their results with those of DuckDB.

DuckDB generates the data in memory with its extension `tpch` (`CALL dbgen(sf = 0.01)`, under 0.1 s for scale
factor 0.01, which gives 60,175 line items). DuckDB's `DESCRIBE` gives the columns and their types, which
`column_type_of` maps to the catalog's types (`INTEGER` and `BIGINT` to `INT`, `DECIMAL(p,s)`, `DATE`, `VARCHAR`;
any other type is refused). DuckDB's tables carry no keys, so the primary and foreign keys are written down in
`TPCH_TABLES`, in an order in which every referenced table comes first:

| table | primary key | foreign keys |
|---|---|---|
| region | `r_regionkey` | |
| nation | `n_nationkey` | `n_regionkey` → region |
| supplier | `s_suppkey` | `s_nationkey` → nation |
| customer | `c_custkey` | `c_nationkey` → nation |
| part | `p_partkey` | |
| partsupp | `ps_partkey, ps_suppkey` | `ps_partkey` → part, `ps_suppkey` → supplier |
| orders | `o_orderkey` | `o_custkey` → customer |
| lineitem | `l_orderkey, l_linenumber` | `l_orderkey` → orders, `(l_partkey, l_suppkey)` → partsupp, `l_partkey` → part, `l_suppkey` → supplier |

`load_tpch(store, TA_id)` first does everything that can fail outside the store (checking its arguments, `dbgen`,
`DESCRIBE`, mapping the types), then creates the namespace `tpch`, the eight tables and all rows through the
schema-checking store, in the caller's transaction. It neither begins, commits nor aborts it: on an error the
caller aborts, so the whole database appears with the caller's commit or not at all. Every row is checked against
its schema on the way in:

```python
from system.datasets.tpch import load_tpch

store = SchemaCheckingStore(IndexedTransactionalKeyValueStore())
t = store.begin_transaction()
load_tpch(store, t)  # about 1.3 s
store.commit_transaction(t)

t = store.begin_transaction()
catalog.tables(store, "tpch", t)
# ['customer', 'lineitem', 'nation', 'orders', 'part', 'partsupp', 'region', 'supplier']
catalog.table(store, "tpch", "lineitem", t).foreign_keys[1]
# ForeignKey(columns=('l_partkey', 'l_suppkey'), target_namespace='tpch', target_table='partsupp',
#            target_columns=('ps_partkey', 'ps_suppkey'))
store.read_object(t, "tpch/partsupp/1/2/")
# {'ps_partkey': 1, 'ps_suppkey': 2, 'ps_availqty': 3325, 'ps_supplycost': Decimal('771.64'), 'ps_comment': '…'}
```

A second namespace can hold another copy, e.g. `load_tpch(store, t, namespace="bench")`; its foreign keys then
point into `bench`.

## Reading a table in a plan

A query plan reads a table with a **table scan**, the leaf of the plan that pushes the rows of one table to its
parent: `TableScan(store, namespace, table, TA_id)` in the push model of
[`operators.py`](../../../system/query_processing/operators.py), and `VectorizedTableScan(…, batch_size=1024)`, which
pushes batches of columns, in [`vectorized_operators.py`](../../../system/query_processing/vectorized_operators.py).
Both read the table with one read of its prefix (`tpch/orders/`) in the transaction they are given, when the plan is
opened; they neither begin nor end that transaction. All scans of a plan therefore read the same snapshot, and they
see the transaction's own writes up to the moment the plan is opened. The order of the rows is not specified.

```python
from datetime import date

from system.query_processing.expressions import Column, Constant, Lt
from system.query_processing.operators import Count, Filter, TableScan

t = store.begin_transaction()
plan = Count(
    Filter(
        TableScan(store, "tpch", "orders", t),
        Lt(Column("o_orderdate"), Constant(date(1993, 1, 1))),
    )
)
plan.interpret_open()
plan.interpret_close()
plan.num_tuples  # 2256
plan.dump()
# Count
#   Filter on `o_orderdate < DATE '1993-01-01'`
#     TableScan(tpch.orders)
```

A scan does not check that its table exists: a scan of a missing table pushes nothing. Checking names against the
catalog is the job of the translation from SQL, which refuses an unknown table or column with a `ValueError`, see
[From SQL to the Query Graph](<../04 Query Optimization/From SQL to the Query Graph.md>).

A scan keys every row by the plain column names of its table (`e_name`). A query that reads a table twice, as
`FROM employee e, employee b` for each employee and their boss, needs to keep both rows apart: the join merges two
rows into one dict, and a key that both sides share would keep only one value. The keyword parameter `relation` of
both scans keys every column by the name of the relation in the query instead, `e.e_name`, the name of
`QualifiedColumn("e", "e_name")` in filters and of the join attributes. A small made-up table and the employees whose
boss is Ada:

```python
from system.catalog.schema import Column, PrimaryKey, TableSchema
from system.query_processing.expressions import Eq, QualifiedColumn
from system.query_processing.operators import SHJ, Collect, Project

t = store.begin_transaction()
employee = TableSchema(
    "shop",
    "employee",
    [Column("e_id", INT), Column("e_name", VARCHAR), Column("e_boss", INT)],
    PrimaryKey(["e_id"]),
)
catalog.create_namespace(store, "shop", t)
catalog.create_table(store, employee, t)
for e_id, e_name, e_boss in [(1, "Ada", 1), (2, "Bob", 1), (3, "Cy", 1), (4, "Dee", 2)]:
    store.insert_object(f"shop/employee/{e_id}/", {"e_id": e_id, "e_name": e_name, "e_boss": e_boss}, t)

plan = Collect(
    Project(
        SHJ(
            Filter(
                TableScan(store, "shop", "employee", t, relation="b"),
                Eq(QualifiedColumn("b", "e_name"), Constant("Ada")),
            ),
            TableScan(store, "shop", "employee", t, relation="e"),
            "b.e_id",
            "e.e_boss",
        ),
        ["e.e_name", "b.e_name"],
    )
)
plan.interpret_open()
plan.interpret_close()
sorted(plan.result)
# [('Ada', 'Ada'), ('Bob', 'Ada'), ('Cy', 'Ada')]
plan.dump()
# Collect
#   Project on `e.e_name, b.e_name`
#     SHJ on `b.e_id=e.e_boss`
#       Filter on `b.e_name = 'Ada'`
#         TableScan(shop.employee AS b)
#       TableScan(shop.employee AS e)
```

The stored rows keep their plain names; only the rows of the plan carry the relation.
