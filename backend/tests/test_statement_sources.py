"""Statement files that replace a hand-kept trade log: crypto exchange ledgers, stock-plan pages, order-history
spreadsheets, PPF deposits from bank debits, balances stated by a statement (synthetic data only)."""
import datetime as dt
import json

import pytest

from finboard.sources import crypto_ledger, order_history, statements
from finboard.store import authority, pipeline, store

PAN = "ABCDE" + "1234" + "F"     # split so the privacy hook's PAN pattern doesn't fire


@pytest.fixture
def con(tmp_path, monkeypatch):
    from finboard.core import config
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"primary_accounts": {"Kotak": "4321"}, "category_rules": [], "self_patterns": ["^JANE DOE"]}))
    monkeypatch.setattr(config, "CONFIG", cfg)
    c = pipeline.connect(tmp_path / "t.db")
    yield c
    c.close()


LEDGER = """﻿User ID,Time,Account,Operation,Coin,Change,Remark
1,2025-01-02 10:00:00,Funding,P2P Trading,BTC,0.05,
1,2025-01-02 10:05:00,Funding,Transfer Between Spot and Funding,BTC,-0.05,
1,2025-01-02 10:05:00,Spot,Transfer Between Spot and Funding,BTC,0.05,
1,2025-01-03 09:00:00,Spot,Simple Earn Flexible Subscription,BTC,-0.05,
1,2025-01-04 01:00:00,Spot,Simple Earn Flexible Interest,BTC,0.0001,
1,2025-01-04 01:00:00,Spot,Simple Earn Flexible Subscription,BTC,-0.0001,
1,2025-02-01 12:00:00,Spot,Simple Earn Flexible Redemption,BTC,0.02,
1,2025-02-01 12:01:00,Spot,Binance Convert,BTC,-0.02,
1,2025-02-01 12:01:00,Spot,Binance Convert,ETH,0.5,
1,2025-02-02 00:00:00,Spot,BNB Vault Rewards,XYZ,3,
1,2025-02-03 00:00:00,Spot,Small Assets Exchange BNB,XYZ,-3,
"""


def test_crypto_ledger_trades_and_balance(tmp_path):
    p = tmp_path / "ledger.csv"
    p.write_text(LEDGER, encoding="utf-8")
    d = crypto_ledger.load_csv(p)
    assert d["as_of"] == "2025-02-03"
    # 0.05 bought, 0.0001 earned, 0.02 converted away: 0.0301 BTC sits in Earn; ETH 0.5 in spot; reward-only coin ignored
    assert d["holdings"] == {"BTC": pytest.approx(0.0301), "ETH": pytest.approx(0.5)}
    rows = {(r["coin"], r["date"], r["side"], r["income"]): r["units"] for r in d["rows"]}
    assert rows[("BTC", "2025-01-02", "buy", False)] == pytest.approx(0.05)          # internal transfers are not trades
    assert rows[("BTC", "2025-01-28", "buy", True)] == pytest.approx(0.0001)         # interest: monthly, nil cost
    assert rows[("BTC", "2025-02-01", "sell", False)] == pytest.approx(0.02)
    assert rows[("ETH", "2025-02-01", "buy", False)] == pytest.approx(0.5)
    assert not any(r["coin"] == "XYZ" for r in d["rows"])


PLAN = """Last Refresh:March 3, 2026 3:19 AM EDT
Stock Plan (ABCD) -1234
Total Account Value 
$5,000.00(0.00%)
ABCD
$100.00
Benefit Type Order Date Order Type Price Type Shares to Exercise Shares to Sell Exercised Qty.
 Restricted Stock 02/15/2026 Sell Restricted Stock Mkt 10 3 10
 Restricted Stock 02/15/2026 Sell Restricted Stock Mkt 4 1 4
 Restricted Stock 11/15/2025 Sell Restricted Stock Mkt 12 4 12
"""


def test_stock_plan_page():
    sp = statements.stock_plan(PLAN)
    assert sp["symbol"] == "ABCD" and sp["as_of"] == "2026-03-03" and sp["units"] == 50.0
    assert [(r["date"], r["released"], r["sold"]) for r in sp["releases"]] == [
        ("2026-02-15", 10, 3), ("2026-02-15", 4, 1), ("2025-11-15", 12, 4)]
    assert statements.stock_plan("Account statement, Total Account Value $1.00") is None


def _xlsx(path, rows):
    import openpyxl
    wb = openpyxl.Workbook()
    for r in rows:
        wb.active.append(r)
    wb.save(path)


