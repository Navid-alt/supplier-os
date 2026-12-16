"""Review actions — every human edit in one place, each writing its
correction row IN THE SAME TRANSACTION as the edit itself (D4: corrections
are a side effect of fixing, never a chore). The actor is always the
logged-in reviewer's email."""

import logging
import re
import unicodedata
import uuid
from contextlib import suppress
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from sqlalchemy import select

from app.clarifications import (
    counted_rounds,
    next_round_no,
    supersede_unsent,
)
from app.config import settings
from app.customer_language import (
    REPLY_PREFIX,
    all_closings,
    customer_language,
)
from app.gap_check import (
    SPECIAL_FIELD_LABELS,
    GapReport,
    load_matrix,
)
from app.gap_check import generic_labels as _labels
from app.mailer import send_quote_email
from app.matching import match_position
from app.models import (
    LOSS_REASONS,
    CatalogProduct,
    Clarification,
    Correction,
    InboundMessage,
    Inquiry,
    MatchCandidate,
    Position,
    Quote,
    QuoteLine,
    ReviewerNote,
)
from app.normalization import (
    AMBIGUOUS,
    OK,
    PAIR_FIELDS,
    normalize,
)
from app.pricing import to_cent
from app.quoting import (
    build_quote,
    current_quote,
    inherited_overrides,
    quote_email_body,
)
from app.review_queries import (  # noqa: F401 — re-exported for callers
    APPROVAL_GIVEN,
    FIELD_ORDER,
    PARKED_LABELS,
    ReviewError,
    _position_value,
    approval_ahead,
    askable_fields,
    current_gaps,
    display_value,
    event_note,
    identified_lines,
    inquiry_messages,
    inquiry_notes,
    logged_display,
    parked_reason,
    review_bundle,
    revision_notes,
    uncertain_below,
)
from app.state_machine import (
    WORKER_ACTOR_PREFIX,
    IllegalTransition,
    S,
    transition,
)
from app.time_utils import VIENNA
from app.workers.matching import _load_products, pinned_batch, position_input

logger = logging.getLogger(__name__)


NOTE_MAX_CHARS = 1000


def add_reviewer_note(session, inquiry_id, kind, actor, text
                      ) -> str | None:
    """A reviewer's free text -> a reviewer_note row; returns its id for
    the event detail (None = no text). NEVER the text itself in an
    event: inquiry_event is append-only and outlives the DSGVO scrub,
    the note row is blanked by it (app.redaction)."""
    text = str(text).strip()[:NOTE_MAX_CHARS] if text else None
    if not text:
        return None
    note = ReviewerNote(id=uuid.uuid4(), inquiry_id=inquiry_id, kind=kind,
                        actor=actor, text=text)
    session.add(note)
    return str(note.id)


def record_correction(session, inquiry_id, entity, record_id, field,
                      old, new, actor, stage):
    old_value = None if old is None else str(old)
    new_value = None if new is None else str(new)
    session.add(Correction(
        inquiry_id=inquiry_id, entity=entity, record_id=record_id,
        field=field, old_value=old_value, new_value=new_value,
        actor=actor, stage=stage, confirmed=old_value == new_value))


# THE batch this inquiry was matched against — one definition, shared
# with the matching worker's re-match after a reviewer round
_pinned_batch = pinned_batch


def _rematch_position(session, inquiry, position):
    """Replace this position's candidates from the pinned batch (candidate
    rows are working data, unlike the append-only audit tables)."""
    batch = _pinned_batch(session, inquiry)
    if batch is None:
        raise ReviewError(409, "Kein Katalog-Import verfügbar — Zuordnung "
                               "nicht neu berechenbar")
    products = _load_products(session, batch.id)
    for old in session.execute(select(MatchCandidate).where(
            MatchCandidate.position_id == position.id)).scalars():
        session.delete(old)
    result = match_position(position_input(position), products)
    for rank, cand in enumerate(result.candidates, start=1):
        session.add(MatchCandidate(
            position_id=position.id, product_id=cand.product_id, rank=rank,
            score=cand.score, layer=cand.layer, reasoning=cand.reasoning,
            chosen=cand.chosen))


