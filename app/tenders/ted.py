"""TED (Tenders Electronic Daily) poller — the EU above-threshold feed.

API surface verified live 2026-08-01: POST /v3/notices/search, no auth,
JSON body {query, fields, page, limit<=250}; envelope keys notices /
totalNoticeCount / timedOut. Reuse of notice data is explicitly permitted
incl. commercially (Commission Decision 2011/833/EU). Field shapes are
inconsistent by design — this parser owns all of that:

  - notice-title.<lang> is a string, buyer-name.<lang> an ARRAY
  - German buyers occasionally publish only under .eng — fall back over
    all languages instead of assuming .deu
  - classification-cpv / contract-nature repeat values (procedure + lot
    flattening) — dedupe
  - deadline is split into per-lot date and time arrays and may be absent
    even on competition notices
  - country values are ISO alpha-3 (DEU/AUT), config speaks alpha-2
  - money fields are sometimes strings, sometimes numbers

The query carries a publication-date floor: without one, pre-eForms
notices (2016-era) surface with sparse fields.
"""

import json
import logging
import time
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

import httpx

from app.config import settings
from app.time_utils import VIENNA

logger = logging.getLogger(__name__)

SEARCH_URL = "https://api.ted.europa.eu/v3/notices/search"
PAGE_LIMIT = 250
FIELDS = [
    "publication-number", "publication-date", "notice-title", "buyer-name",
    "buyer-country", "main-activity", "classification-cpv",
    "contract-nature", "form-type", "notice-type",
    "deadline-receipt-tender-date-lot", "deadline-receipt-tender-time-lot",
    "framework-agreement-lot", "procedure-identifier",
    "estimated-value-proc", "estimated-value-cur-proc", "links",
    # award side (T2 winner intelligence — consumed by tenders/awards.py)
    "winner-name", "winner-country", "winner-decision-date",
    "contract-conclusion-date",
    # BT-1311: the only deadline a two-stage procedure publishes
    "deadline-receipt-request",
    "total-value", "total-value-cur", "result-value-notice",
    "result-value-cur-notice", "contract-duration-start-date-lot",
    "contract-duration-end-date-lot", "duration-period-value-lot",
    "duration-period-unit-lot",
]

ALPHA3 = {"AT": "AUT", "DE": "DEU", "CH": "CHE"}
ALPHA2 = {v: k for k, v in ALPHA3.items()}


def build_query(since: date, countries: list[str],
                cpv_families: list[str]) -> str:
    cpv = " ".join(f"{f}*" for f in cpv_families)
    iso3 = []
    for c in countries:
        code = ALPHA3.get(c, c if len(c) == 3 else None)
        if code is None:
            # TED speaks alpha-3; an unmapped alpha-2 would silently
            # match NOTHING for that country — a config error must be loud
            raise ValueError(f"tender_countries: '{c}' has no alpha-3 "
                             f"mapping (extend ted.ALPHA3)")
        iso3.append(code)
    return (f"classification-cpv IN ({cpv}) "
            f"AND buyer-country IN ({' '.join(iso3)}) "
            f"AND publication-date>={since.strftime('%Y%m%d')}")


def _lang_str(value) -> str | None:
    """Per-language object -> German preferred, then English, then any
    language deterministically; values may be strings or arrays."""
    if not isinstance(value, dict):
        return value if isinstance(value, str) else None
    for lang in ("deu", "eng", *sorted(value)):
        raw = value.get(lang)
        if isinstance(raw, list):
            raw = raw[0] if raw else None
        if raw:
            return str(raw)
    return None


def _dedupe(values) -> list[str]:
    seen: list[str] = []
    for v in values or []:
        if str(v) not in seen:
            seen.append(str(v))
    return seen


def _first_scalar(value):
    """TED wraps notice-level fields in one-element arrays at whim; a
    list fed onward would silently kill Decimal parsing (value lost) or
    overflow VARCHAR(3) at flush (currency)."""
    if isinstance(value, list):
        return value[0] if value else None
    return value


def _parse_money(value) -> Decimal | None:
    value = _first_scalar(value)
    if value is None:
        return None
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return None


