"""idealo transport: plain curl_cffi with Chrome's TLS on the six country
sites (idealo/refs.py). No login and no browser here; one call, the price
history, carries a cookie that a real browser earned.

The site sits behind Akamai Bot Manager and treats a curl session as a bot
it still serves: every surface below answers, with three limits measured on
2026-11-28 and 2026-12-02 (notes/config/idealo.md):

  * a request without any cookie is refused (the JSON calls answer 403), so
    every session carries the small seed cookie the site's own script sets
    (`xp_seed_s`);
  * the JSON search modules answer ZERO rows (HTTP 200, the same shape as
    "no result") for every page after the first and for a price sort
    together with a price range, so a result list is read from the page the
    site itself names for a request: /mvc/metadata/<kind>/ answers
    {"browserUrl"}, and that page carries the result as
    window.csr.initialData['searchResult'];
  * some answers to a document or to the offer list are Akamai's check page
    (HTTP 200, 2.6 KB, a `sec-if-cpt` container): a refusal, retried on a
    fresh session, the last try on config.IDEALO_FALLBACK_EXIT.

Sessions: one per request thread on config.IDEALO_EXIT (the server's own
IP: pod probe 2026-12-02, every surface). A retryable failure drops the
session.

The price history (/price-chart/...) answers 404 with an empty body to
every session Akamai has not validated. recipes/idealo.py earns the `bm_s`
cookie of a validated browser session on the browser box; it is kept in an
identity_pool.Pool shared by every thread and replayed here as the only
cookie of the call, on config.IDEALO_HISTORY_EXIT (the server's own IP is
refused with the cookie too). The cookie is not bound to an address and
lives 60 minutes: it is used for IDEALO_COOKIE_MAX_AGE and minted again in
the background once a request finds it older than IDEALO_COOKIE_REFRESH_AGE.

Upstream surfaces (all GET):

  RESULT LINK   /mvc/metadata/category/<id>?pageIndex&filters&sortKey&onlyNew&...
                /mvc/metadata/search/?pageIndex&query&manufacturerIds&shopIds&...
                /mvc/metadata/deals/?pageIndex&onlyBargain&discountFrom&...
                -> {"browserUrl"} (pageIndex is required: 404 without it)
  RESULT PAGE   the browserUrl: 36 rows a page in a category, 60 elsewhere;
                a page past the rows the site serves redirects to page 1
  MODULES       /csr/api/v2/modules/<name>?locale=...   JSON
                searchResult / mainSearchResult / dealsResult (page 1 only),
                itemList (1-20 items), productDetails
  PRODUCT       the product page (ld+json, the first 20 offers); 410 unknown
  OFFERS        /offerpage/offerlist/product/<id>/start/<n>/sort/<sort>
                ?includeFilters&excludeFilters   an HTML fragment, 20 a call
  REVIEWS       /offerpage/products/<id>/user-reviews?locale&sort&page&size=10&stars
                404 = no reviews (an unknown product answers the same)
  HISTORY       /price-chart/sites/<n>/products/<id>/history?period   (www.idealo.de
                for every country; 404 with a JSON body = no such product)
  PRICES ABROAD /offerpage/fragment/internationalprices/products/<id>   HTML, empty when none
  SUGGEST       /suggest?q&max
  ASSETS        cdn.idealo.com/storage/assets/navigation/navigation_<locale>.json,
                .../trending-searches/trending_searches_<locale>.json
  SHOP          www.idealo.de/preisvergleich/Shop/<id>.html?page&sortDir   404 unknown

Failure taxonomy (scraper_errors, mapped to HTTP by route_glue):
  IdealoUpstreamError  transport failure / 5xx / unexpected body         retryable
  IdealoBlocked        403 / 429 / the check page / an unvalidated
                       history call / a cookie the box could not mint   retryable
  IdealoBadRequest     the site rejected the parameters (400)            never retried
  IdealoNotFound       unknown product / shop / category                 never retried
"""
import os
import secrets
import sys
import threading
import time
from urllib.parse import quote, urlencode

# Allow direct execution (python idealo/fetch.py): flat imports resolve
# like under the server. Idempotent when imported normally.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import browser_client
import config
import egress
import identity_pool
from browser_client import BoxRefused, BoxUnavailable
from scraper_errors import BadRequest, Blocked, NotFound, UpstreamError
from scraper_utils import retry, sessions
from idealo.refs import SHOP_SITE, SITES

