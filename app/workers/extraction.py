"""Extraction stage worker: extracting -> gap_check.

Assembles the inquiry's full text (subject + body + parsed attachment
texts), runs the schema-gated extraction, normalizes the verbatim output
and writes positions — canonical scalars, ambiguity as candidate lists,
unparseable values flagged in the transition detail, never silently
dropped. Confidence maps mirror the specs. The llm_call row is committed
before the payload transaction so observability survives any later
failure; positions + state transition then share ONE transaction.

Also runs duplicate Layer 3: identical normalized position sets from the
same customer within a window raise the same flag-never-suppress
duplicate-suspect evidence as intake's Layers 1+2.

Confidence gating (principle 5): a stated field read below
settings.confidence_threshold is recorded in position.uncertain and the
event detail. It stays in specs — the customer DID state it, so it is
never a gap (asking would be over-asking) — but the matcher refuses to
auto-choose on it and the reviewer sees it flagged."""

import json
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select

from app import rawstore
from app.config import settings
from app.db import session_scope
from app.extraction import ExtractionInvalid, ExtractionResultV4, extract
from app.models import InboundMessage, Inquiry, OutboundMessage, Position
from app.normalization import (
    AMBIGUOUS,
    OK,
    PAIR_FIELDS,
    normalize,
    normalize_quantity,
    parse_address,
)
from app.state_machine import S, transition

L3_WINDOW_DAYS = 14


def _message_part(message: InboundMessage, first: bool) -> str:
    parts = []
    if first and message.subject:
        parts.append(f"Betreff: {message.subject}")
    if not first:
        parts.append("--- Antwort des Kunden ---")
    if message.body_text:
        parts.append(message.body_text)
    for entry in message.attachments or []:
        if not entry.get("parsed_uri"):
            # An attachment whose content we may have LOST is stated,
            # never silent: 'failed' or never-parsed entries could carry
            # the customer's actual answer. Benign 'unsupported' entries
            # (signature logos etc.) stay quiet as they always did — the
            # parsing stage already recorded them in the event detail.
            # Recognized-but-unsupported formats (.doc/.msg/.zip) carry a
            # parse_error and are stated too: they hold customer content.
            if entry.get("parse_status", None) in (None, "failed") \
                    or entry.get("parse_error"):
                parts.append(
                    f"--- Anhang NICHT lesbar: {entry.get('name', '')} "
                    f"({entry.get('parse_status', 'ungelesen')}) ---")
        else:
            parts.append(f"--- Anhang: {entry.get('name', '')} ---")
            # rawstore.resolve, NOT bare Path(): parsed_uri is a RELATIVE
            # ref since the S7e consolidation, and a bare Path resolves it
            # against the process CWD — in the worker container that is
            # /code while the store is /data/raw, so every inquiry with a
            # parsed attachment died here with FileNotFoundError.
            parts.append(rawstore.resolve(entry["parsed_uri"])
                         .read_text(encoding="utf-8"))
    return "\n\n".join(parts)


def _assemble_conversation(session, inquiry: Inquiry) -> str:
    """Full thread in time order: original inquiry, our clarification
    questions, customer replies. Re-extraction always sees everything —
    the reply-merge strategy is wholesale re-reading, not surgical patching
    (ratified 2026-07-21)."""
    inbound = session.execute(
        select(InboundMessage).where(InboundMessage.inquiry_id == inquiry.id)
    ).scalars().all()
    outbound = session.execute(
        select(OutboundMessage).where(OutboundMessage.inquiry_id == inquiry.id)
    ).scalars().all()
    timeline = ([(m.received_at, "in", m) for m in inbound]
                + [(m.sent_at, "out", m) for m in outbound])
    timeline.sort(key=lambda t: (t[0] is None, t[0]))
    parts, seen_first = [], False
    for _, kind, message in timeline:
        if kind == "in":
            parts.append(_message_part(message, first=not seen_first))
            seen_first = True
        else:
            parts.append("--- Unsere Rückfrage ---\n\n"
                         + (message.body_text or ""))
    return "\n\n".join(parts)


