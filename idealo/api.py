"""The /idealo/* endpoint functions (route_glue's route_table calls them
with the schema's loaded kwargs).

Result lists (search, category, brand, shop, deals) are all read the same
way: the site names the page for a request (fetch_browser_url), the page
carries the result. When that route is refused, page 1 is read from the
site's JSON module instead, which answers page 1 only and not a price sort
together with a price range.

products/details and products/lookup slice two cached upstream answers: the
parsed product page (prices, variants, the first 20 offers; half an hour)
and the details module (specifications, pros and cons, tests; a day). The
shop endpoints slice one cached parse of the shop page.
"""
import math

from cache import cached_call
from idealo import cache_config as ttl
from idealo import fetch, parsers, refs
from idealo.fetch import IdealoBadRequest, IdealoNotFound, IdealoUpstreamError

SEARCH_PAGE_SIZE = 60       # the site's own page of a search, brand, shop or deal list
CATEGORY_PAGE_SIZE = 36     # ... and of a category
OFFERS_PAGE_SIZE = 20
REVIEWS_PAGE_SIZE = 10
SHOP_REVIEWS_PAGE_SIZE = 15
MAX_ROWS = 500              # the site serves the pages that start before this row (2026-12-02)

_STATE_TOKENS = {"onlyNew": "EXCLUDE_USED", "onlyAvailable": "FAST_DELIVERABLE", "onlyBargain": "BARGAIN",
                 "onlyShortTermBargain": "SHORT_TERM_BARGAIN"}
_MODULES = {"category": "searchResult", "search": "mainSearchResult", "deals": "dealsResult"}


# ---- result lists ------------------------------------------------------------------

def _request(page, *, query=None, sort=None, price_min=None, price_max=None, filters=None, category=None,
             brand=None, shop=None, discount_min=None, **states):
    """A search request in the names the site's own script sends to
    /mvc/metadata (head-….es6.js, createQuery)."""
    request = {"pageIndex": page - 1, "query": query, "sortKey": sort,
               "from": _plain(price_min), "to": _plain(price_max),
               "filters": ",".join(filters) if filters else None,
               "categoryId": category, "manufacturerIds": brand, "shopIds": shop,
               "discountFrom": discount_min, "discountTo": 100 if discount_min else None}
    request.update({name: "true" for name, on in states.items() if on})
    return {name: value for name, value in request.items() if value is not None}


def _plain(value):
    """A price bound as the site's links write it (300, 49.9)."""
    if value is None:
        return None
    return int(value) if float(value).is_integer() else value


def _module_params(request, page_size):
    """The same request for the JSON module (the fallback of page 1)."""
    params = {"itemsPerPage": page_size, "query": request.get("query"), "sort": request.get("sortKey"),
              "priceFrom": request.get("from"), "priceTo": request.get("to"), "filters": request.get("filters"),
              "categoryId": request.get("categoryId"), "manufacturerIds": request.get("manufacturerIds"),
              "shopIds": request.get("shopIds"), "discountFrom": request.get("discountFrom"),
              "discountTo": request.get("discountTo"),
              "itemStates": ",".join(token for name, token in _STATE_TOKENS.items() if request.get(name)) or None}
    if "query" in request:
        params["allowDelphi"] = "false"       # true answers a brand or category word with a redirect and no rows
    return {name: value for name, value in params.items() if value is not None}


def _module_can_answer(request):
    priced = request.get("from") is not None or request.get("to") is not None
    return request["pageIndex"] == 0 and not (priced and request.get("sortKey") in ("PRICE_ASC", "PRICE_DESC"))


def _from_module(site, kind, request, page_size, label):
    params = _module_params(request, page_size)
    category = params.pop("categoryId", None) if kind == "category" else None
    if kind == "category":
        params = dict(categoryId=category, **params)
    data = fetch.fetch_module(site, _MODULES[kind], params, label)
    if data is None:
        raise IdealoNotFound(f"{label} not found")
    return data


