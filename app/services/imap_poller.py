"""IMAP poller — Gmail inbox → quotes pipeline.

Runs as a FastAPI lifespan asyncio task. Every IMAP_POLL_INTERVAL_SECONDS:
  1. Fetch UNSEEN messages whose subject contains 'RFP-D' (sync imaplib via to_thread)
  2. For each: skip if Message-ID is already in processed_messages
  3. Resolve (rfp_id, distributor_id) via subject tag, fallback In-Reply-To
  4. Parse with OpenAI, persist with COALESCE-merge, decide status
  5. If status='awaiting_followup', compose+send LLM follow-up and log
  6. Mark Message-ID processed and the email as Seen
"""

from __future__ import annotations

import asyncio
import email as email_lib
import imaplib
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

from app import db
from app.config import get_settings
from app.services.email_sender import EmailSendError, send_rfp_email
from app.services.followup_composer import (
    FollowupComposeError,
    compose_followup_body,
    followup_subject,
)
from app.services.quote_parser import QuoteParseError, parse_reply_email
from app.services.reply_router import SUBJECT_TAG_RE
from app.services.quote_persistence import persist_parsed_quote
from app.services.reply_router import resolve_reply


logger = logging.getLogger(__name__)


@dataclass
class FetchedMessage:
    uid: bytes
    message_id: str | None
    subject: str | None
    in_reply_to: str | None
    date: datetime | None
    body_text: str
    raw_from: str | None


# ----- background task lifecycle -----


_poller_task: asyncio.Task | None = None


def start_background_task(loop: asyncio.AbstractEventLoop | None = None) -> asyncio.Task:
    global _poller_task
    if _poller_task is not None and not _poller_task.done():
        return _poller_task
    _poller_task = asyncio.create_task(_poll_loop(), name="imap-poller")
    return _poller_task


async def stop_background_task() -> None:
    global _poller_task
    if _poller_task is None:
        return
    _poller_task.cancel()
    try:
        await _poller_task
    except (asyncio.CancelledError, Exception):
        pass
    _poller_task = None


async def _poll_loop() -> None:
    settings = get_settings()
    interval = max(int(settings.imap_poll_interval_seconds), 5)
    if not settings.imap_user or not settings.imap_password:
        logger.warning("IMAP not configured — poller idle")
        # Stay alive but no-op so lifespan/shutdown still wires through.
        while True:
            await asyncio.sleep(interval)

    logger.info("IMAP poller started; interval=%ds", interval)
    while True:
        try:
            await run_one_cycle()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("IMAP poll cycle failed")
        await asyncio.sleep(interval)


# ----- one cycle -----


async def run_one_cycle() -> dict:
    """Process all unread RFP replies. Returns a small summary dict, useful
    for the manual /poll-now endpoint."""
    messages = await asyncio.to_thread(_fetch_unread_messages_sync)
    processed = 0
    skipped = 0
    for msg in messages:
        try:
            handled = await _process_one_message(msg)
            if handled:
                processed += 1
            else:
                skipped += 1
        except Exception:  # noqa: BLE001 — never let one bad email kill the cycle
            logger.exception("error processing message_id=%s", msg.message_id)
            skipped += 1
        finally:
            # Always mark as seen so we don't keep re-fetching the same message.
            await asyncio.to_thread(_mark_seen_sync, msg.uid)
    return {"fetched": len(messages), "processed": processed, "skipped": skipped}


