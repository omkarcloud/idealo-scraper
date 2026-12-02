"""Offline tests for the /idealo/* request schemas: the accepted forms, the
rejected forms and the message a caller reads.

    python -m pytest idealo/test_schemas.py -q
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from idealo import schemas  # noqa: E402
from schema_fields import load_query  # noqa: E402

PRODUCT_LINK = "https://www.idealo.de/preisvergleich/OffersOfProduct/203248697_-iphone-15-128gb-blau-apple.html"


def ok(schema, query):
    data, error = load_query(schema, query)
    assert error is None, error
    return data


def bad(schema, query, field):
    data, error = load_query(schema, query)
    assert data is None and field in error["errors"], error
    return error["errors"][field][0]


# ---- one param per input, id or link ---------------------------------------------------

def test_product_as_id_or_link():
    assert ok(schemas.ProductSchema, {"product": "203248697"}) == {"country": "de", "product": "203248697"}
    assert ok(schemas.ProductSchema, {"product": PRODUCT_LINK}) == {"country": "de", "product": "203248697"}


def test_a_link_sets_the_country():
    data = ok(schemas.ProductSchema, {"product": "https://www.idealo.co.uk/compare/203248697/apple-iphone-15.html"})
    assert data == {"country": "uk", "product": "203248697"}
    assert ok(schemas.ProductSchema, {"product": "https://www.idealo.fr/prix/1/x.html", "country": "fr"})["country"] == "fr"
    assert ok(schemas.CategoryProductsSchema, {"category": "https://www.idealo.it/cat/19116/x.html"})["country"] == "it"
    assert ok(schemas.BrandProductsSchema, {"brand": "https://www.idealo.es/fabricante/11880.html"})["country"] == "es"


def test_a_link_and_another_country_disagree():
    message = bad(schemas.ProductSchema, {"product": "https://www.idealo.fr/prix/1/x.html", "country": "de"}, "country")
    assert "idealo.fr" in message and "country says de" in message


def test_two_links_of_two_sites_disagree():
    brand, category = "https://www.idealo.fr/fabricant/11880.html", "https://www.idealo.de/preisvergleich/ProductCategory/19116.html"
    message = bad(schemas.BrandProductsSchema, {"brand": brand, "category": category}, "category")
    assert "idealo.fr" in message and "idealo.de" in message
    same = ok(schemas.BrandProductsSchema, {"brand": brand, "category": "https://www.idealo.fr/cat/19116/x.html"})
    assert (same["country"], same["brand"], same["category"]) == ("fr", "11880", "19116")


def test_country_values():
    assert ok(schemas.TrendingSchema, {}) == {"country": "de"}
    assert ok(schemas.TrendingSchema, {"country": "UK"})["country"] == "uk"
    assert ok(schemas.TrendingSchema, {"country": "gb"})["country"] == "uk"      # accepted, not listed
    assert ok(schemas.ProductSchema, {"product": "1", "country": " GB "})["country"] == "uk"
    assert schemas.TrendingSchema().fields["country"].choices == ["de", "at", "uk", "fr", "it", "es"]
    bad(schemas.TrendingSchema, {"country": "nl"}, "country")


@pytest.mark.parametrize("schema, query, field", [
    (schemas.ProductSchema, {}, "product"),
    (schemas.ProductSchema, {"product": "iphone 15"}, "product"),
    (schemas.ProductSchema, {"product": "https://www.amazon.de/dp/B0CHX1W1XY"}, "product"),
    (schemas.ProductSchema, {"product": "https://www.idealo.de/preisvergleich/Shop/302342.html"}, "product"),
    (schemas.ShopSchema, {"shop": "proshop"}, "shop"),
    (schemas.BrandProductsSchema, {"brand": "apple"}, "brand"),
    (schemas.CategoryFiltersSchema, {"category": "phones"}, "category"),
    (schemas.LookupSchema, {"gtin": "12345"}, "gtin"),
    (schemas.LookupSchema, {}, "gtin"),
])
def test_references_that_are_rejected(schema, query, field):
    bad(schema, query, field)


def test_unknown_params_are_rejected():
    _, error = load_query(schemas.ProductSchema, {"product": "1", "id": "2"})
    assert "id" in error["errors"]


# ---- search and lists ------------------------------------------------------------------

def test_search_defaults():
    assert ok(schemas.ProductsSearchSchema, {"query": " lego  technic "}) == {
        "country": "de", "query": "lego technic", "category": None, "brand": None, "shop": None, "sort": "relevance",
        "price_min": None, "price_max": None, "in_stock": None, "deals": None, "page": 1}


def test_search_filters():
    data = ok(schemas.ProductsSearchSchema, {
        "query": "lego", "category": "https://www.idealo.de/preisvergleich/ProductCategory/9552.html", "brand": "11880",
        "shop": "https://www.idealo.de/preisvergleich/Shop/302342.html", "sort": "UNIT_PRICE", "price_min": "50",
        "price_max": "200.5", "in_stock": "true", "deals": "short_term", "page": "9"})
    assert (data["category"], data["brand"], data["shop"]) == ("9552", "11880", "302342")
    assert data["sort"] == "unit_price" and (data["price_min"], data["price_max"]) == (50.0, 200.5)
    assert data["in_stock"] is True and data["deals"] == "short_term" and data["page"] == 9


@pytest.mark.parametrize("query, field", [
    ({}, "query"),
    ({"query": "lego", "sort": "cheapest"}, "sort"),
    ({"query": "lego", "page": "10"}, "page"),          # the site serves 9 pages of 60
    ({"query": "lego", "page": "0"}, "page"),
    ({"query": "lego", "deals": "yes"}, "deals"),
    ({"query": "lego", "price_min": "-1"}, "price_min"),
    ({"query": "lego", "price_min": "200", "price_max": "50"}, "price_min"),
    ({"query": "lego", "in_stock": "maybe"}, "in_stock"),
])
def test_search_rejects(query, field):
    bad(schemas.ProductsSearchSchema, query, field)


def test_category_products():
    data = ok(schemas.CategoryProductsSchema, {"category": "19116", "filters": "1827298, 9563513", "only_new": "1",
                                               "sort": "price_asc", "page": "14"})
    assert data["filters"] == ["1827298", "9563513"] and data["only_new"] is True and data["page"] == 14
    assert data["query"] is None
    bad(schemas.CategoryProductsSchema, {"category": "19116", "page": "15"}, "page")        # 14 pages of 36
    bad(schemas.CategoryProductsSchema, {"category": "19116", "sort": "unit_price"}, "sort")
    bad(schemas.CategoryProductsSchema, {"category": "19116", "filters": "apple"}, "filters")
    bad(schemas.CategoryProductsSchema, {}, "category")


def test_brand_shop_and_deal_lists():
    assert ok(schemas.BrandProductsSchema, {"brand": "11880", "category": "19116"})["category"] == "19116"
    assert ok(schemas.ShopProductsSchema, {"shop": "302342", "query": "ssd"})["query"] == "ssd"
    deals = ok(schemas.DealsListSchema, {"discount_min": "25", "short_term": "true"})
    assert deals["discount_min"] == 25 and deals["short_term"] is True and deals["category"] is None
    bad(schemas.DealsListSchema, {"discount_min": "20"}, "discount_min")
    bad(schemas.DealsListSchema, {"in_stock": "true"}, "in_stock")       # the deal pages filter nothing by it
    bad(schemas.BrandProductsSchema, {"brand": "11880", "page": "10"}, "page")


# ---- product endpoints -----------------------------------------------------------------

def test_offers_tokens():
    assert ok(schemas.OffersSchema, {"product": "1"}) == {
        "country": "de", "product": "1", "page": 1, "sort": "default", "condition": "new", "in_stock": None,
        "free_return": None}
    data = ok(schemas.OffersSchema, {"product": "1", "sort": "total_price", "condition": "USED", "in_stock": "yes"})
    assert (data["sort"], data["condition"], data["in_stock"]) == ("btpb", "used", True)
    bad(schemas.OffersSchema, {"product": "1", "sort": "rating"}, "sort")
    bad(schemas.OffersSchema, {"product": "1", "condition": "broken"}, "condition")


def test_reviews_tokens():
    assert ok(schemas.ReviewsSchema, {"product": "1"})["sort"] == "relevance"
    data = ok(schemas.ReviewsSchema, {"product": "1", "sort": "newest", "rating": "5", "page": "3"})
    assert (data["sort"], data["rating"], data["page"]) == ("creation_date", 5, 3)
    assert ok(schemas.ReviewsSchema, {"product": "1", "sort": "verified_first"})["sort"] == "internalProvider"
    bad(schemas.ReviewsSchema, {"product": "1", "rating": "6"}, "rating")
    bad(schemas.ReviewsSchema, {"product": "1", "sort": "oldest"}, "sort")


def test_price_history_periods():
    assert ok(schemas.PriceHistorySchema, {"product": "1"})["period"] == "3M"
    assert [ok(schemas.PriceHistorySchema, {"product": "1", "period": p})["period"] for p in ("1m", "6M", "1y", "2y")] == [
        "1M", "6M", "1Y", "2Y"]
    bad(schemas.PriceHistorySchema, {"product": "1", "period": "5y"}, "period")


def test_bulk_and_suggestions():
    assert ok(schemas.BulkSchema, {"products": f"1, {PRODUCT_LINK}, 1"})["products"] == ["1", "203248697"]
    message = bad(schemas.BulkSchema, {"products": ",".join(str(n) for n in range(1, 22))}, "products")
    assert "20" in message
    bad(schemas.BulkSchema, {"products": "abc"}, "products")
    assert ok(schemas.SuggestionsSchema, {"query": "iph"}) == {"country": "de", "query": "iph", "limit": 10}
    bad(schemas.SuggestionsSchema, {"query": "iph", "limit": "41"}, "limit")


def test_lookup_reads_a_barcode_as_printed():
    assert ok(schemas.LookupSchema, {"gtin": "0195949-034572"})["gtin"] == "0195949034572"
    assert ok(schemas.LookupSchema, {"gtin": "195949034572", "country": "at"}) == {"country": "at", "gtin": "195949034572"}


def test_categories_list_and_shops():
    assert ok(schemas.CategoriesListSchema, {}) == {"country": "de", "category": None}
    assert ok(schemas.CategoriesListSchema, {"category": "30311"})["category"] == "30311"
    assert ok(schemas.ShopSchema, {"shop": "https://www.idealo.co.uk/shop/302342/proshop-de.html"}) == {"shop": "302342"}
    assert ok(schemas.ShopReviewsSchema, {"shop": "302342"}) == {"shop": "302342", "page": 1, "sort": "newest"}
    assert ok(schemas.ShopReviewsSchema, {"shop": "302342", "sort": "oldest", "page": "2"})["sort"] == "oldest"
    bad(schemas.ShopReviewsSchema, {"shop": "302342", "sort": "best"}, "sort")


def test_every_field_has_a_description():
    for name in dir(schemas):
        schema = getattr(schemas, name)
        if isinstance(schema, type) and issubclass(schema, schemas.BaseSchema) and schema.__module__ == schemas.__name__:
            for field_name, field in schema().fields.items():
                assert field.metadata.get("description"), f"{name}.{field_name} has no description"
