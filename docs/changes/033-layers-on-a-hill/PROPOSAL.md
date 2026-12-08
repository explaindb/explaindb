# 033 — The hill: the layers of a data-driven application (proposal)

**Status:** proposal for discussion. The film `layers-on-a-hill` has no page code yet; once agreed, this becomes the
`DECISION.md` of feature 033 and its page follows in its own merge request. The landscape, a second page on the same
hill, is already part of this merge request (see [The landscape](#the-landscape-the-hill-as-the-table-of-contents-of-all-animations-2026-12-07)).

## Context

Lecture 02 ("The Architecture of Data-Driven Applications") draws an application as a stack of layers (slides 9–11):
website, app, runtime, DBMS, OS, virtualization, OS, physical server, data center. Slides 22–26 then show what the
graphic hides: it is only a conceptual view, the layers have 1:N relationships, the runtime does not run on top of
the DBMS ("breaking layers"), and a DBMS may be embedded in the app. The House DBMS page (029) already shows the DBMS
as an old brick works; this page puts that house into the whole application. The page follows the rules of !200
("What a new page has") and the Content Security Policy of 030.

## The picture

These points were settled with previews (stills of the scene, not kept in the repository):

- **Software as a hillside.** Height means who calls whom: the caller stands higher. One hill is one application.
- **Website:** the plaza on the summit, where the visitors stand, above everything. A stairway leads down the slope to
  the app's roof.
- **App:** a modern house built into the slope, with the floors Frontend, Logic, ORM and Runtime.
- **DBMS:** the brick works of 029, further down the slope.
- **Strata that follow the slope** under every house: OS (optional), virtualization (optional), OS, physical server;
  plain rock below. No data center stratum (confusing, above all under the web frontend).
- **Three stacks, not one:** under the website, the app and the DBMS the strata look alike (same colours), but they are
  offset at dark cracks: each part runs on its own machines. A crack left of the summit closes the website's stack.
- **Orders go down by gravity, results come up by machine:** stairs and a chute down, a funicular up; between hills a
  zip line down and a cable car up. Drones fly between equals.
- **Other software, other hills, built the same way:** SEARCH (e.g. Elasticsearch) beside the main hill and lower;
  GIT (e.g. GitLab) behind, between the two, about as high, with its own cut over the valley.
- **A real hill**, not a schematic model: bumps, trees, rocks, a path with lamps. **By day** (new in this proposal:
  the first previews were at dusk and too dark).

## Looks

| | |
|---|---|
| A · side cut: the layers in cross-section | B · from above: plaza, stairway, app, chute, funicular, DBMS |
| C · three hills: SEARCH in front, GIT behind | D · close-up of the chute and the funicular |

## Storyboard

Ten frames (8 scenes), read off stills of the real three.js scene (not kept in the repository). The sentence under each
is the narration; in the film it comes word by word.

| | |
|---|---|
| **01 · The hill.** "A data-driven application, as a hill. Every layer has its place." The layers appear one by one. | **02 · A click.** "A visitor clicks. The order goes down to the app." The clicked row lights up; a robot carries the order down the stairway. |
| **03 · Through the app.** "Frontend, logic, ORM: the ORM turns objects into SQL." | **04 · Down the chute.** "Down the chute to the DBMS: one order, one robot." |
| **05 · In the DBMS** (×4). "Inside the DBMS, as in the House DBMS: one key, one box." | **06 · The result rides up.** "The result rides the funicular up." |
| **07 · Back on the website.** "Through the app it goes back onto the website." | **08 · Not the same machines.** "Under every house the same layers." / "But not the same machines: at the cracks the stacks are offset." |
| **09 · Other stacks.** "Other software, other stacks: search below, git behind." | **10 · Down and up.** "Orders go down. Results come up." |

Frames 1–8 were rendered with the main hill only; in the film the other two hills are there from the start (see the
decisions).

## Plan for the page (draft)

- **One page,** `visualizations/layers-on-a-hill.html`: one offline file, built like 029 and 031 from a readable
  template outside the repository (three.js bundle with only the names it uses, fonts embedded).
- **The film:** about 90 s, a pure function of the playback time, ten steps as in the storyboard (header `01/10`).
  The camera moves between the views instead of cutting. Three parts with buttons: "A request" (steps 1–7), "The
  layers" (step 8), "Other stacks" (steps 9–10). Fast passages (`▶▶ ×4`): the way through the DBMS and the way back up
  through the app.
- **Narration:** green only for words that name a result (e.g. "one box", "Results come up"), as !200 says; the other
  marked words of the storyboard become white.
- **End card:** "Height: who calls whom; the caller stands higher. · Orders go down: stairs, chute, zip line. Results
  come up: funicular, cable car. Between equals: drones. · Website, app and DBMS each run on their own machines: OS
  (optional), virtualization (optional), OS, physical server." and the credit line
  "ExplainDB · github.com/explaindb/explaindb". The parcels carry the ExplainDB stamp as in 031.
- **The other hills** are in the world for the whole film. The zip line goes app to app (as the drones do): a landing
  tower with a small lift on SEARCH's app roof; the cables run high over SEARCH's plaza, whose sign moves out of
  their way. The DBMS roof gets a hatch with a small kiosk over its stairs, as the app's roof has.
- **Start-up on slow machines:** by day no lamp needs real light (the sun is enough), so the scene has no point
  lights. Trees and rocks are drawn as instances, fixed parts are merged per hill, ground heights are computed once.
  Limits measured in headless Chromium with a software GPU (as in CI): controls usable ≤ 2 s after loading, each
  warm-up step ≤ 0.3 s, `data-ready` ≤ 15 s, one frame ≤ 150 ms.
- **Checks:** a collision script (nothing passes through anything) with a self-test that plants faults of each kind
  (robot below the ground, robot in a tree, moving thing in a merged part, cable crossed between two samples);
  EveryPageTest; Semgrep and Gitleaks locally. No new tests (as for 029 and 031). The README gets a row.

## Decisions (2026-12-07)

The four open questions of the first draft, as answered:

- **Zip line:** it lands on a tower on SEARCH's app. All three hills stay built the same way; the masts are higher.
- **The other hills in frames 1–8:** SEARCH and GIT may show in the background from the start. (The stills of frames
  1–8 are re-rendered in the full world first.)
- **DBMS in fast motion:** the way through the DBMS stays at ×4.
- **Name:** `layers-on-a-hill`, title "The hill: the layers of a data-driven application".

## The landscape: the hill as the table of contents of all animations (2026-12-07)

A second use of the same hill, first tried as a prototype outside the repository and approved in principle. It is a
page of its own, `visualizations/landscape.html`, which this merge request adds (built, as the other pages, from a
readable template outside the repository). The film of this proposal, `layers-on-a-hill`, still has no page code.

- **One world, one place per film.** The hill is the frame round all animations: every film has a place in it, built
  from that film's own parts (its code and numbers at one telling moment), never from look-alikes.
- **A great hall beside the DBMS house** with the house's three floors (Queries, Store, Data store); every film
  stands on the floor it belongs to. Bays for films that do not exist yet are fenced and marked "reserved".
- **The eleven pages so far:**

  | Place | Page |
  |---|---|
  | The app (more app houses behind it) | `elasticity-resources-follow-demand` |
  | The DBMS house | `call-through-dbms` |
  | The house's MVCC gallery, a board on its wall | `validation-interval-to-point` |
  | Hall, Queries: the clock | `clock-scan` |
  | Hall, Queries: the join tree as a relief (cubes, balls, pipes) | `yannakakis` |
  | Hall, Store: the index warehouse, two floors high | `b-tree` |
  | Hall, Data store, where the hall is two floors high | `external-sorting` |
  | Hall, Data store: a small cinema, the film on its screen | `row-or-column` |
  | Hall, Data store, two floors high: press, bridge and canal | `compression-press` |
  | The lift shaft under the house | `storage-hierarchy` |
  | A cave at the depth of main memory | `database-buffer` |

  The website on the summit has no film yet.
- **The strata under the DBMS** differ from the film's hill: the stratum "physical server" bulges up under the house,
  because the shaft's levels (the CPU caches, main memory) are all hardware of that server; the strata above it are
  thin seams there. The buffer's frames stand at the depth of main memory, its blocks below.
- **How it is used:** a flight through all places (16 stops, about 1:50 min) with a list of the places beside it. A
  place under the mouse gets a box and its name; a click, or the button "Watch the film", lays the place's page over
  the landscape in a frame; the button "Back to the landscape", Esc or the browser's Back returns to the same place.
  A link can name a place (`#clock`). Every film is linked from exactly one line of the list.
- **As a page:** it follows the rules of !200 (header, narration word by word, Next from stop to stop, end card) and
  passes the tests that run on every page; what it shows depends on the playback time alone, so the robots move while
  the film plays and stand while it is paused. On a software renderer it leaves out the depth of field.
- **It speaks:** once the sound is switched on, the synthetic voice of the other pages (decision 034) speaks the
  narration, and the page passes the tests of every page with sound. A stop's caption begins 3 s before the flight
  arrives there, and the camera holds at a stop until the voice has said it (at least 2.5 s).
- **Depth of field:** near a place the hall and all in it stay sharp; what lies behind the hall's back wall is blurred.
- **Flat films:** a film whose parts read only from straight above or are flat anyway is not rebuilt in 3D. Validation
  hangs as a board; Row or Column runs on a cinema screen under a flickering projector, robots watch with popcorn. In
  turns with it the screen shows eight silent seconds of a lecture (the lecturer at the blackboard), embedded in the
  page.
- **First motion:** a robot carries an order down the stairway onto the app's roof, another slides down the chute;
  on the Yannakakis relief the film's own reduction runs in a loop.

Open for the landscape:

- Motion at the other stops.
- The robots differ in size from film to film, because every film keeps its own scale.
- The page on phones (the list of places covers much of a narrow window).

## Out of scope & deferred

- The N+1 problem as a second film (robots queuing at the chute).
- A short video for LinkedIn; a link from the slides of lecture 02.

## Alternatives rejected

- Houses side by side at the same height: the app next to the DBMS reads as the same layer.
- The app as a wide glass top on the DBMS and search (like the Elbphilharmonie): blurs where one software ends.
- A bridge house over the services: contrived.
- The app on piles down into the OS: suggested that the app skips OS and virtualization.
- Strata running through without cracks: suggests that everything runs on one machine.
- A data center stratum: confusing, above all under the web frontend.
- A schematic block model: "too much like a model".
- The website plaza beside the app: the website belongs further up.
- Three hills in one row: two in front, one behind between them reads better.
- Dusk: too dark.
