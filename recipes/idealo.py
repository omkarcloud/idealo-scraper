"""idealo price history (idealo/fetch.py): the box only EARNS the Akamai
`bm_s` cookie of a browser session the site trusts; GKE replays it over
curl, where the price-history JSON is read.

Why a browser: every other idealo surface answers plain curl, but
/price-chart/sites/<n>/products/<id>/history answers 404 with an empty body
to every session Akamai Bot Manager has not validated, a real browser's
included. A session is validated only when Akamai shows its check page (a
2.6 KB document with a `sec-if-cpt` container, HTTP 200) and the browser
solves it: the page reloads by itself into the real one. Measured from a
laptop's Chrome, 2026-11-28 and 2026-12-02: 7 of 7 sessions that were shown
the check page got the history afterwards, 0 of 10 that were not.

Which address is shown the check page decides the mint, so GKE picks the
exit (idealo/fetch.py sends an exit of the clean datacenter pool on home
internet lines: 3 of 4 home-page opens there were checked on 2026-12-02,
against 0 of 4 on German residential addresses and 0 of 2 on the other
pools). Nothing is forced here: a session whose proof fails is given up at
once (RecipeError) and GKE mints on the next address.

The mint: the home page, the check page solved by the browser itself, then
the proof, the price-history call sent from the page (PROOF). Only a cookie
whose own session got the history back is handed out. The cookie is not
bound to the address or the browser: `bm_s` alone, sent by curl from other
addresses, answered 60 of 60 calls at 2 a second, and lives 60 minutes
(dead at 62 and 64 minutes in two runs; longer when the replaying session
keeps the Set-Cookie the site answers with).

Two launches (the variant picks one): "" loads the page without pictures,
fonts and media; "whole" loads everything in the browser's first tab with an
explicit window, the launch that passed Akamai on these boxes for eBay."""
import copy
import time

from browser_worker import types as bw_types
from browser_worker.types import CookieMint, RecipeError

SITE = "https://www.idealo.de"
HOME = SITE + "/"
PASS_COOKIE = "bm_s"
# Akamai's own cookies (the replay needs bm_s alone; the rest is returned for the record)
AKAMAI_COOKIES = ("bm_s", "bm_so", "bm_lso", "bm_sz", "bm_sv", "bm_sc", "bm_mi", "ak_bmsc")
# The proof: one month of one product's price history, the smallest answer of that call.
# A validated session gets 200 (or 404 with a JSON message, should the product be gone);
# any other session gets 404 with an empty body.
PROOF = SITE + "/price-chart/sites/1/products/203235721/history?period=1M"
PROOF_HEADERS = {"accept": "application/json, text/plain, */*"}
PROOF_TRIES = 3           # the sensor's answer may land a moment after the page shows
PROOF_PAUSE = 2.0
SETTLE = 3                # seconds on the home page before the proof (Akamai's sensor POST)
GOTO_TIMEOUT_MS = 45_000
CHECK_MARKER = "sec-if-cpt"           # Akamai's check page
HOME_MARKER = "i-search-input"        # the home page's search box

WINDOW = ("--window-position=0,0", "--window-size=1600,900")
# variant -> the recipe settings its browser is launched with (Recipe attributes)
LAUNCHES = {
    "": {"first_tab": False, "chrome_args": (), "block_resources": ("image", "font", "media")},
    "whole": {"first_tab": True, "chrome_args": WINDOW, "block_resources": None},
}


def page_state(html):
    """'check' | 'home' | 'loading' for what the browser shows."""
    body = html or ""
    if CHECK_MARKER in body[:6000]:
        return "check"
    if HOME_MARKER in body:
        return "home"
    return "loading"


def validated(status, body):
    """Does the proof's answer say the session is validated? 200, or the
    site's own JSON 'not found' (an unvalidated session gets an empty 404)."""
    if status == 200:
        return True
    return status == 404 and "statusCode" in (body or "")[:200]


