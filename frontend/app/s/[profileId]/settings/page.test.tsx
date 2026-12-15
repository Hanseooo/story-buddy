import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { expect, it, vi, beforeEach, describe } from "vitest";
import SettingsPage from "./page";
import { AVATAR_IDS } from "@/lib/avatars";

// Mock next/navigation for useParams
const mockRefresh = vi.hoisted(() => vi.fn());
vi.mock("next/navigation", () => ({
  useParams: () => ({ profileId: "student-123" }),
  useRouter: () => ({ refresh: mockRefresh }),
}));

const mockUpdateUser = vi.hoisted(() => vi.fn());
const mockGetSession = vi.hoisted(() => vi.fn());
const mockFrom = vi.hoisted(() => vi.fn());

vi.mock("@/lib/supabaseClient", () => ({
  supabase: {
    auth: {
      getSession: mockGetSession,
    },
    from: mockFrom,
  },
}));

// Default: from returns avatar_id: null (avatar tests override per-test)
function setupDefaultFrom(avatar_id: string | null = null, display_nickname = "Mia") {
  mockFrom.mockReturnValue({
    select: vi.fn().mockReturnValue({
      eq: vi.fn().mockReturnValue({
        single: vi.fn().mockResolvedValue({ data: { avatar_id, display_nickname } }),
      }),
    }),
  });
}

describe("Settings — password change", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockGetSession.mockResolvedValue({ data: { session: { access_token: "student-session" } } });
    vi.stubGlobal("fetch", vi.fn(async (_url, options) => {
      const result = await mockUpdateUser(JSON.parse(options.body));
      return { ok: !result.error, status: result.error?.status ?? 400,
        json: async () => result.error ? { detail: result.error.code } : {} };
    }));
    setupDefaultFrom();
  });

  it("renders new-password and confirm-password fields", () => {
    render(<SettingsPage />);
    expect(screen.getByLabelText(/current password/i)).toBeDefined();
    expect(screen.getByLabelText(/new password/i)).toBeDefined();
    expect(screen.getByLabelText(/confirm password/i)).toBeDefined();
    expect(screen.getByRole("button", { name: /save password/i })).toBeDefined();
  });

  it("shows teacher reminder on success", async () => {
    mockUpdateUser.mockResolvedValueOnce({ error: null });
    render(<SettingsPage />);

    fireEvent.change(screen.getByLabelText(/current password/i), { target: { value: "oldpass123" } });

    fireEvent.change(screen.getByLabelText(/new password/i), { target: { value: "newpass123" } });
    fireEvent.change(screen.getByLabelText(/confirm password/i), { target: { value: "newpass123" } });
    fireEvent.click(screen.getByRole("button", { name: /save password/i }));

    await waitFor(() => {
      expect(screen.getByRole("status")).toHaveTextContent(
        /if you forget it, ask your teacher/i
      );
    });
    expect(mockUpdateUser).toHaveBeenCalledWith({ current_password: "oldpass123", password: "newpass123", confirmation: "newpass123" });
  });

  it("validates password match before calling updateUser", async () => {
    render(<SettingsPage />);

    fireEvent.change(screen.getByLabelText(/current password/i), { target: { value: "oldpass123" } });

    fireEvent.change(screen.getByLabelText(/new password/i), { target: { value: "abc" } });
    fireEvent.change(screen.getByLabelText(/confirm password/i), { target: { value: "xyz" } });
    fireEvent.click(screen.getByRole("button", { name: /save password/i }));

    await waitFor(() => {
      expect(screen.getByRole("status")).toHaveTextContent(/passwords don't match/i);
    });
    expect(mockUpdateUser).not.toHaveBeenCalled();
  });

  it("stays on page after successful save (no redirect)", async () => {
    mockUpdateUser.mockResolvedValueOnce({ error: null });
    render(<SettingsPage />);

    fireEvent.change(screen.getByLabelText(/current password/i), { target: { value: "oldpass123" } });

    fireEvent.change(screen.getByLabelText(/new password/i), { target: { value: "newpass123" } });
    fireEvent.change(screen.getByLabelText(/confirm password/i), { target: { value: "newpass123" } });
    fireEvent.click(screen.getByRole("button", { name: /save password/i }));

    await waitFor(() => {
      expect(screen.getByRole("status")).toBeDefined();
      expect(screen.getByRole("heading", { name: /change password/i })).toBeDefined();
      expect(screen.getByRole("status")).toHaveTextContent(/password saved/i);
    });
  });

  it("rejects short Unicode passwords and recovers safely after Auth or network failure", async () => {
    render(<SettingsPage />);
    fireEvent.change(screen.getByLabelText(/current password/i), { target: { value: "oldpass123" } });
    fireEvent.change(screen.getByLabelText(/new password/i), { target: { value: "😀😀😀😀" } });
    fireEvent.change(screen.getByLabelText(/confirm password/i), { target: { value: "😀😀😀😀" } });
    fireEvent.click(screen.getByRole("button", { name: /save password/i }));
    expect(screen.getByRole("status")).toHaveTextContent(/at least 8 characters/i);
    expect(mockUpdateUser).not.toHaveBeenCalled();

    fireEvent.change(screen.getByLabelText(/new password/i), { target: { value: "newpass123" } });
    fireEvent.change(screen.getByLabelText(/confirm password/i), { target: { value: "newpass123" } });
    mockUpdateUser.mockResolvedValueOnce({ error: { code: "current_password_mismatch", message: "private upstream detail" } });
    fireEvent.click(screen.getByRole("button", { name: /save password/i }));
    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent(/current password.*incorrect/i));
    expect(screen.queryByText(/private upstream detail/i)).toBeNull();

    mockUpdateUser.mockRejectedValueOnce(new Error("private network detail"));
    fireEvent.click(screen.getByRole("button", { name: /save password/i }));
    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent(/connection/i));
    expect(screen.getByRole("button", { name: /save password/i })).not.toBeDisabled();
  });
});

