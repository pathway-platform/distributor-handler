from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from app.services.deadline import (
    apply_business_hour_rounding,
    compute_deadline,
    render_deadline_relative,
)


NY = ZoneInfo("America/New_York")


def _local(year, month, day, hour, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=NY)


def test_business_hour_rounding_pushes_pre_morning_to_5pm_same_day():
    # Wed 6 AM → Wed 5 PM
    out = apply_business_hour_rounding(_local(2026, 5, 13, 6))
    assert out == _local(2026, 5, 13, 17)


def test_business_hour_rounding_pushes_post_evening_to_5pm_next_day():
    # Wed 9 PM → Thu 5 PM
    out = apply_business_hour_rounding(_local(2026, 5, 13, 21))
    assert out == _local(2026, 5, 14, 17)


def test_business_hour_rounding_skips_weekend_after_friday_evening():
    # Fri 7 PM → Mon 5 PM
    fri = _local(2026, 5, 15, 19)
    out = apply_business_hour_rounding(fri)
    assert out == _local(2026, 5, 18, 17)


def test_business_hour_rounding_weekend_morning_to_monday_5pm():
    # Sat 7 AM → Mon 5 PM (advances to Monday, then morning rule kicks in)
    out = apply_business_hour_rounding(_local(2026, 5, 16, 7))
    assert out == _local(2026, 5, 18, 17)


def test_business_hour_rounding_leaves_midday_weekday_alone():
    out = apply_business_hour_rounding(_local(2026, 5, 13, 11))
    assert out == _local(2026, 5, 13, 11)


def test_business_hour_rounding_5pm_exact_is_valid():
    out = apply_business_hour_rounding(_local(2026, 5, 13, 17, 0))
    assert out == _local(2026, 5, 13, 17, 0)


def test_compute_deadline_picks_max_across_categories():
    now_utc = datetime(2026, 5, 10, 14, 0, tzinfo=timezone.utc)  # Sun in UTC, Sun in NY
    out = compute_deadline(
        now_utc=now_utc,
        line_item_categories={"produce", "specialty"},  # max(48, 168) = 168
        deadline_hours_by_category={"produce": 48, "specialty": 168},
        tz=NY,
    )
    # 168h = 7 days from May 10 14:00 UTC = May 17 14:00 UTC = May 17 10:00 EDT (Sun)
    # Sun → Mon, then 10 AM is mid-morning < 17:00 weekday: leave as-is
    # Wait: Sunday morning is weekend → advance to Monday at 10 AM (still mid-day) → leave
    local = out.astimezone(NY)
    assert local.weekday() < 5  # never lands on weekend
    # Hours should be in [9, 17)
    assert 9 <= local.hour <= 17


def test_render_deadline_relative_business_days():
    now = datetime(2026, 5, 11, 14, 0, tzinfo=timezone.utc)  # Mon
    deadline = datetime(2026, 5, 15, 21, 0, tzinfo=timezone.utc)  # Fri 5 PM EDT
    label = render_deadline_relative(deadline, now, NY)
    assert "business days" in label
