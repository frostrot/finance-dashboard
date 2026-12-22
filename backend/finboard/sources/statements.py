"""Non-CAS statement PDFs, as pure parsers: text in, parsed rows out (storage is finboard/store/inbox.py).

    NSE_ROW              exchange trade confirmation rows ("Trades executed")
    card_statement()     credit card statement lines
    ppf() / nps()        PPF / NPS statement values
    account_statement()  bank account statement lines (amount and direction from the running balance)
    SUMMARY              relationship summaries, which are not statements
"""
import datetime as dt
import re


def money(s):
    return float(s.replace(",", "").rstrip("."))


# ---------------------------------------------------------------- NSE "Trades executed"
# one row per fill: "<sr> <trade no> <client code> <B|S> <company> <SYMBOL> EQ <series> <time> <qty> <price> <value>"
# (client code format differs by broker, so it is matched loosely)
NSE_ROW = re.compile(r"\d+ .+? [A-Z0-9]{3,} (?P<side>[BS]) (?P<name>.+?) (?P<sym>[A-Z0-9&-]+) EQ \S+ "
                     r"(?P<time>\d{1,2}:\d\d:\d\d [AP]M) (?P<qty>\d+) (?P<px>[\d.]+) (?P<val>[\d.]+)")


# ---------------------------------------------------------------- credit cards
def _card_last4(text, fname=""):
    """Card number: from the file name (ICICI '4111XXXXXXXX1234_...'), IDFC's '(FIRST Power+ XX1234)', or a masked
    16-digit number. Never a transaction reference."""
    for pat in (r"\d{4}X{6,8}(\d{4})", r"\(.*?XX(\d{4})\)", r"\b\d{4,6}[*X]{6,8}(\d{4})\b", r"Card (?:No|Number)[:.]? ?[*X\d ]+?(\d{4})\b"):
        m = re.search(pat, fname) or re.search(pat, text)
        if m:
            return m.group(1)
    return "????"


def card_statement(bank, text, fname):
    """Statement lines -> [{ts, account, direction, amount, merchant, core}] (opening/closing/total lines dropped)."""
    l4 = _card_last4(text, fname)
    rows = []
    lines = text.splitlines()
    for i, ln in enumerate(lines):
        ln = re.sub(r"^(?:[A-Za-z][A-Za-z &/]*-)?\d+% (?=\d\d/)", "", ln.strip())   # reward tag: "21% ", "Dining-21% "
        if bank == "Axis":
            m = re.match(r"(\d\d/\d\d/\d{4}) (.+?) ([\d,]+\.\d\d) (Dr|Cr)(?: [\d,.]+ (?:Dr|Cr))?$", ln)
            if m:
                rows.append((m.group(1), m.group(2), money(m.group(3)), m.group(4) == "Cr"))
        elif bank == "ICICI":
            m = re.match(r"(\d\d/\d\d/\d{4}) \d{6,} (.+?)(?: -?\d+)? [`₹W]?([\d,]+\.\d\d)( CR)?$", ln)
            if m:
                rows.append((m.group(1), m.group(2), money(m.group(3)), bool(m.group(4))))
        elif bank not in ("Axis", "ICICI", "IDFC First"):          # any other issuer: date, description, amount, Dr/Cr
            m = re.match(r"(\d\d[/-]\d\d[/-]\d{4}) (.+?) ([\d,]+\.\d\d)\s*(Dr|Cr|DR|CR)?\.?$", ln)
            if m:
                rows.append((m.group(1).replace("-", "/"), m.group(2), money(m.group(3)), (m.group(4) or "").upper() == "CR"))
        elif bank == "IDFC First":
            m = re.match(r"(\d\d/\d\d/\d{4}) ?(.*?) ?([\d,]+\.\d\d) (DR|CR)$", ln)
            if m:
                desc = m.group(2) or (lines[i + 1].strip() if i + 1 < len(lines) else "")
                rows.append((m.group(1), desc, money(m.group(3)), m.group(4) == "CR"))
                continue
            # 2025+ layout: "19 Jul 26 <details> 2,000.00 DR"; a long description wraps around the dated line (its
            # start on the line above, its end on the line below)
            m = re.match(r"(\d\d) ([A-Z][a-z]{2}) (\d\d) ?(.*?) ?([\d,]+\.\d\d) (DR|CR)$", ln)
            if m:
                d = dt.datetime.strptime(f"{m.group(1)} {m.group(2)} {m.group(3)}", "%d %b %y").strftime("%d/%m/%Y")
                prev = lines[i - 1].strip() if i else ""
                nxt = lines[i + 1].strip() if i + 1 < len(lines) else ""
                dated = lambda x: re.match(r"\d\d [A-Z][a-z]{2} \d\d ", x)
                before = prev if prev and not dated(prev) and re.match(r"(UPICC|UPI|NEFT|IMPS|BillDesk|POS)\b", prev) else ""
                after = nxt if nxt and not dated(nxt) and not re.match(r"(UPICC|Payments? &|Purchases|Credit Card Statement|Card Number)", nxt) and "/" in nxt else ""
                desc = " ".join(x for x in (before, m.group(4), after) if x)
                rows.append((d, desc, money(m.group(5)), m.group(6) == "CR"))
    out = []
    for d, desc, amt, credit in rows:
        if re.search(r"opening balance|closing balance|total", desc, re.I):
            continue
        ts = dt.datetime.strptime(d, "%d/%m/%Y").isoformat()
        merchant = re.sub(r"^UPICC/\w+/\d+/\w+/", "", desc).strip()[:60] or "Card transaction"
        if credit and re.search(r"payment|BBPS|received|autopay", desc, re.I):
            merchant = "Card payment"
        rec = {"kind": "txn", "ts": ts, "account": f"{bank} CC xx{l4}", "account_type": "card",
               "direction": "credit" if credit else "debit", "amount": amt, "currency": "INR",
               "merchant": merchant, "core": desc}
        out.append(rec)
    return out


