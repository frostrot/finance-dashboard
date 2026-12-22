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
    ("Your A/c 901234 is debited by Rs. 200 on 14Jan26. Avbl Bal: Rs. 10000.00. Info: UPI/P2A/123456789012/JOHN SMITH/Kotak Mah.", "debit", 200, "JOHN SMITH"),
    # Axis 2022-24 email format
    ("INR 120.50 has been debited from A/c no. XX1234 on 14-01-26 at 13:14:26 IST. Info- UPI/P2M/123456789012/slice/Axis Bank/UPI. For any concerns", "debit", 120.50, "slice"),
    # Axis multi-line SMS (2025+)
    ("Debit INR 20000.00\nAxis Bank A/c XX1234\n14-01-26 10:00:01\nACH-DR-ZERODHA BROKING LTD\nWhatsApp BAL to 70000", "debit", 20000, "ZERODHA BROKING LTD"),
    ("Credit INR 90000.00\nAxis Bank A/c XX1234\n14-01-26 10:00:02\nNEFT/HDFCH000000/ACME CORP\nWhatsApp BAL to 70000", "credit", 90000, "ACME CORP"),
    # Axis 'Ref:' SMS (late 2026)
    ("INR 12345.67 credited to Axis Bank A/c XX1234 on 14-01-26 at 10:00:03 IST. Ref: NEFT/HDFCH000000/BSE .View bal: https://x", "credit", 12345.67, "BSE"),
    # ICICI account SMS
    ("ICICI Bank Acct XX123 debited for Rs 1,500.00 on 14-Jan-26; ZEPTO MARKETPLACE credited. UPI:500000000009.", "debit", 1500, "ZEPTO MARKETPLACE"),
])
def test_bank_alerts(body, direction, amount, merchant):
    r = one(AXIS if "Axis" in body or "A/c" in body else ICICI, body)
    assert (r["direction"], r["amount"], r["merchant"]) == (direction, amount, merchant)
    assert r["account_type"] == "bank"


@pytest.mark.parametrize("sender,body,last4,amount,cur", [
    (AXIS, "Spent\nCard no. XX5678\nINR 250\n13-01-26 10:00:04\nFOOD APP\nAvl Lmt INR 50000.00", "5678", 250, "INR"),
    (AXIS, "Spent INR 1000.5 using Axis Bank Credit Card no. XX5678 on 15-01-26 10:00:05 IST at SHOP NAME. Avl limit: INR 1", "5678", 1000.5, "INR"),
    (ICICI, "Your ICICI Bank Credit Card XX5678 has been used for a transaction of USD 40.00 on Jan 14, 2026 at 10:00:06. Info: DUTY FREE. The Available", "5678", 40.0, "USD"),
    (IDFC, "Transaction Successful! INR 27.00 spent on your IDFC FIRST Bank Credit Card ending XX5678 at MERCHANT on 14-JAN-2026 at 02:24 PM.", "5678", 27, "INR"),
])
def test_card_spends(sender, body, last4, amount, cur):
    r = one(sender, body)
    assert r["account_type"] == "card" and r["account"].endswith(last4)
    assert (r["direction"], r["amount"], r["currency"]) == ("debit", amount, cur)


def test_card_payment_and_cashback():
    assert one(AXIS, "Payment of INR 5000.00 has been received towards your Axis Bank Credit Card XX5678 on 14-01-26")["merchant"] == "Card payment"
    assert one(AXIS, "INR 695 has been credited to your Axis Bank Flipkart Visa Credit Card XX5678 towards your last month spends")["merchant"] == "Cashback"


def test_neft_confirmation_books_to_own_account():
    r = one(AXIS, "Your NEFT txn with Ref. No. AXOMB000 for INR 30000.00 is credited to beneficiary Jane Roe, A/c no. XX4321 on 14-01-26 at 10:00:07 IST")
    assert r["direction"] == "debit" and r["account"] == "Axis Bank xx9999"      # payer = primary account, not beneficiary's


def test_nach_confirmation_is_recorded_separately():
    r = one(AXIS, "NACH debit towards ZERODHA BROKING LTD for INR 5,000.00 with UMRN UTIB000 has been successfully processed in A/c no. XX1234 today")
    assert r["kind"] == "nach" and r["amount"] == 5000 and not r["returned"]


def test_card_statement_sms():
    r = one(ICICI, "ICICI Bank Credit Card XX5678 Statement is sent to x@y. Total of Rs 10,000.00 or minimum of Rs 2,000.00 is due by 03-FEB-26.")
    assert r["kind"] == "card_statement" and r["amount"] == 10000.00


def test_otp_is_noise():
    assert one(ICICI, "123456 is One-Time Password for INR 300.00 transaction towards SHOP using ICICI Bank Credit Card XX5678.")["kind"] == "noise"


def test_cdsl_demat_movements():
    body = ("Following is/are the list of transactions for your Demat account ending with *12345678 Sr. No. Company Name ISIN Quantity "
            "Debit / Credit Date and Time 1 ACME LIMITED EQUITY SHARES INE000A01010 10.000 Credit 14/01/2026 10:00:08")
    r = parse_invest("services@cdslindia.co.in", "Transactions In Your Demat Account", body, NOW)
    assert r[0]["isin"] == "INE000A01010" and r[0]["units"] == 10 and r[0]["direction"] == "credit"


def test_coin_allotment_layouts():
    for body, units in [("Date Fund Folio no. Amount Units 2026-01-14 ACME FLEXI CAP FUND DIRECT PLAN GROWTH 123/45 Rs. 10.0 0.0920 ©", 0.092),
                        ("Date Fund Folio no. Amount Stamp Duty NAV Units 2026-01-14 ACME FLEXI CAP FUND DIRECT PLAN - GROWTH 12345 Rs. 5000.00 Rs. 0.25 256.40 19.500 ©", 19.500)]:
        r = parse_invest("noreply@coinmailer.zerodha.net", "Coin by Zerodha - Allotment Report", body, NOW)
        assert r and r[0]["units"] == units


