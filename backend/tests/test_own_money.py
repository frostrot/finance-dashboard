"""Own money moving between your accounts or to an investing platform is neither spending nor income; duplicate alerts
merge only on evidence (synthetic data only). Ported from PR #2 with its review fixes."""
import datetime as dt
import json

import pytest

from finboard.store import pipeline, store


@pytest.fixture
def con(tmp_path, monkeypatch):
    from finboard.core import config
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"primary_accounts": {"HDFC": "1234"}, "category_rules": [], "self_patterns": ["^JANE DOE"],
                               "accounts": {"owners": {"bank:sbi:7777": "family"}}}))
    monkeypatch.setattr(config, "CONFIG", cfg)
    c = pipeline.connect(tmp_path / "t.db")
    yield c
    c.close()


N = [0]


def alert(con, account, direction, amount, merchant, ts, core=None, channel="sms", balance=None, ref=None):
    N[0] += 1
    rid = f"sms:own-{N[0]}" if channel == "sms" else f"<own{N[0]}@example.com>"
    store.capture(con, rid, channel, dt.datetime.fromisoformat(ts), "alerts@example.com", "" if channel == "sms" else "Alert", f"synthetic {N[0]}")
    raw = con.execute("SELECT id FROM raw_message WHERE ref=?", (rid,)).fetchone()[0]
    store.store(con, {"kind": "txn", "ts": ts, "account": account, "account_type": "bank", "direction": direction, "amount": amount,
                      "merchant": merchant, "core": core if core is not None else (merchant or ""), "ref": ref, "balance_after": balance}, raw, channel)


def mail(con, sender, subject, body="", when="2026-10-28T12:00:00"):
    N[0] += 1
    store.capture(con, f"<dep{N[0]}@example.com>", "email", dt.datetime.fromisoformat(when), sender, subject, body or f"notice {N[0]}")


