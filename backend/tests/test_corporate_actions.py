"""Corporate actions, IPO allotments, gold bond subscriptions and contract notes (synthetic data only)."""
import datetime as dt
import json

import pytest

from finboard.core import parsers
from finboard.sources import statements
from finboard.store import documents, market, pipeline, store

T = dt.datetime(2026, 1, 5, 9, 0)


@pytest.fixture
def con(tmp_path, monkeypatch):
    from finboard.core import config
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"primary_accounts": {"Kotak": "4321"}, "category_rules": [], "self_patterns": ["^JANE DOE"]}))
    monkeypatch.setattr(config, "CONFIG", cfg)
    monkeypatch.setattr(market.SymbolMap, "_cache", [
        {"SYMBOL": "EXCO", "NAME OF COMPANY": "Example Commodities Limited", "ISIN NUMBER": "INE000X01022"},
        {"SYMBOL": "NEWCO", "NAME OF COMPANY": "Newco Holdings Limited", "ISIN NUMBER": "INE000N01011"}])
    c = pipeline.connect(tmp_path / "t.db")
    yield c
    c.close()


def parse(text, subject="", sender="alerts@example.com", received=T):
    return parsers.parse_alert(sender, subject, text, received) or parsers.parse_invest(sender, subject, text, received)


# ---------------------------------------------------------------- messages
def test_depository_and_broker_corporate_action_notices():
    sms = parse("DEPOSITORY:CREDITED IN A/C *1234  SHARES OF EXAMPLE COMMODITIES LTD TOWARDS BONUS ALLOTMENT ON 24/12/2025."
                "CONTACT YOUR DP FOR MORE INFORMATION.")
    assert [(r["type"], r["date"], r["asset_hint"], r["units"]) for r in sms] == [("Bonus", "2025-12-24", "EXAMPLE COMMODITIES LTD", None)]
    split = parse("DEPOSITORY:STOCK SPLIT BY EXAMPLE COMMODITIES L  6 SHARES DEBITED AND 30 SHARES CREDITED A/C *1234 ON 03/01/2026.")
    assert split[0]["type"] == "Split" and split[0]["ratio"] == 5
    bonus = parse("Dear Jane, Example Commodities recently announced a bonus issue at the ratio 1:2 i.e, 1 bonus share/s will be "
                  "allocated for every 2 equity share/s held by the shareholder on the record date 24-Aug-25. Today, the bonus "
                  "shares have been credited.")
    assert bonus[0]["type"] == "Bonus" and bonus[0]["ratio"] == 1.5 and bonus[0]["date"] == "2025-08-24"
    fv = parse("Dear Jane, The shares of Example Commodities Ltd have undergone a stock split from a face value of Rs 10 to Rs 1. "
               "The buy average may be incorrect if you purchased additional shares on the record date 02 Jan 2026.")
    assert fv[0]["type"] == "Split" and fv[0]["ratio"] == 10 and fv[0]["date"] == "2026-01-02"
    listing = parse("Hi Jane, The shares of Newco Holdings (NEWCO) have been credited to your demat account and listed on the "
                    "exchanges today, following the demerger from Example Commodities. As a shareholder on the record date "
                    "(October 14, 2025), you've received 1 share of NEWCO for every 2 shares held in EXCO.")
    assert listing[0]["type"] == "Demerger" and listing[0]["asset_hint"] == "NEWCO" and listing[0]["ratio"] == 0.5


def test_ipo_allotment_advice_and_gold_bond_order():
    text = ("Details of Equity Shares allotted to you as per the terms herein are as under: 1. Allotment Advice No. 2. Bid Form No. "
            "3. Bid Amount Paid/Blocked at the Time of Application ( Rs. ) 4. No. of Equity Shares Allotted at the Offer Price "
            "5. Offer Price per Equity Share ( Rs. ) 1234 AB5678 15000.00 50 120/- 6. Total Amount Payable")
    r = parse(text, subject="Example Commodities Limited - IPO - Allotment Advice cum Refund Intimation.")
    assert [(x["type"], x["units"], x["price"], x["asset_hint"]) for x in r] == [("Buy", 50, 120, "Example Commodities Limited")]
    none = parse(text.replace(" 50 120/-", " 0 120/-"), subject="Other Co Limited - IPO - Allotment Advice")
    assert none == [{"kind": "noise"}]
    sgb = parse("Hi Jane, Your Sovereign Gold Bond order has been processed successfully. Name Quantity Amount SGB242501 4 ₹ 24,000.00")
    assert [(x["asset_hint"], x["asset_class"], x["units"], x["price"]) for x in sgb] == [("SGB 2024-25 Series I", "Gold", 4, 6000)]


def test_contract_note_rows():
    text = """Contract Note no. CN/26/1
Trade Date 03-02-2026
INE000X01022 EXAMPLE COMMODITIES LTD 10 100.00 0.10 100.10 -1001.00 -4 105.00 0.10 104.90 419.60 6 -581.40
"""
    cn = statements.contract_note(text)
    assert cn["date"] == "2026-02-03"
    assert [(r["side"], r["units"], r["price"], r["amount"]) for r in cn["rows"]] == [("buy", 10, 100.10, 1001.0), ("sell", 4, 104.90, 419.6)]


