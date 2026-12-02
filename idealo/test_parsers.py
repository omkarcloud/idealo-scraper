"""Offline tests for the idealo parsers, reference resolvers and value helpers:
every parser against every fixture (happy path, sparse record, past-the-end
and not-found answers).

    python -m pytest idealo/test_parsers.py -q
"""
import gzip
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from idealo import parsers, refs  # noqa: E402

FX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
DE, UK = refs.SITES["de"], refs.SITES["uk"]


def raw(name):
    path = os.path.join(FX, name)
    data = gzip.open(path).read() if name.endswith(".gz") else open(path, "rb").read()
    return data.decode("utf-8")


def loaded(name):
    return json.loads(raw(name))


def page(name, site=DE):
    result, query = parsers.page_result(raw(name))
    return parsers.parse_result(result, site), query


# ---- helpers -------------------------------------------------------------------------

def test_money_reads_each_country_its_own_way():
    assert parsers.money("1.314,24\xa0€", DE) == 1314.24
    assert parsers.money("545,00 €", DE) == 545
    assert parsers.money("£421.49", UK) == 421.49
    assert parsers.money("£1,021.49 incl. delivery", UK) == 1021.49
    assert parsers.money(330.59, DE) == 330.59
    assert parsers.money("kostenlos", DE) is None
    assert parsers.money(None, DE) is None


def test_text_drops_soft_hyphens_tags_and_entities():
    assert parsers.text("re­fur­bis­hed") == "refurbished"
    assert parsers.text("<p>sehr helles Display</p>") == "sehr helles Display"
    assert parsers.text("Handys &amp; Smartphones") == "Handys & Smartphones"
    assert parsers.text("  ") is None and parsers.text(None) is None


def test_rating_and_grade_scales():
    assert parsers.stars(90) == 4.5 and parsers.stars(100) == 5.0
    assert parsers.stars(None) is None and parsers.stars(0) is None
    assert parsers.grade("1,5") == 1.5 and parsers.grade(None) is None


def test_unit_price_in_both_notations():
    assert parsers._unit_price("555,00 €/Liter", DE) == (555, "Liter")
    assert parsers._unit_price("11.75 EUR / 1 Stück", DE) == (11.75, "1 Stück")
    assert parsers._unit_price(None, DE) == (None, None)


def test_day_first_datetime():
    assert parsers._day_first_datetime("22.11.2026 08:00") == "2026-11-22T08:00"
    assert parsers._day_first_datetime("24.10.2024") == "2024-10-24"
    assert parsers._day_first_datetime(None) is None


# ---- result pages ----------------------------------------------------------------------

def test_search_page_carries_its_result_and_its_own_page_index():
    result, query = page("search_page_lego_p3.html.gz")
    assert parsers.page_index_of(query) == 2
    assert len(result["items"]) == 60
    assert result["total_count"] == 723 and result["product_count"] == 339 and result["single_offer_count"] == 384
    assert result["applied_price_range"] == {"min": 50, "max": 200}
    assert {"id": "9552", "name": "LEGO", "count": 350,
            "image": "https://cdn.idealo.com/images/category/de_DE/9552/48x40.jpg"} in result["categories"]
    prices = [item["price"] for item in result["items"]]
    assert prices == sorted(prices, reverse=True)           # the page was asked highest price first
    assert {item["kind"] for item in result["items"]} == {"product", "offer"}


def test_product_row():
    result, _ = page("category_page_19116_p2_filters.html.gz")
    row = result["items"][0]
    assert row["id"] == "204737841" and row["kind"] == "product"
    assert row["title"] == "Apple iPhone 16 Pro Max 512GB Titan Schwarz"
    assert row["link"].startswith("https://www.idealo.de/preisvergleich/OffersOfProduct/204737841_")
    assert row["main_product_id"] == "204737409" and row["category_id"] == "19116"
    assert row["price"] == 1472.46 and row["currency"] == "EUR" and row["offer_count"] == 24
    assert row["rating"] == 4.5 and row["review_count"] == 446
    assert row["features"][:2] == ["5G Handy", "6,9 Zoll"]
    assert row["energy_label"]["efficiency_class"] == "B"
    assert row["voucher"]["code"] == "PERFECTEBAY3"
    assert row["cheapest_offer"]["shop"]["link"].startswith("https://www.idealo.de/preisvergleich/Shop/")
    assert result["applied_filters"] == [{"id": "1827298", "group": "Hersteller", "name": "Apple"},
                                         {"id": "9563513", "group": "interner Speicher", "name": "512 GB"}]
    assert result["total_count"] == 130


