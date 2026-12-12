-- Defense in depth: the live purge deletes receipt_jobs first, but a missed step
-- must not leave financial data behind when the auth user is removed.
alter table public.receipt_jobs
  drop constraint if exists receipt_jobs_user_id_fkey;

alter table public.receipt_jobs
  add constraint receipt_jobs_user_id_fkey
  foreign key (user_id) references auth.users(id) on delete cascade;

create index if not exists receipt_jobs_user_id_idx
  on public.receipt_jobs(user_id);
