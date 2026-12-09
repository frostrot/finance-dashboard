"""A demo database: a fictional person's 14 months of money, built through the real pipeline, so a new user sees a
working dashboard before connecting Gmail or SMS.

    python -m finboard demo [DIR] [--serve]

DIR (default data/demo) gets its own config.json and finboard.db; your config.json and database are never read or
touched. Everything is synthetic: the person (Jane Doe), employer, landlord, account numbers (XX1234), funds and tickers
are invented, and every figure comes from a seeded generator. Money enters the way real data does: SMS and mail in
the wordings the parsers know are captured with `store.process`, a broker tradebook is saved as a document, a bank
balance as a manual entry, and `pipeline.resolve` derives the ledger. Prices are written for the invented instruments,
so nothing is fetched from the network. Rebuilding (`python -m finboard rebuild` on the demo database) gives the
same ledger.

Serve it with `--serve`, or:
    FINBOARD_DB=DIR/finboard.db FINBOARD_CONFIG=DIR/config.json python -m finboard.api.server
The dashboard shows a "Demo data" banner while it reads a demo database (state demo=1)."""
import calendar
import datetime as dt
import json
import math
import os
import random
from pathlib import Path

SEED = 7
MONTHS = 14                       # 13 full months back + the current one
BANK_SMS, MF_MAIL, EPF_MAIL = "AX-AXISBK-S", "noreply@groww.in", "epfo@epfindia.gov.in"
BANK, CARD = "XX1234", "XX5678"

CONFIG = {
    "_readme": "Demo profile written by `python -m finboard demo`. Everything here is fictional.",
    "gmail": {"user": "", "accounts": []},
    "primary_accounts": {"Axis": "1234"},
    "self_patterns": ["^JANE DOE"],
    "category_rules": [{"kind": "income", "category": "Salary", "pattern": "ACME CORP"},
                       {"kind": "spend", "category": "Rent & Housing", "pattern": "^JOHN SMITH"}],
    "monthly_budget": {"Food & Dining": 9000, "Groceries": 8000, "Shopping": 6000},
    "target_allocation": {"Mutual Funds": 0.55, "Stocks": 0.2, "EPF": 0.15, "Cash": 0.1},
    "watch_folders": [],
    "ppf_rate": 0.071, "epf_rate": 0.0825,
}

# invented instruments: (name, asset class, price 400 days ago, yearly drift, wobble)
FUNDS = [("Example Nifty 50 Index Fund Direct Growth", 21.0, 0.11, 0.05, 15000),
         ("Example Flexi Cap Fund Direct Growth", 64.0, 0.14, 0.07, 7500),
         ("Example Short Duration Debt Fund Direct Growth", 31.0, 0.07, 0.005, 5000)]
STOCKS = [("ALPHAINFRA", 412.0, 0.18, 0.09), ("BETAPOWER", 1260.0, 0.06, 0.08), ("GAMMABANK", 905.0, 0.12, 0.06)]


def _months_ago(today, n, day):
    y, m = divmod(today.year * 12 + today.month - 1 - n, 12)
    return dt.date(y, m + 1, min(day, calendar.monthrange(y, m + 1)[1]))


def _price(start, drift, wobble, today, d, phase=0.0):
    """Deterministic price path: a steady drift with a slow wave on top."""
    t = (d - (today - dt.timedelta(days=400))).days / 365.0
    return round(start * (1 + drift) ** t * (1 + wobble * math.sin(6.0 * t + phase)), 4)


def _ddmmyy(d):
    return d.strftime("%d-%m-%y")


