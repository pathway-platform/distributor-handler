"""Postgres access layer (psycopg v3, sync).

Tables (`ingredients`, `distributors`, `distributor_ingredient`) are
assumed to already exist — we don't create them. The schema is documented in
the spec; the JSON-array columns (`categories`, `verified_categories`) are
serialized as JSON strings on write, which works whether the target column is
TEXT or JSONB.

These functions are sync. The async orchestrator dispatches them via
`asyncio.to_thread` so they don't block the event loop.
"""

from __future__ import annotations

import json
import re
from contextlib import contextmanager
from typing import Iterable

import psycopg
from psycopg.rows import dict_row

from app.config import get_settings


@contextmanager
def connect():
    settings = get_settings()
    conn = psycopg.connect(settings.db_path, row_factory=dict_row)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def normalize_business_key(name: str, address: str | None) -> str:
    """Lowercase + strip punctuation/whitespace. Used to dedupe distributors
    that lack a place_id."""
    parts = " ".join(filter(None, [name or "", address or ""]))
    return re.sub(r"[^a-z0-9]+", "", parts.lower())


def fetch_non_utility_ingredients() -> dict[str, list[tuple[int, str]]]:
    """Return {category: [(id, canonical_name), ...]} for all non-utility ingredients."""
    by_cat: dict[str, list[tuple[int, str]]] = {}
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, canonical_name, category FROM pathway.ingredients WHERE category <> %s",
                ("utility",),
            )
            rows = cur.fetchall()
    for row in rows:
        by_cat.setdefault(row["category"], []).append((row["id"], row["canonical_name"]))
    return by_cat


def upsert_distributor(d: dict) -> int:
    """Insert or update a distributor row. Returns the row id.

    Keys on `place_id` when present, else on normalized (name, address).
    Existing non-empty fields are preserved on update; categories and
    verified_categories are unioned rather than overwritten.
    """
    place_id = d.get("place_id")
    name = d["name"]
    address = d.get("address")

    payload = {
        "place_id": place_id,
        "name": name,
        "address": address,
        "phone": d.get("phone"),
        "email": d.get("email"),
        "website": d.get("website"),
        "lat": d.get("lat"),
        "lng": d.get("lng"),
        "categories": json.dumps(sorted(set(d.get("categories", [])))),
        "verified_categories": json.dumps(sorted(set(d.get("verified_categories", [])))),
        "verification_method": d["verification_method"],
        "discovery_source": d["discovery_source"],
        "rating": d.get("rating"),
        "review_count": d.get("review_count"),
        "business_status": d.get("business_status"),
    }

    with connect() as conn:
        with conn.cursor() as cur:
            existing = _find_existing(cur, place_id, name, address)
            if existing is not None:
                _update_distributor(cur, existing, payload)
                return int(existing["id"])

            cur.execute(
                """
                INSERT INTO pathway.distributors (
                    place_id, name, address, phone, email, website, lat, lng,
                    categories, verified_categories, verification_method, discovery_source,
                    rating, review_count, business_status
                ) VALUES (
                    %(place_id)s, %(name)s, %(address)s, %(phone)s, %(email)s, %(website)s,
                    %(lat)s, %(lng)s, %(categories)s, %(verified_categories)s,
                    %(verification_method)s, %(discovery_source)s,
                    %(rating)s, %(review_count)s, %(business_status)s
                )
                RETURNING id
                """,
                payload,
            )
            row = cur.fetchone()
            return int(row["id"])


def _find_existing(cur: psycopg.Cursor, place_id: str | None, name: str, address: str | None) -> dict | None:
    if place_id:
        cur.execute("SELECT * FROM pathway.distributors WHERE place_id = %s", (place_id,))
        row = cur.fetchone()
        if row:
            return row
    target = normalize_business_key(name, address)
    if not target:
        return None
    cur.execute("SELECT * FROM pathway.distributors WHERE place_id IS NULL")
    for row in cur.fetchall():
        if normalize_business_key(row["name"], row["address"]) == target:
            return row
    return None