class Idealo(CookieMint):
    name = "idealo"
    box = "ubuntu"
    headless = False
    variants = {variant: HOME for variant in LAUNCHES}
    wait_for_cookie = PASS_COOKIE
    browserforge = False
    require_challenge = False         # handled here: the proof decides
    poll = 0.5
    timeout = 40                      # seconds for the check page to be solved and the home page to show
    ttl_seconds = 50 * 60             # a cookie that is never refreshed dies at 60 minutes

    def market_country(self, variant, url=None):
        return None                   # the cookie serves every country site; the exit is GKE's choice

    def launched_as(self, variant):
        """A copy of this recipe with the variant's launch settings: the box
        shares one recipe object between concurrent mints."""
        setup = copy.copy(self)
        for name, value in LAUNCHES[variant or ""].items():
            setattr(setup, name, value)
        return setup

    def mint(self, proxy, variant: str = "") -> dict:
        self.seed_url(variant)            # an unknown variant -> RecipeError before any launch
        return self.launched_as(variant)._mint(proxy, variant or "")

    @staticmethod
    def _first_document(driver, url):
        """Open `url` -> the HTTP status of its document, read on the driver's own thread."""
        def go(page):
            resp = page.goto(url, referer="https://www.google.com/", wait_until="domcontentloaded",
                             timeout=GOTO_TIMEOUT_MS)
            return resp.status if resp is not None else None
        return driver.call(go)

    def _mint(self, proxy, variant) -> dict:
        seed = self.seed_url(variant)
        label = (proxy or "").rsplit("@", 1)[-1] or "the box's own IP"
        tag = f"{self.name}[{variant or 'default'}]"
        started = time.monotonic()
        driver = self._launch_variant(proxy, variant)
        try:
            try:
                status = self._first_document(driver, seed)
            except Exception as e:
                raise RecipeError(f"{tag}: navigation failed on {label}: {type(e).__name__}: "
                                  f"{str(e).splitlines()[0][:120]}")
            deadline = time.monotonic() + self.timeout
            checked, state = False, "loading"
            while True:
                try:
                    state = page_state(driver.content())
                except Exception:
                    state = "loading"       # the check page is reloading: read it again
                checked = checked or state == "check"
                if state == "home" or time.monotonic() >= deadline:
                    break
                time.sleep(self.poll)
            took = f"first document HTTP {status}, {time.monotonic() - started:.0f}s"
            if state != "home":
                raise RecipeError(f"{tag}: mint on {label} ended on the {state} page "
                                  f"(check page shown: {checked}, {took})")
            # The proof decides, not the check page seen on the way: a session that was
            # not checked gets one try (it answered 404 on 10 of 10 such sessions).
            time.sleep(SETTLE)
            answer = None
            for attempt in range(PROOF_TRIES if checked else 1):
                answer = driver.get(PROOF, headers=PROOF_HEADERS, referrer=HOME)
                if validated(answer.status_code, answer.text):
                    break
                time.sleep(PROOF_PAUSE)
            else:
                why = "check page solved" if checked else "the home page came without Akamai's check page"
                raise RecipeError(f"{tag}: {why} on {label} and the price history answers "
                                  f"HTTP {answer.status_code} with {len(answer.text or '')} bytes: "
                                  f"the session is not validated ({took})")
            ident = self.identity(driver, SITE)
            jar = {c["name"]: c["value"] for c in ident["cookies"]}
            if PASS_COOKIE not in jar:
                raise RecipeError(f"{tag}: validated on {label} but no {PASS_COOKIE} cookie "
                                  f"(cookies: {sorted(jar)})")
            ident["tokens"] = {name: jar[name] for name in AKAMAI_COOKIES if name in jar}
            ident["exit_ip"] = bw_types._exit_ip(proxy)
            ident["expires_at"] = time.time() + self.ttl_seconds
            ident["proxy_port"] = bw_types._port(proxy)
            ident["variant"] = variant or ""
            return ident
        finally:
            driver.close()

    @staticmethod
    def identity(driver, origin):
        # the home page keeps loading pieces after it shows: reading the
        # user-agent in the middle of a late navigation can fail once
        for attempt in range(4):
            try:
                return CookieMint.identity(driver, origin)
            except Exception:
                if attempt == 3:
                    raise
                time.sleep(0.5)


RECIPE = Idealo
