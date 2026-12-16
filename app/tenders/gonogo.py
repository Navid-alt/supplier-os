"""Deterministic go/no-go engine (T4e, ratified 2026-08-06).

Rules over criterion rows × procedure facts × the static company
profile. NO LLM anywhere in the verdict — the LLM extracts criteria
(eval-gated, T4d), rules decide, a HUMAN commits. Verdict vocabulary
(ratified): go | no-go | conditional | unknown. Every verdict carries
creation-time German reasons (matcher-reasoning philosophy).

Rule discipline:
  - a rule fires only on facts it actually has: an unfilled profile
    field yields an UNKNOWN flag, never a pass and never a fail
  - hard fails carry their ESCAPE HATCHES as flags (Eignungsleihe §47
    VgV, Bietergemeinschaft, Nachforderung §56 VgV, PQ-Register) —
    a no-go with a named way back is a decision aid, a silent fail is
    a lost tender
  - criteria still sitting unread in the Vergabeunterlagen cap the
    verdict at 'unknown' — deciding on a fraction of the criteria
    would be a guess with extra steps

The token scans below run on VERBATIM criterion text. They detect the
presence of a demand ("ISO 9001", "Präqualifikation", "Referenzen"),
never its threshold values — thresholds are the LLM tier's job and
arrive as structured criteria in a later extraction run.
"""

from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import select

from app.models import TenderEvent, TenderProcedure
from app.time_utils import VIENNA

_ISO9001 = ("iso 9001", "iso9001", "din en iso 9001")
_REFERENZ = ("referenz",)
_PQ = ("präqualifi", "praequalifi", "pq-", "amtliches verzeichnis",
       "avpq", "ankö", "ankoe")
_QES = ("qualifizierte elektronische signatur", "qualifizierten "
        "elektronischen signatur", "qes")
# "5k" alone is a substring of ordinary valve/pump text — "5kg",
# "Typ 5K-300", "Baureihe 5K" all matched, and with a profile stating
# russia_declaration_clean=False that produced a false NO-GO on a
# perfectly biddable tender. The article is only ever cited with its
# legal context, so require it.
_RUSSIA = ("833/2014", "art. 5k", "art 5k", "artikel 5k", "art.5k",
           "russland", "russische")


DEMO_VERDICT_MARK = ("DEMO — beruht auf fiktivem Firmenprofil bzw. "
                     "DEMO-Nachweisen, kein echtes Urteil")


@dataclass
class Verdict:
    verdict: str            # go | no-go | conditional | unknown
    reasons: str            # German, creation-time


EXCERPT_CHARS = 160


def _excerpt(text: str, limit: int = EXCERPT_CHARS) -> str:
    """The first missing item in the verdict line. A reason reads
    '<Nachweis>: <Befund> — <Detail>'; a long one is cut at its last
    clause boundary (' — ') inside the limit, else at a word, so the
    finding keeps its number ('DN 300 unter gefordertem 500') instead of
    ending mid-phrase — and stays translatable phrase by phrase."""
    if len(text) <= limit:
        return text
    head = text[:limit]
    clause = head.rfind(" — ")
    if clause > limit // 2:
        return head[:clause]
    word = head.rfind(" ")
    return (head[:word] if word > 0 else head) + " …"


def _check_deadline(
    procedure: TenderProcedure, profile: dict, now: datetime,
    fails: list[str], flags: list[str], unknowns: list[str], passes: list[str],
) -> None:
    frist = {"teilnahme": "Teilnahmeantragsfrist",
             "angebot": "Angebotsfrist"}.get(
                 procedure.deadline_kind or "", "Frist"
             )
    if procedure.deadline is not None:
        local_day = procedure.deadline.astimezone(VIENNA).date().isoformat()
        latest = getattr(procedure, "deadline_latest", None)
        if procedure.deadline < now and latest is not None and latest > now:
            flags.append(
                f"{frist} für einzelne Lose abgelaufen ({local_day}) — "
                f"weitere Lose offen bis "
                f"{latest.astimezone(VIENNA):%d.%m.%Y %H:%M} (Wien)")
        elif procedure.deadline < now:
            fails.append(f"{frist} abgelaufen ({local_day}) ✗")
        else:
            local = procedure.deadline.astimezone(VIENNA)
            passes.append(f"{frist} bis {local:%d.%m.%Y %H:%M} (Wien) ✓")
            if (procedure.deadline - now).days < 7 \
                    and profile.get("qes_available") is not True:
                flags.append(f"unter 7 Tage {frist} und QES-Verfügbarkeit "
                             f"unklar — Vorlaufzeit prüfen")
        if procedure.deadline_kind == "teilnahme":
            flags.append("zweistufiges Verfahren: zuerst Teilnahmeantrag "
                         "mit Eignungsnachweisen — die Angebotsfrist folgt "
                         "mit der Aufforderung zur Angebotsabgabe")
    elif getattr(procedure, "deadline_anomaly", None):
        unknowns.append(f"Frist unplausibel: {procedure.deadline_anomaly}")
    else:
        unknowns.append("keine Frist bekannt")


def _check_unread_documents(
    session, procedure: TenderProcedure, criteria: list, unknowns: list[str],
) -> None:
    in_documents = any(
        (detail or {}).get("criteria_in_documents")
        for detail in session.execute(select(TenderEvent.detail).where(
            TenderEvent.procedure_id == procedure.id,
            TenderEvent.event == "criteria_run")).scalars())
    documents_read = any(c.source_tier == "document" for c in criteria)
    docs_open = any(c.code == "none-found" for c in criteria) or \
        procedure.status == "docs_pending" or \
        (in_documents and not documents_read)
    if docs_open:
        unknowns.append("Kriterien (teilweise) ungelesen in den "
                        "Vergabeunterlagen")


