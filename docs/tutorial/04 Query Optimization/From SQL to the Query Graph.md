# From SQL to the Query Graph

The optimizer does not work on SQL text but on a **query graph**: one node per relation with its filters, one edge per
pair of relations joined by equalities, and join predicates for any other condition between two relations (see
[Join Graphs & Problems](<Join Graphs & Problems.md#two-ways-to-build-a-graph>)). Before a query can be optimized, its text has
to become such a graph. For a **select-project-join query**

```sql
SELECT outputs FROM t1 a, t2 b, … WHERE condition
```

this takes four steps:

1. **Parse** the text into a tree and resolve every column to the relation it belongs to (`name` → `n.name`).
2. **Split** the condition into its **conjuncts**, the parts joined by `AND`. Each conjunct can be checked on its own,
   so each can go to its own place in the graph.
3. **Normalize** each conjunct into the few predicates the expression trees know: `x BETWEEN 1 AND 5` becomes two
   conjuncts `x >= 1` and `x <= 5`, `x IN (1, 2)` becomes `x = 1 OR x = 2`, `x LIKE 'A%'` becomes the predicate
   `Like` and `x NOT LIKE 'A%'` its negation, and arithmetic on constants is computed once (`2 + 3` becomes `5`).
   Arithmetic over columns (`o.total * 2`) becomes an expression tree that the plan computes for every row.
4. **Sort** each conjunct by the relations it reads: one relation — a filter of that node; two relations and an
   equality of two columns — a column pair of the edge between them; two relations otherwise (also an equality with
   arithmetic, such as `c.id + 1 = o.customer_id`) — a join predicate.

The **outputs** of the `SELECT` list are columns, constants or arithmetic over them, e.g. `o.total * 2 AS doubled`.
An output without a name shows DuckDB's name for it in the result, e.g. `(o.total * 2)` or `sum(l_quantity)` (TPC-H
Q18): DuckDB writes the expression with lower-case function names, `count_star()` for `count(*)`, every `+ - * /` in
parentheses and every column as written, in double quotes if it is a keyword such as `name`. Inside the graph, such an
output gets an internal name, e.g. `_col_5`, that no clause of the query can read, just as no clause can read DuckDB's
name. Only for columns, constants, arithmetic, `||` and aggregates is DuckDB's name derived; any other output without a
name (e.g. a `CASE`, a string function, a date or a number with an exponent such as `1e2`) needs a name with `AS`.

The SQL-92 **string functions** compute on strings as DuckDB does, counting code points (a character with a
combining accent counts twice): `substring(s FROM 2 FOR 3)` (also `substring(s, 2, 3)` and `substr`; a negative start
counts from the end), `trim([LEADING | TRAILING | BOTH] [chars] FROM s)` (also `ltrim`, `rtrim`), `upper(s)`,
`lower(s)`, `position(x IN s)` (0 if `x` does not occur), `char_length(s)` (also `character_length`, `length`,
`len`) and `s || t`. They may stand wherever a value may: in the outputs, in `WHERE` as a filter or a join
predicate, in `HAVING`, in a `CASE` and inside an aggregate; over constants they are computed once. With a NULL
argument they give NULL. `LIKE` takes any strings on both sides, e.g. `upper(c.name) LIKE n.prefix || '%'`, and an
escape character: in `c.name LIKE '100!%' ESCAPE '!'` the `!%` matches a `%` only. Where DuckDB 1.1.3 differs: it
lacks `char_length` and `character_length`, which SQL-92 names and ExplainDB accepts; `ESCAPE '%'` and a constant
pattern that ends with its escape are refused, as DuckDB's result there depends on the rows; `||` with a number or a
date (which DuckDB casts to a string) is refused. See
[`docs/changes/sql-string-functions/DECISION.md`](../../changes/sql-string-functions/DECISION.md).

A **`CASE`** chooses a value per row: `CASE WHEN p1 THEN v1 WHEN p2 THEN v2 ELSE d END` gives the value of the first
true condition, else `d`, or NULL (`None`) without `ELSE`; `CASE x WHEN 1 THEN …` tests `x = 1`. It may stand
wherever a value may, also inside an aggregate, as in TPC-H Q14's
`sum(CASE WHEN p_type LIKE 'PROMO%' THEN l_extendedprice * (1 - l_discount) ELSE 0 END)`. As in DuckDB, all values
of a `CASE` get one type: next to a `DECIMAL` with scale 4 the `0` becomes `0.0000`, next to a `DOUBLE` a `DOUBLE`.
A column of another type gets a zero of the common type added (`o.id + 0.00`), which computes the same.

A query may **group** its rows: `GROUP BY` lists the **group keys**, columns whose equal values form a group, and the
outputs may hold the **aggregates** `count(*)`, `count`, `sum`, `avg`, `min` and `max` over a column, a constant or
arithmetic, also inside arithmetic, e.g. `sum(o.total) / count(*) AS mean`, and each of them over the **DISTINCT**
values of its argument, e.g. `count(DISTINCT x)`, which counts the different values of `x`, or `sum(DISTINCT x)`.
`HAVING` is a condition per group; it is split into conjuncts as `WHERE` is. The graph keeps the group keys and the
conjuncts of `HAVING` and lists the aggregates of the query, each once. As in DuckDB, every column of an output or of
`HAVING` that is not inside an aggregate must be a group key, and an aggregate may stand neither in `WHERE` nor inside
another aggregate. In `HAVING`, a name that is both a column and an output name is the column; inside an aggregate, an
output name is no column at all. `HAVING` without `GROUP BY` and aggregates does not group: it filters the rows, whose
outputs then can only be constants. Without `GROUP BY`, `sum`, `avg`, `min` and `max` over no row are NULL (`None`):
arithmetic over them is `None`, and a comparison with them is UNKNOWN (see **NULL** below).

**NULL** is the value that is missing: the literal `NULL`, a column of the table an outer join pads, a `CASE` without
a true condition, an aggregate over no row, a scalar subquery without a row. It may stand wherever a value may and fits
every type; in a `CASE` only the other results decide the type. Arithmetic over NULL is NULL (`o.id + NULL`), and a
comparison with NULL is neither true nor false but **UNKNOWN**, even `NULL = NULL`. So conditions have three values,
as in SQL-92 and DuckDB: `NOT` of UNKNOWN is UNKNOWN, `FALSE AND UNKNOWN` is FALSE, `TRUE OR UNKNOWN` is TRUE, the
other `AND` and `OR` with an UNKNOWN part are UNKNOWN. `WHERE`, `HAVING`, `ON` and a `CASE` condition act only on
TRUE. Hence `x NOT IN (1, NULL)`, which is `NOT (x = 1 OR x = NULL)`, keeps no row at all. To test for NULL, write
`x IS NULL` or `x IS NOT NULL`, which are always TRUE or FALSE. A condition is no value here: `SELECT x IS NULL AS b`
(a BOOLEAN in DuckDB), `IS TRUE`, `IS FALSE` and `NULL` as a whole condition are refused; write a `CASE`.

`COALESCE(v1, v2, …)` (or `IFNULL(a, b)`) is the first argument that is not NULL, and `NULLIF(a, b)` is NULL where
`a = b`, else `a`. As SQL-92 defines them, both become a `CASE`: `CASE WHEN v1 IS NOT NULL THEN v1 … ELSE vn END` and
`CASE WHEN a = b THEN NULL ELSE a END`. So `COALESCE` has the common type of its arguments (`COALESCE(o.id, 1.5)` is a
`DECIMAL` with scale 1) and `NULLIF` the type of `a`, as in DuckDB. `a IS NOT DISTINCT FROM b` (SQL:1999) is equality
where NULL equals NULL: `(a IS NULL AND b IS NULL) OR (a IS NOT NULL AND b IS NOT NULL AND a = b)`, never UNKNOWN;
`IS DISTINCT FROM` is its `NOT`. Typical uses: `COALESCE(sum(o.total), 0)` over no row, `COALESCE(o.total, 0)` over the
padded rows of a LEFT JOIN, `x / NULLIF(y, 0)`.

| `p`     | `q`     | `NOT p` | `p AND q` | `p OR q` |
|---------|---------|---------|-----------|----------|
| TRUE    | UNKNOWN | FALSE   | UNKNOWN   | TRUE     |
| FALSE   | UNKNOWN | TRUE    | FALSE     | UNKNOWN  |
| UNKNOWN | UNKNOWN | UNKNOWN | UNKNOWN   | UNKNOWN  |

`ORDER BY` sorts by **outputs**, ascending (`ASC`) or descending (`DESC`): an output is named by its number
(`ORDER BY 2`), its name (`ORDER BY revenue`) or an expression equal to its value (`ORDER BY sum(o.total)` for the
output `sum(o.total) AS revenue`). As in DuckDB, a name of an output wins over a column of that name. `LIMIT n` keeps
the first `n` rows; `n` is an integer of 0 or more. As in DuckDB, NULL (`None`) comes last, ascending and
descending. The graph keeps the sort keys, by output name, and the limit. Sorting by a value that is no output,
`NULLS FIRST`, `OFFSET` and a limit that is no integer are refused.

`SELECT DISTINCT` keeps each different row of the outputs once; NULL counts as one value, as in DuckDB, so the NULLs
of an outer join give one row. The graph is that of the query without `DISTINCT`, with its outputs headed
`outputs (distinct):`, and the plan groups the rows by all outputs: `DISTINCT` is a `GROUP BY` over every output,
without aggregates. It applies after the grouping of the query, so `SELECT DISTINCT count(*) … GROUP BY …` keeps
each different count once, and before `ORDER BY` and `LIMIT`. A derived table, a `WITH` query and a scalar subquery may
use `DISTINCT`, too; in `IN` and `EXISTS` subqueries it changes no row. `DISTINCT ON (…)` is refused.

A table in `FROM` may be a **derived table**, a query in parentheses with a name: `FROM (SELECT …) AS shipping`. The
inner query becomes a query graph of its own, and the derived table one node of the outer graph whose columns are the
outputs of the inner query, in order; **column aliases** such as `AS t(a, b)` rename the first of them, as in DuckDB,
and also name a computed output without a name of its own, e.g. `count(*)` in `(SELECT c.id, count(*) …) AS t(a, b)`.
The outer query reads these columns like those of a table: `shipping.volume`, `volume` without the name, `*` and
`shipping.*`; conditions on them become filters, edges and join predicates as for a table. Relation names are unique
in the whole query, so in `FROM (SELECT t.id FROM nation t) t` the outer `t` keeps its name and the inner one becomes
`t_1`. Only a derived table that reads nothing but its own `FROM` is translated: DuckDB lets it read the tables
before it in the outer `FROM` (a **correlated** derived table, as with `LATERAL`), which is refused. `extract(year
FROM date)` gives the year of a date as an integer, DuckDB's `BIGINT`.

`WITH revenue AS (SELECT …) SELECT … FROM supplier, revenue …` names a query, a **common table expression**, at the
start of the query. Each reference to `revenue`, in `FROM`, in a subquery or in another common table expression, is
translated as the derived table `(SELECT …) AS revenue`, so a query that reads it twice (Q15, in `FROM` and in a
scalar subquery) computes it twice. DuckDB, too, binds the query where it is read, and both give the same rows. As in
DuckDB, the name hides a table of that name unless the namespace is written (`shop.orders`), column aliases
`WITH r(a, b) AS …` rename the first columns, a common table expression may read the others of its `WITH`, and one
that is never read is not translated. `WITH RECURSIVE` and a `WITH` inside a subquery are refused.

The **set operations** `UNION`, `EXCEPT` and `INTERSECT` combine the rows of two queries with the same number of
columns; without `ALL` (or with `DISTINCT`) each different row comes out once, with `ALL` a row that the left side
has `l` times and the right side `r` times comes out `l + r`, `max(0, l - r)` or `min(l, r)` times. As in DuckDB,
`INTERSECT` binds tighter than `UNION` and `EXCEPT`, which go from left to right, and parentheses group; NULL equals
NULL. A set operation is the query of a derived table: in `FROM` and in `WITH` it already is one, and a statement that
is a set operation becomes `SELECT * FROM (…) AS unnamed_subquery`, as does one in `x IN (…)` or in a scalar
subquery. Its graph shows the operator and its numbered sides below `subquery:`. The first `SELECT` names the columns.
Each set operation gives a column the common number type of its two sides, e.g. a DECIMAL(15,2) for an INTEGER and a
DECIMAL(15,2), and converts the other side by adding a zero of that type, shown as `(converted: column 1 + 0.00)`.
`ORDER BY` and `LIMIT` after the last `SELECT` sort and limit the whole result; `ORDER BY` reads a column by its
number or by the name that the first `SELECT` gives it. Sides with different numbers of columns, a number next to a
date and `UNION CORRESPONDING` are a `ValueError`, as in DuckDB.

A **scalar subquery** is a query in parentheses that gives one value, e.g.
`o.total > (SELECT avg(x.total) FROM orders x)`. If it reads no column of the outer query (it is **uncorrelated**),
its value is the same for every row, so it runs once, before the outer query. It gets a query graph of its own, and
the outer graph holds its value as `(subquery 1)`, numbered in the order of the text; its graph is shown below the
outer one. When the outer query runs, the subquery runs first and its value becomes a constant
(see [From the Query Graph to a Plan](<From the Query Graph to a Plan.md>)). As in DuckDB, a subquery gives one
column; one without a row gives NULL, and one with more than one row is an error when it runs. Subqueries stand in
`WHERE`, `HAVING` and the `SELECT` list, also of a derived table, whose graph then holds them, numbered there; they
run before the query, too (TPC-H Q22). One that reads a table around the derived table makes it `LATERAL`, which is
refused. A **correlated** subquery, which reads a column of the outer query, is unnested in `WHERE` and in the
`SELECT` list (see below) and refused elsewhere.

`a [INNER] JOIN r ON condition` is `a, r` with the condition in `WHERE`: both have the same graph, so the same plans
and rows. Its `ON` may read `r` and every table before it, also one before a comma, as in DuckDB. `a CROSS JOIN r` is
`a, r`. Unlike a comma, an inner join belongs to the `FROM` item of the table before it, so the `ON` of a later
`LEFT JOIN` may read both tables. Refused are `USING` and `NATURAL` (DuckDB merges their columns in `SELECT *`), joins
in parentheses, an inner `ON` that reads a nullable table of an earlier outer join (DuckDB applies it after that join,
as it does `WHERE`), and a `SEMI JOIN` or `ANTI JOIN` directly after an inner join.

`a LEFT [OUTER] JOIN r ON condition` keeps every row of the left side, also one without a partner in `r`: that row
gets **NULL** (`None`) for every column of `r`. The graph shows the equalities of the `ON` condition as an **outer
edge**, marked `(left outer)`, and `r` as a **nullable relation**. A conjunct of `ON` that reads only `r` filters `r`
**before** the join, as in DuckDB: `ON c.id = o.customer_id AND o.total > 1` keeps a customer whose orders are all
cheaper, with NULL, while `WHERE o.total > 1` would drop it. So such a conjunct is a filter of the node of `r`. The
`ON` condition may read only `r` and the tables before it up to the last comma, and it needs an equality of a column of
`r` and a column of the left side. NULL then flows on: `count(o.id)` does not count it (`count(*)` does), `sum`,
`avg`, `min` and `max` skip it and are NULL over NULL only, arithmetic over NULL is NULL, a comparison with NULL keeps
no row, NULL forms a group of its own, and `ORDER BY` puts it last in both directions. Refused is a conjunct of `ON`
that does not read `r` or compares the two sides other than by an equality of two columns.

A `WHERE` conjunct that reads a nullable relation sees the rows **after** the joins, where its columns may be NULL. The
graph keeps it as a **post-join filter**, shown under `after the joins:`, which may read any number of tables. So the
customers without an order are

```sql
SELECT c.id FROM customer c LEFT JOIN orders o ON c.id = o.customer_id WHERE o.id IS NULL
```

the *anti-join idiom*, which gives the rows of `NOT EXISTS`. A post-join filter joins no tables: if it alone would
link a table to the others (`FROM c LEFT JOIN o ON …, nation n WHERE n.id = o.id`), the query is refused.

`a RIGHT [OUTER] JOIN r ON condition` is `r LEFT JOIN a ON condition` with the tables swapped: it keeps every row of
`r`, and `a` is the nullable relation. The graph shows the outer edge from `r` to `a`, `r - a (left outer)`, though
`a` comes first in `FROM`; a conjunct of `ON` over `a` only filters `a`, a `WHERE` conjunct over `r` filters `r`, and
one over `a` is a post-join filter. The
columns of `SELECT *` keep the order of `FROM`, as in DuckDB. `a FULL [OUTER] JOIN r ON condition` keeps the rows of
both tables, each without a partner with NULL for the columns of the other; the graph shows a **full outer edge**
`a - r (full outer)`, and both tables are nullable. Its `ON` holds only equalities of a column of each side: a
conjunct over one side, e.g. `r.v > 2`, does not filter `r` in DuckDB, as the rows of `r` it does not hold are kept
without a partner. A `RIGHT` or `FULL JOIN` must follow the first table of its `FROM` item; after another join its left
side would be the result of several tables.

A table in `FROM` may be followed by `SEMI JOIN` and `ANTI JOIN`, as in DuckDB:

```sql
SELECT c.name FROM customer c SEMI JOIN orders o ON c.id = o.customer_id AND o.total > 5
```

keeps every customer that has at least one order of more than 5, each once, and `ANTI JOIN` keeps those that have
none. Only the columns of the table on the left are seen outside the `ON`: `SELECT *` gives the columns of `c`, and
`o.total` in `SELECT` or `WHERE` is an error. The table on the left is the one directly before the join in its `FROM`
item (a comma binds less tightly than a join), and the `ON` sees only these two tables. The `ON` is split and
normalized like `WHERE`; a conjunct that reads only the joined table becomes a filter of its node (`o.total > 5`), an
equality of a column of each table a column pair of a **semi edge** `c ⋉ o` or an **anti edge** `c ▷ o`, and any other
conjunct a **residual** of the edge (`o.id <> c.nation_id`, also `c.id > 1`): a row of `c` matches a row of `o` if the
pairs are equal and every residual is true. A conjunct over `c` alone is no filter of `c`: in an `ANTI JOIN`, it keeps
every row of `c` for which it is false. The joined table `o` is a node that nothing else in the graph may read. The
`ON` needs at least one equality of a column of each table, the key of the hash join that runs it.

A conjunct `x IN (SELECT y FROM t WHERE …)` of `WHERE` becomes the same edge: the subquery's table `t` is a joined
table, its `WHERE` gives the filters of `t`, and `x = y` the column pair of a semi edge from the table of `x`;
`x NOT IN (…)` gives an anti edge. So

```sql
SELECT c.name FROM customer c WHERE c.id NOT IN (SELECT o.customer_id FROM orders o WHERE o.total > 5)
```

has the same graph as `customer c ANTI JOIN orders o ON c.id = o.customer_id AND o.total > 5`. The names of the
subquery are looked up in its own table first, as in DuckDB. This holds only as long as no column can be `NULL`: in
SQL, `x NOT IN (…)` is never true once the subquery returns a `NULL`, while the anti join would keep the row; the
tables of the catalog have no `NULL` yet. A subquery with `GROUP BY` or `HAVING`, as in TPC-H Q18, is read as a
derived table: `x IN (SELECT y FROM t GROUP BY y HAVING …)` becomes
`x IN (SELECT * FROM (SELECT y FROM t GROUP BY y HAVING …) AS unnamed_subquery)`, so the semi edge goes from the
table of `x` to the derived table `unnamed_subquery` (DuckDB's name for a derived table without one), and the plan
groups the rows of `t` before the semi join reads them. So is a subquery over several tables or with a computed
output, e.g. `x IN (SELECT max(o.id) FROM orders o GROUP BY o.customer_id)`; an output without a name is the column
`_col_0` of the derived table. The subquery may read a derived table of its own, also a query of `WITH`, e.g.
`x IN (SELECT t.k FROM (SELECT … GROUP BY …) AS t WHERE …)`; then the semi edge goes to `t`. A column of a derived
table that may be `NULL` (an aggregate without `GROUP BY`, a
`CASE` without `ELSE`, a column of the padded side of an outer join) is refused as the key of the semi or anti join.
A subquery that reads a column of the table of `x` (**correlated**), e.g.
`c.nation_id IN (SELECT o.id FROM orders o WHERE o.customer_id = c.id)`, puts its condition into the same `ON`: the
equality becomes a second column pair of the edge, any other condition over both tables a residual, as for `EXISTS`
below. A subquery that reads another table of the query, a correlated one that needs a derived table, or one with
`ORDER BY` or `LIMIT` is refused, as is an `IN` subquery under `OR`, in `SELECT` or in `HAVING`.

A correlated subquery with `EXISTS` is **unnested** into the same edges, the simple case of Neumann and Kemper,
"Unnesting Arbitrary Queries" (BTW 2015): a correlated subquery is a join that depends on each row of the query,
and if the correlation is an equality of columns and the subquery has no aggregate, that join is a semi join for
`EXISTS` and an anti join for `NOT EXISTS`. So

```sql
SELECT c.name FROM customer c
WHERE NOT EXISTS (SELECT * FROM orders o WHERE o.customer_id = c.id AND o.total > 5)
```

gives the anti edge `c ▷ o: c.id = o.customer_id` and the filter `o.total > 5` of `o`, as `c ANTI JOIN orders o ON
…` would. Inside the subquery, a name that its table has is that table's column, any other a column of the query. The
`EXISTS` must be a conjunct of `WHERE` (maybe with `NOT`), of the query or of a derived table, whose graph then gets
the edge; its subquery must read one table or derived table (also a query of `WITH`), and its condition must read
exactly one table of the query or of that derived table, with an equality of a column of each; the `SELECT` list of the
subquery is not read.

### Correlated scalar subqueries: the dependent join and its unnesting

A correlated scalar subquery runs, read literally, once for every row of the query. Take the customers who never
spent more than 5 on one order:

```sql
SELECT c.name FROM customer c
WHERE (SELECT max(o.total) FROM orders o WHERE o.customer_id = c.id) <= 5
```

For the row of customer 1, the subquery reads the orders of customer 1; for customer 2, those of customer 2. Neumann
and Kemper call this a **dependent join** `customer ⟕dep S(c)`: its right side `S` depends on the row `c` of its
left side, so no hash join can compute it — it is a nested loop that runs `S` for every row. **Unnesting** replaces
it by an ordinary join. Here the subquery reads the query only through the equality `o.customer_id = c.id`
(**simple unnesting**). So instead of running `S` for every customer, compute it once for every value of
`o.customer_id`, grouped by it, and join that table back on the equality:

```sql
SELECT c.name FROM customer c,
       (SELECT o.customer_id AS key_1, max(o.total) AS value_1 FROM orders o GROUP BY o.customer_id) AS unnested_1
WHERE (unnested_1.value_1) <= 5 AND unnested_1.key_1 = c.id
```

This is SQL without a correlated subquery, so the translation goes on as for any derived table: the graph has the
edge `c — unnested_1` and the filter on `value_1`. The grouped table holds a row for every customer with orders,
also those that the query does not need; Neumann and Kemper's general rule restricts it to the needed keys (the
domain `D` of the outer bindings), which is not implemented yet.

**The count bug.** Over no row, `max` is `NULL`, and `NULL <= 5` drops the row, exactly as the missing group of the
join does for a customer without orders. `count` is different: over no row it is 0, not `NULL`. In

```sql
SELECT c.name FROM customer c
WHERE (SELECT count(*) FROM orders o WHERE o.customer_id = c.id) = 0
```

the customers without orders are the answer, but they have no group. Early unnesting rules lost exactly these rows,
the **count bug**. So wherever a missing group must still give the subquery's value over no row — a `count`, or
the subquery under `OR`, `NOT`, `CASE`, `COALESCE` or `IS NULL` — the derived table is joined by a `LEFT JOIN`, and
each `count` is read through `COALESCE(…, 0)`:

```sql
SELECT c.name FROM customer c
     LEFT JOIN (SELECT o.customer_id AS key_1, count(*) AS value_1 FROM orders o GROUP BY o.customer_id) AS unnested_1
     ON unnested_1.key_1 = c.id
WHERE (COALESCE(unnested_1.value_1, 0)) = 0
```

The rewrite is done on the SQL text before the translation
([`system/query_optimization/unnesting.py`](../../../system/query_optimization/unnesting.py)), innermost subquery
first, so a subquery inside a subquery works, too. Unnested are scalar subqueries in `WHERE`, and in the `SELECT`
list of a query that does not group its rows, by a `LEFT JOIN` as every row stays, whose output computes
with the aggregates `count`, `sum`, `avg`, `min` and `max` and whose conjuncts that read the query are equalities of a
column of the subquery with a column of the query; a column of the query may also stand in the output outside the
aggregates, e.g. `count(*) + c.nation_id`. Any other correlated subquery is refused, with the reason: a correlation
like `o.customer_id < c.id` needs a cross product, a subquery without an aggregate may return several rows (an error
in SQL that only running it shows), and a correlated subquery in `HAVING` or in the `SELECT` list of a grouping query
is not unnested yet (the joined value would be no group key).
TPC-H Q2 and Q17 are unnested this way, and so is the scalar subquery inside the `IN` subquery of Q20: the derived
table joins the tables of the `IN` subquery, which is then read from a derived table of its own, as any `IN`
subquery over several tables; an `IN` subquery inside it that reads one table and outputs a column of it, as Q20's
`ps_partkey IN (SELECT p_partkey …)`, becomes a semi join inside that derived table.

The same idea unnests a correlated `EXISTS` or `IN` whose subquery reads several tables or groups, which the semi
edge cannot read directly. Its conjuncts that read the query are pulled above the body, and the body becomes a
derived table that gives the columns they read:

```sql
SELECT c.name FROM customer c
WHERE EXISTS (SELECT * FROM orders o, nation n WHERE o.id = n.id AND o.customer_id = c.id)
-- becomes
SELECT c.name FROM customer c
WHERE EXISTS (SELECT * FROM (SELECT o.customer_id AS col_1 FROM orders o, nation n WHERE o.id = n.id) AS unnested_1
              WHERE unnested_1.col_1 = c.id)
```

Above a join, the pulled conjunct filters the joined rows as before; above `GROUP BY` it may read only group keys,
so that it keeps or drops whole groups. A correlation on a column that is no group key, or a subquery that aggregates
all its rows (`IN (SELECT max(…) …)` without `GROUP BY`), would need the general unnesting with the domain `D` and is
refused.

One rewrite needs care: a conjunct hidden inside an `OR`. In `(A AND B) OR (A AND C)` the condition `A` must hold in
every branch, so the whole is `A AND (B OR C)`. Pulling `A` out matters when `A` is a join condition such as
`c.id = o.customer_id`: inside the `OR` it is just part of a join predicate, outside it is a join edge, which the
enumeration algorithms can use.

## In this repo

- **Implementation:**
  [`system/query_optimization/sql_to_query_graph.py`](../../../system/query_optimization/sql_to_query_graph.py)
  (`sql_to_query_graph` and `UnsupportedSQLError`). The SQL parser [sqlglot](https://github.com/tobymao/sqlglot)
  parses the text, lower-cases the names as DuckDB does and resolves the columns; the translation into the graph is
  written out in the module.
- **Tests:**
  [`system/tests/query_optimization/test_sql_to_query_graph.py`](../../../system/tests/query_optimization/test_sql_to_query_graph.py).
- **Design decisions:** [`docs/changes/sql-query-graph/DECISION.md`](../../changes/sql-query-graph/DECISION.md),
  for GROUP BY and aggregates
  [`docs/changes/sql-group-by-aggregates/DECISION.md`](../../changes/sql-group-by-aggregates/DECISION.md), for
  ORDER BY and LIMIT [`docs/changes/sql-order-by-limit/DECISION.md`](../../changes/sql-order-by-limit/DECISION.md),
  for CASE [`docs/changes/sql-case-when/DECISION.md`](../../changes/sql-case-when/DECISION.md), for derived tables
  [`docs/changes/sql-derived-tables/DECISION.md`](../../changes/sql-derived-tables/DECISION.md), for scalar
  subqueries [`docs/changes/sql-scalar-subquery/DECISION.md`](../../changes/sql-scalar-subquery/DECISION.md), for
  correlated subqueries
  [`docs/changes/sql-correlated-subqueries/DECISION.md`](../../changes/sql-correlated-subqueries/DECISION.md), for
  LEFT JOIN [`docs/changes/sql-left-outer-join/DECISION.md`](../../changes/sql-left-outer-join/DECISION.md), for
  RIGHT and FULL JOIN
  [`docs/changes/sql-right-full-outer-join/DECISION.md`](../../changes/sql-right-full-outer-join/DECISION.md), for
  SEMI JOIN and ANTI JOIN
  [`docs/changes/sql-semi-anti-join/DECISION.md`](../../changes/sql-semi-anti-join/DECISION.md), for IN subqueries
  and `count(DISTINCT x)` [`docs/changes/sql-in-subquery/DECISION.md`](../../changes/sql-in-subquery/DECISION.md), for
  `SELECT DISTINCT` and `sum(DISTINCT x)`
  [`docs/changes/sql-distinct/DECISION.md`](../../changes/sql-distinct/DECISION.md), for
  IN subqueries with GROUP BY and HAVING
  [`docs/changes/sql-in-subquery-grouped/DECISION.md`](../../changes/sql-in-subquery-grouped/DECISION.md), for
  IN subqueries with a computed output or several tables
  [`docs/changes/sql-in-subquery-grouped-general/DECISION.md`](../../changes/sql-in-subquery-grouped-general/DECISION.md),
  for EXISTS [`docs/changes/sql-exists-unnesting/DECISION.md`](../../changes/sql-exists-unnesting/DECISION.md), for
  derived tables inside IN and EXISTS subqueries
  [`docs/changes/sql-subqueries-over-derived-tables/DECISION.md`](../../changes/sql-subqueries-over-derived-tables/DECISION.md),
  for correlated EXISTS and IN subqueries over several tables
  [`docs/changes/sql-correlated-exists-in-derived/DECISION.md`](../../changes/sql-correlated-exists-in-derived/DECISION.md),
  for subqueries inside IN subqueries
  [`docs/changes/sql-subqueries-inside-in-subqueries/DECISION.md`](../../changes/sql-subqueries-inside-in-subqueries/DECISION.md),
  for EXISTS in derived tables
  [`docs/changes/sql-exists-in-derived-tables/DECISION.md`](../../changes/sql-exists-in-derived-tables/DECISION.md),
  for scalar subqueries in derived tables
  [`docs/changes/sql-subqueries-inside-derived-tables/DECISION.md`](../../changes/sql-subqueries-inside-derived-tables/DECISION.md),
  for correlated subqueries in the SELECT list
  [`docs/changes/sql-correlated-subqueries-in-select/DECISION.md`](../../changes/sql-correlated-subqueries-in-select/DECISION.md),
  for
  WITH [`docs/changes/sql-with/DECISION.md`](../../changes/sql-with/DECISION.md), for LIKE
  [`docs/changes/sql-like/DECISION.md`](../../changes/sql-like/DECISION.md), for arithmetic in the outputs
  [`docs/changes/sql-computed-outputs/DECISION.md`](../../changes/sql-computed-outputs/DECISION.md), for the names of
  outputs without a name
  [`docs/changes/sql-unnamed-output-names/DECISION.md`](../../changes/sql-unnamed-output-names/DECISION.md) and
  [`docs/changes/sql-toplevel-output-names/DECISION.md`](../../changes/sql-toplevel-output-names/DECISION.md), for
  NULL, `IS [NOT] NULL` and three-valued logic
  [`docs/changes/sql-null-predicates/DECISION.md`](../../changes/sql-null-predicates/DECISION.md), for inner joins
  [`docs/changes/sql-inner-join-on/DECISION.md`](../../changes/sql-inner-join-on/DECISION.md), for COALESCE and NULLIF
  [`docs/changes/sql-coalesce-nullif/DECISION.md`](../../changes/sql-coalesce-nullif/DECISION.md), for
  WHERE over nullable relations
  [`docs/changes/sql-post-join-filters/DECISION.md`](../../changes/sql-post-join-filters/DECISION.md), for set
  operations [`docs/changes/sql-set-operations/DECISION.md`](../../changes/sql-set-operations/DECISION.md), for the
  SQL shell [`docs/changes/sql-shell/DECISION.md`](../../changes/sql-shell/DECISION.md).

`sql_to_query_graph(sql, store, TA_id, namespace)` looks the tables up in the catalog in the caller's transaction, so
a table created in that transaction is visible, one of another uncommitted transaction is not. `namespace` is used for
tables written without one (`orders` means `shop.orders` with `namespace="shop"`).

What cannot be translated yet is refused **before** any table is looked up, with an `UnsupportedSQLError` whose
`construct` names the reason: explicit joins other than `[INNER] JOIN … ON`, `CROSS JOIN`, `LEFT`, `RIGHT` or
`FULL JOIN … ON`, `SEMI JOIN … ON`, `ANTI JOIN … ON` (`USING`, `NATURAL`, `ASOF`, …), joins in parentheses or
nested (`a JOIN b JOIN c ON … ON …`), a
`SEMI JOIN` or `ANTI JOIN` after another join of its `FROM` item, `GROUP BY ALL`, `ROLLUP`
and the like, window functions, `ORDER BY ALL`, `NULLS FIRST`,
`ORDER BY +1` (a constant in DuckDB, which does not sort), `OFFSET`, `LIMIT` that is no integer, `DISTINCT ON`,
`WITH RECURSIVE`, `WITH` inside a subquery, `UNION BY NAME`, a set operation inside `EXISTS`, `ORDER BY`, `LIMIT` or
`OFFSET` inside a set operation or of one inside a derived table, an `ORDER BY` after a set operation that is no
number and no name of the first `SELECT`, a string next to a number or date in a column of a set operation (DuckDB
casts both to VARCHAR), a column of a set operation that is always NULL on one side,
`LATERAL`, subqueries other than derived tables, scalar subqueries, `x [NOT] IN (SELECT …)` as a conjunct of `WHERE`
(also under `OR`, after `ANY` or `ALL`) and `EXISTS`, the forms of such an `IN` that are not translated, `EXISTS`
outside a conjunct of the `WHERE` of the query or of a derived table and with a subquery of several tables, grouping,
order or limit, a derived table without a name or with `ORDER BY` or `LIMIT`, a scalar subquery in `GROUP BY`, `ORDER
BY` or `LIMIT`, inside an aggregate, or with an `ORDER BY` or `LIMIT` of its own, `ILIKE`, `IS TRUE`,
`IS FALSE`, `NULL` as a condition, a condition as a value, `+`, `-` or `*` of a DECIMAL and NULL and a column of a
derived table
that is always NULL (both of DuckDB's type NULL), date arithmetic with a `CASE` of NULLs only, functions other than
`CASE`, `COALESCE`, `IFNULL`, `NULLIF`, the aggregates, `extract` of the year and the string functions, computed outputs
without a name other than columns, constants, arithmetic and aggregates (or with a unary plus or a number such as `.5`,
which DuckDB shows in its name), and computed outputs without a name inside a derived table unless a column alias names
them. A correlated derived table, a correlated subquery that is not unnested, a join of a computed number of a derived
table (which may be a
`float`) with a DECIMAL, a join on a column of a derived table that may be NULL (e.g. a column of the right table of a
LEFT JOIN inside it), an expression as a group key (`GROUP BY n.id + 1`), an `ORDER BY` value that is no output (`SELECT
o.id … ORDER BY o.total`) and a string literal next to a number or date in a `CASE` (DuckDB casts it) are refused after
the tables are looked up, and so is an `ON` of a `SEMI JOIN` or `ANTI JOIN` without an equality of a column of each
table. A correlated `IN` subquery that reads another table of the query, a subquery table with an alias of the query,
an output name left of `IN` that stands
for an expression, and an `EXISTS` whose condition reads no table of the query or several, has no such equality, or
whose subquery has an aggregate in its `SELECT` list are refused after the lookup, too. The checks run in a fixed order,
so a query is always refused for the same reason. A `LIKE` with constants on both sides or `NULL` on a side, `ESCAPE
NULL` or `ESCAPE '%'`, `NULL` as an argument of a string function, `||` over a number or a date and a string literal as
the start of a substring are refused only after the tables are looked up, as the translation reads them itself. Invalid
SQL is a `ValueError`: an unknown table or column, an ambiguous column, a repeated alias, arithmetic on a string or a
date (`n.name + 1`, `sum(n.name)`), a number or date where a string function needs a string (`upper(o.id)`), a start of
a substring that is no integer of at most a BIGINT, an escape of more than one byte, a call of `locate` or `charindex`,
a column that is neither a group key nor inside an aggregate, an `ORDER BY` number out of range, a `LIMIT` that DuckDB
rejects (`-1`, `'abc'`, `o.id`), a comparison of values that cannot be compared, or a `CASE` whose values DuckDB does
not mix (a VARCHAR column and a number). A date has to be written as a date (with `store` and `t` of "Try it" below):

```python
sql_to_query_graph("SELECT o.id FROM orders o WHERE o.order_date < '2024-03-15'", store, t, "shop")
# ValueError: o.order_date is a DATE, the literal '2024-03-15' is a string: write DATE '2024-03-15'
```

Arithmetic on constants is computed with **DuckDB's types**, so that a computed constant equals what DuckDB computes
for the same text: `+ - *` of integers give an integer, with a number like `1.5` an exact `Decimal`; `/` and a number
with an exponent such as `1e2` give a `float`, as DuckDB's `DOUBLE`. So `10 / 3 * 3` is `10.0`, not `9.99…9`.
A `Decimal` result that needs more than 38 digits, also after the point, is refused, as DuckDB fails on it rather
than rounding. A `float` compared with a DECIMAL column or constant stays a `float`: DuckDB compares the two as
`DOUBLE`, and so does the comparison, which converts the `Decimal` to `float` first; `0.10 = 1 / 10` holds, which an
exact comparison of `0.10` with the `float` `0.1` would miss.
Arithmetic over columns computes with the same types when the plan runs: `o.total * 2` of a DECIMAL(15,2) column is a
`Decimal` with two digits after the point, `o.total * o.total` one with four. Date arithmetic
(`DATE '2024-01-01' + 1`, `o.order_date + 1`) is refused.

## The idea in one picture

Three queries derived from TPC-H show the graphs the translation builds. TPC-H's query texts are not part of this
repository; the tests fetch them from DuckDB at run time and keep their select-project-join part: they drop
`GROUP BY`, `ORDER BY`, `LIMIT` and conditions with `EXISTS`, take the query of a derived table (Q7, Q8, Q9) instead
of the outer query; of the `SELECT` list they keep columns and arithmetic over columns, and an aggregate such as
`sum(a * b) AS revenue` becomes `a * b AS revenue`. The output below is
printed by `print(graph)` on these parts, with one change made afterwards: every constant of the queries (names,
dates, numbers) is replaced by `<constant>`, as only the structure of the graphs is shown here.
Q1, Q3, Q4, Q5, Q6, Q7, Q8, Q9, Q10, Q11, Q12, Q13, Q14, Q15, Q16, Q18, Q19 and Q21 translate as they are, with their
grouping, `ORDER BY` and `LIMIT`; in Q4 and Q21, `EXISTS` and `NOT EXISTS` become semi and anti edges, in Q21 with the
residual `l2.l_suppkey <> l1.l_suppkey`; in Q15, both references to its common table expression become derived tables.
To see the constants, load TPC-H and run the tests' helpers yourself:

```python
from system.catalog.schema_checking_store import SchemaCheckingStore
from system.datasets.tpch import load_tpch
from system.query_optimization.sql_to_query_graph import sql_to_query_graph
from system.stores.IndexedMVCC import IndexedTransactionalKeyValueStore
from system.tests.query_optimization.test_sql_to_query_graph import spj_part, tpch_texts

store = SchemaCheckingStore(IndexedTransactionalKeyValueStore())
t = store.begin_transaction()
load_tpch(store, t)
print(sql_to_query_graph(spj_part(tpch_texts()[5]), store, t, "tpch"))
```

This workload is derived from the TPC-H Benchmark and is not comparable to published TPC-H Benchmark results, as this
implementation does not comply with all requirements of the TPC-H Benchmark.

**Q5, derived from TPC-H**, asks for the revenue of the suppliers of one region in one year. It joins six relations;
the conditions on the order date and the region's name become filters, the six equalities become six edges, which form
a cycle (customer – orders – lineitem – supplier – customer). The output `revenue` is computed from two columns of
lineitem:

```text
nodes:
  0 customer: tpch.customer AS customer
  1 orders: tpch.orders AS orders
    filter: orders.o_orderdate >= <constant>
    filter: orders.o_orderdate < <constant>
  2 lineitem: tpch.lineitem AS lineitem
  3 supplier: tpch.supplier AS supplier
  4 nation: tpch.nation AS nation
  5 region: tpch.region AS region
    filter: region.r_name = <constant>
edges:
  customer - orders: customer.c_custkey = orders.o_custkey
  orders - lineitem: orders.o_orderkey = lineitem.l_orderkey
  lineitem - supplier: lineitem.l_suppkey = supplier.s_suppkey
  customer - supplier: customer.c_nationkey = supplier.s_nationkey
  supplier - nation: supplier.s_nationkey = nation.n_nationkey
  nation - region: nation.n_regionkey = region.r_regionkey
join predicates:
  (none)
outputs:
  nation.n_name AS n_name
  lineitem.l_extendedprice * (<constant> - lineitem.l_discount) AS revenue
```

**Q7, derived from TPC-H**, asks for the goods shipped between two nations, in both directions, over two years. It
reads `nation` twice, as `n1` for the supplier's nation and `n2` for the customer's. The `BETWEEN` on the ship date
becomes two filters; the `OR` that names the two nations reads both `n1` and `n2` but has no common conjunct, so it
stays whole as a join predicate between them:

```text
nodes:
  0 supplier: tpch.supplier AS supplier
  1 lineitem: tpch.lineitem AS lineitem
    filter: lineitem.l_shipdate >= <constant>
    filter: lineitem.l_shipdate <= <constant>
  2 orders: tpch.orders AS orders
  3 customer: tpch.customer AS customer
  4 n1: tpch.nation AS n1
  5 n2: tpch.nation AS n2
edges:
  supplier - lineitem: supplier.s_suppkey = lineitem.l_suppkey
  lineitem - orders: lineitem.l_orderkey = orders.o_orderkey
  orders - customer: orders.o_custkey = customer.c_custkey
  supplier - n1: supplier.s_nationkey = n1.n_nationkey
  customer - n2: customer.c_nationkey = n2.n_nationkey
join predicates:
  n1 - n2: (n1.n_name = <constant> AND n2.n_name = <constant>) OR (n1.n_name = <constant> AND n2.n_name = <constant>)
outputs:
  n1.n_name AS supp_nation
  n2.n_name AS cust_nation
  lineitem.l_shipdate AS l_shipdate
  lineitem.l_extendedprice * (<constant> - lineitem.l_discount) AS volume
```

Without the join predicate, `n1` and `n2` would only be connected through the long path over supplier, lineitem,
orders and customer; with it, the graph also joins them directly.

The full text of Q7 is a query over this part: the part is a derived table named `shipping`, whose outputs compute
the year of the ship date with `extract(year FROM l_shipdate) AS l_year`, and the outer query sums `volume` per pair
of nations and year. Its graph has one node, the derived table, with the graph of the part below `subquery:`:

```text
nodes:
  0 shipping: (subquery) AS shipping(supp_nation, cust_nation, l_year, volume)
    subquery:
      nodes:
        0 supplier: tpch.supplier AS supplier
        …
      outputs:
        n1.n_name AS supp_nation
        n2.n_name AS cust_nation
        extract(year FROM lineitem.l_shipdate) AS l_year
        lineitem.l_extendedprice * (<constant> - lineitem.l_discount) AS volume
edges:
  (none)
join predicates:
  (none)
group by:
  shipping.supp_nation
  shipping.cust_nation
  shipping.l_year
outputs:
  shipping.supp_nation AS supp_nation
  shipping.cust_nation AS cust_nation
  shipping.l_year AS l_year
  sum(shipping.volume) AS revenue
order by:
  supp_nation ASC
  cust_nation ASC
  l_year ASC
```

**Q1, derived from TPC-H**, reports the prices of the shipped line items per return flag and line status. Its full
text reads one relation with one filter; the two group keys and the eight aggregates make up the outputs, some of them
sums of arithmetic over columns, and the rows are sorted by the two group keys:

```text
nodes:
  0 lineitem: tpch.lineitem AS lineitem
    filter: lineitem.l_shipdate <= <constant>
edges:
  (none)
join predicates:
  (none)
group by:
  lineitem.l_returnflag
  lineitem.l_linestatus
outputs:
  lineitem.l_returnflag AS l_returnflag
  lineitem.l_linestatus AS l_linestatus
  sum(lineitem.l_quantity) AS sum_qty
  sum(lineitem.l_extendedprice) AS sum_base_price
  sum(lineitem.l_extendedprice * (<constant> - lineitem.l_discount)) AS sum_disc_price
  sum((lineitem.l_extendedprice * (<constant> - lineitem.l_discount)) * (<constant> + lineitem.l_tax)) AS sum_charge
  avg(lineitem.l_quantity) AS avg_qty
  avg(lineitem.l_extendedprice) AS avg_price
  avg(lineitem.l_discount) AS avg_disc
  count(*) AS count_order
order by:
  l_returnflag ASC
  l_linestatus ASC
```

**Q13, derived from TPC-H**, counts the customers by their number of orders, also customers without any. Its
derived table `c_orders` counts the orders of every customer: `customer LEFT OUTER JOIN orders ON c_custkey =
o_custkey AND o_comment NOT LIKE <constant>`. The `NOT LIKE` reads only `orders`, so it filters the orders before the
join; a customer without a remaining order keeps one row with NULL, which `count(o_orderkey)` does not count. The
count has no name of its own; the column aliases `c_orders (c_custkey, c_count)` name it `c_count`, while inside the
subquery it keeps the name `_col_1` that sqlglot gives it. The outer query groups the customers by `c_count`:

```text
nodes:
  0 c_orders: (subquery) AS c_orders(c_custkey, c_count)
    subquery:
      nodes:
        0 customer: tpch.customer AS customer
        1 orders: tpch.orders AS orders
          filter: NOT (orders.o_comment LIKE <constant>)
      edges:
        customer - orders (left outer): customer.c_custkey = orders.o_custkey
      join predicates:
        (none)
      group by:
        customer.c_custkey
      outputs:
        customer.c_custkey AS c_custkey
        count(orders.o_orderkey) AS _col_1
edges:
  (none)
join predicates:
  (none)
group by:
  c_orders.c_count
outputs:
  c_orders.c_count AS c_count
  count(*) AS custdist
order by:
  custdist DESC
  c_count DESC
```

## Try it

Create the tables of a small shop in the catalog (no rows are needed) and translate a query of your own:

```python
from system.catalog import catalog
from system.catalog.schema import Column, PrimaryKey, TableSchema
from system.catalog.schema_checking_store import SchemaCheckingStore
from system.catalog.types import DATE, INT, VARCHAR, decimal
from system.query_optimization.sql_to_query_graph import sql_to_query_graph
from system.stores.IndexedMVCC import IndexedTransactionalKeyValueStore

store = SchemaCheckingStore(IndexedTransactionalKeyValueStore())
t = store.begin_transaction()
catalog.create_namespace(store, "shop", t)
for schema in (
    TableSchema("shop", "nation", (Column("id", INT), Column("name", VARCHAR)), PrimaryKey(("id",))),
    TableSchema(
        "shop", "customer",
        (Column("id", INT), Column("name", VARCHAR), Column("nation_id", INT)), PrimaryKey(("id",)),
    ),
    TableSchema(
        "shop", "orders",
        (Column("id", INT), Column("customer_id", INT), Column("order_date", DATE), Column("total", decimal(15, 2))),
        PrimaryKey(("id",)),
    ),
):
    catalog.create_table(store, schema, t)

graph = sql_to_query_graph(
    """SELECT c.name, o.total, o.total * 2 AS doubled
       FROM customer c, orders o, nation n
       WHERE c.id = o.customer_id AND c.nation_id = n.id
         AND n.name IN ('SPAIN', 'ITALY') AND o.total > 1000 / 8""",
    store, t, "shop",
)
print(graph)
```

```text
nodes:
  0 c: shop.customer AS c
  1 o: shop.orders AS o
    filter: o.total > 125.0
  2 n: shop.nation AS n
    filter: n.name = 'SPAIN' OR n.name = 'ITALY'
edges:
  c - o: c.id = o.customer_id
  c - n: c.nation_id = n.id
join predicates:
  (none)
outputs:
  c.name AS name
  o.total AS total
  o.total * 2 AS doubled
```

`1000 / 8` is the `float` `125.0`; compared with the DECIMAL column `o.total` it stays a `float`, as in DuckDB.

Then change the query: add `ILIKE`, a third relation to the `OR` or a window function such as `sum(o.total) OVER ()`,
and read the message that refuses it. Add the condition `o.total > (SELECT avg(x.total) FROM orders x)` and find
`subquery 1:` at the end of the text; write `x.customer_id = c.id` into the subquery, and it is unnested into the
derived table `unnested_1`; with `x.customer_id < c.id` it is refused as correlated.
Or group it: `SELECT n.name, count(*) AS orders, sum(o.total) AS revenue … GROUP BY n.name` shows the sections
`group by:` and the aggregates in the outputs; with `o.total` as a plain output it is refused, as `o.total` is no
group key.
In the tests, `EvaluationTest` checks that the filters, edges and join predicates of a graph select exactly the rows
that DuckDB selects with the original condition — a good place to try a rewrite of your own.

### Try it in the SQL shell

You can also type queries in the SQL shell. With `--shop` it loads the same three tables, `nation`, `customer` and
`orders`, with a few rows; with `--tpch 0.01` it loads TPC-H. A query prints its rows; `EXPLAIN` before a query prints
its graph as above and its plan as JSON instead:

```text
uv run python -m system.shell --shop
explaindb> SELECT c.name, o.total FROM customer c, orders o WHERE c.id = o.customer_id AND o.total > 5;
explaindb> EXPLAIN SELECT c.name, o.total FROM customer c, orders o WHERE c.id = o.customer_id AND o.total > 5;
```

```text
query graph:
  nodes:
    0 c: shop.customer AS c
    1 o: shop.orders AS o
      filter: o.total > 5
  edges:
    c - o: c.id = o.customer_id
  ...
plan:
{
  "format": "explaindb-plan",
  ...
```

The options of the shell and its dot commands, such as `.tables`, are listed in the repository's
[`README.md`](../../../README.md#sql-shell).

To run the graph, turn it into a plan: [From the Query Graph to a Plan](<From the Query Graph to a Plan.md>).
