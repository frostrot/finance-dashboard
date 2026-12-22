"""Rules about what money means: remittances, limits, per-person tax, benchmark, one computing request at a time.
Every wording is synthetic and from made-up or other banks."""
import datetime as dt
import json
import threading

import pytest

from finboard.analytics import benchmark, investments, portfolio, sense
from finboard.analytics import store as reads
from finboard.analytics.accounts import accounts
from finboard.core.parsers import banking, categorize, investing, parse_alert, statement_terms
from finboard.store import documents, inbox, pipeline, store
from test_store import alert, con, notice, seed  # noqa: F401  (con is a fixture)

NOW = dt.datetime(2026, 1, 15, 18, 0)


# ---------------------------------------------------------------- parsers
@pytest.mark.parametrize("clock,hour", [("04:51 PM", 16), ("04:51 AM", 4), ("12:05 AM", 0), ("12:05 PM", 12), ("16:51", 16)])
def test_a_printed_am_or_pm_is_read(clock, hour):
    r = parse_alert("alerts@kotak.com", "", f"Kotak Bank Alert - A/c no. XX1234 is credited by INR 151. Avail Bal is INR 1,312.66 on 14-01-2026 {clock}.", NOW)[0]
    assert dt.datetime.fromisoformat(r["ts"]).hour == hour and r["balance_after"] == 1312.66


def test_credit_limit_comes_from_its_own_column():
    text = "Credit Limit Available Credit Limit Available Cash Limit\nSome other words 2,50,000.00 2,31,000.00 25,000.00\n"
    assert banking.credit_limit_row(text) == 250000
    # the amounts contradict the labels (available above the limit): nothing is guessed
    assert banking.credit_limit_row("Credit Limit Available Credit Limit\n10,000.00 2,31,000.00") is None
    assert statement_terms(text + "Payment Due Date: 05/02/2026", NOW)["credit_limit"] == 250000


def test_limit_notice_states_a_limit_and_no_bill():
    r = banking.limit_change("ACME", "Credit limit on your ACME Bank Credit Card ending XX5678 is revised to INR 3,40,000.", NOW)
    assert (r[0]["last4"], r[0]["credit_limit"], r[0]["amount"]) == ("5678", 340000, None)
    assert banking.limit_change("ACME", "Your available credit limit is INR 3,40,000.", NOW) == []


def test_registrar_confirmation_is_a_trade():
    t = ("We have processed your Purchase for INR 5,000.00 in Example Flexi Cap Fund - Direct Plan - Growth. Accordingly, 50.000 units have been "
         "allotted to your folio at the NAV dated 14/01/2026 of Rs. 100.00")
    r = investing.rta_processed(t, NOW)[0]
    assert (r["type"], r["amount"], r["units"], r["nav"], r["date"], r["plan"]) == ("Buy", 5000, 50, 100, "2026-01-14", "Direct")
    assert investing.rta_processed(t.replace("Purchase", "Redemption").replace(" in Ex", " from Ex"), NOW)[0]["type"] == "Sell"


def test_only_a_possible_movement_waits_for_a_parser():
    ask = store.worth_reviewing
    assert ask("sms", "ACMEBK", "", "Rs 900 debited from A/c XX1234 via NEWPAY ref 000000000001")
    assert not ask("sms", "SHOPCO", "", "Rs 200 balance expires tomorrow, shop now")
    assert not ask("sms", "ACMEBK", "", "Your limit can be increased to Rs 5,00,000. Apply now")


def test_a_rule_can_name_the_payee_as_shown():
    rules = [("spend", "Health", "example clinic")]
    raw = ("debit", "EXCLNC", "UPI/P2M/EXCLNC", rules)
    assert categorize(*raw, label="Example Clinic") == ("spend", "Health") and categorize(*raw)[1] == "Other"


# ---------------------------------------------------------------- ledger
def us_buy(con, date, amount):
    seed(con, [(date, "EXMP", "Buy", 10, amount / 10, "US Stocks")])


def test_split_remittance_that_bought_shares_is_investing_and_another_is_spending(con):
    text = "USD {} @ 88.10 OUTWARD REMITTANCE"
    alert(con, "HDFC Bank xx1234", "debit", 60000, "EXAMPLE BROKER", "2026-03-02T10:00:00", core=text.format("680.00"))
    alert(con, "HDFC Bank xx1234", "debit", 40000, "EXAMPLE BROKER", "2026-03-02T10:05:00", core=text.format("454.00"))
    alert(con, "HDFC Bank xx1234", "debit", 25000, "EXAMPLE SCHOOL", "2026-05-02T10:00:00", core=text.format("283.00"))
    us_buy(con, "2026-03-09", 99000)
    pipeline.resolve(con)
    kinds = {r["amount_p"]: r["kind"] for r in con.execute("SELECT amount_p, kind FROM txn")}
    assert kinds[6000000] == kinds[4000000] == "investment" and kinds[2500000] == "spend"


