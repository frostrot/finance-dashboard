"""v3 schema: linking, provenance, deterministic ids, idempotent rebuild, invariants (synthetic data only)."""
import datetime as dt
import json
import sqlite3
import threading

import pytest

from finboard.store import documents, pipeline, store


@pytest.fixture
def con(tmp_path, monkeypatch):
    from finboard.core import config
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"primary_accounts": {"HDFC": "1234"}, "category_rules": [], "self_patterns": ["^JANE DOE"],
                               "accounts": {"owners": {"bank:sbi:7777": "family"},
                                            "confirmed": ["card:icici:5678", "bank:kotak:9999", "card:axis:2222"]}}))
    monkeypatch.setattr(config, "CONFIG", cfg)
    c = pipeline.connect(tmp_path / "v3.db")
    yield c
    c.close()


N = [0]


def alert(con, account, direction, amount, merchant, ts, ref=None, core="", channel="sms", account_type=None, received=None):
    N[0] += 1
    rid = f"sms:test-{N[0]}" if channel == "sms" else f"<m{N[0]}@example.com>"
    store.capture(con, rid, channel, dt.datetime.fromisoformat(received or ts), "alerts@example.com", "" if channel == "sms" else "Alert", "synthetic")
    raw = con.execute("SELECT id FROM raw_message WHERE ref=?", (rid,)).fetchone()[0]
    store.store(con, {"kind": "txn", "ts": ts, "account": account, "account_type": account_type or ("card" if " CC " in account else "bank"),
                      "direction": direction, "amount": amount, "merchant": merchant, "core": core or merchant, "ref": ref},
                raw, channel)
    return rid


def test_card_payment_notice_by_mail_and_text_minutes_apart_is_one_payment(con):
    """A card's payment acknowledgement arrives by e-mail and by SMS minutes apart, with no balance on either: one
    payment. Two real payments of one amount on one day have a notice of each kind each, and stay two."""
    alert(con, "Example Bank CC xx4321", "credit", 7000, "Card payment", "2026-01-05T16:24:00", channel="email")
    alert(con, "Example Bank CC xx4321", "credit", 7000, "Card payment", "2026-01-05T16:30:00", channel="sms")
    alert(con, "Example Bank CC xx4321", "credit", 900, "Card payment", "2026-01-06T09:00:00", channel="email")
    alert(con, "Example Bank CC xx4321", "credit", 900, "Card payment", "2026-01-06T09:06:00", channel="sms")
    alert(con, "Example Bank CC xx4321", "credit", 900, "Card payment", "2026-01-06T12:00:00", channel="email")
    alert(con, "Example Bank CC xx4321", "credit", 900, "Card payment", "2026-01-06T12:05:00", channel="sms")
    pipeline.resolve(con)
    amounts = sorted(r["amount_p"] for r in ledger(con).values())
    assert amounts == [90000, 90000, 700000]


def test_identical_text_resent_minutes_later_is_one_charge_only_when_it_quotes_a_running_figure(con):
    """A bank re-sends a card text two minutes later, word for word, with the same available limit: one charge. Two
    word-for-word texts that quote no running figure (a batch of equal debits) stay two."""
    def sms(i, ts, body, amount, account):
        store.capture(con, f"sms:resend-{i}", "sms", dt.datetime.fromisoformat(ts), "alerts@example.com", "", body)
        raw = con.execute("SELECT id FROM raw_message WHERE ref=?", (f"sms:resend-{i}",)).fetchone()[0]
        store.store(con, {"kind": "txn", "ts": ts, "account": account, "account_type": "card" if " CC " in account else "bank",
                          "direction": "debit", "amount": amount, "merchant": "SHOP", "core": "SHOP"}, raw, "sms")
    card = "Rs 999.00 spent on Example Bank Card XX4321 on 08-Mar-26 at SHOP. Avl Lmt: Rs 2,00,000.00."
    sms(1, "2026-03-08T18:11:17", card + " Details: example.in/ar/AbCdE", 999, "Example Bank CC xx4321")
    sms(2, "2026-03-08T18:13:16", card + " Details: example.in/ar/FgHiJk", 999, "Example Bank CC xx4321")
    batch = "Rs 500.00 debited from a/c XX8888 towards EXAMPLE CLEARING."
    sms(3, "2026-03-09T10:00:00", batch, 500, "Example Bank xx8888")
    sms(4, "2026-03-09T10:02:00", batch, 500, "Example Bank xx8888")
    pipeline.resolve(con)
    assert sorted(r["amount_p"] for r in ledger(con).values()) == [50000, 50000, 99900]


def ledger(con):
    return {r["uid"]: dict(r) for r in con.execute("SELECT * FROM v_ledger")}


def test_sms_and_email_of_one_payment_are_one_row_with_two_sources(con):
    alert(con, "HDFC Bank xx1234", "debit", 500, "SHOP NAME", "2026-01-05T10:00:00", ref="600000000001", channel="sms")
    alert(con, "HDFC Bank xx1234", "debit", 500, "SHOP NAME", "2026-01-05T10:00:30", ref="600000000001", channel="email")
    pipeline.resolve(con)
    rows = list(ledger(con).values())
    assert len(rows) == 1 and rows[0]["amount_p"] == 50000 and rows[0]["sources"] == 2
    roles = sorted(r["role"] for r in con.execute("SELECT role FROM v_provenance WHERE entity='txn'"))
    assert roles == ["duplicate", "primary"]


def test_each_sms_joins_its_own_email_when_one_amount_is_debited_seconds_apart(con):
    # three auto-debits of one amount within a minute; the e-mails arrive first, the texts half an hour later
    times = ("2026-01-05T07:28:57", "2026-01-05T07:29:03", "2026-01-05T07:29:23")
    for t in times:
        alert(con, "Acme Bank xx1234", "debit", 40000, "BROKER LTD", t, channel="email")
    for t in times:
        alert(con, "Acme Bank xx1234", "debit", 40000, "BROKER LTD", t, channel="sms", received="2026-01-05T08:06:40")
    pipeline.resolve(con)
    rows = sorted(ledger(con).values(), key=lambda r: r["ts"])
    assert [r["ts"] for r in rows] == list(times)
    assert [r["sources"] for r in rows] == [2, 2, 2]


