#!/usr/bin/env python3
"""Poll every configured source and print newly-live roles, aggregated.

Sources are one of two kinds:
  - URL source -> append a SOURCES entry with a `parser` (see parsers/); a
                  conditional GET + ETag fetch is run for it.
  - collector  -> append a SOURCES entry with a `collector` (see collectors/);
                  it acquires its own listings (e.g. jobhive's live ATS scrape).

Schedule with cron using the project venv's Python (jobhive needs >=3.11), e.g.:
    */15 * * * * /Users/kaustubh/Desktop/job-automate/.venv/bin/python \\
        /Users/kaustubh/Desktop/job-automate/engine/run.py >> poll.log 2>&1

Requires: the project venv (requests, python-dotenv, jobhive-py).
Env: GITHUB_TOKEN, loaded from a .env file via find_dotenv().
"""

import dataclasses
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from dotenv import find_dotenv, load_dotenv

# Put the shared project root on the path so the common notifiers/ package
# (one level up, shared across every source repo) is importable.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import notifiers  # noqa: E402,F401  (importing registers every provider)
import parsers  # noqa: E402,F401  (importing registers every parser)
import collectors  # noqa: E402,F401  (importing registers every collector)
from notifiers.base import get_notifier  # noqa: E402
from poller import poll_all  # noqa: E402
from canonical import canonicalize  # noqa: E402
from classify import is_priority  # noqa: E402
import heal  # noqa: E402
import jd  # noqa: E402
import llm_fit  # noqa: E402
from newgrad import is_newgrad  # noqa: E402
import config_store  # noqa: E402
from store import SupabaseStore  # noqa: E402
from collectors.jobhive import LAST_RUN_STATS as jobhive_stats  # noqa: E402
from collectors.jobhive import full_description  # noqa: E402

load_dotenv(find_dotenv())

RAW = "https://raw.githubusercontent.com"

SOURCES = [
    # Summer2026-Internships (Simplify + vansh) were renamed in-place on GitHub to
    # Summer2027-Internships once the 2026 season passed -- same repo, so this URL
    # already serves 2027 listings via GitHub's raw-content redirect.
    {"name": "simplify-intern", "role_type": "intern", "parser": "simplify_schema",
     "url": f"{RAW}/SimplifyJobs/Summer2026-Internships/dev/.github/scripts/listings.json"},
    {"name": "vansh-2027-intern", "role_type": "intern", "parser": "simplify_schema",
     "url": f"{RAW}/vanshb03/Summer2027-Internships/dev/.github/scripts/listings.json"},
    {"name": "speedyapply-intern", "role_type": "intern", "parser": "speedyapply",
     "url": f"{RAW}/speedyapply/2026-SWE-College-Jobs/main/README.md"},
    # Built In: one centralized national board (country=USA covers every metro);
    # the builtin collector pages through all results. Add a sibling entry per
    # category (engineering, ai-machine-learning, ...) by changing the path.
    {"name": "builtin-engineering", "collector": "builtin",
     "url": "https://builtin.com/jobs/engineering/internship/entry-level?daysSinceUpdated=1&country=USA&allLocations=true"},
    {"name": "builtin-aiml", "collector": "builtin",
     "url": "https://builtin.com/jobs/ai-machine-learning/internship/entry-level?daysSinceUpdated=1&country=USA&allLocations=true"},
    {"name": "simplify-newgrad", "role_type": "newgrad", "parser": "simplify_schema",
     "url": f"{RAW}/SimplifyJobs/New-Grad-Positions/dev/.github/scripts/listings.json"},
    {"name": "vansh-newgrad", "role_type": "newgrad", "parser": "simplify_schema",
     "url": f"{RAW}/vanshb03/New-Grad-2027/dev/.github/scripts/listings.json"},
]

# jobhive (the live per-company ATS scrape, no maintainer lag) runs on its OWN
# timer via `run.py jobhive`. The ~3,300-company scrape is slow, so isolating it
# keeps the fast repo/Built In poll above from timing out -- and from discarding
# its results if jobhive overruns. Company list + filter live in
# config/targets.json and config/keywords.json.
JOBHIVE_SOURCES = [
    {"name": "jobhive", "collector": "jobhive"},
]

