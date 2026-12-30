"""The job description behind an apply link, for sources that only list titles
(Built In, the GitHub lists). Read for the fit judge (llm_fit.py), never stored.

One reader for every site rather than one per ATS: nearly all job pages embed a
schema.org JobPosting block for Google Jobs, and the rest mostly render the
posting as plain text. A page with neither (JavaScript-only, blocked, gone)
returns None and the role is judged from its title, as before."""

import html
import json

from bs4 import BeautifulSoup
from curl_cffi import requests

TIMEOUT = 15
# A real posting is longer than this; login walls and empty app shells aren't.
MIN_PAGE_CHARS = 1000


def _posting(node):
    """The JobPosting description anywhere inside a JSON-LD value, or None."""
    if isinstance(node, list):
        return next((d for d in map(_posting, node) if d), None)
    if not isinstance(node, dict):
        return None
    if "JobPosting" in str(node.get("@type")) and node.get("description"):
        extra = [node.get(k) for k in ("qualifications", "experienceRequirements")]
        return "\n".join([str(node["description"])] + [e for e in extra if isinstance(e, str)])
    return _posting(node.get("@graph"))


def fetch(url):
    """The posting's text, or None."""
    text, landed = _read(url)
    # Some lists link the application form; the posting is the page above it.
    if not text and landed.endswith("/apply"):
        text, _ = _read(landed.removesuffix("/apply"))
    return text


def _read(url):
    """(posting text or None, the URL after redirects)."""
    try:
        page = requests.get(url, impersonate="chrome", timeout=TIMEOUT)
    except requests.RequestsError:
        return None, url
    landed = page.url.split("?")[0].rstrip("/")
    if not page.ok:
        return None, landed
    soup = BeautifulSoup(page.text, "html.parser")
    for tag in soup.select('script[type="application/ld+json"]'):
        try:
            text = _posting(json.loads(tag.get_text(), strict=False))
        except ValueError:
            continue
        if text:
            return BeautifulSoup(html.unescape(text), "html.parser").get_text("\n", strip=True), landed
    for tag in soup(["script", "style", "nav", "header", "footer", "noscript"]):
        tag.decompose()
    text = soup.get_text("\n", strip=True)
    return (text if len(text) >= MIN_PAGE_CHARS else None), landed