def test_nps_valuation_sms():
    r = parse_invest("cra-alerts@nsdl.co.in", "", "Investment value in Tier I (PRANXX1234) as on 31.03.2026 is Rs 1,00,000.00 -Protean", NOW)
    assert r[0]["kind"] == "nps_value" and r[0]["value"] == 100000.00


def test_counterparty_and_categories():
    assert counterparty("NEFT/MB/AXMB0000000/Jane Doe/THE DE") == "Jane Doe"
    assert counterparty("UPI/P2M/500000000009/Swiggy Limi/ICICI Ban") == "Swiggy Limi"
    assert categorize("debit", "SWIGGY", "UPI/P2M/1/SWIGGY")[1] == "Food & Dining"
    assert categorize("debit", "CRED Club", "UPI/P2M/1/CRED Club")[0] == "card_payment"
    assert categorize("debit", "JANE DOE", "IMPS", self_patterns=["^JANE DOE"])[0] == "transfer"


def test_exchange_pair_trade_records_both_legs():
    body = ("Your Buy order for DOGE/USDT has been executed. Your Order Details Order Side Buy Order Type LIMIT "
            "Volume 213.0 DOGE Average Price 0.1837038 USDT Trade value 39.1289 USDT")
    legs = parse_invest("noreply@wazirx.com", "Your DOGE Buy order has been fully executed", body, NOW)
    assert [(l["asset_hint"], l["type"]) for l in legs] == [("DOGE", "Buy"), ("USDT", "Sell")]
    assert legs[1]["units"] == pytest.approx(39.1289)


def test_exchange_coin_deposit_is_a_holding_priced_later():
    """Coins moved in from another wallet: held from then on, so a later sale has units to sell. No rupee amount
    (priced at the day's close when it becomes a trade). A rupee deposit is cash, not a holding."""
    body = "Deposit Completed! A deposit of 0.00012345 BTC to Your WazirX account has been completed! Happy trading!"
    r = parse_invest("noreply@wazirx.com", "Your BTC deposit is complete!", body, NOW)
    assert [(x["asset_hint"], x["type"], x["units"], x["amount"]) for x in r] == [("BTC", "Buy", 0.00012345, None)]
    body = "Deposit Completed! A deposit of 5000.0 INR to Your WazirX account has been completed!"
    assert parse_invest("noreply@wazirx.com", "Your INR deposit is complete!", body, NOW) == []


def test_card_alert_time_on_a_12_hour_clock_without_am_pm():
    """'at 10:15:03' in a mail sent at 22:15 is 22:15 (the bank prints a 12-hour clock with no AM/PM); a morning mail
    keeps its morning time."""
    import datetime as dt
    body = ("Dear Customer, Your Example Bank Credit Card XX4321 has been used for a transaction of INR 318.26 on "
            "Dec 12, 2026 at 10:15:03. Info: EXAMPLE SHOP. The Available Credit Limit on your card is INR 1,000.00")
    from finboard.core.parsers.banking import card_alert
    late = card_alert("Example Bank", "Transaction alert", body, dt.datetime(2026, 12, 12, 22, 15, 21))[0]
    early = card_alert("Example Bank", "Transaction alert", body, dt.datetime(2026, 12, 12, 10, 15, 30))[0]
    assert (late["ts"], early["ts"]) == ("2026-12-12T22:15:03", "2026-12-12T10:15:03")


def test_epf_passbook_and_interest():
    r = parse_invest("epfo@epfindia.gov.in", "", "Dear XXXXXXXX1234, your passbook balance against ABCDE**************1234 is "
                     "Rs. 2,40,000/-. Contribution of Rs. 12,000/- for due month Jun-26 has been received.", NOW)[0]
    assert (r["kind"], r["balance"], r["contribution"], r["month"]) == ("epf", 240000, 12000, "Jun-26")
    r = parse_invest("epfo@epfindia.gov.in", "", "PF interest of 15000 for 2025-26 credited to your UAN 100000000000 "
                     "(ABCDE000000000001234) The CB on 31MAR2026 is 200000 - EPFO", NOW)[0]
    assert (r["kind"], r["interest"], r["closing_balance"]) == ("epf_interest", 15000, 200000)


def test_epf_passbook():
    from finboard.sources.epf_passbook import is_passbook, parse
    text = """EPF Passbook [ Financial Year - 2026-2027 ]
OB Int. Updated upto 31/03/2026 5,00,000 4,00,000 0
Mar-2026 01-04-2026 CR Cont. for Due-Month 042026 2,00,000 0 24,000 24,000 0
Apr-2026 01-05-2026 CR Cont. for Due-Month 052026 2,00,000 0 24,000 24,000 0
Closing Balance as on 31/03/2027 5,48,000 4,48,000 0
Printed On : 01-09-2026 10:00:00"""
    assert is_passbook(text)
    p = parse(text, "ABCDE00000000000001234_2026.pdf")
    assert p["member"] == "ABCDE…1234"
    assert [r["ee"] + r["er"] for r in p["rows"]] == [48000, 48000]
    assert [(b["kind"], b["balance"]) for b in p["balances"]] == [("opening", 900000), ("closing", 996000)]


