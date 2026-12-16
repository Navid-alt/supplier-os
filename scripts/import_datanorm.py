"""DATANORM v4 catalog importer — the format German manufacturers and
wholesalers actually exchange (ARI, KSB, ... publish files publicly;
pilot customers will hand us exactly this).

    python -m scripts.import_datanorm <DATANORM.001> [more files] [--activate]

Multiple files form ONE batch (KSB splits one catalog into .001 Pumpen +
.002 Armaturen). Companion files are picked up from the first file's
directory: DATANORM.RAB (Rabattgruppen) and DATANORM.WRG (Warengruppen —
the manufacturer's OWN product taxonomy, the most authoritative family
evidence when present; KSB: "AK -> 20_Absperrklappen"). Deletion-flagged
records ("A;L;...", KSB .099 style) carry no article data and are
skipped. KSB-dialect D-records ("D;.;<art>;n;T;<module>") are long-text
LINKS, not "Merkmal: Wert" attributes — their modules are merged into the
article's long text (measured: always supplementary to the A-record link,
never the sole source).

Creates a catalog_import_batch (INACTIVE by default — the seed batch stays
pinned for the golden evals; activation is a deliberate switch) and one
catalog_product per A-record. Attribute enrichment reuses the same
normalization dictionaries as extraction: DN/PN from the short texts,
Werkstoff via `normalize_werkstoff` over the short texts and — component-
scoped to the Gehäuse clause — the T-record long texts (linked through
A-record field 12; a trim material like "Rückstellfeder aus 1.4310" must
never become the body werkstoff), Anschluss via compound-aware token scan
over an evidence hierarchy — structured "Anschlussart:" D-record, then the
variant-specific name, then the series long text (never pooled: series
prose describes internals like "Spindel mit Gewinde" and would poison
unambiguous names) — family via keyword map. Structured sub-variant
Merkmale (Sieb, Kegelausf., Regeler, ...) are stored as extra attributes:
not matcher vocabulary, but the matcher names them when an open candidate
set differs exactly there. Articles whose texts name a DN RANGE ("DN200-400")
get no single dn attribute — ranges are accessories/spares, not matchable
line items. Where the structured D-record PN contradicts the PN printed in
the short text (real ARI case: ANSI-flanged variants carry trade "PN20" =
Class 150 in the text, PN40 in the D-record), NO pn attribute is written
and the conflict is recorded in the description — flag, never guess.

Data source note: files are NOT committed to the repo (manufacturer price
lists; licensing). ARI: ari-armaturen.com -> Service -> Downloads ->
DATANORM.
"""

import argparse
import pathlib
import re
from decimal import Decimal

from sqlalchemy import delete, func, select

from app import normalization
from app.db import SessionLocal
from app.models import (
    CatalogImportBatch,
    CatalogProduct,
    MatchCandidate,
    QuoteLine,
    TenderPosition,
)
from app.normalization import normalize_werkstoff

# The family/anschluss prose vocabularies moved to app.normalization
# (T3: the tender LV harvester shares them verbatim). The importer keeps
# only its catalog-specific tiers: Rabattgruppen lines, WRG taxonomy,
# accessory gating.
FAMILY_KEYWORDS = normalization.FAMILY_TERMS

_DN_SINGLE_RE = re.compile(r"\bDN\s?(\d{1,3})\b(?!\s*[-/])")
_DN_RANGE_RE = re.compile(r"\bDN\s?\d{1,3}\s*[-/]\s*\d{1,3}\b")
_PN_RE = re.compile(r"\bPN\s?(\d{1,3})\b")
# Dual pressure rating in an ARTICLE name ("STAAL 40 AKD PN 25/40", KSB:
# 844 real articles): the valve satisfies BOTH classes -> pn list. Group
# names ("Grauguss PN6/PN16") are series ranges and never count.
_PN_DUAL_RE = re.compile(r"\bPN\s?(\d{1,3})\s*/\s*(?:PN\s?)?(\d{1,3})\b")

_fold = normalization.fold_text
_scan_anschluss = normalization.scan_anschluss

# folded once at import: every family/accessory find() runs on the same
# folded string, so positions stay comparable
_FAMILY_FOLDED = tuple((_fold(k), f) for k, f in FAMILY_KEYWORDS)


