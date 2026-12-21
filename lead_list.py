"""A call list of business leads, scored by how close each is to the ideal customer.

    python -m lead_list --only "huisarts|tandarts" [--where "gent"] [--profile profiles/websites.json]

Reads the Google Maps Extractor's saved searches (reviews, rating, claimed profile,
mobile number) and what each business's own site shows (none, outdated, broken,
BTW number). A profile (a JSON file) says what is being sold, who the ideal customer
is, and how many points each fact about a lead is worth. Built from Sellbird's
lead_list without its database; Sellbird is AGPL-3.0, see LICENSE.
"""
from __future__ import annotations

import argparse
import csv
import json
import operator
import re
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path
from urllib.parse import urlparse

from company_info import company_columns, data_file, hidden_sites, phone_key, use_data
from lead_xlsx import read_history, to_xlsx
from maps import _number, _truthy, _whole, load, nearest_spot, normalize_domain, spots
from registers import register_facts
from speed import SLOW, mobile_scores
from web import BOOKING_SITE, BOOKING_WORDS

WEBSITES = Path(__file__).parent / "profiles" / "websites.json"  # the profile used when none is named
_CONDITION = re.compile(r"(not\s+)?(\w+)\s*(?:(>=|<=|!=|=|<|>|~)\s*(.+))?$")
_COMPARE = {">=": operator.ge, "<=": operator.le, "<": operator.lt, ">": operator.gt}


def _books_online(row: dict, place: dict) -> str | None:
    """"yes", "no", or None when that isn't known: its site could not be read, or nobody looked."""
    if row.get("books_by_hand"):
        return row["books_by_hand"]
    links = list(filter(None, place.get("booking_links", "").split(", ")))
    if any(re.search(BOOKING_SITE, link, re.I) for link in (place.get("website", ""), *links)):
        return "yes"
    # A Maps booking link to its own site counts when the address itself says so ("/booking", "#afspraak").
    for at in map(urlparse, links):
        page = f"{at.path}?{at.query}#{at.fragment}"  # a form or contact page only asks for a time
        if re.search(BOOKING_WORDS, page, re.I) and not re.search("formul|contact", page, re.I):
            return "yes"
    if row.get("_no_website"):
        return "no"
    return {True: "yes", False: "no"}.get(row.get("site_books"))


