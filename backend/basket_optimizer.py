"""Provider-neutral multi-seller basket optimizer & independent illustrative sample grocery.

Strictly isolated from:
- `backend/engine.py` (sandbox event planner)
- `backend/live_basket.py` (keeps `ProviderId = Literal["instamart", "zepto"]` untouched)
- `backend/ucp_api.py` (never feeds catalog/sample IDs into UCP checkout)

All monetary math uses integer minor units (INR paise: 100 paise = ₹1).
"""

from __future__ import annotations

import itertools
import math
import re
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

from backend.live_basket import (
    BaseUnit,
    UnitName,
    iso_ist,
    normalize_unit_amount,
    parse_pack_spec_from_text,
    sanitize_untrusted_text,
)

OfferSource = Literal["shopify_catalog", "sample_grocery"]
FeeBasis = Literal["confirmed_basket_fee", "items_only_shipping_at_store"]
WinningMode = Literal["split", "single_store", "none"]
MatchTier = Literal["exact", "alternative", "ineligible"]

MAX_CANDIDATES_PER_ITEM = 8
MAX_COMBINATIONS = 25_000

_FORMULATION_PATTERNS: tuple[tuple[str, str], ...] = (
    ("plant_based", r"\b(?:plant[\s-]*based|vegan)\b"),
    ("sugar_free", r"\b(?:sugar[\s-]*free|zero[\s-]*sugar|no[\s-]*added[\s-]*sugar)\b"),
    ("gluten_free", r"\bgluten[\s-]*free\b"),
    ("organic", r"\borganic\b"),
    ("crunchy", r"\bcrunchy\b"),
    ("smooth", r"\b(?:smooth|creamy)\b"),
    ("dark", r"\bdark\b"),
    ("decaf", r"\bdecaf\b"),
    ("unsalted", r"\bunsalted\b"),
    ("mini", r"\b(?:mini|travel[\s-]*pack|sachet)\b"),
    ("combo", r"\b(?:combo|assorted|bundle|twin[\s-]*pack)\b"),
)


class SellerOffer(BaseModel):
    """Normalized offer carrying distinct connector source vs true seller identity."""

    source: OfferSource
    offer_id: str
    seller_id: str
    seller_name: str
    seller_domain: str = ""
    product_cluster_id: str = ""
    variant_id: str = ""
    title: str
    brand: str = ""
    options_text: str = ""
    formulation_tags: list[str] = Field(default_factory=list)
    pack_count: int = Field(default=1, ge=1)
    unit_size: float = Field(gt=0)
    unit: UnitName = "count"
    normalized_amount: int = Field(ge=1)
    normalized_unit: BaseUnit = "count"
    currency: str = "INR"
    price_paise: int = Field(gt=0)
    unit_price_paise: int | None = None  # per 100g / 100ml, or per 1 count
    available: bool = True
    stock_qty: int | None = Field(default=None, ge=0)
    destination_country: str = "IN"
    destination_postal_code: str = ""
    ships_from_india: bool = False
    shipping_estimate_paise: int | None = Field(default=None, ge=0)
    shipping_estimate_title: str = ""
    shipping_currency: str | None = None
    delivery_estimate: str = ""
    observed_at: str = Field(default_factory=iso_ist)
    url: str | None = None
    image_url: str | None = None
    unknown_fields: list[str] = Field(default_factory=list)


class BasketItemRequest(BaseModel):
    item_id: str = Field(min_length=1, max_length=64)
    query: str = Field(min_length=1, max_length=120)
    quantity: int = Field(default=1, ge=1, le=50)
    required_amount: int | None = Field(default=None, ge=1)
    required_unit: BaseUnit | None = None
    expected_brand: str = ""
    expected_tags: list[str] = Field(default_factory=list)
    locked_offer_id: str | None = None
    locked_seller_id: str | None = None
    include_alternatives: bool = False


class EvaluatedSellerOffer(BaseModel):
    offer: SellerOffer
    match_tier: MatchTier
    packs_needed: int | None = None
    line_subtotal_paise: int | None = None
    mismatch_reasons: list[str] = Field(default_factory=list)


