# Code Generation

Interpreting an operator tree pays a price on **every tuple**: virtual calls between operators, branching
on operator type, boxed intermediate tuples. **Code generation** removes that overhead by *compiling* the
plan into straight-line code specialized to this exact query — nested loops with the predicates and the
join hash table inlined — which the language runtime then executes directly.

The same operators that can *interpret* a plan (push a tuple to the parent) can instead *emit* the code
that would do so, turning the operator tree into a single generated program. This is the core idea behind
modern compiling query engines (the "produce/consume" model).

## In this repo

- **Notebook:** [`CodeGen.ipynb`](../../../notebooks/CodeGen.ipynb) — builds an operator plan for a one-join
  query (`persons ⋈ books ON name = author WHERE price < 10`), interprets it, generates Python code for it
  and runs that code, then compares the running times of both; you can read the emitted program and
  compare it to the interpreted pipeline.
- **Implementation:** the `compile(...)`/emit methods on the operators in
  [`system/query_processing/operators.py`](../../../system/query_processing/operators.py); the predicates in
  [`system/query_processing/expressions.py`](../../../system/query_processing/expressions.py); `run_compiled_plan`,
  which compiles a plan over the tables of a store and runs the code, in
  [`system/query_processing/compiled.py`](../../../system/query_processing/compiled.py).
- **Tests:**
  [`system/tests/query_processing/test_run_compiled_plan.py`](../../../system/tests/query_processing/test_run_compiled_plan.py)
  — plans over table scans of a store give the rows of the interpreter compiled, in the snapshot of their transaction;
  [`system/tests/query_processing/test_code_gen.py`](../../../system/tests/query_processing/test_code_gen.py) —
  a differential test that asserts the interpreted and the compiled query return the same result;
  [`system/tests/query_processing/test_execution_modes.py`](../../../system/tests/query_processing/test_execution_modes.py)
  runs random plans interpreted, compiled and vectorized and checks that all of them return the same rows;
  [`system/tests/query_processing/test_expressions.py`](../../../system/tests/query_processing/test_expressions.py)
  checks that every predicate gives the same result interpreted and compiled.

## The idea in one picture

```
interpret:  tuple ─► op ─► op ─► op        virtual call per tuple, per operator
generate:   emit one specialized loop nest for this exact query:
                for tup in scan:
                    if pred(tup): ht[k] = …     ← predicates & join inlined,
                                                  straight-line, no per-tuple dispatch
```

## Reading the tables of a store

A `TableScan` reads the rows of a table in an open transaction of the store. Its code is a loop over the same call
the interpreter makes, `store.read_objects`, with the prefix of the table; with a relation name it first keys each
row by that name. For `SHJ(TableScan(store, "shop", "customer", t, relation="c"), TableScan(store, "shop",
"orders", t, relation="o"), "c.c_id", "o.o_c_id")` below a `Collect`:

```python
ht_1 = dict()
for _, tup in store.read_objects(TA_id, prefix='shop/customer/'):
    tup = {'c.' + name: value for name, value in tup.items()}
    ht_1.setdefault(arithmetic.key_value(tup['c.c_id']), list()).append(tup)
for _, tup in store.read_objects(TA_id, prefix='shop/orders/'):
    tup = {'o.' + name: value for name, value in tup.items()}
    probe_1 = tup
    for tup2 in ht_1.get(arithmetic.key_value(probe_1['o.o_c_id']), list()):
        tup = probe_1 | tup2
        result.append(tuple(tup.values()))
```

The code holds no rows and no store: `store` and `TA_id` are names the program finds bound when it runs.
`run_compiled_plan(plan, store, TA_id)` compiles the plan, binds the two names and runs the code, so the compiled
plan reads the rows the interpreter would read, in the snapshot of the same transaction. `run_simple_plan(...,
compiled=True)` runs the plan of a query graph this way, and so do the SQL shell's `.engine compiled` and the TPC-H
benchmark.

A filter's predicate is an **expression tree**, not a string of code: `Lt(Column("price"), 10)` stands for
`price < 10`, and `And`, `Or`, `Not`, `IsNull`, `Like` and the comparisons `Eq`, `Ne`, `Lt`, `Lte`, `Gt`, `Gte`
combine such nodes. Every node can do two things: `evaluate(tup)` computes its value for one tuple, which the
interpreter calls for every tuple, and `compile()` returns the Python source of the same computation, which the code
generator writes into the generated program:

```
Lt(Column("price"), 10)        evaluate({"price": 8})  →  True
                               compile()               →  arithmetic.compare('<', tup['price'], 10)
```

The generated code only ever contains the `repr` of a column name or of a constant whose type is checked (`int`,
`float`, `str`, `Decimal`, `date`), so the text of a predicate can never become code. A `Decimal` or `date` constant needs
an import in the generated program; the sink collects these lines from all filters and maps of the plan and writes
them once at the top. `columns()` tells which columns a predicate reads, which an optimizer needs to place it in a plan.

Arithmetic (`Add`, `Sub`, `Mul`, `Div`, `Neg`) compiles into calls of the module `arithmetic`, and the program gets the
line `from system.query_processing import arithmetic`:

```
Mul(Column("price"), Sub(1, Column("discount")))
    compile()  →  arithmetic.mul(tup['price'], arithmetic.sub(1, tup['discount']))
```

Python's operators would compute something else than DuckDB: a `Decimal` and a `float` cannot be mixed, `/` of two
`Decimal`s gives a `Decimal`, and Python's default decimal context rounds after 28 digits. Which of DuckDB's rules
applies depends on the types of the values, which a plan does not know; so the generated code calls the same functions
as the interpreter, which decide at run time. The generated program thus imports a module of this project, not only
modules of Python's standard library.

