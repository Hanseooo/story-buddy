import { beforeEach, expect, it, vi } from "vitest";
import TeacherAgreementPage from "./page";

const { db, redirect } = vi.hoisted(() => ({
  db: { role: "teacher", acceptance: null as { accepted_at: string } | null, error: null as { message: string } | null },
  redirect: vi.fn((path: string) => { throw new Error(`redirect:${path}`); }),
}));
vi.mock("next/navigation", () => ({ redirect, useRouter: () => ({ refresh: vi.fn() }) }));
vi.mock("@/utils/supabase/server", () => ({
  createSupabaseServerClient: async () => ({
    auth: { getUser: async () => ({ data: { user: { id: "teacher-1" } } }) },
    from: (table: string) => {
      const result = async () => table === "profiles"
        ? { data: { role: db.role, is_adjudicator: false }, error: null }
        : table === "teacher_agreement_versions"
          ? { data: { version: 1, body: "Agreement text", body_sha256: "a".repeat(64) }, error: db.error }
          : { data: db.acceptance, error: null };
      const query = { select: () => query, eq: () => query, order: () => query, limit: () => query, single: result, maybeSingle: result };
      return query;
    },
  }),
}));

beforeEach(() => { db.role = "teacher"; db.acceptance = null; db.error = null; });

const open = async (next?: string) =>
  (await TeacherAgreementPage({ searchParams: Promise.resolve(next === undefined ? {} : { next }) })).props;

it("shows the stored version and keeps a local destination", async () => {
  expect(await open("/classroom/abc")).toMatchObject({
    version: 1, text: "Agreement text", textSha256: "a".repeat(64), next: "/classroom/abc", readOnly: false,
  });
});

it.each([undefined, "/", "/teacher-agreement", "https://evil.example", "//evil.example", "/\\evil.example", "/\t/evil.example"])(
  "continues to /classroom instead of %j", async (next) => {
    expect((await open(next)).next).toBe("/classroom");
  });

it("is read-only after acceptance", async () => {
  db.acceptance = { accepted_at: "2026-12-11T12:00:00+00:00" };
  expect(await open()).toMatchObject({ readOnly: true, acceptedAt: "2026-12-11T12:00:00+00:00" });
});

it("fails to the error page when a lookup fails", async () => {
  db.error = { message: "down" };
  await expect(open()).rejects.toThrow();
});

it("sends other roles to their own area", async () => {
  db.role = "researcher";
  await expect(open()).rejects.toThrow("redirect:/annotate");
  db.role = "student";
  await expect(open()).rejects.toThrow("redirect:/s/teacher-1");
});