def test_epf_passbook_that_ends_in_a_transfer_closes_on_the_transfer_date():
    """A member ID moved to a new employer: its passbook closes on the claim, not on the day it was printed."""
    from finboard.sources.epf_passbook import parse
    text = """EPF Passbook [ Financial Year - 2026-2027 ]
OB Int. Updated upto 31/03/2026 3,00,000 2,00,000 0
May-2026 16-05-2026 DR Claim Against PARA 57(1) 0 0 3,00,000 2,00,000 0
Closing Balance as on 31/03/2027 0 0 0
Printed On : 07-09-2027 10:00:00"""
    p = parse(text, "ABCDE00000000000001234_2026.pdf")
    assert [r["kind"] for r in p["rows"]] == ["claim"]
    assert [(b["kind"], b["date"], b["balance"]) for b in p["balances"]] == [
        ("opening", "2026-03-31", 500000), ("closing", "2026-05-16", 0)]


@pytest.mark.parametrize("text,kind", [
    ("ईपीएफ पासबुक / EPF Passbook [ Financial Year - 2026-2027 ]", "epf_passbook"),
    ("INDIAN INCOME TAX RETURN ITR-2 ... Opening balance ... Closing balance", "tax_return"),     # must not look like a bank statement
    ("Statement of Account ... Opening Balance 1,000.00 ... Closing Balance 2,000.00", "bank_statement"),
    ("Your credit card statement. Total Amount Due 5,000", "card_statement"),
    ("Consolidated Account Statement for the period", "cas"),
    ("Thesis chapter 3: results", None),
])
def test_document_recognition(text, kind):
    from finboard.sources.intake import SIGNATURES
    assert next((k for k, rx in SIGNATURES if rx.search(text)), None) == kind


def test_passbook_layout_b():
    from finboard.sources.epf_passbook import parse
    text = """EPF Passbook [ Financial Year - 2026-2027 ]
OB Int. Updated upto 31/03/2026 5,00,000 4,00,000 0
Cont. for the Due-Month
Apr-2026 01-04-2026 CR 2,00,000 0 24,000 24,000 0
202604
Closing Balance as on 31/03/2027 5,24,000 4,24,000 0
Printed On : 01-11-2026 10:00:00"""
    p = parse(text, "PDFView.pdf")
    assert [(r["due_month"], r["ee"] + r["er"]) for r in p["rows"]] == [("042026", 48000)]


def test_funding_account_rule_is_investment_not_spend():
    from finboard.core.parsers import categorize
    rules = [("investment", "To investment account", r"^JANE\b")]
    assert categorize("debit", "JANE", "IMPS/P2A/123/JANE", rules) == ("investment", "To investment account")


# ---- banks/cards beyond the original three: typical wordings (synthetic), so a new user's alerts are not dropped
@pytest.mark.parametrize("sender,text,direction,amount,acct", [
    ("alerts@hdfcbank.net", "Rs.500.00 debited from a/c **1234 on 05-01-26 to VPA jane@okbank (UPI Ref No 600000000001). Not you? Call 1800",
     "debit", 500.0, "HDFC Bank xx1234"),
    ("alerts@sbi.co.in", "Dear Customer, Your A/C XXXXX1234 Debited INR 750.00 on 05/01/26 -Transferred to ACME STORES. Avl Bal INR 10,000.00-SBI",
     "debit", 750.0, "SBI Bank xx1234"),
    ("alerts@kotak.com", "Sent Rs.250.00 from Kotak Bank AC X1234 to jane@okbank on 05-01-26.UPI Ref 600000000002. Not you, kotak.com/fraud",
     "debit", 250.0, "Kotak Bank xx1234"),
    ("alerts@hdfcbank.net", "Rs.80000.00 credited to a/c XXXXXX1234 on 01-01-26 by a/c linked to VPA payroll@okbank (UPI Ref No 600000000003).",
     "credit", 80000.0, "HDFC Bank xx1234"),
])
def test_other_bank_alerts(sender, text, direction, amount, acct):
    r = parse_alert(sender, "", text, NOW)[0]
    assert (r["direction"], r["amount"], r["account"]) == (direction, amount, acct)


@pytest.mark.parametrize("sender,text,amount,card,merchant", [
    ("alerts@hdfcbank.net", "Rs.1200.00 spent on HDFC Bank Card x1234 at AMAZON on 2026-01-05:10:11:12. Not you? Call 1800", 1200.0, "HDFC CC xx1234", "AMAZON"),
    ("alerts@sbi.co.in", "Rs.499.00 spent on your SBI Credit Card ending 1234 at SWIGGY on 05/01/26. Trxn not done by you? call 1860", 499.0, "SBI CC xx1234", "SWIGGY"),
    ("alerts@kotak.com", "INR 300.00 spent on Kotak Credit Card x1234 on 05-Jan-2026 at ZOMATO. Avl limit INR 50,000", 300.0, "Kotak CC xx1234", "ZOMATO"),
])
def test_other_card_alerts(sender, text, amount, card, merchant):
    r = parse_alert(sender, "", text, NOW)[0]
    assert (r["account"], r["amount"], r["merchant"]) == (card, amount, merchant)


def test_unknown_sms_sender_is_routed_by_content():
    from finboard.sources.sms import SENDERS, _sender
    import re as _re
    assert any(_re.search(p, "VM-HDFCBK-S") for p, _ in SENDERS)
    sender, body = _sender("JD-ACMEBK-S", "Rs.500.00 debited from a/c **1234 on 05-01-26", None)
    assert body and sender.endswith(".sms>")


def test_broker_detection():
    from finboard.core.parsers import broker_name, MF_PLATFORM
    assert broker_name("CDSL ZERODHA BROKING LIMITED") == "Zerodha"
    assert broker_name("NSDL NEXTBILLION TECHNOLOGY PVT LTD") == "Groww"
    assert broker_name("UPSTOX SECURITIES") == "Upstox" and broker_name("random dp") is None
    assert MF_PLATFORM.get("Groww", "Groww") == "Groww"