def test_card_payment_settlement_links_bank_debit_to_card_credit(con):
    alert(con, "HDFC Bank xx1234", "debit", 12000, "CREDIT CARD PAYMENT XX5678", "2026-02-01T09:00:00", core="credit card payment XX5678")
    alert(con, "ICICI CC xx5678", "credit", 12000, "Payment received", "2026-02-02T11:00:00", core="payment received")
    alert(con, "ICICI CC xx5678", "debit", 3000, "SOME STORE", "2026-02-03T11:00:00")
    pipeline.resolve(con)
    link = con.execute("SELECT * FROM v_links WHERE kind='card_settlement'").fetchall()
    assert len(link) == 1
    led = {r["account"]: r for r in ledger(con).values() if r["kind"] == "card_payment"}
    assert led["HDFC Bank xx1234"]["internal"] == 1 and led["ICICI CC xx5678"]["internal"] == 1
    assert con.execute("SELECT COUNT(*) FROM v_spending").fetchone()[0] == 1          # the purchase only


def test_card_debit_is_never_a_card_payment(con):
    alert(con, "Axis CC xx2222", "debit", 999, "CRED PAY UPI", "2026-02-03T11:00:00", core="paid via CRED UPI")
    pipeline.resolve(con)
    assert con.execute("SELECT kind FROM txn").fetchone()[0] == "spend"
    assert con.execute("SELECT COUNT(*) FROM v_kind_violations").fetchone()[0] == 0


def test_own_account_transfer_by_network_reference(con):
    alert(con, "HDFC Bank xx1234", "debit", 25000, "JANE DOE", "2026-03-01T10:00:00", ref="UTRAB123456789", core="NEFT JANE DOE")
    alert(con, "Kotak Bank xx9999", "credit", 25000, "JANE DOE", "2026-03-01T10:05:00", ref="UTRAB123456789", core="NEFT JANE DOE")
    pipeline.resolve(con)
    l = con.execute("SELECT * FROM link WHERE kind='own_transfer'").fetchall()
    assert len(l) == 1 and l[0]["rule"] == "same reference"
    assert con.execute("SELECT COUNT(*) FROM v_ledger WHERE internal=1").fetchone()[0] == 2


def test_transfer_to_family_account_is_family_support(con):
    alert(con, "HDFC Bank xx1234", "debit", 5000, "SOMEONE", "2026-03-01T10:00:00", core="IMPS SOMEONE")
    alert(con, "SBI Bank xx7777", "credit", 5000, "JANE DOE", "2026-03-01T10:05:00", core="IMPS")
    pipeline.resolve(con)
    row = con.execute("SELECT kind, category, link_kind FROM v_ledger WHERE account='HDFC Bank xx1234'").fetchone()
    assert tuple(row) == ("spend", "Family support", "family_transfer")
    assert con.execute("SELECT included FROM account WHERE key LIKE 'bank:sbi:%'").fetchone()[0] == 0


def test_bank_debit_funds_the_trade_from_a_tradebook(con):
    alert(con, "HDFC Bank xx1234", "debit", 10000, "INDIAN CLEARING CORP", "2026-04-02T09:00:00", core="ACH D- INDIAN CLEARING CORP")
    from finboard.store import authority
    authority.save(con, "tb.csv", "tradebook", [{"asset": "FUND A", "cls": "Mutual Funds", "date": "2026-04-03", "side": "buy",
                                                 "units": 100.0, "price": 100.0, "platform": "Example Broker"}])
    pipeline.resolve(con)
    l = con.execute("SELECT * FROM v_links WHERE kind='investment_funding'").fetchall()
    assert len(l) == 1 and l[0]["instrument"] == "FUND A"
    t = con.execute("SELECT * FROM v_trades").fetchone()
    assert t["funded_by_txn_id"] == l[0]["txn_id"] and t["platform"] == "Example Broker"
    assert con.execute("SELECT source_kind FROM v_provenance WHERE entity='trade'").fetchone()[0] == "document"


def test_registrar_statement_is_exact_and_provenance_is_rows_not_strings(con):
    from finboard.store import authority
    seed(con, [("2026-01-05", "FUND A", "SIP", 100.0, 50, "Mutual Funds"), ("2026-02-05", "FUND A", "SIP", 99.0, 50, "Mutual Funds")])
    authority.save(con, "cas1", "cas_mf", [{"asset": "FUND A", "cls": "Mutual Funds", "date": "2026-01-06", "side": "buy", "units": 100.25, "price": 49.88}],
                   "2026-01-01", "2026-03-31", assets=["FUND A"])
    for _ in range(3):
        pipeline.resolve(con)
    rows = con.execute("SELECT date, units, origin FROM trade").fetchall()
    assert [tuple(r) for r in rows] == [("2026-01-06", 100.25, "alert")]
    roles = sorted(r[0] for r in con.execute("SELECT role FROM trade_source"))
    assert roles == ["corrected", "created"]                                   # no growing source strings


def test_partial_refunds_many_to_one(con):
    alert(con, "Axis CC xx2222", "debit", 1000, "MARKETPLACE", "2026-05-01T10:00:00")
    alert(con, "Axis CC xx2222", "credit", 300, "MARKETPLACE", "2026-05-03T10:00:00", core="MARKETPLACE refund")
    alert(con, "Axis CC xx2222", "credit", 200, "MARKETPLACE", "2026-05-04T10:00:00", core="MARKETPLACE refund")
    pipeline.resolve(con)
    assert con.execute("SELECT COUNT(*) FROM link WHERE kind='refund'").fetchone()[0] == 2
    assert con.execute("SELECT refunded_p FROM v_ledger WHERE direction='debit'").fetchone()[0] == 50000


def test_resolve_and_rebuild_are_idempotent(con):
    alert(con, "HDFC Bank xx1234", "debit", 500, "SHOP", "2026-01-05T10:00:00", ref="600000000001")
    alert(con, "HDFC Bank xx1234", "debit", 12000, "CREDIT CARD PAYMENT", "2026-02-01T09:00:00", core="credit card payment")
    alert(con, "ICICI CC xx5678", "credit", 12000, "Payment received", "2026-02-02T11:00:00", core="payment received")
    documents.save(con, "bank_statement", "stmt.pdf", {"account": "HDFC Bank xx1234", "rows": [
        {"date": "2026-01-05", "desc": "UPI/600000000001/SHOP", "amount": 500, "direction": "debit", "balance": 9500},
        {"date": "2026-01-06", "desc": "NEFT SALARY EMPLOYER", "amount": 1000, "direction": "credit", "balance": 10500}]},
        "2026-01-01", "2026-01-31", account="HDFC Bank xx1234")
    pipeline.resolve(con)
    assert con.execute("SELECT COUNT(*) FROM txn").fetchone()[0] == 4                  # statement line added, alert confirmed
    a = pipeline.fingerprint(con)
    pipeline.resolve(con)
    assert pipeline.fingerprint(con) == a
    pipeline.rebuild(con)              # these synthetic alerts have no parseable body: only the statement survives
    b = pipeline.fingerprint(con)
    pipeline.rebuild(con)
    assert pipeline.fingerprint(con) == b


