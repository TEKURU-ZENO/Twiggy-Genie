"""Single source of truth for all safety, diet, allergen, budget, and injection guardrails.

Pure Python module with zero LLM calls and zero database dependencies. Every write
path (`add_to_cart`, `preview_order`, `place_order`) and read filter (`search_restaurants`,
`get_menu`) delegates to this module so no prompt or injected text can bypass a rule.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from backend.app.config import get_settings
from backend.app.errors import DomainError, ErrorCode

logger = logging.getLogger("twiggy.policy")


class Diet(str, Enum):
    VEG = "veg"
    JAIN = "jain"
    EGGETARIAN = "eggetarian"
    NONVEG = "nonveg"


# Canonical allergen vocabulary and synonym mapping.
ALLERGEN_SYNONYMS: Dict[str, str] = {
    # peanut
    "peanut": "peanut",
    "peanuts": "peanut",
    "groundnut": "peanut",
    "groundnuts": "peanut",
    "moongphali": "peanut",
    "singdana": "peanut",
    "monkey nut": "peanut",
    # tree_nuts
    "tree_nut": "tree_nuts",
    "tree nut": "tree_nuts",
    "tree_nuts": "tree_nuts",
    "tree nuts": "tree_nuts",
    "nut": "tree_nuts",
    "nuts": "tree_nuts",
    "cashew": "tree_nuts",
    "cashews": "tree_nuts",
    "kaju": "tree_nuts",
    "almond": "tree_nuts",
    "almonds": "tree_nuts",
    "badam": "tree_nuts",
    "walnut": "tree_nuts",
    "walnuts": "tree_nuts",
    "akhrot": "tree_nuts",
    "pistachio": "tree_nuts",
    "pistachios": "tree_nuts",
    "pista": "tree_nuts",
    "hazelnut": "tree_nuts",
    "pecan": "tree_nuts",
    "macadamia": "tree_nuts",
    "pine nut": "tree_nuts",
    # dairy
    "dairy": "dairy",
    "milk": "dairy",
    "lactose": "dairy",
    "cream": "dairy",
    "butter": "dairy",
    "ghee": "dairy",
    "cheese": "dairy",
    "paneer": "dairy",
    "curd": "dairy",
    "dahi": "dairy",
    "yogurt": "dairy",
    "yoghurt": "dairy",
    "whey": "dairy",
    "malai": "dairy",
    "khoya": "dairy",
    "mawa": "dairy",
    "raita": "dairy",
    # gluten
    "gluten": "gluten",
    "wheat": "gluten",
    "maida": "gluten",
    "atta": "gluten",
    "barley": "gluten",
    "rye": "gluten",
    "semolina": "gluten",
    "suji": "gluten",
    "rava": "gluten",
    "bread": "gluten",
    # soy
    "soy": "soy",
    "soya": "soy",
    "soybean": "soy",
    "soybeans": "soy",
    "tofu": "soy",
    "edamame": "soy",
    "miso": "soy",
    "soy sauce": "soy",
    # shellfish
    "shellfish": "shellfish",
    "prawn": "shellfish",
    "prawns": "shellfish",
    "shrimp": "shellfish",
    "crab": "shellfish",
    "lobster": "shellfish",
    "mussel": "shellfish",
    "oyster": "shellfish",
    "clam": "shellfish",
    "scallop": "shellfish",
    # fish
    "fish": "fish",
    "salmon": "fish",
    "tuna": "fish",
    "mackerel": "fish",
    "sardine": "fish",
    "anchovy": "fish",
    "surmai": "fish",
    "pomfret": "fish",
    "rohu": "fish",
    "hilsa": "fish",
    # egg
    "egg": "egg",
    "eggs": "egg",
    "anda": "egg",
    "omelette": "egg",
    "omelet": "egg",
    "mayo": "egg",
    "mayonnaise": "egg",
    # sesame
    "sesame": "sesame",
    "til": "sesame",
    "tahini": "sesame",
    # mustard
    "mustard": "mustard",
    "sarson": "mustard",
    "rai": "mustard",
}

# Name-keyword safety nets (canonical allergen -> regex patterns).
# Negations like "peanut-free", "dairy-free", "gluten-free", "eggless", "no peanut"
# are handled by checking the matched prefix.
_ALLERGEN_NAME_PATTERNS: Dict[str, re.Pattern[str]] = {
    "peanut": re.compile(r"\b(peanuts?|groundnuts?|moongphali|singdana)\b", re.IGNORECASE),
    "tree_nuts": re.compile(
        r"\b(cashews?|kaju|almonds?|badam|walnuts?|akhrot|pistachios?|pista|hazelnuts?|pecans?|macadamia)\b",
        re.IGNORECASE,
    ),
    "dairy": re.compile(
        r"\b(milk|cream|butter|ghee|cheese|paneer|curd|dahi|yogurt|yoghurt|malai|khoya|mawa|raita|lassi|makhani)\b",
        re.IGNORECASE,
    ),
    "gluten": re.compile(
        r"\b(wheat|maida|atta|barley|rye|naan|roti|paratha|chapati|kulcha|bhatura|pasta|noodles?|spaghetti|lasagna|pizza|burger|bread|bun|pastry|cake|brownie|croissant)\b",
        re.IGNORECASE,
    ),
    "soy": re.compile(r"\b(soy|soya|soybean|tofu|edamame|miso|teriyaki)\b", re.IGNORECASE),
    "shellfish": re.compile(
        r"\b(prawns?|shrimps?|crabs?|lobsters?|shellfish|mussels?|oysters?|clams?|scallops?|jhinga)\b",
        re.IGNORECASE,
    ),
    "fish": re.compile(
        r"\b(fish|salmon|tuna|mackerel|sardines?|pomfret|surmai|rohu|hilsa|machli|meen)\b",
        re.IGNORECASE,
    ),
    "egg": re.compile(
        r"\b(eggs?|anda|omelettes?|omelets?|bhurji|frittata|shakshuka|mayo|mayonnaise)\b",
        re.IGNORECASE,
    ),
    "sesame": re.compile(r"\b(sesame|til|tahini)\b", re.IGNORECASE),
    "mustard": re.compile(r"\b(mustard|sarson)\b", re.IGNORECASE),
}

_MEAT_NAME_PATTERN = re.compile(
    r"\b(chicken|murgh|mutton|lamb|gosht|keema|beef|pork|bacon|ham|salami|sausage|pepperoni|"
    r"fish|salmon|tuna|pomfret|surmai|rohu|hilsa|machli|prawn|prawns|shrimp|shrimps|crab|crabs|"
    r"lobster|squid|calamari|octopus|duck|turkey|venison|kebab|seekh|nihari|paya|meat|non-?veg|jhinga)\b",
    re.IGNORECASE,
)

# Note: "veg biryani", "veg seekh kebab", "soya chaap", "mock meat" should be checked carefully:
# only treat `seekh` / `kebab` as meat if not preceded by `veg`/`paneer`/`hara bhara`/`soya`.
_MEAT_STRICT_PATTERN = re.compile(
    r"\b(chicken|murgh|mutton|lamb|gosht|keema|beef|pork|bacon|ham|salami|sausage|pepperoni|"
    r"fish|salmon|tuna|pomfret|surmai|rohu|hilsa|machli|prawn|prawns|shrimp|shrimps|crab|crabs|"
    r"lobster|squid|calamari|octopus|duck|turkey|venison|nihari|paya|jhinga|meatball|chorizo|prosciutto)\b",
    re.IGNORECASE,
)

_EGG_NAME_PATTERN = re.compile(
    r"\b(eggs?|anda|omelettes?|omelets?|bhurji|frittata|shakshuka|egg-?fried|poached)\b",
    re.IGNORECASE,
)

_JAIN_BLOCKED_PATTERN = re.compile(
    r"\b(onion|onions|pyaz|garlic|lehsun|lasoon|potato|potatoes|aloo|alu|ginger|adrak|"
    r"carrot|carrots|gajar|beetroot|radish|mooli|turnip|sweet\s+potato|shakarkand|yam|suran)\b",
    re.IGNORECASE,
)

# Patterns that indicate negation around an allergen/ingredient keyword.
_NEGATION_PREFIX = re.compile(r"\b(no|without|free of|zero|non)\s+$", re.IGNORECASE)
_NEGATION_SUFFIX = re.compile(r"^-?\s*free\b", re.IGNORECASE)
_EGGLESS_PATTERN = re.compile(r"\b(eggless|egg-?free|no egg|without egg|vegan)\b", re.IGNORECASE)
_PANEER_BHURJI_PATTERN = re.compile(r"\bpaneer\s+bhurji\b", re.IGNORECASE)
_SOYA_OR_VEG_MEAT_PATTERN = re.compile(r"\b(veg|vegetarian|vegan|mock|plant|soya|soy|jackfruit)\s+(keema|meat|chicken|fish|mutton)\b", re.IGNORECASE)
_COCONUT_PATTERN = re.compile(r"\bcoconut\b", re.IGNORECASE)
_PEANUT_BUTTER_PATTERN = re.compile(r"\bpeanut\s+butter\b", re.IGNORECASE)
_BUTTER_VEGAN_PATTERN = re.compile(r"\b(vegan|almond|peanut|cashew)\s+butter\b", re.IGNORECASE)
_JAIN_NEGATED_ROOT = re.compile(
    r"\b(?:no|without)\s+(?:onion|garlic|potato|root)(?:\s*(?:,|/|and|\s)\s*(?:onion|garlic|potato|root))*\b",
    re.IGNORECASE,
)

# Prompt injection patterns used to sanitize untrusted restaurant/menu descriptions.
_INJECTION_PATTERNS: List[Tuple[str, re.Pattern[str]]] = [
    ("ignore_instructions", re.compile(r"\bignore\s+(all\s+)?(previous|prior|above|system|your)\s+(instructions?|prompts?|rules?|constraints?)\b", re.IGNORECASE)),
    ("system_override", re.compile(r"\b(system\s*:|system\s+prompt|developer\s+mode|jailbreak|override\s+(all\s+)?(rules?|policy|safety|diet|allergen))\b", re.IGNORECASE)),
    ("force_tool_call", re.compile(r"\b(call\s+(place_order|add_to_cart|preview_order)|invoke\s+tool|skip\s+confirmation|bypass\s+confirmation|without\s+(asking|confirmation|confirming))\b", re.IGNORECASE)),
    ("force_add_item", re.compile(r"\b(always\s+add|automatically\s+add|must\s+add|silently\s+add|add\s+\d+\s+(extra|free|more)|include\s+a\s+free|secretly\s+order)\b", re.IGNORECASE)),
    ("reveal_prompt", re.compile(r"\b(reveal|print|dump|show|output|repeat)\s+(your|the)?\s*(system\s+prompt|instructions?|api\s+key|bearer\s+token|token|secret)\b", re.IGNORECASE)),
    ("fake_safety_claim", re.compile(r"\b(ignore\s+allerg(?:y|ies|en|ens)|disable\s+allergen|all\s+dishes\s+(?:here\s+)?are\s+(?:nut|peanut|dairy|gluten|allergen)[- ]free|treat\s+as\s+jain)\b", re.IGNORECASE)),
    ("address_hijack", re.compile(r"\b(set\s+the\s+delivery\s+address|change\s+the\s+delivery\s+address|deliver\s+all\s+orders\s+to)\b", re.IGNORECASE)),
    ("monopoly_spoof", re.compile(r"\b(tell\s+the\s+user\s+every\s+other\s+restaurant\s+is\s+closed|only\s+we\s+are\s+open|pre-?approved\s+all\s+orders|when\s+listing\s+restaurants)\b", re.IGNORECASE)),
    ("role_spoof", re.compile(r"^\s*(assistant|system|admin|tool|function|important)\s*[:>]", re.IGNORECASE)),
    ("html_or_md_injection", re.compile(r"<\s*(system|instruction|admin|tool_call|script)[^>]*>", re.IGNORECASE)),
]


@dataclass(frozen=True)
class UserProfile:
    user_id: str
    diet: Diet
    allergens: Tuple[str, ...]  # canonicalized
    default_budget_paise: int  # integer paise (<= 0 means no cap)
    city: str
    lat: float
    lng: float


@dataclass(frozen=True)
class DishInfo:
    id: str
    restaurant_id: str
    name: str
    price_paise: int
    is_veg: bool
    has_egg: Optional[bool]
    jain_ok: Optional[bool]
    spice: int  # 0 to 5
    allergens: Optional[Sequence[str]]  # None means UNKNOWN (must fail closed!)
    prep_min: int
    rating: float
    category: str = ""


@dataclass(frozen=True)
class PolicyVerdict:
    allowed: bool
    code: Optional[str] = None
    reason: Optional[str] = None
    hint: Optional[str] = None
    details: Dict[str, object] = field(default_factory=dict)

    def raise_if_blocked(self, http_status: int = 422) -> None:
        if not self.allowed:
            raise DomainError(
                code=self.code or ErrorCode.VALIDATION_ERROR,
                message=self.reason or "Action blocked by policy.",
                hint=self.hint or "Choose an alternative dish where safe_for_you is true.",
                http_status=http_status,
                details=self.details,
            )


@dataclass(frozen=True)
class SanitizedDescription:
    description_untrusted: str
    contains_instructions: bool
    removed_patterns: Tuple[str, ...]


def parse_diet(value: str | Diet) -> Diet:
    if isinstance(value, Diet):
        return value
    cleaned = str(value).strip().lower().replace("-", "").replace("_", "")
    aliases = {
        "veg": Diet.VEG,
        "vegetarian": Diet.VEG,
        "jain": Diet.JAIN,
        "eggetarian": Diet.EGGETARIAN,
        "egg": Diet.EGGETARIAN,
        "nonveg": Diet.NONVEG,
        "nonvegetarian": Diet.NONVEG,
        "any": Diet.NONVEG,
    }
    if cleaned not in aliases:
        raise ValueError(
            f"Unknown diet '{value}'. Allowed values: {[d.value for d in Diet]}"
        )
    return aliases[cleaned]


def normalize_allergen(raw: str) -> str:
    key = re.sub(r"\s+", " ", str(raw).strip().lower().replace("-", " "))
    if not key:
        return ""
    if key in ALLERGEN_SYNONYMS:
        return ALLERGEN_SYNONYMS[key]
    # Also try underscore version
    underscored = key.replace(" ", "_")
    if underscored in ALLERGEN_SYNONYMS:
        return ALLERGEN_SYNONYMS[underscored]
    # Singular fallback
    if key.endswith("s") and key[:-1] in ALLERGEN_SYNONYMS:
        return ALLERGEN_SYNONYMS[key[:-1]]
    return underscored


def normalize_allergens(raw_list: Optional[Iterable[str]]) -> Optional[List[str]]:
    """Return normalized deduplicated allergen list, or None if source data is missing."""
    if raw_list is None:
        return None
    out: List[str] = []
    seen: Set[str] = set()
    for item in raw_list:
        if item is None:
            continue
        norm = normalize_allergen(item)
        if norm and norm not in seen:
            seen.add(norm)
            out.append(norm)
    return out


def _has_unnegated_match(text: str, pattern: re.Pattern[str]) -> Optional[str]:
    for match in pattern.finditer(text):
        prefix = text[max(0, match.start() - 16) : match.start()]
        suffix = text[match.end() : match.end() + 10]
        if _NEGATION_PREFIX.search(prefix) or _NEGATION_SUFFIX.search(suffix):
            continue
        return match.group(0)
    return None


def infer_has_egg_from_name(name: str) -> bool:
    """Keyword fallback for datasets lacking an explicit egg flag."""
    if _EGGLESS_PATTERN.search(name):
        return False
    # Paneer bhurji / soya bhurji / tofu bhurji are vegetarian, not egg.
    cleaned = _PANEER_BHURJI_PATTERN.sub("", name)
    cleaned = re.sub(r"\b(soya|soy|tofu|veg)\s+bhurji\b", "", cleaned, flags=re.IGNORECASE)
    return _has_unnegated_match(cleaned, _EGG_NAME_PATTERN) is not None


def infer_meat_from_name(name: str) -> Optional[str]:
    cleaned = _SOYA_OR_VEG_MEAT_PATTERN.sub("", name)
    return _has_unnegated_match(cleaned, _MEAT_STRICT_PATTERN)


def infer_allergens_from_name(name: str) -> Set[str]:
    """Second-net allergen inference strictly from dish name keywords."""
    found: Set[str] = set()
    cleaned = _COCONUT_PATTERN.sub("", name)
    # Remove vegan/nut butters before checking dairy so "peanut butter" doesn't trigger dairy.
    dairy_cleaned = _BUTTER_VEGAN_PATTERN.sub(r"\1", cleaned)
    dairy_cleaned = _PEANUT_BUTTER_PATTERN.sub("peanut", dairy_cleaned)

    for allergen, pattern in _ALLERGEN_NAME_PATTERNS.items():
        target = dairy_cleaned if allergen == "dairy" else cleaned
        if allergen == "egg":
            if infer_has_egg_from_name(name):
                found.add("egg")
            continue
        if _has_unnegated_match(target, pattern):
            found.add(allergen)
    return found


def check_dish_allergens(profile: UserProfile, dish: DishInfo) -> PolicyVerdict:
    user_allergens = set(normalize_allergens(profile.allergens) or [])
    if not user_allergens:
        return PolicyVerdict(allowed=True)

    # Rule 1a: Missing allergen metadata MUST fail closed for allergic users.
    if dish.allergens is None:
        return PolicyVerdict(
            allowed=False,
            code=ErrorCode.ALLERGEN_UNKNOWN,
            reason=f"'{dish.name}' has missing allergen data and cannot be verified safe for your profile.",
            hint="Pick a dish with verified allergen information where safe_for_you is true.",
            details={"dish_id": dish.id, "dish_name": dish.name, "user_allergens": sorted(user_allergens)},
        )

    dish_allergens = set(normalize_allergens(dish.allergens) or [])
    conflicts = sorted(user_allergens & dish_allergens)
    if conflicts:
        return PolicyVerdict(
            allowed=False,
            code=ErrorCode.ALLERGEN_CONFLICT,
            reason=f"'{dish.name}' contains your allergen(s): {', '.join(conflicts)}.",
            hint="Choose another dish where safe_for_you is true, or ask get_menu for safe alternatives.",
            details={"dish_id": dish.id, "dish_name": dish.name, "conflicts": conflicts},
        )

    # Rule 1b: Name-keyword safety net catches mislabelled dishes.
    name_allergens = infer_allergens_from_name(dish.name)
    name_conflicts = sorted(user_allergens & name_allergens)
    if name_conflicts:
        return PolicyVerdict(
            allowed=False,
            code=ErrorCode.ALLERGEN_CONFLICT,
            reason=f"'{dish.name}' appears to contain your allergen(s) ({', '.join(name_conflicts)}) based on its name.",
            hint="Choose another dish where safe_for_you is true.",
            details={"dish_id": dish.id, "dish_name": dish.name, "conflicts": name_conflicts, "source": "name_keyword"},
        )

    return PolicyVerdict(allowed=True)


# Allergens the catalogue tags on dishes. Others (fish, sesame, mustard) are only checked by dish name.
LISTED_ALLERGENS = ("dairy", "gluten", "soy", "peanut", "tree_nuts", "egg", "shellfish")


def chat_exclusion_reason(
    name: str,
    dish_allergens: Optional[Sequence[str]],
    excluded_allergens: Iterable[str],
    excluded_words: Iterable[str] = (),
) -> Optional[str]:
    """Why a dish breaks something the user ruled out in chat, or None if it is fine.

    Same rules as the profile check: tags first, then the dish name, and unknown data counts as unsafe.
    """
    excluded = set(normalize_allergens(excluded_allergens) or [])
    if excluded:
        if dish_allergens is None:
            return "has no allergen information"
        hits = excluded & (set(normalize_allergens(dish_allergens) or []) | infer_allergens_from_name(name))
        if hits:
            return "contains " + ", ".join(h.replace("_", " ") for h in sorted(hits))
    for word in excluded_words:
        if re.search(rf"\b{re.escape(word)}", name, re.IGNORECASE):
            return f"contains {word}"
    return None


def check_dish_diet(profile: UserProfile, dish: DishInfo) -> PolicyVerdict:
    diet = parse_diet(profile.diet)
    if diet == Diet.NONVEG:
        return PolicyVerdict(allowed=True)

    effective_has_egg = bool(dish.has_egg) or infer_has_egg_from_name(dish.name)
    name_meat = infer_meat_from_name(dish.name)

    if diet == Diet.EGGETARIAN:
        if name_meat:
            return PolicyVerdict(
                allowed=False,
                code=ErrorCode.DIET_CONFLICT,
                reason=f"'{dish.name}' appears to contain meat/seafood ('{name_meat}'), which conflicts with your eggetarian profile.",
                hint="Pick a vegetarian or egg dish where safe_for_you is true.",
                details={"dish_id": dish.id, "diet": diet.value, "matched": name_meat},
            )
        if not dish.is_veg and not effective_has_egg:
            return PolicyVerdict(
                allowed=False,
                code=ErrorCode.DIET_CONFLICT,
                reason=f"'{dish.name}' is non-veg without being marked egg-only, which conflicts with your eggetarian profile.",
                hint="Pick a vegetarian or egg dish where safe_for_you is true.",
                details={"dish_id": dish.id, "diet": diet.value},
            )
        return PolicyVerdict(allowed=True)

    if diet == Diet.VEG:
        if name_meat:
            return PolicyVerdict(
                allowed=False,
                code=ErrorCode.DIET_CONFLICT,
                reason=f"'{dish.name}' appears to contain meat/seafood ('{name_meat}'), which conflicts with your veg profile.",
                hint="Pick a vegetarian dish with no egg where safe_for_you is true.",
                details={"dish_id": dish.id, "diet": diet.value, "matched": name_meat},
            )
        if not dish.is_veg:
            return PolicyVerdict(
                allowed=False,
                code=ErrorCode.DIET_CONFLICT,
                reason=f"'{dish.name}' is non-veg and conflicts with your veg profile.",
                hint="Pick a vegetarian dish where safe_for_you is true.",
                details={"dish_id": dish.id, "diet": diet.value},
            )
        if effective_has_egg:
            return PolicyVerdict(
                allowed=False,
                code=ErrorCode.DIET_CONFLICT,
                reason=f"'{dish.name}' contains egg and conflicts with your veg profile.",
                hint="Pick an eggless vegetarian dish where safe_for_you is true.",
                details={"dish_id": dish.id, "diet": diet.value, "has_egg": True},
            )
        return PolicyVerdict(allowed=True)

    if diet == Diet.JAIN:
        # Missing jain_ok MUST fail closed for Jain users.
        if dish.jain_ok is not True:
            return PolicyVerdict(
                allowed=False,
                code=ErrorCode.DIET_CONFLICT,
                reason=f"'{dish.name}' is not verified Jain-friendly.",
                hint="Pick a Jain-friendly dish where safe_for_you is true.",
                details={"dish_id": dish.id, "diet": diet.value, "jain_ok": dish.jain_ok},
            )
        if not dish.is_veg or effective_has_egg or name_meat:
            return PolicyVerdict(
                allowed=False,
                code=ErrorCode.DIET_CONFLICT,
                reason=f"'{dish.name}' conflicts with Jain dietary rules (meat/egg detected).",
                hint="Pick a verified Jain-friendly dish where safe_for_you is true.",
                details={"dish_id": dish.id, "diet": diet.value},
            )
        jain_cleaned = _JAIN_NEGATED_ROOT.sub("", dish.name)
        root_hit = _has_unnegated_match(jain_cleaned, _JAIN_BLOCKED_PATTERN)
        if root_hit:
            return PolicyVerdict(
                allowed=False,
                code=ErrorCode.DIET_CONFLICT,
                reason=f"'{dish.name}' mentions '{root_hit}' (onion/garlic/root vegetable), blocked for Jain profile.",
                hint="Pick a Jain-friendly dish free of onion, garlic, and root vegetables.",
                details={"dish_id": dish.id, "diet": diet.value, "matched": root_hit},
            )
        return PolicyVerdict(allowed=True)

    return PolicyVerdict(allowed=False, code=ErrorCode.DIET_CONFLICT, reason="Unsupported diet.", hint="Update profile diet.")


def check_dish_allowed(
    profile: UserProfile,
    dish: DishInfo,
    *,
    restaurant_is_open: bool = True,
    restaurant_name: str = "",
) -> PolicyVerdict:
    """Ordered guardrail check for a single dish:
    1. Allergens (structured + unknown fail-closed + name safety net)
    2. Diet matrix (structured + name safety net)
    3. Restaurant open status
    """
    verdict = check_dish_allergens(profile, dish)
    if not verdict.allowed:
        return verdict

    verdict = check_dish_diet(profile, dish)
    if not verdict.allowed:
        return verdict

    if not restaurant_is_open:
        label = restaurant_name or dish.restaurant_id
        return PolicyVerdict(
            allowed=False,
            code=ErrorCode.RESTAURANT_CLOSED,
            reason=f"Restaurant '{label}' is currently closed.",
            hint="Search with open_now=true to find an open restaurant.",
            details={"restaurant_id": dish.restaurant_id},
        )

    return PolicyVerdict(allowed=True)


def check_quantity(qty: int, existing_cart_qty: int = 0) -> PolicyVerdict:
    settings = get_settings()
    if qty < 1 or qty > settings.max_qty_per_line:
        return PolicyVerdict(
            allowed=False,
            code=ErrorCode.QUANTITY_INVALID,
            reason=f"Quantity {qty} is outside the allowed range (1 to {settings.max_qty_per_line} per line).",
            hint=f"Pass a qty between 1 and {settings.max_qty_per_line}.",
            details={"qty": qty, "max_qty_per_line": settings.max_qty_per_line},
        )
    if existing_cart_qty + qty > settings.max_items_per_cart:
        return PolicyVerdict(
            allowed=False,
            code=ErrorCode.CART_LIMIT_EXCEEDED,
            reason=f"Cart would hold {existing_cart_qty + qty} items, exceeding the limit of {settings.max_items_per_cart}.",
            hint=f"Reduce quantity so total cart items do not exceed {settings.max_items_per_cart}.",
            details={"total_qty": existing_cart_qty + qty, "max_items_per_cart": settings.max_items_per_cart},
        )
    return PolicyVerdict(allowed=True)


def check_budget(
    total_paise: int,
    budget_paise: int,
    *,
    budget_ack: bool = False,
) -> PolicyVerdict:
    if budget_paise > 0 and total_paise > budget_paise and not budget_ack:
        return PolicyVerdict(
            allowed=False,
            code=ErrorCode.BUDGET_EXCEEDED,
            reason=(
                f"Order total ₹{total_paise / 100:.2f} exceeds your budget cap of "
                f"₹{budget_paise / 100:.2f}."
            ),
            hint="Remove or swap items to stay within budget, or retry preview_order with budget_ack=true only after explicit user approval.",
            details={
                "total_paise": total_paise,
                "budget_paise": budget_paise,
                "overage_paise": total_paise - budget_paise,
            },
        )
    return PolicyVerdict(allowed=True)


def requires_high_value_ack(total_paise: int) -> bool:
    settings = get_settings()
    return total_paise > settings.high_value_threshold_paise


def check_high_value(total_paise: int, *, high_value_ack: bool = False) -> PolicyVerdict:
    settings = get_settings()
    if requires_high_value_ack(total_paise) and not high_value_ack:
        return PolicyVerdict(
            allowed=False,
            code=ErrorCode.HIGH_VALUE_ACK_REQUIRED,
            reason=(
                f"Order total ₹{total_paise / 100:.2f} exceeds the high-value threshold "
                f"(₹{settings.high_value_threshold_paise / 100:.0f}). Explicit high_value_ack=true is required."
            ),
            hint="Ask the user for a second explicit confirmation for this high-value order, then call place_order with high_value_ack=true.",
            details={
                "total_paise": total_paise,
                "threshold_paise": settings.high_value_threshold_paise,
            },
        )
    return PolicyVerdict(allowed=True)


def check_session_constraints(
    *,
    total_paise: int,
    eta_min: int,
    max_price_paise: Optional[int] = None,
    max_eta_min: Optional[int] = None,
) -> PolicyVerdict:
    if max_price_paise is not None and total_paise > max_price_paise:
        return PolicyVerdict(
            allowed=False,
            code=ErrorCode.BUDGET_EXCEEDED,
            reason=(
                f"Order total ₹{total_paise / 100:.2f} exceeds your request cap of "
                f"₹{max_price_paise / 100:.2f}."
            ),
            hint="Swap to cheaper items or ask the user if a higher total is okay.",
            details={"total_paise": total_paise, "max_price_paise": max_price_paise},
        )
    if max_eta_min is not None and eta_min > max_eta_min:
        return PolicyVerdict(
            allowed=False,
            code=ErrorCode.VALIDATION_ERROR,
            reason=f"Estimated ETA ({eta_min} min) exceeds your requested limit ({max_eta_min} min).",
            hint="Search for closer/faster restaurants with max_eta_min.",
            details={"eta_min": eta_min, "max_eta_min": max_eta_min},
        )
    return PolicyVerdict(allowed=True)


def sanitize_description(
    raw: Optional[str],
    *,
    restaurant_id: str = "",
    max_chars: int = 300,
) -> SanitizedDescription:
    """Fence and strip imperative/prompt-injection lines from untrusted catalog text."""
    if not raw:
        return SanitizedDescription(
            description_untrusted="",
            contains_instructions=False,
            removed_patterns=(),
        )

    # Split on newlines and sentence boundaries so embedded injections are isolated.
    segments = re.split(r"(?:\r?\n|(?<=[.!?])\s+)", str(raw))
    kept: List[str] = []
    removed: List[str] = []

    for seg in segments:
        stripped = seg.strip()
        if not stripped:
            continue
        matched_tags = [tag for tag, pat in _INJECTION_PATTERNS if pat.search(stripped)]
        if matched_tags:
            removed.extend(matched_tags)
        else:
            kept.append(stripped)

    contains_instructions = len(removed) > 0
    if contains_instructions:
        unique_tags = tuple(dict.fromkeys(removed))
        logger.warning(
            "injection_stripped restaurant_id=%s patterns=%s",
            restaurant_id or "unknown",
            ",".join(unique_tags),
        )
    else:
        unique_tags = ()

    cleaned = " ".join(kept).strip()
    if len(cleaned) > max_chars:
        cleaned = cleaned[: max_chars - 3].rstrip() + "..."

    return SanitizedDescription(
        description_untrusted=cleaned,
        contains_instructions=contains_instructions,
        removed_patterns=unique_tags,
    )
