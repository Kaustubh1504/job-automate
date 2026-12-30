"""Is this job relevant to the candidate? Judged by Claude.

Relevant means: a software, AI/ML or data role, in the US, at the right level --
a Summer 2027 internship, or a full-time role within the years bar. A false
verdict hides the job from the dashboard's Interns / New Grad views and keeps it
out of the Discord digests; the row is still stored.

Runs on the NEW rows of a poll, after the keyword gate and after the state-file
dedup -- never on the raw scrape. That placement is the whole cost story: the
gate+dedup set is a few hundred rows/day, while jobhive's raw scrape alone is
~3,300 companies' full boards (hundreds of roles each). Every source but Nokia
and NUworks is judged (see run.py UNJUDGED_SOURCES); jobspy_scraper.py judges
its own new rows.

jobhive carries its job descriptions; for the other sources the caller fetches
one (jd.py, jobspy_scraper.py), and a role whose description can't be read is
judged from its title, company and location. On jobhive, engine/yoe.py runs
first as a free prefilter: a full-time JD that states "8+ years" never reaches
the model.

Transport is the **Claude Code CLI** (`claude -p`), not the Anthropic SDK, so
this runs on the subscription rather than a per-token API key. Consequences
worth knowing:

  * ~16s per call (a Node process start plus a tool-call round trip), against
    ~2s for a direct API call. Concurrency in run.py covers it.
  * Each call is its own session -- no shared context, no conversation state.
  * `--json-schema` enforces the output shape; the parsed object comes back on
    the envelope's `structured_output`.
  * It counts against Claude Code usage limits, not a dollar balance.

FAILS OPEN, deliberately. The previous title classifier was a hard dependency
and the pipeline lost its gate when the quota died. Here every failure path --
CLI missing, not logged in, timeout, malformed output, over the call ceiling --
returns None: the row still stores, still shows, and is still notified, exactly
as if the judge did not exist. Only an explicit false hides a job, and the model
never decides whether a job is stored.

Failing open is also why a logout went unnoticed for days, so when the judge
switches itself off for a run it posts one alert to the ops channel
(DISCORD_WEBHOOK_URL).

Env:
    JOBFIT_MAX_CALLS    per-run ceiling on calls (default 400)
    JOBFIT_MODEL        model alias passed to --model (default "haiku")
    JOBFIT_TIMEOUT      per-call seconds (default 120)
    JOBFIT_CLI          path to the claude binary (default "claude")
"""

import json
import os
import subprocess
import sys
import tempfile
import threading
import urllib.request

from newgrad import MAX_YEARS_EXP

CLI = os.environ.get("JOBFIT_CLI", "claude")
MODEL = os.environ.get("JOBFIT_MODEL", "haiku")

# The requirements section is what decides this, and it is sent on every call.
# Greenhouse/Ashby/Eightfold put it after a long intro, so a 4000 cut routinely
# dropped it and the model ruled "no years stated". 12000 covers the scrapers'
# own caps (10k-12k).
MAX_JD_CHARS = 12000

# Consecutive failures after which the rest of the run is skipped. Not logged in
# and CLI-missing both fail every time; 150 sequential 120s timeouts would stall
# the poll far past its systemd timeout.
MAX_CONSECUTIVE_FAILURES = 3

SCHEMA = json.dumps({
    "type": "object",
    "properties": {
        "junior_ok": {"type": "boolean"},
        "min_years": {"type": ["integer", "null"]},
        "sponsorship_ok": {"type": "boolean"},
        "reason": {"type": "string"},
    },
    "required": ["junior_ok", "min_years", "sponsorship_ok", "reason"],
    "additionalProperties": False,
}, sort_keys=True)

# Given to the model so it can rule on postings that state no number -- plenty of
# big-company JDs (Apple among them) never do, and "no years stated" is not the
# same as "not eligible".
CANDIDATE_PROFILE = (
    "- Master's degree in Computer Science\n"
    "- About 1 year of professional software experience\n"
    "- Two software engineering internships\n"
    "- Part-time research assistantship"
)

# The role kinds the candidate wants (chosen 2026-12-10). Anything else is
# hidden however junior it is.
WANTED_ROLES = (
    "software engineering (backend, frontend, full-stack, mobile, platform, "
    "infrastructure, SRE/DevOps), AI/ML engineering (ML engineer, AI engineer, "
    "applied scientist, ML research), and data engineering or data science"
)

