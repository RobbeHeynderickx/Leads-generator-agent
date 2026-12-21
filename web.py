"""Reading a business's public website, the way Sellbird's profile collector reads it.

Copied from Sellbird's collectors/profile.py: the same browser identity, timeouts,
bot-challenge detection and http/https/www fallbacks. Sellbird is AGPL-3.0; see LICENSE.
"""
from __future__ import annotations

import asyncio
import logging
import re
from urllib.parse import urlparse

import httpx

from public_http import public_http_client

logger = logging.getLogger("leads.web")

# One identity for every run: picked at random, a site that refuses one of them was dead on some days only.
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36")

TIMEOUT = httpx.Timeout(connect=8.0, read=12.0, write=8.0, pool=8.0)
MAX_PAGE = 5_000_000  # bytes read of one page, unpacked; the largest real homepages are about 1 MB
MAX_SECONDS = 40  # for one page, however slowly it trickles in

# Booking systems: a page on one, or a link to one, means the business takes bookings online.
# shortcut: a fixed list, add a system when a lead turns out to use it.
BOOKING_TOOLS = (r"salonkee|treatwell|mytreatwell|planity|booksy|fresha|setmore|calendly|zenchef|thefork|"
                 r"resengo|doctoranytime|doctena|doctolib|rosa|qinobi|salonized|optios|crossuite|progenda|"
                 r"simplybook|groomerplanet|posworld|phorest|timify|reservio|supersaas|acuityscheduling|"
                 r"onlineafspraken|trafft")
BOOKING_SITE = (rf"(^|[/.])(({BOOKING_TOOLS})\.(com|net|be|nl|fr|eu|co|io|app|care|me|uk|it|de)"
                r"|ibeauty\.be|vev\.co|cal\.com)\b")
# What a link to a booking page says, in its address or its words.
BOOKING_WORDS = r"(?<!face)book|boek|afspra|reserv|appoint|rendez"

# In the HTML of a page: a system it loads or links to.
BOOKING_SYSTEMS = (BOOKING_SITE, r"\bbookly|ameliabooking|/book-online|\.as\.me\b",
                   r"calendly\.com|acuityscheduling|schedulicity|squareup\.com/appointments|setmore",
                   r"housecallpro|getjobber\.com|servicetitan",
                   r"salonkee|treatwell|planity|booksy|fresha\.com|salonized|optios\.net|crossuite",
                   r"progenda|doctoranytime|doctena|doctolib|qinobi|rosa\.be|simplybook|appointlet")
# In what a visitor of the homepage reads. "Boek nu" alone is not here: it often leads to a request form.
BOOKING_TEXT = (r"online[ -](een )?(afspra|agenda|(in)?boek|reserver)|(boek|reserveer)( nu)? online|\bbook online",
                r"(afspraak|afspraken)( maken| boeken)? online|rendez-vous en ligne|book (your |an )?appointment online")
# In the address of a page of its own.
BOOKING_PATH = r"/(booking|book|boek-|boekuw|reserveer|reserveren|online-?(agenda|afspra|boek|reserv))"


def _strip_code(html: str) -> str:
    """Remove script/style/comments BEFORE any text regex.

    Skipping this is how you end up with contacts named 'return value instan'
    whose title is CEO — minified JS read as prose.
    """
    html = re.sub(r"(?is)<script\b.*?</script>", " ", html)
    html = re.sub(r"(?is)<style\b.*?</style>", " ", html)
    html = re.sub(r"(?s)<!--.*?-->", " ", html)
    return html


# Signals that a response is a block / bot-challenge rather than real content.
# Strong markers only ever appear on a challenge page. Weak ones ("captcha")
# also appear on real pages that load reCAPTCHA for a contact form, so they
# count only in the visible text of a short page.
_BLOCK_MARKERS = (
    "unusual traffic",
    "detected unusual activity",
    "/sorry/index",
    "/.well-known/sgcaptcha",       # SiteGround's bot challenge (served as a 202)
    "cf-chl-", "cf_chl_opt",        # Cloudflare's interstitial
    "px-captcha",                   # PerimeterX / HUMAN
    "_incapsula_resource", "incapsula incident id",
    "sucuri website firewall",
)
_BLOCK_TITLES = (
    "just a moment", "attention required", "access denied",
    "access to this page has been denied", "are you a robot", "security check",
    "verify you are human", "human verification", "bot verification",
    "ddos protection", "ddos-guard", "one more step",
)
_WEAK_BLOCK_MARKERS = (
    "captcha", "are you a robot", "verify you are human", "access denied",
    "enable javascript and cookies to continue",
)



