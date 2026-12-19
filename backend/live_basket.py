"""Normalized retail offer model, unit/pack conversion, destination verification,
and deterministic bounded integer basket optimizer for SWARM Live Price Comparison.

Strictly isolated from `backend/engine.py` (sandbox event planner).
All monetary math uses integer INR paise (100 paise = ₹1) or Decimal for exact unit scaling.
"""

from __future__ import annotations

import itertools
import math
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field

try:
    IST = ZoneInfo("Asia/Kolkata")
except ZoneInfoNotFoundError:
    IST = timezone(timedelta(hours=5, minutes=30), "IST")
ProviderId = Literal["instamart", "zepto"]
UnitName = Literal["g", "kg", "ml", "L", "count"]
BaseUnit = Literal["g", "ml", "count"]

MAX_CANDIDATES_PER_ITEM = 8
MAX_COMBINATIONS = 25_000

_UNIT_MAP: dict[str, tuple[BaseUnit, int]] = {
    "g": ("g", 1),
    "gm": ("g", 1),
    "gms": ("g", 1),
    "gram": ("g", 1),
    "grams": ("g", 1),
    "kg": ("g", 1000),
    "kgs": ("g", 1000),
    "kilogram": ("g", 1000),
    "kilograms": ("g", 1000),
    "ml": ("ml", 1),
    "millilitre": ("ml", 1),
    "milliliter": ("ml", 1),
    "l": ("ml", 1000),
    "lt": ("ml", 1000),
    "ltr": ("ml", 1000),
    "litre": ("ml", 1000),
    "liter": ("ml", 1000),
    "litres": ("ml", 1000),
    "liters": ("ml", 1000),
    "count": ("count", 1),
    "pc": ("count", 1),
    "pcs": ("count", 1),
    "piece": ("count", 1),
    "pieces": ("count", 1),
    "pack": ("count", 1),
    "packs": ("count", 1),
    "unit": ("count", 1),
    "units": ("count", 1),
}

_STRICT_DIETARY_TOKENS = (
    "sugar-free",
    "sugar free",
    "zero sugar",
    "no added sugar",
    "gluten-free",
    "gluten free",
    "vegan",
    "lactose-free",
    "lactose free",
    "organic",
    "jain",
    "eggless",
    "decaf",
    "unsalted",
    "low-fat",
    "low fat",
    "toned",
    "skimmed",
    "whole wheat",
)


def now_ist() -> datetime:
    return datetime.now(IST)


def iso_ist(dt: datetime | None = None) -> str:
    return (dt or now_ist()).astimezone(IST).isoformat(timespec="seconds")


def sanitize_untrusted_text(value: str | None, max_len: int = 160) -> str:
    """Strip control characters and collapse whitespace from untrusted merchant catalog text."""
    if not value:
        return ""
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", str(value))
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:max_len]


def normalize_unit_amount(
    size: int | float | str | Decimal,
    unit: str,
    pack_count: int = 1,
) -> tuple[int, BaseUnit]:
    """Convert `(pack_count * size, unit)` into exact integer base units (`g`, `ml`, or `count`)."""
    key = unit.strip().lower()
    if key not in _UNIT_MAP:
        raise ValueError(f"Unsupported unit: {unit!r}. Use g, kg, ml, L, or count.")
    base_unit, factor = _UNIT_MAP[key]
    try:
        dec = Decimal(str(size))
    except InvalidOperation as exc:
        raise ValueError(f"Invalid numeric size: {size!r}") from exc
    if dec <= 0 or pack_count < 1:
        raise ValueError("Pack count and unit size must be positive.")
    total = dec * Decimal(factor) * Decimal(pack_count)
    amount = int(total.to_integral_value())
    if amount <= 0:
        raise ValueError("Normalized quantity must be at least 1 base unit.")
    return amount, base_unit


def parse_pack_spec_from_text(
    text: str,
) -> tuple[int, Decimal, UnitName] | None:
    """Extract multipack or single-pack net contents from product title/quantity text without double counting."""
    s = text.lower()
    # Multipack (count x size): e.g. "2 x 500 g", "pack of 6 x 200ml"
    m = re.search(
        r"(\d+)\s*[x×]\s*(\d+(?:\.\d+)?)\s*(kg|kgs|g|gm|gms|ml|l|lt|ltr|litres?|liters?|pcs?|pieces?|packs?|units?)\b",
        s,
    )
    if m:
        count = int(m.group(1))
        size = Decimal(m.group(2))
        unit = _canonical_unit(m.group(3))
        if count >= 1 and size > 0:
            return count, size, unit
    # Multipack (size x count, e.g. Instamart live format "1 ltr x 12", "500 ml x 2")
    m_rev = re.search(
        r"(\d+(?:\.\d+)?)\s*(kg|kgs|g|gm|gms|ml|l|lt|ltr|litres?|liters?|pcs?|pieces?|packs?|units?)\s*[x×]\s*(\d+)\b",
        s,
    )
    if m_rev:
        size = Decimal(m_rev.group(1))
        unit = _canonical_unit(m_rev.group(2))
        count = int(m_rev.group(3))
        if count >= 1 and size > 0:
            return count, size, unit
    # Pack of N (counts)
    m_pack = re.search(r"(?:pack|set|box)\s+of\s+(\d+)\b", s)
    m_single = re.search(
        r"(\d+(?:\.\d+)?)\s*(kg|kgs|g|gm|gms|ml|l|lt|ltr|litres?|liters?|pcs?|pieces?|packs?|units?)\b",
        s,
    )
    if m_single:
        size = Decimal(m_single.group(1))
        unit = _canonical_unit(m_single.group(2))
        if m_pack and unit != "count":
            return int(m_pack.group(1)), size, unit
        return 1, size, unit
    if m_pack:
        return 1, Decimal(m_pack.group(1)), "count"
    return None


def _canonical_unit(raw: str) -> UnitName:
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


# ---- Typed Models ----


class MaskedDestination(BaseModel):
    provider: ProviderId
    address_id: str
    masked_label: str = Field(max_length=120)
    locality: str = ""
    city: str = ""
    pin_code: str = ""
    geo_fingerprint: str = ""


class DestinationCheck(BaseModel):
    status: Literal[
        "verified_same",
        "single_provider_only",
        "pin_only_unverified",
        "mismatch",
        "missing",
    ]
    can_combine: bool
    reason: str
    masked_summary: str = ""
    user_confirmed_same: bool = False


