alter table public.profiles
  add column if not exists pro_synced_at timestamptz;

create index if not exists profiles_pro_synced_at_idx
  on public.profiles (pro_synced_at);
