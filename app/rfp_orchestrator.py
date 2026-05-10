"""RFP send pipeline.

Load distributor + match context → compute purchase quantities → build matched
+ upsell line items per distributor → compute deadline → resolve recipient
(falling back if email is null) → compose subject/body → send via SMTP
(concurrency capped) → persist rfp_requests + rfp_line_items rows.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from app import db
from app.config import (
    PROCUREMENT_WINDOWS_DEFAULT,
    RFP_DEADLINE_HOURS_DEFAULT,
    RFP_SEND_CONCURRENCY,
    WASTE_BUFFER_DEFAULT,
    get_settings,
)
from app.models import (
    RFPLineItemOut,
    RFPRecord,
    SendRFPsRequest,
    SendRFPsResponse,
)
from app.services.deadline import compute_deadline
from app.services.email_composer import render_rfp_email
from app.services.email_sender import EmailSendError, send_rfp_email
from app.services.line_item_builder import (
    build_line_items,
    group_ingredients_by_category,
)
from app.services.procurement import compute_purchase_plan


logger = logging.getLogger(__name__)


async def run(req: SendRFPsRequest) -> SendRFPsResponse:
    settings = get_settings()
    tz = ZoneInfo(settings.restaurant_timezone)

    procurement_windows = {**PROCUREMENT_WINDOWS_DEFAULT, **(req.procurement_window_days or {})}
    deadline_hours = {**RFP_DEADLINE_HOURS_DEFAULT, **(req.deadline_hours or {})}
    waste_buffer = req.waste_buffer if req.waste_buffer is not None else WASTE_BUFFER_DEFAULT

    distributors, ingredients = await asyncio.gather(
        asyncio.to_thread(db.fetch_distributors_with_matches),
        asyncio.to_thread(db.fetch_all_ingredients),
    )
    if not distributors:
        return SendRFPsResponse(rfps_sent=0, rfps_failed=0, rfp_records=[])

    purchase_plan = compute_purchase_plan(
        ingredients=ingredients,
        procurement_windows=procurement_windows,
        waste_buffer=waste_buffer,
    )
    ingredients_by_category = group_ingredients_by_category(ingredients)

    now_utc = datetime.now(timezone.utc)
    sem = asyncio.Semaphore(RFP_SEND_CONCURRENCY)

    tasks = [
        _process_one(
            distributor=d,
            purchase_plan=purchase_plan,
            ingredients_by_category=ingredients_by_category,
            deadline_hours=deadline_hours,
            procurement_windows=procurement_windows,
            now_utc=now_utc,
            tz=tz,
            dry_run=req.dry_run,
            sem=sem,
            settings=settings,
        )
        for d in distributors
    ]
    records = [r for r in await asyncio.gather(*tasks) if r is not None]

    sent = sum(1 for r in records if r.status == "sent")
    failed = sum(1 for r in records if r.status == "failed")
    logger.info("rfps_sent=%d rfps_failed=%d total=%d", sent, failed, len(records))

    return SendRFPsResponse(rfps_sent=sent, rfps_failed=failed, rfp_records=records)


async def _process_one(
    *,
    distributor: dict[str, Any],
    purchase_plan: dict[int, dict[str, Any]],
    ingredients_by_category: dict[str, list[dict[str, Any]]],
    deadline_hours: dict[str, int],
    procurement_windows: dict[str, int],
    now_utc: datetime,
    tz: ZoneInfo,
    dry_run: bool,
    sem: asyncio.Semaphore,
    settings,
) -> RFPRecord | None:
    matched_ids = [int(m["ingredient_id"]) for m in distributor.get("matches") or []]

    line_items = build_line_items(
        matched_ingredient_ids=matched_ids,
        purchase_plan=purchase_plan,
        ingredients_by_category=ingredients_by_category,
    )
    if not line_items:
        logger.info(
            "distributor=%s id=%s skipped: no resolvable ingredients",
            distributor.get("name"),
            distributor.get("id"),
        )
        return None

    line_categories = {li["category"] for li in line_items}
    deadline_at = compute_deadline(
        now_utc=now_utc,
        line_item_categories=line_categories,
        deadline_hours_by_category=deadline_hours,
        tz=tz,
    )

    # Demo override: every RFP — regardless of whether the distributor has an
    # email on file — is routed to DISTRIBUTOR_MAILBOX_ADDRESS so all traffic
    # lands in one operator-owned mailbox. In production this would be
    # `distributor.email or DISTRIBUTOR_MAILBOX_ADDRESS`. The
    # used_fallback_email flag still tells operators whether the underlying
    # distributor row had no email on file (an audit signal).
    raw_email = (distributor.get("email") or "").strip()
    used_fallback = not bool(raw_email)
    recipient = settings.distributor_mailbox_address or settings.smtp_fallback_address

    subject, body = render_rfp_email(
        distributor_id=int(distributor["id"]),
        distributor_name=distributor["name"],
        restaurant_name=settings.restaurant_name,
        restaurant_email=settings.restaurant_email,
        line_items=line_items,
        deadline_utc=deadline_at,
        now_utc=now_utc,
        tz=tz,
        procurement_windows=procurement_windows,
    )

    matched_count = sum(1 for li in line_items if not li["is_upsell"])
    upsell_count = len(line_items) - matched_count
    logger.info(
        "distributor=%s id=%s line_items matched=%d upsell=%d deadline=%s",
        distributor.get("name"),
        distributor.get("id"),
        matched_count,
        upsell_count,
        deadline_at.isoformat(),
    )

    message_id: str | None = None
    if dry_run:
        status = "dry_run"
    else:
        async with sem:
            try:
                message_id = await send_rfp_email(
                    to_email=recipient, subject=subject, body=body
                )
                status = "sent"
            except EmailSendError as e:
                logger.warning(
                    "send failed for distributor=%s id=%s: %s",
                    distributor.get("name"),
                    distributor.get("id"),
                    e,
                )
                status = "failed"

    sent_at = datetime.now(timezone.utc)

    rfp_id = await asyncio.to_thread(
        db.insert_rfp_with_line_items,
        distributor_id=int(distributor["id"]),
        recipient_email=recipient,
        used_fallback_email=used_fallback,
        sent_at=sent_at,
        deadline_at=deadline_at,
        status=status,
        subject=subject,
        body=body,
        line_items=line_items,
        message_id=message_id,
    )

    return RFPRecord(
        rfp_id=rfp_id,
        distributor_id=int(distributor["id"]),
        distributor_name=distributor["name"],
        recipient_email=recipient,
        used_fallback_email=used_fallback,
        ingredients_requested=[
            RFPLineItemOut(
                name=li["name"],
                quantity=li["quantity"],
                unit=li["unit"],
                window_days=li["window_days"],
                is_upsell=li["is_upsell"],
            )
            for li in line_items
        ],
        deadline_at=deadline_at,
        sent_at=sent_at,
        status=status,
    )