def test_offer_row_has_no_page_of_its_own():
    result = parsers.parse_result(loaded("lookup_gtin_miss.json.gz"), DE)
    row = next(item for item in result["items"] if item["kind"] == "offer")
    assert len(row["id"]) == 32 and row["link"] is None
    offer = row["cheapest_offer"]
    assert offer["offer_id"] == row["id"]
    assert offer["click_out_link"].startswith("https://www.idealo.de/relocator/relocate?")
    assert offer["shipping_cost"] == 5.95 and offer["free_return_days"] == 30 and offer["has_free_return"] is True
    assert {"payment_method": "Paypal", "shipping_cost": 5.95} in offer["shipping_by_payment"]
    assert offer["updated_at"] and offer["updated_at"].startswith("2026-")
    assert offer["delivery_speed"] is None                  # the site's "unknown"
    assert row["rating"] is None and row["features"] == []


def test_a_page_past_the_rows_the_site_serves_is_page_one_again():
    result, query = page("deals_page_past_end.html.gz")     # asked for page 2 of a 53-row list
    assert parsers.page_index_of(query) == 0
    assert result["total_count"] == 53
    assert result["items"][0]["deal"] == {"saving_percent": 64, "is_short_term": False}


def test_uk_page_in_pounds_with_rebuilt_links():
    result, query = page("uk_category_page_19116_p2.html.gz", UK)
    assert parsers.page_index_of(query) == 1
    row = result["items"][0]
    assert row["currency"] == "GBP" and row["price"] == 104.39
    assert row["link"] == "https://www.idealo.co.uk/compare/201580211/p.html"   # the site sent a token in its place
    assert all(item["link"].startswith("https://www.idealo.co.uk/compare/") for item in result["items"])


def test_no_result_and_unknown_brand():
    for name in ("search_no_result.json", "brand_not_found.json"):
        result = parsers.parse_result(loaded(name), DE)
        assert result["items"] == [] and result["total_count"] == 0
    assert parsers.page_result("<html>no data</html>") == (None, None)


def test_gtin_hit_is_the_product_redirect_only():
    assert parsers.gtin_hit(loaded("lookup_gtin_hit.json")) == "203248697"
    assert parsers.gtin_hit(loaded("lookup_gtin_miss.json.gz")) is None      # 60 unrelated rows of a text search
    assert parsers.gtin_hit(loaded("search_no_result.json")) is None


def test_filters_of_a_category():
    filters = parsers.parse_filters(loaded("category_19116_module.json.gz"), DE)
    assert filters["title"] == "Handys & Smartphones" and filters["total_count"] == 7730
    groups = {group["name"]: group for group in filters["filter_groups"]}
    assert len(groups) == 24 and groups["Hersteller"]["id"] == "manufacturer"
    assert {"id": "1820730", "name": "Samsung", "count": 1327} in groups["Hersteller"]["filters"]
    assert "1827298" in groups["Hersteller"]["popular_filter_ids"]
    assert filters["price_bands"][0] == {"min": None, "max": 110, "count": 1959}
    assert {"name": "in_stock", "count": 6780} in filters["states"]
    assert filters["sorts"] == ["relevance", "discount", "newest", "price_asc", "price_desc"]
    assert filters["quick_filters"][0]["name"] == "5G Handy"


def test_bulk_items():
    rows = [parsers.parse_item(item, DE) for item in loaded("items_20.json")["items"]]
    assert len(rows) == 20 and all(row["kind"] == "product" and row["price"] for row in rows)
    mixed = [parsers.parse_item(item, DE) for item in loaded("items_unknown_and_offer.json")["items"]]
    assert [row["kind"] for row in mixed] == ["product", "offer"]      # the unknown id is left out by the site


# ---- offers ----------------------------------------------------------------------------