BOX_SITE = "idealo"
IMPERSONATE = "chrome"
TIMEOUT = 30                  # a result page is 1.1 MB
CHECK_MARKER = "sec-if-cpt"   # Akamai's check page
PASS_COOKIE = "bm_s"
ASSETS = "https://cdn.idealo.com/storage/assets/"
HISTORY_HOST = SITES["de"].origin      # serves every country's /sites/<n>/ (idealo.fr answered 404 with a .de cookie)

# What a visitor's browser sends for a page it opens (samples/pages/*.request.json
# of the research, 2026-11-28) ...
PAGE_HEADERS = {
    "accept": ("text/html,application/xhtml+xml,application/xml;q=0.9,image/jxl,image/avif,image/webp,image/apng,"
               "*/*;q=0.8,application/signed-exchange;v=b3;q=0.7"),
    "priority": "u=0, i",
    "sec-fetch-dest": "document",
    "sec-fetch-mode": "navigate",
    "sec-fetch-site": "none",
    "sec-fetch-user": "?1",
    "upgrade-insecure-requests": "1",
}
# ... for a call its script makes on the same site (samples/calls/p1-03-www_suggest.request.json; the referer is added per site) ...
XHR_HEADERS = {
    "accept": "*/*",
    "priority": "u=1, i",
    "sec-fetch-dest": "empty",
    "sec-fetch-mode": "cors",
    "sec-fetch-site": "same-origin",
}
# ... for the price chart's call (p31-04-www_203235577_history.request.json) ...
HISTORY_HEADERS = dict(XHR_HEADERS, accept="application/json, text/plain, */*")
# ... and for the two files on the asset host (p1-01-cdn_navigation_navigation_de_DE_json.request.json).
ASSET_HEADERS = dict(XHR_HEADERS, **{"sec-fetch-site": "cross-site"})


class IdealoUpstreamError(UpstreamError):
    """Transport failure, 5xx or an answer that is not what the call returns — retryable."""


class IdealoBlocked(IdealoUpstreamError, Blocked):
    """403 / 429, Akamai's check page, a price-history call answered as to an
    unvalidated session, or a cookie the box could not mint — retryable on a
    fresh session."""


class IdealoBadRequest(BadRequest):
    """The site rejected the parameters — never retried."""


class IdealoNotFound(NotFound):
    """Product / shop / category does not exist — never retried."""


# ---- sessions ----------------------------------------------------------------------
# One session per request thread; the thread-local holds the session only.
_local = threading.local()


def _seed_cookie():
    """The cookie the site's own script sets on a first visit (five hex
    digits): a request with no cookie at all is refused."""
    return "xp_seed_s=" + secrets.token_hex(3)[:5]


def _build_session():
    """A session on config.IDEALO_EXIT; on the call's last try (run_flagged's
    flag) on config.IDEALO_FALLBACK_EXIT instead, when one is named."""
    fallback = getattr(_local, "last_try", False) and config.IDEALO_FALLBACK_EXIT
    sess = egress.exit_session(fallback or config.IDEALO_EXIT, impersonate=IMPERSONATE)
    sess.headers["cookie"] = _seed_cookie()
    _local.on_fallback = bool(fallback)
    return sess


def _session():
    return sessions.thread_session(_local, _build_session)


def _drop_session():
    """Close the thread's session so the retry rides a fresh one."""
    sessions.drop(_local)


def _retrying(fn):
    """Run fn() under the shared retry policy (IdealoUpstreamError only;
    NotFound / BadRequest surface at once). The last try is flagged, so its
    session rides the fallback exit; that session is not kept."""
    try:
        return retry.run_flagged(fn, config, IdealoUpstreamError, lambda e: _drop_session(), _local, flag="last_try")
    finally:
        if getattr(_local, "on_fallback", False):
            _drop_session()
            _local.on_fallback = False


def _query(params):
    """The query string as the site's own links write it (%20 for a space);
    None values are left out."""
    pairs = [(k, v) for k, v in (params or {}).items() if v is not None]
    return urlencode(pairs, quote_via=quote)


def _link(base, params=None):
    query = _query(params)
    return f"{base}?{query}" if query else base


def is_check_page(text):
    return CHECK_MARKER in (text or "")[:6000]


