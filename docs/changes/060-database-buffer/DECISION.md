# 060 — The database buffer as a film: six frames in front of a wall
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/333
---
## Context

The lecture explains the database buffer with the slides "Methods of the Database Buffer" and "Implementation of
GET" (slide set 07, Storage): ten lines of pseudo-code, and the words fix, unfix, modified, evict. On a slide, a
student sees neither the size of the gap between disk and main memory nor what a fix prevents, and cannot follow a
buffer over several calls. The repository has nine film pages (`visualizations/`); none shows the buffer. Its own
buffer, `StorageLayer` in `system/storage/storage_layer.py`, fixes a page without counting, evicts the page with the
largest address that is not fixed and raises an error if every page is fixed.

## Decision

- A new page `visualizations/database-buffer.html`, a three.js film of about five and a half minutes in six parts:
  a miss, a hit, the buffer fills up, a clean page is evicted, a modified page is written back and evicted, and
  every page is fixed, so that GET has to wait.
- The picture: the disk is a wall of 12,240 blocks; main memory is a small platform in front of it with six wooden
  picture frames, the slots. A page is a white card in a frame; a page changed in memory is amber. A fix is a red clip
  (a turn-button) on the frame, turned across the page, so that the page cannot be taken out: one clip per GET, with
  the letter of the process that holds it (two processes, A and B). A label under each frame shows the slot's name and
  for how many GETs its page has not been used, and marks the page that would go next. Every element stands for
  something; nothing is decoration.
- The film shows a simulation: the page's script runs a buffer of six slots (fix counts, least recently used among the
  pages that are not fixed, flush before evict) over a fixed list of 15 GET calls (with their UNFIXes and one
  modification) and writes the film from the trace of that run. GET runs line by line through the slides' pseudo-code,
  with the value of each condition (true, false) beside its line. The header counts GETs, hits, misses, disk reads and
  disk writes.
- The slides leave open which page CHOOSE_PAGE picks and what happens when every page is fixed: the film takes the
  least recently used page and lets GET wait until a process unfixes one. The end card says so, and names how
  `StorageLayer` differs.
- Controls, narration, voice and start-up are those of the other pages (CONTRIBUTING.md, Visualizations): the
  page's script is the one of the compression page (058), with that page's own parts taken out. The page speaks its
  69 captions with the same synthetic voice (decision 034).
- The length of a step follows its caption: each step lasts at least as long as its clip, plus 0.4 s. This differs
  from 038 (fixed times, clips fitted to them): here the film is generated from the simulation's trace, so there
  are no hand-set times that a clip could outgrow, and no clip plays faster than recorded.
- The film's code is written in TypeScript outside the repository (as the other pages' templates are kept outside
  it) and goes into the page with its types removed and its comments kept, inside one function.
- Tests: the page joins the pages that speak and that have parts. Its own tests read the simulated buffer from the
  picture's `data-*` attributes at every stop of Next: six slots, a second fix on a hit, one write for the one
  modified page, a fixed page never leaves, GET waits while all are fixed, and the totals at the end.

## Consequences

**Positive:** the buffer's rules can be watched over a run of calls, in step with the slides' pseudo-code; what the
film shows cannot drift from the algorithm, as both come from one simulation; the page behaves like the other
pages.

**Negative:** at 5:43 the film is longer than the four minutes CONTRIBUTING.md asks for (as the B-tree and external
sorting pages are); the page adds 3.1 MB to the repository, 1.7 MB of it the voice; another copy of the shared
voice code; the film's source is not in the repository, and its code in the page has no types in its comments.

## Out of scope & deferred

- A notebook on `StorageLayer` that the page could link.
- An eviction policy in `StorageLayer` (LRU, as in the film) and fix counts there.
- Sound effects; a voice in another language; an MP4 render of the film.
- Shortening the film to four minutes (fewer calls in part 3, or part 6 without the second walk through GET).
- The film's TypeScript source and its build script in the repository.

## Alternatives rejected

- The film's own bundled page (Vite, minified) as it was first built: not readable, its own controls and voice code,
  none of the page rules met.
- Fixed caption times with clips fitted to them (038): the screenplay is generated, so times set by hand would have
  to be redone at every change of the list of calls.
- Pins or a counter on one clip for the fix count: a count is shown as that many things, one clip per fix.
- Fixing as in `StorageLayer` (a set, no count): the slides' FIX and UNFIX come in pairs per caller, which only a
  count shows.

<!-- notes below: skill never overwrites past this marker -->
