"""The pipeline in one place.

    capture  -> every email/SMS is stored once, raw and immutable (table raw_messages)
    process  -> the current parsers turn one raw message into facts (store() handles dedupe on explicit keys)
    resolve  -> one ordered pass that derives the ledger from stored facts; idempotent, run once per cycle
    replay   -> re-process stored raw messages with today's parsers (no re-download), then resolve

Sources (gmail.py, sms.py, inbox.py) only capture and process. Nothing else calls the derived steps.
"""
import datetime as dt
import re

from .core import parsers
from .core.ingest import store

SCHEMA = """CREATE TABLE IF NOT EXISTS raw_messages (
    ref TEXT PRIMARY KEY,          -- Message-ID for email, sms:<rowid> for SMS
    channel TEXT NOT NULL,         -- email | sms
    mailbox TEXT, received TEXT NOT NULL, sender TEXT, subject TEXT, body TEXT NOT NULL,
    captured TEXT NOT NULL
)"""

DERIVED = {"txns": "source_ref", "trades": "source_ref", "evidence": "source_ref", "unparsed": "source_ref",
           "nach": "source_ref", "epf": "source_ref"}


def _ensure(con):
    con.execute(SCHEMA)
    con.execute("CREATE INDEX IF NOT EXISTS raw_sender ON raw_messages(sender)")


def capture(con, ref, channel, received, sender, subject, body, mailbox=None):
    """Store a message exactly once. Returns False if it was already captured."""
    _ensure(con)
    cur = con.execute("INSERT OR IGNORE INTO raw_messages VALUES(?,?,?,?,?,?,?,?)",
                      (ref, channel, mailbox, received.isoformat(), sender, subject, body,
                       dt.datetime.now().isoformat(timespec="seconds")))
    return cur.rowcount == 1


# ---------------------------------------------------------------- what is worth a human look when no parser understood it
_OTP = re.compile(r"\bOTP\b|one time password|verification code", re.I)
_SMS_MONEY = re.compile(r"(?:INR|Rs\.?|₹)\s?[\d,]+", re.I)


def worth_reviewing(channel, sender, subject, body):
    if _OTP.search(body[:3000]):
        return False
    if channel == "sms":
        return bool(_SMS_MONEY.search(body)) and not parsers.SMS_NOISE.search(body) and "NACH" not in body
    from .sources.gmail import is_transactional
    return is_transactional(sender, subject or "") and not ("cdslindia" in sender and "demat" in (subject or "").lower())


def process(con, ref, channel, received, sender, subject, body, mailbox=None):
    """Raw message -> facts. Same code path for live sync and replay. Returns {fact kind: count}."""
    source = "gmail" if channel == "email" else "sms"
    stats = {}
    try:
        recs = parsers.parse_alert(sender, subject or "", body, received) or parsers.parse_invest(sender, subject or "", body, received)
    except Exception as e:                                   # a parser bug must not stop the sync; it is surfaced instead
        recs, subject = [], f"[parser error: {e}] {subject or ''}"
    for r in recs:
        k = store(con, r, source=source, source_ref=ref, mailbox=mailbox or source)
        stats[k] = stats.get(k, 0) + 1
    if not recs and worth_reviewing(channel, sender, subject, body):
        con.execute("INSERT OR IGNORE INTO unparsed(source_ref,received,sender,subject,snippet,reason,mailbox) VALUES(?,?,?,?,?,?,?)",
                    (ref, received.isoformat(), sender[:120], (subject or "(SMS)")[:200], parsers.flat(body)[:500],
                     "no parser matched", mailbox or source))
        stats["unparsed"] = 1
    return stats