# ---------------------------------------------------------------- PPF / NPS / bank
def ppf(text):
    """PPF statement -> {date, value} or None."""
    m = re.search(r"current value of investment in your Public Provident Fund.*?is INR ([\d,.]+)", text, re.S)
    d = re.search(r"(\d\d-\d\d-\d{4})", text)
    if not m:
        return None
    date = dt.datetime.strptime(d.group(1), "%d-%m-%Y").date().isoformat() if d else dt.date.today().isoformat()
    return {"date": date, "value": money(m.group(1))}


NPS_CODES = {"E": "SM008001", "C": "SM008002", "G": "SM008003", "A": "SM008008"}


# Protean's layout since 2026: "Investment Details - Scheme Wise Summary" with one row per scheme,
# "<scheme name> SCHEME <value> <units> <NAV>" and the scheme letter on the next line ("E - TIER I POP"); the period
# "Nov 01, 2026 To Nov 30, 2026"; the investment summary row "<value> <no. of contributions> <contributed> <withdrawn> <gain>"
_NPS_SCHEME_ROW = re.compile(r"SCHEME ([\d,]+\.\d+) ([\d,]+\.\d+) ([\d.]+)\s*\n\s*([ECGA]) - TIER I\b")
_NPS_PERIOD = re.compile(r"\b[A-Z][a-z]{2} \d{1,2}, \d{4} To ([A-Z][a-z]{2} \d{1,2}, \d{4})")
_NPS_SUMMARY = re.compile(r"D=\(A-B\)\+C\s*\n\s*([\d,]+\.\d+) (\d+) ([\d,]+\.\d+) ([\d,]+\.\d+)")


def _nps_scheme_summary(text):
    rows = _NPS_SCHEME_ROW.findall(text)
    p = _NPS_PERIOD.search(text)
    if not (rows and p):
        return None
    s = _NPS_SUMMARY.search(text)
    return {"date": dt.datetime.strptime(p.group(1), "%b %d, %Y").date().isoformat(),
            "units": {sch: money(u) for _v, u, _n, sch in rows},
            "nav": {sch: float(n) for _v, _u, n, sch in rows},
            "value": money(s.group(1)) if s else round(sum(money(v) for v, *_ in rows), 2),
            "contributed": money(s.group(3)) if s else None}


def nps(text):
    """NPS transaction statement -> {date, units: {scheme: units}, nav, value, contributed} or None."""
    new = _nps_scheme_summary(text)
    if new:
        return new
    d = re.search(r"NAV as on (\d{1,2}-\w{3}-\d{2})", text)
    u = re.search(r"Total Units U ([\d.]+)(?: ([\d.]+))?(?: ([\d.]+))?(?: ([\d.]+))?", text)
    navs = re.search(r"NAV as on \S+ N ([\d.]+)(?: ([\d.]+))?(?: ([\d.]+))?(?: ([\d.]+))?", text)
    schemes = re.findall(r"SCHEME ([ECGA]) - TIER I", text)
    contrib = re.search(r"\(in Rs\) No of Contributions .*?\n?([\d.]+) (\d+) ([\d.]+)", text)
    if not (d and u and schemes):
        return None
    return {"date": dt.datetime.strptime(d.group(1), "%d-%b-%y").date().isoformat(),
            "units": {s_: float(x) for s_, x in zip(schemes, u.groups()) if x},
            "nav": {s_: float(x) for s_, x in zip(schemes, navs.groups()) if x} if navs else {},
            "value": float(contrib.group(1)) if contrib else None, "contributed": float(contrib.group(3)) if contrib else None}


