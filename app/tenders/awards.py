"""Winner intelligence extraction (M12 step T2): result notices ->
tender_award rows.

Awards are extracted at ingest time from the SAME payload the radar
archives — and only for RELEVANT result notices, so the registry never
fills with tobacco concessions (re-derivable from raw payloads if the
relevance filter ever changes). Extraction is per-source because the
award vocabularies differ:

  ted        winner-name (per-language object of arrays spanning lots),
             total-value / result-value-notice, winner-decision-date,
             contract-duration-*-lot and duration-period-*-lot arrays
  kerndaten  repeated AWARD_CONTRACT blocks: CONTRACTOR names,
             VAL_TOTAL@CURRENCY, DATE_CONCLUSION_CONTRACT; DURATION and
             DATE_START/DATE_END live under OBJECT_CONTRACT; framework
             status does not exist in the Kerndaten vocabulary -> None
  doee       organisation rows with organisationRole=='winner',
             contract.csv (winnerDecisionDate, contractConclusionDate,
             contractFrameworkAgreement = BT-768), noticeResult values,
             duration.csv start/end/period rows

Expiry is three-tier and NEVER guessed (ratified): an explicit end date
-> expiry_basis 'explizit'; start + stated duration -> 'berechnet';
otherwise no end date — the report's watch list works by award age
instead. Unknown duration units are dropped, not interpreted.
"""

import calendar
import json
import logging
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from sqlalchemy import select

from app.models import TenderAward, TenderNotice
from app.tenders import safexml, ted
from app.tenders.kerndaten import _local, _parse_dt, _text

_UNIT_MONTHS = {"MONTH": 1, "MON": 1, "MONAT": 1,
                "YEAR": 12, "ANN": 12, "JAHR": 12,
                "DAY": None, "TAG": None,       # sub-month units handled
                "WEEK": None, "WOCHE": None}    # separately below

# a stated duration beyond 50 years is a placeholder (real rows carry
# 999/9999 months), not a contract term — computing an expiry from it
# would put fantasy dates on the report
MAX_DURATION_MONTHS = 600


def _fold(text: str | None) -> str | None:
    if not text:
        return None
    return " ".join(text.lower().replace("ß", "ss").replace("ä", "ae")
                    .replace("ö", "oe").replace("ü", "ue").split())[:255]


def _duration_months(value, unit) -> int | None:
    try:
        number = float(str(value).replace(",", "."))
    except (TypeError, ValueError):
        return None
    unit = (unit or "").strip().upper()
    if unit in ("DAY", "TAG"):
        months = round(number / 30)
    elif unit in ("WEEK", "WOCHE"):
        months = round(number * 7 / 30)
    else:
        factor = _UNIT_MONTHS.get(unit)
        if factor is None:
            return None                  # unknown unit: never interpreted
        months = round(number * factor)
    if not 0 < months <= MAX_DURATION_MONTHS:
        return None                      # zero/negative/placeholder junk
    return months


def _add_months(moment: datetime, months: int) -> datetime:
    month_index = moment.month - 1 + months
    year = moment.year + month_index // 12
    month = month_index % 12 + 1
    day = min(moment.day, calendar.monthrange(year, month)[1])
    return moment.replace(year=year, month=month, day=day)


def compute_expiry(contract_start, contract_end,
                   duration_months) -> tuple[datetime | None, str | None]:
    if contract_end is not None:
        return contract_end, "explizit"
    if contract_start is not None and duration_months:
        computed = _add_months(contract_start, duration_months)
        if not 1900 <= computed.year <= 2200:
            return None, None   # the wild-date guard applies to dates
        return computed, "berechnet"    # we COMPUTE, too
    return None, None


def _money(value) -> Decimal | None:
    if isinstance(value, list):          # TED ships some fields as arrays
        value = value[0] if len(value) == 1 else None
    if value is None or str(value).strip() == "":
        return None
    try:
        amount = Decimal(str(value).strip())
    except InvalidOperation:
        return None
    # ≤ 1 is a PLACEHOLDER, not a price: eForms makes the result value a
    # required field and buyers who will not disclose it enter 1.
    # Measured on a real notice in our niche (MA 31 Wien, Schieber DN25-
    # 60, TED 85105-2025): NoticeResult/TotalAmount = 1 EUR while the
    # winning tender carried 1,725,949.14 — stored as-is it would read
    # as a one-euro contract. Unknown is the honest value.
    return amount if amount > 1 else None


