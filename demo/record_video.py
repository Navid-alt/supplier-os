"""Records the demo video from the RUNNING system (demo/video_plan.md,
docs/DEMO.md): installed Chrome driven by Playwright, 1920x1080, German
captions, a visible pointer, smooth scrolling. Nothing is mocked — every
frame is the real UI on the demo data.

Before each take (scenes 1, 15 and 16 change the data):
    "Demo starten.cmd" reset          (answer j)

Tooling lives outside the product's requirements:
    py -3.11 -m venv .venv-video
    .venv-video\\Scripts\\pip install -r demo/requirements-video.txt
    .venv-video\\Scripts\\python -m playwright install ffmpeg
    .venv-video\\Scripts\\python demo/record_video.py --out Supplier-OS-Demo.mp4
    ... --lang en --out Supplier-OS-Demo-en.mp4   (English captions,
                                                    German interface)
    ... --ui en --data en --out Supplier-OS-Demo-en.mp4
                  the English edition: English interface (?lang=en,
                  persisted in the browser after one visit), the English
                  demo data set (loaded with 'python -m scripts.demo
                  --lang en reset|run|tender'), English captions

    --ui de|en    interface language; default follows --data
    --data de|en  which demo data set is loaded; the reply of scene 16
                  is fed with the same '--lang' (default de)
    --lang de|en  caption language; default follows --ui
    --shots DIR   rehearsal: one screenshot per scene step, short pauses,
                  no video (the data still changes — reset afterwards)
    --only 5,6    run only these scenes (rehearsal of single scenes)
"""

import argparse
import asyncio
import json
import pathlib
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from playwright.async_api import TimeoutError as PwTimeout
from playwright.async_api import async_playwright

ROOT = pathlib.Path(__file__).resolve().parents[1]
W, H = 1920, 1080
RECORDED = ["-e", "LLM_PROVIDER=recorded", "-e",
            "LLM_RECORDINGS_DIR=demo/recordings", "-e", "LLM_MODEL=kimi-k3"]
LANGS = ("de", "en")
# the browser's own locale follows the interface language (Accept-
# Language, the PDF viewer's chrome); the page formats dates and money
# by its own switch
LOCALES = {"de": "de-AT", "en": "en-GB"}

# pointer, captions and highlight live in the page itself, so they are
# part of every recorded frame (Playwright's video has no cursor)
OVERLAY_JS = r"""
(() => {
  if (window.__demo) return;
  const css = `
  #demo-cursor{position:fixed;left:0;top:0;width:26px;height:26px;z-index:2147483647;
    pointer-events:none;transform:translate(-3px,-2px);transition:left .05s linear,top .05s linear}
  #demo-cursor svg{filter:drop-shadow(0 2px 3px rgba(0,0,0,.35))}
  .demo-ripple{position:fixed;width:34px;height:34px;margin:-17px 0 0 -17px;border-radius:50%;
    border:3px solid #6366f1;z-index:2147483646;pointer-events:none;animation:demo-rip .6s ease-out forwards}
  @keyframes demo-rip{from{opacity:1;transform:scale(.4)}to{opacity:0;transform:scale(1.8)}}
  #demo-caption{position:fixed;left:50%;bottom:44px;transform:translate(-50%,12px);opacity:0;
    z-index:2147483645;pointer-events:none;background:rgba(15,23,42,.92);color:#fff;
    border-radius:14px;padding:18px 34px;max-width:1500px;text-align:center;
    font:600 30px/1.35 'Segoe UI',system-ui,sans-serif;box-shadow:0 10px 30px rgba(0,0,0,.25);
    transition:opacity .45s ease,transform .45s ease}
  #demo-caption.on{opacity:1;transform:translate(-50%,0)}
  #demo-caption .l2{display:block;font-weight:400;font-size:24px;color:#cbd5e1;margin-top:4px}
  .demo-focus{outline:4px solid #6366f1 !important;outline-offset:6px !important;
    border-radius:10px;transition:outline-color .3s}`;
  const style = document.createElement('style'); style.textContent = css;
  const cursor = document.createElement('div'); cursor.id = 'demo-cursor';
  cursor.innerHTML = '<svg width="26" height="26" viewBox="0 0 26 26"><path d="M3 2 L3 21 L8.5 16 L12 24 L15.5 22.5 L12 14.8 L19.5 14.8 Z" fill="#0f172a" stroke="#fff" stroke-width="1.6" stroke-linejoin="round"/></svg>';
  const cap = document.createElement('div'); cap.id = 'demo-caption';
  const mount = () => { if (!document.body) return setTimeout(mount, 20);
    document.head.appendChild(style); document.body.appendChild(cursor); document.body.appendChild(cap);
    const p = window.__demoPointer; if (p) { cursor.style.left = p[0]+'px'; cursor.style.top = p[1]+'px'; } };
  mount();
  addEventListener('mousemove', e => { cursor.style.left = e.clientX+'px'; cursor.style.top = e.clientY+'px';
    try { sessionStorage.setItem('demoPointer', JSON.stringify([e.clientX, e.clientY])); } catch (_) {} }, true);
  try { window.__demoPointer = JSON.parse(sessionStorage.getItem('demoPointer')); } catch (_) {}
  addEventListener('mousedown', e => { const r = document.createElement('div'); r.className = 'demo-ripple';
    r.style.left = e.clientX+'px'; r.style.top = e.clientY+'px'; document.body.appendChild(r);
    setTimeout(() => r.remove(), 700); }, true);
  window.__demo = {
    caption(l1, l2) { cap.innerHTML = ''; const a = document.createElement('span'); a.textContent = l1;
      cap.appendChild(a); if (l2) { const b = document.createElement('span'); b.className = 'l2';
      b.textContent = l2; cap.appendChild(b); } cap.classList.add('on'); },
    hide() { cap.classList.remove('on'); },
  };
})();
"""