def test_first_page_of_offers():
    parsed = parsers.parse_offers(raw("offers_first.html.gz"), DE)
    assert len(parsed["offers"]) == 20 and parsed["total_count"] == 90 and parsed["has_more"] is True
    offer = parsed["offers"][0]
    assert offer["position"] == 1 and offer["offer_id"] == "a63ea0406a9be497aea4d7894b6c014f"
    assert offer["product_id"] == "203247542" and offer["product_name"] == "Apple iPhone 15 128GB Schwarz"
    assert offer["title"] == "Apple iPhone 15 - 128GB Schwarz - Neuware Differenzbesteuert"   # soft hyphens gone
    assert offer["price"] == 544.9 and offer["total_price"] == 544.9 and offer["shipping_cost"] == 0
    assert offer["badges"] == ["Günstigster Gesamtpreis"]
    assert offer["payment_methods"] == ["Rechnung", "Vorkasse"]
    assert offer["delivery"] == {"text": "bis Fr. 11.12.", "earliest_date": "2026-12-09", "latest_date": "2026-12-11",
                                 "carriers": ["GLS", "DHL", "Fedex"]}
    assert offer["shop"] == {
        "id": "338630", "name": "smartport.de (Marktplatzhändler)", "location": "Amsterdam",
        "link": "https://www.idealo.de/preisvergleich/Shop/338630.html",
        "logo": "https://cdn.idealo.com/folder/Shop/338/6/338630/s1_shop_160x60.png",
        "rating": 4.3, "rating_count": 1966, "is_marketplace_seller": True, "sold_by": "smartport"}
    assert offer["click_out_link"].startswith("https://www.idealo.de/relocator/relocate?")
    paid_shipping = parsed["offers"][6]
    assert (paid_shipping["price"], paid_shipping["total_price"], paid_shipping["shipping_cost"]) == (668, 674, 6)
    assert parsed["offers"][2]["free_return_days"] == 14 and parsed["offers"][2]["has_free_return"] is True
    assert [o["position"] for o in parsed["offers"]] == list(range(1, 21))


def test_last_page_of_offers_names_no_next_call():
    parsed = parsers.parse_offers(raw("offers_last.html.gz"), DE)
    assert len(parsed["offers"]) == 10 and parsed["total_count"] == 90 and parsed["has_more"] is False
    assert parsed["offers"][0]["position"] == 81


def test_used_offers_carry_their_condition():
    parsed = parsers.parse_offers(raw("offers_used.html.gz"), DE)
    assert parsed["total_count"] == 234
    assert [o["condition"] for o in parsed["offers"][:3]] == ["Gut", "Neuwertig", "Akzeptabel"]
    assert parsed["offers"][0]["shipping_cost"] == 4.9


def test_uk_offers_in_pounds():
    parsed = parsers.parse_offers(raw("uk_offers.html.gz"), UK)
    offer = parsed["offers"][0]
    assert offer["currency"] == "GBP" and offer["price"] == 421.49 and offer["total_price"] == 421.49
    assert offer["badges"] == ["Best Price incl. Delivery"] and offer["free_return_days"] == 30
    assert offer["shop"]["link"] == "https://www.idealo.de/preisvergleich/Shop/22818.html"
    ratings = {o["shop"]["name"]: o["shop"]["rating"] for o in parsed["offers"]}
    assert ratings["onbuy.com"] == 4.2 and ratings["ebay.co.uk"] == 5.0        # the page writes 4.2, the German one 4,3


def test_no_offers():
    assert parsers.parse_offers("<ul></ul>", DE) == {"offers": [], "total_count": None, "has_more": False}
    assert parsers.parse_offers("", DE)["offers"] == []


# ---- product page ----------------------------------------------------------------------

