"""Formats seen in real mailboxes: Standard Chartered / Axis / IDFC alert mails and Groww newsletters (synthetic samples)."""
import datetime as dt
import pytest
from finboard.core.parsers import categorize, counterparty, parse_alert, parse_invest
NOW = dt.datetime(2026, 1, 15, 12, 0)
AXIS, ICICI, IDFC = "alerts@axisbank.com", "alerts@icicibank.com", "noreply@idfcfirstbank.com"
def one(sender, body, subject="", when=NOW):
    out = parse_alert(sender, subject, body, when)
    assert out, f"not parsed: {body}"
    return out[0]


def test_card_alert_email_layouts():
    a = one(AXIS, "Dear Jane Doe, Here's the summary of your Axis Bank Credit Card Transaction: Transaction Amount: INR1127.50 "
                  "Merchant Name: ACME STORE Axis Bank Credit Card No. XX1234 Date & Time: 05-01-2026, 17:03:38 IST Available Limit*: INR 9000",
            subject="INR 1127.50 spent on credit card no. XX1234")
    assert (a["account"], a["amount"], a["merchant"], a["ts"]) == ("Axis CC xx1234", 1127.5, "ACME STORE", "2026-01-05T17:03:38")
    b = one(AXIS, "Dear Customer, Thank you for banking with Axis Bank. Rs.357.00 was spent on your Axis Bank Credit Card xx1234 on "
                  "05-Jan-26 11:28:47 PM at FOOD PLACE. Your available Credit Limit: Rs. 31,207.51.", subject="Transaction Alert from Axis Bank")
    assert (b["account"], b["amount"], b["merchant"], b["ts"][:10]) == ("Axis CC xx1234", 357.0, "FOOD PLACE", "2026-01-05")


def test_upi_receipt_mail_books_to_primary_account(monkeypatch):
    import finboard.core.parsers.banking as P
    monkeypatch.setattr(P, "_primary", lambda: {"Standard Chartered": "1234"})
    body = ("Alerts January 5, 2026, 08:42 PM Dear Valued Customer, Your UPI payment has been successfully credited to the beneficiary "
            "bank account. UPI Ref. No. : 600000000001 From VPA : jane@okbank To VPA : shop@okbank Payee Name: ACME STORES Currency: INR "
            "Amount: 800.00 Remarks: Payment from app Transaction Date: 05/01/2026 20:42:19 Transaction Status: COMPLETED Transaction Type: DR "
            "Reason for Failure : NA")
    r = one("alerts.in@sc.com", body, subject="Transaction Alert: UPI Transaction Successful.")
    assert (r["account"], r["direction"], r["amount"], r["merchant"], r["ts"]) == \
        ("Standard Chartered Bank xx1234", "debit", 800.0, "ACME STORES", "2026-01-05T20:42:19")
    failed = body.replace("COMPLETED", "FAILED")
    assert parse_alert("alerts.in@sc.com", "Transaction Alert: UPI Transaction FAILED.", failed, NOW) == [{"kind": "noise"}]


def test_alert_digest_mail_yields_every_line_item():
    body = ("Dear Valued Customer,Email Alerts Summary Banking Transaction > Your a/c XX1234 is debited on 09/01/2026 by INR 100.00 "
            "towards Purchase. Avl Bal : INR 17,464.09. Call 1800 if not done by you - Bank > Your a/c XX1234 is debited on 09/01/2026 "
            "by INR 5,000 towards ATM cash withdrawal. Avl Bal: INR 12,464.09. Call 1800 if not done by you")
    out = parse_alert("alerts@sc.com", "Standard Chartered: Transaction Alert", body, NOW)
    assert [(r["account"], r["amount"], r["merchant"], r["balance_after"]) for r in out] == [
        ("Standard Chartered Bank xx1234", 100.0, "Purchase", 17464.09),
        ("Standard Chartered Bank xx1234", 5000.0, "ATM cash withdrawal", 12464.09)]


def test_broker_newsletters_are_not_trades():
    prose = "Foreign investors sold 37,059,893 shares in the cash market at 556.46 on average. Investors bought 50,000 cars at 2,013 each."
    assert parse_invest("digest@groww.in", "Here are today's highlights: markets ended green, & more", prose, NOW) == []
    assert parse_invest("noreply@groww.in", "Market update", "Last year investors sold 153,223 crore of stock in the year at 113,017", NOW) == []
    real = parse_invest("noreply@groww.in", "Order executed", "You bought 10 shares of ACME at Rs 250.00 on 05-01-2026.", NOW)
    assert [(t["asset_hint"], t["units"], t["price"]) for t in real] == [("ACME", 10.0, 250.0)]


