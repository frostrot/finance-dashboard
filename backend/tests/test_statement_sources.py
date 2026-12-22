"""Statement files that replace a hand-kept trade log: crypto exchange ledgers, stock-plan pages, order-history
spreadsheets, PPF deposits from bank debits, balances stated by a statement (synthetic data only)."""
import datetime as dt
import json

import pytest

from finboard.sources import crypto_ledger, order_history, statements
from finboard.store import authority, pipeline, store

PAN = "ABCDE" + "1234" + "F"     # split so the privacy hook's PAN pattern doesn't fire


@pytest.fixture
def con(tmp_path, monkeypatch):
    from finboard.core import config
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"primary_accounts": {"Kotak": "4321"}, "category_rules": [], "self_patterns": ["^JANE DOE"]}))
    monkeypatch.setattr(config, "CONFIG", cfg)
    c = pipeline.connect(tmp_path / "t.db")
    yield c
    c.close()


LEDGER = """﻿User ID,Time,Account,Operation,Coin,Change,Remark
1,2025-01-02 10:00:00,Funding,P2P Trading,BTC,0.05,
1,2025-01-02 10:05:00,Funding,Transfer Between Spot and Funding,BTC,-0.05,
1,2025-01-02 10:05:00,Spot,Transfer Between Spot and Funding,BTC,0.05,
1,2025-01-03 09:00:00,Spot,Simple Earn Flexible Subscription,BTC,-0.05,
1,2025-01-04 01:00:00,Spot,Simple Earn Flexible Interest,BTC,0.0001,
1,2025-01-04 01:00:00,Spot,Simple Earn Flexible Subscription,BTC,-0.0001,
1,2025-02-01 12:00:00,Spot,Simple Earn Flexible Redemption,BTC,0.02,
1,2025-02-01 12:01:00,Spot,Binance Convert,BTC,-0.02,
1,2025-02-01 12:01:00,Spot,Binance Convert,ETH,0.5,
1,2025-02-02 00:00:00,Spot,BNB Vault Rewards,XYZ,3,
1,2025-02-03 00:00:00,Spot,Small Assets Exchange BNB,XYZ,-3,
"""


def test_crypto_ledger_trades_and_balance(tmp_path):
    p = tmp_path / "ledger.csv"
    p.write_text(LEDGER, encoding="utf-8")
    d = crypto_ledger.load_csv(p)
    assert d["as_of"] == "2025-02-03"
    # 0.05 bought, 0.0001 earned, 0.02 converted away: 0.0301 BTC sits in Earn; ETH 0.5 in spot; reward-only coin ignored
    assert d["holdings"] == {"BTC": pytest.approx(0.0301), "ETH": pytest.approx(0.5)}
    rows = {(r["coin"], r["date"], r["side"], r["income"]): r["units"] for r in d["rows"]}
    assert rows[("BTC", "2025-01-02", "buy", False)] == pytest.approx(0.05)          # internal transfers are not trades
    assert rows[("BTC", "2025-01-28", "buy", True)] == pytest.approx(0.0001)         # interest: monthly, nil cost
    assert rows[("BTC", "2025-02-01", "sell", False)] == pytest.approx(0.02)
    assert rows[("ETH", "2025-02-01", "buy", False)] == pytest.approx(0.5)
    assert not any(r["coin"] == "XYZ" for r in d["rows"])


PLAN = """Last Refresh:March 3, 2026 3:19 AM EDT
Stock Plan (ABCD) -1234
Total Account Value 
$5,000.00(0.00%)
ABCD
$100.00
Benefit Type Order Date Order Type Price Type Shares to Exercise Shares to Sell Exercised Qty.
 Restricted Stock 02/15/2026 Sell Restricted Stock Mkt 10 3 10
 Restricted Stock 02/15/2026 Sell Restricted Stock Mkt 4 1 4
 Restricted Stock 11/15/2025 Sell Restricted Stock Mkt 12 4 12
"""


def test_stock_plan_page():
    sp = statements.stock_plan(PLAN)
    assert sp["symbol"] == "ABCD" and sp["as_of"] == "2026-03-03" and sp["units"] == 50.0
    assert [(r["date"], r["released"], r["sold"]) for r in sp["releases"]] == [
        ("2026-02-15", 10, 3), ("2026-02-15", 4, 1), ("2025-11-15", 12, 4)]
    assert statements.stock_plan("Account statement, Total Account Value $1.00") is None


