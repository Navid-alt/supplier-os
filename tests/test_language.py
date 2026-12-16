"""Deterministic language detection (M1): de/en/other by stopword
scoring, 'other' only on positive evidence, short or mixed text keeps
'de' unsure. Pure — no DB."""

from app.language import detect_language


def test_german_inquiry_is_sure_german():
    guess = detect_language(
        "Sehr geehrte Damen und Herren,\n\nbitte um Angebot für 20 Stk "
        "Absperrklappen DN50 PN16, Lieferung bis KW 32.\n\n"
        "Mit freundlichen Grüßen\nH. Pichler")
    assert (guess.code, guess.sure) == ("de", True)
    assert guess.flag is None


def test_english_inquiry_is_flagged():
    guess = detect_language(
        "Dear Sir or Madam,\n\nplease send us a quotation for the "
        "following items: 20 pcs butterfly valve DN50 PN16, delivery to "
        "Vienna.\n\nBest regards\nJohn Smith")
    assert (guess.code, guess.sure) == ("en", True)
    assert guess.flag == "Anfrage auf Englisch — Kundenausgabe auf Englisch"


def test_short_or_list_like_text_keeps_de_unsure():
    for text in ("20 Stk DN50", "Kugelhahn DN50 PN16 Messing IG 20x",
                 "", None, "RFQ"):
        guess = detect_language(text)
        assert (guess.code, guess.sure) == ("de", False), text
        assert guess.flag is None


def test_other_language_needs_positive_evidence():
    italian = detect_language(
        "Buongiorno, con la presente vi chiediamo una offerta per 20 "
        "pezzi di valvole DN50. Grazie, cordiali saluti")
    assert (italian.code, italian.sure, italian.detected) == \
        ("other", True, "it")
    assert italian.flag == "Anfrage nicht auf Deutsch — Kundenausgabe auf Deutsch"


def test_english_legal_footer_does_not_outvote_german_body():
    """The classic false vote: a short German inquiry above a long
    English confidentiality notice."""
    text = (
        "Hallo, bitte um Angebot für 5 Stk Kugelhahn DN25, danke!\n\n"
        "LG Meier\n\n"
        "This e-mail and any attachments are confidential and may be "
        "privileged. If you are not the intended recipient, please notify "
        "the sender and delete this message. Any use of it by anyone "
        "other than the intended recipient is not permitted and may be "
        "unlawful. We have taken precautions but cannot accept any "
        "liability for viruses.")
    guess = detect_language(text)
    assert guess.code == "de"


def test_mixed_evidence_stays_unsure():
    guess = detect_language("please Angebot for the Klappe bitte und the "
                            "delivery mit KW")
    assert guess.sure is False and guess.code == "de"