def closing_balance(bank, text):
    """Account summary with only totals -> {account, ts, balance} or None."""
    m = re.findall(r"Total ([\d,.]+) ([\d,.]+) ([\d,.]+)", text)
    p = re.search(r"Statement from (\d\d-\d\d-\d{4}) To (\d\d-\d\d-\d{4})", text)
    cid = re.search(r"Customer ID: ?\w*?(\d{4})\b", text)
    if not (m and p):
        return None
    return {"account": f"{bank} Bank xx{cid.group(1) if cid else '????'}",
            "ts": dt.datetime.strptime(p.group(2), "%d-%m-%Y").isoformat(), "balance": money(m[-1][2])}


# ---------------------------------------------------------------- US clearing-broker trade confirmation
# Alpaca Securities' daily confirmation, which Indian apps offering US stocks pass on: "SYMBOL: ABCD" then per fill
# "buy 6 USD 156.000000 -936.00 commission: -938.36 Nov 17, 2026" (side, qty, currency, price, gross, net, trade date)
_US_SYMBOL = re.compile(r"^SYMBOL: ([A-Z][A-Z0-9.]{0,9})\s*$", re.M)
_US_FILL = re.compile(r"^(buy|sell) ([\d.]+) ([A-Z]{3}) ([\d.]+) (-?[\d,.]+) (?:commission: )?(-?[\d,.]+) ([A-Z][a-z]{2} \d{1,2}, \d{4})", re.M)


# DriveWealth's confirmation, which apps such as Vested pass on: one line per fill, then its money block ending in
# "Net Amount $343.57" (principal plus commission and fees for a buy, minus them for a sell):
# "ABCD EXAMPLE CORP COM C Buy 9:38:03 AM 2 171.784 4/9/2025 4/10/2025 Agency" (symbol, security, account type, action,
# execution time, quantity, price, trade date, settle date, capacity)
_DW_FILL = re.compile(r"^([A-Z][A-Z0-9.]{0,9}) .+? (Buy|Sell) \d{1,2}:\d\d:\d\d [AP]M ([\d.]+) ([\d.]+) (\d{1,2}/\d{1,2}/\d{4}) "
                      r"\d{1,2}/\d{1,2}/\d{4}\b", re.M)
_DW_NET = re.compile(r"Net Amount\s*\$\s*([\d,]+\.\d{2})")


def _drivewealth_fills(text):
    fills = list(_DW_FILL.finditer(text))
    out = []
    for i, f in enumerate(fills):
        net = _DW_NET.search(text, f.end(), fills[i + 1].start() if i + 1 < len(fills) else len(text))
        units, price = float(f.group(3)), float(f.group(4))
        out.append({"symbol": f.group(1), "side": f.group(2).lower(), "units": units, "currency": "USD", "price": price,
                    "amount": money(net.group(1)) if net else round(units * price, 2),
                    "date": dt.datetime.strptime(f.group(5), "%m/%d/%Y").date().isoformat()})
    return out


# The app's own contract note / brokerage invoice for US stocks: "we have executed the following transactions", a
# "Trade Date DD-MM-YYYY", then one row per order "ABCD Buy 15.98392 $125.00 $0.1250" (symbol, side, quantity, average
# fill price, brokerage per unit) and "Net amount payable by client $2.36" (brokerage plus tax on it, for all rows).
_NOTE_HEAD = re.compile(r"executed the following transactions.*?Stock Symbol\s+Order type", re.S | re.I)
_NOTE_DATE = re.compile(r"Trade Date[:\s]+(\d{2})[-/](\d{2})[-/](\d{4})")
_NOTE_ROW = re.compile(r"^([A-Z][A-Z0-9.]{0,9}) (Buy|Sell) ([\d,]*\.?\d+) \$\s?([\d,]*\.?\d+) \$\s?([\d,]*\.?\d+)\s*$", re.M | re.I)
_NOTE_PAYABLE = re.compile(r"Net amount payable by (?:the )?client\s*\$\s?([\d,]*\.?\d+)", re.I)


def _us_contract_note(text):
    d = _NOTE_DATE.search(text)
    rows = _NOTE_ROW.findall(text)
    if not (d and rows):
        return None
    day = dt.date(int(d.group(3)), int(d.group(2)), int(d.group(1))).isoformat()
    gross = [money(q) * money(p) for _s, _side, q, p, _b in rows]
    charges = _NOTE_PAYABLE.search(text)
    charges = money(charges.group(1)) if charges else sum(money(q) * money(b) for _s, _side, q, _p, b in rows)
    out = []
    for (sym, side, q, p, _b), g in zip(rows, gross):
        share = charges * g / sum(gross) if sum(gross) else 0.0
        decimals = len(q.split(".")[1]) if "." in q else 0
        out.append({"symbol": sym, "side": side.lower(), "units": money(q), "currency": "USD", "price": money(p),
                    "amount": round(g + share if side.lower() == "buy" else g - share, 2), "date": day,
                    "units_tol": 0.5 * 10 ** -decimals})     # quantities are printed rounded
    return out