# NUworks (Northeastern Symplicity): authed JSON API, session in the shared
# `sessions` table (cURL-paste recovery like Handshake). Runs on its OWN timer
# (run.py nuworks) at a randomized 45-60 min offset to keep the polling cadence
# low-volume and unpredictable -- it can't ride the fast poller's timer without
# either firing hourly-on-the-dot or blocking the other fast sources. The URL
# carries the major/school filter; the collector stamps role_type per listing
# (co-op -> intern).
NUWORKS_SOURCES = [
    {"name": "nuworks", "collector": "nuworks",
     "url": "https://northeastern-csm.symplicity.com/api/v2/jobs?targeted_academic_majors=0160&screen_school=0240&sort=%21postdate"},
]

# YC 'Work at a Startup' (workatastartup.com): authed, Algolia-backed search.
# Self-acquiring collector (page -> Algolia ids -> /companies/fetch), session in
# the shared `sessions` table. Own randomized timer (run.py ycstartup), like
# NUworks, to keep the multi-step footprint low and unpredictable.
YCSTARTUP_SOURCES = [
    {"name": "ycstartup", "collector": "ycstartup"},
]

# Nokia: a single-company watch (not a domain-scoped feed) -- the user wants
# every open Nokia posting, any team/seniority, to apply to directly. Deliberately
# NOT added to FILTERED_SOURCES (no software-domain filter) so it's excluded from
# both the include-keyword gate below and the exclude/seniority list. Own timer,
# like NUworks/YCstartup.
NOKIA_SOURCES = [
    {"name": "nokia", "collector": "nokia"},
]

# Built In's boards and the Simplify/vansh listings.json lists aren't
# software-scoped -- they return every entry-level/new-grad role (sales, nursing,
# mechanical eng, analysts), and Simplify's own `category` field is unreliable
# (e.g. a hospital "Innovation District Intern" tagged AI/ML/Data). Gate them on
# the shared software-domain title filter (config_store.wanted) so only software
# roles pass. speedyapply-intern is a SWE-only repo and passes untouched.
FILTERED_SOURCES = {"builtin-engineering", "builtin-aiml", "simplify-newgrad",
                    "simplify-intern", "vansh-2027-intern",
                    "vansh-newgrad", "jobhive"}

# A dedicated subdirectory (rather than files sitting next to run.py) so the Pi
# deploy can tmpfs-mount just this one path -- every poll writes here, and an
# SD card has a limited write-cycle lifespan.
STATE_DIR = Path(__file__).with_name("state")
STATE_FILE = STATE_DIR / "state.json"
JOBHIVE_STATE_FILE = STATE_DIR / "state-jobhive.json"
NUWORKS_STATE_FILE = STATE_DIR / "state-nuworks.json"
YCSTARTUP_STATE_FILE = STATE_DIR / "state-ycstartup.json"
NOKIA_STATE_FILE = STATE_DIR / "state-nokia.json"


# Not judged: Nokia's channel is deliberately every Nokia posting, and NUworks'
# co-ops are top priority and would fail the Summer-2027-internship rule.
UNJUDGED_SOURCES = {"nokia", "nuworks"}

# Each judge() call spawns a `claude -p` process (Node), so this is bounded by
# the Pi's 4 cores and its RAM, not by the API. ~150 calls at ~8s each finishes
# in a few minutes, well inside the unit's TimeoutStartSec=3600.
FIT_WORKERS = int(os.environ.get("JOBFIT_WORKERS", "4"))


def judge_fit(listings):
    """Attach Haiku's relevance verdict (engine/llm_fit.py) to the new listings.

    Every source but UNJUDGED_SOURCES is judged, from the job description behind
    its link (jd.py), or its title alone where that can't be read. jobhive
    already has the JD: it sets `description` only on rows worth a call, so a
    jobhive row without one (a full-time JD stating more than the years bar, see
    collectors/jobhive.py) is ruled out without a call. Every failure leaves
    the verdict as it was; the row still stores, and heal.py retries it.
    """
    candidates = [l for l in listings
                  if l.source not in UNJUDGED_SOURCES
                  and (l.description or l.source != "jobhive")]
    verdicts = {}
    with ThreadPoolExecutor(max_workers=FIT_WORKERS) as pool:
        futures = {
            # Reading the JD is a network call, so it runs inside the worker, not
            # while submitting.
            pool.submit(lambda l=l: llm_fit.judge(l.title, l.company,
                                                  ", ".join(l.locations),
                                                  full_description(l) if l.source == "jobhive"
                                                  else jd.fetch(l.url))): l.key
            for l in candidates
        }
        for future in futures:
            try:
                verdicts[futures[future]] = future.result()
            except Exception as e:                      # judge() shouldn't raise
                print(f"[jobfit] unexpected: {e}", file=sys.stderr)

    judged = sum(1 for v in verdicts.values() if v)
    print(f"[jobfit] {judged}/{len(candidates)} judged "
          f"({llm_fit.calls_made()} calls)", file=sys.stderr)

    out = []
    for l in listings:
        fit = verdicts.get(l.key)
        if not fit and l.source == "jobhive" and l.description is None and l.min_years_exp:
            fit = {"junior_ok": False, "reason": f"Asks for {l.min_years_exp}+ years"}
        # Drop the JD either way: it must never reach the store. Where there is
        # no verdict, keep whatever the listing already carried rather than
        # blanking a value some other stage set.
        out.append(dataclasses.replace(
            l,
            description=None,
            llm_junior_ok=fit["junior_ok"] if fit else l.llm_junior_ok,
            llm_reason=fit["reason"] if fit else l.llm_reason,
        ))
    return out


