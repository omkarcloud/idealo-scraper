"""Offline tests for the idealo transport: what goes out, the error taxonomy,
the retry on a fresh session, the fallback exit of the last try, and the
price history's cookie pool (one mint shared by every call, a cookie retired
after refusals in a row, the mint moved to the next address). Fake box, fake
sessions, no network.

    python -m pytest idealo/test_fetch.py -q
"""
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config  # noqa: E402
from browser_client import BoxRefused, BoxUnavailable  # noqa: E402
from idealo import fetch, refs  # noqa: E402

DE, UK = refs.SITES["de"], refs.SITES["uk"]
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36"
CHECK_PAGE = '<!DOCTYPE html><html><body><div id="sec-if-cpt-container" role="main"></div></body></html>'
HISTORY = '{"siteId": 1, "startDate": "2026-09-02", "data": [], "statistics": {}}'


class _Resp:
    def __init__(self, status=200, text="{}", url="https://www.idealo.de/final"):
        self.status_code, self.text, self.url = status, text, url
        self.content = text.encode("utf-8")
        self.headers = {}

    def json(self):
        import json
        return json.loads(self.text)


class _Jar:
    cleared = 0

    def clear(self):
        self.cleared += 1


class _Session:
    """Answers from a queue (the last answer repeats) and records what was sent."""

    def __init__(self, *answers):
        self.answers, self.calls, self.cookies, self.headers = list(answers), [], _Jar(), {}

    def get(self, url, headers=None, timeout=None):
        self.calls.append({"url": url, "headers": headers})
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def close(self):
        pass


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(config, "MAX_RETRIES", 3)
    monkeypatch.setattr(config, "RETRY_BACKOFF", 0)


def _use(monkeypatch, *answers):
    sess = _Session(*answers)
    monkeypatch.setattr(fetch, "_session", lambda: sess)
    monkeypatch.setattr(fetch, "_history_session", lambda: sess)
    monkeypatch.setattr(fetch, "_drop_session", lambda: None)
    monkeypatch.setattr(fetch, "_drop_history_session", lambda: None)
    return sess


@pytest.fixture
def box(monkeypatch):
    """A fake browser box: every mint is a new cookie; `box.mints` lists the proxies it was sent."""
    class Box:
        mints, fail, refuse_first = [], None, 0

    def mint(site, proxy=None, variant=""):
        Box.mints.append(proxy)
        if Box.fail is not None:
            raise Box.fail
        if len(Box.mints) <= Box.refuse_first:
            raise BoxRefused("idealo[default]: the home page came without Akamai's check page")
        return {"tokens": {"bm_s": f"cookie-{len(Box.mints)}"}, "user_agent": UA,
                "accept_language": "zh-TW,zh;q=0.9,en;q=0.7", "expires_at": time.time() + 3000,
                "client_hints": {"brands": [{"brand": "Google Chrome", "version": "158"}], "platform": "Windows"}}

    Box.mints, Box.fail, Box.refuse_first = [], None, 0
    exits = iter(f"http://exit-{n}" for n in range(1, 100))
    monkeypatch.setattr(fetch.browser_client, "mint", mint)
    monkeypatch.setattr(fetch.egress, "exit_proxy", lambda name: next(exits))
    monkeypatch.setattr(config, "IDEALO_MINT_TRIES", 3)
    monkeypatch.setattr(config, "IDEALO_MINTS_PER_MINUTE", 100)
    monkeypatch.setattr(config, "IDEALO_COOKIE_REFUSALS", 2)
    monkeypatch.setattr(config, "IDEALO_COOKIE_REFRESH_AGE", 2400)
    fetch._cookies.reset()
    yield Box
    fetch._cookies.reset()


# ---- what goes out ---------------------------------------------------------------------

def test_the_seed_cookie_is_the_sites_own():
    name, _, value = fetch._seed_cookie().partition("=")
    assert name == "xp_seed_s" and len(value) == 5 and int(value, 16) >= 0


