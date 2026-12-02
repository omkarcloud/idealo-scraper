"""Cache TTL per /idealo/* endpoint (cache.py, keyed on the validated
params). idealo is a price comparison: prices and offer lists move within
the hour, a product's description and a shop's profile within days.
"""
from datetime import timedelta

# Result lists (search, category, brand, shop, deals): the rows carry the lowest price of each product.
LIST_CACHE = timedelta(minutes=30)
# A barcode -> product id mapping does not move; the lookup answers the product, which is cached as below.
GTIN_CACHE = timedelta(days=7)
# The parsed product page: its price range and the first 20 offers.
PRODUCT_PAGE_CACHE = timedelta(minutes=30)
# Specifications, pros and cons, questions, test reports: editorial content.
PRODUCT_DETAILS_CACHE = timedelta(hours=24)
# One page of offers: prices and stock change through the day.
OFFERS_CACHE = timedelta(minutes=20)
# Product reviews arrive a few a week.
REVIEWS_CACHE = timedelta(hours=12)
# The price chart gains one point a day.
PRICE_HISTORY_CACHE = timedelta(hours=6)
# The lowest price abroad follows the offers of the other sites.
INTERNATIONAL_PRICES_CACHE = timedelta(hours=1)
# Product cards of the bulk call carry prices.
BULK_CACHE = timedelta(minutes=30)
# Suggestions follow the catalog and what is trending.
SUGGESTIONS_CACHE = timedelta(hours=12)
# The category tree changes when idealo reorganises it.
CATEGORIES_CACHE = timedelta(days=3)
# A category's filter ids are stable; their counts move with the catalog.
FILTERS_CACHE = timedelta(hours=12)
# A shop's profile, ratings and its newest reviews.
SHOP_CACHE = timedelta(hours=12)
SHOP_REVIEWS_CACHE = timedelta(hours=6)
# The trending list is rebuilt by the site about once a day.
TRENDING_CACHE = timedelta(hours=3)
