"""The Google Maps Extractor's saved searches, read as one business per lead.

Works for any region the searches covered. Region filters are options of load(): the
caller (the /leads prompt) decides them, e.g. dutch_speaking for Flanders and the Netherlands.

Copied from Sellbird's discover.py (its omkar_csv provider and junk filters) and
its database step: the same rows are kept and merged the same way, without the
database. Sellbird is AGPL-3.0; see LICENSE.
"""
from __future__ import annotations

import csv
import json
import math
import os
import re
import unicodedata
from collections import Counter
from datetime import date
from pathlib import Path
from urllib.parse import urlparse

from web import BOOKING_SITE, BOOKING_TOOLS

JUNK_DOMAIN_PATTERNS = tuple(re.compile(p, re.I) for p in (
    # directories & marketplaces
    r"(^|\.)(yelp|yellowpages|superpages|manta|bbb|angi|angieslist|homeadvisor)\.",
    r"(^|\.)(thumbtack|houzz|porch|buildzoom|networx|modernize|nextdoor)\.",
    r"(^|\.)(facebook|instagram|twitter|x|linkedin|youtube|tiktok|pinterest)\.",
    r"(^|\.)(meetup|eventbrite)\.",
    r"(^|\.)(indeed|glassdoor|ziprecruiter|craigslist|zillow|realtor)\.",
    r"(^|\.)(mapquest|foursquare|tripadvisor|trustpilot|birdeye|expertise)\.",
    r"(directory|listings?|find-?a-|top\d+|best-?of)\.",
    # Job boards, directories, and marketplaces.
    r"(^|\.)(naukri|jobrapido|jobsora|empleos|shine|foundit|timesjobs|freelancer|upwork)\.",
    # Indian directories & marketplaces
    r"(^|\.)(indiamart|justdial|tradeindia|exportersindia|sulekha|urbanpro|yet5)\.",
    r"(^|\.)(olx|quikr|flipkart|snapdeal|myntra|shopclues|etsy|ebay|alibaba|aliexpress)\.",
    # hobby communities & model repositories — never a prospect
    r"(^|\.)(boardgamegeek|team-bhp|hackaday|instructables|thingiverse|printables|cults3d|thangs|grabcad)\.",
    # media & reference
    r"(^|\.)(wikipedia|reddit|quora|medium|substack|forbes|inc|entrepreneur)\.",
    r"(news|magazine|journal|gazette|tribune|herald)\.(com|org|net)$",
    # institutional
    r"\.(edu|gov|mil)$",
    r"(hospital|healthsystem|medicalcenter)\.",
    r"health\.org$",
    # startup databases, launch sites and tech press (the YC preset's noise)
    r"(^|\.)(ycombinator|workatastartup|startupschool|yclist|ycdb|seedtable)\.",
    r"(^|\.)(crunchbase|techcrunch|wellfound|angel|tracxn|pitchbook)\.",
    r"(^|\.)(cbinsights|producthunt|f6s|dealroom|growjo|owler|zoominfo)\.",
    r"(^|\.)github\.com$",
    # hosted job boards: the company is whoever's board it is, not the host
    r"(^|\.)(job-)?boards\.(eu\.)?greenhouse\.io$",
    r"(^|\.)jobs\.(eu\.)?lever\.co$",
    r"(^|\.)jobs\.ashbyhq\.com$",
    r"(^|\.)(apply|jobs)\.workable\.com$",
    r"(^|\.)(jobs|careers)\.smartrecruiters\.com$",
    r"(^|\.)jobs\.jobvite\.com$",
    r"(^|\.)ats\.rippling\.com$",
    r"(^|\.)(myworkdayjobs|applytojob)\.com$",
    # a company's board on these lives on a subdomain; the bare domain is
    # the vendor, which may be someone's prospect
    r"\.(icims|bamboohr|recruitee|teamtailor)\.com$",
    r"\.breezy\.hr$",
    r"\.jobs\.personio\.(de|com)$",
    # job sites named for the job: jobs.com, careers.co.uk
    r"^(jobs|careers)\.((co|com|org|net|ac)\.)?[a-z]{2,}$",
    # accelerators' own sites (the accelerator preset's noise)
    r"(^|\.)(techstars|antler|joinef|southparkcommons|aigrant|a16z|pioneer|plugandplaytechcenter|plugandplay)\.",
    r"(^|\.)(500\.co|neo\.com)$",
    # funding news, wires and round trackers (the funding preset's noise)
    r"(^|\.)(prnewswire|businesswire|globenewswire|accesswire|einpresswire|newswire|finsmes|axios)\.",
    r"(^|\.)(venturebeat|siliconangle|eu-startups|sifted|geekwire|thesaasnews|fortune|bloomberg)\.",
    r"(^|\.)(reuters|wsj|cnbc|businessinsider|privco|recentfunding|pulse2|startupfundraising)\.",
    r"(^|\.)(startupintros|openvc|siliconcanals|startupdaily|e27|similarweb|vcbacked|roundos)\.",
    r"(^|\.)(techfundingnews|startups\.gallery)",
    r"(^|\.)tech\.eu$",
    # infrastructure that is never a prospect
    r"(^|\.)(google|bing|yahoo|duckduckgo|amazon|apple|microsoft)\.",
    r"(wordpress|wix|squarespace|shopify|godaddy|weebly|webflow)\.com$",
))

