"""Clean product screenshots from the RUNNING demo (docs/DEMO.md): the 15
demo moments at 1920x1080, no caption overlay, no pointer, no focus
outline — for documentation and demos. Nothing is mocked:
every image is the real interface on the demo data. The scenes are
read-only (no approval click), so the data set survives a pass.

    .venv-video\\Scripts\\python demo/screenshots.py --out shots/de
    .venv-video\\Scripts\\python demo/screenshots.py --ui en --data en --out shots/en --check

    --ui de|en    interface language (?lang= persisted in the browser)
    --data de|en  which demo data set is loaded ('python -m scripts.demo
                  [--lang en] reset|run|tender' beforehand)
    --out DIR     output directory (created; files 01_inbox.png … 15_quote_pdf.png)
    --only 03,12  only these scenes (two-digit numbers)
    --check       after each screenshot, collect the page's visible text and
                  list what still LOOKS German on an English interface
                  (umlauts/ß or German function words), so leftovers are
                  visible. Article codes, numbers, addresses and the data
                  itself (customer mails, subjects, real tender notices,
                  criteria quotes) are reported separately or skipped —
                  they are not interface strings. Writes DIR/leftovers.json.

Tooling and login helpers are shared with demo/record_video.py (same
venv: demo/requirements-video.txt, installed Chrome).
"""

import argparse
import asyncio
import json
import pathlib
import re
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import record_video as rv  # noqa: E402  (login, ids, selectors)

# the 15 moments, in the order of the pack; names double as file names
SCENES = (
    "01_inbox", "02_review_clean_inquiry", "03_review_match_reasoning",
    "04_temperature_exclusion", "05_price_alerts_margin_floor",
    "06_discount_history_alert", "07_article_number_typo_proposal",
    "08_forwarded_inquiry_order_proposal", "09_clarification_draft",
    "10_photo_ocr_gap_list", "11_tender_radar_list",
    "12_tender_nachweis_check", "13_kpis", "14_outbox", "15_quote_pdf",
)

# Visible text nodes with the nearest data container (by data-testid) —
# customer data, mail bodies and real notices are data, not interface
# strings; the check reports them apart from the interface leftovers.
COLLECT_JS = r"""
(dataSelectors) => {
  const out = [];
  const seen = new Set();
  const visible = el => {
    if (!el.getClientRects().length) return false;
    const cs = getComputedStyle(el);
    return cs.visibility !== 'hidden' && cs.display !== 'none';
  };
  const add = (text, el) => {
    const t = text.replace(/\s+/g, ' ').trim();
    if (!t) return;
    const container = el.closest(dataSelectors);
    const key = (container ? 'D' : 'U') + t;
    if (seen.has(key)) return;
    seen.add(key);
    out.push({text: t, data: !!container});
  };
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  let node;
  while ((node = walker.nextNode())) {
    const el = node.parentElement;
    if (!el || ['SCRIPT', 'STYLE', 'NOSCRIPT'].includes(el.tagName)) continue;
    if (!visible(el)) continue;
    add(node.nodeValue, el);
  }
  document.querySelectorAll('input[placeholder],textarea[placeholder]')
    .forEach(e => add('[placeholder] ' + e.placeholder, e));
  document.querySelectorAll('[title]').forEach(e => add('[title] ' + e.title, e));
  document.querySelectorAll('option').forEach(e => add(e.textContent, e));
  return {items: out, lang: document.documentElement.lang || '',
          stored: (() => { try { return localStorage.getItem('lang') || ''; } catch (e) { return ''; } })()};
}
"""

# Elements whose text is DATA: the customer's mail and subject, the
# delivery address, mail bodies (drafts in the customer's language, sent
# mails), the real tender notices (title, buyer) and their criteria
# quotes. Kept narrow on purpose: status labels, buttons and the
# backend's reasoning phrases stay under the check (they are translated
# by the interface), even where they sit next to data. The check is
# meant for the English data set — on the German one every customer
# subject in the inbox would read as a leftover.
DATA_SELECTORS = ", ".join(f"[data-testid={t}]" for t in (
    "original-inquiry", "review-subject", "delivery-address",
    "tender-row", "nachweis-entry",
)) + ", pre, blockquote"