def test_coin_failed_order_is_not_a_purchase():
    body = ("Coin ver 3.0 Hi Jane, Here are your latest mutual fund updates. Order failed Fund Remarks EXAMPLE NIFTY INDEX FUND - "
            "DIRECT PLAN - GROWTH Payment not initiated from client end Order value: ₹5000.0000 Any funds debited from your bank account will be refunded")
    r = parse_invest("noreply-coin@qmailer.zerodha.net", "Coin by Zerodha - Order report - 01-01-2026", body, NOW)
    assert [(x["kind"], x["fund"], x["amount"]) for x in r] == [("mf_failed", "EXAMPLE NIFTY INDEX FUND - DIRECT PLAN - GROWTH", 5000.0)]


@pytest.mark.parametrize("body,expect", [
    ("Purchase confirmation Fund Amount EXAMPLE FLEXI CAP FUND - DIRECT PLAN GROWTH Folio no.: 12345678, NAV: 50.00 ₹10000.0 200.000",
     [("EXAMPLE FLEXI CAP FUND - DIRECT PLAN GROWTH", 10000.0, 200.0, "Buy")]),
    ("Here are your latest mutual fund updates. Allotment success Fund Amount EXAMPLE MULTI CAP FUND - DIRECT GROWTH PLAN Folio no.: 1234, "
     "NAV: ₹100.00 Stamp Duty: ₹1 ₹9999 99.99 units EXAMPLE INDEX FUND - DIRECT PLAN - GROWTH Folio no.: 5678, NAV: ₹20.00 Stamp Duty: ₹1.25 "
     "₹24,998.75 1,249.937 units Best, Team",
     [("EXAMPLE MULTI CAP FUND - DIRECT GROWTH PLAN", 9999.0, 99.99, "Buy"), ("EXAMPLE INDEX FUND - DIRECT PLAN - GROWTH", 24998.75, 1249.937, "Buy")]),
])
def test_coin_v3_layouts(body, expect):
    r = parse_invest("noreply-coin@qmailer.zerodha.net", "Coin by Zerodha - Allotment report - 01-01-2026", body, NOW)
    assert [(x["fund"], x["amount"], x["units"], x["type"]) for x in r] == expect


def test_coin_sip_registration_is_not_a_trade():
    r = parse_invest("noreply-coin@qmailer.zerodha.net", "Coin by Zerodha — Updates — 01-01-2026",
                     "Here are your latest mutual fund updates. SIP mandate order Fund Amount Example Index Fund - Direct Plan - Growth "
                     "₹5,000.00 Cycle: 15-Days Amount will be debited automatically", NOW)
    assert r == [{"kind": "noise"}]


@pytest.mark.parametrize("text,ref", [
    ("Debit INR 500.00 Axis Bank A/c XX1234 01-01-26 10:00:00 UPI/P2M/600000000001/SHOP NAME", "600000000001"),
    ("IMPS/P2A/600000000002/JANE", "600000000002"),
    ("Rs.500.00 debited from a/c **1234 on 05-01-26 to VPA jane@okbank (UPI Ref No 600000000003).", "600000000003"),
    ("ICICI Bank Acct XX123 debited for Rs 1,500.00 on 14-Jan-26; SHOP credited. UPI:600000000004.", "600000000004"),
    ("Sent Rs.250.00 from Kotak Bank AC X1234 to jane@okbank on 05-01-26.UPI Ref 600000000005.", "600000000005"),
    ("NEFT/MB/AXOMB00000000001/JANE ROE", "AXOMB00000000001"),
    ("Credit INR 90000.00 NEFT/HDFCH00012345678/ACME CORP", "HDFCH00012345678"),
    ("ACH-DR-EXAMPLE AMC LTD", None),
    ("NEFT/HDFCH0/ACME", None),
])
def test_txn_ref(text, ref):
    from finboard.core.parsers import txn_ref
    assert txn_ref(text) == ref


@pytest.mark.parametrize("subject,body,expect", [
    ("INR 6000.00 was credited to your A/c.",
     "30-11-2026 Dear Customer, Here's the summary of your transaction: Amount Credited: INR 6000.00 Account Number: XX1234 "
     "Date & Time: 30-11-26, 19:17:17 IST Transaction Info: UPI/P2A/600000000007/JANE ROE/PUNB/UPI Feel free to connect",
     ("Axis Bank xx1234", "credit", 6000.0, "2026-11-30T19:17:17", "600000000007")),
    ("INR 35.00 was debited from your A/c.",
     "Amount Debited: INR 35.00 Account Number: XX1234 Date & Time: 05-01-26, 10:00:00 IST Transaction Info: UPI/P2M/600000000008/SHOP NAME To block UPI",
     ("Axis Bank xx1234", "debit", 35.0, "2026-01-05T10:00:00", "600000000008")),
    ("INR 1000.5 spent on credit card no. XX5678",
     "Here's the summary of your Axis Bank Credit Card Transaction: Transaction Amount: INR1000.5 Merchant Name: SHOP NAME "
     "Axis Bank Credit Card No. XX5678 Date & Time: 05-01-2026, 10:09:38 IST Available Limit*: INR 100000",
     ("Axis CC xx5678", "debit", 1000.5, "2026-01-05T10:09:38", None)),
])
def test_labelled_table_alerts(subject, body, expect):
    from finboard.core.parsers import txn_ref
    r = parse_alert("alerts@axis.bank.in", subject, body, NOW)[0]
    assert (r["account"], r["direction"], r["amount"], r["ts"], txn_ref(r["raw"])) == expect


