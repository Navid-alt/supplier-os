"""Austrian eForms source (S7a) — the Kerndaten successor.

Kerndaten is repealed 2026-09-30 (Vergaberechtsnovelle 2026); from
2026-10-01 Austria publishes eForms. The DELIVERY CHANNEL DOES NOT
CHANGE: per BMJ-Rundschreiben 2026-0.151.233 (18.05.2026) the metadata
on data.gv.at and the technical format of every Kerndatenquelle stay
as they are — only the records behind them become eForms-SDK XML. So
the live path is kerndaten.fetch: same discovery, same listings, and
each record whose root is not a legacy KD_* is handed to parse_notice
here and stored under source 'at_eforms' (the eForms-aware document,
criteria and award steps key on that). The BMJ circular also fixes the
cutover: legacy-schema records count only with lastmod <= 2026-09-30.

`fetch()` below remains for a CENTRAL feed should one appear
(`tender_at_eforms_index`, dormant while empty); the listing shapes it
supports are the common open-data forms (JSON array of URL entries /
CKAN-style result lists), and the seam to adjust is ONE function
(_listing_urls).

Notice mapping (verified against our archived real eForms):
  root local name          ContractNotice -> competition,
                           ContractAwardNotice -> result,
                           PriorInformationNotice -> planning
  NoticePublicationID      source_notice_id (BT-701 style id)
  ContractFolderID         procedure_id (BT-04)
  NoticeTypeCode can-modif -> change (a contract modification, no award)
  IssueDate + IssueTime    publication_date (BT-05)
  ProcurementTypeCode      contract_nature (supplies|works|services)
  ItemClassificationCode   CPV codes (all, deduped)
  TenderSubmissionDeadlinePeriod / ParticipationRequestReceptionPeriod
                           deadline (BT-131 / BT-1311) + deadline_kind,
                           EARLIEST across lots (ratified convention)
  ContractingParty         buyer_name: the first contracting party with a
                           real name (placeholders like "." skipped;
                           all placeholders = unknown); ActivityTypeCode
                           -> buyer_main_activity (BT-10/BT-610)
  ContractingSystemTypeCode[framework-agreement]   framework (BT-765)
  RegulatoryDomain         legal_basis (BT-01 CELEX, as DÖE stores it)
  EstimatedOverallContractAmount   estimated_value + currency (<= 1 =
                           placeholder = unknown)
"""

import logging
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from decimal import Decimal, InvalidOperation

import httpx

from app.tenders import safexml
from app.tenders.safexml import local_name as _local
from app.time_utils import VIENNA

_DECLARED_ENCODING_RE = re.compile(rb"""encoding=["']([A-Za-z0-9_\-]+)""")


def _archive_text(xml_payload: bytes, root) -> str:
    """The text we archive for a notice. Verbatim when the wire bytes are
    genuine UTF-8; otherwise re-serialized from the parsed tree (as
    kerndaten.parse_record does). Several Kerndatenquellen — all the
    apppool.wko.at ones — serve UTF-16, and a utf-8 decode turned such a
    record into replacement-character garbage whose kept declaration
    still claimed UTF-16: the archived file no longer parsed, so the
    criteria and document steps that re-read it failed on every one."""
    declared = _DECLARED_ENCODING_RE.search(xml_payload[:200])
    if declared is None or declared.group(1).lower() in (b"utf-8", b"utf8"):
        try:
            text = xml_payload.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = None
        # BOM-less UTF-16 "decodes" as UTF-8 (NUL is valid) — refuse it
        if text is not None and "\x00" not in text:
            return text
    return ET.tostring(root, encoding="unicode")


_ROOT_TYPES = {
    "ContractNotice": "competition",
    "ContractAwardNotice": "result",
    "PriorInformationNotice": "planning",
}


def _first_text(root, name: str) -> str | None:
    for node in root.iter():
        if _local(node.tag) == name and (node.text or "").strip():
            return node.text.strip()
    return None