# ---------------------------------------------------------------- resolve
def _order(con, d, sym, units, price, i=0):
    ref = f"<order-{i}-{d}@example.com>"
    store.capture(con, ref, "email", dt.datetime.fromisoformat(d + "T09:00:00"), "orders@example.com", "Order", ref)
    raw = con.execute("SELECT id FROM raw_message WHERE ref=?", (ref,)).fetchone()[0]
    store.store(con, {"kind": "trade", "date": d, "asset_hint": sym, "asset_class": "Stocks", "type": "Buy", "units": units,
                      "price": price, "amount": units * price, "platform": None}, raw, "email")


def _prices(con, sym, rows):
    iid = con.execute("SELECT id FROM instrument WHERE name=?", (sym,)).fetchone()[0]
    con.executemany("INSERT OR REPLACE INTO price(instrument_id, date, price) VALUES(?,?,?)", [(iid, d, p) for d, p in rows])


def _statement(con, units, isin="INE000X01022"):
    documents.save(con, "cas_demat", "cas-mar", {"scope": "depository", "as_of": "2026-03-31", "rows": [
        {"asset": "EXCO", "isin": isin, "units": units, "source": "CDSL EXAMPLE BROKING LIMITED", "broker": None}]}, "2026-03-31", "2026-03-31")


def test_bonus_found_from_price_fall_and_statement(con):
    """10 bought, the price halves overnight, 5 more bought: a statement of 25 is a 1:1 bonus on 10, at nil cost; the
    ISIN did not change, so it is a bonus, not a split."""
    _order(con, "2026-01-05", "EXCO", 10, 200, 0)
    _order(con, "2026-02-20", "EXCO", 5, 101, 1)
    con.execute("INSERT INTO evidence(kind, date, asset_class, instrument_hint, isin, demat, direction, units, raw_message_id) "
                "SELECT 'demat', '2026-01-06', 'Stocks', 'EXAMPLE COMMODITIES LTD', 'INE000X01022', '1234', 'credit', 10, id "
                "FROM raw_message LIMIT 1")
    pipeline.resolve(con)
    _prices(con, "EXCO", [("2026-01-05", 200), ("2026-02-01", 202), ("2026-02-02", 100.5), ("2026-03-31", 104)])
    _statement(con, 25)
    pipeline.resolve(con)
    rows = [(r["date"], r["type"], r["units"], r["origin"]) for r in con.execute(
        "SELECT date, type, units, origin FROM v_trades WHERE instrument='EXCO' ORDER BY date")]
    assert ("2026-02-02", "Bonus", 10.0, "cas_adjust") in rows
    assert not [r for r in rows if r[1] == "Buy" and r[3] == "cas_adjust"]      # nothing left unexplained


def test_split_named_by_message_and_unexplained_gap_stays_adjustment(con):
    _order(con, "2026-01-05", "EXCO", 6, 1000, 0)
    ref = "<split@example.com>"
    store.capture(con, ref, "sms", T, "DEPOSITORY", None, ref)
    raw = con.execute("SELECT id FROM raw_message WHERE ref=?", (ref,)).fetchone()[0]
    for rec in parse("DEPOSITORY:STOCK SPLIT BY EXAMPLE COMMODITIES L  6 SHARES DEBITED AND  SHARES CREDITED A/C *1234 ON 03/02/2026."):
        store.store(con, rec, raw, "sms")
    pipeline.resolve(con)
    _prices(con, "EXCO", [("2026-01-05", 1000), ("2026-02-02", 1010), ("2026-02-03", 203)])
    _statement(con, 31)                        # 6 x 5 = 30: one more unit than any split explains
    pipeline.resolve(con)
    rows = [(r["type"], r["units"], r["origin"]) for r in con.execute(
        "SELECT type, units, origin FROM v_trades WHERE instrument='EXCO' ORDER BY date")]
    assert ("Split", 24.0, "evidence") not in rows                 # replay must land exactly on the statement
    assert ("Buy", 25.0, "cas_adjust") in rows
    _statement(con, 30)
    pipeline.resolve(con)
    rows = [(r["type"], r["units"], r["origin"]) for r in con.execute(
        "SELECT type, units, origin FROM v_trades WHERE instrument='EXCO' ORDER BY date")]
    assert ("Split", 24.0, "evidence") in rows and not [r for r in rows if r[2] == "cas_adjust"]


