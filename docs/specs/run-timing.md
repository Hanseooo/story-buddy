# Run timing: measure a story's time and remove the free waste

**Date:** 2026-12-11 · **Status:** Draft (OD-01 decided 2026-12-15; US-04 and US-05 built, not shipped) ·
**Research:** `.scratch/ptd-pipeline-speed/issues/01-audit-run-time.md`

## Purpose and scope

The defense panel wants to see story generation get faster. The target is **one story, from submit
to finished book**. No per-stage timing exists for the real worker, so measurement comes first. Two
groups of fixes that change no picture or verdict are also included. Other fixes are decided from the
numbers.

**Included:** a baseline from existing records, timing log lines for provider calls, the rules for a
before/after comparison, removal of repeated overhead (US-04), and concurrent calls inside one step
(US-05).

**Excluded:** any change to retries or redraw rules, judge prompts or models, moderation order, image
settings, parallel page drawing, worker count or hosting plan. Class-sized bursts are a separate question.

**Known so far (not from the real worker):** 53% of scene draws in the September corpus were redraws,
and the median interval between finished books on a local PC was about 13 minutes. A bigger plan is
unlikely to speed up one story (inferred, untested).

## US-01 · Get a baseline from records that already exist

Applies: None

As the owner, I want per-step times from past runs, so that I have a starting figure without
spending anything.

The owner runs the read-only query in the audit file ("Measuring it", step 1) in the Supabase SQL
editor and exports only job ids, step numbers, statuses and times. No story text.

- AC-01. The audit file gains a per-stage breakdown labelled *measured*, with run count and date
  range. The time waiting at the character reveal is reported separately as human time.
- AC-02. If checkpoints are missing or do not identify the stage, the audit says so and marks the
  breakdown *inconclusive*.

## US-02 · Time each provider call

Applies: None

As the owner, I want each AI call timed, so that I can see which calls make a story slow.

Each call made through `backend/providers.py` writes one log line with: job id, call kind, model,
duration in seconds, outcome (completed, failed, timed out) and retry count where the app knows it.
For fal calls it also records fal's own queue and inference times when fal returns them. Lines never
contain prompts, story text, names, image links, keys or the private judge host.

- AC-03. A successful call logs one line with a duration and `completed`.
- AC-04. A call that times out or raises logs one line with that outcome, and the error behaves as
  before.
- AC-05. A line from a call made on a helper thread still carries the right job id.
- AC-06. A story containing a name produces no log line containing that name or any prompt text.
- AC-07. Missing fal timing leaves those fields empty and does not fail the draw.
- AC-08. A failure while logging never fails a story.

## US-03 · Compare before and after fairly

Applies: None

As the owner, I want the same stories measured the same way, so that a claimed speed-up is real.

- AC-09. A comparison uses 3 fixed synthetic stories (short, medium, long), 3 runs each per setup,
  submitted one at a time, with the reveal confirmed immediately, in the same hours.
- AC-10. It reports submit to reveal, reveal to finished, seconds per call kind, draws, redraws and
  failures. Because redraw counts vary by chance, per-call medians are shown beside totals.
- AC-11. Each paid set of runs is approved by the owner first with its cost. A baseline of 9 runs is
  roughly $4 to $7 (inferred from the audit's estimate of $12 to $20 for 27).
- AC-12. A temporary Northflank upgrade records the old plan first, changes with no job running, and
  is reverted and checked with `/health` and one job.

## US-04 · Stop repeating work that does not change the result

Applies: None

As a child, I want less waiting between steps, so that my book is ready sooner.

The baseline (US-01, or the 9 runs of US-03) is measured **before** US-04 and US-05 ship.

- AC-13. On the Linux worker, the pipeline libraries and the redaction model are loaded once in the
  parent before jobs are forked, so a job does not load them again. Nothing that holds a connection
  or a thread is created before the fork. Memory is checked on the real worker first, because
  ADR-032 came from running out of memory.
- AC-14. Model and image clients are reused within a job process instead of created per call. Per-call
  timeouts and retry counts stay as they are.
- AC-15. A scene or reference image already held or downloaded in the same job is not downloaded
  again for judging. A redrawn image is never served from an earlier draw's bytes.
- AC-16. The teacher-review staleness check uses fewer database round trips and refuses exactly the
  same cases: changed epoch, inactive status, inactive author, or an undecided review. It still runs
  at every point where it runs today.

Loading cost about 4 s per job on the owner's PC (not measured on the worker), and a book is at least
two jobs. AC-16 matters mainly if the worker and database are in different regions (not checked).

## US-05 · Run independent calls at the same time

Applies: None

As a child, I want checks that do not depend on each other to run together, so that I wait for the
slowest one rather than all of them in turn.

- AC-17. The reference draws for different characters run concurrently. The redraws of one character
  stay in order.
- AC-18. The image budget is still enforced before every paid draw: concurrent characters can never
  start more draws in total than serial drawing was allowed to.
- AC-19. Within one scene attempt, the identity checks for each character and the scene-constraint
  check run concurrently.
- AC-20. For the same model answers, saved references, verdicts, failure reasons, their order and the
  chosen attempt are identical to the serial version.
- AC-21. Failures keep today's meaning: one failed identity call still makes identity unchecked while
  the scene-constraint result is kept, a Qwen failure still falls back to Gemma for that character,
  and a failed reference draw still fails the job.
- AC-22. Draw counts, cost, timing lines and the staleness check stay correct from the added threads.
- AC-23. Moderation is untouched: same order, and no image reaches a child before it passes.

| Edge case | Expected behavior | Home |
|---|---|---|
| One character in the book or scene | Same behavior as today | AC-20 |
| One concurrent reference fails while another is drawing | The job fails; the other draw is still counted | AC-21, AC-22 |
| fal allows only 2 requests at once | Extra draws wait in fal's queue; no new failure | AC-17 |
| Job goes stale during concurrent calls | No further paid call starts | AC-16, AC-22 |

## Verification

**Test seams (OD-01, confirmed by the owner 2026-12-15):** for US-02 and AC-14, call the public provider
functions with the model clients faked, and read the captured log records. For AC-15 to AC-23, run the
existing nodes and the staleness check with provider calls faked. Precedents:
`backend/tests/test_providers.py`, `test_char_bible_node.py`, `test_consistency_check_node.py`,
`test_teacher_hold.py`. AC-13 is shown on the real worker, because Windows does not fork.
Verification has not been run.

## Open decisions and sources

- **OD-01. Test seams** for US-02, US-04 and US-05. Decided 2026-12-15: the seams under Verification.
- **OD-02. Which further fixes to build** (redraw rules, image settings, parallel pages). Waits for
  US-01 and US-02 results. Candidates are in the audit
  file. This is ticket `02` of `.scratch/ptd-pipeline-speed/`.

Region: tracked docs say Northflank North America. The deployment and the Supabase region have not
been checked.

| Source decision | Home |
|---|---|
| One story end to end | Purpose |
| Measure first: checkpoint query and timing logs | US-01, US-02 |
| Add overhead removal and same-time calls (second research pass) | US-04, US-05 |
| Infrastructure only one idea; temporary upgrade allowed as an experiment | US-03, OD-02 |
