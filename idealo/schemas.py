"""Marshmallow request schemas for every /idealo/* route.

ONE param per input (never a sibling `url` / `id` pair):

    product   a product id (203248697) OR a product link of any of the six
              country sites
    shop      a shop id (302342) OR a shop link
    brand     a brand id (11880) OR a brand link
    category  a category id (19116) OR a category link, a filtered or paged
              one included
    gtin      a barcode: EAN-8, UPC-A, EAN-13 or GTIN-14

`country` names the site (de, at, uk, fr, it, es; gb is read as uk). When
a param is given as a link, the link's own site is the country, and a
`country` that names another site is a 400.

Page limits are the site's own for a session it does not know (measured
2026-12-02): it serves the first 500 rows of a list, which is 9 pages of 60
(search, brand, shop and deal lists) or 14 pages of 36 (a category).
"""
from marshmallow import ValidationError, post_load, pre_load, validates_schema

from idealo import refs
from scraper_utils.schema import max_length
from schema_fields import BaseSchema, ChoiceField, Flag, LimitField, PageField, Price, QueryField, RefField

SEARCH_MAX_PAGE = 9       # 60 rows a page: the page that starts at row 540 answers page 1 again
CATEGORY_MAX_PAGE = 14    # 36 rows a page: the same cap, by rows
OFFERS_MAX_PAGE = 50      # 20 offers a page; the longest list seen held 234
REVIEWS_MAX_PAGE = 1000   # 10 reviews a page; walked to the last of 92
SHOP_REVIEWS_MAX_PAGE = 2000   # 15 reviews a page; walked to the last of 778
SUGGESTIONS_MAX = 40      # the site answered 41 rows at most, whatever was asked

_COUNTRY_LIST = ", ".join(refs.COUNTRIES)


def CountryField():
    return ChoiceField(list(refs.COUNTRIES), load_default=refs.DEFAULT_COUNTRY, metadata={
        "description": f"country site: {_COUNTRY_LIST} (default de)"})


class ProductRefField(RefField):
    resolver = staticmethod(refs.resolve_product)


class ShopRefField(RefField):
    resolver = staticmethod(refs.resolve_shop)


class BrandRefField(RefField):
    resolver = staticmethod(refs.resolve_brand)


class CategoryRefField(RefField):
    resolver = staticmethod(refs.resolve_category)


class IdealoSchema(BaseSchema):
    """`country`, taken from a link when a param is given as one."""
    country = CountryField()
    link_fields = ()        # the params that may be a link of one country site

    @pre_load
    def _country_alias(self, data, **kwargs):
        """`gb`, the ISO code of the United Kingdom, is read as the site's own `uk`
        (accepted, not listed: the documented values are the site's)."""
        country = data.get("country") if hasattr(data, "get") else None
        if isinstance(country, str) and country.strip().lower() in refs.COUNTRY_ALIASES:
            data = dict(data)
            data["country"] = refs.COUNTRY_ALIASES[country.strip().lower()]
        return data

    @post_load(pass_original=True)
    def _country_of_links(self, data, original, **kwargs):
        named = bool(str((original or {}).get("country") or "").strip())
        first = None        # the first param given as a link
        for name in self.link_fields:
            country = refs.country_of(str((original or {}).get(name) or ""))
            if not country:
                continue
            if named and country != data["country"]:
                raise ValidationError(
                    f"The {name} link is from {refs.site(country).host[4:]}, but country says "
                    f"{data['country']}. Leave country out, or pass the id.", "country")
            if first and country != data["country"]:
                raise ValidationError(
                    f"The {first} link is from {refs.site(data['country']).host[4:]} and the {name} link from "
                    f"{refs.site(country).host[4:]}. Pass links of one site, or ids.", name)
            first = first or name
            data["country"] = country
        return data


def _price_order(data):
    low, high = data.get("price_min"), data.get("price_max")
    if low is not None and high is not None and low > high:
        raise ValidationError("price_min is above price_max.", "price_min")


_SORT = {"description": "relevance (the default), price_asc, price_desc, newest, discount (largest price drop first)"}
_SEARCH_SORT = {"description": _SORT["description"] + ", unit_price (lowest price per unit first)"}
_PRICE_MIN = {"description": "lowest price, in the country's currency"}
_PRICE_MAX = {"description": "highest price, in the country's currency"}
_IN_STOCK = {"description": "true: only products a shop can deliver now"}
_DEALS = {"description": "all: only products idealo marks as a deal; short_term: only those whose price dropped in the last days"}
_PAGE_60 = {"description": f"1-based page of 60 rows; the site serves pages 1 to {SEARCH_MAX_PAGE}"}


