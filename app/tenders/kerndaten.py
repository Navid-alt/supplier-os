"""Austrian Kerndaten poller — the data.gv.at open-data chain that covers
Austrian tenders ABOVE and BELOW the EU threshold (where Austrian SME
tenders actually live). License CC BY 4.0.

SUNSET, verified: the Kerndaten regime (Kerndaten-VO BGBl II 57/2019 +
Anhang VIII BVergG 2018) is repealed effective 2026-09-30 by the
Vergaberechtsnovelle 2026 (BGBl I 8/2026); from 2026-10-01 Austria
publishes eForms instead, with the open-data channel legally guaranteed
to survive. This module is therefore the LEGACY dialect: it stays for
historical backfill (ANKÖ alone serves 41k award records back to 2019),
and its replacement is an eForms parser behind the same fetch() contract
— the interface seam is the module boundary, nothing outside changes.

Chain, verified live 2026-08-01, no auth at any level:
  catalog:  GET data.gv.at/api/hub/search/search?q=kerndaten&limit=100
            -> result.results[].distributions[].access_url[0]
  KDQ:      each URL serves XML, root {.../eproc/kdq/20180626}kdq with
            <item id lastmod><url/></item> entries. The catalog contains
            junk distributions (homepages, PDFs, dead DNS) — a URL counts
            only if its XML root IS a kdq (measured: ~20-25 real ones).
  record:   one XML per procedure, TED-style element names, TWO namespace
            dialects in the wild (kd/v1_7_4 vs kd/2018/12) — parsed by
            LOCAL name only. Root name encodes the record family per
            Anhang VIII: KD_8_1_* announcements (Z2 carries the deadline),
            KD_8_2_* ex-post awards (carry contractor + value + OSB/USB).

Politeness: KDQs are full snapshots (ANKÖ 9 MB); records already ingested
are never re-fetched (the store's idempotency key is checked BEFORE the
record fetch), and a per-run fetch cap bounds first-run cost — capped
items are reported, never silently dropped.
"""

import logging
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

import httpx

from app.tenders import safexml
from app.tenders.safexml import local_name as _local
from app.time_utils import VIENNA

logger = logging.getLogger(__name__)

CATALOG_URL = "https://www.data.gv.at/api/hub/search/search"
KDQ_ROOT = "{http://www.brz.gv.at/eproc/kdq/20180626}kdq"

# Root names encode Anhang + Abschnitt + Ziffer: KD_8_* = klassische
# Auftraggeber (Anhang VIII), KD_7_* = SEKTORENAUFTRAGGEBER (Anhang VII —
# the utility buyers that ARE our niche; live: opendata.mvg.at publishes
# these). Abschnitt 1 = announcements (Z1 Vorinformation -> planning),
# Abschnitt 2 = ex-post awards. Parsed generically so every Anhang maps.
_ROOT_RE = re.compile(r"^KD_\d+_(\d)_Z(\d+)$")
_CTYPE = {"SUPPLIES": "supplies", "WORKS": "works", "SERVICES": "services"}


def _family_from_root(root_name: str) -> str | None:
    match = _ROOT_RE.match(root_name)
    if not match:
        return None
    section, ziffer = match.group(1), match.group(2)
    if section == "1":
        return "planning" if ziffer == "1" else "competition"
    if section == "2":
        return "result"
    return None


def _family(root) -> str | None:
    """Notice family: the ziffer table is only a PRIOR — the Anhänge
    number their Ziffern differently (measured on the real archive:
    KD_7_1_Z1 Sektoren records are live competitions with deadlines and
    document links, 78/78, though Anhang VIII's Z1 means Vorinformation;
    KD_8_1_Z4 is an ex-ante direct-award transparency notice naming a
    CONTRACTOR, 13/13). Content decides, the table only breaks ties:
    an AWARD_CONTRACT block IS a result, a submission deadline IS a
    competition — deriving either from the ziffer alone was a guess."""
    table = _family_from_root(_local(root.tag))
    if table is None:
        return None
    # real records carry AWARD_CONTRACT wrapping AWARDED_CONTRACT —
    # either one is a named winner
    has_award = any(_local(n.tag) in ("AWARD_CONTRACT",
                                      "AWARDED_CONTRACT")
                    for n in root.iter())
    if has_award:
        return "result"
    if _find(root, "PROCEDURE", "DATETIME_RECEIPT_TENDERS") is not None:
        return "competition"
    return table


def _find(root, *path):
    """Namespace-agnostic descent by local names."""
    node = root
    for name in path:
        node = next((c for c in node if _local(c.tag) == name), None)
        if node is None:
            return None
    return node