def _result(site, kind, request, page_size, label, category_id=None):
    """(the site's result dict, True when the page asked for is one the site
    does not serve, the page's html or None)."""
    try:
        link = fetch.fetch_browser_url(site, kind, request, category_id)
        if not link:
            raise IdealoNotFound(f"{label} not found")
        html, status = fetch.fetch_result_page(link, label)
    except IdealoUpstreamError:
        if not _module_can_answer(request):
            raise
        module_request = dict(request, categoryId=category_id) if category_id else request
        return _from_module(site, kind, module_request, page_size, label), False, None
    result, query = parsers.page_result(html)
    if result is None:
        if status == 404:
            raise IdealoNotFound(f"{label} not found")
        if parsers.parse_category_overview(html, site) is not None:
            raise IdealoBadRequest(
                f"Category {category_id} is a group of categories and lists no products itself: "
                f"list its children with /idealo/categories/list?category={category_id}.")
        raise IdealoUpstreamError(f"{label}: the page carries no result")
    if status == 404 and kind == "category" and not request.get("query") and not result.get("items"):
        raise IdealoNotFound(f"{label} not found")
    return result, parsers.page_index_of(query) != request["pageIndex"], html


def _listing(site, kind, request, page_size, label, category_id=None, lead=None, keep=()):
    """One page of a result list, in the shape every list endpoint answers.
    `title` (the list's heading) and `brand` say something only on a category
    and on a brand list: an endpoint names the ones it keeps."""
    result, out_of_range, html = _result(site, kind, request, page_size, label, category_id)
    parsed = parsers.parse_result(result, site)
    for name in ("title", "brand"):
        if name not in keep:
            parsed.pop(name)
    total = parsed.pop("total_count")
    items = [] if out_of_range else parsed.pop("items")
    parsed.pop("items", None)
    reachable = min(total or 0, MAX_ROWS + page_size - 1 - (MAX_ROWS - 1) % page_size)
    return {
        **(lead or {}),
        **parsed,
        "products": items,
        "pagination": {"page": request["pageIndex"] + 1, "items_per_page": page_size,
                       "total_pages": math.ceil(reachable / page_size) if total is not None else None,
                       "total_count": total},
    }, html


def _states(in_stock=None, deals=None, only_new=None):
    states = {"onlyAvailable": in_stock, "onlyNew": only_new}
    if deals:
        states[refs.DEALS[deals]] = True
    return states


def _products_search(country, query, category, brand, shop, sort, price_min, price_max, in_stock, deals, page):
    site = refs.site(country)
    request = _request(page, query=query, sort=refs.SEARCH_SORTS[sort], price_min=price_min, price_max=price_max,
                       category=category, brand=brand, shop=shop, **_states(in_stock, deals))
    answer, _ = _listing(site, "search", request, SEARCH_PAGE_SIZE, f"search {query!r}",
                         lead={"query": query, "country": country})
    return answer


def products_search(**data):
    return cached_call("idealo.products_search", data, _products_search, ttl.LIST_CACHE)


def _category_products(country, category, query, filters, sort, price_min, price_max, only_new, in_stock, deals, page):
    site = refs.site(country)
    request = _request(page, query=query, sort=refs.SORTS[sort], price_min=price_min, price_max=price_max,
                       filters=filters, **_states(in_stock, deals, only_new))
    answer, html = _listing(site, "category", request, CATEGORY_PAGE_SIZE, f"category {category}",
                            category_id=category, lead={"category_id": category, "country": country}, keep=("title",))
    answer = {"category_id": category, "category_name": answer.pop("title"),
              "category_path": parsers.page_path(html) if html else [], **answer}
    return answer


def categories_products(**data):
    return cached_call("idealo.categories_products", data, _category_products, ttl.LIST_CACHE)