def edit_spec(session, position_id, field, raw_value, actor):
    position = session.get(Position, uuid.UUID(str(position_id)))
    if position is None:
        raise ReviewError(404, "Position nicht gefunden")
    inquiry = session.get(Inquiry, position.inquiry_id)
    if inquiry.status != S.IN_REVIEW.value:
        raise ReviewError(409, "Nur in Prüfung befindliche Vorgänge sind "
                               "bearbeitbar")
    old = position.specs.get(field)
    if raw_value in (None, ""):
        new_value = None                     # field explicitly cleared
    else:
        ref = datetime.now(VIENNA).date()
        norm = normalize(field, raw_value, ref=ref)
        if norm.status == OK:
            new_value = (
                list(norm.value)
                if field in PAIR_FIELDS
                and isinstance(norm.value, (list, tuple))
                else norm.value
            )
        elif norm.status == AMBIGUOUS:
            new_value = sorted(norm.candidates)
        else:
            raise ReviewError(422, f"Wert nicht interpretierbar: {raw_value!r}")
    specs = dict(position.specs)
    if new_value is None:
        specs.pop(field, None)
    else:
        specs[field] = new_value
    position.specs = specs
    confidence = dict(position.confidence or {})
    confidence[field] = 1.0                  # a human said so
    position.confidence = confidence
    # ...so the 'unsicher' flag is resolved: the re-match below may
    # auto-choose on this field again (re-submitting the same value is
    # how a reviewer CONFIRMS an uncertain reading)
    if field in (position.uncertain or {}):
        position.uncertain = {k: v for k, v in position.uncertain.items()
                              if k != field}

    record_correction(session, inquiry.id, "position", position.id, field,
                      old, new_value, actor, "in_review")
    _rematch_position(session, inquiry, position)
    # other lines keep the prices the reviewer set; THIS position's spec
    # just changed, so its own override no longer describes what we offer
    quote, alerts, unpriced = build_quote(
        session, inquiry,
        overrides=inherited_overrides(session, inquiry.id,
                                      reset_position_id=position.id))
    return quote


def choose_match(session, position_id, candidate_id, actor):
    position = session.get(Position, uuid.UUID(str(position_id)))
    candidate = session.get(MatchCandidate, uuid.UUID(str(candidate_id)))
    if position is None or candidate is None \
            or candidate.position_id != position.id:
        raise ReviewError(404, "Kandidat nicht gefunden")
    inquiry = session.get(Inquiry, position.inquiry_id)
    if inquiry.status != S.IN_REVIEW.value:
        raise ReviewError(409, "Nur in Prüfung befindliche Vorgänge sind "
                               "bearbeitbar")
    old_chosen = next(
        (c for c in session.execute(select(MatchCandidate).where(
            MatchCandidate.position_id == position.id,
            MatchCandidate.chosen)).scalars()), None)
    for c in session.execute(select(MatchCandidate).where(
            MatchCandidate.position_id == position.id)).scalars():
        c.chosen = (c.id == candidate.id)
    old_article = (session.get(CatalogProduct, old_chosen.product_id)
                   .article_no if old_chosen else None)
    new_article = session.get(CatalogProduct, candidate.product_id).article_no
    record_correction(session, inquiry.id, "match", position.id, "article_no",
                      old_article, new_article, actor, "in_review")
    # a different product is now offered on this position -> its old unit
    # price is void; every other line keeps the reviewer's price
    quote, _, _ = build_quote(
        session, inquiry,
        overrides=inherited_overrides(session, inquiry.id,
                                      reset_position_id=position.id))
    return quote