class ItemEvaluationResult(BaseModel):
    item_id: str
    query: str
    quantity: int
    required_amount: int | None = None
    required_unit: BaseUnit | None = None
    exact: list[EvaluatedSellerOffer] = Field(default_factory=list)
    alternatives: list[EvaluatedSellerOffer] = Field(default_factory=list)
    ineligible: list[EvaluatedSellerOffer] = Field(default_factory=list)
    excluded_currency_count: int = 0
    distinct_exact_sellers: int = 0


class BasketLineAllocation(BaseModel):
    item_id: str
    query: str
    offer_id: str
    seller_id: str
    seller_name: str
    title: str
    options_text: str = ""
    packs: int
    unit_price_paise: int
    line_subtotal_paise: int
    shipping_estimate_paise: int | None = None
    shipping_estimate_title: str = ""
    url: str | None = None
    match_tier: MatchTier = "exact"


class SellerBreakdown(BaseModel):
    seller_id: str
    seller_name: str
    seller_domain: str = ""
    item_count: int
    items_subtotal_paise: int
    delivery_fee_paise: int | None = None
    total_paise: int
    store_url: str | None = None


class BasketPlan(BaseModel):
    mode: Literal["split", "single_store"]
    lines: list[BasketLineAllocation]
    sellers: list[SellerBreakdown]
    items_subtotal_paise: int
    delivery_total_paise: int | None = None
    total_paise: int
    seller_count: int


class BasketComparisonResult(BaseModel):
    source: OfferSource
    currency: str = "INR"
    fee_basis: FeeBasis
    fee_label: str
    partial_coverage: bool
    coverage_note: str
    winning_mode: WinningMode
    recommended: BasketPlan | None = None
    split_plan: BasketPlan | None = None
    single_store_baseline: BasketPlan | None = None
    savings_paise: int | None = None
    savings_basis: str = ""
    explanation: str
    item_results: list[ItemEvaluationResult] = Field(default_factory=list)
    checked_at: str = Field(default_factory=iso_ist)


def extract_formulation_tags(text: str) -> list[str]:
    low = (text or "").lower()
    tags: list[str] = []
    for tag, pat in _FORMULATION_PATTERNS:
        if re.search(pat, low):
            tags.append(tag)
    return tags


def parse_pack_spec_options_first(
    options_text: str,
    title: str,
) -> tuple[int, Decimal, UnitName] | None:
    """Parse pack specification from variant `options` FIRST so `100g * 3pkt` -> 300g, not 100g."""
    for raw in (options_text or "", title or ""):
        s = raw.lower().strip()
        if not s:
            continue
        # Handle explicit multiplier with pkt/pack/box/pcs suffix, e.g. "100g * 3pkt", "100 g x 3 packs"
        m_pkt = re.search(
            r"(\d+(?:\.\d+)?)\s*(kg|kgs|g|gm|gms|ml|l|lt|ltr|litres?|liters?)\s*[x×\*]\s*(\d+)\s*(?:pkts?|packets?|packs?|pcs?|pieces?|jars?|bottles?|units?|pouches?|tins?)?\b",
            s,
        )
        if m_pkt:
            size = Decimal(m_pkt.group(1))
            unit = _to_unit(m_pkt.group(2))
            count = int(m_pkt.group(3))
            if count >= 1 and size > 0:
                return count, size, unit
        m_pkt_rev = re.search(
            r"(\d+)\s*(?:pkts?|packets?|packs?|pcs?|pieces?|jars?|bottles?|units?|pouches?|tins?)?\s*[x×\*]\s*(\d+(?:\.\d+)?)\s*(kg|kgs|g|gm|gms|ml|l|lt|ltr|litres?|liters?)\b",
            s,
        )
        if m_pkt_rev:
            count = int(m_pkt_rev.group(1))
            size = Decimal(m_pkt_rev.group(2))
            unit = _to_unit(m_pkt_rev.group(3))
            if count >= 1 and size > 0:
                return count, size, unit
        parsed = parse_pack_spec_from_text(s)
        if parsed is not None:
            return parsed
    return None


