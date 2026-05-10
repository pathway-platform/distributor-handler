from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


PROJECT_ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = PROJECT_ROOT / ".env"


CATEGORY_QUERIES: dict[str, list[str]] = {
    "produce": ["produce wholesaler", "fruit and vegetable distributor"],
    "meat": ["meat distributor", "wholesale butcher"],
    "seafood": ["seafood distributor", "fish wholesaler"],
    "dairy": ["dairy distributor", "cheese wholesaler"],
    "dry_goods": ["restaurant supply", "food service distributor"],
    "beverages": ["beverage distributor", "wine wholesaler"],
    "specialty": ["specialty food distributor", "gourmet food wholesaler"],
}

DEFAULT_RADIUS_M: dict[str, int] = {
    "produce": 50_000,
    "meat": 50_000,
    "seafood": 50_000,
    "dairy": 50_000,
    "dry_goods": 100_000,
    "beverages": 80_000,
    "specialty": 100_000,
}

UTILITY_CATEGORY = "utility"
MAX_RADIUS_ESCALATIONS = 2
RADIUS_ESCALATION_FACTOR = 1.5
PARALLEL_VERIFY_CONCURRENCY = 5
GEOCODE_TIMEOUT_S = 10.0
PLACES_TIMEOUT_S = 15.0
PARALLEL_TIMEOUT_S = 60.0


# ----- RFP service constants -----

CATEGORY_TO_WINDOW_CLASS: dict[str, str] = {
    "produce": "perishable",
    "meat": "perishable",
    "seafood": "perishable",
    "dairy": "perishable",
    "dry_goods": "dry_good",
    "beverages": "dry_good",
    "specialty": "dry_good",
}

PROCUREMENT_WINDOWS_DEFAULT: dict[str, int] = {
    "perishable": 7,
    "dry_good": 30,
    "frozen": 14,
}

RFP_DEADLINE_HOURS_DEFAULT: dict[str, int] = {
    "produce": 48,
    "meat": 72,
    "seafood": 48,
    "dairy": 48,
    "dry_goods": 120,
    "beverages": 120,
    "specialty": 168,
}

WASTE_BUFFER_DEFAULT = 0.15
RFP_SEND_CONCURRENCY = 5


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(ENV_FILE),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "distributor-handler"
    env: str = "local"
    log_level: str = "info"

    google_maps_api_key: str = ""
    parallel_api_key: str = ""

    db_path: str = "./rfp.db"

    parallel_api_base: str = "https://api.parallel.ai"
    parallel_search_path: str = "/v1/search"

    host: str = "0.0.0.0"
    port: int = 8001

    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from_address: str = ""
    smtp_fallback_address: str = ""
    smtp_use_tls: bool = True
    # Demo override: every RFP recipient is replaced with this address so all
    # demo traffic lands in one operator-owned mailbox. Production would route
    # to distributor.email and only fall back when null.
    distributor_mailbox_address: str = ""

    restaurant_name: str = "Our Restaurant"
    restaurant_email: str = ""
    restaurant_timezone: str = "America/New_York"

    imap_host: str = "imap.gmail.com"
    imap_port: int = 993
    imap_user: str = ""
    imap_password: str = ""
    imap_poll_interval_seconds: int = 60

    max_followups_per_quote: int = 2

    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"


@lru_cache
def get_settings() -> Settings:
    return Settings()


def radius_param_for_category(category: str) -> str:
    return f"radius_{category}_m"
