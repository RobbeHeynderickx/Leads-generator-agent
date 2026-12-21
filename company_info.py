"""what a lead's own website tells us, and the company behind the lead.

- the BTW number a Belgian site must show, and a link to the annual accounts at the National Bank
- signs the site is outdated (not mobile-friendly, no https, an old copyright year, under
  construction, or it does not load)
- a site the business has but never linked on its Maps profile
- email addresses the business's own site shows
- what was looked up by hand for a lead, its company, a site Maps does not link, or a pitch line:

    python -m company_info "0470 11 22 33" --number 0203.201.340 --started 2019-04-01 --legal-form BV
    python -m company_info "0470 11 22 33" --site zorbasan.be
    python -m company_info "0470 11 22 33" --pitch "201 reviews at 4.9, but only a Facebook page"
    python -m company_info "0470 11 22 33" --books-online yes
    python -m company_info --pitches pitches.json      # {"<phone>": "<pitch line>", ...}
"""
from __future__ import annotations

import argparse
import asyncio
import gzip
import json
import logging
import os
import re
import unicodedata
from datetime import date, timedelta
from html import unescape
from pathlib import Path
from urllib.parse import urljoin, urlparse

from maps import HOST, is_junk, normalize_domain
from web import BOOKING_PATH, BOOKING_SYSTEMS, BOOKING_TEXT, BOOKING_WORDS, Fetcher

PROJECT_ROOT = Path(__file__).resolve().parent
STALE_DAYS = 365  # a sitemap whose newest page is older than this reads as a neglected site
RETRY_DEAD_DAYS = 7  # a site that did not load gets another try after a week
THIN_PAGE = 40  # fewer visible words than this: the page is drawn by JavaScript, which is not run here
RECHECK_DAYS = 90  # a site that loaded is read again after three months: sites break and get replaced

logger = logging.getLogger(__name__)

# Caches, hand-recorded facts and built lists live here; a plugin install points it outside the code.
DATA = PROJECT_ROOT / "data"


def use_data(folder: Path | str | None) -> None:
    global DATA
    if folder:
        DATA = Path(folder).expanduser()


def data_file(name: str) -> Path:
    return DATA / name


def valid_number(digits: str) -> bool:
    """A Belgian enterprise number: 10 digits, 0 or 1 first, mod-97 check on the last two."""
    return (len(digits) == 10 and digits.isdigit() and digits[0] in "01"
            and 97 - int(digits[:8]) % 97 == int(digits[8:]))


_KEY = re.compile(r"(?i)\bBE(?=\s?[01]\d)|btw|vat|tva|ondernemings|\bkbo|\bbce|\brpr|\brpm")
_NUM = re.compile(r"[01]\d{3}[.\s]?\d{3}[.\s]?\d{3}")


def btw_in(text: str) -> str:
    """The enterprise number a page states next to "BTW", "BE", "KBO" and the like, else ""."""
    for key in _KEY.finditer(text):
        m = _NUM.search(text, key.end(), key.end() + 40)
        if m and valid_number(digits := re.sub(r"\D", "", m.group())):
            return digits
    return ""


# The patterns that read a page must stay fast on one that is built to be slow: a tag nobody closes
# runs to the end of the page (as in a browser), and no part is tried again from every letter.
def _text(html: str) -> str:
    html = re.sub(r"(?is)<(script|style)\b.*?(</\1>|\Z)", " ", html or "")
    return unescape(re.sub(r"(?s)<[^>]+(>|\Z)", " ", html))


# Country calling codes of one or two digits; every other code has three (ITU E.164, prefix-free).
_SHORT_CODES = {"1", "7", "20", "27", "30", "31", "32", "33", "34", "36", "39", "40", "41", "43",
                "44", "45", "46", "47", "48", "49", "51", "52", "53", "54", "55", "56", "57", "58",
                "60", "61", "62", "63", "64", "65", "66", "81", "82", "84", "86", "90", "91", "92",
                "93", "94", "95", "98"}