async def _process_one_message(msg: FetchedMessage) -> bool:
    if not msg.message_id:
        logger.info("skipping message with no Message-ID")
        return False

    if await asyncio.to_thread(db.is_message_processed, msg.message_id):
        logger.info("already processed message_id=%s", msg.message_id)
        return False

    routing = resolve_reply(
        subject=msg.subject,
        in_reply_to=msg.in_reply_to,
        received_at=msg.date,
    )
    if routing is None:
        logger.info(
            "could not route reply subject=%r in_reply_to=%s",
            msg.subject,
            msg.in_reply_to,
        )
        # Still mark processed so we don't retry forever.
        await asyncio.to_thread(
            db.mark_message_processed, msg.message_id, datetime.now(timezone.utc)
        )
        return False

    # Lazy-expire: if the RFP's deadline has passed, flip it to 'expired' and
    # drop this reply (no quote, no follow-up). Late replies are out of scope.
    status = await asyncio.to_thread(db.check_and_expire_rfp, routing.rfp_id)
    if status == "expired":
        logger.info(
            "dropping reply for expired rfp_id=%d distributor_id=%d",
            routing.rfp_id,
            routing.distributor_id,
        )
        await asyncio.to_thread(
            db.mark_message_processed, msg.message_id, datetime.now(timezone.utc)
        )
        return False

    rfp_ctx = await asyncio.to_thread(db.get_rfp_with_line_items, routing.rfp_id)
    if rfp_ctx is None:
        logger.warning("rfp_id=%d disappeared between routing and read", routing.rfp_id)
        return False

    try:
        parsed = await asyncio.to_thread(
            parse_reply_email,
            rfp_body=rfp_ctx["body"],
            rfp_line_items=rfp_ctx["line_items"],
            reply_body=msg.body_text,
        )
    except QuoteParseError as e:
        logger.warning("parse failed for message_id=%s: %s", msg.message_id, e)
        await asyncio.to_thread(
            db.mark_message_processed, msg.message_id, datetime.now(timezone.utc)
        )
        return False

    received_at = msg.date or datetime.now(timezone.utc)
    quote_id, outcome = await asyncio.to_thread(
        persist_parsed_quote,
        rfp_id=routing.rfp_id,
        distributor_id=routing.distributor_id,
        received_at=received_at,
        parsed=parsed,
    )

    if outcome.status == "awaiting_followup":
        await _maybe_send_followup(
            rfp_id=routing.rfp_id,
            distributor_id=routing.distributor_id,
            quote_id=quote_id,
            outcome=outcome,
            rfp_subject=rfp_ctx["subject"],
        )

    await asyncio.to_thread(
        db.mark_message_processed, msg.message_id, datetime.now(timezone.utc)
    )
    return True


async def _maybe_send_followup(
    *,
    rfp_id: int,
    distributor_id: int,
    quote_id: int,
    outcome,
    rfp_subject: str,
) -> None:
    settings = get_settings()
    distributor = await asyncio.to_thread(db.get_distributor, distributor_id)
    if distributor is None:
        return

    try:
        body = await asyncio.to_thread(
            compose_followup_body,
            distributor_name=distributor["name"],
            restaurant_name=settings.restaurant_name,
            restaurant_email=settings.restaurant_email,
            outcome=outcome,
        )
    except FollowupComposeError as e:
        logger.warning("followup compose failed for quote_id=%d: %s", quote_id, e)
        return

    subject = followup_subject(rfp_subject)
    recipient = settings.distributor_mailbox_address or settings.smtp_fallback_address
    try:
        await send_rfp_email(to_email=recipient, subject=subject, body=body)
    except EmailSendError as e:
        logger.warning("followup send failed for quote_id=%d: %s", quote_id, e)
        return

    fields_requested: list[str] = list(outcome.missing_quote_fields)
    for fields in outcome.missing_line_item_fields.values():
        fields_requested.extend(fields)
    fields_requested = sorted(set(fields_requested))

    new_count = await asyncio.to_thread(db.increment_followup_count, quote_id)
    await asyncio.to_thread(
        db.insert_followup,
        rfp_id=rfp_id,
        followup_number=new_count,
        sent_at=datetime.now(timezone.utc),
        reason="missing_fields",
        fields_requested=fields_requested,
    )
    logger.info(
        "followup #%d sent for quote_id=%d fields=%s",
        new_count,
        quote_id,
        fields_requested,
    )


# ----- sync IMAP helpers (called via asyncio.to_thread) -----


def _connect() -> imaplib.IMAP4_SSL:
    settings = get_settings()
    conn = imaplib.IMAP4_SSL(settings.imap_host, settings.imap_port)
    conn.login(settings.imap_user, settings.imap_password)
    return conn


