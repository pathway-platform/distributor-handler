from app.services.reply_router import (
    SUBJECT_TAG_RE,
    _extract_distributor_id_from_subject,
    _normalize_msgid,
)


def test_subject_tag_regex_matches_canonical_format():
    m = SUBJECT_TAG_RE.search(
        "Re: [RFP-D42] Price Quote Request from Mario's (May 15, 5 PM)"
    )
    assert m is not None
    assert m.group(1) == "42"


def test_subject_tag_regex_no_false_positives_on_unrelated_mail():
    assert SUBJECT_TAG_RE.search("Your order is ready") is None
    assert SUBJECT_TAG_RE.search("[RFP] no number here") is None
    assert SUBJECT_TAG_RE.search("[RFP-DABC]") is None  # only digits accepted


def test_extract_distributor_id_handles_none_and_garbage():
    assert _extract_distributor_id_from_subject(None) is None
    assert _extract_distributor_id_from_subject("") is None
    assert _extract_distributor_id_from_subject("nothing here") is None
    assert _extract_distributor_id_from_subject("[RFP-D7] hi") == 7


def test_normalize_msgid_strips_brackets_and_whitespace():
    assert _normalize_msgid("<abc@host>") == "abc@host"
    assert _normalize_msgid("  <abc@host>  ") == "abc@host"
    assert _normalize_msgid("abc@host") == "abc@host"
