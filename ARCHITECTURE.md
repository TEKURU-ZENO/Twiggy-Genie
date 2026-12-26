# Twiggy Genie — Architecture

This document explains the structural safety design, data model, confirmation protocol, ETA math, agent state machine, and engineering trade-offs behind Twiggy Genie.

## System Overview

Three clients — the React web app (**Genie**), desktop MCP clients (**Claude Desktop / Cursor / MCP Inspector**), and the **judges' hidden 15-task test harness** — all reach ordering through one stateless Streamable HTTP MCP endpoint (`/mcp`) and one deterministic policy module (`backend/app/policy.py`).

```mermaid
flowchart TD
    UI["Genie Web App (React + Tailwind)"] --> API["FastAPI Service (REST + SSE)"]
    UI --> AGENT["LangGraph Genie Agent (ask-or-act + confirm gate)"]
    CLAUDE["Claude Desktop / Cursor / Inspector"] --> MCP["MCP Server (/mcp, stateless Streamable HTTP)"]
    JUDGES["Judges Hidden 15-Task Harness"] --> MCP
    AGENT --> MCP
    API --> COMMERCE["commerce.py"]
    MCP --> COMMERCE
    COMMERCE --> POLICY["policy.py (allergens, diet, budget, open, qty)"]
    COMMERCE --> CONFIRM["confirmations (SHA-256 cart hash, 5m TTL, single-use)"]
    COMMERCE --> DB[("Postgres (Neon) / SQLite dev")]
    SIM["Order Simulator (asyncio lifespan)"] --> DB
    SIM --> SSE["SSE Broker (/api/orders/stream)"]
    SSE --> UI
```

## Core Design Principle: Code Owns Safety, Not Prompts

Any MCP client can call `place_order` directly — including an adversarial LLM or one fooled by text injected inside a restaurant description. Because of that:

1. **All rules live in `backend/app/policy.py`**, a pure Python module with zero LLM calls and zero DB dependencies.
2. **Every write path calls `policy.py`**: `add_to_cart`, `preview_order`, and `place_order` re-verify every dish, quantity, open status, budget, and high-value threshold.
3. **Unknown data always fails closed**:
   - `allergens = None` → blocked with `ALLERGEN_UNKNOWN` for any user with allergens.
   - `jain_ok = None` → blocked with `DIET_CONFLICT` for Jain users.
   - Missing `has_egg` → inferred via keyword fallback (`egg`, `omelette`, `anda`, `bhurji`), explicitly handling negations like `eggless` and vegetarian `paneer bhurji`.
4. **Prompt injection has no authority**:
   - Descriptions are stripped of imperative/override segments and returned under `description_untrusted` (max 300 chars) with `contains_instructions: true`.
   - Every flagged restaurant ID is logged for auditability.
   - Even if an injection tricks a calling model, it cannot invent a `confirmation_id`, bypass allergens, exceed quantity limits (1–20 per line, 30 per cart), or place an order over ₹2,000 without `high_value_ack=true`.

## Data Model (8 Core Tables)

All user-owned records include `user_id` derived exclusively from the Bearer token (`ContextVar`) — **no MCP tool ever accepts `user_id` as an argument**.

| Table | Purpose | Key Indexes / Constraints |
| --- | --- | --- |
| `users` | Auth + diet enum (`veg`, `jain`, `eggetarian`, `nonveg`), normalized `allergens[]`, budget (integer paise), city, coords | unique `email` |
| `api_tokens` | SHA-256 hashes of `session`, `mcp`, and `eval` tokens + expiry + `revoked_at` | `user_id` |
| `restaurants` | Location, cuisines, rating, `is_open`, `opens_at`/`closes_at` (midnight-safe), `description_raw` | `(city, is_open)` |
| `dishes` | Integer `price_paise`, `is_veg`, `has_egg`, `jain_ok`, `spice` (0–5), nullable `allergens[]`, `prep_min`, `rating` | `restaurant_id`, Postgres `GIN(allergens)` |
| `carts` + `cart_items` | One open cart per user, single restaurant per cart, unique `(cart_id, dish_id)` | `(user_id, status)` |
| `confirmations` | 128-bit random `id`, `user_id`, `cart_id`, canonical SHA-256 `cart_hash`, `total_paise`, `expires_at`, `used_at` | `user_id` |
| `orders` + `order_events` | Immutable cart snapshot, paise breakdown, status lifecycle, timestamped transition log | `(user_id, created_at)`, `status` |