def us_trade_confirmation(text):
    """[{symbol, side, units, price, amount (net, incl. commission), currency, date}] or None if not such a confirmation
    (Alpaca's or DriveWealth's, the two clearing brokers behind Indian apps offering US stocks, or the app's own
    contract note)."""
    if re.search(r"DriveWealth", text) and re.search(r"Confirmation", text) and _DW_FILL.search(text):
        return _drivewealth_fills(text)
    if _NOTE_HEAD.search(text):
        note = _us_contract_note(text)
        if note:
            return note
    if not re.search(r"Alpaca", text) or not _US_SYMBOL.search(text):
        return None
    syms = list(_US_SYMBOL.finditer(text))
    out = []
    for i, s in enumerate(syms):
        part = text[s.end(): syms[i + 1].start() if i + 1 < len(syms) else len(text)]
        for f in _US_FILL.finditer(part):
            out.append({"symbol": s.group(1), "side": f.group(1), "units": float(f.group(2)), "currency": f.group(3),
                        "price": float(f.group(4)), "amount": abs(money(f.group(6))),
                        "date": dt.datetime.strptime(f.group(7), "%b %d, %Y").date().isoformat()})
    return out


# ---------------------------------------------------------------- US broker cash ledger (DriveWealth account statement)
# "Date Time (in UTC) Type Amount Currency Account Balance Comment", then rows such as
# "2025-04-09 01:38:03 PM SPUR 435.27 USD 0.00 Example Corp Market Buy". Types: CSR deposit, CSD withdrawal, SPUR buy,
# SSAL sell, DIV/DIVM dividend, DIVTAX dividend tax, INT interest, FEE fees, JNLC bonus/journal, ... The ledger has amounts
# but no share counts, so it never creates trades; its buys and sells are checked against the trade confirmations.
_LEDGER_HEAD = re.compile(r"Date Time \(in UTC\)\s+Type\s+Amount\s+Currency\s+Account Balance", re.I)
_LEDGER_ROW = re.compile(r"^(\d{4}-\d\d-\d\d) (\d{1,2}:\d\d:\d\d [AP]M) ([A-Z_]+) (-?[\d,]*\.?\d+) ([A-Z]{3}) (-?[\d,]*\.?\d+)(?: (.*))?$", re.M)
_LEDGER_ACCT = re.compile(r"Account Number\s*:?\s*([A-Z0-9-]{6,})")


def us_broker_ledger(text):
    """-> {account, currency, rows: [{ts (UTC), type, amount, balance, comment}], balance, as_of} or None."""
    if not _LEDGER_HEAD.search(text):
        return None
    rows = []
    for r in _LEDGER_ROW.finditer(text):
        ts = dt.datetime.strptime(f"{r.group(1)} {r.group(2)}", "%Y-%m-%d %I:%M:%S %p")
        rows.append({"ts": ts.isoformat(), "type": r.group(3), "amount": money(r.group(4)), "currency": r.group(5),
                     "balance": money(r.group(6)), "comment": (r.group(7) or "").strip()})
    if not rows:
        return None
    # the closing balance is the latest row as printed (newest-first or oldest-first; rows of one second keep their order)
    last = rows[0] if rows[0]["ts"] >= rows[-1]["ts"] else rows[-1]
    rows.sort(key=lambda x: x["ts"])
    acct = _LEDGER_ACCT.search(text)
    return {"account": acct.group(1) if acct else None, "currency": last["currency"], "rows": rows,
            "balance": last["balance"], "as_of": last["ts"][:10]}


# ---------------------------------------------------------------- employee stock plan (RSU) account page
# A stock-plan account printed from the broker's site: "Stock Plan (ABCD) ... Total Account Value $15,662.93 ... ABCD
# $188.71", and an Orders table whose rows read "Restricted Stock 08/21/2024 Sell Restricted Stock Mkt 13 4 13"
# (shares released, shares sold to cover tax, quantity). Each release keeps released - sold shares.
_PLAN = re.compile(r"Stock Plan \(([A-Z][A-Z0-9.]{0,9})\)")
_PLAN_VALUE = re.compile(r"Total Account Value[^$]{0,6}\$([\d,]+\.\d{2})")
_PLAN_REFRESH = re.compile(r"Last Refresh:\s*([A-Z][a-z]+ \d{1,2}, \d{4})")
_PLAN_ORDER = re.compile(r"Restricted Stock (\d\d/\d\d/\d{4}) Sell Restricted Stock \w+ (\d+(?:\.\d+)?) (\d+(?:\.\d+)?) (\d+(?:\.\d+)?)")


