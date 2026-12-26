# 🚀 Idealo Scraper

Idealo Scraper is a **free and open-source** scraper that gets you **unlimited** detailed Idealo data for free.

## ✨ What Can I Get?

- 🛒 **Full records of every product on 6 idealo sites** — GTIN, brand, price range, 80+ specs, variants, pros & cons, test grades and energy label
- 💶 **606M+ offers from 50,000 shops** — price, shipping, total price, delivery dates, payment methods, shop rating, new or used
- 📉 **Up to 2 years of daily prices** — the lowest price of every day with its average, low and high, plus the price on idealo's other country sites
- 🔥 **1.75M+ live deals and every review** — price drops in percent, product reviews with stars, shop reviews back to 2005 and shop ratings by month

## 🛒 Example: A Full Idealo Product

```json
{
  "id": "207673491",
  "name": "Apple iPhone 17 256GB Schwarz",
  "link": "https://www.idealo.de/preisvergleich/OffersOfProduct/207673491_-iphone-17-256gb-schwarz-apple.html",
  "brand": "Apple",
  "gtin": "0195950643404",
  "categories": [{ "id": "19116", "name": "Handys & Smartphones" }],
  "features": ["6,3 Zoll", "120 Hz", "48 MP"],
  "energy_class": "A",
  "rating": 4.72,
  "review_count": 369,
  "pricing": { "currency": "EUR", "price_min": 849.9, "price_max": 1626.55, "offer_count": 61, "new_from": 849.9, "used_from": 779 },
  "variant_options": [{ "name": "interner Speicher", "values": ["256 GB", "512 GB"] }],
  "specifications": [{ "group": "EU-Energielabel", "name": "Akkulaufzeit pro Ladezyklus", "values": ["41h 0min"] }],
  "pros": ["größeres, helleres OLED-Display", "wasserdichtes Gehäuse"],
  "cons": ["Speicher nicht erweiterbar"],
  "offers": [
    {
      "position": 1,
      "title": "Apple iPhone 17 - 256GB Schwarz - Neuware Differenzbesteuert",
      "price": 849.9,
      "total_price": 849.9,
      "delivery": { "earliest_date": "2026-12-09", "latest_date": "2026-12-11", "carriers": ["GLS", "DHL", "Fedex"] },
      "shop": { "name": "smartport.de (Marktplatzhändler)", "rating": 4.3, "rating_count": 2003 }
    }
  ]
}
```

*Trimmed for readability.*

## 🚀 Unlimited Free Idealo Data — Get It in 60 Seconds

1️⃣ Clone and install:
```bash
git clone https://github.com/omkarcloud/idealo-scraper
cd idealo-scraper
python -m pip install -r requirements.txt
```

2️⃣ Start the API:
```bash
python run.py
```

Idealo works from your own connection. Every endpoint is plain HTTP, except the price history: it opens Chrome about once an hour to earn Akamai's cookie.

If the price history answers 502 (Akamai did not validate Chrome on your connection), set `IDEALO_PROXY=http://user:pass@host:port` to a datacenter proxy and keep going.

3️⃣ Get your first data:
```bash
curl "http://localhost:8000/products/details?product=207673491"
```

```json
{
  "id": "207673491",
  "country": "de",
  "name": "Apple iPhone 17 256GB Schwarz",
  "variant_name": "256GB Schwarz",
  "link": "https://www.idealo.de/preisvergleich/OffersOfProduct/207673491_-iphone-17-256gb-schwarz-apple.html",
  "brand": "Apple",
  "gtin": "0195950643404",
  "main_product_id": "207643424",
  "main_product_name": "Apple iPhone 17",
  "categories": [{ "id": "19116", "name": "Handys & Smartphones" }],
  "energy_class": "A",
  "rating": 4.72,
  "review_count": 369,
  "pricing": { "currency": "EUR", "price_min": 849.9, "price_max": 1626.55, "offer_count": 61, "is_in_stock": true, "new_from": 849.9, "used_from": 787.55 },
  "variant_options": [{ "name": "Farbe", "values": ["blau", "grün", "schwarz"] }],
  "offers_total_count": 61
}
```

All 18 endpoints are now live at `http://localhost:8000`.

## 📚 Endpoints

18 endpoints cover everything you need.

