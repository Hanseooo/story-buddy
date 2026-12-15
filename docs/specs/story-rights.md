# Story rights: teacher agreement and password reset date

**Date:** 2026-12-11 · **Status:** Built on `feat/story-rights` (2026-12-12), not deployed. Checked on a local Supabase stack:
unit and database tests, lint, build, and browser journeys for AC-01 to AC-04, AC-07, AC-08, AC-11,
AC-16, AC-17, AC-21 and AC-22. Hosted Supabase is untouched ·
**Research:** `.scratch/ptd-story-rights/research.md` (not legal advice)

## Purpose and scope

A defense panel asked how students' stories are protected from being shared outside the classroom
(owner's recollection; wording unconfirmed). Teachers will explicitly accept a written duty before
using the teacher side, and students will see when their password was last reset.

**Included:** the Teacher agreement (see `GLOSSARY.md`), its recorded acceptance and enforcement, a
reset date in student settings, and corrections to the terms and privacy pages.

**Excluded:** guardian consent records (SH-03), watermarks, right-click or screenshot blocking,
shorter signed links, changes to what teachers can read, and any change to classmate downloads
(ADR-072). Researchers are not asked to accept.

**Existing behavior that constrains this (read in code):**

- Terms say students own their stories. They set no sharing duty on teachers.
- Signup shows only "By signing up, you agree to…". No acceptance is recorded.
- Teacher pages read and approve books directly in Supabase, not only through the backend.
- Teachers have no PDF download. A teacher can reset a student's password, sign in as that student
  and download an approved book (inferred from code, route not run).
- A reset increments `profiles.password_reset_version`. No reset date is stored.

## Shared rules

- **SH-01 Who is gated.** Only profiles with role `teacher`. A teacher is *accepted* when a recorded
  acceptance exists for the current agreement version. Anything else, including a failed lookup,
  counts as not accepted.
- **SH-02 No promise of copy protection.** The product says that screenshots and photos of a screen
  cannot be prevented. No wording claims otherwise.
- **SH-03 Before real children.** Parent or guardian consent per student, and a separate permission
  for publishing, must exist before real children use the app. Neither is built here.

## US-01 · Accept the agreement

Applies: SH-01, SH-02

As a teacher, I want to read and accept my duty once, so that I know what I may do with students'
stories and there is a record that I agreed.

**Agreement text.** Version 1 states the following. It is a draft until an adviser has read it.

> Stories and books belong to the student who wrote the story. As a teacher I use them only to teach
> and review within my classroom. I will not post, send, print for distribution, publish, enter into
> a contest or use in research any student's story or book without written permission from the
> student's parent or guardian and the student's agreement. If it is shared with permission, I will
> credit the student as agreed and not change their words. I will not sign in to a student's account
> to obtain copies. I will delete copies I hold when the student or parent asks.

**Screen.** A page of its own, not a popup, following the student change-password pattern. It shows
a short plain summary, the full text, links to the terms and privacy pages, an unticked checkbox,
**Agree and continue**, and **Log out**. There is no "don't show again".

- AC-01. A new teacher who finishes signup lands on the agreement page before any other teacher page.
- AC-02. An existing teacher without an acceptance lands on it at their next teacher page.
- AC-03. **Agree and continue** is disabled until the box is ticked, and while saving.
- AC-04. After agreeing, the teacher continues to the page they asked for, or `/classroom`. Later
  logins do not show the agreement page for the same version.
- AC-05. **Log out** signs out and records nothing. Closing the tab or pressing Escape records
  nothing.
- AC-06. The page has loading, load-error with retry, saving and save-error states. A failed save
  keeps the teacher on the page with the box still ticked.
- AC-07. The page works by keyboard alone. The checkbox and buttons have accessible names, and an
  error receives focus.
- AC-08. After accepting, the teacher can reread the accepted text from teacher settings.

## US-02 · Keep a record that can be matched to words

Applies: SH-01

As the project owner, I want each acceptance stored with its exact text version, so that I can show
who agreed to what and when.

**Proposed design.** One table holds agreement versions (version, text, SHA-256 of the text). A
second holds acceptances (teacher, version, SHA-256, server time). The version table is the single
source of the text: the page displays what is stored. A new version is a new migration, which also
updates the quoted text on the terms page and its test (AC-27). Clients
cannot insert, change or delete either table directly; acceptance goes through the backend. No IP
address or user agent is stored.

- AC-09. Accepting version 1 stores the teacher, `1`, the hash of the displayed text and the server
  time.
- AC-10. Submitting twice, or from two tabs, leaves one acceptance for that teacher and version.
- AC-11. When version 2 exists, a teacher who accepted only version 1 is gated again. Their
  version 1 record remains.
- AC-12. Accepting a version that is no longer current is refused, records nothing, and shows the
  current text.
- AC-13. A teacher cannot read another teacher's acceptances or write a record from the browser.
- AC-14. Deleting a teacher account removes its acceptance records (proposed, so account deletion is
  not blocked).

## US-03 · Block the teacher side until accepted

Applies: SH-01

As the project owner, I want the block enforced below the page, so that skipping the screen does not
give access to students' stories.

Enforcement is at three places. This follows the student password gate (ADR-073, migration `0021`).

1. **Database.** `auth_role()` gives no teacher role to a teacher who has not accepted, so teacher
   read and update policies, Storage and Realtime deny them. The teacher's own profile row stays
   readable.
2. **Backend.** The shared current-user check refuses teacher requests with
   `403 teacher_agreement_required`, so new endpoints inherit it.
3. **Pages.** Teacher routes redirect to the agreement page.

Allowed while not accepted: the agreement page and its two operations (read the current text,
accept), sign out, the existing password change operation, and the public terms and privacy pages.
`GET /me/onboarding` also stays open, as before this change; it returns only the caller's own
onboarding state, no student data.
Everything else on the teacher side is blocked, including classrooms, roster, books, review,
settings and `/welcome`.

- AC-15. Without acceptance, a direct database read of a classroom's jobs returns no rows, and a
  direct approval update changes nothing.
- AC-16. Without acceptance, teacher endpoints return `403 teacher_agreement_required`, including
  the moderation review endpoints that do not use the teacher router.
- AC-17. Without acceptance, typing a teacher URL redirects to the agreement page.
- AC-18. After acceptance, AC-15 to AC-17 behave as they did before this change.
- AC-19. Students and researchers see no change.
- AC-20. Any database function or policy that grants teacher access without `auth_role()` is found
  and given the same rule.

| Edge case | Expected behavior | Home |
|---|---|---|
| Acceptance lookup fails | Treated as not accepted; page offers retry and sign out | SH-01, AC-06 |
| New version released while a teacher has a page open | Backend requests are refused and the next navigation shows the agreement. Until then an open page may show empty lists | AC-11, AC-16, AC-17 |
| Image link issued before the block | Works until it expires, at most one hour (as ADR-078) | Rollout |
| Student work submitted while the teacher is not accepted | Runs as usual and waits for review | AC-19 |
| Student who must change their password opens `/welcome` | Sent to change password, as on every other gated page (`/welcome` joined the middleware matcher for the teacher block) | AC-19 |

## US-04 · See when my password was reset

Applies: None

As a student, I want to see when my teacher last reset my password, so that a reset cannot happen
without leaving a trace.

A one-time popup was rejected: whoever signs in first would close it, possibly the teacher.

- AC-21. After a reset on 11 December, student settings show a permanent line such as "Your teacher
  last reset your password on 11 December 2026." It cannot be dismissed.
- AC-22. It still shows after the student changes their password. A later reset replaces the date.
- AC-23. Restoring a removed student also issues a new password, so it sets the date (proposed).
- AC-24. With no recorded date, including resets made before this change, no line is shown. The app
  does not claim there was never a reset.
- AC-25. Neither the student nor the teacher can edit or clear the date from the browser.
- AC-26. If the date cannot be loaded, settings say it could not be checked and stay usable.

## US-05 · Tell the truth in the terms and privacy pages

Applies: SH-02

As a parent or panelist, I want the public pages to match the product, so that I can rely on them.

- AC-27. Terms, teacher responsibilities, state the same duty as the current agreement version.
- AC-28. Terms state that screenshots and photos of a screen cannot be prevented.
- AC-29. Privacy says who can see a student's work: the student, their teacher, classmates for
  approved books, and authorized researchers for the cases ADR-079 allows. "Only the student and
  their teacher" is removed.
- AC-30. Privacy no longer says infrastructure is in Singapore, and names no region until the owner
  has read it from the Northflank and Supabase dashboards.
- AC-31. Both pages show a new "Last updated" date.

## Verification, rollout and risks

**Confirmed test seams:** backend endpoints, the database rules, and page redirects and rendered
screens. Existing precedents are `backend/tests/test_onboarding.py`,
`test_onboarding_database.py`, `test_rls_isolation.py` and the middleware unit tests. Database tests
need a local Supabase and do not run in CI, so their output must be shown from a local run.
Results from the local run are in the status line above.

**Rollout:** the migration (next number `0035`) is hand-run. Once it is applied, every teacher is
gated, so apply it and deploy backend and frontend together, outside any demo. Roll back by restoring
the previous `auth_role()` and the previous backend and frontend; acceptance records can stay.

**Risks:** the duty is evidence and a rule, not a technical barrier. It does not bind the child or
parent and does not replace consent. Teachers still hold student passwords. A missed teacher access
path would leave stories readable (AC-20).

## Open decisions, readiness and sources

**Before building:** done. The owner approved this spec and accepted ADR-088 (2026-12-12).

**Outside the build, does not block a demo:** an adviser reads the agreement text, and the questions
in section 7 of the research file.

**Proposed here without an explicit owner answer:** the two-table design, AC-14, AC-23, AC-30, the
plain summary, and the open-page behavior after a new version.

| Source decision | Home |
|---|---|
| Versioned acceptance recorded on the server, no "don't show again" | US-01, US-02 |
| All teacher pages blocked, new and existing accounts | US-03, AC-01, AC-02 |
| Database, backend and page enforcement | US-03 |
| Own page, not a popup | US-01 |
| Use beyond classroom needs written permission and student agreement, with credit | US-01 text |
| No signing in as a student; permanent reset date line | US-01 text, US-04 |
| Guardian consent later, before real children | SH-03 |
| Privacy fixes and screenshot statement | US-05, SH-02 |