# what reads German: umlauts, ß, or a frequent German function word /
# interface word standing alone (word-bounded). Words the English
# interface uses as well (Status, Position, Definition, Tag, Intern)
# are left out on purpose — they would read as leftovers on every page.
GERMAN_HINT = re.compile(
    r"[äöüÄÖÜß]|\b(und|oder|nicht|mit|für|von|bei|nach|noch|wird|werden|"
    r"ist|sind|das|der|die|des|dem|den|ein|eine|einer|eines|zum|zur|auf|"
    r"aus|über|unter|ohne|alle|keine|wurde|bitte|jetzt|heute|neu|"
    r"Anfrage|Anfragen|Angebot|Angebote|Vorgang|Vorgänge|Kunde|Kunden|"
    r"Kundin|Prüfung|Frist|Fristen|Nachweis|Nachweise|Freigabe|Freigeben|"
    r"freigeben|senden|Senden|gesendet|Versendet|versendet|Rückfrage|"
    r"Rückfragen|Eingang|Entwurf|Entwürfe|Hinweis|Hinweise|Zuordnung|"
    r"zugeordnet|Kandidat|Kandidaten|Auswahl|Vorschlag|Bestellung|Preis|"
    r"Preise|Menge|Stk|Stück|Werkstoff|Anschluss|Druckstufe|Lieferadresse|"
    r"Liefertermin|Lieferung|Zeitraum|Kennzahl|Kennzahlen|Ausschreibung|"
    r"Ausschreibungen|Verfahren|Postausgang|Posteingang|Abmelden|Anmelden|"
    r"Aktualisieren|Bearbeiten|Speichern|Abbrechen|Ablehnen|Verwerfen|"
    r"Erinnerung|Eskalation|Erledigt|Nachfassen|Verloren|Gewonnen|"
    r"Betreff|Absender|Antwort|Sprache|Zur|Wert|prüfen|offen|fehlt|"
    r"gedeckt|beschaffbar|unklar|netto|Netto|Summe|Gesamt|"
    # the backend's reasoning vocabulary (pricing, matching, verdicts):
    # translated by the interface's phrase rules, so a leftover here
    # means a rule is missing
    r"ersetzt|Rabatt|Rabatte|Stammrabatt|Rabattgruppe|Marge|Mindestmarge|"
    r"Aufschlag|Zuschlag|Staffel|Mengenstaffel|Listenpreis|Einkaufspreis|"
    r"Kondition|Konditionen|Regel|Regeln|passt|deckt|einzige|Treffer|"
    r"Ausschluss|ausgeschlossen|Tippfehler|Zahlendreher|Artikelnummer|"
    r"Katalog|Bestand|abgelaufen|erkannt|weitergeleitet|Weiterleitung|"
    r"Bezug|Historie|zuletzt|aktuell|Alarm|Alarme|Warnung|Fehler|"
    # valve vocabulary: German in a sentence is a leftover, alone with
    # codes it is a catalog name (DATA_WORD decides)
    r"Kugelhahn|Kugelhähne|Absperrklappe|Absperrklappen|Edelstahl|"
    r"Sphäroguss|Zwischenflansch|Innengewinde|Außengewinde|Flansch|"
    r"Gehäuse|fiktiv)\b")

# never interface strings: article numbers, DN/PN/material codes, bare
# numbers, money, dates, times, addresses, URLs, single characters
KEEP = re.compile(
    r"^(?:\[(?:placeholder|title)\] )?(?:"
    r"[A-Z]{1,4}-\d[\w./-]*|DN ?\d+|PN ?\d+|GGG ?[\d.]+|EN-[A-Z]{2,4}-?[\d-]+|"
    r"1\.\d{4}|[\d.,:/ %€–—+-]*|[\w.+-]+@[\w.-]+|https?://\S+|"
    r"\d{1,2}\.\d{1,2}\.\d{2,4}(?:, \d{1,2}:\d{2})?|.{0,1}"
    r")$")

# German words that are names in the data (valve families, catalog
# names, the fictional company): a string made ONLY of these, codes and
# numbers is data — "Absperrklappe DN100 PN16 Sphäroguss" is a product
DATA_WORD = re.compile(
    r"^(?:Absperrklappe|Absperrklappen|Kugelhahn|Kugelhähne|Sphäroguss|"
    r"Edelstahl|Zwischenflansch|Zwischenflanschausführung|Innengewinde|"
    r"Außengewinde|Flansch|Flanschausführung|Gehäuse|Alpenarmatur|Handels|"
    r"GmbH|\(DEMO\)|DEMO|fiktiv|Stammrabatt|Rabattgruppe|[A-Z]{2,4}|"
    r"[\d.,:/%€–—+()-]+)$")


def is_data_string(bare: str) -> bool:
    tokens = bare.split()
    return bool(tokens) and all(DATA_WORD.match(t) or KEEP.match(t)
                                for t in tokens)