def _brand_products(country, brand, query, category, sort, price_min, price_max, in_stock, deals, page):
    site = refs.site(country)
    request = _request(page, query=query, sort=refs.SEARCH_SORTS[sort], price_min=price_min, price_max=price_max,
                       category=category, brand=brand, **_states(in_stock, deals))
    answer, _ = _listing(site, "search", request, SEARCH_PAGE_SIZE, f"brand {brand}",
                         lead={"brand_id": brand, "country": country}, keep=("brand",))
    named = answer.pop("brand") or {}
    chosen = next((f["name"] for f in answer["applied_filters"] if f["id"] == brand), None)   # the page names it there
    answer = {"brand_id": brand, "brand_name": named.get("name") or chosen, "brand_logo": named.get("logo"), **answer}
    if answer["pagination"]["total_count"] == 0 and not answer["brand_name"] and not (query or category or deals or in_stock
                                                                                 or price_min or price_max):
        raise IdealoNotFound(f"brand {brand} not found")
    return answer


def brands_products(**data):
    return cached_call("idealo.brands_products", data, _brand_products, ttl.LIST_CACHE)


def _shop_products(country, shop, query, sort, price_min, price_max, in_stock, deals, page):
    site = refs.site(country)
    request = _request(page, query=query, sort=refs.SEARCH_SORTS[sort], price_min=price_min, price_max=price_max,
                       shop=shop, **_states(in_stock, deals))
    answer, _ = _listing(site, "search", request, SEARCH_PAGE_SIZE, f"products of shop {shop}",
                         lead={"shop_id": shop, "country": country})
    if answer["pagination"]["total_count"] == 0 and not (query or deals or in_stock or price_min or price_max):
        raise IdealoNotFound(f"shop {shop} not found, or it lists nothing on {refs.site(country).host[4:]}")
    return answer


def shops_products(**data):
    return cached_call("idealo.shops_products", data, _shop_products, ttl.LIST_CACHE)


def _deals_list(country, category, discount_min, short_term, sort, price_min, price_max, page):
    site = refs.site(country)
    states = {"onlyShortTermBargain": True} if short_term else {"onlyBargain": True}
    request = _request(page, sort=refs.SEARCH_SORTS[sort], price_min=price_min, price_max=price_max,
                       category=category, discount_min=discount_min, **states)
    answer, _ = _listing(site, "deals", request, SEARCH_PAGE_SIZE, "deals",
                         lead={"category_id": category, "country": country})
    return answer


def deals_list(**data):
    return cached_call("idealo.deals_list", data, _deals_list, ttl.LIST_CACHE)


def _category_filters(country, category):
    site = refs.site(country)
    data = fetch.fetch_module(site, "searchResult", {"categoryId": category}, f"category {category}")
    if data is None:
        raise IdealoNotFound(f"category {category} not found, or it is a group of categories "
                             f"(see /idealo/categories/list?category={category})")
    filters = parsers.parse_filters(data, site)
    return {"category_id": category, "category_name": filters.pop("title"), "country": country, **filters}


def categories_filters(**data):
    return cached_call("idealo.categories_filters", data, _category_filters, ttl.FILTERS_CACHE)


# ---- categories --------------------------------------------------------------------

def _categories_list(country, category):
    site = refs.site(country)
    if not category:
        tree = parsers.parse_navigation(fetch.fetch_asset(site, "navigation/navigation"), site)
        return {"country": country, "category": None, "categories": tree}
    link = fetch.fetch_browser_url(site, "category", {"pageIndex": 0}, category)
    if not link:
        raise IdealoNotFound(f"category {category} not found")
    html, _ = fetch.fetch_page(link, f"category {category}")
    overview = parsers.parse_category_overview(html, site)
    if overview is None:
        result, _ = parsers.page_result(html)
        if result is None:
            raise IdealoUpstreamError(f"category {category}: the page carries neither a category list nor a result")
        path = parsers.page_path(html)
        name = path[-1]["name"] if path else parsers.parse_result(result, site)["title"]
        return {"country": country, "category": {"id": category, "name": name, "is_group": False, "path": path},
                "categories": []}
    return {"country": country,
            "category": {"id": category, "name": overview["name"], "is_group": True, "path": overview["path"]},
            "categories": overview["children"]}