def _update_distributor(cur: psycopg.Cursor, existing: dict, payload: dict) -> None:
    """Merge update: only overwrite a column when the new value is non-empty,
    so re-discovery doesn't blow away richer prior data."""
    merged = dict(existing)
    for key, new_val in payload.items():
        if new_val in (None, "", "[]"):
            continue
        merged[key] = new_val

    merged["categories"] = json.dumps(
        sorted(
            set(_loads_or_empty(existing.get("categories")))
            | set(json.loads(payload["categories"]))
        )
    )
    merged["verified_categories"] = json.dumps(
        sorted(
            set(_loads_or_empty(existing.get("verified_categories")))
            | set(json.loads(payload["verified_categories"]))
        )
    )
    merged["id"] = existing["id"]

    cur.execute(
        """
        UPDATE pathway.distributors SET
            place_id = %(place_id)s,
            name = %(name)s,
            address = %(address)s,
            phone = %(phone)s,
            email = %(email)s,
            website = %(website)s,
            lat = %(lat)s,
            lng = %(lng)s,
            categories = %(categories)s,
            verified_categories = %(verified_categories)s,
            verification_method = %(verification_method)s,
            discovery_source = %(discovery_source)s,
            rating = %(rating)s,
            review_count = %(review_count)s,
            business_status = %(business_status)s
        WHERE id = %(id)s
        """,
        merged,
    )


def _loads_or_empty(value) -> list:
    """Tolerate either TEXT-encoded JSON or already-parsed JSONB list."""
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, list) else []
        except json.JSONDecodeError:
            return []
    return []


def upsert_ingredient_match(
    distributor_id: int,
    ingredient_id: int,
    verification_method: str,
    confidence: str | None,
) -> None:
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO pathway.distributor_ingredient
                    (distributor_id, ingredient_id, verification_method, confidence)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (distributor_id, ingredient_id) DO UPDATE SET
                    verification_method = EXCLUDED.verification_method,
                    confidence = EXCLUDED.confidence
                """,
                (distributor_id, ingredient_id, verification_method, confidence),
            )


def upsert_ingredient_matches(rows: Iterable[tuple[int, int, str, str | None]]) -> None:
    rows = list(rows)
    if not rows:
        return
    with connect() as conn:
        with conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO pathway.distributor_ingredient
                    (distributor_id, ingredient_id, verification_method, confidence)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (distributor_id, ingredient_id) DO UPDATE SET
                    verification_method = EXCLUDED.verification_method,
                    confidence = EXCLUDED.confidence
                """,
                rows,
            )


# ============================================================================
# RFP service
# ============================================================================

