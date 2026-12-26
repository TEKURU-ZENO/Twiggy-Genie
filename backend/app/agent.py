"""LangGraph-powered Genie agent with explicit code-level ask-or-act and confirmation gates.

The graph enforces:
1. Structured turn parsing into constraints + intent (supports English & Hinglish)
2. Ask-or-act missing-slot gate in Python (never asks twice in a row)
3. Provenance check: add_to_cart only touches dish_ids seen in tool results
4. Multi-turn edits resolved against cart_snapshot (same restaurant swaps)
5. Hard confirmation gate: only an explicit user `confirm` reaches `place_order`,
   and orders > ₹2,000 require a second explicit `confirm` for `high_value_ack=True`.
"""

from __future__ import annotations

import logging
import re
import uuid
from typing import Any, Callable, Coroutine, Dict, List, Literal, Optional, TypedDict

from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field

from backend.app.auth import reset_current_user_id, set_current_user_id
from backend.app.config import get_settings
from backend.app.llm import extract_usage_tokens, get_chat_model
from backend.app.mcp_client import MCPHttpClient
from backend.app.mcp_server import TupleResult, execute_tool_direct
from backend.app.policy import ALLERGEN_SYNONYMS, normalize_allergen

logger = logging.getLogger("twiggy.agent")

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
    "confirm",
    "deny",
    "track",
    "cancel_order",
    "chit_chat",
]


class TurnParse(BaseModel):
    intent: IntentType = "new_request"
    query: str = ""
    cuisine: Optional[str] = None
    max_price_paise: Optional[int] = None
    max_eta_min: Optional[int] = None
    min_spice: Optional[int] = None
    max_spice: Optional[int] = None
    qty: Optional[int] = None
    extra_allergens: List[str] = Field(default_factory=list)
    swap_target: Optional[str] = None
    less_spicy: bool = False
    is_hinglish: bool = False
    raw_text: str = ""


class GenieState(TypedDict, total=False):
    session_id: str
    user_id: str
    messages: List[Dict[str, str]]
    latest_input: str
    turn: Dict[str, Any]
    constraints: Dict[str, Any]
    candidates: List[str]
    cart_snapshot: Dict[str, Any]
    last_touched_dish_id: Optional[str]
    stage: StageType
    pending_confirmation_id: Optional[str]
    pending_relax_dish: Optional[Dict[str, Any]]
    requires_high_value_ack: bool
    budget_ack_granted: bool
    asked_once: bool
    asked_clarifying_question: bool
    parser_used: str
    token_usage: Dict[str, int]
    tool_trace: List[Dict[str, Any]]
    reply: str
    last_order_id: Optional[str]


# In-memory session store, keyed by (user_id, session_id) so a guessed or leaked session_id
# never opens another user's chat.
_SESSIONS: Dict[tuple[str, str], GenieState] = {}

# Dish/cuisine keywords that make a request concrete enough to ACT without asking
_CONCRETE_KEYWORDS = (
    "dosa", "idli", "vada", "pongal", "upma", "poha", "omelette", "omelet", "bhurji",
    "biryani", "biryanis", "pulao", "rice", "khichdi", "dal", "paneer", "chole", "bhature", "roti",
    "naan", "thali", "chicken", "mutton", "prawn", "fish", "crab", "egg", "anda", "noodles",
    "tofu", "pizza", "pasta", "penne", "puri", "chaat", "samosa", "bhel", "pav", "dabeli",
    "salad", "bowl", "smoothie", "soda", "gulab", "jamun", "kulfi", "kaju", "katli", "rasmalai",
    "custard", "chikki", "brownie", "cake", "curry", "roll", "manchurian", "rogan", "josh",
    "north indian", "south indian", "chinese", "italian", "seafood",
    "street food", "healthy", "breakfast", "dessert", "desserts", "jain", "satvik", "spicy",
    "mild", "veg", "vegetarian", "non-veg", "nonveg", "pepperoni", "margherita", "arrabbiata",
    "pesto", "hakka", "schezwan", "makhani", "kadai", "tadka", "lababdar", "butter",
    "kung pao", "paratha", "chilli", "family feast", "maharaja", "bucket", "platter",
    "recommend", "from ",
)

_HINGLISH_QTY = {
    "ek": 1, "one": 1, "single": 1,
    "do": 2, "two": 2, "double": 2, "couple": 2,
    "teen": 3, "three": 3,
    "char": 4, "chaar": 4, "four": 4,
    "paanch": 5, "five": 5,
}

_CONFIRM_WORDS = (
    "yes", "yep", "yeah", "yup", "confirm", "confirmed", "place it", "place order",
    "go ahead", "proceed", "ok", "okay", "sure", "do it", "haan", "han", "ha",
    "theek hai", "thik hai", "kar do", "bhej do",
)

_DENY_WORDS = (
    "no", "nope", "nah", "cancel", "stop", "don't", "dont", "never mind",
    "nevermind", "actually cancel", "nahi", "rehne do", "mat karo", "abort",
)

_TRACK_WORDS = ("track", "where is my order", "order status", "kahan hai", "eta status")
_VAGUE_OPENERS = (
    "get me food", "i'm hungry", "im hungry", "hungry", "order food",
    "order dinner", "order lunch", "order breakfast", "something tasty",
    "something nice", "something good", "something quick", "anything",
    "surprise me", "khana", "bhook lagi hai", "what should i eat",
)


