"""HTML / JSON -> clean dicts for every /idealo/* endpoint. Pure functions, no I/O.

Fixtures (idealo/fixtures/, captured 2026-11-28 and 2026-12-02 from
www.idealo.de unless the name says another country):

  result pages     search_page_lego_p3.html.gz, category_page_19116_p2_filters.html.gz,
                   brand_page_11880_p2.html.gz, deals_page_past_end.html.gz,
                   uk_category_page_19116_p2.html.gz
  search modules   lookup_gtin_hit.json, lookup_gtin_miss.json.gz, search_no_result.json,
                   brand_not_found.json, category_19116_module.json.gz
  products         product_variant.html.gz, product_parent.html.gz, product_sparse.html.gz,
                   product_details_*.json, items_20.json, items_unknown_and_offer.json
  offers           offers_first.html.gz, offers_last.html.gz, offers_used.html.gz,
                   offers_none.html, uk_offers.html.gz
  reviews          reviews_page_1.json, reviews_past_end.json, uk_reviews.json
  price history    history_3m.json, history_sparse.json
  elsewhere        international_prices.html, suggestions_*.json, navigation_de.json,
                   category_group_30311.html.gz, trending_de.json, shop_*.html.gz

What the site writes its own way:
  * a row of a result list is a PRODUCT (a numeric id, a product page, many
    shops) or an OFFER (one shop's listing without a product page: its id is
    a 32-hex offer key and its `href` an encrypted token, not a link);
  * money: `rawPrice` is a number in the site's currency, the price chart
    counts in cents, every other price is text in the country's notation
    ("1.314,24 €", "£421.49");
  * `roundedRating` is a share of 100 (90 = 4.5 stars), a test grade is a
    German school grade (1 is best);
  * dates: ISO in reviews, "22.11.2026 08:00" in offers and test reports,
    [year, month, day] in the price chart.
"""
import base64
import json
import re
from html import unescape
from urllib.parse import parse_qs, urljoin, urlsplit

from bs4 import BeautifulSoup

from idealo import refs
from scraper_utils import flight
from scraper_utils.dates import day_first_date, iso_datetime, iso_day
from scraper_utils.links import website_of
from scraper_utils.text import clean, multiline, plain
from scraper_utils.values import amount, as_dict, as_list, decimal_comma_number, first_float, g, number, rating
from scraper_utils.values import to_int_round as to_int

SOFT_HYPHEN = "­"
_OFFER_KEY = re.compile(r"^[0-9a-f]{32}$")
_DIGITS = re.compile(r"\d+")


# ---- small helpers -----------------------------------------------------------------

def text(value):
    """Plain text: tags and entities gone, soft hyphens and zero-width breaks
    removed, whitespace collapsed; None for nothing."""
    if value is None:
        return None
    if not isinstance(value, str):
        value = str(value)
    return plain(value.replace(SOFT_HYPHEN, "").replace("​", ""))


def node_text(node):
    return text(node.get_text(" ", strip=True)) if node is not None else None


def money(value, site):
    """A price the site wrote as text -> a number in the site's currency
    ("1.314,24 €" -> 1314.24, "£421.49" -> 421.49)."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return amount(value)
    if not isinstance(value, str) or not _DIGITS.search(value):
        return None
    cleaned = value.replace("\xa0", " ")
    return amount(first_float(cleaned) if site.currency == "GBP" else decimal_comma_number(cleaned))


def absolute(link, site):
    """A link of the page as an absolute one ('//cdn…' and '/path' included); None for nothing."""
    link = clean(link)
    if not link or link.startswith(("javascript:", "#")):
        return None
    if link.startswith("//"):
        return "https:" + link
    return urljoin(site.origin + "/", link)


def stars(share):
    """The site's 0-100 rating share -> 0-5 stars (90 -> 4.5)."""
    value = number(share)
    return rating(value / 20) if value else None


def grade(value):
    """A German test grade as text ('1,5') -> 1.5."""
    value = decimal_comma_number(value) if isinstance(value, str) else number(value)
    return value if value else None


