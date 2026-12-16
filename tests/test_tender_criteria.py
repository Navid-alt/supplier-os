"""T4 criteria layer: eForms parser (both SDK generations), codelists,
prose-heading scan, grader — pure-function tests, no DB."""

import json
import pathlib

from app.tenders.assess import prose_criteria_block
from app.tenders.codelists import EXCLUSION_GROUND_LABELS, SELECTION_CRITERION_FAMILIES
from app.tenders.criteria import parse_eforms_criteria
from evals.tender_eval import aggregate_criteria, grade_criteria_case

FIXTURES = pathlib.Path(__file__).parent / "fixtures" / "tenders"


# --------------------------------------------------- eForms parse (1.12+)

NEW_GEN = """<ContractNotice xmlns="urn:x" xmlns:cac="urn:cac"
  xmlns:cbc="urn:cbc" xmlns:efac="urn:efac" xmlns:ext="urn:ext">
  <cbc:CustomizationID>eforms-sdk-1.13</cbc:CustomizationID>
  <cac:TenderingTerms>
    <cac:TendererQualificationRequest>
      <cac:SpecificTendererRequirement>
        <cbc:TendererRequirementTypeCode listName="exclusion-ground"
          >exg-crim-corrpt</cbc:TendererRequirementTypeCode>
        <cbc:Description languageID="DEU">Eigenerklärung gemäß
          Formblatt L124.</cbc:Description>
      </cac:SpecificTendererRequirement>
    </cac:TendererQualificationRequest>
    <cac:TendererQualificationRequest>
      <cac:SpecificTendererRequirement>
        <cbc:TendererRequirementTypeCode
          listName="selection-criteria-source"
          >epo-procurement-document</cbc:TendererRequirementTypeCode>
      </cac:SpecificTendererRequirement>
    </cac:TendererQualificationRequest>
  </cac:TenderingTerms>
  <cac:ProcurementProjectLot>
    <ext:UBLExtensions><efac:SelectionCriteria>
      <cbc:TendererRequirementTypeCode listName="selection-criterion"
        >slc-abil-ref-supply</cbc:TendererRequirementTypeCode>
      <cbc:Description languageID="ENG">Two references.</cbc:Description>
      <cbc:Description languageID="DEU">Zwei Referenzen über
        vergleichbare Lieferungen.</cbc:Description>
    </efac:SelectionCriteria></ext:UBLExtensions>
  </cac:ProcurementProjectLot>
  <cac:ProcurementProjectLot>
    <ext:UBLExtensions><efac:SelectionCriteria>
      <cbc:TendererRequirementTypeCode listName="selection-criterion"
        >slc-abil-ref-supply</cbc:TendererRequirementTypeCode>
      <cbc:Description languageID="DEU">Zwei Referenzen über
        vergleichbare Lieferungen.</cbc:Description>
    </efac:SelectionCriteria></ext:UBLExtensions>
  </cac:ProcurementProjectLot>
</ContractNotice>"""


def test_new_generation_codes_families_and_german_description():
    result = parse_eforms_criteria(NEW_GEN.encode())
    assert result["sdk"] == "eforms-sdk-1.13"
    assert result["criteria_in_documents"] is True
    by_code = {c["code"]: c for c in result["criteria"]}
    assert by_code["exg-crim-corrpt"]["family"] == "ausschluss"
    assert "Formblatt L124" in by_code["exg-crim-corrpt"]["verbatim_quote"]
    ref = by_code["slc-abil-ref-supply"]
    assert ref["family"] == "eignung-technisch"
    # German description preferred over English, lot repeats deduped
    assert "vergleichbare Lieferungen" in ref["verbatim_quote"]
    assert sum(1 for c in result["criteria"]
               if c["code"] == "slc-abil-ref-supply") == 1


# ---------------------------------------------- eForms parse (pre-1.12)

OLD_GEN = """<ContractNotice xmlns:cac="urn:cac" xmlns:cbc="urn:cbc"
  xmlns:efac="urn:efac">
  <cbc:CustomizationID>eforms-sdk-1.10</cbc:CustomizationID>
  <cac:ProcurementProjectLot>
    <efac:SelectionCriteria>
      <cbc:CriterionTypeCode listName="selection-criterion"
        >ef-stand</cbc:CriterionTypeCode>
      <cbc:CalculationExpressionCode listName="usage"
        >used</cbc:CalculationExpressionCode>
      <cbc:Description languageID="DEU">Mindestjahresumsatz 2 Mio.
        EUR.</cbc:Description>
    </efac:SelectionCriteria>
    <efac:SelectionCriteria>
      <cbc:CriterionTypeCode listName="selection-criterion"
        >tp-abil</cbc:CriterionTypeCode>
      <cbc:CalculationExpressionCode listName="usage"
        >n-used</cbc:CalculationExpressionCode>
      <cbc:Description languageID="DEU">Nicht verwendet.</cbc:Description>
    </efac:SelectionCriteria>
  </cac:ProcurementProjectLot>
</ContractNotice>"""


