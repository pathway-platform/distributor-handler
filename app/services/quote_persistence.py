"""Persist a parsed quote and decide its status.

Single transaction at the SQL layer (in db.upsert_quote_with_line_items);
this module orchestrates: upsert → re-read → validate → status update.
"""

from __future__ import annotations

import logging
from datetime import date, datetime
from typing import Any

from app import db
from app.config import get_settings
from app.services.quote_parser import ParsedQuote
from app.services.quote_validator import ValidationOutcome, validate_quote


logger = logging.getLogger(__name__)


def persist_parsed_quote(
    *,
    rfp_id: int,
    distributor_id: int,
    received_at: datetime,
    parsed: ParsedQuote,
) -> tuple[int, ValidationOutcome]:
    """Returns (quote_id, validation_outcome). The quote's `status` column has
    already been updated to outcome.status when this returns."""
    settings = get_settings()

    line_item_dicts: list[dict[str, Any]] = []
    for li in parsed.line_items:
        line_item_dicts.append(
            {
                "ingredient_id": li.ingredient_id,
                "ingredient_name_as_quoted": li.ingredient_name_as_quoted,
                "unit_price": li.unit_price,
                "currency": li.currency,
                "price_unit": li.price_unit,
                "minimum_order_qty": li.minimum_order_qty,
                "minimum_order_unit": li.minimum_order_unit,
                "lead_time_days": li.lead_time_days,
                "notes": li.notes,
            }
        )

    quote_id = db.upsert_quote_with_line_items(
        rfp_id=rfp_id,
        distributor_id=distributor_id,
        received_at=received_at,
        parse_confidence=parsed.parse_confidence,
        payment_terms=parsed.payment_terms,
        delivery_terms=parsed.delivery_terms,
        valid_until=_to_date(parsed.valid_until),
        line_items=line_item_dicts,
    )

    quote = db.get_quote_with_line_items(quote_id)
    outcome = validate_quote(
        quote=quote,
        line_items=quote["line_items"],
        max_followups=settings.max_followups_per_quote,
    )
    db.update_quote_status(quote_id, outcome.status)
    logger.info(
        "quote rfp_id=%d distributor_id=%d → status=%s missing_quote=%s missing_lines=%d",
        rfp_id,
        distributor_id,
        outcome.status,
        outcome.missing_quote_fields,
        len(outcome.missing_line_item_fields),
    )
    return quote_id, outcome


def _to_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None
