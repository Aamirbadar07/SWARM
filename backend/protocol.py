"""Read-only mappings, no payment handlers or protocol claims."""

import json
from functools import lru_cache
from pathlib import Path

from jsonschema import Draft202012Validator
from referencing import Registry, Resource


@lru_cache
def checkout_validator():
    docs = [
        json.loads(f.read_text(encoding="utf8"))
        for f in (Path(__file__).resolve().parents[1] / "shared" / "ucp").glob("*.json")
    ]
    reg = Registry().with_resources((d["$id"], Resource.from_contents(d)) for d in docs)
    return Draft202012Validator(
        next(d for d in docs if d.get("name") == "dev.ucp.shopping.checkout"),
        registry=reg,
    )


def export(d, k):
    plan = d["plan"]
    lines = []
    for line in plan["lines"]:
        if line["merchant"] != k:
            continue
        lines.append(
            {
                "id": line["sku"],
                "item": {
                    "id": line["sku"],
                    "title": line["name"],
                    "price": line["price"],
                },
                "quantity": line["qty"],
                "totals": [{"type": "total", "amount": line["price"] * line["qty"]}],
            }
        )
    subtotal = sum(line["totals"][0]["amount"] for line in lines)
    fee = d["books"][k]["fee"]
    result = {
        "ucp": {"version": "2026-01-23", "payment_handlers": {}},
        "id": plan["digest"] + "-" + k,
        "status": "completed" if d["order"] else "incomplete",
        "currency": "INR",
        "line_items": lines,
        "links": [],
        "totals": [
            {"type": "subtotal", "amount": subtotal},
            {"type": "fulfillment", "amount": fee},
            {"type": "total", "amount": subtotal + fee},
        ],
    }
    checkout_validator().validate(result)
    return result