SMS = "Debit INR 500.00 Axis Bank A/c XX9999 05-01-26 10:00:00 UPI/P2M/600000000001/SHOP NAME Not you? SMS BLOCKALL"
MAIL = "INR 500.00 has been debited from A/c no. XX9999 on 05-01-26 at 10:00:30 IST. Info- UPI/P2M/600000000001/SHOP NAME/Axis Bank/UPI."


def test_rebuild_from_raw_messages_reproduces_the_ledger(con):
    when = dt.datetime(2026, 1, 5, 10, 0)
    for ref, ch, body in (("sms:guid-1", "sms", SMS), ("<m1@example.com>", "email", MAIL)):
        assert store.capture(con, ref, ch, when, "alerts@axisbank.com", "" if ch == "sms" else "Debit alert", body)
        store.process(con, ref, ch, when, "alerts@axisbank.com", "" if ch == "sms" else "Debit alert", body)
    assert not store.capture(con, "sms:guid-1", "sms", when, "alerts@axisbank.com", "", SMS)
    pipeline.resolve(con)
    before = [tuple(r) for r in con.execute("SELECT uid, amount_p, ref FROM txn")]
    assert len(before) == 1 and before[0][1:] == (50000, "600000000001")
    pipeline.rebuild(con)
    pipeline.rebuild(con)
    assert [tuple(r) for r in con.execute("SELECT uid, amount_p, ref FROM txn")] == before


def test_one_new_message_changes_no_other_uid(con):
    for i in range(5):
        alert(con, "HDFC Bank xx1234", "debit", 100 + i, f"SHOP {i}", f"2026-01-0{i + 1}T10:00:00")
    pipeline.resolve(con)
    before = {r[0]: tuple(r) for r in con.execute("SELECT uid, id, amount_p FROM txn")}
    alert(con, "HDFC Bank xx1234", "debit", 100, "SHOP 0", "2026-01-01T09:00:00")       # same amount, earlier, other message
    pipeline.resolve(con)
    after = {r[0]: tuple(r) for r in con.execute("SELECT uid, id, amount_p FROM txn")}
    assert all(after.get(u) == v for u, v in before.items()) and len(after) == len(before) + 1


def test_a_second_link_for_the_same_row_raises(con):
    alert(con, "HDFC Bank xx1234", "debit", 12000, "CREDIT CARD PAYMENT", "2026-02-01T09:00:00", core="credit card payment")
    alert(con, "ICICI CC xx5678", "credit", 12000, "Payment received", "2026-02-02T11:00:00", core="payment received")
    pipeline.resolve(con)
    l = con.execute("SELECT * FROM link").fetchone()
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("INSERT INTO link(kind, txn_id, other_txn_id) VALUES('card_settlement', ?, ?)", (l["txn_id"], l["other_txn_id"]))


def test_default_taxonomy_seeds_cleanly(con):
    from finboard.store import schema
    schema.seed_categories(con)
    groups = con.execute("SELECT COUNT(*) FROM category WHERE parent_id IS NULL").fetchone()[0]
    assert groups == len(schema.GROUPS)
    both = con.execute("""SELECT COUNT(*) FROM category g JOIN category c ON c.parent_id = g.id AND c.name = g.name""").fetchone()[0]
    assert both >= 2                                   # "Other income" and "Refunds" exist as a group and as a category
    assert con.execute("SELECT essential FROM category WHERE name='Essentials'").fetchone()[0] == 1
    alert(con, "HDFC Bank xx1234", "debit", 2000, "BIGBASKET", "2026-01-05T10:00:00")
    pipeline.resolve(con)
    r = con.execute("SELECT category, category_group, essential FROM v_ledger").fetchone()
    assert tuple(r) == ("Groceries", "Essentials", 1)


def test_reader_never_sees_a_half_resolved_ledger(con, tmp_path, monkeypatch):
    for i in range(3):
        alert(con, "HDFC Bank xx1234", "debit", 100 + i, f"SHOP {i}", f"2026-01-0{i + 1}T10:00:00")
    pipeline.resolve(con)
    reader = sqlite3.connect(str(tmp_path / "v3.db"), check_same_thread=False)
    total = lambda: reader.execute("SELECT COUNT(*), COALESCE(SUM(amount_p),0) FROM txn").fetchone()
    before = total()
    seen = []
    from finboard.store import links
    real = links.build

    def spy(c):
        t = threading.Thread(target=lambda: seen.append(total()))      # another connection, mid-resolve
        t.start()
        t.join()
        return real(c)
    monkeypatch.setattr(links, "build", spy)
    alert(con, "HDFC Bank xx1234", "debit", 999, "NEW SHOP", "2026-01-09T10:00:00")
    pipeline.resolve(con)
    assert seen == [before]                                                     # the old ledger, not a torn one
    assert total() == (before[0] + 1, before[1] + 99900)
    assert pipeline.ledger_version(con) == 2


def notice(con, card, received, notice_kind, due=None, total=None, stmt=None, minimum=None, revised=False):
    N[0] += 1
    rid = f"sms:notice-{N[0]}"
    store.capture(con, rid, "sms", dt.datetime.fromisoformat(received + "T09:00:00"), "issuer", "", "synthetic")
    raw = con.execute("SELECT id FROM raw_message WHERE ref=?", (rid,)).fetchone()[0]
    store.store(con, {"kind": "card_statement", "bank": "ICICI", "last4": card, "ts": received + "T09:00:00", "amount": total,
                      "notice": notice_kind, "due_date": due, "statement_date": stmt, "min_due": minimum, "revised": revised}, raw, "sms")


def _card(con, today):
    from finboard.analytics.accounts import accounts
    return next(a for a in accounts(con, today=today) if a["account_key"] == "card:icici:5678")