def _parse_ted_date(value: str | None) -> datetime | None:
    """TED emits date+zone without time ('2026-07-20+02:00', '2026-12-31Z')."""
    if not value:
        return None
    text = str(value)
    zone = "+00:00"
    for marker in ("Z", "+", "-"):
        idx = text.find(marker, 8)      # past yyyy-mm-dd
        if idx > 0:
            zone = "+00:00" if marker == "Z" else text[idx:]
            text = text[:idx]
            break
    try:
        parsed = datetime.fromisoformat(f"{text}T00:00:00{zone}")
    except ValueError:
        return None
    return parsed if 1900 <= parsed.year <= 2200 else None


def _deadline(notice: dict) -> datetime | None:
    """EARLIEST lot deadline — the ratified inquiry convention (deadline =
    earliest position date) applied to lots: a later lot must never mask
    an earlier close. Unparseable entries are skipped, not fatal; the
    lot's own time is attached only when the arrays align by index."""
    lots = _tender_deadlines(notice)
    return min(lots) if lots else None


def _tender_deadlines(notice: dict) -> list[datetime]:
    """Every parseable BT-131 lot deadline, in lot order."""
    dates = notice.get("deadline-receipt-tender-date-lot") or []
    times = notice.get("deadline-receipt-tender-time-lot") or []
    lots: list[datetime] = []
    for index, raw_date in enumerate(dates):
        day = _parse_ted_date(raw_date)
        if day is None:
            continue
        # Aligned arrays -> the lot's own time. MISALIGNED arrays (TED
        # omits the time for some lots) used to drop the clock for
        # EVERY lot, collapsing a 10:00 deadline to 00:00 — with the
        # earliest-lot convention that can report "Frist abgelaufen" a
        # day early and no-go a tender still open that morning. When all
        # published times agree, that single value is unambiguous and is
        # used; otherwise the date stands alone, never an invented hour.
        clock_raw = None
        if len(times) == len(dates):
            clock_raw = times[index]
        elif times:
            distinct = {str(t) for t in times}
            if len(distinct) == 1:
                clock_raw = next(iter(distinct))
        if clock_raw is not None:
            clock = str(clock_raw).split("+")[0].split("Z")[0]
            try:
                hh, mm, ss = (int(p) for p in clock.split(":"))
                day = day.replace(hour=hh, minute=mm, second=ss)
            except ValueError:
                pass
        lots.append(day)
    return lots


def _request_deadline(notice: dict) -> datetime | None:
    """BT-1311 'deadline-receipt-request': full ISO datetimes with offset
    ('2026-03-05T10:00:00+01:00'), one per lot; earliest wins."""
    lots = _request_deadlines(notice)
    return min(lots) if lots else None


def _request_deadlines(notice: dict) -> list[datetime]:
    values = notice.get("deadline-receipt-request") or []
    if not isinstance(values, list):
        values = [values]
    lots: list[datetime] = []
    for value in values:
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            continue
        if parsed.tzinfo is None or not 1900 <= parsed.year <= 2200:
            continue
        lots.append(parsed)
    return lots


def deadline_entries(notice: dict) -> list[tuple[datetime, str]]:
    """All (deadline, kind) pairs of one search hit — tender deadlines
    first, so an equal request deadline never wins a tie (the
    _deadline_and_kind rule). Consumed by the expiry check, which needs
    the LAST lot, not the first."""
    return ([(d, "angebot") for d in _tender_deadlines(notice)]
            + [(d, "teilnahme") for d in _request_deadlines(notice)])


def _deadline_and_kind(notice: dict) -> dict:
    """The earliest deadline and which one it is. Two-stage procedures
    (neg-w-call, restricted) carry only the request-to-participate
    deadline; reading the tender deadline alone left 15 of 25 relevant
    TED competitions in our store with no deadline at all."""
    tender = _deadline(notice)
    request = _request_deadline(notice)
    if request is not None and (tender is None or request < tender):
        return {"deadline": request, "deadline_kind": "teilnahme"}
    if tender is not None:
        return {"deadline": tender, "deadline_kind": "angebot"}
    return {"deadline": None, "deadline_kind": None}

def _framework(notice: dict) -> bool | None:
    values = notice.get("framework-agreement-lot")
    if not values:
        return None
    return any(str(v) != "none" for v in values)