@pytest.mark.parametrize("merchant,core", [
    ("Paid via CRED", "UPICC/MOB/600000000001/JANE DOE/Paid via CRED"),      # UPI on credit card through a payments app
    ("CRED", "Spent INR 450 on Credit Card XX1234 at CRED"),                    # card purchase paid via the app
    ("Payzapp", "Card payment at MERCHANT via payzapp"),                         # another app's wording
])
def test_card_debit_is_never_card_payment(merchant, core):
    k, _ = categorize("debit", merchant, core, account_type="card")
    assert k != "card_payment"


def test_card_payment_still_recognised_on_bank_debit_and_card_credit():
    assert categorize("debit", "CRED Club", "UPI/P2M/600000000001/CRED Club", account_type="bank")[0] == "card_payment"
    assert categorize("credit", "Card payment", "credit card payment received", account_type="card")[0] == "card_payment"


def test_mf_content_router_is_linear_on_long_mails():
    """MF_TXN must be anchored: unanchored .* lookaheads are quadratic and stalled replay on 35k-char registrar mails."""
    import time
    from finboard.core.parsers.investing import MF_TXN
    long_mail = ("Dear investor, your statement for folio is attached. " * 50 + "word " * 8000)    # ~40k chars, no NAV/scheme
    t = time.perf_counter()
    assert not MF_TXN.search(long_mail)
    assert time.perf_counter() - t < 0.05
    assert MF_TXN.search("Units allotted in Folio 123 under scheme EXAMPLE FUND at NAV 10")


@pytest.mark.parametrize("text,amount", [
    ("Fee Reversed! Annual Fee waiver of Rs.499.00 on your ACME Bank Credit Card is reversed on 03-12-2026", 499.0),
    ("Fee Reversed! IGST Reversal of Rs.89.82 on your ACME Bank Credit Card is reversed on 03-12-2026", 89.82),
    ("Late payment fee reversal of INR 750.00 on your Credit Card XX1234 has been processed. Reversed amount credited.", 750.0),
])
def test_card_fee_reversal_sms_is_a_credit(text, amount):
    r = parse_alert("alerts@kotak.com", "", text, NOW)[0]
    assert (r["kind"], r["direction"], r["account_type"], r["amount"]) == ("txn", "credit", "card", amount)


def test_coin_v3_redemption_without_folio():
    body = ("Hi Jane, Here are your latest mutual fund updates. Redemption success Fund Amount EXAMPLE MID CAP FUND - DIRECT PLAN - "
            "GROWTH NAV: ₹100.50 ₹10050.00 100.000 units SAMPLE SMALL CAP FUND DIRECT PLAN GROWTH PLAN GROWTH NAV: ₹20.00 ₹4000.00 "
            "200.000 units Amount will be credited directly to your bank account as per the settlement cycle.")
    r = parse_invest("noreply-coin@qmailer.zerodha.net", "Coin by Zerodha - Redemption report - 01-01-2026", body, NOW)
    assert [(x["fund"], x["amount"], x["units"], x["type"]) for x in r] == [
        ("EXAMPLE MID CAP FUND - DIRECT PLAN - GROWTH", 10050.0, 100.0, "Sell"),
        ("SAMPLE SMALL CAP FUND DIRECT PLAN GROWTH PLAN GROWTH", 4000.0, 200.0, "Sell")]


@pytest.mark.parametrize("subject,body", [
    ("Coin by Zerodha - STP(sell) order(s) triggered - 01-01-2026",
     "Here are your latest mutual fund updates. Order placed Fund Order size EXAMPLE MID CAP FUND - DIRECT PLAN - GROWTH Sell "
     "100.000 units Monthly Authorize the redemption before 3 PM today"),
    ("Coin by Zerodha - STP(buy) order triggered - 01-01-2026",
     "Here are your latest mutual fund updates. Order placed Fund Order size Example Index Fund-Direct Growth ₹5,000.00 Stp"),
])
def test_coin_order_placed_is_not_a_fill(subject, body):
    assert parse_invest("noreply-coin@qmailer.zerodha.net", subject, body, NOW) == [{"kind": "noise"}]


def test_consolidated_statement_closing_balances():
    from finboard.sources.statements import NOT_NEEDED, portfolio_balances
    text = ("ZETA BANK\nCONSOLIDATED STATEMENT OF ACCOUNT\nStatement Period : 01-10-2026 To 31-10-2026\n"
            "Operative Accounts Account Number Nominee Lien Lien Amount Opening Balance Closing Balance\n"
            "SAVINGS - INR 012XXXXXX1234 YES YES 5,000.00 9,000.00 10,250.50\n"
            "CURRENT - INR 012XXXXXX5678 NO NO 0.00 100.00 0.00\n"
            "Total 5,000.00 9,100.00 10,250.50\nLoans and Mortgages Account Number Sanction Limit Opening Balance Closing Balance\n"
            "Total NIL NIL\n")
    assert portfolio_balances("Zeta", text) == [
        {"account": "Zeta Bank xx1234", "ts": "2026-10-31T23:59:59", "balance": 10250.5},
        {"account": "Zeta Bank xx5678", "ts": "2026-10-31T23:59:59", "balance": 0.0}]
    assert portfolio_balances("Zeta", "Statement Period : 01-10-2026 To 31-10-2026 no table") == []
    assert NOT_NEEDED.search("Daily Equity Margin Statement for AB1234 - March 9, 2026")
    assert not NOT_NEEDED.search(text)


def test_account_number_wording_names_the_account():
    r = parse_alert("alerts@kotak.example", "Account update for your Kotak Bank A / c",
                    "Dear Customer, Rs.5000.00 has been debited from Kotak Bank Account Number XXXXXXXXXX1234 towards EXAMPLE "
                    "CLEARING CORP with UMRN KKBK0000000000001 on 07-Dec-2026.", NOW)
    assert r and r[0]["account"].endswith("xx1234") and r[0]["direction"] == "debit" and r[0]["amount"] == 5000.0


