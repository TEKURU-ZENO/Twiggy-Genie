"""Provider-agnostic chat model factory for Genie's structured TurnParse.

Returns None in `deterministic` mode (zero external API calls) or when the selected
provider's API key / optional SDK package is unavailable, so callers cleanly fall back
to `parse_turn_keywords`.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from backend.app.config import get_settings

logger = logging.getLogger("twiggy.llm")

_MODEL_CACHE: Dict[str, Any] = {}


def reset_model_cache() -> None:
    _MODEL_CACHE.clear()


def get_chat_model(provider_override: Optional[str] = None) -> Optional[Any]:
    settings = get_settings()
    provider = (provider_override or settings.llm_provider or "deterministic").strip().lower()
    if provider in ("deterministic", "none", "mock", ""):
        return None

    cache_key = f"{provider}:{settings.llm_parser_model}:{settings.llm_timeout_seconds}"
    if cache_key in _MODEL_CACHE:
        return _MODEL_CACHE[cache_key]

    model: Optional[Any] = None
    timeout = float(settings.llm_timeout_seconds)

    if provider == "gemini":
        if not settings.google_api_key:
            logger.warning("LLM_PROVIDER=gemini set without GOOGLE_API_KEY; falling back to keyword parser")
            return None
        try:
            from langchain_google_genai import ChatGoogleGenerativeAI

            model = ChatGoogleGenerativeAI(
                model=settings.llm_parser_model,
                google_api_key=settings.google_api_key,
                temperature=0,
                timeout=timeout,
            )
        except ImportError:
            logger.warning("langchain-google-genai not installed; install with pip install '.[llm]'")
            return None

    elif provider == "groq":
        if not settings.groq_api_key:
            logger.warning("LLM_PROVIDER=groq set without GROQ_API_KEY; falling back to keyword parser")
            return None
        try:
            from langchain_groq import ChatGroq

            model = ChatGroq(
                model=settings.llm_parser_model,
                groq_api_key=settings.groq_api_key,
                temperature=0,
                request_timeout=timeout,
            )
        except ImportError:
            logger.warning("langchain-groq not installed; install with pip install '.[llm]'")
            return None

    elif provider == "openai":
        if not settings.openai_api_key:
            logger.warning("LLM_PROVIDER=openai set without OPENAI_API_KEY; falling back to keyword parser")
            return None
        try:
            from langchain_openai import ChatOpenAI

            model = ChatOpenAI(
                model=settings.llm_parser_model,
                api_key=settings.openai_api_key,
                temperature=0,
                timeout=timeout,
            )
        except ImportError:
            logger.warning("langchain-openai not installed; install with pip install '.[llm]'")
            return None
    else:
        logger.warning("Unknown LLM_PROVIDER=%s; falling back to keyword parser", provider)
        return None

    _MODEL_CACHE[cache_key] = model
    return model


def extract_usage_tokens(obj: Any) -> Dict[str, int]:
    """Best-effort extraction of input/output tokens from LangChain AIMessage / dict."""
    meta = getattr(obj, "usage_metadata", None)
    if meta is None and isinstance(obj, dict):
        meta = obj.get("usage_metadata")
    if isinstance(meta, dict):
        return {
            "input_tokens": int(meta.get("input_tokens") or meta.get("prompt_tokens") or 0),
            "output_tokens": int(meta.get("output_tokens") or meta.get("completion_tokens") or 0),
        }
    return {"input_tokens": 0, "output_tokens": 0}


def estimate_cost(input_tokens: int, output_tokens: int) -> Dict[str, float]:
    settings = get_settings()
    usd = (
        (input_tokens / 1_000_000.0) * settings.llm_price_per_1m_input_usd
        + (output_tokens / 1_000_000.0) * settings.llm_price_per_1m_output_usd
    )
    return {"usd": round(usd, 6), "inr": round(usd * settings.inr_per_usd, 4)}