CARD = """<!doctype html><html lang="de"><head><meta charset="utf-8"><style>
body{margin:0;height:100vh;display:flex;align-items:center;justify-content:center;
background:linear-gradient(135deg,#0f172a,#1e293b 60%,#312e81);color:#fff;
font-family:'Segoe UI',system-ui,sans-serif}
.box{max-width:1300px;padding:0 60px}
h1{font-size:76px;margin:0 0 18px;font-weight:700;letter-spacing:-1px}
p{font-size:34px;margin:0 0 14px;color:#cbd5e1;line-height:1.35}
.small{font-size:24px;color:#94a3b8;margin-top:40px}
</style></head><body><div class="box">{body}</div></body></html>"""

# {interface} is the one sentence about the interface language; it depends
# on the caption language AND the recorded interface (INTERFACE_NOTE)
CARDS = {
    "de": {
        "intro": (
            "<h1>Supplier OS</h1>"
            "<p>Vom unübersichtlichen Anfrage-Posteingang zum prüfbaren "
            "Angebotsentwurf — für den technischen Großhandel (Armaturen).</p>"
            "<p>Ein Mensch gibt alles frei, was das Haus verlässt.</p>"
            "<p class='small'>Demo mit fiktiven Firmen, Personen und Nachweisen. "
            "{interface}"
            "Die Ausschreibungen sind echte öffentliche Bekanntmachungen (TED).</p>"),
        "outro": (
            "<h1>Supplier OS</h1>"
            "<p>Anfragen lesen · Lücken erkennen und nachfragen · zuordnen und "
            "bepreisen · nachfassen · messen.</p>"
            "<p>Jeder Schritt nachvollziehbar, jede Freigabe beim Menschen.</p>"
            "<p class='small'>Alle Firmen, Personen und Nachweise in dieser Demo "
            "sind fiktiv.</p>"),
    },
    "en": {
        "intro": (
            "<h1>Supplier OS</h1>"
            "<p>From a chaotic inquiry inbox to a review-ready quote draft — "
            "for technical wholesalers (valves and fittings).</p>"
            "<p>A person signs off on everything before it goes out.</p>"
            "<p class='small'>This demo uses fictional companies, people and "
            "evidence documents. {interface}The tenders are real "
            "public notices from TED, the EU tenders portal.</p>"),
        "outro": (
            "<h1>Supplier OS</h1>"
            "<p>Read inquiries · spot gaps and ask · match and price · "
            "follow up · measure.</p>"
            "<p>Every step traceable, every approval by a person.</p>"
            "<p class='small'>All companies, people and evidence documents in "
            "this demo are fictional.</p>"),
    },
}


# (caption language, interface language) -> the honest sentence about the
# interface on the intro card. German captions on the German interface
# say nothing (the product's own language needs no explanation).
INTERFACE_NOTE = {
    ("de", "de"): "",
    ("de", "en"): ("Deutsch ist die Standardsprache des Produkts; hier in "
                   "englischer Oberfläche gezeigt. "),
    ("en", "de"): ("The interface is in German — the product is built for "
                   "Germany, Austria and Switzerland. "),
    ("en", "en"): ("German is the product's default language; shown here "
                   "in English. "),
}


def title_card(lang: str, which: str, ui: str = "de") -> str:
    body = CARDS[lang][which].replace(
        "{interface}", INTERFACE_NOTE[(lang, ui)] if which == "intro" else "")
    return CARD.replace('lang="de"', f'lang="{lang}"').replace("{body}", body)


