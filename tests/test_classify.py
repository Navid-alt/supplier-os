"""classify (LLM point #3) guarantees: the schema + verbatim-evidence
gate, the quoted-history cut, the proposal thresholds, the golden set's
composition, and the grader's no-partial-credit rules. Pure unit tests —
the DB-backed pipeline side lives in test_reply_classification.py."""

import pytest

from app.classify import (
    LABELS,
    UNKLAR,
    ClassifyInvalid,
    ReplyClassification,
    parse_output,
    proposal_for,
    reply_input_text,
    strip_quoted_history,
)
from evals.classify_eval import (
    FAILED,
    _fold,
    aggregate_classify,
    case_input,
    golden_prediction,
    grade_classify_case,
    load_cases,
)

REPLY = "Betreff: AW: Angebot\n\nHiermit bestellen wir wie angeboten."


# ------------------------------------------------------------- the gate

def test_valid_output_parses():
    result = parse_output(
        '{"label": "won", "confidence": 0.93, '
        '"evidence_quote": "Hiermit bestellen wir"}', REPLY)
    assert result.label == "won" and result.confidence == 0.93


def test_fenced_output_with_trailing_prose_parses():
    text = ('```json\n{"label": "won", "confidence": 0.9, '
            '"evidence_quote": "bestellen wir wie angeboten"}\n```\n'
            'Begründung: klare Bestellung.')
    assert parse_output(text, REPLY).label == "won"


def test_evidence_is_whitespace_and_case_folded():
    result = parse_output(
        '{"label": "won", "confidence": 0.9, '
        '"evidence_quote": "HIERMIT   bestellen\\nwir"}', REPLY)
    assert result.label == "won"


@pytest.mark.parametrize("payload, reason", [
    ('{"label": "won", "confidence": 0.9, '
     '"evidence_quote": "Wir bestellen alles"}', "verbatim"),
    ('{"label": "order", "confidence": 0.9, '
     '"evidence_quote": "Hiermit bestellen wir"}', "schema"),
    ('{"label": "won", "confidence": 1.4, '
     '"evidence_quote": "Hiermit bestellen wir"}', "schema"),
    ('{"label": "won", "confidence": 0.9, '
     '"evidence_quote": "Hiermit bestellen wir", "reason": "x"}', "schema"),
    ('{"label": "won", "confidence": 0.9}', "schema"),
    ("Das ist eine Bestellung.", "JSON"),
])
def test_invalid_output_is_a_failed_call(payload, reason):
    with pytest.raises(ClassifyInvalid) as exc:
        parse_output(payload, REPLY)
    assert reason in str(exc.value)


def test_evidence_from_subject_and_attachment_is_verbatim():
    text = reply_input_text("Bestellung 4711", "Siehe Anhang.",
                            ["Bestellung_4711.pdf"])
    assert parse_output('{"label": "won", "confidence": 0.9, '
                        '"evidence_quote": "Bestellung_4711.pdf"}', text)
    assert parse_output('{"label": "won", "confidence": 0.9, '
                        '"evidence_quote": "Bestellung 4711"}', text)


# ------------------------------------------------------ quoted history

def test_gmail_history_is_cut():
    body = ("Wir melden uns.\n\nAm 18.09.2026 um 14:12 schrieb Vertrieb "
            "<v@x.example>:\n> Gerne bieten wir Ihnen an\n> Bestellung")
    assert strip_quoted_history(body) == "Wir melden uns."


def test_wrapped_gmail_header_is_cut():
    body = ("Danke.\n\nAm Do., 18. Sept. 2026 um 14:12 Uhr\nschrieb "
            "Vertrieb <v@x.example>:\nGerne bieten wir Ihnen an")
    assert strip_quoted_history(body) == "Danke."


def test_outlook_history_is_cut():
    body = ("Wir prüfen.\n\n-----Ursprüngliche Nachricht-----\nVon: V\n"
            "Gesendet: heute\nBestellungen bitte an vertrieb@x.example")
    assert strip_quoted_history(body) == "Wir prüfen."
    body2 = ("Wir prüfen.\n\nVon: Vertrieb <v@x.example>\nGesendet: "
             "heute\nAn: k@y.example\n\nGerne bieten wir an")
    assert strip_quoted_history(body2) == "Wir prüfen."


def test_von_line_without_header_block_is_kept():
    body = "Von: Montag an ist die Baustelle offen.\nWir bestellen."
    assert "Wir bestellen." in strip_quoted_history(body)


def test_reply_written_inside_the_quote_falls_back_to_full_body():
    body = "> Gerne bieten wir an\n> Summe 100 EUR"
    assert strip_quoted_history(body) == body


# ------------------------------------------------------------ proposal

def _r(label, confidence):
    return ReplyClassification(label=label, confidence=confidence,
                               evidence_quote="xx")