def test_variant_page():
    product = parsers.parse_product_page(raw("product_variant.html.gz"), DE)
    assert product["id"] == "203248697" and product["name"] == "Apple iPhone 15 128GB Blau"
    assert product["variant_name"] == "128GB Blau" and product["brand"] == "Apple"
    assert product["gtin"] == "0195949034572"
    assert product["main_product_id"] == "203235721" and product["main_product_name"] == "Apple iPhone 15"
    assert product["is_parent"] is False
    assert product["categories"] == [{"id": "30311", "name": "Elektroartikel"}, {"id": "1002", "name": "Telekommunikation"},
                                     {"id": "19116", "name": "Handys & Smartphones"}]
    assert product["pricing"] == {"currency": "EUR", "price_min": 545, "price_max": 899, "offer_count": 23,
                                  "is_in_stock": True, "condition": "new", "new_from": 545, "used_from": 407.99}
    assert product["rating"] == 4.54 and product["review_count"] == 914 and product["energy_class"] == "B"
    assert {"name": "Farbe", "values": ["blau", "gelb", "grün", "rosa", "schwarz"]} in product["variant_options"]
    assert len(product["images"]) == 25 and len(product["variants"]) == 11
    assert len(product["offers"]) == 20 and product["offers_total_count"] == 23
    assert product["pros"][0] == "sehr helles Display" and product["cons"] == [
        "kein Teleobjektiv", "Display mit geringer 60-fps-Wiederholrate"]
    assert len(product["questions"]) == 3 and product["top_reviews"][0]["author"] == "Leon L."
    assert product["top_reviews"][0]["rating"] == 5 and product["top_reviews"][0]["date"] == "2026-03-22"


def test_parent_page_has_no_barcode_its_variants_have():
    product = parsers.parse_product_page(raw("product_parent.html.gz"), DE)
    assert product["id"] == "203235721" and product["is_parent"] is True
    assert product["gtin"] is None and product["main_product_id"] is None
    first = product["variants"][0]
    assert first["id"] == "203247542" and first["gtin"] == "0195949034244"
    assert first["price_min"] == 544.9 and first["price_max"] == 1212.69 and first["offer_count"] == 33
    assert product["pricing"]["offer_count"] == 93


def test_sparse_product():
    product = parsers.parse_product_page(raw("product_sparse.html.gz"), DE)
    assert product["id"] == "3415138" and product["gtin"] == "4029059105333"
    assert product["rating"] is None and product["review_count"] is None
    assert product["variants"] == [] and product["is_parent"] is False and product["variant_options"] == []
    assert product["pros"] == [] and product["questions"] == [] and product["top_reviews"] == []
    assert len(product["offers"]) == 2 and product["pricing"]["price_min"] == 3.99


def test_product_details_module():
    details = parsers.parse_product_details(loaded("product_details_variant.json"))
    assert len(details["specifications"]) == 81
    assert details["specifications"][0] == {"group": "EU-Energielabel", "name": "Energieeffizienzklasse", "values": ["B"]}
    assert details["pros"][:1] == ["sehr helles Display"] and len(details["cons"]) == 2
    answer = details["questions"][0]["answer"]
    assert "_" not in answer and "**" not in answer and "0,1 mm breiter" in answer
    assert details["review_summary"]["distribution"][0] == {"stars": 5, "count": 103}
    assert details["review_summary"]["review_count"] == 125 and details["review_summary"]["verified_review_count"] == 5
    assert details["test_reports"] is None


def test_product_details_with_test_reports():
    tests = parsers.parse_product_details(loaded("product_details_parent.json"))["test_reports"]
    assert tests["count"] == 25 and tests["average_score"] == 85.04
    assert tests["latest"]["tester"] == "Konsument" and tests["latest"]["verdict"] == "gut"
    assert tests["latest"]["published_at"] == "2024-10-24T14:00"


def test_product_details_sparse_and_unknown():
    sparse = parsers.parse_product_details(loaded("product_details_sparse.json"))
    assert len(sparse["specifications"]) == 4 and sparse["review_summary"] is None and sparse["pros"] == []
    unknown = parsers.parse_product_details(loaded("product_details_not_found.json"))
    assert unknown == {"highlights": [], "specifications": [], "pros": [], "cons": [], "questions": [],
                       "review_summary": None, "test_reports": None}


# ---- reviews, history, prices abroad ---------------------------------------------------

def test_reviews():
    reviews, total = parsers.parse_reviews(loaded("reviews_page_1.json"))
    assert total == 914 and len(reviews) == 10
    assert reviews[0] == {**reviews[0], "id": "cimenio.267287.de_DE", "author": "Leon L.", "rating": 5, "title": None,
                          "date": "2026-03-22", "source": "cimenio", "is_verified": True, "language": "de",
                          "product_name": "Apple iPhone 15 128GB Blau"}
    assert parsers.parse_reviews(loaded("reviews_past_end.json")) == ([], 914)
    translated, _ = parsers.parse_reviews(loaded("uk_reviews.json"))
    assert translated[0]["language"] == "en" and translated[0]["is_verified"] is False


