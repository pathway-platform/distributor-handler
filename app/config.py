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


@lru_cache
def get_settings() -> Settings:
    return Settings()


def radius_param_for_category(category: str) -> str:
    return f"radius_{category}_m"
