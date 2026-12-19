"use client";
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import {
  Activity,
  AlertCircle,
  AlertTriangle,
  ArrowDownRight,
  ArrowRight,
  ArrowUp,
  BarChart3,
  Camera,
  Check,
  ChevronDown,
  ChevronRight,
  Clock3,
  Cpu,
  ExternalLink,
  History,
  Leaf,
  PackageCheck,
  Plus,
  RefreshCw,
  RotateCcw,
  Scale,
  Search,
  ShieldCheck,
  ShoppingBasket,
  SlidersHorizontal,
  SquarePen,
  Store,
  X,
} from "lucide-react";
import LiveCompare, {
  type LiveConfig,
  type LiveProviderId,
} from "./LiveCompare";
import UcpSandboxPanel, { type UcpConfig } from "./UcpInspector";
import ShopifyWorkspace, {
  type LiveBasketEntry,
  type ShopifyConfig,
} from "./ShopifyWorkspace";
import UcpPipelineDiagram from "./UcpPipelineDiagram";
import {
  bestSingleStore,
  clock24,
  clockIST,
  computeRevisionDiff,
  formatTimesIST,
  money,
  signedMoney,
  singleStoreReason,
  type Data,
  type EventEntry,
  type Input,
  type Plan,
  type RevisionDiff,
} from "./diff";

const EXAMPLE_ORDER =
  "Organize vegetarian snacks, beverages and desserts for 50 people under ₹5,000 before 4 PM.";
const DISCLOSURE =
  "Sandbox · Simulated prices and checkout. No real purchases.";
const CATS = ["snack", "beverage", "dessert"] as const;
const CAT_LABELS: Record<string, string> = {
  snack: "Snacks",
  beverage: "Beverages",
  dessert: "Desserts",
};
const DEFAULTS: Input = {
  people: 50,
  budget: 500000,
  deadline: 960,
  categories: [...CATS],
  vegetarian: true,
};
const NAV_ITEMS_BASE = [
  { id: "", label: "Order planner", short: "Planner", Icon: ShoppingBasket },
  { id: "History", label: "History", short: "History", Icon: History },
  { id: "Merchants", label: "Merchants", short: "Merchants", Icon: Store },
  {
    id: "Settings",
    label: "Settings",
    short: "Settings",
    Icon: SlidersHorizontal,
  },
] as const;

type RetryAction = { label: string; run: () => Promise<void> } | null;

async function api(
  path: string,
  payload?: object,
  key?: string,
  extraHeaders?: Record<string, string>,
) {
  let res: Response;
  try {
    res = await fetch(
      "/api/" + path,
      payload
        ? {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
              ...(key ? { "Idempotency-Key": key } : {}),
              ...(extraHeaders || {}),
            },
            body: JSON.stringify(payload),
          }
        : {},
    );
  } catch {
    throw Error(
      "Cannot reach the SWARM server. Check that its window is still open, then retry.",
    );
  }
  const body = await res.json().catch(() => null);
  if (!res.ok)
    throw Error(
      typeof body?.detail === "string"
        ? body.detail
        : res.status >= 500
          ? "The server hit an unexpected error. Retry, or restart SWARM."
          : "Check the input values and try again.",
    );
  return body;
}

function SwarmMark() {
  return (
    <svg className="brand-mark" viewBox="0 0 32 32" aria-hidden="true">
      <rect width="32" height="32" rx="9" fill="#093E36" />
      <g fill="none" stroke="#CDF87D" strokeWidth="2.4" strokeLinejoin="round">
        <rect x="7" y="7" width="8" height="8" rx="1.5" />
        <rect x="17" y="17" width="8" height="8" rx="1.5" />
        <rect x="7" y="17" width="8" height="8" rx="1.5" />
        <path d="M21 6v10M16 11h10" />
      </g>
    </svg>
  );
}

function Food({ c }: { c: string }) {
  return (
    <svg className="food-art" viewBox="0 0 56 54" aria-hidden="true">
      <rect
        width="56"
        height="54"
        rx="14"
        fill={
          c === "snack" ? "#FFF1D6" : c === "beverage" ? "#E2F4DF" : "#F6E8E0"
        }
      />
      <ellipse cx="28" cy="41" rx="17" ry="3" fill="#0A2925" opacity=".09" />
      {c === "snack" ? (
        <>
          <path
            d="M10 37L25 12Q28 7 32 14L47 35Q47 41 41 41H14Q8 41 10 37"
            fill="#F4AD3B"
          />
          <path d="M28 11L31 36L45 38L46 35Z" fill="#D57322" />
          <path
            d="M12 38L31 36L44 38"
            stroke="#945000"
            strokeWidth="2.6"
            strokeDasharray="3 2"
          />
        </>
      ) : c === "beverage" ? (
        <>
          <path d="M17 15H39L36 41H20Z" fill="#77AE46" />
          <path d="M19 18L22 39H26L24 18" fill="#CDF87D" />
          <path
            d="M29 23L34 8L42 7"
            fill="none"
            stroke="#093E36"
            strokeWidth="2.8"
            strokeLinecap="round"
          />
          <circle cx="18" cy="16" r="8.5" fill="#08796B" />
          <circle cx="18" cy="16" r="6.5" fill="#CDF87D" />
          <path d="M12 16H24M18 10V22" stroke="#ffffff" strokeWidth="1.4" />
        </>
      ) : (
        <>
          <path fill="#593127" d="M10 21L31 14L46 21V35L26 42L10 34Z" />
          <path fill="#854831" d="M10 21L26 29V42L10 34Z" />
          <path fill="#AD6545" d="M10 21L31 14L46 21L26 29Z" />
          <path
            d="M18 22L25 18L31 23L37 19"
            stroke="#FFD3A2"
            fill="none"
            strokeWidth="2"
            strokeLinecap="round"
          />
        </>
      )}
    </svg>
  );
}

type TimelineStep = {
  key: string;
  stage: string;
  detail: string;
  tone: "ok" | "warn" | "info";
};

function buildTimeline(events: EventEntry[]): TimelineStep[] {
  const steps: TimelineStep[] = [];
  const compDetails: string[] = [];
  let compKey = "";

  const flushComparison = () => {
    if (!compDetails.length) return;
    steps.push({
      key: compKey,
      stage: "Comparison",
      detail: compDetails.join(" · "),
      tone: compDetails.some((s) => !s.endsWith("eligible")) ? "warn" : "ok",
    });
    compDetails.length = 0;
  };

  for (const e of events) {
    if (e.agent === "Comparison") {
      if (!compDetails.length) compKey = `comp-${e.id}`;
      compDetails.push(e.message);
      continue;
    }
    flushComparison();
    if (
      e.agent === "Coordinator" &&
      e.message.startsWith("Planning revision")
    ) {
      continue;
    }
    const stage =
      e.agent === "Optimizer"
        ? "Optimization"
        : e.agent === "Coordinator"
          ? "Notice"
          : e.agent;
    const tone: "ok" | "warn" | "info" =
      e.message.toLowerCase().includes("exceeded") ||
      e.message.toLowerCase().includes("invalidated") ||
      e.message.toLowerCase().includes("insufficient") ||
      e.message.toLowerCase().includes("choose a delivery") ||
      e.agent === "Coordinator"
        ? "warn"
        : e.agent === "Advisor"
          ? "info"
          : "ok";
    steps.push({ key: `ev-${e.id}`, stage, detail: e.message, tone });
  }
  flushComparison();
  return steps;
}

