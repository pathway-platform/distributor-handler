# distributor-handler

End-to-end RFP automation for restaurant procurement: discover food
distributors near a restaurant address, send consolidated price-quote requests,
ingest and parse replies as they arrive, follow up when data is missing, and
recommend a per-ingredient order plan from the resulting quotes.

A single FastAPI process exposes five HTTP endpoints and runs an IMAP poller
in the background.

## What it does

```
        ┌────────────────────┐
        │ GET                │  Google Geocoding ─┐
        │ /fetch-distributors│  Google Places (New) ┤── pathway.distributors
        └────────────────────┘  Parallel /v1/search ┘   pathway.distributor_ingredient
                                                                │
                                                                ▼
        ┌────────────────────┐                       pathway.rfp_requests
        │ POST /send-rfps    │  Gmail SMTP (587)     pathway.rfp_line_items
        └────────────────────┘  ──────────────►   each RFP carries [RFP-D{id}] tag
                                                       and a stored Message-ID
                                                                │
                                                                ▼
        ┌────────────────────┐  Gmail IMAP (993)
        │ background poller  │  every 60s          pathway.quotes (COALESCE merge)
        │ + POST /poll-now   │  ──────────────►    pathway.quote_line_items
        └────────────────────┘  + OpenAI parser    pathway.rfp_followups
                                                   pathway.processed_messages
                                                                │
                                                                ▼
        ┌────────────────────┐
        │ GET /recommendations│  scoring + winner picking + order grouping
        └────────────────────┘
```

The pipeline is stateful in Postgres; each step's output is the next step's
input. You can run the whole flow front-to-back, or invoke a single endpoint
against existing data.

## Stack

- Python 3.11+ (developed on 3.13)
- FastAPI + uvicorn
- Postgres (schema `pathway`)
- psycopg v3 (sync, dispatched off the event loop via `asyncio.to_thread`)
- httpx (Google Maps, Parallel)
- aiosmtplib (Gmail SMTP)
- imaplib stdlib (Gmail IMAP, sync via `to_thread`)
- OpenAI SDK (quote parsing, follow-up email composition)

## Quick start

### 1. Clone and install

```bash
git clone https://github.com/pathway-platform/distributor-handler.git
cd distributor-handler
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Provision Postgres

The service expects three pre-existing tables in the `pathway` schema:
`pathway.ingredients`, `pathway.distributors`, `pathway.distributor_ingredient`.
The `ingredients` table is populated by an upstream menu-ingestion service; the
other two are created and populated by `/fetch-distributors`.

The remaining tables (`rfp_requests`, `rfp_line_items`, `quotes`,
`quote_line_items`, `rfp_followups`, `processed_messages`) are created
automatically on app startup if they don't exist — see `app/db.py:RFP_DDL`.

If you don't yet have an `ingredients` table, the minimal schema is:

```sql
CREATE SCHEMA IF NOT EXISTS pathway;

CREATE TABLE IF NOT EXISTS pathway.ingredients (
    id BIGSERIAL PRIMARY KEY,
    canonical_name TEXT NOT NULL,
    category TEXT NOT NULL CHECK (category = ANY
      (ARRAY['produce','meat','seafood','dairy',
             'dry_goods','beverages','specialty','utility'])),
    unit TEXT NOT NULL CHECK (unit = ANY
      (ARRAY['g','kg','ml','l','unit'])),
    daily_total_quantity NUMERIC NOT NULL,
    used_in TEXT DEFAULT '' NOT NULL,
    UNIQUE (canonical_name, category, unit)
);

CREATE TABLE IF NOT EXISTS pathway.distributors (
    id SERIAL PRIMARY KEY,
    place_id TEXT UNIQUE,
    name TEXT NOT NULL,
    address TEXT,
    phone TEXT,
    email TEXT,
    website TEXT,
    lat REAL,
    lng REAL,
    categories TEXT NOT NULL,
    verified_categories TEXT NOT NULL,
    verification_method TEXT NOT NULL,
    discovery_source TEXT NOT NULL,
    rating REAL,
    review_count INTEGER,
    business_status TEXT
);

