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
  [`system/query_processing/operators.py`](../../../system/query_processing/operators.py).
- **Tests:**
  [`system/tests/query_processing/test_code_gen.py`](../../../system/tests/query_processing/test_code_gen.py) —
  a differential test that asserts the interpreted and the compiled query return the same result.

## The idea in one picture

```
interpret:  tuple ─► op ─► op ─► op        virtual call per tuple, per operator
generate:   emit one specialized loop nest for this exact query:
                for tup in scan:
                    if pred(tup): ht[k] = …     ← predicates & join inlined,
                                                  straight-line, no per-tuple dispatch
```

A blocking operator ends one loop nest and starts the next. A sort emits a loop that appends every tuple to a
buffer, then sorts the buffer, then a new loop over the buffer that holds the code of the operators above it.
Every variable an operator owns in the generated code gets a number of its own (`ht_1`, `buffer_2`, …), so a
join over a join or a sort over a sort does not overwrite the variables of the other.

## Try it

In `CodeGen.ipynb`, print the generated code for the join query and match each fragment to the operator
that emitted it; then run it and confirm the result equals the interpreted run.