def _messages(today, rng):
    """(received datetime, channel, sender, subject, body) in the bank, fund-house and EPFO wordings the parsers know."""
    out = []

    def bank(d, direction, amount, info, hhmm="10:00"):
        when = dt.datetime.combine(d, dt.time.fromisoformat(hhmm))
        body = (f"{'Credit' if direction == 'credit' else 'Debit'} INR {amount:.2f}\nAxis Bank A/c {BANK}\n"
                f"{_ddmmyy(d)} {hhmm}:00\n{info}\nNot you? Call the bank")
        out.append((when, "sms", BANK_SMS, "", body))

    def card(d, amount, merchant, hhmm="19:30"):
        when = dt.datetime.combine(d, dt.time.fromisoformat(hhmm))
        out.append((when, "sms", BANK_SMS, "", f"Spent INR {amount:.2f} using Axis Bank Credit Card no. {CARD} on {_ddmmyy(d)} "
                                               f"{hhmm}:00 IST at {merchant}. Avl limit: INR 150000"))

    upi_n = [600000000000]

    def upi(d, amount, payee, direction="debit", hhmm="13:00", person=False):
        upi_n[0] += 1                             # every UPI payment has its own reference number
        bank(d, direction, amount, f"UPI/{'P2A' if person else 'P2M'}/{upi_n[0]}/{payee}", hhmm)

    for n in range(MONTHS - 1, -1, -1):
        def on(day):
            return _months_ago(today, n, day)

        def past(d):
            return d < today

        salary = 120000 if n >= 6 else 132000      # a raise six months ago
        if past(on(1)):
            bank(on(1), "credit", salary, "NEFT/HDFCH000000/ACME CORP SALARY", "09:05")
        if n == 9 and past(on(28)):
            bank(on(28), "credit", 85000, "NEFT/HDFCH000000/ACME CORP BONUS", "11:20")
        if past(on(3)):
            upi(on(3), 30000, "JOHN SMITH", hhmm="08:40", person=True)                    # rent, to the landlord
        if past(on(4)):
            upi(on(4), 1499, "AIRTEL BROADBAND", hhmm="21:10")
        if past(on(9)):
            upi(on(9), 2350 + rng.randint(-400, 600), "CITY ELECTRICITY BOARD", hhmm="18:00")
        # SIP debits from the bank (the fund platform's collection account) on the 7th; units arrive two days later
        for fund, _, _, _, sip in FUNDS:
            d = on(7)
            if past(d):
                bank(d, "debit", sip, "ACH-DR-NEXTBILLION TECHNOLOGY", "06:30")
        # card spends
        merchants = [("NETFLIX.COM", 649, 649, 5, "21:00"), ("SPOTIFY INDIA", 119, 119, 12, "09:00")]
        for name, lo, hi, day, hhmm in merchants:
            d = on(day)
            if past(d):
                card(d, rng.randint(lo, hi), name, hhmm)
        for _ in range(rng.randint(4, 6)):
            d = on(rng.randint(1, 28))
            if past(d):
                card(d, rng.randint(600, 2600), rng.choice(["BIGBASKET", "ZEPTO MARKETPLACE", "DMART READY"]), "18:15")
        for _ in range(rng.randint(3, 6)):
            d = on(rng.randint(1, 28))
            if past(d):
                card(d, rng.randint(250, 1800), rng.choice(["SWIGGY", "ZOMATO", "CAFE COFFEE DAY", "BIRYANI HOUSE"]), "20:45")
        for _ in range(rng.randint(1, 3)):
            d = on(rng.randint(1, 28))
            if past(d):
                card(d, rng.randint(700, 5500), rng.choice(["AMAZON PAY INDIA", "MYNTRA", "DECATHLON"]), "16:00")
        for _ in range(rng.randint(2, 4)):
            d = on(rng.randint(1, 28))
            if past(d):
                card(d, rng.randint(150, 650), rng.choice(["UBER INDIA", "RAPIDO", "NAMMA METRO"]), "09:20")
        if n in (11, 4) and past(on(17)):
            card(on(17), 14850 if n == 11 else 22400, "INDIGO AIRLINES", "12:00")             # two trips a year
            card(on(19), 9800 if n == 11 else 12600, "BOOKING.COM HOTEL", "12:05")
        if n % 3 == 0 and past(on(22)):
            card(on(22), 2100 + rng.randint(0, 1200), "APOLLO PHARMACY", "19:00")
        # small UPI spends straight from the bank
        for _ in range(rng.randint(5, 9)):
            d = on(rng.randint(1, 28))
            if past(d):
                upi(d, rng.randint(40, 450), rng.choice(["CHAAYOS CAFE", "SHARMA KIRANA STORE", "FRESH DAIRY MILK", "HPCL PETROL PUMP"]))
        if n == 5 and past(on(14)):
            upi(on(14), 25000, "JANE DOE", person=True)                                     # to her own account elsewhere: not spending
        if n in (8, 2) and past(on(24)):                                  # card cashback, twice a year
            out.append((dt.datetime.combine(on(24), dt.time(11, 0)), "sms", BANK_SMS, "",
                        f"INR {rng.randint(400, 900)} has been credited to your Axis Bank Credit Card {CARD} towards your last month spends"))
    # the card: statement on the 20th for the spends before it, paid from the bank on the 2nd of the next month
    # (the cycle ends on the statement day; cashback lowers the next bill, the full bill is paid each month)
    spends = {}
    for when, _, _, _, body in out:
        sign = 1 if body.startswith("Spent INR") else -1 if "credited to your Axis Bank Credit Card" in body else 0
        if sign:
            stmt = when.date().replace(day=20) if when.day <= 20 else _months_ago(when.date(), -1, 20)
            spends[stmt] = round(spends.get(stmt, 0) + sign * float(body.split()[2 if sign > 0 else 1]), 2)
    for stmt, total in sorted(spends.items()):
        due = stmt + dt.timedelta(days=18)
        if stmt >= today:
            continue
        out.append((dt.datetime.combine(stmt, dt.time(8, 0)), "sms", BANK_SMS, "",
                    f"Axis Bank Credit Card {CARD} Statement is sent to your registered email. Total of Rs {total:,.2f} or minimum "
                    f"of Rs {round(total * 0.05):,.2f} is due by {due.strftime('%d-%b-%y').upper()}."))
        pay = stmt + dt.timedelta(days=12)
        if pay < today:
            bank(pay, "debit", total, f"CC PAYMENT {CARD} AXIS CREDIT CARD", "10:30")
            out.append((dt.datetime.combine(pay, dt.time(10, 45)), "sms", BANK_SMS, "",
                        f"Payment of INR {total:.2f} has been received towards your Axis Bank Credit Card {CARD} on {_ddmmyy(pay)}"))
    # EPF: contribution SMS on the 15th, balance growing
    bal = 180000
    for n in range(MONTHS - 1, -1, -1):
        d = _months_ago(today, n, 15)
        if d >= today:
            continue
        bal += 14400
        due = _months_ago(today, n + 1, 1).strftime("%b-%y")
        out.append((dt.datetime.combine(d, dt.time(12, 0)), "email", EPF_MAIL, "",
                    f"Dear XXXXXXXX1234, your passbook balance against ABCDE**************1234 is Rs. {bal:,}/-. "
                    f"Contribution of Rs. 14,400/- for due month {due} has been received."))
    return out


