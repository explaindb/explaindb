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
  `TableSchema`), [`system/catalog/records.py`](../../../system/catalog/records.py) (reading catalog records back)
  and [`system/stores/keys.py`](../../../system/stores/keys.py) (the ids of rows and the prefixes of tables).
- **Tests:** [`system/tests/catalog/`](../../../system/tests/catalog) — every value a type accepts or refuses, every
  malformed schema, row and record.
- **Design records:** [`docs/changes/catalog-schema/DECISION.md`](../../changes/catalog-schema/DECISION.md) and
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
order's object. A schema does not check whether the target table exists; that needs the catalog in the store.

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

Today the store itself does not yet check rows against their schema: it accepts any object under any id.