def test_credits_settle_the_bill_first_and_a_revised_due_replaces_the_printed_total(con):
    """Outstanding = total due + spend - every credit since the statement. Credits settle the bill first; when the card
    restates the bill ("Remaining Amount of INR 800 is due"), billed = that figure - credits after it."""
    notice(con, "5678", "2026-03-13", "statement", due="2026-04-01", total=5000, stmt="2026-03-12")
    alert(con, "ICICI CC xx5678", "debit", 1000, "SHOP NAME", "2026-03-15T10:00:00")
    alert(con, "ICICI CC xx5678", "credit", 300, "SHOP NAME", "2026-03-25T10:00:00", core="refund")
    alert(con, "ICICI CC xx5678", "credit", 600, "Card payment", "2026-03-28T10:00:00", core="credit card payment received")
    pipeline.resolve(con)
    c = _card(con, dt.date(2026, 3, 30))
    assert (c["billed"], c["unbilled"], c["balance"]) == (4100, 1000, 5100)          # the refund settles the bill too
    notice(con, "5678", "2026-03-20", "reminder", due="2026-04-01", total=800, revised=True)
    notice(con, "5678", "2026-03-29", "reminder", due="2026-04-01", total=5000)        # a plain reminder never revises
    pipeline.resolve(con)
    c = _card(con, dt.date(2026, 3, 30))
    assert (c["billed"], c["unbilled"], c["balance"], c["cycle_status"]) == (0, 5100, 5100, "paid")
    cyc = con.execute("SELECT total_due_p, revised_due_p, revised_at FROM v_card_cycles").fetchone()
    assert tuple(cyc) == (500000, 80000, "2026-03-20T09:00:00")


def test_undated_revised_due_joins_the_latest_cycle_and_never_starts_one(con):
    notice(con, "5678", "2026-03-13", "statement", due="2026-04-01", total=2000, stmt="2026-03-12")
    alert(con, "ICICI CC xx5678", "debit", 700, "SHOP NAME", "2026-04-02T10:00:00")
    notice(con, "5678", "2026-04-05", "reminder", total=0, revised=True)              # "Revised total due Rs 0"
    pipeline.resolve(con)
    assert con.execute("SELECT COUNT(*), MAX(revised_due_p) FROM card_cycle").fetchone()[:] == (1, 0)
    c = _card(con, dt.date(2026, 4, 6))
    # the restatement moves dues between billed and unbilled; it never lowers what is owed on a guess (no credit was seen)
    assert (c["billed"], c["unbilled"]) == (0, 2700)


def test_statement_and_reminders_are_one_card_cycle(con):
    notice(con, "5678", "2026-03-13", "statement", due="2026-04-01", total=5000, minimum=250)   # statement mail
    notice(con, "5678", "2026-03-19", "statement", total=5000)                                  # "statement sent" SMS, no due date
    notice(con, "5678", "2026-03-28", "reminder", due="2026-04-01", total=3000)                 # after a partial payment
    notice(con, "5678", "2026-03-31", "reminder", due="2026-04-01", total=3000)
    notice(con, "5678", "2026-04-13", "statement", due="2026-05-01", total=7000, stmt="2026-04-12")
    pipeline.resolve(con)
    rows = con.execute("SELECT statement_date, due_date, total_due_p, min_due_p, notices FROM v_card_cycles ORDER BY due_date").fetchall()
    # no printed date in March: the card's usual statement day (12th, from April) on or before the mail's arrival
    assert [tuple(r) for r in rows] == [("2026-03-12", "2026-04-01", 500000, 25000, 4), ("2026-04-12", "2026-05-01", 700000, None, 1)]
    assert con.execute("SELECT COUNT(*) FROM card_cycle_source").fetchone()[0] == 5


def test_account_identity_ignores_issuer_spelling_and_single_alert_accounts_are_unconfirmed(con):
    alert(con, "IDFC First CC xx4321", "debit", 100, "SHOP A", "2026-01-05T10:00:00")
    alert(con, "IDFC FIRST Bank CC xx4321", "debit", 200, "SHOP B", "2026-02-05T10:00:00")
    alert(con, "IDFC First CC xx4321", "debit", 300, "SHOP C", "2026-03-05T10:00:00")
    alert(con, "Example Bank xx8888", "debit", 999, "ODD ALERT", "2026-03-05T10:00:00")     # seen once: unconfirmed
    pipeline.resolve(con)
    acc = {r["account_key"]: r for r in con.execute("SELECT * FROM v_accounts WHERE type IN ('bank','card')")}
    assert acc["card:idfc first:4321"]["rows"] == 3 and acc["card:idfc first:4321"]["status"] == "confirmed"
    assert acc["bank:example:8888"]["status"] == "unconfirmed" and acc["bank:example:8888"]["included"] == 0
    assert con.execute("SELECT SUM(amount_p) FROM v_spending").fetchone()[0] == 60000         # the unconfirmed row is out


def test_owner_matches_the_full_account_key_not_the_last4(con):
    alert(con, "SBI Bank xx7777", "credit", 5000, "GRANDPA", "2026-03-01T10:00:00")
    alert(con, "HDFC Bank xx7777", "debit", 100, "SHOP", "2026-03-01T10:00:00")             # same last4, my account
    pipeline.resolve(con)
    own = {r[0]: r[1] for r in con.execute("SELECT key, owner FROM account WHERE last4='7777'")}
    assert own == {"bank:sbi:7777": "family", "bank:hdfc:7777": "self"}


def test_live_capture_order_and_rebuild_give_identical_uids(con):
    when_sms, when_mail = dt.datetime(2026, 1, 5, 10, 0, 5), dt.datetime(2026, 1, 5, 10, 0, 0)
    # live: the SMS is captured and resolved first; the email (timestamped earlier) arrives later
    store.capture(con, "sms:guid-9", "sms", when_sms, "alerts@axisbank.com", "", SMS)
    store.process(con, "sms:guid-9", "sms", when_sms, "alerts@axisbank.com", "", SMS)
    pipeline.resolve(con)
    store.capture(con, "<m9@example.com>", "email", when_mail, "alerts@axisbank.com", "Debit alert", MAIL)
    store.process(con, "<m9@example.com>", "email", when_mail, "alerts@axisbank.com", "Debit alert", MAIL)
    pipeline.resolve(con)
    live = [tuple(r) for r in con.execute("SELECT uid, id FROM txn")]
    pipeline.rebuild(con)
    assert [tuple(r) for r in con.execute("SELECT uid, id FROM txn")] == live and len(live) == 1