def _send(sess, url, headers, label):
    """One GET. The transport's failures, a refusal and a 5xx are raised
    here; every other answer goes back to the surface that asked."""
    try:
        sess.cookies.clear()        # every call goes out with the cookie its headers name, nothing else
    except Exception:
        pass
    try:
        resp = sess.get(url, headers=headers, timeout=TIMEOUT)
    except Exception as e:
        raise IdealoUpstreamError(f"request failed on {label}: {type(e).__name__}: {e}")
    status = resp.status_code
    if status in (401, 403, 429):
        raise IdealoBlocked(f"HTTP {status} on {label}")
    if status >= 500:
        raise IdealoUpstreamError(f"HTTP {status} on {label}")
    if status == 200 and len(resp.content or b"") < 8000 and is_check_page(resp.text):
        raise IdealoBlocked(f"Akamai's check page on {label}")
    return resp


def _json(resp, label):
    try:
        return resp.json()
    except Exception:
        raise IdealoUpstreamError(f"non-JSON answer on {label}: {(resp.text or '')[:120]!r}")


def _message(resp):
    try:
        body = resp.json()
    except Exception:
        return ""
    return str(body.get("message") or body.get("detail") or "") if isinstance(body, dict) else ""


def _xhr(site):
    return dict(XHR_HEADERS, referer=site.origin + "/")


# ---- result lists ------------------------------------------------------------------

METADATA_PATHS = {"category": "/mvc/metadata/category/{}", "search": "/mvc/metadata/search/",
                  "deals": "/mvc/metadata/deals/"}


def fetch_browser_url(site, kind, request, category_id=None):
    """The page link the site names for a search request (`request`: the
    names its own script sends, pageIndex included). None when it names none."""
    label = f"the {kind} page link"
    url = _link(site.origin + METADATA_PATHS[kind].format(category_id), request)

    def once():
        resp = _send(_session(), url, _xhr(site), label)
        if resp.status_code == 404:
            return None
        if resp.status_code != 200:
            raise IdealoUpstreamError(f"HTTP {resp.status_code} on {label}")
        link = _json(resp, label).get("browserUrl")
        return link if isinstance(link, str) and link.startswith("https://") else None
    return _retrying(once)


def fetch_page(url, label, gone=(404, 410)):
    """A page of the site -> (html, final link). IdealoNotFound for a status
    in `gone`."""
    def once():
        resp = _send(_session(), url, PAGE_HEADERS, label)
        if resp.status_code in gone:
            raise IdealoNotFound(f"{label} not found")
        if resp.status_code != 200:
            raise IdealoUpstreamError(f"HTTP {resp.status_code} on {label}")
        return resp.text, str(resp.url)
    return _retrying(once)


def fetch_result_page(url, label):
    """A result page -> (html, HTTP status). The site answers 404 with a
    page that still carries its (empty) result for a search that finds
    nothing, and for a category or brand it does not have."""
    def once():
        resp = _send(_session(), url, PAGE_HEADERS, label)
        if resp.status_code not in (200, 404):
            raise IdealoUpstreamError(f"HTTP {resp.status_code} on {label}")
        return resp.text, resp.status_code
    return _retrying(once)


def fetch_module(site, module, params, label):
    """One csr JSON module -> its dict; None for 204 (the site's answer for a
    category it does not have)."""
    url = _link(f"{site.origin}/csr/api/v2/modules/{module}", dict(params, locale=site.locale))

    def once():
        resp = _send(_session(), url, _xhr(site), label)
        if resp.status_code == 204:
            return None
        if resp.status_code == 400:
            raise IdealoBadRequest(_message(resp) or f"HTTP 400 on {label}")
        if resp.status_code == 404:
            raise IdealoNotFound(f"{label} not found")
        if resp.status_code != 200:
            raise IdealoUpstreamError(f"HTTP {resp.status_code} on {label}")
        data = _json(resp, label)
        if not isinstance(data, dict):
            raise IdealoUpstreamError(f"unexpected payload on {label}: {str(data)[:120]}")
        return data
    return _retrying(once)


# ---- products ----------------------------------------------------------------------

def fetch_product_page(site, product_id):
    """The product page (it redirects to the link with its own slug) -> (html, final link)."""
    return fetch_page(site.product_link(product_id), f"product {product_id}")


def fetch_product_details(site, product_id):
    """The productDetails module: datasheet, pros and cons, questions, review
    summary, test reports. Every key is null for an unknown product."""
    return fetch_module(site, "productDetails", {"productId": product_id}, f"details of product {product_id}") or {}


def fetch_items(site, product_ids):
    """The itemList module for 1 to 20 products; unknown ids are left out by the site."""
    items = ",".join(f"{product_id}:PRODUCT" for product_id in product_ids)
    return fetch_module(site, "itemList", {"items": items}, f"{len(product_ids)} products") or {}


