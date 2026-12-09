# 061 — The landscape passes its sound setting on to the films
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/337
---
## Context

The landscape (`visualizations/landscape.html`) is the table of contents of all films: a click on a place opens its
film over the landscape, and a click with a modifier key or the middle mouse button opens the film's page on its own.
Every page that speaks starts with sound off and remembers nothing, so a reader who listens to the landscape has to
switch the sound on again in every film. Decision 034 deferred "Remembering the sound choice across pages".

The README links the pages through htmlpreview.github.io, where the part of an address after `?` belongs to the
preview service; the part after `#` reaches the page (the landscape's places, such as `#clock`, already use it).
The films' sources are not in this repository, and several of them no longer match the pages on main.

## Decision

- The landscape adds `#sound=on` to a film's address while its sound is on, both for the film laid over the
  landscape and for the link (a new tab). With sound off it adds nothing: off is every page's default.
- Every page that speaks (the nine films and the landscape) reads the address part after `#` with `URLSearchParams`
  at load and starts with sound on if `sound=on`. If the browser then holds the voice back, the sound stays on and the
  page shows its existing hint; the reader's next click or key press lets the voice speak.
- The marker stays in the film's address: a reload or a copied link starts with sound on, still subject to the
  browser's own rule.
- `sound=on`, not `sound`: it matches no element's id (the sound button is `id="sound"`), and further settings can
  join it after `#` later.
- The nine films change by one line each in their built pages; their sources outside this repository (the build
  templates in the animation folder, the buffer project) do not have the line yet. A page rebuilt from such a source
  loses it, and the page test for the marker then fails.

## Consequences

**Positive:** the sound setting carries from the landscape into every film, also on htmlpreview and in a new tab;
any link can start a film with sound on.
**Negative:** the films' sources outside the repository lag behind their pages by one line; a reader who switches
the sound off inside a film and reloads gets it on again.

## Out of scope & deferred

- The way back: a sound setting changed inside a film carrying back to the landscape.
- Remembering the sound setting across visits (browser storage).
- Further address settings after `#` (time, paused) so that they work on htmlpreview too.

## Alternatives rejected

- Browser storage (localStorage, sessionStorage): outlives the click, changes every page's default, and local files
  share it differently per browser.
- A query parameter `?sound=on`: lost on htmlpreview.github.io.
- The landscape clicking the film's sound button through the frame: fragile, does not reach a new tab, and a voice
  refused after the button switches the sound off again.
- A message from the landscape to the film (`postMessage`): needs a listener in every film anyway, and does not reach
  a new tab.

<!-- notes below: skill never overwrites past this marker -->

**Note 2026-12-08 (review of the first version):**
- Sound on at load departs from decision 034, which starts every page with sound off (WCAG 1.4.2, audio that plays
  on its own). Here the reader has asked for the sound in the landscape, the click on the place starts the film,
  and the film's sound button and M still stop the voice at once; a browser that holds the voice back shows the
  existing hint. A page opened without the marker keeps 034's rule.
- Only the films keep the marker in their address. The landscape reads it at load too, but drops it from its own
  address when the reader goes to a place or opens a film (it writes the place there, `#clock`); a reload of the
  landscape then starts with sound off. A place and the marker together (`#clock&sound=on`) are not supported.
