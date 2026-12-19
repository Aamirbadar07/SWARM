export type Input = {
  people: number;
  budget: number;
  deadline: number;
  categories: string[];
  vegetarian: boolean;
};

export type Book = {
  name: string;
  eta: number;
  fee: number;
  online: boolean;
  items: Record<string, { stock: number; price: number; name: string }>;
};

export type Line = {
  merchant: string;
  category: string;
  qty: number;
  price: number;
  sku: string;
  name: string;
};

export type Plan = {
  lines: Line[];
  used?: string[];
  total: number;
  over: number;
  fees: number;
  baseline: number | null;
  singles: Record<string, number | null>;
  eta: number;
  digest: string;
  expires: number;
};

export type PendingConfirmation = {
  draft: Input;
  inferred: string[];
  substitution_note: string;
  items_extracted: {
    raw_name: string;
    category: string;
    qty: number | null;
    unit: string;
  }[];
  from_photo: boolean;
};

export type PlanDiff = {
  prev_total: number;
  new_total: number;
  delta: number;
  prev_stores: string[];
  new_stores: string[];
  approval_invalidated: boolean;
};

export type AiMeta = {
  source: string;
  model: string;
  escalated: boolean;
  escalation_reason: string;
  input_tokens: number;
  output_tokens: number;
  latency_ms: number;
  cost_usd: number;
  photo_discarded?: boolean;
};

export type EventEntry = {
  id: number;
  agent: string;
  message: string;
  at: number;
  meta?: AiMeta;
};

export type Data = {
  id: string;
  rev: number;
  inputs: Partial<Input>;
  plan: Plan | null;
  books: Record<string, Book>;
  events: EventEntry[];
  status: string;
  error: string;
  mode: string;
  run: string;
  controls: boolean;
  workshop_controls?: boolean;
  minute: number;
  order: null | { receipts: Record<string, string> };
  messages: { message: string }[];
  pending_confirmation?: PendingConfirmation | null;
  plan_diff?: PlanDiff | null;
  explanation?: string;
  ai_meta?: AiMeta | null;
};

export type CategoryChange = {
  category: string;
  label: string;
  pluralLower: string;
  prevCost: number;
  nextCost: number;
  costDelta: number;
  prevQty: number;
  nextQty: number;
  prevMerchants: string[];
  nextMerchants: string[];
  switchedMerchant: boolean;
  droppedReason: string | null;
  changed: boolean;
};

export type RevisionDiff = {
  prevRev: number;
  nextRev: number;
  prevTotal: number;
  nextTotal: number;
  totalDelta: number;
  prevFees: number;
  nextFees: number;
  feeDelta: number;
  prevStoreCount: number;
  nextStoreCount: number;
  prevEta: number;
  nextEta: number;
  etaDeltaMin: number;
  approvalInvalidated: boolean;
  changes: CategoryChange[];
  changedCategories: string[];
  anchorCategory: string | null;
  merchantSummary: string | null;
  explanation: string;
  breakdown: string;
};

const ITEM_PLURALS: Record<string, [string, string]> = {
  snack: ["Samosas", "samosas"],
  beverage: ["Lime coolers", "lime coolers"],
  dessert: ["Brownies", "brownies"],
};

export function money(paise: number): string {
  const rupees = paise / 100;
  return (
    "₹" +
    rupees.toLocaleString("en-IN", {
      maximumFractionDigits: Number.isInteger(rupees) ? 0 : 2,
    })
  );
}

export function signedMoney(deltaPaise: number): string {
  if (deltaPaise === 0) return "₹0";
  return (deltaPaise > 0 ? "+" : "−") + money(Math.abs(deltaPaise));
}

export function clock24(minutes: number): string {
  const h = Math.floor(minutes / 60) % 24;
  const m = minutes % 60;
  return String(h).padStart(2, "0") + ":" + String(m).padStart(2, "0");
}

export function clockIST(minutes: number, withZone = true): string {
  const h24 = Math.floor(minutes / 60) % 24;
  const m = minutes % 60;
  const suffix = h24 >= 12 ? "PM" : "AM";
  const h12 = h24 % 12 || 12;
  const core = `${h12}:${String(m).padStart(2, "0")} ${suffix}`;
  return withZone ? `${core} IST` : core;
}

export function storeNames(ids: string[], books: Record<string, Book>): string {
  return ids.map((id) => books[id]?.name ?? id).join(" + ");
}

export function singleStoreReason(
  book: Book,
  inputs: Partial<Input>,
  minute: number,
): string {
  if (!book.online) return "Store offline";
  if (inputs.deadline && book.eta >= inputs.deadline) {
    return `Misses ${clockIST(inputs.deadline)} deadline (arrives ${clockIST(book.eta, false)})`;
  }
  if (book.eta <= minute) {
    return `Delivery window passed (${clockIST(book.eta)})`;
  }
  return "Insufficient stock for full order";
}