def categories_list(**data):
    return cached_call("idealo.categories_list", data, _categories_list, ttl.CATEGORIES_CACHE)


# ---- products ----------------------------------------------------------------------

def _product_page(country, product):
    site = refs.site(country)
    html, final_link = fetch.fetch_product_page(site, product)
    return parsers.parse_product_page(html, site, final_link)


def _product_extra(country, product):
    return parsers.parse_product_details(fetch.fetch_product_details(refs.site(country), product))


def _product(country, product):
    key = {"country": country, "product": product}
    page = cached_call("idealo.product_page", key, _product_page, ttl.PRODUCT_PAGE_CACHE)
    extra = cached_call("idealo.product_extra", key, _product_extra, ttl.PRODUCT_DETAILS_CACHE)
    summary = extra["review_summary"] or {}
    return {
        "id": page["id"] or product,
        "country": country,
        "name": page["name"],
        "variant_name": page["variant_name"],
        "link": page["link"],
        "brand": page["brand"],
        "gtin": page["gtin"],
        "main_product_id": page["main_product_id"],
        "main_product_name": page["main_product_name"],
        "is_parent": page["is_parent"],
        "categories": page["categories"],
        "images": page["images"],
        "features": page["features"],
        "highlights": extra["highlights"],
        "energy_class": page["energy_class"],
        "rating": page["rating"] if page["rating"] is not None else summary.get("rating"),
        "review_count": page["review_count"] if page["review_count"] is not None else summary.get("review_count"),
        "review_summary": extra["review_summary"],
        "pricing": page["pricing"],
        "variant_options": page["variant_options"],
        "variants": page["variants"],
        "specifications": extra["specifications"],
        "pros": extra["pros"] or page["pros"],
        "cons": extra["cons"] or page["cons"],
        "questions": extra["questions"] or page["questions"],
        "test_reports": extra["test_reports"],
        "top_reviews": page["top_reviews"],
        "offers_total_count": page["offers_total_count"],
        "offers": page["offers"],
    }


def products_details(country, product):
    return _product(country, product)


def _gtin_product(country, gtin):
    site = refs.site(country)
    params = {"query": gtin, "itemsPerPage": SEARCH_PAGE_SIZE, "allowDelphi": "false"}
    data = fetch.fetch_module(site, "mainSearchResult", params, f"barcode {gtin}") or {}
    return {"product": parsers.gtin_hit(data)}


def products_lookup(country, gtin):
    found = cached_call("idealo.gtin", {"country": country, "gtin": gtin}, _gtin_product, ttl.GTIN_CACHE)
    if not found["product"]:
        raise IdealoNotFound(f"{refs.site(country).host[4:]} lists no product with the barcode {gtin}")
    return {"searched_gtin": gtin, **_product(country, found["product"])}


def _offers(country, product, page, sort, condition, in_stock, free_return):
    site = refs.site(country)
    include = (2 if condition == "used" else 0) | (64 if in_stock else 0) | (262144 if free_return else 0)
    exclude = 2060 if condition == "used" else 0      # the "used" button's own pair (2 / 2060)
    start = (page - 1) * OFFERS_PAGE_SIZE
    parsed = parsers.parse_offers(fetch.fetch_offers(site, product, start, sort, include, exclude), site)
    total = parsed["total_count"]
    offers = parsed["offers"]
    if total is not None and start >= total:
        offers = []         # past the end the site answers the first 20 again
    elif total is None and page > 1 and not parsed["has_more"] and offers and offers[0]["position"] == 1:
        offers = []
    return {
        "product_id": product,
        "country": country,
        "condition": condition,
        "offers": offers,
        "pagination": {"page": page, "items_per_page": OFFERS_PAGE_SIZE,
                       "total_pages": math.ceil(total / OFFERS_PAGE_SIZE) if total is not None else None,
                       "total_count": total, "has_next": parsed["has_more"] and bool(offers)},
    }


def products_offers(**data):
    return cached_call("idealo.products_offers", data, _offers, ttl.OFFERS_CACHE)


