import { supabase } from '../../../lib/supabase-server';

// Daily check that the pipeline is alive (cron in vercel.json). It runs here,
// not on the Pi, because a dead Pi can't report itself. Silent when all is
// well; one Discord message a day while something needs a person.
const HOUR = 3600 * 1000;

async function newest(table) {
  const { data, error } = await supabase()
    .from(table).select('first_seen').order('first_seen', { ascending: false }).limit(1);
  if (error) throw new Error(`${table}: ${error.message}`);
  return data.length ? Date.parse(data[0].first_seen) : 0;
}

async function problems() {
  const out = [];
  const [jobs, linkedin] = await Promise.all([newest('jobs'), newest('jobspy_jobs')]);
  const jobsDown = Date.now() - jobs > 24 * HOUR;
  const linkedinDown = Date.now() - linkedin > 12 * HOUR;
  if (jobsDown && linkedinDown) out.push('No new jobs from any source. The Pi is probably off or offline: unplug it and plug it back in.');
  else if (linkedinDown) out.push('No new LinkedIn jobs for 12 hours. The proxy may have run out.');
  else if (jobsDown) out.push('No new jobs from company sites, GitHub lists or Built In for 24 hours.');

  // Recent LinkedIn roles, newest first: all unjudged means Claude is off.
  const { data, error } = await supabase()
    .from('jobspy_jobs').select('llm_junior_ok').order('first_seen', { ascending: false }).limit(20);
  if (error) throw new Error(`jobspy_jobs: ${error.message}`);
  if (data.length && data.every((r) => r.llm_junior_ok === null)) {
    out.push('Claude has stopped checking jobs. Log it back in: `ssh kaustubh.local`, run `claude`, then `/login`. Missed jobs are re-checked automatically.');
  }
  return out;
}

export async function GET(request) {
  if (!process.env.CRON_SECRET || request.headers.get('authorization') !== `Bearer ${process.env.CRON_SECRET}`) {
    return Response.json({ error: 'unauthorized' }, { status: 401 });
  }
  let found;
  try {
    found = await problems();
  } catch (e) {
    found = [`The database can't be read: ${e.message}`];
  }
  if (found.length) {
    const res = await fetch(process.env.DISCORD_WEBHOOK_URL, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ content: `⚠️ **Job board needs you**\n${found.map((p) => `- ${p}`).join('\n')}` }),
    });
    if (!res.ok) return Response.json({ problems: found, error: `discord ${res.status}` }, { status: 502 });
  }
  return Response.json({ problems: found });
}
