"""Drift guard: every alert kind the backend emits has a German label in
the UI renderer. The review page used to render every non-margin alert as
'Rabatt X% über Y%', so a rule_not_evaluated alert read 'Rabatt
undefined% über undefined%'. Parsing the TS map keeps new kinds from
slipping through without a label. Pure file scan, no DB."""

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent
RENDERER = ROOT / "ui" / "src" / "components" / "alertText.ts"
KIND_RE = re.compile(r"""["']kind["']\s*:\s*["']([a-z0-9_]+)["']""")


def emitted_kinds() -> set:
    kinds = set()
    for path in (ROOT / "app").rglob("*.py"):
        kinds.update(KIND_RE.findall(path.read_text(encoding="utf-8")))
    return kinds


def labelled_kinds() -> set:
    text = RENDERER.read_text(encoding="utf-8")
    block = text.split("export const ALERT_TEXT", 1)[1].split("\n};", 1)[0]
    return set(re.findall(r"^\s{2}([a-z0-9_]+):", block, re.M))


def test_every_emitted_alert_kind_has_a_ui_label():
    emitted = emitted_kinds()
    # the scan must actually see the known emitters, or it guards nothing
    assert {"margin_floor", "discount_anomaly", "discount_history",
            "rule_not_evaluated", "quantity_missing",
            "list_price_missing"} <= emitted
    missing = emitted - labelled_kinds()
    assert not missing, f"alert kinds without a UI label: {sorted(missing)}"


def test_renderer_has_a_generic_fallback():
    text = RENDERER.read_text(encoding="utf-8")
    assert "export function alertText" in text
    assert "Prüfhinweis" in text           # unknown kinds never 'undefined'


def english_kinds() -> set:
    text = RENDERER.read_text(encoding="utf-8")
    block = text.split("export const ALERT_TEXT_EN", 1)[1].split("\n};", 1)[0]
    return set(re.findall(r"^\s{2}([a-z0-9_]+):", block, re.M))


def test_english_map_covers_exactly_the_german_kinds():
    """The English edition renders the same alert kinds: a kind labelled
    only in German would fall back to 'Check note (kind)' in English, one
    labelled only in English would be a dead entry."""
    assert english_kinds() == labelled_kinds()
    # the German map stays the product's default: it is the FIRST map in
    # the file, so the German scan above keeps reading it, not the twin
    text = RENDERER.read_text(encoding="utf-8")
    assert text.index("export const ALERT_TEXT:") < text.index(
        "export const ALERT_TEXT_EN")


def test_computed_reminder_kinds_have_a_ui_label():
    """The literal scan cannot see f"frist_t{n}" — pin those by the
    thresholds the reminder module actually uses."""
    from app.tenders.reminders import THRESHOLDS
    labelled = labelled_kinds()
    for days in THRESHOLDS:
        assert f"frist_t{days}" in labelled, days
