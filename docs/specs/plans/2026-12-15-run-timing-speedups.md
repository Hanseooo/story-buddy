# Run timing, part 2: remove repeated work and run independent calls together

**Goal:** shorten one story's machine time without changing any picture, verdict or moderation
result: load and connect once instead of per job or per call (US-04), and run calls that do not
depend on each other at the same time (US-05). Then measure the change against the baseline (US-03).

**Source:** `docs/specs/run-timing.md`, US-04 (AC-13 to AC-16), US-05 (AC-17 to AC-23, edge-case
table), US-03 (AC-09 to AC-11 for the after-runs). Research: second pass of
`.scratch/ptd-pipeline-speed/issues/01-audit-run-time.md`, options 4, 5, 7 (cache half), 8, 10 and
correction 2.

**Prerequisite:** `docs/specs/plans/2026-12-15-run-timing-measurement.md` is done through Task 5. That
gives `providers.job_scope`, the `provider_call` lines, `scripts/run_timing_report.py` and the
recorded baseline. Nothing here ships before the baseline is in the audit file.

## Execution note

Follow the tasks in order. The spec governs acceptance. If the checkout disproves a step, verify the
discrepancy, record the smallest correction that keeps the spec's behaviour, and continue. A change to
agreed behaviour or scope needs the owner's decision: stop the affected task and name it. Tick a box
only after observing the check it names.

## Blockers

- **OD-01 (spec): test seams.** Same as part 1: node tests with `providers` calls faked, plus the
  real worker for AC-13. Confirmed before Task 1.
- **AC-13 memory (owner).** Before Task 4 ships, the owner reads the Northflank worker's memory limit
  and its current peak during a job. ADR-032 came from running out of memory. If the parent would
  hold spaCy and the pipeline and the headroom is unclear, stop and ask.
- **AC-16 database.** Task 1's tests need `TEST_MODERATION_DB_URL` (a disposable migrated database,
  as `tests/test_teacher_hold.py:29` uses). Without it the tests skip, and AC-16 is *unverified*:
  say so, do not call it done.
- **Paid after-runs (AC-11).** Task 8 spends money. The owner approves the figure first.
- **More than three modules** (`providers.py`, `run_worker.py`, `moderation_hold.py`,
  `char_bible.py`, `generate_scene.py`, `consistency_check.py`) is an AGENTS.md approval gate. The
  spec names all of them; confirm the spec's approval covers it before Task 1.

## Constraints

- Same model answers in → same saved references, verdicts, failure reasons and their order, and the
  same chosen attempt (AC-20). No change to retries, redraw rules, judge prompts, models, image
  settings, moderation order or page drawing (spec "Excluded"). No ADR changes: concurrency stays
  inside one node, adds no graph edge or super-step (ADR-003, ADR-024, ADR-028 Decision 3).
- Every thread the app starts runs its work through `contextvars.copy_context().run`, so the fence,
  the fal event sink and the job scope reach it (AC-22).
- A node waits for every thread it started before it returns or raises. A paid draw still running
  must still be counted and must not outlive the job's `finally` (edge-case table, row 2).
- `check_image_budget` placement does not move. Per-call timeouts, `MAX_RETRIES`, `MAX_DRAWS` and
  `settings.max_scene_attempts` stay as they are (AC-14).
- Without a `job_scope` (tests, corpus campaign, API process) behaviour is exactly today's: no client
  reuse, no image cache.

## Facts checked in this checkout (2026-12-15)

- RQ 2.10.0 forks a work horse per job on Linux; `worker/run_worker.py` uses `SimpleWorker` on
  win32, so AC-13 can only be shown on the real worker.
- `run_worker.py` imports only `app.config`, `app.db`, `redis`, `rq` before `worker.work()`.
  `providers._presidio()` is `lru_cache`d and loads spaCy on first use (`providers.py:716`).
- Clients: a new `OpenAI(...)` per call in `_chat` (`:422`), `_qwen_judge` (`:274`),
  `judge_with_metadata` (`:319`), `classify_text_primary` (`:1018`), `classify_text_backstop`
  (`:1036`); a new `fal_client.SyncClient` per call in `_fal()` (`:529`). Tests patch
  `providers.OpenAI` and `providers._fal` per test, so a process-wide cache would leak mocks between
  tests: the cache lives on the job scope instead.