# Names that mean the row is a category page or an aggregator, not a business.
JUNK_NAME_PATTERNS = tuple(re.compile(p, re.I) for p in (
    r"^\s*(top|best|\d+)\s+\d*\s*(best\s+)?\w+.*\b(in|near|of)\b",
    r"\b(directory|listings?|reviews? of|compare|find a)\b",
    # "Ohio HOA Management Company List", "List of Plumbers in Austin"
    r"\b(compan(y|ies)|firms?|contractors?|businesses|providers?)\s+list\b",
    r"\blist of\b",
))


# What a host name can hold. It names a file in the cache too, so no slashes of either kind.
HOST = re.compile(r"[\w.-]+")


def normalize_domain(url_or_domain: str) -> str:
    """A bare, lowercase, www-less hostname — the entity-resolution key.

    Entity resolution decides whether any of this is real. Get it wrong and
    every trend built on top is garbage.
    """
    if not url_or_domain:
        return ""
    raw = url_or_domain.strip().lower()
    if "://" not in raw:
        raw = "http://" + raw
    try:
        host = (urlparse(raw).hostname or "").strip(".")
    except ValueError:  # "http://[x"
        return ""
    if not HOST.fullmatch(host):
        return ""
    return host[4:] if host.startswith("www.") else host


def web_address(url: str) -> str:
    """The address when it is one of a website, else "": no file:, javascript: or mailto:, and a host
    that can exist. What a business filled in on Maps is not to be trusted."""
    other = re.match(r"(?!https?:)[a-z][a-z0-9+.-]*:(?!\d)", url.strip(), re.I)
    return "" if other or not normalize_domain(url) else url


# Local patch: booking, link-in-bio and listing hosts a small business uses in
# place of a website. shortcut: a fixed list, add a host when an import shows one.
_PLATFORM_PAGE = re.compile(
    rf"(^|\.)({BOOKING_TOOLS}|linktr|ivof|openingsurengids|goudengids|cylex|infobel|"
    r"bizzy|wa|psycholoog|vind-een-psycholoog|vindeentherapeut|desocialekaart|openingsuren|"
    r"companyweb|solvari|trustup)\.|(^|\.)(ibeauty\.be|vev\.co|cal\.com)$", re.I)


def _plain(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower())


def _town_page(site: str, *towns: str) -> bool:
    """True for a page on the town's own website ("avelgem.be/companyguide/22" in Avelgem)."""
    path = urlparse(site if "://" in site else f"http://{site}").path.strip("/")
    label = _plain(normalize_domain(site).split(".")[0])
    return bool(path and label) and label in {_plain(t) for t in towns}


def is_junk(domain: str, name: str = "") -> bool:
    """True when this row would pollute the database rather than fill it."""
    if domain:
        if any(p.search(domain) for p in JUNK_DOMAIN_PATTERNS):
            return True
        # A bare TLD or an IP address is never a business we can profile.
        if "." not in domain or re.fullmatch(r"[\d.]+", domain):
            return True
    if name and any(p.search(name) for p in JUNK_NAME_PATTERNS):
        return True
    return False


def _flemish_or_dutch(address: str, lat: float | None = None, lon: float | None = None) -> bool:
    """Local patch: keep Dutch-speaking addresses only.

    A Dutch postcode ("1012 LG") is the Netherlands. A Belgian one is kept
    only in Flanders: 1500-3999 and 8000-9999. Brussels (1000-1299),
    Walloon Brabant (1300-1499) and Wallonia (4000-7999) are dropped. An
    address with no postcode (a tradesman working from home hides his
    address on Maps) is placed by its coordinates, and dropped without them.
    """
    if re.search(r"\b[1-9]\d{3} ?[A-Z]{2}\b", address):
        return True
    m = re.search(r"\b([1-9]\d{3})\s+\w", address)
    if not m:
        # shortcut: a straight line for the language border and a box for Brussels, so a
        # few border towns (Halle, Kraainem, Comines) land on the wrong side and a strip
        # of Germany counts as Dutch; use real region polygons if those start to matter.
        if lat is None or lon is None or not (50.75 <= lat <= 53.6 and 2.5 <= lon <= 7.25):
            return False
        return not (50.76 <= lat <= 50.915 and 4.24 <= lon <= 4.485)
    code = int(m.group(1))
    return 1500 <= code <= 3999 or 8000 <= code <= 9999


