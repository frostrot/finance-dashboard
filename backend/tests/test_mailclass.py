"""Finance-mail detection must not depend on a sender list. All senders, names and numbers are made up."""
import datetime as dt

import pytest

from finboard.core import mailclass
from finboard.core.parsers import parse_alert

NOW = dt.datetime(2026, 1, 15, 12, 0)


@pytest.mark.parametrize("sender,subject,body", [
    # unlisted bank, name glued into the domain
    ("alerts@acmebank.com", "Acme Credit Card Statement",
     "The bill for Acme Credit Card number **1234 has been generated. Minimum amount due: INR 0.00 Total Amount due: INR 0.00"),
    # fintech partner domain with no bank word: decided by content
    ("Zeta <global@update.zetamx.com>", "Your Acme Zeta Credit Card bill is generated",
     "Your credit card bill for the current billing cycle has been generated. Payment due by: 16-01-2026"),
    # unknown sender, generic debit alert
    ("noreply@notify.example-coop.in", "Transaction alert", "Rs. 450.00 debited from A/c XX9876 on 14-01-26 to VPA shop@upi"),
    # broker/registrar that is not on any list
    ("statements@newbroker-securities.in", "Contract note for 14-01-2026", "Please find attached."),
    # insurer
    ("policy@someinsurance.co.in", "Premium receipt", "Thank you"),
])
def test_finance_by_content_or_sender_words(sender, subject, body):
    assert mailclass.is_finance(sender, subject, body)


@pytest.mark.parametrize("sender,subject,body", [
    ("offers@airline.example.com", "Save up to Rs. 30,000* off on flights", "Book now"),
    ("no-reply@newsletter.travel.example", "Top price drops in Goa, selected for you!", "Hotels from Rs 999"),
    ("friend@example.org", "Dinner on Friday?", "Let's split the bill later"),
    # human conversations about money are yours to file, not ours
    ("hr@employer.example", "Re: Wrong EPF deductions", "Your EPF contribution of Rs. 1,800 for A/c XX1234 was debited twice"),
    ("Jane Doe <jane.doe@outlook.example>", "Order received", "Paid Rs. 500 via card ending 1234, amount debited"),
    # market newsletters mention amounts and funds but are not your money
    ("Markets <newsletter@marketsmail.example>", "Evening digest", "Rs 357 Cr bulk deal by a mutual fund; dividend declared"),
])
def test_not_finance(sender, subject, body):
    assert not mailclass.is_finance(sender, subject, body)


def test_header_decision_reads_body_only_when_needed():
    assert mailclass.decided_by_header("alerts@acmebank.com", "Hello") == "yes"
    assert mailclass.decided_by_header("x@zetamx.com", "Your card bill") == "body"
    assert mailclass.decided_by_header("friend@example.org", "Photos from the trip") == "no"


def test_config_lists():
    assert mailclass.is_finance("me@mycoop.example", "hi", "", extra=["mycoop.example"])
    assert not mailclass.is_finance("promo@acmebank.com", "Statement", "", ignore=["promo@acmebank.com"])


def test_glued_domain_bank_is_detected_for_parsing():
    assert mailclass.sender_institution("alerts@hdfcbank.net") == "HDFC"
    assert mailclass.sender_institution("Bank <alerts@dcbbank.com>") == "DCB Niyo"


def test_card_bill_generated_any_wording():
    out = parse_alert("alerts@kotakbank.example", "Kotak Credit Card Statement",
                      "<p>The bill for Credit Card number **5678 has been generated.</p><p><b>Minimum amount due:</b> INR 120.00<br>"
                      "<b>Total Amount due:</b> INR 2,400.50<br><b>Due Date:</b> 16-01-2026</p>", NOW)
    assert out == [{"kind": "card_statement", "bank": "Kotak", "last4": "5678", "amount": 2400.50, "ts": NOW.isoformat(),
                    "notice": "statement", "due_date": "2026-01-16", "min_due": 120.0}]


def test_card_bill_generated_subject_without_statement_word():
    out = parse_alert("cards@rblbank.example", "Your RBL Credit Card bill is generated",
                      "Card ending 4321. Total Due : Rs 999.00. Pay by 10-02-2026", NOW)
    assert out and out[0]["kind"] == "card_statement" and out[0]["last4"] == "4321" and out[0]["amount"] == 999.0


