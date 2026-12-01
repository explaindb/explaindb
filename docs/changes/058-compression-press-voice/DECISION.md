# 058 — Voice for the compression film
**Date:** 2026-11
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/330
---
## Context

The compression film (057, `visualizations/compression-press.html`) is silent. Seven pages already speak their
narration with one synthetic voice (decisions 034, 035, 036, 038; the B-tree, storage hierarchy and external sorting
pages), built outside the repository with `voice.py` and checked with Whisper (`check_voice.py`) and by ear. The film
has 27 captions in five parts plus a conclusion; several of its step captions (a, b, c) are longer spoken than the
step they describe lasts in the film.

## Decision

- The film speaks its narration as the other pages do: Ming-3.0 TTS with the voice UK_George, the Qwen3 forced
  aligner, 48 kbit/s MP3; sound off at load, the sound button and key M, the hint while the voice is silent, the words
  lit as the voice says them, `aria-live` off while it speaks, the start-up check that each clip belongs to its
  caption, and the end card naming the voice. The voice code is taken over from the external sorting page, whose
  template the compression template was derived from.
- One source: the compression template and scene themselves become the speaking page (no second copy of either);
  the silent sources of 057 are kept aside only while !329 is under review.
- Spoken texts where the shown text would be read wrongly (n_c, BW, 0.5, 150 + 3 + 6, a) b) c)); every take is
  checked with Whisper and listened to by the user.
- Where a clip does not fit its caption's window even at 1.15 times its speed, the step it describes runs slower
  (the user chose this over shorter captions): that caption's stretch gets more film seconds, set by hand; the badge
  shows the step's new factor. No still pauses (a sign would run with a frozen timer). The film grows to about four
  minutes.
- Stacked on !329 (057): its part 5 caption was reworded and its narration's times taken from the stretches there
  (Phase A), so that voice.py reads all captions in the voice file's order; a change of !329's captions or timing
  means new takes here.
- Tests: the page joins the pages that speak and that have parts (the shared voice tests run on it); page tests check
  that the end card names the voice, that the page stops if a clip does not belong to its caption, that the hint
  leaves the conclusion's table and the end card free, and that each part's last caption is said before the next part
  begins. The collision check runs again on the speaking page.

## Consequences

**Positive:** the film can be followed without reading; it sounds like the other films.

**Negative:** the page grows by about 1 MB; the film by about 15 s; another copy of the voice code to keep in line with
the other pages; it depends on !329.

## Out of scope & deferred

- Sound effects (the press's hiss, the crocodiles, the carts, the pump's air).
- A voice in another language.
- An MP4 render of the film.
- One shared script for the voice code of all pages.

## Alternatives rejected

- A voice copy of the template and the scene (as for the external sorting page): two copies to keep in step while
  !329 still changes.
- A table of extra seconds per stretch, filled by the voice build: fragile (stretches have no stable names), and still
  pauses would leave a sign running with a frozen timer.
- The timing computed from the clips' lengths: decided against in 038.
- Shorter captions instead of slower steps: the user prefers the slower steps.

## Scope-shift 2026-11-30

The user reviewed the speaking film and asked for changes to its pictures, which this MR takes in as well (they need
the voice's timing):

- The film opens close on the customer at the counter, then shows the whole hall (a red arrow at the customer was
  tried and dropped); the camera zooms onto the carts while the voice names the bandwidth, and turns to the heavy press
  as the voice names it; the press view leaves room above the sign's LED for the fast-forward badge.
- Caption 18 says plainly that no time goes into compressing (instead of "a) is gone").
- The signs no longer flicker where the film runs fast and two terms take turns many times a second: a sign glows by
  how much its term ran in the last moments (a weighted average over about half a second of film), not by whether it
  runs at this instant; the floor lights follow the same measure. The stage exposes the glow (`data-glow`) and the
  face's base texture (`data-faces`: off or wait, read off the sign), and a page test checks that the glow never
  jumps and that the base texture never follows the running state.
- In the conclusion, while the table shows, a robot walks along the canal and throws each crocodile a lettuce; each
  shakes itself ("Yuck!") and leaves it floating. The camera frames the canal in the picture's lower right, clear of
  the table and the caption, and follows the robot to the two crocodiles behind the bridge.
- The views of the press and of Y's side leave room at the top, so that the fast-forward badge never covers an LED
  while the camera rests on a view (while it glides between two views, a sign may slide past under it for a moment).
- The film lasts 4:02, about 17 s longer than the silent one (not 15 s as estimated above).
- Page tests check the robot's round (each crocodile fed once and in order, shaking itself fully for a while, none still
  shaking itself under the end card), that each sign turns from waiting to done gradually, and, on 16:9 windows, that
  the round stays clear of the table and the caption and that the badge leaves the LEDs free; the stage exposes what
  they need (`data-keeper`, `data-feed`, `data-snaps`, `data-shake`, `data-focus`, `data-leds`, `data-view`, and
  `data-done`: how far each sign's face has turned from waiting to done, gradually as its term runs).

<!-- notes below: skill never overwrites past this marker -->
