"""Masking of unrecognised messages (core/redact.py) and the masked views built on it. Synthetic samples only."""
import datetime as dt
import json

from finboard.core.redact import config_words, mask, readable, template


def test_numbers_keep_their_shape():
    m = mask("Rs.1,250.00 debited from A/c XX1234 on 09-12-26. Ref 612345678901. Call 18001234567")
    assert m == "Rs.9,999.99 debited from A/c XX9999 on 99-99-99. Ref 999999999999. Call 99999999999"


def test_identifiers_are_masked():
    m = mask("Sent Rs.500 to jane.doe@okexample from Example Bank. Mail jane@example.com, PAN ABCDE1234F "
             "https://bank.example/track?id=42")
    assert "<upi-id>" in m and "<email>" in m and "<PAN>" in m and "https://bank.example/…" in m
    assert "jane" not in m.lower() and "ABCDE" not in m and "id=" not in m


def test_names_after_salutations_payee_words_and_fields():
    assert mask("Dear Jane Doe, your statement is ready") == "Dear <name>, your statement is ready"
    assert mask("Dear Customer, your statement is ready") == "Dear Customer, your statement is ready"
    assert mask("Paid to JOHN Q ROE via UPI") == "Paid to <name> via UPI"
    assert mask("received from Priya Sharma on 1 Dec") == "received from <name> on 9 Dec"
    assert mask("To\nSAM's Wallet") == "To\n<name>'s Wallet"
    assert mask("Name: JANE DOE, Mobile: 9876543210") == "Name: <name>, Mobile: <mobile>"


def test_institutions_and_merchants_are_format_not_people():
    assert mask("debited from EXAMPLE BANK A/c XX1 to SHOPCO") == "debited from EXAMPLE BANK A/c XX9 to SHOPCO"
    assert mask("credited by NEFT from ACME TRADING PVT LTD") == "credited by NEFT from ACME TRADING PVT LTD"


def test_config_words_are_masked_anywhere():
    cfg = {"self_patterns": ["^JANE\\s*DOE"], "category_rules": [{"pattern": "ROE FAMILY|^SAL-", "category": "x"}],
           "gmail": {"accounts": [{"investor": "Sam Roe"}]}}
    words = config_words(cfg)
    assert {"JANE", "DOE", "ROE", "FAMILY", "Sam"} <= words and "SAL" not in words
    assert mask("UPI/jane doe/payment", words) == "UPI/<name>/payment"


def test_readable_strips_html_and_template_groups_formats():
    body = "&lt;html&gt;&lt;head&gt;&lt;style&gt;x{}&lt;/style&gt;&lt;/head&gt;&lt;body&gt;Rs 10 spent&lt;br&gt;at SHOPCO&lt;/body&gt;"
    assert readable(body) == "Rs 10 spent\nat SHOPCO"
    assert template("Rs 1,250.00 spent on 01-02") == template("Rs 9.5 spent on 3-14") == "Rs 9 spent on 9-9"


def test_system_serves_unparsed_masked_and_grouped(tmp_path, monkeypatch):
    from finboard.core import config
    from finboard.store import pipeline, store as st
    from finboard.analytics import store as an
    config.CONFIG.write_text(json.dumps({"self_patterns": ["^JANE DOE"]}))
    con = pipeline.connect(str(tmp_path / "u.db"))
    for i, (amt, who) in enumerate([("1,250.00", "JOHN ROE"), ("75.50", "MARY POE"), ("10", "JOHN ROE")]):
        st.capture(con, f"sms:{i}", "sms", dt.datetime(2026, 11, i + 1, 10), "NewPay <sms@xy-newpay.sms>", None,
                   f"Rs {amt} moved via NewPay to {who}. Ref {i}123456. Bal Rs 9,000")
    con.execute("INSERT INTO unparsed(raw_message_id, reason) SELECT id, 'no parser matched' FROM raw_message")
    st.capture(con, "mail:1", "email", dt.datetime(2026, 11, 4, 10), "Jane Doe <jane.doe@example.com>", "Fwd: for Jane Doe",
               "<html><body>Dear Jane, your NewPay wallet XX4321 was loaded</body></html>")
    con.execute("INSERT INTO unparsed(raw_message_id, reason) SELECT id, 'no parser matched' FROM raw_message WHERE ref='mail:1'")
    h = an.health(con, config_words(config.load_config()))
    blob = json.dumps(h["unparsed"]) + json.dumps(h["unparsed_formats"])
    for secret in ("JOHN", "MARY", "1,250", "4321", "jane.doe", "Jane", "JANE"):
        assert secret not in blob, secret
    sms = [f for f in h["unparsed_formats"] if f["channel"] == "sms"]
    assert len(sms) == 1 and sms[0]["count"] == 3 and sms[0]["sender"] == "XY-NEWPAY"
    assert sms[0]["sample"] == "Rs 99 moved via NewPay to <name>. Ref 9999999. Bal Rs 9,999"      # the latest
    mail = next(f for f in h["unparsed_formats"] if f["channel"] == "email")
    assert mail["sender"] == "@example.com" and "<html" not in mail["sample"] and "XX9999" in mail["sample"]

    from finboard.store.__main__ import render_unparsed
    out = render_unparsed(con)
    assert "x3" in out and "JOHN" not in out
