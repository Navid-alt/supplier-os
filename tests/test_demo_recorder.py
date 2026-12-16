"""demo/record_video.py and demo/screenshots.py — the English edition
switches (--ui / --data / --lang): the German take renders byte-identical
to before, the English combinations say the honest thing about the
interface, the demo CLI is called with --lang only for the English data
set, and the screenshot check tells interface leftovers from data.

Playwright is not part of the product's requirements (the recorder has
its own venv), so the modules are imported with a stub when it is
absent; nothing here opens a browser."""

import argparse
import importlib
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def modules():
    if "playwright.async_api" not in sys.modules:
        try:
            importlib.import_module("playwright.async_api")
        except ImportError:
            pw = types.ModuleType("playwright")
            api = types.ModuleType("playwright.async_api")
            api.TimeoutError = type("TimeoutError", (Exception,), {})
            api.async_playwright = None
            pw.async_api = api
            sys.modules["playwright"] = pw
            sys.modules["playwright.async_api"] = api
    sys.path.insert(0, str(ROOT / "demo"))
    try:
        rv = importlib.import_module("record_video")
        shots = importlib.import_module("screenshots")
    finally:
        sys.path.remove(str(ROOT / "demo"))
    return rv, shots


# ------------------------------------------------------------- cards

GERMAN_INTRO = (
    "<h1>Supplier OS</h1>"
    "<p>Vom unübersichtlichen Anfrage-Posteingang zum prüfbaren "
    "Angebotsentwurf — für den technischen Großhandel (Armaturen).</p>"
    "<p>Ein Mensch gibt alles frei, was das Haus verlässt.</p>"
    "<p class='small'>Demo mit fiktiven Firmen, Personen und Nachweisen. "
    "Die Ausschreibungen sind echte öffentliche Bekanntmachungen (TED).</p>")


def test_german_take_renders_the_intro_card_exactly_as_before(modules):
    rv, _ = modules
    card = rv.title_card("de", "intro")
    assert GERMAN_INTRO in card and 'lang="de"' in card
    assert card == rv.title_card("de", "intro", "de")
    assert "{interface}" not in card and "{body}" not in card
    # the English captions on the German interface keep their sentence
    en_de = rv.title_card("en", "intro", "de")
    assert ("The interface is in German — the product is built for "
            "Germany, Austria and Switzerland. The tenders are real") in en_de
    assert 'lang="en"' in en_de


def test_english_interface_card_is_honest_about_the_default_language(modules):
    rv, _ = modules
    en_en = rv.title_card("en", "intro", "en")
    assert "German is the product's default language; shown here in English." in en_en
    assert "interface is in German" not in en_en
    de_en = rv.title_card("de", "intro", "en")
    assert "Deutsch ist die Standardsprache des Produkts" in de_en
    for lang in ("de", "en"):
        for ui in ("de", "en"):
            for which in ("intro", "outro"):
                assert "{interface}" not in rv.title_card(lang, which, ui)
    assert rv.title_card("en", "outro", "en") == rv.title_card("en", "outro", "de")


# ---------------------------------------------------------- captions

def test_captions_follow_the_data_set_where_the_storyline_differs(modules):
    rv, _ = modules
    line = "Englische Anfrage erkannt."
    assert rv.translate(line, "de") == line
    assert rv.translate(line, "de", "de") == line
    assert rv.translate(line, "en", "de") == "English inquiry detected."
    assert rv.translate(line, "de", "en") == "Deutsche Anfrage erkannt."
    assert rv.translate(line, "en", "en") == "German inquiry detected."
    second = ("Nachfassen nach Plan: intern erinnern, Kundenmail erst nach "
              "Freigabe.")
    assert rv.translate(second, "en", "en") == \
        "Follow-ups go out in the customer's language."
    # a line without an override translates as before, in both data sets
    plain = "Messbar statt gefühlt."
    assert rv.translate(plain, "en", "en") == rv.translate(plain, "en", "de") \
        == "Measured, not guessed."
    assert rv.translate("", "en", "en") == ""
    with pytest.raises(SystemExit):
        rv.translate("Diese Zeile gibt es nicht.", "en")
    assert rv.DATA_CAPTIONS["en"][line]["en"] == "German inquiry detected."


# ----------------------------------------------------------- options

def test_edition_defaults_follow_data_then_ui(modules):
    rv, _ = modules

    def resolved(**given):
        ap = argparse.ArgumentParser()
        rv.add_edition_options(ap)
        args = ap.parse_args([f"--{k}={v}" for k, v in given.items()])
        rv.resolve_edition(args)
        return (args.ui, args.data, args.lang)

    assert resolved() == ("de", "de", "de")                # the German demo
    assert resolved(data="en") == ("en", "en", "en")       # English edition
    assert resolved(ui="en") == ("en", "de", "en")         # English UI on German data
    assert resolved(ui="de", data="en") == ("de", "en", "de")
    assert resolved(lang="en") == ("de", "de", "en")       # captions only
    assert resolved(ui="en", lang="de") == ("en", "de", "de")
    with pytest.raises(SystemExit):
        resolved(ui="fr")


def test_demo_cli_gets_lang_only_for_the_english_data_set(modules):
    rv, _ = modules
    german = rv.demo_command("status", "--json")
    assert german == ["docker", "compose", "exec", "-T", "api", "python",
                      "-m", "scripts.demo", "status", "--json"]
    assert german == rv.demo_command("status", "--json", data="de")
    english = rv.demo_command("reply", data="en", recorded=True)
    assert english == ["docker", "compose", "exec", "-T", *rv.RECORDED,
                       "api", "python", "-m", "scripts.demo", "--lang", "en",
                       "reply"]
    assert english.index("--lang") < english.index("reply")
    assert rv.reset_hint("de") == "'Demo starten.cmd' reset"
    assert rv.reset_hint("en") == "'Demo starten (EN).cmd' reset"
    assert rv.LOCALES == {"de": "de-AT", "en": "en-GB"}