def test_history_counts_cents():
    history = parsers.parse_history(loaded("history_3m.json"))
    assert history["start_date"] == "2026-09-02" and len(history["prices"]) == 92
    assert history["prices"][0] == {"date": "2026-09-02", "price": 799.99}
    assert history["statistics"] == {"average_price": 871.5, "days_covered": 92, "lowest_price": 749,
                                     "lowest_price_days_ago": 88, "highest_price": 1090, "highest_price_days_ago": 51}
    sparse = parsers.parse_history(loaded("history_sparse.json"))
    assert len(sparse["prices"]) == 31 and sparse["statistics"]["average_price"] == 3.99
    assert parsers.parse_history({}) == {"start_date": None, "prices": [], "statistics": None}


def test_international_prices_in_the_viewing_sites_currency():
    prices = parsers.parse_international_prices(raw("international_prices.html"), DE)
    assert [p["country"] for p in prices] == ["uk", "it", "es", "at", "fr"]
    assert prices[0] == {"country": "uk", "site": "idealo.co.uk", "price": 504.76, "currency": "EUR",
                         "link": "https://www.idealo.co.uk/compare/203248697/apple-iphone-15-128gb-blue.html"}
    assert parsers.parse_international_prices("", DE) == []


# ---- suggestions, categories, trending -------------------------------------------------

def test_suggestions_say_what_they_lead_to():
    rows = parsers.parse_suggestions(loaded("suggestions_apple.json"))
    kinds = {row["kind"] for row in rows}
    assert {"category", "brand"} <= kinds
    brand = next(row for row in rows if row["kind"] == "brand")
    assert brand["brand_id"] == "11880" and brand["text"] == "Apple" and brand["context"] == "in allen Kategorien"
    filtered = rows[0]
    assert filtered["category_id"] == "19116" and filtered["filter_ids"] == ["1827447"]
    product = next(row for row in parsers.parse_suggestions(loaded("suggestions_iphone.json")) if row["kind"] == "product")
    assert product["product_id"] and product["link"].startswith("https://www.idealo.de/preisvergleich/OffersOfProduct/")
    assert parsers.parse_suggestions(loaded("suggestions_none.json")) == []


def test_navigation_tree_keeps_the_catalog_only():
    tree = parsers.parse_navigation(loaded("navigation_de.json"), DE)
    assert [node["name"] for node in tree][:2] == ["Elektroartikel", "Sport & Outdoor"] and len(tree) == 10   # flights left out
    top = tree[0]
    assert top["id"] == "30311" and top["is_group"] is True and len(top["children"]) == 50
    assert top["children"][0] == {"id": "19194", "name": "Backöfen", "is_group": False, "children": [],
                                  "link": "https://www.idealo.de/preisvergleich/ProductCategory/19194.html"}
    assert any(child["is_group"] for child in top["children"])


def test_group_category_page():
    overview = parsers.parse_category_overview(raw("category_group_30311.html.gz"), DE)
    assert overview["name"] == "Elektroartikel" and len(overview["children"]) == 50
    assert overview["path"] == [{"id": "30311", "name": "Elektroartikel",
                                 "link": "https://www.idealo.de/preisvergleich/SubProductCategory/30311.html"}]
    first = overview["children"][0]
    assert first["id"] == "1342" and first["name"] == "Computer" and first["is_group"] is True
    assert first["children"][0]["id"] == "3189"
    assert parsers.parse_category_overview(raw("category_page_19116_p2_filters.html.gz"), DE) is None


