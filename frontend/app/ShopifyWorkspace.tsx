"use client";
import { useEffect, useRef, useState } from "react";
import {
  AlertCircle,
  AlertTriangle,
  ArrowDown,
  ArrowUp,
  Check,
  ChevronDown,
  ExternalLink,
  Lock,
  Minus,
  Plus,
  RefreshCw,
  RotateCcw,
  Scale,
  Search,
  ShieldCheck,
  ShoppingBag,
  Store,
  Trash2,
} from "lucide-react";
import { money } from "./diff";

export type ShopifyConfig = {
  search_enabled: boolean;
  compare_enabled: boolean;
  profile_url: string;
  ucp_version: string;
  default_country: string;
  default_currency: string;
  default_postal_code: string;
  primary_demo_query: string;
  demo_queries: string[];
  sample_basket_enabled: boolean;
  fee_basis_note: string;
};

type SellerOffer = {
  source: "shopify_catalog" | "sample_grocery";
  offer_id: string;
  seller_id: string;
  seller_name: string;
  seller_domain: string;
  product_cluster_id: string;
  variant_id: string;
  title: string;
  brand: string;
  options_text: string;
  formulation_tags: string[];
  pack_count: number;
  unit_size: number;
  unit: string;
  normalized_amount: number;
  normalized_unit: string;
  currency: string;
  price_paise: number;
  unit_price_paise: number | null;
  available: boolean;
  destination_country: string;
  destination_postal_code: string;
  ships_from_india: boolean;
  shipping_estimate_paise: number | null;
  shipping_estimate_title: string;
  shipping_currency: string | null;
  delivery_estimate: string;
  observed_at: string;
  url: string | null;
  image_url: string | null;
  unknown_fields: string[];
};

type EvaluatedOffer = {
  offer: SellerOffer;
  match_tier: "exact" | "alternative" | "ineligible";
  packs_needed: number | null;
  line_subtotal_paise: number | null;
  mismatch_reasons: string[];
};

type SearchResponse = {
  source: "shopify_catalog";
  disclosure: string;
  query: string;
  country: string;
  postal_code: string;
  currency: string;
  ships_from_india: boolean;
  ucp_version: string | null;
  capabilities: string[];
  checked_at: string;
  latency_ms: number;
  cached: boolean;
  distinct_exact_sellers: number;
  excluded_currency_count: number;
  exact: EvaluatedOffer[];
  alternatives: EvaluatedOffer[];
  ineligible: EvaluatedOffer[];
  fee_basis: string;
  fee_label: string;
};

type BasketLine = {
  item_id: string;
  query: string;
  offer_id: string;
  seller_id: string;
  seller_name: string;
  title: string;
  options_text: string;
  packs: number;
  unit_price_paise: number;
  line_subtotal_paise: number;
  shipping_estimate_paise: number | null;
  shipping_estimate_title: string;
  url: string | null;
  match_tier: string;
};

type SellerBreakdown = {
  seller_id: string;
  seller_name: string;
  seller_domain: string;
  item_count: number;
  items_subtotal_paise: number;
  delivery_fee_paise: number | null;
  total_paise: number;
  store_url: string | null;
};

type BasketPlan = {
  mode: "split" | "single_store";
  lines: BasketLine[];
  sellers: SellerBreakdown[];
  items_subtotal_paise: number;
  delivery_total_paise: number | null;
  total_paise: number;
  seller_count: number;
};

type ComparisonResult = {
  source: "shopify_catalog" | "sample_grocery";
  currency: string;
  fee_basis: "confirmed_basket_fee" | "items_only_shipping_at_store";
  fee_label: string;
  partial_coverage: boolean;
  coverage_note: string;
  winning_mode: "split" | "single_store" | "none";
  recommended: BasketPlan | null;
  split_plan: BasketPlan | null;
  single_store_baseline: BasketPlan | null;
  savings_paise: number | null;
  savings_basis: string;
  explanation: string;
  item_results: {
    item_id: string;
    query: string;
    quantity: number;
    exact: EvaluatedOffer[];
    alternatives: EvaluatedOffer[];
    ineligible: EvaluatedOffer[];
    excluded_currency_count: number;
    distinct_exact_sellers: number;
  }[];
  checked_at: string;
};

type SampleCatalogItem = {
  item_id: string;
  name: string;
  pack_label: string;
  size: number;
  unit: string;
  prices: Record<string, number>;
};

type SampleResponse = {
  source: "sample_grocery";
  disclosure: string;
  stores: Record<string, string>;
  delivery_fees: Record<string, number>;
  catalog: SampleCatalogItem[];
  comparison: ComparisonResult | null;
};

export type LiveBasketEntry = {
  item_id: string;
  query: string;
  quantity: number;
  locked_offer_id?: string | null;
  include_alternatives?: boolean;
};