class ShoppingListItem(BaseModel):
    item_id: str
    name: str = Field(min_length=1, max_length=120)
    query: str = Field(default="", max_length=120)
    brand: str = Field(default="", max_length=60)
    acceptable_brands: list[str] = Field(default_factory=list)
    allow_brand_substitution: bool = False
    variant: str = Field(default="", max_length=60)
    allow_variant_substitution: bool = False
    dietary: list[str] = Field(default_factory=list)
    required_amount: float | None = Field(default=None, gt=0)
    unit: UnitName = "count"
    required_packs: int | None = Field(default=None, ge=1, le=500)
    require_sealed_pack: bool = False
    require_individual_servings: bool = False
    locked_offer_id: str | None = None
    notes: str = Field(default="", max_length=200)

    def effective_query(self) -> str:
        parts = [self.brand, self.query or self.name, self.variant]
        return " ".join(p.strip() for p in parts if p and p.strip())

    def target_normalized(self) -> tuple[int, BaseUnit]:
        if self.required_amount is not None:
            return normalize_unit_amount(self.required_amount, self.unit, 1)
        packs = self.required_packs or 1
        return packs, "count"


class NormalizedOffer(BaseModel):
    provider: ProviderId
    offer_id: str
    product_id: str
    variant_id: str = ""
    spin_id: str = ""
    sku_id: str = ""
    title: str
    brand: str = ""
    variant: str = ""
    pack_count: int = Field(default=1, ge=1)
    unit_size: float = Field(gt=0)
    unit: UnitName = "count"
    normalized_amount: int = Field(ge=1)
    normalized_unit: BaseUnit = "count"
    selling_price_paise: int = Field(gt=0)
    mrp_paise: int | None = Field(default=None, gt=0)
    in_stock: bool = True
    stock_qty: int | None = Field(default=None, ge=0)
    max_order_qty: int | None = Field(default=None, ge=1)
    dietary_tags: list[str] | None = None
    is_individual_serving: bool | None = None
    restrictions: list[str] = Field(default_factory=list)
    location_ref: str = ""
    eta_min_minutes: int | None = Field(default=None, ge=0)
    eta_max_minutes: int | None = Field(default=None, ge=0)
    observed_at: str = Field(default_factory=iso_ist)
    expires_at: str = Field(
        default_factory=lambda: iso_ist(now_ist() + timedelta(minutes=10))
    )
    source_bucket: Literal["primary", "similar"] = "primary"
    unknown_fields: list[str] = Field(default_factory=list)


class EvaluatedOffer(BaseModel):
    offer: NormalizedOffer
    match_tier: Literal["exact", "equivalent_pack", "substitution", "ineligible"]
    packs_needed: int | None = None
    line_total_paise: int | None = None
    effective_unit_price_paise: int | None = None  # per 100 base units (or per 1 count)
    excess_amount: int = 0
    feasible: bool = False
    unverified_constraints: list[str] = Field(default_factory=list)
    mismatch_reasons: list[str] = Field(default_factory=list)


class ProviderFeePolicy(BaseModel):
    provider: ProviderId
    fees_known: bool = False
    delivery_fee_paise: int = Field(default=0, ge=0)
    free_delivery_threshold_paise: int | None = Field(default=None, ge=0)
    handling_fee_paise: int = Field(default=0, ge=0)
    small_basket_threshold_paise: int | None = Field(default=None, ge=0)
    small_basket_fee_paise: int = Field(default=0, ge=0)
    packaging_fee_paise: int = Field(default=0, ge=0)
    surge_fee_paise: int = Field(default=0, ge=0)
    extra_tax_paise: int = Field(default=0, ge=0)
    verified_discount_paise: int = Field(default=0, ge=0)
    discount_min_subtotal_paise: int | None = Field(default=None, ge=0)
    min_basket_paise: int | None = Field(default=None, ge=0)
    unknown_charges: list[str] = Field(default_factory=list)
    estimated_fee_paise: int | None = Field(default=None, ge=0)
    estimated_fee_basis: str = ""


class StoreFeeBreakdown(BaseModel):
    provider: ProviderId
    items_subtotal_paise: int
    fees_known: bool
    delivery_fee_paise: int = 0
    handling_fee_paise: int = 0
    small_basket_fee_paise: int = 0
    packaging_fee_paise: int = 0
    surge_fee_paise: int = 0
    extra_tax_paise: int = 0
    verified_discount_paise: int = 0
    total_fees_paise: int | None = None
    delivered_total_paise: int | None = None
    meets_min_basket: bool = True
    min_basket_paise: int | None = None
    unknown_charges: list[str] = Field(default_factory=list)
    estimated_fee_paise: int | None = None
    estimated_fee_basis: str = ""


class BasketLine(BaseModel):
    item_id: str
    item_name: str
    provider: ProviderId
    offer_id: str
    title: str
    brand: str
    spin_id: str
    sku_id: str
    pack_label: str
    packs: int
    unit_price_paise: int
    line_total_paise: int
    delivered_amount: int
    normalized_unit: BaseUnit
    excess_amount: int
    match_tier: Literal["exact", "equivalent_pack", "substitution"]
    warnings: list[str] = Field(default_factory=list)


class BasketScenario(BaseModel):
    scenario_id: Literal["instamart_only", "zepto_only", "combined"]
    label: str
    status: Literal["complete", "partial", "infeasible", "unverified", "unavailable"]
    providers_used: list[ProviderId] = Field(default_factory=list)
    lines: list[BasketLine] = Field(default_factory=list)
    missing_item_ids: list[str] = Field(default_factory=list)
    items_subtotal_paise: int = 0
    total_fees_paise: int | None = None
    delivered_total_paise: int | None = None
    pricing_basis: Literal["delivered_complete", "items_only_fees_unknown"] = (
        "items_only_fees_unknown"
    )
    store_breakdowns: list[StoreFeeBreakdown] = Field(default_factory=list)
    latest_eta_minutes: int | None = None
    eta_verified: bool = False
    budget_status: Literal[
        "within_budget", "over_budget", "unverified_fees", "not_set"
    ] = "not_set"
    unknowns: list[str] = Field(default_factory=list)
    total_excess_amount: int = 0


class BasketOptimizationResult(BaseModel):
    recommended_scenario_id: Literal["instamart_only", "zepto_only", "combined"] | None
    pricing_basis: Literal[
        "delivered_complete", "items_only_fees_unknown", "incomplete"
    ]
    coverage_note: str
    savings_paise: int | None = None
    savings_baseline_label: str | None = None
    items_subtotal_difference_paise: int | None = None
    search_completeness: Literal[
        "exhaustive_checked_offers", "best_found_among_checked_offers"
    ] = "exhaustive_checked_offers"
    candidates_limit_per_item: int = MAX_CANDIDATES_PER_ITEM
    explanation: str
    scenarios: dict[str, BasketScenario]
    item_comparisons: dict[str, list[EvaluatedOffer]]
    destination_check: DestinationCheck
    checked_at: str = Field(default_factory=iso_ist)


