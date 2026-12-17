"use client";
import { useEffect, useState, useRef } from "react";
import {
  Activity,
  ArrowUp,
  Plus,
  Store,
  History,
  SlidersHorizontal,
  Blocks,
  Clock3,
  Check,
  ChevronRight,
  ShoppingBasket,
  Leaf,
  RotateCcw,
  ShieldCheck,
  X,
  Menu,
  ArrowDownRight,
  SquarePen,
  PackageCheck,
} from "lucide-react";
type Input = {
  people: number;
  budget: number;
  deadline: number;
  categories: string[];
  vegetarian: boolean;
};
type Book = {
  name: string;
  eta: number;
  fee: number;
  online: boolean;
  items: Record<string, { stock: number; price: number; name: string }>;
};
type Line = {
  merchant: string;
  category: string;
  qty: number;
  price: number;
  sku: string;
  name: string;
};
type Plan = {
  lines: Line[];
  total: number;
  over: number;
  fees: number;
  baseline: number | null;
  singles: Record<string, number | null>;
  eta: number;
  digest: string;
  expires: number;
};
type Data = {
  id: string;
  rev: number;
  inputs: Partial<Input>;
  plan: Plan | null;
  books: Record<string, Book>;
  events: { id: number; agent: string; message: string; at: number }[];
  status: string;
  error: string;
  mode: string;
  run: string;
  controls: boolean;
  minute: number;
  order: null | { receipts: Record<string, string> };
  messages: { message: string }[];
};
const example =
  "Organize vegetarian snacks, beverages and desserts for 50 people under ₹5,000 before 4 PM.";
const cats = ["snack", "beverage", "dessert"];
const money = (p: number) => "₹" + (p / 100).toLocaleString("en-IN");
const clock = (t: number) =>
  String(Math.floor(t / 60)).padStart(2, "0") +
  ":" +
  String(t % 60).padStart(2, "0");