function fmtTimeIST(iso: string): string {
  try {
    const dt = new Date(iso);
    return dt.toLocaleTimeString("en-IN", {
      timeZone: "Asia/Kolkata",
      hour: "numeric",
      minute: "2-digit",
      hour12: true,
    });
  } catch {
    return iso;
  }
}

function unitLabel(o: SellerOffer): string {
  if (o.unit_price_paise === null) return "";
  if (o.normalized_unit === "g") return `${money(o.unit_price_paise)} / 100g`;
  if (o.normalized_unit === "ml") return `${money(o.unit_price_paise)} / 100ml`;
  return `${money(o.unit_price_paise)} / unit`;
}

function ProductThumb({ src, alt }: { src: string | null; alt: string }) {
  const [failed, setFailed] = useState(false);
  if (!src || failed) {
    return (
      <div className="shop-thumb shop-thumb-fallback" aria-hidden="true">
        <ShoppingBag size={20} strokeWidth={1.6} />
      </div>
    );
  }
  return (
    <img
      className="shop-thumb"
      src={src}
      alt={alt}
      loading="lazy"
      referrerPolicy="no-referrer"
      onError={() => setFailed(true)}
    />
  );
}

async function postJson<T>(path: string, body: object): Promise<T> {
  const res = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const data = await res.json().catch(() => null);
  if (!res.ok) {
    throw new Error(
      typeof data?.detail === "string"
        ? data.detail
        : `Request failed (HTTP ${res.status}).`,
    );
  }
  return data as T;
}

const DEFAULT_SAMPLE_QTY: Record<string, number> = {
  milk: 1,
  bread: 1,
  chips: 1,
  cola: 1,
};

const DEFAULT_LIVE_PRESET: LiveBasketEntry[] = [
  { item_id: "nutella", query: "Nutella Hazelnut Spread 350g", quantity: 1 },
  { item_id: "biscoff", query: "Lotus Biscoff Spread 400g", quantity: 1 },
];

