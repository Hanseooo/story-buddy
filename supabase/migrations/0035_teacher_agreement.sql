-- supabase/migrations/0035_teacher_agreement.sql
-- docs/specs/story-rights.md; ADR-088.
-- Applying this gates every teacher. Deploy with the matching backend and frontend.
-- Rollback: re-run the auth_role() definition from 0021; the tables and column can stay.
begin;

create table public.teacher_agreement_versions (
  version int primary key,
  body text not null,
  body_sha256 text not null check (body_sha256 ~ '^[0-9a-f]{64}$'),
  created_at timestamptz not null default now()
);
create table public.teacher_agreement_acceptances (
  teacher_id uuid not null references public.profiles(id) on delete cascade,
  version int not null references public.teacher_agreement_versions(version),
  body_sha256 text not null check (body_sha256 ~ '^[0-9a-f]{64}$'),
  accepted_at timestamptz not null default now(),
  primary key (teacher_id, version)
);
alter table public.teacher_agreement_versions enable row level security;
alter table public.teacher_agreement_acceptances enable row level security;
revoke all on public.teacher_agreement_versions, public.teacher_agreement_acceptances
  from public, anon, authenticated;
grant select on public.teacher_agreement_versions, public.teacher_agreement_acceptances to authenticated;
grant all on public.teacher_agreement_versions, public.teacher_agreement_acceptances to service_role;
create policy "signed-in users read agreement versions" on public.teacher_agreement_versions
  for select to authenticated using (true);
create policy "teachers read own agreement acceptances" on public.teacher_agreement_acceptances
  for select to authenticated using (teacher_id = auth.uid());

insert into public.teacher_agreement_versions (version, body, body_sha256)
select 1, body, encode(sha256(convert_to(body, 'UTF8')), 'hex')
from (values ($agreement$Stories and books belong to the student who wrote the story. As a teacher I use them only to teach and review within my classroom. I will not post, send, print for distribution, publish, enter into a contest or use in research any student's story or book without written permission from the student's parent or guardian and the student's agreement. If it is shared with permission, I will credit the student as agreed and not change their words. I will not sign in to a student's account to obtain copies. I will delete copies I hold when the student or parent asks.$agreement$)) v(body);

create function public.teacher_agreement_accepted(p_user_id uuid)
returns boolean language sql stable security definer set search_path = '' as $$
  select exists (
    select 1 from public.teacher_agreement_acceptances
    where teacher_id = p_user_id
      and version = (select max(version) from public.teacher_agreement_versions)
  )
$$;
revoke all on function public.teacher_agreement_accepted(uuid) from public, anon, authenticated;
grant execute on function public.teacher_agreement_accepted(uuid) to service_role;

create function public.accept_teacher_agreement(p_user_id uuid, p_version int, p_body_sha256 text)
returns jsonb language plpgsql security definer set search_path = '' as $$
declare
  current_version public.teacher_agreement_versions;
  accepted timestamptz;
begin
  if not exists (select 1 from public.profiles where id = p_user_id and role = 'teacher') then
    return jsonb_build_object('status', 403, 'detail', 'teachers_only');
  end if;
  select * into current_version from public.teacher_agreement_versions order by version desc limit 1;
  if p_version is distinct from current_version.version
    or p_body_sha256 is distinct from current_version.body_sha256 then
    return jsonb_build_object('status', 409, 'detail', 'teacher_agreement_outdated');
  end if;
  insert into public.teacher_agreement_acceptances (teacher_id, version, body_sha256)
    values (p_user_id, p_version, p_body_sha256)
    on conflict (teacher_id, version) do nothing;
  select accepted_at into accepted from public.teacher_agreement_acceptances
    where teacher_id = p_user_id and version = p_version;
  return jsonb_build_object('status', 200, 'accepted_at', accepted);
end $$;
revoke all on function public.accept_teacher_agreement(uuid, int, text) from public, anon, authenticated;
grant execute on function public.accept_teacher_agreement(uuid, int, text) to service_role;

-- 0021's definition plus the teacher branch. Execute stays granted: the middleware calls it.
create or replace function public.auth_role() returns text
language sql stable security definer set search_path = '' as $$
  select case
    when role = 'student' and (
      removed_at is not null or classroom_id is null or password_completed_version < password_reset_version
    ) then null
    when role = 'teacher' and not public.teacher_agreement_accepted(id) then null
    else role
  end from public.profiles where id = auth.uid()
$$;

alter table public.profiles add column password_reset_at timestamptz;

create or replace function onboarding_private.finish_password_operation()
returns trigger language plpgsql security definer set search_path = '' as $$
declare
  p public.profiles%rowtype;
  op onboarding_private.password_operations%rowtype;
  receipt text;
begin
  select * into p from public.profiles where id = new.id for update;
  if not found then
    raise check_violation using message = 'password_operation_required';
  end if;
  select * into op from onboarding_private.password_operations where profile_id = new.id for update;
  if not found or op.reset_version <> p.password_reset_version then
    raise check_violation using message = 'password_operation_required';
  end if;
  select case when op.kind = 'change'
    then raw_user_meta_data ->> 'storybuddy_password_operation'
    else raw_app_meta_data ->> 'storybuddy_password_operation' end
    into receipt from auth.users where id = new.id;
  if receipt is distinct from op.operation_id::text then
    raise check_violation using message = 'password_operation_required';
  end if;
  if op.kind = 'change' then
    if p.removed_at is not null then
      raise check_violation using message = 'account_unavailable';
    end if;
    update public.profiles set password_completed_version = op.reset_version where id = new.id;
  else
    -- Dated when Auth's password write commits, not when the reset is reserved.
    update public.profiles set password_reset_at = now(),
      removed_at = case when op.kind = 'restore' then null else removed_at end
      where id = new.id;
  end if;
  delete from onboarding_private.password_operations where profile_id = new.id;
  return null;
end $$;

commit;
