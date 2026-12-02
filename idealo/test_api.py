"""Offline tests for the /idealo/* endpoint functions: how a result list is
read (the site's page link, the page, the module when the page route is
refused), what a page past the end answers, and how the product and shop
endpoints slice their cached parses. Fake transport, in-memory cache.

    python -m pytest idealo/test_api.py -q
"""
import base64
import gzip
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from idealo import api, fetch, refs  # noqa: E402

FX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
LINK = "https://www.idealo.de/preisvergleich/result.html"


def raw(name):
    path = os.path.join(FX, name)
    data = gzip.open(path).read() if name.endswith(".gz") else open(path, "rb").read()
    return data.decode("utf-8")


def result_page(result):
    """A result page as the site writes one around a search result."""
    block = base64.b64encode(json.dumps(result).encode("utf-8")).decode("ascii")
    return ("<script>window.csr.initialData['searchResult'] = " + json.dumps(block) + ";"
            "window.csr.initialData['searchResultDataUrl'] = " + json.dumps("https://www.idealo.de/x?locale=de_DE")
            + ";</script>")


class Site:
    """A fake idealo: records every upstream call the endpoint made."""

    def __init__(self, monkeypatch):
        self.calls = []
        self.page = raw("search_page_lego_p3.html.gz")
        self.status = 200
        self.module = json.loads(raw("search_no_result.json"))
        self.page_error = None
        monkeypatch.setattr(api, "cached_call", lambda namespace, data, fn, ttl: fn(**data))
        monkeypatch.setattr(fetch, "fetch_browser_url", self.browser_url)
        monkeypatch.setattr(fetch, "fetch_result_page", self.result_page)
        monkeypatch.setattr(fetch, "fetch_module", self.fetch_module)

    def browser_url(self, site, kind, request, category_id=None):
        self.calls.append(("link", site.country, kind, dict(request), category_id))
        return LINK

    def result_page(self, url, label):
        self.calls.append(("page", url))
        if self.page_error:
            raise self.page_error
        return self.page, self.status

    def fetch_module(self, site, module, params, label):
        self.calls.append(("module", module, dict(params)))
        return self.module


@pytest.fixture
def site(monkeypatch):
    return Site(monkeypatch)


def search(**over):
    data = {"country": "de", "query": "lego technic", "category": None, "brand": None, "shop": None, "sort": "relevance",
            "price_min": None, "price_max": None, "in_stock": None, "deals": None, "page": 1}
    return api.products_search(**{**data, **over})


# ---- result lists ----------------------------------------------------------------------

def test_a_search_asks_the_site_for_its_page_then_reads_the_page(site):
    answer = search(page=3, sort="price_desc", price_min=50.0, price_max=200.0, in_stock=True)
    assert site.calls == [
        ("link", "de", "search", {"pageIndex": 2, "query": "lego technic", "sortKey": "PRICE_DESC", "from": 50,
                                  "to": 200, "onlyAvailable": "true"}, None),
        ("page", LINK)]
    assert list(answer)[:2] == ["query", "country"] and answer["query"] == "lego technic"
    assert len(answer["products"]) == 60
    assert answer["pagination"] == {"page": 3, "items_per_page": 60, "total_pages": 9, "total_count": 723}
    assert not {"items", "total_count", "title", "brand"} & set(answer)


def test_the_page_count_stops_where_the_site_stops(site):
    assert search(page=3)["pagination"]["total_pages"] == 9        # 723 rows, but only the first 540 are served
    site.page = raw("deals_page_past_end.html.gz")                 # a 53-row list
    assert search()["pagination"]["total_pages"] == 1


def test_a_page_the_site_does_not_serve_is_an_empty_page(site):
    site.page = raw("deals_page_past_end.html.gz")                 # the site answered page 1 to a request for page 2
    answer = api.deals_list(country="de", category="19116", discount_min=25, short_term=None, sort="discount",
                            price_min=None, price_max=None, page=2)
    assert answer["products"] == []
    assert answer["pagination"] == {"page": 2, "items_per_page": 60, "total_pages": 1, "total_count": 53}
    assert site.calls[0] == ("link", "de", "deals", {"pageIndex": 1, "sortKey": "DISCOUNT_DESC", "categoryId": "19116",
                                                     "discountFrom": 25, "discountTo": 100, "onlyBargain": "true"}, None)