export default function ShopifyWorkspace({
  mode,
  config,
  basketTab,
  onBasketTabChange,
  onSwitchMode,
  liveBasket,
  onLiveBasketChange,
}: {
  mode: "search" | "basket";
  config: ShopifyConfig | null;
  basketTab: "shopify" | "sample";
  onBasketTabChange: (t: "shopify" | "sample") => void;
  onSwitchMode: (m: "search" | "basket" | "sandbox") => void;
  liveBasket: LiveBasketEntry[];
  onLiveBasketChange: (next: LiveBasketEntry[]) => void;
}) {
  // ---- Search state ----
  const [query, setQuery] = useState(
    config?.primary_demo_query || "Nutella Hazelnut Spread 350g",
  );
  const [pin, setPin] = useState(config?.default_postal_code || "110001");
  const [shipsFromIN, setShipsFromIN] = useState(true);
  const [sortBy, setSortBy] = useState<"price" | "unit">("price");
  const [searchBusy, setSearchBusy] = useState(false);
  const [searchErr, setSearchErr] = useState("");
  const [searchRes, setSearchRes] = useState<SearchResponse | null>(null);
  const [prevPrices, setPrevPrices] = useState<Record<string, number>>({});
  const [showAlts, setShowAlts] = useState(false);

  // ---- Live Shopify basket state ----
  const [liveCmpBusy, setLiveCmpBusy] = useState(false);
  const [liveCmpErr, setLiveCmpErr] = useState("");
  const [liveCmp, setLiveCmp] = useState<{
    disclosure: string;
    ucp_version: string | null;
    comparison: ComparisonResult;
  } | null>(null);
  const [livePreferSingle, setLivePreferSingle] = useState(false);
  const [newBasketItem, setNewBasketItem] = useState("");

  // ---- Interactive Sample Grocery state ----
  const [sampleQty, setSampleQty] =
    useState<Record<string, number>>(DEFAULT_SAMPLE_QTY);
  const [sampleLocks, setSampleLocks] = useState<Record<string, string>>({});
  const [samplePreferSingle, setSamplePreferSingle] = useState(false);
  const [sampleData, setSampleData] = useState<SampleResponse | null>(null);
  const [sampleBusy, setSampleBusy] = useState(false);
  const [sampleErr, setSampleErr] = useState("");
  const [changedRows, setChangedRows] = useState<Record<string, boolean>>({});
  const prevAllocRef = useRef<Record<string, string>>({});
  const sampleInitRef = useRef(false);

  // Check staleness (> 10 minutes) for live results
  const isStale = searchRes
    ? Date.now() - new Date(searchRes.checked_at).getTime() > 10 * 60 * 1000
    : false;

  async function runSearch(targetQuery: string, opts?: { refresh?: boolean }) {
    if (!config?.search_enabled) return;
    const q = targetQuery.trim();
    if (q.length < 2) {
      setSearchErr("Enter at least 2 characters to search.");
      return;
    }
    setSearchBusy(true);
    setSearchErr("");
    if (opts?.refresh && searchRes) {
      const snap: Record<string, number> = {};
      for (const e of [...searchRes.exact, ...searchRes.alternatives]) {
        snap[e.offer.offer_id] = e.offer.price_paise;
      }
      setPrevPrices(snap);
    } else {
      setPrevPrices({});
    }
    try {
      const data = await postJson<SearchResponse>("/api/shopify/search", {
        query: q,
        country: "IN",
        postal_code: pin.trim() || "110001",
        currency: "INR",
        ships_from_india: shipsFromIN,
        limit: 12,
        refresh: Boolean(opts?.refresh),
      });
      setSearchRes(data);
    } catch (e) {
      setSearchErr(e instanceof Error ? e.message : String(e));
    } finally {
      setSearchBusy(false);
    }
  }

  async function runLiveCompare(
    items: LiveBasketEntry[],
    opts?: { preferSingle?: boolean; refresh?: boolean },
  ) {
    if (!config?.compare_enabled || !items.length) return;
    setLiveCmpBusy(true);
    setLiveCmpErr("");
    try {
      const data = await postJson<{
        disclosure: string;
        ucp_version: string | null;
        comparison: ComparisonResult;
      }>("/api/shopify/compare", {
        items: items.map((it) => ({
          item_id: it.item_id,
          query: it.query,
          quantity: it.quantity,
          locked_offer_id: it.locked_offer_id || null,
          include_alternatives: Boolean(it.include_alternatives),
        })),
        country: "IN",
        postal_code: pin.trim() || "110001",
        currency: "INR",
        ships_from_india: shipsFromIN,
        prefer_single_store: opts?.preferSingle ?? livePreferSingle,
        refresh: Boolean(opts?.refresh),
      });
      setLiveCmp(data);
    } catch (e) {
      setLiveCmpErr(e instanceof Error ? e.message : String(e));
    } finally {
      setLiveCmpBusy(false);
    }
  }

  async function solveSample(
    nextQty: Record<string, number>,
    nextLocks: Record<string, string>,
    nextPrefer: boolean,
  ) {
    setSampleBusy(true);
    setSampleErr("");
    try {
      const data = await postJson<SampleResponse>("/api/sample-basket/solve", {
        quantities: nextQty,
        locked_stores: nextLocks,
        prefer_single_store: nextPrefer,
      });
      const nextAlloc: Record<string, string> = {};
      for (const ln of data.comparison?.recommended?.lines || []) {
        nextAlloc[ln.item_id] =
          `${ln.seller_id}:${ln.packs}:${ln.line_subtotal_paise}`;
      }
      const changed: Record<string, boolean> = {};
      if (Object.keys(prevAllocRef.current).length > 0) {
        for (const [k, sig] of Object.entries(nextAlloc)) {
          if (prevAllocRef.current[k] !== sig) changed[k] = true;
        }
      }
      prevAllocRef.current = nextAlloc;
      setChangedRows(changed);
      setSampleData(data);
      if (Object.keys(changed).length > 0) {
        window.setTimeout(() => setChangedRows({}), 900);
      }
    } catch (e) {
      setSampleErr(e instanceof Error ? e.message : String(e));
    } finally {
      setSampleBusy(false);
    }
  }

  useEffect(() => {
    if (mode === "basket" && !sampleInitRef.current) {
      sampleInitRef.current = true;
      void solveSample(sampleQty, sampleLocks, samplePreferSingle);
    }
  }, [mode]);

  function addQueryToLiveBasket(q: string) {
    const clean = q.trim();
    if (clean.length < 2) return;
    const id =
      clean
        .toLowerCase()
        .replace(/[^a-z0-9]+/g, "_")
        .slice(0, 32) || "item";
    const existing = liveBasket.find(
      (b) => b.query.toLowerCase() === clean.toLowerCase(),
    );
    const next = existing
      ? liveBasket.map((b) =>
          b.item_id === existing.item_id
            ? { ...b, quantity: Math.min(50, b.quantity + 1) }
            : b,
        )
      : [
          ...liveBasket.slice(0, 5),
          {
            item_id: `${id}_${Date.now().toString(36)}`,
            query: clean,
            quantity: 1,
          },
        ];
    onLiveBasketChange(next);
    onBasketTabChange("shopify");
    onSwitchMode("basket");
    void runLiveCompare(next, { preferSingle: livePreferSingle });
  }

  const sortedExact = [...(searchRes?.exact || [])].sort((a, b) => {
    if (sortBy === "unit") {
      return (
        (a.offer.unit_price_paise ?? a.offer.price_paise) -
        (b.offer.unit_price_paise ?? b.offer.price_paise)
      );
    }
    return a.offer.price_paise - b.offer.price_paise;
  });

  // ===================== VIEW 1: FIND A PRODUCT =====================
  if (mode === "search") {
    const chips = config?.demo_queries || [
      "Nutella Hazelnut Spread 350g",
      "Lotus Biscoff Spread 400g",
      "Green Tea 100g",
    ];
    return (
      <div className="hybrid-wrap">
        <section
          className="panel surface hybrid-hero"
          aria-label="Find a product on Shopify Global Catalog"
        >
          <div className="disclosure-chip">
            <ShieldCheck size={14} strokeWidth={1.75} />
            <span>
              Shopify catalog · Real merchant offers · Opens external store
            </span>
          </div>
          <h1>Find a real product across stores.</h1>
          <p className="hero-lead">
            Live read-only search via Shopify Global Catalog MCP (UCP
            2026-08-25). Prices are INR from participating merchants. Checkout
            happens directly on the seller&apos;s website.
          </p>

          <form
            className="shop-search-form"
            onSubmit={(e) => {
              e.preventDefault();
              void runSearch(query);
            }}
          >
            <label className="sr-only" htmlFor="shopify-search-input">
              Search product
            </label>
            <input
              id="shopify-search-input"
              type="text"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Nutella Hazelnut Spread 350g"
              maxLength={120}
            />
            <label className="shop-pin-field">
              <span>PIN</span>
              <input
                type="text"
                aria-label="Destination PIN code"
                value={pin}
                onChange={(e) =>
                  setPin(e.target.value.replace(/[^0-9]/g, "").slice(0, 6))
                }
                maxLength={6}
              />
            </label>
            <button type="submit" className="btn-lime" disabled={searchBusy}>
              <Search size={16} strokeWidth={2} />
              {searchBusy ? "Searching…" : "Search catalog"}
            </button>
          </form>

          <div className="shop-toolbar">
            <div
              className="chip-row"
              role="group"
              aria-label="Verified Indian search examples"
            >
              {chips.map((c) => (
                <button
                  key={c}
                  type="button"
                  className="chip"
                  onClick={() => {
                    setQuery(c);
                    void runSearch(c);
                  }}
                >
                  {c}
                </button>
              ))}
            </div>
            <div className="shop-filters">
              <label className="toggle-inline">
                <input
                  type="checkbox"
                  checked={shipsFromIN}
                  onChange={(e) => setShipsFromIN(e.target.checked)}
                />
                <span>Ships from India (IN)</span>
              </label>
              <label className="toggle-inline">
                <span>Sort</span>
                <select
                  aria-label="Sort offers"
                  value={sortBy}
                  onChange={(e) =>
                    setSortBy(e.target.value as "price" | "unit")
                  }
                >
                  <option value="price">Lowest price</option>
                  <option value="unit">Lowest unit price</option>
                </select>
              </label>
              {searchRes && (
                <button
                  type="button"
                  className="btn-glass btn-compact"
                  disabled={searchBusy}
                  onClick={() =>
                    void runSearch(searchRes.query, { refresh: true })
                  }
                >
                  <RefreshCw size={14} strokeWidth={1.75} />
                  Refresh prices
                </button>
              )}
            </div>
          </div>

          {searchErr && (
            <div className="shop-alert is-error" role="alert">
              <AlertCircle size={16} strokeWidth={1.75} />
              <div>
                <strong>{searchErr}</strong>
                <div className="shop-alert-actions">
                  <button
                    type="button"
                    className="btn-glass btn-compact"
                    onClick={() => void runSearch(query, { refresh: true })}
                  >
                    Retry
                  </button>
                  <button
                    type="button"
                    className="btn-glass btn-compact"
                    onClick={() => {
                      onBasketTabChange("sample");
                      onSwitchMode("basket");
                    }}
                  >
                    Switch to illustrative sample basket
                  </button>
                </div>
              </div>
            </div>
          )}

          {isStale && searchRes && (
            <div className="shop-alert is-warn" role="status">
              <AlertTriangle size={16} strokeWidth={1.75} />
              <span>
                Offers are over 10 minutes old. Click Refresh prices for current
                quotes.
              </span>
            </div>
          )}
        </section>

        {searchRes && (
          <section
            className="panel surface shop-results"
            aria-label="Search results"
          >
            <div className="shop-results-head">
              <div>
                <h2>
                  {searchRes.distinct_exact_sellers} matching INR{" "}
                  {searchRes.distinct_exact_sellers === 1
                    ? "seller"
                    : "sellers"}
                </h2>
                <p className="muted num">
                  {searchRes.query} · PIN {searchRes.postal_code} (
                  {searchRes.country}) · {searchRes.fee_label} · Checked{" "}
                  {fmtTimeIST(searchRes.checked_at)} IST
                  {searchRes.ucp_version
                    ? ` · UCP ${searchRes.ucp_version}`
                    : ""}
                  {searchRes.excluded_currency_count > 0
                    ? ` · ${searchRes.excluded_currency_count} non-INR excluded`
                    : ""}
                </p>
              </div>
            </div>

            {sortedExact.length === 0 ? (
              <div className="shop-empty">
                <p>
                  No exact in-stock INR matches returned for this destination.
                </p>
                <div className="shop-alert-actions">
                  <button
                    type="button"
                    className="btn-glass btn-compact"
                    onClick={() => {
                      onBasketTabChange("sample");
                      onSwitchMode("basket");
                    }}
                  >
                    Open illustrative sample basket
                  </button>
                </div>
              </div>
            ) : (
              <div className="shop-offer-grid">
                {sortedExact.map(({ offer }) => {
                  const prev = prevPrices[offer.offer_id];
                  const delta =
                    prev !== undefined ? offer.price_paise - prev : 0;
                  return (
                    <article key={offer.offer_id} className="shop-offer-card">
                      <div className="shop-offer-top">
                        <ProductThumb src={offer.image_url} alt={offer.title} />
                        <div className="shop-offer-meta">
                          <span className="shop-seller-pill">
                            <Store size={12} strokeWidth={1.8} />
                            {offer.seller_name}
                          </span>
                          <h3>{offer.title}</h3>
                          <p className="muted">
                            {offer.options_text ||
                              `${offer.normalized_amount}${offer.normalized_unit}`}
                            {offer.available
                              ? " · In stock"
                              : " · Out of stock"}
                          </p>
                        </div>
                      </div>

                      <div className="shop-offer-price-row num">
                        <div>
                          <strong className="shop-price">
                            {money(offer.price_paise)}
                          </strong>
                          {delta !== 0 && (
                            <span
                              className={
                                delta > 0
                                  ? "price-delta is-up"
                                  : "price-delta is-down"
                              }
                            >
                              {delta > 0 ? (
                                <ArrowUp size={12} />
                              ) : (
                                <ArrowDown size={12} />
                              )}
                              {money(Math.abs(delta))}
                            </span>
                          )}
                          {offer.unit_price_paise !== null && (
                            <span className="shop-unit">
                              {unitLabel(offer)}
                            </span>
                          )}
                        </div>
                        <span className="shop-ship-note">
                          {offer.shipping_estimate_paise !== null
                            ? `Est. shipping ${money(offer.shipping_estimate_paise)} · confirmed at store`
                            : "Shipping confirmed at store"}
                        </span>
                      </div>

                      <div className="shop-offer-actions">
                        {config?.compare_enabled && (
                          <button
                            type="button"
                            className="btn-glass btn-compact"
                            onClick={() =>
                              addQueryToLiveBasket(searchRes.query)
                            }
                          >
                            <Plus size={14} strokeWidth={1.8} />
                            Add to basket
                          </button>
                        )}
                        {offer.url && (
                          <a
                            className="btn-evergreen-link"
                            href={offer.url}
                            target="_blank"
                            rel="noopener noreferrer"
                          >
                            View at store
                            <ExternalLink size={13} strokeWidth={1.8} />
                          </a>
                        )}
                      </div>
                    </article>
                  );
                })}
              </div>
            )}

            {searchRes.alternatives.length > 0 && (
              <div className="shop-alts-section">
                <button
                  type="button"
                  className="btn-glass btn-compact"
                  aria-expanded={showAlts}
                  onClick={() => setShowAlts((s) => !s)}
                >
                  <ChevronDown size={14} />
                  {showAlts ? "Hide" : "Show"} alternate formulations & pack
                  sizes ({searchRes.alternatives.length})
                </button>
                {showAlts && (
                  <ul className="shop-alt-list">
                    {searchRes.alternatives.map((ev) => (
                      <li key={ev.offer.offer_id}>
                        <div>
                          <strong>{ev.offer.title}</strong>
                          <span className="muted">
                            {" "}
                            · {ev.offer.seller_name} ·{" "}
                            {money(ev.offer.price_paise)}
                          </span>
                          <div className="shop-reasons">
                            {ev.mismatch_reasons.join(" · ")}
                          </div>
                        </div>
                        {ev.offer.url && (
                          <a
                            href={ev.offer.url}
                            target="_blank"
                            rel="noopener noreferrer"
                          >
                            View at store <ExternalLink size={12} />
                          </a>
                        )}
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            )}
          </section>
        )}
      </div>
    );
  }

  // ===================== VIEW 2: COMPARE A BASKET =====================
  const sampleCmp = sampleData?.comparison ?? null;
  const sampleWinner = sampleCmp?.recommended ?? null;
  const sampleSplit = sampleCmp?.split_plan ?? null;
  const sampleSingle = sampleCmp?.single_store_baseline ?? null;
  const liveCanShow = Boolean(config?.compare_enabled);

  return (
    <div className="hybrid-wrap">
      <section
        className="panel surface hybrid-hero"
        aria-label="Compare a basket"
      >
        <div className="hybrid-head-row">
          <div>
            <div className="disclosure-chip">
              <Scale size={14} strokeWidth={1.75} />
              <span>
                {basketTab === "shopify" && liveCanShow
                  ? "Shopify catalog · Items only · shipping confirmed at store"
                  : "Illustrative prices · Fictional stores · No checkout"}
              </span>
            </div>
            <h1>When does one store beat splitting?</h1>
            <p className="hero-lead">
              {basketTab === "shopify" && liveCanShow
                ? "Compares real INR item subtotals across verified Shopify sellers for New Delhi (PIN 110001). Never fabricates basket shipping fees."
                : "Interactive grocery comparison using fixed fictional prices (₹15 delivery per used store). Triple the quantities to watch the winning answer flip."}
            </p>
          </div>
          <div
            className="segmented-tabs"
            role="tablist"
            aria-label="Basket data source"
          >
            {liveCanShow && (
              <button
                type="button"
                role="tab"
                aria-selected={basketTab === "shopify"}
                className={
                  basketTab === "shopify" ? "seg-tab is-active" : "seg-tab"
                }
                onClick={() => onBasketTabChange("shopify")}
              >
                Shopify catalog
              </button>
            )}
            <button
              type="button"
              role="tab"
              aria-selected={basketTab === "sample"}
              className={
                basketTab === "sample" ? "seg-tab is-active" : "seg-tab"
              }
              onClick={() => onBasketTabChange("sample")}
            >
              Illustrative prices
            </button>
          </div>
        </div>
        {!liveCanShow && (
          <p className="muted">
            Live Shopify basket comparison is currently disabled. Showing the
            interactive illustrative grocery example below.
          </p>
        )}
      </section>

      {basketTab === "shopify" && liveCanShow ? (
        <div className="workspace-grid">
          <div className="col-main">
            <section
              className="panel surface"
              aria-label="Live Shopify basket items"
            >
              <div className="shop-results-head">
                <h2>Items to compare (PIN {pin})</h2>
                <div className="shop-alert-actions">
                  <button
                    type="button"
                    className="btn-glass btn-compact"
                    onClick={() => {
                      onLiveBasketChange(DEFAULT_LIVE_PRESET);
                      void runLiveCompare(DEFAULT_LIVE_PRESET, {
                        preferSingle: livePreferSingle,
                      });
                    }}
                  >
                    Try Nutella + Biscoff
                  </button>
                  <button
                    type="button"
                    className="btn-lime btn-compact"
                    disabled={liveCmpBusy || !liveBasket.length}
                    onClick={() =>
                      void runLiveCompare(liveBasket, {
                        preferSingle: livePreferSingle,
                        refresh: true,
                      })
                    }
                  >
                    <RefreshCw size={14} strokeWidth={1.8} />
                    {liveCmpBusy ? "Comparing…" : "Compare live offers"}
                  </button>
                </div>
              </div>

              <div className="basket-add-row">
                <input
                  type="text"
                  aria-label="Add product to live basket"
                  value={newBasketItem}
                  onChange={(e) => setNewBasketItem(e.target.value)}
                  placeholder="Add item (e.g., Green Tea 100g)"
                />
                <button
                  type="button"
                  className="btn-glass btn-compact"
                  onClick={() => {
                    if (newBasketItem.trim().length < 2) return;
                    const next = [
                      ...liveBasket.slice(0, 5),
                      {
                        item_id: `it_${Date.now().toString(36)}`,
                        query: newBasketItem.trim(),
                        quantity: 1,
                      },
                    ];
                    onLiveBasketChange(next);
                    setNewBasketItem("");
                  }}
                >
                  <Plus size={14} /> Add
                </button>
              </div>

              <ul className="sample-item-list">
                {liveBasket.map((it) => (
                  <li key={it.item_id} className="sample-item-row">
                    <div>
                      <strong>{it.query}</strong>
                    </div>
                    <div className="qty-controls num">
                      <button
                        type="button"
                        aria-label={`Decrease quantity for ${it.query}`}
                        onClick={() =>
                          onLiveBasketChange(
                            liveBasket.map((b) =>
                              b.item_id === it.item_id
                                ? {
                                    ...b,
                                    quantity: Math.max(1, b.quantity - 1),
                                  }
                                : b,
                            ),
                          )
                        }
                      >
                        <Minus size={14} />
                      </button>
                      <span>{it.quantity}</span>
                      <button
                        type="button"
                        aria-label={`Increase quantity for ${it.query}`}
                        onClick={() =>
                          onLiveBasketChange(
                            liveBasket.map((b) =>
                              b.item_id === it.item_id
                                ? {
                                    ...b,
                                    quantity: Math.min(50, b.quantity + 1),
                                  }
                                : b,
                            ),
                          )
                        }
                      >
                        <Plus size={14} />
                      </button>
                      <button
                        type="button"
                        aria-label={`Remove ${it.query}`}
                        onClick={() =>
                          onLiveBasketChange(
                            liveBasket.filter((b) => b.item_id !== it.item_id),
                          )
                        }
                      >
                        <Trash2 size={14} />
                      </button>
                    </div>
                  </li>
                ))}
              </ul>

              <label className="toggle-inline">
                <input
                  type="checkbox"
                  checked={livePreferSingle}
                  onChange={(e) => {
                    const checked = e.target.checked;
                    setLivePreferSingle(checked);
                    if (liveCmp)
                      void runLiveCompare(liveBasket, {
                        preferSingle: checked,
                      });
                  }}
                />
                <span>Prefer one seller when full coverage exists</span>
              </label>

              {liveCmpErr && (
                <div className="shop-alert is-error" role="alert">
                  <AlertCircle size={16} />
                  <div>
                    <strong>{liveCmpErr}</strong>
                    <div className="shop-alert-actions">
                      <button
                        type="button"
                        className="btn-glass btn-compact"
                        onClick={() => onBasketTabChange("sample")}
                      >
                        Switch to illustrative sample basket
                      </button>
                    </div>
                  </div>
                </div>
              )}

              {liveCmp?.comparison.recommended && (
                <div className="table-scroll">
                  <table className="price-table">
                    <thead>
                      <tr>
                        <th>Item</th>
                        <th>Seller</th>
                        <th>Qty</th>
                        <th className="num">Item subtotal</th>
                        <th>Store link</th>
                      </tr>
                    </thead>
                    <tbody>
                      {liveCmp.comparison.recommended.lines.map((ln) => (
                        <tr key={ln.item_id}>
                          <td>
                            <strong>{ln.title}</strong>
                            <div className="muted">
                              {ln.shipping_estimate_paise !== null
                                ? `Est. shipping ${money(ln.shipping_estimate_paise)} (item-level)`
                                : "Shipping confirmed at store"}
                            </div>
                          </td>
                          <td>{ln.seller_name}</td>
                          <td className="num">{ln.packs}</td>
                          <td className="num">
                            {money(ln.line_subtotal_paise)}
                          </td>
                          <td>
                            {ln.url && (
                              <a
                                href={ln.url}
                                target="_blank"
                                rel="noopener noreferrer"
                                className="inline-link"
                              >
                                View at store <ExternalLink size={12} />
                              </a>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </section>
          </div>

          <div className="col-rail">
            <section
              className="panel summary-card"
              aria-label="Live basket comparison summary"
            >
              <span className="summary-kicker">
                Items only · shipping confirmed at store
              </span>
              {liveCmp?.comparison.recommended ? (
                <>
                  <div className="sum-total num">
                    {money(liveCmp.comparison.recommended.items_subtotal_paise)}
                  </div>
                  <p className="sum-sub">{liveCmp.comparison.coverage_note}</p>
                  <p className="sum-explain">
                    {liveCmp.comparison.explanation}
                  </p>
                  {liveCmp.comparison.savings_paise !== null && (
                    <div className="sum-metric-box num">
                      <span>Item-only difference</span>
                      <strong>{money(liveCmp.comparison.savings_paise)}</strong>
                      <small>{liveCmp.comparison.savings_basis}</small>
                    </div>
                  )}
                  <p className="sum-footnote">
                    No checkout in SWARM for live listings — follow each store
                    link to verify final shipping and purchase directly.
                  </p>
                </>
              ) : (
                <p className="sum-sub">
                  Click <strong>Compare live offers</strong> to query Shopify
                  Global Catalog MCP across verified Indian INR merchants.
                </p>
              )}
            </section>
          </div>
        </div>
      ) : (
        /* ================= ILLUSTRATIVE SAMPLE GROCERY ================= */
        <div className="workspace-grid">
          <div className="col-main">
            <section
              className="panel surface"
              aria-label="Illustrative grocery comparison table"
            >
              <div className="shop-results-head">
                <div>
                  <h2>Orchard Lane vs Meadow Basket</h2>
                  <p className="muted">
                    Delivery fee: ₹15 once per used store · Fictional prices ·
                    No checkout
                  </p>
                </div>
                <div className="shop-alert-actions">
                  <button
                    type="button"
                    className="btn-lime btn-compact"
                    disabled={sampleBusy}
                    onClick={() => {
                      const next = { milk: 3, bread: 3, chips: 3, cola: 3 };
                      setSampleQty(next);
                      void solveSample(next, sampleLocks, samplePreferSingle);
                    }}
                  >
                    Triple quantities (3×)
                  </button>
                  <button
                    type="button"
                    className="btn-glass btn-compact"
                    disabled={sampleBusy}
                    onClick={() => {
                      setSampleQty(DEFAULT_SAMPLE_QTY);
                      setSampleLocks({});
                      setSamplePreferSingle(false);
                      void solveSample(DEFAULT_SAMPLE_QTY, {}, false);
                    }}
                  >
                    <RotateCcw size={14} strokeWidth={1.75} />
                    Reset (1×)
                  </button>
                </div>
              </div>

              <label className="toggle-inline">
                <input
                  type="checkbox"
                  checked={samplePreferSingle}
                  onChange={(e) => {
                    const checked = e.target.checked;
                    setSamplePreferSingle(checked);
                    void solveSample(sampleQty, sampleLocks, checked);
                  }}
                />
                <span>Prefer one store (Meadow Basket or Orchard Lane)</span>
              </label>

              {sampleErr && (
                <div className="shop-alert is-error" role="alert">
                  <AlertCircle size={16} />
                  <span>{sampleErr}</span>
                </div>
              )}

              <div className="table-scroll">
                <table className="price-table">
                  <thead>
                    <tr>
                      <th>Item</th>
                      <th className="num">Orchard Lane</th>
                      <th className="num">Meadow Basket</th>
                      <th>Quantity</th>
                      <th>Lock store</th>
                      <th>Picked</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(sampleData?.catalog || []).map((item) => {
                      const qty = sampleQty[item.item_id] ?? 1;
                      const chosen = sampleWinner?.lines.find(
                        (l) => l.item_id === item.item_id,
                      );
                      const isChanged = Boolean(changedRows[item.item_id]);
                      return (
                        <tr
                          key={item.item_id}
                          className={isChanged ? "is-row-changed" : undefined}
                        >
                          <td>
                            <strong>{item.name}</strong>
                            <div className="muted">{item.pack_label}</div>
                          </td>
                          <td className="num">
                            {money(item.prices.orchard_lane)}
                          </td>
                          <td className="num">
                            {money(item.prices.meadow_basket)}
                          </td>
                          <td>
                            <div className="qty-controls num">
                              <button
                                type="button"
                                aria-label={`Decrease ${item.name} quantity`}
                                onClick={() => {
                                  const next = {
                                    ...sampleQty,
                                    [item.item_id]: Math.max(0, qty - 1),
                                  };
                                  setSampleQty(next);
                                  void solveSample(
                                    next,
                                    sampleLocks,
                                    samplePreferSingle,
                                  );
                                }}
                              >
                                <Minus size={13} />
                              </button>
                              <span>{qty}</span>
                              <button
                                type="button"
                                aria-label={`Increase ${item.name} quantity`}
                                onClick={() => {
                                  const next = {
                                    ...sampleQty,
                                    [item.item_id]: Math.min(50, qty + 1),
                                  };
                                  setSampleQty(next);
                                  void solveSample(
                                    next,
                                    sampleLocks,
                                    samplePreferSingle,
                                  );
                                }}
                              >
                                <Plus size={13} />
                              </button>
                            </div>
                          </td>
                          <td>
                            <label className="lock-select">
                              <Lock size={12} aria-hidden="true" />
                              <select
                                aria-label={`Lock store for ${item.name}`}
                                value={sampleLocks[item.item_id] || ""}
                                onChange={(e) => {
                                  const next = {
                                    ...sampleLocks,
                                    [item.item_id]: e.target.value,
                                  };
                                  setSampleLocks(next);
                                  void solveSample(
                                    sampleQty,
                                    next,
                                    samplePreferSingle,
                                  );
                                }}
                              >
                                <option value="">Auto</option>
                                <option value="orchard_lane">
                                  Orchard Lane
                                </option>
                                <option value="meadow_basket">
                                  Meadow Basket
                                </option>
                              </select>
                            </label>
                          </td>
                          <td>
                            {chosen ? (
                              <span className="picked-pill">
                                <Check size={12} /> {chosen.seller_name}
                              </span>
                            ) : (
                              <span className="muted">—</span>
                            )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </section>
          </div>

          <div className="col-rail">
            <section
              className="panel summary-card"
              aria-label="Illustrative grocery summary"
            >
              <span className="summary-kicker">
                {sampleCmp?.winning_mode === "single_store"
                  ? "One store wins"
                  : sampleCmp?.winning_mode === "split"
                    ? "Split basket wins"
                    : "Illustrative summary"}
              </span>
              {sampleWinner ? (
                <>
                  <div className="sum-total num">
                    {money(sampleWinner.total_paise)}
                  </div>
                  <p className="sum-sub num">
                    Items {money(sampleWinner.items_subtotal_paise)} + Delivery{" "}
                    {money(sampleWinner.delivery_total_paise || 0)} (
                    {sampleWinner.seller_count}{" "}
                    {sampleWinner.seller_count === 1 ? "store" : "stores"})
                  </p>
                  <div className="sample-compare-boxes num">
                    {sampleSingle && (
                      <div className="sum-metric-box">
                        <span>Best single store</span>
                        <strong>{money(sampleSingle.total_paise)}</strong>
                        <small>{sampleSingle.sellers[0].seller_name}</small>
                      </div>
                    )}
                    {sampleSplit && (
                      <div className="sum-metric-box">
                        <span>Best split</span>
                        <strong>{money(sampleSplit.total_paise)}</strong>
                        <small>{sampleSplit.seller_count} stores</small>
                      </div>
                    )}
                  </div>
                  <p className="sum-explain">{sampleCmp?.explanation}</p>
                  <p className="sum-footnote">
                    Illustrative prices · Fictional stores · No checkout.
                  </p>
                </>
              ) : (
                <p className="sum-sub">
                  Add at least one item quantity to compute a comparison.
                </p>
              )}
            </section>
          </div>
        </div>
      )}
    </div>
  );
}
