"""Einkaufspreis overlay (P6): INSERT-only rows keyed by article_no,
newest evidence wins against a batch's cost_price snapshot, and — the
point of it all — the margin floor FIRES on an imported catalog that
shipped without purchase prices (the real ARI batch: 0/1827). DB-backed
where it touches the database; auto-skips without one."""

import json
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select, text

from scripts.import_catalog import load_mapping
from scripts.import_cost_prices import parse_valid_from, read_costs

try:
    from app.db import SessionLocal, engine
    with engine.connect() as _c:
        _c.execute(text("select 1"))
    DB = True
except Exception:
    DB = False

MAPPING = {"columns": {"article_no": "Artikelnummer", "name": "Artikelnummer",
                       "cost_price": "EK-Preis", "price_unit": "PE"}}


def write_ek(tmp_path, lines, name="ek.csv"):
    path = tmp_path / name
    path.write_text("Artikelnummer;EK-Preis;PE\r\n" + "\r\n".join(lines)
                    + "\r\n", encoding="utf-8")
    return path


def test_read_costs_never_guesses(tmp_path):
    path = write_ek(tmp_path, [
        "A-1;1.050,00;1",
        "A-2;550,00;100",         # per 100 -> 5.50 per piece
        "A-3;0,00;1",             # zero EK is not a price
        "A-4;teuer;1",
        "A-5;10,00;7",            # unknown price unit
        "A-6;10,00;1", "A-6;11,00;1",     # conflicting
        "A-7;10,00;1", "A-7;10,00;1",     # harmless repeat
        ";10,00;1",
    ])
    costs, report = read_costs(path, MAPPING)
    assert costs == {"A-1": Decimal("1050.00"), "A-2": Decimal("5.50"),
                     "A-7": Decimal("10.00")}
    assert report["bad_cost"] == 2
    assert report["unknown_price_unit"] == 1
    assert report["conflicting"] == ["A-6"]
    assert report["incomplete"] == 1


def test_valid_from_is_a_vienna_calendar_day():
    moment = parse_valid_from("2026-10-01")
    assert moment.utcoffset() == timedelta(hours=2)          # CEST
    assert moment.astimezone(timezone.utc) == datetime(
        2026, 9, 30, 22, 0, tzinfo=timezone.utc)


# ------------------------------------------------------------ DB-backed

def _fresh_catalog(session, tag, cost=None):
    """An INACTIVE batch with one priced Klappe — never the pinned one."""
    from app.models import CatalogImportBatch, CatalogProduct
    batch = CatalogImportBatch(source_filename=f"test-ek-{tag}",
                               active=False)
    session.add(batch)
    session.flush()
    product = CatalogProduct(
        import_batch_id=batch.id, article_no=f"EK-{tag}",
        name="Absperrklappe DN100 PN16 GGG40",
        product_family="absperrklappe",
        attributes={"dn": 100, "pn": 16, "werkstoff": "GGG40"},
        list_price=Decimal("100.00"), cost_price=cost)
    session.add(product)
    session.commit()
    return batch, product


@pytest.mark.skipif(not DB, reason="no database reachable")
def test_import_run_is_insert_only_and_skips_unchanged(tmp_path):
    from app.models import CatalogCostPrice
    from scripts.import_cost_prices import run
    tag = uuid.uuid4().hex[:8]
    first = run(write_ek(tmp_path, [f"EK-{tag};80,00;1"]), MAPPING)
    assert first["new"] == 1 and first["unknown"] == 1
    again = run(write_ek(tmp_path, [f"EK-{tag};80,00;1"]), MAPPING)
    assert again["unchanged"] == 1 and again["new"] == again["changed"] == 0
    changed = run(write_ek(tmp_path, [f"EK-{tag};82,50;1"], name="ek2.csv"),
                  MAPPING)
    assert changed["changed"] == 1
    session = SessionLocal()
    try:
        rows = session.execute(select(CatalogCostPrice).where(
            CatalogCostPrice.article_no == f"EK-{tag}")
            .order_by(CatalogCostPrice.created_at)).scalars().all()
        # history kept: two rows, the first untouched
        assert [r.cost_price for r in rows] == [Decimal("80.00"),
                                                 Decimal("82.50")]
        assert rows[1].source_filename == "ek2.csv"
        assert rows[0].import_run != rows[1].import_run
    finally:
        session.close()