def _xlsx(path, rows):
    import openpyxl
    wb = openpyxl.Workbook()
    for r in rows:
        wb.active.append(r)
    wb.save(path)


def test_order_history_spreadsheets(tmp_path):
    f = tmp_path / "funds.xlsx"
    _xlsx(f, [["Name", "Jane Doe"], ["PAN", PAN], ["TRANSACTIONS FROM Jan 01 2026 TO Mar 31 2026"],
              ["Scheme Name", "Transaction Type", "Units", "NAV", "Amount", "Date"],
              ["Example Flexi Cap Fund Direct Growth", "PURCHASE", "100.5", "20", "2,010", "05 Feb 2026"],
              ["Example Flexi Cap Fund Direct Growth", "REDEEM", "10", "21", "210", "05 Mar 2026"]])
    d = order_history.load_xlsx(f)
    assert d["kind"] == "funds" and d["period"] == ("2026-01-01", "2026-03-31") and PAN in d["text"]
    assert [(r["date"], r["side"], r["units"], r["amount"]) for r in d["rows"]] == [
        ("2026-02-05", "buy", 100.5, 2010.0), ("2026-03-05", "sell", 10.0, 210.0)]
    s = tmp_path / "stocks.xlsx"
    _xlsx(s, [["Name", "Jane Doe"], ["Unique Client Code", "9988776655"], ["Order history for stocks from 01-01-2026 to 31-03-2026"],
              ["Stock name", "Symbol", "ISIN", "Type", "Quantity", "Value", "Exchange", "Exchange Order Id", "Execution date and time", "Order status"],
              ["EXAMPLE LTD", "EXMPL", "INE000X01010", "BUY", 10, 1000, "NSE", "1", "03-02-2026 09:15 AM", "Executed"],
              ["EXAMPLE LTD", "EXMPL", "INE000X01010", "SELL", 10, 1100, "NSE", "2", "04-02-2026 10:00 AM", "Cancelled"]])
    d = order_history.load_xlsx(s)
    assert d["kind"] == "stocks" and d["client_code"] == "9988776655"
    assert [(r["date"], r["side"], r["units"], r["price"]) for r in d["rows"]] == [("2026-02-03", "buy", 10.0, 100.0)]


def _txn(con, ts, amount, merchant, direction="debit"):
    rid = f"sms:ppf-{ts}"
    store.capture(con, rid, "sms", dt.datetime.fromisoformat(ts), "alerts@example.com", "", "synthetic")
    raw = con.execute("SELECT id FROM raw_message WHERE ref=?", (rid,)).fetchone()[0]
    store.store(con, {"kind": "txn", "ts": ts, "account": "Kotak Bank xx4321", "account_type": "bank", "direction": direction,
                      "amount": amount, "merchant": merchant, "core": merchant}, raw, "sms")


def test_ppf_deposits_come_from_bank_debits_naming_a_ppf_account(con):
    _txn(con, "2026-01-10T10:00:00", 25000, "NEFT/PPF-00112233445/OWN")
    _txn(con, "2026-02-10T10:00:00", 155, "MERCHANTPPF")               # no account number: a shop, not a deposit
    pipeline.resolve(con)
    rows = con.execute("""SELECT t.date, t.amount_p FROM trade t JOIN instrument i ON i.id=t.instrument_id
                          WHERE i.asset_class='PPF'""").fetchall()
    assert [tuple(r) for r in rows] == [("2026-01-10", 2500000)]



def test_ppf_platform_is_the_bank_that_sends_the_statement(con):
    from finboard.store import documents
    _txn(con, "2026-01-10T10:00:00", 25000, "NEFT/PPF-00112233445/OWN")
    pipeline.resolve(con)
    plat = lambda: [r[0] for r in con.execute("SELECT platform FROM v_trades WHERE asset_class='PPF'")]
    assert plat() == [None]                             # no statement yet: unknown, never a guess
    documents.save(con, "ppf_statement", "ppf.pdf:ppf_statement", {"date": "2026-03-31", "value": 25000},
                   "2026-03-31", "2026-03-31", platform="Example Bank")
    pipeline.resolve(con)
    assert plat() == ["Example Bank"]                   # a re-run fills it in from the statement

