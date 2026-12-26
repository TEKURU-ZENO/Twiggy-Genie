// Demo diners. Every prompt here has been run against the official dataset for that profile.
export const DINERS = [
  {
    profile: { name: "Dev", diet: "veg", allergens: ["peanut"], default_budget: 600, city: "bengaluru" },
    prompts: [
      { text: "Order pani puri", note: "Finds a dish and prices it" },
      { text: "Something veg and spicy under 300 in 30 minutes", note: "Too fast to deliver, so Genie offers the closest match" },
      { text: "Order peanut chikki", note: "Refused because of the peanut allergy" },
      { text: "Do plate masala dosa bhej do", note: "Understands Hinglish, then stops at the ₹600 limit" },
    ],
  },
  {
    profile: { name: "Asha", diet: "jain", allergens: [], default_budget: 800, city: "mumbai" },
    prompts: [
      { text: "A light jain lunch", note: "Only looks at dishes marked Jain" },
      { text: "Order idli sambar", note: "Finds a dish and prices it" },
      { text: "Order 5 idli sambar", note: "Stops at the ₹800 limit" },
      { text: "Get me food", note: "Too vague, so Genie asks one question" },
    ],
  },
  {
    profile: { name: "Rohan", diet: "nonveg", allergens: [], default_budget: 4000, city: "delhi" },
    prompts: [
      { text: "Order butter chicken under 400", note: "Finds a dish within the price" },
      { text: "Order egg fried rice", note: "Then try “something less spicy”" },
      { text: "Order 8 butter chicken", note: "Over ₹2,000, so Genie asks twice" },
      { text: "Get me food", note: "Too vague, so Genie asks one question" },
    ],
  },
];

export function findDiner(user) {
  return DINERS.find((d) => d.profile.diet === user?.diet && d.profile.city === user?.city) || DINERS[0];
}
