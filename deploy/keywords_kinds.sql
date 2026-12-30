-- Let the keywords table hold everything the dashboard's /config page switches
-- off: title words (exclude), companies and sources. Run once in the Supabase
-- SQL editor. Rule: engine/config_store.py hidden(), dashboard/lib/hidden.js.
alter table public.keywords drop constraint keywords_kind_check;
alter table public.keywords add constraint keywords_kind_check
  check (kind in ('include', 'exclude', 'company', 'source'));
