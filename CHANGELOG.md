# Changelog

What changed in the repository, one entry per merged PR or direct main update, newest first. The baseline at the bottom
is `main` as it stood before PR #101.

**How to add an entry.** In the PR itself, add a section at the top: the PR number and date, the
issues it closes or refers to, and what changed under Code, Docs and Checks. Sub-issues of the
defense-prep audit ([#102](https://github.com/Hanseooo/story-buddy/issues/102)) each add one when
their PR merges.

**What does not go here.** What a change means for the paper (findings, deviations, limitations)
goes in [`docs/capstone/research-changelog.md`](docs/capstone/research-changelog.md). Link to it
instead of repeating it.

---

## Run timing, part 2: remove repeated work and run independent calls together · 2026-12-15

Branch `feat/run-timing-speedups`, PR number pending. Spec `docs/specs/run-timing.md` (US-04,
US-05), plan `docs/specs/plans/2026-12-15-run-timing-speedups.md`. Not to merge before the part 1
baseline is in `.scratch/ptd-pipeline-speed/issues/01-audit-run-time.md`.

**Deploy:** backend and worker only. No migration. Before deploying, the owner checks the worker's
memory headroom (AC-13, ADR-032). Rollback: redeploy the previous worker.

### Code

- **`moderation_hold.assert_current`.** One query instead of three; refuses the same cases.
- **`providers.py`.** Inside a job, model and fal clients are built once per setting, and images the
  job uploaded or downloaded are kept for judging. Every fal event reaches the sink under one lock.
- **`consistency_check`.** Each subject's identity check and the scene-constraint check run together.
- **`char_bible`.** Different characters' references are drawn together; one character's redraws
  stay in order.
- **Worker.** `run_worker.preload()` loads the pipeline and spaCy in the parent before forking.

### Costs

- After one identity check fails, the other subjects' checks still run (serial code skipped them).
- The job process holds every image it touched until the job ends.
- A call `_bounded` abandons keeps one connection of the shared client busy until it ends.

### Checks

- `uv run ruff check .` clean. `uv run pytest`: 1759 passed, 186 skipped, 6 failed (the documented
  `test_pdf_export.py` WeasyPrint failures on Windows).
- Unverified: `tests/test_staleness_check.py` (AC-16) skips without `TEST_MODERATION_DB_URL`; AC-13
  needs the Linux worker.

---

## Run timing, part 1: measure a story's time · 2026-12-15

Branch `feat/run-timing-measurement`, PR #150. Spec `docs/specs/run-timing.md` (US-01 to
US-03), plan `docs/specs/plans/2026-12-15-run-timing-measurement.md`.

**Deploy:** backend and worker only. No migration. Rollback: redeploy the previous worker.

### Code

- **`providers.py`.** Every public AI call logs one `provider_call` line: job id, kind, model, seconds,
  outcome, app-level retries, and fal queue and inference seconds. The line holds no prompt, story
  text, url, key or exception message. A logging failure never changes a result or an exception.
- **Worker.** `run_storybook_job`, `resume_storybook_job`, `run_review_storybook_job` and
  `run_page_pencil` run inside `providers.job_scope`, so the lines carry the job id.
- **`scripts/run_timing_report.py`.** `stages` reads exported checkpoints; `calls` reads a worker log.

### Docs

- fal returns no queue-time field, so `fal_queue_s` is ours: seconds until the first status that is
  not `Queued`. `fal_inference_s` is fal's own `inference_time`.

### Checks

- `uv run ruff check .` clean. `uv run pytest`: 1739 passed, 179 skipped, 6 failed (the documented
  `test_pdf_export.py` WeasyPrint failures on Windows).

---

## Story rights: teacher agreement and reset date · 2026-12-12

Branch `feat/story-rights`, PR number pending. Spec `docs/specs/story-rights.md`, ADR-088.

**Deploy:** apply `0035` by hand and ship backend and frontend together. Once applied, every teacher
is gated until they accept. Rollback: re-run `auth_role()` from `0021` and redeploy the previous
backend and frontend.

### Code

- **Migration `0035`.** Agreement versions and acceptances, a teacher clause in `auth_role()`, and
  `profiles.password_reset_at`.
- **Backend.** Unaccepted teachers get `403 teacher_agreement_required`. New
  `POST /me/teacher-agreement`.
- **Frontend.** New `/teacher-agreement` page and middleware redirect, a reread link in teacher
  settings, the last reset date in student settings, and updated terms and privacy pages.

---

## UI audit round 2, batch 5: Books responsive and polish · 2026-11-26

Branch `fix/ui-audit-2`, PR number pending. Ticket `.scratch/ui-audit/issues/06-books-responsive-polish.md`.

### Code

- **Books tabs.** The four tabs scroll in one row instead of wrapping, and the chosen tab scrolls
  into sight. The loading skeleton draws four tabs (C6).
- **Books list.** The table starts at `md` (768px), with cards below it (C7). A "Didn't finish" row
  wraps at 320px (C10).
- **Book page.** A story still being made or waiting for characters shows a Bookshelf back link
  above its loading view (D4).
- **Reader and making screen.** The decorative blurred blobs are gone (D5).
- **Press feedback.** Teacher Books, Needs your help and roster controls, and the kid reader and
  making-screen controls, press in with the repo's existing `active:scale-[0.98]` press (D6).
- **Shelf.** The in-flight badge says "Making..." instead of "Writing..." (D7).

### Checks

- Frontend: 1271 tests pass (4 new, each seen red first; 2 shelf expectations changed for D7). Lint
  and typecheck clean apart from the known `lib/signedUrls.test.ts:106` error. Not driven in a
  browser.

---

## UI audit round 2, batch 4: magic pencil and picture choices · 2026-11-26

Branch `fix/ui-audit-2`, PR number pending. Ticket `.scratch/ui-audit/issues/05-magic-pencil-ux.md`.

### Code

- **Old and New.** The page pencil and reveal pencil choices show the old and new pictures at 4:3,
  labelled, through one shared `components/OldNewPictures.tsx`. They sit side by side once the
  choice is 28rem wide and stack on a phone (B3, A10). In the reader the choice takes a full-width
  row of the card instead of the text column. On the reveal the card widens while the choice is
  open, and the New picture offers Try again.
- **Reader.** The page picture shows "Drawing your change…" while a change draws (B4). Only a press
  on the picture starts a swipe, and the picture is not natively draggable (B5). Below `lg` the
  arrows sit under the card, and a disabled arrow does not press in (B6).
- **Reveal.** Other versions stays visible. Magic pencil and the trait chips with Redraw sit behind
  one **Change this picture** disclosure that keeps its open state across a redraw and keeps the
  typed words when it closes (B9).

### Docs

- `magic-pencil.md` AC-06 and its traceability row describe the disclosure.
  `kid-flow-reader-and-wait-states.md` Controls describes the arrows and the picture-only swipe.

### Checks

- Targeted reader and reveal tests pass; the swipe test drives a real framer-motion drag. Not
  driven in a browser.

---

## UI audit round 2, batch 3: teacher held-story screen · 2026-11-26

Branch `fix/ui-audit-2`, PR number pending. Ticket `.scratch/ui-audit/issues/04-held-story-redesign.md`.

### Code

- **Held story.** The header and its Back stay pinned while the story scrolls. The Decision region is
  pinned to the bottom on phones (at most 45dvh) and is a sticky side panel at `lg`. Scroll padding
  keeps focused rows clear of both (C2).
- **Actions.** One filled primary per view. Stop this story is outlined in red with dark text on the
  screen and filled red in its confirm. These controls use the DESIGN §7 focus ring (C1).
- **Evidence.** The classifier explanations and captured settings version stay in view. Model IDs,
  instruction and policy versions and the raw classifier records sit in a closed **Technical
  record** that stays in the page (C3, ADR-080).
- **Queue.** Loading shows a skeleton in the row's shape. Review criteria show on the queue, even
  when it is empty, and once inside each held story (C5, ticket 13).

### Docs

- `moderation-stack.md` §1506 describes the Technical record and where Review criteria show.

### Checks

- Targeted Books tests pass. Not driven in a browser.

---

## UI audit round 2, batch 2: shared picture box · 2026-11-26

Branch `fix/ui-audit-2`, PR number pending. Ticket `.scratch/ui-audit/issues/03-shared-picture-box.md`.

### Code

- **Picture box.** New `components/PictureBox.tsx`: a fixed 4:3 box that pulses while the link is
  signed and the picture loads, fades in, and on a broken or missing link shows "Picture didn't load"
  with a 44px Try again. Try again drops the cached link (`forgetSignedUrls`) and signs it again.
- **Teacher books.** Book cards and table thumbs use it, so a thumb that cannot be signed no longer
  pulses forever (A1, A2). Cards and thumbs are 4:3 (A8), and the card meta ellipsizes long titles
  (C11). The card button now covers the card with its `::after`, since Try again cannot sit inside
  it; Try again in a table row does not open the book.
- **Gallery.** Every cover, baseline or teacher-review, goes through `GuardedCover` on the box at 4:3,
  with its failed text above Try again (A5, A6). The card link covers the card the same way, so
  tapping a cover still opens the book. The skeleton has the real card's title and avatar rows (A7).
- **Needs your help.** A held picture loads in a reserved 4:3 box, so the decision controls do not
  jump (A9).

### Docs

- `image-loading-ux.md` §5.9: "No new shared component" struck through and superseded by owner
  decision Q1.

### Checks

- Frontend: 1258 tests pass (10 new, each seen red first). Lint and build clean. Not driven in a
  browser.

---

## UI audit round 2, batch 1: bug fixes · 2026-11-26

Branch `fix/ui-audit-2`, PR number pending. Batch 1 of `.scratch/ui-audit/issues/02-audit-round-2.md`.

### Code

- **Reader.** Pages view reads the story text again: the caption is no longer `aria-hidden`, and the
  picture inside the "bigger" button has an empty alt (B1). The change confirms say "Use the new
  picture" / "Use this picture" and "Go back", so "Keep" never means the old picture (B2).
- **Teacher shell.** A Settings gear link below `sm`, and a 44px log-out target (D1).
- **Books review.** A signing failure or a broken page shows "A page didn't load" with Try again
  instead of loading forever, on approved books too. Try again drops only the broken pages' cached
  links (`forgetSignedUrls`), re-signs only those, keeps loaded pages loaded, and moves focus to the
  retried page. Every page loads on open, and Share with class stays off with "Loading pages N of M"
  until all have loaded (A3, A4). The Review button signs once (C8). The toast waits while hovered
  or focused, also when it appears under the pointer, and the save-failed toast says Try again (C9).
- **Motion.** The last card entrance starts by 0.4s and lands by about 0.65s, hover lifts 2px in 0.15s without scale or bounce, and the
  shelf's paused and held badges no longer bounce (D2, D3).

### Docs

- `kid-flow-reader-and-wait-states.md` §4.3: in Pages view the caption is now the read text; Scroll
  view is unchanged.

### Checks

- Frontend: 1248 tests pass (10 new, each seen red first). Lint and build clean. Motion not driven in
  a browser.

---

## UI audit review fixes and cast picture reload · 2026-11-26

PR [#145](https://github.com/Hanseooo/story-buddy/pull/145). Fixes from the two-axis review of UI audit batches 1-4, plus one cast-screen bug.

### Code

- **Focus ring.** Batch 1's unlayered navy band (`globals.css`) replaced the yellow ring on every
  control styled `focus-visible:outline-none focus-visible:ring-*` (13 files), leaving navy on
  cobalt. Those controls now show their yellow ring with the navy band outside it.
- **Sign-up.** Drops the native `minLength`: a real browser blocked the submit with its own tooltip,
  so the inline 8-character error never showed. `lib/password.ts` stays the one source of the rule.
- **Dialogs.** `ConfirmDialog` is named by its title. The two `/write` dialogs and the two book-page
  change confirms keep a 16px gutter at 360px instead of running edge to edge.
- **Cast screen.** The paused reveal reloaded every picture whenever a refetch (tab return,
  realtime UPDATE) handed back the same reveal as a new object, blanking the pictures and disabling
  every control. It now reloads only when a character's `char_id` or `image_path` changes.

### Checks

- Frontend: 1238 tests pass (2 new, each seen red first; the sign-up length test now guards against the
  attribute, seen red with it). Lint and build clean. Focus ring, sign-up error and dialog gutter
  measured in Chromium against the production build. Deferred items:
  `.scratch/ui-audit/issues/01-deferred-after-review.md`.

## Teacher, student and sign-in UI fixes · 2026-11-25

PR [#145](https://github.com/Hanseooo/story-buddy/pull/145). Batch 4 of the UI/UX audit.

### Code

- **Teacher.** `TeacherShell` drops `isolate z-0` from `<main>`, which trapped toasts under the
  header and tab bar (page content stays at z-20 or below, the cap commit 250a760 set). The
  reset-word slip is a native `<dialog>` with Escape and focus return, and no backdrop close so a
  stray tap can't lose the word. Remove failure closes the dialog before its toast. Roster load,
  single add and display-name save now show their failures (the name save used to say "Name
  updated" regardless). `BookReviewDialog` shows whole 4:3 pictures, has an accessible name, and
  its header no longer clips Close at 360px. Desktop `ClassroomTabs` mark the active tab. The four
  toasts share one class that clears the mobile tab bar.
- **Student.** "Start over" is 44px and asks first. The write page states the 5 and 500 word
  limits and announces only limit crossings. Settings shows the child's own letter, plain labels
  instead of avatar ids, `aria-pressed` filters and a visible avatar focus ring.
- **Sign-in.** Sign-up checks the 8-character minimum (`lib/password.ts`, ADR-076) before
  submitting, so a short password no longer shows "Check your email". Fields carry `autoComplete`.
  Reveal buttons are 44px with `aria-pressed`. The `/join` code boxes fit at 320px.
- **Dialogs.** `ConfirmDialog` gains `m-auto` (Tailwind's preflight zeroes the dialog's centring
  margin), a surface background and a `dvh` height cap.

### Checks

- Frontend: 1236 tests pass (15 new, each seen red first), lint and build clean. `tsc` reports the
  same one error in the unchanged `lib/signedUrls.test.ts`.

## Reader, progress screen and app-wide UI fixes · 2026-11-25

PR [#145](https://github.com/Hanseooo/story-buddy/pull/145). From a code-read UI/UX and responsiveness audit (batches 1-3 of 5).

### Code

- **App-wide.** `MotionProvider` wraps the root layout in `MotionConfig reducedMotion="user"`, so
  framer-motion honours the OS setting (the CSS block only reached CSS animations). The focus ring
  gains a navy band inside the yellow outline (yellow alone is about 1.4:1 on ivory). A modal
  `<dialog>` locks page scroll. `BookReviewDialog` and `ShortcutsModal` cap height in `dvh`.
- **Reader.** Arrow keys no longer turn the page from a text field or dialog (it lost the
  magic-pencil text). Below `lg` only the arrow buttons take taps; the arrows stay on edge pages as
  `aria-disabled`, and a status line says "Page N of M". Swipe follows the finger and commits on
  distance or speed. Pictures hold a 4:3 box and a broken picture offers a retry. The big picture
  is a native `<dialog>` with Escape, a Close button and a keyboard-reachable opener.
- **Progress screen.** The step line now draws. The drawing bar shows pictures finished
  (`(m-1)/n`, since the worker writes `done + 1`) instead of looping. Steps are an `<ol>` with
  `aria-current` and a live status heading. Exit links are 44px. Bounce and perpetual pulses are
  gone, and loops hold still under reduced motion. A failed redraw shows its error in its card.

### Docs

- `DESIGN.md` §7 focus rule names the navy band.

### Checks

- Frontend: 1218 tests pass (8 new, each seen red first), lint and build clean. `tsc` reports one
  error in the unchanged `lib/signedUrls.test.ts`.

## Teacher-review pictures load through signed links · 2026-11-25

PR [#144](https://github.com/Hanseooo/story-buddy/pull/144). Decision: [ADR-086](docs/product/adr/ADR-086-teacher-review-pictures-are-served-by-backend-signed-links.md), superseding ADR-080 Decision 7 and ADR-085 Decision 4 in part.

### Code

- **Backend.** New `GET /jobs/{id}/image-links?asset=<id>&asset=<id>...` (1 to `IMAGE_BUDGET` ids)
  returns `{"links": [{asset_id, path, url}]}` with `Cache-Control: private, no-store`. It runs the
  picture route's authorization once for the whole list (`authorized_assets`, one checkpoint load),
  signs only the authorized paths for 3600 s in one Storage call (`providers.get_signed_urls`),
  authorizes again and leaves out any asset whose path or epoch moved. `authorized_asset` is now a
  wrapper over it, with the same 404s. The picture route is unchanged.
- **Frontend.** `signPaths` asks for one book's teacher-review links in one call (books in
  parallel) and caches them in sessionStorage like older books' links. No blob URLs for these
  pictures. The teacher Books page drops its blob-revoke handling and now also warms a
  teacher-review next book. Needs-help context pictures and the held reveal are unchanged.
- A first view should take about as long as an older book's (estimated, not measured). A copied
  link opens without logging in for up to an hour.

### Docs

- `docs/specs/image-loading-ux.md` (header, §1, SH-01, SH-02, §3 item 3, trace table),
  `docs/specs/moderation-stack.md` (picture-route paragraph, routes list) and
  `docs/capstone/ethics_and_safety.md` §5 point to ADR-086.

### Checks

- Seen failing first: `test_image_links_sign_only_authorized_paths_and_drop_one_that_moved`,
  `test_image_links_refuse_a_bad_list_and_a_signing_failure_privately` (3 cases),
  `test_get_signed_urls_signs_in_one_call_and_leaves_out_a_path_storage_refused`, and the
  `signPaths` teacher-review link tests. Page tests that faked per-picture bytes now fake the link route.

## Teacher-review pictures stay in the browser cache for an hour · 2026-11-25

PR [#143](https://github.com/Hanseooo/story-buddy/pull/143). Decision: [ADR-085](docs/product/adr/ADR-085-teacher-review-pictures-may-be-browser-cached-for-an-hour.md), superseding ADR-080 Decision 7 in part.

### Code

- **Backend.** `GET /jobs/{id}/images/{asset}?v=<path>` and the teacher context-picture route send
  `Cache-Control: private, max-age=3600` and `Vary: Authorization`. A `v` that is not the
  authorized path gets `409 image_changed` (`no-store`). No `v`, JSON, errors and the held-picture
  reveal stay `no-store`. Each request that reaches the server is still authorized twice.
- **Frontend.** `signPaths` adds `?v=<path>` and lets the browser cache teacher-review pictures.
  Needs-help context pictures use the browser cache; the held-picture reveal does not.
- Revisits within an hour load instantly. First views are unchanged (~7 s per picture in
  production). A withdrawn book stays visible for up to an hour on a device that already loaded it.

### Docs

- ADR-085 and its `ADRs.md` row; the ADR-080 row notes the partial supersede.
  `docs/specs/image-loading-ux.md` §3 item 3 points to ADR-085.

### Checks

- Seen failing first: `test_a_teacher_review_picture_is_cacheable_only_under_its_own_path`
  (3 cases), `test_a_teacher_context_picture_is_cacheable_but_the_held_reveal_is_not`, the updated
  `signPaths` feature-picture test, and the Needs-help context-picture cache test.

## Teacher Books thumbnails no longer wait; PDF pages download together · 2026-11-25

PR [#142](https://github.com/Hanseooo/story-buddy/pull/142). Follows [`docs/specs/image-loading-ux.md`](docs/specs/image-loading-ux.md) SH-01.

### Code

- **Teacher Books page.** Each thumbnail shows as soon as its link arrives (`signPaths` `onUrl`),
  as the bookshelf already does. Older books' thumbnails no longer wait for teacher-review
  thumbnails, which took about 7 s each in production. A teacher-review thumbnail whose blob was
  revoked by a refresh goes back to the placeholder instead of a broken image.
- **PDF export.** Page pictures download 4 at a time instead of one after another. A
  teacher-review book's per-page check before rendering opens one DB connection instead of one per
  page. Each picture is still capped at `PDF_MAX_IMAGE_BYTES`, but the total budget is now checked
  after all pages arrive, so a failing book can hold up to 10 × 8 MB briefly instead of stopping
  at 32 MB.

### Checks

- Two tests in `books/page.test.tsx`, each seen failing first: a baseline thumbnail renders while
  a teacher-review download is pending; a revoked teacher-review thumbnail is dropped.
- `test_pdf_downloads_page_pictures_at_the_same_time` in `test_pdf_export.py`, seen failing first
  (`BrokenBarrierError`, 503). The teacher-review PDF test needs `TEST_MODERATION_DB_URL`, which
  was not available here or in CI, so the one-connection change is not run by any test.

## Pictures load sooner on the bookshelf and in the reader · 2026-11-24

Spec: [`docs/specs/image-loading-ux.md`](docs/specs/image-loading-ux.md).

### Code

- **Bookshelf.** Shows the route skeleton while the book list loads, then every card at once. Each
  cover pulses and fades in on its own, and a card can be tapped before its cover arrives. A cover
  that fails is retried once, then shows a book-icon placeholder. A book that finishes while the
  shelf is open loads its own cover instead of showing "?". If the book list itself cannot be read,
  the shelf says so and offers "Try again" instead of showing "Your shelf is empty!".
- **Reader.** A page that fails is fetched again on its own, not the whole book. The book still
  opens only when every page is ready (ADR-025).
- **`signPaths`.** Teacher-review pictures download in parallel, at most 4 at once, with one
  session read. Baseline signed links no longer wait for those downloads.
- **Backend.** `get_current_user` is a plain `def`, so FastAPI runs the blocking Supabase call in
  its thread pool and no longer stalls every other request. `GET /jobs/{job_id}/images/{asset_id}`
  uses a shared connection pool (`psycopg-pool`, at most 5) instead of opening two new Postgres
  connections per picture. A pool timeout answers 503. Both authorization checks are unchanged.

### Docs

- Add the image-loading spec (OD-01 decided: list read failure gets an inline error state).
- `auth-session-model.md` shows `get_current_user` as `def`.

### Checks

- Frontend: `pnpm lint` and `pnpm build` passed, `pnpm test` passed 1208 tests (2 skipped).
- Backend: `ruff` passed, `pytest` passed 1648 (168 skipped, 6 known WeasyPrint failures in
  `test_pdf_export.py`). With `TEST_MODERATION_DB_URL` set to a throwaway migrated Postgres,
  `test_teacher_hold.py` passed 72 with none skipped, covering the pool and both authorization
  checks.
- Not yet checked in a real browser (login wall). The owner's acceptance is ticket 08.

## Class code input takes any letter or digit · 2026-11-22

### Code

- The `/join` code boxes and `/join/[code]` links take any letter or digit as typed. Typing `I`
  used to show "That letter isn't used in class codes." The generator still leaves out `I`, `O`,
  `0`, and `1` so handwritten codes stay readable, but the screen font (Nunito ExtraBold) shows
  each of them distinctly, so the input neither rejects them nor swaps them for a lookalike. A code
  that does not exist fails at sign-in like any other typo.
- Both pages share `frontend/lib/class-code.ts`. The frontend no longer copies the generator's
  alphabet. Three hand-copied alphabets with no check between them caused the `L` bug on
  2026-10-23, so that kind of bug can no longer happen.
- Only characters that are not letters or digits show a hint, now reading "Class codes only use
  letters and numbers."

### Docs

- Update S1-3 and the auth-routes code-field rule.

### Checks

- `pnpm lint` passed, `tsc --noEmit` passed, and `pnpm test` passed 1189 tests across 102 files.
  The changed tests failed before the change. Typing `a I 1 b O 0 !` on `/join` in a real browser
  gives `AI1BO0` and the hint for `!`, with no console errors. Live sign-in with a real class code
  was not run.

## Features on by default · 2026-11-21

### Code

- `enable_teacher_moderation_review` and `enable_magic_pencil` default to `True`. Tests pin both off in `conftest.py` and opt in per test.
- Migration `0033`: `classrooms.review_notes_enabled` defaults to `true`, and existing classrooms are switched on.

### Docs

- Default amendments in ADR-080, ADR-081, ADR-082, the three specs, `AGENTS.md`, the phase map Decision 6 and the research changelog.

---

## Magic pencil code review · 2026-11-03 · Child page changes survive a withdrawal rerun

### Code

- Migration `0032_page_choice_records.sql` (apply after 0031): `job_picture_records.kind` allows `page`,
  one row per scene recording the child's current page change and the checkpoint picture it replaced.
- `app/moderation_hold.py`: a version choice and a kept page pencil result record the page.
  `book_on_completion` builds `jobs.pages` and `image_count` when a run completes. After a teacher
  withdrawal reruns a finished book, a recorded change comes back only on a page the rerun did not
  redraw and only if the picture still passes its choice's check. Page pencil images stay in the count.
- `worker/page_pencil.py`: an edit that finishes after a withdrawal reopened the book ends as `stale`
  instead of holding on a book that is not complete (which blocked every page tool).
- `pipeline/char_bible.py`: the US-07 baseline redraw calls `check_image_budget()` first.

### Docs

- ADR-082 status and its `ADRs.md` row record what is implemented and what is pending. Spec SH-09 and
  tickets 03, 09 and 10 record the fixes.

### Checks

- Migrations 0001–0032 applied in order to a scratch database: clean. Full backend suite against it:
  see the review note in ticket 10.

## Magic pencil ticket 11 · 2026-11-03 · Held page pencil result: replacement re-runs the edit

### Code

- Migration `0031_page_pencil_replacement.sql` (apply after 0030): `job_picture_records.replaced_path`.
  Non-null means the use's one replacement is spent; it keeps the held picture in the log (AC-22).
- `app/page_pencil.py`: a teacher replace on a `page_pencil_result` moves the held picture to
  `replaced_path` and enqueues the same edit as its own RQ task (`...-replacement`). One
  `replacement_disabled_reason` serves the review detail and the decision: slot used, or
  `image_count` at `IMAGE_BUDGET`. A replacement spends no second page pencil.
- `worker/page_pencil.py`: the replacement edits the recorded source with the recorded text, stores
  the result under a new path, spends one image and moderates it. Pass offers keep/old, flag holds again.
- Teacher dialog shows "Request replacement picture" for a held page result, with the slot reason.

### Docs

- `magic-pencil.md`: where the replacement slot is counted.

### Checks

- Backend full suite: 1706 passed, 6 failed (the same `test_pdf_export.py` failures as ticket 10's run).
- Frontend: 799 passed. Lint clean.

---

## Magic pencil ticket 10 · 2026-11-02 · Page magic pencil on the finished book

### Code

- Migration `0030_page_pencil_holds.sql` (apply after 0029): review kinds `page_pencil_text` and
  `page_pencil_result`, and log reasons `refused`, `stale`, `text_stopped`, `result_stopped` (OD-07).
- `app/page_pencil.py`: pencil status, request (redact, moderate, hold or enqueue) and keep/old choice
  for the author of a complete feature book. 5 pencils per book inside `IMAGE_BUDGET` (AC-16, SH-04).
  Stale source returns 409 and a repeated request id spends once (SH-08).
- `worker/page_pencil.py`: one `edit_image` on the page's current picture outside the graph, then
  output moderation. A fal refusal draws and spends nothing. A flagged result holds while the book
  keeps its picture (AC-18).
- Teacher queue, review detail, assets and decision accept page pencil holds on a `complete` job.
  Allow and stop end only the request. The delivery guard and teacher approval ignore them.
- Book page "Magic pencil" with text, drawing, held, refused, error, choice and confirm states
  (SH-07). The teacher queue copy says the book stays readable.

### Docs

- `magic-pencil.md` and `moderation-stack.md`: where the page pencil holds live.
- `research-changelog.md`: one row.

### Checks

- API and worker tests in `test_teacher_hold.py`, queue and book-page vitest cases. No browser pass.

## Magic pencil ticket 09 · 2026-11-02 · Other versions of a page on the finished book

### Code

- A finished feature book marks each page with two attempts that are not excluded as
  `other_versions` in `jobs.pages` (AC-13). `POST /jobs/{id}/pages/{scene_id}/versions/open`
  moderates each unreviewed attempt once and stores the outcome in `job_picture_records`. A flag is
  excluded with no hold. A classifier error stores nothing (AC-14, SH-02).
- `POST /jobs/{id}/pages/{scene_id}/version` replaces that page in `jobs.pages` and clears
  `approved_at`/`rejected_at` under the same row lock (AC-15, AC-20). A stale source returns 409 and
  a repeat applies once (SH-08). Only for the author of a `complete` book with no open review (SH-09).
- The delivery guard serves `scene-<id>` from `jobs.pages`, and only when it names a moderated attempt
  in the checkpoint. The PDF follows it.
- The book page shows "Other versions" with an approval-reset confirm, plus loading, error, empty and
  busy states (AC-21, SH-07).

### Docs

- `magic-pencil.md`: where SH-02's outcome lives for a finished page.

### Checks

- New API tests in `test_teacher_hold.py` and book-page vitest cases. No browser pass yet.

## Magic pencil ticket 07 · 2026-11-02 · Teacher replacement of a held pencil result

### Code

- `replace_reference` recognises a pencil result (the current picture is a `PencilUse.after_path`)
  and makes one `edit_image` call with the use's redacted text and `PENCIL_KEEP_CLAUSE` on its
  source picture, instead of a fresh `text_to_image` draw (AC-10). It spends ADR-080's one slot
  and no child go. The result goes through `char_ref_mod`. On pass, the child is offered keep/old
  again. On flag, it holds again.
- `reference_replacement_disabled_reason` no longer refuses pencil results. The teacher detail and
  the decision use the same reasons for slot and budget.

### Docs

- Ticket 07 answer and map row. `story-memory-contract.md` notes the replacement.

### Checks

- New unit test and Postgres integration test (passes, flags again, budget). Full backend suite with
  the disposable DB: 1,675 passed. The only failures are the six known `test_pdf_export` ones.

---

## Magic pencil ticket 06 · 2026-11-02 · Character magic pencil at the reveal

### Code

- On feature jobs each classifier-passed character picture has "Magic pencil" next to the chips. It
  is a `pencil` confirm with the text and the picture on screen. The API strips and caps the text
  (`MAX_PENCIL_CHARS` 200), redacts it (failure: 503, nothing spent), then moderates it (error: 503).
- Cleared text: `char_bible` makes one `edit_image` call with the text and `PENCIL_KEEP_CLAUSE`, no
  judge, one shared go. The result is current and goes through `char_ref_mod`; the old picture is
  kept as a version. The reveal asks "Keep this" or "Use the old one" (`pencil_choice`), and
  `confirm` returns 422 `choice_pending` until it is answered. A fal refusal spends nothing and shows
  "We couldn't change this picture. Try different words."
- Flagged text: a `character_pencil_text` hold with no picture and no go. The child sees "Your
  teacher is taking a look" and no story stop. The teacher sees the redacted words and can allow
  (runs the edit) or "Stop this change" (ends only the request). `/state` adds `pencil_hold`.
- A stale source, a missing go or a repeated submit is rejected or deduplicated (SH-08).
- Every use is a `job_picture_records` row (`kind = 'pencil'`). Migration
  `0029_magic_pencil_uses.sql` adds the hold kind and the record columns.

### Docs

- `story-memory-contract.md` §3 lists the new fields. One `research-changelog.md` row.

### Checks

- Backend: 1672 passed; the same 6 `test_pdf_export` failures as on `HEAD` (local PDF `OSError`).
  Frontend: lint, build and 784 tests pass. No browser pass.

---

## Magic pencil ticket 05 · 2026-11-01 · Unchosen first-round pictures, moderated on open

### Code

- On feature jobs the initial mint keeps the up to 2 draws it did not choose, at
  `{story_id}/ref-<char>-<n>-u<draw>.png`, as unreviewed versions. Other jobs upload as before.
- `POST /jobs/{id}/characters/{char_id}/versions/open` moderates each unopened draw with the
  existing image classifiers and stores the outcome once. A flag is excluded with no hold; a
  classifier error stores nothing and the child sees "We couldn't load this picture right now."
- A passed draw is served through the guarded image route and can be chosen like any version.
- Migration `0028_picture_record_moderation.sql` adds `job_picture_records.moderation_status`.

### Docs

- `story-memory-contract.md` §3 notes the new source value and `ReferenceChoice.cleared`. One
  `research-changelog.md` row.

### Checks

- Backend: 1644 passed; the same 6 `test_pdf_export` failures as on `HEAD` (local PDF `OSError`).
  Frontend: lint, build and 773 tests pass. No browser pass.

---

## Magic pencil ticket 04 · 2026-11-01 · "Draw again" is undoable at the reveal

### Code

- New off-by-default `ENABLE_MAGIC_PENCIL`, snapshotted per job; teacher-review jobs only. A picture
  the classifier passed and "Draw again" replaced is kept on the character (a teacher-allowed one
  is not, so it stays withdrawable), and "Meet your characters" offers it under
  "Other versions". Choosing one is a `choose_version` confirm that carries the current picture; it
  swaps the reference with no draw and no go, and a stale or unknown choice is rejected with 422.
- Version pictures are served only through `/jobs/{id}/images/version-<id>`.
- Migration `0027_job_picture_records.sql`: a service-role-only, job-owned record of kept pictures,
  deleted with the story.

### Docs

- `story-memory-contract.md` §3 lists the new additive fields. One `research-changelog.md` row.

### Checks

- Backend: 1633 passed; 6 `test_pdf_export` failures that occur identically on the previous `HEAD`
  (local PDF `OSError`). Frontend: lint, build and 771 tests pass. No browser pass.

---

## §14 code review fixes · 2026-10-29 · "Add a note" toast, clickable Undo mid-pass

### Code

- Mid-pass, the review toast was outside the modal `<dialog>`, so its Undo could not be clicked: a tap
  landed on the backdrop and closed the dialog (checked in Chromium). The toast now renders inside the
  dialog while it is open.
- "Not ready to share yet" opened the note row and then advanced past it at once, so J1 was never
  reachable in the real page. The "Marked not ready" toast now offers "Add a note", which reopens that
  book with its row open and the text box focused.
- The note text box enforces the 500-character limit with `maxLength`.

### Docs

- `teacher-review-and-approval.md`: J1, AC-03 and the §14.5 ticket-07 note match the toast flow; the
  §14 status line records ticket 09. `ROUTE_MAP.md` §8b lists the six note endpoints.

### Checks

- Full frontend suite: 78 files, 765 tests pass. The new J1 page test failed first and goes red again
  if the toast is moved back outside the dialog. Typecheck and lint pass. No app-level browser pass:
  J1–J3 remain pending.

---

## Review-feedback ticket 08 · 2026-10-29 · Children read their teacher's note

### Code

- Add owner-only child note reads and version-checked mark-seen calls. Keep notes private,
  respect the classroom switch, and preserve unread state across concurrent teacher edits.
- Show unread bookshelf badges and a native, reopenable reader panel with Close/Escape focus
  return. Note failures leave books readable; returning window focus refreshes edits/deletes.

### Docs

- Record the child delivery paths in teacher-review-and-approval §14, inherit SH-07 in
  classroom-sharing, and update the ADR-081 implementation row.

### Checks

- 28 backend note tests and 46 child page tests pass after red-first checks. Typecheck and both
  linters pass. Full backend: 1,585 passed, 130 skipped, six smoke deselections, six native PDF
  failures. Final full frontend with two workers: 758 passed, one skipped, one unchanged teacher
  focus failure, reproduced on the starting checkout. The initial gallery timeout does not recur.
- Review findings for stale refreshes and session loss reproduced red, then passed after fixes.
  Re-review finds no remaining implementation issues.
- J1–J3 browser journeys remain unrun; ticket 07 records the unavailable session browser.

## Review feedback ticket 07 · 2026-10-29 · Teacher note row

### Code

- Add the switch-gated, native collapsed note row to complete books in the teacher review dialog.
  Load, send, edit and delete one note independently of review decisions. Keep drafts on write errors
  and discard them on dialog advance or close. Read the switch alongside the books-page jobs query.

### Docs

- Record the implemented row and immediate decision/advance behavior in teacher-review-and-approval §14.

### Checks

- The two new journey/error tests failed before implementation and pass afterward. Frontend lint,
  TypeScript and production build pass. All 78 source test files pass: 755 tests passed and one
  existing freeze-dependent test skipped. Startup/Windows argument retries are recorded in ticket 07.
- Browser verification remains unrun: no browser is exposed in this session and the in-app browser
  reports unavailable. Backend, provider and hosted checks are outside this frontend-only change.

## Ticket 09 · 2026-10-28 · Replace a held scene picture within budget

### Code

- Extend the durable teacher decision/resume flow with one same-intent replacement using the
  existing moderation redraw slot. Judge and moderate the fresh image, retain its actual quality
  result, and hold that exact candidate on another flag. No extra consistency redraw or budget.
- Reuse teacher inspection/decision controls for replacement and same-request delivery recovery.
  Explain exhausted budget/slot while preserving inspection, leave, allow and stop.

### Docs

- Record the accepted synthetic-only, feature-off implementation and limits in moderation-stack
  §9.15 and moderation-calibration ticket 09.

### Checks

- Backend lint and the 101 affected tests pass. Review fixes pass 42 targeted tests. Final full
  backend: 1,555 passed, 89 skipped, six smoke deselections and the six existing native PDF failures.
- Frontend lint, build/typecheck and all 78 source test files (744 tests) pass. Root discovery
  stalled; the documented serial source command completed with no source tests excluded.
- Standards and Spec re-reviews have no unresolved findings. Browser/phone, hosted delivery,
  paid providers and real-child release remain unrun. Intake remains disabled by default.

## Ticket 08 · 2026-10-28 · Stop a held story and retain writing

### Code

- Add confirmed, idempotent teacher/active-author stop through the existing held-job transaction.
  Stop advances the epoch without dispatch, preserves writing/spend and cannot reopen a run.
- Add shared stop confirmation, neutral child stopped routes and a Writing saved bookshelf entry.
  Recover processed writing through the existing form with draft-replacement confirmation,
  author revalidation, reload-safe sign-out/access-loss cleanup and copy recovery.

### Docs

- Record the accepted synthetic-only, feature-off implementation and verification limits in
  moderation-stack §9.14 and moderation-calibration ticket 08.

### Checks

- Backend lint and 74 targeted API/real-graph/Postgres checks pass, including concurrent stop/allow.
  Full backend: 1,551 passed, 89 skipped, six deselected and six existing native WeasyPrint/PDF failures.
- Frontend lint, production build/typecheck and 113 targeted UI/cleanup checks pass.
  The complete serial source suite passes all 78 files and 742 tests after two-worker runs
  failed to finish. The unrestricted run's withdrawal-replay failure passes in the complete run.
- Standards and Spec re-reviews have zero unresolved findings. Browser/phone, hosted delivery,
  paid providers and real-child release remain unrun. Intake stays off by default.

## Ticket 13 · 2026-10-28 · Teacher criteria and held-story evidence

### Code

- Add the accepted provisional policy data source and teacher-only, no-store criteria read.
- Show shared safety, optional themes and captured hold evidence in Books, with accessible
  criteria disclosure, retry/close controls and honest unavailable states.
- Retain privacy-processed image-classifier reasoning without changing classifier prompts.
  Capture model identity at call time and fail safely if evidence redaction fails.

### Docs

- Record the synthetic-only, feature-off implementation and verification limits in
  moderation-stack §9.12 and moderation-calibration ticket 13.

### Checks

- Backend lint and 139 targeted graph/node/provider checks pass. Full backend has 1,545 passes,
  89 skips, six deselections and the six existing native WeasyPrint/PDF failures.
- Frontend lint, production build/typecheck and all 30 Books tests pass. The complete source
  suite passes all 77 files and 735 tests with the threads pool after fork runs stalled.
  Browser/phone verification remains unavailable. Independent review agents hit a usage limit;
  local Standards/Spec review completed. See the spec for verification limits.

## Ticket 06 · 2026-10-28 · Teacher inspection of held stories

### Code

- Add Books **Needs your help** with an owner-only oldest-first held-story queue and a separate
  inspection dialog. Keep editorial approval behavior and its default tab.
- Show processed writing and available picture context. Keep the exact held picture behind an
  explicit reveal. Serve authenticated, noncached bytes with ownership/current-review rechecks
  and held-content hash verification. Inspection never changes the hold or generates pictures.
- Include read retries, missing/undrawn pictures, current-state refresh and Escape/focus recovery.

### Docs

- Record ticket 06 implementation and verification limits in moderation-stack §9.11. Feature
  enablement, hosted verification and real-child release gates remain outstanding.

### Checks

- Backend lint and synthetic hold integration tests pass. Full backend: 1,542 passed, 89 skipped,
  six deselected and the six previously recorded PDF native-library failures.
- Frontend lint, production build/typecheck and Books tests pass. All 77 source test files pass
  (734 tests) with explicit source-directory filters after unrestricted discovery stalled.
  Browser verification is unrun because no browser is available. See moderation-stack §9.11.

## Ticket 05 · 2026-10-28 · Durable scene moderation holds

### Code

- Implement accepted ADR-080's scene-image slice behind default-off
  `ENABLE_TEACHER_MODERATION_REVIEW`. Capture policy/settings and process private text at intake.
- Persist exact flagged subjects in a private review table and retained graph checkpoint.
  Transactionally publish `awaiting_teacher` before further drawing, with epoch fencing,
  serialized workers, quiescence markers and checkpoint-only crash/projection recovery.
- Deny browser Storage access to feature images. Deliver selected cleared assets through guarded,
  authorized, noncached byte routes. Keep feature evidence out of public tracing.
- Add neutral child waiting, bookshelf leave/return and explicit saved-step recovery. Preserve
  baseline soften-and-retry. Teacher inspection/decisions remain tickets 06–09.
- Apply migration `0022_teacher_moderation_hold.sql` before deploying this code. The feature
  remains disabled, with hosted and real-child release gates outstanding.

### Docs

- Record the accepted ADR-080/design handoff, ticket 05 implementation and verification limits in
  moderation-stack §9.10. Ticket 05 is merged and 06/14 are ready for implementation.

### Checks

- Backend `uv run ruff check .` passed. `TEST_MODERATION_DB_URL=<disposable-local-db> uv run pytest`:
  1,542 passed, 89 skipped, six deselected and six existing PDF native-library failures. The same
  six failures reproduce in the base checkout's PDF suite (21 passed).
- Frontend `pnpm lint`, `pnpm build` and `pnpm exec vitest run --maxWorkers=2` passed:
  731 passed, one skipped across 77 files.
- Local PostgreSQL integration proves authenticated fresh intake → real graph → guarded reference
  read → child confirm → first-scene hold, projection rollback, hard-death recovery, duplicate
  delivery and browser-role denial. The maximum graph path reaches hold after 30 scene attempts.
  New recovery, graph-bound and provider-quiescence regressions failed before their fixes.
- Broader existing RLS suites: 48 passed and the same 16 failed on this branch and the unchanged
  base against the synthetic SQL stack. Hosted Storage/PostgREST/Realtime verification and
  phone-width visual browser QA were not run. No browser is available in this session.
- Standards and specification reviews found no remaining concrete blocker after fixes.

## Working tree update · 2026-10-26 · Research run access and moderation probe

### Code

- Implement moderation-calibration ticket 03 and accepted ADR-079: every signed-in researcher
  can inspect failed, unapproved, in-progress and approved runs. Show their titles, run links
  and flag-enabled Langfuse controls. Remove the approval-only forbidden state.
- Preserve backend role enforcement, private-field projection and signed-image lifetimes.
- Fix ticket 04's Phase 0.5 text probe to read the current primary and backstop settings,
  and clarify that its direct classifier call is not production-path evidence.

### Docs

- Mark the research-run-browser access amendment built and correct the obsolete probe-setting note.

### Checks

- Backend `uv run ruff check .` passed. `uv run pytest`: 1,531 passed, 89 skipped,
  6 deselected, 6 PDF-export failures. WeasyPrint cannot load the local native library
  `libgobject-2.0-0`; the PDF file reproduces all six failures independently.
- Backend access regressions failed first (403 instead of 200); all 28 research route/projection
  tests now pass. Frontend access/loader regressions failed first; targeted checks pass
  (36 tests across four files).
- Frontend `pnpm lint`, `pnpm build` and `pnpm test` passed: 728 tests across 77 files.
- The zero-cost Phase 0.5 import/settings check passed. No obsolete `moderation_model` field
  reference remains in backend code. The paid probe was not run.
- Signed-in desktop/phone browser verification and database-backed RLS checks were not run.

## PR #129 · 2026-10-23 · Student login and classroom UI

### Code

- Accept `L` in typed and pasted classroom codes and direct class links, matching the existing
  generator. Keep `I`, `O`, `0`, and `1` excluded, reject punctuation, preserve keyboard shortcuts,
  and select filled code boxes for correction.
- Make the book title the processing screen's main heading with smaller “Making your book…”
  text below. Let long titles wrap with responsive sizing and spacing.
- Show the teacher's classroom name beneath the student greeting. Wrap long names and omit
  unavailable class names without blocking the student shell.

### Docs

- Align the alphabet descriptions with the generator and update student shell and processing specs.

### Checks

- `pnpm lint`, `pnpm build`, and `pnpm test` passed: 712 tests across 73 files.
  The login regressions failed before the fix. Browser visual checks, live account login,
  and backend checks were not run for this frontend change.

## Working tree update · 2026-10-21 · Reader UX and PDF downloads

- Group Bookshelf and a quiet outlined PDF action in the reader header. Mobile titles have a
  full-width row, desktop titles sit between those actions, and Pages/Scroll sits above the book.
  Enlarge page-dot hit areas to 44px and announce the selected page.
- Keep Langfuse links off by default. When enabled, show them only to researchers who can open
  the run, keeping unauthorized trace URLs out of client-component props.
- Hide student secret words by default, retaining the explicit Show/Hide control.
- Restore on-demand WeasyPrint downloads for teacher-approved classroom books (ADR-071/072),
  with preparation/retry feedback, cancellation, server authorization and no stored PDF.
  Permit active classmates in the same current classroom and explain downloads/saved-copy permanence before teacher approval.
  Add the renderer's locked dependency and Linux runtime/CI libraries.
- Enforce the image-fetch deadline across URL signing, response headers and body streaming,
  cancelling timed-out connections so they release the PDF export slot.
- Refresh the reader after PDF access/readiness denials so withdrawn approval shows the current
  unavailable or approval state, while temporary read failures retain retry feedback.
- Reconcile product, privacy/terms and capstone scope. Historical results are unchanged.
  Revised questionnaire wording still needs adviser sign-off. See the research changelog.
- Checks: frontend lint/build and 709 tests; backend lint, 1,493 tests and 27 real-renderer
  PDF tests split between the Windows checkout and Linux runtime. 87 expected environment-gated
  skips and 6 smoke tests deselected. Production Docker build, four-page PDF text/visual review,
  320–1280px browser layouts, 200% desktop zoom layout and keyboard focus order pass.
  The initial full-container attempt lacked Git/host fixtures; the checkout suite passes.
  Live RLS/provider, physical-phone download/open and offline functional-verification checks (since dropped, D-28) were not run.
  Deployment remains pending. Detailed evidence is in `docs/specs/export-pdf.md`.
  The timeout correction adds a normal-image case and three slow-connection regressions,
  verified failing first. All 85 provider tests pass in the Linux runtime; the classroom-access follow-up passes all 27 PDF tests there.

## Working tree update · 2026-10-14 · Supabase downgrade preparation

Refs #110 and #114. Correct Phase E's campaign-image bucket, require verified independent copies
and separate database/Storage recovery coverage, and replace the negative-UUID deletion rule with
reviewed campaign IDs. Document both services' connection dependency, quota scope and billing rules.

Checks: traced current bucket, thread and demo code, checked official Supabase documentation, and
completed a read-only local file-size/disk inventory after initial sandbox access failures. No backup
of the full research archive has run. The campaign subset was subsequently copied to the owner's
borrowed E: drive: 2,277 files, 319,998,378 bytes, zero copy failures and zero SHA-256 mismatches.
Training/evaluation folders remain excluded. No live SQL, deletion, connection or billing change
has run. Runtime tests and live recovery checks were not run for this preparation.

## Direct main update · 2026-10-13 · Illustrated limitations

### Code

- Add four historical synthetic examples to `/research/limitations`, with explicit requirements,
  visible discrepancies, reference/attempt roles and a hand-picked-example disclaimer.
- Bundle four new WebP assets with the frontend and reuse one existing Dataset image. No Storage,
  backend or external image request is needed. Link to Dataset examples for identity drift.
- Let the research header tabs wrap at 320px, fixing measured overflow without changing navigation,
  role visibility or account behavior.

### Docs

- Record the approved static-image decision in ADR-070 and immutable source provenance in
  [the feature spec](docs/specs/research-limitations-examples.md).
- Preserve audit caveats, existing limitations, frozen labels and completed research results.
  The presentation decision is recorded in the research changelog.

### Checks

- `pnpm install --frozen-lockfile`, `pnpm lint`, `pnpm build` and `pnpm test` passed:
  694 tests across 73 files. Focused tests first failed on missing examples and navigation, then passed.
- An unchanged gallery test timed out once, then passed in isolation and in the full suite without
  changing its timeout or skipping tests. Temporary verification-guard errors were corrected.
- Five source hashes verified. Browser checks load every image with external requests blocked,
  confirm desktop/320px layouts, zero horizontal overflow and working example links.
- No paid calls, private material or held-out assets. Backend source and provider configuration are
  untouched; backend checks were not rerun locally for this frontend presentation change.

## PR #127 · 2026-10-13

Document the remaining scene-judge investigation and reconcile setting-input claims. Refs #121.

### Code

- No executable, prompt, version, schema, gate, ranking, moderation or spend changes.
  Previously merged #124–126 construction protections remain intact.

### Docs

- Record all six investigation concerns, selected synthetic requirement-to-final traces,
  competing explanations, missing evidence, alternatives and prospective human-review criteria.
- Correct setting specs' excerpt-input and version claims. Preserve the retained executable
  instruction gap and historical DONE docket wording explicitly.
- Record research limitations without changing frozen artifacts or completed Objective 4 results.
  See [the dated investigation](docs/capstone/scene-judge-investigation-2026-10.md).

### Checks

- Eleven reviewed synthetic asset hashes and historical prompt versions verified. Two current
  ranking replays leave selected final images unchanged after removing suspect camera entries.
- Backend Ruff and 1,489 tests passed; 87 live database/research-artifact checks skipped and six
  provider smoke tests deselected. Documentation links/privacy and diff whitespace checks passed.
- No paid calls or held-out access. AI-assisted review is not independent human calibration;
  the original job trace is unavailable.

## PR #126 · 2026-10-13

Distinguish named scene cast from explicitly requested background groups. Refs #121, which remains open.

### Code

- Scope the numeric guard to resolved, deduplicated named cast members, each drawn once.
  Permit background people or creatures only when the Visual direction or Setting explicitly
  requests them, without keyword detection. Record generation prompt version 7.
- Preserve reference selection, correction attribution, stored immutable bases, latest-attempt
  corrections, judge prompts/model, gates/ranking, moderation and image budgets.

### Docs

- Align affected specs and record the construction decision and unmeasured image behavior in
  [the research changelog](docs/capstone/research-changelog.md).

### Checks

- Both new regressions failed on the previous wording and now pass. Backend Ruff and 1,489
  tests passed; 87 live database/research-artifact checks skipped and six provider smoke tests
  deselected. No paid calls or held-out re-evaluation.
- Offline comparison of 11 synthetic training scenes changed only the count guard, retaining
  reference order. All 33 historical-base correction comparisons remained byte-identical.

## PR #125 · 2026-10-13

Target scene retry identity corrections to the evaluated character. Refs #121, which remains open.

### Code

- Retain caller-owned per-character identity signals on each evaluated attempt and target
  reference image numbers. Fill only that subject's axes and floor sparse/no-reason failures
  independently. Reject cast/fold mismatches before generation.
- Deduplicate identity subjects in reference order. Keep the folded gates/ranking, legacy
  fallback, immutable-base/latest-attempt behavior, moderation and image budgets.
- Record generation prompt version 6. The optional state field also appears through existing
  researcher run-detail serialization. See the contract spec for compatibility and provenance.

### Docs

- Align affected specs and record approved D-S design and its research implications in
  [the research changelog](docs/capstone/research-changelog.md).

### Checks

- Eight regressions failed before implementation and now pass, including checkpoint resume
  through real check/retry/check nodes and final selection. Backend Ruff and 1,487 tests passed;
  87 live database/research-artifact checks skipped and six provider smoke tests deselected.
- All seven reasons passed 28 ID/name/reference-order permutations. Legacy clause lists matched
  merged main in 8,192 combinations. Frozen corpus bundles remain untouched.
- Diff checks passed. Settings used placeholders with dotenv reads disabled. No paid calls or
  image-quality measurement ran. Live Postgres persistence and broader judge calibration remain
  unverified.

---

## PR #124 · 2026-10-13

Scope scene retry corrections to the visible cast. Refs #121, which remains open.

### Code

- Supply both correction construction and clause counting with the deduplicated, resolvable
  scene cast, including visible characters without reference images. Exclude off-scene axes
  and names while preserving reference selection and immutable-base/latest-attempt behavior.
- Record generation prompt version 5 without changing the base layout or either judge prompt.

### Docs

- Align the prompt, regeneration, composition and reliability specs. Record per-character
  attribution as D-S for a separate persisted-contract design.

### Checks

- Three new regression cases failed before the fix. Backend Ruff and 1,482 tests passed;
  87 database/research-artifact checks skipped and six provider smoke tests deselected.
- Diff checks passed. Tests used a temporary dotenv-read guard and placeholder credentials.
- No paid experiments or visual-quality measurements ran. Exact reported-run tracing and
  crowd/viewpoint/style calibration remain follow-ups.

---

## PR #123 · 2026-10-12

Make character redraw suggestions distinct and explain replacement. Refs #118 and #119.

### Code

- Offer eligible style-filtered emphasis choices independently of reference-quality verdicts.
- Deduplicate after filtering, suppress finite vague labels with explicit human context,
  and preserve meaningful nonhuman details and the general fallback.
- Explain the new-picture attempt and replacement before explicit redraw, including
  separate general-fallback wording. Keep exact request values and existing interaction states.

### Docs

- Added accepted ADR-069 and aligned the reveal, character and contract specs, including
  the existing stale-request limitation without a pause revision token.

### Checks

- Frontend lint, build with CI placeholders, and 692 tests passed. Backend lint and
  1,479 tests passed; 87 skipped and six provider smoke tests deselected.
- Changed expectations failed before implementation. Independent review found no remaining issues.
- Verification used temporary dotenv-read guards. No provider experiments were run.
- Browser QA is pending owner review. Generation drift and moderation-intent persistence
  remain follow-up work; generation, replacement, moderation, API and allowance policies are unchanged.

---

## PR #122 · 2026-10-12

Show complete character reference pictures when a child confirms the cast. Refs #117.

### Code

- Fit reference images proportionally inside the existing square area without display cropping.

### Docs

- Updated the character review UI spec with full-image fitting and consistent loading/error space.

### Checks

- `pnpm lint`, `pnpm build` (with public Supabase placeholders), and `pnpm test` passed
  (73 files, 691 tests). Landscape, portrait, and square image-fit geometry checks passed.
- Browser QA is pending owner review. Generation and quality-check policy are unchanged.

---

## Direct update to main · 2026-10-12

### Code

- Accept stories up to 500 words in the frontend and backend under ADR-068. Existing page,
  retry, image and recursion ceilings remain unchanged.
- Research pages distinguish generated character and pair counts from the stage audit's page
  tags, explain the separate exploratory freeze, and clarify provisional AI-assisted findings.
- The running-job test fixture uses the database's empty-object reveal default.
- Calculate the reveal fingerprint only while paused so that default cannot crash the
  running-job screen.

### Docs

- Added accepted ADR-068 and aligned the affected specifications and product documents.
- Corrected dataset descriptions and recorded the source and limits of the reconstructed
  training/validation counts in the research runbook and research changelog.

### Checks

- Backend: `uv sync --frozen`, `uv run ruff check .` and `uv run pytest` passed
  (1,474 passed, 87 skipped, 6 deselected).
- Frontend: `pnpm lint`, `pnpm build` (with public Supabase placeholders), and
  `pnpm test --maxWorkers=2` passed (73 files, 691 tests).
- The initial frontend run reproduced the empty-reveal crash. The processing-page file
  passed all 44 tests after the paused-state guard was added, before the full rerun.
- Credential-dependent backend checks were skipped or deselected. No provider smoke test
  or browser review was run for this update.

---

## PR #116 · 2026-10-11

A public page for the pipeline's findings and limitations, and signed-in annotation and
adjudication demos for panel presentations. Implements #111 · Refs #99, #100, #102 · ADR-067

### Code

- `/research/limitations` is a new public static page. It shows the defect rates for human and
  non-human characters, the most common major defects, what the two automatic checks caught, the
  scene editor against FLUX.2 klein and OmniGen2, the October tests the group guide lists, and the
  nine limitations. It says near the top that the audit is provisional. A test fails when a number
  or a copied sentence is not in the file the page names. The header has a Limitations tab and
  `/research` links to the page.
- `Source` and `ScrollTable` moved to the shared research components. The dataset and results
  pages import them, with no change to what they show.
- Empty research queues link to explicit demos using two committed synthetic pairs. The demos
  render the existing labelling forms, taxonomy, conflict comparison, verdict bar and inspector.
- Demo submissions advance locally, reset the form, then offer completion, restart and exit.
  Live submit actions are supplied only to live route props and are absent from demo clients.
- Image loading and failure disable submission, including an image that failed before the page
  became interactive. Retry keeps selections. Native dialogs contain focus and restore it on
  dismissal. Keyboard shortcuts work from radio and checkbox controls.
- Space and `?` still close the dialog they open, and the other shortcuts keep working while one
  is open, as before this change. Enter cannot submit from an open dialog.
- Each empty state keeps Log out as its one filled action. The demo link is outlined.
- Adjudication labels the demo comparison "Illustrative disagreements — not recorded rater
  answers" in place of the live "Blinded Dual Annotations" caption.

### Docs

- Added the approved [demo spec](docs/specs/research-labelling-demo.md) and linked it from the
  annotation-surface spec.
- Added ADR-067 for the limitations page, and its rows in the ADR index and the route map.
- `model-probes-2026-10.md` records the reference edit-repair probes, the tradeoffs of adopting
  edit repair, and the recommendation not to change the pipeline before the defense. What this
  means for the paper is in the
  [research changelog](docs/capstone/research-changelog.md), 2026-10-11.
- The group guide now says the Phase 0.5 character was a three-eyed lizard-bird, and notes that
  the limitations page copies its §5.4 and §6.

### Checks

- Client and route tests cover local progression/restart, image recovery and the absence of live
  submit/queue calls. Static checks use the committed synthetic data and image assets.
- `pnpm lint`, `pnpm build` (with public Supabase placeholders), and
  `pnpm test --maxWorkers=2` passed: 73 files, 691 tests.
- The limitations page was checked in a browser at desktop and phone widths with a clean console.
- The owner viewed the adjudication demo in a browser on 2026-10-11. The rest of the demo spec's
  browser checklist (the annotation demo, phone width, every shortcut, a failed image) is still
  open.

---

## PR #115 · 2026-10-11

A research documents hub, a judge-dataset page and a judge-results page, all public and static.
Closes #105, #106 · Refs #102 · ADR-065, ADR-066

### Code

- `/research/docs` lists the research documents by repository folder. Each file links to its
  latest version on GitHub in a new tab, with the question it answers. The entries live in one
  array, and a test fails when a listed file is renamed or deleted.
- `/research/dataset` shows what the registered freeze holds (899 pairs by split and label), how
  a pair was labelled, how much the two raters agreed, and six hand-picked synthetic example
  pairs with their label and reasons. Every number names the tracked file it comes from.
  Donated material appears as whole-split counts only: a test fails if the page data or an image
  file name contains `don-`.
- Each example card opens to the pair's frozen manifest record and says what the two raters first
  answered. A new section explains every field of a record and shows one training record whole,
  prompt and target answer. The constructed example is now a tortoise pair that reuses the page of
  one of the Same examples (ADR-066). Where the freeze is on disk, a test compares each record with
  it; CI skips that test because the freeze is git-ignored.
- `/research/results` shows the partial judge comparison of 2026-10-08: F1, precision and recall
  for the four judges, what each did with the 47 Different and 282 Same test pairs, the unreadable
  answers, the registered seed 1 comparison, the ambiguous-reference check and the limits. The
  charts are HTML and CSS bars with no chart library. A test fails when a value on the page is not
  in the runbook table it cites.
- The results page also says how the judge was trained (the settings, why three seeds, which
  checkpoint was used) and what the project takes from the result: four readings with their
  sources, then four explanations under a heading that says none was tested (ADR-066 amendment
  (a)). A test checks each setting against the runbook and against `train_qlora.yaml`.
- The docs hub lists `docs/specs/judge-finetune.md` and `backend/finetune/train_qlora.yaml`.
- The three pages are prerendered and read no session, so the middleware matcher is unchanged. They
  share one layout (back link to `/research`) and one error page (Try again, back link).
- The research header gains Dataset, Results and Docs tabs. On the three static pages it hides the account
  block, because those pages do not know who is signed in. Its row now wraps, so on a phone the
  account block drops below the tabs instead of overlapping them.
- `/research` links to all three pages beside "View Live Metrics".
- Twelve 768 × 576 WebP example images under `frontend/public/research/dataset/`, 316 KB in all.

### Docs

- Accepted ADR-065: the two routes are static, link out to GitHub, and show synthetic material
  only.
- `research_runbook.md` gains "What the registered freeze contains": the per-split counts, drift
  reasons and artifact counts the dataset page cites, counted from the `obj4-v1` freeze report.
- Accepted ADR-066: the dataset page shows frozen records, and the results page shows the partial
  comparison from tracked numbers only. Amendment (a), same day, adds the training and reading
  sections.
- `research_runbook.md` gains "Registered training settings", copied from `train_qlora.yaml`, and
  the sentence that all 104 constructed pairs carry one reason and one script-written sentence.
- `research-changelog.md`: three more rows. The cause of the result is not established (four
  untested explanations), the two seeds selected at `checkpoint-40` are the two with the most
  unreadable answers, and training changed the judge's answers without improving F1.
- `research_runbook.md` gains "Exact values of the partial comparison": the confusion counts,
  intervals, exact McNemar p and validation F1 the results page cites, copied from the local
  result. It also records that two constructed training pairs contradict a rated pair.
- `research-changelog.md`: one finding (which way the McNemar p points) and three limitations
  (selection on four Different validation pairs, the two contradictory pairs, three constant fields
  in the training answer).
- The two pipeline diagrams are now `.drawio.svg` files, which GitHub draws and draw.io still edits
  (ADR-065 decision 3). The `.drawio` originals are removed. `research-run-browser.md` §5.3 and the
  note inside the 2026-10 diagram cite the new names.
- `ROUTE_MAP.md` lists the three static routes, their layout and their public access.
  `research-run-browser.md` §3 lists the six header tabs and says the row wraps on a phone.
- `methodology.md` §4.3 and `model_finetuning.md` §2.2 and §3: two statements that matched neither
  the registration nor the freeze are corrected. Training and validation pairs are synthetic and the
  donated stories are the test set only; constructed negatives raise the Different share of the
  training split without balancing it. `research-changelog.md` has the row.

### Checks

- Frontend: `pnpm lint`, `pnpm tsc --noEmit` and `pnpm build` passed. The build lists
  `/research/dataset`, `/research/docs` and `/research/results` as static. `pnpm test`: 68 files,
  653 passed. Before the two diagrams were exported, `entries.test.ts` failed on both.
- The diagrams were exported through draw.io's embed mode in a browser, because draw.io is not
  installed on this machine. Each file was then loaded as an image and compared with its source
  by eye. In the 2026-10 diagram the "accepted" label sits under the "page final" label; that
  comes from the diagram's own layout and is left alone.
- The `don-` guard went red on a planted `don-` file name before it was trusted.
- The freeze comparison went red on a changed `char_id` and on a changed `style_match` before it
  was trusted. The results tests went red on a wrong F1 planted in the page data, and
  on eleven planted changes the implementing agent reported, one at a time. The training tests
  went red on seven planted values, one at a time: epochs, scheduler, updates per seed, a
  checkpoint, the token cap, the Different count and the non-human share.
- Playwright, signed out, at 1280, 375 and 320 px: the three pages render with no console errors
  and no sideways page scroll. On the dataset page all 12 example images load, the split table
  scrolls inside its own box, and Tab reaches the header, the back link, the table and each
  source link with a visible outline. Enter on a focused "Frozen record" opens it. On the results
  page the wide table scrolls inside its own box. `/research` → "See the Judge Results" → "Back
  to Methodology" returns to `/research`.
- Header at 320, 375, 640 and 1280 px, signed out and with adjudicator markup injected into the
  page: nothing overlaps and nothing overflows. Before the wrap, the tabs ran 20 px under the
  sign-in link at 375 px. A real signed-in session was not driven.
- `/research` logs one console error from `PipelineMap.tsx` (an SVG path that uses `calc()`).
  It predates this change and is left alone.

---

## PR #113 · 2026-10-10

Run list, run detail with a pipeline graph, and a warned Langfuse link.
[PR #113](https://github.com/Hanseooo/story-buddy/pull/113) · Closes #103, #104, #107 · Refs #108, #111 · Plans A–E completed and retired

### Code

- `GET /research/runs/{job_id}` reads checkpoint history and returns a projection without raw
  story text or account ids. Annotators open approved runs, the adjudicator opens all (ADR-064).
  The route signs images for an hour through `get_signed_url(..., expires_in=3600)`.
- Public run list: failure split, unchecked pages, images per page, by-style totals, URL filters,
  and whole-row links for allowed viewers. Hidden titles are cleared before rendering.
- Run detail: a clickable 11-node pipeline graph with visit and traversal counts, ended-step
  markers and native node panels, before story, characters, page attempts, safety, timing and
  copyable JSON. Panels lead with the step's purpose and run result, with recorded results and
  timings in native disclosures, and link to each section. Drawing, checking and redrawing have
  distinct summaries. Unvisited, waiting and incomplete steps are described explicitly.
  Image checks use direct, reference-based descriptions and separate required-check issues from
  other warnings. The selected attempt is labeled "Used in the book".
  Image dialogs preserve keyboard dismissal and focus, including broken images.
- Selection clarity (2026-10-10): selected drawings say when no selection explanation was
  recorded, and explicitly acknowledge failed consistency checks. A small question-mark button
  explains the general fallback policy on hover, focus or tap. Consistency-check recorded results
  group each page once, with its drawing count, selection, attempt outcomes and warning lists.
- Shared research header on metrics, annotate and adjudicate. Researcher login can return to
  `/research/metrics/...`. Langfuse links require `NEXT_PUBLIC_SHOW_LANGFUSE_LINKS=true` and warn
  that traces contain the story before redaction. With the flag off, no trace URL reaches the
  browser: the pages no longer pass it to the hidden button.
- A run detail request whose session the backend rejects shows the error page (Retry, back link)
  instead of redirecting a signed-in user to `/login`, which sent them on to `/classroom`.

### Docs

- Accepted ADR-064, run-browser spec and route map describe the built routes and graph.
- The graph component is `PipelineGraphView.tsx` to avoid Windows resolving its import to
  `pipelineGraph.ts`. Drawing summaries include verdicts as required by the spec.
- Review fixes: readable graph/panel text contrast, mobile sheet indicator, and composition-only
  failures labeled Failed in both node summaries and page-attempt badges.
- Clarity review fix: a clean character verdict with a missing page-content result is Not checked,
  with an explanation, rather than a failed check. Its node summary counts the incomplete result
  separately. Recorded composition contradictions still count as failures.
- The spec records why the graph omits `output_mod→output_mod`: `output_mod` screens every
  finished page in one pass, so no run takes it.

### Checks

- Backend: `uv run ruff check .` passed; `uv run pytest -q`: 1,474 passed, 87 skipped,
  6 deselected. The skipped database/RLS and provider checks remain unverified.
- Frontend: `pnpm lint` and `pnpm build` passed; `pnpm test`: 61 files, 604 tests passed.
  The build used CI's placeholder public Supabase values. Next.js reports the existing
  middleware-to-proxy deprecation; that migration is outside this change.
  An earlier concurrent build/test run hit `Test timed out in 5000ms` in the gallery's first render
  test. All 10 gallery tests passed in isolation, then all 598 tests passed in a standalone run.
- Playwright: signed-out list at 1280 × 800 and 360 × 780, generic ids without titles, Langfuse
  hidden, filters survive reload, empty results clear, detail URLs redirect to login. No console errors.
- Code review fix (2026-10-10): with the flag off, the signed-out list page's HTML carried 47
  Langfuse trace URLs before the fix and 0 after, on the local dev server.
- Captured synthetic fixture: desktop graph, keyboard Enter/Escape and focus return, section
  links, phone graph scrolling within its box, 44.45 px node height, bottom sheet. No console errors.
- Clarity follow-up (2026-10-10): purpose/result and disclosure checks passed on desktop and
  360 × 780 fixtures, with 44 px disclosure targets, no horizontal overflow and no unexpected
  console errors during those checks. Judge fields captured from the supplied synthetic run
  cover a passing image with face and text warnings. The real run's new summary was inspected,
  but repeated live reloads stalled, so final layout and keyboard checks used a temporary preview,
  removed afterward. Waiting and missing-result states remain unit-checked.
- Selection follow-up (2026-10-10): the supplied synthetic run loaded successfully. Captured
  page 7 judge fields cover three failed drawings with attempt 2 selected. Regression tests first
  failed on missing selection copy, a missing page heading and Escape leaving hover help open,
  then passed. Live checks passed at 1280, 360 and 320 px: hover, focus, touch tap, Escape,
  hoverable tooltip content, 44 px help target, no horizontal overflow, eight distinct page
  headings, and panel dismissal with focus return. Browser console: 0 errors, 0 warnings.
  Backend checks were not rerun for this frontend-only follow-up.
- Traversal-count and section-link focus regressions were introduced deliberately, observed failing,
  and restored. Page integration failed before mounting the graph, then passed.
- Signed-in synthetic run: all sections, graph counts matching 39 steps, Enter/Escape/focus,
  phone scrolling and bottom sheet, image viewer, filter-preserving back link, malformed ids,
  backend outage and Retry recovery. The adjudicator header fits at phone width. No unexpected
  console errors in normal operation; the intentional outage produces the expected fetch errors.
- Browser regressions: moved visit badges away from redraw labels after a bounding-box assertion
  failed; replaced `reset()` with Next.js 16's `unstable_retry()` after Retry failed to refetch.
  Both have failing-before/passing-after evidence, including real outage/recovery.
- Local backend endpoint fetch: 5.172 s including JSON receipt/parsing for the 39-step synthetic
  run. Performance follow-up: [issue #112](https://github.com/Hanseooo/story-buddy/issues/112).
- Failed, waiting, input-blocked and checkpoint-free real runs were not identified as synthetic
  for this pass; those states and the annotator-only layout remain unit-tested. The owner approved
  pushing the branch and opening PR #113 on 2026-10-10.

---
## Direct to `main` · 2026-10-09 (agreement and sensitivity)

Objective 4's registered agreement and sensitivity analyses.
Refs [#94](https://github.com/Hanseooo/story-buddy/issues/94), #102

### Docs

- `research_runbook.md`: new section "Registered agreement and sensitivity analyses (2026-10-09)"
  with inter-rater κ, the guide-boundary split and the ambiguous-reference secondary analysis.
- `research-changelog.md`: Finding row and a κ line in §1; a Limitation row and §1 item 8 listing
  the label limitations #94 asks the write-up to carry. `group-guide.md` §5.2: κ and the secondary
  result in plain words; §6: the label limitations. `ROADMAP.md` C3-02: dated status.
- `adjudication-notes-2026-09.md`: rows 1 and 2, left as drafts, now record what was applied. Row 1
  from the round-3 labels (15 of 17 pairs Same); row 2 from the owner's recollection, unchecked.

### Checks

- Analysis script (local, git-ignored) verifies the signed lock, manifest and prediction hashes,
  and that database labels equal the freeze labels, before computing anything. No model calls.

---

## Direct to `main` · 2026-10-09

Retry count and Objective 4 table corrections from the defense-prep audit.
Closes [#109](https://github.com/Hanseooo/story-buddy/issues/109) · Refs #102, #94

### Code

- **`/research` page copy**: the pipeline map and the "Targeted Regeneration" bullet said one
  retry; the code allows three attempts with the best kept (`settings.max_scene_attempts = 3`,
  ADR-037).

### Docs

- `group-guide.md` §3: same retry correction. §5.2: the Objective 4 table adds unreadable
  (unparsed) answers per judge (3 / 40 / 44 / 8 of 329), says they score as "same character", and
  cites the local result JSON as the numbers' source.
- `research-changelog.md`: the 2026-10-08 finding row cites the same JSON and the unparsed counts.
- `system_architecture.md`: same retry correction.

### Checks

- Frontend `pnpm lint && pnpm build && pnpm test`.

---

## PR #101 · 2026-10-09

Segment species fix, Objective 4 resume, October probes, group guide.
[PR #101](https://github.com/Hanseooo/story-buddy/pull/101) · Closes #28 · Refs #65, #94, #98, #100

### Code

- **`segment`** adds a cast member when the drawing direction names it by a unique species noun
  ("the moth" adds Ashwing). `human` never matches, a noun two cast members share is skipped, and
  plurals stay groups. (`19cc743`, `docs/specs/scene-segmentation.md`)
- **`analyze`** drops a schema key that leaked into object axes. (`2b15d25`)
- **`providers`**: a fal image flagged inside an HTTP 200 is treated as a content flag. (`80ebd6f`)
- **Styles**: hidden `pixel` trial preset behind `ENABLE_PIXEL_STYLE` and
  `NEXT_PUBLIC_ENABLE_PIXEL_STYLE`, both off by default; migration `0020`; redrawn `cut_paper`
  card. (`9f9d166`)
- **Objective 4 evaluation** (`backend/finetune/evaluate.py`): validation and held-out capture
  reuse verified saved prediction files and capture only the missing ones; HTTP 401 aborts instead
  of scoring as malformed; the CLIP control reads `pooler_output`. (`4fe5072`)
- **`/research` page**: the pipeline map shows all 11 graph nodes and the models in use; it had
  said 10 nodes and named Qwen3-32B and qwen3-vl-32b, both replaced on 2026-08-11. (`a87dbfb`)

### Docs

- October model probes: findings ledger, klein probes and blinded screen, one-moment direction
  test, limitations table (`docs/capstone/model-probes-2026-10.md`). ADR-062 and ADR-063: klein
  rejected, Qwen-Image-Edit stays.
- Pipeline stage audit, provisional and AI-scored (`docs/capstone/pipeline-stage-audit-2026-10.md`).
- Plain-language start page (`docs/capstone/group-guide.md`) and research changelog
  (`docs/capstone/research-changelog.md`), both linked from `AGENTS.md`.
- Diagrams: the July LangGraph drawio renamed `langgraph_pipeline_before_2026-07.drawio`;
  `langgraph_pipeline_after_2026-10.drawio` drawn from `graph.py`, with a list of what changed.
- `ROADMAP.md`: dated status on C3-02, 04, 05 and 13; C3-10 and C3-11 closed. A stray cp1252 byte
  that made the file invalid UTF-8 replaced.
- Stale moderation text in `TECH_STACK.md`, `moderation-stack.md` and `AGENTS.md` (#28).
- `AGENTS.md` rewritten from 828 to 224 lines: wrong facts fixed (two raters plus adjudication,
  migration numbering, export cut), the build log and dated history cut, still-true gotchas moved to
  Project Invariants and a new Known Gaps section.
- Root `CHANGELOG.md` added (this file).

### Checks

- Backend: `ruff` clean; `pytest` 1457 passed, 87 skipped. CI green on `f2f8c0e`.
- Frontend: `eslint` and `tsc` clean; `vitest` 529 passed; `/research` checked in a browser.
- Fixed on the way: a checksum test only failed its file on Windows, where CRLF translation changed
  the bytes; it now writes a wrong digest instead. (`7fa2d53`)

---

## Baseline: `main` at `863a16f` · 2026-10-06

The state before PR #101, for comparison.

- **Pipeline**: 11 LangGraph nodes, the reveal included. Text `mistral-small-3.2-24b-instruct`,
  references `fal-ai/qwen-image`, scene editor `fal-ai/qwen-image-edit-2511`, product judge
  prompted `gemma-3-27b-it`. `segment` added cast members only by name.
- **Objective 4**: three Qwen3.5-9B seeds trained and backed up; no held-out result yet.
- **C3 follow-up**: the September gate audit and the C3-01 to C3-13 tasks in `ROADMAP.md`; no
  October probes, no stage audit.
- **Known stale**: `/research` said 10 nodes and named retired models; the only LangGraph diagram
  was from July and missed the reveal; #28 open.
