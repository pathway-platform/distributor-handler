"""Per-distributor RFP deadline calculation.

deadline_at = now_utc + max(deadline_hours[cat] for cat in line-item categories),
then snap forward into a M–F 09:00–17:00 local-time window:
  - If after 5 PM local: push to 5 PM next business day
  - If before 9 AM local: push to 5 PM same business day
  - If on Sat/Sun: advance to Monday before applying the above rules
Mid-day weekday deadlines are left as-is.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo


def compute_deadline(
    *,
    now_utc: datetime,
    line_item_categories: set[str],
    deadline_hours_by_category: dict[str, int],
    tz: ZoneInfo,
) -> datetime:
    """Return a TZ-aware UTC datetime."""
    if not line_item_categories:
        raise ValueError("line_item_categories must not be empty")
    hours = max(deadline_hours_by_category[c] for c in line_item_categories)
    raw = now_utc + timedelta(hours=hours)
    local = raw.astimezone(tz)
    rounded = apply_business_hour_rounding(local)
    return rounded.astimezone(timezone.utc)


def apply_business_hour_rounding(dt_local: datetime) -> datetime:
    """Walk dt_local forward to a M–F 09:00–17:00 slot per the rules above."""
    while dt_local.weekday() >= 5:  # Sat=5, Sun=6
        dt_local = dt_local + timedelta(days=1)

    if dt_local.hour < 9:
        return dt_local.replace(hour=17, minute=0, second=0, microsecond=0)

    after_five = dt_local.hour > 17 or (
        dt_local.hour == 17 and (dt_local.minute > 0 or dt_local.second > 0 or dt_local.microsecond > 0)
    )
    if after_five:
        next_day = dt_local + timedelta(days=1)
        while next_day.weekday() >= 5:
            next_day += timedelta(days=1)
        return next_day.replace(hour=17, minute=0, second=0, microsecond=0)

    return dt_local


def render_deadline_short(deadline_utc: datetime, tz: ZoneInfo) -> str:
    local = deadline_utc.astimezone(tz)
    return local.strftime("%B %-d, %-I %p").replace(" 0", " ")  # safety on platforms without %-d


def render_deadline_full(deadline_utc: datetime, tz: ZoneInfo) -> str:
    local = deadline_utc.astimezone(tz)
    return local.strftime("%A, %B %-d, %Y at %-I:%M %p %Z")


def render_deadline_relative(deadline_utc: datetime, now_utc: datetime, tz: ZoneInfo) -> str:
    """Business-day count between now and deadline (in tz)."""
    today = now_utc.astimezone(tz).date()
    target = deadline_utc.astimezone(tz).date()
    if target < today:
        return "now"
    business_days = 0
    cursor = today
    while cursor < target:
        cursor += timedelta(days=1)
        if cursor.weekday() < 5:
            business_days += 1
    if business_days == 0:
        return "today"
    if business_days == 1:
        return "in 1 business day"
    return f"in {business_days} business days"
