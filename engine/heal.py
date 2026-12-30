"""Upkeep the hourly poll does on its own (run.py), so nobody has to.

recheck()  judges stored roles that have no verdict -- Claude was logged out,
           timed out, or the run was cut short -- so an outage repairs itself.
learn()    once a day, works out which companies to hide from their own record:
           those that keep refusing sponsorship, or only repost other companies'
           jobs. Rebuilt from the last LEARN_DAYS every time, so a company drops
           off by itself once its evidence ages out.

Run by hand to re-judge recent approved roles too:  heal.py <days>
"""

import json
import os
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import requests

import config_store
import jd
import llm_fit
from newgrad import INTERN_RE, MAX_YEARS_EXP

RECHECK_DAYS = 3
RECHECK_MAX = 100          # per run; the rest wait for the next hour
LEARN_DAYS = 60
# At least this many different roles, and this share of all its judged roles.
# The share is what keeps Amazon or Microsoft: some refusals, far more that don't.
LEARN_MIN_ROLES = 3
LEARN_MIN_SHARE = 0.3

# Table -> the extra filter for what is judged at all (run.py UNJUDGED_SOURCES).
TABLES = {"jobs": {"source": "not.in.(nokia,nuworks)"}, "jobspy_jobs": {}}


def _call(method, table, **kw):
    key = os.environ["SUPABASE_KEY"]
    r = requests.request(
        method, f"{os.environ['SUPABASE_URL'].rstrip('/')}/rest/v1/{table}", timeout=30,
        headers={"apikey": key, "Authorization": f"Bearer {key}",
                 "Prefer": "resolution=merge-duplicates,return=minimal"}, **kw)
    r.raise_for_status()
    return r


def _since(days):
    return "gt." + (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()


def _rejudge(table, row):
    years = row.get("min_years_exp")
    if years and years > MAX_YEARS_EXP and not INTERN_RE.search(row["title"] or ""):
        fit = {"junior_ok": False, "reason": f"Asks for {years}+ years"}
    else:
        fit = llm_fit.judge(row["title"], row["company"], row["location"],
                            jd.fetch(row["apply_url"]))
    if not fit:
        return False
    _call("PATCH", table, params={"id": f"eq.{row['id']}"},
          json={"llm_junior_ok": fit["junior_ok"], "llm_reason": fit["reason"]})
    return True


def recheck(days=RECHECK_DAYS, limit=RECHECK_MAX, verdict="is.null", only=None):
    for table, where in TABLES.items():
        columns = "id,title,company,location,apply_url"
        if table == "jobs":
            columns += ",min_years_exp"
        rows = _call("GET", table, params={
            "select": columns, "llm_junior_ok": verdict, "first_seen": _since(days),
            "order": "first_seen.desc", "limit": limit, **where, **(only or {}).get(table, {})}).json()
        if not rows:
            continue
        with ThreadPoolExecutor(max_workers=4) as pool:
            done = sum(pool.map(lambda r: _rejudge(table, r), rows))
        print(f"[heal] {table}: {done}/{len(rows)} re-judged", file=sys.stderr)


def hide_worthy(rows):
    """Company keys (config_store.flat) whose own record says to hide them."""
    roles = defaultdict(dict)       # company -> {title: refused or reposted}
    for r in rows:
        bad = (r["llm_reason"] or "").startswith((llm_fit.NO_SPONSOR, llm_fit.REPOSTER))
        company, title = config_store.flat(r["company"]), config_store.flat(r["title"])
        if company:
            roles[company][title] = roles[company].get(title, False) or bad
    return sorted(c for c, t in roles.items()
                  if sum(t.values()) >= LEARN_MIN_ROLES
                  and sum(t.values()) / len(t) >= LEARN_MIN_SHARE)


def learn():
    today = datetime.now(timezone.utc).date().isoformat()
    if config_store.learned().get("date") == today:
        return
    rows = []
    for table in TABLES:
        page, offset = [None], 0
        while page:
            page = _call("GET", table, params={
                "select": "company,title,llm_reason", "llm_junior_ok": "not.is.null",
                "first_seen": _since(LEARN_DAYS), "order": "id",
                "limit": 1000, "offset": offset}).json()
            rows += page
            offset += 1000
    # A company on the priority list is never hidden automatically.
    keep = {config_store.flat(n) for n in config_store.priority()[1]}
    companies = [c for c in hide_worthy(rows) if c not in keep]
    _call("POST", "settings", params={"on_conflict": "key"},
          json={"key": config_store.LEARNED_KEY,
                "value": json.dumps({"date": today, "companies": companies})})
    print(f"[heal] hiding {len(companies)} companies on their record", file=sys.stderr)


def run():
    for step in (recheck, learn):
        try:
            step()
        except Exception as e:
            print(f"[heal] {step.__name__} failed: {type(e).__name__}: {e}", file=sys.stderr)


if __name__ == "__main__":
    from dotenv import find_dotenv, load_dotenv
    load_dotenv(find_dotenv())
    # jobhive always had its descriptions, so its verdicts stand.
    recheck(int(sys.argv[1]), limit=1000, verdict="is.true",
            only={"jobs": {"source": "not.in.(nokia,nuworks,jobhive)"}})