# ---------------------------------------------------------------- derived ledger: one ordered pass
def resolve(con):
    """Everything derived, in dependency order. Each step recomputes its output from stored facts, so running this
    twice gives the same result. Order:
      1. investment evidence -> trades          (emails/SMS of allotments, demat moves)
      2. card statements vs alerts              (statement billed amount wins, alert keeps time/merchant)
      3. NACH fill                              (auto-debits only confirmed by NACH messages)
      4. bank statements                        (authoritative window; reference key first)
      5. one transaction per network reference
      6. categories                             (needs final rows; feeds investment matching below)
      7. trade documents: exchange alerts, broker tradebooks, MF registrar statements (core/authority.py)
      8. SIP inference from bank debits          (only what nothing authoritative explains)
      9. EPF ledger, confirmed balances, bank-only investments
    """
    from .core import reconcile
    from .core.ingest import (apply_confirmed_balances, bank_investments, dedupe_by_ref, dedupe_statements, epf_trades,
                              infer_sip_trades, match_broker_deposits, match_own_transfers, recategorize, reconcile_nach)
    from .core import authority
    from .sources.statements import reapply_bank_statements
    out = {}
    out["evidence"] = reconcile.run(con)
    out["card_statement_dupes"] = dedupe_statements(con)
    out["nach_filled"] = reconcile_nach(con)
    reapply_bank_statements(con)
    out["ref_dupes"] = dedupe_by_ref(con)
    out["recategorized"] = recategorize(con)
    out["broker_deposits"] = match_broker_deposits(con)         # bank debits a broker's deposit notice accounts for -> investing
    out["own_transfers"] = match_own_transfers(con)             # your money moving between your own accounts -> neither spend nor income
    out["documents"] = authority.apply_all(con)
    out["sip"] = infer_sip_trades(con)
    epf_trades(con)
    out["asserted"] = apply_confirmed_balances(con)
    out["bank_investments"] = bank_investments(con)
    con.commit()
    return out


def replay(con, sender_like=None, subject_like=None, channel=None):
    """Re-process captured messages with the current parsers: their previous facts are removed first."""
    _ensure(con)
    q, args = "SELECT * FROM raw_messages WHERE 1=1", []
    for col, val in (("sender", sender_like), ("subject", subject_like), ("channel", channel)):
        if val:
            q += f" AND {col} LIKE ?"
            args.append(f"%{val}%")
    rows = con.execute(q + " ORDER BY received", args).fetchall()
    stats = {"messages": len(rows)}
    for r in rows:
        for tbl, col in DERIVED.items():
            if con.execute("SELECT 1 FROM sqlite_master WHERE name=?", (tbl,)).fetchone():
                con.execute(f"DELETE FROM {tbl} WHERE {col}=?", (r["ref"],))
        for k, v in process(con, r["ref"], r["channel"], dt.datetime.fromisoformat(r["received"]), r["sender"], r["subject"],
                            r["body"], r["mailbox"]).items():
            stats[k] = stats.get(k, 0) + v
    con.commit()
    stats["resolve"] = resolve(con)
    return stats


def coverage(con, limit=30):
    """Per sender (email domain or SMS sender): messages captured, how many produced data, how many nobody understood."""
    _ensure(con)
    produced = set()
    for tbl in ("txns", "trades", "evidence", "nach", "epf", "mf_failed"):
        if con.execute("SELECT 1 FROM sqlite_master WHERE name=?", (tbl,)).fetchone():
            produced |= {r[0] for r in con.execute(f"SELECT DISTINCT source_ref FROM {tbl} WHERE source_ref IS NOT NULL")}
    unparsed = {r[0] for r in con.execute("SELECT source_ref FROM unparsed")}
    out = {}
    for ref, channel, sender in con.execute("SELECT ref, channel, sender FROM raw_messages"):
        m = re.search(r"@([\w.-]+)", sender or "")
        key = (m.group(1) if m else sender or "?").lower()
        key = re.sub(r"^(?:mail|mailer|alerts?|email|e|info|noreply|service|services|customer|cc|qmailer|coinmailer|directmail\d*)\.", "", key)
        o = out.setdefault((channel, key), {"channel": channel, "sender": key, "messages": 0, "produced": 0, "not_understood": 0})
        o["messages"] += 1
        o["produced"] += ref in produced
        o["not_understood"] += ref in unparsed
    rows = sorted(out.values(), key=lambda o: (-o["not_understood"], -o["messages"]))
    return rows[:limit]


def documents(con):
    from .core import authority
    con.execute(authority.SCHEMA)
    # exchange alerts are one small document per trading day: summarised as one line
    return [dict(r) for r in con.execute("""SELECT kind, MIN(date_from) date_from, MAX(date_to) date_to, COUNT(*) docs,
                                                   SUM(json_array_length(rows)) n
                                            FROM trade_documents GROUP BY kind, CASE WHEN kind='exchange' THEN '' ELSE doc_id END
                                            ORDER BY date_to DESC""")]