# The scene captions are written in German in the scenes below (the
# product's language); other languages translate line by line. A line
# without a translation fails the take — a foreign caption must never
# slip into a video unnoticed.
CAPTIONS = {
    "en": {
        "Ein Vormittag im Innendienst: 12 Anfragen.":
            "A morning in inside sales: 12 inquiries.",
        "Mail, Excel, PDF und Foto — alles an einem Ort.":
            "Email, Excel, PDF and photo — all in one place.",
        "Saubere Anfrage per E-Mail.":
            "A clean email inquiry.",
        "Automatisch zugeordnet und bepreist — jede Position mit Begründung.":
            "Matched and priced automatically — with the reasoning for every line item.",
        "Ein Klick: Angebot als PDF an den Kunden.":
            "One click: the quote goes to the customer as a PDF.",
        "Nichts verlässt das Haus ohne Freigabe.":
            "Nothing goes out without approval.",
        "Das Angebot als PDF — mit Briefkopf und Konditionen.":
            "The quote as a PDF — letterhead and terms included.",
        "Genau so geht es an den Kunden.":
            "Exactly what the customer receives.",
        "Chaotische Excel-Liste: Zoll-Maße, Zwischensumme, Fußnote.":
            "A messy Excel list: inch sizes, a subtotal row, a footnote.",
        "Fünf Positionen, alle richtig gelesen und zugeordnet.":
            "Five line items, all read and matched correctly.",
        "PDF-Auszug mit Betriebstemperaturen.":
            "A PDF excerpt with operating temperatures.",
        "90 °C passt zur Klappe (T-max 120 °C) — begründet.":
            "90 °C is within the valve’s rating (max. 120 °C) — with the reasoning shown.",
        "140 °C Heißwasser — die Klappe hält nur 120 °C.":
            "140 °C hot water — this valve is rated to only 120 °C.",
        "Ausgeschlossen statt falsch angeboten.":
            "Excluded rather than wrongly quoted.",
        "Foto vom Zettel des Monteurs — per Texterkennung gelesen.":
            "A photo of the fitter’s handwritten list, read by OCR.",
        "Werkstoff fehlt: das System bemerkt es und bereitet die Rückfrage vor.":
            "Material missing: the system spots it and drafts the clarification email.",
        "Kundenkonditionen: Rabattgruppe ersetzt den Stammrabatt.":
            "Customer terms: the discount group replaces the standard discount.",
        "Marge unter der Mindestmarge — ein Mensch muss freigeben.":
            "Margin below the minimum — a person has to sign off.",
        "Kunde erhielt zuletzt 3× 8 % — jetzt stehen 12 % im Angebot.":
            "This customer’s last three quotes said 8% — this one says 12%.",
        "Das System kennt die Historie und warnt.":
            "The system knows the history — and flags it.",
        "„Bitte wie letztes Mal“ — das letzte Angebot ist gefunden.":
            "“Same as last time” — the system finds the previous quote.",
        "Positionen zum Übernehmen, nichts geraten.":
            "Line items ready to reuse, nothing guessed.",
        "Artikelnummer exakt erkannt: sofort zugeordnet.":
            "Exact article number recognised — matched instantly.",
        "Zahlendreher: Vorschlag mit Hinweis — der Mensch entscheidet.":
            "Transposed digits: a proposal, clearly flagged — a person decides.",
        "Vom Innendienst weitergeleitet — richtig zugeordnet.":
            "Forwarded by inside sales — linked to the right customer.",
        "Die Kundin bestellt: Vorschlag „gewonnen“ zur Bestätigung.":
            "The customer places an order: “won” is proposed — one click to confirm.",
        "Englische Anfrage erkannt.":
            "English inquiry detected.",
        "Nachfassen nach Plan: intern erinnern, Kundenmail erst nach Freigabe.":
            "Follow-ups on a set cadence: internal reminders, customer emails only after approval.",
        "Verloren — mit Grund erfasst.":
            "Lost — with the reason recorded.",
        "Daraus entstehen ehrliche Kennzahlen.":
            "That is what honest KPIs are made of.",
        "Öffentliche Ausschreibungen, täglich eingesammelt.":
            "Public tenders, collected daily.",
        "Relevanz, Fristen und Eignungskriterien automatisch bewertet.":
            "Relevance, deadlines and eligibility criteria assessed automatically.",
        "Nachweis-Check gegen die eigene Nachweis-Bibliothek.":
            "Every requirement checked against your own evidence library.",
        "Was ist gedeckt, was fehlt, was ist beschaffbar — DEMO-Nachweise markiert.":
            "What is covered, what is missing, what can be obtained — DEMO evidence flagged.",
        "Messbar statt gefühlt.":
            "Measured, not guessed.",
        "Jede Kennzahl mit Definition — Monatsbericht als PDF.":
            "Every KPI comes with its definition — plus a monthly PDF report.",
        "Kugelhahn DN 150 mit Innengewinde?":
            "A DN 150 ball valve with a threaded connection?",
        "Das System fragt nach, statt zu raten.":
            "The system asks instead of guessing.",
        "Druckstufe und Werkstoff fehlen.":
            "Pressure rating and material are missing.",
        "Die Rückfrage an den Kunden ist fertig formuliert.":
            "The clarification email to the customer is already drafted.",
        "Ein Klick — und die Rückfrage ist beim Kunden.":
            "One click — and it’s on its way to the customer.",
        "Die Antwort landet später im selben Vorgang.":
            "The reply will land in the same case.",
        "Postausgang: jede versendete Mail nachvollziehbar.":
            "Outbox: every outgoing email is traceable.",
        "(In der Demo wird nichts wirklich verschickt.)":
            "(Nothing is actually sent in the demo.)",
        "Der Kunde antwortet — im selben Vorgang.":
            "The customer replies — in the same case.",
        "Eingearbeitet, zugeordnet, bepreist: bereit zur Freigabe.":
            "Merged, matched, priced: ready for approval.",
    },
}


