import React from "react";
import { ORDER_STEPS, canCancel, clock, isActive, rupees, statusLabel } from "./ui";

function Progress({ order }) {
  const at = Object.fromEntries(order.events.map((e) => [e.status, e.at]));
  const steps =
    order.status === "CANCELLED"
      ? [...ORDER_STEPS.filter((s) => at[s.status]), { status: "CANCELLED", label: "Cancelled" }]
      : ORDER_STEPS;
  return (
    <ol className="mt-4 flex gap-1.5" aria-label="Order progress">
      {steps.map((s) => {
        const done = Boolean(at[s.status]);
        const bar = s.status === "CANCELLED" ? "bg-chilli" : done ? "bg-leaf" : "bg-steel-dark";
        return (
          <li key={s.status} className="min-w-0 flex-1 text-[0.85rem] leading-tight max-sm:[font-stretch:78%]">
            <span aria-hidden="true" className={`mb-1.5 block h-1.5 rounded-full ${bar}`} />
            <span className={done ? "font-medium" : "text-steel-deep"}>{s.label}</span>
            {done && <span className="block tabular-nums text-steel-deep">{clock(at[s.status])}</span>}
          </li>
        );
      })}
    </ol>
  );
}

export default function Orders({ orders, busy, onCancel, onStart }) {
  return (
    <section className="min-h-0 flex-1 overflow-y-auto px-4 pb-10 pt-6 sm:px-8">
      <div className="mx-auto max-w-[46rem]">
        <h1 className="type-wide text-3xl font-bold tracking-[-0.01em]">My orders</h1>
        {orders.length === 0 ? (
          <div className="mt-4">
            <p className="max-w-[46ch] text-lg text-steel-deep">
              No orders yet. Once you place one, you can follow it here from the kitchen to your door.
            </p>
            <button
              type="button"
              onClick={onStart}
              className="mt-5 min-h-[48px] rounded-lg bg-leaf px-5 font-semibold text-white hover:bg-leaf-deep"
            >
              Order something
            </button>
          </div>
        ) : (
          <ul className="mt-5 space-y-3">
            {orders.map((o) => (
              <li key={o.order_id} className="rounded-xl bg-white p-5">
                <div className="flex items-start justify-between gap-4">
                  <div className="min-w-0">
                    <h2 className="text-lg font-semibold leading-snug">{o.restaurant_name}</h2>
                    <p className="text-steel-deep">{o.items.map((it) => `${it.qty} × ${it.name}`).join(", ")}</p>
                  </div>
                  <div className="shrink-0 text-right">
                    <p className="type-narrow text-xl font-semibold tabular-nums">{rupees(o.total_rs)}</p>
                    <p className="text-[0.9rem] text-steel-deep">
                      {isActive(o) ? `${o.eta_remaining_min} min to go` : statusLabel(o.status)}
                    </p>
                  </div>
                </div>
                <Progress order={o} />
                <div className="mt-3 flex min-h-[36px] items-center justify-between gap-3 text-[0.85rem] text-steel-deep">
                  <span className="break-all">Order {o.order_id}</span>
                  {canCancel(o) && (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => onCancel(o.order_id)}
                      className="min-h-[36px] shrink-0 rounded-md px-3 text-[0.95rem] font-medium text-chilli hover:bg-chilli-wash"
                    >
                      Cancel order
                    </button>
                  )}
                </div>
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  );
}