- Fence: `assert_current` (`app/moderation_hold.py:737`) runs 3 queries: the job row, `active_author`
  (`:699`), then the pending-review check. Called from `run_job.fence()` per stream chunk and
  before/after every LLM and fal call, at `run_job.py:244`, `:270`, and in `project_hold` (`:793`).
  No caller reads its return value except as a truthy row. `StaleGeneration` is a `BaseException`
  (`:670`).
- psycopg 3 `Connection` serialises `execute` with `self.lock` (`psycopg/connection.py:77`), so the
  fence may run from several threads on the one `conn`. Its calls queue on that lock.
- Images: scenes upload in `generate_and_store` (`pipeline/generate_scene.py:52`, path
  `{story}/{scene}-{attempt}.png`, upsert), references in `char_bible._upload` (`:264`, upsert).
  `consistency_check.judge_attempt` downloads the scene and every reference again per attempt
  (`:218`, `:231`). `page_pencil` uploads in its own job. No other upload site in `pipeline/` or
  `worker/`.
- `judge_attempt` today: any identity failure makes the whole identity result `None` while the
  composition result is kept; a storage failure on the scene makes both `None`
  (`consistency_check.py:216-256`).
- `char_bible` initial mint loops `selected` (at most 2 characters) serially (`:664-674`); a raised
  draw propagates; `mint_reference` has no `check_image_budget` call (bounded by `MAX_DRAWS` × 2);
  `_redraw_recorded` checks `state.cost.image_count` before its draw (`:565`), the same stale count
  for both characters in the serial loop.
- Sinks: `run_job.image_event` does `incurred[0] += 1` (`run_job.py:168`); the corpus sink checks a
  per-story draw limit and then increments (`finetune/build_corpus.py:1165`). Neither is safe if
  two threads call it at once.
- Order-dependent tests that concurrency would make flaky: `tests/test_consistency_check_node.py`
  lines 84, 105, 215, 232 (`judge` faked with an ordered `side_effect` list) and
  `tests/test_char_bible_node.py:932` (`mint_reference` with an ordered list).

## Progress (2026-12-15, branch `feat/run-timing-speedups`)

Owner decisions: build now and hold the PR until the part 1 baseline is recorded; OD-01 and the
six-module change approved; AC-16 built and reported unverified (no `TEST_MODERATION_DB_URL`).

| Task | State | Observed check |
|---|---|---|
| 1 | Built, **unverified** | Tests written; all skip without the database, so red and green were not observed. Ruff clean. `tests/test_run_job.py`'s fake connection modelled the old three queries; updated to the one query (same world: active author, no review). |
| 2 | Done | Red: 3 `OpenAI` builds instead of 2, 2 `SyncClient` instead of 1. Green: `test_providers.py` 108 passed. |
| 3 | Done | Red: `AttributeError ... remember_image`. Green: 3 node files, 250 passed. |
| 4 | Built, **not shippable yet** | Red: no `preload`. Green: 12 passed; mutation (no spaCy load) reds it. Waits for the owner's memory check and Task 8 Step 1. |
| 5 | Done | Barrier test red (`BrokenBarrierError` → identity `None`), green after. Correction: the Qwen route tests (`sent == [...]`), `test_regenerate_node.py:682` and `test_teacher_hold.py:615` were also order-dependent; made order-free with each thread's own order kept. |
| 6 | Done | Step 1 red without `copy_context` (empty `job_id`). Step 3 red `BrokenBarrierError`. Step 4 passed on serial code; mutation that raises without waiting reds it. Step 6 red: `subscribe` called twice. Step 8 red without `copy_context` (`DID NOT RAISE Stale`). Step 9: 340 passed, three runs. |
| 7 | Steps 1-2 done; Step 3 PR held | Moderation files: empty diff; their tests 50 passed. `ruff` clean; full suite 1759 passed, 186 skipped, 6 failed (WeasyPrint), twice. |
| 8 | Blocked | Needs merge (after baseline), deploy, the owner's memory check and cost approval. |