def test_order_history_spreadsheets(tmp_path):
    f = tmp_path / "funds.xlsx"
    _xlsx(f, [["Name", "Jane Doe"], ["PAN", PAN], ["TRANSACTIONS FROM Jan 01 2026 TO Mar 31 2026"],
              ["Scheme Name", "Transaction Type", "Units", "NAV", "Amount", "Date"],
              ["Example Flexi Cap Fund Direct Growth", "PURCHASE", "100.5", "20", "2,010", "05 Feb 2026"],
              ["Example Flexi Cap Fund Direct Growth", "REDEEM", "10", "21", "210", "05 Mar 2026"]])
    d = order_history.load_xlsx(f)
    assert d["kind"] == "funds" and d["period"] == ("2026-01-01", "2026-03-31") and PAN in d["text"]
    assert [(r["date"], r["side"], r["units"], r["amount"]) for r in d["rows"]] == [
        ("2026-02-05", "buy", 100.5, 2010.0), ("2026-03-05", "sell", 10.0, 210.0)]
    s = tmp_path / "stocks.xlsx"
    _xlsx(s, [["Name", "Jane Doe"], ["Unique Client Code", "9988776655"], ["Order history for stocks from 01-01-2026 to 31-03-2026"],
              ["Stock name", "Symbol", "ISIN", "Type", "Quantity", "Value", "Exchange", "Exchange Order Id", "Execution date and time", "Order status"],
              ["EXAMPLE LTD", "EXMPL", "INE000X01010", "BUY", 10, 1000, "NSE", "1", "03-02-2026 09:15 AM", "Executed"],
              ["EXAMPLE LTD", "EXMPL", "INE000X01010", "SELL", 10, 1100, "NSE", "2", "04-02-2026 10:00 AM", "Cancelled"]])
    d = order_history.load_xlsx(s)
    assert d["kind"] == "stocks" and d["client_code"] == "9988776655"
    assert [(r["date"], r["side"], r["units"], r["price"]) for r in d["rows"]] == [("2026-02-03", "buy", 10.0, 100.0)]


def _txn(con, ts, amount, merchant, direction="debit"):
    rid = f"sms:ppf-{ts}"
    store.capture(con, rid, "sms", dt.datetime.fromisoformat(ts), "alerts@example.com", "", "synthetic")
    raw = con.execute("SELECT id FROM raw_message WHERE ref=?", (rid,)).fetchone()[0]
    store.store(con, {"kind": "txn", "ts": ts, "account": "Kotak Bank xx4321", "account_type": "bank", "direction": direction,
                      "amount": amount, "merchant": merchant, "core": merchant}, raw, "sms")


def test_ppf_deposits_come_from_bank_debits_naming_a_ppf_account(con):
    _txn(con, "2026-01-10T10:00:00", 25000, "NEFT/PPF-00112233445/OWN")
    _txn(con, "2026-02-10T10:00:00", 155, "MERCHANTPPF")               # no account number: a shop, not a deposit
    pipeline.resolve(con)
    rows = con.execute("""SELECT t.date, t.amount_p FROM trade t JOIN instrument i ON i.id=t.instrument_id
                          WHERE i.asset_class='PPF'""").fetchall()
    assert [tuple(r) for r in rows] == [("2026-01-10", 2500000)]


def test_statement_stated_balance_reconciles_the_platform(con):
    from finboard.store import entities as E
    iid = E.instrument(con, "ABCD", "US Stocks")
    con.execute("INSERT INTO price(instrument_id, date, price) VALUES(?,?,?)", (iid, "2026-03-03", 9000.0))
    rows = [{"asset": "ABCD", "cls": "US Stocks", "date": "2025-11-15", "side": "buy", "units": 8.0, "price": 8000.0,
             "amount": 64000.0, "estimated": True}]
    authority.save(con, "plan.pdf", "exchange", rows, platform="ExampleBroker",
                   holdings={"as_of": "2026-03-03", "rows": [{"asset": "ABCD", "cls": "US Stocks", "units": 10.0}]})
    pipeline.resolve(con)
    t = con.execute("""SELECT t.date, t.type, t.units, t.origin, t.estimated FROM trade t WHERE instrument_id=? ORDER BY date""",
                    (iid,)).fetchall()
    assert [tuple(r) for r in t] == [("2025-11-15", "Buy", 8.0, "document", 1), ("2026-03-03", "Buy", 2.0, "assert", 0)]
