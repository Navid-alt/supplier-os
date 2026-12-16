"""Datenservice Öffentlicher Einkauf (Germany) poller — the national
eForms-DE channel, including the below-threshold notices TED never sees.

Verified live 2026-08-01: GET /api/notice-exports?pubDay=YYYY-MM-DD
&format=csv.zip — free, no registration, ~1 MB per weekday, 19 flat CSV
tables joined on (noticeIdentifier, noticeVersion) with lot-level rows
additionally keyed by lotIdentifier (empty = notice-level). Day windows
are Europe/Berlin; the current day is not available (processed
overnight) — poll for completed days only.

Format facts this parser encodes:
  - notice.csv is the driver (id, version, procedure id, legalBasis,
    formType, publicationDate)
  - title + contract nature live in purpose.csv (notice-level rows),
    buyer in organisation.csv (organisationRole == 'buyer'; measured
    8/1207 notices lack that row — buyer stays None, never guessed)
  - CPV in classification.csv; additionalClassificationCodes packs
    multiple codes space-separated into one cell
  - noticeVersion zero-padding is inconsistent ('01' vs '1') — join on
    the exact string, never normalize one side
  - the submission DEADLINE is not part of the CSV format at all
    (BT-131 unmapped, confirmed against the official mapping doc); it
    arrives with the document step (T3) via eForms XML — stored None
    here, deliberately
  - procedureLegalBasis distinguishes above-threshold (CELEX ids like
    32014L0024) from national below-threshold (de-vob/de-vol/de-uvgo);
    blank means unknown, not above-threshold
"""

import csv
import io
import json
import logging
import re
import time
import zipfile
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

import httpx

from app.config import settings
from app.time_utils import VIENNA

EXPORT_URL = "https://oeffentlichevergabe.de/api/notice-exports"
BERLIN = ZoneInfo("Europe/Berlin")   # DÖE day windows are Berlin local

_NATURE = {"supplies": "supplies", "works": "works", "services": "services"}
_FORM_TYPE = {"competition": "competition", "result": "result",
              "change": "change", "cont-modif": "change",
              "planning": "planning", "dir-awa-pre": "result",
              "consultation": "other"}


def _rows(archive: zipfile.ZipFile, name: str,
          required: bool = False) -> list[dict]:
    for entry in archive.namelist():
        if entry.lower().endswith(name.lower()):
            with archive.open(entry) as fh:
                # utf-8-sig: a BOM the exporter may add would otherwise
                # become part of the FIRST header name -- every
                # row.get("noticeIdentifier") then answered None and the
                # whole day silently merged under the key (None, None)
                text = io.TextIOWrapper(fh, encoding="utf-8-sig",
                                        newline="")
                rows = list(csv.DictReader(text))
                if rows and "noticeIdentifier" not in rows[0]:
                    # the join column vanishing means the FORMAT changed;
                    # joining a day's tables on a missing key merges
                    # everything into one record -- fail as loudly as a
                    # missing table does
                    raise ValueError(
                        f"doee {name}: column 'noticeIdentifier' missing "
                        f"(got: {sorted(rows[0])[:8]}...) -- format "
                        f"changed?")
                return rows
    if required:
        # a valid ZIP without the driver table means the FORMAT changed,
        # not that the day was empty — silence here would darken the
        # whole source while every poll reports success
        raise ValueError(f"doee export lacks {name} — format changed?")
    return []


def _key(row: dict) -> tuple:
    return (row.get("noticeIdentifier"), row.get("noticeVersion"))


def _group(rows: list[dict]) -> dict:
    grouped: dict = {}
    for row in rows:
        grouped.setdefault(_key(row), []).append(row)
    return grouped