const defaults = {
  people: 50,
  budget: 500000,
  deadline: 960,
  categories: cats,
  vegetarian: true,
};
async function api(path: string, payload?: object, key?: string) {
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
  // A proxy or crash page may not be JSON; never surface a parser error to the user.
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
function Food({ c }: { c: string }) {
  return (
    <svg width="50" height="48" viewBox="0 0 56 54" aria-hidden="true">
      <rect
        width="56"
        height="54"
        rx="13"
        fill={
          c === "snack" ? "#fff1d9" : c === "beverage" ? "#e2f4df" : "#f6e8e0"
        }
      />
      <ellipse cx="28" cy="41" rx="17" ry="3" fill="#332419" opacity=".1" />
      {c === "snack" ? (
        <>
          <path
            d="M10 37L25 12Q28 7 32 14L47 35Q47 41 41 41H14Q8 41 10 37"
            fill="#fcb640"
          />
          <path d="M28 11L31 36L45 38L46 35Z" fill="#dc7722" />
          <path
            d="M12 38L31 36L44 38"
            stroke="#a95814"
            strokeWidth="3"
            strokeDasharray="3 2"
          />
          <path
            d="M21 28l2 -2m2 6h2m-1 -12l1 -2"
            stroke="#ba6414"
            strokeWidth="2"
          />
        </>
      ) : c === "beverage" ? (
        <>
          <path d="M17 15H39L36 41H20Z" fill="#94be49" />
          <path d="M19 18L22 39H26L24 18" fill="#d5ec79" />
          <path
            d="M29 23L34 8L42 7"
            fill="none"
            stroke="#31554a"
            strokeWidth="3"
          />
          <circle cx="18" cy="16" r="9" fill="#599638" />
          <circle cx="18" cy="16" r="7" fill="#e2f788" />
          <path d="M11 16H25M18 9V23" stroke="white" />
        </>
      ) : (
        <>
          <path fill="#593127" d="M10 21L31 14L46 21V35L26 42L10 34Z" />
          <path fill="#854831" d="M10 21L26 29V42L10 34Z" />
          <path fill="#ad6545" d="M10 21L31 14L46 21L26 29Z" />
          <path
            d="M18 22L25 18L31 23L37 19"
            stroke="#ffd3a2"
            fill="none"
            strokeWidth="2"
          />
        </>
      )}
    </svg>
  );
}
export default function Home() {
  const [d, setSession] = useState<Data>(),
    [busy, setBusy] = useState(false),
    [msg, setMsg] = useState(""),
    [err, setErr] = useState(""),
    [tab, setTab] = useState(""),
    [past, setPast] = useState<(Data & { total: number })[]>([]),
    [form, setForm] = useState<Input>(defaults),
    [nav, setNav] = useState(false);
  const init = useRef(false),
    dialog = useRef<HTMLDialogElement>(null);
  async function work(fn: () => Promise<void>) {
    setBusy(true);
    setErr("");
    try {
      await fn();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
      if (d)
        try {
          setSession(await api("sessions/" + d.id));
        } catch {}
    } finally {
      setBusy(false);
    }
  }
  async function send(base: Data, message: string, fields?: Input) {
    const next = await api("sessions/" + base.id + "/messages", {
      rev: base.rev,
      message,
      fields,
    });
    setSession(next);
    setMsg("");
  }
  async function fresh(sample = false) {
    const n = await api("sessions", {});
    setSession(n);
    localStorage.setItem("session", n.id);
    setMsg("");
    setNav(false);
    setTab("");
    if (sample && n.mode === "local") await send(n, example);
  }
  useEffect(() => {
    if (init.current) return;
    init.current = true;
    void work(async () => {
      const id = localStorage.getItem("session");
      if (id) {
        try {
          setSession(await api("sessions/" + id));
          return;
        } catch {}
      }
      await fresh(true);
    });
  }, []);
  useEffect(() => {
    if (!d || d.status !== "planning") return;
    let stopped = false;
    const s = new EventSource("/api/runs/" + d.id + "/events?run=" + d.run);
    const update = async () => {
      try {
        const n = await api("sessions/" + d.id);
        if (!stopped) setSession(n);
      } catch {
        setErr("Connection interrupted. Reload to reconnect.");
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
    if (!nav) return;
    const close = (e: KeyboardEvent) => e.key === "Escape" && setNav(false);
    addEventListener("keydown", close);
    return () => removeEventListener("keydown", close);
  }, [nav]);
  useEffect(() => {
    if (tab) dialog.current?.showModal();
    else dialog.current?.close();
  }, [tab]);
  if (!d)
    return (
      <main>
        {err || "Opening SWARM…"}{" "}
        {err && <button onClick={() => location.reload()}>Retry</button>}
      </main>
    );
  const a = d,
    p = d.plan,
    r = d.inputs,
    disabled = busy || d.status === "planning",
    done = !!d.order,
    approved = d.status === "approved";
  function panel(title: string) {
    setNav(false);
    setForm({ ...defaults, ...a.inputs });
    setTab(title);
    if (title === "History")
      void work(async () => setPast(await api("sessions")));
  }
  function control(kind: string, merchant = "A", value = 0) {
    setTab("");
    void work(async () => {
      const n = await api("sessions/" + a.id + "/controls", {
        kind,
        merchant,
        value,
        rev: a.rev,
      });
      setSession(n);
      if (a.inputs.people && a.inputs.budget && a.inputs.deadline)
        await send(n, "", a.inputs as Input);
    });
  }
  function commit(action: string) {
    if (!p) return;
    void work(async () =>
      setSession(
        await api(
          "plans/" + a.id + "/" + action,
          { rev: a.rev, digest: p.digest },
          p.digest,
        ),
      ),
    );
  }
  const stores = Object.entries(d.books);
  const latest = d.messages.at(-1)?.message;
  return (
    <div className="shell">
      <aside className={nav ? "show" : ""}>
        <div className="logo">
          <Blocks size={29} />
          SWARM
          <button
            className="mobile"
            aria-label="Close menu"
            onClick={() => setNav(false)}
          >
            <X />
          </button>
        </div>
        <button
          className="new"
          disabled={disabled}
          onClick={() => work(() => fresh())}
        >
          <Plus /> New procurement
        </button>
        <small>WORKSPACE</small>
        <button className="active" onClick={() => setNav(false)}>
          <ShoppingBasket />
          Order planner
        </button>
        <button onClick={() => panel("History")}>
          <History />
          History
        </button>
        <button onClick={() => panel("Merchants")}>
          <Store />
          Merchants
        </button>
        <div className="bottom">
          <button onClick={() => panel("Settings")}>
            <SlidersHorizontal />
            Settings
          </button>
          <div className="profile">
            <b>MA</b>
            <div>
              Md Aamir Badar<span>Local demo</span>
            </div>
          </div>
        </div>
      </aside>
      <div className="workspace">
        <header>
          <button
            className="mobile"
            aria-label="Open menu"
            aria-expanded={nav}
            onClick={() => setNav(true)}
          >
            <Menu />
          </button>
          Workspace <ChevronRight /> <strong>Order planner</strong>
          <span className="tag" role="status">
            <i />
            {d.mode === "auto"
              ? "Auto routing"
              : d.mode === "local"
                ? "Local rules"
                : "Gemini mode"}{" "}
            · Sandbox
          </span>
        </header>
        <main>
          <div className="title">
            <div>
              <h1>Order planner</h1>
              <span>Compare offers and approve one coordinated order.</span>
            </div>
            <button className="outline" onClick={() => panel("Settings")}>
              <SlidersHorizontal /> Demo controls
            </button>
          </div>
          {err && (
            <p className="alert" role="alert">
              {err}
            </p>
          )}
          <div className="grid">
            <div className="stack">
              <section className="request">
                <div className="row">
                  <strong>Procurement brief</strong>
                  <button
                    disabled={disabled || done}
                    onClick={() => panel("Edit request")}
                  >
                    <SquarePen /> Edit
                  </button>
                </div>
                {r.people && (
                  <p>
                    {r.people} people ·{" "}
                    {r.budget ? money(r.budget) : "Budget needed"} ·{" "}
                    {r.deadline
                      ? "Before " + clock(r.deadline) + " IST"
                      : "Time needed"}
                    <br />
                    <span>
                      One vegetarian serving each ·{" "}
                      {r.categories?.join(", ") ?? "select a menu in Edit"}
                    </span>
                  </p>
                )}
                {!r.people && (
                  <p>
                    Sample order · {example}
                    <span>
                      Quick buttons use the sample menu and fill missing
                      details.
                    </span>
                  </p>
                )}
                {!done && (
                  <>
                    <form
                      onSubmit={(e) => {
                        e.preventDefault();
                        if (
                          /^(?:change|edit|update|set) (?:my |the )?(?:budget|guests|deadline|time|menu)[.!?]?$/i.test(
                            msg.trim(),
                          )
                        ) {
                          setMsg("");
                          panel("Edit request");
                          return;
                        }
                        if (msg.trim()) void work(() => send(a, msg));
                      }}
                    >
                      <input
                        aria-label="Procurement request"
                        value={msg}
                        onChange={(e) => setMsg(e.target.value)}
                        placeholder={
                          r.people
                            ? "Change budget, guests or deadline…"
                            : "Describe your event…"
                        }
                      />
                      <button
                        aria-label="Plan request"
                        disabled={disabled || !msg.trim()}
                      >
                        <ArrowUp />
                      </button>
                    </form>
                    <div className="chips">
                      {[
                        r.people ? "Budget ₹4,000" : "Try sample",
                        "40 people",
                        "Before 3 PM",
                      ].map((x) => (
                        <button
                          disabled={disabled}
                          key={x}
                          onClick={() =>
                            work(() =>
                              x === "Try sample"
                                ? send(a, example)
                                : send(a, x, {
                                    ...defaults,
                                    ...a.inputs,
                                    ...(x === "40 people"
                                      ? { people: 40 }
                                      : x === "Before 3 PM"
                                        ? { deadline: 900 }
                                        : { budget: 400000 }),
                                  }),
                            )
                          }
                        >
                          {x}
                        </button>
                      ))}
                    </div>
                  </>
                )}
                {latest && (
                  <details>
                    <summary>Last request</summary>
                    {latest}
                  </details>
                )}
              </section>
              {d.status === "planning" && (
                <section role="status">
                  Checking the request and comparing offers…
                </section>
              )}
              {d.error && (
                <section role="alert">
                  {d.error}
                  <button onClick={() => panel("Edit request")}>
                    Review request
                  </button>
                </section>
              )}
              {p && (
                <section key={d.rev}>
                  <div className="row">
                    <h2>{done ? "Confirmed order" : "Optimized cart"}</h2>
                    <span className="pill">
                      <Leaf />
                      Vegetarian
                    </span>
                  </div>
                  {stores.some(([, b]) => !b.online) && (
                    <p className="alert">
                      Partial comparison · responding stores only
                    </p>
                  )}
                  {p.lines.map((l) => (
                    <div className="line" key={l.sku}>
                      <Food c={l.category} />
                      <div>
                        <strong>{l.name}</strong>
                        <span>
                          {d.books[l.merchant].name} ·{" "}
                          {clock(d.books[l.merchant].eta)}
                        </span>
                      </div>
                      <div className="right">
                        {money(l.qty * l.price)}
                        <span>
                          {l.qty} × {money(l.price)}
                        </span>
                      </div>
                    </div>
                  ))}
                  <details>
                    <summary>Store totals & checkout data</summary>
                    {stores
                      .filter(([k]) => p.lines.some((l) => l.merchant === k))
                      .map(([k, b]) => (
                        <p key={k}>
                          {b.name} ·{" "}
                          {money(
                            p.lines
                              .filter((l) => l.merchant === k)
                              .reduce((s, l) => s + l.price * l.qty, b.fee),
                          )}{" "}
                          incl. {money(b.fee)} delivery ·{" "}
                          <a
                            href={"/api/plans/" + a.id + "/ucp/" + k}
                            target="_blank"
                            rel="noreferrer"
                          >
                            UCP snapshot
                          </a>
                        </p>
                      ))}
                  </details>
                  <div className="row fee">
                    Delivery · {new Set(p.lines.map((l) => l.merchant)).size}{" "}
                    stores<strong>{money(p.fees)}</strong>
                  </div>
                  <div className="row">
                    <strong>Delivered total</strong>
                    <h2>{money(p.total)}</h2>
                  </div>
                </section>
              )}
              {p && (
                <section>
                  <div className="row">
                    <h2>Single-store comparison</h2>
                    <Store />
                  </div>
                  {stores.map(([k, b]) => (
                    <div className="row compare" key={k}>
                      {b.name}
                      <strong>
                        {p.singles[k]
                          ? money(p.singles[k]!) +
                            (p.singles[k]! > r.budget! ? " · over budget" : "")
                          : !b.online
                            ? "Offline"
                            : b.eta >= r.deadline! || b.eta <= d.minute
                              ? "Outside window"
                              : "Low stock"}
                      </strong>
                    </div>
                  ))}
                  <span>
                    Equivalent items including delivery. The planner checks
                    every eligible store combination.
                  </span>
                </section>
              )}
            </div>
            <div className="stack">
              {p && (
                <section className="summary">
                  <div className="row">
                    Order summary
                    <ShoppingBasket />
                  </div>
                  <div className="sum">
                    {money(p.total)} <span> / {money(r.budget!)}</span>
                  </div>
                  <div className="meter">
                    <div
                      style={{
                        width: Math.min(100, (p.total / r.budget!) * 100) + "%",
                        background: p.over ? "#ffb698" : "",
                      }}
                    />
                  </div>
                  <div className="row">
                    {money(Math.abs(r.budget! - p.total))}{" "}
                    {p.over ? "over budget" : "remaining"}
                    <strong>{Math.round((p.total / r.budget!) * 100)}%</strong>
                  </div>
                  {p.baseline !== null && (
                    <p>
                      <ArrowDownRight /> Save {money(p.baseline - p.total)} vs
                      best single store
                    </p>
                  )}
                  <p>
                    <Clock3 /> Last delivery by {clock(p.eta)} IST
                  </p>
                  {done ? (
                    <>
                      <p>
                        <PackageCheck /> Sandbox order confirmed
                      </p>
                      {Object.entries(d.order!.receipts).map(([k, v]) => (
                        <p key={k}>
                          {d.books[k].name} · {v}
                        </p>
                      ))}
                    </>
                  ) : (
                    <>
                      <button
                        className="new"
                        disabled={!!p.over || disabled}
                        onClick={() =>
                          commit(approved ? "checkout" : "approve")
                        }
                      >
                        <ShieldCheck />
                        {p.over
                          ? "Budget exceeded"
                          : approved
                            ? "Confirm sandbox checkout"
                            : "Approve plan"}
                      </button>
                      <span>
                        Demo quote until {clock(p.expires)} · No real payment
                      </span>
                    </>
                  )}
                </section>
              )}
              {!p && (
                <section
                  className="summary empty"
                  aria-busy={d.status === "planning"}
                >
                  <div className="row">
                    Order summary
                    <ShoppingBasket />
                  </div>
                  <p>
                    {d.status === "planning"
                      ? "Pricing every store combination…"
                      : "No priced plan yet. Describe an order or use Edit."}
                  </p>
                </section>
              )}
              <section>
                <div className="row">
                  <h2>Activity</h2>
                  <Activity />
                </div>
                <div aria-live="polite">
                  {d.events.map((e) => (
                    <div key={e.id} className="event">
                      <Check />
                      <div>
                        <strong>{e.agent}</strong>
                        <span>{e.message}</span>
                      </div>
                    </div>
                  ))}
                </div>
                <span>Demo clock · 18 Dec 2026 · {clock(d.minute)} IST</span>
              </section>
            </div>
          </div>
        </main>
      </div>
      <dialog ref={dialog} onCancel={() => setTab("")}>
        <div className="row">
          <h2>{tab}</h2>
          <button aria-label="Close" onClick={() => setTab("")}>
            <X />
          </button>
        </div>
        {tab === "Edit request" && (
          <form
            className="fields"
            onSubmit={(e) => {
              e.preventDefault();
              setTab("");
              void work(() => send(a, "", form));
            }}
          >
            <label>
              Guests
              <input
                required
                type="number"
                min="1"
                max="10000"
                value={form.people || ""}
                onChange={(e) => setForm({ ...form, people: +e.target.value })}
              />
            </label>
            <label>
              Budget in rupees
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
              Deliver before (IST)
              <input
                required
                type="time"
                value={clock(form.deadline)}
                onChange={(e) => {
                  const [h, m] = e.target.value.split(":").map(Number);
                  setForm({ ...form, deadline: h * 60 + m });
                }}
              />
            </label>
            {cats.map((c) => (
              <label key={c}>
                {c}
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
              </label>
            ))}
            <button
              className="new"
              disabled={!form.categories.length || disabled}
            >
              Recalculate plan
            </button>
          </form>
        )}
        {tab === "History" && (
          <>
            {!past.length && <p>No earlier plans</p>}
            {past.map((h) => (
              <button
                className="entry"
                key={h.id}
                onClick={() =>
                  work(async () => {
                    setSession(await api("sessions/" + h.id));
                    localStorage.setItem("session", h.id);
                    setTab("");
                    setMsg("");
                  })
                }
              >
                {h.inputs.people || "?"} guests · {h.status}{" "}
                {h.total ? money(h.total) : ""}
              </button>
            ))}
          </>
        )}
        {tab === "Merchants" &&
          stores.map(([k, b]) => (
            <div key={k}>
              <h3>
                {b.name} · {b.online ? clock(b.eta) : "Offline"}
              </h3>
              {Object.entries(b.items).map(([c, i]) => (
                <p key={c}>
                  {i.name} · {money(i.price)} · {i.stock} left
                </p>
              ))}
              Delivery {money(b.fee)}
            </div>
          ))}
        {tab === "Settings" && (
          <>
            <p>Mode · {d.mode} / Sandbox only</p>
            <span>
              Changes replan the active request and clear approval. Each session
              has independent inventory.
            </span>
            {d.controls && !done ? (
              <fieldset disabled={disabled}>
                <button onClick={() => control("stock")}>
                  Sell out Garden Kitchen snacks
                </button>
                {stores.map(([k, b]) => (
                  <button key={k} onClick={() => control("outage", k)}>
                    {b.online ? "Disconnect" : "Reconnect"} {b.name}
                  </button>
                ))}
                <button onClick={() => control("advance")}>
                  Advance 10 min & reprice
                </button>
                <button onClick={() => control("reset")}>
                  <RotateCcw />
                  Reset fixture inventory & clock
                </button>
              </fieldset>
            ) : (
              <p>Controls unavailable for this order.</p>
            )}
          </>
        )}
      </dialog>
    </div>
  );
}
