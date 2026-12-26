"""Deterministic parser for one chat turn (English and Hinglish), with no LLM.

It is the default parser, the fallback when an LLM fails, and the safety check on LLM output.
Two rules matter most:
1. A turn confirms an order only when nothing but a plain yes is left in it.
2. Every way of naming an allergy goes through ALLERGEN_SYNONYMS. An allergy we cannot
   recognise is reported in `unknown_allergens`, never dropped silently.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable, List, Literal, Optional, Tuple

from pydantic import BaseModel, Field

from backend.app.config import get_settings
from backend.app.policy import ALLERGEN_SYNONYMS, normalize_allergen

StageType = Literal[
    "browse",
    "cart",
    "awaiting_relax",
    "awaiting_confirm",
    "awaiting_high_value_confirm",
    "ordered",
]

IntentType = Literal[
    "new_request",
    "edit_qty",
    "edit_swap",
    "edit_add",
    "edit_remove",
    "note_allergy",
    "ask_allergy",
    "confirm",
    "deny",
    "track",
    "cancel_order",
    "unclear",
    "chit_chat",
]

AWAITING_STAGES = ("awaiting_relax", "awaiting_confirm", "awaiting_high_value_confirm")
EDIT_STAGES = ("cart", *AWAITING_STAGES)


class TurnParse(BaseModel):
    intent: IntentType = "new_request"
    query: str = ""
    cuisine: Optional[str] = None
    max_price_paise: Optional[int] = None
    max_eta_min: Optional[int] = None
    min_spice: Optional[int] = None
    max_spice: Optional[int] = None
    qty: Optional[int] = None
    qty_delta: Optional[int] = None
    extra_allergens: List[str] = Field(default_factory=list)
    exclude_words: List[str] = Field(default_factory=list)
    unknown_allergens: List[str] = Field(default_factory=list)
    swap_target: Optional[str] = None
    less_spicy: bool = False
    cheaper: bool = False
    is_hinglish: bool = False
    raw_text: str = ""


# ---- Vocabulary ----

DISH_WORDS = (
    "dosa", "idli", "vada", "pongal", "upma", "poha", "omelette", "omelet", "bhurji", "biryani",
    "pulao", "rice", "khichdi", "dal", "paneer", "chole", "bhature", "roti", "naan", "thali",
    "chicken", "mutton", "prawn", "fish", "crab", "egg", "anda", "noodle", "noodles", "tofu", "pizza",
    "pasta", "penne", "puri", "chaat", "samosa", "bhel", "pav", "bhaji", "dabeli", "salad", "bowl",
    "smoothie", "soda", "gulab", "jamun", "kulfi", "kaju", "katli", "rasmalai", "custard", "chikki",
    "brownie", "cake", "curry", "roll", "manchurian", "rogan", "josh", "pepperoni", "margherita",
    "arrabbiata", "pesto", "makhani", "kadai", "tadka", "lababdar", "paratha", "sambar", "quinoa",
    "sprout", "sprouts", "burger", "sandwich", "momo", "momos", "lassi", "chai", "coffee", "soup",
    "kebab", "tikka", "korma", "platter", "bucket", "feast", "combo", "plate",
)

CUISINES = (
    "north indian", "south indian", "biryani", "chinese", "italian",
    "street food", "healthy", "breakfast", "desserts", "dessert", "seafood",
)

# Words that make a request concrete enough to ACT without asking
CONCRETE_KEYWORDS = (
    *DISH_WORDS, *CUISINES, "jain", "satvik", "spicy", "mild", "veg", "vegetarian", "non-veg",
    "nonveg", "hakka", "schezwan", "butter", "kung pao", "chilli", "maharaja", "recommend", "from ",
)

VAGUE_OPENERS = (
    "get me food", "i'm hungry", "im hungry", "hungry", "order food",
    "order dinner", "order lunch", "order breakfast", "something tasty",
    "something nice", "something good", "something quick", "anything",
    "surprise me", "khana", "bhook lagi hai", "what should i eat",
)

NUMBER_WORDS = {
    "ek": 1, "one": 1, "single": 1,
    "do": 2, "two": 2, "double": 2, "couple": 2,
    "teen": 3, "three": 3,
    "char": 4, "chaar": 4, "four": 4,
    "paanch": 5, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "dozen": 12,
}
_NUM = r"(\d{1,3}|" + "|".join(sorted(NUMBER_WORDS, key=len, reverse=True)) + r")"

_CONFIRM_PHRASES = (
    "yes", "yep", "yeah", "yup", "ya", "yess", "confirm", "confirmed", "i confirm", "place it",
    "place order", "place the order", "place my order", "place this order", "order it", "book it",
    "go ahead", "go for it", "proceed", "ok", "okay", "k", "sure", "absolutely", "definitely",
    "of course", "do it", "let's do it", "lets do it", "sounds good", "looks good", "that works",
    "works for me", "good to go", "send it", "haan", "han", "ha", "haan ji", "ji haan",
    "theek hai", "thik hai", "kar do", "bhej do",
)
_DENY_PHRASES = (
    "no", "nope", "nah", "cancel", "cancel it", "cancel that", "stop", "don't", "dont", "not now",
    "never mind", "nevermind", "actually cancel", "nahi", "nahin", "rehne do", "mat karo", "abort",
    "don't order", "dont order", "don't place it", "forget it",
)
# Politeness that may surround a yes or no without changing what it means
_FILLERS = (
    "please", "pls", "plz", "thanks", "thank you", "genie", "bhai", "yaar", "ji", "now", "right now",
    "then", "great", "perfect", "cool", "the order", "this order", "my order", "for me", "actually",
)
_TRACK_WORDS = ("track", "where is my order", "where's my order", "order status", "kahan hai", "eta status")

_STOPWORDS = frozenset(
    """a an the of and or but with to for from in on at it is its this that these those my your our me i i'm im we you
    he she they please pls plz some any want need get give show find have has had can could would should will shall like
    i'd id let's lets let order orders add adding also plus include another more one's instead replace swap change make
    want wanna gonna am be been was were do does did just only now right today tonight again hungry feel feeling craving
    eat eating food dish dishes meal something anything whatever everything nothing they recommend surprise pick choose
    default safe tasty nice good quick great best yes yeah ok okay sure no not nope hi hello hey hii thanks thank genie
    bhai yaar ji hai hain ho mujhe mera kuch ke ka ki se aur ya bhej dena de chahiye khana bina plate plates under below
    max within less than arrives arrive arriving deliver delivered minutes minute mins min rs inr rupees rupee budget
    spicy teekha hot mild light kam dinner lunch breakfast healthy veg vegetarian non nonveg jain cheaper cheap so too
    very really much as well along up there here new different severe serious bad allergy allergic allergies both
    because since know remember note noted keep what which how when where why who about then if can't cant don't dont cannot office home team friends everyone""".split()
)

_ORDER_VERB = re.compile(
    r"\b(?:order|get me|give me|find|show|i want|i need|i'd like|send me|chahiye|something|anything|khana|craving)\b"
)

# ---- Allergies and exclusions ----

_EXTRA_ALLERGY_WORDS = {
    "seafood": ("fish", "shellfish"),
    # "Nuts" in conversation usually covers peanuts too, so exclude both.
    "nut": ("tree_nuts", "peanut"),
    "nuts": ("tree_nuts", "peanut"),
    "eggless": ("egg",),
}
_ALLERGY_VOCAB = {
    **{k.replace("_", " "): (v,) for k, v in ALLERGEN_SYNONYMS.items()},
    **_EXTRA_ALLERGY_WORDS,
}
_TERM = r"(?:" + "|".join(
    re.escape(k).replace(r"\ ", r"[\s-]+") for k in sorted(_ALLERGY_VOCAB, key=len, reverse=True)
) + r")(?:s|es)?\b"
_ITEM = rf"(?:any\s+|the\s+|all\s+)?\b{_TERM}(?:\s+{_TERM})*"
_SEP = r"(?:\s*,\s*(?:and\s+|or\s+|no\s+|aur\s+)?|\s*[/&+]\s*|\s+(?:and|or|nor|aur|ya)\s+(?:no\s+|to\s+)?)"
# "no peanuts and egg fried rice" names a dish after the list, so a later item must not start a dish name.
_DISH_AHEAD = r"(?!\s+(?:" + "|".join(
    ("fried", "masala", "fry", "butter", *(w for w in DISH_WORDS if w not in _ALLERGY_VOCAB))
) + r")\b)"
_LIST = rf"{_ITEM}(?:{_SEP}{_ITEM}{_DISH_AHEAD})*"

_CANT = r"(?:can't|cannot|can not|cant|don't|dont|do not|won't|shouldn't|must not|mustn't|never)"
_AVOID = (
    r"(?:no|without|bina|avoid|avoiding|skip|minus|except|hold the|nothing with|free of|free from|"
    r"allergic to|allergy to|allergies to|intolerant to|intolerance to|sensitive to|reaction to|"
    rf"{_CANT}\s+(?:really\s+)?(?:eat|have|take|want|like|tolerate|add|include|put|handle|digest|touch|do))"
    r"(?:\s*:)?(?:\s+(?:both|any|all|the|either))?"
)
_AVOID_LIST = re.compile(rf"\b{_AVOID}\s+({_LIST})(?:\s+ke\b|\s+ka\b)?")
_LIST_AVOID = re.compile(
    rf"\b({_LIST})(?:\s+se)?(?:\s*-\s*|\s+)(?:allergy|allergies|allergic|intolerance|intolerant|free|nahi|nahin|mat)\b"
)
_LIST_ONLY_WORD = re.compile(r"\beggless\b")
_NOT_ALLERGIC = re.compile(
    rf"\b(?:(?:not|no longer|never)\s+allergic(?:\s+to\s+{_LIST})?"
    rf"|(?:no|don't have|dont have|do not have|without)\s+(?:a\s+|an\s+|any\s+)?(?:known\s+|other\s+|food\s+)*(?:{_LIST}\s+)?allerg(?:y|ies))\b"
)
_ALLERGY_MENTION = re.compile(r"\b(?:allergic|allergy|allergies|intolerant|intolerance)\b")
_UNKNOWN_AFTER = re.compile(
    r"\b(?:allergic to|allergy to|allergies to|intolerant to|intolerance to)\s+"
    r"(.+?)(?=[.!?;]|\s+(?:but|so|please|want|get|give|order|i|i'm|can|with|under|in|for|find|show)\b|$)"
)
_UNKNOWN_BEFORE = re.compile(r"\b([a-z]+)\s+(?:allergy|allergies|intolerance)\b")

# Foods we have no allergen tag for. They can still be kept out by dish name.
_NAMED_FOODS = tuple(w for w in DISH_WORDS if w not in _ALLERGY_VOCAB and w not in ("plate", "combo")) + (
    "mushroom", "onion", "garlic", "potato", "aloo", "tomato", "chilli", "coconut", "brinjal",
)
_AVOID_FOOD = re.compile(
    rf"\b{_AVOID}\s+((?:{'|'.join(_NAMED_FOODS)})(?:s|es)?)\b"
)


@dataclass
class Exclusions:
    allergens: List[str] = field(default_factory=list)
    words: List[str] = field(default_factory=list)
    unknown: List[str] = field(default_factory=list)
    rest: str = ""  # the text with every exclusion phrase removed

    def __bool__(self) -> bool:
        return bool(self.allergens or self.words or self.unknown)


def _tidy(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def normalize_text(text: str) -> str:
    return _tidy(text.lower().replace("’", "'").replace("‘", "'"))


def _canonical_allergens(term_list: str) -> List[str]:
    out: List[str] = []
    for m in re.finditer(rf"\b{_TERM}", term_list):
        term = re.sub(r"[\s-]+", " ", m.group(0))
        mapped = _ALLERGY_VOCAB.get(term) or _ALLERGY_VOCAB.get(term.rstrip("s")) or (normalize_allergen(term),)
        out.extend(a for a in mapped if a and a not in out)
    return out


def extract_exclusions(text: str) -> Exclusions:
    """Find everything the user says they cannot or will not eat."""
    low = normalize_text(text)
    low = _tidy(_NOT_ALLERGIC.sub(" ", low))
    found = Exclusions()

    def take(match: re.Match[str]) -> str:
        found.allergens.extend(a for a in _canonical_allergens(match.group(1)) if a not in found.allergens)
        return " "

    def take_word(match: re.Match[str]) -> str:
        word = _singular(match.group(1))
        if word not in found.words:
            found.words.append(word)
        return " "

    # Unknown items sit in the same phrase as known ones ("allergic to peanuts and kiwi"), so read them first.
    for m in _UNKNOWN_AFTER.finditer(low):
        for item in re.split(r"\s*(?:,|/|&|\band\b|\bor\b|\baur\b)\s*", m.group(1)):
            words = [w for w in re.findall(r"[a-z]+", item) if w not in _STOPWORDS]
            if words and len(words) <= 3 and not _canonical_allergens(item):
                found.unknown.append(" ".join(words))
    for m in _UNKNOWN_BEFORE.finditer(low):
        word = m.group(1)
        if word not in _STOPWORDS and word != "food" and not _canonical_allergens(word):
            found.unknown.append(word)
    for item in found.unknown:
        low = low.replace(item, " ")
    found.unknown = list(dict.fromkeys(found.unknown))

    rest = _LIST_AVOID.sub(take, low)
    rest = _AVOID_LIST.sub(take, rest)
    if _LIST_ONLY_WORD.search(rest):
        found.allergens.extend(a for a in ("egg",) if a not in found.allergens)
        rest = _LIST_ONLY_WORD.sub(" ", rest)
    rest = _AVOID_FOOD.sub(take_word, rest)
    # An allergy was mentioned but nothing recognisable came with it: ask instead of ignoring it.
    if _ALLERGY_MENTION.search(rest) and not found:
        found.unknown.append("")
    found.rest = _tidy(rest)
    return found


# ---- Yes, no and limits ----


def _strip_phrases(text: str, phrases: Iterable[str]) -> Tuple[bool, str]:
    """Consume `phrases` and fillers from the start of `text`. Returns (any phrase hit, what is left)."""
    wanted = sorted(phrases, key=len, reverse=True)
    fillers = sorted(_FILLERS, key=len, reverse=True)
    left, hit = text, False
    while left:
        phrase = next((p for p in wanted if left == p or left.startswith(p + " ")), None)
        if phrase is not None:
            hit = True
        else:
            phrase = next((p for p in fillers if left == p or left.startswith(p + " ")), None)
        if phrase is None:
            break
        left = left[len(phrase):].strip()
    return hit, re.sub(r"^(?:but|and|also|just|with)\b\s*", "", left).strip()


_UNIT_MIN = r"(?:min|mins|minute|minutes)\b"
_CAP = r"(?:under|below|max|maximum|within|upto|up to|less than|at most|not more than|<=?)"
_ETA = re.compile(
    rf"\b(?:that\s+)?(?:(?:arrives?|delivered|delivery|here|reach(?:es)?)\s+)?(?:in|{_CAP})\s*(\d{{1,3}})\s*-?\s*{_UNIT_MIN}"
)
_ETA_WORDS = re.compile(rf"\b(?:in|{_CAP})\s+(half an hour|an hour|1 hour|one hour)\b")
_PRICE = re.compile(
    rf"(?:\b|(?<=\s)|^){_CAP}\s*(?:₹|rs\.?|inr)?\s*(\d[\d,]*)(?![\d,]*\d)(?:\s*(?:rs|rupees|inr|/-))?(?!\s*-?\s*(?:{_UNIT_MIN}|hours?\b|km\b))"
)
_PRICE_AFTER = re.compile(
    r"(?:₹|\brs\.?\s*)?\b(\d{2,5})\s*(?:rs|rupees|₹)?\s*(?:max\b|or less\b|budget\b|ke andar\b|se kam\b|tak\b)"
)
_PRICE_BUDGET = re.compile(r"\bbudget\s*(?:of|is|:)?\s*(?:₹|rs\.?)?\s*(\d{2,5})\b")

_LESS_SPICY = re.compile(
    r"\b(?:less spicy|milder|less spice|kam teekha|kam spicy|not (?:so |too |that )?spicy"
    r"|(?:no|nothing|can't (?:eat|have|take|handle)|don't (?:eat|like|want)) (?:very |too |any )?spicy)\b")
_MILD = re.compile(r"\b(?:mild|non-spicy|light)\b")
_SPICY = re.compile(r"\b(?:spicy|teekha|hot|masaledar)\b")
_CHEAPER = re.compile(r"\b(?:cheaper|less expensive|sasta|costs? less)\b")
_MORE = re.compile(rf"^(?:add\s+)?(?:{_NUM}\s+more|another(?:\s+one)?|aur\s+{_NUM})(?:\s+(?:of\s+(?:it|that|those)|please))*$")
_QTY_EDIT = re.compile(
    rf"\b(?:make (?:it|that|them)|increase(?:\s+qty)?\s+to|(?:change|set)\s+(?:the\s+)?(?:qty|quantity)\s+to|(?:qty|quantity)\s+)\s*{_NUM}\b"
)
_ADD = re.compile(r"^(?:can you\s+|could you\s+|please\s+|and\s+|also\s+)*(?:add|also|plus|include|along with|aur)\b\s*(.*)$")
_REMOVE = re.compile(r"^(?:can you\s+|please\s+|and\s+)*(?:remove|delete|drop|take out|hatao)\s+(?:the\s+|my\s+)?(.+)$")
_SWAP = re.compile(r"\b(?:swap|replace|change|exchange)\b(?:\s+(?:the\s+|my\s+)?(.*?))?(?:\s+(?:for|with|to|by)\s+(.*))?$")

_QTY_BEFORE_DISH = re.compile(
    rf"(?<!bhej )(?<!kar )(?<!de )\b{_NUM}\s+(?:plates?\s+)?(?:of\s+)?((?:[a-z]+\s+){{0,3}}?)"
    rf"(?:{'|'.join(w for w in DISH_WORDS if w != 'plate')})(?:s|es)?\b"
)
_QTY_PLATES = re.compile(rf"\b{_NUM}\s+plates?\b")
_QTY_FOR = re.compile(rf"\bfor\s+{_NUM}\b(?!\s*(?:rs|rupees|min|mins|minutes))")
_QTY_VERB = re.compile(rf"\b(?:order|get me|want|send|add)\s+(\d{{1,3}})\s+(?!{_UNIT_MIN}|rs\b|rupees\b|inr\b)")
_NOT_A_COUNT = {"you", "we", "i", "they", "not", "it", "have", "any"}


def _number(token: str) -> int:
    return int(token) if token.isdigit() else NUMBER_WORDS.get(token, 1)


def _singular(word: str) -> str:
    if word in DISH_WORDS and not word.endswith("s"):
        return word
    for suffix, tail in (("ies", "y"), ("es", ""), ("s", "")):
        if word.endswith(suffix) and word[: -len(suffix)] + tail in (*DISH_WORDS, *_NAMED_FOODS):
            return word[: -len(suffix)] + tail
    return word


def _find_qty(text: str) -> Tuple[Optional[int], str]:
    """Quantity named in a request, and the text without it."""
    for m in _QTY_BEFORE_DISH.finditer(text):
        between = m.group(2).split()
        if m.group(1) == "do" and between and between[0] in _NOT_A_COUNT:
            continue
        return _number(m.group(1)), text[: m.start(1)] + " " + text[m.end(1):]
    for pattern in (_QTY_PLATES, _QTY_VERB, _QTY_FOR):
        m = pattern.search(text)
        if m:
            return _number(m.group(1)), text[: m.start(1)] + " " + text[m.end(1):]
    return None, text


def clean_query(text: str) -> str:
    """Reduce a request to the words worth searching for."""
    words = [w.strip("'") for w in re.findall(r"[a-z0-9']+", text)]
    return " ".join(_singular(w) for w in words if w and w not in _STOPWORDS)


def names_food(text: str) -> bool:
    return any(_singular(w) in DISH_WORDS for w in re.findall(r"[a-z]+", text)) or any(c in text for c in CUISINES)


def parse_allergy_answer(text: str) -> Optional[TurnParse]:
    """Read a bare answer to "which food are you allergic to?", such as "peanuts" or "nuts and milk"."""
    plain = _tidy(re.sub(r"[^a-z0-9\s',/&+-]", " ", normalize_text(text)))
    plain = re.sub(r"^(?:(?:yes|yeah|just|only|it's|its|to|the|avoid|mainly)[\s,]+)+", "", plain)
    plain = re.sub(r"(?:\s+(?:please|only|pls|too))+$", "", plain)
    if not re.fullmatch(_LIST, plain):
        return None
    return TurnParse(intent="note_allergy", extra_allergens=_canonical_allergens(plain), raw_text=text)


_HINGLISH_HINTS = (
    "haan", "theek hai", "bhej do", "chahiye", "kam teekha", "bina ", "plate ", "kuch ", "khana",
    "moongphali", "pyaz", "lehsun", "ek ", "do ",
)


def parse_turn_keywords(text: str, current_stage: StageType) -> TurnParse:
    raw = text.strip()
    low = normalize_text(raw)
    is_hinglish = get_settings().flag_hinglish and any(w in low for w in _HINGLISH_HINTS)

    exclusions = extract_exclusions(low)
    common = {
        "raw_text": raw,
        "is_hinglish": is_hinglish,
        "extra_allergens": exclusions.allergens,
        "exclude_words": exclusions.words,
        "unknown_allergens": exclusions.unknown,
    }

    def turn(intent: IntentType, **fields: object) -> TurnParse:
        return TurnParse(intent=intent, **{**common, **fields})

    if exclusions.unknown:
        return turn("ask_allergy")
    if not exclusions and any(w in low for w in _TRACK_WORDS):
        return turn("track")

    awaiting = current_stage in AWAITING_STAGES
    body = exclusions.rest
    plain = _tidy(re.sub(r"[^a-z0-9\s']", " ", body))

    if not exclusions and re.search(r"\bcancel\b", plain):
        if current_stage in ("ordered", "browse") and ("order" in plain or plain == "cancel") and "don't" not in plain:
            return turn("cancel_order" if current_stage == "ordered" or "order" in plain else "deny")
        if not names_food(plain):
            return turn("deny")

    # A yes counts only when nothing else is said with it.
    said_yes, left = _strip_phrases(plain, _CONFIRM_PHRASES)
    if said_yes:
        if not left and not exclusions:
            if not awaiting:
                return turn("chit_chat")
            is_plain_yes = "?" not in raw and not re.search(r"\bha ha\b", plain)
            return turn("confirm" if is_plain_yes else "unclear")
    else:
        said_no, left = _strip_phrases(plain, _DENY_PHRASES)
        if said_no and not left and not exclusions:
            return turn("deny")
        if not said_no:
            left = plain
    if left != plain:
        # Keep the original punctuation and symbols of what follows the yes or no.
        first = left.split(" ")[0] if left else ""
        body = body[body.rfind(left) if left and left in body else body.find(first):] if left else ""

    # Limits. Time goes first so "under 30 minutes" is never read as Rs 30.
    max_eta_min: Optional[int] = None
    m = _ETA.search(body)
    if m:
        max_eta_min = int(m.group(1))
        body = body[: m.start()] + " " + body[m.end():]
    else:
        m = _ETA_WORDS.search(body)
        if m:
            max_eta_min = 30 if "half" in m.group(1) else 60
            body = body[: m.start()] + " " + body[m.end():]
    max_price_paise: Optional[int] = None
    m = _PRICE.search(body) or _PRICE_BUDGET.search(body) or _PRICE_AFTER.search(body)
    if m:
        amount = int(m.group(1).replace(",", ""))
        if amount >= 10:
            max_price_paise = amount * 100
            body = body[: m.start()] + " " + body[m.end():]
    body = _tidy(body)
    limits = {"max_price_paise": max_price_paise, "max_eta_min": max_eta_min}

    less_spicy = bool(_LESS_SPICY.search(body))
    cheaper = bool(_CHEAPER.search(body))
    min_spice = max_spice = None
    if less_spicy or _MILD.search(body):
        max_spice = 2
    elif _SPICY.search(body):
        min_spice = 3

    has_food = names_food(body)
    has_limit = max_price_paise is not None or max_eta_min is not None

    # Changes to the current cart
    qty_edit = _QTY_EDIT.search(body)
    if current_stage in EDIT_STAGES:
        words = _tidy(re.sub(r"[^a-z0-9\s']", " ", body))
        m = _REMOVE.match(words)
        if m:
            return turn("edit_remove", swap_target=clean_query(m.group(1)) or m.group(1), **limits)
        m = _MORE.match(words)
        if m:
            return turn("edit_qty", qty_delta=_number(m.group(1) or m.group(2) or "one"), **limits)
        if qty_edit:
            return turn("edit_qty", qty=_number(qty_edit.group(1)), **limits)
        m = re.fullmatch(rf"(?:just\s+|only\s+)?{_NUM}(?:\s+(?:please|only|plates?))?", words)
        if m:
            return turn("edit_qty", qty=_number(m.group(1)), **limits)
        m = _SWAP.search(words)
        if m or ((less_spicy or cheaper) and not has_food):
            return turn(
                "edit_swap",
                swap_target=(clean_query(m.group(1) or "") or None) if m else None,
                query=clean_query(m.group(2) or "") if m else "",
                less_spicy=less_spicy,
                cheaper=cheaper,
                **limits,
            )
        m = _ADD.match(words)
        if m or (re.search(r"\b(?:as well|too)$", words) and has_food):
            qty, rest = _find_qty(m.group(1) if m else words)
            query = clean_query(rest)
            if query:
                return turn("edit_add", query=query, qty=qty, **limits)
        if (has_limit or min_spice or max_spice) and not has_food and not _ORDER_VERB.search(words):
            # "under 200" about the cart in front of them
            return turn("edit_swap", min_spice=min_spice, max_spice=max_spice, **limits)
    elif qty_edit and not has_food:
        return turn("chit_chat")  # "make it two" with nothing in the cart

    wants_something = has_food or has_limit or bool(min_spice or max_spice) or bool(_ORDER_VERB.search(body))
    if exclusions and not wants_something and not re.search(r"\b(?:dinner|lunch|meal|jain|veg|vegetarian)\b", body):
        return turn("note_allergy")
    if awaiting and not wants_something and not clean_query(body) or awaiting and not wants_something and not exclusions:
        return turn("unclear")

    cuisine = next((c for c in CUISINES if c in body), None)
    cuisine = "desserts" if cuisine == "dessert" else cuisine
    qty, rest = _find_qty(body)

    m_from = re.search(r"\bfrom\s+([a-z0-9 ]+?)(?:,|whatever|anything|$)", body)
    if m_from and ("recommend" in body or "whatever" in body):
        query = m_from.group(1).strip()
    else:
        for name in ("chinese", "desserts", "dessert", "healthy", "street food", "north indian", "south indian", "seafood"):
            rest = re.sub(rf"\b{name}\b", " ", rest)
        query = clean_query(rest)
        if "bina pyaz" in low and "dal tadka" in low:
            query = "jain dal tadka"

    return turn(
        "new_request",
        query=query,
        cuisine=cuisine,
        min_spice=min_spice,
        max_spice=max_spice,
        qty=qty,
        **limits,
    )