def _to_unit(raw: str) -> UnitName:
    k = raw.strip().lower()
    if k in ("kg", "kgs", "kilogram", "kilograms"):
        return "kg"
    if k in ("g", "gm", "gms", "gram", "grams"):
        return "g"
    if k in ("l", "lt", "ltr", "litre", "liter", "litres", "liters"):
        return "L"
    if k in ("ml", "millilitre", "milliliter"):
        return "ml"
    return "count"


def compute_unit_price_paise(
    price_paise: int, normalized_amount: int, normalized_unit: BaseUnit
) -> int | None:
    if price_paise <= 0 or normalized_amount <= 0:
        return None
    if normalized_unit == "count":
        return round(price_paise / normalized_amount)
    return round((price_paise * 100) / normalized_amount)


def infer_query_spec(query: str) -> tuple[int | None, BaseUnit | None, list[str]]:
    """Infer target size/unit and explicit formulation tokens from a user query."""
    parsed = parse_pack_spec_options_first("", query)
    req_amount: int | None = None
    req_unit: BaseUnit | None = None
    if parsed is not None:
        count, size, unit = parsed
        req_amount, req_unit = normalize_unit_amount(size, unit, count)
    tags = extract_formulation_tags(query)
    return req_amount, req_unit, tags


def evaluate_offer_for_item(
    offer: SellerOffer,
    item: BasketItemRequest,
    *,
    currency: str = "INR",
) -> EvaluatedSellerOffer:
    """Classify one offer as exact, opt-in alternative, or ineligible against item constraints."""
    reasons: list[str] = []
    if offer.currency.upper() != currency.upper():
        return EvaluatedSellerOffer(
            offer=offer,
            match_tier="ineligible",
            mismatch_reasons=[
                f"Currency {offer.currency} excluded (requested {currency})"
            ],
        )
    if offer.price_paise <= 0:
        return EvaluatedSellerOffer(
            offer=offer,
            match_tier="ineligible",
            mismatch_reasons=["Invalid or missing price"],
        )
    if not offer.available:
        return EvaluatedSellerOffer(
            offer=offer,
            match_tier="ineligible",
            mismatch_reasons=["Out of stock / unavailable"],
        )
    if item.locked_seller_id and offer.seller_id != item.locked_seller_id:
        return EvaluatedSellerOffer(
            offer=offer,
            match_tier="ineligible",
            mismatch_reasons=["Seller locked to another store"],
        )
    if item.locked_offer_id and offer.offer_id != item.locked_offer_id:
        return EvaluatedSellerOffer(
            offer=offer,
            match_tier="ineligible",
            mismatch_reasons=["Offer locked to another listing"],
        )

    req_amount = item.required_amount
    req_unit = item.required_unit
    expected_tags = set(item.expected_tags)
    if req_amount is None and not expected_tags:
        inferred_amt, inferred_unit, inferred_tags = infer_query_spec(item.query)
        if req_amount is None and inferred_amt is not None:
            req_amount = inferred_amt
            req_unit = inferred_unit
        if not expected_tags:
            expected_tags = set(inferred_tags)

    # Check dimension compatibility (never mix g and ml!)
    if (
        req_unit is not None
        and req_unit != "count"
        and offer.normalized_unit != req_unit
    ):
        return EvaluatedSellerOffer(
            offer=offer,
            match_tier="ineligible",
            mismatch_reasons=[
                f"Unit mismatch ({offer.normalized_unit} vs requested {req_unit})"
            ],
        )

    # Query keyword relevance check (for live search results — check significant terms)
    is_alternative = False
    offer_text = f"{offer.brand} {offer.title} {offer.options_text}".lower()
    if item.expected_brand and item.expected_brand.lower() not in offer_text:
        is_alternative = True
        reasons.append(f"Different brand (expected {item.expected_brand})")

    # Strict formulation check: vegan/plant-based/sugar-free/crunchy etc.
    offer_tags = set(offer.formulation_tags)
    strict_diff_tags = {
        "plant_based",
        "sugar_free",
        "gluten_free",
        "decaf",
        "unsalted",
        "combo",
        "mini",
    }
    unexpected = (offer_tags & strict_diff_tags) - expected_tags
    missing = (expected_tags & strict_diff_tags) - offer_tags
    if unexpected:
        is_alternative = True
        labels = ", ".join(sorted(t.replace("_", " ") for t in unexpected))
        reasons.append(f"Different formulation ({labels})")
    if missing:
        is_alternative = True
        labels = ", ".join(sorted(t.replace("_", " ") for t in missing))
        reasons.append(f"Missing requested attribute ({labels})")

    # Pack size check: >15% deviation from requested pack/size becomes opt-in alternative
    packs_needed = item.quantity
    if req_amount is not None and req_unit is not None and req_unit != "count":
        diff_ratio = abs(offer.normalized_amount - req_amount) / max(1, req_amount)
        if diff_ratio > 0.15:
            is_alternative = True
            reasons.append(
                f"Pack size {offer.normalized_amount}{offer.normalized_unit} differs from {req_amount}{req_unit}"
            )
            # Compute whole packs needed to cover requested total
            target_total = req_amount * item.quantity
            packs_needed = max(1, math.ceil(target_total / offer.normalized_amount))

    if offer.stock_qty is not None and offer.stock_qty < packs_needed:
        return EvaluatedSellerOffer(
            offer=offer,
            match_tier="ineligible",
            mismatch_reasons=[f"Only {offer.stock_qty} in stock (need {packs_needed})"],
        )

    line_sub = offer.price_paise * packs_needed
    tier: MatchTier = "alternative" if is_alternative else "exact"
    return EvaluatedSellerOffer(
        offer=offer,
        match_tier=tier,
        packs_needed=packs_needed,
        line_subtotal_paise=line_sub,
        mismatch_reasons=reasons,
    )