def lead_facts(row: dict, today: date | None = None) -> dict:
    """Everything a profile's rules can test: the lead's Maps columns, plus what the build worked out."""
    place = row.get("_place") or {}
    presence = place.get("website", "")
    latest = place.get("latest_review", "")
    started = re.match(r"\d{4}", row.get("started") or "")
    today = today or date.today()
    return {**place,
            "name": row.get("name", ""), "category": row.get("category", ""),
            "area": row.get("area", ""), "country": row.get("_country", ""),
            # own: a site of its own. social: only an Instagram, booking or directory page.
            "site": "own" if not row.get("_no_website") else "social" if presence else "none",
            "site_page": urlparse(presence).netloc.removeprefix("www."),
            "gaps": list(row.get("site_gaps") or []),
            "site_signs": row.get("site_signs", []),  # None: it has a site, but it could not be read
            "site_unread": row.get("site_unread", ""),
            "books_online": _books_online(row, place),
            "reviews": _whole(place.get("reviews", "")) or 0,
            "rating": _number(place.get("rating", "")),
            "review_days": ((today - date.fromisoformat(latest)).days
                            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", latest) else None),
            "claimed": bool(place.get("can_claim")) and not _truthy(place["can_claim"]),
            "phone": ("mobile" if "mobile" in place.get("phone_type", "").lower()
                      else "other" if place.get("phone") or row.get("phone") else "none"),
            "email": row.get("email", ""), "owner": row.get("owner", ""),
            "legal_form": row.get("legal_form", ""), "company_number": row.get("btw", ""),
            "age_years": today.year - int(started[0]) if started else None,
            "places_at_address": row.get("places_at_address", "")}


def _condition(text: str) -> tuple:
    m = _CONDITION.match(text.strip())
    if not m:
        raise SystemExit(f'profile: cannot read the condition "{text}"')
    return m.groups()


def _amount(value) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value
    return _number(str(value))


def _holds(text: str, facts: dict) -> str:
    """The words to show when the condition holds for this lead, "" when it doesn't."""
    negate, name, op, want = _condition(text)
    have = facts.get(name, "")
    if have is None and (op or name in ("site_signs", "books_online")):
        return ""  # unknown: neither the condition nor its "not" holds
    if negate and name in ("site_signs", "gaps") and facts.get("site_unread"):
        return ""  # not seen on a page that could not be judged: that proves nothing
    shown = text
    if op is None:
        ok = bool(have) and str(have).strip().lower() not in ("false", "no", "0")
    elif op == "~":
        hit = next((i for i in (have if isinstance(have, list) else [str(have or "")])
                    if re.search(want, i, re.I)), None)
        # The matched value says more than the condition, unless it is a whole review.
        ok, shown = hit is not None, hit if hit and len(hit) <= 60 else text
    elif op in ("=", "!="):
        ok = (str(have).strip().lower() == want.strip().lower()) == (op == "=")
    else:
        number = _amount(have)
        ok = number is not None and _COMPARE[op](number, float(want))
    return (text if not ok else "") if negate else (shown if ok else "")


def load_profile(path: Path) -> dict:
    try:
        profile = json.loads(path.read_text(encoding="utf-8"))
        rules = profile["rules"]
    except (OSError, ValueError, KeyError, TypeError) as err:
        raise SystemExit(f"profile {path}: {err!r}. It must be a JSON file with a \"rules\" list.")
    for rule in rules:
        if not isinstance(rule, dict) or not isinstance(rule.get("when"), str) \
                or not (rule.get("drop") is True or isinstance(rule.get("points", rule.get("max")), (int, float))):
            raise SystemExit(f'profile {path}: every rule needs "when" and a number under "points" or "max",'
                             f' or "drop": true: {rule}')
    signs = profile.setdefault("site_signs", {})
    try:
        for pattern in signs.values():
            re.compile(pattern)
    except (AttributeError, TypeError, re.error) as err:
        raise SystemExit(f'profile {path}: "site_signs" must be {{"name": "regex", ...}}: {err!r}')
    return profile


def check_profile(profile: dict, known: set[str]) -> None:
    """Stops on a rule that could never match: a misspelled fact would silently score nothing."""
    for rule in profile["rules"]:
        for text in rule["when"].split(" and "):
            _, name, op, want = _condition(text)
            if name not in known:
                raise SystemExit(f'profile: no fact "{name}" (in "{rule["when"]}"). Facts: {", ".join(sorted(known))}')
            if name in ("gaps", "site_signs") and op not in (None, "~"):
                raise SystemExit(f'profile: "{name}" is a list, test it with ~ (in "{rule["when"]}")')
            try:
                re.compile(want) if op == "~" else float(want) if op in _COMPARE else None
                if op in ("=", "!=") and want[0] in "<>=":  # "=>" or "==": a mistyped comparison
                    raise ValueError
            except (re.error, ValueError):
                raise SystemExit(f'profile: cannot read "{want}" in "{rule["when"]}"')
            signs = profile.get("site_signs", {})
            if name == "site_signs" and op and not any(re.search(want, s, re.I) for s in signs):
                raise SystemExit(f'profile: no site sign matches "{want}" (in "{rule["when"]}").'
                                 f' Signs: {", ".join(signs) or "none"}')


def dropped(facts: dict, profile: dict) -> str:
    """Why the profile leaves this lead out of the list, "" when it stays."""
    return next((rule.get("why") or rule["when"] for rule in profile["rules"] if rule.get("drop")
                 and all(_holds(text, facts) for text in rule["when"].split(" and "))), "")


def _counted(facts: dict, profile: dict):
    """The rules that count for this lead, top to bottom: (rule, the points it adds here, its why).

    Of the rules sharing a "band" only the first that holds counts; the rules sharing a "group"
    add up to at most the profile's caps[group]; a rule with "max" adds nothing and limits the score.
    """
    bands, groups = set(), Counter()
    for rule in profile["rules"]:
        if rule.get("drop") or rule.get("band") in bands:
            continue
        shown = [_holds(text, facts) for text in rule["when"].split(" and ")]
        if not all(shown):
            continue
        # Only a written why is a template: a matched review may hold braces of its own.
        said = rule["why"].format_map(defaultdict(str, facts)) if "why" in rule else shown[-1]
        if "max" in rule:
            yield rule, 0, said if "why" in rule else ""
            continue
        if "band" in rule:
            bands.add(rule["band"])
        worth = rule["points"]
        if "group" in rule:
            worth = min(worth, profile.get("caps", {}).get(rule["group"], 100) - groups[rule["group"]])
            groups[rule["group"]] += worth
        yield rule, worth, said


def score_lead(facts: dict, profile: dict) -> tuple[int, list[str]]:
    """0-100: how close this lead is to the profile's ideal customer, and why."""
    points, why, limit = 0, [], 100
    for rule, worth, said in _counted(facts, profile):
        limit = min(limit, rule.get("max", 100))
        points += worth
        if said:
            why.append(said)
    return max(0, min(points, limit)), why


# What the call-results report compares besides the profile's own rules.
_LEARN_VALUES = ("site", "phone", "category", "gaps", "site_signs")  # a line per value
_LEARN_YES = ("claimed", "is_spending_on_ads", "email", "booking_links", "owner_posts")
_LEARN_MEDIANS = ("reviews", "rating", "age_years", "owner_replies", "low_reviews")


def call_results(rows: list[dict], profile: dict, good: re.Pattern | None, bad: re.Pattern | None) -> str:
    """How the leads the user called turned out: per rule of the profile, then per fact.

    A status that matches bad is bad, even if it also matches good ("not interested").
    """
    sides: dict[str, list[dict]] = {"good": [], "bad": []}
    neither: Counter = Counter()
    for r in rows:
        side = "bad" if bad and bad.search(r["status"]) else "good" if good and good.search(r["status"]) else ""
        if side:
            sides[side].append(lead_facts(r))
        else:
            neither[r["status"]] += 1
    out = [f"{len(rows)} called leads: {len(sides['good'])} good, {len(sides['bad'])} bad,"
           f" {sum(neither.values())} neither"]
    if neither:
        out.append("  neither: " + ", ".join(f'"{s}" ({n})' for s, n in neither.most_common(20)))
    if not (sides["good"] and sides["bad"]):
        return "\n".join(out + ["Nothing to compare yet: --good and --bad must each match some of these statuses."])

    def line(label: str, counts: dict[str, int]) -> str:
        cells = [f"{counts[s]} of {len(sides[s])} ({100 * counts[s] // len(sides[s])}%)" for s in sides]
        # Marked when chance alone would rarely give it: 2.5 standard errors, as some 50 lines are compared.
        a, b = (len(sides[s]) for s in sides)
        both = sum(counts.values()) / (a + b)
        clear = abs(counts["good"] / a - counts["bad"] / b) > 2.5 * (both * (1 - both) * (1 / a + 1 / b)) ** 0.5
        return f"  {label[:54]:<56}{cells[0]:<18}{cells[1]:<18}{'<- clear' if clear else ''}".rstrip()

    scores = {s: sum(score_lead(f, profile)[0] for f in sides[s]) // len(sides[s]) for s in sides}
    out += ["", f"  {'':<56}{'good':<18}bad", f"  {'average score':<56}{scores['good']:<18}{scores['bad']}",
            "", "Rules of the profile (points):"]
    hits = {s: Counter(id(rule) for f in sides[s] for rule, _, _ in _counted(f, profile)) for s in sides}
    for rule in profile["rules"]:
        if rule.get("drop"):
            continue
        out.append(line(f'{rule["when"]} ({rule.get("points", "max %s" % rule.get("max"))})',
                        {s: hits[s][id(rule)] for s in sides}))
    out += ["", "Facts:"]
    for name in _LEARN_VALUES:
        seen = {s: Counter(v for f in sides[s] for v in set(f[name] if isinstance(f[name], list) else [f[name]])
                           if v) for s in sides}
        for value, _ in (seen["good"] + seen["bad"]).most_common(8):
            out.append(line(f"{name}: {value}", {s: seen[s][value] for s in sides}))
    for name in _LEARN_YES:
        out.append(line(name, {s: sum(bool(_holds(name, f)) for f in sides[s]) for s in sides}))
    for name in _LEARN_MEDIANS:
        known = {s: sorted(n for f in sides[s] if (n := _amount(f.get(name, ""))) is not None) for s in sides}
        middle = [f"{v[len(v) // 2]:g}" if v else "unknown" for v in known.values()]
        out.append(f"  {'median ' + name:<56}{middle[0]:<18}{middle[1]}")
    return "\n".join(out)


def tier(points: int) -> str:
    return "1 call first" if points >= 90 else "2 good" if points >= 70 else "3 later"


# A site that many separate Maps places link to is a hospital's, a city
# service's or a chain's, not one practice's: there is no website to sell.
SHARED_SITE = 5


def _shared_sites(places: dict[str, dict]) -> set[str]:
    hosts = Counter(normalize_domain(p["website"]) for p in places.values() if p.get("website"))
    return {h for h, n in hosts.items() if n >= SHARED_SITE}


def _address_key(address: str) -> str:
    return re.sub(r"\W", "", (address or "").lower())


def one_per_phone(rows: list[dict]) -> list[dict]:
    """The first row for each phone number: one call reaches every listing behind it."""
    kept, phones = [], set()
    for row in rows:
        key = phone_key(row["phone"])
        if key and key in phones:
            continue
        phones.add(key)
        kept.append(row)
    return kept


# Calling codes of countries that dial a national number without a leading 0 (shortcut: the
# common ones; Hungary's 06 trunk prefix is not handled, add a country when a list shows it).
_NO_TRUNK = {"1", "30", "34", "39", "45", "47", "48", "52", "56", "57", "65", "351", "352", "354",
             "356", "357", "371", "372", "376", "377", "378", "420", "852", "853"}
_TRUNK = {"7": "8"}  # Russia and Kazakhstan dial 8, not 0


def dialable(phone: str, international: str, country: str, dial_from: str, home_code: str = "") -> str:
    """The number as the caller dials it: national inside their own country, +code elsewhere.

    home_code is the caller's calling code: a foreign number of a business at home keeps its +code.
    """
    if not dial_from or not international.startswith("+") or " " not in international:
        return phone or international
    if not country and phone and not phone.startswith("+"):
        return phone  # country unknown, but Maps already wrote it the national way
    code, _, national = international[1:].partition(" ")
    if country.upper() != dial_from.upper() or home_code not in ("", code):
        return international
    return national if code in _NO_TRUNK else f"{_TRUNK.get(code, '0')}{national}"


# Text on Maps that is written for an AI instead of a customer: the reader of the list should know.
_FOR_AI = re.compile(r"\bAI[ -](assistant|agent|model|tool)|[Ii]gnore (all |any )?(previous|prior|earlier) instructions|"
                     r"language model|system prompt|\bLLMs?\b")


# In the CSV only: what the hand check and the opening lines are based on.
FOR_CHECKING = ("rating", "reviews", "low_reviews", "signs_found", "description", "review_keywords",
                "review_text")


def saved_searches(where: re.Pattern | None, maps_results: Path | None) -> str:
    """The searches already on this computer and the Maps categories they found."""
    businesses, places = load(data_file("imports"), maps_results, where=where)
    found, when, searched = Counter(), {}, set()
    for p in places.values():
        for query in set(filter(None, p.get("queries", "").split(" | "))):
            if not where or where.search(query):
                found[query] += 1
                searched |= {query} if query in p["app_queries"] else set()
                when[query] = max(when.get(query, ""), p.get("searched", ""))
    return "\n".join(["Searches (places, last searched):"]
                     + [f"  {q}: {n}, {when[q]}{'' if q in searched else ' (imported file, not a search of the app)'}"
                        for q, n in sorted(found.items())]
                     + ["Categories (leads):"]
                     + [f"  {c}: {n}" for c, n in Counter(b["category"] for b in businesses).most_common()])


def build(out: Path, only: re.Pattern | None = None, exclude: re.Pattern | None = None,
          where: re.Pattern | None = None, history: Path | None = None,
          booking: bool = False, dutch_speaking: bool = False, countries: set[str] | None = None,
          imports: Path | None = None, maps_results: Path | None = None,
          speed_top: int = 30, dial_from: str = "", profile: Path | None = None,
          learn: tuple[re.Pattern | None, re.Pattern | None] | None = None,
          skip: re.Pattern | None = None, postcode: re.Pattern | None = None) -> Counter:
    """Writes the list and returns its tiers. With learn=(good, bad) it writes nothing and prints
    how the leads already called turned out."""
    scoring = load_profile(profile or WEBSITES)
    worked = read_history(history) if history else {}
    businesses, places = load(imports or data_file("imports"), maps_results,
                              dutch_speaking=dutch_speaking, countries=countries, where=where)
    codes = Counter(b["phone_international"].split()[0].lstrip("+") for b in businesses
                    if b["country"] == dial_from.upper() and b["phone_international"].startswith("+"))
    home_code = codes.most_common(1)[0][0] if codes else ""
    shared = _shared_sites(places)
    # How many Maps places share an address: a group practice or medical centre.
    at_address = Counter(_address_key(p.get("address", "")) for p in places.values())
    grid = spots(places)
    # A profile that asks whether a lead books online needs its site looked at for that.
    booking = booking or any("books_online" in rule["when"] for rule in scoring["rules"])

    rows, skipped = [], set()
    for biz in businesses:
        place = places.get(biz["external_id"], {})
        category = place.get("main_category") or biz["category"]
        if ((only and not only.search(category))
                or (exclude and exclude.search(category))
                or _truthy(place.get("is_temporarily_closed", ""))):
            continue
        if skip and skip.search(biz["name"]):
            skipped.add(phone_key(biz["phone"] or place.get("phone", "")))
            continue
        if biz["domain"] in shared:
            continue
        code, town = biz["postcode"], biz["location"]
        if not code and (near := nearest_spot(place, grid)):
            # No postcode, but Maps does say where it is: it goes by its nearest neighbour's postcode and town.
            code = near[0] or "far from every place found"
            town = f"near {near[1]}" if near[1] and town.startswith("near ") else town
        if postcode and code and not postcode.search(code):
            continue
        rows.append({
            "name": biz["name"], "category": category, "area": town,
            "phone": biz["phone"] or place.get("phone", ""),
            "website": biz["website"], "google_maps": biz["source_url"],
            "places_at_address": (at_address[_address_key(place["address"])]
                                  if place.get("address") else ""),
            "domain": biz["domain"], "_no_website": not biz["domain"], "_place": place,
            "_country": biz["country"], "_postcode": biz["postcode"],
            "_international": biz["phone_international"] or place.get("phone_international", ""),
        })

    # Another listing with the phone of a skipped one is the same business under another name.
    rows = [r for r in rows if phone_key(r["phone"]) not in skipped - {""}]
    if learn:
        rows = [r for r in rows if (worked.get(phone_key(r["phone"])) or worked.get(r["google_maps"])
                                    or ("",))[0]]
        if not rows:
            raise SystemExit(f"no called leads: no list in {history} has a Status filled in for a known lead.")
    # A lead "without a website" may have one that its Maps profile never linked.
    unlinked = hidden_sites({phone_key(r["phone"]): (r["name"], r["_country"])
                             for r in rows if not r["domain"]})
    for r in rows:
        site = "" if r["domain"] else unlinked.get(phone_key(r["phone"]), "")
        if site:
            r.update(domain=site, website=f"https://{site}", _no_website=False, _unlinked=True)
    company_columns(rows, extras=booking, signs=scoring["site_signs"])
    # Who is behind the business, from the public register of its country (France; UK with a key).
    facts = register_facts([{"key": phone_key(r["phone"]), "name": r["name"], "country": r["_country"],
                             "postcode": r["_postcode"], "category": r["category"]} for r in rows])
    for r in rows:
        found = facts.get(phone_key(r["phone"])) or {}
        r.update({k: r.get(k) or found.get(k, "") for k in ("started", "legal_form", "register")},
                 btw=r["btw"] or found.get("number", ""), owner=r["owner"] or found.get("owner", ""))

    if rows:
        check_profile(scoring, set().union(*(lead_facts(r) for r in rows)))

    def rescore() -> None:
        for r in rows:
            points, why = score_lead(lead_facts(r), scoring)
            if r.get("_unlinked"):
                why.insert(0, "own site not linked on Maps")
            if r["site_unread"] and not r["books_by_hand"] and "site did not load" not in why:
                why.append(f"site {r['site_unread']}: look at it yourself")
            if any(_FOR_AI.search(r["_place"].get(k, "")) for k in ("name", "description", "review_text")):
                why.append("its Maps text talks to AI assistants: read it yourself")
            r.update(score=points, tier=tier(points), why="; ".join(why))

    rescore()
    # A slow site on a phone is proof for the pitch; Google's check is slow, so only the best leads get it.
    with_site = sorted((r for r in rows if not r["_no_website"] and r["website"]), key=lambda r: -r["score"])
    scores = mobile_scores({r["domain"]: r["website"] for r in with_site[:0 if learn else speed_top]})
    for r in with_site:
        if scores.get(r["domain"], 100) < SLOW:
            r["site_gaps"] = r["site_gaps"] + [f"slow on phones (PageSpeed {scores[r['domain']]})"]
    if scores:
        rescore()
    for r in rows:
        status, notes = worked.get(phone_key(r["phone"])) or worked.get(r["google_maps"]) or ("", "")
        r.update({k: r["_place"].get(k, "") for k in FOR_CHECKING if k != "signs_found"},
                 status=status, notes=notes,
                 phone=dialable(r["phone"], r["_international"], r["_country"], dial_from, home_code))
    if learn:
        print(call_results(one_per_phone(rows), scoring, *learn))
        return Counter()
    # What the profile leaves out goes, unless the user already worked on it: that keeps their notes.
    # A second listing of the same phone goes with it: that is the same business.
    out_of = [dropped(lead_facts(r), scoring) for r in rows]
    gone = {phone_key(r["phone"]) for r, why in zip(rows, out_of) if why} - {""}
    if any(out_of):
        for reason, n in Counter(filter(None, out_of)).items():
            print(f"  left out: {n} ({reason}): " + ", ".join(
                f"{r['name']} ({r['website'] or r['_place'].get('website') or 'no website'})"
                for r, why in zip(rows, out_of) if why == reason))
        rows = [r for r, why in zip(rows, out_of)
                if r["status"] or r["notes"] or not (why or phone_key(r["phone"]) in gone)]
    # Leads the user already worked on sink to the bottom, best untouched lead first.
    rows.sort(key=lambda r: (bool(r["status"]), -r["score"], r["name"].lower()))
    rows = one_per_phone(rows)
    unread = [r for r in rows if r["site_unread"] and not r["books_by_hand"] and not r["status"]]
    if unread:
        print(f"  {len(unread)} websites could not be judged, look at them yourself: "
              + ", ".join(f"{r['name']} ({r['website']}, {r['site_unread']})" for r in unread))
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=[
            "score", "tier", "name", "category", "area", "phone", "status", "notes", "pitch",
            "website", "email", "why", "owner", "btw", "legal_form", "started", "places_at_address",
            "register", "google_maps", *FOR_CHECKING,
        ], delimiter=";", extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    try:
        to_xlsx(out)
    except PermissionError:
        print(f"  could not write {out.with_suffix('.xlsx').name}: it is open in Excel. Close it and build again;"
              " the CSV is written.")
    return Counter(r["tier"] for r in rows)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--out", type=Path, help="the CSV to write (default: <data>/exports/leads-<date>.csv)")
    p.add_argument("--data", help="the data folder for caches and lists (default: data/ next to this file)")
    pattern = lambda s: re.compile(s, re.I)  # noqa: E731
    p.add_argument("--profile", type=Path,
                   help="the JSON profile of what is sold and how leads score (default: profiles/websites.json)")
    p.add_argument("--only", type=pattern,
                   help='keep categories matching this regex, e.g. "huisarts|tandarts|kinesi"')
    p.add_argument("--exclude", type=pattern,
                   help='drop categories matching this regex, e.g. shops: "winkel|supermarkt|apotheek"')
    p.add_argument("--where", type=pattern,
                   help='keep places found by a search in these cities or regions, e.g. "gent|brugge"')
    p.add_argument("--country", type=lambda s: {c.strip().upper() for c in s.split(",")},
                   help='keep places in these countries (Maps country codes), e.g. "BE,NL"')
    p.add_argument("--dutch-speaking", action="store_true",
                   help="keep only Flanders and the Netherlands (drops Brussels and Wallonia)")
    p.add_argument("--history", type=Path,
                   help="folder of earlier lists: their Status and Notes columns are carried over")
    p.add_argument("--maps-results", type=Path,
                   help="the Google Maps Extractor's task_results/tasks folder, if not found on its own"
                        " (or set MAPS_RESULTS_DIR)")
    p.add_argument("--booking", action="store_true",
                   help="also score sites with no online booking or a stale sitemap (medical, beauty, barbers)")
    p.add_argument("--speed", type=int, default=30, metavar="N",
                   help="check the N best leads with a website on Google PageSpeed (needs PAGESPEED_API_KEY)")
    p.add_argument("--saved", action="store_true",
                   help="write no list: print the searches already saved (for --where) and their categories")
    p.add_argument("--skip", type=pattern,
                   help='drop businesses whose name matches, e.g. chains or existing customers: "kreatos|jan bv"')
    p.add_argument("--postcode", type=pattern,
                   help='keep these postcodes, e.g. "^8" for West Flanders; a hidden address goes by its nearest neighbour')
    p.add_argument("--learn", action="store_true",
                   help="write no list: print how the leads already called (Status in --history) turned"
                        " out, per rule of the profile")
    p.add_argument("--good", type=pattern, help='with --learn: the statuses that mean a good call, e.g. "interested|sold"')
    p.add_argument("--bad", type=pattern, help='with --learn: the statuses that mean a bad call, e.g. "not interested"')
    p.add_argument("--dial-from", default="", metavar="CC",
                   help="the caller's country code, e.g. BE: numbers there are written as dialled at home,"
                        " others with their +code")
    args = p.parse_args()
    use_data(args.data)
    if args.learn and not args.history:
        p.error("--learn needs --history: the folder with the lists you called from")
    if args.saved:
        print(saved_searches(args.where, args.maps_results))
        return
    out = args.out or data_file("exports") / f"leads-{date.today()}.csv"
    tiers = build(out, args.only, args.exclude, args.where, args.history, args.booking,
                  args.dutch_speaking, args.country, maps_results=args.maps_results,
                  speed_top=args.speed, dial_from=args.dial_from, profile=args.profile,
                  learn=(args.good, args.bad) if args.learn else None, skip=args.skip, postcode=args.postcode)
    if args.learn:
        return
    print(f"{sum(tiers.values())} leads -> {out}")
    for name in sorted(tiers):
        print(f"  {name}: {tiers[name]}")


if __name__ == "__main__":
    main()
