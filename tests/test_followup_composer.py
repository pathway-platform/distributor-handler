from app.services.followup_composer import followup_subject


def test_followup_subject_prepends_re_when_missing():
    out = followup_subject("[RFP-D42] Price Quote Request from Mario's (May 15, 5 PM)")
    assert out.startswith("Re: ")
    assert "[RFP-D42]" in out


def test_followup_subject_does_not_double_prefix_re():
    out = followup_subject("Re: [RFP-D42] Price Quote Request")
    assert out.lower().count("re:") == 1


def test_followup_subject_preserves_distributor_routing_tag():
    """The whole point — the [RFP-Dxx] tag must survive so routing still works."""
    out = followup_subject("[RFP-D7] Anything")
    assert "[RFP-D7]" in out