def _build_plan(
    mode: Literal["split", "single_store"],
    chosen: list[tuple[BasketItemRequest, EvaluatedSellerOffer]],
    seller_basket_fees: dict[str, int] | None,
) -> BasketPlan:
    lines: list[BasketLineAllocation] = []
    by_seller: dict[str, dict] = {}
    items_sub = 0
    for item, ev in chosen:
        o = ev.offer
        packs = ev.packs_needed or item.quantity
        sub = ev.line_subtotal_paise or (o.price_paise * packs)
        items_sub += sub
        lines.append(
            BasketLineAllocation(
                item_id=item.item_id,
                query=sanitize_untrusted_text(item.query, 120),
                offer_id=o.offer_id,
                seller_id=o.seller_id,
                seller_name=o.seller_name,
                title=o.title,
                options_text=o.options_text,
                packs=packs,
                unit_price_paise=o.price_paise,
                line_subtotal_paise=sub,
                shipping_estimate_paise=o.shipping_estimate_paise,
                shipping_estimate_title=o.shipping_estimate_title,
                url=o.url,
                match_tier=ev.match_tier,
            )
        )
        bucket = by_seller.setdefault(
            o.seller_id,
            {
                "seller_id": o.seller_id,
                "seller_name": o.seller_name,
                "seller_domain": o.seller_domain,
                "item_count": 0,
                "items_subtotal_paise": 0,
                "store_url": o.url,
            },
        )
        bucket["item_count"] += 1
        bucket["items_subtotal_paise"] += sub

    sellers_out: list[SellerBreakdown] = []
    delivery_total: int | None = 0 if seller_basket_fees is not None else None
    for sid in sorted(by_seller.keys()):
        b = by_seller[sid]
        fee = seller_basket_fees.get(sid, 0) if seller_basket_fees is not None else None
        if delivery_total is not None and fee is not None:
            delivery_total += fee
        sellers_out.append(
            SellerBreakdown(
                seller_id=b["seller_id"],
                seller_name=b["seller_name"],
                seller_domain=b["seller_domain"],
                item_count=b["item_count"],
                items_subtotal_paise=b["items_subtotal_paise"],
                delivery_fee_paise=fee,
                total_paise=b["items_subtotal_paise"] + (fee or 0),
                store_url=b["store_url"],
            )
        )

    total = items_sub + (delivery_total or 0)
    return BasketPlan(
        mode=mode,
        lines=lines,
        sellers=sellers_out,
        items_subtotal_paise=items_sub,
        delivery_total_paise=delivery_total,
        total_paise=total,
        seller_count=len(sellers_out),
    )