def test_a_data_call_goes_out_as_the_pages_script_sends_it(monkeypatch):
    sess = _use(monkeypatch, _Resp(200, '{"items": []}'))
    fetch.fetch_module(UK, "mainSearchResult", {"query": "lego technic", "itemsPerPage": 60}, "search")
    call = sess.calls[0]
    assert call["url"] == ("https://www.idealo.co.uk/csr/api/v2/modules/mainSearchResult"
                           "?query=lego%20technic&itemsPerPage=60&locale=en_GB")
    assert call["headers"] == {"accept": "*/*", "priority": "u=1, i", "sec-fetch-dest": "empty",
                               "sec-fetch-mode": "cors", "sec-fetch-site": "same-origin",
                               "referer": "https://www.idealo.co.uk/"}
    assert sess.cookies.cleared == 1            # nothing but the session's own seed cookie travels


def test_a_page_goes_out_as_a_browser_opens_it(monkeypatch):
    sess = _use(monkeypatch, _Resp(200, "<html>page</html>", url="https://www.idealo.de/preisvergleich/x.html"))
    html, final = fetch.fetch_product_page(DE, "203248697")
    assert (html, final) == ("<html>page</html>", "https://www.idealo.de/preisvergleich/x.html")
    assert sess.calls[0]["url"] == "https://www.idealo.de/preisvergleich/OffersOfProduct/203248697.html"
    assert sess.calls[0]["headers"]["sec-fetch-dest"] == "document" and "referer" not in sess.calls[0]["headers"]


def test_the_result_link_is_asked_of_the_site(monkeypatch):
    sess = _use(monkeypatch, _Resp(200, '{"browserUrl": "https://www.idealo.de/preisvergleich/ProductCategory/19116I16-15.html"}'))
    link = fetch.fetch_browser_url(DE, "category", {"pageIndex": 1, "filters": "1827298,9563513", "sortKey": "PRICE_ASC"}, "19116")
    assert link == "https://www.idealo.de/preisvergleich/ProductCategory/19116I16-15.html"
    assert sess.calls[0]["url"] == ("https://www.idealo.de/mvc/metadata/category/19116"
                                    "?pageIndex=1&filters=1827298%2C9563513&sortKey=PRICE_ASC")
    _use(monkeypatch, _Resp(404, "<html>"))
    assert fetch.fetch_browser_url(DE, "search", {"pageIndex": 0}) is None


def test_offers_reviews_and_asset_links(monkeypatch):
    sess = _use(monkeypatch, _Resp(200, "<li></li>"))
    fetch.fetch_offers(DE, "203235721", 20, "btpb", 66, 2060)
    assert sess.calls[-1]["url"] == ("https://www.idealo.de/offerpage/offerlist/product/203235721/start/20/sort/btpb"
                                     "?includeFilters=66&excludeFilters=2060")
    sess = _use(monkeypatch, _Resp(200, '{"reviews": []}'))
    fetch.fetch_reviews(UK, "1", 2, "creation_date", 5)
    assert sess.calls[-1]["url"] == ("https://www.idealo.co.uk/offerpage/products/1/user-reviews"
                                     "?locale=en-GB&sort=creation_date&page=2&size=10&stars=5")
    fetch.fetch_asset(UK, "navigation/navigation")
    assert sess.calls[-1]["url"] == "https://cdn.idealo.com/storage/assets/navigation/navigation_en_GB.json"
    assert sess.calls[-1]["headers"]["origin"] == "https://www.idealo.co.uk"
    assert sess.calls[-1]["headers"]["sec-fetch-site"] == "cross-site"
    sess = _use(monkeypatch, _Resp(200, "<html>shop</html>"))
    fetch.fetch_shop_page("302342", 2, oldest_first=True)
    assert sess.calls[-1]["url"] == "https://www.idealo.de/preisvergleich/Shop/302342.html?page=2&sortDir=ASC"
    fetch.fetch_shop_page("302342")
    assert sess.calls[-1]["url"] == "https://www.idealo.de/preisvergleich/Shop/302342.html"


# ---- the error taxonomy ----------------------------------------------------------------

@pytest.mark.parametrize("answer", [_Resp(403, "<html>Access Denied"), _Resp(429, ""), _Resp(200, CHECK_PAGE)])
def test_refusals_are_blocked_and_retried(monkeypatch, answer):
    sess = _use(monkeypatch, answer)
    with pytest.raises(fetch.IdealoBlocked):
        fetch.fetch_module(DE, "itemList", {"items": "1:PRODUCT"}, "items")
    assert len(sess.calls) == 3