def _normalize_position(pos, ref_date):
    """Verbatim extractor output -> canonical specs + flags."""
    specs, confidence, unparsed = {}, {}, []
    for field, verbatim in pos.specs.items():
        norm = normalize(field, verbatim, ref=ref_date)
        if norm.status == OK:
            value = norm.value
            if field in PAIR_FIELDS:
                value = list(value)          # (start, end) -> JSONB array
            specs[field] = value
        elif norm.status == AMBIGUOUS:
            specs[field] = sorted(norm.candidates)
        else:
            unparsed.append({"field": field, "verbatim": verbatim})
            continue
        if field in pos.confidence:
            confidence[field] = pos.confidence[field]

    qty_norm = normalize_quantity(pos.quantity) if pos.quantity else None
    quantity = unit = None
    if qty_norm is not None and qty_norm.status == OK:
        quantity, unit = qty_norm.value
    elif pos.quantity:
        unparsed.append({"field": "quantity", "verbatim": pos.quantity})
    return specs, confidence, quantity, unit, unparsed


def uncertain_fields(specs: dict, confidence: dict, threshold: float) -> dict:
    """Stated fields read below the threshold. A stated field WITHOUT a
    confidence counts too (value None): the contract asks for one per
    spec key, and a reading nobody vouched for is not a certain one."""
    return {field: confidence.get(field) for field in sorted(specs)
            if confidence.get(field) is None
            or confidence[field] < threshold}


def delivery_address(result, threshold: float) -> dict | None:
    """Contract v4 lieferadresse -> the stored inquiry structure: verbatim
    text, the parts parse_address could split, the reading confidence."""
    address = getattr(result, "lieferadresse", None)
    if address is None:
        return None
    parts = parse_address(address.text)
    parts["confidence"] = address.confidence
    parts["unsicher"] = address.confidence < threshold
    return parts


def _position_fingerprint(positions) -> frozenset:
    return frozenset(
        json.dumps([p.product_family, p.specs,
                    str(p.quantity), p.unit], sort_keys=True, default=str)
        for p in positions)


def _layer3_suspects(session, inquiry, fingerprint):
    """Same customer (or same sender), recent, identical normalized
    position set -> duplicate suspect. Evidence only, never suppression.
    'Same sender' = intake's semantics (app.intake.same_sender): company
    domain, but the EXACT address for freemail and internal senders — a
    domain scope compared a gmx.at sender with every gmx.at customer."""
    from app.intake import same_sender
    if not fingerprint:
        return []
    since = datetime.now(timezone.utc) - timedelta(days=L3_WINDOW_DAYS)
    query = (select(Inquiry).where(Inquiry.id != inquiry.id,
                                   Inquiry.created_at >= since))
    if inquiry.customer_id is not None:
        query = query.where(Inquiry.customer_id == inquiry.customer_id)
    else:
        peers = same_sender(Inquiry.sender_email, inquiry.sender_email)
        if peers is None:
            return []
        query = query.where(peers)
    other_ids = list(
        session.execute(query.with_only_columns(Inquiry.id)).scalars().all()
    )
    if not other_ids:
        return []
    positions_by_inquiry: dict = {}
    for pos in session.execute(
        select(Position).where(Position.inquiry_id.in_(other_ids))
    ).scalars():
        positions_by_inquiry.setdefault(pos.inquiry_id, []).append(pos)
    suspects = [
        str(oid)
        for oid in other_ids
        if (others := positions_by_inquiry.get(oid))
        and _position_fingerprint(others) == fingerprint
    ]
    return sorted(suspects)


def _parse_late_attachments(session, inquiry) -> int:
    """Clarification replies re-enter at EXTRACTING directly — there is no
    awaiting_clarification -> parsing edge, so a reply's attachments never
    went through the parsing stage. _message_part only reads entries with
    a parsed_uri, which meant a customer answering "die Mengen stehen im
    angehängten LV" had that attachment silently DROPPED while the
    re-extraction REPLACED all positions from the remaining text. Parse
    them here, in the extraction transaction, using the same helper the
    parsing stage uses (a pure function, not a worker call)."""
    from app.workers.parsing import _parse_and_store
    parsed = 0
    for message in session.execute(
            select(InboundMessage)
            .where(InboundMessage.inquiry_id == inquiry.id)).scalars():
        if message.attachments and any(
                "parse_status" not in e for e in message.attachments):
            message.attachments = _parse_and_store(message)
            parsed += sum(e.get("parse_status") == "parsed"
                          for e in message.attachments)
    return parsed


