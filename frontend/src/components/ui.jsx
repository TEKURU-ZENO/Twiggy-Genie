import React from "react";

const DIET_LABEL = { veg: "Vegetarian", nonveg: "Non-vegetarian", eggetarian: "Eggetarian", jain: "Jain" };

export const dietLabel = (diet) => DIET_LABEL[diet] || diet;
export const titleCase = (s = "") => s.replace(/\b\w/g, (c) => c.toUpperCase());
export const displayName = (name = "") => name.replace(/\s*\(.*\)\s*$/, "") || "Guest";

export function rupees(value) {
  const n = Number(value) || 0;
  return `₹${n.toLocaleString("en-IN", {
    minimumFractionDigits: Number.isInteger(n) ? 0 : 2,
    maximumFractionDigits: 2,
  })}`;
}

export function rulesFor(user) {
  const allergens = (user.allergens || []).map((a) => `no ${a.replace(/_/g, " ")}`);
  const budget = user.default_budget_rs ?? user.default_budget;
  return [dietLabel(user.diet), ...allergens, `up to ${rupees(budget)}`, titleCase(user.city)].join(", ");
}

// The mark printed on every food packet in India: green circle for veg, brown triangle for non-veg.
export function DietMark({ veg, className = "h-4 w-4" }) {
  const color = veg ? "#1B7F3B" : "#8A3B12";
  return (
    <svg viewBox="0 0 16 16" className={`shrink-0 ${className}`} role="img" aria-label={veg ? "Veg" : "Non-veg"}>
      <rect x="0.9" y="0.9" width="14.2" height="14.2" fill="#fff" stroke={color} strokeWidth="1.8" />
      {veg ? <circle cx="8" cy="8" r="3.6" fill={color} /> : <path d="M8 4.1 12 11.4H4Z" fill={color} />}
    </svg>
  );
}

// Genie replies use a little markdown: **bold**, *italic* and `code`.
export function RichText({ children }) {
  return String(children)
    .split(/(\*\*[^*]+\*\*|\*[^*\n]+\*|`[^`]+`)/g)
    .map((part, i) => {
      if (/^\*\*.+\*\*$/.test(part)) return <strong key={i} className="font-semibold">{part.slice(2, -2)}</strong>;
      if (/^\*.+\*$/.test(part)) return <em key={i}>{part.slice(1, -1)}</em>;
      if (/^`.+`$/.test(part)) return <span key={i}>{part.slice(1, -1)}</span>;
      return part;
    });
}

export const ORDER_STEPS = [
  { status: "PLACED", label: "Placed" },
  { status: "ACCEPTED", label: "Accepted" },
  { status: "PREPARING", label: "Preparing" },
  { status: "OUT_FOR_DELIVERY", label: "On the way" },
  { status: "DELIVERED", label: "Delivered" },
];

export const statusLabel = (status) =>
  status === "CANCELLED" ? "Cancelled" : ORDER_STEPS.find((s) => s.status === status)?.label || status;
export const isActive = (order) => !["DELIVERED", "CANCELLED"].includes(order.status);
export const canCancel = (order) => ["PLACED", "ACCEPTED"].includes(order.status);
export const clock = (iso) => new Date(iso).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
