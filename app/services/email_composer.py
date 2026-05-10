"""RFP email body / subject rendering.

Groups line items by procurement window class (perishable / dry_good / frozen),
visually flags upsell items as "additional inquiry" so the distributor can
ignore them without feeling pressured.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from app.config import CATEGORY_TO_WINDOW_CLASS
from app.services.deadline import (
    render_deadline_full,
    render_deadline_relative,
    render_deadline_short,
)


_WINDOW_LABEL = {
    "perishable": "Perishable items",
    "dry_good": "Dry goods",
    "frozen": "Frozen items",
}


def render_rfp_email(
    *,
    distributor_id: int,
    distributor_name: str,
    restaurant_name: str,
    restaurant_email: str,
    line_items: list[dict[str, Any]],
    deadline_utc: datetime,
    now_utc: datetime,
    tz: ZoneInfo,
    procurement_windows: dict[str, int],
) -> tuple[str, str]:
    deadline_short = render_deadline_short(deadline_utc, tz)
    deadline_full = render_deadline_full(deadline_utc, tz)
    deadline_relative = render_deadline_relative(deadline_utc, now_utc, tz)

    # The [RFP-D{id}] tag is the primary routing key for the future IMAP-based
    # reply poller — keep the brackets and the D prefix exact, they're parsed
    # downstream.
    subject = (
        f"[RFP-D{distributor_id}] Price Quote Request from {restaurant_name} "
        f"({deadline_short})"
    )

    sections = _group_by_window(line_items, procurement_windows)
    body_parts: list[str] = []
    body_parts.append(f"Hello {distributor_name},\n")
    body_parts.append(
        "We are requesting price quotes for the following ingredients to support "
        "our restaurant's upcoming procurement cycle.\n"
    )

    for window_class in ("perishable", "dry_good", "frozen"):
        items = sections.get(window_class)
        if not items:
            continue
        days = procurement_windows.get(window_class)
        days_label = _window_days_label(days)
        label = _WINDOW_LABEL[window_class]
        body_parts.append(f"{label} ({days_label}):")

        matched = [li for li in items if not li["is_upsell"]]
        upsell = [li for li in items if li["is_upsell"]]

        for li in matched:
            body_parts.append(_format_line(li))
        if upsell:
            body_parts.append(
                "  [Items below are bonus inquiries — please quote only if you carry them:]"
            )
            for li in upsell:
                body_parts.append(_format_line(li, suffix=" (additional inquiry)"))
        body_parts.append("")  # blank line between windows

    body_parts.append("Please include in your response:")
    body_parts.append("  - Per-unit price for each item")
    body_parts.append("  - Minimum order quantities, if any")
    body_parts.append("  - Delivery lead time")
    body_parts.append("  - Payment terms")
    body_parts.append('  - Mark any items you cannot fulfill as "N/A"')
    body_parts.append("")
    body_parts.append(f"Quote deadline: {deadline_full} ({deadline_relative})")
    body_parts.append(f"Reply to: {restaurant_email}")
    body_parts.append("")
    body_parts.append("Thank you,")
    body_parts.append(restaurant_name)

    return subject, "\n".join(body_parts)


def _format_line(li: dict[str, Any], suffix: str = "") -> str:
    qty = _format_quantity(li["quantity"])
    return f"  • {qty} {li['unit']} — {li['name']}{suffix}"


def _format_quantity(q: float) -> str:
    if q == int(q):
        return str(int(q))
    return f"{q:.2f}".rstrip("0").rstrip(".")


def _window_days_label(days: int | None) -> str:
    if days is None:
        return "supply"
    if days == 7:
        return "1-week supply"
    if days == 14:
        return "2-week supply"
    if days == 30:
        return "1-month supply"
    return f"{days}-day supply"


def _group_by_window(
    line_items: list[dict[str, Any]],
    procurement_windows: dict[str, int],
) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for li in line_items:
        wc = CATEGORY_TO_WINDOW_CLASS.get(li["category"], "perishable")
        grouped.setdefault(wc, []).append(li)
    return grouped