def _text(root, *path) -> str | None:
    node = _find(root, *path)
    if node is None:
        return None
    if any(_local(c.tag) == "P" for c in node):
        joined = " ".join((p.text or "").strip() for p in node
                          if _local(p.tag) == "P")
        return joined.strip() or None
    return (node.text or "").strip() or None


def _parse_dt(value: str | None) -> datetime | None:
    """Naive values are Vienna local time; offsets and Z pass through.
    Wild-data guard (live find: a record carried year-1 dates that
    PostgreSQL rejects): implausible years mean 'no date', never a crash."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if not 1900 <= parsed.year <= 2200:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=VIENNA)
    return parsed


def parse_record(xml_payload: bytes | str, item_id: str,
                 item_url: str) -> dict | None:
    """One Kerndaten record -> store.ingest contract. None = unparseable.

    Takes BYTES by preference: several live KDQs (all apppool.wko.at
    sources) serve UTF-16 XML, which a text-mode decode mangles into
    NUL-riddled garbage — safexml.fromstring on bytes honors the XML
    declaration's encoding instead."""
    if isinstance(xml_payload, str):
        xml_payload = xml_payload.encode("utf-8")
    try:
        root = safexml.fromstring(xml_payload)
    except ET.ParseError:
        return None
    family = _family(root)
    if family is None:
        return None

    obj = _find(root, "OBJECT_CONTRACT")
    cpv: list[str] = []
    if obj is not None:
        for cpv_code in obj.iter():
            if _local(cpv_code.tag) != "CPV_CODE" or not cpv_code.get("CODE"):
                continue
            # wild data packs several codes into ONE attribute
            # ('48000000-8, 48517000-5', semicolons, leading spaces —
            # 20+ packed values in the real archive); stored verbatim
            # they blind the startswith relevance scan
            for token in re.split(r"[,;\s]+", cpv_code.get("CODE")):
                if token and token not in cpv:
                    cpv.append(token)
    ctype_node = _find(root, "OBJECT_CONTRACT", "TYPE_CONTRACT")
    contract_nature = _CTYPE.get(
        (ctype_node.get("CTYPE") or "").upper()) if ctype_node is not None \
        else None

    threshold = None
    additional = _find(root, "ADDITIONAL_CORE_DATA")
    if additional is not None:
        locals_ = {_local(c.tag) for c in additional}
        if "BELOWTHRESHOLD" in locals_:
            threshold = "USB"
        elif "ABOVETHRESHOLD" in locals_:
            threshold = "OSB"

    value = None
    total = next((n for n in root.iter()
                  if _local(n.tag) == "VAL_TOTAL"), None)
    if total is not None and (total.text or "").strip():
        try:
            value = Decimal(total.text.strip())
        except InvalidOperation:
            value = None

    return {
        "source": "kerndaten",
        "source_notice_id": item_id,
        "procedure_id": _text(root, "OBJECT_CONTRACT", "REFERENCE_NUMBER"),
        "notice_type": family,
        "title": _text(root, "OBJECT_CONTRACT", "TITLE"),
        "buyer_name": _text(root, "CONTRACTING_BODY",
                            "ADDRESS_CONTRACTING_BODY", "OFFICIALNAME"),
        "buyer_country": "AT",
        "buyer_main_activity": None,
        "cpv_codes": cpv,
        "contract_nature": contract_nature,
        "publication_date": _parse_dt(_text(
            root, "ADDITIONAL_CORE_DATA", "DATE_FIRST_PUBLICATION")),
        "deadline": _parse_dt(_text(root, "PROCEDURE",
                                    "DATETIME_RECEIPT_TENDERS")),
        "framework": None,
        "estimated_value": value,
        "currency": "EUR" if value is not None else None,
        "legal_basis": threshold,
        "source_url": item_url,
        # re-serialized from the parsed tree: canonical unicode regardless
        # of the wire encoding (UTF-8 vs the WKO sources' UTF-16)
        "raw_payload": ET.tostring(root, encoding="unicode"),
        "raw_suffix": "xml",
    }