def phone_key(phone: str) -> str:
    """The national number, so a phone matches however it is written; "" when too short to trust.

    "0470 11 22 33", "+32 470 11 22 33" and "0032 470 11 22 33" -> "470112233".
    """
    raw = (phone or "").strip().lstrip("( ")  # "(+32) 470 ..." is international too
    digits = re.sub(r"\D", "", raw)
    if raw.startswith("+") or digits.startswith("00"):
        digits = digits.removeprefix("00") if not raw.startswith("+") else digits
        size = 1 if digits[:1] in _SHORT_CODES else 2 if digits[:2] in _SHORT_CODES else 3
        digits = digits[size:]
    digits = digits.lstrip("0")  # the trunk 0 of a national number (and Italy's leading 0)
    return digits if len(digits) >= 7 else ""


_BUILDING = re.compile(r"(?i)under construction|in opbouw|binnenkort online|coming soon|"
                       r"wordt vernieuwd|site in aanbouw")
_COPYRIGHT = re.compile(r"(?i)(?:©|&copy;|copyright)\D{0,20}(?:\d{4}\s*[-–]\s*)?(20\d{2})")


_EMAIL = re.compile(r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]{1,64}@(?:[A-Za-z0-9-]{1,63}\.){1,6}[A-Za-z]{2,24}")
_NOT_EMAIL = re.compile(r"(?i)\.(png|jpe?g|gif|svg|webp|css|js)$|example\.|sentry|wixpress|"
                        r"@(domain|email|e-?mail|yourdomain|votredomaine)\.|^(u00|x00)")


def emails_in(html: str) -> list[str]:
    """Email addresses a page shows, from mailto links and its text; at most three."""
    html = unescape(html or "")
    found = re.findall(r"(?i)mailto:([^\"'?>\s]+)", html) + _EMAIL.findall(_text(html))
    out: list[str] = []
    for mail in found:
        mail = mail.strip(".,;:").lower()
        if _EMAIL.fullmatch(mail) and not _NOT_EMAIL.search(mail) and mail not in out:
            out.append(mail)
    return out[:3]


def site_gaps(site: str, home: str, this_year: int) -> list[str]:
    """What a visitor would notice is wrong with this homepage."""
    gaps = []
    if _BUILDING.search(text := _text(home)) and len(text.split()) < 300:
        gaps.append("site under construction")
    if not re.search(r"(?i)<meta\b[^<>]*\bname=[\"']viewport", home):
        gaps.append("not mobile-friendly")
    if site.startswith("http://"):
        gaps.append("no https")
    years = [int(y) for y in _COPYRIGHT.findall(home)]
    if years and max(years) <= this_year - 3:
        gaps.append(f"copyright {max(years)}")
    return gaps


_LEGAL_LINK = re.compile(r"(?i)contact|privacy|disclaimer|juridisch|wettelijk|voorwaarden|"
                         r"colofon|impressum|cookie|over-ons|over_ons|about")


async def _sitemap_age(pc: Fetcher, site: str, today: date) -> int | None:
    """Days since the newest <lastmod> in the sitemap, None without one."""
    dates = re.findall(r"<lastmod>\s*(\d{4}-\d{2}-\d{2})", await pc._get(f"{site}/sitemap.xml"))
    try:
        return (today - date.fromisoformat(max(dates))).days if dates else None
    except ValueError:
        return None


def _keep(page: Path, home: str) -> None:
    page.parent.mkdir(parents=True, exist_ok=True)
    part = page.with_suffix(".part")
    part.write_bytes(gzip.compress(home.encode("utf-8", "replace")))
    os.replace(part, page)


def _seen(pattern: str, home: str) -> str:
    """What the pattern matched with a little of what surrounds it, "" when it isn't there."""
    m = re.search(pattern, home, re.I)
    return " ".join(home[max(0, m.start() - 25):m.end() + 25].split()) or pattern if m else ""


def _booking_page(page: Path) -> Path:
    """Where the pages behind a homepage's booking links are kept ("~" is in no host name)."""
    return page.with_name(page.name.replace(".html.gz", "~booking.html.gz"))


def _link(site: str, href: str) -> str:
    try:
        return urljoin(site + "/", unescape(href).strip())
    except ValueError:  # "http://[x": one malformed link must not lose the site
        return ""