def rows(con):
    return [(r["account"], r["direction"], r["amount_p"] // 100, r["kind"], r["internal"])
            for r in con.execute("SELECT * FROM v_ledger ORDER BY ts, id")]


# ---------------------------------------------------------------- own-account transfers nobody labelled
def test_unnamed_debit_and_credit_between_own_accounts_are_a_transfer(con):
    alert(con, "HDFC Bank xx1234", "debit", 100000, "", "2026-11-27T00:00:18", core="debited INR 1,00,000.00")
    alert(con, "Kotak Bank xx9999", "credit", 100000, "", "2026-11-26T00:00:23", core="credited INR 1,00,000.00")   # bank clock a day off
    pipeline.resolve(con)
    link = con.execute("SELECT rule FROM link WHERE kind='own_transfer'").fetchall()
    assert len(link) == 1 and link[0][0].startswith("unnamed")
    assert [r[4] for r in rows(con)] == [1, 1]


def test_family_accounts_people_and_merchants_are_never_own_transfers(con):
    alert(con, "SBI Bank xx7777", "debit", 20000, "", "2026-11-01T10:00:00", core="debited INR 20,000")            # family account
    alert(con, "HDFC Bank xx1234", "credit", 20000, "", "2026-11-01T10:02:00", core="credited INR 20,000")
    alert(con, "HDFC Bank xx1234", "debit", 2000, "FRIEND ONE", "2026-11-03T10:00:00", core="IMPS FRIEND ONE")     # paid one friend
    alert(con, "Kotak Bank xx9999", "credit", 2000, "FRIEND TWO", "2026-11-04T09:00:00", core="IMPS FRIEND TWO")   # paid by another
    alert(con, "HDFC Bank xx1234", "debit", 5000, "BIGBASKET", "2026-11-05T10:00:00", core="UPI BIGBASKET grocery")
    alert(con, "Kotak Bank xx9999", "credit", 5000, "", "2026-11-05T11:00:00", core="credited INR 5,000")
    pipeline.resolve(con)
    assert con.execute("SELECT COUNT(*) FROM link WHERE kind='own_transfer'").fetchone()[0] == 0


def test_each_credit_pairs_with_one_debit_only(con):
    alert(con, "HDFC Bank xx1234", "debit", 50000, "", "2026-11-01T10:00:00", core="debited INR 50,000 a")
    alert(con, "HDFC Bank xx1234", "debit", 50000, "", "2026-11-01T10:05:00", core="debited INR 50,000 b")
    alert(con, "Kotak Bank xx9999", "credit", 50000, "", "2026-11-01T10:01:00", core="credited INR 50,000")
    pipeline.resolve(con)
    assert con.execute("SELECT COUNT(*) FROM link WHERE kind='own_transfer'").fetchone()[0] == 1


# ---------------------------------------------------------------- deposits into an investing platform
def test_one_deposit_notice_claims_one_debit_only(con):
    alert(con, "HDFC Bank xx1234", "debit", 50000, "", "2026-10-27T09:00:00", core="debited INR 50,000 x")
    alert(con, "Kotak Bank xx9999", "debit", 49997, "", "2026-10-28T11:10:00", core="debited INR 49,997")        # the funding debit
    alert(con, "HDFC Bank xx1234", "debit", 50200, "", "2026-10-30T18:00:00", core="debited INR 50,200")
    alert(con, "HDFC Bank xx1234", "debit", 50000, "FRIEND", "2026-10-28T11:30:00", core="IMPS FRIEND")         # a person: never
    mail(con, "alerts@acmebroking.com", "Rs 50,000 deposit on hold")                                           # two notices,
    mail(con, "alerts@acmebroking.com", "Deposit of Rs 50,000 is being processed", when="2026-10-29T09:00:00")  # one deposit
    out = pipeline.resolve(con)
    assert out["broker_deposits"] == 1
    assert [(a, amt, k) for a, d, amt, k, i in rows(con) if k == "investment"] == [("Kotak Bank xx9999", 49997, "investment")]


def test_two_real_deposits_claim_two_debits(con):
    alert(con, "HDFC Bank xx1234", "debit", 10000, "", "2026-10-01T10:00:00", core="debited INR 10,000 a")
    alert(con, "HDFC Bank xx1234", "debit", 10000, "", "2026-10-20T10:00:00", core="debited INR 10,000 b")
    mail(con, "Acme Securities <no-reply@acme.example>", "Deposit of INR 10,000 successful", when="2026-10-01T11:00:00")
    mail(con, "Acme Securities <no-reply@acme.example>", "Deposit of INR 10,000 successful", when="2026-10-20T11:00:00")
    assert pipeline.resolve(con)["broker_deposits"] == 2


def test_failed_deposits_and_bank_deposit_mails_claim_nothing(con):
    alert(con, "HDFC Bank xx1234", "debit", 50000, "", "2026-10-28T11:10:00", core="debited INR 50,000")
    mail(con, "noreply@acmebroking.com", "Deposit of Rs 50,000 failed, amount will be refunded")
    mail(con, "alerts@zetabank.com", "Cash deposit of Rs 50,000 in your account")
    mail(con, "alerts@zetabank.com", "Rs 50,000 deposit received", "credited to your savings account")       # a bank, not a broker
    mail(con, "hello@shop.example", "Your Rs 50,000 deposit", "thanks for your order")                     # no investing account
    assert pipeline.resolve(con)["broker_deposits"] == 0
    assert rows(con)[0][3] == "spend"


def test_unlisted_platform_is_recognised_by_content(con):
    alert(con, "HDFC Bank xx1234", "debit", 25000, "", "2026-10-28T11:10:00", core="debited INR 25,000")
    mail(con, "support@newapp.example", "Rs 25,000 deposit on hold", "Your US Stocks account will be funded once the transfer clears.")
    assert pipeline.resolve(con)["broker_deposits"] == 1


def test_deposit_reclassification_is_rederived_each_resolve(con):
    alert(con, "HDFC Bank xx1234", "debit", 25000, "", "2026-10-28T11:10:00", core="debited INR 25,000")
    mail(con, "noreply@acmebroking.com", "Rs 25,000 deposit on hold")
    pipeline.resolve(con)
    pipeline.resolve(con)
    assert rows(con)[0][3] == "investment"


# ---------------------------------------------------------------- duplicate alerts merge only on evidence
def test_two_texts_for_one_debit_are_one_row_and_the_balance_is_kept(con):
    alert(con, "HDFC Bank xx1234", "debit", 150000, "", "2026-11-27T00:07:00", core="debited INR 1,50,000.00 to ACME")
    alert(con, "HDFC Bank xx1234", "debit", 150000, "", "2026-11-27T00:07:00", core="debited INR 1,50,000.00. New Bal INR 35,163.22", balance=35163.22)
    alert(con, "HDFC Bank xx1234", "debit", 150000, "", "2026-11-27T01:30:00", core="email copy", channel="email", balance=35163.22)  # 83 min, same balance
    pipeline.resolve(con)
    r = con.execute("SELECT COUNT(*), MAX(balance_after_p) FROM txn").fetchone()
    assert tuple(r) == (1, 3516322)


def test_same_amount_payments_are_not_merged_without_evidence(con):
    alert(con, "HDFC Bank xx1234", "debit", 500, "", "2026-11-27T10:00:00", core="debited INR 500 at 10:00")
    alert(con, "HDFC Bank xx1234", "debit", 500, "", "2026-11-27T12:30:00", core="debited INR 500 at 12:30", channel="email")  # no balance
    alert(con, "HDFC Bank xx1234", "debit", 500, "", "2026-11-27T13:05:00", core="debited INR 500 at CAFE ONE")
    alert(con, "HDFC Bank xx1234", "debit", 500, "", "2026-11-27T13:05:00", core="debited INR 500 at CAFE TWO")               # same minute
    alert(con, "HDFC Bank xx1234", "debit", 500, "", "2026-11-27T15:00:00", core="debited INR 500. Bal 9,000", balance=9000)
    alert(con, "HDFC Bank xx1234", "debit", 500, "", "2026-11-27T16:30:00", core="debited INR 500. Bal 8,500", channel="email", balance=8500)
    pipeline.resolve(con)
    assert con.execute("SELECT COUNT(*) FROM txn").fetchone()[0] == 6


def test_identical_batch_debit_texts_are_two_payments(con):
    """Two SIPs of one amount cleared in one batch: the bank sends the same text twice, stamped to the same second."""
    for _ in range(2):
        alert(con, "HDFC Bank xx1234", "debit", 20000, "", "2025-11-23T08:04:03", core="Debit INR 20000.00 ACH-DR-CLEARING CORP")
    pipeline.resolve(con)
    assert con.execute("SELECT COUNT(*) FROM txn WHERE origin='alert'").fetchone()[0] == 2


def test_identical_lines_in_one_mail_are_two_purchases(con):
    """One allotment mail listing the same fund, amount and units twice = two orders; reprocessing adds nothing."""
    rec = {"kind": "mf", "date": "2026-11-02", "fund": "EXAMPLE INDEX FUND - DIRECT PLAN", "units": 10.0, "amount": 1000.0,
           "nav": 100.0, "type": "Buy", "platform": "Example", "plan": "Direct"}
    body = "x"
    store.capture(con, "<allot@example.com>", "email", dt.datetime(2026, 11, 2, 12), "noreply@example.com", "Allotment", body)
    raw = con.execute("SELECT id FROM raw_message WHERE ref='<allot@example.com>'").fetchone()[0]
    for _ in range(2):                                  # the same message processed twice
        for n in range(2):
            store.store(con, {**rec, "_nth": n}, raw, "email")
    assert con.execute("SELECT COUNT(*) FROM evidence WHERE raw_message_id=?", (raw,)).fetchone()[0] == 2


def test_broker_wallet_top_up_is_not_a_fund_purchase(con):
    """'Rs X added to your <broker> account' explains the debit to the broker: it must not wait as an MF flow."""
    alert(con, "HDFC Bank xx1234", "debit", 250, "ACME BROKING LTD", "2026-11-02T21:49:00", core="UPI ACME BROKING LTD")
    mail(con, "Acme Broking <no-reply@acmebroking.example>", "₹250.00 added to your Acme account",
         "₹250.00 has been deposited to Acme equity from account 1234 through UPI", when="2026-11-02T21:49:30")
    con.execute("UPDATE txn SET kind='investment'")
    from finboard.store import cash
    assert cash.deposit_notices(con)[0][0] == 25000


def test_one_sms_absorbs_only_one_of_two_identical_mail_lines(con):
    """An AMC SMS for one order and a platform mail listing two identical orders = two purchases, not one."""
    def msg(ref, when):
        store.capture(con, ref, "email", dt.datetime.fromisoformat(when), "noreply@example.com", "Allotment", ref)
        return con.execute("SELECT id FROM raw_message WHERE ref=?", (ref,)).fetchone()[0]
    rec = {"kind": "mf", "fund": "EXAMPLE INDEX FUND - DIRECT PLAN", "amount": 1000.0, "type": "Buy", "plan": "Direct", "platform": "X"}
    sms = msg("<sms1@example.com>", "2026-11-02T08:00:00")
    store.store(con, {**rec, "date": "2026-11-02", "units": None, "nav": None}, sms, "sms")
    mail_ = msg("<mail1@example.com>", "2026-11-03T08:00:00")
    for n in range(2):
        store.store(con, {**rec, "date": "2026-11-03", "units": 10.0, "nav": 100.0, "_nth": n}, mail_, "email")
    from finboard.store import invest
    invest.evidence(con)
    st = [r[0] for r in con.execute("SELECT status FROM evidence ORDER BY id")]
    assert st.count("duplicate") == 1 and len(st) == 3
