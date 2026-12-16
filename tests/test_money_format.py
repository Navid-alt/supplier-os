"""Customer-facing money is German notation: the quote PDF and the quote /
follow-up mails printed '990.00 EUR' (English decimal point, no
thousands separator). The ERP handover file keeps its own configurable
format (tests/test_export.py). Pure, no DB."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.quoting import fmt_money_de, fmt_pct_de, fmt_qty_de


@pytest.mark.parametrize("value,text", [
    (Decimal("990"), "990,00"),
    (Decimal("990.00"), "990,00"),
    (Decimal("8712"), "8.712,00"),
    (Decimal("1234567.891"), "1.234.567,89"),
    (Decimal("0.005"), "0,01"),                 # cent rounding half-up
    (Decimal("-1234.5"), "-1.234,50"),
    (12, "12,00"),
])
def test_money_in_german_notation(value, text):
    assert fmt_money_de(value) == text


@pytest.mark.parametrize("value,text", [
    (Decimal("12.00"), "12"), (Decimal("12.50"), "12,5"),
    (Decimal("7.000"), "7"), (Decimal("2.500"), "2,5"),
])
def test_percent_and_quantity_use_a_decimal_comma(value, text):
    assert fmt_pct_de(value) == text
    assert fmt_qty_de(value) == text


def test_follow_up_mail_names_the_sum_in_german_notation():
    from app.followups import _quote_facts
    sent = datetime(2026, 9, 1, 8, tzinfo=timezone.utc)
    quote = SimpleNamespace(total_net=Decimal("12345.6"), sent_at=sent,
                            created_at=sent, version=2)
    session = SimpleNamespace(get=lambda model, key: quote)
    followup = SimpleNamespace(quote_id="q", due_at=sent + timedelta(days=5))
    facts = _quote_facts(session, followup)
    assert facts["summe"] == "12.345,60"
    assert facts["tage"] == 5