# ARI product lines -> families; only applied when the text isn't an
# accessory FOR that line (Thermo-Anzeige ZESA is not a Klappe).
LINE_FAMILIES = (
    ("zesa", "absperrklappe"), ("gesa", "absperrklappe"),
    ("ziva", "absperrklappe"), ("tri-con", "absperrklappe"),
    ("stobu", "absperrventil"), ("faba", "absperrventil"),
    ("euro-wedi", "absperrventil"),
    ("checko", "rueckschlagventil"), ("check", "rueckschlagventil"),
    ("safe", "sicherheitsventil"), ("stevi", "stellventil"),
    ("cona", "kondensatableiter"), ("strain", "schmutzfaenger"),
)
# DATANORM Preiseinheit -> how many units the stored price covers.
# 0 and 1 both mean "per piece" in the wild; anything not listed here is
# a code we have never seen and must not be guessed at.
_PRICE_UNITS = {"": 1, "0": 1, "1": 1, "2": 10, "3": 100, "4": 1000}

ACCESSORY_WORDS = ("anzeige", "dichtung", "adapter", "ersatz", "zubehör",
                   "antrieb", "stutzen", "konsole", "schlüssel", "hebel",
                   "getriebe", "verlängerung", "montage")
_ACCESSORY_FOLDED = tuple(_fold(w) for w in ACCESSORY_WORDS)

# Structured sub-variant D-record Merkmale -> attribute keys. These are
# NOT matcher vocabulary (the attribute layer only consults core/soft
# attrs) — they exist so open candidate sets can NAME what separates
# their members (Sieb, Kegelausführung, ...) instead of leaving the
# reviewer to compare rows.
SUBVARIANT_DIMS = (
    ("Kegelausf.", "kegelausfuehrung"), ("Sieb", "sieb"),
    ("Einsatz v.", "einsatz_von"), ("Regeler", "regler"),
    ("Einbaulage", "einbaulage"), ("Betätigung", "betaetigung"),
    ("Manschette", "manschette"), ("max. Temp.", "max_temp"),
    ("max. Differenzdruck", "max_differenzdruck"),
    # temperature ratings under other Merkmal names (real ARI file: 95x
    # "Temp.-Grenze: - 10 bis + 130 Grad C", 1x "Temp.Grenze:-10 bis 80
    # Grad C", 10x "Mediumtemperatur: -10 bis + 350 Grad C") — the
    # matcher reads both keys as T-limits (app.matching._PRODUCT_TEMP_KEYS)
    ("Temp.-Grenze", "temp_grenze"), ("Temp.Grenze", "temp_grenze"),
    ("Mediumtemperatur", "medium_temp"),
)
_R_CODE_RE = re.compile(r",\s*(R\d{1,2})\b")   # CONA orifice code in names


def parse_datanorm(path: pathlib.Path) -> list[dict]:
    """A-records + per-article D-records (structured attribute lines like
    'Nennweite: DN15') + shared T-record long-text modules (series-level
    descriptions, referenced from A-record field 12); encoding is DOS
    CP850, separator ';'."""
    text = path.read_bytes().decode("cp850", errors="replace")
    articles, dimensions, longtexts = [], {}, {}
    extra_modules: dict = {}
    for line in text.splitlines():
        if line.startswith("D;"):
            fields = line.split(";")
            # KSB dialect: D;<flag>;<art>;<n>;T;<module> is a long-text
            # LINK; ARI dialect carries "Merkmal: Wert" cells instead
            if (len(fields) > 5 and fields[4].strip() == "T"
                    and fields[5].strip()):
                extra_modules.setdefault(
                    fields[2].strip(), []).append(fields[5].strip())
                continue
            if len(fields) >= 7:
                pairs = dimensions.setdefault(fields[2].strip(), [])
                # D rows carry up to two "Merkmal: Wert" cells per line
                for cell in (fields[6:7] + fields[10:11]):
                    if cell and cell.strip():
                        pairs.append(cell.strip())
            continue
        if line.startswith("T;"):
            # T;<flag>;<module_id>;;<line#>;;<text>;<line#>;;<text>;
            fields = line.split(";")
            if len(fields) >= 7:
                segments = longtexts.setdefault(fields[2].strip(), [])
                for cell in (fields[6:7] + fields[9:10]):
                    if cell and cell.strip():
                        segments.append(cell.strip())
            continue
        if not line.startswith("A;"):
            continue
        fields = line.split(";")
        if len(fields) < 12:
            continue
        if fields[1].strip().upper() == "L":
            continue    # deletion record (KSB .099 style): no article data
        # A;<flag>;article_no;textkz;kurztext1;kurztext2;preiskz;
        #   preiseinheit;mengeneinheit;preis(cents);rabattgruppe;
        #   warengruppe;langtext-ref
        # Preiseinheit (field 7) says WHAT the price refers to: per 1,
        # per 10, per 100, per 1000. Ignoring it meant a supplier using
        # anything but per-1 got list prices 10/100/1000x too high, in
        # customer-facing quotes. Both real files we hold (ARI 1,827 and
        # KSB 32,121 articles) ship PE=0 exclusively, so this is latent
        # rather than active — but an UNKNOWN code must leave the
        # article honestly unpriced, never silently assumed per-1.
        price_unit = _PRICE_UNITS.get(fields[7].strip())
        raw_price = fields[9].strip()
        list_price = None
        if raw_price.isdigit() and price_unit is not None:
            list_price = (Decimal(raw_price) / 100 / price_unit)
        articles.append({
            "article_no": fields[2].strip(),
            "name": " ".join(p for p in (fields[4].strip(),
                                         fields[5].strip()) if p),
            "unit": fields[8].strip(),
            "price_unit_raw": fields[7].strip(),
            "list_price": list_price,
            "rabattgruppe": fields[10].strip(),
            "warengruppe": fields[11].strip(),
            "longtext_ref": fields[12].strip() if len(fields) > 12 else "",
        })
    for article in articles:
        article["dimensions"] = dimensions.get(article["article_no"], [])
        segments = list(longtexts.get(article["longtext_ref"], []))
        for module in extra_modules.get(article["article_no"], []):
            if module != article["longtext_ref"]:
                segments.extend(longtexts.get(module, []))
        article["longtext_segments"] = segments
    return articles