def _postcode_city(address: str) -> str:
    """ "Veldstraat 1, 9000 Gent, Belgium" -> "Gent"."""
    m = re.search(r"\b[1-9]\d{3}(?: ?[A-Z]{2})?\s+(['’‘]?[^\W\d_][^,]*)", address)
    return m.group(1).strip() if m else ""


def _postcode(address: str) -> str:
    """The postcode in an address line, any common format: "9000", "1012 LG", "69003", "SW1A 1AA"."""
    m = re.search(r"\b([A-Z]{1,2}\d[A-Z\d]? ?\d[A-Z]{2}|\d{4} ?[A-Z]{2}|\d{4,5})\b", address or "")
    return m.group(1) if m else ""


def _query_region(query: str) -> str:
    """ "roofer in gent, east flanders, belgium" -> "near Gent", for a place with no address."""
    m = re.search(r" in ([^,]+)", query)
    return f"near {m.group(1).strip().title()}" if m else ""


def omkar_app_results() -> Path | None:
    """Where the Google Maps Extractor app keeps every search it ran.

    MAPS_RESULTS_DIR wins; otherwise the first of the usual app-data folders that exists.
    shortcut: only the Windows folder is confirmed; on macOS or Linux set MAPS_RESULTS_DIR
    (or --maps-results) if the app keeps its results elsewhere.
    """
    if os.environ.get("MAPS_RESULTS_DIR"):
        return Path(os.environ["MAPS_RESULTS_DIR"]).expanduser()
    home = Path.home()
    bases = [os.environ.get("APPDATA"), home / "Library" / "Application Support",
             os.environ.get("XDG_CONFIG_HOME") or home / ".config", home / ".local" / "share"]
    folders = [Path(b) / "googlemapsextractor" / "task_results" / "tasks" for b in bases if b]
    return next((f for f in folders if f.is_dir()), folders[0])


def omkar_files(csv_folder: Path, app_folder: Path | None) -> list[Path]:
    files = sorted(csv_folder.glob("*.csv")) if csv_folder.is_dir() else []
    if app_folder is not None and app_folder.is_dir():
        # By task number, the order the searches ran in: "10" after "9".
        files += sorted(app_folder.glob("*.ndjson"),
                        key=lambda f: (int(f.stem) if f.stem.isdigit() else 0, f.name))
    return files


def _flat(value) -> str:
    if value is None or isinstance(value, dict):
        return ""
    if isinstance(value, list):
        return ", ".join(str(v) for v in value if not isinstance(v, dict))
    return str(value).strip()