// spec §8 test 9 — 24 radio options, current one checked
it("renders 24 avatar options as a radio group with current one checked", async () => {
  mockGetSession.mockResolvedValue({ data: { session: { access_token: "tok" } } });
  setupDefaultFrom("peeps-01");

  render(<SettingsPage />);
  await waitFor(() => {
    const radios = screen.getAllByRole("radio");
    expect(radios.length).toBe(AVATAR_IDS.length); // 24
    const checked = screen.getByRole("radio", { checked: true });
    expect(checked.getAttribute("value")).toBe("peeps-01");
  });
});

// spec §8 test 10 — PATCH fired with bearer token
it("fires PATCH /me/avatar with bearer token on selection", async () => {
  mockGetSession.mockResolvedValue({ data: { session: { access_token: "my-token" } } });
  setupDefaultFrom(null);

  const fetchMock = vi.fn().mockResolvedValue({ ok: true });
  vi.stubGlobal("fetch", fetchMock);

  render(<SettingsPage />);
  await waitFor(() => screen.getAllByRole("radio"));

  const firstRadio = screen.getAllByRole("radio")[0];
  fireEvent.click(firstRadio);

  await waitFor(() => {
    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining("/me/avatar"),
      expect.objectContaining({
        method: "PATCH",
        headers: expect.objectContaining({
          Authorization: "Bearer my-token",
        }),
      })
    );
  });
  // The header avatar comes from the server layout, so a saved choice must refresh it.
  await waitFor(() => expect(mockRefresh).toHaveBeenCalled());

  vi.unstubAllGlobals();
});

it("saves once when the child taps an avatar picture", async () => {
  mockGetSession.mockResolvedValue({ data: { session: { access_token: "my-token" } } });
  setupDefaultFrom(null);
  mockRefresh.mockClear();
  const fetchMock = vi.fn().mockResolvedValue({ ok: true });
  vi.stubGlobal("fetch", fetchMock);

  render(<SettingsPage />);
  await waitFor(() => screen.getAllByRole("radio"));
  const picture = screen.getAllByRole("radio")[1].closest("label")!.querySelector("img")!;
  fireEvent.click(picture);

  await waitFor(() => expect(screen.getAllByRole("radio")[1]).toBeChecked());
  await waitFor(() => expect(mockRefresh).toHaveBeenCalled());
  expect(fetchMock).toHaveBeenCalledTimes(1);
  expect(mockRefresh).toHaveBeenCalledTimes(1);

  vi.unstubAllGlobals();
});

// spec §8 test 11 — failed PATCH reverts and surfaces message
it("reverts selection and shows message on failed PATCH", async () => {
  mockGetSession.mockResolvedValue({ data: { session: { access_token: "tok" } } });
  setupDefaultFrom("peeps-01");

  const fetchMock = vi.fn().mockResolvedValue({ ok: false });
  vi.stubGlobal("fetch", fetchMock);

  render(<SettingsPage />);
  await waitFor(() => screen.getAllByRole("radio"));

  const secondRadio = screen.getAllByRole("radio")[1]; // peeps-02
  fireEvent.click(secondRadio);

  await waitFor(() => {
    // reverted — peeps-01 is checked again
    const checked = screen.getByRole("radio", { checked: true });
    expect(checked.getAttribute("value")).toBe("peeps-01");
    // error message shown
    expect(screen.getByRole("status")).toBeDefined();
  });

  vi.unstubAllGlobals();
});