def parse_warengruppen(path: pathlib.Path) -> dict:
    """S;;<code>;<Klartextname>;;; -> {code: name}. The manufacturer's own
    product taxonomy (KSB: "AK" -> "20_Absperrklappen") — the most
    authoritative family evidence when the file ships one."""
    if not path.exists():
        return {}
    text = path.read_bytes().decode("cp850", errors="replace")
    groups = {}
    for line in text.splitlines():
        if line.startswith("S;"):
            fields = line.split(";")
            if len(fields) >= 4 and fields[2].strip() and fields[3].strip():
                groups[fields[2].strip()] = fields[3].strip()
    return groups


def parse_deletions(path: pathlib.Path) -> set:
    """Article numbers of deletion records ("A;L;<no>;...") in a .099
    file. Full snapshots reference already-removed articles here
    (measured: zero overlap with the KSB snapshot) — any overlap with an
    import is a data inconsistency worth surfacing."""
    if not path.exists():
        return set()
    text = path.read_bytes().decode("cp850", errors="replace")
    return {line.split(";")[2].strip() for line in text.splitlines()
            if line.startswith("A;L;")}


def read_auslauf(path: pathlib.Path) -> dict:
    """KSB ships an Auslaufartikel workbook: articles STILL in the price
    list but being phased out, with Auslaufdatum and (sometimes) a
    successor article. {article_no: (iso_date, successor_or_empty)}."""
    if not path.exists():
        return {}
    import openpyxl
    sheet = openpyxl.load_workbook(path, read_only=True).active
    rows = sheet.iter_rows(values_only=True)
    header = [str(c).strip() if c else "" for c in next(rows, [])]
    try:
        i_no = header.index("Artikelnummer")
        i_date = header.index("Auslaufdatum")
        i_succ = header.index("Nachfolgeartikelnummer")
    except ValueError:
        return {}
    entries = {}
    for row in rows:
        if row and row[i_no]:
            entries[str(row[i_no]).strip()] = (
                str(row[i_date] or "")[:10],
                str(row[i_succ] or "").strip())
    return entries


def auslauf_note(entry: tuple) -> str:
    date, successor = entry
    note = (f"Auslaufartikel (Auslaufdatum {date})" if date
            else "Auslaufartikel")
    if successor:
        note += f", Nachfolger: {successor}"
    return note


def load_files(paths: list) -> tuple:
    """All article files of one catalog + the companion RAB/WRG files
    found next to the first one."""
    articles = []
    for path in paths:
        articles.extend(parse_datanorm(path))
    base = paths[0]
    rabattgruppen = parse_rabattgruppen(base.with_suffix(".rab"))
    if not rabattgruppen:
        rabattgruppen = parse_rabattgruppen(base.parent / "DATANORM.RAB")
    warengruppen = parse_warengruppen(base.parent / "DATANORM.WRG")
    return articles, rabattgruppen, warengruppen