# quote_line.unit_price is Numeric(12, 2): a larger figure cannot be stored
UNIT_PRICE_LIMIT = Decimal("10000000000")


def override_line(session, line_id, field, value, actor):
    line = session.get(QuoteLine, uuid.UUID(str(line_id)))
    if line is None:
        raise ReviewError(404, "Angebotszeile nicht gefunden")
    if field not in ("discount_pct", "unit_price"):
        raise ReviewError(422, "Nur Rabatt oder Einzelpreis sind übersteuerbar")
    # at the column scale (Numeric(.., 2)) BEFORE anything uses it: the
    # line is priced from exactly what is stored, and the correction log
    # compares like with like — the UI sends a stored 12.00 back as 12,
    # and '12.00' vs '12' logged an unchanged OK as a price correction
    try:
        amount = (None if isinstance(value, bool)
                  else to_cent(str(value).strip()))
    except (InvalidOperation, ValueError):
        amount = None
    if amount is None or not amount.is_finite():
        raise ReviewError(422, "Wert muss eine Zahl sein")
    if field == "discount_pct" and not 0 <= amount <= 100:
        raise ReviewError(422, "Rabatt muss zwischen 0 und 100 % liegen")
    if field == "unit_price" and amount <= 0:
        raise ReviewError(422, "Einzelpreis muss mindestens 0,01 sein")
    if field == "unit_price" and amount >= UNIT_PRICE_LIMIT:
        raise ReviewError(422, "Einzelpreis unplausibel groß")
    quote = session.get(Quote, line.quote_id)
    inquiry = session.get(Inquiry, quote.inquiry_id)
    if inquiry.status != S.IN_REVIEW.value:
        raise ReviewError(409, "Nur in Prüfung befindliche Vorgänge sind "
                               "bearbeitbar")
    old = getattr(line, field)
    record_correction(session, inquiry.id, "quote_line", line.id, field,
                      None if old is None else to_cent(old), amount, actor,
                      "in_review")
    carried = inherited_overrides(session, inquiry.id)
    carried.setdefault(str(line.position_id), {})
    # merge, so setting a discount does not wipe an earlier unit price on
    # the same line (and vice versa); JSONB holds numbers, the quantized
    # value survives float round-trip at two places
    carried[str(line.position_id)] = {**carried[str(line.position_id)],
                                      field: float(amount)}
    new_quote, _, _ = build_quote(session, inquiry, overrides=carried)
    return new_quote