def _format_inr(paise: int) -> str:
    rupees = paise / 100
    if paise % 100 == 0:
        return f"₹{int(rupees):,}"
    return f"₹{rupees:,.2f}"


def optimize_multi_seller_basket(
    *,
    source: OfferSource,
    items: list[BasketItemRequest],
    offers_by_item: dict[str, list[SellerOffer]],
    currency: str = "INR",
    seller_basket_fees: dict[str, int] | None = None,
    prefer_single_store: bool = False,
) -> BasketComparisonResult:
    """Bounded exact optimizer separating item subtotals from confirmed basket fees."""
    fees_confirmed = seller_basket_fees is not None
    fee_basis: FeeBasis = (
        "confirmed_basket_fee" if fees_confirmed else "items_only_shipping_at_store"
    )
    fee_label = (
        "Confirmed basket delivery fees"
        if fees_confirmed
        else "Items only · shipping confirmed at store"
    )

    item_results: list[ItemEvaluationResult] = []
    usable_candidates: list[tuple[BasketItemRequest, list[EvaluatedSellerOffer]]] = []
    partial_coverage = False

    for item in items:
        raw_offers = offers_by_item.get(item.item_id, [])
        exact: list[EvaluatedSellerOffer] = []
        alts: list[EvaluatedSellerOffer] = []
        ineligible: list[EvaluatedSellerOffer] = []
        excluded_ccy = 0
        for o in raw_offers:
            ev = evaluate_offer_for_item(o, item, currency=currency)
            if ev.match_tier == "exact":
                exact.append(ev)
            elif ev.match_tier == "alternative":
                alts.append(ev)
            else:
                if any("Currency " in r for r in ev.mismatch_reasons):
                    excluded_ccy += 1
                ineligible.append(ev)

        exact.sort(
            key=lambda e: (
                e.line_subtotal_paise or 0,
                e.offer.seller_id,
                e.offer.offer_id,
            )
        )
        alts.sort(
            key=lambda e: (
                e.line_subtotal_paise or 0,
                e.offer.seller_id,
                e.offer.offer_id,
            )
        )

        # Deduplicate to cheapest offer per seller for exact solver bounds
        seen_exact_sellers: set[str] = set()
        exact_dedup: list[EvaluatedSellerOffer] = []
        for ev in exact:
            if ev.offer.seller_id not in seen_exact_sellers:
                seen_exact_sellers.add(ev.offer.seller_id)
                exact_dedup.append(ev)

        pool = list(exact_dedup)
        if item.include_alternatives:
            pool.extend(alts[:3])
        pool = pool[:MAX_CANDIDATES_PER_ITEM]

        req_amt, req_unit = item.required_amount, item.required_unit
        if req_amt is None:
            ia, iu, _ = infer_query_spec(item.query)
            req_amt, req_unit = ia, iu

        item_results.append(
            ItemEvaluationResult(
                item_id=item.item_id,
                query=sanitize_untrusted_text(item.query, 120),
                quantity=item.quantity,
                required_amount=req_amt,
                required_unit=req_unit,
                exact=exact,
                alternatives=alts,
                ineligible=ineligible,
                excluded_currency_count=excluded_ccy,
                distinct_exact_sellers=len(seen_exact_sellers),
            )
        )
        if pool:
            usable_candidates.append((item, pool))
        else:
            partial_coverage = True

    if not usable_candidates:
        return BasketComparisonResult(
            source=source,
            currency=currency,
            fee_basis=fee_basis,
            fee_label=fee_label,
            partial_coverage=True,
            coverage_note="No matching in-stock INR offers found for the requested items.",
            winning_mode="none",
            explanation="No eligible sellers covered any requested item in INR.",
            item_results=item_results,
        )

    # Check single-store complete coverage
    all_seller_sets = [
        {ev.offer.seller_id for ev in pool} for _, pool in usable_candidates
    ]
    common_sellers = (
        set.intersection(*all_seller_sets)
        if not partial_coverage and all_seller_sets
        else set()
    )

    single_candidates: list[BasketPlan] = []
    for sid in sorted(common_sellers):
        chosen_single: list[tuple[BasketItemRequest, EvaluatedSellerOffer]] = []
        for item, pool in usable_candidates:
            best_for_seller = min(
                (ev for ev in pool if ev.offer.seller_id == sid),
                key=lambda e: (e.line_subtotal_paise or 0, e.offer.offer_id),
            )
            chosen_single.append((item, best_for_seller))
        single_candidates.append(
            _build_plan("single_store", chosen_single, seller_basket_fees)
        )

    best_single: BasketPlan | None = (
        min(single_candidates, key=lambda p: (p.total_paise, p.sellers[0].seller_id))
        if single_candidates
        else None
    )

    # Bounded exact enumeration for best overall (including split) plan
    # Trim pools dynamically if Cartesian product exceeds MAX_COMBINATIONS
    trimmed_pools = [list(pool) for _, pool in usable_candidates]
    while math.prod(len(p) for p in trimmed_pools) > MAX_COMBINATIONS:
        max_idx = max(range(len(trimmed_pools)), key=lambda i: len(trimmed_pools[i]))
        if len(trimmed_pools[max_idx]) <= 1:
            break
        trimmed_pools[max_idx] = trimmed_pools[max_idx][:-1]

    best_overall: BasketPlan | None = None
    best_split_only: BasketPlan | None = None
    best_overall_key: tuple[int, int, str] | None = None
    best_split_key: tuple[int, int, str] | None = None

    for combo in itertools.product(*trimmed_pools):
        chosen_combo = [(usable_candidates[i][0], combo[i]) for i in range(len(combo))]
        used_sellers = sorted({ev.offer.seller_id for _, ev in chosen_combo})
        sub = sum(ev.line_subtotal_paise or 0 for _, ev in chosen_combo)
        deliv = (
            sum(seller_basket_fees.get(sid, 0) for sid in used_sellers)
            if seller_basket_fees is not None
            else 0
        )
        key = (sub + deliv, len(used_sellers), ",".join(used_sellers))
        if best_overall_key is None or key < best_overall_key:
            best_overall_key = key
            best_overall = _build_plan(
                "single_store" if len(used_sellers) == 1 else "split",
                chosen_combo,
                seller_basket_fees,
            )
        if len(used_sellers) >= 2 and (best_split_key is None or key < best_split_key):
            best_split_key = key
            best_split_only = _build_plan("split", chosen_combo, seller_basket_fees)

    # Choose recommended plan respecting prefer_single_store
    if prefer_single_store and best_single is not None:
        recommended = best_single
    else:
        recommended = best_overall

    # Compute savings ONLY when we have a complete single-store baseline (no partial coverage)
    savings_paise: int | None = None
    savings_basis = ""
    if recommended is not None and best_single is not None and not partial_coverage:
        if (
            recommended.mode == "split"
            and best_single.total_paise > recommended.total_paise
        ):
            savings_paise = best_single.total_paise - recommended.total_paise
            savings_basis = (
                f"vs {best_single.sellers[0].seller_name} single store ({_format_inr(best_single.total_paise)})"
                + ("" if fees_confirmed else " · items only")
            )
        elif recommended.mode == "single_store" and best_split_only is not None:
            if best_split_only.total_paise > recommended.total_paise:
                savings_paise = best_split_only.total_paise - recommended.total_paise
                savings_basis = (
                    f"Single store beats cheapest split ({_format_inr(best_split_only.total_paise)})"
                    + ("" if fees_confirmed else " · items only")
                )

    winning_mode: WinningMode = recommended.mode if recommended is not None else "none"
    if partial_coverage:
        coverage_note = (
            f"Best among checked offers ({len(usable_candidates)}/{len(items)} items covered). "
            "No complete single-store baseline — savings omitted."
        )
    elif best_single is None:
        coverage_note = "No single seller carries every requested item. Split basket shown without single-store savings claim."
    else:
        coverage_note = (
            f"Full coverage across all {len(items)} items · "
            f"{best_single.sellers[0].seller_name} covers everything in one store."
        )

    # Build plain-language explanation referencing actual numbers
    if recommended is None:
        explanation = "No feasible basket found."
    elif not fees_confirmed:
        if (
            winning_mode == "split"
            and best_single is not None
            and savings_paise is not None
        ):
            explanation = (
                f"Splitting items across {recommended.seller_count} sellers totals "
                f"{_format_inr(recommended.items_subtotal_paise)} (items only), "
                f"{_format_inr(savings_paise)} below {best_single.sellers[0].seller_name}'s item subtotal "
                f"({_format_inr(best_single.items_subtotal_paise)}). Final shipping is confirmed at each store."
            )
        elif winning_mode == "single_store":
            explanation = (
                f"{recommended.sellers[0].seller_name} offers the lowest item subtotal at "
                f"{_format_inr(recommended.items_subtotal_paise)} (items only; shipping confirmed at store)."
            )
        else:
            explanation = (
                f"Best among checked offers totals {_format_inr(recommended.items_subtotal_paise)} "
                f"across {recommended.seller_count} sellers (items only; shipping confirmed at store)."
            )
    else:
        if (
            winning_mode == "single_store"
            and best_split_only is not None
            and best_split_only.total_paise > recommended.total_paise
        ):
            item_diff = (
                recommended.items_subtotal_paise - best_split_only.items_subtotal_paise
            )
            fee_diff = (best_split_only.delivery_total_paise or 0) - (
                recommended.delivery_total_paise or 0
            )
            explanation = (
                f"One store wins: {recommended.sellers[0].seller_name} delivers for "
                f"{_format_inr(recommended.total_paise)} vs {_format_inr(best_split_only.total_paise)} split "
                f"(saves {_format_inr(best_split_only.total_paise - recommended.total_paise)}). "
                f"Splitting saves only {_format_inr(max(0, item_diff))} on items but adds {_format_inr(max(0, fee_diff))} in delivery."
            )
        elif winning_mode == "split" and best_single is not None:
            item_diff = (
                best_single.items_subtotal_paise - recommended.items_subtotal_paise
            )
            fee_diff = (recommended.delivery_total_paise or 0) - (
                best_single.delivery_total_paise or 0
            )
            net = best_single.total_paise - recommended.total_paise
            if net >= 0:
                explanation = (
                    f"Splitting wins: {recommended.seller_count} stores deliver for "
                    f"{_format_inr(recommended.total_paise)} vs {_format_inr(best_single.total_paise)} at "
                    f"{best_single.sellers[0].seller_name} (saves {_format_inr(net)}). "
                    f"Item savings ({_format_inr(max(0, item_diff))}) exceed the extra {_format_inr(max(0, fee_diff))} delivery fee."
                )
            else:
                explanation = (
                    f"Locked split costs {_format_inr(recommended.total_paise)} vs "
                    f"{_format_inr(best_single.total_paise)} at {best_single.sellers[0].seller_name} "
                    f"({_format_inr(abs(net))} more after delivery)."
                )
        else:
            explanation = (
                f"Recommended plan totals {_format_inr(recommended.total_paise)} delivered across "
                f"{recommended.seller_count} store(s)."
            )

    return BasketComparisonResult(
        source=source,
        currency=currency,
        fee_basis=fee_basis,
        fee_label=fee_label,
        partial_coverage=partial_coverage,
        coverage_note=coverage_note,
        winning_mode=winning_mode,
        recommended=recommended,
        split_plan=best_split_only,
        single_store_baseline=best_single,
        savings_paise=savings_paise,
        savings_basis=savings_basis,
        explanation=explanation,
        item_results=item_results,
    )


