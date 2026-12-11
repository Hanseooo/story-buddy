# 01 — Audit: where a run's time goes

**Status:** ready-for-agent
**Type:** research
**Progress:** open
**Blocked by:** None
**Phase:** [Post technical defense](../../post-technical-defense/map.md)

## Question

How long does a story take from submit to finished book, split by stage, and which causes account for
most of that time?

## Starting evidence (2026-10-25)

- Production records no per-stage timing. `jobs` has `created_at` and `updated_at`
  (`supabase/migrations/0001_jobs_table.sql`).
- The worker uses Langfuse (`backend/worker/run_job.py`). Span timings are a likely $0 source.
  *Inferred*, confirm what the traces hold.
- LangGraph checkpoints in Postgres may carry timestamps per step. *Inferred*.
- *Measured* (2026-10-11): 185 of 335 scene draws in the 30 synthetic books were redraws
  (`docs/capstone/research-changelog.md`).
- *Measured* (B6): 120 s primary-moderation timeouts happened 15+ times.
- Infrastructure: Northflank, Singapore, FastAPI web plus RQ worker plus Redis (`docs/TECH_STACK.md:42`).

## Candidate causes

Test each one against the data. None is assumed.

- Redraw loops (consistency retries, moderation redraws).
- Moderation timeouts, retries and false alarms that force redraws.
- Scenes running one after another.
- Provider queues and cold starts (fal, OpenRouter).
- Network distance between Singapore and the providers.
- Worker CPU (Presidio and spaCy are resident).
- Queueing when a whole class submits at once with one worker.
- Time the child spends at the reveal pause, which is human time. Report it separately from machine
  time.

## Edge cases the answer must cover

- A classroom burst of about 30 submissions at the end of a lesson.
- A run that resumes from a checkpoint after a crash.

## Done when

- A per-stage time breakdown on real runs, labelled *measured*, with run count and source.
- The causes ranked by share of time, with the ones the data could not test marked *inconclusive*.
- Options to shorten the top causes, each with tradeoffs, spend effect and any ADR it touches.
- Cost estimate and a go/no-go.

## Comments

## Answer

Researched 2026-12-11, $0. Labels: **measured** (counted from local files), **documented** (repo or vendor says so), **inferred**. No code changed, no hosted system queried.

### Conclusion

Redraws are the largest cause that can be sized, and scenes running one at a time is what makes them add up. A bigger Northflank plan is unlikely to speed up one story (inferred): the worker mostly waits on fal and OpenRouter. The owner can test that for under $1 of hosting.

**The first "Done when" item is not met.** No per-stage breakdown on real runs can be measured from local data. The export or log lines below would produce it.

**Go** for: timing instrumentation, then the experiment. **No-go** for buying a bigger plan as the fix before that measurement.

### What was measured

| Fact | Value | Source |
|---|---|---|
| Time between consecutive finished books, local corpus campaign | median 785 s (13 min), range 379 to 1448, n=18 | file times in `data/judge/corpus` |
| Same, all gaps under 2000 s (includes overlapping runs, so less clean) | median 705 s, n=32 | same |
| Scene draws | 545 for 254 scenes in 42 books; 291 (53%) are redraws; 6.0 scenes and 13 draws per book | `data/judge/corpus/runs/*/memory.json` |
| Pass rate by attempt | 1st 95/254 (37%), 2nd 32/161 (20%), 3rd 17/126 (13%) | same |
| Failure reasons across draws | different face 439, wrong body feature 216, wrong style 42, character absent 33, wrong clothing 9 | same |
| Characters per scene | 1.58 mean, so about 2.6 judge calls per draw, one after another | same; `pipeline/consistency_check.py` |
| What redraws bought (30 synthetic books) | in 71 scenes where a redraw shipped, a generator defect was removed on 8 and introduced on 9. One AI reviewer, provisional | documented: `docs/capstone/model-probes-2026-10.md`, "Stage-audit gate cuts" |

Limits of the time figures: the campaign ran in September 2026 on a local PC, in baseline mode, not on the Northflank worker. The interval includes image downloads and any failed story in between. The retry correction prompts changed on 2026-10-13, so today's redraw rate may differ.

Other documented timings: one redraw about 40 s, and a 7-scene production job used 500 s with 2 redraws (`docs/specs/scene-setting-and-subject-binding.md:220`). A 7-scene resume with retries passed 900 s and was killed (ADR-036). Text calls take about 42 s per story with Mistral (`model-probes-2026-10.md:130`).