def test_mail_footer_is_not_a_counterparty():
    body = ("Dear Customer, Your A/C XXXXXXX1234 has been credited with INR 90,000.00 on 05/01/2026 14:47. New balance is INR 90,000.00CR. "
            "Always You First, Team IDFC FIRST Bank This is an auto generated e-mail. If you are not the intended recipient, please delete "
            "it from your computer system immediately.")
    r = one(IDFC, body, subject="Your account has been credited")
    assert (r["direction"], r["amount"]) == ("credit", 90000.0)
    assert "computer" not in (r["merchant"] or "") and "computer" not in (r["info"] or "")


def test_channel_credit_alert_mail():
    body = ("Alerts CASA Email Alerts January 5 2026, 07:55 PM Dear Customer, Email Alerts Summary Banking Transaction Dear Customer, "
            "there is an NEFT credit of INR 1,75,081.67 in your account 525xxxx1234 on 05/01/2026.Available Balance:INR 2,09,400.97 -Bank "
            "Don't miss out on the latest promotions.")
    out = parse_alert("alerts.in@sc.com", "Standard Chartered: Transaction Alert", body, NOW)
    assert [(r["account"], r["direction"], r["amount"], r["merchant"], r["balance_after"], r["ts"]) for r in out] == [
        ("Standard Chartered Bank xx1234", "credit", 175081.67, "NEFT credit", 209400.97, "2026-01-05T00:00:00")]


def test_alert_without_account_digits_uses_primary_account(monkeypatch):
    import finboard.core.parsers.banking as P
    monkeypatch.setattr(P, "_primary", lambda: {"Standard Chartered": "1234"})
    r = parse_alert("alerts@sc.com", "", "Your account is debited with INR 399.00 on 06-Jan-2026 towards ACME STREAMING for AutoPay, RRN 600000000001.", NOW)
    assert r and r[0]["account"] == "Standard Chartered Bank xx1234"


def test_indmoney_us_stock_orders(monkeypatch):
    sender = "'transactions indmoney' <transactions@transactions.indmoney.com>"
    body = ("Hi Jane, Your BUY order for Acme Widgets Inc. is successful. Your order details are as follows: Ticker: Acme Widgets Inc. "
            "Amount: $118 Price: $146.27 Shares: 0.804266 Order Type: Market Explore US Stock")
    out = parse_invest(sender, "BUY order of Acme Widgets Inc. for $118 is successful", body, NOW)
    assert [(t["kind"], t["type"], t["asset_class"], t["currency"], t["units"], t["price"], t["amount"]) for t in out] == \
        [("trade", "Buy", "US Stocks", "USD", 0.804266, 146.27, 118.0)]
    assert out[0]["asset_hint"] == "ACME WIDGETS INC."                      # unknown names are kept, never guessed
    from finboard.core.parsers.investing import us_ticker
    assert us_ticker("Nvidia") == "NVDA" and us_ticker("Amazon.com Inc.") == "AMZN" and us_ticker("Alphabet Class A") == "GOOGL"
    monkeypatch.setattr("finboard.core.parsers.institutions._cfg_get", lambda k, d=None: {"Acme Widgets Inc.": "ACME"})
    assert us_ticker("Acme Widgets Inc.") == "ACME"
    assert parse_invest(sender, "Buy order of Acme is cancelled", "Your order was cancelled", NOW) == [{"kind": "noise"}]
    sell = parse_invest(sender, "SELL order of Nvidia for $50 is successful",
                        "Ticker: Nvidia Amount: $50 Price: $100 Shares: 0.5 Order Type: Market", NOW)
    assert (sell[0]["type"], sell[0]["asset_hint"], sell[0]["units"]) == ("Sell", "NVDA", 0.5)


# ---- wordings from the own-money work (PR #2): payment-aggregator funding, HH:MM alert times, balance phrasings
def test_payment_aggregator_and_broker_app_debits_are_investing():
    assert categorize("debit", "", "is debited by INR 1,50,000.00 on 27-Nov-2026 00:07 for Razorpay TPV transaction.")[0] == "investment"
    assert categorize("debit", "INDstocks", "")[0] == "investment"
    assert categorize("debit", "Razorpay", "UPI payment to shop")[0] == "spend"                     # ordinary Razorpay payments are still spending


def test_alert_time_without_seconds_is_read():
    body = "Dear Customer, Your A/C XXXXXXX1234 has been debited by INR 1,50,000.00 on 27/11/2026 00:07. New balance is INR 35,163.22CR."
    r = parse_alert(IDFC, "Your account has been debited", body, dt.datetime(2026, 11, 27, 2, 50, 25))[0]
    assert r["ts"] == "2026-11-27T00:07:00"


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
