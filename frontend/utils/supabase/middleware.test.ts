import { beforeEach, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";
import { middleware } from "@/middleware";

const { profile, rpc } = vi.hoisted(() => ({
  profile: { role: "student", password_reset_version: 0, password_completed_version: 0 },
  rpc: vi.fn(),
}));

vi.mock("@supabase/ssr", () => ({
  createServerClient: (_url: string, _key: string, options: {
    cookies: { setAll: (cookies: { name: string; value: string; options: { httpOnly: boolean; path: string } }[]) => void };
  }) => ({
    auth: { getUser: async () => {
      options.cookies.setAll([{ name: "sb-test-auth-token", value: "refreshed-fixture", options: { httpOnly: true, path: "/" } }]);
      return { data: { user: { id: "student-1" } }, error: null };
    } },
    from: () => ({ select: () => ({ eq: () => ({ single: async () => ({ data: profile, error: null }) }) }) }),
    rpc,
  }),
}));

beforeEach(() => { profile.role = "student"; profile.password_reset_version = 0; rpc.mockReset(); });

it("returns refreshed cookies on a completed student's product response", async () => {
  const response = await middleware(new NextRequest("https://storybuddy.example/s/student-1"));
  expect(response.status).toBe(200);
  expect(rpc).not.toHaveBeenCalled();
  expect(response.cookies.get("sb-test-auth-token")).toMatchObject({ value: "refreshed-fixture", httpOnly: true, path: "/" });
});

it("keeps refreshed cookies when redirecting a required student", async () => {
  profile.password_reset_version = 1;
  const response = await middleware(new NextRequest("https://storybuddy.example/s/student-1/gallery"));
  expect(response.headers.get("location")).toBe("https://storybuddy.example/s/student-1/change-password");
  expect(response.cookies.get("sb-test-auth-token")).toMatchObject({ value: "refreshed-fixture", httpOnly: true, path: "/" });
});

it.each([
  ["no teacher role", { data: null, error: null }],
  ["a failed lookup", { data: null, error: { message: "down" } }],
])("sends a teacher with %s to the agreement and keeps refreshed cookies", async (_name, result) => {
  profile.role = "teacher";
  rpc.mockResolvedValue(result);
  const response = await middleware(new NextRequest("https://storybuddy.example/classroom"));
  expect(rpc).toHaveBeenCalledWith("auth_role");
  expect(response.headers.get("location")).toBe("https://storybuddy.example/teacher-agreement?next=/classroom");
  expect(response.cookies.get("sb-test-auth-token")).toMatchObject({ value: "refreshed-fixture" });
});

it("lets an accepted teacher through", async () => {
  profile.role = "teacher";
  rpc.mockResolvedValue({ data: "teacher", error: null });
  const response = await middleware(new NextRequest("https://storybuddy.example/classroom"));
  expect(response.status).toBe(200);
});