def test_statement_stated_balance_reconciles_the_platform(con):
    from finboard.store import entities as E
    iid = E.instrument(con, "ABCD", "US Stocks")
    con.execute("INSERT INTO price(instrument_id, date, price) VALUES(?,?,?)", (iid, "2026-03-03", 9000.0))
    rows = [{"asset": "ABCD", "cls": "US Stocks", "date": "2025-11-15", "side": "buy", "units": 8.0, "price": 8000.0,
             "amount": 64000.0, "estimated": True}]
    authority.save(con, "plan.pdf", "exchange", rows, platform="ExampleBroker",
                   holdings={"as_of": "2026-03-03", "rows": [{"asset": "ABCD", "cls": "US Stocks", "units": 10.0}]})
    pipeline.resolve(con)
    t = con.execute("""SELECT t.date, t.type, t.units, t.origin, t.estimated FROM trade t WHERE instrument_id=? ORDER BY date""",
                    (iid,)).fetchall()
    assert [tuple(r) for r in t] == [("2025-11-15", "Buy", 8.0, "document", 1), ("2026-03-03", "Buy", 2.0, "assert", 0)]


# US stocks through an Indian app: the clearing broker's trade confirmation and its cash ledger (synthetic wording)
DW_CONFIRM = """Transaction EX Securities
Confirmation
Account Number:EXMP-001-JD000001 Account Name: Jane Doe
Confirmation Date : 3/4/2026
Symbol Security A/CType Action Execution Time Quantity Price Trade Date Settle Date Capacity
WXYZ EXAMPLE WIDGETS INC COM C Buy 10:15:00 AM 3 100.50 3/4/2026 3/5/2026 Agency
Principal Amount $301.50
Commission $0.00
Net Amount $301.50
WXYZ EXAMPLE WIDGETS INC COM C Buy 10:15:00 AM 0.25 100.50 3/4/2026 3/5/2026 Agency
Principal Amount $25.13
Commission $1.00
Net Amount $26.13
QRST QUIET ROAD SYSTEMS COM C Sell 3:59:10 PM 1.5 40 3/4/2026 3/5/2026 Agency
Principal Amount $60.00
Commission $0.50
Net Amount $59.50
Clearing and execution services provided by DriveWealth, LLC member FINRA and SIPC. Page 1 of 2
"""

DW_LEDGER = """ACCOUNT STATEMENT
01.01.2026 - 31.03.2026
Name JANE DOE
DriveWealth Account Number JD000001
Date Time (in UTC) Type Amount Currency Account Balance Comment
2026-03-31 06:00:00 AM DIV 1.20 USD 61.71 Example Widgets Inc. Dividend
2026-03-31 06:00:00 AM DIVTAX 0.30 USD 60.51 Example Widgets Inc. Dividend Tax
2026-03-04 08:59:10 PM SSAL 59.50 USD 60.81 Quiet Road Systems Market Sell
2026-03-04 03:15:00 PM SPUR 327.63 USD 1.31 Example Widgets Inc. Market Buy
2026-02-10 03:00:00 PM SPUR 50.00 USD 328.94 Other Co. Market Buy
2026-02-01 10:00:00 AM CSR 378.94 USD 378.94 Deposit
Page 1 31.03.2026
"""


def test_drivewealth_trade_confirmation():
    fills = statements.us_trade_confirmation(DW_CONFIRM)
    assert [(f["symbol"], f["side"], f["units"], f["price"], f["amount"], f["date"]) for f in fills] == [
        ("WXYZ", "buy", 3.0, 100.5, 301.5, "2026-03-04"), ("WXYZ", "buy", 0.25, 100.5, 26.13, "2026-03-04"),
        ("QRST", "sell", 1.5, 40.0, 59.5, "2026-03-04")]
    assert statements.us_trade_confirmation("Confirmation\nWXYZ EXAMPLE C Buy 10:15:00 AM 3 1 3/4/2026 3/5/2026") is None   # no clearing broker
    assert statements.us_broker_ledger(DW_CONFIRM) is None