For the same reason every comparison compiles into a call of `arithmetic.compare`, as in the picture above: DuckDB
compares a `Decimal` with a `float` as a `float`, and a NaN, e.g. a `0.0 / 0.0` that a `Map` computed below the
filter, equals NaN and is larger than every other number, so `ratio > 2` keeps it. Python's `>` would drop it.

A `Map` computes new columns with such expressions. Its code first checks that no new name is already a column of
the tuple, then rebinds `tup` to a new dict, as `Project` does; the expressions still read the old `tup`. For
`Map(Scan("lineitem.pkl"), {"revenue": Mul(Column("l_extendedprice"), Column("l_discount"))})`:

```python
with open('lineitem.pkl', 'rb') as f:
    for tup in pickle.load(f):
        if not tup.keys().isdisjoint(('revenue',)):
            raise ValueError('a map cannot add columns that exist: ' + ', '.join(sorted(tup.keys() & ('revenue',))))
        tup = {**tup, 'revenue': arithmetic.mul(tup['l_extendedprice'], tup['l_discount'])}
```

`Like(Column("label"), "%xyz")` is SQL's `label LIKE '%xyz'`: `%` matches any sequence of characters, also an
empty one, and `_` exactly one character; `NOT LIKE` is `Not(Like(...))`. The constructor translates the pattern once
into a regular expression that must match the whole value, and the generated code calls `re.fullmatch` with it:

```
Like(Column("label"), "%xyz")   evaluate({"label": "big xyz"})  →  True
                                compile()           →  (tup['label'] is not None and
                                                        re.fullmatch('.*xyz', tup['label'], re.DOTALL) is not None)
```

Every other character of the pattern matches only itself: the match is case-sensitive, a `.` or `[` is no regex
syntax, and without an escape character `\` is an ordinary character, as in DuckDB without an `ESCAPE` clause.
`Like(Column("s"), "100!%", "!")` has the escape `!`, so `!%` matches a `%` only. A pattern that is no constant, e.g.
`Like(Column("s"), Column("p"))`, is translated per row: the generated code calls `strings.like(tup['s'], tup['p'],
'')` of the module `strings`, which keeps the translations of recent patterns.
In SQL, `NULL LIKE '%xyz'` is `NULL` (UNKNOWN), which keeps no row; here a `None` value or pattern makes it false, as
a comparison with `None` is. `NOT` of it must keep no row either, so every predicate also compiles a second test,
`compile_false()`, which is true only where the predicate is FALSE; `NOT` compiles the test of its part for FALSE:

```text
Not(Like(Column("label"), "%xyz"))   compile()  →  ((tup['label'] is not None and
                                                    re.fullmatch('.*xyz', tup['label'], re.DOTALL) is None))
Not(Lt(Column("a"), 1))              compile()  →  (arithmetic.compare('>=', tup['a'], 1))
```

UNKNOWN is the case where neither test is true; `AND` and `OR` combine both tests by Kleene's logic, with Python's
short-circuit `and` and `or`. For a pattern that is no constant, the test for FALSE calls `strings.not_like`, which is
false if the value or the pattern is `None`.

The string functions `Substring`, `Trim`, `LTrim`, `RTrim`, `Upper`, `Lower`, `CharLength`, `Position` and `Concat`
(SQL's `||`) work like arithmetic: interpreter and generated code call the same function of the module `strings`, e.g.
`Upper(Column("name"))` compiles to `strings.upper(tup['name'])`, so both compute alike, also for `None` (NULL),
which gives `None`.

A blocking operator ends one loop nest and starts the next. A sort emits a loop that appends every tuple to a
buffer, then sorts the buffer, then a new loop over the buffer that holds the code of the operators above it.
Every variable an operator owns in the generated code gets a number of its own (`ht_1`, `buffer_2`, …), so a
join over a join or a sort over a sort does not overwrite the variables of the other.

A grouping blocks, too. Its generated code keeps one dict per group in `groups_1`, under the values of the grouping
attributes, and names every intermediate value of an aggregate, so that the code reads like the aggregate it
computes. For `GroupBy(Scan("books.pkl"), ["author"], [count(*) AS n, avg(price) AS avg_price])`:

```python
groups_1 = dict()
with open('books.pkl', 'rb') as f:
    for tup in pickle.load(f):
        group_1 = groups_1.setdefault((arithmetic.key_value(tup['author']), ), {'n_count': 0, 'avg_price_value': None, 'avg_price_count': 0})
        group_1['n_count'] += 1
        if tup['price'] is not None:
            group_1['avg_price_count'] += 1
            group_1['avg_price_value'] = arithmetic.add_to_sum(group_1['avg_price_value'], tup['price'])
for key_1, group_1 in groups_1.items():
    tup = {'author': key_1[0], 'n': group_1['n_count'], 'avg_price': arithmetic.average(group_1['avg_price_value'], group_1['avg_price_count']) if group_1['avg_price_count'] else None}
```

`count(*)` counts every tuple, the other aggregates skip `None`, as in SQL; the second loop pushes one tuple per
group to the operators above. A sum or an average checks and adds every value, the first too, with `arithmetic.add_to_sum`,
and a sum is produced by `arithmetic.sum_result`, as the interpreter does, so the generated code imports the module
`arithmetic`.

## Try it

In `CodeGen.ipynb`, print the generated code for the join query and match each fragment to the operator
that emitted it; then run it and confirm the result equals the interpreted run.