def test_a_refused_page_one_is_read_from_the_module(site):
    site.page_error = fetch.IdealoBlocked("Akamai's check page")
    site.module = json.loads(raw("lookup_gtin_miss.json.gz"))
    answer = search(sort="price_asc", deals="all")
    assert site.calls[-1] == ("module", "mainSearchResult", {
        "itemsPerPage": 60, "query": "lego technic", "sort": "PRICE_ASC", "itemStates": "BARGAIN", "allowDelphi": "false"})
    assert len(answer["products"]) == 60 and answer["pagination"]["page"] == 1


@pytest.mark.parametrize("over", [{"page": 2}, {"sort": "price_asc", "price_min": 10.0}, {"sort": "price_desc", "price_max": 99.0}])
def test_what_the_module_cannot_answer_stays_refused(site, over):
    site.page_error = fetch.IdealoBlocked("Akamai's check page")
    with pytest.raises(fetch.IdealoBlocked):
        search(**over)
    assert not [call for call in site.calls if call[0] == "module"]


def category(**over):
    data = {"country": "de", "category": "19116", "query": None, "filters": None, "sort": "relevance", "price_min": None,
            "price_max": None, "only_new": None, "in_stock": None, "deals": None, "page": 1}
    return api.categories_products(**{**data, **over})


def test_a_category_list(site):
    site.page = raw("category_page_19116_p2_filters.html.gz")
    answer = category(page=2, filters=["1827298", "9563513"], only_new=True, deals="short_term")
    assert site.calls[0] == ("link", "de", "category", {"pageIndex": 1, "filters": "1827298,9563513", "onlyNew": "true",
                                                        "onlyShortTermBargain": "true"}, "19116")
    assert list(answer)[:3] == ["category_id", "category_name", "category_path"] and answer["category_name"] == "Handys"
    assert answer["category_id"] == "19116" and len(answer["products"]) == 36 and "title" not in answer
    assert answer["pagination"] == {"page": 2, "items_per_page": 36, "total_pages": 4, "total_count": 130}
    assert [step["id"] for step in answer["category_path"]][-1] == "19116"
    assert answer["applied_filters"] == [{"id": "1827298", "group": "Hersteller", "name": "Apple"},
                                         {"id": "9563513", "group": "interner Speicher", "name": "512 GB"}]


def test_a_group_category_lists_no_products(site):
    site.page = raw("category_group_30311.html.gz")
    with pytest.raises(fetch.IdealoBadRequest, match="categories/list"):
        category(category="30311")


def test_an_unknown_category_is_not_found(site):
    site.page, site.status = "<html>Not Found</html>", 404
    with pytest.raises(fetch.IdealoNotFound):
        category(category="999999999")


def test_a_search_without_result_is_an_empty_list_not_an_error(site):
    site.page = result_page(json.loads(raw("search_no_result.json")))
    site.status = 404
    answer = search(query="qzxwvkjhgfd")
    assert answer["products"] == [] and answer["pagination"]["total_count"] == 0
    assert answer["pagination"]["total_pages"] == 0


def test_an_unknown_brand_is_not_found_but_a_filtered_brand_may_be_empty(site):
    site.page = result_page(json.loads(raw("brand_not_found.json")))
    data = {"country": "de", "brand": "999999999", "query": None, "category": None, "sort": "relevance",
            "price_min": None, "price_max": None, "in_stock": None, "deals": None, "page": 1}
    with pytest.raises(fetch.IdealoNotFound):
        api.brands_products(**data)
    assert api.brands_products(**{**data, "query": "qzxwvkjhgfd"})["products"] == []


def test_category_filters_and_unknown_category(site):
    site.module = json.loads(raw("category_19116_module.json.gz"))
    answer = api.categories_filters(country="de", category="19116")
    assert site.calls == [("module", "searchResult", {"categoryId": "19116"})]
    assert answer["category_id"] == "19116" and len(answer["filter_groups"]) == 24
    assert answer["category_name"] == "Handys & Smartphones" and "title" not in answer
    site.module = None                      # HTTP 204
    with pytest.raises(fetch.IdealoNotFound):
        api.categories_filters(country="de", category="999999999")