def _check_criteria_signals(
    criteria: list, profile: dict, scan_certs: bool,
    fails: list[str], flags: list[str], unknowns: list[str], passes: list[str],
) -> None:
    text_of = " ".join(
        f"{c.verbatim_quote or ''} {c.description or ''}".lower()
        for c in criteria)

    if scan_certs and any(t in text_of for t in _ISO9001):
        certs = [c.lower() for c in (profile.get("certs") or [])]
        if any("9001" in c for c in certs):
            passes.append("ISO 9001 gefordert — vorhanden ✓")
        elif profile.get("certs") is None or not certs:
            unknowns.append("ISO 9001 gefordert — Zertifikatslage im "
                            "Profil nicht gepflegt")
        else:
            fails.append("ISO 9001 gefordert — nicht im Profil ✗")
            flags.append("Ausweg: gleichwertige QM-Nachweise sind "
                         "zuzulassen (§ 49 VgV / § 87 BVergG)")

    if scan_certs and any(t in text_of for t in _REFERENZ):
        flags.append("Referenzen gefordert — Vergleichbarkeit erst mit "
                     "der Referenzbibliothek (T5) prüfbar; Ausweg: "
                     "Eignungsleihe § 47 VgV (Hersteller)")

    if scan_certs and any(t in text_of for t in _PQ):
        registers = profile.get("pq_registers") or []
        if registers:
            passes.append(f"Präqualifikation angesprochen — Eintrag "
                          f"vorhanden ({', '.join(registers)}) ✓")
        else:
            flags.append("Präqualifikation angesprochen — kein "
                         "PQ-Eintrag im Profil (AVPQ/ANKÖ nachrüstbar, "
                         "Einzelnachweise bleiben zulässig)")

    if any(t in text_of for t in _RUSSIA):
        clean = profile.get("russia_declaration_clean")
        if clean is True:
            passes.append("Russland-Erklärung (Art. 5k) abgebbar ✓")
        elif clean is False:
            fails.append("Russland-Bezug laut Profil — Erklärung nach "
                         "Art. 5k VO 833/2014 nicht abgebbar ✗")
        else:
            unknowns.append("Russland-Erklärung gefordert — "
                            "Eigentümerstruktur im Profil nicht erfasst")

    # Check per criterion rather than joined text so exclusion wording from
    # another criterion cannot combine with a discretionary Nachforderung note.
    kein_nachforderung = any(
        "nachforderung" in text
        and ("ausgeschlossen" in text or "keine nachforderung" in text)
        for text in (f"{c.verbatim_quote or ''} {c.description or ''}"
                     .lower() for c in criteria))
    if kein_nachforderung:
        flags.append("Nachforderung ausgeschlossen — fehlende "
                     "Unterlagen wären fatal, besondere Sorgfalt")


def _check_evidence_coverage(
    coverage, flags: list[str], unknowns: list[str], passes: list[str],
) -> None:
    if coverage is None:
        return
    if coverage.fehlt:
        first = next((r["reasons"] for r in coverage.rows
                      if r["status"] == "fehlt"), "")
        flags.append(f"{coverage.fehlt} Nachweis(e) fehlen "
                     f"(u.a.: {_excerpt(first)})")
    if coverage.beschaffbar:
        flags.append(f"{coverage.beschaffbar} Nachweis(e) "
                     f"beschaffbar (Erklärungen/Anforderungen)")
    if coverage.unklar:
        unknowns.append(f"{coverage.unklar} Nachweis(e) nur "
                        f"menschlich prüfbar")
    if coverage.gedeckt:
        passes.append(f"{coverage.gedeckt} Nachweis(e) liegen "
                      f"gültig vor ✓")


def assess_procedure(session, procedure: TenderProcedure,
                     profile: dict, coverage=None,
                     now: datetime | None = None) -> Verdict:
    """coverage = an evidence MatchSummary (T5). Evidence gaps are
    FIXABLE, so they flag (conditional), never hard-fail; unklar rows
    keep the verdict honest at unknown. The engine stays the single
    verdict authority — the matcher only reports."""
    from app.tenders.assess import authoritative_criteria
    from app.tenders.profile import is_demo_procedure, profile_for
    demo_scope = is_demo_procedure(session, procedure)
    profile = profile_for(session, procedure, profile)
    criteria = authoritative_criteria(session, procedure)
    now = now or datetime.now(timezone.utc)
    fails: list[str] = []
    flags: list[str] = []
    unknowns: list[str] = []
    passes: list[str] = []

    _check_deadline(procedure, profile, now, fails, flags, unknowns, passes)
    _check_unread_documents(session, procedure, criteria, unknowns)
    # With evidence coverage present, cert/reference/PQ token scans are
    # subsumed by the matcher to avoid double-counting gaps.
    _check_criteria_signals(
        criteria, profile, coverage is None, fails, flags, unknowns, passes)
    _check_evidence_coverage(coverage, flags, unknowns, passes)

    if fails:
        verdict = "no-go"
    elif unknowns:
        verdict = "unknown"
    elif flags:
        verdict = "conditional"
    else:
        verdict = "go"

    parts = fails + unknowns + flags + passes
    if not criteria:
        parts.append("keine Kriterien erfasst")
    reasons = " · ".join(parts) or "keine bewertbaren Fakten"
    if flags and verdict == "no-go":
        reasons += " — Auswege benannt, menschliche Entscheidung"
    if demo_scope or (coverage is not None and getattr(coverage, "demo", False)):
        reasons = f"{DEMO_VERDICT_MARK} · {reasons}"
    return Verdict(verdict=verdict, reasons=reasons)
