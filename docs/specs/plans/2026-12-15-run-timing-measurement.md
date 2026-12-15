# Run timing, part 1: measure a story's time

**Goal:** a per-stage baseline from records that already exist (US-01), one timing log line per AI
call (US-02), and a fair baseline set of runs (US-03), all before any speed fix ships.

**Source:** `docs/specs/run-timing.md`, US-01, US-02, US-03 (AC-01 to AC-12). Research:
`.scratch/ptd-pipeline-speed/issues/01-audit-run-time.md`, sections "Measuring it" and "Experiment".

**Next plan:** `docs/specs/plans/2026-12-15-run-timing-speedups.md` (US-04, US-05). It may not ship
until Task 5 below has recorded a baseline (spec US-04: "measured **before** US-04 and US-05 ship").

## Execution note

Follow the tasks in order. The spec governs acceptance. If the checkout disproves a step, verify the
discrepancy, record the smallest correction that keeps the spec's behaviour, and continue. A change to
agreed behaviour or scope needs the owner's decision: stop the affected task and name it. Tick a box
only after observing the check it names.

## Blockers

- **OD-01 (spec): test seams.** This plan uses the seams the spec proposes: provider functions
  called with `providers.OpenAI` and `providers._fal` faked, log records read with `caplog`. Get the
  owner's confirmation before Task 2. Tasks 1 and 3 do not depend on it.
- **Owner-only steps.** The Supabase SQL editor (Task 1), Northflank logs and deploys (Task 4) and
  submitting stories as a student (Task 5) need the owner's logins. Stop at each and hand it over.
- **Paid runs (AC-11).** Task 5 spends money. The owner approves the figure first.

## Constraints

- Lines never contain prompts, story text, names, image links, keys, the Qwen judge host, or
  exception messages (an HTTP error message can carry a host or a response body).
- Logging never changes a call's result or its exception (AC-04, AC-08).
- `backend/providers.py` stays the only module that names a vendor (AGENTS.md Hard Rules).
- No new dependency. Commands run from `backend/` with `uv run`.

## Facts checked in this checkout (2026-12-15)

- Every LLM call goes through `_chat` → `_one_answer` → `_fetch_completion` → `_bounded`
  (`providers.py:149`), except `classify_text_primary` and `classify_text_backstop`
  (`providers.py:1016`, `:1028`), which call the SDK directly with a 30 s timeout.
- `classify_image_primary` and `classify_image_backstop` call `judge()` (`providers.py:1064`,
  `:1109`). `moderation_backstop_image_model` equals `vlm_judge_model` by default
  (`app/config.py:35`, `:80`), so the model id alone cannot tell moderation from judging. The line
  needs a call kind.
- `_bounded` runs the SDK on a helper thread with `copy_context().run` (`providers.py:172`), so a
  `ContextVar` set by the worker is visible there. The fence (`_generation_fence`) already relies on
  this.
- fal: `fal_client` 1.0.0 `SyncClient.subscribe(..., on_queue_update=callback)` passes `Queued`,
  `InProgress` and `Completed` statuses. `Completed.metrics` holds what fal returns, "legacy apps
  might not return metrics" (`fal_client/client.py:677-706`). fal returns no queue-time field: queue
  time is measured by us as seconds until the first status that is not `Queued`. This is a small
  deviation from the spec's "fal's own queue time"; inference time is fal's own.
- `FalClientTimeoutError` subclasses `TimeoutError` (`client.py:613`).
- Worker logging is `logging.basicConfig(level=logging.INFO)` (`worker/run_worker.py:139`), so a line
  looks like `INFO:providers:provider_call ...`.
- Worker entry points: `run_storybook_job`, `resume_storybook_job`, `run_review_storybook_job`
  (`worker/run_job.py`), `run_page_pencil` (`worker/page_pencil.py:28`).
- Checkpoints: `langgraph-checkpoint-postgres` 3.1.0. `CheckpointMetadata` holds `source`, `step`,
  `parents`, `run_id`. It no longer holds `writes` (`langgraph/checkpoint/base/__init__.py:783`).
  A checkpoint carries `updated_channels` (`:121`). Whether the stored JSON in production holds it,
  and whether its `branch:to:<node>` entries name the next node, is *inferred*: Task 1 finds out.
- `backend/finetune/corpus_synthetic.json` holds 30 synthetic stories of 144 to 164 words. Length in
  words does not separate short from long. Scene count does (Task 5).

## Log line format (shared by Tasks 2 to 5)

One line per public AI call, logger `providers`, level INFO:

```
provider_call job_id=<id or empty> kind=<kind> model=<model or endpoint> seconds=<0.000> outcome=<completed|failed|timed_out> retries=<int> fal_queue_s=<0.000 or empty> fal_inference_s=<0.000 or empty>
```

| Public function | `kind` | `model` |
|---|---|---|
| `structured_text` | `text` | resolved text model |
| `judge` | `judge` | resolved judge model, or the Qwen model id from `judge_options()` |
| `judge_with_metadata` | `judge_eval` | resolved model |
| `classify_text_primary` / `_backstop` | `text_moderation_primary` / `text_moderation_backstop` | the setting's model |
| `classify_image_primary` / `_backstop` | `image_moderation_primary` / `image_moderation_backstop` | the setting's model |
| `text_to_image` / `edit_image` | `image_draw` / `image_edit` | the fal endpoint |

- **Outermost call wins.** `classify_image_*` calls `judge`. While a call is being timed, a nested
  timed call adds nothing and logs nothing, so one moderation check is one line.
- `outcome`: `timed_out` for `TimeoutError` (covers `_bounded` and fal), `httpx.TimeoutException`
  and `openai.APITimeoutError`; `failed` for any other exception; else `completed`.
- `retries`: retries the app itself makes and counts. `_chat`'s schema re-ask, the 200-with-error
  re-asks in `_parse_retrying_error_bodies`, `_run_fal`'s content-flag re-asks and
  `_download_image`'s retries. The SDK's own `MAX_RETRIES` are invisible to the app and not counted.