def test_resolve_upserts_only_what_changed(con):
    for i in range(4):
        alert(con, "HDFC Bank xx1234", "debit", 100 + i, f"SHOP {i}", f"2026-01-0{i + 1}T10:00:00", ref=f"60000000001{i}")
    pipeline.resolve(con)
    v = pipeline.ledger_version(con)
    out = pipeline.resolve(con)                                         # nothing new: no writes, version unchanged
    assert out["sync"]["txn"]["upserted"] == 0 and pipeline.ledger_version(con) == v
    alert(con, "HDFC Bank xx1234", "debit", 999, "NEW", "2026-02-01T10:00:00", ref="600000000099")
    out = pipeline.resolve(con)
    assert out["sync"]["txn"]["upserted"] == 1 and out["changed_since"] == "2026-02-01" and pipeline.ledger_version(con) == v + 1


def test_capture_dedupe_requires_identical_text(con):
    when = dt.datetime(2026, 1, 5, 10, 0)
    assert store.capture(con, "sms:1234", "sms", when, "BANK", "", "first message")
    assert not store.capture(con, "sms:1234", "sms", when, "BANK", "", "first message")       # the same message again
    assert store.capture(con, "sms:1234", "sms", when, "BANK", "", "a different message")     # a reused ROWID ref
    assert con.execute("SELECT COUNT(*) FROM raw_message").fetchone()[0] == 2


def test_watcher_coalesces_resolves(monkeypatch):
    import time
    from finboard.store import jobs
    runs = []
    c = jobs.Coalescer(every=0.3)
    monkeypatch.setattr(c, "_run", lambda: (runs.append(time.monotonic()), setattr(c, "last", time.monotonic()),
                                           setattr(c, "pending", False), setattr(c, "timer", None)))
    assert c() == "resolved"
    assert c() == "coalesced" and c() == "coalesced"          # a burst inside the window: one trailing resolve
    time.sleep(0.6)
    assert len(runs) == 2


def test_family_money_is_linked_in_both_directions(con):
    alert(con, "HDFC Bank xx1234", "debit", 5000, "SOMEONE", "2026-03-01T10:00:00", core="IMPS SOMEONE")      # out
    alert(con, "SBI Bank xx7777", "credit", 5000, "JANE DOE", "2026-03-01T10:05:00", core="IMPS")
    alert(con, "SBI Bank xx7777", "debit", 7000, "JANE DOE", "2026-03-10T09:00:00", core="NEFT")              # in
    alert(con, "HDFC Bank xx1234", "credit", 7000, "GRANDPARENT", "2026-03-10T11:00:00", core="NEFT GRANDPARENT")
    pipeline.resolve(con)
    rows = con.execute("""SELECT f.account fa, f.direction fd, m.account ma, m.direction md FROM link l
                          JOIN v_ledger f ON f.id = l.txn_id JOIN v_ledger m ON m.id = l.other_txn_id
                          WHERE l.kind='family_transfer' ORDER BY f.date""").fetchall()
    assert [tuple(r) for r in rows] == [("HDFC Bank xx1234", "debit", "SBI Bank xx7777", "credit"),
                                        ("SBI Bank xx7777", "debit", "HDFC Bank xx1234", "credit")]
    credit = con.execute("SELECT link_kind, linked_txn_id IS NOT NULL FROM v_ledger WHERE account='HDFC Bank xx1234' AND direction='credit'").fetchone()
    assert tuple(credit) == ("family_transfer", 1)


def test_requested_resolve_is_served_and_cleared(con, monkeypatch, tmp_path):
    import time
    from finboard.store import jobs
    alert(con, "HDFC Bank xx1234", "debit", 100, "SHOP", "2026-01-01T10:00:00", ref="600000000777")
    pipeline.resolve(con)
    con.execute("INSERT INTO state(k, v) VALUES('resolve_requested', '2026-01-02T00:00:00')")
    assert jobs.resolve_requested(con)
    served = []
    c = jobs.Coalescer(every=0.0)
    monkeypatch.setattr(c, "_run", lambda: served.append(pipeline.resolve(pipeline.connect(tmp_path / "v3.db"))))
    import threading
    stop = threading.Event()
    t = jobs.watch_requests(c, every=0.05, path=tmp_path / "v3.db", stop=stop)
    deadline = time.time() + 3
    while jobs.resolve_requested(con) and time.time() < deadline:
        time.sleep(0.05)
    stop.set()
    t.join(1)
    assert not jobs.resolve_requested(con) and served and served[0]["served_request"] == "2026-01-02T00:00:00"


