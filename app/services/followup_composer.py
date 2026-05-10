"""Compose a follow-up email asking only for the fields the quote is missing.

Subject is `Re: ` + the original RFP subject so the [RFP-D{id}] tag stays
intact for the next round of routing.
"""

from __future__ import annotations

import logging

from openai import OpenAI

from app.config import get_settings
from app.services.quote_validator import ValidationOutcome


logger = logging.getLogger(__name__)


class FollowupComposeError(Exception):
    pass


_SYSTEM_PROMPT = """\
You are drafting a SHORT, polite follow-up email from a restaurant procurement
team to a food distributor. The distributor sent a price quote that is missing
specific fields. Ask ONLY for the missing fields, in plain readable English.

Rules:
- Address the distributor by name.
- Reference the original quote (don't ask them to start over).
- Be specific: list each missing field per ingredient, briefly.
- Keep it under ~150 words.
- End with a single thank-you line and the restaurant name.
- Do NOT include a subject line — only the body. The harness adds the subject.
- Do NOT include placeholders like [name] — use the values provided.
- Do NOT invent prices or terms.
"""


def compose_followup_body(
    *,
    distributor_name: str,
    restaurant_name: str,
    restaurant_email: str,
    outcome: ValidationOutcome,
) -> str:
    settings = get_settings()
    if not settings.openai_api_key:
        raise FollowupComposeError("OPENAI_API_KEY is not configured")

    user_msg = (
        f"Distributor name: {distributor_name}\n"
        f"Restaurant name: {restaurant_name}\n"
        f"Reply-to email: {restaurant_email}\n\n"
        f"Quote-level missing fields: {outcome.missing_quote_fields or 'none'}\n"
        f"Per-ingredient missing fields:\n"
    )
    if outcome.missing_line_item_fields:
        for name, fields in outcome.missing_line_item_fields.items():
            user_msg += f"  • {name}: {', '.join(fields)}\n"
    else:
        user_msg += "  (none)\n"

    client = OpenAI(api_key=settings.openai_api_key)
    try:
        resp = client.chat.completions.create(
            model=settings.openai_model,
            messages=[
                {"role": "system", "content": _SYSTEM_PROMPT},
                {"role": "user", "content": user_msg},
            ],
            temperature=0.3,
        )
    except Exception as e:  # noqa: BLE001
        raise FollowupComposeError(f"OpenAI call failed: {e}") from e

    body = resp.choices[0].message.content or ""
    return body.strip()


def followup_subject(original_subject: str) -> str:
    """Prepend 'Re: ' once. Preserves the [RFP-D{id}] tag so routing still works."""
    if original_subject.lower().startswith("re:"):
        return original_subject
    return f"Re: {original_subject}"