def _parse_date_time(date_text: str | None,
                     time_text: str | None) -> datetime | None:
    """eForms splits BT-131 into EndDate ('2026-08-06+02:00') and
    EndTime ('12:00:00+02:00') — combine, guard, and keep tz-aware
    (naive components are Vienna local, the kerndaten rule)."""
    if not date_text:
        return None
    date_part = date_text.strip()
    offset = ""
    for marker in ("+", "Z", "-"):
        # '-' only PAST position 8 — the date's own dashes sit at 4/7;
        # '2026-08-06-05:00' carries a negative offset (review find:
        # it silently fabricated a time-of-day via the except-branch)
        idx = date_part.find(marker, 8)
        if idx > 0:
            date_part, offset = date_part[:idx], date_part[idx:]
            break
    clock = (time_text or "").strip()
    if clock:
        candidate = f"{date_part}T{clock.replace('Z', '+00:00')}"
    else:
        candidate = f"{date_part}T23:59:00{offset.replace('Z', '+00:00')}"
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError:
        try:
            parsed = datetime.fromisoformat(date_part)
        except ValueError:
            return None
    if not 1900 <= parsed.year <= 2200:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=VIENNA)
    return parsed


# BT-131 tender deadline and BT-1311 request-to-participate deadline, by
# the eForms element that carries each
_DEADLINE_ELEMENTS = (("TenderSubmissionDeadlinePeriod", "angebot"),
                      ("ParticipationRequestReceptionPeriod", "teilnahme"))


def eforms_deadlines(root) -> list[tuple[datetime, str]]:
    """Every parseable (deadline, kind) across all lots, BT-131 entries
    first, then BT-1311 — the order breaks ties in eforms_deadline. The
    LATEST entry is what expiry needs: a procedure is only over when its
    last lot has closed (the earliest-lot rule answers 'act by when')."""
    entries: list[tuple[datetime, str]] = []
    for element, kind in _DEADLINE_ELEMENTS:
        for node in root.iter():
            if _local(node.tag) != element:
                continue
            end_date = next((c.text for c in node
                             if _local(c.tag) == "EndDate"), None)
            end_time = next((c.text for c in node
                             if _local(c.tag) == "EndTime"), None)
            candidate = _parse_date_time(end_date, end_time)
            if candidate is not None:
                entries.append((candidate, kind))
    return entries


def eforms_deadline(root) -> tuple[datetime | None, str | None]:
    """(earliest deadline, its kind) across all lots.

    Two-stage procedures (neg-w-call, restricted) publish NO tender
    deadline — only the one for requests to participate. Reading BT-131
    alone left 9 of 17 real Austrian competitions (Wien Energie, Linz
    Service, Vorarlberger Energienetze — utilities in our niche) with no
    deadline: the one date the bidder has to act on, silently missing.
    The earliest door that closes wins (ratified earliest-lot rule); the
    kind says whether it is a Teilnahmeantrag or an Angebot."""
    entries = eforms_deadlines(root)
    if not entries:
        return None, None
    # min() keeps the FIRST minimal entry: an Angebot tie beats Teilnahme
    return min(entries, key=lambda entry: entry[0])


def parse_notice(xml_payload: bytes, source_notice_id: str | None,
                 url: str) -> dict | None:
    """One eForms notice XML -> store.ingest contract. None =
    unparseable or not a notice root we map."""
    try:
        root = safexml.fromstring(xml_payload)
    except ET.ParseError:
        return None
    notice_type = _ROOT_TYPES.get(_local(root.tag))
    if notice_type is None:
        return None
    # a contract MODIFICATION (can-modif, subtypes 38-40) shares the award
    # root but is no new award — ted.py and doee.py already map it to
    # 'change'. As 'result' it could fire a won/lost proposal on the
    # original procedure.
    type_code = next(((c.text or "").strip() for c in root
                      if _local(c.tag) == "NoticeTypeCode"), "")
    if type_code == "can-modif":
        notice_type = "change"

    publication_id = _first_text(root, "NoticePublicationID")
    source_id = source_notice_id or publication_id
    if not source_id:
        return None

    cpv: list[str] = []
    for node in root.iter():
        if _local(node.tag) == "ItemClassificationCode" and \
                (node.text or "").strip():
            token = node.text.strip()
            if token not in cpv:
                cpv.append(token)

    deadline, deadline_kind = eforms_deadline(root)

    buyer_name = _buyer_name(root)

    value = currency = None
    for node in root.iter():
        if _local(node.tag) == "EstimatedOverallContractAmount" and \
                (node.text or "").strip():
            try:
                value = Decimal(node.text.strip())
                currency = (node.get("currencyID") or "").strip() or None
            except InvalidOperation:
                value = None
            # <= 1 is a mandatory-field PLACEHOLDER, not an estimate (real
            # PIN 12938-2026: 0 EUR) — the rule awards._money applies
            if value is not None and value <= 1:
                value = currency = None
            break

    nature = _first_text(root, "ProcurementTypeCode")
    issue = _root_issue_date(root)
    # the root IssueTime too: without it the parser filled the deadline-
    # style 23:59, which on a Z-offset notice rendered as the NEXT day in
    # Vienna
    issue_time = next(((c.text or "").strip() for c in root
                       if _local(c.tag) == "IssueTime"), None) or None

    return {
        "source": "at_eforms",
        "source_notice_id": source_id,
        "procedure_id": _first_text(root, "ContractFolderID"),
        "notice_type": notice_type,
        "title": _project_title(root),
        "buyer_name": buyer_name,
        "buyer_country": "AT",
        "buyer_main_activity": _buyer_activity(root),
        "cpv_codes": cpv,
        "contract_nature": (nature or "").strip().lower() or None,
        "publication_date": _parse_date_time(issue, issue_time),
        "deadline": deadline,
        "deadline_kind": deadline_kind,
        "framework": _framework(root),
        "estimated_value": value,
        "currency": currency,
        # BT-01 CELEX code (32014L0024 classic, 32014L0025 sectors) — the
        # same form DÖE stores; Kerndaten carried USB/OSB and AT rows
        # would otherwise lose their legal basis at the switch
        "legal_basis": next(((c.text or "").strip() for c in root
                             if _local(c.tag) == "RegulatoryDomain"
                             and (c.text or "").strip()), None),
        "source_url": url,
        "raw_payload": _archive_text(xml_payload, root),
        "raw_suffix": "xml",
    }