@pytest.mark.parametrize("sender,subject,body,account,amount,ref", [
    ("PayFast <hello@payfast.example>", "your credit card bill payment was successful",
     "Jane, here is your payment confirmation. Your credit card payment was successful Kotak Bank •••• 1234 payment details "
     "amount paid ₹7,774.05 payment date Jan 15, 2026 Payment Method: UPI UTR No.: AB12CD34EF56GH78", "Kotak CC xx1234", 7774.05,
     "AB12CD34EF56GH78"),
    ("noreply@wallet.example", "Payment received",
     "Payment of Rs. 1,000.00 towards your HDFC Bank Credit Card XX5678 was successful. Ref No: 9988776655", "HDFC CC xx5678",
     1000.0, "9988776655"),
])
def test_card_bill_paid_via_any_app(sender, subject, body, account, amount, ref):
    out = parse_alert(sender, subject, body, NOW)
    assert len(out) == 1
    r = out[0]
    assert (r["account"], r["direction"], r["amount"], r["ref"]) == (account, "credit", amount, ref)
    assert r["merchant"].startswith("Card payment via")


def test_app_payment_gives_way_to_issuer_alert(tmp_path, monkeypatch):
    from finboard.store import pipeline
    from finboard.store.store import capture, process
    con = pipeline.connect(tmp_path / "t.db")
    app = ("hello@payfast.example", "your credit card bill payment was successful",
           "Your credit card payment was successful Kotak Bank •••• 1234 amount paid ₹500.00 UTR No.: AB12CD34EF56GH78")
    issuer = ("alerts@kotakbank.example", "Payment received on your card",
              "Payment of INR 500.00 received on your Kotak Credit Card XX1234. Thank you.")
    for i, (sender, subject, body) in enumerate((app, issuer)):         # issuer reports it 2 minutes after the app
        capture(con, f"<m{i}@x>", "email", NOW + dt.timedelta(minutes=2 * i), sender, subject, body)
        process(con, f"<m{i}@x>", "email", NOW + dt.timedelta(minutes=2 * i), sender, subject, body)
    assert con.execute("SELECT COUNT(*) FROM txn_fact").fetchone()[0] == 2            # both observations are facts
    pipeline.resolve(con)
    rows = [r[0] for r in con.execute("SELECT merchant_raw FROM v_ledger WHERE account_key='card:kotak:1234'")]
    assert len(rows) == 1 and not rows[0].startswith("Card payment via")           # the issuer's row; the app confirms it
    assert con.execute("SELECT COUNT(*) FROM v_provenance WHERE role='confirmation'").fetchone()[0] == 1


@pytest.mark.parametrize("handle,body", [
    ("VM-ZETABK-S", "Statement generated for Zeta Credit Card no. ***1234. Total amt. due INR 2,000.00. Due date 16-01-2026."),
    ("AD-NEWBNK-T", "Payment of INR 500.00 has been received towards your Credit Card XX1234 on 01-01-26"),
    ("JM-SOMEMF", "Units allotted in folio no. 12345678 for SIP of Rs 1,000 on 05-01-26"),
    ("CP-COOPBK", "A/c XX9999 credited with Rs.25,000.00 on 01-01-26 by NEFT. Avl Bal Rs 30,000.00"),
])
def test_sms_finance_by_content(handle, body):
    assert mailclass.is_finance_sms(handle, body)


@pytest.mark.parametrize("handle,body", [
    ("+919800000000", "Sent you Rs 500 for dinner, A/c XX1234"),         # a person: never read
    ("AX-ACMEBK-S", "123456 is your OTP for a transaction of INR 500.00 on card XX1234. Do not share."),
    ("VM-SHOPPY", "Flat 50% off! Save up to Rs 2,000 on your next order"),
    ("VM-TELCOX", "Your data pack expires today. Recharge now."),
])
def test_sms_not_finance(handle, body):
    assert not mailclass.is_finance_sms(handle, body)


