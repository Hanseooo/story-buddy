import { redirect } from "next/navigation";
import { createSupabaseServerClient } from "@/utils/supabase/server";
import { safe } from "@/lib/safe-redirect";
import AgreementForm from "./AgreementForm";

function destination(next: string | string[] | undefined): string {
  const path = typeof next === "string" ? safe(next) : null;
  if (!path || path === "/" || path.startsWith("/teacher-agreement")) return "/classroom";
  return path;
}

// ADR-088. Not under a teacher layout, so this page fetches and owns its own data.
export default async function TeacherAgreementPage({ searchParams }: {
  searchParams: Promise<{ next?: string | string[] }>;
}) {
  const { next } = await searchParams;
  const supabase = await createSupabaseServerClient();
  const { data: { user } } = await supabase.auth.getUser();
  // Middleware already sent anonymous visitors to /login.
  if (!user) throw new Error("No session on the teacher agreement page");

  const profile = await supabase.from("profiles").select("role, is_adjudicator").eq("id", user.id).single();
  if (profile.error || !profile.data) throw new Error("Could not read the profile");
  if (profile.data.role === "researcher") redirect(profile.data.is_adjudicator ? "/adjudicate" : "/annotate");
  if (profile.data.role !== "teacher") redirect(`/s/${user.id}`);

  const current = await supabase.from("teacher_agreement_versions")
    .select("version, body, body_sha256").order("version", { ascending: false }).limit(1).single();
  if (current.error || !current.data) throw new Error("Could not read the teacher agreement");
  const acceptance = await supabase.from("teacher_agreement_acceptances")
    .select("accepted_at").eq("teacher_id", user.id).eq("version", current.data.version).maybeSingle();
  if (acceptance.error) throw new Error("Could not read the acceptance");

  return <AgreementForm
    version={current.data.version}
    text={current.data.body}
    textSha256={current.data.body_sha256}
    next={destination(next)}
    readOnly={Boolean(acceptance.data)}
    acceptedAt={acceptance.data?.accepted_at}
  />;
}