def test_proposal_offers_outcomes_only_for_confident_decisions():
    assert proposal_for(_r("won", 0.95), 0.85) == "won"
    assert proposal_for(_r("lost", 0.85), 0.85) == "lost"
    assert proposal_for(_r("question", 0.99), 0.85) is None
    assert proposal_for(_r("negotiating", 0.99), 0.85) is None
    assert proposal_for(_r("other", 0.99), 0.85) is None


def test_low_confidence_reads_unklar_never_an_outcome():
    for label in LABELS:
        assert proposal_for(_r(label, 0.84), 0.85) == UNKLAR


def test_evidence_is_read_back_from_the_call_or_gone():
    from app.classify import evidence_from_call

    assert evidence_from_call(
        '```json\n{"label": "won", "confidence": 0.9, '
        '"evidence_quote": "Wir bestellen"}\n```') == "Wir bestellen"
    for scrubbed in (None, "", "kein JSON", "[1, 2]"):
        assert evidence_from_call(scrubbed) is None


# ---------------------------------------------------------- golden set

def test_golden_classify_cases_are_wellformed():
    cases = load_cases()
    assert len(cases) >= 25
    names = [c["name"] for c in cases]
    assert len(names) == len(set(names))
    assert {c["label"] for c in cases} == set(LABELS)
    for case in cases:
        text = case_input(case)
        assert case["evidence_any"], case["name"]
        for phrase in case["evidence_any"]:
            # a phrase the verbatim-gated model cannot quote from the text
            # it is shown can never be matched — a broken label
            assert _fold(phrase) in _fold(text), (case["name"], phrase)
        # the quoted-history cut must remove OUR quote mail from the input
        assert "Gerne bieten wir Ihnen an" not in text, case["name"]
    # the traps the task was specified with
    for required in ("other_vorerst_nicht", "other_abwesenheitsnotiz",
                     "won_mixed_with_question", "lost_mitbewerber",
                     "won_po_attached", "negotiating_rabatt",
                     "question_conditional_order",
                     "negotiating_mitbewerber_preis"):
        assert required in names, required


# -------------------------------------------------------------- grader

def test_replay_golden_self_test_scores_100():
    cases = load_cases()
    per_case = {c["name"]: grade_classify_case(golden_prediction(c), c)
                for c in cases}
    scores = aggregate_classify(per_case)
    assert scores["classify_accuracy"] == 1.0
    assert scores["failed"] == scores["confident_wrong"] == 0


def test_right_label_wrong_sentence_is_wrong():
    case = {"label": "won", "evidence_any": ["hiermit bestellen wir"]}
    graded = grade_classify_case(
        {"label": "won", "confidence": 0.9,
         "evidence_quote": "Mit freundlichen Grüßen"}, case)
    assert graded["label_ok"] and not graded["correct"]


def test_failed_call_counts_wrong_and_shows_in_confusion():
    case = {"label": "lost", "evidence_any": ["Absage"]}
    graded = grade_classify_case(None, case)
    assert graded["predicted"] == FAILED and not graded["correct"]
    scores = aggregate_classify({"c": graded})
    assert scores["failed"] == 1
    assert scores["confusion"] == {"lost": {FAILED: 1}}
    assert scores["classify_accuracy"] == 0.0


def test_confident_wrong_is_reported_separately():
    case = {"label": "other", "evidence_any": ["vorerst nicht"]}
    wrong = grade_classify_case(
        {"label": "won", "confidence": 0.9,
         "evidence_quote": "wir bestellen vorerst nicht"}, case, 0.85)
    assert wrong["confident_wrong"]
    unsure = grade_classify_case(
        {"label": "won", "confidence": 0.5,
         "evidence_quote": "wir bestellen vorerst nicht"}, case, 0.85)
    assert not unsure["confident_wrong"]
    right_but_low = grade_classify_case(
        {"label": "other", "confidence": 0.5,
         "evidence_quote": "wir bestellen vorerst nicht"}, case, 0.85)
    assert right_but_low["correct"] and right_but_low["below_threshold"]


class _Session:
    def commit(self):
        pass


def test_live_runner_waits_out_429_instead_of_scoring_it(monkeypatch):
    """The shared provider account throttles (429) on busy days; a
    throttled case used to score as a model failure."""
    import app.classify as classify_mod
    from app.classify import Classified
    from app.llm import LlmCallFailed
    from evals.classify_eval import run_classify

    case = {"name": "c", "label": "won", "subject": None,
            "body": "Wir bestellen.", "evidence_any": ["Wir bestellen"]}
    answers = [LlmCallFailed("HTTPStatusError: 429 Too Many Requests"),
               LlmCallFailed("HTTPStatusError: 429 Too Many Requests"),
               Classified(ReplyClassification(
                   label="won", confidence=0.9,
                   evidence_quote="Wir bestellen"), None, "k")]

    def fake(*a, **k):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(classify_mod, "classify_reply", fake)
    waited = []
    per_case, scores = run_classify(_Session(), [case], "m", 1, None,
                                    sleep=waited.append)
    assert len(waited) == 2
    assert per_case["c"]["correct"] and scores["failed"] == 0