- Calls outside a worker job (the submit endpoint's `check_text`) log `job_id=` empty.
- `qwen_judge_models()` and `upload_reference()` are not story AI calls and log nothing.

---

### Task 1: Baseline from existing checkpoints (US-01, AC-01, AC-02)

Outcome: the audit file gains a per-stage breakdown labelled *measured* (or *inconclusive*), with run
count and date range, and reveal waiting reported as human time.

**Files:**
- Create: `backend/scripts/run_timing_report.py` (subcommand `stages`)
- Create: `backend/tests/test_run_timing_report.py`
- Modify: `.scratch/ptd-pipeline-speed/issues/01-audit-run-time.md` (append a `### Baseline from checkpoints` section under `## Answer`)
- Local only, never committed: `.scratch/ptd-pipeline-speed/runs/baseline-checkpoints/checkpoints.csv` and `jobs.csv`

**Interface produced:** `python -m scripts.run_timing_report stages <checkpoints.csv> <jobs.csv>`
prints a Markdown table: stage, runs, median seconds, total seconds; then run count, first and last
date, and the human-wait rows (`reveal`, `moderation_review`) apart from machine stages. Task 5 and
the next plan reuse it.

- [ ] **Step 1: Owner exports the data.** Hand the owner these read-only queries for the Supabase SQL
  editor. Export each result as CSV into the local folder above. No story text is selected.

  ```sql
  select thread_id, (metadata->>'step')::int as step, metadata->>'source' as source,
         checkpoint->>'ts' as ts, checkpoint->'updated_channels' as updated_channels
  from checkpoints
  where checkpoint_ns = ''
  order by thread_id, checkpoint->>'ts';
  ```
  ```sql
  select id, created_at, worker_finished_at, status, moderation_mode,
         image_count, regen_count, scenes_total
  from jobs;
  ```

- [ ] **Step 2: Inspect before parsing.** Open the first 20 checkpoint rows. Record whether
  `updated_channels` is filled and whether it holds `branch:to:<node>` entries. If it is empty for
  most rows, the stage cannot be identified: skip to Step 6 and write *inconclusive* (AC-02).

- [x] **Step 3: Failing test.** (red: `ModuleNotFoundError`; mutation of the human-stage set also reds it) In `tests/test_run_timing_report.py`, write two hand-made CSV
  strings to `tmp_path` and call `main(["stages", checkpoints, jobs])`, capturing stdout.
  Main path: one thread, four checkpoints at `ts` 10:00:00, 10:00:30 (`["branch:to:analyze"]`
  on the first), 10:00:40 (`["branch:to:reveal"]` on the second), 10:05:40, where the third row's
  channels are `["branch:to:generate_scene"]`. Expected, worked by hand: `analyze` 30 s machine,
  `reveal` 10 s reported under human wait, `generate_scene` 300 s machine; `runs: 1`.
  Failure path: every `updated_channels` empty → output contains `inconclusive` and no stage table.
  Run `uv run pytest tests/test_run_timing_report.py -q`. Expected red: `ModuleNotFoundError: No
  module named 'scripts.run_timing_report'`.

  Note: map the gap after a checkpoint to the node in its `branch:to:` entry. Before trusting that
  mapping, compare it with one real thread from Step 2 against `graph.get_state_history` order in
  `pipeline/graph.py`. If they disagree, fix the mapping and the test's hand-worked values together,
  and record why in the audit.

- [x] **Step 4: Implement** `stages` with `csv` and `statistics` from the standard library. Treat the
  gap ending in an `interrupt` resume as human time for `reveal` and `moderation_review`. Read only
  the columns listed in Step 1.

- [x] **Step 5: Rerun** the test file. Expected: 2 passed (observed: passed; ruff clean). Then `uv run ruff check .` clean.

- [ ] **Step 6: Run on the export and record.** `uv run python -m scripts.run_timing_report stages
  ../.scratch/ptd-pipeline-speed/runs/baseline-checkpoints/checkpoints.csv
  ../.scratch/ptd-pipeline-speed/runs/baseline-checkpoints/jobs.csv`. Paste the table into the
  audit file with the label *measured*, the run count and date range, the command, and the limits
  (checkpoints show node time, not call time; jobs mix baseline and `teacher_review_v1` modes;
  report the two separately if both are present). If Step 2 failed, write *inconclusive* and why.

---

### Task 2: Time each provider call (US-02, AC-03, AC-04, AC-06, AC-07, AC-08)

OD-01 confirmed by the owner 2026-12-15 as written. **Done:** 8 new tests red, then `tests/test_providers.py` 104 passed. Deviations: `judge_with_metadata`'s own schema re-ask also calls `_note_retry` (it is an app retry); the judge's Qwen route resolves its model with `judge_options()` before timing.

Outcome: every public AI call in `providers.py` logs exactly one `provider_call` line in the format
above.

**Files:**
- Modify: `backend/providers.py`
- Modify: `backend/tests/test_providers.py` (append tests at the end, reuse `_fake_completion`,
  `_Caption`, the `patch("providers.OpenAI")` and `patch("providers._fal")` patterns already there)

**Interface produced:**
- `providers.job_scope(job_id: str)`: a context manager that sets a module `ContextVar` holding a
  small per-job object (for now only `job_id`). The next plan adds client and image caches to the
  same object. Outside a scope, everything behaves as today.
- A private timing context manager used by each public function in the table, and a private
  `_note_retry()` that the existing retry sites call.

- [ ] **Step 1: Failing tests** (each reads `caplog` records from logger `providers` whose message
  starts with `provider_call`):
  1. AC-03: inside `providers.job_scope("job-1")`, `providers.structured_text("prompt", _Caption)`
     with `parse` returning `_fake_completion(_Caption(caption="hi"))`. Expected: exactly one line,
     containing `job_id=job-1`, `kind=text`, `outcome=completed`, `retries=0`, and a `seconds=` value
     that parses as a float ≥ 0.
  2. AC-04: `parse.side_effect = TimeoutError("x")`. `_bounded` re-raises it as today
     (`providers.py:175-180`). Expected: `pytest.raises(TimeoutError, match="did not answer within")`,
     unchanged from before, and one line with `outcome=timed_out`. A second case with
     `parse.side_effect = RuntimeError("boom")` expects `RuntimeError("boom")` and `outcome=failed`.
  3. AC-06: prompt `"Maya walks her dog Biscuit to the park."`. Expected: no `provider_call` line
     contains `Maya`, `Biscuit` or `park`.
  4. Outermost wins: `providers.classify_image_primary("data:image/png;base64,AAAA")` with `OpenAI`
     faked to return a parsed `_ImageSafetyVerdict`-shaped completion
     (`'{"safety_reasoning":"ok","is_safe":true}'`). Expected: one line, `kind=image_moderation_primary`.
  5. Retries: the existing re-ask setup of `test_a_schema_violating_answer_is_re_asked_once`
     (first `parse` raises a schema `ValidationError`, second succeeds). Expected: one line, `retries=1`.
  6. fal with metrics: fake `fal.subscribe` whose `side_effect` calls
     `kwargs["on_queue_update"](fal_client.InProgress(logs=None))`, then
     `kwargs["on_queue_update"](fal_client.Completed(logs=None, metrics={"inference_time": 3.25}))`,
     and returns `{"images": [{"url": "https://fal.example/x.png"}]}`; `providers.httpx.get` returns
     `MagicMock(content=b"png")`. Call `providers.text_to_image("a fox")`. Expected: one line with
     `kind=image_draw`, `fal_inference_s=3.250`, a non-empty `fal_queue_s`, `outcome=completed`.
  7. AC-07: the same, but `subscribe` returns without calling `on_queue_update`. Expected: returns
     `b"png"`, line has `fal_queue_s=` and `fal_inference_s=` empty.
  8. AC-08: patch `providers._log` with a `MagicMock` whose `info` raises `RuntimeError`. Expected:
     `structured_text` still returns `_Caption(caption="hi")`.

  Run `uv run pytest tests/test_providers.py -q -k "provider_call or job_scope"` (name the tests so
  this selects them). Expected red: `AttributeError: module 'providers' has no attribute
  'job_scope'` for 1, and no matching records for the rest.

- [ ] **Step 2: Implement.**
  - `job_scope` and the per-job object, next to `_generation_fence` at the top of the file.
  - The timing context manager: reads `time.perf_counter()`, holds `retries`, `fal_queue_s`,
    `fal_inference_s` on a per-call record kept in a second `ContextVar`; if a record is already
    active it yields that record and logs nothing (outermost wins). On exit it maps the exception
    type to the outcome, re-raises unchanged, and emits the line inside `try: ... except Exception:
    pass` (AC-08). Never format the exception.
  - Wrap the bodies of the nine public functions in the table. `classify_image_*` wrap around their
    `judge()` call.
  - `_note_retry()` at: `_chat`'s re-ask (`providers.py:436`), the re-ask loop in
    `_parse_retrying_error_bodies` (`:400`), `_run_fal`'s `continue` after a content flag (`:640`),
    `_download_image`'s retry (`:582`). `_parse_retrying_error_bodies` runs on `_bounded`'s thread;
    the record is a shared mutable object, so the count still reaches the caller.
  - `_run_fal`: pass `on_queue_update` to `subscribe` and fill the record from the first
    non-`Queued` status and from `Completed.metrics.get("inference_time")`.
  - `upload_reference` and `qwen_judge_models` stay unwrapped.

- [ ] **Step 3: Rerun** the selection. Expected: all pass. Then the whole file,
  `uv run pytest tests/test_providers.py -q`: no existing test changes or fails (the new
  `on_queue_update` kwarg must not break `test_edit_image_passes_references_and_seed_and_returns_bytes`,
  which compares `arguments` only).

---

### Task 3: Carry the job id from the worker (US-02, AC-05 partly)

Outcome: provider calls made while a worker job runs log that job's id.

**Done:** red (`job_id=` empty), then green with `providers.job_scoped`, a decorator over the four entry points (less indentation than wrapping each body). `test_run_job.py`, `test_run_worker.py`, `test_providers.py`: 155 passed.

**Files:**
- Modify: `backend/worker/run_job.py`, `backend/worker/page_pencil.py`
- Modify: `backend/tests/test_run_job.py`

- [ ] **Step 1: Failing test.** In `tests/test_run_job.py`, reuse `_fake_supabase()` and
  `_fake_graph()`. Make the fake graph's `stream` side effect call
  `providers.structured_text("p", _Schema)` once (with `providers.OpenAI` patched to return a parsed
  completion) and then yield nothing. Run `run_storybook_job("job-42")`. Expected: one `provider_call`
  record containing `job_id=job-42`. Run `uv run pytest tests/test_run_job.py -q -k job_id`.
  Expected red: the line has `job_id=` empty.

- [ ] **Step 2: Implement.** Enter `providers.job_scope(job_id)` for the whole body of
  `run_storybook_job`, `resume_storybook_job`, `run_review_storybook_job` and `run_page_pencil`.
  `run_storybook_job` delegates to `run_review_storybook_job`; a nested scope with the same id is
  harmless.

- [ ] **Step 3: Rerun** that selection, then `uv run pytest tests/test_run_job.py tests/test_run_worker.py -q`.
  Expected: all pass.

AC-05 (helper threads): `pipeline/input_gate.py` already runs `classify_text_primary` on its own pool
thread with `copy_context().run`. `tests/test_input_gate_node.py`
`test_primary_classifier_line_on_the_pool_thread_carries_the_job_id` covers it (red with `job_id=`
empty when the copy is removed). The next plan, Task 6, Step 1, covers the threads it adds.

---

### Task 4: Ship the timing lines and see one real job

Outcome: a real worker job's logs show the lines; the free baseline is recorded.

- [x] **Step 1:** (ruff clean; 1739 passed, 179 skipped, 6 failed = the documented `test_pdf_export.py` WeasyPrint failures) `uv run ruff check . && uv run pytest` from `backend/`. Expected: green except the
  documented skips and, on Windows without Pango, the 6 `test_pdf_export.py` failures (AGENTS.md).
  Paste the summary line.
- [ ] **Step 2:** Commit and open a PR per repo practice. After merge, the owner confirms the
  Northflank worker redeployed.
- [ ] **Step 3:** The owner submits one story in the demo classroom and confirms the reveal. The owner
  (or the agent, after the owner logs in) exports that window of worker logs to
  `.scratch/ptd-pipeline-speed/runs/smoke/worker.log` (local only). Check: every `provider_call`
  line has the job id, a kind from the table and an outcome; `grep -c provider_call` is non-zero; a
  search for the story's character names in those lines finds nothing (AC-06 on the real artifact).

---

### Task 5: Baseline runs for a fair comparison (US-03, AC-09 to AC-12)

Outcome: 9 measured baseline runs, recorded, before the next plan ships.

**Files:**
- Modify: `backend/scripts/run_timing_report.py` (add subcommand `calls`)
- Modify: `backend/tests/test_run_timing_report.py`
- Modify: `.scratch/ptd-pipeline-speed/issues/01-audit-run-time.md` (append `### Baseline runs`)
- Local only: `.scratch/ptd-pipeline-speed/runs/baseline/` (`worker.log`, `checkpoints.csv`, `jobs.csv`)

**Interface produced:** `python -m scripts.run_timing_report calls <worker.log> [--jobs id,id,...]`
prints, per kind: calls, median seconds, total seconds, failures, time-outs; and per job: draws
(`image_draw` + `image_edit` lines), failed calls. Lines that are not `provider_call` are ignored.

- [ ] **Step 1: Choose the 3 stories.** From the local September corpus
  (`data/judge/corpus/runs/*/memory.json`), take the scene count of each `syn-*` story and pick the
  fewest, the median and the most scenes. Record the 3 ids and their scene counts. The texts come
  from `backend/finetune/corpus_synthetic.json`. The owner confirms the 3 ids.
- [ ] **Step 2: Cost approval (AC-11).** Ask the owner to approve 9 runs at roughly $4 to $7
  (spec AC-11). Do not submit before a yes.
- [x] **Step 3: Failing test for `calls`.** (red: invalid choice 'calls') Hand-written log text: three `provider_call` lines for
  `job-1` (`kind=judge seconds=2.000`, `kind=judge seconds=4.000 outcome=failed`,
  `kind=image_edit seconds=30.000`) plus one unrelated `INFO:pipeline.consistency_check:...` line.
  Expected by hand: `judge` 2 calls, median 3.0, total 6.0, failures 1; `image_edit` 1 call, median
  30.0; `job-1` draws 1. Run `uv run pytest tests/test_run_timing_report.py -q`. Expected red: no
  `calls` subcommand.
- [x] **Step 4: Implement** `calls`, rerun, expect pass; `uv run ruff check .` clean.
- [ ] **Step 5: Run the 9 (AC-09).** One at a time, in one sitting, each story 3 times, reveal
  confirmed immediately. The owner submits (login wall). Note each job id and the hours.
- [ ] **Step 6: AC-12, only if the owner chooses a hardware arm.** Record the current Northflank plan
  of each service first. Change with no job running. Revert afterwards, then check `/health` and
  one job. Skip if no hardware arm is run, and say so in the record.
- [ ] **Step 7: Report (AC-10).** Export the worker log and the two Task 1 queries filtered to the 9
  job ids. Run `stages` and `calls`. Record in the audit file: submit to reveal and reveal to finished
  per run (`stages` does not give these yet: it sums gaps per stage. Add a per-run table from
  `created_at`, the reveal checkpoints and `worker_finished_at` once Task 1 Steps 2 and 3 confirm the
  export's shape), seconds per call kind with medians beside totals (from `calls`), draws, redraws
  (`regen_count`), failures, and the hours. Label it *measured*, n=9. This is the baseline the next
  plan compares against.

## End-to-end check

After Task 5: the audit file holds the checkpoint baseline (or *inconclusive* with the reason) and the
9-run baseline, both labelled with source, run count and dates; and one real job's log lines carry
its job id with no story text. Nothing in this plan changes an image, a verdict or a moderation
result.

## Spec trace

| Criterion | Where |
|---|---|
| AC-01, AC-02 | Task 1 |
| AC-03, AC-04, AC-06, AC-07, AC-08 | Task 2 |
| AC-05 | Task 3 (worker id); input_gate pool thread test; new threads: speedups plan Task 6 |
| AC-09 to AC-12 | Task 5 |
| OD-01 | Blockers |
| OD-02 | Not in this plan: decided from Task 5's numbers |
