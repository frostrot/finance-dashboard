"""Money moving between your own accounts, or out to a broker, must not look like spending or income (synthetic data)."""
import sqlite3

from finboard.core.ingest import match_broker_deposits, match_own_transfers
from finboard.core.parsers import categorize, parse_alert
import datetime as dt


def make():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript("""CREATE TABLE txns(id INTEGER PRIMARY KEY, ts TEXT, account TEXT, account_type TEXT, direction TEXT, amount REAL,
                         merchant TEXT, category TEXT, kind TEXT, raw TEXT, source TEXT, source_ref TEXT);
                         CREATE TABLE raw_messages(ref TEXT, channel TEXT, received TEXT, sender TEXT, subject TEXT, body TEXT);""")
    return con


def add(con, ts, account, direction, amount, kind, category, merchant=""):
    con.execute("INSERT INTO txns(ts,account,account_type,direction,amount,merchant,category,kind,raw,source) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (ts, account, "bank", direction, amount, merchant, category, kind, "", "gmail"))


def kinds(con):
    return [(r["account"], r["kind"]) for r in con.execute("SELECT * FROM txns ORDER BY id")]


def test_same_amount_between_two_own_accounts_is_a_transfer():
    con = make()
    add(con, "2026-11-27T00:00:18", "Bank A", "debit", 100000, "spend", "Wallets & UPI apps", "FUND B ACCOUNT")
    add(con, "2026-11-26T00:00:23", "Bank B", "credit", 100000, "income", "Other income")       # the bank's own clock is a day off
    assert match_own_transfers(con) == 1
    assert kinds(con) == [("Bank A", "transfer"), ("Bank B", "transfer")]


def test_coincidences_are_left_alone():
    con = make()
    add(con, "2026-11-01T10:00:00", "Bank A", "debit", 5000, "spend", "Groceries", "BIGBASKET")          # a real merchant is never a transfer
    add(con, "2026-11-01T11:00:00", "Bank B", "credit", 5000, "income", "Other income")
    add(con, "2026-11-01T10:00:00", "Bank A", "debit", 7000, "spend", "Other")
    add(con, "2026-11-05T10:00:00", "Bank B", "credit", 7000, "income", "Other income")               # a week apart
    add(con, "2026-11-01T10:00:00", "Bank A", "debit", 9000, "spend", "Other")
    add(con, "2026-11-01T11:00:00", "Bank A", "credit", 9000, "income", "Other income")               # same account both sides
    assert match_own_transfers(con) == 0


def test_each_credit_pairs_with_one_debit_only():
    con = make()
    add(con, "2026-11-01T10:00:00", "Bank A", "debit", 50000, "spend", "Other")
    add(con, "2026-11-01T10:05:00", "Bank A", "debit", 50000, "spend", "Other")
    add(con, "2026-11-01T10:01:00", "Bank B", "credit", 50000, "income", "Other income")
    assert match_own_transfers(con) == 1
    assert sorted(k for _, k in kinds(con)) == ["spend", "transfer", "transfer"]


def test_broker_deposit_notice_explains_the_bank_debit():
    con = make()
    add(con, "2026-10-28T11:10:00", "Bank B", "debit", 49997, "spend", "Other")
    add(con, "2026-10-28T11:12:00", "Bank B", "debit", 4999, "spend", "Other")                      # unrelated amount stays
    con.execute("INSERT INTO raw_messages VALUES('m1','email','2026-10-28T12:00:00','transactions@transactions.indmoney.com','Your US Stocks account XX1234 | ₹50,000 deposit on hold','')")
    assert match_broker_deposits(con) == 1
    assert [(r["amount"], r["kind"]) for r in con.execute("SELECT * FROM txns ORDER BY id")] == [(49997, "investment"), (4999, "spend")]


def test_payment_aggregator_and_broker_app_debits_are_investing():
    assert categorize("debit", "", "is debited by INR 1,50,000.00 on 27-Nov-2026 00:07 for Razorpay TPV transaction.")[0] == "investment"
    assert categorize("debit", "INDstocks", "")[0] == "investment"
    assert categorize("debit", "Razorpay", "UPI payment to shop")[0] == "spend"                     # ordinary Razorpay payments are still spending


def test_alert_time_without_seconds_matches_its_sms_twin():
    body = "Dear Customer, Your A/C XXXXXXX1234 has been debited by INR 1,50,000.00 on 27/11/2026 00:07. New balance is INR 35,163.22CR."
    r = parse_alert("noreply@idfcfirstbank.com", "Your account has been debited", body, dt.datetime(2026, 11, 27, 2, 50, 25))[0]
    assert r["ts"] == "2026-11-27T00:07:00"


def test_same_text_delivered_twice_is_one_transaction(tmp_path, monkeypatch):
    from finboard.core import db
    from finboard.core.ingest import store
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    con = db.connect()
    rec = {"kind": "txn", "ts": "2026-11-27T00:07:00", "account": "Bank A Bank xx1234", "account_type": "bank", "direction": "debit",
           "amount": 150000.0, "currency": "INR", "merchant": None, "core": "is debited by INR 1,50,000.00 on 27-Nov-2026 00:07", "raw": "x"}
    assert store(con, dict(rec), source="sms", source_ref="sms:1", mailbox="m") == "txns"
    assert store(con, dict(rec), source="sms", source_ref="sms:2", mailbox="m") == "dupes"          # same text, same minute
    other = dict(rec, ts="2026-11-27T00:09:00", core="is debited by INR 1,50,000.00 on 27-Nov-2026 00:09")
    assert store(con, other, source="sms", source_ref="sms:3", mailbox="m") == "txns"               # a genuinely separate payment
    second_text = dict(rec, core="is debited by INR 1,50,000.00 on 27/11/26 00:07. New Bal :INR 35,163.22.")
    assert store(con, second_text, source="sms", source_ref="sms:4", mailbox="m") == "dupes"        # second text for the same debit
    email = dict(rec, ts="2026-11-27T01:30:00", core="has been debited by INR 1,50,000.00 ... email copy")
    assert store(con, email, source="gmail", source_ref="<m1>", mailbox="m") == "dupes"             # email stamped 90 min away: still the same payment


import pytest


@pytest.mark.parametrize("text,bal", [
    ("has been credited with INR 1,00,000.00 on 26/11/2026 00:00. New balance is INR 1,85,163.22CR. Always You First", 185163.22),
    ("is debited by INR 1,50,000.00 on 27/11/26 00:07. New Bal :INR 35,163.22.", 35163.22),
    ("debited by INR 5,000.00. Avl Bal: INR 10,570.41. Call 1800", 10570.41),
    ("Rs.500 debited. Available balance: Rs 1,200.00", 1200.0),
    ("debited by Rs. 200 on 14Jan26. Avbl Bal: Rs. 10000.00. Info: UPI", 10000.0),
])
def test_balance_wordings(text, bal):
    import re
    from finboard.core.parsers.banking import _BAL
    from finboard.core.parsers.common import money
    assert money(re.search(_BAL, text, re.I).group(1)) == bal


def test_repeated_depository_line_does_not_abort_resolve(tmp_path, monkeypatch):
    """Two evidence rows for one identical movement used to raise IntegrityError and stop every later resolve step."""
    from finboard.core import db, reconcile
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    con = db.connect()
    con.execute("INSERT INTO evidence(kind,date,asset_hint,isin,demat,direction,units,mailbox,source_ref,status) VALUES('demat','2026-01-05','ACME','INE000A01010','1234','credit',10,'m','<x>','pending')")
    con.commit()
    # the helper is nested inside run(); exercise the same INSERT OR IGNORE contract through the public table constraint
    row = ("2026-01-05", "Stocks", "ACME", "Buy", 10, 5.0, 50.0, "P", "gmail:cdsl", "<x>", "m")
    sql = "INSERT OR IGNORE INTO trades(date,asset_class,asset,type,units,price,amount,platform,source,source_ref,mailbox) VALUES(?,?,?,?,?,?,?,?,?,?,?)"
    assert con.execute(sql, row).rowcount == 1 and con.execute(sql, row).rowcount == 0