def test_a_group_link_of_the_uk_site():
    path = parsers.page_path(raw("uk_category_page_19116_p2.html.gz"))
    group, leaf = path[0]["link"], path[-1]["link"]
    assert group == "https://www.idealo.co.uk/pcat/30311/electronics.html"
    assert refs.resolve_category(group) == "30311" and refs.resolve_category(leaf) == "19116"
    assert parsers._is_group_link(group) and not parsers._is_group_link(leaf)
    menu = {"navItems": [{"id": "30311", "name": "Electronics", "url": group, "navItems": [
        {"id": "1002", "name": "Telecommunications", "url": path[1]["link"], "navItems": []},
        {"id": "19116", "name": "Mobile Phones", "url": leaf, "navItems": []}]}]}
    assert [child["is_group"] for child in parsers.parse_navigation(menu, UK)[0]["children"]] == [True, False]
    crumbs = "".join(f'<a href="{step["link"]}">{step["name"]}</a>' for step in path)
    product = parsers.parse_product_page(f'<nav class="breadcrumb">{crumbs}</nav>', UK, "https://www.idealo.co.uk/compare/1/p.html")
    assert [step["id"] for step in product["categories"]] == ["30311", "1002", "19116"]


def test_trending():
    rows = parsers.parse_trending(loaded("trending_de.json"))
    assert len(rows) == 50 and rows[0] == {"query": "iphone 17", "popularity": 20114, "growth_percent": 184}


# ---- shops -----------------------------------------------------------------------------

def test_shop():
    shop = parsers.parse_shop(raw("shop_302342.html.gz"), "302342")
    assert shop["name"] == "proshop.de" and shop["rating"] == 4.76 and shop["review_count"] == 11614
    assert shop["address"] == {"street": "Slet Moellevej 17", "postal_code": "8270", "city": "Hoejbjerg",
                               "country": "Dänemark"}
    assert shop["website"] == "https://www.proshop.de"
    assert shop["imprint_link"] == "https://www.proshop.de/Impressum.htm"
    assert shop["terms_link"] == "https://www.proshop.de/Allgemeine-Geschaeftsbedingungen.htm"
    assert shop["payment_methods"] == ["Visa", "Mastercard", "PayPal", "Klarna", "Vorkasse"]
    assert shop["shipping_providers"] == ["Deutsche Post", "DPD"] and shop["has_free_return"] is False
    assert shop["last_6_months"]["review_count"] == 655 and shop["last_6_months"]["order_process_rating"] == 4.9
    assert shop["is_marketplace_seller"] is False
    assert list(shop).index("website") < list(shop).index("terms_link")


def test_marketplace_shop():
    shop = parsers.parse_shop(raw("shop_marketplace.html.gz"), "338630")
    assert shop["is_marketplace_seller"] is True and shop["website"] == "https://smartport.de"
    assert shop["has_free_return"] is True and shop["shipping_notes"] == ["Versandkostenfrei ab: 0 EUR"]
    assert shop["rating_by_month"][0] == {"month": "2026-06", "review_count": 239, "rating": 4.41,
                                          "order_process_rating": 4.64, "delivery_rating": 4.48, "service_rating": 4.38}
    assert shop["rating_by_year"][0]["year"] == 2026
    assert {"id": "19116", "name": "Handys & Smartphones",
            "link": "https://www.idealo.de/preisvergleich/ProductCategory/19116.html"} in shop["categories"]
    top = shop["top_products"][0]
    assert top["id"] == "203235721" and top["price"] == 544.9 and top["reference_price"] == 659.95
    assert top["rating"] == 4.5 and top["test_grade"] == 1.7 and top["offer_count"] == 343


def test_shop_reviews():
    reviews, paging = parsers.parse_shop_reviews(raw("shop_302342.html.gz"))
    assert paging == {"page": 0, "per_page": 15, "total_pages": 775, "total_count": 11614}
    assert len(reviews) == 15
    assert reviews[0] == {**reviews[0], "author": "Petra", "title": "Artikel top", "date": "2026-11-28T07:36:38Z",
                          "rating": 5, "order_process_rating": 5, "delivery_rating": 5, "service_rating": 5,
                          "shop_reply": None, "shop_reply_date": None}


def test_shop_reviews_with_a_reply_and_past_the_end():
    reviews, _ = parsers.parse_shop_reviews(raw("shop_reviews_oldest.html.gz"))
    replied = next(review for review in reviews if review["shop_reply"])
    assert replied["date"] == "2015-08-05T16:29:09Z" and replied["shop_reply_date"] == "2015-08-07T06:19:54Z"
    assert replied["shop_reply"].startswith("Sehr geehrter Kunde,")
    reviews, paging = parsers.parse_shop_reviews(raw("shop_reviews_past_end.html.gz"))
    assert reviews == [] and paging["total_pages"] is None
    assert parsers.parse_shop(raw("shop_reviews_past_end.html.gz"), "302342")["name"] == "proshop.de"


