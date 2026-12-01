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
    assert out == [{"kind": "card_statement", "bank": "Kotak", "last4": "5678", "amount": 2400.50, "ts": NOW.isoformat()}]


def test_card_bill_generated_subject_without_statement_word():
    out = parse_alert("cards@rblbank.example", "Your RBL Credit Card bill is generated",
                      "Card ending 4321. Total Due : Rs 999.00. Pay by 10-02-2026", NOW)
    assert out and out[0]["kind"] == "card_statement" and out[0]["last4"] == "4321" and out[0]["amount"] == 999.0