def _booking_links(site: str, home: str) -> list[tuple[str, str]]:
    """(address, words) of the links on a homepage that are about booking."""
    out: list[tuple[str, str]] = []
    for tag in re.finditer(r"(?i)<a\b[^<>]*>", home):
        href = re.search(r"(?i)\bhref=[\"']([^\"'#]+)", tag.group())
        words = " ".join(_text(home[tag.end():tag.end() + 300].split("</a", 1)[0]).split())
        if href and re.search(BOOKING_WORDS, f"{href[1]} {words}", re.I):
            link = (_link(site, href[1]), words)
            if link[0] and link not in out:
                out.append(link)
    return out


def _takes_bookings(domain: str, home: str, booking: str) -> bool:
    """Whether a homepage, or the pages behind its booking links, lead to online booking."""
    text = " ".join(_text(home).split())
    if (any(re.search(p, page, re.I) for p in BOOKING_SYSTEMS for page in (home, booking))
            or any(re.search(p, text, re.I) for p in BOOKING_TEXT)):
        return True
    for url, words in _booking_links(f"https://{domain}", home):
        host = normalize_domain(url) if url.startswith("http") else ""
        if host.endswith(domain) and re.search(BOOKING_PATH + r"[\w-]*/?$", urlparse(url).path, re.I):
            return True
        # A booking button to somebody else's site is a booking system, also when it isn't a known one.
        if (host and re.search(BOOKING_WORDS, words, re.I) and not is_junk(host) and "whatsapp" not in host
                and host != "wa.me" and not host.endswith(domain) and not domain.endswith(host)):
            return True
    return False


async def _site_info(pc: Fetcher, domain: str, today: date, extras: bool = False,
                     page: Path | None = None, url: str = "") -> dict:
    site, home = await pc._resolve_site(domain, url)
    if page:
        _keep(page, home)  # empty when it could not be read
    if page and extras:
        links = dict.fromkeys(u for u, _ in _booking_links(site, home) if normalize_domain(u).endswith(domain))
        _keep(_booking_page(page), "\n".join([await pc._get(u) for u in list(links)[:2]]))
    if not home:
        if domain.lower().removeprefix("www.") in pc.challenged | pc.refused:
            # a bot check or a refusal, not a broken site
            return {"btw": "", "gaps": [], "emails": [], "at": str(today), "sitemap_age": None}
        return {"dead": str(today), "url": url}
    info = {"btw": btw_in(_text(home)), "gaps": site_gaps(site, home, today.year),
            "emails": emails_in(home), "at": str(today)}
    if extras:
        info["sitemap_age"] = await _sitemap_age(pc, site, today)
    if info["btw"] and info["emails"]:
        return info
    links: list[str] = []
    for href in re.findall(r'(?i)href=["\']([^"\'#]+)', home):
        url = _link(site, href)
        host = (urlparse(url).hostname or "").lower()
        if host.endswith(domain) and _LEGAL_LINK.search(href) and url not in links:
            links.append(url)
    for url in links[:3]:
        page = await pc._get(url)
        info["btw"] = info["btw"] or btw_in(_text(page))
        info["emails"] = info["emails"] or emails_in(page)
        if info["btw"] and info["emails"]:
            break
    return info


async def _gather(jobs: dict, worker, workers: int = 10) -> dict:
    """Runs worker(pc, key, job) for every job, ten sites at a time; a failed one is left out."""
    out: dict = {}
    gate = asyncio.Semaphore(workers)
    # Windows reports a harmless error for every connection the far side closed first.
    loop = asyncio.get_running_loop()
    loop.set_exception_handler(lambda lp, ctx: None if isinstance(ctx.get("exception"), OSError)
                               else lp.default_exception_handler(ctx))
    async with Fetcher() as pc:
        async def one(key, job) -> None:
            async with gate:
                try:
                    out[key] = await worker(pc, key, job)
                except Exception as e:  # one odd site must not lose the whole batch
                    logger.warning(f"site read failed for {key}: {e}")
        await asyncio.gather(*(one(k, j) for k, j in jobs.items()))
    return out