### Causes ranked

| Rank | Cause | Share of time | Verdict |
|---|---|---|---|
| 1 | Redraws | About a third (inferred: 6.9 redraws x 40 s = 275 s of 785 s; two different sources) | largest sizeable cause |
| 2 | Scenes one after another (and references one after another) | Not a separate slice. It is the multiplier: the scene loop is most of the run (inferred) | confirmed in `pipeline/graph.py` |
| 3 | Sequential judge and moderation calls inside each draw | **inconclusive** | confirmed sequential in code; time not measured |
| 4 | Provider queues and cold starts | **inconclusive** | fal reports `inference_time`; we do not record it |
| 5 | Moderation timeouts and retries | **inconclusive** as a share. 120 s each, 15+ times in B6; a large tail when it happens | documented |
| 6 | Network distance | **inconclusive** | see region below |
| 7 | Worker CPU | Probably small (inferred) | in `teacher_review_v1` (the default) redaction runs in the web process at intake (`app/main.py:226-227`), and `input_gate` skips it in the worker |
| Separate | Class burst of 30 | Waiting time, not per-story speed. One worker, one job at a time: 30 x 13 min = about 6.5 hours (inferred) | `worker/run_worker.py`, ADR-033 |
| Separate | Reveal pause | human time | split with the logs below |

Provider tail risk: `CALL_TIMEOUT_SECONDS` is 120, fal's client timeout is 600, and the job deadline is 1800 s.

**Region.** `docs/TECH_STACK.md:42` and `docs/capstone/hardware_and_hosting.md` say Northflank **North America**, free tier (D-07, 2026-11-21). The "Singapore" line above and in the ptd map is stale, and `frontend/app/privacy/page.tsx` still says Singapore. The actual deployment was not checked (needs a login). The Supabase region is recorded in no tracked doc. If the database is in Asia and the worker in North America, every checkpoint and storage round trip crosses the Pacific. The owner should read both regions from the two dashboards.

**Resume after a crash.** The graph restarts at the last checkpoint. A scene image already in Storage is not paid for again (`generate_and_store`), but judge and moderation calls in the unfinished step repeat. `reveal` resume draws every scene inside one 1800 s window (ADR-036). Not timed.

### Measuring it: what the owner needs to export or add

1. **Existing, $0:** LangGraph checkpoints carry a `ts` per step and nothing in `backend/app` or `backend/worker` deletes them (inferred they are still there). In the Supabase SQL editor:

   ```sql
   select thread_id, metadata->>'step' as step, checkpoint->>'ts' as ts
   from checkpoints
   order by thread_id, (metadata->>'step')::int;
   ```

   Plus `select id, created_at, worker_finished_at, status from jobs;`. Step gaps give per-node time; the reveal gap is the human pause. Node names come from `graph.get_state_history`. Export only ids and times, no story text.
2. **Langfuse:** only baseline-mode jobs have traces. `teacher_review_v1`, the default since 2026-11-21, runs with no callbacks (`worker/run_job.py`). Older traces can be exported; current runs have none.
3. **Minimal instrumentation (a small code change, not made):** one log line per provider call in `providers.py` (`job_id, node, model, seconds, outcome, retries`), plus fal's queue and inference times. No prompts or text.

### Options

| Option | Expected effect (inferred) | Spend | Tradeoff | ADR |
|---|---|---|---|---|
| A. `MAX_SCENE_ATTEMPTS=2` | 126 of 545 draws gone (23%), roughly 2 minutes a book | saves about $0.09 a book | loses the 13% that pass on attempt 3 | ADR-037/046 keep it at 3: new ADR. Settable by env var (`app/config.py` is a `BaseSettings` field) |
| B. `MAX_SCENE_ATTEMPTS=1` | 291 draws gone (53%), perhaps 4 to 5 minutes | saves about $0.20 a book | loses the pages that pass on attempt 2; the audit's provisional data says redraws did not improve shipped pages | same, and ADR-010 |
| C. Run the judge calls in one draw concurrently (and the two image moderators) | a few seconds per draw, unmeasured | judge: none. Moderators: pays the backstop even when the primary flags | smallest change | judge: none, same node and results. Moderators: touches ADR-011's order |
| D. Draw character references concurrently | shortens submit to reveal | none | fal concurrency limit | ADR-028 behaviour kept; node-internal threads |
| E. Draw scenes in parallel | largest cut: toward the slowest scene instead of the sum | wasted draws after a flag | see below | new ADR over ADR-024 |
| F. Faster provider routing (`sort: throughput` or `latency`) for text and judge; shorter timeout on moderation | cuts the tail | price may rise | different providers may break strict schemas (seen in `model-probes-2026-10.md`) | none for sort; check ADR-002 |
| G. Fix the redraw cause (face and body mismatch) | fewer redraws without losing quality | probes cost money | research, uncertain; the Objective 4 judge did not help | per change |
| H. Bigger Northflank plan | probably none for one story | $0.07/h per 2 vCPU service | none beyond cost | none |
| I. More worker replicas | helps the class burst only | more hosting | each holds a direct database connection | ADR-033: database decision first |
| J. Better wait screen | no real speed, less felt wait | none | | `docs/specs/kid-flow-reader-and-wait-states.md` |

