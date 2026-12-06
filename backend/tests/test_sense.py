"""Sense checks fire on numbers a person would distrust, and stay quiet on ordinary data (synthetic)."""
import datetime as dt

from finboard.core import db
from finboard.analytics import sense


def seed(tmp_path, monkeypatch, rows):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    con = db.connect()
    for ts, acct, direction, amt, kind, cat, merchant in rows:
        con.execute("INSERT INTO txns(ts,account,account_type,direction,amount,merchant,category,kind,source,source_ref) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (ts, acct, "bank", direction, amt, merchant, cat, kind, "gmail", f"{ts}{amt}{direction}"))
    con.commit()
    return con


def month_ago(n, day=15):
    d = dt.date.today().replace(day=1)
    for _ in range(n):
        d = (d - dt.timedelta(days=1)).replace(day=1)
    return d.replace(day=day).isoformat() + "T10:00:00"


def series(spends, income=150000):
    out, d = [], dt.date.today().replace(day=1)
    months = []
    for _ in spends:
        d = (d - dt.timedelta(days=1)).replace(day=1)
        months.append(d.strftime("%Y-%m"))
    return [{"month": m, "income": income, "spend": s, "invested": 0, "savings_rate": 0} for m, s in zip(reversed(months), spends)]


def test_spending_spike_is_explained_by_its_nameless_payments(tmp_path, monkeypatch):
    rows = [(month_ago(1), "Bank A", "debit", 150000, "spend", "Other", ""), (month_ago(1), "Bank A", "debit", 3000, "spend", "Groceries", "SHOP")]
    con = seed(tmp_path, monkeypatch, rows)
    cf = {"series": series([60000, 55000, 65000, 60000, 58000, 62000, 153000][::-1][::-1]), "accounts": []}
    cf["series"][-1]["month"] = (dt.date.today().replace(day=1) - dt.timedelta(days=1)).strftime("%Y-%m")
    found = {c["id"].split(":")[0]: c for c in sense.run(con, cf, {"investments": 0, "classes": []}, {})}
    spike = found["spend_spike"]
    assert spike["level"] == "alert" and "no payee" in spike["why"]
    assert spike["evidence"][0]["value"] == 150000


def test_a_spike_of_named_merchants_is_context_not_an_alarm(tmp_path, monkeypatch):
    rows = [(month_ago(1), "Bank A", "debit", 90000, "spend", "Travel", "AIRLINE"), (month_ago(1), "Bank A", "debit", 60000, "spend", "Travel", "HOTEL")]
    con = seed(tmp_path, monkeypatch, rows)
    cf = {"series": series([60000, 55000, 65000, 60000, 58000, 62000, 153000]), "accounts": []}
    cf["series"][-1]["month"] = (dt.date.today().replace(day=1) - dt.timedelta(days=1)).strftime("%Y-%m")
    spike = [c for c in sense.run(con, cf, {"investments": 0, "classes": []}, {}) if c["id"].startswith("spend_spike")][0]
    assert spike["level"] == "info" and "real spending" in spike["why"]


def test_ordinary_months_raise_nothing(tmp_path, monkeypatch):
    con = seed(tmp_path, monkeypatch, [(month_ago(1), "Bank A", "debit", 800, "spend", "Groceries", "SHOP")])
    cf = {"series": series([60000, 55000, 65000, 60000, 58000, 62000, 64000]), "accounts": [], "savings_rate_12m": 0.4}
    assert sense.run(con, cf, {"investments": 0, "classes": []}, {}) == []


def test_negative_balance_and_missing_salary(tmp_path, monkeypatch):
    rows = [(month_ago(n), "Bank A", "credit", 100000, "income", "Salary", "") for n in (3, 4, 5, 6)]
    con = seed(tmp_path, monkeypatch, rows)
    cf = {"series": [], "accounts": [{"account": "Bank A", "account_type": "bank", "balance": -137000, "stale": False, "anchor": {"error": 51000}}]}
    ids = {c["id"].split(":")[0] for c in sense.run(con, cf, {"investments": 0, "classes": []}, {})}
    assert {"neg_cash", "drift", "salary_missing"} <= ids


def test_money_sent_to_investing_without_purchases(tmp_path, monkeypatch):
    con = seed(tmp_path, monkeypatch, [(month_ago(0, 1), "Bank A", "debit", 150000, "investment", "Investments", "")])
    cf = {"series": [], "accounts": []}
    ids = [c["id"] for c in sense.run(con, cf, {"investments": 0, "classes": []}, {})]
    assert "invest_gap" in ids


def test_monthly_flows_separate_what_the_headline_leaves_out(tmp_path, monkeypatch):
    con = seed(tmp_path, monkeypatch, [(month_ago(1), "A", "debit", 100000, "transfer", "Own accounts", ""), (month_ago(1), "B", "credit", 100000, "transfer", "Own accounts", ""),
                                       (month_ago(1), "A", "debit", 5000, "spend", "Groceries", "X"), (month_ago(1), "A", "debit", 20000, "investment", "Investments", "")])
    f = sense.monthly_flows(con)[-1]
    assert (f["moved_out"], f["moved_in"], f["spend"], f["invested"]) == (100000, 100000, 5000, 20000)


def test_heavy_upi_to_individuals_names_the_top_recipients(tmp_path, monkeypatch):
    rows = [(month_ago(0, 2), "Bank A", "debit", 40000, "spend", "Wallets & UPI apps", "RAVI SHARMA"),
            (month_ago(0, 3), "Bank A", "debit", 30000, "spend", "Wallets & UPI apps", "RAVI SHARMA"),
            (month_ago(0, 4), "Bank A", "debit", 5000, "spend", "Groceries", "SHOP")]
    con = seed(tmp_path, monkeypatch, rows)
    cf = {"series": [], "accounts": []}
    hl = {"expected_accounts": [{"label": "Bank Z Savings", "txns": 0}]}
    c = [c for c in sense.run(con, cf, {"investments": 0, "classes": []}, hl) if c["id"] == "person_payments"][0]
    assert c["evidence"][0] == {"label": "Ravi Sharma", "value": 70000, "sub": "2 payments"} and "Bank Z Savings" in c["why"]