def test_limit_notice_fills_a_cycle_but_never_starts_one(con):
    def limit(day, value):
        notice(con, "5678", day, "reminder")
        con.execute("UPDATE card_notice SET credit_limit_p=? WHERE id=(SELECT MAX(id) FROM card_notice)", (value * 100,))
    limit("2026-03-01", 200000)
    pipeline.resolve(con)
    assert con.execute("SELECT COUNT(*) FROM card_cycle").fetchone()[0] == 0
    notice(con, "5678", "2026-03-13", "statement", due="2026-04-01", total=5000, stmt="2026-03-12")
    pipeline.resolve(con)
    assert con.execute("SELECT credit_limit_p FROM card_cycle").fetchone()[0] == 20000000


def test_purchase_alerted_on_the_statement_date_but_not_listed_is_owed_on_top(con):
    alert(con, "Axis CC xx2222", "debit", 1000, "GROCER", "2026-05-05T10:00:00")
    alert(con, "Axis CC xx2222", "debit", 700, "LATE SHOP", "2026-05-12T22:00:00")
    documents.save(con, "card_statement", "may.pdf", {"account": "Axis CC xx2222", "total_due": 1000,
                   "terms": {"statement_date": "2026-05-12", "due_date": "2026-05-30"},
                   "rows": [{"date": "2026-05-05", "desc": "GROCER", "amount": 1000, "credit": False, "merchant": "GROCER"}]},
                   "2026-05-05", "2026-05-12", account="Axis CC xx2222")
    pipeline.resolve(con)
    a = next(a for a in accounts(con, today=dt.date(2026, 5, 20)) if a["account_key"] == "card:axis:2222")
    assert (a["billed"], a["unbilled"]) == (1000, 700)


def test_repeats_that_both_happened_are_not_duplicates():
    def r(i, minute, bal, **kw):
        return {"id": i, "ts": f"2026-05-02T10:{minute:02d}:00", "amount": 6000, "kind": "spend", "direction": "debit", "category": "Shopping",
                "category_key": "shopping", "merchant": "SHOP", "account_key": "bank:acme:1234", "balance_after_p": bal, **kw}

    def dup(rows):
        return "duplicates" in {c["kind"] for c in sense.checks(rows, [], today=dt.date(2026, 5, 10))}
    assert dup([r(1, 0, None), r(2, 5, None)])
    assert not dup([r(1, 0, 900000), r(2, 5, 300000)])              # the balance moved twice
    assert not dup([r(1, 0, None, linked_trade_id=1), r(2, 5, None, linked_trade_id=2)])


def test_balance_drift_measures_only_the_last_stretch(con):
    acct = "HDFC Bank xx1234"
    alert(con, acct, "debit", 100, "SHOP", "2026-05-05T10:00:00")
    aid = con.execute("SELECT id FROM account WHERE key='bank:hdfc:1234'").fetchone()[0]
    for ts, bal, kind in (("2024-01-31T23:59:59", 900000, "statement"), ("2026-04-30T23:59:59", 100000, "statement"),
                          ("2026-05-10T10:00:00", 1000, "alert"), ("2026-05-31T23:59:59", 90000, "statement")):
        con.execute("INSERT INTO balance(account_id, ts, balance_p, kind) VALUES(?,?,?,?)", (aid, ts, bal, kind))
    pipeline.resolve(con)
    a = next(a for a in accounts(con, today=dt.date(2026, 6, 2)) if a["account_key"] == "bank:hdfc:1234")
    assert a["balance"] == 900 and a["anchor"]["error"] == 0      # neither 2024 nor an available-balance alert counts


def test_stored_statements_gain_missing_terms_and_keep_known_ones(con, tmp_path, monkeypatch):
    from finboard.sources import inbox as src
    monkeypatch.setattr(src, "DONE", tmp_path)
    monkeypatch.setattr(src, "_passwords", lambda: [])
    (tmp_path / "s.pdf").write_bytes(b"x")
    reads_ = []
    monkeypatch.setattr(inbox, "_pdf_text", lambda f, p: reads_.append(f) or
                        "Payment Due Date: 09/09/2026\nCredit Limit Available Credit Limit\n2,50,000.00 2,31,000.00\n")
    did = documents.save(con, "card_statement", "s.pdf", {"account": "ICICI CC xx5678", "rows": [], "total_due": 500,
                         "terms": {"due_date": "2026-04-01", "statement_date": "2026-03-12"}}, "2026-03-12", "2026-03-12",
                         account="ICICI CC xx5678", meta={"received": "2026-03-13T09:00:00"}, file_name="s.pdf")
    con.commit()
    assert inbox.refresh_card_terms(con) == {"card_terms": 1} and inbox.refresh_card_terms(con) == {} and len(reads_) == 1
    terms = json.loads(con.execute("SELECT payload FROM document WHERE id=?", (did,)).fetchone()[0])["terms"]
    assert terms["credit_limit"] == 250000 and terms["due_date"] == "2026-04-01"
    pipeline.resolve(con)
    assert con.execute("SELECT credit_limit_p FROM card_cycle").fetchone()[0] == 25000000


