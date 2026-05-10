"""Decide a quote's status after each persist cycle.

Required per line item: unit_price, price_unit, lead_time_days.
Required per quote:     payment_terms.

Status transitions:
  all required fields present  -> 'complete'
  followup_count < max         -> 'awaiting_followup'
  otherwise                    -> 'manual_review'
"""

from __future__ import annotations

from dataclasses import dataclass


REQUIRED_LINE_ITEM_FIELDS = ("unit_price", "price_unit", "lead_time_days")
REQUIRED_QUOTE_FIELDS = ("payment_terms",)


@dataclass
class ValidationOutcome:
    status: str  # 'complete' | 'awaiting_followup' | 'manual_review'
    missing_quote_fields: list[str]
    missing_line_item_fields: dict[str, list[str]]  # ingredient_name → fields


def validate_quote(
    *,
    quote: dict,
    line_items: list[dict],
    max_followups: int,
) -> ValidationOutcome:
    missing_quote = [f for f in REQUIRED_QUOTE_FIELDS if not quote.get(f)]
    missing_line: dict[str, list[str]] = {}
    for li in line_items:
        gaps = [f for f in REQUIRED_LINE_ITEM_FIELDS if not _present(li.get(f))]
        if gaps:
            name = li.get("ingredient_name_as_quoted") or f"line {li.get('id')}"
            missing_line[name] = gaps

    if not missing_quote and not missing_line:
        return ValidationOutcome("complete", [], {})

    followup_count = int(quote.get("followup_count") or 0)
    if followup_count < max_followups:
        return ValidationOutcome("awaiting_followup", missing_quote, missing_line)

    return ValidationOutcome("manual_review", missing_quote, missing_line)


def _present(v) -> bool:
    """Numeric 0 is a valid value (e.g. lead_time_days=0 for same-day delivery),
    so we only treat None and empty-string as missing."""
    return not (v is None or v == "")
