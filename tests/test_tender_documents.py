"""T3 document acquisition + the two probe-verified legacy parsers:
GAEB 90 byte layout (synthetic, built to the byte-verified column spec),
ÖNORM A 2063 structure incl. the Vorbemerkung trap, link extraction from
real payload shapes, dirty-URL rejection."""

import pathlib
from decimal import Decimal

from app.tenders.documents import (
    _DTVP_ZIP_RE,
    _URL_RE,
    _links_from_eforms,
    _links_from_kerndaten,
)
from app.tenders.gaeb90 import parse_gaeb90
from app.tenders.onlv import parse_onlv

FIXTURES = pathlib.Path(__file__).parent / "fixtures" / "tenders"


# ------------------------------------------------------------ GAEB 90

def _line(record: str, payload: str, number: int) -> str:
    body = (record + payload).ljust(74)[:74]
    return body + f"{number:06d}"


def _gaeb90_bytes() -> bytes:
    lines = [
        _line("00", " " * 8 + "83", 1),
        _line("11", " 1 1     N", 2),
        _line("12", "Absperrarmaturen", 3),
        # position: OZ cols 3-11, Menge cols 24-34 (implied 3 dp),
        # Einheit cols 35-38
        _line("21", " 1 1  10 NNN" + " " * 9 + "00000040000Stck", 4),
        _line("25", "Absperrschieber DN100 PN16 GGG40", 5),
        _line("26", "   Gehäuse aus Sphäroguss EN-JS1030, mit", 6),
        _line("26", "   Flanschen nach EN 1092-2.", 7),
        # quantity-open position: col 22 = 'X', empty quantity
        _line("21", " 1 1  20 NNN" + " " * 7 + "X" + " " * 12 + "m", 8),
        _line("25", "PE-Rohr DN50 einschl. Formstücke", 9),
        _line("31", " 1 1", 10),
        _line("99", " " * 65 + "00002", 11),
    ]
    return "\n".join(lines).encode("cp850")


def test_gaeb90_positions_quantities_and_texts():
    positions = parse_gaeb90(_gaeb90_bytes())
    assert len(positions) == 2
    first = positions[0]
    assert first["rn"] == "1.1.10"
    assert first["quantity"] == Decimal("40")   # implied 3 decimals
    assert first["unit"] == "Stck"
    assert first["short_text"] == "Absperrschieber DN100 PN16 GGG40"
    assert "Sphäroguss EN-JS1030" in first["long_text"]  # cp850 umlauts
    assert "Flanschen" in first["long_text"]    # ZA26 lines joined


def test_gaeb90_open_quantity_is_none_never_zero():
    positions = parse_gaeb90(_gaeb90_bytes())
    second = positions[1]
    assert second["quantity"] is None
    assert second["quantity_open"] is True      # flag, not a guess
    assert second["unit"] == "m"


def test_gaeb90_hinweistext_never_bleeds_into_previous_position():
    """Record 20 (Hinweistext) must close the open position — its 26
    lines otherwise land in the previous position's long text (measured
    on a real sanitary LV)."""
    payload = "\n".join([
        _line("21", " 1 1  10 NNN" + " " * 9 + "00000005000Stck", 1),
        _line("25", "Absperrklappe DN100 PN16", 2),
        _line("20", "", 3),
        _line("26", "   Rohrleitungen DN15-DN100 grundiert", 4),
        _line("21", " 1 1  20 NNN" + " " * 9 + "00000002000Stck", 5),
        _line("25", "Kugelhahn DN25", 6),
    ]).encode("cp850")
    positions = parse_gaeb90(payload)
    assert len(positions) == 2
    assert positions[0]["long_text"] is None    # Hinweis NOT absorbed


def test_gaeb90_survives_missing_end_record():
    """Real converter output omits ZA99 entirely — the open position
    must still close at end of input."""
    payload = "\n".join([
        _line("21", " 2 1  10 NNN" + " " * 9 + "00000001000Stck", 1),
        _line("25", "Kugelhahn DN25 PN40", 2),
    ]).encode("cp850")
    positions = parse_gaeb90(payload)
    assert len(positions) == 1
    assert positions[0]["short_text"] == "Kugelhahn DN25 PN40"


# ---------------------------------------------------------------- ONLV

ONLV = """<?xml version="1.0" encoding="UTF-8"?>
<onlv xmlns="http://www.oenorm.at/schema/A2063/2021-03-01">
  <metadaten><dateiname>test.onlv</dateiname></metadaten>
  <ausschreibungs-lv>
    <kenndaten><lvbezeichnung>Test-LV</lvbezeichnung></kenndaten>
    <gliederung-lg>
      <lg-liste>
        <lg nr="06">
          <ueberschrift>Wasserleitungen</ueberschrift>
          <ulg-liste>
            <ulg nr="01">
              <ueberschrift>Armaturen</ueberschrift>
              <positionen>
                <grundtextnr nr="01">
                  <ungeteilteposition mfv="">
                    <pos-eigenschaften>
                      <stichwort>Absperrschieber DN100 PN16 liefern</stichwort>
                      <langtext><p>Gehäuse Sphäroguss EN-JS1030, Flanschen EN 1092-2.</p></langtext>
                      <einheit>Stk</einheit>
                      <lvmenge>40.00</lvmenge>
                    </pos-eigenschaften>
                  </ungeteilteposition>
                </grundtextnr>
                <grundtextnr nr="02">
                  <grundtext><langtext><p>Hydranten nach ÖNORM.</p></langtext></grundtext>
                  <folgeposition ftnr="A" mfv="">
                    <pos-eigenschaften>
                      <stichwort>Unterflurhydrant DN80</stichwort>
                      <einheit>Stk</einheit>
                      <lvmenge>6.00</lvmenge>
                    </pos-eigenschaften>
                  </folgeposition>
                </grundtextnr>
                <grundtextnr nr="03">
                  <ungeteilteposition mfv="">
                    <pos-eigenschaften>
                      <stichwort>Vergabegegenstand und Vertragsbestimmungen</stichwort>
                      <langtext><p>Es gelten die Bestimmungen ...</p></langtext>
                    </pos-eigenschaften>
                  </ungeteilteposition>
                </grundtextnr>
              </positionen>
            </ulg>
          </ulg-liste>
        </lg>
      </lg-liste>
    </gliederung-lg>
  </ausschreibungs-lv>
</onlv>"""


