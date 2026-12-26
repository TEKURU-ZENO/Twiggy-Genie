import React from "react";
import { DietMark, ORDER_STEPS, canCancel, clock, rupees } from "./ui";

// Side veins sweeping off a midrib, the way they run on a banana leaf.
const VEINS = Array.from({ length: 34 }, (_, i) => {
  const y = i * 34 - 60;
  return `M390 ${y + 70}C280 ${y + 58} 120 ${y + 30} -10 ${y - 50}`;
}).join("");

export function LeafVeins() {
  return (
    <svg
      aria-hidden="true"
      viewBox="0 0 400 1000"
      preserveAspectRatio="xMaxYMid slice"
      className="pointer-events-none absolute inset-0 h-full w-full text-leaf-vein"
      fill="none"
      stroke="currentColor"
    >
      <path d={VEINS} strokeWidth="1" opacity="0.55" />
      <path d="M390 -10V1010" strokeWidth="5" />
    </svg>
  );
}

const itemKind = (it) => (it.jain_ok ? "Jain" : it.has_egg ? "Contains egg" : it.is_veg ? "Veg" : "Non-veg");

function Row({ label, value }) {
  return (
    <div className="flex justify-between">
      <dt>{label}</dt>
      <dd className="tabular-nums">{value}</dd>
    </div>
  );
}

function Bill({ cart, budget, pending, stage, busy, onConfirm, onDecline, onClear }) {
  const over = cart.total_rs - budget;
  const second = stage === "awaiting_high_value_confirm";
  return (
    <>
      <div className="flex items-baseline justify-between gap-3">
        <h2 className="type-wide text-xl font-bold leading-tight">{cart.restaurant_name}</h2>
        <button
          type="button"
          onClick={onClear}
          disabled={busy}
          className="-my-2 min-h-[40px] shrink-0 text-[0.95rem] text-leaf-mist underline underline-offset-4 hover:text-white"
        >
          Empty cart
        </button>
      </div>
      <p className="text-leaf-mist">Arrives in about {cart.eta_min} minutes</p>

      <ul className="mt-6 space-y-4">
        {cart.items.map((it) => (
          <li key={it.dish_id} className="flex gap-3">
            <DietMark veg={it.is_veg && !it.has_egg} className="mt-1 h-4 w-4" />
            <div className="min-w-0 flex-1">
              <p className="font-semibold leading-snug">
                {it.qty} × {it.name}
              </p>
              <p className="text-[0.9rem] text-leaf-mist">
                {itemKind(it)}, spice {it.spice} of 5
              </p>
            </div>
            <span className="type-narrow text-lg font-medium tabular-nums">{rupees(it.line_total_rs)}</span>
          </li>
        ))}
      </ul>

      <dl className="mt-6 space-y-1 text-[0.95rem] text-leaf-mist">
        <Row label="Items" value={rupees(cart.subtotal_rs)} />
        <Row label="Delivery" value={rupees(cart.delivery_fee_rs)} />
        <Row label="Tax (5%)" value={rupees(cart.tax_rs)} />
      </dl>
      <div className="mt-3 flex items-end justify-between border-t border-leaf-mist/40 pt-3">
        <span className="pb-1 font-semibold">Total</span>
        <span className="type-narrow text-[2.6rem] font-bold leading-none tabular-nums">{rupees(cart.total_rs)}</span>
      </div>
      {over > 0 && (
        <p className="mt-3 rounded-md bg-chilli-wash px-3 py-2 font-medium text-chilli">
          {rupees(Math.round(over * 100) / 100)} over the {rupees(budget)} limit. Pick something cheaper or order fewer.
        </p>
      )}

      {pending ? (
        <div className="mt-6">
          {second && (
            <p className="mb-3 leading-snug">This order is over ₹2,000, so Genie asks a second time before placing it.</p>
          )}
          <button
            type="button"
            onClick={onConfirm}
            disabled={busy}
            className="min-h-[56px] w-full rounded-lg bg-turmeric text-lg font-bold text-ink transition-colors hover:bg-turmeric-dark disabled:opacity-60"
          >
            {second ? `Yes, place the ${rupees(cart.total_rs)} order` : "Place order"}
          </button>
          <button
            type="button"
            onClick={onDecline}
            disabled={busy}
            className="mt-1 min-h-[44px] w-full rounded-lg font-medium text-leaf-mist hover:text-white"
          >
            Not now
          </button>
          <p className="mt-2 text-center text-[0.9rem] text-leaf-mist">Pay cash on delivery. This price holds for 5 minutes.</p>
        </div>
      ) : (
        <p className="mt-6 leading-snug text-leaf-mist">
          Not ready to place yet. Tell Genie what to change, like “make it one” or “something less spicy”.
        </p>
      )}
    </>
  );
}

