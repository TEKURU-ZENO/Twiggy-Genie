import React, { useEffect, useRef, useState } from "react";
import { X } from "lucide-react";
import { api, getToken, setToken } from "./api";
import { clearRequest, go, linkTo, savedRequest, usePath } from "./router";
import Chat from "./components/Chat";
import Connect from "./components/Connect";
import DinerMenu from "./components/DinerMenu";
import OrderPanel, { LeafVeins } from "./components/OrderPanel";
import Orders from "./components/Orders";
import ProfileFields, { EMPTY_PROFILE, profileBody, profileFrom } from "./components/ProfileFields";
import SignIn from "./components/SignIn";
import { DietMark, isActive, rupees, statusLabel } from "./components/ui";

const EMPTY_CART = { items: [], total_rs: 0, item_count: 0 };
const TABS = [
  { id: "chat", label: "Order" },
  { id: "orders", label: "My orders" },
  { id: "connect", label: "Connect to Claude" },
];

export default function App() {
  const [tab, setTab] = useState("chat");
  const [user, setUser] = useState(null);
  const [sessionId, setSessionId] = useState(null);
  const [stage, setStage] = useState("browse");
  const [pending, setPending] = useState(null);
  const [cart, setCart] = useState(EMPTY_CART);
  const [orders, setOrders] = useState([]);
  const [usual, setUsual] = useState(null);
  const [tokens, setTokens] = useState([]);
  const [messages, setMessages] = useState([]);
  const [busy, setBusy] = useState(true);
  const [sending, setSending] = useState(false);
  const [slow, setSlow] = useState(false);
  const [error, setError] = useState("");
  const [signedOut, setSignedOut] = useState(!getToken());
  const [draft, setDraft] = useState(EMPTY_PROFILE);
  const [draftError, setDraftError] = useState("");
  const path = usePath();
  const booted = useRef(false);
  const sheet = useRef(null);
  const editor = useRef(null);

  async function refresh() {
    try {
      const [c, o, t] = await Promise.all([api.cart(), api.orders(), api.listTokens()]);
      setCart(c);
      setOrders(o.orders || []);
      setUsual(o.usual || null);
      setTokens(t || []);
    } catch {
      // The next action or live update refreshes these again.
    }
  }

  // getSession is a login, a sign-up or a demo diner: anything that resolves to { token }.
  async function enter(getSession) {
    const res = await getSession();
    setToken(res.token);
    setUser(await api.me());
    setSignedOut(false);
    resetChat();
    await refresh();
    if (window.location.pathname !== "/order") go("/order");
  }

  const signInAs = (profile) => enter(() => api.mintQuickEvalProfile(profile));

  function resetChat() {
    setSessionId(null);
    setStage("browse");
    setPending(null);
    setCart(EMPTY_CART);
    setOrders([]);
    setUsual(null);
    setMessages([]);
    setTab("chat");
  }

  function logOut() {
    setToken("");
    setUser(null);
    setSignedOut(true);
    setError("");
    resetChat();
    clearRequest();
    go("/signin");
  }

  function editProfile() {
    setDraft(profileFrom(user));
    setDraftError("");
    editor.current?.showModal();
  }

  async function saveProfile(e) {
    e.preventDefault();
    setBusy(true);
    try {
      setUser(await api.updateMe(profileBody(draft)));
      // New rules must be checked against a fresh price, so drop any cart priced under the old ones.
      await api.clearCart();
      resetChat();
      await refresh();
      editor.current?.close();
    } catch (err) {
      setDraftError(err.message);
    } finally {
      setBusy(false);
    }
  }

  // Runs one user action at a time and reports a failure in the banner.
  async function run(action) {
    setBusy(true);
    setError("");
    try {
      return await action();
    } catch (err) {
      setError(err.message);
      return undefined;
    } finally {
      setBusy(false);
    }
  }

  function connect() {
    return run(async () => {
      if (getToken()) {
        try {
          setUser(await api.me());
          await refresh();
          return;
        } catch (err) {
          if (err.status !== 401) throw err;
          setToken("");
          setSignedOut(true);
        }
      }
    });
  }

  useEffect(() => {
    if (booted.current) return;
    booted.current = true;
    connect();
  }, []);

  useEffect(() => {
    if (user || !busy) {
      setSlow(false);
      return;
    }
    const timer = setTimeout(() => setSlow(true), 2500);
    return () => clearTimeout(timer);
  }, [user, busy]);

  useEffect(() => {
    if (!user) return;
    const es = new EventSource(api.streamUrl());
    es.addEventListener("order_status", refresh);
    return () => es.close();
  }, [user?.id]);

  // The order written on the home page is sent once, as soon as there is someone to order for.
  useEffect(() => {
    if (!user || busy || path !== "/order") return;
    const request = savedRequest();
    if (!request) return;
    clearRequest();
    send(request);
  }, [user?.id, busy, path]);

  async function send(text) {
    const message = text.trim();
    if (!message || busy) return;
    setTab("chat");
    setMessages((prev) => [...prev, { role: "user", content: message }]);
    setSending(true);
    await run(async () => {
      const res = await api.chat(message, sessionId);
      setSessionId(res.session_id);
      setStage(res.stage);
      setPending(res.pending_confirmation_id);
      setCart(res.cart);
      setMessages((prev) => [
        ...prev,
        {
          role: "assistant",
          content: res.reply,
          trace: res.tool_trace,
          parser: res.parser_used,
          stage: res.stage,
        },
      ]);
      await refresh();
    });
    setSending(false);
  }

  const clearCart = () =>
    run(async () => {
      setCart(await api.clearCart());
      setPending(null);
      setStage("browse");
    });

  const cancelOrder = (id) =>
    run(async () => {
      try {
        await api.cancelOrder(id);
      } finally {
        await refresh();
      }
    });

  const mintToken = () =>
    run(async () => {
      const res = await api.mintMcpToken("Claude");
      await refresh();
      return res.token;
    });

  const revokeToken = (prefix) =>
    run(async () => {
      await api.revokeToken(prefix);
      // Revoking the token this page signed in with ends the session, so check it still works.
      try {
        await api.me();
      } catch (err) {
        if (err.status !== 401) throw err;
        logOut();
        return;
      }
      await refresh();
    });

  const menu = { user, busy, onSwitch: (p) => run(() => signInAs(p)), onEdit: editProfile, onLogout: logOut };
  const active = orders.find(isActive);
  const panel = (
    <OrderPanel
      user={user}
      cart={cart}
      active={active}
      usual={usual}
      pending={pending}
      stage={stage}
      busy={busy}
      onSend={(text) => {
        // Keep the sheet open when a second confirmation may follow.
        if (!pending || text === "no") sheet.current?.close();
        send(text);
      }}
      onClear={clearCart}
      onCancel={cancelOrder}
    />
  );

  const barLabel = cart.items?.length
    ? [`${cart.item_count} ${cart.item_count === 1 ? "item" : "items"}, ${rupees(cart.total_rs)}`, pending ? "Review and place" : "View cart"]
    : active
      ? [`${statusLabel(active.status)}, ${active.eta_remaining_min} min to go`, "Track order"]
      : null;

  if (signedOut || path === "/signin") {
    return <SignIn busy={busy} slow={slow} error={error} onClearError={() => setError("")} onEnter={(getSession) => run(() => enter(getSession))} />;
  }

  return (
    <div className="flex h-dvh overflow-hidden">
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="px-4 pt-3 sm:px-8 sm:pt-5">
          <div className="flex flex-wrap items-center justify-between gap-x-6 gap-y-1">
            <a
              {...linkTo("/")}
              className="type-wide flex min-h-[44px] items-center gap-2.5 text-xl font-extrabold tracking-[-0.01em]"
            >
              <DietMark veg className="h-6 w-6" />
              Twiggy Genie
            </a>
            <div className="lg:hidden">
              <DinerMenu compact {...menu} />
            </div>
            <nav aria-label="Main" className="-mx-1 flex w-full gap-1 sm:w-auto">
              {TABS.map((t) => (
                <button
                  key={t.id}
                  type="button"
                  aria-current={tab === t.id ? "page" : undefined}
                  onClick={() => setTab(t.id)}
                  className={`min-h-[44px] rounded-lg px-3 font-medium transition-colors ${
                    tab === t.id ? "text-ink underline decoration-leaf decoration-[3px] underline-offset-8" : "text-steel-deep hover:text-ink"
                  }`}
                >
                  {t.label}
                </button>
              ))}
            </nav>
          </div>
        </header>

        {(error || slow) && (
          <div className="px-4 pt-3 sm:px-8">
            {error ? (
              <div role="alert" className="mx-auto flex max-w-[46rem] items-center justify-between gap-3 rounded-lg bg-chilli-wash px-4 py-2 text-chilli">
                <span>{error}</span>
                {user ? (
                  <button type="button" aria-label="Dismiss" onClick={() => setError("")} className="grid h-10 w-10 shrink-0 place-items-center">
                    <X aria-hidden="true" className="h-5 w-5" />
                  </button>
                ) : (
                  <button type="button" onClick={connect} className="min-h-[40px] shrink-0 px-2 font-semibold underline underline-offset-4">
                    Try again
                  </button>
                )}
              </div>
            ) : (
              <p role="status" className="mx-auto max-w-[46rem] rounded-lg bg-white px-4 py-3">
                Connecting to the kitchen. This can take up to a minute if nobody has ordered in a while.
              </p>
            )}
          </div>
        )}

        <main className="flex min-h-0 flex-1 flex-col">
          {tab === "chat" && (
            <Chat user={user} messages={messages} stage={stage} busy={busy} sending={sending} onSend={send}>
              {barLabel && (
                <button
                  type="button"
                  onClick={() => sheet.current?.showModal()}
                  className="mb-2 flex min-h-[52px] w-full items-center justify-between gap-3 rounded-xl bg-leaf px-4 text-white lg:hidden"
                >
                  <span>{barLabel[0]}</span>
                  <span className="font-bold text-turmeric">{barLabel[1]}</span>
                </button>
              )}
            </Chat>
          )}
          {tab === "orders" && <Orders orders={orders} busy={busy} onCancel={cancelOrder} onStart={() => setTab("chat")} />}
          {tab === "connect" && <Connect key={user?.id} tokens={tokens} busy={busy} onMint={mintToken} onRevoke={revokeToken} />}
        </main>
      </div>

      <aside aria-label="Your order" className="on-leaf relative hidden w-[25rem] shrink-0 bg-leaf text-white lg:block">
        <LeafVeins />
        <div className="relative flex h-full flex-col">
          <div className="z-10 px-5 pt-4">
            <DinerMenu {...menu} />
          </div>
          <div className="min-h-0 flex-1 overflow-y-auto px-8 pb-8 pt-8">{panel}</div>
        </div>
      </aside>

      <dialog
        ref={sheet}
        aria-label="Your order"
        onClick={(e) => e.target === sheet.current && sheet.current.close()}
        className="on-leaf fixed inset-x-0 bottom-0 top-auto m-0 max-h-[88dvh] w-full max-w-none overflow-y-auto rounded-t-2xl bg-leaf p-0 text-white lg:hidden"
      >
        <div className="px-5 pb-8 pt-3">
          <div className="mb-2 flex justify-end">
            <button
              type="button"
              aria-label="Close"
              onClick={() => sheet.current?.close()}
              className="grid h-11 w-11 place-items-center rounded-lg hover:bg-leaf-deep"
            >
              <X aria-hidden="true" className="h-6 w-6" />
            </button>
          </div>
          {panel}
        </div>
      </dialog>

      <dialog
        ref={editor}
        aria-labelledby="edit-rules"
        className="m-auto max-h-[92dvh] w-[min(40rem,calc(100vw-1.5rem))] overflow-y-auto rounded-xl bg-steel p-5 text-ink sm:p-8"
      >
        <form onSubmit={saveProfile}>
          <h2 id="edit-rules" className="type-wide text-2xl font-bold">
            Edit my rules
          </h2>
          <p className="mb-6 mt-1 text-steel-deep">Saving starts a new chat and empties the cart.</p>
          <ProfileFields value={draft} onChange={setDraft} />
          {draftError && (
            <p role="alert" className="mt-6 rounded-lg bg-chilli-wash px-4 py-3 text-chilli">
              {draftError}
            </p>
          )}
          <div className="mt-8 flex gap-3">
            <button type="submit" disabled={busy} className="min-h-[52px] flex-1 rounded-lg bg-turmeric font-bold hover:bg-turmeric-dark disabled:opacity-60">
              Save rules
            </button>
            <button type="button" onClick={() => editor.current?.close()} className="min-h-[52px] rounded-lg px-5 font-semibold hover:bg-steel-dark">
              Keep old rules
            </button>
          </div>
        </form>
      </dialog>
    </div>
  );
}