def parse_rabattgruppen(path: pathlib.Path) -> dict:
    """R;;<gruppe>;1;0;<Klartextname>; -> {gruppe: name}. The group names
    carry product line AND material ('ARI CHECKO-V Sphäroguss PN16')."""
    if not path.exists():
        return {}
    text = path.read_bytes().decode("cp850", errors="replace")
    groups = {}
    for line in text.splitlines():
        if line.startswith("R;"):
            fields = line.split(";")
            if len(fields) >= 6:
                groups[fields[2].strip()] = fields[5].strip()
    return groups


def enrich(article: dict, rabattgruppen: dict,
           warengruppen: dict | None = None) -> dict:
    """Family + dn/pn/werkstoff/anschluss, preferring the STRUCTURED
    D-record lines ('Nennweite: DN15') over prose, and mining the
    Rabattgruppe name for line + material. Same dictionaries as the
    extraction pipeline (normalize_werkstoff owns ALL material mapping)."""
    dimensions = article.get("dimensions", [])
    longtext_segments = article.get("longtext_segments", [])
    longtext = " ".join(longtext_segments)
    group_name = rabattgruppen.get(article["rabattgruppe"], "")
    text = article["name"]
    combined = " ".join([text, group_name])
    low = combined.lower()
    attributes: dict = {}

    # Family evidence: manufacturer's own Warengruppen taxonomy first
    # (authoritative; measured zero disagreements with name evidence on
    # KSB), then name/group keywords, then the product-line map.
    family = None
    # fold, not lower(): transliterated DATANORM spellings ("Rueck-
    # schlagklappe", "Verlaengerung fuer ...") must hit the umlaut
    # vocabulary — scan_family's rule. BOTH word lists fold together:
    # folding only the family side would turn "Zubehoer fuer
    # Rueckschlagklappe" from no family into a false valve.
    folded = _fold(combined)
    wrg_name = (warengruppen or {}).get(article.get("warengruppe", ""), "")
    if wrg_name:
        wrg_folded = _fold(wrg_name)
        family = next((fam for keyword, fam in _FAMILY_FOLDED
                       if keyword in wrg_folded), None)
    else:
        for keyword, fam in _FAMILY_FOLDED:
            position = folded.find(keyword)
            if position == -1:
                continue
            # The harvest side's accessory rule, applied to the CATALOG
            # too: an accessory word BEFORE the family term means the
            # article is a part FOR that valve, not the valve
            # ("Dichtungssatz für Absperrklappe DN100"). Without it such
            # rows entered the catalog as full valves and the matcher
            # could auto-choose a gasket set as the Absperrklappe.
            accessory_at = min((folded.find(word)
                                for word in _ACCESSORY_FOLDED
                                if folded.find(word) != -1), default=-1)
            if accessory_at != -1 and accessory_at < position:
                break
            family = fam
            break
    if family is None and not any(w in _fold(text)
                                  for w in _ACCESSORY_FOLDED):
        for line_name, fam in LINE_FAMILIES:
            if line_name in low:
                family = fam
                break

    structured_pn = None
    structured_anschluss = None
    for dim in dimensions:  # structured wins over prose
        m = re.match(r"Nennweite:\s*DN\s?(\d{1,3})$", dim)
        if m:
            attributes["dn"] = int(m.group(1))
        m = re.match(r"Nenndruck:\s*PN\s?(\d{1,3})$", dim)
        if m:
            structured_pn = int(m.group(1))
            attributes["pn"] = structured_pn
        if dim.startswith("Anschlussart:"):
            structured_anschluss = _scan_anschluss(dim.split(":", 1)[1])
        for merkmal, attr_key in SUBVARIANT_DIMS:
            if dim.startswith(merkmal + ":"):
                attributes[attr_key] = dim.split(":", 1)[1].strip()
    if "regler" not in attributes:
        m = _R_CODE_RE.search(text)
        if m:
            attributes["regler"] = m.group(1)
    if "dn" not in attributes and not _DN_RANGE_RE.search(text):
        dn_hits = {int(m) for m in _DN_SINGLE_RE.findall(text)}
        if len(dn_hits) == 1:
            attributes["dn"] = dn_hits.pop()
    if "pn" not in attributes:
        m = _PN_DUAL_RE.search(text)
        if m:
            attributes["pn"] = sorted({int(m.group(1)), int(m.group(2))})
        else:
            pn_hits = {int(m) for m in _PN_RE.findall(combined)}
            if len(pn_hits) == 1:
                attributes["pn"] = pn_hits.pop()

    # Structured PN contradicting the short text (ARI: ANSI variants carry
    # trade "PN20" = Class 150 in the text, PN40 in the D-record): no pn,
    # visible conflict note. Flag, never guess.
    pn_conflict = None
    name_pns = {int(m) for m in _PN_RE.findall(text)}
    for m in _PN_DUAL_RE.finditer(text):
        name_pns.update((int(m.group(1)), int(m.group(2))))
    if (structured_pn is not None and name_pns
            and structured_pn not in name_pns):
        attributes.pop("pn", None)
        listed = "/PN".join(str(p) for p in sorted(name_pns))
        pn_conflict = (f"PN-Konflikt: strukturiert PN{structured_pn}, "
                       f"Kurztext PN{listed}")

    # Werkstoff: short texts first; else an explicit "Werkstoff:" label in
    # the long text (KSB style); else the Gehäuse clause — component-
    # scoped, so trim materials ("Rückstellfeder aus 1.4310") can never
    # become the body material.
    material = normalize_werkstoff(combined)
    if material.status != "ok":
        labeled = [m.group(1) for seg in longtext_segments
                   if (m := re.match(r"Werkstoff\s*:\s*(.+)", seg))]
        if labeled:
            material = normalize_werkstoff(" ".join(labeled))
    if material.status != "ok":
        gehaeuse = [seg for seg in longtext_segments
                    if "gehäuse" in seg.lower() or "gehaeuse" in seg.lower()]
        if gehaeuse:
            material = normalize_werkstoff(" ".join(gehaeuse))
    if material.status == "ok":
        attributes["werkstoff"] = material.value

    # Anschluss evidence hierarchy: structured Anschlussart D-record, then
    # the variant-specific NAME, then the series-level long text — never
    # pooled: series prose describes internals ("Spindel mit Gewinde") and
    # would poison unambiguous names. Structured vs name disagreeing
    # (real ARI case: "Flanschen-CONA S" with "Anschlussart:
    # Gewindemuffen") is flagged like the PN conflicts, never arbitrated.
    anschluss_conflict = None
    name_anschluss = _scan_anschluss(text)
    if (structured_anschluss and name_anschluss
            and structured_anschluss != name_anschluss):
        anschluss_conflict = (
            f"Anschluss-Konflikt: strukturiert {structured_anschluss}, "
            f"Kurztext {name_anschluss}")
    else:
        anschluss = (structured_anschluss or name_anschluss
                     or _scan_anschluss(longtext))
        if anschluss is not None:
            attributes["anschluss"] = anschluss

    parts = [group_name, " · ".join(dimensions), longtext, pn_conflict,
             anschluss_conflict]
    description = " · ".join(p for p in parts if p) or None
    return {"family": family, "attributes": attributes,
            "description": description, "pn_conflict": pn_conflict,
            "anschluss_conflict": anschluss_conflict}


