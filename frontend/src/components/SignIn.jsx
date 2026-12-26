import React, { useState } from "react";
import { api } from "../api";
import { DINERS } from "../demo";
import { linkTo, savedRequest } from "../router";
import { LeafVeins } from "./OrderPanel";
import ProfileFields, { EMPTY_PROFILE, Field, profileBody } from "./ProfileFields";
import { DietMark, rulesFor } from "./ui";

export function DinerButtons({ busy, onPick }) {
  return (
    <ul className="divide-y divide-leaf-mist/25 border-y border-leaf-mist/25">
      {DINERS.map(({ profile }) => (
        <li key={profile.name}>
          <button
            type="button"
            disabled={busy}
            onClick={() => onPick(profile)}
            className="flex min-h-[72px] w-full items-center gap-4 py-3 text-left hover:text-turmeric disabled:opacity-60"
          >
            <DietMark veg={profile.diet !== "nonveg"} className="h-6 w-6" />
            <span>
              <span className="block text-lg font-semibold leading-snug">Order as {profile.name}</span>
              <span className="block leading-snug text-leaf-mist">{rulesFor(profile)}</span>
            </span>
          </button>
        </li>
      ))}
    </ul>
  );
}

// onEnter receives a function that resolves to { token }, so App owns loading and session state.
export default function SignIn({ busy, slow, error, onClearError, onEnter }) {
  const [creating, setCreating] = useState(new URLSearchParams(window.location.search).has("new"));
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [profile, setProfile] = useState(EMPTY_PROFILE);
  const request = savedRequest();

  function submit(e) {
    e.preventDefault();
    onEnter(() =>
      creating ? api.signup({ email: email.trim(), password, ...profileBody(profile) }) : api.login(email.trim(), password)
    );
  }

  return (
    <div className="min-h-dvh lg:grid lg:grid-cols-[minmax(0,5fr)_minmax(0,7fr)]">
      <section className="on-leaf relative bg-leaf text-white">
        <LeafVeins />
        <div className="relative px-5 pb-10 pt-4 sm:px-10 lg:sticky lg:top-0 lg:pt-8">
          <a {...linkTo("/")} className="type-wide inline-flex min-h-[44px] items-center gap-2.5 text-xl font-extrabold">
            <DietMark veg className="h-6 w-6" />
            Twiggy Genie
          </a>
          {request && (
            <p className="mt-8 max-w-[30ch] text-xl font-semibold leading-snug">
              “{request}”
              <span className="mt-1 block text-[1rem] font-normal text-leaf-mist">Genie starts on this as soon as you’re in.</span>
            </p>
          )}
          <h2 className="mt-8 text-xl font-bold">Try it without an account</h2>
          <p className="mb-5 mt-1 max-w-[44ch] leading-snug text-leaf-mist">
            Pick a demo diner. Each has different rules for Genie to follow.
          </p>
          <DinerButtons busy={busy} onPick={(p) => onEnter(() => api.mintQuickEvalProfile(p))} />
        </div>
      </section>

      <main className="px-5 py-10 sm:px-10 lg:py-16">
        <form onSubmit={submit} className="mx-auto max-w-[36rem]">
          <h1 className="type-wide text-[clamp(1.9rem,4vw,2.7rem)] font-bold leading-tight tracking-[-0.02em]">
            {creating ? "Create your account" : "Log in"}
          </h1>
          <p className="mt-2 text-steel-deep">
            {creating ? "Already have one?" : "New here?"}{" "}
            <button
              type="button"
              onClick={() => {
                setCreating(!creating);
                onClearError();
              }}
              className="min-h-[44px] font-semibold text-leaf underline underline-offset-4"
            >
              {creating ? "Log in" : "Create an account"}
            </button>
          </p>

          {error && (
            <p role="alert" className="mt-4 rounded-lg bg-chilli-wash px-4 py-3 text-chilli">
              {error}
            </p>
          )}

          <div className="mt-6 space-y-6">
            <Field
              label="Email"
              type="email"
              required
              autoComplete="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
            />
            <Field
              label="Password"
              type="password"
              required
              minLength={creating ? 6 : undefined}
              hint={creating ? "At least 6 characters" : undefined}
              autoComplete={creating ? "new-password" : "current-password"}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
            {creating && <ProfileFields value={profile} onChange={setProfile} />}
          </div>

          <button
            type="submit"
            disabled={busy}
            className="mt-8 min-h-[56px] w-full rounded-lg bg-turmeric text-lg font-bold text-ink transition-colors hover:bg-turmeric-dark disabled:opacity-60"
          >
            {creating ? "Create account" : "Log in"}
          </button>
          {slow && (
            <p role="status" className="mt-4 text-steel-deep">
              Waking the server. This can take up to a minute if nobody has ordered in a while.
            </p>
          )}
        </form>
      </main>
    </div>
  );
}
