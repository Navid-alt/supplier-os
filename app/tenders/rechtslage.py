"""Austrian procurement-law facts the tender desk relies on (E4 —
the T4 'verify before encoding' items). ONLY verified facts live here,
each with its primary source and retrieval date; anything not verified
stays out of the code (never invent legal facts).

Verified 2026-09-25 on RIS (Rechtsinformationssystem des Bundes):

  Vergaberechtsgesetz 2026 = BGBl. I Nr. 8/2026, ausgegeben 27.02.2026
    https://www.ris.bka.gv.at/Dokumente/BgblAuth/BGBLA_2026_I_8/BGBLA_2026_I_8.html
    - § 376 Abs. 6 Z 1 BVergG 2018: most amended provisions (incl.
      §§ 46, 79, 213) in force "mit dem der Kundmachung folgenden
      Monatsersten" = 2026-03-01; Schwellenwerteverordnung 2025 repealed
      at the same time
    - § 376 Abs. 6 Z 2: Bekanntmachungs-/eForms provisions (§§ 54 ff,
      Anhänge VI-VIII, XX) in force 2026-10-01
    - § 376 Abs. 6 Z 5 lit. a: "Bereits eingeleitete Vergabeverfahren
      sind nach der zum Zeitpunkt der Einleitung des jeweiligen
      Vergabeverfahrens geltenden Rechtslage zu Ende zu führen." — THE
      old/new-law branch, keyed on the procedure's Einleitung
  § 79 BVergG 2018 (Zeitpunkt des Vorliegens der Eignung)
    https://www.ris.bka.gv.at/NormDokument.wxe?Abfrage=Bundesnormen&Gesetzesnummer=20010295&Paragraf=79
    - both versions: Eignung spätestens bei Angebotsöffnung (offenes
      Verfahren) / Ablauf der Teilnahmeantragsfrist (nicht offenes und
      Verhandlungsverfahren mit Bekanntmachung) — Abs. 1
    - NEW Abs. 2 (idF BGBl. I Nr. 8/2026): Zuverlässigkeit and
      Leistungsfähigkeit (§ 80 Abs. 1 Z 2 bis 4) may instead exist by
      the deadline set for submitting/completing Nachweise (§ 80 Abs. 3),
      the database access (§ 80 Abs. 5) or the Mängelbehebungsfrist;
      the old version had only Abs. 1
  Direktvergabe thresholds, Liefer-/Dienstleistungsaufträge:
    - § 46 Abs. 2 Z 2 idF BGBl. I Nr. 8/2026 (öffentliche AG): below
      "den in § 12 Abs. 1 Z 1 genannten Betrag"; § 12 Abs. 1 Z 1 =
      140 000 Euro per Kundmachung BGBl. II Nr. 214/2026 (ausgegeben
      20.07.2026, anzuwenden ab 01.01.2026, DelVO (EU) 2025/2152)
      https://www.ris.bka.gv.at/Dokumente/BgblAuth/BGBLA_2026_II_214/BGBLA_2026_II_214.html
    - § 213 Abs. 2 Z 2 idF BGBl. I Nr. 8/2026 (Sektorenauftraggeber):
      150 000 Euro
    - before: Schwellenwerteverordnung 2025, BGBl. II Nr. 167/2025, § 1
      Z 3 and Z 4: 143 000 Euro for §§ 46 Abs. 2 and 213 Abs. 2, for
      procedures initiated from 22.07.2025
      https://www.ris.bka.gv.at/Dokumente/BgblAuth/BGBLA_2025_II_167/BGBLA_2025_II_167.html
    The '143k vs 144k' contradiction of the T4 research resolves as:
    144 000 is the UNADJUSTED statutory figure printed in § 12 Abs. 1
    Z 1, 143 000 the 2024-25 adjusted value (and the SchwellenwerteVO-
    2025 Direktvergabe value), and neither applies to procedures
    initiated from 2026-03-01: public 140 000, sector 150 000.
    No pipeline stage consumes these thresholds yet (Direktvergaben are
    never advertised, so the radar never sees one) — recorded as data
    for the first rule that needs them.

The Einleitung itself is not in any notice we ingest: the earliest
competition notice's publication date is used as a PROXY. A notice
published before 2026-03-01 proves an earlier Einleitung; one published
shortly after it does not prove a later one (dispatch precedes
publication), so a boundary window reads 'unklar' — flag, never guess."""

import uuid
from datetime import date, datetime, timedelta

from sqlalchemy import or_, select

from app.time_utils import VIENNA

VERGRG_2026_IN_FORCE = date(2026, 3, 1)
VERGRG_2026_SOURCE = ("BGBl. I Nr. 8/2026 (Vergaberechtsgesetz 2026), "
                      "§ 376 Abs. 6 BVergG 2018")
# heuristic buffer, NOT law: publication this close after the switch
# cannot tell which law governs (see module docstring)
BOUNDARY_DAYS = 14

