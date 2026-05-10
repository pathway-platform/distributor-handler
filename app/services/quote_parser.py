"""LLM-driven parser: distributor reply email → structured quote.

We pass the original RFP body + canonical line items (so the model can return
matched_ingredient_id) plus the reply body. OpenAI JSON-mode forces a
machine-readable response; we validate it lightly here and let the persistence
layer COALESCE-merge it with any prior data for the same (rfp, distributor).
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any

from openai import OpenAI

from app.config import get_settings


logger = logging.getLogger(__name__)


class QuoteParseError(Exception):
    pass


@dataclass
class ParsedLineItem:
    ingredient_id: int | None
    ingredient_name_as_quoted: str
    unit_price: float | None
    currency: str | None
    price_unit: str | None
    minimum_order_qty: float | None
    minimum_order_unit: str | None
    lead_time_days: int | None
    notes: str | None


@dataclass
class ParsedQuote:
    parse_confidence: str  # 'high' | 'medium' | 'low'
    payment_terms: str | None
    delivery_terms: str | None
    valid_until: str | None  # ISO date or None — caller converts to date
    line_items: list[ParsedLineItem]


_SYSTEM_PROMPT = """\
You extract structured quote data from a food distributor's reply to a Request
For Price Quote. Return ONE JSON object — nothing else, no prose, no markdown.

Use null for any field the email doesn't state. NEVER invent prices, lead
times, MOQs, or terms. If the email is ambiguous, use null and lower the
confidence.

Match each line in the reply to one of the canonical ingredients we provide
(by id). If you can't confidently match a reply line to a canonical ingredient,
set ingredient_id to null but still record the row as ingredient_name_as_quoted.

Schema:
{
  "parse_confidence": "high" | "medium" | "low",
  "payment_terms": string | null,
  "delivery_terms": string | null,
  "valid_until": "YYYY-MM-DD" | null,
  "line_items": [
    {
      "ingredient_id": integer | null,
      "ingredient_name_as_quoted": string,
      "unit_price": number | null,
      "currency": string | null,
      "price_unit": string | null,
      "minimum_order_qty": number | null,
      "minimum_order_unit": string | null,
      "lead_time_days": integer | null,
      "notes": string | null
    }
  ]
}
"""


def parse_reply_email(
    *,
    rfp_body: str,
    rfp_line_items: list[dict[str, Any]],
    reply_body: str,
) -> ParsedQuote:
    settings = get_settings()
    if not settings.openai_api_key:
        raise QuoteParseError("OPENAI_API_KEY is not configured")

    canonical = [
        {
            "id": int(li["ingredient_id"]),
            "name": li["canonical_name"],
            "unit": li["unit"],
            "category": li["category"],
        }
        for li in rfp_line_items
    ]

    user_msg = (
        "ORIGINAL RFP (sent to the distributor):\n"
        "----------------------------------------\n"
        f"{rfp_body}\n\n"
        "CANONICAL INGREDIENTS (return matched_ingredient_id from this list):\n"
        f"{json.dumps(canonical, indent=2)}\n\n"
        "DISTRIBUTOR'S REPLY EMAIL:\n"
        "----------------------------------------\n"
        f"{reply_body}\n"
    )

    client = OpenAI(api_key=settings.openai_api_key)
    try:
        resp = client.chat.completions.create(
            model=settings.openai_model,
            response_format={"type": "json_object"},
            messages=[
                {"role": "system", "content": _SYSTEM_PROMPT},
                {"role": "user", "content": user_msg},
            ],
            temperature=0,
        )
    except Exception as e:  # noqa: BLE001
        raise QuoteParseError(f"OpenAI call failed: {e}") from e

    raw = resp.choices[0].message.content or "{}"
    return _coerce(raw)


def _coerce(raw: str) -> ParsedQuote:
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise QuoteParseError(f"LLM returned invalid JSON: {e}") from e

    if not isinstance(data, dict):
        raise QuoteParseError("LLM returned non-object JSON")

    confidence = data.get("parse_confidence")
    if confidence not in ("high", "medium", "low"):
        confidence = "low"

    line_items_raw = data.get("line_items") or []
    if not isinstance(line_items_raw, list):
        raise QuoteParseError("line_items is not a list")

    line_items: list[ParsedLineItem] = []
    for item in line_items_raw:
        if not isinstance(item, dict):
            continue
        name = (item.get("ingredient_name_as_quoted") or "").strip()
        if not name:
            continue  # rows without a name aren't useful
        line_items.append(
            ParsedLineItem(
                ingredient_id=_safe_int(item.get("ingredient_id")),
                ingredient_name_as_quoted=name,
                unit_price=_safe_float(item.get("unit_price")),
                currency=_safe_str(item.get("currency")),
                price_unit=_safe_str(item.get("price_unit")),
                minimum_order_qty=_safe_float(item.get("minimum_order_qty")),
                minimum_order_unit=_safe_str(item.get("minimum_order_unit")),
                lead_time_days=_safe_int(item.get("lead_time_days")),
                notes=_safe_str(item.get("notes")),
            )
        )

    return ParsedQuote(
        parse_confidence=confidence,
        payment_terms=_safe_str(data.get("payment_terms")),
        delivery_terms=_safe_str(data.get("delivery_terms")),
        valid_until=_safe_str(data.get("valid_until")),
        line_items=line_items,
    )


def _safe_int(v) -> int | None:
    if v is None or v == "":
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _safe_float(v) -> float | None:
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _safe_str(v) -> str | None:
    if v is None:
        return None
    s = str(v).strip()
    return s or None