def test_onlv_positions_composed_numbers_and_wvb_discrimination():
    positions = parse_onlv(ONLV.encode("utf-8"))
    assert len(positions) == 2                  # the WVB is NOT a position
    first, second = positions
    assert first["rn"] == "060101"              # lg+ulg+grundtextnr
    assert first["quantity"] == Decimal("40.00")
    assert first["unit"] == "Stk"
    assert first["short_text"] == "Absperrschieber DN100 PN16 liefern"
    assert "EN-JS1030" in first["long_text"]
    assert second["rn"] == "060102A"            # + folgeposition ftnr
    assert second["quantity"] == Decimal("6.00")


def test_onlv_folgeposition_inherits_grundtext():
    """The grundtext is the shared base description of all sibling
    folgepositionen — 325/333 real ÖBB positions live under one; losing
    it loses the harvestable prose."""
    positions = parse_onlv(ONLV.encode("utf-8"))
    hydrant = positions[1]
    assert "Hydranten nach ÖNORM" in hydrant["long_text"]


# ------------------------------------------------------ link extraction

def test_kerndaten_links_from_real_record():
    xml = (FIXTURES / "kerndaten_competition.xml").read_text(
        encoding="utf-8")

    class N:
        pass
    links = _links_from_kerndaten(N(), xml)
    urls = [u for u, note in links]
    assert any("evergabe.at" in u and "TenderOID" in u for u in urls)
    assert any("Unterlagen vollständig" in note for u, note in links)


EFORMS = """<ContractNotice xmlns="urn:x" xmlns:cac="urn:cac" xmlns:cbc="urn:cbc">
  <cac:ProcurementProjectLot>
    <cac:TenderingTerms>
      <cac:CallForTendersDocumentReference>
        <cbc:DocumentType>non-restricted-document</cbc:DocumentType>
        <cac:Attachment><cac:ExternalReference>
          <cbc:URI>https://www.dtvp.de/Satellite/notice/CXP123/documents</cbc:URI>
        </cac:ExternalReference></cac:Attachment>
      </cac:CallForTendersDocumentReference>
    </cac:TenderingTerms>
  </cac:ProcurementProjectLot>
  <cac:ProcurementProjectLot>
    <cac:TenderingTerms>
      <cac:CallForTendersDocumentReference>
        <cac:Attachment><cac:ExternalReference>
          <cbc:URI>https://www.dtvp.de/Satellite/notice/CXP123/documents</cbc:URI>
        </cac:ExternalReference></cac:Attachment>
      </cac:CallForTendersDocumentReference>
    </cac:TenderingTerms>
  </cac:ProcurementProjectLot>
</ContractNotice>"""


def test_eforms_bt15_dedupes_lot_repeats():
    links = _links_from_eforms(EFORMS.encode())
    assert len(links) == 1                      # 2 lots, same URL
    assert links[0][0].endswith("/documents")


def test_dirty_urls_and_dtvp_zip_regex():
    assert not _URL_RE.match("Die Unterlagen sind über das Portal abrufbar")
    assert not _URL_RE.match("office@planer.at")
    assert not _URL_RE.match("apg.vemap.com/x")   # scheme-less
    html = ('<a href="/Satellite/notice/CXP123/documents/archive/'
            'Vergabeunterlagen_CXP123.zip;jsessionid=X">zip</a>')
    assert _DTVP_ZIP_RE.search(html)


def test_at_eforms_notices_are_scanned_for_links():
    """The Kerndaten successor had no branch in collect_links: every
    Austrian notice fell through with zero links and was stamped with a
    permanent kind='none' marker WITHOUT ever being looked at. Its raw
    archive IS eForms XML, so the eForms extractor applies directly."""
    links = _links_from_eforms(EFORMS.encode())
    assert links, "the eForms extractor must find the document link"

    import inspect

    from app.tenders import documents as documents_module
    source = (
        inspect.getsource(documents_module.collect_links)
        + inspect.getsource(documents_module._collect_notice_links)
    )
    assert 'notice.source == "at_eforms"' in source
    # and the unreadable-archive path must NOT reach the marker
    assert "raw archive" in source and "retried later" in source


def test_at_eforms_criteria_use_the_raw_archive_as_the_eforms_document():
    """collect_eforms covers only ted/doee, so at_eforms notices never
    receive an eforms_ref — their structured criteria tier uses raw_ref
    directly via eforms_archive_ref."""
    import inspect
    from types import SimpleNamespace

    from app.tenders import assess as assess_module
    from app.tenders.documents import eforms_archive_ref

    source = inspect.getsource(assess_module)
    assert "eforms_archive_ref(" in source
    assert eforms_archive_ref(SimpleNamespace(
        source="at_eforms", eforms_ref=None, raw_ref="raw/at.xml"
    )) == "raw/at.xml"
