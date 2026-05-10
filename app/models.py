from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


Confidence = Literal["high", "medium", "low"]
VerificationMethod = Literal["parallel_verified", "parallel_fallback"]
DiscoverySource = Literal["google_places", "parallel"]


class Geocoded(BaseModel):
    lat: float
    lng: float


class DistributorOut(BaseModel):
    id: int
    name: str
    address: str | None = None
    phone: str | None = None
    email: str | None = None
    website: str | None = None
    lat: float | None = None
    lng: float | None = None
    categories: list[str] = Field(default_factory=list)
    verified_categories: list[str] = Field(default_factory=list)
    verification_method: VerificationMethod
    discovery_source: DiscoverySource
    rating: float | None = None
    review_count: int | None = None
    supplied_ingredients: list[str] = Field(default_factory=list)
    search_radius_used_m: int
    confidence: Confidence | None = None


class CategorySummary(BaseModel):
    selected_count: int
    discovery_path: str
    radius_escalated_to_m: int | None = None
    ingredient_coverage: dict[str, int] = Field(default_factory=dict)


class FetchDistributorsResponse(BaseModel):
    restaurant_address: str
    geocoded: Geocoded
    categories_processed: list[str]
    distributors: list[DistributorOut]
    category_summary: dict[str, CategorySummary]


class RunConfig(BaseModel):
    address: str
    top_n: int = 3
    radii_m: dict[str, int]


# ----- RFP service models -----

RfpStatus = Literal["sent", "failed", "dry_run", "expired"]


class SendRFPsRequest(BaseModel):
    procurement_window_days: dict[str, int] | None = None
    waste_buffer: float = Field(default=0.15, ge=0)
    deadline_hours: dict[str, int] | None = None
    dry_run: bool = False


class RFPLineItemOut(BaseModel):
    name: str
    quantity: float
    unit: str
    window_days: int
    is_upsell: bool


class RFPRecord(BaseModel):
    rfp_id: int
    distributor_id: int
    distributor_name: str
    recipient_email: str
    used_fallback_email: bool
    ingredients_requested: list[RFPLineItemOut]
    deadline_at: datetime
    sent_at: datetime
    status: RfpStatus


class SendRFPsResponse(BaseModel):
    rfps_sent: int
    rfps_failed: int
    rfp_records: list[RFPRecord]