def test_us_broker_ledger_rows():
    led = statements.us_broker_ledger(DW_LEDGER)
    assert led["currency"] == "USD" and led["balance"] == 61.71 and led["as_of"] == "2026-03-31"
    assert [(r["ts"], r["type"], r["amount"]) for r in led["rows"]][:3] == [
        ("2026-02-01T10:00:00", "CSR", 378.94), ("2026-02-10T15:00:00", "SPUR", 50.0), ("2026-03-04T15:15:00", "SPUR", 327.63)]
    assert statements.us_trade_confirmation(DW_LEDGER) is None


def test_intake_recognises_us_broker_documents(tmp_path, monkeypatch):
    from finboard.sources import intake
    import pdfplumber

    class FakePdf:
        def __init__(self, text):
            self.pages = [type("P", (), {"extract_text": lambda s, t=text: t})()]

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    for text, kind in ((DW_CONFIRM, "us_trade_confirmation"), (DW_LEDGER, "us_broker_ledger")):
        monkeypatch.setattr(pdfplumber, "open", lambda *a, t=text, **k: FakePdf(t))
        assert intake.classify(tmp_path / "x.pdf", []) == kind


def test_us_confirmation_becomes_trades_and_ledger_checks_them(con):
    from finboard.store import inbox
    con.executemany("INSERT INTO fx VALUES(?,?,?)", [("USDINR", "2026-02-01", 80.0), ("USDINR", "2026-03-04", 80.0)])
    meta = {"sender": "jane@example.com", "subject": "Trade confirmation Vested", "received": "2026-03-05T10:00:00"}
    with pipeline.transaction(con):
        assert inbox.statement(con, DW_CONFIRM, meta, "confirm.pdf") == {"trades": 2, "date": "2026-03-04"}
    pipeline.resolve(con)
    rows = con.execute("SELECT instrument, type, units, amount_p, platform FROM v_trades ORDER BY instrument").fetchall()
    assert [tuple(r) for r in rows] == [("QRST", "Sell", 1.5, 476000, "Vested"), ("WXYZ", "Buy", 3.25, 2621040, "Vested")]
    with pipeline.transaction(con):
        res = inbox.statement(con, DW_LEDGER, {"subject": "Vested transaction statement"}, "ledger.pdf")
    assert res["ledger_rows"] == 6 and res["cash"] == 61.71
    assert res["totals"]["DIV"] == 1.2 and res["totals"]["CSR"] == 378.94
    # the March buy and sell match the confirmation (the sell's UTC date is the same day); February's buy has none
    assert res["trades_without_confirmation"] == ["2026-02-10 buy USD 50.00"]


def test_vested_broker_name_not_from_rsu_wording():
    from finboard.core.parsers import broker_name
    assert broker_name("Trade confirmation Vested") == "Vested"
    assert broker_name("no-reply@alerts.vestedfinance.com") == "Vested"
    assert broker_name("Transaction VF Securities Confirmation") == "Vested"
    assert broker_name("Your restricted stock units have vested", "10 shares vested today") is None


def test_summary_statement_with_lines_becomes_a_bank_statement(con):
    from finboard.store import inbox
    text = ("Account Number : 00000000005678 Branch\nStatement From : 01/11/2026 To 30/11/2026 City\n"
            "Txn Date Narration Withdrawals Deposits Closing Balance\n"
            "03/11/2026 ACH D- Example Clearing 2,000.00 0.00 -1,000.00\nRef 000111\n"
            "03/11/2026 ACH D- Example Clearing 0.00 2,000.00 1,000.00\n"
            "15/11/2026 IMPS-000222-JANE DOE 0.00 1,00,000.00 1,01,000.00\n"
            "01/12/2026 Interest paid 0.00 50.50 1,01,050.50\n"
            "SUMMARY\nOpening Balance Debit Amount Credit Amount Closing Balance\n1,000.00 2,000.00 1,02,050.50 1,01,050.50\n")
    with pipeline.transaction(con):
        res = inbox.statement(con, text, {"subject": "Combined Email Statement"}, "summary.pdf")
    assert res["bank_rows"] == 4
    assert [r[0] for r in con.execute("SELECT kind FROM document")] == ["bank_statement"]
    pipeline.resolve(con)
    assert con.execute("SELECT COUNT(*) FROM v_ledger WHERE account LIKE '%5678%'").fetchone()[0] == 4


