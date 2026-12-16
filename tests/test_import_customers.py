"""Customer master import (M1/I4): CSV -> idempotent upsert on the ERP
number; freemail/internal domains refused, ownership conflicts reported
and never moved. DB-backed; auto-skips without a database."""

import uuid

import pytest
from sqlalchemy import select, text

from app.config import settings
from app.intake import match_customer
from app.models import Customer, CustomerContact, CustomerDomain
from scripts.import_customers import import_customers, main, read_rows

try:
    from app.db import SessionLocal, engine
    with engine.connect() as _c:
        _c.execute(text("select 1"))
    DB = True
except Exception:
    DB = False

pytestmark = pytest.mark.skipif(not DB, reason="no database reachable")


@pytest.fixture()
def session(monkeypatch):
    monkeypatch.setattr(settings, "internal_domains", "wir-intern.example")
    s = SessionLocal()
    yield s
    s.rollback()
    s.close()


def sample(tag):
    return (
        "Kundennummer;Name;Domains;Kontakte\r\n"
        f"{tag}-1;Haustechnik Meier;meier-{tag}.example, "
        f"meier-{tag}.at;Hans Meier <H.Meier@meier-{tag}.example>, "
        f"office.meier.{tag}@gmx.at\r\n"
        f"{tag}-2;Bau Süd GmbH;gmx.at wir-intern.example;"
        f"einkauf@wir-intern.example\r\n"
        f";Ohne Nummer;x-{tag}.example;\r\n").encode("cp1252")


def test_import_is_an_idempotent_upsert(session):
    tag = uuid.uuid4().hex[:8]
    rows = read_rows(sample(tag))
    assert [r["erp_customer_no"] for r in rows] == [f"{tag}-1", f"{tag}-2",
                                                    ""]
    report = import_customers(session, rows)
    session.commit()
    assert (report.customers_created, report.domains_added,
            report.contacts_added) == (2, 2, 2)
    warnings = " | ".join(report.warnings)
    assert "gmx.at ist ein Freemail-Anbieter" in warnings
    assert "wir-intern.example ist eine eigene Domain" in warnings
    assert "einkauf@wir-intern.example ist eine eigene Adresse" in warnings
    assert "keine Kundennummer" in warnings

    meier = session.execute(select(Customer).where(
        Customer.erp_customer_no == f"{tag}-1")).scalars().one()
    contact = session.execute(select(CustomerContact).where(
        CustomerContact.email == f"h.meier@meier-{tag}.example")
    ).scalars().one()
    assert contact.customer_id == meier.id and contact.name == "Hans Meier"
    # both paths bind: exact freemail contact, and the second domain
    assert match_customer(session, f"office.meier.{tag}@gmx.at").customer \
        .id == meier.id
    assert match_customer(session, f"x@meier-{tag}.at").customer.id == \
        meier.id

    again = import_customers(session, read_rows(sample(tag)))
    session.commit()
    assert (again.customers_created, again.customers_updated,
            again.domains_added, again.contacts_added,
            again.contacts_updated) == (0, 0, 0, 0, 0)
    assert session.execute(select(CustomerDomain).where(
        CustomerDomain.customer_id == meier.id)).scalars().all().__len__() \
        == 2


def test_conflicts_are_reported_never_moved(session):
    tag = uuid.uuid4().hex[:8]
    import_customers(session, read_rows(sample(tag)))
    session.commit()
    other = (f"Kundennummer;Name;Domains;Kontakte\n"
             f"{tag}-9;Konkurrenz;meier-{tag}.example;"
             f"h.meier@meier-{tag}.example\n"
             f"{tag}-1;Haustechnik Meier KG;;\n").encode()
    report = import_customers(session, read_rows(other))
    session.commit()
    warnings = " | ".join(report.warnings)
    assert f"Domain meier-{tag}.example gehört bereits" in warnings
    assert f"Kontakt h.meier@meier-{tag}.example gehört bereits" in warnings
    meier = session.execute(select(Customer).where(
        Customer.erp_customer_no == f"{tag}-1")).scalars().one()
    assert meier.name == "Haustechnik Meier KG"          # name updated
    assert report.customers_updated == 1
    domain = session.execute(select(CustomerDomain).where(
        CustomerDomain.domain == f"meier-{tag}.example")).scalars().one()
    assert domain.customer_id == meier.id                # not moved


def test_cli_dry_run_changes_nothing(session, tmp_path, capsys):
    tag = uuid.uuid4().hex[:8]
    path = tmp_path / "kunden.csv"
    path.write_bytes(sample(tag))
    assert main([str(path), "--dry-run"]) == 0
    assert "TROCKENLAUF" in capsys.readouterr().out
    assert session.execute(select(Customer).where(
        Customer.erp_customer_no == f"{tag}-1")).scalars().first() is None
    assert main([str(path)]) == 0
    assert session.execute(select(Customer).where(
        Customer.erp_customer_no == f"{tag}-1")).scalars().first() is not None


def test_missing_key_column_is_refused():
    with pytest.raises(SystemExit):
        read_rows(b"Name;Domains\nMeier;meier.example\n")


def test_cells_beyond_the_header_are_reported(session):
    """'a@x.at; b@x.at' inside a ;-separated file splits the contacts
    cell: the second address used to vanish without a word."""
    tag = uuid.uuid4().hex[:8]
    rows = read_rows((f"Kundennummer;Name;Domains;Kontakte\n"
                      f"{tag}-5;Spill;;a@spill-{tag}.example; "
                      f"b@spill-{tag}.example\n").encode())
    report = import_customers(session, rows)
    assert report.contacts_added == 1
    assert any("überzählige Spalte" in w and f"b@spill-{tag}.example" in w
               for w in report.warnings)