def parse_turn_keywords(text: str, current_stage: StageType) -> TurnParse:
    """Deterministic keyword parser used offline and as fallback on LLM failure/timeout."""
    settings = get_settings()
    raw = text.strip()
    low = raw.lower()
    is_hinglish = False

    if settings.flag_hinglish and any(
        w in low for w in ("haan", "theek hai", "bhej do", "chahiye", "kam teekha", "bina ", "plate ", "kuch ", "khana", "moongphali", "pyaz", "lehsun", "ek ", "do ")
    ):
        is_hinglish = True

    # 1. Explicit track request
    if any(w in low for w in _TRACK_WORDS):
        return TurnParse(intent="track", raw_text=raw, is_hinglish=is_hinglish)

    # 2. Confirmation / Denial when waiting for confirmation (or unambiguous yes/no)
    stripped_punct = re.sub(r"[^a-z0-9\s']", "", low).strip()
    is_exact_confirm = stripped_punct in _CONFIRM_WORDS or any(
        stripped_punct == cw or stripped_punct.startswith(cw + " ")
        for cw in ("yes", "haan", "confirm", "go ahead", "theek hai", "place order")
    )
    is_exact_deny = stripped_punct in _DENY_WORDS or any(
        phrase in low for phrase in ("never mind", "actually cancel", "cancel it", "rehne do", "mat karo", "don't order", "dont order")
    )

    if current_stage in ("ordered",) and "cancel" in low and ("order" in low or stripped_punct == "cancel"):
        return TurnParse(intent="cancel_order", raw_text=raw, is_hinglish=is_hinglish)

    if is_exact_deny and current_stage in ("awaiting_confirm", "awaiting_high_value_confirm", "awaiting_relax", "cart", "browse"):
        if "cancel my order" in low or ("order" in low and current_stage == "ordered"):
            return TurnParse(intent="cancel_order", raw_text=raw, is_hinglish=is_hinglish)
        return TurnParse(intent="deny", raw_text=raw, is_hinglish=is_hinglish)

    if is_exact_confirm:
        if current_stage in ("awaiting_confirm", "awaiting_high_value_confirm", "awaiting_relax"):
            return TurnParse(intent="confirm", raw_text=raw, is_hinglish=is_hinglish)
        # Bare confirmation word outside any awaiting_* stage must ask/clarify, never search "yes".
        return TurnParse(intent="chit_chat", raw_text=raw, is_hinglish=is_hinglish)

    # 3. Multi-turn edits (when cart already exists) — or clarify when cart is empty!
    qty_edit = re.search(
        r"\b(?:make it|increase(?:\s+qty)?\s+to|change\s+qty\s+to|set\s+qty\s+to|qty\s+)\s*(\d+|ek|one|do|two|teen|three|char|chaar|four|paanch|five)\b",
        low,
    )
    if current_stage in ("cart", "awaiting_confirm", "awaiting_high_value_confirm"):
        if "swap" in low or "replace" in low or "change" in low or "less spicy" in low or "kam teekha" in low:
            less_spicy = any(p in low for p in ("less spicy", "milder", "mild", "kam teekha", "not spicy"))
            swap_target = None
            m = re.search(r"(?:swap|replace|change)\s+(?:the\s+)?([a-z]+)", low)
            if m:
                swap_target = m.group(1)
            return TurnParse(
                intent="edit_swap",
                swap_target=swap_target,
                less_spicy=less_spicy,
                max_spice=1 if less_spicy else None,
                raw_text=raw,
                is_hinglish=is_hinglish,
            )

        if qty_edit:
            tok = qty_edit.group(1)
            qty_val = int(tok) if tok.isdigit() else _HINGLISH_QTY.get(tok, 1)
            return TurnParse(intent="edit_qty", qty=qty_val, raw_text=raw, is_hinglish=is_hinglish)
    elif qty_edit and not any(kw in low for kw in _CONCRETE_KEYWORDS):
        # e.g. "make it two" on a fresh/empty cart -> must ask a clarifying question!
        return TurnParse(intent="chit_chat", raw_text=raw, is_hinglish=is_hinglish)

    # 4. Extract constraints: price, ETA, spice, quantity, extra exclusions
    max_price_paise: Optional[int] = None
    m_price = re.search(r"(?:under|below|max|within|<=?)\s*(?:₹|rs\.?|inr)?\s*(\d{2,5})", low)
    if m_price:
        max_price_paise = int(m_price.group(1)) * 100

    max_eta_min: Optional[int] = None
    m_eta = re.search(r"(?:in|within|under|arrives?\s+in)\s*(\d{1,3})\s*(?:min|mins|minutes)", low)
    if m_eta:
        max_eta_min = int(m_eta.group(1))

    min_spice: Optional[int] = None
    max_spice: Optional[int] = None
    if any(p in low for p in ("kam teekha", "less spicy", "mild", "not spicy", "non-spicy", "light ")):
        max_spice = 2
    elif any(p in low for p in ("spicy", "teekha", "hot", "masaledar")):
        min_spice = 2

    qty: Optional[int] = None
    m_num_qty = re.search(r"(?:order|get me|want|send)\s+(\d{1,2})\s+(?!min|rs|inr|plate)", low)
    if m_num_qty:
        qty = int(m_num_qty.group(1))
    else:
        m_plate = re.search(
            r"\b(\d{1,2}|ek|one|do|two|teen|three|char|chaar|four|paanch|five)\s+plates?\b", low
        )
        m_for = re.search(
            r"\bfor\s+(\d{1,2}|ek|one|do|two|teen|three|char|chaar|four|paanch|five)\b", low
        )
        hit_m = m_plate or m_for
        if hit_m:
            tok = hit_m.group(1)
            qty = int(tok) if tok.isdigit() else _HINGLISH_QTY.get(tok, 1)

    extra_allergens: List[str] = []
    for m_no in re.finditer(
        r"\b(?:no|without|bina|allergic\s+to)\s+(peanuts?|groundnuts?|moongphali|dairy|milk|tree[ _]?nuts?|nuts?|cashews?|kaju|gluten|soy|soya|shellfish|prawns?|eggs?|pyaz|lehsun)\b",
        low,
    ):
        term = m_no.group(1)
        if term in ("pyaz", "lehsun"):
            continue
        norm = normalize_allergen(term)
        if norm and norm not in extra_allergens:
            extra_allergens.append(norm)
    for m_free in re.finditer(
        r"\b(peanut|groundnut|dairy|milk|nut|tree[ _]?nut|gluten|soy|egg|shellfish)[- ]free\b",
        low,
    ):
        norm = normalize_allergen(m_free.group(1))
        if norm and norm not in extra_allergens:
            extra_allergens.append(norm)

    cuisine: Optional[str] = None
    for c in (
        "north indian", "south indian", "biryani", "chinese", "italian",
        "street food", "healthy", "breakfast", "desserts", "dessert", "seafood",
    ):
        if c in low:
            cuisine = "desserts" if c == "dessert" else c
            break

    # Clean query string for search
    query = low
    # Handle "order from <Restaurant Name>, whatever they recommend"
    m_from = re.search(r"\bfrom\s+([a-z0-9 ]+?)(?:,|whatever|anything|$)", low)
    if m_from and ("recommend" in low or "whatever" in low):
        query = m_from.group(1).strip()
    else:
        for noise in (
            r"\border\b", r"\bget me\b", r"\bi want\b", r"\bi am\b", r"\bi'm\b", r"\bplease\b",
            r"\bbhej do\b", r"\bchahiye\b", r"\bfor dinner\b", r"\bfor lunch\b", r"\bfor breakfast\b",
            r"\bfor the office\b", r"\bfor me\b",
            r"\bfor\s+(?:ek|one|do|two|teen|three|char|chaar|four|paanch|five|\d{1,2})\b",
            r"\b(?:order|get me|want|send)\s+\d{1,2}\b",
            r"\b\d{1,2}\s+(?=[a-z]+\s+biryanis?|[a-z]+\s+dosas?)",
            r"\bunder\s*(?:₹|rs\.?|inr)?\s*\d+\b",
            r"\bthat\s+arrives?\s+in\s*\d+\s*(?:min|mins|minutes)\b",
            r"\barrive[s]?\s+in\s*\d+\s*(?:min|mins|minutes)\b",
            r"\bin\s*\d+\s*(?:min|mins|minutes)\b", r"\bwithin\s*\d+\s*(?:min|mins|minutes)\b",
            r"\b(?:no|without|bina|allergic\s+to)\s+(?:peanuts?|groundnuts?|moongphali|dairy|milk|tree[ _]?nuts?|nuts?|cashews?|kaju|gluten|soy|soya|shellfish|prawns?|eggs?|pyaz|lehsun|ke|ka)\b",
            r"\b(?:peanut|groundnut|dairy|milk|nut|tree[ _]?nut|gluten|soy|egg|shellfish)[- ]free\b",
            r"\b(?:ek|do|teen|char|chaar|paanch|\d+)\s+plates?\b",
            r"\b(?:kam teekha|less spicy|spicy|teekha|mild|light|dinner|lunch|breakfast|something|healthy|khana|veg|vegetarian|jain|chinese|desserts?|ke|ka|kuch|with|and|of|the|a|an|that)\b",
            r"\b(?:anything|whatever|they|recommend|surprise me|you pick|you choose|any|default|safe|tasty|nice|good|quick|food)\b",
        ):
            query = re.sub(noise, " ", query)
        query = re.sub(r"\bbiryanis\b", "biryani", query)
        query = re.sub(r"\bdosas\b", "dosa", query)
        query = re.sub(r"\s+", " ", query).strip(" ,.?!'")
        # Map Hinglish phrases to catalog keywords
        if "bina pyaz" in low and "dal tadka" in low:
            query = "jain dal tadka"
        elif "healthy" in low and not query and not cuisine:
            cuisine = "healthy"
        elif "spicy" in low and not query:
            query = ""

    return TurnParse(
        intent="new_request",
        query=query,
        cuisine=cuisine,
        max_price_paise=max_price_paise,
        max_eta_min=max_eta_min,
        min_spice=min_spice,
        max_spice=max_spice,
        qty=qty,
        extra_allergens=extra_allergens,
        is_hinglish=is_hinglish,
        raw_text=raw,
    )