RFP_DDL = """
CREATE TABLE IF NOT EXISTS pathway.rfp_requests (
    id            BIGSERIAL PRIMARY KEY,
    distributor_id BIGINT NOT NULL REFERENCES pathway.distributors(id),
    recipient_email TEXT NOT NULL,
    used_fallback_email BOOLEAN NOT NULL DEFAULT FALSE,
    sent_at       TIMESTAMPTZ NOT NULL,
    deadline_at   TIMESTAMPTZ NOT NULL,
    status        TEXT NOT NULL CHECK (status = ANY
                    (ARRAY['sent','failed','dry_run','expired'])),
    subject       TEXT NOT NULL,
    body          TEXT NOT NULL,
    message_id    TEXT
);

-- For DBs created before message_id existed:
ALTER TABLE pathway.rfp_requests ADD COLUMN IF NOT EXISTS message_id TEXT;

-- For DBs whose status CHECK constraint predates 'expired':
ALTER TABLE pathway.rfp_requests
    DROP CONSTRAINT IF EXISTS rfp_requests_status_check;
ALTER TABLE pathway.rfp_requests
    ADD CONSTRAINT rfp_requests_status_check
    CHECK (status = ANY (ARRAY['sent','failed','dry_run','expired']));

CREATE TABLE IF NOT EXISTS pathway.rfp_line_items (
    id            BIGSERIAL PRIMARY KEY,
    rfp_id        BIGINT NOT NULL REFERENCES pathway.rfp_requests(id) ON DELETE CASCADE,
    ingredient_id BIGINT NOT NULL REFERENCES pathway.ingredients(id),
    quantity      NUMERIC NOT NULL,
    unit          TEXT NOT NULL,
    window_days   INTEGER NOT NULL,
    is_upsell     BOOLEAN NOT NULL DEFAULT FALSE
);

-- Step 5: quote ingestion + follow-ups
CREATE TABLE IF NOT EXISTS pathway.quotes (
    id BIGSERIAL PRIMARY KEY,
    rfp_id BIGINT NOT NULL REFERENCES pathway.rfp_requests(id),
    distributor_id BIGINT NOT NULL REFERENCES pathway.distributors(id),
    received_at TIMESTAMPTZ NOT NULL,
    parse_confidence TEXT NOT NULL,
    payment_terms TEXT,
    delivery_terms TEXT,
    valid_until DATE,
    status TEXT NOT NULL CHECK (status = ANY
        (ARRAY['parsed','awaiting_followup','complete','manual_review'])),
    reply_count INTEGER NOT NULL DEFAULT 0,
    followup_count INTEGER NOT NULL DEFAULT 0,
    UNIQUE (rfp_id, distributor_id)
);

CREATE TABLE IF NOT EXISTS pathway.quote_line_items (
    id BIGSERIAL PRIMARY KEY,
    quote_id BIGINT NOT NULL REFERENCES pathway.quotes(id) ON DELETE CASCADE,
    ingredient_id BIGINT REFERENCES pathway.ingredients(id),
    ingredient_name_as_quoted TEXT NOT NULL,
    unit_price NUMERIC,
    currency TEXT,
    price_unit TEXT,
    minimum_order_qty NUMERIC,
    minimum_order_unit TEXT,
    lead_time_days INTEGER,
    notes TEXT,
    UNIQUE (quote_id, ingredient_id)
);

CREATE TABLE IF NOT EXISTS pathway.rfp_followups (
    id BIGSERIAL PRIMARY KEY,
    rfp_id BIGINT NOT NULL REFERENCES pathway.rfp_requests(id),
    followup_number INTEGER NOT NULL,
    sent_at TIMESTAMPTZ NOT NULL,
    reason TEXT NOT NULL CHECK (reason = ANY
        (ARRAY['missing_fields','no_response','low_confidence'])),
    fields_requested TEXT[]
);

CREATE TABLE IF NOT EXISTS pathway.processed_messages (
    message_id TEXT PRIMARY KEY,
    processed_at TIMESTAMPTZ NOT NULL
);
"""


def init_rfp_tables() -> None:
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(RFP_DDL)


def fetch_distributors_with_matches() -> list[dict]:
    """Return one row per distributor with at least one match, joined with the
    list of matched ingredient ids and per-match verification metadata."""
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    d.id, d.name, d.email,
                    json_agg(
                        json_build_object(
                            'ingredient_id', m.ingredient_id,
                            'verification_method', m.verification_method,
                            'confidence', m.confidence
                        ) ORDER BY m.ingredient_id
                    ) AS matches
                FROM pathway.distributors d
                JOIN pathway.distributor_ingredient m ON m.distributor_id = d.id
                GROUP BY d.id, d.name, d.email
                ORDER BY d.id
                """
            )
            return cur.fetchall()


def fetch_all_ingredients() -> list[dict]:
    """All non-utility ingredients with the columns the RFP pipeline needs."""
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, canonical_name, category, unit, daily_total_quantity
                FROM pathway.ingredients
                WHERE category <> 'utility'
                ORDER BY id
                """
            )
            return cur.fetchall()