def stock_plan(text):
    """-> {symbol, as_of, value, price, units, releases: [{date, released, sold}]} or None."""
    m = _PLAN.search(text)
    if not m or not _PLAN_VALUE.search(text):
        return None
    sym = m.group(1)
    px = re.search(r"^" + re.escape(sym) + r"\s*\n\$([\d,]+\.\d{2})", text, re.M)
    value = money(_PLAN_VALUE.search(text).group(1))
    price = money(px.group(1)) if px else None
    ref = _PLAN_REFRESH.search(text)
    as_of = dt.datetime.strptime(ref.group(1), "%B %d, %Y").date().isoformat() if ref else None
    releases = []
    for o in _PLAN_ORDER.finditer(text):
        releases.append({"date": dt.datetime.strptime(o.group(1), "%m/%d/%Y").date().isoformat(),
                         "released": float(o.group(4)), "sold": float(o.group(3))})
    return {"symbol": sym, "as_of": as_of, "value": value, "price": price,
            "units": round(value / price, 3) if price else None, "releases": releases}


# ---------------------------------------------------------------- per-account summary block
# "Account Number : 50100012341234 ... Statement From : 01/11/2026 To 30/11/2026 ... SUMMARY / Opening Balance Debit Amount
# Credit Amount Closing Balance / 27,174.70 3,77,847.90 5,09,144.45 1,58,471.25" (one block per account)
_SUMMARY_BLOCK = re.compile(r"Opening Balance\s+Debit Amount\s+Credit Amount\s+Closing Balance\s+"
                            r"(-?[\d,]+\.\d{2})\s+([\d,]+\.\d{2})\s+([\d,]+\.\d{2})\s+(-?[\d,]+\.\d{2})", re.I)
_ACCT_NO = re.compile(r"Account (?:Number|No\.?)\s*:?\s*[X*\d]*?(\d{4})\b", re.I)
_FROM_TO = re.compile(r"Statement\s+From\s*:?\s*(\d\d[-/]\d\d[-/]\d{4})\s*To\s*:?\s*(\d\d[-/]\d\d[-/]\d{4})", re.I)


def _summary_sections(bank, text):
    """(account, period start, period end, opening, debits, credits, closing, section text) of every account section that
    ends in an opening/debit/credit/closing summary whose four amounts agree (opening - debits + credits = closing)."""
    start = 0
    for m in _SUMMARY_BLOCK.finditer(text):
        sect = text[start:m.start()]
        start = m.end()
        acct, per = list(_ACCT_NO.finditer(sect)), list(_FROM_TO.finditer(sect))
        o, d, c, cl = (money(x) for x in m.groups())
        if not (acct and per) or abs(o - d + c - cl) > 0.01:
            continue
        day = lambda s: dt.datetime.strptime(s.replace("/", "-"), "%d-%m-%Y").date()
        yield (f"{bank} Bank xx{acct[-1].group(1)}", day(per[-1].group(1)), day(per[-1].group(2)), o, d, c, cl, sect)


def summary_balances(bank, text):
    """Closing balance of each account whose section ends in an opening/debit/credit/closing summary: [{account, ts,
    balance}]. The four amounts must agree (opening - debits + credits = closing), so a mis-read never becomes a balance."""
    return [{"account": acct, "ts": dt.datetime.combine(end, dt.time(23, 59, 59)).isoformat(), "balance": cl}
            for acct, _, end, _, _, _, cl, _ in _summary_sections(bank, text)]


# "13/12/2025 ACH D- Example Clearing 50,000.00 0.00 -19,698.00" (withdrawal, deposit, closing balance); the narration
# continues on the lines below the row
_SUMMARY_ROW = re.compile(r"^(\d{2}/\d{2}/\d{4})\s+(.*?)\s+([\d,]+\.\d{2})\s+([\d,]+\.\d{2})\s+(-?[\d,]+\.\d{2})$")
_ROWS_HEADER = re.compile(r"(?i)^Txn Date\s+Narration\b.*Closing Balance$")


def summary_statements(bank, text):
    """The transaction lines of each summary-block account section: [{account, rows: [{date, desc, amount, direction,
    balance}], date_from, date_to}]. Each row's amount and direction come from the change in the running balance, and
    the section is kept only when the rows add up to its summary (debits, credits and the closing balance), so a mis-read
    line never becomes a transaction."""
    out = []
    for acct, lo, hi, o, d, c, cl, sect in _summary_sections(bank, text):
        rows, prev, started = [], o, False
        for ln in sect.splitlines():
            ln = ln.strip()
            if _ROWS_HEADER.match(ln):
                started = True
                continue
            if not started or not ln:
                continue
            m = _SUMMARY_ROW.match(ln)
            if m:
                bal = money(m.group(5))
                delta = round(bal - prev, 2)
                prev = bal
                if abs(delta) > 0.001:
                    rows.append({"date": dt.datetime.strptime(m.group(1), "%d/%m/%Y").date().isoformat(), "desc": m.group(2).strip(),
                                 "amount": abs(delta), "direction": "credit" if delta > 0 else "debit", "balance": bal, "_more": 0})
            elif rows and rows[-1]["_more"] < 2 and not re.match(r"(?i)(page \d|opening balance|txn date)", ln):
                rows[-1]["desc"] += " " + ln                   # the narration's continuation lines
                rows[-1]["_more"] += 1
        debits = sum(r["amount"] for r in rows if r["direction"] == "debit")
        credits = sum(r["amount"] for r in rows if r["direction"] == "credit")
        if not rows or abs(prev - cl) > 0.01 or abs(debits - d) > 0.01 or abs(credits - c) > 0.01:
            continue
        for r in rows:
            del r["_more"]
            r["desc"] = re.sub(r"\s+", " ", re.sub(r"Value Dt(?:\s+\d{2}/\d{2}/\d{4})?", " ", r["desc"])).strip()
        out.append({"account": acct, "rows": rows, "date_from": lo.isoformat(), "date_to": hi.isoformat()})
    return out