def run(paths: list, activate: bool) -> None:
    articles, rabattgruppen, warengruppen = load_files(paths)
    source = "DATANORM " + "+".join(p.name for p in paths)
    base_dir = paths[0].parent
    deletions = set()
    for deletion_file in sorted(base_dir.glob("DATANORM.099*")):
        deletions |= parse_deletions(deletion_file)
    auslauf = {}
    for workbook in sorted(base_dir.glob("Auslaufartikel*.xlsx")):
        auslauf.update(read_auslauf(workbook))
    session = SessionLocal()
    try:
        # Idempotent re-import: drop previous batches of the same files —
        # but ONLY those nothing points at. tender_position.match_batch_id
        # is an FK and match_candidate/quote_line reference the products,
        # so once anything has matched against a batch the old blanket
        # DELETE hit a ForeignKeyViolation and aborted the import of a
        # new price file. A referenced batch is kept (its pins stay
        # valid, past quotes keep their provenance) and the new import
        # simply becomes the newer batch.
        for old in session.execute(select(CatalogImportBatch).where(
                CatalogImportBatch.source_filename
                == source)).scalars().all():
            if old.active and not activate:
                # an inactive trial re-import used to delete (or switch
                # off) the LIVE batch of the same file, leaving matching
                # with no catalog at all ("kein aktiver catalog_import_
                # batch") — the live batch stays until one is activated
                print(f"Batch {old.id} bleibt aktiv (Neuimport ohne "
                      f"--activate)")
                continue
            pinned = session.execute(select(func.count()).select_from(
                TenderPosition).where(
                TenderPosition.match_batch_id == old.id)).scalar_one()
            used = session.execute(select(func.count()).select_from(
                MatchCandidate).join(
                CatalogProduct,
                MatchCandidate.product_id == CatalogProduct.id).where(
                CatalogProduct.import_batch_id == old.id)).scalar_one()
            quoted = session.execute(select(func.count()).select_from(
                QuoteLine).join(
                CatalogProduct,
                QuoteLine.product_id == CatalogProduct.id).where(
                CatalogProduct.import_batch_id == old.id)).scalar_one()
            if pinned or used or quoted:
                print(f"Batch {old.id} bleibt erhalten: referenziert von "
                      f"{pinned} LV-Position(en), {used} Match-Kandidat(en), "
                      f"{quoted} Angebotszeile(n)")
                old.active = False      # the NEW batch takes over
                continue
            session.execute(delete(CatalogProduct).where(
                CatalogProduct.import_batch_id == old.id))
            session.flush()
            session.delete(old)
        session.flush()
        batch = CatalogImportBatch(
            source_filename=source,
            row_count=len(articles), active=activate,
            notes="Importiert via scripts.import_datanorm")
        session.add(batch)
        session.flush()
        enriched_counts = {"family": 0, "dn": 0, "pn": 0, "werkstoff": 0,
                           "anschluss": 0}
        pn_conflicts = anschluss_conflicts = 0
        auslauf_count = 0
        deleted_but_present = deletions & {a["article_no"]
                                           for a in articles}
        for article in articles:
            extra = enrich(article, rabattgruppen, warengruppen)
            for key in ("dn", "pn", "werkstoff", "anschluss"):
                enriched_counts[key] += key in extra["attributes"]
            enriched_counts["family"] += extra["family"] is not None
            pn_conflicts += extra["pn_conflict"] is not None
            anschluss_conflicts += extra["anschluss_conflict"] is not None
            description = extra["description"]
            entry = auslauf.get(article["article_no"])
            if entry:
                auslauf_count += 1
                note = auslauf_note(entry)
                description = f"{description} · {note}" if description else note
            session.add(CatalogProduct(
                import_batch_id=batch.id,
                article_no=article["article_no"],
                name=article["name"][:255],
                description=description,
                product_family=extra["family"],
                attributes=extra["attributes"],
                list_price=article["list_price"],
                # the scope key of Rabattgruppe price rules — parsed all
                # along, but only its group NAME was ever used
                rabattgruppe=(article["rabattgruppe"] or None),
                unit=(article["unit"][:16] or None),
            ))
        if deleted_but_present:
            batch.notes = (f"{batch.notes} — WARNUNG: "
                           f"{len(deleted_but_present)} Artikel sind laut "
                           f".099 gelöscht, aber im Import enthalten")
        session.commit()
        print(f"batch {batch.id} ({'ACTIVE' if activate else 'inactive'}): "
              f"{len(articles)} articles")
        print("enrichment coverage: " + ", ".join(
            f"{k} {v}/{len(articles)}" for k, v in enriched_counts.items()))
        print(f"pn conflicts flagged (kein pn-Attribut): {pn_conflicts}")
        print(f"anschluss conflicts flagged (kein anschluss-Attribut): "
              f"{anschluss_conflicts}")
        if deletions:
            print(f"deletions (.099): {len(deletions)}, davon im Import: "
                  f"{len(deleted_but_present)}"
                  + (" — WARNUNG" if deleted_but_present else ""))
        if auslauf:
            print(f"auslaufartikel markiert: {auslauf_count}/{len(auslauf)} "
                  f"(Beschreibung trägt Auslaufdatum/Nachfolger)")
    finally:
        session.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("paths", type=pathlib.Path, nargs="+",
                    help="article files of ONE catalog (KSB: DATANORM.001 "
                         "DATANORM.002.001); RAB/WRG are picked up from "
                         "the first file's directory")
    ap.add_argument("--activate", action="store_true",
                    help="make this the pinned matching batch (default: "
                         "inactive — seed batch stays pinned)")
    args = ap.parse_args()
    run(args.paths, args.activate)