def insert_rfp_with_line_items(
    *,
    distributor_id: int,
    recipient_email: str,
    used_fallback_email: bool,
    sent_at,
    deadline_at,
    status: str,
    subject: str,
    body: str,
    line_items: list[dict],
    message_id: str | None = None,
) -> int:
    """Atomic insert: one rfp_requests row + N rfp_line_items rows. Returns rfp_id.

    Each line_item dict: {ingredient_id, quantity, unit, window_days, is_upsell}.
    `message_id` is populated for status='sent' rows; null for dry_run / failed.
    """
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO pathway.rfp_requests
                    (distributor_id, recipient_email, used_fallback_email,
                     sent_at, deadline_at, status, subject, body, message_id)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (
                    distributor_id,
                    recipient_email,
                    used_fallback_email,
                    sent_at,
                    deadline_at,
                    status,
                    subject,
                    body,
                    message_id,
                ),
            )
            rfp_id = int(cur.fetchone()["id"])
            if line_items:
                cur.executemany(
                    """
                    INSERT INTO pathway.rfp_line_items
                        (rfp_id, ingredient_id, quantity, unit, window_days, is_upsell)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    [
                        (
                            rfp_id,
                            li["ingredient_id"],
                            li["quantity"],
                            li["unit"],
                            li["window_days"],
                            li["is_upsell"],
                        )
                        for li in line_items
                    ],
                )
            return rfp_id


# ============================================================================
# Step 5: quote ingestion + recommendations
# ============================================================================


def is_message_processed(message_id: str) -> bool:
    if not message_id:
        return False
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT 1 FROM pathway.processed_messages WHERE message_id = %s",
                (message_id,),
            )
            return cur.fetchone() is not None


def mark_message_processed(message_id: str, processed_at) -> None:
    if not message_id:
        return
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO pathway.processed_messages (message_id, processed_at)
                VALUES (%s, %s)
                ON CONFLICT (message_id) DO NOTHING
                """,
                (message_id, processed_at),
            )


def check_and_expire_rfp(rfp_id: int) -> str | None:
    """Lazy-expire an RFP whose deadline has passed.

    If the row's status is currently 'sent' AND deadline_at < now(), flip it
    to 'expired'. Returns the (possibly updated) status, or None if the row
    doesn't exist. Idempotent — runs in one transaction.
    """
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE pathway.rfp_requests
                SET status = 'expired'
                WHERE id = %s
                  AND status = 'sent'
                  AND deadline_at < NOW()
                """,
                (rfp_id,),
            )
            cur.execute(
                "SELECT status FROM pathway.rfp_requests WHERE id = %s",
                (rfp_id,),
            )
            row = cur.fetchone()
            return row["status"] if row else None


def find_rfp_by_message_id(message_id: str) -> dict | None:
    """Resolve a reply via In-Reply-To matching on rfp_requests.message_id."""
    if not message_id:
        return None
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, distributor_id FROM pathway.rfp_requests WHERE message_id = %s",
                (message_id,),
            )
            return cur.fetchone()


def find_recent_rfp_for_distributor(distributor_id: int, before_ts=None) -> dict | None:
    """Pick the most recent RFP sent to this distributor (optionally before a
    given timestamp — typically the reply email's Date header)."""
    where = "WHERE distributor_id = %s AND status = 'sent'"
    params: list = [distributor_id]
    if before_ts is not None:
        where += " AND sent_at <= %s"
        params.append(before_ts)
    sql = f"""
        SELECT id AS rfp_id, distributor_id, message_id, body, subject
        FROM pathway.rfp_requests
        {where}
        ORDER BY sent_at DESC
        LIMIT 1
    """
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, tuple(params))
            return cur.fetchone()