def _child(node, name):
    return next((c for c in node if _local(c.tag) == name), None)


def _child_text(node, name) -> str:
    found = _child(node, name) if node is not None else None
    return (found.text or "").strip() if found is not None else ""


def _contracting_party_refs(root) -> list[str]:
    """ORG ids of every top-level cac:ContractingParty, in order — read
    from the party's OWN PartyIdentification only. The whole-subtree scan
    also picked up the nested ServiceProviderParty (the eSender, ORG-0000
    = the Publications Office in real ÖBB notices)."""
    refs = []
    for node in root:
        if _local(node.tag) != "ContractingParty":
            continue
        party = _child(node, "Party")
        ident = _child(party, "PartyIdentification") \
            if party is not None else None
        org_id = _child_text(ident, "ID") if ident is not None else ""
        if org_id:
            refs.append(org_id)
    return refs


def _org_names(root) -> dict:
    """ORG id -> Company/PartyName/Name (never a contact person's Name)."""
    names = {}
    for org in (n for n in root.iter() if _local(n.tag) == "Organization"):
        # SDK shape: Organization/Company/{PartyIdentification/ID,
        # PartyName/Name}; a flat Organization/{ID,Name} is read too —
        # only DIRECT children, so a nested Contact/Name never wins
        holder = _child(org, "Company")
        holder = holder if holder is not None else org
        ident = _child(holder, "PartyIdentification")
        org_id = _child_text(ident, "ID") if ident is not None \
            else _child_text(holder, "ID")
        party = _child(holder, "PartyName")
        name = _child_text(party, "Name") if party is not None \
            else _child_text(holder, "Name")
        if org_id and name:
            names[org_id] = name
    return names


def _is_placeholder(name: str | None) -> bool:
    # real ÖBB notices name their joint-procurement party "." — stored,
    # it read as a buyer called "." in the UI, reports and twin matching
    return sum(ch.isalpha() for ch in name or "") < 2


def _buyer_name(root) -> str | None:
    """The BUYER's organization: the first contracting party with a real
    name. A placeholder party is skipped (the real buyer is often the
    next one — 633508-2025: '.' then ÖBB-Technische Services); if every
    contracting party is a placeholder the buyer is UNKNOWN, never a
    guessed side organization. Without any ContractingParty reference,
    the first organization — the honest first-org limitation."""
    names = _org_names(root)
    refs = _contracting_party_refs(root)
    if refs:
        return next((names[r] for r in refs
                     if r in names and not _is_placeholder(names[r])), None)
    first = next(iter(names.values()), None)
    return None if _is_placeholder(first) else first