# ---------------------------------------------------------------- consolidated statement: per-account closing balances
# "Statement Period : 01-11-2026 To 30-11-2026" ... "Operative Accounts Account Number ... Opening Balance Closing Balance"
# "SAVINGS - INR 012XXXXXX1234 YES NO 0.00 1,000.00 1,250.50"  (the last amount on an account line is its closing balance)
_PERIOD = re.compile(r"Statement\s+(?:Period|from)\s*:?\s*(\d\d[-/]\d\d[-/]\d{4})\s*to\s*:?\s*(\d\d[-/]\d\d[-/]\d{4})", re.I)
_MASKED_ACCT_LINE = re.compile(r"\b\d{0,6}[X*]{3,}(\d{4})\b.*?((?:[\d,]+\.\d{2}\s+)*[\d,]+\.\d{2})\s*$")


def portfolio_balances(bank, text):
    """Closing balance of every operative account listed in an account-summary table (statements that carry totals but
    no transaction rows). Returns [{account, ts, balance}] or []."""
    p = _PERIOD.search(text)
    if not p or not re.search(r"Closing Balance", text, re.I):
        return []
    end = dt.datetime.strptime(p.group(2).replace("/", "-"), "%d-%m-%Y").replace(hour=23, minute=59, second=59)
    out, seen, in_table = [], set(), False
    for ln in text.splitlines():
        if re.search(r"Account Number.*Closing Balance", ln, re.I):
            in_table = True
            continue
        if in_table and re.match(r"\s*Total\b", ln, re.I):
            in_table = False
            continue
        m = _MASKED_ACCT_LINE.search(ln) if in_table else None
        if m and m.group(1) not in seen:
            seen.add(m.group(1))
            out.append({"account": f"{bank} Bank xx{m.group(1)}", "ts": end.isoformat(), "balance": money(m.group(2).split()[-1])})
    return out


# Documents that are recognised but carry nothing the ledger needs (broker margin/retention/weekly account statements,
# contribution receipts): recorded as skipped so they are not retried every run.
NOT_NEEDED = re.compile(r"Daily (?:Equity )?Margin Statement|Retention (?:Account )?Statement|Statement of accounts? of (?:Securities|Funds)|"
                        r"Weekly (?:Equity|Account) Statements?|NCIS ACKNOWLEDGEMENT|Contribution (?:Receipt|Acknowledg)|"
                        r"funds? and securities balances? as on", re.I)


# ---------------------------------------------------------------- depository participant holding statement
# "HOLDINGS BALANCE / As on 30-11-2026 / ISIN Code Company Name Current Bal Free Bal ... Rate Value" then one line per
# security: ISIN, name, current balance, seven more balance columns, rate, value. Any DP that prints the NSDL/CDSL
# standard holding table this way (brokers' monthly "transaction and holding statement").
DP_HOLDINGS = re.compile(r"HOLDINGS? BALANCE\s+As on (\d{4}-\d\d-\d\d|\d\d[-/]\d\d[-/]\d{4})", re.I)
_DP_ROW = re.compile(r"^(IN[A-Z0-9]{10}) (.+?) ([\d,]+\.\d+)((?: [\d,]+\.\d+){7}) ([\d,]+\.\d+) ([\d,]+\.\d+)$", re.M)
_REG_EMAIL = re.compile(r"E-?mail(?: Id)?\s*:?\s*([\w.+-]+@[\w-]+\.[\w.]+)", re.I)


def dp_holdings(text):
    """{as_of, email, rows: [{isin, name, units}]} from a DP holding statement, or None."""
    m = DP_HOLDINGS.search(text)
    if not m:
        return None
    d = m.group(1).replace("/", "-")
    as_of = d if d[4] == "-" else f"{d[6:]}-{d[3:5]}-{d[:2]}"
    rows = [{"isin": r.group(1), "name": r.group(2).strip(), "units": float(r.group(3).replace(",", ""))}
            for r in _DP_ROW.finditer(text[m.end():])]
    e = _REG_EMAIL.search(text[:m.start()])
    return {"as_of": as_of, "email": e.group(1) if e else None, "rows": rows}