def test_labelled_units_allocated_mail():
    body = ("Hello Jane Doe, It's done! Mutual fund units have been allocated to your portfolio. SCHEME NAME Example Gold Fund "
            "Direct Growth SIP AMOUNT ₹4999.75 UNITS ALLOCATED 395.3309 NAV 12.647 ORDER ID GME000000000000 VIEW ORDER")
    r = parse_invest("noreply@groww.in", "SIP: Units allocated", body, NOW)
    assert [(x["fund"], x["amount"], x["units"], x["nav"], x["type"], x["platform"]) for x in r] == [
        ("Example Gold Fund Direct Growth", 4999.75, 395.3309, 12.647, "SIP", "Groww")]


def test_dp_holding_statement():
    from finboard.sources.statements import dp_holdings
    text = ("BO ID: 1200000000000001 State DELHI\nName: Jane Doe Email Id: jane@example.com\nSTATEMENT OF TRANSACTION\n"
            "From 01-11-2026 To 30-11-2026\nISIN: INF000A01AA1 ISIN Name: EXAMPLE FUND D-GROW\n"
            "11-11-2026 30467 DEBIT Settlement 1 2 100.00 0.00\nHOLDINGS BALANCE\nAs on 30-11-2026\n"
            "ISIN Code Company Name Current Free Bal Pldg Bal DEMAT Safe REMAT Earmark LockIn Rate Value\nBal Keep Bal\nBal\n"
            "INE000A01011 ALPHA LTD-EQ RE 1 230.00 230.00 0.00 0.00 0.00 0.00 0.00 0.00 868.20 199686.00\n"
            "INF000B01BB2 BETA GOLD FOF D-GROW 1,049.09 1,049.09 0.00 0.00 0.00 0.00 0.00 0.00 11.09 11634.41\n844282.18\nTotal")
    d = dp_holdings(text)
    assert d["as_of"] == "2026-11-30" and d["email"] == "jane@example.com"
    assert [(r["isin"], r["name"], r["units"]) for r in d["rows"]] == [
        ("INE000A01011", "ALPHA LTD-EQ RE 1", 230.0), ("INF000B01BB2", "BETA GOLD FOF D-GROW", 1049.09)]
    assert dp_holdings("Opening balance 100 Closing balance 50") is None


def test_summary_block_closing_balance():
    from finboard.sources.statements import summary_balances
    text = ("Account Relationship Summary\nINR SAVINGS ACCOUNTS 1000.00 CR\nAccount Number : 00000000001234 Branch\n"
            "Statement From : 01/11/2026 To 30/11/2026 City\nSavings Account Details\nOpening Balance : 1,000.00 Limit : 0.00\n"
            "SUMMARY\nOpening Balance Debit Amount Credit Amount Closing Balance\n1,000.00 2,50,000.00 3,00,000.50 51,000.50\n")
    assert summary_balances("Kotak", text) == [{"account": "Kotak Bank xx1234", "ts": "2026-11-30T23:59:59", "balance": 51000.5}]
    bad = text.replace("51,000.50", "99,000.50")                       # amounts that don't add up are not a balance
    assert summary_balances("Kotak", bad) == []


def test_password_template_uses_part_of_an_identifier(monkeypatch, tmp_path):
    import json
    from finboard.core import config
    from finboard.sources import inbox
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"document_password_templates": ["JANE{id:jane_cust|first4}", "{id:jane_cust|last2}"]}))
    monkeypatch.setattr(config, "CONFIG", cfg)
    monkeypatch.setattr(inbox, "stored_accounts", lambda: {"id:jane_cust"})
    monkeypatch.setattr(inbox, "secret", lambda svc, a: "87654321" if a == "id:jane_cust" else None)
    pws = inbox._passwords()
    assert "JANE8765" in pws and "21" in pws


def test_us_clearing_broker_trade_confirmation():
    from finboard.sources.statements import us_trade_confirmation
    text = ("Jane Doe\nCorrespondent: EXMP\nRepresentative: Alpaca\nORDER ID: 0000\nSYMBOL: ABCD\nGROSS NET\n"
            "BUY/SELL QTY CURRENCY PRICE FEES Trade Date\nAMOUNT AMOUNT\n"
            "buy 6 USD 100.000000 -600.00 commission: -601.50 Nov 17, 2026\n-1.50\n"
            "buy 0.5 USD 100.000000 -50.00 -50.00 Nov 17, 2026\nSYMBOL: WXYZ\n"
            "sell 2 USD 10.500000 21.00 commission: 20.90 Nov 18, 2026\n")
    r = us_trade_confirmation(text)
    assert [(x["symbol"], x["side"], x["units"], x["amount"], x["date"]) for x in r] == [
        ("ABCD", "buy", 6.0, 601.5, "2026-11-17"), ("ABCD", "buy", 0.5, 50.0, "2026-11-17"), ("WXYZ", "sell", 2.0, 20.9, "2026-11-18")]
    assert us_trade_confirmation("SYMBOL: ABCD\nbuy 1 USD 1 -1 -1 Nov 17, 2026") is None      # not a clearing-broker confirmation


def test_pdf_attachment_without_extension_is_kept():
    from email.message import EmailMessage
    from finboard.sources.gmail import _body
    m = EmailMessage()
    m.set_content("see attached")
    m.add_attachment(b"%PDF-1.4 synthetic", maintype="application", subtype="octet-stream", filename="Daily_Trade_Conf_2026-11-17")
    _, pdfs = _body(m)
    assert [fn for fn, _ in pdfs] == ["Daily_Trade_Conf_2026-11-17.pdf"]