@pytest.mark.skipif(not DB, reason="no database reachable")
def test_dry_run_inserts_nothing(tmp_path):
    from app.models import CatalogCostPrice
    from scripts.import_cost_prices import run
    tag = uuid.uuid4().hex[:8]
    summary = run(write_ek(tmp_path, [f"DRY-{tag};5,00;1"]), MAPPING,
                  dry_run=True)
    assert summary["new"] == 1
    session = SessionLocal()
    try:
        assert session.execute(select(CatalogCostPrice).where(
            CatalogCostPrice.article_no == f"DRY-{tag}")).first() is None
    finally:
        session.close()


@pytest.mark.skipif(not DB, reason="no database reachable")
def test_resolve_cost_newest_evidence_wins():
    from app.models import CatalogCostPrice
    from app.quoting import resolve_cost
    session = SessionLocal()
    tag = uuid.uuid4().hex[:8]
    try:
        batch, product = _fresh_catalog(session, tag, cost=Decimal("50.00"))
        # no overlay: the snapshot
        assert resolve_cost(session, product).price == Decimal("50.00")
        # an EK list AFTER the import wins and names itself
        session.add(CatalogCostPrice(
            article_no=product.article_no, cost_price=Decimal("70.00"),
            valid_from=batch.created_at + timedelta(minutes=1),
            source_filename="ek_herbst.csv"))
        session.commit()
        cost = resolve_cost(session, product,
                            at=batch.created_at + timedelta(hours=1))
        assert cost.price == Decimal("70.00")
        assert cost.source.startswith("EK-Liste ek_herbst.csv ab ")
        # an OLDER EK list does not shadow a fresher catalog snapshot
        tag2 = uuid.uuid4().hex[:8]
        session.add(CatalogCostPrice(
            article_no=f"EK-{tag2}", cost_price=Decimal("10.00"),
            valid_from=datetime.now(timezone.utc) - timedelta(days=30),
            source_filename="alt.csv"))
        session.commit()
        _, fresh = _fresh_catalog(session, tag2, cost=Decimal("40.00"))
        assert resolve_cost(session, fresh).price == Decimal("40.00")
        # a FUTURE-dated EK list is not in force yet
        at = batch.created_at + timedelta(hours=1)
        session.add(CatalogCostPrice(
            article_no=product.article_no, cost_price=Decimal("99.00"),
            valid_from=at + timedelta(days=10),
            source_filename="future.csv"))
        session.commit()
        assert resolve_cost(session, product, at=at).price == Decimal("70.00")
        assert resolve_cost(session, product, at=at + timedelta(days=11)
                            ).price == Decimal("99.00")
    finally:
        session.close()


