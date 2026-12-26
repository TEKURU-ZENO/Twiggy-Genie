"""Central configuration and domain constants for Twiggy Genie.

All ETA, pricing, confirmation, and guardrail constants live here so they are
auditable, testable, and documented directly from one source of truth.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Dict, List, Tuple

from pydantic_settings import BaseSettings, SettingsConfigDict


# City speeds in km/h used by the deterministic ETA formula.
CITY_SPEED_KMPH: Dict[str, float] = {
    "bengaluru": 18.0,
    "bangalore": 18.0,
    "mumbai": 18.0,
    "delhi": 22.0,
    "new delhi": 22.0,
    "hyderabad": 22.0,
    "pune": 22.0,
    "chennai": 22.0,
    "kolkata": 22.0,
}

# Fallback area centroids (lat, lng) if a dataset only provides city/area names.
CITY_CENTROIDS: Dict[str, Tuple[float, float]] = {
    "bengaluru": (12.9716, 77.5946),
    "mumbai": (19.0760, 72.8777),
    "delhi": (28.6139, 77.2090),
    "hyderabad": (17.3850, 78.4867),
    "pune": (18.5204, 73.8567),
    "chennai": (13.0827, 80.2707),
}

AREA_CENTROIDS: Dict[Tuple[str, str], Tuple[float, float]] = {
    ("bengaluru", "indiranagar"): (12.9784, 77.6408),
    ("bengaluru", "koramangala"): (12.9352, 77.6245),
    ("bengaluru", "hsr layout"): (12.9116, 77.6389),
    ("bengaluru", "whitefield"): (12.9698, 77.7500),
    ("bengaluru", "jayanagar"): (12.9299, 77.5838),
    ("mumbai", "bandra"): (19.0596, 72.8295),
    ("mumbai", "andheri"): (19.1136, 72.8697),
    ("mumbai", "powai"): (19.1176, 72.9060),
    ("mumbai", "lower parel"): (18.9977, 72.8376),
    ("delhi", "connaught place"): (28.6315, 77.2167),
    ("delhi", "hauz khas"): (28.5494, 77.2001),
    ("delhi", "saket"): (28.5245, 77.2066),
    ("delhi", "lajpat nagar"): (28.5677, 77.2433),
    ("hyderabad", "banjara hills"): (17.4156, 78.4347),
    ("hyderabad", "hitech city"): (17.4435, 78.3772),
    ("hyderabad", "jubilee hills"): (17.4326, 78.4071),
    ("hyderabad", "gachibowli"): (17.4401, 78.3489),
    ("pune", "koregaon park"): (18.5362, 73.8940),
    ("pune", "baner"): (18.5590, 73.7868),
    ("pune", "viman nagar"): (18.5679, 73.9143),
    ("pune", "kothrud"): (18.5074, 73.8077),
    ("chennai", "adyar"): (13.0012, 80.2565),
    ("chennai", "t nagar"): (13.0418, 80.2341),
    ("chennai", "velachery"): (12.9815, 80.2180),
    ("chennai", "anna nagar"): (13.0850, 80.2101),
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Database
    database_url: str = "sqlite+aiosqlite:///./twiggy.db"

    # Auth & security
    session_token_ttl_hours: int = 24
    mcp_token_ttl_days: int = 30
    eval_token_ttl_hours: int = 24
    confirmation_ttl_seconds: int = 300
    eval_rate_limit_per_min: int = 30
    password_hash_iterations: int = 200_000

    # Simulator
    sim_speed: float = 60.0
    sim_poll_interval_seconds: float = 0.5
    enable_simulator: bool = True

    # Commerce & ETA constants (integer paise: 100 paise = ₹1)
    high_value_threshold_paise: int = 200_000  # ₹2,000
    delivery_fee_paise: int = 4_000  # ₹40
    tax_rate_bps: int = 500  # 5% GST
    max_qty_per_line: int = 20
    max_items_per_cart: int = 30
    eta_pickup_min: int = 5
    eta_road_factor: float = 1.3
    eta_default_city_speed_kmph: float = 22.0

    # LLM & agent tool transport config
    genie_tool_transport: str = "direct"  # direct | http (use http in production)
    mcp_self_url: str = "http://127.0.0.1:8000"
    # Public hostnames allowed to reach /mcp (comma separated). Localhost is always allowed,
    # and Render sets RENDER_EXTERNAL_HOSTNAME automatically.
    mcp_allowed_hosts: str = ""
    render_external_hostname: str = ""
    llm_provider: str = "deterministic"  # deterministic | gemini | groq | openai
    llm_model: str = "gemini-2.5-flash"
    llm_parser_model: str = "gemini-2.5-flash"
    llm_timeout_seconds: float = 8.0
    llm_price_per_1m_input_usd: float = 0.0
    llm_price_per_1m_output_usd: float = 0.0
    inr_per_usd: float = 84.0
    google_api_key: str = ""
    groq_api_key: str = ""
    openai_api_key: str = ""

    # Bonus feature flags
    flag_hinglish: bool = True
    flag_time_of_day: bool = True
    flag_voice: bool = False

    # Server / CORS
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    env: str = "development"
    # Evals and tests only: pretend it is this IST time ("13:00") so opening hours are reproducible.
    # Ignored when ENV=production.
    fixed_clock_ist: str = ""
    log_level: str = "INFO"

    @property
    def cors_origin_list(self) -> List[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def mcp_allowed_host_list(self) -> List[str]:
        extra = [*self.mcp_allowed_hosts.split(","), self.render_external_hostname]
        return ["127.0.0.1:*", "localhost:*", "[::1]:*", *(h.strip() for h in extra if h.strip())]

    @property
    def is_postgres(self) -> bool:
        return self.database_url.startswith("postgresql")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


def reset_settings_cache() -> None:
    get_settings.cache_clear()