def test_a_check_page_then_the_real_answer(monkeypatch):
    sess = _use(monkeypatch, _Resp(200, CHECK_PAGE), _Resp(200, "<html>" + "x" * 9000))
    html, _ = fetch.fetch_page("https://www.idealo.de/preisvergleich/ProductCategory/19116.html", "category 19116")
    assert html.startswith("<html>x") and len(sess.calls) == 2


def test_a_real_page_that_mentions_the_marker_is_not_a_check_page():
    assert fetch.is_check_page(CHECK_PAGE)
    assert not fetch.is_check_page("<html>" + "x" * 9000 + "sec-if-cpt")


def test_server_errors_and_transport_errors_are_retried(monkeypatch):
    sess = _use(monkeypatch, _Resp(503, ""), ConnectionError("reset"), _Resp(200, '{"groups": []}'))
    assert fetch.fetch_suggestions(DE, "iph", 10) == {"groups": []}
    assert len(sess.calls) == 3


def test_not_found_and_bad_request_are_never_retried(monkeypatch):
    sess = _use(monkeypatch, _Resp(410, "<html>gone"))
    with pytest.raises(fetch.IdealoNotFound):
        fetch.fetch_product_page(DE, "999999999")
    with pytest.raises(fetch.IdealoNotFound):
        fetch.fetch_offers(DE, "999999999", 0, "default", 0, 0)
    assert len(sess.calls) == 2
    sess = _use(monkeypatch, _Resp(400, '{"message": "getItemList.items: size must be between 1 and 20"}'))
    with pytest.raises(fetch.IdealoBadRequest, match="between 1 and 20"):
        fetch.fetch_items(DE, ["1"] * 21)
    assert len(sess.calls) == 1


def test_answers_that_mean_nothing_is_there(monkeypatch):
    _use(monkeypatch, _Resp(204, ""))
    assert fetch.fetch_module(DE, "searchResult", {"categoryId": "999999999"}, "category") is None
    _use(monkeypatch, _Resp(404, '{"detail": "No reviews found matching the request", "status": 404}'))
    assert fetch.fetch_reviews(DE, "3415138", 0, "relevance") is None
    _use(monkeypatch, _Resp(200, ""))
    assert fetch.fetch_international_prices(DE, "999999999") == ""
    _use(monkeypatch, _Resp(404, "<html>result page of a search that found nothing"))
    assert fetch.fetch_result_page("https://www.idealo.de/x", "search")[1] == 404


def test_the_last_try_rides_the_fallback_exit(monkeypatch):
    built = []

    def exit_session(name, impersonate=None):
        built.append(name)
        return _Session(_Resp(200, CHECK_PAGE) if name == "direct" else _Resp(200, '{"groups": []}'))

    monkeypatch.setattr(fetch.egress, "exit_session", exit_session)
    monkeypatch.setattr(config, "IDEALO_EXIT", "direct")
    monkeypatch.setattr(config, "IDEALO_FALLBACK_EXIT", "residential:clean-fast")
    fetch._drop_session()
    assert fetch.fetch_suggestions(DE, "iph", 10) == {"groups": []}
    assert built == ["direct", "direct", "residential:clean-fast"]
    fetch.fetch_suggestions(DE, "iph", 10)          # the fallback session was not kept
    assert built[3] == "direct"
    fetch._drop_session()


# ---- the price history's cookie --------------------------------------------------------

def test_one_mint_serves_every_history_call(box, monkeypatch):
    sess = _use(monkeypatch, _Resp(200, HISTORY))
    for product in ("1", "2", "3"):
        assert fetch.fetch_history(DE, product, "3M")["siteId"] == 1
    assert box.mints == ["http://exit-1"]
    call = sess.calls[0]
    assert call["url"] == "https://www.idealo.de/price-chart/sites/1/products/1/history?period=3M"
    assert call["headers"]["cookie"] == "bm_s=cookie-1"                 # the cookie alone
    assert call["headers"]["user-agent"] == UA                          # the minting browser's own headers
    assert call["headers"]["accept"] == "application/json, text/plain, */*"
    assert sess.cookies.cleared == 3                                    # the jar never adds a second bm_s