class ProductsSearchSchema(IdealoSchema):
    link_fields = ("category", "brand")
    query = QueryField(metadata={"description": "what to search for: words, a model number, a barcode"})
    category = CategoryRefField(required=False, load_default=None, metadata={
        "description": "only results of this category: a category id or an idealo category link"})
    brand = BrandRefField(required=False, load_default=None, metadata={
        "description": "only products of this brand: a brand id or an idealo brand link"})
    shop = ShopRefField(required=False, load_default=None, metadata={
        "description": "only products this shop sells: a shop id or an idealo shop link"})
    sort = ChoiceField(list(refs.SEARCH_SORTS), load_default="relevance", metadata=_SEARCH_SORT)
    price_min = Price(metadata=_PRICE_MIN)
    price_max = Price(metadata=_PRICE_MAX)
    in_stock = Flag(metadata=_IN_STOCK)
    deals = ChoiceField(list(refs.DEALS), metadata=_DEALS)
    page = PageField(max_page=SEARCH_MAX_PAGE, metadata=_PAGE_60)

    @validates_schema
    def _check(self, data, **kwargs):
        _price_order(data)


class LookupSchema(IdealoSchema):
    gtin = RefField(resolver=refs.resolve_gtin, metadata={
        "description": "the product's barcode: EAN-8, UPC-A, EAN-13 or GTIN-14 (digits; spaces and dashes are ignored)"})


class ProductSchema(IdealoSchema):
    link_fields = ("product",)
    product = ProductRefField(metadata={"description": "product id, or an idealo product link of any country site"})


class OffersSchema(ProductSchema):
    page = PageField(max_page=OFFERS_MAX_PAGE, metadata={"description": "1-based page of 20 offers"})
    sort = ChoiceField(refs.OFFER_SORTS, load_default="default", metadata={
        "description": "price (the default: lowest item price first) or total_price (lowest price with shipping first)"})
    condition = ChoiceField(["new", "used"], load_default="new", metadata={
        "description": "new (the default) or used (used and B-stock offers)"})
    in_stock = Flag(metadata={"description": "true: only offers the shop can deliver now"})
    free_return = Flag(metadata={"description": "true: only offers with a free return"})


class ReviewsSchema(ProductSchema):
    page = PageField(max_page=REVIEWS_MAX_PAGE, metadata={"description": "1-based page of 10 reviews"})
    sort = ChoiceField(refs.REVIEW_SORTS, load_default="relevance", metadata={
        "description": "relevance (the default), newest, or verified_first (reviews idealo collected from buyers first)"})
    rating = ChoiceField({str(n): n for n in range(1, 6)}, metadata={
        "description": "only reviews with this many stars (1 to 5)"})


class PriceHistorySchema(ProductSchema):
    period = ChoiceField(refs.PERIODS, load_default="3M", metadata={
        "description": "how far back: 1m, 3m (the default), 6m, 1y or 2y"})


class BulkSchema(IdealoSchema):
    products = RefField(resolver=refs.resolve_products, metadata={
        "description": f"1 to {refs.BULK_MAX} product ids or product links, separated by commas"})


class SuggestionsSchema(IdealoSchema):
    query = QueryField(max_length=100, metadata={"description": "the text typed so far"})
    limit = LimitField(default=10, max_size=SUGGESTIONS_MAX, metadata={
        "description": f"how many suggestions (default 10, at most {SUGGESTIONS_MAX})"})


class CategoriesListSchema(IdealoSchema):
    link_fields = ("category",)
    category = CategoryRefField(required=False, load_default=None, metadata={
        "description": "a group category (id or link) whose children to list; left out: the top two levels of the tree"})


class CategoryFiltersSchema(IdealoSchema):
    link_fields = ("category",)
    category = CategoryRefField(metadata={"description": "category id, or an idealo category link"})


