"use client";
import { useEffect, useRef, useState } from "react";
import {
  AlertCircle,
  AlertTriangle,
  Check,
  Clock3,
  Copy,
  Link2,
  Lock,
  MapPin,
  Plus,
  RefreshCw,
  ShieldCheck,
  Store,
  Trash2,
  Unlink,
  Unlock,
} from "lucide-react";
import { money, signedMoney } from "./diff";

export type LiveProviderId = "instamart" | "zepto";

export type LiveConfig = {
  enabled: boolean;
  read_only: boolean;
  docs_verified_date: string;
  providers: Record<
    LiveProviderId,
    {
      enabled: boolean;
      endpoint: string;
      callback_url: string;
      callback_warnings: string[];
      capability_status: string;
    }
  >;
};

type ConnectionInfo = {
  provider: LiveProviderId;
  enabled: boolean;
  status: string;
  version: number;
  meta: Record<string, unknown>;
  updated: number | null;
};

type MaskedDest = {
  provider: LiveProviderId;
  address_id: string;
  masked_label: string;
  locality: string;
  city: string;
  pin_code: string;
  geo_fingerprint: string;
};

type ListItem = {
  item_id: string;
  name: string;
  query: string;
  brand: string;
  acceptable_brands: string[];
  allow_brand_substitution: boolean;
  variant: string;
  allow_variant_substitution: boolean;
  dietary: string[];
  required_amount: number | null;
  unit: "g" | "kg" | "ml" | "L" | "count";
  required_packs: number | null;
  require_sealed_pack: boolean;
  require_individual_servings: boolean;
  locked_offer_id: string | null;
  notes: string;
};

type NormalizedOffer = {
  provider: LiveProviderId;
  offer_id: string;
  product_id: string;
  variant_id: string;
  spin_id: string;
  sku_id: string;
  title: string;
  brand: string;
  variant: string;
  pack_count: number;
  unit_size: number;
  unit: string;
  normalized_amount: number;
  normalized_unit: "g" | "ml" | "count";
  selling_price_paise: number;
  mrp_paise: number | null;
  in_stock: boolean;
  stock_qty: number | null;
  max_order_qty: number | null;
  eta_min_minutes: number | null;
  eta_max_minutes: number | null;
  source_bucket: "primary" | "similar";
  unknown_fields: string[];
};

type EvaluatedOffer = {
  offer: NormalizedOffer;
  match_tier: "exact" | "equivalent_pack" | "substitution" | "ineligible";
  packs_needed: number | null;
  line_total_paise: number | null;
  effective_unit_price_paise: number | null;
  excess_amount: number;
  feasible: boolean;
  unverified_constraints: string[];
  mismatch_reasons: string[];
};

type StoreBreakdown = {
  provider: LiveProviderId;
  items_subtotal_paise: number;
  fees_known: boolean;
  delivery_fee_paise: number;
  handling_fee_paise: number;
  small_basket_fee_paise: number;
  packaging_fee_paise: number;
  surge_fee_paise: number;
  extra_tax_paise: number;
  verified_discount_paise: number;
  total_fees_paise: number | null;
  delivered_total_paise: number | null;
  meets_min_basket: boolean;
  unknown_charges: string[];
};

type BasketLine = {
  item_id: string;
  item_name: string;
  provider: LiveProviderId;
  offer_id: string;
  title: string;
  brand: string;
  pack_label: string;
  packs: number;
  unit_price_paise: number;
  line_total_paise: number;
  match_tier: string;
  warnings: string[];
};

type BasketScenario = {
  scenario_id: "instamart_only" | "zepto_only" | "combined";
  label: string;
  status: string;
  providers_used: LiveProviderId[];
  lines: BasketLine[];
  missing_item_ids: string[];
  items_subtotal_paise: number;
  total_fees_paise: number | null;
  delivered_total_paise: number | null;
  pricing_basis: "delivered_complete" | "items_only_fees_unknown";
  store_breakdowns: StoreBreakdown[];
  latest_eta_minutes: number | null;
  eta_verified: boolean;
  budget_status: string;
  unknowns: string[];
};

type OptimizationResult = {
  recommended_scenario_id: "instamart_only" | "zepto_only" | "combined" | null;
  pricing_basis:
    "delivered_complete" | "items_only_fees_unknown" | "incomplete";
  coverage_note: string;
  savings_paise: number | null;
  savings_baseline_label: string | null;
  items_subtotal_difference_paise: number | null;
  search_completeness: string;
  explanation: string;
  scenarios: Record<string, BasketScenario>;
  item_comparisons: Record<string, EvaluatedOffer[]>;
  destination_check: {
    status: string;
    can_combine: boolean;
    reason: string;
    masked_summary: string;
  };
  checked_at: string;
};