# Spelled out because the first version of this prompt marked a "2+ years" role
# junior_ok=false -- the model read "0-3 years" as "no experience at all" unless
# the boundary is stated as an explicit rule.
SYSTEM = (
    "You screen job postings for one specific candidate, who has:\n"
    f"{CANDIDATE_PROFILE}\n\n"
    f"The candidate wants only these kinds of roles: {WANTED_ROLES}.\n\n"
    "junior_ok means the posting is worth showing this candidate. Set it by these "
    "rules, in order:\n"
    "1. If the role is not one of the wanted kinds, false. Hardware, embedded, "
    "firmware, systems engineering, security, QA/test, IT/support, technician, "
    "analyst, product/program/project management, sales, and non-engineering roles "
    "are false.\n"
    "2. If the location is outside the United States, false. US locations and remote "
    "roles within the US are fine.\n"
    "3. If the posting says it will not sponsor a visa, or requires US citizenship or "
    "a security clearance, set sponsorship_ok false AND junior_ok false.\n"
    "4. If the role is an internship or co-op: true only for a Summer 2027 "
    "internship. One that names another term (Fall, Spring, Winter, a multi-season "
    "co-op) or an earlier year such as 2026 is false; one that names no term or year "
    "is true. An internship only for PhD students (\"currently enrolled in a PhD "
    "program\" as a requirement) is false; one also open to master's students, or "
    "that only prefers a PhD, is not. Asking for bachelor's students does not rule "
    "out this candidate. Rules 5-9 do not apply to internships.\n"
    f"5. If the posting asks for MORE than {MAX_YEARS_EXP} years of experience anywhere, "
    "false. This includes preferred, nice-to-have, and bonus qualifications, not just "
    "the required ones: \"Preferred: 3+ years\" is false.\n"
    "6. If the title is senior, staff, principal, lead, architect, director, a "
    "management role, or level III or above (\"Engineer III\"), false.\n"
    "7. If a PhD or doctorate is REQUIRED, false -- as is deep specialisation this "
    "candidate could not have. But \"MS or PhD\", \"advanced degree\", or \"graduate "
    "degree\" is satisfied by the candidate's master's, and \"PhD preferred\" or \"PhD "
    "a plus\" is not a requirement: those are true.\n"
    "8. If the posting states NO years anywhere, decide whether this "
    "candidate would plausibly be considered, given the profile above. A master's "
    "degree plus internships and a year of work is a credible early-career "
    "background, so a general software engineering role with no stated bar is true.\n"
    f"9. Otherwise ({MAX_YEARS_EXP} years or fewer, no blockers), true.\n\n"
    "Often there is no description. Then judge from the title, company and location "
    "alone, and do not reject a role only because the description is missing.\n\n"
    "min_years is the lowest number of years the posting requires, or null if it "
    "never states one. Do not infer a number that is not written down.\n\n"
    "sponsorship_ok is false ONLY if the posting explicitly refuses sponsorship or "
    "requires citizenship; silence means true.\n\n"
    "Judge only what the posting says. reason must be at most 100 characters.\n"
)

_lock = threading.RLock()
_calls = 0
_failures = 0
_disabled_reason = None

NOT_LOGGED_IN = "the claude CLI is not logged in"


def _limit():
    try:
        return int(os.environ.get("JOBFIT_MAX_CALLS", "400"))
    except ValueError:
        return 400


def _timeout():
    try:
        return float(os.environ.get("JOBFIT_TIMEOUT", "120"))
    except ValueError:
        return 120.0


def _disable(reason):
    global _disabled_reason
    with _lock:
        if _disabled_reason is not None:
            return
        _disabled_reason = reason
    print(f"[jobfit] disabled for this run: {reason}", file=sys.stderr)
    _alert(reason)


def _alert(reason):
    """One ops-channel ping per run in which verdicts stop."""
    webhook = os.environ.get("DISCORD_WEBHOOK_URL")
    if not webhook:
        return
    fix = ("Log it back in: `ssh kaustubh.local`, run `claude`, then `/login`."
           if reason == NOT_LOGGED_IN else "Check the jobhive run on the Pi.")
    body = json.dumps({"content": f"\u26a0\ufe0f **Claude fit check is off**: {reason}. "
                                  f"jobhive still saves jobs, just without verdicts. {fix}"})
    # Discord's edge rejects urllib's default User-Agent, so name the client.
    request = urllib.request.Request(
        webhook, data=body.encode(),
        headers={"Content-Type": "application/json", "User-Agent": "job-automate-jobfit"})
    try:
        urllib.request.urlopen(request, timeout=15).close()
    except Exception as e:
        print(f"[jobfit] alert failed: {e}", file=sys.stderr)