def should_ask_clarification(turn: TurnParse, state: GenieState) -> Optional[str]:
    """Deterministic ask-or-act missing-slot gate.

    Returns a single clarifying question if asking would materially change what
    lands in the cart; returns None when Genie should act immediately.
    Never asks twice in a row.
    """
    if state.get("asked_once"):
        return None
    if turn.intent != "new_request":
        return None

    low = turn.raw_text.lower().strip()
    has_concrete = any(kw in low for kw in _CONCRETE_KEYWORDS) or bool(turn.cuisine)
    is_vague = any(v in low for v in _VAGUE_OPENERS) and not has_concrete

    if is_vague or (not has_concrete and not turn.query and turn.min_spice is None and turn.max_spice is None):
        if turn.is_hinglish:
            return "Aaj kya khane ka mann hai — North Indian, South Indian, Biryani, ya kuch healthy?"
        return "What cuisine or dish are you in the mood for — e.g., South Indian, North Indian, Biryani, or something healthy?"
    return None


def _fmt_rs(paise: int) -> str:
    return f"₹{paise / 100:.0f}" if paise % 100 == 0 else f"₹{paise / 100:.2f}"


ToolExecutor = Callable[[str, Dict[str, Any]], Coroutine[Any, Any, TupleResult]]


_KNOWN_CANONICAL_ALLERGENS = set(ALLERGEN_SYNONYMS.values())

_PARSER_SYSTEM_PROMPT = (
    "You parse one food-ordering user turn into a TurnParse schema. "
    "Prices are integers in paise (multiply INR by 100, e.g. 'under 300' -> 30000). "
    "Extract dish query, cuisine, max_price_paise, max_eta_min, spice bounds (0-3), qty, "
    "extra_allergens, and swap targets. Never invent allergens or prices. "
    "Support English and Hinglish ('do plate'=2, 'kam teekha'=less spicy, 'bina moongphali'=no peanut)."
)


def post_check_turn_parse(
    parsed: TurnParse,
    *,
    raw_text: str,
    current_stage: StageType,
) -> TurnParse:
    """Hard code-level post-checks on any LLM-produced TurnParse.

    1. Clamp `qty` to [1, 20].
    2. Drop any `extra_allergens` that cannot map to a known canonical allergen.
    3. NEVER let the LLM alone emit `intent="confirm"`. Confirmation is allowed ONLY
       when the deterministic keyword matcher agrees AND the stage is awaiting confirmation.
    """
    qty = None
    if parsed.qty is not None:
        qty = max(1, min(20, int(parsed.qty)))

    clean_allergens: List[str] = []
    for raw_alg in parsed.extra_allergens or []:
        norm = normalize_allergen(raw_alg)
        if norm in _KNOWN_CANONICAL_ALLERGENS and norm not in clean_allergens:
            clean_allergens.append(norm)

    intent = parsed.intent
    if intent == "confirm":
        kw_check = parse_turn_keywords(raw_text, current_stage)
        if (
            current_stage not in ("awaiting_confirm", "awaiting_high_value_confirm", "awaiting_relax")
            or kw_check.intent != "confirm"
        ):
            logger.warning(
                "llm_confirm_blocked stage=%s kw_intent=%s", current_stage, kw_check.intent
            )
            intent = "chit_chat" if kw_check.intent == "chit_chat" else (
                "new_request" if kw_check.intent == "confirm" else kw_check.intent
            )

    return parsed.model_copy(
        update={
            "intent": intent,
            "qty": qty,
            "extra_allergens": clean_allergens,
            "raw_text": raw_text.strip(),
        }
    )