# Where the STORYLINE differs between the data sets, a caption depends on
# the data, not on the caption language: scene 10 is the foreign-language
# inquiry — English in the German data set, German in the English one.
# Keyed by data set, then by the German scene line; the German dictionary
# above stays untouched (the German take renders exactly as before).
DATA_CAPTIONS = {
    "en": {
        "Englische Anfrage erkannt.": {
            "de": "Deutsche Anfrage erkannt.",
            "en": "German inquiry detected.",
        },
        "Nachfassen nach Plan: intern erinnern, Kundenmail erst nach Freigabe.": {
            "de": "Nachfassen in der Sprache des Kunden.",
            "en": "Follow-ups go out in the customer's language.",
        },
    },
}


def translate(text: str, lang: str, data: str = "de") -> str:
    if not text:
        return text
    override = DATA_CAPTIONS.get(data, {}).get(text)
    if override is not None:
        try:
            return override[lang]
        except KeyError:
            raise SystemExit(
                f"no {lang} caption for the {data} data set: {text!r}") from None
    if lang == "de":
        return text
    try:
        return CAPTIONS[lang][text]
    except KeyError:
        raise SystemExit(f"no {lang} caption for: {text!r}") from None


def sh(*args: str, timeout: int = 300) -> str:
    out = subprocess.run(list(args), cwd=ROOT, capture_output=True,
                         timeout=timeout, encoding="utf-8", errors="replace")
    if out.returncode != 0:
        raise SystemExit(f"{' '.join(args)} failed:\n{out.stdout}\n{out.stderr}")
    return out.stdout


def demo_command(*args: str, data: str = "de", recorded: bool = False) -> list[str]:
    """`python -m scripts.demo …` in the api container. The English data
    set is selected with the CLI's own `--lang en` (before the
    subcommand); the German calls stay exactly as they were."""
    cmd = ["docker", "compose", "exec", "-T"]
    if recorded:
        cmd += RECORDED
    cmd += ["api", "python", "-m", "scripts.demo"]
    if data != "de":
        cmd += ["--lang", data]
    return cmd + list(args)


def demo_state(data: str = "de") -> dict:
    return json.loads(sh(*demo_command("status", "--json", data=data)))


def main_tender(state: dict) -> dict:
    """The tender scene's procedure: the story entry whose role starts
    with 'Hauptbeispiel' (main example), else the first one."""
    tenders = state.get("tender") or []
    for entry in tenders:
        if str(entry.get("rolle", "")).startswith("Hauptbeispiel"):
            return entry
    if not tenders:
        raise SystemExit("demo status lists no tender procedure — run "
                         "'python -m scripts.demo tender'")
    return tenders[0]


def login_url(email: str) -> str:
    for line in sh("docker", "compose", "exec", "-T", "api", "python", "-m",
                   "scripts.login_link", email).splitlines():
        if line.startswith(("http://", "https://")):
            return line.strip()
    raise SystemExit("no login link")


def first_reviewer() -> str:
    for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
        if line.startswith("REVIEWER_EMAILS="):
            return line.split("=", 1)[1].split(",")[0].strip().strip('"')
    raise SystemExit("REVIEWER_EMAILS missing in .env")


class Take:
    def __init__(self, page, shots: pathlib.Path | None, lang: str = "de",
                 data: str = "de"):
        self.page = page
        self.shots = shots
        self.lang = lang
        self.data = data
        self.n = 0
        self.scene = ""
        self.t0 = time.monotonic()
        self.log: list[str] = []

    # ---- pacing -----------------------------------------------------
    async def hold(self, seconds: float):
        await self.page.wait_for_timeout(
            int((0.25 if self.shots else seconds) * 1000))

    async def shot(self, label: str):
        self.n += 1
        if self.shots:
            name = f"{self.n:02d}_{self.scene}_{label}.png"
            await self.page.screenshot(path=str(self.shots / name))

    # ---- overlay ----------------------------------------------------
    async def caption(self, l1: str, l2: str = ""):
        l1 = translate(l1, self.lang, self.data)
        l2 = translate(l2, self.lang, self.data)
        await self.page.evaluate("([a,b]) => window.__demo && window.__demo.caption(a,b)",
                                 [l1, l2])
        self.log.append(f"{time.monotonic() - self.t0:7.1f}s  {self.scene}: {l1}")

    async def uncaption(self):
        await self.page.evaluate("() => window.__demo && window.__demo.hide()")

    # ---- navigation -------------------------------------------------
    async def goto(self, url: str):
        await self.page.goto(url, wait_until="networkidle")
        await self.page.wait_for_timeout(400)

    async def card(self, html: str, seconds: float):
        await self.page.set_content(html, wait_until="load")
        await self.shot("card")
        await self.hold(seconds)

    # ---- pointer + focus --------------------------------------------
    async def point(self, locator, *, click: bool = False, steps: int = 28):
        await locator.scroll_into_view_if_needed()
        box = await locator.bounding_box()
        if box is None:
            return
        x, y = box["x"] + min(box["width"] / 2, 60), box["y"] + box["height"] / 2
        await self.page.mouse.move(x, y, steps=1 if self.shots else steps)
        if click:
            await self.hold(0.35)
            await locator.click()

    async def focus(self, locator, seconds: float, *, label: str):
        """Scroll the element to the middle, outline it, stay there."""
        try:
            await locator.wait_for(state="visible", timeout=8000)
        except PwTimeout:
            self.log.append(f"          MISSING {self.scene}/{label}")
            await self.shot(f"MISSING_{label}")
            return False
        await locator.evaluate(
            "el => el.scrollIntoView({behavior:'smooth', block:'center'})")
        await self.hold(1.1)
        await locator.evaluate("el => el.classList.add('demo-focus')")
        await self.point(locator)
        await self.shot(label)
        await self.hold(seconds)
        await locator.evaluate("el => el.classList.remove('demo-focus')")
        return True

    async def scroll_top(self):
        await self.page.evaluate("() => window.scrollTo({top:0, behavior:'smooth'})")
        await self.hold(0.8)