def _reviews(country, product, page, sort, rating):
    data = fetch.fetch_reviews(refs.site(country), product, page - 1, sort, rating)
    reviews, total = parsers.parse_reviews(data) if data else ([], 0)
    return {
        "product_id": product,
        "country": country,
        "reviews": reviews,
        "pagination": {"page": page, "items_per_page": REVIEWS_PAGE_SIZE,
                       "total_pages": math.ceil((total or 0) / REVIEWS_PAGE_SIZE), "total_count": total or 0},
    }


def products_reviews(**data):
    return cached_call("idealo.products_reviews", data, _reviews, ttl.REVIEWS_CACHE)


def _price_history(country, product, period):
    site = refs.site(country)
    history = parsers.parse_history(fetch.fetch_history(site, product, period))
    return {"product_id": product, "country": country, "period": period.lower(), "currency": site.currency, **history}


def products_price_history(**data):
    return cached_call("idealo.products_price_history", data, _price_history, ttl.PRICE_HISTORY_CACHE)


def _international_prices(country, product):
    site = refs.site(country)
    prices = parsers.parse_international_prices(fetch.fetch_international_prices(site, product), site)
    return {"product_id": product, "country": country, "currency": site.currency, "prices": prices}


def products_international_prices(**data):
    return cached_call("idealo.products_international_prices", data, _international_prices,
                       ttl.INTERNATIONAL_PRICES_CACHE)


def _bulk(country, products):
    site = refs.site(country)
    rows = [parsers.parse_item(item, site) for item in fetch.fetch_items(site, products).get("items") or []
            if isinstance(item, dict)]
    found = {row["id"] for row in rows}
    return {"country": country, "products": rows, "not_found": [p for p in products if p not in found]}


def products_bulk(**data):
    return cached_call("idealo.products_bulk", data, _bulk, ttl.BULK_CACHE)


def _suggestions(country, query, limit):
    rows = parsers.parse_suggestions(fetch.fetch_suggestions(refs.site(country), query, limit))[:limit]
    return {"query": query, "country": country, "suggestions": rows}


def products_suggestions(**data):
    return cached_call("idealo.products_suggestions", data, _suggestions, ttl.SUGGESTIONS_CACHE)


# ---- shops -------------------------------------------------------------------------

def _shop_page(shop, page, oldest_first):
    html = fetch.fetch_shop_page(shop, page - 1, oldest_first)
    reviews, paging = parsers.parse_shop_reviews(html)
    return {"shop": parsers.parse_shop(html, shop), "reviews": reviews, "paging": paging}


def _shop(shop, page=1, sort="newest"):
    return cached_call("idealo.shop_page", {"shop": shop, "page": page, "sort": sort},
                       lambda shop, page, sort: _shop_page(shop, page, sort == "oldest"),
                       ttl.SHOP_CACHE if page == 1 and sort == "newest" else ttl.SHOP_REVIEWS_CACHE)


def shops_details(shop):
    return _shop(shop)["shop"]


def shops_reviews(shop, page, sort):
    record = _shop(shop, page, sort)
    total = record["shop"]["review_count"]
    paging = record["paging"]
    return {
        "shop_id": shop,
        "shop_name": record["shop"]["name"],
        "sort": sort,
        "reviews": record["reviews"],
        "pagination": {"page": page, "items_per_page": SHOP_REVIEWS_PAGE_SIZE,
                       "total_pages": paging["total_pages"] if paging["total_pages"] is not None
                       else (math.ceil(total / SHOP_REVIEWS_PAGE_SIZE) if total is not None else None),
                       "total_count": paging["total_count"] if paging["total_count"] is not None else total},
    }


# ---- trending searches -------------------------------------------------------------

def _trending(country):
    site = refs.site(country)
    rows = parsers.parse_trending(fetch.fetch_asset(site, "trending-searches/trending_searches"))
    return {"country": country, "searches": rows}


def searches_trending(**data):
    return cached_call("idealo.searches_trending", data, _trending, ttl.TRENDING_CACHE)
