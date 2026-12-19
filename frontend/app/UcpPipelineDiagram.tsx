"use client";
import { useEffect, useState } from "react";
import {
  CheckCircle2,
  Clock3,
  Cpu,
  Play,
  ShieldCheck,
  Store,
  Square,
} from "lucide-react";
import { money, type Data, type RevisionDiff } from "./diff";

type StageState = {
  id: string;
  label: string;
  actor: string;
  status: "done" | "pending" | "warn";
  detail: string;
};

export default function UcpPipelineDiagram({
  session,
  revDiff,
}: {
  session: Data;
  revDiff: RevisionDiff | null;
}) {
  const [replayIdx, setReplayIdx] = useState<number | null>(null);

  const events = session.events || [];
  const hasReq = events.some((e) => e.agent === "Requirements");
  const hasDisc = events.some((e) => e.agent === "Discovery");
  const hasVal = events.some((e) => e.agent === "Validation");
  const hasOpt = Boolean(session.plan);
  const approved =
    session.status === "approved" || session.status === "confirmed";
  const receiptCount = Object.keys(session.order?.receipts || {}).length;
  const rawSource = session.ai_meta?.source || "Gemini";
  const aiModel = session.ai_meta?.model
    ? rawSource.includes(session.ai_meta.model)
      ? rawSource
      : `${rawSource} (${session.ai_meta.model})`
    : session.mode === "local"
      ? "Local rules parser"
      : "Pending brief";

  const optDetail = session.plan
    ? revDiff?.breakdown
      ? `${money(session.plan.total)} · ${revDiff.breakdown}`
      : `${money(session.plan.total)} delivered across ${new Set(session.plan.lines.map((l) => l.merchant)).size} store(s)`
    : "Deterministic integer solver (pending plan)";

  const discEvent = [...events].reverse().find((e) => e.agent === "Discovery");
  const valEvent = [...events].reverse().find((e) => e.agent === "Validation");

  const stages: StageState[] = [
    {
      id: "intake",
      label: "1. Gemini intake",
      actor: session.ai_meta?.model ? session.ai_meta.model : "AI / Parser",
      status: hasReq ? "done" : "pending",
      detail: hasReq ? aiModel : "Waiting for procurement brief",
    },
    {
      id: "validation",
      label: "2. ADK / Validation",
      actor: "Schema & constraints",
      status: hasVal ? "done" : "pending",
      detail: valEvent ? valEvent.message : "Pending constraint check",
    },
    {
      id: "optimizer",
      label: "3. Deterministic optimizer",
      actor: "Pure math (no LLM)",
      status: hasOpt
        ? revDiff?.approvalInvalidated
          ? "warn"
          : "done"
        : "pending",
      detail: optDetail,
    },
    {
      id: "merchants",
      label: "4. Merchant discovery",
      actor: "3 UCP sandbox stores",
      status: hasDisc ? "done" : "pending",
      detail: discEvent ? discEvent.message : "Garden, Citrus, Cocoa pending",
    },
    {
      id: "approval",
      label: "5. Human approval",
      actor: "Explicit user action",
      status:
        receiptCount > 0 || approved
          ? "done"
          : revDiff?.approvalInvalidated
            ? "warn"
            : "pending",
      detail:
        receiptCount > 0
          ? "Approved before simulated checkout"
          : approved
            ? `Rev ${session.rev} approved`
            : revDiff?.approvalInvalidated
              ? "Prior approval cleared — re-approve"
              : "Awaiting explicit approval",
    },
    {
      id: "receipts",
      label: "6. Simulated receipts",
      actor: "Sandbox only",
      status: receiptCount > 0 ? "done" : "pending",
      detail:
        receiptCount > 0
          ? Object.values(session.order?.receipts || {}).join(", ")
          : "No real money or purchases",
    },
  ];

  const completedCount = stages.filter((s) => s.status === "done").length;

  useEffect(() => {
    if (replayIdx === null) return;
    if (replayIdx >= stages.length - 1) {
      const t = window.setTimeout(() => setReplayIdx(null), 900);
      return () => window.clearTimeout(t);
    }
    const t = window.setTimeout(
      () => setReplayIdx((i) => (i === null ? null : i + 1)),
      650,
    );
    return () => window.clearTimeout(t);
  }, [replayIdx, stages.length]);

  return (
    <section
      className="panel surface pipeline-panel"
      aria-label="Execution pipeline diagram"
    >
      <div className="pipeline-head">
        <div>
          <h2>How this plan was built</h2>
          <p className="muted">
            Actual recorded stages — AI handles language; deterministic code
            handles prices and math; humans approve checkout.
          </p>
        </div>
        {completedCount > 0 && (
          <button
            type="button"
            className="btn-glass btn-compact"
            onClick={() => setReplayIdx(replayIdx === null ? 0 : null)}
          >
            {replayIdx === null ? (
              <>
                <Play size={13} strokeWidth={1.8} />
                Replay recorded trace
              </>
            ) : (
              <>
                <Square size={13} strokeWidth={1.8} />
                Stop replay
              </>
            )}
          </button>
        )}
      </div>

      {replayIdx !== null && (
        <p className="pipeline-replay-banner" role="status">
          Replaying recorded events (step {replayIdx + 1} of {stages.length}) —
          no live requests sent.
        </p>
      )}

      <ol className="pipeline-track">
        {stages.map((st, idx) => {
          const activeReplay = replayIdx === idx;
          const Icon =
            idx === 0
              ? Cpu
              : idx === 3
                ? Store
                : idx === 4
                  ? ShieldCheck
                  : st.status === "done"
                    ? CheckCircle2
                    : Clock3;
          return (
            <li
              key={st.id}
              tabIndex={0}
              className={`pipeline-step is-${st.status}${activeReplay ? " is-replay-active" : ""}`}
            >
              <div className="pipeline-step-top">
                <Icon size={15} strokeWidth={1.8} aria-hidden="true" />
                <strong>{st.label}</strong>
              </div>
              <span className="pipeline-actor">{st.actor}</span>
              <p className="pipeline-detail">{st.detail}</p>
            </li>
          );
        })}
      </ol>
    </section>
  );
}