def test_ipo_allotment_survives_an_exact_tradebook(con):
    """A broker's tradebook lists exchange orders only: an IPO allotment in its window is not removed."""
    from finboard.store import authority
    ref = "<ipo@example.com>"
    store.capture(con, ref, "email", dt.datetime(2026, 1, 10, 9), "ipo@registrar.example.com", "x", ref)
    raw = con.execute("SELECT id FROM raw_message WHERE ref=?", (ref,)).fetchone()[0]
    store.store(con, {"kind": "trade", "company": True, "primary": True, "date": "2026-01-10", "asset_class": "Stocks",
                      "asset_hint": "Example Commodities Limited", "type": "Buy", "units": 50, "price": 120, "amount": 6000}, raw, "email")
    authority.save(con, "tb-1", "tradebook", [{"asset": "EXCO", "cls": "Stocks", "date": "2026-02-01", "side": "buy", "units": 5,
                                               "price": 130, "platform": "Example Broker"}], "2026-01-01", "2026-03-31", assets=["EXCO"])
    pipeline.resolve(con)
    rows = [(r["date"], r["units"], r["price"]) for r in con.execute("SELECT date, units, price FROM v_trades WHERE instrument='EXCO' ORDER BY date")]
    assert rows == [("2026-01-10", 50.0, 120.0), ("2026-02-01", 5.0, 130.0)]


def test_a_bonus_proven_by_an_earlier_statement_survives_a_later_one_after_a_sale(con):
    """The March statement proves a 1:1 bonus; everything is sold in April; the June statement no longer lists the
    share. The bonus stays, so the sale does not leave the ledger short (negative units)."""
    _order(con, "2026-01-05", "EXCO", 10, 200, 0)
    pipeline.resolve(con)
    _prices(con, "EXCO", [("2026-01-05", 200), ("2026-02-01", 202), ("2026-02-02", 100.5), ("2026-03-31", 104)])
    _statement(con, 20)
    ref = "<sell@example.com>"
    store.capture(con, ref, "email", dt.datetime(2026, 4, 10, 9), "orders@example.com", "Order", ref)
    raw = con.execute("SELECT id FROM raw_message WHERE ref=?", (ref,)).fetchone()[0]
    store.store(con, {"kind": "trade", "date": "2026-04-10", "asset_hint": "EXCO", "asset_class": "Stocks", "type": "Sell",
                      "units": 20, "price": 110, "amount": 2200, "platform": None}, raw, "email")
    documents.save(con, "cas_demat", "cas-jun", {"scope": "depository", "as_of": "2026-06-30", "rows": [
        {"asset": "OTHERCO", "isin": "INE000Z01011", "units": 1, "source": "CDSL EXAMPLE BROKING LIMITED", "broker": None}]},
        "2026-06-30", "2026-06-30")
    for _ in range(2):
        pipeline.resolve(con)
    rows = [(r["type"], r["units"]) for r in con.execute("SELECT type, units FROM v_trades WHERE instrument='EXCO' ORDER BY date")]
    assert ("Bonus", 10.0) in rows or ("Split", 10.0) in rows        # nil-cost credit kept (type needs an ISIN to tell)
    assert con.execute("SELECT SUM(signed_units) FROM v_trades WHERE instrument='EXCO'").fetchone()[0] == 0

def test_a_demat_debit_the_day_after_a_tradebook_sale_is_not_a_second_sale(con):
    """The tradebook states a buy and a sale split into two fills; the depository debits the shares the next day, a day
    after the tradebook's last date. The debit confirms the sale; it is not another sale (the holding must not go negative)."""
    from finboard.store import authority
    authority.save(con, "tb-eq", "tradebook", [
        {"asset": "EXCO", "cls": "Stocks", "date": "2026-01-05", "side": "buy", "units": 10, "price": 100, "trade_id": "1",
         "isin": "INE000X01022", "platform": "Example Broker"},
        {"asset": "EXCO", "cls": "Stocks", "date": "2026-03-02", "side": "sell", "units": 4, "price": 120, "trade_id": "2",
         "isin": "INE000X01022", "platform": "Example Broker"},
        {"asset": "EXCO", "cls": "Stocks", "date": "2026-03-02", "side": "sell", "units": 6, "price": 120, "trade_id": "3",
         "isin": "INE000X01022", "platform": "Example Broker"}], "2026-01-05", "2026-03-02", assets=["EXCO"])
    store.capture(con, "<cdsl@example.com>", "email", T, "depository@example.com", "Transactions In Your Demat Account", "<cdsl@example.com>")
    pipeline.resolve(con)
    _prices(con, "EXCO", [("2026-01-05", 100), ("2026-01-06", 101), ("2026-03-02", 120), ("2026-03-03", 121)])
    for d, direction in (("2026-01-06", "credit"), ("2026-03-03", "debit")):
        con.execute("INSERT INTO evidence(kind, date, asset_class, instrument_hint, isin, demat, direction, units, raw_message_id) "
                    "SELECT 'demat', ?, 'Stocks', 'EXAMPLE COMMODITIES LTD', 'INE000X01022', '1234', ?, 10, id FROM raw_message LIMIT 1",
                    (d, direction))
    for _ in range(2):
        pipeline.resolve(con)
    rows = [(r["date"], r["type"], r["units"]) for r in con.execute("SELECT date, type, units FROM v_trades WHERE instrument='EXCO' ORDER BY date, units")]
    assert rows == [("2026-01-05", "Buy", 10.0), ("2026-03-02", "Sell", 4.0), ("2026-03-02", "Sell", 6.0)]