def discover_kdqs(client: httpx.Client) -> list[tuple[str, bytes]]:
    """Catalog -> candidate URLs -> keep only real KDQs (root check).
    Returns (url, content) pairs — the root check already downloads the
    full KDQ (ANKÖ = 9 MB), fetching it a second time for the item
    listing doubled every poll's traffic. The 120s timeout applies here
    too: with the old 30s head-check a slow big KDQ was silently
    dropped from discovery."""
    response = client.get(CATALOG_URL,
                          params={"q": "kerndaten", "limit": 100})
    response.raise_for_status()
    candidates: list[str] = []
    for result in response.json().get("result", {}).get("results", []):
        for dist in result.get("distributions") or []:
            for url in dist.get("access_url") or []:
                if url and url not in candidates:
                    candidates.append(url)
    kdqs = []
    for url in candidates:
        try:
            head = client.get(url, timeout=120)
            root = safexml.fromstring(head.content)
            if root.tag == KDQ_ROOT:
                kdqs.append((url, head.content))
        except Exception:
            continue
    return kdqs


def kdq_items(client: httpx.Client, kdq_url: str,
              content: bytes | None = None
              ) -> list[tuple[str, str | None, str]]:
    """[(globally-unique item id, lastmod, record url)] of one
    Kerndatenquelle. lastmod is the listing's amendment marker —
    Kerndaten records are amended IN PLACE under the same id (measured:
    173/5280 archived records were already amended when first fetched);
    without it, deadline extensions and revocations are invisible."""
    if content is None:
        response = client.get(kdq_url, timeout=120)
        response.raise_for_status()
        content = response.content
    root = safexml.fromstring(content)
    host = httpx.URL(kdq_url).host
    items = []
    for item in root.iter():
        if _local(item.tag) != "item":
            continue
        url_node = next((c for c in item if _local(c.tag) == "url"), None)
        if item.get("id") and url_node is not None and url_node.text:
            items.append((f"{host}:{item.get('id')}",
                          (item.get("lastmod") or "").strip() or None,
                          url_node.text.strip()))
    return items


SUNSET = datetime(2026, 10, 1, tzinfo=VIENNA)
AMENDMENT_CAP = 20   # per KDQ per run — see fetch() docstring


def _unparseable_record(item_id: str, url: str, payload: bytes) -> dict:
    """A fetched-but-unparseable record still gets STORED (store-all-
    flag-never-drop): notice_type 'other', no parsed content, raw
    payload archived for a later reparse when the parser learns the
    format. Dropping it meant the id never entered known_ids — the
    record was re-fetched forever AND consumed a cap slot every run,
    starving parseable records behind it."""
    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError:
        text = payload.decode("latin-1", errors="replace")
    return {
        "source": "kerndaten", "source_notice_id": item_id,
        "procedure_id": None, "notice_type": "other", "title": None,
        "buyer_name": None, "buyer_country": "AT",
        "buyer_main_activity": None, "cpv_codes": [],
        "contract_nature": None, "publication_date": None,
        "deadline": None, "framework": None, "estimated_value": None,
        "currency": None, "legal_basis": None, "source_url": url,
        "raw_payload": text, "raw_suffix": "xml",
    }