def to_record(notice: dict) -> dict:
    """One TED search hit -> the store.ingest contract."""
    countries = notice.get("buyer-country") or []
    # unmapped alpha-3 stays None — truncating 'POL' to 'PO' would
    # fabricate a country code that ISO assigns to something else
    country = ALPHA2.get(str(countries[0])) if countries else None
    links = notice.get("links") or {}
    html = links.get("html") or {}
    # deterministic nature: a mixed-lot notice (supplies+works flattened
    # into one array) must not flip relevance with array order — prefer
    # supplies (our niche interest), then works, then services
    natures = set(_dedupe(notice.get("contract-nature")))
    nature = next((n for n in ("supplies", "works", "services")
                   if n in natures), None) or (sorted(natures)[0]
                                               if natures else None)
    return {
        "source": "ted",
        "source_notice_id": str(notice["publication-number"]),
        "procedure_id": _first_scalar(notice.get("procedure-identifier")),
        # dir-awa-pre = ex-ante direct-award transparency (a winner is
        # named) -> result, matching the DÖE mapping; 'other' would blind
        # T2 to direct-award winners AND break cross-source twins
        "notice_type": {"competition": "competition", "result": "result",
                        "change": "change", "cont-modif": "change",
                        "dir-awa-pre": "result",
                        "planning": "planning"}.get(
                            notice.get("form-type"), "other"),
        "title": _lang_str(notice.get("notice-title")),
        "buyer_name": _lang_str(notice.get("buyer-name")),
        "buyer_country": country,
        "buyer_main_activity": _dedupe(
            notice.get("main-activity"))[0]
        if notice.get("main-activity") else None,
        "cpv_codes": _dedupe(notice.get("classification-cpv")),
        "contract_nature": nature,
        "publication_date": _parse_ted_date(notice.get("publication-date")),
        **_deadline_and_kind(notice),
        "framework": _framework(notice),
        "estimated_value": _parse_money(notice.get("estimated-value-proc")),
        "currency": _first_scalar(notice.get("estimated-value-cur-proc")),
        "legal_basis": None,
        "source_url": html.get("DEU") or next(iter(html.values()), None),
        "raw_payload": json.dumps(notice, ensure_ascii=False),
        "raw_suffix": "json",
    }


def fetch(since: date | None = None, *, client: httpx.Client | None = None,
          max_pages: int = 40) -> list[dict]:
    """All notices matching the configured niche since `since` (default:
    the configured re-scan window). Returns store.ingest records."""
    since = since or (
        datetime.now(VIENNA).date()
        - timedelta(days=settings.tender_poll_days_back)
    )
    query = build_query(since, settings.tender_country_list,
                        settings.tender_cpv_family_list)
    own_client = client is None
    client = client or httpx.Client(timeout=60)
    records: list[dict] = []
    try:
        page = 1
        while page <= max_pages:
            for attempt in range(5):
                response = client.post(SEARCH_URL, json={
                    "query": query, "fields": FIELDS,
                    "page": page, "limit": PAGE_LIMIT,
                })
                if response.status_code != 429:
                    break
                time.sleep(8 * (attempt + 1))
            response.raise_for_status()
            payload = response.json()
            if payload.get("timedOut"):
                # 200 with partial results — silent truncation is exactly
                # what this module family must never do
                logger.warning(
                    "ted: search TIMED OUT server-side on page %d — "
                    "results incomplete, next poll re-covers the window",
                    page,
                )
            notices = payload.get("notices") or []
            for n in notices:
                # per-notice containment: one malformed notice must not
                # abort the whole window (it would re-fail every poll —
                # a permanent livelock on data TED will never change).
                # The loss is logged loudly instead of silently raised.
                try:
                    records.append(to_record(n))
                except Exception as exc:
                    logger.warning(
                        "ted: notice %s unparseable, SKIPPED: %s",
                        n.get("publication-number", "?"), exc,
                    )
            if len(notices) < PAGE_LIMIT:
                total = payload.get("totalNoticeCount")
                if total is not None and total > len(records):
                    logger.warning(
                        "ted: collected %d of %s reported notices — window "
                        "incomplete",
                        len(records), total,
                    )
                break
            page += 1
        else:
            logger.warning(
                "ted: page cap %d reached — increase max_pages or narrow "
                "the window (notices so far: %d)",
                max_pages, len(records),
            )
    finally:
        if own_client:
            client.close()
    return records