# ------------------------------------------------------------------- TED

def _lang_list(value) -> list[str]:
    if not isinstance(value, dict):
        return [str(value)] if value else []
    for lang in ("deu", *sorted(value)):
        raw = value.get(lang)
        if isinstance(raw, str):
            return [raw]
        if raw:
            return [str(v) for v in raw if v]
    return []


def _latest_ted_date(values) -> datetime | None:
    parsed = [ted._parse_ted_date(v) for v in (values or [])]
    parsed = [p for p in parsed if p is not None]
    return max(parsed) if parsed else None


def _first_scalar(value):
    if isinstance(value, list):
        return value[0] if value else None
    return value


def _from_ted(payload: dict) -> list[dict]:
    winners = _lang_list(payload.get("winner-name"))
    if not winners:
        return []
    starts = payload.get("contract-duration-start-date-lot") or []
    period_values = payload.get("duration-period-value-lot") or []
    period_units = payload.get("duration-period-unit-lot") or []
    # computed-expiry inputs only when UNAMBIGUOUS (exactly one lot pair);
    # multi-lot arrays flatten independently and pairing the earliest
    # start with lot 0's duration would fabricate a date — flag-never-
    # guess applies to computed dates too
    start = duration = None
    if len(starts) == 1:
        start = ted._parse_ted_date(starts[0])
    if (len(period_values) == 1 and len(period_units) == 1):
        duration = _duration_months(period_values[0], period_units[0])
    # value and currency ALWAYS travel as a pair from the same field family
    value = _money(payload.get("total-value"))
    currency = _first_scalar(payload.get("total-value-cur"))
    if value is None:
        value = _money(payload.get("result-value-notice"))
        currency = _first_scalar(payload.get("result-value-cur-notice"))
    return [{
        "lot_id": None,                  # TED arrays flatten lots; per-lot
                                         # pairing is unreliable -> notice
                                         # level, honestly
        "winner_name": " · ".join(winners),
        "value": value,
        "currency": currency if value is not None else None,
        # per-lot array (a decision date per lot): LATEST — the
        # procedure is decided when its last lot is; a bare
        # _parse_ted_date(list) returned None and hid the award from
        # the age-based watch list entirely
        # winner-decision-date is optional in eForms and often absent;
        # the contract CONCLUSION date (BT-145) is then the best real
        # date — without it the award had no date at all and dropped
        # out of the age-based watch list
        "award_date": _latest_ted_date(
            payload.get("winner-decision-date")
            if isinstance(payload.get("winner-decision-date"), list)
            else [payload.get("winner-decision-date")])
        or _latest_ted_date(
            payload.get("contract-conclusion-date")
            if isinstance(payload.get("contract-conclusion-date"), list)
            else [payload.get("contract-conclusion-date")]),
        "contract_start": start,
        # LATEST lot end: the deadline convention (earliest) inverts for
        # contract ends — a renewal report must keep the award visible
        # until the LONGEST-running lot expires, never drop it when the
        # first lot does
        "contract_end": _latest_ted_date(
            payload.get("contract-duration-end-date-lot")),
        "duration_months": duration if start is not None else None,
        "framework": ted._framework(payload),
    }]


# ------------------------------------------------------------- Kerndaten

def _from_kerndaten(xml_payload: str) -> list[dict]:
    try:
        root = safexml.fromstring(xml_payload.encode("utf-8"))
    except ET.ParseError:
        return []
    blocks = [node for node in root.iter()
              if _local(node.tag) == "AWARDED_CONTRACT"]
    # OBJECT_CONTRACT-level duration/start/end describe the procedure —
    # safe to attach only when there is exactly ONE awarded contract;
    # with several lots the mapping is unknown and stays empty
    duration = start = end = None
    if len(blocks) == 1:
        duration_node = next((n for n in root.iter()
                              if _local(n.tag) == "DURATION"), None)
        if duration_node is not None:
            duration = _duration_months(duration_node.text,
                                        duration_node.get("TYPE"))
        start = _parse_dt(_text(root, "OBJECT_CONTRACT", "OBJECT_DESCR",
                                "DATE_START"))
        end = _parse_dt(_text(root, "OBJECT_CONTRACT", "OBJECT_DESCR",
                              "DATE_END"))
    awards = []
    for block in blocks:
        contractors = [
            (node.text or "").strip()
            for node in block.iter()
            if _local(node.tag) == "OFFICIALNAME" and node.text]
        value_node = next((n for n in block.iter()
                           if _local(n.tag) == "VAL_TOTAL"), None)
        conclusion = next((n.text for n in block.iter()
                           if _local(n.tag) == "DATE_CONCLUSION_CONTRACT"),
                          None)
        if not contractors:
            continue
        awards.append({
            "lot_id": None,
            "winner_name": " · ".join(contractors),
            "value": _money(value_node.text if value_node is not None
                            else None),
            "currency": (value_node.get("CURRENCY")
                         if value_node is not None else None),
            "award_date": _parse_dt(conclusion),
            "contract_start": start,
            "contract_end": end,
            "duration_months": duration,
            "framework": None,           # not in the Kerndaten vocabulary
        })
    return awards