def test_main_tender_prefers_the_story_role_and_falls_back(modules):
    rv, _ = modules
    state = {"tender": [{"id": "a", "rolle": "Nebenbeispiel"},
                        {"id": "b", "rolle": "Hauptbeispiel — enercity"}]}
    assert rv.main_tender(state)["id"] == "b"
    assert rv.main_tender({"tender": [{"id": "x"}]})["id"] == "x"
    with pytest.raises(SystemExit):
        rv.main_tender({"tender": []})


# ------------------------------------------------------- screenshots

def test_screenshot_scenes_are_the_fifteen_moments(modules):
    _, shots = modules
    assert len(shots.SCENES) == 15
    assert len(set(shots.SCENES)) == 15
    assert [s[:2] for s in shots.SCENES] == [f"{i:02d}" for i in range(1, 16)]
    assert shots.SCENES[0] == "01_inbox"
    assert shots.SCENES[-1] == "15_quote_pdf"
    assert "12_tender_nachweis_check" in shots.SCENES
    assert "14_outbox" in shots.SCENES
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--only")
    ap.add_argument("--check", action="store_true")
    rv, _ = modules
    rv.add_edition_options(ap)
    args = ap.parse_args(["--out", "x", "--ui", "en", "--data", "en", "--check"])
    rv.resolve_edition(args)
    assert (args.ui, args.data, args.lang, args.check) == ("en", "en", "en", True)


def test_check_tells_interface_leftovers_from_data(modules):
    _, shots = modules

    def kind(text, data=False):
        return shots.classify({"text": text, "data": data})

    # interface strings that still read German
    assert kind("Zur Prüfung") == "ui"
    assert kind("Freigeben & senden") == "ui"
    assert kind("Rabattgruppe AKE ersetzt Stammrabatt") == "ui"
    assert kind("[placeholder] z. B. Rückruf Hr. Meier: PN16") == "ui"
    assert kind("Nachfassen fällig (") == "ui"
    # English, codes, numbers, money, dates, addresses: not leftovers
    assert kind("Approve & send") is None
    assert kind("AK-100-16-GGG40") is None
    assert kind("KH-25-40-14408") is None
    assert kind("DN 150") is None and kind("PN16") is None
    assert kind("1.4408") is None
    assert kind("€ 8.397,00") is None
    assert kind("27.09.26, 12:00") is None
    assert kind("vertrieb@alpenarmatur.example.at") is None
    assert kind("http://localhost:8000/x") is None
    assert kind("·") is None and kind("") is None
    # data: inside a data container, or made of catalog / company names
    assert kind("Anfrage Absperrklappen Hallenbad Sonnwald", data=True) == "data"
    assert kind("Absperrklappe DN100 PN16 Sphäroguss") == "data"
    assert kind("Kugelhahn DN25 PN40 Edelstahl") == "data"
    assert kind("DEMO – fiktiv") == "data"
    assert kind("Rabattgruppe AKE") == "data"
    # a company name does not read German at all: nothing to report
    assert kind("Alpenarmatur Handels GmbH (DEMO)") is None
    # the same words in a sentence are a backend phrase the interface
    # should translate — reported, not hidden behind the catalog words
    assert kind("Kugelhahn DN 150 mit Innengewinde?") == "ui"
    # the data selectors name real data regions, never the whole page
    for testid in ("original-inquiry", "review-subject", "tender-row",
                   "nachweis-entry"):
        assert f"[data-testid={testid}]" in shots.DATA_SELECTORS
    assert "inbox-row" not in shots.DATA_SELECTORS
    assert "body" not in shots.DATA_SELECTORS.split(", ")


def test_check_report_counts_interface_leftovers_and_fails_on_them(
        modules, tmp_path, capsys):
    _, shots = modules
    shooter = shots.Shooter(page=None, out=tmp_path, only=None, check=True)
    shooter.switch_ok = True
    collected = {"lang": "en", "stored": "en", "items": [
        {"text": "Inbox", "data": False},
        {"text": "Zur Prüfung", "data": False},
        {"text": "Anfrage Absperrklappen Hallenbad", "data": True},
    ]}
    line = shooter._check("01_inbox", collected)
    assert "1 interface leftover(s)" in line and "1 German data string(s)" in line
    assert shots.report(shooter, tmp_path) == 1
    out = capsys.readouterr().out
    assert "Zur Prüfung" in out and "01_inbox" in out
    assert (tmp_path / "leftovers.json").exists()
    clean = shots.Shooter(page=None, out=tmp_path, only=None, check=True)
    clean.switch_ok = False
    clean._check("13_kpis", {"lang": "de", "stored": "", "items": []})
    assert shots.report(clean, tmp_path) == 0
    assert "did not switch to English" in capsys.readouterr().out


def test_switch_state_is_read_from_the_first_page(modules, tmp_path):
    _, shots = modules
    shooter = shots.Shooter(page=None, out=tmp_path, only={"01"}, check=True)
    assert shooter.wanted("01_inbox") and not shooter.wanted("02_review_clean_inquiry")
    assert shooter.switch_ok is None
    shooter._check("01_inbox", {"lang": "de", "items": []})
    assert shooter.switch_ok is False
    shooter._check("02_review_clean_inquiry", {"lang": "en", "items": []})
    assert shooter.switch_ok is False          # judged once, on the first page