def initial_data(html, name):
    """The value a result page assigns to window.csr.initialData['<name>']:
    a base64 JSON text (the search result), or a plain value. None when the
    page has none."""
    match = re.search(r"window\.(?:csr|phx)\.initialData\['" + re.escape(name) + r"'\]\s*=\s*", html or "")
    if not match:
        return None
    try:
        value, _ = json.JSONDecoder().raw_decode(html[match.end():match.end() + 4_000_000])
    except ValueError:
        return None
    if isinstance(value, str) and value.startswith("eyJ"):
        try:
            return json.loads(base64.b64decode(value).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None
    return value


def module_props(html, name):
    """The props of one of a page's modules (window.csr.initialData['<name>']
    = {"encodedProps": base64 JSON}); None when the page has no such module."""
    module = initial_data(html, name)
    encoded = module.get("encodedProps") if isinstance(module, dict) else None
    if not isinstance(encoded, str):
        return None
    try:
        props = json.loads(base64.b64decode(encoded).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    return props if isinstance(props, dict) else None


def page_path(html):
    """The category path a category page shows (its breadcrumb): [{id, name, link}]."""
    props = module_props(html, "breadcrumbModule") or {}
    return [{"id": clean(item.get("categoryId")), "name": text(item.get("label")), "link": clean(item.get("url"))}
            for item in as_list(props.get("items")) if isinstance(item, dict) and item.get("categoryId")]


def ld_blocks(soup):
    """Every ld+json object of a page, in order."""
    blocks = []
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or script.get_text() or "")
        except ValueError:
            continue
        blocks.extend(data if isinstance(data, list) else [data])
    return [block for block in blocks if isinstance(block, dict)]


def _ld(blocks, kind, having=None):
    for block in blocks:
        if block.get("@type") == kind and (having is None or having in block):
            return block
    return {}


# ---- result lists (search, category, brand, shop, deals) ---------------------------

def page_result(html):
    """A result page -> (the search result dict, the query of the JSON call
    the page itself was built from). (None, None) for a page without one."""
    result = initial_data(html, "searchResult")
    data_url = initial_data(html, "searchResultDataUrl")
    query = urlsplit(data_url).query if isinstance(data_url, str) else None
    return (result if isinstance(result, dict) else None), query


def page_index_of(query):
    """The 0-based page a result page was built for (its own JSON query)."""
    return to_int(g(parse_qs(query or ""), "pageIndex", 0)) or 0


def _unit_price(value, site):
    """The price per unit as the site writes it -> (amount, unit):
    '555,00 €/Liter' -> (555, 'Liter'), '11.75 EUR / 1 Stück' -> (11.75, '1 Stück')."""
    value = clean(value)
    if not value:
        return None, None
    price, _, unit = value.partition("/")
    plain_number = re.match(r"^\s*(\d+(?:\.\d+)?)\s*[A-Z]{3}\s*$", price)
    return (amount(number(plain_number.group(1))) if plain_number else money(price, site)), clean(unit)


def _shipping_by_payment(costs, site):
    return [{"payment_method": name.replace("_", " ").title(), "shipping_cost": money(cost, site)}
            for name, cost in as_dict(costs).items()] or None


def parse_item(item, site):
    """One row of a result list (or of the bulk call): a product or a single-shop offer."""
    item_id = clean(item.get("id"))
    is_offer = item.get("type") == "OFFER" or bool(item_id and _OFFER_KEY.match(item_id))
    offer, shop, deal = as_dict(item.get("offerInfo")), as_dict(item.get("shopInfo")), as_dict(item.get("bargainInfo"))
    energy = as_dict(g(item, "energyInfo", "imageInfo"))
    unit_price, unit = _unit_price(offer.get("formattedBasePrice"), site)
    shop_id = clean(shop.get("shopId"))
    link = clean(item.get("href"))
    return {
        "id": item_id,
        "kind": "offer" if is_offer else "product",
        "title": text(item.get("title")),
        # an offer has no page of its own; a product's link is rebuilt when the site sends a token in its place
        "link": link if link and link.startswith("http") else (None if is_offer or not item_id else site.product_link(item_id)),
        "image": absolute(item.get("imageUrl"), site),
        "category_id": clean(item.get("categoryId")),
        "main_product_id": clean(item.get("mainProductId")),
        "subtitle": text(item.get("subheading")),
        "features": [value for value in (text(v) for v in as_list(item.get("characteristics"))) if value],
        "price": money(item.get("rawPrice"), site) if item.get("rawPrice") is not None
        else money(offer.get("formattedPrice"), site),
        "currency": site.currency,
        "unit_price": unit_price,
        "unit": unit,
        "offer_count": to_int(offer.get("offerCount")),
        "is_used_only": offer.get("usedOnly") if isinstance(offer.get("usedOnly"), bool) else None,
        "rating": stars(item.get("roundedRating")),
        "review_count": to_int(item.get("userReviewCount")),
        "test_grade": grade(item.get("formattedTestRating")),
        "is_bestseller": bool(item.get("isBestseller")),
        "bestseller_rank": to_int(g(item, "bestsellerInfo", "rank")),
        "has_pros_and_cons": item.get("hasProsAndCons") if isinstance(item.get("hasProsAndCons"), bool) else None,
        "deal": {"saving_percent": number(deal.get("saving")),
                 "is_short_term": bool(deal.get("isShortTerm"))} if deal else None,
        "energy_label": {"efficiency_class": clean(energy.get("efficiencyClass")),
                         "image": absolute(energy.get("labelUrl"), site)} if energy else None,
        "voucher": {"code": clean(item.get("voucherCode")),
                    "terms": text(item.get("voucherDisclaimer"))} if item.get("voucherCode") else None,
        "cheapest_offer": {
            "offer_id": clean(item.get("offerId")),
            "click_out_link": absolute(offer.get("leadoutHref"), site),
            "shipping_cost": money(shop.get("shippingCosts"), site),
            "is_free_shipping": shop.get("shippingIsFreeOfCharge")
            if isinstance(shop.get("shippingIsFreeOfCharge"), bool) else None,
            "shipping_note": text(shop.get("shippingComment")),
            "shipping_by_payment": _shipping_by_payment(shop.get("shippingCostsMap"), site),
            "delivery_time": text(shop.get("deliveryInformation")),
            "delivery_speed": _speed(shop.get("deliveryStatus")),
            "has_free_return": shop.get("freeReturnShipping") if isinstance(shop.get("freeReturnShipping"), bool) else None,
            "free_return_days": to_int(shop.get("freeReturnDays")),
            "updated_at": _day_first_datetime(item.get("lastUpdated")),
            "shop": {"id": shop_id, "name": text(shop.get("shopName")),
                     "link": refs.shop_link(shop_id) if shop_id else None,
                     "logo": absolute(shop.get("shopImageUrl"), site),
                     "is_marketplace_seller": bool(shop.get("isMerchant"))},
        } if (offer or shop) else None,
        "similar_looking": [{"id": clean(v.get("itemId")), "kind": (clean(v.get("type")) or "").lower() or None,
                             "score": number(v.get("score"))}
                            for v in as_list(item.get("visualSearchItems")) if isinstance(v, dict)],
    }


def _speed(value):
    """The site's delivery class of an offer: 'short' | 'medium' | 'long'; None when it gives none."""
    value = (clean(value) or "").lower()
    return value if value and value != "unknown" else None


def _day_first_datetime(value):
    """'22.11.2026 08:00' -> '2026-11-22T08:00' (the site's own clock, no zone given); a bare date -> the date."""
    value = clean(value)
    if not value:
        return None
    day = day_first_date(value.split(" ")[0])
    clock = re.search(r"\b(\d{1,2}):(\d{2})\b", value)
    return f"{day}T{int(clock.group(1)):02d}:{clock.group(2)}" if day and clock else day


def parse_result(data, site):
    """A search result (from a result page or a JSON module) -> its rows and
    everything the site says about the list."""
    data = as_dict(data)
    meta = as_dict(data.get("metadata"))
    search = as_dict(meta.get("search"))
    changes = as_dict(search.get("searchModifications"))
    entity = as_dict(search.get("entityInfo"))
    chosen = as_dict(g(data, "priceRanges", "selectedRange"))
    span = as_dict(g(data, "priceRanges", "dynamicRange"))
    return {
        "title": text(g(meta, "titleInfo", "baseTitle")),
        "total_count": to_int(search.get("resultCount")),
        "product_count": to_int(search.get("productCount")),
        "single_offer_count": to_int(search.get("offerCount")),
        "tested_product_count": to_int(search.get("productsWithTestCount")),
        "most_relevant_category_id": clean(search.get("mostRelevantCategoryId")),
        "is_loosened_search": search.get("autoSearchFallback") == "RELAXED" or "RELAXATION" in as_list(changes.get("modifiers")),
        "brand": {"name": text(entity.get("name")), "logo": absolute(entity.get("logoUrl"), site)}
        if entity.get("type") == "MANUFACTURER" and entity.get("name") else None,
        "applied_filters": [{"id": clean(f.get("id")), "group": text(f.get("group")),
                             "name": text(f.get("name") or f.get("label"))}
                            for f in as_list(data.get("selectedFilters")) if isinstance(f, dict)],
        "applied_price_range": {"min": number(chosen.get("fromPrice")), "max": number(chosen.get("toPrice"))}
        if chosen else None,
        "price_range": {"min": number(span.get("fromPrice")), "max": number(span.get("toPrice"))}
        if span.get("toPrice") else None,
        "price_bands": [{"min": number(band.get("fromPrice")), "max": number(band.get("toPrice")),
                         "count": to_int(band.get("hits"))}
                        for band in as_list(g(data, "priceRanges", "ranges")) if isinstance(band, dict)],
        "categories": [{"id": clean(c.get("id")), "name": text(c.get("name")), "count": to_int(c.get("count")),
                        "image": absolute(c.get("productImageUrl"), site)}
                       for c in as_list(data.get("categoryFilters")) if isinstance(c, dict)],
        "related_searches": [value for value in (text(q.get("title")) for q in as_list(data.get("relatedQueries"))
                                                 if isinstance(q, dict)) if value],
        "items": [parse_item(item, site) for item in as_list(data.get("items")) if isinstance(item, dict)],
    }


def gtin_hit(data):
    """The product id a barcode search resolved to, or None: the site marks a
    hit with the PRODUCT_REDIRECT modifier (an unknown barcode comes back as
    an ordinary text search with unrelated rows)."""
    changes = as_dict(g(data, "metadata", "search", "searchModifications"))
    if "PRODUCT_REDIRECT" not in as_list(changes.get("modifiers")):
        return None
    try:
        return refs.resolve_product(clean(changes.get("redirectUrl")) or "")
    except ValueError:
        first = g(data, "items", 0, "id")
        return clean(first) if first and str(first).isdigit() else None


def _filter(entry, site):
    return {"id": clean(entry.get("id")), "name": text(entry.get("name")),
            "count": to_int(entry.get("hits") if entry.get("hits") is not None else entry.get("count"))}


def parse_filters(data, site):
    """Everything a category can be narrowed by: its filter groups (ids for
    the `filters` param), price bands, states and the sorts it offers."""
    data = as_dict(data)
    meta = as_dict(data.get("metadata"))
    span = as_dict(g(data, "priceRanges", "dynamicRange"))
    states = {"FAST_DELIVERABLE": "in_stock", "EXCLUDE_USED": "only_new", "BARGAIN": "deals",
              "SHORT_TERM_BARGAIN": "short_term_deals"}
    sorts = {token: name for name, token in refs.SEARCH_SORTS.items() if token}
    return {
        "title": text(g(meta, "titleInfo", "baseTitle")),
        "total_count": to_int(g(meta, "search", "resultCount")),
        "filter_groups": [{"id": clean(group.get("id")), "name": text(group.get("name")),
                           "filters": [_filter(f, site) for f in as_list(group.get("filters")) if isinstance(f, dict)],
                           "popular_filter_ids": [clean(f.get("id")) for f in as_list(group.get("popularFilters"))
                                                  if isinstance(f, dict)]}
                          for group in as_list(data.get("filterGroups")) if isinstance(group, dict)],
        "quick_filters": [dict(_filter(f, site), image=absolute(f.get("productImageUrl"), site))
                          for f in as_list(data.get("quickFilters")) if isinstance(f, dict)],
        "price_range": {"min": number(span.get("fromPrice")), "max": number(span.get("toPrice"))}
        if span.get("toPrice") else None,
        "price_bands": [{"min": number(band.get("fromPrice")), "max": number(band.get("toPrice")),
                         "count": to_int(band.get("hits"))}
                        for band in as_list(g(data, "priceRanges", "ranges")) if isinstance(band, dict)],
        "states": [{"name": states[token], "count": to_int(as_dict(value).get("hits"))}
                   for token, value in as_dict(data.get("itemStates")).items() if token in states],
        "sorts": ["relevance"] + sorted(sorts[token] for token in as_dict(meta.get("sorting")) if token in sorts),
    }


# ---- offers (the product page's rows and the offer list fragment) -------------------

_DELIVERY_DATE = re.compile(r"(\d{1,2})\.(\d{1,2})\.(\d{4})?")
_SHOP_PLACE = re.compile(r"\s+-\s+(?:Shop aus|Shop from|Boutique de|Negozio di|Tienda de)\s+(.+)$", re.I)
_RETURN_DAYS = re.compile(r"(\d+)")


def _row_json(row, name):
    """The JSON object inside one of a row's data-* attributes ('' and junk -> {})."""
    raw = row.get(name) or ""
    start = raw.find("{")
    if start < 0:
        return {}
    try:
        return as_dict(json.loads(unescape(raw[start:])))
    except ValueError:
        return {}


def _delivery_dates(row):
    """(earliest, latest) ISO dates of an offer's delivery window, read from
    the one place the page writes it with its year ('Do. 03.12.–Fr. 04.12.2026')."""
    link = row.get("data-error-reporting-overlay-url") or ""
    window = g(parse_qs(urlsplit(unescape(link)).query), "deliveryTime", 0) or ""
    found = _DELIVERY_DATE.findall(window)
    year = next((y for _, _, y in reversed(found) if y), None)
    if not found or not year:
        return None, None
    dates = []
    for day, month, own_year in found:
        this_year = int(own_year or year)
        if not own_year and int(month) > int(found[-1][1]):     # 'Di. 29.12.–Mo. 04.01.2027': the first is the year before
            this_year -= 1
        dates.append(f"{this_year:04d}-{int(month):02d}-{int(day):02d}")
    return (dates[0] if len(dates) > 1 else None), dates[-1]


def parse_offer(row, site):
    """One offer row -> a clean offer."""
    click = _row_json(row, "data-trx-click-data")
    sale = _row_json(row, "data-mtrx-click")
    sold = as_dict(g(sale, "products", 0))
    leadout = row.select_one("a.productOffers-listItemOfferPrice, a.productOffers-listItemOfferCtaLeadout, "
                             "a.productOffers-listItemOfferLink")
    link = absolute(leadout.get("href"), site) if leadout is not None else None
    link_query = parse_qs(urlsplit(link).query) if link else {}
    price = number(sold.get("price")) or number(g(link_query, "price", 0))
    if price is None:
        price = money(node_text(row.select_one(".productOffers-listItemOfferPrice")), site)
    shipping = row.select_one(".productOffers-listItemOfferShippingDetails")
    shipping_text = text(shipping.get("title") or shipping.get_text(" ", strip=True)) if shipping is not None else None
    total = money(shipping_text, site) if shipping_text else None
    logo_link = row.select_one("a.productOffers-listItemOfferShopV2LogoLink")
    full_name = text(logo_link.get("data-shop-name")) if logo_link is not None else None
    place = _SHOP_PLACE.search(full_name or "")
    logo = row.select_one("img.productOffers-listItemOfferShopV2LogoImage")
    shop_id = clean(click.get("shop_id")) or clean(g(link_query, "sid", 0))
    stars_node = row.select_one(".productOffers-listItemOfferShopV2Stars b, a.productOffers-listItemOfferShopV2StarsLink b")
    sold_through = row.select_one(".productOffers-listItemOfferShopV2MarketPlaceSoldThrough")
    seller = sold_through.find_next("a") if sold_through is not None else None
    payments = [text(node.get("title")) for node in row.select(".productOffers-listItemOfferShippingDetailsRightItem")]
    returns = next((value for value in (node_text(node) for node in row.select("span"))
                    if value and re.search(r"Rücksendung|[Rr]eturn|[Rr]etour|[Rr]eso|[Dd]evoluci", value)), None)
    earliest, latest = _delivery_dates(row)
    position = to_int(click.get("offer_position"))
    title = row.select_one(".productOffers-listItemTitleInner")
    return {
        "position": position + 1 if position is not None else to_int(g(link_query, "pos", 0)),
        "offer_id": clean(click.get("offer_key")) or clean(g(link_query, "offerKey", 0)),
        "product_id": clean(sold.get("id")),
        "product_name": text(sold.get("name")),
        "title": text(title.get("title") or title.get_text(" ", strip=True)) if title is not None else None,
        "condition": node_text(row.select_one(".productOffers-listItemUsedOfferCondition")),
        "price": amount(price),
        "total_price": total if total is not None and price is not None and total >= price else None,
        "shipping_cost": amount(total - price) if total is not None and price is not None and total >= price else None,
        "currency": site.currency,
        "shipping_text": shipping_text,
        "badges": [value for value in (node_text(node) for node in row.select(
            ".productOffers-listItemOfferBestTotalPrice, .productOffers-listItemOfferInfoTag")) if value],
        "payment_methods": list(dict.fromkeys(value for value in payments if value)),
        "delivery": {
            "text": node_text(row.select_one(".productOffers-listItemOfferDeliveryStatusDatesRange"))
            or node_text(row.select_one(".productOffers-listItemOfferDeliveryStatus")),
            "earliest_date": earliest,
            "latest_date": latest,
            "carriers": list(dict.fromkeys(value for value in (
                node_text(node) for node in row.select(".productOffers-listItemOfferGreyBadge")) if value)),
        },
        "free_return_days": to_int(_RETURN_DAYS.search(returns).group(1)) if returns and _RETURN_DAYS.search(returns) else None,
        "has_free_return": bool(returns),
        "has_authorised_dealer_badge": bool(click.get("authorised_badge_available")),
        "shop": {
            "id": shop_id,
            "name": text(sale.get("shop_name")) or (_SHOP_PLACE.sub("", full_name) if full_name else None),
            "location": text(place.group(1)) if place else None,
            "link": refs.shop_link(shop_id) if shop_id else None,
            "logo": absolute(logo.get("data-shop-logo") or logo.get("src"), site) if logo is not None else None,
            "rating": rating(first_float((node_text(stars_node) or "").replace(",", "."))) if stars_node is not None else None,
            "rating_count": to_int(node_text(row.select_one(".productOffers-listItemOfferShopV2NORatings--numberOfRatings"))),
            "is_marketplace_seller": row.select_one(".productOffers-listItemOfferShopV2MarketPlace") is not None,
            "sold_by": text(seller.get("title") or seller.get_text(" ", strip=True)) if seller is not None else None,
        },
        "click_out_link": link,
    }


def parse_offers(html, site):
    """An offer list (the fragment, or the rows a product page carries) ->
    {offers, total_count, has_more}. `has_more`: the site names a next call."""
    soup = html if isinstance(html, BeautifulSoup) else BeautifulSoup(html or "", "lxml")
    rows = soup.select("li.productOffers-listItem")
    offers = [parse_offer(row, site) for row in rows if row.get("data-trx-click-data") or row.get("data-mtrx-click")]
    total, has_more = None, False
    for row in rows:
        if row.get("data-total-offer-count"):
            total = to_int(row.get("data-total-offer-count"))
        if '"loadMore"' in (row.get("data-hyperlinks") or ""):
            has_more = True
    return {"offers": offers, "total_count": total, "has_more": has_more}


# ---- product -----------------------------------------------------------------------

def _id_of_link(link):
    try:
        return refs.resolve_product(link or "")
    except ValueError:
        return None


def _category_id(link):
    try:
        return refs.resolve_category("https://www.idealo.de" + link if (link or "").startswith("/") else (link or ""))
    except ValueError:
        return None


def _variant(entry, site):
    offers = as_dict(entry.get("offers"))
    link = clean(entry.get("url") or entry.get("@id"))
    return {"id": _id_of_link(link), "name": text(entry.get("name")), "gtin": clean(entry.get("sku")),
            "link": link, "image": absolute(g(as_list(entry.get("image")), 0), site),
            "price_min": amount(number(offers.get("lowPrice"))), "price_max": amount(number(offers.get("highPrice"))),
            "offer_count": to_int(offers.get("offerCount")),
            "is_in_stock": "InStock" in (offers.get("availability") or "") if offers.get("availability") else None}


def _notes(notes):
    """The entries of an ld+json ItemList of notes, as plain text."""
    return [v for v in (text(as_dict(e).get("name")) for e in as_list(as_dict(notes).get("itemListElement"))) if v]


def parse_product_page(html, site, final_link=None):
    """The product page -> the product, its variants and the offers it shows
    (the first 20). A product with variants is a parent: it has no barcode of
    its own, each variant has one."""
    soup = BeautifulSoup(html or "", "lxml")
    blocks = ld_blocks(soup)
    product = _ld(blocks, "Product", "offers") or _ld(blocks, "Product")
    group = _ld(blocks, "ProductGroup")
    price = as_dict(product.get("offers"))
    link = clean(product.get("url")) or final_link
    product_id = _id_of_link(link) or _id_of_link(final_link)
    variants = [_variant(v, site) for v in as_list(group.get("hasVariant")) if isinstance(v, dict)]
    if len(variants) == 1 and variants[0]["id"] == product_id:
        variants = []           # a product without variants lists itself as its only one
    group_id = clean(group.get("productGroupID"))
    gtin = clean(product.get("gtin")) or next((v["gtin"] for v in variants if v["id"] == product_id), None)
    title = node_text(soup.select_one(".oopStage-title")) or text(product.get("name"))
    group_name = text(group.get("name")) or text(product.get("name"))
    crumbs = [{"id": _category_id(a.get("href")), "name": node_text(a)}
              for a in soup.select("[class*=breadcrumb] a") if "Category" in (a.get("href") or "") or "/cat/" in (a.get("href") or "") or "/pcat/" in (a.get("href") or "")]
    conditions = {}
    for button in soup.select("[id^=oopStage-conditionButton-]"):
        conditions[button.get("id").rsplit("-", 1)[-1]] = money(
            node_text(button.select_one(".oopStage-conditionButton-wrapper-text-price")), site)
    options = []
    for block in soup.select(".oopStage-deltaFilter"):
        name = (node_text(block.select_one(".oopStage-deltaFilterLabel")) or "").rstrip(":").strip()
        values = list(dict.fromkeys(v for v in (node_text(b) for b in block.select(".async-delta-button")) if v))
        if name and values:
            options.append({"name": name, "values": values})
    energy = soup.select_one(".oopStage-productInfoEnergyLabel [title], .energy-label-overlay-link")
    energy_class = (text(energy.get("title")) or "").rsplit(":", 1)[-1].strip() if energy is not None else None
    score = as_dict(product.get("aggregateRating"))
    listed = parse_offers(soup, site)
    verdict = as_dict(_ld(blocks, "Product", "review").get("review")) if not isinstance(
        _ld(blocks, "Product", "review").get("review"), list) else {}
    for block in blocks:        # the block with idealo's own verdict: review is one object with the notes
        if block.get("@type") == "Product" and isinstance(block.get("review"), dict):
            verdict = block["review"]
    faq = _ld(blocks, "FAQPage")
    condition = (price.get("itemCondition") or "").rsplit("/", 1)[-1].replace("Condition", "").lower() or None
    return {
        "id": product_id,
        "name": title,
        "variant_name": node_text(soup.select_one(".oopStage-variantTitle")),
        "link": link,
        "brand": text(g(product, "brand", "name")),
        "gtin": gtin,
        "main_product_id": group_id if group_id and group_id != product_id else None,
        "main_product_name": group_name if group_id and group_id != product_id else None,
        "is_parent": bool(variants) and (not group_id or group_id == product_id),
        "categories": [crumb for crumb in crumbs if crumb["id"] and crumb["name"]],
        "images": list(dict.fromkeys(i for i in (absolute(v, site) for v in as_list(product.get("image"))) if i)),
        "features": [v for v in (node_text(n) for n in soup.select(".oopStage-productInfoTopItem"))
                     if v and ":" not in v and not v.startswith("Energie")],
        "energy_class": energy_class or None,
        "rating": rating(number(score.get("ratingValue"))),
        "review_count": to_int(score.get("ratingCount")),
        "pricing": {
            "currency": clean(price.get("priceCurrency")) or site.currency,
            "price_min": amount(number(price.get("lowPrice"))),
            "price_max": amount(number(price.get("highPrice"))),
            "offer_count": to_int(price.get("offerCount")),
            "is_in_stock": "InStock" in (price.get("availability") or "") if price.get("availability") else None,
            "condition": condition,
            "new_from": conditions.get("new"),
            "used_from": conditions.get("used"),
        },
        "variant_options": options,
        "variants": variants,
        "pros": _notes(verdict.get("positiveNotes")),
        "cons": _notes(verdict.get("negativeNotes")),
        "questions": [{"question": text(q.get("name")), "answer": text(g(q, "acceptedAnswer", "text"))}
                      for q in as_list(faq.get("mainEntity")) if isinstance(q, dict) and q.get("name")],
        "top_reviews": [{"author": text(g(r, "author", "name")), "rating": to_int(g(r, "reviewRating", "ratingValue")),
                         "text": multiline(r.get("reviewBody")), "date": iso_day(r.get("datePublished"))}
                        for r in as_list(product.get("review")) if isinstance(r, dict)],
        "offers": listed["offers"],
        "offers_total_count": listed["total_count"] if listed["total_count"] is not None else to_int(price.get("offerCount")),
    }


def _values(entry):
    values = [v for v in (text(v) for v in as_list(entry.get("values"))) if v]
    if not values and isinstance(entry.get("booleanValue"), bool):
        values = ["yes" if entry["booleanValue"] else "no"]
    return values


def _unmarked(value):
    """A text of the details module without its emphasis marks (_iPhone 15_ and **0,1 mm** -> the words)."""
    value = multiline(value)
    if not value:
        return None
    value = re.sub(r"(?<![\w])_([^_\n]+)_(?![\w])", r"\1", value)
    return re.sub(r"\*\*([^*\n]+)\*\*", r"\1", value).replace(SOFT_HYPHEN, "")


def parse_product_details(data):
    """The productDetails module -> specifications, pros and cons, questions,
    the review summary and the test reports. Every part is empty for a
    product the site has nothing on."""
    data = as_dict(data)
    sheet = as_dict(data.get("datasheet"))
    specifications = []
    for group in as_list(sheet.get("attributeGroups")):
        for entry in as_list(as_dict(group).get("attributes")):
            if isinstance(entry, dict) and _values(entry):
                specifications.append({"group": text(group.get("name")), "name": text(entry.get("name")),
                                       "values": _values(entry)})
    for entry in as_list(sheet.get("otherAttributes")):
        if isinstance(entry, dict) and _values(entry):
            specifications.append({"group": None, "name": text(entry.get("name")), "values": _values(entry)})
    notes = as_dict(data.get("prosAndConsV2")) or as_dict(data.get("prosAndCons"))
    asked = as_dict(data.get("questionsAndAnswersV2")) or as_dict(data.get("questionsAndAnswers"))
    review = as_dict(data.get("productReview"))
    tests = as_dict(data.get("testReports"))
    preview = as_dict(tests.get("previewReport"))
    spread = as_dict(review.get("distribution"))
    return {
        "highlights": [v for v in (text(as_dict(a).get("name") if isinstance(a, dict) else a)
                                   for a in as_list(sheet.get("importantAttributes"))) if v],
        "specifications": specifications,
        "pros": [v for v in (text(as_dict(p).get("text")) for p in as_list(notes.get("pros"))) if v],
        "cons": [v for v in (text(as_dict(c).get("text")) for c in as_list(notes.get("cons"))) if v],
        "questions": [{"question": text(q.get("question")), "answer": _unmarked(q.get("answer"))}
                      for q in as_list(asked.get("items")) if isinstance(q, dict) and q.get("question")],
        "review_summary": {
            "rating": rating(number(review.get("average"))),
            "review_count": to_int(review.get("totalCount")),
            "verified_review_count": to_int(review.get("cimenioCount")),
            "distribution": [{"stars": star, "count": to_int(spread.get(str(star))) or 0} for star in (5, 4, 3, 2, 1)],
        } if review else None,
        "test_reports": {
            "count": to_int(tests.get("totalCount")),
            "average_score": number(tests.get("avgRating")),
            "latest": {"tester": text(preview.get("name")), "verdict": text(preview.get("ratingValue")),
                       "summary": text(preview.get("summary")),
                       "published_at": _day_first_datetime(preview.get("publishedAt")),
                       "tested_product_count": to_int(preview.get("numberOfTestedProducts")),
                       "logo": absolute(preview.get("imagePath"), refs.SITES["de"])} if preview else None,
        } if tests else None,
    }


# ---- reviews -----------------------------------------------------------------------

def parse_reviews(data):
    """One page of product reviews -> (reviews, total count)."""
    data = as_dict(data)
    reviews = [{
        "id": clean(r.get("id")),
        "author": text(r.get("author")),
        "rating": to_int(r.get("rating")),
        "title": text(r.get("title")),
        "text": multiline(r.get("text")),
        "date": iso_day(r.get("creationDate")),
        "source": clean(r.get("provider")),
        "is_verified": bool(r.get("verified")),
        "language": clean(r.get("language")),
        "product_name": text(r.get("productTitle")),
    } for r in as_list(data.get("reviews")) if isinstance(r, dict)]
    return reviews, to_int(g(data, "pagination", "totalElements"))


# ---- price history -----------------------------------------------------------------

def _cents(value):
    value = number(value)
    return amount(value / 100) if value is not None else None


def parse_history(data):
    """The price chart's JSON -> daily lowest prices and the chart's own statistics."""
    data = as_dict(data)
    stats = as_dict(data.get("statistics"))
    points = [{"date": iso_day(p.get("x")), "price": _cents(p.get("y"))}
              for p in as_list(data.get("data")) if isinstance(p, dict)]
    return {
        "start_date": iso_day(data.get("startDate")),
        "prices": [p for p in points if p["date"] and p["price"] is not None],
        "statistics": {
            "average_price": _cents(stats.get("avgPrice")),
            "days_covered": to_int(stats.get("avgPriceDaysDataPeriod")),
            "lowest_price": _cents(stats.get("lowestPrice")),
            "lowest_price_days_ago": to_int(stats.get("lowestPriceDays")),
            "highest_price": _cents(stats.get("highestPrice")),
            "highest_price_days_ago": to_int(stats.get("highestPriceDays")),
        } if stats else None,
    }


# ---- prices in other countries -----------------------------------------------------

def parse_international_prices(html, site):
    """The "international prices" fragment of a product page on `site` ->
    the product's lowest price on each other country site that lists it,
    as that fragment shows it: in the currency of `site`."""
    soup = BeautifulSoup(html or "", "lxml")
    rows, seen = [], set()
    for link in soup.select("a[href]"):
        country = refs.country_of(link.get("href"))
        if not country or country in seen or not _id_of_link(link.get("href")):
            continue
        seen.add(country)
        tracked = re.search(r"international_element_price=>([\d.]+)", unescape(str(link)) + unescape(str(link.parent)))
        label = node_text(link) or ""
        rows.append({"country": country, "site": refs.site(country).host[4:],
                     "price": amount(number(tracked.group(1))) if tracked else money(label.split(" ", 1)[-1], site),
                     "currency": site.currency, "link": clean(link.get("href"))})
    return rows


# ---- suggestions -------------------------------------------------------------------

def parse_suggestions(data):
    rows = []
    for group in as_list(as_dict(data).get("groups")):
        for item in as_list(as_dict(group).get("items")):
            if not isinstance(item, dict):
                continue
            link = clean(item.get("url"))
            path = urlsplit(link or "").path
            brand = category = product = None
            try:
                brand = refs.resolve_brand(link or "")
            except ValueError:
                pass
            try:
                product = refs.resolve_product(link or "")
            except ValueError:
                pass
            try:
                category = refs.resolve_category(link or "")
            except ValueError:
                pass
            filters = re.search(r"/\d+F([\d-]+)", path)
            rows.append({
                "text": text(item.get("titlePlain")),
                "label": text(item.get("titleFull")),
                "context": text(item.get("location")),
                "kind": "product" if product else "brand" if brand else "category" if category else "search",
                "link": link,
                "product_id": product,
                "brand_id": brand,
                "category_id": category,
                "filter_ids": filters.group(1).split("-") if filters else [],
                "is_trending": bool(item.get("trending")),
            })
    return rows


# ---- categories --------------------------------------------------------------------

def _is_group_link(link):
    """A link to a group of categories: /SubProductCategory/<id> on www.idealo.de, /pcat/<id>/ on
    www.idealo.co.uk (the breadcrumb of uk_category_page_19116_p2.html.gz)."""
    return "SubProductCategory" in (link or "") or "/pcat/" in (link or "")


def _nav_node(node, site):
    link = clean(node.get("url"))
    return {"id": clean(node.get("id")), "name": text(node.get("name")), "link": link,
            "is_group": _is_group_link(link) or bool(node.get("navItems")),
            "children": [_nav_node(child, site) for child in as_list(node.get("navItems")) if isinstance(child, dict)]}


def parse_navigation(data, site):
    """The header's category menu -> the top two levels of the category tree
    (entries that lead off the catalog, such as flights, are left out)."""
    nodes = [_nav_node(node, site) for node in as_list(as_dict(data).get("navItems")) if isinstance(node, dict)]
    host = site.host

    def kept(node):
        node["children"] = [child for child in node["children"] if kept(child)]
        return bool(node["id"]) and host in (node["link"] or "") and (node["id"].isdigit())
    return [node for node in nodes if kept(node)]


def parse_category_overview(html, site):
    """A group category's page -> its name and the categories under it. None
    when the page is not a group page (a category that lists products)."""
    overview = module_props(html, "categoryOverviewModule")
    if overview is None:
        return None

    def entry(node):
        link = clean(node.get("href"))
        return {"id": clean(g(node, "categoryMetadata", "categoryId")), "name": text(node.get("title")), "link": link,
                "image": absolute(node.get("imageUrl"), site),
                "is_group": _is_group_link(link),
                "children": [{"id": clean(g(child, "categoryMetadata", "categoryId")), "name": text(child.get("title")),
                              "link": clean(child.get("href")), "image": None,
                              "is_group": _is_group_link(child.get("href")), "children": []}
                             for child in as_list(node.get("popularLinks"))
                             if isinstance(child, dict) and not child.get("filterMetadata")]}
    return {"name": text(overview.get("categoryTitle")), "path": page_path(html),
            "children": [entry(node) for node in as_list(overview.get("categories")) if isinstance(node, dict)]}


# ---- trending searches -------------------------------------------------------------

def parse_trending(data):
    return [{"query": text(q.get("query")), "popularity": to_int(q.get("popularity")),
             "growth_percent": number(q.get("percentIncrease"))}
            for q in as_list(as_dict(data).get("queries")) if isinstance(q, dict) and q.get("query")]


# ---- shops -------------------------------------------------------------------------

_MONTH_COUNT = re.compile(r"([\d.]+)\s+Bewertung")


def _flight_first(rows, *keys):
    found = flight.props_with(rows, *keys)
    return as_dict(found[0]) if found else {}


def _flight_date(value):
    """A date as the page's data writes it ('$D2026-11-28T07:36:38.418Z') -> '2026-11-28T07:36:38Z'."""
    value = clean(value) or ""
    return iso_datetime(value[2:] if value.startswith("$D") else value)


def parse_shop_reviews(html):
    """A shop page -> (reviews of this page, {page, per_page, total_pages, total_count})."""
    rows = flight.rows(html or "")
    reviews = []
    for props in flight.props_with(rows, "shopReview", "shopName"):
        review = as_dict(props.get("shopReview"))
        scores = as_dict(review.get("ratings"))
        reply = review.get("answer")
        reviews.append({
            "author": text(review.get("name")),
            "title": text(review.get("title")),
            "text": multiline(review.get("comment")),
            "date": _flight_date(review.get("created")),
            "rating": to_int(scores.get("general")),
            "order_process_rating": to_int(scores.get("orderProcess")),
            "delivery_rating": to_int(scores.get("deliveryAndPackaging")),
            "service_rating": to_int(scores.get("serviceQuality")),
            "shop_reply": multiline(reply.get("comment")) if isinstance(reply, dict) else None,
            "shop_reply_date": _flight_date(reply.get("created")) if isinstance(reply, dict) else None,
        })
    paging = _flight_first(rows, "totalPages", "pageSize")
    return reviews, {"page": to_int(paging.get("page")), "per_page": to_int(paging.get("pageSize")),
                     "total_pages": to_int(paging.get("totalPages")), "total_count": to_int(paging.get("totalItems"))}


def _shop_product(entry, site):
    """One of the products a shop page shows as the shop's most popular."""
    offer = as_dict(entry.get("offer"))
    return {"id": clean(entry.get("id")), "name": text(entry.get("title")), "subtitle": text(entry.get("header")),
            "link": clean(entry.get("href")), "image": absolute(entry.get("imgUrl"), site),
            "price": _cents(g(offer, "regPrice", "price")),
            # the crossed-out price beside it: what the saving of a deal is counted from
            "reference_price": _cents(g(offer, "divPrice", "price")), "currency": site.currency,
            "offer_count": to_int(offer.get("count")),
            "is_in_stock": offer.get("available") if isinstance(offer.get("available"), bool) else None,
            "rating": stars(entry.get("rating")), "review_count": to_int(entry.get("revCount")),
            "test_grade": grade(entry.get("formattedRating")),
            "energy_label_image": absolute(g(entry, "energy", "image", "url"), site)}


def _rating_period(period, name):
    when = clean(period.get("time"))
    return {name: to_int(when) if name == "year" else when, "review_count": to_int(period.get("reviewCount")),
            "rating": rating(number(period.get("avgRating"))),
            "order_process_rating": rating(number(period.get("avgOrder"))),
            "delivery_rating": rating(number(period.get("avgDelivery"))),
            "service_rating": rating(number(period.get("avgService")))}


def parse_shop(html, shop_id):
    """The shop page -> the shop: who it is, where it is, how buyers rate it
    and what it accepts. Its own website is read from the imprint / terms
    links the page shows."""
    soup = BeautifulSoup(html or "", "lxml")
    site = refs.SHOP_SITE
    organisation = _ld(ld_blocks(soup), "Organization")
    score = as_dict(organisation.get("aggregateRating"))
    place = as_dict(organisation.get("address"))
    rows = flight.rows(html or "")
    recent = _flight_first(rows, "avgRating", "avgRatingCount")
    heading = soup.find(id="shop-information-heading")
    box = heading.find_parent("div") if heading is not None else None
    while box is not None and box.select_one("[data-testid=payment-methods-section]") is None and box.parent is not None:
        box = box.parent
    box = box if box is not None else soup
    address_lines, links = [], {}
    label = box.find("h3")
    if label is not None and label.parent is not None:
        address_lines = [v for v in (text(s) for s in label.parent.stripped_strings) if v][1:]
    for anchor in box.select("a[href^=http]"):
        name = node_text(anchor)
        if name and "idealo." not in anchor.get("href"):
            links[name] = clean(anchor.get("href"))
    imprint = links.get("Impressum")
    terms = links.get("AGB")
    payments = [text(img.get("alt")) for img in box.select("[data-testid=payment-methods-section] img[alt]")]
    payments += [node_text(n) for n in box.select("[data-testid=payment-methods-badges] > *")]
    providers = box.select_one("[data-testid=shipping-providers]")
    notes = [node_text(p) for p in box.select("[data-testid=shipping-options] p")]
    shipping = [v for v in (text(s) for s in providers.stripped_strings)] if providers is not None else []
    section = box.select_one("[data-testid=shipping-methods-section]")
    free_return = bool(section is not None and "Kostenlose Rücksendung" in section.get_text(" ", strip=True))
    shipping = [v for v in shipping if v and v != "Kostenlose Rücksendung" and not v.startswith("+")
                and v not in [n for n in notes if n]]
    trend = _flight_first(rows, "ratingMonths")
    detailed = {}
    marker = soup.find(string=re.compile("Detaillierte Bewertungen"))
    block = marker.find_parent("div").parent if marker is not None and marker.find_parent("div") is not None else None
    if block is not None:
        parts = [text(s) for s in block.stripped_strings]
        for index, part in enumerate(parts[:-1]):
            value = decimal_comma_number(parts[index + 1]) if re.fullmatch(r"\d,\d", parts[index + 1] or "") else None
            if value is not None:
                detailed[part] = value
    spread = as_dict(recent.get("ratings"))
    categories, seen = [], set()
    for value in rows.values():
        for entry in flight.dicts(value):
            link = entry.get("url")
            if isinstance(link, str) and "Category/" in link and entry.get("name") and link not in seen:
                seen.add(link)
                categories.append({"id": _category_id(link), "name": text(entry.get("name")), "link": link})
    best = _flight_first(rows, "productSummaries")
    return {
        "id": shop_id,
        "name": text(organisation.get("name")) or node_text(soup.find("h1")),
        "link": refs.shop_link(shop_id),
        "logo": absolute(organisation.get("image"), site),
        "is_marketplace_seller": "Marktplatzhändler" in (text(organisation.get("name")) or ""),
        "rating": rating(number(score.get("ratingValue"))),
        "review_count": to_int(score.get("reviewCount") or score.get("ratingCount")),
        "last_6_months": {
            "review_count": to_int(recent.get("avgRatingCount")),
            "distribution": [{"stars": star, "count": to_int(spread.get(str(star))) or 0} for star in (5, 4, 3, 2, 1)],
            "delivery_rating": detailed.get("Lieferung/Verpackung"),
            "order_process_rating": detailed.get("Bestellvorgang"),
            "service_rating": detailed.get("Service/Gewährleistung"),
        } if recent or detailed else None,
        "rating_by_month": [_rating_period(period, "month") for period in as_list(trend.get("ratingMonths"))
                            if isinstance(period, dict)],
        "rating_by_year": [_rating_period(period, "year") for period in as_list(trend.get("ratingYears"))
                           if isinstance(period, dict)],
        "address": {
            "street": text(place.get("streetAddress")) or (address_lines[0] if address_lines else None),
            "postal_code": text(place.get("postalCode")),
            "city": (text(place.get("addressLocality")) or "").split(",")[0].strip() or None,
            "country": address_lines[-1] if len(address_lines) > 2 else None,
        } if place or address_lines else None,
        "website": website_of(imprint or terms),
        "imprint_link": imprint,
        "terms_link": terms,
        "payment_methods": list(dict.fromkeys(v for v in payments if v)),
        "shipping_providers": list(dict.fromkeys(shipping)),
        "has_free_return": free_return,
        "shipping_notes": [n for n in notes if n],
        "categories": categories,
        "top_products": [_shop_product(p, site) for p in as_list(best.get("productSummaries")) if isinstance(p, dict)],
    }
