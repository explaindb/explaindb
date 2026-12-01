# 057 — Compression film: the press and the push cart
**Date:** 2026-11
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/329
---
## Context

The lecture "10 Data Layouts" compresses data to save bandwidth, not storage space ("Do not confuse this with:
Compress to Save Storage Space"). Its formula: moving n bytes from x to y takes T_uc(n) = n/BW uncompressed and
T_c(n) = T_compress(n) + T_tr(n_c) + T_decompress(n_c) compressed; the cheap example (compress 50 GB/s, decompress
100 GB/s on compressed bytes, ratio 3, BW 10 GB/s) takes 56.7 s instead of 100 s for 1 TB. Notebook 055 plays with
dictionary, RLE and delta compression but does not show the transfer time. The film should explain the formula step
by step, one concept at a time, so that a student sees why compression can make reading faster and what it costs.

## Decision

- **A silent three.js film `visualizations/compression-press.html` in two parts:** without compression, then with
  compression (a: press at X, b: drive the pressed racks, c: pump them up at Y). Voice comes in a later MR.
- **Horizontal, not storage layers:** X and Y are two equal places with their own compute (a storage layer has no
  core and cannot compress). They stand mirrored on both sides of a canal: X holds 15 racks (a rack = 16 parcels =
  values of the column `city`, the first 12 those of the slides) and the press next to the canal; Y has the pump
  station next to the canal and 15 empty slots. Two carts shuttle over a bridge (there in front, back empty behind);
  crocodiles in the canal snap at the robots. At the far right a pick-up counter: a customer orders "the 15 pages on
  this list"; a fence with an opening keeps the customers out of the warehouse.
- **No bytes, the slide's ratios:** n = 15 racks, BW = 1 rack/s, the light press compresses 5 racks/s with ratio 3
  and its pump inflates 10 pressed racks/s. T_uc = 15 s, T_c = 3 + 5 + 0.5 = 8.5 s (8.5 : 15 = 56.7 : 100). A pressed
  rack is the same rack flattened to a third; pumping it up gives back the same 16 parcels.
- **The formula in the scene:** the three terms are signs over where they happen (T_compress over the press, T_tr over
  the bridge, T_decompress over the pump station), with plus signs between them, an equals sign and a red seven-segment
  LED for the sum, labelled "YOUR ORDER WILL BE SERVED IN". A sign is grey when its term does not count (part 1: only
  T_tr(n)), dimmed while waiting, glowing while running, and shows its time on a small LED when done.
- **Look:** the B-tree page's warehouse (040) with a concrete floor without repeating slabs, painted zones for X and
  Y, sun shadows, a cream-painted brick wall (the House DBMS's bricks); the presses as in the looks (hydraulic, yellow).
- **Process:** looks and storyboard on local pages (2026-11-28 to 30); the page is then built and iterated with review
  clips and feedback notes. Chapter titles appear top left when a part begins.
- **Tests:** a data module computes the times from the constants and checks the slide's ratios exactly
  (`fractions.Fraction`); browser tests read the stage's data at a few times (phase, carts' loads, LED, signs) from
  the same schedule that moves the objects, and check that nothing is pressed or pumped on the way and that Y gets the
  same names as X had.

## Consequences

**Positive:** one concept per part; the formula's terms are tied to the places where they happen; the slide's
example is reproduced exactly in a size one can see.
**Negative:** the times are not in bytes (no 1 TB in the picture); a wide scene, so the camera has to move in for the
details; much new geometry (canal, bridge, pump station, counter) to keep free of collisions.

## Out of scope & deferred

- Voice (narration) for this film: own MR.
- The expensive (heavy) press as a third part (sweet spot: 150 + 3 + 6 = 159 s > 15 s); built in the looks, cut by the
  user for now.
- Overlapping compression, transfer and decompression (survey C, D).
- Compressing ahead of the query (survey A), compression granularity, the dictionary film with query rewrite.

## Alternatives rejected

- Storage layers as X and Y (disk, main memory): a storage layer cannot compress.
- 1 TB in 15 racks ("NOT TO SCALE"): the user: no terabyte is needed to show the principle.
- Three parts "reading faster, how big to press, writing": mixed several concepts.
- A formula board on the wall and a stopwatch: replaced by the term signs in the scene and the LED.
- Smooth bales without parcel boundaries: the user prefers the flattened rack as the press leaves it.

## Scope-shift 2026-11-30
- **Four parts instead of two** (user, 2026-11-30): part 3 "Compressed beforehand" (survey A: X keeps its racks
  pressed, three to a stack as tall as one rack; a load is a whole stack; no press term: 5 + 0.5 = 5.5 s) and part 4
  "Never unpacked" (the customer reads the pressed racks, no pump term either: T_tr(n_c) = 5 s). The heavy press stays
  deferred.
- **Y's slots are the customer's next order** (a green area marked NEXT ORDER next to the counter). Walking the racks
  through the fence to the customer was dropped: the walk would add time that is not a term of the formula.
- **The running term lights the floor where it happens** (orange under the press, blue on the lanes over the bridge,
  purple under the pump station) instead of a glow round its sign; the pump blows the racks up from below (an air
  table), not with hoses from above; X and Y are laid in dark bricks in the wall.
- **Units:** n_c = 5 counts racks' worth; a pressed rack is a third of one, so the pump's 10 racks' worth a second are
  30 pressed racks a second (the film and its legend say so).
- **The signs** show their time as soon as their term has started, also while it runs (not only when done).
- **Survey A** (compressing ahead of the query) is no longer deferred: it is part 3 (part 4 since the five parts).
- **Tests:** no separate data module. The page tests compute the five sums and each term's time with
  `fractions.Fraction` from the slide's rates and compare them with the LED, the signs' states and the stage's
  per-term times at the end of each part; a sweep through each part checks that at most one sign runs at a time, that
  nothing is pressed or pumped where the part has no such term and nothing while a cart drives loaded to Y (the
  transfer's sign runs then), that a sign shows a time exactly when it runs or is done, that no term's time goes down
  and that the LED shows their sum. That Y gets the same names as X is not tested: a rack is the same object from X to
  Y. Collisions and jumps are checked by a local script outside the repository (as for the other films), over the
  whole film: every 5 ms, and more finely where things move fast (a rack about 0.6 m, a cart about 0.1 m at most
  between two checked moments, as CONTRIBUTING asks; a self-test plants one fault of each kind and finds them);
  tolerance 0.02 m; racks against racks, carts (with their robots), the presses' platens and rods (light and heavy)
  and everything that stands still; carts against each other and everything that stands still; crocodiles against the
  canal's walls and the bridge (meant: they swim in the water, and a rising one's tail dips through the canal's floor
  under the opaque water); a jump (of a rack's foot or top, a cart's middle or push bar) is a step that does not
  shrink when the time between two moments is halved 20 times.
- **Pace and the end** (user, 2026-11-30): every part shows its first trip or load slower, the next faster, the
  rest in fast-forward (part 2's second load at x2; part 3, at 10 s a rack, in fast-forward throughout: x4 for its
  first rack, up to x40); the film ends with a table of the ways (each term's seconds, their sum, a
  bar each) before the legend. The coloured floor under a running term reaches the zone's yellow edge (not over the
  slots); the crocodiles lie side by side, never across one another.