Costs found while building: after one identity check fails, the other subjects' checks still run
(serial code skipped them); the job process holds every image it touched until the job ends.

---

### Task 1: One-query staleness check (AC-16)

**Files:** modify `backend/app/moderation_hold.py`; create `backend/tests/test_staleness_check.py`
(reuse the `held_database` fixture pattern from `tests/test_teacher_hold.py:28-52`, moving it to
`tests/conftest.py` only if a second file needs it, which this one does: move it, unchanged).

- [ ] **Step 1: Failing tests.** Wrap the fixture connection in a small proxy that counts `execute`
  calls and forwards everything else. Insert a `running` job at epoch 2 for the fixture's child.
  Cases, each a fresh job:
  1. current job → `assert_current(conn, job, 2)` returns a row; **1** execute call.
  2. epoch 3 asked → `StaleGeneration`.
  3. status `awaiting_teacher` → `StaleGeneration`.
  4. author removed (`profiles.removed_at = now()`) → `StaleGeneration`. Repeat with
     `password_completed_version <> password_reset_version`.
  5. an undecided `job_moderation_reviews` row → `StaleGeneration`.
  6. missing job id → `StaleGeneration`.
  Run `TEST_MODERATION_DB_URL=... uv run pytest tests/test_staleness_check.py -q`. Expected red:
  case 1 counts 3 calls. Cases 2 to 6 already pass: they pin today's refusals.
- [ ] **Step 2: Implement.** One `select` of the job row plus two `exists(...)` columns: author
  active and review pending. Keep `active_author`'s predicate in one place: move its `where` clause
  to a module constant used by both `active_author` and `assert_current`. Return the job row without
  the two extra columns. Leave every call site as it is.
- [ ] **Step 3: Rerun.** Expected: all pass. Then `uv run pytest tests/test_teacher_hold.py -q` with
  the same URL: no new failures.

---

### Task 2: Reuse model and image clients within a job (AC-14)

**Files:** modify `backend/providers.py`, `backend/tests/test_providers.py`.

- [x] **Step 1: Failing tests.**
  1. Inside `providers.job_scope("job-1")`, with `patch("providers.OpenAI")`: two
     `structured_text` calls and one `classify_text_primary` call. Expected: `OpenAI` constructed
     twice, once with `timeout=60.0, max_retries=MAX_RETRIES` and once with `timeout=30.0,
     max_retries=MAX_RETRIES` (the two existing settings, so reuse is per distinct configuration).
  2. Inside a scope, with `patch("providers.fal_client.SyncClient")` and `providers.httpx.get`
     faked: two `text_to_image` calls construct `SyncClient` once.
  3. Outside any scope: two `structured_text` calls construct `OpenAI` twice (today's behaviour,
     which every existing test relies on).
  Run `uv run pytest tests/test_providers.py -q -k reuse`. Expected red: 1 and 2 count one
  construction per call.
- [x] **Step 2: Implement.** A small helper that returns the scope's cached client for a key of
  `(base_url, api_key, timeout, max_retries)`, else constructs as today. Use it at the five
  `OpenAI(...)` sites and in `_fal()` (key: the fal key). A race that builds two clients for one key
  is harmless; use `dict.setdefault`.
- [x] **Step 3: Rerun** the selection, then the whole `tests/test_providers.py`. Expected: all pass,
  including `test_every_llm_client_retries_transient_failures`.

