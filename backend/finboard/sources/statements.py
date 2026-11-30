"""Non-CAS statement PDFs: NSE trade confirmations, credit-card statements, PPF, NPS, other bank accounts.

Each parser receives the extracted text (+ the email subject/received time saved next to the PDF) and writes:
  NSE trades      -> exchange prices verify/correct ledger trades (grouped by day/symbol/side); missing trades added
  card statements -> line items as txns (source 'statement'); duplicates of SMS/email alerts are skipped by store()
  PPF / NPS       -> authoritative balances in `state`, used by portfolio valuation
  bank statements -> closing balance
"""
import datetime as dt
import json
import re
from collections import defaultdict

from ..core.db import set_state
from ..core.ingest import store


def money(s):
    return float(s.replace(",", "").rstrip("."))


# ---------------------------------------------------------------- NSE "Trades executed"
NSE_ROW = re.compile(r"\d+ .+? (?:CZ|[A-Z]{2})\d+ (?P<side>[BS]) (?P<name>.+?) (?P<sym>[A-Z0-9&-]+) EQ \S+ "
                     r"(?P<time>\d{1,2}:\d\d:\d\d [AP]M) (?P<qty>\d+) (?P<px>[\d.]+) (?P<val>[\d.]+)")


def nse_trades(con, text, meta, fname):
    from ..core.reconcile import SymbolMap
    rec = dt.datetime.fromisoformat(meta["received"]) if meta.get("received") else dt.datetime.now()
    m = re.search(r"for (\d{1,2}-[A-Z]{3}-\d{4})", meta.get("body", "") or "")
    day = dt.datetime.strptime(m.group(1), "%d-%b-%Y").date() if m else rec.date()
    alias = SymbolMap(con).alias
    from ..core.config import load_config
    from ..core.parsers import broker_name
    broker = broker_name(text[:3000], meta.get("body", "") or "") or load_config().get("default_platform", {}).get("Stocks") or "Broker"
    groups = defaultdict(lambda: [0, 0.0])
    for r in NSE_ROW.finditer(text):
        sym = alias.get(r.group("sym"), r.group("sym"))
        g = groups[(sym, "Buy" if r.group("side") == "B" else "Sell")]
        g[0] += int(r.group("qty"))
        g[1] += float(r.group("val"))
    out = {"matched": 0, "repriced": 0, "added": 0, "review": 0}
    for (sym, typ), (qty, val) in groups.items():
        vwap = val / qty
        lo, hi = (day - dt.timedelta(days=1)).isoformat(), (day + dt.timedelta(days=1)).isoformat()
        led = [dict(x) for x in con.execute("SELECT * FROM trades WHERE asset=? AND type=? AND date BETWEEN ? AND ?", (sym, typ, lo, hi))]
        lq = sum(t["units"] for t in led)
        if not led:
            cls = (con.execute("SELECT asset_class FROM assets WHERE asset=?", (sym,)).fetchone() or {"asset_class": "Stocks"})["asset_class"]
            con.execute("INSERT OR IGNORE INTO assets(asset,asset_class,provider,symbol) VALUES(?,?,?,?)", (sym, cls, "yahoo", f"{sym}.NS"))
            con.execute("INSERT OR IGNORE INTO trades(date,asset_class,asset,type,units,price,amount,platform,source,source_ref,mailbox)"
                        " VALUES(?,?,?,?,?,?,?,?,?,?,?)", (day.isoformat(), cls, sym, typ, qty, vwap, val, broker, "nse", fname, "statement"))
            out["added"] += 1
        elif abs(lq - qty) < 1e-6:
            lval = sum(t["amount"] for t in led)
            if abs(lval - val) > 0.005 * val:
                for t in led:
                    con.execute("UPDATE trades SET price=?, amount=?, source=source||'+nse' WHERE id=?", (vwap, vwap * t["units"], t["id"]))
                out["repriced"] += 1
            else:
                out["matched"] += 1
        else:
            out["review"] += 1
            con.execute("INSERT OR IGNORE INTO evidence(kind,date,asset_hint,asset,direction,units,amount,source_ref,status,note)"
                        " VALUES('nse',?,?,?,?,?,?,?,'review',?)", (day.isoformat(), sym, sym, typ, qty, val, fname,
                                                                    f"NSE {qty} vs ledger {lq:g} on {day}"))
    return out


# ---------------------------------------------------------------- credit cards
def _card_last4(text, fname=""):
    """Card number: from the file name (ICICI '4111XXXXXXXX1234_...'), IDFC's '(FIRST Power+ XX1234)', or a masked
    16-digit number. Never a transaction reference."""
    for pat in (r"\d{4}X{6,8}(\d{4})", r"\(.*?XX(\d{4})\)", r"\b\d{4,6}[*X]{6,8}(\d{4})\b", r"Card (?:No|Number)[:.]? ?[*X\d ]+?(\d{4})\b"):
        m = re.search(pat, fname) or re.search(pat, text)
        if m:
            return m.group(1)
    return "????"