def test_schema_create_is_atomic_and_skipped_when_unchanged(tmp_path):
    """Concurrent connects must never drop/recreate views under each other (live crash 2026-12-03)."""
    import threading
    from finboard.store import pipeline, schema
    db = tmp_path / "c.db"
    pipeline.connect(db).close()
    errors = []

    def worker():
        try:
            for _ in range(20):
                c = pipeline.connect(db)
                c.execute("SELECT COUNT(*) FROM v_ledger").fetchone()
                c.close()
        except Exception as e:          # pragma: no cover - the failure we guard against
            errors.append(e)
    ts = [threading.Thread(target=worker) for _ in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert errors == []
    c = pipeline.connect(db)
    assert c.execute("SELECT v FROM schema_meta WHERE k='fingerprint'").fetchone()[0] == schema.fingerprint()


def card_pdf(con, key, rows, partial=False):
    """rows: (date, desc, amount, credit)"""
    payload = {"account": "Axis CC xx2222", "rows": [{"date": d, "desc": desc, "amount": a, "credit": c, "merchant": desc} for d, desc, a, c in rows]}
    if partial:
        payload["partial"] = True
    documents.save(con, "card_statement", key, payload, min(r[0] for r in rows), max(r[0] for r in rows), account="Axis CC xx2222")


def test_statement_lines_merge_into_alerts_exact_and_billed_amount(con):
    alert(con, "Axis CC xx2222", "debit", 1000, "GROCER", "2026-05-01T10:00:00")
    alert(con, "Axis CC xx2222", "debit", 2000, "FUEL STATION", "2026-05-02T10:00:00")
    card_pdf(con, "stmt-may.pdf", [("2026-05-01", "GROCER", 1000, False), ("2026-05-02", "FUEL STATION", 2020, False),
                                   ("2026-05-03", "NO ALERT SHOP", 500, False)])
    pipeline.resolve(con)
    uids = {r["merchant_raw"]: r for r in con.execute("SELECT * FROM txn")}
    assert len(uids) == 3                                                      # 2 alerts kept, 1 statement-only line added
    assert uids["FUEL STATION"]["amount_p"] == 202000 and uids["FUEL STATION"]["origin"] == "alert"   # billed amount adopted
    roles = {r[0] for r in con.execute("SELECT role FROM txn_source s JOIN txn t ON t.id = s.txn_id WHERE t.merchant_raw='GROCER'")}
    assert roles == {"primary", "confirmed"}


def test_reimported_statement_does_not_duplicate_lines(con):
    alert(con, "Axis CC xx2222", "debit", 1000, "GROCER", "2026-05-01T10:00:00")
    lines = [("2026-05-01", "GROCER", 1000, False), ("2026-05-03", "NO ALERT SHOP", 500, False), ("2026-05-03", "NO ALERT SHOP", 500, False)]
    card_pdf(con, "carried-over", lines[1:2], partial=True)            # what an older copy kept of the statement
    pipeline.resolve(con)
    before = [tuple(r) for r in con.execute("SELECT uid, amount_p FROM txn ORDER BY uid")]
    card_pdf(con, "stmt-may.pdf", lines)                                # the full PDF re-imported
    pipeline.resolve(con)
    rows = con.execute("SELECT merchant_raw, COUNT(*) FROM txn GROUP BY 1").fetchall()
    assert {r[0]: r[1] for r in rows} == {"GROCER": 1, "NO ALERT SHOP": 2}    # two real purchases, not three
    once = pipeline.fingerprint(con)
    card_pdf(con, "stmt-may-copy.pdf", lines)                           # imported again under another name
    pipeline.resolve(con)
    assert pipeline.fingerprint(con) == once
    assert len(before) == 2


def test_fuel_surcharge_line_merges_without_a_shared_name(con):
    alert(con, "Axis CC xx2222", "debit", 2000, "HP PETROL PUMP 12", "2026-05-02T10:00:00")
    card_pdf(con, "stmt.pdf", [("2026-05-02", "SOME OUTLET", 2023.60, False)])        # 2000 + 1% + 18% GST on it
    pipeline.resolve(con)
    assert [tuple(r) for r in con.execute("SELECT origin, amount_p FROM txn")] == [("alert", 202360)]


def test_feed_is_calibrated_to_fills_when_it_misses_a_corporate_action(con):
    from finboard.store import entities as E
    seed(con, [("2026-01-05", "ACME", "Buy", 10, 500, "Stocks"), ("2026-02-05", "ACME", "Sell", 10, 520, "Stocks"), ("2026-04-01", "ACME", "Buy", 1, 99, "Stocks")])
    iid = E.instrument(con, "ACME", "Stocks")
    for d, p in (("2026-01-05", 100.0), ("2026-02-05", 104.0), ("2026-03-01", 101.0), ("2026-04-01", 100.0)):
        con.execute("INSERT INTO price(instrument_id, date, price) VALUES(?,?,?)", (iid, d, p))   # feed misses a 5:1 bonus
    pipeline.resolve(con)
    px = {r[0]: r[1] for r in con.execute("SELECT date, price FROM v_prices WHERE instrument='ACME'")}
    assert px["2026-01-05"] == 500 and px["2026-02-05"] == 520      # scaled over the holding period of the stretch
    assert px["2026-03-01"] == 101 and px["2026-04-01"] == 100      # not after it; a single fill never calibrates


# ---------------------------------------------------------------- authoritative trade documents (ported from v2)
def seed(con, rows, key="prior"):
    """Trades already in the ledger before the documents under test: order mails that name no platform."""
    import datetime as _dt
    from finboard.store import store as _store
    for i, (d, a, t, u, p, cls) in enumerate(rows):
        ref = f"<{key}-{i}-{d}-{a}@example.com>"
        _store.capture(con, ref, "email", _dt.datetime.fromisoformat(d + "T09:00:00"), "orders@example.com", "Order", ref)
        raw = con.execute("SELECT id FROM raw_message WHERE ref=?", (ref,)).fetchone()[0]
        _store.store(con, {"kind": "trade", "date": d, "asset_hint": a, "asset_class": cls, "type": t, "units": u,
                           "price": p, "amount": u * p, "platform": None}, raw, "email")


def trades(con, name):
    return [(r["date"], r["type"], round(r["units"], 3)) for r in con.execute(
        "SELECT date, type, units FROM v_trades WHERE instrument=? ORDER BY date, units", (name,))]


def test_two_small_crypto_buys_one_day_are_not_one(con):
    """A coin deposit of 0.0005 and an order for 0.0068 on one day are two acquisitions: units that differ by 13x are
    no duplicate, however small both are. Mails of one order (units within rounding) are still one trade."""
    seed(con, [("2026-01-05", "XCOIN", "Buy", 0.00051283, 4000000, "Crypto"),
               ("2026-01-05", "XCOIN", "Buy", 0.0068, 4000000, "Crypto")], key="a")
    seed(con, [("2026-01-06", "YCOIN", "Buy", 12.5, 80, "Crypto")], key="b")
    seed(con, [("2026-01-06", "YCOIN", "Buy", 12.5001, 80, "Crypto")], key="c")
    pipeline.resolve(con)
    assert trades(con, "XCOIN") == [("2026-01-05", "Buy", 0.001), ("2026-01-05", "Buy", 0.007)]
    assert trades(con, "YCOIN") == [("2026-01-06", "Buy", 12.5)]


def test_exchange_alert_adds_the_missing_quantity_and_never_removes(con):
    from finboard.store import authority
    seed(con, [("2026-01-05", "ACME", "Buy", 5, 100, "Stocks"), ("2026-01-06", "BETA", "Buy", 5, 100, "Stocks"),
               ("2026-01-06", "BETA", "Buy", 20, 100, "Stocks")])
    authority.save(con, "nse1", "exchange", [{"asset": "ACME", "cls": "Stocks", "date": "2026-01-05", "side": "buy", "units": 8, "price": 101},
                                             {"asset": "BETA", "cls": "Stocks", "date": "2026-01-06", "side": "buy", "units": 8, "price": 101}])
    pipeline.resolve(con)
    pipeline.resolve(con)
    assert trades(con, "ACME") == [("2026-01-05", "Buy", 3), ("2026-01-05", "Buy", 5)]       # the missing 3, once
    assert trades(con, "BETA") == [("2026-01-06", "Buy", 5), ("2026-01-06", "Buy", 20)]      # more than the exchange: kept


def test_exchange_alert_reprices_when_quantity_agrees(con):
    from finboard.store import authority
    seed(con, [("2026-01-05", "ACME", "Buy", 8, 100, "Stocks")])
    authority.save(con, "nse1", "exchange", [{"asset": "ACME", "cls": "Stocks", "date": "2026-01-05", "side": "buy", "units": 8, "price": 110}])
    pipeline.resolve(con)
    assert con.execute("SELECT price FROM v_trades WHERE instrument='ACME'").fetchone()[0] == 110


def test_registrar_statement_removes_what_it_never_booked_inside_its_period(con):
    from finboard.store import authority
    seed(con, [("2026-02-05", "FUND A", "SIP", 99.0, 50, "Mutual Funds"), ("2026-04-05", "FUND A", "SIP", 98.0, 50, "Mutual Funds"),
               ("2026-01-05", "FUND B", "SIP", 10.0, 10, "Mutual Funds")])
    authority.save(con, "cas1", "cas_mf", [{"asset": "FUND A", "cls": "Mutual Funds", "date": "2026-03-05", "side": "buy", "units": 97.0, "price": 51.5}],
                   "2026-01-01", "2026-03-31", assets=["FUND A", "FUND B"])
    pipeline.resolve(con)
    assert trades(con, "FUND A") == [("2026-03-05", "Buy", 97.0), ("2026-04-05", "SIP", 98.0)]
    assert trades(con, "FUND B") == []


def test_the_same_document_under_another_name_is_stored_once(con):
    from finboard.store import authority
    rows = [{"asset": "FUND A", "cls": "Mutual Funds", "date": "2026-01-06", "side": "buy", "units": 10.0, "price": 50}]
    authority.save(con, "export.csv", "tradebook", rows)
    authority.save(con, "abc123_export.csv", "tradebook", rows)
    assert con.execute("SELECT COUNT(*) FROM document WHERE kind='tradebook'").fetchone()[0] == 1


def test_config_comments_never_reach_code():
    from finboard.core.config import strip_comments
    c = strip_comments({"_comment": "x", "target_allocation": {"_comment": "e.g.", "Stocks": 0.5},
                        "bank_investments": [{"_comment": "only a comment"}, {"_c": 1, "pattern": "^X"}], "goals": {"fire": {}}})
    assert c == {"target_allocation": {"Stocks": 0.5}, "bank_investments": [{"pattern": "^X"}], "goals": {"fire": {}}}


# ---------------------------------------------------------------- platforms come from evidence, never from a default
def test_platform_from_depository_statement_split_and_unknown(con, monkeypatch):
    from finboard.core import config
    cfg = json.loads(config.CONFIG.read_text())
    cfg.update({"default_platform": {"Stocks": "Some Default App", "Unlisted": "Some Default App"}, "platforms": {"DELTA": "Own Broker"}})
    config.CONFIG.write_text(json.dumps(cfg))
    seed(con, [("2026-01-05", "ALPHA", "Buy", 10, 100, "Stocks"), ("2026-01-05", "BETA", "Buy", 10, 100, "Stocks"),
               ("2026-01-05", "GAMMA", "Buy", 10, 100, "Unlisted"), ("2026-01-05", "DELTA", "Buy", 10, 100, "Unlisted")])
    documents.save(con, "cas_demat", "cas-feb", {"scope": "depository", "as_of": "2026-02-28", "rows": [
        {"asset": "ALPHA", "isin": "INE000A01011", "units": 10, "source": "CDSL ZERODHA BROKING LIMITED", "broker": None},   # DP name only
        {"asset": "BETA", "isin": "INE000B01011", "units": 6, "source": "CDSL ZERODHA BROKING LIMITED", "broker": "Zerodha"},
        {"asset": "BETA", "isin": "INE000B01011", "units": 4, "source": "NSDL UPSTOX SECURITIES PVT LTD", "broker": None}]},
        "2026-02-28", "2026-02-28")
    out = pipeline.resolve(con)
    plat = {r[0]: r[1] for r in con.execute("SELECT instrument, platform FROM v_trades")}
    assert plat["ALPHA"] == "Zerodha"                    # the depository participant named in the statement
    assert plat["DELTA"] is None                         # config `platforms` is ignored: unknown until a document says
    assert plat["GAMMA"] is None                         # no evidence: unknown, never the default
    split = {r[0]: r[1] for r in con.execute("SELECT platform, units FROM v_holdings WHERE instrument='BETA'")}
    assert split == {"Zerodha": 6.0, "Upstox": 4.0}      # held at two brokers: split by the statement's units
    assert out["platforms"]["unknown"] == 2 and out["platforms"]["depository_split"] == 1


def test_share_bought_after_statement_goes_to_the_only_demat(con):
    seed(con, [("2026-01-05", "ALPHA", "Buy", 10, 100, "Stocks"), ("2026-03-09", "OMEGA", "Buy", 5, 200, "Stocks"),
               ("2026-03-09", "SIGMA", "Buy", 5, 200, "Unlisted")])
    documents.save(con, "cas_demat", "cas-feb", {"scope": "depository", "as_of": "2026-02-28", "rows": [
        {"asset": "ALPHA", "isin": "INE000A01011", "units": 10, "source": "NSDL UPSTOX SECURITIES PVT LTD", "broker": "Upstox"}]},
        "2026-02-28", "2026-02-28")
    out = pipeline.resolve(con)
    plat = {r[0]: r[1] for r in con.execute("SELECT instrument, platform FROM v_trades")}
    assert plat["OMEGA"] == "Upstox"                     # listed shares live in a demat; the person has exactly one
    assert plat["SIGMA"] is None                         # unlisted shares need not be in demat: still unknown
    assert out["platforms"]["depository_only_demat"] == 1



def test_config_platforms_never_override_a_document(con):
    """The trade's own message names the broker; a config `platforms` entry naming another app is ignored."""
    import datetime as _dt
    from finboard.analytics import portfolio
    from finboard.core import config
    cfg = json.loads(config.CONFIG.read_text())
    cfg["platforms"] = {"ZETA": "Some Other App"}
    config.CONFIG.write_text(json.dumps(cfg))
    ref = "<zeta-1@example.com>"
    store.capture(con, ref, "email", _dt.datetime(2026, 1, 5, 9), "confirm@example.com", "Trade confirmation", ref)
    raw = con.execute("SELECT id FROM raw_message WHERE ref=?", (ref,)).fetchone()[0]
    store.store(con, {"kind": "trade", "date": "2026-01-05", "asset_hint": "ZETA", "asset_class": "US Stocks", "type": "Buy",
                      "units": 2, "price": 100, "amount": 200, "platform": "Example Broker"}, raw, "email")
    pipeline.resolve(con)
    trades = portfolio.load_trades(con)
    plat = portfolio.platforms_for(con, trades, portfolio.cfg())
    assert plat[next(t["asset"] for t in trades if t["name"] == "ZETA")][0] == "Example Broker"


def test_a_card_row_counts_in_the_cycle_whose_statement_bills_it(con):
    """The statement of 10 May bills a cashback credited that day, but the card alerted it on 11 May; a purchase on
    10 May itself is billed on the June statement. Each counts in the cycle of the statement that lists it."""
    from finboard.analytics import store as astore, verify
    alert(con, "Axis CC xx2222", "debit", 1000, "GROCER", "2026-05-02T10:00:00")
    alert(con, "Axis CC xx2222", "credit", 50, "CASHBACK", "2026-05-11T09:00:00")
    alert(con, "Axis CC xx2222", "debit", 300, "LATE SHOP", "2026-05-10T21:00:00")
    for key, sdate, rows, due in (("may", "2026-05-10", [("2026-05-02", "GROCER", 1000, False), ("2026-05-10", "CASHBACK", 50, True)], 950),
                                  ("jun", "2026-06-10", [("2026-05-10", "LATE SHOP", 300, False)], 1250)):
        documents.save(con, "card_statement", key, {"account": "Axis CC xx2222", "total_due": due, "terms": {"statement_date": sdate},
                       "rows": [{"date": d, "desc": m, "amount": a, "credit": c, "merchant": m} for d, m, a, c in rows]},
                       rows[0][0], sdate, account="Axis CC xx2222")
    pipeline.resolve(con)
    aid = con.execute("SELECT id FROM account WHERE name LIKE '%2222%'").fetchone()[0]
    f = astore.account_flow(con, aid, "2026-05-10T23:59:59")
    assert (f["debit_p"], f["credit_p"]) == (30000, 0)          # the late purchase, not the cashback
    assert [r["ok"] for r in verify.card_cycles(con) if r["account"].endswith("2222")] == [True]


def test_units_match_only_as_the_same_figure_rounded():
    from finboard.store.invest import same_units
    assert same_units(26.574, 26.57) and same_units(0.0068, 0.0068)
    assert not same_units(16.03, 15.97)            # two fills of one order
    assert not same_units(0.0068, 0.00051283)      # a deposit next to an order


def test_platform_purchases_without_share_counts_explain_the_depository_holding(con, monkeypatch):
    """A private-market platform's statement records buying a company (date and amount, no share count) and the
    depository later holds its shares: those purchases are the trades, the depository supplies the share count, and its
    deposits confirm the bank debits that funded them."""
    from finboard.store import entities as E, inbox, market
    monkeypatch.setattr(market.SymbolMap, "_cache", [])                 # no exchange list: match by the instrument's name
    E.instrument(con, "ACME", "Stocks", isin="INE000Z01011")
    ps = {"platform": "Example", "account": "123", "date_from": "2025-04-01", "date_to": "2026-03-31", "rows": [
        {"date": "2025-06-01", "segment": "FT", "action": "deposit", "security": None, "part": None, "debit": None, "credit": 160000.0},
        {"date": "2025-06-02", "segment": "PE", "action": "buy", "security": "Acme (Example Rockets)", "part": None, "debit": 100000.0, "credit": None},
        {"date": "2025-06-03", "segment": "PE", "action": "buy", "security": "Acme (Example Rockets)", "part": None, "debit": 50000.0, "credit": None},
        {"date": "2025-07-01", "segment": "PC", "action": "buy", "security": "Widgets Series I", "part": None, "debit": 10000.0, "credit": None},
        {"date": "2025-09-01", "segment": "PC", "action": "maturity", "security": "Widgets Series I", "part": "principal", "debit": None, "credit": 10000.0},
        {"date": "2025-09-01", "segment": "PC", "action": "maturity", "security": "Widgets Series I", "part": "interest", "debit": None, "credit": 250.0}]}
    assert inbox.platform_statement(con, ps, {}, "stmt.pdf") == {"platform": "Example", "rows": 6, "deals": 2, "purchases": 2, "deposits": 1}
    documents.save(con, "cas_demat", "cas-feb", {"scope": "depository", "as_of": "2026-02-28", "rows": [
        {"asset": "ACME", "isin": "INE000Z01011", "units": 1500, "source": "CDSL EXAMPLE BROKING LIMITED", "broker": "Own Broker"}]},
        "2026-02-28", "2026-02-28")
    alert(con, "Axis Bank xx9999", "debit", 160000, "PAYMENT AGGREGATOR", "2025-06-01T10:00:00")
    pipeline.resolve(con)
    rows = con.execute("SELECT date, type, units, amount_p FROM v_trades WHERE instrument='ACME' ORDER BY date").fetchall()
    assert [tuple(r) for r in rows] == [("2025-06-02", "Buy", 1000.0, 10000000), ("2025-06-03", "Buy", 500.0, 5000000)]
    deal = con.execute("SELECT date, type, amount_p FROM v_trades WHERE instrument='Widgets Series I' ORDER BY date").fetchall()
    assert [tuple(r) for r in deal] == [("2025-07-01", "Buy", 1000000), ("2025-09-01", "Sell", 1025000)]
    assert con.execute("SELECT kind FROM txn WHERE amount_p=16000000").fetchone()[0] == "investment"


def test_an_unlisted_share_that_lists_is_priced_by_the_market(con, monkeypatch):
    """An IPO: the share's ISIN appears in the exchange's equity list, so it becomes a listed stock and its manual
    price from config stops applying (the manual prices it had stay as its history)."""
    from finboard.core import config
    from finboard.store import entities as E, market, prices
    cfg = json.loads(config.CONFIG.read_text())
    cfg["manual_prices"] = {"ACME": 24.0}
    config.CONFIG.write_text(json.dumps(cfg))
    iid = E.instrument(con, "ACME", "Unlisted", isin="INE000X01019")
    listing = []
    monkeypatch.setattr(market, "_nse_master", lambda: listing)
    prices.classify(con)
    row = lambda: con.execute("SELECT asset_class, provider, symbol FROM instrument WHERE id=?", (iid,)).fetchone()
    assert tuple(row()) == ("Unlisted", "manual", None)                 # not traded yet: the manual price applies
    listing.append({"SYMBOL": "ACMETECH", "ISIN NUMBER": "INE000X01019"})
    prices.classify(con)
    assert tuple(row()) == ("Stocks", "yahoo", "ACMETECH.NS")
    prices.classify(con)                                                  # stays listed on the next run
    assert tuple(row()) == ("Stocks", "yahoo", "ACMETECH.NS")
