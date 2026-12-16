"""Drift guards for the UI language modules (ui/src/i18n/*.ts). Pure file
scans, no DB.

German is the product's wording, English is a switch: every dictionary
entry needs both texts, an English text that merely repeats the German
one is a missed translation (unless it is a proper noun, a code or a
number, listed explicitly), every t("area.key") a component calls must be
registered, and the phrase rules that translate backend-produced German
at display time must cover the finite vocabulary of the Python modules
whose texts the core pages show (worklist notes, intake flags and
reasons, reference notes, capture errors)."""

import ast
import json
import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
UI = ROOT / "ui" / "src"
I18N = UI / "i18n"

_STR = r'"(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\'|`(?:[^`\\$]|\\.)*`'
_KEY = r'[A-Za-z_$][\w$.-]*|"[^"\n]+"|\'[^\'\n]+\''
ENTRY = re.compile(
    rf"({_KEY})\s*:\s*\{{\s*(de|en)\s*:\s*({_STR})\s*,\s*(de|en)\s*:\s*({_STR})"
    r"\s*,?\s*\}", re.S)
AREA_CALL = re.compile(r"registerMessages\(\s*(\"[^\"]+\"|'[^']+')\s*,")
PHRASE = re.compile(
    r"\[\s*/((?:[^/\\\n]|\\.)+)/([a-z]*)\s*,\s*(\"(?:[^\"\\]|\\.)*\")\s*\]")
# a literal key passed to t(): t("area.key") / t('area.key')
T_CALL = re.compile(r"""(?<![\w.])t\(\s*(?:"([^"\n]+)"|'([^'\n]+)')""")

# English texts allowed to equal the German ones: proper nouns, codes.
ALLOWED_IDENTICAL = {
    ("inbox.col.status", "Status"),
    ("outbox.kind.mail", "Mail"),
    ("intake.badge.mail", "Mail"),
    ("intake.field.medium", "Medium"),
    # the same word in both languages (other areas, merged 2026-09-27)
    ("kpis.hours", "{n} h"),
    ("kpis.definition", "Definition"),
    ("kpis.field.medium", "Medium"),
    ("review.status", "Status"),
    ("review.position", "Position {n}"),
    ("review.field.medium", "Medium"),
    ("review.pos", "Pos. {n}"),
    ("review.land.LI", "Liechtenstein"),
    ("review.system", "System"),
    ("review.unit.m", "m"),
    ("review.temp.max", "max. {v} °C"),
    ("review.temp.min", "min. {v} °C"),
    ("tenders.family.formal", "Formal"),
    ("tenders.detail.status", "Status:"),
    ("tenders.evidence.col.status", "Status"),
}


def _unquote(literal: str) -> str:
    quote = literal[0]
    body = literal[1:-1]
    if quote == '"':
        try:
            return json.loads(literal)
        except ValueError:
            pass
    return (body.replace("\\n", "\n").replace("\\t", "\t")
            .replace("\\" + quote, quote).replace("\\\\", "\\"))


def _key(literal: str) -> str:
    return literal[1:-1] if literal[0] in "\"'" else literal


def modules() -> list[pathlib.Path]:
    return sorted(p for p in I18N.glob("*.ts") if p.name != "index.ts")


def entries():
    """(module, full_key, de, en) for every dictionary entry. Entries
    sit in the chunk that follows their registerMessages("area", call;
    an object literal declared before the call is keyed by the module."""
    for path in modules():
        text = path.read_text(encoding="utf-8")
        parts = re.split(r"(?=registerMessages\()", text)
        for part in parts:
            m = AREA_CALL.match(part)
            area = _key(m.group(1)) if m else path.stem
            for e in ENTRY.finditer(part):
                langs = {e.group(2): _unquote(e.group(3)),
                         e.group(4): _unquote(e.group(5))}
                if set(langs) != {"de", "en"}:
                    continue
                yield path, f"{area}.{_key(e.group(1))}", langs["de"], langs["en"]


