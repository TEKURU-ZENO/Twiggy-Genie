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
import uuid
from datetime import datetime
from typing import Any, Callable, Coroutine, Dict, List, Optional, TypedDict

from langgraph.graph import END, START, StateGraph

from backend.app.auth import reset_current_user_id, set_current_user_id
from backend.app.commerce import compute_totals, update_cart_item
from backend.app.config import get_settings
from backend.app.db import get_session_factory
from backend.app.eta import median_prep_min, now_ist
from backend.app.llm import extract_usage_tokens, get_chat_model
from backend.app.mcp_client import MCPHttpClient
from backend.app.mcp_server import TupleResult, execute_tool_direct
from backend.app.policy import (
    ALLERGEN_SYNONYMS,
    LISTED_ALLERGENS,
    chat_exclusion_reason,
    check_session_constraints,
    normalize_allergen,
)
from backend.app.turn_parser import (
    AWAITING_STAGES,
    CONCRETE_KEYWORDS,
    VAGUE_OPENERS,
    StageType,
    TurnParse,
    parse_allergy_answer,
    parse_turn_keywords,
)

logger = logging.getLogger("twiggy.agent")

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
    asked_allergy: bool
    new_allergens: List[str]
    parser_used: str
    token_usage: Dict[str, int]
    tool_trace: List[Dict[str, Any]]
    reply: str
    last_order_id: Optional[str]


