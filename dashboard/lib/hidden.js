import { supabase } from './supabase';

// The one hide rule, used by every job page. Everything switched off on /config
// lives in the `keywords` table by kind: exclude (title word), company, source.
// The scrapers apply the same list before storing or pinging
// (engine/config_store.py hidden()); checking again here also hides rows that
// were stored before the switch was flipped.
const flat = (s) => (s || '').toLowerCase().replace(/[^a-z0-9]/g, '');
const esc = (s) => s.toLowerCase().replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

// Companies hidden automatically on their own record (engine/heal.py learn()).
export async function learnedCompanies() {
  const { data } = await supabase.from('settings').select('value').eq('key', 'learned_companies').maybeSingle();
  try {
    return JSON.parse(data.value).companies;
  } catch {
    return []; // nothing learned yet
  }
}

// Resolves to { data: (row) => boolean, error }.
export async function hiddenRule() {
  const [{ data, error }, learned] = await Promise.all([
    supabase.from('keywords').select('term,kind'),
    learnedCompanies().then((names) => new Set(names)),
  ]);
  const terms = (kind) => (data || []).filter((k) => k.kind === kind).map((k) => k.term);
  const exclude = terms('exclude').map((t) => new RegExp(`\\b${esc(t)}\\b`));
  const include = terms('include').map((t) => new RegExp(`\\b${esc(t)}`));
  const companies = terms('company').map(flat).filter(Boolean);
  const sources = terms('source');

  const hidden = (r) => {
    if (r.llm_junior_ok === false) return true; // Claude: not relevant (engine/llm_fit.py)
    if (sources.includes(r.site || r.source)) return true;
    // Start of the name, ignoring spaces and case: "Anduril" also covers
    // "Anduril Industries" and the ATS slug "andurilindustries".
    if (learned.has(flat(r.company)) || companies.some((c) => flat(r.company).startsWith(c))) return true;
    const title = (r.title || '').toLowerCase().replace(/_/g, ' ');
    if (exclude.some((x) => x.test(title))) return true;
    // JobSpy's search is loose, so its rows (the ones with `site`) must also
    // name a software role.
    return !!r.site && include.length > 0 && !include.some((x) => x.test(title));
  };
  return { data: hidden, error };
}
