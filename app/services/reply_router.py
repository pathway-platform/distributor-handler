"""Resolve a fetched email to its originating (rfp_id, distributor_id).

Primary key:  the [RFP-D{distributor_id}] subject tag we stamped on send.
Fallback:     In-Reply-To header matched against rfp_requests.message_id.

Returns None when neither path resolves — caller logs and skips. We do NOT
insert orphan quote rows.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from app import db


logger = logging.getLogger(__name__)


SUBJECT_TAG_RE = re.compile(r"\[RFP-D(\d+)\]")


@dataclass
class RoutingResult:
    rfp_id: int
    distributor_id: int
    method: str  # 'subject' | 'in_reply_to'


def resolve_reply(
    *,
    subject: str | None,
    in_reply_to: str | None,
    received_at=None,
) -> RoutingResult | None:
    distributor_id = _extract_distributor_id_from_subject(subject)
    if distributor_id is not None:
        rfp = db.find_recent_rfp_for_distributor(distributor_id, before_ts=received_at)
        if rfp is not None:
            return RoutingResult(
                rfp_id=int(rfp["rfp_id"]),
                distributor_id=int(rfp["distributor_id"]),
                method="subject",
            )
        logger.info(
            "subject tag matched distributor_id=%d but no sent RFP found",
            distributor_id,
        )

    if in_reply_to:
        rfp = db.find_rfp_by_message_id(_normalize_msgid(in_reply_to))
        if rfp is not None:
            return RoutingResult(
                rfp_id=int(rfp["id"]),
                distributor_id=int(rfp["distributor_id"]),
                method="in_reply_to",
            )

    return None


def _extract_distributor_id_from_subject(subject: str | None) -> int | None:
    if not subject:
        return None
    m = SUBJECT_TAG_RE.search(subject)
    if not m:
        return None
    try:
        return int(m.group(1))
    except (TypeError, ValueError):
        return None


def _normalize_msgid(raw: str) -> str:
    """In-Reply-To headers may include surrounding angle brackets and whitespace."""
    return raw.strip().strip("<>").strip()