# ---- products --------------------------------------------------------------------------

@pytest.fixture
def product(monkeypatch, site):
    calls = site.calls
    monkeypatch.setattr(fetch, "fetch_product_page", lambda s, pid: (
        calls.append(("product", s.country, pid)), (raw("product_variant.html.gz"), "https://www.idealo.de/x"))[1])
    monkeypatch.setattr(fetch, "fetch_product_details", lambda s, pid: (
        calls.append(("details", pid)), json.loads(raw("product_details_variant.json")))[1])
    return site


def test_details_join_the_page_and_the_details_module(product):
    answer = api.products_details("de", "203248697")
    assert product.calls == [("product", "de", "203248697"), ("details", "203248697")]
    assert list(answer)[:4] == ["id", "country", "name", "variant_name"]
    assert answer["gtin"] == "0195949034572" and len(answer["specifications"]) == 81
    assert answer["review_summary"]["review_count"] == 125 and answer["review_count"] == 914
    assert len(answer["offers"]) == 20 and answer["offers_total_count"] == 23


def test_lookup_resolves_the_barcode_then_answers_the_product(product):
    product.module = json.loads(raw("lookup_gtin_hit.json"))
    answer = api.products_lookup("de", "0195949034572")
    assert product.calls[0] == ("module", "mainSearchResult", {"query": "0195949034572", "itemsPerPage": 60,
                                                               "allowDelphi": "false"})
    assert product.calls[1] == ("product", "de", "203248697")
    assert list(answer)[0] == "searched_gtin" and answer["id"] == "203248697"


def test_lookup_of_a_barcode_the_site_does_not_know(product):
    product.module = json.loads(raw("lookup_gtin_miss.json.gz"))        # an ordinary text search with 60 rows
    with pytest.raises(fetch.IdealoNotFound, match="0000000000000"):
        api.products_lookup("de", "0000000000000")


def offers(monkeypatch, fixture, **over):
    sent = []
    monkeypatch.setattr(fetch, "fetch_offers", lambda s, pid, start, sort, include, exclude: (
        sent.append((start, sort, include, exclude)), raw(fixture))[1])
    data = {"country": "de", "product": "203235721", "page": 1, "sort": "default", "condition": "new", "in_stock": None,
            "free_return": None}
    return api.products_offers(**{**data, **over}), sent


def test_offers_pages_and_filters(site, monkeypatch):
    answer, sent = offers(monkeypatch, "offers_first.html.gz")
    assert sent == [(0, "default", 0, 0)]
    assert len(answer["offers"]) == 20
    assert answer["pagination"] == {"page": 1, "items_per_page": 20, "total_pages": 5, "total_count": 90, "has_next": True}
    _, sent = offers(monkeypatch, "offers_used.html.gz", page=3, sort="btpb", condition="used", in_stock=True,
                     free_return=True)
    assert sent == [(40, "btpb", 2 | 64 | 262144, 2060)]
    answer, _ = offers(monkeypatch, "offers_last.html.gz", page=5)
    assert len(answer["offers"]) == 10 and answer["pagination"]["has_next"] is False


def test_offers_past_the_end_are_an_empty_page(site, monkeypatch):
    answer, sent = offers(monkeypatch, "offers_first.html.gz", page=30)      # the site answers the first 20 again
    assert sent == [(580, "default", 0, 0)]
    assert answer["offers"] == [] and answer["pagination"]["total_count"] == 90


def test_reviews_and_a_product_without_any(site, monkeypatch):
    monkeypatch.setattr(fetch, "fetch_reviews", lambda s, pid, page, sort, stars=None: json.loads(raw("reviews_page_1.json")))
    answer = api.products_reviews(country="de", product="203248697", page=1, sort="relevance", rating=None)
    assert len(answer["reviews"]) == 10
    assert answer["pagination"] == {"page": 1, "items_per_page": 10, "total_pages": 92, "total_count": 914}
    monkeypatch.setattr(fetch, "fetch_reviews", lambda s, pid, page, sort, stars=None: None)       # HTTP 404
    answer = api.products_reviews(country="de", product="3415138", page=1, sort="relevance", rating=None)
    assert answer["reviews"] == [] and answer["pagination"]["total_count"] == 0