CREATE TABLE IF NOT EXISTS pathway.distributor_ingredient (
    distributor_id INTEGER NOT NULL REFERENCES pathway.distributors(id),
    ingredient_id  INTEGER NOT NULL REFERENCES pathway.ingredients(id),
    verification_method TEXT NOT NULL,
    confidence TEXT,
    PRIMARY KEY (distributor_id, ingredient_id)
);
```

### 3. Configure `.env`

Copy the template and fill in real values:

```bash
cp .env.example .env
```

You'll need credentials for **four** external services. See the
[Environment variables](#environment-variables) section for what each is and
how to obtain it.

### 4. Run

```bash
python -m app.main
```

This starts uvicorn on `0.0.0.0:8001` (override via `PORT` in `.env`). It
also:

- Creates the Step 4 + Step 5 tables in `pathway` if missing
- Runs an `ALTER TABLE` to backfill `rfp_requests.message_id` and the
  `'expired'` status enum value on existing DBs
- Starts the IMAP poller as a background `asyncio` task at 60s cadence

Sanity check:

```bash
curl http://localhost:8001/health
# {"status":"ok","app":"distributor-handler","env":"local"}
```

## Environment variables

Every variable lives in `.env` (loaded by pydantic-settings from the project
root, regardless of working directory).

### Database

| Var | Notes |
|---|---|
| `DB_PATH` | Postgres DSN, e.g. `postgresql://user:pass@host:5432/dbname` |

### App / runtime

| Var | Default | Notes |
|---|---|---|
| `APP_NAME` | `distributor-handler` | Surfaced via `/health` |
| `ENV` | `local` |  |
| `LOG_LEVEL` | `info` | `debug`, `info`, `warning`, `error` |
| `HOST` | `0.0.0.0` |  |
| `PORT` | `8001` | Don't conflict with whatever's on `:8000` |

### Discovery — Google Maps

| Var | Notes |
|---|---|
| `GOOGLE_MAPS_API_KEY` | Single key with **two APIs enabled**: **Geocoding API** + **Places API (New)**. The legacy "Places API" alone won't work — the new endpoint requires the new product. |

Setup: Cloud Console → API Library → enable both APIs. Credentials → Create
API key. Restrict the key to those two APIs under "API restrictions".

### Discovery — Parallel

| Var | Default | Notes |
|---|---|---|
| `PARALLEL_API_KEY` | (required) | From parallel.ai dashboard. Used only for verifying Places candidates against ingredient lists; no longer used for fallback discovery. |
| `PARALLEL_API_BASE` | `https://api.parallel.ai` |  |
| `PARALLEL_SEARCH_PATH` | `/v1/search` |  |

### RFP send — Gmail SMTP

