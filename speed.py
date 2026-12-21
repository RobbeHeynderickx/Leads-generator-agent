"""How fast a lead's website is on a phone, from Google PageSpeed Insights.

Needs a free API key in PAGESPEED_API_KEY (Google Cloud console, "PageSpeed Insights API"):
without one Google's shared quota is used up within minutes. Each check takes 10-30 seconds,
so only the best leads with a website are checked; scores are cached for RECHECK_DAYS.
"""
from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import httpx

from company_info import RECHECK_DAYS, _load, _save, data_file

API = "https://www.googleapis.com/pagespeedonline/v5/runPagespeed"
SLOW = 50  # Google's own line: under 50 is "poor"


def _score(client: httpx.Client, site: str, key: str) -> int | None:
    try:
        r = client.get(API, params={"url": site, "strategy": "mobile", "category": "performance", "key": key})
    except httpx.HTTPError:
        return None
    if r.status_code != 200:
        return None
    value = r.json().get("lighthouseResult", {}).get("categories", {}).get("performance", {}).get("score")
    return round(value * 100) if isinstance(value, (int, float)) else None


def mobile_scores(sites: dict[str, str], today: date | None = None) -> dict[str, int]:
    """domain -> mobile performance score 0-100, for sites {domain: url}; {} without a key."""
    key = os.environ.get("PAGESPEED_API_KEY", "")
    if not key or not sites:
        return {}
    today = today or date.today()
    cache_file = data_file("pagespeed.json")
    known = _load(cache_file)
    old = today - timedelta(days=RECHECK_DAYS)
    todo = {d: url for d, url in sites.items()
            if d not in known or date.fromisoformat(known[d]["at"]) <= old}
    if todo:
        print(f"  checking {len(todo)} websites on Google PageSpeed (mobile)...")
        with httpx.Client(timeout=90) as client, ThreadPoolExecutor(4) as pool:
            scores = pool.map(lambda url: _score(client, url, key), todo.values())
            for domain, score in zip(todo, scores):
                if score is not None:  # a failed check is tried again next build
                    known[domain] = {"score": score, "at": str(today)}
        _save(cache_file, known)
    return {d: known[d]["score"] for d in sites if d in known}
