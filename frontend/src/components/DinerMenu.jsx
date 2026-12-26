import React, { useEffect, useRef, useState } from "react";
import { ChevronDown } from "lucide-react";
import { DINERS, findDiner } from "../demo";
import { DietMark, displayName, rulesFor } from "./ui";

export default function DinerMenu({ user, busy, onSwitch, onEdit, onLogout, compact = false }) {
  const [open, setOpen] = useState(false);
  const root = useRef(null);

  useEffect(() => {
    if (!open) return;
    const onPointer = (e) => !root.current?.contains(e.target) && setOpen(false);
    const onKey = (e) => e.key === "Escape" && setOpen(false);
    document.addEventListener("pointerdown", onPointer);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("pointerdown", onPointer);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  if (!user) return null;
  const current = findDiner(user);

  return (
    <div ref={root} className="relative">
      <button
        type="button"
        onClick={() => setOpen(!open)}
        aria-expanded={open}
        className={
          compact
            ? "flex min-h-[44px] items-center gap-2 rounded-lg bg-white px-3 font-medium"
            : "flex w-full items-start gap-3 rounded-lg px-3 py-2.5 text-left transition-colors hover:bg-leaf-deep/50"
        }
      >
        <DietMark veg={user.diet !== "nonveg"} className={compact ? "h-4 w-4" : "mt-1 h-5 w-5"} />
        {compact ? (
          <span className="max-w-[7rem] truncate">{displayName(user.name).split(" ")[0]}</span>
        ) : (
          <span className="flex-1">
            <span className="block text-lg font-semibold leading-snug">Ordering for {displayName(user.name)}</span>
            <span className="block text-[0.9rem] leading-snug text-leaf-mist">{rulesFor(user)}</span>
          </span>
        )}
        <ChevronDown
          aria-hidden="true"
          className={`h-5 w-5 shrink-0 transition-transform ${compact ? "" : "mt-1"} ${open ? "rotate-180" : ""}`}
        />
      </button>

      {open && (
        <div
          className={`absolute top-full z-30 mt-1 rounded-lg bg-white p-1.5 text-ink shadow-[0_12px_32px_rgb(13_40_28/0.3)] ${
            compact ? "right-0 w-[min(20rem,calc(100vw-2rem))]" : "inset-x-0"
          }`}
        >
          <div className="mb-1.5 flex gap-1 border-b border-steel-dark pb-1.5">
            {[
              ["Edit my rules", onEdit],
              ["Log out", onLogout],
            ].map(([label, act]) => (
              <button
                key={label}
                type="button"
                disabled={busy}
                onClick={() => {
                  setOpen(false);
                  act();
                }}
                className="min-h-[44px] flex-1 rounded-md px-3 text-left font-semibold hover:bg-steel disabled:opacity-50"
              >
                {label}
              </button>
            ))}
          </div>
          <p className="px-3 pb-1.5 pt-2 text-[0.9rem] text-steel-deep">Demo diners. Switching starts a new chat and cart.</p>
          {DINERS.map((d) => (
            <button
              key={d.profile.name}
              type="button"
              disabled={busy}
              aria-current={d === current}
              onClick={() => {
                setOpen(false);
                onSwitch(d.profile);
              }}
              className={`flex w-full items-start gap-3 rounded-md px-3 py-2.5 text-left hover:bg-steel disabled:opacity-50 ${
                d === current ? "bg-steel" : ""
              }`}
            >
              <DietMark veg={d.profile.diet !== "nonveg"} className="mt-1 h-4 w-4" />
              <span>
                <span className="block font-semibold leading-snug">{d.profile.name}</span>
                <span className="block text-[0.9rem] leading-snug text-steel-deep">{rulesFor(d.profile)}</span>
              </span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