| Endpoint | Path | Returns |
|---|---|---|
| Product Details / Barcode Lookup | `/products/details`, `/products/lookup` | The whole product in one call, by id, link or barcode |
| Search Suggestions | `/products/suggestions` | What idealo suggests as you type, with ids and links |
| Search Products | `/products/search` | Any search with 7 filters and 6 sorts, 60 per page |
| Product Offers | `/products/offers` | Every shop's price, shipping, delivery dates and shop rating |
| Price History | `/products/price-history` | The lowest price of every day, up to 2 years back |
| Product Reviews | `/products/reviews` | Every review with stars, text, source and verified flag |
| International Prices | `/products/international-prices` | The same product's price on idealo's other country sites |
| Bulk Products | `/products/bulk` | Up to 20 products with price and rating in one call |
| Deals | `/deals/list` | Live price drops by category, discount and price |
| Brand Products | `/brands/products` | Every product of a brand, filtered and sorted |
| Shop Details | `/shops/details` | A shop's rating, address, website, payment and shipping (website contacts: hosted API only) |
| Shop Reviews / Shop Products | `/shops/reviews`, `/shops/products` | A shop's reviews back to 2005 and everything it sells |
| Categories / Category Products / Category Filters | `/categories/list`, `/categories/products`, `/categories/filters` | The category tree, any category's products and its filters |
| Trending Searches | `/searches/trending` | What shoppers search for right now, with growth |

## 🔍 Exploring Parameters

The same API is hosted on Omkar Cloud, and its playground is the easiest place to try parameters and see raw responses. Once a request looks right, run it locally for **unlimited free** data.

1. [Try the endpoints in the playground](https://www.omkar.cloud/tools/idealo-scraper/playground?utm_source=github&utm_medium=readme&utm_campaign=idealo-scraper&utm_content=exploring-parameters). Every parameter is pre-filled, so you see real data in one click. No sign-up needed.
2. [Sign up free](https://www.omkar.cloud/auth/sign-up?redirect=/tools/idealo-scraper/playground&utm_source=github&utm_medium=readme&utm_campaign=idealo-scraper&utm_content=exploring-parameters-sign-up) for 1,000 calls every month, no credit card.
3. Open the **Code** tab, copy the code, replace `https://idealo-scraper.omkar.cloud` with `http://localhost:8000` and drop the `API-Key` header. It now runs against your local API.

```python
import requests

# copied from the playground, host swapped for the local API
response = requests.get(
    "http://localhost:8000/products/details",
    params={"product": "207673491"},
)
print(response.json())
```

## 💬 Have Questions? We Have Answers.

You're a developer — we know how hard completing a project can be. So we offer full support: just message us and we'll reply ✅ with a solution within 1 working day.

[![Message Us on WhatsApp about Idealo Scraper](https://raw.githubusercontent.com/omkarcloud/assets/master/images/whatsapp-us.png)](https://www.omkar.cloud/l/idealo-scraper-github-whatsapp)

[![Ask Us by Email about Idealo Scraper](https://raw.githubusercontent.com/omkarcloud/assets/master/images/ask-on-email.png)](mailto:happy.to.help@omkar.cloud?subject=Help%20with%20Idealo%20Scraper%20API&body=I%20need%20help%20using%20the%20Idealo%20Scraper%20API.)

## ⚡ Popular Scrapers by Omkar Cloud

- [**Google Maps Scraper (3,100+ GitHub Stars)**](https://github.com/omkarcloud/google-maps-scraper) — type "dentists in New York", get every business as a ready-to-call lead list: phones, emails, websites & reviews. Up to 100K free leads/month.
- [**G2 Scraper**](https://www.omkar.cloud/tools/g2-scraper) — G2 product details, ratings & AI-found contacts
- [**Website Email Contact Scraper**](https://www.omkar.cloud/tools/website-email-contact-scraper) — emails, phones & socials from any website
- [**AliExpress Scraper**](https://www.omkar.cloud/tools/aliexpress-scraper-api) — live product details, SKU variants, stock & shipping
- [**Booking Scraper**](https://www.omkar.cloud/tools/booking-scraper) — Booking.com hotels: prices, ratings, rooms & amenities
- [**Etsy Scraper**](https://www.omkar.cloud/tools/etsy-scraper) — Etsy products: prices, discounts, shops & variations

## ⭐ Love It? [Star It ⭐!](https://github.com/omkarcloud/idealo-scraper)

Star the repo ⭐ and become my star hero!

It's just 1 click, but it means the world to me.

[![Star us on GitHub](https://raw.githubusercontent.com/omkarcloud/google-maps-scraper/master/screenshots/star-us.png)](https://github.com/omkarcloud/idealo-scraper)