def test_every_country_is_read_from_the_german_host(box, monkeypatch):
    sess = _use(monkeypatch, _Resp(200, HISTORY))
    fetch.fetch_history(refs.SITES["es"], "7", "1Y")
    assert sess.calls[0]["url"] == "https://www.idealo.de/price-chart/sites/11/products/7/history?period=1Y"


def test_a_json_404_is_not_found_and_is_not_retried(box, monkeypatch):
    sess = _use(monkeypatch, _Resp(404, '{"statusCode":404,"message":"Price history for site id 1 and product id 9 not found."}'))
    with pytest.raises(fetch.IdealoNotFound):
        fetch.fetch_history(DE, "9", "3M")
    assert len(sess.calls) == 1 and box.mints == ["http://exit-1"]


def test_one_empty_404_is_retried_on_the_same_cookie(box, monkeypatch):
    sess = _use(monkeypatch, _Resp(404, ""), _Resp(200, HISTORY))
    assert fetch.fetch_history(DE, "1", "3M")["siteId"] == 1
    assert [c["headers"]["cookie"] for c in sess.calls] == ["bm_s=cookie-1", "bm_s=cookie-1"]
    assert len(box.mints) == 1


def test_refusals_in_a_row_retire_the_cookie_and_the_retry_mints(box, monkeypatch):
    sess = _use(monkeypatch, _Resp(404, ""), _Resp(404, ""), _Resp(200, HISTORY))
    assert fetch.fetch_history(DE, "1", "3M")["siteId"] == 1
    assert [c["headers"]["cookie"] for c in sess.calls] == ["bm_s=cookie-1", "bm_s=cookie-1", "bm_s=cookie-2"]
    assert len(box.mints) == 2


def test_a_mint_refused_on_one_address_moves_to_the_next(box, monkeypatch):
    box.refuse_first = 2
    sess = _use(monkeypatch, _Resp(200, HISTORY))
    fetch.fetch_history(DE, "1", "3M")
    assert box.mints == ["http://exit-1", "http://exit-2", "http://exit-3"]
    assert sess.calls[0]["headers"]["cookie"] == "bm_s=cookie-3"


def test_a_mint_refused_on_every_address_is_a_block(box, monkeypatch):
    box.refuse_first = 99
    monkeypatch.setattr(config, "MAX_RETRIES", 1)
    sess = _use(monkeypatch, _Resp(200, HISTORY))
    with pytest.raises(fetch.IdealoBlocked, match="cookie mint failed"):
        fetch.fetch_history(DE, "1", "3M")
    assert len(box.mints) == 3 and sess.calls == []


def test_a_box_that_is_down_is_a_block_and_nothing_is_sent(box, monkeypatch):
    box.fail = BoxUnavailable("no box")
    monkeypatch.setattr(config, "MAX_RETRIES", 1)
    sess = _use(monkeypatch, _Resp(200, HISTORY))
    with pytest.raises(fetch.IdealoBlocked):
        fetch.fetch_history(DE, "1", "3M")
    assert sess.calls == []


def test_an_old_cookie_is_refreshed_in_the_background_once(box, monkeypatch):
    sess = _use(monkeypatch, _Resp(200, HISTORY))
    fetch.fetch_history(DE, "1", "3M")
    cookie = fetch._cookies.peek()
    cookie.minted_at -= 2500                     # past IDEALO_COOKIE_REFRESH_AGE, not yet past its life
    fetch.fetch_history(DE, "2", "3M")
    fetch.fetch_history(DE, "3", "3M")
    deadline = time.time() + 5
    while len(box.mints) < 2 and time.time() < deadline:
        time.sleep(0.01)
    time.sleep(0.05)
    assert len(box.mints) == 2                   # one refresh for the two calls that found it old
    fetch.fetch_history(DE, "4", "3M")
    assert sess.calls[-1]["headers"]["cookie"] == "bm_s=cookie-2"


def test_reading_the_pool_mints_nothing(box):
    assert fetch._cookies.peek() is None and box.mints == []
    assert fetch._cookies.mode == "shared"
