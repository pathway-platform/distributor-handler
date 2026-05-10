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
                    (ARRAY['sent','failed','dry_run'])),
    subject       TEXT NOT NULL,
    body          TEXT NOT NULL,
    message_id    TEXT
);

-- For DBs created before message_id existed:
ALTER TABLE pathway.rfp_requests ADD COLUMN IF NOT EXISTS message_id TEXT;

CREATE TABLE IF NOT EXISTS pathway.rfp_line_items (
    id            BIGSERIAL PRIMARY KEY,
    rfp_id        BIGINT NOT NULL REFERENCES pathway.rfp_requests(id) ON DELETE CASCADE,
    ingredient_id BIGINT NOT NULL REFERENCES pathway.ingredients(id),
    quantity      NUMERIC NOT NULL,
    unit          TEXT NOT NULL,
    window_days   INTEGER NOT NULL,
    is_upsell     BOOLEAN NOT NULL DEFAULT FALSE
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
