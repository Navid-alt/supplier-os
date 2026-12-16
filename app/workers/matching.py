"""Matching stage worker: matching -> pricing. Runs the layer pipeline
against the PINNED active catalog batch, writes match candidates with
their creation-time reasoning, then hands off to pricing. Unmatched
positions stay honestly empty — flagged in the event detail, decided by
a human in review."""

import uuid

from sqlalchemy import select

from app.db import session_scope
from app.matching import (
    EXCLUDED_LAYER,
    build_article_index,
    load_matching_rules,
    match_position,
)
from app.models import (
    CatalogImportBatch,
    CatalogProduct,
    Inquiry,
    MatchCandidate,
    Position,
)
from app.state_machine import S, transition


def position_input(position) -> dict:
    """The matcher's view of a stored position — ONE builder for the
    worker and the review re-match, so a reviewer's re-match sees the
    same uncertain flags the worker did."""
    return {"line_no": position.line_no,
            "product_family": position.product_family,
            "specs": position.specs, "free_text": position.free_text,
            "uncertain": position.uncertain or {}}


def _load_products(session, batch_id):
    # ordered: candidate rank among equal scores and the priced member of
    # an open set inherit input order — an unordered SELECT made the
    # matcher nondeterministic run-to-run (heap order), against the
    # documented determinism of the layer pipeline.
    rows = session.execute(
        select(CatalogProduct)
        .where(CatalogProduct.import_batch_id == batch_id)
        .order_by(CatalogProduct.article_no, CatalogProduct.id)).scalars().all()
    return [
        {"id": p.id, "article_no": p.article_no, "name": p.name,
         "description": p.description, "product_family": p.product_family,
         "attributes": p.attributes}
        for p in rows
    ]


def pinned_batch(session, inquiry):
    """THE batch this inquiry was matched against (hard rule: matching
    always runs against one pinned catalog_import_batch). The matching
    worker records it in the ->pricing event detail; re-resolving "newest
    active" instead meant an import activated mid-review silently mixed
    two catalog generations in one quote. Falls back to the newest active
    batch only when no matching event exists yet (or the recorded batch
    row is gone), i.e. when there is nothing to pin to."""
    from app.models import InquiryEvent
    event = session.execute(
        select(InquiryEvent).where(
            InquiryEvent.inquiry_id == inquiry.id,
            InquiryEvent.to_state == "pricing")
        .order_by(InquiryEvent.created_at.desc())).scalars().first()
    if event and (event.detail or {}).get("batch"):
        pinned = session.get(CatalogImportBatch,
                             uuid.UUID(event.detail["batch"]))
        if pinned is not None:
            return pinned
    return session.execute(
        select(CatalogImportBatch).where(CatalogImportBatch.active)
        .order_by(CatalogImportBatch.created_at.desc())).scalars().first()


def run_matching(inquiry_id: str):
    """Matches every position that has no candidates. On the first pass
    that is every position; after a round asked from review, extraction
    revised the positions in place and dropped the candidates of exactly
    those whose matcher input changed — the others keep theirs (and the
    reviewer's product choice), and the re-match stays on the batch the
    inquiry was pinned to."""
    with session_scope() as session:
        inquiry = session.get(Inquiry, uuid.UUID(inquiry_id))
        if inquiry is None:
            return f"matching {inquiry_id}: not found"
        batch = pinned_batch(session, inquiry)
        if batch is None:
            # honest failure for the failed registry — the bare
            # AttributeError this used to raise pointed at nothing
            raise RuntimeError(
                "kein aktiver catalog_import_batch — Katalog importieren/"
                "aktivieren, dann den Job erneut anstoßen")
        products = _load_products(session, batch.id)
        rules = load_matching_rules()
        positions = session.execute(
            select(Position).where(Position.inquiry_id == inquiry.id)
            .order_by(Position.line_no)).scalars().all()
        position_ids = [p.id for p in positions]
        existing_ids = (
            set(
                session.execute(
                    select(MatchCandidate.position_id)
                    .where(MatchCandidate.position_id.in_(position_ids))
                    .distinct()
                ).scalars()
            )
            if position_ids else set()
        )
        article_index = build_article_index(products)

        auto = open_choice = unmatched = excluded = 0
        uncertain_open, kept = [], []
        for position in positions:
            if position.id in existing_ids:
                # kept from the previous pass: not a new matcher decision,
                # so it is not counted again (the KPI sums these counts)
                kept.append(position.line_no)
                continue
            result = match_position(
                position_input(position), products, rules, index=article_index
            )
            for rank, cand in enumerate(result.candidates, start=1):
                session.add(MatchCandidate(
                    position_id=position.id, product_id=cand.product_id,
                    rank=rank, score=cand.score, layer=cand.layer,
                    reasoning=cand.reasoning, chosen=cand.chosen))
            proposals = [c for c in result.candidates
                         if c.layer != EXCLUDED_LAYER]
            excluded += len(result.candidates) - len(proposals)
            if result.chosen:
                auto += 1
            elif proposals:
                open_choice += 1
            else:
                unmatched += 1
            if position.uncertain and not result.chosen:
                uncertain_open.append(position.line_no)

        detail = {"batch": str(batch.id), "auto_matched": auto,
                  "open_choice": open_choice, "unmatched": unmatched}
        if kept:
            detail["kept_candidates"] = kept
        if excluded:
            detail["excluded_candidates"] = excluded
        if uncertain_open:
            detail["uncertain_open"] = uncertain_open
        transition(session, inquiry, S.PRICING, actor="worker:matching",
                   detail=detail)
        session.commit()

    from app.workers.pricing import run_pricing
    from app.workers.queue import enqueue
    enqueue("pricing", run_pricing, inquiry_id)
    return (f"matched {inquiry_id}: {auto} auto, {open_choice} open, "
            f"{unmatched} unmatched")
