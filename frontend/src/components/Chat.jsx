import React, { useEffect, useRef, useState } from "react";
import { ArrowUp, Check, ChevronRight, X } from "lucide-react";
import { findDiner } from "../demo";
import { RichText } from "./ui";

const TOOL_LABEL = {
  search_restaurants: "Searched restaurants",
  get_menu: "Checked a menu",
  add_to_cart: "Updated the cart",
  view_cart: "Read the cart",
  preview_order: "Priced the order",
  place_order: "Placed the order",
  track_order: "Tracked the order",
  cancel_order: "Cancelled the order",
};

const BLOCK_LABEL = {
  ALLERGEN_CONFLICT: "Stopped by the allergy rule",
  ALLERGEN_UNKNOWN: "Stopped: allergens not listed",
  DIET_CONFLICT: "Stopped by the diet rule",
  BUDGET_EXCEEDED: "Stopped by the budget limit",
  HIGH_VALUE_ACK_REQUIRED: "Needs a second confirmation",
  RESTAURANT_CLOSED: "Stopped: restaurant is closed",
  QUANTITY_INVALID: "Stopped by the quantity limit",
  CART_LIMIT_EXCEEDED: "Stopped by the cart limit",
  CONFIRMATION_EXPIRED: "Stopped: confirmation expired",
  CART_CHANGED: "Stopped: cart changed since the price check",
};

function followUps(stage, prompts) {
  switch (stage) {
    case "awaiting_relax":
      return [
        { label: "Yes, add it", text: "yes" },
        { label: "No thanks", text: "no" },
      ];
    case "awaiting_confirm":
      return [{ text: "Make it two" }, { text: "Something less spicy" }];
    case "awaiting_high_value_confirm":
      return [];
    case "cart":
      return [{ text: "Make it one" }, { text: "Something less spicy" }];
    case "ordered":
      return [{ text: "Where is my order?" }];
    default:
      return prompts.slice(0, 3);
  }
}

function Steps({ message }) {
  const { trace, parser, stage } = message;
  if (!trace?.length) return null;
  const blocked = trace.find((t) => !t.ok);
  return (
    <details className="group mt-2 text-[0.9rem]">
      <summary
        className={`inline-flex min-h-[32px] cursor-pointer list-none items-center gap-1 rounded-md pr-2 [&::-webkit-details-marker]:hidden ${
          blocked ? "bg-chilli-wash pl-1.5 font-medium text-chilli" : "text-steel-deep hover:text-ink"
        }`}
      >
        <ChevronRight aria-hidden="true" className="h-4 w-4 transition-transform group-open:rotate-90" />
        {blocked
          ? BLOCK_LABEL[blocked.error_code] || "A step didn't go through"
          : `How Genie got here (${trace.length} ${trace.length === 1 ? "step" : "steps"})`}
      </summary>
      <ol className="mt-2 space-y-1.5 border-l-2 border-steel-dark pl-4">
        {trace.map((t, i) => (
          <li key={i} className="flex gap-2">
            {t.ok ? (
              <Check aria-label="Done" className="mt-1 h-4 w-4 shrink-0 text-leaf" />
            ) : (
              <X aria-label="Stopped" className="mt-1 h-4 w-4 shrink-0 text-chilli" />
            )}
            <span>
              {TOOL_LABEL[t.tool] || t.tool}
              {t.summary && <span className="text-steel-deep">: {t.summary}</span>}
              <span className="block text-[0.8rem] text-steel-deep">
                {t.tool}
                {t.error_code && ` returned ${t.error_code}`}
              </span>
            </span>
          </li>
        ))}
        <li className="text-[0.8rem] text-steel-deep">
          Message read by {parser}. Stage is now {stage}.
        </li>
      </ol>
    </details>
  );
}

