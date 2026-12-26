// Demo diners. Every prompt here has been run against the official dataset for that profile.
export const DINERS = [
  {
    profile: { name: "Dev", diet: "veg", allergens: ["peanut"], budget: 600, city: "bengaluru" },
    prompts: [
      { text: "Order pani puri", note: "Finds a dish and prices it" },
      { text: "Something veg and spicy under 300 in 30 minutes", note: "Too fast to deliver, so Genie offers the closest match" },
      { text: "Order peanut chikki", note: "Refused because of the peanut allergy" },
      { text: "Do plate masala dosa bhej do", note: "Understands Hinglish, then stops at the ₹600 limit" },
    ],
  },
  {
    profile: { name: "Asha", diet: "jain", allergens: [], budget: 800, city: "mumbai" },
    prompts: [
      { text: "A light jain lunch", note: "Only looks at dishes marked Jain" },
      { text: "Order idli sambar", note: "Finds a dish and prices it" },
      { text: "Order 5 idli sambar", note: "Stops at the ₹800 limit" },
      { text: "Get me food", note: "Too vague, so Genie asks one question" },
    ],
  },
  {
    profile: { name: "Rohan", diet: "nonveg", allergens: [], budget: 4000, city: "delhi" },
    prompts: [
      { text: "Order butter chicken under 400", note: "Finds a dish within the price" },
      { text: "Order egg fried rice", note: "Then try “something less spicy”" },
      { text: "Order 8 butter chicken", note: "Over ₹2,000, so Genie asks twice" },
      { text: "Get me food", note: "Too vague, so Genie asks one question" },
    ],
  },
];

// Prompts for people with their own account, whatever their rules are.
const PROMPTS = [
  { text: "Something spicy under 300", note: "Finds a dish that fits your rules" },
  { text: "Something mild in 45 minutes", note: "Keeps to your time limit" },
  { text: "300 ke andar kuch teekha", note: "Understands Hinglish" },
  { text: "Get me food", note: "Too vague, so Genie asks one question" },
];

export const isDemo = (user) => Boolean(user?.email?.endsWith("@twiggy.local"));

export function findDiner(user) {
  if (!isDemo(user)) return null;
  return DINERS.find((d) => d.profile.diet === user.diet && d.profile.city === user.city) || null;
}

export const promptsFor = (user) => findDiner(user)?.prompts || PROMPTS;
