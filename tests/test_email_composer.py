from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from app.services.email_composer import render_rfp_email


NY = ZoneInfo("America/New_York")


def _matched(name, qty, unit, category):
    return {
        "ingredient_id": 1,
        "name": name,
        "quantity": qty,
        "unit": unit,
        "window_days": 7 if category in ("produce", "meat", "seafood", "dairy") else 30,
        "is_upsell": False,
        "category": category,
    }


def _upsell(name, qty, unit, category):
    li = _matched(name, qty, unit, category)
    li["is_upsell"] = True
    return li


def test_subject_contains_restaurant_and_short_deadline():
    deadline = datetime(2026, 5, 15, 21, 0, tzinfo=timezone.utc)  # 5 PM EDT
    now = datetime(2026, 5, 10, 14, 0, tzinfo=timezone.utc)
    subject, _ = render_rfp_email(
        distributor_id=42,
        distributor_name="Acme",
        restaurant_name="Mario's Pizzeria",
        restaurant_email="m@x.com",
        line_items=[_matched("tomato", 45, "kg", "produce")],
        deadline_utc=deadline,
        now_utc=now,
        tz=NY,
        procurement_windows={"perishable": 7, "dry_good": 30, "frozen": 14},
    )
    assert "Mario's Pizzeria" in subject
    assert subject.startswith("[RFP-D42] ")
    assert "May 15" in subject


def test_subject_tag_uses_distributor_id_exactly():
    deadline = datetime(2026, 5, 15, 21, 0, tzinfo=timezone.utc)
    now = datetime(2026, 5, 10, 14, 0, tzinfo=timezone.utc)
    subject, _ = render_rfp_email(
        distributor_id=7,
        distributor_name="Acme",
        restaurant_name="Mario's",
        restaurant_email="m@x.com",
        line_items=[_matched("tomato", 45, "kg", "produce")],
        deadline_utc=deadline,
        now_utc=now,
        tz=NY,
        procurement_windows={"perishable": 7, "dry_good": 30, "frozen": 14},
    )
    # Brackets + 'D' prefix matter — downstream parser keys on this exact format.
    assert subject.startswith("[RFP-D7] Price Quote Request from")


def test_body_groups_perishable_and_dry_separately():
    deadline = datetime(2026, 5, 15, 21, 0, tzinfo=timezone.utc)
    now = datetime(2026, 5, 10, 14, 0, tzinfo=timezone.utc)
    line_items = [
        _matched("tomato", 45, "kg", "produce"),
        _matched("flour", 70, "kg", "dry_goods"),
    ]
    _, body = render_rfp_email(
        distributor_id=42,
        distributor_name="Acme",
        restaurant_name="Mario's",
        restaurant_email="m@x.com",
        line_items=line_items,
        deadline_utc=deadline,
        now_utc=now,
        tz=NY,
        procurement_windows={"perishable": 7, "dry_good": 30, "frozen": 14},
    )
    assert "Perishable items (1-week supply)" in body
    assert "Dry goods (1-month supply)" in body
    # Perishable section appears before dry goods.
    assert body.index("Perishable items") < body.index("Dry goods")


def test_body_marks_upsell_with_additional_inquiry():
    deadline = datetime(2026, 5, 15, 21, 0, tzinfo=timezone.utc)
    now = datetime(2026, 5, 10, 14, 0, tzinfo=timezone.utc)
    line_items = [
        _matched("tomato", 45, "kg", "produce"),
        _upsell("truffle oil", 1, "l", "produce"),
    ]
    _, body = render_rfp_email(
        distributor_id=42,
        distributor_name="Acme",
        restaurant_name="Mario's",
        restaurant_email="m@x.com",
        line_items=line_items,
        deadline_utc=deadline,
        now_utc=now,
        tz=NY,
        procurement_windows={"perishable": 7, "dry_good": 30, "frozen": 14},
    )
    assert "(additional inquiry)" in body
    assert "bonus inquiries" in body
    # Upsell line appears after the matched line within the same section.
    assert body.index("tomato") < body.index("truffle oil")


def test_body_includes_deadline_and_reply_to():
    deadline = datetime(2026, 5, 15, 21, 0, tzinfo=timezone.utc)
    now = datetime(2026, 5, 10, 14, 0, tzinfo=timezone.utc)
    _, body = render_rfp_email(
        distributor_id=42,
        distributor_name="Acme",
        restaurant_name="Mario's",
        restaurant_email="mario@example.com",
        line_items=[_matched("tomato", 45, "kg", "produce")],
        deadline_utc=deadline,
        now_utc=now,
        tz=NY,
        procurement_windows={"perishable": 7, "dry_good": 30, "frozen": 14},
    )
    assert "Quote deadline:" in body
    assert "Reply to: mario@example.com" in body
    assert "May 15, 2026" in body
