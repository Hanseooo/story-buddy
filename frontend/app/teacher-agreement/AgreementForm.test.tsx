import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import AgreementForm from "./AgreementForm";

const { replace, refresh, getSession } = vi.hoisted(() => ({ replace: vi.fn(), refresh: vi.fn(), getSession: vi.fn() }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ refresh }) }));
vi.mock("@/lib/supabaseClient", () => ({ supabase: { auth: { getSession } } }));

const V1_TEXT = "Stories and books belong to the student who wrote the story. As a teacher I use them only to teach and review within my classroom. I will not post, send, print for distribution, publish, enter into a contest or use in research any student's story or book without written permission from the student's parent or guardian and the student's agreement. If it is shared with permission, I will credit the student as agreed and not change their words. I will not sign in to a student's account to obtain copies. I will delete copies I hold when the student or parent asks.";
const V1_HASH = "6c36647392f3b0d0f8a540b809bf743ee3edb1142353a56c83365a428140cc66";
const props = { version: 1, text: V1_TEXT, textSha256: V1_HASH, next: "/classroom/abc" };

beforeEach(() => {
  vi.clearAllMocks();
  getSession.mockResolvedValue({ data: { session: { access_token: "teacher-session" } } });
  vi.stubGlobal("location", { ...window.location, replace });
});
afterEach(() => vi.unstubAllGlobals());

const box = () => screen.getByRole("checkbox", { name: "I have read the teacher agreement and I agree to it." });
const agree = () => screen.getByRole("button", { name: "Agree and continue" });
function tickAndAgree() {
  fireEvent.click(box());
  fireEvent.click(agree());
}

it("shows the whole agreement, unticked, with its links and a way out", () => {
  render(<AgreementForm {...props} />);
  expect(screen.getByText(V1_TEXT)).toBeInTheDocument();
  expect(screen.getByText(/cannot stop screenshots or photos of a screen/i)).toBeInTheDocument();
  expect(box()).not.toBeChecked();
  expect(agree()).toBeDisabled();
  expect(screen.getByRole("link", { name: /terms/i })).toHaveAttribute("href", "/terms");
  expect(screen.getByRole("link", { name: /privacy/i })).toHaveAttribute("href", "/privacy");
  expect(screen.getByRole("button", { name: "Log out" }).closest("form")).toHaveAttribute("action", "/auth/signout");
});

it("records once with the shown version and hash, then continues", async () => {
  let respond!: (value: { ok: boolean; status: number }) => void;
  const request = vi.fn().mockReturnValue(new Promise((resolve) => { respond = resolve; }));
  vi.stubGlobal("fetch", request);
  render(<AgreementForm {...props} />);
  tickAndAgree();
  const saving = screen.getByRole("button", { name: "Saving…" });
  expect(saving).toBeDisabled();
  fireEvent.submit(saving.closest("form")!);
  await waitFor(() => expect(request).toHaveBeenCalled());
  respond({ ok: true, status: 200 });
  await waitFor(() => expect(replace).toHaveBeenCalledWith("/classroom/abc"));
  expect(request).toHaveBeenCalledTimes(1);
  const [url, init] = request.mock.calls[0];
  expect(url).toMatch(/\/me\/teacher-agreement$/);
  expect(init.method).toBe("POST");
  expect(init.headers.Authorization).toBe("Bearer teacher-session");
  expect(JSON.parse(init.body)).toEqual({ version: 1, text_sha256: V1_HASH });
});

it.each([
  ["a server error", () => Promise.resolve({ ok: false, status: 500 }), /couldn't save/i],
  ["a network failure", () => Promise.reject(new TypeError("network")), /couldn't save/i],
  ["an ended session", () => Promise.resolve({ ok: false, status: 401 }), "Your session has ended. Sign out and sign in again."],
])("keeps the teacher here with the box ticked after %s", async (_name, respond, message) => {
  vi.stubGlobal("fetch", vi.fn(respond));
  render(<AgreementForm {...props} />);
  tickAndAgree();
  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent(message);
  expect(alert).toHaveFocus();
  expect(box()).toBeChecked();
  expect(agree()).toBeEnabled();
  expect(replace).not.toHaveBeenCalled();
});

it("reloads and unticks when the agreement changed", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => ({ ok: false, status: 409 })));
  render(<AgreementForm {...props} />);
  tickAndAgree();
  expect(await screen.findByRole("alert")).toHaveTextContent(/agreement changed.*read the new version/i);
  expect(refresh).toHaveBeenCalled();
  expect(box()).not.toBeChecked();
});

it("is read-only once accepted", () => {
  render(<AgreementForm {...props} readOnly acceptedAt="2026-12-11T12:00:00+00:00" />);
  expect(screen.queryByRole("checkbox")).toBeNull();
  expect(screen.queryByRole("button", { name: /agree/i })).toBeNull();
  expect(screen.getByText("You accepted this agreement on 11 December 2026.")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Back to settings" })).toHaveAttribute("href", "/settings");
});

it("records nothing on Escape", () => {
  const request = vi.fn();
  vi.stubGlobal("fetch", request);
  render(<AgreementForm {...props} />);
  fireEvent.click(box());
  fireEvent.keyDown(box(), { key: "Escape" });
  expect(request).not.toHaveBeenCalled();
});
