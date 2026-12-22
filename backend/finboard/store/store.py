"""Facts from messages: one parsed record (a dict with a "kind") -> rows in the fact tables, keyed to its raw message.

No dedupe across messages and no derived state here: resolve() merges facts into the ledger. Re-processing a message
first deletes its facts (`forget`), so replay is exact."""
import datetime as dt
import json
import re

from . import entities as E
from .entities import P

MSG_FACTS = ["txn_fact", "evidence", "nach", "card_notice", "valuation", "epf_entry", "mandate", "mf_failed", "unparsed"]


def norm_ts(s):
    """'YYYY-MM-DDTHH:MM:SS' (C19): drop microseconds / offsets; a date alone sorts at 00:00:00."""
    s = str(s).replace(" ", "T")
    return s + "T00:00:00" if len(s) == 10 else s[:19]


def forget(con, raw_id):
    for t in MSG_FACTS:
        con.execute(f"DELETE FROM {t} WHERE raw_message_id=?", (raw_id,))
    con.execute("DELETE FROM balance WHERE raw_message_id=?", (raw_id,))


def fx_rate(con, cur, date):
    if cur == "INR":
        return 1.0
    pair = f"{cur}INR"
    q = "SELECT rate FROM fx WHERE pair=? AND date<=? ORDER BY date DESC LIMIT 1"
    r = con.execute(q, (pair, date)).fetchone()
    if not r and not con.execute("SELECT 1 FROM fx WHERE pair=? LIMIT 1", (pair,)).fetchone():
        try:
            from ..sources.prices import yahoo_chart
            _, hist = yahoo_chart(f"{cur}INR=X", rng="10y", raw=False)
            con.executemany("INSERT OR REPLACE INTO fx VALUES(?,?,?)", [(pair, d, v) for d, v in hist.items()])
            r = con.execute(q, (pair, date)).fetchone()
        except Exception:
            r = None
    return r[0] if r else None


def nps_instrument(con, pran=None):
    if pran:
        return E.instrument(con, f"NPS Tier 1 (PRAN xx{str(pran)[-4:]})", "NPS", "cost", "")
    r = con.execute("SELECT id FROM instrument WHERE asset_class='NPS' ORDER BY id").fetchall()
    return r[0][0] if len(r) == 1 else E.instrument(con, "NPS Tier 1", "NPS", "cost", "")


def epf_instrument(con):
    return E.instrument(con, "EPF", "EPF", "epf", "")


def card_account(con, bank, last4):
    """Card label from a statement; banks that print only the last 2 digits are matched to a known card."""
    l4 = last4 or "????"
    if l4 == "????":                       # message names no card: the issuer's only card, if there is exactly one
        k = con.execute("SELECT key FROM account WHERE type='card' AND key LIKE ? AND key NOT LIKE '%????'",
                        (f"card:{bank.lower()}:%",)).fetchall()
        if len(k) == 1:
            l4 = k[0][0].rsplit(":", 1)[1]
    if len(l4) < 4 and l4 != "????":
        k = con.execute("SELECT key FROM account WHERE type='card' AND key LIKE ?", (f"card:{bank.lower()}:%{l4}",)).fetchall()
        if len(k) == 1:
            l4 = k[0][0].rsplit(":", 1)[1]
    return E.account(con, f"{bank} CC xx{l4}", "card")