| Var | Notes |
|---|---|
| `SMTP_HOST` | `smtp.gmail.com` |
| `SMTP_PORT` | `587` (STARTTLS) |
| `SMTP_USER` | Your Gmail address (the one that *authenticates*) |
| `SMTP_PASSWORD` | **Gmail App Password**, not your account password. Generate at Google Account → Security → 2-Step Verification → App passwords. 16-char string with spaces; paste verbatim. |
| `SMTP_FROM_ADDRESS` | What appears in the `From:` and `Reply-To:` headers. Should match `SMTP_USER` (or a verified Gmail "Send mail as" alias) — otherwise Gmail rewrites or rejects. |
| `SMTP_USE_TLS` | `true` (don't change for Gmail) |
| `SMTP_FALLBACK_ADDRESS` | Where mail goes when a distributor has no email on file |

### Demo override — single mailbox

| Var | Notes |
|---|---|
| `DISTRIBUTOR_MAILBOX_ADDRESS` | **Every** outbound RFP is routed to this one address regardless of the distributor's actual email. Lets the operator capture all demo replies in one inbox. The `used_fallback_email` flag in the response/DB still tracks whether the underlying distributor had no email on file (audit signal — does *not* reflect routing). In production, replace this code path with `distributor.email or DISTRIBUTOR_MAILBOX_ADDRESS`. |

### Restaurant context

| Var | Notes |
|---|---|
| `RESTAURANT_NAME` | Used in subject + body |
| `RESTAURANT_EMAIL` | Address printed in the email body's "Reply to:" line. Distinct from the `Reply-To:` header (set by `SMTP_FROM_ADDRESS`). For the demo, set both equal. |
| `RESTAURANT_TIMEZONE` | IANA name, e.g. `America/New_York`. Used for deadline rendering and business-hour rounding. |

### Reply ingestion — Gmail IMAP

| Var | Default | Notes |
|---|---|---|
| `IMAP_HOST` | `imap.gmail.com` |  |
| `IMAP_PORT` | `993` |  |
| `IMAP_USER` | (required for poller) | Same Gmail account as `SMTP_USER` for the demo |
| `IMAP_PASSWORD` | (required for poller) | Same App Password as `SMTP_PASSWORD` |
| `IMAP_POLL_INTERVAL_SECONDS` | `60` | Clamped to ≥ 5 |

If `IMAP_USER` or `IMAP_PASSWORD` is empty, the poller logs a warning and
stays idle — the rest of the service still works.

### Quote parsing + follow-ups — OpenAI

| Var | Default | Notes |
|---|---|---|
| `OPENAI_API_KEY` | (required for parsing) |  |
| `OPENAI_MODEL` | `gpt-4o-mini` | Any chat model that supports JSON mode |
| `MAX_FOLLOWUPS_PER_QUOTE` | `2` | After this many follow-ups, missing-field quotes go to `manual_review` |

## API reference

Base URL: `http://localhost:8001`

All endpoints return `application/json`. Errors are returned as
`{"detail": "..."}` with the appropriate HTTP status.

### `GET /health`

Sanity check — no external calls.

```json
{ "status": "ok", "app": "distributor-handler", "env": "local" }
```

### `GET /fetch-distributors`

Discovers distributors near an address, verifies them via Parallel, persists
selected ones to `pathway.distributors` + `pathway.distributor_ingredient`.

**Query parameters**

| Param | Type | Required | Default |
|---|---|---|---|
| `address` | string | yes | — |
| `top_n` | int | no | `3` |
| `radius_produce_m` | int | no | `50000` |
| `radius_meat_m` | int | no | `50000` |
| `radius_seafood_m` | int | no | `50000` |
| `radius_dairy_m` | int | no | `50000` |
| `radius_dry_goods_m` | int | no | `100000` |
| `radius_beverages_m` | int | no | `80000` |
| `radius_specialty_m` | int | no | `100000` |

**Response (200)**

```json
{
  "restaurant_address": "...",
  "geocoded": { "lat": 40.69, "lng": -73.99 },
  "categories_processed": ["produce", "dairy", "dry_goods"],
  "distributors": [
    {
      "id": 1,
      "name": "Acme Produce Co",
      "address": "...", "phone": "...", "email": "sales@acme.com",
      "website": "...", "lat": 40.71, "lng": -73.98,
      "categories": ["produce"],
      "verified_categories": ["produce"],
      "verification_method": "parallel_verified",
      "discovery_source": "google_places",
      "rating": 4.3, "review_count": 127,
      "supplied_ingredients": ["tomato", "basil"],
      "search_radius_used_m": 50000,
      "confidence": "high"
    }
  ],
  "category_summary": {
    "produce": {
      "selected_count": 3,
      "discovery_path": "google_places + parallel_verify",
      "radius_escalated_to_m": null,
      "ingredient_coverage": { "tomato": 3, "basil": 3, "truffle oil": 1 }
    }
  }
}
```

**Errors**

- `400` — geocoding failed (bad address)
- `404` — `pathway.ingredients` empty (or only `category='utility'`)
- `502` — Google Places failed for every category × every retry

**Latency:** 30–90s typical; bump Postman timeout to 120s+.

**Idempotency:** safe — distributors dedupe by `place_id` and merge metadata.

### `POST /send-rfps`

Composes one consolidated email per distributor (matched + upsell ingredients
in the same body), sends via Gmail, persists `rfp_requests` + `rfp_line_items`.

**Request body** (all fields optional)

```json
{
  "procurement_window_days": { "perishable": 7, "dry_good": 30, "frozen": 14 },
  "waste_buffer": 0.15,
  "deadline_hours": { "produce": 48, "meat": 72, "dry_goods": 120, "specialty": 168 },
  "dry_run": false
}
```

`dry_run=true` skips SMTP entirely but still persists with `status='dry_run'`.

**Response (200)**

```json
{
  "rfps_sent": 7,
  "rfps_failed": 0,
  "rfp_records": [
    {
      "rfp_id": 1,
      "distributor_id": 4,
      "distributor_name": "Acme Foods",
      "recipient_email": "distributor-mailbox@gmail.com",
      "used_fallback_email": false,
      "ingredients_requested": [
        { "name": "tomato", "quantity": 45, "unit": "kg",
          "window_days": 7, "is_upsell": false },
        { "name": "truffle oil", "quantity": 1, "unit": "l",
          "window_days": 7, "is_upsell": true }
      ],
      "deadline_at": "2026-05-15T17:00:00-04:00",
      "sent_at":     "2026-05-10T14:32:00-04:00",
      "status": "sent"
    }
  ]
}
```

**Notes**

- `recipient_email` is always `DISTRIBUTOR_MAILBOX_ADDRESS` (demo override).
- `used_fallback_email=true` means the distributor's DB email was null/empty
  — does **not** mean a different inbox was used.
- `is_upsell=true` = same category as a confirmed match, but the distributor
  isn't directly matched to that ingredient. We ask anyway as a "bonus
  inquiry" — see body template.
- Subject format: `[RFP-D{distributor_id}] Price Quote Request from …` —
  the `D{id}` tag is the routing key for reply ingestion.
- Each successful send persists a `Message-ID` in `rfp_requests.message_id`,
  which serves as the secondary routing key (`In-Reply-To` matching).

### `POST /poll-now`

Runs one IMAP poll cycle on demand. Same code path as the 60s background
loop — useful for the demo flow where waiting is annoying.

**Request body:** none.

**Response (200)**

```json
{ "fetched": 3, "processed": 1, "skipped": 2 }
```

- `fetched` — number of recent inbox messages whose subject matched the
  `[RFP-D{id}]` regex
- `processed` — successfully parsed + persisted (or deliberately dropped as
  expired)
- `skipped` — already in `pathway.processed_messages`, or unrouteable

### `GET /recommendations`

Returns per-ingredient ranked candidates and a distributor-grouped order
plan, computed from `pathway.quotes`. Default behavior: only ingredients with
≥ 1 complete, priced quote appear.

**Query parameters**

| Param | Type | Default | Notes |
|---|---|---|---|
| `include_partial` | bool | `false` | If `true`, include `awaiting_followup` and `manual_review` quotes |
| `price` | float | `0.5` | Weight: lower price wins |
| `lead_time` | float | `0.2` | Weight: shorter lead wins |
| `moq` | float | `0.15` | Weight: lower MOQ wins |
| `payment` | float | `0.1` | Weight: longer net terms win |
| `coverage` | float | `0.05` | Weight: distributors quoting more of menu get a bonus |

Weights are renormalized to sum to 1.

**Response (200)**

```json
{
  "weights": { "price": 0.5, "lead_time": 0.2, "moq": 0.15, "payment": 0.1, "coverage": 0.05 },
  "include_partial": false,
  "currency": "USD",

  "per_ingredient": [
    {
      "ingredient_id": 12,
      "ingredient_name": "tomato",
      "category": "produce",
      "quantity_requested": 45,
      "unit_requested": "kg",
      "recommended_distributor_id": 4,
      "candidates": [
        {
          "distributor_id": 4,
          "distributor_name": "Acme Foods",
          "is_recommended": true,
          "unit_price": 2.50, "currency": "USD", "price_unit": "kg",
          "minimum_order_qty": 10, "minimum_order_unit": "kg",
          "lead_time_days": 2,
          "payment_terms": "Net 30 from invoice date.",
          "score": 0.91
        }
      ]
    }
  ],

  "recommended_orders": [
    {
      "distributor_id": 4,
      "distributor_name": "Acme Foods",
      "ingredients": [
        { "ingredient_id": 12, "name": "tomato", "quantity": 45, "unit": "kg",
          "unit_price": 2.50, "currency": "USD", "subtotal": 112.50 }
      ],
      "subtotal": 112.50
    }
  ],
  "total_estimated_cost": 112.50
}
```

Ingredients without a priced candidate are **absent** from `per_ingredient`
— consumers should diff against `pathway.ingredients` if they need an
"uncovered" view.

## Database schema

All in `pathway`. Three tables are pre-existing (created by upstream / by
`/fetch-distributors`); the rest are created by this service on startup.

| Table | Source | Purpose |
|---|---|---|
| `pathway.ingredients` | upstream | Canonical menu items + daily demand |
| `pathway.distributors` | `/fetch-distributors` | Discovered + verified distributors |
| `pathway.distributor_ingredient` | `/fetch-distributors` | (distributor, ingredient) confirmations |
| `pathway.rfp_requests` | `/send-rfps` | One row per outbound RFP email |
| `pathway.rfp_line_items` | `/send-rfps` | Per-ingredient line in the RFP |
| `pathway.quotes` | poller | One row per (rfp, distributor) reply chain |
| `pathway.quote_line_items` | poller | Per-ingredient quote data, COALESCE-merged across replies |
| `pathway.rfp_followups` | poller | Audit log of follow-up emails sent |
| `pathway.processed_messages` | poller | IMAP Message-ID dedupe |

`pathway.rfp_requests.status` enum: `'sent' | 'failed' | 'dry_run' | 'expired'`.
The poller lazy-flips `'sent' → 'expired'` when a reply arrives after
`deadline_at`; expired replies are dropped (no quote, no follow-up).

`pathway.quotes.status` enum: `'parsed' | 'awaiting_followup' | 'complete' | 'manual_review'`.
Decided after each COALESCE-merge:

- All required fields present (`unit_price`, `price_unit`, `lead_time_days` per
  line item; `payment_terms` per quote) → `complete`
- Anything missing AND `followup_count < MAX_FOLLOWUPS_PER_QUOTE` →
  `awaiting_followup` (system composes + sends follow-up automatically)
- Anything missing AND `followup_count >= max` → `manual_review` (no more
  automated nudging)

## Demo walkthrough

End-to-end flow against the live service, assuming you have one Gmail account
serving as both `SMTP_USER`/`IMAP_USER` and the destination
`DISTRIBUTOR_MAILBOX_ADDRESS` (single-account demo).

```
1. POST /fetch-distributors?address=2750 Broadway, New York, NY 10025
   → populates pathway.distributors and pathway.distributor_ingredient

2. POST /send-rfps {"dry_run": true}
   → composes RFPs, persists rfp_requests with status='dry_run', skips SMTP.
   Inspect the response to verify the body looks right.

3. POST /send-rfps {}
   → real send. Each distributor gets one email at DISTRIBUTOR_MAILBOX_ADDRESS
   with subject [RFP-Dxx] Price Quote Request from <restaurant>.

4. From a second Gmail (or the same one if you don't mind self-replies),
   reply to one of the RFPs with realistic but INCOMPLETE pricing
   (e.g. omit payment terms and one item's lead time).

5. POST /poll-now
   → expect: {"fetched": ≥1, "processed": ≥1, "skipped": 0}.
   Server log: "quote rfp_id=… → status=awaiting_followup".
   A follow-up email lands in DISTRIBUTOR_MAILBOX_ADDRESS asking for the
   missing fields.

6. Reply to the follow-up with the missing fields.

7. POST /poll-now
   → server log: "quote rfp_id=… → status=complete".

8. SELECT id, status, reply_count, followup_count
   FROM pathway.quotes ORDER BY id DESC LIMIT 5;
   → status='complete', reply_count=2, followup_count=1.

9. GET /recommendations
   → ranked plan with the just-completed quote as a candidate.
```

### How replies are detected

1. **Server-side filter** — `IMAP SEARCH SINCE <30 days ago>` returns recent
   inbox UIDs.
2. **Header fetch** — `BODY.PEEK[HEADER]` per UID, cheap.
3. **Python regex** — `\[RFP-D(\d+)\]` against the `Subject:` header decides
   the match. Gmail's IMAP-side SUBJECT/X-GM-RAW search is unreliable for
   this subject format; we don't rely on it.
4. **Routing** — primary: subject-tag regex → `distributor_id` →
   `find_recent_rfp_for_distributor(d_id, before=email_date)`.
   Fallback: `In-Reply-To:` header matched against `rfp_requests.message_id`.
5. **Dedupe** — `pathway.processed_messages` keyed on Message-ID. Every
   handled (or deliberately dropped) reply is recorded; subsequent cycles
   short-circuit.
6. **Expiry** — if `rfp_requests.deadline_at < NOW()`, lazy-flip to
   `status='expired'` and drop the reply silently.

## Project structure

```
app/
├── main.py                       # FastAPI app + 5 endpoints + lifespan
├── config.py                     # Settings + constants (windows, deadlines, weights)
├── models.py                     # Pydantic request/response models
├── db.py                         # psycopg v3 sync layer + DDL for own tables
├── orchestrator.py               # /fetch-distributors pipeline
├── rfp_orchestrator.py           # /send-rfps pipeline
└── services/
    ├── geocoding.py              # Google Geocoding
    ├── google_places.py          # Places API (New) Text Search
    ├── parallel.py               # Parallel /v1/search verification
    ├── selection.py              # greedy per-ingredient selection
    ├── procurement.py            # purchase quantity computation
    ├── line_item_builder.py      # matched + upsell line items
    ├── deadline.py               # tz-aware, business-hour deadlines
    ├── email_composer.py         # RFP body + subject rendering
    ├── email_sender.py           # aiosmtplib + Message-ID + Reply-To
    ├── reply_router.py           # subject + In-Reply-To routing
    ├── quote_parser.py           # OpenAI JSON-mode parser
    ├── quote_persistence.py      # upsert + validator + status update
    ├── quote_validator.py        # required-field check
    ├── followup_composer.py      # OpenAI follow-up email composer
    ├── imap_poller.py            # background IMAP loop
    └── recommendation.py         # scoring + winner picking + order plan

tests/                            # 69 tests, all unit-level (external APIs mocked)
scripts/
├── imap_debug.py                 # Diagnostic: counts and last-N subjects
└── imap_verify.py                # Diagnostic: regex-match against inbox
```

## Testing

```bash
.venv/bin/python -m pytest -q
```

69 tests pass. Coverage spans:

- Greedy distributor selection (set-cover correctness, tiebreaks)
- Category → radius mapping
- Distributor dedupe (place_id + normalized name+address)
- Cross-category merge order independence (`parallel_verified > parallel_fallback`,
  `google_places > parallel`)
- Procurement quantity math (window × buffer × unit rounding)
- Line item builder (matched, upsell, cross-category isolation, no duplicates)
- Deadline rounding (pre-9, post-17, weekend skip, exact 17:00, max-across-categories)
- Email composer subject format + grouping
- Quote parser coercion (complete, partial, blank-as-null, invalid JSON)
- Quote validator status decision matrix
- Reply router subject regex
- Recommendation scoring (price weighting, tie-breaks, weight normalization)
- Followup composer subject preservation

External APIs (Google, Parallel, OpenAI, SMTP, IMAP) are mocked in tests.

## Troubleshooting

### `Invalid address: GOOGLE_MAPS_API_KEY is not configured`

Either `.env` is missing the key, or the server was started before `.env` was
saved (settings are `@lru_cache`-d). Fix: paste the key, restart.

### `Places API (New) has not been used in project … or it is disabled`

You enabled the legacy "Places API" instead of "Places API (New)". They're
separate products. Enable the New one in Cloud Console → API Library.

### `Invalid circle.radius. Radius must be in the range of [0, 50000]`

Google's `circle.radius` cap. Already handled — radii > 50km automatically
fall back to a `rectangle` location bias circumscribing the desired circle.
This error shouldn't surface; if you see it, check that your local repo has
the rectangle-fallback code in `app/services/google_places.py`.

### Parallel `422 Request validation error`

`/v1/search` only accepts `objective` and `search_queries`. Don't add
`processor`, `max_results`, or `max_chars_per_result` to the body. The
current code sends just the two allowed fields.

### `/send-rfps` returns `rfps_failed > 0`

Check logs for `send failed for distributor=…: SMTP send failed: …`. Common
Gmail rejections:

- `535 Authentication failed` — wrong app password, or `SMTP_USER` ≠
  `SMTP_FROM_ADDRESS` and the From address isn't a verified Gmail alias
- Connection refused — Gmail occasionally rate-limits new app passwords;
  wait a few minutes

### `/poll-now` returns `{"fetched": 0}`

The poller uses `IMAP SEARCH SINCE <30 days ago>` + a Python regex on
`Subject:`. If `fetched=0`:

- IMAP not enabled in Gmail Settings → Forwarding and POP/IMAP
- `IMAP_USER` doesn't match the inbox where replies actually land (replies go
  to `SMTP_FROM_ADDRESS` per the `Reply-To:` header)