def classify(item: dict) -> str | None:
    """'ui' for an interface leftover, 'data' for German text inside a
    data container or made of data words, None when it does not read
    German at all (or is a code/number/address)."""
    text = item["text"]
    bare = re.sub(r"^\[(?:placeholder|title)\] ", "", text)
    if KEEP.match(text) or not GERMAN_HINT.search(bare):
        return None
    if item["data"] or is_data_string(bare):
        return "data"
    return "ui"


class Shooter:
    def __init__(self, page, out: pathlib.Path, only: set[str] | None,
                 check: bool):
        self.page = page
        self.out = out
        self.only = only
        self.check = check
        self.leftovers: dict[str, dict[str, list[str]]] = {}
        self.taken: list[str] = []
        self.switch_ok: bool | None = None

    def wanted(self, name: str) -> bool:
        return self.only is None or name[:2] in self.only

    async def go(self, url: str):
        await self.page.goto(url, wait_until="networkidle")
        await self.page.wait_for_timeout(400)

    async def shot(self, name: str, *, scroll_to=None, expand=None,
                   settle: int = 900):
        if expand is not None:
            await rv.expand_card(self.page, expand)
        if scroll_to is not None:
            try:
                await scroll_to.wait_for(state="visible", timeout=8000)
                await scroll_to.evaluate(
                    "el => el.scrollIntoView({block:'center'})")
            except Exception:
                print(f"  {name}: element to scroll to is missing — full "
                      f"page top instead")
        await self.page.wait_for_timeout(settle)
        await self.page.screenshot(path=str(self.out / f"{name}.png"))
        self.taken.append(name)
        line = f"shot {name}"
        if self.check:
            line += self._check(name, await self.page.evaluate(
                COLLECT_JS, DATA_SELECTORS))
        print(line)

    def _check(self, name: str, collected: dict) -> str:
        if self.switch_ok is None:
            # the switch is active when the document says so; a page
            # served by an interface without the language layer answers
            # 'de' (or nothing) and every string would be a leftover
            self.switch_ok = collected.get("lang") == "en"
        buckets: dict[str, list[str]] = {"ui": [], "data": []}
        for item in collected["items"]:
            kind = classify(item)
            if kind:
                buckets[kind].append(item["text"])
        self.leftovers[name] = buckets
        return (f": {len(buckets['ui'])} interface leftover(s), "
                f"{len(buckets['data'])} German data string(s)")


async def scenes(shooter: Shooter, base: str, inq: dict, tender: dict):
    """The 15 moments. Read-only: nothing is approved or edited."""
    page, go, shot, wanted = (shooter.page, shooter.go, shooter.shot,
                              shooter.wanted)

    if wanted("01_inbox"):
        await go(base + "/")
        await rv.tid(page, "inbox-row").first.wait_for()
        await shot("01_inbox")

    if wanted("02_review_clean_inquiry") or wanted("03_review_match_reasoning"):
        await go(f"{base}/inquiries/{inq['01']}")
        await rv.tid(page, "review-subject").wait_for()
        if wanted("02_review_clean_inquiry"):
            await shot("02_review_clean_inquiry")
        if wanted("03_review_match_reasoning"):
            card = rv.tid(page, "position-card", line_no=1)
            await shot("03_review_match_reasoning", expand=card,
                       scroll_to=card.locator(
                           "[data-testid=candidate][data-chosen=true]").first)

    if wanted("04_temperature_exclusion"):
        await go(f"{base}/inquiries/{inq['03']}")
        card = rv.tid(page, "position-card", line_no=2)
        await shot("04_temperature_exclusion", expand=card,
                   scroll_to=card.locator(
                       "[data-testid=candidate][data-layer=ausgeschlossen]").first)

    if wanted("05_price_alerts_margin_floor"):
        await go(f"{base}/inquiries/{inq['05']}")
        await shot("05_price_alerts_margin_floor",
                   scroll_to=rv.tid(page, "position-card", line_no=1)
                   .locator("[data-testid=price-details]").first)

    if wanted("06_discount_history_alert"):
        await go(f"{base}/inquiries/{inq['06']}")
        await shot("06_discount_history_alert",
                   scroll_to=rv.tid(page, "position-card", line_no=1)
                   .locator("[data-testid=price-details]").first)

    if wanted("07_article_number_typo_proposal"):
        await go(f"{base}/inquiries/{inq['08']}")
        card = rv.tid(page, "position-card", line_no=2)
        await shot("07_article_number_typo_proposal", expand=card,
                   scroll_to=card)

    if wanted("08_forwarded_inquiry_order_proposal"):
        await go(f"{base}/inquiries/{inq['09']}")
        await shot("08_forwarded_inquiry_order_proposal",
                   scroll_to=rv.tid(page, "reply-proposal"))

    if wanted("09_clarification_draft"):
        await go(f"{base}/inquiries/{inq['12']}")
        await shot("09_clarification_draft",
                   scroll_to=rv.tid(page, "clarification", status="draft").first)

    if wanted("10_photo_ocr_gap_list"):
        await go(f"{base}/inquiries/{inq['04']}")
        await shot("10_photo_ocr_gap_list", scroll_to=rv.tid(page, "gap-panel"))

    if wanted("11_tender_radar_list"):
        await go(base + "/tenders")
        await rv.tid(page, "tender-row").first.wait_for()
        await shot("11_tender_radar_list")

    if wanted("12_tender_nachweis_check"):
        await go(f"{base}/tenders/{tender['id']}")
        await shot("12_tender_nachweis_check",
                   scroll_to=rv.tid(page, "verdict"))

    if wanted("13_kpis"):
        await go(base + "/kpis")
        period = rv.tid(page, "kpi-period")
        try:
            await period.select_option(
                datetime.now(ZoneInfo("Europe/Vienna")).strftime("%Y-%m"))
            await page.wait_for_load_state("networkidle")
        except Exception:
            pass
        await shot("13_kpis")

    if wanted("14_outbox"):
        await go(base + "/postausgang")
        await shot("14_outbox")

    if wanted("15_quote_pdf"):
        # the quote of #01 as the customer would receive it (the route
        # renders the latest quote version, draft or sent — in the
        # customer's language)
        await go(f"{base}/inquiries/{inq['01']}/quote.pdf")
        await shot("15_quote_pdf", settle=1500)


