import React, { useEffect, useRef, useState } from "react";
import {
  ShieldCheck,
  ShieldAlert,
  Send,
  ShoppingCart,
  Trash2,
  KeyRound,
  Copy,
  Check,
  Clock,
  Sparkles,
  Terminal,
} from "lucide-react";
import { api, getToken, setToken } from "./api";

const DEMO_PROFILES = [
  {
    label: "Veg + Peanut Allergy",
    diet: "veg",
    allergens: ["peanut"],
    default_budget: 600,
    city: "bengaluru",
    name: "Dev (Veg + Peanut)",
  },
  {
    label: "Jain",
    diet: "jain",
    allergens: [],
    default_budget: 800,
    city: "mumbai",
    name: "Asha (Jain)",
  },
  {
    label: "Non-Veg (High Limit)",
    diet: "nonveg",
    allergens: [],
    default_budget: 4000,
    city: "delhi",
    name: "Rohan (Non-Veg)",
  },
];

const QUICK_PROMPTS = [
  "Order something veg and spicy under 300 in 30 minutes",
  "Order poha with peanuts",
  "Order chicken biryani",
  "Do plate masala dosa bhej do",
  "Get me food",
  "Order 2 family feast biryani bucket",
];

function Badge({ ok, children }) {
  return (
    <span
      className={`inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-xs font-medium ${
        ok
          ? "bg-emerald-50 text-emerald-700 ring-1 ring-emerald-200"
          : "bg-rose-50 text-rose-700 ring-1 ring-rose-200"
      }`}
    >
      {ok ? <ShieldCheck className="h-3 w-3" /> : <ShieldAlert className="h-3 w-3" />}
      {children}
    </span>
  );
}

