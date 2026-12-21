"""Company facts from public business registers: when a business started, its legal form, who runs it.

- France: the free government register (recherche-entreprises.api.gouv.fr), no key needed.
- United Kingdom: Companies House, with a free API key in COMPANIES_HOUSE_API_KEY.
- Belgium is covered elsewhere: company_info reads the enterprise number from the business's own site.

A register entry only counts when its postcode is the lead's and its name clearly is the lead's
name; anything less is left empty rather than guessed. Answers are cached per lead.
"""
from __future__ import annotations

import os
import re
import time
import unicodedata
from datetime import date, timedelta

import httpx

from company_info import RECHECK_DAYS, _load, _save, data_file

FR_API = "https://recherche-entreprises.api.gouv.fr/search"
UK_API = "https://api.company-information.service.gov.uk"

# French legal-form codes (nature juridique) as people say them; any other code is shown as is.
FR_FORMS = {"1000": "entrepreneur individuel", "5498": "EURL", "5499": "SARL", "5710": "SAS",
            "5720": "SASU", "5599": "SA", "5202": "SNC", "6540": "SCI", "9220": "association"}

# Legal forms and little words: they say nothing about which business it is.
_GENERIC = re.compile(r"(?i)^(ets|etablissements?|entreprise|societe|sarl|sas|sasu|eurl|sa|snc|ltd|"
                      r"limited|plc|llp|and|et|de|du|des|la|le|les|the|of|services?)$")


def _words(name: str) -> set[str]:
    plain = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    return {w for w in re.findall(r"[a-z0-9]+", plain) if len(w) > 1 and not _GENERIC.match(w)}


def same_name(lead: str, *register_names: str, category: str = "") -> bool:
    """True when every telling word of the lead's name is in a register name, or a register
    name's telling words are all in the lead's ("ZORBA" for "Zorba plomberie").

    Words of the lead's trade don't tell ("Plomberie" for a plumber, "Pharmacie" for a
    pharmacy): a name made only of them never matches.
    """
    trade = {w[:5] for w in _words(category)}

    def telling(name: str) -> set[str]:
        return {w for w in _words(name) if w[:5] not in trade}

    want = telling(lead)
    if not want:
        return False
    for name in register_names:
        have = telling(name)
        if want <= have or (have and have <= want and any(len(w) >= 4 for w in have)):
            return True
    return False


def _postcode(code: str) -> str:
    return re.sub(r"\s", "", code or "").upper()


def _fr(client: httpx.Client, name: str, postcode: str, category: str = "") -> dict:
    r = client.get(FR_API, params={"q": name, "code_postal": postcode, "per_page": 5,
                                   "etat_administratif": "A"})
    r.raise_for_status()
    for hit in r.json().get("results", []):
        places = [hit.get("siege") or {}] + (hit.get("matching_etablissements") or [])
        brands = [b for p in places for b in (p.get("liste_enseignes") or [])]
        if not any(_postcode(p.get("code_postal", "")) == _postcode(postcode) for p in places):
            continue
        if not same_name(name, hit.get("nom_complet") or "", hit.get("nom_raison_sociale") or "", *brands,
                         category=category):
            continue
        people = hit.get("dirigeants") or []
        boss = next((p for p in people if p.get("type_dirigeant") == "personne physique"), None)
        return {
            "number": hit.get("siren", ""),
            "started": hit.get("date_creation") or "",
            "legal_form": FR_FORMS.get(str(hit.get("nature_juridique")), str(hit.get("nature_juridique") or "")),
            "owner": " ".join(filter(None, [((boss or {}).get("prenoms") or "").split(" ")[0].title(),
                                            ((boss or {}).get("nom") or "").split(" (")[0].title()])),
            "register": f"https://annuaire-entreprises.data.gouv.fr/entreprise/{hit.get('siren', '')}",
        }
    return {}


def _uk(client: httpx.Client, name: str, postcode: str, key: str, category: str = "") -> dict:
    r = client.get(f"{UK_API}/search/companies", params={"q": name, "items_per_page": 5}, auth=(key, ""))
    r.raise_for_status()
    for hit in r.json().get("items", []):
        if hit.get("company_status") != "active":
            continue
        if _postcode((hit.get("address") or {}).get("postal_code", "")) != _postcode(postcode):
            continue
        if not same_name(name, hit.get("title") or "", category=category):
            continue
        number = hit.get("company_number", "")
        officers = client.get(f"{UK_API}/company/{number}/officers", auth=(key, ""))
        people = officers.json().get("items", []) if officers.status_code == 200 else []
        boss = next((p for p in people if not p.get("resigned_on")), {})
        # Companies House writes "SURNAME, First Middle".
        surname, _, first = (boss.get("name") or "").partition(", ")
        return {
            "number": number,
            "started": hit.get("date_of_creation", ""),
            "legal_form": (hit.get("company_type") or "").upper(),
            "owner": f"{first.split(' ')[0].title()} {surname.title()}".strip(),
            "register": f"https://find-and-update.company-information.service.gov.uk/company/{number}",
        }
    return {}


def register_facts(leads: list[dict]) -> dict[str, dict]:
    """phone_key -> {number, started, legal_form, owner, register}, for leads in France or
    (with a key) the United Kingdom. Each lead needs "key", "name", "country", "postcode" and
    "category". A lead the register didn't know is asked again after RECHECK_DAYS."""
    cache_file = data_file("registers.json")
    known = _load(cache_file)
    uk_key = os.environ.get("COMPANIES_HOUSE_API_KEY", "")
    old = str(date.today() - timedelta(days=RECHECK_DAYS))

    def due(key: str) -> bool:
        entry = known.get(key)
        return entry is None or (not entry.get("number") and entry.get("at", "") <= old)

    todo = [lead for lead in leads if lead["key"] and lead["postcode"] and due(lead["key"])
            and (lead["country"] == "FR" or (lead["country"] == "GB" and uk_key))]
    if todo:
        print(f"  looking up {len(todo)} leads in company registers...")
        with httpx.Client(timeout=20, headers={"User-Agent": "website-leads"}) as client:
            for lead in todo:
                try:
                    if lead["country"] == "FR":
                        found = _fr(client, lead["name"], lead["postcode"], lead.get("category", ""))
                        time.sleep(0.2)  # the French register allows 7 requests a second
                    else:
                        found = _uk(client, lead["name"], lead["postcode"], uk_key, lead.get("category", ""))
                        time.sleep(0.6)  # Companies House allows 600 requests per 5 minutes
                    known[lead["key"]] = found or {"at": str(date.today())}
                except Exception as e:  # one odd answer must not lose the batch; asked again next build
                    print(f"  register lookup failed for {lead['name']}: {e}")
        _save(cache_file, known)
    return {lead["key"]: known[lead["key"]] for lead in leads
            if (known.get(lead["key"]) or {}).get("number")}
