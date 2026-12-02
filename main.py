"""Use the scraper straight from Python, no server needed.

    python main.py

Each call validates its params with the same schema the API uses (so the
defaults apply) and returns the same JSON the API does, except that a list
keeps its `pagination` block instead of next / previous links. The results
are written to output/*.json. Only the price history opens Chrome (to earn
Akamai's cookie); every other call is plain HTTP.
"""
import json
import os

from idealo import api, schemas
from schema_fields import load_query

os.makedirs("output", exist_ok=True)


def run(schema_cls, impl, **params):
    data, error = load_query(schema_cls, {k: str(v) for k, v in params.items()})
    if error:
        raise ValueError(error)
    return impl(**data)


def save(name, data):
    path = os.path.join("output", name)
    with open(path, "w") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print(f"saved {path}")


if __name__ == "__main__":
    # The iPhone 17 256GB Black's full record: GTIN, price range, 80+ specs, variants, pros & cons and 20 offers
    save("products_details.json", run(schemas.ProductSchema, api.products_details, product='207673491'))

    # The same record, found by its barcode
    save("products_lookup.json", run(schemas.LookupSchema, api.products_lookup, gtin='0195950643404'))

    # What idealo suggests for "apple": products, brands and categories with their ids
    save("products_suggestions.json", run(schemas.SuggestionsSchema, api.products_suggestions, query='apple'))