# ------------------------------------------------------------------ DÖE

def _first(rows: list[dict], column: str):
    for row in rows or []:
        value = (row.get(column) or "").strip()
        if value:
            return value
    return None


def _from_doee(payload: dict) -> list[dict]:
    winners = payload.get("winners") or []
    contracts = payload.get("contracts") or []
    durations = payload.get("durations") or []
    result = payload.get("notice_result") or {}
    if not winners and not contracts:
        return []
    # BT-768 is a boolean-ish codelist: exact values only — the naive
    # substring probe classified "false" as a framework ("fa" ⊂ "false")
    framework = None
    fa_values = {(c.get("contractFrameworkAgreement") or "").strip().lower()
                 for c in contracts} - {""}
    if fa_values & {"true", "fa-w-rc", "fa-wo-rc", "fa-mix"}:
        framework = True
    elif fa_values <= {"false", "none"} and fa_values:
        framework = False
    award_date = _first(contracts, "winnerDecisionDate") \
        or _first(contracts, "contractConclusionDate")
    # duration fields must come from ONE row — harvesting each column
    # independently across lot rows pairs lot A's number with lot B's
    # unit. Notice-level row preferred; a single lot row is unambiguous;
    # several lot rows without a notice-level row stay empty.
    notice_level = [d for d in durations
                    if not (d.get("lotIdentifier") or "").strip()]
    row = notice_level[0] if notice_level else (
        durations[0] if len(durations) == 1 else {})
    start = (row.get("durationStartDate") or "").strip() or None
    end = (row.get("durationEndDate") or "").strip() or None
    duration = _duration_months(
        (row.get("durationPeriod") or "").strip() or None,
        (row.get("durationPeriodUnit") or "").strip() or None)

    def _dt(value):
        if not value:
            return None
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        if not 1900 <= parsed.year <= 2200:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed

    return [{
        "lot_id": None,
        "winner_name": " · ".join(winners) if winners else None,
        "value": _money(result.get("noticeValue")
                        or result.get("noticeFrameworkValue")),
        "currency": (result.get("noticeValueCurrency")
                     or result.get("noticeFrameworkValueCurrency")
                     or "").strip() or None,
        "award_date": _dt(award_date),
        "contract_start": _dt(start),
        "contract_end": _dt(end),
        "duration_months": duration,
        "framework": framework,
    }]


# ---------------------------------------------------- eForms (AT from 10/26)

# BT-765 framework-agreement codes: anything but 'none' is a framework
_FRAMEWORK_CODES = {"none": False, "fa-wo-rc": True, "fa-w-rc": True,
                    "fa-mix": True}


def _renewal_note(project) -> str | None:
    """BT-58 (max renewals) + BT-57 (German description) of one lot's
    ProcurementProject, as the operator should read it. Six of eight real
    MA 31 award notices end 2027-12-31 with up to three 1-year renewals
    to 2030 — the watch list showed a definitive 2027. None when the
    notice states no renewal (or explicitly zero)."""
    if project is None:
        return None
    extension = next((c for c in project
                      if _local(c.tag) == "ContractExtension"), None)
    if extension is None:
        return None
    maximum = next(((c.text or "").strip() for c in extension
                    if _local(c.tag) == "MaximumNumberNumeric"), "")
    descriptions = [(n.get("languageID") or "", " ".join(n.itertext()).strip())
                    for n in extension.iter()
                    if _local(n.tag) == "Description"
                    and " ".join(n.itertext()).strip()]
    text = next((t for lang, t in descriptions if lang.upper() == "DEU"),
                descriptions[0][1] if descriptions else "")
    if maximum in ("", "0") and not text:
        return None
    note = "Verlängerungsoption"
    if maximum and maximum != "0":
        note += f": max. {maximum}×"
    return f"{note} — {text}"[:500] if text else note