def approve_and_send(session, inquiry_id, actor):
    inquiry = session.get(Inquiry, uuid.UUID(str(inquiry_id)))
    if inquiry is None:
        raise ReviewError(404, "Vorgang nicht gefunden")
    quote = current_quote(session, inquiry.id)
    if quote is None:
        raise ReviewError(409, "Kein Angebot vorhanden")
    from app.intake import unmailable_reason
    reason = unmailable_reason(inquiry.sender_email)
    if reason:
        # phone capture / forward without original: no recipient. Refused
        # BEFORE the human gate — the SMTP call would fail mid-transaction
        raise ReviewError(409, f"Angebot nicht per E-Mail versendbar "
                               f"({reason}) — bitte Absender nachtragen")
    transition(session, inquiry, S.APPROVED, actor=actor,
               detail={"quote_version": quote.version})   # the HUMAN gate
    quote.status = "approved"
    subject_base = session.execute(
        select(InboundMessage.subject)
        .where(InboundMessage.inquiry_id == inquiry.id)
        .order_by(InboundMessage.received_at)).scalars().first()
    lang = customer_language(inquiry)
    subject = (f"{REPLY_PREFIX[lang]} {subject_base}" if subject_base
               else QUOTE_SUBJECT[lang])
    body = quote_email_body(session, inquiry, quote)
    # stamped BEFORE the PDF is rendered: the mailed copy used to carry
    # created_at (the day pricing built the draft, possibly days before
    # approval) while re-downloads and follow-ups named sent_at — two
    # different dates on one quote. A failed send rolls this back in the
    # same transaction.
    quote.sent_at = datetime.now(timezone.utc)
    from app.pdf import build_quote_pdf
    pdf = build_quote_pdf(session, inquiry, quote)
    outbound = send_quote_email(
        session, inquiry, subject, body,
        attachment=(f"{QUOTE_FILENAME[lang]}_v{quote.version}.pdf", pdf,
                    "application/pdf"))
    quote.status = "sent"
    transition(session, inquiry, S.SENT, actor="worker:mailer",
               detail={"outbound_message_id": outbound.message_id_header,
                       "quote_version": quote.version})
    # Commit the irreversible send BEFORE scheduling follow-ups so a DB or
    # queue failure downstream can never roll back an already-mailed quote.
    session.commit()

    # Arm the follow-up chain in its OWN session so a rollback or DB error
    # here cannot expire `quote`/`outbound` in the caller's session.
    from app.db import SessionLocal
    from app.followups import schedule_followups
    fu_session = SessionLocal()
    try:
        try:
            fu_quote = fu_session.get(Quote, quote.id)
            if fu_quote is None:
                return quote, outbound
            touches = schedule_followups(fu_session, fu_quote)
            fu_session.commit()
        except Exception as exc:
            with suppress(Exception):
                fu_session.rollback()
            logger.warning(
                "approve_and_send: quote %s sent, but schedule_followups failed: %s",
                quote.id, exc,
            )
            return quote, outbound

        from app.workers.followup import draft_followup_job
        from app.workers.queue import enqueue_at
        for idx, touch in enumerate(touches):
            try:
                enqueue_at("followup", touch.due_at, draft_followup_job,
                           str(touch.id))
            except Exception as exc:
                # The quote mail is already out, so a queue outage must not fail
                # the send — stamp the reason on the un-enqueued tail so the
                # failure is discoverable and re-armable.
                logger.warning(
                    "approve_and_send: quote %s follow-up enqueue failed at "
                    "touch %d: %s",
                    quote.id, touch.touch_no, exc,
                )
                reason = f"nicht eingeplant: {type(exc).__name__}"[:255]
                for pending in touches[idx:]:
                    pending.outcome = reason
                try:
                    fu_session.commit()
                except Exception as stamp_exc:
                    with suppress(Exception):
                        fu_session.rollback()
                    logger.warning(
                        "approve_and_send: quote %s failed to stamp "
                        "unscheduled follow-ups: %s",
                        quote.id, stamp_exc,
                    )
                break
    finally:
        fu_session.close()
    return quote, outbound


LOSS_REASON_LABELS = {
    "preis": "Preis",
    "lieferzeit": "Lieferzeit",
    "spezifikation": "Spezifikation",
    "wettbewerber": "Wettbewerber",
    "keine_antwort": "Keine Antwort",
    "sonstiges": "Sonstiges",
}


def set_outcome(session, inquiry_id, outcome, actor, loss_reason=None,
                note=None):
    """won | lost on a sent quote. 'lost' REQUIRES one of LOSS_REASONS
    (brief M7: the reason is the learning signal — a loss without one
    teaches nothing); stored on the quote and in the outcome event's
    detail. The optional note is a reviewer_note row the event points
    at (free text never enters the append-only event trail)."""
    if outcome not in ("won", "lost"):
        raise ReviewError(422, "Ergebnis muss won oder lost sein")
    if outcome == "lost" and loss_reason not in LOSS_REASONS:
        raise ReviewError(
            422, "Verlustgrund erforderlich: " + ", ".join(LOSS_REASONS))
    if outcome == "won" and loss_reason is not None:
        raise ReviewError(422, "Ein Verlustgrund gehört nur zu 'lost'")
    inquiry = session.get(Inquiry, uuid.UUID(str(inquiry_id)))
    if inquiry is None:
        raise ReviewError(404, "Vorgang nicht gefunden")
    note_id = add_reviewer_note(session, inquiry.id, "outcome", actor,
                                note)
    detail = {key: value for key, value in (("loss_reason", loss_reason),
                                            ("note_id", note_id)) if value}
    quote = current_quote(session, inquiry.id)
    try:
        transition(session, inquiry, S(outcome), actor=actor,
                   detail=detail or None)
    except IllegalTransition as exc:
        raise ReviewError(409, f"Ergebnis nur für versendete Angebote "
                               f"(Status: {inquiry.status})") from exc
    if quote is not None:
        quote.status = outcome
        quote.outcome_at = datetime.now(timezone.utc)
        quote.loss_reason = loss_reason
    from app.followups import cancel_pending, status_reason
    cancel_pending(session, inquiry, reason=status_reason(outcome))
    return inquiry