def card_statement(con, bank, text, fname):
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
    n = 0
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
        n += store(con, rec, source="statement", source_ref=f"{fname}:{d}:{desc[:30]}:{amt}", mailbox="statement") == "txns"
    return {"card_rows": len(rows), "new_txns": int(n)}


# ---------------------------------------------------------------- PPF / NPS / bank
def ppf(con, text):
    m = re.search(r"current value of investment in your Public Provident Fund.*?is INR ([\d,.]+)", text, re.S)
    d = re.search(r"(\d\d-\d\d-\d{4})", text)
    if not m:
        return None
    date = dt.datetime.strptime(d.group(1), "%d-%m-%Y").date().isoformat() if d else dt.date.today().isoformat()
    prev = json.loads(con.execute("SELECT v FROM state WHERE k='ppf_statement'").fetchone()["v"]) \
        if con.execute("SELECT 1 FROM state WHERE k='ppf_statement'").fetchone() else {"date": "0000"}
    if date >= prev["date"]:
        set_state(con, "ppf_statement", json.dumps({"date": date, "value": money(m.group(1))}))
    return {"ppf_value": money(m.group(1)), "as_of": date}


NPS_CODES = {"E": "SM008001", "C": "SM008002", "G": "SM008003", "A": "SM008008"}


def nps(con, text):
    d = re.search(r"NAV as on (\d{1,2}-\w{3}-\d{2})", text)
    u = re.search(r"Total Units U ([\d.]+)(?: ([\d.]+))?(?: ([\d.]+))?(?: ([\d.]+))?", text)
    navs = re.search(r"NAV as on \S+ N ([\d.]+)(?: ([\d.]+))?(?: ([\d.]+))?(?: ([\d.]+))?", text)
    schemes = re.findall(r"SCHEME ([ECGA]) - TIER I", text)
    contrib = re.search(r"\(in Rs\) No of Contributions .*?\n?([\d.]+) (\d+) ([\d.]+)", text)
    if not (d and u and schemes):
        return None
    date = dt.datetime.strptime(d.group(1), "%d-%b-%y").date().isoformat()
    units = {s: float(x) for s, x in zip(schemes, u.groups()) if x}
    nav = {s: float(x) for s, x in zip(schemes, navs.groups()) if x} if navs else {}
    prev = con.execute("SELECT v FROM state WHERE k='nps_statement'").fetchone()
    if not prev or json.loads(prev["v"])["date"] <= date:
        set_state(con, "nps_statement", json.dumps({"date": date, "units": units, "nav": nav,
                                                    "value": float(contrib.group(1)) if contrib else None,
                                                    "contributed": float(contrib.group(3)) if contrib else None}))
    return {"nps_units": units, "as_of": date}


def bank_statement(con, bank, text, fname):
    m = re.findall(r"Total ([\d,.]+) ([\d,.]+) ([\d,.]+)", text)
    p = re.search(r"Statement from (\d\d-\d\d-\d{4}) To (\d\d-\d\d-\d{4})", text)
    cid = re.search(r"Customer ID: ?\w*?(\d{4})\b", text)
    if not (m and p):
        return None
    end = dt.datetime.strptime(p.group(2), "%d-%m-%Y").isoformat()
    acct = f"{bank} Bank xx{cid.group(1) if cid else '????'}"
    con.execute("INSERT OR REPLACE INTO account_balances VALUES(?,?,?,?,?)", (acct, end, money(m[-1][2]), "bank", "statement"))
    return {"balance": money(m[-1][2]), "as_of": end[:10]}


SUMMARY = re.compile(r"Relationship\s*(?:\(cid:9\))?\s*Summary|Money Quotient|Portfolio Summary Statement", re.I)


def handle(con, text, meta, fname):
    """Route an unlocked non-CAS PDF by its content (any bank). Returns a result dict, or None if unknown."""
    from ..core.parsers import detect_bank
    sub, snd = meta.get("subject", ""), meta.get("sender", "")
    from . import epf_passbook
    if epf_passbook.is_passbook(text):
        return epf_passbook.store(con, epf_passbook.parse(text, fname), fname)
    if SUMMARY.search(sub) or SUMMARY.search(text[:3000]):
        return {"skipped": "bank relationship summary (balances come from alerts/statements)"}
    if "Trades executed" in sub or NSE_ROW.search(text):
        return nse_trades(con, text, meta, fname)
    if re.search(r"current value of investment in your Public Provident Fund", text):
        return ppf(con, text)
    if re.search(r"PRAN|Pension Management", text) and "Total Units" in text:
        return nps(con, text)
    bank = detect_bank(snd, sub, text[:1500])
    if re.search(r"credit card", sub + text[:3000], re.I):
        return card_statement(con, bank or "Card", text, fname)
    if re.search(r"opening balance|statement of account|statement for (?:the )?period|tran(?:saction)? date|closing balance", sub + text[:4000], re.I):
        return account_statement(con, bank or "Bank", text, fname) or bank_statement(con, bank or "Bank", text, fname)
    return None


