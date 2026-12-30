import { supabase } from './supabase';

// Applied / Referral / Dismissed ticks, per viewer.
//
// No viewer (the owner, signed in or not) = the shared columns on the job row,
// exactly as before. A viewer (see app/Viewer.js) keeps their own ticks in the
// job_marks table (deploy/job_marks.sql), so neither person's ticks change the
// other's board. Everything here resolves to { data, error } like a supabase
// call.

// The owner's dismissals are filtered in the query. A viewer's can't be -- the
// row's own `dismissed` is the owner's -- so withMarks() drops those instead.
export function scope(q, viewer) {
  return viewer ? q : q.not('dismissed', 'is', true);
}

async function marksFor(table, viewer) {
  // Paged: PostgREST caps a response at 1000 rows, and dismissals pile up.
  const out = [];
  for (let from = 0; ; from += 1000) {
    const { data, error } = await supabase
      .from('job_marks')
      .select('job_id,applied,referred,dismissed')
      .eq('viewer', viewer)
      .eq('job_table', table)
      .order('job_id')
      .range(from, from + 999);
    if (error) return { data: null, error };
    out.push(...data);
    if (data.length < 1000) return { data: out, error: null };
  }
}

// Run a job query and lay the viewer's own ticks over its rows.
export async function withMarks(q, table, viewer, { keepDismissed = false } = {}) {
  const res = await q;
  if (!viewer || res.error) return res;
  const marks = await marksFor(table, viewer);
  if (marks.error) return marks;
  const byId = new Map(marks.data.map((m) => [m.job_id, m]));
  const data = res.data
    .map((r) => {
      const m = byId.get(String(r.id));
      return { ...r, applied: !!m?.applied, referred: !!m?.referred, dismissed: !!m?.dismissed };
    })
    .filter((r) => keepDismissed || !r.dismissed);
  return { data, error: null };
}

// Ids of the viewer's Referral picks in `table` (the /2027 list).
export async function referredIds(table, viewer) {
  const { data, error } = await marksFor(table, viewer);
  return { data: (data || []).filter((m) => m.referred).map((m) => m.job_id), error };
}

// Set one tick.
export function setMark(table, id, field, value, viewer) {
  if (!viewer) return supabase.from(table).update({ [field]: value }).eq('id', id);
  return supabase.from('job_marks').upsert(
    { viewer, job_table: table, job_id: String(id), [field]: value, updated_at: new Date().toISOString() },
    { onConflict: 'viewer,job_table,job_id' }
  );
}