SUMMARY = re.compile(r"Relationship\s*(?:\(cid:9\))?\s*Summary|Money Quotient|Portfolio Summary Statement", re.I)


# ---------------------------------------------------------------- bank account statement (ground truth)
ROW = re.compile(r"^(\d{2}[-/]\d{2}[-/]\d{4})\s+(.*?)\s+((?:[\d,]+\.\d{2}\s+){1,3})(?:\d{1,5})?\s*$")


def account_statement(bank, text, fname):
    """Rows: date, particulars, amount(s), running balance. Amount and direction come from the balance change, which is
    independent of column layout and self-checking. The statement then becomes the truth for its period."""
    acct_no = re.search(r"(?:Account No|A/c No)[^\d]*?(\d{4})\b", text) or re.search(r"X{6,}(\d{4})", fname)
    acct = f"{bank} Bank xx{acct_no.group(1) if acct_no else '????'}"
    period = re.search(r"(?:period|From)\s*:?\s*(\d{2}[-/]\d{2}[-/]\d{4})\s*(?:to|To)\s*:?\s*(\d{2}[-/]\d{2}[-/]\d{4})", text)
    opening = re.search(r"OPENING BALANCE\s+([\d,]+\.\d{2})", text, re.I)
    prev = money(opening.group(1)) if opening else None
    rows, buf = [], []
    for ln in text.splitlines():
        ln = ln.replace("(cid:9)", " ").strip()
        m = ROW.match(ln)
        if m:
            nums = [money(x) for x in m.group(3).split()]
            bal = nums[-1]
            d = dt.datetime.strptime(m.group(1).replace("/", "-"), "%d-%m-%Y").date().isoformat()
            if prev is None:
                prev = bal + nums[0] if len(nums) > 1 else bal
            delta = round(bal - prev, 2)
            desc = " ".join(buf[-2:] + [m.group(2).strip()]).strip()      # Axis prints particulars ABOVE the date row
            desc = re.sub(r"^Scheme\s*:\s*\S+(?: CUM \S+)?\s*", "", desc)
            buf = []
            if abs(delta) > 0.001:
                rows.append({"date": d, "desc": desc, "amount": abs(delta),
                             "direction": "credit" if delta > 0 else "debit", "balance": bal})
            prev = bal
        elif ln and not re.match(r"(?i)(page|tran date|br$|opening balance|closing balance|transaction total|statement of|legends)", ln):
            buf.append(ln)
    if not rows:
        return None
    lo, hi = rows[0]["date"], rows[-1]["date"]
    if period:
        lo = dt.datetime.strptime(period.group(1).replace("/", "-"), "%d-%m-%Y").date().isoformat()
        hi = dt.datetime.strptime(period.group(2).replace("/", "-"), "%d-%m-%Y").date().isoformat()
    return {"account": acct, "rows": rows, "date_from": lo, "date_to": hi}


# ---------------------------------------------------------------- broker contract note (SEBI common format)
_CN_DATE = re.compile(r"Trade Date\s*:?\s*(\d{2})[-/](\d{2})[-/](\d{4})")
_CN_ROW = re.compile(r"^(IN[EF][A-Z0-9]{9}) (.+?) (-?\d+) ([\d.]+) ([\d.]+) ([\d.]+) (-?[\d,]+\.\d+) (-?\d+) ([\d.]+) ([\d.]+) ([\d.]+) "
                     r"(-?[\d,]+\.\d+) (-?\d+) (-?[\d,]+\.\d+)$", re.M)


def contract_note(text):
    """A contract note's equity summary: per security, bought and sold quantity at the weighted average price after
    brokerage ('ISIN Name BuyQty WAP Brokerage WAP-after Total SellQty WAP Brokerage WAP-after Total NetQty Net').
    Returns {date, rows: [{isin, name, side, units, price, amount}]} or None."""
    if not re.search(r"Contract Note", text, re.I):
        return None
    d = _CN_DATE.search(text)
    rows = []
    for m in _CN_ROW.finditer(text):
        for side, q, wap, tot in (("buy", 3, 6, 7), ("sell", 8, 11, 12)):
            units = abs(int(m.group(q)))
            if units:
                rows.append({"isin": m.group(1), "name": m.group(2).strip(), "side": side, "units": units,
                             "price": float(m.group(wap)), "amount": abs(float(m.group(tot).replace(",", "")))})
    if not d or not rows:
        return None
    return {"date": f"{d.group(3)}-{d.group(2)}-{d.group(1)}", "rows": rows}