# ---------------------------------------------------------------- bank account statement (ground truth)
ROW = re.compile(r"^(\d{2}[-/]\d{2}[-/]\d{4})\s+(.*?)\s+((?:[\d,]+\.\d{2}\s+){1,3})(?:\d{1,5})?\s*$")


def account_statement(con, bank, text, fname):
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
    return reconcile_bank(con, acct, rows, lo, hi, fname)


def reconcile_bank(con, acct, rows, lo, hi, fname):
    from ..core import parsers
    from ..core.ingest import cfg
    con.execute("INSERT OR REPLACE INTO state(k,v) VALUES(?,?)", (f"bank_rows:{acct}:{fname}", json.dumps({"lo": lo, "hi": hi, "rows": rows})))
    con.execute("DELETE FROM txns WHERE account=? AND source='bank_statement' AND substr(ts,1,10) BETWEEN ? AND ?", (acct, lo, hi))
    existing = [dict(r) for r in con.execute(
        "SELECT id, ts, amount, direction, source, merchant FROM txns WHERE account=? AND substr(ts,1,10) BETWEEN ? AND ? AND source<>'bank_statement'",
        (acct, (dt.date.fromisoformat(lo) - dt.timedelta(days=3)).isoformat(), hi))]
    used = set()
    stats = {"rows": len(rows), "confirmed": 0, "added": 0, "removed": 0}
    c = cfg()
    extra = [(r["kind"], r.get("category"), r["pattern"]) for r in c.get("category_rules", [])]
    con.execute("DELETE FROM missed WHERE account=? AND date BETWEEN ? AND ?", (acct, lo, hi))
    for i, r in enumerate(rows):
        best = None
        rt = set(re.findall(r"[A-Z]{3,}", r["desc"].upper()))
        for e in existing:
            if e["id"] in used or e["direction"] != r["direction"] or abs(e["amount"] - r["amount"]) > 0.01:
                continue
            gap = abs((dt.date.fromisoformat(e["ts"][:10]) - dt.date.fromisoformat(r["date"])).days)
            if gap > 3:
                continue
            name = len(rt & set(re.findall(r"[A-Z]{3,}", (e.get("merchant") or "").upper())))
            score = gap - 2 * min(name, 2)               # payee name agreement beats a 1-2 day posting delay
            if best is None or score < best[0]:
                best = (score, e)
        ref = f"{fname}#{i}"
        if best:
            used.add(best[1]["id"])
            con.execute("UPDATE txns SET balance_after=?, source=CASE WHEN source='nach' THEN 'nach+statement' ELSE source END WHERE id=?",
                        (r["balance"], best[1]["id"]))
            stats["confirmed"] += 1
        else:
            merchant = parsers.counterparty(r["desc"]) or r["desc"][:60]
            k, cat = parsers.categorize(r["direction"], merchant, r["desc"], extra, c.get("self_patterns", []))
            con.execute("INSERT OR IGNORE INTO txns(ts,account,account_type,direction,amount,merchant,category,kind,balance_after,raw,source,source_ref,mailbox,currency)"
                        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (f"{r['date']}T12:00:00", acct, "bank", r["direction"], r["amount"],
                                                                 merchant, cat, k, r["balance"], r["desc"][:300], "bank_statement", ref, "statement", "INR"))
            con.execute("INSERT OR REPLACE INTO missed VALUES(?,?,?,?,?,?)", (ref, acct, r["date"], r["direction"], r["amount"], r["desc"][:200]))
            stats["added"] += 1
        con.execute("INSERT OR REPLACE INTO account_balances VALUES(?,?,?,?,?)", (acct, f"{r['date']}T23:59:{i % 60:02d}", r["balance"], "bank", "bank_statement"))
    gone = [e["id"] for e in existing if e["id"] not in used]           # alert-derived rows the bank never booked
    con.executemany("DELETE FROM txns WHERE id=?", [(x,) for x in gone])
    stats["removed"] = len(gone)
    con.execute("INSERT OR REPLACE INTO state(k,v) VALUES(?,?)", (f"bank_statement:{acct}", json.dumps({"from": lo, "to": hi, **stats})))
    con.commit()
    return stats


def reapply_bank_statements(con):
    """Re-run every stored bank statement against current alerts (called after each SMS/email sync)."""
    out = {}
    for k, v in con.execute("SELECT k, v FROM state WHERE k LIKE 'bank_rows:%'").fetchall():
        _, acct, fname = k.split(":", 2)
        j = json.loads(v)
        out[acct] = reconcile_bank(con, acct, j["rows"], j["lo"], j["hi"], fname)
    return out