def _from_eforms(xml_payload: str) -> list[dict]:
    """eForms ContractAwardNotice -> one row PER LOT RESULT with a winner.

    From 2026-10-01 Austrian results arrive only in this form (the
    Kerndaten are repealed). Built against real Austrian notices in our
    niche from TED (8 x can-standard 2025, E.Hawle / Gratz & Böhm / Alpe
    Pipe as winners) — which is where two traps were measured:
      - NoticeResult/TotalAmount can be a placeholder (1 EUR on MA 31's
        1.7 M Schieber contract): values come from the WINNING tender
        (BT-720), per lot, and _money drops placeholders;
      - TenderResult/AwardDate can be a placeholder (2000-01-01): the
        award date is the contract CONCLUSION date (BT-145) instead.
    Winner resolution follows the notice's own reference chain: LotResult
    -> LotTender -> TenderingParty -> Tenderer -> Organization, so a
    consortium lists every member and a contact person's <Name> under
    Company is never mistaken for the company."""
    from app.tenders.at_eforms import _parse_date_time
    try:
        root = safexml.fromstring(xml_payload.encode("utf-8"))
    except ET.ParseError:
        return []
    if _local(root.tag) != "ContractAwardNotice":
        return []

    def child(node, name):
        return next((c for c in node if _local(c.tag) == name), None)

    def child_text(node, name):
        found = child(node, name)
        return (found.text or "").strip() if found is not None else ""

    def refs(node, name):
        """IDs of <name><ID>..</ID></name> references directly under node."""
        return [child_text(c, "ID") for c in node
                if _local(c.tag) == name and child_text(c, "ID")]

    org_names: dict = {}
    for org in (n for n in root.iter() if _local(n.tag) == "Organization"):
        company = child(org, "Company")
        if company is None:
            continue
        ident = child(company, "PartyIdentification")
        party = child(company, "PartyName")
        if ident is not None and party is not None:
            org_names[child_text(ident, "ID")] = child_text(party, "Name")

    result = next((n for n in root.iter()
                   if _local(n.tag) == "NoticeResult"), None)
    if result is None:
        return []
    parties = {child_text(p, "ID"): refs(p, "Tenderer")
               for p in result if _local(p.tag) == "TenderingParty"}
    tenders, contracts = {}, {}
    for node in result:
        if _local(node.tag) == "LotTender":
            total = child(node, "LegalMonetaryTotal")
            amount = child(total, "PayableAmount") if total is not None \
                else None
            tenders[child_text(node, "ID")] = {
                "parties": refs(node, "TenderingParty"),
                "value": _money(amount.text) if amount is not None else None,
                "currency": amount.get("currencyID") if amount is not None
                else None,
            }
        elif _local(node.tag) == "SettledContract":
            contracts[child_text(node, "ID")] = _parse_date_time(
                child_text(node, "IssueDate") or None, None)

    lots = {}
    for lot in (n for n in root.iter()
                if _local(n.tag) == "ProcurementProjectLot"):
        project = child(lot, "ProcurementProject")
        period = child(project, "PlannedPeriod") if project is not None \
            else None
        framework = None
        for node in lot.iter():
            if _local(node.tag) == "ContractingSystemTypeCode" and \
                    node.get("listName") == "framework-agreement":
                framework = _FRAMEWORK_CODES.get((node.text or "").strip())
        duration = None
        measure = child(period, "DurationMeasure") if period is not None \
            else None
        if measure is not None:
            # start + duration is the 'berechnet' expiry tier (real case:
            # 66222-2025 carries StartDate + 4 YEAR and no EndDate)
            duration = _duration_months(measure.text,
                                        measure.get("unitCode"))
        start = _parse_date_time(child_text(period, "StartDate") or None,
                                 None) if period is not None else None
        lots[child_text(lot, "ID")] = {
            "start": start,
            "end": _parse_date_time(child_text(period, "EndDate") or None,
                                    None) if period is not None else None,
            # like every other source: a duration only counts together
            # with the start it runs from
            "duration": duration if start is not None else None,
            "framework": framework,
            "renewal": _renewal_note(project),
        }

    rows = []
    for lot_result in (n for n in result if _local(n.tag) == "LotResult"):
        if child_text(lot_result, "TenderResultCode") != "selec-w":
            continue                     # no winner (yet) on this lot
        winning = [tenders[t] for t in refs(lot_result, "LotTender")
                   if t in tenders]
        names = []
        for tender in winning:
            for party in tender["parties"]:
                for org_id in parties.get(party, []):
                    name = org_names.get(org_id)
                    if name and name not in names:
                        names.append(name)
        if not names:
            continue
        # value/currency as a PAIR, summed only within one currency
        currencies = {t["currency"] for t in winning if t["value"] is not None}
        value = currency = None
        if len(currencies) == 1:
            value = sum(t["value"] for t in winning if t["value"] is not None)
            currency = currencies.pop()
        concluded = [contracts[c] for c in refs(lot_result, "SettledContract")
                     if contracts.get(c) is not None]
        lot_id = next(iter(refs(lot_result, "TenderLot")), None)
        lot = lots.get(lot_id, {})
        rows.append({
            "lot_id": lot_id,
            "winner_name": " · ".join(names),
            "value": value,
            "currency": currency,
            "award_date": max(concluded) if concluded else None,
            "contract_start": lot.get("start"),
            "contract_end": lot.get("end"),
            "duration_months": lot.get("duration"),
            "framework": lot.get("framework"),
            "renewal_note": lot.get("renewal"),
        })
    return rows