def parse_export(payload: bytes, pub_day: date) -> list[dict]:
    """One day's CSV ZIP -> store.ingest records."""
    archive = zipfile.ZipFile(io.BytesIO(payload))
    notices = _rows(archive, "notice.csv", required=True)
    purposes = _group(_rows(archive, "purpose.csv"))
    organisations = _group(_rows(archive, "organisation.csv"))
    classifications = _group(_rows(archive, "classification.csv"))
    # award-side tables (T2 winner intelligence): embedded into the raw
    # payload so awards are extractable from the archive, same as the
    # notice fields themselves
    contracts = _group(_rows(archive, "contract.csv"))
    notice_results = _group(_rows(archive, "noticeResult.csv"))
    durations = _group(_rows(archive, "duration.csv"))

    records = []
    for notice in notices:
        key = _key(notice)
        purpose = next(
            (r for r in purposes.get(key, [])
             if not (r.get("lotIdentifier") or "").strip()), {})
        # measured on live data: the notice-level mainNature is often
        # blank while the lot rows carry it — fall back to the lots'
        # value when it is UNIQUE across them (mixed lots stay None)
        nature_raw = (purpose.get("mainNature") or "").strip()
        if not nature_raw:
            lot_natures = {(r.get("mainNature") or "").strip()
                           for r in purposes.get(key, [])} - {""}
            if len(lot_natures) == 1:
                nature_raw = lot_natures.pop()
        buyer = next((o.get("organisationName")
                      for o in organisations.get(key, [])
                      if o.get("organisationRole") == "buyer"), None)
        cpv: list[str] = []
        for row in classifications.get(key, []):
            if row.get("classificationType") != "cpv":
                continue
            # additional codes are packed into one cell; live data uses
            # COMMA separators (the format doc suggested spaces) — split
            # on both
            cells = [row.get("mainClassificationCode") or "",
                     row.get("additionalClassificationCodes") or ""]
            for code in re.split(r"[,\s]+", " ".join(cells)):
                code = code.strip()
                if code and code not in cpv:
                    cpv.append(code)

        published = None
        raw_date = (notice.get("publicationDate") or "").strip()
        if raw_date:
            try:
                published = datetime.fromisoformat(
                    raw_date.replace("Z", "+00:00"))
            except ValueError:
                published = None
            # the ratified wild-data guard (year-1 dates crashed the twin
            # window BEFORE the per-record savepoint) + the tz-aware
            # store contract: naive values are Berlin local, like the
            # kerndaten parser treats naive as Vienna
            if published is not None:
                if not 1900 <= published.year <= 2200:
                    published = None
                elif published.tzinfo is None:
                    published = published.replace(tzinfo=BERLIN)

        estimated_value = currency = None
        raw_value = (purpose.get("estimatedValue") or "").strip()
        if raw_value:
            try:
                estimated_value = Decimal(raw_value)
                currency = (purpose.get("estimatedValueCurrency")
                            or "").strip() or None
            except InvalidOperation:
                estimated_value = None

        records.append({
            "source": "doee",
            "source_notice_id": f"{key[0]}-{key[1]}",
            "procedure_id": notice.get("procedureIdentifier") or None,
            "notice_type": _FORM_TYPE.get(notice.get("formType"), "other"),
            "title": (purpose.get("title") or "").strip() or None,
            "buyer_name": buyer,
            "buyer_country": "DE",
            "buyer_main_activity": None,        # not in the CSV format
            "cpv_codes": cpv,
            "contract_nature": _NATURE.get(nature_raw or None),
            "publication_date": published,
            "deadline": None,                   # BT-131 absent from CSV (T3)
            "framework": None,                  # competition-side flag absent
            "estimated_value": estimated_value,
            "currency": currency,
            "legal_basis": (notice.get("procedureLegalBasis") or "").strip()
            or None,
            "source_url": None,
            "raw_payload": json.dumps(
                {"notice": notice, "purpose": purpose, "cpv": cpv,
                 "pub_day": pub_day.isoformat(),
                 "winners": [o.get("organisationName")
                             for o in organisations.get(key, [])
                             if o.get("organisationRole") == "winner"
                             and o.get("organisationName")],
                 "contracts": contracts.get(key, []),
                 "notice_result": next(iter(notice_results.get(key, [])),
                                       None),
                 "durations": durations.get(key, [])},
                ensure_ascii=False),
            "raw_suffix": "json",
        })
    return records


def fetch(since: date | None = None, *,
          client: httpx.Client | None = None,
          failures: list | None = None) -> list[dict]:
    """Records for each completed day in the window (today excluded —
    the service publishes a day only after processing it overnight).

    Failure visibility (review-hardened): a 404 or an empty 200 body is
    a day WITHOUT publications (weekends/holidays) and skipped quietly;
    a 5xx/429/BadZipFile/format failure is a day whose notices EXIST but
    could not be fetched. Those days are appended to `failures` so the
    caller can surface them (poll() re-raises at the end — a failed day
    that silently slides out of the poll window would be lost forever,
    DÖE being the only source for German below-threshold notices).
    429/5xx get the same escalating backoff as the TED client."""
    today = datetime.now(VIENNA).date()
    since = since or (today - timedelta(days=settings.tender_poll_days_back))
    own_client = client is None
    client = client or httpx.Client(timeout=120, follow_redirects=True)
    records: list[dict] = []
    try:
        day = since
        while day < today:
            response = None
            for attempt in range(4):
                response = client.get(EXPORT_URL, params={
                    "pubDay": day.isoformat(), "format": "csv.zip"})
                if response.status_code not in (429, 500, 502, 503, 504):
                    break
                time.sleep(8 * (attempt + 1))
            if response.status_code == 200 and response.content:
                try:
                    records.extend(parse_export(response.content, day))
                except (zipfile.BadZipFile, ValueError) as exc:
                    logging.getLogger(__name__).warning(
                        "doee: %s export unusable: %s", day, exc
                    )
                    if failures is not None:
                        failures.append(f"doee {day}: {exc}")
            elif response.status_code == 404 or (
                    response.status_code == 200 and not response.content):
                pass                    # day without publications
            else:
                logging.getLogger(__name__).warning(
                    "doee: %s -> HTTP %s", day, response.status_code
                )
                if failures is not None:
                    failures.append(
                        f"doee {day}: HTTP {response.status_code}")
            day += timedelta(days=1)
    finally:
        if own_client:
            client.close()
    return records