def _reviewer_values(session, inquiry_id) -> dict:
    """(position_id, field) -> (read, decided), as the correction log
    stores values (str or None). decided = the reviewer's latest value;
    read = what the conversation said when the reviewer decided: the old
    value of the correction that replaced a READING. A reviewer correcting
    their own value again (old == the previous correction's new) replaces
    no reading, so 'read' stays — keeping only the latest (old, new) pair
    turned 65 -> 80 -> 100 into ('80', '100'), and a re-read still saying
    65 was taken as a customer answer overwriting the reviewer's 100."""
    from app.models import Correction
    chains = {}
    for row in session.execute(select(Correction).where(
            Correction.inquiry_id == inquiry_id,
            Correction.entity == "position")
            .order_by(Correction.created_at, Correction.id)).scalars():
        key = (row.record_id, row.field)
        previous = chains.get(key)
        read = (previous[0] if previous is not None
                and row.old_value == previous[1] else row.old_value)
        chains[key] = (read, row.new_value)
    return chains


def _answered_fields(session, inquiry_id) -> set:
    """(line_no, field) pairs the round this re-read answers asked the
    customer about: the newest answered round, when no extraction ran
    since it was answered (a later re-read is not its answer any more)."""
    from app.models import Clarification, InquiryEvent
    answered = session.execute(
        select(Clarification).where(Clarification.inquiry_id == inquiry_id,
                                    Clarification.status == "answered",
                                    Clarification.closed_at.is_not(None))
        .order_by(Clarification.closed_at.desc(),
                  Clarification.round_no.desc())).scalars().first()
    if answered is None:
        return set()
    last_read = session.execute(
        select(InquiryEvent.created_at).where(
            InquiryEvent.inquiry_id == inquiry_id,
            InquiryEvent.actor == "worker:extraction")
        .order_by(InquiryEvent.created_at.desc())).scalars().first()
    if last_read is not None and last_read >= answered.closed_at:
        return set()
    return {(entry.get("line_no"), entry.get("field"))
            for entry in answered.missing_fields or []
            if isinstance(entry, dict)
            and entry.get("kind") in ("missing", "verify")}


def _as_logged(value):
    """A spec value in the correction log's representation."""
    return None if value is None else str(value)


def _merge_reviewer_specs(
    position: Position,
    row: dict,
    reviewed: dict,
    asked: set,
    kept_reviewer: list,
    replaced_reviewer: list,
) -> tuple[dict, dict, dict]:
    """Merge fresh extraction specs with previously recorded human corrections
    on `position`, preserving reviewer decisions unless the customer's new
    answer explicitly disagrees."""
    specs = dict(row["specs"])
    confidence = dict(row["confidence"])
    uncertain = dict(row["uncertain"])
    for (record_id, field), (read, new) in sorted(
            reviewed.items(), key=lambda kv: kv[0][1]):
        if record_id != position.id:
            continue
        fresh = _as_logged(specs.get(field))
        unchanged = (fresh == read
                     and (position.line_no, field) not in asked)
        if fresh is None or fresh == new or unchanged:
            current = (position.specs or {}).get(field)
            if current is None:
                specs.pop(field, None)
                confidence.pop(field, None)
            else:
                specs[field] = current
                confidence[field] = 1.0
            uncertain.pop(field, None)
            if fresh != new:
                kept_reviewer.append({"line_no": position.line_no,
                                      "field": field})
        else:
            uncertain[field] = confidence.get(field)
            replaced_reviewer.append({
                "line_no": position.line_no, "field": field,
                "reviewer": new, "reading": fresh})
    return specs, confidence, uncertain


def _normalize_readings(
    positions, ref_date, threshold: float
) -> tuple[list[dict], list[dict], dict[str, int]]:
    """Normalize extracted positions into DB-ready rows, unparsed entries,
    and family votes."""
    readings: list[dict] = []
    all_unparsed: list[dict] = []
    family_votes: dict[str, int] = {}
    for pos in positions:
        specs, confidence, quantity, unit, unparsed = (
            _normalize_position(pos, ref_date)
        )
        uncertain = uncertain_fields(specs, confidence, threshold)
        readings.append({"line_no": pos.line_no, "row": dict(
            line_no=pos.line_no, quantity=quantity, unit=unit,
            free_text=pos.source_text,
            product_family=pos.product_family,
            specs=specs, confidence=confidence, uncertain=uncertain)})
        all_unparsed.extend({"line_no": pos.line_no, **u} for u in unparsed)
        if pos.product_family:
            family_votes[pos.product_family] = (
                family_votes.get(pos.product_family, 0) + 1
            )
    return readings, all_unparsed, family_votes


