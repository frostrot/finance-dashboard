"""A synthetic schema-v3 database built with the real DDL and views (finboard.store.schema), filled through the base
tables so every figure the API returns is computed by the production views. All names and amounts are invented.

Story (dates relative to today, so the suite is stable whatever day it runs):
  14 months (13 back + current). One month (GAP months back) has no transactions at all (a data gap).
  Monthly: salary 100000 (NEFT), rent 25000 to a person (UPI), streaming 649 (card), groceries 3000 (card),
  cafe 1200 (card), an unclassified UPI spend 2000, and a card bill payment of 4849 (bank debit + card credit,
  linked as card_settlement). One refund of 500 on the card last month; one own-account transfer of 10000 recorded
  as spend but linked as own_transfer (internal).
  Investments: a monthly SIP of 10000 into an index fund (missing in the gap month), one stock bought 400 days ago
  and half sold 100 days ago, EPF contributions with an official valuation 60 days ago.
"""
import calendar
import datetime as dt
import sqlite3

TODAY = dt.date.today()
GAP = 8
BANK_NAME, CARD_NAME = "Axis Bank xx9999", "Example CC xx1234"


def months_ago(n, day):
    y, m = divmod(TODAY.year * 12 + TODAY.month - 1 - n, 12)
    return dt.date(y, m + 1, min(day, calendar.monthrange(y, m + 1)[1]))


def P(x):
    return int(round(x * 100))


