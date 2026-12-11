"""sms-audit: money-like texts in a (synthetic) Messages database, and whether finboard stored or skipped each."""
import datetime as dt
import sqlite3

import pytest

from finboard.sources import sms
from finboard.store import pipeline, store


@pytest.fixture
def con(tmp_path):
    c = pipeline.connect(tmp_path / "v3.db")
    yield c
    c.close()


def chat(rows):
    sc = sqlite3.connect(":memory:")
    sc.executescript("""CREATE TABLE handle (ROWID INTEGER PRIMARY KEY, id TEXT);
        CREATE TABLE message (ROWID INTEGER PRIMARY KEY, guid TEXT, text TEXT, attributedBody BLOB, date INTEGER,
                              handle_id INTEGER, is_from_me INTEGER);""")
    now = (dt.datetime.now(dt.timezone.utc).timestamp() - sms.APPLE_EPOCH) * 1e9
    for i, (handle, text) in enumerate(rows, 1):
        sc.execute("INSERT INTO handle VALUES(?,?)", (i, handle))
        sc.execute("INSERT INTO message VALUES(?,?,?,NULL,?,?,0)", (i, f"G-{i}", text, int(now - (10 - i) * 6e10), i))
    return sc


def test_audit_reports_stored_missed_and_skipped_texts(con):
    sc = chat([
        ("AX-ACMEBK-S", "INR 50.00 debited A/c no. XX1234 05-01-26, 10:00:00 UPI/P2M/600000000001/SHOP NAME - Acme Bank"),
        ("VM-ACMEBK-S", "INR 75.00 debited A/c no. XX1234 05-01-26, 11:00:00 UPI/P2M/600000000002/CAFE NAME - Acme Bank"),
        ("JD-ACMEBK-T", "123456 is your OTP for a payment of INR 999.00 on card XX1234. Do not share it with anyone."),
        ("+919900000000", "Lunch was Rs 200, sent to your A/c XX1234"),
        ("+919900000001", "see you at 8"),
    ])
    ref = "sms:G-1"
    assert store.capture(con, ref, "sms", sms._when(sc.execute("SELECT date FROM message WHERE ROWID=1").fetchone()[0]),
                         "alerts@example.com", "", sc.execute("SELECT text FROM message WHERE ROWID=1").fetchone()[0])
    res = sms.audit(con, 30, sc=sc)
    t = res["totals"]
    assert t["messages"] == 5 and t["stored"] == 1
    assert t["MISSED: finance, not stored (beyond the reader's cursor)"] == 1
    assert t["skipped: otp"] == 1 and t["skipped: person"] == 1          # the chat without money is not even counted
    text = sms.render_audit(res)
    assert "<phone number>" in text and "+91" not in text and "1234" not in text      # people and numbers masked
    assert text.index("MISSED") < text.index("skipped")