# (initiated from, initiated until incl. or None, public EUR, sector EUR,
#  source) — Liefer-/Dienstleistungsaufträge only; verified above
DIREKTVERGABE_LIEFER_AT = (
    (date(2025, 7, 22), date(2026, 2, 28), 143_000, 143_000,
     "Schwellenwerteverordnung 2025, BGBl. II Nr. 167/2025, § 1 Z 3/4"),
    (date(2026, 3, 1), None, 140_000, 150_000,
     "§ 46 Abs. 2 Z 2 iVm § 12 Abs. 1 Z 1 (Kundmachung BGBl. II "
     "Nr. 214/2026) bzw. § 213 Abs. 2 Z 2 BVergG 2018 idF BGBl. I "
     "Nr. 8/2026"),
)


def direktvergabe_schwelle_liefer(eingeleitet: date, sektor: bool
                                  ) -> tuple[int, str] | None:
    """(EUR, source) for an Austrian supply contract initiated on that
    day; None outside the verified windows (never an extrapolation)."""
    for start, end, public, sector, source in DIREKTVERGABE_LIEFER_AT:
        if eingeleitet >= start and (end is None or eingeleitet <= end):
            return (sector if sektor else public), source
    return None


def at_rechtslage(eingeleitet_proxy: date | None) -> dict:
    """The VergRG-2026 branch for one Austrian procedure. The input is
    the publication-date proxy described in the module docstring."""
    if eingeleitet_proxy is None:
        return {"regime": "unbekannt",
                "text": "Rechtslage offen — keine Bekanntmachung mit "
                        "Datum erfasst (Einleitung unbekannt)"}
    if eingeleitet_proxy < VERGRG_2026_IN_FORCE:
        return {"regime": "alt",
                "text": f"BVergG 2018 in der Fassung VOR dem "
                        f"Vergaberechtsgesetz 2026 (bekannt gemacht "
                        f"{eingeleitet_proxy.isoformat()}, eingeleitet vor "
                        f"01.03.2026; {VERGRG_2026_SOURCE} Z 5 lit. a) — "
                        f"Eignung vollständig zum Stichtag (§ 79 aF)"}
    if eingeleitet_proxy < VERGRG_2026_IN_FORCE + timedelta(
            days=BOUNDARY_DAYS):
        return {"regime": "unklar",
                "text": f"Rechtslage unklar — bekannt gemacht "
                        f"{eingeleitet_proxy.isoformat()}, knapp nach dem "
                        f"Inkrafttreten des Vergaberechtsgesetzes 2026 "
                        f"(01.03.2026): Einleitungsdatum prüfen"}
    return {"regime": "neu",
            "text": f"BVergG 2018 idF Vergaberechtsgesetz 2026 (BGBl. I "
                    f"Nr. 8/2026; bekannt gemacht "
                    f"{eingeleitet_proxy.isoformat()}) — Befugnis zum "
                    f"Stichtag (§ 79 Abs. 1); Zuverlässigkeit und "
                    f"Leistungsfähigkeit spätestens bis zur Nachweis- "
                    f"bzw. Mängelbehebungsfrist (§ 79 Abs. 2)"}


def procedure_published(session, procedure) -> date | None:
    """Earliest publication date (Vienna) among the procedure's
    COMPETITION notices — the Einleitung proxy. A prior-information
    notice does not start a procedure and a result notice comes after;
    neither counts."""
    from app.models import TenderCriterion, TenderEvent, TenderNotice
    founding = []
    for detail in session.execute(select(TenderEvent.detail).where(
            TenderEvent.procedure_id == procedure.id,
            TenderEvent.event == "founded")).scalars():
        try:
            founding.append(uuid.UUID((detail or {})["founding_notice"]))
        except (KeyError, TypeError, ValueError):
            continue
    notice_ids = select(TenderCriterion.notice_id).where(
        TenderCriterion.procedure_id == procedure.id)
    conditions = [TenderNotice.id.in_(notice_ids)]
    if founding:
        conditions.append(TenderNotice.id.in_(founding))
    if not procedure.procedure_key.startswith(("notice:", "kerndaten:")):
        conditions.append(TenderNotice.procedure_id ==
                          procedure.procedure_key)
    earliest: datetime | None = session.execute(
        select(TenderNotice.publication_date).where(
            or_(*conditions),
            TenderNotice.notice_type == "competition",
            TenderNotice.publication_date.is_not(None),
        ).order_by(TenderNotice.publication_date).limit(1)).scalar()
    return earliest.astimezone(VIENNA).date() if earliest else None


def rechtslage_for(session, procedure) -> dict | None:
    """AT procedures only — the VergRG is Austrian law; for any other
    buyer country there is nothing to branch on."""
    if procedure.buyer_country != "AT":
        return None
    return at_rechtslage(procedure_published(session, procedure))