class ReplanDiff(BaseModel):
    prev_rev: int
    new_rev: int
    prev_basis: str
    new_basis: str
    prev_amount_paise: int | None
    new_amount_paise: int | None
    delta_paise: int | None
    changed_items: list[str] = Field(default_factory=list)
    reason: str


# ---- Destination Verification ----


def _norm_place(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def verify_destinations(
    destinations: dict[ProviderId, MaskedDestination],
    *,
    checked_providers: list[ProviderId],
    user_confirmed_same: bool = False,
) -> DestinationCheck:
    """Confirm both connected accounts target the same physical destination using masked labels.

    A matching PIN code alone is explicitly insufficient to combine recommendations.
    """
    present = [p for p in checked_providers if p in destinations]
    if not present:
        return DestinationCheck(
            status="missing",
            can_combine=False,
            reason="Select a delivery destination before searching live store prices.",
        )
    if len(checked_providers) <= 1 or len(present) == 1:
        p = present[0]
        d = destinations[p]
        return DestinationCheck(
            status="single_provider_only",
            can_combine=False,
            reason="Only one store destination is connected; showing single-store comparison only.",
            masked_summary=d.masked_label,
            user_confirmed_same=False,
        )

    a = destinations[present[0]]
    b = destinations[present[1]]
    summary = f"{a.provider.title()}: {a.masked_label} · {b.provider.title()}: {b.masked_label}"

    pin_a, pin_b = a.pin_code.strip(), b.pin_code.strip()
    if pin_a and pin_b and pin_a != pin_b:
        return DestinationCheck(
            status="mismatch",
            can_combine=False,
            reason=(
                f"Selected destinations have different PIN codes ({pin_a} vs {pin_b}). "
                "Combined multi-store recommendation is unavailable; browse each store separately."
            ),
            masked_summary=summary,
        )

    loc_a, loc_b = _norm_place(a.locality), _norm_place(b.locality)
    geo_match = bool(
        a.geo_fingerprint
        and b.geo_fingerprint
        and a.geo_fingerprint == b.geo_fingerprint
    )
    locality_match = bool(
        loc_a
        and loc_b
        and (loc_a == loc_b or loc_a in loc_b or loc_b in loc_a)
        and (not pin_a or not pin_b or pin_a == pin_b)
    )

    if geo_match or (locality_match and user_confirmed_same):
        return DestinationCheck(
            status="verified_same",
            can_combine=True,
            reason="Both accounts point to the same confirmed delivery area.",
            masked_summary=summary,
            user_confirmed_same=user_confirmed_same,
        )

    if locality_match and not user_confirmed_same:
        return DestinationCheck(
            status="pin_only_unverified",
            can_combine=False,
            reason=(
                "Masked localities appear similar, but please confirm both accounts deliver to the "
                "exact same physical address before combining stores."
            ),
            masked_summary=summary,
        )

    if pin_a and pin_b and pin_a == pin_b:
        return DestinationCheck(
            status="pin_only_unverified",
            can_combine=False,
            reason=(
                f"Both addresses share PIN {pin_a}, but a matching PIN code alone cannot verify "
                "the same physical drop-off. Confirm matching masked addresses or compare each store separately."
            ),
            masked_summary=summary,
        )

    return DestinationCheck(
        status="mismatch",
        can_combine=False,
        reason=(
            "Selected destinations differ or lack locality details to confirm a match. "
            "Combined basket recommendation is unavailable; inspect each store separately."
        ),
        masked_summary=summary,
    )


# ---- Offer Evaluation & Strict Like-for-Like Matching ----


def evaluate_offer_for_item(
    item: ShoppingListItem,
    offer: NormalizedOffer,
    *,
    deadline_minutes: int | None = None,
) -> EvaluatedOffer:
    mismatches: list[str] = []
    unverified: list[str] = []

    target_amt, target_unit = item.target_normalized()
    title_l = f"{offer.brand} {offer.title} {offer.variant}".lower()
    pack_count_on_sized_offer = (
        item.required_amount is not None
        and target_unit == "count"
        and offer.normalized_unit != "count"
    )

    # 1. Unit compatibility (never substitute volume for weight; allow pack-count requests on sized retail packs)
    unit_compatible = True
    if item.required_amount is not None and not pack_count_on_sized_offer:
        if offer.normalized_unit != target_unit:
            unit_compatible = False
            mismatches.append(
                f"Unit mismatch ({offer.normalized_unit} vs requested {target_unit})"
            )

    # 2. Sealed pack size constraint
    sealed_mismatch = False
    if item.require_sealed_pack and item.required_amount is not None:
        if pack_count_on_sized_offer:
            if offer.pack_count != target_amt:
                sealed_mismatch = True
                mismatches.append(
                    f"Requires single sealed pack of {target_amt} (offer has {offer.pack_count} pack(s))"
                )
        elif (
            offer.normalized_unit != target_unit
            or offer.normalized_amount != target_amt
        ):
            sealed_mismatch = True
            mismatches.append(
                f"Requires single sealed {target_amt} {target_unit} pack (offer is {offer.normalized_amount} {offer.normalized_unit})"
            )

    # 3. Individual serving constraint (never silently substitute family pack)
    if item.require_individual_servings:
        if offer.is_individual_serving is False:
            mismatches.append("Family pack cannot substitute for individual servings")
        elif offer.is_individual_serving is None:
            unverified.append("Individual serving packaging unverified")

    # 4. Brand constraint
    brand_mismatch = False
    allowed_brands = [
        b.strip().lower()
        for b in ([item.brand] + list(item.acceptable_brands))
        if b and b.strip()
    ]
    if allowed_brands:
        offer_brand = (offer.brand or "").strip().lower()
        matched_brand = any(ab == offer_brand or ab in title_l for ab in allowed_brands)
        if not matched_brand:
            brand_mismatch = True
            mismatches.append(
                f"Brand mismatch ({offer.brand or 'unknown'} vs requested {', '.join(allowed_brands)})"
            )

    # 5. Variant / dietary strict checks (never silently substitute regular for sugar-free, etc.)
    variant_mismatch = False
    req_variant = item.variant.strip().lower()
    if req_variant and req_variant not in title_l:
        variant_mismatch = True
        mismatches.append(f"Variant mismatch (requested '{item.variant}')")

    # Also detect strict dietary words embedded in requested name/variant/dietary list
    req_diet_terms = [d.strip().lower() for d in item.dietary if d.strip()]
    req_text = f"{item.name} {item.variant}".lower()
    for tok in _STRICT_DIETARY_TOKENS:
        if tok in req_text and tok not in req_diet_terms:
            req_diet_terms.append(tok)

    dietary_mismatch = False
    for term in req_diet_terms:
        if offer.dietary_tags is None:
            if term not in title_l:
                dietary_mismatch = True
                mismatches.append(f"Dietary requirement '{term}' missing or unverified")
            else:
                unverified.append(f"Dietary tag '{term}' inferred from title only")
        else:
            tags_l = [t.lower() for t in offer.dietary_tags]
            if term not in tags_l and term not in title_l:
                dietary_mismatch = True
                mismatches.append(f"Dietary mismatch (requires '{term}')")

    if offer.dietary_tags is None and not req_diet_terms:
        unverified.append("Dietary status unknown")

    # 6. Quantity calculation (exact integer packs)
    packs_needed: int | None = None
    excess = 0
    if unit_compatible and not sealed_mismatch:
        if item.required_packs is not None and item.required_amount is None:
            packs_needed = item.required_packs
            excess = 0
        elif pack_count_on_sized_offer:
            packs_needed = math.ceil(target_amt / offer.pack_count)
            excess = packs_needed * offer.pack_count - target_amt
        else:
            packs_needed = math.ceil(target_amt / offer.normalized_amount)
            excess = packs_needed * offer.normalized_amount - target_amt

    # 7. Availability, stock, purchase limit, and strict deadline checks
    feasible = True
    if not unit_compatible or sealed_mismatch or packs_needed is None:
        feasible = False
    if not offer.in_stock:
        feasible = False
        mismatches.append("Out of stock")
    if offer.stock_qty is None:
        unverified.append("Exact stock count unknown")
    elif packs_needed is not None and packs_needed > offer.stock_qty:
        feasible = False
        mismatches.append(
            f"Insufficient stock ({offer.stock_qty} available, {packs_needed} needed)"
        )
    if offer.max_order_qty is None:
        unverified.append("Maximum pack purchase limit unknown")
    elif packs_needed is not None and packs_needed > offer.max_order_qty:
        feasible = False
        mismatches.append(
            f"Exceeds max order limit ({offer.max_order_qty} max, {packs_needed} needed)"
        )

    if deadline_minutes is not None:
        if offer.eta_max_minutes is None:
            unverified.append(
                "Delivery ETA unknown (cannot prove deadline feasibility)"
            )
        elif offer.eta_max_minutes > deadline_minutes:
            feasible = False
            mismatches.append(
                f"Latest ETA {offer.eta_max_minutes} min exceeds {deadline_minutes} min deadline"
            )

    # 8. Match tier
    hard_sub = (
        (brand_mismatch and not item.allow_brand_substitution)
        or (variant_mismatch and not item.allow_variant_substitution)
        or dietary_mismatch
        or offer.source_bucket == "similar"
    )
    if (
        not unit_compatible
        or sealed_mismatch
        or (item.require_individual_servings and offer.is_individual_serving is False)
    ):
        match_tier: Literal[
            "exact", "equivalent_pack", "substitution", "ineligible"
        ] = "ineligible"
        feasible = False
    elif hard_sub:
        match_tier = "substitution"
    elif packs_needed == 1 and excess == 0 and offer.source_bucket == "primary":
        match_tier = "exact"
    else:
        match_tier = "equivalent_pack"

    line_total = (
        packs_needed * offer.selling_price_paise if packs_needed is not None else None
    )
    # Effective unit price: paise per 100 g / 100 ml, or paise per 1 count
    eff_unit: int | None = None
    if offer.normalized_amount > 0:
        scale = 1 if offer.normalized_unit == "count" else 100
        eff_unit = int(
            round((offer.selling_price_paise * scale) / offer.normalized_amount)
        )

    return EvaluatedOffer(
        offer=offer,
        match_tier=match_tier,
        packs_needed=packs_needed,
        line_total_paise=line_total,
        effective_unit_price_paise=eff_unit,
        excess_amount=excess,
        feasible=feasible and match_tier in ("exact", "equivalent_pack"),
        unverified_constraints=list(dict.fromkeys(unverified)),
        mismatch_reasons=list(dict.fromkeys(mismatches)),
    )


# ---- Store Fee Computation ----


def compute_store_fees(
    policy: ProviderFeePolicy,
    items_subtotal_paise: int,
) -> StoreFeeBreakdown:
    """Recompute all conditional fees and discounts strictly for this proposed basket subtotal."""
    if items_subtotal_paise <= 0:
        return StoreFeeBreakdown(
            provider=policy.provider,
            items_subtotal_paise=0,
            fees_known=policy.fees_known,
            total_fees_paise=0 if policy.fees_known else None,
            delivered_total_paise=0 if policy.fees_known else None,
            meets_min_basket=True,
            min_basket_paise=policy.min_basket_paise,
        )

    meets_min = (
        policy.min_basket_paise is None
        or items_subtotal_paise >= policy.min_basket_paise
    )

    if not policy.fees_known:
        unknowns = list(policy.unknown_charges) or [
            "Delivery, handling, packaging, surge, and small-basket fees unavailable without mutating cart"
        ]
        return StoreFeeBreakdown(
            provider=policy.provider,
            items_subtotal_paise=items_subtotal_paise,
            fees_known=False,
            total_fees_paise=None,
            delivered_total_paise=None,
            meets_min_basket=meets_min,
            min_basket_paise=policy.min_basket_paise,
            unknown_charges=unknowns,
            estimated_fee_paise=policy.estimated_fee_paise,
            estimated_fee_basis=policy.estimated_fee_basis,
        )

    delivery = (
        0
        if (
            policy.free_delivery_threshold_paise is not None
            and items_subtotal_paise >= policy.free_delivery_threshold_paise
        )
        else policy.delivery_fee_paise
    )
    small_basket = (
        policy.small_basket_fee_paise
        if (
            policy.small_basket_threshold_paise is not None
            and items_subtotal_paise < policy.small_basket_threshold_paise
        )
        else 0
    )
    discount = (
        policy.verified_discount_paise
        if (
            policy.discount_min_subtotal_paise is None
            or items_subtotal_paise >= policy.discount_min_subtotal_paise
        )
        else 0
    )
    total_fees = (
        delivery
        + policy.handling_fee_paise
        + small_basket
        + policy.packaging_fee_paise
        + policy.surge_fee_paise
        + policy.extra_tax_paise
        - discount
    )
    delivered = max(0, items_subtotal_paise + total_fees)
    return StoreFeeBreakdown(
        provider=policy.provider,
        items_subtotal_paise=items_subtotal_paise,
        fees_known=True,
        delivery_fee_paise=delivery,
        handling_fee_paise=policy.handling_fee_paise,
        small_basket_fee_paise=small_basket,
        packaging_fee_paise=policy.packaging_fee_paise,
        surge_fee_paise=policy.surge_fee_paise,
        extra_tax_paise=policy.extra_tax_paise,
        verified_discount_paise=discount,
        total_fees_paise=total_fees,
        delivered_total_paise=delivered,
        meets_min_basket=meets_min,
        min_basket_paise=policy.min_basket_paise,
        unknown_charges=list(policy.unknown_charges),
    )


# ---- Deterministic Bounded Integer Basket Solver ----


def _pack_label(o: NormalizedOffer) -> str:
    size_s = (
        str(int(o.unit_size)) if float(o.unit_size).is_integer() else f"{o.unit_size:g}"
    )
    if o.pack_count > 1:
        return f"{o.pack_count} × {size_s} {o.unit}"
    return f"{size_s} {o.unit}"


def _solve_scenario(
    *,
    scenario_id: Literal["instamart_only", "zepto_only", "combined"],
    label: str,
    items: list[ShoppingListItem],
    allowed_providers: list[ProviderId],
    evaluated_by_item: dict[str, list[EvaluatedOffer]],
    fee_policies: dict[ProviderId, ProviderFeePolicy],
    budget_paise: int | None,
    deadline_minutes: int | None,
) -> tuple[BasketScenario, bool]:
    """Solve one scenario via exact bounded enumeration with deterministic tie-breaking.

    Returns `(scenario, was_truncated)`.
    """
    if not allowed_providers or not items:
        return (
            BasketScenario(
                scenario_id=scenario_id,
                label=label,
                status="unavailable",
                unknowns=["No eligible store checked for this scenario."],
            ),
            False,
        )

    truncated = False
    candidates_per_item: list[tuple[ShoppingListItem, list[EvaluatedOffer]]] = []
    missing_ids: list[str] = []

    for item in items:
        all_eval = [
            ev
            for ev in evaluated_by_item.get(item.item_id, [])
            if ev.offer.provider in allowed_providers
        ]
        # Honor explicit product lock if user locked an offer in this scenario.
        if item.locked_offer_id:
            locked = [
                ev
                for ev in all_eval
                if ev.offer.offer_id == item.locked_offer_id
                and ev.packs_needed is not None
                and ev.offer.in_stock
                and ev.match_tier != "ineligible"
                and (
                    ev.offer.stock_qty is None or ev.packs_needed <= ev.offer.stock_qty
                )
                and (
                    ev.offer.max_order_qty is None
                    or ev.packs_needed <= ev.offer.max_order_qty
                )
                and (
                    deadline_minutes is None
                    or ev.offer.eta_max_minutes is None
                    or ev.offer.eta_max_minutes <= deadline_minutes
                )
            ]
            pool = locked
        else:
            pool = [ev for ev in all_eval if ev.feasible]

        if not pool:
            missing_ids.append(item.item_id)
            continue

        # Sort deterministically: lowest line total, then exact before equivalent_pack, less excess, stable ID
        pool.sort(
            key=lambda ev: (
                ev.line_total_paise if ev.line_total_paise is not None else 10**12,
                0 if ev.match_tier == "exact" else 1,
                ev.excess_amount,
                ev.offer.offer_id,
            )
        )
        if len(pool) > MAX_CANDIDATES_PER_ITEM:
            # Preserve at least top candidates per allowed provider before truncating
            kept: list[EvaluatedOffer] = []
            seen_ids: set[str] = set()
            per_prov = max(2, MAX_CANDIDATES_PER_ITEM // len(allowed_providers))
            for prov in allowed_providers:
                for ev in [x for x in pool if x.offer.provider == prov][:per_prov]:
                    if ev.offer.offer_id not in seen_ids:
                        kept.append(ev)
                        seen_ids.add(ev.offer.offer_id)
            for ev in pool:
                if len(kept) >= MAX_CANDIDATES_PER_ITEM:
                    break
                if ev.offer.offer_id not in seen_ids:
                    kept.append(ev)
                    seen_ids.add(ev.offer.offer_id)
            pool = kept[:MAX_CANDIDATES_PER_ITEM]
            truncated = True
        candidates_per_item.append((item, pool))

    if not candidates_per_item:
        return (
            BasketScenario(
                scenario_id=scenario_id,
                label=label,
                status="infeasible",
                missing_item_ids=missing_ids,
                unknowns=["No feasible offers matched all constraints."],
            ),
            truncated,
        )

    best_key: tuple | None = None
    best_choice: tuple[EvaluatedOffer, ...] | None = None
    best_breakdowns: list[StoreFeeBreakdown] = []
    best_all_fees_known = False
    best_items_subtotal = 0
    best_total_fees: int | None = None
    best_delivered: int | None = None
    best_excess = 0

    checked = 0
    for combo in itertools.product(*(pool for _, pool in candidates_per_item)):
        checked += 1
        if checked > MAX_COMBINATIONS:
            truncated = True
            break

        subtotals: dict[ProviderId, int] = {}
        excess_sum = 0
        for ev in combo:
            p = ev.offer.provider
            subtotals[p] = subtotals.get(p, 0) + (ev.line_total_paise or 0)
            excess_sum += ev.excess_amount

        used_provs: list[ProviderId] = sorted(subtotals.keys())
        breakdowns: list[StoreFeeBreakdown] = []
        min_basket_ok = True
        all_fees_known = True
        fees_sum = 0
        for p in used_provs:
            pol = fee_policies.get(p, ProviderFeePolicy(provider=p, fees_known=False))
            bd = compute_store_fees(pol, subtotals[p])
            breakdowns.append(bd)
            if not bd.meets_min_basket:
                min_basket_ok = False
            if not bd.fees_known or bd.total_fees_paise is None:
                all_fees_known = False
            else:
                fees_sum += bd.total_fees_paise

        if not min_basket_ok:
            continue

        items_sub = sum(subtotals.values())
        objective_cost = items_sub + fees_sum if all_fees_known else items_sub
        offer_ids = tuple(sorted(ev.offer.offer_id for ev in combo))
        # Exact tie-break: lowest cost -> fewer stores -> less excess -> stable offer IDs
        key = (objective_cost, len(used_provs), excess_sum, offer_ids)
        if best_key is None or key < best_key:
            best_key = key
            best_choice = combo
            best_breakdowns = breakdowns
            best_all_fees_known = all_fees_known
            best_items_subtotal = items_sub
            best_total_fees = fees_sum if all_fees_known else None
            best_delivered = (items_sub + fees_sum) if all_fees_known else None
            best_excess = excess_sum

    if best_choice is None:
        return (
            BasketScenario(
                scenario_id=scenario_id,
                label=label,
                status="infeasible",
                missing_item_ids=missing_ids,
                unknowns=[
                    "No valid basket satisfied store minimum basket requirements."
                ],
            ),
            truncated,
        )

    lines: list[BasketLine] = []
    unknowns: list[str] = []
    eta_values: list[int] = []
    any_missing_eta = False

    for (item, _), ev in zip(candidates_per_item, best_choice, strict=True):
        o = ev.offer
        packs = ev.packs_needed or 1
        lines.append(
            BasketLine(
                item_id=item.item_id,
                item_name=item.name,
                provider=o.provider,
                offer_id=o.offer_id,
                title=o.title,
                brand=o.brand,
                spin_id=o.spin_id,
                sku_id=o.sku_id,
                pack_label=_pack_label(o),
                packs=packs,
                unit_price_paise=o.selling_price_paise,
                line_total_paise=packs * o.selling_price_paise,
                delivered_amount=packs * o.normalized_amount,
                normalized_unit=o.normalized_unit,
                excess_amount=ev.excess_amount,
                match_tier="substitution"
                if ev.match_tier == "substitution"
                else ev.match_tier,
                warnings=list(ev.unverified_constraints),
            )
        )
        for u in ev.unverified_constraints:
            if u not in unknowns:
                unknowns.append(u)
        if o.eta_max_minutes is None:
            any_missing_eta = True
        else:
            eta_values.append(o.eta_max_minutes)

    for bd in best_breakdowns:
        for ch in bd.unknown_charges:
            if ch not in unknowns:
                unknowns.append(ch)

    latest_eta = max(eta_values) if (eta_values and not any_missing_eta) else None
    eta_verified = bool(eta_values and not any_missing_eta)

    budget_status: Literal[
        "within_budget", "over_budget", "unverified_fees", "not_set"
    ] = "not_set"
    if budget_paise is not None:
        if not best_all_fees_known or best_delivered is None:
            budget_status = (
                "over_budget"
                if best_items_subtotal > budget_paise
                else "unverified_fees"
            )
            if budget_status == "unverified_fees":
                unknowns.append(
                    "Budget compliance cannot be guaranteed because mandatory store fees are unknown"
                )
        elif best_delivered <= budget_paise:
            budget_status = "within_budget"
        else:
            budget_status = "over_budget"

    # Determine status: missing items -> partial; strict deadline with unknown ETA -> unverified
    if missing_ids:
        status: Literal[
            "complete", "partial", "infeasible", "unverified", "unavailable"
        ] = "partial"
    elif deadline_minutes is not None and not eta_verified:
        status = "unverified"
    else:
        status = "complete"

    return (
        BasketScenario(
            scenario_id=scenario_id,
            label=label,
            status=status,
            providers_used=[bd.provider for bd in best_breakdowns],
            lines=lines,
            missing_item_ids=missing_ids,
            items_subtotal_paise=best_items_subtotal,
            total_fees_paise=best_total_fees,
            delivered_total_paise=best_delivered,
            pricing_basis="delivered_complete"
            if best_all_fees_known
            else "items_only_fees_unknown",
            store_breakdowns=best_breakdowns,
            latest_eta_minutes=latest_eta,
            eta_verified=eta_verified,
            budget_status=budget_status,
            unknowns=list(dict.fromkeys(unknowns)),
            total_excess_amount=best_excess,
        ),
        truncated,
    )


def optimize_basket(
    *,
    items: list[ShoppingListItem],
    offers_by_item: dict[str, list[NormalizedOffer]],
    fee_policies: dict[ProviderId, ProviderFeePolicy],
    checked_providers: list[ProviderId],
    destinations: dict[ProviderId, MaskedDestination],
    user_confirmed_same_destination: bool = False,
    prefer_one_store: bool = False,
    budget_paise: int | None = None,
    deadline_minutes: int | None = None,
) -> BasketOptimizationResult:
    """Compute Instamart-only, Zepto-only, and combined scenarios from one fresh snapshot."""
    dest_check = verify_destinations(
        destinations,
        checked_providers=checked_providers,
        user_confirmed_same=user_confirmed_same_destination,
    )

    evaluated_by_item: dict[str, list[EvaluatedOffer]] = {}
    for item in items:
        raw_offers = [
            o
            for o in offers_by_item.get(item.item_id, [])
            if o.provider in checked_providers
        ]
        evals = [
            evaluate_offer_for_item(item, o, deadline_minutes=deadline_minutes)
            for o in raw_offers
        ]
        # Order: exact first, equivalent_pack second, substitution third, ineligible last; then cheapest
        tier_rank = {
            "exact": 0,
            "equivalent_pack": 1,
            "substitution": 2,
            "ineligible": 3,
        }
        evals.sort(
            key=lambda e: (
                tier_rank[e.match_tier],
                0 if e.feasible else 1,
                e.line_total_paise if e.line_total_paise is not None else 10**12,
                e.offer.offer_id,
            )
        )
        evaluated_by_item[item.item_id] = evals

    im_allowed: list[ProviderId] = (
        ["instamart"] if "instamart" in checked_providers else []
    )
    zp_allowed: list[ProviderId] = ["zepto"] if "zepto" in checked_providers else []
    both_allowed: list[ProviderId] = (
        list(checked_providers)
        if len(checked_providers) >= 2 and dest_check.can_combine
        else []
    )

    s_im, t1 = _solve_scenario(
        scenario_id="instamart_only",
        label="Swiggy Instamart only",
        items=items,
        allowed_providers=im_allowed,
        evaluated_by_item=evaluated_by_item,
        fee_policies=fee_policies,
        budget_paise=budget_paise,
        deadline_minutes=deadline_minutes,
    )
    s_zp, t2 = _solve_scenario(
        scenario_id="zepto_only",
        label="Zepto only",
        items=items,
        allowed_providers=zp_allowed,
        evaluated_by_item=evaluated_by_item,
        fee_policies=fee_policies,
        budget_paise=budget_paise,
        deadline_minutes=deadline_minutes,
    )
    s_comb, t3 = _solve_scenario(
        scenario_id="combined",
        label="Best combination",
        items=items,
        allowed_providers=both_allowed,
        evaluated_by_item=evaluated_by_item,
        fee_policies=fee_policies,
        budget_paise=budget_paise,
        deadline_minutes=deadline_minutes,
    )
    if not dest_check.can_combine and len(checked_providers) >= 2:
        s_comb.unknowns = [dest_check.reason]

    scenarios = {
        "instamart_only": s_im,
        "zepto_only": s_zp,
        "combined": s_comb,
    }
    truncated = t1 or t2 or t3

    # Coverage note
    if len(checked_providers) == 0:
        coverage_note = "No connected stores checked"
    elif len(checked_providers) == 1:
        coverage_note = f"Only one store checked ({checked_providers[0].title()})"
    elif not dest_check.can_combine:
        coverage_note = (
            "Destinations unverified or mismatched — stores shown separately"
        )
    else:
        coverage_note = "Both Swiggy Instamart and Zepto checked"

    # Choose recommended scenario
    def _rank_key(sc: BasketScenario) -> tuple:
        cost = (
            sc.delivered_total_paise
            if sc.pricing_basis == "delivered_complete"
            and sc.delivered_total_paise is not None
            else sc.items_subtotal_paise
        )
        return (
            0 if sc.status == "complete" else (1 if sc.status == "unverified" else 2),
            cost,
            len(sc.providers_used),
            sc.total_excess_amount,
            sc.scenario_id,
        )

    single_candidates = [
        sc for sc in (s_im, s_zp) if sc.status in ("complete", "unverified")
    ]
    complete_singles = [sc for sc in (s_im, s_zp) if sc.status == "complete"]

    recommended: BasketScenario | None = None
    if prefer_one_store and single_candidates:
        recommended = min(single_candidates, key=_rank_key)
    else:
        all_usable = [
            sc for sc in (s_im, s_zp, s_comb) if sc.status in ("complete", "unverified")
        ]
        if all_usable:
            best = min(all_usable, key=_rank_key)
            # Only recommend splitting when it strictly improves the objective vs best single store
            if best.scenario_id == "combined" and len(best.providers_used) == 1:
                # Map single-store combined result back to its explicit single-store scenario
                only_p = best.providers_used[0]
                recommended = s_im if only_p == "instamart" else s_zp
            else:
                recommended = best
        else:
            # Surface best partial scenario if any, without marking complete
            partials = [sc for sc in (s_im, s_zp, s_comb) if sc.status == "partial"]
            if partials:
                recommended = min(
                    partials,
                    key=lambda sc: (len(sc.missing_item_ids), sc.items_subtotal_paise),
                )

    # Savings calculation (strictly apples-to-apples!)
    savings_paise: int | None = None
    savings_baseline_label: str | None = None
    items_sub_diff_paise: int | None = None

    if (
        recommended
        and recommended.status == "complete"
        and len(checked_providers) >= 2
        and dest_check.can_combine
    ):
        # Delivered-cost savings ONLY when BOTH recommended AND at least one complete single-store baseline have known fees
        comparable_singles = [
            sc
            for sc in complete_singles
            if sc.pricing_basis == "delivered_complete"
            and sc.delivered_total_paise is not None
        ]
        if (
            recommended.pricing_basis == "delivered_complete"
            and recommended.delivered_total_paise is not None
            and comparable_singles
        ):
            best_single = min(
                comparable_singles, key=lambda sc: sc.delivered_total_paise or 10**12
            )
            diff = (
                best_single.delivered_total_paise or 0
            ) - recommended.delivered_total_paise
            if (
                recommended.scenario_id == "combined"
                and len(recommended.providers_used) > 1
            ):
                savings_paise = max(0, diff)
                savings_baseline_label = best_single.label
            elif len(comparable_singles) == 2:
                other = next(
                    sc
                    for sc in comparable_singles
                    if sc.scenario_id != recommended.scenario_id
                )
                savings_paise = max(
                    0,
                    (other.delivered_total_paise or 0)
                    - recommended.delivered_total_paise,
                )
                savings_baseline_label = other.label
        elif (
            recommended.pricing_basis == "items_only_fees_unknown" and complete_singles
        ):
            # Explicitly labeled items-only subtotal difference (NEVER delivered savings!)
            best_single_sub = min(
                complete_singles, key=lambda sc: sc.items_subtotal_paise
            )
            if (
                recommended.scenario_id == "combined"
                and len(recommended.providers_used) > 1
                and best_single_sub.items_subtotal_paise
                > recommended.items_subtotal_paise
            ):
                items_sub_diff_paise = (
                    best_single_sub.items_subtotal_paise
                    - recommended.items_subtotal_paise
                )

    pricing_basis: Literal[
        "delivered_complete", "items_only_fees_unknown", "incomplete"
    ]
    if not recommended or recommended.status not in ("complete", "unverified"):
        pricing_basis = "incomplete"
    else:
        pricing_basis = recommended.pricing_basis

    explanation = _build_explanation(
        recommended=recommended,
        s_im=s_im,
        s_zp=s_zp,
        s_comb=s_comb,
        savings_paise=savings_paise,
        savings_baseline_label=savings_baseline_label,
        items_sub_diff_paise=items_sub_diff_paise,
        coverage_note=coverage_note,
        prefer_one_store=prefer_one_store,
        dest_check=dest_check,
    )

    return BasketOptimizationResult(
        recommended_scenario_id=recommended.scenario_id if recommended else None,
        pricing_basis=pricing_basis,
        coverage_note=coverage_note,
        savings_paise=savings_paise,
        savings_baseline_label=savings_baseline_label,
        items_subtotal_difference_paise=items_sub_diff_paise,
        search_completeness="best_found_among_checked_offers"
        if truncated
        else "exhaustive_checked_offers",
        explanation=explanation,
        scenarios=scenarios,
        item_comparisons=evaluated_by_item,
        destination_check=dest_check,
    )


def _fmt_rs(paise: int) -> str:
    rupees = paise / 100
    return f"₹{rupees:,.0f}" if rupees.is_integer() else f"₹{rupees:,.2f}"


def _build_explanation(
    *,
    recommended: BasketScenario | None,
    s_im: BasketScenario,
    s_zp: BasketScenario,
    s_comb: BasketScenario,
    savings_paise: int | None,
    savings_baseline_label: str | None,
    items_sub_diff_paise: int | None,
    coverage_note: str,
    prefer_one_store: bool,
    dest_check: DestinationCheck,
) -> str:
    if not recommended:
        return f"No feasible basket found across checked offers. {coverage_note}."
    if recommended.status == "partial":
        return (
            f"Partial basket only ({len(recommended.missing_item_ids)} item(s) unavailable). "
            f"Available items subtotal is {_fmt_rs(recommended.items_subtotal_paise)}."
        )
    if recommended.pricing_basis == "items_only_fees_unknown":
        base = (
            f"Items only · fees unknown: {recommended.label} has an item subtotal of "
            f"{_fmt_rs(recommended.items_subtotal_paise)} across {len(recommended.providers_used)} store(s). "
        )
        if items_sub_diff_paise:
            base += (
                f"Item subtotal is {_fmt_rs(items_sub_diff_paise)} below the lowest single-store subtotal, "
                "but delivery and handling fees are unknown so no delivered winner or net savings can be claimed."
            )
        else:
            base += "Delivery and mandatory store fees are unknown, so no delivered winner or budget guarantee is claimed."
        return base

    total = recommended.delivered_total_paise or 0
    fees = recommended.total_fees_paise or 0
    if recommended.scenario_id == "combined" and len(recommended.providers_used) > 1:
        msg = (
            f"Splitting across Swiggy Instamart and Zepto costs {_fmt_rs(total)} delivered "
            f"(items {_fmt_rs(recommended.items_subtotal_paise)} + fees {_fmt_rs(fees)})."
        )
        if savings_paise and savings_baseline_label:
            msg += f" Saves {_fmt_rs(savings_paise)} vs {savings_baseline_label}."
        return msg

    msg = (
        f"{recommended.label} wins at {_fmt_rs(total)} delivered "
        f"(items {_fmt_rs(recommended.items_subtotal_paise)} + fees {_fmt_rs(fees)})."
    )
    if prefer_one_store:
        msg += " Single-store preference applied."
    elif (
        dest_check.can_combine
        and s_comb.status == "complete"
        and s_comb.delivered_total_paise is not None
        and s_comb.delivered_total_paise >= total
        and len(s_comb.providers_used) > 1
    ):
        msg += f" Splitting would cost {_fmt_rs(s_comb.delivered_total_paise)} once per-store fees are included."
    elif savings_paise and savings_baseline_label:
        msg += f" Saves {_fmt_rs(savings_paise)} vs {savings_baseline_label}."
    elif not dest_check.can_combine:
        msg += f" {coverage_note}."
    return msg


def compute_replan_diff(
    prev_rev: int,
    new_rev: int,
    prev_result: BasketOptimizationResult | None,
    new_result: BasketOptimizationResult | None,
    reason_hint: str = "",
) -> ReplanDiff | None:
    if not prev_result or not new_result or prev_rev == new_rev:
        return None
    p_sc = (
        prev_result.scenarios.get(prev_result.recommended_scenario_id)
        if prev_result.recommended_scenario_id
        else None
    )
    n_sc = (
        new_result.scenarios.get(new_result.recommended_scenario_id)
        if new_result.recommended_scenario_id
        else None
    )
    p_amt = (
        p_sc.delivered_total_paise
        if p_sc and p_sc.pricing_basis == "delivered_complete"
        else (p_sc.items_subtotal_paise if p_sc else None)
    )
    n_amt = (
        n_sc.delivered_total_paise
        if n_sc and n_sc.pricing_basis == "delivered_complete"
        else (n_sc.items_subtotal_paise if n_sc else None)
    )
    comparable = (
        p_amt is not None
        and n_amt is not None
        and prev_result.pricing_basis == new_result.pricing_basis
    )
    delta = (n_amt - p_amt) if comparable else None

    prev_map = {
        ln.item_id: (ln.provider, ln.offer_id, ln.packs, ln.line_total_paise)
        for ln in (p_sc.lines if p_sc else [])
    }
    new_map = {
        ln.item_id: (ln.provider, ln.offer_id, ln.packs, ln.line_total_paise)
        for ln in (n_sc.lines if n_sc else [])
    }
    changed = [
        iid
        for iid in sorted(set(prev_map) | set(new_map))
        if prev_map.get(iid) != new_map.get(iid)
    ]

    if reason_hint:
        reason = reason_hint
    elif prev_result.pricing_basis != new_result.pricing_basis:
        reason = f"Pricing basis changed ({prev_result.pricing_basis} → {new_result.pricing_basis})."
    elif delta is not None and delta != 0:
        direction = "increased" if delta > 0 else "decreased"
        reason = f"Recommended total {direction} by {_fmt_rs(abs(delta))} across {len(changed)} changed line(s)."
    elif changed:
        reason = f"Allocation updated across {len(changed)} item(s) at the same total."
    else:
        reason = "Refreshed offers produced the same basket."

    return ReplanDiff(
        prev_rev=prev_rev,
        new_rev=new_rev,
        prev_basis=prev_result.pricing_basis,
        new_basis=new_result.pricing_basis,
        prev_amount_paise=p_amt,
        new_amount_paise=n_amt,
        delta_paise=delta,
        changed_items=changed,
        reason=reason,
    )


def draft_list_from_event_brief(inputs: dict) -> dict:
    """Convert an event brief into an editable draft list WITHOUT assuming 1 pack = 1 serving."""
    people = inputs.get("people")
    budget = inputs.get("budget")
    cats = inputs.get("categories") or ["snack", "beverage", "dessert"]
    questions: list[str] = []
    if people:
        questions.append(
            f"Your event brief is for {people} guests. Choose a serving size per guest (e.g. grams or ml per person) and exact retail products below before searching — SWARM never assumes 1 grocery pack equals 1 serving."
        )
    else:
        questions.append(
            "Enter the retail products, pack sizes, and quantities you want to compare."
        )
    draft_items: list[dict] = []
    defaults_map = {
        "snack": (
            "Savory snack pack (choose product & weight)",
            "namkeen OR chips",
            "g",
        ),
        "beverage": (
            "Beverage bottles (choose product & volume)",
            "lemon drink OR juice",
            "ml",
        ),
        "dessert": (
            "Dessert pack (choose product & weight)",
            "brownie OR gulab jamun",
            "g",
        ),
    }
    for idx, c in enumerate(cats, start=1):
        label, query, unit = defaults_map.get(
            c, (f"{c.title()} (choose product)", c, "count")
        )
        draft_items.append(
            {
                "item_id": f"item_{idx}",
                "name": label,
                "query": query,
                "brand": "",
                "variant": "",
                "dietary": ["vegetarian"] if inputs.get("vegetarian", True) else [],
                "required_amount": None,
                "unit": unit,
                "required_packs": 1,
                "require_sealed_pack": False,
                "require_individual_servings": False,
                "notes": f"Draft imported from event brief ({people or '?'} guests) — set exact pack size/quantity.",
            }
        )
    return {
        "draft_items": draft_items,
        "budget_paise": budget,
        "clarifications_required": questions,
    }
