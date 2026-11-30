"""capture -> process -> replay on a throwaway database (synthetic messages)."""
import datetime as dt

import pytest


@pytest.fixture
def con(tmp_path, monkeypatch):
    from finboard.core import db
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    c = db.connect()
    yield c
    c.close()


WHEN = dt.datetime(2026, 1, 5, 10, 0)
SMS = "Debit INR 500.00 Axis Bank A/c XX9999 05-01-26 10:00:00 UPI/P2M/600000000001/SHOP NAME Not you? SMS BLOCKALL"
MAIL = ("INR 500.00 has been debited from A/c no. XX9999 on 05-01-26 at 10:00:30 IST. Info- UPI/P2M/600000000001/SHOP NAME/Axis Bank/UPI.")


def txns(con):
    return [(r["amount"], r["ref"]) for r in con.execute("SELECT amount, ref FROM txns")]


def test_same_transfer_from_sms_and_email_is_one_row(con):
    from finboard.pipeline import capture, process
    for ref, ch, sender, body in (("sms:1", "sms", "alerts@axisbank.com", SMS), ("<m1@x>", "email", "alerts@axisbank.com", MAIL)):
        assert capture(con, ref, ch, WHEN, sender, "", body)
        process(con, ref, ch, WHEN, sender, "", body)
    assert txns(con) == [(500.0, "600000000001")]
    assert not capture(con, "sms:1", "sms", WHEN, "alerts@axisbank.com", "", SMS)      # captured once


def test_replay_reproduces_the_same_facts(con):
    from finboard.pipeline import capture, process, replay
    capture(con, "sms:1", "sms", WHEN, "alerts@axisbank.com", "", SMS)
    process(con, "sms:1", "sms", WHEN, "alerts@axisbank.com", "", SMS)
    before = txns(con)
    replay(con)
    replay(con)
    assert txns(con) == before