# In-memory session store, keyed by (user_id, session_id) so a guessed or leaked session_id
# never opens another user's chat.
_SESSIONS: Dict[tuple[str, str], GenieState] = {}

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
    has_concrete = any(kw in low for kw in CONCRETE_KEYWORDS) or bool(turn.cuisine)
    is_vague = any(v in low for v in VAGUE_OPENERS) and not has_concrete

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
    "Extract dish query, cuisine, max_price_paise, max_eta_min, spice bounds (0 mild to 5 hottest, 'spicy' means min_spice 3), qty, "
    "extra_allergens, and swap targets. Use edit_add for adding a dish to the current cart, edit_swap for "
    "replacing one, edit_remove for removing one, note_allergy when the user only states an allergy or "
    "exclusion, and unclear when you cannot tell. A number followed by minutes is a time, not a price. Never invent allergens or prices. "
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
    2. Drop any `extra_allergens` that cannot map to a known canonical allergen, and add every
       allergy the keyword matcher found in the same text.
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

    # Allergies found by the keyword matcher always count, even if the LLM missed them.
    kw_check = parse_turn_keywords(raw_text, current_stage)
    clean_allergens.extend(a for a in kw_check.extra_allergens if a not in clean_allergens)
    max_price_paise = parsed.max_price_paise
    if kw_check.max_eta_min and not kw_check.max_price_paise and max_price_paise == kw_check.max_eta_min * 100:
        max_price_paise = None  # "under 30 minutes" is not Rs 30

    intent = parsed.intent
    if kw_check.intent in ("confirm", "deny", "ask_allergy", "note_allergy"):
        intent = kw_check.intent
    elif intent == "confirm":
        if current_stage not in AWAITING_STAGES or kw_check.intent != "confirm":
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
            "exclude_words": list(dict.fromkeys([*parsed.exclude_words, *kw_check.exclude_words])),
            "unknown_allergens": kw_check.unknown_allergens,
            "max_price_paise": max_price_paise,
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
            "asked_allergy": False,
            "new_allergens": [],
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
    # Limits given with a question's answer add to the question; otherwise each request starts fresh.
    answering_question = bool(state.get("asked_clarifying_question"))
    if not answering_question:
        state["asked_once"] = False
    state["asked_clarifying_question"] = False
    answering_allergy = bool(state.get("asked_allergy"))
    state["asked_allergy"] = False
    state["new_allergens"] = []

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

    # The graph passes a fresh state dict to each node; helpers read limits from the one in use.
    live: Dict[str, GenieState] = {"state": state}

    # ---- LangGraph nodes ----

    async def node_parse(s: GenieState) -> GenieState:
        turn, parser_used, usage = await parse_turn(
            s["latest_input"],
            s.get("stage", "browse"),
            history=s.get("messages", [])[:-1],
            model_override=model_override,
        )
        if answering_allergy:
            # A bare "peanuts" after "which food?" is the allergy, not a dish to search for.
            turn = parse_allergy_answer(s["messages"][-1]["content"]) or turn
        s["turn"] = turn.model_dump()
        s["parser_used"] = parser_used
        s["token_usage"] = usage
        constraints = dict(s.get("constraints", {}))
        if turn.intent == "new_request" and not answering_question:
            # Price, time and spice belong to one request. Allergies and exclusions last the whole chat.
            for key in ("max_price_paise", "max_eta_min", "min_spice", "max_spice"):
                constraints.pop(key, None)
        for key in ("max_price_paise", "max_eta_min", "min_spice", "max_spice"):
            value = getattr(turn, key)
            if value is not None and not (turn.intent == "edit_swap" and turn.less_spicy and key.endswith("spice")):
                constraints[key] = value
        if turn.intent not in ("confirm", "unclear"):
            s["budget_ack_granted"] = False  # going over budget was agreed for one cart only
        # Foods the menus don't tag can still be kept out by dish name.
        turn.exclude_words = [*turn.exclude_words, *(u for u in turn.unknown_allergens if u)]
        known = list(constraints.get("extra_allergens", []))
        s["new_allergens"] = [a for a in turn.extra_allergens if a not in known]
        constraints["extra_allergens"] = known + s["new_allergens"]
        constraints["exclude_words"] = list(
            dict.fromkeys([*constraints.get("exclude_words", []), *turn.exclude_words])
        )
        s["constraints"] = constraints
        live["state"] = s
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
        if turn.intent in ("ask_allergy", "note_allergy"):
            return "note_allergy"
        if turn.intent == "unclear" and s.get("stage") in AWAITING_STAGES:
            return "ask_again"
        if turn.intent == "edit_add" and not s.get("cart_snapshot", {}).get("items"):
            return "search_and_act"
        if turn.intent in ("edit_qty", "edit_swap", "edit_add", "edit_remove"):
            if not s.get("cart_snapshot", {}).get("items"):
                return "ask_clarify"
            return "edit_cart"
        if turn.intent in ("chit_chat", "unclear", "confirm"):
            return "ask_clarify"
        question = should_ask_clarification(turn, s)
        if question:
            return "ask_clarify"
        return "search_and_act"

    # ---- Limits the user gave in chat ----

    def chat_block(dish: Dict[str, Any]) -> Optional[str]:
        limits = s_limits()
        return chat_exclusion_reason(
            dish["name"], dish.get("allergens"), limits.get("extra_allergens", []), limits.get("exclude_words", [])
        )

    def s_limits() -> Dict[str, Any]:
        return live["state"].get("constraints", {})

    def fits_spice(dish: Dict[str, Any]) -> bool:
        limits, spice = s_limits(), int(dish["spice"])
        return limits.get("min_spice", 0) <= spice <= limits.get("max_spice", 5)

    def fits_total(subtotal_paise: int) -> bool:
        cap = s_limits().get("max_price_paise")
        return cap is None or compute_totals(subtotal_paise)[2] <= cap

    def travel_min(menu: Dict[str, Any]) -> int:
        """Pickup and travel time, taken from the restaurant's ETA. Needs the full menu."""
        return int(menu["restaurant"]["eta_min"]) - median_prep_min([d["prep_min"] for d in menu["dishes"]])

    def fits_time(eta_min: int) -> bool:
        cap = s_limits().get("max_eta_min")
        return cap is None or eta_min <= cap

    def base_name(name: str) -> str:
        return name.split(" (")[0].lower()

    async def full_menu(restaurant_id: str) -> Optional[Dict[str, Any]]:
        res = await call_tool("get_menu", {"restaurant_id": restaurant_id, "include_unsafe": True})
        return res.payload if res.ok else None

    def swap_options(cart: Dict[str, Any], line: Dict[str, Any], menu: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Dishes that could replace `line` without breaking the profile or anything said in chat."""
        by_id = {d["id"]: d for d in menu["dishes"]}
        others = [it for it in cart["items"] if it["dish_id"] != line["dish_id"]]
        in_cart = {it["dish_id"] for it in cart["items"]}
        others_total = sum(int(it["line_total_paise"]) for it in others)
        others_prep = max((int(by_id[it["dish_id"]]["prep_min"]) for it in others if it["dish_id"] in by_id), default=0)
        travel = travel_min(menu)
        return [
            d
            for d in menu["dishes"]
            if d["id"] not in in_cart
            and d.get("safe_for_you")
            and not chat_block(d)
            and fits_total(others_total + int(d["price_paise"]) * int(line["qty"]))
            and fits_time(travel + max(others_prep, int(d["prep_min"])))
        ]

    async def set_line_qty(s: GenieState, dish_id: str, qty: int) -> None:
        async with get_session_factory()() as session:
            updated = await update_cart_item(session, s["user_id"], dish_id=dish_id, qty=qty)
        s["cart_snapshot"] = updated.model_dump()

    async def swap_line(s: GenieState, line: Dict[str, Any], new: Dict[str, Any]) -> Optional[str]:
        """Put `new` in the cart, then take `line` out. Returns an error and changes nothing if refused."""
        if new["id"] not in s["candidates"]:
            s["candidates"].append(new["id"])
        res = await call_tool("add_to_cart", {"dish_id": new["id"], "qty": line["qty"], "replace_cart": False})
        if not res.ok:
            return str(res.payload.get("message", "The restaurant's rules refused it."))
        await set_line_qty(s, line["dish_id"], 0)
        s["last_touched_dish_id"] = new["id"]
        return None

    async def keep_only(s: GenieState, dish_id: str, qty: int) -> None:
        """A fresh order starts a new cart, even when the restaurant is the same as before."""
        for line in list(s["cart_snapshot"].get("items", [])):
            if line["dish_id"] != dish_id:
                await set_line_qty(s, line["dish_id"], 0)
            elif int(line["qty"]) != qty:
                await set_line_qty(s, dish_id, qty)

    async def remove_ruled_out(s: GenieState) -> List[str]:
        """Recheck the cart against the chat's allergies. Swap or remove whatever breaks them."""
        cart_res = await call_tool("view_cart", {})
        cart = cart_res.payload if cart_res.ok else {}
        if not cart.get("items"):
            s["cart_snapshot"] = {}
            return []
        s["cart_snapshot"] = cart
        menu = await full_menu(cart["restaurant_id"])
        by_id = {d["id"]: d for d in (menu or {}).get("dishes", [])}
        notes: List[str] = []
        for line in cart["items"]:
            dish = by_id.get(line["dish_id"])
            reason = chat_block(dish) if dish else "could not be checked"
            if not reason:
                continue
            options = [d for d in swap_options(s["cart_snapshot"], line, menu) if fits_spice(d)] if menu and dish else []
            options.sort(key=lambda d: (d["category"] == dish["category"], float(d["rating"])), reverse=True)
            if options and await swap_line(s, line, options[0]) is None:
                notes.append(f"Swapped **{line['name']}** for **{options[0]['name']}**, because it {reason}.")
            else:
                await set_line_qty(s, line["dish_id"], 0)
                notes.append(f"Took out **{line['name']}**, because it {reason}.")
        return notes

    def allergen_caveat(s: GenieState) -> str:
        unlisted = [a.replace("_", " ") for a in s.get("new_allergens", []) if a not in LISTED_ALLERGENS]
        if not unlisted:
            return ""
        return (
            f" These menus don't list {' or '.join(unlisted)}, so I can only go by dish names. "
            "Please check with the restaurant if it's serious."
        )

    async def node_note_allergy(s: GenieState) -> GenieState:
        turn = TurnParse(**s["turn"])
        notes = await remove_ruled_out(s) if s.get("cart_snapshot", {}).get("items") else []
        s["pending_relax_dish"] = None
        items = s.get("cart_snapshot", {}).get("items")
        if turn.unknown_allergens:
            # Never guess about an allergy: ask, and make the user see a fresh price before any yes counts.
            named = " or ".join(u for u in turn.unknown_allergens if u)
            s["pending_confirmation_id"] = None
            s["requires_high_value_ack"] = False
            s["stage"] = "cart" if items else "browse"
            s["asked_clarifying_question"] = True
            s["asked_allergy"] = True
            listed = ", ".join(a.replace("_", " ") for a in LISTED_ALLERGENS)
            lead = f"The menus don't list {named}, so I can only skip dishes with it in the name." if named else "Which food are you allergic to?"
            s["reply"] = " ".join(
                [*notes, f"{lead} They do list {listed}. Should I avoid any of those too?"]
            )
            return s
        avoiding = [a.replace("_", " ") for a in turn.extra_allergens] + turn.exclude_words
        noted = f"Noted: no {', no '.join(avoiding)} for the rest of this chat.{allergen_caveat(s)}"
        if items:
            return await _preview_and_prompt(s, call_tool, prefix=" ".join([noted, *notes]))
        s["pending_confirmation_id"] = None
        s["stage"] = "browse"
        s["asked_clarifying_question"] = True
        s["reply"] = " ".join([noted, *notes, "What would you like to eat?"])
        return s

    async def node_ask_again(s: GenieState) -> GenieState:
        """An unclear reply keeps whatever is waiting and asks again."""
        if s["stage"] == "awaiting_relax":
            what = (s.get("pending_relax_dish") or {}).get("dish_name", "that dish")
            s["reply"] = f"Sorry, I didn't get that. Should I add **{what}**? Reply **yes** or **no**, or name another dish."
            return s
        total = s.get("cart_snapshot", {}).get("total_rs", 0)
        s["reply"] = (
            f"Sorry, I didn't get that. Your **₹{total:.2f}** order is still waiting. "
            "Reply **yes** to place it or **no** to stop, or tell me what to change."
        )
        return s

    async def node_ask_clarify(s: GenieState) -> GenieState:
        turn = TurnParse(**s["turn"])
        if s.get("stage") == "cart" and s.get("cart_snapshot", {}).get("items"):
            # A yes with no price waiting: show the price again. This never places an order.
            return await _preview_and_prompt(s, call_tool, prefix="Here is your cart.")
        if turn.intent != "new_request":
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
        s["budget_ack_granted"] = False
        if offer and offer.get("grant_budget_ack"):
            # The cart is already right; the user only agreed to go over their usual budget for it.
            s["budget_ack_granted"] = True
            return await _preview_and_prompt(s, call_tool, prefix="Okay, going over your usual budget for this order.")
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
            s["reply"] = f"I couldn't add it. {add_res.payload.get('message', '')}"
            return s

        s["cart_snapshot"] = add_res.payload
        await keep_only(s, offer["dish_id"], max(1, int(offer.get("qty", 1))))
        s["last_touched_dish_id"] = offer["dish_id"]
        # Update session constraint / budget override only after explicit user acceptance
        constraints = dict(s.get("constraints", {}))
        if constraints.get("max_eta_min") is not None and offer.get("eta_min"):
            constraints["max_eta_min"] = max(
                int(constraints["max_eta_min"]), int(offer["eta_min"]), int(s["cart_snapshot"].get("eta_min", 0))
            )
        s["constraints"] = constraints
        live["state"] = s
        prefix = (
            f"Added **{offer.get('qty', 1)} × {offer['dish_name']}** from "
            f"**{offer['restaurant_name']}** (ETA ~{offer['eta_min']} min)."
        )
        return await _preview_and_prompt(s, call_tool, prefix=prefix)

    async def node_deny(s: GenieState) -> GenieState:
        offer = s.get("pending_relax_dish") or {}
        if offer.get("replaces_cart") and s.get("cart_snapshot", {}).get("items"):
            s["pending_relax_dish"] = None
            return await _preview_and_prompt(s, call_tool, prefix="Okay, I kept your cart as it is.")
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
            s["cart_snapshot"] = {}
            s["reply"] = "Your cart is empty. What would you like to order?"
            s["stage"] = "browse"
            return s

        s["cart_snapshot"] = cart_res.payload
        s["pending_relax_dish"] = None
        notes = await remove_ruled_out(s) if turn.extra_allergens or turn.exclude_words else []
        cart = s["cart_snapshot"]
        items = cart.get("items") or []
        if not items:
            s["stage"] = "browse"
            s["reply"] = " ".join([*notes, "Your cart is empty now. What would you like instead?"])
            return s
        note = " ".join(notes) + (" " if notes else "") + allergen_caveat(s).strip()

        async def keep_cart(message: str) -> GenieState:
            return await _preview_and_prompt(s, call_tool, prefix=f"{note}{message}")

        def find_line(words: Optional[str]) -> Optional[Dict[str, Any]]:
            tokens = (words or "").split()
            scored = [(sum(t in it["name"].lower() for t in tokens), it) for it in items]
            best = max(scored, key=lambda pair: pair[0])
            return best[1] if tokens and best[0] > 0 else None

        latest = next((it for it in items if it["dish_id"] == s.get("last_touched_dish_id")), items[-1])

        if turn.intent == "edit_remove":
            line = find_line(turn.swap_target) or (latest if turn.swap_target in ("it", "that", "this") else None)
            if line is None:
                return await keep_cart(f"I couldn't find {turn.swap_target} in your cart, so nothing changed.")
            await set_line_qty(s, line["dish_id"], 0)
            if not s["cart_snapshot"].get("items"):
                s["stage"] = "browse"
                s["reply"] = f"{note}Removed **{line['name']}**. Your cart is empty now. What would you like instead?"
                return s
            return await keep_cart(f"Removed **{line['name']}**.")

        if turn.intent == "edit_qty":
            desired_qty = int(latest["qty"]) + turn.qty_delta if turn.qty_delta else max(1, int(turn.qty or 2))
            delta = desired_qty - int(latest["qty"])
            if delta > 0:
                add_res = await call_tool("add_to_cart", {"dish_id": latest["dish_id"], "qty": delta})
                if not add_res.ok:
                    return await keep_cart(f"I couldn't change the quantity. {add_res.payload.get('message', '')}")
                s["cart_snapshot"] = add_res.payload
            elif delta < 0:
                await set_line_qty(s, latest["dish_id"], desired_qty)
            s["last_touched_dish_id"] = latest["dish_id"]
            return await keep_cart(f"Updated **{latest['name']}** to qty **{desired_qty}**.")

        menu = await full_menu(cart["restaurant_id"])
        if menu is None:
            return await keep_cart("I couldn't open this restaurant's menu just now, so nothing changed.")

        if turn.intent == "edit_add":
            return await add_dish(s, turn, cart, menu, keep_cart)

        # edit_swap: always the same restaurant, and the old dish leaves only after the new one is in.
        target = find_line(turn.swap_target) or latest
        spice_now = int(target.get("spice", 1))
        only_limits = not (turn.swap_target or turn.query or turn.less_spicy or turn.cheaper) and any(
            v is not None for v in (turn.max_price_paise, turn.max_eta_min, turn.min_spice, turn.max_spice)
        )
        if only_limits:
            by_id = {d["id"]: d for d in menu["dishes"]}
            if (
                fits_total(int(cart["subtotal_paise"]))
                and fits_time(int(cart["eta_min"]))
                and all(fits_spice(by_id[it["dish_id"]]) for it in items if it["dish_id"] in by_id)
            ):
                return await keep_cart("Your cart already fits that.")

        options = swap_options(cart, target, menu)
        if turn.less_spicy:
            constraints = dict(s.get("constraints", {}))
            constraints.pop("min_spice", None)
            constraints["max_spice"] = max(0, spice_now - 1)
            s["constraints"] = constraints
            live["state"] = s
            options = [d for d in options if int(d["spice"]) < spice_now]
        else:
            options = [d for d in options if fits_spice(d)]
        if turn.cheaper:
            options = [d for d in options if int(d["price_paise"]) < int(target["unit_price_paise"])]
        if turn.query:
            wanted = turn.query.split()
            options = [d for d in options if all(w in d["name"].lower() for w in wanted)]

        if not options:
            if turn.less_spicy and spice_now == 0:
                return await keep_cart(f"**{target['name']}** is already as mild as it gets (0 of 5), so I kept it.")
            wanted_label = turn.query or (
                "milder" if turn.less_spicy else "cheaper" if turn.cheaper else "within those limits"
            )
            return await keep_cart(
                f"I found nothing {'like ' if turn.query else ''}{wanted_label} at {cart.get('restaurant_name')} "
                "that is safe for you, so your cart is unchanged."
            )

        same_dish = base_name(target["name"])
        if turn.less_spicy:
            options.sort(key=lambda d: (int(d["spice"]), -float(d["rating"])))
        elif turn.cheaper or only_limits:
            options.sort(key=lambda d: (base_name(d["name"]) != same_dish, -float(d["rating"])))
        else:
            options.sort(key=lambda d: (base_name(d["name"]) == same_dish, -float(d["rating"])))
        new = options[0]
        error = await swap_line(s, target, new)
        if error:
            return await keep_cart(f"I couldn't swap it. {error}")
        return await keep_cart(
            f"Swapped **{target['name']}** (spice {spice_now}) for **{new['name']}** (spice {new['spice']}) "
            "from the same restaurant."
        )

    def best_match(
        dishes: List[Dict[str, Any]], query: str, *, qty: int, already_paise: int, travel: int, prep: int = 0
    ) -> Optional[Dict[str, Any]]:
        words = [w for w in query.split() if len(w) >= 3] or query.split()
        fits = [
            d
            for d in dishes
            if d.get("safe_for_you")
            and all(w in d["name"].lower() for w in words)
            and not chat_block(d)
            and fits_total(already_paise + int(d["price_paise"]) * qty)
            and fits_time(travel + max(prep, int(d["prep_min"])))
        ]
        return max(fits, key=lambda d: (base_name(d["name"]) == query, float(d["rating"])), default=None)

    async def add_dish(
        s: GenieState,
        turn: TurnParse,
        cart: Dict[str, Any],
        menu: Dict[str, Any],
        keep_cart: Callable[[str], Coroutine[Any, Any, GenieState]],
    ) -> GenieState:
        """Add to the current cart: this restaurant first, and never drop the cart without asking."""
        qty = max(1, int(turn.qty or 1))
        by_id = {d["id"]: d for d in menu["dishes"]}
        prep = max((int(by_id[it["dish_id"]]["prep_min"]) for it in cart["items"] if it["dish_id"] in by_id), default=0)
        dish = best_match(
            menu["dishes"], turn.query, qty=qty, already_paise=int(cart["subtotal_paise"]), travel=travel_min(menu), prep=prep
        )
        if dish:
            if dish["id"] not in s["candidates"]:
                s["candidates"].append(dish["id"])
            res = await call_tool("add_to_cart", {"dish_id": dish["id"], "qty": qty, "replace_cart": False})
            if not res.ok:
                return await keep_cart(f"I couldn't add it. {res.payload.get('message', '')}")
            s["cart_snapshot"] = res.payload
            s["last_touched_dish_id"] = dish["id"]
            return await keep_cart(f"Added **{qty} × {dish['name']}** to your cart.")

        here = [d for d in menu["dishes"] if all(w in d["name"].lower() for w in turn.query.split())]
        if here:
            blocked = here[0]
            why = blocked.get("blocked_reason") or (
                f"'{blocked['name']}' {chat_block(blocked)}." if chat_block(blocked) else "It would break the price or time limit you gave me."
            )
            return await keep_cart(f"I didn't add {turn.query}. {why}")

        found = await call_tool("search_restaurants", {"open_now": True, "limit": 5, "query": turn.query})
        for rest in found.payload.get("restaurants", []) if found.ok else []:
            other = await full_menu(rest["id"])
            if other is None:
                continue
            option = best_match(other["dishes"], turn.query, qty=qty, already_paise=0, travel=travel_min(other))
            if option is None:
                continue
            if option["id"] not in s["candidates"]:
                s["candidates"].append(option["id"])
            s["pending_relax_dish"] = {
                "dish_id": option["id"],
                "dish_name": option["name"],
                "restaurant_id": rest["id"],
                "restaurant_name": rest["name"],
                "eta_min": travel_min(other) + int(option["prep_min"]),
                "price_rs": float(option["price_rs"]),
                "qty": qty,
                "replaces_cart": True,
            }
            s["stage"] = "awaiting_relax"
            s["reply"] = (
                f"{cart['restaurant_name']} doesn't have {turn.query}. **{rest['name']}** has "
                f"**{option['name']}** for ₹{option['price_rs']:.0f}, but one order can only come from one restaurant. "
                "Should I empty your cart and order from there instead? Reply **yes** or **no**."
            )
            return s
        return await keep_cart(f"I couldn't find {turn.query} that is open and safe for you, so your cart is unchanged.")

    async def closed_reply(search_args: Dict[str, Any], turn: TurnParse) -> Optional[str]:
        """If the only thing wrong is the hour, say so and give the next opening time."""
        res = await call_tool("search_restaurants", {**search_args, "open_now": False, "limit": 50})
        shut = [r for r in res.payload.get("restaurants", []) if r.get("next_open_at")] if res.ok else []
        if not shut:
            return None
        first = min(shut, key=lambda r: r["next_open_at"])
        opens = datetime.fromisoformat(first["next_open_at"])
        day = "today" if opens.date() == now_ist().date() else "tomorrow"
        clock = opens.strftime("%I:%M %p").lstrip("0")
        dish = f" serving {turn.query or turn.cuisine}" if turn.query or turn.cuisine else " that fit your request"
        open_res = await call_tool("search_restaurants", {"open_now": True, "limit": 3})
        open_now = open_res.payload.get("restaurants", []) if open_res.ok else []
        reply = f"The restaurants{dish} are closed right now. **{first['name']}** opens first, at **{clock} {day}**."
        if open_now:
            names = ", ".join(f"{r['name']} ({', '.join(r['cuisine'])})" for r in open_now)
            reply += f" Open now: {names}."
        else:
            reply += " Nothing else that suits you is open right now."
        return reply

    async def node_search_and_act(s: GenieState) -> GenieState:
        turn = TurnParse(**s["turn"])
        constraints = s.get("constraints", {})
        # A new search retires any price that was waiting, so a later "yes" can't place the old cart.
        had_cart = bool(s.get("cart_snapshot", {}).get("items"))
        idle_stage: StageType = "cart" if had_cart else "browse"
        s["pending_confirmation_id"] = None
        s["pending_relax_dish"] = None
        s["requires_high_value_ack"] = False
        s["stage"] = idle_stage
        max_price_paise = constraints.get("max_price_paise")
        max_eta_min = constraints.get("max_eta_min")
        min_spice = constraints.get("min_spice")
        max_spice = constraints.get("max_spice")
        requested_qty = max(1, int(turn.qty or 1))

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
                            f"{d.get('blocked_reason', 'blocked by policy')} "
                            "Name another dish or cuisine and I'll look for a safe one."
                        )
                        s["stage"] = idle_stage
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
                closed = await closed_reply(search_args, turn)
                if closed:
                    s["reply"] = closed
                    return s
                s["reply"] = (
                    f"I couldn't find an open restaurant matching '{turn.raw_text}' that is safe for your profile "
                    "and constraints. Try widening the budget, ETA, or picking another dish."
                )
                s["stage"] = idle_stage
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
            travel = travel_min(menu_res.payload)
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
                chat_reason = chat_block(d)
                if chat_reason:
                    if exact_match and blocked_match is None:
                        blocked_match = {**d, "blocked_reason": f"it {chat_reason}, which you asked me to avoid"}
                    continue
                if not fits_time(travel + int(d["prep_min"])):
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
                f"I can't add **{blocked_match['name']}**: "
                f"{str(blocked_match.get('blocked_reason') or 'blocked by policy').rstrip('.')}. "
                "I'll never override your diet or allergen rules."
            )
            s["stage"] = idle_stage
            return s

        # If nothing met a strict ETA cap, search without max_eta_min and OFFER the closest safe option.
        if chosen_dish is None and max_eta_min is not None:
            relaxed_args = {k: v for k, v in search_args.items() if k != "max_eta_min"}
            rel_res = await call_tool("search_restaurants", relaxed_args)
            rel_rests = rel_res.payload.get("restaurants", []) if rel_res.ok else []
            rel_rests.sort(key=lambda r: int(r.get("eta_min", 999)))
            best_rel_dish: Optional[Dict[str, Any]] = None
            best_rel_rest: Optional[Dict[str, Any]] = None
            best_rel_eta = 0
            for rr in rel_rests[:6]:
                mr = await call_tool("get_menu", {"restaurant_id": rr["id"], "include_unsafe": True})
                if not mr.ok:
                    continue
                travel = travel_min(mr.payload)
                for d in mr.payload.get("dishes", []):
                    if not d.get("safe_for_you") or chat_block(d) or not fits_spice(d):
                        continue
                    if dish_budget_paise is not None and (d["price_paise"] * requested_qty) > dish_budget_paise:
                        continue
                    if query_words and not all(w in d["name"].lower() for w in query_words):
                        continue
                    eta = travel + int(d["prep_min"])
                    if best_rel_dish is None or eta < best_rel_eta:
                        best_rel_dish, best_rel_rest, best_rel_eta = d, rr, eta
            if best_rel_dish is not None and best_rel_dish["id"] not in s["candidates"]:
                s["candidates"].append(best_rel_dish["id"])
            if best_rel_dish is not None and best_rel_rest is not None:
                s["pending_relax_dish"] = {
                    "dish_id": best_rel_dish["id"],
                    "dish_name": best_rel_dish["name"],
                    "restaurant_id": best_rel_rest["id"],
                    "restaurant_name": best_rel_rest["name"],
                    "eta_min": best_rel_eta,
                    "price_rs": float(best_rel_dish["price_rs"]),
                    "qty": requested_qty,
                }
                s["stage"] = "awaiting_relax"
                s["asked_clarifying_question"] = False
                s["reply"] = (
                    f"No open restaurant meets your **{max_eta_min}-min** ETA cap. "
                    f"The closest safe option is **{best_rel_dish['name']}** from "
                    f"**{best_rel_rest['name']}** (ETA **{best_rel_eta} min**, ₹{best_rel_dish['price_rs']:.0f}). "
                    "Would you like me to add it and preview the order?"
                )
                return s

        if chosen_dish is None or chosen_rest is None:
            s["reply"] = await closed_reply(search_args, turn) or (
                "Nothing safe matched every limit you gave me. Try a higher price, more time or another dish."
            )
            s["stage"] = idle_stage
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
            s["stage"] = idle_stage
            return s

        s["cart_snapshot"] = add_res.payload
        await keep_only(s, chosen_dish["id"], requested_qty)
        s["last_touched_dish_id"] = chosen_dish["id"]
        s["asked_once"] = False

        defaults_note = f" (qty {requested_qty}, open now, {chosen_rest['city'].title()})"
        prefix = (
            f"Added **{requested_qty} × {chosen_dish['name']}** from **{chosen_rest['name']}**"
            f"{defaults_note}."
        )
        if query_words and not all(w in chosen_dish["name"].lower() for w in query_words):
            prefix = f"I couldn't find an open place with {turn.query} for you, so I picked the closest match. {prefix}"
        if had_cart:
            prefix += " This replaced your earlier cart."
        prefix += allergen_caveat(s)
        return await _preview_and_prompt(s, call_tool, prefix=prefix)

    # ---- Assemble explicit LangGraph StateGraph ----
    graph = StateGraph(GenieState)
    graph.add_node("parse", node_parse)
    graph.add_node("ask_clarify", node_ask_clarify)
    graph.add_node("note_allergy", node_note_allergy)
    graph.add_node("ask_again", node_ask_again)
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
            "note_allergy": "note_allergy",
            "ask_again": "ask_again",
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
        "note_allergy",
        "ask_again",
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
    # Limits given in chat hold for the whole cart, whichever edit led here.
    cart = s.get("cart_snapshot") or {}
    limits = s.get("constraints", {})
    if cart.get("items"):
        verdict = check_session_constraints(
            total_paise=int(cart.get("total_paise", 0)),
            eta_min=int(cart.get("eta_min", 0)),
            max_price_paise=limits.get("max_price_paise"),
            max_eta_min=limits.get("max_eta_min"),
        )
        if not verdict.allowed:
            s["pending_confirmation_id"] = None
            s["stage"] = "cart"
            s["reply"] = f"{prefix} {verdict.reason} Ask for something cheaper or quicker, or give me a new limit."
            return s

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
