alter table public.profiles
  add column if not exists pro_expires_at timestamptz,
  add column if not exists pro_will_renew boolean not null default false;