# ------------------------------------------------- reviewer clarification

MAX_QUESTIONS = 10
MAX_QUESTION_CHARS = 500

# customer-facing texts per language (app.customer_language); the
# German wording is the one the customer always read
QUESTIONS_INTRO = {
    "de": ("Zusätzlich bitten wir um kurze Rückmeldung zu "
           "folgenden Punkten:"),
    "en": "In addition, we kindly ask for brief feedback on the following "
          "points:",
}
QUESTION_ONLY_DRAFT = {
    "de": ("Sehr geehrte Damen und Herren,\n\n"
           "vielen Dank für Ihre Anfrage. Für ein belastbares Angebot "
           "bitten wir Sie noch um kurze Rückmeldung zu folgenden "
           "Punkten:\n\n{questions}"
           "\n\nDanach erhalten Sie umgehend unser Angebot.\n\n"
           "Mit freundlichen Grüßen"),
    "en": ("Dear Sir or Madam,\n\n"
           "Thank you for your inquiry. To prepare a reliable quotation, "
           "we kindly ask for brief feedback on the following "
           "points:\n\n{questions}"
           "\n\nYou will then receive our quotation without delay.\n\n"
           "Kind regards"),
}
QUOTE_SUBJECT = {"de": "Ihr Angebot", "en": "Your quotation"}
QUOTE_FILENAME = {"de": "Angebot", "en": "Quotation"}


def question_only_draft(questions: list[str], lang: str = "de") -> str:
    """A round with free-text questions only needs no model at all —
    the template in the customer's language."""
    return QUESTION_ONLY_DRAFT[lang].format(
        questions="\n".join(f"- {q}" for q in questions))


def append_questions(body: str, questions: list[str],
                     lang: str = "de") -> str:
    """The reviewer's free-text questions go into the mail VERBATIM, as a
    block before the closing — the draft pack was scored on field
    questions only, so free text is never handed to the model to
    paraphrase. The intro is in the customer's language; closings of
    both languages are recognized."""
    if not questions:
        return body
    block = (QUESTIONS_INTRO[lang] + "\n"
             + "\n".join(f"- {q}" for q in questions))
    trimmed = (body or "").rstrip()
    lowered = trimmed.lower()
    for closing in all_closings():
        idx = lowered.rfind(closing)
        if idx != -1 and len(lowered.rstrip(".,!")) - idx == len(closing):
            return (trimmed[:idx].rstrip() + "\n\n" + block + "\n\n"
                    + trimmed[idx:])
    return trimmed + "\n\n" + block


def report_from_entries(entries: list[dict]) -> tuple[GapReport, list[str]]:
    """A stored reviewer round -> the GapReport the drafting path takes,
    plus the free-text questions."""
    missing, verify, unknown, questions = [], [], [], []
    for entry in entries or []:
        kind = entry.get("kind")
        if kind == "question":
            if entry.get("text"):       # None = blanked by the DSGVO scrub
                questions.append(entry["text"])
        elif kind == "missing" and entry["field"] == "product_family":
            unknown.append(entry["line_no"])
        elif kind == "missing":
            missing.append({"line_no": entry["line_no"],
                            "field": entry["field"]})
        elif kind == "verify":
            verify.append({"line_no": entry["line_no"],
                           "field": entry["field"],
                           "value": entry.get("value")})
    return (GapReport(missing=missing, verify=verify,
                      unknown_family=unknown), questions)