def _fetch_unread_messages_sync() -> list[FetchedMessage]:
    settings = get_settings()
    if not settings.imap_user or not settings.imap_password:
        return []
    out: list[FetchedMessage] = []
    conn = None
    try:
        conn = _connect()
        conn.select("INBOX")
        # Gmail's IMAP-side SUBJECT/X-GM-RAW search has been unreliable for us:
        # both standard `SUBJECT "RFP-D"` and quoted X-GM-RAW returned 0 even
        # when the matching mail was visibly in INBOX. Suspected Gmail
        # search-index lag for some incoming routes. So: server-side filter to
        # recent mail via SINCE, fetch headers, regex-match the [RFP-D{id}] tag
        # in Python, then pull the full body only for hits. Idempotency is
        # already covered by pathway.processed_messages.
        since = (datetime.now(timezone.utc) - timedelta(days=30)).strftime("%d-%b-%Y")
        typ, data = conn.search(None, "SINCE", since)
        if typ != "OK" or not data or not data[0]:
            return []
        uids = data[0].split()
        for uid in uids:
            typ, hdr = conn.fetch(uid, "(BODY.PEEK[HEADER])")
            if typ != "OK" or not hdr or hdr[0] is None:
                continue
            try:
                header_bytes = hdr[0][1]
            except (TypeError, IndexError):
                continue
            try:
                hdr_msg = email_lib.message_from_bytes(header_bytes)
            except Exception:  # noqa: BLE001
                continue
            subject = hdr_msg.get("Subject") or ""
            if not SUBJECT_TAG_RE.search(subject):
                continue
            # Subject matched — fetch the full message now.
            typ, full = conn.fetch(uid, "(BODY.PEEK[])")
            if typ != "OK" or not full or full[0] is None:
                continue
            try:
                rfc822 = full[0][1]
            except (TypeError, IndexError):
                continue
            msg = _parse_rfc822(uid, rfc822)
            if msg is not None:
                out.append(msg)
    finally:
        if conn is not None:
            try:
                conn.logout()
            except Exception:  # noqa: BLE001
                pass
    return out


def _mark_seen_sync(uid: bytes) -> None:
    settings = get_settings()
    if not settings.imap_user or not settings.imap_password:
        return
    conn = None
    try:
        conn = _connect()
        conn.select("INBOX")
        conn.store(uid, "+FLAGS", "\\Seen")
    except Exception:  # noqa: BLE001 — non-fatal
        logger.exception("failed to mark seen uid=%s", uid)
    finally:
        if conn is not None:
            try:
                conn.logout()
            except Exception:  # noqa: BLE001
                pass


def _parse_rfc822(uid: bytes, raw: bytes) -> FetchedMessage | None:
    try:
        m = email_lib.message_from_bytes(raw)
    except Exception:  # noqa: BLE001
        logger.exception("failed to parse RFC822")
        return None

    body_text = _extract_text_body(m)
    date = None
    date_header = m.get("Date")
    if date_header:
        try:
            parsed = parsedate_to_datetime(date_header)
            date = parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            date = None

    return FetchedMessage(
        uid=uid,
        message_id=_normalize_msgid(m.get("Message-ID")),
        subject=m.get("Subject"),
        in_reply_to=_normalize_msgid(m.get("In-Reply-To")),
        date=date,
        body_text=body_text,
        raw_from=m.get("From"),
    )


def _extract_text_body(m) -> str:
    """Prefer text/plain. Fall back to text/html stripped of tags."""
    text_parts: list[str] = []
    html_parts: list[str] = []
    for part in m.walk():
        ctype = part.get_content_type()
        disposition = (part.get("Content-Disposition") or "").lower()
        if "attachment" in disposition:
            continue
        if ctype == "text/plain":
            payload = part.get_payload(decode=True) or b""
            charset = part.get_content_charset() or "utf-8"
            try:
                text_parts.append(payload.decode(charset, errors="replace"))
            except (LookupError, UnicodeDecodeError):
                text_parts.append(payload.decode("utf-8", errors="replace"))
        elif ctype == "text/html" and not text_parts:
            payload = part.get_payload(decode=True) or b""
            charset = part.get_content_charset() or "utf-8"
            try:
                html_parts.append(payload.decode(charset, errors="replace"))
            except (LookupError, UnicodeDecodeError):
                html_parts.append(payload.decode("utf-8", errors="replace"))
    if text_parts:
        return "\n".join(text_parts)
    if html_parts:
        return _strip_html(html_parts[0])
    return ""


def _strip_html(html: str) -> str:
    import re

    no_tags = re.sub(r"<[^>]+>", " ", html)
    return re.sub(r"\s+", " ", no_tags).strip()


def _normalize_msgid(raw: str | None) -> str | None:
    if not raw:
        return None
    s = raw.strip().strip("<>").strip()
    return s or None