def tid(page, name: str, **attrs):
    sel = f"[data-testid={name}]" + "".join(
        f'[data-{k.replace("_", "-")}="{v}"]' for k, v in attrs.items())
    return page.locator(sel)


async def expand_card(page, card):
    """Open the candidate list of a position card if it is collapsed."""
    if await card.locator("[data-testid=candidate]").first.is_visible():
        return
    summary = card.locator("details > summary").first
    if await summary.count():
        await summary.click()
        await page.wait_for_timeout(300)


async def login(page, base: str, ui: str = "de"):
    """Log in through a fresh magic link (the callback redirects to the
    inbox), then select the interface language ONCE: the page persists
    ?lang= in the browser, so every later navigation stays in it. The
    German default needs no visit — the German take runs as before."""
    await page.goto(login_url(first_reviewer()), wait_until="networkidle")
    if ui != "de":
        await page.goto(f"{base}/?lang={ui}", wait_until="networkidle")
        await page.wait_for_timeout(400)


def reset_hint(data: str) -> str:
    return ("'Demo starten (EN).cmd' reset" if data == "en"
            else "'Demo starten.cmd' reset")


async def run(args):
    state = demo_state(args.data)
    if not state.get("loaded"):
        raise SystemExit(f"demo data not loaded — run {reset_hint(args.data)}")
    bad = [k for k, v in state["inquiries"].items()
           if v.get("status") != v.get("expected")]
    if bad and not args.only:
        raise SystemExit(f"demo not freshly reset (scenes changed data): {bad}"
                         f" — run {reset_hint(args.data)}")
    inq = {k: v["id"] for k, v in state["inquiries"].items()}
    hist = {k: v["id"] for k, v in state["history"].items()}
    tender = main_tender(state)
    base = state.get("base_url") or "http://localhost:8000"
    month = datetime.now(ZoneInfo("Europe/Vienna")).strftime("%Y-%m")
    only = set(args.only.split(",")) if args.only else None

    def wanted(scene: str) -> bool:
        return only is None or scene in only

    shots = pathlib.Path(args.shots) if args.shots else None
    video_dir = ROOT / "demo" / ".video_tmp"
    if shots:
        shots.mkdir(parents=True, exist_ok=True)
    elif video_dir.exists():
        shutil.rmtree(video_dir)

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(channel="chrome", headless=True,
                                           args=["--hide-scrollbars"])
        ctx_args = dict(viewport={"width": W, "height": H},
                        device_scale_factor=1, locale=LOCALES[args.ui],
                        timezone_id="Europe/Vienna")
        if not shots:
            ctx_args.update(record_video_dir=str(video_dir),
                            record_video_size={"width": W, "height": H})
        ctx = await browser.new_context(**ctx_args)
        await ctx.add_init_script(OVERLAY_JS)
        page = await ctx.new_page()
        page.on("dialog", lambda d: asyncio.ensure_future(d.dismiss()))
        take = Take(page, shots, args.lang, args.data)

        # log in off-camera-ish: the callback redirects to the inbox
        await login(page, base, args.ui)

        take.scene = "intro"
        if wanted("intro"):
            await take.card(title_card(args.lang, "intro", args.ui), 9)

        # ---- 0 inbox --------------------------------------------------
        take.scene = "s00"
        if wanted("0"):
            await take.goto(base + "/")
            await take.caption("Ein Vormittag im Innendienst: 12 Anfragen.",
                               "Mail, Excel, PDF und Foto — alles an einem Ort.")
            await tid(page, "inbox-row").first.wait_for()
            await take.shot("inbox")
            await take.hold(5)
            rows = tid(page, "inbox-row")
            for i in (3, 6, 9):
                if await rows.count() > i:
                    await take.point(rows.nth(i))
                    await take.hold(1.2)
            await take.focus(tid(page, "worklist"), 4, label="worklist")
            await take.uncaption()

        async def open_inquiry(key: str):
            await take.goto(f"{base}/inquiries/{key}")
            await tid(page, "review-subject").wait_for()

        # ---- 1 clean mail, approve -------------------------------------
        take.scene = "s01"
        if wanted("1"):
            await open_inquiry(inq["01"])
            await take.caption("Saubere Anfrage per E-Mail.",
                               "Automatisch zugeordnet und bepreist — jede Position mit Begründung.")
            await take.shot("top")
            await take.hold(3)
            await take.focus(tid(page, "original-inquiry"), 4, label="original")
            await take.focus(tid(page, "delivery-address"), 2.5, label="address")
            card = tid(page, "position-card", line_no=1)
            await expand_card(page, card)
            await take.focus(card.locator("[data-testid=candidate][data-chosen=true]").first,
                             5, label="candidate")
            await take.focus(card.locator("[data-testid=price-details]").first,
                             4, label="price")
            await take.focus(tid(page, "quote-total"), 3, label="total")
            await take.scroll_top()
            await take.caption("Ein Klick: Angebot als PDF an den Kunden.",
                               "Nichts verlässt das Haus ohne Freigabe.")
            await take.point(tid(page, "approve-quote"), click=True)
            await page.wait_for_load_state("networkidle")
            await take.hold(2.5)
            await take.shot("approved")
            await take.caption("Das Angebot als PDF — mit Briefkopf und Konditionen.",
                               "Genau so geht es an den Kunden.")
            await take.goto(f"{base}/inquiries/{inq['01']}/quote.pdf")
            await take.shot("quote_pdf")
            await take.hold(6)
            await take.uncaption()

        # ---- 2 hostile excel -------------------------------------------
        take.scene = "s02"
        if wanted("2"):
            await open_inquiry(inq["02"])
            await take.caption("Chaotische Excel-Liste: Zoll-Maße, Zwischensumme, Fußnote.",
                               "Fünf Positionen, alle richtig gelesen und zugeordnet.")
            await take.focus(tid(page, "original-inquiry"), 4, label="original")
            cards = tid(page, "position-card")
            for i in range(min(await cards.count(), 5)):
                await take.focus(cards.nth(i), 1.8, label=f"pos{i + 1}")
            await take.uncaption()

        # ---- 3 temperatures --------------------------------------------
        take.scene = "s03"
        if wanted("3"):
            await open_inquiry(inq["03"])
            await take.caption("PDF-Auszug mit Betriebstemperaturen.",
                               "90 °C passt zur Klappe (T-max 120 °C) — begründet.")
            card1 = tid(page, "position-card", line_no=1)
            await expand_card(page, card1)
            await take.focus(card1.locator("[data-testid=candidate]").first, 5, label="tmax_ok")
            card2 = tid(page, "position-card", line_no=2)
            await expand_card(page, card2)
            await take.caption("140 °C Heißwasser — die Klappe hält nur 120 °C.",
                               "Ausgeschlossen statt falsch angeboten.")
            await take.focus(card2.locator("[data-testid=candidate][data-layer=ausgeschlossen]").first,
                             6, label="excluded")
            await take.uncaption()

        # ---- 4 photo ---------------------------------------------------
        take.scene = "s04"
        if wanted("4"):
            await open_inquiry(inq["04"])
            await take.caption("Foto vom Zettel des Monteurs — per Texterkennung gelesen.",
                               "Werkstoff fehlt: das System bemerkt es und bereitet die Rückfrage vor.")
            await take.focus(tid(page, "original-inquiry"), 4, label="original")
            await take.focus(tid(page, "gap-panel"), 5, label="gaps")
            await take.uncaption()

        # ---- 5 rabattgruppe + margin -----------------------------------
        take.scene = "s05"
        if wanted("5"):
            await open_inquiry(inq["05"])
            await take.caption("Kundenkonditionen: Rabattgruppe ersetzt den Stammrabatt.",
                               "Marge unter der Mindestmarge — ein Mensch muss freigeben.")
            card = tid(page, "position-card", line_no=1)
            await take.focus(card.locator("[data-testid=price-details]").first, 8, label="price")
            await take.uncaption()

        # ---- 6 discount history ----------------------------------------
        take.scene = "s06"
        if wanted("6"):
            await open_inquiry(inq["06"])
            await take.caption("Kunde erhielt zuletzt 3× 8 % — jetzt stehen 12 % im Angebot.",
                               "Das System kennt die Historie und warnt.")
            card = tid(page, "position-card", line_no=1)
            await take.focus(card.locator("[data-testid=price-details]").first, 8, label="price")
            await take.uncaption()

        # ---- 7 wie letztes mal -----------------------------------------
        take.scene = "s07"
        if wanted("7"):
            await open_inquiry(inq["07"])
            await take.caption("„Bitte wie letztes Mal“ — das letzte Angebot ist gefunden.",
                               "Positionen zum Übernehmen, nichts geraten.")
            panel = tid(page, "intake-panel")
            await take.focus(panel, 3, label="reference")
            # the earlier quote's lines — not the phone-note form above
            # it; the heading is a UI string, so both interface languages
            # are accepted
            earlier = panel.locator("summary", has_text=re.compile(
                r"Damaliges Angebot|Earlier quote|Previous quote", re.I)).first
            if await earlier.count():
                await take.point(earlier, click=True)
                await take.hold(0.6)
                await take.focus(panel, 6, label="earlier_lines")
            await take.uncaption()

        # ---- 8 article numbers -----------------------------------------
        take.scene = "s08"
        if wanted("8"):
            await open_inquiry(inq["08"])
            await take.caption("Artikelnummer exakt erkannt: sofort zugeordnet.",
                               "Zahlendreher: Vorschlag mit Hinweis — der Mensch entscheidet.")
            card1 = tid(page, "position-card", line_no=1)
            await expand_card(page, card1)
            await take.focus(card1.locator("[data-testid=candidate][data-layer=artikelnummer]").first,
                             5, label="exact")
            card2 = tid(page, "position-card", line_no=2)
            await expand_card(page, card2)
            await take.focus(card2, 6, label="typo")
            await take.uncaption()

        # ---- 9 forward + order proposal --------------------------------
        take.scene = "s09"
        if wanted("9"):
            await open_inquiry(inq["09"])
            await take.caption("Vom Innendienst weitergeleitet — richtig zugeordnet.",
                               "Die Kundin bestellt: Vorschlag „gewonnen“ zur Bestätigung.")
            await take.focus(tid(page, "intake-panel"), 4, label="forward")
            await take.focus(tid(page, "reply-proposal"), 6, label="proposal")
            await take.uncaption()

        # ---- 10 english + follow-ups -----------------------------------
        take.scene = "s10"
        if wanted("10"):
            await open_inquiry(inq["10"])
            await take.caption("Englische Anfrage erkannt.",
                               "Nachfassen nach Plan: intern erinnern, Kundenmail erst nach Freigabe.")
            await take.focus(tid(page, "intake-panel"), 3, label="language")
            await take.focus(tid(page, "followups"), 6, label="followups")
            await take.uncaption()

        # ---- 11 lost with reason ---------------------------------------
        take.scene = "s11"
        if wanted("11"):
            await open_inquiry(hist["H2"])
            await take.caption("Verloren — mit Grund erfasst.",
                               "Daraus entstehen ehrliche Kennzahlen.")
            await take.focus(tid(page, "review-subject"), 5, label="lost")
            await take.uncaption()

        # ---- 12 tenders ------------------------------------------------
        take.scene = "s12"
        if wanted("12"):
            await take.goto(base + "/tenders")
            await take.caption("Öffentliche Ausschreibungen, täglich eingesammelt.",
                               "Relevanz, Fristen und Eignungskriterien automatisch bewertet.")
            await take.shot("list")
            await take.hold(4)
            row = tid(page, "tender-row", procedure_id=tender["id"])
            await take.point(row, click=True)
            await page.wait_for_load_state("networkidle")
            await take.hold(1)
            await take.caption("Nachweis-Check gegen die eigene Nachweis-Bibliothek.",
                               "Was ist gedeckt, was fehlt, was ist beschaffbar — DEMO-Nachweise markiert.")
            await take.focus(tid(page, "verdict"), 4, label="verdict")
            await take.focus(tid(page, "demo-evidence-warning"), 3, label="demo_warning")
            await take.focus(tid(page, "nachweis-entry", status="gedeckt").first, 4, label="gedeckt")
            await take.focus(tid(page, "nachweis-entry", status="fehlt").first, 4, label="fehlt")
            await take.point(tid(page, "nav-nachweise"), click=True)
            await page.wait_for_load_state("networkidle")
            await take.shot("nachweise")
            await take.hold(4)
            await take.uncaption()

        # ---- 13 kpis ---------------------------------------------------
        take.scene = "s13"
        if wanted("13"):
            await take.goto(base + "/kpis")
            await take.caption("Messbar statt gefühlt.",
                               "Jede Kennzahl mit Definition — Monatsbericht als PDF.")
            period = tid(page, "kpi-period")
            await take.point(period)
            try:
                await period.select_option(month)
            except Exception:
                pass
            await page.wait_for_load_state("networkidle")
            await take.shot("kpis")
            await take.hold(3)
            for _ in range(3):
                await page.mouse.wheel(0, 420)
                await take.hold(2)
            await take.scroll_top()
            await take.point(tid(page, "kpi-report-pdf"))
            await take.hold(1.5)
            # the report opens in a new tab in the product; the take shows
            # it in the recorded tab so it is part of the video
            href = await tid(page, "kpi-report-pdf").get_attribute("href")
            await take.goto(base + href)
            await take.shot("pdf")
            await take.hold(6)
            await take.uncaption()

        # ---- 14 plausibility trap --------------------------------------
        take.scene = "s14"
        if wanted("14"):
            await open_inquiry(inq["11"])
            await take.caption("Kugelhahn DN 150 mit Innengewinde?",
                               "Das System fragt nach, statt zu raten.")
            await take.focus(tid(page, "gap-panel"), 6, label="verify")
            await take.uncaption()

        # ---- 15 clarification: approve + outbox ------------------------
        reply_proc = None
        take.scene = "s15"
        if wanted("15"):
            await open_inquiry(inq["12"])
            await take.caption("Druckstufe und Werkstoff fehlen.",
                               "Die Rückfrage an den Kunden ist fertig formuliert.")
            await take.focus(tid(page, "gap-panel"), 3, label="gaps")
            draft = tid(page, "clarification", status="draft").first
            await take.focus(draft, 6, label="draft")
            await take.caption("Ein Klick — und die Rückfrage ist beim Kunden.",
                               "Die Antwort landet später im selben Vorgang.")
            await take.point(draft.locator("[data-testid=approve-clarification]"), click=True)
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline:
                await page.wait_for_timeout(2500)
                await page.reload(wait_until="networkidle")
                if await tid(page, "clarification", status="sent").count():
                    break
            await take.focus(tid(page, "clarification", status="sent").first, 3,
                             label="sent")
            # the customer's recorded answer arrives while the outbox is shown
            if wanted("16"):
                reply_proc = subprocess.Popen(
                    demo_command("reply", data=args.data, recorded=True),
                    cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    encoding="utf-8", errors="replace")
            await take.point(tid(page, "nav-outbox"), click=True)
            await page.wait_for_load_state("networkidle")
            await take.caption("Postausgang: jede versendete Mail nachvollziehbar.",
                               "(In der Demo wird nichts wirklich verschickt.)")
            row = tid(page, "outbox-row", kind="clarification").first
            await take.point(row, click=True)
            await take.hold(1)
            await take.shot("outbox")
            await take.hold(7)
            await take.uncaption()

        # ---- 16 customer reply merged ----------------------------------
        take.scene = "s16"
        if wanted("16"):
            if reply_proc is None:
                reply_proc = subprocess.Popen(
                    demo_command("reply", data=args.data, recorded=True),
                    cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    encoding="utf-8", errors="replace")
            out, _ = reply_proc.communicate(timeout=180)
            take.log.append("          reply: " + out.strip().replace("\n", " | ")[:300])
            await open_inquiry(inq["12"])
            await take.caption("Der Kunde antwortet — im selben Vorgang.",
                               "Eingearbeitet, zugeordnet, bepreist: bereit zur Freigabe.")
            cards = tid(page, "position-card")
            for i in range(min(await cards.count(), 2)):
                await expand_card(page, cards.nth(i))
                await take.focus(cards.nth(i), 3, label=f"pos{i + 1}")
            await take.focus(tid(page, "quote-total"), 4, label="total")
            await take.uncaption()

        take.scene = "outro"
        if wanted("outro"):
            await take.card(title_card(args.lang, "outro", args.ui), 9)

        await ctx.close()
        await browser.close()

    print("\n".join(take.log))
    print(f"Dauer: {time.monotonic() - take.t0:.0f}s")
    if shots:
        return
    webms = sorted(video_dir.glob("*.webm"))
    if not webms:
        raise SystemExit("no video written")
    import imageio_ffmpeg
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    out = pathlib.Path(args.out).resolve()
    # the take starts on the login redirect: trim the first second
    subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-ss", "1.0",
                    "-i", str(webms[-1]), "-c:v", "libx264", "-preset", "slow",
                    "-crf", "18", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
                    "-r", "25", str(out)], check=True)
    shutil.rmtree(video_dir, ignore_errors=True)
    print(f"Video: {out}")


def add_edition_options(ap: argparse.ArgumentParser) -> None:
    """--ui / --data / --lang, shared with demo/screenshots.py."""
    ap.add_argument("--ui", choices=LANGS, default=None,
                    help="interface language (default: follows --data)")
    ap.add_argument("--data", choices=LANGS, default="de",
                    help="the loaded demo data set (default de)")
    ap.add_argument("--lang", choices=sorted({"de", *CAPTIONS}), default=None,
                    help="caption language (default: follows --ui)")


def resolve_edition(args) -> None:
    """Fill the defaults in place: an English data set is shown on the
    English interface, an English interface gets English captions —
    unless the caller said otherwise. The bare call stays the German
    demo (de/de/de)."""
    if args.ui is None:
        args.ui = args.data
    if args.lang is None:
        args.lang = args.ui


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default="Supplier-OS-Demo.mp4")
    ap.add_argument("--shots", help="rehearsal: screenshots into this directory")
    ap.add_argument("--only", help="comma list of scenes (intro,0..16,outro)")
    add_edition_options(ap)
    args = ap.parse_args(argv)
    resolve_edition(args)
    asyncio.run(run(args))


if __name__ == "__main__":
    sys.exit(main())
