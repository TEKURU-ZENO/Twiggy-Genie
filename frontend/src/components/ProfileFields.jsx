import React from "react";
import { DietMark, titleCase } from "./ui";

export const CITIES = ["bengaluru", "chennai", "delhi", "hyderabad", "mumbai", "pune"];
const DIETS = [
  { id: "veg", label: "Vegetarian", note: "No meat, fish or egg" },
  { id: "eggetarian", label: "Eggetarian", note: "Vegetarian plus egg" },
  { id: "jain", label: "Jain", note: "Only dishes marked Jain" },
  { id: "nonveg", label: "Non-vegetarian", note: "Everything" },
];
// The first seven are tagged on the menus. The rest can only be checked by dish name.
const TAGGED = ["peanut", "tree_nuts", "dairy", "gluten", "egg", "soy", "shellfish"];
const NAME_ONLY = ["fish", "sesame", "mustard"];

export const EMPTY_PROFILE = { name: "", diet: "veg", allergens: [], budget: "600", city: "bengaluru", address: "" };

export const profileFrom = (user) => ({
  name: user.name,
  diet: user.diet,
  allergens: user.allergens || [],
  budget: String(user.default_budget_rs),
  city: user.city,
  address: user.address,
});

export const profileBody = ({ name, diet, allergens, budget, city, address }) => ({
  name: name.trim(),
  diet,
  allergens,
  default_budget_rs: Number(budget),
  city,
  address: address.trim(),
});

export const inputClass =
  "mt-1 block min-h-[48px] w-full rounded-lg border border-steel-deep/50 bg-white px-3 text-ink placeholder:text-steel-deep";

export function Field({ label, hint, ...props }) {
  return (
    <label className="block font-semibold">
      {label}
      <input className={`${inputClass} font-normal`} {...props} />
      {hint && <span className="mt-1 block text-[0.9rem] font-normal text-steel-deep">{hint}</span>}
    </label>
  );
}

export default function ProfileFields({ value, onChange }) {
  const set = (patch) => onChange({ ...value, ...patch });
  const toggle = (a) =>
    set({ allergens: value.allergens.includes(a) ? value.allergens.filter((x) => x !== a) : [...value.allergens, a] });

  return (
    <div className="space-y-6">
      <Field
        label="Name"
        required
        maxLength={120}
        autoComplete="name"
        value={value.name}
        onChange={(e) => set({ name: e.target.value })}
      />

      <fieldset>
        <legend className="font-semibold">What do you eat?</legend>
        <div className="mt-2 grid gap-2 sm:grid-cols-2">
          {DIETS.map((d) => (
            <label
              key={d.id}
              className="flex min-h-[60px] cursor-pointer items-center gap-3 rounded-lg border border-steel-deep/50 bg-white px-3 py-2 has-[:checked]:border-leaf has-[:checked]:bg-leaf has-[:checked]:text-white has-[:focus-visible]:outline has-[:focus-visible]:outline-[3px] has-[:focus-visible]:outline-offset-2 has-[:focus-visible]:outline-[#1d6fd1]"
            >
              <input
                type="radio"
                name="diet"
                className="peer sr-only"
                checked={value.diet === d.id}
                onChange={() => set({ diet: d.id })}
              />
              <DietMark veg={d.id !== "nonveg"} />
              <span className="leading-tight">
                <span className="block font-semibold">{d.label}</span>
                <span className="text-[0.9rem]">{d.note}</span>
              </span>
            </label>
          ))}
        </div>
      </fieldset>

      <fieldset>
        <legend className="font-semibold">What must Genie keep out?</legend>
        <div className="mt-2 flex flex-wrap gap-2">
          {[...TAGGED, ...NAME_ONLY].map((a) => (
            <label
              key={a}
              className="flex min-h-[44px] cursor-pointer items-center rounded-lg border border-steel-deep/50 bg-white px-4 has-[:checked]:border-chilli has-[:checked]:bg-chilli has-[:checked]:text-white has-[:focus-visible]:outline has-[:focus-visible]:outline-[3px] has-[:focus-visible]:outline-offset-2 has-[:focus-visible]:outline-[#1d6fd1]"
            >
              <input type="checkbox" className="sr-only" checked={value.allergens.includes(a)} onChange={() => toggle(a)} />
              {titleCase(a.replace("_", " ")).replace(/ N/, " n")}
            </label>
          ))}
        </div>
        {value.allergens.some((a) => NAME_ONLY.includes(a)) && (
          <p className="mt-2 text-[0.9rem] leading-snug text-chilli">
            The menus don’t list fish, sesame or mustard, so Genie can only check dish names for them.
          </p>
        )}
      </fieldset>

      <div className="grid gap-6 sm:grid-cols-2">
        <Field
          label="Most you’ll spend per order (₹)"
          type="number"
          inputMode="numeric"
          required
          min={50}
          max={100000}
          step={10}
          value={value.budget}
          onChange={(e) => set({ budget: e.target.value })}
        />
        <label className="block font-semibold">
          City
          <select className={`${inputClass} font-normal`} value={value.city} onChange={(e) => set({ city: e.target.value })}>
            {CITIES.map((c) => (
              <option key={c} value={c}>
                {titleCase(c)}
              </option>
            ))}
          </select>
        </label>
      </div>
      <Field
        label="Delivery address"
        required
        minLength={5}
        maxLength={240}
        autoComplete="street-address"
        value={value.address}
        onChange={(e) => set({ address: e.target.value })}
      />
    </div>
  );
}