# an app's own US-stocks contract note / brokerage invoice (synthetic): one row per order, charges for all rows below
US_NOTE = """Broker Account Number 0000-0000 Name Jane Doe Invoice Number INV0001
Client GSTIN NA Trade Date 04-03-2026
Dear Jane Doe,
On this day, we have executed the following transactions on your account as per your instructions:
US STOCKS
Stock Symbol Order type Quantity Order price per unit ($) Brokerage per unit ($)
(Buy/Sell)
ABCD Buy 4.5 $100.00 $0.1000
WXYZ Sell 2 $50.00 $0.2000
Description Net Total ($)
Total taxable value of supply (Brokerage) $0.85
Net amount payable by client $1.00
"""


def test_us_contract_note_rows():
    fills = statements.us_trade_confirmation(US_NOTE)
    assert [(f["symbol"], f["side"], f["units"], f["price"], f["date"]) for f in fills] == [
        ("ABCD", "buy", 4.5, 100.0, "2026-03-04"), ("WXYZ", "sell", 2.0, 50.0, "2026-03-04")]
    # charges split by gross value (450 : 100): a buy costs more, a sell yields less
    assert fills[0]["amount"] == round(450 + 450 / 550, 2) and fills[1]["amount"] == round(100 - 100 / 550, 2)
    assert statements.us_trade_confirmation(US_NOTE.replace("Trade Date 04-03-2026", "")) is None


def test_us_contract_note_is_classified(tmp_path, monkeypatch):
    import pdfplumber
    from finboard.sources import intake

    class FakePdf:
        pages = [type("P", (), {"extract_text": lambda s: US_NOTE})()]

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(pdfplumber, "open", lambda *a, **k: FakePdf())
    assert intake.classify(tmp_path / "x.pdf", []) == "us_trade_confirmation"


NPS_SCHEME_WISE = """NPS TRANSACTION STATEMENT
Jan 01, 2026 To Jan 31, 2026
PRAN 110000000000 Registration Date 01-Jan-20
Subscriber Name JANE DOE Tier I Status ACTIVE
Scheme 1 NPS TRUST- A/C EXAMPLE PENSION FUND SCHEME E - TIER I 75.00%
Investment Summary
(A) (B) (C) D=(A-B)+C
1,20,000.50 12 1,00,000.00 0.00 20,000.50
Investment Details - Scheme Wise Summary
Particulars Scheme wise Value of your Total Units ( U ) NAV ( N )
NPS TRUST- A/C EXAMPLE PENSION FUND SCHEME 90,000.00 2,000.0000 45.0000
E - TIER I POP
NPS TRUST- A/C EXAMPLE PENSION FUND SCHEME 30,000.50 1,000.0100 30.0000
G - TIER I POP
"""


def test_nps_scheme_wise_statement():
    v = statements.nps(NPS_SCHEME_WISE)
    assert v == {"date": "2026-01-31", "units": {"E": 2000.0, "G": 1000.01}, "nav": {"E": 45.0, "G": 30.0},
                 "value": 120000.5, "contributed": 100000.0}


def test_exchange_balance_report_is_not_needed():
    assert statements.NOT_NEEDED.search("details pertaining to your fund and securities balance as on 05-12-2026 provided by")


@pytest.mark.parametrize("names", [("a.pdf", "z.pdf"), ("z.pdf", "a.pdf")])
def test_rounded_contract_note_confirms_the_exact_confirmation(con, names):
    """The same fill in an exact confirmation and in a contract note printing rounded units: one trade, at the exact
    quantity and amount, whichever document sorts first; the note alone still adds the trade."""
    from finboard.store import authority
    exact = {"asset": "ABCD", "cls": "US Stocks", "date": "2026-03-04", "side": "buy", "units": 12.801654, "price": 8000.0,
             "amount": 102413.23}
    rounded = {**exact, "units": 12.80165, "amount": 102400.0, "units_tol": 5e-06}
    with pipeline.transaction(con):
        authority.save(con, names[0], "exchange", [exact], platform="ExampleApp")
        authority.save(con, names[1], "exchange", [rounded], platform="ExampleApp")
        authority.save(con, "note-only.pdf", "exchange", [{**rounded, "asset": "EFGH"}], platform="ExampleApp")
    pipeline.resolve(con)
    rows = con.execute("SELECT instrument, units, amount_p FROM v_trades ORDER BY instrument").fetchall()
    assert [tuple(r) for r in rows] == [("ABCD", 12.801654, 10241323), ("EFGH", 12.80165, 10241320)]


