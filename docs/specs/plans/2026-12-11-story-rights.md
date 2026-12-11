# Plan: story rights (teacher agreement and password reset date)

**Goal.** Teachers explicitly accept a versioned written duty before any teacher-side access, and
the block holds at the database, the backend and the pages. Students see when their password was
last reset. Terms and privacy match the product.

**Source.** `docs/specs/story-rights.md` (all of it: SH-01 to SH-03, US-01 to US-05, AC-01 to AC-31,
the edge-case table, "Verification, rollout and risks"). Background, not acceptance:
`.scratch/ptd-story-rights/research.md` §4. Glossary entry **Teacher agreement** is already in the
working tree (`GLOSSARY.md`, uncommitted).

**Constraints.** `AGENTS.md` approval gates (schema, auth) are met by Task 0. Migrations are hand-run
SQL. "Middleware is the only auth gate" and "a server layout that fetches data owns it" hold. Every
async route segment ships `loading.tsx` and `error.tsx`. Spec first: the spec's status line changes in
the same change that builds it. Plans in `docs/specs/plans/` are deleted once built and the spec is
updated.

**Approach.** Copy the student password gate (ADR-073, `0021`). One migration `0035` adds two tables,
two service-only functions, a teacher clause in `auth_role()`, and a `profiles.password_reset_at`
column written by the existing password commit trigger. `get_current_user` refuses unaccepted
teachers. Middleware sends them to a new `/teacher-agreement` page. The page reads the text straight
from Supabase (read-only RLS), and acceptance goes through one backend POST.

## Execution note