def _load(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        # A damaged cache is set aside, not lost, and rebuilt from scratch.
        path.replace(path.with_suffix(".damaged.json"))
        print(f"  {path.name} was damaged; kept it as {path.with_suffix('.damaged.json').name} and started afresh")
        return {}


def _save(path: Path, data: dict) -> None:
    """Writes the whole file or nothing: a crash halfway leaves the old file in place."""
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(".part")
    part.write_text(json.dumps(data, indent=0, sort_keys=True), encoding="utf-8")
    os.replace(part, path)


def _fresh(entry, today: date, extras: bool = False, page: Path | None = None) -> bool:
    if not isinstance(entry, dict):  # the old cache held only the BTW number
        return False
    if "dead" in entry:
        return date.fromisoformat(entry["dead"]) > today - timedelta(days=RETRY_DEAD_DAYS)
    if date.fromisoformat(entry.get("at", "2000-01-01")) <= today - timedelta(days=RECHECK_DAYS):
        return False
    # Read before emails or --booking were collected, or its homepage was kept: read once more.
    return ("emails" in entry and (not extras or "sitemap_age" in entry)
            and (page is None or page.exists() and (not extras or _booking_page(page).exists())))


def site_info(domains: set[str], cache: Path | None = None, today: date | None = None,
              extras: bool = False, signs: dict[str, str] | None = None,
              urls: dict[str, str] | None = None) -> dict[str, dict]:
    """Domain -> {"btw": number or "", "gaps": [...], "emails": [...], "signs": {...}, "books": ...,
    "unread": ...}. Sites are cached and read again after RECHECK_DAYS.

    urls gives the full address of a domain, for a site that lives under a path.
    books (with extras): True or False for online booking, None when the homepage can't tell.
    unread: why the homepage could not be judged, "" when it could or when nobody asked.

    extras also reads online booking and sitemap age, which only some trades sell on.
    signs is {name: regex}: what each regex matched on the homepage comes back under "signs", or
    None when the homepage could not be read. Homepages are kept in pages/, so changing a regex
    reads no site again.
    """
    cache = cache or data_file("company-info.json")
    today = today or date.today()
    known = _load(cache)
    signs = signs or {}
    pages = {d: cache.parent / "pages" / f"{d}.html.gz" for d in domains if HOST.fullmatch(d)}
    look = bool(signs or extras)
    urls = urls or {}
    todo = sorted(d for d in pages if not _fresh(known.get(d), today, extras, pages[d] if look else None)
                  # It did not load, but the address the business gives was not tried then.
                  or "dead" in known[d] and urlparse(urls.get(d, "")).path.strip("/")
                  and known[d].get("url") != urls[d])
    if todo:
        print(f"  reading {len(todo)} websites...")
        read = lambda pc, domain, _: _site_info(  # noqa: E731
            pc, domain, today, extras, pages[domain] if look or pages[domain].exists() else None,
            urls.get(domain, ""))
        known.update(asyncio.run(_gather(dict.fromkeys(todo), read)))
        # Ten sites at once makes some time out; a site is only broken if a calm second try fails too.
        again = [d for d in todo if "dead" in known.get(d, {})]
        if again:
            known.update(asyncio.run(_gather(dict.fromkeys(again), read, workers=3)))
        dead = [d for d in todo if "dead" in known.get(d, {})]
        if len(todo) >= 10 and len(dead) >= 0.9 * len(todo):
            # Nearly nothing loaded: the connection is down, not the sites. Don't remember it.
            print(f"  {len(dead)} of {len(todo)} websites did not load: is the internet connection down?"
                  " They are not cached and will be read again next build.")
            for d in dead:
                known.pop(d, None)
        _save(cache, known)
    out = {}
    for d in domains:
        entry = known.get(d) if isinstance(known.get(d), dict) else {}
        gaps = ["site did not load"] if "dead" in entry else list(entry.get("gaps", []))
        # shortcut: signs are looked for on the homepage only, booking also behind its booking links.
        home = (gzip.decompress(pages[d].read_bytes()).decode("utf-8")
                if look and d in pages and entry and "dead" not in entry and pages[d].exists() else "")
        # What a thin page shows counts; what it lacks may only be missing until its JavaScript runs.
        unread = ("" if not (look and d) else "did not load" if "dead" in entry else "could not be read" if not home
                  else "needs a browser to show" if len(_text(home).split()) < THIN_PAGE else "")
        books = None
        if extras and home:
            behind = _booking_page(pages[d])
            books = (_takes_bookings(d, home, gzip.decompress(behind.read_bytes()).decode("utf-8")
                                     if behind.exists() else "") or (None if unread else False))
        if extras and "dead" not in entry:
            if books is False:
                gaps.append("no online booking")
            if (entry.get("sitemap_age") or 0) >= STALE_DAYS:
                gaps.append("site looks stale")
        out[d] = {"btw": entry.get("btw", ""), "gaps": gaps, "emails": entry.get("emails", []),
                  "books": books, "unread": unread,
                  "signs": {name: _seen(p, home) for name, p in signs.items()} if home or not signs else None}
    return out


_LEGAL_FORM = re.compile(r"(?i)\b(e?bvba|bv|nv|vof|cv|cvba|comm\.? ?v|gcv|srl|sprl|vzw)\b\.?")


# Country code -> the domain endings a business there uses; any other country: its own code and .com.
TLDS = {"": ("be", "nl"), "BE": ("be", "nl"), "NL": ("be", "nl"), "GB": ("co.uk", "com"),
        "US": ("com",), "AU": ("com.au", "com")}


def domain_guesses(name: str, country: str = "") -> list[str]:
    """ "Zorba San bv - Diepenbeek" -> zorba-san.be, zorba-san.nl, zorbasan.be, zorbasan.nl."""
    tlds = TLDS.get(country.upper(), (country.lower(), "com"))
    base = re.split(r"\s[-–|:•]\s|[|:(,]", name or "")[0]
    base = unicodedata.normalize("NFKD", _LEGAL_FORM.sub(" ", base)).encode("ascii", "ignore").decode()
    amp = " en " if tlds[0] in ("be", "nl") else " and "
    words = re.findall(r"[a-z0-9]+", base.lower().replace("&", amp))
    while words and words[-1] == amp.strip():  # "Sanitair & CV" loses its legal form, then its "&"
        words.pop()
    if len("".join(words)) < 5:
        return []
    return [f"{stem}.{tld}" for stem in sorted({"".join(words), "-".join(words)})
            for tld in tlds]


async def _hidden_site(pc: Fetcher, key: str, lead: tuple[str, str]) -> str:
    for domain in domain_guesses(*lead):
        _, home = await pc._resolve_site(domain)
        # The lead's own number must stand on the page as a number, not hide inside a longer one.
        numbers = re.findall(r"\+?\(?\d[\d\s./()-]{5,}\d", _text(home)) if home else []
        if any(phone_key(n) == key for n in numbers):
            return domain
    return ""


def hidden_sites(leads: dict[str, tuple[str, str]], cache: Path | None = None) -> dict[str, str]:
    """phone_key -> the business's own site, for leads (phone_key -> (name, country code))
    whose Maps profile links none.

    shortcut: only a domain spelled like the business name that shows the lead's own phone
    number on its homepage counts; a site under another name is missed. Search the web for
    the top leads if more must be caught.
    """
    cache = cache or data_file("hidden-sites.json")
    known = _load(cache)
    today = date.today()
    # A lead with no site found is checked again after RECHECK_DAYS: sites get made, and a
    # check made while offline must not stick. (Older caches stored "" without a date.)
    if "" in known.values():
        known = {k: ({"none": str(today)} if v == "" else v) for k, v in known.items()}
        _save(cache, known)  # dated once, so they do come up for a check after RECHECK_DAYS
    old = today - timedelta(days=RECHECK_DAYS)
    todo = {key: name for key, name in leads.items() if key and (
        key not in known or (isinstance(known[key], dict) and date.fromisoformat(known[key]["none"]) <= old))}
    if todo:
        print(f"  checking {len(todo)} leads for a website their Maps profile does not link...")
        found = asyncio.run(_gather(todo, _hidden_site))
        known.update({key: found.get(key) or {"none": str(today)} for key in todo if key in found})
        _save(cache, known)
    return {key: known[key] if isinstance(known.get(key), str) else "" for key in leads}


def company_columns(leads: list[dict], cache: Path | None = None, known: Path | None = None,
                    extras: bool = False, signs: dict[str, str] | None = None) -> None:
    """Adds btw, register, started, legal_form, owner, email, pitch and what its site shows to each lead.

    A lead needs "domain" (its own site, "" if none); "phone" lets a hand-recorded company match.
    """
    on_site = site_info({lead["domain"] for lead in leads if lead["domain"]}, cache, extras=extras,
                        signs=signs, urls={lead["domain"]: lead.get("website", "") for lead in leads})
    by_hand = _load(known or data_file("company-known.json"))
    for lead in leads:
        site = on_site.get(lead["domain"], {})
        hand = by_hand.get(phone_key(lead.get("phone", "")), {})
        signs_here = site.get("signs", {})
        # A Belgian number read from a French or British site is a coincidence of digits.
        on_page = site.get("btw", "") if lead.get("_country", "") in ("", "BE") else ""
        number = hand.get("btw") or on_page
        lead.update({
            "btw": f"BE{number[:4]}.{number[4:7]}.{number[7:]}" if number else "",
            "register": f"https://consult.cbso.nbb.be/consult-enterprise/{number}" if number else "",
            "started": hand.get("started", ""),
            "legal_form": hand.get("legal_form", ""),
            "owner": hand.get("owner", ""),
            "books_by_hand": hand.get("books_online", ""),
            "site_books": site.get("books"),
            "site_unread": site.get("unread", ""),
            "email": ", ".join(site.get("emails", [])),
            "pitch": hand.get("pitch", ""),
            "site_gaps": site.get("gaps", []),
            "site_signs": None if signs_here is None else [n for n, seen in signs_here.items() if seen],
            "signs_found": "; ".join(f"{n}: {seen}" for n, seen in (signs_here or {}).items() if seen),
        })


def _record(key: str, **facts: str) -> None:
    """Adds hand-found facts to a lead's entry, keeping what was recorded before."""
    data = _load(data_file("company-known.json"))
    data[key] = {**data.get(key, {}), **{k: v for k, v in facts.items() if v}}
    _save(data_file("company-known.json"), data)


def main() -> None:
    p = argparse.ArgumentParser(description="Record what was found by hand about a lead.")
    p.add_argument("phone", nargs="?", help="the lead's phone number, as in the list")
    p.add_argument("--number", default="", help="its Belgian enterprise (BTW) number")
    p.add_argument("--started", default="", help="start date, e.g. 2019-04-01")
    p.add_argument("--legal-form", default="", help="e.g. BV, eenmanszaak")
    p.add_argument("--owner", default="", help="the owner's name")
    p.add_argument("--books-online", default="", choices=("yes", "no"),
                   help="whether customers can book online, when you looked yourself")
    p.add_argument("--site", default="", help="its own website, when Maps links none")
    p.add_argument("--pitch", default="", help="the opening line for the call")
    p.add_argument("--pitches", type=Path, help='a JSON file {"<phone>": "<pitch line>", ...}')
    p.add_argument("--data", help="the data folder (default: data/ next to this file)")
    args = p.parse_args()
    use_data(args.data)
    if args.pitches:
        lines = json.loads(args.pitches.read_text(encoding="utf-8"))
        for phone, line in lines.items():
            if phone_key(phone) and line.strip():
                _record(phone_key(phone), pitch=line.strip())
        print(f"recorded {len(lines)} pitch lines")
        return
    key, number = phone_key(args.phone or ""), re.sub(r"\D", "", args.number)
    if not key:
        p.error("give the lead's phone number (at least 7 digits)")
    site = normalize_domain(args.site)
    if args.site and "." not in site:
        p.error("that is not a website address")
    if number and not valid_number(number.zfill(10)):
        p.error("that enterprise number fails its check digits")
    if not (number or args.site or args.pitch or args.started or args.legal_form or args.owner or args.books_online):
        p.error("nothing to record: give --number, --site, --pitch, --started, --legal-form, --owner"
                " or --books-online")
    _record(key, btw=number.zfill(10) if number else "", started=args.started,
            legal_form=args.legal_form, pitch=args.pitch.strip(), owner=args.owner.strip(),
            books_online=args.books_online)
    if args.site:
        data = _load(data_file("hidden-sites.json"))
        data[key] = site
        _save(data_file("hidden-sites.json"), data)
    print(f"recorded for {args.phone}")


if __name__ == "__main__":
    main()