# ------------------------------------------------------------- dispatch

def extract_awards(record: dict) -> list[dict]:
    source = record["source"]
    payload = record.get("raw_payload") or ""
    if source == "ted":
        return _from_ted(json.loads(payload))
    if source == "kerndaten":
        return _from_kerndaten(payload)
    if source == "doee":
        return _from_doee(json.loads(payload))
    if source == "at_eforms":
        return _from_eforms(payload)
    # A source with no extractor is NOT "no awards" — say so: an empty
    # return is otherwise indistinguishable from a result notice that
    # genuinely named no winner.
    logging.getLogger(__name__).warning(
        "awards: no extractor for source %r — winner data NOT harvested",
        source,
    )
    return []


def ingest_awards(session, notice, record: dict) -> int:
    """Idempotent: a notice with existing award rows is never re-parsed.
    Called for every polled RESULT record (created or already known — a
    re-poll with a richer payload enriches notices T1 stored bare)."""
    if notice.notice_type != "result" or not notice.relevant:
        return 0
    # lock the notice row first: the count-then-insert guard below is a
    # race window — two pollers (or poll + reparse) both counting zero
    # would double-insert into an INSERT-only registry with no natural
    # unique key to stop them
    session.execute(select(TenderNotice.id).where(
        TenderNotice.id == notice.id).with_for_update())
    existing = session.query(TenderAward).filter_by(
        notice_id=notice.id).count()
    if existing:
        return 0
    # the same contract seen through another door must not enter the
    # registry twice: (a) a cross-source twin whose original already
    # carries award rows, (b) a kerndaten amendment ('base@lastmod')
    # whose sibling rows are already parsed — the report would list the
    # contract once per copy
    if notice.cross_source_duplicate_of is not None:
        twin_awards = session.query(TenderAward).filter_by(
            notice_id=notice.cross_source_duplicate_of).count()
        if twin_awards:
            return 0
    base_id, at, _ = notice.source_notice_id.partition("@")
    if at or notice.source == "kerndaten":
        sibling_ids = session.execute(select(TenderNotice.id).where(
            TenderNotice.source == notice.source,
            TenderNotice.id != notice.id,
            (TenderNotice.source_notice_id == base_id)
            | TenderNotice.source_notice_id.startswith(
                base_id + "@", autoescape=True),
        )).scalars().all()
        if sibling_ids and session.query(TenderAward).filter(
                TenderAward.notice_id.in_(sibling_ids)).count():
            return 0
    created = 0
    for award in extract_awards(record):
        end, basis = compute_expiry(award["contract_start"],
                                    award["contract_end"],
                                    award["duration_months"])
        session.add(TenderAward(
            notice_id=notice.id, source=notice.source,
            buyer_name=notice.buyer_name, title=notice.title,
            lot_id=award["lot_id"], winner_name=award["winner_name"],
            winner_key=_fold(award["winner_name"]),
            value=award["value"], currency=award["currency"],
            award_date=award["award_date"],
            contract_start=award["contract_start"],
            contract_end=end if basis else award["contract_end"],
            duration_months=award["duration_months"],
            framework=award["framework"], expiry_basis=basis,
            renewal_note=award.get("renewal_note"),
        ))
        created += 1
    return created