Cost to report: a call abandoned by `_bounded` keeps a connection of the shared client busy until it
ends. The pool is large enough for one stall per book (*inferred*: OpenAI's client defaults); note it.

---

### Task 3: Do not download an image the job already holds (AC-15)

**Files:** modify `backend/providers.py`, `backend/pipeline/generate_scene.py`,
`backend/pipeline/char_bible.py`, `backend/pipeline/consistency_check.py`,
`backend/tests/test_consistency_check_node.py`.

**Interface produced:** `providers.remember_image(path, data)` (no-op outside a scope) and
`providers.remembered_image(path) -> bytes | None` (always `None` outside a scope). Every upload site
in a job writes through; `judge_attempt` reads through.

- [x] **Step 1: Failing tests** in `tests/test_consistency_check_node.py`, using
  `_supabase_returning_path_bytes()` and a keyed fake `judge` (answer chosen by schema and by the
  reference URI, never by call order):
  1. Inside `providers.job_scope("job-1")`: `remember_image("job-1/s0-1.png", b"scene")` and
     `remember_image("job-1/ref-c0.png", b"ref")`, then `judge_attempt("job-1/s0-1.png",
     [("Ana", "job-1/ref-c0.png")], "p")`. Expected: storage `download` never called; the identity
     call received `[data URI of b"ref", data URI of b"scene"]`.
  2. Same scope, two attempts judged one after the other with one reference: the reference is
     downloaded once in total.
  3. Redraw never served stale: `remember_image(p, b"first")` then `remember_image(p, b"second")`,
     judge `p`: the judge sees `b"second"`. And `remember_image("job-1/s0-1.png", b"one")`, judge
     `"job-1/s0-2.png"`: download is called for `s0-2`, the judge sees its bytes.
  4. Outside a scope: downloads happen per call, as in the existing tests.
  Run `uv run pytest tests/test_consistency_check_node.py -q -k remember`. Expected red:
  `AttributeError: module 'providers' has no attribute 'remember_image'`.
- [x] **Step 2: Implement.** Store bytes on the job scope object. `generate_and_store` remembers the
  bytes it uploads and the bytes its exists-probe downloaded. `char_bible._upload` remembers what it
  uploads. `judge_attempt` asks `remembered_image` first, downloads on a miss, then remembers. Keep
  the payload format exactly as today (PNG base64); the research's WebP idea is out of scope.
- [x] **Step 3: Rerun** the selection, then `uv run pytest tests/test_consistency_check_node.py
  tests/test_generate_scene_node.py tests/test_char_bible_node.py -q`. Expected: all pass.

---

### Task 4: Load the pipeline once before forking (AC-13)

Blocked by the AC-13 memory check above.

**Files:** modify `backend/worker/run_worker.py`, `backend/tests/test_run_worker.py`.

- [x] **Step 1: Failing test.** Call a new `run_worker.preload()`. Expected after it returns:
  `"worker.run_job" in sys.modules`; `providers._presidio.cache_info().currsize == 1`; the set of
  live threads (`threading.enumerate()`) is the same as before the call; `app.db.get_supabase_client.cache_info().currsize`
  is unchanged; `providers` has no active job scope. Run `uv run pytest tests/test_run_worker.py -q
  -k preload`. Expected red: `ImportError` (no `preload`).
- [x] **Step 2: Implement** `preload()`: import `worker.run_job`, call `providers._presidio()`. Call
  it in `main()` before building the worker. No Redis, Supabase, Langfuse or OpenAI client is
  created there (the test pins threads and the Supabase cache; Redis is already created by RQ in the
  parent today and is untouched).
- [x] **Step 3: Rerun.** Expected: pass. Test runtime includes one spaCy load (a few seconds).
- [ ] **Step 4: On the real worker (after deploy, Task 8).** The owner reads the worker's memory
  before and after one job, and the logs show no `pii_redaction` load delay at the first moderation
  check. Report both; Windows cannot show this.

---

### Task 5: Identity checks and the scene-constraint check together (AC-19, AC-20, AC-21)

**Files:** modify `backend/pipeline/consistency_check.py`,
`backend/tests/test_consistency_check_node.py`.

- [x] **Step 1: Make the existing order-dependent tests order-free.** At lines 84, 105, 215 and 232,
  replace the ordered `side_effect` lists with a fake that answers by schema and by which reference
  URI it was given. Keep every assertion's expected value as it is; where a test asserts call order
  (`call_args_list[0]`), assert the same arguments as a set of calls instead. Why: once calls run
  together their arrival order is not defined, so an ordered list would hand a verdict to the wrong
  subject at random. Run the file: still all green before any production change.
- [x] **Step 2: Failing test (AC-19).** A fake `judge` that waits on `threading.Barrier(3,
  timeout=2)` before answering, for a scene with two subjects. Expected: identity has 2 verdicts,
  composition is the constraint verdict. Run `uv run pytest tests/test_consistency_check_node.py -q
  -k together`. Expected red: the serial code reaches the barrier alone, it breaks after 2 s,
  `BrokenBarrierError` is caught as a judge failure, identity is `None`.
- [x] **Step 3: Failing tests (AC-21, AC-20)** with the barrier-free keyed fake:
  1. Subject 1's identity call raises, subject 2 answers, composition answers: identity `None`,
     composition kept.
  2. Composition raises, identities answer: identities kept in subject order, composition `None`.
  3. Qwen choice: the Qwen route raises for one subject only: that subject is answered by Gemma, the
     other by Qwen, results in subject order (reuse `_routes` and `judge_settings` from line 1420 on).
  4. Same answers, run the node twice: identical `Attempt` (verdict, reasons and their order,
     contradictions, `passed`, `final_image_ref`).
  Expected: 1, 2 and 4 already pass with serial code (they pin behaviour); 3 passes too. They must
  stay green after Step 4.
- [x] **Step 4: Implement.** After the scene bytes are in hand, start one task per subject (download
  or remembered reference, then `_identity_verdict`) and one composition task, each through
  `copy_context().run`, in a `ThreadPoolExecutor(max_workers=len(subjects) + 1)` used as a `with`
  block so all finish before the function returns. Collect identity results in subject order; any
  identity exception → identity `None` with today's single warning; composition exception →
  composition `None` with today's warning. One subject or none: same code path, same results
  (edge-case row 1).
- [x] **Step 5: Rerun** the whole file. Expected: all pass, the barrier test included.

---

### Task 6: Draw references for different characters together (AC-17, AC-18, AC-21, AC-22)

**Files:** modify `backend/pipeline/char_bible.py`, `backend/providers.py`,
`backend/tests/test_char_bible_node.py`, `backend/tests/test_providers.py`,
`backend/tests/test_consistency_check_node.py`.

- [x] **Step 1: Failing test (AC-05, AC-22 timing lines from threads).** In
  `tests/test_consistency_check_node.py`, inside `providers.job_scope("job-7")`, run `judge_attempt`
  with two subjects, `providers.OpenAI` patched (keyed by schema) so the real `providers.judge` runs.
  Expected: 3 `provider_call` lines, each with `job_id=job-7` and `kind=judge`. This passes after
  Task 5 if the tasks use `copy_context`; it fails (empty `job_id`) if they do not. Confirm red by
  temporarily submitting without `copy_context().run`, then restore.
- [x] **Step 2: Make `tests/test_char_bible_node.py:932` order-free:** answer `mint_reference` by
  `char_id`. Expected value stays `4 + 3 + 2`.
- [x] **Step 3: Failing test (AC-17).** Two characters, `text_to_image` faked to wait on
  `threading.Barrier(2, timeout=2)`, judge faked to fail c0's first draw and pass everything else.
  Record events per character. Expected: both first draws in flight together; c0's events are
  `draw 1, judge 1, draw 2, judge 2` in that order; minted paths and `cost.image_count` equal the
  serial result (3 draws). Expected red: `BrokenBarrierError` from the serial loop.
- [x] **Step 4: Failing test (AC-21, edge-case row 2).** c1's draw raises a non-content-flag
  `RuntimeError` while c0's draw is still running (c0's fake sleeps 0.2 s, then returns). Expected:
  `char_bible` raises that `RuntimeError` only after c0's draw has finished, and the `_fal_event_sink`
  set in the test saw c0's `completed`. Use the real `providers.text_to_image` with `providers._fal`
  faked, so the sink fires.