def phrase_rules(path: pathlib.Path) -> list[tuple[re.Pattern, str, str]]:
    """(compiled pattern, python replacement, source pattern)."""
    rules = []
    for m in PHRASE.finditer(path.read_text(encoding="utf-8")):
        pattern, flags, replacement = m.group(1), m.group(2), json.loads(m.group(3))
        assert flags in ("", "u"), f"{path.name}: unsupported regex flags /{flags}"
        rules.append((re.compile(pattern),
                      re.sub(r"\$(\d+)", r"\\g<\1>", replacement), pattern))
    return rules


def translate(rules, text: str) -> str:
    for pattern, replacement, _ in rules:
        text = pattern.sub(replacement, text)
    return text


ALL = list(entries())


def test_the_scan_sees_the_core_dictionary():
    names = {path.name for path, *_ in ALL}
    assert "core.ts" in names, names
    assert len(ALL) > 100


def test_every_module_registers_something():
    for path in modules():
        text = path.read_text(encoding="utf-8")
        assert "registerMessages(" in text or "registerPhrases(" in text, path


def test_every_entry_has_german_and_english_text():
    missing = [(p.name, k) for p, k, de, en in ALL
               if not de.strip() or not en.strip()]
    assert not missing, missing


def test_english_differs_from_german_unless_listed():
    def looks_like_code(text: str) -> bool:
        # numbers, symbols, short upper-case codes such as DN, PN, EUR
        return not re.search(r"[a-z]", text) and len(text) <= 5

    identical = [(k, de) for _, k, de, en in ALL
                 if de == en and (k, de) not in ALLOWED_IDENTICAL
                 and not looks_like_code(de)]
    assert not identical, f"untranslated (add to ALLOWED_IDENTICAL if a name): {identical}"
    stale = [pair for pair in ALLOWED_IDENTICAL
             if pair not in {(k, de) for _, k, de, _ in ALL}]
    assert not stale, f"ALLOWED_IDENTICAL lists entries that no longer exist: {stale}"


def test_full_keys_are_unique_across_modules():
    seen: dict[str, str] = {}
    duplicates = []
    for path, key, *_ in ALL:
        if key in seen:
            duplicates.append((key, seen[key], path.name))
        seen[key] = path.name
    assert not duplicates, duplicates


def test_every_literal_t_key_used_by_a_component_is_registered():
    registered = {key for _, key, *_ in ALL}
    unknown = []
    for path in sorted(UI.rglob("*.ts*")):
        if path.parent == I18N:
            continue
        for m in T_CALL.finditer(path.read_text(encoding="utf-8")):
            key = m.group(1) or m.group(2)
            if key not in registered:
                unknown.append((path.relative_to(UI).as_posix(), key))
    assert not unknown, unknown
    # the scan must see the core pages, or it guards nothing
    used = {p.relative_to(UI).as_posix() for p in UI.rglob("*.tsx")
            if T_CALL.search(p.read_text(encoding="utf-8"))}
    assert {"App.tsx", "pages/Inbox.tsx", "pages/Capture.tsx",
            "pages/Postausgang.tsx", "pages/Login.tsx"} <= used, used


def test_the_index_module_keeps_the_shared_contract():
    text = (I18N / "index.ts").read_text(encoding="utf-8")
    for name in ("registerMessages", "registerPhrases", "getLang", "setLang",
                 "t", "tp"):
        assert re.search(rf"export function {name}\(", text), name
    assert "export const fmt" in text
    # the scaffold reads import.meta.env; the Vite client types make that
    # compile (tsc -b) — the reference file is part of the build contract
    assert 'types="vite/client"' in (UI / "vite-env.d.ts").read_text(encoding="utf-8")


# ----------------------------------------------------------- status chips

# The German chips as they rendered before the English edition: the
# language switch must never change a German word.
GERMAN_STATUS = {
    "received": "Eingegangen", "parsing": "Wird gelesen",
    "extracting": "Wird erfasst", "gap_check": "Prüfung Angaben",
    "awaiting_clarification": "Wartet auf Kunde", "matching": "Zuordnung",
    "pricing": "Kalkulation", "in_review": "Zur Prüfung",
    "approved": "Freigegeben", "sent": "Versendet", "won": "Gewonnen",
    "lost": "Verloren", "rejected": "Verworfen",
}