def buyer_country(root) -> str | None:
    """ISO alpha-2 country of the buyer _buyer_name picks, from its
    organization's PostalAddress (alpha-3 in eForms). None when absent or
    outside the countries the radar maps (ted.ALPHA3) — never truncated
    into a code ISO assigns to someone else. parse_notice keeps 'AT' for
    Kerndaten records (Austrian by construction); a notice whose XML
    arrives by another route (the demo's committed TED eForms) reads its
    country here."""
    from app.tenders.ted import ALPHA2
    names = _org_names(root)
    countries = {}
    for org in (n for n in root.iter() if _local(n.tag) == "Organization"):
        holder = _child(org, "Company")
        holder = holder if holder is not None else org
        ident = _child(holder, "PartyIdentification")
        org_id = _child_text(ident, "ID") if ident is not None \
            else _child_text(holder, "ID")
        address = _child(holder, "PostalAddress")
        country = _child(address, "Country") if address is not None \
            else None
        code = _child_text(country, "IdentificationCode") \
            if country is not None else ""
        if org_id and code:
            countries[org_id] = code
    buyer = next((ref for ref in _contracting_party_refs(root)
                  if ref in names and not _is_placeholder(names[ref])), None)
    return ALPHA2.get(countries.get(buyer, "")) if buyer else None


def _buyer_activity(root) -> str | None:
    """BT-10/BT-610 of the first contracting party — the same eForms codes
    TED's main-activity carries ('water', 'gas-heat', 'rail', ...). Hard-
    coded None cost every Austrian utility the relevance sector bonus."""
    for node in root:
        if _local(node.tag) != "ContractingParty":
            continue
        activity = _child(node, "ContractingActivity")
        code = _child_text(activity, "ActivityTypeCode") \
            if activity is not None else ""
        if code:
            return code
    return None


def _framework(root) -> bool | None:
    """BT-765 across lots: any framework code -> True, all 'none' ->
    False, absent -> unknown (was hard-coded None for every AT notice)."""
    codes = [(n.text or "").strip() for n in root.iter()
             if _local(n.tag) == "ContractingSystemTypeCode"
             and n.get("listName") == "framework-agreement"
             and (n.text or "").strip()]
    if not codes:
        return None
    return any(code != "none" for code in codes)


def _root_issue_date(root) -> str | None:
    """The NOTICE's IssueDate = the root-level child, never a nested
    one (review find: award notices carry SettledContract IssueDates
    inside UBLExtensions that _first_text happily returned)."""
    for child in root:
        if _local(child.tag) == "IssueDate" and (child.text or "").strip():
            return child.text.strip()
    return None


def _project_title(root) -> str | None:
    """The procurement project's name (BT-21): the first Name under a
    ProcurementProject, never an organization name."""
    for node in root.iter():
        if _local(node.tag) == "ProcurementProject":
            return next((t.text.strip() for t in node
                         if _local(t.tag) == "Name"
                         and (t.text or "").strip()), None)
    return None


def _listing_urls(payload, base_url: str) -> list[tuple[str, str]]:
    """(id, url) pairs from an open-data listing. Handles the common
    shapes: a JSON array of objects/strings, a JSON object with a
    results/entries/data list, or an XML listing with url-ish leaves.
    THE seam to adjust when the real AT channel lands."""
    import json as json_module
    from urllib.parse import urljoin

    pairs: list[tuple[str, str]] = []

    def _absorb(entry):
        if isinstance(entry, str):
            absolute = urljoin(base_url, entry)
            if absolute.startswith("http"):
                pairs.append((absolute.rsplit("/", 1)[-1], absolute))
            return
        if isinstance(entry, dict):
            url = next((entry[k] for k in
                        ("url", "link", "href", "download_url",
                         "access_url") if entry.get(k)), None)
            if isinstance(url, list):
                url = url[0] if url else None
            identifier = next(
                (str(entry[k]) for k in ("id", "identifier",
                                         "noticeId", "publicationId")
                 if entry.get(k)), None)
            if url:
                # relative listing entries resolve against the index —
                # unabsolutized they fail every fetch AND occupy the
                # per-run cap forever (review find)
                absolute = urljoin(base_url, str(url))
                pairs.append((identifier
                              or absolute.rsplit("/", 1)[-1], absolute))

    text = payload.decode("utf-8", errors="replace") \
        if isinstance(payload, bytes) else payload
    stripped = text.lstrip()
    if stripped.startswith("<"):
        try:
            root = safexml.fromstring(payload if isinstance(payload, bytes)
                                 else payload.encode())
        except ET.ParseError:
            return []
        for node in root.iter():
            if _local(node.tag) in ("url", "loc", "link") and \
                    (node.text or "").strip().startswith("http"):
                _absorb(node.text.strip())
        return pairs
    try:
        data = json_module.loads(text)
    except json_module.JSONDecodeError:
        return []
    if isinstance(data, list):
        for entry in data:
            _absorb(entry)
    elif isinstance(data, dict):
        # the canonical CKAN shape nests once more:
        # {"result": {"results": [...]}} (review find: yielded zero)
        if isinstance(data.get("result"), dict):
            data = data["result"]
        for key in ("results", "entries", "data", "items", "notices"):
            if isinstance(data.get(key), list):
                for entry in data[key]:
                    _absorb(entry)
                break
    return pairs