- [x] **Step 5: Implement** in `char_bible`: build one callable per selected character (the same
  `_redraw_recorded` or `mint_reference` call as today, with the same `n` and `unchosen` list
  created beforehand in the main thread), run them through `copy_context().run` in a `with
  ThreadPoolExecutor(max_workers=len(selected))`, wait for all, then raise the first exception in
  `selected` order, else assemble `minted` and `draws_made` in `selected` order exactly as today.
  Rerun Steps 2 to 4: pass.
- [x] **Step 6: Failing test (AC-18).** In `tests/test_providers.py`: a sink allowing 1 attempt in
  total, written check-then-sleep(0.05)-then-increment like the corpus sink; two threads (each via
  `copy_context().run`) call `providers.text_to_image` with `_fal` faked. Expected: `subscribe`
  called once, the other call raises the sink's exception. Expected red: `subscribe` called twice.
- [x] **Step 7: Implement** a module lock in `providers` held around every sink call in `_run_fal`,
  so each event's check and count happen as one step for every sink (`run_job.image_event` and the
  corpus sink alike). Rerun: pass.
- [x] **Step 8: Failing test (edge-case row 4, AC-22 staleness).** Two characters; a fence (set on
  `providers._generation_fence`) that raises a local `BaseException` subclass once a flag is set;
  c0's fake `subscribe` sets the flag on return; both first draws wait on a `Barrier(2)`; judge fails
  every draw so each character would draw again. Expected: `subscribe` called exactly 2 times and
  `char_bible` raises the fence's exception. This should pass after Step 5; if it does not, the
  threads are not seeing the fence: fix that, never the test.