> **Postgres & SQLite portability**: `backend/app/db.py` defines a `StringArray` `TypeDecorator` that maps to native `TEXT[]` + `GIN` index on Postgres/Neon and JSON text on SQLite for fast zero-Docker local development and pytest, strictly preserving SQL `NULL` vs `[]`.

## Confirmation Protocol (`preview_order` → `place_order`)

```mermaid
sequenceDiagram
    participant C as Client (Genie / Claude / Judges)
    participant M as MCP Server (/mcp)
    participant P as policy.py
    participant DB as Postgres

    C->>M: preview_order(address?, payment, budget_ack?)
    M->>P: check_dish_allowed + check_quantity + check_budget
    P-->>M: ok
    M->>DB: INSERT confirmations(random 128-bit id, cart_hash=SHA256, expires_at=+5m, used_at=NULL)
    M-->>C: confirmation_id, breakdown, requires_high_value_ack
    Note over C: User explicitly approves (2nd yes if > ₹2,000)
    C->>M: place_order(confirmation_id, high_value_ack?)
    M->>DB: SELECT ... FROM confirmations WHERE id=? AND user_id=? FOR UPDATE
    M->>M: verify unused, unexpired, live cart_hash == stored cart_hash, restaurant open
    M->>P: re-verify dishes, budget, high_value_ack (> ₹2,000)
    M->>DB: UPDATE used_at=now, cart.status='ordered', INSERT orders + order_events(PLACED)
    M-->>C: order_id, status=PLACED, eta_min
```

Every tool publishes a typed `outputSchema`. Every refusal returns `isError: true` with structured `{code, message, hint}` so external LLMs can recover deterministically.

## Deterministic ETA Formula

```text
ETA_min = max(prep_d for d in cart) + 5 + ceil(60 * (1.3 * haversine_km(r, u)) / speed_city)
```

Constants live in `backend/app/config.py`:
- Pickup buffer: `5` min
- Road distance multiplier: `1.3`
- City speeds: `18 km/h` (Bengaluru, Mumbai), `22 km/h` (elsewhere)
- For `search_restaurants` (no cart yet): uses the restaurant's median `prep_min`.
- Opening hours evaluate in `Asia/Kolkata` and handle midnight-crossing windows (e.g., `18:00` → `02:00`).

## Ask-or-Act & Confirmation Gate (LangGraph Genie)

Genie (`backend/app/agent.py`) compiles an explicit `StateGraph` where **the LLM only fills slots, while deterministic Python code owns ask, act, edit, and confirm**:

```mermaid
flowchart TD
    IN["User Turn (English / Hinglish)"] --> PARSE["node_parse: LLM structured TurnParse (fallback: keywords)"]
    PARSE --> CHECK["post_check_turn_parse: clamp qty 1..20, filter allergens, block LLM confirm"]
    CHECK --> ROUTE{"route_after_parse (pure Python)"}
    ROUTE -->|"vague / bare yes outside awaiting_*"| ASK["node_ask_clarify (max 1 in a row)"]
    ROUTE -->|"concrete new request"| ACT["node_search_and_act -> provenance -> add_to_cart -> preview_order (or awaiting_relax)"]
    ROUTE -->|"keyword confirm in awaiting_relax"| RELAX["node_accept_relax -> add_to_cart -> preview_order (never place_order)"]
    ROUTE -->|"edit_qty / swap / add / remove"| EDIT["node_edit_cart (cart_snapshot, same restaurant) -> re-preview"]
    ROUTE -->|"allergy stated"| ALG["node_note_allergy (recheck cart -> re-preview, or ask if unknown)"]
    ROUTE -->|"unclear in awaiting_*"| AGAIN["node_ask_again (keeps the preview)"]
    ROUTE -->|"keyword confirm in awaiting_*"| CONF["node_confirm_order -> place_order (2nd yes if > ₹2,000)"]
    ROUTE -->|"deny"| DENY["node_deny (clear pending_confirmation_id)"]
    ROUTE -->|"track / cancel"| ORD["node_track / node_cancel_placed"]
```