export function formatTimesIST(text: string): string {
  return text.replace(/\b(\d{1,2}):(\d{2})\s*IST\b/g, (_, hStr, mStr) => {
    const h = Number(hStr);
    const m = Number(mStr);
    if (Number.isNaN(h) || Number.isNaN(m) || h > 23 || m > 59)
      return `${hStr}:${mStr} IST`;
    return clockIST(h * 60 + m);
  });
}

export function bestSingleStore(
  plan: Plan,
  books: Record<string, Book>,
): { id: string; name: string; total: number } | null {
  if (typeof plan.baseline !== "number") return null;
  let best: { id: string; name: string; total: number } | null = null;
  for (const [id, total] of Object.entries(plan.singles)) {
    if (typeof total !== "number") continue;
    if (!best || total < best.total) {
      best = { id, name: books[id]?.name ?? id, total };
    }
  }
  return best;
}

export function computeRevisionDiff(
  prev: Data,
  next: Data,
): RevisionDiff | null {
  if (!prev.plan || !next.plan || prev.rev === next.rev) return null;

  const prevPlan = prev.plan;
  const nextPlan = next.plan;
  const totalDelta = nextPlan.total - prevPlan.total;
  const feeDelta = nextPlan.fees - prevPlan.fees;
  const etaDeltaMin = nextPlan.eta - prevPlan.eta;
  const prevStoreCount = new Set(prevPlan.lines.map((l) => l.merchant)).size;
  const nextStoreCount = new Set(nextPlan.lines.map((l) => l.merchant)).size;
  const approvalInvalidated =
    prev.status === "approved" || !!next.plan_diff?.approval_invalidated;

  const allCats = ["snack", "beverage", "dessert"].filter(
    (c) =>
      prevPlan.lines.some((l) => l.category === c) ||
      nextPlan.lines.some((l) => l.category === c),
  );

  const changes: CategoryChange[] = allCats.map((category) => {
    const pLines = prevPlan.lines.filter((l) => l.category === category);
    const nLines = nextPlan.lines.filter((l) => l.category === category);
    const prevCost = pLines.reduce((s, l) => s + l.qty * l.price, 0);
    const nextCost = nLines.reduce((s, l) => s + l.qty * l.price, 0);
    const prevQty = pLines.reduce((s, l) => s + l.qty, 0);
    const nextQty = nLines.reduce((s, l) => s + l.qty, 0);
    const prevMerchants = [...new Set(pLines.map((l) => l.merchant))];
    const nextMerchants = [...new Set(nLines.map((l) => l.merchant))];
    const switchedMerchant =
      prevMerchants.join(",") !== nextMerchants.join(",");
    const costDelta = nextCost - prevCost;
    const changed = costDelta !== 0 || prevQty !== nextQty || switchedMerchant;

    let droppedReason: string | null = null;
    if (switchedMerchant) {
      const dropped = prevMerchants.filter((m) => !nextMerchants.includes(m));
      if (dropped.length === 1) {
        const id = dropped[0];
        const book = next.books[id];
        const prevBook = prev.books[id];
        if (book) {
          if (!book.online) {
            droppedReason = `${book.name} is offline`;
          } else if (next.inputs.deadline && book.eta >= next.inputs.deadline) {
            droppedReason = `${book.name} misses the new deadline`;
          } else if (book.eta <= next.minute) {
            droppedReason = `${book.name}'s delivery window passed`;
          } else if (
            prevBook?.items[category]?.stock !== book.items[category]?.stock &&
            (book.items[category]?.stock ?? 0) < nextQty
          ) {
            droppedReason = `${book.name} ran low on stock`;
          } else if (
            prevBook?.items[category]?.price !== book.items[category]?.price
          ) {
            droppedReason = `${book.name}'s price changed`;
          }
        }
      }
    }

    const fallbackName = nLines[0]?.name || pLines[0]?.name || category;
    const [label, pluralLower] = ITEM_PLURALS[category] ?? [
      fallbackName,
      fallbackName.toLowerCase(),
    ];

    return {
      category,
      label,
      pluralLower,
      prevCost,
      nextCost,
      costDelta,
      prevQty,
      nextQty,
      prevMerchants,
      nextMerchants,
      switchedMerchant,
      droppedReason,
      changed,
    };
  });

  const changedList = changes.filter((c) => c.changed);
  const switchedList = changes.filter((c) => c.switchedMerchant);
  const budgetChanged = prev.inputs.budget !== next.inputs.budget;
  const deadlineChanged = prev.inputs.deadline !== next.inputs.deadline;
  const peopleChanged = prev.inputs.people !== next.inputs.people;

  if (
    totalDelta === 0 &&
    etaDeltaMin === 0 &&
    changedList.length === 0 &&
    !budgetChanged &&
    !deadlineChanged &&
    !peopleChanged &&
    !approvalInvalidated
  ) {
    return null;
  }

  let lead = "";
  if (etaDeltaMin < 0 && totalDelta > 0) {
    lead = `Your order arrives ${Math.abs(etaDeltaMin)} minutes earlier for ${money(totalDelta)} more.`;
  } else if (etaDeltaMin < 0 && totalDelta < 0) {
    lead = `Your order arrives ${Math.abs(etaDeltaMin)} minutes earlier and saves ${money(Math.abs(totalDelta))}.`;
  } else if (etaDeltaMin < 0 && totalDelta === 0) {
    lead = `Your order arrives ${Math.abs(etaDeltaMin)} minutes earlier at the same total.`;
  } else if (etaDeltaMin > 0 && totalDelta < 0) {
    lead = `Your order saves ${money(Math.abs(totalDelta))} and arrives ${etaDeltaMin} minutes later.`;
  } else if (totalDelta > 0) {
    lead = `Delivered total increased by ${money(totalDelta)}.`;
  } else if (totalDelta < 0) {
    lead =
      peopleChanged && next.inputs.people
        ? `Delivered total decreased by ${money(Math.abs(totalDelta))} for ${next.inputs.people} guests.`
        : `Delivered total decreased by ${money(Math.abs(totalDelta))}.`;
  } else if (budgetChanged && next.inputs.budget) {
    lead = nextPlan.over
      ? `Budget tightened to ${money(next.inputs.budget)}, leaving ${money(nextPlan.over)} over budget.`
      : `Delivered total stays ${money(nextPlan.total)} under the updated ${money(next.inputs.budget)} budget.`;
  } else if (deadlineChanged && next.inputs.deadline) {
    lead = `All current stores still meet the ${clockIST(next.inputs.deadline)} deadline at ${money(nextPlan.total)}.`;
  } else {
    lead = `Plan recalculated at ${money(nextPlan.total)} delivered.`;
  }

  let cause = "";
  if (switchedList.length === 1) {
    const item = switchedList[0];
    const nextStoreStr = storeNames(item.nextMerchants, next.books);
    const verb = item.nextMerchants.length === 1 ? "supplies" : "supply";
    if (item.droppedReason && nextStoreStr) {
      cause = `${item.droppedReason}, so ${nextStoreStr} ${verb} the ${item.pluralLower}.`;
    } else if (nextStoreStr && item.prevMerchants.length) {
      cause = `${nextStoreStr} now ${verb} the ${item.pluralLower} (previously ${storeNames(item.prevMerchants, prev.books)}).`;
    }
  } else if (switchedList.length > 1) {
    const reasons = [
      ...new Set(switchedList.map((c) => c.droppedReason).filter(Boolean)),
    ];
    if (reasons.length) {
      cause = `${reasons.join("; ")}, shifting ${switchedList.map((c) => c.pluralLower).join(" and ")} to eligible stores.`;
    }
  }

  const merchantSummary =
    switchedList.length > 0
      ? switchedList
          .map(
            (c) =>
              `${storeNames(c.prevMerchants, prev.books)} → ${storeNames(c.nextMerchants, next.books)}`,
          )
          .join(" · ")
      : null;

  const parts: string[] = [];
  for (const c of changedList) {
    if (c.costDelta !== 0) {
      parts.push(`${c.label} ${signedMoney(c.costDelta)}`);
    }
  }
  if (feeDelta !== 0) {
    parts.push(`Delivery ${signedMoney(feeDelta)}`);
  }
  if (parts.length > 0 || totalDelta !== 0) {
    parts.push(`Total ${signedMoney(totalDelta)}`);
  }

  const anchorCategory =
    switchedList[0]?.category ?? changedList[0]?.category ?? null;

  return {
    prevRev: prev.rev,
    nextRev: next.rev,
    prevTotal: prevPlan.total,
    nextTotal: nextPlan.total,
    totalDelta,
    prevFees: prevPlan.fees,
    nextFees: nextPlan.fees,
    feeDelta,
    prevStoreCount,
    nextStoreCount,
    prevEta: prevPlan.eta,
    nextEta: nextPlan.eta,
    etaDeltaMin,
    approvalInvalidated,
    changes,
    changedCategories: changedList.map((c) => c.category),
    anchorCategory,
    merchantSummary,
    explanation: cause ? `${lead} ${cause}` : lead,
    breakdown: parts.join(" · "),
  };
}