**Can scenes be drawn in parallel?** Yes in principle. `generate_scene` builds its prompt from the roster and canonical references only, never from the previous scene (documented in code). What changes:

- ADR-003 stays (still a deterministic graph). ADR-024 chose the sequential loop and rules out `Send` for now: needs a new ADR.
- ADR-011 still holds if every picture is moderated before a child sees it. But the loop stops spending at the first flag, and a parallel batch loses that: up to N-1 extra paid images.
- ADR-033: threads inside one job add no database connection. A batch node checkpoints less often; the Storage-exists skip avoids paying again.
- The image budget must be reserved before fanning out, because `check_image_budget` reads a count that updates between steps. `RECURSION_LIMIT` math, teacher-review holds, generation fences and context variables all need rework.
- fal gives new accounts 2 concurrent requests, rising with credit purchases to 40 [1]. With 2, the best case is about half the drawing time. Check the account's limit first.

Order: C and D, then measure; A or B as an owner decision; E only if still too slow.

### Experiment: before and after (proposed, nothing was run)

**Setup.** 3 fixed synthetic stories (short, medium, long) in a demo classroom. 3 runs each per arm, so 9 runs. Submit one at a time. Confirm the reveal immediately. Same day and hours for all arms. Add the log lines first.

| Arm | Change | Question |
|---|---|---|
| 1 baseline | none | where does time go |
| 2 plan | web and worker to `nf-compute-200` (2 vCPU, 4 GB) | does hardware matter |
| 3 config | old plan back, `MAX_SCENE_ATTEMPTS=2` on the worker | what does one fewer attempt save, and what does it cost in quality |

**Measure:** submit to reveal, reveal to finish (machine time), seconds per draw, seconds per judge, moderation and fal call, queue time, draws and redraws, failures, CPU and memory from Northflank's metrics. Compare per-call and per-draw medians, because redraw count varies randomly and 9 runs cannot separate small total-time differences. For arm 3, look at the 9 books side by side with arm 1.

**Cost.**

- Images: about 13 scene draws at $0.03 and a few reference draws at $0.02 per book, about $0.45 plus text and judge calls. The B6 campaign averaged $0.72 a book. 27 runs: about $12 to $20. Two arms: $8 to $13.
- Hosting: 2 services x $0.06667/h x 3 h = about $0.40 [2]. A payment method is required [2]. The current compute size of the services is not recorded; read it from the dashboard first.

**Revert.** Write down the current plan per service before changing it. Switch back in the service's resource settings, delete the env var, redeploy, and check `/health` and one job. Do it with no job in progress, because a plan change restarts the container (inferred). If the account moves from Sandbox to pay-as-you-go, check billing afterwards; switching back requires resources to fit the lower plan.

### Sources

1. https://fal.ai/docs/documentation/model-apis/faq ; queue states and `inference_time`: https://fal.ai/docs/documentation/model-apis/inference/queue
2. https://northflank.com/pricing
3. OpenRouter limits and routing: https://openrouter.ai/docs/api_reference/limits , https://openrouter.ai/docs/guides/routing/provider-selection
4. Scaling: https://northflank.com/docs/v1/application/scale/scale-on-northflank

## Second pass (deeper options)

Researched 2026-12-11, $0, read-only. Every provider call in `backend/pipeline`, `providers.py`, `app/config.py`, `app/main.py` (submit) and `worker/` was read. Labels as above: **measured** (run or counted here), **documented** (code, repo doc or vendor doc), **inferred**.