Follow the tasks in order. The spec governs acceptance. If the checkout disproves a step, verify the
discrepancy, record the smallest correction that keeps the spec's behavior, and continue. A change to
agreed behavior or scope needs the owner's decision; name the work it blocks. Tick a box only after
observing its check. Save every command output under `.scratch/story-rights-<task>-<what>.txt` (the
repo's existing convention) and quote it in the report.

## Drift found while planning (code wins, spec not changed)

- Spec "Existing behavior": "Teacher pages read **and approve** books directly in Supabase." Approval
  moved to FastAPI in `0011_jobs_rejected_at.sql` (column grant revoked, policy dropped). Only reads
  are direct. AC-15's "direct approval update changes nothing" already holds for every teacher; Task 2
  still tests it as a regression.
- `/welcome` is a public role picker, not a teacher page, and it is not in the middleware matcher. The
  spec still lists it as blocked; Task 4 adds it to the matcher so a signed-in unaccepted teacher is
  redirected. Signed-out visitors see no change.
- Unrelated, not fixed here: `frontend/app/settings/page.tsx` saves the teacher's name with a direct
  `profiles` update, which the `0017` policy `using (false)` silently denies. `TECH_STACK.md:42` and
  `PRD_v2.md:428` also say Singapore; the spec scopes AC-30 to the privacy page only.

## Shared names (used across tasks)

| Name | Kind | Owner task |
|---|---|---|
| `supabase/migrations/0035_teacher_agreement.sql` | new migration | 2 |
| `public.teacher_agreement_versions (version int pk, body text, body_sha256 text, created_at)` | table | 2 |
| `public.teacher_agreement_acceptances (teacher_id uuid, version int, body_sha256 text, accepted_at timestamptz, pk (teacher_id, version))` | table | 2 |
| `public.teacher_agreement_accepted(p_user_id uuid) → boolean` | function, `service_role` only | 2 |
| `public.accept_teacher_agreement(p_user_id uuid, p_version int, p_body_sha256 text) → jsonb` | function, `service_role` only | 2 |
| `public.profiles.password_reset_at timestamptz` | column | 2 |
| `POST /me/teacher-agreement` body `{version, text_sha256}` | endpoint | 3 |
| `403 {"detail": "teacher_agreement_required"}` | error | 3 |
| `409 {"detail": "teacher_agreement_outdated"}` | error | 3 |
| `/teacher-agreement?next=<path>` | page | 4, 5 |

**Agreement version 1, exact text** (spec US-01, joined into one paragraph, single spaces, no trailing
newline, 566 characters):

```
Stories and books belong to the student who wrote the story. As a teacher I use them only to teach and review within my classroom. I will not post, send, print for distribution, publish, enter into a contest or use in research any student's story or book without written permission from the student's parent or guardian and the student's agreement. If it is shared with permission, I will credit the student as agreed and not change their words. I will not sign in to a student's account to obtain copies. I will delete copies I hold when the student or parent asks.
```

SHA-256 of its UTF-8 bytes, computed with Python `hashlib` independently of the code under test:
`6c36647392f3b0d0f8a540b809bf743ee3edb1142353a56c83365a428140cc66`. Tests use these two literals.

---

## Task 0 · Blocker: owner approval and ADR-088

Blocks Tasks 2–9. Task 1 may run before it.

- [ ] Draft `docs/product/adr/ADR-088-teachers-accept-a-versioned-agreement-before-teacher-access.md`
      in the ADR-087 format: context (panel question, research §4), decision (two tables, `auth_role()`
      teacher clause, backend and middleware gate, reset date column), consequences (every teacher is
      gated on apply; failed lookup = not accepted; duty is evidence, not a barrier; revisit before real
      children with SH-03). Add its row to `docs/product/ADRs.md` with status `Proposed`.
- [ ] Ask the owner to approve `docs/specs/story-rights.md` and accept ADR-088. Also put to them the
      items the spec marks "proposed without an explicit owner answer": the two-table design, AC-14,
      AC-23, AC-30, the open-page behavior, and the summary wording drafted in Task 5.
- [ ] Done when: spec status reads approved, ADR-088 row reads `Accepted (<date>, owner)`.

## Task 1 · Baseline

- [ ] `cd backend && uv sync --frozen && uv run ruff check . && uv run pytest` → record pass/fail
      counts. The 6 `test_pdf_export.py` failures on plain Windows are known (AGENTS.md).
- [ ] `cd frontend && pnpm install --frozen-lockfile && pnpm lint && pnpm build && pnpm test` → record.
- [ ] Start a local Supabase with migrations `0001`–`0034` applied, then
      `SUPABASE_DB_URL=<local url> uv run pytest tests/test_rls_isolation.py tests/test_onboarding_database.py tests/test_annotations_rls.py tests/test_auth_schema.py -v`
      → record. If no local Supabase is available, say so: every DB check below becomes
      *inconclusive*, not passed.

## Task 2 · Migration 0035 and database tests (US-02, US-03 database layer, US-04 storage, AC-20)

Files: create `supabase/migrations/0035_teacher_agreement.sql`; change
`backend/tests/test_rls_isolation.py` (helper `_profile`); create
`backend/tests/test_teacher_agreement_database.py`. Read first: `0021_account_onboarding.sql` (the
current `auth_role()` and `finish_password_operation()` bodies), `0026_teacher_review_notes.sql`
(jsonb status pattern), `tests/test_onboarding_database.py` (fixtures `db`, `student`, `operation`,
`auth_update`).

**Red first.**

- [ ] In `test_rls_isolation.py`, give `_profile` a keyword `agreement: bool = True`. When
      `role == "teacher"` and `agreement` is true, insert the teacher's acceptance of the current
      version (`insert into teacher_agreement_acceptances select %s, version, body_sha256 from
      teacher_agreement_versions order by version desc limit 1`). This keeps every existing teacher RLS
      test meaning "accepted teacher" (AC-18). Without the migration this helper fails with "relation
      does not exist", which is the expected red.
- [ ] Write `test_teacher_agreement_database.py` reusing the `db` fixture pattern and helpers from
      `test_rls_isolation.py`. Cases, each with hand-worked expectations:
  1. **Version 1 stored (US-02).** `select version, body, body_sha256 from teacher_agreement_versions`
     → exactly `[(1, <v1 text>, "6c3664…cc66")]`.
  2. **Gate (AC-15, SH-01).** Teacher created with `agreement=False`, owning a classroom with a student
     job and a storage object (`_storage_obj`). As that teacher (`_as_user`):
     `select public.auth_role()` → `None`; jobs → `[]`; classrooms → `[]`; student profiles → `[]`;
     own profile → `[(teacher,)]`; storage object → `[]`; `update jobs set approved_at = now()` raises
     `InsufficientPrivilege` and, after `reset role`, `approved_at` is still null.
  3. **Accept and unblock (AC-09, AC-18).** As superuser,
     `select public.accept_teacher_agreement(t, 1, '<hash>')` → jsonb with `status` 200 and
     `accepted_at`. Row: `(t, 1, '<hash>')`. Then as the teacher, `auth_role()` → `'teacher'` and the
     job, classroom, student profile and storage object are visible.
  4. **Idempotent (AC-10).** Call accept twice → one row, the same `accepted_at`.
  5. **Wrong version or hash (AC-12).** `accept(t, 2, hash)` and `accept(t, 1, '0'*64)` → `status`
     409, `detail` `teacher_agreement_outdated`, zero rows.
  6. **New version regates (AC-11).** After accepting v1, insert version 2 as superuser → teacher's
     `auth_role()` is `None`, v1 row remains, `accept(t, 1, v1 hash)` → 409.
  7. **Browser cannot write or peek (AC-13).** As teacher A (accepted): select of teacher B's
     acceptances → `[]`; insert into acceptances raises `InsufficientPrivilege`; executing
     `accept_teacher_agreement` and `teacher_agreement_accepted` each raise `InsufficientPrivilege`;
     update/delete of versions raise `InsufficientPrivilege`.
  8. **Non-teachers refused.** `accept(<student id>, 1, hash)` → status 403, `teachers_only`.
  9. **Account deletion (AC-14).** Delete the teacher's profile row as superuser → acceptance rows for
     that teacher are gone.
  10. **Reset date (AC-21–AC-25).** Using `student`, `operation`, `auth_update` from
      `test_onboarding_database.py`: new student → `password_reset_at` null (AC-24). Reset committed →
      not null. Set it to `'2026-01-01'` as superuser, then a student `change` commits → still
      `2026-01-01` (AC-22 first half). Another reset → no longer `2026-01-01` (replaced). Remove and
      `restore` → replaced again (AC-23). As the student and as the teacher,
      `update profiles set password_reset_at = null` → rowcount 0 (AC-25).
  11. **Students and researchers unchanged (AC-19).** A completed student and a researcher still get
      `auth_role()` `'student'` / `'researcher'`.
- [ ] Run `SUPABASE_DB_URL=… uv run pytest tests/test_teacher_agreement_database.py -v` → red for the
      reason "relation/function does not exist".

**Implement** `0035_teacher_agreement.sql`, one `begin; … commit;`:

- [ ] Header comment: spec path, ADR-088, "Applying this gates every teacher. Deploy with the matching
      backend and frontend. Rollback: re-run the `auth_role()` definition from 0021; the tables and
      column can stay."
- [ ] Both tables with RLS enabled; `revoke all … from public, anon, authenticated`;
      `grant select … to authenticated` on both; `grant all … to service_role`. Policies:
      versions `for select to authenticated using (true)`; acceptances
      `for select to authenticated using (teacher_id = auth.uid())`. Acceptances:
      `teacher_id references public.profiles(id) on delete cascade`,
      `version references public.teacher_agreement_versions(version)`, `accepted_at default now()`.
      `body_sha256` has `check (body_sha256 ~ '^[0-9a-f]{64}$')`.
- [ ] Insert version 1 with the hash computed once from one literal:
      ```sql
      insert into public.teacher_agreement_versions (version, body, body_sha256)
      select 1, body, encode(sha256(convert_to(body, 'UTF8')), 'hex')
      from (values ($agreement$<v1 text>$agreement$)) v(body);
      ```
- [ ] `teacher_agreement_accepted(p_user_id)`: `language sql stable security definer set search_path = ''`;
      true when an acceptance exists for `max(version)`. Revoke from public/anon/authenticated, grant
      to `service_role`.
- [ ] `accept_teacher_agreement(...)`: plpgsql, security definer, `search_path = ''`, returns jsonb in
      the `0026` style: 403 `teachers_only` unless the profile role is `teacher`; 409
      `teacher_agreement_outdated` unless `p_version` and `p_body_sha256` equal the newest version's;
      else `insert … on conflict (teacher_id, version) do nothing`, then return 200 with the stored
      `accepted_at`. Same grants as above.
- [ ] `create or replace function public.auth_role()`: the 0021 body plus one branch,
      `when role = 'teacher' and not public.teacher_agreement_accepted(id) then null`. Keep
      `stable security definer set search_path = ''`. Do not revoke its default execute grant: Task 4
      calls it from the browser session.
- [ ] `alter table public.profiles add column password_reset_at timestamptz;` and
      `create or replace function onboarding_private.finish_password_operation()` with the 0021 body,
      where the non-`change` branch becomes
      `update public.profiles set password_reset_at = now(), removed_at = case when op.kind = 'restore' then null else removed_at end where id = new.id;`
      (so a reset is dated when Auth's password write commits, not when it is reserved).
- [ ] Rerun the new file → green. Rerun Task 1's DB command → same results as baseline (AC-18).
- [ ] **AC-20 audit.** Against the migrated local DB, run and save:
      ```sql
      select schemaname, tablename, policyname, permissive, roles, cmd, qual, with_check
      from pg_policies where schemaname in ('public','storage','realtime')
        and coalesce(qual,'') || coalesce(with_check,'') not like '%auth_role()%';
      select p.oid::regprocedure, p.prosecdef from pg_proc p join pg_namespace n on n.oid = p.pronamespace
      where n.nspname in ('public','storage') and has_function_privilege('authenticated', p.oid, 'execute');
      ```
      Expected policy rows, each justified in the report: `students read own profile` (own row),
      `service_role only updates profiles` (false), `feature images require guarded delivery`
      (restrictive), the two new agreement policies, and any non-teacher research policies. Any other
      row that grants a teacher access gets the teacher clause in this migration, plus a case in the
      database test. Any `security definer` function executable by `authenticated` that returns
      student data gets the same check.

## Task 3 · Backend gate and acceptance endpoint (US-02 write path, US-03 backend, AC-16, AC-19)

Files: change `backend/app/auth.py`, `backend/app/main.py`; create `backend/app/teacher_agreement.py`
and `backend/tests/test_teacher_agreement.py`; adjust the mock in `backend/tests/test_review_notes.py`.
Read first: `app/auth.py` (`get_current_user`), `app/onboarding.py`, `tests/test_onboarding.py`
(the `account` fixture and the un-overridden dependency case at its end), `tests/test_review_notes.py`
(`boundary` fixture).

**Red first** in `tests/test_teacher_agreement.py`, mocking only the Supabase client (patch
`app.auth.get_supabase_client` and the new module's client), never overriding `get_current_user`.
`rpc` is a `side_effect` keyed by function name:

- [ ] Unaccepted teacher (`teacher_agreement_accepted` → `False`): `POST /classrooms` and
      `GET /teacher/moderation-policy` and `PATCH /me/avatar` → 403
      `{"detail": "teacher_agreement_required"}` (AC-16, including a hold-router endpoint). Assert the
      RPC received `{"p_user_id": "teacher-1"}`.
- [ ] Lookup raises, or returns `None` → same 403 (SH-01).
- [ ] Completed student on `PATCH /me/avatar` → not 403, and `teacher_agreement_accepted` never called
      (AC-19).
- [ ] `POST /me/teacher-agreement` as the unaccepted teacher with
      `{"version": 1, "text_sha256": "6c3664…cc66"}` → 200 `{"version": 1, "accepted_at": "<rpc value>"}`,
      `Cache-Control: no-store`, and `accept_teacher_agreement` received
      `{"p_user_id": "teacher-1", "p_version": 1, "p_body_sha256": "6c3664…cc66"}`.
- [ ] RPC returns `{"status": 409, "detail": "teacher_agreement_outdated"}` → 409 with that detail
      (AC-12). `{"status": 403, …}` → 403. RPC raises → 503 `teacher_agreement_unavailable`.
- [ ] `text_sha256` not matching `^[0-9a-f]{64}$`, or `version` < 1 → 422, RPC not called.
- [ ] Run `uv run pytest tests/test_teacher_agreement.py -v` → red: 404 on the new path and no 403 on
      the gated paths.

**Implement.**

- [ ] `get_current_user`: after the student branch, when `profile["role"] == "teacher"` and
      `request.url.path != "/me/teacher-agreement"`, call
      `rpc("teacher_agreement_accepted", {"p_user_id": str(result.user.id)})`; anything but `True`,
      including an exception, raises `HTTPException(403, "teacher_agreement_required")`. The existing
      `/me/password` and `/me/onboarding` exemption stays as is (password change stays allowed).
- [ ] `app/teacher_agreement.py`: `teacher_agreement_router = APIRouter()`, one
      `POST /me/teacher-agreement` with a Pydantic body (`version: int = Field(ge=1)`,
      `text_sha256: str` with `pattern=r"^[0-9a-f]{64}$"`), `Depends(get_current_user)`, maps the jsonb
      status as `review_notes._note` does, sets `Cache-Control: no-store`. No GET: the page reads the
      text through RLS (Task 5). Include the router in `app/main.py` next to `onboarding_router`.
- [ ] Rerun the new file → green. Run `uv run ruff check . && uv run pytest` → compare with Task 1.
      Expected new failures: `test_review_notes.py`, whose `sb.rpc` returns a note for every name.
      Fix the mock (not the expectations) so `teacher_agreement_accepted` returns `True` and other names
      keep the note payload; say why in the report. Any other new failure is a finding, not a mock to
      loosen.

## Task 4 · Middleware redirect (AC-01, AC-02, AC-04, AC-17, AC-19)

Files: `frontend/middleware.ts`, `frontend/middleware.test.ts` (pure guards),
`frontend/utils/supabase/middleware.test.ts` (whole middleware with mocked `@supabase/ssr`).

- [ ] **Red.** In `middleware.test.ts`, a new `describe` for exported
      `guardTeacherAgreement(pathname, role, acceptedRole)`:
      teacher with `acceptedRole` `null` on `/classroom` → `/teacher-agreement?next=/classroom`;
      `/classroom/abc/books` → `…?next=/classroom/abc/books`; `/settings` → `…?next=/settings`;
      `/`, `/welcome`, `/annotate` → `/teacher-agreement`; `/teacher-agreement` → `null`;
      teacher with `acceptedRole` `"teacher"` → `null` everywhere; `role` `"student"` or
      `"researcher"` → `null`. Extend `guardRequest`'s unauthenticated list test:
      `/teacher-agreement` signed out → `/login?next=/teacher-agreement`.
- [ ] **Red.** In `utils/supabase/middleware.test.ts`, add `rpc` to the mocked client and a teacher
      profile case: `rpc("auth_role")` resolving `{data: null}` on `/classroom` → `location` is
      `…/teacher-agreement?next=/classroom` and refreshed cookies are kept; `{error: {...}}` → same
      (SH-01); `{data: "teacher"}` → 200. The student cases must not call `rpc`.
- [ ] Run `pnpm exec vitest run middleware.test.ts utils/supabase/middleware.test.ts` → red (export
      missing).
- [ ] **Implement.** Export `guardTeacherAgreement`; `next` is added only for `/classroom…` and
      `/settings`. In `middleware`, only when the profile role is `teacher`, call
      `supabase.rpc("auth_role")`; pass `error ? null : data`. Order:
      `onboardingRedirect ?? teacherRedirect ?? guardRequest(...)`. Add `/teacher-agreement` to the
      `guardRequest` signed-out list and add `"/teacher-agreement"` and `"/welcome"` to `matcher`.
      `/terms`, `/privacy` and `/auth/signout` stay outside the matcher.
- [ ] Rerun both files → green.

## Task 5 · Agreement page (US-01, AC-01–AC-08, SH-02)

Files: create `frontend/app/teacher-agreement/{page.tsx, AgreementForm.tsx, AgreementForm.test.tsx,
loading.tsx, error.tsx}`. Pattern to copy: `frontend/app/s/[profileId]/change-password/` (own page, no
shell, focused alert, sign-out form posting to `/auth/signout`). Not wrapped in `TeacherShell`.

- [ ] **Red** `AgreementForm.test.tsx` (mock `@/lib/supabaseClient` session and `fetch`, stub
      `location.replace`, mock `next/navigation` `useRouter().refresh`), props
      `{version: 1, text: <v1 text>, textSha256: "6c3664…cc66", next: "/classroom/abc"}`:
  1. Full text and the summary render; checkbox unticked; **Agree and continue** disabled; links to
     `/terms` and `/privacy`; a **Sign out** button inside a form with `action="/auth/signout"` (AC-05,
     AC-03).
  2. Tick → enabled. Click, then submit again while saving → one `fetch` to
     `${NEXT_PUBLIC_API_BASE_URL}/me/teacher-agreement`, `POST`, bearer token, body
     `{"version": 1, "text_sha256": "6c3664…cc66"}`; button reads "Saving…" and is disabled; on 200
     `location.replace("/classroom/abc")` (AC-03, AC-04, AC-10).
  3. 500 or network rejection → an alert with role `alert` receives focus, the box stays ticked, the
     button is enabled again, `location.replace` not called (AC-06, AC-07).
  4. 409 `teacher_agreement_outdated` → `refresh` called, box unticked, alert says the agreement changed
     and to read the new version (AC-12).
  5. 401 → alert "Your session has ended. Sign out and sign in again."
  6. `readOnly` with `acceptedAt` → no checkbox, no agree button, a line
     "You accepted this agreement on 11 December 2026." (fixture `2026-12-11T12:00:00+00:00`), and a
     **Back to settings** link to `/settings` (AC-08).
  7. Pressing Escape records nothing: no `fetch` (AC-05).
- [ ] Run `pnpm exec vitest run app/teacher-agreement/AgreementForm.test.tsx` → red (module missing).
- [ ] **Implement `page.tsx`** (server component, `searchParams` is a Promise in Next 16; check
      `node_modules/next/dist/docs/` per `frontend/AGENTS.md`): `createSupabaseServerClient`;
      `auth.getUser()`; no user → `throw` (invariant: never `redirect("/login")` here). Read own profile
      role; researcher → `redirect(is_adjudicator ? "/adjudicate" : "/annotate")`, student →
      `redirect("/s/<id>")`, as `getTeacherContext` does. Read the newest version
      (`teacher_agreement_versions`, `order("version", {ascending: false}).limit(1).single()`) and own
      acceptance for it (`maybeSingle()`). Any Supabase error → `throw` so `error.tsx` shows it (edge
      case "lookup fails"). `next`: `safe(next)`; null, `/`, or starting `/teacher-agreement` →
      `/classroom`. Render `AgreementForm` with `readOnly` when an acceptance exists.
- [ ] **Implement `AgreementForm.tsx`** (client). Native `<input type="checkbox">` with a `<label>`
      "I have read the teacher agreement and I agree to it." Text in a `<blockquote>` with
      `whitespace-pre-line`. Busy guard with a ref, as `PasswordForm` does. Copy for the page:
      heading "Teacher agreement"; summary, a draft for the owner (Task 0):
      - Students own the stories and books they write.
      - Use them only to teach and review in your classroom.
      - Anything more needs written permission from a parent or guardian and the student's agreement.
      - Don't sign in to a student's account to get copies.
      - StoryBuddy cannot stop screenshots or photos of a screen. This agreement is your promise. (SH-02)
- [ ] `loading.tsx`: `role="status"` "Loading the teacher agreement…". `error.tsx`: "We couldn't load
      the teacher agreement", **Try again** (`reset`) and **Sign out** form (AC-06 load-error).
- [ ] Rerun the test → green. `pnpm lint && pnpm build` → green.

## Task 6 · Reread link in teacher settings (AC-08)

- [ ] **Red** in `frontend/app/settings/page.test.tsx`: after load, a link named "Read the teacher
      agreement" has `href` `/teacher-agreement`. Run the file → red.
- [ ] Add a short "Teacher agreement" section with that link in `frontend/app/settings/page.tsx`,
      matching the page's existing section markup. Rerun → green.

## Task 7 · Reset date on student settings (US-04, AC-21–AC-26)

Files: `frontend/app/s/[profileId]/settings/page.tsx` and its `page.test.tsx`.

- [ ] **Red**, using the file's `mockFrom` chain:
  1. `single` resolves `{data: {avatar_id: null, display_nickname: "Mia", password_reset_at:
     "2026-12-11T12:00:00+00:00"}}` → text "Your teacher last reset your password on 11 December 2026."
     and no dismiss/close control near it (AC-21).
  2. `password_reset_at: null` → no text matching `/last reset/` (AC-24).
  3. `single` resolves `{data: null, error: {message: "x"}}` → "We couldn't check when your password
     was last reset." and the password form is still usable (AC-26).
  Run the file → red.
- [ ] Implement: add `password_reset_at` to the existing `profiles` select; keep a three-state value
      (unknown / none / date) and set the error state from `error`. Format with
      `toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric" })` in the
      browser's time zone. Place the line in the password section. Rerun → green.

## Task 8 · Terms and privacy (US-05, AC-27–AC-31, SH-02)

Files: `frontend/app/terms/page.tsx`, `frontend/app/privacy/page.tsx`; create
`frontend/app/terms/page.test.tsx` and `frontend/app/privacy/page.test.tsx` (render and query text).

- [ ] **Red.** Terms: contains the v1 text verbatim (AC-27); contains "cannot prevent screenshots or
      photos of a screen" (AC-28); "Last updated: December 2026" (AC-31). Privacy: no "Only the student
      and their teacher" and no "Singapore" (AC-29, AC-30); names classmates (approved books) and
      authorized researchers; "Last updated: December 2026". Run both → red.
- [ ] Terms §2 "Teacher Responsibilities": add an item **Teacher Agreement:** "Before using the teacher
      side, each teacher accepts the teacher agreement. Version 1 reads:" followed by the v1 text in a
      `<blockquote>`. §4 "Ownership": append "Story Buddy cannot prevent screenshots or photos of a
      screen." Update the date.
- [ ] Privacy "Classroom Isolation": replace the second sentence with "A student's work can be seen by
      the student, their teacher, classmates once the teacher approves the book, and authorized
      project researchers, who can also see stories that failed or were not approved." Delete "All
      infrastructure is hosted securely in the Singapore region." Update the date.
- [ ] Rerun → green.

## Task 9 · Docs, full verify, end-to-end

- [ ] Docs in the same change: spec status line → built, with what is verified; `CHANGELOG.md` entry;
      ADR-088 row status note "implemented"; commit `GLOSSARY.md`. Grep for `password_reset_version`
      mentions in `docs/specs/account-onboarding.md` and add a one-line pointer to the new date column
      if that spec lists `profiles` columns. Delete this plan once all tasks are ticked (AGENTS.md).
- [ ] Full verify: `cd backend && uv run ruff check . && uv run pytest`; the DB command from Task 1
      plus `tests/test_teacher_agreement_database.py`; `cd frontend && pnpm lint && pnpm build &&
      pnpm test`. Compare counts with Task 1.
- [ ] **End-to-end (the goal).** Local Supabase with `0035` applied, `uv run uvicorn app.main:app
      --reload`, `pnpm dev`, driven with `playwright-cli`. Accounts are throwaway local ones; ask the
      owner before the first sign-in (login wall rule).
  1. New teacher signs up → lands on `/teacher-agreement` (AC-01). Tab to the checkbox, Space, Enter on
     **Agree and continue** → `/classroom` (AC-03, AC-04, AC-07). Sign out, sign in → `/classroom`
     directly (AC-04).
  2. Second teacher with an existing classroom and no acceptance opens `/classroom/<id>/books` →
     agreement page with `next` kept (AC-02, AC-17); a direct `curl` to `POST /classrooms` with that
     teacher's token → 403 `teacher_agreement_required` (AC-16).
  3. Accepted teacher opens settings → "Read the teacher agreement" → read-only text (AC-08).
  4. Teacher resets a student; student signs in with the secret word, changes password, opens settings
     → reset line with today's date (AC-21, AC-22).
  5. Insert version 2 by SQL → the accepted teacher's next navigation shows the agreement (AC-11).
  6. Browser console clean on each page. Save screenshots and command output under `.scratch/`.
  Anything not driven is reported as unverified.

## Rollout (from the spec, for the owner)

Apply `0035` by hand and deploy backend and frontend together, outside any demo: once applied, every
teacher is gated until they accept. Image links issued before the gate keep working until they expire,
at most an hour (ADR-078). Rollback: re-run 0021's `auth_role()` and redeploy the previous backend
and frontend; acceptance rows and the date column can stay.

## Traceability

| Spec item | Task |
|---|---|
| SH-01 failed lookup = not accepted | 2 (case 2), 3, 4, 5 (error.tsx) |
| SH-02 no copy-protection promise | 5 (summary), 8 |
| SH-03 guardian consent | Out of build; recorded in ADR-088 consequences (Task 0) |
| AC-01, AC-02, AC-17 | 4, 9 |
| AC-03–AC-07 | 5, 9 |
| AC-08 | 5, 6, 9 |
| AC-09–AC-14 | 2, 3 |
| AC-15, AC-18, AC-19 | 2, 3, 4 |
| AC-16 | 3, 9 |
| AC-20 | 2 (audit) |
| AC-21–AC-26 | 2 (case 10), 7, 9 |
| AC-27–AC-31 | 8 |
| Edge: new version with an open page | 2 (case 6), 3, 4, 9 step 5 |
| Edge: image link issued before the block | Rollout note (ADR-078), not tested |
| Edge: student work while teacher not accepted | 2 (case 11), 3 (student case) |
| Before building: approval and ADR-088 | 0 |

No check in this plan has been run yet. Everything above is a planned check, not recorded evidence.
