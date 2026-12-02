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
        ln = re.sub(r"^\d+% ", "", ln.strip())
        if bank == "Axis":
            m = re.match(r"(\d\d/\d\d/\d{4}) (.+?) ([\d,]+\.\d\d) (Dr|Cr)(?: [\d,.]+ (?:Dr|Cr))?$", ln)
            if m:
                rows.append((m.group(1), m.group(2), money(m.group(3)), m.group(4) == "Cr"))
        elif bank == "ICICI":
            m = re.match(r"(\d\d/\d\d/\d{4}) \d{6,} (.+?)(?: -?\d+)? ([\d,]+\.\d\d)( CR)?$", ln)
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


def nps(text):
    """NPS transaction statement -> {date, units: {scheme: units}, nav, value, contributed} or None."""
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