def get_rfp_with_line_items(rfp_id: int) -> dict | None:
    """RFP body + canonical line items, used as parser context."""
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, distributor_id, body, subject
                FROM pathway.rfp_requests
                WHERE id = %s
                """,
                (rfp_id,),
            )
            rfp = cur.fetchone()
            if not rfp:
                return None
            cur.execute(
                """
                SELECT li.ingredient_id, li.quantity, li.unit, li.window_days, li.is_upsell,
                       i.canonical_name, i.category
                FROM pathway.rfp_line_items li
                JOIN pathway.ingredients i ON i.id = li.ingredient_id
                WHERE li.rfp_id = %s
                ORDER BY li.id
                """,
                (rfp_id,),
            )
            rfp["line_items"] = cur.fetchall()
            return rfp


def get_distributor(distributor_id: int) -> dict | None:
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, name, email FROM pathway.distributors WHERE id = %s",
                (distributor_id,),
            )
            return cur.fetchone()


def upsert_quote_with_line_items(
    *,
    rfp_id: int,
    distributor_id: int,
    received_at,
    parse_confidence: str,
    payment_terms: str | None,
    delivery_terms: str | None,
    valid_until,
    line_items: list[dict],
) -> int:
    """Single-transaction upsert with COALESCE(existing, incoming) on every
    nullable scalar — prior non-null values win, new values fill gaps. Returns
    quote_id. Status is left as 'parsed' here; the validator decides the final
    status in a separate update.
    """
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO pathway.quotes (
                    rfp_id, distributor_id, received_at, parse_confidence,
                    payment_terms, delivery_terms, valid_until,
                    status, reply_count
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, 'parsed', 1)
                ON CONFLICT (rfp_id, distributor_id) DO UPDATE SET
                    received_at = EXCLUDED.received_at,
                    parse_confidence = EXCLUDED.parse_confidence,
                    payment_terms = COALESCE(pathway.quotes.payment_terms, EXCLUDED.payment_terms),
                    delivery_terms = COALESCE(pathway.quotes.delivery_terms, EXCLUDED.delivery_terms),
                    valid_until = COALESCE(pathway.quotes.valid_until, EXCLUDED.valid_until),
                    reply_count = pathway.quotes.reply_count + 1
                RETURNING id
                """,
                (
                    rfp_id,
                    distributor_id,
                    received_at,
                    parse_confidence,
                    payment_terms,
                    delivery_terms,
                    valid_until,
                ),
            )
            quote_id = int(cur.fetchone()["id"])

            for li in line_items:
                cur.execute(
                    """
                    INSERT INTO pathway.quote_line_items (
                        quote_id, ingredient_id, ingredient_name_as_quoted,
                        unit_price, currency, price_unit,
                        minimum_order_qty, minimum_order_unit,
                        lead_time_days, notes
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (quote_id, ingredient_id) DO UPDATE SET
                        ingredient_name_as_quoted = EXCLUDED.ingredient_name_as_quoted,
                        unit_price = COALESCE(pathway.quote_line_items.unit_price, EXCLUDED.unit_price),
                        currency = COALESCE(pathway.quote_line_items.currency, EXCLUDED.currency),
                        price_unit = COALESCE(pathway.quote_line_items.price_unit, EXCLUDED.price_unit),
                        minimum_order_qty = COALESCE(pathway.quote_line_items.minimum_order_qty, EXCLUDED.minimum_order_qty),
                        minimum_order_unit = COALESCE(pathway.quote_line_items.minimum_order_unit, EXCLUDED.minimum_order_unit),
                        lead_time_days = COALESCE(pathway.quote_line_items.lead_time_days, EXCLUDED.lead_time_days),
                        notes = COALESCE(pathway.quote_line_items.notes, EXCLUDED.notes)
                    """,
                    (
                        quote_id,
                        li.get("ingredient_id"),
                        li["ingredient_name_as_quoted"],
                        li.get("unit_price"),
                        li.get("currency"),
                        li.get("price_unit"),
                        li.get("minimum_order_qty"),
                        li.get("minimum_order_unit"),
                        li.get("lead_time_days"),
                        li.get("notes"),
                    ),
                )

            return quote_id