type ReplanDiff = {
  prev_rev: number;
  new_rev: number;
  prev_basis: string;
  new_basis: string;
  prev_amount_paise: number | null;
  new_amount_paise: number | null;
  delta_paise: number | null;
  changed_items: string[];
  reason: string;
};

type CompareSession = {
  id: string;
  rev: number;
  items: ListItem[];
  prefer_one_store: boolean;
  budget_paise: number | null;
  deadline_minutes: number | null;
  selected_destinations: Partial<Record<LiveProviderId, MaskedDest>>;
  user_confirmed_same_destination: boolean;
  provider_statuses: Record<
    string,
    { provider: string; status: string; message: string }
  >;
  result: OptimizationResult | null;
  diff: ReplanDiff | null;
  last_checked_at: string | null;
};

const PROVIDER_LABEL: Record<LiveProviderId, string> = {
  instamart: "Swiggy Instamart",
  zepto: "Zepto",
};

async function liveApi(
  path: string,
  method: "GET" | "POST" | "DELETE" = "GET",
  payload?: object,
) {
  const res = await fetch("/api/compare/" + path, {
    method,
    headers: payload ? { "Content-Type": "application/json" } : undefined,
    body: payload ? JSON.stringify(payload) : undefined,
  });
  const body = await res.json().catch(() => null);
  if (!res.ok) {
    throw Error(
      typeof body?.detail === "string"
        ? body.detail
        : `Request failed (HTTP ${res.status}).`,
    );
  }
  return body;
}

function emptyItem(idx: number): ListItem {
  return {
    item_id: `item_${Date.now()}_${idx}`,
    name: "",
    query: "",
    brand: "",
    acceptable_brands: [],
    allow_brand_substitution: false,
    variant: "",
    allow_variant_substitution: false,
    dietary: [],
    required_amount: 1,
    unit: "kg",
    required_packs: null,
    require_sealed_pack: false,
    require_individual_servings: false,
    locked_offer_id: null,
    notes: "",
  };
}

function selectFeaturedOffers(
  evals: EvaluatedOffer[],
  pinnedIds: Set<string>,
  limit = 6,
): { featured: EvaluatedOffer[]; rest: EvaluatedOffer[] } {
  if (evals.length <= limit) return { featured: evals, rest: [] };
  const chosenIds = new Set<string>();
  const featured: EvaluatedOffer[] = [];
  const add = (ev: EvaluatedOffer) => {
    if (chosenIds.has(ev.offer.offer_id)) return;
    chosenIds.add(ev.offer.offer_id);
    featured.push(ev);
  };
  for (const ev of evals) {
    if (pinnedIds.has(ev.offer.offer_id)) add(ev);
  }
  // Balance top offers across both connected stores so side-by-side comparison stays visible.
  const perStoreCap = Math.max(2, Math.floor(limit / 2));
  const counts: Record<string, number> = {};
  for (const ev of evals) {
    const p = ev.offer.provider;
    if ((counts[p] || 0) < perStoreCap && featured.length < limit) {
      add(ev);
      counts[p] = (counts[p] || 0) + 1;
    }
  }
  for (const ev of evals) {
    if (featured.length >= limit) break;
    add(ev);
  }
  const rest = evals.filter((ev) => !chosenIds.has(ev.offer.offer_id));
  return { featured, rest };
}