@pytest.mark.skipif(not DB, reason="no database reachable")
def test_margin_floor_fires_on_an_imported_catalog(tmp_path):
    """End to end: a catalog imported WITHOUT purchase prices never
    triggered the margin floor. After an EK list lands in the overlay,
    the quote line built against that catalog carries the alert, naming
    the EK source — and the price is untouched (guard, never re-price)."""
    from app.models import MatchCandidate, Position, QuoteLine
    from app.quoting import build_quote
    from app.state_machine import S, create_inquiry, transition
    from scripts.import_catalog import run as import_catalog
    from scripts.import_cost_prices import run as import_costs

    tag = uuid.uuid4().hex[:6].upper()
    mapping_path = tmp_path / "mapping.json"
    mapping_path.write_text(json.dumps({"columns": {
        "article_no": "Artikelnummer", "name": "Bezeichnung",
        "list_price": "Listenpreis"}}), encoding="utf-8")
    catalog = tmp_path / f"katalog_{tag}.csv"
    catalog.write_text("Artikelnummer;Bezeichnung;Listenpreis\r\n"
                       f"IMP-{tag};Absperrklappe DN100 PN16 GGG40;"
                       "200,00\r\n", encoding="utf-8")
    batch_id = import_catalog(catalog, mapping_path)
    import_costs(write_ek(tmp_path, [f"IMP-{tag};190,00;1"]),
                 load_mapping(mapping_path) | {"columns": MAPPING["columns"]})

    session = SessionLocal()
    try:
        from app.models import CatalogProduct
        product = session.execute(select(CatalogProduct).where(
            CatalogProduct.import_batch_id == batch_id)).scalars().one()
        assert product.cost_price is None             # the catalog had none
        inquiry = create_inquiry(session, actor="worker:test",
                                 sender_email=f"ek@{tag.lower()}.example")
        for to in (S.PARSING, S.EXTRACTING, S.GAP_CHECK, S.MATCHING,
                   S.PRICING):
            transition(session, inquiry, to, actor="worker:test")
        position = Position(inquiry_id=inquiry.id, line_no=1, quantity=2,
                            unit="Stk", product_family="absperrklappe",
                            specs={}, confidence={})
        session.add(position)
        session.flush()
        session.add(MatchCandidate(position_id=position.id,
                                   product_id=product.id, rank=1, score=1.0,
                                   layer="attribute", reasoning="test",
                                   chosen=True))
        session.flush()
        quote, alerts, unpriced = build_quote(session, inquiry)
        (line,) = session.execute(select(QuoteLine).where(
            QuoteLine.quote_id == quote.id)).scalars().all()
        (alert,) = [a for a in line.applied_rules["alerts"]
                    if a["kind"] == "margin_floor"]
        assert alert["cost"] == 190.0
        assert alert["cost_source"].startswith("EK-Liste ek.csv ab ")
        assert line.line_total == Decimal("400.00")   # never re-priced
        assert unpriced == []
    finally:
        session.rollback()
        session.close()


@pytest.mark.skipif(not DB, reason="no database reachable")
def test_tender_pricing_consults_the_overlay_too():
    """The X84 bid path prices through the same engine: an EK from the
    overlay must guard a bid exactly like a quote."""
    from types import SimpleNamespace

    from app.models import CatalogCostPrice
    from app.tenders.x84 import price_positions
    session = SessionLocal()
    try:
        _, product = _fresh_catalog(session, uuid.uuid4().hex[:8])
        session.add(CatalogCostPrice(
            article_no=product.article_no, cost_price=Decimal("95.00"),
            valid_from=datetime.now(timezone.utc) - timedelta(minutes=1),
            source_filename="ek.csv"))
        session.commit()
        position = SimpleNamespace(
            rn="01.0010", quantity=Decimal(2),
            match=[{"chosen": True, "product_id": str(product.id),
                    "article_no": product.article_no}])
        (priced,) = price_positions(session, [position])
        (alert,) = [a for a in priced.alerts if a["kind"] == "margin_floor"]
        assert alert["cost"] == 95.0 and alert["cost_source"].startswith(
            "EK-Liste ek.csv")
    finally:
        session.rollback()
        session.close()


def _active_catalog(session, tag, cost, created_at):
    """An ACTIVE batch dated in the past (never the newest active one, so
    matching elsewhere is untouched); the caller deletes it."""
    from app.models import CatalogImportBatch, CatalogProduct
    batch = CatalogImportBatch(source_filename=f"test-ek-active-{tag}",
                               active=True, created_at=created_at)
    session.add(batch)
    session.flush()
    product = CatalogProduct(
        import_batch_id=batch.id, article_no=f"EKA-{tag}",
        name="Absperrklappe DN100 PN16 GGG40",
        product_family="absperrklappe",
        attributes={"dn": 100, "pn": 16, "werkstoff": "GGG40"},
        list_price=Decimal("12.00"), cost_price=cost)
    session.add(product)
    session.commit()
    return batch, product


def _drop_catalog(session, batch_id):
    session.rollback()
    session.execute(text("DELETE FROM catalog_product "
                         "WHERE import_batch_id=:b"), {"b": str(batch_id)})
    session.execute(text("DELETE FROM catalog_import_batch WHERE id=:b"),
                    {"b": str(batch_id)})
    session.commit()