export default function Home() {
  const [d, setSession] = useState<Data>();
  const [heldPlan, setHeldPlan] = useState<{
    plan: Plan;
    inputs: Partial<Input>;
    books: Data["books"];
    minute: number;
  } | null>(null);
  const [revDiff, setRevDiff] = useState<RevisionDiff | null>(null);
  const [busy, setBusy] = useState(false);
  const [busyLabel, setBusyLabel] = useState("");
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState("");
  const [retryAction, setRetryAction] = useState<RetryAction>(null);
  const [tab, setTab] = useState("");
  const [past, setPast] = useState<(Data & { total: number })[]>([]);
  const [form, setForm] = useState<Input>(DEFAULTS);
  const [confirmDraft, setConfirmDraft] = useState<Input>(DEFAULTS);
  const [workshopToken, setWorkshopToken] = useState("");
  const [selectedMerchant, setSelectedMerchant] = useState<string | null>(null);
  const [expandedStore, setExpandedStore] = useState<string | null>(null);
  const [announcement, setAnnouncement] = useState("");
  const [liveConfig, setLiveConfig] = useState<LiveConfig | null>(null);
  const [ucpConfig, setUcpConfig] = useState<UcpConfig | null>(null);
  const [shopifyConfig, setShopifyConfig] = useState<ShopifyConfig | null>(
    null,
  );
  const [view, setView] = useState<"sandbox" | "search" | "basket" | "compare">(
    "sandbox",
  );
  const [basketTab, setBasketTab] = useState<"shopify" | "sample">("sample");
  const [liveBasket, setLiveBasket] = useState<LiveBasketEntry[]>([
    {
      item_id: "nutella",
      query: "Nutella Hazelnut Spread 350g",
      quantity: 1,
    },
    {
      item_id: "biscoff",
      query: "Lotus Biscoff Spread 400g",
      quantity: 1,
    },
  ]);
  const [oauthReturn, setOAuthReturn] = useState<{
    provider: LiveProviderId;
    txId: string;
  } | null>(null);
  const [pillStyle, setPillStyle] = useState<{ x: number; w: number } | null>(
    null,
  );

  const init = useRef(false);
  const reqSeq = useRef(0);
  const inFlight = useRef(false);
  const latestSessionRef = useRef<{ id: string; rev: number } | null>(null);
  if (d) {
    latestSessionRef.current = { id: d.id, rev: d.rev };
  }
  const fileInput = useRef<HTMLInputElement>(null);
  const dialog = useRef<HTMLDialogElement>(null);
  const navTrackRef = useRef<HTMLElement>(null);
  const navBtnRefs = useRef<Record<string, HTMLButtonElement | null>>({});

  const navItems = useMemo(() => {
    const items: {
      id: string;
      label: string;
      short: string;
      Icon: typeof ShoppingBasket;
    }[] = [NAV_ITEMS_BASE[0]];
    if (shopifyConfig?.search_enabled) {
      items.push({
        id: "Search",
        label: "Find a product",
        short: "Find",
        Icon: Search,
      });
    }
    items.push({
      id: "Basket",
      label: "Compare a basket",
      short: "Basket",
      Icon: Scale,
    });
    if (liveConfig?.enabled) {
      items.push({
        id: "Compare",
        label: "Compare live prices",
        short: "Compare",
        Icon: Scale,
      });
    }
    items.push(...NAV_ITEMS_BASE.slice(1));
    return items;
  }, [liveConfig?.enabled, shopifyConfig?.search_enabled]);

  // Measure the active nav button to glide the single translucent glass pill.
  const activeNavKey =
    tab && tab !== "Edit request"
      ? tab
      : view === "compare"
        ? "Compare"
        : view === "search"
          ? "Search"
          : view === "basket"
            ? "Basket"
            : "";
  useLayoutEffect(() => {
    const updatePill = () => {
      const btn = navBtnRefs.current[activeNavKey];
      const track = navTrackRef.current;
      if (btn && track) {
        setPillStyle({ x: btn.offsetLeft, w: btn.offsetWidth });
      }
    };
    updatePill();
    window.addEventListener("resize", updatePill);
    return () => window.removeEventListener("resize", updatePill);
  }, [activeNavKey, d?.id, liveConfig?.enabled, shopifyConfig?.search_enabled]);

  function applySession(next: Data, prevSnapshot?: Data | null) {
    latestSessionRef.current = { id: next.id, rev: next.rev };
    setSession(next);
    setHeldPlan(null);
    if (prevSnapshot?.plan && next.plan && prevSnapshot.rev !== next.rev) {
      const diff = computeRevisionDiff(prevSnapshot, next);
      setRevDiff(diff);
      if (diff) {
        const remain =
          next.inputs.budget !== undefined
            ? next.plan.over
              ? `${money(next.plan.over)} over budget`
              : `${money(next.inputs.budget - next.plan.total)} remaining`
            : "";
        setAnnouncement(
          `Plan updated: ${money(next.plan.total)} delivered, final arrival ${clockIST(next.plan.eta)}${remain ? `, ${remain}` : ""}. ${diff.explanation}`,
        );
      }
    } else if (next.plan && !prevSnapshot?.plan) {
      setRevDiff(null);
      setAnnouncement(
        `Plan priced at ${money(next.plan.total)} delivered, final arrival ${clockIST(next.plan.eta)}.`,
      );
    } else if (!next.plan) {
      setRevDiff(null);
    }
    if (
      selectedMerchant &&
      next.plan &&
      !next.plan.lines.some((l) => l.merchant === selectedMerchant)
    ) {
      setSelectedMerchant(null);
    }
  }

  async function work(
    fn: (seq: number) => Promise<void>,
    opts?: {
      label?: string;
      keepPlan?: Data | null;
      retry?: RetryAction;
    },
  ) {
    if (inFlight.current) return;
    inFlight.current = true;
    const seq = ++reqSeq.current;
    setBusy(true);
    setBusyLabel(opts?.label || "Updating procurement plan…");
    setErr("");
    setRetryAction(null);
    if (opts?.keepPlan?.plan) {
      setHeldPlan({
        plan: opts.keepPlan.plan,
        inputs: opts.keepPlan.inputs,
        books: opts.keepPlan.books,
        minute: opts.keepPlan.minute,
      });
    }
    try {
      await fn(seq);
    } catch (e) {
      if (seq === reqSeq.current) {
        setErr(e instanceof Error ? e.message : String(e));
        setRetryAction(opts?.retry ?? null);
        setHeldPlan(null);
        if (d) {
          try {
            const latest = await api("sessions/" + d.id);
            if (seq === reqSeq.current) setSession(latest);
          } catch {}
        }
      }
    } finally {
      if (seq === reqSeq.current) {
        setBusy(false);
        setBusyLabel("");
      }
      inFlight.current = false;
    }
  }

  async function send(
    base: Data,
    message: string,
    fields: Input | undefined,
    seq: number,
    prevForDiff?: Data | null,
  ) {
    const next = (await api("sessions/" + base.id + "/messages", {
      rev: base.rev,
      message,
      fields,
    })) as Data;
    if (seq !== reqSeq.current) return;
    applySession(next, prevForDiff ?? base);
    if (!next.error) setMsg("");
  }

  async function uploadPhoto(base: Data, file: File, seq: number) {
    const allowed = ["image/jpeg", "image/png", "image/webp"];
    if (file.type && !allowed.includes(file.type)) {
      throw Error("Only JPEG, PNG, and WebP images are supported.");
    }
    if (file.size === 0) {
      throw Error("Uploaded image is empty.");
    }
    if (file.size > 2 * 1024 * 1024) {
      throw Error("Image exceeds 2 MiB size limit.");
    }
    const fd = new FormData();
    fd.append("rev", String(base.rev));
    fd.append("message", msg.trim());
    fd.append("file", file);
    let res: Response;
    try {
      res = await fetch("/api/sessions/" + base.id + "/upload", {
        method: "POST",
        body: fd,
      });
    } catch {
      throw Error(
        "Cannot reach the SWARM server while uploading the photo. Your brief is still intact — retry when ready.",
      );
    }
    const body = await res.json().catch(() => null);
    if (!res.ok)
      throw Error(
        typeof body?.detail === "string"
          ? body.detail
          : "Photo upload rejected. Use JPEG, PNG, or WebP under 2 MiB.",
      );
    if (seq !== reqSeq.current) return;
    applySession(body as Data, base);
    setMsg("");
  }

  async function fresh(seq: number) {
    const n = (await api("sessions", {})) as Data;
    if (seq !== reqSeq.current) return;
    setSession(n);
    setHeldPlan(null);
    setRevDiff(null);
    setSelectedMerchant(null);
    setExpandedStore(null);
    localStorage.setItem("session", n.id);
    setMsg("");
    setTab("");
  }

  useEffect(() => {
    if (init.current) return;
    init.current = true;
    void (async () => {
      try {
        const scfg = (await api("shopify/config")) as ShopifyConfig;
        setShopifyConfig(scfg);
        if (scfg.compare_enabled) {
          setBasketTab("shopify");
        }
      } catch {
        setShopifyConfig(null);
      }
      try {
        const ucfg = (await api("ucp/config")) as UcpConfig;
        setUcpConfig(ucfg);
      } catch {
        setUcpConfig(null);
      }
      try {
        const cfg = (await api("compare/config")) as LiveConfig;
        setLiveConfig(cfg);
        if (cfg.enabled) {
          const qs = new URLSearchParams(window.location.search);
          const v = qs.get("view");
          const op = qs.get("oauth_provider");
          const tx = qs.get("oauth_tx");
          if (v === "compare" || (op && tx)) {
            setView("compare");
          }
          if ((op === "instamart" || op === "zepto") && tx) {
            setOAuthReturn({ provider: op, txId: tx });
            window.history.replaceState({}, "", "/");
          }
        }
      } catch {}
    })();
    void work(
      async (seq) => {
        const id = localStorage.getItem("session");
        if (id) {
          try {
            const existing = (await api("sessions/" + id)) as Data;
            if (seq === reqSeq.current) setSession(existing);
            return;
          } catch {}
        }
        await fresh(seq);
      },
      { label: "Opening SWARM…" },
    );
  }, []);

  useEffect(() => {
    if (d?.pending_confirmation?.draft) {
      setConfirmDraft({ ...DEFAULTS, ...d.pending_confirmation.draft });
    }
  }, [d?.rev, d?.status]);

  useEffect(() => {
    if (!d || d.status !== "planning") return;
    let stopped = false;
    const s = new EventSource("/api/runs/" + d.id + "/events?run=" + d.run);
    const update = async () => {
      try {
        const n = (await api("sessions/" + d.id)) as Data;
        if (!stopped) applySession(n, d);
      } catch {
        if (!stopped) setErr("Connection interrupted. Reload to reconnect.");
      }
    };
    s.onmessage = (e) => {
      const ev = JSON.parse(e.data);
      setSession((old) =>
        old && old.run === d.run && !old.events.some((a) => a.id === ev.id)
          ? { ...old, events: [...old.events, ev] }
          : old,
      );
    };
    s.addEventListener("done", () => {
      s.close();
      void update();
    });
    s.onerror = () => s.close();
    const t = setInterval(update, 1500);
    return () => {
      stopped = true;
      s.close();
      clearInterval(t);
    };
  }, [d?.run, d?.status]);

  useEffect(() => {
    const el = dialog.current;
    if (!el) return;
    if (tab && !el.open) el.showModal();
    else if (!tab && el.open) el.close();
  }, [tab]);

  const timeline = useMemo(() => buildTimeline(d?.events ?? []), [d?.events]);

  if (!d) {
    return (
      <div className="boot-screen">
        <div className="boot-card glass">
          <SwarmMark />
          <strong>SWARM</strong>
          <p role={err ? "alert" : "status"}>
            {err || "Opening Order planner…"}
          </p>
          {err && (
            <button
              className="btn-lime"
              onClick={() => window.location.reload()}
            >
              <RefreshCw size={16} strokeWidth={1.75} /> Retry
            </button>
          )}
        </div>
      </div>
    );
  }

  const a = d;
  const activePlan = d.plan ?? heldPlan?.plan ?? null;
  const displayInputs = d.plan ? d.inputs : (heldPlan?.inputs ?? d.inputs);
  const displayBooks = d.plan ? d.books : (heldPlan?.books ?? d.books);
  const displayMinute = d.plan ? d.minute : (heldPlan?.minute ?? d.minute);
  const isUpdating = busy || d.status === "planning";
  const done = !!d.order;
  const approved = d.status === "approved";
  const quoteExpired =
    !!activePlan && !done && displayMinute >= activePlan.expires;
  const canRunControls =
    !done &&
    (d.controls || (!!d.workshop_controls && workshopToken.trim().length > 0));
  const hasTypedRequest = msg.trim().length > 0;
  const modeLabel =
    d.mode === "auto"
      ? "Auto routing"
      : d.mode === "local"
        ? "Local rules"
        : "Gemini mode";

  function panel(title: string) {
    setForm({ ...DEFAULTS, ...a.inputs });
    setTab(title);
    if (title === "History") {
      void work(
        async (seq) => {
          const items = await api("sessions");
          if (seq === reqSeq.current) setPast(items);
        },
        { label: "Loading session history…" },
      );
    }
  }

  function runSample() {
    void work((seq) => send(a, EXAMPLE_ORDER, undefined, seq, a), {
      label: "Pricing sample order across stores…",
      keepPlan: a,
      retry: { label: "Retry sample order", run: () => runSampleAsync() },
    });
  }

  async function runSampleAsync() {
    await work((seq) => send(a, EXAMPLE_ORDER, undefined, seq, a), {
      label: "Pricing sample order across stores…",
      keepPlan: a,
    });
  }

  function runQuickEdit(
    label: string,
    patch: Partial<Input>,
    busyText: string,
  ) {
    const nextFields: Input = {
      ...DEFAULTS,
      ...a.inputs,
      ...patch,
    };
    void work((seq) => send(a, label, nextFields, seq, a), {
      label: busyText,
      keepPlan: a,
      retry: {
        label: `Retry "${label}"`,
        run: async () => runQuickEdit(label, patch, busyText),
      },
    });
  }

  function runTypedSubmit(raw: string) {
    const trimmed = raw.trim();
    if (!trimmed) return;
    if (
      /^(?:change|edit|update|set) (?:my |the )?(?:budget|guests|deadline|time|menu)[.!?]?$/i.test(
        trimmed,
      )
    ) {
      setMsg("");
      panel("Edit request");
      return;
    }
    void work((seq) => send(a, trimmed, undefined, seq, a), {
      label: "Interpreting request and comparing stores…",
      keepPlan: a,
      retry: {
        label: "Retry request",
        run: async () => runTypedSubmit(trimmed),
      },
    });
  }

  function runScenario(
    scenario:
      | "price_increase"
      | "price_drop"
      | "out_of_stock"
      | "delivery_delay"
      | "reoptimize"
      | "reset",
    label: string,
  ) {
    if (!a.plan) return;
    const prev = a;
    void work(
      async (seq) => {
        const next = (await api("sessions/" + a.id + "/simulate-scenario", {
          scenario,
          rev: a.rev,
        })) as Data;
        if (seq !== reqSeq.current) return;
        applySession(next, prev);
      },
      { label, keepPlan: prev },
    );
  }

  function control(kind: string, merchant = "A", value = 0) {
    const prevBeforeControl = a;
    setTab("");
    void work(
      async (seq) => {
        const headers = workshopToken.trim()
          ? { "X-SWARM-Workshop-Token": workshopToken.trim() }
          : undefined;
        const n = (await api(
          "sessions/" + a.id + "/controls",
          { kind, merchant, value, rev: a.rev },
          undefined,
          headers,
        )) as Data;
        if (seq !== reqSeq.current) return;
        if (a.inputs.people && a.inputs.budget && a.inputs.deadline) {
          await send(n, "", a.inputs as Input, seq, prevBeforeControl);
        } else {
          setSession(n);
          setHeldPlan(null);
        }
      },
      {
        label: "Applying sandbox scenario and recalculating…",
        keepPlan: a,
      },
    );
  }

  function commit(action: "approve" | "checkout") {
    if (!a.plan) return;
    const planSnap = a.plan;
    void work(
      async (seq) => {
        const next = (await api(
          "plans/" + a.id + "/" + action,
          { rev: a.rev, digest: planSnap.digest },
          planSnap.digest,
        )) as Data;
        if (seq !== reqSeq.current) return;
        setSession(next);
        setAnnouncement(
          action === "approve"
            ? `Plan revision ${next.rev} approved. Ready for sandbox checkout.`
            : `Sandbox checkout confirmed across ${Object.keys(next.order?.receipts ?? {}).length} stores.`,
        );
      },
      {
        label:
          action === "approve"
            ? "Recording digest-bound approval…"
            : "Completing sandbox checkout…",
        keepPlan: a,
      },
    );
  }

  const stores = Object.entries(displayBooks);
  const offlineStores = stores.filter(([, b]) => !b.online);
  const latestRequest = d.messages.at(-1)?.message;
  const aiMeta = d.ai_meta;

  const bestSingle = activePlan
    ? bestSingleStore(activePlan, displayBooks)
    : null;
  const savings =
    activePlan && bestSingle ? bestSingle.total - activePlan.total : null;
  const budgetAmount = displayInputs.budget ?? 0;
  const remainingAmount =
    activePlan && budgetAmount ? budgetAmount - activePlan.total : 0;
  const budgetPct =
    activePlan && budgetAmount
      ? Math.round((activePlan.total / budgetAmount) * 100)
      : 0;
  const itemsSubtotal = activePlan ? activePlan.total - activePlan.fees : 0;
  const usedStoreCount = activePlan
    ? new Set(activePlan.lines.map((l) => l.merchant)).size
    : 0;

  // Compute common zero-baseline scale for horizontal comparison chart.
  const eligibleTotals = activePlan
    ? Object.values(activePlan.singles).filter(
        (v): v is number => typeof v === "number",
      )
    : [];
  const chartMax = activePlan
    ? Math.max(budgetAmount, activePlan.total, ...eligibleTotals, 100) * 1.08
    : 1;
  const budgetLinePct = Math.min(98, (budgetAmount / chartMax) * 100);

  // Selected merchant summary contribution (non-destructive highlight).
  const selectedMerchantStats =
    selectedMerchant && activePlan && displayBooks[selectedMerchant]
      ? {
          id: selectedMerchant,
          name: displayBooks[selectedMerchant].name,
          items: activePlan.lines.filter(
            (l) => l.merchant === selectedMerchant,
          ),
          fee: activePlan.lines.some((l) => l.merchant === selectedMerchant)
            ? displayBooks[selectedMerchant].fee
            : 0,
        }
      : null;

  const renderWhatChangedCard = (diff: RevisionDiff) => (
    <aside
      className="what-changed"
      aria-label="What changed in this revision"
      role="status"
    >
      <div className="wc-head">
        <div className="wc-title">
          <span className="wc-dot" aria-hidden="true" />
          <strong>What changed?</strong>
          <span className="wc-rev num">
            Rev {diff.prevRev} → {diff.nextRev}
          </span>
        </div>
        <button
          type="button"
          className="icon-btn"
          aria-label="Dismiss change summary"
          onClick={() => setRevDiff(null)}
        >
          <X size={15} strokeWidth={1.75} />
        </button>
      </div>
      <p className="wc-explain">{diff.explanation}</p>
      {diff.breakdown && <p className="wc-breakdown num">{diff.breakdown}</p>}
      <div className="wc-metrics num">
        <div>
          <span>Original basket</span>
          <strong>{money(diff.prevTotal)}</strong>
        </div>
        <div>
          <span>Revised basket</span>
          <strong>{money(diff.nextTotal)}</strong>
        </div>
        <div>
          <span>Price difference</span>
          <strong>{signedMoney(diff.totalDelta)}</strong>
        </div>
        {displayInputs.budget ? (
          <div>
            <span>Remaining budget</span>
            <strong>{money(displayInputs.budget - diff.nextTotal)}</strong>
          </div>
        ) : null}
        <div>
          <span>Final delivery</span>
          <strong>
            {clockIST(diff.prevEta, false)}{" "}
            <ArrowRight size={13} strokeWidth={1.75} /> {clockIST(diff.nextEta)}
          </strong>
        </div>
        {diff.merchantSummary && (
          <div>
            <span>Merchant shift</span>
            <strong>{diff.merchantSummary}</strong>
          </div>
        )}
      </div>
      {diff.approvalInvalidated && (
        <p className="wc-approval-note">
          <AlertTriangle size={14} strokeWidth={1.75} />
          Previous approval cleared — fresh approval required before checkout.
        </p>
      )}
    </aside>
  );

  return (
    <div className="app-frame">
      <div className="ambient-wash" aria-hidden="true" />
      <div className="sr-only" aria-live="polite" aria-atomic="true">
        {announcement}
      </div>

      {/* Floating top navigation bar */}
      <div className="topbar-wrap">
        <header
          className={
            liveConfig?.enabled || shopifyConfig?.search_enabled
              ? "topbar glass has-compare-nav"
              : "topbar glass"
          }
        >
          <div className="brand">
            <SwarmMark />
            <span className="wordmark">SWARM</span>
          </div>

          <nav
            ref={navTrackRef}
            className="nav-track"
            aria-label="Primary navigation"
          >
            {pillStyle && (
              <span
                className="nav-pill"
                aria-hidden="true"
                style={{
                  transform: `translateX(${pillStyle.x}px)`,
                  width: `${pillStyle.w}px`,
                }}
              />
            )}
            {navItems.map(({ id, label, Icon }) => {
              const isActive = activeNavKey === id;
              return (
                <button
                  key={id || "planner"}
                  ref={(el) => {
                    navBtnRefs.current[id] = el;
                  }}
                  type="button"
                  className={isActive ? "nav-item is-active" : "nav-item"}
                  aria-current={isActive ? "page" : undefined}
                  onClick={() => {
                    if (id === "Compare") {
                      setTab("");
                      setView("compare");
                    } else if (id === "Search") {
                      setTab("");
                      setView("search");
                    } else if (id === "Basket") {
                      setTab("");
                      setView("basket");
                    } else if (id === "") {
                      setTab("");
                      setView("sandbox");
                    } else {
                      panel(id);
                    }
                  }}
                >
                  <Icon size={16} strokeWidth={1.75} />
                  <span>{label}</span>
                </button>
              );
            })}
          </nav>

          <div className="top-actions">
            <span className="sandbox-pill" role="status">
              <i aria-hidden="true" />
              {view === "compare" && liveConfig?.enabled ? (
                <span>Read-only live</span>
              ) : view === "search" ||
                (view === "basket" &&
                  basketTab === "shopify" &&
                  shopifyConfig?.compare_enabled) ? (
                <span>Shopify catalog</span>
              ) : view === "basket" ? (
                <span>Illustrative prices</span>
              ) : (
                <>
                  <span className="sandbox-mode">{modeLabel}</span>
                  <span className="sandbox-sep" aria-hidden="true">
                    ·
                  </span>
                  <span>Sandbox</span>
                </>
              )}
            </span>
            <button
              type="button"
              className="btn-glass btn-compact"
              aria-label="Demo controls"
              onClick={() => panel("Settings")}
            >
              <SlidersHorizontal size={15} strokeWidth={1.75} />
              <span className="hide-xs">Demo controls</span>
            </button>
            <button
              type="button"
              className="btn-glass btn-compact"
              aria-label="New procurement"
              disabled={isUpdating}
              onClick={() =>
                void work((seq) => fresh(seq), {
                  label: "Starting new procurement session…",
                })
              }
            >
              <Plus size={16} strokeWidth={1.75} />
              <span className="hide-sm">New procurement</span>
            </button>
          </div>
        </header>
      </div>

      <main className="workspace-main">
        {view === "compare" && liveConfig?.enabled ? (
          <LiveCompare
            config={liveConfig}
            sandboxSessionId={a.id}
            oauthReturn={oauthReturn}
            onOAuthHandled={() => setOAuthReturn(null)}
          />
        ) : view === "search" && shopifyConfig?.search_enabled ? (
          <ShopifyWorkspace
            mode="search"
            config={shopifyConfig}
            basketTab={basketTab}
            onBasketTabChange={setBasketTab}
            onSwitchMode={(m) => setView(m)}
            liveBasket={liveBasket}
            onLiveBasketChange={setLiveBasket}
          />
        ) : view === "basket" ? (
          <ShopifyWorkspace
            mode="basket"
            config={shopifyConfig}
            basketTab={basketTab}
            onBasketTabChange={setBasketTab}
            onSwitchMode={(m) => setView(m)}
            liveBasket={liveBasket}
            onLiveBasketChange={setLiveBasket}
          />
        ) : (
          <div className="workspace-grid">
            <div className="col-main">
              {/* Opening / Brief & Composer */}
              <section
                className={
                  activePlan
                    ? "panel surface composer-panel is-compact order-composer"
                    : "panel surface composer-panel is-hero order-composer"
                }
                aria-label="Order brief and composer"
              >
                {!activePlan ? (
                  <div className="hero-copy">
                    <div className="disclosure-chip">
                      <ShieldCheck size={14} strokeWidth={1.75} />
                      <span>{DISCLOSURE}</span>
                    </div>
                    <h1>One order. The best mix of stores.</h1>
                    <p className="hero-lead">
                      Tell SWARM what you need, your budget and when it must
                      arrive. Compare the delivered cost across stores before
                      you approve.
                    </p>
                  </div>
                ) : (
                  <div className="brief-header">
                    <div>
                      <div className="brief-title-row">
                        <h2>Procurement brief</h2>
                        <span className="disclosure-inline">{DISCLOSURE}</span>
                      </div>
                      <div className="constraint-pills num">
                        {displayInputs.people && (
                          <span>{displayInputs.people} guests</span>
                        )}
                        {displayInputs.budget && (
                          <span>{money(displayInputs.budget)} budget</span>
                        )}
                        {displayInputs.deadline && (
                          <span>Before {clockIST(displayInputs.deadline)}</span>
                        )}
                        <span>Vegetarian</span>
                        {displayInputs.categories?.length && (
                          <span>
                            {displayInputs.categories
                              .map((c) => CAT_LABELS[c] ?? c)
                              .join(", ")}
                          </span>
                        )}
                      </div>
                    </div>
                    <button
                      type="button"
                      className="btn-glass btn-compact"
                      disabled={isUpdating || done}
                      onClick={() => panel("Edit request")}
                    >
                      <SquarePen size={15} strokeWidth={1.75} />
                      Edit
                    </button>
                  </div>
                )}

                {!done && (
                  <>
                    <form
                      className="composer-form"
                      onSubmit={(e) => {
                        e.preventDefault();
                        runTypedSubmit(msg);
                      }}
                    >
                      <div className="input-shell">
                        <input
                          aria-label="Procurement request"
                          value={msg}
                          onChange={(e) => setMsg(e.target.value)}
                          placeholder={
                            activePlan
                              ? "Change budget, guests, deadline, or ask why this split wins (English / हिंदी / Hinglish)…"
                              : EXAMPLE_ORDER
                          }
                        />
                        <button
                          type="button"
                          className="btn-glass photo-trigger"
                          aria-label="Upload shopping list photo"
                          title="Upload shopping list photo (JPEG, PNG or WebP ≤ 2 MiB; EXIF stripped & discarded)"
                          disabled={isUpdating}
                          onClick={() => fileInput.current?.click()}
                        >
                          <Camera size={17} strokeWidth={1.75} />
                          <span>Photo</span>
                        </button>
                      </div>

                      <div className="composer-actions">
                        {!activePlan ? (
                          <>
                            <button
                              type="button"
                              className={
                                hasTypedRequest ? "btn-glass" : "btn-lime"
                              }
                              disabled={isUpdating}
                              onClick={runSample}
                            >
                              <ShoppingBasket size={16} strokeWidth={1.75} />
                              Try sample order
                            </button>
                            <button
                              type="submit"
                              className={
                                hasTypedRequest ? "btn-lime" : "btn-glass"
                              }
                              disabled={isUpdating || !hasTypedRequest}
                            >
                              <ArrowUp size={16} strokeWidth={1.75} />
                              Plan my order
                            </button>
                            <button
                              type="button"
                              className="btn-ghost"
                              disabled={isUpdating}
                              onClick={() => panel("Edit request")}
                            >
                              <SquarePen size={15} strokeWidth={1.75} />
                              Structured form
                            </button>
                          </>
                        ) : (
                          <>
                            <button
                              type="submit"
                              className={
                                hasTypedRequest ? "btn-lime" : "btn-glass"
                              }
                              disabled={isUpdating || !hasTypedRequest}
                            >
                              <ArrowUp size={16} strokeWidth={1.75} />
                              Plan my order
                            </button>
                            <div
                              className="quick-edits"
                              role="group"
                              aria-label="Quick edits"
                            >
                              <button
                                type="button"
                                className="chip-glass num"
                                aria-pressed={displayInputs.budget === 400000}
                                disabled={isUpdating}
                                onClick={() =>
                                  runQuickEdit(
                                    "Budget ₹4,000",
                                    { budget: 400000 },
                                    "Recalculating under ₹4,000 budget…",
                                  )
                                }
                              >
                                Budget ₹4,000
                              </button>
                              <button
                                type="button"
                                className="chip-glass num"
                                aria-pressed={displayInputs.people === 40}
                                disabled={isUpdating}
                                onClick={() =>
                                  runQuickEdit(
                                    "40 people",
                                    { people: 40 },
                                    "Recalculating for 40 guests…",
                                  )
                                }
                              >
                                40 people
                              </button>
                              <button
                                type="button"
                                className="chip-glass num"
                                aria-pressed={displayInputs.deadline === 900}
                                disabled={isUpdating}
                                onClick={() =>
                                  runQuickEdit(
                                    "Before 3 PM",
                                    { deadline: 900 },
                                    "Recalculating for Before 3 PM IST…",
                                  )
                                }
                              >
                                Before 3 PM
                              </button>
                            </div>
                            <div
                              className="scenario-row"
                              role="group"
                              aria-label="Sandbox repricing scenarios"
                            >
                              <span className="scenario-label">
                                Sandbox price simulation:
                              </span>
                              <button
                                type="button"
                                className="chip-glass chip-sim"
                                disabled={isUpdating}
                                onClick={() =>
                                  runScenario(
                                    "price_increase",
                                    "Simulating Cocoa Corner brownie price increase (₹30 → ₹40)…",
                                  )
                                }
                              >
                                Simulate Price Increase
                              </button>
                              <button
                                type="button"
                                className="chip-glass chip-sim"
                                disabled={isUpdating}
                                onClick={() =>
                                  runScenario(
                                    "price_drop",
                                    "Simulating Citrus Market price drop…",
                                  )
                                }
                              >
                                Simulate Price Drop
                              </button>
                              <button
                                type="button"
                                className="chip-glass chip-sim"
                                disabled={isUpdating}
                                onClick={() =>
                                  runScenario(
                                    "out_of_stock",
                                    "Simulating Garden Kitchen out of stock…",
                                  )
                                }
                              >
                                Simulate Out of Stock
                              </button>
                              <button
                                type="button"
                                className="chip-glass chip-sim"
                                disabled={isUpdating}
                                onClick={() =>
                                  runScenario(
                                    "delivery_delay",
                                    "Simulating Cocoa Corner delivery delay…",
                                  )
                                }
                              >
                                Simulate Delivery Delay
                              </button>
                              <button
                                type="button"
                                className="chip-glass chip-sim"
                                disabled={isUpdating}
                                onClick={() =>
                                  runScenario(
                                    "reoptimize",
                                    "Reoptimizing basket…",
                                  )
                                }
                              >
                                Reoptimize Basket
                              </button>
                            </div>
                          </>
                        )}
                      </div>
                    </form>

                    <input
                      ref={fileInput}
                      type="file"
                      accept="image/jpeg,image/png,image/webp"
                      hidden
                      onChange={(e) => {
                        const f = e.target.files?.[0];
                        e.target.value = "";
                        if (f) {
                          void work((seq) => uploadPhoto(a, f, seq), {
                            label:
                              "Validating photo, stripping EXIF, extracting items…",
                            keepPlan: a,
                          });
                        }
                      }}
                    />

                    <p className="composer-footnote">
                      Supports English, हिंदी, Hinglish, or a photographed
                      shopping list (JPEG, PNG or WebP, max 2 MiB; EXIF metadata
                      stripped and image discarded after parsing).
                    </p>
                  </>
                )}

                {latestRequest && (
                  <details className="last-request">
                    <summary>Last request</summary>
                    <p>{latestRequest}</p>
                  </details>
                )}
              </section>

              {/* In-flight honest pending bar on initial unpriced run (avoids vertical shift during replans) */}
              {!activePlan && isUpdating && (
                <section
                  className="status-banner glass order-alerts"
                  role="status"
                  aria-live="polite"
                >
                  <span className="pulse-dot" aria-hidden="true" />
                  <span>{busyLabel || "Comparing eligible store offers…"}</span>
                </section>
              )}

              {/* Error & Recovery Alerts (retaining brief) */}
              {(err || d.error) && (
                <section
                  className="notice-banner is-error order-alerts"
                  role="alert"
                >
                  <AlertCircle size={18} strokeWidth={1.75} />
                  <div className="notice-body">
                    <strong>{err || d.error}</strong>
                    <div className="notice-actions">
                      {retryAction && (
                        <button
                          type="button"
                          className="btn-glass btn-compact"
                          disabled={isUpdating}
                          onClick={() => void retryAction.run()}
                        >
                          <RefreshCw size={14} strokeWidth={1.75} />
                          {retryAction.label}
                        </button>
                      )}
                      <button
                        type="button"
                        className="btn-glass btn-compact"
                        onClick={() => panel("Edit request")}
                      >
                        <SquarePen size={14} strokeWidth={1.75} />
                        Edit constraints
                      </button>
                      {!activePlan && (
                        <button
                          type="button"
                          className="btn-glass btn-compact"
                          disabled={isUpdating}
                          onClick={runSample}
                        >
                          Try sample order
                        </button>
                      )}
                      {canRunControls && (
                        <button
                          type="button"
                          className="btn-glass btn-compact"
                          disabled={isUpdating}
                          onClick={() => control("reset")}
                        >
                          <RotateCcw size={14} strokeWidth={1.75} />
                          Reset demo stores
                        </button>
                      )}
                    </div>
                  </div>
                </section>
              )}

              {/* Editable Confirmation Panel (Photo / Inferred Constraints) */}
              {d.status === "awaiting confirmation" &&
                d.pending_confirmation && (
                  <section
                    className="panel surface confirm-panel order-alerts"
                    role="region"
                    aria-label="Confirm extracted request"
                  >
                    <div className="panel-head">
                      <div>
                        <h2>Confirm extracted constraints</h2>
                        <p className="sub">
                          Review every value before SWARM prices stores.
                        </p>
                      </div>
                      <span className="badge badge-teal">Review required</span>
                    </div>
                    {d.pending_confirmation.from_photo && (
                      <p className="privacy-confirm">
                        <ShieldCheck size={15} strokeWidth={1.75} />
                        Photo validated, EXIF metadata stripped, and image
                        discarded from memory.
                      </p>
                    )}
                    {d.pending_confirmation.inferred.length > 0 && (
                      <p className="notice-inline is-warn">
                        Assumptions to verify:{" "}
                        {d.pending_confirmation.inferred.join(" · ")}
                      </p>
                    )}
                    {d.pending_confirmation.substitution_note && (
                      <p className="notice-inline is-warn">
                        Proposed substitution:{" "}
                        {d.pending_confirmation.substitution_note}
                      </p>
                    )}
                    {d.pending_confirmation.items_extracted.length > 0 && (
                      <div className="extracted-tags">
                        {d.pending_confirmation.items_extracted.map(
                          (it, idx) => (
                            <span key={idx} className="badge badge-soft">
                              {it.qty ? `${it.qty} ${it.unit} ` : ""}
                              {it.raw_name || it.category}
                            </span>
                          ),
                        )}
                      </div>
                    )}
                    <form
                      className="fields-grid"
                      onSubmit={(e) => {
                        e.preventDefault();
                        void work(
                          async (seq) => {
                            const next = (await api(
                              "sessions/" + a.id + "/confirm",
                              { rev: a.rev, fields: confirmDraft },
                            )) as Data;
                            if (seq !== reqSeq.current) return;
                            applySession(next, a);
                          },
                          {
                            label: "Pricing confirmed constraints…",
                            keepPlan: a,
                          },
                        );
                      }}
                    >
                      <label>
                        <span>Guests</span>
                        <input
                          required
                          type="number"
                          min="1"
                          max="10000"
                          value={confirmDraft.people || ""}
                          onChange={(e) =>
                            setConfirmDraft({
                              ...confirmDraft,
                              people: +e.target.value,
                            })
                          }
                        />
                      </label>
                      <label>
                        <span>Budget in rupees</span>
                        <input
                          required
                          type="number"
                          min="1"
                          value={confirmDraft.budget / 100 || ""}
                          onChange={(e) =>
                            setConfirmDraft({
                              ...confirmDraft,
                              budget: +e.target.value * 100,
                            })
                          }
                        />
                      </label>
                      <label>
                        <span>Deliver before (IST)</span>
                        <input
                          required
                          type="time"
                          value={clock24(confirmDraft.deadline)}
                          onChange={(e) => {
                            const [h, m] = e.target.value
                              .split(":")
                              .map(Number);
                            setConfirmDraft({
                              ...confirmDraft,
                              deadline: h * 60 + m,
                            });
                          }}
                        />
                      </label>
                      <div className="checkbox-row">
                        {CATS.map((c) => (
                          <label key={c} className="check-pill">
                            <input
                              type="checkbox"
                              checked={confirmDraft.categories.includes(c)}
                              onChange={(e) =>
                                setConfirmDraft({
                                  ...confirmDraft,
                                  categories: e.target.checked
                                    ? [...confirmDraft.categories, c]
                                    : confirmDraft.categories.filter(
                                        (x) => x !== c,
                                      ),
                                })
                              }
                            />
                            <span>{CAT_LABELS[c]}</span>
                          </label>
                        ))}
                      </div>
                      <button
                        type="submit"
                        className="btn-lime"
                        disabled={!confirmDraft.categories.length || isUpdating}
                      >
                        <Check size={16} strokeWidth={1.75} />
                        Confirm & price cart
                      </button>
                    </form>
                  </section>
                )}

              {/* Optimized Cart (Auditable rows + merchant filter + inline What changed?) */}
              {activePlan && (
                <section
                  className={
                    isUpdating
                      ? "panel surface cart-panel is-updating order-cart"
                      : "panel surface cart-panel order-cart"
                  }
                  aria-busy={isUpdating}
                  aria-label="Optimized cart"
                >
                  <div className="panel-head">
                    <div>
                      <h2>{done ? "Confirmed order" : "Optimized cart"}</h2>
                      <p className="sub">
                        Click any store to inspect its items and delivery fee.
                        Totals stay unchanged.
                      </p>
                    </div>
                    <div className="head-badges">
                      {isUpdating && (
                        <span className="badge badge-warn">Updating…</span>
                      )}
                      <span className="badge badge-teal">
                        <Leaf size={13} strokeWidth={1.75} />
                        Vegetarian
                      </span>
                    </div>
                  </div>

                  {d.explanation && !revDiff && (
                    <p className="advisor-note">
                      {formatTimesIST(d.explanation)}
                    </p>
                  )}

                  {offlineStores.length > 0 && (
                    <div className="notice-inline is-warn">
                      <AlertTriangle size={15} strokeWidth={1.75} />
                      <span>
                        Partial comparison ·{" "}
                        {offlineStores.map(([, b]) => b.name).join(", ")}{" "}
                        offline.
                      </span>
                      <button
                        type="button"
                        className="link-btn"
                        onClick={() => panel("Merchants")}
                      >
                        Inspect stores
                      </button>
                    </div>
                  )}

                  {selectedMerchantStats && (
                    <div className="filter-bar" role="status">
                      <span>
                        Highlighting{" "}
                        <strong>{selectedMerchantStats.name}</strong>:{" "}
                        <span className="num">
                          {selectedMerchantStats.items.length}{" "}
                          {selectedMerchantStats.items.length === 1
                            ? "item"
                            : "items"}{" "}
                          + {money(selectedMerchantStats.fee)} delivery ={" "}
                          {money(
                            selectedMerchantStats.items.reduce(
                              (s, l) => s + l.qty * l.price,
                              selectedMerchantStats.fee,
                            ),
                          )}
                        </span>{" "}
                        · Full order remains{" "}
                        <strong className="num">
                          {money(activePlan.total)}
                        </strong>
                      </span>
                      <button
                        type="button"
                        className="btn-glass btn-compact"
                        onClick={() => setSelectedMerchant(null)}
                      >
                        Show all stores
                      </button>
                    </div>
                  )}

                  {/* When a diff has no specific line anchor (e.g. budget change only), show at top of cart */}
                  {revDiff &&
                    !revDiff.anchorCategory &&
                    renderWhatChangedCard(revDiff)}

                  <div className="cart-rows">
                    {activePlan.lines.map((l) => {
                      const book = displayBooks[l.merchant];
                      const isChanged =
                        revDiff?.changedCategories.includes(l.category) ??
                        false;
                      const isAnchor = revDiff?.anchorCategory === l.category;
                      const isDimmed =
                        selectedMerchant !== null &&
                        selectedMerchant !== l.merchant;
                      const isSelected = selectedMerchant === l.merchant;
                      return (
                        <div
                          className={
                            isAnchor
                              ? "cart-row-group has-diff"
                              : "cart-row-group"
                          }
                          key={l.sku}
                        >
                          <div
                            className={[
                              "cart-row",
                              isChanged ? "is-changed" : "",
                              isSelected ? "is-highlighted" : "",
                              isDimmed ? "is-dimmed" : "",
                            ]
                              .filter(Boolean)
                              .join(" ")}
                          >
                            <Food c={l.category} />
                            <div className="cart-item-info">
                              <div className="cart-item-title">
                                <strong>{l.name}</strong>
                                {isChanged && (
                                  <span className="badge badge-lime">
                                    Changed
                                  </span>
                                )}
                              </div>
                              <div className="cart-item-meta">
                                <button
                                  type="button"
                                  className={
                                    isSelected
                                      ? "merchant-chip is-selected"
                                      : "merchant-chip"
                                  }
                                  aria-pressed={isSelected}
                                  onClick={() =>
                                    setSelectedMerchant((cur) =>
                                      cur === l.merchant ? null : l.merchant,
                                    )
                                  }
                                >
                                  <Store size={13} strokeWidth={1.75} />
                                  {book.name}
                                </button>
                                <span className="eta-text num">
                                  <Clock3 size={13} strokeWidth={1.75} />
                                  {clockIST(book.eta)}
                                </span>
                              </div>
                            </div>
                            <div className="cart-price num">
                              <strong>{money(l.qty * l.price)}</strong>
                              <span>
                                {l.qty} × {money(l.price)}
                              </span>
                            </div>
                          </div>
                          {isAnchor &&
                            revDiff &&
                            renderWhatChangedCard(revDiff)}
                        </div>
                      );
                    })}
                  </div>

                  {/* Separated subtotals, delivery fees & delivered total */}
                  <div className="cart-totals num">
                    <div className="total-line">
                      <span>Items subtotal</span>
                      <span>{money(itemsSubtotal)}</span>
                    </div>
                    <div className="total-line">
                      <span>
                        Delivery · {usedStoreCount}{" "}
                        {usedStoreCount === 1 ? "store" : "stores"}
                      </span>
                      <span>{money(activePlan.fees)}</span>
                    </div>
                    <div className="total-line is-grand">
                      <strong>Delivered total</strong>
                      <strong>{money(activePlan.total)}</strong>
                    </div>
                  </div>

                  <details className="store-details">
                    <summary>
                      <ChevronRight size={15} strokeWidth={1.75} />
                      Store totals & checkout data
                    </summary>
                    <div className="store-breakdown">
                      {stores
                        .filter(([k]) =>
                          activePlan.lines.some((l) => l.merchant === k),
                        )
                        .map(([k, b]) => {
                          const storeTotal = activePlan.lines
                            .filter((l) => l.merchant === k)
                            .reduce((s, l) => s + l.price * l.qty, b.fee);
                          return (
                            <div className="store-breakdown-row" key={k}>
                              <div>
                                <strong>{b.name}</strong>
                                <span className="num">
                                  incl. {money(b.fee)} delivery · arrives{" "}
                                  {clockIST(b.eta)}
                                </span>
                              </div>
                              <div className="store-breakdown-right num">
                                <strong>{money(storeTotal)}</strong>
                                <a
                                  href={"/api/plans/" + a.id + "/ucp/" + k}
                                  target="_blank"
                                  rel="noreferrer"
                                >
                                  UCP snapshot
                                  <ExternalLink size={12} strokeWidth={1.75} />
                                </a>
                              </div>
                            </div>
                          );
                        })}
                    </div>
                  </details>
                </section>
              )}

              {/* Single-Store Comparison Chart (Common Zero Baseline + Budget Line) */}
              {activePlan && (
                <section
                  className="panel surface comparison-panel order-comparison"
                  aria-label="Single-store comparison"
                >
                  <div className="panel-head">
                    <div>
                      <h2>Why the split wins</h2>
                      <p className="sub">
                        Equivalent single-store totals including delivery vs
                        your <span className="num">{money(budgetAmount)}</span>{" "}
                        budget. Select a row to inspect store prices.
                      </p>
                    </div>
                    <BarChart3
                      size={18}
                      strokeWidth={1.75}
                      className="muted-ic"
                    />
                  </div>

                  <div className="chart-wrap">
                    {budgetAmount > 0 && (
                      <div className="chart-axis-head">
                        <span aria-hidden="true" />
                        <div className="axis-track">
                          <span className="num">₹0</span>
                          <span
                            className="budget-flag num"
                            style={{ left: `${budgetLinePct}%` }}
                          >
                            Budget {money(budgetAmount)}
                          </span>
                        </div>
                        <span aria-hidden="true" />
                      </div>
                    )}

                    {/* SWARM split row */}
                    <div className="bar-row-block">
                      <div className="bar-row is-swarm">
                        <div className="bar-label">
                          <strong>SWARM split</strong>
                          <span className="num">
                            {usedStoreCount}{" "}
                            {usedStoreCount === 1 ? "store" : "stores"} ·{" "}
                            {clockIST(activePlan.eta)}
                          </span>
                        </div>
                        <div className="bar-track" aria-hidden="true">
                          {budgetAmount > 0 && (
                            <span
                              className="budget-line"
                              style={{ left: `${budgetLinePct}%` }}
                            />
                          )}
                          <span
                            className="bar-fill is-teal"
                            style={{
                              width: `${Math.max(4, (activePlan.total / chartMax) * 100)}%`,
                            }}
                          />
                        </div>
                        <div className="bar-value num">
                          <strong>{money(activePlan.total)}</strong>
                          {savings !== null && savings > 0 ? (
                            <span className="delta-teal">
                              Saves {money(savings)}
                            </span>
                          ) : activePlan.over > 0 ? (
                            <span className="delta-err">
                              +{money(activePlan.over)} over
                            </span>
                          ) : (
                            <span>Delivered</span>
                          )}
                        </div>
                      </div>
                    </div>

                    {/* Single-store offer rows */}
                    {stores.map(([k, b]) => {
                      const rawTotal = activePlan.singles[k];
                      const total =
                        typeof rawTotal === "number" ? rawTotal : null;
                      const overBudget = total !== null && total > budgetAmount;
                      const delta =
                        total !== null ? total - activePlan.total : null;
                      const reason =
                        total === null
                          ? singleStoreReason(b, displayInputs, displayMinute)
                          : null;
                      const isExpanded = expandedStore === k;
                      const inSplit = activePlan.lines.some(
                        (l) => l.merchant === k,
                      );

                      return (
                        <div className="bar-row-block" key={k}>
                          <button
                            type="button"
                            className={
                              isExpanded
                                ? "bar-row bar-btn is-open"
                                : "bar-row bar-btn"
                            }
                            aria-expanded={isExpanded}
                            aria-label={
                              total !== null
                                ? `${b.name}: ${money(total)} delivered including ${money(b.fee)} delivery${overBudget ? ", over budget" : ""}${delta !== null && delta > 0 ? `, ${money(delta)} more than SWARM split` : ""}. Select for offer details.`
                                : `${b.name}: Ineligible — ${reason}. Select for offer details.`
                            }
                            onClick={() =>
                              setExpandedStore((cur) => (cur === k ? null : k))
                            }
                          >
                            <div className="bar-label">
                              <span className="bar-name-line">
                                <ChevronDown
                                  size={14}
                                  strokeWidth={1.75}
                                  className={
                                    isExpanded ? "chev is-open" : "chev"
                                  }
                                />
                                <strong>{b.name}</strong>
                              </span>
                              <span className="num">
                                {b.online ? clockIST(b.eta) : "Offline"}
                              </span>
                            </div>

                            <div className="bar-track" aria-hidden="true">
                              {budgetAmount > 0 && (
                                <span
                                  className="budget-line"
                                  style={{ left: `${budgetLinePct}%` }}
                                />
                              )}
                              {total !== null ? (
                                <span
                                  className={
                                    overBudget
                                      ? "bar-fill is-over"
                                      : "bar-fill is-muted"
                                  }
                                  style={{
                                    width: `${Math.max(4, (total / chartMax) * 100)}%`,
                                  }}
                                />
                              ) : (
                                <span className="bar-ineligible-note">
                                  {reason}
                                </span>
                              )}
                            </div>

                            <div className="bar-value num">
                              {total !== null ? (
                                <>
                                  <strong>{money(total)}</strong>
                                  <span
                                    className={overBudget ? "delta-warn" : ""}
                                  >
                                    {overBudget
                                      ? "Over budget"
                                      : delta !== null && delta > 0
                                        ? `+${money(delta)} vs split`
                                        : "Tied"}
                                  </span>
                                </>
                              ) : (
                                <>
                                  <strong className="ineligible-tag">
                                    Ineligible
                                  </strong>
                                  <span className="ineligible-sub">
                                    {reason}
                                  </span>
                                </>
                              )}
                            </div>
                          </button>

                          {isExpanded && (
                            <div className="offer-drawer">
                              <div className="offer-drawer-meta num">
                                <span>
                                  Status:{" "}
                                  <strong>
                                    {b.online ? "Online" : "Offline"}
                                  </strong>
                                </span>
                                <span>
                                  Delivery ETA:{" "}
                                  <strong>{clockIST(b.eta)}</strong>
                                </span>
                                <span>
                                  Flat delivery fee:{" "}
                                  <strong>{money(b.fee)}</strong>
                                </span>
                              </div>
                              <div className="offer-items num">
                                {Object.entries(b.items).map(([cat, item]) => (
                                  <div className="offer-item-row" key={cat}>
                                    <span>{item.name}</span>
                                    <span>
                                      {money(item.price)} / unit · {item.stock}{" "}
                                      in stock
                                    </span>
                                  </div>
                                ))}
                              </div>
                              {inSplit && (
                                <button
                                  type="button"
                                  className="btn-glass btn-compact"
                                  onClick={() =>
                                    setSelectedMerchant((cur) =>
                                      cur === k ? null : k,
                                    )
                                  }
                                >
                                  <Store size={14} strokeWidth={1.75} />
                                  {selectedMerchant === k
                                    ? "Show all stores in cart"
                                    : `Highlight ${b.name} in cart`}
                                </button>
                              )}
                            </div>
                          )}
                        </div>
                      );
                    })}
                  </div>

                  {/* Screen-reader accessible summary of the comparison */}
                  <p className="sr-only">
                    SWARM split total is {money(activePlan.total)} delivered
                    across {usedStoreCount} stores against a{" "}
                    {money(budgetAmount)} budget.
                    {bestSingle && savings !== null && savings > 0
                      ? ` Best eligible single store is ${bestSingle.name} at ${money(bestSingle.total)}, saving ${money(savings)}.`
                      : ""}
                  </p>
                </section>
              )}

              {ucpConfig?.enabled && (
                <UcpSandboxPanel
                  config={ucpConfig}
                  session={a}
                  workshopToken={workshopToken}
                  onOpenOperatorControls={() => panel("Settings")}
                  onSandboxUpdated={(next) => {
                    const cur = latestSessionRef.current;
                    if (cur && cur.id === next.id && next.rev < cur.rev) return;
                    applySession(next, a);
                  }}
                />
              )}

              {activePlan && (
                <UcpPipelineDiagram session={a} revDiff={revDiff} />
              )}
            </div>

            {/* Right sticky rail: Evergreen Summary + Activity timeline */}
            <div className="col-rail">
              {activePlan ? (
                <section
                  className={
                    isUpdating
                      ? "panel summary-card is-updating order-summary"
                      : "panel summary-card order-summary"
                  }
                  aria-label="Order summary"
                  aria-busy={isUpdating}
                >
                  <div className="summary-top">
                    <span className="summary-kicker">
                      <ShoppingBasket size={15} strokeWidth={1.75} />
                      Order summary
                    </span>
                    <span
                      className={[
                        "summary-status",
                        isUpdating
                          ? "is-updating"
                          : done
                            ? "is-done"
                            : activePlan.over > 0 || quoteExpired
                              ? "is-warn"
                              : approved
                                ? "is-lime"
                                : "",
                      ]
                        .filter(Boolean)
                        .join(" ")}
                    >
                      {isUpdating
                        ? "Updating…"
                        : done
                          ? "Confirmed"
                          : quoteExpired
                            ? "Quote expired"
                            : activePlan.over > 0
                              ? "Over budget"
                              : approved
                                ? "Approved"
                                : "Ready to approve"}
                    </span>
                  </div>

                  <div className="sum-hero num">
                    <div className="sum-total">{money(activePlan.total)}</div>
                    <div className="sum-budget">
                      delivered of {money(budgetAmount)} budget
                    </div>
                  </div>

                  <div className="meter-block">
                    <div
                      className="meter-track"
                      role="progressbar"
                      aria-label="Budget utilization"
                      aria-valuemin={0}
                      aria-valuemax={budgetAmount}
                      aria-valuenow={activePlan.total}
                    >
                      <div
                        className={
                          activePlan.over > 0
                            ? "meter-fill is-over"
                            : "meter-fill"
                        }
                        style={{
                          width: `${Math.min(100, Math.max(4, budgetPct))}%`,
                        }}
                      />
                    </div>
                    <div className="meter-caption num">
                      <span>
                        {activePlan.over > 0
                          ? `${money(activePlan.over)} over budget`
                          : `${money(remainingAmount)} remaining`}
                      </span>
                      <strong>{budgetPct}%</strong>
                    </div>
                  </div>

                  {/* Distinct decision cards: Remaining budget vs Savings vs single store */}
                  <div className="decision-stats num">
                    <div
                      className={
                        activePlan.over > 0 ? "stat-box is-over" : "stat-box"
                      }
                    >
                      <span>
                        {activePlan.over > 0
                          ? "Budget overrun"
                          : "Remaining budget"}
                      </span>
                      <strong>
                        {activePlan.over > 0
                          ? `+${money(activePlan.over)}`
                          : money(remainingAmount)}
                      </strong>
                    </div>
                    <div className="stat-box">
                      <span>Savings vs best eligible single store</span>
                      {bestSingle && savings !== null ? (
                        <>
                          <strong className={savings > 0 ? "is-lime-ink" : ""}>
                            {savings > 0 ? money(savings) : "₹0"}
                          </strong>
                          <small>
                            vs {bestSingle.name} ({money(bestSingle.total)})
                          </small>
                        </>
                      ) : (
                        <>
                          <strong>No comparison</strong>
                          <small>No single store can fulfill</small>
                        </>
                      )}
                    </div>
                  </div>

                  <dl className="summary-meta num">
                    <div>
                      <dt>
                        <Clock3 size={14} strokeWidth={1.75} /> Final delivery
                      </dt>
                      <dd>{clockIST(activePlan.eta)}</dd>
                    </div>
                    <div>
                      <dt>
                        <Store size={14} strokeWidth={1.75} /> Stores & delivery
                      </dt>
                      <dd>
                        {usedStoreCount}{" "}
                        {usedStoreCount === 1 ? "store" : "stores"} ·{" "}
                        {money(activePlan.fees)}
                      </dd>
                    </div>
                    <div>
                      <dt>
                        <ShieldCheck size={14} strokeWidth={1.75} /> Quote
                        expiry
                      </dt>
                      <dd className={quoteExpired ? "is-warn-ink" : ""}>
                        {quoteExpired
                          ? `Expired (${clockIST(activePlan.expires)})`
                          : `Until ${clockIST(activePlan.expires)}`}
                      </dd>
                    </div>
                  </dl>

                  {done ? (
                    <div className="confirmed-box">
                      <div className="confirmed-head">
                        <PackageCheck size={18} strokeWidth={1.75} />
                        <strong>Sandbox order confirmed</strong>
                      </div>
                      <div className="receipts-list num">
                        {Object.entries(d.order!.receipts).map(([k, v]) => (
                          <div className="receipt-row" key={k}>
                            <span>{displayBooks[k]?.name ?? k}</span>
                            <code>{v}</code>
                          </div>
                        ))}
                      </div>
                    </div>
                  ) : quoteExpired ? (
                    <button
                      type="button"
                      className="btn-lime btn-full"
                      disabled={isUpdating}
                      onClick={() =>
                        void work(
                          (seq) =>
                            send(
                              a,
                              "",
                              { ...DEFAULTS, ...a.inputs } as Input,
                              seq,
                              a,
                            ),
                          { label: "Refreshing expired quote…", keepPlan: a },
                        )
                      }
                    >
                      <RefreshCw size={16} strokeWidth={1.75} />
                      Replan fresh quote
                    </button>
                  ) : (
                    <button
                      type="button"
                      className="btn-lime btn-full"
                      disabled={activePlan.over > 0 || isUpdating}
                      onClick={() => commit(approved ? "checkout" : "approve")}
                    >
                      <ShieldCheck size={17} strokeWidth={1.75} />
                      {isUpdating
                        ? "Updating plan…"
                        : activePlan.over > 0
                          ? "Budget exceeded"
                          : approved
                            ? "Confirm sandbox checkout"
                            : "Approve plan"}
                    </button>
                  )}

                  <p className="summary-disclosure">{DISCLOSURE}</p>
                </section>
              ) : (
                /* Opening Sample Brief Preview (Zero price until planner returns one) */
                <section
                  className="panel summary-card is-preview order-summary"
                  aria-label="Sample brief preview"
                >
                  <div className="summary-top">
                    <span className="summary-kicker">
                      <ShoppingBasket size={15} strokeWidth={1.75} />
                      Sample brief
                    </span>
                    <span className="summary-status">Unpriced preview</span>
                  </div>

                  <p className="preview-note">
                    Preview the default event request. No price is shown until
                    SWARM compares eligible stores.
                  </p>

                  <div className="preview-grid num">
                    <div>
                      <span>Guests</span>
                      <strong>50 guests</strong>
                    </div>
                    <div>
                      <span>Budget</span>
                      <strong>₹5,000</strong>
                    </div>
                    <div>
                      <span>Dietary</span>
                      <strong>Vegetarian</strong>
                    </div>
                    <div>
                      <span>Deadline</span>
                      <strong>Before 4:00 PM IST</strong>
                    </div>
                  </div>

                  <blockquote className="preview-quote">
                    “{EXAMPLE_ORDER}”
                  </blockquote>

                  <div className="preview-footer-hint">
                    <ArrowDownRight size={15} strokeWidth={1.75} />
                    <span>
                      Click <strong>Try sample order</strong> to compare 3
                      stores in one click.
                    </span>
                  </div>

                  <p className="summary-disclosure">{DISCLOSURE}</p>
                </section>
              )}

              {/* Inspectable Activity Timeline */}
              <section
                className="panel surface activity-panel order-activity"
                aria-label="Planner activity"
              >
                <div className="panel-head">
                  <h2>Activity</h2>
                  <Activity size={17} strokeWidth={1.75} className="muted-ic" />
                </div>

                {isUpdating && (
                  <div className="timeline-pending" role="status">
                    <span className="pulse-dot" aria-hidden="true" />
                    <span>{busyLabel || "Waiting for planner response…"}</span>
                  </div>
                )}

                {timeline.length > 0 ? (
                  <ol className="timeline" aria-live="polite">
                    {timeline.map((step) => (
                      <li
                        key={step.key}
                        className={`timeline-item is-${step.tone}`}
                      >
                        <span className="tl-marker" aria-hidden="true">
                          {step.tone === "warn" ? (
                            <AlertTriangle size={12} strokeWidth={2} />
                          ) : (
                            <Check size={12} strokeWidth={2.2} />
                          )}
                        </span>
                        <div className="tl-content">
                          <strong>{step.stage}</strong>
                          <span>{step.detail}</span>
                        </div>
                      </li>
                    ))}
                  </ol>
                ) : (
                  <p className="timeline-empty">
                    Requirements, discovery, comparison, optimization and
                    validation events appear here after you run a plan.
                  </p>
                )}

                {aiMeta && (
                  <details className="tech-details">
                    <summary>
                      <Cpu size={14} strokeWidth={1.75} />
                      <span>Technical details · {aiMeta.model}</span>
                      <ChevronDown size={14} strokeWidth={1.75} />
                    </summary>
                    <div className="tech-body num">
                      <div>
                        <span>Source</span>
                        <strong>{aiMeta.source}</strong>
                      </div>
                      <div>
                        <span>Model</span>
                        <strong>{aiMeta.model}</strong>
                      </div>
                      {aiMeta.escalated && aiMeta.escalation_reason && (
                        <div>
                          <span>Escalation</span>
                          <strong>{aiMeta.escalation_reason}</strong>
                        </div>
                      )}
                      {(aiMeta.input_tokens > 0 ||
                        aiMeta.output_tokens > 0) && (
                        <>
                          <div>
                            <span>Tokens</span>
                            <strong>
                              {aiMeta.input_tokens.toLocaleString("en-IN")} in /{" "}
                              {aiMeta.output_tokens.toLocaleString("en-IN")} out
                            </strong>
                          </div>
                          <div>
                            <span>Latency</span>
                            <strong>{aiMeta.latency_ms} ms</strong>
                          </div>
                          <div>
                            <span>Est. cost</span>
                            <strong>${aiMeta.cost_usd.toFixed(5)}</strong>
                          </div>
                        </>
                      )}
                      {aiMeta.photo_discarded && (
                        <div>
                          <span>Privacy</span>
                          <strong>EXIF stripped & photo discarded</strong>
                        </div>
                      )}
                    </div>
                  </details>
                )}

                <div className="demo-clock num">
                  <Clock3 size={14} strokeWidth={1.75} />
                  <span>
                    Demo clock · 18 Dec 2026 · {clockIST(displayMinute)}
                  </span>
                </div>
              </section>
            </div>
          </div>
        )}
      </main>

      {/* Mobile floating glass navigation dock with safe-area padding */}
      <nav
        className={
          liveConfig?.enabled || shopifyConfig?.search_enabled
            ? "mobile-dock glass has-compare"
            : "mobile-dock glass"
        }
        aria-label="Mobile navigation"
      >
        {navItems.slice(0, 6).map(({ id, label, short, Icon }) => {
          const isActive = activeNavKey === id;
          return (
            <button
              key={id || "planner-m"}
              type="button"
              className={isActive ? "dock-item is-active" : "dock-item"}
              aria-label={label}
              aria-current={isActive ? "page" : undefined}
              onClick={() => {
                if (id === "Compare") {
                  setTab("");
                  setView("compare");
                } else if (id === "Search") {
                  setTab("");
                  setView("search");
                } else if (id === "Basket") {
                  setTab("");
                  setView("basket");
                } else if (id === "") {
                  setTab("");
                  setView("sandbox");
                } else {
                  panel(id);
                }
              }}
            >
              <Icon size={18} strokeWidth={1.75} />
              <span>{short}</span>
            </button>
          );
        })}
      </nav>

      {/* Frosted optical glass sheet for Edit, History, Merchants, Settings */}
      <dialog
        ref={dialog}
        className="sheet glass"
        aria-labelledby="sheet-title"
        onCancel={() => setTab("")}
        onClick={(e) => {
          if (e.target === dialog.current) setTab("");
        }}
      >
        <div className="sheet-head">
          <h2 id="sheet-title">{tab}</h2>
          <button
            type="button"
            className="icon-btn"
            aria-label="Close"
            onClick={() => setTab("")}
          >
            <X size={18} strokeWidth={1.75} />
          </button>
        </div>

        <div className="sheet-body">
          {tab === "Edit request" && (
            <form
              className="fields-grid"
              onSubmit={(e) => {
                e.preventDefault();
                setTab("");
                void work((seq) => send(a, "", form, seq, a), {
                  label: "Recalculating from structured constraints…",
                  keepPlan: a,
                });
              }}
            >
              <label>
                <span>Guests</span>
                <input
                  required
                  type="number"
                  min="1"
                  max="10000"
                  value={form.people || ""}
                  onChange={(e) =>
                    setForm({ ...form, people: +e.target.value })
                  }
                />
              </label>
              <label>
                <span>Budget in rupees</span>
                <input
                  required
                  type="number"
                  min="1"
                  value={form.budget / 100 || ""}
                  onChange={(e) =>
                    setForm({ ...form, budget: +e.target.value * 100 })
                  }
                />
              </label>
              <label>
                <span>Deliver before (IST)</span>
                <input
                  required
                  type="time"
                  value={clock24(form.deadline)}
                  onChange={(e) => {
                    const [h, m] = e.target.value.split(":").map(Number);
                    setForm({ ...form, deadline: h * 60 + m });
                  }}
                />
              </label>
              <div className="checkbox-row">
                {CATS.map((c) => (
                  <label key={c} className="check-pill">
                    <input
                      type="checkbox"
                      checked={form.categories.includes(c)}
                      onChange={(e) =>
                        setForm({
                          ...form,
                          categories: e.target.checked
                            ? [...form.categories, c]
                            : form.categories.filter((x) => x !== c),
                        })
                      }
                    />
                    <span>{CAT_LABELS[c]}</span>
                  </label>
                ))}
              </div>
              <button
                type="submit"
                className="btn-lime btn-full"
                disabled={!form.categories.length || isUpdating}
              >
                Recalculate plan
              </button>
            </form>
          )}

          {tab === "History" && (
            <div className="history-list">
              {!past.length && (
                <p className="sheet-empty">
                  No earlier plans in this browser session yet.
                </p>
              )}
              {past.map((h) => (
                <button
                  type="button"
                  className="history-entry num"
                  key={h.id}
                  onClick={() =>
                    void work(
                      async (seq) => {
                        const loaded = (await api("sessions/" + h.id)) as Data;
                        if (seq !== reqSeq.current) return;
                        setSession(loaded);
                        setRevDiff(null);
                        setSelectedMerchant(null);
                        localStorage.setItem("session", h.id);
                        setTab("");
                        setMsg("");
                      },
                      { label: "Loading saved session…" },
                    )
                  }
                >
                  <div>
                    <strong>{h.inputs.people || "?"} guests</strong>
                    <span>{h.status}</span>
                  </div>
                  <strong>{h.total ? money(h.total) : "Unpriced"}</strong>
                </button>
              ))}
            </div>
          )}

          {tab === "Merchants" && (
            <div className="merchants-list">
              {stores.map(([k, b]) => (
                <div className="merchant-card" key={k}>
                  <div className="merchant-card-head">
                    <h3>{b.name}</h3>
                    <span
                      className={
                        b.online ? "badge badge-teal num" : "badge badge-error"
                      }
                    >
                      {b.online ? `ETA ${clockIST(b.eta)}` : "Offline"}
                    </span>
                  </div>
                  <div className="offer-items num">
                    {Object.entries(b.items).map(([c, i]) => (
                      <div className="offer-item-row" key={c}>
                        <span>{i.name}</span>
                        <span>
                          {money(i.price)} · {i.stock} left
                        </span>
                      </div>
                    ))}
                  </div>
                  <div className="merchant-card-foot num">
                    <span>Flat delivery fee</span>
                    <strong>{money(b.fee)}</strong>
                  </div>
                </div>
              ))}
            </div>
          )}

          {tab === "Settings" && (
            <div className="settings-stack">
              <div className="settings-info">
                <strong>
                  {modeLabel} · {DISCLOSURE}
                </strong>
                <p>
                  Scenario changes replan the active request and clear any prior
                  approval. Each browser session has isolated inventory.
                </p>
              </div>
              {!d.controls && d.workshop_controls && !done && (
                <label className="token-field">
                  <span>
                    Workshop outage token (session-scoped, memory only)
                  </span>
                  <input
                    type="password"
                    value={workshopToken}
                    onChange={(e) => setWorkshopToken(e.target.value)}
                    placeholder="Enter workshop token to unlock outage controls"
                  />
                </label>
              )}
              {canRunControls ? (
                <fieldset className="controls-grid" disabled={isUpdating}>
                  <legend>Sandbox scenario controls</legend>
                  <button
                    type="button"
                    className="btn-glass"
                    onClick={() => control("stock")}
                  >
                    Sell out Garden Kitchen snacks
                  </button>
                  {stores.map(([k, b]) => (
                    <button
                      type="button"
                      className="btn-glass"
                      key={k}
                      onClick={() => control("outage", k)}
                    >
                      {b.online ? "Disconnect" : "Reconnect"} {b.name}
                    </button>
                  ))}
                  <button
                    type="button"
                    className="btn-glass"
                    onClick={() => control("advance")}
                  >
                    Advance 10 min & reprice
                  </button>
                  <button
                    type="button"
                    className="btn-glass"
                    onClick={() => control("reset")}
                  >
                    <RotateCcw size={15} strokeWidth={1.75} />
                    Reset fixture inventory & clock
                  </button>
                </fieldset>
              ) : (
                <p className="sheet-empty">
                  Demo controls are unavailable for this order (enter a workshop
                  token if hosted, or start a new session after checkout).
                </p>
              )}
            </div>
          )}
        </div>
      </dialog>
    </div>
  );
}