- **Five parts** (user, 2026-11-30): part 2 is now "With cheap compression"; a new part 3 "With expensive
  compression" brings back the deferred heavy press (red, mechanical; ratio 5, so a cart carries five pressed racks:
  3 loads; press 0.1 racks a second, its red pump 0.5 racks' worth a second): 150 + 3 + 6 = 159 s, slower than
  without compression, in the ratio of the slide's expensive example (1060 s instead of 100 s). The compressed
  beforehand and never unpacked parts become 4 and 5. The schedule now takes each part's ratio, rates and machines
  from one table.

## Scope-shift 2026-12-01

Review of !329 (the reviewer found X and Y, the carts' role and n unclear). The voice (058, !330, which targeted this
MR's branch) is merged into this MR first, so that the review is answered once, in the speaking film (user,
2026-12-01); the voice is no longer deferred, and the film lasts 4:05:

- X and Y stay two places with their own compute (not plain storage layers, see *Alternatives rejected*); the legend
  now gives examples: a storage server that holds the data (X) and the server that runs the query (Y), the bridge
  between them the network; or a storage layer that computes itself (a smart disk, a smart SSD, processing in memory)
  and the layer above it (user, 2026-12-01). Between a plain disk and main memory there is no press at X: there the
  data is compressed when it is written, which is part 4.