def _labels_ts_statuses() -> list[str]:
    """The status keys labels.ts builds INQUIRY_STATUS_DE from."""
    text = (UI / "labels.ts").read_text(encoding="utf-8")
    m = re.search(r'INQUIRY_STATUS_DE[^=]*=\s*pick\("inquiry",\s*\[(.*?)\]',
                  text, re.S)
    assert m, "INQUIRY_STATUS_DE = pick(\"inquiry\", [...]) not found"
    return re.findall(r'"([a-z_]+)"', m.group(1))


def test_status_chips_have_one_source_in_both_languages():
    """Inbox and review page read INQUIRY_STATUS_DE (labels.ts), which
    takes review.inquiry.* in the UI language: one English word per
    status, and the German words unchanged."""
    by_key = {key: (de, en) for _, key, de, en in ALL}
    statuses = _labels_ts_statuses()
    assert set(statuses) == set(GERMAN_STATUS), statuses
    for status in statuses:
        de, en = by_key[f"review.inquiry.{status}"]
        assert de == GERMAN_STATUS[status], (status, de)
        assert en and en != de, (status, en)
    # no second English set that could disagree with the review page
    assert not [k for k in by_key if k.startswith("inbox.status.")]


# ------------------------------------------------------ backend phrases

CORE = I18N / "core.ts"

# Python modules whose German texts the core pages display, and the
# prefixes that select those texts among the modules' string constants
PHRASE_SOURCES = {
    "app/followups.py": ("nur in der App", "Zustellung", "überfällig",
                         "Entwurf wartet", "Mail an "),
    "app/workers/followup.py": ("nur in der App", "keine Vorlage"),
    "app/intake.py": ("Kein E-Mail-Absender", "Interne Weiterleitung",
                      "Absender ist intern", "kein E-Mail-Absender",
                      "Absender ", "Absender-Domain"),
    "app/language.py": ("Anfrage auf Englisch", "Anfrage nicht auf Deutsch"),
    "app/references.py": ("Bezug auf",),
    "app/capture.py": ("Kundenzuordnung", "Vorgang nicht gefunden",
                       "Vorgang ist abgeschlossen", "Vorgang hat",
                       "E-Mail-Adresse fehlt", "Adresse nicht verwendbar",
                       "Keine gültige E-Mail-Adresse", "Bitte eine Notiz",
                       "Notiz zu lang", "Zu viele Dateien", "Datei ",
                       "Ungültige capture_id"),
}
# sample values for the f-string placeholders, keyed by expression source
SAMPLES = {
    "followup.recipient": "vertrieb@firma.at",
    "domain": "kunde.at",
    "len(ids)": "2",
    "address": "kollege@firma.at",
    "str(previous.id)[:8]": "0123abcd",
    "day": "01.02.2026",
    "quote.version": "3",
    "new_reason": "kein E-Mail-Absender",
    "value": "nix",
    "f.name": "liste.pdf",
    "MAX_NOTE_CHARS": "20000",
    "MAX_CAPTURE_FILES": "20",
    "ATTACHMENT_SIZE_CAP // (1024 * 1024)": "25",
}