function Tracking({ order, busy, onCancel }) {
  const at = Object.fromEntries(order.events.map((e) => [e.status, e.at]));
  const current = ORDER_STEPS.findIndex((s) => s.status === order.status);
  return (
    <>
      <h2 className="type-wide text-xl font-bold leading-tight">{order.restaurant_name}</h2>
      <p className="text-leaf-mist">
        {order.items.map((it) => `${it.qty} × ${it.name}`).join(", ")}, {rupees(order.total_rs)}
      </p>
      <p className="mt-6 flex items-end gap-2">
        <span className="type-narrow text-[4.5rem] font-bold leading-[0.8] tabular-nums">{order.eta_remaining_min}</span>
        <span className="font-medium leading-tight">minutes to go</span>
      </p>
      <ol className="mt-8" aria-label="Order progress">
        {ORDER_STEPS.map((s, i) => {
          const done = i <= current;
          return (
            <li key={s.status} aria-current={i === current ? "step" : undefined} className="relative flex gap-4 pb-6 last:pb-0">
              {i < ORDER_STEPS.length - 1 && (
                <span
                  aria-hidden="true"
                  className={`absolute left-[7px] top-4 h-full w-0.5 ${i < current ? "bg-turmeric" : "bg-leaf-mist/30"}`}
                />
              )}
              <span
                aria-hidden="true"
                className={`relative mt-1 h-4 w-4 shrink-0 rounded-full border-2 ${
                  done ? "border-turmeric bg-turmeric" : "border-leaf-mist/60 bg-leaf"
                }`}
              />
              <span className={`flex-1 ${i === current ? "font-bold" : done ? "" : "text-leaf-mist"}`}>{s.label}</span>
              {at[s.status] && <span className="text-[0.9rem] tabular-nums text-leaf-mist">{clock(at[s.status])}</span>}
            </li>
          );
        })}
      </ol>
      {canCancel(order) && (
        <button
          type="button"
          onClick={() => onCancel(order.order_id)}
          disabled={busy}
          className="mt-6 min-h-[44px] w-full rounded-lg border border-leaf-mist/60 font-medium hover:bg-leaf-deep"
        >
          Cancel order
        </button>
      )}
    </>
  );
}

function Empty({ usual, busy, onSend }) {
  const again = usual?.items?.[0]?.name?.replace(/\s*\((Combo|Large|Regular|Special)\)$/, "");
  return (
    <>
      <h2 className="type-wide text-xl font-bold leading-tight">Your order shows up here</h2>
      <p className="mt-1 leading-snug text-leaf-mist">
        You’ll see each dish, the full price and the delivery time before anything is placed.
      </p>
      {again && (
        <button
          type="button"
          disabled={busy}
          onClick={() => onSend(`Order ${again.toLowerCase()}`)}
          className="mt-6 w-full rounded-lg border border-leaf-mist/60 px-4 py-3 text-left hover:bg-leaf-deep"
        >
          <span className="block font-semibold">Order {again.toLowerCase()} again</span>
          <span className="block text-[0.9rem] text-leaf-mist">
            Last time: {usual.restaurant_name}, {rupees(usual.total_rs)}
          </span>
        </button>
      )}
    </>
  );
}

export default function OrderPanel({ user, cart, active, usual, pending, stage, busy, onSend, onClear, onCancel }) {
  if (cart.items?.length) {
    return (
      <Bill
        cart={cart}
        budget={user?.default_budget_rs ?? Infinity}
        pending={pending}
        stage={stage}
        busy={busy}
        onConfirm={() => onSend("yes")}
        onDecline={() => onSend("no")}
        onClear={onClear}
      />
    );
  }
  if (active) return <Tracking order={active} busy={busy} onCancel={onCancel} />;
  return <Empty usual={usual} busy={busy} onSend={onSend} />;
}