def test_unknown_sms_header_routes_to_bank_for_parsing():
    from finboard.sources.sms import _sender
    sender, body = _sender("VM-NEWCOB-S", "Rs 250.00 debited from Kotak A/c XX4321 on 05-01-26 to VPA shop@upi. Avl Bal Rs 1,000", None)
    out = parse_alert(sender, "", body, NOW)
    assert out and out[0]["account"].startswith("Kotak") and out[0]["amount"] == 250.0


@pytest.mark.parametrize("sender,body,fund,amount,units,nav", [
    ("<sms@jd-xyzamc.sms>", "Dear Investor,Your purchase request Dt 11/01/2026 for Rs. 1500.00 in scheme Example Active Fund - Direct Plan "
     "is processed @ NAV of Rs. 60.00 and 25.000 units are allotted in Folio: XXXX556 . Rgds", "Example Active Fund - Direct Plan", 1500.0, 25.0, 60.0),
    ("Acme <sms@ad-acmemf.sms>", "Dear Investor, Purchase transaction in Folio No. 12345678 in Scheme : Example Index Fund-Dir Gr for date "
     "10-Jan-2026 for amount of INR 1,000.00 at NAV of 10.00 is processed for number of units 100.000 - ACME", "Example Index Fund-Dir Gr", 1000.0, 100.0, 10.0),
])
def test_any_fund_house_sms_by_fields(sender, body, fund, amount, units, nav):
    from finboard.core.parsers import parse_invest
    r = parse_invest(sender, "", body, NOW)[0]
    assert (r["kind"], r["fund"], r["amount"], r["units"], r["nav"], r["type"]) == ("mf", fund, amount, units, nav, "Buy")


def test_exchange_value_summary_is_noise():
    from finboard.core.parsers import parse_invest
    assert parse_invest("<sms@xx-exch.sms>", "", "BSE Trade Confirmation Client Code AB1234 - EQ Value Rs 100.00 - Dated 09-01-2026", NOW) == [{"kind": "noise"}]


@pytest.mark.parametrize("text,terms", [
    ("Statement Date: 01-01-2026 Total Amount Due: Rs 5,000.00 Minimum Amount Due: Rs 250.00 Payment Due Date: 20-01-2026 "
     "Credit Limit: Rs 1,00,000", {"statement_date": "2026-01-01", "min_due": 250.0, "due_date": "2026-01-20", "credit_limit": 100000.0}),
    ("Statement generated for Acme Credit Card no. ***1234. Total amt. due INR 900.00; Min. amt. due 45.00. Due date 16-01-2026.",
     {"due_date": "2026-01-16", "min_due": 45.0}),
    ("Bill generated on: 01-01-2026 Payment due by: 16-01-2026", {"statement_date": "2026-01-01", "due_date": "2026-01-16"}),
])
def test_statement_terms_any_issuer(text, terms):
    from finboard.core.parsers.banking import statement_terms
    got = statement_terms(text, NOW)
    assert all(got.get(k) == v for k, v in terms.items()), got


@pytest.mark.parametrize("subject,text,kind", [
    ("", "Your Acme Credit Card XX1234 bill due by 03 January, 2026 Total Due: INR 500.00 Min Due: INR 50.00", "reminder"),
    ("", "Acme Bank Credit Card XX1234 Statement is sent to j***@example.com. Total of Rs 500.00 is due by 02-JAN-26.", "statement"),
    ("", "The eStatement for your Acme Credit Card XX1234 is here https://x.example", "statement"),
    ("Reminder: payment due", "Your card bill of Rs 500 is due on 03-01-2026. Pay now.", "reminder"),
])
def test_card_notice_kind(subject, text, kind):
    from finboard.core.parsers.banking import notice_kind
    assert notice_kind(subject, text) == kind


def test_statement_terms_table_layout():
    from finboard.core.parsers.banking import statement_terms
    text = ("Dear Customer, Please find enclosed your credit card statement for JANUARY 2026. Total Amount Due INR "
            "Minimum Amount Due (INR) Payment Due Date (DD-MM-YYYY) 5,000.05 Dr 156 Dr 30/01/2026 How do I access")
    got = statement_terms(text, NOW)
    assert got["due_date"] == "2026-01-30" and got["min_due"] == 156.0