# ---------------------------------------------------------------- tax and benchmark
def pos(who, cls, lt=0.0, st=0.0, asset="X"):
    return {"asset": asset, "class": cls, "investor": who, "lt_gain": lt, "st_gain": st, "value": 1e6}


def by_person(holdings, pool=None):
    return {x["investor"]: x for x in portfolio.tax_estimate(holdings, pool or {})}


def test_each_person_has_their_own_exemption():
    t = by_person([pos(None, "Stocks", lt=200000), pos("Jane", "Stocks", lt=100000)], {None: 25000})
    assert t[None]["exemption_left"] == 100000 and t["Jane"]["exemption_left"] == 125000
    assert t["Jane"]["tax"] == 0 and t[None]["tax"] == pytest.approx(100000 * 0.125 * 1.04)


def test_losses_offset_gains_of_the_same_person_and_crypto_offsets_nothing():
    t = by_person([pos(None, "Stocks", st=100000), pos(None, "Stocks", st=-40000), pos("Jane", "Stocks", st=-60000)])
    assert t[None]["tax"] == pytest.approx(60000 * 0.20 * 1.04)
    t = by_person([pos(None, "Crypto", st=100000), pos(None, "Crypto", st=-100000), pos(None, "Stocks", st=50000)])
    assert t[None]["tax"] == pytest.approx((30000 + 10000) * 1.04)
    assert not portfolio.can_offset("Crypto") and portfolio.can_offset("Stocks")


def test_rupees_use_indian_groups():
    assert [sense.rupees(v) for v in (-185982, 999, 12345678, -0.2)] == ["−₹1,85,982", "₹999", "₹1,23,45,678", "₹0"]


def test_benchmark_replays_the_same_flows(monkeypatch):
    monkeypatch.setattr(reads, "benchmark", lambda con: ("Example Index Fund", [("2025-01-01", 100.0), ("2025-07-01", 110.0), ("2026-01-01", 120.0)]))
    trades = [{"date": "2025-01-01", "type": "Buy", "amount": 1000.0, "asset_class": "Stocks"},
              {"date": "2025-06-29", "type": "Sell", "amount": 550.0, "asset_class": "Stocks"},      # a holiday: the next NAV
              {"date": "2025-01-01", "type": "Buy", "amount": 9.0, "asset_class": "EPF"}]
    b = benchmark.compute(None, trades, [{"class": "Stocks", "value": 700.0}], dt.date(2026, 1, 1), lambda f: len(f))
    assert [r["class"] for r in b["rows"]] == ["Stocks"] and b["rows"][0]["benchmark_value"] == pytest.approx(600)
    monkeypatch.setattr(reads, "benchmark", lambda con: (None, []))
    assert benchmark.compute(None, trades, [], dt.date(2026, 1, 1), len) is None


def test_payroll_deductions_are_not_sips(monkeypatch):
    def t(cls, m):
        return {"type": "SIP", "asset": cls, "name": cls, "asset_class": cls, "date": f"2026-{m:02d}-05", "amount_p": 500000,
                "platform": "P", "platform_key": "p"}
    monkeypatch.setattr(portfolio, "load_trades", lambda con: [t(c, m) for c in ("EPF", "Mutual Funds") for m in range(1, 7)])
    s = investments.sips(None, dt.date(2026, 6, 20))
    assert [r["key"] for r in s["rows"]] == ["Mutual Funds"] and s["monthly_commitment"] == 5000


# ---------------------------------------------------------------- server
def test_one_request_computes_and_its_twins_reuse_the_answer(tmp_path, monkeypatch):
    import synthetic
    from finboard.analytics import materialize
    from finboard.api import server
    path = tmp_path / "s.db"
    c = synthetic.build(path)
    materialize.run(c)
    c.commit()
    c.close()
    opened = []

    def connect():
        k = pipeline.connect(path)
        opened.append(k)
        return k
    monkeypatch.setattr(server, "connect", connect)
    server._cache.clear()
    codes = []

    def hit():
        codes.append(server.app.test_client().get("/api/investments", base_url="http://127.0.0.1:8765").status_code)
    ts = [threading.Thread(target=hit) for _ in range(6)]
    [t.start() for t in ts]
    [t.join(60) for t in ts]
    server._cache.clear()
    assert codes == [200] * 6
    for k in opened:                                     # every connection is closed with its request
        with pytest.raises(Exception):
            k.execute("SELECT 1")