def test_old_generation_coarse_codes_and_n_used_skip():
    result = parse_eforms_criteria(OLD_GEN.encode())
    codes = [c["code"] for c in result["criteria"]]
    assert codes == ["ef-stand"]     # the n-used criterion is NOT a demand
    assert result["criteria"][0]["family"] == "eignung-wirtschaftlich"
    assert "Mindestjahresumsatz" in result["criteria"][0]["verbatim_quote"]


def test_real_sdk112_notice_fixture_criteria_in_documents():
    """The committed real TED notice (SDK 1.12, AT buyer): source
    pointers say epo-procurement-document, ARGE legal-form prose and
    the BT-70 execution condition are captured verbatim."""
    payload = (FIXTURES / "eforms_sdk112_at.xml").read_bytes()
    result = parse_eforms_criteria(payload)
    assert result["sdk"] == "eforms-sdk-1.12"
    assert result["criteria_in_documents"] is True
    families = {c["family"] for c in result["criteria"]}
    assert "formal" in families
    quotes = " ".join(c["verbatim_quote"] or "" for c in result["criteria"])
    assert "Bietergemeinschaft" in quotes


def test_unparseable_payload_returns_none():
    assert parse_eforms_criteria(b"not xml at all") is None


def test_codelists_have_german_labels_for_every_family_key():
    assert set(SELECTION_CRITERION_FAMILIES.values()) <= {
        "eignung-technisch", "eignung-wirtschaftlich", "eignung-befugt",
        "sonstig"}
    assert len(EXCLUSION_GROUND_LABELS) >= 55   # 24 old + 31 new


# --------------------------------------------------- prose heading scan

def test_prose_block_cut_and_absence():
    text = ("Beschaffung von Absperrklappen. Verlangte Nachweise: "
            "Handelsregisterauszug, Referenzen.")
    block = prose_criteria_block(text)
    assert block.startswith("Verlangte Nachweise")
    assert "Handelsregisterauszug" in block
    assert prose_criteria_block("Lieferung von Schiebern DN100.") is None
    assert prose_criteria_block(None) is None


# ------------------------------------------------------------- grader

def test_grader_exact_match_over_extraction_and_optional():
    gold = {"criteria": [
        {"family": "eignung-technisch", "binds": "bidder",
         "must_quote": "drei Referenzen"}],
        "optional": [
        {"family": "formal", "binds": "bidder",
         "must_quote": "Präqualifizierte"}]}
    prediction = {"criteria": [
        {"family": "eignung-technisch", "binds": "bidder",
         "verbatim_quote": "Es sind DREI  Referenzen vorzulegen."},
        {"family": "formal", "binds": "bidder",
         "verbatim_quote": "Präqualifizierte Unternehmen..."},
        {"family": "produkt", "binds": "product",
         "verbatim_quote": "erfundenes Kriterium"}]}
    graded = grade_criteria_case(prediction, gold)
    assert graded["correct"] == 1            # whitespace/case-normalized
    assert graded["missed"] == []
    assert len(graded["over_extracted"]) == 1   # optional absorbed, the
    scores = aggregate_criteria({"case": graded})   # invention penalized
    assert scores["gold_total"] == 1
    assert scores["criteria_accuracy"] == 0.5    # 1 / (1 gold + 1 over)


def test_grader_trap_case_empty_is_perfect_nonempty_is_error():
    gold = {"criteria": [], "optional": []}
    perfect = grade_criteria_case({"criteria": []}, gold)
    assert perfect["gold"] == 0 and not perfect["over_extracted"]
    wrong = grade_criteria_case({"criteria": [
        {"family": "formal", "binds": "bidder",
         "verbatim_quote": "Der Zuschlag wird erteilt"}]}, gold)
    assert len(wrong["over_extracted"]) == 1


def test_golden_tender_cases_are_wellformed():
    directory = pathlib.Path(__file__).parent.parent / "evals" \
        / "golden_cases_tender"
    cases = sorted(directory.glob("*.json"))
    assert len(cases) >= 8
    names = set()
    for path in cases:
        case = json.loads(path.read_text(encoding="utf-8"))
        names.add(case["name"])
        assert case["text"]
        for want in case["criteria"] + case.get("optional", []):
            # a must_quote that is not verbatim in the text can never be
            # matched by a verbatim-gated extractor — broken label
            assert " ".join(want["must_quote"].split()).casefold() in \
                " ".join(case["text"].split()).casefold(), \
                f"{case['name']}: quote not in text: {want['must_quote']}"
    assert "trap_zuschlag_keine_kriterien" in names


def test_espd_pointers_mean_the_criteria_are_not_in_this_notice():
    """Only 'epo-procurement-document' used to count as "criteria live
    elsewhere". A real archived SDK-1.14 notice points BOTH sources at
    the ESPD request (epo-acc-espd-request; epo-sub-espd in 1.12-1.13)
    and read 'go' with every exclusion and selection criterion unread.
    Anything but epo-notice is unread, not absent."""
    for pointer in ("epo-acc-espd-request", "epo-sub-espd",
                    "some-future-tailoring"):
        payload = NEW_GEN.replace("epo-procurement-document", pointer)
        assert parse_eforms_criteria(payload.encode())[
            "criteria_in_documents"] is True, pointer

    in_notice = NEW_GEN.replace("epo-procurement-document", "epo-notice")
    assert parse_eforms_criteria(in_notice.encode())[
        "criteria_in_documents"] is False
