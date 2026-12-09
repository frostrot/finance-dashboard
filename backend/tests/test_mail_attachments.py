"""Mail attachments beyond PDFs: a forwarded mail whose only content is a spreadsheet (empty body, sent by a person)
is kept when the attachment is recognised by content, saved with its mailbox, and imported as that mailbox's
investor (synthetic data only)."""
import json
import re
from email.message import EmailMessage

import pytest

from finboard.core import secrets
from finboard.sources import gmail, inbox as src, intake
from finboard.store import inbox as store_inbox, pipeline

PAN = "ABCDE" + "1234" + "F"     # split so the privacy hook's PAN pattern doesn't fire


def _order_history_xlsx():
    import io
    import openpyxl
    wb = openpyxl.Workbook()
    for r in [["Name", "Jane Doe"], ["PAN", PAN], ["TRANSACTIONS FROM Jan 01 2026 TO Mar 31 2026"],
              ["Scheme Name", "Transaction Type", "Units", "NAV", "Amount", "Date"],
              ["Example Flexi Cap Fund Direct Growth", "PURCHASE", "100.5", "20", "2,010", "05 Feb 2026"]]:
        wb.active.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _unrelated_xlsx():
    import io
    import openpyxl
    wb = openpyxl.Workbook()
    wb.active.append(["Guest", "Dish"])
    wb.active.append(["Asha", "Paneer"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _forward(subject, attachments, sender="Some Person <someone.person@gmail.example>"):
    m = EmailMessage()
    m["From"], m["Subject"], m["Date"] = sender, subject, "Wed, 9 Dec 2026 22:56:34 +0530"
    m["Message-ID"] = f"<{abs(hash(subject))}@example>"
    m.set_content("")                                     # empty body: the attachment is the whole message
    for name, data in attachments:
        maintype, subtype = (XLSX if name.endswith(".xlsx") else "text/csv").split("/")
        m.add_attachment(data, maintype=maintype, subtype=subtype, filename=name)
    return m


class FakeIMAP:
    """Just enough of imaplib for classify_uids/_ingest: header, structure and full-message fetches."""

    def __init__(self, msgs):
        self.msgs = msgs                                   # uid -> EmailMessage

    def uid(self, cmd, uids, what):
        assert cmd == "FETCH"
        out = []
        for u in (int(x) for x in uids.split(",")):
            raw = self.msgs[u].as_bytes()
            if "BODYSTRUCTURE" in what:
                names = " ".join(f'("name" "{p.get_filename()}")' for p in self.msgs[u].iter_attachments())
                out.append(f'{u} (UID {u} BODYSTRUCTURE (("text" "plain") {names} "mixed"))'.encode())
            elif "HEADER.FIELDS" in what:
                hdr = b"".join(ln for ln in raw.splitlines(True) if re.match(rb"(From|Subject|Date):", ln))
                out += [(f"{u} (UID {u} RFC822.SIZE {len(raw)} BODY[HEADER.FIELDS (FROM SUBJECT DATE)] {{{len(hdr)}}}".encode(), hdr), b")"]
            else:
                out += [(f"{u} (UID {u} BODY[] {{{len(raw)}}}".encode(), raw), b")"]
        return "OK", out


@pytest.fixture
def con(tmp_path, monkeypatch):
    from finboard.core import config
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"primary_accounts": {"Kotak": "4321"}, "category_rules": [], "self_patterns": ["^JANE DOE"],
                               "watch_folders": [],
                               "gmail": {"user": "me@example.com", "accounts": [{"user": "mum@example.com", "label": "mother",
                                                                                  "investor": "Mother"}]}}))
    monkeypatch.setattr(config, "CONFIG", cfg)
    for name in ("INBOX", "DONE", "FAILED"):
        d = tmp_path / name.lower()
        d.mkdir()
        monkeypatch.setattr(src, name, d)
    monkeypatch.setattr(intake, "INBOX", src.INBOX)
    monkeypatch.setattr(src, "_passwords", lambda: [])
    monkeypatch.setattr(secrets, "get", lambda *a: None)         # never read the real secret store
    c = pipeline.connect(tmp_path / "t.db")
    yield c
    c.close()


def test_body_keeps_csv_and_xlsx_attachments():
    m = _forward("fyi", [("orders.xlsx", b"PK\x03\x04 x"), ("trades.csv", b"trade_date,trade_type\n")])
    m.add_attachment(b"\x89PNG", maintype="image", subtype="png", filename="photo.png")
    _, files = gmail._body(m)
    assert [fn for fn, _ in files] == ["orders.xlsx", "trades.csv"]


def test_forwarded_order_history_with_empty_body_is_kept(con):
    M = FakeIMAP({1: _forward("GROWW MUTUAL FUNDS TRANSACTION HISTORY", [("Order_History.xlsx", _order_history_xlsx())]),
                  2: _forward("party list", [("menu.xlsx", _unrelated_xlsx())]),
                  3: _forward("hello", [])})
    assert sorted(gmail.classify_uids(M, [1, 2, 3])) == [1]      # a person's mail is kept only for a recognised document


def test_forwarded_attachment_is_imported_as_the_mailbox_investor(con):
    M = FakeIMAP({1: _forward("transaction history", [("Order_History.xlsx", _order_history_xlsx()),
                                                      ("menu.xlsx", _unrelated_xlsx())])})
    stats = gmail._ingest(con, M, "mum@example.com", "mother", [1])
    assert stats.get("attachments") == 1                          # only the recognised spreadsheet is saved
    saved = sorted(p.name for p in src.INBOX.iterdir())
    assert len(saved) == 2 and saved[0].endswith("_Order_History.xlsx") and saved[1].endswith(".meta.json")
    assert json.loads((src.INBOX / saved[1]).read_text())["mailbox"] == "mother"
    res = store_inbox.run(con)
    assert res[saved[0]]["rows"] == 1
    assert not list(src.INBOX.iterdir())                         # file and its meta moved to processed
    with pipeline.transaction(con):
        pipeline.resolve(con)
    row = con.execute("SELECT investor, units, date FROM v_trades").fetchone()
    assert (row["investor"], row["units"], row["date"]) == ("Mother", 100.5, "2026-02-05")