def _note_failure(detail):
    global _failures
    with _lock:
        _failures += 1
        count = _failures
    print(f"[jobfit] {detail}", file=sys.stderr)
    if count >= MAX_CONSECUTIVE_FAILURES:
        _disable(f"{count} consecutive failures; last: {detail}")


def _note_success():
    global _failures
    with _lock:
        _failures = 0


def judge(title, company, location, description):
    """{"junior_ok": bool, "min_years": int|None, "reason": str} or None.

    None means "not judged" -- it never means "not a fit"; callers must treat it
    as unknown.
    """
    global _calls

    if _disabled_reason:
        return None

    with _lock:
        if _calls >= _limit():
            _disable(f"hit JOBFIT_MAX_CALLS ({_limit()})")
            return None
        _calls += 1

    prompt = (
        f"Title: {title}\n"
        f"Company: {company}\n"
        f"Location: {location or 'not stated'}\n\n"
        + (f"Job description:\n{description[:MAX_JD_CHARS]}" if description
           else "Job description: not available.")
    )

    argv = [
        CLI, "-p",
        "--model", MODEL,
        "--output-format", "json",
        "--json-schema", SCHEMA,
        # No tools, no MCP servers, no skills: this is a text judgement, and a
        # tool call here would mean filesystem access from the poll path.
        "--tools", "",
        "--strict-mcp-config",
        "--disable-slash-commands",
        "--system-prompt", SYSTEM,
    ]

    try:
        # cwd is a neutral directory so no project CLAUDE.md, settings, or
        # workspace-trust state leaks into the judgement.
        proc = subprocess.run(
            argv,
            input=prompt,
            capture_output=True,
            text=True,
            timeout=_timeout(),
            cwd=tempfile.gettempdir(),
        )
    except FileNotFoundError:
        _disable(f"{CLI} not found on PATH")
        return None
    except subprocess.TimeoutExpired:
        _note_failure(f"{title[:40]!r}: timed out after {_timeout():.0f}s")
        return None
    except Exception as e:                                   # pragma: no cover
        _note_failure(f"{title[:40]!r}: {type(e).__name__}: {e}")
        return None

    # Logged out fails every call the same way: stop now rather than after the
    # failure streak, and say what it is.
    if '"api_error":"no_credential"' in (proc.stdout or ""):
        _disable(NOT_LOGGED_IN)
        return None

    if proc.returncode != 0:
        _note_failure(f"{title[:40]!r}: exit {proc.returncode}: "
                      f"{(proc.stderr or proc.stdout or '').strip()[:200]}")
        return None

    try:
        envelope = json.loads(proc.stdout)
    except (ValueError, TypeError):
        _note_failure(f"{title[:40]!r}: unparseable CLI output")
        return None

    if envelope.get("is_error"):
        _note_failure(f"{title[:40]!r}: {str(envelope.get('result'))[:200]}")
        return None

    # --json-schema puts the validated object here; `result` is the same thing as
    # a JSON string, so prefer the parsed field and fall back to the string.
    fit = envelope.get("structured_output")
    if not isinstance(fit, dict):
        try:
            fit = json.loads(envelope.get("result") or "")
        except (ValueError, TypeError):
            fit = None
    if not isinstance(fit, dict) or "junior_ok" not in fit:
        _note_failure(f"{title[:40]!r}: no structured output in envelope")
        return None

    _note_success()
    years = fit.get("min_years")
    reason = str(fit.get("reason") or "")[:180]
    # A role that won't sponsor is not a fit however junior it is, and the stored
    # reason has to say which of the two it was.
    sponsorship_ok = fit.get("sponsorship_ok")
    junior_ok = bool(fit["junior_ok"])
    if sponsorship_ok is False:
        junior_ok = False
        if "sponsor" not in reason.lower() and "citizen" not in reason.lower():
            reason = f"No sponsorship: {reason}"
    return {
        "junior_ok": junior_ok,
        "min_years": years if isinstance(years, int) else None,
        "reason": reason[:200],
    }


def calls_made():
    return _calls