# ---- Independent Interactive Sample Grocery (Fictional Stores · INR Paise) ----

SAMPLE_GROCERY_FEES: dict[str, int] = {
    "orchard_lane": 1500,  # ₹15 per used store
    "meadow_basket": 1500,  # ₹15 per used store
}

SAMPLE_GROCERY_STORES: dict[str, str] = {
    "orchard_lane": "Orchard Lane",
    "meadow_basket": "Meadow Basket",
}

SAMPLE_GROCERY_ITEMS: list[dict] = [
    {
        "item_id": "milk",
        "name": "Toned milk",
        "pack_label": "500 ml",
        "size": 500,
        "unit": "ml",
        "prices": {"orchard_lane": 3100, "meadow_basket": 3500},
    },
    {
        "item_id": "bread",
        "name": "Whole wheat bread",
        "pack_label": "400 g",
        "size": 400,
        "unit": "g",
        "prices": {"orchard_lane": 5200, "meadow_basket": 4000},
    },
    {
        "item_id": "chips",
        "name": "Salted chips",
        "pack_label": "50 g",
        "size": 50,
        "unit": "g",
        "prices": {"orchard_lane": 2000, "meadow_basket": 2500},
    },
    {
        "item_id": "cola",
        "name": "Cola",
        "pack_label": "750 ml",
        "size": 750,
        "unit": "ml",
        "prices": {"orchard_lane": 4500, "meadow_basket": 3500},
    },
]