# ---------------------------------------------------------------- card messages that move no money / restate the bill
@pytest.mark.parametrize("sender,subject,text", [
    ("noreply@idfcfirstbank.com", "", "Dear Customer, Txn of INR 9000.00 has been successfully converted to EMIs on your "
     "IDFC FIRST Bank Credit Card ending with XX1234 at 15.0% p.a. for 3 months."),
    ("alwaysyoufirst@emailers.idfcfirst.bank.in", "EMI conversion successful on your Example Credit Card XX1234",
     "Dear Cardmember, EMI conversion successful on your Example Credit Card XX1234. Transaction Amount: INR 9,000.00 "
     "Merchant: SHOP NAME Tenure: 3 months EMI Amount: INR 3,050.00"),
    ("alerts@icicibank.com", "", "Dear Customer, your transaction of Rs 20,000.00 using ICICI Bank Credit Card XX5678 has been "
     "converted into EMI on 07-07-26."),
    ("alerts@hdfcbank.net", "", "EMI Foreclosed! EMI of Rs.9000.00 on your HDFC Bank Credit Card ending XX1234 is foreclosed."),
    ("noreply@idfcfirstbank.com", "", "SR#1000000001 for charge reversal of Rs.500.00 on IDFC FIRST Bank Credit Card ending xx1234 "
     "is raised as a one-time goodwill gesture. You'll get an update in 7 working days."),
])
def test_emi_conversion_and_reversal_requests_move_no_money(sender, subject, text):
    """An EMI conversion restates a purchase already booked; a reversal request is a promise. Neither is a card row."""
    assert parse_alert(sender, subject, text, NOW) == [{"kind": "noise"}]


def test_spend_alert_offering_emi_is_still_a_spend():
    r = parse_alert("alerts@icicibank.com", "", "Rs 5,000.00 spent on ICICI Bank Card XX5678 on 10-Jan-26 at SHOP NAME. "
                    "Avl Lmt: Rs 1,50,000.00. To convert this txn to EMI give a missed call. Know more about EMI conversion", NOW)[0]
    assert (r["kind"], r["direction"], r["amount"]) == ("txn", "debit", 5000.00)


def test_merchant_refund_credited_to_card_is_a_refund_with_the_revised_due():
    r = parse_alert("alerts@icicibank.com", "", "EXAMPLE TRAVEL WEB refund of Rs 4,100.00 credited to ICICI Bank Credit Card "
                    "XX5678 on 12-JAN-26. Revised total due Rs 0, minimum due Rs .00", NOW)
    assert (r[0]["kind"], r[0]["direction"], r[0]["amount"], r[0]["merchant"]) == ("txn", "credit", 4100.00, "EXAMPLE TRAVEL WEB")
    assert parsers_categorize_kind(r[0]) == "refund"
    assert {k: r[1][k] for k in ("kind", "last4", "amount", "notice", "revised")} == \
        {"kind": "card_statement", "last4": "5678", "amount": 0.0, "notice": "reminder", "revised": True}


def parsers_categorize_kind(rec):
    return categorize(rec["direction"], rec["merchant"], rec["core"], [], [], account_type="card")[0]


@pytest.mark.parametrize("sender,text,amount,due", [
    ("noreply@idfcfirstbank.com", "Minimum amount due was paid for the November statement on your Example Credit Card XX1234."
     "Remaining Amount of INR 1500.5 is due by 04/02/2026. Available Limit: INR 1,00,000.00", 1500.5, "2026-02-04"),
    ("alerts@axisbank.com", "Payment received on your Axis Bank Credit Card XX4321. Balance amount due Rs. 1,250.00 by 20-01-2026.",
     1250.0, "2026-01-20"),
])
def test_card_restating_the_bill_is_a_revised_notice(sender, text, amount, due):
    out = parse_alert(sender, "", text, NOW)
    r = [x for x in out if x["kind"] == "card_statement"][0]
    assert (r["amount"], r["revised"], r["notice"], r["due_date"]) == (amount, True, "reminder", due)
    assert all(x["kind"] == "card_statement" for x in out)     # neither message states the payment's amount


def test_payment_alert_with_the_revised_due_keeps_the_payment():
    out = parse_alert("alerts@hdfcbank.net", "", "Payment of Rs 4,000.00 has been received on your HDFC Bank Credit Card XX1234 "
                      "on 12-01-2026. Remaining amount due Rs 1,000.00", NOW)
    assert [(x["kind"], x.get("direction"), x["amount"]) for x in out] == [("txn", "credit", 4000.0), ("card_statement", None, 1000.0)]


@pytest.mark.parametrize("sender, text, amount, card, merchant, ts", [
    ("alerts@dcb.bank.in", "Spent INR 1234.0 on your DCB Niyo Credit Card 5678. SHOP NAME BANGALORE    IN at 15-03-2026 22:01:01 "
     "Avl. Limit INR 99999.99. For clarification pls contact 022-12345678.", 1234.0, "5678", "SHOP NAME BANGALORE IN", "2026-03-15T22:01:01"),
    ("alerts@kotak.com", "Spent Rs.2,500.00 on your Kotak Credit Card x9876. GROCERY MART PUNE IN at 02-01-2026 18:45:10. Avl limit Rs 50,000",
     2500.0, "9876", "GROCERY MART PUNE IN", "2026-01-02T18:45:10"),
])
def test_card_spend_with_bare_card_number_and_merchant_before_date(sender, text, amount, card, merchant, ts):
    r = one(sender, text)
    assert (r["direction"], r["amount"], r["account"][-4:], r["merchant"], r["ts"]) == ("debit", amount, card, merchant, ts)