def fetch(known_ids: set | dict | None = None, *,
          client: httpx.Client | None = None,
          index_url: str | None = None,
          per_run_cap: int = 200,
          failures: list | None = None) -> list[dict]:
    """Records for listing entries not yet ingested. Dormant without an
    index URL (config tender_at_eforms_index). The kerndaten operating
    rules carry over: known-skip before fetch, per-run cap reported
    loudly, politeness sleep, per-record containment, failures
    sidecar."""
    from app.config import settings
    index_url = index_url or settings.tender_at_eforms_index
    if not index_url:
        return []
    known = set(known_ids or [])
    own_client = client is None
    client = client or httpx.Client(timeout=60, follow_redirects=True)
    records: list[dict] = []
    try:
        try:
            response = client.get(index_url, timeout=120)
            response.raise_for_status()
        except Exception as exc:
            if failures is not None:
                failures.append(f"at_eforms index: {exc}")
            logging.getLogger(__name__).warning(
                "at_eforms: index %s -> %s", index_url, exc
            )
            return []
        pairs = _listing_urls(response.content, index_url)
        if not pairs:
            message = ("at_eforms: index reachable but the listing "
                       "shape yielded ZERO entries — adjust "
                       "_listing_urls to the real channel")
            logging.getLogger(__name__).warning("%s", message)
            if failures is not None:
                failures.append(message)
            return []
        new_pairs = [(i, u) for i, u in pairs
                     if f"at:{i}" not in known]
        if len(new_pairs) > per_run_cap:
            logging.getLogger(__name__).info(
                "at_eforms: %d new items, fetching %d this run (rest next run)",
                len(new_pairs), per_run_cap,
            )
            new_pairs = new_pairs[:per_run_cap]
        unparseable = 0
        fetch_failed = 0
        for identifier, url in new_pairs:
            time.sleep(0.2)
            try:
                response = client.get(url, timeout=30)
                response.raise_for_status()
            except Exception as exc:
                fetch_failed += 1
                logging.getLogger(__name__).warning(
                    "at_eforms: %s -> %s, skipped", url, exc
                )
                continue
            record = parse_notice(response.content,
                                  f"at:{identifier}", url)
            if record is None:
                # the kerndaten lesson, applied from day one: an
                # unparseable record gets STORED (notice_type 'other',
                # raw archived) so its id enters known_ids — dropping
                # it means refetching forever and starving the cap
                unparseable += 1
                record = {
                    "source": "at_eforms",
                    "source_notice_id": f"at:{identifier}",
                    "procedure_id": None, "notice_type": "other",
                    "title": None, "buyer_name": None,
                    "buyer_country": "AT", "buyer_main_activity": None,
                    "cpv_codes": [], "contract_nature": None,
                    "publication_date": None, "deadline": None,
                    "framework": None, "estimated_value": None,
                    "currency": None, "legal_basis": None,
                    "source_url": url,
                    "raw_payload": response.content.decode(
                        "utf-8", errors="replace"),
                    "raw_suffix": "xml",
                }
            records.append(record)
        if unparseable:
            logging.getLogger(__name__).warning(
                "at_eforms: %d/%d records unparseable — stored as "
                "notice_type 'other' for a later reparse",
                unparseable, len(new_pairs),
            )
        if fetch_failed and failures is not None:
            # per-record fetch failures must reach the failed registry
            # (review find: they died in stdout while poll reported
            # success)
            failures.append(f"at_eforms: {fetch_failed} record "
                            f"fetch(es) failed — next run retries")
    finally:
        if own_client:
            client.close()
    return records