def solve_sample_grocery(
    *,
    quantities: dict[str, int] | None = None,
    locked_stores: dict[str, str] | None = None,
    prefer_single_store: bool = False,
) -> dict:
    """Dynamically solve the fictional Orchard Lane vs Meadow Basket example."""
    qty_map = quantities or {}
    lock_map = locked_stores or {}
    items: list[BasketItemRequest] = []
    offers_by_item: dict[str, list[SellerOffer]] = {}

    for meta in SAMPLE_GROCERY_ITEMS:
        iid = meta["item_id"]
        qty = int(qty_map.get(iid, 1))
        if qty <= 0:
            continue
        qty = min(qty, 50)
        norm_amt, norm_unit = normalize_unit_amount(meta["size"], meta["unit"], 1)
        lock_seller = lock_map.get(iid) or None
        if lock_seller not in (None, "orchard_lane", "meadow_basket"):
            lock_seller = None
        items.append(
            BasketItemRequest(
                item_id=iid,
                query=f"{meta['name']} {meta['pack_label']}",
                quantity=qty,
                required_amount=norm_amt,
                required_unit=norm_unit,
                locked_seller_id=lock_seller,
            )
        )
        offers: list[SellerOffer] = []
        for sid, price_paise in meta["prices"].items():
            offers.append(
                SellerOffer(
                    source="sample_grocery",
                    offer_id=f"sample_{sid}_{iid}",
                    seller_id=sid,
                    seller_name=SAMPLE_GROCERY_STORES[sid],
                    seller_domain=f"{sid}.example.invalid",
                    product_cluster_id=f"sample_cluster_{iid}",
                    variant_id=f"sample_var_{sid}_{iid}",
                    title=f"{meta['name']} {meta['pack_label']}",
                    options_text=meta["pack_label"],
                    pack_count=1,
                    unit_size=float(meta["size"]),
                    unit=meta["unit"],
                    normalized_amount=norm_amt,
                    normalized_unit=norm_unit,
                    currency="INR",
                    price_paise=price_paise,
                    unit_price_paise=compute_unit_price_paise(
                        price_paise, norm_amt, norm_unit
                    ),
                    available=True,
                    destination_country="IN",
                    ships_from_india=True,
                )
            )
        offers_by_item[iid] = offers

    if not items:
        return {
            "source": "sample_grocery",
            "disclosure": "Illustrative prices · Fictional stores · No checkout",
            "stores": SAMPLE_GROCERY_STORES,
            "delivery_fees": SAMPLE_GROCERY_FEES,
            "catalog": SAMPLE_GROCERY_ITEMS,
            "comparison": None,
        }

    result = optimize_multi_seller_basket(
        source="sample_grocery",
        items=items,
        offers_by_item=offers_by_item,
        currency="INR",
        seller_basket_fees=SAMPLE_GROCERY_FEES,
        prefer_single_store=prefer_single_store,
    )
    return {
        "source": "sample_grocery",
        "disclosure": "Illustrative prices · Fictional stores · No checkout",
        "stores": SAMPLE_GROCERY_STORES,
        "delivery_fees": SAMPLE_GROCERY_FEES,
        "catalog": SAMPLE_GROCERY_ITEMS,
        "comparison": result.model_dump(),
    }