def fetch_offers(site, product_id, start, sort, include_filters, exclude_filters):
    """One call of the product's offer list (an HTML fragment of up to 20
    offers from position `start`)."""
    label = f"offers of product {product_id}"
    url = _link(f"{site.origin}/offerpage/offerlist/product/{product_id}/start/{start}/sort/{sort}",
                {"includeFilters": include_filters, "excludeFilters": exclude_filters})

    def once():
        resp = _send(_session(), url, _xhr(site), label)
        if resp.status_code in (404, 410):
            raise IdealoNotFound(f"product {product_id} not found")
        if resp.status_code != 200:
            raise IdealoUpstreamError(f"HTTP {resp.status_code} on {label}")
        return resp.text
    return _retrying(once)


def fetch_reviews(site, product_id, page_index, sort, stars=None):
    """One page (0-based) of a product's reviews -> the JSON, or None when
    the site has no review for it (HTTP 404; an unknown product answers the same)."""
    label = f"reviews of product {product_id}"
    url = _link(f"{site.origin}/offerpage/products/{product_id}/user-reviews",
                {"locale": site.review_locale, "sort": sort, "page": page_index, "size": 10, "stars": stars})

    def once():
        resp = _send(_session(), url, _xhr(site), label)
        if resp.status_code == 404:
            return None
        if resp.status_code == 400:
            raise IdealoBadRequest(f"the site rejected the review request for product {product_id}")
        if resp.status_code != 200:
            raise IdealoUpstreamError(f"HTTP {resp.status_code} on {label}")
        return _json(resp, label)
    return _retrying(once)


def fetch_international_prices(site, product_id):
    """The "prices in other countries" fragment of a product ('' when the site shows none)."""
    label = f"international prices of product {product_id}"
    url = f"{site.origin}/offerpage/fragment/internationalprices/products/{product_id}"

    def once():
        resp = _send(_session(), url, _xhr(site), label)
        if resp.status_code in (204, 404, 410):
            return ""
        if resp.status_code != 200:
            raise IdealoUpstreamError(f"HTTP {resp.status_code} on {label}")
        return resp.text or ""
    return _retrying(once)


def fetch_suggestions(site, query, limit):
    label = f"suggestions for {query!r}"
    url = _link(site.origin + "/suggest", {"q": query, "max": limit})

    def once():
        resp = _send(_session(), url, _xhr(site), label)
        if resp.status_code != 200:
            raise IdealoUpstreamError(f"HTTP {resp.status_code} on {label}")
        return _json(resp, label)
    return _retrying(once)


def fetch_asset(site, name):
    """One of the two JSON files the header loads from the asset host:
    'navigation/navigation' (the category menu) or
    'trending-searches/trending_searches'."""
    label = name.rsplit("/", 1)[-1].replace("_", " ")
    url = f"{ASSETS}{name}_{site.locale}.json"
    headers = dict(ASSET_HEADERS, origin=site.origin, referer=site.origin + "/")

    def once():
        resp = _send(_session(), url, headers, label)
        if resp.status_code != 200:
            raise IdealoUpstreamError(f"HTTP {resp.status_code} on {label}")
        return _json(resp, label)
    return _retrying(once)


def fetch_shop_page(shop_id, page_index=0, oldest_first=False):
    """A shop's page on www.idealo.de (15 reviews a page, 0-based) -> html."""
    params = {"page": page_index or None, "sortDir": "ASC" if oldest_first else None}
    url = _link(f"{SHOP_SITE.origin}/preisvergleich/Shop/{shop_id}.html", params)
    return fetch_page(url, f"shop {shop_id}")[0]


# ---- the price history: a browser-earned cookie ------------------------------------

class Cookie(identity_pool.Identity):
    """One minted `bm_s` (`value`) with the headers of the browser that
    earned it and the refusals it met in a row."""

    def __init__(self, value, headers, exit=None, expires_at=None):
        super().__init__(value, exit=exit, expires_at=expires_at)
        self.headers = dict(headers or {})
        self.refusals = 0
        self.refreshing = False     # a background re-mint was started for it


def _cookie_of(ident):
    value = (ident.get("tokens") or {}).get(PASS_COOKIE)
    if not value:
        value = next((c.get("value") for c in ident.get("cookies") or [] if c.get("name") == PASS_COOKIE), None)
    return value or None