def _revise_positions(session, inquiry, readings) -> dict:
    """The reply to a round asked FROM REVIEW (a quote exists): the whole
    conversation is re-read like any round, but quote lines of earlier
    versions reference the position rows, so they are updated IN PLACE by
    line_no instead of replaced (quotes stay INSERT-only: pricing writes
    the next version). What a human already decided is not silently
    undone:
      - a spec the reviewer corrected keeps the reviewer's value while
        the conversation still reads what the reviewer corrected; when
        the customer's answer now states something else, the answer is
        taken and FLAGGED uncertain (two sources disagree — a human
        confirms, the matcher never auto-chooses on it). When the round
        being answered ASKED about that field, a reading differing from
        the reviewer's value is the customer's answer even if it repeats
        the original reading ('Nein, DN65 ist richtig'): taken and
        flagged, never silently resolved in the reviewer's favour;
      - a position whose matcher input (family, specs, the NAMES of the
        uncertain fields) is unchanged keeps its candidates (a
        reviewer's product choice included); a changed one loses them
        and is matched again (candidates are working data). A reasoning
        model at temperature 1 re-reports a low confidence differently
        on every read (0.60, then 0.55); the matcher reads only which
        fields are uncertain, so the number alone never re-opens a
        choice;
      - a line the new reading no longer contains is never deleted (old
        quote lines point at it): it stays and is NAMED for the reviewer.
    Returns the event-detail entries."""
    from app.models import MatchCandidate
    numbers = [r["line_no"] for r in readings]
    if len(numbers) != len(set(numbers)):
        # the schema rejects this already; updating BY line_no would
        # otherwise let one reading overwrite another without a trace
        raise ValueError(f"readings repeat a line_no: {sorted(numbers)}")
    existing = {p.line_no: p for p in session.execute(select(Position).where(
        Position.inquiry_id == inquiry.id)).scalars()}
    reviewed = _reviewer_values(session, inquiry.id)
    asked = _answered_fields(session, inquiry.id)
    from app.models import Correction
    chosen_by_human = set(session.execute(select(Correction.record_id).where(
        Correction.inquiry_id == inquiry.id,
        Correction.entity == "match")).scalars())
    revised, added, rematch = [], [], []
    kept_reviewer, replaced_reviewer = [], []
    for r in readings:
        position = existing.get(r["line_no"])
        if position is None:
            session.add(Position(inquiry_id=inquiry.id, **r["row"]))
            added.append(r["line_no"])
            continue
        row = r["row"]
        specs, confidence, uncertain = _merge_reviewer_specs(
            position, row, reviewed, asked, kept_reviewer, replaced_reviewer
        )
        matcher_before = (position.product_family, position.specs,
                          sorted(position.uncertain or {}))
        before = (matcher_before, position.free_text, position.quantity,
                  position.unit, position.confidence)
        position.quantity = row["quantity"]
        position.unit = row["unit"]
        position.free_text = row["free_text"]
        position.product_family = row["product_family"]
        position.specs = specs
        position.confidence = confidence
        position.uncertain = uncertain
        matcher_after = (position.product_family, position.specs,
                         sorted(position.uncertain))
        # the verbatim source line is re-worded by every re-read; it only
        # re-opens the match when no human chose the product (a choice
        # rests on the structured specs, which are compared above)
        reworded = (before[1] != position.free_text
                    and position.id not in chosen_by_human)
        if matcher_after != matcher_before or reworded:
            for candidate in session.execute(select(MatchCandidate).where(
                    MatchCandidate.position_id == position.id)).scalars():
                session.delete(candidate)
            rematch.append(position.line_no)
        if (matcher_after, position.free_text, position.quantity,
                position.unit, position.confidence) != before:
            revised.append(position.line_no)
    detail = {"revision": True, "revised_positions": revised,
              "rematched_positions": rematch}
    if added:
        detail["added_positions"] = added
    vanished = sorted(set(existing) - {r["line_no"] for r in readings})
    if vanished:
        detail["vanished_positions"] = vanished
    if kept_reviewer:
        detail["kept_reviewer_values"] = kept_reviewer
    if replaced_reviewer:
        detail["replaced_reviewer_values"] = replaced_reviewer
    return detail