# ---- refs ------------------------------------------------------------------------------

@pytest.mark.parametrize("value, expected", [
    ("203248697", "203248697"),
    ("https://www.idealo.de/preisvergleich/OffersOfProduct/203248697_-iphone-15-128gb-blau-apple.html", "203248697"),
    ("idealo.de/preisvergleich/OffersOfProduct/203248697.html", "203248697"),
    ("https://www.idealo.at/preisvergleich/OffersOfProduct/203235721_-iphone-15-apple.html", "203235721"),
    ("https://www.idealo.co.uk/compare/203248697/apple-iphone-15-128gb-blue.html", "203248697"),
    ("https://www.idealo.fr/prix/203248697/apple-iphone-15-128-go-bleu.html", "203248697"),
    ("https://www.idealo.it/confronta-prezzi/203248697/apple-iphone-15-128gb-blue.html", "203248697"),
    ("https://www.idealo.es/precios/203248697/apple-iphone-15-128-gb-azul.html?x=1", "203248697"),
])
def test_resolve_product(value, expected):
    assert refs.resolve_product(value) == expected


@pytest.mark.parametrize("value", ["iphone", "", "https://www.amazon.de/dp/B0CHX1W1XY",
                                   "https://www.idealo.de/preisvergleich/Shop/302342.html", "https://www.idealo.ch/x/1"])
def test_resolve_product_rejects(value):
    with pytest.raises(ValueError):
        refs.resolve_product(value)


def test_other_resolvers():
    assert refs.resolve_shop("https://www.idealo.co.uk/shop/302342/proshop-de.html") == "302342"
    assert refs.resolve_brand("https://www.idealo.fr/fabricant/11880.html") == "11880"
    assert refs.resolve_brand("https://www.idealo.de/preisvergleich/Hersteller/11880.html") == "11880"
    assert refs.resolve_category("https://www.idealo.de/preisvergleich/ProductCategory/19116F1827298I16-15oE0oJ1.html") == "19116"
    assert refs.resolve_category("https://www.idealo.de/preisvergleich/SubProductCategory/30311.html") == "30311"
    assert refs.resolve_category("https://www.idealo.co.uk/cat/19116/mobile-phones.html") == "19116"
    assert refs.resolve_gtin("0195949-034572") == "0195949034572" and refs.resolve_gtin("4029 0591 0533 3") == "4029059105333"
    assert refs.resolve_filters("1827298, 9563513,1827298") == ["1827298", "9563513"]
    assert refs.resolve_products("1, https://www.idealo.de/preisvergleich/OffersOfProduct/2_-x.html,1") == ["1", "2"]
    for wrong, resolver in (("12345", refs.resolve_gtin), ("apple", refs.resolve_filters),
                            (",".join(str(n) for n in range(1, 22)), refs.resolve_products)):
        with pytest.raises(ValueError):
            resolver(wrong)


def test_country_of_a_link():
    assert refs.country_of("https://www.idealo.co.uk/compare/1/x.html") == "uk"
    assert refs.country_of("idealo.fr/prix/1/x.html") == "fr"
    assert refs.country_of("203248697") is None and refs.country_of("https://www.idealo.ch/de/") is None
    assert refs.SITES["uk"].product_link("5") == "https://www.idealo.co.uk/compare/5/p.html"
    assert [site.site_id for site in refs.SITES.values()] == [1, 2, 3, 4, 10, 11]


def test_brand_page_names_its_brand():
    result, query = page("brand_page_11880_p2.html.gz")
    assert result["applied_filters"] == [{"id": "11880", "group": "Hersteller", "name": "Apple"}]
    assert result["brand"] is None and parsers.page_index_of(query) == 1          # the JSON module names it instead
    assert len(result["items"]) == 60 and result["total_count"] > 90000
    assert parsers.parse_result(loaded("search_no_result.json"), DE)["brand"] is None