def _dicts(raw: dict, key: str) -> list[dict]:
    value = raw.get(key)
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def omkar_rows(path: Path):
    """Rows of one CSV export or app result file, as lowercase-keyed strings."""
    if path.suffix == ".ndjson":
        with path.open(encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    raw = json.loads(line)
                except ValueError:
                    continue  # the app may be writing the last line right now
                if isinstance(raw, dict):
                    row = {k.lower(): _flat(v) for k, v in raw.items()}
                    # _flat drops nested values; these are worth keeping.
                    where = raw.get("detailed_address")
                    if isinstance(where, dict):
                        row["city"] = _flat(where.get("city"))
                        row["postal_code"] = _flat(where.get("postal_code"))
                        row["country_code"] = _flat(where.get("country_code")).upper()
                    spot = raw.get("coordinates")
                    if isinstance(spot, dict):
                        row["latitude"] = _flat(spot.get("latitude"))
                        row["longitude"] = _flat(spot.get("longitude"))
                    reviews = [r for r in raw.get("featured_reviews") or [] if isinstance(r, dict)]
                    dates = [r["published_at_date"] for r in reviews if r.get("published_at_date")]
                    latest = str(max(dates))[:10] if dates else ""
                    row["latest_review"] = latest if re.fullmatch(r"\d{4}-\d{2}-\d{2}", latest) else ""
                    # What customers write, and whether the owner answers them.
                    row["review_text"] = " | ".join(_flat(r.get("review_text")) for r in reviews
                                                    if r.get("review_text"))
                    row["owner_replies"] = str(sum(bool(r.get("response_from_owner_text")) for r in reviews))
                    row["review_keywords"] = ", ".join(_flat(k.get("keyword")) for k in _dicts(raw, "review_keywords"))
                    row["about"] = ", ".join(_flat(o.get("name")) for a in _dicts(raw, "about")
                                             for o in _dicts(a, "options") if o.get("enabled"))
                    row["booking_links"] = ", ".join(_booking_links(raw))
                    row["owner_posts"] = str(len(_dicts(raw, "owner_posts")))
                    stars = raw.get("reviews_per_rating")
                    row["low_reviews"] = (str(sum(_whole(_flat(stars.get(n))) or 0 for n in ("1", "2")))
                                          if isinstance(stars, dict) else "")
                    yield row
        return
    with path.open(encoding="utf-8-sig", newline="") as f:
        for raw in csv.DictReader(f):
            # A row with more cells than the header puts the extras under None: they are dropped.
            yield {k.strip().lower(): (v if isinstance(v, str) else "").strip()
                   for k, v in raw.items() if k is not None}


def _booking_links(raw: dict) -> list[str]:
    """Where the profile sends people to book or order. Many owners fill in their own homepage,
    which says nothing about booking: that one is left out."""
    own, links = normalize_domain(_flat(raw.get("website"))), []
    for kind in ("reservations", "order_online_links"):
        for link in _dicts(raw, kind):
            url = web_address(_flat(link.get("link") or link.get("source")))
            if not url:
                continue
            at = urlparse(re.sub(r"(?<=[?&])(utm_\w+|gclid|fbclid)=[^&#]*&?", "", url if "://" in url else f"http://{url}"))
            homepage = normalize_domain(url) == own and not (at.path.strip("/") or at.query or at.fragment)
            if url not in links and (not homepage or re.search(BOOKING_SITE, url, re.I)):
                links.append(url)
    return links


def _truthy(value: str) -> bool:
    return value.strip().lower() in ("true", "yes", "1")


def _number(value: str) -> float | None:
    try:
        n = float(value.replace(",", "."))
    except ValueError:
        return None
    return n if math.isfinite(n) and n >= 0 else None


def _degrees(value: str) -> float | None:
    """A coordinate: unlike a review count it can be negative (west of Greenwich, south of the equator)."""
    try:
        return float(value)
    except ValueError:
        return None


def _whole(value: str) -> int | None:
    n = _number(value.replace(",", "").replace(".", ""))
    return int(n) if n is not None else None


def _business(row: dict, dutch_speaking: bool = False,
              countries: set[str] | None = None) -> dict | None:
    """One Maps row as a business, or None when it is closed, unnamed or outside the region asked for."""
    name, address = row.get("name", ""), row.get("address", "")
    closed = (_truthy(row.get("is_permanently_closed", ""))
              or "permanently" in row.get("status", "").lower())
    if not name or closed:
        return None
    if countries and row.get("country_code", "") not in countries:
        return None
    lat, lon = _number(row.get("latitude", "")), _number(row.get("longitude", ""))
    if dutch_speaking and not _flemish_or_dutch(address, lat, lon):
        return None
    place_id, kgmid, cid = row.get("place_id", ""), row.get("kgmid", ""), row.get("cid", "")
    ids = [i for i in (f"gmaps:{place_id}" if place_id else "",
                       f"dataforseo:cid:{cid}" if cid else "",
                       f"omkar:{kgmid}" if kgmid else "") if i]
    if not ids:
        return None
    site = row.get("website", "")
    domain = normalize_domain(site)
    # A place whose "website" is its Instagram, booking, directory or town page has no site of its own.
    if domain and (is_junk(domain) or _PLATFORM_PAGE.search(domain)
                   or _town_page(site, row.get("city", ""), _postcode_city(address))):
        domain = ""
    if is_junk(domain, name):
        return None
    return {
        "name": name, "domain": domain, "website": site if domain else "",
        "phone": row.get("phone") or row.get("phone_international", ""),
        "location": (_postcode_city(address) or row.get("city", "")
                     or _query_region(row.get("query", ""))),
        "country": row.get("country_code", ""),
        "postcode": row.get("postal_code") or _postcode(address),
        "phone_international": row.get("phone_international", ""),
        # No category on Maps: use the search term, "loodgieter in gent, ..." -> "loodgieter".
        "category": row.get("main_category") or row.get("query", "").split(" in ")[0],
        "source_url": row.get("link", "") or site,
        "external_id": ids[0], "ids": ids,
    }


def spots(places: dict[str, dict]) -> dict[tuple, list[tuple]]:
    """Every place that shows its address, by map square: (lat, lon, postcode, town)."""
    grid: dict[tuple, list[tuple]] = {}
    for p in places.values():
        lat, lon = _degrees(p.get("latitude", "")), _degrees(p.get("longitude", ""))
        code = p.get("postal_code") or _postcode(p.get("address", ""))
        if lat is not None and lon is not None and code:
            town = _postcode_city(p.get("address", "")) or p.get("city", "")
            grid.setdefault((round(lat, 1), round(lon, 1)), []).append((lat, lon, code, town))
    return grid


def nearest_spot(place: dict, grid: dict[tuple, list[tuple]]) -> tuple[str, str] | None:
    """(postcode, town) of the place nearest to one that hides its address. None: it has no
    coordinates. ("", ""): nothing any search found is within about 7 km of it."""
    lat, lon = _degrees(place.get("latitude", "")), _degrees(place.get("longitude", ""))
    if lat is None or lon is None:
        return None
    y, x = round(lat, 1), round(lon, 1)
    near = [s for dy in (-0.1, 0, 0.1) for dx in (-0.1, 0, 0.1)
            for s in grid.get((round(y + dy, 1), round(x + dx, 1)), [])]
    wide = math.cos(math.radians(lat))
    best = min(near, key=lambda s: math.hypot(s[0] - lat, (s[1] - lon) * wide), default=None)
    return (best[2], best[3]) if best else ("", "")


def load(csv_folder: Path, app_folder: Path | None = None, dutch_speaking: bool = False,
         countries: set[str] | None = None,
         where: re.Pattern | None = None) -> tuple[list[dict], dict[str, dict]]:
    """(businesses, every Maps row by "gmaps:<place_id>").

    Businesses merge one per website domain, else one per Maps place, and the first row seen keeps its name, phone and category, unless it
    has no phone and a later row for the same site has one. where keeps the places found by a matching
    search, before merging: a business with branches is then listed by its branch there.
    """
    files = omkar_files(csv_folder, app_folder if app_folder is not None else omkar_app_results())
    if not files:
        raise SystemExit(f"no Maps searches found in {app_folder or omkar_app_results()} or {csv_folder}."
                         " Run a search in Google Maps Extractor first, or point to its"
                         " task_results/tasks folder with --maps-results or MAPS_RESULTS_DIR.")
    places: dict[str, dict] = {}
    businesses: list[dict] = []
    by_key: dict[str, dict] = {}
    for path in files:
        rows = list(omkar_rows(path))  # one search's results: a few MB at most
        searched = str(date.fromtimestamp(path.stat().st_mtime))
        for row in rows:
            row["website"] = web_address(row.get("website", ""))
        # A place that hides its address has no country: it takes the one most places of its search have.
        by_query: dict[str, Counter] = {}
        for row in rows:
            if row.get("country_code"):
                by_query.setdefault(row.get("query", ""), Counter())[row["country_code"]] += 1
        for row in rows:
            if not row.get("country_code") and by_query.get(row.get("query", "")):
                row["country_code"] = by_query[row.get("query", "")].most_common(1)[0][0]
        for row in rows:
            if row.get("place_id"):
                key = f"gmaps:{row['place_id']}"
                # Every search that found the place, so a list can be cut to one area.
                row["queries"] = " | ".join(filter(None, (places.get(key, {}).get("queries", ""),
                                                           row.get("query", ""))))
                row["searched"] = searched
                row["app_queries"] = places.get(key, {}).get("app_queries", []) + (
                    [row.get("query", "")] if path.suffix == ".ndjson" else [])
                places[key] = row
            if where and not where.search(row.get("query", "")):
                continue
            biz = _business(row, dutch_speaking, countries)
            if biz is None:
                continue
            keys = ([f"domain:{biz['domain']}"] if biz["domain"] else []) + biz["ids"]
            known = next((by_key[k] for k in keys if k in by_key), None)
            if known is None:
                businesses.append(biz)
                by_key.update(dict.fromkeys(keys, biz))
            elif biz["phone"] and not known["phone"]:
                # A lead without a phone can't be called: a branch of the same site with one replaces it.
                known.update(biz)
                by_key.update(dict.fromkeys(keys, known))
            else:
                # A CSV export has no country or postcode: a later search of the same place fills them in.
                for field in ("country", "postcode", "phone_international"):
                    known[field] = known[field] or biz[field]
    return businesses, places