- All recent inbox mail is older than 30 days — widen the SINCE window in
  `app/services/imap_poller.py`

Run `python -m scripts.imap_verify` to confirm what the poller can see.

### `quote.status` stuck on `awaiting_followup` forever

`MAX_FOLLOWUPS_PER_QUOTE` (default 2) is the cap. After that many follow-ups,
the quote moves to `manual_review` and no further automated follow-ups fire.
You can `UPDATE pathway.quotes SET status='complete' WHERE …` manually after
filling fields by hand if needed.

### Server can't find `.env`

Settings load `.env` at an absolute path computed from `app/config.py`'s
location, so working directory shouldn't matter. If `len(google_maps_api_key)
== 0` despite a populated `.env`, run:

```bash
.venv/bin/python -c "from app.config import ENV_FILE; print(ENV_FILE, ENV_FILE.exists())"
```

The path printed must exist and contain your variables.

## Things not implemented (and why)

- **PDF attachments in replies.** Distributors who send PDFs are currently
  parsed from text body only. Out of scope for v1; would add `pypdf` + a
  per-attachment branch in `imap_poller._extract_text_body`.
- **`/ingest-reply` manual fallback endpoint.** The IMAP poller covers all
  reply ingestion. Manual ingestion can be replicated by sending a real
  email and calling `/poll-now`.
- **Currency conversion.** `total_estimated_cost` is summed in the most-quoted
  currency without FX. Mixed-currency quote sets aren't normalized.
- **Proactive deadline expiry sweep.** RFPs only expire when a reply
  arrives — no cron sweep flips them ahead of time. Add an `UPDATE … SET
  status='expired' WHERE status='sent' AND deadline_at < NOW()` if you need
  proactive expiry visible elsewhere.
- **Reply-poller backoff.** All errors are logged and the loop continues to
  the next 60s tick. No exponential backoff for sustained failures.

## License

This is internal tooling — no license declared. Don't redistribute without
checking with the maintainer.