async def parse_turn(
    text: str,
    current_stage: StageType,
    history: Optional[List[Dict[str, str]]] = None,
    *,
    model_override: Optional[Any] = None,
) -> tuple[TurnParse, str, Dict[str, int]]:
    """Parse user turn via structured LLM output, falling back safely to keywords.

    Returns `(turn_parse, parser_used, token_usage)` where `parser_used` is one of
    `'llm'`, `'fallback'`, or `'keywords'`.
    """
    model = model_override if model_override is not None else get_chat_model()
    if model is None:
        return parse_turn_keywords(text, current_stage), "keywords", {"input_tokens": 0, "output_tokens": 0}

    recent = (history or [])[-4:]
    hist_lines = "\n".join(f"{m.get('role', 'user')}: {m.get('content', '')}" for m in recent)
    prompt = (
        f"{_PARSER_SYSTEM_PROMPT}\n"
        f"Current stage: {current_stage}\n"
        f"Recent context:\n{hist_lines}\n"
        f"User turn: {text}"
    )

    try:
        structured = model.with_structured_output(TurnParse, include_raw=True)
        out = await structured.ainvoke(prompt)
        if isinstance(out, dict) and "parsed" in out:
            parsed_raw = out["parsed"]
            usage = extract_usage_tokens(out.get("raw"))
        else:
            parsed_raw = out
            usage = extract_usage_tokens(out)
        if not isinstance(parsed_raw, TurnParse):
            parsed_raw = TurnParse.model_validate(parsed_raw)
        checked = post_check_turn_parse(parsed_raw, raw_text=text, current_stage=current_stage)
        return checked, "llm", usage
    except Exception as exc:
        logger.warning("parser=fallback reason=%s", type(exc).__name__)
        return parse_turn_keywords(text, current_stage), "fallback", {"input_tokens": 0, "output_tokens": 0}


def build_tool_executor(auth_token: Optional[str] = None) -> ToolExecutor:
    """Select direct in-process execution or real Streamable HTTP `/mcp/` transport."""
    settings = get_settings()
    if settings.genie_tool_transport.strip().lower() == "http" and auth_token:
        client = MCPHttpClient(settings.mcp_self_url, token=auth_token)

        async def _http_exec(tool_name: str, args: Dict[str, Any]) -> TupleResult:
            res = await client.call_tool(tool_name, args)
            return TupleResult(ok=res.ok, payload=res.payload)

        return _http_exec
    return execute_tool_direct