def main(sources, state_file, with_stats=False, header=None, color=None, store_all=False):
    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        sys.exit("GITHUB_TOKEN not set")

    # Switched off on the dashboard's /config page: a source isn't polled at all,
    # a company or title word is dropped here, before judging/storing/notifying.
    off = config_store.hide_list()
    sources = [s for s in sources if s["name"] not in off["source"]]
    new, live, commit = poll_all(sources, state_file, token)
    shown = lambda l: not config_store.hidden(l.title, l.company, l.source, off)
    new = [l for l in new if shown(l)]
    live = [l for l in live if shown(l)]
    # Drop non-software roles from the un-scoped board/listings feeds (Built In,
    # Simplify/vansh) before storing/notifying; SWE-curated sources pass through.
    # Keyword gate only (exclude drops, a domain term keeps) -- applied to `live`
    # (superset of `new`).
    if any(l.source in FILTERED_SOURCES for l in live):
        inc, exc = config_store.keywords()
        keep = lambda l: (l.source not in FILTERED_SOURCES
                          or config_store.wanted(l.title, inc, exc))
        new = [l for l in new if keep(l)]
        live = [l for l in live if keep(l)]
    # Tag the priority flag once so the store and the Discord summary share it.
    new = [dataclasses.replace(l, priority=is_priority(l)) for l in new]
    # Then ask the model about the new rows only -- after the gate and after the
    # state-file dedup, which is what keeps this ~150 calls instead of ~330k.
    new = judge_fit(new)

    # One id for this run: the NEW rows are stamped with it and the Discord link
    # carries it, so clicking the digest highlights exactly this scrape's roles.
    # Compact UTC timestamp -> unique per run.
    batch_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    # Always log to stdout (the cron log keeps the history); also push to Discord
    # if a webhook is configured. A notify failure must not lose the run.
    for listing in new:
        print(f"[{listing.source}] {listing.display()}")

    # Persist first (durable record), then notify. Each sink is failure-isolated
    # so one being down doesn't lose the run or block the other.
    sb_url, sb_key = os.environ.get("SUPABASE_URL"), os.environ.get("SUPABASE_KEY")
    if sb_url and sb_key:
        try:
            store = SupabaseStore(sb_url, sb_key)
            if store_all:
                # Persist the FULL current active set (idempotent upsert) so the
                # dashboard reflects every open role -- not just post-baseline
                # transitions -- fixing the missing backlog. Only the new rows carry
                # this run's batch_id (for the /all highlight); the rest are saved
                # without it so any prior batch stamp is preserved.
                new_keys = {canonicalize(l.url) or l.key for l in new}
                seen_live = [dataclasses.replace(l, priority=is_priority(l))
                             for l in live if (canonicalize(l.url) or l.key) not in new_keys]
                store.save(seen_live, batch_id=None)
            store.save(new, batch_id=batch_id, fit=True)
        except Exception as e:
            # Not committed and not announced: the next run finds them again.
            print(f"supabase store failed: {e}", file=sys.stderr)
            return
    commit()

    # Discord: each bucket has its OWN webhook/channel, so the channel itself
    # tells you which bucket a ping is from -- no need to mix role types into one
    # digest. Unsetting a webhook silently pauses just that bucket.
    # DISCORD_INTERN_WEBHOOK_URL is separate from DISCORD_WEBHOOK_URL (which
    # carries operational alerts only -- session expiry, rate-limit back-off), so
    # pausing intern digests doesn't also silence those. jobright posts its own
    # intern digest separately (engine/jobright.py).
    webhook = os.environ.get("DISCORD_INTERN_WEBHOOK_URL")
    if webhook:
        # Only an explicit "not relevant" is held back: an unjudged row still pings.
        interns = [l for l in new if l.role_type == "intern" and l.source != "nokia"
                   and l.llm_junior_ok is not False]
        try:
            # The jobhive scrape-health line only makes sense on the jobhive run.
            get_notifier("discord")(webhook).send(
                interns, stats=jobhive_stats if with_stats else None,
                header=header, color=color, path="/all", batch_id=batch_id)
        except Exception as e:
            print(f"discord notify failed: {e}", file=sys.stderr)

    # The new-grad feed: both listing repos, Built In's entry-level roles, and the
    # jobhive roles judged to fit 0-3 years (engine/newgrad.py, which mirrors the
    # dashboard's rule so the digest and /newgrad show the same jobs).
    #
    # vansh-newgrad (New-Grad-2027) is year-scoped by repo, but went dormant
    # 2026-08-21 -- its newest posting is weeks stale, so the parser's 24h recency
    # gate yields nothing. simplify-newgrad isn't year-scoped across its whole
    # backlog, but notify only ever sees the last 24h of postings, and a new-grad
    # role posted now targets the current graduating class -- so recency does the
    # year-scoping in practice.
    newgrad_webhook = os.environ.get("DISCORD_NEWGRAD_WEBHOOK_URL")
    if newgrad_webhook:
        newgrads = [l for l in new if is_newgrad(l)]
        try:
            get_notifier("discord")(newgrad_webhook).send(
                newgrads, header="\U0001f393 New Grad 2027", path="/newgrad", batch_id=batch_id)
        except Exception as e:
            print(f"discord new-grad notify failed: {e}", file=sys.stderr)

    # Nokia: its own dedicated channel, every new posting regardless of role_type
    # (any team, any seniority -- see collectors/nokia.py), kept out of the two
    # blocks above via the `source != "nokia"` / `source == "vansh-newgrad"` guards.
    nokia_webhook = os.environ.get("DISCORD_NOKIA_WEBHOOK_URL")
    if nokia_webhook:
        nokia_jobs = [l for l in new if l.source == "nokia"]
        try:
            get_notifier("discord")(nokia_webhook).send(
                nokia_jobs, header="\U0001f4e1 Nokia", path="/all", batch_id=batch_id,
                list_mode=True)
        except Exception as e:
            print(f"discord nokia notify failed: {e}", file=sys.stderr)