def labeled_matrix(matrix: dict, positions) -> dict:
    """The requirement matrix, extended so build_context's label lookup
    finds the reviewer-only fields (and families outside the matrix)."""
    out = {family: dict(fields) for family, fields in matrix.items()}
    generic = _labels(matrix)
    for p in positions:
        fields = out.setdefault(p.product_family, {})
        for name in list(SPECIAL_FIELD_LABELS) + list(p.specs or {}):
            fields.setdefault(name, {"label_de": generic.get(name, name)})
    return out


def _validate_clarification_inputs(
    positions: list[Position], matrix: dict, fields, questions
) -> tuple[list[dict], list[str]]:
    """Validate and normalize reviewer-selected fields and free-text
    questions for `request_clarification`."""
    options = {(o["line_no"], o["field"]): o
               for o in askable_fields(positions, matrix)}
    chosen: list[dict] = []
    for item in fields or []:
        if not isinstance(item, dict):
            raise ReviewError(422, "Feld-Einträge brauchen line_no + field")
        raw_line_no = item.get("line_no")
        if raw_line_no is None:
            raise ReviewError(422, "Feld-Einträge brauchen line_no + field")
        try:
            key = (int(raw_line_no), str(item.get("field")))
        except (TypeError, ValueError) as exc:
            raise ReviewError(
                422, "Feld-Einträge brauchen line_no + field"
            ) from exc
        if key not in options:
            raise ReviewError(
                422, f"Unbekanntes Feld: Position {key[0]} / {key[1]}"
            )
        if options[key] not in chosen:
            chosen.append(options[key])
    texts = [str(q).strip() for q in questions or [] if str(q).strip()]
    if len(texts) > MAX_QUESTIONS:
        raise ReviewError(422, f"Höchstens {MAX_QUESTIONS} Fragen")
    if any(len(t) > MAX_QUESTION_CHARS for t in texts):
        raise ReviewError(
            422,
            f"Eine Frage darf höchstens {MAX_QUESTION_CHARS} Zeichen haben",
        )
    if not chosen and not texts:
        raise ReviewError(
            422, "Bitte mindestens ein Feld oder eine Frage angeben"
        )
    return chosen, texts