@pytest.mark.skipif(not DB, reason="no database reachable")
def test_import_compares_against_the_cost_in_force_not_the_newest_row(
        tmp_path, capsys):
    """An older EK-list row (10.00, January) is shadowed by a newer catalog
    snapshot (11.00, batch imported 1 September). A September EK list
    saying 10.00 equals the older ROW but not the cost in force: it was
    reported 'unverändert' and dropped, and pricing kept judging against
    the stale 11.00. It is inserted now and reported as replacing the
    catalog EK; the same list again is then truly unchanged."""
    from app.models import CatalogCostPrice
    from app.quoting import resolve_cost
    from scripts.import_cost_prices import run
    tag = uuid.uuid4().hex[:8]
    session = SessionLocal()
    batch, product = _active_catalog(
        session, tag, Decimal("11.00"),
        datetime(2026, 9, 1, 8, 0, tzinfo=timezone.utc))
    try:
        session.add(CatalogCostPrice(
            article_no=product.article_no, cost_price=Decimal("10.00"),
            valid_from=parse_valid_from("2026-01-05"),
            source_filename="ek_jan.csv"))
        session.commit()
        at = parse_valid_from("2026-09-26") + timedelta(hours=1)
        before = resolve_cost(session, product, at)
        assert (before.price, before.source) == (Decimal("11.00"), "Katalog")

        summary = run(write_ek(tmp_path, [f"EKA-{tag};10,00;1"],
                               name="ek_sept.csv"), MAPPING,
                      valid_from="2026-09-26")
        assert summary["unchanged"] == 0
        assert summary["replaces_catalog"] == 1 and summary["unknown"] == 0
        assert summary["shadowed"] == 0
        assert "1 ersetzt Katalog-EK" in capsys.readouterr().out
        session.expire_all()
        after = resolve_cost(session, product, at)
        assert after.price == Decimal("10.00")
        assert after.source.startswith("EK-Liste ek_sept.csv ab 26.09.2026")

        again = run(write_ek(tmp_path, [f"EKA-{tag};10,00;1"],
                             name="ek_sept2.csv"), MAPPING,
                    valid_from="2026-09-27")
        assert again["unchanged"] == 1
        assert again["new"] == again["changed"] == again[
            "replaces_catalog"] == 0
        rows = session.execute(select(CatalogCostPrice.source_filename)
                               .where(CatalogCostPrice.article_no
                                      == product.article_no)).scalars().all()
        assert sorted(rows) == ["ek_jan.csv", "ek_sept.csv"]
    finally:
        _drop_catalog(session, batch.id)
        session.close()


@pytest.mark.skipif(not DB, reason="no database reachable")
def test_import_equal_to_the_snapshot_still_lands_and_backdating_warns(
        tmp_path, capsys):
    """A list equal to the batch snapshot is inserted (the snapshot dies
    with its batch; skipping it let an older EK-list row resurface under
    the next catalog without EK). A list valid from BEFORE the snapshot's
    import is shadowed by it: inserted, counted and warned about, never
    reported as if it took effect silently."""
    from scripts.import_cost_prices import run
    tag = uuid.uuid4().hex[:8]
    session = SessionLocal()
    batch, product = _active_catalog(
        session, tag, Decimal("11.00"),
        datetime(2026, 9, 1, 8, 0, tzinfo=timezone.utc))
    try:
        equal = run(write_ek(tmp_path, [f"EKA-{tag};11,00;1"]), MAPPING,
                    valid_from="2026-09-26")
        assert equal["replaces_catalog"] == 1 and equal["unchanged"] == 0
        capsys.readouterr()
        tag2 = uuid.uuid4().hex[:8]
        batch2, product2 = _active_catalog(
            session, tag2, Decimal("20.00"),
            datetime(2026, 9, 1, 8, 0, tzinfo=timezone.utc))
        try:
            back = run(write_ek(tmp_path, [f"EKA-{tag2};25,00;1"]),
                       MAPPING, valid_from="2026-08-01")
            assert back["replaces_catalog"] == 1 and back["shadowed"] == 1
            out = capsys.readouterr().out
            assert "WARNUNG: 1 Artikelnummer(n) gelten ab 01.08.2026" in out
            assert f"EKA-{tag2}" in out
        finally:
            _drop_catalog(session, batch2.id)
    finally:
        _drop_catalog(session, batch.id)
        session.close()
