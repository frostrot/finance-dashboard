"""Every alert/statement wording the parsers support, as synthetic samples (all names and numbers are made up)."""
import datetime as dt

import pytest

from finboard.core.parsers import categorize, counterparty, parse_alert, parse_invest

NOW = dt.datetime(2026, 1, 15, 12, 0)
AXIS, ICICI, IDFC = "alerts@axisbank.com", "alerts@icicibank.com", "noreply@idfcfirstbank.com"


def one(sender, body, subject="", when=NOW):
    out = parse_alert(sender, subject, body, when)
    assert out, f"not parsed: {body}"
    return out[0]


@pytest.mark.parametrize("body,direction,amount,merchant", [
    # Axis 2019 email format
    ("Your A/c 901234 is debited by Rs. 200 on 14Jan26. Avbl Bal: Rs. 36185.00. Info: UPI/P2A/123456789012/JOHN SMITH/Kotak Mah.", "debit", 200, "JOHN SMITH"),
    # Axis 2022-24 email format
    ("INR 914.05 has been debited from A/c no. XX1234 on 14-01-26 at 13:14:26 IST. Info- UPI/P2M/123456789012/slice/Axis Bank/UPI. For any concerns", "debit", 914.05, "slice"),
    # Axis multi-line SMS (2025+)
    ("Debit INR 20000.00\nAxis Bank A/c XX1234\n14-01-26 08:50:46\nACH-DR-ZERODHA BROKING LTD\nWhatsApp BAL to 70000", "debit", 20000, "ZERODHA BROKING LTD"),
    ("Credit INR 150000.00\nAxis Bank A/c XX1234\n14-01-26 18:36:47\nNEFT/HDFCH000000/ACME CORP\nWhatsApp BAL to 70000", "credit", 150000, "ACME CORP"),
    # Axis 'Ref:' SMS (late 2026)
    ("INR 40418.77 credited to Axis Bank A/c XX1234 on 14-01-26 at 10:33:31 IST. Ref: NEFT/HDFCH000000/BSE .View bal: https://x", "credit", 40418.77, "BSE"),
    # ICICI account SMS
    ("ICICI Bank Acct XX123 debited for Rs 2,500.00 on 14-Jan-26; ZEPTO MARKETPLACE credited. UPI:533412345678.", "debit", 2500, "ZEPTO MARKETPLACE"),
])
def test_bank_alerts(body, direction, amount, merchant):
    r = one(AXIS if "Axis" in body or "A/c" in body else ICICI, body)
    assert (r["direction"], r["amount"], r["merchant"]) == (direction, amount, merchant)
    assert r["account_type"] == "bank"


@pytest.mark.parametrize("sender,body,last4,amount,cur", [
    (AXIS, "Spent\nCard no. XX5678\nINR 330\n13-01-26 00:07:09\nSWIGGY LIMI\nAvl Lmt INR 61824.88", "5678", 330, "INR"),
    (AXIS, "Spent INR 3460.9 using Axis Bank Credit Card no. XX5678 on 15-01-26 23:48:26 IST at GPAY UTILIT. Avl limit: INR 1", "5678", 3460.9, "INR"),
    (ICICI, "Your ICICI Bank Credit Card XX5678 has been used for a transaction of OMR 41.61 on Jan 14, 2026 at 02:14:39. Info: DUTY FREE. The Available", "5678", 41.61, "OMR"),
    (IDFC, "Transaction Successful! INR 27.00 spent on your IDFC FIRST Bank Credit Card ending XX5678 at MERCHANT on 14-JAN-2026 at 02:24 PM.", "5678", 27, "INR"),
])
def test_card_spends(sender, body, last4, amount, cur):
    r = one(sender, body)
    assert r["account_type"] == "card" and r["account"].endswith(last4)
    assert (r["direction"], r["amount"], r["currency"]) == ("debit", amount, cur)


def test_card_payment_and_cashback():
    assert one(AXIS, "Payment of INR 16447.12 has been received towards your Axis Bank Credit Card XX5678 on 14-01-26")["merchant"] == "Card payment"
    assert one(AXIS, "INR 695 has been credited to your Axis Bank Flipkart Visa Credit Card XX5678 towards your last month spends")["merchant"] == "Cashback"


def test_neft_confirmation_books_to_own_account():
    r = one(AXIS, "Your NEFT txn with Ref. No. AXOMB000 for INR 30000.00 is credited to beneficiary Jane Roe, A/c no. XX4321 on 14-01-26 at 12:35:32 IST")
    assert r["direction"] == "debit" and r["account"] == "Axis Bank xx9999"      # payer = primary account, not beneficiary's


def test_nach_confirmation_is_recorded_separately():
    r = one(AXIS, "NACH debit towards ZERODHA BROKING LTD for INR 41,250.00 with UMRN UTIB000 has been successfully processed in A/c no. XX1234 today")
    assert r["kind"] == "nach" and r["amount"] == 41250 and not r["returned"]


def test_card_statement_sms():
    r = one(ICICI, "ICICI Bank Credit Card XX5678 Statement is sent to x@y. Total of Rs 36,053.58 or minimum of Rs 13,590.00 is due by 03-FEB-26.")
    assert r["kind"] == "card_statement" and r["amount"] == 36053.58


def test_otp_is_noise():
    assert one(ICICI, "123456 is One-Time Password for INR 525.26 transaction towards SHOP using ICICI Bank Credit Card XX5678.")["kind"] == "noise"


def test_cdsl_demat_movements():
    body = ("Following is/are the list of transactions for your Demat account ending with *12345678 Sr. No. Company Name ISIN Quantity "
            "Debit / Credit Date and Time 1 ACME LIMITED EQUITY SHARES INE000A01010 10.000 Credit 14/01/2026 15:17:21")
    r = parse_invest("services@cdslindia.co.in", "Transactions In Your Demat Account", body, NOW)
    assert r[0]["isin"] == "INE000A01010" and r[0]["units"] == 10 and r[0]["direction"] == "credit"


def test_coin_allotment_layouts():
    for body, units in [("Date Fund Folio no. Amount Units 2026-01-14 ACME FLEXI CAP FUND DIRECT PLAN GROWTH 123/45 Rs. 10.0 0.0920 ©", 0.092),
                        ("Date Fund Folio no. Amount Stamp Duty NAV Units 2026-01-14 ACME FLEXI CAP FUND DIRECT PLAN - GROWTH 12345 Rs. 15124.24 Rs. 0.76 775.68 19.498 ©", 19.498)]:
        r = parse_invest("noreply@coinmailer.zerodha.net", "Coin by Zerodha - Allotment Report", body, NOW)
        assert r and r[0]["units"] == units


def test_nps_valuation_sms():
    r = parse_invest("cra-alerts@nsdl.co.in", "", "Investment value in Tier I (PRANXX1234) as on 31.03.2026 is Rs 3,36,103.90 -Protean", NOW)
    assert r[0]["kind"] == "nps_value" and r[0]["value"] == 336103.90


def test_counterparty_and_categories():
    assert counterparty("NEFT/MB/AXMB0000000/Jane Doe/THE DE") == "Jane Doe"
    assert counterparty("UPI/P2M/533412345678/Swiggy Limi/ICICI Ban") == "Swiggy Limi"
    assert categorize("debit", "SWIGGY", "UPI/P2M/1/SWIGGY")[1] == "Food & Dining"
    assert categorize("debit", "CRED Club", "UPI/P2M/1/CRED Club")[0] == "card_payment"
    assert categorize("debit", "JANE DOE", "IMPS", self_patterns=["^JANE DOE"])[0] == "transfer"
