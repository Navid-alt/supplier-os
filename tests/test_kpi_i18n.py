"""English edition of the KPIs: the German payload and PDF stay exactly
what they were (byte-identical for lang='de' and for no lang at all),
'en' swaps labels, definitions, period labels and section titles, and
every number is the same in both editions."""

import io
import json
import re
from datetime import datetime, timezone

import pdfplumber
import pytest

from app.kpi import (
    DEFINITIONS,
    DEFINITIONS_EN,
    LABELS,
    LABELS_EN,
    PROVISIONAL,
    PROVISIONAL_NOTE,
    PROVISIONAL_NOTE_EN,
    Trail,
    all_time,
    check_lang,
    compute,
    localize,
    month_key,
    month_period,
    period_label,
)
from app.kpi_report import build_kpi_report, fmt, report_filename
from tests.test_kpi import (  # noqa: F401 — client is a fixture
    MARCH,
    NOW,
    _busy_trail,
    client,
    needs_db,
)

UTC = timezone.utc


def _pdf_text(pdf: bytes) -> str:
    with pdfplumber.open(io.BytesIO(pdf)) as document:
        return "\n".join(page.extract_text() or "" for page in document.pages)


# ---------------------------------------------------------- the payload

def test_german_payload_is_byte_identical_with_and_without_lang():
    trail = _busy_trail()
    plain = compute(trail, MARCH, now=NOW)
    german = compute(trail, MARCH, now=NOW, lang="de")
    assert json.dumps(plain, sort_keys=True) == json.dumps(german,
                                                           sort_keys=True)
    # the very same dictionaries, not translated copies
    assert german["labels"] is LABELS
    assert german["definitions"] is DEFINITIONS
    assert german["provisional_note"] == PROVISIONAL_NOTE
    assert german["period"]["label"] == "März 2026"
    assert localize(plain, "de") is plain


def test_english_edition_has_a_label_and_definition_for_every_key():
    assert set(LABELS_EN) == set(LABELS)
    assert set(DEFINITIONS_EN) == set(DEFINITIONS)
    data = compute(Trail(), MARCH, now=NOW, lang="en")
    keys = set(data["metrics"]) | set(data["details"])
    assert keys == set(DEFINITIONS_EN)
    assert set(data["labels"]) >= keys
    for key in keys:
        assert LABELS_EN[key] and LABELS_EN[key] != LABELS[key], key
        assert len(DEFINITIONS_EN[key]) > 20, key
        assert DEFINITIONS_EN[key] != DEFINITIONS[key], key
    for key in PROVISIONAL:
        assert PROVISIONAL_NOTE_EN in DEFINITIONS_EN[key]
        assert PROVISIONAL_NOTE not in DEFINITIONS_EN[key]
    assert data["provisional_note"] == PROVISIONAL_NOTE_EN
    assert data["provisional"] == list(PROVISIONAL)
    # no German umlaut survives in the English texts
    for text in list(LABELS_EN.values()) + list(DEFINITIONS_EN.values()):
        assert not re.search(r"[äöüÄÖÜß]", text), text


def test_english_edition_changes_text_only_never_a_number():
    trail = _busy_trail()
    german = compute(trail, MARCH, now=NOW)
    english = compute(trail, MARCH, now=NOW, lang="en")
    assert english["metrics"] == german["metrics"]
    assert english["targets"] == german["targets"]
    assert english["available_periods"] == german["available_periods"]
    assert english["computed_at"] == german["computed_at"]
    assert english["period"] == {**german["period"], "label": "March 2026"}
    for key, detail in german["details"].items():
        if key == "win_rate_trend":
            for de_entry, en_entry in zip(detail, english["details"][key], strict=True):
                assert {**en_entry, "label": de_entry["label"]} == de_entry
            continue
        if key == "followup_coverage":
            assert {**english["details"][key],
                    "erster_kundenkontakt_quelle":
                        detail["erster_kundenkontakt_quelle"]} == detail
            continue
        assert english["details"][key] == detail, key
    # the English trend carries English month names
    labels = [t["label"] for t in english["details"]["win_rate_trend"]]
    assert labels[-1] == "March 2026" and "April 2025" in labels
    # the first-touch source is the English word for the German fact
    assert english["details"]["followup_coverage"][
        "erster_kundenkontakt_quelle"] in ("cadence", "setting", "default")


def test_period_labels_and_language_validation():
    assert period_label("all") == "Gesamt"
    assert period_label("all", "en") == "All time"
    assert period_label("2026-03") == month_period("2026-03").label
    assert period_label("2026-12", "en") == "December 2026"
    assert check_lang(None) == "de" and check_lang(" EN ") == "en"
    with pytest.raises(ValueError):
        check_lang("fr")
    with pytest.raises(ValueError):
        compute(Trail(), MARCH, now=NOW, lang="xx")