def card_notice(con, aid, rec, raw_id=None, doc_id=None, notice=None):
    """A card statement notice (the statement itself, or a reminder about it). resolve merges notices into cycles."""
    con.execute("""INSERT INTO card_notice(account_id, raw_message_id, document_id, received, notice, statement_date, due_date,
                   total_due_p, min_due_p, credit_limit_p, revised) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (aid, raw_id, doc_id, rec["ts"][:10], notice or rec.get("notice") or "statement", rec.get("statement_date"),
                 rec.get("due_date"), P(rec.get("amount")), P(rec.get("min_due")), P(rec.get("credit_limit")),
                 1 if rec.get("revised") else None))


CORPORATE = ("Bonus", "Split", "Demerger")    # trade evidence that announces a corporate action (nav = ratio)


def store(con, rec, raw_id, source, mailbox=None):
    """One parsed record -> fact rows. Returns the fact kind (for stats). A record from another investor's mailbox
    (config gmail.accounts[].investor) is stored against that person's platforms and accounts (core/investors.py)."""
    from ..core import investors
    kind = rec["kind"]
    if kind == "noise":
        return "noise"
    inv = investors.of_mailbox(mailbox)
    if inv and kind in ("mf", "mf_failed", "trade", "nps", "demat"):
        base = rec.get("platform") or ("NPS (Protean CRA)" if kind == "nps" else None)
        rec = {**rec, "platform": investors.tag(base, inv)}
    if kind == "mf_failed":
        con.execute("INSERT INTO mf_failed(raw_message_id, date, fund, amount_p, reason, platform) VALUES(?,?,?,?,?,?)",
                    (raw_id, rec["date"], rec["fund"], P(rec["amount"]), rec.get("reason"), rec.get("platform")))
        return "mf_failed"
    if kind == "epf":
        con.execute("""INSERT OR IGNORE INTO epf_entry(member, kind, date, due_month, ee_p, balance_p, raw_message_id)
                       VALUES(?,?,?,?,?,?,?)""", (rec["member"], "sms", rec["date"], rec["month"], P(rec["contribution"]), P(rec["balance"]), raw_id))
        if rec.get("balance") is not None:
            con.execute("""INSERT OR IGNORE INTO valuation(instrument_id, as_of, value_p, kind, raw_message_id, detail)
                           VALUES(?,?,?,?,?,?)""", (epf_instrument(con), rec["date"], P(rec["balance"]), "sms", raw_id, json.dumps({"member": rec["member"]})))
        return "epf"
    if kind == "epf_interest":
        con.execute("""INSERT OR IGNORE INTO epf_entry(member, kind, date, balance_p, interest_p, fy, raw_message_id) VALUES(?,?,?,?,?,?,?)""",
                    ("(all)", "interest", rec["date"], P(rec["closing_balance"]), P(rec["interest"]), rec["fy"], raw_id))
        con.execute("""INSERT OR IGNORE INTO valuation(instrument_id, as_of, value_p, kind, raw_message_id, detail) VALUES(?,?,?,?,?,?)""",
                    (epf_instrument(con), rec["date"], P(rec["closing_balance"]), "interest", raw_id, json.dumps({"fy": rec["fy"]})))
        return "epf"
    if kind == "mandate":
        r = con.execute("SELECT id FROM account WHERE type='card' AND last4=?", (str(rec.get("card") or ""),)).fetchone()
        con.execute("INSERT OR IGNORE INTO mandate(raw_message_id, account_id, merchant_id, amount_p, date) VALUES(?,?,?,?,?)",
                    (raw_id, r[0] if r else None, E.merchant(con, rec["merchant"]), P(rec["amount"]), rec.get("date")))
        return "mandate"
    if kind == "nach":
        con.execute("INSERT INTO nach(raw_message_id, date, account_id, amount_p, merchant_raw, returned) VALUES(?,?,?,?,?,?)",
                    (raw_id, rec["date"], E.account(con, rec["account"], "bank"), P(rec["amount"]), rec.get("merchant"), int(rec.get("returned") or 0)))
        return "nach"
    if kind == "txn":
        from ..core import parsers
        cur = rec.get("currency") or "INR"
        amount, orig = rec["amount"], None
        if cur != "INR":
            rate = fx_rate(con, cur, rec["ts"][:10])
            if not rate:
                return "fx_missing"
            orig, amount = rec["amount"], round(rec["amount"] * rate, 2)
        if not amount or amount <= 0:
            return "ignored"
        acct = rec["account"]
        m = re.match(r"^(?P<bank>.+?) CC xx\?{4}$", acct or "")
        if m:                                       # card message without a card number: the issuer's only card
            aid = card_account(con, m["bank"], None)
        else:
            aid = E.account(con, acct, rec.get("account_type"))
        ref = rec.get("ref") or parsers.txn_ref(rec.get("raw") or rec.get("core") or "")
        desc = (rec.get("core") or "")[:400]
        info = rec.get("info")
        if info and info not in desc:
            desc = (desc + " | " + info)[:400]
        con.execute("""INSERT INTO txn_fact(raw_message_id, source, account_id, ts, direction, amount_p, currency, amount_orig,
                       merchant_raw, description, ref, balance_after_p, confirmation) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (raw_id, source, aid, norm_ts(rec["ts"]), rec["direction"], P(amount), cur, orig, rec.get("merchant"), desc, ref,
                     P(rec.get("balance_after")), int(bool(rec.get("confirmation")))))
        if rec.get("balance_after") is not None:
            con.execute("INSERT OR REPLACE INTO balance(account_id, ts, balance_p, kind, raw_message_id) VALUES(?,?,?,?,?)",
                        (aid, norm_ts(rec["ts"]), P(rec["balance_after"]), "alert", raw_id))
        if inv:                                     # an account whose alerts reach the other person's mailbox is theirs
            con.execute("UPDATE account SET investor=? WHERE id=? AND investor IS NULL", (inv, aid))
        return "txn"
    if kind == "card_statement":
        card_notice(con, card_account(con, rec["bank"], rec.get("last4")), rec, raw_id=raw_id)
        return "card_notice"
    if kind == "demat":
        con.execute("""INSERT INTO evidence(kind, date, asset_class, instrument_hint, isin, demat, direction, units, raw_message_id, platform)
                       VALUES('demat',?,?,?,?,?,?,?,?,?)""", (rec["date"], "Stocks", rec["name"], rec["isin"], rec.get("demat"), rec["direction"],
                                                            rec["units"], raw_id, rec.get("platform")))
        return "evidence"
    if kind == "mf":
        # Re-processing the same message must not add rows again, but one message may list the same allotment twice
        # (two orders of the same fund and amount on one day): the n-th identical line is new while fewer than n exist.
        have = con.execute("""SELECT COUNT(*) FROM evidence WHERE kind='mf' AND raw_message_id=? AND instrument_hint=? AND date=?
                              AND COALESCE(amount_p,0)=? AND direction=? AND COALESCE(units,-1)=COALESCE(?,-1)""",
                           (raw_id, rec["fund"], rec["date"], P(rec.get("amount")) or 0, rec.get("type", "Buy"), rec.get("units"))).fetchone()[0]
        if have > rec.get("_nth", 0):
            return "dupes"
        con.execute("""INSERT INTO evidence(kind, date, asset_class, instrument_hint, plan, platform, direction, units, amount_p, nav, raw_message_id)
                       VALUES('mf',?,?,?,?,?,?,?,?,?,?)""",
                    (rec["date"], "Mutual Funds", rec["fund"], rec.get("plan"), rec.get("platform"), rec.get("type", "Buy"),
                     rec.get("units"), P(rec.get("amount")), rec.get("nav"), raw_id))
        return "evidence"
    if kind == "nps_value":
        con.execute("INSERT OR IGNORE INTO valuation(instrument_id, as_of, value_p, kind, raw_message_id) VALUES(?,?,?,?,?)",
                    (nps_instrument(con, rec.get("pran")), rec["date"], P(rec["value"]), "sms", raw_id))
        return "valuation"
    if kind == "nps":
        nps_instrument(con, rec["pran"])
        con.execute("""INSERT INTO evidence(kind, date, asset_class, instrument_hint, platform, direction, units, amount_p, nav, raw_message_id)
                       VALUES('nps',?,?,?,?,?,?,?,?,?)""",
                    (rec["date"], "NPS", f"NPS Tier 1 (PRAN xx{rec['pran'][-4:]})", rec.get("platform") or "NPS (Protean CRA)", "Buy", rec["amount"], P(rec["amount"]), 1.0, raw_id))
        return "evidence"
    if kind == "trade":
        cls = rec["asset_class"]
        name = rec["asset_hint"].upper().replace("NSE:", "").replace("BSE:", "")
        if rec.get("company"):          # a company or series name, not a ticker: resolve maps it to an instrument
            con.execute("""INSERT INTO evidence(kind, date, asset_class, instrument_hint, isin, plan, platform, direction, units, amount_p, nav,
                           raw_message_id) VALUES('trade',?,?,?,?,?,?,?,?,?,?,?)""",
                        (rec["date"], cls, rec["asset_hint"], rec.get("isin"), "primary" if rec.get("primary") else None,
                         rec.get("platform"), rec["type"], rec.get("units"),
                         P(rec.get("amount")), rec.get("ratio") if rec["type"] in CORPORATE else rec.get("price"), raw_id))
            return "evidence"
        price, amount, cur = rec.get("price"), rec.get("amount"), rec.get("currency", "INR")
        orig = amount
        if cur != "INR":
            rate = fx_rate(con, cur, rec["date"]) or 85.0
            price = price * rate if price else None
            amount = amount * rate if amount else None
        if amount is None and price:
            amount = price * rec["units"]
        if price is None and amount and rec["units"]:
            price = amount / rec["units"]
        E.instrument(con, name, cls)
        con.execute("""INSERT INTO evidence(kind, date, asset_class, instrument_hint, platform, direction, units, amount_p, nav, currency,
                       amount_orig, raw_message_id) VALUES('trade',?,?,?,?,?,?,?,?,?,?,?)""",
                    (rec["date"], cls, name, rec.get("platform"), rec["type"], rec["units"], P(amount), price, cur, orig, raw_id))
        return "evidence"
    return "ignored"


# ---------------------------------------------------------------- capture / process
_OTP = re.compile(r"\bOTP\b|one time password|verification code", re.I)
_SMS_MONEY = re.compile(r"(?:INR|Rs\.?|₹)\s?[\d,]+", re.I)


# money words with no movement in your accounts: loyalty points and app credits that expire, a utility's bill notice, a
# TDS summary, an offer to raise a limit
_NOT_A_MOVEMENT = re.compile(r"\bbalance expires\b|\b(?:reward|loyalty|happy) (?:coins?|points?)\b|\bbill dated\b.{0,200}\b(?:due|payable)\b|"
                             r"\bTDS by Employer\b|\blimit can be (?:increased|enhanced)\b|\bstill NOT received your\b", re.I | re.S)


def worth_reviewing(channel, sender, subject, body):
    """Is a message no parser understood worth a human look (the unparsed queue)? Only one that states an amount and could
    be a movement in an account of yours: a mail with no amount at all, or an offer naming no account, never is."""
    from ..core import mailclass, parsers
    if _OTP.search(body[:3000]) or _NOT_A_MOVEMENT.search(body[:3000]):
        return False
    if channel == "sms":
        return bool(_SMS_MONEY.search(body)) and not parsers.SMS_NOISE.search(body) and "NACH" not in body
    s = mailclass.signals(sender, subject, body)
    if not s["amount"] or (s["promo"] and not s["identifier"]):
        return False
    from ..sources.gmail import is_transactional
    return is_transactional(sender, subject or "") and not ("cdslindia" in sender and "demat" in (subject or "").lower())
def _stored_ref(ref, body):
    """A message is the same only if its text is identical (C17): a ref already taken by another text (an SMS ROWID
    reused after a chat.db rebuild) gets a content suffix instead of being dropped."""
    import hashlib
    return f"{ref}#{hashlib.sha1(body.encode()).hexdigest()[:10]}"


def find(con, ref, body):
    r = con.execute("SELECT id FROM raw_message WHERE ref IN (?, ?) AND body=?", (ref, _stored_ref(ref, body), body)).fetchone()
    return r[0] if r else None


def capture(con, ref, channel, received, sender, subject, body, mailbox=None):
    """Store a message once. Returns False only when this exact text was already captured under this ref."""
    if find(con, ref, body):
        return False
    if con.execute("SELECT 1 FROM raw_message WHERE ref=?", (ref,)).fetchone():
        ref = _stored_ref(ref, body)
    con.execute("INSERT INTO raw_message(ref, channel, mailbox, received, sender, subject, body, captured) VALUES(?,?,?,?,?,?,?,?)",
                (ref, channel, mailbox, norm_ts(received.isoformat()), sender, subject, body, dt.datetime.now().isoformat(timespec="seconds")))
    return True


def process(con, ref, channel, received, sender, subject, body, mailbox=None):
    """Raw message -> facts (its previous facts are replaced), atomically, so a concurrent resolve sees the message's
    old facts or its new ones, never neither. Returns {fact kind: count}."""
    from .pipeline import transaction
    with transaction(con):
        return _process(con, ref, channel, received, sender, subject, body, mailbox)


def _process(con, ref, channel, received, sender, subject, body, mailbox=None):
    from ..core import parsers
    rid = find(con, ref, body)
    if not rid:
        capture(con, ref, channel, received, sender, subject, body, mailbox)
        rid = find(con, ref, body)
    forget(con, rid)
    source = "email" if channel == "email" else "sms"
    stats, reason = {}, "no parser matched"
    try:
        recs = parsers.parse_alert(sender, subject or "", body, received) or parsers.parse_invest(sender, subject or "", body, received)
    except Exception as e:                                   # a parser bug must not stop the sync; it is surfaced instead
        recs, reason = [], f"parser error: {e}"[:300]
    seen = {}
    for r in recs:
        sig = tuple(sorted((k, str(v)) for k, v in r.items()))
        r["_nth"] = seen.get(sig, 0)                     # how many identical records came before this one in the message
        seen[sig] = r["_nth"] + 1
        k = store(con, r, rid, source, mailbox)
        stats[k] = stats.get(k, 0) + 1
    if not recs and (reason != "no parser matched" or worth_reviewing(channel, sender, subject, body)):
        con.execute("INSERT OR REPLACE INTO unparsed(raw_message_id, reason) VALUES(?,?)", (rid, reason))
        stats["unparsed"] = 1
    return stats


def replay(con, where="1=1", args=()):
    rows = con.execute(f"SELECT * FROM raw_message WHERE {where} ORDER BY received, id", args).fetchall()
    stats = {"messages": len(rows)}
    for r in rows:
        for k, v in process(con, r["ref"], r["channel"], dt.datetime.fromisoformat(r["received"]), r["sender"] or "", r["subject"],
                            r["body"], r["mailbox"]).items():
            stats[k] = stats.get(k, 0) + v
    return stats


def money_text(s):
    return bool(re.search(r"(?:INR|Rs\.?|₹)\s?[\d,]+", s or ""))
