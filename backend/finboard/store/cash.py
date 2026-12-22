"""Cash ledger: txn_fact observations -> one `txn` per real movement, with every merging decision kept as txn_source.

Order (each step reads the result of the previous one; the whole pass is recomputed from facts every resolve):
  1. alerts          one row per movement; same network reference = same movement; SMS vs email twins merged
  2. card statements statement line = alert when same card, amount, +-3 days (one-to-one); billed amount adopted when
                     it differs by a surcharge/markup; lines with no alert are added; payment-app confirmations folded
  3. NACH fill       auto-debits confirmed only by a NACH message (outside bank-statement windows)
  4. bank statements authoritative inside their window: matched by reference, then amount + date + payee name;
                     missing lines added, alert rows the bank never booked removed
  5. one row per (account, reference, direction)
Categories, merchants and rails are assigned later (`classify`), after the trade ledger exists."""
import datetime as dt
import json
import re

from . import entities as E
from . import ids

D = dt.date.fromisoformat


def _akey(con, aid):
    return con.execute("SELECT key FROM account WHERE id=?", (aid,)).fetchone()[0]


_FIRST = {}          # provisional txn id -> (date, amount_p, primary source key) at first sight, for assign_uids
_NEXT = [0]


def _add_txn(con, f, origin, role="primary"):
    """New ledger row from its primary fact, under a provisional (negative) id; assign_uids gives the final one."""
    sid, skey = ids.source(con, f["raw_message_id"], f["document_id"], f["line"])
    if f["ref"]:                       # one movement per (account, network reference, direction): a statement line wins
        old = con.execute("SELECT id, origin FROM txn WHERE account_id=? AND ref=? AND direction=?",
                          (f["account_id"], f["ref"], f["direction"])).fetchone()
        if old and not (origin == "statement" and old["origin"] != "statement"):
            con.execute("INSERT OR IGNORE INTO txn_source(txn_id, source_id, role) VALUES(?,?,'duplicate')", (old["id"], sid))
            return old["id"]
        if old:                        # the statement line takes over the row (same reference, so the same uid later)
            con.execute("""UPDATE txn SET ts=?, amount_p=?, merchant_raw=?, balance_after_p=?, description=?, origin=? WHERE id=?""",
                        (f["ts"], f["amount_p"], f["merchant_raw"], f["balance_after_p"], f["description"], origin, old["id"]))
            con.execute("UPDATE txn_source SET role='duplicate' WHERE txn_id=? AND role='primary'", (old["id"],))
            con.execute("INSERT OR IGNORE INTO txn_source(txn_id, source_id, role) VALUES(?,?,'primary')", (old["id"], sid))
            return old["id"]
    _NEXT[0] -= 1
    tid = _NEXT[0]
    con.execute("""INSERT INTO txn(id, uid, account_id, ts, direction, amount_p, currency, amount_orig, merchant_raw, ref, balance_after_p,
                   description, origin) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (tid, f"p{-tid}", f["account_id"], f["ts"], f["direction"], f["amount_p"], f["currency"], f["amount_orig"], f["merchant_raw"],
                 f["ref"], f["balance_after_p"], f["description"], origin))
    con.execute("INSERT OR IGNORE INTO txn_source(txn_id, source_id, role) VALUES(?,?,?)", (tid, sid, role))
    _FIRST[tid] = (f["ts"][:10], f["amount_p"], skey)
    return tid


def assign_uids(con):
    """Final identity (C12): uid = hash(account key, network reference, direction) when the movement has a reference,
    else hash(account key, date, direction, amount, earliest-received source) at first sight. Facts are processed in
    received order, so live capture order and a rebuild give the same uids."""
    akeys = {r[0]: r[1] for r in con.execute("SELECT id, key FROM account")}
    rows = con.execute("SELECT id, account_id, ref, direction FROM txn WHERE id < 0 ORDER BY id DESC").fetchall()
    for r in rows:
        if r["ref"]:
            u = ids.uid("txn", akeys[r["account_id"]], "ref", r["ref"], r["direction"])
        else:
            d, amt, skey = _FIRST[r["id"]]
            u = ids.uid("txn", akeys[r["account_id"]], d, r["direction"], amt, skey)
        new = ids.as_int(u)
        con.execute("UPDATE txn SET id=?, uid=? WHERE id=?", (new, u, r["id"]))
        con.execute("UPDATE txn_source SET txn_id=? WHERE txn_id=?", (new, r["id"]))
    _FIRST.clear()
    _NEXT[0] = 0
    return len(rows)


def src(con, txn_id, f, role):
    sid, _ = ids.source(con, f["raw_message_id"], f["document_id"], f["line"])
    con.execute("INSERT OR IGNORE INTO txn_source(txn_id, source_id, role) VALUES(?,?,?)", (txn_id, sid, role))


def _move_sources(con, from_id, to_id, role):
    con.execute("""INSERT OR IGNORE INTO txn_source(txn_id, source_id, role)
                   SELECT ?, source_id, CASE WHEN role='primary' THEN ? ELSE role END FROM txn_source WHERE txn_id=?""", (to_id, role, from_id))
    con.execute("DELETE FROM txn_source WHERE txn_id=?", (from_id,))


def _day(ts):
    return ts[:10]


# ---------------------------------------------------------------- 1. alerts
_LINK = re.compile(r"\S+\.\S+/\S*")          # a link (a resend carries a fresh tracking token)


def _same_text(a, b):
    return bool(a) and _LINK.sub("", a).strip() == _LINK.sub("", b or "").strip()


_RUNNING = re.compile(r"(?:Avl|Avail(?:able)?)\.?\s*(?:Lmt|Limit|Bal(?:ance)?|Credit)\b.{0,12}?[\d,]+\.\d\d", re.I)
def alerts(con):
    facts = con.execute("""SELECT f.*, r.body raw_body FROM txn_fact f JOIN raw_message r ON r.id = f.raw_message_id WHERE f.source IN ('sms','email')
                           ORDER BY r.received, COALESCE(f.ref, ''), r.ref, f.id""").fetchall()     # received order (C12)
    by_ref, by_amt = {}, {}                        # (account, ref, direction) / (account, direction, amount) -> rows
    cards = {r[0] for r in con.execute("SELECT id FROM account WHERE type='card'")}
    stats = {"alerts": 0, "duplicates": 0}
    for f in facts:
        same = by_amt.get((f["account_id"], f["direction"], f["amount_p"]), [])
        twin = next((r for r in same if r["raw"] == f["raw_message_id"]), None)        # one message reported it twice
        if not twin and f["ref"]:
            twin = by_ref.get((f["account_id"], f["ref"], f["direction"]))              # key 1: network reference
        if not twin:
            bal = f["balance_after_p"]
            fits = []
            for r in same:                         # key 2: no reference on a side
                if (r["ref"] and f["ref"]) or (r["merchant_raw"] or "").startswith("Card payment via "):
                    continue
                gap = abs((dt.datetime.fromisoformat(r["ts"]) - dt.datetime.fromisoformat(f["ts"])).total_seconds())
                if r["source"] != f["source"]:
                    # other channel: within 3 min; or up to 3 h when both print the same balance afterwards (an SMS stamped
                    # on arrival vs an email stamped on sending). Two real payments of one amount leave different balances.
                    close = gap <= 181 or (gap <= 3 * 3600 and bal is not None and r["bal"] == bal)
                    # a card's "payment received" notice by mail and by text carries no balance and is sent minutes
                    # apart: same card, credit, same day, within 3 h is one payment (two real payments get two of each)
                    close = close or (f["account_id"] in cards and f["direction"] == "credit" and gap <= 3 * 3600
                                      and _day(r["ts"]) == _day(f["ts"]))
                    sameday = _day(r["ts"]) == _day(f["ts"]) and (r["ts"].endswith("T00:00:00") or f["ts"].endswith("T00:00:00"))
                else:
                    # same channel, the exact time the bank printed: a bank may send two texts for one debit (one naming
                    # the payee, one the balance). One payment only if exactly one carries a balance, or both carry the
                    # same one. Identical texts are NOT evidence: batch debits (two SIPs of one amount through one
                    # clearing house) arrive as word-for-word identical texts stamped to the same second.
                    close = r["ts"] == f["ts"] and ((r["bal"] is None) != (bal is None) or (bal is not None and r["bal"] == bal))
                    # the same text again, minutes later, quoting a running figure (available limit or balance): a resend.
                    # Two real charges move that figure, so their texts differ.
                    close = close or (gap <= 1800 and _same_text(r["body"], f["raw_body"]) and bool(_RUNNING.search(f["raw_body"] or "")))
                    sameday = False
                if close or sameday:
                    fits.append((f["source"] in r["chans"], gap, len(fits), r))
            # one-to-one: the closest row this channel has not reported yet. Three debits of one amount seconds apart
            # each have their own SMS; the first that fits is only the right one when it is also the closest.
            twin = min(fits, key=lambda x: x[:3])[3] if fits else None
        if not twin:
            same_day = [r for r in same if _day(r["ts"]) == _day(f["ts"])]
            if same_day and (f["confirmation"] or any("credited to beneficiary" in (r["description"] or "") for r in same_day)):
                twin = same_day[0]
        if twin:
            src(con, twin["id"], f, "duplicate")
            twin["chans"].add(f["source"])
            if f["balance_after_p"] is not None and twin["bal"] is None:     # the balance text completes the payee text
                twin["bal"] = f["balance_after_p"]
                con.execute("UPDATE txn SET balance_after_p=? WHERE id=?", (f["balance_after_p"], twin["id"]))
            if f["ref"] and not twin["ref"]:
                twin["ref"] = f["ref"]
                by_ref[(f["account_id"], f["ref"], f["direction"])] = twin
                con.execute("UPDATE txn SET ref=? WHERE id=?", (f["ref"], twin["id"]))
            stats["duplicates"] += 1
            continue
        tid = _add_txn(con, f, "alert")
        row = {"id": tid, "direction": f["direction"], "amount_p": f["amount_p"], "ref": f["ref"], "source": f["source"],
               "ts": f["ts"], "merchant_raw": f["merchant_raw"], "description": f["description"], "raw": f["raw_message_id"],
               "bal": f["balance_after_p"], "chans": {f["source"]}, "body": f["raw_body"]}
        by_amt.setdefault((f["account_id"], f["direction"], f["amount_p"]), []).append(row)
        if f["ref"]:
            by_ref.setdefault((f["account_id"], f["ref"], f["direction"]), row)
        stats["alerts"] += 1
    return stats


# ---------------------------------------------------------------- 2. card statements
def _tok(m):
    return set(re.findall(r"[A-Z]{3,}", (m or "").upper())) - {"PVT", "LTD", "THE", "AND", "INDIA", "SERVIC", "SERVICES"}


def _statement_lines(con):
    """Card statement lines, with the same line seen in two documents of one statement (a re-imported PDF and the
    partial copy carried over from v2, or the same PDF under two names) collapsed onto one canonical line: the n-th
    occurrence of (card, date, direction, amount) in a later document follows the n-th canonical one. Complete
    documents come first, so they are the canonical ones."""
    partial = {r[0]: bool(r[1]) for r in con.execute(
        "SELECT id, json_extract(payload, '$.partial') FROM document WHERE kind='card_statement'")}
    lines = con.execute("SELECT * FROM txn_fact WHERE source='card_statement'").fetchall()
    lines = sorted(lines, key=lambda f: (partial.get(f["document_id"], False), f["document_id"], f["line"]))
    canon, occ, follows = {}, {}, {}
    out = []
    for f in lines:
        k = (f["account_id"], _day(f["ts"]), f["direction"], f["amount_p"])
        n = occ.get((f["document_id"], k), 0)
        occ[(f["document_id"], k)] = n + 1
        lst = canon.setdefault(k, [])
        if n < len(lst) and lst[n]["document_id"] != f["document_id"]:
            follows[f["id"]] = lst[n]["id"]
        else:
            lst.append(f)
            out.append(f)
    return out, follows, lines


SURCHARGES = (1.01, 1.0118, 1.02, 1.0236, 1.035)


def card_statements(con):
    stats = {"lines": 0, "same_line_other_document": 0, "confirmed": 0, "billed_amount": 0, "added": 0, "app_confirmations": 0}
    lines, follows, every = _statement_lines(con)
    row_of = {}                                               # canonical fact id -> ledger row it ended in
    used = set()
    pending = []
    for f in lines:                                           # pass 1: exact amount within 3 days (one-to-one)
        stats["lines"] += 1
        c = con.execute("""SELECT id FROM txn WHERE origin='alert' AND account_id=? AND direction=? AND amount_p=?
                           AND ABS(julianday(substr(ts,1,10)) - julianday(?)) <= 3 ORDER BY ABS(julianday(substr(ts,1,10)) - julianday(?)), id""",
                        (f["account_id"], f["direction"], f["amount_p"], _day(f["ts"]), _day(f["ts"]))).fetchall()
        hit = next((x[0] for x in c if x[0] not in used), None)
        if hit:
            used.add(hit)
            src(con, hit, f, "confirmed")
            row_of[f["id"]] = hit
            stats["confirmed"] += 1
        else:
            pending.append(f)
    for f in pending:                                         # pass 2: billed amount = alert + surcharge / forex markup
        amt = f["amount_p"]
        cands = con.execute("""SELECT id, amount_p, merchant_raw FROM txn WHERE origin='alert' AND account_id=? AND direction=?
                               AND ABS(julianday(substr(ts,1,10)) - julianday(?)) <= 3 AND ABS(amount_p - ?) <= MAX(0.035 * ?, 1500)
                               AND amount_p <> ?""", (f["account_id"], f["direction"], _day(f["ts"]), amt, amt, amt)).fetchall()
        best = None
        for c in cands:
            if c["id"] in used:
                continue
            same_name = bool(_tok(c["merchant_raw"]) & _tok(f["merchant_raw"]))
            # billed = alerted x a standard surcharge / markup (1% fuel, +18% GST on it, 2%, 3.5% forex), within Rs 1
            surcharge = any(abs(c["amount_p"] * r - amt) <= 100 for r in SURCHARGES) and amt > c["amount_p"]
            if not same_name and not surcharge and abs(c["amount_p"] - amt) > 0.005 * amt:
                continue
            d = abs(c["amount_p"] - amt) - (100000 if same_name else 0)
            if best is None or d < best[0]:
                best = (d, c["id"])
        if best:
            used.add(best[1])
            con.execute("UPDATE txn SET amount_p=? WHERE id=?", (amt, best[1]))
            src(con, best[1], f, "amount")
            row_of[f["id"]] = best[1]
            stats["billed_amount"] += 1
        else:
            row_of[f["id"]] = _add_txn(con, f, "card_statement")
            stats["added"] += 1
    for f in every:                                           # the same line in another document: provenance only
        if f["id"] in follows and follows[f["id"]] in row_of:
            src(con, row_of[follows[f["id"]]], f, "confirmed")
            stats["same_line_other_document"] += 1
    # a card payment confirmed by a payment app is provisional: the issuer's own row (alert or statement) wins
    via = con.execute("""SELECT v.id, b.id keep FROM txn v JOIN txn b ON b.id <> v.id AND b.account_id = v.account_id
                         AND b.direction = 'credit' AND b.amount_p = v.amount_p AND COALESCE(b.merchant_raw,'') NOT LIKE 'Card payment via %'
                         AND ABS(julianday(substr(b.ts,1,10)) - julianday(substr(v.ts,1,10))) <= 3
                         WHERE v.merchant_raw LIKE 'Card payment via %' AND v.direction = 'credit' ORDER BY v.id, b.id""").fetchall()
    done = set()
    for r in via:
        if r["id"] in done:
            continue
        done.add(r["id"])
        _move_sources(con, r["id"], r["keep"], "confirmation")
        con.execute("DELETE FROM txn WHERE id=?", (r["id"],))
        stats["app_confirmations"] += 1
    return stats


# ---------------------------------------------------------------- 3. NACH fill
MF_COLLECTORS = (r"ZERODHA|CLEARING|ICCL|INDIAN CLEARING|NSE ?CLEARING|NSCCL|BSE|NSE MF|MFSS|STAR ?MF|GROWW|NEXTBILLION|UPSTOX|RKSV|KUVERA|"
                 r"PAYTM ?MONEY|INDMONEY|ET ?MONEY|DHAN|ANGEL|CAMS|KFIN|BILLDESK.*MF|MUTUAL ?FUND|\bMF\b|\bAMC\b")
_AUTO = re.compile(MF_COLLECTORS, re.I)


def _is_auto(merchant, desc):
    d = desc or ""
    return bool(_AUTO.search(merchant or "")) or any(x in d for x in ("ACH-DR", "ACH DR", "NACH", "ECS"))


def statement_windows(con):
    out = {}
    for r in con.execute("SELECT account_id, date_from, date_to FROM document WHERE kind='bank_statement' AND account_id IS NOT NULL"):
        out.setdefault(r[0], []).append((r[1], r[2]))
    return out


def nach_fill(con):
    covered = statement_windows(con)
    added = 0
    for d, aid in con.execute("SELECT DISTINCT date, account_id FROM nach WHERE returned=0 ORDER BY date, account_id").fetchall():
        if any(a <= d <= b for a, b in covered.get(aid, [])):
            continue
        nach = con.execute("SELECT * FROM nach WHERE date=? AND account_id=? AND returned=0 ORDER BY amount_p, id", (d, aid)).fetchall()
        alerts_ = [r["amount_p"] for r in con.execute("SELECT amount_p, merchant_raw, description FROM txn WHERE account_id=? AND direction='debit' AND substr(ts,1,10)=?",
                                                      (aid, d)) if _is_auto(r["merchant_raw"], r["description"])]
        missing = len(nach) - len(alerts_)
        if missing <= 0:
            continue
        left = list(nach)
        for a in alerts_:
            x = next((n for n in left if n["amount_p"] == a), None)
            if x is not None:
                left.remove(x)
        for n in sorted(left, key=lambda n: (-n["amount_p"], n["id"]))[:missing]:
            sid, skey = ids.source(con, n["raw_message_id"])
            _NEXT[0] -= 1
            tid = _NEXT[0]
            _FIRST[tid] = (d, n["amount_p"], skey)
            con.execute("""INSERT INTO txn(id, uid, account_id, ts, direction, amount_p, currency, merchant_raw, description, origin)
                           VALUES(?,?,?,?,?,?,?,?,?,?)""", (tid, f"p{-tid}", aid, f"{d}T09:00:00", "debit", n["amount_p"], "INR", n["merchant_raw"],
                                                            "NACH auto-debit (no itemised alert)", "nach_fill"))
            con.execute("INSERT OR IGNORE INTO txn_source(txn_id, source_id, role) VALUES(?,?,'nach')", (tid, sid))
            added += 1
    return added


# ---------------------------------------------------------------- 4. bank statements
def bank_statements(con):
    from ..core import parsers
    out = {}
    docs = con.execute("SELECT id, account_id, date_from lo, date_to hi FROM document WHERE kind='bank_statement' ORDER BY id").fetchall()
    for doc in docs:
        aid, lo, hi = doc["account_id"], doc["lo"], doc["hi"]
        con.execute("DELETE FROM txn WHERE account_id=? AND origin='statement' AND substr(ts,1,10) BETWEEN ? AND ?", (aid, lo, hi))
        lines = con.execute("SELECT * FROM txn_fact WHERE document_id=? ORDER BY line", (doc["id"],)).fetchall()
        existing = [dict(r) for r in con.execute(
            "SELECT id, ts, amount_p, direction, origin, merchant_raw, ref FROM txn WHERE account_id=? AND substr(ts,1,10) BETWEEN ? AND ? AND origin<>'statement'",
            (aid, (D(lo) - dt.timedelta(days=3)).isoformat(), hi))]
        used = set()
        st = {"rows": len(lines), "confirmed": 0, "by_ref": 0, "added": 0, "removed": 0}
        by_ref = {(e["ref"], e["direction"]): e for e in existing if e["ref"]}
        stmt_refs = {f["ref"] for f in lines} - {None}
        for f in lines:
            rt = set(re.findall(r"[A-Z]{3,}", (f["description"] or "").upper()))
            best = None
            hit = by_ref.get((f["ref"], f["direction"])) if f["ref"] else None
            if hit and hit["id"] not in used and abs(hit["amount_p"] - f["amount_p"]) <= 1:
                best = (-99, hit)
                st["by_ref"] += 1
            for e in ([] if best else existing):
                if e["id"] in used or e["direction"] != f["direction"] or abs(e["amount_p"] - f["amount_p"]) > 1:
                    continue
                if e["ref"] and e["ref"] != f["ref"] and (f["ref"] or e["ref"] in stmt_refs):
                    continue
                gap = abs((D(e["ts"][:10]) - D(f["ts"][:10])).days)
                if gap > 3:
                    continue
                name = len(rt & set(re.findall(r"[A-Z]{3,}", (e.get("merchant_raw") or "").upper())))
                score = gap - 2 * min(name, 2)
                if best is None or score < best[0]:
                    best = (score, e)
            if best and not con.execute("SELECT 1 FROM txn WHERE id=?", (best[1]["id"],)).fetchone():
                best = None                                  # replaced by an earlier line of this statement (same reference)
            if best:
                used.add(best[1]["id"])
                # the statement is authoritative for the posting date; an alert on another day moves to it (time kept)
                con.execute("""UPDATE txn SET balance_after_p=?, ts=CASE WHEN substr(ts,1,10)=? THEN ts ELSE ? || substr(ts,11) END
                               WHERE id=?""", (f["balance_after_p"], f["ts"][:10], f["ts"][:10], best[1]["id"]))
                src(con, best[1]["id"], f, "confirmed")
                st["confirmed"] += 1
            else:
                _add_txn(con, f, "statement")
                st["added"] += 1
        gone = [e["id"] for e in existing if e["id"] not in used and lo <= e["ts"][:10] <= hi]
        con.executemany("DELETE FROM txn WHERE id=?", [(x,) for x in gone])
        st["removed"] = len(gone)
        out[doc["id"]] = st
    return out


# ---------------------------------------------------------------- 5. one movement per network reference
def dedupe_by_ref(con):
    rank = "CASE WHEN origin='statement' THEN 0 WHEN origin='alert' THEN 1 ELSE 2 END"
    rows = con.execute(f"""SELECT id, keep FROM (SELECT id, FIRST_VALUE(id) OVER w keep, ROW_NUMBER() OVER w rn FROM txn WHERE ref IS NOT NULL
                           WINDOW w AS (PARTITION BY account_id, ref, direction ORDER BY {rank}, id)) WHERE rn > 1""").fetchall()
    for r in rows:
        _move_sources(con, r["id"], r["keep"], "duplicate")
        con.execute("DELETE FROM txn WHERE id=?", (r["id"],))
    return len(rows)


def build(con):
    out = {"alerts": alerts(con)}
    out["card_statements"] = card_statements(con)
    out["nach_filled"] = nach_fill(con)
    out["bank_statements"] = bank_statements(con)
    out["ref_dupes"] = dedupe_by_ref(con)
    return out


# ---------------------------------------------------------------- categories, merchants, rails
# a bank debit that converts rupees at a stated rate: "USD1000.0@94.10", "EUR 250.00 @ 101.2"
FX_CONVERSION = re.compile(r"\b(USD|EUR|GBP|SGD|AED|AUD|CAD|CHF|JPY|HKD)\s?([\d,]+(?:\.\d+)?)\s?@\s?\d", re.I)
FX_LEAD_DAYS, FX_TOL = 30, 0.025      # money is sent before the overseas order; fees and the day's rate move the sum


def fx_conversions(con):
    """{txn id: (row, currency)}: outward remittances from a bank account."""
    out = {}
    for r in con.execute("""SELECT t.id, t.account_id, t.date, t.amount_p, t.merchant_raw, t.description FROM txn t JOIN account a ON a.id=t.account_id
                            WHERE a.type IN ('bank','wallet') AND t.direction='debit' ORDER BY t.date, t.id"""):
        m = FX_CONVERSION.search(f"{r['description'] or ''} {r['merchant_raw'] or ''}")
        if m:
            out[r["id"]] = (r, m.group(1).upper())
    return out


def fx_funding(con):
    """{txn id: trade id}: remittances that paid for an overseas share purchase. Banks cap or split a remittance, so the
    ones an account sends on one day are taken together, and their sum must match a US-stock buy made up to
    FX_LEAD_DAYS later. Each trade is funded once. A remittance matching no purchase (fees abroad, family) stays spending."""
    days = {}
    for r, cur in fx_conversions(con).values():
        days.setdefault((r["date"], r["account_id"], cur), []).append(r)
    buys = con.execute("""SELECT t.id, t.date, t.amount_p FROM trade t JOIN instrument i ON i.id=t.instrument_id
                          WHERE i.asset_class='US Stocks' AND t.type IN ('Buy','SIP') ORDER BY t.date, t.id""").fetchall()
    out, used = {}, set()
    for (day, _, _), rows in sorted(days.items(), key=lambda x: x[0]):
        total = sum(r["amount_p"] for r in rows)
        hit = next((b["id"] for b in buys if b["id"] not in used and -1 <= (D(b["date"]) - D(day)).days <= FX_LEAD_DAYS
                    and abs(b["amount_p"] - total) <= FX_TOL * total), None)
        if hit:
            used.add(hit)
            out.update({r["id"]: hit for r in rows})
    return out


def inv_match(con, t):
    """A bank debit/credit equal (+-1%) to a recorded purchase/sale within a week is investment cash flow."""
    if t["amount_p"] < 500000:
        return False
    types = ("Sell",) if t["direction"] == "credit" else ("Buy", "SIP")
    return con.execute(f"""SELECT 1 FROM trade WHERE type IN ({",".join("?" * len(types))}) AND ABS(amount_p - ?) <= 0.01 * ?
                           AND ABS(julianday(date) - julianday(substr(?,1,10))) <= 7 LIMIT 1""",
                       (*types, t["amount_p"], t["amount_p"], t["ts"])).fetchone() is not None


def classify(con):
    """kind, category, merchant, rail and payee for every txn (config rules apply to history too)."""
    from ..core import parsers
    c = E.cfg()
    extra = [(r["kind"], r.get("category"), r["pattern"]) for r in c.get("category_rules", [])]
    selfp = c.get("self_patterns", [])
    acct_type = {r[0]: r[1] for r in con.execute("SELECT id, type FROM account")}
    label = {}

    def names(mid):
        if mid is not None and mid not in label:
            label[mid] = con.execute("SELECT name FROM merchant WHERE id=?", (mid,)).fetchone()[0]
        return label.get(mid)
    rows = con.execute("SELECT id, account_id, ts, direction, amount_p, merchant_raw, description, origin FROM txn ORDER BY id").fetchall()
    mkind = {}
    abroad, funded = fx_conversions(con), fx_funding(con)
    for r in rows:
        core = parsers.trim_core(r["description"] or "")
        atype = acct_type.get(r["account_id"])
        raw = f"Foreign remittance {abroad[r['id']][1]}" if r["id"] in abroad else r["merchant_raw"]
        vpa = E.vpa_of(r["description"])
        mid = E.merchant(con, raw or (vpa or ""), None if r["id"] in abroad else vpa)
        # a rule written from the dashboard names the merchant as shown there, not as the bank spelled it
        k, cat = parsers.categorize(r["direction"], r["merchant_raw"], core, extra, selfp, account_type=atype, label=names(mid))
        if r["origin"] == "nach_fill":
            k, cat = "investment", "Investments"
        if atype == "card" and r["direction"] == "credit" and k in ("income", "redemption", "transfer"):
            k, cat = "refund", "Refunds"           # a card never receives income: a refund or an EMI conversion
        if atype == "card" and r["direction"] == "debit" and k not in ("spend", "investment"):
            k, cat = "spend", ("Other" if k != "transfer" else "Wallets & UPI apps")   # C25: a card debit is spending
        if r["id"] in funded:
            k, cat = "investment", "Investments"
        elif k in ("income", "spend", "transfer") and inv_match(con, r):
            k, cat = ("redemption", "Investment redemptions") if r["direction"] == "credit" else ("investment", "Investments")
        con.execute("UPDATE txn SET kind=?, category_id=?, merchant_id=?, rail=?, counterparty=? WHERE id=?",
                    (k, E.category(con, cat, k), mid, E.rail(acct_type.get(r["account_id"]), r["description"], r["merchant_raw"]), vpa, r["id"]))
        if mid:
            mkind[mid] = ("person" if cat in ("Paid to people", "Received from people", "Family support") else
                          "self" if k == "transfer" else "employer" if cat == "Salary" else
                          "institution" if k in ("investment", "redemption", "card_payment") else mkind.get(mid, "merchant"))
    con.executemany("UPDATE merchant SET kind=? WHERE id=?", [(v, k) for k, v in mkind.items()])
    return len(rows)


# ---------------------------------------------------------------- deposits into an investing platform
_DEPOSIT = re.compile(r"(?:deposit of\s*(?:₹|Rs\.?|INR)\s?([\d,]+(?:\.\d+)?))|(?:(?:₹|Rs\.?|INR)\s?([\d,]+(?:\.\d+)?)\s*deposit)|"
                      r"(?:(?:₹|Rs\.?|INR)\s?([\d,]+(?:\.\d+)?)\s+(?:has been\s+)?added to your\s.{0,40}?\baccount\b)", re.I)
_DEPOSIT_DID_NOT_HAPPEN = re.compile(r"\b(?:fail|declin|reject|revers|refund|cancel|unsuccessful|returned|bounced)", re.I)
_DEPOSIT_NOT_BROKER = re.compile(r"\b(?:fixed|recurring|term|cash|cheque|security|rent(?:al)?)\s+deposit", re.I)
_INVEST_SENDER = re.compile(r"\b(?:securities|broking|stock ?broking|brokers?|wealth|demat|invest\w*|stocks?|trading|capital markets?)\b", re.I)
_INVEST_ACCOUNT = re.compile(r"\b(?:US stocks?|stocks?|trading|demat|brokerage|broking|investment|securities|wallet)\s+account\b|"
                             r"\badd(?:ed)?\s+funds\b|\bfunds?\s+added\b|\bmargin\b", re.I)


def _from_investing_platform(sender, subject, body):
    """By content, not by a list of brokers: a known broker format, generic investing words in the sender, or a non-bank
    sender whose mail is about money put into an investing account. A bank's 'deposit' mail is about the bank account."""
    from ..core.mailclass import sender_text
    from ..core.parsers.institutions import broker_name, detect_bank
    hay = sender_text(sender)
    if broker_name(hay):
        return True
    if detect_bank(hay):
        return False
    return bool(_INVEST_SENDER.search(hay) or _INVEST_ACCOUNT.search(f"{subject or ''} {(body or '')[:2000]}"))


def platform_cash(con):
    """[(amount_p, date, 'deposit' | 'withdrawal')] that investing platforms' own statements record (a deposit received
    into the platform's balance, a withdrawal paid out of it to a bank account). A withdrawal is dated when it settled:
    the payout reaches the bank then, which can be days after the request."""
    out = []
    for (payload,) in con.execute("SELECT payload FROM document WHERE kind='tradebook' AND json_extract(payload, '$.deposits') IS NOT NULL"):
        for x in json.loads(payload).get("deposits") or []:
            if x.get("amount"):
                d = x.get("settled") or x["date"] if x.get("direction") == "withdrawal" else x["date"]
                out.append((round(x["amount"] * 100), d, x.get("direction") or "deposit"))
    return out


def deposit_notices(con, days=3):
    """[[amount_p, first_day, last_day]] for every deposit an investing platform confirmed ('Deposit of ₹X is being
    processed', '₹X added to your <platform> account'). Repeated notices of one amount within `days` are one deposit."""
    notices = []
    for r in con.execute("""SELECT received, sender, subject, body FROM raw_message WHERE channel='email'
                            AND (subject LIKE '%deposit%' OR subject LIKE '%added to your%')"""):
        subj = r["subject"] or ""
        if _DEPOSIT_DID_NOT_HAPPEN.search(subj) or _DEPOSIT_NOT_BROKER.search(subj):
            continue
        m = _DEPOSIT.search(subj)
        if m and _from_investing_platform(r["sender"], subj, r["body"]):
            amt = round(float(next(g for g in m.groups() if g).replace(",", "")) * 100)
            notices.append((amt, dt.date.fromisoformat(r["received"][:10])))
    notices += [(a, dt.date.fromisoformat(d)) for a, d, direction in platform_cash(con) if direction == "deposit"]
    deposits = []
    for amt, day in sorted(notices):
        if deposits and deposits[-1][0] == amt and (day - deposits[-1][2]).days <= days:
            deposits[-1][2] = day
            continue
        deposits.append([amt, day, day])
    return deposits


def broker_deposits(con, tolerance=0.01, days=3):
    """'₹50,000 deposit on hold' / 'Deposit of ₹150000 is being processed' from an investing platform names the bank debit
    that funded it, even when the bank's own alert names no payee (e.g. a payment-aggregator transfer). That debit is
    investment funding, not spending. Runs after classify, so it is re-derived from the stored mails every resolve.
    One deposit -> one debit: repeated notices for one deposit ('on hold', then 'processed') count once, each claims at
    most one bank debit naming nobody (nearest date, then nearest amount), and failed/refunded/cancelled deposits and
    bank deposit mails (cash, cheque, FD/RD) claim nothing."""
    deposits = deposit_notices(con, days)
    if not deposits:
        return 0
    debits = con.execute("""SELECT t.id, t.date, t.amount_p FROM txn t JOIN account a ON a.id=t.account_id
                            LEFT JOIN category c ON c.id=t.category_id
                            WHERE a.type='bank' AND t.direction='debit' AND t.kind='spend' AND c.name IN ('Other','Wallets & UPI apps')""").fetchall()
    pairs = []
    for k, (amt, first, last) in enumerate(deposits):
        for r in debits:
            d = dt.date.fromisoformat(r["date"])
            gap = 0 if first <= d <= last else min(abs((d - first).days), abs((d - last).days))
            if gap <= days and abs(r["amount_p"] - amt) <= tolerance * amt:
                pairs.append((gap, abs(r["amount_p"] - amt), k, r["id"]))
    used_dep, used_txn = set(), set()
    cat = E.category(con, "Investments", "investment")
    for gap, diff, k, tid in sorted(pairs):
        if k in used_dep or tid in used_txn:
            continue
        used_dep.add(k)
        used_txn.add(tid)
        con.execute("UPDATE txn SET kind='investment', category_id=? WHERE id=?", (cat, tid))
    return len(used_txn) + platform_withdrawals(con, tolerance, days)


def platform_withdrawals(con, tolerance=0.01, days=3):
    """A withdrawal a platform's statement records is the bank credit of that amount 0..`days` after it that names
    nobody: money coming back from an investment, not income. One withdrawal -> one credit, nearest date first."""
    outs = [(a, dt.date.fromisoformat(d)) for a, d, direction in platform_cash(con) if direction == "withdrawal"]
    if not outs:
        return 0
    credits = con.execute("""SELECT t.id, t.date, t.amount_p FROM txn t JOIN account a ON a.id=t.account_id
                             LEFT JOIN category c ON c.id=t.category_id
                             WHERE a.type='bank' AND t.direction='credit' AND t.kind='income' AND c.name='Other income'""").fetchall()
    pairs = sorted((( dt.date.fromisoformat(r["date"]) - day).days, k, r["id"]) for k, (amt, day) in enumerate(outs) for r in credits
                   if 0 <= (dt.date.fromisoformat(r["date"]) - day).days <= days and abs(r["amount_p"] - amt) <= tolerance * amt)
    used_w, used_t = set(), set()
    cat = E.category(con, "Investment redemptions", "redemption")
    for _, k, tid in pairs:
        if k in used_w or tid in used_t:
            continue
        used_w.add(k)
        used_t.add(tid)
        con.execute("UPDATE txn SET kind='redemption', category_id=? WHERE id=?", (cat, tid))
    return len(used_t)
