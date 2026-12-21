# sql-shell-demo — The SQL shell in the README: sample tables and a recorded session
**Date:** 2026-12
**MR:** link TBD
---
## Context

The SQL shell (`system/shell.py`, MR `sql-shell`) is the quickest way to see what ExplainDB does, but the README
mentioned it only in a paragraph far down. A short film of a real session near the top shows it better. The film must
not show TPC-H rows: no TPC-H data, query texts or answers may be part of the repository. Without `--tpch`, however,
the shell had no tables. The tests already had small sample tables (nation, customer, orders), defined inside a test
module.

## Decision

- **Sample tables in `system/datasets/shop.py`:** the schemas `NATION`, `CUSTOMER`, `ORDERS`, the rows `ROWS` (moved
  from `test_sql_to_query_graph.py`, which imports them from there), `shop_connection()` (a DuckDB database with them,
  now also used by `ShopDuckDBTestCase`) and `load_shop(store, TA_id, namespace)`, which loads the rows as DuckDB
  reads them back, so their values have DuckDB's types.
- **`--shop`** loads them into the namespace `shop`, the default namespace of the queries; it excludes `--tpch`. The
  intro names the loaded data; the "no tables" hints mention `--shop`.
- **`tools/record_shell_demo.py`** runs the real shell in a pseudo-terminal (100 × 30, 24-bit colours, clean
  environment: no user readline settings), types a fixed session key by key and reads the output. A small terminal
  emulator turns the output into screens. Time is a logical clock (fixed times per key, banner frame, output line and
  pause, regardless of how fast the shell answers), so recording again gives the same file.
- **An animated SVG, `docs/images/sql-shell.svg`**, not a GIF: each version of a line is one group shown during its
  time by a CSS animation (shared per time interval), and the lines scroll like a terminal. GitLab and GitHub show
  it in the README like a picture. It needs no new package, the text stays sharp, the colours are exact. Full blocks
  of the logo are rectangles and text runs are stretched to their cells (`textLength`), so the columns hold in any
  monospace font. About 27 s, about 0.5 MB, looping.
- The `EXPLAIN` output pauses after the query graph, before the plan's JSON scrolls through the window of 30 rows.

## Consequences

**Positive:** the README shows the shell in action at the top, with a two-line "try it"; `--shop` gives every reader
tables to query at once; the shop rows have one home for tests and shell.
**Negative:** the film must be recorded again by hand when the shell's output changes (nothing checks that it is up
to date); its look depends a little on the reader's monospace font; it shows the shell on macOS's or Linux's
readline, whichever recorded it.

## Out of scope & deferred

- A CI job that records the film again and compares it (readline of macOS and Linux echo differently).
- `prefers-reduced-motion` (a still image for readers who turned animations off).
- A shorter `EXPLAIN` format (plan as a tree instead of JSON), which would make the film shorter, too.

## Alternatives rejected

- **Animated GIF:** needs Pillow (only installed as a dependency of matplotlib, not declared) or ffmpeg (not part of
  the setup); bigger and blurry on high-resolution screens.
- **APNG from Playwright screenshots:** possible without new packages, but needs a browser to record and gives a
  bigger, blurrier file than the SVG.
- **asciinema, agg, vhs, termtosvg:** external tools outside the project's dependencies.
- **Driving `Shell` objects instead of a pseudo-terminal:** would not show the real banner, prompt and echo.
- **The wall clock as time line:** the film would change with every recording and with the machine's speed.
- **TPC-H in the film:** its rows must not be in the repository.

<!-- notes below: skill never overwrites past this marker -->
