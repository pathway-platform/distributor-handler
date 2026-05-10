from app.services.quote_validator import validate_quote


def _li(name, **fields):
    base = {
        "ingredient_name_as_quoted": name,
        "unit_price": None,
        "price_unit": None,
        "lead_time_days": None,
    }
    base.update(fields)
    return base


def _q(**fields):
    base = {"payment_terms": None, "followup_count": 0}
    base.update(fields)
    return base


def test_complete_when_every_required_field_present():
    quote = _q(payment_terms="Net 30")
    line_items = [_li("tomato", unit_price=2.5, price_unit="kg", lead_time_days=2)]
    out = validate_quote(quote=quote, line_items=line_items, max_followups=2)
    assert out.status == "complete"
    assert out.missing_quote_fields == []
    assert out.missing_line_item_fields == {}


def test_awaiting_followup_when_missing_and_under_max():
    quote = _q(payment_terms=None, followup_count=0)
    line_items = [_li("tomato", unit_price=2.5, price_unit="kg")]  # no lead_time
    out = validate_quote(quote=quote, line_items=line_items, max_followups=2)
    assert out.status == "awaiting_followup"
    assert "payment_terms" in out.missing_quote_fields
    assert "tomato" in out.missing_line_item_fields
    assert "lead_time_days" in out.missing_line_item_fields["tomato"]


def test_manual_review_when_missing_and_at_max_followups():
    quote = _q(payment_terms=None, followup_count=2)
    line_items = [_li("tomato", unit_price=2.5, price_unit="kg")]
    out = validate_quote(quote=quote, line_items=line_items, max_followups=2)
    assert out.status == "manual_review"


def test_lead_time_zero_is_valid():
    """Same-day delivery is a real value — must not be treated as missing."""
    quote = _q(payment_terms="COD")
    line_items = [_li("tomato", unit_price=2.5, price_unit="kg", lead_time_days=0)]
    out = validate_quote(quote=quote, line_items=line_items, max_followups=2)
    assert out.status == "complete"


def test_per_line_item_independence():
    quote = _q(payment_terms="Net 30")
    line_items = [
        _li("tomato", unit_price=2.5, price_unit="kg", lead_time_days=2),
        _li("basil", unit_price=8.0),  # missing price_unit + lead_time
    ]
    out = validate_quote(quote=quote, line_items=line_items, max_followups=2)
    assert out.status == "awaiting_followup"
    assert "tomato" not in out.missing_line_item_fields
    assert set(out.missing_line_item_fields["basil"]) == {"price_unit", "lead_time_days"}