def _fund_mails(today):
    out = []
    for i, (fund, start, drift, wob, sip) in enumerate(FUNDS):
        for n in range(MONTHS - 1, -1, -1):
            d = _months_ago(today, n, 9)
            if d >= today:
                continue
            nav = _price(start, drift, wob, today, d, phase=i)
            units = round(sip / nav, 4)
            body = (f"Hello Jane Doe, It's done! Mutual fund units have been allocated to your portfolio. SCHEME NAME {fund} "
                    f"SIP AMOUNT ₹{sip:.2f} UNITS ALLOCATED {units} NAV {nav} ORDER ID GME{d:%y%m%d}{i:04d} VIEW ORDER")
            out.append((dt.datetime.combine(d, dt.time(18, 0)), "email", MF_MAIL, "SIP: Units allocated", body))
    return out


def _tradebook(today):
    """A broker tradebook (the document a user downloads): buys over the year, one partial sale."""
    rows = []
    plan = [("ALPHAINFRA", 380, "buy", 40), ("BETAPOWER", 300, "buy", 12), ("GAMMABANK", 250, "buy", 25),
            ("ALPHAINFRA", 180, "buy", 20), ("GAMMABANK", 120, "buy", 15), ("ALPHAINFRA", 60, "sell", 25)]
    for k, (sym, ago, side, units) in enumerate(plan):
        start, drift, wob = next((s, d, w) for n, s, d, w in STOCKS if n == sym)
        d = today - dt.timedelta(days=ago)
        while d.weekday() >= 5:
            d -= dt.timedelta(days=1)
        px = round(_price(start, drift, wob, today, d, phase=k % 3), 2)
        rows.append({"asset": sym, "cls": "Stocks", "date": d.isoformat(), "side": side, "units": units, "price": px,
                     "amount": round(px * units, 2), "trade_id": f"DEMO{k:04d}", "platform": "Zerodha"})
    return rows