def test_price_history_names_its_currency(site, monkeypatch):
    monkeypatch.setattr(fetch, "fetch_history", lambda s, pid, period: json.loads(raw("history_3m.json")))
    answer = api.products_price_history(country="uk", product="203235577", period="1Y")
    assert (answer["currency"], answer["period"], answer["country"]) == ("GBP", "1y", "uk")
    assert len(answer["prices"]) == 92 and answer["statistics"]["lowest_price"] == 749


def test_bulk_names_what_the_site_left_out(site, monkeypatch):
    monkeypatch.setattr(fetch, "fetch_items", lambda s, ids: json.loads(raw("items_unknown_and_offer.json")))
    answer = api.products_bulk(country="de", products=["999999999", "203248697"])
    assert [row["id"] for row in answer["products"]][0] == "203248697"
    assert answer["not_found"] == ["999999999"]


# ---- categories and shops --------------------------------------------------------------

def test_categories_list_top_levels_and_a_group(site, monkeypatch):
    monkeypatch.setattr(fetch, "fetch_asset", lambda s, name: json.loads(raw("navigation_de.json")))
    tree = api.categories_list(country="de", category=None)
    assert tree["category"] is None and len(tree["categories"]) == 10
    monkeypatch.setattr(fetch, "fetch_page", lambda url, label: (raw("category_group_30311.html.gz"), url))
    group = api.categories_list(country="de", category="30311")
    assert group["category"] == {"id": "30311", "name": "Elektroartikel", "is_group": True, "path": group["category"]["path"]}
    assert len(group["categories"]) == 50
    monkeypatch.setattr(fetch, "fetch_page", lambda url, label: (raw("category_page_19116_p2_filters.html.gz"), url))
    leaf = api.categories_list(country="de", category="19116")
    assert leaf["category"]["is_group"] is False and leaf["categories"] == []


def test_shop_details_and_reviews_share_one_page(site, monkeypatch):
    pages = []
    monkeypatch.setattr(fetch, "fetch_shop_page", lambda shop, page_index=0, oldest_first=False: (
        pages.append((shop, page_index, oldest_first)), raw("shop_302342.html.gz"))[1])
    details = api.shops_details("302342")
    assert details["name"] == "proshop.de" and details["website"] == "https://www.proshop.de"
    reviews = api.shops_reviews("302342", 1, "newest")
    assert len(reviews["reviews"]) == 15 and reviews["shop_name"] == "proshop.de"
    assert reviews["pagination"] == {"page": 1, "items_per_page": 15, "total_pages": 775, "total_count": 11614}
    api.shops_reviews("302342", 3, "oldest")
    assert pages[-1] == ("302342", 2, True)


def test_shop_reviews_past_the_end_keep_the_totals(site, monkeypatch):
    monkeypatch.setattr(fetch, "fetch_shop_page", lambda shop, page_index=0, oldest_first=False: raw("shop_reviews_past_end.html.gz"))
    answer = api.shops_reviews("302342", 1500, "newest")
    assert answer["reviews"] == []
    assert answer["pagination"] == {"page": 1500, "items_per_page": 15, "total_pages": 775, "total_count": 11614}


def test_every_country_has_its_site():
    assert set(refs.SITES) == {"de", "at", "uk", "fr", "it", "es"}
    assert api.MAX_ROWS == 500 and api.SEARCH_PAGE_SIZE == 60 and api.CATEGORY_PAGE_SIZE == 36


def test_a_brand_list_names_its_brand(site):
    site.page = raw("brand_page_11880_p2.html.gz")
    answer = api.brands_products(country="de", brand="11880", query=None, category=None, sort="relevance", price_min=None,
                                 price_max=None, in_stock=None, deals=None, page=2)
    assert list(answer)[:3] == ["brand_id", "brand_name", "brand_logo"] and answer["brand_name"] == "Apple"
    assert site.calls[0][3] == {"pageIndex": 1, "manufacturerIds": "11880"} and answer["pagination"]["total_pages"] == 9