def build(path):
    from finboard.store import schema
    con = sqlite3.connect(path, check_same_thread=False)
    con.row_factory = sqlite3.Row
    schema.create(con)
    q = con.execute
    q("INSERT INTO institution(id, name, kind) VALUES (1,'Axis','bank'), (2,'Example Card Co','bank'), (3,'Example App','broker'), "
      "(4,'Example Broker','broker'), (5,'EPFO','govt')")
    q("""INSERT INTO account(id, key, institution_id, type, name, last4) VALUES
         (1,'bank:axis:9999',1,'bank',?,'9999'), (2,'card:example:1234',2,'card',?,'1234'),
         (3,'platform:example app',3,'mf_platform','Example App',NULL), (4,'platform:example broker',4,'broker','Example Broker',NULL),
         (5,'platform:epfo',5,'epf','EPFO',NULL), (6,'bank:axis:8888',1,'bank','Axis Bank xx8888','8888')""", (BANK_NAME, CARD_NAME))
    cat = {r["name"]: r["id"] for r in q("SELECT id, name FROM category WHERE parent_id IS NOT NULL")}
    merchants = {}

    def merchant(name, kind="merchant"):
        if name not in merchants:
            merchants[name] = q("INSERT INTO merchant(key, name, kind) VALUES (?,?,?)",
                                (f"name:{name.lower()}", name, kind)).lastrowid
        return merchants[name]

    raw = q("""INSERT INTO raw_message(ref, channel, received, sender, body, captured)
               VALUES ('sms:1','sms',?, 'AX-BANK', 'synthetic', ?)""", (TODAY.isoformat() + 'T09:00:00', TODAY.isoformat() + 'T09:00:00')).lastrowid
    src = q("INSERT INTO source(key, kind, raw_message_id) VALUES ('raw:sms:1', 'raw_message', ?)", (raw,)).lastrowid
    ids = {}

    def txn(day, acct, direction, amount, kind, category, mname, rail, key=None, mkind="merchant"):
        if day > TODAY:
            return None
        tid = q("""INSERT INTO txn(uid, account_id, ts, direction, amount_p, merchant_id, merchant_raw, category_id, kind, rail, origin)
                   VALUES (?,?,?,?,?,?,?,?,?,?,'alert')""",
                (f"u{len(ids) + 1}-{acct}-{day}-{direction}-{mname}", acct, day.isoformat() + "T10:00:00", direction, P(amount),
                 merchant(mname, mkind), mname, cat[category], kind, rail)).lastrowid
        ids[key or f"_{tid}"] = tid
        q("INSERT INTO txn_source(txn_id, source_id, role) VALUES (?,?,'primary')", (tid, src))
        return tid

    for n in range(13, -1, -1):
        if n == GAP:
            continue
        txn(months_ago(n, 1), 1, "credit", 100000, "income", "Salary", "ACME PAYROLL", "neft", mkind="employer")
        txn(months_ago(n, 3), 1, "debit", 25000, "spend", "Rent & Housing", "JOHN LANDLORD", "upi", mkind="person")
        txn(months_ago(n, 5), 2, "debit", 649, "spend", "Entertainment", "NETFLIX.COM", "card")
        txn(months_ago(n, 10), 2, "debit", 3000, "spend", "Groceries", "SHOP NAME", "card")
        txn(months_ago(n, 12), 2, "debit", 1200, "spend", "Food & Dining", "CAFE ONE", "card")
        b = txn(months_ago(n, 15), 1, "debit", 4849, "card_payment", "Card Payments", "CARD BILL", "upi")
        c = txn(months_ago(n, 15), 2, "credit", 4849, "card_payment", "Card Payments", "PAYMENT RECEIVED", "card")
        if b and c:
            q("INSERT INTO link(kind, txn_id, other_txn_id, amount_p, rule) VALUES ('card_settlement',?,?,?,'amount')", (b, c, P(4849)))
        txn(months_ago(n, 20), 1, "debit", 2000, "spend", "Other", "RANDOM VPA", "upi")
    txn(months_ago(1, 22), 2, "credit", 500, "refund", "Refunds", "SHOP NAME", "card")
    out_ = txn(months_ago(2, 25), 1, "debit", 10000, "spend", "Paid to people", "JANE DOE", "imps", mkind="self")
    in_ = txn(months_ago(2, 25), 6, "credit", 10000, "transfer", "Own accounts", "JANE DOE", "imps", mkind="self")
    q("INSERT INTO link(kind, txn_id, other_txn_id, amount_p, rule) VALUES ('own_transfer',?,?,?,'amount')", (out_, in_, P(10000)))

    q("""INSERT INTO instrument(id, key, name, asset_class, sub_class, isin, provider) VALUES
         (1,'INF000000001','Example Index Fund','Mutual Funds','equity','INF000000001','mfapi'),
         (2,'INE000000001','EXAMPLE','Stocks','equity','INE000000001','yahoo'),
         (3,'EPF:EPF','EPF','EPF','retirement',NULL,'epf')""")
    tr = []
    for n in range(13, -1, -1):
        d = months_ago(n, 7)
        if n != GAP and d <= TODAY:
            px = 100 + 13 - n
            tr.append((3, 1, d.isoformat(), "SIP", 10000 / px, px, P(10000), "alert"))
    b, s = TODAY - dt.timedelta(days=400), TODAY - dt.timedelta(days=100)
    tr += [(4, 2, b.isoformat(), "Buy", 10, 500, P(5000), "document"), (4, 2, s.isoformat(), "Sell", 5, 700, P(3500), "document")]
    tr += [(5, 3, (TODAY - dt.timedelta(days=k)).isoformat(), "Buy", 5000, 1, P(5000), "epf") for k in (90, 60, 30)]
    con.executemany("INSERT INTO trade(uid, account_id, instrument_id, date, type, units, price, amount_p, origin) VALUES (?,?,?,?,?,?,?,?,?)",
                    [(f"t{i}",) + row for i, row in enumerate(tr)])
    px = [(1, months_ago(n, 7).isoformat(), 100 + 13 - n) for n in range(14, -1, -1) if months_ago(n, 7) < TODAY - dt.timedelta(days=1)]
    px += [(1, (TODAY - dt.timedelta(days=1)).isoformat(), 120), (2, b.isoformat(), 500), (2, s.isoformat(), 700),
           (2, (TODAY - dt.timedelta(days=1)).isoformat(), 800)]
    con.executemany("INSERT OR REPLACE INTO price(instrument_id, date, price) VALUES (?,?,?)", px)
    q("""INSERT INTO valuation(instrument_id, account_id, as_of, value_p, contributed_p, kind, detail)
         VALUES (3,5,?,?,?,'passbook','{"member": "XX0001"}')""", ((TODAY - dt.timedelta(days=60)).isoformat(), P(60000), P(50000)))
    q("INSERT INTO balance(account_id, ts, balance_p, kind) VALUES (1, ?, ?, 'statement')",
      ((TODAY - dt.timedelta(days=40)).isoformat() + "T23:59:59", P(200000)))
    stmt = TODAY - dt.timedelta(days=17)
    q("""INSERT INTO card_cycle(account_id, statement_date, due_date, total_due_p, min_due_p, credit_limit_p)
         VALUES (2, ?, ?, ?, ?, ?)""", (stmt.isoformat(), (TODAY + dt.timedelta(days=3)).isoformat(), P(6000), P(500), P(100000)))
    q("INSERT INTO runs(job, started, finished, ok, detail) VALUES ('tick', ?, ?, 1, '')", (TODAY.isoformat(), TODAY.isoformat()))
    con.commit()
    return con


def txn_id_where(con, merchant, month=None):
    sql = "SELECT id FROM v_ledger WHERE merchant=?" + (" AND month=?" if month else "") + " ORDER BY id LIMIT 1"
    return con.execute(sql, (merchant, month) if month else (merchant,)).fetchone()[0]