def _render(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        out = []
        for part in node.values:
            if isinstance(part, ast.Constant):
                out.append(str(part.value))
            elif isinstance(part, ast.FormattedValue):
                sample = SAMPLES.get(ast.unparse(part.value), "1")
                out.append(repr(sample) if part.conversion == ord("r") else sample)
        return "".join(out)
    return None


def backend_vocabulary() -> list[tuple[str, str]]:
    found = []
    for rel, prefixes in PHRASE_SOURCES.items():
        tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
        nodes = list(ast.walk(tree))
        # the pieces of an f-string are rendered by their JoinedStr parent
        pieces = {id(part) for node in nodes if isinstance(node, ast.JoinedStr)
                  for part in node.values}
        for node in nodes:
            if id(node) in pieces:
                continue
            text = _render(node)
            if text is not None and text.startswith(prefixes) and len(text) > 3:
                found.append((rel, text))
    return sorted(set(found))


def test_the_vocabulary_scan_sees_the_known_texts():
    texts = {text for _, text in backend_vocabulary()}
    assert "Entwurf wartet auf Freigabe" in texts
    assert "Mail an vertrieb@firma.at" in texts
    assert "Bezug auf Anfrage 0123abcd vom 01.02.2026 (Angebot v3)" in texts
    assert any(t.startswith("Kein E-Mail-Absender — ") for t in texts)
    assert "Anfrage auf Englisch — Kundenausgabe auf Englisch" in texts


def test_core_phrase_rules_are_anchored_string_rewrites():
    rules = phrase_rules(CORE)
    assert len(rules) >= 40
    loose = [src for _, _, src in rules if not (src.startswith("^") and src.endswith("$"))]
    assert not loose, f"unanchored phrase rules: {loose}"
    # every rule is a plain string replacement (the regex/replacement
    # pairs above are the whole list — a function replacement would have
    # slipped past PHRASE)
    text = CORE.read_text(encoding="utf-8")
    body = text[text.index("registerPhrases(["):]
    assert "=>" not in body.split("]);")[0]


def test_every_backend_phrase_the_core_pages_show_has_an_english_rule():
    rules = phrase_rules(CORE)
    untranslated = [(rel, text) for rel, text in backend_vocabulary()
                    if translate(rules, text) == text]
    assert not untranslated, untranslated


@pytest.mark.parametrize("german, english", [
    ("Entwurf wartet auf Freigabe", "Draft awaiting approval"),
    ("Mail an vertrieb@firma.at", "Mail to vertrieb@firma.at"),
    ("nur in der App — SMTP nicht konfiguriert", "in-app only — SMTP not configured"),
    ("überfällig — nicht ausgeführt (Warteschlange prüfen)",
     "overdue — not executed (check the queue)"),
    ("Bezug auf Anfrage 0123abcd vom 01.02.2026 (Angebot v3)",
     "Refers to inquiry 0123abcd of 01/02/2026 (quote v3)"),
    ("Absender-Domain kunde.at ist 2 Kunden zugeordnet — Kunde manuell zuordnen",
     "Sender domain kunde.at is assigned to 2 customers — assign the customer manually"),
    ("Adresse nicht verwendbar: Absender x@firma.at ist intern",
     "Address not usable: sender x@firma.at is internal"),
    ("Nennweite (DN)", "Nominal size (DN)"),
])
def test_phrase_rules_translate_the_known_texts(german, english):
    assert translate(phrase_rules(CORE), german) == english


def test_phrase_rules_leave_unknown_text_alone():
    rules = phrase_rules(CORE)
    for data in ("Anfrage Absperrklappen Hallenbad Sonnwald",
                 "Mail an den Kunden ging raus",   # not the exact note
                 "Absender x@firma.at ist intern und Chef"):
        assert translate(rules, data) == data, data


def test_seeded_field_labels_have_english_rules():
    """The phone-clarification gap list carries field_requirement.label_de;
    every seeded label must translate."""
    src = (ROOT / "scripts" / "seed.py").read_text(encoding="utf-8")
    matrix = re.search(r"FIELD_MATRIX = \[(.*?)\n\]", src, re.S).group(1)
    labels = set(re.findall(r'\("\w+", "\w+", "([^"]+)"', matrix))
    assert {"Menge", "Nennweite (DN)", "Werkstoff"} <= labels, labels
    rules = phrase_rules(CORE)
    stuck = [label for label in sorted(labels)
             if translate(rules, label) == label and label != "Medium"]
    assert not stuck, stuck


def test_tp_stringifies_backend_values():
    """A stated DN arrives as the number 150 although typed as text; tp()
    called .replace on it in English and the whole review page went
    blank (story 11, caught by the English video take)."""
    src = (I18N / "index.ts").read_text(encoding="utf-8")
    body = src[src.index("export function tp("):]
    body = body[:body.index("\n}\n")]
    assert "text: unknown" in body
    assert 'typeof text === "string" ? text : String(text)' in body
    assert body.index("String(text)") < body.index('current === "de"')