def fetch(known_ids: set[str] | dict | None = None, *,
          client: httpx.Client | None = None,
          per_kdq_cap: int = 100,
          failures: list | None = None) -> list[dict]:
    """Records for items not yet ingested. `known_ids` maps base
    source_notice_id -> latest known marker datetime (row creation or a
    previously ingested amendment's lastmod); a plain set means
    skip-only, amendments off. The caller passes it so this module
    never touches the database.

    Amendments: an item whose lastmod is NEWER than our marker is
    re-fetched and ingested as a NEW notice row with source_notice_id
    'base@lastmod' — publications stay immutable, an amendment is a new
    publication. Some KDQs stamp lastmod batch-wide on every export
    (measured on the sozialversicherung listing), which would re-fetch
    unchanged records forever: the store discards content-identical
    amendments, and AMENDMENT_CAP bounds the per-run network cost of
    such phantom re-stamps. New items always take cap priority over
    amendment candidates.

    Per-KDQ containment: one broken KDQ must not abort the others; its
    error lands in `failures` for the caller to re-raise (visibility).
    ZERO discovered KDQs is raised directly — after the 2026-09-30
    sunset the catalog going dark must fail the poll loudly, not report
    empty success forever."""
    known: dict = ({k: None for k in known_ids}
                   if isinstance(known_ids, set) else dict(known_ids or {}))
    own_client = client is None
    client = client or httpx.Client(timeout=60, follow_redirects=True)
    records: list[dict] = []
    try:
        kdqs = discover_kdqs(client)
        if not kdqs:
            raise RuntimeError(
                "kerndaten: no KDQs discovered — catalog moved or the "
                "2026-09-30 sunset arrived; switch TENDER_SOURCES to the "
                "eForms successor")
        if datetime.now(VIENNA) >= SUNSET:
            logger.warning(
                "kerndaten: past the 2026-10-01 eForms switch — this source "
                "is legacy backfill only"
            )
        for kdq_url, kdq_content in kdqs:
            try:
                new_items: list[tuple[str, str]] = []
                amendments: list[tuple[str, str]] = []
                for item_id, lastmod, url in kdq_items(
                        client, kdq_url, content=kdq_content):
                    if item_id not in known:
                        new_items.append((item_id, url))
                        continue
                    marker = known[item_id]
                    modified = _parse_dt(lastmod)
                    if (marker is not None and modified is not None
                            and modified > marker):
                        amendments.append(
                            (f"{item_id}@{lastmod}", url))
                if len(new_items) > per_kdq_cap:
                    logger.info(
                        "kerndaten: %s has %d new items, fetching %d this "
                        "run (rest next run)",
                        kdq_url, len(new_items), per_kdq_cap,
                    )
                    new_items = new_items[:per_kdq_cap]
                budget = min(AMENDMENT_CAP,
                             max(0, per_kdq_cap - len(new_items)))
                if len(amendments) > budget:
                    logger.info(
                        "kerndaten: %s: %d amended items, fetching %d this run",
                        kdq_url, len(amendments), budget,
                    )
                    amendments = amendments[:budget]
                unparseable = 0
                fetch_failed = 0
                for item_id, url in new_items + amendments:
                    parts = urlsplit(url or "")
                    if parts.scheme not in ("http", "https") \
                            or not parts.netloc:
                        # TERMINAL: a record URL that is not a URL at all
                        # (measured live 2026-09-24: an AMA listing item
                        # whose <url> is literally 'EMPTY'). Treated as
                        # transient it was retried forever AND raised the
                        # "source errors" alarm on every daily poll.
                        records.append(_unparseable_record(
                            item_id, url or "",
                            f"ungültige Datensatz-URL: {url!r}".encode()))
                        continue
                    time.sleep(0.2)     # politeness: public infrastructure
                    try:
                        response = client.get(url, timeout=30)
                        response.raise_for_status()
                    except httpx.HTTPStatusError as exc:
                        code = exc.response.status_code
                        if code in (404, 410):
                            # TERMINAL: the record is gone. Store a
                            # flagged marker so the id enters known_ids —
                            # a bare skip re-consumed a cap slot (plus
                            # the politeness sleep) on EVERY future run,
                            # and a dead url at the head of a listing
                            # permanently starved the items behind it.
                            records.append(_unparseable_record(
                                item_id, url,
                                f"HTTP {code} beim Abruf".encode()))
                        else:
                            fetch_failed += 1
                            logger.warning(
                                "kerndaten: %s -> %s, skipped", url, exc
                            )
                        continue
                    except Exception as exc:
                        # transient (DNS, timeout, 5xx): no marker — the
                        # id stays unknown and is retried next run
                        fetch_failed += 1
                        logger.warning(
                            "kerndaten: %s -> %s, skipped", url, exc
                        )
                        continue
                    record = parse_record(response.content, item_id, url)
                    if record is None:
                        # From 2026-10-01 the SAME Kerndatenquellen serve
                        # eForms records (BMJ-Rundschreiben 2026-0.151.233:
                        # metadata form and KDQ format stay unchanged, only
                        # the Kerndaten become eForms-SDK XML). parse_record
                        # knows the legacy KD_* roots only, so every
                        # Austrian notice would have been shelved here as an
                        # unparseable 'other' — and, its id then known,
                        # never looked at again.
                        from app.tenders import at_eforms
                        record = at_eforms.parse_notice(
                            response.content, item_id, url)
                    if record is None:
                        unparseable += 1
                        record = _unparseable_record(
                            item_id, url, response.content)
                    records.append(record)
                if fetch_failed and failures is not None:
                    # visible to poll() -> failed registry, like the
                    # at_eforms loop: a print alone reported SUCCESS
                    # while records silently went unfetched
                    failures.append(
                        f"kerndaten {kdq_url}: {fetch_failed} record "
                        f"fetch(es) failed (transient — retried next run)")
                if unparseable:
                    logger.warning(
                        "kerndaten: %s: %d/%d records unparseable (unknown "
                        "root or bad XML) — stored verbatim as notice_type "
                        "'other' for a later reparse",
                        kdq_url, unparseable,
                        len(new_items) + len(amendments),
                    )
            except Exception as exc:
                logger.warning("kerndaten: KDQ %s failed: %s", kdq_url, exc)
                if failures is not None:
                    failures.append(f"kerndaten {kdq_url}: {exc}")
    finally:
        if own_client:
            client.close()
    return records