function Start({ user, prompts, busy, onSend }) {
  return (
    <div className="flex min-h-full flex-col justify-end pb-2">
      <h1 className="type-wide max-w-[14ch] text-[clamp(2.1rem,5.2vw,3.4rem)] font-bold leading-[1.02] tracking-[-0.02em]">
        What would you like to eat?
      </h1>
      <p className="mt-4 max-w-[46ch] text-lg leading-snug text-steel-deep">
        Say it in English or Hinglish. Genie sticks to your diet, allergies and budget, and nothing is ordered until you
        confirm it.
      </p>
      <ul className="mt-8 grid gap-2 sm:grid-cols-2">
        {prompts.map((p) => (
          <li key={p.text}>
            <button
              type="button"
              disabled={busy || !user}
              onClick={() => onSend(p.text)}
              className="h-full w-full rounded-lg bg-white px-4 py-3 text-left transition-colors hover:bg-leaf hover:text-white disabled:opacity-60 [&:hover>span+span]:text-leaf-mist"
            >
              <span className="block font-semibold leading-snug">{p.text}</span>
              <span className="mt-0.5 block text-[0.9rem] leading-snug text-steel-deep">{p.note}</span>
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}

export default function Chat({ user, messages, stage, busy, sending, onSend, children }) {
  const [input, setInput] = useState("");
  const scroller = useRef(null);
  const prompts = findDiner(user).prompts;
  const started = messages.length > 0;
  const lastSent = messages.findLast((m) => m.role === "user")?.content;
  const unused = prompts.filter((p) => !messages.some((m) => m.content === p.text));
  const suggestions = followUps(stage, unused).filter((p) => p.text !== lastSent);

  // Stay on the newest message, also when the cart bar or suggestions change the space available.
  useEffect(() => {
    const el = scroller.current;
    if (!el || !started) return;
    const toEnd = () => {
      el.scrollTop = el.scrollHeight;
    };
    toEnd();
    const observer = new ResizeObserver(toEnd);
    observer.observe(el);
    return () => observer.disconnect();
  }, [messages, sending, started]);

  function submit(e) {
    e.preventDefault();
    if (!input.trim() || busy || !user) return;
    onSend(input);
    setInput("");
  }

  return (
    <section aria-label="Chat with Genie" className="flex min-h-0 flex-1 flex-col">
      <div ref={scroller} className="min-h-0 flex-1 overflow-y-auto px-4 [scrollbar-gutter:stable_both-edges] sm:px-8">
        <div className="mx-auto h-full max-w-[46rem]">
          {!started ? (
            <Start user={user} prompts={prompts} busy={busy} onSend={onSend} />
          ) : (
            <div role="log" aria-live="polite" className="space-y-6 py-6">
              {messages.map((m, i) =>
                m.role === "user" ? (
                  <p
                    key={i}
                    className="ml-auto w-fit max-w-[85%] whitespace-pre-wrap break-words rounded-2xl rounded-br-sm bg-white px-4 py-2.5"
                  >
                    {m.content}
                  </p>
                ) : (
                  <div key={i} className="max-w-[62ch]">
                    <p className="whitespace-pre-wrap break-words leading-relaxed">
                      <RichText>{m.content}</RichText>
                    </p>
                    <Steps message={m} />
                  </div>
                )
              )}
              {sending && (
                <p className="text-steel-deep">
                  Checking menus
                  <span aria-hidden="true" className="thinking">
                    <span>.</span>
                    <span>.</span>
                    <span>.</span>
                  </span>
                </p>
              )}
            </div>
          )}
        </div>
      </div>

      <div className="px-4 pb-4 pt-3 sm:px-8 sm:pb-6">
        <div className="mx-auto max-w-[46rem]">
          {children}
          {started && !sending && (
            <div className="mb-2 flex gap-2 overflow-x-auto p-1 [scrollbar-width:none]">
              {suggestions.map((p) => (
                <button
                  key={p.text}
                  type="button"
                  disabled={busy}
                  onClick={() => onSend(p.text)}
                  className="min-h-[40px] shrink-0 rounded-lg border border-steel-dark px-3 text-[0.95rem] transition-colors hover:border-white hover:bg-white disabled:opacity-60"
                >
                  {p.label || p.text}
                </button>
              ))}
            </div>
          )}
          <form onSubmit={submit} className="flex items-center gap-2 rounded-xl bg-white p-2 focus-within:ring-2 focus-within:ring-leaf">
            <label htmlFor="message" className="sr-only">
              Message Genie
            </label>
            <input
              id="message"
              value={input}
              onChange={(e) => setInput(e.target.value)}
              maxLength={2000}
              autoComplete="off"
              placeholder="A dish, a budget, a time limit"
              className="min-h-[44px] min-w-0 flex-1 bg-transparent px-3 placeholder:text-steel-deep focus:outline-none"
            />
            <button
              type="submit"
              aria-label="Send"
              disabled={busy || !user || !input.trim()}
              className="grid h-11 w-11 shrink-0 place-items-center rounded-lg bg-leaf text-white transition-colors hover:bg-leaf-deep disabled:bg-steel disabled:text-steel-deep"
            >
              <ArrowUp aria-hidden="true" className="h-5 w-5" />
            </button>
          </form>
        </div>
      </div>
    </section>
  );
}