async def run(args) -> int:
    state = rv.demo_state(args.data)
    if not state.get("loaded"):
        raise SystemExit(f"demo data not loaded — run {rv.reset_hint(args.data)}")
    inq = {k: v["id"] for k, v in state["inquiries"].items()}
    tender = rv.main_tender(state)
    base = state.get("base_url") or "http://localhost:8000"
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    only = ({s.strip().zfill(2) for s in args.only.split(",")}
            if args.only else None)

    from playwright.async_api import async_playwright
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(channel="chrome", headless=True,
                                           args=["--hide-scrollbars"])
        ctx = await browser.new_context(
            viewport={"width": rv.W, "height": rv.H}, device_scale_factor=1,
            locale=rv.LOCALES[args.ui], timezone_id="Europe/Vienna")
        page = await ctx.new_page()
        page.on("dialog", lambda d: asyncio.ensure_future(d.dismiss()))
        shooter = Shooter(page, out, only, args.check and args.ui == "en")
        await rv.login(page, base, args.ui)
        await scenes(shooter, base, inq, tender)
        await ctx.close()
        await browser.close()

    print(f"{len(shooter.taken)} screenshot(s) in {out.resolve()}")
    if not shooter.check:
        return 0
    return report(shooter, out)


def report(shooter: Shooter, out: pathlib.Path) -> int:
    (out / "leftovers.json").write_text(
        json.dumps(shooter.leftovers, ensure_ascii=False, indent=1),
        encoding="utf-8")
    ui_total = sum(len(b["ui"]) for b in shooter.leftovers.values())
    data_total = sum(len(b["data"]) for b in shooter.leftovers.values())
    print()
    if shooter.switch_ok is False:
        print("WARNING: the page did not switch to English (document lang "
              "is not 'en') — is the interface built with the language "
              "layer, and does ?lang=en reach it?")
    for name, buckets in shooter.leftovers.items():
        if buckets["ui"]:
            print(f"{name}: interface strings that still read German")
            for text in buckets["ui"]:
                print(f"    {text}")
    print(f"interface leftovers: {ui_total} · German data strings "
          f"(customer mails, real notices, catalog names — expected): "
          f"{data_total} · details: {out / 'leftovers.json'}")
    return 1 if ui_total else 0


def main(argv=None) -> int:
    # the report prints UI text (check marks, umlauts): a Windows
    # console's cp1252 must not end the run after the shots are taken
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True, help="output directory")
    ap.add_argument("--only", help="comma list of scene numbers, e.g. 3,12")
    ap.add_argument("--check", action="store_true",
                    help="list strings that still look German (--ui en)")
    rv.add_edition_options(ap)
    args = ap.parse_args(argv)
    rv.resolve_edition(args)
    if args.check and args.ui != "en":
        print("--check reports German leftovers on the ENGLISH interface; "
              "ignored for --ui de")
    return asyncio.run(run(args))


if __name__ == "__main__":
    sys.exit(main())