def looks_like_challenge(text: str, status: int = 200) -> bool:
    """A bot challenge or block page — not a real page that happens to load
    reCAPTCHA for its contact form (reading that as "blocked" would lose the
    whole site). Ordinary words ("access denied", "protected
    by reCAPTCHA") only count on a short page served as an error or 202."""
    if not text:
        return False
    head = text[:6000]
    low = head.lower()
    if any(marker in low for marker in _BLOCK_MARKERS):
        return True
    title = re.search(r"(?is)<title[^>]*>(.*?)</title>", head)
    if title and any(t in title.group(1).strip().lower() for t in _BLOCK_TITLES):
        return True
    if status in (202, 403, 429, 503) and len(text) < 15000:
        visible = re.sub(r"(?s)<[^>]+>", " ", _strip_code(text)).lower()
        return any(marker in visible for marker in _WEAK_BLOCK_MARKERS)
    return False


class Fetcher:
    """Fetches a business's public pages, with the same headers and fallbacks for every site."""

    def __init__(self):
        self._client: httpx.AsyncClient | None = None
        # Hosts that answered with a bot challenge (SiteGround's 202,
        # Cloudflare's "Just a moment...") rather than a page.
        self.challenged: set[str] = set()
        # Hosts that said no to this reader (401, 403, 429): not proof that the site is broken.
        self.refused: set[str] = set()

    async def __aenter__(self):
        self._client = public_http_client(
            timeout=TIMEOUT,
            headers={"User-Agent": USER_AGENT,
                     "Accept": "text/html,application/xhtml+xml,*/*;q=0.8"},
        )
        return self

    async def __aexit__(self, *exc):
        if self._client:
            await self._client.aclose()

    async def _get(self, url: str) -> str:
        body = bytearray()
        try:
            async with asyncio.timeout(MAX_SECONDS), self._client.stream("GET", url) as resp:
                async for chunk in resp.aiter_bytes():
                    body += chunk
                    if len(body) >= MAX_PAGE:
                        break
        except (httpx.HTTPError, httpx.InvalidURL, ValueError, TimeoutError) as e:  # InvalidURL: a malformed redirect
            logger.debug(f"fetch failed {url}: {e}")
            return ""
        ctype = resp.headers.get("content-type", "")
        text = httpx.Response(200, headers={"content-type": ctype}, content=bytes(body[:MAX_PAGE])).text
        host = urlparse(url).netloc.lower().removeprefix("www.")
        if resp.status_code in (200, 202, 403, 429, 503) and looks_like_challenge(text, resp.status_code):
            self.challenged.add(host)
            return ""
        if resp.status_code in (401, 403, 429):
            self.refused.add(host)
        if resp.status_code != 200:
            return ""
        if "html" not in ctype and "xml" not in ctype and "text" not in ctype:
            return ""
        return text

    async def _resolve_site(self, domain: str, url: str = "") -> tuple[str, str]:
        """Return (working base url, homepage html), or ("", "") if none work.

        url is the address the business itself gives. It is tried last: a free site can live
        under a path ("jan.wixsite.com/salon") on a host that has no page of its own.

        Tries https/http and bare/www variants — a plain https guess marks
        plenty of live, real small-business sites "unreachable" simply
        because they never got a TLS cert, or only answer on www.
        """
        for base in (
            f"https://{domain}", f"https://www.{domain}",
            f"http://{domain}", f"http://www.{domain}",
        ):
            html = await self._get(base)
            if html:
                return base, html
            if domain.lower().removeprefix("www.") in self.challenged:
                return "", ""  # every variant lands on the same challenge
        if urlparse(url).path.strip("/"):
            url = re.split(r"[?#]", url)[0]
            if html := await self._get(url):
                return url, html
        return "", ""