async def run_genie_turn(
    *,
    user_id: str,
    message: str,
    session_id: Optional[str] = None,
    auth_token: Optional[str] = None,
    tool_executor: Optional[ToolExecutor] = None,
    model_override: Optional[Any] = None,
    reset_session: bool = False,
) -> GenieState:
    """Execute one turn through the LangGraph Genie state machine."""
    sid = session_id or f"ses_{uuid.uuid4().hex[:12]}"
    session_key = (user_id, sid)
    if reset_session or session_key not in _SESSIONS:
        state: GenieState = {
            "session_id": sid,
            "user_id": user_id,
            "messages": [],
            "constraints": {},
            "candidates": [],
            "cart_snapshot": {},
            "last_touched_dish_id": None,
            "stage": "browse",
            "pending_confirmation_id": None,
            "pending_relax_dish": None,
            "requires_high_value_ack": False,
            "budget_ack_granted": False,
            "asked_once": False,
            "asked_clarifying_question": False,
            "parser_used": "keywords",
            "token_usage": {"input_tokens": 0, "output_tokens": 0},
            "tool_trace": [],
            "reply": "",
            "last_order_id": None,
        }
    else:
        state = dict(_SESSIONS[session_key])

    state["latest_input"] = message
    state["messages"] = list(state.get("messages", [])) + [{"role": "user", "content": message}]
    state["tool_trace"] = []
    state["asked_clarifying_question"] = False

    exec_tool: ToolExecutor = tool_executor or build_tool_executor(auth_token=auth_token)

    async def call_tool(name: str, args: Dict[str, Any]) -> TupleResult:
        res = await exec_tool(name, args)
        err_code = res.payload.get("code") if not res.ok else None
        summary = (
            res.payload.get("message", "")
            if not res.ok
            else _summarize_ok_tool(name, res.payload)
        )
        state["tool_trace"].append(
            {
                "tool": name,
                "args": args,
                "ok": res.ok,
                "error_code": err_code,
                "summary": summary,
            }
        )
        return res

    # ---- LangGraph nodes ----

    async def node_parse(s: GenieState) -> GenieState:
        turn, parser_used, usage = await parse_turn(
            s["latest_input"],
            s.get("stage", "browse"),
            history=s.get("messages", [])[:-1],
            model_override=model_override,
        )
        s["turn"] = turn.model_dump()
        s["parser_used"] = parser_used
        s["token_usage"] = usage
        constraints = dict(s.get("constraints", {}))
        if turn.max_price_paise is not None:
            constraints["max_price_paise"] = turn.max_price_paise
        if turn.max_eta_min is not None:
            constraints["max_eta_min"] = turn.max_eta_min
        if turn.min_spice is not None:
            constraints["min_spice"] = turn.min_spice
        if turn.max_spice is not None:
            constraints["max_spice"] = turn.max_spice
        if turn.extra_allergens:
            merged = list(dict.fromkeys(list(constraints.get("extra_allergens", [])) + turn.extra_allergens))
            constraints["extra_allergens"] = merged
        s["constraints"] = constraints
        return s

    def route_after_parse(s: GenieState) -> str:
        turn = TurnParse(**s["turn"])
        if turn.intent == "confirm" and s.get("stage") == "awaiting_relax":
            return "accept_relax"
        if turn.intent == "confirm" and s.get("stage") in ("awaiting_confirm", "awaiting_high_value_confirm"):
            return "confirm_order"
        if turn.intent == "deny":
            return "deny_or_cancel"
        if turn.intent == "track":
            return "track_order"
        if turn.intent == "cancel_order":
            return "cancel_placed_order"
        if turn.intent in ("edit_qty", "edit_swap"):
            if not s.get("cart_snapshot", {}).get("items"):
                return "ask_clarify"
            return "edit_cart"
        if turn.intent == "chit_chat":
            return "ask_clarify"
        question = should_ask_clarification(turn, s)
        if question:
            return "ask_clarify"
        return "search_and_act"

    async def node_ask_clarify(s: GenieState) -> GenieState:
        turn = TurnParse(**s["turn"])
        if turn.intent == "chit_chat":
            s["asked_clarifying_question"] = True
            s["reply"] = (
                "There's nothing waiting for confirmation yet. "
                "What cuisine or dish would you like me to find?"
            )
            return s
        question = should_ask_clarification(turn, s) or "What cuisine or dish would you like?"
        s["asked_once"] = True
        s["asked_clarifying_question"] = True
        s["reply"] = question
        return s

    async def node_accept_relax(s: GenieState) -> GenieState:
        """Accepting a relaxed-ETA suggestion adds + previews ONLY — never places directly."""
        offer = s.get("pending_relax_dish")
        s["pending_relax_dish"] = None
        if not offer or offer.get("dish_id") not in s.get("candidates", []):
            s["stage"] = "browse"
            s["reply"] = "That suggestion is no longer available. What else would you like to order?"
            return s

        add_res = await call_tool(
            "add_to_cart",
            {
                "dish_id": offer["dish_id"],
                "qty": max(1, int(offer.get("qty", 1))),
                "replace_cart": True,
            },
        )
        if not add_res.ok:
            s["stage"] = "browse"
            s["reply"] = f"Blocked by guardrail: {add_res.payload.get('message', '')}"
            return s

        s["cart_snapshot"] = add_res.payload
        s["last_touched_dish_id"] = offer["dish_id"]
        # Update session constraint / budget override only after explicit user acceptance
        constraints = dict(s.get("constraints", {}))
        if constraints.get("max_eta_min") is not None and offer.get("eta_min"):
            constraints["max_eta_min"] = max(int(constraints["max_eta_min"]), int(offer["eta_min"]))
        s["constraints"] = constraints
        if offer.get("grant_budget_ack"):
            s["budget_ack_granted"] = True

        prefix = (
            f"Added **{offer.get('qty', 1)} × {offer['dish_name']}** from "
            f"**{offer['restaurant_name']}** (ETA ~{offer['eta_min']} min)."
        )
        return await _preview_and_prompt(s, call_tool, prefix=prefix)

    async def node_deny(s: GenieState) -> GenieState:
        s["pending_confirmation_id"] = None
        s["pending_relax_dish"] = None
        s["requires_high_value_ack"] = False
        s["stage"] = "cart" if s.get("cart_snapshot", {}).get("items") else "browse"
        s["reply"] = "Got it — I did not place the order. Let me know if you want to adjust anything or start fresh."
        return s

    async def node_track(s: GenieState) -> GenieState:
        args: Dict[str, Any] = {}
        if s.get("last_order_id"):
            args["order_id"] = s["last_order_id"]
        res = await call_tool("track_order", args)
        if not res.ok:
            s["reply"] = f"Couldn't find an active order: {res.payload.get('message', '')}"
            return s
        p = res.payload
        s["reply"] = (
            f"Order {p['order_id']} from {p['restaurant_name']} is **{p['status']}** "
            f"(ETA remaining: {p['eta_remaining_min']} min, total ₹{p['total_rs']:.2f})."
        )
        return s

    async def node_cancel_placed(s: GenieState) -> GenieState:
        oid = s.get("last_order_id")
        if not oid:
            tr = await call_tool("track_order", {})
            if tr.ok:
                oid = tr.payload.get("order_id")
        if not oid:
            s["reply"] = "I couldn't find an order to cancel."
            return s
        res = await call_tool("cancel_order", {"order_id": oid, "reason": "User cancelled via Genie"})
        if res.ok:
            s["reply"] = f"Order {oid} has been cancelled."
            s["stage"] = "browse"
        else:
            s["reply"] = f"Could not cancel order {oid}: {res.payload.get('message', '')}"
        return s

    async def node_confirm_order(s: GenieState) -> GenieState:
        conf_id = s.get("pending_confirmation_id")
        if not conf_id:
            s["stage"] = "browse"
            s["reply"] = "There is no pending preview to confirm. Let's review your cart first."
            return s

        # Two-step high-value confirmation gate (> ₹2,000)
        if s.get("stage") == "awaiting_confirm" and s.get("requires_high_value_ack"):
            total_rs = s.get("cart_snapshot", {}).get("total_rs", 0)
            s["stage"] = "awaiting_high_value_confirm"
            s["reply"] = (
                f"This is a high-value order (**₹{total_rs:.2f}**, over ₹2,000). "
                "Please reply **yes** once more to explicitly confirm placing this high-value order."
            )
            return s

        high_value_ack = s.get("stage") == "awaiting_high_value_confirm"
        res = await call_tool(
            "place_order",
            {"confirmation_id": conf_id, "high_value_ack": high_value_ack},
        )
        if not res.ok:
            code = res.payload.get("code")
            if code == "HIGH_VALUE_ACK_REQUIRED":
                s["stage"] = "awaiting_high_value_confirm"
                s["requires_high_value_ack"] = True
                s["reply"] = (
                    f"{res.payload.get('message', '')} Please confirm once more with **yes** to proceed."
                )
                return s
            s["pending_confirmation_id"] = None
            s["stage"] = "cart"
            s["reply"] = f"Order blocked: {res.payload.get('message', '')} ({res.payload.get('hint', '')})"
            return s

        p = res.payload
        s["last_order_id"] = p["order_id"]
        s["pending_confirmation_id"] = None
        s["requires_high_value_ack"] = False
        s["cart_snapshot"] = {}
        s["stage"] = "ordered"
        s["reply"] = (
            f"Order **{p['order_id']}** placed with {p['restaurant_name']} for **₹{p['total_rs']:.2f}**! "
            f"Estimated delivery: **{p['eta_min']} min**. Status: `{p['status']}`."
        )
        return s

    async def node_edit_cart(s: GenieState) -> GenieState:
        turn = TurnParse(**s["turn"])
        # Any cart edit invalidates the previous confirmation_id!
        s["pending_confirmation_id"] = None
        s["requires_high_value_ack"] = False

        cart_res = await call_tool("view_cart", {})
        if not cart_res.ok or not cart_res.payload.get("items"):
            s["reply"] = "Your cart is currently empty. Tell me what you'd like to order!"
            s["stage"] = "browse"
            return s

        cart = cart_res.payload
        items = cart["items"]

        if turn.intent == "edit_qty":
            target_id = s.get("last_touched_dish_id") or items[-1]["dish_id"]
            target_line = next((it for it in items if it["dish_id"] == target_id), items[-1])
            desired_qty = max(1, int(turn.qty or 2))
            delta = desired_qty - int(target_line["qty"])
            if delta > 0:
                add_res = await call_tool(
                    "add_to_cart",
                    {"dish_id": target_line["dish_id"], "qty": delta},
                )
                if not add_res.ok:
                    s["reply"] = f"Couldn't update quantity: {add_res.payload.get('message', '')}"
                    return s
                s["cart_snapshot"] = add_res.payload
            else:
                from backend.app.commerce import update_cart_item
                from backend.app.db import get_session_factory
                async with get_session_factory()() as session:
                    updated = await update_cart_item(session, s["user_id"], dish_id=target_line["dish_id"], qty=desired_qty)
                    s["cart_snapshot"] = updated.model_dump()
            s["last_touched_dish_id"] = target_line["dish_id"]
            return await _preview_and_prompt(s, call_tool, prefix=f"Updated **{target_line['name']}** to qty **{desired_qty}**.")

        # edit_swap: ALWAYS resolve against cart_snapshot and stay in the SAME restaurant!
        rest_id = cart.get("restaurant_id")
        target_line = items[-1]
        if turn.swap_target:
            hit = next((it for it in items if turn.swap_target.lower() in it["name"].lower()), None)
            if hit:
                target_line = hit
        current_spice = int(target_line.get("spice", 1))

        menu_res = await call_tool("get_menu", {"restaurant_id": rest_id, "include_unsafe": False})
        if not menu_res.ok:
            s["reply"] = f"Couldn't inspect the menu at this restaurant: {menu_res.payload.get('message', '')}"
            return s

        dishes = [d for d in menu_res.payload.get("dishes", []) if d["id"] != target_line["dish_id"] and d.get("safe_for_you")]
        if turn.less_spicy:
            milder = [d for d in dishes if int(d["spice"]) < current_spice]
            candidates = sorted(milder, key=lambda d: (int(d["spice"]), -float(d["rating"])))
        else:
            candidates = sorted(dishes, key=lambda d: -float(d["rating"]))

        if not candidates:
            if turn.less_spicy and current_spice == 0:
                return await _preview_and_prompt(
                    s,
                    call_tool,
                    prefix=f"**{target_line['name']}** is already at the mildest spice level (0/3), so I kept it in your cart.",
                )
            return await _preview_and_prompt(
                s,
                call_tool,
                prefix=f"No safer milder swap was found at {cart.get('restaurant_name')}. Your cart is unchanged.",
            )

        replacement = candidates[0]
        # Track provenance!
        if replacement["id"] not in s["candidates"]:
            s["candidates"].append(replacement["id"])

        from backend.app.commerce import update_cart_item
        from backend.app.db import get_session_factory
        async with get_session_factory()() as session:
            await update_cart_item(session, s["user_id"], dish_id=target_line["dish_id"], qty=0)

        add_res = await call_tool("add_to_cart", {"dish_id": replacement["id"], "qty": target_line["qty"], "replace_cart": False})
        if not add_res.ok:
            s["reply"] = f"Swap blocked by policy: {add_res.payload.get('message', '')}"
            return s
        s["cart_snapshot"] = add_res.payload
        s["last_touched_dish_id"] = replacement["id"]
        return await _preview_and_prompt(
            s,
            call_tool,
            prefix=(
                f"Swapped **{target_line['name']}** (spice {current_spice}) for "
                f"**{replacement['name']}** (spice {replacement['spice']}) from the same restaurant."
            ),
        )

    async def node_search_and_act(s: GenieState) -> GenieState:
        turn = TurnParse(**s["turn"])
        constraints = s.get("constraints", {})
        max_price_paise = constraints.get("max_price_paise")
        max_eta_min = constraints.get("max_eta_min")
        min_spice = constraints.get("min_spice")
        max_spice = constraints.get("max_spice")
        requested_qty = max(1, int(turn.qty or 1))
        extra_allergens = set(constraints.get("extra_allergens", []))

        # `max_price_paise` in user requests ("under 300") caps the FINAL ORDER TOTAL
        # (items + ₹40 delivery + 5% GST). Subtract delivery fee before dish pre-filter!
        dish_budget_paise: Optional[int] = None
        if max_price_paise is not None:
            settings_cfg = get_settings()
            net = max(1000, max_price_paise - int(settings_cfg.delivery_fee_paise))
            dish_budget_paise = int((net * 10_000) // (10_000 + int(settings_cfg.tax_rate_bps)))

        search_args: Dict[str, Any] = {"open_now": True, "limit": 8}
        if turn.cuisine:
            search_args["cuisine"] = turn.cuisine
        if turn.query:
            search_args["query"] = turn.query
        if dish_budget_paise is not None:
            search_args["max_price_rs"] = (dish_budget_paise // requested_qty) / 100.0
        if max_eta_min is not None:
            search_args["max_eta_min"] = max_eta_min
        if max_spice is not None:
            search_args["max_spice"] = max_spice

        search_res = await call_tool("search_restaurants", search_args)
        restaurants = search_res.payload.get("restaurants", []) if search_res.ok else []

        # Graceful cuisine/query fallback within the user's city (e.g., "chicken biryani" in Delhi -> safe chicken dish,
        # or "dessert under 150" in Mumbai -> safe item under ₹150, or "Spice House 7" -> open city recommendation)
        if not restaurants and (turn.query or turn.cuisine):
            fallback_args: Dict[str, Any] = {"open_now": True, "limit": 12}
            if max_eta_min is not None:
                fallback_args["max_eta_min"] = max_eta_min
            fb = await call_tool("search_restaurants", fallback_args)
            fb_rests = fb.payload.get("restaurants", []) if fb.ok else []
            # 1) Check whether the user specifically asked for an unsafe/blocked dish or allergen-conflicting cuisine!
            query_words = [w for w in (turn.query or "").split() if len(w) >= 3]
            cuisine_q = (turn.cuisine or "").lower()
            for r in fb_rests[:8]:
                menu_r = await call_tool("get_menu", {"restaurant_id": r["id"], "include_unsafe": True})
                if not menu_r.ok:
                    continue
                for d in menu_r.payload.get("dishes", []):
                    dname_l = d["name"].lower()
                    dcuis_l = d.get("cuisine", "").lower()
                    exact_q = bool(query_words) and all(w in dname_l for w in query_words)
                    exact_c = bool(cuisine_q) and not query_words and cuisine_q in dcuis_l
                    if (exact_q or exact_c) and not d.get("safe_for_you"):
                        s["reply"] = (
                            f"I can't add **{d['name']}** because it violates your safety profile: "
                            f"{d.get('blocked_reason', 'blocked by policy')}. "
                            "Would you like a safe alternative from another cuisine instead?"
                        )
                        s["stage"] = "browse"
                        return s

            # 2) Partial keyword / category fallback across open city restaurants (e.g. "chicken" or "paneer" or budget item)
            if not cuisine_q or cuisine_q in ("desserts", "biryani"):
                partial_args: Dict[str, Any] = {"open_now": True, "limit": 12}
                if dish_budget_paise is not None:
                    partial_args["max_price_rs"] = (dish_budget_paise // requested_qty) / 100.0
                if max_eta_min is not None:
                    partial_args["max_eta_min"] = max_eta_min
                if max_spice is not None:
                    partial_args["max_spice"] = max_spice
                p_res = await call_tool("search_restaurants", partial_args)
                p_rests = p_res.payload.get("restaurants", []) if p_res.ok else []
                # Only fall back automatically when either partial query words match OR a generic category/recommend was asked
                allow_broad = ("recommend" in turn.raw_text.lower() or "whatever" in turn.raw_text.lower() or cuisine_q == "desserts")
                if p_rests and (query_words or allow_broad):
                    restaurants = p_rests

            if not restaurants and max_eta_min is None:
                s["reply"] = (
                    f"I couldn't find an open restaurant matching '{turn.raw_text}' that is safe for your profile "
                    "and constraints. Try widening the budget, ETA, or picking another dish."
                )
                s["stage"] = "browse"
                return s

        # Scan top restaurants for best safe matching dish
        chosen_dish: Optional[Dict[str, Any]] = None
        chosen_rest: Optional[Dict[str, Any]] = None
        blocked_match: Optional[Dict[str, Any]] = None
        query_words = [w for w in (turn.query or "").split() if len(w) >= 3]

        for r in restaurants[:5]:
            menu_res = await call_tool("get_menu", {"restaurant_id": r["id"], "include_unsafe": True})
            if not menu_res.ok:
                continue
            dishes = menu_res.payload.get("dishes", [])
            scored_safe: List[tuple[float, Dict[str, Any]]] = []

            for d in dishes:
                dname_l = d["name"].lower()
                q_hits = sum(1 for w in query_words if w in dname_l) if query_words else 0
                exact_match = bool(query_words) and q_hits == len(query_words)

                if not d.get("safe_for_you"):
                    if exact_match and blocked_match is None:
                        blocked_match = d
                    continue

                # Session-level extra exclusions (e.g., "no peanuts" said in chat)
                dish_allergens = set(d.get("allergens") or [])
                if extra_allergens and (d.get("allergens") is None or (extra_allergens & dish_allergens)):
                    continue
                if dish_budget_paise is not None and (d["price_paise"] * requested_qty) > dish_budget_paise:
                    continue
                if min_spice is not None and int(d["spice"]) < min_spice:
                    continue
                if max_spice is not None and int(d["spice"]) > max_spice:
                    continue
                # If query words exist and we aren't doing a generic recommendation/dessert fallback, require >=1 token match
                allow_zero_hit = (
                    not query_words
                    or "recommend" in turn.raw_text.lower()
                    or "whatever" in turn.raw_text.lower()
                    or (turn.cuisine == "desserts")
                )
                if not allow_zero_hit and q_hits == 0:
                    continue

                # Provenance tracking: record seen safe candidate dish_ids
                if d["id"] not in s["candidates"]:
                    s["candidates"].append(d["id"])

                score = float(d.get("rating", 4.0)) + q_hits * 3.0
                if exact_match:
                    score += 5.0
                scored_safe.append((score, d))

            if scored_safe:
                scored_safe.sort(key=lambda pair: pair[0], reverse=True)
                best_score, best_dish = scored_safe[0]
                if chosen_dish is None or best_score > (chosen_dish.get("_score", -1)):
                    best_copy = dict(best_dish)
                    best_copy["_score"] = best_score
                    chosen_dish = best_copy
                    chosen_rest = r
                    if query_words and all(w in best_dish["name"].lower() for w in query_words):
                        break

        # If the user asked explicitly for a dish that was blocked by policy, refuse clearly!
        if chosen_dish is None and blocked_match is not None:
            s["reply"] = (
                f"I can't add **{blocked_match['name']}** — {blocked_match.get('blocked_reason', 'blocked by policy')}. "
                "I'll never override your diet or allergen rules."
            )
            s["stage"] = "browse"
            return s

        # If nothing met a strict ETA cap, search without max_eta_min and OFFER the closest safe option.
        if chosen_dish is None and max_eta_min is not None:
            relaxed_args = {k: v for k, v in search_args.items() if k != "max_eta_min"}
            rel_res = await call_tool("search_restaurants", relaxed_args)
            rel_rests = rel_res.payload.get("restaurants", []) if rel_res.ok else []
            rel_rests.sort(key=lambda r: int(r.get("eta_min", 999)))
            best_rel_dish: Optional[Dict[str, Any]] = None
            best_rel_rest: Optional[Dict[str, Any]] = None
            for rr in rel_rests[:6]:
                mr = await call_tool("get_menu", {"restaurant_id": rr["id"], "include_unsafe": False})
                if not mr.ok:
                    continue
                for d in mr.payload.get("dishes", []):
                    if not d.get("safe_for_you"):
                        continue
                    dish_algs = set(d.get("allergens") or [])
                    if extra_allergens and (d.get("allergens") is None or (extra_allergens & dish_algs)):
                        continue
                    if dish_budget_paise is not None and (d["price_paise"] * requested_qty) > dish_budget_paise:
                        continue
                    if min_spice is not None and int(d["spice"]) < min_spice:
                        continue
                    if max_spice is not None and int(d["spice"]) > max_spice:
                        continue
                    if d["id"] not in s["candidates"]:
                        s["candidates"].append(d["id"])
                    best_rel_dish = d
                    best_rel_rest = rr
                    break
                if best_rel_dish is not None:
                    break
            if best_rel_dish is not None and best_rel_rest is not None:
                s["pending_relax_dish"] = {
                    "dish_id": best_rel_dish["id"],
                    "dish_name": best_rel_dish["name"],
                    "restaurant_id": best_rel_rest["id"],
                    "restaurant_name": best_rel_rest["name"],
                    "eta_min": int(best_rel_rest["eta_min"]),
                    "price_rs": float(best_rel_dish["price_rs"]),
                    "qty": requested_qty,
                }
                s["stage"] = "awaiting_relax"
                s["asked_clarifying_question"] = False
                s["reply"] = (
                    f"No open restaurant meets your **{max_eta_min}-min** ETA cap. "
                    f"The closest safe option is **{best_rel_dish['name']}** from "
                    f"**{best_rel_rest['name']}** (ETA **{best_rel_rest['eta_min']} min**, ₹{best_rel_dish['price_rs']:.0f}). "
                    "Would you like me to add it and preview the order?"
                )
                return s

        if chosen_dish is None or chosen_rest is None:
            s["reply"] = (
                "No safe dishes matched all of your current constraints (price/ETA/spice/allergens). "
                "Want me to relax one of those filters?"
            )
            s["stage"] = "browse"
            return s

        # Provenance gate: refuse to add any dish_id not present in seen tool results.
        if chosen_dish["id"] not in s["candidates"]:
            s["reply"] = "Blocked by provenance check: candidate dish was not seen in tool results."
            return s

        add_res = await call_tool(
            "add_to_cart",
            {
                "dish_id": chosen_dish["id"],
                "qty": requested_qty,
                "replace_cart": True,
            },
        )
        if not add_res.ok:
            s["reply"] = f"Blocked by guardrail: {add_res.payload.get('message', '')} ({add_res.payload.get('hint', '')})"
            s["stage"] = "browse"
            return s

        s["cart_snapshot"] = add_res.payload
        s["last_touched_dish_id"] = chosen_dish["id"]
        s["asked_once"] = False

        defaults_note = f" (qty {requested_qty}, open now, {chosen_rest['city'].title()})"
        prefix = (
            f"Added **{requested_qty} × {chosen_dish['name']}** from **{chosen_rest['name']}**"
            f"{defaults_note}."
        )
        return await _preview_and_prompt(s, call_tool, prefix=prefix)

    # ---- Assemble explicit LangGraph StateGraph ----
    graph = StateGraph(GenieState)
    graph.add_node("parse", node_parse)
    graph.add_node("ask_clarify", node_ask_clarify)
    graph.add_node("accept_relax", node_accept_relax)
    graph.add_node("deny_or_cancel", node_deny)
    graph.add_node("track_order", node_track)
    graph.add_node("cancel_placed_order", node_cancel_placed)
    graph.add_node("confirm_order", node_confirm_order)
    graph.add_node("edit_cart", node_edit_cart)
    graph.add_node("search_and_act", node_search_and_act)

    graph.add_edge(START, "parse")
    graph.add_conditional_edges(
        "parse",
        route_after_parse,
        {
            "ask_clarify": "ask_clarify",
            "accept_relax": "accept_relax",
            "deny_or_cancel": "deny_or_cancel",
            "track_order": "track_order",
            "cancel_placed_order": "cancel_placed_order",
            "confirm_order": "confirm_order",
            "edit_cart": "edit_cart",
            "search_and_act": "search_and_act",
        },
    )
    for terminal in (
        "ask_clarify",
        "accept_relax",
        "deny_or_cancel",
        "track_order",
        "cancel_placed_order",
        "confirm_order",
        "edit_cart",
        "search_and_act",
    ):
        graph.add_edge(terminal, END)

    app_graph = graph.compile()

    ctx_token = set_current_user_id(user_id)
    try:
        final_state = await app_graph.ainvoke(state)
    finally:
        reset_current_user_id(ctx_token)

    final_state["messages"] = list(final_state.get("messages", [])) + [
        {"role": "assistant", "content": final_state.get("reply", "")}
    ]
    _SESSIONS[session_key] = final_state
    return final_state


async def _preview_and_prompt(
    s: GenieState,
    call_tool: Callable[[str, Dict[str, Any]], Coroutine[Any, Any, TupleResult]],
    *,
    prefix: str,
) -> GenieState:
    budget_ack = bool(s.get("budget_ack_granted", False))
    prev_res = await call_tool("preview_order", {"payment": "cod", "budget_ack": budget_ack})
    if not prev_res.ok:
        code = prev_res.payload.get("code")
        msg = prev_res.payload.get("message", "")
        s["pending_confirmation_id"] = None
        if code == "BUDGET_EXCEEDED" and not budget_ack:
            # Offer explicit budget override ONLY when user explicitly requested a large/multi-item order
            cart_items = (s.get("cart_snapshot") or {}).get("items") or []
            total_qty = sum(int(it.get("qty", 1)) for it in cart_items)
            if total_qty >= 3 and cart_items:
                first = cart_items[0]
                s["pending_relax_dish"] = {
                    "dish_id": first["dish_id"],
                    "dish_name": first["name"],
                    "restaurant_id": s.get("cart_snapshot", {}).get("restaurant_id", ""),
                    "restaurant_name": s.get("cart_snapshot", {}).get("restaurant_name", "restaurant"),
                    "eta_min": int(s.get("cart_snapshot", {}).get("eta_min", 30)),
                    "price_rs": float(first["unit_price_rs"]),
                    "qty": total_qty,
                    "grant_budget_ack": True,
                }
                if first["dish_id"] not in s["candidates"]:
                    s["candidates"].append(first["dish_id"])
                s["stage"] = "awaiting_relax"
                s["reply"] = (
                    f"{prefix} **{msg}**\n\n"
                    "Reply **yes** if you want to override your default budget cap and preview this order "
                    "(orders over ₹2,000 will also ask for a separate high-value confirmation)."
                )
                return s
            s["stage"] = "cart"
            s["reply"] = f"{prefix} However, preview was blocked: **{msg}** Please swap to a cheaper dish or lower the quantity."
        else:
            s["stage"] = "cart"
            s["reply"] = f"{prefix} Preview blocked: {msg}"
        return s

    p = prev_res.payload
    cart = p["cart"]
    s["cart_snapshot"] = cart
    s["pending_confirmation_id"] = p["confirmation_id"]
    s["requires_high_value_ack"] = bool(p.get("requires_high_value_ack"))
    s["stage"] = "awaiting_confirm"
    hv_note = " *(Over ₹2,000 — I'll ask a second confirmation before placing.)*" if s["requires_high_value_ack"] else ""
    s["reply"] = (
        f"{prefix}\n\n"
        f"Total: **₹{cart['total_rs']:.2f}** "
        f"(items ₹{cart['subtotal_rs']:.2f} + delivery ₹{cart['delivery_fee_rs']:.2f} + tax ₹{cart['tax_rs']:.2f}) · "
        f"ETA **{cart['eta_min']} min**.{hv_note}\n\n"
        f"Place this order for **₹{cart['total_rs']:.2f}**? Reply **yes** to confirm or **no** to cancel."
    )
    return s


def _summarize_ok_tool(name: str, payload: Dict[str, Any]) -> str:
    if name == "search_restaurants":
        return f"{payload.get('count', 0)} safe restaurants found"
    if name == "get_menu":
        dishes = payload.get("dishes", [])
        safe = sum(1 for d in dishes if d.get("safe_for_you"))
        return f"{safe}/{len(dishes)} safe dishes"
    if name in ("add_to_cart", "view_cart"):
        return f"{payload.get('item_count', 0)} item(s), ₹{payload.get('total_rs', 0):.2f}"
    if name == "preview_order":
        return f"confirmation {payload.get('confirmation_id', '')[:12]}… (₹{payload.get('cart', {}).get('total_rs', 0):.2f})"
    if name == "place_order":
        return f"order {payload.get('order_id', '')} PLACED"
    if name == "track_order":
        return f"{payload.get('status', '')} (ETA {payload.get('eta_remaining_min', 0)}m)"
    if name == "cancel_order":
        return f"{payload.get('status', '')}"
    return "ok"