- The bridge connects X and Y; together the carts carry one rack per second over it: the bandwidth, BW (the caption
  said "two carts connect X and Y"). Part 1's opening is 3 s longer for the longer caption, and the camera shows the
  carts and the bridge while it is said.
- n is the size of the data to move, one quantity in two units: bytes on the slides, racks in the film (15; a rack is a
  page of 16 values), with BW in the same unit; the caption says so, and the legend explains n and n_c (pressed, in
  racks' worth).
- The steps read (a), (b), (c) in the captions and the header (removed later the same day, see below); the voice no
  longer says the letters (they only confused the listener; user, 2026-12-01): nine new takes, the letter shown but
  not spoken (an empty group `[]` in voice.json's spoken text; voice.py gives it the next word's time).
- The fast-forward badge is bigger (user); the views of the pump station and of Y's side leave more room at the top,
  so that it covers no LED and not the diner sign while the camera rests on a view. The heavy pump station has a
  thicker and longer tank (it grows backwards, clear of the control desk) and a much bigger compressor (user: "richtig
  fett", as the heavy press).
- The crocodiles live on a clock of their own that runs with the film's fast-forward, up to x4 (user, 2026-12-01:
  they kept their pace while everything else sped up; at x40 they would only twitch); their snaps and the swimmer
  follow it, while their quick wobbles (head shakes, jaw claps) stay on film time, so that nothing flutters.
- The legend card is wider (36rem; a little smaller type on short windows), so that it still ends above the controls
  on 16:9 windows down to 1280 x 720 (it did not quite before). Page tests check the legend's X, Y, n, n_c and BW,
  that it fits, and that part 1's captions name the bridge and say what n is.
- Later the same day (user's notes on the film): the letters (a), (b), (c) are gone from the steps and the captions
  altogether, they had no meaning of their own; the approved takes stay (the letter was not spoken: each take moved
  to the cache key of its new spoken text, same audio); the header shows a step's name in its own case (n, not N).
- T_compress counts only while the press presses: the platen coming down and squeezing (user, 2026-12-01). A rack's
  way into the press, the platen's way back up and the rack's way onto the cart are handling, no term (each a fifth of
  the pressing's time; no sign runs, the LED stands still, and so does the header's time, now "time counted"). The
  film keeps its speeds (part 3 x4 for its first rack up to x40): a rack's way into or out of the press takes film
  time on top while the scene's clock stands (user, 2026-12-01: "10 s a rack" must hold at the speed the badge
  shows; squeezing the ways into the scene's time had sped part 3 up to x55). The film now lasts 4:20.
- The badge shows the real factor, the scene's seconds per second of film (user, 2026-12-01: x1 is real time, no
  third time axis). Before, it counted from the film's usual pace, which is slow motion (1 s in the scene = 4 s of
  film), so "x4" meant real time. Now the usual pace reads "x1/4 slow motion", real time shows no badge, and part 3
  presses its first rack in real time (10 s in 10 s of film), then at x5 and x10 (x4, x20 and x40 above, in the old
  count). Two captions say so and are spoken anew: "Twelve more trips, now in real time." and "Ten seconds a rack, the
  first in real time: 150 seconds for fifteen."
- Part 1 shows the bandwidth in real time (user, 2026-12-01: the sentence "one rack per second" over a film in slow
  motion was confusing): while the voice says that the carts carry one rack per second, the first five trips run in
  real time; then one trip in slow motion for "load, drive, unload" (x1/8), two at x1/4, and the last seven in real
  time ("Seven more trips, now in real time.", spoken anew). The film lasts 4:14. The carts' robots walk: their legs
  swing while their carts move (user).
- The customer's speech bubbles and the crocodiles' "Yuck!" are real speech bubbles: round ends and a tail in one
  shape with one outline (before: a board with a loose triangle under it); a "Yuck!" grows out of the crocodile's
  head, its tail on the head (before: over the back).

<!-- notes below: skill never overwrites past this marker -->
