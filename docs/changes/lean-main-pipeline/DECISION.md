# No repeated tests in the push pipeline on main
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/458
---
## Context

The project merges by fast-forward only (`merge_method: ff`), "Pipelines must succeed" is on, and nobody may push to
`main` directly (protected branch, push access "No one"). So every commit on `main` has exactly the file tree whose
merge-request pipeline has just passed; with GitLab's squash option the commit gets a new hash, but its tree stays
the same. The push pipeline that GitLab starts on `main` after each merge then ran every test again and could only
repeat that result.

It also cost runner time and delayed the pages: the runner host runs about four jobs at a time (its `concurrent`
setting cannot be raised from the project). The push pipeline 164178 on `main` ran `py_test` for 1755 s,
`stats_and_linting` for 235 s, three `ipynb_test` jobs of about 50 s, `rust_test` for 26 s, and the quick checks;
`pages`, in the last stage, waited for all of them, about half an hour after the merge. Merge requests that come
in meanwhile wait for free runner slots.

## Decision

- **Jobs that only test the code again stay out of the push pipeline on `main`:** `py_test`, `py_test_coverage`,
  `rust_test`, `ipynb_test`, `stats_and_linting`, `visualization_test` and `render_video_test`. The rule
  `if: $CI_PIPELINE_SOURCE == 'push' && $CI_COMMIT_REF_NAME == $CI_DEFAULT_BRANCH` with `when: never` comes in two
  templates: `.not_in_scheduled_or_main_push_pipelines` (also out of the nightly pipeline) and
  `.not_in_main_push_pipelines` (for `py_test` and `py_test_coverage`, which now run in the nightly pipeline, see
  below). The two browser test jobs have rules of their own (`changes:`) and add the rule after the schedule rule.
- **Still on `main`:** `detect-docs-only` and the quick checks of the stage check (`formatting`, `type_check`,
  `binder_requirements`; together about one minute of runner time), the dependency audits, `generated_rust_check`
  and `pages`. The checks are cheap and keep the order check → test → deploy for `pages`, so the pages are never
  published from a tree that fails a check, e.g. if a commit ever reached `main` without a merge request. The audits
  take 15 s each, a new advisory may be published between the merge request and the merge, and
  `test_ci_config.py` requires that they have no rules at all (so that no rule can keep them out of the nightly
  pipeline or out of merge requests); keeping them avoids weakening that check. `generated_rust_check` only warns in
  a merge request and fails only on `main` and in the nightly pipeline, so on `main` it is no repetition.
- **`pages` keeps no `needs`.** It waits for the jobs that still run on `main`, which end within about two minutes;
  `needs: []` would save these minutes, but would publish the pages even if a check failed, and
  `test_ci_config.py` refuses `needs` in the stage deploy for that reason.
- **`py_test` and `py_test_coverage` also run in the nightly scheduled pipeline**, so that `main` gets a coverage
  value once a day (in the nightly pipeline and in GitLab's coverage history of the default branch). The nightly
  pipeline takes about 88 minutes because of `serializability_nightly`; the two `py_test` jobs (about 15 minutes
  each after the split of `parallel-py-test`) and `py_test_coverage` run beside it on the free slots at night, so
  the nightly pipeline does not get longer. A TPC-H nightly job (MR !436) may wait a few minutes for a slot.
  `py_test_coverage` names `detect-docs-only` as `optional` in its `needs`, as the nightly pipeline has no such
  job.
- **A pipeline started by hand on `main`** (Build → Pipelines → Run pipeline, source `web`) is no push pipeline and
  runs every job as before.
- **`test_ci_config.py`** gets `MAIN_PUSH_JOBS`, the exact set of jobs that may run on a push to `main`, like
  `SCHEDULED_JOBS` for the nightly pipeline: a new job must either be added to it or be kept out of that pipeline.
  `may_run_on_main_push` reads a job's rules in order and counts a rule of unknown outcome (`changes:`, another
  `if`) as running when it lets the job run, and does not rely on it when it is a `never` rule. `py_test` and
  `py_test_coverage` join `SCHEDULED_JOBS`.

## Consequences

`glab ci lint --dry-run --ref main` (via the lint API with `include_jobs`) lists exactly `detect-docs-only`,
`formatting`, `type_check`, `binder_requirements`, `dependency_audit`, `rust_dependency_audit`,
`generated_rust_check` and `pages` for a push to `main`.

**Positive:** per merge about 45 minutes of runner time less (with the split of `parallel-py-test`: two `py_test`
jobs of about 15 minutes, `py_test_coverage`, `stats_and_linting` 4 minutes, `ipynb_test` 3 × 1 minute, `rust_test`,
and up to eight browser jobs when a page changed); the pages are published about two minutes after the merge instead
of about 20–30 minutes; the runner slots stay free for merge requests.
**The coverage badge:** GitLab's coverage badge with `?job=py_test_coverage` reads that job only from the latest
pipeline of each status on `main` (`latest_pipelines_for_ref_by_statuses`). After a merge, the latest successful
pipeline on `main` is the push pipeline without `py_test_coverage`, so the badge shows "unknown" from the first merge
of a day until the next nightly pipeline, and the nightly value in between. The coverage of a change is shown in its
merge request as before, but the difference to `main` in the merge request widget will mostly be missing, since push
pipelines on `main` no longer have a coverage value. The badge itself is a project setting: since
`parallel-py-test` it must name `py_test_coverage` instead of `py_test`, in its image
(`coverage.svg?job=py_test_coverage`) and in its link (`htmlcov/index.html?job=py_test_coverage`); whether to keep it
with the gaps or remove it is left to the maintainers.
**Negative:** a failure that depends on the environment rather than on the tree (e.g. a test that fails only
sometimes) is no longer seen on `main` right after the merge, only in the nightly pipeline or a pipeline started by
hand. The nightly pipeline uses about 35 more minutes of runner time.

## Out of scope & deferred

- A coverage value on `main` after every merge without running the tests, e.g. by copying the value of the merge
  request pipeline: GitLab's badge reads only jobs of pipelines on `main`, and a copy would need an API token in CI.
- Raising the number of jobs the runner host runs at a time: a runner setting outside the project.

## Alternatives rejected

- **Keeping `py_test` and `py_test_coverage` on `main`** for the badge: they are the bulk of the cost (about 30 of
  the 45 runner minutes) and would occupy two slots for a quarter of an hour after every merge.
- **Skipping the quick checks and the audits on `main` too:** saves about one and a half minutes of runner time, but
  `pages` would then run without any check before it, and the audits would need rules, which `test_ci_config.py`
  refuses for good reason.
- **`pages` with `needs: []`:** see above; two minutes are not worth publishing past a failing check.
- **Running nothing but `pages` on `main` (a `workflow:` rule):** the same loss of the checks, and
  `generated_rust_check` would no longer fail on `main` after a merge.

<!-- notes below: skill never overwrites past this marker -->
