"use client";

import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { supabase } from "@/lib/supabaseClient";

const SUMMARY = [
  "Students own the stories and books they write.",
  "Use them only to teach and review in your classroom.",
  "Anything more needs written permission from a parent or guardian and the student's agreement.",
  "Don't sign in to a student's account to get copies.",
  "StoryBuddy cannot stop screenshots or photos of a screen. This agreement is your promise.",
];
const FOCUS = "focus-visible:outline-secondary focus-visible:outline-3 focus-visible:outline-offset-3";
const LINK = `font-bold text-primary underline rounded ${FOCUS}`;
const subscribe = () => () => {};

export default function AgreementForm({ version, text, textSha256, next, readOnly = false, acceptedAt }: {
  version: number; text: string; textSha256: string; next: string; readOnly?: boolean; acceptedAt?: string;
}) {
  const [agreed, setAgreed] = useState(false);
  const [pending, setPending] = useState(false);
  const [message, setMessage] = useState("");
  const busy = useRef(false);
  const feedback = useRef<HTMLParagraphElement>(null);
  const router = useRouter();
  useEffect(() => { if (message) feedback.current?.focus(); }, [message]);
  // The reader's own time zone, which the server cannot know.
  const acceptedOn = useSyncExternalStore(subscribe, () => acceptedAt
    ? new Date(acceptedAt).toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric" })
    : "", () => "");

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (busy.current || !agreed) return;
    busy.current = true; setPending(true); setMessage("");
    const failed = "We couldn't save your agreement. Check your connection and try again.";
    try {
      const { data: { session } } = await supabase.auth.getSession();
      const response = session && await fetch(`${process.env.NEXT_PUBLIC_API_BASE_URL}/me/teacher-agreement`, {
        method: "POST",
        headers: { Authorization: `Bearer ${session.access_token}`, "Content-Type": "application/json" },
        body: JSON.stringify({ version, text_sha256: textSha256 }),
      });
      // A full page load, so nothing rendered while access was refused is reused. Stays busy.
      if (response && response.ok) { window.location.replace(next); return; }
      if (!response || response.status === 401) {
        setMessage("Your session has ended. Sign out and sign in again.");
      } else if (response.status === 409) {
        setAgreed(false);
        setMessage("The agreement changed while this page was open. Read the new version before you agree.");
        router.refresh();
      } else {
        setMessage(failed);
      }
    } catch {
      setMessage(failed);
    }
    busy.current = false; setPending(false);
  }

  return <main className="mx-auto w-full max-w-xl px-6 py-10 sm:py-16">
    <h1 className="font-display text-3xl sm:text-4xl font-extrabold mb-6">Teacher agreement</h1>
    <ul className="list-disc pl-5 space-y-2 mb-6">
      {SUMMARY.map((line) => <li key={line}>{line}</li>)}
    </ul>
    <blockquote className="whitespace-pre-line rounded-2xl border border-primary/15 bg-surface p-5 mb-4 leading-relaxed">{text}</blockquote>
    <p className="text-sm mb-6">
      Read the <Link href="/terms" className={LINK}>terms of service</Link> and
      the <Link href="/privacy" className={LINK}>privacy policy</Link>.
    </p>
    {readOnly ? <>
      <p className="mb-4">{acceptedOn && `You accepted this agreement on ${acceptedOn}.`}</p>
      <Link href="/settings" className={`inline-flex items-center min-h-11 ${LINK}`}>Back to settings</Link>
    </> : <form onSubmit={submit} aria-busy={pending} className="space-y-4">
      <label className="flex items-start gap-3 min-h-11 cursor-pointer">
        <input type="checkbox" checked={agreed} disabled={pending} onChange={(event) => setAgreed(event.target.checked)}
          className={`mt-1 w-5 h-5 shrink-0 accent-primary ${FOCUS}`} />
        <span className="font-bold">I have read the teacher agreement and I agree to it.</span>
      </label>
      {message && <p ref={feedback} tabIndex={-1} role="alert" className="rounded-xl border border-primary/20 bg-surface p-4">{message}</p>}
      <button type="submit" disabled={!agreed || pending}
        className={`min-h-12 w-full rounded-xl bg-primary text-on-primary font-bold disabled:opacity-60 disabled:cursor-not-allowed ${FOCUS}`}>
        {pending ? "Saving…" : "Agree and continue"}
      </button>
    </form>}
    <form action="/auth/signout" method="post" className="mt-6 text-center">
      <button className={`min-h-11 px-5 font-bold text-primary rounded-lg ${FOCUS}`}>Log out</button>
    </form>
  </main>;
}