# -------------------------------------------------------------- the PDF

def test_english_pdf_has_english_headings_and_identical_numbers():
    trail = _busy_trail()
    month = compute(trail, MARCH, now=NOW)
    overall = compute(trail, all_time(), now=NOW)
    german = build_kpi_report(month, overall)
    english = build_kpi_report(month, overall, lang="en")
    for pdf in (german, english):
        assert pdf.startswith(b"%PDF")
        assert len(re.findall(rb"/Type\s*/Page(?!s)", pdf)) == 1
    de_text, en_text = _pdf_text(german), _pdf_text(english)
    # the explicit 'de' renders the very same page (the PDF bytes carry a
    # creation timestamp, so the comparison is on the rendered text)
    assert _pdf_text(build_kpi_report(month, overall, lang="de")) == de_text
    for heading in ("KPI report — March 2026", "Metric", "All time",
                    "Target / status", "Accuracy per field",
                    "Win rate per month", "Definitions",
                    "Time-to-quote baseline:", "Draft without manual capture:",
                    LABELS_EN["inquiries_received"],
                    "Target >= 70 %", PROVISIONAL_NOTE_EN):
        assert heading in en_text, heading
    for german_only in ("Kennzahlen-Bericht", "Definitionen",
                        "Genauigkeit je Feld", "Gewinnquote je Monat",
                        "Ziel >= 70 %", PROVISIONAL_NOTE):
        assert german_only in de_text and german_only not in en_text, \
            german_only
    # the same rendered numbers in both editions: every numeric token of
    # the German page appears on the English page and vice versa
    def numbers(text):
        return sorted(
            token.rstrip(".,") for token in re.findall(r"\d[\d.,]*", text))
    assert numbers(de_text) == numbers(en_text)
    # one concrete money cell, rendered by the same formatter in both
    total = fmt("sent_value_eur", overall["metrics"]["sent_value_eur"])
    assert total.endswith(" €") and total in de_text and total in en_text
    assert "March 2026 (n=" in en_text and "März 2026 (n=" in de_text


def test_english_pdf_takes_its_language_from_the_call_not_the_payload():
    """An English report rendered from GERMAN payloads still reads
    English throughout — the period label is derived from the key."""
    trail = _busy_trail()
    month = compute(trail, MARCH, now=NOW, lang="en")
    overall = compute(trail, all_time(), now=NOW, lang="en")
    text = _pdf_text(build_kpi_report(month, overall, lang="de"))
    assert "Kennzahlen-Bericht — März 2026" in text
    assert "Definitionen" in text and "Definitions" not in text
    assert report_filename("2026-03") == "Kennzahlen_2026-03.pdf"
    assert report_filename("2026-03", "en") == "KPI_report_2026-03.pdf"
    with pytest.raises(ValueError):
        build_kpi_report(month, overall, lang="fr")


# -------------------------------------------------------------- the API

@needs_db
def test_api_lang_switch(client):  # noqa: F811 — imported pytest fixture
    key = month_key(datetime.now(UTC))
    plain = client.get(f"/kpis/metrics?period={key}")
    german = client.get(f"/kpis/metrics?period={key}&lang=de")
    english = client.get(f"/kpis/metrics?period={key}&lang=en")
    assert plain.status_code == german.status_code == english.status_code == 200
    # the German payload does not change when the parameter is spelled
    # out (computed_at is the only field that differs between two calls)
    plain_body, german_body, english_body = (
        plain.json(), german.json(), english.json())
    for body in (plain_body, german_body, english_body):
        assert body.pop("computed_at")
    assert plain_body == german_body
    assert plain_body["labels"] == LABELS
    assert english_body["labels"] == LABELS_EN
    assert english_body["definitions"] == DEFINITIONS_EN
    assert english_body["metrics"] == plain_body["metrics"]
    assert english_body["period"]["key"] == key
    assert client.get("/kpis/metrics?lang=fr").status_code == 422
    assert client.get("/kpis/metrics?lang=EN").json()["labels"] == LABELS_EN


@needs_db
def test_api_report_pdf_english(client):  # noqa: F811 — imported pytest fixture
    german = client.get("/kpis/report.pdf?month=2011-03")
    english = client.get("/kpis/report.pdf?month=2011-03&lang=en")
    assert german.status_code == english.status_code == 200
    assert english.headers["content-type"] == "application/pdf"
    assert "KPI_report_2011-03.pdf" in english.headers["content-disposition"]
    assert "Kennzahlen_2011-03.pdf" in german.headers["content-disposition"]
    text = _pdf_text(english.content)
    assert "KPI report — March 2011" in text and "Definitions" in text
    assert "Definitionen" not in text
    assert client.get("/kpis/report.pdf?lang=fr").status_code == 422
