"""Reference resolvers and the country table for /idealo/*.

idealo runs six country sites on one catalog: a product, a shop, a brand
and a category keep their numeric id on every site; only the host, the
locale, the currency and the words in a link's path change (captured
2026-12-02, probes/country_links.py of the research folder):

    de  www.idealo.de     /preisvergleich/OffersOfProduct/<id>_-<slug>.html
    at  www.idealo.at     the same paths as de
    uk  www.idealo.co.uk  /compare/<id>/<slug>.html
    fr  www.idealo.fr     /prix/<id>/<slug>.html
    it  www.idealo.it     /confronta-prezzi/<id>/<slug>.html
    es  www.idealo.es     /precios/<id>/<slug>.html

A product link opens with any slug (it redirects to its own), so an id is
enough to build one. Shop pages exist on www.idealo.de only (the at and uk
shop links redirect there, fr / it / es answer 404).
"""
import re
from urllib.parse import urlsplit

DEFAULT_COUNTRY = "de"


class Site:
    """One country site: where it lives and how its links are written."""

    def __init__(self, country, host, locale, site_id, currency, product, brand, category):
        self.country = country
        self.host = host
        self.origin = "https://" + host
        self.locale = locale                    # the csr modules' `locale` (de_DE)
        self.review_locale = locale.replace("_", "-")   # the review call writes it de-DE
        self.site_id = site_id                  # the price chart's /sites/<n>/
        self.currency = currency
        self._product = product
        self._brand = brand
        self._category = category

    def product_link(self, product_id):
        return self.origin + self._product.format(product_id)

    def brand_link(self, brand_id):
        return self.origin + self._brand.format(brand_id)

    def category_link(self, category_id):
        return self.origin + self._category.format(category_id)


SITES = {site.country: site for site in (
    Site("de", "www.idealo.de", "de_DE", 1, "EUR", "/preisvergleich/OffersOfProduct/{}.html",
         "/preisvergleich/Hersteller/{}.html", "/preisvergleich/ProductCategory/{}.html"),
    Site("at", "www.idealo.at", "de_AT", 2, "EUR", "/preisvergleich/OffersOfProduct/{}.html",
         "/preisvergleich/Hersteller/{}.html", "/preisvergleich/ProductCategory/{}.html"),
    Site("uk", "www.idealo.co.uk", "en_GB", 3, "GBP", "/compare/{}/p.html", "/man/{}.html", "/cat/{}/c.html"),
    Site("fr", "www.idealo.fr", "fr_FR", 4, "EUR", "/prix/{}/p.html", "/fabricant/{}.html", "/cat/{}/c.html"),
    Site("it", "www.idealo.it", "it_IT", 10, "EUR", "/confronta-prezzi/{}/p.html", "/produttore/{}.html",
         "/cat/{}/c.html"),
    Site("es", "www.idealo.es", "es_ES", 11, "EUR", "/precios/{}/p.html", "/fabricante/{}.html", "/cat/{}/c.html"),
)}
COUNTRIES = tuple(SITES)
COUNTRY_ALIASES = {"gb": "uk"}
_HOSTS = {site.host[4:]: site.country for site in SITES.values()}     # idealo.de -> de

SHOP_SITE = SITES["de"]         # the one site with shop pages


def shop_link(shop_id):
    return f"{SHOP_SITE.origin}/preisvergleich/Shop/{shop_id}.html"


def site(country):
    return SITES[country or DEFAULT_COUNTRY]


def country_of(value):
    """The country of an idealo link ('de', 'uk', ...); None for a bare id
    and for anything that is not a link to one of the six sites."""
    text = (value or "").strip()
    if "idealo." not in text.lower():
        return None
    if "://" not in text:
        text = "https://" + text
    host = (urlsplit(text).hostname or "").lower()
    host = host[4:] if host.startswith("www.") else host
    return _HOSTS.get(host)


_ID = r"(\d{1,12})"
_PRODUCT_LINK = re.compile(r"/(?:OffersOfProduct|compare|prix|confronta-prezzi|precios)/" + _ID + r"(?![\d])", re.I)
_SHOP_LINK = re.compile(r"/(?:preisvergleich/Shop|shop)/" + _ID + r"(?![\d])", re.I)
_BRAND_LINK = re.compile(r"/(?:Hersteller|man|fabricant|produttore|fabricante)/" + _ID + r"(?![\d])", re.I)
_CATEGORY_LINK = re.compile(
    r"/(?:ProductCategory|SubProductCategory|MainSearchProductCategory|deals|cat|pcat|prechcat|mscat)/" + _ID + r"(?![\d])",
    re.I)