def test_live_runner_scores_a_real_failure_after_one_retry(monkeypatch):
    import app.classify as classify_mod
    from evals.classify_eval import run_classify

    calls = []

    def fake(*a, **k):
        calls.append(1)
        raise ClassifyInvalid("evidence not verbatim")

    monkeypatch.setattr(classify_mod, "classify_reply", fake)
    case = {"name": "c", "label": "won", "subject": None,
            "body": "x", "evidence_any": ["x"]}
    per_case, scores = run_classify(_Session(), [case], "m", 1, None,
                                    sleep=lambda s: None)
    assert len(calls) == 2 and scores["failed"] == 1


def test_classify_refuses_a_predictions_file():
    import evals.run as run_mod

    with pytest.raises(SystemExit) as exc:
        run_mod.main(["classify", "--model", "m", "--prompt-version", "1",
                      "--replay", "preds.json"])
    assert "golden" in str(exc.value)


def test_classify_scores_entry_records_errors(tmp_path, monkeypatch):
    import json

    import evals.run as run_mod

    monkeypatch.setattr(run_mod, "SCORES_PATH", tmp_path / "scores.json")
    run_mod.update_scores_json(
        "classify", "m", 1, "run-1",
        {"classify_accuracy": 0.9, "correct": 27, "cases": 30,
         "traps_correct": "11/12", "failed": 1, "confident_wrong": 2},
        mode="live")
    entry = json.loads((tmp_path / "scores.json").read_text())[
        "classify/m/v1"]
    assert entry["overall"] == 0.9 and entry["mode"] == "live"
    assert entry["failed"] == 1 and entry["confident_wrong"] == 2


@pytest.mark.parametrize("quote", [
    "  ",            # folds to '', which is in every string
    "\t\n",
    "PO",            # inside 'Positionen'
    "un",            # inside 'und'
    "wir",           # a whole word, but evidence of nothing
    "ositionen intern",   # starts inside a word
])
def test_empty_or_fragment_evidence_is_a_failed_call(quote):
    import json
    text = reply_input_text("AW: Angebot 4711",
                            "Wir prüfen die Positionen intern und melden "
                            "uns.")
    with pytest.raises(ClassifyInvalid):
        parse_output(json.dumps({"label": "won", "confidence": 0.95,
                                 "evidence_quote": quote}), text)


def test_whole_word_evidence_still_passes_with_punctuation_around():
    text = reply_input_text("AW: Absage", "Passt! Wir bestellen wie "
                            "angeboten, bitte liefern.", ["PO_4711.pdf"])
    for quote in ("Absage", "Passt!", "angeboten, bitte", "PO_4711.pdf",
                  "wir bestellen wie angeboten,"):
        assert parse_output('{"label": "won", "confidence": 0.9, '
                            f'"evidence_quote": "{quote}"}}', text)


def test_every_golden_evidence_phrase_passes_the_gate():
    """A label phrase the gate would reject could never be quoted."""
    from app.classify import evidence_problem
    for case in load_cases():
        for phrase in case["evidence_any"]:
            assert evidence_problem(phrase, case_input(case)) is None, \
                (case["name"], phrase)


def _case(name):
    return next(c for c in load_cases() if c["name"] == name)


@pytest.mark.parametrize("name", ["won_mixed_with_question",
                                  "lost_plus_new_request",
                                  "question_conditional_order",
                                  "other_vorerst_nicht"])
def test_quoting_the_whole_reply_is_not_the_right_sentence(name):
    """Containment alone credited a quote of the entire reply — on the
    trap cases the order sentence AND the competing question — so the
    28/28 evidence score could not tell naming the decisive sentence from
    dumping the mail."""
    case = _case(name)
    for dump in (case["body"], case_input(case)):
        graded = grade_classify_case(
            {"label": case["label"], "confidence": 0.95,
             "evidence_quote": dump}, case)
        assert graded["label_ok"] and not graded["evidence_ok"], name


def test_the_decisive_sentence_or_part_of_it_is_the_right_sentence():
    case = _case("won_mixed_with_question")
    for quote in ("wir bestellen wie angeboten",
                  "wir bestellen wie angeboten.",
                  "Wir bestellen   wie angeboten."):
        assert grade_classify_case({"label": "won", "confidence": 0.95,
                                    "evidence_quote": quote},
                                   case)["correct"], quote
    # the sentence plus the delivery question is the dump in miniature
    assert not grade_classify_case(
        {"label": "won", "confidence": 0.95,
         "evidence_quote": "wir bestellen wie angeboten. Kurze Frage noch:"},
        case)["evidence_ok"]
    # adjacent sentences that both carry a gold phrase form one window
    partial = _case("won_austrian_passt_so")
    assert grade_classify_case(
        {"label": "won", "confidence": 0.95,
         "evidence_quote": "passt so, machen wir. Bitte um "
                           "Auftragsbestätigung"}, partial)["correct"]