- [x] **Step 9: Rerun** `uv run pytest tests/test_char_bible_node.py tests/test_providers.py
  tests/test_consistency_check_node.py -q`. Expected: all pass.

---

### Task 7: Nothing else moved (AC-23 and the full suite)

- [x] **Step 1:** `git diff --stat main -- backend/pipeline/output_mod.py backend/pipeline/char_ref_mod.py backend/pipeline/input_gate.py`
  is empty (moderation untouched, AC-23). `uv run pytest tests/test_output_mod_node.py
  tests/test_char_ref_mod_node.py tests/test_graph.py -q` green.
- [x] **Step 2:** `uv run ruff check . && uv run pytest`. Expected: green apart from the documented
  skips and, on Windows without Pango, the 6 `test_pdf_export.py` failures. Paste the summary.
- [ ] **Step 3:** Commit and open a PR per repo practice (new behaviour → PR).

---

### Task 8: Measure the change (US-03, AC-09 to AC-11; AC-13 on the worker)

**Files:** modify `.scratch/ptd-pipeline-speed/issues/01-audit-run-time.md` (append `### After
US-04 and US-05`). Local only: `.scratch/ptd-pipeline-speed/runs/after/`.

- [ ] **Step 1:** After merge and redeploy, Task 4 Step 4 (memory and load on the real worker).
- [ ] **Step 2:** Owner approves the cost of 9 runs, roughly $4 to $7 (AC-11).
- [ ] **Step 3:** The same 3 stories as the baseline, 3 runs each, one at a time, reveal confirmed
  immediately, in the same hours of day as the baseline (AC-09). The owner submits.
- [ ] **Step 4:** Export logs and the two checkpoint queries for the 9 job ids; run
  `run_timing_report stages` and `calls`. Record beside the baseline: submit to reveal, reveal to
  finished, per-kind medians and totals, draws, redraws, failures (AC-10). Label *measured*, n=9.
  State plainly if the totals do not differ beyond the run-to-run spread; per-call medians and the
  reference phase are the expected places to see a change.

## End-to-end check

The audit file shows the baseline and the after-runs side by side from the same script, the same 3
stories and the same hours, with draws and redraws per book in the same range; and the test suite
proves that the same model answers give the same references, verdicts and chosen attempts.

## Spec trace

| Criterion | Where |
|---|---|
| AC-13 | Task 4 (and Task 8 Step 1 on the worker) |
| AC-14 | Task 2 |
| AC-15 | Task 3 |
| AC-16 | Task 1 |
| AC-17 | Task 6 Step 3 |
| AC-18 | Task 6 Steps 6 to 7 |
| AC-19 | Task 5 Step 2 |
| AC-20 | Task 5 Step 3.4, Task 6 Step 3 |
| AC-21 | Task 5 Step 3.1 to 3.3, Task 6 Step 4 |
| AC-22 | Task 6 Steps 1, 4, 7, 8 |
| AC-23 | Task 7 Step 1 |
| Edge: one character | Task 5 Step 4 (same path), existing single-subject tests |
| Edge: failure while another draws | Task 6 Step 4 |
| Edge: fal allows 2 at once | No code: extra draws queue at fal. Visible as `fal_queue_s` in Task 8 |
| Edge: job goes stale | Task 6 Step 8, Task 1 |
| AC-09 to AC-11 | Task 8 (baseline in part 1, Task 5) |
