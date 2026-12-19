"use client";
import { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import {
  AlertCircle,
  AlertTriangle,
  Check,
  CheckCircle2,
  Download,
  ExternalLink,
  Eye,
  RefreshCw,
  ShieldCheck,
  Store,
  X,
} from "lucide-react";
import { money, type Data } from "./diff";

export type UcpConfig = {
  enabled: boolean;
  inspector_enabled: boolean;
  ucp_version: string;
  ucp_sdk_version: string;
  platform_profile_url: string | null;
  merchants: { key: string; name: string; origin: string }[];
  pinned_schema_count: number;
};

type Exclusion = {
  item: string;
  category: string;
  reason: string;
};

type DiscoveryItem = {
  compatible: boolean;
  merchant_key: string;
  merchant_name: string;
  origin: string;
  status: string;
  negotiated_version: string | null;
  business_version: string | null;
  platform_version: string;
  service_endpoint: string | null;
  operations: Record<string, string>;
  platform_capabilities: string[];
  business_capabilities: string[];
  agreed_capabilities: string[];
  agreed_extensions: string[];
  agreed_payment_handlers: string[];
  exclusions: Exclusion[];
  validation_errors: string[];
  plain_summary: string;
  cached: boolean;
  profile?: Record<string, unknown> | null;
};

type CheckoutRec = {
  merchant_key: string;
  merchant_name: string;
  origin: string;
  endpoint?: string;
  plan_rev: number;
  checkout_id: string;
  status: string;
  expires_at?: string | null;
  currency: string;
  subtotal: number;
  fulfillment_fee: number;
  total: number;
  line_items: {
    id: string;
    item: { id: string; title: string; price: number };
    quantity: number;
    totals: { type: string; amount: number }[];
  }[];
  continue_url?: string | null;
  order?: { id: string; label?: string; permalink_url: string } | null;
  messages?: {
    type: string;
    code?: string;
    content: string;
    severity?: string;
  }[];
  reconciled: boolean;
  reconciliation_note: string;
  superseded?: boolean;
  last_operation?: string;
  error?: string;
};

type UcpSessionState = {
  session_id: string;
  plan_rev: number;
  sandbox_rev: number;
  ucp_version: string;
  discovery: Record<string, DiscoveryItem>;
  checkouts: Record<string, CheckoutRec>;
  history: {
    action: string;
    merchant_key: string;
    checkout_id: string;
    plan_rev: number;
    status: string;
    total?: number;
  }[];
  authoritative_subtotal: number;
  authoritative_fulfillment: number;
  authoritative_total: number;
  current_digest: string;
  earliest_expires_at: string | null;
  approval: {
    rev: number;
    digest: string;
    approved_at: string;
    expires_at: string | null;
    authoritative_total: number;
    merchant_ids: Record<string, string>;
    valid: boolean;
    invalid_reason: string;
  } | null;
  partial_outcome: {
    state: "none" | "complete" | "partial" | "failed";
    succeeded: {
      merchant_key: string;
      merchant_name: string;
      checkout_id: string;
      order?: { id: string; permalink_url: string };
      total?: number;
    }[];
    failed: {
      merchant_key: string;
      merchant_name: string;
      checkout_id: string;
      reason: string;
      continue_url?: string | null;
    }[];
    uncertain: {
      merchant_key: string;
      merchant_name: string;
      checkout_id: string;
      reason: string;
    }[];
    summary: string;
  };
};

type TraceEntry = {
  seq: number;
  timestamp: string;
  plan_rev: number;
  merchant_key: string;
  merchant_name: string;
  operation: string;
  method: string;
  origin: string;
  path: string;
  status_code: number | null;
  duration_ms: number;
  correlation_id: string;
  signature_status: string;
  validation_messages: string[];
  error: string;
  request_json: unknown;
  response_json: unknown;
};

type VerificationEvidence = {
  available: boolean;
  stale?: boolean;
  generated_at?: string;
  ucp_version?: string;
  ucp_sdk_version?: string;
  message?: string;
  runs?: {
    name: string;
    kind: string;
    ucp_release: string;
    repo?: string;
    commit?: string;
    date?: string;
    command?: string;
    passed: number;
    failed: number;
    errors?: number;
    skipped: number;
    scope?: string;
    build_id?: string;
    status: string;
    notes?: string;
  }[];
};

type PaymentsConfig = {
  razorpay_test_enabled: boolean;
  razorpay_live_enabled: boolean;
  credentials_configured: boolean;
  credentials_reason: string;
  webhook_configured: boolean;
  operator_required?: boolean;
  operator_authorized?: boolean;
  currency: string;
  lab_available: boolean;
  disclaimer: string;
  integration_label: string;
};

type PaymentAttempt = {
  attempt_id: string;
  session_id: string;
  plan_rev: number;
  state: string;
  amount_paise: number;
  currency: string;
  razorpay_order_id?: string | null;
  razorpay_payment_id?: string | null;
  receipt?: string | null;
  ucp_receipts?: Record<string, string> | null;
  failure_reason?: string | null;
  reconciliation_reason?: string | null;
  payment_method_label?: string | null;
  payment_captured?: boolean | null;
  created_at?: number;
  events?: { ts: number; stage: string; detail: string }[];
};

type InspectorTab =
  | "Discovery"
  | "Negotiation"
  | "Checkout"
  | "Messages"
  | "Payments"
  | "Verification";

declare global {
  interface Window {
    Razorpay?: new (options: Record<string, unknown>) => {
      open: () => void;
      on: (event: string, cb: (resp: Record<string, unknown>) => void) => void;
    };
  }
}

async function ucpApi(path: string, payload?: object) {
  const res = await fetch("/api/ucp/" + path, {
    method: payload ? "POST" : "GET",
    headers: payload ? { "Content-Type": "application/json" } : undefined,
    body: payload ? JSON.stringify(payload) : undefined,
  });
  const body = await res.json().catch(() => null);
  if (!res.ok) {
    throw Error(
      typeof body?.detail === "string"
        ? body.detail
        : `UCP request failed (HTTP ${res.status}).`,
    );
  }
  return body;
}

export default function UcpSandboxPanel({
  config,
  session,
  workshopToken = "",
  onOpenOperatorControls,
  onSandboxUpdated,
}: {
  config: UcpConfig;
  session: Data;
  workshopToken?: string;
  onOpenOperatorControls?: () => void;
  onSandboxUpdated: (next: Data) => void;
}) {
  const [ucp, setUcp] = useState<UcpSessionState | null>(null);
  const [traces, setTraces] = useState<TraceEntry[]>([]);
  const [evidence, setEvidence] = useState<VerificationEvidence | null>(null);
  const [payCfg, setPayCfg] = useState<PaymentsConfig | null>(null);
  const [payHistory, setPayHistory] = useState<PaymentAttempt[]>([]);
  const [lastAttempt, setLastAttempt] = useState<PaymentAttempt | null>(null);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [activeTab, setActiveTab] = useState<InspectorTab>("Discovery");
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const [err, setErr] = useState("");
  const [cmpRevA, setCmpRevA] = useState<string>("");
  const [cmpRevB, setCmpRevB] = useState<string>("");
  const closeBtnRef = useRef<HTMLButtonElement>(null);
  const latestSessionRef = useRef({ id: session.id, rev: session.rev });
  latestSessionRef.current = { id: session.id, rev: session.rev };

  async function loadUcpState() {
    try {
      const st = (await ucpApi(`sessions/${session.id}`)) as UcpSessionState;
      setUcp(st);
    } catch {
      // ignore initial empty state errors
    }
  }

  async function loadTracesAndEvidence() {
    if (!config.inspector_enabled) return;
    try {
      const [tr, ev] = await Promise.all([
        ucpApi(`sessions/${session.id}/traces`) as Promise<{
          traces: TraceEntry[];
        }>,
        ucpApi("verification") as Promise<VerificationEvidence>,
      ]);
      setTraces(tr.traces || []);
      setEvidence(ev);
    } catch {
      // ignore when inspector disabled
    }
  }

  function operatorHeaders(): Record<string, string> {
    const tok = workshopToken.trim();
    return tok ? { "X-SWARM-Workshop-Token": tok } : {};
  }

  async function loadPaymentInfo() {
    try {
      const [pc, ph] = await Promise.all([
        fetch("/api/payments/config", { headers: operatorHeaders() }).then(
          (r) => (r.ok ? (r.json() as Promise<PaymentsConfig>) : null),
        ),
        fetch(
          `/api/payments/history?session_id=${encodeURIComponent(session.id)}`,
        ).then((r) =>
          r.ok ? (r.json() as Promise<{ items: PaymentAttempt[] }>) : null,
        ),
      ]);
      if (pc) setPayCfg(pc);
      if (ph?.items) {
        setPayHistory(ph.items);
        if (ph.items[0]) setLastAttempt(ph.items[0]);
      }
    } catch {
      // ignore if payments route unavailable
    }
  }

  useEffect(() => {
    void loadUcpState();
    void loadPaymentInfo();
    if (drawerOpen) {
      void loadTracesAndEvidence();
    }
  }, [session.id, session.rev, workshopToken]);

  useEffect(() => {
    if (!drawerOpen) return;
    void loadTracesAndEvidence();
    void loadPaymentInfo();
    closeBtnRef.current?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setDrawerOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [drawerOpen]);

  async function runAction(fn: () => Promise<void>) {
    setBusy(true);
    setErr("");
    try {
      await fn();
      if (drawerOpen) await loadTracesAndEvidence();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  async function handleDiscover(force = false) {
    const reqSessionId = session.id;
    await runAction(async () => {
      const res = await ucpApi(`sessions/${reqSessionId}/discover`, {
        force_refresh: force,
      });
      if (latestSessionRef.current.id !== reqSessionId) return;
      const nextSandbox = res.sandbox_session as Data | undefined;
      if (nextSandbox && nextSandbox.rev < latestSessionRef.current.rev) {
        return;
      }
      const nextUcp = res.ucp as UcpSessionState | undefined;
      if (
        nextUcp &&
        typeof nextUcp.sandbox_rev === "number" &&
        nextUcp.sandbox_rev < latestSessionRef.current.rev
      ) {
        return;
      }
      if (nextUcp) setUcp(nextUcp);
      if (nextSandbox) onSandboxUpdated(nextSandbox);
      if (res.replan_note) setNote(res.replan_note);
    });
  }

  async function handlePrepare() {
    await runAction(async () => {
      const st = (await ucpApi(`sessions/${session.id}/prepare`, {
        rev: session.rev,
      })) as UcpSessionState;
      setUcp(st);
      setNote(
        `Prepared independent UCP merchant checkouts for Rev ${session.rev}. Review exact authoritative totals before approving.`,
      );
    });
  }

  async function handleRefresh() {
    await runAction(async () => {
      const st = (await ucpApi(
        `sessions/${session.id}/refresh`,
        {},
      )) as UcpSessionState;
      setUcp(st);
      setNote("Retrieved latest authoritative state from each merchant.");
    });
  }

  async function handleApprove() {
    if (!ucp?.current_digest) return;
    await runAction(async () => {
      const st = (await ucpApi(`sessions/${session.id}/approve`, {
        rev: session.rev,
        digest: ucp.current_digest,
      })) as UcpSessionState;
      setUcp(st);
      setNote(
        `Explicit approval bound to Rev ${session.rev} (${money(st.authoritative_total)} authoritative total).`,
      );
    });
  }

  async function loadRazorpayScript(): Promise<void> {
    if (window.Razorpay) return;
    await new Promise<void>((resolve, reject) => {
      const s = document.createElement("script");
      s.src = "https://checkout.razorpay.com/v1/checkout.js";
      s.onload = () => resolve();
      s.onerror = () =>
        reject(new Error("Could not load Razorpay Checkout script."));
      document.head.appendChild(s);
    });
  }

  async function handleRazorpayCheckout() {
    if (!ucp?.approval?.valid) return;
    await runAction(async () => {
      const ordRes = await fetch("/api/payments/razorpay/create-order", {
        method: "POST",
        headers: { "Content-Type": "application/json", ...operatorHeaders() },
        body: JSON.stringify({
          session_id: session.id,
          rev: session.rev,
          digest: ucp.approval!.digest,
        }),
      });
      const ordJson = await ordRes.json().catch(() => null);
      if (!ordRes.ok) {
        await loadUcpState();
        throw Error(
          ordJson?.detail ||
            `Could not create Razorpay Test order (HTTP ${ordRes.status}).`,
        );
      }
      const attempt = ordJson.attempt as PaymentAttempt;
      setLastAttempt(attempt);
      await loadRazorpayScript();
      if (!window.Razorpay) {
        throw Error("Razorpay Checkout unavailable.");
      }
      const rzp = new window.Razorpay({
        key: ordJson.key_id,
        order_id: ordJson.order_id,
        amount: ordJson.amount,
        currency: "INR",
        name: "SWARM · TEST MODE",
        description: `UCP sandbox procurement (Rev ${session.rev})`,
        handler: async (resp: Record<string, unknown>) => {
          setBusy(true);
          setErr("");
          try {
            const vr = await fetch("/api/payments/razorpay/verify", {
              method: "POST",
              headers: {
                "Content-Type": "application/json",
                ...operatorHeaders(),
              },
              body: JSON.stringify({
                attempt_id: attempt.attempt_id,
                outcome: "success",
                razorpay_payment_id: String(resp.razorpay_payment_id || ""),
                razorpay_order_id: String(resp.razorpay_order_id || ""),
                razorpay_signature: String(resp.razorpay_signature || ""),
              }),
            });
            const vj = await vr.json().catch(() => null);
            if (vj?.attempt) setLastAttempt(vj.attempt as PaymentAttempt);
            if (vj?.ucp_state) setUcp(vj.ucp_state as UcpSessionState);
            if (!vr.ok) {
              setErr(
                vj?.detail ||
                  vj?.attempt?.reconciliation_reason ||
                  "Payment verification requires review.",
              );
            } else {
              setNote(
                "Razorpay Test Mode payment verified and UCP sandbox checkouts completed.",
              );
            }
            await loadPaymentInfo();
          } catch (e) {
            setErr(e instanceof Error ? e.message : String(e));
          } finally {
            setBusy(false);
          }
        },
        modal: {
          ondismiss: async () => {
            try {
              const cr = await fetch("/api/payments/razorpay/verify", {
                method: "POST",
                headers: {
                  "Content-Type": "application/json",
                  ...operatorHeaders(),
                },
                body: JSON.stringify({
                  attempt_id: attempt.attempt_id,
                  outcome: "cancelled",
                }),
              });
              const cj = await cr.json().catch(() => null);
              if (cj?.attempt) setLastAttempt(cj.attempt as PaymentAttempt);
              setNote(
                "Checkout dismissed — no payment captured and no UCP order placed.",
              );
              await loadPaymentInfo();
            } catch {}
          },
        },
      });
      rzp.on("payment.failed", async (failResp: Record<string, unknown>) => {
        const eObj =
          (failResp?.error as Record<string, unknown> | undefined) || {};
        const reason = String(
          eObj.description || eObj.reason || "Test payment failed.",
        );
        setErr(`Razorpay Test payment failed: ${reason}`);
        try {
          const fr = await fetch("/api/payments/razorpay/verify", {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
              ...operatorHeaders(),
            },
            body: JSON.stringify({
              attempt_id: attempt.attempt_id,
              outcome: "failed",
              failure_reason: reason,
            }),
          });
          const fj = await fr.json().catch(() => null);
          if (fj?.attempt) setLastAttempt(fj.attempt as PaymentAttempt);
          await loadPaymentInfo();
        } catch {}
      });
      rzp.open();
    });
  }

  async function handleComplete(merchants?: string[]) {
    if (!ucp?.approval?.valid) return;
    await runAction(async () => {
      const st = (await ucpApi(`sessions/${session.id}/complete`, {
        rev: session.rev,
        digest: ucp.approval!.digest,
        payment_token: "success_token",
        ...(merchants ? { merchants } : {}),
      })) as UcpSessionState;
      setUcp(st);
      setNote(
        st.partial_outcome?.summary || "UCP checkout completion finished.",
      );
    });
  }

  async function handleCancelMerchant(k: string) {
    await runAction(async () => {
      const st = (await ucpApi(
        `sessions/${session.id}/cancel/${k}`,
        {},
      )) as UcpSessionState;
      setUcp(st);
      setNote(`Canceled checkout session for merchant ${k}.`);
    });
  }

  const discoveryList = Object.values(ucp?.discovery || {});
  const checkoutList = Object.values(ucp?.checkouts || {});
  const activeCheckouts = checkoutList.filter(
    (c) => !c.superseded && c.status !== "canceled",
  );
  const allReady =
    activeCheckouts.length > 0 &&
    ucp?.plan_rev === session.rev &&
    activeCheckouts.every(
      (c) => c.status === "ready_for_complete" && c.reconciled,
    );
  const allCompleted =
    activeCheckouts.length > 0 &&
    activeCheckouts.every((c) => c.status === "completed");
  const hasApprovedValid = Boolean(ucp?.approval?.valid);
  const canUseRazorpay = Boolean(
    payCfg?.razorpay_test_enabled &&
    payCfg?.credentials_configured &&
    (!payCfg?.operator_required || payCfg?.operator_authorized),
  );
  const rzpNeedsOperator = Boolean(
    payCfg?.razorpay_test_enabled &&
    payCfg?.credentials_configured &&
    payCfg?.operator_required &&
    !payCfg?.operator_authorized,
  );

  const distinctRevs = useMemo(() => {
    const s = new Set<number>();
    for (const t of traces) s.add(t.plan_rev);
    return Array.from(s).sort((a, b) => a - b);
  }, [traces]);

  return (
    <>
      <section
        className="panel surface ucp-sandbox-panel"
        aria-label="UCP sandbox checkout"
      >
        <div className="panel-head">
          <div>
            <div className="disclosure-chip">
              <ShieldCheck size={14} strokeWidth={1.75} />
              <span>
                UCP sandbox · Simulated merchants and payments · No real
                purchases
              </span>
            </div>
            <h2>UCP multi-merchant checkout</h2>
            <p className="sub">
              UCP {config.ucp_version} · Discover each merchant&apos;s{" "}
              <code>/.well-known/ucp</code>, negotiate capabilities, create
              separate merchant checkouts, and approve authoritative totals
              before simulated completion.
            </p>
          </div>
          {config.inspector_enabled && (
            <button
              type="button"
              className="btn-glass btn-compact"
              onClick={() => setDrawerOpen(true)}
            >
              <Eye size={15} strokeWidth={1.75} />
              Inspect UCP
            </button>
          )}
        </div>

        <div className="ucp-action-row">
          <button
            type="button"
            className="btn-glass btn-compact"
            disabled={busy}
            onClick={() => void handleDiscover(true)}
          >
            <RefreshCw size={14} strokeWidth={1.75} />
            Discover &amp; negotiate UCP
          </button>

          <button
            type="button"
            className="btn-glass btn-compact"
            disabled={busy || !session.plan || allCompleted}
            onClick={() => void handlePrepare()}
          >
            <Store size={14} strokeWidth={1.75} />
            {activeCheckouts.length && ucp?.plan_rev !== session.rev
              ? `Update UCP checkouts (Rev ${session.rev})`
              : "Prepare UCP checkouts"}
          </button>

          {activeCheckouts.length > 0 && (
            <button
              type="button"
              className="btn-glass btn-compact"
              disabled={busy}
              onClick={() => void handleRefresh()}
            >
              Retrieve state
            </button>
          )}

          {allReady && !hasApprovedValid && !allCompleted && (
            <button
              type="button"
              className="btn-lime btn-compact"
              disabled={busy}
              onClick={() => void handleApprove()}
            >
              <ShieldCheck size={15} strokeWidth={1.75} />
              Approve UCP checkouts ({money(ucp!.authoritative_total)})
            </button>
          )}

          {hasApprovedValid && !allCompleted && canUseRazorpay && (
            <button
              type="button"
              className="btn-lime btn-compact"
              disabled={busy}
              onClick={() => void handleRazorpayCheckout()}
            >
              <ShieldCheck size={15} strokeWidth={1.75} />
              Pay {money(ucp!.authoritative_total)} with Razorpay — Test Mode
            </button>
          )}

          {hasApprovedValid && !allCompleted && !canUseRazorpay && (
            <button
              type="button"
              className="btn-lime btn-compact"
              disabled={busy}
              onClick={() => void handleComplete()}
            >
              <CheckCircle2 size={15} strokeWidth={1.75} />
              Complete UCP checkouts
            </button>
          )}
        </div>

        {canUseRazorpay && (
          <p className="sub rzp-disclaimer">{payCfg?.disclaimer}</p>
        )}

        {rzpNeedsOperator && (
          <p className="sub rzp-disclaimer">
            Razorpay Test Mode is enabled for authorized demo operators.{" "}
            {onOpenOperatorControls && (
              <button
                type="button"
                className="inline-link"
                onClick={onOpenOperatorControls}
              >
                Unlock in Demo controls
              </button>
            )}
          </p>
        )}

        {lastAttempt && (
          <div
            className={
              lastAttempt.state === "COMPLETED"
                ? "notice-inline rzp-status-ok"
                : lastAttempt.state === "RECONCILIATION_REQUIRED" ||
                    lastAttempt.state === "PARTIALLY_COMPLETED"
                  ? "notice-inline is-warn"
                  : lastAttempt.state === "PAYMENT_FAILED"
                    ? "notice-inline is-err"
                    : "notice-inline"
            }
            role="status"
          >
            {lastAttempt.state === "COMPLETED" ? (
              <CheckCircle2 size={15} strokeWidth={1.75} />
            ) : (
              <AlertTriangle size={15} strokeWidth={1.75} />
            )}
            <div className="rzp-status-body">
              <strong>
                {lastAttempt.state === "COMPLETED"
                  ? `Razorpay Test payment verified · ${money(lastAttempt.amount_paise)}`
                  : lastAttempt.state === "RECONCILIATION_REQUIRED"
                    ? "Reconciliation required — UCP completion blocked"
                    : `Payment state: ${lastAttempt.state.replaceAll("_", " ")}`}
              </strong>
              <span>
                {lastAttempt.reconciliation_reason ||
                  lastAttempt.failure_reason ||
                  (lastAttempt.razorpay_payment_id
                    ? `Payment ref ${lastAttempt.razorpay_payment_id} · Order ${lastAttempt.razorpay_order_id}`
                    : lastAttempt.razorpay_order_id
                      ? `Order ${lastAttempt.razorpay_order_id}`
                      : "")}
              </span>
              {lastAttempt.attempt_id && (
                <a
                  className="inline-link"
                  href={`/api/payments/receipt/${encodeURIComponent(lastAttempt.attempt_id)}`}
                >
                  <Download size={12} /> Download test receipt
                </a>
              )}
            </div>
          </div>
        )}

        {err && (
          <div className="notice-inline is-err" role="alert">
            <AlertCircle size={15} strokeWidth={1.75} />
            <span>{err}</span>
          </div>
        )}

        {note && !err && (
          <div className="notice-inline" role="status" aria-live="polite">
            <Check size={15} strokeWidth={1.75} />
            <span>{note}</span>
          </div>
        )}

        {ucp?.approval && !ucp.approval.valid && (
          <div className="notice-inline is-warn" role="status">
            <AlertTriangle size={15} strokeWidth={1.75} />
            <span>Approval invalidated: {ucp.approval.invalid_reason}</span>
          </div>
        )}

        {discoveryList.length > 0 && (
          <div className="ucp-merchants-strip">
            {discoveryList.map((d) => (
              <div className="ucp-mini-card" key={d.merchant_key}>
                <div className="ucp-mini-top">
                  <strong>{d.merchant_name}</strong>
                  <span
                    className={
                      d.compatible ? "badge badge-teal" : "badge badge-warn"
                    }
                  >
                    {d.compatible
                      ? `UCP ${d.negotiated_version}`
                      : d.status.replace("_", " ")}
                  </span>
                </div>
                <p className="sub">{d.plain_summary}</p>
              </div>
            ))}
          </div>
        )}

        {checkoutList.length > 0 && (
          <div className="ucp-checkouts-list num">
            {checkoutList.map((c) => (
              <div
                className={`ucp-chk-row ${c.superseded || c.status === "canceled" ? "is-muted" : ""}`}
                key={c.merchant_key}
              >
                <div>
                  <strong>
                    {c.merchant_name} · <code>{c.checkout_id || "—"}</code>
                  </strong>
                  <span className="sub">
                    Rev {c.plan_rev} · Items {money(c.subtotal)} + Delivery{" "}
                    {money(c.fulfillment_fee)} ={" "}
                    <strong>{money(c.total)}</strong>
                  </span>
                  {c.reconciliation_note && (
                    <span className="sub">{c.reconciliation_note}</span>
                  )}
                  {c.order && (
                    <span className="ucp-receipt-chip">
                      Receipt <code>{c.order.id}</code>{" "}
                      <a
                        href={`/api/ucp/sessions/${session.id}/orders/${c.merchant_key}/${c.order.id}`}
                        target="_blank"
                        rel="noreferrer"
                      >
                        View simulated order
                        <ExternalLink size={11} strokeWidth={1.75} />
                      </a>
                    </span>
                  )}
                  {c.continue_url && c.status === "requires_escalation" && (
                    <span className="ucp-receipt-chip">
                      <a
                        href={`/api/ucp/sessions/${session.id}/continue/${c.merchant_key}/${c.checkout_id}`}
                        target="_blank"
                        rel="noreferrer"
                      >
                        Open continuation page
                        <ExternalLink size={11} strokeWidth={1.75} />
                      </a>
                    </span>
                  )}
                </div>
                <div className="ucp-chk-right">
                  <span
                    className={
                      c.status === "completed"
                        ? "badge badge-lime"
                        : c.status === "ready_for_complete"
                          ? "badge badge-teal"
                          : "badge badge-warn"
                    }
                  >
                    {c.superseded ? `superseded (${c.status})` : c.status}
                  </span>
                  {!c.superseded &&
                    c.status !== "completed" &&
                    c.status !== "canceled" && (
                      <button
                        type="button"
                        className="link-btn"
                        disabled={busy}
                        onClick={() =>
                          void handleCancelMerchant(c.merchant_key)
                        }
                      >
                        Cancel
                      </button>
                    )}
                </div>
              </div>
            ))}
          </div>
        )}

        {ucp?.partial_outcome && ucp.partial_outcome.state === "partial" && (
          <div className="notice-inline is-warn" role="alert">
            <AlertTriangle size={16} strokeWidth={1.75} />
            <div>
              <strong>Partial merchant completion</strong>
              <p>{ucp.partial_outcome.summary}</p>
              <button
                type="button"
                className="btn-glass btn-compact"
                disabled={busy}
                onClick={() =>
                  void handleComplete([
                    ...ucp.partial_outcome.failed.map((f) => f.merchant_key),
                    ...ucp.partial_outcome.uncertain.map((u) => u.merchant_key),
                  ])
                }
              >
                Retry uncompleted merchants only
              </button>
            </div>
          </div>
        )}
      </section>

      {/* Interactive "Inspect UCP" Frosted-Glass Side Panel (portaled to body above sticky nav) */}
      {drawerOpen &&
        config.inspector_enabled &&
        typeof document !== "undefined" &&
        createPortal(
          <div
            className="ucp-drawer-backdrop"
            onClick={(e) => {
              if (e.target === e.currentTarget) setDrawerOpen(false);
            }}
          >
            <aside
              className="ucp-drawer glass"
              role="dialog"
              aria-modal="false"
              aria-label="Inspect UCP protocol traffic"
            >
              <div className="ucp-drawer-head">
                <div>
                  <span className="badge badge-teal">
                    UCP {config.ucp_version} · Read-only inspector
                  </span>
                  <h2>UCP Protocol Inspector</h2>
                </div>
                <button
                  ref={closeBtnRef}
                  type="button"
                  className="icon-btn"
                  aria-label="Close UCP inspector"
                  onClick={() => setDrawerOpen(false)}
                >
                  <X size={18} strokeWidth={1.75} />
                </button>
              </div>

              <div className="ucp-drawer-tabs" role="tablist">
                {(
                  [
                    "Discovery",
                    "Negotiation",
                    "Checkout",
                    "Messages",
                    "Payments",
                    "Verification",
                  ] as InspectorTab[]
                ).map((t) => (
                  <button
                    key={t}
                    type="button"
                    role="tab"
                    aria-selected={activeTab === t}
                    className={
                      activeTab === t ? "ucp-tab is-active" : "ucp-tab"
                    }
                    onClick={() => setActiveTab(t)}
                  >
                    {t}
                  </button>
                ))}
              </div>

              <div className="ucp-drawer-body">
                {activeTab === "Discovery" && (
                  <div className="ucp-view-stack">
                    <p className="sub">
                      SWARM fetches each business&apos;s{" "}
                      <code>/.well-known/ucp</code> over HTTP(S), validates it
                      against the pinned {config.ucp_version} JSON Schema &amp;
                      ucp-sdk, and resolves REST endpoints from the advertised
                      service map.
                    </p>
                    {!discoveryList.length ? (
                      <p className="sub">
                        Select <strong>Discover &amp; negotiate UCP</strong> to
                        fetch live merchant profiles.
                      </p>
                    ) : (
                      discoveryList.map((d) => (
                        <div className="ucp-insp-card" key={d.merchant_key}>
                          <div className="ucp-mini-top">
                            <strong>{d.merchant_name}</strong>
                            <span
                              className={
                                d.compatible
                                  ? "badge badge-teal"
                                  : "badge badge-warn"
                              }
                            >
                              {d.status}
                            </span>
                          </div>
                          <p className="sub">{d.plain_summary}</p>
                          <dl className="ucp-kv num">
                            <dt>Origin</dt>
                            <dd>{d.origin}</dd>
                            <dt>Release</dt>
                            <dd>{d.business_version || "unknown"}</dd>
                            <dt>REST endpoint</dt>
                            <dd>{d.service_endpoint || "none"}</dd>
                            <dt>Cache</dt>
                            <dd>
                              {d.cached ? "Cache hit" : "Live HTTP fetch"}
                            </dd>
                            <dt>Validation</dt>
                            <dd>
                              {d.validation_errors.length === 0
                                ? "Passed pinned 2026-08-25 schema"
                                : `${d.validation_errors.length} error(s)`}
                            </dd>
                          </dl>
                          {d.profile && (
                            <details className="ucp-json-fold">
                              <summary>
                                Technical details · Profile JSON
                              </summary>
                              <pre>{JSON.stringify(d.profile, null, 2)}</pre>
                            </details>
                          )}
                        </div>
                      ))
                    )}
                  </div>
                )}

                {activeTab === "Negotiation" && (
                  <div className="ucp-view-stack">
                    <p className="sub">
                      SWARM intersects its platform profile (
                      <code>{config.ucp_version}</code>) with each business,
                      prunes extensions whose parent capabilities are missing,
                      and requires a mutually supported sandbox payment handler.
                    </p>
                    {discoveryList.map((d) => (
                      <div className="ucp-insp-card" key={d.merchant_key}>
                        <div className="ucp-mini-top">
                          <strong>{d.merchant_name}</strong>
                          <span
                            className={
                              d.compatible
                                ? "badge badge-teal"
                                : "badge badge-warn"
                            }
                          >
                            {d.compatible ? "Compatible" : "Excluded"}
                          </span>
                        </div>
                        <p className="sub">{d.plain_summary}</p>
                        <dl className="ucp-kv">
                          <dt>SWARM supports</dt>
                          <dd>{d.platform_capabilities.join(", ") || "—"}</dd>
                          <dt>Business advertises</dt>
                          <dd>{d.business_capabilities.join(", ") || "—"}</dd>
                          <dt>Agreed capabilities</dt>
                          <dd>
                            {[
                              ...d.agreed_capabilities,
                              ...d.agreed_extensions,
                            ].join(", ") || "None"}
                          </dd>
                          <dt>Payment handlers</dt>
                          <dd>
                            {d.agreed_payment_handlers.join(", ") || "None"}
                          </dd>
                        </dl>
                        {d.exclusions.length > 0 && (
                          <ul className="ucp-exclusions">
                            {d.exclusions.map((ex, i) => (
                              <li key={i}>
                                <strong>{ex.item}</strong> ({ex.category}):{" "}
                                {ex.reason}
                              </li>
                            ))}
                          </ul>
                        )}
                      </div>
                    ))}
                  </div>
                )}

                {activeTab === "Checkout" && (
                  <div className="ucp-view-stack">
                    <p className="sub">
                      Each merchant owns an independent UCP checkout session.
                      Delivery fees are counted once per merchant, and
                      completion only executes after fresh human approval bound
                      to revision, IDs, amounts, and expiry.
                    </p>
                    {ucp && activeCheckouts.length > 0 && (
                      <div className="ucp-insp-card num">
                        <strong>Authoritative multi-merchant summary</strong>
                        <dl className="ucp-kv">
                          <dt>Plan revision</dt>
                          <dd>Rev {ucp.plan_rev}</dd>
                          <dt>Items subtotal</dt>
                          <dd>{money(ucp.authoritative_subtotal)}</dd>
                          <dt>Delivery fees</dt>
                          <dd>{money(ucp.authoritative_fulfillment)}</dd>
                          <dt>Authoritative total</dt>
                          <dd>
                            <strong>{money(ucp.authoritative_total)}</strong>
                          </dd>
                          <dt>Approval</dt>
                          <dd>
                            {ucp.approval?.valid
                              ? `Approved at ${ucp.approval.approved_at}`
                              : ucp.approval?.invalid_reason ||
                                "Awaiting human approval"}
                          </dd>
                        </dl>
                      </div>
                    )}
                    {checkoutList.map((c) => (
                      <div className="ucp-insp-card num" key={c.merchant_key}>
                        <div className="ucp-mini-top">
                          <strong>{c.merchant_name}</strong>
                          <span className="badge badge-soft">{c.status}</span>
                        </div>
                        <p className="sub">{c.reconciliation_note}</p>
                        <dl className="ucp-kv">
                          <dt>Checkout ID</dt>
                          <dd>
                            <code>{c.checkout_id || "—"}</code>
                          </dd>
                          <dt>Items / Delivery / Total</dt>
                          <dd>
                            {money(c.subtotal)} + {money(c.fulfillment_fee)} ={" "}
                            <strong>{money(c.total)}</strong>
                          </dd>
                          <dt>Expires</dt>
                          <dd>{c.expires_at || "—"}</dd>
                          <dt>Receipt</dt>
                          <dd>{c.order ? c.order.id : "Not completed"}</dd>
                        </dl>
                      </div>
                    ))}
                  </div>
                )}

                {activeTab === "Messages" && (
                  <div className="ucp-view-stack">
                    <div className="ucp-msg-toolbar">
                      <p className="sub">
                        Server-redacted HTTP traffic (secrets, tokens, cookies,
                        signatures, and PII stripped server-side). Read-only —
                        no write replay.
                      </p>
                      <a
                        className="btn-glass btn-compact"
                        href={`/api/ucp/sessions/${session.id}/traces/export`}
                        download
                      >
                        <Download size={14} strokeWidth={1.75} />
                        Download JSON
                      </a>
                    </div>

                    {distinctRevs.length >= 2 && (
                      <div className="ucp-rev-compare">
                        <label>
                          Compare Rev
                          <select
                            aria-label="Compare revision A"
                            value={cmpRevA || String(distinctRevs[0])}
                            onChange={(e) => setCmpRevA(e.target.value)}
                          >
                            {distinctRevs.map((r) => (
                              <option key={r} value={String(r)}>
                                Rev {r}
                              </option>
                            ))}
                          </select>
                        </label>
                        <span>vs</span>
                        <label>
                          Rev
                          <select
                            aria-label="Compare revision B"
                            value={
                              cmpRevB ||
                              String(distinctRevs[distinctRevs.length - 1])
                            }
                            onChange={(e) => setCmpRevB(e.target.value)}
                          >
                            {distinctRevs.map((r) => (
                              <option key={r} value={String(r)}>
                                Rev {r}
                              </option>
                            ))}
                          </select>
                        </label>
                        <p className="sub num">
                          Rev {cmpRevA || distinctRevs[0]}:{" "}
                          {
                            traces.filter(
                              (t) =>
                                t.plan_rev ===
                                Number(cmpRevA || distinctRevs[0]),
                            ).length
                          }{" "}
                          calls · Rev{" "}
                          {cmpRevB || distinctRevs[distinctRevs.length - 1]}:{" "}
                          {
                            traces.filter(
                              (t) =>
                                t.plan_rev ===
                                Number(
                                  cmpRevB ||
                                    distinctRevs[distinctRevs.length - 1],
                                ),
                            ).length
                          }{" "}
                          calls
                        </p>
                      </div>
                    )}

                    {!traces.length ? (
                      <p className="sub">No protocol messages recorded yet.</p>
                    ) : (
                      traces.map((t) => (
                        <div className="ucp-insp-card num" key={t.seq}>
                          <div className="ucp-mini-top">
                            <strong>
                              {t.method} {t.path}
                            </strong>
                            <span
                              className={
                                t.status_code && t.status_code < 300
                                  ? "badge badge-teal"
                                  : "badge badge-warn"
                              }
                            >
                              {t.status_code ?? "ERR"} · {t.duration_ms} ms
                            </span>
                          </div>
                          <span className="sub">
                            {t.merchant_name} · {t.operation} · Rev {t.plan_rev}{" "}
                            · {t.timestamp}
                          </span>
                          <span className="sub">
                            Correlation: <code>{t.correlation_id}</code>
                            {t.signature_status
                              ? ` · ${t.signature_status}`
                              : ""}
                          </span>
                          {t.validation_messages.length > 0 && (
                            <span className="sub">
                              Validation: {t.validation_messages.join(" · ")}
                            </span>
                          )}
                          <details className="ucp-json-fold">
                            <summary>
                              Technical details · Sanitized JSON
                            </summary>
                            <pre>
                              {JSON.stringify(
                                {
                                  request: t.request_json,
                                  response: t.response_json,
                                },
                                null,
                                2,
                              )}
                            </pre>
                          </details>
                        </div>
                      ))
                    )}
                  </div>
                )}

                {activeTab === "Payments" && (
                  <div className="ucp-view-stack">
                    <div className="ucp-insp-card">
                      <div className="ucp-mini-top">
                        <strong>Razorpay Test Mode status</strong>
                        <span
                          className={
                            payCfg?.razorpay_test_enabled &&
                            payCfg?.credentials_configured
                              ? "badge badge-teal"
                              : "badge badge-warn"
                          }
                        >
                          {canUseRazorpay
                            ? "Test Mode active"
                            : rzpNeedsOperator
                              ? "Operator unlock required"
                              : "Disabled / awaiting keys"}
                        </span>
                      </div>
                      <span className="sub">
                        {payCfg?.integration_label ||
                          "SWARM-managed Razorpay Test Mode coordinating UCP sandbox checkouts"}
                      </span>
                      {rzpNeedsOperator && (
                        <span className="sub">
                          Enter the demo operator token in Demo controls to
                          create Razorpay Test Mode orders. Standard sandbox
                          checkout remains open for judges.
                        </span>
                      )}
                      <span className="sub">
                        Live Mode: permanently blocked (real-money payments
                        disabled).
                      </span>
                    </div>
                    {!payHistory.length ? (
                      <p className="sub">
                        No Razorpay Test Mode transactions recorded for this
                        session yet.
                      </p>
                    ) : (
                      payHistory.map((item) => (
                        <div
                          className="ucp-insp-card num"
                          key={item.attempt_id}
                        >
                          <div className="ucp-mini-top">
                            <strong>
                              {money(item.amount_paise)} ·{" "}
                              {item.state.replaceAll("_", " ")}
                            </strong>
                            <span className="badge badge-teal">
                              Rev {item.plan_rev}
                            </span>
                          </div>
                          <span className="sub">
                            Attempt: <code>{item.attempt_id}</code>
                            {item.razorpay_order_id
                              ? ` · Order ${item.razorpay_order_id}`
                              : ""}
                            {item.razorpay_payment_id
                              ? ` · Payment ${item.razorpay_payment_id}`
                              : ""}
                          </span>
                          {(item.events || []).length > 0 && (
                            <ul className="ucp-exclusions">
                              {(item.events || []).map((ev, idx) => (
                                <li key={idx}>
                                  {ev.stage}: {ev.detail}
                                </li>
                              ))}
                            </ul>
                          )}
                          <a
                            className="inline-link"
                            href={`/api/payments/receipt/${encodeURIComponent(item.attempt_id)}`}
                          >
                            <Download size={12} /> Download sandbox receipt
                          </a>
                        </div>
                      ))
                    )}
                  </div>
                )}

                {activeTab === "Verification" && (
                  <div className="ucp-view-stack">
                    <p className="sub">
                      Recorded official conformance suite and independent
                      interoperability evidence. Unavailable or stale runs are
                      explicitly marked.
                    </p>
                    {!evidence?.available ? (
                      <div className="notice-inline is-warn">
                        <AlertTriangle size={15} strokeWidth={1.75} />
                        <span>
                          {evidence?.message ||
                            "Conformance & interoperability evidence unavailable."}
                        </span>
                      </div>
                    ) : (
                      <>
                        {evidence.stale && (
                          <div className="notice-inline is-warn" role="status">
                            <AlertTriangle size={15} strokeWidth={1.75} />
                            <span>
                              Historical verification evidence — code changed
                              since these runs were executed.
                            </span>
                          </div>
                        )}
                        <div className="ucp-insp-card num">
                          <strong>
                            Target Release: UCP {evidence.ucp_version} (ucp-sdk{" "}
                            {evidence.ucp_sdk_version})
                          </strong>
                          <span className="sub">
                            Recorded: {evidence.generated_at}
                          </span>
                        </div>
                        {(evidence.runs || []).map((run, idx) => (
                          <div className="ucp-insp-card num" key={idx}>
                            <div className="ucp-mini-top">
                              <strong>{run.name}</strong>
                              <span
                                className={
                                  run.failed === 0 && (run.errors ?? 0) === 0
                                    ? "badge badge-teal"
                                    : "badge badge-warn"
                                }
                              >
                                {run.passed} pass · {run.failed} fail ·{" "}
                                {run.errors ?? 0} err · {run.skipped} skip
                              </span>
                            </div>
                            <span className="sub">
                              Kind: {run.kind}
                              {run.scope ? ` · Scope: ${run.scope}` : ""} ·
                              Release: {run.ucp_release}
                              {run.commit
                                ? ` · Commit ${run.commit.slice(0, 12)}`
                                : ""}
                              {run.build_id ? ` · Build ${run.build_id}` : ""}
                              {run.date ? ` · ${run.date}` : ""}
                            </span>
                            {run.notes && <p className="sub">{run.notes}</p>}
                          </div>
                        ))}
                      </>
                    )}
                  </div>
                )}
              </div>
            </aside>
          </div>,
          document.body,
        )}
    </>
  );
}
