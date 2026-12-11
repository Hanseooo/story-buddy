"use client";

import { useState, useEffect, useRef } from "react";
import { useParams, useRouter } from "next/navigation";
import { supabase } from "@/lib/supabaseClient";
import { AVATAR_IDS } from "@/lib/avatars";
import { Avatar } from "@/components/Avatar";
import { motion } from "framer-motion";
import { changePassword, passwordLengthError } from "@/lib/password";

const CATEGORIES = [
  { id: "all", label: "All" },
  { id: "peeps", label: "Peeps" },
  { id: "pixel", label: "Pixel" },
  { id: "lorelei", label: "Lorelei" },
  { id: "thumbs", label: "Thumbs" },
] as const;

type CategoryId = (typeof CATEGORIES)[number]["id"];

export default function SettingsPage() {
  const { profileId } = useParams<{ profileId: string }>();
  const router = useRouter();

  // Avatar state
  const [avatarId, setAvatarId] = useState<string | null>(null);
  const [nickname, setNickname] = useState("");
  const [avatarMessage, setAvatarMessage] = useState("");
  const [activeCategory, setActiveCategory] = useState<CategoryId>("all");

  // When the teacher last reset the password (story-rights US-04). Null: nothing to show.
  const [resetAt, setResetAt] = useState<string | null>(null);
  const [resetUnknown, setResetUnknown] = useState(false);

  // Password state
  const [currentPassword, setCurrentPassword] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [message, setMessage] = useState("");
  const [loading, setLoading] = useState(false);
  const [passwordSaved, setPasswordSaved] = useState(false);
  const submittingPassword = useRef(false);
  const passwordFeedback = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (message && !passwordSaved) passwordFeedback.current?.focus();
  }, [message, passwordSaved]);

  // Fetch current avatar on mount
  useEffect(() => {
    if (!profileId) return;
    supabase
      .from("profiles")
      .select("avatar_id, display_nickname, password_reset_at")
      .eq("id", profileId)
      .single()
      .then(({ data, error }) => {
        setResetUnknown(Boolean(error));
        if (data) {
          setResetAt(data.password_reset_at ?? null);
          setAvatarId(data.avatar_id ?? null);
          setNickname(data.display_nickname ?? "");
        }
      });
  }, [profileId]);

  async function handleAvatarSelect(newId: string | null) {
    const previous = avatarId;
    setAvatarId(newId); // optimistic
    setAvatarMessage("");

    try {
      const {
        data: { session },
      } = await supabase.auth.getSession();

      const res = await fetch(`${process.env.NEXT_PUBLIC_API_BASE_URL}/me/avatar`, {
        method: "PATCH",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${session?.access_token}`,
        },
        body: JSON.stringify({ avatar_id: newId }),
      });

      if (!res.ok) {
        setAvatarId(previous); // revert
        setAvatarMessage("Couldn't save your avatar. Try again.");
        return;
      }
      router.refresh(); // the header avatar is rendered by the server layout

    } catch {
      setAvatarId(previous); // revert on network exception
      setAvatarMessage("Couldn't save your avatar. Try again.");
    }
  }

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (submittingPassword.current) return;
    setPasswordSaved(false);
    setMessage("");
    if (!currentPassword) {
      setMessage("Enter your current password.");
      return;
    }
    if (password !== confirm) {
      setMessage("Passwords don't match.");
      return;
    }
    const lengthError = passwordLengthError(password);
    if (lengthError) {
      setMessage(lengthError);
      return;
    }
    submittingPassword.current = true;
    setLoading(true);
    try {
      const { error } = await changePassword(supabase, currentPassword, password, confirm);
      if (error) {
        if (error.code === "current_password_mismatch" || error.code === "current_password_required") {
          setMessage("Your current password is incorrect. Check it and try again.");
        } else if (error.code === "weak_password" || error.code === "same_password") {
          setMessage("Choose a different password with at least 8 characters. Spaces are okay.");
        } else if (error.status === 401 || error.code === "session_not_found" || error.code === "refresh_token_not_found") {
          setMessage("Your session has ended. Log out and sign in again.");
        } else {
          setMessage("We couldn't save your password. Check your connection and try again.");
        }
        return;
      }
      setCurrentPassword("");
      setPassword("");
      setConfirm("");
      setShowPassword(false);
      setPasswordSaved(true);
      setMessage("Password saved. If you forget it, ask your teacher.");
    } catch {
      setMessage("We couldn't confirm your password was saved. Check your connection. Try signing in with your new password before changing it again.");
    } finally {
      submittingPassword.current = false;
      setLoading(false);
    }
  };

  const visibleAvatars = AVATAR_IDS.filter((id) =>
    activeCategory === "all" ? true : id.startsWith(`${activeCategory}-`)
  );

  return (
    <main className="font-kid p-6 max-w-3xl mx-auto pb-24">
      <h1 className="font-display text-4xl font-extrabold text-foreground tracking-tight mb-8">
        Settings
      </h1>

      <div className="space-y-6">
        {/* ── Avatar picker Bento ─────────────────────────────────────────── */}
        <div className="bg-surface border-2 border-primary/10 rounded-[28px] p-6 sm:p-10 shadow-[0_8px_24px_rgba(49,85,217,0.08)]">
          <h2 className="font-display text-2xl font-extrabold text-primary mb-4">
            Your Avatar
          </h2>

          {avatarMessage && (
            <div
              role="status"
              className="mb-4 p-4 rounded-xl bg-destructive/10 border border-destructive/20 text-sm font-bold text-destructive"
            >
              {avatarMessage}
            </div>
          )}

          {/* Active Avatar Hero Preview Header */}
          <div className="flex items-center gap-4 p-4 rounded-2xl bg-primary/5 border border-primary/10 mb-6">
            <Avatar avatarId={avatarId} displayNickname={nickname} size={64} />
            <div>
              <div className="text-xs font-bold uppercase tracking-wider text-primary/70 mb-0.5 font-display">
                Current Choice
              </div>
              <div className="font-kid font-bold text-foreground text-lg">
                {avatarId ? "Your picture" : "Your letter"}
              </div>
            </div>
          </div>

          {/* Category Filter Tabs */}
          <div className="flex flex-wrap gap-2 mb-6" role="group" aria-label="Avatar style categories">
            {CATEGORIES.map((cat) => (
              <button
                key={cat.id}
                type="button"
                aria-pressed={activeCategory === cat.id}
                onClick={() => setActiveCategory(cat.id)}
                className={`min-h-11 px-4 py-2 rounded-xl text-sm font-bold transition-all touch-manipulation cursor-pointer ${
                  activeCategory === cat.id
                    ? "bg-primary text-surface shadow-[0_4px_12px_rgba(49,85,217,0.2)]"
                    : "bg-surface border border-primary/15 text-foreground/70 hover:bg-primary/5 hover:text-primary"
                }`}
              >
                {cat.label}
              </button>
            ))}
          </div>

          <fieldset>
            <legend className="sr-only">Choose your avatar</legend>
            <motion.div 
              className="grid grid-cols-4 sm:grid-cols-6 gap-3 sm:gap-4 mb-6"
              initial="hidden"
              animate="show"
              variants={{
                hidden: { opacity: 0 },
                show: {
                  opacity: 1,
                  transition: { staggerChildren: 0.03 }
                }
              }}
            >
              {visibleAvatars.map((id, i) => (
                <motion.label 
                  key={id}
                  className="cursor-pointer relative flex justify-center touch-manipulation select-none"
                  variants={{
                    hidden: { opacity: 0, scale: 0.8 },
                    show: { opacity: 1, scale: 1 }
                  }}
                  whileHover={{ scale: 1.08, y: -2 }}
                  whileTap={{ scale: 0.95 }}
                >
                  <input
                    type="radio"
                    name="avatar"
                    value={id}
                    checked={avatarId === id}
                    onChange={() => handleAvatarSelect(id)}
                    className="sr-only peer"
                    aria-label={`Avatar ${i + 1} of ${visibleAvatars.length}`}
                  />
                  <div
                    className={`rounded-full p-1.5 transition-all relative peer-focus-visible:outline-3 peer-focus-visible:outline-primary peer-focus-visible:outline-offset-4 ${
                      avatarId === id
                        ? "bg-secondary/20 ring-4 ring-secondary ring-offset-2 ring-offset-surface shadow-[0_0_15px_rgba(242,200,95,0.5)]"
                        : "hover:bg-primary/5"
                    }`}
                  >
                    <Avatar avatarId={id} displayNickname="?" size={56} />
                    {avatarId === id && (
                      <div className="absolute -top-1 -right-1 w-6 h-6 rounded-full bg-secondary text-foreground flex items-center justify-center border-2 border-surface shadow-sm">
                        <svg className="w-3.5 h-3.5 stroke-foreground" fill="none" viewBox="0 0 24 24" strokeWidth="3.5" strokeLinecap="round" strokeLinejoin="round">
                          <polyline points="20 6 9 17 4 12" />
                        </svg>
                      </div>
                    )}
                  </div>
                </motion.label>
              ))}
            </motion.div>
          </fieldset>

          <button
            type="button"
            onClick={() => handleAvatarSelect(null)}
            className="w-full sm:w-auto px-6 py-3 rounded-xl border-2 border-primary/10 text-sm font-bold text-foreground/70 hover:bg-primary/5 hover:text-primary hover:border-primary/30 transition-all active:scale-[0.98] touch-manipulation cursor-pointer"
          >
            Use my letter instead
          </button>
        </div>


        {/* ── Password Bento ─────────────────────────────────────────── */}
        <div className="bg-surface border-2 border-primary/10 rounded-[28px] p-6 sm:p-10 shadow-[0_8px_24px_rgba(49,85,217,0.08)]">
          <h2 className="font-display text-2xl font-extrabold text-primary mb-4">
            Change Password
          </h2>

          {message && (
            <div
              role="status"
              ref={passwordFeedback}
              tabIndex={-1}
              className={`mb-6 p-4 rounded-xl border text-sm font-bold ${
                !passwordSaved
                  ? "bg-destructive/10 border-destructive/20 text-destructive"
                  : "bg-success/10 border-success/20 text-success"
              }`}
            >
              {message}
            </div>
          )}

          {resetAt && (
            <p className="text-sm font-bold text-foreground mb-2">
              Your teacher last reset your password on{" "}
              {new Date(resetAt).toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric" })}.
            </p>
          )}
          {resetUnknown && (
            <p className="text-sm font-bold text-foreground mb-2">
              We couldn&apos;t check when your password was last reset.
            </p>
          )}

          <p className="text-sm font-medium text-foreground/70 mb-4">
            Use at least 8 characters. Spaces are okay. If you forget it, ask your teacher.
          </p>
          <form onSubmit={handleSubmit} aria-busy={loading} className="flex flex-col gap-4">
            <div className="w-full">
              <label htmlFor="current-password" className="block text-sm font-bold text-foreground/80 mb-2">
                Current password
              </label>
              <input
                id="current-password"
                type={showPassword ? "text" : "password"}
                autoComplete="current-password"
                value={currentPassword}
                onChange={(e) => setCurrentPassword(e.target.value)}
                required
                disabled={loading}
                className="w-full min-h-[48px] px-4 py-3 rounded-xl border-2 border-primary/10 bg-background text-foreground focus:outline-none focus:ring-[3px] focus:ring-secondary focus:border-transparent transition-all"
              />
            </div>
            <div className="flex-1 w-full">
              <label htmlFor="new-password" className="block text-sm font-bold text-foreground/80 mb-2">
                New password
              </label>
              <div className="relative">
                <input
                  id="new-password"
                  type={showPassword ? "text" : "password"}
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  required
                  autoComplete="new-password"
                  disabled={loading}
                  className="w-full min-h-[48px] px-4 py-3 rounded-xl border-2 border-primary/10 bg-background text-foreground focus:outline-none focus:ring-[3px] focus:ring-secondary focus:border-transparent transition-all pr-16"
                />
                <button
                  type="button"
                  aria-label={showPassword ? "Hide passwords" : "Show passwords"}
                  aria-pressed={showPassword}
                  onClick={() => setShowPassword((v) => !v)}
                  className="absolute right-2 top-1/2 -translate-y-1/2 min-h-11 min-w-11 text-sm font-bold text-primary px-3 py-1.5 rounded-lg hover:bg-primary/10 transition-colors focus-visible:outline-secondary focus-visible:outline-3 focus-visible:outline-offset-3"
                >
                  {showPassword ? "Hide" : "Show"}
                </button>
              </div>
            </div>

            <div className="flex-1 w-full">
              <label htmlFor="confirm-password" className="block text-sm font-bold text-foreground/80 mb-2">
                Confirm password
              </label>
              <input
                id="confirm-password"
                type={showPassword ? "text" : "password"}
                value={confirm}
                onChange={(e) => setConfirm(e.target.value)}
                required
                autoComplete="new-password"
                disabled={loading}
                className="w-full min-h-[48px] px-4 py-3 rounded-xl border-2 border-primary/10 bg-background text-foreground focus:outline-none focus:ring-[3px] focus:ring-secondary focus:border-transparent transition-all"
              />
            </div>

            <button
              type="submit"
              disabled={loading}
              className="w-full sm:w-auto min-h-[48px] px-8 rounded-xl bg-primary text-on-primary font-extrabold shadow-[0_6px_18px_rgba(49,85,217,0.1)] transition-all hover:-translate-y-[2px] hover:shadow-[0_10px_28px_rgba(49,85,217,0.12)] active:translate-y-0 active:scale-[0.98] disabled:opacity-50 disabled:pointer-events-none"
            >
              {loading ? "Saving..." : "Save password"}
            </button>
          </form>
        </div>

        {/* ── Logout Bento ────────────────────────────────────────────────── */}
        <div className="bg-surface border-2 border-destructive/10 rounded-[28px] p-6 sm:p-10 shadow-[0_8px_24px_rgba(239,68,68,0.05)]">
          <div className="flex flex-col sm:flex-row items-center justify-between gap-4">
            <div className="text-center sm:text-left">
              <h2 className="font-display text-xl font-extrabold text-destructive">
                Log Out
              </h2>
              <p className="text-sm font-medium text-foreground/60 mt-1">
                See you next time!
              </p>
            </div>
            <form action="/auth/signout" method="post" className="w-full sm:w-auto">
              <button
                type="submit"
                className="w-full sm:w-auto min-h-[48px] px-8 rounded-xl bg-destructive/10 text-destructive font-extrabold hover:bg-destructive/20 hover:scale-105 active:scale-[0.98] transition-all"
              >
                Log out
              </button>
            </form>
          </div>
        </div>
      </div>
    </main>
  );
}
