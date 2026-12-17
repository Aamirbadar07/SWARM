"""Isolated sandbox price books. All money is integer paise."""

import asyncio
import os

from fastapi import FastAPI

BOOKS = {
    "A": ("Garden Kitchen", 855, 80, [24, 32, 40]),
    "B": ("Citrus Market", 885, 100, [39, 18, 35]),
    "C": ("Cocoa Corner", 915, 120, [40, 30, 30]),
}
ITEMS = {
    "snack": "Vegetable samosa",
    "beverage": "Lime cooler",
    "dessert": "Eggless brownie",
}


def seed():
    return {
        k: {
            "name": name,
            "eta": eta,
            "fee": 10000,
            "online": True,
            "version": 1,
            "items": {
                c: {
                    "sku": k + "-" + c[0].upper(),
                    "name": label,
                    "price": p * 100,
                    "stock": n,
                    "veg": True,
                }
                for (c, label), p in zip(ITEMS.items(), prices, strict=True)
            },
        }
        for k, (name, eta, n, prices) in BOOKS.items()
    }


class MerchantAdapter:
    def __init__(self, key, book):
        self.key, self.book = key, book

    async def offers(self):
        if not self.book["online"]:
            raise ConnectionError("Offline")
        return self.book

    def reserve(self, lines):
        # Held under the parent SQLite write transaction until commit or rollback.
        for line in lines:
            item = self.book["items"][line["category"]]
            if (
                not self.book["online"]
                or item["stock"] < line["qty"]
                or line["price"] != item["price"]
            ):
                raise ValueError("Offer changed")
            item["stock"] -= line["qty"]
        self.book["version"] += 1


async def discover(books):
    results = await asyncio.gather(
        *(
            asyncio.wait_for(MerchantAdapter(k, b).offers(), 2)
            for k, b in books.items()
        ),
        return_exceptions=True,
    )
    return {k: r for k, r in zip(books, results, strict=True) if isinstance(r, dict)}


app = FastAPI()


@app.get("/catalog")
def catalog():
    return seed()[os.environ.get("MERCHANT_ID", "A")]


@app.get("/.well-known/ucp")
def profile():
    return {
        "ucp": {
            "version": "2026-01-23",
            "services": {},
            "payment_handlers": {},
            "capabilities": {},
        }
    }