if __name__ == "__main__":
    # Two independently-scheduled groups (separate timers + state files) so the
    # slow ~3,300-company jobhive ATS scrape can't delay -- or, on timeout,
    # discard -- the fast GitHub-repo / Built In poll:
    #   run.py           -> repo + Built In sources (fast, hourly)
    #   run.py jobhive   -> jobhive ATS scrape only (slow, its own 2h timer)
    #   run.py nuworks   -> NUworks authed API only (its own randomized timer)
    arg = sys.argv[1] if len(sys.argv) > 1 else ""
    if arg == "jobhive":
        main(JOBHIVE_SOURCES, JOBHIVE_STATE_FILE, with_stats=True)
    elif arg == "nuworks":
        # NUworks is the highest-priority signal (Northeastern-exclusive co-ops),
        # so its digest goes out as a crimson embed with a banner title to stand
        # apart from every other source's plain-text message.
        main(NUWORKS_SOURCES, NUWORKS_STATE_FILE,
             header="🚨🎓 NUWORKS — TOP-PRIORITY CO-OPS 🎓🚨",
             color=0xE11D48)
    elif arg == "ycstartup":
        # YC startups: its own YC-orange embed so it stands apart from NUworks
        # (crimson) and the plain-text sources.
        main(YCSTARTUP_SOURCES, YCSTARTUP_STATE_FILE,
             header="🟧 YC STARTUPS — new intern roles 🟧",
             color=0xFB651E)
    elif arg == "nokia":
        main(NOKIA_SOURCES, NOKIA_STATE_FILE)
    else:
        # store_all: the fast poller's repo/board feeds expose their full active
        # set each run, so persist all of it (not just new transitions) to keep the
        # dashboard complete. jobhive/nuworks/ycstartup stay new-only (jobhive's
        # live set is huge; the others are low-volume).
        main(SOURCES, STATE_FILE, store_all=True)
        heal.run()
