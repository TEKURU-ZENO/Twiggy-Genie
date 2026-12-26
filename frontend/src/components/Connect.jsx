import React, { useState } from "react";
import { Check, Copy } from "lucide-react";
import { api } from "../api";

const KIND_LABEL = { mcp: "For connected apps", session: "Web sign-in", eval: "Demo sign-in" };

function CopyBlock({ label, text }) {
  const [state, setState] = useState("idle");
  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
      setState("copied");
    } catch {
      setState("failed");
    }
    setTimeout(() => setState("idle"), 1800);
  }
  return (
    <div className="mt-3">
      <div className="flex items-center justify-between gap-3">
        <span className="font-medium">{label}</span>
        <button
          type="button"
          onClick={copy}
          aria-live="polite"
          aria-label={state === "idle" ? `Copy ${label}` : undefined}
          className="inline-flex min-h-[40px] items-center gap-1.5 rounded-md px-3 font-medium text-leaf hover:bg-white"
        >
          {state === "copied" ? <Check aria-hidden="true" className="h-4 w-4" /> : <Copy aria-hidden="true" className="h-4 w-4" />}
          {state === "copied" ? "Copied" : state === "failed" ? "Select it to copy" : "Copy"}
        </button>
      </div>
      <pre className="overflow-x-auto rounded-lg bg-white p-4 font-mono text-[0.8rem] leading-relaxed">{text}</pre>
    </div>
  );
}

export default function Connect({ tokens, busy, onMint, onRevoke }) {
  const [minted, setMinted] = useState("");
  const url = api.mcpUrl();
  const bearer = minted || "<YOUR_TOKEN>";
  const config = JSON.stringify(
    { mcpServers: { "twiggy-genie": { url, headers: { Authorization: `Bearer ${bearer}` } } } },
    null,
    2
  );

  return (
    <section className="min-h-0 flex-1 overflow-y-auto px-4 pb-10 pt-6 sm:px-8">
      <div className="mx-auto max-w-[46rem]">
        <h1 className="type-wide text-3xl font-bold tracking-[-0.01em]">Order from Claude</h1>
        <p className="mt-2 max-w-[56ch] text-lg leading-snug text-steel-deep">
          Connect Claude, Cursor or any MCP client. The same diet, allergy, budget and confirmation rules apply there.
        </p>

        <h2 className="mt-8 text-xl font-semibold">1. Create a token</h2>
        <p className="mt-1 max-w-[56ch] text-steel-deep">
          It lets an app order as you, so treat it like a password. You’ll only see it once.
        </p>
        {minted ? (
          <CopyBlock label="Your token" text={minted} />
        ) : (
          <button
            type="button"
            disabled={busy}
            onClick={async () => setMinted((await onMint()) || "")}
            className="mt-4 min-h-[48px] rounded-lg bg-leaf px-5 font-semibold text-white hover:bg-leaf-deep disabled:opacity-60"
          >
            Create token
          </button>
        )}

        <h2 className="mt-10 text-xl font-semibold">2. Add Genie to your app</h2>
        <CopyBlock
          label="Claude Code command"
          text={`claude mcp add --transport http twiggy-genie ${url} --header "Authorization: Bearer ${bearer}"`}
        />
        <CopyBlock label="Config for Cursor and other clients" text={config} />

        <h2 className="mt-10 text-xl font-semibold">Your tokens</h2>
        <ul className="mt-2 divide-y divide-steel-dark">
          {tokens.map((t) => (
            <li key={t.token_prefix} className="flex min-h-[64px] items-center justify-between gap-4 py-2">
              <div className="min-w-0">
                <p className="font-medium">{t.label || "Untitled"}</p>
                <p className="text-[0.9rem] text-steel-deep">
                  {KIND_LABEL[t.kind] || t.kind}, ID {t.token_prefix}
                </p>
              </div>
              {t.revoked_at ? (
                <span className="shrink-0 px-3 text-steel-deep">Revoked</span>
              ) : (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => onRevoke(t.token_prefix)}
                  className="min-h-[40px] shrink-0 rounded-md px-3 font-medium text-chilli hover:bg-chilli-wash"
                >
                  Revoke
                </button>
              )}
            </li>
          ))}
        </ul>
      </div>
    </section>
  );
}