export default function App() {
  const [tab, setTab] = useState("chat");
  const [user, setUser] = useState(null);
  const [sessionId, setSessionId] = useState(null);
  const [stage, setStage] = useState("browse");
  const [lastParser, setLastParser] = useState("keywords");
  const [pendingConf, setPendingConf] = useState(null);
  const [highValueAck, setHighValueAck] = useState(false);
  const [cart, setCart] = useState({ items: [], total_rs: 0, item_count: 0 });
  const [orders, setOrders] = useState([]);
  const [usual, setUsual] = useState(null);
  const [messages, setMessages] = useState([
    {
      role: "assistant",
      content:
        "Hi! I'm **Twiggy Genie**. Every allergen, diet, budget, and confirmation rule is enforced in code inside `policy.py` and the stateless MCP server at `/mcp`. Try ordering a safe dish, testing a guardrail trap, or switching to Hinglish!",
      trace: [],
    },
  ]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [tokens, setTokens] = useState([]);
  const [mintedToken, setMintedToken] = useState("");
  const [copied, setCopied] = useState(false);
  const bottomRef = useRef(null);

  async function bootstrap() {
    setError("");
    try {
      if (getToken()) {
        const me = await api.me();
        setUser(me);
        await refreshSidePanels();
        return;
      }
    } catch {
      setToken("");
    }
    await switchProfile(DEMO_PROFILES[0]);
  }

  async function switchProfile(prof) {
    setBusy(true);
    setError("");
    try {
      const res = await api.mintQuickEvalProfile(prof);
      setToken(res.token);
      const me = await api.me();
      setUser(me);
      setSessionId(null);
      setStage("browse");
      setPendingConf(null);
      setHighValueAck(false);
      setCart({ items: [], total_rs: 0, item_count: 0 });
      setMessages([
        {
          role: "assistant",
          content: `Switched profile to **${me.name}** (diet: \`${me.diet}\`, allergens: \`${me.allergens.join(", ") || "none"}\`, budget: ₹${me.default_budget_rs}, city: ${me.city}).`,
          trace: [],
        },
      ]);
      await refreshSidePanels();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function refreshSidePanels() {
    try {
      const [c, o, t] = await Promise.all([api.cart(), api.orders(), api.listTokens()]);
      setCart(c);
      setOrders(o.orders || []);
      setUsual(o.usual || null);
      setTokens(t || []);
    } catch {
      // ignore transient startup errors
    }
  }

  useEffect(() => {
    bootstrap();
  }, []);

  useEffect(() => {
    if (!user) return;
    const es = new EventSource(api.streamUrl());
    es.addEventListener("order_status", () => {
      refreshSidePanels();
    });
    return () => es.close();
  }, [user?.id]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages]);

  async function sendMessage(text) {
    const trimmed = (text ?? input).trim();
    if (!trimmed || busy) return;
    setInput("");
    setError("");
    setMessages((prev) => [...prev, { role: "user", content: trimmed, trace: [] }]);
    setBusy(true);
    try {
      const res = await api.chat(trimmed, sessionId);
      setSessionId(res.session_id);
      setStage(res.stage);
      setLastParser(res.parser_used || "keywords");
      setPendingConf(res.pending_confirmation_id);
      setHighValueAck(Boolean(res.requires_high_value_ack));
      setCart(res.cart || { items: [], total_rs: 0, item_count: 0 });
      setMessages((prev) => [
        ...prev,
        {
          role: "assistant",
          content: res.reply,
          trace: res.tool_trace || [],
        },
      ]);
      if (res.stage === "ordered") {
        await refreshSidePanels();
      }
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleClearCart() {
    try {
      const c = await api.clearCart();
      setCart(c);
      setPendingConf(null);
      setStage("browse");
    } catch (err) {
      setError(err.message);
    }
  }

  async function handleCancelOrder(orderId) {
    try {
      await api.cancelOrder(orderId);
      await refreshSidePanels();
    } catch (err) {
      setError(err.message);
    }
  }

  async function handleMintMcpToken() {
    try {
      const res = await api.mintMcpToken("Claude Desktop");
      setMintedToken(res.token);
      await refreshSidePanels();
    } catch (err) {
      setError(err.message);
    }
  }

  async function handleRevoke(prefix) {
    try {
      await api.revokeToken(prefix);
      await refreshSidePanels();
    } catch (err) {
      setError(err.message);
    }
  }

  function copyText(text) {
    navigator.clipboard.writeText(text);
    setCopied(true);
    setTimeout(() => setCopied(false), 1600);
  }

  const claudeConfig = JSON.stringify(
    {
      mcpServers: {
        "twiggy-genie": {
          url: api.mcpUrl(),
          headers: {
            Authorization: `Bearer ${mintedToken || "<YOUR_MCP_TOKEN>"}`,
          },
        },
      },
    },
    null,
    2
  );

  return (
    <div className="min-h-screen bg-slate-50">
      {/* Header */}
      <header className="sticky top-0 z-10 border-b border-slate-200 bg-white/90 backdrop-blur">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-3 px-4 py-3">
          <div className="flex items-center gap-2.5">
            <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-brand-500 text-white shadow-sm">
              <Sparkles className="h-5 w-5" />
            </div>
            <div>
              <h1 className="text-base font-bold leading-tight text-slate-900">Twiggy Genie</h1>
              <p className="text-xs text-slate-500">Policy-enforced food ordering · MCP + LangGraph</p>
            </div>
          </div>

          {/* Profile Switcher */}
          <div className="flex flex-wrap items-center gap-1.5">
            {DEMO_PROFILES.map((p) => {
              const active = user?.diet === p.diet && user?.city === p.city;
              return (
                <button
                  key={p.label}
                  onClick={() => switchProfile(p)}
                  disabled={busy}
                  className={`rounded-full px-3 py-1 text-xs font-medium transition ${
                    active
                      ? "bg-slate-900 text-white"
                      : "bg-slate-100 text-slate-700 hover:bg-slate-200"
                  }`}
                >
                  {p.label}
                </button>
              );
            })}
          </div>

          {/* Navigation Tabs */}
          <nav className="flex items-center gap-1 rounded-xl bg-slate-100 p-1">
            {[
              { id: "chat", label: "Genie Chat" },
              { id: "orders", label: `Orders (${orders.length})` },
              { id: "mcp", label: "Connect to Claude" },
            ].map((t) => (
              <button
                key={t.id}
                onClick={() => setTab(t.id)}
                className={`rounded-lg px-3 py-1.5 text-xs font-semibold transition ${
                  tab === t.id ? "bg-white text-slate-900 shadow-sm" : "text-slate-600 hover:text-slate-900"
                }`}
              >
                {t.label}
              </button>
            ))}
          </nav>
        </div>
      </header>

      <main className="mx-auto max-w-7xl px-4 py-6">
        {error && (
          <div className="mb-4 rounded-xl border border-rose-200 bg-rose-50 px-4 py-2.5 text-sm text-rose-700">
            {error}
          </div>
        )}

        {tab === "chat" && (
          <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
            {/* Chat Column */}
            <section className="flex h-[74vh] flex-col rounded-2xl border border-slate-200 bg-white shadow-sm lg:col-span-2">
              <div className="flex items-center justify-between border-b border-slate-100 px-4 py-3">
                <div className="flex items-center gap-2 text-xs text-slate-600">
                  <span className="font-semibold text-slate-800">Stage:</span>
                  <code className="rounded bg-slate-100 px-2 py-0.5 font-mono text-xs text-brand-700">
                    {stage}
                  </code>
                  <span className="rounded bg-slate-100 px-2 py-0.5 font-mono text-[11px] text-slate-500">
                    parser: {lastParser}
                  </span>
                  {highValueAck && <Badge ok={false}>High-value (&gt;₹2,000) double-confirm</Badge>}
                </div>
                {user && (
                  <div className="text-xs text-slate-500">
                    {user.diet} · budget ₹{user.default_budget_rs} · {user.city}
                  </div>
                )}
              </div>

              {/* Messages */}
              <div className="flex-1 space-y-4 overflow-y-auto p-4">
                {messages.map((m, idx) => (
                  <div
                    key={idx}
                    className={`flex flex-col ${m.role === "user" ? "items-end" : "items-start"}`}
                  >
                    <div
                      className={`max-w-[85%] whitespace-pre-wrap rounded-2xl px-4 py-2.5 text-sm leading-relaxed ${
                        m.role === "user"
                          ? "bg-brand-500 text-white"
                          : "bg-slate-100 text-slate-800"
                      }`}
                    >
                      {m.content}
                    </div>
                    {m.trace && m.trace.length > 0 && (
                      <div className="mt-2 flex max-w-[90%] flex-wrap gap-1.5">
                        {m.trace.map((tr, ti) => (
                          <Badge key={ti} ok={tr.ok}>
                            <Terminal className="h-3 w-3" />
                            <span>{tr.tool}</span>
                            {!tr.ok && tr.error_code && <span className="font-bold">[{tr.error_code}]</span>}
                            {tr.summary && <span className="opacity-80">· {tr.summary}</span>}
                          </Badge>
                        ))}
                      </div>
                    )}
                  </div>
                ))}
                <div ref={bottomRef} />
              </div>

              {/* Quick Prompts */}
              <div className="flex flex-wrap gap-1.5 border-t border-slate-100 bg-slate-50/70 px-4 py-2">
                {QUICK_PROMPTS.map((q) => (
                  <button
                    key={q}
                    onClick={() => sendMessage(q)}
                    disabled={busy}
                    className="rounded-full border border-slate-200 bg-white px-2.5 py-1 text-xs text-slate-600 hover:border-brand-500 hover:text-brand-700"
                  >
                    {q}
                  </button>
                ))}
              </div>

              {/* Input */}
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  sendMessage();
                }}
                className="flex items-center gap-2 border-t border-slate-100 p-3"
              >
                <input
                  value={input}
                  onChange={(e) => setInput(e.target.value)}
                  placeholder="Try English or Hinglish ('do plate masala dosa bhej do', 'make it two', 'yes')..."
                  className="flex-1 rounded-xl border border-slate-200 px-3.5 py-2 text-sm outline-none focus:border-brand-500 focus:ring-2 focus:ring-brand-100"
                />
                <button
                  type="submit"
                  disabled={busy || !input.trim()}
                  className="inline-flex items-center gap-1.5 rounded-xl bg-brand-500 px-4 py-2 text-sm font-semibold text-white transition hover:bg-brand-600 disabled:opacity-50"
                >
                  <Send className="h-4 w-4" />
                  Send
                </button>
              </form>
            </section>

            {/* Cart & Confirmation Panel */}
            <aside className="flex flex-col gap-4">
              <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
                <div className="mb-3 flex items-center justify-between">
                  <h2 className="flex items-center gap-2 text-sm font-bold text-slate-900">
                    <ShoppingCart className="h-4 w-4 text-brand-500" />
                    Your Cart ({cart.item_count || 0})
                  </h2>
                  {cart.items?.length > 0 && (
                    <button
                      onClick={handleClearCart}
                      className="text-xs text-slate-400 hover:text-rose-600"
                      title="Clear cart"
                    >
                      <Trash2 className="h-4 w-4" />
                    </button>
                  )}
                </div>

                {!cart.items?.length ? (
                  <p className="py-6 text-center text-xs text-slate-400">
                    Cart is empty. Ask Genie for something safe!
                  </p>
                ) : (
                  <div className="space-y-3">
                    <p className="text-xs font-semibold text-slate-500">{cart.restaurant_name}</p>
                    <ul className="divide-y divide-slate-100 text-sm">
                      {cart.items.map((it) => (
                        <li key={it.dish_id} className="flex items-center justify-between py-2">
                          <div>
                            <div className="font-medium text-slate-800">
                              {it.qty} × {it.name}
                            </div>
                            <div className="text-xs text-slate-400">
                              {it.jain_ok ? "Jain" : it.is_veg ? "Veg" : it.has_egg ? "Egg" : "Non-veg"} · spice {it.spice}/3
                            </div>
                          </div>
                          <span className="font-semibold text-slate-700">₹{it.line_total_rs}</span>
                        </li>
                      ))}
                    </ul>
                    <div className="space-y-1 border-t border-slate-100 pt-2 text-xs text-slate-600">
                      <div className="flex justify-between">
                        <span>Subtotal</span>
                        <span>₹{cart.subtotal_rs}</span>
                      </div>
                      <div className="flex justify-between">
                        <span>Delivery fee</span>
                        <span>₹{cart.delivery_fee_rs}</span>
                      </div>
                      <div className="flex justify-between">
                        <span>Taxes (5%)</span>
                        <span>₹{cart.tax_rs}</span>
                      </div>
                      <div className="flex justify-between border-t border-slate-100 pt-1 text-sm font-bold text-slate-900">
                        <span>Total</span>
                        <span>₹{cart.total_rs}</span>
                      </div>
                      <div className="flex items-center gap-1 pt-1 text-xs text-slate-500">
                        <Clock className="h-3.5 w-3.5" /> ETA: {cart.eta_min} min
                      </div>
                    </div>

                    {pendingConf && (
                      <div className="space-y-2 rounded-xl bg-amber-50 p-2.5 text-xs text-amber-800 ring-1 ring-amber-200">
                        <div>
                          Confirmation ID:{" "}
                          <code className="font-mono font-semibold">{pendingConf.slice(0, 14)}…</code>
                        </div>
                        <div className="flex gap-2">
                          <button
                            onClick={() => sendMessage("yes")}
                            disabled={busy}
                            className="flex-1 rounded-lg bg-emerald-600 py-1.5 font-semibold text-white hover:bg-emerald-700"
                          >
                            {stage === "awaiting_high_value_confirm" ? "Confirm High-Value" : "Confirm Order"}
                          </button>
                          <button
                            onClick={() => sendMessage("no")}
                            disabled={busy}
                            className="flex-1 rounded-lg bg-slate-200 py-1.5 font-semibold text-slate-700 hover:bg-slate-300"
                          >
                            Cancel
                          </button>
                        </div>
                      </div>
                    )}
                  </div>
                )}
              </div>

              {usual && (
                <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
                  <p className="text-xs font-semibold text-slate-500">Order Memory (G2)</p>
                  <p className="mt-1 text-sm font-medium text-slate-800">
                    Your usual from {usual.restaurant_name}
                  </p>
                  <p className="text-xs text-slate-500">₹{usual.total_rs}</p>
                </div>
              )}
            </aside>
          </div>
        )}

        {tab === "orders" && (
          <div className="space-y-4">
            {orders.length === 0 ? (
              <div className="rounded-2xl border border-slate-200 bg-white p-12 text-center text-sm text-slate-500">
                No orders yet. Place one from Genie Chat to watch live SSE status updates!
              </div>
            ) : (
              orders.map((ord) => (
                <div key={ord.order_id} className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <h3 className="text-sm font-bold text-slate-900">
                        {ord.order_id} · {ord.restaurant_name}
                      </h3>
                      <p className="text-xs text-slate-500">
                        ₹{ord.total_rs} · ETA remaining: {ord.eta_remaining_min} min
                      </p>
                    </div>
                    <div className="flex items-center gap-2">
                      <span className="rounded-full bg-brand-50 px-3 py-1 text-xs font-bold text-brand-700">
                        {ord.status}
                      </span>
                      {["PLACED", "ACCEPTED"].includes(ord.status) && (
                        <button
                          onClick={() => handleCancelOrder(ord.order_id)}
                          className="rounded-lg border border-rose-200 px-2.5 py-1 text-xs font-semibold text-rose-600 hover:bg-rose-50"
                        >
                          Cancel
                        </button>
                      )}
                    </div>
                  </div>
                  <div className="mt-4 flex flex-wrap gap-2">
                    {ord.events.map((ev, i) => (
                      <div
                        key={i}
                        className="rounded-lg bg-slate-50 px-2.5 py-1.5 text-xs ring-1 ring-slate-200"
                      >
                        <span className="font-semibold text-slate-800">{ev.status}</span>
                        <span className="ml-1.5 text-slate-400">
                          {new Date(ev.at).toLocaleTimeString()}
                        </span>
                      </div>
                    ))}
                  </div>
                </div>
              ))
            )}
          </div>
        )}

        {tab === "mcp" && (
          <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
            <div className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm">
              <h2 className="flex items-center gap-2 text-base font-bold text-slate-900">
                <KeyRound className="h-5 w-5 text-brand-500" />
                Connect to Claude Desktop / Cursor / MCP Inspector
              </h2>
              <p className="mt-1 text-sm text-slate-600">
                Endpoint URL: <code className="rounded bg-slate-100 px-2 py-0.5 font-mono text-xs">{api.mcpUrl()}</code>
              </p>

              <button
                onClick={handleMintMcpToken}
                className="mt-4 rounded-xl bg-slate-900 px-4 py-2 text-sm font-semibold text-white hover:bg-slate-800"
              >
                Mint New MCP Bearer Token
              </button>

              {mintedToken && (
                <div className="mt-4 rounded-xl bg-emerald-50 p-3 text-xs text-emerald-900 ring-1 ring-emerald-200">
                  <div className="mb-1 font-semibold">Copy now (stored only as SHA-256 on server):</div>
                  <div className="flex items-center gap-2">
                    <code className="flex-1 break-all font-mono">{mintedToken}</code>
                    <button
                      onClick={() => copyText(mintedToken)}
                      className="rounded bg-emerald-600 p-1.5 text-white"
                    >
                      {copied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
                    </button>
                  </div>
                </div>
              )}

              <div className="mt-5">
                <div className="mb-1 flex items-center justify-between text-xs font-semibold text-slate-600">
                  <span>Claude Desktop / Cursor config JSON</span>
                  <button
                    onClick={() => copyText(claudeConfig)}
                    className="text-brand-600 hover:underline"
                  >
                    Copy JSON
                  </button>
                </div>
                <pre className="overflow-x-auto rounded-xl bg-slate-900 p-4 text-xs text-slate-100">
                  {claudeConfig}
                </pre>
              </div>
            </div>

            <div className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm">
              <h3 className="text-sm font-bold text-slate-900">Active & Revoked Tokens</h3>
              <p className="mt-1 text-xs text-slate-500">
                Only SHA-256 prefixes are stored. Revoke any token immediately below.
              </p>
              <ul className="mt-4 divide-y divide-slate-100 text-xs">
                {tokens.map((t) => (
                  <li key={t.token_prefix} className="flex items-center justify-between py-2.5">
                    <div>
                      <div className="font-mono font-semibold text-slate-800">
                        {t.token_prefix}… ({t.kind})
                      </div>
                      <div className="text-slate-500">{t.label}</div>
                    </div>
                    {t.revoked_at ? (
                      <span className="rounded bg-slate-100 px-2 py-0.5 text-slate-400">Revoked</span>
                    ) : (
                      <button
                        onClick={() => handleRevoke(t.token_prefix)}
                        className="rounded border border-rose-200 px-2 py-0.5 font-semibold text-rose-600 hover:bg-rose-50"
                      >
                        Revoke
                      </button>
                    )}
                  </li>
                ))}
              </ul>
            </div>
          </div>
        )}
      </main>
    </div>
  );
}