def request_clarification(session, inquiry_id, actor, fields=None,
                          questions=None, note=None) -> Clarification:
    """Reviewer-initiated clarification round (in_review ->
    awaiting_clarification, a HUMAN-ONLY edge). One transaction: the
    round's Clarification row (status 'draft', text drafted by the
    worker — or right here when only free-text questions were asked)
    plus the transition. The draft then takes the normal approve/send
    path; the reply re-extracts the whole conversation into a new quote
    version like any other round.

    Round cap: a reviewer round COUNTS against clarification_max_rounds
    (the cap protects the customer from question fatigue, whoever asks);
    at the cap the request is refused with a clear 409."""
    if not isinstance(actor, str) or \
            actor.lower().startswith(WORKER_ACTOR_PREFIX):
        raise ReviewError(403, "Rückfragen stellt nur ein angemeldeter "
                               "Prüfer")
    try:
        inquiry = session.get(Inquiry, uuid.UUID(str(inquiry_id)))
    except ValueError:
        inquiry = None
    if inquiry is None:
        raise ReviewError(404, "Vorgang nicht gefunden")
    if not isinstance(fields or [], list) or \
            not isinstance(questions or [], list):
        raise ReviewError(422, "fields und questions müssen Listen sein")
    # lock first: two reviewers clicking at once serialize here, the
    # round count below is then the database's truth
    session.flush()
    session.refresh(inquiry, with_for_update=True)
    if inquiry.status != S.IN_REVIEW.value:
        raise ReviewError(409, f"Rückfrage nur aus der Prüfung heraus "
                               f"(Status: {inquiry.status})")
    from app.intake import unmailable_reason
    reason = unmailable_reason(inquiry.sender_email)
    if reason:
        raise ReviewError(409, f"Rückfrage nicht per E-Mail versendbar "
                               f"({reason}) — telefonisch klären oder "
                               f"Absender nachtragen")

    positions = session.execute(
        select(Position).where(Position.inquiry_id == inquiry.id)
        .order_by(Position.line_no)).scalars().all()
    chosen, texts = _validate_clarification_inputs(
        positions, load_matrix(session), fields, questions
    )

    # superseded rounds never reached the customer: they do not count
    rounds = counted_rounds(session, inquiry.id)
    cap = settings.clarification_max_rounds
    if rounds >= cap:
        raise ReviewError(
            409, f"Rückfragen-Limit erreicht: {rounds} von {cap} Runden "
                 f"gestellt. Bitte telefonisch klären oder das Angebot "
                 f"mit Vorbehalt freigeben.")

    entries = []
    for option in chosen:
        entry = {"line_no": option["line_no"], "field": option["field"],
                 "origin": "reviewer"}
        if option["value"] is None:
            entry["kind"] = "missing"
        else:
            entry["kind"] = "verify"
            entry["value"] = option["value"]
        entries.append(entry)
    entries += [{"kind": "question", "text": t, "origin": "reviewer"}
                for t in texts]
    # a new wait begins: nothing drafted for an earlier one may go out
    supersede_unsent(session, inquiry.id)
    clarification = Clarification(
        inquiry_id=inquiry.id, round_no=next_round_no(session, inquiry.id),
        missing_fields=entries, status="draft",
        draft_email=(None if chosen else
                     question_only_draft(texts, customer_language(inquiry))))
    session.add(clarification)
    session.flush()
    detail = {"reviewer_request": True,
              "clarification_id": str(clarification.id),
              "clarification_round": clarification.round_no,
              "fields": [{"line_no": o["line_no"],
                          "field": o["field"]} for o in chosen],
              "questions": len(texts)}
    note_id = add_reviewer_note(session, inquiry.id, "clarification",
                                actor, note)
    if note_id:
        detail["note_id"] = note_id
    transition(session, inquiry, S.AWAITING_CLARIFICATION, actor=actor,
               detail=detail)
    return clarification


def reject(session, inquiry_id, actor, reason=None):
    """The reason is reviewer free text: a reviewer_note row the event
    points at, never inline in the event."""
    inquiry = session.get(Inquiry, uuid.UUID(str(inquiry_id)))
    if inquiry is None:
        raise ReviewError(404, "Vorgang nicht gefunden")
    note_id = add_reviewer_note(session, inquiry.id, "reject", actor,
                                reason)
    transition(session, inquiry, S.REJECTED, actor=actor,
               detail={"note_id": note_id} if note_id else None)
    # the wait (if any) ended: an unsent round must not survive into a
    # resurrected inquiry's next wait
    supersede_unsent(session, inquiry.id)
    return inquiry


# -------------------------------------------------------------- follow-ups

def _followup(session, followup_id):
    from app.models import FollowUp
    followup = session.get(
        FollowUp, uuid.UUID(str(followup_id)), with_for_update=True
    )
    if followup is None:
        raise ReviewError(404, "Nachfass-Kontakt nicht gefunden")
    return followup


