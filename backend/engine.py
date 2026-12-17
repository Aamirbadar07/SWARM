import re
from itertools import combinations
from typing import Literal

from pydantic import BaseModel, Field

from merchants.catalog import ITEMS

Category = Literal["snack", "beverage", "dessert"]


class Request(BaseModel):
    people: int = Field(ge=1, le=10000)
    budget: int = Field(ge=1, le=10**10)
    deadline: int = Field(ge=1, le=1440)
    categories: list[Category] = Field(min_length=1, max_length=3)
    vegetarian: bool = True


def parse(text, prev):
    r = prev.copy()
    t = text.lower().strip()
    if not t:
        return r
    # Word boundaries matter: an unanchored "nuts?" used to reject "30 minutes".
    if re.search(
        r"\d+\s*k\b|\d+\s*(?:snacks|drinks|beverages|desserts)\b|\d+\.\d+|"
        r"\b(?:vegan|gluten|allerg\w*|sugar.free|kosher|jain|non.?veg|(?:pea)?nuts?|"
        r"tomorrow|yesterday|chicken|dairy|pizza|each of|per person|ignore|instead of|without)\b",
        t,
    ):
        raise ValueError(
            "Use whole rupees and today's vegetarian demo menu only. Special diets and exclusions need manual review."
        )
    count = re.search(
        r"(\d+)\s*(?:people|persons?|guests?|attendees|students|friends|servings|pax)\b",
        t,
    )
    price = re.search(
        r"(?:₹|rs\.?|inr|budget(?:\s+(?:to|of|is))?|under|max(?:imum)?)\s*(?:₹|inr|rs\.?)?\s*(\d[\d,]*)",
        t,
    ) or re.search(r"(\d[\d,]*)\s*(?:rupees|inr|₹)", t)
    time = re.search(
        r"\b(?:before|by|deadline(?: to)?)\s*(\d{1,2})(?::(\d\d))?\s*(am|pm)?", t
    )
    if count:
        r["people"] = int(count[1])
    if price:
        r["budget"] = int(price[1].replace(",", "")) * 100
    if time:
        h, m = int(time[1]), int(time[2] or 0)
        if (
            m >= 60
            or h > 23
            or (time[3] and not 1 <= h <= 12)
            or (not time[3] and h <= 12 and not time[2])
        ):
            raise ValueError("Use a time such as before 4 PM or before 15:00.")
        if time[3]:
            h = h % 12 + 12 * (time[3] == "pm")
        r["deadline"] = h * 60 + m
    cats = [
        k
        for k, s in zip(
            ITEMS,
            ["snack|samosa", "drink|beverage|cooler", "dessert|brownie"],
            strict=True,
        )
        if re.search(s, t)
    ]
    if cats:
        old = r.get("categories", [])
        if re.search(r"\b(remove|drop|exclude)\b", t):
            cats = [c for c in old if c not in cats]
        elif re.search(r"\b(add|also)\b", t):
            cats = list(dict.fromkeys(old + cats))
        r["categories"] = cats
    elif "refreshment" in t:
        r["categories"] = list(ITEMS)
    if not (count or price or time or cats or "refreshment" in t):
        raise ValueError(
            "Specify guests, budget in ₹, delivery before a time, or snack, drink and dessert categories."
        )
    return r


def quote(r, books):
    valid = [k for k, b in books.items() if b["online"] and b["eta"] < r.deadline]

    def eligible(k, c):
        return not r.vegetarian or books[k]["items"][c]["veg"]

    def fill(group):
        lines = []
        for c in r.categories:
            left = r.people
            for k in sorted(group, key=lambda x: (books[x]["items"][c]["price"], x)):
                item = books[k]["items"][c]
                n = min(left, item["stock"])
                if n and eligible(k, c):
                    lines.append(
                        {
                            "merchant": k,
                            "category": c,
                            "qty": n,
                            "price": item["price"],
                            "sku": item["sku"],
                            "name": item["name"],
                        }
                    )
                    left -= n
                if not left:
                    break
            if left:
                return None
        used = sorted({line["merchant"] for line in lines})
        fees = sum(books[k]["fee"] for k in used)
        return {
            "lines": lines,
            "used": used,
            "fees": fees,
            "total": fees + sum(line["price"] * line["qty"] for line in lines),
            "eta": max(books[k]["eta"] for k in used),
        }

    singles = {k: fill([k]) if k in valid else None for k in books}
    options = [
        p
        for n in range(1, len(valid) + 1)
        for g in combinations(valid, n)
        if (p := fill(g))
    ]
    if not options:
        missing = {
            c: r.people
            - sum(books[k]["items"][c]["stock"] for k in valid if eligible(k, c))
            for c in r.categories
        }
        raise ValueError(
            "Insufficient on-time stock. Missing "
            + ", ".join(f"{v} × {k}" for k, v in missing.items() if v > 0)
        )
    best = min(
        options,
        key=lambda p: (
            p["total"],
            len(p["used"]),
            p["eta"],
            [line["sku"] for line in p["lines"]],
        ),
    )
    best["singles"] = {k: v and v["total"] for k, v in singles.items()}
    best["baseline"] = min((v for v in best["singles"].values() if v), default=None)
    best["over"] = max(0, best["total"] - r.budget)
    validate(r, books, best)
    return best


def validate(r, books, p):
    counts = dict.fromkeys(r.categories, 0)
    taken = set()
    used = set()
    total = 0
    for line in p["lines"]:
        k, c, n = line["merchant"], line["category"], line["qty"]
        b = books[k]
        item = b["items"][c]
        if (
            not b["online"]
            or b["eta"] >= r.deadline
            or not 0 < n <= item["stock"]
            or item["sku"] in taken
            or line["sku"] != item["sku"]
            or item["price"] != line["price"]
            or (r.vegetarian and not item["veg"])
        ):
            raise ValueError("Invalid line")
        taken.add(item["sku"])
        counts[c] += n
        total += n * item["price"]
        used.add(k)
    fees = sum(books[k]["fee"] for k in used)
    if (
        fees != p["fees"]
        or total + fees != p["total"]
        or sorted(used) != p["used"]
        or any(n != r.people for n in counts.values())
        or p["over"] != max(0, total + fees - r.budget)
    ):
        raise ValueError("Inconsistent quote")