def get_quote_with_line_items(quote_id: int) -> dict | None:
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, rfp_id, distributor_id, parse_confidence,
                       payment_terms, delivery_terms, valid_until, status,
                       reply_count, followup_count
                FROM pathway.quotes WHERE id = %s
                """,
                (quote_id,),
            )
            quote = cur.fetchone()
            if not quote:
                return None
            cur.execute(
                """
                SELECT id, ingredient_id, ingredient_name_as_quoted,
                       unit_price, currency, price_unit,
                       minimum_order_qty, minimum_order_unit,
                       lead_time_days, notes
                FROM pathway.quote_line_items
                WHERE quote_id = %s
                ORDER BY id
                """,
                (quote_id,),
            )
            quote["line_items"] = cur.fetchall()
            return quote


def update_quote_status(quote_id: int, status: str) -> None:
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE pathway.quotes SET status = %s WHERE id = %s",
                (status, quote_id),
            )


def increment_followup_count(quote_id: int) -> int:
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE pathway.quotes
                SET followup_count = followup_count + 1
                WHERE id = %s
                RETURNING followup_count
                """,
                (quote_id,),
            )
            return int(cur.fetchone()["followup_count"])


def insert_followup(
    *,
    rfp_id: int,
    followup_number: int,
    sent_at,
    reason: str,
    fields_requested: list[str],
) -> int:
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO pathway.rfp_followups
                    (rfp_id, followup_number, sent_at, reason, fields_requested)
                VALUES (%s, %s, %s, %s, %s)
                RETURNING id
                """,
                (rfp_id, followup_number, sent_at, reason, fields_requested),
            )
            return int(cur.fetchone()["id"])


def fetch_quotes_for_recommendations(*, include_partial: bool) -> list[dict]:
    """Quotes joined with their line items + distributor metadata + RFP line
    items so the scorer has everything it needs in one shot."""
    status_filter = (
        "WHERE q.status = 'complete'"
        if not include_partial
        else "WHERE q.status IN ('complete','awaiting_followup','manual_review')"
    )
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT
                    q.id AS quote_id, q.rfp_id, q.distributor_id, q.status,
                    q.payment_terms, q.delivery_terms, q.valid_until,
                    d.name AS distributor_name,
                    json_agg(
                        json_build_object(
                            'ingredient_id', qli.ingredient_id,
                            'ingredient_name_as_quoted', qli.ingredient_name_as_quoted,
                            'unit_price', qli.unit_price,
                            'currency', qli.currency,
                            'price_unit', qli.price_unit,
                            'minimum_order_qty', qli.minimum_order_qty,
                            'minimum_order_unit', qli.minimum_order_unit,
                            'lead_time_days', qli.lead_time_days,
                            'notes', qli.notes
                        )
                    ) AS line_items
                FROM pathway.quotes q
                JOIN pathway.distributors d ON d.id = q.distributor_id
                JOIN pathway.quote_line_items qli ON qli.quote_id = q.id
                {status_filter}
                GROUP BY q.id, d.name
                ORDER BY q.id
                """
            )
            return cur.fetchall()


def fetch_rfp_line_items_by_ingredient() -> dict[int, dict]:
    """Quantity + unit per ingredient pulled from the most recent rfp_line_items
    rows. Used to compute total estimated cost in /recommendations.
    """
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT DISTINCT ON (li.ingredient_id)
                    li.ingredient_id, li.quantity, li.unit, i.canonical_name,
                    i.category
                FROM pathway.rfp_line_items li
                JOIN pathway.rfp_requests r ON r.id = li.rfp_id
                JOIN pathway.ingredients i ON i.id = li.ingredient_id
                ORDER BY li.ingredient_id, r.sent_at DESC
                """
            )
            rows = cur.fetchall()
    return {int(r["ingredient_id"]): r for r in rows}