# ---------------------------------------------------------------- private-market platform: funds transaction statement
# A platform that sells private equity (unlisted shares) and short fixed-income deals from a prepaid balance (Precize's
# layout). Header "Transaction Date Settlement Date Segment Type Narration Debit Credit Closing Balance"; a row reads
# "17/10/2025 17/10/2025 PE Order Purchase order executed / Example Ltd (Brand) / Debited from Precize Balance 1,02,549.04 - 3,998.07"
# and a long narration wraps onto the lines above and below its row. Segments: FT funds (deposit, withdrawal), PE private
# equity (purchases name the company, never the share count), anything else a fixed-income deal (purchase, then maturity
# proceeds as principal + interest).
_PLAT_HEAD = re.compile(r"Transaction Date\s+Settlement Date\s+Segment\s+Type\s+Narration\s+Debit\s+Credit\s+Closing Balance", re.I)
_PLAT_ROW = re.compile(r"^(\d\d/\d\d/\d{4}) (\d\d/\d\d/\d{4}) ([A-Z]{2,4}) (\w+)(?: (.*?))? (-|[\d,]+\.\d\d) (-|[\d,]+\.\d\d) (-?[\d,]+\.\d\d)\s*$")
_PLAT_PERIOD = re.compile(r"period dated from (\d\d/\d\d/\d{4}) to (\d\d/\d\d/\d{4})", re.I)
_PLAT_ACCT = re.compile(r"Account ID.*\n\s*(\d{6,})\b")


def platform_statement(text):
    """-> {account, date_from, date_to, rows: [{date, settled, segment, type, narration, debit, credit, balance, action,
    security, part}]} oldest first, or None. action: deposit | withdrawal | buy | maturity | other; security: the
    company or deal the row names; part: principal | interest for maturity proceeds."""
    if not _PLAT_HEAD.search(text):
        return None
    d = lambda s: dt.datetime.strptime(s, "%d/%m/%Y").date().isoformat()
    body = text[_PLAT_HEAD.search(text).end():]
    rows, before, wrapped = [], [], None
    for ln in body.splitlines():
        ln = ln.strip()
        if not ln or re.match(r"(?i)note\s*-|this is a computer generated|pages? \d", ln) or ln.startswith("- - -"):
            continue
        m = _PLAT_ROW.match(ln)
        if m:
            narr = " ".join(before + [m.group(5) or ""]).strip()
            r = {"date": d(m.group(1)), "settled": d(m.group(2)), "segment": m.group(3), "type": m.group(4), "narration": narr,
                 "debit": None if m.group(6) == "-" else money(m.group(6)),
                 "credit": None if m.group(7) == "-" else money(m.group(7)), "balance": money(m.group(8))}
            rows.append(r)
            wrapped = r if before else None          # a narration that began above its row ends on the line below
            before = []
        elif wrapped is not None:
            wrapped["narration"] = f"{wrapped['narration']} {ln}".strip()
            wrapped = None
        else:
            before.append(ln)
    for r in rows:
        parts = [p.strip() for p in r["narration"].split("/")]
        n = r["narration"].lower()
        r["security"], r["part"] = None, None
        if r["segment"] == "FT" or "bank transfer" in n or "withdrawal" in n:
            r["action"] = "deposit" if r["credit"] else "withdrawal"
        elif "purchase order" in n and r["debit"]:
            r["action"], r["security"] = "buy", parts[1] if len(parts) > 1 else None
        elif "maturity" in n and r["credit"]:
            r["action"], r["security"] = "maturity", parts[1] if len(parts) > 1 else None
            r["part"] = "interest" if re.search(r"\binterest\b", parts[-1], re.I) else "principal"
        else:
            r["action"] = "other"
    if rows and rows[0]["date"] > rows[-1]["date"]:
        rows.reverse()                           # printed newest first
    rows.sort(key=lambda r: r["date"])
    # every row's closing balance must follow from the one before it, so a mis-read row never becomes a trade or a
    # deposit; this also orders the rows of one day, which the statement does not print in a fixed order
    moved = lambda r: (r["credit"] or 0) - (r["debit"] or 0)
    ordered, pending = [], list(rows)
    while pending:
        day = pending[0]["date"]
        same = [r for r in pending if r["date"] == day]
        if ordered:
            nxt = next((r for r in same if abs(ordered[-1]["balance"] + moved(r) - r["balance"]) <= 0.01), None)
        else:                                    # the first row: one whose opening (balance - move) no other row of the day closes on
            closes = {round(r["balance"], 2) for r in same}
            nxt = next((r for r in same if round(r["balance"] - moved(r), 2) not in closes), same[0])
        if nxt is None:
            return None
        ordered.append(nxt)
        pending.remove(nxt)
    rows = ordered
    per = _PLAT_PERIOD.search(text)
    acct = _PLAT_ACCT.search(text)
    plat = re.search(r"(?:to|from) ([A-Z][\w&.-]*) Balance\b", " ".join(r["narration"] for r in rows))
    return {"account": acct.group(1) if acct else None, "platform": plat.group(1) if plat else None,
            "date_from": d(per.group(1)) if per else None, "date_to": d(per.group(2)) if per else None, "rows": rows}