### Corrections to the first pass

1. **Worker CPU is not "probably small", and the reason given is incomplete.** RQ's `Worker` forks a new work horse for every job (`rq/worker/worker_classes.py:55-69`, rq 2.10.0, documented). The parent (`worker/run_worker.py`) imports only `app.config`, `app.db`, `redis` and `rq`, so each horse imports LangGraph, Langfuse, the pipeline and the SDKs from scratch. In `teacher_review_v1` (the default) every image moderation call runs `redact_pii` on the classifier's reasoning (`providers.py:1066`, `:1111`), so each horse also loads Presidio and spaCy at its first reference or scene check. **Measured** on the owner's PC (3 runs, warm disk, after the first): imports 2.4 s, Presidio load 1.6 s, so about 4 s per job. The first cold run took 8.3 s. A book is at least 2 jobs (submit to reveal, confirm to finish), plus 1 per tap. On a fractional Northflank vCPU this is likely several times longer (*inferred*; the free plan's size is not published: "Limited" on https://northflank.com/pricing).
2. **The teacher-review fence is a database cost nobody counted.** `run_job.fence()` calls `assert_current` (`app/moderation_hold.py:737`), which runs **3 sequential queries**. It runs on every stream chunk (`run_job.py:249`), and before and after every LLM call (`providers._bounded`) and every fal call (`providers._run_fal`). Rough count for a 6-scene book: about 40 super-steps x 2 chunks, plus about 140 provider calls x 2. That is roughly 220 fences, about 650 queries, plus the checkpoint writes for each of about 40 super-steps (*inferred* from the code). At 2 ms a round trip that is about 2 s. At 150 to 200 ms (worker in North America, database in Asia) it is **about 2 minutes**. The Supabase region is unrecorded. The backend ran in Singapore until 2026-11-21, so an Asian database is plausible (*inferred*). This is the cheapest high-value check in this file.
3. **Images go to the judge as base64 PNG, not by URL.** `consistency_check._data_uri` and `char_bible._data_uri` inline the bytes. `_run_fal` hardcodes `output_format: "png"`. **Measured**: reference PNGs have a median of 746 KB (n=40, 1024x768). The same images are 18 KB as WebP q82 and 88 KB as JPEG q90. One draw with 1.58 characters sends about 4 to 5 MB of base64 and first downloads the scene and each reference from Supabase again, although `generate_and_store` held the scene bytes moments earlier. Gemma 3 resizes every image to 896x896 anyway (https://huggingface.co/google/gemma-3-27b-it, documented). The judge corpus already stores scenes as WebP q82 (`finetune/build_corpus.py:340`), so a smaller format moves production closer to the research conditions, not further away (*inferred*).
4. **fal runs at default quality settings, and those are slow.** Our calls send no `num_inference_steps` and no `acceleration`. Documented defaults (fal OpenAPI, linked below): `fal-ai/qwen-image` (references) uses 30 steps with `acceleration: "none"`. `fal-ai/qwen-image-edit-2511` (scenes) uses 28 steps with `"regular"`. fal says `"high"` is "recommended for images without text", and `NEGATIVE_PROMPT` already bans text on every image.
5. **Options A and B redraw too broadly.** They cut redraws by count. The corpus shows that the failure cause predicts whether a redraw helps (**measured**, `data/judge/corpus/runs/*/memory.json`, 42 books, 288 failed attempts followed by another attempt):

   | Failed attempt's cause | n | Next attempt passed |
   |---|---|---|
   | Scene constraints only (contradictions) | 118 | 16 (14%) |
   | Identity only (same_character, anatomy, gating colour or body feature) | 84 | 25 (30%) |
   | Both | 86 | 8 (9%) |

   Of the 161 redrawn scenes, 34 shipped attempt 1 anyway. Same caveats as the first pass: the data is from September, and the correction prompts changed on 2026-10-13.
6. **Submit latency is missing from the first pass.** Before the job is even queued, `POST /storybooks` runs `redact_pii` twice plus `check_text(title)`: the primary, then the reasoning-model backstop (`gpt-oss-safeguard-20b`, up to 1024 tokens), one after the other (`app/main.py:224-242`). The worker's `input_gate` then runs primary then backstop again on the story. The text classifiers use their own client (30 s timeout, 2 SDK retries) outside `_bounded`, so one stall can cost about 90 s (documented, `providers.py:1018`).
7. **Webhooks will not speed anything up here.** `fal_client` 1.0.0 already polls every 0.1 s (`client.py:1517`, documented). A blocking worker gains nothing from a webhook. `sync_mode: true` (returns a data URI) saves only the CDN download, under 1 s.

### Typical 6-scene book: critical path (as built)

```
submit HTTP: redact x2 -> title primary -> title backstop -> insert -> enqueue
horse 1 start (imports ~2.4 s) -> input_gate: primary -> backstop
 -> analyze -> segment (text ~42 s together, documented)
 -> char_bible: ref c0 [draw -> judge] x1-3, THEN ref c1 [draw -> judge] x1-3   (serial)
 -> char_ref_mod: c0 primary -> backstop (Presidio load), THEN c1 primary -> backstop
 -> reveal: interrupt, horse exits                                    [human time]
horse 2 start (imports + Presidio again)
 -> per scene, 6 times in series:
      draw (sign refs -> fal queue -> CDN download -> Storage upload)
      -> judge: download scene + each ref -> identity c0 -> identity c1 -> composition (serial)
      -> [regenerate -> draw -> judge] x0-2   (2.15 attempts per scene, measured)
      -> output_mod: sign -> primary -> backstop
      every step: checkpoint write + fence (3 queries) per chunk and per call
 -> compose -> pages written once, at the end
```

Nothing overlaps after `input_gate`. The scene loop is about 13 draws and about 46 VLM calls in strict series (*inferred* from counts).

### Options ranked by expected seconds saved against effort and risk

Savings are *inferred* unless marked. "Rule" names what the option touches.

| # | Option | Seconds saved per book | Effort | Risk | Rule touched |
|---|---|---|---|---|---|
| 1 | **Check regions; if they differ, cut the fence to one query and run it only around paid calls, or move the worker to the database's region** | 0 if same region; **~60 to 120 s** if across the Pacific | $0 to check (two dashboards); fence change is one function | Low. The fence guards a stale generation, and one query can check the same three facts | Fence correctness (ADR-080 teacher review); ADR-033 unchanged |
| 2 | **Redraw only on identity failure; ship best-of on a constraints-only failure** | ~118 of 288 redraws gone (41%), **~110 s** (about 2.8 redraws x 40 s) | Small code, plus an ADR | Constraint quality: a constraints-only redraw passed 14% of the time | ADR-010, ADR-049, `regeneration-controller` spec: new ADR |
| 3 | **Pipeline the scenes 2 deep**: draw scene i+1 while scene i is judged and moderated | **~60 to 90 s** (judge plus moderation time on 5 of 6 scenes) | Medium-high | One wasted paid draw when scene i is flagged; budget must be reserved first | ADR-024 (new ADR); ADR-011 holds (every page moderated before display); ADR-025 D4 |
| 4 | **Draw both references concurrently** (first pass D) | **~30 to 60 s** off submit to reveal | Small (threads inside `char_bible`) | fal limit of 2 at once is exactly enough | ADR-028 behaviour kept |
| 5 | **Concurrent calls inside one draw**: identity judges and composition together (first pass C), and moderate each attempt **while** it is judged | ~5 to 15 s per draw, **~60 to 120 s** | Small to medium | Moderation billed on attempts that do not ship (cheap; classifier calls are not in `Cost`) | ADR-011: order inside moderation kept, primary flag still wins; no image reaches a child unmoderated |
| 6 | **`acceleration: "high"`** on both fal endpoints | Unknown. Documented only as "increases speed". Plausibly 3 to 10 s per draw, ~40 to 130 s | Two argument changes | Image quality and consistency drift; needs a probe (about 20 draws, under $1) | Same model ID, so `fal_image_model` is not swapped. Owner decision; flag to the research track because it changes the generator's output distribution |
| 7 | **Smaller judge payload and fewer downloads**: re-encode to WebP before base64 (Pillow 12.3 is installed), keep a per-horse cache of path to bytes | ~1 to 4 s per draw, ~20 to 50 s; more if the database is far | Small | Judge input changes encoding | Pre-registered judge baseline: model unchanged, input matches the corpus's WebP; owner should confirm with the Obj-4 track |
| 8 | **Preload in the RQ parent**: import `worker.run_job` and call `providers._presidio()` before `worker.work()`, so each fork inherits them | **~8 s measured locally** per book (4 s x 2 jobs), more on a small vCPU | ~3 lines | Parent memory grows by spaCy's size; ADR-032 came from out-of-memory crashes, so check memory headroom first | None |
| 9 | Run text primary and backstop concurrently (title at submit, `input_gate`) | ~2 to 6 s | Small | Pays the backstop when the primary flags | ADR-011 c order (flag still wins) |
| 10 | Reuse one OpenAI client and one fal client per process (new client and TLS handshake per call today) | ~5 to 15 s (about 70 calls) | Small | None known | `providers.py` only (Hard Rule respected) |
| 11 | Start reference c0 during `segment` (the protagonist is almost always present) | ~15 to 20 s | Medium | A wasted reference if c0 is in no scene | ADR-048 |
| 12 | Speculatively draw scene s0 during the reveal pause | Up to one scene (~60 s) of wall clock when the child pauses at least that long | High (a second job, fence and epoch handling) | Wasted draw on every "Draw again" or pencil use | ADR-029, ADR-024 |
| 13 | Show moderated pages as they finish (perceived speed only) | 0 machine time; first page several minutes earlier | Medium (frontend plus row writes) | A later flag fails a book whose pages the child has already seen | ADR-025's no-partial-book rule, teacher hold (ADR-080): **conflict gate** |
| 14 | `num_images: 2` on the first draw, keeping the better one | Saves a redraw round on about 60% of scenes, but each draw is slower | Medium | Doubles first-draw image spend | ADR-010 semantics |
| 15 | Lower resolution or fewer steps | Large on fal time | Trivial | Visible quality loss in a picture book | Not recommended |
| — | **Blocked:** 4-step Lightning LoRA for Qwen-Image-Edit-2511 (exists on Hugging Face and Replicate; fal has only a generic `/lora` endpoint) | Large | — | — | Hard Rule: the only sanctioned fine-tune or LoRA is the judge. Surface it; do not build it |
| — | **Unchanged:** a bigger plan (first pass H) helps only startup items 1 and 8. Item 8 removes most of that need for $0 | | | | |

### Recommended top 3

1. **Overhead with no quality trade-off: items 1, 8, 10 and the cache half of 7.** $0 to diagnose, no ADR, no change to any image or verdict. Proof: the US-02 timing lines plus a fence and checkpoint counter. Read both regions first. Then compare per-call medians and total machine time over the spec's 9-run design, against the baseline arm. Pass if submit to finish drops while draws per book and verdicts stay the same.
2. **Redraw gating by cause (item 2).** This is the largest lever with **measured** support: 41% of redraws, and those redraws passed 14% of the time. Proof: (a) $0 replay of the rule over all 42 corpus books, already partly done above: count the draws removed and the pages whose shipped attempt changes. (b) The 9-run experiment as a config arm, reporting draws per book, seconds, and the shipped pages side by side with the baseline. Needs an ADR first.
3. **Concurrency without extra images: items 4 and 5.** Same images, same verdicts, the same moderation before a child sees anything. Only the wall clock changes. Proof: the timing logs show the reference phase and the per-draw judge-plus-moderation span shrinking to the slowest call instead of the sum. Run a fixed-seed test of `consistency_check` and `output_mod` showing identical outputs to the serial version.

Next step if still too slow: item 6 (a probe of about $1, then an owner decision), then item 3 (ADR).

### Sources (second pass)

5. fal OpenAPI: https://fal.ai/api/openapi/queue/openapi.json?endpoint_id=fal-ai/qwen-image , https://fal.ai/api/openapi/queue/openapi.json?endpoint_id=fal-ai/qwen-image-edit-2511
6. fal model pages (pricing, acceleration guidance): https://fal.ai/models/fal-ai/qwen-image/llms.txt , https://fal.ai/models/fal-ai/qwen-image-edit-2511/llms.txt
7. fal queue (polling, webhooks, `inference_time`): https://fal.ai/docs/documentation/model-apis/inference/queue ; concurrency 2 rising to 40: https://fal.ai/docs/documentation/model-apis/faq
8. Gemma 3 input resolution: https://huggingface.co/google/gemma-3-27b-it
9. Lightning LoRA (blocked, for reference): https://github.com/ModelTC/Qwen-Image-Lightning
10. Northflank plans: https://northflank.com/pricing
