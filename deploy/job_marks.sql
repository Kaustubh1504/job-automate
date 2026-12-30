-- Per-viewer Applied / Referral / Dismissed ticks, for a second person using the
-- board. The owner's ticks stay on the job tables' own columns; a signed-in
-- viewer listed in the dashboard's env (SECOND_VIEWER_EMAIL) reads and writes here
-- instead, so neither person's ticks change the other's board.
-- (dashboard/lib/marks.js). Run once in the Supabase SQL editor. RLS disabled
-- to match the rest of the project.
create table if not exists public.job_marks (
  viewer      text not null,               -- 'second' (app/layout.js)
  job_table   text not null,               -- jobs | jobspy_jobs | wellfound_jobs | ...
  job_id      text not null,               -- that table's id (uuid or text), as text
  applied     boolean not null default false,
  referred    boolean not null default false,
  dismissed   boolean not null default false,
  updated_at  timestamptz not null default now(),
  primary key (viewer, job_table, job_id)
);

alter table public.job_marks disable row level security;