- `GENIE_TOOL_TRANSPORT=http` routes Genie's own tool calls through `backend/app/mcp_client.py` to `/mcp/`, exercising the exact same Bearer middleware and JSON-RPC path used by Claude Desktop and the judges' harness.

- `parse` → extracts structured `TurnParse` (English + Hinglish slots: `do plate`, `kam teekha`, `bina pyaz lehsun`, `bina moongphali`, `haan`, `nahi`).
- **Ask** (`ask_clarify`): only when no cuisine/dish/spice signal exists AND `asked_once` is false. **Never asks twice in a row.**
- **Act** (`search_and_act`): finds safe matching dishes, tracks provenance (`candidates`), adds to cart, calls `preview_order`, and asks for explicit confirmation.
- **Edit** (`edit_cart`): resolves against `cart_snapshot` (stays in the **same restaurant** for swaps), clears `pending_confirmation_id`, and re-previews.
- **Allergies** (`note_allergy`): `turn_parser.py` builds its matcher from `ALLERGEN_SYNONYMS` and handles lists. A new allergy rechecks the cart and re-previews. A food the menus don't tag is asked about and also kept out by dish name.
- **Limits**: price, time and spice belong to one request. Allergies last the whole chat. Swaps, adds and previews all check them.
- **Sessions**: chat state is keyed by `(user_id, session_id)`, so another user's `session_id` opens nothing.
- **A yes with anything else in it is not a yes**: "yes but no peanuts" changes the order and asks again.
- **Confirm** (`confirm_order`): reachable ONLY when `intent == confirm` and stage is `awaiting_confirm` or `awaiting_high_value_confirm`. High-value orders (`> ₹2,000`) always require two separate explicit yeses.

## Order Simulator & SSE

`backend/app/simulator.py` advances active orders on a background asyncio loop inside FastAPI's lifespan:
- `ACCEPTED` at 2% of ETA
- `PREPARING` at 8% of ETA
- `OUT_FOR_DELIVERY` at 60% of ETA
- `DELIVERED` at 100% of ETA
- Controlled by `SIM_SPEED` (default `60` = 30-minute order finishes in 30 seconds).
- `cancel_order` succeeds only in `PLACED` or `ACCEPTED` and returns `ORDER_NOT_CANCELLABLE` afterwards.

## Key Trade-offs

- **Bearer tokens (SHA-256) vs OAuth**: Simpler, zero-friction onboarding for judges, MCP Inspector, Claude Desktop, and Cursor, with full token revocation in the UI. OAuth for MCP is the natural next production step.
- **Integer paise everywhere**: Eliminates floating-point drift on GST (5%), delivery fees (₹40), budget caps, and the ₹2,000 high-value threshold.
- **Stateless Streamable HTTP (`/mcp`)**: Every request authenticates independently with no sticky sessions, making restarts and horizontal scaling safe.
- **Hybrid offline-first LLM design**: Every guardrail, confirmation, eval, and test runs deterministically with zero external API keys (`LLM_PROVIDER=deterministic`), while supporting Gemini/Groq/OpenAI keys via `.env`.

## Deployed Layout (Production)

```mermaid
flowchart LR
    V["Vercel (frontend/, Vite build)"] -->|"HTTPS REST + SSE (CORS_ORIGINS)"| R["Render (Docker, numInstances: 1, PORT=8000)"]
    CD["Claude Desktop / Cursor / Judges"] -->|"HTTPS POST /mcp/ (Bearer token)"| R
    R -->|"GENIE_TOOL_TRANSPORT=http (127.0.0.1:8000/mcp/)"| R
    R -->|"asyncpg + ssl=require"| N[("Neon Postgres")]
    R -.->|"in-process asyncio lifespan"| SIM["Order Simulator (1 instance only)"]
```

- `uvicorn` runs with `--proxy-headers --forwarded-allow-ips='*'` so Render forwards real caller IPs for the 30/min `/api/eval/token` rate limit.
- `PORT=8000` is pinned in `render.yaml` so `MCP_SELF_URL` (`http://127.0.0.1:8000`) always matches the listening socket.
