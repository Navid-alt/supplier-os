"""The output contract is the hard gate between the model and the
database — pin its edges. Pure unit tests, no DB, no network."""

import pytest

from app.extraction import (
    ExtractionInvalid,
    ExtractionResult,
    _parse_output,
)

GOOD = ('{"references_previous": false, "positions": [{"line_no": 1, '
        '"quantity": "6 Stk", "product_family": "kugelhahn", '
        '"specs": {"dn": "DN25"}, "confidence": {"dn": 0.9}}]}')


def test_valid_output_parses():
    result = _parse_output(GOOD)
    assert isinstance(result, ExtractionResult)
    assert result.positions[0].specs["dn"] == "DN25"


def test_markdown_fences_are_stripped():
    assert _parse_output(f"```json\n{GOOD}\n```").positions[0].line_no == 1
    assert _parse_output(f"```\n{GOOD}\n```").positions[0].line_no == 1


def test_non_json_is_a_failed_call():
    with pytest.raises(ExtractionInvalid, match="not JSON"):
        _parse_output("Gerne! Hier die Positionen: DN25...")


def test_unknown_spec_keys_rejected():
    bad = GOOD.replace('"dn": "DN25"', '"dn": "DN25", "farbe": "blau"')
    with pytest.raises(ExtractionInvalid, match="schema"):
        _parse_output(bad)


def test_unknown_family_rejected():
    with pytest.raises(ExtractionInvalid, match="schema"):
        _parse_output(GOOD.replace("kugelhahn", "schieber"))


def test_confidence_out_of_range_rejected():
    with pytest.raises(ExtractionInvalid, match="schema"):
        _parse_output(GOOD.replace("0.9", "1.7"))


def test_extra_toplevel_keys_rejected():
    bad = GOOD[:-1] + ', "kommentar": "gerne!"}'
    with pytest.raises(ExtractionInvalid, match="schema"):
        _parse_output(bad)


def test_trailing_prose_after_the_fence_does_not_discard_the_extraction():
    """kimi-k3 sometimes adds a courtesy sentence after the closing
    fence; the closing fence then sat mid-string, was not stripped, and
    a perfectly valid extraction failed the call as 'not JSON'."""
    fence = chr(96) * 3
    payload = ('{"positions": [{"line_no": 1, "quantity": "2 Stk", '
               '"product_family": "kugelhahn", "source_text": "2 Kugelhaehne", '
               '"specs": {"dn": "25"}, "confidence": {"dn": 0.95}}], '
               '"references_previous": false}')
    text = (fence + "json\n" + payload + "\n" + fence
            + "\nIch hoffe, das hilft Ihnen weiter!")
    result = _parse_output(text)
    assert result.positions[0].specs["dn"] == "25"


def test_a_repeated_line_number_is_a_failed_call():
    """line_no is a position's identity: the revision after a reviewer
    round updates positions BY it, so a second reading with the same
    number silently overwrote the first (the customer's other line
    vanished without a note). Every contract rejects it as a failed
    call, the way the unique constraint already failed the first pass."""
    second = GOOD.replace('"dn": "DN25"', '"dn": "DN50"')
    twice = GOOD[:-2] + ", " + second.split('"positions": [')[1][:-1] + "}"
    assert twice.count('"line_no": 1') == 2
    for version in (None, 3, 4):
        with pytest.raises(ExtractionInvalid, match="duplicate line_no"):
            _parse_output(twice, version)
    renumbered = GOOD[:-2] + ", " + second.split('"positions": [')[1][
        :-1].replace('"line_no": 1', '"line_no": 2') + "}"
    assert [p.line_no for p in _parse_output(renumbered, 4).positions] \
        == [1, 2]


# ------------------------------------------------ contract v4 (2026-09-25)

V4 = ('{"references_previous": false, "positions": [{"line_no": 1, '
      '"quantity": "4 Stk", "product_family": "absperrklappe", '
      '"specs": {"dn": "DN150", "temperatur": "max. 90 °C"}, '
      '"confidence": {"dn": 0.98, "temperatur": 0.95}}], '
      '"lieferadresse": {"text": "Industriestraße 14, 4600 Wels", '
      '"confidence": 0.93}}')


def test_v4_contract_accepts_temperature_and_address():
    from app.extraction import ExtractionResultV4
    result = _parse_output(V4, 4)
    assert isinstance(result, ExtractionResultV4)
    assert result.positions[0].specs["temperatur"] == "max. 90 °C"
    assert result.lieferadresse.text == "Industriestraße 14, 4600 Wels"
    assert result.lieferadresse.confidence == 0.93


def test_older_packs_keep_their_own_contract():
    """A v3 pack's output is held to the v3 schema: a temperatur key or
    an address from it is an unknown key — rejected as before."""
    for version in (None, 1, 2, 3):
        with pytest.raises(ExtractionInvalid, match="schema"):
            _parse_output(V4, version)
    no_address = V4.split(', "lieferadresse"')[0] + "}"
    with pytest.raises(ExtractionInvalid, match="schema"):
        _parse_output(no_address, 3)          # temperatur alone, too


def test_v4_still_rejects_unknown_keys():
    for bad in (
            V4.replace('"temperatur": "max. 90 °C"',
                       '"temperatur": "max. 90 °C", "druck": "16 bar"'),
            V4.replace('"confidence": 0.93', '"confidence": 0.93, '
                                             '"plz": "4600"'),
            V4.replace('"references_previous": false',
                       '"references_previous": false, "sprache": "de"'),
            V4.replace('"confidence": 0.93}', '"confidence": 1.4}'),
            V4.replace('{"text": "Industriestraße 14, 4600 Wels", '
                       '"confidence": 0.93}', '{"text": ""}'),
    ):
        with pytest.raises(ExtractionInvalid, match="schema"):
            _parse_output(bad, 4)


def test_v4_address_is_optional():
    result = _parse_output(V4.split(', "lieferadresse"')[0] + "}", 4)
    assert result.lieferadresse is None
    assert _parse_output(V4.replace(
        '{"text": "Industriestraße 14, 4600 Wels", "confidence": 0.93}',
        "null"), 4).lieferadresse is None