it("renders avatar style category filter tabs (All, Peeps, Pixel, Lorelei, Thumbs)", async () => {
  setupDefaultFrom("peeps-01");
  render(<SettingsPage />);

  await waitFor(() => {
    expect(screen.getByRole("button", { name: /^all$/i })).toBeDefined();
    expect(screen.getByRole("button", { name: /^peeps$/i })).toBeDefined();
    expect(screen.getByRole("button", { name: /^pixel$/i })).toBeDefined();
    expect(screen.getByRole("button", { name: /^lorelei$/i })).toBeDefined();
    expect(screen.getByRole("button", { name: /^thumbs$/i })).toBeDefined();
  });
});

it("filters visible avatar options when category tab is clicked", async () => {
  setupDefaultFrom("peeps-01");
  render(<SettingsPage />);

  await waitFor(() => screen.getByRole("button", { name: /^pixel$/i }));
  fireEvent.click(screen.getByRole("button", { name: /^pixel$/i }));

  await waitFor(() => {
    const visibleRadios = screen.getAllByRole("radio");
    expect(visibleRadios.length).toBe(6); // 6 pixel avatars
    expect(visibleRadios[0].getAttribute("value")).toContain("pixel-");
  });
});

it("reverts selection and surfaces message when fetch throws a network exception", async () => {
  mockRefresh.mockClear();
  mockGetSession.mockResolvedValue({ data: { session: { access_token: "tok" } } });
  setupDefaultFrom("peeps-01");

  const fetchMock = vi.fn().mockRejectedValue(new Error("Network disconnect"));
  vi.stubGlobal("fetch", fetchMock);

  render(<SettingsPage />);
  await waitFor(() => screen.getAllByRole("radio"));

  const secondRadio = screen.getAllByRole("radio")[1];
  fireEvent.click(secondRadio);

  await waitFor(() => {
    const checked = screen.getByRole("radio", { checked: true });
    expect(checked.getAttribute("value")).toBe("peeps-01");
    expect(screen.getByRole("status")).toHaveTextContent(/couldn't save your avatar/i);
  });
  expect(mockRefresh).not.toHaveBeenCalled();

  vi.unstubAllGlobals();
});


it("previews the child's own initial and names the choice in plain words", async () => {
  setupDefaultFrom(null, "mia");
  const { unmount } = render(<SettingsPage />);
  expect(await screen.findByText("M")).toBeDefined();
  expect(screen.getByText("Your letter")).toBeDefined();
  expect(screen.queryByText("?")).toBeNull();
  unmount();

  setupDefaultFrom("peeps-01", "mia");
  render(<SettingsPage />);
  expect(await screen.findByText("Your picture")).toBeDefined();
  expect(screen.queryByText("peeps-01")).toBeNull();
});

it("marks the chosen category with aria-pressed and counts only the visible avatars", async () => {
  setupDefaultFrom("peeps-01");
  render(<SettingsPage />);

  expect(screen.queryByRole("tablist")).toBeNull();
  expect(screen.getByRole("button", { name: "All" })).toHaveAttribute("aria-pressed", "true");
  expect(screen.getByRole("button", { name: "Pixel" })).toHaveAttribute("aria-pressed", "false");
  fireEvent.click(screen.getByRole("button", { name: "Pixel" }));

  expect(screen.getByRole("button", { name: "Pixel" })).toHaveAttribute("aria-pressed", "true");
  expect(screen.getByRole("button", { name: "All" })).toHaveAttribute("aria-pressed", "false");
  expect(screen.getByRole("radio", { name: "Avatar 1 of 6" })).toBeDefined();
});

describe("Settings — last password reset", () => {
  function profileAnswers(answer: { data: object | null; error?: { message: string } }) {
    mockFrom.mockReturnValue({ select: () => ({ eq: () => ({ single: async () => answer }) }) });
  }
  const row = { avatar_id: null, display_nickname: "Mia" };

  it("states the date, with no way to dismiss it", async () => {
    profileAnswers({ data: { ...row, password_reset_at: "2026-12-11T12:00:00+00:00" } });
    render(<SettingsPage />);
    const line = await screen.findByText("Your teacher last reset your password on 11 December 2026.");
    expect(line.querySelector("button")).toBeNull();
    expect(screen.queryByRole("button", { name: /dismiss|close|got it/i })).toBeNull();
  });

  it("says nothing when no reset is recorded", async () => {
    profileAnswers({ data: { ...row, password_reset_at: null } });
    render(<SettingsPage />);
    await screen.findByText("Your letter");
    await screen.findByText("M");
    expect(screen.queryByText(/last reset/i)).toBeNull();
  });

  it("says it could not check and keeps settings usable", async () => {
    profileAnswers({ data: null, error: { message: "x" } });
    render(<SettingsPage />);
    expect(await screen.findByText("We couldn't check when your password was last reset.")).toBeDefined();
    expect(screen.getByRole("button", { name: /save password/i })).toBeEnabled();
  });
});