def _prices(con, today):
    """Weekday prices for the invented instruments (400 days), so valuations and the net-worth history need no feed."""
    from .store import entities as E
    from .store.prices import _put
    series = [(E.find_instrument(con, f), s, d, w, i) for i, (f, s, d, w, _) in enumerate(FUNDS)]
    for sym, s, d, w in STOCKS:
        series.append((E.find_instrument(con, sym), s, d, w, None))
    n = 0
    for iid, s, d, w, phase in series:
        if not iid:
            continue
        day = today - dt.timedelta(days=400)
        while day <= today:
            if day.weekday() < 5 or day == today:
                _put(con, iid, day.isoformat(), _price(s, d, w, today, day, phase=phase if phase is not None else 0.0))
                n += 1
            day += dt.timedelta(days=1)
    return n


def build(home, today=None):
    """Write home/config.json and home/finboard.db (replacing an earlier demo there). Returns a summary dict."""
    from .core import config
    home = Path(home)
    home.mkdir(parents=True, exist_ok=True)
    db, cfg = home / "finboard.db", home / "config.json"
    if db.exists() and not _is_demo(db):
        raise SystemExit(f"{db} exists and is not a demo database; choose another folder")
    for p in (db, Path(f"{db}-wal"), Path(f"{db}-shm")):
        if p.exists():
            p.unlink()
    cfg.write_text(json.dumps(CONFIG, indent=2) + "\n")
    config.CONFIG = cfg                         # this process reads the demo profile only

    from .store import authority, documents, entities as E, pipeline, store
    today = today or dt.date.today()
    rng = random.Random(SEED)
    con = pipeline.connect(db)
    with pipeline.transaction(con):
        for fund, *_ in FUNDS:                  # register the invented funds so no fund search goes to the network
            E.instrument(con, fund, "Mutual Funds", "manual")
        for sym, *_ in STOCKS:
            E.instrument(con, sym, "Stocks", "manual", symbol="")
    msgs = sorted(_messages(today, rng) + _fund_mails(today), key=lambda m: m[0])
    for i, (when, channel, sender, subject, body) in enumerate(msgs):
        ref = f"demo:{channel}:{i:05d}" if channel == "sms" else f"<demo-{i:05d}@example.com>"
        store.process(con, ref, channel, when, sender, subject, body)
    with pipeline.transaction(con):
        rows = _tradebook(today)
        authority.save(con, "demo:tradebook", "tradebook", rows, date_from=rows[0]["date"], date_to=today.isoformat(),
                       assets=[s for s, *_ in STOCKS], platform="Zerodha", file_name="demo-tradebook.csv")
        documents.manual_balance(con, f"Axis Bank xx{BANK[-4:]}", 184250.0, as_of=today.isoformat(), note="demo")
        n_px = _prices(con, today)
        pipeline.set_state(con, "demo", "1")
    out = pipeline.resolve(con)
    s = {"database": str(db), "config": str(cfg), "messages": len(msgs), "prices": n_px,
         "transactions": con.execute("SELECT COUNT(*) FROM v_ledger").fetchone()[0],
         "trades": con.execute("SELECT COUNT(*) FROM v_trades").fetchone()[0],
         "unparsed": con.execute("SELECT COUNT(*) FROM unparsed").fetchone()[0],
         "violations": out.get("violations"), "materialize_error": out.get("materialize_error")}
    con.close()
    return s


def _is_demo(db):
    import sqlite3
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        r = con.execute("SELECT v FROM state WHERE k='demo'").fetchone()
        con.close()
        return bool(r and r[0] == "1")
    except sqlite3.Error:
        return False


def main(args):
    from .core.config import DATA
    pos = [a for a in args if not a.startswith("--")]
    home = Path(pos[0]) if pos else DATA / "demo"
    s = build(home)
    os.environ["FINBOARD_CONFIG"], os.environ["FINBOARD_DB"] = s["config"], s["database"]     # for --serve
    print(json.dumps(s, indent=2))
    env = f"FINBOARD_DB={s['database']} FINBOARD_CONFIG={s['config']}"
    if "--serve" not in args:
        print(f"\nDemo ready. Open it with:\n  {env} python -m finboard.api.server\nthen http://127.0.0.1:8765")
        return
    from .api import server
    print(f"\nServing the demo at http://127.0.0.1:{server.port()} (Ctrl-C to stop)")
    server.main()
