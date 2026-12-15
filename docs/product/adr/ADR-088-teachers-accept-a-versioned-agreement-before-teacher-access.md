# ADR-088 — Teachers accept a versioned agreement before teacher access

**Status:** Accepted (2026-12-12, owner) · follows the gate pattern of ADR-073 · spec:
`docs/specs/story-rights.md` · revisit before real children use the app

## Context

A defense panel asked how students' stories are protected from being shared outside the classroom
(owner's recollection; wording unconfirmed). The terms say students own their stories but set no
sharing duty on teachers, and no acceptance of anything is recorded. A teacher can also reset a
student's password and sign in as that student, and no reset date is stored. Background:
`.scratch/ptd-story-rights/research.md` §4 (not legal advice).

## Decision

1. **The duty is a versioned text in the database.** One table holds agreement versions (version,
   text, SHA-256), a second holds acceptances (teacher, version, SHA-256, server time). A new version
   is a new migration. Clients cannot write either table. No IP address or user agent is stored.
2. **An unaccepted teacher has no teacher access.** `auth_role()` gives them no role, so row
   policies, Storage and Realtime deny them. The backend refuses with
   `403 teacher_agreement_required`. Pages redirect to the agreement page.
3. **A failed lookup counts as not accepted.**
4. **Students see their last password reset date.** `profiles.password_reset_at` is set when a reset
   or restore password write commits, and cannot be edited from the browser.

## Consequences

- Applying the migration gates every teacher until they accept. Migration, backend and frontend ship
  together, outside any demo.
- A new teacher-facing database function or policy that does not use `auth_role()` must apply the
  same rule itself.
- The agreement is a rule and a record, not a technical barrier. Screenshots and photos of a screen
  cannot be prevented, and the product says so. Teachers still hold student passwords.
- Image links issued before the gate keep working until they expire, at most an hour (ADR-078).
- Version 1 is a draft until an adviser has read it.

## Release gate

Before real children use the app: parent or guardian consent per student, and a separate permission
for publishing, must exist. Neither is built here.

## Alternatives

- **Rely on the signup line "By signing up, you agree to…".** Rejected: no record of what was agreed.
- **A popup with "don't show again".** Rejected: browser state is not a record.
- **Block pages only.** Rejected: skipping the screen would still leave stories readable.