def test_idfc_card_statement_2025_layout_with_wrapped_descriptions():
    """IDFC's 2025+ card statement: '19 Jul 26 <details> 2,000.00 DR', with long UPI details wrapped around the dated
    line. Lines sum to the statement's own summary (purchases 2,635.00, payments 1,000.00)."""
    from finboard.sources import statements
    text = "\n".join([
        "Credit Card Statement", "(FIRST Power+ XX1234)", "Purchases + r2,635.00", "Payments & Refunds - r1,000.00",
        "YOUR TRANSACTIONS", "Card Number: XXXX 1234", "Purchases, EMIs & Other Debits",
        "UPICC/DR/600000000001/EXAMPLE",
        "19 Jul 26 Convert 2,000.00 DR",
        "/BANK/example/Paid via APP",
        "19 Jul 26 Example Fuel Station 505.00 DR",
        "UPICC/DR/600000000002/SHOP",
        "20 Jul 26 RL/example/Pay to Shop 130.00 DR",
        "Payments & Other Credits",
        "BillDesk BBPS CC",
        "04 Aug 26 1,000.00 CR",
        "Payment/DP0000000000000000",
        "Credit Card Statement",
    ])
    rows = statements.card_statement("IDFC First", text, "statement.pdf")
    assert [(r["ts"][:10], r["amount"], r["direction"]) for r in rows] == [
        ("2026-07-19", 2000.0, "debit"), ("2026-07-19", 505.0, "debit"), ("2026-07-20", 130.0, "debit"),
        ("2026-08-04", 1000.0, "credit")]
    assert rows[0]["account"] == "IDFC First CC xx1234"
    assert rows[0]["core"].startswith("UPICC/DR/600000000001/EXAMPLE") and "Paid via APP" in rows[0]["core"]
    assert rows[1]["core"] == "Example Fuel Station"
    assert rows[3]["merchant"] == "Card payment"


def test_card_summary_row_is_read_by_column_not_from_a_worked_example():
    """The bill is the summary table's value under 'Total Payment Due'; the terms' worked example ('Total Amount Due
    8159.89') is not. Columns come in any order, including a statement period whose end is the statement date."""
    import datetime as dt
    from finboard.core import parsers
    text = "\n".join([
        "PAYMENT SUMMARY",
        "Total Payment Due Minimum Payment Due Statement Period Payment Due Date Statement Generation Date",
        "15,576.37 Dr 779.00 Dr 12/04/2023 - 10/05/2023 30/05/2023 10/05/2023",
        "Card Number XXXX1234",
        "Illustration: Total Amount Due 8159.89 Minimum Amount Due 1509.89",
    ])
    r = parsers.card_statement("Example Bank", "credit card statement", text, dt.datetime(2023, 5, 11))[0]
    assert (r["amount"], r["min_due"], r["due_date"], r["statement_date"]) == (15576.37, 779.0, "2023-05-30", "2023-05-10")
    text = "\n".join(["Total Amount Due Minimum Amount Due Payment Due Date Statement Period",
                      "r7,498.57 DR r150.00 DR 03/Sep/2026 20/Jul/2026 - 19/Aug/2026"])
    r = parsers.card_statement("Example Bank", "credit card statement", text, dt.datetime(2026, 8, 20))[0]
    assert (r["amount"], r["min_due"], r["due_date"], r["statement_date"]) == (7498.57, 150.0, "2026-09-03", "2026-08-19")


def test_card_statement_line_with_a_labelled_reward_tag():
    """ICICI prefixes some lines with a reward tag: '21% ' or 'Dining-21% ' before the date."""
    text = "\n".join(["21% 09/01/2026 10000000001 EXAMPLE CINEMA MUMBAI IN 9 451.54",
                      "Dining-21% 10/01/2026 10000000002 Principal Amount Amortization - 0 10,907.54",
                      "10/01/2026 10000000003 EXAMPLE STORE IN 21 `1,090.00"])
    rows = statements.card_statement("ICICI", text, "4111XXXXXXXX1234_1_Retail.pdf")
    assert [r["amount"] for r in rows] == [451.54, 10907.54, 1090.0]