@pytest.mark.parametrize("sender, text, amount, card, merchant", [
    (AXIS, "Txn reversal of INR 240.51 at CAB CO was successful. \nCard no. XX5678\n07-12-25 20:34:31 IST\nAvl Limit: INR 99999.99\nAxis Bank",
     240.51, "5678", "CAB CO"),
    ("alerts@hdfcbank.net", "Transaction reversal of Rs.99.00 at FOOD APP has been successful. Card ending XX4321", 99.0, "4321", "FOOD APP"),
])
def test_card_txn_reversal_is_a_credit_from_the_merchant(sender, text, amount, card, merchant):
    r = one(sender, text)
    assert (r["account_type"], r["direction"], r["amount"], r["account"][-4:], r["merchant"]) == ("card", "credit", amount, card, merchant)


SUMMARY_WITH_LINES = (
    "Account Relationship Summary\nAccount Number : 00000000005678 Branch\nStatement From : 01/11/2026 To 30/11/2026 City\n"
    "Savings Account Details\nOpening Balance : 1,000.00 Limit : 0.00\nTxn Date Narration Withdrawals Deposits Closing Balance\n"
    "03/11/2026 ACH D- Example Clearing 2,000.00 0.00 -1,000.00\nCorp-ABC123 Value Dt 03/11/2026\nRef 000111\n"
    "03/11/2026 ACH D- Example Clearing 0.00 2,000.00 1,000.00\nCorp-ABC123 Value Dt 03/11/2026\n"
    "15/11/2026 IMPS-000222-JANE DOE-EXMP- 0.00 1,00,000.00 1,01,000.00\nxxxx1234-family Value Dt\n15/11/2026 Ref 000222\n"
    "Page 2 of 2\n"
    "01/12/2026 Interest paid till 30-NOV-2026 Value Dt 0.00 50.50 1,01,050.50\n30/11/2026\n"
    "SUMMARY\nOpening Balance Debit Amount Credit Amount Closing Balance\n1,000.00 2,000.00 1,02,050.50 1,01,050.50\n")


def test_summary_statement_lines_add_up_to_their_summary():
    from finboard.sources.statements import summary_balances, summary_statements
    assert summary_balances("Kotak", SUMMARY_WITH_LINES)[0]["balance"] == 101050.5
    [st] = summary_statements("Kotak", SUMMARY_WITH_LINES)
    assert (st["account"], st["date_from"], st["date_to"]) == ("Kotak Bank xx5678", "2026-11-01", "2026-11-30")
    assert [(r["date"], r["direction"], r["amount"], r["balance"]) for r in st["rows"]] == [
        ("2026-11-03", "debit", 2000.0, -1000.0), ("2026-11-03", "credit", 2000.0, 1000.0),
        ("2026-11-15", "credit", 100000.0, 101000.0), ("2026-12-01", "credit", 50.5, 101050.5)]
    assert st["rows"][0]["desc"] == "ACH D- Example Clearing Corp-ABC123 Ref 000111"
    # a line that does not add up to the summary keeps the section a balance only
    assert summary_statements("Kotak", SUMMARY_WITH_LINES.replace("0.00 1,00,000.00 1,01,000.00", "0.00 1,00,000.00 1,01,100.00")) == []


def test_bank_named_by_the_sender_before_the_statement_text():
    """A statement whose first page lists a transfer from another bank belongs to the bank that sent it."""
    from finboard.core.parsers.institutions import detect_bank
    text = "CONSOLIDATED STATEMENT OF ACCOUNT\n01-03-2026 NEFT from AXIS BANK salary 50,000.00"
    assert detect_bank("statements@federalbank.co.in", "Your monthly statement", text) == "Federal"
    assert detect_bank(None, "Your monthly statement", text) == "Axis"


def test_platform_funds_statement():
    """A private-market platform's funds statement: wrapped narrations, rows of one day in no fixed order, newest first."""
    from finboard.sources.statements import platform_statement
    text = """Transaction Statement
Account ID Name PAN Statement Generated Date
1234567890 Jane Doe REDACTED 01/01/2027
Statement of accounts for funds for the period dated from 01/04/2025 to 31/03/2026
Transaction Date Settlement Date Segment Type Narration Debit Credit Closing Balance
Purchase order executed / Acme Rockets (Example Brand) / Debited from
05/09/2025 05/09/2025 PE Order 50,000.00 - 10,250.00
Example Balance
Maturity proceeds credited to Example Balance / Widgets Series I / Principal
05/09/2025 05/09/2025 PC Order - 50,000.00 60,000.00
amount
05/09/2025 05/09/2025 PC Order Maturity proceeds credited to Example Balance / Widgets Series I / Interest amount - 250.00 60,250.00
01/07/2025 01/07/2025 PC Order Purchase order executed / Widgets Series I / Debited from Example Balance 50,000.00 - 10,000.00
01/07/2025 01/07/2025 FT Deposit Bank transfer received / MOBTPFTJANEDOE0001 - 60,000.00 60,000.00
Note - The client shall bring any dispute arising from the statement to our notice preferably within 7 working days.
This is a computer generated document Pages 1 of 1"""
    p = platform_statement(text)
    assert (p["platform"], p["account"], p["date_from"], p["date_to"]) == ("Example", "1234567890", "2025-04-01", "2026-03-31")
    assert [(r["date"], r["action"], r["security"], r["part"], r["debit"] or r["credit"]) for r in p["rows"]] == [
        ("2025-07-01", "deposit", None, None, 60000.0),
        ("2025-07-01", "buy", "Widgets Series I", None, 50000.0),
        ("2025-09-05", "maturity", "Widgets Series I", "principal", 50000.0),
        ("2025-09-05", "maturity", "Widgets Series I", "interest", 250.0),
        ("2025-09-05", "buy", "Acme Rockets (Example Brand)", None, 50000.0)]
    assert platform_statement(text.replace("60,250.00", "60,350.00")) is None        # a mis-read balance: no facts at all