def extract_inquiry(inquiry_id: str):
    with session_scope() as session:
        inquiry = session.get(Inquiry, uuid.UUID(inquiry_id))
        if inquiry is None:
            return f"extract {inquiry_id}: not found"
        message = session.execute(
            select(InboundMessage)
            .where(InboundMessage.inquiry_id == inquiry.id)
            .order_by(InboundMessage.received_at.desc())
        ).scalars().first()
        late_parsed = _parse_late_attachments(session, inquiry)
        text = _assemble_conversation(session, inquiry)
        received_at = message.received_at if message is not None else None
        ref_date = (received_at or datetime.now(timezone.utc)).date()

        # A quote exists when the round was asked from review (in_review ->
        # awaiting_clarification): quote lines reference the positions, so
        # the wholesale replacement below is only legal BEFORE a quote —
        # afterwards _revise_positions updates them in place.
        from app.quoting import current_quote
        revising = current_quote(session, inquiry.id) is not None

        try:
            result = extract(session, text, inquiry_id=inquiry.id)
        except ExtractionInvalid:
            # the call was paid and logged in THIS session (marked failed
            # by the gate): commit it before the job fails, or the
            # rollback takes the row and every retry pays again unseen
            session.commit()
            raise
        session.commit()  # llm_call + prompt_version survive regardless

        # payload + transition: ONE transaction. Before a quote exists,
        # re-extraction replaces positions wholesale — every round audited.
        threshold = settings.confidence_threshold
        readings, all_unparsed, family_votes = _normalize_readings(
            result.positions, ref_date, threshold
        )
        all_uncertain = []
        revision = None
        if revising:
            revision = _revise_positions(session, inquiry, readings)
        else:
            session.execute(delete(Position).where(
                Position.inquiry_id == inquiry.id))
            for reading in readings:
                session.add(Position(inquiry_id=inquiry.id,
                                     **reading["row"]))
        session.flush()
        for position in session.execute(select(Position).where(
                Position.inquiry_id == inquiry.id)
                .order_by(Position.line_no)).scalars():
            for field, conf in (position.uncertain or {}).items():
                all_uncertain.append({"line_no": position.line_no,
                                      "field": field, "confidence": conf})
        if family_votes and inquiry.product_family is None:
            inquiry.product_family = max(family_votes, key=family_votes.get)
        if result.references_previous and inquiry.references_inquiry_id is None:
            pass  # resolving WHICH previous inquiry is Session 3 work
        # only a v4+ contract reads addresses; an older pack says nothing
        # about them, so it must not erase one either. Re-reading the
        # whole conversation replaces the address like the positions.
        address = None
        if isinstance(result, ExtractionResultV4):
            address = delivery_address(result, threshold)
            inquiry.delivery_address = address

        session.flush()
        own_positions = session.execute(select(Position).where(
            Position.inquiry_id == inquiry.id)).scalars().all()
        l3 = _layer3_suspects(session, inquiry,
                              _position_fingerprint(own_positions))
        detail = {"positions": len(result.positions),
                  "references_previous": result.references_previous}
        if late_parsed:
            detail["late_parsed_attachments"] = late_parsed
        if all_unparsed:
            detail["unparsed_fields"] = all_unparsed
        if all_uncertain:
            detail["uncertain_fields"] = all_uncertain
            detail["confidence_threshold"] = threshold
        if address is not None:
            detail["delivery_address"] = {"parsed": address["parsed"],
                                          "unsicher": address["unsicher"]}
        if l3:
            detail["duplicate_suspects_l3"] = l3
        if revision is not None:
            detail.update(revision)
        transition(session, inquiry, S.GAP_CHECK,
                   actor="worker:extraction", detail=detail)
        session.commit()

    from app.workers.gap_check import run_gap_check
    from app.workers.queue import enqueue
    enqueue("gap_check", run_gap_check, inquiry_id)
    return (f"extracted {inquiry_id}: {len(result.positions)} "
            f"position(s), {len(all_unparsed)} unparsed field(s)")