def _mint(key, hint):
    """The pool's mint function. The box validates a session only on an
    address Akamai shows its check page to (about 3 of 4 on the mint exit),
    so a refused mint is tried again on the next address, up to
    IDEALO_MINT_TRIES. Box errors of the last try propagate."""
    last = None
    for attempt in range(max(1, int(config.IDEALO_MINT_TRIES))):
        proxy = egress.exit_proxy(config.IDEALO_MINT_EXIT)
        started = time.monotonic()
        try:
            ident = browser_client.mint(BOX_SITE, proxy=proxy, variant=config.IDEALO_MINT_VARIANT)
        except BoxRefused as e:
            last = e
            continue
        value = _cookie_of(ident)
        if not value:
            last = BoxRefused(f"the browser box answered without a {PASS_COOKIE} cookie")
            continue
        print(f"idealo: {PASS_COOKIE} minted in {time.monotonic() - started:.1f}s (try {attempt + 1})")
        expires_at = min(float(ident.get("expires_at") or float("inf")), time.time() + config.IDEALO_COOKIE_MAX_AGE)
        return Cookie(value, browser_client.headers_for(ident), exit=proxy, expires_at=expires_at)
    raise last


MINT_WAIT = 150       # seconds a caller waits for a mint in flight (a mint is 15-40 s, up to IDEALO_MINT_TRIES of them)
_cookies = identity_pool.Pool(BOX_SITE, _mint, max_age=lambda: config.IDEALO_COOKIE_MAX_AGE, mint_wait=MINT_WAIT,
                              mints_per_minute=lambda: config.IDEALO_MINTS_PER_MINUTE)
_cookie_lock = threading.Lock()     # the refusal count and the refresh flag of a cookie
_history_local = threading.local()


def _history_session():
    return sessions.thread_session(
        _history_local, lambda: egress.exit_session(config.IDEALO_HISTORY_EXIT, impersonate=IMPERSONATE))


def _drop_history_session():
    sessions.drop(_history_local)


def _refresh(cookie):
    try:
        _cookies.get(replace=cookie)        # the old cookie serves until the new one lands
    except Exception as e:
        print(f"idealo: background cookie refresh failed: {type(e).__name__}: {e}")


def _cookie():
    """The shared cookie, minted when there is none; ONE background re-mint
    is started for a cookie past IDEALO_COOKIE_REFRESH_AGE, so the request
    that finds it expired is not the one that waits."""
    try:
        cookie = _cookies.get()
    except identity_pool.MintBudgetExceeded as e:
        raise IdealoBlocked(f"idealo: {e}")
    except (BoxUnavailable, BoxRefused) as e:
        raise IdealoBlocked(f"cookie mint failed: {type(e).__name__}: {e}")
    if time.monotonic() - cookie.minted_at >= config.IDEALO_COOKIE_REFRESH_AGE:
        with _cookie_lock:
            start, cookie.refreshing = not cookie.refreshing, True
        if start:
            threading.Thread(target=_refresh, args=(cookie,), name="idealo-cookie-refresh", daemon=True).start()
    return cookie


def _refused(cookie):
    """The history call was answered as to an unvalidated session. About one
    call in ten is, with a good cookie, so the cookie is retired only after
    IDEALO_COOKIE_REFUSALS of them in a row."""
    with _cookie_lock:
        cookie.refusals += 1
        spent = cookie.refusals >= config.IDEALO_COOKIE_REFUSALS
    if spent:
        _cookies.retire(cookie)


def fetch_history(site, product_id, period):
    """A product's daily lowest price on one country site over `period`
    (1M / 3M / 6M / 1Y / 2Y) -> the JSON. IdealoNotFound when the site keeps
    no history for the product."""
    label = f"price history of product {product_id}"
    url = f"{HISTORY_HOST}/price-chart/sites/{site.site_id}/products/{product_id}/history?period={period}"

    def once():
        cookie = _cookie()
        sess = _history_session()       # _send empties its jar: a second bm_s from the jar is refused (200, then 404 x7)
        headers = dict(cookie.headers)
        headers.update(HISTORY_HEADERS)
        headers["referer"] = HISTORY_HOST + "/"
        headers["cookie"] = f"{PASS_COOKIE}={cookie.value}"
        resp = _send(sess, url, headers, label)
        if resp.status_code == 404:
            if (resp.content or b"").strip():      # {"statusCode":404,"message":"Price history ... not found."}
                raise IdealoNotFound(f"no price history for product {product_id}")
            _refused(cookie)
            raise IdealoBlocked(f"{label}: answered as to an unvalidated session")
        if resp.status_code != 200:
            raise IdealoUpstreamError(f"HTTP {resp.status_code} on {label}")
        data = _json(resp, label)
        with _cookie_lock:
            cookie.refusals = 0
        return data
    return retry.run(once, config, IdealoUpstreamError, lambda e: _drop_history_session())