class CategoryProductsSchema(CategoryFiltersSchema):
    query = QueryField(required=False, load_default=None, validate=max_length(200), metadata={
        "description": "search words inside the category"})
    filters = RefField(resolver=refs.resolve_filters, required=False, load_default=None, metadata={
        "description": "filter ids of this category, separated by commas (see /idealo/categories/filters): "
                       "filters of one group widen the list, filters of different groups narrow it"})
    sort = ChoiceField(list(refs.SORTS), load_default="relevance", metadata=_SORT)
    price_min = Price(metadata=_PRICE_MIN)
    price_max = Price(metadata=_PRICE_MAX)
    only_new = Flag(metadata={"description": "true: leave out products that only have used offers"})
    in_stock = Flag(metadata=_IN_STOCK)
    deals = ChoiceField(list(refs.DEALS), metadata=_DEALS)
    page = PageField(max_page=CATEGORY_MAX_PAGE, metadata={
        "description": f"1-based page of 36 rows; the site serves pages 1 to {CATEGORY_MAX_PAGE}"})

    @validates_schema
    def _check(self, data, **kwargs):
        _price_order(data)


class BrandProductsSchema(IdealoSchema):
    link_fields = ("brand", "category")
    brand = BrandRefField(metadata={"description": "brand id, or an idealo brand link"})
    query = QueryField(required=False, load_default=None, validate=max_length(200), metadata={"description": "search words inside the brand"})
    category = CategoryRefField(required=False, load_default=None, metadata={
        "description": "only the brand's products of this category: a category id or link"})
    sort = ChoiceField(list(refs.SEARCH_SORTS), load_default="relevance", metadata=_SEARCH_SORT)
    price_min = Price(metadata=_PRICE_MIN)
    price_max = Price(metadata=_PRICE_MAX)
    in_stock = Flag(metadata=_IN_STOCK)
    deals = ChoiceField(list(refs.DEALS), metadata=_DEALS)
    page = PageField(max_page=SEARCH_MAX_PAGE, metadata=_PAGE_60)

    @validates_schema
    def _check(self, data, **kwargs):
        _price_order(data)


class DealsListSchema(IdealoSchema):
    link_fields = ("category",)
    category = CategoryRefField(required=False, load_default=None, metadata={
        "description": "only deals of this category: a category id or link"})
    discount_min = ChoiceField({str(step): step for step in refs.DISCOUNTS}, metadata={
        "description": "smallest price drop in percent: 15, 25, 50 or 75"})
    short_term = Flag(metadata={"description": "true: only deals whose price dropped in the last days"})
    sort = ChoiceField(list(refs.SEARCH_SORTS), load_default="relevance", metadata=_SEARCH_SORT)
    price_min = Price(metadata=_PRICE_MIN)
    price_max = Price(metadata=_PRICE_MAX)
    # No in_stock: the deal pages answer the same rows with and without the site's in-stock
    # state (610,100 deals both ways, 2026-12-02), so it would filter nothing.
    page = PageField(max_page=SEARCH_MAX_PAGE, metadata=_PAGE_60)

    @validates_schema
    def _check(self, data, **kwargs):
        _price_order(data)


class ShopSchema(BaseSchema):
    shop = ShopRefField(metadata={"description": "shop id, or an idealo shop link"})


class ShopReviewsSchema(ShopSchema):
    page = PageField(max_page=SHOP_REVIEWS_MAX_PAGE, metadata={"description": "1-based page of 15 reviews"})
    sort = ChoiceField(list(refs.SHOP_REVIEW_SORTS), load_default="newest", metadata={
        "description": "newest (the default) or oldest first"})


class ShopProductsSchema(IdealoSchema):
    shop = ShopRefField(metadata={"description": "shop id, or an idealo shop link"})
    query = QueryField(required=False, load_default=None, validate=max_length(200), metadata={"description": "search words inside the shop's range"})
    sort = ChoiceField(list(refs.SEARCH_SORTS), load_default="relevance", metadata=_SEARCH_SORT)
    price_min = Price(metadata=_PRICE_MIN)
    price_max = Price(metadata=_PRICE_MAX)
    in_stock = Flag(metadata=_IN_STOCK)
    deals = ChoiceField(list(refs.DEALS), metadata=_DEALS)
    page = PageField(max_page=SEARCH_MAX_PAGE, metadata=_PAGE_60)

    @validates_schema
    def _check(self, data, **kwargs):
        _price_order(data)


class TrendingSchema(IdealoSchema):
    pass