def acknowledge_followup(session, followup_id, actor):
    """'Erledigt' on an internal item (D3 reminder / D20 escalation).
    Also resolves an internal mail left in 'sending' — the human has
    seen the item, nothing is ever re-sent from 'done'."""
    from app.followups import IllegalFollowUpMove, is_internal, move
    followup = _followup(session, followup_id)
    if not is_internal(followup):
        raise ReviewError(409, "Kunden-Kontakte werden freigegeben oder "
                               "verworfen, nicht quittiert")
    if followup.status == "scheduled" and \
            followup.due_at > datetime.now(timezone.utc):
        raise ReviewError(409, "Noch nicht fällig")
    try:
        move(followup, "done")
    except IllegalFollowUpMove as exc:
        raise ReviewError(409, f"Status {followup.status} — nichts zu "
                               f"quittieren") from exc
    followup.outcome = f"erledigt: {actor}"[:255]
    return followup


def dismiss_followup(session, followup_id, actor):
    """The 'decline' third of the human gate on a drafted customer touch:
    this nudge is not sent (the rest of the chain stays armed)."""
    from app.followups import IllegalFollowUpMove, is_internal, move
    followup = _followup(session, followup_id)
    if is_internal(followup) or followup.status != "drafted":
        raise ReviewError(409, "Nur Kunden-Entwürfe sind verwerfbar")
    try:
        move(followup, "cancelled")
    except IllegalFollowUpMove as exc:
        raise ReviewError(409, f"Status {followup.status} — nicht "
                               f"verwerfbar") from exc
    followup.outcome = f"verworfen: {actor}"[:255]
    return followup


# ------------------------------------------------------------- attachments

# inline ONLY what the file's own bytes prove to be a PDF or a raster
# image: the declared MIME type is the SENDER's claim, and an attacker's
# "text/html" served inline from our origin would run script with the
# reviewer's session. SVG is deliberately absent (it is script-capable).
_MAGIC = ((b"%PDF-", "application/pdf"),
          (b"\x89PNG\r\n\x1a\n", "image/png"),
          (b"\xff\xd8\xff", "image/jpeg"),
          (b"GIF87a", "image/gif"),
          (b"GIF89a", "image/gif"))


def sniff_inline_type(path) -> str | None:
    with open(path, "rb") as handle:
        head = handle.read(16)
    for magic, mime in _MAGIC:
        if head.startswith(magic):
            return mime
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    return None


def safe_filename(name, index: int) -> str:
    """The sender's attachment name, reduced to something no header or
    filesystem can misread: last path segment only, no control or quote
    characters, bounded."""
    base = unicodedata.normalize("NFC", str(name or ""))
    base = base.replace("\\", "/").rsplit("/", 1)[-1]
    base = re.sub(r"[\x00-\x1f\x7f\"'`;<>|:*?%]", "_", base).strip(" .")
    return base[:120] or f"anhang_{index + 1}"


def attachment_file(session, inquiry_id, index: int):
    """-> (path, filename, media_type, inline) for the index-th archived
    attachment of the inquiry (message order, then attachment order)."""
    from app import rawstore
    inquiry = session.get(Inquiry, uuid.UUID(str(inquiry_id)))
    if inquiry is None:
        raise ReviewError(404, "Vorgang nicht gefunden")
    items = [(m, a) for m in inquiry_messages(session, inquiry.id)
             for a in (m.attachments or [])]
    if not 0 <= index < len(items):
        raise ReviewError(404, "Anhang nicht gefunden")
    message, entry = items[index]
    if entry.get("skipped"):
        raise ReviewError(404, "Anhang wurde nicht archiviert (zu groß)")
    path = rawstore.resolve(entry.get("uri"))
    if path is None or not path.is_file():
        if message.redacted_at is not None:
            raise ReviewError(410, "Anhang nach Ablauf der "
                                   "Aufbewahrungsfrist gelöscht")
        raise ReviewError(404, "Archivierte Datei fehlt")
    media_type = sniff_inline_type(path)
    filename = safe_filename(entry.get("name"), index)
    if media_type:
        return path, filename, media_type, True
    return path, filename, "application/octet-stream", False