export default function LiveCompare({
  config,
  sandboxSessionId,
  oauthReturn,
  onOAuthHandled,
}: {
  config: LiveConfig;
  sandboxSessionId?: string;
  oauthReturn?: { provider: LiveProviderId; txId: string } | null;
  onOAuthHandled?: () => void;
}) {
  const [conns, setConns] = useState<Record<LiveProviderId, ConnectionInfo>>(
    {} as Record<LiveProviderId, ConnectionInfo>,
  );
  const [session, setSession] = useState<CompareSession | null>(null);
  const [draftItems, setDraftItems] = useState<ListItem[]>([
    {
      ...emptyItem(1),
      item_id: "item_1",
      name: "Basmati Rice",
      query: "basmati rice",
      required_amount: 1,
      unit: "kg",
    },
  ]);
  const [preferOne, setPreferOne] = useState(false);
  const [budgetRs, setBudgetRs] = useState("");
  const [deadlineMin, setDeadlineMin] = useState("");
  const [destOptions, setDestOptions] = useState<
    Partial<Record<LiveProviderId, MaskedDest[]>>
  >({});
  const [selectedDests, setSelectedDests] = useState<
    Partial<Record<LiveProviderId, MaskedDest>>
  >({});
  const [confirmSameDest, setConfirmSameDest] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [info, setInfo] = useState("");
  const [clarifications, setClarifications] = useState<string[]>([]);
  const [copied, setCopied] = useState(false);
  const [expandedItems, setExpandedItems] = useState<Record<string, boolean>>(
    {},
  );
  const [announcement, setAnnouncement] = useState("");
  const initRef = useRef(false);

  async function refreshConnections() {
    const res = await liveApi("connections");
    setConns(res.connections);
  }

  function hydrateSession(doc: CompareSession) {
    setSession(doc);
    if (doc.items.length) setDraftItems(doc.items);
    setPreferOne(doc.prefer_one_store);
    setBudgetRs(doc.budget_paise ? String(doc.budget_paise / 100) : "");
    setDeadlineMin(doc.deadline_minutes ? String(doc.deadline_minutes) : "");
    setSelectedDests(doc.selected_destinations || {});
    setConfirmSameDest(!!doc.user_confirmed_same_destination);
  }

  useEffect(() => {
    if (initRef.current) return;
    initRef.current = true;
    void (async () => {
      setBusy(true);
      try {
        await refreshConnections();
        const savedId = localStorage.getItem("swarm_live_cmp_id");
        if (savedId) {
          try {
            const loaded = (await liveApi(
              `sessions/${savedId}`,
            )) as CompareSession;
            hydrateSession(loaded);
            return;
          } catch {}
        }
        const created = (await liveApi(
          "sessions",
          "POST",
          {},
        )) as CompareSession;
        localStorage.setItem("swarm_live_cmp_id", created.id);
        hydrateSession(created);
      } catch (e) {
        setErr(e instanceof Error ? e.message : String(e));
      } finally {
        setBusy(false);
      }
    })();
  }, []);

  // Same-origin OAuth completion (revalidating SameSite=Strict cookie).
  useEffect(() => {
    if (!oauthReturn) return;
    void (async () => {
      setBusy(true);
      setErr("");
      try {
        await liveApi(`oauth/${oauthReturn.provider}/complete`, "POST", {
          tx_id: oauthReturn.txId,
        });
        await refreshConnections();
        setInfo(
          `${PROVIDER_LABEL[oauthReturn.provider]} connected in read-only mode.`,
        );
        setAnnouncement(
          `${PROVIDER_LABEL[oauthReturn.provider]} account connected.`,
        );
      } catch (e) {
        setErr(e instanceof Error ? e.message : String(e));
      } finally {
        onOAuthHandled?.();
        setBusy(false);
      }
    })();
  }, [oauthReturn]);

  async function startConnect(provider: LiveProviderId) {
    setBusy(true);
    setErr("");
    try {
      const res = await liveApi(`oauth/${provider}/start`, "POST", {});
      window.location.assign(res.authorize_url);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
      setBusy(false);
    }
  }

  async function disconnect(provider: LiveProviderId) {
    setBusy(true);
    setErr("");
    try {
      await liveApi(`connections/${provider}`, "DELETE");
      await refreshConnections();
      if (session) {
        const latest = (await liveApi(
          `sessions/${session.id}`,
        )) as CompareSession;
        hydrateSession(latest);
      }
      setInfo(
        `${PROVIDER_LABEL[provider]} disconnected and cached quotes cleared.`,
      );
      setAnnouncement(`${PROVIDER_LABEL[provider]} disconnected.`);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  async function loadDestinations(provider: LiveProviderId) {
    setBusy(true);
    setErr("");
    try {
      const res = await liveApi(`destinations/${provider}`);
      setDestOptions((prev) => ({ ...prev, [provider]: res.destinations }));
      if (!res.destinations.length) {
        setInfo(
          `No saved destinations returned by ${PROVIDER_LABEL[provider]}.`,
        );
      }
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  async function saveDestinations(
    nextDests: Partial<Record<LiveProviderId, MaskedDest>>,
    confirmed: boolean,
  ) {
    if (!session) return;
    setBusy(true);
    setErr("");
    try {
      const updated = (await liveApi(
        `sessions/${session.id}/destination`,
        "POST",
        {
          rev: session.rev,
          destinations: nextDests,
          user_confirmed_same: confirmed,
        },
      )) as CompareSession;
      hydrateSession(updated);
      setInfo("Delivery destination updated. Select Refresh to fetch prices.");
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  async function saveList(
    itemsOverride?: ListItem[],
    prefs?: { prefer?: boolean; budget?: string; deadline?: string },
  ) {
    if (!session) return null;
    const validItems = (itemsOverride ?? draftItems).filter(
      (it) => it.name.trim().length > 0,
    );
    const bVal = Number(prefs?.budget ?? budgetRs);
    const dVal = Number(prefs?.deadline ?? deadlineMin);
    const updated = (await liveApi(`sessions/${session.id}/items`, "POST", {
      rev: session.rev,
      items: validItems,
      prefer_one_store: prefs?.prefer ?? preferOne,
      budget_paise: bVal > 0 ? Math.round(bVal * 100) : null,
      deadline_minutes: dVal >= 5 ? Math.round(dVal) : null,
    })) as CompareSession;
    hydrateSession(updated);
    return updated;
  }

  async function handleSaveAndRecompute() {
    setBusy(true);
    setErr("");
    try {
      const updated = await saveList();
      if (updated?.diff) {
        setAnnouncement(`Basket updated: ${updated.diff.reason}`);
      }
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  async function handleRefreshPrices() {
    if (!session) return;
    setBusy(true);
    setErr("");
    setInfo("");
    try {
      const saved = await saveList();
      if (!saved) return;
      const refreshed = (await liveApi(`sessions/${saved.id}/refresh`, "POST", {
        rev: saved.rev,
      })) as CompareSession;
      hydrateSession(refreshed);
      if (refreshed.result) {
        setAnnouncement(`Prices refreshed: ${refreshed.result.explanation}`);
      }
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  async function toggleLock(itemId: string, offerId: string) {
    const nextItems = draftItems.map((it) =>
      it.item_id === itemId
        ? {
            ...it,
            locked_offer_id: it.locked_offer_id === offerId ? null : offerId,
          }
        : it,
    );
    setDraftItems(nextItems);
    setBusy(true);
    setErr("");
    try {
      const updated = await saveList(nextItems);
      if (updated?.diff) setAnnouncement(updated.diff.reason);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  async function importEventBrief() {
    if (!sandboxSessionId) return;
    setBusy(true);
    setErr("");
    try {
      const res = await liveApi("sessions/import-brief", "POST", {
        sandbox_session_id: sandboxSessionId,
      });
      setDraftItems(res.draft_items);
      if (res.budget_paise) setBudgetRs(String(res.budget_paise / 100));
      setClarifications(res.clarifications_required || []);
      setInfo(
        "Event brief imported as an editable retail draft. Specify serving sizes and exact products before refreshing.",
      );
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  function copyShoppingList(scenario: BasketScenario) {
    const grouped: Record<string, BasketLine[]> = {};
    for (const ln of scenario.lines) {
      (grouped[ln.provider] ||= []).push(ln);
    }
    const text = Object.entries(grouped)
      .map(([prov, lines]) => {
        const header = `${PROVIDER_LABEL[prov as LiveProviderId] || prov}:`;
        const rows = lines.map(
          (l) =>
            `- ${l.packs} × ${l.title} (${l.pack_label}) — ${money(l.line_total_paise)}`,
        );
        return [header, ...rows].join("\n");
      })
      .join("\n\n");
    void navigator.clipboard?.writeText(text);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  }

  const res = session?.result ?? null;
  const recScenario =
    res && res.recommended_scenario_id
      ? res.scenarios[res.recommended_scenario_id]
      : null;

  return (
    <div className="workspace-grid live-compare-grid">
      <div className="sr-only" aria-live="polite" aria-atomic="true">
        {announcement}
      </div>

      <div className="col-main">
        {/* Header: Read-only policy, connected accounts, destination, Refresh */}
        <section
          className="panel surface order-composer"
          aria-label="Live price comparison header"
        >
          <div className="panel-head">
            <div>
              <div className="disclosure-chip">
                <ShieldCheck size={14} strokeWidth={1.75} />
                <span>
                  Read-only live price compare · No cart writes, orders or
                  payments
                </span>
              </div>
              <h1 className="live-h1">Compare live prices</h1>
              <p className="sub">
                Connect your own accounts, verify a matching delivery
                destination, and compare equivalent packs without touching any
                real cart.
              </p>
            </div>
            <button
              type="button"
              className="btn-lime"
              disabled={busy || !draftItems.some((i) => i.name.trim())}
              onClick={() => void handleRefreshPrices()}
            >
              <RefreshCw size={15} strokeWidth={1.75} />
              Refresh prices
            </button>
          </div>

          <div className="provider-cards">
            {(["instamart", "zepto"] as LiveProviderId[]).map((pid) => {
              const cfg = config.providers[pid];
              const conn = conns[pid];
              const connected = conn?.status === "connected";
              const st = session?.provider_statuses?.[pid];
              return (
                <div className="provider-card" key={pid}>
                  <div className="provider-card-top">
                    <div>
                      <strong>{PROVIDER_LABEL[pid]}</strong>
                      <span
                        className={
                          connected
                            ? "badge badge-teal"
                            : cfg.enabled
                              ? "badge badge-soft"
                              : "badge badge-warn"
                        }
                      >
                        {connected
                          ? "Connected · Read-only"
                          : cfg.enabled
                            ? "Not connected"
                            : "Disabled"}
                      </span>
                    </div>
                    <div className="provider-actions">
                      {cfg.enabled && (
                        <button
                          type="button"
                          className={
                            connected
                              ? "btn-glass btn-compact"
                              : "btn-lime btn-compact"
                          }
                          disabled={busy}
                          onClick={() => void startConnect(pid)}
                        >
                          <Link2 size={14} strokeWidth={1.75} />
                          {connected ? "Reconnect" : "Connect"}
                        </button>
                      )}
                      {connected && (
                        <button
                          type="button"
                          className="btn-glass btn-compact"
                          disabled={busy}
                          onClick={() => void disconnect(pid)}
                        >
                          <Unlink size={14} strokeWidth={1.75} />
                          Disconnect
                        </button>
                      )}
                    </div>
                  </div>
                  {st && st.status !== "ok" && st.message && (
                    <p className="provider-note">{st.message}</p>
                  )}
                  {cfg.capability_status ===
                    "requires_authorized_discovery" && (
                    <p className="provider-note">
                      Schema status: awaiting authorized tools/list verification
                      for Zepto.
                    </p>
                  )}
                  {cfg.callback_warnings.length > 0 && (
                    <p className="provider-warn">{cfg.callback_warnings[0]}</p>
                  )}
                  {connected && (
                    <div className="dest-picker">
                      <button
                        type="button"
                        className="link-btn"
                        disabled={busy}
                        onClick={() => void loadDestinations(pid)}
                      >
                        <MapPin size={13} strokeWidth={1.75} />
                        Load masked addresses
                      </button>
                      {(destOptions[pid]?.length ?? 0) > 0 && (
                        <select
                          aria-label={`${PROVIDER_LABEL[pid]} destination`}
                          value={selectedDests[pid]?.address_id || ""}
                          onChange={(e) => {
                            const found = destOptions[pid]?.find(
                              (d) => d.address_id === e.target.value,
                            );
                            const next = { ...selectedDests };
                            if (found) next[pid] = found;
                            else delete next[pid];
                            setSelectedDests(next);
                            void saveDestinations(next, confirmSameDest);
                          }}
                        >
                          <option value="">Select masked destination…</option>
                          {destOptions[pid]?.map((d) => (
                            <option key={d.address_id} value={d.address_id}>
                              {d.masked_label}
                            </option>
                          ))}
                        </select>
                      )}
                      {selectedDests[pid] && (
                        <span className="masked-dest-chip">
                          <MapPin size={12} strokeWidth={1.75} />
                          {selectedDests[pid]?.masked_label}
                        </span>
                      )}
                    </div>
                  )}
                </div>
              );
            })}
          </div>

          {selectedDests.instamart && selectedDests.zepto && (
            <label className="confirm-dest-row">
              <input
                type="checkbox"
                checked={confirmSameDest}
                onChange={(e) => {
                  setConfirmSameDest(e.target.checked);
                  void saveDestinations(selectedDests, e.target.checked);
                }}
              />
              <span>
                Confirm both masked destinations deliver to the exact same
                physical address (a matching PIN code alone is insufficient).
              </span>
            </label>
          )}

          {session?.last_checked_at && (
            <p className="composer-footnote num">
              <Clock3 size={13} strokeWidth={1.75} /> Last checked:{" "}
              {session.last_checked_at}
            </p>
          )}
        </section>

        {err && (
          <section className="notice-banner is-error order-alerts" role="alert">
            <AlertCircle size={18} strokeWidth={1.75} />
            <strong>{err}</strong>
          </section>
        )}

        {info && (
          <section
            className="status-banner glass order-alerts"
            role="status"
            aria-live="polite"
          >
            <Check size={16} strokeWidth={1.75} />
            <span>{info}</span>
          </section>
        )}

        {clarifications.length > 0 && (
          <section className="notice-inline is-warn order-alerts" role="status">
            <AlertTriangle size={16} strokeWidth={1.75} />
            <span>{clarifications.join(" ")}</span>
          </section>
        )}

        {/* Shopping List Editor */}
        <section
          className="panel surface order-cart"
          aria-label="Live comparison shopping list"
        >
          <div className="panel-head">
            <div>
              <h2>Shopping list</h2>
              <p className="sub">
                Works even with all AI providers disabled. Set exact pack sizes,
                weights or volumes.
              </p>
            </div>
            <div className="head-badges">
              {sandboxSessionId && (
                <button
                  type="button"
                  className="btn-glass btn-compact"
                  disabled={busy}
                  onClick={() => void importEventBrief()}
                >
                  Import event brief
                </button>
              )}
              <button
                type="button"
                className="btn-glass btn-compact"
                onClick={() =>
                  setDraftItems((cur) => [...cur, emptyItem(cur.length + 1)])
                }
              >
                <Plus size={15} strokeWidth={1.75} />
                Add item
              </button>
            </div>
          </div>

          <div className="live-items-stack">
            {draftItems.map((it, idx) => (
              <div className="live-item-editor" key={it.item_id}>
                <div className="live-item-row">
                  <input
                    aria-label={`Product name ${idx + 1}`}
                    placeholder="Product (e.g. Basmati Rice, Amul Taaza Milk)"
                    value={it.name}
                    onChange={(e) =>
                      setDraftItems((cur) =>
                        cur.map((x) =>
                          x.item_id === it.item_id
                            ? {
                                ...x,
                                name: e.target.value,
                                query: e.target.value,
                              }
                            : x,
                        ),
                      )
                    }
                  />
                  <input
                    aria-label={`Brand ${idx + 1}`}
                    placeholder="Brand (optional)"
                    value={it.brand}
                    onChange={(e) =>
                      setDraftItems((cur) =>
                        cur.map((x) =>
                          x.item_id === it.item_id
                            ? { ...x, brand: e.target.value }
                            : x,
                        ),
                      )
                    }
                  />
                  <input
                    aria-label={`Variant or dietary ${idx + 1}`}
                    placeholder="Variant (e.g. sugar-free)"
                    value={it.variant}
                    onChange={(e) =>
                      setDraftItems((cur) =>
                        cur.map((x) =>
                          x.item_id === it.item_id
                            ? { ...x, variant: e.target.value }
                            : x,
                        ),
                      )
                    }
                  />
                </div>
                <div className="live-item-controls num">
                  <input
                    type="number"
                    min="0.1"
                    step="any"
                    aria-label={`Amount ${idx + 1}`}
                    value={it.required_amount ?? it.required_packs ?? ""}
                    onChange={(e) =>
                      setDraftItems((cur) =>
                        cur.map((x) =>
                          x.item_id === it.item_id
                            ? {
                                ...x,
                                required_amount: e.target.value
                                  ? Number(e.target.value)
                                  : null,
                                required_packs: null,
                              }
                            : x,
                        ),
                      )
                    }
                  />
                  <select
                    aria-label={`Unit ${idx + 1}`}
                    value={it.unit}
                    onChange={(e) =>
                      setDraftItems((cur) =>
                        cur.map((x) =>
                          x.item_id === it.item_id
                            ? { ...x, unit: e.target.value as ListItem["unit"] }
                            : x,
                        ),
                      )
                    }
                  >
                    <option value="g">g</option>
                    <option value="kg">kg</option>
                    <option value="ml">ml</option>
                    <option value="L">L</option>
                    <option value="count">pack / count</option>
                  </select>
                  <label className="mini-check">
                    <input
                      type="checkbox"
                      checked={it.require_sealed_pack}
                      onChange={(e) =>
                        setDraftItems((cur) =>
                          cur.map((x) =>
                            x.item_id === it.item_id
                              ? { ...x, require_sealed_pack: e.target.checked }
                              : x,
                          ),
                        )
                      }
                    />
                    <span>Sealed pack</span>
                  </label>
                  {it.locked_offer_id && (
                    <button
                      type="button"
                      className="badge badge-lime"
                      onClick={() =>
                        void toggleLock(it.item_id, it.locked_offer_id!)
                      }
                    >
                      <Lock size={12} strokeWidth={1.75} />
                      Locked · Clear
                    </button>
                  )}
                  <button
                    type="button"
                    className="icon-btn"
                    aria-label={`Remove item ${idx + 1}`}
                    disabled={draftItems.length <= 1}
                    onClick={() =>
                      setDraftItems((cur) =>
                        cur.filter((x) => x.item_id !== it.item_id),
                      )
                    }
                  >
                    <Trash2 size={15} strokeWidth={1.75} />
                  </button>
                </div>
              </div>
            ))}
          </div>

          <div className="live-prefs-bar num">
            <label className="mini-check">
              <input
                type="checkbox"
                checked={preferOne}
                onChange={(e) => setPreferOne(e.target.checked)}
              />
              <span>Prefer one store</span>
            </label>
            <label className="pref-num">
              <span>Budget ₹</span>
              <input
                type="number"
                min="1"
                placeholder="Optional"
                value={budgetRs}
                onChange={(e) => setBudgetRs(e.target.value)}
              />
            </label>
            <label className="pref-num">
              <span>Deadline (min)</span>
              <input
                type="number"
                min="5"
                placeholder="Optional"
                value={deadlineMin}
                onChange={(e) => setDeadlineMin(e.target.value)}
              />
            </label>
            <button
              type="button"
              className="btn-glass btn-compact"
              disabled={busy}
              onClick={() => void handleSaveAndRecompute()}
            >
              Update constraints
            </button>
          </div>
        </section>

        {/* Replan diff banner */}
        {session?.diff && (
          <section className="what-changed order-alerts" role="status">
            <div className="wc-head">
              <strong>
                Updated basket (Rev {session.diff.prev_rev} →{" "}
                {session.diff.new_rev})
              </strong>
              {session.diff.delta_paise !== null && (
                <span className="badge badge-lime num">
                  {signedMoney(session.diff.delta_paise)}
                </span>
              )}
            </div>
            <p className="wc-explain">{session.diff.reason}</p>
          </section>
        )}

        {/* Side-by-side Offer Comparison per Item */}
        {res && (
          <section
            className="panel surface order-comparison"
            aria-label="Side-by-side offer comparison"
          >
            <div className="panel-head">
              <div>
                <h2>Side-by-side offers</h2>
                <p className="sub">
                  Exact matches first, equivalent packs second, substitutions
                  labeled separately. Lock any pack to pin it.
                </p>
              </div>
              <Store size={18} strokeWidth={1.75} className="muted-ic" />
            </div>

            {draftItems.map((it) => {
              const evals = res.item_comparisons[it.item_id] || [];
              const pinnedIds = new Set<string>();
              if (it.locked_offer_id) pinnedIds.add(it.locked_offer_id);
              for (const ln of recScenario?.lines || []) {
                if (ln.item_id === it.item_id) pinnedIds.add(ln.offer_id);
              }
              const { featured, rest } = selectFeaturedOffers(evals, pinnedIds);
              const renderOfferCard = (ev: EvaluatedOffer) => {
                const o = ev.offer;
                const locked = it.locked_offer_id === o.offer_id;
                return (
                  <div
                    className={`offer-cmp-card tier-${ev.match_tier}`}
                    key={o.offer_id}
                  >
                    <div className="offer-cmp-top">
                      <span className="badge badge-soft">
                        {PROVIDER_LABEL[o.provider]}
                      </span>
                      <span
                        className={
                          ev.match_tier === "exact"
                            ? "badge badge-teal"
                            : ev.match_tier === "equivalent_pack"
                              ? "badge badge-lime"
                              : "badge badge-warn"
                        }
                      >
                        {ev.match_tier.replace("_", " ")}
                      </span>
                    </div>
                    <strong>{o.title}</strong>
                    <span className="sub num">
                      {o.brand ? `${o.brand} · ` : ""}
                      {o.pack_count > 1 ? `${o.pack_count} × ` : ""}
                      {o.unit_size} {o.unit}
                      {ev.packs_needed ? ` · ${ev.packs_needed} pack(s)` : ""}
                    </span>
                    <div className="offer-cmp-price num">
                      <strong>
                        {ev.line_total_paise !== null
                          ? money(ev.line_total_paise)
                          : money(o.selling_price_paise)}
                      </strong>
                      {ev.effective_unit_price_paise !== null && (
                        <span>
                          {money(ev.effective_unit_price_paise)} /{" "}
                          {o.normalized_unit === "count"
                            ? "unit"
                            : `100 ${o.normalized_unit}`}
                        </span>
                      )}
                    </div>
                    {ev.mismatch_reasons.length > 0 && (
                      <p className="offer-mismatch">
                        {ev.mismatch_reasons.join(" · ")}
                      </p>
                    )}
                    {ev.unverified_constraints.length > 0 && (
                      <p className="offer-unknown">
                        Unverified: {ev.unverified_constraints.join(" · ")}
                      </p>
                    )}
                    {ev.match_tier !== "ineligible" && (
                      <button
                        type="button"
                        className="btn-glass btn-compact"
                        onClick={() => void toggleLock(it.item_id, o.offer_id)}
                      >
                        {locked ? (
                          <>
                            <Unlock size={13} strokeWidth={1.75} />
                            Unlock
                          </>
                        ) : (
                          <>
                            <Lock size={13} strokeWidth={1.75} />
                            Lock pack
                          </>
                        )}
                      </button>
                    )}
                  </div>
                );
              };
              return (
                <div className="compare-item-group" key={it.item_id}>
                  <div className="compare-item-head">
                    <h3>{it.name}</h3>
                    {evals.length > 0 && (
                      <span className="sub num">
                        {evals.length} live offer{evals.length === 1 ? "" : "s"}
                      </span>
                    )}
                  </div>
                  {!evals.length ? (
                    <p className="sub">No offers returned for this item.</p>
                  ) : (
                    <>
                      <div className="offer-cards-grid">
                        {featured.map(renderOfferCard)}
                      </div>
                      {rest.length > 0 && (
                        <details
                          className="more-offers-fold"
                          open={!!expandedItems[it.item_id]}
                          onToggle={(e) => {
                            const isOpen = (
                              e.currentTarget as HTMLDetailsElement
                            ).open;
                            setExpandedItems((cur) =>
                              cur[it.item_id] === isOpen
                                ? cur
                                : { ...cur, [it.item_id]: isOpen },
                            );
                          }}
                        >
                          <summary>
                            Show {rest.length} more live offer
                            {rest.length === 1 ? "" : "s"}
                          </summary>
                          {expandedItems[it.item_id] && (
                            <div className="offer-cards-grid">
                              {rest.map(renderOfferCard)}
                            </div>
                          )}
                        </details>
                      )}
                    </>
                  )}
                </div>
              );
            })}
          </section>
        )}
      </div>

      {/* Right sticky rail: Recommendation & Per-Store Shopping Lists (NO approval/checkout!) */}
      <div className="col-rail">
        <section
          className="panel summary-card order-summary"
          aria-label="Live basket recommendation"
        >
          <div className="summary-top">
            <span className="summary-kicker">
              <Store size={15} strokeWidth={1.75} />
              Recommended basket
            </span>
            <span className="summary-status">
              {res
                ? res.pricing_basis === "delivered_complete"
                  ? "Delivered total"
                  : res.pricing_basis === "items_only_fees_unknown"
                    ? "Items only · fees unknown"
                    : "Incomplete"
                : "Awaiting refresh"}
            </span>
          </div>

          {recScenario && res ? (
            <>
              <div className="sum-hero num">
                <div className="sum-total">
                  {recScenario.pricing_basis === "delivered_complete" &&
                  recScenario.delivered_total_paise !== null
                    ? money(recScenario.delivered_total_paise)
                    : money(recScenario.items_subtotal_paise)}
                </div>
                <div className="sum-budget">
                  {recScenario.pricing_basis === "delivered_complete"
                    ? `${recScenario.label} · delivered incl. verified fees`
                    : `${recScenario.label} · items subtotal (fees unknown)`}
                </div>
              </div>

              <div className="decision-stats num">
                <div className="stat-box">
                  <span>Items subtotal</span>
                  <strong>{money(recScenario.items_subtotal_paise)}</strong>
                </div>
                <div className="stat-box">
                  <span>
                    {res.savings_paise !== null
                      ? `Savings vs ${res.savings_baseline_label}`
                      : res.items_subtotal_difference_paise !== null
                        ? "Items-only subtotal diff"
                        : "Delivered savings"}
                  </span>
                  <strong
                    className={res.savings_paise ? "is-lime-ink" : undefined}
                  >
                    {res.savings_paise !== null
                      ? money(res.savings_paise)
                      : res.items_subtotal_difference_paise !== null
                        ? money(res.items_subtotal_difference_paise)
                        : "Not claimed"}
                  </strong>
                  <small>{res.coverage_note}</small>
                </div>
              </div>

              <div className="why-basket">
                <strong>Why this basket?</strong>
                <p>{res.explanation}</p>
              </div>

              {recScenario.latest_eta_minutes !== null && (
                <p className="summary-eta num">
                  <Clock3 size={14} strokeWidth={1.75} />
                  Latest verified arrival: {recScenario.latest_eta_minutes} min
                </p>
              )}

              {/* Per-store proposed shopping lists */}
              <div className="per-store-lists">
                {recScenario.store_breakdowns.map((bd) => {
                  const lines = recScenario.lines.filter(
                    (l) => l.provider === bd.provider,
                  );
                  return (
                    <div className="per-store-box" key={bd.provider}>
                      <div className="per-store-head num">
                        <strong>{PROVIDER_LABEL[bd.provider]}</strong>
                        <span>
                          {bd.fees_known && bd.delivered_total_paise !== null
                            ? `${money(bd.delivered_total_paise)} delivered`
                            : `${money(bd.items_subtotal_paise)} items only`}
                        </span>
                      </div>
                      <ul>
                        {lines.map((ln) => (
                          <li key={ln.item_id + ln.offer_id} className="num">
                            <span>
                              {ln.packs} × {ln.title} ({ln.pack_label})
                            </span>
                            <strong>{money(ln.line_total_paise)}</strong>
                          </li>
                        ))}
                      </ul>
                    </div>
                  );
                })}
              </div>

              {recScenario.unknowns.length > 0 && (
                <div className="unknowns-box">
                  <strong>Remaining unknowns</strong>
                  <ul>
                    {recScenario.unknowns.slice(0, 4).map((u, i) => (
                      <li key={i}>{u}</li>
                    ))}
                  </ul>
                </div>
              )}

              <button
                type="button"
                className="btn-lime btn-full"
                onClick={() => copyShoppingList(recScenario)}
              >
                {copied ? (
                  <>
                    <Check size={16} strokeWidth={1.75} />
                    Copied shopping list
                  </>
                ) : (
                  <>
                    <Copy size={16} strokeWidth={1.75} />
                    Copy shopping list
                  </>
                )}
              </button>
            </>
          ) : (
            <p className="preview-note">
              Connect at least one enabled store, select your masked delivery
              destination, add items, and select <strong>Refresh prices</strong>{" "}
              to compare baskets. No cart items or orders are ever modified on
              Swiggy or Zepto.
            </p>
          )}

          <p className="summary-disclosure">
            Read-only comparison · SWARM never adds to carts, places orders, or
            initiates payments on live merchants.
          </p>
        </section>
      </div>
    </div>
  );
}
