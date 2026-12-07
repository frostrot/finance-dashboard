"""Sense checks fire on numbers a person would distrust and stay quiet on ordinary data (synthetic rows)."""
import datetime as dt

from finboard.analytics import sense

TODAY = dt.date(2026, 12, 8)
N = [0]


def row(ts, amount, kind="spend", direction="debit", category="Groceries", merchant="SHOP", account="bank:acme:1234"):
    N[0] += 1
    return {"id": N[0], "ts": ts, "amount": amount, "kind": kind, "direction": direction, "category": category,
            "category_key": category, "merchant": merchant, "account_key": account}


def series(spends, income=150000, end="2026-11"):
    y, m = map(int, end.split("-"))
    months = []
    for _ in spends:
        months.append(f"{y:04d}-{m:02d}")
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    return [{"month": k, "income": income, "spend": s, "status": "complete"} for k, s in zip(reversed(months), spends)]


def kinds(out):
    return {c["kind"]: c for c in out}


def test_spike_made_of_nameless_payments_is_a_warning():
    rows = [row("2026-11-10T10:00:00", 150000, category="Other", merchant="Unknown"), row("2026-11-12T10:00:00", 3000)]
    c = kinds(sense.checks(rows, series([60000, 55000, 65000, 60000, 58000, 62000, 153000]), today=TODAY))["spend_spike"]
    assert c["level"] == "warning" and "no payee" in c["text"] and c["link"] == {"page": "cashflow", "month": "2026-11"}


def test_spike_of_named_merchants_is_context():
    rows = [row("2026-11-10T10:00:00", 90000, category="Travel", merchant="AIRLINE"), row("2026-11-11T10:00:00", 60000, category="Travel", merchant="HOTEL")]
    c = kinds(sense.checks(rows, series([60000, 55000, 65000, 60000, 58000, 62000, 153000]), today=TODAY))["spend_spike"]
    assert c["level"] == "info" and "named merchants" in c["text"]


def test_ordinary_data_raises_nothing():
    rows = [row("2026-11-10T10:00:00", 800)]
    assert sense.checks(rows, series([60000, 55000, 65000, 60000, 58000, 62000, 64000]), today=TODAY) == []


def test_nameless_debits_credits_and_people():
    rows = [row("2026-11-20T10:00:00", 40000, category="Other", merchant="Unknown"),
            row("2026-11-21T10:00:00", 80000, kind="income", direction="credit", category="Other income", merchant="Unknown"),
            row("2026-11-22T10:00:00", 40000, category="Paid to people", merchant="JANE DOE"),
            row("2026-11-23T10:00:00", 30000, category="Paid to people", merchant="JANE DOE"),
            row("2026-11-24T10:00:00", 5000)]
    k = kinds(sense.checks(rows, [], today=TODAY))
    assert {"nameless_outflows", "nameless_credits", "person_payments"} <= set(k)
    assert k["nameless_credits"]["link"]["page"] == "activity"


def test_negative_bank_balance_and_odd_savings_rate():
    accts = [{"account": "Acme Bank xx1234", "account_key": "bank:acme:1234", "account_type": "bank", "balance": -137000, "stale": False}]
    k = kinds(sense.checks([], series([10000] * 8, income=200000), accts, today=TODAY))
    assert k["negative_balance"]["level"] == "serious"
    assert "savings_rate_odd" in k                                     # 95% saved: not believable


def test_duplicates_within_an_hour():
    rows = [row("2026-11-20T10:00:00", 6000), row("2026-11-20T10:40:00", 6000), row("2026-11-20T15:00:00", 6000)]
    assert kinds(sense.checks(rows, [], today=TODAY))["duplicates"]["text"].startswith("1 payment")
