-- Claude's relevance verdict on JobSpy rows, mirroring jobs.llm_junior_ok /
-- llm_reason (engine/llm_fit.py). jobspy_scraper.py writes it for rows never
-- stored before, judged from title/company/location.
--   llm_junior_ok : true = worth showing (a software/AI-ML/data role, in the US,
--                   Summer 2027 intern or within the years bar). false hides the
--                   row from Interns / New Grad and keeps it out of Discord.
--                   NULL means NOT JUDGED and is shown.
--   llm_reason    : the model's one-line justification.
-- Run once in Supabase. Until then the scraper saves new rows without verdicts.
alter table public.jobspy_jobs add column if not exists llm_junior_ok boolean;
alter table public.jobspy_jobs add column if not exists llm_reason    text;
