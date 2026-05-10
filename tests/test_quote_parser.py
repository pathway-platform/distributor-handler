"""Quote parser fixture tests with the OpenAI client patched.

We don't hit the network; we validate the contract — given a believable LLM
response (or a malformed one), what does our coercion layer produce?
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.services import quote_parser
from app.services.quote_parser import (
    QuoteParseError,
    _coerce,
    parse_reply_email,
)


def test_coerce_complete_response():
    raw = json.dumps(
        {
            "parse_confidence": "high",
            "payment_terms": "Net 30",
            "delivery_terms": "FOB origin",
            "valid_until": "2026-06-01",
            "line_items": [
                {
                    "ingredient_id": 1,
                    "ingredient_name_as_quoted": "Roma tomatoes",
                    "unit_price": 2.5,
                    "currency": "USD",
                    "price_unit": "kg",
                    "minimum_order_qty": 10,
                    "minimum_order_unit": "kg",
                    "lead_time_days": 2,
                    "notes": None,
                }
            ],
        }
    )
    out = _coerce(raw)
    assert out.parse_confidence == "high"
    assert out.payment_terms == "Net 30"
    assert out.valid_until == "2026-06-01"
    assert len(out.line_items) == 1
    li = out.line_items[0]
    assert li.ingredient_id == 1
    assert li.unit_price == 2.5
    assert li.lead_time_days == 2


def test_coerce_partial_response_treats_blank_strings_as_null():
    raw = json.dumps(
        {
            "parse_confidence": "medium",
            "payment_terms": "",
            "delivery_terms": "  ",
            "valid_until": None,
            "line_items": [
                {
                    "ingredient_id": None,
                    "ingredient_name_as_quoted": "tomato",
                    "unit_price": "",
                    "price_unit": "kg",
                    "lead_time_days": None,
                }
            ],
        }
    )
    out = _coerce(raw)
    assert out.payment_terms is None
    assert out.delivery_terms is None
    assert out.line_items[0].unit_price is None
    assert out.line_items[0].ingredient_id is None
    assert out.line_items[0].price_unit == "kg"


def test_coerce_invalid_confidence_falls_back_to_low():
    raw = json.dumps({"parse_confidence": "very_high", "line_items": []})
    out = _coerce(raw)
    assert out.parse_confidence == "low"


def test_coerce_drops_line_items_without_a_quoted_name():
    raw = json.dumps(
        {
            "parse_confidence": "low",
            "line_items": [
                {"ingredient_name_as_quoted": "", "unit_price": 5},
                {"ingredient_name_as_quoted": "basil", "unit_price": 8},
            ],
        }
    )
    out = _coerce(raw)
    assert len(out.line_items) == 1
    assert out.line_items[0].ingredient_name_as_quoted == "basil"


def test_coerce_raises_on_invalid_json():
    with pytest.raises(QuoteParseError):
        _coerce("not json at all")


def test_coerce_raises_on_non_object_root():
    with pytest.raises(QuoteParseError):
        _coerce("[1, 2, 3]")


def test_parse_reply_email_passes_canonical_ingredients_to_llm(monkeypatch):
    """End-to-end through parse_reply_email with the OpenAI client mocked."""
    captured = {}

    class _MockClient:
        def __init__(self, api_key):
            self.api_key = api_key
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

        def _create(self, **kwargs):
            captured.update(kwargs)
            content = json.dumps(
                {
                    "parse_confidence": "high",
                    "payment_terms": "Net 30",
                    "line_items": [
                        {
                            "ingredient_id": 99,
                            "ingredient_name_as_quoted": "tomato",
                            "unit_price": 2.5,
                            "price_unit": "kg",
                            "lead_time_days": 2,
                        }
                    ],
                }
            )
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
            )

    monkeypatch.setattr(quote_parser, "OpenAI", _MockClient)
    monkeypatch.setattr(
        quote_parser,
        "get_settings",
        lambda: SimpleNamespace(openai_api_key="sk-fake", openai_model="gpt-4o-mini"),
    )

    out = parse_reply_email(
        rfp_body="please quote",
        rfp_line_items=[
            {"ingredient_id": 99, "canonical_name": "tomato", "unit": "kg", "category": "produce"}
        ],
        reply_body="we can do tomatoes at $2.50/kg, net 30, 2-day lead",
    )
    assert out.parse_confidence == "high"
    assert out.line_items[0].unit_price == 2.5
    # The canonical list must be present in the user message we sent the LLM.
    user_msg = captured["messages"][-1]["content"]
    assert "tomato" in user_msg
    assert "99" in user_msg