def _resolve(value, pattern, what, example):
    text = (value or "").strip()
    if text.isdigit() and len(text) <= 12:
        return str(int(text))
    if "idealo." in text.lower():
        if country_of(text) is None:
            raise ValueError(f"Not a link to one of idealo's sites ({', '.join(s.host for s in SITES.values())}).")
        match = pattern.search(urlsplit(text if "://" in text else "https://" + text).path)
        if match:
            return str(int(match.group(1)))
        raise ValueError(f"This idealo link is not a {what} link (expected one like {example}).")
    raise ValueError(f"Must be a {what} id (digits) or an idealo {what} link like {example}.")


def resolve_product(value):
    """A product id ('203248697') or a product link of any country site -> the id."""
    return _resolve(value, _PRODUCT_LINK, "product",
                    "https://www.idealo.de/preisvergleich/OffersOfProduct/203248697_-iphone-15-128gb-blau-apple.html")


def resolve_shop(value):
    """A shop id ('302342') or a shop link -> the id."""
    return _resolve(value, _SHOP_LINK, "shop", "https://www.idealo.de/preisvergleich/Shop/302342.html")


def resolve_brand(value):
    """A brand id ('11880') or a brand link -> the id."""
    return _resolve(value, _BRAND_LINK, "brand", "https://www.idealo.de/preisvergleich/Hersteller/11880.html")


def resolve_category(value):
    """A category id ('19116') or a category link (a filtered or paged one too) -> the id."""
    return _resolve(value, _CATEGORY_LINK, "category", "https://www.idealo.de/preisvergleich/ProductCategory/19116.html")


_GTIN = re.compile(r"^\d{8}$|^\d{12,14}$")


def resolve_gtin(value):
    """A barcode as printed (EAN-8, UPC-A, EAN-13, GTIN-14; spaces and dashes allowed) -> its digits."""
    digits = re.sub(r"[\s-]", "", value or "")
    if not _GTIN.match(digits):
        raise ValueError("Must be a barcode of 8, 12, 13 or 14 digits (EAN / UPC / GTIN).")
    return digits


def resolve_filters(value):
    """'1827298, 9563513' -> ['1827298', '9563513'] (the filter ids categories/filters lists)."""
    ids = [part.strip() for part in (value or "").split(",") if part.strip()]
    if not ids or len(ids) > 20 or not all(part.isdigit() and len(part) <= 12 for part in ids):
        raise ValueError("Must be one to 20 filter ids separated by commas (see /idealo/categories/filters).")
    return list(dict.fromkeys(ids))


def resolve_products(value):
    """'203248697, <a product link>, ...' -> the ids, in order, without repeats (1 to 20)."""
    parts = [part.strip() for part in (value or "").split(",") if part.strip()]
    if not parts:
        raise ValueError("Must be one to 20 product ids or product links separated by commas.")
    ids = list(dict.fromkeys(resolve_product(part) for part in parts))
    if len(ids) > BULK_MAX:
        raise ValueError(f"At most {BULK_MAX} products per call (the site's own limit).")
    return ids


BULK_MAX = 20                # the site's bulk call takes 1 to 20 items (50 -> HTTP 400, 2026-11-28)

# What a caller types -> the token the site's search modules read (`sort`) and
# the token /mvc/metadata reads (the same token, as `sortKey`).
SORTS = {"relevance": None, "price_asc": "PRICE_ASC", "price_desc": "PRICE_DESC", "newest": "CREATION_DATE_DESC",
         "discount": "DISCOUNT_DESC"}
SEARCH_SORTS = dict(SORTS, unit_price="BASE_PRICE_ASC")       # the all-category search also sorts by price per unit
DEALS = {"all": "onlyBargain", "short_term": "onlyShortTermBargain"}
DISCOUNTS = (15, 25, 50, 75)          # the deal page's own discount steps
OFFER_SORTS = {"price": "default", "total_price": "btpb"}
REVIEW_SORTS = {"relevance": "relevance", "newest": "creation_date", "verified_first": "internalProvider"}
PERIODS = {"1m": "1M", "3m": "3M", "6m": "6M", "1y": "1Y", "2y": "2Y"}
SHOP_REVIEW_SORTS = {"newest": None, "oldest": "ASC"}
